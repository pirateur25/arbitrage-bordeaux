"""Lecteur IMAP conforme CGU pour les emails d'alertes natives Leboncoin.

ZÉRO scraping web : lit uniquement la boîte email dédiée recevant les emails
d'alertes des recherches sauvegardées Leboncoin via la bibliothèque standard `imaplib`.
"""

from __future__ import annotations

import email
import imaplib
import logging
import re
import time
from email.header import decode_header
from email.message import Message
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from threading import Event
from typing import Callable
from urllib.parse import parse_qs, unquote, urlparse

from src.common.config import Settings
from src.pc_partout.models import RawListing


logger = logging.getLogger(__name__)

# URLs d'annonces Leboncoin (format /ad/... ou legacy /categorie/1234567890.htm)
LBC_AD_URL_RE = re.compile(
    r"https?://(?:www\.)?leboncoin\.fr/"
    r"(?:ad/[a-z0-9_-]+/\d+|[a-z0-9_-]+/\d+\.htm)(?:\?[^\s\"'<>]*)?",
    re.IGNORECASE,
)

EXCLUDED_URL_FRAGMENTS = (
    "unsubscribe",
    "desabon",
    "mes-recherches",
    "compte",
    "aide",
    "privacy",
    "cookies",
    "mentions-legales",
    "parametres",
    "notifications",
)

PRICE_RE = re.compile(
    r"(?<!\d)(\d{1,3}(?:[\s\u00a0\u202f.]\d{3})+|\d{2,5})(?:[.,](\d{1,2}))?\s*(?:€|EUR\b)",
    re.IGNORECASE,
)

# Villes & codes postaux français : ex. "Talence 33400", "Bordeaux (33000)", "33700 Mérignac"
CITY_BEFORE_CP_RE = re.compile(
    r"\b([A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\- ]{1,30}?)\s*\(?(\d{5})\)?\b"
)
CP_BEFORE_CITY_RE = re.compile(
    r"\b(\d{5})\s+([A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\- ]{1,30})\b"
)

PRO_HINT_RE = re.compile(
    r"\b(vendeur\s+pro|annonce\s+pro|professionnel|boutique|siret)\b",
    re.IGNORECASE,
)


class _AnchorAndTextParser(HTMLParser):
    """Extrait le texte lisible et la liste des liens `(href, anchor_text)` d'un email HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text_parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._in_style_or_script = False
        self._current_href: str | None = None
        self._current_link_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l in ("style", "script", "head"):
            self._in_style_or_script = True
        elif tag_l in ("br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4"):
            self.text_parts.append("\n")
        elif tag_l == "a":
            attr_map = dict(attrs)
            href = (attr_map.get("href") or "").strip()
            if href:
                self._current_href = href
                self._current_link_text = []

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in ("style", "script", "head"):
            self._in_style_or_script = False
        elif tag_l in ("p", "div", "tr", "li", "h1", "h2", "h3", "h4"):
            self.text_parts.append("\n")
        elif tag_l == "a" and self._current_href is not None:
            anchor = " ".join("".join(self._current_link_text).split())
            self.links.append((self._current_href, anchor))
            self._current_href = None
            self._current_link_text = []

    def handle_data(self, data: str) -> None:
        if self._in_style_or_script:
            return
        self.text_parts.append(data)
        if self._current_href is not None:
            self._current_link_text.append(data)

    def get_clean_text(self) -> str:
        raw = "".join(self.text_parts)
        lines = [" ".join(line.split()) for line in raw.splitlines()]
        return "\n".join(line for line in lines if line)


def decode_mime_header(value: str | None) -> str:
    """Décode un en-tête MIME RFC2047 (accents UTF-8 / ISO-8859-1)."""
    if not value:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            enc = charset or "utf-8"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _unwrap_leboncoin_url(url: str) -> str | None:
    """Extrait l'URL directe d'une annonce Leboncoin, y compris derrière un lien de redirection."""
    candidate = url.strip()
    if not candidate:
        return None
    lowered = candidate.lower()
    if any(frag in lowered for frag in EXCLUDED_URL_FRAGMENTS):
        return None

    direct = LBC_AD_URL_RE.search(candidate)
    if direct:
        return direct.group(0).split("?")[0]

    # Vérifier si une URL cible est encodée dans un paramètre query (ex. ?url=https%3A%2F%2F...)
    parsed = urlparse(candidate)
    qs = parse_qs(parsed.query)
    for key in ("url", "redirect", "target", "u", "dest"):
        for val in qs.get(key, []):
            decoded = unquote(val)
            nested = LBC_AD_URL_RE.search(decoded)
            if nested:
                return nested.group(0).split("?")[0]
    return None


def extract_price_eur(text: str) -> float | None:
    """Extrait le premier prix plausible en euros (filtre les nombres isolés non-prix)."""
    for match in PRICE_RE.finditer(text):
        integer_part = re.sub(r"[\s\u00a0\u202f.]", "", match.group(1))
        decimal_part = match.group(2)
        try:
            price = float(f"{integer_part}.{decimal_part}" if decimal_part else integer_part)
        except ValueError:
            continue
        if 20.0 <= price <= 20000.0:
            return price
    return None


def extract_location(text: str) -> tuple[str, str]:
    """Extrait `(ville, code_postal)` depuis le corps de l'email (priorité Gironde `33xxx`)."""
    candidates: list[tuple[str, str]] = []

    for m in CITY_BEFORE_CP_RE.finditer(text):
        city = m.group(1).strip(" -–|,:")
        cp = m.group(2)
        if city and not city.lower().startswith(("prix", "annonce", "alerte", "euro")):
            candidates.append((city, cp))

    for m in CP_BEFORE_CITY_RE.finditer(text):
        cp = m.group(1)
        city = m.group(2).strip(" -–|,:")
        if city:
            candidates.append((city, cp))

    # Priorité aux codes postaux de Gironde (33xxx — Bordeaux / Talence / CUB)
    for city, cp in candidates:
        if cp.startswith("33"):
            return city, cp
    if candidates:
        return candidates[0]
    return "", ""


def _extract_email_bodies(msg: Message) -> tuple[str, str]:
    """Retourne `(plain_text, html_text)` décodés depuis un email simple ou multipart."""
    plain_chunks: list[str] = []
    html_chunks: list[str] = []

    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        content_type = (part.get_content_type() or "").lower()
        disposition = (part.get("Content-Disposition") or "").lower()
        if "attachment" in disposition:
            continue
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        charset = part.get_content_charset() or "utf-8"
        try:
            decoded = payload.decode(charset, errors="replace")
        except LookupError:
            decoded = payload.decode("utf-8", errors="replace")

        if content_type == "text/plain":
            plain_chunks.append(decoded)
        elif content_type == "text/html":
            html_chunks.append(decoded)

    return "\n".join(plain_chunks).strip(), "\n".join(html_chunks).strip()


def _clean_subject_title(subject: str) -> str:
    """Nettoie un objet d'alerte Leboncoin pour en extraire un titre lisible."""
    cleaned = re.sub(
        r"^(?:nouvelle\s+annonce|alerte\s+leboncoin|leboncoin)\s*[:\-–]\s*",
        "",
        subject.strip(),
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s*[-–|]\s*leboncoin\s*$", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip() or subject.strip()


def parse_leboncoin_email(raw_email_bytes: bytes) -> list[RawListing]:
    """Parse un email d'alerte native Leboncoin en une ou plusieurs `RawListing`."""
    msg = email.message_from_bytes(raw_email_bytes)
    subject = decode_mime_header(msg.get("Subject"))
    sender = decode_mime_header(msg.get("From"))
    date_header = msg.get("Date")
    published_at: str | None = None
    if date_header:
        try:
            published_at = parsedate_to_datetime(date_header).isoformat()
        except (TypeError, ValueError):
            published_at = None

    plain_text, html_text = _extract_email_bodies(msg)

    # Extraire les liens et le texte propre depuis le HTML si disponible
    links: list[tuple[str, str]] = []
    html_clean_text = ""
    if html_text:
        parser = _AnchorAndTextParser()
        parser.feed(html_text)
        links = parser.links
        html_clean_text = parser.get_clean_text()

    body_text = plain_text if len(plain_text) >= 40 else (html_clean_text or plain_text)

    # Collecter les URLs d'annonces uniques (avec texte d'ancre si dispo)
    ad_entries: list[tuple[str, str]] = []
    seen_urls: set[str] = set()
    for href, anchor in links:
        unwrapped = _unwrap_leboncoin_url(href)
        if unwrapped and unwrapped not in seen_urls:
            seen_urls.add(unwrapped)
            ad_entries.append((unwrapped, anchor))

    # Fallback : URLs dans le texte brut
    for match in LBC_AD_URL_RE.finditer(f"{plain_text}\n{html_text}"):
        clean_url = match.group(0).split("?")[0]
        if clean_url not in seen_urls:
            seen_urls.add(clean_url)
            ad_entries.append((clean_url, ""))

    # Cas 1 : Email multi-annonces (digest Leboncoin contenant 2+ liens d'annonces)
    if len(ad_entries) > 1:
        listings: list[RawListing] = []
        lines = [line.strip() for line in body_text.splitlines() if line.strip()]
        for url, anchor in ad_entries:
            title_candidate = anchor if anchor and len(anchor) > 6 and "voir" not in anchor.lower() else ""
            # Rechercher une fenêtre locale autour du titre ou de l'URL dans le texte
            snippet = ""
            if title_candidate:
                for idx, line in enumerate(lines):
                    if title_candidate.lower() in line.lower():
                        snippet = "\n".join(lines[idx : min(len(lines), idx + 6)])
                        break
            if not snippet:
                snippet = f"{title_candidate}\n{body_text[:400]}".strip()

            price = extract_price_eur(snippet) or extract_price_eur(title_candidate)
            city, cp = extract_location(snippet)
            seller_type = "pro" if PRO_HINT_RE.search(snippet) else "private"
            final_title = title_candidate or _clean_subject_title(subject)

            listings.append(
                RawListing(
                    source="leboncoin_imap",
                    title=final_title,
                    price_eur=price,
                    location=city,
                    postal_code=cp,
                    description=snippet,
                    url=url,
                    seller_type=seller_type,
                    published_at=published_at,
                    raw_metadata={"email_subject": subject, "email_from": sender},
                )
            )
        return listings

    # Cas 2 : Email mono-annonce (alerte instantanée Leboncoin)
    ad_url = ad_entries[0][0] if ad_entries else ""
    anchor_title = ad_entries[0][1] if ad_entries else ""

    # Déterminer le meilleur titre (ancre pertinente > objet nettoyé > 1ère ligne)
    title = _clean_subject_title(subject)
    if (
        anchor_title
        and len(anchor_title) >= 8
        and not re.match(r"^voir\s+l['’]annonce", anchor_title, re.IGNORECASE)
        and (
            not title
            or "recherche" in title.lower()
            or "alerte" in title.lower()
            or len(title) < 8
        )
    ):
        title = anchor_title

    full_search_text = f"{subject}\n{body_text}"
    price = extract_price_eur(full_search_text)
    city, cp = extract_location(full_search_text)
    seller_type = "pro" if PRO_HINT_RE.search(full_search_text) else "private"

    if not title and not ad_url:
        return []

    return [
        RawListing(
            source="leboncoin_imap",
            title=title or "Annonce Leboncoin sans titre",
            price_eur=price,
            location=city,
            postal_code=cp,
            description=body_text,
            url=ad_url,
            seller_type=seller_type,
            published_at=published_at,
            raw_metadata={"email_subject": subject, "email_from": sender},
        )
    ]


class ImapWatcher:
    """Surveille en `imaplib` la boîte email recevant les alertes natives Leboncoin."""

    def __init__(
        self,
        settings: Settings,
        imap_factory: Callable[[str, int], imaplib.IMAP4_SSL] = imaplib.IMAP4_SSL,
    ) -> None:
        self.settings = settings
        self._imap_factory = imap_factory

    def poll_once(self) -> list[RawListing]:
        """Lit les emails non lus d'alertes Leboncoin et retourne les annonces extraites."""
        if not self.settings.imap_configured:
            logger.warning("IMAP non configuré (IMAP_USERNAME / IMAP_PASSWORD manquants).")
            return []

        listings: list[RawListing] = []
        conn: imaplib.IMAP4_SSL | None = None
        try:
            conn = self._imap_factory(self.settings.imap_host, self.settings.imap_port)
            conn.login(self.settings.imap_username, self.settings.imap_password)
            status, _ = conn.select(self.settings.imap_folder)
            if status != "OK":
                logger.error("Impossible de sélectionner le dossier IMAP %s", self.settings.imap_folder)
                return []

            search_criteria = ["UNSEEN"]
            if self.settings.imap_sender_filter:
                search_criteria.extend(["FROM", f'"{self.settings.imap_sender_filter}"'])
            status, data = conn.search(None, *search_criteria)
            if status != "OK" or not data or not data[0]:
                logger.info(
                    "IMAP connecté (%s/%s) : 0 nouvel email correspondant (%s).",
                    self.settings.imap_host,
                    self.settings.imap_folder,
                    self.settings.imap_sender_filter or "tous",
                )
                return []

            msg_ids = data[0].split()[-self.settings.imap_max_emails_per_poll :]
            for msg_id in msg_ids:
                # BODY.PEEK[] évite de marquer lu avant un parsing réussi
                fetch_status, msg_data = conn.fetch(msg_id, "(BODY.PEEK[])")
                if fetch_status != "OK" or not msg_data:
                    continue

                raw_bytes = b""
                for part in msg_data:
                    if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], bytes):
                        raw_bytes = part[1]
                        break
                if not raw_bytes:
                    continue

                extracted = parse_leboncoin_email(raw_bytes)
                listings.extend(extracted)

                if self.settings.imap_mark_as_read:
                    conn.store(msg_id, "+FLAGS", "\\Seen")

            logger.info(
                "IMAP connecté (%s/%s) : %d email(s) traité(s), %d annonce(s) extraite(s).",
                self.settings.imap_host,
                self.settings.imap_folder,
                len(msg_ids),
                len(listings),
            )
            return listings
        finally:
            if conn is not None:
                try:
                    conn.logout()
                except Exception:
                    pass

    def watch_loop(
        self,
        on_listings: Callable[[list[RawListing]], None],
        *,
        interval_seconds: int | None = None,
        stop_event: Event | None = None,
    ) -> None:
        """Boucle espacée propre (défaut 60s) pour le suivi continu des alertes IMAP."""
        sleep_s = max(10, interval_seconds or self.settings.poll_interval_seconds)
        logger.info("Démarrage ImapWatcher (intervalle=%ss, dossier=%s)", sleep_s, self.settings.imap_folder)
        while True:
            if stop_event and stop_event.is_set():
                break
            try:
                batch = self.poll_once()
                if batch:
                    on_listings(batch)
            except KeyboardInterrupt:
                logger.info("Arrêt ImapWatcher demandé par l'utilisateur.")
                break
            except Exception as exc:
                logger.exception("Erreur lors du polling IMAP (nouvel essai dans %ss): %s", sleep_s, exc)

            if stop_event:
                if stop_event.wait(sleep_s):
                    break
            else:
                try:
                    time.sleep(sleep_s)
                except KeyboardInterrupt:
                    logger.info("Arrêt ImapWatcher demandé par l'utilisateur.")
                    break


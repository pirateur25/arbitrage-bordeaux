"""Ingestion 100 % conforme CGU des domaines expirés `.fr` (CSV/TXT téléchargés + emails IMAP).

ZÉRO scraping web : lit uniquement vos fichiers CSV/TXT exportés manuellement depuis
KifDom / WebExpire / Milodomain ou les alertes emails quotidiennes via `imaplib`.
"""

from __future__ import annotations

import csv
import email
import imaplib
import logging
import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from src.common.config import Settings
from src.domains_fr.models import DomainPlatform, RawDomainCandidate
from src.pc_partout.imap_watcher import (
    _AnchorAndTextParser,
    _extract_email_bodies,
    decode_mime_header,
)


logger = logging.getLogger(__name__)

APEX_FR_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.fr$")
ANY_FR_DOMAIN_IN_TEXT_RE = re.compile(
    r"\b([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.fr)\b",
    re.IGNORECASE,
)
PRICE_WITH_TAX_RE = re.compile(
    r"(?<!\d)(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|eur\b)(?:\s*(ht|ttc))?",
    re.IGNORECASE,
)

# Domaines techniques/plateformes à ignorer lors de l'extraction depuis un email
IGNORED_EMAIL_DOMAINS: set[str] = {
    "kifdom.fr",
    "webexpire.fr",
    "milodomain.fr",
    "flipio.fr",
    "afnic.fr",
    "inpi.fr",
    "google.fr",
    "gmail.fr",
    "orange.fr",
    "free.fr",
    "sfr.fr",
    "laposte.fr",
    "wanadoo.fr",
    "leboncoin.fr",
}

PLATFORM_URLS: dict[DomainPlatform, str] = {
    "kifdom": "https://www.kifdom.com",
    "webexpire": "https://www.webexpire.fr",
    "milodomain": "https://www.milodomain.com",
    "manual": "",
    "other": "",
}


def normalize_fr_domain(raw: str | None) -> str | None:
    """Normalise une chaîne en domaine apex `.fr` valide (ex. `https://www.Test.fr/` -> `test.fr`)."""
    if not raw:
        return None
    cleaned = raw.strip().lower()
    if not cleaned:
        return None
    if "://" in cleaned:
        parsed = urlparse(cleaned)
        cleaned = (parsed.hostname or "").lower()
    else:
        cleaned = cleaned.split("/")[0].split("?")[0].split("#")[0].split(":")[0]
    cleaned = cleaned.strip().rstrip(".")
    if cleaned.startswith("www."):
        cleaned = cleaned[4:]
    if not APEX_FR_DOMAIN_RE.match(cleaned):
        return None
    return cleaned


def detect_platform(text: str | None, default: DomainPlatform = "kifdom") -> DomainPlatform:
    """Identifie la plateforme française (KifDom / WebExpire / Milodomain)."""
    low = (text or "").lower()
    if "kifdom" in low:
        return "kifdom"
    if "webexpire" in low:
        return "webexpire"
    if "milodomain" in low or "milo" in low:
        return "milodomain"
    if "manual" in low or "manuel" in low:
        return "manual"
    return default


def _parse_float_price(raw: str | None) -> tuple[float | None, bool | None]:
    """Parse un prix texte (`30`, `36,50 € TTC`, `45€ HT`) -> `(valeur, is_ht_or_none)`."""
    if raw is None:
        return None, None
    s = str(raw).strip()
    if not s:
        return None, None
    low = s.lower()
    is_ht: bool | None = None
    if "ttc" in low:
        is_ht = False
    elif "ht" in low:
        is_ht = True
    num_str = re.sub(r"[^\d.,]", "", s).replace(",", ".")
    if not num_str:
        return None, is_ht
    try:
        val = float(num_str)
        return (val if val >= 0 else None), is_ht
    except ValueError:
        return None, is_ht


def _read_text_with_fallback(path: Path) -> str:
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return path.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
    return path.read_text(encoding="utf-8", errors="replace")


def load_domains_from_file(
    path: Path | str,
    *,
    default_platform: DomainPlatform = "kifdom",
    default_price_ht: float = 30.0,
) -> list[RawDomainCandidate]:
    """Charge des domaines expirés `.fr` depuis un fichier CSV ou TXT téléchargé."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"Fichier introuvable : {file_path}")

    content = _read_text_with_fallback(file_path)
    lines = [ln for ln in content.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if not lines:
        return []

    is_csv_ext = file_path.suffix.lower() == ".csv"
    first_cells = {
        cell.strip().lower()
        for cell in re.split(r"[;,\t]", lines[0])
        if cell.strip()
    }
    known_headers = {
        "domain",
        "domaine",
        "ndd",
        "nom",
        "name",
        "url",
        "prix",
        "price",
        "prix_ht",
        "price_ht",
        "prix_ttc",
        "price_ttc",
        "plateforme",
        "platform",
    }
    looks_like_csv_header = (
        any(sep in lines[0] for sep in (",", ";", "\t"))
        and bool(first_cells & known_headers)
        and not any(c.endswith(".fr") for c in first_cells)
    )

    candidates: list[RawDomainCandidate] = []
    seen: set[str] = set()

    if is_csv_ext or looks_like_csv_header:
        # Détection du séparateur
        sample = "\n".join(lines[:10])
        delimiter = ";"
        for cand_sep in (";", ",", "\t"):
            if sample.count(cand_sep) > 0:
                if cand_sep == ";":
                    delimiter = ";"
                    break
                if cand_sep == "," and sample.count(";") == 0:
                    delimiter = ","
                    break
                if cand_sep == "\t" and sample.count(";") == 0 and sample.count(",") == 0:
                    delimiter = "\t"
                    break

        reader = csv.DictReader(lines, delimiter=delimiter)
        for row in reader:
            norm_row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
            raw_domain = (
                norm_row.get("domain")
                or norm_row.get("domaine")
                or norm_row.get("ndd")
                or norm_row.get("nom")
                or norm_row.get("name")
                or norm_row.get("url")
                or ""
            )
            domain = normalize_fr_domain(raw_domain)
            if not domain or domain in seen:
                continue
            seen.add(domain)

            platform = detect_platform(
                norm_row.get("platform")
                or norm_row.get("plateforme")
                or norm_row.get("source"),
                default=default_platform,
            )

            # Priorité : prix_ttc explicite > prix_ht explicite > prix générique
            price_eur = default_price_ht
            price_is_ht = True
            if norm_row.get("prix_ttc") or norm_row.get("price_ttc") or norm_row.get("bid_ttc"):
                val, _ = _parse_float_price(
                    norm_row.get("prix_ttc") or norm_row.get("price_ttc") or norm_row.get("bid_ttc")
                )
                if val is not None:
                    price_eur = val
                    price_is_ht = False
            elif norm_row.get("prix_ht") or norm_row.get("price_ht") or norm_row.get("bid_ht"):
                val, _ = _parse_float_price(
                    norm_row.get("prix_ht") or norm_row.get("price_ht") or norm_row.get("bid_ht")
                )
                if val is not None:
                    price_eur = val
                    price_is_ht = True
            else:
                generic_raw = (
                    norm_row.get("price")
                    or norm_row.get("prix")
                    or norm_row.get("enchere")
                    or norm_row.get("bid")
                    or norm_row.get("prix_depart")
                )
                val, tax_hint = _parse_float_price(generic_raw)
                if val is not None:
                    price_eur = val
                    if tax_hint is not None:
                        price_is_ht = tax_hint

            if norm_row.get("price_is_ht") in ("false", "0", "no", "non"):
                price_is_ht = False
            elif norm_row.get("price_is_ht") in ("true", "1", "yes", "oui"):
                price_is_ht = True

            end_at = (
                norm_row.get("auction_end_at")
                or norm_row.get("end_date")
                or norm_row.get("date_fin")
                or norm_row.get("expiration")
                or norm_row.get("drop_date")
                or None
            )

            metrics: dict[str, Any] = {}
            for mkey in ("tf", "cf", "rd", "dr", "bl", "backlinks", "trust_flow", "referring_domains"):
                if norm_row.get(mkey):
                    metrics[mkey] = norm_row[mkey]

            candidates.append(
                RawDomainCandidate(
                    domain=domain,
                    platform=platform,
                    source="csv_file",
                    price_eur=price_eur,
                    price_is_ht=price_is_ht,
                    auction_end_at=end_at,
                    url=norm_row.get("listing_url") or PLATFORM_URLS.get(platform, ""),
                    metrics=metrics,
                )
            )
        return candidates

    # Mode TXT brut : un domaine par ligne (optionnellement suivi de `;prix;plateforme` ou prix)
    for line in lines:
        parts = [p.strip() for p in re.split(r"[;,\t]", line) if p.strip()]
        domain = normalize_fr_domain(parts[0] if parts else line)
        if not domain:
            match = ANY_FR_DOMAIN_IN_TEXT_RE.search(line)
            domain = normalize_fr_domain(match.group(1)) if match else None
        if not domain or domain in seen:
            continue
        seen.add(domain)

        platform = detect_platform(line, default=default_platform)
        price_eur = default_price_ht
        price_is_ht = True
        if len(parts) >= 2:
            val, tax_hint = _parse_float_price(parts[1])
            if val is not None:
                price_eur = val
                if tax_hint is not None:
                    price_is_ht = tax_hint
        else:
            pm = PRICE_WITH_TAX_RE.search(line)
            if pm:
                price_eur = float(pm.group(1).replace(",", "."))
                tax_str = (pm.group(2) or "").lower()
                price_is_ht = tax_str != "ttc"

        candidates.append(
            RawDomainCandidate(
                domain=domain,
                platform=platform,
                source="txt_file",
                price_eur=price_eur,
                price_is_ht=price_is_ht,
                url=PLATFORM_URLS.get(platform, ""),
            )
        )
    return candidates


def parse_domain_alert_email(
    raw_email_bytes: bytes,
    *,
    default_price_ht: float = 30.0,
) -> list[RawDomainCandidate]:
    """Parse un email d'alerte quotidienne (KifDom / WebExpire / Milodomain) en candidats `.fr`."""
    msg = email.message_from_bytes(raw_email_bytes)
    subject = decode_mime_header(msg.get("Subject"))
    sender = decode_mime_header(msg.get("From"))
    plain_text, html_text = _extract_email_bodies(msg)

    body = plain_text
    if html_text and len(plain_text) < 40:
        parser = _AnchorAndTextParser()
        parser.feed(html_text)
        body = parser.get_clean_text()

    platform = detect_platform(f"{sender} {subject} {body[:300]}", default="other")
    candidates: list[RawDomainCandidate] = []
    seen: set[str] = set()

    for line in f"{subject}\n{body}".splitlines():
        for match in ANY_FR_DOMAIN_IN_TEXT_RE.finditer(line):
            dom = normalize_fr_domain(match.group(1))
            if not dom or dom in IGNORED_EMAIL_DOMAINS or dom in seen:
                continue
            # Éviter de prendre le domaine d'une adresse email (ex. contact@exemple.fr)
            start_idx = match.start()
            if start_idx > 0 and line[start_idx - 1] == "@":
                continue
            seen.add(dom)

            price_eur = default_price_ht
            price_is_ht = True
            pm = PRICE_WITH_TAX_RE.search(line)
            if pm:
                price_eur = float(pm.group(1).replace(",", "."))
                price_is_ht = (pm.group(2) or "").lower() != "ttc"

            candidates.append(
                RawDomainCandidate(
                    domain=dom,
                    platform=platform,
                    source="imap_alert",
                    price_eur=price_eur,
                    price_is_ht=price_is_ht,
                    url=PLATFORM_URLS.get(platform, ""),
                )
            )
    return candidates


class DomainImapIngestor:
    """Lit les alertes emails quotidiennes KifDom / WebExpire / Milodomain via `imaplib`."""

    def __init__(
        self,
        settings: Settings,
        imap_factory: Callable[[str, int], imaplib.IMAP4_SSL] = imaplib.IMAP4_SSL,
    ) -> None:
        self.settings = settings
        self._imap_factory = imap_factory

    def poll_once(self) -> list[RawDomainCandidate]:
        if not self.settings.imap_configured:
            logger.warning("IMAP non configuré (IMAP_USERNAME / IMAP_PASSWORD manquants).")
            return []

        candidates: list[RawDomainCandidate] = []
        seen_domains: set[str] = set()
        conn: imaplib.IMAP4_SSL | None = None
        try:
            conn = self._imap_factory(self.settings.imap_host, self.settings.imap_port)
            conn.login(self.settings.imap_username, self.settings.imap_password)
            status, _ = conn.select(self.settings.imap_folder)
            if status != "OK":
                return []

            filters = self.settings.domains_imap_sender_filters or ["kifdom", "webexpire", "milodomain"]
            processed_ids: set[bytes] = set()

            for sender_kw in filters:
                st, data = conn.search(None, "UNSEEN", "FROM", f'"{sender_kw}"')
                if st != "OK" or not data or not data[0]:
                    continue
                for msg_id in data[0].split()[-self.settings.imap_max_emails_per_poll :]:
                    if msg_id in processed_ids:
                        continue
                    processed_ids.add(msg_id)
                    fst, msg_data = conn.fetch(msg_id, "(BODY.PEEK[])")
                    if fst != "OK" or not msg_data:
                        continue
                    raw_bytes = b""
                    for part in msg_data:
                        if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], bytes):
                            raw_bytes = part[1]
                            break
                    if not raw_bytes:
                        continue

                    for cand in parse_domain_alert_email(raw_bytes):
                        if cand.domain not in seen_domains:
                            seen_domains.add(cand.domain)
                            candidates.append(cand)

                    if self.settings.imap_mark_as_read:
                        conn.store(msg_id, "+FLAGS", "\\Seen")

            logger.info(
                "IMAP Domaines (%s/%s) : %d email(s) traité(s), %d domaine(s) .fr extrait(s).",
                self.settings.imap_host,
                self.settings.imap_folder,
                len(processed_ids),
                len(candidates),
            )
            return candidates
        finally:
            if conn is not None:
                try:
                    conn.logout()
                except Exception:
                    pass

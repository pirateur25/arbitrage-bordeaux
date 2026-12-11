"""Lecteur du flux RSS officiel public Dealabs (`feedparser`).

100 % conforme CGU : consomme uniquement les flux XML RSS publics Dealabs
pour repérer les promos / erreurs de prix sur PC pré-montés gamer DDR5 / RTX / RX.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any

import feedparser
import httpx

from src.common.config import Settings
from src.pc_partout.models import RawListing


logger = logging.getLogger(__name__)

# Mots-clés d'inclusion : PC gamer fixe / tour / pré-monté / hardware DDR5 & RTX/RX
INCLUDE_KEYWORDS_RE = re.compile(
    r"\b("
    r"pc\s+(?:gamer|gaming|fixe|bureau|tour|mont[eé]|pr[eé]-?mont[eé])|"
    r"tour\s+(?:pc|gamer|gaming)|"
    r"rtx\s*(?:4070|4070\s*super|4070\s*ti|4080|4090|5070|5070\s*ti|5080|5090)|"
    r"rx\s*(?:7800|7900|9070)|"
    r"ddr5|"
    r"ryzen\s*[579]\s*(?:7500|7600|7700|7800x3d|9600|9700|9800x3d)|"
    r"b650|x670|b850"
    r")\b",
    re.IGNORECASE,
)

# Exclusions : laptops, consoles, écrans seuls, périphériques (non pertinents pour Part-Out tour)
EXCLUDE_KEYWORDS_RE = re.compile(
    r"\b("
    r"pc\s+portable|ordinateur\s+portable|laptop|notebook|macbook|chromebook|"
    r"ps5|playstation|xbox|nintendo\s+switch|steam\s+deck|rog\s+ally|"
    r"[eé]cran\s+pc|moniteur|clavier|souris|casque|fauteuil|chaise\s+gamer|"
    r"smartphone|iphone|tablette|ipad|t[eé]l[eé]viseur|tv\s+oled"
    r")\b",
    re.IGNORECASE,
)

PRICE_RE = re.compile(
    r"(?<!\d)(\d{1,3}(?:[\s\u00a0\u202f.]\d{3})+|\d{2,5})(?:[.,](\d{1,2}))?\s*(?:€|EUR\b)",
    re.IGNORECASE,
)

HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(raw: str) -> str:
    text = HTML_TAG_RE.sub(" ", raw or "")
    text = html.unescape(text)
    return " ".join(text.split())


def _extract_dealabs_price(entry: dict[str, Any], clean_title: str, clean_desc: str) -> float | None:
    # Champ structuré pepper:merchant / price si présent dans le flux Dealabs
    for key in ("pepper_merchant", "price"):
        val = entry.get(key)
        if isinstance(val, dict) and val.get("price"):
            parsed = _parse_price_str(str(val["price"]))
            if parsed is not None:
                return parsed
        elif isinstance(val, (str, int, float)):
            parsed = _parse_price_str(str(val))
            if parsed is not None:
                return parsed

    # Sinon extraction depuis le titre (prioritaire sur la description)
    for text in (clean_title, clean_desc):
        match = PRICE_RE.search(text)
        if match:
            int_part = re.sub(r"[\s\u00a0\u202f.]", "", match.group(1))
            dec_part = match.group(2)
            try:
                price = float(f"{int_part}.{dec_part}" if dec_part else int_part)
            except ValueError:
                continue
            if 50.0 <= price <= 15000.0:
                return price
    return None


def _parse_price_str(raw: str) -> float | None:
    cleaned = re.sub(r"[^\d.,]", "", raw).replace(",", ".")
    if not cleaned:
        return None
    try:
        val = float(cleaned)
        return val if 50.0 <= val <= 15000.0 else None
    except ValueError:
        return None


def is_relevant_pc_deal(title: str, description: str) -> bool:
    """Filtre strictement les deals PC fixes gamer / hardware DDR5 / RTX / RX."""
    combined = f"{title}\n{description}"
    if EXCLUDE_KEYWORDS_RE.search(title):
        return False
    if not INCLUDE_KEYWORDS_RE.search(combined):
        return False
    # Éviter un deal de jeu vidéo ou d'accessoire qui mentionnerait juste "RTX" en description
    if EXCLUDE_KEYWORDS_RE.search(combined) and not re.search(
        r"\b(pc\s+(?:gamer|fixe|tour|pr[eé]-?mont[eé])|ddr5|rtx\s*[45]0\d0|b650)\b",
        title,
        re.IGNORECASE,
    ):
        return False
    return True


def parse_dealabs_rss_xml(xml_content: str | bytes, feed_url: str = "") -> list[RawListing]:
    """Parse un flux XML RSS Dealabs et retourne les deals PC gamer filtrés."""
    parsed = feedparser.parse(xml_content)
    listings: list[RawListing] = []

    for entry in parsed.entries:
        title = _strip_html(str(entry.get("title", "")))
        summary = _strip_html(str(entry.get("summary") or entry.get("description") or ""))
        link = str(entry.get("link", "")).strip()
        published = str(entry.get("published") or entry.get("updated") or "").strip() or None

        if not title or not is_relevant_pc_deal(title, summary):
            continue

        price = _extract_dealabs_price(entry, title, summary)
        listings.append(
            RawListing(
                source="dealabs_rss",
                title=title,
                price_eur=price,
                location="France (Dealabs pré-monté / livraison)",
                postal_code="",
                description=summary,
                url=link,
                seller_type="pro",  # Un deal marchand Dealabs vient d'une boutique / e-commerçant
                published_at=published,
                raw_metadata={"feed_url": feed_url},
            )
        )

    return listings


class DealabsRSSReader:
    """Consomme les flux RSS officiels publics Dealabs via HTTP + `feedparser`."""

    def __init__(
        self,
        settings: Settings,
        *,
        timeout_seconds: float = 15.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self.timeout_seconds = timeout_seconds
        self._client = http_client

    def fetch_deals(self) -> list[RawListing]:
        """Récupère et filtre les deals récents sur l'ensemble des flux RSS configurés."""
        if not self.settings.dealabs_rss_enabled:
            return []

        results: list[RawListing] = []
        seen_urls: set[str] = set()
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=self.timeout_seconds,
            headers={
                "User-Agent": "ArbitrageBordeauxRSS/0.1 (+RSS reader conforme CGU)",
                "Accept": "application/rss+xml, application/xml, text/xml",
            },
            follow_redirects=True,
        )
        try:
            for url in self.settings.dealabs_rss_urls:
                try:
                    resp = client.get(url)
                    resp.raise_for_status()
                    batch = parse_dealabs_rss_xml(resp.content, feed_url=url)
                    for item in batch:
                        key = item.url or item.title
                        if key not in seen_urls:
                            seen_urls.add(key)
                            results.append(item)
                except httpx.HTTPError as exc:
                    logger.warning("Impossible de lire le flux RSS Dealabs %s : %s", url, exc)
            return results
        finally:
            if owns_client:
                client.close()


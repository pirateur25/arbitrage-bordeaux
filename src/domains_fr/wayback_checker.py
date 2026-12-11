"""Audit historique automatique via l'API publique officielle Wayback Machine CDX.

Endpoint officiel : https://web.archive.org/cdx/search/cdx
Rate-limiting poli, timeout propre, filtrage anti-spam déterministe (redirections 301/302
massives, chemins casino/pharma/adulte/crypto-scam, caractères CJK inattendus sur un `.fr`,
ruptures historiques brutales).
"""

from __future__ import annotations

import logging
import re
import time
from urllib.parse import unquote

import httpx

from src.domains_fr.models import WaybackAuditResult


logger = logging.getLogger(__name__)

WAYBACK_CDX_URL = "https://web.archive.org/cdx/search/cdx"

# Patterns anti-spam explicites sur les chemins URLs archivés
SPAM_CASINO_RE = re.compile(
    r"(?:^|[/\-_?.=&])(casino|poker|slot|slots|roulette|blackjack|jackpot|betting|"
    r"bookmaker|parions|bonus-sans-depot|jeux-d-argent|gambling|spin-free|bet365|1xbet)(?:$|[/\-_?.=&])",
    re.IGNORECASE,
)
SPAM_PHARMA_RE = re.compile(
    r"(?:^|[/\-_?.=&])(viagra|cialis|kamagra|levitra|phentermine|xanax|tramadol|"
    r"steroids?|anabolics?|pharmacy-online|acheter-viagra|generic-cialis|sildenafil)(?:$|[/\-_?.=&])",
    re.IGNORECASE,
)
SPAM_ADULT_RE = re.compile(
    r"(?:^|[/\-_?.=&])(porn|porno|xxx|escort|escorts|sex-?cam|webcam-?adult|"
    r"hentai|xvideos?|xnxx|milf|bdsm|sexe-gratuit|rencontre-sexe)(?:$|[/\-_?.=&])",
    re.IGNORECASE,
)
SPAM_CRYPTO_SCAM_RE = re.compile(
    r"(?:^|[/\-_?.=&])(airdrop-?claim|seed-?phrase|wallet-?connect-?claim|free-?bitcoin|"
    r"crypto-?doubler|hack-?account|warez|crack-?download|iptv-?gratuit|phishing)(?:$|[/\-_?.=&])",
    re.IGNORECASE,
)
# Caractères CJK / cyrilliques inattendus dans les URLs d'un domaine français `.fr`
UNEXPECTED_SCRIPT_RE = re.compile(
    r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\u0400-\u04ff]"
)
# Encodage UTF-8 typique de CJK dans les URLs (ex. %E4%B8..%E9%BF) même si mal décodé
RAW_CJK_PCT_RE = re.compile(r"%e[3-9]%[89ab][0-9a-f]%[89ab][0-9a-f]", re.IGNORECASE)

REDIRECT_STATUS_CODES = {"301", "302", "303", "307", "308"}


def analyze_cdx_rows(
    domain: str,
    cdx_rows: list[list[str]],
    *,
    redirect_threshold: float = 0.60,
) -> WaybackAuditResult:
    """Analyse déterministe des lignes JSON retournées par l'API Wayback CDX."""
    wayback_url = f"https://web.archive.org/web/*/{domain}"
    if not cdx_rows:
        return WaybackAuditResult(
            domain=domain,
            has_history=False,
            wayback_url=wayback_url,
        )

    # Retirer la ligne d'en-tête CDX si présente (`["timestamp", "original", ...]`)
    data_rows = cdx_rows
    if data_rows and data_rows[0] and str(data_rows[0][0]).lower() == "timestamp":
        data_rows = data_rows[1:]

    if not data_rows:
        return WaybackAuditResult(
            domain=domain,
            has_history=False,
            wayback_url=wayback_url,
        )

    years: list[int] = []
    redirect_count = 0
    valid_status_count = 0
    sample_urls: list[str] = []
    seen_urls: set[str] = set()

    casino_hits = 0
    pharma_hits = 0
    adult_hits = 0
    crypto_hits = 0
    cjk_hits = 0

    for row in data_rows:
        if len(row) < 3:
            continue
        ts = str(row[0]).strip()
        original_url = str(row[1]).strip()
        status_code = str(row[2]).strip()

        if len(ts) >= 4 and ts[:4].isdigit():
            years.append(int(ts[:4]))

        if status_code and status_code != "-":
            valid_status_count += 1
            if status_code in REDIRECT_STATUS_CODES:
                redirect_count += 1

        decoded_url = unquote(original_url)
        if original_url and original_url not in seen_urls and len(sample_urls) < 15:
            seen_urls.add(original_url)
            sample_urls.append(decoded_url[:140])

        if SPAM_CASINO_RE.search(decoded_url):
            casino_hits += 1
        if SPAM_PHARMA_RE.search(decoded_url):
            pharma_hits += 1
        if SPAM_ADULT_RE.search(decoded_url):
            adult_hits += 1
        if SPAM_CRYPTO_SCAM_RE.search(decoded_url):
            crypto_hits += 1
        if UNEXPECTED_SCRIPT_RE.search(decoded_url) or RAW_CJK_PCT_RE.search(original_url):
            cjk_hits += 1

    total = len(data_rows)
    unique_years = sorted(set(years))
    first_year = unique_years[0] if unique_years else None
    last_year = unique_years[-1] if unique_years else None
    active_years = len(unique_years)
    span_years = (last_year - first_year + 1) if (first_year and last_year) else 1
    continuity = round(min(1.0, active_years / max(span_years, 1)), 2)

    redirect_ratio = (
        round(redirect_count / valid_status_count, 3) if valid_status_count > 0 else 0.0
    )

    spam_flags: list[str] = []
    if casino_hits > 0:
        spam_flags.append(f"Spam Wayback détecté : URLs casino/gambling ({casino_hits} captures)")
    if pharma_hits > 0:
        spam_flags.append(f"Spam Wayback détecté : URLs pharma ({pharma_hits} captures)")
    if adult_hits > 0:
        spam_flags.append(f"Spam Wayback détecté : contenu adulte ({adult_hits} captures)")
    if crypto_hits > 0:
        spam_flags.append(f"Spam Wayback détecté : crypto-scam/warez ({crypto_hits} captures)")
    if cjk_hits > 0:
        spam_flags.append(
            f"Spam Wayback détecté : caractères CJK/cyrilliques inattendus sur un .fr ({cjk_hits} captures)"
        )
    if valid_status_count >= 5 and redirect_ratio >= redirect_threshold:
        spam_flags.append(
            f"Redirections 301/302 massives ({redirect_ratio * 100:.0f} % des captures)"
        )

    # Rupture historique brutale (trou >= 5 ans + reprise récente en redirections)
    if len(unique_years) >= 2:
        max_gap = max(
            unique_years[i + 1] - unique_years[i] for i in range(len(unique_years) - 1)
        )
        if max_gap >= 5 and redirect_ratio >= 0.35:
            spam_flags.append(
                f"Rupture historique suspecte (trou de {max_gap} ans + {redirect_ratio * 100:.0f} % redirections)"
            )

    return WaybackAuditResult(
        domain=domain,
        has_history=True,
        first_capture_year=first_year,
        last_capture_year=last_year,
        total_captures=total,
        active_years_count=active_years,
        continuity_score=continuity,
        redirect_ratio=redirect_ratio,
        sample_urls=sample_urls,
        spam_flags=spam_flags,
        is_spam=len(spam_flags) > 0,
        wayback_url=wayback_url,
    )


class WaybackChecker:
    """Client poli pour l'API publique Wayback Machine CDX (rate-limiting + timeout)."""

    def __init__(
        self,
        *,
        min_delay_seconds: float = 1.2,
        timeout_seconds: float = 15.0,
        max_rows: int = 250,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.min_delay_seconds = max(0.0, min_delay_seconds)
        self.timeout_seconds = timeout_seconds
        self.max_rows = max_rows
        self._client = http_client
        self._last_request_ts: float = 0.0

    def _respect_rate_limit(self) -> None:
        if self.min_delay_seconds <= 0.0:
            return
        elapsed = time.monotonic() - self._last_request_ts
        if self._last_request_ts > 0 and elapsed < self.min_delay_seconds:
            time.sleep(self.min_delay_seconds - elapsed)
        self._last_request_ts = time.monotonic()

    def check_domain(self, domain: str) -> WaybackAuditResult:
        """Interroge Wayback CDX pour un domaine `.fr` et retourne son audit anti-spam."""
        wayback_url = f"https://web.archive.org/web/*/{domain}"
        self._respect_rate_limit()

        params = [
            ("url", f"{domain}/*"),
            ("output", "json"),
            ("fl", "timestamp,original,statuscode,mimetype"),
            ("filter", "!mimetype:image/.*"),
            ("filter", "!mimetype:text/css"),
            ("filter", "!mimetype:application/javascript"),
            ("filter", "!mimetype:font/.*"),
            ("limit", str(self.max_rows)),
        ]

        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=self.timeout_seconds,
            headers={"User-Agent": "ArbitrageBordeauxWaybackAudit/0.1 (+polite CDX audit)"},
            follow_redirects=True,
        )
        try:
            resp = client.get(WAYBACK_CDX_URL, params=params)
            resp.raise_for_status()
            rows = resp.json()
            if not isinstance(rows, list):
                return WaybackAuditResult(
                    domain=domain,
                    has_history=False,
                    api_error="Réponse CDX inattendue",
                    wayback_url=wayback_url,
                )
            return analyze_cdx_rows(domain, rows)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Wayback CDX indisponible pour %s : %s", domain, exc)
            return WaybackAuditResult(
                domain=domain,
                has_history=False,
                api_error=str(exc),
                wayback_url=wayback_url,
            )
        finally:
            if owns_client:
                client.close()

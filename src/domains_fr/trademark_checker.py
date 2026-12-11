"""Audit Anti-Marque Déposée (INPI + heuristique stricte — zéro risque cybersquatting AFNIC/SYRELI).

Double couche :
  1. Heuristique déterministe instantanée contre les marques notoires FR / internationales
     et institutions protégées (respectant les frontières de mots pour éviter les faux positifs).
  2. Requête pluggable sur la recherche publique marques INPI (`data.inpi.fr`) avec filtrage
     des marques actives + génération systématique d'un lien 1-clic pré-rempli vers `data.inpi.fr`.

Tout domaine correspondant à une marque active/notoire reçoit `is_blocked=True` (RED FLAG BLOQUANT).
"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any, Callable
from urllib.parse import quote_plus

import httpx

from src.domains_fr.models import TrademarkAuditResult, TrademarkMatch


logger = logging.getLogger(__name__)

# Marques courtes (<= 4 car.) : vérifiées uniquement sur token EXACT (évite faux positifs)
SHORT_PROTECTED_BRANDS: set[str] = {
    "sfr",
    "axa",
    "edf",
    "bnp",
    "bmw",
    "nike",
    "ldlc",
    "orpi",
    "fnac",
    "maif",
    "sncf",
    "ratp",
    "lvmh",
    "dior",
    "gouv",
    "ikea",
    "meta",
    "uber",
    "ebay",
    "xbox",
    "audi",
    "visa",
    "sony",
    "zara",
    "free",
    "ovh",
    "gmf",
    "mma",
    "cic",
    "lcl",
    "amf",
    "cnil",
    "inpi",
    "afnic",
}

# Marques notoires (>= 5 car.) : vérifiées sur token exact OU sous-chaîne compacte
NOTORIOUS_BRANDS: set[str] = {
    "renault",
    "peugeot",
    "citroen",
    "dacia",
    "michelin",
    "orange",
    "bouygues",
    "carrefour",
    "leclerc",
    "auchan",
    "intermarche",
    "monoprix",
    "franprix",
    "decathlon",
    "leroymerlin",
    "castorama",
    "bricodepot",
    "bricorama",
    "bnpparibas",
    "societegenerale",
    "creditagricole",
    "caisseepargne",
    "banquepopulaire",
    "creditmutuel",
    "boursorama",
    "boursobank",
    "revolut",
    "qonto",
    "allianz",
    "macif",
    "matmut",
    "groupama",
    "generali",
    "chanel",
    "hermes",
    "vuitton",
    "louisvuitton",
    "cartier",
    "sephora",
    "loreal",
    "airbus",
    "airfrance",
    "engie",
    "totalenergies",
    "veolia",
    "vinci",
    "laposte",
    "chronopost",
    "colissimo",
    "mondialrelay",
    "ameli",
    "impots",
    "servicepublic",
    "franceconnect",
    "poleemploi",
    "francetravail",
    "leboncoin",
    "amazon",
    "google",
    "apple",
    "iphone",
    "microsoft",
    "windows",
    "facebook",
    "instagram",
    "whatsapp",
    "tiktok",
    "netflix",
    "spotify",
    "adidas",
    "samsung",
    "nvidia",
    "intel",
    "paypal",
    "stripe",
    "binance",
    "coinbase",
    "doctolib",
    "blablacar",
    "vinted",
    "ubereats",
    "deliveroo",
    "darty",
    "boulanger",
    "cdiscount",
    "manomano",
    "backmarket",
    "materielnet",
    "seloger",
    "century21",
    "laforet",
    "foncia",
    "nexity",
    "danone",
    "nestle",
    "cocacola",
    "mcdonalds",
    "starbucks",
    "tesla",
    "mercedes",
    "volkswagen",
    "toyota",
    "porsche",
    "ferrari",
    "playstation",
    "nintendo",
    "airbnb",
    "booking",
    "expedia",
    "tripadvisor",
    "shopify",
    "wordpress",
    "cloudflare",
    "anthropic",
    "openai",
}

ACTIVE_STATUS_RE = re.compile(
    r"(enregistr|publi|renouvel|activ|registered|valid|demande\s+d[eé]pos|vigueur)",
    re.IGNORECASE,
)
INACTIVE_STATUS_RE = re.compile(
    r"(radi|expir|rejet|retir|annul|d[eé]chu|abandoned|expired|cancelled|refus)",
    re.IGNORECASE,
)


def _normalize_text(text: str) -> str:
    norm = unicodedata.normalize("NFKD", (text or "").lower())
    norm = "".join(ch for ch in norm if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "", norm)


def extract_domain_radical(domain: str) -> str:
    """Extrait le radical sans l'extension `.fr` (ex. `credit-immo.fr` -> `credit-immo`)."""
    low = (domain or "").strip().lower()
    if low.endswith(".fr"):
        return low[:-3]
    return low.split(".")[0]


def build_inpi_search_url(radical: str) -> str:
    """Construit le lien direct 1-clic pré-rempli vers `data.inpi.fr` (marques)."""
    query = radical.replace("-", " ").strip()
    return f"https://data.inpi.fr/recherche?q={quote_plus(query)}&type=brands"


def check_notorious_trademarks(domain: str) -> list[TrademarkMatch]:
    """Couche 1 : détection déterministe de marques notoires et institutions protégées."""
    radical = extract_domain_radical(domain)
    tokens = [t for t in re.split(r"[^a-z0-9]+", radical) if t]
    compact = "".join(tokens)

    matches: list[TrademarkMatch] = []
    seen_brands: set[str] = set()

    for tok in tokens:
        if tok in SHORT_PROTECTED_BRANDS and tok not in seen_brands:
            seen_brands.add(tok)
            matches.append(
                TrademarkMatch(
                    brand_name=tok.upper(),
                    status="active_notorious",
                    source="heuristic_notorious",
                    details=f"Terme protégé / marque notoire détectée dans le domaine ({tok})",
                )
            )
        if tok in NOTORIOUS_BRANDS and tok not in seen_brands:
            seen_brands.add(tok)
            matches.append(
                TrademarkMatch(
                    brand_name=tok.capitalize(),
                    status="active_notorious",
                    source="heuristic_notorious",
                    details=f"Marque notoire détectée dans le domaine ({tok})",
                )
            )

    # Vérifier aussi les marques composées sans tiret (ex. `promo-leroymerlin.fr` ou `rdvdoctolib.fr`)
    for brand in NOTORIOUS_BRANDS:
        if len(brand) >= 6 and brand in compact and brand not in seen_brands:
            seen_brands.add(brand)
            matches.append(
                TrademarkMatch(
                    brand_name=brand.capitalize(),
                    status="active_notorious",
                    source="heuristic_notorious",
                    details=f"Marque notoire contenue dans le radical ({brand})",
                )
            )

    return matches


def _extract_inpi_records(payload: Any) -> list[dict[str, Any]]:
    """Extrait la liste brute de résultats depuis les formats JSON possibles de l'API INPI."""
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if not isinstance(payload, dict):
        return []

    # Format Elastic/INPI courant : result.hits.hits -> [_source]
    result = payload.get("result")
    if isinstance(result, dict):
        hits_obj = result.get("hits")
        if isinstance(hits_obj, dict) and isinstance(hits_obj.get("hits"), list):
            extracted: list[dict[str, Any]] = []
            for h in hits_obj["hits"]:
                if isinstance(h, dict):
                    extracted.append(h.get("_source") if isinstance(h.get("_source"), dict) else h)
            return extracted

    for key in ("brands", "results", "hits", "items", "data"):
        val = payload.get(key)
        if isinstance(val, list):
            return [r for r in val if isinstance(r, dict)]
    return []


def parse_inpi_response(domain: str, payload: Any) -> list[TrademarkMatch]:
    """Filtre les marques INPI actives correspondant exactement au radical du domaine."""
    radical = extract_domain_radical(domain)
    compact_radical = _normalize_text(radical)
    tokens = [t for t in re.split(r"[^a-z0-9]+", radical) if len(t) >= 4]
    records = _extract_inpi_records(payload)

    matches: list[TrademarkMatch] = []
    seen: set[str] = set()

    for rec in records:
        raw_name = (
            rec.get("markName")
            or rec.get("nom")
            or rec.get("name")
            or rec.get("brandName")
            or rec.get("libelle")
            or ""
        )
        if not raw_name:
            continue

        status_raw = str(
            rec.get("status")
            or rec.get("statut")
            or rec.get("etat")
            or rec.get("markCurrentStatusCode")
            or "Enregistrée"
        )
        if INACTIVE_STATUS_RE.search(status_raw):
            continue
        if status_raw and not ACTIVE_STATUS_RE.search(status_raw):
            # Si statut inconnu mais non radié, rester prudent uniquement sur match exact
            pass

        norm_brand = _normalize_text(str(raw_name))
        if not norm_brand:
            continue

        # Match bloquant si le nom de marque actif est identique au radical complet
        # OU si le domaine n'a qu'un seul mot qui correspond exactement à la marque
        is_exact_radical = norm_brand == compact_radical
        is_single_token_match = len(tokens) == 1 and norm_brand == tokens[0]
        if not (is_exact_radical or is_single_token_match):
            continue

        if norm_brand in seen:
            continue
        seen.add(norm_brand)

        classes_raw = rec.get("niceClasses") or rec.get("classes") or []
        nice_classes = [str(c) for c in classes_raw] if isinstance(classes_raw, list) else []

        matches.append(
            TrademarkMatch(
                brand_name=str(raw_name).strip(),
                status=status_raw,
                source="inpi_api",
                nice_classes=nice_classes,
                details=f"Marque INPI active exacte ({status_raw})",
            )
        )

    return matches


class TrademarkChecker:
    """Vérificateur anti-marque déposée (Heuristique stricte + API publique INPI pluggable)."""

    def __init__(
        self,
        *,
        api_enabled: bool = True,
        api_url: str = "https://data.inpi.fr/search",
        timeout_seconds: float = 10.0,
        http_client: httpx.Client | None = None,
        custom_provider: Callable[[str], list[TrademarkMatch]] | None = None,
    ) -> None:
        self.api_enabled = api_enabled
        self.api_url = api_url
        self.timeout_seconds = timeout_seconds
        self._client = http_client
        self._custom_provider = custom_provider

    def _query_inpi_api(self, domain: str, radical: str) -> tuple[list[TrademarkMatch], bool, str | None]:
        if self._custom_provider is not None:
            return self._custom_provider(domain), True, None
        if not self.api_enabled:
            return [], False, None

        query_term = radical.replace("-", " ").strip()
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=self.timeout_seconds,
            headers={
                "User-Agent": "ArbitrageBordeauxINPICheck/0.1 (+conforme CGU)",
                "Accept": "application/json",
            },
            follow_redirects=True,
        )
        try:
            resp = client.get(
                self.api_url,
                params={"q": query_term, "type": "brands", "size": "15"},
            )
            resp.raise_for_status()
            payload = resp.json()
            return parse_inpi_response(domain, payload), True, None
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("API publique INPI non joignable pour %s : %s", domain, exc)
            return [], False, str(exc)
        finally:
            if owns_client:
                client.close()

    def check_domain(self, domain: str) -> TrademarkAuditResult:
        """Exécute l'audit anti-marque complet et retourne un verdict bloquant le cas échéant."""
        radical = extract_domain_radical(domain)
        inpi_url = build_inpi_search_url(radical)

        # Couche 1 : heuristique stricte marques notoires
        heuristic_matches = check_notorious_trademarks(domain)

        # Couche 2 : recherche publique INPI (si non déjà bloqué ou pour enrichissement)
        api_matches: list[TrademarkMatch] = []
        api_checked = False
        api_error: str | None = None
        if not heuristic_matches:
            api_matches, api_checked, api_error = self._query_inpi_api(domain, radical)

        all_matches = [*heuristic_matches, *api_matches]
        blocking_reasons = [
            f"MARQUE DÉPOSÉE BLOQUANTE ({m.brand_name}) : {m.details}"
            for m in all_matches
        ]

        return TrademarkAuditResult(
            domain=domain,
            radical=radical,
            is_blocked=len(all_matches) > 0,
            matches=all_matches,
            blocking_reasons=blocking_reasons,
            inpi_search_url=inpi_url,
            api_checked=api_checked,
            api_error=api_error,
        )

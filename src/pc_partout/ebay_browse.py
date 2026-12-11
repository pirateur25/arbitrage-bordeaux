"""Client officiel eBay Browse API (optionnel, prêt à activer — 5 000 appels/jour gratuits).

100 % conforme CGU : utilise exclusivement l'API REST officielle eBay Browse
(OAuth2 Client Credentials) pour calculer un proxy légal de cote vendue :
  cote_vendue_proxy = 10e percentile des offres actives "Achat immédiat" (FIXED_PRICE) × 0,88 (-12 %).
"""

from __future__ import annotations

import base64
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from src.common.config import Settings
from src.common.db import ArbitrageDB


logger = logging.getLogger(__name__)

EBAY_OAUTH_URL = "https://api.ebay.com/identity/v1/oauth2/token"
EBAY_BROWSE_SEARCH_URL = "https://api.ebay.com/buy/browse/v1/item_summary/search"
EBAY_PC_COMPONENTS_CATEGORY = "175673"

NOISE_TITLE_RE = re.compile(
    r"\b(pour\s+pi[eè]ces|bo[iî]te\s+vide|box\s+only|empty\s+box|hs|hors\s+service|"
    r"d[eé]fectueu\w*|en\s+panne|for\s+parts|broken|faulty|coolers?\s+only|ventilateur\s+seul)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class EbayMarketProxy:
    """Résultat du proxy légal de cote vendue eBay Browse API."""

    query: str
    category_id: str
    sample_size: int
    p10_active_bin_eur: float
    estimated_sold_proxy_eur: float  # p10 × (1 - 0.12)
    min_active_eur: float
    median_active_eur: float


def compute_percentile(sorted_values: list[float], pct: float) -> float:
    """Calcule le percentile linéaire `pct` (0-100) sur une liste triée non vide."""
    if not sorted_values:
        raise ValueError("La liste de prix ne peut pas être vide.")
    if len(sorted_values) == 1:
        return sorted_values[0]
    k = (len(sorted_values) - 1) * (pct / 100.0)
    low = int(k)
    high = min(low + 1, len(sorted_values) - 1)
    weight = k - low
    return sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight


def calculate_sold_proxy_from_summaries(
    query: str,
    item_summaries: list[dict[str, Any]],
    *,
    category_id: str = EBAY_PC_COMPONENTS_CATEGORY,
    discount_pct: float = 0.12,
    min_price_eur: float = 20.0,
) -> EbayMarketProxy | None:
    """Calcule le proxy légal (10e percentile des offres actives BIN moins 12 %)."""
    prices: list[float] = []
    for item in item_summaries:
        title = str(item.get("title", ""))
        if NOISE_TITLE_RE.search(title):
            continue
        buying_options = item.get("buyingOptions") or []
        if buying_options and "FIXED_PRICE" not in buying_options:
            continue

        price_obj = item.get("price") or {}
        if price_obj.get("currency") not in (None, "EUR"):
            continue
        try:
            base_price = float(price_obj["value"])
        except (KeyError, TypeError, ValueError):
            continue

        # Ajouter les frais de port si renseignés en EUR
        shipping_eur = 0.0
        shipping_opts = item.get("shippingOptions") or []
        if shipping_opts and isinstance(shipping_opts[0], dict):
            sc = shipping_opts[0].get("shippingCost") or {}
            if sc.get("currency") in (None, "EUR") and sc.get("value") is not None:
                try:
                    shipping_eur = float(sc["value"])
                except (TypeError, ValueError):
                    shipping_eur = 0.0

        total = round(base_price + shipping_eur, 2)
        if total >= min_price_eur:
            prices.append(total)

    if not prices:
        return None

    prices.sort()
    p10 = round(compute_percentile(prices, 10.0), 2)
    median = round(compute_percentile(prices, 50.0), 2)
    proxy = round(p10 * (1.0 - discount_pct), 2)

    return EbayMarketProxy(
        query=query,
        category_id=category_id,
        sample_size=len(prices),
        p10_active_bin_eur=p10,
        estimated_sold_proxy_eur=proxy,
        min_active_eur=prices[0],
        median_active_eur=median,
    )


class EbayBrowseClient:
    """Client officiel eBay Browse API avec cache token OAuth2 et respect du quota 5 000/j."""

    def __init__(
        self,
        settings: Settings,
        *,
        db: ArbitrageDB | None = None,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 12.0,
    ) -> None:
        self.settings = settings
        self.db = db
        self._client = http_client
        self.timeout_seconds = timeout_seconds
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0

    @property
    def is_ready(self) -> bool:
        return bool(
            self.settings.ebay_api_enabled
            and self.settings.ebay_client_id
            and self.settings.ebay_client_secret
        )

    def _get_token(self, client: httpx.Client) -> str:
        now = time.time()
        if self._access_token and now < self._token_expires_at - 60:
            return self._access_token

        raw_creds = f"{self.settings.ebay_client_id}:{self.settings.ebay_client_secret}".encode("utf-8")
        basic = base64.b64encode(raw_creds).decode("ascii")
        resp = client.post(
            EBAY_OAUTH_URL,
            headers={
                "Authorization": f"Basic {basic}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={
                "grant_type": "client_credentials",
                "scope": "https://api.ebay.com/oauth/api_scope",
            },
        )
        resp.raise_for_status()
        payload = resp.json()
        self._access_token = str(payload["access_token"])
        expires_in = int(payload.get("expires_in", 7200))
        self._token_expires_at = now + expires_in
        return self._access_token

    def get_sold_price_proxy(
        self,
        query: str,
        *,
        category_id: str = EBAY_PC_COMPONENTS_CATEGORY,
        limit: int = 50,
    ) -> EbayMarketProxy | None:
        """Interroge eBay Browse API (offres actives BIN) et retourne le proxy `p10 - 12 %`."""
        if not self.is_ready:
            logger.debug("eBay Browse API désactivée ou non configurée.")
            return None

        if self.db is not None:
            used = self.db.get_daily_api_calls("ebay_browse")
            if used >= self.settings.ebay_daily_call_limit:
                logger.warning(
                    "Quota quotidien eBay Browse API atteint (%s/%s).",
                    used,
                    self.settings.ebay_daily_call_limit,
                )
                return None

        owns_client = self._client is None
        client = self._client or httpx.Client(timeout=self.timeout_seconds)
        try:
            token = self._get_token(client)
            resp = client.get(
                EBAY_BROWSE_SEARCH_URL,
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-EBAY-C-MARKETPLACE-ID": self.settings.ebay_marketplace_id,
                },
                params={
                    "q": query,
                    "category_ids": category_id,
                    "filter": "buyingOptions:{FIXED_PRICE},conditions:{USED|OPEN_BOX|SELLER_REFURBISHED}",
                    "limit": str(min(max(limit, 10), 200)),
                },
            )
            resp.raise_for_status()
            if self.db is not None:
                self.db.increment_daily_api_calls("ebay_browse", 1)

            data = resp.json()
            summaries = data.get("itemSummaries") or []
            return calculate_sold_proxy_from_summaries(
                query=query,
                item_summaries=summaries,
                category_id=category_id,
            )
        finally:
            if owns_client:
                client.close()


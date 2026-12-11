"""Tests unitaires du client officiel eBay Browse API (proxy légal 10e percentile BIN - 12 %)."""

from __future__ import annotations

import httpx

from src.common.config import Settings
from src.common.db import ArbitrageDB
from src.pc_partout.ebay_browse import (
    EbayBrowseClient,
    calculate_sold_proxy_from_summaries,
)


def test_sold_proxy_10th_percentile_minus_12_percent_filters_noise() -> None:
    summaries = [
        {"title": "Kit DDR5 32Go 6000 MHz BOITE VIDE", "buyingOptions": ["FIXED_PRICE"], "price": {"value": "15.00", "currency": "EUR"}},
        {"title": "RAM DDR5 32Go HS pour pièces", "buyingOptions": ["FIXED_PRICE"], "price": {"value": "40.00", "currency": "EUR"}},
        {"title": "DDR5 32Go 6000 Enchère", "buyingOptions": ["AUCTION"], "price": {"value": "100.00", "currency": "EUR"}},
        # 5 offres actives valides (prix + port) : 300, 320, 340, 360, 400
        {"title": "Corsair DDR5 32Go 6000", "buyingOptions": ["FIXED_PRICE"], "price": {"value": "295.00", "currency": "EUR"}, "shippingOptions": [{"shippingCost": {"value": "5.00", "currency": "EUR"}}]},
        {"title": "G.Skill DDR5 32Go 6000", "buyingOptions": ["FIXED_PRICE"], "price": {"value": "320.00", "currency": "EUR"}},
        {"title": "Kingston DDR5 32Go 6000", "buyingOptions": ["FIXED_PRICE"], "price": {"value": "340.00", "currency": "EUR"}},
        {"title": "Crucial DDR5 32Go 6000", "buyingOptions": ["FIXED_PRICE"], "price": {"value": "360.00", "currency": "EUR"}},
        {"title": "Corsair Dominator DDR5 32Go", "buyingOptions": ["FIXED_PRICE"], "price": {"value": "400.00", "currency": "EUR"}},
    ]

    proxy = calculate_sold_proxy_from_summaries("DDR5 32Go 6000", summaries)
    assert proxy is not None
    assert proxy.sample_size == 5
    # 10e percentile linéaire de [300, 320, 340, 360, 400] : index 0.4 -> 300 + 0.4*20 = 308.00 €
    assert proxy.p10_active_bin_eur == 308.00
    # Proxy légal = 308.00 * 0.88 = 271.04 €
    assert proxy.estimated_sold_proxy_eur == 271.04
    assert proxy.median_active_eur == 340.00


def test_ebay_browse_client_oauth_search_and_daily_quota() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "oauth2/token" in str(request.url):
            return httpx.Response(200, json={"access_token": "fake_tok", "expires_in": 7200})
        assert request.headers["Authorization"] == "Bearer fake_tok"
        assert request.headers["X-EBAY-C-MARKETPLACE-ID"] == "EBAY_FR"
        return httpx.Response(
            200,
            json={
                "itemSummaries": [
                    {"title": "Corsair DDR5 32Go 6000", "buyingOptions": ["FIXED_PRICE"], "price": {"value": "340.00", "currency": "EUR"}},
                    {"title": "G.Skill DDR5 32Go 6000", "buyingOptions": ["FIXED_PRICE"], "price": {"value": "350.00", "currency": "EUR"}},
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    settings = Settings(
        ebay_api_enabled=True,
        ebay_client_id="cid",
        ebay_client_secret="csec",
        ebay_daily_call_limit=1,
    )
    with ArbitrageDB(":memory:") as db, httpx.Client(transport=transport) as http_client:
        client = EbayBrowseClient(settings=settings, db=db, http_client=http_client)
        res1 = client.get_sold_price_proxy("DDR5 32Go 6000")
        assert res1 is not None
        assert db.get_daily_api_calls("ebay_browse") == 1

        # Deuxième appel bloqué par le quota journalier simulé (limit=1)
        res2 = client.get_sold_price_proxy("DDR5 32Go 6000")
        assert res2 is None


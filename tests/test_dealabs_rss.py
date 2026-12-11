"""Tests unitaires du lecteur RSS officiel public Dealabs (`dealabs_rss.py`)."""

from __future__ import annotations

import httpx

from src.common.config import Settings
from src.pc_partout.dealabs_rss import DealabsRSSReader, parse_dealabs_rss_xml


SAMPLE_DEALABS_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Dealabs - Ordinateurs fixes</title>
    <item>
      <title>PC Fixe Gamer RTX 5070 12 Go + Ryzen 7 7700X + 32 Go DDR5 6000 MHz - 999€</title>
      <link>https://www.dealabs.com/bons-plans/pc-fixe-rtx-5070-ddr5-3120456</link>
      <description><![CDATA[<p>Tour pré-montée MemoryPC : RTX 5070, 32 Go DDR5, B650, alim 750W Gold, SSD 1 To à 999 €.</p>]]></description>
      <pubDate>Thu, 10 Dec 2026 17:30:00 +0100</pubDate>
    </item>
    <item>
      <title>PC Portable Lenovo Legion RTX 4070 16" - 1199€</title>
      <link>https://www.dealabs.com/bons-plans/laptop-legion-1111</link>
      <description>Ordinateur portable gamer 16 pouces.</description>
    </item>
    <item>
      <title>Console PlayStation 5 Slim Edition Standard - 449€</title>
      <link>https://www.dealabs.com/bons-plans/ps5-slim-2222</link>
      <description>Console PS5 neuve.</description>
    </item>
    <item>
      <title>Écran PC 27" OLED 240Hz - 499€</title>
      <link>https://www.dealabs.com/bons-plans/ecran-oled-3333</link>
      <description>Moniteur gaming compatible G-Sync RTX.</description>
    </item>
    <item>
      <title>Kit RAM DDR5 Corsair Vengeance 32 Go (2x16 Go) 6000 MHz CL30 - 189,90 €</title>
      <link>https://www.dealabs.com/bons-plans/ram-ddr5-32go-4444</link>
      <description>Erreur de prix sur kit DDR5 32 Go 6000 MHz.</description>
    </item>
  </channel>
</rss>
"""


def test_parse_dealabs_rss_filters_only_pc_and_ddr5_hardware() -> None:
    deals = parse_dealabs_rss_xml(SAMPLE_DEALABS_RSS, feed_url="https://www.dealabs.com/rss/groupe/ordinateurs-fixes")
    assert len(deals) == 2

    pc_deal = deals[0]
    assert pc_deal.source == "dealabs_rss"
    assert pc_deal.price_eur == 999.0
    assert "RTX 5070" in pc_deal.title
    assert pc_deal.url == "https://www.dealabs.com/bons-plans/pc-fixe-rtx-5070-ddr5-3120456"

    ram_deal = deals[1]
    assert ram_deal.price_eur == 189.90
    assert "DDR5" in ram_deal.title


def test_dealabs_rss_reader_with_mock_http_client() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=SAMPLE_DEALABS_RSS.encode("utf-8"))

    transport = httpx.MockTransport(handler)
    settings = Settings(
        dealabs_rss_enabled=True,
        dealabs_rss_urls=["https://www.dealabs.com/rss/groupe/ordinateurs-fixes"],
    )
    with httpx.Client(transport=transport) as client:
        reader = DealabsRSSReader(settings=settings, http_client=client)
        deals = reader.fetch_deals()

    assert len(deals) == 2
    assert deals[0].price_eur == 999.0


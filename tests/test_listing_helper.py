"""Tests unitaires du générateur de brouillons SEO (`listing_helper.py`)."""

from __future__ import annotations

from types import SimpleNamespace

from src.pc_partout.listing_helper import (
    ResaleListingDrafts,
    enforce_ebay_title_limit,
    generate_resale_drafts,
)


def test_enforce_ebay_title_limit_strictly_under_80_chars() -> None:
    very_long = (
        "Kit Mémoire RAM Corsair Vengeance DDR5 32 Go 2x16 Go 6000 MHz CL30 AMD EXPO Intel XMP Testé OK Envoi 24h"
    )
    limited = enforce_ebay_title_limit(very_long)
    assert len(limited) <= 80
    assert limited.startswith("Kit Mémoire RAM Corsair Vengeance")


def test_generate_offline_drafts() -> None:
    drafts = generate_resale_drafts(
        component="Kit RAM DDR5 Corsair Vengeance",
        specs="32 Go (2x16 Go) 6000 MHz CL30",
        target_price_eur=310.0,
        offline=True,
    )
    assert len(drafts.ebay_title) <= 80
    assert "Mondial Relay" in drafts.ebay_description
    assert "Bordeaux" in drafts.lbc_description
    assert drafts.negotiation_floor_eur == 285.20


def test_generate_drafts_via_mocked_gemini_truncates_oversized_title() -> None:
    raw_draft = ResaleListingDrafts(
        ebay_title="A" * 45 + " " + "B" * 50,  # 96 caractères -> doit être tronqué <= 80
        ebay_description="Description eBay Pro #175673",
        ebay_suggested_price_eur=315.0,
        lbc_title="RAM DDR5 32 Go 6000 MHz Bordeaux",
        lbc_description="Remise en main propre Talence / Bordeaux",
        lbc_suggested_price_eur=310.0,
        negotiation_floor_eur=290.0,
    )

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            return SimpleNamespace(parsed=raw_draft, text=raw_draft.model_dump_json())

    drafts = generate_resale_drafts(
        component="RAM DDR5",
        specs="32 Go 6000 MHz",
        target_price_eur=310.0,
        genai_client=SimpleNamespace(models=FakeModels()),
        offline=False,
    )
    assert len(drafts.ebay_title) <= 80
    assert drafts.ebay_suggested_price_eur == 315.0


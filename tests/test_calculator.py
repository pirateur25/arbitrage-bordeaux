"""Tests unitaires du calculateur financier & fiscal déterministe (France Décembre 2026)."""

from __future__ import annotations

import pytest

from src.common.config import Settings
from src.pc_partout.calculator import (
    calculate_financials,
    detect_deterministic_red_flags,
    evaluate_listing,
)
from src.pc_partout.models import ComponentEstimate, PCPartsEstimate, RawListing


def _sample_rtx4070s_ddr5_estimate(confidence: int = 9) -> PCPartsEstimate:
    return PCPartsEstimate(
        gpu="RTX 4070 Super 12 Go",
        ram="32 Go DDR5 6000 MHz",
        ram_type="DDR5",
        cpu="Ryzen 7 7800X3D",
        motherboard="MSI B650 Tomahawk",
        psu="750W Gold",
        case_model="Boîtier airflow",
        ssd_storage="SSD NVMe 1 To",
        components=[
            ComponentEstimate(
                category="gpu",
                model_name="RTX 4070 Super",
                conservative_price_eur=490.0,
                high_price_eur=530.0,
            ),
            ComponentEstimate(
                category="ram_ddr5",
                model_name="DDR5 32 Go 6000 MHz",
                conservative_price_eur=290.0,
                high_price_eur=330.0,
            ),
            ComponentEstimate(
                category="cpu_mb_bundle",
                model_name="Ryzen 7 7800X3D + B650",
                conservative_price_eur=370.0,
                high_price_eur=410.0,
            ),
            ComponentEstimate(
                category="residual_block",
                model_name="Boîtier + Alim 750W Gold + SSD 1 To",
                conservative_price_eur=140.0,
                high_price_eur=170.0,
            ),
        ],
        confidence_0_to_10=confidence,
        red_flags=[],
    )


def test_exact_financial_math_acre_free_shipping() -> None:
    """Vérifie au centime près : eBay 9,42 % + 0,42 €, Mondial Relay, URSSAF 9,415 %, PA_max 63 %."""
    settings = Settings(urssaf_rate=0.09415, ebay_charge_shipping_to_buyer=False)
    est = _sample_rtx4070s_ddr5_estimate()

    fin = calculate_financials(asking_price_eur=800.0, estimate=est, settings=settings)

    # Somme conservatrice = 490 + 290 + 370 + 140 = 1290.00 €
    assert fin.sum_conservative_eur == 1290.00
    # PA_max = 0.63 * 1290 = 812.70 €
    assert fin.pa_max_eur == 812.70
    assert fin.margin_vs_pa_max_eur == 12.70

    # CA brut = 1290.00 € (franco de port)
    assert fin.ca_brut_eur == 1290.00

    # Frais eBay Pro TTC :
    # - RAM DDR5 (290 €) : 290 * 0.0942 + 0.42 = 27.318 + 0.42 = 27.74 €
    # - Bundle CPU/CM (370 €) : 370 * 0.0942 + 0.42 = 34.854 + 0.42 = 35.27 €
    # Total frais eBay TTC = 27.74 + 35.27 = 63.01 €
    assert fin.ebay_fees_ttc_eur == 63.01

    # Ports Mondial Relay : RAM 4.15 € + Bundle CPU/CM 5.99 € = 10.14 €
    assert fin.shipping_costs_eur == 10.14

    # URSSAF ACRE 2026 (9,415 % sur 100 % du CA brut) : 1290 * 0.09415 = 121.4535 -> 121.45 €
    assert fin.urssaf_eur == 121.45

    # Bénéfice net = 1290.00 - 800.00 - 63.01 - 10.14 - 121.45 = 295.40 €
    assert fin.net_profit_eur == 295.40
    assert fin.has_ssd_nvme is True
    assert fin.ssd_warning is not None


def test_exact_financial_math_buyer_pays_shipping_included_in_ca_and_urssaf() -> None:
    """Quand le port est facturé à l'acheteur, il entre dans le CA brut, la base eBay ET la base URSSAF."""
    settings = Settings(urssaf_rate=0.09415, ebay_charge_shipping_to_buyer=True)
    est = _sample_rtx4070s_ddr5_estimate()

    fin = calculate_financials(asking_price_eur=800.0, estimate=est, settings=settings)

    # CA brut = 1290 + 4.15 + 5.99 = 1300.14 €
    assert fin.ca_brut_eur == 1300.14
    # eBay RAM : (290 + 4.15) * 0.0942 + 0.42 = 27.70893 + 0.42 = 28.13 €
    # eBay Bundle : (370 + 5.99) * 0.0942 + 0.42 = 35.418258 + 0.42 = 35.84 €
    # Total eBay = 63.97 €
    assert fin.ebay_fees_ttc_eur == 63.97
    assert fin.shipping_costs_eur == 10.14
    # URSSAF = 1300.14 * 0.09415 = 122.408181 -> 122.41 €
    assert fin.urssaf_eur == 122.41
    # Net = 1300.14 - 800 - 63.97 - 10.14 - 122.41 = 303.62 €
    assert fin.net_profit_eur == 303.62


def test_post_acre_and_versement_liberatoire_rates() -> None:
    """Vérifie le taux URSSAF post-ACRE (12,415 %) + versement libératoire (+1 % = 13,415 %)."""
    settings = Settings(urssaf_rate=0.12415, versement_liberatoire=True)
    assert settings.effective_urssaf_rate == pytest.approx(0.13415)

    est = _sample_rtx4070s_ddr5_estimate()
    fin = calculate_financials(asking_price_eur=800.0, estimate=est, settings=settings)
    # 1290 * 0.13415 = 173.0535 -> 173.05 €
    assert fin.urssaf_eur == 173.05
    # Net = 1290 - 800 - 63.01 - 10.14 - 173.05 = 243.80 €
    assert fin.net_profit_eur == 243.80


def test_cpu_and_motherboard_auto_bundled_single_ebay_sale() -> None:
    """CPU et Carte mère extraits séparément doivent être regroupés en 1 vente eBay Pro."""
    est = PCPartsEstimate(
        gpu="RTX 4070",
        cpu="Ryzen 7 7700X",
        motherboard="ASUS B650",
        ram_type="DDR5",
        components=[
            ComponentEstimate(category="cpu", model_name="Ryzen 7 7700X", conservative_price_eur=190.0, high_price_eur=220.0),
            ComponentEstimate(category="motherboard", model_name="ASUS B650", conservative_price_eur=100.0, high_price_eur=120.0),
        ],
        confidence_0_to_10=8,
    )
    fin = calculate_financials(asking_price_eur=150.0, estimate=est)
    assert len(fin.priced_components) == 1
    assert fin.priced_components[0].category == "cpu_mb_bundle"
    assert fin.priced_components[0].conservative_price_eur == 290.0
    # 1 seule vente eBay : 290 * 0.0942 + 0.42 = 27.74 € et 1 seul port 5.99 €
    assert fin.ebay_fees_ttc_eur == 27.74
    assert fin.shipping_costs_eur == 5.99


def test_ssd_nvme_anti_overvaluation_cap() -> None:
    """Règle SSD NVMe fin 2026 : un SSD 1 To surévalué à 95 € est plafonné à 45 €."""
    est = PCPartsEstimate(
        gpu="RTX 4070",
        ssd_storage="SSD NVMe 1 To",
        components=[
            ComponentEstimate(
                category="ssd_nvme",
                model_name="Samsung 990 Pro SSD NVMe 1 To",
                conservative_price_eur=95.0,
                high_price_eur=110.0,
            ),
        ],
        confidence_0_to_10=8,
    )
    fin = calculate_financials(asking_price_eur=20.0, estimate=est)
    assert fin.priced_components[0].conservative_price_eur == 45.0
    assert fin.has_ssd_nvme is True
    assert "NAND" in (fin.ssd_warning or "")


def test_strict_alert_gates_profit_and_confidence() -> None:
    """Aucune alerte si bénéfice_net < 180 € OU confidence < 7."""
    listing_ok = RawListing(
        source="leboncoin_imap",
        title="PC Gamer RTX 4070 Super DDR5",
        price_eur=800.0,
        description="RTX 4070 Super, Ryzen 7 7800X3D, 32 Go DDR5 6000 MHz, B650, alim 750W Gold.",
    )
    ev_pass = evaluate_listing(listing=listing_ok, estimate=_sample_rtx4070s_ddr5_estimate(confidence=7))
    assert ev_pass.should_alert is True
    assert ev_pass.financials.net_profit_eur == 295.40

    # Confiance 6 -> rejeté malgré 295,40 € de gain net
    ev_low_conf = evaluate_listing(listing=listing_ok, estimate=_sample_rtx4070s_ddr5_estimate(confidence=6))
    assert ev_low_conf.should_alert is False
    assert any("confiance" in r.lower() for r in ev_low_conf.rejection_reasons)

    # Prix trop élevé (950 € -> net = 145,40 € < 180 €) -> rejeté malgré confiance 9
    listing_expensive = listing_ok.model_copy(update={"price_eur": 950.0})
    ev_low_profit = evaluate_listing(listing=listing_expensive, estimate=_sample_rtx4070s_ddr5_estimate(confidence=9))
    assert ev_low_profit.should_alert is False
    assert ev_low_profit.financials.net_profit_eur == 145.40
    assert any("bénéfice net" in r.lower() for r in ev_low_profit.rejection_reasons)


def test_deterministic_red_flags_detection() -> None:
    """Détecte automatiquement PC sans GPU, DDR4, annonce pro LBC, HS, description floue et prix suspect."""
    listing = RawListing(
        source="leboncoin_imap",
        title="Tour bureau boutique pro DDR4 ne s'allume plus",
        price_eur=100.0,
        description="Voir photos.",
        seller_type="pro",
    )
    est = PCPartsEstimate(
        gpu=None,
        ram="32 Go DDR4",
        ram_type="DDR4",
        components=[
            ComponentEstimate(category="ram_ddr4", model_name="32 Go DDR4", conservative_price_eur=130.0, high_price_eur=160.0),
            ComponentEstimate(category="cpu_mb_bundle", model_name="Ryzen 7 + B650", conservative_price_eur=500.0, high_price_eur=550.0),
        ],
        confidence_0_to_10=3,
    )
    fin = calculate_financials(asking_price_eur=100.0, estimate=est)
    flags = detect_deterministic_red_flags(listing, est, fin)
    joined = " | ".join(flags).lower()
    assert "sans gpu" in joined
    assert "ddr4" in joined
    assert "professionnelle" in joined
    assert "défectueuse" in joined
    assert "floue" in joined
    assert "anormalement bas" in joined


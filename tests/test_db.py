"""Tests unitaires de la base SQLite commune (dédup, Paper Trading, comptabilité, Stop-Loss, CSV)."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.common.db import ArbitrageDB, canonicalize_url, compute_listing_hash


def test_deduplication_by_url_and_title_price_hash() -> None:
    with ArbitrageDB(":memory:") as db:
        url1 = "https://www.leboncoin.fr/ad/ordinateurs/2948571234?utm_source=email&at_medium=alert"
        url1_clean = "https://www.leboncoin.fr/ad/ordinateurs/2948571234/"
        assert canonicalize_url(url1) == canonicalize_url(url1_clean)

        # Première insertion
        assert db.mark_seen("pc_partout", "leboncoin_imap", url1, "PC Gamer RTX 4070 Super", 850.0) is True
        # Doublon par URL (avec query tracking différent)
        assert db.is_seen("pc_partout", url=url1_clean, title="Autre titre", price_eur=900.0) is True
        # Doublon par hash titre+prix (accents/casse différents, nouvelle URL)
        assert db.is_seen("pc_partout", url="https://www.leboncoin.fr/ad/ordinateurs/9999999", title="pc gamer rtx 4070 super !", price_eur=850.0) is True
        # Isolation entre modules (futur Module B `seo_domains`)
        assert db.is_seen("seo_domains", url=url1_clean, title="PC Gamer RTX 4070 Super", price_eur=850.0) is False
        assert compute_listing_hash("Écran PC", 100.0) == compute_listing_hash("ecran pc", 100.0)


def test_paper_trading_journal_and_summary() -> None:
    with ArbitrageDB(":memory:") as db:
        db.record_paper_trade(
            module="pc_partout",
            source="leboncoin_imap",
            title="PC RTX 4070 Super Talence",
            url="https://www.leboncoin.fr/ad/ordinateurs/1",
            location="Talence 33400",
            asking_price_eur=800.0,
            pa_max_eur=812.70,
            estimated_ca_brut_eur=1290.0,
            estimated_ebay_fees_ttc_eur=63.01,
            estimated_shipping_eur=10.14,
            estimated_urssaf_eur=121.45,
            estimated_net_profit_eur=295.40,
            confidence_score=9,
            red_flags=[],
            components=[],
            would_alert=True,
            alert_sent=True,
            paper_mode=True,
        )
        db.record_paper_trade(
            module="pc_partout",
            source="leboncoin_imap",
            title="PC DDR4 trop cher",
            url="https://www.leboncoin.fr/ad/ordinateurs/2",
            location="Bordeaux 33000",
            asking_price_eur=700.0,
            pa_max_eur=380.0,
            estimated_ca_brut_eur=600.0,
            estimated_ebay_fees_ttc_eur=27.0,
            estimated_shipping_eur=10.14,
            estimated_urssaf_eur=56.49,
            estimated_net_profit_eur=-193.63,
            confidence_score=8,
            red_flags=["DDR4 au lieu de DDR5"],
            components=[],
            would_alert=False,
            alert_sent=False,
            paper_mode=True,
        )

        summary = db.get_paper_trading_summary(module="pc_partout", hours=72)
        assert summary["total_analyzed"] == 2
        assert summary["qualifying_deals"] == 1
        assert summary["alerts_sent"] == 1
        assert summary["avg_qualifying_net_profit_eur"] == 295.40
        assert summary["avg_confidence"] == 8.5


def test_inventory_accounting_lot_and_csv_export(tmp_path: Path) -> None:
    with ArbitrageDB(":memory:") as db:
        lot_id = db.create_lot(
            module="pc_partout",
            title="PC Gamer Talence RTX 4070 Super",
            purchase_price_eur=800.0,
            time_spent_minutes=60,  # 1h déplacement + démontage + tests
        )
        gpu_id = db.add_inventory_item(
            module="pc_partout",
            lot_id=lot_id,
            label="RTX 4070 Super 12 Go",
            category="gpu",
            channel="lbc_hand",
            listed_price_eur=500.0,
            allocated_pa_eur=350.0,
        )
        ram_id = db.add_inventory_item(
            module="pc_partout",
            lot_id=lot_id,
            label="Kit DDR5 32 Go 6000 MHz",
            category="ram_ddr5",
            channel="ebay_pro",
            listed_price_eur=300.0,
            allocated_pa_eur=200.0,
        )
        bundle_id = db.add_inventory_item(
            module="pc_partout",
            lot_id=lot_id,
            label="Bundle Ryzen 7 7800X3D + B650",
            category="cpu_mb_bundle",
            channel="ebay_pro",
            listed_price_eur=380.0,
            allocated_pa_eur=200.0,
        )
        res_id = db.add_inventory_item(
            module="pc_partout",
            lot_id=lot_id,
            label="Boîtier + Alim 750W + SSD 1 To",
            category="residual_block",
            channel="lbc_hand",
            listed_price_eur=150.0,
            allocated_pa_eur=50.0,
        )

        # Ventes
        db.record_sale(item_id=gpu_id, sale_price_eur=500.0, time_spent_minutes=20)
        db.record_sale(
            item_id=ram_id,
            sale_price_eur=300.0,
            shipping_charged_eur=4.15,
            shipping_cost_eur=4.15,
            time_spent_minutes=15,
        )
        db.record_sale(
            item_id=bundle_id,
            sale_price_eur=380.0,
            shipping_charged_eur=0.0,
            shipping_cost_eur=5.99,
            time_spent_minutes=15,
        )
        db.record_sale(item_id=res_id, sale_price_eur=150.0, time_spent_minutes=10)

        bilan = db.get_lot_accounting(lot_id)
        assert bilan["status"] == "sold"
        assert bilan["sold_count"] == 4
        assert bilan["unsold_count"] == 0
        # CA brut = 500 + (300 + 4.15) + 380 + 150 = 1334.15 €
        assert bilan["ca_brut_eur"] == 1334.15
        # Frais eBay : RAM = 304.15*0.0942+0.42 = 29.07 €, Bundle = 380*0.0942+0.42 = 36.22 € -> 65.29 €
        assert bilan["frais_ebay_ttc_eur"] == 65.29
        assert bilan["ports_eur"] == 10.14
        # URSSAF somme par ligne :
        # GPU 500*0.09415 = 47.08 | RAM 304.15*0.09415 = 28.64 | Bundle 380*0.09415 = 35.78 | Res 150*0.09415 = 14.12
        # Total = 125.62 €
        assert bilan["urssaf_eur"] == 125.62
        # Net = 1334.15 - 800 - 65.29 - 10.14 - 125.62 = 333.10 €
        assert bilan["benefice_net_eur"] == 333.10
        # Temps total = 60 + 20 + 15 + 15 + 10 = 120 min (2h) -> 166.55 €/h net
        assert bilan["temps_passe_min"] == 120
        assert bilan["eur_par_heure_net"] == 166.55

        # Export CSV
        csv_file = db.export_accounting_csv(tmp_path / "compta.csv", module="pc_partout")
        assert csv_file.exists()
        with csv_file.open("r", encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh, delimiter=";"))
        assert len(rows) == 4
        assert {r["label"] for r in rows} == {
            "RTX 4070 Super 12 Go",
            "Kit DDR5 32 Go 6000 MHz",
            "Bundle Ryzen 7 7800X3D + B650",
            "Boîtier + Alim 750W + SSD 1 To",
        }


def test_stop_loss_j10_j21_and_ssd_alerts() -> None:
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    with ArbitrageDB(":memory:") as db:
        # Stock frais J+3 -> aucune alerte
        db.add_inventory_item(
            module="pc_partout",
            label="RTX 5070 fraîche",
            category="gpu",
            channel="lbc_hand",
            listed_price_eur=700.0,
            allocated_pa_eur=450.0,
            acquired_at=(now - timedelta(days=3)).isoformat(),
        )
        # Stock J+10 -> baisse automatique -8% (500 -> 460 €)
        j10_id = db.add_inventory_item(
            module="pc_partout",
            label="RTX 4070 Super J10",
            category="gpu",
            channel="lbc_hand",
            listed_price_eur=500.0,
            allocated_pa_eur=350.0,
            acquired_at=(now - timedelta(days=10)).isoformat(),
        )
        # Stock J+21 LBC -> liquidation point mort : 300 / (1 - 0.09415) = 331.18 €
        j21_lbc_id = db.add_inventory_item(
            module="pc_partout",
            label="Boîtier+Alim J21",
            category="residual_block",
            channel="lbc_hand",
            listed_price_eur=400.0,
            allocated_pa_eur=300.0,
            acquired_at=(now - timedelta(days=22)).isoformat(),
        )
        # Stock J+21 eBay Pro -> point mort : (200 + 0.42 + 4.99) / (1 - 0.0942 - 0.09415) = 253.08 €
        j21_ebay_id = db.add_inventory_item(
            module="pc_partout",
            label="RAM DDR5 J21",
            category="ram_ddr5",
            channel="ebay_pro",
            listed_price_eur=310.0,
            allocated_pa_eur=200.0,
            acquired_at=(now - timedelta(days=21)).isoformat(),
        )
        # SSD NVMe J+5 -> alerte écoulement < 7j
        ssd_id = db.add_inventory_item(
            module="pc_partout",
            label="SSD NVMe 1 To",
            category="ssd_nvme",
            channel="lbc_hand",
            listed_price_eur=45.0,
            allocated_pa_eur=30.0,
            acquired_at=(now - timedelta(days=5)).isoformat(),
        )

        alerts = db.get_stop_loss_alerts(module="pc_partout", as_of=now)
        by_id = {a.item_id: a for a in alerts}
        assert len(alerts) == 4

        assert by_id[j10_id].alert_type == "J+10_PRICE_CUT"
        assert by_id[j10_id].recommended_price_eur == 460.00

        assert by_id[j21_lbc_id].alert_type == "J+21_LIQUIDATION"
        assert by_id[j21_lbc_id].recommended_price_eur == 331.18

        assert by_id[j21_ebay_id].alert_type == "J+21_LIQUIDATION"
        assert by_id[j21_ebay_id].recommended_price_eur == 253.08

        assert by_id[ssd_id].alert_type == "SSD_FAST_TURN"


def test_daily_api_usage_counter() -> None:
    with ArbitrageDB(":memory:") as db:
        assert db.get_daily_api_calls("ebay_browse", "2026-12-10") == 0
        assert db.increment_daily_api_calls("ebay_browse", 3, "2026-12-10") == 3
        assert db.increment_daily_api_calls("ebay_browse", 2, "2026-12-10") == 5


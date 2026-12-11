"""Tests end-to-end du pipeline Module B, Telegram, SQLite unifié (Bot A + B), Stop-Loss J+15/J+30 et CLI."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.common.config import Settings
from src.common.db import ArbitrageDB
from src.common.notifier import TelegramNotifier
from src.domains_fr import MODULE_NAME
from src.domains_fr.formatter import format_domain_alert
from src.domains_fr.models import DomainAuditEstimate, RawDomainCandidate
from src.domains_fr.runner import DomainAuditPipeline, main as domains_main
from src.domains_fr.scorer import DomainScorer
from src.domains_fr.trademark_checker import TrademarkChecker
from src.domains_fr.wayback_checker import WaybackChecker, analyze_cdx_rows


def test_domains_pipeline_e2e_dedup_and_telegram_alert() -> None:
    sent: list[str] = []

    class CaptureNotifier(TelegramNotifier):
        def send_message(self, text: str, **kwargs) -> bool:
            sent.append(text)
            return True

    class MockWB(WaybackChecker):
        def check_domain(self, domain: str):
            return analyze_cdx_rows(
                domain,
                [
                    ["timestamp", "original", "statuscode", "mimetype"],
                    ["20160501100000", f"https://{domain}/", "200", "text/html"],
                    ["20240501100000", f"https://{domain}/devis", "200", "text/html"],
                ],
            )

    cand = RawDomainCandidate(
        domain="renovation-gironde.fr",
        platform="webexpire",
        price_eur=45.0,
        price_is_ht=True,
    )
    est = DomainAuditEstimate(
        niche="Travaux / Rénovation Gironde",
        brandability_score_0_to_10=8,
        seo_coherence_score_0_to_10=9,
        overall_score_0_to_10=8,
        conservative_resale_eur=240.0,
        optimistic_resale_eur=310.0,
        target_buyer_profile="Agence SEO locale",
    )

    settings = Settings(paper_trading=True, paper_trading_send_telegram=True)
    with ArbitrageDB(":memory:") as db:
        pipeline = DomainAuditPipeline(
            settings=settings,
            db=db,
            wayback_checker=MockWB(min_delay_seconds=0.0),
            trademark_checker=TrademarkChecker(api_enabled=False),
            scorer=DomainScorer(settings=settings, extractor_fn=lambda c, w, t: est),
            notifier=CaptureNotifier("tok", "chat"),
            paper_mode=True,
        )

        ev1 = pipeline.process_candidate(cand)
        ev2 = pipeline.process_candidate(cand)  # dédupliqué

        assert ev1 is not None and ev1.should_alert is True
        assert ev2 is None
        assert len(sent) == 1
        alert_html = sent[0]
        assert "[PAPER TRADING .FR]" in alert_html
        assert "renovation-gironde.fr" in alert_html
        assert "142.40 €" in alert_html  # PA_max_TTC
        assert "+163.40 €" in alert_html  # Gain net ACRE
        assert "data.inpi.fr" in alert_html
        assert "web.archive.org/web/*/renovation-gironde.fr" in alert_html

        summary = db.get_paper_trading_summary(module=MODULE_NAME, hours=168)
        assert summary["total_analyzed"] == 1
        assert summary["qualifying_deals"] == 1


def test_unified_accounting_bot_a_plus_bot_b_and_stop_loss_j15_j30() -> None:
    now = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
    with ArbitrageDB(":memory:") as db:
        # 1. Vente Bot A (PC Part-Out)
        lot_id = db.create_lot(module="pc_partout", title="PC Talence", purchase_price_eur=500.0, time_spent_minutes=60)
        pc_item = db.add_inventory_item(
            module="pc_partout",
            lot_id=lot_id,
            label="GPU RTX",
            category="gpu",
            channel="lbc_hand",
            listed_price_eur=800.0,
            allocated_pa_eur=500.0,
        )
        db.record_sale(item_id=pc_item, sale_price_eur=800.0, time_spent_minutes=30)

        # 2. Vente Bot B (Domaine .fr sur Flipio 0% commission)
        dom_sold = db.add_inventory_item(
            module=MODULE_NAME,
            lot_id=None,
            label="renovation-gironde.fr",
            category="domain_fr",
            channel="flipio_direct",
            listed_price_eur=250.0,
            allocated_pa_eur=54.0,
            time_spent_minutes=15,
        )
        sale_res = db.record_sale(
            item_id=dom_sold,
            sale_price_eur=240.0,
            time_spent_minutes=15,
            urssaf_rate=0.09415,
            custom_commission_rate=0.0,
        )
        assert sale_res["net_profit_eur"] == 163.40

        # Bilan séparé Bot B vs bilan unifié Bot A + Bot B
        sum_b = db.get_accounting_summary(module=MODULE_NAME)
        assert sum_b["total_benefice_net_eur"] == 163.40
        assert sum_b["eur_par_heure_net"] == 326.80  # 163.40 € / 0.5h

        sum_global = db.get_accounting_summary(module=None)
        assert sum_global["total_ca_brut_eur"] == 1040.00  # 800 + 240
        assert sum_global["total_pa_eur"] == 554.00  # 500 + 54

        # 3. Stop-Loss J+15 (-8 %) et J+30 (point mort) pour Domaines .fr
        dom_j15 = db.add_inventory_item(
            module=MODULE_NAME,
            label="isolation-j15.fr",
            category="domain_fr",
            channel="flipio_direct",
            listed_price_eur=250.0,
            allocated_pa_eur=60.0,
            acquired_at=(now - timedelta(days=15)).isoformat(),
        )
        dom_j30 = db.add_inventory_item(
            module=MODULE_NAME,
            label="toiture-j30.fr",
            category="domain_fr",
            channel="flipio_direct",
            listed_price_eur=220.0,
            allocated_pa_eur=60.0,
            acquired_at=(now - timedelta(days=30)).isoformat(),
        )
        alerts = db.get_stop_loss_alerts(
            module=MODULE_NAME,
            as_of=now,
            j10_days=15,
            j10_discount_pct=0.08,
            j21_days=30,
        )
        by_id = {a.item_id: a for a in alerts}
        assert by_id[dom_j15].alert_type == "J+15_PRICE_CUT"
        assert by_id[dom_j15].recommended_price_eur == 230.00
        assert by_id[dom_j30].alert_type == "J+30_LIQUIDATION"
        # Point mort LBC/Flipio 0% : 60 / (1 - 0.09415) = 66.24 €
        assert by_id[dom_j30].recommended_price_eur == 66.24


def test_cli_domains_dry_run_exits_zero(capsys) -> None:
    rc = domains_main(["audit", "--dry-run"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "DRY-RUN SIMULÉ — MODULE B" in out
    assert "renovation-gironde.fr" in out
    assert "BLOQUÉ (MARQUE DÉPOSÉE)" in out
    assert "REJETÉ (SPAM WAYBACK)" in out
    assert "EXEMPLE D'ALERTE TELEGRAM" in out
    assert "data.inpi.fr" in out

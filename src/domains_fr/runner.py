"""Orchestrateur principal et CLI du Module B (`domains-fr` — Domaines expirés SEO `.fr`).

Branché sur le socle commun `src/common/db.py` (`module="domains_fr"`) et `src/common/notifier.py`.
Commandes disponibles :
  - `audit`        : Audite un CSV/TXT (`--input`), les emails IMAP (`--imap`), ou lance `--dry-run` (5 domaines fictifs).
  - `paper-report` : Affiche le bilan de calibration Paper Trading (défaut 7 jours = 168h).
  - `stop-loss`    : Détecte les domaines invendus J+15 (-8 %) et J+30 (liquidation point mort) + notif Telegram.
  - `inventory`    : Journal achats/ventes, bilan Module B ou unifié Bot A + Bot B (`--global`) et export CSV.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from src.common.config import Settings, load_settings
from src.common.db import ArbitrageDB
from src.common.notifier import TelegramNotifier
from src.domains_fr import MODULE_NAME
from src.domains_fr.formatter import format_domain_alert
from src.domains_fr.ingestor import DomainImapIngestor, load_domains_from_file
from src.domains_fr.models import (
    DomainAuditEstimate,
    DomainEvaluation,
    RawDomainCandidate,
    TrademarkMatch,
)
from src.domains_fr.scorer import DomainScorer
from src.domains_fr.trademark_checker import TrademarkChecker
from src.domains_fr.wayback_checker import WaybackChecker, analyze_cdx_rows


logger = logging.getLogger(__name__)


class DomainAuditPipeline:
    """Pipeline complet : dédup SQLite -> Wayback CDX -> INPI -> Gemini + calcul Python -> Telegram."""

    def __init__(
        self,
        settings: Settings,
        *,
        db: ArbitrageDB,
        wayback_checker: WaybackChecker,
        trademark_checker: TrademarkChecker,
        scorer: DomainScorer,
        notifier: TelegramNotifier,
        paper_mode: bool | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.wayback_checker = wayback_checker
        self.trademark_checker = trademark_checker
        self.scorer = scorer
        self.notifier = notifier
        self.paper_mode = settings.paper_trading if paper_mode is None else paper_mode

    def process_candidate(
        self,
        candidate: RawDomainCandidate,
        *,
        force: bool = False,
    ) -> DomainEvaluation | None:
        """Audite un domaine `.fr`. Retourne None si déjà audité (déduplication SQLite)."""
        canonical_key_url = f"https://{candidate.domain}"
        if not force and self.db.is_seen(
            module=MODULE_NAME,
            url=canonical_key_url,
            title=candidate.domain,
            price_eur=None,
        ):
            logger.debug("Domaine déjà audité (ignoré) : %s", candidate.domain)
            return None

        self.db.mark_seen(
            module=MODULE_NAME,
            source=f"{candidate.source}:{candidate.platform}",
            url=canonical_key_url,
            title=candidate.domain,
            price_eur=candidate.price_eur,
        )

        # 1. Audit anti-marque INPI + heuristique (rapide, bloquant)
        tm_result = self.trademark_checker.check_domain(candidate.domain)
        # 2. Audit historique Wayback Machine CDX (poli, anti-spam)
        wb_result = self.wayback_checker.check_domain(candidate.domain)
        # 3. Scoring Gemini + calcul financier 100 % déterministe
        evaluation = self.scorer.score_and_evaluate(candidate, wb_result, tm_result)

        alert_sent = False
        if evaluation.should_alert:
            should_push = (not self.paper_mode) or self.settings.paper_trading_send_telegram
            if should_push:
                msg = format_domain_alert(evaluation, paper_mode=self.paper_mode)
                alert_sent = self.notifier.send_message(msg)

        logger.info(
            "Évalué [%s] %s | PA_TTC=%.2f € | PA_max_TTC=%.2f € | NET=%+.2f € | Score=%d/10 | Alerte=%s%s",
            candidate.platform,
            candidate.domain,
            evaluation.financials.pa_ttc_eur,
            evaluation.financials.pa_max_ttc_eur,
            evaluation.financials.net_profit_eur,
            evaluation.estimate.overall_score_0_to_10,
            "OUI" if evaluation.should_alert else "NON",
            f" ({'; '.join(evaluation.rejection_reasons)})" if evaluation.rejection_reasons else "",
        )

        # Enregistrement dans le journal Paper Trading commun (`src/common/db.py`)
        self.db.record_paper_trade(
            module=MODULE_NAME,
            source=f"{candidate.source}:{candidate.platform}",
            title=candidate.domain,
            url=candidate.url or canonical_key_url,
            location=candidate.platform,
            asking_price_eur=evaluation.financials.pa_ttc_eur,
            pa_max_eur=evaluation.financials.pa_max_ttc_eur,
            estimated_ca_brut_eur=evaluation.financials.ca_conservateur_eur,
            estimated_ebay_fees_ttc_eur=evaluation.financials.resale_fee_eur,
            estimated_shipping_eur=0.0,
            estimated_urssaf_eur=evaluation.financials.urssaf_eur,
            estimated_net_profit_eur=evaluation.financials.net_profit_eur,
            confidence_score=evaluation.estimate.overall_score_0_to_10,
            red_flags=evaluation.merged_red_flags,
            components=[
                {
                    "niche": evaluation.estimate.niche,
                    "wayback_first_year": wb_result.first_capture_year,
                    "wayback_captures": wb_result.total_captures,
                    "wayback_is_spam": wb_result.is_spam,
                    "trademark_blocked": tm_result.is_blocked,
                }
            ],
            would_alert=evaluation.should_alert,
            alert_sent=alert_sent,
            paper_mode=self.paper_mode,
        )
        return evaluation

    def process_batch(
        self,
        candidates: list[RawDomainCandidate],
        *,
        force: bool = False,
    ) -> list[DomainEvaluation]:
        evaluations: list[DomainEvaluation] = []
        for cand in candidates:
            try:
                ev = self.process_candidate(cand, force=force)
                if ev is not None:
                    evaluations.append(ev)
            except Exception as exc:
                logger.exception("Erreur lors de l'audit de '%s' : %s", cand.domain, exc)
        return evaluations


def run_simulated_dry_run(settings: Settings) -> list[tuple[DomainEvaluation, str | None]]:
    """Exécute un dry-run complet hors ligne sur 5 domaines `.fr` fictifs (pépites, spam, marque, trop cher)."""
    sample_candidates = [
        RawDomainCandidate(
            domain="renovation-gironde.fr",
            platform="webexpire",
            source="csv_file",
            price_eur=45.0,
            price_is_ht=True,  # 54,00 € TTC
            url="https://www.webexpire.fr",
            metrics={"tf": "24", "cf": "28", "rd": "64"},
        ),
        RawDomainCandidate(
            domain="isolation-aquitaine.fr",
            platform="kifdom",
            source="csv_file",
            price_eur=35.0,
            price_is_ht=True,  # 42,00 € TTC
            url="https://www.kifdom.com",
            metrics={"tf": "19", "cf": "22", "rd": "41"},
        ),
        RawDomainCandidate(
            domain="bon-plan-travaux.fr",
            platform="milodomain",
            source="csv_file",
            price_eur=30.0,
            price_is_ht=True,  # 36,00 € TTC -> SPAM Wayback casino + CJK + 301
            url="https://www.milodomain.com",
            metrics={"tf": "16", "cf": "39", "rd": "120"},
        ),
        RawDomainCandidate(
            domain="credit-renault-pro.fr",
            platform="kifdom",
            source="csv_file",
            price_eur=30.0,
            price_is_ht=True,  # 36,00 € TTC -> MARQUE DÉPOSÉE BLOQUANTE
            url="https://www.kifdom.com",
            metrics={"tf": "27", "cf": "31", "rd": "85"},
        ),
        RawDomainCandidate(
            domain="plomberie-express-33.fr",
            platform="webexpire",
            source="csv_file",
            price_eur=110.0,
            price_is_ht=True,  # 132,00 € TTC -> Propre mais enchère trop haute (gain net < 75 €)
            url="https://www.webexpire.fr",
            metrics={"tf": "15", "cf": "18", "rd": "28"},
        ),
    ]

    mock_cdx_by_domain: dict[str, list[list[str]]] = {
        "renovation-gironde.fr": [
            ["timestamp", "original", "statuscode", "mimetype"],
            ["20150410100000", "http://renovation-gironde.fr/", "200", "text/html"],
            ["20160612100000", "http://renovation-gironde.fr/isolation-toiture-bordeaux", "200", "text/html"],
            ["20180901100000", "https://renovation-gironde.fr/devis-renovation-maison", "200", "text/html"],
            ["20200315100000", "https://renovation-gironde.fr/menuiserie-talence", "200", "text/html"],
            ["20221120100000", "https://renovation-gironde.fr/aides-maprimerenov", "200", "text/html"],
            ["20240814100000", "https://renovation-gironde.fr/contact", "200", "text/html"],
            ["20250502100000", "https://renovation-gironde.fr/", "200", "text/html"],
        ],
        "isolation-aquitaine.fr": [
            ["timestamp", "original", "statuscode", "mimetype"],
            ["20170310100000", "https://isolation-aquitaine.fr/", "200", "text/html"],
            ["20190512100000", "https://isolation-aquitaine.fr/combles-perdus", "200", "text/html"],
            ["20210722100000", "https://isolation-aquitaine.fr/isolation-exterieure-ite", "200", "text/html"],
            ["20230904100000", "https://isolation-aquitaine.fr/devis-gratuit", "200", "text/html"],
            ["20250218100000", "https://isolation-aquitaine.fr/", "200", "text/html"],
        ],
        "bon-plan-travaux.fr": [
            ["timestamp", "original", "statuscode", "mimetype"],
            ["20180201100000", "http://bon-plan-travaux.fr/", "200", "text/html"],
            ["20240105100000", "https://bon-plan-travaux.fr/casino-en-ligne-bonus-sans-depot", "301", "text/html"],
            ["20240305100000", "https://bon-plan-travaux.fr/poker-jackpot", "301", "text/html"],
            ["20240505100000", "https://bon-plan-travaux.fr/%E4%B8%AD%E6%96%87-betting", "302", "text/html"],
            ["20240805100000", "https://bon-plan-travaux.fr/slots-gratuit", "301", "text/html"],
            ["20250110100000", "https://bon-plan-travaux.fr/", "301", "text/html"],
        ],
        "credit-renault-pro.fr": [
            ["timestamp", "original", "statuscode", "mimetype"],
            ["20190110100000", "https://credit-renault-pro.fr/", "200", "text/html"],
            ["20230515100000", "https://credit-renault-pro.fr/financement-utilitaire", "200", "text/html"],
        ],
        "plomberie-express-33.fr": [
            ["timestamp", "original", "statuscode", "mimetype"],
            ["20200310100000", "https://plomberie-express-33.fr/", "200", "text/html"],
            ["20220612100000", "https://plomberie-express-33.fr/depannage-bordeaux", "200", "text/html"],
            ["20240901100000", "https://plomberie-express-33.fr/contact", "200", "text/html"],
        ],
    }

    mock_estimates: dict[str, DomainAuditEstimate] = {
        "renovation-gironde.fr": DomainAuditEstimate(
            niche="Travaux / Rénovation énergétique (Local Gironde / Bordeaux)",
            brandability_score_0_to_10=8,
            seo_coherence_score_0_to_10=9,
            overall_score_0_to_10=8,
            conservative_resale_eur=240.0,
            optimistic_resale_eur=320.0,
            target_buyer_profile="Agence SEO locale / Éditeur de sites leadgen travaux & MaPrimeRénov",
            wayback_coherence_summary="Historique propre 2015–2025 100 % cohérent rénovation/isolation en Gironde.",
            red_flags=[],
            reasoning="Nom exact-match très propre, forte monétisation leadgen travaux.",
        ),
        "isolation-aquitaine.fr": DomainAuditEstimate(
            niche="Isolation thermique / Rénovation B2B (Nouvelle-Aquitaine)",
            brandability_score_0_to_10=8,
            seo_coherence_score_0_to_10=8,
            overall_score_0_to_10=8,
            conservative_resale_eur=200.0,
            optimistic_resale_eur=270.0,
            target_buyer_profile="Éditeur SEO rénovation énergétique / Réseau artisans RGE",
            wayback_coherence_summary="Historique continu 2017–2025 dédié ITE et combles, 0 spam.",
            red_flags=[],
            reasoning="Bon actif SEO régional facilement revendable sur Flipio en 15–30j.",
        ),
        "plomberie-express-33.fr": DomainAuditEstimate(
            niche="Dépannage plomberie local (Gironde)",
            brandability_score_0_to_10=7,
            seo_coherence_score_0_to_10=7,
            overall_score_0_to_10=7,
            conservative_resale_eur=190.0,
            optimistic_resale_eur=240.0,
            target_buyer_profile="Agence SEO artisans / Leadgen dépannage",
            wayback_coherence_summary="Site propre 2020–2024 mais enchère déjà élevée.",
            red_flags=[],
            reasoning="Domaine sain mais prix d'achat TTC trop proche de la revente.",
        ),
    }

    class MockWaybackChecker(WaybackChecker):
        def check_domain(self, domain: str):
            return analyze_cdx_rows(domain, mock_cdx_by_domain.get(domain, []))

    with ArbitrageDB(":memory:") as db:
        wb_checker = MockWaybackChecker(min_delay_seconds=0.0)
        tm_checker = TrademarkChecker(api_enabled=False, custom_provider=lambda _: [])
        scorer = DomainScorer(
            settings=settings,
            extractor_fn=lambda cand, wb, tm: mock_estimates[cand.domain],
        )
        notifier = TelegramNotifier(bot_token="", chat_id="", dry_run=True)
        pipeline = DomainAuditPipeline(
            settings=settings,
            db=db,
            wayback_checker=wb_checker,
            trademark_checker=tm_checker,
            scorer=scorer,
            notifier=notifier,
            paper_mode=True,
        )

        outputs: list[tuple[DomainEvaluation, str | None]] = []
        for cand in sample_candidates:
            ev = pipeline.process_candidate(cand)
            assert ev is not None
            msg = format_domain_alert(ev, paper_mode=True) if ev.should_alert else None
            outputs.append((ev, msg))

        summary = db.get_paper_trading_summary(module=MODULE_NAME, hours=168)
        print("=" * 74)
        print("🧪 DRY-RUN SIMULÉ — MODULE B : DOMAINES EXPIRÉS SEO .FR (5 DOMAINES)")
        print("=" * 74)
        first_alert_printed = False
        for idx, (ev, msg) in enumerate(outputs, start=1):
            if ev.should_alert:
                status = "✅ ALERTE QUALIFIÉE"
            elif ev.trademark.is_blocked:
                status = "🚫 BLOQUÉ (MARQUE DÉPOSÉE)"
            elif ev.wayback.is_spam:
                status = "⛔ REJETÉ (SPAM WAYBACK)"
            else:
                status = "⛔ FILTRÉ (SEUIL RENTABILITÉ)"

            print(
                f"\n[{idx}] {status} | {ev.candidate.domain} ({ev.candidate.platform})\n"
                f"    PA_TTC={ev.financials.pa_ttc_eur:.2f} € | PA_max_TTC={ev.financials.pa_max_ttc_eur:.2f} € "
                f"(HT: {ev.financials.pa_max_ht_eur:.2f} €) | CA_cons={ev.financials.ca_conservateur_eur:.2f} € | "
                f"URSSAF=-{ev.financials.urssaf_eur:.2f} € | NET={ev.financials.net_profit_eur:+.2f} € | "
                f"Score={ev.estimate.overall_score_0_to_10}/10"
            )
            if ev.rejection_reasons:
                print(f"    Motifs rejet : {' ; '.join(ev.rejection_reasons)}")
            if ev.merged_red_flags:
                print(f"    Red flags    : {' | '.join(ev.merged_red_flags)}")
            if msg and not first_alert_printed:
                first_alert_printed = True
                print("\n--- EXEMPLE D'ALERTE TELEGRAM (HTML) ---")
                print(msg)
                print("--- FIN ALERTE TELEGRAM ---")

        print("\n" + "=" * 74)
        print(
            f"📊 Bilan Paper Trading simulé (Module B) : {summary['total_analyzed']} audités | "
            f"{summary['qualifying_deals']} qualifiés | "
            f"Gain net moyen : +{summary['avg_qualifying_net_profit_eur']:.2f} €"
        )
        print("=" * 74)
        return outputs


def _cmd_audit(args: argparse.Namespace, settings: Settings) -> int:
    if args.dry_run:
        run_simulated_dry_run(settings)
        return 0

    candidates: list[RawDomainCandidate] = []
    if args.input:
        candidates.extend(
            load_domains_from_file(
                args.input,
                default_platform=args.platform,
                default_price_ht=args.default_price_ht,
            )
        )
    if args.imap:
        ingestor = DomainImapIngestor(settings)
        candidates.extend(ingestor.poll_once())

    if not candidates:
        print("Aucun domaine .fr à auditer (fournissez `--input fichier.csv` ou `--imap` ou `--dry-run`).")
        return 0

    paper_mode = False if args.live else (True if args.paper_trading else settings.paper_trading)
    with ArbitrageDB(settings.sqlite_db_path) as db:
        wb_checker = WaybackChecker(min_delay_seconds=settings.domains_wayback_delay_seconds)
        tm_checker = TrademarkChecker(
            api_enabled=settings.domains_inpi_api_enabled,
            api_url=settings.domains_inpi_api_url,
        )
        scorer = DomainScorer(settings=settings)
        notifier = TelegramNotifier(
            bot_token=settings.telegram_bot_token,
            chat_id=settings.telegram_chat_id,
            dry_run=args.no_telegram,
        )
        pipeline = DomainAuditPipeline(
            settings=settings,
            db=db,
            wayback_checker=wb_checker,
            trademark_checker=tm_checker,
            scorer=scorer,
            notifier=notifier,
            paper_mode=paper_mode,
        )
        evals = pipeline.process_batch(candidates, force=args.force)
        qualified = sum(1 for ev in evals if ev.should_alert)
        logger.info(
            "Audit terminé : %d candidat(s) chargé(s), %d nouveau(x) audité(s), %d alerte(s) qualifiée(s).",
            len(candidates),
            len(evals),
            qualified,
        )
    return 0


def _cmd_paper_report(args: argparse.Namespace, settings: Settings) -> int:
    with ArbitrageDB(settings.sqlite_db_path) as db:
        summary = db.get_paper_trading_summary(module=MODULE_NAME, hours=args.hours)
        trades = db.get_paper_trades(module=MODULE_NAME, hours=args.hours, only_qualifying=False)
        print(f"📊 JOURNAL PAPER TRADING ({summary['window_hours']}h) — Module {summary['module']}")
        print(f"  • Domaines audités           : {summary['total_analyzed']}")
        print(f"  • Opportunités qualifiées    : {summary['qualifying_deals']}")
        print(f"  • Alertes Telegram envoyées  : {summary['alerts_sent']}")
        print(f"  • Cadence qualifiée / 24h    : {summary['qualifying_deals_per_24h']}")
        print(f"  • Gain net moyen (qualifiés) : +{summary['avg_qualifying_net_profit_eur']:.2f} €")
        print(f"  • Meilleur gain net détecté  : +{summary['max_qualifying_net_profit_eur']:.2f} €")
        print(f"  • Score moyen                : {summary['avg_confidence']:.2f}/10")
        if trades:
            ranked = sorted(
                trades,
                key=lambda x: (x["would_alert"], x["estimated_net_profit_eur"], x["confidence_score"]),
                reverse=True,
            )[:15]
            print(f"\n🔎 TOP {len(ranked)} DOMAINES AUDITÉS :")
            for idx, t in enumerate(ranked, start=1):
                flags_str = ", ".join(t["red_flags"][:2]) if t["red_flags"] else "aucun"
                print(
                    f"  {idx:2d}. {t['title']} ({t['location']}) | PA_TTC={t['asking_price_eur']:.2f} € | "
                    f"PA_max={t['pa_max_eur']:.2f} € | NET={t['estimated_net_profit_eur']:+.2f} € | "
                    f"Score={t['confidence_score']}/10 | Flags=[{flags_str}]"
                )
    return 0


def _cmd_stop_loss(args: argparse.Namespace, settings: Settings) -> int:
    with ArbitrageDB(settings.sqlite_db_path) as db:
        alerts = db.get_stop_loss_alerts(
            module=MODULE_NAME,
            as_of=datetime.now(timezone.utc),
            j10_days=15,
            j10_discount_pct=0.08,
            j21_days=30,
            urssaf_rate=settings.effective_urssaf_rate,
        )
        if not alerts:
            print("✅ Aucune alerte Stop-Loss Domaines .fr (J+15 / J+30).")
            return 0

        print(f"⚠️ {len(alerts)} alerte(s) Stop-Loss Domaines .fr :")
        for al in alerts:
            print(f"  - [#{al.item_id}] {al.label} ({al.channel}) -> {al.action_label}")

        if args.notify:
            notifier = TelegramNotifier(
                bot_token=settings.telegram_bot_token,
                chat_id=settings.telegram_chat_id,
            )
            notifier.send_stop_loss_digest(alerts)
    return 0


def _cmd_inventory(args: argparse.Namespace, settings: Settings) -> int:
    with ArbitrageDB(settings.sqlite_db_path) as db:
        if args.inv_cmd == "add-domain":
            item_id = db.add_inventory_item(
                module=MODULE_NAME,
                lot_id=None,
                label=args.domain.strip().lower(),
                category="domain_fr",
                channel=args.channel,
                listed_price_eur=args.listed_price,
                allocated_pa_eur=args.pa_ttc,
                time_spent_minutes=args.minutes,
                notes=f"Plateforme d'achat : {args.platform}",
            )
            print(
                f"✅ Domaine #{item_id} ajouté au stock ({args.domain} | PA TTC={args.pa_ttc:.2f} € | Prix affiché={args.listed_price:.2f} €)."
            )
        elif args.inv_cmd == "sell-domain":
            commission_rate = (
                args.commission_rate
                if args.commission_rate is not None
                else settings.domains_resale_fee_rate
            )
            res = db.record_sale(
                item_id=args.item_id,
                sale_price_eur=args.sale_price,
                time_spent_minutes=args.minutes,
                urssaf_rate=settings.effective_urssaf_rate,
                custom_commission_rate=commission_rate,
                liquidated=args.liquidated,
            )
            print(
                f"✅ Vente domaine #{res['item_id']} enregistrée : "
                f"CA brut={res['ca_brut_eur']:.2f} € | Commission=-{res['ebay_fee_ttc_eur']:.2f} € | "
                f"URSSAF=-{res['urssaf_eur']:.2f} € | PA TTC=-{res['allocated_pa_eur']:.2f} € | "
                f"NET={res['net_profit_eur']:+.2f} €"
            )
        elif args.inv_cmd == "summary":
            target_module = None if args.global_all else MODULE_NAME
            s = db.get_accounting_summary(module=target_module)
            scope = "UNIFIÉ (Bot A + Bot B)" if args.global_all else f"Module {MODULE_NAME}"
            print(f"📒 COMPTABILITÉ {scope}")
            print(f"  • PA total (TTC)      : {s['total_pa_eur']:.2f} €")
            print(f"  • CA brut encaissé    : {s['total_ca_brut_eur']:.2f} €")
            print(f"  • Commissions/Frais   : -{s['total_frais_ebay_ttc_eur']:.2f} €")
            print(f"  • Ports               : -{s['total_ports_eur']:.2f} €")
            print(f"  • URSSAF              : -{s['total_urssaf_eur']:.2f} €")
            print(f"  • Bénéfice NET        : {s['total_benefice_net_eur']:+.2f} €")
            print(f"  • Temps passé         : {s['total_temps_passe_min']} min ({s['eur_par_heure_net']:.2f} €/h net)")
        elif args.inv_cmd == "export-csv":
            target_module = None if args.global_all else MODULE_NAME
            out = db.export_accounting_csv(Path(args.output), module=target_module)
            print(f"✅ Export CSV écrit dans : {out}")
    return 0


def _cmd_test_telegram(settings: Settings) -> int:
    notifier = TelegramNotifier(
        bot_token=settings.telegram_bot_token,
        chat_id=settings.telegram_chat_id,
    )
    if not notifier.is_configured:
        print("❌ TELEGRAM_BOT_TOKEN ou TELEGRAM_CHAT_ID manquant.")
        return 1
    mode_label = "PAPER TRADING" if settings.paper_trading else "LIVE"
    ok = notifier.send_message(
        "✅ <b>Test connexion Module B (Domaines SEO .fr) OK !</b>\n"
        f"• Mode : <b>{mode_label}</b> | Modèle Gemini : <code>{settings.gemini_model}</code>\n"
        f"• Seuil : ≥ {settings.domains_min_net_profit_eur:.0f} € net &amp; score ≥ {settings.domains_min_score}/10\n"
        f"• Commission revente : {settings.domains_resale_fee_rate * 100:.1f} % | URSSAF : {settings.effective_urssaf_rate * 100:.3f} %"
    )
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="domains-fr",
        description="Arbitrage Bordeaux — Module B (Veille & Audit Domaines Expirés SEO .fr)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # audit
    p_audit = sub.add_parser("audit", help="Audite des domaines .fr (CSV/TXT, IMAP, ou --dry-run)")
    p_audit.add_argument("--input", default=None, help="Chemin vers un fichier CSV ou TXT de domaines .fr")
    p_audit.add_argument("--platform", default="kifdom", choices=["kifdom", "webexpire", "milodomain", "manual", "other"])
    p_audit.add_argument("--default-price-ht", type=float, default=30.0, help="Mise de départ HT par défaut (30 €)")
    p_audit.add_argument("--imap", action="store_true", help="Lit les emails d'alertes KifDom/WebExpire/Milodomain")
    p_audit.add_argument("--dry-run", action="store_true", help="Lance le dry-run simulé sur 5 domaines fictifs")
    p_audit.add_argument("--paper-trading", action="store_true", help="Force le mode Paper Trading")
    p_audit.add_argument("--live", action="store_true", help="Force le mode réel")
    p_audit.add_argument("--no-telegram", action="store_true", help="Désactive l'envoi Telegram")
    p_audit.add_argument("--force", action="store_true", help="Ré-audite même les domaines déjà vus en SQLite")

    # paper-report
    p_paper = sub.add_parser("paper-report", help="Bilan Paper Trading Domaines .fr (défaut 7 jours)")
    p_paper.add_argument("--hours", type=int, default=168, help="Fenêtre en heures (défaut 168h = 7j)")

    # stop-loss
    p_sl = sub.add_parser("stop-loss", help="Alertes Stop-Loss Domaines .fr (J+15 -8 %% / J+30 point mort)")
    p_sl.add_argument("--notify", action="store_true", help="Envoie le digest Stop-Loss sur Telegram")

    # inventory
    p_inv = sub.add_parser("inventory", help="Inventaire domaines .fr, comptabilité unifiée & CSV")
    inv_sub = p_inv.add_subparsers(dest="inv_cmd", required=True)

    p_add = inv_sub.add_parser("add-domain", help="Enregistre un domaine .fr acheté")
    p_add.add_argument("--domain", required=True, help="Ex: renovation-gironde.fr")
    p_add.add_argument("--pa-ttc", type=float, required=True, help="Prix d'achat réel TTC en euros")
    p_add.add_argument("--listed-price", type=float, required=True, help="Prix de revente affiché")
    p_add.add_argument("--platform", default="kifdom")
    p_add.add_argument("--channel", default="flipio_direct", choices=["flipio_direct", "direct_b2b", "broker"])
    p_add.add_argument("--minutes", type=int, default=15)

    p_sell = inv_sub.add_parser("sell-domain", help="Enregistre la revente d'un domaine .fr")
    p_sell.add_argument("--item-id", type=int, required=True)
    p_sell.add_argument("--sale-price", type=float, required=True)
    p_sell.add_argument("--commission-rate", type=float, default=None, help="Ex: 0.0 (Flipio) ou 0.08")
    p_sell.add_argument("--minutes", type=int, default=15)
    p_sell.add_argument("--liquidated", action="store_true")

    p_sum = inv_sub.add_parser("summary", help="Affiche la comptabilité (Module B ou unifiée Bot A + B)")
    p_sum.add_argument("--global", dest="global_all", action="store_true", help="Cumule Bot A + Bot B")

    p_csv = inv_sub.add_parser("export-csv", help="Exporte la comptabilité en CSV (Excel FR)")
    p_csv.add_argument("--output", default="exports/comptabilite_domains_fr.csv")
    p_csv.add_argument("--global", dest="global_all", action="store_true", help="Exporte Bot A + Bot B")

    # test-telegram
    sub.add_parser("test-telegram", help="Envoie un message de vérification Module B sur Telegram")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = load_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )

    if args.command == "audit":
        return _cmd_audit(args, settings)
    if args.command == "paper-report":
        return _cmd_paper_report(args, settings)
    if args.command == "stop-loss":
        return _cmd_stop_loss(args, settings)
    if args.command == "inventory":
        return _cmd_inventory(args, settings)
    if args.command == "test-telegram":
        return _cmd_test_telegram(settings)
    return 1


if __name__ == "__main__":
    sys.exit(main())

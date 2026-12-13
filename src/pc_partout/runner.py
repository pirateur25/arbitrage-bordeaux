"""Orchestrateur principal et CLI du Module A (`pc_partout`).

Commandes disponibles :
  - `watch`        : Surveille IMAP (Leboncoin) + RSS (Dealabs) en `--once`, en boucle, ou en `--dry-run` simulé.
  - `paper-report` : Affiche les statistiques du journal Paper Trading (48-72h).
  - `stop-loss`    : Détecte les stocks J+10 (-8 %), J+21 (point mort) et SSD < 7j (+ alerte Telegram).
  - `inventory`    : Gestion lots/pièces/ventes, bilan comptable exact (€/h net) et export CSV.
  - `ebay-quote`   : Teste le proxy légal eBay Browse API (10e percentile BIN - 12 %).
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from src.common.config import Settings, load_settings
from src.common.db import ArbitrageDB
from src.common.notifier import TelegramNotifier
from src.pc_partout import MODULE_NAME
from src.pc_partout.analyzer import PCListingAnalyzer
from src.pc_partout.dealabs_rss import DealabsRSSReader
from src.pc_partout.ebay_browse import EbayBrowseClient
from src.pc_partout.formatter import format_pc_partout_alert
from src.pc_partout.imap_watcher import ImapWatcher
from src.pc_partout.models import (
    ComponentEstimate,
    ListingEvaluation,
    PCPartsEstimate,
    RawListing,
)


logger = logging.getLogger(__name__)


class PartOutPipeline:
    """Pipeline complet : ingestion -> déduplication SQLite -> Gemini + calcul Python -> journal & Telegram."""

    def __init__(
        self,
        settings: Settings,
        *,
        db: ArbitrageDB,
        analyzer: PCListingAnalyzer,
        notifier: TelegramNotifier,
        paper_mode: bool | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.analyzer = analyzer
        self.notifier = notifier
        self.paper_mode = settings.paper_trading if paper_mode is None else paper_mode

    def process_listing(self, listing: RawListing) -> ListingEvaluation | None:
        """Traite une annonce unique. Retourne None si déjà vue (déduplication)."""
        if self.db.is_seen(
            module=MODULE_NAME,
            url=listing.url,
            title=listing.title,
            price_eur=listing.price_eur,
        ):
            logger.debug("Annonce déjà vue (ignorée) : %s", listing.title)
            return None

        self.db.mark_seen(
            module=MODULE_NAME,
            source=listing.source,
            url=listing.url,
            title=listing.title,
            price_eur=listing.price_eur,
        )

        evaluation = self.analyzer.analyze(listing)
        alert_sent = False

        if evaluation.should_alert:
            should_push_telegram = (not self.paper_mode) or self.settings.paper_trading_send_telegram
            if should_push_telegram:
                msg = format_pc_partout_alert(evaluation, paper_mode=self.paper_mode)
                alert_sent = self.notifier.send_message(msg)

        logger.info(
            "Évalué [%s] '%s' | PA=%s € | PA_max=%.0f € | NET=%+.2f € | Conf=%d/10 | Alerte=%s%s",
            listing.source,
            listing.title[:70],
            f"{listing.price_eur:.0f}" if listing.price_eur is not None else "?",
            evaluation.financials.pa_max_eur,
            evaluation.financials.net_profit_eur,
            evaluation.estimate.confidence_0_to_10,
            "OUI" if evaluation.should_alert else "NON",
            f" ({'; '.join(evaluation.rejection_reasons)})" if evaluation.rejection_reasons else "",
        )

        self.db.record_paper_trade(
            module=MODULE_NAME,
            source=listing.source,
            title=listing.title,
            url=listing.url,
            location=f"{listing.location} {listing.postal_code}".strip(),
            asking_price_eur=listing.price_eur,
            pa_max_eur=evaluation.financials.pa_max_eur,
            estimated_ca_brut_eur=evaluation.financials.ca_brut_eur,
            estimated_ebay_fees_ttc_eur=evaluation.financials.ebay_fees_ttc_eur,
            estimated_shipping_eur=evaluation.financials.shipping_costs_eur,
            estimated_urssaf_eur=evaluation.financials.urssaf_eur,
            estimated_net_profit_eur=evaluation.financials.net_profit_eur,
            confidence_score=evaluation.estimate.confidence_0_to_10,
            red_flags=evaluation.merged_red_flags,
            components=[c.model_dump() for c in evaluation.financials.priced_components],
            would_alert=evaluation.should_alert,
            alert_sent=alert_sent,
            paper_mode=self.paper_mode,
        )
        return evaluation

    def process_batch(self, listings: list[RawListing]) -> list[ListingEvaluation]:
        evaluations: list[ListingEvaluation] = []
        for listing in listings:
            try:
                ev = self.process_listing(listing)
                if ev is not None:
                    evaluations.append(ev)
            except Exception as exc:
                logger.exception("Erreur lors de l'analyse de '%s' : %s", listing.title, exc)
        return evaluations


def run_simulated_dry_run(settings: Settings) -> list[tuple[ListingEvaluation, str | None]]:
    """Exécute un dry-run complet hors ligne (SQLite en mémoire, zéro appel réseau) avec 3 cas réalistes."""
    sample_listings = [
        RawListing(
            source="leboncoin_imap",
            title="PC Gamer RTX 4070 Super / Ryzen 7 7800X3D / 32 Go DDR5 6000",
            price_eur=850.0,
            location="Talence",
            postal_code="33400",
            description=(
                "Vend mon PC fixe cause départ études. RTX 4070 Super 12 Go Gigabyte, "
                "Ryzen 7 7800X3D sur carte mère MSI B650 Tomahawk WiFi, 32 Go DDR5 Corsair 6000 MHz CL30, "
                "alimentation 750W Gold modulaire, SSD NVMe 1 To et boîtier airflow. "
                "Remise en main propre Talence / Bordeaux, test possible sur place."
            ),
            url="https://www.leboncoin.fr/ad/ordinateurs/2948571234",
            seller_type="private",
        ),
        RawListing(
            source="leboncoin_imap",
            title="Tour gamer DDR4 RTX 4060 bon état",
            price_eur=690.0,
            location="Mérignac",
            postal_code="33700",
            description=(
                "PC gamer i5 12400F, 32 Go DDR4, RTX 4060 8 Go, alim 650W, SSD 1 To. "
                "Fonctionne nickel, remise en main propre Mérignac."
            ),
            url="https://www.leboncoin.fr/ad/ordinateurs/2948579999",
            seller_type="private",
        ),
        RawListing(
            source="dealabs_rss",
            title="[Erreur prix ?] PC Fixe Gamer RTX 5070 12 Go + Ryzen 7 7700X + 32 Go DDR5 6000 MHz - 999€",
            price_eur=999.0,
            location="France (Dealabs pré-monté / livraison)",
            postal_code="",
            description=(
                "Tour montée : RTX 5070 12 Go, Ryzen 7 7700X, CM B650M, 32 Go DDR5 6000 MHz, "
                "Alim 750W Gold, SSD NVMe 1 To, boîtier verre trempé."
            ),
            url="https://www.dealabs.com/bons-plans/pc-gamer-rtx-5070-ddr5-3120456",
            seller_type="pro",
        ),
    ]

    mock_estimates: dict[str, PCPartsEstimate] = {
        sample_listings[0].url: PCPartsEstimate(
            gpu="RTX 4070 Super 12 Go",
            ram="32 Go DDR5 6000 MHz CL30",
            ram_type="DDR5",
            cpu="Ryzen 7 7800X3D",
            motherboard="MSI B650 Tomahawk WiFi",
            psu="750W Gold modulaire",
            case_model="Boîtier airflow",
            ssd_storage="SSD NVMe 1 To",
            components=[
                ComponentEstimate(
                    category="gpu",
                    model_name="RTX 4070 Super 12 Go",
                    conservative_price_eur=490.0,
                    high_price_eur=530.0,
                ),
                ComponentEstimate(
                    category="ram_ddr5",
                    model_name="Kit RAM DDR5 32 Go 6000 MHz",
                    conservative_price_eur=290.0,
                    high_price_eur=330.0,
                ),
                ComponentEstimate(
                    category="cpu_mb_bundle",
                    model_name="Bundle Ryzen 7 7800X3D + CM MSI B650",
                    conservative_price_eur=370.0,
                    high_price_eur=410.0,
                ),
                ComponentEstimate(
                    category="residual_block",
                    model_name="Boîtier airflow + Alim 750W Gold + SSD NVMe 1 To",
                    conservative_price_eur=140.0,
                    high_price_eur=170.0,
                ),
            ],
            confidence_0_to_10=9,
            red_flags=[],
            reasoning="Configuration complète et cohérente AM5 + DDR5 + RTX 4070 Super à Talence.",
        ),
        sample_listings[1].url: PCPartsEstimate(
            gpu="RTX 4060 8 Go",
            ram="32 Go DDR4",
            ram_type="DDR4",
            cpu="Intel Core i5-12400F",
            motherboard="Carte mère LGA1700 DDR4",
            psu="650W",
            case_model="Boîtier standard",
            ssd_storage="SSD 1 To",
            components=[
                ComponentEstimate(
                    category="gpu",
                    model_name="RTX 4060 8 Go",
                    conservative_price_eur=230.0,
                    high_price_eur=260.0,
                ),
                ComponentEstimate(
                    category="ram_ddr4",
                    model_name="Kit RAM DDR4 32 Go",
                    conservative_price_eur=130.0,
                    high_price_eur=160.0,
                ),
                ComponentEstimate(
                    category="cpu_mb_bundle",
                    model_name="Bundle i5-12400F + CM DDR4",
                    conservative_price_eur=150.0,
                    high_price_eur=180.0,
                ),
                ComponentEstimate(
                    category="residual_block",
                    model_name="Boîtier + Alim 650W + SSD 1 To",
                    conservative_price_eur=90.0,
                    high_price_eur=110.0,
                ),
            ],
            confidence_0_to_10=8,
            red_flags=["DDR4 au lieu de DDR5"],
            reasoning="Marge négative au prix demandé et hors anomalie DDR5.",
        ),
        sample_listings[2].url: PCPartsEstimate(
            gpu="RTX 5070 12 Go",
            ram="32 Go DDR5 6000 MHz",
            ram_type="DDR5",
            cpu="Ryzen 7 7700X",
            motherboard="B650M",
            psu="750W Gold",
            case_model="Boîtier verre trempé",
            ssd_storage="SSD NVMe 1 To",
            components=[
                ComponentEstimate(
                    category="gpu",
                    model_name="RTX 5070 12 Go",
                    conservative_price_eur=680.0,
                    high_price_eur=750.0,
                ),
                ComponentEstimate(
                    category="ram_ddr5",
                    model_name="Kit RAM DDR5 32 Go 6000 MHz",
                    conservative_price_eur=290.0,
                    high_price_eur=330.0,
                ),
                ComponentEstimate(
                    category="cpu_mb_bundle",
                    model_name="Bundle Ryzen 7 7700X + CM B650M",
                    conservative_price_eur=280.0,
                    high_price_eur=320.0,
                ),
                ComponentEstimate(
                    category="residual_block",
                    model_name="Boîtier + Alim 750W Gold + SSD NVMe 1 To",
                    conservative_price_eur=140.0,
                    high_price_eur=170.0,
                ),
            ],
            confidence_0_to_10=8,
            red_flags=[],
            reasoning="Pré-monté promo DDR5 + RTX 5070 avec forte décote.",
        ),
    }

    with ArbitrageDB(":memory:") as db:
        analyzer = PCListingAnalyzer(
            settings=settings,
            extractor_fn=lambda listing: mock_estimates[listing.url],
        )
        notifier = TelegramNotifier(bot_token="", chat_id="", dry_run=True)
        pipeline = PartOutPipeline(
            settings=settings,
            db=db,
            analyzer=analyzer,
            notifier=notifier,
            paper_mode=True,
        )

        outputs: list[tuple[ListingEvaluation, str | None]] = []
        for listing in sample_listings:
            ev = pipeline.process_listing(listing)
            assert ev is not None
            msg = format_pc_partout_alert(ev, paper_mode=True) if ev.should_alert else None
            outputs.append((ev, msg))

        summary = db.get_paper_trading_summary(module=MODULE_NAME, hours=72)
        print("=" * 72)
        print("🧪 DRY-RUN SIMULÉ COMPLET — ARBITRAGE BORDEAUX (MODULE A : PC PART-OUT)")
        print("=" * 72)
        for idx, (ev, msg) in enumerate(outputs, start=1):
            status = "✅ ALERTE QUALIFIÉE" if ev.should_alert else "⛔ FILTRÉE (Zéro spam)"
            print(
                f"\n[{idx}] {status} | {ev.listing.title}\n"
                f"    PA={ev.financials.asking_price_eur:.0f} € | PA_max={ev.financials.pa_max_eur:.0f} € | "
                f"CA brut={ev.financials.ca_brut_eur:.2f} € | eBay TTC=-{ev.financials.ebay_fees_ttc_eur:.2f} € | "
                f"Ports=-{ev.financials.shipping_costs_eur:.2f} € | URSSAF=-{ev.financials.urssaf_eur:.2f} € | "
                f"NET={ev.financials.net_profit_eur:+.2f} € | Confiance={ev.estimate.confidence_0_to_10}/10"
            )
            if ev.rejection_reasons:
                print(f"    Motifs rejet : {' ; '.join(ev.rejection_reasons)}")
            if msg:
                print("\n--- EXEMPLE D'ALERTE TELEGRAM (HTML) ---")
                print(msg)
                print("--- FIN ALERTE TELEGRAM ---")

        print("\n" + "=" * 72)
        print(
            f"📊 Bilan Paper Trading simulé : {summary['total_analyzed']} analysées | "
            f"{summary['qualifying_deals']} qualifiées | "
            f"Gain net moyen : +{summary['avg_qualifying_net_profit_eur']:.2f} €"
        )
        print("=" * 72)
        return outputs


def _cmd_watch(args: argparse.Namespace, settings: Settings) -> int:
    if args.dry_run:
        run_simulated_dry_run(settings)
        return 0

    paper_mode = False if args.live else (True if args.paper_trading else settings.paper_trading)
    with ArbitrageDB(settings.sqlite_db_path) as db:
        analyzer = PCListingAnalyzer(settings=settings)
        notifier = TelegramNotifier(
            bot_token=settings.telegram_bot_token,
            chat_id=settings.telegram_chat_id,
            dry_run=args.no_telegram,
        )
        pipeline = PartOutPipeline(
            settings=settings,
            db=db,
            analyzer=analyzer,
            notifier=notifier,
            paper_mode=paper_mode,
        )
        imap_watcher = ImapWatcher(settings)
        dealabs_reader = DealabsRSSReader(settings)

        def poll_cycle() -> None:
            batch: list[RawListing] = []
            if not args.no_imap and settings.imap_configured:
                batch.extend(imap_watcher.poll_once())
            if not args.no_dealabs and settings.dealabs_rss_enabled:
                batch.extend(dealabs_reader.fetch_deals())

            if batch:
                evals = pipeline.process_batch(batch)
                qualified = sum(1 for ev in evals if ev.should_alert)
                logger.info(
                    "Cycle terminé : %d annonces reçues, %d nouvelles analysées, %d alertes qualifiées.",
                    len(batch),
                    len(evals),
                    qualified,
                )
            else:
                logger.info("Cycle terminé : aucune nouvelle annonce.")

        if args.once:
            poll_cycle()
            return 0

        interval = max(10, args.interval or settings.poll_interval_seconds)
        logger.info(
            "Démarrage surveillance continue (mode=%s, intervalle=%ss)...",
            "PAPER TRADING" if paper_mode else "LIVE",
            interval,
        )
        while True:
            try:
                poll_cycle()
                time.sleep(interval)
            except KeyboardInterrupt:
                logger.info("Arrêt demandé par l'utilisateur.")
                return 0


def _cmd_paper_report(args: argparse.Namespace, settings: Settings) -> int:
    with ArbitrageDB(settings.sqlite_db_path) as db:
        summary = db.get_paper_trading_summary(module=MODULE_NAME, hours=args.hours)
        trades = db.get_paper_trades(module=MODULE_NAME, hours=args.hours, only_qualifying=False)

        by_source: dict[str, int] = {}
        for t in trades:
            src = str(t.get("source", "unknown"))
            by_source[src] = by_source.get(src, 0) + 1

        print(f"📊 JOURNAL PAPER TRADING ({summary['window_hours']}h) — Module {summary['module']}")
        print(f"  • Annonces analysées         : {summary['total_analyzed']}")
        if by_source:
            src_txt = " | ".join(f"{k}: {v}" for k, v in sorted(by_source.items()))
            print(f"  • Répartition par source     : {src_txt}")
        print(f"  • Opportunités qualifiées    : {summary['qualifying_deals']}")
        print(f"  • Alertes Telegram envoyées  : {summary['alerts_sent']}")
        print(f"  • Cadence qualifiée / 24h    : {summary['qualifying_deals_per_24h']}")
        print(f"  • Gain net moyen (qualifiées): +{summary['avg_qualifying_net_profit_eur']:.2f} €")
        print(f"  • Meilleur gain net détecté  : +{summary['max_qualifying_net_profit_eur']:.2f} €")
        print(f"  • Confiance moyenne          : {summary['avg_confidence']:.2f}/10")

        if trades:
            top_n = max(1, getattr(args, "top", 15))
            ranked = sorted(
                trades,
                key=lambda x: (
                    x["would_alert"],
                    x["confidence_score"] >= settings.min_confidence,
                    x["estimated_net_profit_eur"],
                    x["confidence_score"],
                ),
                reverse=True,
            )[:top_n]

            print(f"\n🔎 TOP {len(ranked)} ANNONCES ÉVALUÉES (diagnostic calibration) :")
            for idx, t in enumerate(ranked, start=1):
                pa_str = (
                    f"{t['asking_price_eur']:.0f} €"
                    if t["asking_price_eur"] is not None
                    else "None"
                )
                flags_str = ", ".join(t["red_flags"][:3]) if t["red_flags"] else "aucun"
                print(
                    f"  {idx:2d}. [{t['source']}] {t['title'][:65]}\n"
                    f"      PA={pa_str} | PA_max={t['pa_max_eur']:.0f} € | CA={t['estimated_ca_brut_eur']:.0f} € | "
                    f"NET={t['estimated_net_profit_eur']:+.2f} € | Conf={t['confidence_score']}/10 | "
                    f"Loc='{t['location']}' | Flags=[{flags_str}]"
                )

            lbc_trades = [t for t in trades if t.get("source") == "leboncoin_imap"]
            if lbc_trades:
                print(f"\n📩 DERNIÈRES ANNONCES LEBONCOIN IMAP ({len(lbc_trades)} total, 10 plus récentes) :")
                for idx, t in enumerate(lbc_trades[:10], start=1):
                    pa_str = (
                        f"{t['asking_price_eur']:.0f} €"
                        if t["asking_price_eur"] is not None
                        else "None"
                    )
                    print(
                        f"  {idx:2d}. '{t['title'][:65]}' | PA={pa_str} | CA={t['estimated_ca_brut_eur']:.0f} € | "
                        f"NET={t['estimated_net_profit_eur']:+.2f} € | Conf={t['confidence_score']}/10 | URL={t['url'][:60]}"
                    )
    return 0


def _cmd_stop_loss(args: argparse.Namespace, settings: Settings) -> int:
    with ArbitrageDB(settings.sqlite_db_path) as db:
        alerts = db.get_stop_loss_alerts(
            module=MODULE_NAME,
            as_of=datetime.now(timezone.utc),
            urssaf_rate=settings.effective_urssaf_rate,
            ebay_fee_ttc_rate=settings.ebay_fee_ttc_rate,
            ebay_fixed_fee_ttc_eur=settings.ebay_fixed_fee_ttc_eur,
        )
        if not alerts:
            print("✅ Aucune alerte Stop-Loss Stock (J+10 / J+21 / SSD < 7j).")
            return 0

        print(f"⚠️ {len(alerts)} alerte(s) Stop-Loss Stock détectée(s) :")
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
        if args.inv_cmd == "add-lot":
            lot_id = db.create_lot(
                module=MODULE_NAME,
                title=args.title,
                purchase_price_eur=args.pa,
                source=args.source,
                source_url=args.url,
                time_spent_minutes=args.minutes,
                notes=args.notes,
            )
            print(f"✅ Lot #{lot_id} enregistré (PA = {args.pa:.2f} €).")
        elif args.inv_cmd == "add-item":
            item_id = db.add_inventory_item(
                module=MODULE_NAME,
                lot_id=args.lot_id,
                label=args.label,
                category=args.category,
                channel=args.channel,
                listed_price_eur=args.price,
                allocated_pa_eur=args.allocated_pa,
                time_spent_minutes=args.minutes,
            )
            print(f"✅ Pièce #{item_id} ajoutée au stock ({args.label} — {args.channel}).")
        elif args.inv_cmd == "sell-item":
            result = db.record_sale(
                item_id=args.item_id,
                sale_price_eur=args.sale_price,
                shipping_charged_eur=args.shipping_charged,
                shipping_cost_eur=args.shipping_cost,
                time_spent_minutes=args.minutes,
                urssaf_rate=settings.effective_urssaf_rate,
                ebay_fee_ttc_rate=settings.ebay_fee_ttc_rate,
                ebay_fixed_fee_ttc_eur=settings.ebay_fixed_fee_ttc_eur,
                liquidated=args.liquidated,
            )
            print(
                f"✅ Vente enregistrée pour pièce #{result['item_id']} : "
                f"CA brut={result['ca_brut_eur']:.2f} € | eBay TTC=-{result['ebay_fee_ttc_eur']:.2f} € | "
                f"Port=-{result['shipping_cost_eur']:.2f} € | URSSAF=-{result['urssaf_eur']:.2f} € | "
                f"NET={result['net_profit_eur']:+.2f} €"
            )
        elif args.inv_cmd == "summary":
            s = db.get_accounting_summary(module=MODULE_NAME)
            print(f"📒 COMPTABILITÉ ({s['module']}) — {s['lots_count']} lot(s)")
            print(f"  • PA total            : {s['total_pa_eur']:.2f} €")
            print(f"  • CA brut encaissé    : {s['total_ca_brut_eur']:.2f} €")
            print(f"  • Frais eBay TTC      : -{s['total_frais_ebay_ttc_eur']:.2f} €")
            print(f"  • Ports Mondial Relay : -{s['total_ports_eur']:.2f} €")
            print(f"  • URSSAF              : -{s['total_urssaf_eur']:.2f} €")
            print(f"  • Bénéfice NET        : {s['total_benefice_net_eur']:+.2f} €")
            print(f"  • Temps passé         : {s['total_temps_passe_min']} min ({s['eur_par_heure_net']:.2f} €/h net)")
        elif args.inv_cmd == "export-csv":
            out_path = db.export_accounting_csv(Path(args.output), module=MODULE_NAME)
            print(f"✅ Export CSV écrit dans : {out_path}")
    return 0


def _cmd_ebay_quote(args: argparse.Namespace, settings: Settings) -> int:
    with ArbitrageDB(settings.sqlite_db_path) as db:
        client = EbayBrowseClient(settings=settings, db=db)
        if not client.is_ready:
            print("⚠️ eBay Browse API désactivée. Activez EBAY_API_ENABLED=true + clés dans `.env`.")
            return 1
        quote = client.get_sold_price_proxy(args.query, category_id=args.category_id)
        if not quote:
            print(f"Aucun résultat exploitable sur eBay FR pour '{args.query}'.")
            return 0
        print(
            f"📦 Proxy légal eBay Browse API — '{quote.query}' (n={quote.sample_size})\n"
            f"  • Min actif BIN    : {quote.min_active_eur:.2f} €\n"
            f"  • 10e percentile   : {quote.p10_active_bin_eur:.2f} €\n"
            f"  • Médiane BIN      : {quote.median_active_eur:.2f} €\n"
            f"  • Cote vendue (-12%): {quote.estimated_sold_proxy_eur:.2f} €"
        )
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
        "✅ <b>Test connexion Arbitrage Bordeaux OK !</b>\n"
        f"• Module actif : <code>{MODULE_NAME}</code> (mode <b>{mode_label}</b>)\n"
        f"• Modèle Gemini : <code>{settings.gemini_model}</code>\n"
        f"• Seuil alerte : ≥ {settings.min_net_profit_eur:.0f} € net &amp; confiance ≥ {settings.min_confidence}/10\n"
        "• Source IMAP configurée : " + ("✅ oui" if settings.imap_configured else "⚠️ non")
    )
    if ok:
        print("✅ Message de test envoyé sur Telegram.")
        return 0
    print("❌ Échec de l'envoi Telegram (vérifiez le token et le chat_id).")
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pc-partout",
        description="Arbitrage Bordeaux — Module A (PC Gamer Part-Out conforme CGU)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # watch
    p_watch = sub.add_parser("watch", help="Surveille IMAP Leboncoin + RSS Dealabs")
    p_watch.add_argument("--once", action="store_true", help="Exécute un seul cycle (cron / test)")
    p_watch.add_argument("--interval", type=int, default=None, help="Intervalle de boucle en secondes (défaut 60)")
    p_watch.add_argument("--paper-trading", action="store_true", help="Force le mode Paper Trading")
    p_watch.add_argument("--live", action="store_true", help="Force le mode réel (hors Paper Trading)")
    p_watch.add_argument("--dry-run", action="store_true", help="Lance un dry-run simulé complet sans réseau")
    p_watch.add_argument("--no-telegram", action="store_true", help="N'envoie pas de requête Telegram")
    p_watch.add_argument("--no-imap", action="store_true", help="Désactive la lecture IMAP")
    p_watch.add_argument("--no-dealabs", action="store_true", help="Désactive la lecture RSS Dealabs")

    # paper-report
    p_paper = sub.add_parser("paper-report", help="Affiche le bilan du Paper Trading (48-72h)")
    p_paper.add_argument("--hours", type=int, default=72, help="Fenêtre d'analyse en heures (défaut 72)")
    p_paper.add_argument("--top", type=int, default=15, help="Nombre d'annonces détaillées à afficher (défaut 15)")

    # stop-loss
    p_sl = sub.add_parser("stop-loss", help="Vérifie les alertes Stop-Loss Stock (J+10 / J+21 / SSD)")
    p_sl.add_argument("--notify", action="store_true", help="Envoie le récapitulatif sur Telegram")

    # inventory
    p_inv = sub.add_parser("inventory", help="Inventaire, comptabilité exacte et export CSV")
    inv_sub = p_inv.add_subparsers(dest="inv_cmd", required=True)

    p_lot = inv_sub.add_parser("add-lot", help="Enregistre un PC acheté")
    p_lot.add_argument("--title", required=True)
    p_lot.add_argument("--pa", type=float, required=True, help="Prix d'achat en euros")
    p_lot.add_argument("--source", default="leboncoin")
    p_lot.add_argument("--url", default="")
    p_lot.add_argument("--minutes", type=int, default=0)
    p_lot.add_argument("--notes", default="")

    p_item = inv_sub.add_parser("add-item", help="Ajoute une pièce démontée à l'inventaire")
    p_item.add_argument("--lot-id", type=int, default=None)
    p_item.add_argument("--label", required=True)
    p_item.add_argument("--category", required=True)
    p_item.add_argument("--channel", choices=["lbc_hand", "ebay_pro"], required=True)
    p_item.add_argument("--price", type=float, required=True, help="Prix de mise en vente affiché")
    p_item.add_argument("--allocated-pa", type=float, default=0.0, help="PA alloué à cette pièce")
    p_item.add_argument("--minutes", type=int, default=0)

    p_sell = inv_sub.add_parser("sell-item", help="Enregistre la vente d'une pièce")
    p_sell.add_argument("--item-id", type=int, required=True)
    p_sell.add_argument("--sale-price", type=float, required=True)
    p_sell.add_argument("--shipping-charged", type=float, default=0.0)
    p_sell.add_argument("--shipping-cost", type=float, default=0.0)
    p_sell.add_argument("--minutes", type=int, default=0)
    p_sell.add_argument("--liquidated", action="store_true")

    inv_sub.add_parser("summary", help="Affiche la comptabilité globale (€/h net)")

    p_csv = inv_sub.add_parser("export-csv", help="Exporte la comptabilité en CSV (Excel FR)")
    p_csv.add_argument("--output", default="exports/comptabilite_pc_partout.csv")

    # ebay-quote
    p_ebay = sub.add_parser("ebay-quote", help="Interroge le proxy légal eBay Browse API")
    p_ebay.add_argument("--query", required=True, help="Ex: 'DDR5 32Go 6000'")
    p_ebay.add_argument("--category-id", default="175673")

    # test-telegram
    sub.add_parser("test-telegram", help="Envoie un message de vérification sur Telegram")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = load_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )

    if args.command == "watch":
        return _cmd_watch(args, settings)
    if args.command == "paper-report":
        return _cmd_paper_report(args, settings)
    if args.command == "stop-loss":
        return _cmd_stop_loss(args, settings)
    if args.command == "inventory":
        return _cmd_inventory(args, settings)
    if args.command == "ebay-quote":
        return _cmd_ebay_quote(args, settings)
    if args.command == "test-telegram":
        return _cmd_test_telegram(settings)
    return 1


if __name__ == "__main__":
    sys.exit(main())


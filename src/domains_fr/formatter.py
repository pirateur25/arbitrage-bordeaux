"""Formatage des alertes Telegram ultra-lisibles pour le Module B (Domaines expirés SEO `.fr`)."""

from __future__ import annotations

from src.common.notifier import escape_html
from src.domains_fr.models import DomainEvaluation


PLATFORM_LABELS = {
    "kifdom": "KifDom",
    "webexpire": "WebExpire (Vickrey 2e prix + 10 €)",
    "milodomain": "Milodomain",
    "manual": "Liste manuelle",
    "other": "Plateforme .fr",
}


def format_domain_alert(
    evaluation: DomainEvaluation,
    *,
    paper_mode: bool = False,
) -> str:
    """Construit le message HTML Telegram pour un domaine `.fr` qualifié (0 spam, 0 marque)."""
    cand = evaluation.candidate
    wb = evaluation.wayback
    tm = evaluation.trademark
    est = evaluation.estimate
    fin = evaluation.financials

    badge = "🧪 <b>[PAPER TRADING .FR]</b> " if paper_mode else "🌐 <b>ALERTE DOMAINE SEO .FR</b> "
    platform_label = PLATFORM_LABELS.get(cand.platform, cand.platform)

    price_tax_note = (
        f"{fin.input_price_eur:.0f} € HT → <b>{fin.pa_ttc_eur:.2f} € TTC</b>"
        if fin.price_is_ht
        else f"<b>{fin.pa_ttc_eur:.2f} € TTC</b>"
    )
    pa_status = (
        f"✅ Sous PA_max ({fin.margin_vs_pa_max_ttc_eur:+.2f} € de marge d'enchère)"
        if fin.margin_vs_pa_max_ttc_eur >= 0
        else f"⚠️ Au-dessus de PA_max ({abs(fin.margin_vs_pa_max_ttc_eur):.2f} € trop cher)"
    )

    urssaf_pct = fin.urssaf_rate * 100.0
    fee_pct = fin.resale_fee_rate * 100.0
    regime_label = "ACRE" if abs(fin.urssaf_rate - 0.09415) < 0.0005 else "URSSAF"
    resale_channel = "Flipio (0 %)" if fin.resale_fee_rate == 0.0 else f"Plateforme ({fee_pct:.1f} %)"

    if wb.has_history:
        wb_summary = (
            f"{wb.first_capture_year}–{wb.last_capture_year} "
            f"({wb.total_captures} captures, {wb.active_years_count} ans actifs, "
            f"continuité {int(wb.continuity_score * 100)} %, 301/302 : {wb.redirect_ratio * 100:.0f} %)"
        )
    else:
        wb_summary = "Aucun historique Wayback archivé"

    lines: list[str] = [
        f"{badge}<code>{escape_html(cand.domain)}</code>",
        f"🏛 Plateforme : <b>{escape_html(platform_label)}</b>",
        "",
        f"💶 Prix actuel : {price_tax_note}",
        f"🎯 <b>PA_max TTC : {fin.pa_max_ttc_eur:.2f} €</b> (soit <b>{fin.pa_max_ht_eur:.2f} € HT</b> max en enchère)",
        f"   └ {escape_html(pa_status)}",
        f"💰 <b>GAIN NET ESTIMÉ ({regime_label}) : +{fin.net_profit_eur:.2f} €</b> "
        f"(Marge {fin.net_margin_pct:.1f} % | Score <b>{est.overall_score_0_to_10}/10</b>)",
        "",
        f"🕰 <b>Wayback Machine :</b> {escape_html(wb_summary)}",
        f"🎯 <b>Thématique :</b> {escape_html(est.niche)}",
        f"📈 <b>Revente estimée (15–30j) :</b> {est.conservative_resale_eur:.0f}–{est.optimistic_resale_eur:.0f} € "
        f"({escape_html(resale_channel)})",
    ]

    if est.target_buyer_profile:
        lines.append(f"👤 <b>Acheteur cible :</b> {escape_html(est.target_buyer_profile)}")

    if cand.metrics:
        metrics_txt = " • ".join(f"{k.upper()}: {v}" for k, v in cand.metrics.items())
        lines.append(f"📊 <b>Métriques export :</b> {escape_html(metrics_txt)}")

    lines.extend(
        [
            "",
            "🧮 <b>Calcul fiscal exact (Franchise TVA + URSSAF) :</b>",
            f"  • CA conservateur : {fin.ca_conservateur_eur:.2f} €",
            f"  • Commission revente ({fee_pct:.1f} %) : -{fin.resale_fee_eur:.2f} €",
            f"  • URSSAF ({urssaf_pct:.3f} %) : -{fin.urssaf_eur:.2f} €",
            f"  • Prix d'achat TTC : -{fin.pa_ttc_eur:.2f} €",
            f"  • <b>Bénéfice NET exact : {fin.net_profit_eur:+.2f} €</b>",
        ]
    )

    if evaluation.merged_red_flags:
        lines.append("")
        lines.append("⚠️ <b>Points d'attention :</b>")
        for flag in evaluation.merged_red_flags:
            lines.append(f"  • {escape_html(flag)}")
    else:
        lines.extend(["", "✅ <b>Audit Spam &amp; Marque :</b> 0 spam Wayback • 0 marque détectée"])

    inpi_url = escape_html(tm.inpi_search_url)
    wb_url = escape_html(wb.wayback_url)
    lines.extend(
        [
            "",
            f'🔍 <a href="{inpi_url}">Vérification INPI 1-clic (OBLIGATOIRE avant enchère)</a>',
            f'🕰 <a href="{wb_url}">Voir les archives Wayback Machine</a>',
        ]
    )
    if cand.url:
        lines.append(f'🏛 <a href="{escape_html(cand.url)}">Ouvrir {escape_html(platform_label)}</a>')

    lines.extend(
        [
            "",
            "🛠 <b>Checklist 60s :</b> Vérif INPI 1-clic • Profil backlinks propre • Plafond ≤ PA_max_HT",
        ]
    )

    return "\n".join(lines)

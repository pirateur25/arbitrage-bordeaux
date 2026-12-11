"""Formatage des alertes Telegram ultra-lisibles pour le Module A (PC Part-Out Bordeaux)."""

from __future__ import annotations

from src.common.notifier import escape_html
from src.pc_partout.models import ListingEvaluation


FIELD_TEST_CHECKLIST = (
    "GPU-Z • CPU-Z • CrystalDiskInfo • OCCT 3 min • Attestation de vente"
)


def format_pc_partout_alert(
    evaluation: ListingEvaluation,
    *,
    paper_mode: bool = False,
) -> str:
    """Construit le message HTML Telegram pour une opportunité PC Part-Out qualifiée."""
    listing = evaluation.listing
    est = evaluation.estimate
    fin = evaluation.financials

    badge = "🧪 <b>[PAPER TRADING]</b> " if paper_mode else "🔥 <b>ALERTE PART-OUT</b> "
    source_label = {
        "leboncoin_imap": "Leboncoin (Alerte IMAP)",
        "dealabs_rss": "Dealabs (RSS officiel)",
        "manual": "Analyse manuelle",
    }.get(listing.source, listing.source)

    loc = listing.location
    if listing.postal_code and listing.postal_code not in loc:
        loc = f"{loc} ({listing.postal_code})".strip()
    loc_line = f"📍 {escape_html(loc)}" if loc else "📍 Localisation non précisée"

    pa_status = (
        f"✅ Sous PA_max ({fin.margin_vs_pa_max_eur:+.0f} € de marge négo)"
        if fin.margin_vs_pa_max_eur >= 0
        else f"⚠️ Au-dessus de PA_max (négocier {abs(fin.margin_vs_pa_max_eur):.0f} €)"
    )

    urssaf_pct = fin.urssaf_rate * 100.0
    regime_label = "ACRE" if abs(fin.urssaf_rate - 0.09415) < 0.0005 else "URSSAF"

    lines: list[str] = [
        f"{badge}<b>{escape_html(listing.title)}</b>",
        f"📡 Source : {escape_html(source_label)} | {loc_line}",
        "",
        f"💶 <b>Prix affiché : {fin.asking_price_eur:.0f} €</b>  vs  <b>PA_max (63 %) : {fin.pa_max_eur:.0f} €</b>",
        f"   └ {escape_html(pa_status)}",
        f"🎯 <b>GAIN NET ESTIMÉ ({regime_label}) : +{fin.net_profit_eur:.2f} €</b> (ROI {fin.roi_pct:.1f} % | Confiance {est.confidence_0_to_10}/10)",
        "",
        "🧩 <b>Pièces identifiées &amp; canal conseillé :</b>",
    ]

    for comp in fin.priced_components:
        canal_tag = "🤝 LBC main propre" if comp.channel == "lbc_hand" else "📦 eBay Pro #175673"
        extra = ""
        if comp.channel == "ebay_pro":
            extra = f" [frais {comp.ebay_fee_ttc_eur:.2f} € + port {comp.shipping_cost_eur:.2f} €]"
        lines.append(
            f"  • <b>{escape_html(comp.model_name)}</b> : {comp.conservative_price_eur:.0f} € — {canal_tag}{extra}"
        )

    lines.extend(
        [
            "",
            "📊 <b>Décomposition fiscale &amp; frais (France déc. 2026) :</b>",
            f"  • Somme cotes conservatrices : {fin.sum_conservative_eur:.2f} €",
            f"  • CA brut encaissé : {fin.ca_brut_eur:.2f} €",
            f"  • Frais eBay Pro TTC (9,42 % + 0,42 €) : -{fin.ebay_fees_ttc_eur:.2f} €",
            f"  • Ports Mondial Relay : -{fin.shipping_costs_eur:.2f} €",
            f"  • Cotisations URSSAF ({urssaf_pct:.3f} %) : -{fin.urssaf_eur:.2f} €",
            f"  • <b>Bénéfice NET exact : {fin.net_profit_eur:+.2f} €</b>",
        ]
    )

    if fin.ssd_warning:
        lines.extend(["", f"⚠️ <i>{escape_html(fin.ssd_warning)}</i>"])

    if evaluation.merged_red_flags:
        lines.append("")
        lines.append("🚩 <b>Red flags à vérifier :</b>")
        for flag in evaluation.merged_red_flags:
            lines.append(f"  • {escape_html(flag)}")
    else:
        lines.extend(["", "✅ <b>Red flags :</b> Aucun red flag critique détecté"])

    if listing.url:
        safe_url = escape_html(listing.url)
        lines.extend(["", f'🔗 <a href="{safe_url}">Voir l\'annonce directe</a>'])

    lines.extend(
        [
            "",
            f"🛠 <b>Tests terrain :</b> {escape_html(FIELD_TEST_CHECKLIST)}",
        ]
    )

    return "\n".join(lines)


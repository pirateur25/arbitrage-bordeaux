"""Calculateur financier & fiscal 100 % déterministe (France Décembre 2026).

Ne laisse JAMAIS le LLM calculer les frais eBay, les cotisations URSSAF, PA_max
ou le bénéfice net : le LLM extrait les pièces et leurs cotes brutes, Python
calcule les euros exacts au centime près en `Decimal`.
"""

from __future__ import annotations

import re
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from src.common.config import Settings, load_prices_ref
from src.pc_partout.models import (
    ComponentCategory,
    ComponentEstimate,
    FinancialBreakdown,
    ListingEvaluation,
    PCPartsEstimate,
    PricedComponent,
    RawListing,
    ResaleChannel,
)


EBAY_CATEGORIES: set[ComponentCategory] = {
    "ram_ddr5",
    "ram_ddr4",
    "cpu_mb_bundle",
    "cpu",
    "motherboard",
}

CHANNEL_LABELS: dict[ResaleChannel, str] = {
    "lbc_hand": "LBC main propre Bordeaux (0 %)",
    "ebay_pro": "eBay Pro #175673 (9,42 % + 0,42 €)",
}

DEFAULT_SHIPPING_BY_CATEGORY: dict[str, Decimal] = {
    "ram_ddr5": Decimal("4.15"),
    "ram_ddr4": Decimal("4.15"),
    "cpu": Decimal("4.15"),
    "motherboard": Decimal("5.99"),
    "cpu_mb_bundle": Decimal("5.99"),
    "default": Decimal("5.49"),
}

DEFECT_PATTERNS = re.compile(
    r"\b(hs|hors\s+service|en\s+panne|ne\s+s['’]allume|ne\s+d[eé]marre|"
    r"pour\s+pi[eè]ces|d[eé]fectueu\w*|artefact\w*|[eé]cran\s+noir|"
    r"cass[eé]\w*|sans\s+affichage|ventilo\s+hs|glitch)\b",
    re.IGNORECASE,
)

PRO_SELLER_PATTERNS = re.compile(
    r"\b(professionnel|boutique|magasin|siret|facture\s+tva|tva\s+r[eé]cup[eé]rable|"
    r"garantie\s+(?:12|24|36)\s+mois|entreprise|sarl|sasu|eurl)\b",
    re.IGNORECASE,
)

VAGUE_DESC_PATTERNS = re.compile(
    r"\b(je\s+n['’]y\s+connais\s+rien|je\s+connais\s+pas|voir\s+photo\w*|"
    r"pas\s+plus\s+d['’]info\w*|[aà]\s+v[eé]rifier|config\s+inconnue)\b",
    re.IGNORECASE,
)


def _d(value: float | int | str | Decimal) -> Decimal:
    return Decimal(str(value))


def _r2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def assign_channel(category: ComponentCategory) -> ResaleChannel:
    """Canal 1 (LBC main propre) pour GPU & bloc résiduel, Canal 2 (eBay Pro) pour RAM & CPU/CM."""
    return "ebay_pro" if category in EBAY_CATEGORIES else "lbc_hand"


def _infer_ssd_capacity_tb(text: str) -> float:
    """Estime la capacité d'un SSD en To pour appliquer le plafond prudent fin 2026."""
    match_tb = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:to|tb)\b", text, re.IGNORECASE)
    if match_tb:
        return max(0.5, float(match_tb.group(1).replace(",", ".")))
    match_gb = re.search(r"(\d{3,4})\s*(?:go|gb)\b", text, re.IGNORECASE)
    if match_gb:
        return max(0.25, float(match_gb.group(1)) / 1000.0)
    return 1.0


def _consolidate_components(
    components: list[ComponentEstimate],
    ssd_policy: dict[str, Any],
) -> tuple[list[ComponentEstimate], bool]:
    """Fusionne CPU + Carte mère séparés en un bundle eBay unique et plafonne les SSD NVMe."""
    cpus = [c for c in components if c.category == "cpu"]
    mbs = [c for c in components if c.category == "motherboard"]
    has_bundle = any(c.category == "cpu_mb_bundle" for c in components)

    normalized: list[ComponentEstimate] = []
    skip_ids: set[int] = set()

    # Si CPU et CM sont extraits séparément, les regrouper en un seul lot eBay Pro (1 vente, 1 port)
    if cpus and mbs and not has_bundle:
        cpu = cpus[0]
        mb = mbs[0]
        skip_ids.add(id(cpu))
        skip_ids.add(id(mb))
        merged_notes = " ; ".join(n for n in [cpu.notes, mb.notes] if n).strip()
        normalized.append(
            ComponentEstimate(
                category="cpu_mb_bundle",
                model_name=f"Bundle {cpu.model_name} + {mb.model_name}",
                conservative_price_eur=float(
                    _r2(_d(cpu.conservative_price_eur) + _d(mb.conservative_price_eur))
                ),
                high_price_eur=float(
                    _r2(_d(cpu.high_price_eur) + _d(mb.high_price_eur))
                ),
                notes=merged_notes or "Regroupé en bundle CPU/CM pour optimiser frais eBay & port",
            )
        )

    max_per_tb = float(ssd_policy.get("max_conservative_per_tb_eur", 45.0))
    max_total = float(ssd_policy.get("max_conservative_total_eur", 90.0))
    has_ssd = False

    for comp in components:
        if id(comp) in skip_ids:
            continue

        is_ssd = comp.category == "ssd_nvme" or bool(
            re.search(r"\b(ssd|nvme|m\.2)\b", comp.model_name, re.IGNORECASE)
        )
        if is_ssd:
            has_ssd = True

        # Garde-fou anti-surévaluation des SSD NVMe isolés (baisse NAND fin 2026)
        if comp.category == "ssd_nvme":
            cap_tb = _infer_ssd_capacity_tb(comp.model_name)
            ssd_cap_eur = min(max_total, round(cap_tb * max_per_tb, 2))
            if comp.conservative_price_eur > ssd_cap_eur:
                extra_note = (
                    f"Plafonné à {ssd_cap_eur:.0f} € (baisse NAND fin 2026, écoulement < 7j)"
                )
                combined_note = (
                    f"{comp.notes} | {extra_note}" if comp.notes else extra_note
                )
                comp = comp.model_copy(
                    update={
                        "conservative_price_eur": ssd_cap_eur,
                        "notes": combined_note,
                    }
                )
        normalized.append(comp)

    return normalized, has_ssd


def calculate_financials(
    *,
    asking_price_eur: float,
    estimate: PCPartsEstimate,
    settings: Settings | None = None,
    prices_ref: dict[str, Any] | None = None,
    urssaf_rate: float | None = None,
    ebay_charge_shipping_to_buyer: bool | None = None,
    pa_max_multiplier: float | None = None,
) -> FinancialBreakdown:
    """Calcule PA_max, CA brut, frais eBay Pro TTC, ports Mondial Relay, URSSAF et bénéfice net."""
    cfg = settings or Settings()
    ref = prices_ref if prices_ref is not None else load_prices_ref(cfg.prices_ref_path)
    fiscal_ref = ref.get("fiscal_rules", {})
    ssd_policy = ref.get("ssd_nvme_policy", {})

    effective_urssaf = _d(
        urssaf_rate if urssaf_rate is not None else cfg.effective_urssaf_rate
    )
    ebay_fee_ttc_rate = _d(cfg.ebay_fee_ht_rate) * _d(cfg.ebay_vat_multiplier)
    ebay_fixed_fee = _d(cfg.ebay_fixed_fee_ttc_eur)
    charge_shipping = (
        ebay_charge_shipping_to_buyer
        if ebay_charge_shipping_to_buyer is not None
        else cfg.ebay_charge_shipping_to_buyer
    )
    pa_mult = _d(pa_max_multiplier if pa_max_multiplier is not None else cfg.pa_max_multiplier)

    shipping_ref = fiscal_ref.get("ebay_shipping_mondial_relay_eur", {})
    shipping_map = {
        k: _d(v) for k, v in shipping_ref.items()
    } or DEFAULT_SHIPPING_BY_CATEGORY

    consolidated, has_ssd_in_components = _consolidate_components(
        estimate.components, ssd_policy
    )
    has_ssd = has_ssd_in_components or bool(estimate.ssd_storage)

    asking = _r2(_d(asking_price_eur))
    sum_conservative = Decimal("0.00")
    total_ca_brut = Decimal("0.00")
    total_ebay_fees = Decimal("0.00")
    total_shipping = Decimal("0.00")
    priced_items: list[PricedComponent] = []

    for comp in consolidated:
        cons_price = _r2(_d(comp.conservative_price_eur))
        if cons_price <= Decimal("0.00"):
            continue
        sum_conservative += cons_price
        channel = assign_channel(comp.category)

        if channel == "ebay_pro":
            shipping_cost = _r2(
                shipping_map.get(
                    comp.category,
                    shipping_map.get("default", Decimal("5.49")),
                )
            )
            shipping_charged = shipping_cost if charge_shipping else Decimal("0.00")
            line_ca_brut = _r2(cons_price + shipping_charged)
            ebay_fee_ttc = _r2(line_ca_brut * ebay_fee_ttc_rate + ebay_fixed_fee)
        else:
            shipping_cost = Decimal("0.00")
            shipping_charged = Decimal("0.00")
            line_ca_brut = cons_price
            ebay_fee_ttc = Decimal("0.00")

        total_ca_brut += line_ca_brut
        total_ebay_fees += ebay_fee_ttc
        total_shipping += shipping_cost

        priced_items.append(
            PricedComponent(
                category=comp.category,
                model_name=comp.model_name,
                channel=channel,
                channel_label=CHANNEL_LABELS[channel],
                conservative_price_eur=float(cons_price),
                shipping_charged_eur=float(shipping_charged),
                shipping_cost_eur=float(shipping_cost),
                ebay_fee_ttc_eur=float(ebay_fee_ttc),
                notes=comp.notes,
            )
        )

    sum_conservative = _r2(sum_conservative)
    total_ca_brut = _r2(total_ca_brut)
    total_ebay_fees = _r2(total_ebay_fees)
    total_shipping = _r2(total_shipping)

    pa_max = _r2(sum_conservative * pa_mult)
    margin_vs_pa_max = _r2(pa_max - asking)

    # URSSAF prélevé sur 100 % du CA brut encaissé (ports facturés inclus)
    urssaf = _r2(total_ca_brut * effective_urssaf)
    net_profit = _r2(total_ca_brut - asking - total_ebay_fees - total_shipping - urssaf)
    roi_pct = (
        float(_r2((net_profit / asking) * Decimal("100")))
        if asking > Decimal("0.00")
        else 0.0
    )

    ssd_warning = (
        ssd_policy.get(
            "warning",
            "Prix NAND en baisse fin 2026 : ne jamais surévaluer les SSD NVMe et prévoir un écoulement < 7 jours.",
        )
        if has_ssd
        else None
    )

    return FinancialBreakdown(
        asking_price_eur=float(asking),
        sum_conservative_eur=float(sum_conservative),
        pa_max_eur=float(pa_max),
        margin_vs_pa_max_eur=float(margin_vs_pa_max),
        ca_brut_eur=float(total_ca_brut),
        ebay_fees_ttc_eur=float(total_ebay_fees),
        shipping_costs_eur=float(total_shipping),
        urssaf_rate=float(effective_urssaf),
        urssaf_eur=float(urssaf),
        net_profit_eur=float(net_profit),
        roi_pct=roi_pct,
        has_ssd_nvme=has_ssd,
        ssd_warning=ssd_warning,
        priced_components=priced_items,
    )


def detect_deterministic_red_flags(
    listing: RawListing,
    estimate: PCPartsEstimate,
    financials: FinancialBreakdown,
) -> list[str]:
    """Détecte de manière déterministe les red flags majeurs et les fusionne avec ceux de Gemini."""
    flags: list[str] = []
    full_text = f"{listing.title}\n{listing.description}"

    # 1. PC sans GPU dédié
    has_gpu_component = any(c.category == "gpu" for c in estimate.components)
    if not estimate.gpu and not has_gpu_component:
        flags.append("PC sans GPU dédié identifié")
    elif re.search(r"\b(sans\s+(?:gpu|carte\s+graphique|cg)|pas\s+de\s+carte\s+graphique)\b", full_text, re.IGNORECASE):
        flags.append("Mention explicite « sans carte graphique »")

    # 2. DDR4 au lieu de DDR5
    has_ddr4_comp = any(c.category == "ram_ddr4" for c in estimate.components)
    has_ddr5_comp = any(c.category == "ram_ddr5" for c in estimate.components)
    if estimate.ram_type == "DDR4" or (has_ddr4_comp and not has_ddr5_comp):
        flags.append("RAM DDR4 au lieu de DDR5 (hors anomalie DDR5 2026)")
    elif re.search(r"\bddr4\b", full_text, re.IGNORECASE) and not re.search(
        r"\bddr5\b", full_text, re.IGNORECASE
    ):
        flags.append("RAM DDR4 détectée dans l'annonce (au lieu de DDR5)")

    # 3. Annonce professionnelle (red flag critique sur Leboncoin ; attendu sur Dealabs promo)
    if listing.source != "dealabs_rss" and (
        listing.seller_type == "pro" or PRO_SELLER_PATTERNS.search(full_text)
    ):
        flags.append("Annonce professionnelle / boutique détectée")

    # 4. Pièce défectueuse / HS
    if DEFECT_PATTERNS.search(full_text):
        flags.append("Pièce potentiellement défectueuse / HS / pour pièces")

    # 5. Description floue ou trop courte
    if len((listing.description or "").strip()) < 35 or VAGUE_DESC_PATTERNS.search(full_text):
        flags.append("Description floue ou incomplète (vérifier références exactes avant déplacement)")

    # 6. Prix anormalement bas suspect (risque arnaque)
    if (
        listing.price_eur is not None
        and listing.price_eur > 0
        and financials.sum_conservative_eur >= 600.0
        and listing.price_eur < 0.25 * financials.sum_conservative_eur
    ):
        flags.append(
            f"Prix anormalement bas suspect ({listing.price_eur:.0f} € vs cote {financials.sum_conservative_eur:.0f} €) — prudence arnaque"
        )

    # Fusion sans doublons (ordre préservé)
    merged: list[str] = []
    seen_lower: set[str] = set()
    for flag in [*flags, *estimate.red_flags]:
        cleaned = flag.strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen_lower:
            seen_lower.add(key)
            merged.append(cleaned)
    return merged


def evaluate_listing(
    *,
    listing: RawListing,
    estimate: PCPartsEstimate,
    settings: Settings | None = None,
    prices_ref: dict[str, Any] | None = None,
) -> ListingEvaluation:
    """Exécute le calcul déterministe complet et applique les règles d'alerte anti-spam."""
    cfg = settings or Settings()
    asking = listing.price_eur if listing.price_eur is not None else 0.0
    financials = calculate_financials(
        asking_price_eur=asking,
        estimate=estimate,
        settings=cfg,
        prices_ref=prices_ref,
    )
    merged_flags = detect_deterministic_red_flags(listing, estimate, financials)

    rejection_reasons: list[str] = []
    if listing.price_eur is None or listing.price_eur <= 0:
        rejection_reasons.append("Prix affiché absent ou invalide")
    if financials.net_profit_eur < cfg.min_net_profit_eur:
        rejection_reasons.append(
            f"Bénéfice net insuffisant ({financials.net_profit_eur:.2f} € < seuil {cfg.min_net_profit_eur:.2f} €)"
        )
    if estimate.confidence_0_to_10 < cfg.min_confidence:
        rejection_reasons.append(
            f"Score de confiance insuffisant ({estimate.confidence_0_to_10}/10 < seuil {cfg.min_confidence}/10)"
        )

    should_alert = len(rejection_reasons) == 0

    return ListingEvaluation(
        listing=listing,
        estimate=estimate,
        financials=financials,
        merged_red_flags=merged_flags,
        should_alert=should_alert,
        rejection_reasons=rejection_reasons,
    )

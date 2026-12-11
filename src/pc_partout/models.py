"""Schémas Pydantic du Module A (PC Part-Out Bordeaux)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


ResaleChannel = Literal["lbc_hand", "ebay_pro"]

ComponentCategory = Literal[
    "gpu",
    "ram_ddr5",
    "ram_ddr4",
    "cpu_mb_bundle",
    "cpu",
    "motherboard",
    "residual_block",
    "case",
    "psu",
    "ssd_nvme",
    "cooler",
    "other",
]


class RawListing(BaseModel):
    """Annonce brute issue d'une source officielle (email IMAP Leboncoin ou RSS Dealabs)."""

    source: Literal["leboncoin_imap", "dealabs_rss", "manual"]
    title: str
    price_eur: float | None = Field(default=None, ge=0.0)
    location: str = ""
    postal_code: str = ""
    description: str = ""
    url: str = ""
    seller_type: Literal["private", "pro", "unknown"] = "unknown"
    published_at: str | None = None
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class ComponentEstimate(BaseModel):
    """Estimation conservatrice d'une pièce ou d'un lot de pièces extraite par Gemini."""

    category: ComponentCategory
    model_name: str
    conservative_price_eur: float = Field(ge=0.0)
    high_price_eur: float = Field(ge=0.0)
    notes: str = ""


class PCPartsEstimate(BaseModel):
    """Sortie structurée JSON retournée par Gemini (aucun calcul fiscal dans ce schéma)."""

    gpu: str | None = None
    ram: str | None = None
    ram_type: Literal["DDR5", "DDR4", "DDR3", "unknown"] = "unknown"
    cpu: str | None = None
    motherboard: str | None = None
    psu: str | None = None
    case_model: str | None = None
    ssd_storage: str | None = None
    components: list[ComponentEstimate] = Field(default_factory=list)
    confidence_0_to_10: int = Field(ge=0, le=10)
    red_flags: list[str] = Field(default_factory=list)
    reasoning: str = ""


class PricedComponent(BaseModel):
    """Composant valorisé avec son canal de revente optimal et ses frais calculés en Python."""

    category: ComponentCategory
    model_name: str
    channel: ResaleChannel
    channel_label: str
    conservative_price_eur: float
    shipping_charged_eur: float
    shipping_cost_eur: float
    ebay_fee_ttc_eur: float
    notes: str = ""


class FinancialBreakdown(BaseModel):
    """Calcul financier & fiscal 100 % déterministe (France Décembre 2026)."""

    asking_price_eur: float
    sum_conservative_eur: float
    pa_max_eur: float
    margin_vs_pa_max_eur: float
    ca_brut_eur: float
    ebay_fees_ttc_eur: float
    shipping_costs_eur: float
    urssaf_rate: float
    urssaf_eur: float
    net_profit_eur: float
    roi_pct: float
    has_ssd_nvme: bool = False
    ssd_warning: str | None = None
    priced_components: list[PricedComponent] = Field(default_factory=list)


class ListingEvaluation(BaseModel):
    """Évaluation complète combinant extraction Gemini, red flags et calcul déterministe."""

    listing: RawListing
    estimate: PCPartsEstimate
    financials: FinancialBreakdown
    merged_red_flags: list[str] = Field(default_factory=list)
    should_alert: bool
    rejection_reasons: list[str] = Field(default_factory=list)


"""Schémas Pydantic du Module B (Domaines expirés SEO .fr)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


DomainPlatform = Literal["kifdom", "webexpire", "milodomain", "manual", "other"]


class RawDomainCandidate(BaseModel):
    """Domaine `.fr` expirant issu d'un CSV/TXT téléchargé ou d'un email d'alerte IMAP."""

    domain: str
    platform: DomainPlatform = "kifdom"
    source: Literal["csv_file", "txt_file", "imap_alert", "manual"] = "csv_file"
    price_eur: float = Field(default=30.0, ge=0.0)
    price_is_ht: bool = True
    auction_end_at: str | None = None
    url: str = ""
    metrics: dict[str, Any] = Field(default_factory=dict)  # ex. TF, CF, RD, DR si fournis dans le CSV


class WaybackAuditResult(BaseModel):
    """Résultat de l'audit historique via l'API publique Wayback Machine CDX."""

    domain: str
    has_history: bool = False
    first_capture_year: int | None = None
    last_capture_year: int | None = None
    total_captures: int = 0
    active_years_count: int = 0
    continuity_score: float = Field(default=0.0, ge=0.0, le=1.0)
    redirect_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    sample_urls: list[str] = Field(default_factory=list)
    spam_flags: list[str] = Field(default_factory=list)
    is_spam: bool = False
    api_error: str | None = None
    wayback_url: str = ""


class TrademarkMatch(BaseModel):
    """Correspondance potentielle de marque déposée (INPI / heuristique)."""

    brand_name: str
    status: str = "active"
    source: Literal["heuristic_notorious", "inpi_api"] = "inpi_api"
    nice_classes: list[str] = Field(default_factory=list)
    details: str = ""


class TrademarkAuditResult(BaseModel):
    """Résultat de l'audit anti-marque déposée (INPI + heuristique stricte)."""

    domain: str
    radical: str
    is_blocked: bool = False
    matches: list[TrademarkMatch] = Field(default_factory=list)
    blocking_reasons: list[str] = Field(default_factory=list)
    inpi_search_url: str = ""
    api_checked: bool = False
    api_error: str | None = None


class DomainAuditEstimate(BaseModel):
    """Sortie JSON structurée retournée par Gemini (aucun calcul fiscal dans ce schéma)."""

    niche: str = Field(description="Thématique principale du domaine en France (ex. Travaux B2B, Immo)")
    brandability_score_0_to_10: int = Field(ge=0, le=10)
    seo_coherence_score_0_to_10: int = Field(ge=0, le=10)
    overall_score_0_to_10: int = Field(ge=0, le=10)
    conservative_resale_eur: float = Field(ge=0.0)
    optimistic_resale_eur: float = Field(ge=0.0)
    target_buyer_profile: str = ""
    wayback_coherence_summary: str = ""
    red_flags: list[str] = Field(default_factory=list)
    reasoning: str = ""


class DomainFinancialBreakdown(BaseModel):
    """Calcul financier & fiscal 100 % déterministe (franchise en base de TVA + URSSAF ACRE)."""

    input_price_eur: float
    price_is_ht: bool
    vat_rate: float
    pa_ttc_eur: float
    ca_conservateur_eur: float
    resale_fee_rate: float
    resale_fee_eur: float
    urssaf_rate: float
    urssaf_eur: float
    pa_max_ttc_eur: float
    pa_max_ht_eur: float
    margin_vs_pa_max_ttc_eur: float
    net_profit_eur: float
    net_margin_pct: float


class DomainEvaluation(BaseModel):
    """Évaluation complète combinant Wayback, INPI, Gemini et calcul financier déterministe."""

    candidate: RawDomainCandidate
    wayback: WaybackAuditResult
    trademark: TrademarkAuditResult
    estimate: DomainAuditEstimate
    financials: DomainFinancialBreakdown
    merged_red_flags: list[str] = Field(default_factory=list)
    should_alert: bool
    rejection_reasons: list[str] = Field(default_factory=list)

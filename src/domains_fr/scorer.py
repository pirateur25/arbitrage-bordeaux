"""Scoring sémantique Gemini + Calculateur financier 100 % déterministe pour domaines `.fr`.

Règle stricte : le LLM (Gemini `google-genai`) évalue uniquement la qualité sémantique,
la thématique, la cohérence Wayback et la fourchette de revente conservatrice.
TOUS les calculs financiers (conversion HT -> TTC en franchise de TVA, commission Flipio/direct,
URSSAF Micro-BIC ACRE 9,415 %, PA_max_TTC et bénéfice net) sont calculés en Python (`Decimal`).
"""

from __future__ import annotations

import json
import logging
import re
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Callable

from google import genai
from google.genai import types

from src.common.config import Settings
from src.domains_fr.models import (
    DomainAuditEstimate,
    DomainEvaluation,
    DomainFinancialBreakdown,
    RawDomainCandidate,
    TrademarkAuditResult,
    WaybackAuditResult,
)
from src.domains_fr.trademark_checker import extract_domain_radical


logger = logging.getLogger(__name__)


def _d(value: float | int | str | Decimal) -> Decimal:
    return Decimal(str(value))


def _r2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def calculate_domain_financials(
    *,
    input_price_eur: float,
    price_is_ht: bool,
    conservative_resale_eur: float,
    settings: Settings | None = None,
    vat_rate: float | None = None,
    resale_fee_rate: float | None = None,
    urssaf_rate: float | None = None,
    min_net_profit_eur: float | None = None,
) -> DomainFinancialBreakdown:
    """Calcule PA_TTC, PA_max_TTC, PA_max_HT, URSSAF, commission et bénéfice net exact en Decimal.

    Formule d'enchère maximale demandée :
        PA_max_TTC = CA_conservateur * (1 - taux_commission - taux_URSSAF) - min_net_profit_eur
    """
    cfg = settings or Settings()
    vat = _d(vat_rate if vat_rate is not None else cfg.domains_vat_rate)
    fee_rate = _d(resale_fee_rate if resale_fee_rate is not None else cfg.domains_resale_fee_rate)
    urssaf_r = _d(urssaf_rate if urssaf_rate is not None else cfg.effective_urssaf_rate)
    target_min_net = _d(
        min_net_profit_eur if min_net_profit_eur is not None else cfg.domains_min_net_profit_eur
    )

    in_price = _r2(_d(input_price_eur))
    pa_ttc = _r2(in_price * (Decimal("1") + vat)) if price_is_ht else in_price

    ca_cons = _r2(_d(conservative_resale_eur))
    resale_fee = _r2(ca_cons * fee_rate)
    urssaf = _r2(ca_cons * urssaf_r)

    raw_pa_max_ttc = ca_cons * (Decimal("1") - fee_rate - urssaf_r) - target_min_net
    pa_max_ttc = _r2(max(Decimal("0.00"), raw_pa_max_ttc))
    pa_max_ht = _r2(pa_max_ttc / (Decimal("1") + vat)) if (Decimal("1") + vat) > 0 else pa_max_ttc

    margin_vs_pa_max = _r2(pa_max_ttc - pa_ttc)
    net_profit = _r2(ca_cons - resale_fee - urssaf - pa_ttc)
    net_margin_pct = (
        float(_r2((net_profit / ca_cons) * Decimal("100")))
        if ca_cons > Decimal("0.00")
        else 0.0
    )

    return DomainFinancialBreakdown(
        input_price_eur=float(in_price),
        price_is_ht=price_is_ht,
        vat_rate=float(vat),
        pa_ttc_eur=float(pa_ttc),
        ca_conservateur_eur=float(ca_cons),
        resale_fee_rate=float(fee_rate),
        resale_fee_eur=float(resale_fee),
        urssaf_rate=float(urssaf_r),
        urssaf_eur=float(urssaf),
        pa_max_ttc_eur=float(pa_max_ttc),
        pa_max_ht_eur=float(pa_max_ht),
        margin_vs_pa_max_ttc_eur=float(margin_vs_pa_max),
        net_profit_eur=float(net_profit),
        net_margin_pct=net_margin_pct,
    )


def detect_domain_structural_red_flags(
    candidate: RawDomainCandidate,
    wayback: WaybackAuditResult,
    trademark: TrademarkAuditResult,
) -> list[str]:
    """Signale les red flags déterministes (marque, spam Wayback, structure du nom `.fr`)."""
    flags: list[str] = []
    flags.extend(trademark.blocking_reasons)
    flags.extend(wayback.spam_flags)

    radical = extract_domain_radical(candidate.domain)
    if len(radical) > 26:
        flags.append(f"Nom de domaine trop long ({len(radical)} caractères hors .fr)")
    if radical.count("-") >= 3:
        flags.append(f"Trop de tirets dans le domaine ({radical.count('-')} tirets)")
    if re.search(r"\d{3,}", radical):
        flags.append("Suite de chiffres suspecte dans le nom de domaine")
    if wayback.api_error:
        flags.append("Wayback CDX indisponible lors de l'audit — vérifier manuellement avant enchère")
    elif not wayback.has_history:
        flags.append("Aucun historique Wayback Machine détecté (faible ancienneté SEO)")

    return flags


def evaluate_domain(
    *,
    candidate: RawDomainCandidate,
    wayback: WaybackAuditResult,
    trademark: TrademarkAuditResult,
    estimate: DomainAuditEstimate,
    settings: Settings | None = None,
) -> DomainEvaluation:
    """Assemble l'audit complet, calcule les euros exacts et applique les règles anti-spam/marque."""
    cfg = settings or Settings()
    financials = calculate_domain_financials(
        input_price_eur=candidate.price_eur,
        price_is_ht=candidate.price_is_ht,
        conservative_resale_eur=estimate.conservative_resale_eur,
        settings=cfg,
    )

    structural_flags = detect_domain_structural_red_flags(candidate, wayback, trademark)
    merged_flags: list[str] = []
    seen_low: set[str] = set()
    for f in [*structural_flags, *estimate.red_flags]:
        cleaned = f.strip()
        if cleaned and cleaned.lower() not in seen_low:
            seen_low.add(cleaned.lower())
            merged_flags.append(cleaned)

    rejection_reasons: list[str] = []
    if trademark.is_blocked:
        rejection_reasons.append("Bloqué : risque marque déposée INPI/notoire")
    if wayback.is_spam:
        rejection_reasons.append("Bloqué : historique Wayback spammé / redirections 301 massives")
    if financials.pa_ttc_eur <= 0:
        rejection_reasons.append("Prix d'achat TTC invalide")
    if financials.net_profit_eur < cfg.domains_min_net_profit_eur:
        rejection_reasons.append(
            f"Gain net insuffisant ({financials.net_profit_eur:.2f} € < seuil {cfg.domains_min_net_profit_eur:.2f} €)"
        )
    if estimate.overall_score_0_to_10 < cfg.domains_min_score:
        rejection_reasons.append(
            f"Score insuffisant ({estimate.overall_score_0_to_10}/10 < seuil {cfg.domains_min_score}/10)"
        )

    return DomainEvaluation(
        candidate=candidate,
        wayback=wayback,
        trademark=trademark,
        estimate=estimate,
        financials=financials,
        merged_red_flags=merged_flags,
        should_alert=len(rejection_reasons) == 0,
        rejection_reasons=rejection_reasons,
    )


def build_domain_system_prompt() -> str:
    return """Tu es un expert SEO français spécialisé dans l'achat-revente rapide (15-30 jours) de noms de domaine expirés `.fr` sur le marché français (agences SEO, éditeurs de sites, Flipio) en 2026-2027.

RÔLE STRICT :
1. Évalue la qualité intrinsèque du nom `.fr` :
   - Longueur, mémorabilité, prononçabilité, absence de tirets multiples ou chiffres aléatoires.
   - Potentiel commercial en France : niches porteuses (B2B, immobilier, travaux/rénovation, finance/crédit/assurance, tech/SaaS, santé/bien-être, business local à forte valeur ajoutée).
2. Évalue la cohérence des URLs archivées Wayback Machine (thématique homogène et propre vs changement brutal / contenu creux / spam).
3. Estime une fourchette de revente réaliste à 15-30 jours auprès d'éditeurs SEO / agences / Flipio :
   - `conservative_resale_eur` : prix CONSERVATEUR de vente rapide (généralement 150 à 350 € pour un bon `.fr` propre ; 0 à 120 € pour un domaine médiocre ou trop générique/long).
   - `optimistic_resale_eur` : borne haute réaliste.
   - Ne JAMAIS calculer la TVA, la commission, l'URSSAF, PA_max ou le gain net : Python fait tous les calculs financiers.
4. Attribue `overall_score_0_to_10` :
   - 8-10 : excellent `.fr` court/clair dans une niche rentable, historique Wayback ancien et cohérent, 0 doute.
   - 7 : bon `.fr` propre et facilement revendable 180-300 € en 15-30 jours.
   - 4-6 : domaine moyen, trop long/niche faible, ou historique limité.
   - 0-3 : domaine sans valeur, incohérent, spammé ou risqué juridiquement (marque/nom propre).

Réponds uniquement selon le schéma JSON structuré demandé, en français."""


def build_domain_user_prompt(
    candidate: RawDomainCandidate,
    wayback: WaybackAuditResult,
    trademark: TrademarkAuditResult,
) -> str:
    metrics_str = json.dumps(candidate.metrics, ensure_ascii=False) if candidate.metrics else "Aucune"
    urls_preview = "\n  - ".join(wayback.sample_urls[:10]) if wayback.sample_urls else "(aucune URL archivée)"
    return (
        f"Domaine : {candidate.domain}\n"
        f"Plateforme : {candidate.platform}\n"
        f"Prix observé : {candidate.price_eur:.2f} € ({'HT' if candidate.price_is_ht else 'TTC'})\n"
        f"Métriques export plateforme : {metrics_str}\n"
        f"Historique Wayback :\n"
        f"  - Première capture : {wayback.first_capture_year or 'Aucune'}\n"
        f"  - Dernière capture : {wayback.last_capture_year or 'Aucune'}\n"
        f"  - Captures HTML analysées : {wayback.total_captures} ({wayback.active_years_count} années actives, continuité {wayback.continuity_score})\n"
        f"  - Ratio redirections 301/302 : {wayback.redirect_ratio * 100:.1f} %\n"
        f"  - Spam détecté automatiquement : {wayback.spam_flags or 'Aucun'}\n"
        f"  - Échantillon URLs archivées :\n  - {urls_preview}\n"
        f"Audit Marque INPI/Heuristique : {'BLOQUÉ -> ' + '; '.join(trademark.blocking_reasons) if trademark.is_blocked else 'Aucun blocage automatique'}"
    )


class DomainScorer:
    """Score un domaine `.fr` via Gemini puis exécute le calcul financier déterministe."""

    def __init__(
        self,
        settings: Settings,
        *,
        genai_client: Any | None = None,
        extractor_fn: Callable[[RawDomainCandidate, WaybackAuditResult, TrademarkAuditResult], DomainAuditEstimate] | None = None,
        skip_llm_on_hard_block: bool = True,
    ) -> None:
        self.settings = settings
        self._genai_client = genai_client
        self._extractor_fn = extractor_fn
        self.skip_llm_on_hard_block = skip_llm_on_hard_block
        self._system_prompt = build_domain_system_prompt()

    def _get_client(self) -> Any:
        if self._genai_client is not None:
            return self._genai_client
        if not self.settings.gemini_api_key:
            raise RuntimeError(
                "GEMINI_API_KEY manquant : renseignez votre clé API Google Gemini dans `.env`."
            )
        self._genai_client = genai.Client(api_key=self.settings.gemini_api_key)
        return self._genai_client

    def estimate_with_gemini(
        self,
        candidate: RawDomainCandidate,
        wayback: WaybackAuditResult,
        trademark: TrademarkAuditResult,
    ) -> DomainAuditEstimate:
        """Extrait le scoring sémantique et la fourchette de revente via Gemini."""
        if self.skip_llm_on_hard_block and (trademark.is_blocked or wayback.is_spam):
            reasons = [*trademark.blocking_reasons, *wayback.spam_flags]
            return DomainAuditEstimate(
                niche="Exclu automatiquement (audit pré-LLM)",
                brandability_score_0_to_10=0,
                seo_coherence_score_0_to_10=0,
                overall_score_0_to_10=0,
                conservative_resale_eur=0.0,
                optimistic_resale_eur=0.0,
                target_buyer_profile="Aucun (domaine rejeté)",
                wayback_coherence_summary="Rejeté avant appel LLM (marque déposée ou spam Wayback).",
                red_flags=reasons,
                reasoning="Économie de quota Gemini : domaine déjà écarté par les filtres déterministes.",
            )

        if self._extractor_fn is not None:
            return self._extractor_fn(candidate, wayback, trademark)

        client = self._get_client()
        config = types.GenerateContentConfig(
            system_instruction=self._system_prompt,
            response_mime_type="application/json",
            response_schema=DomainAuditEstimate,
            temperature=0.1,
        )
        response = client.models.generate_content(
            model=self.settings.gemini_model,
            contents=build_domain_user_prompt(candidate, wayback, trademark),
            config=config,
        )

        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, DomainAuditEstimate):
            return parsed
        if isinstance(parsed, dict):
            return DomainAuditEstimate.model_validate(parsed)

        raw_text = getattr(response, "text", None)
        if not raw_text:
            raise ValueError("Réponse Gemini vide lors du scoring du domaine.")
        return DomainAuditEstimate.model_validate_json(raw_text)

    def score_and_evaluate(
        self,
        candidate: RawDomainCandidate,
        wayback: WaybackAuditResult,
        trademark: TrademarkAuditResult,
    ) -> DomainEvaluation:
        """Pipeline complet : scoring Gemini -> calcul financier déterministe -> verdict d'alerte."""
        estimate = self.estimate_with_gemini(candidate, wayback, trademark)
        return evaluate_domain(
            candidate=candidate,
            wayback=wayback,
            trademark=trademark,
            estimate=estimate,
            settings=self.settings,
        )

"""Tests unitaires du calculateur fiscal TTC/URSSAF et du scorer Gemini (`scorer.py`)."""

from __future__ import annotations

from types import SimpleNamespace

from src.common.config import Settings
from src.domains_fr.models import (
    DomainAuditEstimate,
    RawDomainCandidate,
    TrademarkAuditResult,
    TrademarkMatch,
    WaybackAuditResult,
)
from src.domains_fr.scorer import (
    DomainScorer,
    calculate_domain_financials,
    evaluate_domain,
)


def _clean_wayback(domain: str = "renovation-gironde.fr") -> WaybackAuditResult:
    return WaybackAuditResult(
        domain=domain,
        has_history=True,
        first_capture_year=2016,
        last_capture_year=2025,
        total_captures=45,
        active_years_count=9,
        continuity_score=0.9,
        redirect_ratio=0.02,
        is_spam=False,
        wayback_url=f"https://web.archive.org/web/*/{domain}",
    )


def _clean_trademark(domain: str = "renovation-gironde.fr") -> TrademarkAuditResult:
    return TrademarkAuditResult(
        domain=domain,
        radical=domain[:-3],
        is_blocked=False,
        inpi_search_url=f"https://data.inpi.fr/recherche?q={domain[:-3]}&type=brands",
    )


def _good_estimate(resale: float = 240.0, score: int = 8) -> DomainAuditEstimate:
    return DomainAuditEstimate(
        niche="Travaux / Rénovation Gironde",
        brandability_score_0_to_10=8,
        seo_coherence_score_0_to_10=9,
        overall_score_0_to_10=score,
        conservative_resale_eur=resale,
        optimistic_resale_eur=resale + 80.0,
        target_buyer_profile="Agence SEO locale",
        wayback_coherence_summary="Propre et cohérent 2016-2025",
        red_flags=[],
    )


def test_exact_financial_math_franchise_tva_acre_flipio_zero_fee() -> None:
    """Vérifie au centime près : 45 € HT -> 54 € TTC, Flipio 0 %, URSSAF 9,415 %, PA_max_TTC."""
    settings = Settings(
        urssaf_rate=0.09415,
        domains_vat_rate=0.20,
        domains_resale_fee_rate=0.0,
        domains_min_net_profit_eur=75.0,
    )
    fin = calculate_domain_financials(
        input_price_eur=45.0,
        price_is_ht=True,
        conservative_resale_eur=240.0,
        settings=settings,
    )
    # PA_TTC = 45 * 1.20 = 54.00 €
    assert fin.pa_ttc_eur == 54.00
    # Commission Flipio = 0.00 €
    assert fin.resale_fee_eur == 0.00
    # URSSAF = 240 * 0.09415 = 22.596 -> 22.60 €
    assert fin.urssaf_eur == 22.60
    # PA_max_TTC = 240 * (1 - 0 - 0.09415) - 75.0 = 217.404 - 75 = 142.40 €
    assert fin.pa_max_ttc_eur == 142.40
    # PA_max_HT = 142.40 / 1.20 = 118.67 €
    assert fin.pa_max_ht_eur == 118.67
    # Bénéfice NET = 240.00 - 0.00 - 22.60 - 54.00 = +163.40 €
    assert fin.net_profit_eur == 163.40
    # Marge nette = 163.40 / 240 = 68.08 %
    assert fin.net_margin_pct == 68.08


def test_exact_financial_math_with_8pct_commission_and_post_acre() -> None:
    settings = Settings(
        urssaf_rate=0.12415,
        domains_vat_rate=0.20,
        domains_resale_fee_rate=0.08,
        domains_min_net_profit_eur=75.0,
    )
    fin = calculate_domain_financials(
        input_price_eur=60.0,
        price_is_ht=False,  # déjà TTC
        conservative_resale_eur=250.0,
        settings=settings,
    )
    assert fin.pa_ttc_eur == 60.00
    # Commission 8 % = 20.00 € | URSSAF 12,415 % = 31.04 €
    assert fin.resale_fee_eur == 20.00
    assert fin.urssaf_eur == 31.04
    # PA_max_TTC = 250 * (1 - 0.08 - 0.12415) - 75 = 250 * 0.79585 - 75 = 198.9625 - 75 = 123.96 €
    assert fin.pa_max_ttc_eur == 123.96
    # NET = 250 - 20 - 31.04 - 60 = 138.96 €
    assert fin.net_profit_eur == 138.96


def test_alert_gates_clean_vs_spam_vs_trademark_vs_low_profit() -> None:
    cand = RawDomainCandidate(domain="renovation-gironde.fr", platform="webexpire", price_eur=45.0, price_is_ht=True)

    # 1. Domaine propre rentable -> ALERTE OK
    ev_ok = evaluate_domain(
        candidate=cand,
        wayback=_clean_wayback(),
        trademark=_clean_trademark(),
        estimate=_good_estimate(resale=240.0, score=8),
    )
    assert ev_ok.should_alert is True
    assert ev_ok.financials.net_profit_eur == 163.40

    # 2. Domaine spammé casino/301 -> REJETÉ même avec bonne note Gemini
    spam_wb = _clean_wayback().model_copy(
        update={"is_spam": True, "spam_flags": ["Spam Wayback détecté : URLs casino/gambling (5 captures)"]}
    )
    ev_spam = evaluate_domain(
        candidate=cand,
        wayback=spam_wb,
        trademark=_clean_trademark(),
        estimate=_good_estimate(resale=300.0, score=9),
    )
    assert ev_spam.should_alert is False
    assert any("spammé" in r.lower() for r in ev_spam.rejection_reasons)

    # 3. Domaine marque déposée -> BLOQUÉ même avec énorme gain potentiel
    blocked_tm = _clean_trademark().model_copy(
        update={
            "is_blocked": True,
            "matches": [TrademarkMatch(brand_name="Renault", status="active_notorious", source="heuristic_notorious")],
            "blocking_reasons": ["MARQUE DÉPOSÉE BLOQUANTE (Renault)"],
        }
    )
    ev_tm = evaluate_domain(
        candidate=cand,
        wayback=_clean_wayback(),
        trademark=blocked_tm,
        estimate=_good_estimate(resale=400.0, score=9),
    )
    assert ev_tm.should_alert is False
    assert any("marque déposée" in r.lower() for r in ev_tm.rejection_reasons)

    # 4. Gain net < 75 € -> REJETÉ
    expensive_cand = cand.model_copy(update={"price_eur": 125.0, "price_is_ht": True})  # 150 € TTC -> NET = 67.40 €
    ev_low_net = evaluate_domain(
        candidate=expensive_cand,
        wayback=_clean_wayback(),
        trademark=_clean_trademark(),
        estimate=_good_estimate(resale=240.0, score=8),
    )
    assert ev_low_net.should_alert is False
    assert ev_low_net.financials.net_profit_eur == 67.40


def test_domain_scorer_calls_mocked_gemini_and_skips_llm_on_hard_block() -> None:
    calls = 0

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            nonlocal calls
            calls += 1
            assert config.response_schema is DomainAuditEstimate
            est = _good_estimate(resale=250.0, score=8)
            return SimpleNamespace(parsed=est, text=est.model_dump_json())

    scorer = DomainScorer(
        settings=Settings(gemini_model="gemini-3.5-flash-lite"),
        genai_client=SimpleNamespace(models=FakeModels()),
        skip_llm_on_hard_block=True,
    )
    cand = RawDomainCandidate(domain="renovation-gironde.fr", platform="kifdom", price_eur=35.0, price_is_ht=True)

    # Domaine propre -> appelle Gemini 1 fois
    ev1 = scorer.score_and_evaluate(cand, _clean_wayback(), _clean_trademark())
    assert calls == 1
    assert ev1.should_alert is True

    # Domaine bloqué marque -> économise l'appel Gemini (calls reste à 1)
    blocked_tm = _clean_trademark().model_copy(
        update={"is_blocked": True, "blocking_reasons": ["MARQUE DÉPOSÉE BLOQUANTE"]}
    )
    ev2 = scorer.score_and_evaluate(cand, _clean_wayback(), blocked_tm)
    assert calls == 1
    assert ev2.should_alert is False

"""Tests unitaires de l'audit anti-marque déposée INPI & heuristique (`trademark_checker.py`)."""

from __future__ import annotations

import httpx

from src.domains_fr.trademark_checker import (
    TrademarkChecker,
    build_inpi_search_url,
    check_notorious_trademarks,
)


def test_notorious_trademarks_blocked_without_false_positives() -> None:
    # Doit bloquer les marques notoires et enseignes
    assert len(check_notorious_trademarks("credit-renault-pro.fr")) >= 1
    assert len(check_notorious_trademarks("promo-leroymerlin.fr")) >= 1
    assert len(check_notorious_trademarks("rdvdoctolib.fr")) >= 1
    assert len(check_notorious_trademarks("bnp-patrimoine.fr")) >= 1

    # Ne doit PAS bloquer des mots français génériques (frontières de tokens sur marques courtes)
    assert check_notorious_trademarks("renovation-gironde.fr") == []
    assert check_notorious_trademarks("transfr-logistique.fr") == []  # contient "sfr" mais pas token
    assert check_notorious_trademarks("taxation-immobiliere.fr") == []  # contient "axa" mais pas token
    assert check_notorious_trademarks("redefinition-habitat.fr") == []  # contient "edf" mais pas token


def test_inpi_api_mock_blocks_active_exact_brand_and_ignores_expired() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        q = request.url.params.get("q", "").lower()
        if "solaris" in q:
            return httpx.Response(
                200,
                json={
                    "result": {
                        "hits": {
                            "hits": [
                                {
                                    "_source": {
                                        "markName": "SOLARIS ENERGIE",
                                        "status": "Enregistrée",
                                        "niceClasses": ["37", "42"],
                                    }
                                }
                            ]
                        }
                    }
                },
            )
        if "ancien" in q:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"markName": "ANCIEN HABITAT", "status": "Radiée / Expirée"}
                    ]
                },
            )
        return httpx.Response(200, json={"results": []})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        checker = TrademarkChecker(api_enabled=True, http_client=client)

        blocked = checker.check_domain("solaris-energie.fr")
        assert blocked.is_blocked is True
        assert blocked.api_checked is True
        assert any("MARQUE DÉPOSÉE BLOQUANTE" in r for r in blocked.blocking_reasons)
        assert "data.inpi.fr" in blocked.inpi_search_url

        expired_ok = checker.check_domain("ancien-habitat.fr")
        assert expired_ok.is_blocked is False
        assert expired_ok.api_checked is True

        clean = checker.check_domain("isolation-gironde.fr")
        assert clean.is_blocked is False
        assert clean.inpi_search_url == build_inpi_search_url("isolation-gironde")

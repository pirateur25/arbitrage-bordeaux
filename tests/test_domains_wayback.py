"""Tests unitaires de l'audit Wayback Machine CDX (`wayback_checker.py`)."""

from __future__ import annotations

import httpx

from src.domains_fr.wayback_checker import WaybackChecker, analyze_cdx_rows


def test_wayback_clean_historical_domain() -> None:
    rows = [
        ["timestamp", "original", "statuscode", "mimetype"],
        ["20160410100000", "http://renovation-gironde.fr/", "200", "text/html"],
        ["20180512100000", "https://renovation-gironde.fr/isolation-bordeaux", "200", "text/html"],
        ["20200615100000", "https://renovation-gironde.fr/devis-travaux", "200", "text/html"],
        ["20220920100000", "https://renovation-gironde.fr/contact", "200", "text/html"],
        ["20241102100000", "https://renovation-gironde.fr/", "200", "text/html"],
    ]
    res = analyze_cdx_rows("renovation-gironde.fr", rows)
    assert res.has_history is True
    assert res.is_spam is False
    assert res.spam_flags == []
    assert res.first_capture_year == 2016
    assert res.last_capture_year == 2024
    assert res.total_captures == 5
    assert res.active_years_count == 5
    assert res.redirect_ratio == 0.0
    assert "web.archive.org/web/*/renovation-gironde.fr" in res.wayback_url


def test_wayback_detects_casino_cjk_and_massive_301_spam() -> None:
    rows = [
        ["timestamp", "original", "statuscode", "mimetype"],
        ["20190101100000", "http://spam-test.fr/", "200", "text/html"],
        ["20240201100000", "https://spam-test.fr/casino-bonus-sans-depot", "301", "text/html"],
        ["20240301100000", "https://spam-test.fr/acheter-viagra-ligne", "301", "text/html"],
        ["20240401100000", "https://spam-test.fr/%E4%B8%AD%E6%96%87-poker", "302", "text/html"],
        ["20240501100000", "https://spam-test.fr/escort-paris", "301", "text/html"],
        ["20240601100000", "https://spam-test.fr/", "301", "text/html"],
    ]
    res = analyze_cdx_rows("spam-test.fr", rows)
    assert res.is_spam is True
    joined = " | ".join(res.spam_flags).lower()
    assert "casino" in joined
    assert "pharma" in joined
    assert "adulte" in joined
    assert "cjk" in joined
    assert "redirections 301/302 massives" in joined


def test_wayback_checker_http_mock_and_graceful_error() -> None:
    cdx_json = [
        ["timestamp", "original", "statuscode", "mimetype"],
        ["20180115100000", "https://propre.fr/", "200", "text/html"],
        ["20240115100000", "https://propre.fr/services", "200", "text/html"],
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if "timeout-err.fr" in str(request.url):
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(200, json=cdx_json)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        checker = WaybackChecker(min_delay_seconds=0.0, http_client=client)
        ok_res = checker.check_domain("propre.fr")
        assert ok_res.has_history is True
        assert ok_res.is_spam is False
        assert ok_res.first_capture_year == 2018

        err_res = checker.check_domain("timeout-err.fr")
        assert err_res.has_history is False
        assert err_res.api_error is not None

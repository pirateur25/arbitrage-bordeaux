"""Tests smoke des CLI (`pc-partout watch --dry-run`, `test-telegram` et `pc-listing --offline`)."""

from __future__ import annotations

from src.common.config import load_settings
from src.pc_partout.listing_helper import main as listing_main
from src.pc_partout.runner import main as runner_main


def test_cli_dry_run_exits_zero(capsys) -> None:
    rc = runner_main(["watch", "--dry-run"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "DRY-RUN SIMULÉ COMPLET" in out
    assert "EXEMPLE D'ALERTE TELEGRAM" in out
    assert "GPU-Z" in out
    assert "FILTRÉE (Zéro spam)" in out


def test_cli_listing_helper_offline_exits_zero(capsys) -> None:
    rc = listing_main(
        [
            "--component",
            "Kit RAM DDR5 Corsair Vengeance",
            "--specs",
            "32 Go 6000 MHz CL30",
            "--price",
            "310",
            "--offline",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "EBAY PRO (#175673)" in out
    assert "LEBONCOIN MAIN PROPRE" in out


def test_load_settings_handles_empty_github_actions_env_vars(monkeypatch, tmp_path) -> None:
    """Vérifie que des variables d'environnement vides (ex. GitHub Actions non définies) ne plantent pas."""
    for key in (
        "IMAP_PORT",
        "URSSAF_RATE",
        "MIN_NET_PROFIT_EUR",
        "MIN_CONFIDENCE",
        "PAPER_TRADING",
        "GEMINI_MODEL",
    ):
        monkeypatch.setenv(key, "")

    cfg = load_settings(env_file=tmp_path / "nonexistent.env")
    assert cfg.imap_port == 993
    assert cfg.urssaf_rate == 0.09415
    assert cfg.min_net_profit_eur == 180.0
    assert cfg.min_confidence == 7
    assert cfg.paper_trading is True
    assert cfg.gemini_model == "gemini-3.5-flash-lite"


def test_cli_test_telegram_fails_cleanly_without_credentials(monkeypatch, capsys) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "")
    rc = runner_main(["test-telegram"])
    assert rc == 1
    assert "manquant" in capsys.readouterr().out.lower()


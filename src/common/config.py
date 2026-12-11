"""Chargement centralisé de la configuration (.env + config/prices_ref.json)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from pydantic import BaseModel, Field


def _detect_project_root() -> Path:
    """Détecte la racine du projet (compatible install éditable `pip install -e .` et wheel `pip install .`)."""
    pkg_parent = Path(__file__).resolve().parents[2]
    if (pkg_parent / "config" / "prices_ref.json").is_file():
        return pkg_parent
    cwd = Path.cwd()
    if (cwd / "config" / "prices_ref.json").is_file():
        return cwd
    return cwd


PROJECT_ROOT = _detect_project_root()


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "oui"}


def _env_str(env: Any, key: str, default: str) -> str:
    raw = env.get(key)
    return raw.strip() if raw is not None and raw.strip() else default


def _env_int(env: Any, key: str, default: int) -> int:
    raw = env.get(key)
    return int(raw.strip()) if raw is not None and raw.strip() else default


def _env_float(env: Any, key: str, default: float) -> float:
    raw = env.get(key)
    return float(raw.strip()) if raw is not None and raw.strip() else default


def _parse_csv_list(value: str | None, default: list[str]) -> list[str]:
    if not value or not value.strip():
        return list(default)
    return [item.strip() for item in value.split(",") if item.strip()]


class Settings(BaseModel):
    """Configuration globale du socle commun et du Module A."""

    # Runtime
    paper_trading: bool = True
    paper_trading_send_telegram: bool = True
    poll_interval_seconds: int = Field(default=60, ge=10)
    log_level: str = "INFO"

    # Paths
    sqlite_db_path: Path = PROJECT_ROOT / "data" / "arbitrage_bordeaux.db"
    prices_ref_path: Path = PROJECT_ROOT / "config" / "prices_ref.json"

    # IMAP (alertes natives Leboncoin)
    imap_host: str = "imap.gmail.com"
    imap_port: int = 993
    imap_username: str = ""
    imap_password: str = ""
    imap_folder: str = "INBOX"
    imap_sender_filter: str = "leboncoin"
    imap_mark_as_read: bool = True
    imap_max_emails_per_poll: int = Field(default=30, ge=1)

    # Dealabs RSS public officiel
    dealabs_rss_enabled: bool = True
    dealabs_rss_urls: list[str] = Field(
        default_factory=lambda: [
            "https://www.dealabs.com/rss/groupe/ordinateurs-de-bureau",
            "https://www.dealabs.com/rss/groupe/informatique",
            "https://www.dealabs.com/rss/groupe/cartes-graphiques",
        ]
    )

    # Google Gemini API (google-genai)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"

    # Telegram Bot
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Fiscalité France Décembre 2026 & seuils
    urssaf_rate: float = Field(default=0.09415, ge=0.0, le=0.5)
    versement_liberatoire: bool = False
    ebay_fee_ht_rate: float = 0.0785
    ebay_vat_multiplier: float = 1.20
    ebay_fixed_fee_ttc_eur: float = 0.42
    ebay_charge_shipping_to_buyer: bool = False
    pa_max_multiplier: float = Field(default=0.63, gt=0.0, lt=1.0)
    min_net_profit_eur: float = Field(default=180.0, ge=0.0)
    min_confidence: int = Field(default=7, ge=0, le=10)

    # eBay Browse API officielle (optionnel)
    ebay_api_enabled: bool = False
    ebay_client_id: str = ""
    ebay_client_secret: str = ""
    ebay_marketplace_id: str = "EBAY_FR"
    ebay_daily_call_limit: int = Field(default=5000, ge=1)

    # Module B — Domaines expirés SEO .fr
    domains_vat_rate: float = Field(default=0.20, ge=0.0, le=0.5)
    domains_resale_fee_rate: float = Field(default=0.0, ge=0.0, le=0.5)
    domains_min_net_profit_eur: float = Field(default=75.0, ge=0.0)
    domains_min_score: int = Field(default=7, ge=0, le=10)
    domains_imap_sender_filters: list[str] = Field(
        default_factory=lambda: ["kifdom", "webexpire", "milodomain"]
    )
    domains_wayback_delay_seconds: float = Field(default=1.2, ge=0.0)
    domains_inpi_api_enabled: bool = True
    domains_inpi_api_url: str = "https://data.inpi.fr/search"

    @property
    def effective_urssaf_rate(self) -> float:
        """Taux URSSAF effectif (inclut +1% si versement libératoire activé)."""
        return round(self.urssaf_rate + (0.01 if self.versement_liberatoire else 0.0), 6)

    @property
    def ebay_fee_ttc_rate(self) -> float:
        """Taux commission eBay Pro TTC (7,85% HT × 1,20 autoliquidation TVA = 9,42%)."""
        return round(self.ebay_fee_ht_rate * self.ebay_vat_multiplier, 6)

    @property
    def imap_configured(self) -> bool:
        return bool(self.imap_host and self.imap_username and self.imap_password)

    @property
    def telegram_configured(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)


def _resolve_path(raw: str | None, default_path: Path) -> Path:
    if not raw or not raw.strip():
        return default_path
    p = Path(raw.strip()).expanduser()
    if not p.is_absolute():
        return _detect_project_root() / p
    return p


def load_settings(env_file: Path | str | None = None) -> Settings:
    """Charge les paramètres depuis `.env` et les variables d'environnement."""
    root = _detect_project_root()
    dotenv_path = Path(env_file) if env_file else root / ".env"
    if dotenv_path.exists():
        load_dotenv(dotenv_path=dotenv_path, override=False)

    env = os.environ
    default_db = root / "data" / "arbitrage_bordeaux.db"
    default_prices = root / "config" / "prices_ref.json"

    return Settings(
        paper_trading=_parse_bool(env.get("PAPER_TRADING"), True),
        paper_trading_send_telegram=_parse_bool(env.get("PAPER_TRADING_SEND_TELEGRAM"), True),
        poll_interval_seconds=_env_int(env, "POLL_INTERVAL_SECONDS", 60),
        log_level=_env_str(env, "LOG_LEVEL", "INFO").upper(),
        sqlite_db_path=_resolve_path(env.get("SQLITE_DB_PATH"), default_db),
        prices_ref_path=_resolve_path(env.get("PRICES_REF_PATH"), default_prices),
        imap_host=_env_str(env, "IMAP_HOST", "imap.gmail.com"),
        imap_port=_env_int(env, "IMAP_PORT", 993),
        imap_username=_env_str(env, "IMAP_USERNAME", ""),
        imap_password=_env_str(env, "IMAP_PASSWORD", ""),
        imap_folder=_env_str(env, "IMAP_FOLDER", "INBOX"),
        imap_sender_filter=_env_str(env, "IMAP_SENDER_FILTER", "leboncoin"),
        imap_mark_as_read=_parse_bool(env.get("IMAP_MARK_AS_READ"), True),
        imap_max_emails_per_poll=_env_int(env, "IMAP_MAX_EMAILS_PER_POLL", 30),
        dealabs_rss_enabled=_parse_bool(env.get("DEALABS_RSS_ENABLED"), True),
        dealabs_rss_urls=_parse_csv_list(
            env.get("DEALABS_RSS_URLS"),
            [
                "https://www.dealabs.com/rss/groupe/ordinateurs-de-bureau",
                "https://www.dealabs.com/rss/groupe/informatique",
                "https://www.dealabs.com/rss/groupe/cartes-graphiques",
            ],
        ),
        gemini_api_key=_env_str(env, "GEMINI_API_KEY", ""),
        gemini_model=_env_str(env, "GEMINI_MODEL", "gemini-3.5-flash-lite"),
        telegram_bot_token=_env_str(env, "TELEGRAM_BOT_TOKEN", ""),
        telegram_chat_id=_env_str(env, "TELEGRAM_CHAT_ID", ""),
        urssaf_rate=_env_float(env, "URSSAF_RATE", 0.09415),
        versement_liberatoire=_parse_bool(env.get("VERSEMENT_LIBERATOIRE"), False),
        ebay_charge_shipping_to_buyer=_parse_bool(
            env.get("EBAY_CHARGE_SHIPPING_TO_BUYER"), False
        ),
        pa_max_multiplier=_env_float(env, "PA_MAX_MULTIPLIER", 0.63),
        min_net_profit_eur=_env_float(env, "MIN_NET_PROFIT_EUR", 180.0),
        min_confidence=_env_int(env, "MIN_CONFIDENCE", 7),
        ebay_api_enabled=_parse_bool(env.get("EBAY_API_ENABLED"), False),
        ebay_client_id=_env_str(env, "EBAY_CLIENT_ID", ""),
        ebay_client_secret=_env_str(env, "EBAY_CLIENT_SECRET", ""),
        ebay_marketplace_id=_env_str(env, "EBAY_MARKETPLACE_ID", "EBAY_FR"),
        ebay_daily_call_limit=_env_int(env, "EBAY_DAILY_CALL_LIMIT", 5000),
        domains_vat_rate=_env_float(env, "DOMAINS_VAT_RATE", 0.20),
        domains_resale_fee_rate=_env_float(env, "DOMAINS_RESALE_FEE_RATE", 0.0),
        domains_min_net_profit_eur=_env_float(env, "DOMAINS_MIN_NET_PROFIT_EUR", 75.0),
        domains_min_score=_env_int(env, "DOMAINS_MIN_SCORE", 7),
        domains_imap_sender_filters=_parse_csv_list(
            env.get("DOMAINS_IMAP_SENDER_FILTERS"),
            ["kifdom", "webexpire", "milodomain"],
        ),
        domains_wayback_delay_seconds=_env_float(env, "DOMAINS_WAYBACK_DELAY_SECONDS", 1.2),
        domains_inpi_api_enabled=_parse_bool(env.get("DOMAINS_INPI_API_ENABLED"), True),
        domains_inpi_api_url=_env_str(env, "DOMAINS_INPI_API_URL", "https://data.inpi.fr/search"),
    )


def load_prices_ref(path: Path | str | None = None) -> dict[str, Any]:
    """Charge le référentiel conservateur des prix occasion (config/prices_ref.json)."""
    ref_path = Path(path) if path else _detect_project_root() / "config" / "prices_ref.json"
    with ref_path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


"""Client Telegram Bot API commun (sendMessage) + formatage générique Stop-Loss.

Partagé entre le Module A (pc_partout) et le futur Module B (seo_domains).
"""

from __future__ import annotations

import html
import logging
from typing import Iterable

import httpx

from src.common.db import StopLossAlert


logger = logging.getLogger(__name__)

TELEGRAM_MAX_MESSAGE_LENGTH = 4096


def escape_html(text: str) -> str:
    """Échappe proprement le HTML pour Telegram parse_mode='HTML'."""
    return html.escape(str(text), quote=False)


def chunk_telegram_text(text: str, max_len: int = TELEGRAM_MAX_MESSAGE_LENGTH) -> list[str]:
    """Découpe un message long sur des sauts de ligne sans dépasser 4096 caractères."""
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in text.splitlines(keepends=True):
        if len(line) > max_len:
            if current:
                chunks.append("".join(current).rstrip())
                current = []
                current_len = 0
            for i in range(0, len(line), max_len):
                chunks.append(line[i : i + max_len])
            continue
        if current_len + len(line) > max_len and current:
            chunks.append("".join(current).rstrip())
            current = [line]
            current_len = len(line)
        else:
            current.append(line)
            current_len += len(line)
    if current:
        chunks.append("".join(current).rstrip())
    return chunks


class TelegramNotifier:
    """Envoie des alertes temps réel via l'API officielle Telegram Bot `sendMessage`."""

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        *,
        dry_run: bool = False,
        timeout_seconds: float = 10.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.bot_token = bot_token.strip()
        self.chat_id = str(chat_id).strip()
        self.dry_run = dry_run
        self.timeout_seconds = timeout_seconds
        self._client = http_client

    @property
    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def send_message(
        self,
        text: str,
        *,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True,
    ) -> bool:
        """Envoie un message Telegram (ou journalise uniquement en mode dry_run)."""
        chunks = chunk_telegram_text(text)

        if self.dry_run:
            for chunk in chunks:
                logger.info("[DRY-RUN TELEGRAM]\n%s", chunk)
            return True

        if not self.is_configured:
            logger.warning(
                "Telegram non configuré (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID manquants) — alerte non envoyée."
            )
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        owns_client = self._client is None
        client = self._client or httpx.Client(timeout=self.timeout_seconds)
        try:
            for chunk in chunks:
                payload = {
                    "chat_id": self.chat_id,
                    "text": chunk,
                    "parse_mode": parse_mode,
                    "disable_web_page_preview": disable_web_page_preview,
                }
                response = client.post(url, json=payload)
                response.raise_for_status()
                body = response.json()
                if not body.get("ok", False):
                    logger.error("Erreur API Telegram: %s", body)
                    return False
            return True
        except httpx.HTTPError as exc:
            logger.error("Échec envoi Telegram: %s", exc)
            return False
        finally:
            if owns_client:
                client.close()

    def send_stop_loss_digest(self, alerts: Iterable[StopLossAlert]) -> bool:
        """Envoie un récapitulatif des alertes Stop-Loss Stock (J+10 / J+21 / SSD)."""
        alert_list = list(alerts)
        if not alert_list:
            return False

        lines = [
            "⏱ <b>STOP-LOSS STOCK — ARBITRAGE BORDEAUX</b>",
            "",
        ]
        for al in alert_list:
            icon = (
                "🔴"
                if al.alert_type.endswith("_LIQUIDATION")
                else ("🟠" if al.alert_type.endswith("_PRICE_CUT") else "⚡")
            )
            lines.append(
                f"{icon} <b>{escape_html(al.label)}</b> [{escape_html(al.module)}]\n"
                f"   • {escape_html(al.action_label)}\n"
                f"   • Canal : {escape_html(al.channel)} | PA alloué : {al.allocated_pa_eur:.2f} €"
            )
        return self.send_message("\n".join(lines))


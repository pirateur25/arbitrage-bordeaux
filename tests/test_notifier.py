"""Tests unitaires du notificateur Telegram commun et du formatage PC Part-Out."""

from __future__ import annotations

import json
import httpx

from src.common.db import StopLossAlert
from src.common.notifier import TelegramNotifier, chunk_telegram_text
from src.pc_partout.calculator import evaluate_listing
from src.pc_partout.formatter import format_pc_partout_alert
from src.pc_partout.models import ComponentEstimate, PCPartsEstimate, RawListing


def test_format_pc_partout_alert_contains_all_required_sections() -> None:
    listing = RawListing(
        source="leboncoin_imap",
        title="PC Gamer <RTX 4070 Super> & 32Go DDR5",
        price_eur=800.0,
        location="Talence",
        postal_code="33400",
        description="RTX 4070 Super, 32 Go DDR5 6000 MHz, Ryzen 7 7800X3D, B650, alim 750W Gold, SSD 1 To.",
        url="https://www.leboncoin.fr/ad/ordinateurs/123456",
        seller_type="private",
    )
    est = PCPartsEstimate(
        gpu="RTX 4070 Super",
        ram="32 Go DDR5 6000 MHz",
        ram_type="DDR5",
        cpu="Ryzen 7 7800X3D",
        motherboard="B650",
        ssd_storage="SSD 1 To",
        components=[
            ComponentEstimate(category="gpu", model_name="RTX 4070 Super", conservative_price_eur=490.0, high_price_eur=530.0),
            ComponentEstimate(category="ram_ddr5", model_name="DDR5 32 Go 6000 MHz", conservative_price_eur=290.0, high_price_eur=330.0),
            ComponentEstimate(category="cpu_mb_bundle", model_name="Ryzen 7 7800X3D + B650", conservative_price_eur=370.0, high_price_eur=410.0),
            ComponentEstimate(category="residual_block", model_name="Boîtier + Alim 750W + SSD 1 To", conservative_price_eur=140.0, high_price_eur=170.0),
        ],
        confidence_0_to_10=9,
    )
    ev = evaluate_listing(listing=listing, estimate=est)
    html_msg = format_pc_partout_alert(ev, paper_mode=True)

    assert "[PAPER TRADING]" in html_msg
    assert "&lt;RTX 4070 Super&gt; &amp; 32Go DDR5" in html_msg
    assert "800 €" in html_msg
    assert "PA_max (63 %) : 813 €" in html_msg
    assert "+295.40 €" in html_msg
    assert "LBC main propre" in html_msg
    assert "eBay Pro #175673" in html_msg
    assert "GPU-Z" in html_msg
    assert "CPU-Z" in html_msg
    assert "CrystalDiskInfo" in html_msg
    assert "OCCT 3 min" in html_msg
    assert "Attestation de vente" in html_msg
    assert "https://www.leboncoin.fr/ad/ordinateurs/123456" in html_msg


def test_telegram_notifier_sends_http_payload_and_stop_loss_digest() -> None:
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/sendMessage")
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        notifier = TelegramNotifier("123:ABC", "99999", http_client=client)
        assert notifier.send_message("<b>Test Alerte</b>") is True

        alerts = [
            StopLossAlert(
                item_id=1,
                lot_id=1,
                module="pc_partout",
                label="RTX 4070 Super",
                category="gpu",
                channel="lbc_hand",
                age_days=10,
                alert_type="J+10_PRICE_CUT",
                current_listed_price_eur=500.0,
                recommended_price_eur=460.0,
                allocated_pa_eur=350.0,
                action_label="J+10 : Appliquer -8 % (500.00 € -> 460.00 €)",
            )
        ]
        assert notifier.send_stop_loss_digest(alerts) is True

    assert len(captured) == 2
    assert captured[0]["chat_id"] == "99999"
    assert captured[0]["parse_mode"] == "HTML"
    assert "STOP-LOSS STOCK" in captured[1]["text"]


def test_chunk_telegram_text_splits_long_messages() -> None:
    long_text = "\n".join(f"Ligne {i} : contenu de test" for i in range(400))
    chunks = chunk_telegram_text(long_text, max_len=1000)
    assert len(chunks) > 1
    assert all(len(c) <= 1000 for c in chunks)


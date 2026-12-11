"""Tests unitaires de l'analyseur Gemini (mocké) et du pipeline Part-Out."""

from __future__ import annotations

from types import SimpleNamespace

from src.common.config import Settings
from src.common.db import ArbitrageDB
from src.common.notifier import TelegramNotifier
from src.pc_partout.analyzer import PCListingAnalyzer
from src.pc_partout.models import ComponentEstimate, PCPartsEstimate, RawListing
from src.pc_partout.runner import PartOutPipeline


def _build_mock_estimate() -> PCPartsEstimate:
    return PCPartsEstimate(
        gpu="RTX 5070 12 Go",
        ram="32 Go DDR5 6000 MHz",
        ram_type="DDR5",
        cpu="Ryzen 7 7700X",
        motherboard="MSI B650",
        psu="750W Gold",
        case_model="Boîtier ATX",
        ssd_storage="SSD 1 To",
        components=[
            ComponentEstimate(category="gpu", model_name="RTX 5070 12 Go", conservative_price_eur=680.0, high_price_eur=750.0),
            ComponentEstimate(category="ram_ddr5", model_name="DDR5 32 Go 6000 MHz", conservative_price_eur=290.0, high_price_eur=330.0),
            ComponentEstimate(category="cpu_mb_bundle", model_name="Ryzen 7 7700X + B650", conservative_price_eur=280.0, high_price_eur=320.0),
            ComponentEstimate(category="residual_block", model_name="Boîtier + Alim 750W Gold + SSD 1 To", conservative_price_eur=140.0, high_price_eur=170.0),
        ],
        confidence_0_to_10=9,
        red_flags=[],
    )


def test_analyzer_uses_gemini_parsed_output_and_deterministic_calculator() -> None:
    mock_est = _build_mock_estimate()

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            assert model == "gemini-3.5-flash-lite"
            assert config.response_schema is PCPartsEstimate
            return SimpleNamespace(parsed=mock_est, text=mock_est.model_dump_json())

    fake_client = SimpleNamespace(models=FakeModels())
    settings = Settings(gemini_model="gemini-3.5-flash-lite")
    analyzer = PCListingAnalyzer(settings=settings, genai_client=fake_client)

    listing = RawListing(
        source="leboncoin_imap",
        title="PC Gamer RTX 5070 / 32 Go DDR5 / Ryzen 7700X",
        price_eur=900.0,
        location="Bordeaux",
        postal_code="33000",
        description="RTX 5070 12 Go, 32 Go DDR5 6000, Ryzen 7 7700X, B650, alim 750W Gold, SSD 1 To.",
        url="https://www.leboncoin.fr/ad/ordinateurs/99887766",
        seller_type="private",
    )

    ev = analyzer.analyze(listing)
    # Somme conservatrice = 680 + 290 + 280 + 140 = 1390.00 €
    # PA_max = 0.63 * 1390 = 875.70 €
    # eBay : (290*0.0942+0.42=27.74) + (280*0.0942+0.42=26.80) = 54.54 €
    # Ports : 4.15 + 5.99 = 10.14 €
    # URSSAF : 1390 * 0.09415 = 130.87 €
    # Net = 1390 - 900 - 54.54 - 10.14 - 130.87 = 294.45 €
    assert ev.financials.sum_conservative_eur == 1390.00
    assert ev.financials.pa_max_eur == 875.70
    assert ev.financials.net_profit_eur == 294.45
    assert ev.should_alert is True


def test_analyzer_falls_back_to_json_text_parsing() -> None:
    mock_est = _build_mock_estimate()

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            return SimpleNamespace(parsed=None, text=mock_est.model_dump_json())

    analyzer = PCListingAnalyzer(settings=Settings(), genai_client=SimpleNamespace(models=FakeModels()))
    listing = RawListing(
        source="leboncoin_imap",
        title="PC RTX 5070",
        price_eur=850.0,
        description="Configuration complète RTX 5070 + DDR5 32 Go + Ryzen 7700X + B650 + 750W Gold.",
    )
    ev = analyzer.analyze(listing)
    assert ev.estimate.gpu == "RTX 5070 12 Go"
    assert ev.should_alert is True


def test_pipeline_deduplicates_and_logs_paper_trade() -> None:
    sent_messages: list[str] = []

    class CaptureNotifier(TelegramNotifier):
        def send_message(self, text: str, **kwargs) -> bool:
            sent_messages.append(text)
            return True

    listing = RawListing(
        source="leboncoin_imap",
        title="PC Gamer RTX 5070 Talence",
        price_eur=900.0,
        location="Talence",
        postal_code="33400",
        description="RTX 5070, 32 Go DDR5, Ryzen 7700X, B650, alim 750W Gold, SSD 1 To.",
        url="https://www.leboncoin.fr/ad/ordinateurs/77777777",
        seller_type="private",
    )

    settings = Settings(paper_trading=True, paper_trading_send_telegram=True)
    with ArbitrageDB(":memory:") as db:
        analyzer = PCListingAnalyzer(settings=settings, extractor_fn=lambda _: _build_mock_estimate())
        pipeline = PartOutPipeline(
            settings=settings,
            db=db,
            analyzer=analyzer,
            notifier=CaptureNotifier("tok", "chat"),
            paper_mode=True,
        )
        ev1 = pipeline.process_listing(listing)
        ev2 = pipeline.process_listing(listing)  # Doublon -> ignoré

        assert ev1 is not None and ev1.should_alert is True
        assert ev2 is None
        assert len(sent_messages) == 1
        assert "[PAPER TRADING]" in sent_messages[0]
        assert len(db.get_paper_trades(module="pc_partout", hours=24)) == 1


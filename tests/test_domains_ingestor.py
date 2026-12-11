"""Tests unitaires de l'ingestion des domaines `.fr` (CSV/TXT et alertes IMAP mockées)."""

from __future__ import annotations

from email.message import EmailMessage
from pathlib import Path

from src.common.config import Settings
from src.domains_fr.ingestor import (
    DomainImapIngestor,
    load_domains_from_file,
    normalize_fr_domain,
    parse_domain_alert_email,
)


def test_normalize_fr_domain_filters_and_cleans() -> None:
    assert normalize_fr_domain("https://www.Renovation-Gironde.fr/page") == "renovation-gironde.fr"
    assert normalize_fr_domain("  ISOLATION-AQUITAINE.FR. ") == "isolation-aquitaine.fr"
    assert normalize_fr_domain("example.com") is None
    assert normalize_fr_domain("sub.example.fr") is None
    assert normalize_fr_domain("") is None


def test_load_domains_from_csv_file(tmp_path: Path) -> None:
    csv_file = tmp_path / "kifdom_daily.csv"
    csv_file.write_text(
        "domaine;plateforme;prix_ht;tf;rd\n"
        "https://www.renovation-gironde.fr;WebExpire;45;24;64\n"
        "isolation-aquitaine.fr;KifDom;30;19;41\n"
        "not-french.com;KifDom;30;20;50\n"
        "renovation-gironde.fr;KifDom;60;24;64\n",  # doublon ignoré
        encoding="utf-8-sig",
    )

    cands = load_domains_from_file(csv_file)
    assert len(cands) == 2
    assert cands[0].domain == "renovation-gironde.fr"
    assert cands[0].platform == "webexpire"
    assert cands[0].price_eur == 45.0
    assert cands[0].price_is_ht is True
    assert cands[0].metrics == {"tf": "24", "rd": "64"}

    assert cands[1].domain == "isolation-aquitaine.fr"
    assert cands[1].platform == "kifdom"
    assert cands[1].price_eur == 30.0


def test_load_domains_from_txt_file(tmp_path: Path) -> None:
    txt_file = tmp_path / "drops.txt"
    txt_file.write_text(
        "# Liste du jour\n"
        "courtier-bordeaux.fr;42 € TTC;milodomain\n"
        "artisan-toiture.fr\n",
        encoding="utf-8",
    )
    cands = load_domains_from_file(txt_file, default_platform="kifdom", default_price_ht=30.0)
    assert len(cands) == 2
    assert cands[0].domain == "courtier-bordeaux.fr"
    assert cands[0].price_eur == 42.0
    assert cands[0].price_is_ht is False
    assert cands[0].platform == "milodomain"

    assert cands[1].domain == "artisan-toiture.fr"
    assert cands[1].price_eur == 30.0
    assert cands[1].price_is_ht is True


def test_parse_domain_alert_email_and_mock_imap() -> None:
    msg = EmailMessage()
    msg["From"] = "KifDom <alerte@kifdom.fr>"
    msg["To"] = "user@gmail.com"
    msg["Subject"] = "Sélection quotidienne .fr expirants — KifDom"
    msg.set_content(
        "Bonjour,\n"
        "Voici les domaines .fr du jour (contact@kifdom.fr) :\n"
        "- renovation-gironde.fr : enchère actuelle 45 € HT\n"
        "- energie-bordeaux.fr : 60 € TTC\n"
        "Rendez-vous sur kifdom.fr\n"
    )
    raw = msg.as_bytes()

    parsed = parse_domain_alert_email(raw)
    assert [c.domain for c in parsed] == ["renovation-gironde.fr", "energie-bordeaux.fr"]
    assert parsed[0].platform == "kifdom"
    assert parsed[0].price_eur == 45.0 and parsed[0].price_is_ht is True
    assert parsed[1].price_eur == 60.0 and parsed[1].price_is_ht is False

    class FakeIMAP:
        def login(self, u, p):
            return "OK", [b""]

        def select(self, f):
            return "OK", [b"1"]

        def search(self, charset, *criteria):
            if '"kifdom"' in criteria:
                return "OK", [b"7"]
            return "OK", [b""]

        def fetch(self, mid, spec):
            assert spec == "(BODY.PEEK[])"
            return "OK", [(b"7 (BODY[] {99})", raw)]

        def store(self, mid, op, fl):
            return "OK", [b""]

        def logout(self):
            return "BYE", [b""]

    settings = Settings(imap_username="u@gmail.com", imap_password="pwd")
    ingestor = DomainImapIngestor(settings, imap_factory=lambda h, p: FakeIMAP())
    res = ingestor.poll_once()
    assert len(res) == 2
    assert res[0].source == "imap_alert"

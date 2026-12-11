"""Tests unitaires du parseur d'emails d'alertes natives Leboncoin (`imap_watcher.py`)."""

from __future__ import annotations

from email.message import EmailMessage

from src.common.config import Settings
from src.pc_partout.imap_watcher import ImapWatcher, parse_leboncoin_email


def _make_single_lbc_email() -> bytes:
    msg = EmailMessage()
    msg["From"] = "leboncoin <no-reply@alerte.leboncoin.fr>"
    msg["To"] = "alertes.bordeaux@gmail.com"
    msg["Subject"] = "Nouvelle annonce : PC Gamer RTX 4070 Super / 32 Go DDR5 — État neuf"
    msg["Date"] = "Thu, 10 Dec 2026 18:10:00 +0100"
    msg.set_content(
        "Bonjour,\n\n"
        "Une nouvelle annonce correspond à votre recherche sauvegardée :\n"
        "PC Gamer RTX 4070 Super / 32 Go DDR5\n"
        "Prix : 1 050 €\n"
        "Localisation : Talence 33400\n"
        "Description : Ryzen 7 7800X3D, MSI B650, 32 Go DDR5 6000 MHz, RTX 4070 Super 12 Go, SSD 1 To.\n"
        "Voir l'annonce : https://www.leboncoin.fr/ad/ordinateurs/2948571234?utm_source=email\n"
    )
    msg.add_alternative(
        """
        <html><body>
          <h2><a href="https://click.leboncoin.fr/track?url=https%3A%2F%2Fwww.leboncoin.fr%2Fad%2Fordinateurs%2F2948571234">
            PC Gamer RTX 4070 Super / 32 Go DDR5
          </a></h2>
          <p><strong>1 050 €</strong> — Talence (33400)</p>
          <p>Ryzen 7 7800X3D, MSI B650, 32 Go DDR5 6000 MHz, RTX 4070 Super 12 Go, SSD 1 To.</p>
          <a href="https://www.leboncoin.fr/compte/mes-recherches">Gérer mes alertes</a>
        </body></html>
        """,
        subtype="html",
    )
    return msg.as_bytes()


def _make_digest_lbc_email() -> bytes:
    msg = EmailMessage()
    msg["From"] = "leboncoin <alerte@leboncoin.fr>"
    msg["To"] = "alertes.bordeaux@gmail.com"
    msg["Subject"] = "2 nouvelles annonces pour votre recherche PC gamer Bordeaux"
    msg.set_content(
        """
        <html><body>
          <div>
            <a href="https://www.leboncoin.fr/ad/ordinateurs/310000001">PC Gamer RTX 5070 DDR5 32Go</a>
            <p>950 € — Bordeaux 33000 — Ryzen 7700X + B650</p>
          </div>
          <div>
            <a href="https://www.leboncoin.fr/ordinateurs/310000002.htm">Tour RTX 4080 64 Go DDR5</a>
            <p>1 450 € — Pessac (33600) — Très bon état</p>
          </div>
        </body></html>
        """,
        subtype="html",
    )
    return msg.as_bytes()


def test_parse_single_leboncoin_alert_email() -> None:
    listings = parse_leboncoin_email(_make_single_lbc_email())
    assert len(listings) == 1
    ad = listings[0]
    assert ad.source == "leboncoin_imap"
    assert "RTX 4070 Super" in ad.title
    assert ad.price_eur == 1050.0
    assert ad.location == "Talence"
    assert ad.postal_code == "33400"
    assert ad.url == "https://www.leboncoin.fr/ad/ordinateurs/2948571234"
    assert ad.seller_type == "private"


def test_parse_multi_ad_digest_leboncoin_email() -> None:
    listings = parse_leboncoin_email(_make_digest_lbc_email())
    assert len(listings) == 2
    assert listings[0].url == "https://www.leboncoin.fr/ad/ordinateurs/310000001"
    assert listings[0].price_eur == 950.0
    assert listings[0].postal_code == "33000"

    assert listings[1].url == "https://www.leboncoin.fr/ordinateurs/310000002.htm"
    assert listings[1].price_eur == 1450.0
    assert listings[1].postal_code == "33600"


def test_imap_watcher_poll_once_with_mock_imap() -> None:
    raw_bytes = _make_single_lbc_email()
    calls: list[tuple] = []

    class FakeIMAP:
        def login(self, user: str, pwd: str):
            calls.append(("login", user))
            return "OK", [b"Logged in"]

        def select(self, folder: str):
            calls.append(("select", folder))
            return "OK", [b"1"]

        def search(self, charset, *criteria):
            calls.append(("search", criteria))
            return "OK", [b"42"]

        def fetch(self, msg_id, spec):
            calls.append(("fetch", msg_id, spec))
            return "OK", [(b"42 (BODY[] {999})", raw_bytes)]

        def store(self, msg_id, op, flags):
            calls.append(("store", msg_id, op, flags))
            return "OK", [b""]

        def logout(self):
            calls.append(("logout",))
            return "BYE", [b""]

    settings = Settings(
        imap_host="imap.gmail.com",
        imap_username="alertes@gmail.com",
        imap_password="app-password",
        imap_mark_as_read=True,
    )
    watcher = ImapWatcher(settings, imap_factory=lambda h, p: FakeIMAP())
    listings = watcher.poll_once()

    assert len(listings) == 1
    assert listings[0].price_eur == 1050.0
    assert ("fetch", b"42", "(BODY.PEEK[])") in calls
    assert ("store", b"42", "+FLAGS", "\\Seen") in calls
    assert ("logout",) in calls


"""Base SQLite commune (déduplication, Paper Trading, inventaire/comptabilité, stop-loss, export CSV).

Conçue comme socle partagé : chaque enregistrement est étiqueté par `module`
(ex. `pc_partout` pour le Bot A, puis `seo_domains` pour le futur Module B).
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse


TRACKING_QUERY_PREFIXES = ("utm_", "at_", "fbclid", "gclid", "mc_", "ref", "xtor")


def _d(value: float | int | str | Decimal) -> Decimal:
    return Decimal(str(value))


def _r2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def canonicalize_url(url: str | None) -> str:
    """Normalise une URL en retirant les paramètres de tracking et ancres."""
    if not url:
        return ""
    raw = url.strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    clean_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith(TRACKING_QUERY_PREFIXES)
    ]
    clean_query.sort()
    path = parsed.path.rstrip("/")
    normalized = urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path,
            "",
            urlencode(clean_query),
            "",
        )
    )
    return normalized


def compute_listing_hash(title: str, price_eur: float | None) -> str:
    """Calcule un hash SHA-256 déterministe sur titre normalisé + prix arrondi."""
    norm = unicodedata.normalize("NFKD", (title or "").lower())
    norm = "".join(ch for ch in norm if not unicodedata.combining(ch))
    norm = re.sub(r"[^a-z0-9]+", " ", norm).strip()
    price_key = f"{float(price_eur):.2f}" if price_eur is not None else "none"
    payload = f"{norm}|{price_key}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _parse_iso_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


@dataclass(frozen=True)
class StopLossAlert:
    """Alerte automatique Stop-Loss Stock (J+10 -8 %, J+21 liquidation point mort, ou SSD < 7j)."""

    item_id: int
    lot_id: int | None
    module: str
    label: str
    category: str
    channel: str
    age_days: int
    alert_type: str  # "J+10_PRICE_CUT" | "J+21_LIQUIDATION" | "SSD_FAST_TURN"
    current_listed_price_eur: float
    recommended_price_eur: float
    allocated_pa_eur: float
    action_label: str


class ArbitrageDB:
    """Gestionnaire SQLite partagé pour tous les modules Arbitrage Bordeaux."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON;")
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> ArbitrageDB:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS seen_listings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                module TEXT NOT NULL,
                source TEXT NOT NULL,
                url_canonical TEXT NOT NULL DEFAULT '',
                content_hash TEXT NOT NULL,
                title TEXT NOT NULL,
                price_eur REAL,
                first_seen_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_seen_module_url
                ON seen_listings(module, url_canonical);
            CREATE INDEX IF NOT EXISTS idx_seen_module_hash
                ON seen_listings(module, content_hash);

            CREATE TABLE IF NOT EXISTS paper_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                module TEXT NOT NULL,
                source TEXT NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL DEFAULT '',
                asking_price_eur REAL,
                pa_max_eur REAL NOT NULL,
                estimated_ca_brut_eur REAL NOT NULL,
                estimated_ebay_fees_ttc_eur REAL NOT NULL,
                estimated_shipping_eur REAL NOT NULL,
                estimated_urssaf_eur REAL NOT NULL,
                estimated_net_profit_eur REAL NOT NULL,
                confidence_score INTEGER NOT NULL,
                red_flags_json TEXT NOT NULL DEFAULT '[]',
                components_json TEXT NOT NULL DEFAULT '[]',
                would_alert INTEGER NOT NULL DEFAULT 0,
                alert_sent INTEGER NOT NULL DEFAULT 0,
                paper_mode INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_paper_module_created
                ON paper_trades(module, created_at);

            CREATE TABLE IF NOT EXISTS inventory_lots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                module TEXT NOT NULL,
                title TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'leboncoin',
                source_url TEXT NOT NULL DEFAULT '',
                purchased_at TEXT NOT NULL,
                purchase_price_eur REAL NOT NULL,
                time_spent_minutes INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'in_stock',
                notes TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS inventory_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                module TEXT NOT NULL,
                lot_id INTEGER REFERENCES inventory_lots(id) ON DELETE SET NULL,
                label TEXT NOT NULL,
                category TEXT NOT NULL,
                channel TEXT NOT NULL,
                acquired_at TEXT NOT NULL,
                allocated_pa_eur REAL NOT NULL DEFAULT 0.0,
                target_price_eur REAL NOT NULL DEFAULT 0.0,
                listed_price_eur REAL NOT NULL DEFAULT 0.0,
                status TEXT NOT NULL DEFAULT 'in_stock',
                sold_at TEXT,
                sale_price_eur REAL,
                shipping_charged_eur REAL NOT NULL DEFAULT 0.0,
                shipping_cost_eur REAL NOT NULL DEFAULT 0.0,
                ebay_fee_ttc_eur REAL NOT NULL DEFAULT 0.0,
                urssaf_eur REAL NOT NULL DEFAULT 0.0,
                net_profit_eur REAL,
                time_spent_minutes INTEGER NOT NULL DEFAULT 0,
                notes TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_items_module_status
                ON inventory_items(module, status);

            CREATE TABLE IF NOT EXISTS api_usage_counters (
                provider TEXT NOT NULL,
                usage_date TEXT NOT NULL,
                call_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (provider, usage_date)
            );
            """
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # 1. Déduplication des annonces
    # ------------------------------------------------------------------

    def is_seen(
        self,
        module: str,
        url: str | None = None,
        title: str = "",
        price_eur: float | None = None,
    ) -> bool:
        """Retourne True si l'annonce a déjà été vue (par URL canonique ou hash titre+prix)."""
        url_canon = canonicalize_url(url)
        content_hash = compute_listing_hash(title, price_eur)

        if url_canon:
            row = self._conn.execute(
                "SELECT 1 FROM seen_listings WHERE module = ? AND url_canonical = ? LIMIT 1",
                (module, url_canon),
            ).fetchone()
            if row:
                return True

        if title:
            row = self._conn.execute(
                "SELECT 1 FROM seen_listings WHERE module = ? AND content_hash = ? LIMIT 1",
                (module, content_hash),
            ).fetchone()
            if row:
                return True

        return False

    def mark_seen(
        self,
        module: str,
        source: str,
        url: str | None,
        title: str,
        price_eur: float | None,
        seen_at: str | None = None,
    ) -> bool:
        """Enregistre une annonce vue. Retourne False si déjà présente (idempotent)."""
        if self.is_seen(module=module, url=url, title=title, price_eur=price_eur):
            return False

        self._conn.execute(
            """
            INSERT INTO seen_listings
                (module, source, url_canonical, content_hash, title, price_eur, first_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                module,
                source,
                canonicalize_url(url),
                compute_listing_hash(title, price_eur),
                title.strip(),
                price_eur,
                seen_at or _utc_now_iso(),
            ),
        )
        self._conn.commit()
        return True

    # ------------------------------------------------------------------
    # 2. Journal de Paper Trading (mesure flux 48-72h)
    # ------------------------------------------------------------------

    def record_paper_trade(
        self,
        *,
        module: str,
        source: str,
        title: str,
        url: str,
        location: str,
        asking_price_eur: float | None,
        pa_max_eur: float,
        estimated_ca_brut_eur: float,
        estimated_ebay_fees_ttc_eur: float,
        estimated_shipping_eur: float,
        estimated_urssaf_eur: float,
        estimated_net_profit_eur: float,
        confidence_score: int,
        red_flags: list[str],
        components: list[dict[str, Any]],
        would_alert: bool,
        alert_sent: bool,
        paper_mode: bool = True,
        created_at: str | None = None,
    ) -> int:
        cur = self._conn.execute(
            """
            INSERT INTO paper_trades (
                module, source, title, url, location, asking_price_eur,
                pa_max_eur, estimated_ca_brut_eur, estimated_ebay_fees_ttc_eur,
                estimated_shipping_eur, estimated_urssaf_eur, estimated_net_profit_eur,
                confidence_score, red_flags_json, components_json,
                would_alert, alert_sent, paper_mode, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                module,
                source,
                title,
                url,
                location,
                asking_price_eur,
                pa_max_eur,
                estimated_ca_brut_eur,
                estimated_ebay_fees_ttc_eur,
                estimated_shipping_eur,
                estimated_urssaf_eur,
                estimated_net_profit_eur,
                confidence_score,
                json.dumps(red_flags, ensure_ascii=False),
                json.dumps(components, ensure_ascii=False),
                int(would_alert),
                int(alert_sent),
                int(paper_mode),
                created_at or _utc_now_iso(),
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def get_paper_trades(
        self,
        module: str = "pc_partout",
        hours: int | None = 72,
        only_qualifying: bool = False,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM paper_trades WHERE module = ?"
        params: list[Any] = [module]
        if hours is not None:
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).replace(
                microsecond=0
            ).isoformat()
            query += " AND created_at >= ?"
            params.append(cutoff)
        if only_qualifying:
            query += " AND would_alert = 1"
        query += " ORDER BY created_at DESC"

        rows = self._conn.execute(query, params).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["red_flags"] = json.loads(item.pop("red_flags_json"))
            item["components"] = json.loads(item.pop("components_json"))
            item["would_alert"] = bool(item["would_alert"])
            item["alert_sent"] = bool(item["alert_sent"])
            item["paper_mode"] = bool(item["paper_mode"])
            results.append(item)
        return results

    def get_paper_trading_summary(
        self, module: str = "pc_partout", hours: int = 72
    ) -> dict[str, Any]:
        trades = self.get_paper_trades(module=module, hours=hours, only_qualifying=False)
        qualifying = [t for t in trades if t["would_alert"]]
        sent = [t for t in trades if t["alert_sent"]]
        avg_net = (
            round(
                sum(t["estimated_net_profit_eur"] for t in qualifying) / len(qualifying),
                2,
            )
            if qualifying
            else 0.0
        )
        max_net = (
            max(t["estimated_net_profit_eur"] for t in qualifying) if qualifying else 0.0
        )
        avg_conf = (
            round(sum(t["confidence_score"] for t in trades) / len(trades), 2)
            if trades
            else 0.0
        )
        deals_per_24h = round(len(qualifying) * (24.0 / max(hours, 1)), 2)
        return {
            "module": module,
            "window_hours": hours,
            "total_analyzed": len(trades),
            "qualifying_deals": len(qualifying),
            "alerts_sent": len(sent),
            "avg_qualifying_net_profit_eur": avg_net,
            "max_qualifying_net_profit_eur": max_net,
            "avg_confidence": avg_conf,
            "qualifying_deals_per_24h": deals_per_24h,
        }

    # ------------------------------------------------------------------
    # 3. Inventaire, Comptabilité (PA, CA brut, eBay TTC, URSSAF, €/h net)
    # ------------------------------------------------------------------

    def create_lot(
        self,
        *,
        module: str,
        title: str,
        purchase_price_eur: float,
        source: str = "leboncoin",
        source_url: str = "",
        purchased_at: str | None = None,
        time_spent_minutes: int = 0,
        notes: str = "",
    ) -> int:
        cur = self._conn.execute(
            """
            INSERT INTO inventory_lots
                (module, title, source, source_url, purchased_at, purchase_price_eur, time_spent_minutes, status, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'in_stock', ?)
            """,
            (
                module,
                title,
                source,
                source_url,
                purchased_at or _utc_now_iso(),
                float(_r2(_d(purchase_price_eur))),
                int(time_spent_minutes),
                notes,
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def add_inventory_item(
        self,
        *,
        module: str,
        label: str,
        category: str,
        channel: str,
        listed_price_eur: float,
        lot_id: int | None = None,
        allocated_pa_eur: float = 0.0,
        target_price_eur: float | None = None,
        acquired_at: str | None = None,
        time_spent_minutes: int = 0,
        status: str = "in_stock",
        notes: str = "",
    ) -> int:
        cur = self._conn.execute(
            """
            INSERT INTO inventory_items (
                module, lot_id, label, category, channel, acquired_at,
                allocated_pa_eur, target_price_eur, listed_price_eur,
                status, time_spent_minutes, notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                module,
                lot_id,
                label,
                category,
                channel,
                acquired_at or _utc_now_iso(),
                float(_r2(_d(allocated_pa_eur))),
                float(_r2(_d(target_price_eur if target_price_eur is not None else listed_price_eur))),
                float(_r2(_d(listed_price_eur))),
                status,
                int(time_spent_minutes),
                notes,
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def record_sale(
        self,
        *,
        item_id: int,
        sale_price_eur: float,
        shipping_charged_eur: float = 0.0,
        shipping_cost_eur: float = 0.0,
        time_spent_minutes: int = 0,
        sold_at: str | None = None,
        urssaf_rate: float = 0.09415,
        ebay_fee_ttc_rate: float = 0.0942,
        ebay_fixed_fee_ttc_eur: float = 0.42,
        custom_commission_rate: float | None = None,
        liquidated: bool = False,
    ) -> dict[str, Any]:
        """Enregistre la vente d'une pièce/domaine avec calcul fiscal & commission exact en Decimal."""
        row = self._conn.execute(
            "SELECT * FROM inventory_items WHERE id = ?", (item_id,)
        ).fetchone()
        if not row:
            raise ValueError(f"Article d'inventaire introuvable : id={item_id}")

        sale_price = _r2(_d(sale_price_eur))
        shipping_charged = _r2(_d(shipping_charged_eur))
        shipping_cost = _r2(_d(shipping_cost_eur))
        allocated_pa = _r2(_d(row["allocated_pa_eur"]))

        ca_brut = _r2(sale_price + shipping_charged)
        if custom_commission_rate is not None:
            ebay_fee_ttc = _r2(ca_brut * _d(custom_commission_rate))
        elif row["channel"] == "ebay_pro":
            ebay_fee_ttc = _r2(ca_brut * _d(ebay_fee_ttc_rate) + _d(ebay_fixed_fee_ttc_eur))
        else:
            ebay_fee_ttc = Decimal("0.00")

        urssaf = _r2(ca_brut * _d(urssaf_rate))
        net_profit = _r2(ca_brut - allocated_pa - ebay_fee_ttc - shipping_cost - urssaf)

        new_time = int(row["time_spent_minutes"]) + int(time_spent_minutes)
        new_status = "liquidated" if liquidated else "sold"
        sold_ts = sold_at or _utc_now_iso()

        self._conn.execute(
            """
            UPDATE inventory_items
            SET status = ?,
                sold_at = ?,
                sale_price_eur = ?,
                shipping_charged_eur = ?,
                shipping_cost_eur = ?,
                ebay_fee_ttc_eur = ?,
                urssaf_eur = ?,
                net_profit_eur = ?,
                time_spent_minutes = ?
            WHERE id = ?
            """,
            (
                new_status,
                sold_ts,
                float(sale_price),
                float(shipping_charged),
                float(shipping_cost),
                float(ebay_fee_ttc),
                float(urssaf),
                float(net_profit),
                new_time,
                item_id,
            ),
        )

        # Mise à jour automatique du statut du lot parent le cas échéant
        if row["lot_id"] is not None:
            remaining = self._conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM inventory_items
                WHERE lot_id = ? AND status NOT IN ('sold', 'liquidated')
                """,
                (row["lot_id"],),
            ).fetchone()["cnt"]
            lot_status = "sold" if remaining == 0 else "partially_sold"
            self._conn.execute(
                "UPDATE inventory_lots SET status = ? WHERE id = ?",
                (lot_status, row["lot_id"]),
            )

        self._conn.commit()
        return {
            "item_id": item_id,
            "channel": row["channel"],
            "ca_brut_eur": float(ca_brut),
            "ebay_fee_ttc_eur": float(ebay_fee_ttc),
            "shipping_cost_eur": float(shipping_cost),
            "urssaf_eur": float(urssaf),
            "allocated_pa_eur": float(allocated_pa),
            "net_profit_eur": float(net_profit),
            "status": new_status,
        }

    def get_lot_accounting(self, lot_id: int) -> dict[str, Any]:
        """Bilan comptable exact d'un lot acheté (PC complet démonté en pièces)."""
        lot = self._conn.execute(
            "SELECT * FROM inventory_lots WHERE id = ?", (lot_id,)
        ).fetchone()
        if not lot:
            raise ValueError(f"Lot introuvable : id={lot_id}")

        items = self._conn.execute(
            "SELECT * FROM inventory_items WHERE lot_id = ?", (lot_id,)
        ).fetchall()

        pa = _r2(_d(lot["purchase_price_eur"]))
        ca_brut = Decimal("0.00")
        ebay_fees = Decimal("0.00")
        ports = Decimal("0.00")
        urssaf = Decimal("0.00")
        total_minutes = int(lot["time_spent_minutes"])
        sold_count = 0
        unsold_count = 0

        for it in items:
            total_minutes += int(it["time_spent_minutes"])
            if it["status"] in ("sold", "liquidated") and it["sale_price_eur"] is not None:
                sold_count += 1
                ca_brut += _d(it["sale_price_eur"]) + _d(it["shipping_charged_eur"])
                ebay_fees += _d(it["ebay_fee_ttc_eur"])
                ports += _d(it["shipping_cost_eur"])
                urssaf += _d(it["urssaf_eur"])
            else:
                unsold_count += 1

        ca_brut = _r2(ca_brut)
        ebay_fees = _r2(ebay_fees)
        ports = _r2(ports)
        urssaf = _r2(urssaf)
        net_profit = _r2(ca_brut - pa - ebay_fees - ports - urssaf)
        eur_per_hour = (
            float(_r2(net_profit / (_d(total_minutes) / Decimal("60"))))
            if total_minutes > 0
            else 0.0
        )
        return {
            "lot_id": lot_id,
            "module": lot["module"],
            "title": lot["title"],
            "status": lot["status"],
            "pa_eur": float(pa),
            "ca_brut_eur": float(ca_brut),
            "frais_ebay_ttc_eur": float(ebay_fees),
            "ports_eur": float(ports),
            "urssaf_eur": float(urssaf),
            "benefice_net_eur": float(net_profit),
            "temps_passe_min": total_minutes,
            "eur_par_heure_net": eur_per_hour,
            "sold_count": sold_count,
            "unsold_count": unsold_count,
        }

    def get_accounting_summary(self, module: str | None = None) -> dict[str, Any]:
        """Agrège la comptabilité globale (lots + articles autonomes sans lot)."""
        lot_query = "SELECT * FROM inventory_lots"
        params: list[Any] = []
        if module:
            lot_query += " WHERE module = ?"
            params.append(module)
        lots = self._conn.execute(lot_query, params).fetchall()

        standalone_query = "SELECT * FROM inventory_items WHERE lot_id IS NULL"
        standalone_params: list[Any] = []
        if module:
            standalone_query += " AND module = ?"
            standalone_params.append(module)
        standalone_items = self._conn.execute(
            standalone_query, standalone_params
        ).fetchall()

        total_pa = Decimal("0.00")
        total_ca = Decimal("0.00")
        total_ebay = Decimal("0.00")
        total_ports = Decimal("0.00")
        total_urssaf = Decimal("0.00")
        total_minutes = 0

        for lot in lots:
            bilan = self.get_lot_accounting(int(lot["id"]))
            total_pa += _d(bilan["pa_eur"])
            total_ca += _d(bilan["ca_brut_eur"])
            total_ebay += _d(bilan["frais_ebay_ttc_eur"])
            total_ports += _d(bilan["ports_eur"])
            total_urssaf += _d(bilan["urssaf_eur"])
            total_minutes += int(bilan["temps_passe_min"])

        for it in standalone_items:
            total_pa += _d(it["allocated_pa_eur"])
            total_minutes += int(it["time_spent_minutes"])
            if it["status"] in ("sold", "liquidated") and it["sale_price_eur"] is not None:
                total_ca += _d(it["sale_price_eur"]) + _d(it["shipping_charged_eur"])
                total_ebay += _d(it["ebay_fee_ttc_eur"])
                total_ports += _d(it["shipping_cost_eur"])
                total_urssaf += _d(it["urssaf_eur"])

        total_net = _r2(total_ca - total_pa - total_ebay - total_ports - total_urssaf)
        eur_per_hour = (
            float(_r2(total_net / (_d(total_minutes) / Decimal("60"))))
            if total_minutes > 0
            else 0.0
        )

        return {
            "module": module or "all",
            "lots_count": len(lots),
            "standalone_items_count": len(standalone_items),
            "total_pa_eur": float(_r2(total_pa)),
            "total_ca_brut_eur": float(_r2(total_ca)),
            "total_frais_ebay_ttc_eur": float(_r2(total_ebay)),
            "total_ports_eur": float(_r2(total_ports)),
            "total_urssaf_eur": float(_r2(total_urssaf)),
            "total_benefice_net_eur": float(total_net),
            "total_temps_passe_min": total_minutes,
            "eur_par_heure_net": eur_per_hour,
        }

    # ------------------------------------------------------------------
    # 4. Alertes Stop-Loss Stock (J+10 -8%, J+21 point mort, SSD < 7j)
    # ------------------------------------------------------------------

    def get_stop_loss_alerts(
        self,
        *,
        module: str | None = None,
        as_of: datetime | None = None,
        j10_days: int = 10,
        j10_discount_pct: float = 0.08,
        j21_days: int = 21,
        ssd_warn_days: int = 5,
        urssaf_rate: float = 0.09415,
        ebay_fee_ttc_rate: float = 0.0942,
        ebay_fixed_fee_ttc_eur: float = 0.42,
        default_ebay_shipping_eur: float = 4.99,
    ) -> list[StopLossAlert]:
        """Détecte les stocks dormants soumis au Stop-Loss J+10 (-8%) et J+21 (point mort)."""
        now = as_of or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        query = "SELECT * FROM inventory_items WHERE status IN ('in_stock', 'listed')"
        params: list[Any] = []
        if module:
            query += " AND module = ?"
            params.append(module)
        rows = self._conn.execute(query, params).fetchall()

        alerts: list[StopLossAlert] = []
        for row in rows:
            acquired = _parse_iso_dt(row["acquired_at"])
            age_days = max(0, (now - acquired).days)
            listed = _r2(_d(row["listed_price_eur"]))
            allocated_pa = _r2(_d(row["allocated_pa_eur"]))

            if age_days >= j21_days:
                # Calcul exact du prix de liquidation au point mort (net_proceeds == allocated_pa)
                if row["channel"] == "ebay_pro":
                    denom = Decimal("1") - _d(ebay_fee_ttc_rate) - _d(urssaf_rate)
                    breakeven = _r2(
                        (allocated_pa + _d(ebay_fixed_fee_ttc_eur) + _d(default_ebay_shipping_eur))
                        / denom
                    )
                else:
                    denom = Decimal("1") - _d(urssaf_rate)
                    breakeven = _r2(allocated_pa / denom)

                alerts.append(
                    StopLossAlert(
                        item_id=int(row["id"]),
                        lot_id=row["lot_id"],
                        module=row["module"],
                        label=row["label"],
                        category=row["category"],
                        channel=row["channel"],
                        age_days=age_days,
                        alert_type=f"J+{j21_days}_LIQUIDATION",
                        current_listed_price_eur=float(listed),
                        recommended_price_eur=float(breakeven),
                        allocated_pa_eur=float(allocated_pa),
                        action_label=(
                            f"J+{age_days} : Liquidation au point mort à {float(breakeven):.2f} €"
                        ),
                    )
                )
            elif age_days >= j10_days:
                discounted = _r2(listed * (Decimal("1") - _d(j10_discount_pct)))
                discount_label = int(round(j10_discount_pct * 100))
                alerts.append(
                    StopLossAlert(
                        item_id=int(row["id"]),
                        lot_id=row["lot_id"],
                        module=row["module"],
                        label=row["label"],
                        category=row["category"],
                        channel=row["channel"],
                        age_days=age_days,
                        alert_type=f"J+{j10_days}_PRICE_CUT",
                        current_listed_price_eur=float(listed),
                        recommended_price_eur=float(discounted),
                        allocated_pa_eur=float(allocated_pa),
                        action_label=(
                            f"J+{age_days} : Appliquer -{discount_label} % ({float(listed):.2f} € -> {float(discounted):.2f} €)"
                        ),
                    )
                )
            elif row["category"] == "ssd_nvme" and age_days >= ssd_warn_days:
                discounted = _r2(listed * Decimal("0.92"))
                alerts.append(
                    StopLossAlert(
                        item_id=int(row["id"]),
                        lot_id=row["lot_id"],
                        module=row["module"],
                        label=row["label"],
                        category=row["category"],
                        channel=row["channel"],
                        age_days=age_days,
                        alert_type="SSD_FAST_TURN",
                        current_listed_price_eur=float(listed),
                        recommended_price_eur=float(discounted),
                        allocated_pa_eur=float(allocated_pa),
                        action_label=(
                            f"J+{age_days} SSD NVMe : Écoulement < 7j (baisse NAND fin 2026) -> {float(discounted):.2f} €"
                        ),
                    )
                )

        alerts.sort(key=lambda a: (-a.age_days, a.item_id))
        return alerts

    # ------------------------------------------------------------------
    # 5. Export CSV comptabilité (UTF-8 BOM compatible Excel FR)
    # ------------------------------------------------------------------

    def export_accounting_csv(
        self, output_path: Path | str, module: str | None = None
    ) -> Path:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        query = """
            SELECT
                i.id AS item_id,
                i.module,
                i.lot_id,
                COALESCE(l.title, '') AS lot_title,
                i.label,
                i.category,
                i.channel,
                i.status,
                i.acquired_at,
                i.sold_at,
                i.allocated_pa_eur,
                i.listed_price_eur,
                i.sale_price_eur,
                i.shipping_charged_eur,
                i.shipping_cost_eur,
                i.ebay_fee_ttc_eur,
                i.urssaf_eur,
                i.net_profit_eur,
                i.time_spent_minutes
            FROM inventory_items i
            LEFT JOIN inventory_lots l ON l.id = i.lot_id
        """
        params: list[Any] = []
        if module:
            query += " WHERE i.module = ?"
            params.append(module)
        query += " ORDER BY i.acquired_at DESC, i.id DESC"

        rows = self._conn.execute(query, params).fetchall()
        headers = [
            "item_id",
            "module",
            "lot_id",
            "lot_title",
            "label",
            "category",
            "channel",
            "status",
            "acquired_at",
            "sold_at",
            "pa_alloue_eur",
            "prix_affiche_eur",
            "ca_brut_eur",
            "frais_ebay_ttc_eur",
            "ports_reels_eur",
            "urssaf_eur",
            "benefice_net_eur",
            "temps_passe_min",
            "eur_par_heure_net",
        ]

        with out.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh, delimiter=";")
            writer.writerow(headers)
            for r in rows:
                ca_brut = (
                    float(_r2(_d(r["sale_price_eur"]) + _d(r["shipping_charged_eur"])))
                    if r["sale_price_eur"] is not None
                    else ""
                )
                net = r["net_profit_eur"]
                mins = int(r["time_spent_minutes"] or 0)
                eur_h = (
                    float(_r2(_d(net) / (_d(mins) / Decimal("60"))))
                    if net is not None and mins > 0
                    else ""
                )
                writer.writerow(
                    [
                        r["item_id"],
                        r["module"],
                        r["lot_id"] or "",
                        r["lot_title"],
                        r["label"],
                        r["category"],
                        r["channel"],
                        r["status"],
                        r["acquired_at"],
                        r["sold_at"] or "",
                        r["allocated_pa_eur"],
                        r["listed_price_eur"],
                        ca_brut,
                        r["ebay_fee_ttc_eur"],
                        r["shipping_cost_eur"],
                        r["urssaf_eur"],
                        net if net is not None else "",
                        mins,
                        eur_h,
                    ]
                )
        return out

    # ------------------------------------------------------------------
    # 6. Compteur quotidien d'appels API externes (ex. eBay 5000/j)
    # ------------------------------------------------------------------

    def get_daily_api_calls(self, provider: str, usage_date: str | None = None) -> int:
        day = usage_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        row = self._conn.execute(
            "SELECT call_count FROM api_usage_counters WHERE provider = ? AND usage_date = ?",
            (provider, day),
        ).fetchone()
        return int(row["call_count"]) if row else 0

    def increment_daily_api_calls(
        self, provider: str, delta: int = 1, usage_date: str | None = None
    ) -> int:
        day = usage_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        self._conn.execute(
            """
            INSERT INTO api_usage_counters (provider, usage_date, call_count)
            VALUES (?, ?, ?)
            ON CONFLICT(provider, usage_date)
            DO UPDATE SET call_count = call_count + excluded.call_count
            """,
            (provider, day, int(delta)),
        )
        self._conn.commit()
        return self.get_daily_api_calls(provider, day)


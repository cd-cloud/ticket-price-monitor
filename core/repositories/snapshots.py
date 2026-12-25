from __future__ import annotations

import csv
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from domain.sanitization import sanitize_payload_urls
from core.analyzer import flat_quote_scope_fields
from core.private_files import ensure_private_directory, make_file_private
from core.repositories.helpers import _safe_export_payload, _sanitize_stored_row


@dataclass(slots=True)
class PriceSnapshot:
    provider: str
    route_key: str
    origin: str
    destination: str
    departure_date: str
    return_date: str | None
    cabin: str
    passengers: int
    currency: str
    price: float
    observed_at: str
    scraped_at: str
    notes: list[str]
    raw_payload: dict[str, Any]
    parser: str | None = None
    parser_confidence: str | None = None
    detail_quality: str | None = None
    detail_source: str | None = None
    browser_backend: str | None = None




class SnapshotRepositoryMixin:
    def insert_snapshot(self, snapshot: PriceSnapshot) -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO price_snapshots (
                    provider, route_key, origin, destination, departure_date, return_date,
                    cabin, passengers, currency, price, observed_at, scraped_at, notes,
                    parser, parser_confidence, detail_quality, detail_source, browser_backend,
                    raw_payload
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot.provider,
                    snapshot.route_key,
                    snapshot.origin,
                    snapshot.destination,
                    snapshot.departure_date,
                    snapshot.return_date,
                    snapshot.cabin,
                    snapshot.passengers,
                    snapshot.currency,
                    snapshot.price,
                    snapshot.observed_at,
                    snapshot.scraped_at,
                    json.dumps(sanitize_payload_urls(snapshot.notes or []), ensure_ascii=False),
                    snapshot.parser or snapshot.raw_payload.get("parser"),
                    snapshot.parser_confidence or snapshot.raw_payload.get("parser_confidence"),
                    snapshot.detail_quality or snapshot.raw_payload.get("detail_quality"),
                    snapshot.detail_source or snapshot.raw_payload.get("detail_source"),
                    snapshot.browser_backend or snapshot.raw_payload.get("browser_backend"),
                    json.dumps(
                        sanitize_payload_urls(snapshot.raw_payload or {}),
                        ensure_ascii=False,
                    ),
                ),
            )
            return int(cursor.lastrowid)

    def fetch_snapshots(
        self,
        provider: str | None = None,
        route_key: str | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        *,
        include_raw_payload: bool = True,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if provider:
            clauses.append("provider = ?")
            params.append(provider)
        if route_key:
            clauses.append("route_key = ?")
            params.append(route_key)
        if start_time:
            clauses.append("observed_at >= ?")
            params.append(start_time)
        if end_time:
            clauses.append("observed_at <= ?")
            params.append(end_time)

        columns = (
            "id, provider, route_key, origin, destination, departure_date, return_date, "
            "cabin, passengers, currency, price, observed_at, scraped_at, notes, "
            "parser, parser_confidence, detail_quality, detail_source, browser_backend"
        )
        if include_raw_payload:
            columns += ", raw_payload"
        sql = f"SELECT {columns} FROM price_snapshots"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY observed_at ASC"

        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        return [_sanitize_stored_row(dict(row)) for row in rows]

    def rebind_route_snapshots(self, previous_keys: list[str | None], new_route_key: str) -> int:
        target = str(new_route_key or "").strip()
        if not target:
            return 0
        keys = list(dict.fromkeys(
            str(key).strip()
            for key in previous_keys
            if key and str(key).strip() and str(key).strip() != target
        ))
        if not keys:
            return 0
        placeholders = ", ".join("?" for _ in keys)
        with self.transaction() as conn:
            cursor = conn.execute(
                f"UPDATE price_snapshots SET route_key = ? WHERE route_key IN ({placeholders})",
                [target, *keys],
            )
            return int(cursor.rowcount or 0)

    def fetch_route_price_history(
        self,
        route_key: str,
        *,
        provider: str | None = None,
        legacy_route_key: str | None = None,
        limit: int = 60,
    ) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 200))
        keys = [route_key]
        if legacy_route_key and legacy_route_key != route_key:
            keys.append(legacy_route_key)
        placeholders = ", ".join("?" for _ in keys)
        clauses = [f"route_key IN ({placeholders})"]
        params: list[Any] = [*keys]
        if provider:
            clauses.append("provider = ?")
            params.append(provider)
        params.append(capped)
        sql = f"""
            SELECT * FROM (
                SELECT id, provider, route_key, origin, destination, departure_date, return_date,
                       cabin, passengers, currency, price, observed_at, scraped_at,
                       parser, parser_confidence, detail_quality, detail_source, browser_backend,
                       raw_payload
                FROM price_snapshots
                WHERE {' AND '.join(clauses)}
                ORDER BY observed_at DESC, id DESC
                LIMIT ?
            )
            ORDER BY observed_at ASC, id ASC
        """
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_sanitize_stored_row(dict(row)) for row in rows]

    def fetch_recent_snapshots_per_route(self, *, per_pair_limit: int = 4) -> list[dict[str, Any]]:
        limit = max(2, min(int(per_pair_limit), 20))
        sql = """
            SELECT id, provider, route_key, origin, destination, departure_date, return_date,
                   cabin, passengers, currency, price, observed_at, scraped_at, notes,
                   parser, parser_confidence, detail_quality, detail_source, browser_backend,
                   raw_payload
            FROM (
                SELECT *,
                       ROW_NUMBER() OVER (
                           PARTITION BY provider, route_key
                           ORDER BY observed_at DESC, id DESC
                       ) AS rn
                FROM price_snapshots
            )
            WHERE rn <= ?
            ORDER BY observed_at ASC, id ASC
        """
        with self.connect() as conn:
            rows = conn.execute(sql, (limit,)).fetchall()
        return [_sanitize_stored_row(dict(row)) for row in rows]

    def export_csv(self, output_path: Path, snapshots: list[dict[str, Any]] | None = None) -> Path:
        rows = snapshots if snapshots is not None else self.fetch_snapshots()
        safe_rows = []
        for row in rows:
            scope_fields = flat_quote_scope_fields(row)
            item = dict(row)
            for field in ("notes", "raw_payload"):
                if field in item and item[field] is not None:
                    item[field] = _safe_export_payload(item[field])
            item.update(scope_fields)
            safe_rows.append(item)
        ensure_private_directory(output_path.parent)
        fieldnames = [
            "id",
            "provider",
            "route_key",
            "origin",
            "destination",
            "departure_date",
            "return_date",
            "cabin",
            "passengers",
            "currency",
            "price",
            "price_kind",
            "tax_included",
            "price_basis",
            "price_scope_label",
            "observed_at",
            "scraped_at",
            "notes",
            "parser",
            "parser_confidence",
            "detail_quality",
            "detail_source",
            "browser_backend",
            "raw_payload",
        ]
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                suffix=".csv",
                prefix=f".{output_path.name}.",
                dir=str(output_path.parent),
                delete=False,
                newline="",
                encoding="utf-8-sig",
            ) as fh:
                tmp_path = Path(fh.name)
                writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(safe_rows)
            make_file_private(tmp_path)
            os.replace(tmp_path, output_path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        return make_file_private(output_path)

    def latest_snapshot(self, provider: str, route_key: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM price_snapshots
                WHERE provider = ? AND route_key = ?
                ORDER BY observed_at DESC
                LIMIT 1
                """,
                (provider, route_key),
            ).fetchone()
        return _sanitize_stored_row(dict(row)) if row else None

    def count_snapshots(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS count FROM price_snapshots").fetchone()
        return int(row["count"]) if row else 0


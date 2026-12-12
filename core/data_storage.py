import csv
import json
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from domain.quotes import itinerary_key
from domain.records import TailDiscoveryAttempt, TailDiscoveryResult, coerce_tail_attempt, coerce_tail_result
from domain.sanitization import sanitize_payload_urls, sanitize_sensitive_text
from core.private_files import ensure_private_directory, make_file_private


SCHEMA = """
CREATE TABLE IF NOT EXISTS tail_route_observations (
    root_job_id TEXT NOT NULL,
    source_candidate TEXT NOT NULL,
    observation_key TEXT NOT NULL,
    provider TEXT NOT NULL,
    origin TEXT NOT NULL,
    transfer TEXT NOT NULL,
    destination TEXT NOT NULL,
    quality TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    context TEXT NOT NULL,
    flight_details TEXT NOT NULL,
    PRIMARY KEY(root_job_id, source_candidate, observation_key)
);
CREATE INDEX IF NOT EXISTS idx_tail_observations_route
ON tail_route_observations(origin, transfer, destination, observed_at);
CREATE TABLE IF NOT EXISTS tail_search_outcomes (
    root_job_id TEXT NOT NULL,
    source_candidate TEXT NOT NULL,
    destination TEXT NOT NULL,
    origin TEXT NOT NULL,
    transfer TEXT NOT NULL,
    query_scope TEXT NOT NULL,
    outcome TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    elapsed_seconds REAL,
    savings_amount REAL,
    currency TEXT,
    context TEXT NOT NULL,
    PRIMARY KEY(root_job_id, source_candidate, destination)
);
CREATE INDEX IF NOT EXISTS idx_tail_outcomes_route
ON tail_search_outcomes(origin, transfer, destination, observed_at);
CREATE TABLE IF NOT EXISTS tail_provider_cooldowns (
    provider TEXT PRIMARY KEY,
    until_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tail_candidate_checkpoints (
    job_id TEXT NOT NULL,
    destination TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt TEXT NOT NULL,
    result_ids TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(job_id, destination)
);
CREATE TABLE IF NOT EXISTS price_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    route_key TEXT NOT NULL,
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    departure_date TEXT NOT NULL,
    return_date TEXT,
    cabin TEXT NOT NULL,
    passengers INTEGER NOT NULL,
    currency TEXT NOT NULL,
    price REAL NOT NULL,
    observed_at TEXT NOT NULL,
    scraped_at TEXT NOT NULL,
    notes TEXT,
    parser TEXT,
    parser_confidence TEXT,
    detail_quality TEXT,
    detail_source TEXT,
    browser_backend TEXT,
    raw_payload TEXT
);

CREATE INDEX IF NOT EXISTS idx_snapshots_provider_route_time
ON price_snapshots(provider, route_key, observed_at);

CREATE TABLE IF NOT EXISTS tail_discovery_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    origin TEXT NOT NULL,
    transfer TEXT NOT NULL,
    destination TEXT NOT NULL,
    departure_date TEXT NOT NULL,
    cabin TEXT NOT NULL,
    passengers INTEGER NOT NULL,
    currency TEXT NOT NULL,
    price REAL NOT NULL,
    observed_at TEXT NOT NULL,
    scraped_at TEXT NOT NULL,
    flight_details TEXT,
    raw_payload TEXT
);

CREATE INDEX IF NOT EXISTS idx_tail_discovery_lookup
ON tail_discovery_results(origin, transfer, departure_date, observed_at);

CREATE TABLE IF NOT EXISTS tail_discovery_jobs (
    job_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    payload TEXT,
    progress TEXT,
    result TEXT,
    error TEXT
);

CREATE INDEX IF NOT EXISTS idx_tail_discovery_jobs_updated
ON tail_discovery_jobs(updated_at);

CREATE TABLE IF NOT EXISTS tail_discovery_schedules (
    schedule_id TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    payload TEXT NOT NULL,
    interval_days INTEGER NOT NULL,
    run_time TEXT NOT NULL,
    next_run_at TEXT NOT NULL,
    last_run_at TEXT,
    last_job_id TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tail_schedules_due
ON tail_discovery_schedules(enabled, next_run_at);

CREATE TABLE IF NOT EXISTS tail_discovery_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT,
    queue_key TEXT NOT NULL,
    provider TEXT NOT NULL,
    origin TEXT NOT NULL,
    transfer TEXT NOT NULL,
    destination TEXT NOT NULL,
    departure_date TEXT NOT NULL,
    cabin TEXT NOT NULL,
    status TEXT NOT NULL,
    phase TEXT,
    method TEXT,
    price REAL,
    detail_source TEXT,
    detail_quality TEXT,
    error TEXT,
    observed_at TEXT NOT NULL,
    raw_payload TEXT
);

CREATE INDEX IF NOT EXISTS idx_tail_attempts_job
ON tail_discovery_attempts(job_id, observed_at);

CREATE INDEX IF NOT EXISTS idx_tail_attempts_route
ON tail_discovery_attempts(origin, transfer, departure_date, destination, observed_at);

CREATE TABLE IF NOT EXISTS tail_route_edges (
    provider TEXT NOT NULL,
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    airline TEXT,
    first_observed_at TEXT NOT NULL,
    last_observed_at TEXT NOT NULL,
    PRIMARY KEY (provider, origin, destination, airline)
);

CREATE INDEX IF NOT EXISTS idx_tail_route_edges_lookup
ON tail_route_edges(provider, origin, destination, last_observed_at);

CREATE TABLE IF NOT EXISTS tail_negative_cache (
    signature TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    origin TEXT NOT NULL,
    transfer TEXT NOT NULL,
    destination TEXT NOT NULL,
    departure_date TEXT NOT NULL,
    cabin TEXT NOT NULL,
    passengers INTEGER NOT NULL,
    preferred_airlines TEXT,
    phase TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tail_negative_cache_expiry
ON tail_negative_cache(expires_at);

CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


from core.repositories.helpers import _safe_export_payload, _safe_text, _sanitize_stored_row
from core.repositories.snapshots import PriceSnapshot, SnapshotRepositoryMixin
from core.repositories.state import StateRepositoryMixin
from core.repositories.tail import TailRepositoryMixin


class PriceRepository(StateRepositoryMixin, SnapshotRepositoryMixin, TailRepositoryMixin):
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
        ensure_private_directory(self.database_path.parent)
        self._transaction = threading.local()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        active = getattr(self._transaction, "connection", None)
        if active is not None:
            yield active
            return
        conn = sqlite3.connect(self.database_path, timeout=30)
        for path in (
            self.database_path,
            Path(str(self.database_path) + "-wal"),
            Path(str(self.database_path) + "-shm"),
        ):
            if path.exists():
                make_file_private(path)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.DatabaseError:
            pass
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Nested repository calls share one transaction, isolated per worker thread."""
        if getattr(self._transaction, "connection", None) is not None:
            raise RuntimeError("Nested write transactions are not supported.")
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._transaction.connection = conn
            try:
                yield conn
            finally:
                self._transaction.connection = None

    def initialize(self) -> None:
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(SCHEMA)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS experimental_query_jobs (
                    job_id TEXT PRIMARY KEY, updated_at TEXT NOT NULL, payload TEXT NOT NULL
                )
            """)
            self._ensure_columns(conn, "tail_discovery_results", {"itinerary_key": "TEXT"})
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tail_itinerary ON tail_discovery_results(itinerary_key, observed_at)"
            )
            self._ensure_columns(
                conn,
                "price_snapshots",
                {
                    "parser": "TEXT",
                    "parser_confidence": "TEXT",
                    "detail_quality": "TEXT",
                    "detail_source": "TEXT",
                    "browser_backend": "TEXT",
                },
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_snapshots_quality
                ON price_snapshots(parser_confidence, detail_quality, detail_source)
                """
            )
            self._migrate_sensitive_data(conn)
        for path in (
            self.database_path,
            Path(str(self.database_path) + "-wal"),
            Path(str(self.database_path) + "-shm"),
        ):
            if path.exists():
                make_file_private(path)

    def _ensure_columns(self, conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, definition in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    def _migrate_sensitive_data(self, conn: sqlite3.Connection) -> None:
        json_columns = {
            "experimental_query_jobs": ("payload",),
            "price_snapshots": ("notes", "raw_payload"),
            "tail_discovery_results": ("flight_details", "raw_payload"),
            "tail_discovery_attempts": ("raw_payload",),
            "tail_candidate_checkpoints": ("attempt",),
            "tail_route_observations": ("context", "flight_details"),
            "tail_search_outcomes": ("context",),
            "tail_discovery_schedules": ("payload",),
            "tail_discovery_jobs": ("payload", "progress", "result"),
        }
        text_columns = {
            "tail_discovery_attempts": ("phase", "method", "detail_source", "detail_quality", "error"),
            "tail_discovery_schedules": ("last_error",),
            "tail_discovery_jobs": ("error",),
        }
        for table in sorted(set(json_columns) | set(text_columns)):
            all_columns = tuple(dict.fromkeys((*json_columns.get(table, ()), *text_columns.get(table, ()))))
            try:
                rows = conn.execute(
                    f"SELECT rowid, {', '.join(all_columns)} FROM {table}"
                ).fetchall()
            except sqlite3.OperationalError:
                continue
            for row in rows:
                updates: dict[str, Any] = {}
                for column in json_columns.get(table, ()):
                    original = row[column]
                    if original is None:
                        continue
                    try:
                        decoded = json.loads(original)
                    except (TypeError, ValueError):
                        sanitized = _safe_text(original)
                    else:
                        sanitized = json.dumps(
                            sanitize_payload_urls(decoded), ensure_ascii=False
                        )
                    if sanitized != original:
                        updates[column] = sanitized
                for column in text_columns.get(table, ()):
                    original = row[column]
                    sanitized = _safe_text(original)
                    if sanitized != original:
                        updates[column] = sanitized
                if updates:
                    assignments = ", ".join(f"{column} = ?" for column in updates)
                    conn.execute(
                        f"UPDATE {table} SET {assignments} WHERE rowid = ?",
                        [*updates.values(), row[0]],
                    )

    @staticmethod
    def _decode_tail_discovery_job(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        for key, default in [("payload", {}), ("progress", {}), ("result", None)]:
            try:
                value = json.loads(item.get(key) or "null")
            except Exception:
                value = default
            item[key] = sanitize_payload_urls(
                default if value is None and default is not None else value
            )
        if item.get("error"):
            item["error"] = sanitize_sensitive_text(item["error"])
        return item

    @staticmethod
    def now_iso() -> str:
        return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

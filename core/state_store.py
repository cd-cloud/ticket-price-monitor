from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from domain.sanitization import sanitize_payload_urls
from core.private_files import ensure_private_directory, make_file_private


class AppStateStore:
    """Lightweight SQLite-backed key-value store for application runtime state."""

    def __init__(self, database_path: Path) -> None:
        self.database_path = Path(database_path)
        self._lock = threading.Lock()
        self._ready = False

    def _ensure_ready(self, conn: sqlite3.Connection) -> None:
        if self._ready:
            return
        ensure_private_directory(self.database_path.parent)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS app_state ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        self._ready = True

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.database_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            self._ensure_ready(conn)
            for suffix in ("", "-wal", "-shm"):
                candidate = Path(str(self.database_path) + suffix)
                if candidate.exists():
                    make_file_private(candidate)
        except BaseException:
            conn.close()
            raise
        return conn

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM app_state WHERE key=?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return sanitize_payload_urls(json.loads(row["value"]))
        except (TypeError, ValueError):
            return default

    def set(self, key: str, value: Any) -> str:
        updated_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        payload = json.dumps(sanitize_payload_urls(value), ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO app_state(key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, payload, updated_at),
            )
        return updated_at

    def updated_at(self, key: str) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT updated_at FROM app_state WHERE key=?", (key,)).fetchone()
        return str(row["updated_at"]) if row else None

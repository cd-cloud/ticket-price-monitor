from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from domain.sanitization import sanitize_payload_urls


class StateRepositoryMixin:
    def get_app_state(self, key: str, default: Any = None) -> Any:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM app_state WHERE key=?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return sanitize_payload_urls(json.loads(row["value"]))
        except (TypeError, ValueError):
            return default

    def app_state_updated_at(self, key: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT updated_at FROM app_state WHERE key=?", (key,)).fetchone()
        return str(row["updated_at"]) if row else None

    def set_app_state(self, key: str, value: Any) -> str:
        updated_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        payload = json.dumps(sanitize_payload_urls(value), ensure_ascii=False)
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO app_state(key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, payload, updated_at),
            )
        return updated_at

    def save_experimental_query(self, job: dict) -> None:
        """Separate namespace: never appears in snapshots, reports or tail learning."""
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO experimental_query_jobs VALUES (?, ?, ?) "
                "ON CONFLICT(job_id) DO UPDATE SET updated_at=excluded.updated_at, payload=excluded.payload",
                (
                    job["job_id"],
                    job["updated_at"],
                    json.dumps(sanitize_payload_urls(job), ensure_ascii=False),
                ),
            )

    def experimental_query(self, job_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT payload FROM experimental_query_jobs WHERE job_id=?", (job_id,)).fetchone()
        return sanitize_payload_urls(json.loads(row["payload"])) if row else None

    def experimental_queries(self, limit: int = 20) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT payload FROM experimental_query_jobs ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
        return [sanitize_payload_urls(json.loads(row["payload"])) for row in rows]

    def interrupt_experimental_queries(self) -> None:
        """Single-process app startup: orphan browser sessions cannot be resumed."""
        with self.connect() as conn:
            rows = conn.execute("SELECT payload FROM experimental_query_jobs").fetchall()
            for row in rows:
                job = json.loads(row["payload"])
                if job["status"] in {"queued", "running", "waiting_user", "cancelling"}:
                    job.update(status="interrupted", stage="interrupted", updated_at=self.now_iso(),
                               finished_at=self.now_iso(), message="应用已重启，原浏览器会话不可恢复；请重新提交。")
                    conn.execute("UPDATE experimental_query_jobs SET updated_at=?, payload=? WHERE job_id=?",
                                 (
                                     job["updated_at"],
                                     json.dumps(sanitize_payload_urls(job), ensure_ascii=False),
                                     job["job_id"],
                                 ))


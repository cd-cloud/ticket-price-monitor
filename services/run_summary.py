from __future__ import annotations

import threading
from typing import Any

from core.state_store import AppStateStore


DEFAULT_RUN_SUMMARY = {
    "running": False,
    "saved": 0,
    "errors": [],
    "completed_targets": 0,
    "total_targets": 0,
    "current_target": None,
    "current_stage": "",
    "route_error_details": {},
    "skipped_count": 0,
    "skipped_summary": "",
    "started_at": None,
    "finished_at": None,
    "saved_pairs": [],
    "recent_successes": [],
    "recent_failures": [],
}


class RunSummaryStore:
    """Thread-safe holder for the dashboard's latest run summary.

    Terminal summaries are persisted in SQLite so the dashboard retains the last
    completed run across restarts; in-flight progress remains in memory only.
    """

    STATE_KEY = "last_run_summary"

    def __init__(
        self,
        initial: dict[str, Any] | None = None,
        *,
        state_store: AppStateStore | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._state_store = state_store
        restored = initial
        if restored is None and state_store is not None:
            persisted = state_store.get(self.STATE_KEY)
            if isinstance(persisted, dict):
                # Historical stats survive restarts, but errors from a previous
                # process must not mark routes failed or hide their latest price.
                restored = {
                    **persisted,
                    "running": False,
                    "current_target": None,
                    "current_stage": "",
                    "route_error_details": {},
                    "skipped_count": 0,
                    "skipped_summary": "",
                    "errors": [],
                    "recent_failures": [],
                }
        self._summary = self._copy_summary(restored or DEFAULT_RUN_SUMMARY)

    def get(self) -> dict[str, Any]:
        with self._lock:
            return self._copy_summary(self._summary)

    def set(self, summary: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._summary = self._copy_summary(summary)
            snapshot = self._copy_summary(self._summary)
        if not snapshot.get("running"):
            self._persist_terminal(snapshot)
        return snapshot

    def update(self, **changes: Any) -> dict[str, Any]:
        with self._lock:
            merged = dict(self._summary)
            merged.update(changes)
            self._summary = self._copy_summary(merged)
            snapshot = self._copy_summary(self._summary)
        if not snapshot.get("running"):
            self._persist_terminal(snapshot)
        return snapshot

    def _persist_terminal(self, snapshot: dict[str, Any]) -> None:
        if self._state_store is None:
            return
        try:
            self._state_store.set(
                self.STATE_KEY,
                {**snapshot, "current_target": None, "route_error_details": {}},
            )
        except Exception:
            pass

    def idle(self) -> dict[str, Any]:
        return self.set(DEFAULT_RUN_SUMMARY)

    def running(self, **extra: Any) -> dict[str, Any]:
        return self.set({"running": True, "saved": 0, "errors": [], **extra})

    def finished(self, *, saved: int = 0, errors: list[str] | None = None, **extra: Any) -> dict[str, Any]:
        return self.set({"running": False, "saved": saved, "errors": errors or [], **extra})

    @staticmethod
    def _copy_summary(summary: dict[str, Any]) -> dict[str, Any]:
        copied = dict(summary)
        if isinstance(copied.get("errors"), list):
            copied["errors"] = list(copied["errors"])
        details = copied.get("route_error_details")
        if isinstance(details, dict):
            copied["route_error_details"] = {
                str(key): dict(item) if isinstance(item, dict) else item
                for key, item in details.items()
            }
        if isinstance(copied.get("saved_pairs"), list):
            copied["saved_pairs"] = [dict(item) if isinstance(item, dict) else item for item in copied["saved_pairs"]]
        if isinstance(copied.get("recent_successes"), list):
            copied["recent_successes"] = [
                dict(item) if isinstance(item, dict) else item for item in copied["recent_successes"]
            ]
        if isinstance(copied.get("recent_failures"), list):
            copied["recent_failures"] = [
                dict(item) if isinstance(item, dict) else item for item in copied["recent_failures"]
            ]
        if isinstance(copied.get("current_target"), dict):
            copied["current_target"] = dict(copied["current_target"])
        return copied

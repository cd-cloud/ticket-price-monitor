"""Compatibility facade over the unified AutoQueryWorker scheduling kernel."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

from scheduling.auto_worker import AutoQueryWorker


class TaskScheduler:
    def __init__(self, timezone: str, interval_minutes: int) -> None:
        self.timezone = timezone
        self.interval_minutes = interval_minutes
        self._job: Callable[[], None] | None = None
        self._worker: AutoQueryWorker | None = None

    def add_price_job(self, job: Callable[[], None], interval_minutes: int | None = None) -> None:
        minutes = interval_minutes or self.interval_minutes
        self._job = job

        def run_once_blocking(provider_filter=None):
            job()
            return {"running": False, "saved": 0, "errors": []}

        service = SimpleNamespace(
            config=SimpleNamespace(runtime_dir=None),
            refresh_config=lambda: None,
            cancel_active_query=lambda: False,
            run_once_blocking=run_once_blocking,
            report=lambda: None,
        )
        self._worker = AutoQueryWorker(service, interval_hours=12, min_gap_minutes=1, interval_minutes=minutes)

    def run_forever(self) -> None:
        if self._worker is None:
            return
        if self._job is not None:
            self._job()
            if self._worker._last_interval_run_at is None:
                from scheduling.auto_worker import utc_now

                self._worker._last_interval_run_at = utc_now()
        self._worker.run_forever()

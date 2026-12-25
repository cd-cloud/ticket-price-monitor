from contextlib import nullcontext
from copy import deepcopy
import logging
import os
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

from core.config_manager import ConfigConflictError, RouteQuery
from core.private_files import ensure_private_directory, make_file_private


class AutoQueryWorker:
    def __init__(
        self,
        service,
        interval_hours: int,
        min_gap_minutes: int,
        *,
        provider_filter: str | None = None,
        interval_minutes: int | None = None,
    ) -> None:
        self.service = service
        self.interval_hours = interval_hours
        self.min_gap_minutes = min_gap_minutes
        self.provider_filter = provider_filter
        self.interval_minutes = max(1, int(interval_minutes)) if interval_minutes else None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cycle_lock = threading.Lock()
        self._last_query_started_at: datetime | None = None
        self._last_interval_run_at: datetime | None = None
        self._lease_fd: int | None = None

    def _acquire_scheduler_lease(self) -> bool:
        runtime_dir = getattr(getattr(self.service, "config", None), "runtime_dir", None)
        if runtime_dir is None or fcntl is None:
            return True
        path = Path(runtime_dir) / "scheduler.lock"
        ensure_private_directory(path.parent)
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            make_file_private(path)
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(descriptor)
            return False
        try:
            os.ftruncate(descriptor, 0)
            os.write(descriptor, f"{os.getpid()}\n".encode("ascii"))
        except OSError:
            pass
        self._lease_fd = descriptor
        return True

    def _release_scheduler_lease(self) -> None:
        descriptor, self._lease_fd = self._lease_fd, None
        if descriptor is None:
            return
        try:
            if fcntl is not None:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(descriptor)

    def acquire_scheduler_lease(self) -> bool:
        return self._acquire_scheduler_lease()

    def start(self) -> bool:
        if self._thread and self._thread.is_alive():
            return True
        if not self._acquire_scheduler_lease():
            logging.info("another live scheduler holds runtime/scheduler.lock; skipping duplicate auto-query loop")
            return False
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="flight-auto-query-worker",
            daemon=True,
        )
        self._thread.start()
        logging.info("auto query worker started")
        return True

    def stop(self) -> None:
        self._stop.set()
        try:
            cancel = getattr(self.service, "cancel_active_query", None)
            if callable(cancel):
                cancel()
        except Exception:
            pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=10)
        self._thread = None
        self._release_scheduler_lease()

    def process(self) -> dict[str, Any]:
        if not self._cycle_lock.acquire(blocking=False):
            return {"running": True, "message": "auto worker is already processing"}

        try:
            self.service.refresh_config()
            now = utc_now()
            expired_keys = self._disable_expired_auto_routes(now)
            if expired_keys:
                logging.info("disabled auto query for expired routes=%s", expired_keys)
            next_allowed = self.next_allowed_at()
            due_routes = [
                route
                for route in self.service.config.routes
                if route.auto_query_enabled and route.auto_query_next_run_at
                and parse_iso_datetime(route.auto_query_next_run_at) <= now
                and not _route_is_expired(route, today=_today_for_config(self.service.config, now))
            ]
            due_routes.sort(key=lambda item: parse_iso_datetime(item.auto_query_next_run_at))

            if not due_routes:
                return {"running": False, "saved": 0, "errors": []}
            if now < next_allowed:
                return {
                    "running": False,
                    "saved": 0,
                    "errors": [],
                    "next_allowed_run_at": format_iso_datetime(next_allowed),
                }

            providers_cfg = getattr(self.service.config, "providers", None)
            route = None
            first_skip_result: dict[str, Any] | None = None
            for candidate in due_routes:
                route_providers = list(getattr(candidate, "providers", None) or [])
                enabled_non_ac = [
                    name for name in route_providers
                    if name != "airchina"
                    and (not isinstance(providers_cfg, dict) or getattr(providers_cfg.get(name), "enabled", True))
                ]
                skip_result = None
                if "airchina" in route_providers and not enabled_non_ac:
                    providers_map = providers_cfg if isinstance(providers_cfg, dict) else {}
                    ac_cfg = providers_map.get("airchina")
                    if ac_cfg is not None and not getattr(ac_cfg, "enabled", True):
                        skip_result = {
                            "running": False, "saved": 0, "errors": [],
                            "skipped": "airchina_disabled",
                            "message": "国航平台已停用，本次自动查询已跳过",
                        }
                    else:
                        gate_status = self._airchina_gate_status()
                        if gate_status and gate_status.get("paused"):
                            logging.info(
                                "auto query skipped while airchina gate paused route=%s reason=%s",
                                candidate.route_key, gate_status.get("pause_reason"),
                            )
                            skip_result = {
                                "running": False, "saved": 0, "errors": [],
                                "skipped": "airchina_gate_paused",
                                "message": "国航查询保护暂停中，本次自动查询已跳过（未打开浏览器、未消耗 12h 周期）",
                            }
                if skip_result is not None:
                    if first_skip_result is None:
                        first_skip_result = skip_result
                    try:
                        self.update_route_next_run(
                            candidate.route_key,
                            started_at=now,
                            override_interval=timedelta(minutes=30),
                        )
                    except ConfigConflictError:
                        logging.warning(
                            "auto query defer schedule update conflicted route=%s",
                            candidate.route_key,
                        )
                    continue
                route = candidate
                break

            if route is None:
                return first_skip_result or {"running": False, "saved": 0, "errors": []}
            previous_started_at = self._last_query_started_at
            self._last_query_started_at = now
            logging.info("starting auto query for route=%s", route.route_key)
            result = self.service.run_route_once_blocking(route.route_key)
            if result.get("running"):
                # No query started: retain the due route and retry on the next
                # worker tick, without consuming the inter-query spacing.
                self._last_query_started_at = previous_started_at
                logging.info("auto query deferred because another query is active route=%s", route.route_key)
                return result
            try:
                self.update_route_next_run(
                    route.route_key,
                    started_at=now,
                    override_interval=self._airchina_retry_interval(route, result),
                )
            except ConfigConflictError:
                self._last_query_started_at = previous_started_at
                logging.warning("auto query schedule update conflicted; retrying next tick route=%s", route.route_key)
                return result
            try:
                self.service.report()
            except Exception:
                logging.exception("report refresh failed after auto query")
            return result
        finally:
            self._cycle_lock.release()

    def _disable_expired_auto_routes(self, now: datetime) -> list[str]:
        today = _today_for_config(getattr(self.service, "config", None), now)
        routes = list(getattr(getattr(self.service, "config", None), "routes", []) or [])
        expired = [
            route for route in routes
            if getattr(route, "auto_query_enabled", False) and _route_is_expired(route, today=today)
        ]
        if not expired:
            return []
        lock = getattr(getattr(self.service, "config_manager", None), "lock", None)
        with lock if lock is not None else nullcontext():
            for attempt in range(4):
                self.service.refresh_config()
                fresh_routes = deepcopy(self.service.config.routes)
                disabled_keys: list[str] = []
                for route in fresh_routes:
                    if getattr(route, "auto_query_enabled", False) and _route_is_expired(route, today=today):
                        route.auto_query_enabled = False
                        route.auto_query_next_run_at = None
                        disabled_keys.append(route.route_key)
                if not disabled_keys:
                    return []
                self.rebalance(fresh_routes)
                try:
                    self.service.config_manager.save_routes(fresh_routes)
                except ConfigConflictError:
                    if attempt == 3:
                        raise
                    continue
                self.service.refresh_config()
                self._sync_saved_schedule_to_cache(fresh_routes)
                return disabled_keys
            return []

    def _sync_saved_schedule_to_cache(self, saved_routes: list[RouteQuery]) -> None:
        current_routes = getattr(getattr(self.service, "config", None), "routes", None)
        if not isinstance(current_routes, list):
            return
        saved_by_key = {getattr(item, "route_key", None): item for item in saved_routes}
        for existing in current_routes:
            updated = saved_by_key.get(getattr(existing, "route_key", None))
            if updated is None or updated is existing:
                continue
            existing.auto_query_enabled = updated.auto_query_enabled
            existing.auto_query_next_run_at = updated.auto_query_next_run_at
            existing.auto_query_interval_hours = updated.auto_query_interval_hours

    def _airchina_gate_status(self) -> dict[str, Any] | None:
        query_service = getattr(self.service, "query_service", None)
        gate_loader = getattr(query_service, "airchina_query_gate", None) if query_service is not None else None
        if not callable(gate_loader):
            return None
        try:
            return gate_loader().status()
        except Exception:
            return None

    def _airchina_retry_interval(self, route: Any, result: dict[str, Any]) -> timedelta | None:
        route_providers = list(getattr(route, "providers", None) or [])
        if "airchina" not in route_providers or not isinstance(result, dict):
            return None
        if result.get("saved") and not result.get("errors"):
            return None
        details = result.get("route_error_details")
        own_keys = {str(getattr(route, "route_key", "") or "")}
        legacy_key = getattr(route, "legacy_route_key", None)
        if legacy_key:
            own_keys.add(str(legacy_key))
        ac_entries: list[dict[str, Any]] = []
        if isinstance(details, dict):
            for key, item in details.items():
                text_key = str(key)
                if not text_key.startswith("airchina::") or not isinstance(item, dict):
                    continue
                if text_key.split("::", 1)[1] in own_keys:
                    ac_entries.append(item)
        has_ac_failure = bool(ac_entries) or not result.get("saved")
        if not has_ac_failure:
            return None
        now = utc_now()
        remaining_seconds: list[int] = []
        for item in ac_entries:
            if item.get("error_kind") != "rate_limit":
                continue
            try:
                raw_retry = int(item.get("retry_after_seconds") or 0)
            except (TypeError, ValueError):
                raw_retry = 0
            if raw_retry <= 0:
                continue
            elapsed = 0.0
            observed_at = item.get("observed_at")
            if observed_at:
                try:
                    parsed = datetime.fromisoformat(str(observed_at).strip().replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=timezone.utc)
                    elapsed = max(0.0, (now - parsed.astimezone(timezone.utc)).total_seconds())
                except (TypeError, ValueError):
                    elapsed = 0.0
            remaining_seconds.append(max(0, int(raw_retry - elapsed)))
        rate_retry = max(remaining_seconds, default=0)
        if rate_retry > 0:
            return timedelta(seconds=min(max(rate_retry, 300), 3600))
        return timedelta(minutes=30)

    def update_route_next_run(
        self,
        route_key: str,
        started_at: datetime,
        *,
        override_interval: timedelta | None = None,
    ) -> None:
        lock = getattr(self.service.config_manager, "lock", None)
        with lock if lock is not None else nullcontext():
            for attempt in range(4):
                self.service.refresh_config()
                routes = deepcopy(self.service.config.routes)
                route = next((item for item in routes if item.route_key == route_key), None)
                if route is None or not route.auto_query_enabled:
                    return

                previous_due = parse_iso_datetime(route.auto_query_next_run_at) if route.auto_query_next_run_at else started_at
                interval = (
                    override_interval if override_interval is not None
                    else timedelta(hours=max(route.auto_query_interval_hours, self.interval_hours))
                )
                next_at = started_at + interval if override_interval is not None else max(started_at + interval, previous_due + interval)
                route.auto_query_next_run_at = format_iso_datetime(next_at)
                self.rebalance(routes)
                try:
                    self.service.config_manager.save_routes(routes)
                except ConfigConflictError:
                    if attempt == 3:
                        raise
                    continue
                self.service.refresh_config()
                self._sync_saved_schedule_to_cache(routes)
                return

    def rebalance(self, routes: list[RouteQuery]) -> None:
        rebalance_auto_query_schedule(
            routes,
            interval_hours=self.interval_hours,
            min_gap_minutes=self.min_gap_minutes,
        )

    def next_allowed_at(self) -> datetime:
        if self._last_query_started_at is None:
            return utc_now()
        return self._last_query_started_at + timedelta(minutes=self.min_gap_minutes)

    def process_tail_schedules(self) -> None:
        tail_schedules = getattr(self.service, "tail_schedule_service", None)
        if tail_schedules is None:
            return
        tail_schedules.process_due()

    def run_forever(self) -> None:
        if not self.start():
            logging.info("scheduler already running in another process; exiting")
            return
        try:
            while self._thread and self._thread.is_alive():
                self._thread.join(timeout=1)
        except KeyboardInterrupt:
            logging.info("scheduler interrupted")
        finally:
            self.stop()

    def process_interval_cycle(self) -> dict[str, Any]:
        if not self._cycle_lock.acquire(blocking=False):
            return {"running": True, "message": "scheduler is already processing"}
        try:
            self.service.refresh_config()
            now = utc_now()
            if (
                self._last_interval_run_at is not None
                and self.interval_minutes is not None
                and now < self._last_interval_run_at + timedelta(minutes=self.interval_minutes)
            ):
                return {"running": False, "saved": 0, "errors": []}
            result = self.service.run_once_blocking(provider_filter=self.provider_filter)
            if result.get("running"):
                return result
            self._last_interval_run_at = now
            try:
                self.service.report()
            except Exception:
                logging.exception("report refresh failed after scheduled query")
            return result
        finally:
            self._cycle_lock.release()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self.interval_minutes is not None:
                    self.process_interval_cycle()
                else:
                    self.process()
            except Exception:
                logging.exception("auto query worker cycle failed")
            try:
                self.process_tail_schedules()
            except Exception:
                logging.exception("tail schedule worker cycle failed")
            self._stop.wait(60)


def rebalance_auto_query_schedule(
    routes: list[RouteQuery],
    *,
    interval_hours: int,
    min_gap_minutes: int,
) -> None:
    now = utc_now()
    min_gap = timedelta(minutes=min_gap_minutes)
    enabled_routes = [route for route in routes if route.auto_query_enabled]
    disabled_routes = [route for route in routes if not route.auto_query_enabled]

    for route in disabled_routes:
        route.auto_query_next_run_at = None
        route.auto_query_interval_hours = interval_hours

    enabled_routes.sort(
        key=lambda route: (
            parse_iso_datetime(route.auto_query_next_run_at)
            if route.auto_query_next_run_at else now,
            route.route_key,
        )
    )
    cursor = now + timedelta(minutes=1)
    for route in enabled_routes:
        route.auto_query_interval_hours = interval_hours
        scheduled = parse_iso_datetime(route.auto_query_next_run_at) if route.auto_query_next_run_at else cursor
        if scheduled < cursor:
            scheduled = cursor
        route.auto_query_next_run_at = format_iso_datetime(scheduled)
        cursor = scheduled + min_gap


def _today_for_config(config: Any, now: datetime) -> date:
    tz_name = str(getattr(config, "timezone", "") or "Asia/Shanghai")
    try:
        return now.astimezone(ZoneInfo(tz_name)).date()
    except Exception:
        return now.date()


def _route_is_expired(route: Any, *, today: date) -> bool:
    candidates: list[str] = []
    if getattr(route, "return_date", None):
        candidates.append(str(route.return_date))
    if getattr(route, "segments", None):
        candidates.extend(str(segment.departure_date) for segment in (route.segments or []))
    if getattr(route, "departure_date", None):
        candidates.append(str(route.departure_date))
    parsed: list[date] = []
    for value in candidates:
        try:
            parsed.append(datetime.strptime(value, "%Y-%m-%d").date())
        except ValueError:
            continue
    return bool(parsed and max(parsed) < today)


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def format_iso_datetime(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso_datetime(value: str | None) -> datetime:
    if not value:
        return utc_now()
    normalized = value.replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(microsecond=0)

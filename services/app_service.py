from __future__ import annotations

import asyncio
import logging
from logging.handlers import RotatingFileHandler
import threading
from pathlib import Path
from typing import Any

from services.browser_profile_service import BrowserProfileService
from core.config_manager import ConfigManager
from web.dashboard_builder import build_dashboard_payload, parse_json_field, safe_float
from core.data_storage import PriceRepository
from experiments.experimental_query_service import ExperimentalQueryService
from services.query_service import QueryService
from services.report_service import ReportService
from services.route_service import RouteService
from services.run_summary import RunSummaryStore
from scheduling.auto_worker import AutoQueryWorker
from scheduling.scheduler import TaskScheduler
from tail.tail_discovery_manager import TailDiscoveryManager
from tail.tail_schedule_service import TailScheduleService
from providers.response_capture import sanitize_payload_urls, sanitize_sensitive_text
from core.private_files import ensure_private_directory, make_file_private


class SanitizingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info:
            message = record.getMessage()
            record.msg = sanitize_sensitive_text(message)
            record.args = ()
            record.exc_info = None
            record.exc_text = None
            return True
        if isinstance(record.msg, str):
            record.msg = sanitize_sensitive_text(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(
                sanitize_payload_urls(item) if isinstance(item, (dict, list, tuple))
                else sanitize_sensitive_text(item) if isinstance(item, str) else item
                for item in record.args
            )
        elif isinstance(record.args, dict):
            record.args = sanitize_payload_urls(record.args)
        return True


class SanitizingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return sanitize_sensitive_text(super().format(record))


def _install_sanitizing_filter(handler: logging.Handler) -> None:
    if not any(isinstance(item, SanitizingFilter) for item in handler.filters):
        handler.addFilter(SanitizingFilter())


class PrivateRotatingFileHandler(RotatingFileHandler):
    def _open(self):
        stream = super()._open()
        try:
            make_file_private(Path(self.baseFilename))
        except OSError:
            pass
        return stream


def configure_logging(log_file: Path) -> None:
    ensure_private_directory(log_file.parent)
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    formatter = SanitizingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    for handler in list(root_logger.handlers):
        if getattr(handler, "_flight_tracker_handler", False):
            root_logger.removeHandler(handler)
            handler.close()
        else:
            _install_sanitizing_filter(handler)
    file_handler = PrivateRotatingFileHandler(log_file, maxBytes=5 * 1024 * 1024, backupCount=2, encoding="utf-8")
    make_file_private(log_file)
    file_handler.setFormatter(formatter)
    _install_sanitizing_filter(file_handler)
    file_handler._flight_tracker_handler = True  # type: ignore[attr-defined]
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    _install_sanitizing_filter(stream_handler)
    stream_handler._flight_tracker_handler = True  # type: ignore[attr-defined]
    root_logger.addHandler(file_handler)
    root_logger.addHandler(stream_handler)


class FlightPriceApplication:
    AUTO_QUERY_INTERVAL_HOURS = 12
    AUTO_QUERY_MIN_GAP_MINUTES = 10
    TAIL_DISCOVERY_SAFE_BATCH_SIZE = 3

    def __init__(self, config_manager: ConfigManager) -> None:
        self.config_manager = config_manager
        self.config = config_manager.load()
        configure_logging(self.config.log_file)
        self.repository = PriceRepository(self.config.database_path)
        self.repository.initialize()
        self.report_service = ReportService(config=self.config, repository=self.repository)
        self.browser_profile_service = BrowserProfileService(config=self.config, repository=self.repository)
        self._run_lock = threading.Lock()
        self._background_dispatch_lock = threading.Lock()
        self._background_query_active = False
        self.run_summary = RunSummaryStore()
        self.query_service = QueryService(
            config_manager=self.config_manager,
            repository=self.repository,
            run_lock=self._run_lock,
            get_config=lambda: self.config,
            refresh_config=self.refresh_config,
            summary_store=self.run_summary,
        )
        self.experimental_queries = ExperimentalQueryService(
            query_service=self.query_service, repository=self.repository, run_lock=self._run_lock,
        )

        def _release_idle_airchina_session() -> None:
            self.experimental_queries._session_runner.close_idle()
            self.experimental_queries.experimental_sessions.mark_closed()

        def _airchina_session_active() -> bool:
            try:
                state = str(self.experimental_queries._session_runner.snapshot().get("state") or "")
                return state in {"opening", "in_use", "retained", "ready"}
            except Exception:
                return False

        self.query_service.before_airchina_fresh_query = _release_idle_airchina_session
        self.browser_profile_service.airchina_session_active = _airchina_session_active
        self.auto_query_worker = AutoQueryWorker(
            self,
            interval_hours=self.AUTO_QUERY_INTERVAL_HOURS,
            min_gap_minutes=self.AUTO_QUERY_MIN_GAP_MINUTES,
        )
        self.route_service = RouteService(
            config_manager=self.config_manager,
            get_config=lambda: self.config,
            refresh_config=self.refresh_config,
            rebalance_auto_query=self.auto_query_worker.rebalance,
            auto_query_interval_hours=self.AUTO_QUERY_INTERVAL_HOURS,
            rebind_snapshots=self.repository.rebind_route_snapshots,
        )
        self.tail_discovery_manager = TailDiscoveryManager(
            config=self.config,
            config_manager=self.config_manager,
            repository=self.repository,
            run_lock=self._run_lock,
            safe_batch_size=self.TAIL_DISCOVERY_SAFE_BATCH_SIZE,
            on_finished=self._mark_run_summary_finished,
        )
        self.tail_schedule_service = TailScheduleService(
            repository=self.repository,
            submit_tail_discovery=self.submit_tail_discovery,
            get_config=lambda: self.config,
            get_job=self.tail_discovery_job,
        )

    def refresh_config(self) -> None:
        self.config = self.config_manager.load()
        self.report_service.refresh_config(self.config)
        self.browser_profile_service.refresh_config(self.config)
        self.tail_discovery_manager.refresh_config(self.config)

    def _mark_run_summary_finished(self, saved: int, errors: list[str]) -> None:
        self.run_summary.finished(
            saved=saved,
            errors=[sanitize_sensitive_text(error) for error in errors],
        )

    def save_credentials(self, provider: str, username: str, password: str) -> None:
        path = self.config_manager.save_credentials(provider, username, password)
        logging.info("encrypted credentials saved to %s", path)

    async def bootstrap_session(
        self,
        provider: str,
        manual: bool,
        backend_override: str | None = None,
    ) -> None:
        from browser.browser_automation import BrowserAutomation

        credentials = self.config_manager.load_credentials(allow_missing=True)
        async with BrowserAutomation(self.config, credentials, backend_override=backend_override) as automation:
            artifact = await automation.bootstrap_session(provider, manual=manual)
        logging.info(
            "browser session saved provider=%s backend=%s kind=%s path=%s",
            artifact.provider,
            artifact.browser_backend,
            artifact.kind,
            artifact.path,
        )

    async def inspect_page(
        self,
        provider: str,
        route_index: int = 0,
        pause: bool = True,
        backend_override: str | None = None,
    ) -> Path:
        from browser.browser_automation import BrowserAutomation

        route = self.config.routes[route_index]
        credentials = {} if provider == "airchina" else self.config_manager.load_credentials(allow_missing=True)
        async with BrowserAutomation(self.config, credentials, backend_override=backend_override) as automation:
            path = await automation.inspect_query_page(provider, route, pause=pause)
        logging.info("inspection saved to %s", path)
        return path

    async def run_once(
        self,
        provider_filter: str | None = None,
        backend_override: str | None = None,
    ) -> dict[str, Any]:
        return await self.query_service.run_once(
            provider_filter=provider_filter,
            backend_override=backend_override,
        )

    async def run_route_once(
        self,
        route_key: str,
        provider_filter: str | None = None,
        backend_override: str | None = None,
    ) -> dict[str, Any]:
        return await self.query_service.run_route_once(
            route_key=route_key,
            provider_filter=provider_filter,
            backend_override=backend_override,
        )

    async def run_route_group_once(
        self,
        group_id: str,
        provider_filter: str | None = None,
        backend_override: str | None = None,
    ) -> dict[str, Any]:
        return await self.query_service.run_route_group_once(
            group_id=group_id,
            provider_filter=provider_filter,
            backend_override=backend_override,
        )

    def run_once_blocking(
        self,
        provider_filter: str | None = None,
        backend_override: str | None = None,
        *,
        _lock_held: bool = False,
    ) -> dict[str, Any]:
        return self.query_service.run_once_blocking(
            provider_filter=provider_filter,
            backend_override=backend_override,
            _lock_held=_lock_held,
        )

    def run_route_once_blocking(
        self,
        route_key: str,
        provider_filter: str | None = None,
        backend_override: str | None = None,
        *,
        _lock_held: bool = False,
    ) -> dict[str, Any]:
        return self.query_service.run_route_once_blocking(
            route_key=route_key,
            provider_filter=provider_filter,
            backend_override=backend_override,
            _lock_held=_lock_held,
        )

    def run_route_group_once_blocking(
        self,
        group_id: str,
        provider_filter: str | None = None,
        backend_override: str | None = None,
        *,
        _lock_held: bool = False,
    ) -> dict[str, Any]:
        return self.query_service.run_route_group_once_blocking(
            group_id=group_id,
            provider_filter=provider_filter,
            backend_override=backend_override,
            _lock_held=_lock_held,
        )

    async def run_tail_discovery(
        self,
        payload: dict[str, Any],
        progress_callback=None,
        cancel_checker=None,
        verification_continue_checker=None,
    ) -> dict[str, Any]:
        self.refresh_config()
        return await self.tail_discovery_manager.run_tail_discovery(
            payload,
            progress_callback=progress_callback,
            cancel_checker=cancel_checker,
            verification_continue_checker=verification_continue_checker,
        )

    def run_tail_discovery_blocking(
        self,
        payload: dict[str, Any],
        progress_callback=None,
        cancel_checker=None,
        verification_continue_checker=None,
    ) -> dict[str, Any]:
        self.refresh_config()
        return self.tail_discovery_manager.run_tail_discovery_blocking(
            payload,
            progress_callback=progress_callback,
            cancel_checker=cancel_checker,
            verification_continue_checker=verification_continue_checker,
        )

    def submit_tail_discovery(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.refresh_config()
        return self.tail_discovery_manager.submit_tail_discovery(payload)

    def restart_tail_discovery(self, job_id: str, mode: str) -> dict[str, Any]:
        self.refresh_config()
        return self.tail_discovery_manager.restart_job(job_id, mode)

    def recheck_tail_result(self, result_id: int) -> dict[str, Any]:
        self.refresh_config()
        return self.tail_discovery_manager.recheck_result(result_id)

    def tail_discovery_job(self, job_id: str) -> dict[str, Any]:
        return self.tail_discovery_manager.tail_discovery_job(job_id)

    def cancel_tail_discovery_job(self, job_id: str) -> dict[str, Any]:
        return self.tail_discovery_manager.cancel_tail_discovery_job(job_id)

    def continue_tail_discovery_job(self, job_id: str) -> dict[str, Any]:
        return self.tail_discovery_manager.continue_tail_discovery_job(job_id)

    def retry_failed_tail_discovery_job(self, job_id: str) -> dict[str, Any]:
        return self.tail_discovery_manager.retry_failed_tail_discovery_job(job_id)

    def latest_tail_discovery_job(self) -> dict[str, Any] | None:
        return self.tail_discovery_manager.latest_tail_discovery_job()

    def tail_discovery_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.tail_discovery_manager.tail_discovery_jobs(limit=limit)

    def tail_discovery_attempts(self, job_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        return self.tail_discovery_manager.tail_discovery_attempts(job_id=job_id, limit=limit)

    def tail_discovery_candidates(self) -> dict[str, Any]:
        return self.tail_discovery_manager.tail_discovery_candidates()

    def tail_discovery_results(self, limit: int = 100, *, job_id: str | None = None,
                               offset: int = 0) -> list[dict[str, Any]]:
        return self.tail_discovery_manager.tail_discovery_results(limit=limit, job_id=job_id, offset=offset)

    def list_tail_schedules(self) -> list[dict[str, Any]]:
        return self.tail_schedule_service.list_schedules()

    def save_tail_schedule(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.refresh_config()
        return self.tail_schedule_service.save_schedule(payload)

    def set_tail_schedule_enabled(self, schedule_id: str, enabled: bool) -> dict[str, Any]:
        self.refresh_config()
        return self.tail_schedule_service.set_enabled(schedule_id, enabled)

    def delete_tail_schedule(self, schedule_id: str) -> bool:
        return self.tail_schedule_service.delete_schedule(schedule_id)

    def schedule(self, provider_filter: str | None = None, interval_minutes: int | None = None) -> None:
        if not provider_filter:
            if not self.start_auto_query_worker():
                logging.info("scheduler already running in another process; exiting")
                return
            try:
                while self.auto_query_worker._thread and self.auto_query_worker._thread.is_alive():
                    self.auto_query_worker._thread.join(timeout=1)
            except KeyboardInterrupt:
                logging.info("scheduler interrupted")
            finally:
                self.stop_auto_query_worker()
            return

        if not self.auto_query_worker.acquire_scheduler_lease():
            logging.info("scheduler already running in another process; exiting")
            return
        try:
            scheduler = TaskScheduler(
                timezone=self.config.timezone,
                interval_minutes=interval_minutes or self.config.scheduler_interval_minutes,
            )

            def job() -> None:
                asyncio.run(self.run_once(provider_filter=provider_filter))

            scheduler.add_price_job(job, interval_minutes=interval_minutes)
            job()
            scheduler.run_forever()
        finally:
            self.auto_query_worker._release_scheduler_lease()

    def report(self, route_key: str | None = None, provider: str | None = None) -> dict[str, str]:
        return self.report_service.report(route_key=route_key, provider=provider)

    def export_csv(self, output_path: Path | None = None) -> Path:
        return self.report_service.export_csv(output_path)

    def list_routes(self) -> list[dict[str, Any]]:
        return self.route_service.list_routes()

    def upsert_route(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.route_service.upsert_route(payload)

    def delete_route(self, route_key: str) -> bool:
        return self.route_service.delete_route(route_key)

    def delete_route_group(self, group_id: str) -> bool:
        return self.route_service.delete_route_group(group_id)

    def update_route_auto_query(self, route_key: str, enabled: bool) -> dict[str, Any]:
        return self.route_service.update_auto_query(route_key, enabled)

    def update_route_group_auto_query(self, group_id: str, enabled: bool) -> dict[str, Any]:
        return self.route_service.update_group_auto_query(group_id, enabled)

    def route_price_history(
        self,
        route_key: str,
        *,
        provider: str | None = None,
        limit: int = 60,
    ) -> dict[str, Any]:
        route = next((item for item in self.config.routes if item.route_key == route_key), None)
        legacy_key = getattr(route, "legacy_route_key", None) if route else None
        rows = self.repository.fetch_route_price_history(
            route_key,
            provider=provider,
            legacy_route_key=legacy_key,
            limit=limit,
        )
        points: list[dict[str, Any]] = []
        for row in rows:
            raw = parse_json_field(row.get("raw_payload"))
            best_offer = raw.get("best_offer") if isinstance(raw.get("best_offer"), dict) else {}
            details = raw.get("flight_details") if isinstance(raw.get("flight_details"), list) else []
            first_leg = details[0] if details and isinstance(details[0], dict) else {}
            departure_time = best_offer.get("departure_time") or first_leg.get("departure_time") or raw.get("departure_time")
            flight_no = first_leg.get("flight_no")
            price = safe_float(row.get("price"))
            points.append(
                {
                    "id": row.get("id"),
                    "provider": row.get("provider"),
                    "price": price,
                    "currency": row.get("currency") or self.config.default_currency,
                    "observed_at": row.get("observed_at"),
                    "departure_time": departure_time,
                    "flight_no": flight_no,
                    "browser_backend": row.get("browser_backend"),
                }
            )
        priced_points = [item for item in points if item.get("price") is not None]
        by_currency: dict[str, list[float]] = {}
        for item in priced_points:
            by_currency.setdefault(str(item["currency"]).upper(), []).append(float(item["price"]))
        latest_currency = points[-1]["currency"] if points else self.config.default_currency
        active_prices = by_currency.get(str(latest_currency).upper(), [])
        stats = {
            "count": len(points),
            "priced_count": len(priced_points),
            "min_price": min(active_prices) if active_prices else None,
            "max_price": max(active_prices) if active_prices else None,
            "avg_price": round(sum(active_prices) / len(active_prices), 2) if active_prices else None,
            "latest_price": active_prices[-1] if active_prices else None,
            "currency": latest_currency,
            "mixed_currencies": len(by_currency) > 1,
            "currencies": sorted(by_currency),
        }
        return {
            "route_key": route_key,
            "provider": provider,
            "target_price": getattr(route, "target_price", None) if route else None,
            "target_currency": str(getattr(route, "target_currency", None) or "CNY") if route else "CNY",
            "stats": stats,
            "points": points,
        }

    def start_auto_query_worker(self) -> bool:
        return self.auto_query_worker.start()

    def stop_auto_query_worker(self) -> None:
        job_manager = getattr(getattr(self, "tail_discovery_manager", None), "job_manager", None)
        if job_manager is not None and hasattr(job_manager, "cancel_active"):
            job_manager.cancel_active()
        self.auto_query_worker.stop()

    def process_auto_queries(self) -> dict[str, Any]:
        return self.auto_query_worker.process()

    def dashboard_payload(self) -> dict[str, Any]:
        snapshots = self.repository.fetch_recent_snapshots_per_route(per_pair_limit=4)
        report_paths = self.report_service.artifact_paths()
        airchina_policy = None
        if "airchina" in self.config.providers:
            try:
                airchina_policy = self.query_service.airchina_query_gate().status()
            except Exception:
                airchina_policy = None
        return build_dashboard_payload(
            config=self.config,
            routes=self.list_routes(),
            snapshots=snapshots,
            report_paths=report_paths,
            last_run_summary=self.run_summary.get(),
            auto_query_interval_hours=self.AUTO_QUERY_INTERVAL_HOURS,
            auto_query_min_gap_minutes=self.AUTO_QUERY_MIN_GAP_MINUTES,
            session_hints=self.browser_profile_service.browser_session_hints(),
            airchina_query_policy=airchina_policy,
        )

    def browser_session_hints(self) -> list[dict[str, Any]]:
        return self.browser_profile_service.browser_session_hints()

    def browser_session_diagnostics(self) -> dict[str, Any]:
        return self.browser_profile_service.browser_session_diagnostics()

    def browser_profiles(self) -> dict[str, Any]:
        return self.browser_profile_service.browser_profiles()

    def cancel_active_query(self) -> bool:
        return self.query_service.request_cancel()

    def is_query_busy(self) -> bool:
        return self._background_query_active or self._run_lock.locked()

    def try_claim_background_query(self) -> bool:
        with self._background_dispatch_lock:
            if self.is_query_busy() or not self._run_lock.acquire(blocking=False):
                return False
            self._background_query_active = True
            self._background_lock_claimed = True
            return True

    def release_background_query(self) -> None:
        with self._background_dispatch_lock:
            claimed = getattr(self, "_background_lock_claimed", False)
            self._background_lock_claimed = False
            self._background_query_active = False
            if claimed and self._run_lock.locked():
                self._run_lock.release()

    def _profile_maintenance(self, provider_name: str, operation) -> dict[str, Any]:
        if provider_name == "airchina":
            return self.experimental_queries.without_browser_session(operation)
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("已有查询正在运行，请先结束任务。")
        try:
            return operation()
        finally:
            self._run_lock.release()

    def open_browser_profile(self, provider_name: str, *, profile: str | None = None) -> dict[str, Any]:
        return self._profile_maintenance(
            provider_name,
            lambda: self.browser_profile_service.open_browser_profile(provider_name, profile=profile),
        )

    def switch_browser_profile(self, provider_name: str, *, profile: str) -> dict[str, Any]:
        return self._profile_maintenance(
            provider_name,
            lambda: self.browser_profile_service.switch_browser_profile(provider_name, profile=profile),
        )

    def reset_recovery_profile(self, provider_name: str) -> dict[str, Any]:
        return self._profile_maintenance(
            provider_name,
            lambda: self.browser_profile_service.reset_recovery_profile(provider_name),
        )

    def clean_browser_profile(
        self,
        provider_name: str,
        *,
        profile: str | None = None,
        switch_to_recovery: bool = False,
    ) -> dict[str, Any]:
        return self._profile_maintenance(
            provider_name,
            lambda: self.browser_profile_service.clean_browser_profile(
                provider_name,
                profile=profile,
                switch_to_recovery=switch_to_recovery,
            ),
        )

from __future__ import annotations

import asyncio
from dataclasses import replace
import logging
from logging.handlers import RotatingFileHandler
import threading
from pathlib import Path
from typing import Any

from services.browser_profile_service import BrowserProfileService
from services.execution_coordinator import ExecutionCoordinator, ExecutionLease
from core.analyzer import flat_quote_scope_fields, quote_scope_source
from core.config_manager import ConfigManager
from domain.quotes import extract_quote_scope, same_quote_scope
from domain.snapshot_scope import consistent_snapshot, matches_travel_dates
from web.dashboard_builder import build_dashboard_payload, parse_json_field, safe_float
from core.data_storage import PriceRepository
from experiments.experimental_query_service import ExperimentalQueryService
from services.query_service import QueryService
from services.report_service import ReportService
from services.route_service import RouteService
from services.run_summary import RunSummaryStore
from services.notification_service import NotificationService
from services.settings_service import SettingsService
from scheduling.auto_worker import AutoQueryWorker
from tail.tail_discovery_manager import TailDiscoveryManager
from tail.tail_schedule_service import TailScheduleService
from providers.response_capture import sanitize_payload_urls, sanitize_sensitive_text
from core.private_files import ensure_private_directory, make_file_private
from core.state_store import AppStateStore, get_state_store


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
        self.coordinator = ExecutionCoordinator()
        self._run_lock = self.coordinator.lock
        self.browser_profile_service = BrowserProfileService(
            config=self.config,
            repository=self.repository,
            airchina_session_active=lambda: (
                self.experimental_queries.has_active_browser_session()
                or self.query_service.airchina_monitor_session_status().get("state")
                in {"preparing", "waiting_user", "ready"}
            ),
            session_activity_provider=self._session_activity_for_provider,
            profile_activity_provider=self._profile_activity_extra,
        )
        self.state_store = get_state_store(self.config.database_path)
        self.run_summary = RunSummaryStore(state_store=self.state_store)
        self.notification_service = NotificationService(self.config_manager)
        self.settings_service = SettingsService(
            config_manager=self.config_manager,
            notification_service=self.notification_service,
        )
        from providers.feizhu.flyai_adapter import configure_flyai_runtime
        configure_flyai_runtime(self.settings_service.feizhu_runtime_settings)
        self.query_service = QueryService(
            config_manager=self.config_manager,
            repository=self.repository,
            run_lock=self.coordinator,
            get_config=lambda: self.config,
            refresh_config=self.refresh_config,
            summary_store=self.run_summary,
            airchina_session_release=lambda: self.experimental_queries.release_idle_browser_session(),
            alert_dispatcher=self.notification_service.dispatch_price_alerts,
        )
        self.experimental_queries = ExperimentalQueryService(
            query_service=self.query_service, repository=self.repository, run_lock=self.coordinator,
        )
        shared_session_runner = getattr(self.experimental_queries, "_session_runner", None)
        if shared_session_runner is None:
            shared_session_runner = getattr(self.experimental_queries, "session_runner", None)
        if shared_session_runner is None:
            shared_session_runner = getattr(
                getattr(self.experimental_queries, "experimental_sessions", None), "session_runner", None,
            )
        if shared_session_runner is not None:
            setter = getattr(self.query_service, "set_airchina_shared_session_runner", None)
            if callable(setter):
                setter(shared_session_runner)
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
            run_lock=self.coordinator,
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

    def settings_overview(self) -> dict[str, Any]:
        overview = self.settings_service.overview()
        overview["runtime"]["scheduler_running"] = bool(
            self.auto_query_worker._thread and self.auto_query_worker._thread.is_alive()
        )
        return overview

    def set_master_key(self, passphrase: str) -> dict[str, Any]:
        return self.settings_service.set_master_key(passphrase)

    def save_credential(self, provider: str, username: str, password: str) -> list[dict[str, Any]]:
        return self.settings_service.save_credential(provider, username, password)

    def delete_credential(self, provider: str) -> list[dict[str, Any]]:
        return self.settings_service.delete_credential(provider)

    def save_feizhu_settings(
        self,
        *,
        api_key: str = "",
        sign_secret: str = "",
        cli_path: str | None = None,
        clear_cli_path: bool = False,
    ) -> list[dict[str, Any]]:
        result = self.settings_service.save_feizhu_settings(
            api_key=api_key,
            sign_secret=sign_secret,
            cli_path=cli_path,
            clear_cli_path=clear_cli_path,
        )
        if cli_path is not None or clear_cli_path:
            self.refresh_config()
        return result

    def save_notification_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        result = self.notification_service.save_settings(payload)
        self.refresh_config()
        return result

    def send_test_notification(self) -> dict[str, Any]:
        return self.notification_service.send_test()

    def set_autostart(self, enabled: bool) -> dict[str, Any]:
        return self.settings_service.set_autostart(enabled)

    def set_provider_enabled(self, provider: str, enabled: bool) -> list[dict[str, Any]]:
        result = self.settings_service.set_provider_enabled(provider, enabled)
        self.refresh_config()
        return result

    def _mark_run_summary_finished(self, saved: int, errors: list[str]) -> None:
        logging.debug(
            "tail discovery finished (saved=%s, error_count=%s); route run summary left unchanged",
            saved,
            len(errors or []),
        )

    def save_credentials(self, provider: str, username: str, password: str) -> None:
        path = self.config_manager.save_credentials(provider, username, password)
        logging.info("encrypted credentials saved to %s", path)

    def _browser_runtime_for_provider(self, provider: str) -> tuple[Any, str | None]:
        if provider != "airchina":
            return self.config, None
        config = replace(
            self.config,
            headless=False,
            browser_backend="chrome",
            browser_backend_fallbacks=[],
        )
        provider_cfg = config.providers.get("airchina")
        if provider_cfg is not None and (
            getattr(provider_cfg, "browser_backend", None)
            or getattr(provider_cfg, "browser_backend_fallbacks", None)
        ):
            providers = dict(config.providers)
            providers["airchina"] = replace(
                provider_cfg, browser_backend="chrome", browser_backend_fallbacks=[],
            )
            config = replace(config, providers=providers)
        return config, "chrome"

    async def bootstrap_session(
        self,
        provider: str,
        manual: bool,
        backend_override: str | None = None,
    ) -> None:
        from browser.browser_automation import BrowserAutomation

        config, forced_backend = self._browser_runtime_for_provider(provider)
        credentials = self.config_manager.load_credentials(allow_missing=True)
        effective_backend = forced_backend or backend_override
        async with BrowserAutomation(config, credentials, backend_override=effective_backend) as automation:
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
        config, forced_backend = self._browser_runtime_for_provider(provider)
        credentials = {} if provider == "airchina" else self.config_manager.load_credentials(allow_missing=True)
        effective_backend = forced_backend or backend_override
        async with BrowserAutomation(config, credentials, backend_override=effective_backend) as automation:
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
        lease: ExecutionLease | None = None,
    ) -> dict[str, Any]:
        return self.query_service.run_once_blocking(
            provider_filter=provider_filter,
            backend_override=backend_override,
            lease=lease,
        )

    def run_route_once_blocking(
        self,
        route_key: str,
        provider_filter: str | None = None,
        backend_override: str | None = None,
        *,
        lease: ExecutionLease | None = None,
    ) -> dict[str, Any]:
        return self.query_service.run_route_once_blocking(
            route_key=route_key,
            provider_filter=provider_filter,
            backend_override=backend_override,
            lease=lease,
        )

    def run_route_group_once_blocking(
        self,
        group_id: str,
        provider_filter: str | None = None,
        backend_override: str | None = None,
        *,
        lease: ExecutionLease | None = None,
    ) -> dict[str, Any]:
        return self.query_service.run_route_group_once_blocking(
            group_id=group_id,
            provider_filter=provider_filter,
            backend_override=backend_override,
            lease=lease,
        )

    def airchina_monitor_session_status(self) -> dict[str, Any]:
        return self.query_service.airchina_monitor_session_status()

    def prepare_airchina_monitor_session(self, route_key: str | None = None) -> dict[str, Any]:
        return self.query_service.prepare_airchina_monitor_session(route_key=route_key)

    def run_airchina_monitor_continue_blocking(
        self,
        route_keys: list[str],
        *,
        lease: ExecutionLease | None = None,
    ) -> dict[str, Any]:
        return self.query_service.run_airchina_monitor_continue_blocking(route_keys, lease=lease)

    def close_airchina_monitor_session(self) -> None:
        self.query_service.close_airchina_monitor_session()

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

    def skip_tail_cooldown(self, job_id: str, provider: str | None = None) -> dict[str, Any]:
        return self.tail_discovery_manager.skip_tail_cooldown(job_id, provider=provider)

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
        if not provider_filter and not interval_minutes:
            self.auto_query_worker.run_forever()
            return
        worker = AutoQueryWorker(
            self,
            interval_hours=self.AUTO_QUERY_INTERVAL_HOURS,
            min_gap_minutes=self.AUTO_QUERY_MIN_GAP_MINUTES,
            provider_filter=provider_filter,
            interval_minutes=interval_minutes or self.config.scheduler_interval_minutes,
        )
        worker.run_forever()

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

    def shift_expired_routes(self, days: int = 30, group_id: str | None = None) -> dict[str, Any]:
        return self.route_service.shift_expired_routes(days=days, group_id=group_id)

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
        config = self.config
        get_config = getattr(self, "get_config", None)
        if callable(get_config):
            try:
                config = get_config() or self.config
            except Exception:
                config = self.config
        routes = list(getattr(config, "routes", None) or [])
        route = next((item for item in routes if getattr(item, "route_key", None) == route_key), None)
        if route is None:
            route = next((item for item in routes if getattr(item, "legacy_route_key", None) == route_key), None)
        legacy_key = getattr(route, "legacy_route_key", None) if route else None
        if route:
            other_route_keys = {getattr(item, "route_key", None) for item in routes if item is not route}
            history_legacy_key = (
                legacy_key
                if (
                    legacy_key
                    and legacy_key != route.route_key
                    and legacy_key not in other_route_keys
                    and bool(getattr(route, "allow_legacy_route_key", True))
                )
                else None
            )
        else:
            history_legacy_key = None
        expected_departure_date = str(getattr(route, "departure_date", "") or "") if route else ""
        rows = self.repository.fetch_route_price_history(
            route_key,
            provider=provider,
            legacy_route_key=history_legacy_key,
            limit=limit,
        )
        points: list[dict[str, Any]] = []
        scope_sources: list[dict[str, Any]] = []
        date_flags: list[bool] = []
        for row in rows:
            # Retain the audit trail, but never use a contradictory or legacy
            # row as the baseline for a different itinerary.
            date_flags.append(consistent_snapshot(row) and (not route or (
                row.get("route_key") == route.route_key
                and row.get("departure_date") == expected_departure_date
                and matches_travel_dates(row, route)
            )))
            raw = parse_json_field(row.get("raw_payload"))
            best_offer = raw.get("best_offer") if isinstance(raw.get("best_offer"), dict) else {}
            details = raw.get("flight_details") if isinstance(raw.get("flight_details"), list) else []
            first_leg = details[0] if details and isinstance(details[0], dict) else {}
            departure_time = best_offer.get("departure_time") or first_leg.get("departure_time") or raw.get("departure_time")
            flight_no = first_leg.get("flight_no")
            price = safe_float(row.get("price"))
            currency = row.get("currency") or self.config.default_currency
            scope_fields = flat_quote_scope_fields(row)
            points.append(
                {
                    "id": row.get("id"),
                    "provider": row.get("provider"),
                    "price": price,
                    "currency": currency,
                    "observed_at": row.get("observed_at"),
                    "departure_date": row.get("departure_date") or "",
                    "departure_time": departure_time,
                    "flight_no": flight_no,
                    "browser_backend": row.get("browser_backend"),
                    "price_scope_label": scope_fields["price_scope_label"],
                }
            )
            scope_sources.append(quote_scope_source(row))

        latest_currency = points[-1]["currency"] if points else self.config.default_currency
        scope_infos = [extract_quote_scope(source) for source in scope_sources]
        preferred_ccy = str(getattr(self.config, "default_currency", "CNY") or "CNY").upper()
        def _ccy_matches(index: int) -> bool:
            ccy = str(points[index].get("currency") or "").upper()
            return not ccy or ccy == preferred_ccy

        baseline_idx: int | None = None
        for require_preferred_ccy in (True, False):
            if baseline_idx is not None:
                break
            for index in range(len(points) - 1, -1, -1):
                if (
                    date_flags[index]
                    and scope_infos[index]["tax_included"] is not None
                    and (not require_preferred_ccy or _ccy_matches(index))
                ):
                    baseline_idx = index
                    break
        if baseline_idx is None:
            for require_preferred_ccy in (True, False):
                if baseline_idx is not None:
                    break
                for index in range(len(points) - 1, -1, -1):
                    if date_flags[index] and (not require_preferred_ccy or _ccy_matches(index)):
                        baseline_idx = index
                        break
        if baseline_idx is None and points:
            baseline_idx = len(points) - 1

        baseline_currency = str(points[baseline_idx]["currency"] or "") if baseline_idx is not None else ""
        baseline_source = scope_sources[baseline_idx] if baseline_idx is not None else None
        scope_label = str(points[baseline_idx]["price_scope_label"] or "") if baseline_idx is not None else ""
        for index, point in enumerate(points):
            point_currency = str(point.get("currency") or "")
            currency_ok = (
                not baseline_currency
                or not point_currency
                or point_currency.upper() == baseline_currency.upper()
            )
            scope_ok = baseline_source is not None and same_quote_scope(scope_sources[index], baseline_source)
            point["in_scope"] = bool(date_flags[index] and currency_ok and scope_ok)

        in_scope_points = [item for item in points if item["in_scope"]]
        active_prices = [float(item["price"]) for item in in_scope_points if item.get("price") is not None]
        priced_points = [item for item in points if item.get("price") is not None]
        by_currency: dict[str, list[float]] = {}
        for item in priced_points:
            by_currency.setdefault(str(item["currency"]).upper(), []).append(float(item["price"]))
        stats = {
            "count": len(in_scope_points),
            "priced_count": len(active_prices),
            "min_price": min(active_prices) if active_prices else None,
            "max_price": max(active_prices) if active_prices else None,
            "avg_price": round(sum(active_prices) / len(active_prices), 2) if active_prices else None,
            "latest_price": active_prices[-1] if active_prices else None,
            "currency": baseline_currency or latest_currency,
            "mixed_currencies": len(by_currency) > 1,
            "currencies": sorted(by_currency),
            "excluded_count": len(points) - len(in_scope_points),
            "scope_label": scope_label,
        }
        return {
            "route_key": route_key,
            "provider": provider,
            "currency": baseline_currency or latest_currency,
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

    def _session_activity_for_provider(self, provider_name: str) -> dict[str, Any]:
        if provider_name != "airchina":
            return {}

        monitor: dict[str, Any] = {}
        qs = getattr(self, "query_service", None)
        monitor_fn = getattr(qs, "airchina_monitor_session_status", None)
        if callable(monitor_fn):
            try:
                value = monitor_fn()
                if isinstance(value, dict):
                    monitor = value
            except Exception:
                monitor = {}

        summary: dict[str, Any] = {}
        store = getattr(self, "run_summary", None)
        get_summary = getattr(store, "get", None)
        if callable(get_summary):
            try:
                value = get_summary()
                if isinstance(value, dict):
                    summary = value
            except Exception:
                summary = {}
        if not summary:
            fallback_summary = getattr(qs, "last_run_summary", None)
            if isinstance(fallback_summary, dict):
                summary = fallback_summary

        owner: str | None = None
        coordinator = getattr(self, "coordinator", None)
        active_owner_fn = getattr(coordinator, "active_owner", None)
        if callable(active_owner_fn):
            try:
                owner = active_owner_fn()
            except Exception:
                owner = None

        formal_flag: bool | None = None
        batch_flag = getattr(qs, "airchina_formal_batch_active", None)
        if batch_flag is not None:
            try:
                formal_flag = bool(batch_flag() if callable(batch_flag) else batch_flag)
            except Exception:
                formal_flag = None

        m_state = str(monitor.get("state") or "")
        m_active = bool(monitor.get("active")) or m_state == "running"
        query_owners = {
            "query", "route_query", "route_group_query",
            "run_once", "run_route_once", "run_route_group_once",
            "background_query", "airchina_monitor_continue",
        }
        current_target = summary.get("current_target") if isinstance(summary.get("current_target"), dict) else {}
        summary_running = bool(summary.get("running"))
        airchina_target_running = bool(
            owner in query_owners and summary_running and current_target.get("provider") == "airchina"
        )
        if m_active or formal_flag or airchina_target_running:
            return {"active_session_kind": "formal_query"}
        if m_state in {"preparing", "waiting_user", "ready"}:
            return {"active_session_kind": "monitor_verify"}

        experiment_active = False
        eq = getattr(self, "experimental_queries", None)
        if eq is not None:
            try:
                if getattr(eq, "_control", None) is not None:
                    experiment_active = True
                thread = getattr(eq, "_thread", None)
                if thread is not None and thread.is_alive():
                    experiment_active = True
                exp_sessions = getattr(eq, "experimental_sessions", None)
                if exp_sessions is not None:
                    if getattr(exp_sessions, "_control", None) is not None:
                        experiment_active = True
                    exp_state = getattr(exp_sessions, "_state", None)
                    if isinstance(exp_state, dict):
                        exp_state_name = str(exp_state.get("state") or "")
                        if exp_state_name in {"preparing", "waiting_user"} or (
                            exp_state_name == "ready"
                            and exp_state.get("retention_reason") == "manual_session_prepared"
                        ):
                            experiment_active = True
            except Exception:
                experiment_active = False
        if experiment_active or (isinstance(owner, str) and "experiment" in owner):
            return {"active_session_kind": "experiment"}
        return {}

    def _profile_activity_extra(self, provider_name: str) -> dict[str, Any]:
        summary: dict[str, Any] = {}
        store = getattr(self, "run_summary", None)
        get_summary = getattr(store, "get", None)
        if callable(get_summary):
            try:
                value = get_summary()
                if isinstance(value, dict):
                    summary = value
            except Exception:
                summary = {}

        errors: list[tuple[str, str | None]] = []
        details = summary.get("route_error_details")
        if isinstance(details, dict):
            prefix = f"{provider_name}::"
            for key, entry in details.items():
                if not str(key).startswith(prefix) or not isinstance(entry, dict):
                    continue
                observed = entry.get("observed_at") or entry.get("last_error_at")
                if observed:
                    message = entry.get("message")
                    errors.append((str(observed), str(message) if message else None))
        for item in summary.get("recent_failures") or []:
            if isinstance(item, dict) and item.get("provider") == provider_name and item.get("observed_at"):
                message = item.get("error") or item.get("message")
                errors.append((str(item["observed_at"]), str(message) if message else None))
        if not errors:
            return {}
        latest_at, latest_message = max(errors, key=lambda pair: pair[0])
        result: dict[str, Any] = {"last_failure_at": latest_at}
        if latest_message is not None:
            result["last_failure_reason"] = latest_message
        return result

    def cancel_active_query(self) -> bool:
        return self.query_service.request_cancel()

    def is_query_busy(self) -> bool:
        return self.coordinator.is_busy()

    def try_claim_background_query(self, owner: str = "background_query") -> ExecutionLease | None:
        if self.is_query_busy():
            return None
        return self.coordinator.try_acquire(owner)

    def release_background_query(self, lease: ExecutionLease | None = None) -> None:
        if lease is not None:
            lease.release()
        else:
            self.coordinator.release_current_lease()

    def _profile_maintenance(self, provider_name: str, operation) -> dict[str, Any]:
        if provider_name == "airchina":
            def guarded_operation():
                self.query_service.close_airchina_monitor_session()
                return operation()

            return self.experimental_queries.without_browser_session(guarded_operation)
        with self.coordinator.admit("profile_maintenance") as admission:
            if admission is None:
                raise RuntimeError("已有查询正在运行，请先结束任务。")
            return operation()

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

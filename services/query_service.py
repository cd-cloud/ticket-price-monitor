from __future__ import annotations

import asyncio
import importlib
import logging
import random
import threading
from datetime import date, datetime, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from core.config_manager import AppConfig, ConfigManager, RouteQuery
from core.data_storage import PriceRepository, PriceSnapshot
from domain.snapshot_scope import consistent_snapshot, matches_travel_dates
from providers.registry import provider_definition
from providers.response_capture import sanitize_payload_urls, sanitize_sensitive_text
from services.execution_coordinator import ExecutionCoordinator, ExecutionLease
from services.run_summary import RunSummaryStore


AutomationFactory = Callable[[AppConfig, dict[str, dict[str, str]]], Any]
SummaryCallback = Callable[[dict[str, Any]], None]


from services.queries.airchina import AirChinaQueryMixin
from services.queries.cli import CliQueryMixin
from services.queries.common import (
    CliProviderRuntime,
    ProviderSnapshotResult,
    _RunCancelled,
    _route_completion_date,
    _route_is_expired,
    _today_for_config,
    decode_raw_payload,
    errors_from_route_error_details,
    quote_scope_from_snapshot,
    route_error_key,
)


NORMAL_QUERY_OWNERS = {
    "query", "route_query", "route_group_query",
    "run_once", "run_route_once", "run_route_group_once",
    "airchina_monitor_continue",
}
ROUTE_ERROR_KINDS = {
    "verify", "login", "rate_limit", "gate_paused", "notice", "stale_page",
    "no_flights", "airline_mismatch", "airport", "timeout", "inconclusive",
    "cache_rejected", "other",
}
ROUTE_RECOVERY_MODES = {"verify_in_session", "rate_limit_wait", "retry_once", "none"}


class QueryService(AirChinaQueryMixin, CliQueryMixin):
    """Runs configured price queries and persists successful snapshots."""

    DEFAULT_PROVIDER_QUERY_TIMEOUT_SECONDS = 150.0

    def __init__(
        self,
        *,
        config_manager: ConfigManager,
        repository: PriceRepository,
        run_lock: threading.Lock,
        get_config: Callable[[], AppConfig],
        refresh_config: Callable[[], None],
        summary_store: RunSummaryStore | None = None,
        update_summary: SummaryCallback | None = None,
        automation_factory: AutomationFactory | None = None,
        provider_query_timeout_seconds: float | None = None,
        airchina_session_release: Callable[[], None] | None = None,
        alert_dispatcher: Callable[..., Any] | None = None,
    ) -> None:
        self.config_manager = config_manager
        self.repository = repository
        self.coordinator = ExecutionCoordinator.wrap(run_lock)
        self.run_lock = self.coordinator.lock
        self.get_config = get_config
        self.refresh_config = refresh_config
        self.summary_store = summary_store or RunSummaryStore()
        self.update_summary = update_summary
        self.automation_factory = automation_factory or self._default_automation_factory
        self.provider_query_timeout_seconds = provider_query_timeout_seconds
        self.last_run_summary: dict[str, Any] = self.summary_store.get()
        self._cancel_event = threading.Event()
        self.airchina_session_release = airchina_session_release
        self.before_airchina_fresh_query = None
        self.alert_dispatcher = alert_dispatcher
        self._airchina_monitor_lock = threading.RLock()
        self._airchina_monitor_state = {"state": "closed", "message": "国航监控会话尚未打开"}
        self._airchina_monitor_query_active = False
        self._airchina_monitor_needs_verification = False
        self._airchina_formal_session_runner = None
        self.airchina_formal_session_pool = None
        self._airchina_shared_session_runner = None
        self._airchina_monitor_run_seq = 0
        self._airchina_formal_batch_active = False
        self._airchina_prepare_thread = None
        self._airchina_prepare_lease = None
        self._route_error_lock = threading.RLock()
        self._summary_fallback_lock = threading.RLock()

    def request_cancel(self) -> bool:
        owner = self.coordinator.active_owner()
        if owner not in NORMAL_QUERY_OWNERS or not self.coordinator.locked():
            return False
        self._cancel_event.set()
        return True

    @property
    def airchina_formal_batch_active(self) -> bool:
        return bool(getattr(self, "_airchina_formal_batch_active", False))

    async def _wait_for_cancel_signal(self) -> None:
        while not self._cancel_event.is_set():
            await asyncio.sleep(0.1)

    async def _await_with_cancel(self, coro, *, timeout_seconds: float):
        task = asyncio.create_task(coro)
        cancel_waiter = asyncio.create_task(self._wait_for_cancel_signal())
        try:
            if self._cancel_event.is_set():
                task.cancel()
            done, _ = await asyncio.wait(
                {task, cancel_waiter},
                timeout=timeout_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if task in done:
                return task.result()
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=12)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
            if self._cancel_event.is_set():
                raise _RunCancelled()
            raise asyncio.TimeoutError()
        finally:
            cancel_waiter.cancel()

    async def run_once(
        self,
        provider_filter: str | None = None,
        backend_override: str | None = None,
        *,
        lease: ExecutionLease | None = None,
    ) -> dict[str, Any]:
        with self.coordinator.admit("query", lease=lease) as admission:
            if admission is None:
                return {"running": True, "saved": 0, "errors": ["A query run is already in progress."]}
            try:
                self.refresh_config()
                config = self.get_config()
                if provider_filter and not self._provider_has_handler(provider_filter):
                    return {"running": False, "saved": 0, "errors": [f"Unknown provider: {provider_filter}"]}
                plan = self._safe_plan_targets(config, config.routes, provider_filter)
                if plan is not None and not plan[0]:
                    return self._finish_no_targets(plan[1], plan[2])
                self._set_summary({"running": True, "saved": 0, "current_stage": ""})
                return await self._query_routes(
                    config.routes,
                    provider_filter=provider_filter,
                    backend_override=backend_override,
                )
            except Exception as exc:
                self._finish_with_setup_error(exc)
                raise

    async def run_route_once(
        self,
        route_key: str,
        provider_filter: str | None = None,
        backend_override: str | None = None,
        *,
        lease: ExecutionLease | None = None,
    ) -> dict[str, Any]:
        with self.coordinator.admit("route_query", lease=lease) as admission:
            if admission is None:
                return {"running": True, "saved": 0, "errors": ["A query run is already in progress."]}
            try:
                self.refresh_config()
                config = self.get_config()
                if provider_filter and not self._provider_has_handler(provider_filter):
                    return {"running": False, "saved": 0, "errors": [f"Unknown provider: {provider_filter}"]}
                route = next((item for item in config.routes if item.route_key == route_key), None)
                if route is None:
                    return {"running": False, "saved": 0, "errors": [f"Route not found: {route_key}"]}
                plan = self._safe_plan_targets(config, [route], provider_filter)
                if plan is not None and not plan[0]:
                    return self._finish_no_targets(plan[1], plan[2])
                self._set_summary({"running": True, "saved": 0, "current_stage": ""})
                return await self._query_routes(
                    [route],
                    provider_filter=provider_filter,
                    backend_override=backend_override,
                )
            except Exception as exc:
                self._finish_with_setup_error(exc)
                raise

    async def run_route_group_once(
        self,
        group_id: str,
        provider_filter: str | None = None,
        backend_override: str | None = None,
        *,
        lease: ExecutionLease | None = None,
    ) -> dict[str, Any]:
        with self.coordinator.admit("route_group_query", lease=lease) as admission:
            if admission is None:
                return {"running": True, "saved": 0, "errors": ["A query run is already in progress."]}
            try:
                self.refresh_config()
                config = self.get_config()
                if provider_filter and not self._provider_has_handler(provider_filter):
                    return {"running": False, "saved": 0, "errors": [f"Unknown provider: {provider_filter}"]}
                routes = [route for route in config.routes if route.group_id == group_id]
                if not routes:
                    return {"running": False, "saved": 0, "errors": [f"Route group not found: {group_id}"]}
                plan = self._safe_plan_targets(config, routes, provider_filter)
                if plan is not None and not plan[0]:
                    return self._finish_no_targets(plan[1], plan[2])
                self._set_summary({"running": True, "saved": 0, "current_stage": ""})
                return await self._query_routes(
                    routes,
                    provider_filter=provider_filter,
                    backend_override=backend_override,
                )
            except Exception as exc:
                self._finish_with_setup_error(exc)
                raise

    def run_once_blocking(
        self,
        provider_filter: str | None = None,
        backend_override: str | None = None,
        *,
        lease: ExecutionLease | None = None,
    ) -> dict[str, Any]:
        return asyncio.run(self.run_once(
            provider_filter=provider_filter,
            backend_override=backend_override,
            lease=lease,
        ))

    def run_route_once_blocking(
        self,
        route_key: str,
        provider_filter: str | None = None,
        backend_override: str | None = None,
        *,
        lease: ExecutionLease | None = None,
    ) -> dict[str, Any]:
        return asyncio.run(
            self.run_route_once(
                route_key=route_key,
                provider_filter=provider_filter,
                backend_override=backend_override,
                lease=lease,
            )
        )

    def run_route_group_once_blocking(
        self,
        group_id: str,
        provider_filter: str | None = None,
        backend_override: str | None = None,
        *,
        lease: ExecutionLease | None = None,
    ) -> dict[str, Any]:
        return asyncio.run(
            self.run_route_group_once(
                group_id=group_id,
                provider_filter=provider_filter,
                backend_override=backend_override,
                lease=lease,
            )
        )

    async def _query_routes(
        self,
        routes: list[RouteQuery],
        provider_filter: str | None = None,
        backend_override: str | None = None,
        *,
        monitor_session: bool = False,
    ) -> dict[str, Any]:
        config = self.get_config()
        saved = 0
        targets, skipped_count, skipped_summary = self._plan_targets(config, routes, provider_filter)
        current_details = dict(self.summary_store.get().get("route_error_details") or {})
        errors: list[str] = errors_from_route_error_details(current_details, [])
        prior_prices: dict[tuple[str, str], float | None] = {}
        prior_currencies: dict[tuple[str, str], str | None] = {}
        prior_quote_scopes: dict[tuple[str, str], tuple[dict[str, Any] | None, str | None]] = {}
        for route, provider_name, _cfg in targets:
            previous = self.repository.latest_snapshot(provider_name, route.route_key)
            same_date = bool(
                previous is not None
                and previous.get("departure_date")
                and consistent_snapshot(previous)
                and matches_travel_dates(previous, route)
            )
            if self.alert_dispatcher is not None:
                prior_prices[(route.route_key, provider_name)] = (
                    float(previous["price"]) if same_date else None
                )
            prior_quote_scopes[(route.route_key, provider_name)] = (
                quote_scope_from_snapshot(previous) if same_date else (None, None)
            )
            prior_currencies[(route.route_key, provider_name)] = (
                (str(previous.get("currency") or "").strip().upper() or None) if same_date else None
            )
        total_targets = len(targets)
        completed_targets = 0
        saved_pairs: list[dict[str, Any]] = []
        recent_successes: list[dict[str, Any]] = []
        recent_failures: list[dict[str, Any]] = []
        started_at = self._now_iso()
        if not monitor_session:
            self._cancel_event.clear()
        cancelled = False
        self._patch_summary(
            running=True,
            cancelled=False,
            saved=0,
            errors=list(errors),
            completed_targets=0,
            total_targets=total_targets,
            current_target=None,
            current_stage="",
            started_at=started_at,
            finished_at=None,
            saved_pairs=[],
            recent_successes=[],
            recent_failures=[],
            skipped_count=skipped_count,
            skipped_summary=skipped_summary,
        )
        CLI_PROVIDERS = {"feizhu"}
        AIRCHINA_PROVIDERS = {"airchina"}
        cli_targets = [target for target in targets if target[1] in CLI_PROVIDERS]
        airchina_targets = [target for target in targets if target[1] in AIRCHINA_PROVIDERS]
        browser_targets = [
            target for target in targets
            if target[1] not in CLI_PROVIDERS and target[1] not in AIRCHINA_PROVIDERS
        ]

        if cli_targets:
            (
                cli_saved,
                cli_completed,
                cli_pairs,
                cli_successes,
                cli_failures,
            ) = await self._query_cli_provider_routes(
                config,
                cli_targets,
                errors,
                total_targets=total_targets,
                completed_offset=completed_targets,
                saved_offset=saved,
                saved_pairs_seed=saved_pairs,
                recent_successes_seed=recent_successes,
                recent_failures_seed=recent_failures,
                prior_quote_scopes=prior_quote_scopes,
                prior_currencies=prior_currencies,
            )
            saved += cli_saved
            completed_targets += cli_completed
            saved_pairs.extend(cli_pairs)
            recent_successes = (recent_successes + cli_successes)[-8:]
            recent_failures = (recent_failures + cli_failures)[-8:]
            self._sync_errors_list(errors)

        if browser_targets and not self._cancel_event.is_set():
            try:
                credentials = self._credentials_for_targets(browser_targets)
                automation_context = self.automation_factory(config, credentials)
                if backend_override and hasattr(automation_context, "backend_override"):
                    automation_context.backend_override = backend_override
                async with automation_context as automation:
                    for route, provider_name, provider_cfg in browser_targets:
                        if self._cancel_event.is_set():
                            cancelled = True
                            break
                        self._patch_summary(
                            running=True,
                            current_target=self._target_payload(route, provider_name),
                            completed_targets=completed_targets,
                            total_targets=total_targets,
                            saved=saved,
                            saved_pairs=list(saved_pairs),
                            recent_successes=list(recent_successes),
                            recent_failures=list(recent_failures),
                        )
                        try:
                            timeout_seconds = self._provider_query_timeout_seconds(
                                config,
                                provider_cfg,
                                backend_override=backend_override,
                            )
                            result = await self._await_with_cancel(
                                automation.query_provider(provider_name, route),
                                timeout_seconds=timeout_seconds,
                            )
                            prior_terms, prior_kind = prior_quote_scopes.get(
                                (route.route_key, provider_name), (None, None),
                            )
                            self._insert_snapshot(route, result)
                            self._clear_route_error(provider_name, route.route_key)
                            saved += 1
                            browser_raw = decode_raw_payload(getattr(result, "raw_payload", None))
                            browser_terms = browser_raw.get("quote_terms")
                            browser_kind = browser_raw.get("price_kind")
                            saved_pair = {
                                "provider": provider_name,
                                "route_key": route.route_key,
                                "price": result.price,
                                "currency": getattr(result, "currency", None),
                                "observed_at": result.observed_at,
                                "quote_terms": browser_terms if isinstance(browser_terms, dict) else None,
                                "price_kind": browser_kind if isinstance(browser_kind, str) else None,
                                "prior_quote_terms": prior_terms,
                                "prior_price_kind": prior_kind,
                                "prior_currency": prior_currencies.get((route.route_key, provider_name)),
                            }
                            saved_pairs.append(saved_pair)
                            recent_successes.append(
                                {
                                    "provider": provider_name,
                                    "route_key": route.route_key,
                                    "route_display": getattr(route, "display_label", route.route_key),
                                    "price": result.price,
                                    "currency": getattr(result, "currency", None) or config.default_currency,
                                    "observed_at": result.observed_at,
                                    "quote_terms": browser_terms if isinstance(browser_terms, dict) else None,
                                    "price_kind": browser_kind if isinstance(browser_kind, str) else None,
                                }
                            )
                            recent_successes[:] = recent_successes[-8:]
                            logging.info(
                                "saved snapshot provider=%s route=%s price=%s",
                                provider_name,
                                route.route_key,
                                result.price,
                            )
                        except _RunCancelled:
                            break
                        except asyncio.TimeoutError:
                            reason = f"query timed out after {timeout_seconds:.1f}s"
                            self._record_route_error(
                                provider_name, route.route_key, reason,
                                error_kind="timeout", recovery_mode="retry_once",
                            )
                            self._sync_errors_list(errors)
                            recent_failures.append(
                                {
                                    "provider": provider_name,
                                    "route_key": route.route_key,
                                    "route_display": getattr(route, "display_label", route.route_key),
                                    "error": "query timed out",
                                }
                            )
                            recent_failures[:] = recent_failures[-8:]
                            logging.error("%s", errors[-1] if errors else reason)
                        except Exception as exc:
                            safe_error = sanitize_sensitive_text(exc)
                            self._record_route_error(
                                provider_name, route.route_key, safe_error,
                                error_kind="other", recovery_mode="retry_once",
                            )
                            self._sync_errors_list(errors)
                            recent_failures.append(
                                {
                                    "provider": provider_name,
                                    "route_key": route.route_key,
                                    "route_display": getattr(route, "display_label", route.route_key),
                                    "error": safe_error,
                                }
                            )
                            recent_failures[:] = recent_failures[-8:]
                            logging.error("provider=%s route=%s failed: %s", provider_name, route.route_key, safe_error)
                        completed_targets += 1
                        self._patch_summary(
                            running=True,
                            current_target=self._target_payload(route, provider_name),
                            completed_targets=completed_targets,
                            total_targets=total_targets,
                            saved=saved,
                            saved_pairs=list(saved_pairs),
                            recent_successes=list(recent_successes),
                            recent_failures=list(recent_failures),
                        )
            except Exception as exc:
                target = provider_filter or "browser providers"
                safe_error = sanitize_sensitive_text(exc)
                message = f"provider={target} failed before querying routes: {safe_error}"
                self._append_non_route_error(message)
                self._sync_errors_list(errors)
                recent_failures.append(
                    {"provider": target, "route_key": "", "route_display": target, "error": safe_error}
                )
                logging.error(message)

        if airchina_targets and not self._cancel_event.is_set():
            (
                ac_saved,
                ac_completed,
                ac_pairs,
                ac_successes,
                ac_failures,
            ) = await self._query_airchina_provider_routes(
                config,
                airchina_targets,
                errors,
                total_targets=total_targets,
                completed_offset=completed_targets,
                saved_offset=saved,
                saved_pairs_seed=saved_pairs,
                recent_successes_seed=recent_successes,
                recent_failures_seed=recent_failures,
                prior_quote_scopes=prior_quote_scopes,
                prior_currencies=prior_currencies,
                monitor_session=monitor_session,
            )
            saved += ac_saved
            completed_targets += ac_completed
            saved_pairs.extend(ac_pairs)
            recent_successes = (recent_successes + ac_successes)[-8:]
            recent_failures = (recent_failures + ac_failures)[-8:]
            self._sync_errors_list(errors)

        if self._cancel_event.is_set():
            cancelled = True
        self._cancel_event.clear()
        current_store = self.summary_store.get()
        final_details = dict(current_store.get("route_error_details") or {})
        final_errors = errors_from_route_error_details(final_details, current_store.get("errors"))
        summary = {
            "running": False,
            "cancelled": cancelled,
            "saved": saved,
            "errors": final_errors,
            "route_error_details": final_details,
            "completed_targets": completed_targets,
            "total_targets": total_targets,
            "current_target": None,
            "current_stage": "",
            "skipped_count": skipped_count,
            "skipped_summary": skipped_summary,
            "started_at": started_at,
            "finished_at": self._now_iso(),
            "saved_pairs": saved_pairs,
            "recent_successes": recent_successes,
            "recent_failures": recent_failures,
        }
        self._set_summary(summary)
        if self.alert_dispatcher is not None and saved:
            try:
                await asyncio.to_thread(self.alert_dispatcher, routes, summary, prior_prices)
            except Exception:
                logging.warning("price alert dispatch failed", exc_info=True)
        return summary

    def _iter_query_targets(
        self,
        config: AppConfig,
        routes: list[RouteQuery],
        *,
        provider_filter: str | None = None,
    ):
        current_day = self._today_for_config(config)
        providers_map = getattr(config, "providers", None) or {}
        for route in routes:
            if self._route_is_expired(route, today=current_day):
                logging.info("skipping expired route=%s", getattr(route, "route_key", ""))
                continue
            providers = getattr(route, "providers", None) or list(providers_map.keys())
            for provider_name in providers:
                provider_cfg = providers_map.get(provider_name)
                if not provider_cfg or not provider_cfg.enabled:
                    continue
                if not self._provider_has_handler(provider_name):
                    logging.info("skipping provider without handler: %s", provider_name)
                    continue
                if provider_filter and provider_name != provider_filter:
                    continue
                yield route, provider_name, provider_cfg

    def _plan_targets(
        self,
        config: AppConfig,
        routes: list[RouteQuery],
        provider_filter: str | None = None,
    ) -> tuple[list[tuple[RouteQuery, str, Any]], int, str]:
        targets = list(self._iter_query_targets(config, routes, provider_filter=provider_filter))
        current_day = self._today_for_config(config)
        providers_map = getattr(config, "providers", None) or {}
        expired_count = 0
        disabled_count = 0
        for route in routes:
            providers = getattr(route, "providers", None) or list(providers_map.keys())
            route_expired = self._route_is_expired(route, today=current_day)
            for provider_name in providers:
                if provider_filter and provider_name != provider_filter:
                    continue
                if route_expired:
                    expired_count += 1
                    continue
                provider_cfg = providers_map.get(provider_name)
                if provider_cfg is not None and not getattr(provider_cfg, "enabled", True):
                    disabled_count += 1
        skipped_count = expired_count + disabled_count
        skipped_summary = (
            f"跳过 {skipped_count} 个目标（航线过期 {expired_count} 个、平台停用 {disabled_count} 个）"
            if skipped_count else ""
        )
        return targets, skipped_count, skipped_summary

    def _safe_plan_targets(
        self,
        config: AppConfig,
        routes: list[RouteQuery],
        provider_filter: str | None,
    ):
        if not isinstance(getattr(config, "providers", None), dict):
            return None
        try:
            return self._plan_targets(config, routes, provider_filter)
        except Exception:
            return None

    def _finish_no_targets(self, skipped_count: int, skipped_summary: str) -> dict[str, Any]:
        current = self.summary_store.get()
        details = dict(current.get("route_error_details") or {})
        err_lines = errors_from_route_error_details(details, None)
        now = self._now_iso()
        summary = {
            "running": False,
            "cancelled": False,
            "started": False,
            "saved": 0,
            "errors": err_lines,
            "route_error_details": details,
            "completed_targets": 0,
            "total_targets": 0,
            "current_target": None,
            "current_stage": "",
            "skipped_count": skipped_count,
            "skipped_summary": skipped_summary,
            "started_at": now,
            "finished_at": now,
            "saved_pairs": [],
            "recent_successes": [],
            "recent_failures": [],
            "message": "没有可查询的目标：航线已过期或平台已停用",
        }
        self._set_summary(summary)
        return summary

    def _insert_snapshot(self, route: RouteQuery, result: Any) -> None:
        raw_payload = sanitize_payload_urls(dict(result.raw_payload or {}))
        snapshot = PriceSnapshot(
            provider=result.provider,
            route_key=route.route_key,
            origin=route.origin,
            destination=route.destination,
            departure_date=route.departure_date,
            return_date=route.return_date,
            cabin=route.cabin,
            passengers=route.passengers,
            currency=result.currency,
            price=result.price,
            observed_at=result.observed_at,
            scraped_at=self.repository.now_iso(),
            notes=list(result.notes or []),
            raw_payload=raw_payload,
            parser=raw_payload.get("parser"),
            parser_confidence=raw_payload.get("parser_confidence"),
            detail_quality=raw_payload.get("detail_quality"),
            detail_source=raw_payload.get("detail_source"),
            browser_backend=raw_payload.get("browser_backend"),
        )
        self.repository.insert_snapshot(snapshot)

    def _credentials_for_targets(self, targets: list[tuple[RouteQuery, str, Any]]) -> dict[str, dict[str, str]]:
        if any(
            (definition := provider_definition(provider_name)) is not None
            and definition.requires_credentials
            for _route, provider_name, _provider_cfg in targets
        ):
            return self.config_manager.load_credentials(allow_missing=True)
        loader = getattr(self.config_manager, "load_environment_credentials", None)
        return loader() if callable(loader) else {}

    def _finish_with_setup_error(self, exc: Exception) -> dict[str, Any]:
        if isinstance(exc, (FileNotFoundError, RuntimeError, ValueError)):
            detail = str(exc)
        else:
            detail = type(exc).__name__
        detail = sanitize_sensitive_text(detail).strip()[:1000]
        message = f"Query setup failed: {detail or type(exc).__name__}"
        previous = self.summary_store.get()
        details = dict(previous.get("route_error_details") or {})
        summary = {
            "running": False,
            "saved": int(previous.get("saved", 0) or 0),
            "errors": [message, *errors_from_route_error_details(details, None)],
            "route_error_details": details,
            "completed_targets": int(previous.get("completed_targets", 0) or 0),
            "total_targets": int(previous.get("total_targets", 0) or 0),
            "current_target": None,
            "current_stage": "",
            "skipped_count": int(previous.get("skipped_count", 0) or 0),
            "skipped_summary": str(previous.get("skipped_summary") or ""),
            "started_at": previous.get("started_at") or self._now_iso(),
            "finished_at": self._now_iso(),
            "saved_pairs": list(previous.get("saved_pairs") or []),
            "recent_successes": list(previous.get("recent_successes") or []),
            "recent_failures": [
                *(list(previous.get("recent_failures") or [])),
                {"provider": "setup", "route_key": "", "route_display": "setup", "error": detail},
            ][-8:],
        }
        logging.error("query setup failed: %s", detail or type(exc).__name__)
        self._set_summary(summary)
        return summary

    def _patch_summary(self, **fields: Any) -> dict[str, Any]:
        updater = getattr(self.summary_store, "update", None)
        if callable(updater):
            snapshot = updater(**fields)
        else:
            with self._summary_fallback_lock:
                merged = {**self.summary_store.get(), **fields}
                snapshot = self.summary_store.set(merged)
        self.last_run_summary = snapshot
        if self.update_summary:
            self.update_summary(self.last_run_summary)
        return snapshot

    def _record_route_error(
        self,
        provider: str,
        route_key: str,
        message: str,
        *,
        error_kind: str = "other",
        recovery_mode: str = "retry_once",
        retry_after_seconds: int = 0,
        observed_at: str | None = None,
    ) -> None:
        entry = {
            "message": str(message or "查询失败"),
            "error_kind": error_kind if error_kind in ROUTE_ERROR_KINDS else "other",
            "recovery_mode": recovery_mode if recovery_mode in ROUTE_RECOVERY_MODES else "retry_once",
            "retry_after_seconds": max(0, int(retry_after_seconds or 0)),
            "observed_at": str(observed_at or self._now_iso()),
        }
        key = route_error_key(provider, route_key)
        with self._route_error_lock:
            current = self.summary_store.get()
            details = dict(current.get("route_error_details") or {})
            details[key] = entry
            errors = errors_from_route_error_details(details, current.get("errors"))
            self._patch_summary(route_error_details=details, errors=errors)

    def _clear_route_error(self, provider: str, route_key: str) -> None:
        key = route_error_key(provider, route_key)
        with self._route_error_lock:
            current = self.summary_store.get()
            details = dict(current.get("route_error_details") or {})
            changed = key in details
            details.pop(key, None)
            errors = errors_from_route_error_details(details, current.get("errors"))
            if changed or errors != list(current.get("errors") or []):
                self._patch_summary(route_error_details=details, errors=errors)

    def _append_non_route_error(self, message: str) -> None:
        with self._route_error_lock:
            current = self.summary_store.get()
            errors = list(current.get("errors") or [])
            if message not in errors:
                errors.append(message)
            self._patch_summary(errors=errors)

    def _sync_errors_list(self, errors: list[str]) -> None:
        errors[:] = list(self.summary_store.get().get("errors") or [])

    def _set_summary(self, summary: dict[str, Any]) -> None:
        payload = dict(summary)
        if "route_error_details" not in payload:
            current = self.summary_store.get()
            details = dict(current.get("route_error_details") or {})
            payload["route_error_details"] = details
            if "errors" not in payload:
                payload["errors"] = errors_from_route_error_details(details, None)
        self.last_run_summary = self.summary_store.set(payload)
        if self.update_summary:
            self.update_summary(self.last_run_summary)

    @staticmethod
    def _target_payload(route: RouteQuery, provider_name: str) -> dict[str, Any]:
        return {
            "provider": provider_name,
            "route_key": route.route_key,
            "route_display": getattr(route, "display_label", route.route_key),
            "route_type": getattr(route, "route_type", "one_way"),
        }

    def _provider_query_timeout_seconds(
        self,
        config: AppConfig,
        provider_cfg: Any,
        *,
        backend_override: str | None = None,
    ) -> float:
        if self.provider_query_timeout_seconds is not None:
            return self.provider_query_timeout_seconds
        timeout_ms = float(getattr(provider_cfg, "timeout_ms", 0) or 0)
        if timeout_ms <= 0:
            return self.DEFAULT_PROVIDER_QUERY_TIMEOUT_SECONDS
        backend_count = self._provider_backend_count(config, provider_cfg, backend_override=backend_override)
        per_backend_seconds = (timeout_ms / 1000.0) * 3
        cooldown_budget_seconds = 60 * max(0, backend_count - 1)
        return max(
            self.DEFAULT_PROVIDER_QUERY_TIMEOUT_SECONDS,
            per_backend_seconds * backend_count + cooldown_budget_seconds,
        )

    @staticmethod
    def _provider_backend_count(
        config: AppConfig,
        provider_cfg: Any,
        *,
        backend_override: str | None = None,
    ) -> int:
        if backend_override:
            return 1
        names = []
        provider_backend = getattr(provider_cfg, "browser_backend", None)
        if provider_backend:
            names.append(provider_backend)
        names.extend(getattr(provider_cfg, "browser_backend_fallbacks", None) or [])
        names.extend([
            getattr(config, "browser_backend", ""),
            *list(getattr(config, "browser_backend_fallbacks", []) or []),
        ])
        normalized = []
        for name in names:
            text = str(name or "").strip().lower()
            if text and text not in normalized:
                normalized.append(text)
        return max(1, len(normalized))

    @staticmethod
    def _default_automation_factory(config: AppConfig, credentials: dict[str, dict[str, str]]) -> Any:
        from browser.browser_automation import BrowserAutomation

        return BrowserAutomation(config, credentials)

    @staticmethod
    def _provider_has_handler(provider_name: str) -> bool:
        definition = provider_definition(provider_name)
        return bool(definition and definition.has_handler)

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    @staticmethod
    def _today_for_config(config: AppConfig | None) -> date:
        return _today_for_config(config)

    @staticmethod
    def _route_is_expired(route: RouteQuery, *, today: date | None = None) -> bool:
        return _route_is_expired(route, today=today)

    @staticmethod
    def _route_completion_date(route: RouteQuery) -> date | None:
        return _route_completion_date(route)

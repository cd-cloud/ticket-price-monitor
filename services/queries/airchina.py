from __future__ import annotations

import asyncio
import logging
from typing import Any

from domain.models import AppConfig, RouteQuery
from domain.sanitization import sanitize_sensitive_text
from services.queries.common import ProviderSnapshotResult, _RunCancelled, _route_is_expired


class AirChinaQueryMixin:
    async def inspect_airchina_experiment(
        self, route, *, flight_no, progress, manual_handler, cancel_event,
        timeout_seconds=240, auto_confirm_notices=False, notice_callback=None, diagnostic_callback=None,
        entry_mode="direct", entry_callback=None,
        session_mode="fresh", session_pool=None, session_callback=None,
        network_callback=None,
        reference_cache=None,
    ):
        """Experimental task manager owns the shared run_lock.

        Reuse browser/session infrastructure, but not production snapshot writes,
        credential loading, backend query retries or generic price extraction.
        One deadline includes startup, manual pauses and collection.
        """
        from dataclasses import replace
        from browser.provider_runtime import ProviderRuntime
        from providers import airchina

        airchina.validate_inspection(route, flight_no=flight_no)
        airchina.validate_entry(route, entry_mode)
        if session_mode not in ("fresh", "reuse", "persistent") or (
            session_mode in {"reuse", "persistent"} and session_pool is None
        ):
            raise ValueError("会话复用需要国航实验的专用浏览器服务。")
        if entry_mode == "results" and (session_mode != "reuse" or manual_handler is not None):
            raise ValueError("结果页续查仅支持短时复用、遇阻即停。")
        self.refresh_config()
        config = replace(
            self.get_config(),
            headless=False,
            browser_backend="chrome",
            browser_backend_fallbacks=[],
        )
        provider = config.providers.get("airchina")
        if provider is None:
            raise ValueError("配置中缺少 airchina；请参考示例配置。")
        gate = self.airchina_query_gate()
        from browser.browser_environment import environment_key
        key = gate.key(route, flight_no=flight_no, entry_mode=entry_mode,
                       session_mode=session_mode, manual=manual_handler is not None,
                       notices=auto_confirm_notices, environment=environment_key(provider))
        rate_limited = asyncio.Event()

        def on_rate_limit(seconds):
            gate.pause("rate_limited", retry_after=seconds)
            rate_limited.set()

        async def execute():
            from providers.airchina.network_diagnostics import NetworkDiagnostics
            audit = NetworkDiagnostics(
                network_callback, rate_limit_callback=on_rate_limit,
            )
            outcome = "error"

            def tracked_progress(stage):
                audit.mark(stage)
                progress(stage)

            def tracked_entry(evidence):
                audit.mark(evidence.get("stage"))
                if entry_callback:
                    entry_callback(evidence)

            async def tracked_manual(state):
                if state in {"needs_verification", "blocked"}:
                    gate.pause(state)
                audit.mark("waiting_user")
                await manual_handler(state)
                audit.mark("result_page")

            async def inspect(automation, page, context):
                nonlocal outcome
                audit.set_environment(automation, context)
                audit.attach(page)
                try:
                    report = await airchina.inspect(
                        ProviderRuntime(automation), provider, route, page,
                        flight_no=flight_no, progress=tracked_progress,
                        manual_handler=tracked_manual if manual_handler else None,
                        auto_confirm_notices=auto_confirm_notices, notice_callback=notice_callback,
                        diagnostic_callback=diagnostic_callback,
                        entry_mode=entry_mode, entry_callback=tracked_entry,
                        access_callback=gate.pause,
                    )
                    outcome = report["state"]
                    return report
                finally:
                    # Browser shutdown aborts outstanding resources. Do not
                    # misreport these cleanup effects as query network failures.
                    audit.detach()
                    await audit.finish_rate_limits()

            try:
                tracked_progress("starting_browser")
                if session_pool is not None:
                    async with session_pool.lease(
                        config, provider, self.automation_factory, mode=session_mode, callback=session_callback,
                        **({"require_existing": True} if entry_mode == "results" else {}),
                    ) as lease:
                        report = await inspect(lease.automation, lease.page, lease.context)
                        reference_observed = report["state"] in {
                            "reference_fares_observed", "fare_products_observed",
                        }
                        verification_cleared = bool(
                            report.get("verification_cleared")
                            or (report.get("entry_evidence") or {}).get("verification_cleared")
                        )
                        safe_inconclusive = report["state"] == "query_page_unverified"
                        lease.keep = not cancel_event.is_set() and (
                            reference_observed
                            or verification_cleared and safe_inconclusive
                            or session_mode == "persistent" and safe_inconclusive
                        )
                        if reference_observed:
                            lease.retention_reason = "reference_validated"
                        elif verification_cleared and safe_inconclusive:
                            lease.retention_reason = "manual_verification_cleared"
                        elif lease.keep:
                            lease.retention_reason = "access_validated"
                        return report
                async with self.automation_factory(config, {}) as automation:
                    page, context = await automation._new_page(provider)
                    try:
                        return await inspect(automation, page, context)
                    finally:
                        await automation._close_context_quietly(context)
            except asyncio.CancelledError:
                outcome = "cancelled"
                raise
            except Exception:
                outcome = "error"
                raise
            finally:
                audit.close(outcome)

        async def watch_cancel(task):
            while not cancel_event.is_set() and not rate_limited.is_set():
                await asyncio.sleep(.1)
            task.cancel()

        async with asyncio.timeout(timeout_seconds):
            task = asyncio.create_task(gate.run(
                key, execute, cancel_event=cancel_event, progress=progress,
                # Explicit experiment controls must actually exercise a browser:
                # never turn "fresh" or same-document requery into a cache read.
                cache_allowed=entry_mode != "results" and (
                    session_mode != "fresh" if reference_cache is None else reference_cache is True),
            ))
            watcher = asyncio.create_task(watch_cancel(task))
            try:
                if cancel_event.is_set():
                    task.cancel()
                try:
                    return await task
                except asyncio.CancelledError:
                    if rate_limited.is_set() and not cancel_event.is_set():
                        return gate.paused_report(gate.status())
                    raise
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)

    def airchina_query_gate(self):
        from experiments.airchina_query_gate import AirChinaQueryGate
        # Shared by independent CLI/UI processes using the same runtime folder.
        return AirChinaQueryGate(self.get_config().runtime_dir)

    async def _query_airchina_provider_routes(
        self,
        config: AppConfig,
        targets: list[tuple[RouteQuery, str, Any]],
        errors: list[str],
        *,
        total_targets: int,
        completed_offset: int = 0,
        saved_offset: int = 0,
        saved_pairs_seed: list[dict[str, Any]] | None = None,
        recent_successes_seed: list[dict[str, Any]] | None = None,
        recent_failures_seed: list[dict[str, Any]] | None = None,
    ) -> tuple[int, int, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        from providers import airchina

        saved = 0
        completed_targets = 0
        saved_pairs: list[dict[str, Any]] = []
        recent_successes: list[dict[str, Any]] = []
        recent_failures: list[dict[str, Any]] = []

        for route, provider_name, provider_cfg in targets:
            if self._cancel_event.is_set():
                break
            self._set_summary(
                {
                    **self.last_run_summary,
                    "running": True,
                    "current_target": self._target_payload(route, provider_name),
                    "completed_targets": completed_offset + completed_targets,
                    "total_targets": total_targets,
                    "saved": saved_offset + saved,
                    "errors": list(errors),
                    "saved_pairs": [*(saved_pairs_seed or []), *saved_pairs],
                    "recent_successes": ([*(recent_successes_seed or []), *recent_successes])[-8:],
                    "recent_failures": ([*(recent_failures_seed or []), *recent_failures])[-8:],
                }
            )
            try:
                timeout_seconds = max(
                    120.0,
                    min(240.0, self._provider_query_timeout_seconds(config, provider_cfg, backend_override="chrome")),
                )
                release_session = self.airchina_session_release or self.before_airchina_fresh_query
                if callable(release_session):
                    await asyncio.to_thread(release_session)
                report = await self.inspect_airchina_experiment(
                    route,
                    flight_no=None,
                    progress=lambda _stage: None,
                    manual_handler=None,
                    cancel_event=self._cancel_event,
                    timeout_seconds=timeout_seconds,
                    auto_confirm_notices=True,
                    entry_mode="form",
                    session_mode="fresh",
                    reference_cache=True,
                )
                outcome = airchina.outcome_from_inspection_report(route, report)
                raw_payload = dict(outcome.extra_payload)
                raw_payload.setdefault("search_url", outcome.final_url)
                raw_payload.setdefault("final_url", outcome.final_url)
                raw_payload.setdefault("title", outcome.title)
                raw_payload.setdefault("browser_backend", "chrome")
                raw_payload.setdefault(
                    "best_offer",
                    {
                        "price": outcome.price,
                        "departure_time": outcome.departure_time,
                        "row_text": outcome.row_text,
                    },
                )
                raw_payload.setdefault("flight_details", outcome.flight_details)
                snapshot_result = ProviderSnapshotResult(
                    provider=provider_name,
                    price=outcome.price,
                    currency="CNY",
                    observed_at=self.repository.now_iso(),
                    notes=[outcome.title] if outcome.title else [],
                    raw_payload=raw_payload,
                )
                self._insert_snapshot(route, snapshot_result)
                saved += 1
                saved_pair = {
                    "provider": provider_name,
                    "route_key": route.route_key,
                    "price": outcome.price,
                    "observed_at": snapshot_result.observed_at,
                }
                saved_pairs.append(saved_pair)
                recent_successes.append(
                    {
                        "provider": provider_name,
                        "route_key": route.route_key,
                        "route_display": getattr(route, "display_label", route.route_key),
                        "price": outcome.price,
                        "currency": "CNY",
                        "observed_at": snapshot_result.observed_at,
                    }
                )
                recent_successes[:] = recent_successes[-8:]
                logging.info(
                    "saved Air China snapshot route=%s price=%s (tax_excluded)",
                    route.route_key,
                    outcome.price,
                )
            except asyncio.CancelledError:
                if self._cancel_event.is_set():
                    break
                raise
            except asyncio.TimeoutError:
                message = f"provider={provider_name} route={route.route_key} failed: 国航查询超时"
                errors.append(message)
                recent_failures.append(
                    {
                        "provider": provider_name,
                        "route_key": route.route_key,
                        "route_display": getattr(route, "display_label", route.route_key),
                        "error": "国航查询超时",
                    }
                )
                recent_failures[:] = recent_failures[-8:]
                logging.error(message)
            except Exception as exc:
                safe_error = sanitize_sensitive_text(exc)
                message = f"provider={provider_name} route={route.route_key} failed: {safe_error}"
                errors.append(message)
                recent_failures.append(
                    {
                        "provider": provider_name,
                        "route_key": route.route_key,
                        "route_display": getattr(route, "display_label", route.route_key),
                        "error": safe_error,
                    }
                )
                recent_failures[:] = recent_failures[-8:]
                logging.error(message)
            completed_targets += 1
            self._set_summary(
                {
                    **self.last_run_summary,
                    "running": True,
                    "current_target": self._target_payload(route, provider_name),
                    "completed_targets": completed_offset + completed_targets,
                    "total_targets": total_targets,
                    "saved": saved_offset + saved,
                    "errors": list(errors),
                    "saved_pairs": [*(saved_pairs_seed or []), *saved_pairs],
                    "recent_successes": ([*(recent_successes_seed or []), *recent_successes])[-8:],
                    "recent_failures": ([*(recent_failures_seed or []), *recent_failures])[-8:],
                }
            )
        return saved, completed_targets, saved_pairs, recent_successes, recent_failures


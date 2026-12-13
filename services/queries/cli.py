from __future__ import annotations

import asyncio
import importlib
import logging
from typing import Any

from domain.models import AppConfig, RouteQuery
from domain.sanitization import sanitize_sensitive_text
from services.queries.common import CliProviderRuntime, ProviderSnapshotResult, _RunCancelled, _route_is_expired


class CliQueryMixin:
    async def _query_cli_provider_routes(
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
        saved = 0
        completed_targets = 0
        saved_pairs: list[dict[str, Any]] = []
        recent_successes: list[dict[str, Any]] = []
        recent_failures: list[dict[str, Any]] = []
        runtime = CliProviderRuntime()
        modules: dict[str, Any] = {}
        for route, provider_name, provider_cfg in targets:
            if self._cancel_event.is_set():
                break
            provider_module = modules.get(provider_name)
            if provider_module is None:
                provider_module = importlib.import_module(f"providers.{provider_name}")
                modules[provider_name] = provider_module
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
                timeout_seconds = self._provider_query_timeout_seconds(config, provider_cfg)
                result = await self._await_with_cancel(
                    provider_module.query(runtime, provider_cfg, route, None, []),
                    timeout_seconds=timeout_seconds,
                )
                raw_payload = dict(result.extra_payload)
                raw_payload.setdefault("final_url", result.final_url)
                raw_payload.setdefault("title", result.title)
                raw_payload.setdefault("departure_time", result.departure_time)
                raw_payload.setdefault("row_text", result.row_text)
                raw_payload.setdefault("flight_details", result.flight_details)
                snapshot_result = ProviderSnapshotResult(
                    provider=provider_name,
                    price=result.price,
                    currency=config.default_currency,
                    observed_at=self.repository.now_iso(),
                    notes=[result.title] if result.title else [],
                    raw_payload=raw_payload,
                )
                self._insert_snapshot(route, snapshot_result)
                saved += 1
                saved_pair = {
                    "provider": provider_name,
                    "route_key": route.route_key,
                    "price": result.price,
                    "observed_at": snapshot_result.observed_at,
                }
                saved_pairs.append(saved_pair)
                recent_successes.append(
                    {
                        "provider": provider_name,
                        "route_key": route.route_key,
                        "route_display": getattr(route, "display_label", route.route_key),
                        "price": result.price,
                        "currency": config.default_currency,
                        "observed_at": snapshot_result.observed_at,
                    }
                )
                recent_successes[:] = recent_successes[-8:]
                logging.info(
                    "saved CLI snapshot provider=%s route=%s price=%s",
                    provider_name,
                    route.route_key,
                    result.price,
                )
            except _RunCancelled:
                break
            except asyncio.TimeoutError:
                message = (
                    f"provider={provider_name} route={route.route_key} failed: "
                    f"query timed out after {timeout_seconds:.1f}s"
                )
                errors.append(message)
                recent_failures.append(
                    {
                        "provider": provider_name,
                        "route_key": route.route_key,
                        "route_display": getattr(route, "display_label", route.route_key),
                        "error": "query timed out",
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


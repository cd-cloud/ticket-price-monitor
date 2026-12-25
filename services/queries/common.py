from __future__ import annotations

import asyncio
import json
import random
import re
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from domain.models import AppConfig, RouteQuery


class CliProviderRuntime:
    async def throttle(self, provider_cfg: Any) -> None:
        delay = random.uniform(
            float(getattr(provider_cfg, "min_delay_seconds", 0) or 0),
            float(getattr(provider_cfg, "max_delay_seconds", 0) or 0),
        )
        if delay > 0:
            await asyncio.sleep(delay)


class ProviderSnapshotResult:
    def __init__(
        self,
        *,
        provider: str,
        price: float,
        currency: str,
        observed_at: str,
        notes: list[str],
        raw_payload: dict[str, Any],
    ) -> None:
        self.provider = provider
        self.price = price
        self.currency = currency
        self.observed_at = observed_at
        self.notes = notes
        self.raw_payload = raw_payload


class _RunCancelled(Exception):
    """Raised when the user cancels an in-flight provider query."""


def decode_raw_payload(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return dict(decoded) if isinstance(decoded, dict) else {}
    return {}


def quote_scope_from_snapshot(snapshot: dict[str, Any] | None) -> tuple[dict[str, Any] | None, str | None]:
    if not snapshot:
        return None, None
    raw = decode_raw_payload(snapshot.get("raw_payload"))
    terms = raw.get("quote_terms")
    kind = raw.get("price_kind")
    return (
        dict(terms) if isinstance(terms, dict) else None,
        kind if isinstance(kind, str) and kind else None,
    )


def resolve_prior_quote_scope(
    repository: Any,
    provider_name: str,
    route_key: str,
    prior_scopes: dict[tuple[str, str], tuple[dict[str, Any] | None, str | None]] | None,
) -> tuple[dict[str, Any] | None, str | None]:
    key = (route_key, provider_name)
    if prior_scopes is not None and key in prior_scopes:
        return prior_scopes[key]
    return quote_scope_from_snapshot(repository.latest_snapshot(provider_name, route_key))


ROUTE_ERROR_LINE_PATTERN = re.compile(r"^provider=([^ ]+) route=([^ ]+) failed: (.+)$")


def route_error_key(provider: str, route_key: str) -> str:
    return f"{provider}::{route_key}"


def route_error_line(provider: str, route_key: str, message: str) -> str:
    return f"provider={provider} route={route_key} failed: {message}"


def errors_from_route_error_details(details: dict | None, existing_errors: list | None = None) -> list[str]:
    lines: list[str] = []
    for key, entry in (details or {}).items():
        if not isinstance(entry, dict) or not entry.get("message"):
            continue
        provider, sep, route_key = str(key).partition("::")
        if not sep or not provider or not route_key:
            continue
        lines.append(route_error_line(provider, route_key, str(entry["message"])))
    for item in existing_errors or []:
        text = str(item)
        if not ROUTE_ERROR_LINE_PATTERN.match(text) and text not in lines:
            lines.append(text)
    return lines




def _today_for_config(config: AppConfig | None) -> date:
    tz_name = str(getattr(config, "timezone", "") or "Asia/Shanghai")
    try:
        return datetime.now(ZoneInfo(tz_name)).date()
    except Exception:
        return date.today()

@staticmethod
def _route_is_expired(route: RouteQuery, *, today: date | None = None) -> bool:
    completion = _route_completion_date(route)
    return bool(completion and completion < (today or date.today()))

@staticmethod
def _route_completion_date(route: RouteQuery) -> date | None:
    candidates: list[str] = []
    return_date = getattr(route, "return_date", None)
    segments = getattr(route, "segments", None)
    departure_date = getattr(route, "departure_date", None)
    if return_date:
        candidates.append(return_date)
    if segments:
        candidates.extend(segment.departure_date for segment in segments)
    if departure_date:
        candidates.append(departure_date)
    parsed: list[date] = []
    for value in candidates:
        try:
            parsed.append(datetime.strptime(value, "%Y-%m-%d").date())
        except ValueError:
            continue
    return max(parsed) if parsed else None
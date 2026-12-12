from __future__ import annotations

import asyncio
import random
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
    if route.return_date:
        candidates.append(route.return_date)
    if route.segments:
        candidates.extend(segment.departure_date for segment in route.segments)
    candidates.append(route.departure_date)
    parsed: list[date] = []
    for value in candidates:
        try:
            parsed.append(datetime.strptime(value, "%Y-%m-%d").date())
        except ValueError:
            continue
    return max(parsed) if parsed else None
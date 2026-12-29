"""Core route and configuration dataclasses with no upper-layer dependencies."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from domain.browser_environment import BrowserEnvironment


@dataclass(slots=True)
class RouteSegment:
    origin: str
    destination: str
    departure_date: str

    @property
    def segment_key(self) -> str:
        return f"{self.origin.upper()}-{self.destination.upper()}-{self.departure_date}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin": self.origin,
            "destination": self.destination,
            "departure_date": self.departure_date,
        }


@dataclass(slots=True)
class RouteQuery:
    origin: str
    destination: str
    departure_date: str
    return_date: str | None = None
    route_type: str = "one_way"
    cabin: str = "economy"
    transfer_policy: str = "any"
    passengers: int = 1
    providers: list[str] | None = None
    preferred_airlines: list[str] | None = None
    segments: list[RouteSegment] | None = None
    auto_query_enabled: bool = False
    auto_query_interval_hours: int = 12
    auto_query_next_run_at: str | None = None
    group_id: str | None = None
    group_label: str | None = None
    target_price: float | None = None
    target_currency: str = "CNY"
    allow_legacy_route_key: bool = True

    @property
    def route_key(self) -> str:
        airlines = sorted({str(code).strip().upper() for code in (self.preferred_airlines or []) if str(code).strip()})
        airline_suffix = [",".join(airlines)] if airlines else []
        if self.is_multi_city:
            segment_part = "^".join(segment.segment_key for segment in self.segments or [])
            return "|".join(
                [
                    "multi_city",
                    segment_part,
                    self.cabin.lower(),
                    self.transfer_policy.lower(),
                    str(self.passengers),
                    *airline_suffix,
                ]
            )
        return "|".join(
            [
                self.origin.upper(),
                self.destination.upper(),
                self.departure_date,
                self.return_date or "",
                self.cabin.lower(),
                self.transfer_policy.lower(),
                str(self.passengers),
                *airline_suffix,
            ]
        )

    @property
    def legacy_route_key(self) -> str:
        if self.is_multi_city:
            segment_part = "^".join(segment.segment_key for segment in self.segments or [])
            return "|".join(
                [
                    "multi_city",
                    segment_part,
                    self.cabin.lower(),
                    self.transfer_policy.lower(),
                    str(self.passengers),
                ]
            )
        return "|".join(
            [
                self.origin.upper(),
                self.destination.upper(),
                self.departure_date,
                self.return_date or "",
                self.cabin.lower(),
                self.transfer_policy.lower(),
                str(self.passengers),
            ]
        )

    @property
    def is_multi_city(self) -> bool:
        return self.route_type == "multi_city" and bool(self.segments)

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin": self.origin,
            "destination": self.destination,
            "departure_date": self.departure_date,
            "return_date": self.return_date,
            "route_type": self.route_type,
            "cabin": self.cabin,
            "transfer_policy": self.transfer_policy,
            "passengers": self.passengers,
            "providers": self.providers,
            "preferred_airlines": self.preferred_airlines,
            "segments": [segment.to_dict() for segment in self.segments or []] or None,
            "auto_query_enabled": self.auto_query_enabled,
            "auto_query_interval_hours": self.auto_query_interval_hours,
            "auto_query_next_run_at": self.auto_query_next_run_at,
            "group_id": self.group_id,
            "group_label": self.group_label,
            "target_price": self.target_price,
            "target_currency": self.target_currency,
            "allow_legacy_route_key": self.allow_legacy_route_key,
        }

    @property
    def display_label(self) -> str:
        if self.is_multi_city:
            return " / ".join(
                f"{segment.origin}->{segment.destination}"
                for segment in self.segments or []
            )
        return f"{self.origin}->{self.destination}"


@dataclass(slots=True)
class ProviderConfig:
    name: str
    enabled: bool
    login_url: str
    search_url_template: str
    storage_state_file: Path
    selectors: dict[str, str | list[str]]
    timeout_ms: int
    extra_headers: dict[str, str]
    min_delay_seconds: float
    max_delay_seconds: float
    locale: str
    timezone: str
    browser_backend: str | None = None
    browser_backend_fallbacks: list[str] | None = None
    browser_environment: BrowserEnvironment | None = None
    cli_path: str | None = None


@dataclass(slots=True)
class AppConfig:
    root_dir: Path
    runtime_dir: Path
    output_dir: Path
    database_path: Path
    encrypted_credentials_path: Path
    salt_file: Path
    log_file: Path
    headless: bool
    automation_backend: str
    browser_backend: str
    browser_backend_fallbacks: list[str]
    browser_channel: str | None
    scheduler_interval_minutes: int
    timezone: str
    default_currency: str
    providers: dict[str, ProviderConfig]
    routes: list[RouteQuery]



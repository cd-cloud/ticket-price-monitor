from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
import re
from datetime import date, datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from core.config_manager import (
    AppConfig,
    ConfigManager,
    RouteQuery,
    RouteSegment,
    normalize_airport_code,
    normalize_transfer_policy,
    parse_target_price,
)
from services.route_expander import (
    MAX_GROUP_LABEL_LENGTH,
    MAX_MULTI_CITY_SEGMENTS,
    MAX_RAW_AIRLINE_OPTIONS,
    MAX_RAW_PROVIDER_OPTIONS,
    expand_route_payload,
    payload_has_city_groups,
)
from providers.airchina.page import CITY_ONLY_CODES as AIRCHINA_CITY_ONLY_CODES
from providers.registry import provider_definition


ALLOWED_CABINS = {
    "economy",
    "economy_plus",
    "premium_economy",
    "business",
    "business_first",
    "first",
}
ALLOWED_TRANSFER_POLICIES = {"any", "direct_only", "transfer_only"}
ALLOWED_TARGET_CURRENCIES = {"CNY", "USD"}


def _route_completion_date(route: RouteQuery, *, today: date) -> bool:
    candidates = [route.departure_date, route.return_date, *[seg.departure_date for seg in (route.segments or [])]]
    parsed: list[date] = []
    for value in candidates:
        if not value:
            continue
        try:
            parsed.append(datetime.strptime(str(value), "%Y-%m-%d").date())
        except ValueError:
            continue
    return bool(parsed and max(parsed) < today)


AIRPORT_CODE_PATTERN = re.compile(r"^[A-Z]{3}$")
AIRLINE_CODE_PATTERN = re.compile(r"^[A-Z0-9]{2}$")
MAX_PREFERRED_AIRLINES = 20
MAX_GROUP_ID_LENGTH = 80
MAX_ROUTE_PROVIDERS = 10


class RouteService:
    """Owns route view models and config persistence for dashboard route CRUD."""

    def __init__(
        self,
        *,
        config_manager: ConfigManager,
        get_config: Callable[[], AppConfig],
        refresh_config: Callable[[], None],
        rebalance_auto_query: Callable[[list[RouteQuery]], None],
        auto_query_interval_hours: int,
        rebind_snapshots: Callable[[list[str | None], str], Any] | None = None,
    ) -> None:
        self.config_manager = config_manager
        self.get_config = get_config
        self.refresh_config = refresh_config
        self.rebalance_auto_query = rebalance_auto_query
        self.auto_query_interval_hours = auto_query_interval_hours
        self.rebind_snapshots = rebind_snapshots

    def _rebind_route_history(
        self,
        previous_route: RouteQuery | None,
        new_route: RouteQuery,
        final_routes: list[RouteQuery],
    ) -> None:
        if not callable(self.rebind_snapshots) or not self._can_rebind_for_date_change(previous_route, new_route):
            return
        sources = [previous_route] if previous_route is not None else []
        protected_keys = self._protected_rebind_keys(final_routes, sources, previous_route)
        prior_keys = self._rebind_prior_keys(previous_route, new_route.route_key, protected_keys)
        if prior_keys:
            self.rebind_snapshots(prior_keys, new_route.route_key)

    @staticmethod
    def _protected_rebind_keys(
        final_routes: list[RouteQuery],
        source_routes: list[RouteQuery],
        current_old: RouteQuery | None,
    ) -> set[str]:
        protected = {item.route_key for item in final_routes} | {
            item.legacy_route_key for item in final_routes
        }
        for source in source_routes:
            if source is not current_old:
                protected.add(source.route_key)
                protected.add(source.legacy_route_key)
        if current_old is not None and current_old.route_key not in {item.route_key for item in final_routes}:
            protected.discard(current_old.route_key)
        return protected

    @staticmethod
    def _rebind_prior_keys(old_route: RouteQuery | None, new_key: str, protected_keys: set[str]) -> list[str]:
        if old_route is None or not new_key:
            return []
        prior_keys: list[str] = []
        if old_route.route_key and old_route.route_key != new_key and old_route.route_key not in protected_keys:
            prior_keys.append(old_route.route_key)
        legacy_key = old_route.legacy_route_key
        if (
            legacy_key
            and legacy_key != old_route.route_key
            and legacy_key != new_key
            and legacy_key not in protected_keys
        ):
            prior_keys.append(legacy_key)
        return prior_keys

    @staticmethod
    def _can_rebind_for_date_change(old_route: RouteQuery | None, new_route: RouteQuery) -> bool:
        if old_route is None or old_route.route_key == new_route.route_key:
            return False
        if bool(old_route.is_multi_city) != bool(new_route.is_multi_city):
            return False
        if old_route.is_multi_city:
            old_chain = [
                (str(seg.origin or "").upper(), str(seg.destination or "").upper())
                for seg in (old_route.segments or [])
            ]
            new_chain = [
                (str(seg.origin or "").upper(), str(seg.destination or "").upper())
                for seg in (new_route.segments or [])
            ]
            if len(old_chain) != len(new_chain) or old_chain != new_chain:
                return False
        elif (
            str(old_route.origin or "").upper() != str(new_route.origin or "").upper()
            or str(old_route.destination or "").upper() != str(new_route.destination or "").upper()
        ):
            return False
        if str(old_route.cabin or "").strip().lower() != str(new_route.cabin or "").strip().lower():
            return False
        if str(old_route.transfer_policy or "").strip().lower() != str(new_route.transfer_policy or "").strip().lower():
            return False
        if int(old_route.passengers or 1) != int(new_route.passengers or 1):
            return False
        old_airlines = tuple(sorted({str(c).strip().upper() for c in (old_route.preferred_airlines or []) if str(c).strip()}))
        new_airlines = tuple(sorted({str(c).strip().upper() for c in (new_route.preferred_airlines or []) if str(c).strip()}))
        if old_airlines != new_airlines:
            return False
        return str(old_route.departure_date or "") != str(new_route.departure_date or "")

    @staticmethod
    def _shifted_route_copy(route: RouteQuery, target_date: date) -> RouteQuery:
        old_departure = datetime.strptime(route.departure_date, "%Y-%m-%d").date()
        delta = timedelta(days=(target_date - old_departure).days)
        updated = deepcopy(route)
        updated.departure_date = (old_departure + delta).isoformat()
        if route.return_date:
            old_return = datetime.strptime(route.return_date, "%Y-%m-%d").date()
            updated.return_date = (old_return + delta).isoformat()
        for segment in updated.segments or []:
            seg_date = datetime.strptime(segment.departure_date, "%Y-%m-%d").date()
            segment.departure_date = (seg_date + delta).isoformat()
        updated.auto_query_next_run_at = None
        return updated

    @staticmethod
    def _match_group_route(route: RouteQuery, candidates: list[RouteQuery], used: set[int]) -> RouteQuery | None:
        if route.is_multi_city:
            chain = tuple((seg.origin.upper(), seg.destination.upper()) for seg in (route.segments or []))
            for index, candidate in enumerate(candidates):
                if index in used or not candidate.is_multi_city:
                    continue
                other = tuple((seg.origin.upper(), seg.destination.upper()) for seg in (candidate.segments or []))
                if chain == other:
                    used.add(index)
                    return candidate
            return None
        for index, candidate in enumerate(candidates):
            if index in used or candidate.is_multi_city:
                continue
            if candidate.origin.upper() == route.origin.upper() and candidate.destination.upper() == route.destination.upper():
                used.add(index)
                return candidate
        return None

    def list_routes(self) -> list[dict[str, Any]]:
        config = self.get_config()
        today = self._today_for_config(config)
        return [
            {
                "route_key": route.route_key,
                "route_type": route.route_type,
                "origin": route.origin,
                "destination": route.destination,
                "departure_date": route.departure_date,
                "return_date": route.return_date,
                "display_label": route.display_label,
                "cabin": route.cabin,
                "transfer_policy": route.transfer_policy,
                "passengers": route.passengers,
                "providers": route.providers or list(config.providers.keys()),
                "preferred_airlines": route.preferred_airlines or [],
                "segments": [segment.to_dict() for segment in route.segments or []],
                "auto_query_enabled": route.auto_query_enabled and not _route_completion_date(route, today=today),
                "auto_query_interval_hours": route.auto_query_interval_hours,
                "auto_query_next_run_at": None if _route_completion_date(route, today=today) else route.auto_query_next_run_at,
                "group_id": route.group_id,
                "group_label": route.group_label,
                "target_price": route.target_price,
                "target_currency": route.target_currency,
                "is_expired": _route_completion_date(route, today=today),
            }
            for route in config.routes
        ]

    def _config_guard(self):
        lock = getattr(self.config_manager, "lock", None)
        return lock if lock is not None else nullcontext()

    def upsert_route(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._config_guard():
            if payload_has_city_groups(payload):
                return self.upsert_route_batch(payload)

            self.refresh_config()
            config = self.get_config()
            previous_key = str(payload.get("previous_route_key") or "").strip()
            route_type = str(payload.get("route_type") or "one_way")
            existing_route = next(
                (
                    item for item in config.routes
                    if item.route_key == previous_key or item.route_key == str(payload.get("route_key") or "").strip()
                ),
                None,
            )
            route = self._route_from_payload(
                payload,
                route_type=route_type,
                existing_route=existing_route,
            )
            self._validate_route(route, allowed_disabled_providers=existing_route.providers if existing_route is not None else None)
            if previous_key and previous_key != route.route_key and any(
                item.route_key == route.route_key and item.route_key != previous_key
                for item in config.routes
            ):
                raise ValueError("已存在相同航线、日期、舱位、中转与航司条件的监控航线，请先删除重复航线再修改。")

            routes = list(config.routes)
            replaced = False
            replaced_old_route = None
            for index, existing in enumerate(routes):
                if existing.route_key == previous_key or existing.route_key == route.route_key:
                    replaced_old_route = existing
                    routes[index] = route
                    replaced = True
                    break
            if not replaced:
                routes.append(route)

            if replaced_old_route is not None:
                route.allow_legacy_route_key = replaced_old_route.allow_legacy_route_key
            if (
                replaced_old_route is not None
                and route.route_key != replaced_old_route.route_key
                and not self._can_rebind_for_date_change(replaced_old_route, route)
            ):
                route.allow_legacy_route_key = False

            self._save_and_refresh(routes)
            self._rebind_route_history(replaced_old_route, route, routes)
            saved_route = next((item for item in self.list_routes() if item["route_key"] == route.route_key), route.to_dict())
            return {"saved": True, "route": saved_route}

    def upsert_route_batch(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._config_guard():
            self.refresh_config()
            config = self.get_config()
            providers_payload = payload.get("providers") or []
            airlines_payload = payload.get("preferred_airlines") or []
            if not isinstance(providers_payload, list) or len(providers_payload) > MAX_ROUTE_PROVIDERS:
                raise ValueError(f"providers must be a list of at most {MAX_ROUTE_PROVIDERS} items.")
            if not isinstance(airlines_payload, list) or len(airlines_payload) > MAX_PREFERRED_AIRLINES:
                raise ValueError(
                    f"preferred_airlines must be a list of at most {MAX_PREFERRED_AIRLINES} items."
                )
            if "auto_query_enabled" in payload and type(payload["auto_query_enabled"]) is not bool:
                raise ValueError("auto_query_enabled must be a boolean.")
            previous_group_id = str(payload.get("previous_group_id") or "").strip()
            effective_payload = dict(payload)
            if previous_group_id and not str(effective_payload.get("group_id") or "").strip():
                effective_payload["group_id"] = previous_group_id

            routes_to_add = expand_route_payload(
                effective_payload,
                auto_query_interval_hours=self.auto_query_interval_hours,
            )
            if not routes_to_add:
                raise ValueError("Route group did not produce any routes.")
            prior_group_providers = {
                provider
                for item in config.routes
                if (previous_group_id and item.group_id == previous_group_id)
                or (effective_payload.get("group_id") and item.group_id == effective_payload.get("group_id"))
                for provider in (item.providers or [])
            }
            for route in routes_to_add:
                self._validate_route(route, allowed_disabled_providers=prior_group_providers)

            group_id = routes_to_add[0].group_id
            route_keys_to_add = {item.route_key for item in routes_to_add}
            replaced_group_routes = [
                route for route in config.routes
                if (previous_group_id and route.group_id == previous_group_id)
                or (group_id and route.group_id == group_id)
            ]
            if any(
                route.route_key in route_keys_to_add
                and all(route is not member for member in replaced_group_routes)
                for route in config.routes
            ):
                raise ValueError("航线组中包含与现有监控重复的航线，请先删除重复航线再保存。")
            existing_group_routes = [
                route for route in config.routes
                if (previous_group_id and route.group_id == previous_group_id)
                or (group_id and route.group_id == group_id)
                or route.route_key in route_keys_to_add
            ]
            if "auto_query_enabled" not in payload and existing_group_routes:
                existing_by_key = {route.route_key: route for route in existing_group_routes}
                all_auto_enabled = all(route.auto_query_enabled for route in existing_group_routes)
                for route in routes_to_add:
                    prior = existing_by_key.get(route.route_key)
                    if prior is not None:
                        route.auto_query_enabled = prior.auto_query_enabled
                        route.auto_query_interval_hours = prior.auto_query_interval_hours
                        route.auto_query_next_run_at = prior.auto_query_next_run_at
                    elif all_auto_enabled:
                        route.auto_query_enabled = True
                        route.auto_query_interval_hours = self.auto_query_interval_hours

            rebind_pairs: list[tuple[RouteQuery, RouteQuery]] = []
            used: set[int] = set()
            for old_route in replaced_group_routes:
                matched = self._match_group_route(old_route, routes_to_add, used)
                if matched is None:
                    continue
                matched.allow_legacy_route_key = old_route.allow_legacy_route_key
                if matched.route_key == old_route.route_key:
                    continue
                if self._can_rebind_for_date_change(old_route, matched):
                    rebind_pairs.append((old_route, matched))
                else:
                    matched.allow_legacy_route_key = False

            routes = [
                route for route in config.routes
                if not (
                    (previous_group_id and route.group_id == previous_group_id)
                    or (group_id and route.group_id == group_id)
                    or route.route_key in route_keys_to_add
                )
            ]
            routes.extend(routes_to_add)
            self._save_and_refresh(routes)
            if callable(self.rebind_snapshots) and rebind_pairs:
                source_routes = [old for old, _ in rebind_pairs]
                for old_route, matched in rebind_pairs:
                    protected_keys = self._protected_rebind_keys(routes, source_routes, old_route)
                    prior_keys = self._rebind_prior_keys(old_route, matched.route_key, protected_keys)
                    if prior_keys:
                        self.rebind_snapshots(prior_keys, matched.route_key)
            saved_keys = {route.route_key for route in routes_to_add}
            saved_routes = [route for route in self.list_routes() if route["route_key"] in saved_keys]
            return {
                "saved": True,
                "group_id": group_id,
                "group_label": routes_to_add[0].group_label,
                "created": len(routes_to_add),
                "routes": saved_routes,
            }

    def delete_route(self, route_key: str) -> bool:
        with self._config_guard():
            self.refresh_config()
            config = self.get_config()
            routes = [route for route in config.routes if route.route_key != route_key]
            if len(routes) == len(config.routes):
                return False
            self._save_and_refresh(routes)
            return True

    def delete_route_group(self, group_id: str) -> bool:
        with self._config_guard():
            self.refresh_config()
            config = self.get_config()
            routes = [route for route in config.routes if route.group_id != group_id]
            if len(routes) == len(config.routes):
                return False
            self._save_and_refresh(routes)
            return True

    def shift_expired_routes(self, days: int = 30, group_id: str | None = None) -> dict[str, Any]:
        if type(days) is not int or not 1 <= days <= 365:
            raise ValueError("顺延天数需为 1 到 365 的整数。")
        with self._config_guard():
            self.refresh_config()
            config = self.get_config()
            today = self._today_for_config(config)
            target_date = today + timedelta(days=days)
            target_str = target_date.isoformat()
            normalized_group = str(group_id or "").strip()
            selected = [
                route
                for route in config.routes
                if (not normalized_group or route.group_id == normalized_group)
                and _route_completion_date(route, today=today)
            ]
            selected_ids = {id(route) for route in selected}
            protected_keys = {route.route_key for route in config.routes if id(route) not in selected_ids}
            shifted_by_id: dict[int, RouteQuery] = {}
            for route in selected:
                updated = self._shifted_route_copy(route, target_date)
                if updated.route_key in protected_keys:
                    occupier = next(
                        (
                            item for item in config.routes
                            if id(item) not in selected_ids and item.route_key == updated.route_key
                        ),
                        None,
                    )
                    group_hint = f"（组 {occupier.group_id}）" if occupier is not None and occupier.group_id else ""
                    raise ValueError(
                        f"顺延后的航线 {route.origin}→{route.destination}（{updated.departure_date}）"
                        f"与现有未顺延监控{group_hint}冲突，请调整对方日期或整组一起顺延。"
                    )
                shifted_by_id[id(route)] = updated

            new_routes: list[RouteQuery] = []
            rebind_pairs: list[tuple[RouteQuery, RouteQuery]] = []
            seen_selected_keys: set[str] = set()
            shifted = 0
            for route in config.routes:
                if id(route) not in selected_ids:
                    new_routes.append(route)
                    continue
                updated = shifted_by_id[id(route)]
                shifted += 1
                if updated.route_key not in seen_selected_keys:
                    new_routes.append(updated)
                    seen_selected_keys.add(updated.route_key)
                    if updated.route_key != route.route_key:
                        rebind_pairs.append((route, updated))

            rebindings: list[tuple[list[str], str]] = []
            source_routes = [old for old, _ in rebind_pairs]
            for route, updated in rebind_pairs:
                protected_keys = self._protected_rebind_keys(new_routes, source_routes, route)
                prior_keys = self._rebind_prior_keys(route, updated.route_key, protected_keys)
                if prior_keys:
                    rebindings.append((prior_keys, updated.route_key))

            self._save_and_refresh(new_routes)
            if callable(self.rebind_snapshots):
                for prior_keys, new_key in rebindings:
                    self.rebind_snapshots(prior_keys, new_key)
            return {
                "shifted": shifted,
                "target_date": target_str,
                "routes": self.list_routes(),
            }

    def update_auto_query(self, route_key: str, enabled: bool) -> dict[str, Any]:
        with self._config_guard():
            self.refresh_config()
            config = self.get_config()
            routes = list(config.routes)
            updated: RouteQuery | None = None
            for route in routes:
                if route.route_key != route_key:
                    continue
                route.auto_query_enabled = enabled
                route.auto_query_interval_hours = self.auto_query_interval_hours
                if not enabled:
                    route.auto_query_next_run_at = None
                updated = route
                break

            if updated is None:
                raise KeyError(route_key)

            self._save_and_refresh(routes)
            saved_route = next((item for item in self.list_routes() if item["route_key"] == route_key), None)
            return {"saved": True, "route": saved_route}

    def update_group_auto_query(self, group_id: str, enabled: bool) -> dict[str, Any]:
        with self._config_guard():
            self.refresh_config()
            config = self.get_config()
            routes = list(config.routes)
            matched = 0
            for route in routes:
                if route.group_id != group_id:
                    continue
                route.auto_query_enabled = enabled
                route.auto_query_interval_hours = self.auto_query_interval_hours
                if not enabled:
                    route.auto_query_next_run_at = None
                matched += 1

            if matched == 0:
                raise KeyError(group_id)

            self._save_and_refresh(routes)
            saved_routes = [item for item in self.list_routes() if item.get("group_id") == group_id]
            return {"saved": True, "group_id": group_id, "updated": matched, "routes": saved_routes}

    def _route_from_payload(
        self,
        payload: dict[str, Any],
        *,
        route_type: str,
        existing_route: RouteQuery | None,
    ) -> RouteQuery:
        providers_payload = (
            payload.get("providers", [])
            if "providers" in payload
            else (existing_route.providers if existing_route else [])
        )
        airlines_payload = payload.get("preferred_airlines", [])
        if not isinstance(providers_payload, list) or len(providers_payload) > MAX_RAW_PROVIDER_OPTIONS:
            raise ValueError(
                f"providers must be a list of at most {MAX_RAW_PROVIDER_OPTIONS} items."
            )
        if not isinstance(airlines_payload, list) or len(airlines_payload) > MAX_RAW_AIRLINE_OPTIONS:
            raise ValueError(
                f"preferred_airlines must be a list of at most {MAX_RAW_AIRLINE_OPTIONS} items."
            )
        providers = list(dict.fromkeys(
            str(name).strip() for name in providers_payload if str(name).strip()
        ))
        preferred_airlines = list(dict.fromkeys(
            str(code).strip().upper()
            for code in airlines_payload
            if str(code).strip()
        ))
        auto_query_enabled = (
            payload["auto_query_enabled"]
            if "auto_query_enabled" in payload
            else (existing_route.auto_query_enabled if existing_route else False)
        )
        if type(auto_query_enabled) is not bool:
            raise ValueError("auto_query_enabled must be a boolean.")
        auto_query_next_run_at = (
            (str(payload["auto_query_next_run_at"] or "").strip() or None)
            if "auto_query_next_run_at" in payload
            else (existing_route.auto_query_next_run_at if existing_route else None)
        )
        segments_payload = payload.get("segments") or []
        if not isinstance(segments_payload, list) or len(segments_payload) > MAX_MULTI_CITY_SEGMENTS:
            raise ValueError(
                f"segments must be a list of at most {MAX_MULTI_CITY_SEGMENTS} items."
            )
        segments = self._segments_from_payload(segments_payload)
        raw_target = payload["target_price"] if "target_price" in payload else (existing_route.target_price if existing_route else None)
        target_price = self._parse_target_price(raw_target)
        target_currency = (
            str(payload["target_currency"]).strip().upper()
            if str(payload.get("target_currency") or "").strip()
            else (existing_route.target_currency if existing_route else "CNY")
        )
        if target_currency not in ALLOWED_TARGET_CURRENCIES:
            raise ValueError("target_currency must be CNY or USD.")
        group_id = (
            (str(payload["group_id"] or "").strip() or None)
            if "group_id" in payload
            else (existing_route.group_id if existing_route else None)
        )
        group_label = (
            (str(payload["group_label"] or "").strip() or None)
            if "group_label" in payload
            else (existing_route.group_label if existing_route else None)
        )

        if route_type == "multi_city" and segments:
            return RouteQuery(
                origin=segments[0].origin,
                destination=segments[-1].destination,
                departure_date=segments[0].departure_date,
                return_date=segments[-1].departure_date if len(segments) > 1 else None,
                route_type=route_type,
                cabin=str(payload.get("cabin", "economy")).lower(),
                transfer_policy=normalize_transfer_policy(payload.get("transfer_policy", "any")),
                passengers=int(payload.get("passengers", 1)),
                providers=providers or None,
                preferred_airlines=preferred_airlines or None,
                segments=segments,
                auto_query_enabled=auto_query_enabled,
                auto_query_interval_hours=self.auto_query_interval_hours,
                auto_query_next_run_at=auto_query_next_run_at,
                group_id=group_id,
                group_label=group_label,
                target_price=target_price,
                target_currency=target_currency,
            )

        return RouteQuery(
            origin=normalize_airport_code(payload["origin"]),
            destination=normalize_airport_code(payload["destination"]),
            departure_date=str(payload["departure_date"]),
            return_date=str(payload.get("return_date") or "").strip() or None,
            route_type="one_way",
            cabin=str(payload.get("cabin", "economy")).lower(),
            transfer_policy=normalize_transfer_policy(payload.get("transfer_policy", "any")),
            passengers=int(payload.get("passengers", 1)),
            providers=providers or None,
            preferred_airlines=preferred_airlines or None,
            segments=None,
            auto_query_enabled=auto_query_enabled,
            auto_query_interval_hours=self.auto_query_interval_hours,
            auto_query_next_run_at=auto_query_next_run_at,
            group_id=group_id,
            group_label=group_label,
            target_price=target_price,
            target_currency=target_currency,
        )

    @staticmethod
    def _parse_target_price(value: Any) -> float | None:
        return parse_target_price(value)

    @staticmethod
    def _segments_from_payload(segments_payload: list[Any]) -> list[RouteSegment]:
        return [
            RouteSegment(
                origin=normalize_airport_code(item["origin"]),
                destination=normalize_airport_code(item["destination"]),
                departure_date=str(item["departure_date"]),
            )
            for item in segments_payload
            if isinstance(item, dict) and item.get("origin") and item.get("destination") and item.get("departure_date")
        ]

    def _validate_route(self, route: RouteQuery, *, allowed_disabled_providers: Any = None) -> None:
        config = self.get_config()
        if route.route_type not in {"one_way", "multi_city"}:
            raise ValueError("route_type must be one_way or multi_city.")
        if route.cabin not in ALLOWED_CABINS:
            raise ValueError(f"Unsupported cabin: {route.cabin}.")
        if route.transfer_policy not in ALLOWED_TRANSFER_POLICIES:
            raise ValueError(f"Unsupported transfer policy: {route.transfer_policy}.")
        if not 1 <= route.passengers <= 9:
            raise ValueError("passengers must be between 1 and 9.")
        if len(route.preferred_airlines or []) > MAX_PREFERRED_AIRLINES:
            raise ValueError(f"At most {MAX_PREFERRED_AIRLINES} preferred airlines are allowed.")
        if route.group_id and len(route.group_id) > MAX_GROUP_ID_LENGTH:
            raise ValueError(f"group_id must be at most {MAX_GROUP_ID_LENGTH} characters.")
        if route.group_label and len(route.group_label) > MAX_GROUP_LABEL_LENGTH:
            raise ValueError(f"group_label must be at most {MAX_GROUP_LABEL_LENGTH} characters.")
        if route.target_currency not in ALLOWED_TARGET_CURRENCIES:
            raise ValueError("target_currency must be CNY or USD.")

        providers = route.providers or []
        if not providers:
            raise ValueError("Select at least one provider.")
        if len(providers) > MAX_ROUTE_PROVIDERS:
            raise ValueError(f"At most {MAX_ROUTE_PROVIDERS} providers are allowed per route.")
        for provider in providers:
            definition = provider_definition(provider)
            if definition is None or not definition.has_handler:
                raise ValueError(f"Provider is not available for browser queries: {provider}.")
            provider_config = config.providers.get(provider)
            if provider_config is None:
                raise ValueError(f"Unknown provider: {provider}.")
            if not provider_config.enabled and provider not in set(allowed_disabled_providers or ()):
                raise ValueError(f"Provider is disabled: {provider}.")
            if route.is_multi_city and not definition.supports_multi_city:
                raise ValueError(f"Provider does not support multi-city routes: {provider}.")
            if route.return_date and not route.is_multi_city and not definition.supports_round_trip:
                raise ValueError(f"Provider does not support round-trip routes: {provider}.")
            if route.passengers > definition.max_passengers:
                raise ValueError(
                    f"Provider supports at most {definition.max_passengers} passenger(s): {provider}."
                )
            if route.transfer_policy != "any" and not definition.supports_transfer_filter:
                raise ValueError(f"Provider does not support verified transfer filters: {provider}.")
            if route.transfer_policy == "transfer_only" and not definition.supports_transfer_only:
                raise ValueError(f"Provider supports direct flights only (transfer_only is unsupported): {provider}.")
            if route.preferred_airlines and not definition.supports_airline_filter:
                raise ValueError(f"Provider does not support verified airline filters: {provider}.")
            if definition.requires_explicit_airport and (
                route.origin.upper() in AIRCHINA_CITY_ONLY_CODES
                or route.destination.upper() in AIRCHINA_CITY_ONLY_CODES
            ):
                raise ValueError(
                    f"Provider {provider} requires explicit airport codes (e.g. PEK/PKX instead of BJS)."
                )

        for code in route.preferred_airlines or []:
            if not AIRLINE_CODE_PATTERN.fullmatch(code):
                raise ValueError(f"Invalid airline code: {code}.")

        if route.is_multi_city:
            segments = route.segments or []
            if len(segments) < 2:
                raise ValueError("multi_city routes require at least two segments.")
            if len(segments) > MAX_MULTI_CITY_SEGMENTS:
                raise ValueError(f"multi_city routes support at most {MAX_MULTI_CITY_SEGMENTS} segments.")
            previous_date: date | None = None
            today = self._today_for_config(config)
            for segment in segments:
                self._validate_airport_pair(segment.origin, segment.destination)
                segment_date = self._parse_future_date(segment.departure_date, "segment departure_date", today=today)
                if previous_date and segment_date < previous_date:
                    raise ValueError("multi_city segment dates must be non-decreasing.")
                previous_date = segment_date
            return

        today = self._today_for_config(config)
        self._validate_airport_pair(route.origin, route.destination)
        departure = self._parse_future_date(route.departure_date, "departure_date", today=today)
        if "airchina" in providers and departure > today + timedelta(days=365):
            raise ValueError("国航航线出发日期不能超过未来 365 天，请调整出发日期后再保存。")
        if route.return_date:
            return_date = self._parse_future_date(route.return_date, "return_date", today=today)
            if return_date <= departure:
                raise ValueError("return_date must be later than departure_date.")

    @staticmethod
    def _validate_airport_pair(origin: str, destination: str) -> None:
        if not AIRPORT_CODE_PATTERN.fullmatch(origin):
            raise ValueError(f"Invalid origin airport code: {origin}.")
        if not AIRPORT_CODE_PATTERN.fullmatch(destination):
            raise ValueError(f"Invalid destination airport code: {destination}.")
        if origin == destination:
            raise ValueError("origin and destination cannot be the same.")

    @staticmethod
    def _today_for_config(config: AppConfig | None) -> date:
        tz_name = str(getattr(config, "timezone", "") or "Asia/Shanghai")
        try:
            return datetime.now(ZoneInfo(tz_name)).date()
        except Exception:
            return date.today()

    @staticmethod
    def _parse_future_date(value: str, field_name: str, *, today: date | None = None) -> date:
        try:
            parsed = datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValueError(f"{field_name} must use YYYY-MM-DD.") from exc
        if parsed < (today or date.today()):
            raise ValueError(f"{field_name} cannot be in the past.")
        return parsed

    def _save_and_refresh(self, routes: list[RouteQuery]) -> None:
        routes_to_save = deepcopy(routes)
        self.rebalance_auto_query(routes_to_save)
        self.config_manager.save_routes(routes_to_save)
        self.refresh_config()

import json
import math
import re
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from backends import backend_registry_payload
from domain.snapshot_scope import consistent_snapshot, matches_travel_dates
from domain.quotes import extract_quote_scope, same_quote_scope
from providers.registry import provider_definition, provider_registry_payload
from providers.response_capture import sanitize_payload_urls


CABIN_OPTIONS = [
    "economy_plus",
    "business_first",
    "economy",
    "premium_economy",
    "business",
    "first",
]

CITY_AGGREGATE_AIRPORT_NOTES = {
    "SHA": "含同城机场（虹桥/浦东）",
    "BJS": "含同城机场（首都/大兴）",
    "CTU": "含同城机场（双流/天府）",
    "TYO": "含同城机场（羽田/成田）",
    "SEL": "含同城机场（金浦/仁川）",
    "PAR": "含同城机场",
    "MIL": "含同城机场",
    "ROM": "含同城机场",
    "OSA": "含同城机场",
    "SPK": "含同城机场",
    "JKT": "含同城机场",
    "STO": "含同城机场",
    "MOW": "含同城机场",
    "CHI": "含同城机场",
    "WAS": "含同城机场",
    "ORL": "含同城机场",
    "HOU": "含同城机场",
    "YTO": "含同城机场",
    "YMQ": "含同城机场",
    "SAO": "含同城机场",
    "BUE": "含同城机场",
}


def resolve_rate_limit_retry_seconds(
    error_entry: dict[str, Any] | None,
    recovery_mode: str,
    error_kind: str,
    airchina_query_policy: dict[str, Any] | None,
    *,
    now: datetime | None = None,
) -> int:
    raw_retry = safe_int(error_entry.get("retry_after_seconds"), 0) if isinstance(error_entry, dict) else 0
    if recovery_mode != "rate_limit_wait" and error_kind != "rate_limit":
        return raw_retry
    elapsed = 0.0
    raw_obs = error_entry.get("observed_at") if isinstance(error_entry, dict) else None
    if raw_obs:
        try:
            parsed_obs = datetime.fromisoformat(str(raw_obs).strip().replace("Z", "+00:00"))
            if parsed_obs.tzinfo is None:
                parsed_obs = parsed_obs.replace(tzinfo=timezone.utc)
            current = now or datetime.now(timezone.utc)
            if current.tzinfo is None:
                current = current.replace(tzinfo=timezone.utc)
            elapsed = max(0.0, (current - parsed_obs).total_seconds())
        except (TypeError, ValueError):
            elapsed = 0.0
    decayed = max(0, math.ceil(raw_retry - elapsed))
    if isinstance(airchina_query_policy, dict):
        if not airchina_query_policy.get("paused"):
            return 0
        if str(airchina_query_policy.get("pause_reason") or "") == "rate_limited":
            return max(0, safe_int(airchina_query_policy.get("retry_after_seconds"), 0))
        return 0
    return decayed


def build_dashboard_payload(
    *,
    config,
    routes: list[dict[str, Any]],
    snapshots: list[dict[str, Any]],
    report_paths: dict[str, str],
    last_run_summary: dict[str, Any],
    auto_query_interval_hours: int,
    auto_query_min_gap_minutes: int,
    session_hints: list[dict[str, Any]] | None = None,
    airchina_query_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # Do not promote inconsistent pre-upgrade rows to current prices, feedback or charts.
    routes_by_key = {r.route_key: r for r in config.routes}

    def usable(row: dict[str, Any]) -> bool:
        if not consistent_snapshot(row):
            return False
        route = routes_by_key.get(row.get("route_key"))
        # Different outbound dates can be shown as explicitly dated references.
        return (route is None or row.get("departure_date") != route.departure_date
                or matches_travel_dates(row, route))

    snapshots = [row for row in snapshots if usable(row)]
    latest_by_pair, previous_by_pair = build_snapshot_history_maps(snapshots)

    route_errors = summarize_route_errors(last_run_summary.get("errors", []))
    route_error_details = last_run_summary.get("route_error_details")
    current_day = today_for_config(config)
    tasks = []
    for route in config.routes:
        providers = [
            name
            for name in (route.providers or list(config.providers.keys()))
            if getattr(config.providers.get(name), "enabled", False) and provider_has_handler(name)
        ]
        expired = route_is_expired(route, today=current_day)
        legacy_key = getattr(route, "legacy_route_key", route.route_key)
        for provider_name in providers:
            key = f"{provider_name}::{route.route_key}"
            fallback_key = f"{provider_name}::{legacy_key}"
            allow_legacy = (
                fallback_key != key
                and legacy_key not in routes_by_key
                and bool(getattr(route, "allow_legacy_route_key", True))
            )
            latest = latest_by_pair.get(key)
            if latest is None and allow_legacy:
                candidate = latest_by_pair.get(fallback_key)
                # Only show a historical reference when its known facts are compatible.
                if candidate and consistent_snapshot({**candidate, "route_key": route.route_key}):
                    latest = candidate
            legacy_reference = latest is not None and key not in latest_by_pair
            previous = previous_by_pair.get(key)
            expected_date = str(route.departure_date or "")
            legacy_error = route_errors.get((provider_name, route.route_key))
            if legacy_error is None and allow_legacy:
                legacy_error = route_errors.get((provider_name, legacy_key))
            error_entry: dict[str, Any] | None = None
            if isinstance(route_error_details, dict):
                candidate = route_error_details.get(key)
                if candidate is None and allow_legacy:
                    candidate = route_error_details.get(fallback_key)
                if isinstance(candidate, dict):
                    error_entry = candidate
            if error_entry is not None:
                last_error = str(error_entry.get("message") or "") or legacy_error
            else:
                last_error = legacy_error
            error_kind = ""
            recovery_mode = ""
            retry_after_seconds = 0
            last_error_at = None
            if last_error and error_entry is not None:
                error_kind = str(error_entry.get("error_kind") or "")
                recovery_mode = str(error_entry.get("recovery_mode") or "")
                retry_after_seconds = resolve_rate_limit_retry_seconds(
                    error_entry, recovery_mode, error_kind, airchina_query_policy,
                )
                raw_error_at = error_entry.get("observed_at")
                last_error_at = str(raw_error_at) if raw_error_at is not None and str(raw_error_at) else None
            display_latest = None if last_error else latest
            display_previous = None if last_error else previous
            # Keep rebind history intact, but flag snapshots belonging to a prior departure date.
            date_snapshot_mismatch = bool(
                display_latest and display_latest.get("departure_date")
                and str(display_latest.get("departure_date")) != expected_date
            )
            raw_payload = parse_json_field(display_latest.get("raw_payload")) if display_latest else {}
            prev_raw_payload = parse_json_field(display_previous.get("raw_payload")) if display_previous else {}
            previous_date_mismatch = bool(
                display_previous is not None
                and display_previous.get("departure_date")
                and str(display_previous.get("departure_date")) != expected_date
            )
            price_scope_changed = bool(
                not date_snapshot_mismatch
                and not previous_date_mismatch
                and display_latest is not None
                and display_previous is not None
                and not same_quote_scope(raw_payload, prev_raw_payload)
            )
            scope_info = extract_quote_scope(raw_payload)
            scope_tax_included = scope_info["tax_included"]
            scope_price_basis = scope_info["price_basis"]
            scope_price_kind = scope_info["price_kind"]
            if provider_name == "airchina" or (scope_tax_included is False and scope_price_kind == "starting_fare"):
                price_scope_label = "每成人不含税起价"
            elif scope_tax_included is False:
                price_scope_label = "不含税价"
            elif scope_tax_included is True and scope_price_basis == "per_person":
                price_scope_label = "每成人含税价"
            elif scope_tax_included is True:
                price_scope_label = "含税价"
            else:
                price_scope_label = ""
            target_price_scope_note = (
                "不含税起价口径，机建燃油另计"
                if scope_price_kind == "starting_fare" or scope_tax_included is False or provider_name == "airchina"
                else ""
            )
            best_offer = raw_payload.get("best_offer", {}) if isinstance(raw_payload, dict) else {}
            offer_summary = extract_offer_summary(best_offer.get("row_text"))
            segments = raw_payload.get("segments", []) if isinstance(raw_payload, dict) else []
            if not segments:
                segments = [segment.to_dict() for segment in route.segments or []]
            network_flight_details = raw_payload.get("flight_details", []) if isinstance(raw_payload, dict) else []
            flight_details = (
                normalize_network_flight_details(network_flight_details, default_cabin=route.cabin)
                if isinstance(network_flight_details, list) and network_flight_details
                else extract_flight_details(
                    best_offer.get("row_text"),
                    segments=segments,
                    cabin=route.cabin,
                    origin=route.origin,
                    destination=route.destination,
                    departure_date=route.departure_date,
                )
            )
            task_currency = (
                display_latest["currency"]
                if display_latest
                else (latest["currency"] if latest else ("USD" if provider_name == "priceline" else None))
            )
            target_price = getattr(route, "target_price", None)
            target_currency = str(getattr(route, "target_currency", None) or "CNY").upper()
            target_currency_matches = bool(
                task_currency is None or str(task_currency).upper() == target_currency
            )
            tax_exclusive_price = bool(
                scope_tax_included is False or scope_price_kind == "starting_fare" or provider_name == "airchina"
            )
            latest_price_value = safe_float(display_latest.get("price")) if display_latest is not None else None
            target_price_hit = bool(
                not tax_exclusive_price
                and not date_snapshot_mismatch
                and not legacy_reference
                and target_price is not None
                and target_currency_matches
                and last_error is None
                and display_latest is not None
                and latest_price_value is not None
                and latest_price_value <= float(target_price)
            )
            target_price_reference_below = bool(
                tax_exclusive_price
                and not date_snapshot_mismatch
                and not legacy_reference
                and target_price is not None
                and target_currency_matches
                and last_error is None
                and display_latest is not None
                and display_latest.get("price") is not None
                and latest_price_value is not None
                and latest_price_value <= float(target_price)
            )
            stale_latest_price = latest["price"] if last_error and latest else None
            stale_last_query_time = (
                latest.get("observed_at")
                if stale_latest_price is not None and latest is not None
                else None
            )
            effective_transfer_policy = "direct_only" if provider_name == "airchina" else route.transfer_policy
            transfer_scope_note = (
                "仅直飞（国航暂不查中转）"
                if provider_name == "airchina" and route.transfer_policy != "direct_only"
                else ""
            )
            coverage_note = build_coverage_note(provider_name, route.origin, route.destination)
            delta_unavailable = bool(
                legacy_reference
                or display_latest is None
                or date_snapshot_mismatch
                or previous_date_mismatch
                or price_scope_changed
            )
            tasks.append(
                {
                    "provider": provider_name,
                    "route_key": route.route_key,
                    "route_type": route.route_type,
                    "route_display": route.display_label,
                    "origin": route.origin,
                    "destination": route.destination,
                    "departure_date": route.departure_date,
                    "return_date": route.return_date,
                    "cabin": route.cabin,
                    "transfer_policy": route.transfer_policy,
                    "effective_transfer_policy": effective_transfer_policy,
                    "transfer_scope_note": transfer_scope_note,
                    "coverage_note": coverage_note,
                    "passengers": route.passengers,
                    "preferred_airlines": route.preferred_airlines or [],
                    "latest_price": display_latest["price"] if display_latest else None,
                    "previous_price": display_previous["price"] if display_previous else None,
                    "latest_price_delta_amount": None if delta_unavailable else price_delta_amount(display_latest, display_previous),
                    "latest_price_delta_direction": None if delta_unavailable else price_delta_direction(display_latest, display_previous),
                    "price_scope_label": price_scope_label,
                    "target_price_scope_note": target_price_scope_note,
                    "price_scope_changed": price_scope_changed,
                    "stale_latest_price": stale_latest_price,
                    "stale_last_query_time": stale_last_query_time,
                    "currency": task_currency or config.default_currency,
                    "last_query_time": display_latest["observed_at"] if display_latest else None,
                    "last_saved_time": display_latest["scraped_at"] if display_latest else None,
                    "last_error": last_error,
                    "error_kind": error_kind,
                    "recovery_mode": recovery_mode,
                    "retry_after_seconds": retry_after_seconds,
                    "last_error_at": last_error_at,
                    "legacy_reference": legacy_reference,
                    "status": "idle" if date_snapshot_mismatch or legacy_reference else build_task_status(display_latest, route.auto_query_enabled, last_error, expired),
                    "date_snapshot_mismatch": date_snapshot_mismatch,
                    "is_expired": expired,
                    "lowest_departure_time": best_offer.get("departure_time"),
                    "lowest_flight_no": extract_flight_number(best_offer.get("row_text")),
                    "lowest_departure_airport": offer_summary.get("departure_airport"),
                    "lowest_arrival_time": offer_summary.get("arrival_time"),
                    "lowest_arrival_airport": offer_summary.get("arrival_airport"),
                    "lowest_flight_details": flight_details,
                    "itinerary_summary": raw_payload.get("itinerary_summary"),
                    "segment_count": raw_payload.get("segment_count"),
                    "multi_city_segments": segments,
                    "auto_query_enabled": route.auto_query_enabled and not expired,
                    "auto_query_interval_hours": route.auto_query_interval_hours,
                    "auto_query_next_run_at": None if expired else route.auto_query_next_run_at,
                    "group_id": route.group_id,
                    "group_label": route.group_label,
                    "target_price": target_price,
                    "target_currency": target_currency,
                    "target_currency_mismatch": bool(target_price is not None and not target_currency_matches),
                    "target_price_hit": target_price_hit,
                    "target_price_reference_below": target_price_reference_below,
                    "quote_terms": raw_payload.get("quote_terms") if isinstance(raw_payload.get("quote_terms"), dict) else None,
                    "price_kind": scope_price_kind,
                }
            )

    task_groups = build_task_groups(tasks)
    route_display_map = {
        route.route_key: (
            f"{route.display_label} ({route.departure_date}"
            + (f" / {route.return_date}" if route.return_date and not route.is_multi_city else "")
            + ")"
        )
        for route in config.routes
    }
    route_departure_dates: dict[str, str] = {}
    for route in config.routes:
        expected_date = str(getattr(route, "departure_date", "") or "")
        route_departure_dates[str(route.route_key)] = expected_date
        legacy_key = getattr(route, "legacy_route_key", route.route_key)
        if legacy_key:
            route_departure_dates[str(legacy_key)] = expected_date
    run_feedback = build_run_feedback(
        latest_by_pair=latest_by_pair,
        previous_by_pair=previous_by_pair,
        last_run_summary=last_run_summary,
        route_display_map=route_display_map,
        route_departure_dates=route_departure_dates,
    )
    payload = {
        "tasks": tasks,
        "task_groups": task_groups,
        "routes": routes,
        "provider_options": [
            name
            for name, provider in config.providers.items()
            if getattr(provider, "enabled", False) and provider_has_handler(name)
        ],
        "browser_backend_registry": backend_registry_payload(),
        "provider_registry": provider_registry_payload(),
        "cabin_options": CABIN_OPTIONS,
        "snapshots": sanitize_payload_urls(snapshots),
        "last_run": last_run_summary,
        "run_feedback": run_feedback,
        "report_paths": report_paths,
        "auto_query_policy": {
            "interval_hours": auto_query_interval_hours,
            "min_gap_minutes": auto_query_min_gap_minutes,
        },
        "session_hints": session_hints or [],
        "airchina_query_policy": airchina_query_policy,
    }
    return sanitize_payload_urls(payload)


def build_snapshot_history_maps(
    snapshots: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    latest_by_pair: dict[str, dict[str, Any]] = {}
    previous_by_pair: dict[str, dict[str, Any]] = {}
    for row in snapshots:
        key = f"{row['provider']}::{row['route_key']}"
        existing = latest_by_pair.get(key)
        if existing is None:
            latest_by_pair[key] = row
            continue
        existing_valid = snapshot_looks_valid(existing)
        current_valid = snapshot_looks_valid(row)
        if current_valid or not existing_valid:
            previous_by_pair[key] = existing
            latest_by_pair[key] = row
        elif key not in previous_by_pair:
            previous_by_pair[key] = row
    return latest_by_pair, previous_by_pair


def build_run_feedback(
    *,
    latest_by_pair: dict[str, dict[str, Any]],
    previous_by_pair: dict[str, dict[str, Any]],
    last_run_summary: dict[str, Any],
    route_display_map: dict[str, str] | None = None,
    route_departure_dates: dict[str, str] | None = None,
) -> dict[str, Any]:
    saved_pairs = [item for item in (last_run_summary.get("saved_pairs") or []) if isinstance(item, dict)]
    display_map = route_display_map or {}
    expected_dates = route_departure_dates or {}
    changes: list[dict[str, Any]] = []
    for item in saved_pairs:
        key = f"{item.get('provider')}::{item.get('route_key')}"
        latest = latest_by_pair.get(key)
        previous = previous_by_pair.get(key)
        latest_price = safe_float((latest or {}).get("price"))
        previous_price = safe_float((previous or {}).get("price"))
        has_both_prices = latest_price is not None and previous_price is not None
        direction = "new"
        amount = None
        if has_both_prices:
            amount = round(latest_price - previous_price, 2)
            if amount < 0:
                direction = "down"
            elif amount > 0:
                direction = "up"
            else:
                direction = "same"

        latest_raw = parse_json_field((latest or {}).get("raw_payload")) if latest else {}
        previous_raw = parse_json_field((previous or {}).get("raw_payload")) if previous else {}
        cur_terms = item.get("quote_terms")
        if cur_terms is None:
            cur_terms = latest_raw.get("quote_terms")
        if cur_terms is None and isinstance((latest or {}).get("quote_terms"), dict):
            cur_terms = (latest or {}).get("quote_terms")
        cur_kind = item.get("price_kind")
        if cur_kind is None:
            cur_kind = latest_raw.get("price_kind")
        if cur_kind is None:
            cur_kind = (latest or {}).get("price_kind")

        prev_terms = previous_raw.get("quote_terms")
        if prev_terms is None and isinstance((previous or {}).get("quote_terms"), dict):
            prev_terms = (previous or {}).get("quote_terms")
        if prev_terms is None:
            prev_terms = item.get("prior_quote_terms")
        prev_kind = previous_raw.get("price_kind")
        if prev_kind is None and (previous or {}).get("price_kind") is not None:
            prev_kind = (previous or {}).get("price_kind")
        if prev_kind is None:
            prev_kind = item.get("prior_price_kind")

        price_scope_changed = bool(
            has_both_prices
            and not same_quote_scope(
                {"quote_terms": cur_terms, "price_kind": cur_kind},
                {"quote_terms": prev_terms, "price_kind": prev_kind},
            )
        )
        route_key = item.get("route_key")
        expected_date = str(expected_dates.get(str(route_key or "")) or "")
        latest_date = str((latest or {}).get("departure_date") or "")
        previous_date = str((previous or {}).get("departure_date") or "")
        date_mismatch = bool(
            has_both_prices
            and (
                (expected_date and latest_date and latest_date != expected_date)
                or (latest_date and previous_date and latest_date != previous_date)
                or (expected_date and previous_date and previous_date != expected_date)
            )
        )
        if price_scope_changed or date_mismatch:
            direction = "incomparable"
            amount = None

        changes.append(
            {
                "provider": item.get("provider"),
                "route_key": route_key,
                "route_display": display_map.get(str(route_key or ""), route_key),
                "latest_price": latest_price,
                "previous_price": previous_price,
                "currency": (latest or {}).get("currency") or "CNY",
                "direction": direction,
                "delta_amount": amount,
                "price_scope_changed": price_scope_changed,
                "date_snapshot_mismatch": date_mismatch,
                "quote_terms": cur_terms if isinstance(cur_terms, dict) else None,
                "price_kind": extract_quote_scope({"quote_terms": cur_terms, "price_kind": cur_kind})["price_kind"],
                "observed_at": (latest or item).get("observed_at"),
            }
        )
    counts = {
        "down": sum(1 for item in changes if item["direction"] == "down"),
        "up": sum(1 for item in changes if item["direction"] == "up"),
        "same": sum(1 for item in changes if item["direction"] == "same"),
        "new": sum(1 for item in changes if item["direction"] == "new"),
        "incomparable": sum(1 for item in changes if item["direction"] == "incomparable"),
    }
    top_down = sorted(
        [item for item in changes if item["direction"] == "down" and item["delta_amount"] is not None],
        key=lambda item: item["delta_amount"],
    )[:5]
    top_up = sorted(
        [item for item in changes if item["direction"] == "up" and item["delta_amount"] is not None],
        key=lambda item: item["delta_amount"],
        reverse=True,
    )[:5]
    return {
        "progress": {
            "running": bool(last_run_summary.get("running")),
            "cancelled": bool(last_run_summary.get("cancelled")),
            "saved": int(last_run_summary.get("saved", 0) or 0),
            "errors": list(last_run_summary.get("errors") or []),
            "completed_targets": int(last_run_summary.get("completed_targets", 0) or 0),
            "total_targets": int(last_run_summary.get("total_targets", 0) or 0),
            "current_target": last_run_summary.get("current_target"),
            "current_stage": str(last_run_summary.get("current_stage") or ""),
            "skipped_count": safe_int(last_run_summary.get("skipped_count"), 0),
            "skipped_summary": str(last_run_summary.get("skipped_summary") or ""),
            "started_at": last_run_summary.get("started_at"),
            "finished_at": last_run_summary.get("finished_at"),
            "recent_successes": list(last_run_summary.get("recent_successes") or []),
            "recent_failures": list(last_run_summary.get("recent_failures") or []),
        },
        "changes": {
            "total_saved_pairs": len(saved_pairs),
            "counts": counts,
            "top_down": top_down,
            "top_up": top_up,
            "items": changes,
        },
    }


def usable_provider_names(config: Any, provider_names: list[str]) -> list[str]:
    return [
        provider_name
        for provider_name in provider_names
        if config.providers.get(provider_name)
        and config.providers[provider_name].enabled
        and provider_has_handler(provider_name)
    ]


def provider_has_handler(provider_name: str) -> bool:
    definition = provider_definition(provider_name)
    return bool(definition and definition.has_handler)


def build_coverage_note(provider_name: str, origin: Any, destination: Any) -> str:
    origin_code = str(origin or "").strip().upper()
    destination_code = str(destination or "").strip().upper()
    if provider_name == "airchina":
        return f"仅 {origin_code}–{destination_code} 直飞"
    if provider_name == "ctrip":
        notes = [
            CITY_AGGREGATE_AIRPORT_NOTES[code]
            for code in (origin_code, destination_code)
            if code in CITY_AGGREGATE_AIRPORT_NOTES
        ]
        return "；".join(dict.fromkeys(notes)) if notes else ""
    return ""


def today_for_config(config: Any) -> date:
    tz_name = str(getattr(config, "timezone", "") or "Asia/Shanghai")
    try:
        return datetime.now(ZoneInfo(tz_name)).date()
    except Exception:
        return date.today()


def route_is_expired(route: Any, *, today: date | None = None) -> bool:
    completion = route_completion_date(route)
    return bool(completion and completion < (today or date.today()))


def route_completion_date(route: Any) -> date | None:
    candidates: list[str] = []
    if getattr(route, "return_date", None):
        candidates.append(str(route.return_date))
    if getattr(route, "segments", None):
        candidates.extend(str(segment.departure_date) for segment in route.segments or [])
    if getattr(route, "departure_date", None):
        candidates.append(str(route.departure_date))
    parsed: list[date] = []
    for value in candidates:
        try:
            parsed.append(datetime.strptime(value, "%Y-%m-%d").date())
        except ValueError:
            continue
    return max(parsed) if parsed else None


def task_comparison_key(task: dict[str, Any]) -> tuple[Any, ...] | None:
    required = ("currency", "passengers", "cabin", "departure_date", "route_type", "transfer_policy")
    if any(task.get(field) in (None, "") for field in required):
        return None
    if "preferred_airlines" not in task or task.get("preferred_airlines") is None:
        return None
    terms = task.get("quote_terms")
    if not isinstance(terms, dict):
        return None
    term_fields = ("price_basis", "tax_included", "priced_passengers")
    if any(terms.get(field) in (None, "", "unknown") for field in term_fields):
        return None
    try:
        passengers = int(task["passengers"])
        priced_passengers = int(terms["priced_passengers"])
    except (TypeError, ValueError):
        return None
    airlines = tuple(sorted(str(item).upper() for item in task["preferred_airlines"]))
    return (
        str(task["currency"]).upper(), passengers, str(task["cabin"]).lower(),
        str(task["departure_date"]), str(task.get("return_date") or ""),
        str(task["route_type"]), str(task["transfer_policy"]), airlines,
        str(terms["price_basis"]), terms["tax_included"], priced_passengers,
    )


def build_task_groups(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for task in tasks:
        group_id = task.get("group_id") or task.get("route_key")
        group = groups.setdefault(
            group_id,
            {
                "group_id": group_id,
                "group_label": task.get("group_label") or task.get("route_display") or group_id,
                "tasks": [],
            },
        )
        group["tasks"].append(task)

    payload: list[dict[str, Any]] = []
    for group in groups.values():
        group_tasks = group["tasks"]
        priced = [
            task for task in group_tasks
            if task.get("latest_price") and not task.get("date_snapshot_mismatch") and not task.get("legacy_reference")
        ]
        comparison_keys = [task_comparison_key(task) for task in priced]
        comparable = bool(priced) and all(key is not None for key in comparison_keys) and len(set(comparison_keys)) == 1
        lowest = min(priced, key=lambda item: item["latest_price"]) if comparable else None
        errors = [task for task in group_tasks if task.get("last_error")]
        origins = sorted({task.get("origin") for task in group_tasks if task.get("origin")})
        destinations = sorted({task.get("destination") for task in group_tasks if task.get("destination")})
        payload.append(
            {
                "group_id": group["group_id"],
                "group_label": group["group_label"],
                "route_count": len(group_tasks),
                "priced_count": len(priced),
                "error_count": len(errors),
                "origins": origins,
                "destinations": destinations,
                "lowest_price": lowest.get("latest_price") if lowest else None,
                "lowest_currency": lowest.get("currency") if lowest else None,
                "lowest_route_display": lowest.get("route_display") if lowest else None,
                "lowest_price_comparable": comparable,
                "currencies": sorted({str(task.get("currency")) for task in priced if task.get("currency")}),
                "tasks": group_tasks,
            }
        )
    return payload


def parse_json_field(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    if isinstance(value, str):
        try:
            loaded = json.loads(value)
        except Exception:
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return {}


def safe_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except Exception:
        return None


def safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        return int(value)
    except Exception:
        return default


def price_delta_amount(latest: dict[str, Any] | None, previous: dict[str, Any] | None) -> float | None:
    latest_price = safe_float((latest or {}).get("price"))
    previous_price = safe_float((previous or {}).get("price"))
    if latest_price is None or previous_price is None:
        return None
    return round(latest_price - previous_price, 2)


def price_delta_direction(latest: dict[str, Any] | None, previous: dict[str, Any] | None) -> str | None:
    if not latest:
        return None
    delta = price_delta_amount(latest, previous)
    if delta is None:
        return "new" if previous is None else None
    if delta < 0:
        return "down"
    if delta > 0:
        return "up"
    return "same"


def normalize_network_flight_details(details: list[Any], *, default_cabin: str) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(details, start=1):
        if not isinstance(item, dict):
            continue
        normalized.append(
            {
                "segment_index": item.get("segment_index") or index,
                "origin": item.get("origin"),
                "destination": item.get("destination"),
                "departure_date": item.get("departure_date"),
                "airline": item.get("airline"),
                "flight_no": item.get("flight_no"),
                "cabin": item.get("cabin") or default_cabin,
                "seat_class": item.get("seat_class"),
                "departure_time": item.get("departure_time"),
                "departure_airport": item.get("departure_airport"),
                "arrival_time": item.get("arrival_time"),
                "arrival_airport": item.get("arrival_airport"),
                "aircraft": item.get("aircraft"),
            }
        )
    return normalized


def snapshot_looks_valid(snapshot: dict[str, Any] | None) -> bool:
    if not snapshot:
        return False
    payload = parse_json_field(snapshot.get("raw_payload"))
    search_url = str(payload.get("search_url", "")).lower()
    title = str(payload.get("title", ""))
    if "/booking/" in search_url or "/online/list/" in search_url:
        return True
    if "飞机票查询" in title and "机票预订" in title:
        return False
    return bool(snapshot.get("price"))


def summarize_route_errors(errors: Any) -> dict[tuple[str, str], str]:
    if not isinstance(errors, list):
        return {}
    by_pair: dict[tuple[str, str], str] = {}
    for error in errors:
        text = str(error)
        match = re.search(r"provider=([^ ]+) route=([^ ]+) failed: (.+)", text)
        if match:
            by_pair[(match.group(1), match.group(2))] = match.group(3)
    return by_pair


def build_task_status(
    latest: dict[str, Any] | None,
    auto_enabled: bool,
    last_error: str | None,
    expired: bool = False,
) -> str:
    if expired:
        return "expired"
    if last_error:
        return "error"
    if latest:
        return "ok"
    if auto_enabled:
        return "scheduled"
    return "idle"


def extract_flight_number(text: Any) -> str | None:
    if not isinstance(text, str) or not text.strip():
        return None
    normalized = text.replace("\u00a0", " ").replace("\u806a", " ")
    match = re.search(r"\b([A-Z][A-Z0-9]\d{3,5})\b", normalized)
    if match:
        return match.group(1)
    return None


def extract_offer_summary(text: Any) -> dict[str, str | None]:
    if not isinstance(text, str) or not text.strip():
        return {
            "departure_airport": None,
            "arrival_time": None,
            "arrival_airport": None,
        }

    normalized = text.replace("\u00a0", " ").replace("\u806a", " ")
    parts = [part.strip() for part in normalized.split("|") if part.strip()]
    time_indices = [index for index, part in enumerate(parts) if re.fullmatch(r"\d{1,2}:\d{2}", part)]

    departure_airport = None
    arrival_time = None
    arrival_airport = None
    if len(time_indices) >= 2:
        departure_index = time_indices[0]
        arrival_index = time_indices[1]
        if departure_index + 1 < len(parts):
            departure_airport = parts[departure_index + 1]
        arrival_time = parts[arrival_index]
        if arrival_index + 1 < len(parts):
            arrival_airport = parts[arrival_index + 1]

    return {
        "departure_airport": departure_airport,
        "arrival_time": arrival_time,
        "arrival_airport": arrival_airport,
    }


def extract_flight_details(
    text: Any,
    *,
    segments: list[dict[str, Any]],
    cabin: str,
    origin: str | None = None,
    destination: str | None = None,
    departure_date: str | None = None,
) -> list[dict[str, Any]]:
    parsed = parse_flight_details_from_text(text, cabin=cabin)
    if parsed:
        for index, detail in enumerate(parsed):
            if index < len(segments):
                detail.setdefault("origin", segments[index].get("origin"))
                detail.setdefault("destination", segments[index].get("destination"))
                detail.setdefault("departure_date", segments[index].get("departure_date"))
            else:
                detail.setdefault("origin", origin)
                detail.setdefault("destination", destination)
                detail.setdefault("departure_date", departure_date)
        return parsed

    return [
        {
            "segment_index": index + 1,
            "origin": segment.get("origin"),
            "destination": segment.get("destination"),
            "departure_date": segment.get("departure_date"),
            "airline": None,
            "flight_no": None,
            "cabin": cabin,
            "departure_time": None,
            "departure_airport": None,
            "arrival_time": None,
            "arrival_airport": None,
            "aircraft": None,
        }
        for index, segment in enumerate(segments)
    ]


def parse_flight_details_from_text(text: Any, *, cabin: str) -> list[dict[str, Any]]:
    if not isinstance(text, str) or not text.strip():
        return []

    normalized = text.replace("\u00a0", " ").replace("\u806a", " ")
    parts = [part.strip() for part in normalized.split("|") if part.strip()]
    flight_positions: list[tuple[int, re.Match[str]]] = []
    for index, part in enumerate(parts):
        match = re.search(r"\b([A-Z][A-Z0-9]\d{3,5})\b", part)
        if match:
            flight_positions.append((index, match))

    details: list[dict[str, Any]] = []
    for segment_index, (part_index, match) in enumerate(flight_positions, start=1):
        part = parts[part_index]
        flight_no = match.group(1)
        airline = parts[part_index - 1] if part_index > 0 else None
        aircraft = part.replace(flight_no, "").strip(" -/") or None
        time_indices = [
            index
            for index in range(part_index + 1, len(parts))
            if re.fullmatch(r"\d{1,2}:\d{2}", parts[index])
        ]

        departure_index = time_indices[0] if time_indices else None
        arrival_index = time_indices[1] if len(time_indices) > 1 else None
        details.append(
            {
                "segment_index": segment_index,
                "airline": airline,
                "flight_no": flight_no,
                "cabin": cabin,
                "departure_time": parts[departure_index] if departure_index is not None else None,
                "departure_airport": parts[departure_index + 1] if departure_index is not None and departure_index + 1 < len(parts) else None,
                "arrival_time": parts[arrival_index] if arrival_index is not None else None,
                "arrival_airport": parts[arrival_index + 1] if arrival_index is not None and arrival_index + 1 < len(parts) else None,
                "aircraft": aircraft,
            }
        )

    return details

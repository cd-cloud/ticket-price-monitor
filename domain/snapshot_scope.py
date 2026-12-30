"""Consistency checks for stored quotes, including rows rebound by older releases."""
from __future__ import annotations

import json
from typing import Any

from domain.airlines import details_match_airlines
from domain.quotes import extract_quote_scope


def _payload(row: dict) -> dict:
    raw = row.get("raw_payload")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def quote_currency(payload: dict, default: str) -> str:
    """An explicit provider currency is authoritative. Never relabel a price."""
    return extract_quote_scope(payload)["currency"] or default


def consistent_snapshot(row: dict[str, Any]) -> bool:
    """Check immutable facts against the stored key. Dates may legitimately move."""
    raw = _payload(row)
    currency = str(row.get("currency") or "").strip().upper()
    if currency and quote_currency(raw, currency) != currency:
        return False
    key = str(row.get("route_key") or "").split("|")
    if key[0] == "multi_city" and len(key) in (5, 6):
        legs = [part.split("-", 2) for part in key[1].split("^")]
        if not all(len(leg) == 3 for leg in legs):
            return False
        segments = raw.get("segments")
        if isinstance(segments, list) and segments:
            if len(legs) != len(segments) or any(
                not isinstance(seg, dict) or [seg.get("origin"), seg.get("destination")] != leg[:2]
                for seg, leg in zip(segments, legs)
            ):
                return False
        origin, destination = legs[0][0], legs[-1][1]
        cabin, _, passengers, *airlines = key[2:]
    elif len(key) in (7, 8):
        origin, destination = key[:2]
        cabin, _, passengers, *airlines = key[4:]
    else:
        return True  # Older opaque identifiers carry no comparable itinerary.
    for field, expected in (("origin", origin), ("destination", destination),
                            ("cabin", cabin), ("passengers", passengers)):
        if row.get(field) is not None and str(row[field]).upper() != expected.upper():
            return False
    details = raw.get("flight_details")
    if airlines and isinstance(details, list) and details:
        return details_match_airlines([leg for leg in details if isinstance(leg, dict)], airlines[0].split(","))
    return True


def matches_travel_dates(row: dict, route: Any) -> bool:
    if row.get("departure_date") and row["departure_date"] != route.departure_date:
        return False
    if "return_date" in row and (row["return_date"] or "") != (getattr(route, "return_date", None) or ""):
        return False
    if getattr(route, "is_multi_city", False):
        segments = _payload(row).get("segments")
        return segments == [seg.to_dict() for seg in route.segments]
    return True

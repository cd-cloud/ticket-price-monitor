"""Helpers for parsing Ctrip itinerary payloads captured from network responses."""

from __future__ import annotations

import json
import re
from typing import Any, Iterator

from core.config_manager import RouteQuery
from providers.ctrip_support import ctrip_city_code, CTRIP_CITY_CODE_MAP


def total_price(price: dict[str, Any]) -> float | None:
    breakdown = price_breakdown(price)
    adult_price = breakdown["adult_price"]
    adult_tax = breakdown["adult_tax"]
    if adult_price is None:
        return None
    total = adult_price + (adult_tax or 0.0)
    if 200 <= total <= 100000:
        return total
    return None


def _unit_fare(unit: dict[str, Any]) -> tuple[float | None, float | None, bool]:
    raw_price = unit.get("adultPrice") if unit.get("adultPrice") not in (None, "") else unit.get("price")
    raw_tax = unit.get("adultTax") if unit.get("adultTax") not in (None, "") else unit.get("tax")
    if raw_price in (None, ""):
        seats = [seat for seat in (unit.get("flightSeatList") or []) if isinstance(seat, dict)]
        seat_prices = [
            coerce_price(seat.get("adultPrice") if seat.get("adultPrice") not in (None, "") else seat.get("price"))
            for seat in seats
        ]
        priced = [value for value in seat_prices if value is not None]
        if priced and len(priced) == len(seats):
            raw_price = sum(priced)
    price_value = coerce_price(raw_price)
    tax_value = coerce_price(raw_tax)
    has_tax = raw_tax not in (None, "") and tax_value is not None
    return price_value, tax_value, has_tax


def _unit_declared_segments(unit: dict[str, Any]) -> set[int]:
    segments: set[int] = set()
    unit_segment = int(unit.get("segmentNo", 0) or 0)
    if unit_segment:
        segments.add(unit_segment)
    for seat in unit.get("flightSeatList") or []:
        if isinstance(seat, dict):
            seat_segment = int(seat.get("segmentNo", 0) or 0)
            if seat_segment:
                segments.add(seat_segment)
    return segments


def _price_unit_summary(price: dict[str, Any]) -> dict[str, Any] | None:
    units = [unit for unit in (price.get("priceUnitList") or []) if isinstance(unit, dict)]
    if not units:
        return None
    fares = [_unit_fare(unit) for unit in units]
    if any(fare is None or fare <= 0 for fare, _, _ in fares):
        return None

    unit_segments = [_unit_declared_segments(unit) for unit in units]
    if len(units) == 1:
        one_to_one = True
        segment_count = len(unit_segments[0])
    elif all(len(segments) == 1 for segments in unit_segments):
        unique_segments = {next(iter(segments)) for segments in unit_segments}
        one_to_one = len(unique_segments) == len(units)
        segment_count = len(unique_segments)
    elif all(not segments for segments in unit_segments):
        flight_segments = {
            int(info.get("SegmentNo", 0) or 0)
            for info in extract_flight_info_list(price)
            if int(info.get("SegmentNo", 0) or 0)
        }
        one_to_one = len(flight_segments) == len(units) and len(units) >= 2
        segment_count = len(flight_segments)
    else:
        one_to_one = False
        segment_count = len(set().union(*unit_segments))

    if not one_to_one:
        return None
    return {
        "adult_price": sum(float(fare) for fare, _, _ in fares),
        "adult_tax": sum(float(tax or 0.0) for _, tax, _ in fares) if any(has_tax for _, _, has_tax in fares) else None,
        "has_explicit_tax": any(has_tax for _, _, has_tax in fares),
        "unit_count": len(units),
        "segment_count": segment_count,
        "first_unit_price": float(fares[0][0]),
    }


def price_breakdown(price: dict[str, Any]) -> dict[str, Any]:
    raw_adult = price.get("adultPrice")
    raw_tax = price.get("adultTax")
    adult_price = coerce_price(raw_adult)
    adult_tax = coerce_price(raw_tax)
    has_explicit_tax = raw_tax not in (None, "") and adult_tax is not None
    price_source = "top_level"

    unit_summary = _price_unit_summary(price)
    if unit_summary is not None:
        missing_top_level = adult_price is None or adult_price <= 0
        only_first_leg_priced = (
            adult_price is not None
            and unit_summary["unit_count"] >= 2
            and unit_summary["segment_count"] >= 2
            and abs(adult_price - unit_summary["first_unit_price"]) < 0.01
            and unit_summary["adult_price"] > adult_price
        )
        if missing_top_level or only_first_leg_priced:
            return {
                "adult_price": unit_summary["adult_price"],
                "adult_tax": unit_summary["adult_tax"],
                "has_explicit_tax": unit_summary["has_explicit_tax"],
                "price_source": "price_unit_sum",
            }

    return {
        "adult_price": adult_price,
        "adult_tax": adult_tax,
        "has_explicit_tax": has_explicit_tax,
        "price_source": price_source,
    }


def endpoint_matches(detail: dict, target: str, *, arrival: bool = False) -> bool:
    """Distinct airport aliases are strict; city codes allow their airports."""
    target = target.upper()
    airport = str(detail.get("arrival_airport" if arrival else "departure_airport") or "").upper()
    city = str(detail.get("destination" if arrival else "origin") or "").upper()
    if target in CTRIP_CITY_CODE_MAP and CTRIP_CITY_CODE_MAP[target] != target:
        return airport == target or (not airport and city == target)
    return any(ctrip_city_code(value) == ctrip_city_code(target) for value in (city, airport) if value)


def details_match_preferences(details: list[dict], route: RouteQuery) -> bool:
    from providers.ctrip_tail_parser import details_match_airlines

    cabins = {
        "economy_plus": {"economy", "premium_economy"},
        "business_first": {"business", "first"},
    }.get(route.cabin, {route.cabin})
    groups = {}
    for leg in details:
        groups.setdefault(leg.get("segment_index", 1), []).append(leg)
    return bool(details) and all(logical_legs_connected(group) for group in groups.values()) and all(
        leg.get("cabin") in cabins
        and details_match_airlines([leg], route.preferred_airlines)
        for leg in details
    )


def logical_legs_connected(details: list[dict]) -> bool:
    """Do not accept a partial/broken chain merely because its endpoints match."""
    if not details or any(not leg.get("departure_date") or not leg.get("flight_no") for leg in details):
        return False
    for left, right in zip(details, details[1:]):
        arrival = left.get("destination") or left.get("arrival_airport")
        departure = right.get("origin") or right.get("departure_airport")
        if not arrival or not departure or ctrip_city_code(str(arrival)) != ctrip_city_code(str(departure)):
            return False
    return True


def multi_city_details_are_direct(details: list[dict[str, object]], route: RouteQuery) -> bool:
    return multi_city_details_match_route(details, route, direct_only=True)


def multi_city_details_match_route(
    details: list[dict[str, object]],
    route: RouteQuery,
    *,
    direct_only: bool = False,
    transfer_policy: str | None = None,
) -> bool:
    segments = route.segments or []
    if not details or not segments:
        return False
    policy = transfer_policy or ("direct_only" if direct_only else "any")
    grouped: dict[int, list[dict[str, object]]] = {}
    for item in details:
        segment_index = int(item.get("segment_index", 0) or 0)
        grouped.setdefault(segment_index, []).append(item)
    if len(grouped) != len(segments):
        return False
    for expected_index, segment in enumerate(segments, start=1):
        flights = grouped.get(expected_index, [])
        if not flights:
            return False
        if policy == "direct_only" and len(flights) != 1:
            return False
        if policy == "transfer_only" and len(flights) < 2:
            return False
        first = flights[0]
        last = flights[-1]
        departure_date = str(first.get("departure_date") or "")[:10]
        if not endpoint_matches(first, segment.origin):
            return False
        if not endpoint_matches(last, segment.destination, arrival=True):
            return False
        if departure_date != segment.departure_date:
            return False
    return True


def walk_data_nodes(node: object) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        if isinstance(node.get("flightItineraryList"), list):
            yield node
        for value in node.values():
            yield from walk_data_nodes(value)
    elif isinstance(node, list):
        for item in node:
            yield from walk_data_nodes(item)


def build_itinerary_details(itinerary: dict[str, Any], price: dict[str, Any]) -> list[dict[str, object]]:
    details = build_multi_city_details(itinerary, price)
    if details:
        return details
    return build_domestic_online_details(itinerary, price)


def build_multi_city_details(itinerary: dict[str, Any], price: dict[str, Any]) -> list[dict[str, object]]:
    seat_map: dict[tuple[int, int], dict[str, object]] = {}
    for unit in price.get("priceUnitList") or []:
        if not isinstance(unit, dict):
            continue
        for seat in unit.get("flightSeatList") or []:
            if not isinstance(seat, dict):
                continue
            key = (int(seat.get("segmentNo", 0) or 0), int(seat.get("sequenceNo", 0) or 0))
            seat_map[key] = seat

    details: list[dict[str, object]] = []
    for flight_info in extract_flight_info_list(price):
        segment_no = int(flight_info.get("SegmentNo", 0) or 0)
        sequence_no = int(flight_info.get("SequenceNo", 0) or 0)
        seat = seat_map.get((segment_no, sequence_no), {})
        details.append(
            {
                "segment_index": segment_no,
                "airline": flight_info.get("MarketingCarrierCode"),
                "flight_no": flight_info.get("MarketingFlightNo"),
                "cabin": normalize_cabin_from_seat(seat),
                "seat_class": seat.get("seatClass"),
                "departure_time": format_ctrip_dt(flight_info.get("TakeOffDateTime")),
                "departure_airport": flight_info.get("DepartureAirportCode"),
                "arrival_time": format_ctrip_dt(flight_info.get("ArrivalDateTime")),
                "arrival_airport": flight_info.get("ArrivalAirportCode"),
                "origin": flight_info.get("DepartureCityCode"),
                "destination": flight_info.get("ArrivalCityCode"),
                "departure_date": str(flight_info.get("TakeOffDateTime", ""))[:10] or None,
                "arrival_date": str(flight_info.get("ArrivalDateTime") or "")[:10] or None,
            }
        )
    return details


def build_domestic_online_details(itinerary: dict[str, Any], price: dict[str, Any]) -> list[dict[str, object]]:
    seat_map: dict[tuple[int, int], dict[str, object]] = {}
    for unit in price.get("priceUnitList") or []:
        if not isinstance(unit, dict):
            continue
        for seat in unit.get("flightSeatList") or []:
            if not isinstance(seat, dict):
                continue
            key = (int(seat.get("segmentNo", 0) or 0), int(seat.get("sequenceNo", 0) or 0))
            seat_map[key] = seat

    details: list[dict[str, object]] = []
    for segment in itinerary.get("flightSegments") or []:
        if not isinstance(segment, dict):
            continue
        segment_no = int(segment.get("segmentNo", 0) or segment.get("segmentIndex", 0) or 1)
        for flight in segment.get("flightList") or []:
            if not isinstance(flight, dict):
                continue
            sequence_no = int(flight.get("sequenceNo", 0) or len(details) + 1)
            seat = seat_map.get((segment_no, sequence_no), {})
            departure_time = (
                flight.get("departureDateTime")
                or flight.get("takeOffDateTime")
                or flight.get("TakeOffDateTime")
            )
            arrival_time = flight.get("arrivalDateTime") or flight.get("ArrivalDateTime")
            details.append(
                {
                    "segment_index": segment_no,
                    "airline": flight.get("marketAirlineCode") or flight.get("airlineCode"),
                    "flight_no": flight.get("flightNo") or flight.get("marketFlightNo"),
                    "cabin": normalize_cabin_from_seat(seat) or normalize_cabin_code(price.get("cabin")),
                    "seat_class": seat.get("seatClass"),
                    "departure_time": format_ctrip_dt(departure_time),
                    "departure_airport": flight.get("departureAirportCode"),
                    "arrival_time": format_ctrip_dt(arrival_time),
                    "arrival_airport": flight.get("arrivalAirportCode"),
                    "origin": flight.get("departureCityCode") or flight.get("departureAirportCode"),
                    "destination": flight.get("arrivalCityCode") or flight.get("arrivalAirportCode"),
                    "departure_date": str(departure_time or "")[:10] or None,
                    "arrival_date": str(arrival_time or "")[:10] or None,
                }
            )
    return details


def extract_flight_info_list(price: dict[str, Any]) -> list[dict[str, Any]]:
    luggage_visa_key = price.get("luggageVisaKey")
    if not isinstance(luggage_visa_key, str) or not luggage_visa_key.strip():
        return []
    try:
        payload = json.loads(luggage_visa_key)
    except Exception:
        return []
    criteria = payload.get("criteria")
    if not isinstance(criteria, dict):
        return []
    items = criteria.get("FlightInfoList")
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def normalize_cabin_from_seat(seat: dict[str, object]) -> str | None:
    cabin = str(seat.get("cabinClass", "") or "").upper()
    mapping = {
        "Y": "economy",
        "C": "business",
        "J": "business",
        "F": "first",
        "W": "premium_economy",
        "S": "premium_economy",
    }
    return mapping.get(cabin)


def normalize_cabin_code(value: object) -> str | None:
    text = str(value or "").upper()
    return {"F": "first", "C": "business", "J": "business",
            "W": "premium_economy", "S": "premium_economy", "Y": "economy"}.get(text)


def format_ctrip_dt(value: object) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    parts = text.replace("T", " ").split(" ")
    if len(parts) == 2:
        return parts[1][:5]
    return text[:5] or None


def coerce_price(value: object) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.replace(",", "").strip()
        if re.fullmatch(r"\d+(\.\d+)?", text):
            return float(text)
    return None

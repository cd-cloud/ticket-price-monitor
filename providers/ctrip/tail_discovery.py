"""Ctrip tail-discovery page parsing and diagnostics helpers.

The main BrowserAutomation class still owns browser lifecycle and network
helpers. This module owns page-level tail-discovery fallback parsing and local
diagnostic artifacts so the coordinator can keep slimming down over time.
"""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from browser.adaptive_selectors import observe_selector_candidates
from providers.ctrip.support import ctrip_city_code, is_ctrip_https_url
from core.html_text_cleaner import clean_html_text
from providers import ctrip
from providers.ctrip import itinerary as ctrip_itinerary
from providers.ctrip import network_parser as ctrip_network_parser
from providers.ctrip import tail_parser as ctrip_tail_parser
from providers.response_capture import sanitize_url
from core.private_files import (
    atomic_write_text,
    debug_capture_directory,
    debug_capture_enabled,
    make_file_private,
)


LOGGER = logging.getLogger(__name__)


def response_store_has_flight_itineraries(response_store: list[dict], *, data_walker: Any) -> bool:
    for item in response_store:
        if not is_ctrip_https_url(item.get("url")):
            continue
        payload = item.get("payload")
        if not isinstance(payload, dict):
            continue
        for _data_node in data_walker(payload):
            return True
    return False


def extract_tail_matches_from_network(
    automation: Any,
    response_store: list[dict],
    *,
    origin: str,
    transfer: str,
    destination: str,
    preferred_airlines: list[str] | None = None,
) -> list[dict[str, object]]:
    matches = []
    for item in response_store:
        if not is_ctrip_https_url(item.get("url")):
            continue
        if item.get("status", 200) != 200:
            continue
        generation = getattr(response_store, "generation", None)
        if generation is not None and item.get("query_generation") != generation:
            continue
        payload = item.get("payload")
        if not isinstance(payload, dict):
            continue
        for data_node in ctrip_itinerary.walk_data_nodes(payload):
            itineraries = data_node.get("flightItineraryList")
            if not isinstance(itineraries, list):
                continue
            for itinerary in itineraries:
                if not isinstance(itinerary, dict):
                    continue
                for price in itinerary.get("priceList") or []:
                    if not isinstance(price, dict):
                        continue
                    total = ctrip_itinerary.total_price(price)
                    if total is None:
                        continue
                    details = ctrip_itinerary.build_itinerary_details(itinerary, price)
                    if not details_match_tail_route(details, origin, transfer, destination):
                        continue
                    if not ctrip_tail_parser.details_match_airlines(details, preferred_airlines):
                        continue
                    matches.append(deepcopy({
                        "total_price": total, "details": details,
                        "detail_source": "network_exact", "detail_quality": "complete",
                        "response_url": sanitize_url(item.get("url")),
                        "query_generation": item.get("query_generation"),
                    }))
    return sorted(matches, key=lambda item: float(item["total_price"]))


def extract_tail_match_from_network(automation: Any, response_store: list[dict], **kwargs):
    """Compatibility helper; discovery consumes the plural interface."""
    matches = extract_tail_matches_from_network(automation, response_store, **kwargs)
    return matches[0] if matches else None


def network_diagnostics(
    automation: Any,
    response_store: list[dict],
    *,
    origin: str,
    transfer: str,
    destination: str,
    preferred_airlines: list[str] | None = None,
) -> str:
    itinerary_count = 0
    priced_count = 0
    route_like_count = 0
    transfer_like_count = 0
    airline_filtered_count = 0
    top_routes: list[str] = []
    sample_urls: list[str] = []
    seen_routes: set[str] = set()
    for item in response_store:
        url = sanitize_url(item.get("url"))
        if url and len(sample_urls) < 4:
            sample_urls.append(url[:120])
        payload = item.get("payload")
        if not isinstance(payload, dict):
            continue
        for data_node in ctrip_itinerary.walk_data_nodes(payload):
            itineraries = data_node.get("flightItineraryList")
            if not isinstance(itineraries, list):
                continue
            for itinerary in itineraries:
                if not isinstance(itinerary, dict):
                    continue
                itinerary_count += 1
                for price in itinerary.get("priceList") or []:
                    if not isinstance(price, dict):
                        continue
                    total = ctrip_itinerary.total_price(price)
                    if total is None:
                        continue
                    priced_count += 1
                    details = ctrip_itinerary.build_itinerary_details(itinerary, price)
                    summary = summarize_tail_details(details)
                    if summary and summary not in seen_routes and len(top_routes) < 5:
                        top_routes.append(f"{summary} ¥{total:.0f}")
                        seen_routes.add(summary)
                    route_like = bool(details) and code_matches_target(
                        details[0].get("origin") or details[0].get("departure_airport"),
                        origin,
                    ) and code_matches_target(
                        details[-1].get("destination") or details[-1].get("arrival_airport"),
                        destination,
                    )
                    if route_like:
                        route_like_count += 1
                    if details_match_tail_route(details, origin, transfer, destination):
                        transfer_like_count += 1
                        if preferred_airlines and not ctrip_tail_parser.details_match_airlines(details, preferred_airlines):
                            airline_filtered_count += 1
    if itinerary_count == 0:
        suffix = f" sample_urls={' | '.join(sample_urls)}" if sample_urls else ""
        return f"Network diagnostics: {len(response_store)} captured responses, no flightItineraryList found.{suffix}"
    parts = [
        f"Network diagnostics: itineraries={itinerary_count}",
        f"priced={priced_count}",
        f"same_route={route_like_count}",
        f"via_{transfer}={transfer_like_count}",
    ]
    if preferred_airlines:
        parts.append(f"airline_filtered={airline_filtered_count}")
    if top_routes:
        parts.append("sample_routes=" + " / ".join(top_routes))
    return ", ".join(parts) + "."


def summarize_tail_details(details: list[dict[str, object]]) -> str:
    if not details:
        return ""
    points: list[str] = []
    first = details[0]
    first_origin = first.get("origin") or first.get("departure_airport")
    if first_origin:
        points.append(str(first_origin).upper())
    for detail in details:
        arrival = detail.get("destination") or detail.get("arrival_airport")
        if arrival:
            points.append(str(arrival).upper())
    airlines = ",".join(
        str(detail.get("airline") or "").upper()
        for detail in details
        if detail.get("airline")
    )
    route = "->".join(points)
    return f"{route}({airlines})" if airlines else route


def tail_network_route_stats(
    response_store: list[dict],
    *,
    origin: str,
    transfer: str,
    destination: str,
    preferred_airlines: list[str] | None = None,
) -> dict[str, int]:
    stats = {"itineraries": 0, "same_route": 0, "via_transfer": 0, "airline_filtered": 0}
    for item in response_store:
        payload = item.get("payload")
        if not isinstance(payload, dict):
            continue
        for data_node in ctrip_itinerary.walk_data_nodes(payload):
            itineraries = data_node.get("flightItineraryList")
            if not isinstance(itineraries, list):
                continue
            for itinerary in itineraries:
                if not isinstance(itinerary, dict):
                    continue
                for price in itinerary.get("priceList") or []:
                    if not isinstance(price, dict) or ctrip_itinerary.total_price(price) is None:
                        continue
                    stats["itineraries"] += 1
                    details = ctrip_itinerary.build_itinerary_details(itinerary, price)
                    if not details:
                        continue
                    same_route = code_matches_target(
                        details[0].get("origin") or details[0].get("departure_airport"), origin
                    ) and code_matches_target(
                        details[-1].get("destination") or details[-1].get("arrival_airport"), destination
                    )
                    if same_route:
                        stats["same_route"] += 1
                    if details_match_tail_route(details, origin, transfer, destination):
                        stats["via_transfer"] += 1
                        if not ctrip_tail_parser.details_match_airlines(details, preferred_airlines):
                            stats["airline_filtered"] += 1
    return stats


def classify_tail_no_match(stats: dict[str, int], *, has_no_results_notice: bool = False) -> str:
    # A loaded page, no-results banner or one partial response is not a
    # coverage certificate. Keep this retryable rather than caching absence.
    return "search_inconclusive" if stats.get("same_route") or has_no_results_notice else "parse_incomplete"


def details_match_tail_route(
    details: list[dict[str, object]],
    origin: str,
    transfer: str,
    destination: str,
) -> bool:
    if len(details) < 2:
        return False
    first = details[0]
    last = details[-1]
    if not code_matches_target(first.get("origin") or first.get("departure_airport"), origin):
        return False
    if not code_matches_target(last.get("destination") or last.get("arrival_airport"), destination):
        return False

    for left, right in zip(details, details[1:]):
        arrival = left.get("destination") or left.get("arrival_airport")
        departure = right.get("origin") or right.get("departure_airport")
        if code_matches_target(arrival, transfer) or code_matches_target(departure, transfer):
            return True
    return False


def code_matches_target(value: object, target: str) -> bool:
    if not value:
        return False
    source = str(value).upper()
    normalized_target = str(target).upper()
    return source == normalized_target or ctrip_city_code(source) == ctrip_city_code(normalized_target)


async def start_trace(
    context: Any,
    *,
    origin: str,
    transfer: str,
    destination: str,
    departure_date: str,
    runtime_dir: Path | None = None,
) -> bool:
    if runtime_dir is None or debug_capture_directory(runtime_dir, "tail_traces") is None:
        return False
    try:
        await context.tracing.start(
            name=f"ctrip_tail_{origin}_{transfer}_{destination}_{departure_date}",
            screenshots=True,
            snapshots=True,
            sources=True,
        )
        return True
    except Exception as exc:
        LOGGER.info("failed to start ctrip tail trace: %s", exc)
        return False


async def stop_trace(automation: Any, context: Any, *, trace_started: bool):
    if not trace_started:
        return None
    trace_dir = debug_capture_directory(
        automation.app_config.runtime_dir, "tail_traces"
    )
    if trace_dir is None:
        try:
            await context.tracing.stop()
        except Exception:
            pass
        return None
    trace_path = trace_dir / f"ctrip_tail_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}.zip"
    try:
        await context.tracing.stop(path=str(trace_path))
        return make_file_private(trace_path)
    except Exception as exc:
        LOGGER.info("failed to stop ctrip tail trace: %s", exc)
        try:
            await context.tracing.stop()
        except Exception:
            pass
        return None


async def goto_tail_results(automation: Any, provider: Any, route: Any, page: Any) -> None:
    await automation._throttle(provider)
    search_url = automation._build_search_url(provider, route)
    await page.goto(search_url, wait_until="domcontentloaded", timeout=provider.timeout_ms)
    try:
        await page.wait_for_load_state("networkidle", timeout=max(5000, provider.timeout_ms // 3))
    except Exception:
        pass
    if not ctrip.is_ctrip_results_url(page.url):
        raise RuntimeError(
            f"Ctrip direct result URL did not open for route {route.route_key}. "
            f"Current URL: {sanitize_url(page.url) or '[url]'}"
        )
    await page.wait_for_timeout(3500)
    await automation._prepare_results_page(provider, page, route)
    await automation._ensure_ctrip_results_date(page, route, provider.timeout_ms)
    await automation._wait_for_results(provider, page)


async def warm_tail_result_data(automation: Any, page: Any, response_store: list[dict]) -> dict:
    from providers.ctrip.result_wait import wait_for_progressive_results
    return await wait_for_progressive_results(page, response_store)


async def extract_tail_matches_from_page(page: Any, **kwargs) -> list[dict[str, object]]:
    cards = await ctrip_tail_parser.extract_transit_cards_from_page(page)
    matches = [match for card in cards
               if (match := ctrip_tail_parser.find_tail_match_from_cards([card], **kwargs))]
    if matches:
        return matches
    try:
        text = await page.locator("body").inner_text()
    except Exception:
        text = ""
    blocks = await ctrip_tail_parser.text_blocks_from_page(page, text)
    matches = [match for block in blocks
               if (match := ctrip_tail_parser.find_tail_match_from_text_blocks([block], **kwargs))]
    if matches:
        return matches
    try:
        cleaned = clean_html_text(await page.content(), url=page.url)
    except Exception:
        return []
    for block in ctrip_tail_parser.split_result_blocks(str(cleaned.get("text") or "")):
        match = ctrip_tail_parser.find_tail_match_from_text_blocks([block], **kwargs)
        if match:
            match.update(detail_source="cleaned_text_fallback", detail_quality="needs_review",
                         text_cleaner={key: cleaned.get(key) for key in ("engine", "available", "length")})
            matches.append(match)
    return matches


async def extract_tail_match_from_page(page: Any, **kwargs) -> dict[str, object] | None:
    matches = await extract_tail_matches_from_page(page, **kwargs)
    return min(matches, key=lambda item: float(item["total_price"])) if matches else None


async def extract_tail_page_diagnostics(
    automation: Any,
    page: Any,
    *,
    response_store: list[dict] | None = None,
    origin: str = "",
    transfer: str,
    destination: str = "",
    preferred_airlines: list[str] | None = None,
) -> str:
    if not debug_capture_enabled():
        return "Detailed Ctrip page diagnostics are disabled."
    try:
        text = await page.locator("body").inner_text(timeout=5000)
    except Exception as exc:
        return f"Could not read result page text: {exc}"

    try:
        cleaned = clean_html_text(await page.content(), url=page.url)
    except Exception:
        cleaned = {}
    cleaned_text = str(cleaned.get("text") or "")
    cards = await ctrip_tail_parser.extract_transit_cards_from_page(page)
    blocks = await ctrip_tail_parser.text_blocks_from_page(page, text)
    for block in ctrip_tail_parser.split_result_blocks(cleaned_text):
        if block and block not in blocks:
            blocks.append(block)
    preview_text = cleaned_text or text
    message = ctrip_tail_parser.build_diagnostics(
        cards,
        blocks,
        transfer=transfer,
        page_preview=" ".join(preview_text.split())[:260],
    )
    if cleaned:
        message = (
            f"{message} | Text cleaner: {cleaned.get('engine')} "
            f"available={cleaned.get('available')} length={cleaned.get('length')}."
        )
    network_message = automation._ctrip_tail_network_diagnostics(
        response_store or [],
        origin=origin,
        transfer=transfer,
        destination=destination,
        preferred_airlines=preferred_airlines,
    )
    if network_message:
        message = f"{message} | {network_message}"
    return message


async def dump_tail_diagnostics(
    automation: Any,
    page: Any,
    *,
    response_store: list[dict],
    origin: str,
    transfer: str,
    destination: str,
    departure_date: str,
) -> dict[str, str] | None:
    dump_dir = debug_capture_directory(
        automation.app_config.runtime_dir, "tail_diagnostics"
    )
    if dump_dir is None:
        return None
    try:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        prefix = dump_dir / f"ctrip_tail_{origin}_{transfer}_{destination}_{departure_date}_{stamp}"
        screenshot_path = prefix.with_suffix(".png")
        html_path = prefix.with_suffix(".html")
        text_path = prefix.with_suffix(".txt")
        clean_text_path = prefix.with_suffix(".clean.txt")
        json_path = prefix.with_suffix(".json")
        await page.screenshot(path=str(screenshot_path), full_page=True)
        make_file_private(screenshot_path)
        html = await page.content()
        atomic_write_text(html_path, html)
        try:
            body_text = await page.locator("body").inner_text(timeout=5000)
        except Exception:
            body_text = ""
        atomic_write_text(text_path, body_text)
        cleaned = clean_html_text(html, url=page.url)
        atomic_write_text(clean_text_path, str(cleaned.get("text") or ""))
        try:
            selector_observations = await observe_selector_candidates(
                page,
                ctrip_tail_parser.TRANSIT_CARD_SELECTORS,
            )
        except Exception as exc:
            selector_observations = [{"error": str(exc)}]
        payload = {
            "route": {
                "origin": origin,
                "transfer": transfer,
                "destination": destination,
                "departure_date": departure_date,
            },
            "page": {
                "url": sanitize_url(page.url),
                "title": await page.title(),
            },
            "text_cleaner": {
                "available": cleaned.get("available"),
                "engine": cleaned.get("engine"),
                "reason": cleaned.get("reason"),
                "length": cleaned.get("length"),
                "clean_text_path": str(clean_text_path),
                "raw_text_length": len(body_text),
            },
            "adaptive_selectors": selector_observations,
            "network": {
                "captured_count": len(response_store),
                "has_flight_itinerary_list": automation._response_store_has_flight_itineraries(response_store),
                "responses": [
                    ctrip_network_parser.summarize_response_for_diagnostics(item)
                    for item in response_store[-120:]
                ],
            },
            "captured_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        atomic_write_text(json_path, json.dumps(payload, ensure_ascii=False, indent=2))
        return {
            "json_path": str(json_path),
            "screenshot_path": str(screenshot_path),
            "html_path": str(html_path),
            "text_path": str(text_path),
            "clean_text_path": str(clean_text_path),
        }
    except Exception as exc:
        LOGGER.info("failed to dump ctrip tail diagnostics: %s", exc)
        return None

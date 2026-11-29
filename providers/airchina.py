"""Air China orchestration following the Ctrip provider module boundaries.

Sessions and throttling belong to the shared runtime; selectors and validation
belong to Air China. Inspection is usable now. Production query remains gated.
No Ctrip selectors, login retries, profile rotation or generic price fallback.
"""
from __future__ import annotations

import re

from providers.airchina_page import QUERY_NOT_READY, build_search_url, classify_page
from providers.airchina_result import build_preview_result
from providers.airchina_result_wait import wait_for_results
from providers.airchina_notices import NoticeHandler
from providers.airchina_form import FormEntry, validate_entry
from providers.airchina_requery import ResultsRequery
from providers.base import ParsedProviderResult, ProviderQueryOutcome
from tail.tail_quotes import quote_terms


name = "airchina"
supports_multi_city = False
supports_tail_discovery = False


def outcome_from_inspection_report(route, report: dict) -> ProviderQueryOutcome:
    """Convert a validated Air China inspection report into a formal snapshot outcome.

    Never accepts unverified/paused/blocked pages; marks price explicitly as
    per-adult tax-excluded starting fare so cross-provider comparison stays safe.
    """
    state = str((report or {}).get("state") or "")
    message = str((report or {}).get("message") or "").strip()
    if state not in {"reference_fares_observed", "fare_products_observed"}:
        raise RuntimeError(message or f"国航查询未获得有效报价（状态：{state or 'unknown'}）。")

    preview = (report or {}).get("reference_preview") or {}
    offers = preview.get("offers") or []
    if not offers:
        raise RuntimeError(message or "国航未返回符合当前舱位与航司条件的直飞报价。")

    best = min(
        offers,
        key=lambda item: (
            float(item["reference_fare"]),
            str(item.get("departure_time") or ""),
            str(item.get("flight_no") or ""),
        ),
    )
    price = float(best["reference_fare"])
    flight_no = best.get("flight_no")
    dep_time = best.get("departure_time")
    arr_time = best.get("arrival_time")
    dep_airport = best.get("departure_airport_text") or route.origin
    arr_airport = best.get("arrival_airport_text") or route.destination
    airline = best.get("marketing_airline") or (flight_no[:2] if isinstance(flight_no, str) and len(flight_no) >= 2 else "CA")
    row_text = (
        f"Air China | {flight_no or '-'} | {dep_time or '-'} | {dep_airport} | "
        f"{arr_time or '-'} | {arr_airport} | ¥{price:g} 起(不含税)"
    )
    flight_details = [
        {
            "segment_index": 1,
            "origin": route.origin,
            "destination": route.destination,
            "departure_date": best.get("departure_date") or route.departure_date,
            "airline": airline,
            "flight_no": flight_no,
            "cabin": best.get("cabin") or route.cabin,
            "seat_class": None,
            "departure_time": dep_time,
            "departure_airport": dep_airport,
            "arrival_time": arr_time,
            "arrival_airport": arr_airport,
            "aircraft": None,
        }
    ]
    final_url = build_search_url(route)
    return ParsedProviderResult(
        provider="airchina",
        price=price,
        final_url=final_url,
        title=f"国航 {route.origin}->{route.destination} {route.departure_date}",
        departure_time=dep_time,
        row_text=row_text,
        flight_details=flight_details,
        parser="airchina_visible_oneway",
        confidence="medium",
        extra_payload={
            "detail_quality": "complete",
            "detail_source": "airchina_official_dom",
            "price_kind": "starting_fare",
            "alternatives_count": len(offers),
            "query_policy": (report or {}).get("query_policy"),
            "quote_terms": quote_terms(
                "airchina",
                route.passengers,
                "CNY",
                price_basis="per_person",
                tax_included=False,
                priced_passengers=1,
                source_price_field="visible_starting_fare",
            ),
            "validation": {
                "status": "valid",
                "scope": "direct_oneway_starting_fare_excl_tax",
                "version": 1,
            },
        },
    ).to_outcome()


def validate_inspection(route, *, flight_no=None, manual_wait_seconds=0):
    target = build_search_url(route)
    if flight_no:
        if not re.fullmatch(r"[A-Z]{2}\d{3,4}", flight_no):
            raise ValueError("请提供明确航班号，例如 CA1549。")
        if route.cabin not in {"economy", "business"}:
            raise ValueError("当前票价详情只支持 economy / business。")
    if not 0 <= manual_wait_seconds <= 300:
        raise ValueError("人工处理等待时间必须为 0 到 300 秒。")
    return target


async def query(runtime, provider, route, page, response_store):
    """Future FlightProvider integration seam; never return a fake total price."""
    raise RuntimeError(QUERY_NOT_READY)


async def inspect(runtime, provider, route, page, *, flight_no=None, manual_wait_seconds=0,
                  progress=None, manual_handler=None, auto_confirm_notices=False, notice_callback=None,
                  diagnostic_callback=None, entry_mode="direct", entry_callback=None, access_callback=None):
    """Navigate once, classify, wait for stable evidence, optionally expand ONE cabin.

    Caller owns context lifetime and local report persistence. Runtime is the
    same ProviderRuntime facade used by Ctrip, not BrowserAutomation internals.
    """
    target = validate_inspection(
        route, flight_no=flight_no, manual_wait_seconds=manual_wait_seconds,
    )
    validate_entry(route, entry_mode)
    notices = NoticeHandler(enabled=auto_confirm_notices, callback=notice_callback)
    entry_evidence = None
    verification_cleared = False

    def finish(result):
        if access_callback and result.get("state") in {"needs_verification", "blocked"}:
            access_callback(result["state"])
        return {**result, "notices": notices.entries, "entry_mode": entry_mode,
                "entry_evidence": entry_evidence, "verification_cleared": verification_cleared}
    if progress:
        progress("navigating")
    await runtime.throttle(provider)
    if entry_mode in {"form", "results"}:
        entry_class = ResultsRequery if entry_mode == "results" else FormEntry
        entry_options = {"callback": entry_callback, "progress": progress}
        if entry_mode == "form":
            entry_options["manual_handler"] = manual_handler
        entered = await entry_class(page, route, **entry_options).run(provider.timeout_ms)
        entry_evidence = entered["entry_evidence"]
        verification_cleared = bool(entry_evidence.get("verification_cleared"))
        if entered["state"] != "query_submitted":
            from providers.airchina_result import MESSAGES
            # Manual inspection only: keep the failed document alive until the
            # user ends inspection, cancels, or the outer task deadline expires.
            # Never rerun entry or interpret a manually changed page as a quote.
            if entry_mode == "form" and manual_handler is not None and entered["state"] == "form_entry_unverified":
                await manual_handler("form_inspection")
            return finish({
                **entered, "message": MESSAGES[entered["state"]] + " 表单入口已停止，不会自动重提或改走直达。"
                + (" 结果页续查未确认完成；旧列表不作为本次查询结果。" if entry_mode == "results" else ""),
                "quote_saved": False, "parser_ready": False, "coverage_complete": False,
            })
        # SPA transition: homepage HTTP status is NOT a result-page response.
        status = None
    else:
        response = await page.goto(target, wait_until="domcontentloaded", timeout=provider.timeout_ms)
        status = getattr(response, "status", None)
    if status is None or status < 400:
        await page.wait_for_timeout(3000)
    text = await page.locator("body").inner_text(timeout=5000)
    report = classify_page(page.url, text, target, http_status=status)
    if access_callback and report["state"] in {"needs_verification", "blocked"}:
        access_callback(report["state"])
    if manual_wait_seconds and report["state"] in {
        "needs_verification", "needs_notice_confirmation", "query_page_unverified",
    }:
        print(f"国航诊断：请自行查看浏览器；将在 {manual_wait_seconds} 秒后重新读取页面。"
              "程序不会操作验证、提示确认或预订按钮。")
        await page.wait_for_timeout(manual_wait_seconds * 1000)
        text = await page.locator("body").inner_text(timeout=5000)
        report = classify_page(page.url, text, target, http_status=status)
    # Only a user signal resumes the SAME page. No navigation/search retry.
    for manual_round in range(4):
        if auto_confirm_notices and report["state"] in {"query_page_unverified", "needs_notice_confirmation"}:
            if progress:
                progress("reading_notices")
            state = await notices.handle(page, target)
            if state == "clear":
                text = await page.locator("body").inner_text(timeout=5000)
                report = classify_page(page.url, text, target, http_status=status)
            else:
                from providers.airchina_result import MESSAGES
                report.update(state=state, message=MESSAGES[state])
        if report["state"] in {"needs_verification", "needs_notice_confirmation"}:
            if manual_handler is None or manual_round == 3:
                return finish(report)
            access_state = report["state"]
            await manual_handler(access_state)
            text = await page.locator("body").inner_text(timeout=5000)
            report = classify_page(page.url, text, target, http_status=status)
            if access_state == "needs_verification" and report["state"] != "needs_verification":
                verification_cleared = True
            if report["state"] in {"needs_verification", "needs_notice_confirmation"}:
                continue
        if report["state"] != "query_page_unverified":
            return finish(report)
        if progress:
            progress("reading_results")
        waited = await wait_for_results(
            page, route, expected_url=target, timeout_ms=min(provider.timeout_ms, 30000),
            diagnostic_callback=diagnostic_callback,
        )
        products = None
        if waited["state"] == "reference_fares_observed" and flight_no:
            from providers.airchina_products import expand_fare_products
            if progress:
                progress("reading_products")
            products = await expand_fare_products(
                page, route, flight_no=flight_no, cabin=route.cabin,
                timeout_ms=min(provider.timeout_ms, 10000),
            )
        report = {**report, **build_preview_result(waited, products)}
        if report["state"] not in {"needs_verification", "needs_notice_confirmation"}:
            return finish(report)
    return finish(report)

"""Offline real-Chrome smoke for R1.5 Air China recovery state machine, scope UI and experiment-to-route.

Uses an isolated TestClient app in a temporary directory and Playwright route interception.
No airline I/O, no real runtime/.env reads, never touches port 8765.
"""
import argparse
import asyncio
import copy
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from playwright.async_api import async_playwright, expect

from web.web_ui import create_app


def write_isolated_config(config_path: Path) -> None:
    base_dir = config_path.parent
    runtime_dir = base_dir / "runtime"
    output_dir = base_dir / "output"
    config = {
        "storage": {
            "runtime_dir": str(runtime_dir),
            "output_dir": str(output_dir),
            "database_path": str(runtime_dir / "prices.db"),
            "encrypted_credentials_path": str(runtime_dir / "credentials.enc.json"),
            "salt_file": str(runtime_dir / "master.salt"),
            "log_file": str(runtime_dir / "flight_tracker.log"),
        },
        "defaults": {"locale": "zh-CN", "currency": "CNY"},
        "scheduler": {"timezone": "Asia/Shanghai"},
        "providers": {
            "ctrip": {
                "enabled": True,
                "login_url": "https://example.invalid/ctrip-login",
                "search_url_template": "https://example.invalid/ctrip/{origin}-{destination}",
                "storage_state_file": str(runtime_dir / "profiles/ctrip-state.json"),
            },
            "airchina": {
                "enabled": True,
                "login_url": "https://example.invalid/airchina-login",
                "search_url_template": "https://example.invalid/airchina/{origin}-{destination}/{departure_date}",
                "storage_state_file": str(runtime_dir / "profiles/airchina-state.json"),
            },
        },
        "routes": [],
    }
    config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")


def airchina_terms() -> dict:
    return {
        "currency": "CNY", "price_basis": "per_person", "tax_included": False,
        "priced_passengers": 1, "source_price_field": "visible_starting_fare",
        "tax_included_by_default": False,
    }


def ctrip_terms() -> dict:
    return {"currency": "CNY", "price_basis": "per_person", "tax_included": True, "priced_passengers": 1}


async def run(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    future_date = (date.today() + timedelta(days=20)).isoformat()
    second_date = (date.today() + timedelta(days=35)).isoformat()
    stale_observed = (datetime.now().astimezone() - timedelta(hours=5)).isoformat()

    key_a = f"PEK|SHA|{future_date}||economy|any|1"
    key_b = f"SHA|CTU|{future_date}||economy|any|1"
    key_c = f"CAN|PEK|{future_date}||economy|any|1"
    key_d = f"PEK|CAN|{future_date}||economy|any|1"
    key_e = f"SHA|HGH|{future_date}||economy|any|1"

    def base_task(route_key, provider, origin, destination, transfer_policy="any"):
        return {
            "route_key": route_key, "provider": provider, "origin": origin, "destination": destination,
            "route_type": "one_way", "departure_date": future_date, "return_date": None,
            "cabin": "economy", "transfer_policy": transfer_policy, "passengers": 1,
            "preferred_airlines": [], "currency": "CNY", "status": "idle",
            "latest_price": None, "stale_latest_price": None, "stale_last_query_time": None,
            "previous_price": None, "latest_price_delta_amount": None, "latest_price_delta_direction": None,
            "last_query_time": None, "last_error": None, "last_error_at": None,
            "is_expired": False, "date_snapshot_mismatch": False,
            "target_price": None, "target_currency": "CNY", "target_currency_mismatch": False,
            "target_price_hit": False, "target_price_reference_below": False, "target_price_scope_note": "",
            "price_scope_label": "", "price_scope_changed": False,
            "effective_transfer_policy": "direct_only" if provider == "airchina" else transfer_policy,
            "transfer_scope_note": "仅直飞（国航暂不查中转）" if provider == "airchina" and transfer_policy != "direct_only" else "",
            "coverage_note": f"仅 {origin}–{destination} 直飞" if provider == "airchina" else "",
            "error_kind": "", "recovery_mode": "", "retry_after_seconds": 0,
            "auto_query_enabled": False, "auto_query_next_run_at": None,
            "lowest_flight_no": None, "lowest_departure_time": None, "lowest_departure_airport": None,
            "lowest_arrival_time": None, "lowest_arrival_airport": None, "lowest_flight_details": [],
            "quote_terms": None,
        }

    def airchina_error_task(route_key, origin, destination, msg, kind, mode, **extra):
        t = base_task(route_key, "airchina", origin, destination)
        t.update({
            "status": "error", "last_error": msg, "error_kind": kind, "recovery_mode": mode,
            "quote_terms": airchina_terms(), "price_scope_label": "每成人不含税起价",
        })
        t.update(extra)
        return t

    task_a = airchina_error_task(
        key_a, "PEK", "SHA",
        "国航安全验证未通过，需要人工在浏览器完成验证后重试", "verify", "verify_in_session",
        stale_latest_price=680, stale_last_query_time=stale_observed,
        target_price=500, target_price_scope_note="不含税起价口径，机建燃油另计",
    )
    # Task B starts as plain retry_once timeout (no session recovery button); Phase 2 turns it into verify_in_session.
    task_b = airchina_error_task(
        key_b, "SHA", "CTU", "国航查询超时，可稍后重试", "timeout", "retry_once",
    )
    task_c = airchina_error_task(
        key_c, "CAN", "PEK", "国航查询保护暂停：限流冷却中", "rate_limit", "rate_limit_wait",
        retry_after_seconds=45, latest_price=310, status="ok", target_price=350,
        target_price_reference_below=True, target_price_hit=False,
        target_price_scope_note="不含税起价口径，机建燃油另计", price_scope_changed=True,
    )
    # Note: status "ok" with rate_limit error would confuse statusBadge; use status "warning" with last_error so B and C realistic.
    task_c["status"] = "error"
    task_c["stale_latest_price"] = None

    task_d = base_task(key_d, "ctrip", "PEK", "CAN")
    task_d.update({
        "status": "ok", "latest_price": 520, "target_price": 600, "target_price_hit": True,
        "quote_terms": ctrip_terms(), "coverage_note": "含同城机场",
        "lowest_flight_no": "CA1502", "lowest_departure_time": "09:00",
    })
    task_e = airchina_error_task(
        key_e, "SHA", "HGH", "国航查询超时，可稍后重试", "timeout", "retry_once",
    )

    state = {
        "tasks": [task_a, task_b, task_c, task_d, task_e],
        "run_mode": {"active": False, "allow_finish": False, "stage": "国航：正在加载航班列表", "polls": 0, "on_finish": None},
    }
    monitor = {"state": "closed", "active": False, "run_seq": 0, "message": "国航监控会话尚未打开"}
    prepare_cfg = {"delay_s": 1.25, "async_preparing": True, "ready_polls": 2, "polls": 0, "instant_message": "国航窗口已就绪，请完成验证后点击继续查询"}
    state["verify_probe"] = {"cleared": False, "keys": []}
    state["on_continue_hook"] = None
    prepare_bodies = []
    continue_bodies = []
    status_log = []
    experiment_posts = []
    unexpected_mutations = []
    external_urls = []
    page_errors = []

    def recover_task(t, price):
        t.update({
            "status": "ok", "last_error": None, "error_kind": "", "recovery_mode": "", "last_error_at": None,
            "latest_price": price, "stale_latest_price": None, "last_query_time": datetime.now().astimezone().isoformat(),
            "target_price": 500, "target_price_hit": False, "target_price_reference_below": price <= 500,
            "latest_price_delta_amount": None, "latest_price_delta_direction": None, "price_scope_changed": False,
            "lowest_flight_no": "CA1501", "lowest_departure_time": "08:30", "lowest_arrival_time": "10:55",
            "lowest_departure_airport": "PEK", "lowest_arrival_airport": "SHA",
            "lowest_flight_details": [{
                "segment_index": 1, "origin": "PEK", "destination": "SHA", "flight_no": "CA1501",
                "departure_time": "08:30", "arrival_time": "10:55",
                "departure_airport": "PEK", "arrival_airport": "SHA", "cabin": "economy",
            }],
        })

    def build_dashboard():
        payload = copy.deepcopy(baseline_dashboard)
        rm = state["run_mode"]
        running = bool(rm["active"])
        progress = copy.deepcopy(payload.get("run_feedback", {}).get("progress", {}))
        progress.update({
            "running": running,
            "total_targets": 2 if running or monitor["run_seq"] > 0 else 0,
            "completed_targets": 0 if running else (2 if monitor["run_seq"] > 0 else 0),
            "saved": 1 if (monitor["run_seq"] > 0 and not running) else 0,
            "current_stage": rm["stage"] if running else "",
            "current_target": {"provider": "airchina", "route_key": key_a, "route_display": "北京 PEK → 上海 SHA"} if running else {},
            "errors": [], "recent_failures": [],
            "recent_successes": ([{
                "provider": "airchina", "route_key": key_a, "route_display": "北京 PEK → 上海 SHA",
                "price": 460, "currency": "CNY", "price_kind": "starting_fare", "quote_terms": airchina_terms(),
            }] if monitor["run_seq"] > 0 and not running else []),
            "skipped_count": 0, "skipped_summary": "",
        })
        payload["run_feedback"] = {"progress": progress, "changes": {"total_saved_pairs": 0, "counts": {}}}
        payload["tasks"] = copy.deepcopy(state["tasks"])
        payload["routes"] = []
        payload["last_run"] = {"running": running, "saved": progress["saved"], "errors": [], "current_stage": progress["current_stage"]}
        # Snapshots for mini sparkline scope filtering checks:
        # Task C has 2 cross-tax points + only 1 same-tax point -> must NOT draw sparkline.
        # Task D has 2 same-scope tax-included points -> must draw sparkline.
        payload["snapshots"] = [
            {"provider": "airchina", "route_key": key_c, "price": 320, "observed_at": "2026-12-01T00:00:00Z",
             "departure_date": future_date, "quote_terms": airchina_terms(), "price_kind": "starting_fare"},
            {"provider": "airchina", "route_key": key_c, "price": 20, "observed_at": "2026-12-02T00:00:00Z",
             "departure_date": future_date, "quote_terms": ctrip_terms(), "price_kind": "quote"},
            {"provider": "airchina", "route_key": key_c, "price": 15, "observed_at": "2026-12-03T00:00:00Z",
             "departure_date": future_date, "quote_terms": ctrip_terms(), "price_kind": "quote"},
            {"provider": "ctrip", "route_key": key_d, "price": 600, "observed_at": "2026-12-01T00:00:00Z",
             "departure_date": future_date, "quote_terms": ctrip_terms()},
            {"provider": "ctrip", "route_key": key_d, "price": 520, "observed_at": "2026-12-05T00:00:00Z",
             "departure_date": future_date, "quote_terms": ctrip_terms()},
        ]
        payload["airchina_query_policy"] = {"paused": False, "pause_reason": None, "active": False, "retry_after_seconds": 0}
        payload["session_hints"] = []
        return payload

    prev_token = os.environ.pop("FLIGHT_TRACKER_UI_TOKEN", None)
    browser = None
    try:
        with tempfile.TemporaryDirectory(prefix="airchina-r15-smoke-") as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            write_isolated_config(config_path)
            with TestClient(create_app(str(config_path))) as client:
                baseline_resp = client.get("/api/dashboard", headers={"host": "127.0.0.1"})
                assert baseline_resp.status_code == 200, baseline_resp.text
                baseline_dashboard = baseline_resp.json()
                assert "airchina" in baseline_dashboard.get("provider_options", [])

                def monitor_status_dict():
                    return {
                        "state": monitor["state"], "active": monitor["active"],
                        "message": monitor["message"], "run_seq": monitor["run_seq"],
                    }

                async def intercept(route):
                    request = route.request
                    url = urlsplit(request.url)
                    if url.hostname != "127.0.0.1":
                        external_urls.append(request.url)
                        await route.abort()
                        return
                    path = url.path

                    if path == "/api/airchina/monitor-session/status":
                        assert request.method == "GET", request.method
                        rm = state["run_mode"]
                        if rm["active"]:
                            rm["polls"] += 1
                            if rm["allow_finish"] and rm["polls"] >= 1:
                                if callable(rm["on_finish"]):
                                    rm["on_finish"]()
                                rm["active"] = False
                                monitor.update(
                                    state="waiting_user", active=False,
                                    message=rm.get("finish_message") or "本轮后台查询已结束，窗口保留",
                                )
                        elif monitor["state"] == "preparing" and prepare_cfg["async_preparing"]:
                            prepare_cfg["polls"] += 1
                            if prepare_cfg["polls"] >= prepare_cfg["ready_polls"]:
                                monitor.update(state="waiting_user", message=prepare_cfg["instant_message"])
                        payload = monitor_status_dict()
                        status_log.append(dict(payload))
                        await route.fulfill(status=200, json=payload)
                        return

                    if path == "/api/airchina/monitor-session/verify-probe":
                        vp = state["verify_probe"]
                        is_clear = bool(vp.get("cleared"))
                        keys = list(vp.get("keys") or [])
                        await route.fulfill(status=200, json={
                            "cleared": is_clear,
                            "page_state": "query_page_unverified" if is_clear else "needs_verification",
                            "message": "mock probe",
                            "pending_route_keys": keys if is_clear else [],
                        })
                        return

                    if path == "/api/airchina/monitor-session/prepare":
                        assert request.method == "POST", request.method
                        body = json.loads(request.post_data or "{}")
                        prepare_bodies.append(body)
                        delay = prepare_cfg["delay_s"]
                        if delay:
                            await asyncio.sleep(delay)
                        if prepare_cfg["async_preparing"]:
                            monitor.update(state="preparing", active=False, message="正在后台打开国航浏览器")
                            prepare_cfg["polls"] = 0
                            payload = {
                                "started": True, "state": "preparing", "message": "正在后台打开国航浏览器",
                                "active": False, "run_seq": monitor["run_seq"],
                            }
                            await route.fulfill(status=202, json=payload)
                        else:
                            monitor.update(state="waiting_user", active=False, message=prepare_cfg["instant_message"])
                            await route.fulfill(status=200, json={
                                "started": False, "state": "waiting_user", "message": monitor["message"],
                                "active": False, "run_seq": monitor["run_seq"],
                            })
                        return

                    if path == "/api/airchina/monitor-session/continue":
                        assert request.method == "POST", request.method
                        body = json.loads(request.post_data or "{}")
                        continue_bodies.append(body)
                        keys = body.get("route_keys") or ([body["route_key"]] if body.get("route_key") else [])
                        monitor["run_seq"] += 1
                        monitor.update(state="running", active=True, message="国航：正在加载航班列表")
                        rm = state["run_mode"]
                        rm.update({"active": True, "allow_finish": False, "polls": 0, "stage": "国航：正在加载航班列表", "on_finish": None})
                        if callable(state.get("on_continue_hook")):
                            hook = state["on_continue_hook"]
                            state["on_continue_hook"] = None
                            hook()
                        await route.fulfill(status=200, json={
                            "started": True, "message": f"已开始继续查询 {len(keys)} 条国航航线",
                            "route_keys": keys, "run_seq": monitor["run_seq"],
                        })
                        return

                    if path == "/api/experiments/airchina":
                        if request.method == "POST":
                            experiment_posts.append(request.post_data or "")
                            await route.fulfill(status=400, json={"detail": "smoke 禁止提交实验查询"})
                            return
                        await route.fulfill(json={
                            "jobs": [],
                            "query_policy": {"paused": False, "pause_reason": None, "active": False, "retry_after_seconds": 0,
                                             "min_interval_seconds": 30, "cache_ttl_seconds": 120},
                        })
                        return
                    if path == "/api/experiments/airchina/session" and request.method == "GET":
                        await route.fulfill(json={"state": "closed", "reused": False, "backup": {"available": False}})
                        return
                    if path == "/api/browser-profiles" and request.method == "GET":
                        await route.fulfill(json={
                            "default_backend": "chrome",
                            "providers": [
                                {
                                    "provider": "airchina", "login_state": "locked", "chrome_enabled": True,
                                    "active_session_kind": "monitor_verify",
                                    "window_owner_label": "国航验证恢复窗口（请完成验证后回页面点击继续）",
                                    "chrome_profile": {"locked": True, "selected_exists": True, "selected_ok": True},
                                    "activity": {},
                                },
                                {
                                    "provider": "ctrip", "login_state": "ready", "chrome_enabled": True,
                                    "active_session_kind": "none", "window_owner_label": "",
                                    "chrome_profile": {"locked": False, "selected_exists": True, "selected_ok": True},
                                    "activity": {},
                                },
                            ],
                        })
                        return
                    if path == "/api/dashboard" and request.method == "GET":
                        await route.fulfill(status=200, json=build_dashboard())
                        return
                    if path == "/api/log" and request.method == "GET":
                        await route.fulfill(status=200, json={"lines": []})
                        return
                    if path.startswith("/api/routes/") and path.endswith("/history") and request.method == "GET":
                        await route.fulfill(status=200, json={
                            "target_price": 500, "target_currency": "CNY",
                            "stats": {
                                "count": 2, "min_price": 660, "max_price": 700, "avg_price": 680,
                                "latest_price": 680, "currency": "CNY", "mixed_currencies": True,
                                "excluded_count": 2, "scope_label": "每成人不含税起价",
                            },
                            "points": [
                                {"price": 660, "currency": "CNY", "observed_at": "2026-12-01T00:00:00Z", "flight_no": "SHOWN111", "in_scope": True, "price_scope_label": "每成人不含税起价"},
                                {"price": 999, "currency": "CNY", "observed_at": "2026-12-02T00:00:00Z", "flight_no": "HIDDEN999", "in_scope": False, "price_scope_label": "含税价"},
                                {"price": 700, "currency": "CNY", "observed_at": "2026-12-03T00:00:00Z", "flight_no": "SHOWN222", "in_scope": True, "price_scope_label": "每成人不含税起价"},
                            ],
                        })
                        return

                    if request.method != "GET":
                        unexpected_mutations.append((request.method, path, request.post_data))
                        await route.fulfill(status=405, json={"detail": "offline smoke 禁止未预期的写请求"})
                        return

                    response = client.get(path + ("?" + url.query if url.query else ""), headers={"host": "127.0.0.1"})
                    await route.fulfill(
                        status=response.status_code, body=response.content,
                        content_type=response.headers.get("content-type", "text/plain"),
                    )

                async with async_playwright() as p:
                    channel = os.getenv("FLIGHT_TRACKER_TEST_BROWSER_CHANNEL", "chrome").strip()
                    try:
                        browser = await p.chromium.launch(headless=True, **({"channel": channel} if channel else {}))
                        context = await browser.new_context(viewport={"width": 1280, "height": 1000})
                        await context.route("**/*", intercept)
                        page = await context.new_page()
                        page.on("pageerror", lambda err: page_errors.append(str(err)))

                        await page.goto("http://127.0.0.1/")
                        await page.locator('[data-workspace-tab="tasks"]').click()
                        await expect(page.locator("#taskTableBody tr.task-row")).to_have_count(5)
                        await expect(page.locator("#loginGuideBanner")).to_be_hidden()

                        # Initial UI checks: scope metrics, rate-limit disabled badge, no 去处理, transfer text, mini sparkline.
                        metrics_html = await page.locator("#monitorMetrics").inner_html()
                        assert "¥520" in metrics_html and ">¥310<" not in metrics_html and "含税口径" in metrics_html, metrics_html
                        assert "另有 1 项参考低于目标（未含税费）" in metrics_html, metrics_html

                        row_a = page.locator(f'tr.task-row:has([data-key="{key_a}"])')
                        row_b = page.locator(f'tr.task-row:has([data-key="{key_b}"])')
                        row_c = page.locator(f'tr.task-row:has([data-key="{key_c}"])')
                        row_d = page.locator(f'tr.task-row:has([data-key="{key_d}"])')
                        row_e = page.locator(f'tr.task-row:has([data-key="{key_e}"])')

                        await expect(row_a.locator('[data-task-action="airchina-recover"]')).to_have_text("处理国航验证并重查")
                        await expect(row_a).not_to_contain_text("去处理")
                        await expect(row_b.locator('[data-task-action="airchina-recover"]')).to_have_count(0)
                        await expect(row_b).not_to_contain_text("去处理")
                        await expect(row_e.locator('[data-task-action="airchina-recover"]')).to_have_count(0)

                        rate_btn = row_c.locator('button:has-text("限流冷却中")')
                        await expect(rate_btn).to_be_visible()
                        await expect(rate_btn).to_be_disabled()
                        await expect(rate_btn).to_contain_text("45")
                        assert await rate_btn.get_attribute("data-task-action") is None
                        await expect(row_c.locator('.price-change-pill.scope-warn')).to_contain_text("参考低于目标 · 未含税费")
                        assert "target-hit-row" not in (await row_c.get_attribute("class"))
                        bg_color = await row_c.locator(".price-change-pill.scope-warn").evaluate("el => getComputedStyle(el).backgroundColor")
                        assert bg_color == "rgb(254, 243, 199)", bg_color
                        row_c_route_text = await row_c.locator(".task-route-main").inner_text()
                        assert "仅直飞" in row_c_route_text and "可转机" not in row_c_route_text and "1 人" in row_c_route_text, row_c_route_text

                        await expect(row_c.locator("svg.task-sparkline")).to_have_count(0)
                        await expect(row_d.locator("svg.task-sparkline")).to_have_count(1)
                        assert "target-hit-row" in (await row_d.get_attribute("class"))

                        # Drawer on failed task A: stale price + label + scope notes + in-scope history filtering.
                        await row_a.locator('button[data-task-action="show-detail"]').click()
                        await expect(page.locator("#taskDetailDrawer")).to_be_visible()
                        drawer_body = page.locator("#drawerBody")
                        await expect(drawer_body).to_contain_text("上次报价（最近查询失败）")
                        await expect(drawer_body).to_contain_text("¥680（不含税起价）")
                        await expect(drawer_body).to_contain_text("上次报价时间")
                        await expect(drawer_body).to_contain_text("仅直飞")
                        assert "可转机" not in await drawer_body.inner_text()
                        await expect(page.locator("#drawerHistorySummary")).to_contain_text("统计同口径同出发日 2 条（已排除 2 条其他口径/日期）")
                        await expect(page.locator("#drawerHistorySummary")).to_contain_text("仅统计 CNY 币种")
                        history_html = await page.locator("#drawerHistoryBody").inner_html()
                        assert "SHOWN111" in history_html and "HIDDEN999" not in history_html, history_html
                        await page.keyboard.press("Escape")
                        await expect(page.locator("#taskDetailDrawer")).to_be_hidden()

                        # Profile page: monitor_verify window does not produce close-window login guide; card copy neutral.
                        await page.locator('[data-workspace-tab="profiles"]').click()
                        ac_profile_card = page.locator('.profile-card[data-provider="airchina"]')
                        await expect(ac_profile_card).to_contain_text("打开国航浏览器")
                        await expect(ac_profile_card).to_contain_text("会话/验证状态")
                        await expect(ac_profile_card).to_contain_text("国航公开查价无需账号密码，验证通过即可查询")
                        await expect(ac_profile_card).to_contain_text("国航验证恢复窗口（请完成验证后回页面点击继续）")
                        await expect(ac_profile_card).to_contain_text("无需关闭窗口")
                        await expect(page.locator("#loginGuideBanner")).to_be_hidden()

                        await page.locator('[data-workspace-tab="tasks"]').click()

                        # === Item 3 + Item 1: slow prepare (>1s 202 preparing) -> status polls to waiting_user -> continue -> running -> full collapse ===
                        await row_a.locator('[data-task-action="airchina-recover"]').click()
                        banner = page.locator("#airchinaMonitorRecoveryBanner")
                        await expect(banner).to_be_visible()
                        await expect(page.locator("#airchinaMonitorContinueBtn")).to_be_disabled()
                        await expect(page.locator("#airchinaMonitorRecoveryText")).to_contain_text("正在打开国航浏览器…")
                        assert await page.evaluate("!document.getElementById('airchinaMonitorRecoveryBanner').closest('.task-workspace')") is True
                        assert prepare_bodies and prepare_bodies[-1] == {"route_key": key_a}, prepare_bodies

                        # Prepare resolves after 1.25s with 202 preparing; still polling until waiting_user.
                        await page.wait_for_timeout(1450)
                        assert not any("abort" in e.lower() for e in page_errors), page_errors
                        assert "abort" not in (await page.locator("#airchinaMonitorRecoveryText").inner_text()).lower()
                        await expect(page.locator("#airchinaMonitorContinueBtn")).to_be_enabled(timeout=15000)
                        await expect(page.locator("#airchinaMonitorRecoveryText")).to_contain_text(prepare_cfg["instant_message"])
                        await expect(page.locator("#airchinaMonitorContinueBtn")).to_have_text("我已完成验证，继续查询")

                        # Continue A -> status running {state:"running", active:true, run_seq} shown and button disabled.
                        await page.locator("#airchinaMonitorContinueBtn").click()
                        assert continue_bodies and continue_bodies[-1] == {"route_keys": [key_a]}, continue_bodies
                        await expect(page.locator("#airchinaMonitorContinueBtn")).to_be_disabled()
                        await expect(page.locator("#airchinaMonitorRecoveryText")).to_contain_text("国航：正在加载航班列表", timeout=10000)
                        await expect(page.locator("#runProgressSummary")).to_contain_text("当前阶段：国航：正在加载航班列表")

                        # Switch to routes tab: global banner stays visible and status polling keeps running.
                        status_count_before = len(status_log)
                        await page.locator('[data-workspace-tab="routes"]').click()
                        await expect(banner).to_be_visible()
                        for _ in range(50):
                            if len(status_log) >= status_count_before + 1:
                                break
                            await page.wait_for_timeout(100)
                        assert len(status_log) >= status_count_before + 1, "status polling stopped after switching to routes tab"
                        await expect(banner).to_be_visible()
                        await expect(page.locator("#airchinaMonitorContinueBtn")).to_be_disabled()

                        await page.locator('[data-workspace-tab="tasks"]').click()
                        await expect(banner).to_be_visible()
                        assert "国航：正在加载航班列表" in await page.locator("#airchinaMonitorRecoveryText").inner_text()
                        await page.screenshot(path=str(output / "airchina-formal-running-banner.png"), full_page=True)

                        # Finish batch with A recovered -> banner shows completion toast and auto-collapses, timers stop.
                        def finish_all_tracked():
                            recover_task(state["tasks"][0], 460)

                        state["run_mode"]["on_finish"] = finish_all_tracked
                        state["run_mode"]["allow_finish"] = True
                        await expect(page.locator("#completionToast")).to_contain_text("国航恢复查询已完成", timeout=15000)
                        await expect(banner).to_be_hidden(timeout=10000)
                        await expect(row_a.locator('[data-task-action="airchina-recover"]')).to_have_count(0)
                        assert "当前阶段" not in await page.locator("#runProgressSummary").inner_text()
                        # A is tax-excluded reference below target -> amber pill on A too, not green hit.
                        await expect(row_a.locator(".price-change-pill.scope-warn")).to_be_visible()

                        # === Item 2: partial recovery — continue only A, A ok, B verify_in_session still failing ===
                        prepare_cfg.update({"delay_s": 0, "async_preparing": False, "instant_message": "国航验证窗口仍在开启，可直接完成验证后点击继续"})
                        # Mutate A and B to both verify_in_session failures and reload dashboard via UI button.
                        task_a.update({
                            "status": "error", "last_error": "国航安全验证未通过，需要人工在浏览器完成验证后重试",
                            "error_kind": "verify", "recovery_mode": "verify_in_session", "latest_price": None,
                            "stale_latest_price": 660, "target_price_reference_below": False,
                        })
                        task_b.update({
                            "status": "error", "last_error": "国航安全验证未通过，需要人工在浏览器完成验证后重试",
                            "error_kind": "verify", "recovery_mode": "verify_in_session",
                        })
                        await page.locator("#reloadBtn").click()
                        await expect(row_a.locator('[data-task-action="airchina-recover"]')).to_be_visible()
                        await expect(row_b.locator('[data-task-action="airchina-recover"]')).to_be_visible()

                        await row_a.locator('[data-task-action="airchina-recover"]').click()
                        await expect(banner).to_be_visible()
                        await expect(page.locator("#airchinaMonitorRecoveryText")).to_contain_text(prepare_cfg["instant_message"])
                        await expect(page.locator("#airchinaMonitorContinueBtn")).to_be_enabled()

                        # Ensure batch tracks only A.
                        await page.locator("#airchinaMonitorContinueBtn").click()
                        assert continue_bodies[-1] == {"route_keys": [key_a]}, continue_bodies[-1]

                        def finish_only_a():
                            recover_task(state["tasks"][0], 450)
                            # B deliberately untouched -> still has verify_in_session last_error and recovery button.

                        state["run_mode"]["finish_message"] = "国航监控会话可用，可继续复用"
                        state["run_mode"]["on_finish"] = finish_only_a
                        state["run_mode"]["allow_finish"] = True
                        await expect(page.locator("#airchinaMonitorRecoveryText")).to_contain_text("已恢复 1 条", timeout=15000)
                        await expect(page.locator("#airchinaMonitorRecoveryText")).to_contain_text("剩余 1 条未恢复")
                        partial_text = await page.locator("#airchinaMonitorRecoveryText").inner_text()
                        assert "国航恢复查询已完成" not in partial_text and "全部完成" not in partial_text, partial_text
                        await expect(banner).to_be_visible()

                        # R2 contract: partial summary must not be overwritten by generic status message over >4s of real polling.
                        status_count_before_hold = len(status_log)
                        await page.wait_for_function(
                            """() => {
                                const el = document.getElementById('airchinaMonitorRecoveryText');
                                if (!el || !el.textContent.includes('已恢复 1 条，剩余 1 条未恢复')) return false;
                                if (!el.dataset.partialHoldStart) {
                                    el.dataset.partialHoldStart = String(performance.now());
                                    return false;
                                }
                                return (performance.now() - Number(el.dataset.partialHoldStart)) >= 4200;
                            }""",
                            timeout=12000,
                        )
                        assert len(status_log) > status_count_before_hold, "status polling stopped during partial summary hold"
                        assert "国航监控会话可用" not in await page.locator("#airchinaMonitorRecoveryText").inner_text()
                        state["run_mode"]["finish_message"] = None
                        await expect(row_b.locator('[data-task-action="airchina-recover"]')).to_be_visible()
                        await expect(row_a.locator('[data-task-action="airchina-recover"]')).to_have_count(0)
                        assert "国航恢复查询已完成" not in await page.locator("#completionToast").inner_text()

                        # === Item 4b: auto-continue toggle OFF blocks, default ON auto-continues remaining B without web click ===
                        auto_chk = page.locator("#airchinaMonitorAutoContinueChk")
                        await expect(auto_chk).to_be_visible()
                        assert await auto_chk.is_checked(), "auto-continue should default to checked"
                        await auto_chk.uncheck()
                        state["verify_probe"] = {"cleared": True, "keys": [key_b]}
                        cb_before_off = len(continue_bodies)
                        await page.wait_for_timeout(6500)
                        assert len(continue_bodies) == cb_before_off, f"unchecked toggle must not auto-continue: {continue_bodies[-1:]}"
                        await expect(banner).to_be_visible()
                        await expect(row_b.locator('[data-task-action="airchina-recover"]')).to_be_visible()

                        def finish_auto_b():
                            recover_task(task_b, 470)
                            state["verify_probe"]["cleared"] = False

                        def setup_auto_b_finish():
                            state["run_mode"]["on_finish"] = finish_auto_b
                            state["run_mode"]["allow_finish"] = True
                            state["run_mode"]["finish_message"] = "国航监控会话可用，可继续复用"

                        state["on_continue_hook"] = setup_auto_b_finish
                        await auto_chk.check()
                        # Do NOT click #airchinaMonitorContinueBtn: auto-continue must fire by itself after 2 clean probes.
                        t_wait_b = asyncio.get_event_loop().time()
                        while len(continue_bodies) == cb_before_off and (asyncio.get_event_loop().time() - t_wait_b) < 15:
                            await page.wait_for_timeout(150)
                        assert len(continue_bodies) == cb_before_off + 1, f"auto continue did not fire once: {len(continue_bodies) - cb_before_off}"
                        assert continue_bodies[-1] == {"route_keys": [key_b]}, continue_bodies[-1]
                        await expect(banner).to_be_hidden(timeout=15000)
                        await expect(page.locator("#completionToast")).to_contain_text("国航恢复查询已完成")
                        await expect(row_b.locator('[data-task-action="airchina-recover"]')).to_have_count(0)
                        assert state["verify_probe"]["cleared"] is False

                        # Re-establish a stable waiting_user partial banner for downstream layout checks.
                        task_b.update({
                            "status": "error", "last_error": "国航安全验证未通过，需要人工在浏览器完成验证后重试",
                            "error_kind": "verify", "recovery_mode": "verify_in_session",
                        })
                        state["verify_probe"] = {"cleared": False, "keys": [key_b]}
                        prepare_cfg.update({"delay_s": 0, "async_preparing": False, "instant_message": "国航验证窗口仍在开启，可直接完成验证后点击继续"})
                        await page.locator("#reloadBtn").click()
                        await expect(row_b.locator('[data-task-action="airchina-recover"]')).to_be_visible()
                        await row_b.locator('[data-task-action="airchina-recover"]').click()
                        await expect(banner).to_be_visible()
                        await expect(page.locator("#airchinaMonitorContinueBtn")).to_be_enabled()

                        # === Item 4: experiment -> route real click with flight_no and transfer direct_only ===
                        await page.locator('[data-workspace-tab="experiments"]').click()
                        await expect(page.locator("#airchinaExperimentPanel")).to_be_visible()
                        exp_form = page.locator("#airchinaExperimentForm")
                        await exp_form.locator('[name="origin"]').fill("PEK")
                        await exp_form.locator('[name="destination"]').fill("SHA")
                        await exp_form.locator('[name="departure_date"]').fill(second_date)
                        await exp_form.locator('[name="cabin"]').select_option("business")
                        await page.locator("#airchinaAdvancedSettingsSummary").click()
                        await exp_form.locator('[name="flight_no"]').fill("CA1549")
                        await expect(page.locator("#airchinaUseAsRouteBtn")).to_be_visible()

                        prepare_count_before = len(prepare_bodies)
                        continue_count_before = len(continue_bodies)
                        await page.locator("#airchinaUseAsRouteBtn").click()

                        await expect(page.locator("body")).to_have_attribute("data-workspace", "routes")
                        assert "PEK" in await page.locator("#originInput").input_value()
                        assert "SHA" in await page.locator("#destinationInput").input_value()
                        assert await page.locator("#departureDateInput").input_value() == second_date
                        assert await page.locator("#passengersInput").input_value() == "1"
                        assert await page.locator("#transferPolicySelect").input_value() == "direct_only"
                        assert await page.locator("#routeTypeSelect").input_value() == "one_way"
                        checked_providers = await page.evaluate(
                            "Array.from(document.querySelectorAll('#providerCheckboxes input[type=checkbox]:checked:not(:disabled)')).map(el => el.value)"
                        )
                        assert checked_providers == ["airchina"], checked_providers
                        assert await page.locator("#routeMoreOptions").evaluate("el => el.open") is True
                        await expect(page.locator("#airchinaRouteHint")).to_be_visible()
                        await expect(page.locator("#airchinaRouteHint")).to_contain_text("不含税起价")
                        assert await page.evaluate("document.activeElement && document.activeElement.id") == "routeFormHeading"
                        toast_text = await page.locator("#completionToast").inner_text()
                        assert "监控按航线最低起价，不锁定指定航班号" in toast_text and "国航" in toast_text, toast_text
                        assert not experiment_posts, experiment_posts
                        assert len(prepare_bodies) == prepare_count_before and len(continue_bodies) == continue_count_before

                        # Auto switch title with airchina note on route form? Row auto switch title checked on tasks tab below.

                        # === Item 5: viewports 1280 / 390 / 320 screenshots and horizontal overflow on routes & tasks ===
                        await page.keyboard.press("Escape")
                        await expect(page.locator("#completionToast")).to_be_hidden()
                        for width, height in ((1280, 960), (390, 844), (320, 740)):
                            await page.set_viewport_size({"width": width, "height": height})
                            await page.wait_for_timeout(200)
                            scroll_w = await page.evaluate("document.documentElement.scrollWidth")
                            inner_w = await page.evaluate("window.innerWidth")
                            assert scroll_w <= inner_w + 1, f"routes overflow at {width}px: {scroll_w} > {inner_w}"
                            await page.screenshot(path=str(output / f"airchina-formal-route-{width}.png"), full_page=True)

                        await page.set_viewport_size({"width": 1280, "height": 960})
                        await page.locator('[data-workspace-tab="tasks"]').click()
                        # Global partial-recovery banner still visible on tasks; dismiss it for clean narrow-card screenshot too, then also check banner layout on mobile.
                        for width, height in ((1280, 960), (390, 844), (320, 740)):
                            await page.set_viewport_size({"width": width, "height": height})
                            await page.wait_for_timeout(200)
                            await expect(banner).to_be_visible()
                            scroll_w = await page.evaluate("document.documentElement.scrollWidth")
                            inner_w = await page.evaluate("window.innerWidth")
                            assert scroll_w <= inner_w + 1, f"tasks+banner overflow at {width}px: {scroll_w} > {inner_w}"
                            await page.screenshot(path=str(output / f"airchina-formal-tasks-{width}.png"), full_page=True)

                        auto_title = await row_a.locator(".auto-switch").get_attribute("title")
                        assert "国航自动查询会打开可见浏览器窗口" in auto_title, auto_title

                        duplicates = await page.evaluate("""() => {
                            const counts = {};
                            document.querySelectorAll('[id]').forEach(el => { counts[el.id] = (counts[el.id] || 0) + 1; });
                            return Object.entries(counts).filter(([, n]) => n > 1);
                        }""")
                        assert not duplicates, duplicates
                        assert not page_errors, page_errors
                        assert not external_urls, external_urls
                        assert not unexpected_mutations, unexpected_mutations
                        assert not experiment_posts, experiment_posts
                        await context.close()
                    finally:
                        if browser is not None:
                            await browser.close()
                            browser = None
    finally:
        if prev_token is not None:
            os.environ["FLIGHT_TRACKER_UI_TOKEN"] = prev_token

    print(f"Air China R1.5 formal UI offline Chrome smoke passed. Screenshots saved in: {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=None)
    args = parser.parse_args()
    target = args.output_dir or Path(tempfile.mkdtemp(prefix="airchina-formal-smoke-out-"))
    asyncio.run(run(target))

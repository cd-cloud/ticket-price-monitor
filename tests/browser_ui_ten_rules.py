"""Offline real-Chrome acceptance checks for the 10 UI design rules.

Uses an isolated TestClient app in a temporary directory and Playwright route interception.
All non-GET requests are stubbed locally (never forwarded to the app), so no browser window,
no external network and no real profile/credential writes can be triggered. Never binds a port
and never touches the user's port 8765 service.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fastapi.testclient import TestClient
from playwright.async_api import async_playwright

from providers.registry import provider_registry_payload
from web.web_ui import create_app
from test_tail_improvements import known_terms, quote
from browser_airchina_formal_smoke import airchina_terms, ctrip_terms, write_isolated_config

ORIGIN = "http://127.0.0.1:8799"

INIT_MODAL_GUARD = """
(() => {
  window.__maxVisibleModals = 0;
  window.__modalOverflowSamples = [];
  const visibleModals = () => [...document.querySelectorAll(
    '[role="dialog"][aria-modal="true"], [role="alertdialog"]'
  )].filter(el => {
    if (el.closest('[hidden]')) return false;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  });
  window.__visibleModalCount = () => visibleModals().length;
  const observer = new MutationObserver(() => {
    const count = visibleModals().length;
    if (count > window.__maxVisibleModals) window.__maxVisibleModals = count;
    if (count > 1 && window.__modalOverflowSamples.length < 5) {
      window.__modalOverflowSamples.push(visibleModals().map(el => el.id || el.className));
    }
  });
  observer.observe(document, {subtree: true, childList: true, attributes: true,
    attributeFilter: ['hidden', 'class', 'style', 'open']});
})();
"""

AUDIT_DISABLED_JS = """
() => {
  const parse = (s) => {
    const m = String(s || '').match(/rgba?\\(([^)]+)\\)/);
    if (!m) return null;
    const parts = m[1].split(/[,/\\s]+/).filter(Boolean).map(Number);
    return [parts[0], parts[1], parts[2], parts.length > 3 ? parts[3] : 1];
  };
  const lum = (rgb) => {
    const f = (v) => {
      const c = v / 255;
      return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * f(rgb[0]) + 0.7152 * f(rgb[1]) + 0.0722 * f(rgb[2]);
  };
  const effectiveBg = (el) => {
    let node = el;
    while (node && node !== document.documentElement) {
      const bg = parse(getComputedStyle(node).backgroundColor);
      if (bg && bg[3] > 0.99) return bg;
      node = node.parentElement;
    }
    return [255, 255, 255, 1];
  };
  const checkOne = (el, tag) => {
    const cs = getComputedStyle(el);
    const bg = effectiveBg(el);
    const fg = parse(cs.color);
    const l1 = lum(fg), l2 = lum(bg);
    const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
    const neutral = Math.max(bg[0], bg[1], bg[2]) - Math.min(bg[0], bg[1], bg[2]) <= 10;
    return {ok: cs.opacity === '1' && cs.cursor === 'not-allowed' && neutral && ratio >= 4.5,
            info: {tag, html: el.outerHTML.slice(0, 140), opacity: cs.opacity, cursor: cs.cursor, bg, ratio: Number(ratio.toFixed(2))}};
  };
  const bad = [];
  const seen = new Set();
  let checked = 0;
  const record = (el, tag) => {
    if (!el) return;
    const res = checkOne(el, tag);
    checked += 1;
    if (!res.ok) bad.push(res.info);
  };
  for (const el of document.querySelectorAll('button:disabled')) {
    if (!el.checkVisibility || !el.checkVisibility()) continue;
    seen.add(el);
    record(el, 'natural:' + (el.className || 'plain'));
  }
  const probeSelectors = [
    '.platform-chip.is-on', 'button.auto-switch.is-on', '.trip-mode-btn[data-trip-mode="multi_city"]',
    '#tailDiscoveryPanel .tail-subnav button', '#tailDiscoveryPanel .tail-provider-tabs button',
    '#saveRouteBtn', 'button.primary', 'button.ghost', '#reloadBtn', '#runAllBtn', '#airchinaExperimentSubmit',
  ];
  const restore = [];
  try {
    for (const sel of probeSelectors) {
      const el = [...document.querySelectorAll(sel)].find(e => e.getClientRects().length > 0 || !seen.has(e)) || document.querySelector(sel);
      if (!el || seen.has(el)) continue;
      restore.push([el, el.disabled]);
      el.disabled = true;
      seen.add(el);
      record(el, 'probe:' + sel);
    }
    const bare = document.createElement('button');
    bare.type = 'button';
    bare.textContent = '探针';
    (document.querySelector('.route-form') || document.body).appendChild(bare);
    restore.push([bare, null]);
    bare.disabled = true;
    record(bare, 'probe:bare-button');
  } finally {
    for (const [el, prev] of restore) {
      if (prev === null) el.remove();
      else el.disabled = prev;
    }
  }
  return {checked, bad};
}
"""


def base_task(route_key, provider, origin, destination, **overrides):
    task = {
        "route_key": route_key, "provider": provider, "origin": origin, "destination": destination,
        "route_display": f"{origin} → {destination}", "route_type": "one_way", "departure_date": None,
        "return_date": None, "cabin": "economy", "transfer_policy": "any", "passengers": 1,
        "preferred_airlines": [], "currency": "CNY", "status": "idle",
        "latest_price": None, "stale_latest_price": None, "stale_last_query_time": None,
        "previous_price": None, "latest_price_delta_amount": None, "latest_price_delta_direction": None,
        "last_query_time": None, "last_error": None, "last_error_at": None,
        "is_expired": False, "date_snapshot_mismatch": False,
        "target_price": None, "target_currency": "CNY", "target_currency_mismatch": False,
        "target_price_hit": False, "target_price_reference_below": False, "target_price_scope_note": "",
        "price_scope_label": "", "price_scope_changed": False,
        "effective_transfer_policy": "direct_only" if provider == "airchina" else "any",
        "transfer_scope_note": "仅直飞（国航暂不查中转）" if provider == "airchina" else "",
        "coverage_note": f"仅 {origin}–{destination} 直飞" if provider == "airchina" else "",
        "error_kind": "", "recovery_mode": "", "retry_after_seconds": 0,
        "auto_query_enabled": False, "auto_query_interval_hours": 12, "auto_query_next_run_at": None,
        "lowest_flight_no": None, "lowest_departure_time": None, "lowest_departure_airport": None,
        "lowest_arrival_time": None, "lowest_arrival_airport": None, "lowest_flight_details": [],
        "quote_terms": ctrip_terms() if provider != "airchina" else airchina_terms(),
        "providers": [provider], "group_id": None, "group_label": None,
    }
    task.update(overrides)
    return task


async def goto_tab(page, tab: str) -> None:
    nav = page.locator(f"#workspaceTab-{tab}")
    if await nav.count() and await nav.is_visible():
        await nav.click()
    else:
        await page.select_option("#workspaceTabSelect", tab)
    await page.wait_for_function(
        "name => document.body.dataset.workspace === name", arg=tab
    )
    await page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


async def assert_disabled_ok(page, label: str) -> int:
    audit = await page.evaluate(AUDIT_DISABLED_JS)
    assert not audit["bad"], f"{label}: disabled contrast/background violations: {audit['bad']}"
    assert audit["checked"] >= 8, f"{label}: disabled audit suspiciously vacuous: {audit}"
    return audit["checked"]


async def run(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    shanghai_today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    future_date = (shanghai_today + timedelta(days=30)).isoformat()
    future_date_2 = (shanghai_today + timedelta(days=32)).isoformat()
    now_iso = datetime.now(ZoneInfo("UTC")).isoformat()

    k_hit = f"PEK|SHA|{future_date}||economy|any|1"
    k_ref = f"PEK|CTU|{future_date}||economy|any|1"
    k_err = f"SHA|CTU|{future_date}||economy|any|1"
    k_idle = f"CTU|XMN|{future_date}||economy|any|1"
    k_g1 = f"PEK|HGH|{future_date_2}||economy|any|1"
    k_g2 = f"PEK|NKG|{future_date_2}||economy|any|1"
    k_stale = f"SHA|CAN|{future_date_2}||economy|any|1"

    t_hit = base_task(k_hit, "ctrip", "PEK", "SHA", status="ok", latest_price=520,
                      previous_price=560, latest_price_delta_amount=-40, latest_price_delta_direction="down",
                      target_price=600, target_price_hit=True, last_query_time=now_iso,
                      lowest_flight_no="CA1501", lowest_departure_time="08:00", coverage_note="含同城机场（首都/大兴）")
    t_ref = base_task(k_ref, "airchina", "PEK", "CTU", status="ok", latest_price=540,
                      target_price=900, target_price_reference_below=True, target_price_scope_note="不含税起价口径，机建燃油另计",
                      price_scope_label="每成人不含税起价", last_query_time=now_iso,
                      lowest_flight_no="CA4112", lowest_departure_time="09:00")
    t_err = base_task(k_err, "ctrip", "SHA", "CTU", status="error", last_error="模拟平台返回超时错误",
                      last_error_at=now_iso, target_price=600)
    t_idle = base_task(k_idle, "airchina", "CTU", "XMN", transfer_scope_note="仅直飞（国航暂不查中转）")
    t_g1 = base_task(k_g1, "ctrip", "PEK", "HGH", status="ok", latest_price=480, target_price=550,
                     target_price_hit=True, last_query_time=now_iso, group_id="grp-pek", group_label="华东比价组")
    t_g2 = base_task(k_g2, "ctrip", "PEK", "NKG", status="ok", latest_price=510, last_query_time=now_iso,
                     auto_query_enabled=True, group_id="grp-pek", group_label="华东比价组")
    t_stale = base_task(k_stale, "ctrip", "SHA", "CAN", date_snapshot_mismatch=True, stale_latest_price=700,
                        stale_last_query_time=now_iso, target_price=600)

    tasks = [t_hit, t_ref, t_err, t_idle, t_g1, t_g2, t_stale]
    routes = []
    for task in tasks:
        routes.append({
            "route_key": task["route_key"], "origin": task["origin"], "destination": task["destination"],
            "departure_date": task["departure_date"], "return_date": None, "route_type": "one_way",
            "cabin": "economy", "transfer_policy": "any", "passengers": 1, "providers": [task["provider"]],
            "preferred_airlines": [], "segments": None, "auto_query_enabled": task["auto_query_enabled"],
            "auto_query_interval_hours": 12, "auto_query_next_run_at": None,
            "group_id": task["group_id"], "group_label": task["group_label"],
            "target_price": task["target_price"], "target_currency": "CNY",
            "is_expired": False,
        })
    snapshots = [
        {"provider": "ctrip", "route_key": k_hit, "price": 560, "observed_at": "2027-01-01T00:00:00Z",
         "departure_date": future_date, "quote_terms": ctrip_terms()},
        {"provider": "ctrip", "route_key": k_hit, "price": 520, "observed_at": "2027-01-02T00:00:00Z",
         "departure_date": future_date, "quote_terms": ctrip_terms()},
    ]

    prev_ui_token = os.environ.pop("FLIGHT_TRACKER_UI_TOKEN", None)
    prev_master_key = os.environ.pop("FLIGHT_TRACKER_MASTER_KEY", None)
    metrics = {"rules_checked": [], "disabled_checked": 0}
    verified = set()
    try:
        with tempfile.TemporaryDirectory(prefix="ui-ten-rules-") as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            write_isolated_config(config_path)
            with TestClient(create_app(str(config_path))) as client:
                baseline_settings = client.get("/api/settings", headers={"host": "127.0.0.1"}).json()
                baseline_profiles = client.get("/api/browser-profiles", headers={"host": "127.0.0.1"}).json()

                settings_data = copy.deepcopy(baseline_settings)
                settings_data["runtime"]["scheduler_running"] = True
                for item in settings_data["credentials"]:
                    if item["provider"] in ("ctrip", "airchina"):
                        item["configured"] = False
                        item["source"] = None
                    elif item["provider"] == "feizhu":
                        item["configured"] = True
                        item["key_masked"] = "fk••••1234"
                        item["source"] = "file"
                    elif item["provider"] == "priceline":
                        item["configured"] = True
                        item["source"] = "env"
                        item["username_masked"] = "e***"
                for plat in settings_data["platforms"]:
                    if plat["name"] == "priceline":
                        plat["enabled"] = True
                        plat["has_handler"] = False
                    if plat["name"] == "feizhu":
                        plat["enabled"] = True
                        plat["has_handler"] = True

                profiles_data = copy.deepcopy(baseline_profiles)
                for item in profiles_data["providers"]:
                    item["login_state"] = "ready"
                    item["active_session_kind"] = "none"
                    item["chrome_enabled"] = True
                    item["chrome_profile"].update({
                        "locked": False, "exists": True, "selected_exists": True, "selected_ok": True,
                    })
                for item in profiles_data["providers"]:
                    if item["provider"] == "ctrip":
                        item["login_state"] = "login_required"
                        item["chrome_profile"]["selected_ok"] = False
                    if item["provider"] == "airchina":
                        item["active_session_kind"] = "formal_query"
                        item["chrome_profile"]["locked"] = True

                history_state = {"delay_ms": 0, "mode": "ok"}
                log_state = {"delay_ms": 0, "lines": [f"INFO 本地模拟日志第 {i} 行" for i in range(40)]}
                tail_state = {"delay_ms": 0, "job_delay_ms": 0, "jobs_delay_ms": 0}
                settings_load_state = {"delay_ms": 0}
                profiles_load_state = {"delay_ms": 0}
                dash_load_state = {"delay_ms": 0}

                history_payload_ok = {
                    "target_price": 600, "target_currency": "CNY",
                    "stats": {"count": 12, "min_price": 480, "max_price": 560, "avg_price": 510,
                              "latest_price": 520, "currency": "CNY", "excluded_count": 2,
                              "scope_label": "含税价"},
                    "points": [
                        {"id": i, "provider": "ctrip", "price": 560 - i * 5, "currency": "CNY",
                         "observed_at": f"2027-01-{i + 1:02d}T01:00:00Z", "flight_no": f"CA10{i:02d}",
                         "departure_time": "08:00", "in_scope": True, "price_scope_label": "含税价"}
                        for i in range(12)
                    ],
                }

                dashboard_base = client.get("/api/dashboard", headers={"host": "127.0.0.1"}).json()
                dashboard_data = copy.deepcopy(dashboard_base)
                dashboard_data.update({
                    "tasks": copy.deepcopy(tasks), "routes": copy.deepcopy(routes),
                    "snapshots": copy.deepcopy(snapshots),
                    "provider_options": ["ctrip", "airchina"],
                    "provider_registry": provider_registry_payload(),
                    "airchina_query_policy": {"paused": False, "pause_reason": None, "active": False,
                                              "retry_after_seconds": 0},
                    "session_hints": [],
                })
                dashboard_data["run_feedback"] = {
                    "progress": {"running": False, "errors": [], "recent_failures": []},
                    "changes": {"total_saved_pairs": 0, "counts": {}},
                }

                tail_quotes = []
                for i in range(4):
                    q = quote("SZX", price=640 + i * 10, flight=f"CA8{i:03d}", provider="ctrip")
                    q["id"] = i + 1
                    q["itinerary_key"] = f"tail-itin-{i}"
                    q["expires_at"] = (datetime.now(ZoneInfo("UTC")) + timedelta(minutes=20)).isoformat()
                    q["validation"] = {"status": "valid"}
                    q["quote_terms"] = known_terms()
                    tail_quotes.append(q)

                tail_jobs = [{
                    "job_id": "hist-job-1", "status": "finished",
                    "created_at": now_iso, "updated_at": now_iso,
                    "payload": {"origin": "BJS", "transfer": "SHA", "departure_date": future_date, "provider": "ctrip"},
                    "progress": {"message": "本地模拟已完成", "saved": 4}, "result": None, "error": None,
                }, {
                    "job_id": "hist-job-2", "status": "finished",
                    "created_at": now_iso, "updated_at": now_iso,
                    "payload": {"origin": "BJS", "transfer": "CAN", "departure_date": future_date, "provider": "ctrip"},
                    "progress": {"message": "本地模拟已完成", "saved": 0}, "result": None, "error": None,
                }]

                posts = []
                external_urls = []

                async def intercept(route):
                    request = route.request
                    url = urlsplit(request.url)
                    if url.hostname != "127.0.0.1":
                        external_urls.append(request.url)
                        await route.abort()
                        return
                    path = url.path
                    method = request.method

                    if method != "GET":
                        posts.append((method, path, request.post_data))
                        if path == "/api/airchina/monitor-session/prepare":
                            await route.fulfill(status=200, json={
                                "state": "waiting_user", "active": False, "message": "本地模拟窗口待验证", "run_seq": 1,
                            })
                            return
                        if path == "/api/settings/notifications/test":
                            await route.fulfill(status=200, json={"sent": ["bark"], "errors": []})
                            return
                        if path == "/api/settings/notifications":
                            await route.fulfill(status=200, json={"notifications": copy.deepcopy(settings_data["notifications"])})
                            return
                        await route.fulfill(status=200, json={"ok": True, "status": "ok"})
                        return

                    if path == "/api/dashboard":
                        if dash_load_state["delay_ms"]:
                            await asyncio.sleep(dash_load_state["delay_ms"] / 1000)
                        await route.fulfill(status=200, json=copy.deepcopy(dashboard_data))
                        return
                    if path == "/api/settings" or path.startswith("/api/settings/"):
                        if path == "/api/settings" and settings_load_state["delay_ms"]:
                            await asyncio.sleep(settings_load_state["delay_ms"] / 1000)
                        await route.fulfill(status=200, json=copy.deepcopy(settings_data))
                        return
                    if path.startswith("/api/browser-profiles"):
                        if profiles_load_state["delay_ms"]:
                            await asyncio.sleep(profiles_load_state["delay_ms"] / 1000)
                        await route.fulfill(status=200, json=copy.deepcopy(profiles_data))
                        return
                    if path.startswith("/api/airchina/monitor-session/"):
                        await route.fulfill(status=200, json={
                            "state": "idle", "active": False, "message": "", "run_seq": 0, "ok": True,
                        })
                        return
                    if path == "/api/experiments/airchina":
                        await route.fulfill(status=200, json={
                            "jobs": [],
                            "query_policy": {"paused": False, "pause_reason": None, "active": False,
                                             "retry_after_seconds": 0, "min_interval_seconds": 30,
                                             "cache_ttl_seconds": 120},
                        })
                        return
                    if path == "/api/experiments/airchina/session":
                        await route.fulfill(status=200, json={
                            "state": "closed", "reused": False, "backup": {"available": False},
                        })
                        return
                    if path.startswith("/api/routes/") and path.endswith("/history"):
                        if history_state["delay_ms"]:
                            await asyncio.sleep(history_state["delay_ms"] / 1000)
                        if history_state["mode"] == "error":
                            await route.fulfill(status=500, json={"detail": "模拟历史读取失败"})
                            return
                        if history_state["mode"] == "empty":
                            await route.fulfill(status=200, json={
                                "target_price": 600, "stats": {"count": 0, "currency": "CNY"}, "points": [],
                            })
                            return
                        await route.fulfill(status=200, json=copy.deepcopy(history_payload_ok))
                        return
                    if path == "/api/log":
                        if log_state["delay_ms"]:
                            await asyncio.sleep(log_state["delay_ms"] / 1000)
                        await route.fulfill(status=200, json={"lines": list(log_state["lines"])})
                        return
                    if path == "/api/tail-discovery/jobs/latest":
                        await route.fulfill(status=200, json={"job": None})
                        return
                    if path == "/api/tail-discovery/jobs":
                        if tail_state.get("jobs_delay_ms"):
                            await asyncio.sleep(tail_state["jobs_delay_ms"] / 1000)
                        await route.fulfill(status=200, json={"jobs": copy.deepcopy(tail_jobs) if tail_state.get("show_jobs") else []})
                        return
                    if path.startswith("/api/tail-discovery/jobs/"):
                        job_id = path.rsplit("/", 1)[-1]
                        job = next((j for j in tail_jobs if j["job_id"] == job_id), tail_jobs[0])
                        await route.fulfill(status=200, json=copy.deepcopy(job))
                        return
                    if path == "/api/tail-discovery/results":
                        query = dict(part.split("=", 1) for part in url.query.split("&") if "=" in part)
                        if query.get("job_id"):
                            if tail_state["job_delay_ms"]:
                                await asyncio.sleep(tail_state["job_delay_ms"] / 1000)
                            rows = copy.deepcopy(tail_quotes)
                        else:
                            if tail_state["delay_ms"]:
                                await asyncio.sleep(tail_state["delay_ms"] / 1000)
                            rows = copy.deepcopy(tail_quotes) if tail_state.get("return_quotes") else []
                        await route.fulfill(status=200, json={
                            "results": rows, "has_more": False, "next_offset": len(rows),
                        })
                        return

                    response = client.get(path + ("?" + url.query if url.query else ""), headers={"host": "127.0.0.1"})
                    await route.fulfill(
                        status=response.status_code,
                        content_type=response.headers.get("content-type", "text/plain"),
                        body=response.content,
                    )

                async with async_playwright() as p:
                    channel = os.getenv("FLIGHT_TRACKER_TEST_BROWSER_CHANNEL", "chrome").strip()
                    browser = await p.chromium.launch(
                        headless=True, **({"channel": channel} if channel else {})
                    )
                    context = await browser.new_context(viewport={"width": 1440, "height": 900})
                    await context.add_init_script(INIT_MODAL_GUARD)
                    await context.route("**/*", intercept)
                    page = await context.new_page()
                    errors = []
                    console_errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.on("console", lambda message: (
                        console_errors.append(message.text) if message.type == "error" else None
                    ))

                    await page.goto(f"{ORIGIN}/")
                    await page.wait_for_selector("#tailRunBtn", state="visible")
                    await page.wait_for_function(
                        "import('/static/app/store.js').then(m => m.tailState.results.loaded === true)"
                    )
                    await page.evaluate("document.body.dataset.workspace")

                    # ---- Rule 1: no decorative colored left bars on banners, list cards or rows ----
                    left_bar_offenders = await page.evaluate("""() => {
                      const selectors = '.panel, .task-row, .route-card, .profile-card, .credential-row, .metric-card, .login-guide-banner, .airchina-recovery-banner, .airchina-next-action, .tail-draft-notice, .tail-empty-state, .tail-option-card, .tail-result-card, .status-badge, .airchina-card, .settings-card, .price-change-pill';
                      return [...document.querySelectorAll(selectors)].filter(el => el.checkVisibility()).map(el => {
                        const cs = getComputedStyle(el);
                        return {tag: el.tagName, cls: el.className, bl: cs.borderLeftWidth, bt: cs.borderTopWidth,
                                blc: cs.borderLeftColor, btc: cs.borderTopColor};
                      }).filter(x => parseFloat(x.bl) > 1 || x.bl !== x.bt || (parseFloat(x.bl) > 0 && x.blc !== x.btc));
                    }""")
                    assert not left_bar_offenders, f"Rule 1 left bars found: {left_bar_offenders}"
                    verified.add(1)
                    initial_guide = await page.evaluate("""() => ({
                      strong: document.querySelector('#tailResults .tail-empty-state strong')?.textContent || '',
                      spanCount: document.querySelectorAll('#tailResults .tail-empty-state span').length,
                      runHint: document.getElementById('tailRunHint')?.innerText.trim() || '',
                    })""")
                    assert initial_guide["strong"] == "先选择我要乘坐的行程" and initial_guide["spanCount"] == 0 and initial_guide["runHint"], initial_guide

                    # ---- Default tail tab (rule 2/4/9 layout) ----
                    assert await page.locator(".tail-intro-note").count() == 0
                    h2_text = await page.locator("#tailDiscoveryPanel h2").first.inner_text()
                    assert h2_text == "甩尾发现", h2_text
                    order_tail = await page.evaluate("""() => {
                      const ed = document.getElementById('tailQueryEditor');
                      const ra = document.querySelector('.tail-run-actions');
                      const sc = document.getElementById('tailScheduleSettings');
                      const runBtn = document.getElementById('tailRunBtn');
                      return {
                        adjacent: ed.nextElementSibling === ra && ra.nextElementSibling === sc,
                        outsideFieldset: !document.getElementById('tailQueryFields').contains(sc),
                        insideForm: document.getElementById('tailDiscoveryForm').contains(sc),
                        runAboveSchedule: runBtn.getBoundingClientRect().bottom <= sc.getBoundingClientRect().top + 1,
                        runVisible: runBtn.checkVisibility(),
                      };
                    }""")
                    assert all(order_tail[k] for k in ("adjacent", "outsideFieldset", "insideForm", "runAboveSchedule", "runVisible")), order_tail
                    assert await page.locator("#tailScheduleSettings").evaluate("el => el.checkVisibility() && el.getBoundingClientRect().height >= 30")

                    # Tail accordion summary dedup + filter summary kept visible (smoke invariant)
                    acc = await page.evaluate("""() => {
                      const ed = document.getElementById('tailQueryEditor');
                      const qs = document.getElementById('tailQuerySummary');
                      ed.open = true;
                      const openHidden = getComputedStyle(qs).display === 'none';
                      ed.open = false;
                      const closedShown = getComputedStyle(qs).display !== 'none';
                      ed.open = true;
                      const fl = document.getElementById('tailFilters');
                      fl.open = true;
                      const filterSummaryText = document.getElementById('tailFilterSummary').innerText;
                      fl.open = false;
                      ed.open = false;
                      return {openHidden, closedShown, filterSummaryVisibleText: filterSummaryText};
                    }""")
                    assert acc["openHidden"] and acc["closedShown"], acc
                    assert "经济舱" in acc["filterSummaryVisibleText"], acc

                    # ---- Tasks tab: rules 1, 2, 5, 6, 8 ----
                    await goto_tab(page, "tasks")
                    await page.wait_for_function("document.querySelectorAll('#taskTableBody tr').length > 0")

                    task_checks = await page.evaluate("""() => {
                      const bg = (sel) => {
                        const el = document.querySelector(sel);
                        return el ? getComputedStyle(el).backgroundColor : null;
                      };
                      const radius = (sel) => {
                        const el = document.querySelector(sel);
                        return el ? getComputedStyle(el).borderTopLeftRadius : null;
                      };
                      const tabs = [...document.querySelectorAll('#taskViewTabs [data-task-view]')].map(b => {
                        const m = b.textContent.trim().match(/(\\d+)\\s*$/);
                        const count = m ? Number(m[1]) : null;
                        const active = b.getAttribute('aria-pressed') === 'true';
                        return {text: b.textContent.trim(), count, hidden: b.hidden, active};
                      });
                      const airRow = [...document.querySelectorAll('#taskTableBody tr.task-row')]
                        .find(tr => tr.innerText.includes('CTU') && tr.querySelector('.provider-tag')?.innerText.includes('国航'));
                      const airMeta = airRow ? airRow.querySelector('.task-route-meta')?.innerText || '' : '';
                      const groupRow = document.querySelector('tr.multi-city-group-row');
                      return {
                        okBg: bg('.status-badge.ok'), okRadius: radius('.status-badge.ok'),
                        errorBg: bg('.status-badge.error'), idleBg: bg('.status-badge.idle'),
                        scopeWarnBg: bg('.price-change-pill.scope-warn'),
                        scopeWarnText: document.querySelector('.price-change-pill.scope-warn')?.textContent || '',
                        targetHitCount: document.querySelectorAll('.price-change-pill.target-hit').length,
                        staleBg: bg('.stale-date-label'), staleText: document.querySelector('.stale-date-label')?.textContent || '',
                        providerTagBg: bg('.provider-tag'),
                        groupRowBg: groupRow ? getComputedStyle(groupRow).backgroundColor : null,
                        hitBadgeBg: bg('.target-hit-text'), hitBadgeText: document.querySelector('.target-hit-text')?.textContent || '',
                        taskSummaryText: document.getElementById('taskSummary').innerText,
                        reportBtnCount: document.querySelectorAll('#reportBtn').length,
                        exportLinks: document.querySelectorAll('.export-menu a[href]').length,
                        clearBtnHiddenDefault: document.getElementById('clearTaskFiltersBtn').hidden,
                        tabs,
                        airMeta,
                        detailBtnText: [...document.querySelectorAll('button[data-task-action="show-detail"]')].map(b => b.textContent.trim()).find(Boolean),
                        reloadText: document.getElementById('reloadBtn').textContent.trim(),
                        slotWidths: [...document.querySelectorAll('.task-sparkline-slot')].map(el => Math.round(el.getBoundingClientRect().width)),
                        scopeWarnTaxDupe: (() => {
                          const refRow = [...document.querySelectorAll('#taskTableBody tr.task-row')]
                            .find(tr => tr.querySelector('.scope-warn'));
                          return refRow ? refRow.querySelectorAll('.price-change-pill.tax-excluded').length : -1;
                        })(),
                        panelSubtitleCount: document.querySelectorAll('.task-panel-head .panel-subtitle').length,
                      };
                    }""")
                    assert task_checks["okBg"] in ("rgba(0, 0, 0, 0)", "transparent") and task_checks["okRadius"] == "0px", task_checks
                    assert task_checks["idleBg"] in ("rgba(0, 0, 0, 0)", "transparent"), task_checks
                    assert task_checks["errorBg"] == "rgb(254, 226, 226)", task_checks
                    assert task_checks["scopeWarnBg"] == "rgb(254, 243, 199)", task_checks
                    assert task_checks["scopeWarnText"] == "参考低于目标 · 未含税费", task_checks
                    assert task_checks["targetHitCount"] >= 1, task_checks
                    assert task_checks["staleBg"] in ("rgba(0, 0, 0, 0)", "transparent") and task_checks["staleText"] == "待查新日期", task_checks
                    assert task_checks["providerTagBg"] in ("rgba(0, 0, 0, 0)", "transparent"), task_checks
                    assert task_checks["hitBadgeBg"] in ("rgba(0, 0, 0, 0)", "transparent") and "条已达标" in task_checks["hitBadgeText"], task_checks
                    assert "项任务" not in task_checks["taskSummaryText"] and "项自动" not in task_checks["taskSummaryText"], task_checks
                    assert "有报价" in task_checks["taskSummaryText"], task_checks
                    assert task_checks["reportBtnCount"] == 0 and task_checks["exportLinks"] == 2, task_checks
                    assert task_checks["clearBtnHiddenDefault"] is True and task_checks["panelSubtitleCount"] == 0, task_checks
                    assert task_checks["detailBtnText"] == "查看详情" and task_checks["reloadText"] == "刷新本地数据", task_checks
                    assert task_checks["scopeWarnTaxDupe"] == 0, task_checks
                    zero_tabs = [t for t in task_checks["tabs"] if t["count"] == 0]
                    assert zero_tabs and all(t["hidden"] for t in zero_tabs), task_checks["tabs"]
                    nonzero_inactive = [t for t in task_checks["tabs"] if t["count"] and not t["active"]]
                    assert all(not t["hidden"] for t in nonzero_inactive), task_checks["tabs"]
                    assert "仅直飞" in task_checks["airMeta"] and "仅 PEK–CTU 直飞" not in task_checks["airMeta"] and "单程" not in task_checks["airMeta"], task_checks["airMeta"]
                    assert all(w == 104 for w in task_checks["slotWidths"]) and task_checks["slotWidths"], task_checks["slotWidths"]

                    # Filter interaction -> clear button appears, then hides again; multi-action row not clickable
                    initial_visible_rows = await page.locator("#taskTableBody tr:visible").count()
                    await page.select_option("#providerFilter", "airchina")
                    assert await page.locator("#clearTaskFiltersBtn").is_visible()
                    await page.locator("#clearTaskFiltersBtn").click()
                    assert await page.locator("#clearTaskFiltersBtn").is_hidden()

                    await page.locator('[data-task-view="auto"]').click()
                    assert await page.locator("#clearTaskFiltersBtn").is_visible()
                    await page.locator("#clearTaskFiltersBtn").click()
                    assert await page.locator('[data-task-view="all"]').get_attribute("aria-pressed") == "true"
                    assert await page.locator("#clearTaskFiltersBtn").is_hidden()
                    assert await page.locator("#taskTableBody tr:visible").count() == initial_visible_rows
                    # Pure-airchina card meta check in drawer trigger column placement
                    col_layout = await page.evaluate("""() => {
                      const btns = [...document.querySelectorAll('button[data-task-action="show-detail"]')].filter(b => b.textContent.trim());
                      return btns.every(b => Boolean(b.closest('td.cell-actions')));
                    }""")
                    assert col_layout, "查看详情 button must live inside 操作 column, not flight column"
                    verified.update([4, 5, 6])

                    drawer_before = await page.locator("#taskDetailDrawer").is_visible()
                    await page.locator("#taskTableBody tr.task-row .cell-provider").first.click()
                    assert drawer_before is False and not await page.locator("#taskDetailDrawer").is_visible(), "multi-action task row must not act as single-action row"


                    # ---- Rule 7/10: Drawer history fixed container + modal mutual exclusion ----
                    first_trigger = page.locator("button[data-task-action='show-detail']").first
                    await first_trigger.click()
                    assert await page.locator("#taskDetailDrawer").is_visible()
                    assert await page.evaluate("window.__visibleModalCount()") == 1

                    # Trigger confirm while drawer open: must never have 2 modals and confirm must be clickable
                    await page.evaluate("""() => {
                      window.__mutexResult = null;
                      import('/static/app/common.js').then(m => {
                        m.confirmAction('历史快照保留。', {title: '删除航线', confirmText: '删除', danger: true})
                          .then(v => { window.__mutexResult = v; });
                      });
                    }""")
                    await page.wait_for_selector("#appConfirmDialog:not([hidden])")
                    assert await page.locator("#taskDetailDrawer").is_hidden(), "drawer must close when confirm opens"
                    assert await page.evaluate("window.__visibleModalCount()") == 1
                    ok_hit = await page.locator("#appConfirmDialog [data-confirm-ok]").evaluate("""el => {
                      const r = el.getBoundingClientRect();
                      const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
                      return el === hit || el.contains(hit);
                    }""")
                    assert ok_hit, "confirm OK button must be clickable top target"
                    confirm_copy = await page.evaluate("""() => ({
                      title: document.getElementById('appConfirmTitle').textContent,
                      msg: document.getElementById('appConfirmMessage').textContent,
                      ok: document.querySelector('#appConfirmDialog [data-confirm-ok]').textContent.trim(),
                    })""")
                    assert confirm_copy["title"] == "删除航线" and confirm_copy["ok"] == "删除", confirm_copy
                    assert "？" not in confirm_copy["msg"] and "?" not in confirm_copy["msg"], confirm_copy
                    posts_before_mutex = len(posts)
                    await page.locator("#appConfirmDialog [data-confirm-ok]").click()
                    await page.wait_for_function("window.__mutexResult === true")
                    assert len(posts) == posts_before_mutex

                    # Reverse: confirm open -> showTaskDetail closes confirm and resolves false
                    await page.evaluate("""() => {
                      window.__reverseConfirmResult = null;
                      import('/static/app/common.js').then(m => {
                        m.confirmAction('测试反向互斥', {title: '删除航线', confirmText: '删除'})
                          .then(v => { window.__reverseConfirmResult = v; });
                      });
                    }""")
                    await page.wait_for_selector("#appConfirmDialog:not([hidden])")
                    await page.evaluate(
                        "import('/static/app/dashboard.js').then(m => m.showTaskDetail(" + json.dumps(k_ref) + ", 'airchina'))"
                    )
                    await page.wait_for_selector("#taskDetailDrawer:not([hidden])")
                    await page.wait_for_function("window.__reverseConfirmResult === false")
                    assert await page.locator("#appConfirmDialog").is_hidden()
                    assert await page.evaluate("window.__visibleModalCount()") == 1

                    # Drawer content dedupe and fixed-height skeleton across loading / loaded / empty / error
                    drawer_scope = await page.evaluate("""() => ({
                      taxBanners: document.querySelectorAll('#drawerBody .tax-scope-banner').length,
                      oldLabels: document.querySelectorAll('#drawerBody .price-scope-label, #drawerBody .target-price-scope-note').length,
                      bannerBg: getComputedStyle(document.querySelector('#drawerBody .tax-scope-banner')).backgroundColor,
                    })""")
                    assert drawer_scope["taxBanners"] == 1 and drawer_scope["oldLabels"] == 0, drawer_scope
                    assert drawer_scope["bannerBg"] not in ("rgb(255, 247, 237)",), drawer_scope
                    verified.add(2)
                    await page.keyboard.press("Escape")
                    await page.wait_for_function("document.getElementById('taskDetailDrawer').hidden === true")

                    # Focus restoration via mutex: drawer -> confirm -> Escape focuses original trigger
                    first_trigger = page.locator("button[data-task-action='show-detail'].ghost").first
                    await first_trigger.evaluate("el => { window.__origTrigger = el; el.focus(); }")
                    await first_trigger.click()
                    await page.wait_for_selector("#taskDetailDrawer:not([hidden])")
                    await page.evaluate("""() => {
                      import('/static/app/common.js').then(m => m.confirmAction('焦点测试', {title: '删除航线', confirmText: '删除'}));
                    }""")
                    await page.wait_for_selector("#appConfirmDialog:not([hidden])")
                    assert await page.locator("#taskDetailDrawer").is_hidden()
                    await page.keyboard.press("Escape")
                    await page.wait_for_function("document.getElementById('appConfirmDialog').hidden")
                    assert await page.evaluate("document.activeElement === window.__origTrigger"), "drawer->confirm Escape must return focus to trigger"

                    # Reverse focus path: focus trigger -> confirm -> showTaskDetail -> Escape focuses trigger
                    await first_trigger.evaluate("el => el.focus()")
                    await page.evaluate("""() => {
                      import('/static/app/common.js').then(m => m.confirmAction('反向焦点测试', {title: '删除航线', confirmText: '删除'}));
                    }""")
                    await page.wait_for_selector("#appConfirmDialog:not([hidden])")
                    await page.evaluate(
                        "import('/static/app/dashboard.js').then(m => m.showTaskDetail(" + json.dumps(k_hit) + ", 'ctrip'))"
                    )
                    await page.wait_for_selector("#taskDetailDrawer:not([hidden])")
                    assert await page.locator("#appConfirmDialog").is_hidden()
                    await page.keyboard.press("Escape")
                    await page.wait_for_function("document.getElementById('taskDetailDrawer').hidden")
                    assert await page.evaluate("document.activeElement === window.__origTrigger"), "confirm->drawer Escape must return focus to trigger"
                    verified.add(3)

                    history_heights = []
                    for mode, wait_sel in (("ok", "#drawerHistoryBody svg.history-chart"),
                                           ("empty", "#drawerHistoryBody .history-empty-cell"),
                                           ("error", "#drawerHistoryBody .history-error-cell")):
                        history_state["mode"] = mode
                        history_state["delay_ms"] = 700
                        await page.evaluate(
                            "import('/static/app/dashboard.js').then(m => { m.showTaskDetail(" + json.dumps(k_hit) + ", 'ctrip'); })"
                        )
                        await page.wait_for_selector("#drawerHistoryBody .history-table-skeleton", state="attached")
                        loading_box = await page.evaluate("""() => {
                          const body = document.getElementById('drawerBody');
                          const hist = document.getElementById('drawerHistoryBody');
                          const below = body.querySelector('details.flight-details');
                          const heads = [...hist.querySelectorAll('thead th')].map(th => th.textContent.trim());
                          return {h: hist.getBoundingClientRect().height,
                                  hasSkChart: Boolean(hist.querySelector('.history-chart-skeleton')),
                                  heads,
                                  shift: below ? below.getBoundingClientRect().top - body.getBoundingClientRect().top : 0};
                        }""")
                        assert loading_box["hasSkChart"] and loading_box["heads"] == ["查询时间", "价格", "航班"], loading_box
                        await page.wait_for_selector(wait_sel, state="attached", timeout=8000)
                        loaded_box = await page.evaluate("""() => {
                          const body = document.getElementById('drawerBody');
                          const hist = document.getElementById('drawerHistoryBody');
                          const below = body.querySelector('details.flight-details');
                          return {h: hist.getBoundingClientRect().height,
                                  skCharts: hist.querySelectorAll('.history-chart-skeleton').length,
                                  tables: hist.querySelectorAll('table.history-table').length,
                                  summary: document.getElementById('drawerHistorySummary').textContent,
                                  shift: below ? below.getBoundingClientRect().top - body.getBoundingClientRect().top : 0};
                        }""")
                        assert loaded_box["skCharts"] == 0 and loaded_box["tables"] == 1, (mode, loaded_box)
                        history_heights.append((mode, round(loading_box["h"], 1), round(loaded_box["h"], 1)))
                        assert abs(loading_box["h"] - loaded_box["h"]) <= 1.5, history_heights
                        assert abs(loading_box["shift"] - loaded_box["shift"]) <= 2, (mode, loading_box, loaded_box)
                        if mode == "empty":
                            assert loaded_box["summary"] == "共 0 条", loaded_box
                        if mode == "error":
                            assert loaded_box["summary"] == "历史价格读取失败", loaded_box
                    history_state["delay_ms"] = 0
                    history_state["mode"] = "ok"
                    verified.add(10)

                    # Escape closes drawer and restores focus
                    await page.keyboard.press("Escape")
                    await page.wait_for_function("document.getElementById('taskDetailDrawer').hidden === true")

                    # ---- Gate banner in-place recovery (rule 4/5) & resume-policy confirm ----
                    dashboard_data["airchina_query_policy"] = {
                        "paused": True, "pause_reason": "needs_verification", "active": False, "retry_after_seconds": 0,
                    }
                    await page.evaluate("import('/static/app/dashboard.js').then(m => m.fetchDashboard())")
                    await page.wait_for_selector("#airchinaGateBanner:not([hidden])")
                    gate_btn = page.locator('#airchinaGateBanner [data-airchina-banner-action="open-workspace"]')
                    assert await gate_btn.inner_text() == "打开国航验证窗口"
                    await gate_btn.click()
                    await page.wait_for_selector("#airchinaMonitorRecoveryBanner:not([hidden])")
                    assert await page.evaluate("document.body.dataset.workspace") == "tasks", "open-workspace must stay on tasks"
                    assert await page.evaluate("window.__visibleModalCount()") == 0
                    await page.locator("#airchinaMonitorDismissBtn").click()
                    await page.wait_for_selector("#airchinaMonitorRecoveryBanner", state="hidden")

                    await page.locator('#airchinaGateBanner [data-airchina-banner-action="resume-policy"]').click()
                    await page.wait_for_selector("#appConfirmDialog:not([hidden])")
                    resume_copy = await page.evaluate("""() => ({
                      t: document.getElementById('appConfirmTitle').textContent,
                      m: document.getElementById('appConfirmMessage').textContent,
                      b: document.querySelector('#appConfirmDialog [data-confirm-ok]').textContent.trim(),
                    })""")
                    assert resume_copy["t"] == "解除国航查询暂停" and resume_copy["b"] == "解除暂停", resume_copy
                    posts_before_cancel = len(posts)
                    await page.locator("#appConfirmDialog button[data-confirm-cancel]").click()
                    await page.wait_for_function("document.getElementById('appConfirmDialog').hidden")
                    assert len(posts) == posts_before_cancel
                    dashboard_data["airchina_query_policy"] = {"paused": False, "pause_reason": None, "active": False, "retry_after_seconds": 0}

                    # Global run status warning vs ok badge (rule 6)
                    await page.evaluate("import('/static/app/dashboard.js').then(m => m.renderGlobalRunStatus({errors:[{error:'x'}]}))")
                    assert await page.locator("#globalRunStatus").evaluate("el => getComputedStyle(el).backgroundColor") == "rgb(254, 243, 199)"
                    await page.evaluate("import('/static/app/dashboard.js').then(m => m.renderGlobalRunStatus({errors:[]}))")

                    # Expired shift bar scoped to tasks tab only (rule 5)
                    await page.evaluate("""import('/static/app/dashboard.js').then(m => {
                      m.renderExpiredShiftBar([{route_key: 'exp-1', is_expired: true}]);
                    })""")
                    assert await page.locator("#expiredShiftBar").evaluate("el => Boolean(el.closest('.task-workspace'))")
                    assert await page.locator("#expiredShiftBar").is_visible()
                    await goto_tab(page, "settings")
                    assert await page.locator("#expiredShiftBar").is_hidden(), "expiredShiftBar must not leak onto settings tab"

                    # ---- Settings page: rules 2, 3, 4, 5, 6, 8, 9 ----
                    await page.wait_for_function("document.querySelectorAll('#credentialList .credential-row').length > 0")
                    settings_checks = await page.evaluate("""() => {
                      const grid = document.querySelector('.settings-grid');
                      const cards = [...grid.children].filter(el => el.classList.contains('settings-card'));
                      const ptl = document.getElementById('platformToggleList');
                      const toggleCard = ptl.closest('.settings-card');
                      const mk = document.getElementById('masterKeyBlock');
                      const cred = document.getElementById('credentialList');
                      const masterCard = cred.closest('.settings-card');
                      const ri = document.getElementById('runtimeInfoList');
                      const riDetails = ri.closest('details');
                      const notifyForm = document.getElementById('notifyForm');
                      const ne = document.getElementById('notifyEnabledInput');
                      const bark = document.getElementById('notifyBarkInput');
                      const badgeStyle = (sel) => {
                        const el = document.querySelector(sel);
                        return el ? {cls: el.className, bg: getComputedStyle(el).backgroundColor, text: el.textContent.trim()} : null;
                      };
                      const unconf = document.querySelector('.credential-row[data-credential-open]');
                      const rows = [...document.querySelectorAll('#credentialList .credential-row')];
                      const multiRowsHaveRowOpen = rows.filter(r => !r.hasAttribute('data-credential-open')).length;
                      return {
                        cardCount: cards.length,
                        gridCols: getComputedStyle(grid).gridTemplateColumns.split(' ').length,
                        toggleCardOwn: toggleCard && toggleCard !== masterCard && toggleCard.querySelector('h3')?.textContent.includes('查询平台启用'),
                        masterBeforeCred: mk.getBoundingClientRect().top < cred.getBoundingClientRect().top,
                        pathInClosedDetails: Boolean(riDetails && riDetails.tagName === 'DETAILS' && !riDetails.open),
                        notifyMasterInFormFirst: notifyForm && notifyForm.contains(ne) && ne.getBoundingClientRect().bottom <= bark.getBoundingClientRect().top + 2,
                        masterKeyBadge: badgeStyle('#masterKeyBadge'),
                        schedulerBadge: badgeStyle('#schedulerBadge'),
                        unconfRole: unconf?.getAttribute('role'), unconfTab: unconf?.getAttribute('tabindex'),
                        unconfCursor: unconf ? getComputedStyle(unconf).cursor : null,
                        unconfChevron: unconf?.querySelector('.row-chevron')?.textContent.trim(),
                        unconfButtons: unconf ? unconf.querySelectorAll('button').length : -1,
                        multiRowsHaveRowOpen,
                        autostartLabelText: document.querySelector('#autostartSwitch .auto-switch-label')?.textContent || '',
                    };
                    }""")
                    assert settings_checks["cardCount"] == 4 and settings_checks["gridCols"] == 2, settings_checks
                    assert settings_checks["toggleCardOwn"] and settings_checks["masterBeforeCred"], settings_checks
                    assert settings_checks["pathInClosedDetails"] and settings_checks["notifyMasterInFormFirst"], settings_checks
                    assert "status-badge warning" in settings_checks["masterKeyBadge"]["cls"], settings_checks["masterKeyBadge"]
                    assert settings_checks["masterKeyBadge"]["bg"] == "rgb(254, 243, 199)", settings_checks["masterKeyBadge"]
                    assert settings_checks["schedulerBadge"]["bg"] in ("rgba(0, 0, 0, 0)", "transparent"), settings_checks["schedulerBadge"]
                    assert settings_checks["unconfRole"] == "button" and settings_checks["unconfTab"] == "0", settings_checks
                    assert settings_checks["unconfCursor"] == "pointer" and settings_checks["unconfChevron"] == "›", settings_checks
                    assert settings_checks["unconfButtons"] == 0, settings_checks
                    assert settings_checks["autostartLabelText"].strip() == "", settings_checks

                    # Configured feizhu row has 2 explicit actions and no whole-row click
                    feizhu_row = page.locator('.credential-row[data-credential-action], .credential-row').filter(has=page.locator('[data-provider="feizhu"]')).first
                    feizhu_html = await page.locator("#credentialList").inner_html()
                    assert 'data-credential-action="edit" data-provider="feizhu"' in feizhu_html
                    assert await feizhu_row.get_attribute("data-credential-open") is None
                    assert await feizhu_row.locator("button").count() >= 2

                    # Whole-row click at left-middle area opens inline form (no dialog) with visible labels
                    unconf_row = page.locator('[data-credential-open="ctrip"]')
                    await unconf_row.click(position={"x": 24, "y": 20})
                    inline_form = page.locator('.credential-edit-form[data-provider="ctrip"]')
                    await inline_form.wait_for(state="visible")
                    assert await page.evaluate("window.__visibleModalCount()") == 0, "credential editor must be inline, not a modal"
                    label_check = await inline_form.evaluate("""form => ({
                      insideList: Boolean(form.closest('#credentialList')),
                      inputs: [...form.querySelectorAll('input')].filter(i => i.type !== 'hidden').map(i => ({
                        name: i.name, labelled: Boolean(i.labels && i.labels.length),
                      })),
                      saveText: form.querySelector('button[type="submit"]')?.textContent.trim(),
                    })""")
                    assert label_check["insideList"] and label_check["inputs"], label_check
                    assert all(i["labelled"] and i["name"] for i in label_check["inputs"]), label_check
                    assert label_check["saveText"] == "保存账号密码", label_check
                    await inline_form.locator('[data-credential-action="cancel"]').click()
                    await page.locator('[data-credential-open="ctrip"]').wait_for(state="visible")

                    # env single-action row must also be whole-row clickable with chevron and zero inner buttons
                    env_row = page.locator('[data-credential-open="priceline"]')
                    assert await env_row.get_attribute("role") == "button"
                    assert (await env_row.locator(".row-chevron").inner_text()).strip() == "›"
                    assert await env_row.locator("button").count() == 0
                    await env_row.click(position={"x": 20, "y": 18})
                    await page.locator('.credential-edit-form[data-provider="priceline"]').wait_for(state="visible")
                    await page.locator('.credential-edit-form[data-provider="priceline"] [data-credential-action="cancel"]').click()

                    # Keyboard Enter and Space on single-action rows
                    await page.locator('[data-credential-open="airchina"]').focus()
                    await page.keyboard.press("Enter")
                    await page.locator('.credential-edit-form[data-provider="airchina"]').wait_for(state="visible")
                    await page.locator('.credential-edit-form[data-provider="airchina"] [data-credential-action="cancel"]').click()
                    await page.locator('[data-credential-open="airchina"]').focus()
                    await page.keyboard.press("Space")
                    await page.locator('.credential-edit-form[data-provider="airchina"]').wait_for(state="visible")
                    await page.locator('.credential-edit-form[data-provider="airchina"] [data-credential-action="cancel"]').click()

                    # Credential typing then cancel: no test-notification block, no refresh confirm, focus returns to row
                    await page.locator('[data-credential-open="ctrip"]').click(position={"x": 24, "y": 20})
                    cred_input = page.locator('.credential-edit-form[data-provider="ctrip"] [name="username"]')
                    await cred_input.fill("13800138000")
                    await page.locator('.credential-edit-form[data-provider="ctrip"] [data-credential-action="cancel"]').click()
                    await page.wait_for_function("document.activeElement?.getAttribute('data-credential-open') === 'ctrip'")
                    test_posts_before = len([p for p in posts if p[1] == "/api/settings/notifications/test"])
                    await page.locator("#testNotificationBtn").click()
                    for _ in range(40):
                        if len([p for p in posts if p[1] == "/api/settings/notifications/test"]) > test_posts_before:
                            break
                        await asyncio.sleep(0.05)
                    assert len([p for p in posts if p[1] == "/api/settings/notifications/test"]) == test_posts_before + 1, "credential typing + cancel must not block test notification"
                    await page.locator("#settingsRefreshBtn").click()
                    await page.wait_for_timeout(200)
                    assert await page.locator("#appConfirmDialog").is_hidden(), "credential typing + cancel must not trigger discard confirm"

                    # Master key configured with no credentials file must render normal ok, not red decrypt error
                    settings_data["master_key"] = {"configured": True, "can_decrypt_credentials": False, "credentials_file_exists": False}
                    await page.evaluate("import('/static/app/settings.js').then(m => m.fetchSettings(true))")
                    assert "status-badge ok" in (await page.locator("#masterKeyBadge").get_attribute("class"))
                    assert (await page.locator("#masterKeyBadge").evaluate("el => getComputedStyle(el).backgroundColor")) in ("rgba(0, 0, 0, 0)", "transparent")
                    settings_data["master_key"] = copy.deepcopy(baseline_settings["master_key"])
                    await page.evaluate("import('/static/app/settings.js').then(m => m.fetchSettings(true))")
                    verified.add(8)

                    # Dirty guard on test notification & refresh discard confirm
                    await page.locator("#notifyBarkInput").fill("https://api.day.app/local-test-key-only")
                    posts_before_test = len(posts)
                    await page.locator("#testNotificationBtn").click()
                    await page.wait_for_function("document.getElementById('completionToast')?.textContent.includes('请先保存通知设置')")
                    assert len(posts) == posts_before_test, "dirty test notification must not send POST"
                    await page.locator("#settingsRefreshBtn").click()
                    await page.wait_for_selector("#appConfirmDialog:not([hidden])")
                    assert await page.evaluate("window.__visibleModalCount()") == 1
                    await page.locator("#appConfirmDialog button[data-confirm-cancel]").click()
                    await page.wait_for_function("document.getElementById('appConfirmDialog').hidden")
                    assert await page.locator("#notifyBarkInput").input_value() == "https://api.day.app/local-test-key-only"

                    # Save notifications while credential & masterKey drafts exist -> must not wipe them
                    await page.locator('[data-credential-open="ctrip"]').click(position={"x": 24, "y": 20})
                    draft_user = page.locator('.credential-edit-form[data-provider="ctrip"] [name="username"]')
                    await draft_user.fill("keep-draft-user")
                    await page.locator("#masterKeyInput").fill("master-draft-pass-123")
                    save_notify_posts_before = len([p for p in posts if p[1] == "/api/settings/notifications"])
                    await page.locator("#saveNotificationsBtn").click()
                    for _ in range(50):
                        if len([p for p in posts if p[1] == "/api/settings/notifications"]) > save_notify_posts_before:
                            break
                        await asyncio.sleep(0.05)
                    assert await draft_user.input_value() == "keep-draft-user", "saving notify wiped credential draft"
                    assert await page.locator("#masterKeyInput").input_value() == "master-draft-pass-123", "saving notify wiped masterKey draft"
                    await page.locator('.credential-edit-form[data-provider="ctrip"] [data-credential-action="cancel"]').click()

                    # Save master key while notify checkbox dirty -> must not revert unsaved notify toggle
                    settings_data["notifications"]["enabled"] = False
                    await page.evaluate("import('/static/app/settings.js').then(m => m.fetchSettings(true))")
                    await page.locator("#notifyEnabledInput").check()
                    mk_posts_before = len([p for p in posts if p[1] == "/api/settings/master-key"])
                    await page.locator("#masterKeyInput").fill("valid-master-pass-123")
                    await page.locator('#masterKeyForm button[type="submit"]').click()
                    for _ in range(60):
                        if len([p for p in posts if p[1] == "/api/settings/master-key"]) > mk_posts_before:
                            break
                        await asyncio.sleep(0.05)
                    await page.wait_for_timeout(350)
                    assert await page.locator("#notifyEnabledInput").is_checked(), "saving master key reverted unsaved notify draft"

                    # Confirm discard on settings refresh restores clean state
                    await page.locator("#settingsRefreshBtn").click()
                    await page.wait_for_selector("#appConfirmDialog:not([hidden])")
                    await page.locator("#appConfirmDialog [data-confirm-ok]").click()
                    await page.wait_for_function("document.getElementById('appConfirmDialog').hidden")
                    await page.wait_for_timeout(250)

                    # Enter inside notify text input saves exactly once (not 0 and not 2)
                    await page.locator("#notifyBarkInput").fill("https://api.day.app/enter-save-check")
                    notify_posts_before = len([p for p in posts if p[1] == "/api/settings/notifications"])
                    await page.locator("#notifyBarkInput").focus()
                    await page.keyboard.press("Enter")
                    for _ in range(50):
                        if len([p for p in posts if p[1] == "/api/settings/notifications"]) > notify_posts_before:
                            break
                        await asyncio.sleep(0.05)
                    await page.wait_for_timeout(150)
                    assert len([p for p in posts if p[1] == "/api/settings/notifications"]) == notify_posts_before + 1, "Enter in notify input must save exactly once"
                    settings_data["notifications"]["enabled"] = False

                    # Delete credential confirm copy (cancel -> no POST)
                    await page.locator('[data-credential-action="delete"][data-provider="feizhu"]').click()
                    await page.wait_for_selector("#appConfirmDialog:not([hidden])")
                    del_copy = await page.evaluate("""() => ({
                      t: document.getElementById('appConfirmTitle').textContent,
                      m: document.getElementById('appConfirmMessage').textContent,
                      b: document.querySelector('#appConfirmDialog [data-confirm-ok]').textContent.trim(),
                    })""")
                    assert del_copy["t"] == "删除平台凭据" and del_copy["b"] == "删除" and "确定" not in del_copy["m"], del_copy
                    posts_before_del_cancel = len(posts)
                    await page.locator("#appConfirmDialog button[data-confirm-cancel]").click()
                    await page.wait_for_function("document.getElementById('appConfirmDialog').hidden")
                    assert len(posts) == posts_before_del_cancel
                    metrics["disabled_checked"] += await assert_disabled_ok(page, "settings")

                    # ---- Profiles page: rule 6 badge tones and rule 2 banner self-reference ----
                    await goto_tab(page, "profiles")
                    await page.wait_for_selector(".profile-card")
                    await page.wait_for_function("document.querySelectorAll('#browserProfileList .profile-card-skeleton').length === 0")
                    profile_checks = await page.evaluate("""() => ({
                      warnBg: (() => { const el = document.querySelector('.profile-status.warn'); return el ? getComputedStyle(el).backgroundColor : null; })(),
                      plainBgs: [...document.querySelectorAll('.profile-status.plain')].map(el => getComputedStyle(el).backgroundColor),
                      activeTextPresent: document.getElementById('browserProfileList').innerText.includes('自动查询运行中'),
                      selfGuideButtons: document.querySelectorAll('#loginGuideBanner [data-login-guide-action="profiles"]').length,
                      stepsLists: document.querySelectorAll('#loginGuideBanner ol, .login-guide-steps').length,
                    })""")
                    assert profile_checks["warnBg"] and profile_checks["warnBg"] != "rgba(0, 0, 0, 0)", profile_checks
                    assert profile_checks["activeTextPresent"] and profile_checks["plainBgs"], profile_checks
                    assert all(bg in ("rgba(0, 0, 0, 0)", "transparent") for bg in profile_checks["plainBgs"]), profile_checks
                    assert profile_checks["selfGuideButtons"] == 0 and profile_checks["stepsLists"] == 0, profile_checks
                    metrics["disabled_checked"] += await assert_disabled_ok(page, "profiles")

                    # ---- Routes page: rule 2, 4, 9 form order ----
                    await goto_tab(page, "routes")
                    route_order = await page.evaluate("""() => {
                      const top = (sel) => document.querySelector(sel).getBoundingClientRect().top;
                      const bottom = (sel) => document.querySelector(sel).getBoundingClientRect().bottom;
                      const more = document.getElementById('routeMoreOptions');
                      const coreExtra = document.querySelector('.route-core-extra');
                      return {
                        originAboveDate: top('#originInput') < top('#departureDateInput'),
                        dateAbovePass: bottom('#departureDateInput') <= top('#passengersInput') + 1,
                        passTargetSameRow: Math.abs(top('#passengersInput') - top('#targetPriceInput')) < 5,
                        targetAbovePlatform: bottom('#targetPriceInput') <= top('.provider-fieldset') + 1,
                        platformAboveMore: bottom('.provider-fieldset') <= top('#routeMoreOptions') + 1,
                        moreAboveSave: bottom('#routeMoreOptions') <= top('#saveRouteBtn') + 1,
                        targetVisibleWithoutMore: document.getElementById('targetPriceInput').checkVisibility(),
                        moreOpen: more.open,
                        summaryText: more.querySelector('summary').textContent.trim(),
                        coreCols: getComputedStyle(coreExtra).gridTemplateColumns.split(' ').length,
                        hasSevenDay: [...document.querySelectorAll('[data-date-offset="7"]')].every(b => b.textContent.trim() === '7天后'),
                        subtitleCount: document.querySelectorAll('#routeFormHeading').length && !document.querySelector('.route-grid').innerText.includes('设置要监控的航线'),
                        cardButtons: [...document.querySelectorAll('.route-card .card-actions button')].map(b => ({t: b.textContent.trim(), ws: getComputedStyle(b).whiteSpace, h: b.getBoundingClientRect().height})),
                    };
                    }""")
                    for key in ("originAboveDate", "dateAbovePass", "passTargetSameRow", "targetAbovePlatform",
                                "platformAboveMore", "moreAboveSave", "targetVisibleWithoutMore", "hasSevenDay", "subtitleCount"):
                        assert route_order[key], (key, route_order)
                    assert route_order["moreOpen"] is False and route_order["summaryText"] == "更多条件（可选）", route_order
                    assert route_order["coreCols"] == 2, route_order
                    for btn in route_order["cardButtons"]:
                        assert btn["ws"] == "nowrap" and btn["h"] < 60, btn
                    assert any(b["t"] == "编辑" for b in route_order["cardButtons"])
                    matching_pure = await page.evaluate("""([origin, dest]) => {
                      const cards = [...document.querySelectorAll('.route-card')];
                      const c = cards.find(el => (el.querySelector('h3')?.textContent || '').includes(origin) && (el.querySelector('h3')?.textContent || '').includes(dest) && !(el.querySelector('h3')?.textContent || '').includes('携程'));
                      return c ? c.innerText : '';
                    }""", [t_ref["origin"], t_ref["destination"]])
                    assert matching_pure and "仅直飞" in matching_pure and "可转机" not in matching_pure, matching_pure
                    assert all("改日期" not in b["t"] and b["t"] != "关自动" for b in route_order["cardButtons"])

                    # Editing hides duplicate top-right reset button
                    await page.locator('.route-card [data-action="edit"]').first.click()
                    await page.wait_for_function("document.getElementById('routeEditBanner').hidden === false")
                    assert await page.locator("#resetRouteBtn").is_hidden()
                    await page.locator("#cancelEditRouteBtn").click()
                    metrics["disabled_checked"] += await assert_disabled_ok(page, "routes")

                    # ---- Experiments page: rule 4, 6, 9 order ----
                    await goto_tab(page, "experiments")
                    await page.wait_for_timeout(400)
                    exp_checks = await page.evaluate("""() => {
                      const h3s = [...document.querySelectorAll('#airchinaExperimentPanel .airchina-card h3')].map(h => h.textContent.trim());
                      const errEl = document.getElementById('airchinaExperimentError');
                      const prevErr = errEl.textContent;
                      errEl.textContent = '模拟错误提示';
                      const top = (sel) => document.querySelector(sel).getBoundingClientRect().top;
                      const bottom = (sel) => document.querySelector(sel).getBoundingClientRect().bottom;
                      const advancedBeforeError = bottom('#airchinaAdvancedSettings') <= top('#airchinaExperimentError') + 1;
                      const errorAboveSubmit = bottom('#airchinaExperimentError') <= top('#airchinaExperimentForm .airchina-primary-actions') + 1 && errEl.getBoundingClientRect().height > 0;
                      const limitsBeforeSubmit = (() => {
                        const s = [...document.querySelectorAll('#airchinaExperimentForm summary')].find(el => el.textContent.trim() === '限制与说明');
                        const btn = document.querySelector('#airchinaExperimentForm .airchina-primary-actions');
                        return Boolean(s && btn && s.getBoundingClientRect().top < btn.getBoundingClientRect().top);
                      })();
                      const policyDetails = document.getElementById('airchinaQueryPolicy').closest('details');
                      policyDetails.open = true;
                      const backupTop = top('#airchinaSessionBackup');
                      const detailsActions = policyDetails.querySelector('.actions');
                      const actionsTop = detailsActions.getBoundingClientRect().top;
                      policyDetails.open = false;
                      errEl.textContent = prevErr;
                      const badges = [...document.querySelectorAll('#airchinaExperimentPanel .status-badge')].map(el => ({
                        cls: el.className, bg: getComputedStyle(el).backgroundColor, text: el.textContent.trim(),
                      }));
                      const st = document.getElementById('airchinaExperimentStatus');
                      return {
                        h3s, formHintCount: document.getElementById('airchinaFormHint') ? 1 : 0,
                        advancedBeforeError,
                        errorAboveSubmit,
                        limitsBeforeSubmit,
                        continueBeforeRefresh: (() => {
                          const cont = document.getElementById('airchinaExperimentContinue');
                          const ref = document.getElementById('airchinaExperimentRefresh');
                          const parent = cont.parentElement;
                          if (!parent || ref.parentElement !== parent) return false;
                          if (Array.from(parent.children).indexOf(cont) >= Array.from(parent.children).indexOf(ref)) return false;
                          return (!cont.checkVisibility() || !ref.checkVisibility()) || cont.getBoundingClientRect().left < ref.getBoundingClientRect().left;
                        })(),
                        basicNoteCount: (document.getElementById('airchinaExperimentForm').closest('.airchina-card')?.querySelectorAll('.airchina-card-note').length ?? 0),
                        backupBeforeButtons: backupTop < actionsTop,
                        refreshText: document.getElementById('airchinaExperimentRefresh').textContent.trim(),
                        useAsRouteText: document.getElementById('airchinaUseAsRouteBtn').textContent.trim(),
                        resumeText: document.getElementById('airchinaQueryResume').textContent.trim(),
                        nextActionBarLeft: getComputedStyle(document.getElementById('airchinaNextAction')).borderLeftWidth,
                        statusEmpty: st.textContent.trim() === '',
                        statusHiddenWhenEmpty: !st.checkVisibility(),
                        badges,
                      };
                    }""")
                    assert exp_checks["h3s"] == ["准备登录态", "查询条件", "查询进度", "查询结果"], exp_checks["h3s"]
                    assert exp_checks["formHintCount"] == 0 and exp_checks["advancedBeforeError"] and exp_checks["errorAboveSubmit"] and exp_checks["limitsBeforeSubmit"], exp_checks
                    assert exp_checks["continueBeforeRefresh"] and exp_checks["backupBeforeButtons"], exp_checks
                    assert exp_checks["refreshText"] == "刷新任务记录" and exp_checks["useAsRouteText"] == "带入航线配置表单", exp_checks
                    assert exp_checks["resumeText"] == "解除国航查询暂停", exp_checks
                    assert exp_checks["statusEmpty"] and exp_checks["statusHiddenWhenEmpty"], exp_checks
                    assert exp_checks["basicNoteCount"] == 0 and exp_checks["nextActionBarLeft"] in ("0px",), exp_checks
                    # Pure airchina route card shows 仅直飞 not 可转机
                    verified.add(9)
                    for b in exp_checks["badges"]:
                        if "status-badge ready" in b["cls"] or "status-badge active" in b["cls"]:
                            assert b["bg"] in ("rgba(0, 0, 0, 0)", "transparent"), b
                    metrics["disabled_checked"] += await assert_disabled_ok(page, "experiments")

                    # ---- Logs page: #logBox fixed height (rule 10) ----
                    log_state["delay_ms"] = 600
                    await goto_tab(page, "insights")
                    initial_log_box = await page.locator("#logBox").evaluate("el => ({h: el.getBoundingClientRect().height, text: el.textContent})")
                    await page.wait_for_function("document.getElementById('logBox').textContent !== '加载中...'")
                    loaded_log_box = await page.locator("#logBox").evaluate("el => el.getBoundingClientRect().height")
                    log_state["delay_ms"] = 0
                    assert abs(initial_log_box["h"] - loaded_log_box) <= 1, (initial_log_box, loaded_log_box)
                    assert loaded_log_box >= 270, loaded_log_box

                    # ---- Tail skeleton uniqueness & history lazy-load fixed scroll box (rule 10) ----
                    await goto_tab(page, "tail")
                    guide_state = await page.evaluate("""async () => {
                      const s = await import('/static/app/store.js');
                      s.tailState.results.loaded = false;
                      s.tailState.results.items = [];
                      s.tailState.results.view = 'current';
                      const prevSel = s.tailState.job.selectedId;
                      s.tailState.job.selectedId = '';
                      const r = await import('/static/app/tail_results.js');
                      r.renderTailResults([]);
                      const guideText = document.querySelector('#tailResults .tail-empty-state strong')?.textContent || '';
                      s.tailState.job.selectedId = 'hist-job-1';
                      r.renderTailResults([]);
                      s.tailState.job.selectedId = prevSel;
                      const skCard = document.querySelector('#tailResults .tail-skeleton-card');
                      return {
                        guideText,
                        skeletons: document.querySelectorAll('#tailResults .tail-skeleton-card').length,
                        structured: skCard ? Boolean(skCard.querySelector('.tail-sk-head') && skCard.querySelector('.tail-sk-legs') && skCard.querySelector('.tail-sk-quote')) : false,
                        skListH: document.querySelector('#tailResults .tail-skeleton-list')?.getBoundingClientRect().height || 0,
                        optionCards: document.querySelectorAll('#tailResults .tail-option-card').length,
                        emptyBoxes: document.querySelectorAll('#tailResults .tail-empty-state').length,
                      };
                    }""")
                    assert guide_state["guideText"] == "先选择我要乘坐的行程", guide_state
                    assert guide_state["skeletons"] == 2 and guide_state["structured"] and guide_state["optionCards"] == 0 and guide_state["emptyBoxes"] == 0, guide_state

                    # Render 2 real tail cards matching 2 skeleton cards: list height stays close
                    two_quotes = tail_quotes[:2]
                    await page.evaluate("""async (rows) => {
                      const r = await import('/static/app/tail_results.js');
                      const res = await import('/static/app/store.js');
                      res.tailState.results.loaded = true;
                      res.tailState.results.items = rows;
                      r.renderTailResults(rows);
                    }""", two_quotes)
                    assert await page.locator("#tailResults .tail-option-card").count() == 2
                    loaded_list_h = await page.locator("#tailResults").evaluate("el => el.getBoundingClientRect().height")
                    assert abs(loaded_list_h - guide_state["skListH"]) <= 70, (guide_state["skListH"], loaded_list_h)
                    await page.evaluate("""async (rows) => {
                      const res = await import('/static/app/store.js');
                      res.tailState.results.items = rows;
                      (await import('/static/app/tail_results.js')).renderTailResults(rows);
                    }""", tail_quotes)
                    await page.screenshot(path=str(output / "ui10-tail-options-1440.png"))

                    # History lazy-load fixed container: next history item must not shift after async fill
                    tail_state["show_jobs"] = True
                    tail_state["job_delay_ms"] = 800
                    tail_state["jobs_delay_ms"] = 800
                    await page.evaluate("import('/static/app/tail_jobs.js').then(m => m.setTailResultView('history'))")
                    await page.wait_for_selector("#tailHistoryPanel .tail-history-panel-skeleton", state="attached", timeout=8000)
                    sk_head_h = await page.locator("#tailHistoryPanel .tail-history-head").evaluate("el => el.getBoundingClientRect().height")
                    assert not await page.locator("#tailScheduleSettings").is_visible(), "schedule settings must hide in history view"
                    await page.wait_for_selector(".tail-history-job", state="attached", timeout=8000)
                    loaded_head_h = await page.locator("#tailHistoryPanel .tail-history-head").evaluate("el => el.getBoundingClientRect().height")
                    tail_state["jobs_delay_ms"] = 0
                    assert abs(sk_head_h - loaded_head_h) <= 1.5, (sk_head_h, loaded_head_h)
                    assert "展开查看" not in await page.locator("#tailHistoryPanel").inner_text()
                    await page.wait_for_function("document.querySelectorAll('.tail-history-panel-skeleton').length === 0", timeout=8000)
                    await page.evaluate("""() => {
                      const groups = [...document.querySelectorAll('details.tail-history-job')];
                      const first = groups.find(g => g.dataset.jobId === 'hist-job-1') || groups[0];
                      window.__lazyFirst = first;
                      first.dataset.loaded = '';
                      first.open = false;
                      const sentinel = document.createElement('div');
                      sentinel.id = 'lazyAfterSentinel';
                      first.insertAdjacentElement('afterend', sentinel);
                      first.open = true;
                    }""")
                    await page.wait_for_selector("#lazyAfterSentinel", state="attached")
                    await page.wait_for_function(
                        "window.__lazyFirst.querySelector('.tail-history-job-results .tail-lazy-skeleton') !== null",
                        timeout=8000,
                    )
                    lazy_loading = await page.evaluate("""() => {
                      const first = window.__lazyFirst;
                      const sentinel = document.getElementById('lazyAfterSentinel');
                      const box = first.querySelector('.tail-history-job-results');
                      return {h: box.getBoundingClientRect().height,
                              relTop: sentinel.getBoundingClientRect().top - first.getBoundingClientRect().top};
                    }""")
                    await page.wait_for_function(
                        "window.__lazyFirst.querySelector('.tail-history-job-results .tail-option-card') !== null",
                        timeout=8000,
                    )
                    lazy_loaded = await page.evaluate("""() => {
                      const first = window.__lazyFirst;
                      const sentinel = document.getElementById('lazyAfterSentinel');
                      const box = first.querySelector('.tail-history-job-results');
                      const summary = first.querySelector('summary');
                      return {h: box.getBoundingClientRect().height,
                              relTop: sentinel.getBoundingClientRect().top - first.getBoundingClientRect().top,
                              arrow: getComputedStyle(summary, '::after').content};
                    }""")
                    lazy_metrics = {"loadingH": lazy_loading["h"], "loadedH": lazy_loaded["h"],
                                    "shiftAfter": lazy_loaded["relTop"] - lazy_loading["relTop"],
                                    "arrow": lazy_loaded["arrow"]}
                    assert abs(lazy_metrics["loadingH"] - lazy_metrics["loadedH"]) <= 1.5, lazy_metrics
                    assert abs(lazy_metrics["shiftAfter"]) <= 1, lazy_metrics
                    assert "›" in lazy_metrics["arrow"], lazy_metrics
                    tail_state["job_delay_ms"] = 0
                    tail_state["show_jobs"] = False
                    await page.evaluate("import('/static/app/tail_jobs.js').then(m => m.setTailResultView('current'))")
                    assert await page.locator("#tailScheduleSettings").is_visible()

                    # ---- Mobile 390 / 320: target hit green row, scope-warn single line, zero overflow ----
                    await goto_tab(page, "tasks")
                    for width in (390, 320):
                        await page.set_viewport_size({"width": width, "height": 844})
                        await page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                        mob = await page.evaluate("""() => {
                          const hitRow = document.querySelector('#taskTableBody tr.target-hit-row');
                          const scope = document.querySelector('.price-change-pill.scope-warn');
                          const sr = scope ? scope.getBoundingClientRect() : {height: 0};
                          return {
                            overflow: document.documentElement.scrollWidth > innerWidth + 1,
                            hitBg: hitRow ? getComputedStyle(hitRow).backgroundColor : null,
                            scopeH: sr.height,
                            scopeWhiteSpace: scope ? getComputedStyle(scope).whiteSpace : '',
                          };
                        }""")
                        assert not mob["overflow"], (width, mob)
                        assert mob["hitBg"] == "rgba(15, 118, 110, 0.08)", (width, mob)
                        assert mob["scopeWhiteSpace"] == "nowrap" and 0 < mob["scopeH"] < 32, (width, mob)
                        metrics["disabled_checked"] += await assert_disabled_ok(page, f"tasks-{width}")
                        if width == 390:
                            await page.screenshot(path=str(output / "ui10-tasks-390.png"), full_page=False)

                    # Narrow route form core extra stacks cleanly
                    await page.select_option("#workspaceTabSelect", "routes")
                    core_cols_mobile = await page.evaluate("getComputedStyle(document.querySelector('.route-core-extra')).gridTemplateColumns.split(' ').length")
                    assert core_cols_mobile == 1, core_cols_mobile

                    # Mobile drawer axis text must not overflow its 24px slot or overlap table
                    await page.select_option("#workspaceTabSelect", "tasks")
                    await page.evaluate(
                        "import('/static/app/dashboard.js').then(m => m.showTaskDetail(" + json.dumps(k_hit) + ", 'ctrip'))"
                    )
                    await page.wait_for_selector("#drawerHistoryBody svg.history-chart", state="attached", timeout=8000)
                    axis_fit = await page.evaluate("""() => {
                      const axis = document.querySelector('#drawerHistoryBody .history-chart-axis');
                      const wrap = document.querySelector('#drawerHistoryBody .history-table-wrap');
                      const ar = axis.getBoundingClientRect();
                      const maxH = Math.max(...[...axis.children].map(s => s.getBoundingClientRect().height));
                      return {maxH, axisH: ar.height, gapToTable: wrap.getBoundingClientRect().top - ar.bottom};
                    }""")
                    assert axis_fit["maxH"] <= axis_fit["axisH"] + 1 and axis_fit["gapToTable"] >= -0.5, axis_fit
                    axis_bounds = await page.evaluate("""() => {
                      const sec = document.querySelector('#drawerBody .detail-history-section').getBoundingClientRect();
                      const body = document.querySelector('.drawer-body').getBoundingClientRect();
                      const last = document.querySelector('#drawerHistoryBody .history-chart-axis > span:last-child').getBoundingClientRect();
                      return {secRight: sec.right, bodyRight: body.right, lastRight: last.right};
                    }""")
                    assert axis_bounds["secRight"] <= axis_bounds["bodyRight"] + 1 and axis_bounds["lastRight"] <= axis_bounds["secRight"], axis_bounds
                    await page.keyboard.press("Escape")
                    await page.wait_for_function("document.getElementById('taskDetailDrawer').hidden")

                    # ---- Fresh pages with delayed APIs: measure real skeleton -> content geometry ----
                    settings_load_state["delay_ms"] = 900
                    ps = await context.new_page()
                    ps_errors = []
                    ps.on("pageerror", lambda e: ps_errors.append(str(e)))
                    await ps.goto(f"{ORIGIN}/", wait_until="domcontentloaded")
                    await ps.wait_for_selector("#workspaceTab-settings", state="visible")
                    await ps.click("#workspaceTab-settings")
                    await ps.wait_for_selector(".master-key-skeleton", state="attached", timeout=5000)
                    before_set = await ps.evaluate("""() => {
                      const panel = document.getElementById('settingsPanel').getBoundingClientRect();
                      const mk = document.getElementById('masterKeyBlock').getBoundingClientRect();
                      const credCard = document.getElementById('credentialList').closest('.settings-card').getBoundingClientRect();
                      return {mkH: mk.height, mkRelTop: mk.top - panel.top, credRelTop: credCard.top - panel.top,
                              chips: document.querySelectorAll('.platform-chip-skeleton').length};
                    }""")
                    assert before_set["chips"] == 4, before_set
                    await ps.wait_for_function("document.querySelectorAll('.platform-chip-skeleton').length === 0 && document.querySelectorAll('#credentialList .credential-row').length > 0", timeout=8000)
                    after_set = await ps.evaluate("""() => {
                      const panel = document.getElementById('settingsPanel').getBoundingClientRect();
                      const mk = document.getElementById('masterKeyBlock').getBoundingClientRect();
                      const credCard = document.getElementById('credentialList').closest('.settings-card').getBoundingClientRect();
                      return {mkH: mk.height, mkRelTop: mk.top - panel.top, credRelTop: credCard.top - panel.top};
                    }""")
                    assert abs(before_set["mkH"] - after_set["mkH"]) <= 6, (before_set, after_set)
                    assert abs(before_set["mkRelTop"] - after_set["mkRelTop"]) <= 6, (before_set, after_set)
                    assert abs(before_set["credRelTop"] - after_set["credRelTop"]) <= 12, (before_set, after_set)
                    assert not ps_errors, ps_errors
                    await ps.evaluate("localStorage.setItem('activeWorkspaceTab', 'tasks')")
                    await ps.close()
                    settings_load_state["delay_ms"] = 0

                    profiles_load_state["delay_ms"] = 2200
                    dash_load_state["delay_ms"] = 700
                    pp = await context.new_page()
                    pp_errors = []
                    pp.on("pageerror", lambda e: pp_errors.append(str(e)))
                    await pp.goto(f"{ORIGIN}/", wait_until="domcontentloaded")
                    await pp.wait_for_selector("#monitorMetrics .metric-card", state="visible", timeout=5000)
                    assert await pp.evaluate("document.body.dataset.workspace") == "tasks"
                    sk_metric_h = await pp.locator("#monitorMetrics").evaluate("el => el.getBoundingClientRect().height")
                    await pp.wait_for_function(
                        "(document.querySelector('#monitorMetrics .metric-sub')?.textContent || '').includes('项已开 12h 自动')",
                        timeout=8000,
                    )
                    loaded_metric_h = await pp.locator("#monitorMetrics").evaluate("el => el.getBoundingClientRect().height")
                    assert sk_metric_h > 0 and loaded_metric_h > 0 and abs(sk_metric_h - loaded_metric_h) <= 2, (sk_metric_h, loaded_metric_h)
                    assert "项已开 12h 自动" in await pp.locator("#monitorMetrics .metric-card").first.inner_text()

                    await pp.wait_for_selector("#workspaceTab-profiles", state="visible")
                    await pp.click("#workspaceTab-profiles")
                    await pp.wait_for_selector(".profile-card-skeleton", state="visible", timeout=5000)
                    prof_before = await pp.evaluate("""() => ({
                      listH: document.getElementById('browserProfileList').getBoundingClientRect().height,
                      firstH: document.querySelector('.profile-card-skeleton').getBoundingClientRect().height,
                      count: document.querySelectorAll('.profile-card-skeleton').length,
                    })""")
                    assert prof_before["count"] == 2, prof_before
                    await pp.wait_for_function("document.querySelectorAll('.profile-card-skeleton').length === 0 && document.querySelectorAll('#browserProfileList .profile-card').length > 0", timeout=8000)
                    prof_after = await pp.evaluate("""() => ({
                      listH: document.getElementById('browserProfileList').getBoundingClientRect().height,
                      firstH: document.querySelector('#browserProfileList .profile-card').getBoundingClientRect().height,
                    })""")
                    assert abs(prof_before["firstH"] - prof_after["firstH"]) <= 30, (prof_before, prof_after)
                    assert not pp_errors, pp_errors
                    verified.add(7)
                    await pp.close()
                    profiles_load_state["delay_ms"] = 0
                    dash_load_state["delay_ms"] = 0

                    # ---- Global modal mutex invariant & zero errors ----
                    modal_guard = await page.evaluate("({max: window.__maxVisibleModals, samples: window.__modalOverflowSamples})")
                    assert modal_guard["max"] <= 1, modal_guard
                    assert not external_urls, external_urls
                    assert not errors, errors
                    expected_500_logs = [m for m in console_errors if "status of 500" in m]
                    unexpected_console = [m for m in console_errors if "status of 500" not in m]
                    assert len(expected_500_logs) == 1, expected_500_logs
                    assert not unexpected_console, unexpected_console
                    # Only expected local POSTs occurred; dirty/cancelled operations never sent requests
                    post_paths = [p[1] for p in posts]
                    allowed_posts = {
                        "/api/airchina/monitor-session/prepare",
                        "/api/settings/notifications/test",
                        "/api/settings/notifications",
                        "/api/settings/master-key",
                    }
                    assert set(post_paths) <= allowed_posts, post_paths
                    assert post_paths.count("/api/settings/notifications/test") == 1, post_paths
                    assert not any(p[0] == "DELETE" for p in posts), posts
                    metrics["modal_max"] = modal_guard["max"]
                    metrics["post_paths"] = post_paths
                    metrics["history_boxes"] = history_heights
                    metrics["lazy_box"] = lazy_metrics
                    await browser.close()

        assert verified == set(range(1, 11)), f"rules not fully verified: {set(range(1, 11)) - verified}"
        metrics["rules_checked"] = sorted(verified)
        (output / "ui10-metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"ok": True, **metrics}, ensure_ascii=False))
    finally:
        if prev_ui_token is not None:
            os.environ["FLIGHT_TRACKER_UI_TOKEN"] = prev_ui_token
        if prev_master_key is not None:
            os.environ["FLIGHT_TRACKER_MASTER_KEY"] = prev_master_key


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()
    asyncio.run(run(Path(args.output_dir).resolve()))

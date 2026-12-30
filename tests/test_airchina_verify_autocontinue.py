from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from experiments.airchina_query_gate import AirChinaQueryGate
from providers.airchina.page import HOME_URL, build_search_url
from tests.test_airchina_monitor_seams import make_dom_snapshot, make_notice_snapshot, write_ac_config
from web.web_ui import create_app


def cn_future_date(days: int = 25) -> str:
    today_cn = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    return (today_cn + timedelta(days=days)).isoformat()


class AutoFakePage:
    def __init__(self, world: dict):
        self.world = world
        self.url = "about:blank"
        self.current_route = None
        self.goto_calls: list[str] = []
        self._closed = False

    async def goto(self, url, **_kwargs):
        self.goto_calls.append(url)
        self.url = url
        return SimpleNamespace(status=200)

    async def evaluate(self, script):
        if "airchina_visible_oneway_v1" in script and self.current_route is not None:
            snapshot = make_dom_snapshot(self.current_route, price=self.world.get("price", 760.0))
            snapshot["url"] = self.url
            return snapshot
        return make_notice_snapshot(self.url)

    def locator(self, _selector):
        page = self

        class _Loc:
            async def inner_text(self, timeout=None):
                if page.world.get("challenge", False):
                    return "安全验证 请点击上图中的滑块"
                if page.world.get("blocked_text", False):
                    return "访问过于频繁 访问异常"
                return "选择航班"

        return _Loc()

    async def wait_for_timeout(self, ms):
        await asyncio.sleep(min(float(ms) / 1000.0, 0.02))

    def on(self, *_args, **_kwargs):
        return None

    def remove_listener(self, *_args, **_kwargs):
        return None

    def is_closed(self):
        return self._closed


class AutoFakeAutomation:
    def __init__(self, cfg, _creds, world):
        self.app_config = cfg
        self.world = world
        world.setdefault("automations", []).append(self)
        self._pages: dict[int, AutoFakePage] = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def _new_page(self, _provider):
        page = AutoFakePage(self.world)
        self.world.setdefault("pages", []).append(page)
        ctx = SimpleNamespace(owner=page)
        self._pages[id(ctx)] = page
        return page, ctx

    async def _close_context_quietly(self, context):
        page = self._pages.pop(id(context), None)
        if page is not None:
            page._closed = True

    async def _throttle(self, _provider):
        return None


class FakeFormEntry:
    def __init__(self, page, route, callback=None, progress=None, manual_handler=None):
        self.page = page
        self.route = route
        self.callback = callback
        self.progress = progress

    async def run(self, _timeout_ms):
        self.page.current_route = self.route
        if self.progress:
            self.progress("submitting_form")
        await self.page.goto(build_search_url(self.route))
        evidence = {
            "mode": "form", "reason": "test_submit", "stage": "result_page",
            "submit_attempted": True, "result_page_observed": True,
        }
        if self.callback:
            self.callback(evidence)
        return {"state": "query_submitted", "entry_evidence": evidence}


class AutoContinueAfterVerifyTests(unittest.TestCase):
    def _make_app(self, tmp_path: Path, routes):
        config_path = tmp_path / "config.json"
        write_ac_config(config_path, tmp_path, routes)
        app = create_app(str(config_path))
        app.state.service.auto_query_worker.start = lambda: True  # type: ignore[method-assign]
        service = app.state.service
        qs = service.query_service
        world: dict = {"challenge": True, "price": 760.0, "pages": []}
        qs.automation_factory = lambda cfg, creds: AutoFakeAutomation(cfg, creds, world)  # type: ignore[method-assign]
        qs.airchina_query_gate = lambda: AirChinaQueryGate(service.config.runtime_dir, min_interval=0)  # type: ignore[method-assign]
        return app, service, qs, world

    @staticmethod
    def _wait_done(qs, timeout: float = 15.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            summary = qs.summary_store.get()
            if not summary.get("running") and summary.get("finished_at"):
                time.sleep(0.1)
                return qs.summary_store.get()
            time.sleep(0.05)
        raise AssertionError("query did not finish in time")

    def test_probe_only_clears_after_human_verification_and_preserves_page(self) -> None:
        dep = cn_future_date(25)
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, service, qs, world = self._make_app(
                Path(tmp_dir), [
                    {"origin": "PEK", "destination": "SHA", "departure_date": dep, "providers": ["airchina"]},
                    {"origin": "PEK", "destination": "CAN", "departure_date": cn_future_date(26), "providers": ["airchina"]},
                ],
            )
            with patch("providers.airchina.FormEntry", FakeFormEntry), TestClient(app) as client:
                r_a, r_b = service.config.routes[0], service.config.routes[1]
                # Normal query hits real airchina.inspect -> classify_page sees challenge markers.
                r1 = client.post(f"/api/routes/{r_a.route_key}/run-once", params={"provider": "airchina"})
                self.assertEqual(200, r1.status_code)
                summary = self._wait_done(qs)
                entry_a = summary["route_error_details"][f"airchina::{r_a.route_key}"]
                self.assertEqual("verify", entry_a["error_kind"])
                self.assertEqual("verify_in_session", entry_a["recovery_mode"])
                self.assertEqual("waiting_user", qs.airchina_monitor_session_status()["state"])
                original_page, = world["pages"]
                self.assertFalse(original_page.is_closed())
                self.assertEqual([build_search_url(r_a)], original_page.goto_calls)
                self.assertTrue(qs.airchina_query_gate().status()["paused"])
                self.assertIsNone(service.repository.latest_snapshot("airchina", r_a.route_key))
                # Also add a non-verify error on B -> must NOT appear in pending verify keys.
                qs._record_route_error(
                    "airchina", r_b.route_key, "国航查询超时，可稍后重试",
                    error_kind="timeout", recovery_mode="retry_once",
                )

                prep = client.post("/api/airchina/monitor-session/prepare", json={"route_key": r_a.route_key})
                self.assertEqual(202, prep.status_code)
                self.assertFalse(prep.json()["started"])
                self.assertEqual([original_page], world["pages"])
                self.assertEqual([build_search_url(r_a)], original_page.goto_calls)
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    st = client.get("/api/airchina/monitor-session/status").json()
                    if st["state"] == "waiting_user" and not st["active"]:
                        break
                    time.sleep(0.05)
                self.assertEqual("waiting_user", st["state"], st)

                p1 = client.get("/api/airchina/monitor-session/verify-probe").json()
                self.assertFalse(p1["cleared"])
                self.assertEqual("needs_verification", p1.get("page_state"), p1)

                # Human passes slider in Chrome window: page becomes clean official page.
                world["challenge"] = False
                page = world["pages"][-1]
                page.url = build_search_url(r_a)
                page.current_route = r_a
                qs._airchina_verify_probe_ts = 0.0  # bypass 2s probe throttle for deterministic test step
                nav_before = len(page.goto_calls)
                p2 = client.get("/api/airchina/monitor-session/verify-probe").json()
                self.assertTrue(p2["cleared"], p2)
                self.assertEqual([r_a.route_key], p2["pending_route_keys"], "仅 verify_in_session 航线进入待恢复列表，timeout 航线不混入")
                self.assertEqual(nav_before, len(page.goto_calls), "只读探测绝不触发页面导航")
                self.assertFalse(page.is_closed(), "探测后监控窗口保持打开")

                # Verify continue path saves a real live snapshot via real inspect/parser/outcome/SQLite.
                cont = client.post(
                    "/api/airchina/monitor-session/continue",
                    json={"route_keys": p2["pending_route_keys"]},
                )
                self.assertEqual(200, cont.status_code)
                body = cont.json()
                self.assertTrue(body["started"])
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    st = client.get("/api/airchina/monitor-session/status").json()
                    if not st["active"]:
                        break
                    time.sleep(0.05)
                self.assertFalse(st["active"])
                self.assertEqual(nav_before, len(page.goto_calls), "已在目标结果页原地续读，continue 不应产生新导航")
                d = client.get("/api/dashboard").json()
                task_a = next(t for t in d["tasks"] if t["provider"] == "airchina" and t["route_key"] == r_a.route_key)
                self.assertIsNone(task_a["last_error"], task_a)
                self.assertEqual(760.0, float(task_a["latest_price"]))
                self.assertEqual("starting_fare", task_a["price_kind"])
                self.assertFalse(task_a["quote_terms"]["tax_included"])
                snap = service.repository.latest_snapshot("airchina", r_a.route_key)
                self.assertIsNotNone(snap)
                self.assertFalse(qs.airchina_query_gate().status()["paused"])
                # B's non-verify timeout error was not part of auto recovery and remains.
                self.assertIsNotNone(next(t for t in d["tasks"] if t["route_key"] == r_b.route_key)["last_error"])

    def test_batch_pauses_on_first_challenge_and_preserves_verified_route_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, service, qs, world = self._make_app(Path(tmp), [
                {"origin": "PEK", "destination": dest, "departure_date": cn_future_date(25),
                 "providers": ["airchina"]} for dest in ("SHA", "CAN")
            ])
            with patch("providers.airchina.FormEntry", FakeFormEntry), TestClient(app):
                first, second = service.config.routes
                result = asyncio.run(qs.run_once(provider_filter="airchina"))
                self.assertEqual(0, result["saved"])
                page, = world["pages"]
                self.assertEqual([build_search_url(first)], page.goto_calls)
                self.assertTrue(qs.airchina_query_gate().status()["paused"])
                self.assertEqual("waiting_user", qs.airchina_monitor_session_status()["state"])
                # A second ordinary query must not hijack the page.
                asyncio.run(qs.run_once(provider_filter="airchina"))
                self.assertEqual([page], world["pages"])
                self.assertEqual([build_search_url(first)], page.goto_calls)
                self.assertFalse(page.is_closed())
                world["challenge"] = False
                page.url = build_search_url(second)
                probe = qs.probe_airchina_monitor_verify_cleared()
                self.assertEqual([second.route_key, first.route_key], probe["pending_route_keys"])
                self.assertTrue(qs.airchina_query_gate().status()["paused"])
                self.assertEqual(0, service.repository.count_snapshots())

    def test_probe_inactive_states_and_throttle_and_deleted_routes(self) -> None:
        dep = cn_future_date(25)
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, service, qs, world = self._make_app(
                Path(tmp_dir),
                [{"origin": "PEK", "destination": "SHA", "departure_date": dep, "providers": ["airchina"]}],
            )
            with TestClient(app) as client:
                rk = service.config.routes[0].route_key
                # Monitor closed -> never probes lease.
                p_closed = client.get("/api/airchina/monitor-session/verify-probe").json()
                self.assertFalse(p_closed["cleared"])
                self.assertEqual([], world["pages"])

                # State ready + verify_in_session route error, but page on non-official URL.
                qs._record_route_error(
                    "airchina", rk, "国航安全验证未通过",
                    error_kind="verify", recovery_mode="verify_in_session",
                )
                qs._set_airchina_monitor_state("ready", "国航监控会话可用")
                # Open session via prepare path in waiting_user so pool has fake page.
                qs._set_airchina_monitor_state("closed", "closed")
                world["challenge"] = False
                with patch("providers.airchina.FormEntry", FakeFormEntry):
                    qs._open_airchina_monitor_session()
                    page = world["pages"][-1]
                    page.url = "https://example.com/other"
                    qs._airchina_verify_probe_ts = 0.0
                    leases_before = len(world["automations"])
                    p_non_official = client.get("/api/airchina/monitor-session/verify-probe").json()
                    self.assertFalse(p_non_official["cleared"])
                    self.assertEqual("not_official_page", p_non_official.get("page_state"))

                    # Cached response within 2s does not acquire another pool lease.
                    page.url = build_search_url(service.config.routes[0])
                    page.current_route = service.config.routes[0]
                    p_cached = client.get("/api/airchina/monitor-session/verify-probe").json()
                    self.assertFalse(p_cached["cleared"])
                    self.assertEqual(len(world["automations"]), leases_before)

                    # Active query flag blocks probe.
                    qs._set_airchina_monitor_active(True)
                    qs._airchina_verify_probe_ts = 0.0
                    p_busy = client.get("/api/airchina/monitor-session/verify-probe").json()
                    self.assertFalse(p_busy["cleared"])
                    qs._set_airchina_monitor_active(False)

                    # Deleted route's stale error key does not produce pending route.
                    details = dict(qs.summary_store.get()["route_error_details"])
                    details["airchina::STALE|KEY|x"] = {
                        "message": "旧错误", "error_kind": "verify",
                        "recovery_mode": "verify_in_session", "retry_after_seconds": 0,
                        "observed_at": datetime.now(timezone.utc).isoformat(),
                    }
                    qs.summary_store.update(route_error_details=details)
                    qs._airchina_verify_probe_ts = 0.0
                    p_stale = qs.probe_airchina_monitor_verify_cleared()
                    self.assertNotIn("STALE|KEY|x", p_stale["pending_route_keys"])
                    self.assertEqual([rk], p_stale["pending_route_keys"])

            service.close_airchina_monitor_session()

    def test_probe_rejects_stale_notice_login_and_disabled_platform(self) -> None:
        dep = cn_future_date(25)
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, service, qs, world = self._make_app(
                Path(tmp_dir), [
                    {"origin": "PEK", "destination": "SHA", "departure_date": dep, "providers": ["airchina"]},
                    {"origin": "PEK", "destination": "CAN", "departure_date": cn_future_date(26), "providers": ["airchina"]},
                ],
            )
            with TestClient(app) as client:
                r_a, r_b = service.config.routes[0], service.config.routes[1]
                # Seed pure verify on A and login on B -> auto candidates must ONLY include A.
                qs._record_route_error("airchina", r_a.route_key, "验证", error_kind="verify", recovery_mode="verify_in_session")
                qs._record_route_error("airchina", r_b.route_key, "登录失效", error_kind="login", recovery_mode="verify_in_session")

                qs._set_airchina_monitor_state("waiting_user", "等待验证")
                # Inject retained record on real pool via non-dispose lease
                page = None
                async def open_page(pool):
                    nonlocal page
                    cfg = qs.get_config()
                    from dataclasses import replace
                    cfg2 = replace(cfg, headless=False, browser_backend="chrome", browser_backend_fallbacks=[])
                    async with pool.lease(cfg2, cfg2.providers["airchina"], qs.automation_factory, mode="persistent") as lease:
                        page = lease.page
                        lease.keep = True
                        return True
                runner = qs._get_airchina_formal_session_runner()
                runner.run(open_page)
                page.url = build_search_url(r_a)

                # stale_results text
                orig_locator = page.locator
                page.locator = lambda _s: SimpleNamespace(inner_text=lambda timeout=None: asyncio.sleep(0, result="停留时间过长 价格已失效"))
                qs._airchina_verify_probe_ts = 0.0
                p_stale = client.get("/api/airchina/monitor-session/verify-probe").json()
                self.assertFalse(p_stale["cleared"])
                self.assertEqual("stale_results", p_stale.get("page_state"))

                # needs_notice_confirmation text
                page.locator = lambda _s: SimpleNamespace(inner_text=lambda timeout=None: asyncio.sleep(0, result="选择航班 我知道了"))
                qs._airchina_verify_probe_ts = 0.0
                p_notice = client.get("/api/airchina/monitor-session/verify-probe").json()
                self.assertFalse(p_notice["cleared"])
                self.assertEqual("needs_notice_confirmation", p_notice.get("page_state"))

                for content in ("", "请先登录 选择航班", "加载中…", "选择航班 请拖动滑块", "选择航班 人机验证"):
                    page.locator = lambda _s: SimpleNamespace(inner_text=lambda timeout=None: asyncio.sleep(0, result=content))
                    qs._airchina_verify_probe_ts = 0.0
                    self.assertFalse(qs.probe_airchina_monitor_verify_cleared()["cleared"])
                page.url = build_search_url(r_b)
                page.locator = orig_locator
                world["challenge"] = False
                qs._airchina_verify_probe_ts = 0.0
                self.assertFalse(qs.probe_airchina_monitor_verify_cleared()["cleared"])
                page.url = build_search_url(r_a)
                # Clean page -> only pure verify route A in pending keys (login B excluded), cleared True.
                page.locator = orig_locator
                world["challenge"] = False
                qs._airchina_verify_probe_ts = 0.0
                p_clean = client.get("/api/airchina/monitor-session/verify-probe").json()
                self.assertTrue(p_clean["cleared"], p_clean)
                self.assertEqual([r_a.route_key], p_clean["pending_route_keys"])

                # Disable airchina globally -> pending keys empty and cleared False (no /continue 400 loop).
                dis = client.post("/api/settings/platforms", json={"provider": "airchina", "enabled": False})
                self.assertEqual(200, dis.status_code)
                qs.refresh_config()
                service.refresh_config()
                qs._airchina_verify_probe_ts = 0.0
                p_disabled = client.get("/api/airchina/monitor-session/verify-probe").json()
                self.assertFalse(p_disabled["cleared"])
                self.assertEqual([], p_disabled["pending_route_keys"])

            service.close_airchina_monitor_session()

    def test_non_disposing_peek_survives_profile_revision_change_timeout_and_cancel(self) -> None:
        dep = cn_future_date(25)
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, service, qs, world = self._make_app(
                Path(tmp_dir),
                [{"origin": "PEK", "destination": "SHA", "departure_date": dep, "providers": ["airchina"]}],
            )
            with TestClient(app) as client:
                route = service.config.routes[0]
                qs._record_route_error("airchina", route.route_key, "验证", error_kind="verify", recovery_mode="verify_in_session")
                qs._open_airchina_monitor_session()
                self.assertEqual("waiting_user", qs.airchina_monitor_session_status()["state"])
                page = world["pages"][-1]
                world["challenge"] = False
                qs._airchina_verify_probe_ts = 0.0
                p0 = qs.probe_airchina_monitor_verify_cleared()
                self.assertTrue(p0["cleared"], p0)
                pages_count = len(world["pages"])

                # P1-2 Path B: global profile_state_revision changes (e.g. user changes ctrip profile pref).
                from browser.browser_session_manager import BrowserSessionManager
                BrowserSessionManager(service.config).set_chrome_profile_preference(
                    "ctrip", forced_profile=None, last_manual_opened_at=datetime.now(timezone.utc).isoformat(),
                )
                qs._airchina_verify_probe_ts = 0.0
                p1 = qs.probe_airchina_monitor_verify_cleared()
                self.assertTrue(p1["cleared"], p1)
                self.assertEqual(pages_count, len(world["pages"]), "profile_state_revision 变化不得让探测关闭并新开浏览器")
                self.assertFalse(page._closed, "探测不得关闭原用户页面")
                runner = qs._get_airchina_formal_session_runner()
                async def check_same(pool):
                    return pool._record["lease"].page is page
                same_obj = runner.run(check_same)
                self.assertTrue(same_obj, "保留的仍是同一个 page 对象")

                # P1-2 Path A: slow inner_text cancelled via task cancellation -> no disposal.
                async def cancel_during_peek(pool):
                    class SlowLoc:
                        async def inner_text(self, timeout=None):
                            await asyncio.sleep(10)
                            return ""
                    orig = page.locator
                    page.locator = lambda _s: SlowLoc()
                    try:
                        task = asyncio.create_task(pool.peek_page_text(timeout_ms=2000))
                        await asyncio.sleep(0.05)
                        task.cancel()
                        res = await task
                    finally:
                        page.locator = orig
                    return res

                res_cancel = runner.run(cancel_during_peek)
                self.assertFalse(res_cancel["available"])
                self.assertFalse(page._closed, "取消探测不得触发 _dispose 关闭窗口")

                # Read raises TimeoutError -> normal unavailable result, window untouched.
                class TimeoutLoc:
                    async def inner_text(self, timeout=None):
                        raise TimeoutError("simulated playwright timeout")
                orig_loc = page.locator
                page.locator = lambda _s: TimeoutLoc()
                try:
                    qs._airchina_verify_probe_ts = 0.0
                    p_to = qs.probe_airchina_monitor_verify_cleared()
                finally:
                    page.locator = orig_loc
                self.assertFalse(p_to["cleared"])
                self.assertEqual("unavailable", p_to.get("page_state"))
                self.assertFalse(page._closed)
                self.assertEqual(pages_count, len(world["pages"]))

                # Subsequent normal probe still works on same page.
                qs._airchina_verify_probe_ts = 0.0
                p_after = qs.probe_airchina_monitor_verify_cleared()
                self.assertTrue(p_after["cleared"])
                self.assertEqual(pages_count, len(world["pages"]))

            service.close_airchina_monitor_session()


if __name__ == "__main__":
    unittest.main()

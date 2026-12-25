from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from core.config_manager import ConfigManager
from core.data_storage import PriceRepository
from core.state_store import AppStateStore
from experiments.airchina_query_gate import AirChinaQueryGate
from experiments.experimental_browser_session import ExperimentalSessionRunner
from providers import airchina
from providers.airchina.page import HOME_URL, build_search_url
from providers.airchina.result_wait import wait_for_results
from scheduling.auto_worker import AutoQueryWorker
from services.query_service import QueryService
from services.run_summary import RunSummaryStore
from services.queries.airchina import (
    AIRCHINA_MONITOR_CONFLICT_ERROR,
    AIRCHINA_RATE_LIMIT_PAUSE_ERROR,
    airchina_error_detail,
)
from web.dashboard_builder import build_dashboard_payload, summarize_route_errors
from web.web_ui import create_app


def ac_date(days: int = 30) -> str:
    today_cn = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    return (today_cn + timedelta(days=days)).isoformat()


def cn_date_text(iso_date: str) -> str:
    return f"{int(iso_date[:4])}年{int(iso_date[5:7])}月{int(iso_date[8:10])}日"


def make_dom_snapshot(route, price: float = 800.0, *, extra_rows: list[dict] | None = None) -> dict:
    target = build_search_url(route)
    rows = extra_rows if extra_rows is not None else [
        {
            "flight_numbers": ["CA1501"],
            "between_text": "",
            "departure_airport": f"{route.origin.upper()} T3",
            "arrival_airport": f"{route.destination.upper()} T2",
            "departure_time": "08:30",
            "arrival_time": "10:45",
            "duration": "2h15m",
            "cabins": {
                "economy": {"price_text": f"¥{int(price)}起", "cell_text": f"¥{int(price)}起"},
                "superEconomy": {"price_text": None, "cell_text": "--"},
                "business": {"price_text": None, "cell_text": "--"},
                "first": {"price_text": None, "cell_text": "--"},
            },
        }
    ]
    return {
        "schema": "airchina_visible_oneway_v1",
        "verification_visible": False,
        "blocked_visible": False,
        "stale_visible": False,
        "loading_visible": False,
        "notice_confirmation_visible": False,
        "no_results_visible": False,
        "url": target,
        "header_count": 1,
        "trip_type": "单程",
        "route_text": f"出发({route.origin.upper()}) 到达({route.destination.upper()})",
        "date_text": cn_date_text(route.departure_date),
        "passengers_text": "1成人",
        "price_notice": "以下价格为每位成人旅客不含税票价",
        "cabin_headers": {
            "economy": "经济舱",
            "superEconomy": "超级经济舱",
            "business": "公务舱",
            "first": "头等舱",
        },
        "rows": rows,
    }


def make_notice_snapshot(url: str) -> dict:
    return {
        "url": url,
        "verification": False,
        "blocked": False,
        "stale": False,
        "dialog_count": 0,
        "dialogs": [],
    }


class FakeResultPage:
    def __init__(self, world: dict, *, url: str = "about:blank", body_text: str = "选择航班") -> None:
        self.world = world
        self.url = url
        self.body_text = body_text
        self.goto_calls: list[str] = []
        self._closed = False

    async def goto(self, url, **_kwargs):
        self.goto_calls.append(url)
        gate_event = self.world.get("goto_block_event")
        if gate_event is not None:
            while not gate_event.is_set():
                await asyncio.sleep(0.02)
        self.url = url
        if self.world.get("body_on_goto"):
            self.body_text = self.world["body_on_goto"]
        return SimpleNamespace(status=200)

    async def evaluate(self, script):
        if "airchina_visible_oneway_v1" in script:
            data = make_dom_snapshot(
                self.world["default_route"],
                price=self.world.get("price", 800.0),
            )
            data["url"] = self.url
            return data
        return make_notice_snapshot(self.url)

    def locator(self, _selector):
        page = self

        class _Loc:
            async def inner_text(self, timeout=None):
                return page.body_text

        return _Loc()

    async def wait_for_timeout(self, _ms):
        return None

    def on(self, *_args, **_kwargs):
        return None

    def remove_listener(self, *_args, **_kwargs):
        return None

    def is_closed(self):
        return self._closed


class FakeBrowserAutomation:
    def __init__(self, cfg, _creds, world: dict) -> None:
        self.app_config = cfg
        self.headless = bool(cfg.headless)
        self.world = world
        self.pages: list[FakeResultPage] = []
        self._context_pages: dict[int, FakeResultPage] = {}
        self.closed_contexts = 0
        self.exited = False
        world.setdefault("automations", []).append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        self.exited = True

    async def _new_page(self, _provider):
        page = FakeResultPage(self.world, body_text=self.world.get("initial_body_text", "选择航班"))
        self.pages.append(page)
        self.world.setdefault("pages", []).append(page)
        context = object()
        self._context_pages[id(context)] = page
        return page, context

    async def _close_context_quietly(self, context):
        self.closed_contexts += 1
        page = self._context_pages.pop(id(context), None)
        if page is not None:
            page._closed = True

    async def _throttle(self, _provider):
        return None


def write_ac_config(path: Path, tmp_dir: Path, routes: list[dict], *, ac_enabled: bool = True) -> None:
    runtime_dir = tmp_dir / "runtime"
    output_dir = tmp_dir / "output"
    payload = {
        "storage": {
            "runtime_dir": str(runtime_dir),
            "output_dir": str(output_dir),
            "database_path": str(runtime_dir / "prices.db"),
            "encrypted_credentials_path": str(runtime_dir / "credentials.enc.json"),
            "salt_file": str(runtime_dir / "master.salt"),
            "log_file": str(runtime_dir / "app.log"),
        },
        "defaults": {"locale": "zh-CN", "currency": "CNY", "headless": True},
        "scheduler": {"timezone": "Asia/Shanghai"},
        "providers": {
            "ctrip": {
                "enabled": True,
                "login_url": "https://example.test/login",
                "search_url_template": "https://example.test/{origin}-{destination}",
                "storage_state_file": str(runtime_dir / "ctrip_state.json"),
            },
            "airchina": {
                "enabled": ac_enabled,
                "login_url": HOME_URL,
                "search_url_template": "https://www.airchina.com.cn/flight/oneway",
                "storage_state_file": str(runtime_dir / "ac_state.json"),
                "timeout_ms": 5000,
                "min_delay_seconds": 0,
                "max_delay_seconds": 0,
            },
        },
        "routes": routes,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def route_payload(origin: str, dest: str, date_str: str, providers: list[str] | None = None) -> dict:
    return {
        "origin": origin,
        "destination": dest,
        "departure_date": date_str,
        "cabin": "economy",
        "passengers": 1,
        "providers": providers or ["airchina"],
        "auto_query_enabled": False,
    }


def make_query_service(tmp_dir: Path, routes_payload: list[dict]) -> tuple[QueryService, PriceRepository, object]:
    config_path = tmp_dir / "config.json"
    write_ac_config(config_path, tmp_dir, routes_payload)
    manager = ConfigManager(config_path=config_path)
    config = manager.load()
    repository = PriceRepository(config.database_path)
    repository.initialize()
    service = QueryService(
        config_manager=manager,
        repository=repository,
        run_lock=threading.Lock(),
        get_config=lambda: config,
        refresh_config=lambda: None,
    )
    fast_gate = AirChinaQueryGate(config.runtime_dir, min_interval=0)
    service.airchina_query_gate = lambda: fast_gate  # type: ignore[method-assign]
    return service, repository, config


class AirChinaInPlaceInspectTests(unittest.TestCase):
    def test_current_mode_on_target_page_real_inspect_no_goto_no_form_entry(self) -> None:
        from domain.models import RouteQuery
        real_route = RouteQuery("PEK", "SHA", ac_date(30), cabin="economy", transfer_policy="direct_only", providers=["airchina"])
        target = build_search_url(real_route)
        world = {"default_route": real_route, "price": 820.0}
        page = FakeResultPage(world, url=target, body_text="选择航班 直飞")

        class Runtime:
            async def throttle(self, _provider):
                return None

        provider_cfg = SimpleNamespace(timeout_ms=5000)
        with patch("providers.airchina.FormEntry", side_effect=AssertionError("FormEntry must not run")):
            report = asyncio.run(airchina.inspect(
                Runtime(), provider_cfg, real_route, page,
                entry_mode="current", auto_confirm_notices=True,
            ))
        self.assertEqual("reference_fares_observed", report["state"])
        self.assertEqual([], page.goto_calls, "已停留在目标结果页时必须原地读取，不得任何 goto")
        self.assertTrue(report["reference_preview"]["offers"])
        self.assertEqual("current", report["entry_mode"])
        self.assertIn("page_path", report)

    def test_current_mode_on_verification_page_keeps_page_and_returns_verify(self) -> None:
        from domain.models import RouteQuery
        real_route = RouteQuery("PEK", "SHA", ac_date(30), providers=["airchina"])
        target = build_search_url(real_route)
        world = {"default_route": real_route}
        page = FakeResultPage(world, url=target, body_text="安全验证 请拖动滑块")

        class Runtime:
            async def throttle(self, _provider):
                return None

        provider_cfg = SimpleNamespace(timeout_ms=5000)
        with patch("providers.airchina.FormEntry", side_effect=AssertionError("FormEntry must not run")):
            report = asyncio.run(airchina.inspect(
                Runtime(), provider_cfg, real_route, page,
                entry_mode="current", auto_confirm_notices=True,
            ))
        self.assertEqual("needs_verification", report["state"])
        self.assertEqual([], page.goto_calls, "当前页仍在验证时必须保留现场，不得 goto 冲掉验证页")
        detail = airchina_error_detail(report=report)
        self.assertEqual("verify", detail["error_kind"])
        self.assertEqual("verify_in_session", detail["recovery_mode"])

    def test_current_mode_clean_home_page_navigates_direct_target_not_home_form(self) -> None:
        from domain.models import RouteQuery
        real_route = RouteQuery("PEK", "SHA", ac_date(30), providers=["airchina"])
        target = build_search_url(real_route)
        world = {"default_route": real_route, "route_by_key": {}}
        page = FakeResultPage(world, url=HOME_URL, body_text="单程 机票查询")

        class Runtime:
            async def throttle(self, _provider):
                return None

        provider_cfg = SimpleNamespace(timeout_ms=5000)
        with patch("providers.airchina.FormEntry", side_effect=AssertionError("FormEntry must not run")):
            report = asyncio.run(airchina.inspect(
                Runtime(), provider_cfg, real_route, page,
                entry_mode="current", auto_confirm_notices=True,
            ))
        self.assertEqual("reference_fares_observed", report["state"])
        self.assertEqual([target], page.goto_calls, "非目标页但验证已清除时直达目标结果 URL，不跳 HOME_URL 重提表单")

    def test_full_continue_real_inspect_in_place_saves_sqlite_snapshot(self) -> None:
        from domain.models import RouteQuery
        with tempfile.TemporaryDirectory() as tmp_dir:
            svc, repo, config = make_query_service(
                Path(tmp_dir), [route_payload("PEK", "SHA", ac_date(30))],
            )
            route = config.routes[0]
            target = build_search_url(route)
            world = {"default_route": route, "route_by_key": {}, "price": 860.0, "initial_body_text": "选择航班"}
            svc.automation_factory = lambda cfg, creds: FakeBrowserAutomation(cfg, creds, world)
            try:
                opened = svc.prepare_airchina_monitor_session()
                self.assertTrue(opened["started"])
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if svc.airchina_monitor_session_status()["state"] == "waiting_user":
                        break
                    time.sleep(0.03)
                self.assertEqual("waiting_user", svc.airchina_monitor_session_status()["state"])
                self.assertEqual(1, len(world["pages"]))
                page = world["pages"][0]

                # 用户在窗口内完成验证后停留在目标结果页；continue 不得再 goto。
                page.url = target
                page.body_text = "选择航班"
                goto_before = list(page.goto_calls)
                summary = asyncio.run(svc.run_airchina_monitor_continue([route.route_key]))

                self.assertEqual(1, summary["saved"])
                self.assertEqual([], summary["errors"])
                self.assertEqual(goto_before, page.goto_calls, "用户在目标结果页过验证后 continue 不得触发任何新 goto")
                self.assertEqual([HOME_URL], page.goto_calls, "唯一一次 goto 只来自 prepare 打开首页")
                self.assertFalse(page.is_closed())
                rows = repo.fetch_snapshots(provider="airchina", route_key=route.route_key)
                self.assertEqual(1, len(rows))
                raw = json.loads(rows[0]["raw_payload"])
                self.assertEqual(860.0, rows[0]["price"])
                self.assertIs(False, raw["quote_terms"]["tax_included"])
                self.assertEqual("live", raw["query_policy"]["source"])
                self.assertEqual({}, summary["route_error_details"])
                self.assertEqual("ready", svc.airchina_monitor_session_status()["state"])
            finally:
                svc.close_airchina_monitor_session()

    def test_ordinary_query_does_not_hijack_or_close_waiting_user_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            svc, repo, config = make_query_service(
                Path(tmp_dir), [route_payload("PEK", "SHA", ac_date(30))],
            )
            route = config.routes[0]
            released: list[str] = []
            svc.airchina_session_release = lambda: released.append("release")
            svc._set_airchina_monitor_state("waiting_user", "请完成验证")
            svc._airchina_formal_pool_snapshot = lambda: {"state": "retained"}  # type: ignore[method-assign]
            mock_inspect = AsyncMock()
            try:
                with patch.object(QueryService, "inspect_airchina_experiment", mock_inspect):
                    result = asyncio.run(svc.run_once(provider_filter="airchina"))
                self.assertEqual(0, result["saved"])
                mock_inspect.assert_not_awaited()
                self.assertEqual([], released, "普通查询不得释放/杀人工验证窗口")
                self.assertEqual("waiting_user", svc.airchina_monitor_session_status()["state"])
                self.assertEqual({}, result["route_error_details"])
                self.assertIn(AIRCHINA_MONITOR_CONFLICT_ERROR, result["errors"])
                self.assertTrue(any(
                    item["route_key"] == route.route_key and item["error"] == AIRCHINA_MONITOR_CONFLICT_ERROR
                    for item in result["recent_failures"]
                ))
                self.assertIs(False, result["running"])
                self.assertEqual(0, repo.count_snapshots())
            finally:
                svc.close_airchina_monitor_session()


class RouteErrorDetailsAndRunSummaryTests(unittest.TestCase):
    def test_update_atomic_merge_and_restart_clears_route_error_details(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            state_store = AppStateStore(Path(tmp_dir) / "state.db")
            store = RunSummaryStore(state_store=state_store)
            entry = {
                "message": "国航安全验证未通过", "error_kind": "verify",
                "recovery_mode": "verify_in_session", "retry_after_seconds": 0,
                "observed_at": "2026-12-26T00:00:00Z",
            }
            snap = store.update(running=False, route_error_details={"airchina::rk1": entry}, errors=["line1"], saved=3)
            self.assertEqual(3, snap["saved"])
            self.assertIn("route_error_details", snap)
            snap["route_error_details"]["airchina::rk1"]["message"] = "mutated"
            self.assertEqual("国航安全验证未通过", store.get()["route_error_details"]["airchina::rk1"]["message"])

            persisted = state_store.get(RunSummaryStore.STATE_KEY)
            self.assertEqual({}, persisted["route_error_details"])
            restarted = RunSummaryStore(state_store=state_store)
            self.assertEqual({}, restarted.get()["route_error_details"])
            self.assertEqual([], restarted.get()["errors"])

    def test_partial_continue_keeps_other_route_error_in_details_errors_and_real_dashboard(self) -> None:
        routes_payload = [
            route_payload("PEK", "SHA", ac_date(30)),
            route_payload("PEK", "CAN", ac_date(35)),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            config_path = tmp_path / "config.json"
            write_ac_config(config_path, tmp_path, routes_payload)
            app = create_app(str(config_path))
            app.state.service.auto_query_worker.start = lambda: True  # type: ignore[method-assign]
            service = app.state.service
            qs = service.query_service
            qs.automation_factory = lambda cfg, creds: FakeBrowserAutomation(cfg, creds, {"initial_body_text": "选择航班"})  # type: ignore[method-assign]
            gate = AirChinaQueryGate(service.config.runtime_dir, min_interval=0)
            qs.airchina_query_gate = lambda: gate  # type: ignore[method-assign]

            state = {"fail_keys": set(), "price": 780.0, "rounds": 0, "cv": threading.Condition()}
            original_report = service.report

            def fake_report(*args, **kwargs):
                result = original_report(*args, **kwargs)
                with state["cv"]:
                    state["rounds"] += 1
                    state["cv"].notify_all()
                return result

            service.report = fake_report  # type: ignore[method-assign]

            async def fake_inspect(_route, **kwargs):
                kwargs["progress"]("reading_results")
                key = _route.route_key
                if key in state["fail_keys"]:
                    return {
                        "state": "needs_verification",
                        "message": "国航要求人工验证。",
                        "reference_preview": {"offers": []},
                    }
                from tests.test_airchina_formal_query import live_offer
                offer = live_offer(price=state["price"], departure_date=_route.departure_date)
                return {
                    "state": "reference_fares_observed",
                    "message": "ok",
                    "reference_preview": {"offers": [offer]},
                    "query_policy": {"source": "live"},
                }

            def wait_rounds(n: int) -> None:
                deadline = time.monotonic() + 8
                with state["cv"]:
                    while state["rounds"] < n and time.monotonic() < deadline:
                        state["cv"].wait(timeout=0.1)
                self.assertGreaterEqual(state["rounds"], n)

            with patch("providers.airchina.inspect", new=lambda _rt, _p, r, _pg, **kw: fake_inspect(r, **kw)):
                with TestClient(app) as client:
                    try:
                        r_a, r_b = service.config.routes[0], service.config.routes[1]
                        key_a, key_b = r_a.route_key, r_b.route_key
                        state["fail_keys"] = {key_a, key_b}
                        # Initial failures via monitor continue for both routes.
                        first = client.post("/api/airchina/monitor-session/continue", json={"route_keys": [key_a, key_b]})
                        self.assertEqual(200, first.status_code)
                        wait_rounds(1)
                        s0 = qs.summary_store.get()
                        self.assertEqual(2, len(s0["route_error_details"]))
                        b_entry_before = dict(s0["route_error_details"][f"airchina::{key_b}"])
                        self.assertEqual("verify", b_entry_before["error_kind"])

                        # Only continue A and make A succeed.
                        state["fail_keys"] = {key_b}
                        state["price"] = 690.0
                        cont_a = client.post("/api/airchina/monitor-session/continue", json={"route_keys": [key_a]})
                        self.assertEqual(200, cont_a.status_code)
                        wait_rounds(2)

                        s1 = qs.summary_store.get()
                        self.assertEqual({f"airchina::{key_b}"}, set(s1["route_error_details"]))
                        self.assertEqual(b_entry_before["message"], s1["route_error_details"][f"airchina::{key_b}"]["message"])
                        self.assertEqual(b_entry_before["error_kind"], s1["route_error_details"][f"airchina::{key_b}"]["error_kind"])
                        b_lines = [line for line in s1["errors"] if f"route={key_b} " in line]
                        a_lines = [line for line in s1["errors"] if f"route={key_a} " in line]
                        self.assertEqual(1, len(b_lines))
                        self.assertEqual(0, len(a_lines), "A 成功后不得残留 A 的 errors 行")
                        self.assertEqual(
                            s1["route_error_details"][f"airchina::{key_b}"]["message"],
                            summarize_route_errors(s1["errors"])[("airchina", key_b)],
                        )

                        payload = service.dashboard_payload()
                        tasks = {
                            (t["provider"], t["route_key"]): t
                            for t in payload["tasks"] if t["provider"] == "airchina"
                        }
                        task_a = tasks[("airchina", key_a)]
                        task_b = tasks[("airchina", key_b)]
                        self.assertIsNone(task_a["last_error"])
                        self.assertEqual(690.0, task_a["latest_price"])
                        self.assertIsNotNone(task_b["last_error"])
                        self.assertEqual("error", task_b["status"])
                        self.assertEqual(b_entry_before["message"], task_b["last_error"])
                        self.assertEqual("verify", task_b.get("error_kind"))
                        self.assertEqual("verify_in_session", task_b.get("recovery_mode"))
                        self.assertIsInstance(task_b.get("retry_after_seconds"), int)

                        # Also call real build_dashboard_payload directly on store summary.
                        direct = build_dashboard_payload(
                            config=service.config,
                            routes=service.list_routes(),
                            snapshots=service.repository.fetch_recent_snapshots_per_route(per_pair_limit=4),
                            report_paths={},
                            last_run_summary=s1,
                            auto_query_interval_hours=12,
                            auto_query_min_gap_minutes=10,
                        )
                        direct_b = next(t for t in direct["tasks"] if t["provider"] == "airchina" and t["route_key"] == key_b)
                        self.assertEqual(b_entry_before["message"], direct_b["last_error"])
                    finally:
                        service.close_airchina_monitor_session()

    def test_continue_invalid_or_disabled_routes_return_400_and_keep_prior_errors(self) -> None:
        routes_payload = [
            route_payload("PEK", "SHA", ac_date(30)),
            route_payload("SHA", "PEK", ac_date(32), providers=["ctrip"]),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            config_path = tmp_path / "config.json"
            write_ac_config(config_path, tmp_path, routes_payload)
            app = create_app(str(config_path))
            app.state.service.auto_query_worker.start = lambda: True  # type: ignore[method-assign]
            service = app.state.service
            qs = service.query_service
            qs.airchina_query_gate = lambda: AirChinaQueryGate(service.config.runtime_dir, min_interval=0)  # type: ignore[method-assign]
            with TestClient(app) as client:
                try:
                    rk1 = service.config.routes[0].route_key
                    rk_ctrip = service.config.routes[1].route_key
                    entry = {
                        "message": "国航安全验证未通过，需要人工在浏览器完成验证后重试",
                        "error_kind": "verify", "recovery_mode": "verify_in_session",
                        "retry_after_seconds": 0, "observed_at": service.repository.now_iso(),
                    }
                    qs._patch_summary(
                        route_error_details={f"airchina::{rk1}": entry},
                        errors=[f"provider=airchina route={rk1} failed: {entry['message']}"],
                    )
                    for bad_body in (
                        {},
                        {"route_keys": []},
                        {"route_keys": [rk1, "PEK|CAN|2099-01-01||economy|any|1"]},
                        {"route_keys": [rk_ctrip]},
                    ):
                        resp = client.post("/api/airchina/monitor-session/continue", json=bad_body)
                        self.assertEqual(400, resp.status_code, bad_body)
                        if bad_body != {} and bad_body.get("route_keys") != []:
                            self.assertEqual("部分航线已修改、删除或未启用国航，请刷新列表后重试", resp.json()["detail"])
                    s = qs.summary_store.get()
                    self.assertIn(f"airchina::{rk1}", s["route_error_details"])
                    self.assertFalse(s["running"])

                    # Disabled airchina provider -> 400 too.
                    d2_dir = Path(tmp_dir) / "d2"
                    d2_dir.mkdir(parents=True, exist_ok=True)
                    disabled_path = d2_dir / "config.json"
                    write_ac_config(disabled_path, d2_dir, [route_payload("PEK", "SHA", ac_date(30))], ac_enabled=False)
                    app2 = create_app(str(disabled_path))
                    app2.state.service.auto_query_worker.start = lambda: True  # type: ignore[method-assign]
                    with TestClient(app2) as client2:
                        rk_dis = app2.state.service.config.routes[0].route_key
                        resp_dis = client2.post("/api/airchina/monitor-session/continue", json={"route_keys": [rk_dis]})
                        self.assertEqual(400, resp_dis.status_code)
                finally:
                    service.close_airchina_monitor_session()

    def test_progress_updates_do_not_overwrite_concurrent_route_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            svc, _, config = make_query_service(
                Path(tmp_dir),
                [route_payload("PEK", "SHA", ac_date(30)), route_payload("PEK", "CAN", ac_date(31))],
            )
            r1, r2 = config.routes[0], config.routes[1]
            svc._record_route_error(
                "airchina", r2.route_key, "国航安全验证未通过，需要人工在浏览器完成验证后重试",
                error_kind="verify", recovery_mode="verify_in_session",
            )
            stop_writer = threading.Event()
            other_key = r2.route_key

            def writer():
                idx = 0
                while not stop_writer.is_set() and idx < 40:
                    idx += 1
                    svc._record_route_error("ctrip", other_key, f"并发错误 {idx}", error_kind="other", recovery_mode="retry_once")
                    time.sleep(0.002)

            async def fake_inspect(*_a, **kwargs):
                for _ in range(30):
                    kwargs["progress"]("reading_results")
                    await asyncio.sleep(0.001)
                return {
                    "state": "reference_fares_observed",
                    "reference_preview": {"offers": [{
                        "reference_fare": 500.0, "flight_no": "CA1", "departure_time": "08:00", "arrival_time": "10:00",
                        "cabin": "economy",
                    }]},
                    "query_policy": {"source": "live"},
                }

            thread = threading.Thread(target=writer)
            thread.start()
            try:
                with patch.object(QueryService, "inspect_airchina_experiment", side_effect=fake_inspect):
                    saved, _, _, _, _ = asyncio.run(svc._query_airchina_provider_routes(
                        config, [(r1, "airchina", config.providers["airchina"])], [],
                        total_targets=1,
                    ))
            finally:
                stop_writer.set()
                thread.join(timeout=3)
                svc.close_airchina_monitor_session()

            self.assertEqual(1, saved)
            details = svc.summary_store.get()["route_error_details"]
            self.assertIn(f"airchina::{other_key}", details)
            self.assertIn(f"ctrip::{other_key}", details)
            self.assertNotIn(f"airchina::{r1.route_key}", details)
            self.assertEqual("", svc.last_run_summary["current_stage"])


def make_web_app(tmp_dir: Path, routes_payload: list[dict]):
    config_path = tmp_dir / "config.json"
    write_ac_config(config_path, tmp_dir, routes_payload)
    app = create_app(str(config_path))
    app.state.service.auto_query_worker.start = lambda: True  # type: ignore[method-assign]
    return app


def install_fake_browser_and_inspect(service, world: dict) -> None:
    qs = service.query_service
    qs.automation_factory = lambda cfg, creds: FakeBrowserAutomation(cfg, creds, world)
    qs.airchina_query_gate = lambda: AirChinaQueryGate(service.config.runtime_dir, min_interval=0)  # type: ignore[method-assign]

    async def fake_inspect(_rt, _provider, route, page, **kwargs):
        world.setdefault("inspect_calls", []).append({
            "route_key": route.route_key,
            "entry_mode": kwargs.get("entry_mode"),
            "page": page,
        })
        ev = world.get("inspect_block_event")
        if ev is not None:
            if kwargs.get("progress") and world.get("block_stage"):
                kwargs["progress"](world["block_stage"])
            while not ev.is_set():
                await asyncio.sleep(0.02)
        if kwargs.get("progress"):
            kwargs["progress"]("reading_results")
        if not world.get("verified", True):
            if kwargs.get("access_callback"):
                kwargs["access_callback"]("needs_verification")
            return {
                "state": "needs_verification",
                "message": "国航要求人工验证。",
                "reference_preview": {"offers": []},
            }
        return {
            "state": "reference_fares_observed",
            "message": "ok",
            "reference_preview": {
                "offers": [{
                    "flight_no": "CA1501",
                    "marketing_airline": "CA",
                    "departure_date": route.departure_date,
                    "departure_time": "08:30",
                    "arrival_time": "10:45",
                    "departure_airport_text": f"{route.origin} T3",
                    "arrival_airport_text": f"{route.destination} T2",
                    "origin": route.origin,
                    "destination": route.destination,
                    "cabin": route.cabin,
                    "reference_fare": float(world.get("price", 800.0)),
                }]
            },
        }

    return patch("providers.airchina.inspect", new=fake_inspect)


class MonitorSessionStatusAndPoolTests(unittest.TestCase):
    @staticmethod
    def _wait_status(client, predicate, timeout: float = 6.0) -> dict:
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = client.get("/api/airchina/monitor-session/status").json()
            if predicate(last):
                return last
            time.sleep(0.03)
        raise AssertionError(f"status condition not met: {last}")

    def test_running_status_state_and_monotonic_run_seq_and_409_while_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app = make_web_app(Path(tmp_dir), [route_payload("PEK", "SHA", ac_date(30))])
            world = {"verified": True, "price": 810.0, "initial_body_text": "选择航班"}
            patcher = install_fake_browser_and_inspect(app.state.service, world)
            with patcher, TestClient(app) as client:
                service = app.state.service
                qs = service.query_service
                rounds = [0]
                cv = threading.Condition()
                orig_report = service.report

                def count_report(*a, **kw):
                    res = orig_report(*a, **kw)
                    with cv:
                        rounds[0] += 1
                        cv.notify_all()
                    return res

                service.report = count_report  # type: ignore[method-assign]

                def wait_round(n: int) -> None:
                    deadline = time.monotonic() + 8
                    with cv:
                        while rounds[0] < n and time.monotonic() < deadline:
                            cv.wait(timeout=0.1)
                    self.assertGreaterEqual(rounds[0], n)

                try:
                    client.post("/api/airchina/monitor-session/prepare", json={})
                    self._wait_status(client, lambda s: s["state"] == "waiting_user" and not s["active"])

                    block_ev = threading.Event()
                    world["inspect_block_event"] = block_ev
                    world["block_stage"] = "reading_results"
                    r1 = client.post("/api/airchina/monitor-session/continue", json={"route_keys": [qs.get_config().routes[0].route_key]})
                    self.assertEqual(200, r1.status_code)
                    seq1 = r1.json()["run_seq"]
                    self.assertGreater(seq1, 0)

                    for _ in range(3):
                        st = client.get("/api/airchina/monitor-session/status").json()
                        self.assertIs(True, st["active"])
                        self.assertEqual("running", st["state"])
                        self.assertEqual(seq1, st["run_seq"])
                        time.sleep(0.03)
                    st_running = self._wait_status(client, lambda s: s.get("message") == "国航：正在加载航班列表" and s["active"])
                    self.assertEqual("running", st_running["state"])

                    # Active 时重复 continue / prepare 均 409，detail 为含 正在运行 的中文。
                    dup_continue = client.post(
                        "/api/airchina/monitor-session/continue",
                        json={"route_keys": [qs.get_config().routes[0].route_key]},
                    )
                    self.assertEqual(409, dup_continue.status_code)
                    self.assertIn("正在运行", dup_continue.json()["detail"])
                    dup_prepare = client.post("/api/airchina/monitor-session/prepare", json={})
                    self.assertEqual(409, dup_prepare.status_code)

                    block_ev.set()
                    wait_round(1)
                    st_after = self._wait_status(client, lambda s: not s["active"])
                    self.assertNotEqual("running", st_after["state"])
                    self.assertEqual(seq1, st_after["run_seq"])

                    r2 = client.post(
                        "/api/airchina/monitor-session/continue",
                        json={"route_keys": [qs.get_config().routes[0].route_key]},
                    )
                    self.assertEqual(200, r2.status_code)
                    seq2 = r2.json()["run_seq"]
                    self.assertGreater(seq2, seq1)
                    wait_round(2)
                    st2 = self._wait_status(client, lambda s: not s["active"])
                    self.assertEqual(seq2, st2["run_seq"])
                finally:
                    service.close_airchina_monitor_session()

    def test_prepare_returns_202_immediately_without_waiting_for_slow_chrome_and_persistent_no_timer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app = make_web_app(Path(tmp_dir), [route_payload("PEK", "SHA", ac_date(30))])
            block_goto = threading.Event()
            world = {"verified": True, "goto_block_event": block_goto, "initial_body_text": "选择航班"}
            patcher = install_fake_browser_and_inspect(app.state.service, world)
            with patcher, TestClient(app) as client:
                service = app.state.service
                try:
                    t0 = time.monotonic()
                    resp = client.post("/api/airchina/monitor-session/prepare", json={})
                    elapsed = time.monotonic() - t0
                    self.assertEqual(202, resp.status_code)
                    self.assertLess(elapsed, 1.0, f"prepare 不得同步等待 Chrome 启动完成（耗时 {elapsed:.2f}s）")
                    self.assertTrue(resp.json()["started"])
                    self.assertEqual("preparing", resp.json()["state"])

                    second = client.post("/api/airchina/monitor-session/prepare", json={})
                    self.assertEqual(202, second.status_code)
                    self.assertFalse(second.json()["started"])
                    self.assertEqual("preparing", second.json()["state"])
                    mid = client.get("/api/airchina/monitor-session/status").json()
                    self.assertEqual("preparing", mid["state"])
                    self.assertFalse(mid["active"])

                    block_goto.set()
                    self._wait_status(client, lambda s: s["state"] == "waiting_user" and not s["active"])
                    runner = service.query_service._airchina_formal_session_runner

                    async def read_timer(pool):
                        return pool._timer

                    timer_value = runner.run(read_timer)
                    self.assertIsNone(timer_value, "persistent 会话不得设置 10/30 分钟自动 dispose 计时器")
                    self.assertEqual(1, len(world["automations"]))

                    # prepare 完成释放锁后再次幂等调用不新开浏览器。
                    again = client.post("/api/airchina/monitor-session/prepare", json={})
                    self.assertFalse(again.json()["started"])
                    self.assertEqual(1, len(world["automations"]))
                finally:
                    block_goto.set()
                    service.close_airchina_monitor_session()

    def test_shared_runner_injection_and_close_does_not_kill_shared_runner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            svc, _, config = make_query_service(
                Path(tmp_dir), [route_payload("PEK", "SHA", ac_date(30))],
            )
            world = {"initial_body_text": "选择航班"}
            svc.automation_factory = lambda cfg, creds: FakeBrowserAutomation(cfg, creds, world)
            shared_runner = ExperimentalSessionRunner()
            try:
                svc.set_airchina_shared_session_runner(shared_runner)
                self.assertIs(shared_runner, svc._get_airchina_formal_session_runner())
                opened = svc.prepare_airchina_monitor_session()
                self.assertTrue(opened["started"])
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and svc.airchina_monitor_session_status()["state"] != "waiting_user":
                    time.sleep(0.03)
                self.assertEqual("waiting_user", svc.airchina_monitor_session_status()["state"])
                self.assertEqual("retained", shared_runner.snapshot()["state"])

                svc.close_airchina_monitor_session()
                svc.close_airchina_session_resources()
                svc.close_airchina_monitor_session()
                self.assertFalse(getattr(shared_runner, "_closed"), "共享 runner 不得被 close 停掉实验侧 loop")
                self.assertTrue(shared_runner._loop.is_running())
                self.assertEqual("closed", shared_runner.run(lambda pool: pool.snapshot())["state"])
                self.assertEqual("closed", svc.airchina_monitor_session_status()["state"])

            finally:
                shared_runner.close()

        with tempfile.TemporaryDirectory() as tmp_dir:
            svc2, _, _ = make_query_service(Path(tmp_dir), [route_payload("PEK", "SHA", ac_date(30))])
            world2 = {"initial_body_text": "选择航班"}
            svc2.automation_factory = lambda cfg, creds: FakeBrowserAutomation(cfg, creds, world2)
            try:
                r_own = svc2._get_airchina_formal_session_runner()
                r_own.run(lambda pool: pool.snapshot())
                svc2.close_airchina_monitor_session()
                self.assertTrue(getattr(r_own, "_closed", False))
                r_next = svc2._get_airchina_formal_session_runner()
                self.assertIsNot(r_own, r_next)
            finally:
                svc2.close_airchina_monitor_session()

    def test_rate_limit_continue_does_not_open_browser_and_records_rate_limit_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            svc, _, config = make_query_service(
                Path(tmp_dir), [route_payload("PEK", "SHA", ac_date(30))],
            )
            world = {"initial_body_text": "选择航班", "inspect_calls": []}
            svc.automation_factory = lambda cfg, creds: FakeBrowserAutomation(cfg, creds, world)
            gate = AirChinaQueryGate(config.runtime_dir, min_interval=0)
            svc.airchina_query_gate = lambda: gate  # type: ignore[method-assign]
            try:
                svc._open_airchina_monitor_session()
                self.assertEqual("waiting_user", svc.airchina_monitor_session_status()["state"])
                automations_before = len(world.get("automations", []))
                gate.pause("rate_limited", retry_after=120)

                summary = asyncio.run(svc.run_airchina_monitor_continue([config.routes[0].route_key]))
                self.assertEqual(0, summary["saved"])
                self.assertEqual(0, len(world["inspect_calls"]), "限流冷却未结束不得运行 inspect")
                self.assertEqual(automations_before, len(world.get("automations", [])), "限流冷却未结束不得新开浏览器")
                rk = config.routes[0].route_key
                entry = summary["route_error_details"][f"airchina::{rk}"]
                self.assertEqual(AIRCHINA_RATE_LIMIT_PAUSE_ERROR, entry["message"])
                self.assertEqual("rate_limit", entry["error_kind"])
                self.assertEqual("rate_limit_wait", entry["recovery_mode"])
                self.assertIsInstance(entry["retry_after_seconds"], int)
                self.assertGreaterEqual(entry["retry_after_seconds"], 100)
                self.assertTrue(any(AIRCHINA_RATE_LIMIT_PAUSE_ERROR in e for e in summary["errors"]))
                self.assertEqual("", summary["current_stage"])
                st = svc.airchina_monitor_session_status()
                self.assertIs(False, st["active"])
                self.assertIn(st["state"], {"ready", "waiting_user"})
            finally:
                svc.close_airchina_monitor_session()

    def test_continue_non_rate_pause_when_resume_fails_skips_browser_with_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            svc, _, config = make_query_service(
                Path(tmp_dir), [route_payload("PEK", "SHA", ac_date(30))],
            )
            world = {"initial_body_text": "选择航班", "inspect_calls": []}
            svc.automation_factory = lambda cfg, creds: FakeBrowserAutomation(cfg, creds, world)
            gate = AirChinaQueryGate(config.runtime_dir, min_interval=0)
            svc.airchina_query_gate = lambda: gate  # type: ignore[method-assign]
            try:
                gate.pause("blocked")
                with patch.object(gate, "resume", side_effect=RuntimeError("gate busy")):
                    summary = asyncio.run(svc.run_airchina_monitor_continue([config.routes[0].route_key]))
                self.assertEqual(0, summary["saved"])
                self.assertEqual([], world["inspect_calls"], "gate 仍暂停时不得空跑浏览器 inspect")
                rk = config.routes[0].route_key
                entry = summary["route_error_details"][f"airchina::{rk}"]
                self.assertIn("国航自动查询已暂停", entry["message"])
                self.assertIn("访问受限", entry["message"])
                self.assertEqual("gate_paused", entry["error_kind"])
                st = svc.airchina_monitor_session_status()
                self.assertFalse(st["active"])
                self.assertNotEqual("running", st["state"])
            finally:
                svc.close_airchina_monitor_session()

    def test_preflight_gate_paused_or_invalid_route_never_touches_pool_or_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            svc, _, config = make_query_service(
                Path(tmp_dir), [route_payload("PEK", "SHA", ac_date(30))],
            )
            created: list = []
            released: list = []
            svc.airchina_session_release = lambda: released.append("release")

            def factory(cfg, creds):
                created.append(cfg)
                return FakeBrowserAutomation(cfg, creds, {})

            svc.automation_factory = factory
            gate = AirChinaQueryGate(config.runtime_dir, min_interval=0)
            svc.airchina_query_gate = lambda: gate  # type: ignore[method-assign]
            gate.pause("blocked")
            try:
                summary = asyncio.run(svc.run_once(provider_filter="airchina"))
                self.assertEqual(0, summary["saved"])
                self.assertEqual([], created, "gate 暂停时正式批不得打开浏览器池")
                self.assertEqual([], released, "gate 暂停时不得跨池 release 杀窗口")
                rk = config.routes[0].route_key
                entry = summary["route_error_details"][f"airchina::{rk}"]
                self.assertEqual("gate_paused", entry["error_kind"])
                self.assertIn("国航自动查询已暂停", entry["message"])
                self.assertIn("访问受限", entry["message"])

                gate.resume(confirmed=True)
                from domain.models import RouteQuery
                far_route = RouteQuery("PEK", "SHA", "2099-06-01", providers=["airchina"])
                errs: list[str] = []
                saved, _, _, _, _ = asyncio.run(svc._query_airchina_provider_routes(
                    config, [(far_route, "airchina", config.providers["airchina"])], errs,
                    total_targets=1,
                ))
                self.assertEqual(0, saved)
                self.assertTrue(errs)
                self.assertIn(f"airchina::{far_route.route_key}", svc.summary_store.get()["route_error_details"])
                self.assertEqual([], created, "365 天校验失败在 pool.lease 前失败，不得开关窗口")
                self.assertEqual([], released)
            finally:
                svc.close_airchina_monitor_session()


class ErrorClassificationGateAndWaitTests(unittest.TestCase):
    def test_error_kind_and_recovery_mapping_table(self) -> None:
        cases = [
            (
                {"state": "form_entry_unverified", "entry_evidence": {"reason": "airport_waiting_candidates_timeout"}},
                "airport", "retry_once", "机场",
            ),
            (
                {"state": "query_page_unverified", "reference_preview": {"reason": "result_wait_timeout", "offers": []},
                 "wait_evidence": {"reason": "result_wait_timeout", "last_observation": {"parser_reason": "page_reports_no_results"}}},
                "no_flights", "retry_once", "无可售航班",
            ),
            (
                {"state": "query_page_unverified", "reference_preview": {"offers": []},
                 "wait_evidence": {"reason": "result_wait_timeout", "last_observation": {"parser_reason": "no_supported_visible_offer", "filtered_offers": 5}}},
                "airline_mismatch", "retry_once", "筛选",
            ),
            (
                {"state": "needs_notice_confirmation", "message": "提示"},
                "notice", "verify_in_session", "提示",
            ),
            (
                {"state": "stale_results", "message": "过期"},
                "stale_page", "verify_in_session", "过期",
            ),
            (
                {"state": "needs_login", "message": "登录"},
                "login", "verify_in_session", "国航登录态失效",
            ),
            (
                {"state": "unexpected_page", "message": "跳转", "page_host": "passport.airchina.com.cn", "page_path": "/passport/login"},
                "login", "verify_in_session", "国航登录态失效",
            ),
            (
                {"state": "reference_fares_observed", "query_policy": {"source": "cache"}},
                "cache_rejected", "retry_once", "缓存",
            ),
            (
                {"state": "query_page_unverified", "reference_preview": {"reason": "no_supported_visible_offer", "offers": []}},
                "inconclusive", "retry_once", "不等于无票",
            ),
        ]
        for report, kind, recovery, snippet in cases:
            with self.subTest(report=report):
                detail = airchina_error_detail(report=report)
                self.assertEqual(kind, detail["error_kind"])
                self.assertEqual(recovery, detail["recovery_mode"])
                self.assertIn(snippet, detail["message"])
                self.assertIsInstance(detail["retry_after_seconds"], int)

        airport = airchina_error_detail(report=cases[0][0])
        self.assertNotIn("超时", airport["message"])
        no_flights = airchina_error_detail(report=cases[1][0])
        self.assertNotIn("查询超时", no_flights["message"])
        t_detail = airchina_error_detail(exc=TimeoutError())
        self.assertEqual(("timeout", "retry_once"), (t_detail["error_kind"], t_detail["recovery_mode"]))

    def test_real_gate_paused_reports_keep_pause_prefix_and_specific_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            cases = [
                ("blocked", None, "gate_paused", "verify_in_session", "访问受限"),
                ("interrupted", None, "gate_paused", "retry_once", "中断"),
                ("needs_verification", None, "verify", "verify_in_session", "验证"),
                ("rate_limited", 60, "rate_limit", "rate_limit_wait", "限流冷却中"),
            ]
            for idx, (reason, retry, kind, recovery, snippet) in enumerate(cases):
                with self.subTest(reason=reason):
                    gate = AirChinaQueryGate(Path(tmp_dir) / f"g{idx}", min_interval=0)
                    gate.pause(reason, retry_after=retry)
                    report = gate.paused_report(gate.status())
                    detail = airchina_error_detail(report=report)
                    self.assertIn("国航自动查询已暂停", detail["message"])
                    self.assertIn(snippet, detail["message"])
                    self.assertEqual(kind, detail["error_kind"])
                    self.assertEqual(recovery, detail["recovery_mode"])
                    if reason == "rate_limited":
                        self.assertGreater(detail["retry_after_seconds"], 0)

            gate = AirChinaQueryGate(Path(tmp_dir) / "resume_check", min_interval=0)
            gate.pause("needs_verification")
            resumed = gate.resume(confirmed=True)
            self.assertIs(False, resumed["paused"])
            self.assertIs(False, resumed["active"], "gate.resume 返回 active 必须为 False（先解锁再 status）")

    def test_result_wait_no_results_early_stop_and_preview_preserved_on_timeout(self) -> None:
        from domain.models import RouteQuery
        route = RouteQuery("PEK", "SHA", ac_date(30), providers=["airchina"])
        target = build_search_url(route)
        good = make_dom_snapshot(route, 800.0)

        async def run_wait(snapshots, **kw):
            items = list(snapshots)
            counter = {"i": 0}

            def next_snap(_script):
                idx = min(counter["i"], len(items) - 1)
                counter["i"] += 1
                return items[idx]

            page = SimpleNamespace(
                evaluate=AsyncMock(side_effect=next_snap),
                wait_for_timeout=AsyncMock(),
            )
            return await wait_for_results(page, route, expected_url=target, **kw)

        empty_snap = {**good, "no_results_visible": True, "rows": []}
        r_early = asyncio.run(run_wait([empty_snap, empty_snap], timeout_ms=5000, poll_ms=50))
        self.assertEqual("query_page_unverified", r_early["state"])
        self.assertEqual(2, r_early["wait_evidence"]["polls"])
        self.assertEqual("page_reports_no_results", r_early["reference_preview"]["reason"])
        self.assertEqual([], r_early["reference_preview"]["offers"])

        r_recover = asyncio.run(run_wait([empty_snap, good, good], timeout_ms=5000, poll_ms=50))
        self.assertEqual("reference_fares_observed", r_recover["state"])
        self.assertEqual(3, r_recover["wait_evidence"]["polls"])

        bad_rows = {**good, "rows": []}
        r_budget = asyncio.run(run_wait([bad_rows, bad_rows], timeout_ms=200, poll_ms=50))
        self.assertEqual("query_page_unverified", r_budget["state"])
        self.assertIn(r_budget["wait_evidence"]["reason"], {"result_wait_budget", "result_wait_timeout"})
        self.assertEqual("no_supported_visible_offer", r_budget["reference_preview"]["reason"])
        self.assertEqual([], r_budget["reference_preview"]["offers"])

    def test_inspect_sanitized_page_path_supports_login_redirect_detection(self) -> None:
        from domain.models import RouteQuery
        route = RouteQuery("PEK", "SHA", ac_date(30), providers=["airchina"])
        world = {"default_route": route}
        page = FakeResultPage(world, url="https://passport.airchina.com.cn/passport/login?token=supersecret123", body_text="跳转")
        page.url = "https://passport.airchina.com.cn/passport/login?token=supersecret123"

        class Runtime:
            async def throttle(self, _provider):
                return None

        report = asyncio.run(airchina.inspect(
            Runtime(), SimpleNamespace(timeout_ms=5000), route, page,
            entry_mode="current", auto_confirm_notices=False,
        ))
        self.assertEqual("/passport/login", report["page_path"])
        self.assertEqual("passport.airchina.com.cn", report["page_host"])
        self.assertNotIn("supersecret123", json.dumps(report, ensure_ascii=False))
        detail = airchina_error_detail(report=report)
        self.assertEqual("login", detail["error_kind"])
        self.assertEqual("verify_in_session", detail["recovery_mode"])


class RunOncePreflightCancelRouteDateAndAutoWorkerTests(unittest.TestCase):
    def test_run_once_zero_target_and_partial_skip_and_chinese_404_409_and_cancel(self) -> None:
        yesterday = (date.today() - timedelta(days=5)).isoformat()
        routes_payload = [
            route_payload("PEK", "SHA", yesterday, providers=["ctrip"]),
            route_payload("PEK", "CAN", yesterday, providers=["ctrip"]),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            app = make_web_app(Path(tmp_dir), routes_payload)
            with TestClient(app) as client:
                service = app.state.service
                resp = client.post("/api/run-once")
                self.assertEqual(200, resp.status_code)
                data = resp.json()
                self.assertIs(False, data["running"])
                self.assertIs(False, data["started"])
                self.assertEqual([], data["errors"])
                self.assertEqual("没有可查询的目标：航线已过期或平台已停用", data["message"])
                self.assertGreaterEqual(data["skipped_count"], 1)
                direct = asyncio.run(service.query_service.run_once())
                self.assertIs(False, direct["running"])

                missing = client.post("/api/routes/NO_SUCH_KEY/run-once")
                self.assertEqual(404, missing.status_code)
                self.assertIn("未找到", missing.json()["detail"])

                lease = service.try_claim_background_query("run_once")
                self.assertIsNotNone(lease)
                try:
                    busy = client.post("/api/run-once")
                    self.assertEqual(409, busy.status_code)
                    self.assertTrue("正在运行" in busy.json()["detail"] or "正在等待" in busy.json()["detail"])
                finally:
                    lease.release()

                # 实验/原始持锁时取消返回 cancelling False + message；空闲时兼容旧精确字典。
                self.assertEqual({"cancelling": False}, client.post("/api/run-once/cancel").json())
                coord = service.query_service.coordinator
                self.assertTrue(coord.acquire(blocking=False))
                try:
                    cancel = client.post("/api/run-once/cancel")
                    self.assertEqual(200, cancel.status_code)
                    self.assertIs(False, cancel.json()["cancelling"])
                    self.assertIn("当前运行的是国航实验/验证会话", cancel.json()["message"])
                    self.assertFalse(service.query_service._cancel_event.is_set())
                finally:
                    coord.release()

        # Partial skip on non-expired run: skipped_count surfaced and summary keys present.
        with tempfile.TemporaryDirectory() as tmp_dir:
            routes2 = [
                route_payload("PEK", "SHA", yesterday, providers=["ctrip"]),
                route_payload("SHA", "PEK", ac_date(25), providers=["ctrip"]),
            ]
            app2 = make_web_app(Path(tmp_dir), routes2)
            with TestClient(app2) as client:
                service = app2.state.service
                qs = service.query_service

                class FakeCtripAutomation:
                    def __init__(self, *_a):
                        pass

                    async def __aenter__(self):
                        return self

                    async def __aexit__(self, *_a):
                        return None

                    async def query_provider(self, provider_name, _route):
                        return SimpleNamespace(
                            provider=provider_name, price=500.0, currency="CNY",
                            observed_at="2026-12-20T00:00:00Z", notes=[], raw_payload={},
                        )

                qs.automation_factory = FakeCtripAutomation
                orig_report = service.report
                done_ev = threading.Event()

                def once_report(*a, **kw):
                    r = orig_report(*a, **kw)
                    done_ev.set()
                    return r

                service.report = once_report  # type: ignore[method-assign]
                resp = client.post("/api/run-once")
                self.assertEqual(200, resp.status_code)
                self.assertIs(True, resp.json()["running"])
                self.assertEqual(1, resp.json()["skipped_count"])
                self.assertTrue(done_ev.wait(timeout=6))
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and qs.summary_store.get().get("running"):
                    time.sleep(0.03)
                s = qs.summary_store.get()
                self.assertEqual(1, s["skipped_count"])
                self.assertIn("跳过 1", s["skipped_summary"])

    def test_route_service_airchina_365_day_validation_with_dynamic_dates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            app = make_web_app(tmp_path, [])
            with TestClient(app) as client:
                ok = client.post("/api/routes", json={
                    "origin": "PEK", "destination": "SHA", "departure_date": ac_date(20),
                    "providers": ["airchina"],
                })
                self.assertEqual(200, ok.status_code)
                too_far = client.post("/api/routes", json={
                    "origin": "PEK", "destination": "CAN", "departure_date": ac_date(366),
                    "providers": ["airchina"],
                })
                self.assertEqual(400, too_far.status_code)
                self.assertIn("国航", too_far.json()["detail"])
                self.assertIn("365", too_far.json()["detail"])

                mixed_far = client.post("/api/routes", json={
                    "origin": "SHA", "destination": "SZX", "departure_date": ac_date(400),
                    "providers": ["ctrip", "airchina"],
                })
                self.assertEqual(400, mixed_far.status_code)
                self.assertIn("365", mixed_far.json()["detail"])

                ctrip_only_far = client.post("/api/routes", json={
                    "origin": "SHA", "destination": "PEK", "departure_date": "2099-06-01",
                    "providers": ["ctrip"],
                })
                self.assertEqual(200, ctrip_only_far.status_code)

                past_ac = client.post("/api/routes", json={
                    "origin": "CAN", "destination": "PEK",
                    "departure_date": (date.today() - timedelta(days=1)).isoformat(),
                    "providers": ["airchina"],
                })
                self.assertEqual(400, past_ac.status_code)

    def test_auto_worker_skips_paused_airchina_gate_and_uses_short_retry_on_verify_failure(self) -> None:
        rk_base = {"origin": "PEK", "destination": "SHA", "departure_date": ac_date(20), "providers": ["airchina"]}
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            cfg_path = tmp_path / "config.json"
            write_ac_config(cfg_path, tmp_path, [rk_base])
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            raw["routes"][0]["auto_query_enabled"] = True
            raw["routes"][0]["auto_query_next_run_at"] = "2020-01-01T00:00:00Z"
            cfg_path.write_text(json.dumps(raw), encoding="utf-8")

            from core.config_manager import ConfigManager
            from services.app_service import FlightPriceApplication

            app = FlightPriceApplication(ConfigManager(config_path=cfg_path))
            app.auto_query_worker = AutoQueryWorker(app, interval_hours=12, min_gap_minutes=10)
            gate = AirChinaQueryGate(app.config.runtime_dir, min_interval=0)
            gate.pause("rate_limited", retry_after=300)
            calls: list[str] = []
            try:
                with patch.object(app, "run_route_once_blocking", side_effect=lambda rk, *a, **kw: calls.append(rk) or {"running": False, "saved": 0, "errors": ["x"]}):
                    paused_res = app.auto_query_worker.process()
                    self.assertEqual([], calls, "gate 暂停时 auto worker 不得调用 run_route_once 空跑")
                    self.assertEqual("airchina_gate_paused", paused_res.get("skipped"))
                    app.refresh_config()
                    deferred_at = datetime.fromisoformat(
                        app.config.routes[0].auto_query_next_run_at.replace("Z", "+00:00")
                    )
                    deferred_min = (deferred_at - datetime.now(timezone.utc)).total_seconds() / 60.0
                    self.assertGreater(deferred_min, 20)
                    self.assertLess(deferred_min, 40)
                    self.assertIsNone(app.auto_query_worker._last_query_started_at)

                with gate.connection() as db:
                    db.execute("UPDATE control SET not_before=0 WHERE id=1")
                gate.resume(confirmed=True)
                raw["routes"][0]["auto_query_next_run_at"] = "2020-01-01T00:00:00Z"
                cfg_path.write_text(json.dumps(raw), encoding="utf-8")
                app.refresh_config()
                rk = app.config.routes[0].route_key
                verify_failure = {
                    "running": False, "saved": 0, "errors": ["verify failed"],
                    "route_error_details": {
                        f"airchina::{rk}": {
                            "message": "验证失败", "error_kind": "verify",
                            "recovery_mode": "verify_in_session", "retry_after_seconds": 0,
                            "observed_at": "2026-01-01T00:00:00Z",
                        }
                    },
                }
                with patch.object(app, "run_route_once_blocking", return_value=verify_failure):
                    app.auto_query_worker.process()
                app.refresh_config()
                next_at = datetime.fromisoformat(app.config.routes[0].auto_query_next_run_at.replace("Z", "+00:00"))
                delta_min = (next_at - datetime.now(timezone.utc)).total_seconds() / 60.0
                self.assertGreater(delta_min, 15, "国航验证失败不应直接推满 12 小时")
                self.assertLess(delta_min, 60, f"期望短重试（约 30 分钟），实际 {delta_min:.1f} 分钟")
            finally:
                app.close_airchina_monitor_session()

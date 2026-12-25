from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from experiments.airchina_query_gate import AirChinaQueryGate
from providers.airchina.page import HOME_URL
from web.dashboard_builder import summarize_route_errors
from web.web_ui import create_app


def write_config(path: Path, tmp_dir: Path, departure_date: str) -> None:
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
            "airchina": {
                "enabled": True,
                "login_url": HOME_URL,
                "search_url_template": "https://www.airchina.com.cn/flight/oneway",
                "storage_state_file": str(runtime_dir / "airchina_state.json"),
                "timeout_ms": 5000,
                "min_delay_seconds": 0,
                "max_delay_seconds": 0,
            }
        },
        "routes": [
            {
                "origin": "PEK",
                "destination": "SHA",
                "departure_date": departure_date,
                "cabin": "economy",
                "passengers": 1,
                "providers": ["airchina"],
                "auto_query_enabled": False,
            }
        ],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


class _FakeLocator:
    def __init__(self, page):
        self._page = page

    async def inner_text(self, timeout=None):
        return self._page.world["page_text"]


class _FakePage:
    def __init__(self, world):
        self.world = world
        self.url = "about:blank"
        self.goto_calls: list[str] = []
        self._closed = False

    async def goto(self, url, **_kwargs):
        self.url = url
        self.goto_calls.append(url)
        return type("Resp", (), {"status": 200})()

    def is_closed(self):
        return self._closed

    def on(self, *_args, **_kwargs):
        return None

    def remove_listener(self, *_args, **_kwargs):
        return None

    def locator(self, _selector):
        return _FakeLocator(self)


class _FakeAutomation:
    def __init__(self, cfg, _creds, world):
        self.cfg = cfg
        self.world = world
        self.headless = bool(cfg.headless)
        self.browser_backend = cfg.browser_backend
        self.page = None
        self.exited = False
        self.closed_contexts = 0
        self.world["automations"].append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        self.exited = True

    async def _new_page(self, _provider):
        page = _FakePage(self.world)
        self.page = page
        self.world["pages"].append(page)
        return page, object()

    async def _close_context_quietly(self, _context):
        self.closed_contexts += 1
        if self.page is not None:
            self.page._closed = True


class AirChinaRecoveryFlowTests(unittest.TestCase):
    def tearDown(self) -> None:
        os.environ.pop("FLIGHT_TRACKER_UI_TOKEN", None)

    def _setup_app(self, tmp_dir: str):
        tmp_path = Path(tmp_dir)
        departure_date = (date.today() + timedelta(days=45)).isoformat()
        config_path = tmp_path / "config.json"
        write_config(config_path, tmp_path, departure_date)
        app = create_app(str(config_path))
        service = app.state.service
        service.auto_query_worker.start = lambda: True  # type: ignore[method-assign]
        qs = service.query_service
        config = service.config
        fast_gate = AirChinaQueryGate(config.runtime_dir, min_interval=0)
        qs.airchina_query_gate = lambda: fast_gate  # type: ignore[method-assign]

        world = {
            "verified": False,
            "price": 800.0,
            "page_text": "安全验证 滑动滑块",
            "automations": [],
            "pages": [],
            "inspect_calls": [],
            "report_rounds": 0,
        }
        world["page_text"] = "选择航班"

        def factory(cfg, creds):
            return _FakeAutomation(cfg, creds, world)

        qs.automation_factory = factory

        async def fake_inspect(_runtime, _provider, route, page, **kwargs):
            world["inspect_calls"].append({
                "route_key": route.route_key,
                "page": page,
                "entry_mode": kwargs.get("entry_mode"),
            })
            progress = kwargs.get("progress")
            if progress:
                progress("filling_form")
            if not world["verified"]:
                if kwargs.get("access_callback"):
                    kwargs["access_callback"]("needs_verification")
                return {
                    "state": "needs_verification",
                    "message": "国航要求人工验证；未尝试破解、切换后端或重发查询。",
                    "reference_preview": {"status": "unverified", "offers": []},
                }
            if progress:
                progress("reading_results")
            offer = {
                "flight_no": "CA1501",
                "marketing_airline": "CA",
                "departure_date": route.departure_date,
                "departure_time": "08:30",
                "arrival_time": "10:45",
                "departure_airport_text": "PEK T3",
                "arrival_airport_text": "SHA T2",
                "origin": route.origin,
                "destination": route.destination,
                "cabin": route.cabin,
                "reference_fare": float(world["price"]),
            }
            return {
                "state": "reference_fares_observed",
                "message": "已读取稳定的航班舱位不含税起价。",
                "reference_preview": {"status": "reference_fares_observed", "offers": [offer]},
                "verification_cleared": True,
            }

        original_report = service.report
        report_cv = threading.Condition()

        def recording_report(*args, **kwargs):
            try:
                result = original_report(*args, **kwargs)
            except Exception:
                result = {}
            with report_cv:
                world["report_rounds"] += 1
                report_cv.notify_all()
            return result

        def wait_rounds(count: int, timeout: float = 10.0) -> None:
            deadline = time.monotonic() + timeout
            with report_cv:
                while world["report_rounds"] < count:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    report_cv.wait(timeout=min(0.1, max(0.0, remaining)))
            self.assertGreaterEqual(world["report_rounds"], count, f"后台查询未在 {timeout}s 内完成第 {count} 轮")

        service.report = recording_report  # type: ignore[method-assign]
        route_key = config.routes[0].route_key
        return app, service, qs, world, route_key, fast_gate, fake_inspect, wait_rounds

    @staticmethod
    def _wait_monitor_state(client, states: set[str], timeout: float = 6.0) -> dict:
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = client.get("/api/airchina/monitor-session/status").json()
            if last["state"] in states and not last["active"]:
                return last
            time.sleep(0.03)
        raise AssertionError(f"monitor session did not reach {states}: {last}")

    def test_status_prepare_verify_continue_twice_live_snapshots_and_session_reuse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, service, qs, world, route_key, gate, fake_inspect, wait_rounds = self._setup_app(tmp_dir)
            with patch("providers.airchina.inspect", new=fake_inspect):
                with TestClient(app) as client:
                    try:
                        status = client.get("/api/airchina/monitor-session/status")
                        self.assertEqual(200, status.status_code)
                        initial = status.json()
                        self.assertEqual({"state", "message", "active", "run_seq"}, set(initial))
                        self.assertEqual("closed", initial["state"])
                        self.assertEqual(0, initial["run_seq"])
                        self.assertIs(False, initial["active"])
                        self.assertIsInstance(initial["message"], str)

                        prep = client.post("/api/airchina/monitor-session/prepare", json={})
                        self.assertEqual(202, prep.status_code)
                        prep_body = prep.json()
                        self.assertEqual({"started", "state", "message", "active", "run_seq"}, set(prep_body))
                        self.assertIs(True, prep_body["started"])
                        self.assertEqual("preparing", prep_body["state"])
                        prep_again_now = client.post("/api/airchina/monitor-session/prepare", json={})
                        self.assertEqual(202, prep_again_now.status_code)
                        self.assertIs(False, prep_again_now.json()["started"])
                        self.assertEqual("preparing", prep_again_now.json()["state"])

                        waited = self._wait_monitor_state(client, {"waiting_user"})
                        self.assertEqual("waiting_user", waited["state"])
                        self.assertIs(False, waited["active"])
                        self.assertEqual(1, len(world["automations"]))
                        self.assertFalse(world["automations"][0].headless, "prepare 必须打开有头 Chrome")
                        self.assertEqual("chrome", world["automations"][0].browser_backend)
                        self.assertIn(HOME_URL, world["pages"][0].goto_calls)

                        prep_again = client.post(
                            "/api/airchina/monitor-session/prepare",
                            json={"route_key": route_key},
                        )
                        self.assertEqual(202, prep_again.status_code)
                        self.assertIs(False, prep_again.json()["started"])
                        self.assertEqual("waiting_user", prep_again.json()["state"])
                        self.assertEqual(1, len(world["automations"]), "幂等 prepare 不得关闭重开浏览器")
                        self.assertEqual(1, len(world["pages"]))

                        world["verified"] = True
                        world["page_text"] = "选择航班"
                        world["price"] = 800.0
                        cont = client.post(
                            "/api/airchina/monitor-session/continue",
                            json={"route_keys": [route_key]},
                        )
                        self.assertEqual(200, cont.status_code)
                        cont_body = cont.json()
                        self.assertIs(True, cont_body["started"])
                        self.assertEqual("已开始继续查询 1 条国航航线", cont_body["message"])
                        self.assertEqual([route_key], cont_body["route_keys"])
                        self.assertIsInstance(cont_body["run_seq"], int)
                        self.assertGreater(cont_body["run_seq"], initial["run_seq"])
                        wait_rounds(1)

                        summary = qs.summary_store.get()
                        self.assertIs(False, summary["running"])
                        self.assertEqual(1, summary["saved"])
                        self.assertEqual([], summary["errors"])
                        self.assertEqual("", summary["current_stage"])

                        rows = service.repository.fetch_snapshots(provider="airchina", route_key=route_key)
                        self.assertEqual(1, len(rows))
                        self.assertEqual(800.0, rows[0]["price"])
                        raw = json.loads(rows[0]["raw_payload"])
                        self.assertIs(False, raw["quote_terms"]["tax_included"])
                        self.assertEqual("per_person", raw["quote_terms"]["price_basis"])
                        self.assertEqual(1, raw["quote_terms"]["priced_passengers"])
                        self.assertEqual("starting_fare", raw["price_kind"])
                        self.assertEqual("live", raw["query_policy"]["source"])
                        self.assertNotEqual("cache", raw["query_policy"]["source"])
                        self.assertEqual("PEK", raw["flight_details"][0]["departure_airport"])
                        self.assertEqual("SHA", raw["flight_details"][0]["arrival_airport"])
                        observed = datetime.fromisoformat(rows[0]["observed_at"].replace("Z", "+00:00"))
                        self.assertEqual(datetime.now(timezone.utc).year, observed.year)

                        self.assertEqual(1, len(world["inspect_calls"]))
                        self.assertEqual("current", world["inspect_calls"][0]["entry_mode"])
                        self.assertIs(world["pages"][0], world["inspect_calls"][0]["page"])
                        self.assertEqual(1, len(world["automations"]), "continue 必须复用 prepare 的会话上下文，不冷启动新 Chrome")

                        ready_status = client.get("/api/airchina/monitor-session/status").json()
                        self.assertEqual("ready", ready_status["state"])
                        self.assertIs(False, ready_status["active"])

                        # 第二次继续：改价格后必须真实再查一次，不命中 gate 缓存。
                        world["price"] = 755.0
                        cont2 = client.post(
                            "/api/airchina/monitor-session/continue",
                            json={"route_keys": [route_key]},
                        )
                        self.assertEqual(200, cont2.status_code)
                        wait_rounds(2)

                        self.assertEqual(2, len(world["inspect_calls"]), "第二次必须实际调用 inspect，不得返回 gate 缓存")
                        self.assertIs(world["pages"][0], world["inspect_calls"][1]["page"])
                        self.assertEqual(1, len(world["automations"]))
                        rows2 = service.repository.fetch_snapshots(provider="airchina", route_key=route_key)
                        self.assertEqual(2, len(rows2))
                        summary2 = qs.summary_store.get()
                        self.assertEqual(1, summary2["saved"])
                        self.assertEqual("", summary2["current_stage"])
                        pair = summary2["saved_pairs"][0]
                        self.assertEqual("starting_fare", pair["price_kind"])
                        self.assertEqual("starting_fare", pair["prior_price_kind"])
                        self.assertIs(False, pair["quote_terms"]["tax_included"])
                        self.assertIs(False, pair["prior_quote_terms"]["tax_included"])
                        status2 = client.get("/api/airchina/monitor-session/status").json()
                        self.assertEqual("ready", status2["state"])
                        self.assertIs(False, status2["active"])
                    finally:
                        service.close_airchina_monitor_session()

    def test_continue_409_when_run_lock_busy_and_route_key_body_compat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, service, qs, world, route_key, _gate, fake_inspect, wait_rounds = self._setup_app(tmp_dir)
            with patch("providers.airchina.inspect", new=fake_inspect):
                with TestClient(app) as client:
                    try:
                        held = service.try_claim_background_query("test_lock_holder")
                        self.assertIsNotNone(held)
                        try:
                            conflict = client.post(
                                "/api/airchina/monitor-session/continue",
                                json={"route_keys": [route_key]},
                            )
                            self.assertEqual(409, conflict.status_code)
                            self.assertIn("detail", conflict.json())
                            self.assertTrue(conflict.json()["detail"])

                            prep_conflict = client.post("/api/airchina/monitor-session/prepare", json={})
                            self.assertEqual(409, prep_conflict.status_code)
                            self.assertIn("detail", prep_conflict.json())
                            self.assertEqual("closed", client.get("/api/airchina/monitor-session/status").json()["state"])
                        finally:
                            held.release()

                        bad = client.post("/api/airchina/monitor-session/continue", json={})
                        self.assertEqual(400, bad.status_code)

                        world["verified"] = True
                        ok = client.post(
                            "/api/airchina/monitor-session/continue",
                            json={"route_key": route_key},
                        )
                        self.assertEqual(200, ok.status_code)
                        self.assertEqual([route_key], ok.json()["route_keys"])
                        self.assertIn("1 条", ok.json()["message"])
                        wait_rounds(1)
                        self.assertEqual(1, service.repository.count_snapshots())
                    finally:
                        service.close_airchina_monitor_session()

    def test_verification_failure_during_continue_sets_waiting_user_then_recovers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, service, qs, world, route_key, _gate, fake_inspect, wait_rounds = self._setup_app(tmp_dir)
            with patch("providers.airchina.inspect", new=fake_inspect):
                with TestClient(app) as client:
                    try:
                        prep = client.post("/api/airchina/monitor-session/prepare")
                        self.assertEqual(202, prep.status_code)
                        self.assertEqual("preparing", prep.json()["state"])
                        self._wait_monitor_state(client, {"waiting_user"})

                        # 尚未通过验证直接点击继续 -> 拦截、窗口保留 waiting_user。
                        cont = client.post(
                            "/api/airchina/monitor-session/continue",
                            json={"route_keys": [route_key]},
                        )
                        self.assertEqual(200, cont.status_code)
                        wait_rounds(1)

                        summary = qs.summary_store.get()
                        self.assertEqual(0, summary["saved"])
                        self.assertEqual("", summary["current_stage"])
                        self.assertTrue(summary["errors"])
                        mapping = summarize_route_errors(summary["errors"])
                        self.assertIn(("airchina", route_key), mapping)
                        self.assertIn("国航安全验证", mapping[("airchina", route_key)])
                        self.assertTrue(summary["recent_failures"])
                        self.assertIn("国航安全验证", summary["recent_failures"][0]["error"])
                        detail_entry = summary["route_error_details"][f"airchina::{route_key}"]
                        self.assertEqual(
                            {"message", "error_kind", "recovery_mode", "retry_after_seconds", "observed_at"},
                            set(detail_entry),
                        )
                        self.assertEqual("verify", detail_entry["error_kind"])
                        self.assertEqual("verify_in_session", detail_entry["recovery_mode"])
                        self.assertEqual(0, service.repository.count_snapshots())

                        st = client.get("/api/airchina/monitor-session/status").json()
                        self.assertEqual("waiting_user", st["state"])
                        self.assertIs(False, st["active"])
                        self.assertFalse(world["pages"][0].is_closed(), "验证未过时窗口必须保留给用户继续过验证")
                        self.assertEqual(1, len(world["automations"]))

                        # 模拟人工完成验证后再次继续 -> 自动解除门禁暂停并落库。
                        world["verified"] = True
                        world["page_text"] = "选择航班"
                        cont2 = client.post(
                            "/api/airchina/monitor-session/continue",
                            json={"route_keys": [route_key]},
                        )
                        self.assertEqual(200, cont2.status_code)
                        wait_rounds(2)

                        summary2 = qs.summary_store.get()
                        self.assertEqual(1, summary2["saved"])
                        self.assertEqual([], summary2["errors"])
                        self.assertEqual("", summary2["current_stage"])
                        self.assertEqual(1, service.repository.count_snapshots())
                        st2 = client.get("/api/airchina/monitor-session/status").json()
                        self.assertEqual("ready", st2["state"])
                        self.assertIs(False, st2["active"])
                    finally:
                        service.close_airchina_monitor_session()

    def test_normal_run_once_airchina_uses_live_only_and_saves_formal_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, service, qs, world, route_key, gate, fake_inspect, wait_rounds = self._setup_app(tmp_dir)
            world["verified"] = True
            with patch("providers.airchina.inspect", new=fake_inspect):
                with TestClient(app) as client:
                    try:
                        resp = client.post("/api/run-once", params={"provider": "airchina"})
                        self.assertEqual(200, resp.status_code)
                        self.assertIs(True, resp.json()["running"])
                        wait_rounds(1)
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline:
                            summary = qs.summary_store.get()
                            if not summary.get("running") and summary.get("saved") == 1 and not service.is_query_busy():
                                break
                            time.sleep(0.05)
                        summary = qs.summary_store.get()
                        self.assertEqual(1, summary["saved"])
                        self.assertEqual([], summary["errors"])
                        self.assertEqual("", summary["current_stage"])
                        status = gate.status()
                        self.assertEqual(0, status["cache_hits"])
                        self.assertEqual(1, len(world["inspect_calls"]))
                        rows = service.repository.fetch_snapshots(provider="airchina", route_key=route_key)
                        self.assertEqual(1, len(rows))
                        raw = json.loads(rows[0]["raw_payload"])
                        self.assertEqual("live", raw["query_policy"]["source"])
                        self.assertEqual("form", world["inspect_calls"][0]["entry_mode"])
                    finally:
                        service.close_airchina_monitor_session()


if __name__ == "__main__":
    unittest.main()

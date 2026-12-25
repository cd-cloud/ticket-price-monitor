from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from core.config_manager import ConfigManager, RouteQuery
from core.data_storage import PriceSnapshot
from experiments.airchina_query_gate import AirChinaQueryGate, DEFAULT_RATE_LIMIT_RETRY_AFTER
from scheduling.auto_worker import AutoQueryWorker
from services.app_service import FlightPriceApplication
from services.queries.airchina import AIRCHINA_MONITOR_CONFLICT_ERROR
from web.web_ui import create_app

from tests.test_airchina_monitor_seams import (
    ac_date,
    make_query_service,
    route_payload,
    write_ac_config,
)


def live_ac_report(price: float = 780.0) -> dict:
    return {
        "state": "reference_fares_observed",
        "message": "ok",
        "reference_preview": {
            "offers": [{
                "flight_no": "CA1501",
                "marketing_airline": "CA",
                "departure_time": "08:30",
                "arrival_time": "10:45",
                "cabin": "economy",
                "reference_fare": price,
            }]
        },
        "query_policy": {"source": "live", "observed_at": datetime.now(timezone.utc).isoformat()},
    }


class GateRateLimitCooldownTests(unittest.TestCase):
    def test_pause_rate_limited_without_retry_after_sets_300s_default_and_never_shortens(self) -> None:
        self.assertEqual(300, DEFAULT_RATE_LIMIT_RETRY_AFTER)
        with tempfile.TemporaryDirectory() as tmp_dir:
            now = [1000.0]
            gate = AirChinaQueryGate(tmp_dir, min_interval=0, clock=lambda: now[0])
            gate.pause("rate_limited", retry_after=None)
            st = gate.status()
            self.assertTrue(st["paused"])
            self.assertEqual("rate_limited", st["pause_reason"])
            self.assertEqual(300, st["retry_after_seconds"])
            self.assertAlmostEqual(1300.0, float(st["not_before"]), places=3)

            gate.pause("rate_limited", retry_after=None)
            self.assertEqual(300, gate.status()["retry_after_seconds"])

            now[0] += 100.0
            gate.pause("rate_limited", retry_after=10)
            self.assertEqual(200, gate.status()["retry_after_seconds"], "10s 不得缩短已有 300s 冷却")

            gate.pause("rate_limited", retry_after=-5)
            self.assertEqual(200, gate.status()["retry_after_seconds"], "负 delay 钳到 0 后仍不缩短已有冷却")

            now[0] += 201.0
            self.assertEqual(0, gate.status()["retry_after_seconds"])
            self.assertFalse(gate.resume(confirmed=True)["paused"])

    def test_429_without_retry_after_not_silently_resumed_until_real_expiry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            svc, repo, config = make_query_service(Path(tmp_dir), [route_payload("PEK", "SHA", ac_date(30))])
            route = config.routes[0]
            now = [time.time()]
            gate = AirChinaQueryGate(config.runtime_dir, min_interval=0, clock=lambda: now[0])
            svc.airchina_query_gate = lambda: gate  # type: ignore[method-assign]
            svc.airchina_formal_session_pool = SimpleNamespace(snapshot=lambda: {"state": "retained"})
            calls: list[str] = []

            async def fake_inspect(route_arg, **kwargs):
                async def execute():
                    calls.append(route_arg.route_key)
                    return live_ac_report(760.0)

                return await gate.run(
                    f"r2-{route_arg.route_key}", execute,
                    cancel_event=threading.Event(), progress=lambda *_: None, cache_allowed=False,
                )

            svc.inspect_airchina_experiment = fake_inspect  # type: ignore[method-assign]
            gate.pause("rate_limited", retry_after=None)

            with patch.object(gate, "resume", wraps=gate.resume) as resume_spy:
                s1 = asyncio.run(svc._query_routes([route], provider_filter="airchina"))
                self.assertEqual([], calls)
                self.assertEqual(0, s1["saved"])
                self.assertTrue(gate.status()["paused"])
                self.assertFalse(resume_spy.called, "冷却未到期普通批不得 resume")
                entry = s1["route_error_details"][f"airchina::{route.route_key}"]
                self.assertEqual("rate_limit", entry["error_kind"])
                self.assertEqual("rate_limit_wait", entry["recovery_mode"])
                self.assertGreaterEqual(entry["retry_after_seconds"], 290)

                now[0] += 299.0
                s2 = asyncio.run(svc._query_routes([route], provider_filter="airchina"))
                self.assertEqual([], calls)
                self.assertEqual(0, s2["saved"])
                self.assertTrue(gate.status()["paused"])
                self.assertFalse(resume_spy.called)

                now[0] += 2.0
                s3 = asyncio.run(svc._query_routes([route], provider_filter="airchina"))
                self.assertTrue(resume_spy.called, "not_before 真实到期后普通批应自动安全恢复")
                self.assertEqual([route.route_key], calls)
                self.assertEqual(1, s3["saved"])
                self.assertFalse(gate.status()["paused"])
                self.assertIsNotNone(repo.latest_snapshot("airchina", route.route_key))

    def test_interrupted_pause_auto_resumed_but_verify_and_blocked_never_resumed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            svc, _, config = make_query_service(Path(tmp_dir), [route_payload("PEK", "SHA", ac_date(30))])
            route = config.routes[0]
            gate = AirChinaQueryGate(config.runtime_dir, min_interval=0)
            svc.airchina_query_gate = lambda: gate  # type: ignore[method-assign]
            svc.airchina_formal_session_pool = SimpleNamespace(snapshot=lambda: {"state": "retained"})
            calls: list[str] = []

            async def fake_inspect(route_arg, **kwargs):
                async def execute():
                    calls.append(route_arg.route_key)
                    return live_ac_report(700.0)

                return await gate.run(
                    f"r2-p-{route_arg.route_key}", execute,
                    cancel_event=threading.Event(), progress=lambda *_: None, cache_allowed=False,
                )

            svc.inspect_airchina_experiment = fake_inspect  # type: ignore[method-assign]

            gate.pause("interrupted")
            self.assertEqual("interrupted", gate.status()["pause_reason"])
            self.assertEqual(0, gate.status()["retry_after_seconds"])
            with patch.object(gate, "resume", wraps=gate.resume) as resume_spy:
                s_int = asyncio.run(svc._query_routes([route], provider_filter="airchina"))
                self.assertTrue(resume_spy.called, "interrupted 残留标记应允许普通批自动恢复")
                self.assertEqual([route.route_key], calls)
                self.assertEqual(1, s_int["saved"])
                self.assertFalse(gate.status()["paused"])

            calls.clear()
            for reason in ("needs_verification", "blocked"):
                with self.subTest(reason=reason):
                    gate.pause(reason)
                    with patch.object(gate, "resume", wraps=gate.resume) as resume_spy:
                        summary = asyncio.run(svc._query_routes([route], provider_filter="airchina"))
                        self.assertFalse(resume_spy.called, f"{reason} 绝不自动 resume")
                        self.assertEqual([], calls)
                        self.assertEqual(0, summary["saved"])
                        self.assertTrue(gate.status()["paused"])
                        self.assertEqual("verify_in_session", summary["route_error_details"][f"airchina::{route.route_key}"]["recovery_mode"])
                    with gate.connection() as db:
                        db.execute("UPDATE control SET paused=NULL, not_before=0 WHERE id=1")


class MonitorConflictAndErrorsLifecycleTests(unittest.TestCase):
    def test_monitor_conflict_never_touches_route_error_details_and_reports_non_route(self) -> None:
        routes_payload = [
            route_payload("PEK", "SHA", ac_date(30)),
            route_payload("PEK", "CAN", ac_date(31)),
        ]
        for conflict_mode in ("waiting_user", "preparing", "active"):
            with self.subTest(conflict_mode=conflict_mode), tempfile.TemporaryDirectory() as tmp_dir:
                svc, repo, config = make_query_service(Path(tmp_dir), routes_payload)
                r_a, r_b = config.routes
                svc.airchina_formal_session_pool = SimpleNamespace(snapshot=lambda: {"state": "retained"})
                svc._record_route_error(
                    "airchina", r_a.route_key, "国航安全验证未通过，需要人工在浏览器完成验证后重试",
                    error_kind="verify", recovery_mode="verify_in_session",
                )
                before_details = svc.summary_store.get()["route_error_details"]
                a_entry_before = dict(before_details[f"airchina::{r_a.route_key}"])

                if conflict_mode == "active":
                    svc._set_airchina_monitor_state("ready", "国航监控会话可用")
                    svc._airchina_monitor_query_active = True
                else:
                    svc._set_airchina_monitor_state(conflict_mode, "监控窗口状态")

                mock_inspect = AsyncMock(return_value=live_ac_report())
                try:
                    with patch.object(svc, "inspect_airchina_experiment", mock_inspect):
                        summary = asyncio.run(svc._query_routes(config.routes, provider_filter="airchina"))

                    mock_inspect.assert_not_called()
                    self.assertEqual(0, summary["saved"])
                    self.assertIs(False, summary["running"])
                    self.assertEqual("", summary["current_stage"])
                    self.assertEqual({f"airchina::{r_a.route_key}"}, set(summary["route_error_details"]))
                    self.assertEqual(a_entry_before, summary["route_error_details"][f"airchina::{r_a.route_key}"])
                    self.assertEqual("verify", summary["route_error_details"][f"airchina::{r_a.route_key}"]["error_kind"])
                    self.assertEqual(
                        "verify_in_session",
                        summary["route_error_details"][f"airchina::{r_a.route_key}"]["recovery_mode"],
                    )
                    self.assertIn(AIRCHINA_MONITOR_CONFLICT_ERROR, summary["errors"])
                    self.assertIn(
                        f"provider=airchina route={r_a.route_key} failed: {a_entry_before['message']}",
                        summary["errors"],
                    )
                    self.assertEqual(2, len(summary["recent_failures"]), "recent_failures 不得因 seed 合并翻倍")
                    self.assertEqual(
                        {r_a.route_key, r_b.route_key},
                        {item["route_key"] for item in summary["recent_failures"]},
                    )
                    for item in summary["recent_failures"]:
                        self.assertEqual({"provider", "route_key", "route_display", "error"}, set(item))
                        self.assertEqual(AIRCHINA_MONITOR_CONFLICT_ERROR, item["error"])
                    self.assertEqual(0, repo.count_snapshots())
                finally:
                    svc._airchina_monitor_query_active = False
                    svc._set_airchina_monitor_state("closed", "国航监控会话已关闭")
                    svc.close_airchina_monitor_session()

                svc.inspect_airchina_experiment = AsyncMock(return_value=live_ac_report(810.0))  # type: ignore[method-assign]
                recovered = asyncio.run(svc._query_routes(config.routes, provider_filter="airchina"))
                self.assertEqual(2, recovered["saved"])
                self.assertEqual({}, recovered["route_error_details"])
                self.assertEqual([], recovered["errors"], "冲突提示为当轮非 route 错误，下轮恢复后必须清空")

    def test_rate_limit_short_circuit_recent_failures_not_doubled_with_prior_failures(self) -> None:
        routes_payload = [
            route_payload("PEK", "SHA", ac_date(30), ["ctrip"]),
            route_payload("PEK", "CAN", ac_date(31), ["airchina"]),
            route_payload("SHA", "SZX", ac_date(32), ["airchina"]),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            svc, _, config = make_query_service(Path(tmp_dir), routes_payload)
            gate = AirChinaQueryGate(config.runtime_dir, min_interval=0)
            svc.airchina_query_gate = lambda: gate  # type: ignore[method-assign]
            gate.pause("rate_limited", retry_after=120)

            class FailingCtripAutomation:
                def __init__(self, *_a):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_a):
                    return None

                async def query_provider(self, *_a):
                    raise RuntimeError("ctrip simulated timeout")

            svc.automation_factory = FailingCtripAutomation  # type: ignore[method-assign]
            mock_inspect = AsyncMock()
            with patch.object(svc, "inspect_airchina_experiment", mock_inspect):
                summary = asyncio.run(svc._query_routes(config.routes, provider_filter=None))

            mock_inspect.assert_not_called()
            self.assertEqual(0, summary["saved"])
            self.assertEqual(3, summary["completed_targets"])
            self.assertEqual(3, summary["total_targets"])
            self.assertIs(False, summary["running"])
            self.assertEqual(3, len(summary["recent_failures"]))
            failures_by_provider = {}
            for item in summary["recent_failures"]:
                failures_by_provider.setdefault(item["provider"], []).append(item)
            self.assertEqual(1, len(failures_by_provider.get("ctrip", [])))
            self.assertEqual(2, len(failures_by_provider.get("airchina", [])))
            self.assertTrue(gate.status()["paused"])
            for route in config.routes[1:]:
                entry = summary["route_error_details"][f"airchina::{route.route_key}"]
                self.assertEqual("rate_limit", entry["error_kind"])
                self.assertEqual("rate_limit_wait", entry["recovery_mode"])

    def test_non_route_errors_fresh_each_run_and_route_details_preserved(self) -> None:
        route = route_payload("PEK", "SHA", ac_date(30), ["airchina", "ctrip"])
        route_b = route_payload("SHA", "CAN", ac_date(31), ["airchina"])
        with tempfile.TemporaryDirectory() as tmp_dir:
            svc, _, config = make_query_service(Path(tmp_dir), [route, route_b])
            r1, r2 = config.routes
            svc.airchina_formal_session_pool = SimpleNamespace(snapshot=lambda: {"state": "retained"})
            gate = AirChinaQueryGate(config.runtime_dir, min_interval=0)
            svc.airchina_query_gate = lambda: gate  # type: ignore[method-assign]

            class BadBrowserAutomation:
                def __init__(self, *_a):
                    pass

                async def __aenter__(self):
                    raise RuntimeError("Chrome profile locked")

                async def __aexit__(self, *_a):
                    return None

            svc.automation_factory = BadBrowserAutomation  # type: ignore[method-assign]

            async def ac_verify(route_arg, **kwargs):
                return {"state": "needs_verification", "message": "国航要求人工验证。"}

            with patch.object(svc, "inspect_airchina_experiment", side_effect=ac_verify):
                s1 = asyncio.run(svc._query_routes([r1], provider_filter=None))
            self.assertTrue(any("failed before querying routes" in e and "Chrome profile locked" in e for e in s1["errors"]))
            self.assertTrue(any(f"route={r1.route_key} failed:" in e for e in s1["errors"]))

            svc._record_route_error(
                "airchina", r2.route_key, "B 的旧验证错误",
                error_kind="verify", recovery_mode="verify_in_session",
            )
            svc._append_non_route_error("更早一轮遗留的非路由错误")

            async def ac_ok(route_arg, **kwargs):
                return live_ac_report(800.0)

            svc.automation_factory = lambda *_a: (_ for _ in ()).throw(AssertionError("Run2 只查 airchina"))  # type: ignore[method-assign]
            with patch.object(svc, "inspect_airchina_experiment", side_effect=ac_ok):
                s2 = asyncio.run(svc._query_routes([r1], provider_filter="airchina"))
            self.assertEqual(1, s2["saved"])
            self.assertNotIn(f"airchina::{r1.route_key}", s2["route_error_details"])
            self.assertIn(f"airchina::{r2.route_key}", s2["route_error_details"], "本轮未查航线的 route_error_details 必须保留")
            self.assertEqual([], [e for e in s2["errors"] if "Chrome profile locked" in e])
            self.assertNotIn("更早一轮遗留的非路由错误", s2["errors"])
            self.assertEqual(
                [f"provider=airchina route={r2.route_key} failed: B 的旧验证错误"],
                s2["errors"],
            )
            self.assertEqual(s2["errors"], svc.summary_store.get()["errors"])

            async def ac_new_non_route(route_arg, **kwargs):
                svc._append_non_route_error("本轮新出现的非路由提示")
                return {"state": "needs_verification", "message": "国航要求人工验证。"}

            with patch.object(svc, "inspect_airchina_experiment", side_effect=ac_new_non_route):
                s3 = asyncio.run(svc._query_routes([r1], provider_filter="airchina"))
            self.assertIn("本轮新出现的非路由提示", s3["errors"])
            self.assertNotIn("B 的旧验证错误", " ".join(e for e in s3["errors"] if f"route={r1.route_key}" in e and "本轮新出现" in e))
            self.assertTrue(any(f"route={r1.route_key} failed:" in e for e in s3["errors"]))
            self.assertTrue(any(f"route={r2.route_key} failed:" in e for e in s3["errors"]))
            self.assertIn(f"airchina::{r1.route_key}", s3["route_error_details"])
            self.assertIn(f"airchina::{r2.route_key}", s3["route_error_details"])

            with patch.object(svc, "inspect_airchina_experiment", side_effect=ac_ok):
                s4 = asyncio.run(svc._query_routes([r1, r2], provider_filter="airchina"))
            self.assertEqual(2, s4["saved"])
            self.assertEqual({}, s4["route_error_details"])
            self.assertEqual([], s4["errors"], "route_error_details 清空且本轮无新非 route 错时 errors 必须为空")

    def test_prior_price_and_quote_scope_only_use_same_departure_date(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            svc, repo, config = make_query_service(Path(tmp_dir), [route_payload("PEK", "SHA", ac_date(30))])
            route = config.routes[0]
            svc.airchina_formal_session_pool = SimpleNamespace(snapshot=lambda: {"state": "retained"})
            captured: list[tuple[list, dict, dict]] = []

            def dispatcher(routes_arg, summary_arg, prior_prices_arg):
                captured.append((routes_arg, summary_arg, prior_prices_arg))

            svc.alert_dispatcher = dispatcher
            now_dt = datetime.now(timezone.utc)
            old_date_iso = (now_dt - timedelta(hours=2)).isoformat()
            repo.insert_snapshot(PriceSnapshot(
                provider="airchina",
                route_key=route.route_key,
                origin=route.origin,
                destination=route.destination,
                departure_date=ac_date(20),
                return_date=None,
                cabin=route.cabin,
                passengers=route.passengers,
                currency="CNY",
                price=500.0,
                observed_at=old_date_iso,
                scraped_at=old_date_iso,
                notes=[],
                raw_payload={"price_kind": "old_kind", "quote_terms": {"tax_included": True, "price_kind": "old_kind"}},
            ))

            with patch.object(svc, "inspect_airchina_experiment", new=AsyncMock(return_value=live_ac_report(700.0))):
                s1 = asyncio.run(svc._query_routes([route], provider_filter="airchina"))
            self.assertEqual(1, s1["saved"])
            self.assertEqual(1, len(captured))
            self.assertIsNone(captured[0][2][(route.route_key, "airchina")])
            self.assertIsNone(s1["saved_pairs"][0]["prior_quote_terms"])
            self.assertIsNone(s1["saved_pairs"][0]["prior_price_kind"])

            dates_in_db = {row["departure_date"] for row in repo.fetch_snapshots(provider="airchina", route_key=route.route_key)}
            self.assertIn(ac_date(20), dates_in_db, "旧日期快照必须保留原始 departure_date 不被改写")

        with tempfile.TemporaryDirectory() as tmp_dir:
            svc, repo, config = make_query_service(Path(tmp_dir), [route_payload("PEK", "SHA", ac_date(30))])
            route = config.routes[0]
            svc.airchina_formal_session_pool = SimpleNamespace(snapshot=lambda: {"state": "retained"})
            captured_same: list[dict] = []
            svc.alert_dispatcher = lambda _r, _s, prior_prices_arg: captured_same.append(prior_prices_arg)
            matching_iso = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
            repo.insert_snapshot(PriceSnapshot(
                provider="airchina",
                route_key=route.route_key,
                origin=route.origin,
                destination=route.destination,
                departure_date=route.departure_date,
                return_date=None,
                cabin=route.cabin,
                passengers=route.passengers,
                currency="CNY",
                price=660.0,
                observed_at=matching_iso,
                scraped_at=matching_iso,
                notes=[],
                raw_payload={"price_kind": "starting_fare", "quote_terms": {"tax_included": False, "price_basis": "per_person"}},
            ))
            with patch.object(svc, "inspect_airchina_experiment", new=AsyncMock(return_value=live_ac_report(710.0))):
                s2 = asyncio.run(svc._query_routes([route], provider_filter="airchina"))
            self.assertEqual(1, len(captured_same))
            self.assertEqual(660.0, captured_same[0][(route.route_key, "airchina")])
            self.assertEqual({"tax_included": False, "price_basis": "per_person"}, s2["saved_pairs"][0]["prior_quote_terms"])
            self.assertEqual("starting_fare", s2["saved_pairs"][0]["prior_price_kind"])


class MonitorContinueHttpAndCancelTests(unittest.TestCase):
    def _make_web_client_app(self, tmp_path: Path):
        cfg_path = tmp_path / "config.json"
        write_ac_config(cfg_path, tmp_path, [route_payload("PEK", "SHA", ac_date(30))])
        app = create_app(str(cfg_path))
        app.state.service.auto_query_worker.start = lambda: True  # type: ignore[method-assign]
        service = app.state.service
        qs = service.query_service
        gate = AirChinaQueryGate(service.config.runtime_dir, min_interval=0)
        qs.airchina_query_gate = lambda: gate  # type: ignore[method-assign]
        return app, service, qs, gate

    def test_http_continue_short_circuit_preserves_reason_and_eventually_inactive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, service, qs, gate = self._make_web_client_app(Path(tmp_dir))
            rk = service.config.routes[0].route_key
            try:
                with TestClient(app) as client:
                    for scenario in ("rate_limit", "blocked_resume_fails"):
                        with self.subTest(scenario=scenario):
                            with gate.connection() as db:
                                db.execute("UPDATE control SET paused=NULL, not_before=0 WHERE id=1")
                            resume_patch = None
                            if scenario == "rate_limit":
                                gate.pause("rate_limited", retry_after=120)
                            else:
                                gate.pause("blocked")
                                resume_patch = patch.object(gate, "resume", side_effect=RuntimeError("gate busy"))

                            ctx = resume_patch if resume_patch is not None else patch.object(gate, "resume", wraps=gate.resume)
                            with ctx:
                                before_seq = qs.airchina_monitor_session_status()["run_seq"]
                                resp = client.post("/api/airchina/monitor-session/continue", json={"route_keys": [rk]})
                                self.assertEqual(200, resp.status_code)
                                body = resp.json()
                                self.assertEqual({"started", "message", "route_keys", "run_seq"}, set(body))
                                self.assertIs(True, body["started"])
                                self.assertEqual([rk], body["route_keys"])
                                self.assertIsInstance(body["run_seq"], int)
                                self.assertEqual(before_seq + 1, body["run_seq"])
                                run_seq = body["run_seq"]

                                deadline = time.monotonic() + 5
                                st = None
                                while time.monotonic() < deadline:
                                    st_resp = client.get("/api/airchina/monitor-session/status")
                                    self.assertEqual(200, st_resp.status_code)
                                    st = st_resp.json()
                                    self.assertEqual({"state", "message", "active", "run_seq"}, set(st))
                                    self.assertIsInstance(st["active"], bool)
                                    if st["active"]:
                                        self.assertEqual("running", st["state"])
                                    if not st["active"] and st["state"] != "running":
                                        break
                                    time.sleep(0.01)

                                self.assertIsNotNone(st)
                                self.assertIs(False, st["active"])
                                self.assertNotEqual("running", st["state"])
                                self.assertEqual(run_seq, st["run_seq"])
                                self.assertNotEqual("国航监控浏览器会话已关闭", st["message"])
                                if scenario == "rate_limit":
                                    self.assertIn("限流冷却", st["message"])
                                    self.assertTrue(gate.status()["paused"])
                                else:
                                    self.assertIn("国航自动查询已暂停", st["message"])
                                    self.assertIn("访问受限", st["message"])
            finally:
                service.close_airchina_monitor_session()

    def test_http_continue_active_true_before_200_and_until_background_finishes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, service, qs, _gate = self._make_web_client_app(Path(tmp_dir))
            rk = service.config.routes[0].route_key
            svc_pool = SimpleNamespace(snapshot=lambda: {"state": "retained"})
            qs.airchina_formal_session_pool = svc_pool  # type: ignore[assignment]
            entered = threading.Event()
            release = threading.Event()

            def slow_open(route_key=None):
                entered.set()
                release.wait(timeout=5)
                qs._set_airchina_monitor_state("ready", "国航监控会话可用")
                return qs.airchina_monitor_session_status()

            try:
                with TestClient(app) as client:
                    with patch.object(qs, "_open_airchina_monitor_session", side_effect=slow_open), patch.object(
                        qs, "inspect_airchina_experiment", new=AsyncMock(return_value=live_ac_report(720.0)),
                    ):
                        resp = client.post("/api/airchina/monitor-session/continue", json={"route_keys": [rk]})
                        self.assertEqual(200, resp.status_code)
                        self.assertIs(True, resp.json()["started"])
                        seq = resp.json()["run_seq"]
                        self.assertTrue(entered.wait(timeout=3))
                        st = client.get("/api/airchina/monitor-session/status").json()
                        self.assertEqual({"state", "message", "active", "run_seq"}, set(st))
                        self.assertIs(True, st["active"])
                        self.assertEqual("running", st["state"])
                        self.assertEqual(seq, st["run_seq"])

                        release.set()
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline:
                            st = client.get("/api/airchina/monitor-session/status").json()
                            if not st["active"] and st["state"] != "running":
                                break
                            time.sleep(0.02)
                        self.assertIs(False, st["active"])
                        self.assertNotEqual("running", st["state"])
                        self.assertEqual(seq, st["run_seq"])
                        self.assertEqual(1, qs.summary_store.get()["saved"])
            finally:
                release.set()
                service.close_airchina_monitor_session()

    def test_http_continue_background_exception_releases_lease_and_resets_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, service, qs, _gate = self._make_web_client_app(Path(tmp_dir))
            rk = service.config.routes[0].route_key
            try:
                with TestClient(app) as client:
                    with patch.object(qs, "run_airchina_monitor_continue_blocking", side_effect=RuntimeError("boom")):
                        resp = client.post("/api/airchina/monitor-session/continue", json={"route_keys": [rk]})
                        self.assertEqual(200, resp.status_code)
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline:
                            st = client.get("/api/airchina/monitor-session/status").json()
                            if not st["active"] and not service.is_query_busy():
                                break
                            time.sleep(0.02)
                        self.assertFalse(qs._airchina_monitor_query_active)
                        self.assertFalse(service.is_query_busy())
                        probe = service.try_claim_background_query("probe_after_exception")
                        self.assertIsNotNone(probe, "后台异常后 lease 必须已释放")
                        probe.release()
            finally:
                service.close_airchina_monitor_session()

    def test_cancel_event_cleared_before_open_but_preserved_when_cancelled_during_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            svc, _, config = make_query_service(Path(tmp_dir), [route_payload("PEK", "SHA", ac_date(30))])
            svc.airchina_formal_session_pool = SimpleNamespace(snapshot=lambda: {"state": "retained"})
            route = config.routes[0]
            rk = route.route_key

            def fake_open_ok(route_key=None):
                svc._set_airchina_monitor_state("ready", "国航监控会话可用")
                return svc.airchina_monitor_session_status()

            mock_inspect = AsyncMock(return_value=live_ac_report(700.0))
            with patch.object(svc, "_open_airchina_monitor_session", side_effect=fake_open_ok), patch.object(
                svc, "inspect_airchina_experiment", mock_inspect,
            ):
                svc._cancel_event.set()
                summary_ok = asyncio.run(svc.run_airchina_monitor_continue([rk]))
                self.assertEqual(1, summary_ok["saved"], "continue 入口应在开窗口前清一次旧取消标记")
                self.assertEqual(1, mock_inspect.await_count)
                self.assertFalse(svc._airchina_monitor_query_active)

            mock_inspect.reset_mock()
            svc._set_airchina_monitor_state("closed", "国航监控会话已关闭")

            def fake_open_cancelled(route_key=None):
                svc._cancel_event.set()
                svc._set_airchina_monitor_state("waiting_user", "正在打开窗口时收到用户取消")
                return svc.airchina_monitor_session_status()

            with patch.object(svc, "_open_airchina_monitor_session", side_effect=fake_open_cancelled), patch.object(
                svc, "inspect_airchina_experiment", mock_inspect,
            ):
                summary_cancelled = asyncio.run(svc.run_airchina_monitor_continue([rk]))
                self.assertIs(True, summary_cancelled["cancelled"])
                self.assertEqual(0, summary_cancelled["saved"])
                mock_inspect.assert_not_called()
                self.assertFalse(svc._airchina_monitor_query_active)
                self.assertFalse(svc._cancel_event.is_set())

            with patch.object(svc, "inspect_airchina_experiment", new=AsyncMock(return_value=live_ac_report(705.0))) as mock_normal:
                svc._cancel_event.set()
                normal_summary = asyncio.run(svc._query_routes([route], provider_filter="airchina", monitor_session=False))
                self.assertEqual(1, normal_summary["saved"], "普通 run_once 路径入口仍清理旧取消标记")
                self.assertIs(False, normal_summary["cancelled"])
                self.assertEqual(1, mock_normal.await_count)


class AutoWorkerAntiStarvationTests(unittest.TestCase):
    def _make_app(self, tmp_path: Path, routes: list[dict], *, ac_enabled: bool = True, name: str = "app") -> FlightPriceApplication:
        folder = tmp_path / name
        folder.mkdir(parents=True, exist_ok=True)
        cfg_path = folder / "config.json"
        write_ac_config(cfg_path, folder, routes, ac_enabled=ac_enabled)
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        for item in raw["routes"]:
            item["auto_query_enabled"] = True
            item["auto_query_next_run_at"] = "2026-12-20T00:00:00Z"
        cfg_path.write_text(json.dumps(raw), encoding="utf-8")
        app = FlightPriceApplication(ConfigManager(config_path=cfg_path))
        app.auto_query_worker = AutoQueryWorker(app, interval_hours=12, min_gap_minutes=10)
        return app

    def test_single_paused_or_disabled_route_skip_shape_deferral_and_spacing_budget(self) -> None:
        r_ac = route_payload("PEK", "SHA", ac_date(20), ["airchina"])
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            for mode, expected_skip, expected_msg_part in (
                ("paused", "airchina_gate_paused", "国航查询保护暂停中"),
                ("disabled", "airchina_disabled", "国航平台已停用"),
            ):
                with self.subTest(mode=mode):
                    app = self._make_app(tmp_path, [r_ac], ac_enabled=(mode != "disabled"), name=f"single_{mode}")
                    try:
                        if mode == "paused":
                            gate = AirChinaQueryGate(app.config.runtime_dir, min_interval=0)
                            gate.pause("needs_verification")
                            app.query_service.airchina_query_gate = lambda: gate  # type: ignore[method-assign]
                        prev_started = datetime(2026, 12, 19, 23, 0, tzinfo=timezone.utc)
                        app.auto_query_worker._last_query_started_at = prev_started
                        calls: list[str] = []
                        with patch.object(app, "run_route_once_blocking", side_effect=lambda rk, *a, **kw: calls.append(rk)):
                            res = app.auto_query_worker.process()
                        self.assertEqual([], calls)
                        self.assertIs(False, res["running"])
                        self.assertEqual(0, res["saved"])
                        self.assertEqual([], res["errors"])
                        self.assertEqual(expected_skip, res["skipped"])
                        self.assertIn(expected_msg_part, res["message"])
                        self.assertEqual(prev_started, app.auto_query_worker._last_query_started_at, "跳过不得消耗间隔预算")
                        app.refresh_config()
                        next_at = datetime.fromisoformat(app.config.routes[0].auto_query_next_run_at.replace("Z", "+00:00"))
                        delta_min = (next_at - datetime.now(timezone.utc)).total_seconds() / 60.0
                        self.assertGreater(delta_min, 25)
                        self.assertLess(delta_min, 35)
                    finally:
                        app.close_airchina_monitor_session()

    def test_paused_pure_airchina_does_not_starve_ctrip_and_min_gap_still_enforced(self) -> None:
        r_ac = route_payload("PEK", "SHA", ac_date(20), ["airchina"])
        r_ct = route_payload("SHA", "PEK", ac_date(21), ["ctrip"])
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            app = self._make_app(tmp_path, [r_ac, r_ct], name="h1")
            try:
                app.config.routes[0].auto_query_next_run_at = "2026-12-20T00:00:00Z"
                app.config.routes[1].auto_query_next_run_at = "2026-12-21T00:00:00Z"
                gate = AirChinaQueryGate(app.config.runtime_dir, min_interval=0)
                gate.pause("rate_limited", retry_after=300)
                app.query_service.airchina_query_gate = lambda: gate  # type: ignore[method-assign]

                ctrip_ran = threading.Event()
                calls: list[str] = []

                def fake_run(rk, *a, **kw):
                    calls.append(rk)
                    ctrip_ran.set()
                    return {"running": False, "saved": 1, "errors": []}

                with patch.object(app, "run_route_once_blocking", side_effect=fake_run):
                    res = app.auto_query_worker.process()
                self.assertTrue(ctrip_ran.is_set())
                self.assertEqual([app.config.routes[1].route_key], calls)
                self.assertEqual(1, res["saved"])
                self.assertNotEqual("airchina_gate_paused", res.get("skipped"))
                self.assertIsNotNone(app.auto_query_worker._last_query_started_at)

                app.refresh_config()
                next_by_key = {r.route_key: r.auto_query_next_run_at for r in app.config.routes}
                ac_next = datetime.fromisoformat(next_by_key[app.config.routes[0].route_key].replace("Z", "+00:00"))
                ac_delta_min = (ac_next - datetime.now(timezone.utc)).total_seconds() / 60.0
                self.assertGreater(ac_delta_min, 25)
                self.assertLess(ac_delta_min, 35)

                # Spacing: another due route cannot start before min_gap_minutes elapses.
                app.config.routes[0].auto_query_next_run_at = "2020-01-01T00:00:00Z"
                res2 = app.auto_query_worker.process()
                self.assertIn("next_allowed_run_at", res2)
                self.assertEqual(1, len(calls), "min_gap 间隔约束不得被绕过")
            finally:
                app.close_airchina_monitor_session()

    def test_retry_interval_only_own_route_and_decayed_seconds(self) -> None:
        route_b = RouteQuery("PEK", "CAN", ac_date(30), providers=["airchina"], preferred_airlines=["CA"])
        self.assertNotEqual(route_b.route_key, route_b.legacy_route_key)
        service = SimpleNamespace(config=SimpleNamespace(routes=[route_b]), refresh_config=lambda: None)
        worker = AutoQueryWorker(service, 12, 10)
        now = datetime.now(timezone.utc)

        cross = {
            "running": False, "saved": 0, "errors": ["verify"],
            "route_error_details": {
                f"airchina::{route_b.route_key}": {
                    "error_kind": "verify", "recovery_mode": "verify_in_session",
                    "retry_after_seconds": 0, "observed_at": now.isoformat(),
                },
                "airchina::SOME_OTHER_ROUTE": {
                    "error_kind": "rate_limit", "recovery_mode": "rate_limit_wait",
                    "retry_after_seconds": 900, "observed_at": now.isoformat(),
                },
            },
        }
        self.assertEqual(timedelta(minutes=30), worker._airchina_retry_interval(route_b, cross))

        own_decayed = {
            "running": False, "saved": 0, "errors": ["rate limit"],
            "route_error_details": {
                f"airchina::{route_b.route_key}": {
                    "error_kind": "rate_limit", "recovery_mode": "rate_limit_wait",
                    "retry_after_seconds": 1200,
                    "observed_at": (now - timedelta(seconds=600)).isoformat().replace("+00:00", "Z"),
                },
            },
        }
        interval = worker._airchina_retry_interval(route_b, own_decayed)
        self.assertIsNotNone(interval)
        assert interval is not None
        self.assertTrue(abs(interval.total_seconds() - 600) <= 2, f"期望衰减后约 600s，实际 {interval.total_seconds()}s")

        own_expired = {
            "running": False, "saved": 0, "errors": ["rate limit"],
            "route_error_details": {
                f"airchina::{route_b.route_key}": {
                    "error_kind": "rate_limit", "recovery_mode": "rate_limit_wait",
                    "retry_after_seconds": 60,
                    "observed_at": (now - timedelta(seconds=120)).isoformat().replace("+00:00", "Z"),
                },
            },
        }
        self.assertEqual(timedelta(minutes=30), worker._airchina_retry_interval(route_b, own_expired))

        legacy_key_entry = {
            "running": False, "saved": 0, "errors": ["rate limit"],
            "route_error_details": {
                f"airchina::{route_b.legacy_route_key}": {
                    "error_kind": "rate_limit", "recovery_mode": "rate_limit_wait",
                    "retry_after_seconds": 900,
                    "observed_at": now.isoformat().replace("+00:00", "Z"),
                },
            },
        }
        legacy_interval = worker._airchina_retry_interval(route_b, legacy_key_entry)
        self.assertIsNotNone(legacy_interval)
        assert legacy_interval is not None
        self.assertTrue(abs(legacy_interval.total_seconds() - 900) <= 2)

        mixed_ac_ok = {
            "running": False, "saved": 1, "errors": ["ctrip failed"],
            "route_error_details": {
                f"ctrip::{route_b.route_key}": {"error_kind": "other", "retry_after_seconds": 0},
                "airchina::OTHER_ROUTE": {"error_kind": "rate_limit", "retry_after_seconds": 600},
            },
        }
        mixed_route = RouteQuery("PEK", "CAN", ac_date(30), providers=["ctrip", "airchina"], preferred_airlines=["CA"])
        self.assertIsNone(worker._airchina_retry_interval(mixed_route, mixed_ac_ok))


if __name__ == "__main__":
    unittest.main()

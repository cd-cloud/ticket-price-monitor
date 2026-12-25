from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import time
import unittest

from experiments.airchina_query_gate import AirChinaQueryGate
from providers.airchina.page import build_search_url
from providers.airchina.parser import parse_reference_fares
from tests.test_airchina_monitor_seams import (
    ac_date,
    make_dom_snapshot,
    make_query_service,
    route_payload,
)
from web.dashboard_builder import build_dashboard_payload, resolve_rate_limit_retry_seconds


def _config_for(route):
    return type(
        "Cfg",
        (),
        {
            "routes": [route],
            "providers": {"airchina": type("P", (), {"enabled": True})()},
            "default_currency": "CNY",
            "scheduler_timezone": "Asia/Shanghai",
        },
    )()


def _build_airchina_tasks(route, summary, policy=None):
    config = _config_for(route)
    payload = build_dashboard_payload(
        config=config,
        routes=[],
        snapshots=[],
        report_paths={},
        last_run_summary=summary,
        auto_query_interval_hours=12,
        auto_query_min_gap_minutes=30,
        airchina_query_policy=policy,
    )
    return [t for t in payload["tasks"] if t["provider"] == "airchina"]


def _live_report(route, price: float = 800.0) -> dict:
    preview = parse_reference_fares(make_dom_snapshot(route, price), route)
    return {
        "state": "reference_fares_observed",
        "message": "ok",
        "reference_preview": preview,
        "final_url": build_search_url(route),
        "title": "国航测试报价",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "query_policy": {"source": "live", "observed_at": datetime.now(timezone.utc).isoformat()},
    }


def _attach_gate_backed_inspect(svc, gate, calls: list) -> None:
    async def fake_inspect(route_arg, **kwargs):
        async def execute():
            calls.append(route_arg.route_key)
            return _live_report(route_arg, 760.0)

        return await gate.run(
            f"test-{route_arg.route_key}", execute,
            cancel_event=asyncio.Event(), progress=lambda *_: None, cache_allowed=False,
        )

    svc.inspect_airchina_experiment = fake_inspect  # type: ignore[method-assign]


class RateLimitRetrySecondsTests(unittest.TestCase):
    def test_live_policy_overrides_frozen_entry_seconds(self) -> None:
        now = datetime.now(timezone.utc)
        entry = {
            "retry_after_seconds": 120,
            "observed_at": (now - timedelta(seconds=5)).isoformat().replace("+00:00", "Z"),
        }
        policy = {"paused": True, "pause_reason": "rate_limited", "retry_after_seconds": 37}
        self.assertEqual(37, resolve_rate_limit_retry_seconds(entry, "rate_limit_wait", "rate_limit", policy, now=now))

    def test_unpaused_policy_zeroes_remaining_cooldown(self) -> None:
        entry = {
            "retry_after_seconds": 120,
            "observed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        policy = {"paused": False, "pause_reason": None, "retry_after_seconds": 0}
        self.assertEqual(0, resolve_rate_limit_retry_seconds(entry, "rate_limit_wait", "rate_limit", policy))

    def test_policy_absent_decays_by_elapsed_time_and_clamps_zero(self) -> None:
        now = datetime.now(timezone.utc)
        entry = {
            "retry_after_seconds": 60,
            "observed_at": (now - timedelta(seconds=50)).isoformat().replace("+00:00", "Z"),
        }
        decayed = resolve_rate_limit_retry_seconds(entry, "rate_limit_wait", "rate_limit", None, now=now)
        self.assertIn(decayed, (9, 10))

        old_entry = {
            "retry_after_seconds": 30,
            "observed_at": (now - timedelta(seconds=90)).isoformat().replace("+00:00", "Z"),
        }
        self.assertEqual(0, resolve_rate_limit_retry_seconds(old_entry, "rate_limit_wait", "rate_limit", None, now=now))

    def test_dashboard_task_payload_exposes_decayed_and_zero_seconds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, _, config = make_query_service(Path(tmp), [route_payload("PEK", "SHA", ac_date(30))])
            route = config.routes[0]
            rk = route.route_key
            key = f"airchina::{rk}"
            summary = {
                "errors": [],
                "route_error_details": {
                    key: {
                        "message": "国航查询保护暂停：限流冷却中",
                        "error_kind": "rate_limit",
                        "recovery_mode": "rate_limit_wait",
                        "retry_after_seconds": 120,
                        "observed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                    }
                },
            }
            paused_tasks = _build_airchina_tasks(
                route, summary, {"paused": True, "pause_reason": "rate_limited", "retry_after_seconds": 42}
            )
            self.assertEqual(42, paused_tasks[0]["retry_after_seconds"])

            resumed_tasks = _build_airchina_tasks(
                route, summary, {"paused": False, "pause_reason": None, "retry_after_seconds": 0}
            )
            self.assertEqual(0, resumed_tasks[0]["retry_after_seconds"])
            self.assertEqual("rate_limit_wait", resumed_tasks[0]["recovery_mode"])
            self.assertIsNotNone(svc)


class NormalBatchRateLimitTests(unittest.TestCase):
    def test_active_rate_limit_short_circuits_without_browser_or_inspect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, _, config = make_query_service(Path(tmp), [route_payload("PEK", "SHA", ac_date(30))])
            route = config.routes[0]
            gate = AirChinaQueryGate(config.runtime_dir, min_interval=0)
            svc.airchina_query_gate = lambda: gate  # type: ignore[method-assign]
            calls: list = []
            _attach_gate_backed_inspect(svc, gate, calls)
            gate.pause("rate_limited", retry_after=120)

            summary = asyncio.run(svc._query_routes([route], provider_filter="airchina"))
            self.assertEqual([], calls)
            self.assertEqual(0, summary["saved"])
            self.assertEqual(1, summary["completed_targets"])
            self.assertEqual(1, summary["total_targets"])
            self.assertFalse(summary["running"])
            entry = summary["route_error_details"][f"airchina::{route.route_key}"]
            self.assertEqual("rate_limit", entry["error_kind"])
            self.assertEqual("rate_limit_wait", entry["recovery_mode"])
            self.assertGreaterEqual(entry["retry_after_seconds"], 100)
            self.assertTrue(gate.status()["paused"])

    def test_expired_rate_limit_manual_query_auto_resumes_and_queries_live(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, repository, config = make_query_service(Path(tmp), [route_payload("PEK", "SHA", ac_date(30))])
            route = config.routes[0]
            gate = AirChinaQueryGate(config.runtime_dir, min_interval=0)
            svc.airchina_query_gate = lambda: gate  # type: ignore[method-assign]
            calls: list = []
            _attach_gate_backed_inspect(svc, gate, calls)
            gate.pause("rate_limited", retry_after=60)
            with gate.connection() as db:
                db.execute("UPDATE control SET not_before=? WHERE id=1", (time.time() - 5,))
            self.assertTrue(gate.status()["paused"])
            self.assertEqual(0, gate.status()["retry_after_seconds"])

            summary = asyncio.run(svc._query_routes([route], provider_filter="airchina"))
            self.assertEqual(1, summary["saved"])
            self.assertEqual([], summary["errors"])
            self.assertEqual([route.route_key], calls)
            self.assertFalse(gate.status()["paused"])
            self.assertEqual(0, gate.status()["cache_hits"])
            snap = repository.latest_snapshot("airchina", route.route_key)
            self.assertIsNotNone(snap)
            self.assertEqual(760.0, float(snap["price"]))

    def test_verification_pause_is_not_auto_resumed_by_normal_batch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, _, config = make_query_service(Path(tmp), [route_payload("PEK", "SHA", ac_date(30))])
            route = config.routes[0]
            gate = AirChinaQueryGate(config.runtime_dir, min_interval=0)
            svc.airchina_query_gate = lambda: gate  # type: ignore[method-assign]
            calls: list = []
            _attach_gate_backed_inspect(svc, gate, calls)
            gate.pause("needs_verification")

            summary = asyncio.run(svc._query_routes([route], provider_filter="airchina"))
            self.assertEqual([], calls)
            self.assertEqual(0, summary["saved"])
            self.assertTrue(gate.status()["paused"], "安全验证暂停必须保留，不得普通批静默解除")
            entry = summary["route_error_details"][f"airchina::{route.route_key}"]
            self.assertEqual("verify_in_session", entry["recovery_mode"])


if __name__ == "__main__":
    unittest.main()

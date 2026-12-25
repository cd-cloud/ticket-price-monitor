"""Tower R2 fix regressions (B2): scope/target/delta/history/notify/report/tail guards."""
from __future__ import annotations

import asyncio
import csv
import json
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pandas as pd

from core.analyzer import PriceAnalyzer, flat_quote_scope_fields, price_scope_label
from core.config_manager import ConfigManager, RouteQuery
from core.data_storage import PriceRepository, PriceSnapshot
from domain.quotes import extract_quote_scope, quote_terms
from providers import airchina
from services import notification_service as notification_module
from services.app_service import FlightPriceApplication
from services.notification_service import NotificationService, _macos_notification_body
from services.query_service import QueryService
from services.report_service import ReportService
from services.route_service import RouteService
from services.run_summary import RunSummaryStore
from tail.tail_discovery_manager import TailDiscoveryManager
from web.dashboard_builder import (
    build_dashboard_payload,
    build_run_feedback,
    build_task_groups,
    resolve_rate_limit_retry_seconds,
)


def future_date(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def make_cm(tmp: Path, routes_payload: list[dict], providers: tuple[str, ...] = ("ctrip", "airchina")) -> ConfigManager:
    provider_defs = {
        "ctrip": {
            "enabled": True,
            "login_url": "https://example.test/login",
            "search_url_template": "https://example.test/{origin}-{destination}",
            "storage_state_file": str(tmp / "runtime" / "ctrip_state.json"),
        },
        "airchina": {
            "enabled": True,
            "login_url": "https://www.airchina.com.cn/zh-CN",
            "search_url_template": "https://www.airchina.com.cn/flight/oneway/{origin}-{destination}",
            "storage_state_file": str(tmp / "runtime" / "airchina_state.json"),
        },
    }
    payload = {
        "storage": {
            "runtime_dir": str(tmp / "runtime"),
            "output_dir": str(tmp / "output"),
            "database_path": str(tmp / "runtime" / "prices.db"),
            "encrypted_credentials_path": str(tmp / "runtime" / "credentials.enc.json"),
            "salt_file": str(tmp / "runtime" / "master.salt"),
            "log_file": str(tmp / "runtime" / "app.log"),
        },
        "defaults": {"locale": "zh-CN", "currency": "CNY", "headless": True, "browser_backend": "chrome", "browser_backend_fallbacks": []},
        "scheduler": {"timezone": "Asia/Shanghai"},
        "providers": {name: provider_defs[name] for name in providers},
        "routes": routes_payload,
    }
    config_path = tmp / "config.json"
    config_path.write_text(json.dumps(payload), encoding="utf-8")
    cm = ConfigManager(config_path=config_path, env_path=tmp / "missing.env")
    cm.load()
    return cm


def make_route_service(cm: ConfigManager, repo: PriceRepository) -> RouteService:
    return RouteService(
        config_manager=cm,
        get_config=lambda: cm.load(),
        refresh_config=lambda: None,
        rebalance_auto_query=lambda _r: None,
        auto_query_interval_hours=12,
        rebind_snapshots=repo.rebind_route_snapshots,
    )


def ac_report(offers: list[dict]) -> dict:
    return {
        "state": "reference_fares_observed",
        "message": "ok",
        "reference_preview": {"status": "reference_fares_observed", "offers": offers},
        "query_policy": {"source": "live"},
    }


def ac_offer(**overrides) -> dict:
    offer = {
        "flight_no": "CA1501",
        "marketing_airline": "CA",
        "reference_fare": 620.0,
        "origin": "PEK",
        "destination": "SHA",
        "departure_airport_text": "PEK T3",
        "arrival_airport_text": "SHA T2",
        "departure_time": "08:00",
        "arrival_time": "10:15",
        "cabin": "economy",
    }
    offer.update(overrides)
    return offer


class _NotifyHarness:
    def __init__(self, **overrides) -> None:
        self.settings = {
            "enabled": True,
            "bark_url": "https://bark.example.test/key",
            "webhook_url": "https://hook.example.test/hook",
            "macos_notify": True,
            "notify_target_hit": True,
            "notify_price_drop": True,
            "min_drop_amount": 50,
            **overrides,
        }
        self.posts: list[dict] = []
        self.macos_commands: list[list[str]] = []
        self.service = NotificationService(config_manager=None)
        self.service.get_settings = lambda: dict(self.settings)
        self.service._post_json = lambda url, payload: self.posts.append(payload)

    def __enter__(self):
        self._p1 = patch.object(notification_module.sys, "platform", "darwin")
        self._p2 = patch.object(
            notification_module.subprocess,
            "run",
            side_effect=lambda cmd, **_kw: self.macos_commands.append(list(cmd)),
        )
        self._p1.start()
        self._p2.start()
        return self

    def __exit__(self, *_exc):
        self._p2.stop()
        self._p1.stop()

    def dispatch(self, routes, pairs, prior):
        if not isinstance(routes, list):
            routes = [routes]
        return self.service.dispatch_price_alerts(
            routes, {"saved_pairs": pairs, "cancelled": False}, prior,
        )

    def messages(self) -> list[tuple[str, str]]:
        result = [(p["title"], p["body"]) for p in self.posts]
        for cmd in self.macos_commands:
            body_lit, title_lit = cmd[2][len("display notification "):].split(" with title ", 1)
            result.append((json.loads(title_lit), json.loads(body_lit)))
        return result


def _dashboard(config, snapshots, last_run_summary=None, **kwargs):
    return build_dashboard_payload(
        config=config,
        routes=[],
        snapshots=snapshots,
        report_paths={},
        last_run_summary=last_run_summary if last_run_summary is not None else {"errors": []},
        auto_query_interval_hours=12,
        auto_query_min_gap_minutes=30,
        **kwargs,
    )


def _row_snapshot(route, provider, price, *, terms=None, kind=None, dep_date=None, observed="2026-12-20T10:00:00Z", currency="CNY"):
    raw: dict = {"search_url": "https://example.test/online/list/x"}
    if terms is not None:
        raw["quote_terms"] = terms
    if kind is not None:
        raw["price_kind"] = kind
    return {
        "provider": provider,
        "route_key": route.route_key,
        "departure_date": dep_date if dep_date is not None else route.departure_date,
        "price": price,
        "currency": currency,
        "observed_at": observed,
        "scraped_at": observed,
        "raw_payload": raw,
    }


class RebindDeltaConsistencyTests(unittest.TestCase):
    def test_ctrip_rebind_end_to_end_delta_none_and_no_down_count(self) -> None:
        d1 = future_date(20)
        d2 = future_date(40)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cm = make_cm(tmp, [{
                "origin": "PEK", "destination": "SHA", "departure_date": d1,
                "providers": ["ctrip"], "cabin": "economy", "passengers": 1, "target_price": 490,
            }], providers=("ctrip",))
            cfg = cm.load()
            repo = PriceRepository(cfg.database_path)
            repo.initialize()
            rs = make_route_service(cm, repo)

            current_price = [500.0]
            terms = quote_terms("ctrip", 1, tax_included=True, price_basis="per_person", priced_passengers=1)

            class FakeAutomation:
                def __init__(self, *_a, **_kw):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_exc):
                    return None

                async def query_provider(self, provider_name, _route):
                    return SimpleNamespace(
                        provider=provider_name, price=current_price[0], currency="CNY",
                        observed_at=datetime.now(timezone.utc).isoformat(), notes=[],
                        raw_payload={"quote_terms": terms, "price_kind": "quote", "search_url": "https://example.test/online/list/x"},
                    )

            sent: list[dict] = []
            notifier = NotificationService(config_manager=None)
            notifier.get_settings = lambda: {
                "enabled": True, "bark_url": "https://bark.example.test/key", "webhook_url": "",
                "macos_notify": False, "notify_target_hit": True, "notify_price_drop": True, "min_drop_amount": 20,
            }
            notifier._post_json = lambda _url, p: sent.append(p)

            qs = QueryService(
                config_manager=cm, repository=repo, run_lock=threading.Lock(),
                get_config=lambda: cm.load(), refresh_config=lambda: None,
                automation_factory=lambda _cfg, _cred: FakeAutomation(),
                alert_dispatcher=notifier.dispatch_price_alerts,
            )
            tick = [0]

            def now_iso():
                tick[0] += 1
                return (datetime(2026, 12, 26, 0, 0, tzinfo=timezone.utc) + timedelta(minutes=tick[0])).strftime("%Y-%m-%dT%H:%M:%SZ")

            qs._now_iso = now_iso
            r1 = asyncio.run(qs.run_once(provider_filter="ctrip"))
            self.assertEqual(1, r1["saved"])
            old_route = cm.load().routes[0]
            save_res = rs.upsert_route({
                "origin": "PEK", "destination": "SHA", "departure_date": d2,
                "providers": ["ctrip"], "cabin": "economy", "passengers": 1, "target_price": 490,
                "previous_route_key": old_route.route_key,
            })
            new_route = cm.load().routes[0]
            self.assertNotEqual(old_route.route_key, new_route.route_key)
            self.assertEqual(d2, new_route.departure_date)
            self.assertIsNotNone(save_res)

            current_price[0] = 480.0
            r2 = asyncio.run(qs.run_once(provider_filter="ctrip"))
            self.assertEqual(1, r2["saved"])

            snapshots = repo.fetch_recent_snapshots_per_route(per_pair_limit=4)
            rebinding_rows = repo.fetch_snapshots(provider="ctrip", route_key=new_route.route_key)
            self.assertEqual(2, len(rebinding_rows))
            self.assertTrue(all(r["departure_date"] == d1 or r["departure_date"] == d2 for r in rebinding_rows))

            payload = _dashboard(cm.load(), snapshots, last_run_summary=r2)
            task = next(t for t in payload["tasks"] if t["route_key"] == new_route.route_key)
            self.assertEqual(480, task["latest_price"])
            self.assertEqual(500, task["previous_price"])
            self.assertFalse(task["date_snapshot_mismatch"])
            self.assertIsNone(task["latest_price_delta_amount"])
            self.assertIsNone(task["latest_price_delta_direction"])
            self.assertFalse(task["price_scope_changed"])
            self.assertEqual("quote", task["price_kind"])
            self.assertIs(task["quote_terms"]["tax_included"], True)

            changes = payload["run_feedback"]["changes"]
            self.assertEqual(0, changes["counts"]["down"])
            self.assertEqual(0, changes["counts"]["up"])
            self.assertEqual(1, changes["counts"]["incomparable"])
            self.assertEqual([], changes["top_down"])
            self.assertEqual([], changes["top_up"])
            item = next(i for i in changes["items"] if i["route_key"] == new_route.route_key)
            self.assertEqual("incomparable", item["direction"])
            self.assertIsNone(item["delta_amount"])
            self.assertTrue(item["date_snapshot_mismatch"])
            self.assertEqual("quote", item["price_kind"])
            self.assertIs(item["quote_terms"]["tax_included"], True)

            # B1 contract §4: prior_prices/prior_quote_scopes are None for cross-date previous.
            # Verify notification service never treats cross-date prior scope as a comparable drop.
            cross_date_pair = {
                "provider": "ctrip", "route_key": new_route.route_key, "price": 480,
                "quote_terms": terms, "price_kind": "quote",
                "prior_quote_terms": None, "prior_price_kind": None,
            }
            with _NotifyHarness(min_drop_amount=20) as h:
                res = h.dispatch(new_route, [cross_date_pair], {(new_route.route_key, "ctrip"): None})
                self.assertIn("bark", res["sent"])
                for _title, body in h.messages():
                    self.assertNotIn("较上次降", body)
            low_target_route = replace(new_route, target_price=400)
            cross_date_pair_no_hit = {**cross_date_pair, "prior_quote_terms": terms, "prior_price_kind": "quote"}
            with _NotifyHarness(min_drop_amount=20) as h:
                res = h.dispatch(low_target_route, [cross_date_pair_no_hit], {(low_target_route.route_key, "ctrip"): None})
                self.assertEqual({"sent": [], "errors": []}, res)
            with _NotifyHarness(min_drop_amount=20) as h:
                res = h.dispatch(low_target_route, [cross_date_pair], {(low_target_route.route_key, "ctrip"): 500.0})
                self.assertEqual({"sent": [], "errors": []}, res)

    def test_airchina_rebind_end_to_end_starting_fare_scope_unchanged(self) -> None:
        d1 = future_date(20)
        d2 = future_date(40)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cm = make_cm(tmp, [{
                "origin": "PEK", "destination": "SHA", "departure_date": d1,
                "providers": ["airchina"], "cabin": "economy", "passengers": 1, "target_price": 700,
            }], providers=("airchina",))
            cfg = cm.load()
            repo = PriceRepository(cfg.database_path)
            repo.initialize()
            rs = make_route_service(cm, repo)

            cur_price = [650.0]

            async def fake_inspect(route_arg, **_kw):
                return ac_report([ac_offer(reference_fare=cur_price[0], departure_date=route_arg.departure_date)])

            qs = QueryService(
                config_manager=cm, repository=repo, run_lock=threading.Lock(),
                get_config=lambda: cm.load(), refresh_config=lambda: None,
            )
            tick = [0]

            def now_iso():
                tick[0] += 1
                return (datetime(2026, 12, 26, 0, 0, tzinfo=timezone.utc) + timedelta(minutes=tick[0])).strftime("%Y-%m-%dT%H:%M:%SZ")

            qs._now_iso = now_iso
            with patch.object(QueryService, "inspect_airchina_experiment", side_effect=fake_inspect):
                r1 = asyncio.run(qs.run_once(provider_filter="airchina"))
                self.assertEqual(1, r1["saved"])
                old_route = cm.load().routes[0]
                rs.upsert_route({
                    "origin": "PEK", "destination": "SHA", "departure_date": d2,
                    "providers": ["airchina"], "cabin": "economy", "passengers": 1, "target_price": 700,
                    "previous_route_key": old_route.route_key,
                })
                cur_price[0] = 600.0
                r2 = asyncio.run(qs.run_once(provider_filter="airchina"))
                self.assertEqual(1, r2["saved"])

            new_route = cm.load().routes[0]
            snapshots = repo.fetch_recent_snapshots_per_route(per_pair_limit=4)
            payload = _dashboard(cm.load(), snapshots, last_run_summary=r2)
            task = next(t for t in payload["tasks"] if t["route_key"] == new_route.route_key)
            self.assertEqual(600, task["latest_price"])
            self.assertEqual(650, task["previous_price"])
            self.assertIsNone(task["latest_price_delta_amount"])
            self.assertIsNone(task["latest_price_delta_direction"])
            self.assertFalse(task["price_scope_changed"])
            self.assertFalse(task["date_snapshot_mismatch"])
            self.assertEqual("starting_fare", task["price_kind"])
            self.assertFalse(task["target_price_hit"])
            self.assertTrue(task["target_price_reference_below"])

            changes = payload["run_feedback"]["changes"]
            self.assertEqual(0, changes["counts"]["down"])
            self.assertEqual(0, changes["counts"]["up"])
            item = next(i for i in changes["items"] if i["route_key"] == new_route.route_key)
            self.assertEqual("incomparable", item["direction"])
            self.assertIsNone(item["delta_amount"])
            self.assertEqual("starting_fare", item["price_kind"])
            self.assertIs(item["quote_terms"]["tax_included"], False)

    def test_previous_date_mismatch_nulls_delta_even_when_scope_differs(self) -> None:
        d2 = future_date(40)
        route = RouteQuery("PEK", "SHA", d2, providers=["ctrip"])
        terms_old = quote_terms("ctrip", 1, tax_included=True, price_basis="per_person", priced_passengers=1)
        terms_new = quote_terms("ctrip", 1, tax_included=False, price_basis="per_person")
        snapshots = [
            _row_snapshot(route, "ctrip", 500, terms=terms_old, dep_date=future_date(20), observed="2026-12-20T10:00:00Z"),
            _row_snapshot(route, "ctrip", 480, terms=terms_new, kind="starting_fare", dep_date=d2, observed="2026-12-21T10:00:00Z"),
        ]
        summary = {
            "errors": [],
            "saved_pairs": [{
                "provider": "ctrip", "route_key": route.route_key, "price": 480,
                "quote_terms": terms_new, "price_kind": "starting_fare",
            }],
        }
        cfg = SimpleNamespace(
            routes=[route], providers={"ctrip": SimpleNamespace(enabled=True)},
            default_currency="CNY", timezone="Asia/Shanghai",
        )
        payload = _dashboard(cfg, snapshots, last_run_summary=summary)
        task = payload["tasks"][0]
        self.assertFalse(task["date_snapshot_mismatch"])
        self.assertFalse(task["price_scope_changed"])
        self.assertIsNone(task["latest_price_delta_amount"])
        self.assertIsNone(task["latest_price_delta_direction"])
        self.assertEqual(0, payload["run_feedback"]["changes"]["counts"]["down"])
        self.assertEqual(1, payload["run_feedback"]["changes"]["counts"]["incomparable"])

        single = _dashboard(cfg, snapshots[1:], last_run_summary={"errors": []})["tasks"][0]
        self.assertIsNone(single["latest_price_delta_amount"])
        self.assertEqual("new", single["latest_price_delta_direction"])
        self.assertFalse(single["price_scope_changed"])

    def test_build_task_groups_excludes_date_snapshot_mismatch_from_priced_and_best(self) -> None:
        d2 = future_date(40)
        r_new = RouteQuery("PEK", "SHA", d2, providers=["ctrip"], group_id="g1", group_label="G")
        terms = quote_terms("ctrip", 1, tax_included=True, price_basis="per_person", priced_passengers=1)
        only_old = _dashboard(
            SimpleNamespace(
                routes=[r_new], providers={"ctrip": SimpleNamespace(enabled=True)},
                default_currency="CNY", timezone="Asia/Shanghai",
            ),
            [_row_snapshot(r_new, "ctrip", 500, terms=terms, dep_date=future_date(20))],
        )["tasks"][0]
        self.assertTrue(only_old["date_snapshot_mismatch"])
        g = build_task_groups([only_old])[0]
        self.assertEqual(0, g["priced_count"])
        self.assertIsNone(g["lowest_price"])
        self.assertIsNone(g["lowest_route_display"])
        self.assertFalse(g["lowest_price_comparable"])

        r_other = RouteQuery("PKX", "PVG", d2, providers=["ctrip"], group_id="g1", group_label="G")
        other_task = _dashboard(
            SimpleNamespace(
                routes=[r_other], providers={"ctrip": SimpleNamespace(enabled=True)},
                default_currency="CNY", timezone="Asia/Shanghai",
            ),
            [_row_snapshot(r_other, "ctrip", 800, terms=terms, dep_date=d2)],
        )["tasks"][0]
        g2 = build_task_groups([only_old, other_task])[0]
        self.assertEqual(1, g2["priced_count"])
        self.assertEqual(800, g2["lowest_price"])
        self.assertEqual(other_task["route_display"], g2["lowest_route_display"])


class RoutePriceHistoryBaselineTests(unittest.TestCase):
    def _history(self, rows_spec: list[tuple], route_days: int = 30):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cm = make_cm(tmp, [{
                "origin": "PEK", "destination": "SHA", "departure_date": future_date(route_days),
                "providers": ["ctrip"], "cabin": "economy", "passengers": 1,
            }], providers=("ctrip",))
            cfg = cm.load()
            repo = PriceRepository(cfg.database_path)
            repo.initialize()
            route = cm.load().routes[0]
            base_dt = datetime.now(timezone.utc) - timedelta(hours=5)
            for i, (price, dep_days, tax, basis) in enumerate(rows_spec):
                obs = (base_dt + timedelta(minutes=i * 5)).isoformat()
                terms = quote_terms("ctrip", 1, tax_included=tax, price_basis=basis)
                repo.insert_snapshot(PriceSnapshot(
                    provider="ctrip", route_key=route.route_key, origin=route.origin, destination=route.destination,
                    departure_date=future_date(dep_days) if dep_days is not None else None,
                    return_date=None, cabin=route.cabin, passengers=route.passengers,
                    currency="CNY", price=price, observed_at=obs, scraped_at=obs, notes=[],
                    raw_payload={"quote_terms": terms, "price_kind": "quote"},
                ))
            app = FlightPriceApplication.__new__(FlightPriceApplication)
            app.config = replace(cm.load(), routes=[route])
            app.repository = repo
            return app.route_price_history(route.route_key, provider="ctrip")

    def test_latest_tax_none_point_does_not_shift_baseline(self) -> None:
        prices = [800, 780, 790, 770, 760]
        rows = [(p, 30, True, "per_person") for p in prices] + [(700, 30, None, "per_person")]
        h = self._history(rows)
        self.assertEqual(6, len(h["points"]))
        self.assertEqual([True, True, True, True, True, False], [p["in_scope"] for p in h["points"]])
        for p in h["points"]:
            self.assertIn("price_scope_label", p)
            self.assertIn("departure_date", p)
        stats = h["stats"]
        self.assertEqual(5, stats["count"])
        self.assertEqual(1, stats["excluded_count"])
        self.assertEqual(760.0, stats["min_price"])
        self.assertEqual(800.0, stats["max_price"])
        self.assertEqual(760.0, stats["latest_price"])
        self.assertEqual("每成人含税价", stats["scope_label"])

    def test_latest_old_date_anomalous_point_does_not_zero_out_stats(self) -> None:
        prices = [800, 780, 790, 770, 760]
        rows = [(p, 30, True, "per_person") for p in prices] + [(690, 10, None, "party_total")]
        h = self._history(rows)
        self.assertEqual([True, True, True, True, True, False], [p["in_scope"] for p in h["points"]])
        stats = h["stats"]
        self.assertEqual(5, stats["count"])
        self.assertGreaterEqual(stats["count"], 1)
        self.assertEqual(1, stats["excluded_count"])
        self.assertEqual(760.0, stats["min_price"])
        self.assertEqual(800.0, stats["max_price"])
        self.assertEqual(760.0, stats["latest_price"])
        self.assertEqual("每成人含税价", stats["scope_label"])

    def test_fallback_to_latest_date_ok_when_all_tax_none(self) -> None:
        rows = [(800, 30, None, "per_person"), (790, 30, None, "per_person"), (780, 30, None, "per_person")]
        h = self._history(rows)
        self.assertEqual([True, True, True], [p["in_scope"] for p in h["points"]])
        self.assertEqual(3, h["stats"]["count"])
        self.assertEqual(780.0, h["stats"]["latest_price"])

    def test_no_date_ok_points_all_excluded(self) -> None:
        rows = [(800, 10, True, "per_person"), (790, 12, True, "per_person")]
        h = self._history(rows, route_days=30)
        self.assertEqual([False, False], [p["in_scope"] for p in h["points"]])
        self.assertEqual(0, h["stats"]["count"])
        self.assertEqual(2, h["stats"]["excluded_count"])
        self.assertIsNone(h["stats"]["latest_price"])


class AirChinaPriceKindAndTargetTests(unittest.TestCase):
    def test_task_price_kind_and_feedback_quote_terms_fields(self) -> None:
        route = RouteQuery("PEK", "SHA", future_date(30), providers=["airchina"])
        terms = quote_terms("airchina", 1, tax_included=False, price_basis="per_person", priced_passengers=1)
        prev_terms = quote_terms("airchina", 1, tax_included=True, price_basis="per_person")
        snapshots = [
            _row_snapshot(route, "airchina", 700, terms=prev_terms, kind="quote", observed="2026-12-20T10:00:00Z"),
            _row_snapshot(route, "airchina", 620, terms=terms, kind="starting_fare", observed="2026-12-21T10:00:00Z"),
        ]
        cfg = SimpleNamespace(
            routes=[route], providers={"airchina": SimpleNamespace(enabled=True)},
            default_currency="CNY", timezone="Asia/Shanghai",
        )
        summary = {
            "errors": [],
            "saved_pairs": [{
                "provider": "airchina", "route_key": route.route_key, "price": 620,
                "quote_terms": terms, "price_kind": "starting_fare",
            }],
        }
        payload = _dashboard(cfg, snapshots, last_run_summary=summary)
        task = payload["tasks"][0]
        self.assertEqual("starting_fare", task["price_kind"])
        self.assertIs(task["quote_terms"]["tax_included"], False)
        item = payload["run_feedback"]["changes"]["items"][0]
        self.assertEqual("starting_fare", item["price_kind"])
        self.assertEqual(terms, item["quote_terms"])
        self.assertEqual("incomparable", item["direction"])
        self.assertEqual(0, payload["run_feedback"]["changes"]["counts"]["down"])

        legacy_airchina = _row_snapshot(route, "airchina", 590, terms=None, kind=None)
        legacy_airchina["raw_payload"] = {}
        legacy_task = _dashboard(cfg, [legacy_airchina])["tasks"][0]
        self.assertIsNone(legacy_task["price_kind"])

    def test_airchina_legacy_snapshot_never_target_hit_even_if_terms_claim_taxed(self) -> None:
        route = RouteQuery("PEK", "SHA", future_date(30), providers=["airchina"], target_price=600)
        cfg = SimpleNamespace(
            routes=[route], providers={"airchina": SimpleNamespace(enabled=True)},
            default_currency="CNY", timezone="Asia/Shanghai",
        )
        weird_terms = quote_terms("airchina", 1, tax_included=True, price_basis="per_person")
        for snap in (
            _row_snapshot(route, "airchina", 590, terms=None, kind=None),
            _row_snapshot(route, "airchina", 590, terms=weird_terms, kind=None),
        ):
            with self.subTest(raw=snap["raw_payload"]):
                t = _dashboard(cfg, [snap])["tasks"][0]
                self.assertFalse(t["target_price_hit"])
                self.assertTrue(t["target_price_reference_below"])
                self.assertIn("机建燃油另计", t["target_price_scope_note"])


class HitTargetAndMacosFooterTests(unittest.TestCase):
    def test_cross_scope_price_rise_never_hits_target(self) -> None:
        route = RouteQuery("PEK", "SHA", future_date(30), providers=["ctrip"], target_price=1500)
        pair = {
            "provider": "ctrip", "route_key": route.route_key, "price": 1200,
            "quote_terms": quote_terms("ctrip", 1, tax_included=True, price_basis="party_total", priced_passengers=1),
            "prior_quote_terms": quote_terms("ctrip", 1, tax_included=True, price_basis="per_person", priced_passengers=1),
        }
        with _NotifyHarness() as h:
            res = h.dispatch(route, [pair], {(route.route_key, "ctrip"): 500.0})
            self.assertEqual({"sent": [], "errors": []}, res)
            self.assertEqual([], h.messages())

        route2 = RouteQuery("PEK", "SHA", future_date(31), providers=["ctrip"], target_price=1000)
        pair2 = {
            "provider": "ctrip", "route_key": route2.route_key, "price": 900,
            "quote_terms": quote_terms("ctrip", 1, tax_included=True, price_basis="per_person"),
            "prior_quote_terms": quote_terms("ctrip", 1, tax_included=None, price_basis="per_person"),
        }
        with _NotifyHarness() as h:
            res = h.dispatch(route2, [pair2], {(route2.route_key, "ctrip"): 500.0})
            self.assertEqual({"sent": [], "errors": []}, res)
            self.assertEqual([], h.messages())

    def test_same_scope_tax_inclusive_drop_to_target_sends_hit(self) -> None:
        route = RouteQuery("PEK", "SHA", future_date(30), providers=["ctrip"], target_price=650)
        terms = quote_terms("ctrip", 1, tax_included=True, price_basis="per_person")
        pair = {
            "provider": "ctrip", "route_key": route.route_key, "price": 620,
            "quote_terms": terms, "prior_quote_terms": dict(terms),
        }
        with _NotifyHarness() as h:
            res = h.dispatch(route, [pair], {(route.route_key, "ctrip"): 700.0})
            self.assertEqual(["bark", "webhook", "macos"], res["sent"])
            for title, body in h.messages():
                self.assertIn("达标", title)
                self.assertIn("已达目标 ¥650", body)
                self.assertIn("较上次降 ¥80", body)

    def test_airchina_missing_terms_reference_alert_never_says_hit(self) -> None:
        route = RouteQuery("PEK", "SHA", future_date(30), providers=["airchina"], target_price=600)
        pair = {
            "provider": "airchina", "route_key": route.route_key, "price": 590,
            "quote_terms": None, "price_kind": None,
        }
        with _NotifyHarness() as h:
            res = h.dispatch(route, [pair], {(route.route_key, "airchina"): 620.0})
            self.assertEqual(["bark", "webhook", "macos"], res["sent"])
            for title, body in h.messages():
                self.assertEqual("机票价格参考提醒", title)
                self.assertNotIn("达标", title)
                self.assertIn("参考价低于目标", body)
                self.assertIn("不含税起价", body)
                self.assertIn("机建燃油另计", body)
                self.assertNotIn("已达目标", body)
                self.assertNotIn("达标", body)

    def test_macos_footer_counts_route_alerts_and_keeps_tax_tag_whole(self) -> None:
        origins = ["PEK", "SHA", "CAN", "SZX", "CTU", "XIY", "HGH", "NKG"]
        routes = [RouteQuery(o, "BJS" if o != "PEK" else "SHA", future_date(30), providers=["airchina"], target_price=800) for o in origins]
        terms = quote_terms("airchina", 1, tax_included=False, price_basis="per_person")
        pairs = [
            {"provider": "airchina", "route_key": r.route_key, "price": 600, "quote_terms": terms, "price_kind": "starting_fare"}
            for r in routes
        ]
        prior = {(r.route_key, "airchina"): None for r in routes}
        with _NotifyHarness() as h:
            res = h.dispatch(routes, pairs, prior)
            self.assertIn("macos", res["sent"])
            bodies = [b for t, b in h.messages() if t == "机票价格参考提醒" and "…共" in b]
            self.assertEqual(1, len(bodies))
            mac_body = bodies[0]
            self.assertLessEqual(len(mac_body), 200)
            self.assertTrue(mac_body.endswith("…共 8 条，详见报告"), mac_body)
            bark_body = [p["body"] for p in h.posts if "title" in p][0]
            kept = mac_body.splitlines()[:-1]
            self.assertTrue(1 <= len(kept) <= 3)
            for line in kept:
                self.assertIn(line, bark_body.splitlines())
                self.assertIn("（不含税起价，机建燃油另计）", line)

        long_line = "PEK→SHA（超长航线说明文字" + "甲" * 170 + "）国航 ¥600（不含税起价，机建燃油另计）：参考价低于目标 ¥800（未含税费）"
        body = "\n".join([long_line, long_line, long_line])
        out = _macos_notification_body(body, limit=200)
        self.assertLessEqual(len(out), 200)
        self.assertIn("（不含税起价，机建燃油另计）", out)
        self.assertTrue(out.endswith("…共 3 条，详见报告"), out)


class RateLimitRetrySecondsTests(unittest.TestCase):
    def test_policy_pause_reasons_and_decay(self) -> None:
        now = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
        entry = {
            "retry_after_seconds": 60,
            "observed_at": (now - timedelta(seconds=20)).isoformat(),
        }
        self.assertEqual(
            0,
            resolve_rate_limit_retry_seconds(
                entry, "rate_limit_wait", "rate_limit",
                {"paused": True, "pause_reason": "verify_required", "retry_after_seconds": 90},
                now=now,
            ),
        )
        self.assertEqual(
            0,
            resolve_rate_limit_retry_seconds(
                entry, "rate_limit_wait", "rate_limit",
                {"paused": True, "pause_reason": "manual", "retry_after_seconds": 90},
                now=now,
            ),
        )
        self.assertEqual(
            37,
            resolve_rate_limit_retry_seconds(
                entry, "rate_limit_wait", "rate_limit",
                {"paused": True, "pause_reason": "rate_limited", "retry_after_seconds": 37},
                now=now,
            ),
        )
        self.assertEqual(
            0,
            resolve_rate_limit_retry_seconds(
                entry, "rate_limit_wait", "rate_limit",
                {"paused": False, "pause_reason": "rate_limited", "retry_after_seconds": 37},
                now=now,
            ),
        )
        self.assertEqual(40, resolve_rate_limit_retry_seconds(entry, "rate_limit_wait", "rate_limit", None, now=now))
        self.assertEqual(
            60,
            resolve_rate_limit_retry_seconds(
                entry, "retry_once", "verify",
                {"paused": True, "pause_reason": "verify_required", "retry_after_seconds": 90},
                now=now,
            ),
        )


class TailCallbackPreservesRunSummaryTests(unittest.TestCase):
    def test_route_error_details_and_standard_keys_survive_tail_on_finished(self) -> None:
        d1 = future_date(20)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cm = make_cm(tmp, [], providers=("ctrip", "airchina"))
            cfg = cm.load()
            repo = PriceRepository(cfg.database_path)
            repo.initialize()

            rk = "PEK|SHA|" + d1 + "||economy|any|1"
            details = {
                f"airchina::{rk}": {
                    "message": "国航安全验证未通过，需要人工在浏览器完成验证后重试",
                    "last_error": "国航安全验证未通过",
                    "error_kind": "verify",
                    "recovery_mode": "verify_in_session",
                    "retry_after_seconds": 0,
                    "observed_at": "2026-12-26T01:00:00Z",
                },
            }
            initial = {
                "running": False,
                "saved": 7,
                "errors": ["国航安全验证未通过，需要人工在浏览器完成验证后重试"],
                "last_error": "国航安全验证未通过",
                "completed_targets": 2,
                "total_targets": 5,
                "started_at": "2026-12-26T00:55:00Z",
                "finished_at": "2026-12-26T01:00:00Z",
                "route_error_details": details,
                "saved_pairs": [{"provider": "ctrip", "route_key": "r", "price": 500}],
            }

            app = FlightPriceApplication.__new__(FlightPriceApplication)
            app.run_summary = RunSummaryStore()
            app.run_summary.set(initial)
            app.summary_store = app.run_summary

            manager = TailDiscoveryManager(
                config=cfg,
                config_manager=cm,
                repository=repo,
                run_lock=threading.Lock(),
                safe_batch_size=3,
                on_finished=app._mark_run_summary_finished,
            )
            fake_service = SimpleNamespace(
                run=AsyncMock(return_value={"running": False, "saved": 4, "errors": ["尾段某城查询超时"]}),
            )
            with patch.object(manager, "make_service", return_value=fake_service):
                tail_summary = asyncio.run(manager.run_tail_discovery({"provider": "ctrip", "candidates": ["SHA"]}))
            self.assertEqual(4, tail_summary["saved"])
            fake_service.run.assert_awaited_once()

            after = app.summary_store.get()
            self.assertEqual(initial, after)
            self.assertEqual(details, after["route_error_details"])
            self.assertEqual(5, after["total_targets"])
            self.assertEqual("2026-12-26T00:55:00Z", after["started_at"])
            self.assertEqual("国航安全验证未通过", after["last_error"])
            self.assertEqual("国航安全验证未通过", after["route_error_details"][f"airchina::{rk}"]["last_error"])

            app._mark_run_summary_finished(saved=4, errors=[])
            self.assertEqual(initial, app.summary_store.get())


class OutcomeFieldsAndAnalyzerGroupingTests(unittest.TestCase):
    def test_outcome_economy_plus_actual_cabin_and_clean_airports_in_dashboard(self) -> None:
        fut = future_date(30)
        route_ep = RouteQuery("PEK", "SHA", fut, providers=["airchina"], cabin="economy_plus", target_price=700)
        offers = [
            ac_offer(cabin="economy", reference_fare=620.0),
            ac_offer(cabin="premium_economy", reference_fare=680.0, flight_no="CA1502", departure_time="09:00"),
        ]
        out = airchina.outcome_from_inspection_report(route_ep, ac_report(offers))
        self.assertEqual(620.0, out.price)
        self.assertEqual("economy", out.flight_details[0]["cabin"])
        self.assertEqual("economy", out.extra_payload["cabin"])
        self.assertEqual("PEK", out.flight_details[0]["departure_airport"])
        self.assertEqual("SHA", out.flight_details[0]["arrival_airport"])
        self.assertNotIn("PEK T3", out.row_text)
        self.assertNotIn("SHA T2", out.row_text)
        self.assertIn("| PEK |", out.row_text)
        self.assertIn("| SHA |", out.row_text)

        raw_payload = dict(
            out.extra_payload,
            search_url=out.final_url,
            final_url=out.final_url,
            title=out.title,
            best_offer={"price": out.price, "departure_time": out.departure_time, "row_text": out.row_text},
            flight_details=out.flight_details,
        )
        snap = {
            "provider": "airchina", "route_key": route_ep.route_key, "departure_date": fut,
            "price": out.price, "currency": "CNY",
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "scraped_at": datetime.now(timezone.utc).isoformat(),
            "raw_payload": json.dumps(raw_payload, ensure_ascii=False),
        }
        cfg = SimpleNamespace(
            routes=[route_ep], providers={"airchina": SimpleNamespace(enabled=True)},
            default_currency="CNY", timezone="Asia/Shanghai",
        )
        task = _dashboard(cfg, [snap])["tasks"][0]
        self.assertEqual("PEK", task["lowest_departure_airport"])
        self.assertEqual("SHA", task["lowest_arrival_airport"])
        self.assertEqual("CA1501", task["lowest_flight_no"])
        self.assertEqual("08:00", task["lowest_departure_time"])
        self.assertEqual("10:15", task["lowest_arrival_time"])
        self.assertEqual("PEK", task["lowest_flight_details"][0]["departure_airport"])
        self.assertEqual("SHA", task["lowest_flight_details"][0]["arrival_airport"])
        self.assertEqual("economy", task["lowest_flight_details"][0]["cabin"])
        self.assertEqual("starting_fare", task["price_kind"])
        self.assertFalse(task["target_price_hit"])
        self.assertTrue(task["target_price_reference_below"])

    def test_offer_cabin_none_never_passes_cabin_filter(self) -> None:
        fut = future_date(30)
        route_biz = RouteQuery("PEK", "SHA", fut, providers=["airchina"], cabin="business")
        offers = [
            ac_offer(cabin=None, reference_fare=550.0, flight_no="CA9999"),
            ac_offer(cabin="business", reference_fare=1200.0),
        ]
        out = airchina.outcome_from_inspection_report(route_biz, ac_report(offers))
        self.assertEqual(1200.0, out.price)
        self.assertEqual("business", out.flight_details[0]["cabin"])
        self.assertEqual("business", out.extra_payload["cabin"])
        self.assertEqual(1, out.extra_payload["alternatives_count"])

        with self.assertRaises(RuntimeError):
            airchina.outcome_from_inspection_report(
                route_biz, ac_report([ac_offer(cabin=None, reference_fare=550.0)]),
            )
        with self.assertRaises(RuntimeError):
            airchina.outcome_from_inspection_report(
                route_biz, ac_report([ac_offer(cabin="", reference_fare=550.0)]),
            )

    def test_analyzer_separates_price_basis_and_non_per_person_starting_label(self) -> None:
        scope_party = extract_quote_scope({
            "quote_terms": quote_terms("ctrip", 2, tax_included=False, price_basis="party_total"),
            "price_kind": "starting_fare",
        })
        self.assertEqual("不含税起价", price_scope_label(scope_party, provider="ctrip"))
        self.assertNotIn("每成人", price_scope_label(scope_party, provider="ctrip"))
        scope_person = extract_quote_scope({
            "quote_terms": quote_terms("ctrip", 1, tax_included=False, price_basis="per_person"),
            "price_kind": "starting_fare",
        })
        self.assertEqual("每成人不含税起价", price_scope_label(scope_person, provider="ctrip"))

        specs = [
            (1600, "party_total"),
            (1650, "total"),
            (1700, "party_total"),
            (800, "per_person"),
        ]
        rows = []
        for i, (price, basis) in enumerate(specs):
            terms = quote_terms("ctrip", 2 if basis == "party_total" else 1, tax_included=True, price_basis=basis)
            raw_row = {"provider": "ctrip", "price": price, "raw_payload": {"quote_terms": terms}}
            rows.append({
                "provider": "ctrip", "route_key": "R", "currency": "CNY", "price": price,
                "observed_at": f"2026-12-26T0{i}:00:00Z",
                **flat_quote_scope_fields(raw_row),
            })
        with tempfile.TemporaryDirectory() as td:
            analyzer = PriceAnalyzer(Path(td))
            summary = analyzer.summarize(pd.DataFrame(rows))
            self.assertEqual(3, len(summary))
            self.assertIn("price_scope_label", summary.columns)
            self.assertIn("price_basis", summary.columns)
            party_row = summary[summary["price_basis"] == "party_total"].iloc[0]
            total_row = summary[summary["price_basis"] == "total"].iloc[0]
            person_row = summary[summary["price_basis"] == "per_person"].iloc[0]
            self.assertEqual(2, party_row["sample_count"])
            self.assertEqual(1600.0, party_row["min_price"])
            self.assertEqual(1700.0, party_row["max_price"])
            self.assertEqual(1, total_row["sample_count"])
            self.assertEqual(1650.0, total_row["min_price"])
            self.assertEqual(1, person_row["sample_count"])
            self.assertEqual("每成人含税价", person_row["price_scope_label"])

            md_path = analyzer.build_markdown_report(pd.DataFrame(rows), summary)
            md = md_path.read_text(encoding="utf-8")
            self.assertIn("## Summary", md)
            self.assertIn("## Lowest Price By Provider", md)
            self.assertIn("price_basis", md)
            lowest_section = md.split("## Lowest Price By Provider", 1)[1]
            lowest_lines = [line for line in lowest_section.splitlines() if line.startswith("| ctrip")]
            self.assertEqual(3, len(lowest_lines))

    def test_report_service_csv_and_markdown_separate_same_label_basis(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cm = make_cm(tmp, [], providers=("ctrip",))
            cfg = cm.load()
            repo = PriceRepository(cfg.database_path)
            repo.initialize()
            fut = future_date(30)
            route = RouteQuery("PEK", "SHA", fut, providers=["ctrip"])
            specs = [(1600, "party_total", "starting_fare"), (1650, "total", "starting_fare"), (620, "per_person", "starting_fare")]
            for i, (price, basis, kind) in enumerate(specs):
                tax = False
                terms = quote_terms("ctrip", 1, tax_included=tax, price_basis=basis)
                raw = {"quote_terms": terms, "price_kind": kind}
                repo.insert_snapshot(PriceSnapshot(
                    provider="ctrip", route_key=route.route_key, origin="PEK", destination="SHA",
                    departure_date=fut, return_date=None, cabin="economy", passengers=1,
                    currency="CNY", price=price, observed_at=f"2026-12-26T0{i}:00:00Z",
                    scraped_at=f"2026-12-26T0{i}:00:00Z", notes=[], raw_payload=raw,
                ))
            paths = ReportService(config=cfg, repository=repo).report(route_key=route.route_key, provider="ctrip")
            with open(paths["csv_path"], encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                fields = list(reader.fieldnames or [])
                csv_rows = list(reader)
            for col in ("price_kind", "tax_included", "price_basis", "price_scope_label"):
                self.assertIn(col, fields)
            self.assertEqual(3, len(csv_rows))
            labels = {r["price_basis"]: r["price_scope_label"] for r in csv_rows}
            self.assertEqual("不含税起价", labels["party_total"])
            self.assertEqual("不含税起价", labels["total"])
            self.assertEqual("每成人不含税起价", labels["per_person"])

            md = Path(paths["markdown_path"]).read_text(encoding="utf-8")
            summary_section = md.split("## Summary", 1)[1].split("## Lowest Price By Provider", 1)[0]
            party_lines = [line for line in summary_section.splitlines() if line.startswith("|") and "party_total" in line]
            total_lines = [line for line in summary_section.splitlines() if line.startswith("|") and "| total " in line]
            self.assertEqual(1, len(party_lines))
            self.assertEqual(1, len(total_lines))


if __name__ == "__main__":
    unittest.main()

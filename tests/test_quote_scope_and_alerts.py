import itertools
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core.config_manager import RouteQuery
from domain.quotes import extract_quote_scope, quote_terms, same_quote_scope
from services import notification_service as notification_module
from services.notification_service import NotificationService
from web.dashboard_builder import build_dashboard_payload, build_run_feedback, build_task_groups


class ExtractQuoteScopeTests(unittest.TestCase):
    def test_extract_from_raw_payload_and_quote_terms(self) -> None:
        terms = quote_terms(
            "airchina", 1, "CNY",
            price_basis="per_person", tax_included=False, priced_passengers=1,
        )
        raw_payload = {"quote_terms": terms, "price_kind": "starting_fare"}
        expected = {
            "currency": "CNY",
            "price_basis": "per_person",
            "tax_included": False,
            "price_kind": "starting_fare",
        }
        self.assertEqual(expected, extract_quote_scope(raw_payload))
        direct = {**terms, "price_kind": "starting_fare"}
        self.assertEqual(expected, extract_quote_scope(direct))

    def test_extract_tax_included_strict_bool(self) -> None:
        for value, expected in [
            (True, True), (False, False), (None, None),
            (1, None), (0, None), ("true", None), ("false", None),
            ("unknown", None), ("", None), ([], None), ({}, None),
        ]:
            with self.subTest(tax_included=value):
                scope = extract_quote_scope({"tax_included": value})
                self.assertEqual(expected, scope["tax_included"])

    def test_extract_price_kind_defaults_and_normalization(self) -> None:
        self.assertIsNone(extract_quote_scope({})["price_kind"])
        self.assertIsNone(extract_quote_scope(None)["price_kind"])
        self.assertIsNone(extract_quote_scope({"price_kind": ""})["price_kind"])
        self.assertIsNone(extract_quote_scope({"price_kind": "   "})["price_kind"])
        self.assertIsNone(extract_quote_scope({"price_kind": None})["price_kind"])
        self.assertEqual("starting_fare", extract_quote_scope({"price_kind": " starting_fare "})["price_kind"])
        self.assertEqual("quote", extract_quote_scope({"quote_terms": {}, "price_kind": "quote"})["price_kind"])

    def test_extract_input_shapes(self) -> None:
        self.assertEqual(
            {"currency": None, "price_basis": None, "tax_included": None, "price_kind": None},
            extract_quote_scope(None),
        )
        self.assertEqual(
            {"currency": None, "price_basis": None, "tax_included": None, "price_kind": "starting_fare"},
            extract_quote_scope({"quote_terms": None, "price_kind": "starting_fare"}),
        )
        wrapped = {
            "raw_payload": json.dumps({
                "quote_terms": {"currency": "cny", "price_basis": "per_person", "tax_included": True},
                "price_kind": "quote",
            })
        }
        self.assertEqual(
            {"currency": "CNY", "price_basis": "per_person", "tax_included": True, "price_kind": "quote"},
            extract_quote_scope(wrapped),
        )
        self.assertEqual(
            {"currency": "CNY", "price_basis": None, "tax_included": False, "price_kind": "starting_fare"},
            extract_quote_scope({"currency": "CNY", "tax_included": False, "price_kind": "starting_fare"}),
        )


class SameQuoteScopeTruthTableTests(unittest.TestCase):
    def test_exhaustive_four_field_truth_table(self) -> None:
        tax_values = [True, False, None]
        basis_values = ["per_person", "party_total", "unknown", None]
        kind_values = [None, "quote", "starting_fare"]
        currency_values = ["CNY", "USD", None]
        # 108 left x 108 right = 11664 combinations across all four fields.
        combos = list(itertools.product(tax_values, basis_values, kind_values, currency_values))

        def oracle(a, b) -> bool:
            a_tax, a_basis, a_kind, a_cur = a
            b_tax, b_basis, b_kind, b_cur = b
            if a_cur is not None and b_cur is not None and a_cur != b_cur:
                return False
            a_basis_known = a_basis not in (None, "unknown")
            b_basis_known = b_basis not in (None, "unknown")
            if a_basis_known and b_basis_known and a_basis != b_basis:
                return False
            if a_tax != b_tax:
                return False
            a_kind_norm = "quote" if a_kind in (None, "quote") else a_kind
            b_kind_norm = "quote" if b_kind in (None, "quote") else b_kind
            return a_kind_norm == b_kind_norm

        for left in combos:
            for right in combos:
                left_input = {
                    "quote_terms": {
                        "tax_included": left[0], "price_basis": left[1], "currency": left[3],
                    },
                    "price_kind": left[2],
                }
                right_input = {
                    "quote_terms": {
                        "tax_included": right[0], "price_basis": right[1], "currency": right[3],
                    },
                    "price_kind": right[2],
                }
                expected = oracle(left, right)
                self.assertEqual(
                    expected, same_quote_scope(left_input, right_input),
                    msg=f"left={left} right={right}",
                )

    def test_representative_pairs(self) -> None:
        self.assertFalse(same_quote_scope({"tax_included": True}, {"tax_included": False}))
        self.assertFalse(same_quote_scope({"tax_included": True}, {"tax_included": None}))
        self.assertFalse(same_quote_scope({"tax_included": None}, {"tax_included": False}))
        self.assertTrue(same_quote_scope({"tax_included": None}, {"tax_included": None}))
        self.assertFalse(same_quote_scope({"price_basis": "per_person"}, {"price_basis": "party_total"}))
        self.assertTrue(same_quote_scope({"price_basis": "per_person"}, {"price_basis": "unknown"}))
        self.assertTrue(same_quote_scope({"price_basis": "unknown"}, {"price_basis": None}))
        self.assertFalse(same_quote_scope({"quote_terms": {}, "price_kind": "starting_fare"}, {"quote_terms": {}, "price_kind": "quote"}))
        self.assertFalse(same_quote_scope({"price_kind": "starting_fare"}, {}))
        self.assertTrue(same_quote_scope({}, {"quote_terms": None, "price_kind": "quote"}))
        self.assertFalse(same_quote_scope({"price_kind": "starting_fare"}, {"price_kind": "product_base_fare"}))
        self.assertTrue(same_quote_scope({"price_kind": "starting_fare"}, {"price_kind": "starting_fare"}))
        self.assertFalse(same_quote_scope({"currency": "CNY"}, {"currency": "USD"}))
        self.assertTrue(same_quote_scope({"currency": "CNY"}, {}))
        self.assertTrue(same_quote_scope(None, None))
        self.assertTrue(same_quote_scope({}, {}))
        self.assertTrue(same_quote_scope(
            {"quote_terms": quote_terms("airchina", 1, tax_included=False, price_basis="per_person"), "price_kind": "starting_fare"},
            {"currency": "CNY", "tax_included": False, "price_basis": "per_person", "price_kind": "starting_fare"},
        ))


def _snapshot(
    provider: str,
    route_key: str,
    price: float,
    *,
    terms: dict | None = None,
    price_kind: str | None = None,
    departure_date: str = "2099-06-01",
    observed_at: str = "2099-01-01T10:00:00Z",
) -> dict:
    raw: dict = {"search_url": "https://example.test/online/list/x"}
    if terms is not None:
        raw["quote_terms"] = terms
    if price_kind is not None:
        raw["price_kind"] = price_kind
    return {
        "provider": provider,
        "route_key": route_key,
        "departure_date": departure_date,
        "price": price,
        "currency": "CNY",
        "observed_at": observed_at,
        "scraped_at": observed_at,
        "raw_payload": raw,
    }


def _dashboard_for(
    *,
    provider: str = "airchina",
    snapshots: list[dict] | None = None,
    last_run_summary: dict | None = None,
    target_price: float | None = None,
    departure_date: str = "2099-06-01",
) -> dict:
    route = RouteQuery(
        origin="PEK", destination="SHA", departure_date=departure_date,
        providers=[provider], target_price=target_price,
    )
    config = SimpleNamespace(
        routes=[route],
        providers={provider: SimpleNamespace(enabled=True)},
        default_currency="CNY",
        timezone="Asia/Shanghai",
    )
    return build_dashboard_payload(
        config=config,
        routes=[],
        snapshots=snapshots or [],
        report_paths={},
        last_run_summary=last_run_summary if last_run_summary is not None else {"errors": []},
        auto_query_interval_hours=12,
        auto_query_min_gap_minutes=30,
    )


class DashboardQuoteScopeTests(unittest.TestCase):
    def test_tax_included_to_starting_fare_scope_change_nulls_delta(self) -> None:
        route_probe = _dashboard_for()["tasks"][0]
        key = route_probe["route_key"]
        terms_prev = quote_terms("airchina", 1, tax_included=True, price_basis="per_person")
        terms_cur = quote_terms("airchina", 1, tax_included=False, price_basis="per_person")
        payload = _dashboard_for(
            target_price=560,
            last_run_summary={
                "errors": [],
                "saved_pairs": [{
                    "provider": "airchina", "route_key": key, "price": 550,
                    "quote_terms": terms_cur, "price_kind": "starting_fare",
                    "prior_quote_terms": terms_prev, "prior_price_kind": None,
                }],
            },
            snapshots=[
                _snapshot("airchina", key, 600, terms=terms_prev, observed_at="2099-01-01T10:00:00Z"),
                _snapshot("airchina", key, 550, terms=terms_cur, price_kind="starting_fare", observed_at="2099-01-02T10:00:00Z"),
            ],
        )
        self.assertEqual([], payload["run_feedback"]["changes"]["top_down"])
        self.assertEqual(0, payload["run_feedback"]["changes"]["counts"]["down"])
        task = payload["tasks"][0]
        self.assertTrue(task["price_scope_changed"])
        self.assertIsNone(task["latest_price_delta_amount"])
        self.assertIsNone(task["latest_price_delta_direction"])
        self.assertEqual(600, task["previous_price"])
        self.assertEqual(550, task["latest_price"])
        self.assertEqual("每成人不含税起价", task["price_scope_label"])
        self.assertEqual("不含税起价口径，机建燃油另计", task["target_price_scope_note"])
        self.assertFalse(task["target_price_hit"])
        self.assertTrue(task["target_price_reference_below"])
        self.assertEqual("每成人不含税起价", payload["task_groups"][0]["tasks"][0]["price_scope_label"])

    def test_same_tax_exclusive_scope_computes_delta(self) -> None:
        key = _dashboard_for()["tasks"][0]["route_key"]
        terms = quote_terms("airchina", 1, tax_included=False, price_basis="per_person")
        task = _dashboard_for(
            snapshots=[
                _snapshot("airchina", key, 600, terms=terms, price_kind="starting_fare", observed_at="2099-01-01T10:00:00Z"),
                _snapshot("airchina", key, 550, terms=terms, price_kind="starting_fare", observed_at="2099-01-02T10:00:00Z"),
            ]
        )["tasks"][0]
        self.assertFalse(task["price_scope_changed"])
        self.assertEqual(-50, task["latest_price_delta_amount"])
        self.assertEqual("down", task["latest_price_delta_direction"])

    def test_legacy_snapshots_without_quote_terms_keep_delta(self) -> None:
        key = _dashboard_for(provider="ctrip")["tasks"][0]["route_key"]
        task = _dashboard_for(
            provider="ctrip",
            snapshots=[
                _snapshot("ctrip", key, 1200, observed_at="2099-01-01T10:00:00Z"),
                _snapshot("ctrip", key, 980, observed_at="2099-01-02T10:00:00Z"),
            ],
        )["tasks"][0]
        self.assertFalse(task["price_scope_changed"])
        self.assertEqual(-220, task["latest_price_delta_amount"])
        self.assertEqual("down", task["latest_price_delta_direction"])
        self.assertEqual("", task["price_scope_label"])
        self.assertEqual("", task["target_price_scope_note"])

    def test_date_snapshot_mismatch_keeps_price_scope_changed_false(self) -> None:
        key = _dashboard_for()["tasks"][0]["route_key"]
        terms_prev = quote_terms("airchina", 1, tax_included=True, price_basis="per_person")
        terms_cur = quote_terms("airchina", 1, tax_included=False, price_basis="per_person")
        task = _dashboard_for(
            target_price=600,
            departure_date="2099-06-01",
            snapshots=[
                _snapshot("airchina", key, 600, terms=terms_prev, departure_date="2099-01-01", observed_at="2099-01-01T10:00:00Z"),
                _snapshot("airchina", key, 550, terms=terms_cur, price_kind="starting_fare", departure_date="2099-01-01", observed_at="2099-01-02T10:00:00Z"),
            ],
        )["tasks"][0]
        self.assertTrue(task["date_snapshot_mismatch"])
        self.assertFalse(task["price_scope_changed"])
        self.assertIsNone(task["latest_price_delta_amount"])
        self.assertIsNone(task["latest_price_delta_direction"])
        self.assertFalse(task["target_price_hit"])

    def test_last_error_hides_display_snapshots_and_keeps_scope_unchanged(self) -> None:
        key = _dashboard_for()["tasks"][0]["route_key"]
        terms_prev = quote_terms("airchina", 1, tax_included=True, price_basis="per_person")
        terms_cur = quote_terms("airchina", 1, tax_included=False, price_basis="per_person")
        task = _dashboard_for(
            last_run_summary={"errors": [f"provider=airchina route={key} failed: 国航查询超时，可稍后重试"]},
            snapshots=[
                _snapshot("airchina", key, 600, terms=terms_prev, observed_at="2099-01-01T10:00:00Z"),
                _snapshot("airchina", key, 550, terms=terms_cur, price_kind="starting_fare", observed_at="2099-01-02T10:00:00Z"),
            ],
        )["tasks"][0]
        self.assertIsNotNone(task["last_error"])
        self.assertIsNone(task["previous_price"])
        self.assertFalse(task["price_scope_changed"])

    def test_price_scope_label_and_note_variants(self) -> None:
        cases = [
            ("ctrip", {"tax_included": False, "price_basis": "per_person"}, None, "不含税价", True),
            ("ctrip", {"tax_included": False, "price_basis": "per_person"}, "starting_fare", "每成人不含税起价", True),
            ("ctrip", {"tax_included": True, "price_basis": "per_person"}, None, "每成人含税价", False),
            ("ctrip", {"tax_included": True, "price_basis": "unknown"}, None, "含税价", False),
            ("ctrip", {"tax_included": None, "price_basis": "unknown"}, None, "", False),
        ]
        for provider, terms, kind, expected_label, has_note in cases:
            with self.subTest(terms=terms, kind=kind):
                key = _dashboard_for(provider=provider)["tasks"][0]["route_key"]
                task = _dashboard_for(
                    provider=provider,
                    snapshots=[_snapshot(provider, key, 500, terms=terms, price_kind=kind)],
                )["tasks"][0]
                self.assertEqual(expected_label, task["price_scope_label"])
                if has_note:
                    self.assertEqual("不含税起价口径，机建燃油另计", task["target_price_scope_note"])
                else:
                    self.assertEqual("", task["target_price_scope_note"])

        unqueried = _dashboard_for(provider="airchina", snapshots=[])["tasks"][0]
        self.assertEqual("每成人不含税起价", unqueried["price_scope_label"])
        self.assertTrue(unqueried["target_price_scope_note"])

    def test_run_feedback_current_stage_and_last_run_passthrough(self) -> None:
        payload = _dashboard_for(
            last_run_summary={"errors": [], "current_stage": "国航：正在加载航班列表"},
        )
        self.assertEqual("国航：正在加载航班列表", payload["run_feedback"]["progress"]["current_stage"])
        self.assertEqual("国航：正在加载航班列表", payload["last_run"]["current_stage"])

        empty_payload = _dashboard_for(last_run_summary={"errors": [], "current_stage": None})
        self.assertEqual("", empty_payload["run_feedback"]["progress"]["current_stage"])
        missing_payload = _dashboard_for(last_run_summary={"errors": []})
        self.assertEqual("", missing_payload["run_feedback"]["progress"]["current_stage"])

    def test_run_feedback_changes_exclude_cross_scope_and_date_mismatch(self) -> None:
        cross_key = _dashboard_for()["tasks"][0]["route_key"]
        terms_inc = quote_terms("airchina", 1, tax_included=True, price_basis="per_person")
        terms_exc = quote_terms("airchina", 1, tax_included=False, price_basis="per_person")
        pair_cross = f"airchina::{cross_key}"
        latest_by_pair = {
            pair_cross: _snapshot("airchina", cross_key, 550, terms=terms_exc, price_kind="starting_fare"),
            "ctrip::mismatch": {"price": 500, "currency": "CNY", "departure_date": "2099-01-01", "raw_payload": {}},
            "ctrip::ok": {"price": 550, "currency": "CNY", "departure_date": "2099-06-01", "raw_payload": {}},
        }
        previous_by_pair = {
            pair_cross: _snapshot("airchina", cross_key, 600, terms=terms_inc),
            "ctrip::mismatch": {"price": 620, "currency": "CNY", "departure_date": "2099-01-01"},
            "ctrip::ok": {"price": 620, "currency": "CNY", "departure_date": "2099-06-01"},
        }
        summary = {
            "saved_pairs": [
                {"provider": "airchina", "route_key": cross_key, "price": 550,
                 "quote_terms": terms_exc, "price_kind": "starting_fare",
                 "prior_quote_terms": terms_inc, "prior_price_kind": None},
                {"provider": "ctrip", "route_key": "mismatch", "price": 500},
                {"provider": "ctrip", "route_key": "ok", "price": 550},
            ]
        }
        feedback = build_run_feedback(
            latest_by_pair=latest_by_pair,
            previous_by_pair=previous_by_pair,
            last_run_summary=summary,
            route_departure_dates={cross_key: "2099-06-01", "mismatch": "2099-06-01", "ok": "2099-06-01"},
        )
        changes = feedback["changes"]
        self.assertEqual(3, changes["total_saved_pairs"])
        self.assertEqual(1, changes["counts"]["down"])
        self.assertEqual(2, changes["counts"]["incomparable"])
        self.assertEqual(["ctrip::ok"], [f"{i['provider']}::{i['route_key']}" for i in changes["top_down"]])
        self.assertEqual([], changes["top_up"])
        by_route = {item["route_key"]: item for item in changes["items"]}
        self.assertEqual("incomparable", by_route[cross_key]["direction"])
        self.assertIsNone(by_route[cross_key]["delta_amount"])
        self.assertTrue(by_route[cross_key]["price_scope_changed"])
        self.assertEqual("incomparable", by_route["mismatch"]["direction"])
        self.assertIsNone(by_route["mismatch"]["delta_amount"])
        self.assertTrue(by_route["mismatch"]["date_snapshot_mismatch"])

        same_scope_route_date_prev = dict(previous_by_pair)
        same_scope_route_date_prev["ctrip::ok"] = {"price": 620, "currency": "CNY", "departure_date": "2099-05-31"}
        relatest = dict(latest_by_pair)
        feedback_prev_date_differs = build_run_feedback(
            latest_by_pair=relatest,
            previous_by_pair=same_scope_route_date_prev,
            last_run_summary=summary,
            route_departure_dates={cross_key: "2099-06-01", "mismatch": "2099-06-01", "ok": "2099-06-01"},
        )
        self.assertEqual(0, feedback_prev_date_differs["changes"]["counts"]["down"])

        payload = _dashboard_for(
            target_price=None,
            last_run_summary={"errors": [], "saved_pairs": summary["saved_pairs"]},
            snapshots=[
                _snapshot("airchina", cross_key, 600, terms=terms_inc, observed_at="2099-01-01T10:00:00Z"),
                _snapshot("airchina", cross_key, 550, terms=terms_exc, price_kind="starting_fare", observed_at="2099-01-02T10:00:00Z"),
            ],
        )
        self.assertEqual([], payload["run_feedback"]["changes"]["top_down"])
        self.assertEqual(0, payload["run_feedback"]["changes"]["counts"]["down"])
        self.assertEqual(1, len(build_task_groups(payload["tasks"])))

    def test_build_run_feedback_simple_fixtures_unchanged(self) -> None:
        feedback = build_run_feedback(
            latest_by_pair={"ctrip::r1": {"price": 500, "currency": "CNY"}, "ctrip::r2": {"price": 700, "currency": "CNY"}},
            previous_by_pair={"ctrip::r1": {"price": 600, "currency": "CNY"}, "ctrip::r2": {"price": 650, "currency": "CNY"}},
            last_run_summary={"saved_pairs": [
                {"provider": "ctrip", "route_key": "r1", "price": 500},
                {"provider": "ctrip", "route_key": "r2", "price": 700},
            ]},
        )
        self.assertEqual({"down": 1, "up": 1, "same": 0, "new": 0, "incomparable": 0}, feedback["changes"]["counts"])
        self.assertEqual(-100, feedback["changes"]["top_down"][0]["delta_amount"])
        self.assertEqual(50, feedback["changes"]["top_up"][0]["delta_amount"])
        self.assertEqual("", feedback["progress"]["current_stage"])

    def test_task_groups_structure_unchanged_with_new_keys(self) -> None:
        payload = _dashboard_for(snapshots=[])
        groups = build_task_groups(payload["tasks"])
        self.assertEqual(1, len(groups))
        for field in ("group_id", "group_label", "route_count", "priced_count", "lowest_price", "lowest_price_comparable", "tasks"):
            self.assertIn(field, groups[0])


class _AlertHarness:
    def __init__(self) -> None:
        self.settings = {
            "enabled": True,
            "bark_url": "https://bark.example.test/key",
            "webhook_url": "https://hook.example.test/hook",
            "macos_notify": True,
            "notify_target_hit": True,
            "notify_price_drop": True,
            "min_drop_amount": 50,
        }
        self.posts: list[tuple[str, dict]] = []
        self.macos_commands: list[list[str]] = []
        self.service = NotificationService(config_manager=None)
        self.service.get_settings = lambda: dict(self.settings)  # type: ignore[method-assign]
        self.service._post_json = lambda url, payload: self.posts.append((url, payload))  # type: ignore[method-assign]

    def __enter__(self):
        self._patches = [
            patch.object(notification_module.sys, "platform", "darwin"),
            patch.object(
                notification_module.subprocess, "run",
                side_effect=lambda cmd, **_kw: self.macos_commands.append(list(cmd)),
            ),
        ]
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *_exc):
        for p in reversed(self._patches):
            p.stop()

    def dispatch(self, routes, saved_pairs, prior_prices):
        return self.service.dispatch_price_alerts(
            routes, {"saved_pairs": saved_pairs, "cancelled": False}, prior_prices,
        )

    def bodies(self) -> list[str]:
        texts = []
        for _url, payload in self.posts:
            texts.append(payload["body"])
            if "text" in payload:
                texts.append(payload["text"])
        for title, body in self.macos_messages():
            texts.append(body)
        return texts

    def titles(self) -> list[str]:
        values = [payload["title"] for _url, payload in self.posts]
        values.extend(title for title, _body in self.macos_messages())
        return values

    def macos_messages(self) -> list[tuple[str, str]]:
        messages = []
        for cmd in self.macos_commands:
            script = cmd[2]
            prefix = "display notification "
            middle = " with title "
            body_literal, title_literal = script[len(prefix):].split(middle, 1)
            messages.append((json.loads(title_literal), json.loads(body_literal)))
        return messages


class DispatchPriceAlertsScopeTests(unittest.TestCase):
    def test_cross_scope_drop_suppressed_entirely(self) -> None:
        route = RouteQuery("PEK", "SHA", "2099-06-01", providers=["airchina"], target_price=520)
        pair = {
            "provider": "airchina", "route_key": route.route_key, "price": 550, "observed_at": "2099-01-02T10:00:00Z",
            "quote_terms": quote_terms("airchina", 1, tax_included=False, price_basis="per_person"),
            "price_kind": "starting_fare",
            "prior_quote_terms": quote_terms("airchina", 1, tax_included=True, price_basis="per_person"),
            "prior_price_kind": None,
        }
        with _AlertHarness() as harness:
            result = harness.dispatch([route], [pair], {(route.route_key, "airchina"): 600.0})
            self.assertEqual({"sent": [], "errors": []}, result)
            self.assertEqual([], harness.posts)
            self.assertEqual([], harness.macos_commands)

    def test_cross_scope_reference_below_skips_previous_comparison_and_labels_body(self) -> None:
        for previous_price in (600.0, 500.0):
            with self.subTest(previous_price=previous_price):
                route = RouteQuery("PEK", "SHA", "2099-06-01", providers=["airchina"], target_price=560)
                pair = {
                    "provider": "airchina", "route_key": route.route_key, "price": 550,
                    "quote_terms": quote_terms("airchina", 1, tax_included=False, price_basis="per_person"),
                    "price_kind": "starting_fare",
                    "prior_quote_terms": quote_terms("airchina", 1, tax_included=True, price_basis="per_person"),
                    "prior_price_kind": None,
                }
                with _AlertHarness() as harness:
                    result = harness.dispatch([route], [pair], {(route.route_key, "airchina"): previous_price})
                    self.assertEqual(["bark", "webhook", "macos"], result["sent"])
                    self.assertEqual([], result["errors"])
                    for title in harness.titles():
                        self.assertEqual("机票价格参考提醒", title)
                        self.assertNotIn("达标", title)
                    bodies = harness.bodies()
                    self.assertEqual(4, len(bodies))
                    for body in bodies:
                        self.assertIn("参考价低于目标 ¥560（未含税费）", body)
                        self.assertIn("不含税起价", body)
                        self.assertIn("机建燃油另计", body)
                        self.assertIn("¥550（不含税起价，机建燃油另计）", body)
                        self.assertNotIn("已达目标", body)
                        self.assertNotIn("较上次降", body)

    def test_cross_scope_target_currency_still_enforced(self) -> None:
        route = RouteQuery(
            "PEK", "SHA", "2099-06-01", providers=["airchina"],
            target_price=560, target_currency="USD",
        )
        pair = {
            "provider": "airchina", "route_key": route.route_key, "price": 550,
            "quote_terms": quote_terms("airchina", 1, tax_included=False, price_basis="per_person"),
            "price_kind": "starting_fare",
            "prior_quote_terms": quote_terms("airchina", 1, tax_included=True, price_basis="per_person"),
            "prior_price_kind": None,
        }
        with _AlertHarness() as harness:
            result = harness.dispatch([route], [pair], {(route.route_key, "airchina"): 600.0})
            self.assertEqual({"sent": [], "errors": []}, result)

    def test_same_scope_tax_exclusive_drop_sends_with_labels(self) -> None:
        terms = quote_terms("airchina", 1, tax_included=False, price_basis="per_person")
        route = RouteQuery("PEK", "SHA", "2099-06-01", providers=["airchina"], target_price=520)
        pair = {
            "provider": "airchina", "route_key": route.route_key, "price": 550,
            "quote_terms": terms, "price_kind": "starting_fare",
            "prior_quote_terms": dict(terms), "prior_price_kind": "starting_fare",
        }
        with _AlertHarness() as harness:
            result = harness.dispatch([route], [pair], {(route.route_key, "airchina"): 600.0})
            self.assertEqual(["bark", "webhook", "macos"], result["sent"])
            for body in harness.bodies():
                self.assertIn("较上次降 ¥50", body)
                self.assertIn("不含税起价", body)
                self.assertIn("机建燃油另计", body)
                self.assertNotIn("已达目标", body)

    def test_airchina_provider_alone_triggers_tax_exclusive_wording(self) -> None:
        route = RouteQuery("PEK", "SHA", "2099-06-01", providers=["airchina"], target_price=600)
        pair = {"provider": "airchina", "route_key": route.route_key, "price": 590}
        with _AlertHarness() as harness:
            result = harness.dispatch([route], [pair], {(route.route_key, "airchina"): None})
            self.assertEqual(["bark", "webhook", "macos"], result["sent"])
            for title in harness.titles():
                self.assertEqual("机票价格参考提醒", title)
                self.assertNotIn("达标", title)
            for body in harness.bodies():
                self.assertIn("参考价低于目标", body)
                self.assertIn("不含税起价", body)
                self.assertIn("机建燃油另计", body)
                self.assertNotIn("已达目标", body)
                self.assertNotIn("达标", body)

        legacy_task = _dashboard_for(
            provider="airchina",
            target_price=600,
            departure_date="2099-06-01",
            snapshots=[_snapshot("airchina", route.route_key, 590, departure_date="2099-06-01")],
        )["tasks"][0]
        self.assertFalse(legacy_task["target_price_hit"])
        self.assertTrue(legacy_task["target_price_reference_below"])

    def test_starting_fare_vs_missing_prior_scope_suppresses_drop(self) -> None:
        route = RouteQuery("PEK", "SHA", "2099-06-01", providers=["airchina"], target_price=520)
        pair = {
            "provider": "airchina", "route_key": route.route_key, "price": 550,
            "quote_terms": None, "price_kind": "starting_fare",
            "prior_quote_terms": None, "prior_price_kind": None,
        }
        with _AlertHarness() as harness:
            result = harness.dispatch([route], [pair], {(route.route_key, "airchina"): 600.0})
            self.assertEqual({"sent": [], "errors": []}, result)

    def test_legacy_three_key_and_four_key_saved_pairs_compatible(self) -> None:
        route = RouteQuery("PEK", "SHA", "2099-06-01", providers=["ctrip"], target_price=650)
        legacy_three = {"provider": "ctrip", "route_key": route.route_key, "price": 620}
        legacy_four = {"provider": "ctrip", "route_key": route.route_key, "price": 620, "observed_at": "2099-01-02T10:00:00Z"}
        for pair in (legacy_three, legacy_four):
            with self.subTest(pair=pair), _AlertHarness() as harness:
                result = harness.dispatch([route], [pair], {(route.route_key, "ctrip"): 700.0})
                self.assertEqual(["bark", "webhook", "macos"], result["sent"])
                for body in harness.bodies():
                    self.assertIn("已达目标 ¥650", body)
                    self.assertIn("较上次降 ¥80", body)
                    self.assertIn("¥620：", body)
                    self.assertNotIn("不含税起价", body)

        with _AlertHarness() as harness:
            quiet = harness.dispatch([route], [legacy_three], {(route.route_key, "ctrip"): 620.0})
            self.assertEqual({"sent": [], "errors": []}, quiet)
            self.assertEqual([], harness.posts)


if __name__ == "__main__":
    unittest.main()

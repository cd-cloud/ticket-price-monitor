import json
import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from core.config_manager import RouteQuery
from domain.quotes import quote_terms, same_quote_scope
from services import notification_service as notification_module
from services.notification_service import NotificationService, _macos_notification_body
from web.dashboard_builder import build_dashboard_payload, build_run_feedback


def _future_date(days: int = 20) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def _cfg(routes, providers=("airchina", "ctrip")):
    return SimpleNamespace(
        routes=list(routes),
        providers={name: SimpleNamespace(enabled=True) for name in providers},
        default_currency="CNY",
        timezone="Asia/Shanghai",
    )


def _snap(provider, route_key, price, *, terms=None, kind=None, dep_date=None, observed="2099-01-01T10:00:00Z"):
    raw = {"search_url": "https://example.test/online/list/x"}
    if terms is not None:
        raw["quote_terms"] = terms
    if kind is not None:
        raw["price_kind"] = kind
    row = {
        "provider": provider,
        "route_key": route_key,
        "price": price,
        "currency": "CNY",
        "observed_at": observed,
        "scraped_at": observed,
        "raw_payload": raw,
    }
    if dep_date is not None:
        row["departure_date"] = dep_date
    return row


def _build(routes, snapshots, summary, providers=("airchina", "ctrip")):
    return build_dashboard_payload(
        config=_cfg(routes, providers),
        routes=[],
        snapshots=snapshots,
        report_paths={},
        last_run_summary=summary,
        auto_query_interval_hours=12,
        auto_query_min_gap_minutes=30,
    )


class StrictTaxScopeTests(unittest.TestCase):
    def test_tax_included_three_branch_matrix(self) -> None:
        values = [True, False, None]
        for left_tax in values:
            for right_tax in values:
                with self.subTest(left=left_tax, right=right_tax):
                    expected = left_tax is right_tax
                    self.assertEqual(
                        expected,
                        same_quote_scope(
                            {"quote_terms": {"tax_included": left_tax, "price_basis": "per_person"}},
                            {"quote_terms": {"tax_included": right_tax, "price_basis": "per_person"}},
                        ),
                    )
                    self.assertEqual(
                        expected,
                        same_quote_scope(
                            {"tax_included": left_tax},
                            {"tax_included": right_tax},
                        ),
                    )

    def test_price_basis_keeps_backward_compatible_unknown_handling(self) -> None:
        self.assertTrue(same_quote_scope(
            {"quote_terms": {"tax_included": None, "price_basis": "per_person"}},
            {"quote_terms": {"tax_included": None, "price_basis": "unknown"}},
        ))
        self.assertFalse(same_quote_scope(
            {"quote_terms": {"tax_included": None, "price_basis": "per_person"}},
            {"quote_terms": {"tax_included": None, "price_basis": "party_total"}},
        ))

    def test_dashboard_delta_null_when_tax_included_becomes_none(self) -> None:
        route = RouteQuery("PEK", "SHA", "2099-06-01", providers=["ctrip"])
        payload = _build(
            [route],
            [
                _snap("ctrip", route.route_key, 600, terms=quote_terms("ctrip", 1, tax_included=True, price_basis="per_person"), observed="2099-01-01T10:00:00Z"),
                _snap("ctrip", route.route_key, 500, terms=quote_terms("ctrip", 1, tax_included=None, price_basis="per_person"), observed="2099-01-02T10:00:00Z"),
            ],
            {"errors": []},
            providers=("ctrip",),
        )
        task = payload["tasks"][0]
        self.assertTrue(task["price_scope_changed"])
        self.assertIsNone(task["latest_price_delta_amount"])
        self.assertIsNone(task["latest_price_delta_direction"])
        self.assertEqual(600, task["previous_price"])
        self.assertEqual([], payload["run_feedback"]["changes"]["top_down"])


class DashboardTargetTransferCoverageTests(unittest.TestCase):
    def _task(self, provider, *, terms=None, kind=None, target=600, target_currency="CNY", price=550, dep_date="2099-06-01", route_dep_date="2099-06-01", transfer_policy="any", origin="PEK", destination="SHA", summary=None, previous_price=None):
        route = RouteQuery(
            origin, destination, route_dep_date,
            providers=[provider], target_price=target, target_currency=target_currency,
            transfer_policy=transfer_policy,
        )
        snaps = []
        if previous_price is not None:
            snaps.append(_snap(provider, route.route_key, previous_price, terms=terms, kind=kind, dep_date=dep_date, observed="2099-01-01T10:00:00Z"))
        snaps.append(_snap(provider, route.route_key, price, terms=terms, kind=kind, dep_date=dep_date, observed="2099-01-02T10:00:00Z"))
        payload = _build([route], snaps, summary or {"errors": []}, providers=(provider,))
        return payload["tasks"][0], payload

    def test_airchina_starting_fare_reference_below_not_hit(self) -> None:
        terms = quote_terms("airchina", 1, tax_included=False, price_basis="per_person")
        task, payload = self._task("airchina", terms=terms, kind="starting_fare", target=600, price=550)
        self.assertFalse(task["target_price_hit"])
        self.assertTrue(task["target_price_reference_below"])
        self.assertEqual("不含税起价口径，机建燃油另计", task["target_price_scope_note"])
        self.assertEqual("每成人不含税起价", task["price_scope_label"])
        group = payload["task_groups"][0]
        self.assertEqual(0, sum(1 for item in group["tasks"] if item["target_price_hit"]))
        self.assertEqual(1, sum(1 for item in group["tasks"] if item["target_price_reference_below"]))
        self.assertEqual("airchina", task["provider"])
        self.assertIn("tasks", group)

    def test_tax_exclusive_flags_and_price_kind_variants(self) -> None:
        task_start_only, _ = self._task("ctrip", terms={"tax_included": None, "price_basis": "per_person"}, kind="starting_fare")
        self.assertFalse(task_start_only["target_price_hit"])
        self.assertTrue(task_start_only["target_price_reference_below"])

        task_tax_false, _ = self._task("ctrip", terms={"tax_included": False, "price_basis": "per_person"})
        self.assertFalse(task_tax_false["target_price_hit"])
        self.assertTrue(task_tax_false["target_price_reference_below"])
        self.assertEqual("不含税起价口径，机建燃油另计", task_tax_false["target_price_scope_note"])

        task_tax_true, _ = self._task("ctrip", terms={"tax_included": True, "price_basis": "per_person"}, price=550, target=600)
        self.assertTrue(task_tax_true["target_price_hit"])
        self.assertFalse(task_tax_true["target_price_reference_below"])
        self.assertEqual("", task_tax_true["target_price_scope_note"])

        task_tax_none, _ = self._task("ctrip", terms={"tax_included": None, "price_basis": "unknown"}, price=550, target=600)
        self.assertTrue(task_tax_none["target_price_hit"])
        self.assertFalse(task_tax_none["target_price_reference_below"])

    def test_reference_below_guard_conditions(self) -> None:
        terms = quote_terms("airchina", 1, tax_included=False, price_basis="per_person")
        above_target, _ = self._task("airchina", terms=terms, kind="starting_fare", target=500, price=550)
        self.assertFalse(above_target["target_price_reference_below"])
        self.assertFalse(above_target["target_price_hit"])

        no_target, _ = self._task("airchina", terms=terms, kind="starting_fare", target=None, price=550)
        self.assertFalse(no_target["target_price_reference_below"])

        usd_target, _ = self._task("airchina", terms=terms, kind="starting_fare", target=600, target_currency="USD", price=550)
        self.assertFalse(usd_target["target_price_reference_below"])

        mismatch, _ = self._task("airchina", terms=terms, kind="starting_fare", target=600, price=550, dep_date="2099-01-01", route_dep_date="2099-06-01")
        self.assertTrue(mismatch["date_snapshot_mismatch"])
        self.assertFalse(mismatch["target_price_reference_below"])
        self.assertFalse(mismatch["target_price_hit"])

        probe, _ = self._task("airchina", terms=terms, kind="starting_fare", target=600, price=550)
        route_key = probe["route_key"]
        failed_err = self._task(
            "airchina", terms=terms, kind="starting_fare", target=600, price=550,
            summary={"errors": [f"provider=airchina route={route_key} failed: boom"]},
        )[0]
        self.assertIsNotNone(failed_err["last_error"])
        self.assertFalse(failed_err["target_price_reference_below"])
        self.assertFalse(failed_err["target_price_hit"])

    def test_effective_transfer_policy_and_scope_note(self) -> None:
        ac_any, _ = self._task("airchina", transfer_policy="any")
        self.assertEqual("any", ac_any["transfer_policy"])
        self.assertEqual("direct_only", ac_any["effective_transfer_policy"])
        self.assertEqual("仅直飞（国航暂不查中转）", ac_any["transfer_scope_note"])

        ac_direct, _ = self._task("airchina", transfer_policy="direct_only")
        self.assertEqual("direct_only", ac_direct["effective_transfer_policy"])
        self.assertEqual("", ac_direct["transfer_scope_note"])

        ctrip_any, _ = self._task("ctrip", transfer_policy="any", origin="PEK", destination="CAN")
        self.assertEqual("any", ctrip_any["effective_transfer_policy"])
        self.assertEqual("", ctrip_any["transfer_scope_note"])
        self.assertEqual("", ctrip_any["coverage_note"])

    def test_coverage_note_variants(self) -> None:
        ac_note, _ = self._task("airchina", origin="PEK", destination="SHA")
        self.assertEqual("仅 PEK–SHA 直飞", ac_note["coverage_note"])
        self.assertIn("直飞", ac_note["coverage_note"])
        self.assertIn("PEK", ac_note["coverage_note"])

        sha_note, _ = self._task("ctrip", origin="SHA", destination="CAN")
        self.assertIn("含同城机场", sha_note["coverage_note"])
        self.assertIn("浦东", sha_note["coverage_note"])

        bjs_ctu, _ = self._task("ctrip", origin="BJS", destination="CTU")
        self.assertIn("含同城机场", bjs_ctu["coverage_note"])
        self.assertIn("大兴", bjs_ctu["coverage_note"])
        self.assertIn("天府", bjs_ctu["coverage_note"])


class DashboardRouteErrorAndProgressTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dep_a = _future_date(20)
        self.dep_b = _future_date(25)
        self.route_a = RouteQuery("PEK", "SHA", self.dep_a, providers=["airchina"])
        self.route_b = RouteQuery("CAN", "PEK", self.dep_b, providers=["airchina"])

    def _key(self, route):
        return f"airchina::{route.route_key}"

    def test_route_error_details_drives_fields_and_preserves_unqueried_route(self) -> None:
        ka, kb = self._key(self.route_a), self._key(self.route_b)
        summary = {
            "errors": [f"provider=airchina route={self.route_a.route_key} failed: 旧文案"],
            "route_error_details": {
                ka: {
                    "message": "国航安全验证未通过，需要人工在浏览器完成验证后重试",
                    "error_kind": "verify", "recovery_mode": "verify_in_session",
                    "retry_after_seconds": 0, "observed_at": "2099-01-02T10:00:00Z",
                },
                kb: {
                    "message": "国航查询保护暂停：限流冷却中",
                    "error_kind": "rate_limit", "recovery_mode": "rate_limit_wait",
                    "retry_after_seconds": 95, "observed_at": "2099-01-02T10:05:00Z",
                },
            },
        }
        payload = _build([self.route_a, self.route_b], [], summary, providers=("airchina",))
        tasks = {t["route_key"]: t for t in payload["tasks"]}
        a, b = tasks[self.route_a.route_key], tasks[self.route_b.route_key]

        self.assertEqual("国航安全验证未通过，需要人工在浏览器完成验证后重试", a["last_error"])
        self.assertEqual("verify", a["error_kind"])
        self.assertEqual("verify_in_session", a["recovery_mode"])
        self.assertEqual(0, a["retry_after_seconds"])
        self.assertEqual("2099-01-02T10:00:00Z", a["last_error_at"])
        self.assertEqual("error", a["status"])

        self.assertEqual("国航查询保护暂停：限流冷却中", b["last_error"])
        self.assertEqual("rate_limit", b["error_kind"])
        self.assertEqual("rate_limit_wait", b["recovery_mode"])
        self.assertEqual(95, b["retry_after_seconds"])
        self.assertEqual("2099-01-02T10:05:00Z", b["last_error_at"])

        partial = dict(summary)
        partial["errors"] = []
        partial["route_error_details"] = {kb: summary["route_error_details"][kb]}
        payload_after = _build(
            [self.route_a, self.route_b],
            [_snap("airchina", self.route_a.route_key, 640, dep_date=self.dep_a, observed="2099-01-03T10:00:00Z")],
            partial,
            providers=("airchina",),
        )
        after_tasks = {t["route_key"]: t for t in payload_after["tasks"]}
        self.assertIsNone(after_tasks[self.route_a.route_key]["last_error"])
        self.assertEqual("", after_tasks[self.route_a.route_key]["error_kind"])
        self.assertEqual("", after_tasks[self.route_a.route_key]["recovery_mode"])
        self.assertEqual(0, after_tasks[self.route_a.route_key]["retry_after_seconds"])
        self.assertIsNone(after_tasks[self.route_a.route_key]["last_error_at"])
        self.assertEqual(640, after_tasks[self.route_a.route_key]["latest_price"])
        self.assertEqual("rate_limit", after_tasks[self.route_b.route_key]["error_kind"])
        self.assertEqual(95, after_tasks[self.route_b.route_key]["retry_after_seconds"])
        self.assertIsNotNone(after_tasks[self.route_b.route_key]["last_error"])

    def test_route_error_fallback_when_details_missing_or_key_absent(self) -> None:
        err_text = f"provider=airchina route={self.route_a.route_key} failed: 国航查询超时，可稍后重试"
        legacy_only = _build([self.route_a], [], {"errors": [err_text]}, providers=("airchina",))["tasks"][0]
        self.assertEqual("国航查询超时，可稍后重试", legacy_only["last_error"])
        self.assertEqual("", legacy_only["error_kind"])
        self.assertEqual("", legacy_only["recovery_mode"])
        self.assertEqual(0, legacy_only["retry_after_seconds"])
        self.assertIsNone(legacy_only["last_error_at"])

        with_empty_details = _build(
            [self.route_a], [],
            {"errors": [err_text], "route_error_details": {}},
            providers=("airchina",),
        )["tasks"][0]
        self.assertEqual("国航查询超时，可稍后重试", with_empty_details["last_error"])
        self.assertEqual("", with_empty_details["recovery_mode"])

        other_key_only = _build(
            [self.route_a], [],
            {"errors": [err_text], "route_error_details": {self._key(self.route_b): {
                "message": "其他航线错误", "error_kind": "other", "recovery_mode": "retry_once",
                "retry_after_seconds": 0, "observed_at": "2099-01-02T10:00:00Z",
            }}},
            providers=("airchina",),
        )["tasks"][0]
        self.assertEqual("国航查询超时，可稍后重试", other_key_only["last_error"])

    def test_stale_last_query_time_and_stale_price(self) -> None:
        dep = self.dep_a
        route_key = self.route_a.route_key
        err_text = f"provider=airchina route={route_key} failed: 超时"
        payload = _build(
            [self.route_a],
            [_snap("airchina", route_key, 888, dep_date=dep, observed="2099-01-01T08:30:00Z")],
            {"errors": [err_text]},
            providers=("airchina",),
        )
        task = payload["tasks"][0]
        self.assertIsNone(task["latest_price"])
        self.assertEqual(888, task["stale_latest_price"])
        self.assertEqual("2099-01-01T08:30:00Z", task["stale_last_query_time"])
        self.assertIsNone(task["last_query_time"])

        ok_payload = _build(
            [self.route_a],
            [_snap("airchina", route_key, 888, dep_date=dep, observed="2099-01-01T08:30:00Z")],
            {"errors": []},
            providers=("airchina",),
        )
        self.assertIsNone(ok_payload["tasks"][0]["stale_last_query_time"])
        self.assertIsNone(ok_payload["tasks"][0]["stale_latest_price"])

        empty_payload = _build([self.route_a], [], {"errors": [err_text]}, providers=("airchina",))
        self.assertIsNone(empty_payload["tasks"][0]["stale_latest_price"])
        self.assertIsNone(empty_payload["tasks"][0]["stale_last_query_time"])

    def test_run_feedback_skipped_progress_fields(self) -> None:
        summary = {
            "errors": [],
            "current_stage": "国航：正在填写查询条件",
            "skipped_count": 4,
            "skipped_summary": "跳过 3 条已过期航线与 1 个停用平台目标",
        }
        feedback = build_run_feedback(
            latest_by_pair={}, previous_by_pair={}, last_run_summary=summary,
        )
        progress = feedback["progress"]
        self.assertEqual("国航：正在填写查询条件", progress["current_stage"])
        self.assertEqual(4, progress["skipped_count"])
        self.assertEqual("跳过 3 条已过期航线与 1 个停用平台目标", progress["skipped_summary"])

        empty = build_run_feedback(latest_by_pair={}, previous_by_pair={}, last_run_summary={})["progress"]
        self.assertEqual(0, empty["skipped_count"])
        self.assertEqual("", empty["skipped_summary"])
        self.assertEqual("", empty["current_stage"])

    def test_run_feedback_changes_strict_tax_none_vs_true_excluded(self) -> None:
        feedback = build_run_feedback(
            latest_by_pair={"ctrip::r": {"price": 500, "currency": "CNY", "raw_payload": {"quote_terms": {"tax_included": None}}}},
            previous_by_pair={"ctrip::r": {"price": 600, "currency": "CNY", "raw_payload": {"quote_terms": {"tax_included": True}}}},
            last_run_summary={"saved_pairs": [{"provider": "ctrip", "route_key": "r", "price": 500}]},
        )
        self.assertEqual(0, feedback["changes"]["counts"]["down"])
        self.assertEqual([], feedback["changes"]["top_down"])


class _NotifyHarness:
    def __init__(self, **overrides):
        self.settings = {
            "enabled": True, "bark_url": "https://bark.example.test/key",
            "webhook_url": "https://hook.example.test/hook", "macos_notify": True,
            "notify_target_hit": True, "notify_price_drop": True, "min_drop_amount": 50,
            **overrides,
        }
        self.posts = []
        self.macos_commands = []
        self.service = NotificationService(config_manager=None)
        self.service.get_settings = lambda: dict(self.settings)
        self.service._post_json = lambda url, payload: self.posts.append((url, payload))

    def __enter__(self):
        self.p1 = patch.object(notification_module.sys, "platform", "darwin")
        self.p2 = patch.object(
            notification_module.subprocess, "run",
            side_effect=lambda cmd, **_kw: self.macos_commands.append(list(cmd)),
        )
        self.p1.start()
        self.p2.start()
        return self

    def __exit__(self, *_exc):
        self.p2.stop()
        self.p1.stop()

    def dispatch(self, routes, pairs, prior):
        return self.service.dispatch_price_alerts(routes, {"saved_pairs": pairs}, prior)

    def channel_messages(self):
        result = [(p["title"], p["body"]) for _u, p in self.posts]
        for cmd in self.macos_commands:
            body_lit, title_lit = cmd[2][len("display notification "):].split(" with title ", 1)
            result.append((json.loads(title_lit), json.loads(body_lit)))
        return result

    def mac_bodies(self):
        bodies = []
        for cmd in self.macos_commands:
            body_lit = cmd[2][len("display notification "):].split(" with title ", 1)[0]
            bodies.append(json.loads(body_lit))
        return bodies


class ReferenceNotificationEdgeTests(unittest.TestCase):
    def test_first_save_reference_below_sends_neutral_reference_alert(self) -> None:
        route = RouteQuery("PEK", "SHA", _future_date(20), providers=["airchina"], target_price=600)
        terms = quote_terms("airchina", 1, tax_included=False, price_basis="per_person")
        pair = {
            "provider": "airchina", "route_key": route.route_key, "price": 550,
            "quote_terms": terms, "price_kind": "starting_fare",
        }
        with _NotifyHarness() as h:
            result = h.dispatch([route], [pair], {(route.route_key, "airchina"): None})
            self.assertEqual(["bark", "webhook", "macos"], result["sent"])
            for title, body in h.channel_messages():
                self.assertEqual("机票价格参考提醒", title)
                self.assertNotIn("达标", title)
                self.assertNotIn("已达目标", title)
                self.assertIn("参考价低于目标 ¥600（未含税费）", body)
                self.assertIn("¥550（不含税起价，机建燃油另计）", body)
                self.assertNotIn("已达目标", body)

    def test_reference_frequency_unchanged_price_and_min_drop_interaction(self) -> None:
        terms = quote_terms("airchina", 1, tax_included=False, price_basis="per_person")
        route = RouteQuery("PEK", "SHA", _future_date(20), providers=["airchina"], target_price=600)

        unchanged = {
            "provider": "airchina", "route_key": route.route_key, "price": 550,
            "quote_terms": terms, "price_kind": "starting_fare",
            "prior_quote_terms": dict(terms), "prior_price_kind": "starting_fare",
        }
        with _NotifyHarness() as h:
            res = h.dispatch([route], [unchanged], {(route.route_key, "airchina"): 550.0})
            self.assertEqual({"sent": [], "errors": []}, res)

        small_drop = {**unchanged, "price": 550, "prior_quote_terms": dict(terms)}
        with _NotifyHarness() as h:
            res = h.dispatch([route], [small_drop], {(route.route_key, "airchina"): 560.0})
            self.assertEqual(["bark", "webhook", "macos"], res["sent"])
            for title, body in h.channel_messages():
                self.assertEqual("机票价格参考提醒", title)
                self.assertIn("参考价低于目标 ¥600（未含税费）", body)
                self.assertNotIn("较上次降", body)
                self.assertNotIn("已达目标", body)

    def test_reference_and_drop_both_in_body_title_never_says_hit(self) -> None:
        terms = quote_terms("airchina", 1, tax_included=False, price_basis="per_person")
        route = RouteQuery("PEK", "SHA", _future_date(20), providers=["airchina"], target_price=560)
        pair = {
            "provider": "airchina", "route_key": route.route_key, "price": 550,
            "quote_terms": terms, "price_kind": "starting_fare",
            "prior_quote_terms": dict(terms), "prior_price_kind": "starting_fare",
        }
        with _NotifyHarness() as h:
            res = h.dispatch([route], [pair], {(route.route_key, "airchina"): 600.0})
            self.assertEqual(["bark", "webhook", "macos"], res["sent"])
            for title, body in h.channel_messages():
                self.assertEqual("机票价格参考提醒", title)
                self.assertNotIn("达标", title)
                self.assertIn("参考价低于目标 ¥560（未含税费）", body)
                self.assertIn("较上次降 ¥50", body)
                self.assertNotIn("已达目标", body)

    def test_tax_included_true_vs_none_drop_blocked_but_true_vs_true_allowed(self) -> None:
        route = RouteQuery("PEK", "SHA", "2099-06-01", providers=["ctrip"], target_price=450)
        pair_none_cur = {
            "provider": "ctrip", "route_key": route.route_key, "price": 500,
            "quote_terms": quote_terms("ctrip", 1, tax_included=None, price_basis="per_person"),
            "prior_quote_terms": quote_terms("ctrip", 1, tax_included=True, price_basis="per_person"),
        }
        with _NotifyHarness() as h:
            res = h.dispatch([route], [pair_none_cur], {(route.route_key, "ctrip"): 600.0})
            self.assertEqual({"sent": [], "errors": []}, res)

        pair_true_cur = {
            **pair_none_cur,
            "quote_terms": quote_terms("ctrip", 1, tax_included=True, price_basis="per_person"),
        }
        with _NotifyHarness() as h:
            res = h.dispatch([route], [pair_true_cur], {(route.route_key, "ctrip"): 600.0})
            self.assertEqual(["bark", "webhook", "macos"], res["sent"])
            for title, body in h.channel_messages():
                self.assertIn("降价", title)
                self.assertIn("较上次降 ¥100", body)

    def test_tax_inclusive_target_hit_still_sends_legacy_hit_title_and_reason(self) -> None:
        route = RouteQuery("PEK", "SHA", "2099-06-01", providers=["ctrip"], target_price=650)
        pair = {
            "provider": "ctrip", "route_key": route.route_key, "price": 620,
            "quote_terms": quote_terms("ctrip", 1, tax_included=True, price_basis="per_person"),
            "prior_quote_terms": quote_terms("ctrip", 1, tax_included=True, price_basis="per_person"),
        }
        with _NotifyHarness() as h:
            res = h.dispatch([route], [pair], {(route.route_key, "ctrip"): 700.0})
            self.assertEqual(["bark", "webhook", "macos"], res["sent"])
            for title, body in h.channel_messages():
                self.assertIn("达标", title)
                self.assertIn("已达目标 ¥650", body)
                self.assertIn("较上次降 ¥80", body)

    def test_reference_respects_notify_target_hit_switch(self) -> None:
        route = RouteQuery("PEK", "SHA", _future_date(20), providers=["airchina"], target_price=600)
        pair = {
            "provider": "airchina", "route_key": route.route_key, "price": 550,
            "quote_terms": quote_terms("airchina", 1, tax_included=False, price_basis="per_person"),
            "price_kind": "starting_fare",
        }
        with _NotifyHarness(notify_target_hit=False) as h:
            res = h.dispatch([route], [pair], {(route.route_key, "airchina"): None})
            self.assertEqual({"sent": [], "errors": []}, res)


class MacosLineTruncationTests(unittest.TestCase):
    def test_long_multi_route_macos_body_keeps_whole_lines_and_tax_labels(self) -> None:
        routes = [
            RouteQuery("PEK", "SHA", _future_date(20), providers=["airchina"]),
            RouteQuery("SHA", "CAN", _future_date(21), providers=["airchina"]),
            RouteQuery("CAN", "SZX", _future_date(22), providers=["airchina"]),
            RouteQuery("SZX", "CKG", _future_date(23), providers=["airchina"]),
            RouteQuery("CTU", "XIY", _future_date(24), providers=["airchina"]),
            RouteQuery("HGH", "XMN", _future_date(25), providers=["airchina"]),
            RouteQuery("NKG", "CSX", _future_date(26), providers=["airchina"]),
            RouteQuery("WUH", "TSN", _future_date(27), providers=["airchina"]),
        ]
        terms = quote_terms("airchina", 1, tax_included=False, price_basis="per_person")
        pairs = [
            {
                "provider": "airchina", "route_key": r.route_key, "price": 540,
                "quote_terms": terms, "price_kind": "starting_fare",
                "prior_quote_terms": dict(terms), "prior_price_kind": "starting_fare",
            }
            for r in routes
        ]
        prior = {(r.route_key, "airchina"): 650.0 for r in routes}
        with _NotifyHarness() as h:
            res = h.dispatch(routes, pairs, prior)
            self.assertIn("macos", res["sent"])
            self.assertEqual([], res["errors"])
            mac_bodies = h.mac_bodies()
            self.assertEqual(1, len(mac_bodies))
            mac_body = mac_bodies[0]
            self.assertEqual(2, len(h.posts))
            bark_body = h.posts[0][1]["body"]

            self.assertGreater(len(bark_body), 200)
            self.assertLessEqual(len(mac_body), 200)
            mac_lines = mac_body.split("\n")
            footer = mac_lines[-1]
            self.assertRegex(footer, r"^…共 \d+ 条，详见报告$")
            n_in_footer = int(footer.split("…共 ", 1)[1].split(" 条", 1)[0])
            self.assertEqual(len(bark_body.splitlines()), 6)
            self.assertTrue(bark_body.splitlines()[-1].startswith("另有 "))
            self.assertEqual(len(routes), n_in_footer)
            self.assertEqual(8, n_in_footer)

            kept_lines = mac_lines[:-1]
            self.assertTrue(1 <= len(kept_lines) <= 3)
            original_lines = bark_body.splitlines()
            for kept in kept_lines:
                self.assertIn(kept, original_lines)
                self.assertIn("不含税起价", kept)
                self.assertIn("机建燃油另计", kept)

    def test_short_macos_body_unchanged_and_helper_pathological_line(self) -> None:
        short_body = "短正文 ¥100"
        self.assertEqual(short_body, _macos_notification_body(short_body))

        huge_single = "一" * 350
        multi = "\n".join([huge_single, huge_single, huge_single])
        out = _macos_notification_body(multi, limit=120)
        self.assertLessEqual(len(out), 120)
        self.assertTrue(out.endswith("…共 3 条，详见报告"))


if __name__ == "__main__":
    unittest.main()

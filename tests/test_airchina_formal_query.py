from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core.config_manager import ConfigManager, RouteQuery
from core.data_storage import PriceRepository, PriceSnapshot
from domain.models import AppConfig
from experiments.airchina_query_gate import AirChinaQueryGate
from providers import airchina
from providers.airchina.page import HOME_URL
from services.query_service import QueryService
from services.run_summary import DEFAULT_RUN_SUMMARY, RunSummaryStore
from web.dashboard_builder import summarize_route_errors


FUTURE_DATE = (date.today() + timedelta(days=30)).isoformat()


def write_config(path: Path, tmp_dir: Path, routes: list[dict]) -> None:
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
                "enabled": True,
                "login_url": "https://www.airchina.com.cn/zh-CN",
                "search_url_template": "https://www.airchina.com.cn/flight/oneway",
                "storage_state_file": str(runtime_dir / "airchina_state.json"),
                "timeout_ms": 5000,
                "min_delay_seconds": 0,
                "max_delay_seconds": 0,
            },
        },
        "routes": routes,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def live_offer(price: float = 800.0, **overrides) -> dict:
    offer = {
        "provider": "airchina",
        "flight_no": "CA1501",
        "marketing_airline": "CA",
        "departure_date": FUTURE_DATE,
        "departure_time": "08:30",
        "arrival_time": "10:45",
        "departure_airport_text": "PEK T3",
        "arrival_airport_text": "SHA T2",
        "cabin": "economy",
        "reference_fare": price,
    }
    offer.update(overrides)
    return offer


def make_report(offers: list[dict] | None = None, price: float = 800.0) -> dict:
    return {
        "state": "reference_fares_observed",
        "message": "已读取稳定的航班舱位不含税起价。",
        "reference_preview": {
            "status": "reference_fares_observed",
            "offers": offers if offers is not None else [live_offer(price)],
        },
        "query_policy": {
            "source": "live",
            "observed_at": datetime.now(timezone.utc).isoformat(),
        },
    }


class AirChinaFormalQueryTests(unittest.TestCase):
    def _make_service(
        self,
        tmp_dir: Path,
        routes: list[dict] | None = None,
        *,
        alert_dispatcher=None,
        airchina_session_release=None,
    ):
        if routes is None:
            routes = [
                {
                    "origin": "PEK",
                    "destination": "SHA",
                    "departure_date": FUTURE_DATE,
                    "cabin": "economy",
                    "passengers": 1,
                    "providers": ["airchina"],
                }
            ]
        config_path = tmp_dir / "config.json"
        write_config(config_path, tmp_dir, routes)
        manager = ConfigManager(config_path=config_path)
        config = manager.load()
        repository = PriceRepository(config.database_path)
        repository.initialize()
        summaries: list[dict] = []
        service = QueryService(
            config_manager=manager,
            repository=repository,
            run_lock=threading.Lock(),
            get_config=lambda: config,
            refresh_config=lambda: None,
            update_summary=summaries.append,
            alert_dispatcher=alert_dispatcher,
            airchina_session_release=airchina_session_release,
        )
        fast_gate = AirChinaQueryGate(config.runtime_dir, min_interval=0)
        service.airchina_query_gate = lambda: fast_gate  # type: ignore[method-assign]
        return service, repository, config, summaries, fast_gate

    def _insert_prior_snapshot(self, repository: PriceRepository, route: RouteQuery, price: float = 650.0) -> None:
        repository.insert_snapshot(
            PriceSnapshot(
                provider="airchina",
                route_key=route.route_key,
                origin=route.origin,
                destination=route.destination,
                departure_date=route.departure_date,
                return_date=None,
                cabin=route.cabin,
                passengers=1,
                currency="CNY",
                price=price,
                observed_at="2026-01-01T00:00:00Z",
                scraped_at="2026-01-01T00:00:05Z",
                notes=[],
                raw_payload={
                    "price_kind": "quote",
                    "quote_terms": {
                        "currency": "CNY",
                        "price_basis": "party_total",
                        "tax_included": True,
                        "priced_passengers": 1,
                    },
                },
            )
        )

    def test_reference_cache_false_passed_and_cache_report_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            service, repository, config, _, _ = self._make_service(Path(tmp_dir))
            route = config.routes[0]
            seen_kwargs: list[dict] = []

            async def fake_inspect(*_args, **kwargs):
                seen_kwargs.append(kwargs)
                cached = make_report(price=333)
                cached["query_policy"] = {
                    "source": "cache",
                    "observed_at": "2020-01-01T00:00:00+00:00",
                    "age_seconds": 90,
                }
                return cached

            with patch.object(QueryService, "inspect_airchina_experiment", side_effect=fake_inspect):
                result = asyncio.run(service.run_once(provider_filter="airchina"))

            self.assertEqual(1, len(seen_kwargs))
            self.assertIs(False, seen_kwargs[0]["reference_cache"])
            self.assertEqual(0, result["saved"])
            self.assertEqual(0, repository.count_snapshots())
            self.assertEqual("", result["current_stage"])
            parsed_errors = summarize_route_errors(result["errors"])
            self.assertIn(("airchina", route.route_key), parsed_errors)
            self.assertIn("缓存", parsed_errors[("airchina", route.route_key)])
            self.assertIn("拒绝", parsed_errors[("airchina", route.route_key)])
            self.assertTrue(result["recent_failures"])
            self.assertIn("缓存", result["recent_failures"][0]["error"])

    def test_live_run_bypasses_existing_gate_cache_and_requeries_on_second_run(self) -> None:
        from datetime import date

        near_date = (date.today() + timedelta(days=45)).isoformat()
        routes = [
            {
                "origin": "PEK", "destination": "SHA", "departure_date": near_date,
                "cabin": "economy", "passengers": 1, "providers": ["airchina"],
            }
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            alerts: list[tuple] = []
            service, repository, config, _, gate = self._make_service(
                Path(tmp_dir), routes=routes, alert_dispatcher=lambda r, s, p: alerts.append((r, s, p)),
            )
            route = config.routes[0]
            provider = config.providers["airchina"]
            self._insert_prior_snapshot(repository, route, price=650.0)

            from browser.browser_environment import environment_key

            gate_key = gate.key(
                route, flight_no=None, entry_mode="form", session_mode="reuse",
                manual=False, notices=True, environment=environment_key(provider),
            )

            async def seed_cached_body():
                return make_report([live_offer(price=111, departure_date=near_date)])

            seeded = asyncio.run(gate.run(
                gate_key, seed_cached_body, cancel_event=threading.Event(),
                progress=lambda _s: None, cache_allowed=True,
            ))
            self.assertEqual("reference_fares_observed", seeded["state"])
            cached_report = gate._cached(gate_key)
            self.assertIsNotNone(cached_report)
            self.assertEqual("cache", cached_report["query_policy"]["source"])

            class FakePage:
                url = HOME_URL

                def is_closed(self):
                    return False

                def on(self, *_args, **_kwargs):
                    return None

                def remove_listener(self, *_args, **_kwargs):
                    return None

            class FakeAutomation:
                app_config = config

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_exc):
                    return None

                async def _new_page(self, _provider):
                    return FakePage(), SimpleNamespace()

                async def _close_context_quietly(self, _context):
                    return None

            service.automation_factory = lambda _cfg, _creds: FakeAutomation()
            inspect_calls: list[float] = []

            async def fake_airchina_inspect(_runtime, _provider, _route, _page, **kwargs):
                if kwargs.get("progress"):
                    kwargs["progress"]("reading_results")
                price = 800.0 if not inspect_calls else 760.0
                inspect_calls.append(price)
                report = make_report([live_offer(price=price, departure_date=_route.departure_date)])
                report.pop("query_policy", None)
                return report

            with patch("providers.airchina.inspect", new=fake_airchina_inspect):
                first = asyncio.run(service.run_once(provider_filter="airchina"))
                second = asyncio.run(service.run_once(provider_filter="airchina"))

            self.assertEqual(2, len(inspect_calls), "两次正式运行都必须实际打开页面查询，第二次不得命中 gate 缓存")
            self.assertEqual(1, first["saved"])
            self.assertEqual(1, second["saved"])
            rows = repository.fetch_snapshots(provider="airchina", route_key=route.route_key)
            self.assertEqual(3, len(rows))
            prices = sorted(row["price"] for row in rows)
            self.assertEqual([650.0, 760.0, 800.0], prices)
            live_rows = [row for row in rows if row["price"] != 650.0]
            self.assertEqual(2, len(live_rows))
            for row in live_rows:
                raw = json.loads(row["raw_payload"])
                self.assertEqual("live", raw["query_policy"]["source"])
                self.assertNotEqual("2020-01-01T00:00:00+00:00", row["observed_at"])
                self.assertTrue(row["observed_at"].endswith("Z"))
                observed_dt = datetime.fromisoformat(row["observed_at"].replace("Z", "+00:00"))
                self.assertEqual(datetime.now(timezone.utc).year, observed_dt.year)
                self.assertEqual("starting_fare", raw["price_kind"])
                self.assertIs(False, raw["quote_terms"]["tax_included"])

            second_pair = second["saved_pairs"][0]
            self.assertEqual("starting_fare", second_pair["price_kind"])
            self.assertIs(False, second_pair["quote_terms"]["tax_included"])
            self.assertIs(False, second_pair["prior_quote_terms"]["tax_included"])
            self.assertEqual("starting_fare", second_pair["prior_price_kind"])
            self.assertEqual(650.0, alerts[0][2][(route.route_key, "airchina")])
            self.assertEqual("party_total", alerts[0][1]["saved_pairs"][0]["prior_quote_terms"]["price_basis"])
            self.assertEqual("quote", first["saved_pairs"][0]["prior_price_kind"])
            self.assertIs(True, first["saved_pairs"][0]["prior_quote_terms"]["tax_included"])

    def test_ctrip_browser_targets_unaffected_and_saved_pairs_complete(self) -> None:
        routes = [
            {
                "origin": "PEK", "destination": "SHA", "departure_date": FUTURE_DATE,
                "cabin": "economy", "passengers": 1, "providers": ["ctrip", "airchina"],
            },
            {
                "origin": "CAN", "destination": "PEK", "departure_date": FUTURE_DATE,
                "cabin": "economy", "passengers": 1, "providers": ["ctrip", "airchina"],
            },
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            releases: list[str] = []
            service, repository, config, _, _ = self._make_service(
                Path(tmp_dir), routes, airchina_session_release=lambda: releases.append("release"),
            )
            ctrip_queries: list[str] = []

            class FakeCtripAutomation:
                def __init__(self, *_args):
                    self.entered = False
                    self.exited = False

                async def __aenter__(self):
                    self.entered = True
                    return self

                async def __aexit__(self, *_exc):
                    self.exited = True

                async def query_provider(self, provider_name, route_arg):
                    ctrip_queries.append((provider_name, route_arg.route_key))
                    return SimpleNamespace(
                        provider=provider_name,
                        price=920.0,
                        currency="CNY",
                        observed_at="2026-12-01T00:00:00Z",
                        notes=["ctrip"],
                        raw_payload={
                            "price_kind": "quote",
                            "quote_terms": {"tax_included": True, "price_basis": "party_total"},
                        },
                    )

            ctrip_automations: list[FakeCtripAutomation] = []

            def factory(cfg, _creds):
                automation = FakeCtripAutomation(cfg)
                ctrip_automations.append(automation)
                return automation

            service.automation_factory = factory
            airchina_pools: list[object] = []

            async def fake_ac_inspect(_route, **kwargs):
                airchina_pools.append(kwargs.get("session_pool"))
                self.assertIs(False, kwargs.get("reference_cache"))
                return make_report(price=780)

            with patch.object(QueryService, "inspect_airchina_experiment", side_effect=fake_ac_inspect):
                result = asyncio.run(service.run_once())

            self.assertEqual(4, result["saved"])
            self.assertEqual([], result["errors"])
            self.assertEqual([], releases, "不再无条件跨池 release 实验窗口")
            self.assertEqual(1, len(ctrip_automations))
            self.assertEqual(
                [("ctrip", r.route_key) for r in config.routes],
                ctrip_queries,
            )
            self.assertTrue(ctrip_automations[0].entered and ctrip_automations[0].exited)
            self.assertEqual(2, len(airchina_pools))
            self.assertIsNotNone(airchina_pools[0])
            self.assertIs(airchina_pools[0], airchina_pools[1])
            ctrip_pairs = [p for p in result["saved_pairs"] if p["provider"] == "ctrip"]
            self.assertEqual(2, len(ctrip_pairs))
            for pair in ctrip_pairs:
                self.assertIs(True, pair["quote_terms"]["tax_included"])
                self.assertEqual("quote", pair["price_kind"])
                self.assertIsNone(pair["prior_quote_terms"])
                self.assertIsNone(pair["prior_price_kind"])
            ac_pairs = [p for p in result["saved_pairs"] if p["provider"] == "airchina"]
            self.assertEqual(2, len(ac_pairs))
            self.assertEqual("starting_fare", ac_pairs[0]["price_kind"])

    def test_outcome_airport_code_cleaning_variants(self) -> None:
        route = RouteQuery("PEK", "SHA", FUTURE_DATE, providers=["airchina"])
        cases = [
            (
                {"departure_airport": "PEK", "departure_airport_text": "首都T3", "arrival_airport": "SHA", "arrival_airport_text": "虹桥T2"},
                ("PEK", "SHA"),
            ),
            (
                {"departure_airport_text": "PEK T3", "arrival_airport_text": "SHA T2"},
                ("PEK", "SHA"),
            ),
            (
                {"departure_airport_text": "首都T3", "arrival_airport_text": "虹桥T2"},
                ("PEK", "SHA"),
            ),
            (
                {"departure_airport": "PEK 首都机场", "arrival_airport": "SHA 虹桥机场"},
                ("PEK", "SHA"),
            ),
            (
                {"origin": "PEK", "destination": "SHA", "departure_airport_text": "首都机场T3"},
                ("PEK", "SHA"),
            ),
        ]
        for overrides, expected_codes in cases:
            with self.subTest(overrides=overrides):
                outcome = airchina.outcome_from_inspection_report(route, make_report([live_offer(**overrides)]))
                leg = outcome.flight_details[0]
                self.assertEqual(expected_codes[0], leg["departure_airport"])
                self.assertEqual(expected_codes[1], leg["arrival_airport"])
                self.assertRegex(leg["departure_airport"], r"^[A-Z]{3}$")
                self.assertRegex(leg["arrival_airport"], r"^[A-Z]{3}$")
                self.assertEqual(route.cabin, leg["cabin"])
                self.assertEqual(route.cabin, outcome.extra_payload["cabin"])
                terms = outcome.extra_payload["quote_terms"]
                self.assertIs(False, terms["tax_included"])
                self.assertEqual("per_person", terms["price_basis"])
                self.assertEqual(1, terms["priced_passengers"])
                self.assertEqual(1, terms["requested_passengers"])
                self.assertEqual("visible_starting_fare", terms["source_price_field"])
                self.assertEqual("starting_fare", outcome.extra_payload["price_kind"])
                self.assertIs(False, outcome.extra_payload["tax_included_by_default"])
                self.assertEqual("airchina_official_dom", outcome.extra_payload["detail_source"])
                self.assertEqual("complete", outcome.extra_payload["detail_quality"])
                self.assertIn("|", outcome.row_text)

        non_code_route = RouteQuery("PEK", "SHA", FUTURE_DATE, providers=["airchina"])
        non_code_offer = live_offer()
        non_code_offer.pop("departure_airport", None)
        non_code_offer["departure_airport_text"] = "T3航站楼"
        non_code_offer["arrival_airport_text"] = "T2"
        outcome = airchina.outcome_from_inspection_report(non_code_route, make_report([non_code_offer]))
        self.assertEqual("PEK", outcome.flight_details[0]["departure_airport"])
        self.assertEqual("SHA", outcome.flight_details[0]["arrival_airport"])

    def test_preferred_airlines_and_cabin_filtering(self) -> None:
        route = RouteQuery(
            "PEK", "SHA", FUTURE_DATE, cabin="economy", preferred_airlines=["CA"],
            providers=["airchina"],
        )
        mixed_offers = [
            live_offer(price=500, marketing_airline="MU", flight_no="MU5101", departure_airport_text="PEK T2"),
            live_offer(price=700, cabin="business", marketing_airline="CA", flight_no="CA1502"),
            live_offer(price=900, marketing_airline="CA", flight_no="CA1501"),
        ]
        outcome = airchina.outcome_from_inspection_report(route, make_report(mixed_offers))
        self.assertEqual(900.0, outcome.price)
        self.assertEqual("CA1501", outcome.flight_details[0]["flight_no"])
        self.assertEqual(1, outcome.extra_payload["alternatives_count"])

        mu_route = RouteQuery(
            "PEK", "SHA", FUTURE_DATE, cabin="economy", preferred_airlines=["mu"],
            providers=["airchina"],
        )
        mu_outcome = airchina.outcome_from_inspection_report(mu_route, make_report(mixed_offers))
        self.assertEqual(500.0, mu_outcome.price)
        self.assertEqual("MU", mu_outcome.flight_details[0]["airline"])

        with self.assertRaisesRegex(RuntimeError, "航司条件"):
            airchina.outcome_from_inspection_report(
                RouteQuery("PEK", "SHA", FUTURE_DATE, preferred_airlines=["CZ"], providers=["airchina"]),
                make_report([live_offer(500)]),
            )

    def test_inspect_passes_route_with_preferred_airlines_to_result_wait_and_parser(self) -> None:
        from providers.airchina.parser import parse_reference_fares

        route = RouteQuery(
            "PEK", "SHA", FUTURE_DATE, preferred_airlines=["CA"],
            providers=["airchina"], transfer_policy="direct_only",
        )
        snapshot = {
            "schema": "airchina_visible_oneway_v1",
            "verification_visible": False, "blocked_visible": False,
            "stale_visible": False, "loading_visible": False, "notice_confirmation_visible": False,
            "no_results_visible": False,
            "url": f"https://www.airchina.com.cn/flight/oneway/pek-sha/{route.departure_date}",
            "header_count": 1, "trip_type": "单程",
            "route_text": "北京(PEK) - 上海(SHA)",
            "date_text": f"{int(FUTURE_DATE[:4])}年{int(FUTURE_DATE[5:7])}月{int(FUTURE_DATE[8:10])}日",
            "passengers_text": "1成人",
            "price_notice": "以下价格为每位成人旅客不含税票价",
            "cabin_headers": {"economy": "经济舱", "superEconomy": "超级经济舱", "business": "公务舱", "first": "头等舱"},
            "rows": [{
                "flight_numbers": ["MU5101"], "between_text": "",
                "departure_airport": "PEK T3", "arrival_airport": "SHA T2",
                "departure_time": "08:00", "arrival_time": "10:00", "duration": "2h",
                "cabins": {
                    "economy": {"price_text": "¥500起", "cell_text": "¥500起"},
                    "superEconomy": {"price_text": None, "cell_text": "--"},
                    "business": {"price_text": None, "cell_text": "--"},
                    "first": {"price_text": None, "cell_text": "--"},
                },
            }],
        }
        # MU5101 fails full flight prefix? MU is valid 2 letters + 4 digits; parser checks airline filter.
        parsed = parse_reference_fares(snapshot, route)
        self.assertEqual([], parsed["offers"])
        self.assertEqual(1, parsed["filtered_offers"])
        self.assertEqual("inconclusive", parsed["status"])

        class FakePage:
            url = "https://www.airchina.com.cn/zh-CN"

            async def goto(self, url, **_kwargs):
                self.url = url
                return SimpleNamespace(status=200)

            async def wait_for_timeout(self, _ms):
                return None

            def locator(self, _selector):
                return SimpleNamespace(inner_text=lambda **_kw: asyncio.sleep(0, result="选择航班"))

        page = FakePage()
        wait_calls: list[RouteQuery] = []

        async def fake_wait(_page, route_arg, **_kwargs):
            wait_calls.append(route_arg)
            return {
                "state": "reference_fares_observed",
                "reference_preview": {"status": "reference_fares_observed", "offers": [live_offer()]},
            }

        runtime = SimpleNamespace(throttle=lambda _p: asyncio.sleep(0))
        provider_cfg = SimpleNamespace(timeout_ms=5000)

        async def run_inspect():
            with patch("providers.airchina.classify_page", return_value={"state": "query_page_unverified", "message": "x"}):
                with patch("providers.airchina.wait_for_results", new=fake_wait):
                    await airchina.inspect(
                        runtime, provider_cfg, route, page,
                        auto_confirm_notices=False, entry_mode="direct",
                    )

        asyncio.run(run_inspect())
        self.assertEqual([route], wait_calls)
        self.assertEqual(["CA"], wait_calls[0].preferred_airlines)

    def test_failure_classification_strings_and_summarize_route_errors(self) -> None:
        cases = [
            (
                {"report": {"state": "needs_verification", "message": "国航要求人工验证"}},
                "国航安全验证未通过，需要人工在浏览器完成验证后重试",
            ),
            (
                {"report": {"state": "form_entry_unverified", "message": "出现滑块拦截"}},
                "国航安全验证未通过，需要人工在浏览器完成验证后重试",
            ),
            (
                {"report": {"state": "unexpected_page", "message": "跳转至登录页面请重新登录"}},
                "国航登录态失效，需要重新登录后查询",
            ),
            (
                {"report": {"state": "provider_paused", "message": "暂停", "query_policy": {"source": "paused", "pause_reason": "rate_limited"}}},
                "国航查询保护暂停：限流冷却中",
            ),
            (
                {"report": {"state": "provider_paused", "message": "国航自动查询已暂停", "query_policy": {"source": "paused", "pause_reason": "blocked"}}},
                "访问受限",
            ),
            (
                {"report": {"state": "provider_paused", "message": "国航自动查询已暂停；请人工检查后明确恢复。"}},
                "国航自动查询已暂停",
            ),
            (
                {"raise": TimeoutError()},
                "国航查询超时，可稍后重试",
            ),
            (
                {"report": {"state": "query_page_unverified", "message": "等待结束，未取得稳定且可校验的结果；不能据此判断无票。", "reference_preview": {"offers": [], "reason": "no_supported_visible_offer"}}},
                "不等于无票",
            ),
        ]
        for index, (spec, expected_substring) in enumerate(cases):
            with self.subTest(index=index, spec=spec), tempfile.TemporaryDirectory() as tmp_dir:
                service, repository, config, _, _ = self._make_service(Path(tmp_dir))
                route = config.routes[0]

                async def fake_inspect(*_args, _spec=spec, **_kwargs):
                    if "raise" in _spec:
                        raise _spec["raise"]
                    return _spec["report"]

                errors: list[str] = []
                with patch.object(QueryService, "inspect_airchina_experiment", side_effect=fake_inspect):
                    saved, _, _, _, failures = asyncio.run(service._query_airchina_provider_routes(
                        config, [(route, "airchina", config.providers["airchina"])], errors,
                        total_targets=1,
                    ))
                try:
                    self.assertEqual(0, saved)
                    self.assertEqual(0, repository.count_snapshots())
                    self.assertEqual("", service.last_run_summary["current_stage"])
                    mapping = summarize_route_errors(errors)
                    self.assertIn(("airchina", route.route_key), mapping)
                    last_error = mapping[("airchina", route.route_key)]
                    self.assertIn(expected_substring, last_error)
                    self.assertNotIn("Traceback", last_error)
                    self.assertNotIn("query_page_unverified", last_error)
                    self.assertTrue(failures)
                    self.assertEqual(errors[-1], service.last_run_summary["errors"][-1])
                    self.assertIn(expected_substring, failures[-1]["error"])
                finally:
                    service.close_airchina_monitor_session()

    def test_current_stage_written_during_progress_and_cleared_after(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            service, _, config, summaries, _ = self._make_service(Path(tmp_dir))
            self.assertEqual("", DEFAULT_RUN_SUMMARY["current_stage"])
            self.assertEqual("", RunSummaryStore().get()["current_stage"])
            route = config.routes[0]
            observed_mid_stages: list[str] = []

            async def fake_inspect(*_args, **kwargs):
                progress = kwargs["progress"]
                progress("starting_browser")
                progress("filling_form")
                observed_mid_stages.append(service.last_run_summary["current_stage"])
                progress("reading_results")
                observed_mid_stages.append(service.last_run_summary["current_stage"])
                progress("some_unknown_future_stage")
                observed_mid_stages.append(service.last_run_summary["current_stage"])
                return make_report()

            try:
                with patch.object(QueryService, "inspect_airchina_experiment", side_effect=fake_inspect):
                    result = asyncio.run(service.run_once(provider_filter="airchina"))
            finally:
                service.close_airchina_monitor_session()

            self.assertEqual(1, result["saved"])
            self.assertEqual("国航：正在填写查询条件", observed_mid_stages[0])
            self.assertEqual("国航：正在加载航班列表", observed_mid_stages[1])
            self.assertTrue(observed_mid_stages[2].startswith("国航："))
            self.assertNotIn("some_unknown_future_stage", observed_mid_stages[2])
            self.assertTrue(any(s.get("current_stage") == "国航：正在加载航班列表" for s in summaries))
            self.assertEqual("", result["current_stage"])
            self.assertEqual("", service.last_run_summary["current_stage"])


if __name__ == "__main__":
    unittest.main()

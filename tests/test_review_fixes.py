import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from browser.browser_query_result import OfferDetails
from core.config_manager import RouteQuery
from web.dashboard_builder import build_task_groups
from core.data_storage import PriceRepository, PriceSnapshot
from providers import ctrip_network_parser, ctrip_result
from providers.response_capture import parse_json_or_jsonp
from web.web_ui import create_app


def _write_config(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "storage": {
                    "runtime_dir": "./runtime",
                    "output_dir": "./output",
                    "database_path": "./runtime/test.db",
                    "encrypted_credentials_path": "./runtime/credentials.enc.json",
                    "salt_file": "./runtime/master.salt",
                    "log_file": "./runtime/test.log",
                },
                "defaults": {"locale": "zh-CN", "currency": "CNY"},
                "scheduler": {"timezone": "Asia/Shanghai"},
                "providers": {
                    "ctrip": {
                        "enabled": True,
                        "login_url": "https://example.test/login",
                        "search_url_template": "https://example.test/{origin}-{destination}",
                        "storage_state_file": "./runtime/ctrip_state.json",
                    },
                    "feizhu": {
                        "enabled": True,
                        "timeout_ms": 5000,
                        "min_delay_seconds": 0,
                        "max_delay_seconds": 0,
                        "storage_state_file": "./runtime/feizhu_state.json",
                    },
                },
                "routes": [],
            }
        ),
        encoding="utf-8",
    )


class ArchitectureAndUiReviewFixTests(unittest.TestCase):
    def tearDown(self) -> None:
        os.environ.pop("FLIGHT_TRACKER_UI_TOKEN", None)

    def test_ctrip_ordinary_query_populates_quote_terms_for_group_comparison(self) -> None:
        route = RouteQuery(origin="PEK", destination="SHA", departure_date="2099-05-01", passengers=1, providers=["ctrip"])
        response_store = [
            {
                "url": "https://flights.ctrip.com/international/search/api/search/batchSearch",
                "status": 200,
                "payload": {
                    "data": {
                        "flightItineraryList": [
                            {
                                "flightSegments": [
                                    {
                                        "flightList": [
                                            {
                                                "departureCityCode": "BJS",
                                                "departureAirportCode": "PEK",
                                                "arrivalCityCode": "SHA",
                                                "arrivalAirportCode": "SHA",
                                                "departureDateTime": "2099-05-01 08:00:00",
                                                "arrivalDateTime": "2099-05-01 10:15:00",
                                                "flightNo": "CA1501",
                                                "marketAirlineName": "中国国航",
                                            }
                                        ]
                                    }
                                ],
                                "priceList": [
                                    {
                                        "adultPrice": 620,
                                        "adultTax": 100,
                                        "cabin": "Y",
                                    }
                                ],
                            }
                        ]
                    }
                },
            }
        ]
        match = ctrip_network_parser.extract_single_route_match_from_network(response_store, route)
        self.assertIsNotNone(match)
        outcome = ctrip_result.build_single_route_outcome(
            route,
            OfferDetails(price=match["total_price"], matched_quote=match),
            "https://flights.ctrip.com/online/list/oneway-pek-sha",
            "Ctrip",
        )
        terms = outcome.extra_payload.get("quote_terms")
        self.assertIsInstance(terms, dict)
        self.assertEqual("per_person", terms["price_basis"])
        self.assertTrue(terms["tax_included"])
        self.assertEqual(1, terms["priced_passengers"])

        groups = build_task_groups([
            {
                "group_id": "g1", "group_label": "京沪比价", "route_display": "PEK->SHA",
                "origin": "PEK", "destination": "SHA", "latest_price": 720,
                "currency": "CNY", "passengers": 1, "cabin": "economy",
                "departure_date": "2099-05-01", "return_date": None,
                "route_type": "one_way", "transfer_policy": "any", "preferred_airlines": [],
                "quote_terms": terms,
            },
            {
                "group_id": "g1", "group_label": "京沪比价", "route_display": "PKX->PVG",
                "origin": "PKX", "destination": "PVG", "latest_price": 680,
                "currency": "CNY", "passengers": 1, "cabin": "economy",
                "departure_date": "2099-05-01", "return_date": None,
                "route_type": "one_way", "transfer_policy": "any", "preferred_airlines": [],
                "quote_terms": terms,
            },
        ])
        self.assertTrue(groups[0]["lowest_price_comparable"])
        self.assertEqual(680, groups[0]["lowest_price"])

    def test_run_once_preserves_404_and_returns_409_when_busy(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            _write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                missing_route = client.post("/api/routes/NO_SUCH_ROUTE/run-once")
                self.assertEqual(404, missing_route.status_code)

                missing_provider = client.post("/api/run-once?provider=nonexistent")
                self.assertEqual(404, missing_provider.status_code)

                created = client.post(
                    "/api/routes",
                    json={
                        "origin": "SHA",
                        "destination": "PEK",
                        "departure_date": "2099-07-01",
                        "providers": ["ctrip"],
                    },
                )
                self.assertEqual(200, created.status_code)
                route_key = created.json()["route"]["route_key"]

                with patch("services.app_service.FlightPriceApplication.is_query_busy", return_value=True):
                    busy_all = client.post("/api/run-once")
                    busy_route = client.post(f"/api/routes/{route_key}/run-once")
                self.assertEqual(409, busy_all.status_code)
                self.assertEqual(409, busy_route.status_code)

    def test_session_logout_clears_ui_cookie(self) -> None:
        os.environ["FLIGHT_TRACKER_UI_TOKEN"] = "strong-logout-test-token"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            _write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                login = client.post("/api/session", json={"token": "strong-logout-test-token"})
                self.assertEqual(200, login.status_code)
                self.assertEqual(200, client.get("/api/dashboard").status_code)

                logout = client.post("/api/session/logout")
                self.assertEqual(200, logout.status_code)
                self.assertEqual({"authenticated": False}, logout.json())
                self.assertEqual(401, client.get("/api/dashboard").status_code)

                # Even with a stale/invalid token cookie, logout still clears the cookie cleanly.
                client.cookies.set("flight_tracker_ui_token", "stale-rotated-token")
                stale_logout = client.post("/api/session/logout")
                self.assertEqual(200, stale_logout.status_code)
                self.assertEqual({"authenticated": False}, stale_logout.json())

    def test_route_price_history_target_price_and_group_auto_query(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            _write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                # Reject fractional target prices below 1 that would round to 0.0 on disk.
                bad_target = client.post(
                    "/api/routes",
                    json={
                        "origin": "SHA",
                        "destination": "PEK",
                        "departure_date": "2099-08-01",
                        "target_price": 0.001,
                        "providers": ["ctrip"],
                    },
                )
                self.assertEqual(400, bad_target.status_code)

                group_resp = client.post(
                    "/api/routes",
                    json={
                        "route_batch": True,
                        "group_label": "华东去北京",
                        "origin_options": ["SHA", "HGH"],
                        "destination_options": ["PEK"],
                        "departure_date": "2099-08-01",
                        "cabin": "economy",
                        "passengers": 1,
                        "target_price": 800,
                        "providers": ["ctrip"],
                    },
                )
                self.assertEqual(200, group_resp.status_code)
                body = group_resp.json()
                group_id = body["group_id"]
                route_key = body["routes"][0]["route_key"]
                self.assertEqual(800.0, body["routes"][0]["target_price"])

                toggle = client.post(f"/api/route-groups/{group_id}/auto-query", json={"enabled": True})
                self.assertEqual(200, toggle.status_code)
                self.assertEqual(2, toggle.json()["updated"])
                self.assertTrue(all(item["auto_query_enabled"] for item in toggle.json()["routes"]))

                # Re-saving the edited group preserves group_id and auto_query_enabled.
                edited_group = client.post(
                    "/api/routes",
                    json={
                        "previous_group_id": group_id,
                        "route_batch": True,
                        "group_label": "华东去北京(改)",
                        "origin_options": ["SHA", "HGH"],
                        "destination_options": ["PEK"],
                        "departure_date": "2099-08-01",
                        "cabin": "economy",
                        "passengers": 1,
                        "target_price": 780,
                        "providers": ["ctrip"],
                    },
                )
                self.assertEqual(200, edited_group.status_code)
                edited_body = edited_group.json()
                self.assertEqual(group_id, edited_body["group_id"])
                self.assertTrue(all(item["auto_query_enabled"] for item in edited_body["routes"]))
                self.assertEqual(780.0, edited_body["routes"][0]["target_price"])

                repo = PriceRepository(Path(tmp_dir) / "runtime" / "test.db")
                repo.insert_snapshot(
                    PriceSnapshot(
                        provider="ctrip", route_key=route_key, origin="SHA", destination="PEK",
                        departure_date="2099-08-01", return_date=None, cabin="economy",
                        passengers=1, currency="CNY", price=950,
                        observed_at="2099-07-01T10:00:00Z", scraped_at="2099-07-01T10:00:00Z",
                        notes=[],
                        raw_payload={
                            "search_url": "https://flights.ctrip.com/online/list/oneway-sha-pek",
                            "best_offer": {"departure_time": "08:15"},
                            "flight_details": [{"flight_no": "CA1501", "departure_time": "08:15"}],
                        },
                    )
                )
                repo.insert_snapshot(
                    PriceSnapshot(
                        provider="ctrip", route_key=route_key, origin="SHA", destination="PEK",
                        departure_date="2099-08-01", return_date=None, cabin="economy",
                        passengers=1, currency="CNY", price=760,
                        observed_at="2099-07-02T10:00:00Z", scraped_at="2099-07-02T10:00:00Z",
                        notes=[],
                        raw_payload={
                            "search_url": "https://flights.ctrip.com/online/list/oneway-sha-pek",
                            "best_offer": {"departure_time": "14:30"},
                            "flight_details": [{"flight_no": "MU5102", "departure_time": "14:30"}],
                        },
                    )
                )

                history = client.get(f"/api/routes/{route_key}/history?provider=ctrip")
                self.assertEqual(200, history.status_code)
                hdata = history.json()
                self.assertEqual(2, hdata["stats"]["count"])
                self.assertEqual(760.0, hdata["stats"]["min_price"])
                self.assertEqual(950.0, hdata["stats"]["max_price"])
                self.assertEqual(780.0, hdata["target_price"])
                self.assertEqual("CA1501", hdata["points"][0]["flight_no"])
                self.assertEqual("08:15", hdata["points"][0]["departure_time"])
                self.assertEqual("MU5102", hdata["points"][1]["flight_no"])
                self.assertEqual("14:30", hdata["points"][1]["departure_time"])

                dashboard = client.get("/api/dashboard").json()
                task = next(item for item in dashboard["tasks"] if item["route_key"] == route_key)
                self.assertTrue(task["target_price_hit"])

                # Cross-currency target (CNY 800 vs USD 90) must not falsely claim hit.
                usd_snapshot = PriceSnapshot(
                    provider="ctrip", route_key=route_key, origin="SHA", destination="PEK",
                    departure_date="2099-08-01", return_date=None, cabin="economy",
                    passengers=1, currency="USD", price=90,
                    observed_at="2099-07-03T10:00:00Z", scraped_at="2099-07-03T10:00:00Z",
                    notes=[],
                    raw_payload={"search_url": "https://flights.ctrip.com/online/list/oneway-sha-pek"},
                )
                repo.insert_snapshot(usd_snapshot)
                dash_usd = client.get("/api/dashboard").json()
                usd_task = next(item for item in dash_usd["tasks"] if item["route_key"] == route_key)
                self.assertFalse(usd_task["target_price_hit"])
                self.assertTrue(usd_task["target_currency_mismatch"])

    def test_failed_query_preserves_stale_currency_and_batch_target_currency_validation(self) -> None:
        from web.dashboard_builder import build_dashboard_payload

        route = RouteQuery(
            origin="PEK", destination="SHA", departure_date="2099-08-01",
            providers=["priceline"], target_price=100.0, target_currency="USD",
        )
        cfg = SimpleNamespace(
            routes=[route],
            providers={"priceline": SimpleNamespace(enabled=True)},
            default_currency="CNY", timezone="Asia/Shanghai",
        )
        payload = build_dashboard_payload(
            config=cfg, routes=[], snapshots=[{
                "provider": "priceline", "route_key": route.route_key, "price": 90,
                "currency": "USD", "observed_at": "2099-07-01T00:00:00Z",
                "scraped_at": "2099-07-01T00:00:00Z",
                "raw_payload": {"search_url": "https://www.priceline.com/flights"},
            }],
            report_paths={},
            last_run_summary={"errors": [f"provider=priceline route={route.route_key} failed: timeout"]},
            auto_query_interval_hours=12, auto_query_min_gap_minutes=10,
        )
        task = payload["tasks"][0]
        self.assertEqual("USD", task["currency"])
        self.assertEqual(90, task["stale_latest_price"])
        self.assertFalse(task["target_currency_mismatch"])

        # Unqueried task with USD target must not prematurely flag currency mismatch.
        unqueried = build_dashboard_payload(
            config=cfg, routes=[], snapshots=[], report_paths={},
            last_run_summary={"errors": []},
            auto_query_interval_hours=12, auto_query_min_gap_minutes=10,
        )["tasks"][0]
        self.assertFalse(unqueried["target_currency_mismatch"])

        # Batch expansion rejects unsupported target_currency.
        from services.route_expander import expand_route_payload
        with self.assertRaisesRegex(ValueError, "target_currency"):
            expand_route_payload(
                {
                    "origin_options": ["PEK", "PKX"], "destination_options": ["SHA"],
                    "departure_date": "2099-08-01", "providers": ["ctrip"],
                    "target_currency": "EUR",
                },
                auto_query_interval_hours=12,
            )

    def test_primary_locked_chrome_is_not_masked_by_missing_recovery(self) -> None:
        from browser.browser_session_manager import BrowserSessionManager

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            tmp_path = Path(tmp_dir)
            primary = tmp_path / "browser_profiles" / "chrome" / "ctrip-v2"
            primary.mkdir(parents=True)
            (primary / "SingletonLock").write_text("locked", encoding="utf-8")
            manager = BrowserSessionManager(SimpleNamespace(
                runtime_dir=tmp_path, browser_backend="chrome", browser_backend_fallbacks=["playwright"],
                providers={}, headless=True, browser_channel=None,
            ))
            provider = SimpleNamespace(name="ctrip", storage_state_file=tmp_path / "state.json")
            health = manager.chrome_profile_health(provider, "chrome")
            self.assertTrue(health["locked"])
            self.assertTrue(health["any_locked"])
            self.assertEqual("ctrip-v2", health["selected_profile_name"])

            # Quarantined primary must not be masked as healthy even if recovery is missing.
            manager.mark_chrome_profile_polluted(provider, "chrome", profile_name="ctrip-v2", reason="login overlay")
            (primary / "SingletonLock").unlink()
            quarantined_health = manager.chrome_profile_health(provider, "chrome")
            self.assertEqual("ctrip-v2-recovery", quarantined_health["selected_profile_name"])
            self.assertFalse(quarantined_health["selected_ok"])
            self.assertEqual("profile not created yet", quarantined_health["selected_reason"])
            self.assertIn("ctrip-v2", quarantined_health["polluted_profiles"])

            # When forced_profile points to an explicit recovery, show that recovery (not primary).
            manager.set_chrome_profile_preference("ctrip", forced_profile="recovery")
            forced_health = manager.chrome_profile_health(provider, "chrome")
            self.assertIn("recovery", forced_health["selected_profile_name"])
            self.assertFalse(forced_health["selected_ok"])

    def test_editing_single_group_member_preserves_other_members(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            _write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                group = client.post(
                    "/api/routes",
                    json={
                        "route_batch": True,
                        "group_label": "京沪组合",
                        "origin_options": ["PEK", "PKX"],
                        "destination_options": ["SHA"],
                        "departure_date": "2099-08-01",
                        "providers": ["ctrip"],
                    },
                ).json()
                target_key = group["routes"][0]["route_key"]
                group_id = group["group_id"]

                # Edit only one member while keeping its group_id.
                edited = client.post(
                    "/api/routes",
                    json={
                        "previous_route_key": target_key,
                        "previous_group_id": "",
                        "group_id": group_id,
                        "group_label": "京沪组合",
                        "route_batch": False,
                        "origin": "PEK",
                        "destination": "SHA",
                        "departure_date": "2099-08-10",
                        "target_price": 650,
                        "providers": ["ctrip"],
                    },
                )
                self.assertEqual(200, edited.status_code)
                routes = client.get("/api/dashboard").json()["routes"]
                self.assertEqual(2, len(routes))
                self.assertTrue(all(r["group_id"] == group_id for r in routes))
                self.assertIn("2099-08-10", {r["departure_date"] for r in routes})

                # Editing the whole group with a new date replaces old members instead of duplicating.
                whole_edit = client.post(
                    "/api/routes",
                    json={
                        "previous_group_id": group_id,
                        "group_id": group_id,
                        "route_batch": True,
                        "group_label": "京沪组合",
                        "origin_options": ["PEK", "PKX"],
                        "destination_options": ["SHA"],
                        "departure_date": "2099-09-01",
                        "providers": ["ctrip"],
                    },
                )
                self.assertEqual(200, whole_edit.status_code)
                routes_after = client.get("/api/dashboard").json()["routes"]
                self.assertEqual(2, len(routes_after))
                self.assertEqual({"2099-09-01"}, {r["departure_date"] for r in routes_after})
                self.assertEqual({group_id}, {r["group_id"] for r in routes_after})

                # Multi-city single member edit with origin_options on segments must not wipe the group.
                mc_group = client.post(
                    "/api/routes",
                    json={
                        "route_batch": True,
                        "route_type": "multi_city",
                        "group_label": "多程组",
                        "segments": [
                            {"origin": "SEL", "destination": "BJS", "departure_date": "2099-08-01"},
                            {"origin": "BJS", "destination": "ATH", "departure_date": "2099-08-05"},
                        ],
                        "providers": ["ctrip"],
                    },
                )
                self.assertEqual(200, mc_group.status_code)
                # Add a second member manually to the same group to verify single-member edit keeps siblings.
                client.post(
                    "/api/routes",
                    json={
                        "route_type": "multi_city",
                        "group_id": mc_group.json()["group_id"],
                        "group_label": "多程组",
                        "segments": [
                            {"origin": "SEL", "destination": "SHA", "departure_date": "2099-08-01"},
                            {"origin": "SHA", "destination": "ATH", "departure_date": "2099-08-05"},
                        ],
                        "providers": ["ctrip"],
                    },
                )
                all_routes = client.get("/api/dashboard").json()["routes"]
                mc_routes = [r for r in all_routes if r.get("group_label") == "多程组"]
                self.assertEqual(2, len(mc_routes))
                first_mc = mc_routes[0]
                single_mc = client.post(
                    "/api/routes",
                    json={
                        "previous_route_key": first_mc["route_key"],
                        "previous_group_id": "",
                        "group_id": first_mc["group_id"],
                        "route_batch": False,
                        "route_type": "multi_city",
                        "target_price": 1200,
                        "segments": [
                            {**seg, "origin_options": [seg["origin"]], "destination_options": [seg["destination"]]}
                            for seg in first_mc["segments"]
                        ],
                        "providers": ["ctrip"],
                    },
                )
                self.assertEqual(200, single_mc.status_code)
                remaining_mc = [r for r in client.get("/api/dashboard").json()["routes"] if r.get("group_label") == "多程组"]
                self.assertEqual(2, len(remaining_mc))

    def test_null_group_fields_stay_null_and_legacy_none_strings_are_healed(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            _write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                for origin, destination in [("PEK", "SHA"), ("PKX", "CAN")]:
                    response = client.post(
                        "/api/routes",
                        json={
                            "origin": origin,
                            "destination": destination,
                            "departure_date": "2099-08-01",
                            "return_date": "2099-08-05",
                            "group_id": None,
                            "group_label": None,
                            "auto_query_next_run_at": None,
                            "providers": ["ctrip"],
                        },
                    )
                    self.assertEqual(200, response.status_code)

                saved = json.loads(config_path.read_text(encoding="utf-8"))["routes"]
                self.assertEqual(2, len(saved))
                for item in saved:
                    self.assertIsNone(item["group_id"])
                    self.assertIsNone(item["group_label"])
                    self.assertIsNone(item["auto_query_next_run_at"])

                saved[0]["group_id"] = "None"
                saved[0]["group_label"] = "None"
                saved[0]["auto_query_next_run_at"] = "None"
                raw = json.loads(config_path.read_text(encoding="utf-8"))
                raw["routes"] = saved
                config_path.write_text(json.dumps(raw), encoding="utf-8")

                routes = client.get("/api/dashboard").json()["routes"]
                self.assertEqual(2, len(routes))
                for item in routes:
                    self.assertIsNone(item["group_id"])
                    self.assertIsNone(item["group_label"])
                    self.assertIsNone(item["auto_query_next_run_at"])

    def test_concurrent_run_once_dispatch_is_atomic(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            _write_config(config_path)

            import threading

            gate = threading.Event()
            started = threading.Event()

            def slow_run(*_args, **_kwargs):
                started.set()
                gate.wait(timeout=3)
                return {"running": False, "saved": 0, "errors": []}

            with TestClient(create_app(str(config_path))) as client:
                created = client.post(
                    "/api/routes",
                    json={
                        "origin": "SHA",
                        "destination": "PEK",
                        "departure_date": "2099-07-01",
                        "providers": ["ctrip"],
                    },
                )
                self.assertEqual(200, created.status_code)
                with patch("services.app_service.FlightPriceApplication.run_once_blocking", side_effect=slow_run), \
                     patch("services.app_service.FlightPriceApplication.report", return_value={}):
                    first = client.post("/api/run-once")
                    second = client.post("/api/run-once")
                    gate.set()
                self.assertEqual(200, first.status_code)
                self.assertEqual(409, second.status_code)

    def test_parse_json_or_jsonp_helper_in_response_capture(self) -> None:
        self.assertEqual({"ok": True}, parse_json_or_jsonp('{"ok": true}'))
        self.assertEqual(
            {"data": {"adultPrice": 620}},
            parse_json_or_jsonp('mtopjsonp1({"data":{"adultPrice":620}});'),
        )
        self.assertIsNone(parse_json_or_jsonp("not-json"))

    def test_single_route_with_null_options_does_not_become_group(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            _write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                created = client.post(
                    "/api/routes",
                    json={
                        "route_batch": False,
                        "route_type": "one_way",
                        "origin": "PEK",
                        "destination": "SHA",
                        "origin_options": None,
                        "destination_options": None,
                        "departure_date": "2099-07-01",
                        "providers": ["ctrip"],
                    },
                )
                self.assertEqual(200, created.status_code)
                body = created.json()
                self.assertIn("route", body)
                self.assertIsNone(body["route"]["group_id"])
                self.assertIsNone(body["route"]["group_label"])

    def test_single_route_group_supports_paired_expansion(self) -> None:
        from services.route_expander import expand_route_payload

        routes = expand_route_payload(
            {
                "route_batch": True,
                "route_type": "one_way",
                "expansion_mode": "paired",
                "origin_options": ["PEK", "SHA", "CAN"],
                "destination_options": ["NRT", "ICN", "SIN"],
                "departure_date": "2099-07-01",
                "providers": ["ctrip"],
            },
            auto_query_interval_hours=12,
        )
        self.assertEqual(
            [("PEK", "NRT"), ("SHA", "ICN"), ("CAN", "SIN")],
            [(r.origin, r.destination) for r in routes],
        )

    def test_auto_worker_disables_expired_auto_query_routes(self) -> None:
        from scheduling.auto_worker import AutoQueryWorker

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            _write_config(config_path)
            raw = json.loads(config_path.read_text(encoding="utf-8"))
            raw["routes"] = [
                {
                    "origin": "PEK",
                    "destination": "SHA",
                    "departure_date": "2020-01-01",
                    "route_type": "one_way",
                    "cabin": "economy",
                    "transfer_policy": "any",
                    "passengers": 1,
                    "providers": ["ctrip"],
                    "auto_query_enabled": True,
                    "auto_query_interval_hours": 12,
                    "auto_query_next_run_at": "2020-01-01T00:00:00Z",
                }
            ]
            config_path.write_text(json.dumps(raw), encoding="utf-8")

            from core.config_manager import ConfigManager
            from services.app_service import FlightPriceApplication

            app = FlightPriceApplication(ConfigManager(config_path=config_path))
            worker = AutoQueryWorker(app, interval_hours=12, min_gap_minutes=10)
            result = worker.process()
            self.assertEqual(0, result.get("saved", 0))
            app.refresh_config()
            self.assertFalse(app.config.routes[0].auto_query_enabled)
            self.assertIsNone(app.config.routes[0].auto_query_next_run_at)

    def test_browser_profiles_excludes_cli_only_feizhu_and_report_download_works(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            _write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                profiles = client.get("/api/browser-profiles")
                self.assertEqual(200, profiles.status_code)
                names = [item["provider"] for item in profiles.json()["providers"]]
                self.assertIn("ctrip", names)
                self.assertNotIn("feizhu", names)

                report = client.get("/download/report")
                self.assertEqual(200, report.status_code)
                self.assertIn("Flight Price Report", report.text)

                cancel = client.post("/api/run-once/cancel")
                self.assertEqual(200, cancel.status_code)
                self.assertEqual({"cancelling": False}, cancel.json())

    def test_airchina_formal_query_route_validation_snapshot_and_tax_excluded_terms(self) -> None:
        import asyncio
        import threading
        from unittest.mock import AsyncMock

        from core.config_manager import ConfigManager
        from services.query_service import QueryService

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            _write_config(config_path)
            raw = json.loads(config_path.read_text(encoding="utf-8"))
            raw["providers"]["airchina"] = {
                "enabled": True,
                "login_url": "https://www.airchina.com.cn/zh-CN",
                "search_url_template": "https://www.airchina.com.cn/flight/oneway/{origin}-{destination}/{departure_date}",
                "storage_state_file": "./runtime/airchina_state.json",
                "timeout_ms": 10000,
                "min_delay_seconds": 0,
                "max_delay_seconds": 0,
            }
            config_path.write_text(json.dumps(raw), encoding="utf-8")

            from datetime import date, timedelta
            future_dep = (date.today() + timedelta(days=30)).isoformat()
            with TestClient(create_app(str(config_path))) as client:
                # Rejects city-only aggregate code BJS for airchina.
                bad_city = client.post(
                    "/api/routes",
                    json={
                        "origin": "BJS",
                        "destination": "SHA",
                        "departure_date": future_dep,
                        "providers": ["airchina"],
                    },
                )
                self.assertEqual(400, bad_city.status_code)
                self.assertIn("explicit airport", bad_city.json()["detail"])

                # Rejects transfer_only for airchina.
                bad_transfer = client.post(
                    "/api/routes",
                    json={
                        "origin": "PEK",
                        "destination": "SHA",
                        "departure_date": future_dep,
                        "transfer_policy": "transfer_only",
                        "providers": ["airchina"],
                    },
                )
                self.assertEqual(400, bad_transfer.status_code)

                # Accepts explicit one-way single-passenger route.
                ok = client.post(
                    "/api/routes",
                    json={
                        "origin": "PEK",
                        "destination": "SHA",
                        "departure_date": future_dep,
                        "cabin": "economy",
                        "passengers": 1,
                        "providers": ["airchina"],
                    },
                )
                self.assertEqual(200, ok.status_code)
                route_key = ok.json()["route"]["route_key"]

            # Run formal QueryService through the dedicated Air China channel with a mocked validated report.
            manager = ConfigManager(config_path=config_path)
            cfg = manager.load()
            repo = PriceRepository(cfg.database_path)
            repo.initialize()
            qs = QueryService(
                config_manager=manager,
                repository=repo,
                run_lock=threading.Lock(),
                get_config=lambda: cfg,
                refresh_config=lambda: None,
            )
            fake_report = {
                "state": "reference_fares_observed",
                "message": "ok",
                "reference_preview": {
                    "offers": [
                        {
                            "flight_no": "CA1501",
                            "marketing_airline": "CA",
                            "departure_date": "2099-07-01",
                            "departure_time": "08:30",
                            "arrival_time": "10:45",
                            "departure_airport_text": "PEK T3",
                            "arrival_airport_text": "SHA T2",
                            "cabin": "economy",
                            "reference_fare": 720.0,
                        }
                    ]
                },
                "query_policy": {"source": "live"},
            }
            with patch.object(qs, "inspect_airchina_experiment", new=AsyncMock(return_value=fake_report)) as mock_inspect:
                summary = asyncio.run(qs.run_once(provider_filter="airchina"))
            self.assertEqual(1, summary["saved"])
            self.assertEqual([], summary["errors"])
            mock_inspect.assert_awaited_once()
            self.assertEqual("form", mock_inspect.await_args.kwargs["entry_mode"])
            self.assertIsNone(mock_inspect.await_args.kwargs["manual_handler"])

            snaps = repo.fetch_snapshots(provider="airchina", route_key=route_key)
            self.assertEqual(1, len(snaps))
            self.assertEqual(720.0, snaps[0]["price"])
            raw_payload = json.loads(snaps[0]["raw_payload"])
            self.assertEqual("per_person", raw_payload["quote_terms"]["price_basis"])
            self.assertIs(False, raw_payload["quote_terms"]["tax_included"])
            self.assertEqual(1, raw_payload["quote_terms"]["priced_passengers"])

            # Paused/blocked report surfaces clean error without saving a snapshot.
            paused_report = {
                "state": "provider_paused",
                "message": "国航自动查询已暂停；请人工检查后明确恢复。",
            }
            with patch.object(qs, "inspect_airchina_experiment", new=AsyncMock(return_value=paused_report)):
                paused_summary = asyncio.run(qs.run_once(provider_filter="airchina"))
            self.assertEqual(0, paused_summary["saved"])
            self.assertEqual(1, len(paused_summary["errors"]))
            self.assertIn("国航自动查询已暂停", paused_summary["errors"][0])

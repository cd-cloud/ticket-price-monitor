import asyncio
import gc
import json
import logging
import os
import socket
import sqlite3
import stat
import tempfile
import threading
import time
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from browser.browser_session_manager import BrowserSessionManager
from core.config_manager import ConfigConflictError, ConfigManager, RouteQuery
from core.data_storage import PriceRepository, PriceSnapshot
from core.state_store import get_state_store
from experiments.experimental_browser_session import ExperimentalBrowserSession
from providers import ctrip, ctrip_itinerary, ctrip_network_parser
from providers.ctrip_tail_runner import CtripTailDiscoveryRunner, _TailUserCancelled
from scheduling.auto_worker import AutoQueryWorker
from services.app_service import FlightPriceApplication, PrivateRotatingFileHandler, configure_logging
from services.execution_coordinator import ExecutionCoordinator
from services.query_service import QueryService, _RunCancelled
from services.report_service import ReportService
from services.run_summary import RunSummaryStore
from tail.tail_jobs import TailDiscoveryJobManager
from web.web_ui import _read_recent_log, create_app


FUTURE_DATE = "2099-06-01"
FUTURE_RETURN = "2099-06-08"
NEW_DATE = "2099-07-01"
NEW_RETURN = "2099-07-08"


def write_app_config(config_path: Path, tmp_dir: Path) -> None:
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
                "login_url": "https://example.test/ac",
                "search_url_template": "https://example.test/ac/{origin}-{destination}",
                "storage_state_file": str(runtime_dir / "ac_state.json"),
            },
        },
        "routes": [],
    }
    config_path.write_text(json.dumps(payload), encoding="utf-8")


def make_snapshot(route: RouteQuery, price: float = 680.0) -> PriceSnapshot:
    return PriceSnapshot(
        provider="ctrip",
        route_key=route.route_key,
        origin=route.origin,
        destination=route.destination,
        departure_date=route.departure_date,
        return_date=route.return_date,
        cabin=route.cabin,
        passengers=route.passengers,
        currency="CNY",
        price=price,
        observed_at="2026-11-01T10:00:00Z",
        scraped_at="2026-11-01T10:00:05Z",
        notes=[],
        raw_payload={"best_offer": {"row_text": "CA1234 08:00 10:00"}},
    )


class ChromeLockRecoveryTests(unittest.TestCase):
    def test_stale_symlink_lock_is_recognized_and_cleaned(self) -> None:
        if os.name != "posix":
            self.skipTest("POSIX symlink locks only")
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = SimpleNamespace(
                runtime_dir=Path(tmp_dir),
                browser_backend="chrome",
                browser_backend_fallbacks=[],
                providers={},
                headless=True,
                browser_channel=None,
            )
            manager = BrowserSessionManager(config)
            provider = SimpleNamespace(name="ctrip", browser_backend="chrome", browser_backend_fallbacks=[])
            profile_dir = manager.persistent_profile_path_for_backend(provider, "chrome", "default")
            profile_dir.mkdir(parents=True, exist_ok=True)
            dead_target = f"{socket.gethostname()}-99999999"
            (profile_dir / "SingletonLock").symlink_to(dead_target)
            (profile_dir / "SingletonSocket").symlink_to(str(Path(tmp_dir) / "missing.sock"))
            (profile_dir / "SingletonCookie").symlink_to(dead_target)

            self.assertFalse(manager.chrome_profile_is_locked(profile_dir))
            result = manager.clean_chrome_profile_site_data(provider, "chrome", profile_name="default")
            self.assertEqual([], result["skipped"])
            self.assertFalse((profile_dir / "SingletonLock").is_symlink())
            self.assertFalse((profile_dir / "SingletonSocket").is_symlink())
            self.assertFalse((profile_dir / "SingletonCookie").is_symlink())

    def test_pid_reuse_by_non_chrome_process_is_not_treated_as_locked(self) -> None:
        if os.name != "posix":
            self.skipTest("POSIX symlink locks only")
        with tempfile.TemporaryDirectory() as tmp_dir:
            profile_dir = Path(tmp_dir)
            (profile_dir / "SingletonLock").symlink_to(f"{socket.gethostname()}-{os.getpid()}")
            self.assertFalse(BrowserSessionManager.chrome_profile_is_locked(profile_dir))

    def test_regular_lock_file_and_foreign_host_symlink_remain_conservatively_locked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            profile_dir = Path(tmp_dir) / "regular"
            profile_dir.mkdir()
            (profile_dir / "SingletonLock").write_text("12345", encoding="utf-8")
            self.assertTrue(BrowserSessionManager.chrome_profile_is_locked(profile_dir))

            foreign_dir = Path(tmp_dir) / "foreign"
            foreign_dir.mkdir()
            (foreign_dir / "SingletonLock").symlink_to("some-other-host-12345")
            self.assertTrue(BrowserSessionManager.chrome_profile_is_locked(foreign_dir))


class QueryCancellationTests(unittest.TestCase):
    def _make_query_service(self, tmp_dir: str) -> QueryService:
        config_path = Path(tmp_dir) / "config.json"
        write_app_config(config_path, Path(tmp_dir))
        manager = ConfigManager(config_path=config_path)
        config = manager.load()
        repo = PriceRepository(config.database_path)
        repo.initialize()
        return QueryService(
            config_manager=manager,
            repository=repo,
            run_lock=threading.Lock(),
            get_config=lambda: config,
            refresh_config=lambda: None,
        )

    def test_await_with_cancel_does_not_leak_executor_threads_on_asyncio_run_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            service = self._make_query_service(tmp_dir)
            started = time.monotonic()
            value = asyncio.run(service._await_with_cancel(asyncio.sleep(0.01, result=42), timeout_seconds=2))
            self.assertEqual(42, value)
            self.assertLess(time.monotonic() - started, 2)

    def test_await_with_cancel_interrupts_slow_coroutine_promptly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            service = self._make_query_service(tmp_dir)

            async def slow():
                await asyncio.sleep(30)

            async def trigger_cancel():
                await asyncio.sleep(0.05)
                service._cancel_event.set()

            async def scenario():
                asyncio.create_task(trigger_cancel())
                with self.assertRaises(_RunCancelled):
                    await service._await_with_cancel(slow(), timeout_seconds=10)

            started = time.monotonic()
            asyncio.run(scenario())
            self.assertLess(time.monotonic() - started, 3)

    def test_airchina_batch_reuses_persistent_session_without_cross_pool_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            service = self._make_query_service(tmp_dir)
            ac_date = (datetime.now(timezone.utc).date() + timedelta(days=30)).isoformat()
            routes = [
                RouteQuery("PEK", "SHA", ac_date, providers=["airchina"]),
                RouteQuery("SHA", "CAN", ac_date, providers=["airchina"]),
                RouteQuery("PEK", "CTU", ac_date, providers=["airchina"]),
            ]
            provider_cfg = SimpleNamespace(name="airchina", enabled=True)
            config = SimpleNamespace(providers={"airchina": provider_cfg})
            calls: list[str] = []
            releases: list[str] = []
            pools: list[object] = []
            stages_seen: list[str | None] = []
            service.airchina_session_release = lambda: releases.append("released")

            async def fake_inspect(route_arg, **kwargs):
                calls.append(f"inspected:{route_arg.route_key}")
                pools.append(kwargs.get("session_pool"))
                self.assertFalse(kwargs.get("reference_cache"))
                self.assertEqual("persistent", kwargs.get("session_mode"))
                self.assertEqual("form", kwargs.get("entry_mode"))
                kwargs["progress"]("reading_results")
                stages_seen.append(service.last_run_summary.get("current_stage"))
                return {
                    "state": "reference_fares_observed",
                    "reference_preview": {
                        "offers": [{
                            "reference_fare": 800,
                            "flight_no": "CA1501",
                            "departure_time": "08:00",
                            "arrival_time": "10:00",
                            "cabin": "economy",
                        }]
                    },
                    "query_policy": {"source": "live"},
                }

            targets = [(route, "airchina", provider_cfg) for route in routes]
            try:
                with patch.object(QueryService, "inspect_airchina_experiment", side_effect=fake_inspect):
                    saved, _, _, _, _ = asyncio.run(service._query_airchina_provider_routes(
                        config, targets, [], total_targets=3
                    ))
            finally:
                service.close_airchina_monitor_session()
            self.assertEqual(3, saved)
            self.assertEqual([], releases, "批前不得无条件跨池 release 杀实验窗口")
            self.assertEqual([f"inspected:{route.route_key}" for route in routes], calls)
            self.assertEqual(3, len(pools))
            self.assertIsNotNone(pools[0])
            self.assertTrue(all(pool is pools[0] for pool in pools))
            self.assertEqual(["国航：正在加载航班列表"] * 3, stages_seen)
            self.assertEqual("", service.last_run_summary["current_stage"])
            self.assertEqual({}, service.last_run_summary["route_error_details"])


class SchedulerAndLockTests(unittest.TestCase):
    def test_update_route_next_run_retries_config_conflict_without_mutating_cache_early(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            manager = ConfigManager(config_path=config_path)
            config = manager.load()
            route = RouteQuery(
                "SHA", "PEK", FUTURE_DATE, providers=["ctrip"],
                auto_query_enabled=True, auto_query_next_run_at="2026-11-01T00:00:00Z",
            )
            config.routes = [route]
            original_due = route.auto_query_next_run_at
            attempts = 0

            def save_with_conflict(_routes):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise ConfigConflictError("conflict")

            service = SimpleNamespace(
                config=config,
                config_manager=SimpleNamespace(lock=threading.Lock(), save_routes=save_with_conflict),
                refresh_config=lambda: None,
            )
            worker = AutoQueryWorker(service, interval_hours=12, min_gap_minutes=10)
            started = datetime(2026, 11, 1, 1, 0, tzinfo=timezone.utc)
            worker.update_route_next_run(route.route_key, started_at=started)

            self.assertEqual(2, attempts)
            self.assertNotEqual(original_due, route.auto_query_next_run_at)

    def test_cross_process_scheduler_lease_prevents_duplicate_workers(self) -> None:
        if os.name != "posix":
            self.skipTest("fcntl lease only")
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = SimpleNamespace(runtime_dir=Path(tmp_dir))
            service = SimpleNamespace(config=config, refresh_config=lambda: None, cancel_active_query=lambda: False)
            worker_a = AutoQueryWorker(service, interval_hours=12, min_gap_minutes=10)
            worker_b = AutoQueryWorker(service, interval_hours=12, min_gap_minutes=10)
            self.assertTrue(worker_a.acquire_scheduler_lease())
            try:
                self.assertFalse(worker_b.start())
            finally:
                worker_a.stop()
            self.assertTrue(worker_b.acquire_scheduler_lease())
            worker_b.stop()

    def test_try_claim_background_query_holds_run_lock_until_release(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            app = FlightPriceApplication(ConfigManager(config_path=config_path))
            self.assertFalse(app.is_query_busy())
            self.assertTrue(app.try_claim_background_query())
            try:
                self.assertTrue(app.is_query_busy())
                self.assertFalse(app.try_claim_background_query())
            finally:
                app.release_background_query()
            self.assertFalse(app.is_query_busy())


class RouteHistoryRebindTests(unittest.TestCase):
    def test_single_route_date_edit_preserves_dashboard_price_and_history(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            app = FlightPriceApplication(ConfigManager(config_path=config_path))
            created = app.upsert_route({
                "origin": "SHA", "destination": "PEK",
                "departure_date": FUTURE_DATE, "return_date": FUTURE_RETURN,
                "providers": ["ctrip"],
            })["route"]
            old_route = RouteQuery("SHA", "PEK", FUTURE_DATE, return_date=FUTURE_RETURN, providers=["ctrip"])
            app.repository.insert_snapshot(make_snapshot(old_route, price=720))

            updated = app.upsert_route({
                "previous_route_key": created["route_key"],
                "origin": "SHA", "destination": "PEK",
                "departure_date": NEW_DATE, "return_date": NEW_RETURN,
                "providers": ["ctrip"],
            })["route"]
            self.assertNotEqual(created["route_key"], updated["route_key"])

            dashboard = app.dashboard_payload()
            task = next(item for item in dashboard["tasks"] if item["route_key"] == updated["route_key"])
            self.assertEqual(720, task["latest_price"])
            history = app.route_price_history(updated["route_key"], provider="ctrip")
            self.assertEqual(1, len(history["points"]))
            rows = app.repository.fetch_route_price_history(updated["route_key"], provider="ctrip")
            self.assertEqual(1, len(rows))
            self.assertEqual(updated["route_key"], rows[0]["route_key"])
            self.assertEqual(FUTURE_DATE, rows[0]["departure_date"])

    def test_group_date_edit_rebinds_each_city_pair_snapshots(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            app = FlightPriceApplication(ConfigManager(config_path=config_path))
            group = app.upsert_route({
                "origin": ["SHA", "CAN"], "destination": "PEK",
                "departure_date": FUTURE_DATE, "providers": ["ctrip"],
                "group_id": "grp_1", "group_label": "华北行",
            })
            self.assertEqual(2, group["created"])
            app.repository.insert_snapshot(make_snapshot(RouteQuery("SHA", "PEK", FUTURE_DATE, group_id="grp_1"), 650))
            app.repository.insert_snapshot(make_snapshot(RouteQuery("CAN", "PEK", FUTURE_DATE, group_id="grp_1"), 880))

            updated = app.upsert_route({
                "previous_group_id": "grp_1",
                "origin": ["SHA", "CAN"], "destination": "PEK",
                "departure_date": NEW_DATE, "providers": ["ctrip"],
                "group_id": "grp_1", "group_label": "华北行",
            })
            self.assertEqual(2, updated["created"])
            sha_key = RouteQuery("SHA", "PEK", NEW_DATE).route_key
            can_key = RouteQuery("CAN", "PEK", NEW_DATE).route_key
            self.assertEqual(650, app.repository.latest_snapshot("ctrip", sha_key)["price"])
            self.assertEqual(880, app.repository.latest_snapshot("ctrip", can_key)["price"])


class TailJobAndCancelTests(unittest.TestCase):
    def test_verification_gate_distinguishes_user_cancel_from_timeout(self) -> None:
        async def scenario():
            runner = CtripTailDiscoveryRunner(SimpleNamespace(
                ctrip_runtime=None, ctrip_browser=None,
                ctrip_tail=SimpleNamespace(
                    _ctrip_verification_detected=lambda _p: asyncio.sleep(0, result=True),
                    _wait_for_ctrip_verification_continue=lambda *_a, **_kw: asyncio.sleep(0, result=False),
                ),
                app_config=SimpleNamespace(providers={"ctrip": None}),
                TAIL_DISCOVERY_CANDIDATE_TIMEOUT_SECONDS=10,
                _close_context_quietly=lambda _c: asyncio.sleep(0),
                _save_storage_state_if_allowed=lambda *_a: asyncio.sleep(0),
            ))
            attempt = {"destination": "KMG", "status": "started"}
            with self.assertRaises(_TailUserCancelled):
                await runner._verification_gate(None, None, attempt, None, lambda: True, None)
            with self.assertRaisesRegex(RuntimeError, "verification_timeout"):
                await runner._verification_gate(None, None, attempt, None, lambda: False, None)

        asyncio.run(scenario())

    def test_cancel_during_verification_finishes_as_cancelled_not_paused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo = PriceRepository(Path(tmp_dir) / "jobs.db")
            repo.initialize()

            def runner(_payload, progress_callback=None, cancel_checker=None):
                if progress_callback:
                    progress_callback({"stage": "needs_verification", "message": "verify"})
                return {
                    "running": False, "cancelled": True, "stop_reason": "cancelled",
                    "progress": {"stage": "needs_verification", "message": "verify"},
                    "errors": [],
                }

            manager = TailDiscoveryJobManager(runner, repo)
            job = manager.submit({"origin": "BJS"})
            for _ in range(40):
                current = manager.get(job["job_id"])
                if current["status"] in {"cancelled", "finished", "failed", "paused"}:
                    break
                time.sleep(0.02)
            self.assertEqual("cancelled", current["status"])
            self.assertEqual("cancelled", current["progress"]["stage"])

    def test_terminal_jobs_are_pruned_while_active_jobs_are_kept(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo = PriceRepository(Path(tmp_dir) / "jobs.db")
            repo.initialize()
            manager = TailDiscoveryJobManager(lambda _payload: {}, repo)
            for index in range(65):
                job = {
                    "job_id": f"done-{index}", "status": "finished",
                    "created_at": "2026-11-01T00:00:00Z",
                    "updated_at": f"2026-11-01T00:{index // 60:02d}:{index % 60:02d}Z",
                    "payload": {}, "progress": {}, "result": None, "error": None,
                }
                manager._jobs[f"done-{index}"] = job
                repo.upsert_tail_discovery_job(job)
            manager._jobs["active-1"] = {
                "job_id": "active-1", "status": "running", "updated_at": "2026-11-01T00:00:00Z",
                "progress": {}, "cancel_requested": False,
            }
            manager._update("done-64", status="finished")
            self.assertEqual(51, len(manager._jobs))
            self.assertIn("active-1", manager._jobs)
            self.assertNotIn("done-0", manager._jobs)
            self.assertEqual("finished", manager.get("done-0")["status"])

            manager.cancel_active()
            self.assertTrue(manager._jobs["active-1"]["cancel_requested"])


class LogTailReadTests(unittest.TestCase):
    def test_read_recent_log_reads_only_tail_and_sanitizes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            log_path = Path(tmp_dir) / "big.log"
            lines = [f"line-{idx:05d}-" + ("x" * 300) for idx in range(5000)]
            lines.append("final line token=SUPER_SECRET_VALUE")
            log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            result = _read_recent_log(log_path)
            self.assertEqual(120, len(result))
            self.assertIn("line-04999", result[-2])
            self.assertIn("final line", result[-1])
            self.assertNotIn("SUPER_SECRET_VALUE", result[-1])
            self.assertNotIn("line-00000", "\n".join(result))


class CtripDomesticRoundTripTests(unittest.TestCase):
    @staticmethod
    def _domestic_payload(*, combined: bool, top_level_price=None):
        segments = [
            {
                "segmentNo": 1,
                "flightList": [{
                    "sequenceNo": 1, "marketAirlineCode": "CA", "flightNo": "CA1234",
                    "departureCityCode": "BJS", "departureAirportCode": "PEK",
                    "arrivalCityCode": "SHA", "arrivalAirportCode": "SHA",
                    "departureDateTime": "2027-01-10 08:00:00", "arrivalDateTime": "2027-01-10 10:00:00",
                }],
            }
        ]
        units = [{
            "segmentNo": 1, "adultPrice": 500, "adultTax": 50,
            "flightSeatList": [{"segmentNo": 1, "sequenceNo": 1, "cabinClass": "Y"}],
        }]
        if combined:
            segments.append({
                "segmentNo": 2,
                "flightList": [{
                    "sequenceNo": 1, "marketAirlineCode": "CA", "flightNo": "CA5678",
                    "departureCityCode": "SHA", "departureAirportCode": "SHA",
                    "arrivalCityCode": "BJS", "arrivalAirportCode": "PEK",
                    "departureDateTime": "2027-01-15 18:00:00", "arrivalDateTime": "2027-01-15 20:00:00",
                }],
            })
            units.append({
                "segmentNo": 2, "adultPrice": 600, "adultTax": 50,
                "flightSeatList": [{"segmentNo": 2, "sequenceNo": 1, "cabinClass": "Y"}],
            })
        price = {"priceUnitList": units}
        if top_level_price is not None:
            price["adultPrice"] = top_level_price
        return {
            "url": "https://flights.ctrip.com/soa2/flight/search",
            "status": 200,
            "payload": {"data": {"flightItineraryList": [{"flightSegments": segments, "priceList": [price]}]}},
        }

    def test_total_price_sums_price_unit_list_when_top_level_missing_or_first_leg_only(self) -> None:
        payload = self._domestic_payload(combined=True)
        price = payload["payload"]["data"]["flightItineraryList"][0]["priceList"][0]
        self.assertEqual(1200, ctrip_itinerary.total_price(price))
        price["adultPrice"] = 500
        self.assertEqual(1200, ctrip_itinerary.total_price(price))
        price["adultPrice"] = 1100
        price["adultTax"] = 100
        self.assertEqual(1200, ctrip_itinerary.total_price(price))

    def test_resolve_round_trip_selects_outbound_then_validates_combined_quote(self) -> None:
        route = RouteQuery("BJS", "SHA", "2027-01-10", return_date="2027-01-15", cabin="economy")
        outbound_only = [self._domestic_payload(combined=False)]
        combined = [self._domestic_payload(combined=True, top_level_price=500)]
        batches: list[str] = []

        class FakePage:
            async def wait_for_timeout(self, _ms):
                return None

        class FakeRuntime:
            offer_details_type = lambda self, **kw: SimpleNamespace(**kw)

            async def extract_offer(self, _provider, _route, _page, store):
                match = ctrip_network_parser.extract_single_route_match_from_network(store, route)
                if match is None:
                    raise RuntimeError("Ctrip quote unverified: no exact itinerary matches")
                return SimpleNamespace(price=match["total_price"], matched_quote=match)

            async def dismiss_ctrip_login_overlays(self, *_a):
                return None

            async def wait_for_results(self, *_a):
                return None

            async def warm_ctrip_result_data(self, _page, store):
                store.clear()
                store.extend(deepcopy(combined))

        def fake_begin_batch(store):
            batches.append("new_batch")
            store.clear()

        provider = SimpleNamespace(timeout_ms=5000)
        with patch("providers.ctrip.begin_response_batch", side_effect=fake_begin_batch), \
             patch("providers.ctrip.ctrip_page.select_outbound_flight", new_callable=AsyncMock, return_value=True) as select_mock:
            offer = asyncio.run(ctrip.resolve_round_trip_offer(
                FakeRuntime(), provider, route, FakePage(), list(outbound_only)
            ))
        self.assertEqual(["new_batch"], batches)
        self.assertEqual(1, select_mock.call_count)
        self.assertEqual(1200, offer.price)
        self.assertEqual("leg_1_selected", offer.matched_quote["round_trip_flow"])
        self.assertEqual(2, len(offer.matched_quote["details"]))

    def test_resolve_round_trip_fails_clearly_when_no_combined_quote_arrives(self) -> None:
        route = RouteQuery("BJS", "SHA", "2027-01-10", return_date="2027-01-15", cabin="economy")
        outbound_only = [self._domestic_payload(combined=False)]

        class FakePage:
            async def wait_for_timeout(self, _ms):
                return None

        class FakeRuntime:
            async def extract_offer(self, *_a):
                raise RuntimeError("Ctrip quote unverified: no exact itinerary matches")

            async def dismiss_ctrip_login_overlays(self, *_a):
                return None

            async def wait_for_results(self, *_a):
                return None

            async def warm_ctrip_result_data(self, *_a):
                return None

        provider = SimpleNamespace(timeout_ms=5000)
        with patch("providers.ctrip.begin_response_batch", side_effect=lambda store: store.clear()), \
             patch("providers.ctrip.ctrip_page.select_outbound_flight", new_callable=AsyncMock, return_value=True):
            with self.assertRaisesRegex(RuntimeError, "combined round-trip fare"):
                asyncio.run(ctrip.resolve_round_trip_offer(
                    FakeRuntime(), provider, route, FakePage(), list(outbound_only)
                ))


class LocalHostProtectionTests(unittest.TestCase):
    def test_dns_rebinding_host_is_rejected_for_reads_and_writes(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            with patch.dict(os.environ, {"FLIGHT_TRACKER_UI_TOKEN": ""}):
                with TestClient(create_app(str(config_path))) as client:
                    for host in (
                        "evil-rebind.attacker.com:8765",
                        "127.0.0.1.nip.io:8765",
                        "attacker.com@127.0.0.1:8765",
                        "8.8.8.8:8765",
                    ):
                        headers = {
                            "Host": host,
                            "Origin": f"http://{host}",
                            "Sec-Fetch-Site": "same-origin",
                        }
                        write_resp = client.post(
                            "/api/routes",
                            headers=headers,
                            json={
                                "origin": "SHA", "destination": "PEK",
                                "departure_date": FUTURE_DATE, "providers": ["ctrip"],
                            },
                        )
                        read_resp = client.get("/api/dashboard", headers={"Host": host})
                        self.assertEqual(403, write_resp.status_code, host)
                        self.assertEqual(403, read_resp.status_code, host)

                    for host in ("localhost:8765", "127.0.0.1:8765", "[::1]:8765", "192.168.1.8:8765", "my-mac.local:8765"):
                        resp = client.get("/api/health", headers={"Host": host})
                        self.assertEqual(200, resp.status_code, host)

            manager = ConfigManager(config_path=config_path)
            self.assertEqual([], manager.load().routes)


class TailSubmitLockClaimTests(unittest.TestCase):
    def test_submit_claims_run_lock_immediately_and_releases_after_worker_finishes(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            app = FlightPriceApplication(ConfigManager(config_path=config_path))
            gate = threading.Event()
            entered = threading.Event()

            async def fake_run(_service, _request, _payload, _progress_callback=None, _cancel_checker=None, _verification_continue_checker=None):
                entered.set()
                await asyncio.to_thread(gate.wait, 3)
                return {"running": False, "saved": 0, "errors": [], "results": []}

            with patch("tail.tail_discovery_service.TailDiscoveryService._run", new=fake_run):
                job = app.submit_tail_discovery({
                    "provider": "ctrip", "origin": "SHA", "transfer": "PEK",
                    "departure_date": FUTURE_DATE, "candidates": ["KMG"],
                })
                self.assertTrue(entered.wait(timeout=2))
                self.assertTrue(app.is_query_busy())
                self.assertFalse(app.try_claim_background_query())
                gate.set()
                for _ in range(50):
                    if app.tail_discovery_job(job["job_id"])["status"] == "finished":
                        break
                    time.sleep(0.02)
            self.assertFalse(app.is_query_busy())
            self.assertTrue(app.try_claim_background_query())
            app.release_background_query()

    def test_failed_submit_releases_run_lock_and_busy_schedule_defers_without_advancing(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            app = FlightPriceApplication(ConfigManager(config_path=config_path))
            with patch.object(app.tail_discovery_manager.job_manager, "submit", side_effect=RuntimeError("db down")):
                with self.assertRaisesRegex(RuntimeError, "db down"):
                    app.submit_tail_discovery({
                        "provider": "ctrip", "origin": "SHA", "transfer": "PEK",
                        "departure_date": FUTURE_DATE, "candidates": ["KMG"],
                    })
            self.assertFalse(app.is_query_busy())

            moment = datetime(2026, 12, 12, 1, 0, tzinfo=timezone.utc)
            schedule = app.tail_schedule_service.save_schedule({
                "provider": "ctrip", "origin": "SHA", "transfer": "PEK",
                "departure_date": FUTURE_DATE, "candidates": ["KMG"],
                "interval_days": 1, "run_time": "00:00",
            }, now=moment - timedelta(hours=1))
            due_at = "2026-12-12T00:00:00Z"
            app.repository.record_tail_schedule_run(schedule["schedule_id"], next_run_at=due_at)
            self.assertTrue(app.try_claim_background_query())
            try:
                result = app.tail_schedule_service.process_due(now=moment)
            finally:
                app.release_background_query()
            self.assertEqual("deferred_busy", result["processed"][0]["status"])
            self.assertEqual(due_at, app.tail_schedule_service._require_schedule(schedule["schedule_id"])["next_run_at"])


class RouteCollisionTests(unittest.TestCase):
    def test_editing_route_into_existing_route_is_rejected_without_polluting_history(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            app = FlightPriceApplication(ConfigManager(config_path=config_path))
            route_a = app.upsert_route({
                "origin": "SHA", "destination": "PEK", "departure_date": FUTURE_DATE, "providers": ["ctrip"],
            })["route"]
            route_b = app.upsert_route({
                "origin": "SHA", "destination": "PEK", "departure_date": NEW_DATE, "providers": ["ctrip"],
            })["route"]
            app.repository.insert_snapshot(make_snapshot(RouteQuery("SHA", "PEK", FUTURE_DATE), price=555))
            app.repository.insert_snapshot(make_snapshot(RouteQuery("SHA", "PEK", NEW_DATE), price=999))

            with self.assertRaisesRegex(ValueError, "已存在相同航线"):
                app.upsert_route({
                    "previous_route_key": route_a["route_key"],
                    "origin": "SHA", "destination": "PEK", "departure_date": NEW_DATE,
                    "providers": ["ctrip"],
                })

            keys = [item["route_key"] for item in app.list_routes()]
            self.assertEqual({route_a["route_key"], route_b["route_key"]}, set(keys))
            history_b = app.repository.fetch_route_price_history(route_b["route_key"])
            self.assertEqual([(NEW_DATE, 999.0)], [(row["departure_date"], row["price"]) for row in history_b])

    def test_group_edit_colliding_with_standalone_route_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            app = FlightPriceApplication(ConfigManager(config_path=config_path))
            standalone = app.upsert_route({
                "origin": "SHA", "destination": "PEK", "departure_date": NEW_DATE, "providers": ["ctrip"],
            })["route"]
            group = app.upsert_route({
                "origin": ["SHA", "CAN"], "destination": "PEK",
                "departure_date": FUTURE_DATE, "providers": ["ctrip"], "group_label": "Group",
            })
            with self.assertRaisesRegex(ValueError, "重复"):
                app.upsert_route({
                    "previous_group_id": group["group_id"],
                    "origin": ["SHA", "CAN"], "destination": "PEK",
                    "departure_date": NEW_DATE, "providers": ["ctrip"], "group_label": "Group",
                })
            self.assertEqual(3, len(app.list_routes()))
            self.assertIn(standalone["route_key"], {item["route_key"] for item in app.list_routes()})


class CtripPriceUnitOneToOneTests(unittest.TestCase):
    def test_same_segment_or_ambiguous_units_are_never_summed(self) -> None:
        same_segment = {
            "priceUnitList": [
                {"adultPrice": 500, "flightSeatList": [{"segmentNo": 1, "sequenceNo": 1, "cabinClass": "Y"}]},
                {"adultPrice": 300, "flightSeatList": [{"segmentNo": 1, "sequenceNo": 2, "cabinClass": "Y"}]},
            ]
        }
        self.assertIsNone(ctrip_itinerary.total_price(same_segment))

        mixed_segments = {
            "priceUnitList": [
                {"adultPrice": 500, "flightSeatList": [
                    {"segmentNo": 1, "sequenceNo": 1, "cabinClass": "Y"},
                    {"segmentNo": 2, "sequenceNo": 1, "cabinClass": "Y"},
                ]},
                {"adultPrice": 300, "flightSeatList": [{"segmentNo": 2, "sequenceNo": 1, "cabinClass": "Y"}]},
            ]
        }
        self.assertIsNone(ctrip_itinerary.total_price(mixed_segments))

        single_combined_unit = {
            "priceUnitList": [{
                "adultPrice": 700, "adultTax": 100,
                "flightSeatList": [
                    {"segmentNo": 1, "sequenceNo": 1, "cabinClass": "Y"},
                    {"segmentNo": 2, "sequenceNo": 1, "cabinClass": "Y"},
                ],
            }]
        }
        self.assertEqual(800, ctrip_itinerary.total_price(single_combined_unit))


class LogAndReportHardeningTests(unittest.TestCase):
    def test_rotated_log_file_preserves_private_permissions(self) -> None:
        if os.name == "nt":
            self.skipTest("POSIX file mode only")
        with tempfile.TemporaryDirectory() as tmp_dir:
            log_file = Path(tmp_dir) / "private.log"
            configure_logging(log_file)
            logger = logging.getLogger("test_private_rotate")
            try:
                for handler in logging.getLogger().handlers:
                    if isinstance(handler, PrivateRotatingFileHandler):
                        handler.maxBytes = 256
                for index in range(20):
                    logger.info("private line %s %s", index, "x" * 40)
                mode = stat.S_IMODE(log_file.stat().st_mode)
                self.assertEqual(0o600, mode)
            finally:
                for handler in list(logging.getLogger().handlers):
                    if isinstance(handler, RotatingFileHandler):
                        handler.close()
                        logging.getLogger().removeHandler(handler)

    def test_route_report_queries_only_requested_route_without_raw_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            config = ConfigManager(config_path=config_path).load()
            repo = PriceRepository(config.database_path)
            repo.initialize()
            route_a = RouteQuery("SHA", "PEK", FUTURE_DATE)
            route_b = RouteQuery("CAN", "PEK", FUTURE_DATE)
            repo.insert_snapshot(make_snapshot(route_a, price=600))
            repo.insert_snapshot(make_snapshot(route_b, price=900))
            service = ReportService(config=config, repository=repo)

            with patch.object(repo, "fetch_snapshots", wraps=repo.fetch_snapshots) as spy:
                paths = service.report(route_key=route_a.route_key, provider="ctrip")
            spy.assert_called_once_with(
                provider="ctrip", route_key=route_a.route_key, include_raw_payload=True
            )
            markdown = Path(paths["markdown_path"]).read_text(encoding="utf-8")
            self.assertIn(route_a.route_key, markdown)
            self.assertNotIn(route_b.route_key, markdown)


class ExecutionCoordinatorTests(unittest.TestCase):
    def test_cross_thread_lease_handoff_is_idempotent_and_tracks_owner(self) -> None:
        coordinator = ExecutionCoordinator()
        lease = coordinator.try_acquire("dispatcher")
        self.assertIsNotNone(lease)
        self.assertTrue(coordinator.is_busy())
        self.assertEqual("dispatcher", coordinator.active_owner())
        self.assertIsNone(coordinator.try_acquire("competitor"))

        observed: list[str] = []

        def worker():
            with lease:
                with coordinator.admit("worker", lease=lease) as admission:
                    self.assertIs(admission, lease)
                    observed.append(coordinator.active_owner())
                lease.release()  # second release must be a safe no-op

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(timeout=3)
        self.assertEqual(["dispatcher"], observed)
        self.assertFalse(coordinator.is_busy())
        self.assertIsNone(coordinator.active_owner())
        self.assertIsNotNone(coordinator.try_acquire("next"))

    def test_tail_submit_payload_stays_pure_json_without_lock_flags(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            app = FlightPriceApplication(ConfigManager(config_path=config_path))
            gate = threading.Event()

            async def fake_run(_service, _request, _payload, *_args, **_kwargs):
                await asyncio.to_thread(gate.wait, 2)
                return {"running": False, "saved": 0, "errors": [], "results": []}

            with patch("tail.tail_discovery_service.TailDiscoveryService._run", new=fake_run):
                job = app.submit_tail_discovery({
                    "provider": "ctrip", "origin": "SHA", "transfer": "PEK",
                    "departure_date": FUTURE_DATE, "candidates": ["KMG"],
                })
                self.assertNotIn("_run_lock_claimed", job["payload"])
                self.assertEqual("tail_discovery", app.coordinator.active_owner())
                gate.set()
                for _ in range(50):
                    if app.tail_discovery_job(job["job_id"])["status"] == "finished":
                        break
                    time.sleep(0.02)
            self.assertFalse(app.is_query_busy())


class UnifiedStateAndSchedulerTests(unittest.TestCase):
    def test_legacy_profile_state_json_migrates_to_sqlite_and_updates_session_revision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            config = ConfigManager(config_path=config_path).load()
            legacy = config.runtime_dir / "browser_profiles" / "profile_state.json"
            legacy.parent.mkdir(parents=True, exist_ok=True)
            legacy.write_text(json.dumps({"ctrip": {"chrome": {"forced_profile": "ctrip-v2-recovery"}}}), encoding="utf-8")

            manager = BrowserSessionManager(config)
            first_revision = manager.profile_state_revision()
            self.assertFalse(legacy.exists())
            self.assertEqual(
                "ctrip-v2-recovery",
                manager._profile_state()["ctrip"]["chrome"]["forced_profile"],
            )

            manager._write_profile_state({"ctrip": {"chrome": {"forced_profile": None}}})
            self.assertNotEqual(first_revision, manager.profile_state_revision())
            self.assertFalse(legacy.exists())

    def test_run_summary_store_restores_last_terminal_summary_across_restart(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            app = FlightPriceApplication(ConfigManager(config_path=config_path))
            app.run_summary.running(started_at="2026-12-12T01:00:00Z", total_targets=2)
            app.run_summary.finished(saved=2, errors=[], finished_at="2026-12-12T01:01:00Z")

            restarted = FlightPriceApplication(ConfigManager(config_path=config_path))
            summary = restarted.run_summary.get()
            self.assertFalse(summary["running"])
            self.assertEqual(2, summary["saved"])
            self.assertEqual("2026-12-12T01:01:00Z", summary["finished_at"])

    def test_unified_interval_worker_runs_filtered_queries_and_tail_schedules(self) -> None:
        calls: list[object] = []
        service = SimpleNamespace(
            config=SimpleNamespace(runtime_dir=None),
            refresh_config=lambda: None,
            run_once_blocking=lambda provider_filter=None: (
                calls.append(provider_filter) or {"running": False, "saved": 1, "errors": []}
            ),
            report=lambda: calls.append("report"),
            tail_schedule_service=SimpleNamespace(process_due=lambda: calls.append("tail")),
        )
        worker = AutoQueryWorker(service, interval_hours=12, min_gap_minutes=10, provider_filter="ctrip", interval_minutes=30)
        first = worker.process_interval_cycle()
        second = worker.process_interval_cycle()
        worker.process_tail_schedules()
        self.assertEqual(1, first["saved"])
        self.assertEqual(0, second["saved"])
        self.assertEqual(["ctrip", "report", "tail"], calls)

    def test_production_tail_manager_does_not_write_redundant_queue_json(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            app = FlightPriceApplication(ConfigManager(config_path=config_path))
            self.assertIsNone(app.tail_discovery_manager.tail_queue_file)
            store = RunSummaryStore()
            self.assertFalse(store.get()["running"])


class RefactorRegressionTests(unittest.TestCase):
    def test_state_store_closes_connections_reuses_instance_and_avoids_write_on_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = Path(tmp_dir) / "state.db"
            repo = PriceRepository(db_path)
            repo.initialize()

            store = get_state_store(db_path)
            self.assertIs(store, get_state_store(db_path))
            config = SimpleNamespace(runtime_dir=Path(tmp_dir), database_path=db_path)
            self.assertIs(store, BrowserSessionManager(config)._state_store)

            store._ready = True
            statements: list[str] = []
            connections: list[sqlite3.Connection] = []
            real_connect = sqlite3.connect

            class TracedConnection:
                def __init__(self, raw):
                    self._raw = raw
                    self.row_factory = raw.row_factory
                    connections.append(raw)

                def execute(self, sql, *args):
                    statements.append(str(sql))
                    return self._raw.execute(sql, *args)

                def __enter__(self):
                    self._raw.__enter__()
                    return self

                def __exit__(self, *exc):
                    return self._raw.__exit__(*exc)

                def close(self):
                    self._raw.close()

            gc.disable()
            try:
                with patch("core.state_store.sqlite3.connect", side_effect=lambda *a, **kw: TracedConnection(real_connect(*a, **kw))):
                    for _ in range(10):
                        store.get("missing")
            finally:
                gc.enable()

            self.assertEqual(10, len(connections))
            for raw in connections:
                with self.assertRaises(sqlite3.ProgrammingError):
                    raw.execute("SELECT 1")
            self.assertFalse(any("CREATE TABLE" in sql.upper() for sql in statements), statements)

    def test_experimental_lease_reads_profile_revision_off_event_loop_thread(self) -> None:
        from contextlib import asynccontextmanager

        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            config = ConfigManager(config_path=config_path).load()
            provider = config.providers["airchina"]
            seen_threads: list[int] = []

            original = BrowserSessionManager.profile_state_revision

            def spy_revision(self):
                seen_threads.append(threading.get_ident())
                return original(self)

            @asynccontextmanager
            async def factory(_cfg, _creds):
                page = SimpleNamespace(closed=False, is_closed=lambda: page.closed)
                context = object()
                automation = SimpleNamespace(
                    _new_page=AsyncMock(return_value=(page, context)),
                    _close_context_quietly=AsyncMock(),
                )
                yield automation

            async def scenario():
                loop_thread = threading.get_ident()
                pool = ExperimentalBrowserSession()
                with patch.object(BrowserSessionManager, "profile_state_revision", spy_revision):
                    async with pool.lease(config, provider, factory, mode="fresh"):
                        pass
                await pool.close()
                self.assertTrue(seen_threads)
                self.assertTrue(all(tid != loop_thread for tid in seen_threads), seen_threads)

            asyncio.run(scenario())

    def test_restart_restores_run_stats_without_marking_routes_failed(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_app_config(config_path, Path(tmp_dir))
            app = FlightPriceApplication(ConfigManager(config_path=config_path))
            route = app.upsert_route({
                "origin": "SHA", "destination": "PEK", "departure_date": FUTURE_DATE, "providers": ["ctrip"],
            })["route"]
            app.repository.insert_snapshot(make_snapshot(RouteQuery("SHA", "PEK", FUTURE_DATE), price=680))
            app.run_summary.finished(
                saved=0,
                errors=[f"provider=ctrip route={route['route_key']} failed: query timed out"],
                finished_at="2026-12-12T02:00:00Z",
            )

            restarted = FlightPriceApplication(ConfigManager(config_path=config_path))
            payload = restarted.dashboard_payload()
            task = next(item for item in payload["tasks"] if item["route_key"] == route["route_key"])
            self.assertNotEqual("error", task["status"])
            self.assertEqual(680, task["latest_price"])
            self.assertIsNone(task["last_error"])
            self.assertEqual("2026-12-12T02:00:00Z", payload["last_run"]["finished_at"])


if __name__ == "__main__":
    unittest.main()

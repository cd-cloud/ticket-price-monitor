import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from services.app_service import FlightPriceApplication
from web.web_ui import create_app


def write_config(path: Path) -> None:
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
                    }
                },
                "routes": [],
            }
        ),
        encoding="utf-8",
    )


class WebUiValidationTests(unittest.TestCase):
    def tearDown(self) -> None:
        os.environ.pop("FLIGHT_TRACKER_UI_TOKEN", None)

    def test_health_endpoint_is_lightweight(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                response = client.get("/api/health")

        self.assertEqual(200, response.status_code)
        self.assertEqual({"ok": True}, response.json())

    def test_invalid_route_payload_returns_400(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                response = client.post(
                    "/api/routes",
                    json={
                        "origin": "SHA",
                        "destination": "SHA",
                        "departure_date": "2027-06-01",
                        "providers": ["ctrip"],
                    },
                )

        self.assertEqual(400, response.status_code)
        self.assertIn("cannot be the same", response.json()["detail"])

    def test_return_date_must_be_later_than_departure_date(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                response = client.post(
                    "/api/routes",
                    json={
                        "origin": "SHA",
                        "destination": "PEK",
                        "departure_date": "2027-07-01",
                        "return_date": "2027-07-01",
                        "providers": ["ctrip"],
                    },
                )

        self.assertEqual(400, response.status_code)
        self.assertIn("must be later", response.json()["detail"])

    def test_auto_query_enabled_requires_json_boolean(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                created = client.post("/api/routes", json={
                    "origin": "SHA", "destination": "PEK",
                    "departure_date": "2099-07-01", "providers": ["ctrip"],
                })
                route_key = created.json()["route"]["route_key"]
                response = client.post(
                    f"/api/routes/{route_key}/auto-query",
                    json={"enabled": "false"},
                )

            self.assertEqual(422, response.status_code)

    def test_browser_session_diagnostics_endpoint(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                response = client.get("/api/browser-session/diagnostics")

        self.assertEqual(200, response.status_code)
        data = response.json()
        self.assertEqual("chrome", data["default_backend"])
        self.assertEqual("ctrip", data["providers"][0]["provider"])
        self.assertIn("chrome", data["providers"][0]["backend_order"])

    def test_browser_profiles_endpoint_and_switch(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                response = client.get("/api/browser-profiles")
                switch_response = client.post("/api/browser-profiles/ctrip/switch", json={"profile": "recovery"})
                switched = client.get("/api/browser-profiles")

        self.assertEqual(200, response.status_code)
        self.assertEqual(200, switch_response.status_code)
        self.assertEqual("ctrip", response.json()["providers"][0]["provider"])
        self.assertEqual("recovery", switched.json()["providers"][0]["chrome_profile"]["forced_profile"])

    def test_browser_profiles_surfaces_deployment_switch_and_ctrip_login_block(self) -> None:
        from core.data_storage import PriceRepository

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_config(config_path)
            repo = PriceRepository(Path(tmp_dir) / "runtime" / "test.db")
            repo.initialize()

            with TestClient(create_app(str(config_path))) as client:
                initial = client.get("/api/browser-profiles").json()["providers"][0]
                self.assertEqual("missing", initial["login_state"])
                self.assertFalse(initial["has_activity"])

                repo.insert_tail_discovery_attempt({
                    "job_id": "j1", "queue_key": "BJS-SHA-CAN-1", "provider": "ctrip",
                    "origin": "BJS", "transfer": "SHA", "destination": "CAN",
                    "departure_date": "2099-01-01", "cabin": "economy", "status": "failed",
                    "error": "携程要求登录后才能查看票价（Ctrip login overlay）。",
                    "observed_at": "2026-12-13T01:00:00Z",
                })
                blocked_data = client.get("/api/browser-profiles").json()
                blocked = blocked_data["providers"][0]
                self.assertEqual("login_required", blocked["login_state"])
                self.assertTrue(blocked["has_activity"])
                self.assertEqual("2026-12-13T01:00:00Z", blocked["login_blocked_at"])
                hints = client.get("/api/dashboard").json()["session_hints"]
                ctrip_hint = next(h for h in hints if h["provider"] == "ctrip")
                self.assertEqual("login_required", ctrip_hint["kind"])
                self.assertIn("立即登录携程", ctrip_hint["message"])

                repo.insert_tail_discovery_attempt({
                    "job_id": "j2", "queue_key": "BJS-SHA-CAN-2", "provider": "ctrip",
                    "origin": "BJS", "transfer": "SHA", "destination": "CAN",
                    "departure_date": "2099-01-01", "cabin": "economy", "status": "matched",
                    "observed_at": "2026-12-13T02:00:00Z",
                })
                recovered = client.get("/api/browser-profiles").json()["providers"][0]
                self.assertEqual("missing", recovered["login_state"])

    def test_disabled_platform_does_not_emit_login_hints_and_endpoints_work(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_config(config_path)
            raw = json.loads(config_path.read_text(encoding="utf-8"))
            raw["providers"]["airchina"] = {"enabled": False, "login_url": "https://example.test/ac", "search_url_template": "https://example.test/ac", "storage_state_file": "./runtime/ac.json"}
            raw["routes"] = [{"origin": "SHA", "destination": "PEK", "departure_date": "2020-01-01", "providers": ["ctrip"]}]
            config_path.write_text(json.dumps(raw), encoding="utf-8")

            with TestClient(create_app(str(config_path))) as client:
                enabled = client.post("/api/settings/platforms", json={"provider": "airchina", "enabled": True})
                self.assertEqual(200, enabled.status_code)
                self.assertTrue(client.get("/api/settings").json()["master_key"] is not None)
                disabled = client.post("/api/settings/platforms", json={"provider": "airchina", "enabled": False})
                self.assertEqual(200, disabled.status_code)

                profiles = client.get("/api/browser-profiles").json()["providers"]
                ac = next(p for p in profiles if p["provider"] == "airchina")
                self.assertFalse(ac["chrome_enabled"])
                self.assertEqual("disabled", ac["login_state"])

                hints = client.get("/api/dashboard").json()["session_hints"]
                self.assertFalse(any(h["provider"] == "airchina" for h in hints))
                ctrip_hint = next(h for h in hints if h["provider"] == "ctrip")
                self.assertTrue(ctrip_hint["needs_login"])

                shift = client.post("/api/routes/shift-expired", json={"days": 30})
                self.assertEqual(200, shift.status_code)
                self.assertEqual(1, shift.json()["shifted"])
                self.assertEqual(shift.json()["target_date"], shift.json()["routes"][0]["departure_date"])

    def test_browser_profile_clean_endpoint_can_switch_to_recovery(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_config(config_path)
            profile_dir = Path(tmp_dir) / "runtime" / "browser_profiles" / "chrome" / "ctrip-v2" / "Default"
            profile_dir.mkdir(parents=True)
            (profile_dir / "Cookies").write_text("cookies", encoding="utf-8")

            with TestClient(create_app(str(config_path))) as client:
                response = client.post(
                    "/api/browser-profiles/ctrip/clean",
                    json={"profile": "primary", "switch_to_recovery": True},
                )
                profiles = client.get("/api/browser-profiles")

        self.assertEqual(200, response.status_code)
        self.assertFalse((profile_dir / "Cookies").exists())
        self.assertEqual("recovery", profiles.json()["providers"][0]["chrome_profile"]["forced_profile"])

    def test_browser_profile_clean_endpoint_refuses_locked_profile(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_config(config_path)
            profile_dir = Path(tmp_dir) / "runtime" / "browser_profiles" / "chrome" / "ctrip-v2"
            (profile_dir / "Default").mkdir(parents=True)
            lock = profile_dir / "SingletonLock"
            cookies = profile_dir / "Default" / "Cookies"
            lock.write_text("owned", encoding="utf-8")
            cookies.write_text("cookies", encoding="utf-8")

            with TestClient(create_app(str(config_path))) as client:
                response = client.post(
                    "/api/browser-profiles/ctrip/clean",
                    json={"profile": "primary"},
                )

            self.assertEqual(409, response.status_code)
            self.assertTrue(lock.exists())
            self.assertTrue(cookies.exists())

    def test_mutating_endpoint_rejects_non_local_origin(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                response = client.post(
                    "/api/routes",
                    headers={"Origin": "https://example.test"},
                    json={
                        "origin": "SHA",
                        "destination": "PEK",
                        "departure_date": "2027-06-01",
                        "providers": ["ctrip"],
                    },
                )

        self.assertEqual(403, response.status_code)

    def test_mutating_endpoint_accepts_configured_ui_token(self) -> None:
        os.environ["FLIGHT_TRACKER_UI_TOKEN"] = "test-token"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_config(config_path)

            with TestClient(create_app(str(config_path))) as client:
                missing = client.post(
                    "/api/routes",
                    json={
                        "origin": "SHA",
                        "destination": "PEK",
                        "departure_date": "2027-06-01",
                        "providers": ["ctrip"],
                    },
                )
                accepted = client.post(
                    "/api/routes",
                    headers={"X-Flight-Tracker-Token": "test-token"},
                    json={
                        "origin": "SHA",
                        "destination": "PEK",
                        "departure_date": "2027-06-01",
                        "providers": ["ctrip"],
                    },
                )

        self.assertEqual(401, missing.status_code)
        self.assertEqual(200, accepted.status_code)


if __name__ == "__main__":
    unittest.main()

class TailApiValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / "config.json"
        write_config(path)
        self.client = TestClient(create_app(str(path)))
        self.addCleanup(self.client.close)

    def test_invalid_tail_request_returns_400_without_starting_job(self):
        response = self.client.post("/api/tail-discovery/run", json={"origin": "BJS", "transfer": "BJS"})
        self.assertEqual(400, response.status_code)
        self.assertEqual([], self.client.get("/api/tail-discovery/jobs").json()["jobs"])

    def test_unknown_recheck_returns_404(self):
        self.assertEqual(404, self.client.post("/api/tail-discovery/results/999/recheck").status_code)

    def test_unknown_resume_returns_404(self):
        self.assertEqual(404, self.client.post("/api/tail-discovery/jobs/unknown/restart", json={"mode": "resume"}).status_code)

    def test_recheck_dispatch_and_busy_error(self):
        from unittest.mock import patch
        with patch("services.app_service.FlightPriceApplication.recheck_tail_result", return_value={"job_id": "j", "status": "queued"}) as fn:
            response = self.client.post("/api/tail-discovery/results/5/recheck")
            self.assertEqual(200, response.status_code)
            fn.assert_called_once_with(5)
        with patch("services.app_service.FlightPriceApplication.recheck_tail_result", side_effect=RuntimeError("busy")):
            self.assertEqual(409, self.client.post("/api/tail-discovery/results/5/recheck").status_code)

    def test_open_destination_validation_and_dispatch(self):
        from unittest.mock import patch
        from tail.tail_service import OPEN_DESTINATION, normalize_tail_discovery_request
        request = {"provider": "ctrip", "origin": "BJS", "transfer": "CGO",
                   "departure_date": "2027-06-20", "search_scope": "open", "candidates": []}
        self.assertEqual(400, self.client.post("/api/tail-discovery/run", json=request).status_code)
        # Enable Feizhu in the isolated app config; mock only job submission, never validation.
        path = Path(self.temp.name) / "config.json"
        config = json.loads(path.read_text())
        config["providers"]["feizhu"] = {**config["providers"]["ctrip"],
                                        "storage_state_file": "./runtime/feizhu_state.json"}
        path.write_text(json.dumps(config))
        with TestClient(create_app(str(path))) as client, \
             patch("tail.tail_jobs.TailDiscoveryJobManager.submit",
                   return_value={"job_id": "open-test", "status": "queued"}) as submit:
            request["provider"] = "feizhu"
            response = client.post("/api/tail-discovery/run", json=request)
            self.assertEqual(200, response.status_code, response.text)
            submitted = submit.call_args.args[0]
            self.assertEqual(normalize_tail_discovery_request(submitted).candidates, [OPEN_DESTINATION])

    def test_skip_tail_cooldown_route_maps_errors_and_provider(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            config_path = Path(tmp_dir) / "config.json"
            write_config(config_path)

            def fake_skip(self, job_id, provider=None):
                if job_id == "missing":
                    raise KeyError(job_id)
                if job_id == "idle":
                    return {"job_id": job_id, "skip_ignored": True}
                return {"job_id": job_id, "provider": provider, "skip_ignored": False}

            with TestClient(create_app(str(config_path))) as client, \
                 patch.object(FlightPriceApplication, "skip_tail_cooldown", fake_skip):
                missing = client.post("/api/tail-discovery/jobs/missing/skip-cooldown", json={})
                idle = client.post("/api/tail-discovery/jobs/idle/skip-cooldown", json={})
                ok = client.post("/api/tail-discovery/jobs/j1/skip-cooldown", json={"provider": "ctrip"})

            self.assertEqual(missing.status_code, 404)
            self.assertEqual(idle.status_code, 200)
            self.assertTrue(idle.json()["skip_ignored"])
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json(), {"job_id": "j1", "provider": "ctrip", "skip_ignored": False})

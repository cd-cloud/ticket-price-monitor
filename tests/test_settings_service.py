import asyncio
import json
import os
import plistlib
import stat
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.config_manager import ConfigManager, RouteQuery
from core.data_storage import PriceRepository
from services.notification_service import NotificationService
from services.query_service import QueryService
from services.settings_service import SettingsService
from web.web_ui import create_app


def write_config(config_path: Path, tmp_dir: Path) -> None:
    rt = tmp_dir / "runtime"
    config_path.write_text(json.dumps({
        "storage": {
            "runtime_dir": str(rt), "output_dir": str(tmp_dir / "output"),
            "database_path": str(rt / "prices.db"),
            "encrypted_credentials_path": str(rt / "credentials.enc.json"),
            "salt_file": str(rt / "master.salt"), "log_file": str(rt / "app.log"),
        },
        "providers": {
            "ctrip": {"enabled": True, "login_url": "https://example.test", "search_url_template": "https://example.test/{origin}-{destination}", "storage_state_file": str(rt / "ctrip.json")},
        },
        "routes": [],
    }), encoding="utf-8")


class SettingsServiceTests(unittest.TestCase):
    def test_master_key_credentials_encryption_rotation_and_masking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            config_path = tmp / "config.json"
            write_config(config_path, tmp)
            manager = ConfigManager(config_path=config_path, env_path=tmp / ".env")
            service = SettingsService(
                config_manager=manager,
                notification_service=NotificationService(manager),
                launch_agents_dir=tmp / "LaunchAgents",
            )
            old_key = os.environ.pop("FLIGHT_TRACKER_MASTER_KEY", None)
            try:
                self.assertFalse(service.master_key_status()["configured"])
                with self.assertRaisesRegex(ValueError, "主密钥"):
                    service.save_credential("ctrip", "13800138000", "secret-pw")

                service.set_master_key("initial-master-key")
                if os.name != "nt":
                    self.assertEqual(0o600, stat.S_IMODE((tmp / ".env").stat().st_mode))
                service.save_credential("ctrip", "13800138000", "SUPER_SECRET_PASSWORD")

                status = service.credentials_status()
                ctrip = next(item for item in status if item["provider"] == "ctrip")
                self.assertTrue(ctrip["configured"])
                self.assertEqual("138****8000", ctrip["username_masked"])
                self.assertNotIn("SUPER_SECRET_PASSWORD", json.dumps(service.overview()))

                # Rotating the master key re-encrypts existing credentials transparently.
                service.set_master_key("rotated-master-key")
                self.assertEqual(
                    "SUPER_SECRET_PASSWORD",
                    manager.load_credentials()["ctrip"]["password"],
                )

                service.delete_credential("ctrip")
                ctrip_after = next(item for item in service.credentials_status() if item["provider"] == "ctrip")
                self.assertFalse(ctrip_after["configured"])
            finally:
                if old_key is None:
                    os.environ.pop("FLIGHT_TRACKER_MASTER_KEY", None)
                else:
                    os.environ["FLIGHT_TRACKER_MASTER_KEY"] = old_key

    def test_notification_validation_masking_and_preserve_on_empty_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            config_path = tmp / "config.json"
            write_config(config_path, tmp)
            manager = ConfigManager(config_path=config_path, env_path=tmp / ".env")
            notifications = NotificationService(manager)

            with self.assertRaisesRegex(ValueError, "https"):
                notifications.save_settings({"bark_url": "http://insecure.example.com/key"})
            with self.assertRaisesRegex(ValueError, "布尔值"):
                notifications.save_settings({"enabled": "yes"})

            notifications.save_settings({
                "enabled": True,
                "bark_url": "https://api.day.app/BARK_SECRET_TOKEN_123456/",
                "min_drop_amount": 80,
            })
            public = notifications.public_settings()
            rendered = json.dumps(public)
            self.assertNotIn("BARK_SECRET_TOKEN_123456", rendered)
            self.assertTrue(public["bark_configured"])
            self.assertEqual(80, public["min_drop_amount"])

            # Empty URL input preserves stored secret; config remains valid after route edits.
            notifications.save_settings({"enabled": False})
            self.assertIn("BARK_SECRET_TOKEN_123456", notifications.get_settings()["bark_url"])
            manager.save_routes([RouteQuery("SHA", "PEK", "2099-06-01", providers=["ctrip"])])
            self.assertIn("BARK_SECRET_TOKEN_123456", notifications.get_settings()["bark_url"])

            # External config edit invalidates cached fingerprint; save must reload outside flock without deadlock.
            external = json.loads(config_path.read_text(encoding="utf-8"))
            external["scheduler"] = {"timezone": "Asia/Shanghai", "interval_minutes": 45}
            config_path.write_text(json.dumps(external), encoding="utf-8")
            reloaded = notifications.save_settings({"min_drop_amount": 60})
            self.assertEqual(60, reloaded["min_drop_amount"])
            self.assertEqual(45, manager.load().scheduler_interval_minutes)

            notifications.save_settings({"clear_bark": True})
            self.assertFalse(notifications.public_settings()["bark_configured"])

    def test_local_webhook_push_and_deduplicated_price_alerts(self) -> None:
        received: list[tuple[str, dict]] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                received.append((self.path, body))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"code":200}')

            def log_message(self, *_args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp = Path(tmp_dir)
                config_path = tmp / "config.json"
                write_config(config_path, tmp)
                manager = ConfigManager(config_path=config_path, env_path=tmp / ".env")
                notifications = NotificationService(manager)
                port = server.server_address[1]
                notifications.save_settings({
                    "enabled": True,
                    "bark_url": f"http://127.0.0.1:{port}/bark-key",
                    "webhook_url": f"http://127.0.0.1:{port}/hook",
                    "min_drop_amount": 50,
                })

                test_result = notifications.send_test()
                self.assertEqual(["bark", "webhook"], test_result["sent"])
                self.assertEqual(2, len(received))

                received.clear()
                route = RouteQuery("PEK", "SHA", "2099-06-01", providers=["ctrip"], target_price=650)
                summary = {"saved_pairs": [{"provider": "ctrip", "route_key": route.route_key, "price": 620}]}
                result = notifications.dispatch_price_alerts([route], summary, {(route.route_key, "ctrip"): 700.0})
                self.assertEqual(["bark", "webhook"], result["sent"])
                self.assertEqual(2, len(received))
                self.assertIn("已达目标 ¥650", received[0][1]["body"])
                self.assertIn("降 ¥80", received[0][1]["body"])

                # Unchanged price on next poll must not spam.
                received.clear()
                quiet = notifications.dispatch_price_alerts([route], summary, {(route.route_key, "ctrip"): 620.0})
                self.assertEqual([], quiet["sent"])
                self.assertEqual([], received)

                # End-to-end through QueryService alert_dispatcher hook.
                repo = PriceRepository(manager.load().database_path)
                repo.initialize()
                dispatched: list[dict] = []
                service = QueryService(
                    config_manager=manager,
                    repository=repo,
                    run_lock=threading.Lock(),
                    get_config=lambda: manager.load(),
                    refresh_config=lambda: None,
                    automation_factory=lambda *_a: None,
                    alert_dispatcher=lambda routes, s, prior: dispatched.append({"routes": routes, "summary": s, "prior": prior}),
                )
                config = manager.load()
                config.routes = [route]

                class FakeAutomation:
                    def __init__(self, *_a):
                        pass
                    async def __aenter__(self):
                        return self
                    async def __aexit__(self, *_a):
                        return None
                    async def query_provider(self, provider_name, _route):
                        return SimpleNamespace(
                            provider=provider_name, price=620.0, currency="CNY",
                            observed_at="2026-12-12T00:00:00Z", notes=[], raw_payload={},
                        )

                service.automation_factory = FakeAutomation
                run_summary = asyncio.run(service.run_once())
                self.assertEqual(1, run_summary["saved"])
                self.assertEqual(1, len(dispatched))
                self.assertEqual({(route.route_key, "ctrip"): None}, dispatched[0]["prior"])
        finally:
            server.shutdown()
            server.server_close()

    def test_autostart_plist_lifecycle_and_api_endpoints(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            tmp = Path(tmp_dir)
            config_path = tmp / "config.json"
            write_config(config_path, tmp)
            manager = ConfigManager(config_path=config_path, env_path=tmp / ".env")
            agents_dir = tmp / "LaunchAgents"
            service = SettingsService(
                config_manager=manager,
                notification_service=NotificationService(manager),
                launch_agents_dir=agents_dir,
            )
            calls: list[list[str]] = []

            def fake_run(cmd, **_kw):
                calls.append(list(cmd))
                return SimpleNamespace(returncode=0, stderr="")

            with patch("services.settings_service.sys.platform", "darwin"), \
                 patch("services.settings_service.subprocess.run", side_effect=fake_run):
                status = service.set_autostart(True)
                self.assertTrue(status["installed"])
                plist = plistlib.loads(service.plist_path.read_bytes())
                self.assertEqual("com.flighttracker.monitor", plist["Label"])
                self.assertIn("serve-ui", plist["ProgramArguments"])
                self.assertIn("127.0.0.1", plist["ProgramArguments"])

                status = service.set_autostart(False)
                self.assertFalse(status["installed"])
                self.assertFalse(service.plist_path.exists())

            with patch.dict(os.environ, {"FLIGHT_TRACKER_UI_TOKEN": ""}):
                with TestClient(create_app(str(config_path))) as client:
                    resp = client.get("/api/settings")
                    self.assertEqual(200, resp.status_code)
                    self.assertIn("notifications", resp.json())
                    self.assertIn("autostart", resp.json())
                    bad = client.post("/api/settings/notifications", json={"webhook_url": "ftp://bad"})
                    self.assertEqual(400, bad.status_code)

    def test_feizhu_api_key_encryption_masking_cli_path_and_api(self) -> None:
        from providers.feizhu import flyai_adapter

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            config_path = tmp / "config.json"
            write_config(config_path, tmp)
            manager = ConfigManager(config_path=config_path, env_path=tmp / ".env")
            service = SettingsService(
                config_manager=manager,
                notification_service=NotificationService(manager),
                launch_agents_dir=tmp / "LaunchAgents",
            )
            old_key = os.environ.pop("FLIGHT_TRACKER_MASTER_KEY", None)
            old_env_key = os.environ.pop("FLYAI_API_KEY", None)
            try:
                with self.assertRaisesRegex(ValueError, "主密钥"):
                    service.save_feizhu_settings(api_key="fz_test_key_1234567890")

                service.set_master_key("feizhu-master-key")
                with self.assertRaisesRegex(ValueError, "格式无效"):
                    service.save_feizhu_settings(api_key="bad key with spaces")

                fake_cli = tmp / "bin" / "flyai"
                fake_cli.parent.mkdir(parents=True, exist_ok=True)
                fake_cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                fake_cli.chmod(0o755)

                with self.assertRaisesRegex(ValueError, "可执行文件"):
                    service.save_feizhu_settings(cli_path=str(tmp / "missing-flyai"))

                # Simulate a clean runner with no global flyai on PATH or .tools (like CI).
                with patch.object(flyai_adapter.shutil, "which", return_value=None), \
                     patch.object(flyai_adapter, "_candidate_flyai_paths", return_value=[]), \
                     patch.object(flyai_adapter, "PROJECT_ROOT", tmp / "no-tools-root"):
                    status = service.save_feizhu_settings(
                        api_key="Bearer fz_live_KEY1234567890abcd",
                        sign_secret="sign_SECRET_987654",
                        cli_path=str(fake_cli),
                    )
                feizhu = next(item for item in status if item["provider"] == "feizhu")
                self.assertTrue(feizhu["configured"])
                self.assertEqual("api_key", feizhu["kind"])
                self.assertEqual("fz_l****abcd", feizhu["key_masked"])
                self.assertTrue(feizhu["sign_secret_configured"])
                self.assertTrue(feizhu["cli_installed"])
                self.assertEqual(str(fake_cli), feizhu["cli_path"])

                overview_text = json.dumps(service.overview())
                self.assertNotIn("fz_live_KEY1234567890abcd", overview_text)
                self.assertNotIn("sign_SECRET_987654", overview_text)
                enc_bytes = manager.load().encrypted_credentials_path.read_bytes()
                self.assertNotIn(b"fz_live_KEY1234567890abcd", enc_bytes)

                flyai_adapter.configure_flyai_runtime(service.feizhu_runtime_settings)
                runtime = flyai_adapter._resolve_flyai_settings()
                self.assertEqual("fz_live_KEY1234567890abcd", runtime["api_key"])
                self.assertEqual("sign_SECRET_987654", runtime["sign_secret"])
                self.assertEqual([str(fake_cli)], flyai_adapter._find_flyai_executable())

                # Partial update preserves stored API key when input is left blank.
                service.save_feizhu_settings(sign_secret="rotated_SIGN_111")
                runtime_after = flyai_adapter._resolve_flyai_settings()
                self.assertEqual("fz_live_KEY1234567890abcd", runtime_after["api_key"])
                self.assertEqual("rotated_SIGN_111", runtime_after["sign_secret"])

                with patch.dict(os.environ, {"FLIGHT_TRACKER_UI_TOKEN": ""}):
                    with TestClient(create_app(str(config_path))) as client:
                        resp = client.post("/api/settings/feizhu", json={"api_key": "fz_via_API_9988776655", "clear_cli_path": True})
                        self.assertEqual(200, resp.status_code)
                        feizhu_api = next(item for item in resp.json()["credentials"] if item["provider"] == "feizhu")
                        self.assertEqual("fz_v****6655", feizhu_api["key_masked"])
                        self.assertEqual("", feizhu_api["cli_path"])
                        self.assertNotIn("fz_via_API_9988776655", resp.text)

                        deleted = client.delete("/api/settings/credentials/feizhu")
                        self.assertEqual(200, deleted.status_code)
                        feizhu_deleted = next(item for item in deleted.json()["credentials"] if item["provider"] == "feizhu")
                        self.assertFalse(feizhu_deleted["configured"])
            finally:
                flyai_adapter.configure_flyai_runtime(None)
                if old_key is None:
                    os.environ.pop("FLIGHT_TRACKER_MASTER_KEY", None)
                else:
                    os.environ["FLIGHT_TRACKER_MASTER_KEY"] = old_key
                if old_env_key is not None:
                    os.environ["FLYAI_API_KEY"] = old_env_key


    def test_platform_enable_toggle_persists_and_validates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            config_path = tmp / "config.json"
            write_config(config_path, tmp)
            raw = json.loads(config_path.read_text(encoding="utf-8"))
            raw["providers"]["airchina"] = {"enabled": False, "login_url": "https://example.test/ac", "search_url_template": "https://example.test/ac", "storage_state_file": str(tmp / "runtime" / "ac.json")}
            config_path.write_text(json.dumps(raw), encoding="utf-8")
            manager = ConfigManager(config_path=config_path, env_path=tmp / ".env")
            service = SettingsService(
                config_manager=manager,
                notification_service=NotificationService(manager),
                launch_agents_dir=tmp / "LaunchAgents",
            )
            platforms = {p["name"]: p for p in service.platforms_status()}
            self.assertFalse(platforms["airchina"]["enabled"])
            service.set_provider_enabled("airchina", True)
            self.assertTrue(manager.load().providers["airchina"].enabled)
            self.assertFalse(service.credentials_status() is None)
            service.set_provider_enabled("airchina", False)
            self.assertFalse(manager.load().providers["airchina"].enabled)
            with self.assertRaises(ValueError):
                service.set_provider_enabled("unknown_platform", True)
            with self.assertRaises(ValueError):
                service.set_provider_enabled("ctrip", "yes")


if __name__ == "__main__":
    unittest.main()

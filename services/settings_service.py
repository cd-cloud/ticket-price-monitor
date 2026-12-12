from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet

from core.config_manager import ConfigManager, _atomic_write_bytes, _derive_key
from core.private_files import ensure_private_directory, interprocess_lock, make_file_private
from domain.sanitization import sanitize_sensitive_text
from services.notification_service import NotificationService


LAUNCH_AGENT_LABEL = "com.flighttracker.monitor"
CREDENTIAL_PROVIDERS = ("ctrip", "airchina", "priceline")
PROVIDER_LABELS = {"ctrip": "携程", "airchina": "国航", "priceline": "Priceline", "feizhu": "飞猪"}


def mask_username(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if "@" in text:
        name, domain = text.split("@", 1)
        head = name[:1] if name else ""
        return f"{head}***@{domain}"
    if len(text) >= 7 and text.isdigit():
        return f"{text[:3]}****{text[-4:]}"
    if len(text) <= 2:
        return text[:1] + "*"
    return f"{text[:2]}***{text[-1:]}"


class SettingsService:
    def __init__(
        self,
        *,
        config_manager: ConfigManager,
        notification_service: NotificationService,
        launch_agents_dir: Path | None = None,
    ) -> None:
        self.config_manager = config_manager
        self.notifications = notification_service
        self.launch_agents_dir = launch_agents_dir or (Path.home() / "Library" / "LaunchAgents")

    @property
    def plist_path(self) -> Path:
        return self.launch_agents_dir / f"{LAUNCH_AGENT_LABEL}.plist"

    def overview(self) -> dict[str, Any]:
        config = self.config_manager.load()
        return {
            "master_key": self.master_key_status(),
            "credentials": self.credentials_status(),
            "notifications": self.notifications.public_settings(),
            "autostart": self.autostart_status(),
            "runtime": {
                "config_path": str(self.config_manager.config_path),
                "env_path": str(self.config_manager.env_path),
                "database_path": str(config.database_path),
                "timezone": config.timezone,
                "python_executable": sys.executable,
                "platform": sys.platform,
            },
        }

    def master_key_status(self) -> dict[str, Any]:
        config = self.config_manager.load()
        has_env_key = bool(os.getenv("FLIGHT_TRACKER_MASTER_KEY"))
        env_file_has_key = False
        if self.config_manager.env_path.exists():
            try:
                for line in self.config_manager.env_path.read_text(encoding="utf-8").splitlines():
                    if line.strip().startswith("FLIGHT_TRACKER_MASTER_KEY="):
                        env_file_has_key = bool(line.split("=", 1)[1].strip().strip("'\""))
                        break
            except OSError:
                pass
        credentials_exists = config.encrypted_credentials_path.exists()
        can_decrypt = False
        if credentials_exists and has_env_key:
            try:
                self.config_manager.load_credentials()
                can_decrypt = True
            except Exception:
                can_decrypt = False
        return {
            "configured": has_env_key,
            "stored_in_env_file": env_file_has_key,
            "credentials_file_exists": credentials_exists,
            "can_decrypt_credentials": can_decrypt,
        }

    def set_master_key(self, passphrase: str) -> dict[str, Any]:
        if not isinstance(passphrase, str) or not 8 <= len(passphrase) <= 128:
            raise ValueError("主密钥长度需在 8–128 个字符之间。")
        if any(ord(ch) < 32 for ch in passphrase):
            raise ValueError("主密钥不能包含控制字符。")
        with self.config_manager.lock:
            config = self.config_manager.load()
            decrypted_payload: dict[str, Any] | None = None
            if config.encrypted_credentials_path.exists():
                try:
                    decrypted_payload = self.config_manager.load_credentials()
                except Exception as exc:
                    raise RuntimeError("已有加密凭据无法用当前主密钥解密，请先修复 .env 中的主密钥再更换。") from exc

            self._write_env_value("FLIGHT_TRACKER_MASTER_KEY", passphrase)
            previous = os.getenv("FLIGHT_TRACKER_MASTER_KEY")
            os.environ["FLIGHT_TRACKER_MASTER_KEY"] = passphrase
            if decrypted_payload:
                try:
                    salt = self.config_manager._read_salt(config)
                    fernet = Fernet(_derive_key(passphrase, salt))
                    encrypted = fernet.encrypt(json.dumps(decrypted_payload, ensure_ascii=False).encode("utf-8"))
                    _atomic_write_bytes(config.encrypted_credentials_path, encrypted, mode=0o600)
                except Exception:
                    if previous is None:
                        os.environ.pop("FLIGHT_TRACKER_MASTER_KEY", None)
                    else:
                        os.environ["FLIGHT_TRACKER_MASTER_KEY"] = previous
                    raise
            else:
                self.config_manager._read_salt(config)
        return self.master_key_status()

    def _write_env_value(self, key: str, value: str) -> None:
        env_path = self.config_manager.env_path
        ensure_private_directory(env_path.parent)
        lock_path = env_path.with_name(f".{env_path.name}.lock")
        encoded_value = json.dumps(value, ensure_ascii=False)
        with interprocess_lock(lock_path):
            lines: list[str] = []
            if env_path.exists():
                make_file_private(env_path)
                lines = env_path.read_text(encoding="utf-8").splitlines()
            updated = False
            output: list[str] = []
            for line in lines:
                if line.strip().startswith(f"{key}=") or line.strip().startswith(f"export {key}="):
                    output.append(f"{key}={encoded_value}")
                    updated = True
                else:
                    output.append(line)
            if not updated:
                if output and output[-1].strip():
                    output.append("")
                output.append(f"{key}={encoded_value}")
            content = ("\n".join(output).rstrip() + "\n").encode("utf-8")
            _atomic_write_bytes(env_path, content, mode=0o600)

    def credentials_status(self) -> list[dict[str, Any]]:
        env_creds = self.config_manager.load_environment_credentials()
        config = self.config_manager.load()
        encrypted: dict[str, dict[str, str]] = {}
        if config.encrypted_credentials_path.exists() and os.getenv("FLIGHT_TRACKER_MASTER_KEY"):
            try:
                encrypted = self.config_manager.load_credentials()
            except Exception:
                encrypted = {}

        result: list[dict[str, Any]] = []
        for provider in CREDENTIAL_PROVIDERS:
            entry = encrypted.get(provider) or env_creds.get(provider) or {}
            source = "encrypted" if provider in encrypted else ("env" if provider in env_creds else None)
            result.append({
                "provider": provider,
                "label": PROVIDER_LABELS[provider],
                "configured": bool(entry.get("username") and entry.get("password")),
                "username_masked": mask_username(str(entry.get("username") or "")),
                "source": source,
                "kind": "password",
            })

        from providers.feizhu.flyai_adapter import _find_flyai_executable

        try:
            flyai_cmd = _find_flyai_executable()
            flyai_installed = bool(flyai_cmd)
        except Exception:
            flyai_cmd = []
            flyai_installed = False
        result.append({
            "provider": "feizhu",
            "label": "飞猪",
            "configured": flyai_installed,
            "kind": "cli",
            "detail": "flyai-cli 已就绪，可直接查询" if flyai_installed else "需先在本机安装 @fly-ai/flyai-cli（无需账号密码）",
        })
        return result

    def save_credential(self, provider: str, username: str, password: str) -> list[dict[str, Any]]:
        normalized = str(provider or "").strip().lower()
        if normalized not in CREDENTIAL_PROVIDERS:
            raise ValueError("不支持的平台。")
        user = str(username or "").strip()
        secret = str(password or "")
        if not user or len(user) > 200:
            raise ValueError("请输入有效的账号（不超过 200 字符）。")
        if not secret or len(secret) > 200:
            raise ValueError("请输入有效的密码（不超过 200 字符）。")
        try:
            self.config_manager.save_credentials(normalized, user, secret)
        except RuntimeError as exc:
            if "FLIGHT_TRACKER_MASTER_KEY" in str(exc):
                raise ValueError("请先设置本机主密钥，再保存平台凭据。") from exc
            raise
        return self.credentials_status()

    def delete_credential(self, provider: str) -> list[dict[str, Any]]:
        normalized = str(provider or "").strip().lower()
        if normalized not in CREDENTIAL_PROVIDERS:
            raise ValueError("不支持的平台。")
        with self.config_manager.lock:
            config = self.config_manager.load()
            if config.encrypted_credentials_path.exists():
                current = self.config_manager.load_credentials()
                env_creds = self.config_manager.load_environment_credentials()
                payload = {k: v for k, v in current.items() if k not in env_creds and k != normalized}
                fernet = self.config_manager._build_fernet(config)
                encrypted = fernet.encrypt(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                lock_path = config.encrypted_credentials_path.with_name(f".{config.encrypted_credentials_path.name}.lock")
                with interprocess_lock(lock_path):
                    _atomic_write_bytes(config.encrypted_credentials_path, encrypted, mode=0o600)
        return self.credentials_status()

    def _launch_agent_payload(self) -> dict[str, Any]:
        config = self.config_manager.load()
        project_root = Path(__file__).resolve().parents[1]
        main_py = str(project_root / "main.py")
        config_path = str(self.config_manager.config_path.resolve())
        log_path = str(config.runtime_dir / "launchd.log")
        ensure_private_directory(config.runtime_dir)
        return {
            "Label": LAUNCH_AGENT_LABEL,
            "ProgramArguments": [
                sys.executable,
                main_py,
                "--config",
                config_path,
                "serve-ui",
                "--host",
                "127.0.0.1",
                "--port",
                "8765",
            ],
            "WorkingDirectory": str(project_root),
            "RunAtLoad": True,
            "KeepAlive": False,
            "StandardOutPath": log_path,
            "StandardErrorPath": log_path,
        }

    def autostart_status(self) -> dict[str, Any]:
        supported = sys.platform == "darwin"
        installed = supported and self.plist_path.exists()
        running = False
        if installed:
            try:
                proc = subprocess.run(
                    ["launchctl", "list", LAUNCH_AGENT_LABEL],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                running = proc.returncode == 0
            except Exception:
                running = False
        command = (
            f"{Path(sys.executable).name} main.py --config {self.config_manager.config_path} "
            "serve-ui --host 127.0.0.1 --port 8765"
        )
        return {
            "supported": supported,
            "installed": installed,
            "running": running,
            "plist_path": str(self.plist_path),
            "command": command,
        }

    def set_autostart(self, enabled: bool) -> dict[str, Any]:
        if type(enabled) is not bool:
            raise ValueError("enabled 必须为布尔值。")
        if sys.platform != "darwin":
            raise RuntimeError("当前系统暂不支持一键开机自启（仅支持 macOS LaunchAgent）。")
        uid = os.getuid()
        domain = f"gui/{uid}"
        if enabled:
            ensure_private_directory(self.launch_agents_dir)
            payload = plistlib.dumps(self._launch_agent_payload())
            _atomic_write_bytes(self.plist_path, payload, mode=0o600)
            subprocess.run(
                ["launchctl", "bootout", f"{domain}/{LAUNCH_AGENT_LABEL}"],
                capture_output=True,
                timeout=8,
                check=False,
            )
            proc = subprocess.run(
                ["launchctl", "bootstrap", domain, str(self.plist_path)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if proc.returncode != 0:
                fallback = subprocess.run(
                    ["launchctl", "load", str(self.plist_path)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                if fallback.returncode != 0:
                    detail = sanitize_sensitive_text(fallback.stderr or proc.stderr or "launchctl 执行失败")
                    raise RuntimeError(f"启用开机自启失败：{detail}")
        else:
            subprocess.run(
                ["launchctl", "bootout", f"{domain}/{LAUNCH_AGENT_LABEL}"],
                capture_output=True,
                timeout=8,
                check=False,
            )
            subprocess.run(["launchctl", "unload", str(self.plist_path)], capture_output=True, timeout=8, check=False)
            if self.plist_path.exists():
                self.plist_path.unlink()
        return self.autostart_status()

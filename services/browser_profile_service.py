from __future__ import annotations

import shutil
import subprocess
from datetime import datetime, timezone
from typing import Any, Callable

from core.config_manager import AppConfig
from core.data_storage import PriceRepository
from core.private_files import ensure_private_directory


LOGIN_BLOCK_MARKERS = ("ctrip login overlay", "login required", "passport", "携程要求登录")


def is_login_block_error(text: Any) -> bool:
    lowered = str(text or "").lower()
    return any(marker in lowered for marker in LOGIN_BLOCK_MARKERS)


class BrowserProfileService:
    def __init__(
        self,
        *,
        config: AppConfig,
        repository: PriceRepository,
        airchina_session_active: Callable[[], bool] | None = None,
    ) -> None:
        self.config = config
        self.repository = repository
        self.airchina_session_active = airchina_session_active

    def refresh_config(self, config: AppConfig) -> None:
        self.config = config

    @staticmethod
    def _profile_available(provider) -> bool:
        # Air China experiments intentionally remain outside production queries,
        # but still need the same manual profile preparation entry as Ctrip.
        # Pure CLI providers (feizhu) never launch a browser profile.
        if provider is None or provider.name == "feizhu":
            return False
        return bool(provider.enabled or provider.name == "airchina")

    def _login_block_state(
        self,
        provider_name: str,
        attempts: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        fetch_attempts = getattr(self.repository, "fetch_tail_discovery_attempts", None)
        rows = attempts if attempts is not None else (fetch_attempts(limit=100) if callable(fetch_attempts) else [])
        provider_rows = [item for item in (rows or []) if item.get("provider") == provider_name]
        latest_success = next((item for item in provider_rows if item.get("status") == "matched"), None)
        latest_block = next(
            (
                item for item in provider_rows
                if item.get("status") != "matched" and is_login_block_error(item.get("error"))
            ),
            None,
        )
        if latest_block and (
            not latest_success
            or str(latest_block.get("observed_at") or "") >= str(latest_success.get("observed_at") or "")
        ):
            return {"blocked": True, "at": latest_block.get("observed_at")}

        fetch_jobs = getattr(self.repository, "fetch_tail_discovery_jobs", None)
        if callable(fetch_jobs):
            for job in fetch_jobs(limit=20) or []:
                payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
                job_provider = payload.get("provider")
                if job_provider != provider_name and not (provider_name == "ctrip" and job_provider == "both"):
                    continue
                error = job.get("error") or (job.get("progress") or {}).get("message")
                if job.get("status") not in ("finished",) and is_login_block_error(error):
                    return {"blocked": True, "at": job.get("updated_at") or job.get("created_at")}
        return {"blocked": False, "at": None}

    def _has_provider_activity(
        self,
        provider_name: str,
        attempts: list[dict[str, Any]] | None = None,
    ) -> bool:
        for route in self.config.routes:
            if not route.providers or provider_name in route.providers:
                return True
        if any(item.get("provider") == provider_name for item in (attempts or [])):
            return True
        fetch_jobs = getattr(self.repository, "fetch_tail_discovery_jobs", None)
        if callable(fetch_jobs):
            for job in fetch_jobs(limit=20) or []:
                payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
                if payload.get("provider") in (provider_name, "both"):
                    return True
        return False

    @staticmethod
    def _login_state(health: dict[str, Any], login_block: dict[str, Any]) -> str:
        if health.get("locked") or health.get("any_locked"):
            return "locked"
        if login_block.get("blocked"):
            return "login_required"
        if not health.get("selected_exists"):
            return "missing"
        if not health.get("selected_ok"):
            return "broken"
        return "ready"

    def browser_session_hints(self) -> list[dict[str, Any]]:
        from browser.browser_session_manager import BrowserSessionManager

        manager = BrowserSessionManager(self.config)
        fetch_attempts = getattr(self.repository, "fetch_tail_discovery_attempts", None)
        attempts = fetch_attempts(limit=100) if callable(fetch_attempts) else []
        hints: list[dict[str, Any]] = []
        for provider in self.config.providers.values():
            if not provider.enabled or not self._profile_available(provider):
                continue
            if provider.name == "airchina" and callable(self.airchina_session_active):
                try:
                    if self.airchina_session_active():
                        continue
                except Exception:
                    pass
            backend_order = manager.backend_names_for_provider(provider)
            if "chrome" not in backend_order:
                continue
            health = manager.chrome_profile_health(provider, "chrome")
            login_block = self._login_block_state(provider.name, attempts)
            state = self._login_state(health, login_block)
            if state == "ready":
                continue
            reason = str(health.get("selected_reason") or "")
            label = {"ctrip": "携程", "airchina": "国航", "priceline": "Priceline"}.get(provider.name, provider.name)
            if state == "locked":
                message = f"{label}登录窗口已打开：请在该 Chrome 窗口完成登录后关闭窗口，系统会自动恢复。"
            elif state == "login_required":
                reason = "login_required"
                message = f"{label}要求登录后才能查价，请点击「立即登录{label}」完成登录并关闭窗口。"
            elif state == "missing":
                message = f"当前部署环境尚未登录{label}，请点击「立即登录{label}」打开浏览器登录一次。"
            else:
                message = f"{label}的 Chrome 登录档案异常，请重新打开浏览器完成登录。"
            hints.append(
                {
                    "provider": provider.name,
                    "backend": "chrome",
                    "kind": state,
                    "blocked_at": login_block.get("at"),
                    "has_activity": self._has_provider_activity(provider.name, attempts),
                    "profile_path": health.get("selected_profile_path"),
                    "reason": reason,
                    "needs_login": True,
                    "message": message,
                }
            )
        return hints

    def browser_session_diagnostics(self) -> dict[str, Any]:
        from browser.browser_session_manager import BrowserSessionManager

        manager = BrowserSessionManager(self.config)
        providers: list[dict[str, Any]] = []
        for provider in self.config.providers.values():
            if not self._profile_available(provider):
                continue
            backend_order = manager.backend_names_for_provider(provider)
            health = manager.chrome_profile_health(provider, "chrome") if "chrome" in backend_order else None
            providers.append(
                {
                    "provider": provider.name,
                    "backend_order": backend_order,
                    "primary_backend": backend_order[0] if backend_order else None,
                    "chrome_profile": health,
                    "needs_login": bool(health and not health.get("selected_ok")),
                }
            )
        return {
            "default_backend": self.config.browser_backend,
            "fallbacks": list(self.config.browser_backend_fallbacks),
            "providers": providers,
            "hints": self.browser_session_hints(),
        }

    def browser_profiles(self) -> dict[str, Any]:
        from browser.browser_session_manager import BrowserSessionManager

        manager = BrowserSessionManager(self.config)
        providers: list[dict[str, Any]] = []
        attempts = self.repository.fetch_tail_discovery_attempts(limit=500)
        fetch_recent = getattr(self.repository, "fetch_recent_snapshots_per_route", None)
        snapshots = fetch_recent(per_pair_limit=1) if callable(fetch_recent) else self.repository.fetch_snapshots()
        for provider in self.config.providers.values():
            if provider is None or provider.name == "feizhu":
                continue
            backend_order = manager.backend_names_for_provider(provider)
            has_chrome = "chrome" in backend_order
            chrome_enabled = bool(provider.enabled) and has_chrome
            health = manager.chrome_profile_health(provider, "chrome") if has_chrome else None
            login_block = self._login_block_state(provider.name, attempts) if chrome_enabled else {"blocked": False}
            providers.append(
                {
                    "provider": provider.name,
                    "backend_order": backend_order,
                    "chrome_enabled": chrome_enabled,
                    "login_state": self._login_state(health or {}, login_block) if chrome_enabled else "disabled",
                    "login_blocked_at": login_block.get("at"),
                    "has_activity": bool(provider.enabled) and self._has_provider_activity(provider.name, attempts),
                    "storage_state_file": str(provider.storage_state_file),
                    "storage_state_exists": provider.storage_state_file.exists(),
                    "chrome_profile": health,
                    "activity": self._profile_activity(provider.name, attempts, snapshots),
                }
            )
        return {
            "default_backend": self.config.browser_backend,
            "fallbacks": list(self.config.browser_backend_fallbacks),
            "providers": providers,
        }

    def open_browser_profile(self, provider_name: str, *, profile: str | None = None) -> dict[str, Any]:
        from backends.chrome import _find_system_chrome
        from browser.browser_session_manager import BrowserSessionManager

        provider = self.config.providers.get(provider_name)
        if not self._profile_available(provider):
            raise KeyError(provider_name)
        manager = BrowserSessionManager(self.config)
        profile_name = self._resolve_profile_name(manager, provider, profile)
        profile_path = manager.persistent_profile_path_for_backend(provider, "chrome", profile_name)
        if manager.chrome_profile_is_locked(profile_path):
            raise RuntimeError(
                f"Chrome profile is already in use or has an ambiguous lock: {profile_name}."
            )
        ensure_private_directory(profile_path)
        chrome_path = _find_system_chrome()
        if not chrome_path:
            raise RuntimeError("System Chrome not found.")
        subprocess.Popen(
            [
                chrome_path,
                f"--user-data-dir={profile_path}",
                "--no-first-run",
                "--new-window",
                provider.login_url or "https://flights.ctrip.com",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        opened_at = self._now_iso()
        base_name = manager.profile_name_for_backend(provider, "chrome")
        manager.set_chrome_profile_preference(
            provider.name, forced_profile=profile_name if profile_name != base_name else None,
            last_manual_opened_at=opened_at,
        )
        return {"opened": True, "provider": provider.name, "profile_name": profile_name, "profile_path": str(profile_path)}

    def switch_browser_profile(self, provider_name: str, *, profile: str) -> dict[str, Any]:
        from browser.browser_session_manager import BrowserSessionManager

        provider = self.config.providers.get(provider_name)
        if not self._profile_available(provider):
            raise KeyError(provider_name)
        manager = BrowserSessionManager(self.config)
        normalized = str(profile or "").strip().lower()
        if normalized not in {"primary", "recovery"}:
            raise ValueError("profile must be primary or recovery")
        manager.set_chrome_profile_preference(
            provider.name,
            forced_profile="recovery" if normalized == "recovery" else None,
        )
        return self.browser_profiles()

    def reset_recovery_profile(self, provider_name: str) -> dict[str, Any]:
        from browser.browser_session_manager import BrowserSessionManager, CHROME_PROFILE_RECOVERY_SUFFIXES

        provider = self.config.providers.get(provider_name)
        if not self._profile_available(provider):
            raise KeyError(provider_name)
        manager = BrowserSessionManager(self.config)
        base_name = manager.profile_name_for_backend(provider, "chrome")
        paths = [
            manager.persistent_profile_path_for_backend(provider, "chrome", f"{base_name}-{suffix}")
            for suffix in CHROME_PROFILE_RECOVERY_SUFFIXES
        ]
        locked = [path.name for path in paths if manager.chrome_profile_is_locked(path)]
        if locked:
            raise RuntimeError(
                "Recovery Chrome profile is in use or has an ambiguous lock: " + ", ".join(locked)
            )
        removed: list[str] = []
        for path in paths:
            if path.exists():
                shutil.rmtree(path)
                removed.append(str(path))
        manager.set_chrome_profile_preference(provider.name, forced_profile=None)
        return {"removed": removed, "profiles": self.browser_profiles()}

    def clean_browser_profile(
        self,
        provider_name: str,
        *,
        profile: str | None = None,
        switch_to_recovery: bool = False,
    ) -> dict[str, Any]:
        from browser.browser_session_manager import BrowserSessionManager

        provider = self.config.providers.get(provider_name)
        if not self._profile_available(provider):
            raise KeyError(provider_name)
        manager = BrowserSessionManager(self.config)
        profile_name = self._resolve_profile_name(manager, provider, profile or "selected")
        result = manager.clean_chrome_profile_site_data(
            provider,
            "chrome",
            profile_name=profile_name,
            switch_to_recovery=switch_to_recovery,
        )
        return {**result, "profiles": self.browser_profiles()}

    def _resolve_profile_name(self, manager: Any, provider: Any, profile: str | None) -> str:
        base_name = manager.profile_name_for_backend(provider, "chrome")
        normalized = str(profile or "selected").strip().lower()
        if normalized == "primary":
            return base_name
        if normalized == "recovery":
            return f"{base_name}-recovery"
        return manager.selected_chrome_profile_name(provider, "chrome")

    @staticmethod
    def _profile_activity(
        provider_name: str,
        attempts: list[dict[str, Any]],
        snapshots: list[dict[str, Any]],
    ) -> dict[str, Any]:
        provider_attempts = [item for item in attempts if item.get("provider") == provider_name]
        provider_snapshots = [item for item in snapshots if item.get("provider") == provider_name]
        latest_success = next((item for item in provider_attempts if item.get("status") == "matched"), None)
        latest_verification = next(
            (
                item
                for item in provider_attempts
                if "verification" in str(item.get("phase") or item.get("error") or "").lower()
                or item.get("status") == "needs_verification"
            ),
            None,
        )
        latest_failure = next((item for item in provider_attempts if item.get("status") == "failed"), None)
        latest_snapshot = provider_snapshots[-1] if provider_snapshots else None
        return {
            "last_success_at": (latest_success or latest_snapshot or {}).get("observed_at"),
            "last_verification_at": (latest_verification or {}).get("observed_at"),
            "last_failure_at": (latest_failure or {}).get("observed_at"),
            "last_failure_reason": (latest_failure or {}).get("error"),
            "recent_attempts": len(provider_attempts),
            "recent_failures": sum(1 for item in provider_attempts if item.get("status") == "failed"),
        }

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

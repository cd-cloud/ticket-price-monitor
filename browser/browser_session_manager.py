"""Browser context and session lifecycle management."""

from __future__ import annotations

import asyncio
import logging
import json
import os
import re
import shutil
import socket
import subprocess
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

from playwright.async_api import BrowserContext, Page

from backends.fallback import BackendFallbackManager
from browser.browser_session_policy import (
    BrowserSessionArtifact,
    BrowserSessionMetadata,
    build_session_metadata,
    saved_session_allowed_for_backend,
    session_artifact_for_backend,
)
from core.config_manager import AppConfig, ProviderConfig
from core.state_store import AppStateStore, get_state_store
from browser.browser_environment import environment_key
from core.private_files import atomic_write_text, ensure_private_directory, make_file_private


LOGGER = logging.getLogger(__name__)


class AirChinaSessionUnavailable(RuntimeError):
    """Fixed public message; never include backend errors, URLs or profile data."""
    def __init__(self):
        super().__init__(
            "国航所选浏览器、环境或档案不可用；请正常退出占用该档案的项目 Chrome，并检查环境、代理及档案配置。"
            "本次未发起查询，不会自动切换备用档案或浏览器后端，也不会删除锁文件。"
        )


CHROME_PROFILE_VERSION = "v2"
CHROME_PROFILE_LOCK_FILES = ("SingletonLock", "SingletonCookie", "SingletonSocket")
CHROME_PROFILE_RECOVERY_SUFFIXES = ("recovery", "recovery-2", "recovery-3")
PROFILE_STATE_FILENAME = "profile_state.json"
PROFILE_STATE_KEY = "browser_profile_state"
CHROME_PROFILE_SITE_DATA_DIRS = (
    "Cache",
    "Code Cache",
    "GPUCache",
    "DawnCache",
    "GrShaderCache",
    "ShaderCache",
    "Service Worker",
    "Session Storage",
    "Local Storage",
    "IndexedDB",
    "File System",
    "blob_storage",
)
CHROME_PROFILE_SITE_DATA_FILES = (
    "Cookies",
    "Cookies-journal",
    "Network/Cookies",
    "Network/Cookies-journal",
    "History",
    "History-journal",
    "Top Sites",
    "Top Sites-journal",
    "Visited Links",
)


class BrowserSessionManager:
    """Owns browser backend startup, context creation, and session metadata."""

    def __init__(self, app_config: AppConfig, *, state_store: AppStateStore | None = None) -> None:
        self.app_config = app_config
        database_path = getattr(app_config, "database_path", None)
        self._state_store = state_store or (get_state_store(Path(database_path)) if database_path else None)
        self._backend_manager: BackendFallbackManager | None = None
        self._context_session_metadata: dict[int, BrowserSessionMetadata] = {}
        self._context_profile_names: dict[int, str] = {}

    @property
    def active_backend(self):
        if self._backend_manager is None:
            return None
        return self._backend_manager.active_backend

    async def start(self, backend_names: list[str] | None = None) -> str:
        names = backend_names or [self.app_config.browser_backend, *list(self.app_config.browser_backend_fallbacks)]
        ensure_private_directory(self.app_config.runtime_dir / "browser_profiles")
        self._backend_manager = BackendFallbackManager(
            backend_names=names,
            headless=self.app_config.headless,
            browser_channel=self.app_config.browser_channel,
            profile_root=self.app_config.runtime_dir / "browser_profiles",
        )
        return await self._backend_manager.start()

    async def stop(self) -> None:
        if self._backend_manager is not None:
            await self._backend_manager.stop()
        self._backend_manager = None
        self._context_session_metadata.clear()
        self._context_profile_names.clear()

    async def health_check(
        self,
        *,
        active_only: bool = True,
        deep: bool = False,
    ) -> list[dict[str, str | bool]]:
        if self._backend_manager is None:
            raise RuntimeError("BrowserSessionManager is not started")
        return await self._backend_manager.health_check(
            self.configured_backend_names(),
            active_only=active_only,
            deep=deep,
        )

    async def new_page(
        self,
        provider: ProviderConfig,
        *,
        allow_saved_session: bool = True,
        backend_name: str | None = None,
    ) -> tuple[Page, BrowserContext]:
        if self._backend_manager is None:
            raise RuntimeError("BrowserSessionManager is not started")

        errors: list[str] = []
        environment = getattr(provider, "browser_environment", None)
        options = environment.context_options() if environment is not None else {}
        locale = options.pop("locale", provider.locale)
        timezone_id = options.pop("timezone_id", provider.timezone)
        candidates = [backend_name] if backend_name else self.backend_names_for_provider(provider)
        if environment is not None:
            if provider.name != "airchina" or not candidates or candidates[0] != "chrome":
                raise AirChinaSessionUnavailable()
            # The app defaults include a Playwright fallback. Fixed environments
            # must use the primary Chrome only, never another identity on failure.
            candidates = ["chrome"]
        for candidate_name in candidates:
            if not candidate_name:
                continue
            try:
                profile_name = self.profile_name_for_backend(provider, candidate_name)
                if self._is_chrome_backend(candidate_name):
                    profile_name = self._select_healthy_chrome_profile(provider, candidate_name)
                    if provider.name == "airchina":
                        path = self.persistent_profile_path_for_backend(provider, candidate_name, profile_name)
                        # A dangling lock symlink is also ambiguous. Never delete
                        # it, assume it is stale, or silently use another identity.
                        locked = self.chrome_profile_is_locked(path)
                        healthy, _ = self._chrome_profile_is_healthy(path, allow_missing=True)
                        state = self._profile_state().get("airchina", {}).get("chrome", {})
                        polluted = state.get("polluted_profiles") or {}
                        if locked or not healthy or profile_name in polluted:
                            raise AirChinaSessionUnavailable()
                backend = await self._backend_manager.ensure_backend(candidate_name)
                session_metadata = build_session_metadata(
                    backend_name=candidate_name,
                    storage_state_file=provider.storage_state_file,
                    allow_saved_session=allow_saved_session,
                )
                context = await backend.new_context(
                    storage_state=session_metadata.storage_state_path,
                    extra_http_headers=provider.extra_headers or None,
                    locale=locale,
                    timezone_id=timezone_id,
                    profile_name=profile_name,
                    **({"browser_environment_options": options} if environment is not None else {}),
                )
                self._context_session_metadata[id(context)] = session_metadata
                self._context_profile_names[id(context)] = profile_name
                page = await backend.new_page(context)
                return page, context
            except Exception as exc:
                if provider.name == "airchina":
                    # Startup races (including a manual window still owning the
                    # profile) must not fall through to a fresh backend either.
                    raise AirChinaSessionUnavailable() from None
                errors.append(f"{candidate_name}: {exc}")
                LOGGER.warning("new page failed provider=%s backend=%s error=%s", provider.name, candidate_name, exc)
        raise RuntimeError(f"No browser backend available for provider={provider.name}: {' | '.join(errors)}")

    async def close_context_quietly(self, context: BrowserContext | None) -> None:
        if context is None or self._backend_manager is None:
            return
        try:
            session_metadata = self.session_metadata_for_context(context)
            backend = (
                self._backend_manager.get_backend(session_metadata.browser_backend)
                if session_metadata.browser_backend
                else self._backend_manager.active_backend
            )
            if backend:
                await asyncio.wait_for(backend.close_context(context), timeout=8)
        except BaseException as error:
            LOGGER.debug("context close skipped: %s", error)
        finally:
            self._context_session_metadata.pop(id(context), None)
            self._context_profile_names.pop(id(context), None)

    def configured_backend_names(self) -> list[str]:
        names = [self.app_config.browser_backend, *self.app_config.browser_backend_fallbacks]
        for provider in self.app_config.providers.values():
            if provider.browser_backend:
                names.append(provider.browser_backend)
            names.extend(provider.browser_backend_fallbacks or [])
        return self._dedupe_backend_names(names)

    def backend_names_for_provider(self, provider: ProviderConfig) -> list[str]:
        names: list[str] = []
        if provider.browser_backend:
            names.append(provider.browser_backend)
        names.extend(provider.browser_backend_fallbacks or [])
        names.extend([self.app_config.browser_backend, *self.app_config.browser_backend_fallbacks])
        return self._dedupe_backend_names(names)

    def context_backend_name(self, context: BrowserContext | None) -> str:
        return self.session_metadata_for_context(context).browser_backend

    def storage_state_path_for_backend(self, provider: ProviderConfig, backend_name: str | None) -> str | None:
        return build_session_metadata(
            backend_name=backend_name,
            storage_state_file=provider.storage_state_file,
        ).storage_state_path

    def persistent_profile_path_for_backend(
        self,
        provider: ProviderConfig,
        backend_name: str | None,
        profile_name: str | None = None,
    ) -> Path:
        backend = str(backend_name or "").strip().lower() or self.app_config.browser_backend
        profile = profile_name or self.profile_name_for_backend(provider, backend)
        return self.app_config.runtime_dir / "browser_profiles" / backend / profile

    @staticmethod
    def profile_name_for_backend(provider: ProviderConfig, backend_name: str | None) -> str:
        backend = str(backend_name or "").strip().lower()
        if backend == "chrome":
            suffix = f"-env-{environment_key(provider)}" if environment_key(provider) else ""
            return f"{provider.name}-{CHROME_PROFILE_VERSION}{suffix}"
        return provider.name

    def session_artifact_for_context(
        self,
        context: BrowserContext | None,
        provider: ProviderConfig,
    ) -> BrowserSessionArtifact:
        backend_name = self.context_backend_name(context)
        profile_name = self._context_profile_names.get(id(context)) if context is not None else None
        return session_artifact_for_backend(
            provider_name=provider.name,
            backend_name=backend_name,
            storage_state_file=provider.storage_state_file,
            persistent_profile_dir=self.persistent_profile_path_for_backend(provider, backend_name, profile_name),
        )

    def profile_name_for_context(self, context: BrowserContext | None) -> str | None:
        if context is None:
            return None
        return self._context_profile_names.get(id(context))

    def session_metadata_for_context(self, context: BrowserContext | None) -> BrowserSessionMetadata:
        if context is None:
            return BrowserSessionMetadata(browser_backend="", storage_state_loaded=False, credential_login_allowed=False)
        return self._context_session_metadata.get(
            id(context),
            BrowserSessionMetadata(browser_backend="", storage_state_loaded=False, credential_login_allowed=False),
        )

    async def save_storage_state_if_allowed(self, context: BrowserContext, provider: ProviderConfig) -> None:
        backend_name = self.context_backend_name(context)
        if not saved_session_allowed_for_backend(backend_name):
            LOGGER.info(
                "skipping storage_state save for provider=%s backend=%s",
                provider.name,
                backend_name or "unknown",
            )
            return
        ensure_private_directory(provider.storage_state_file.parent)
        await context.storage_state(path=str(provider.storage_state_file))
        make_file_private(provider.storage_state_file)

    def chrome_profile_health(self, provider: ProviderConfig, backend_name: str | None = "chrome") -> dict[str, object]:
        profile_name = self.profile_name_for_backend(provider, backend_name)
        profile_dir = self.persistent_profile_path_for_backend(provider, backend_name, profile_name)
        ok, reason = self._chrome_profile_is_healthy(profile_dir)
        selected_profile = self.selected_chrome_profile_name(provider, backend_name)
        selected_dir = self.persistent_profile_path_for_backend(provider, backend_name, selected_profile)
        state = self._profile_state().get(provider.name, {}).get("chrome", {})
        polluted_profiles = state.get("polluted_profiles") if isinstance(state.get("polluted_profiles"), dict) else {}
        forced_profile = state.get("forced_profile")
        # Only fall back to primary for display when the primary is actually open
        # (locked) and no explicit profile was forced; never mask a quarantined
        # primary or an explicit "switch to recovery" preference.
        if (
            provider.name != "airchina"
            and forced_profile in (None, "")
            and profile_name not in polluted_profiles
            and self.chrome_profile_is_locked(profile_dir)
            and not selected_dir.exists()
        ):
            selected_profile = profile_name
            selected_dir = profile_dir
        entries = self.chrome_profile_entries(provider, backend_name)
        any_locked = any(entry["locked"] for entry in entries)
        selected_ok, selected_reason = self._chrome_profile_is_healthy(selected_dir)
        if selected_profile in polluted_profiles:
            selected_ok = False
            selected_reason = f"profile quarantined: {polluted_profiles[selected_profile].get('reason', 'unknown')}"
        locked = self.chrome_profile_is_locked(selected_dir)
        return {
            "backend": str(backend_name or "").strip().lower() or self.app_config.browser_backend,
            "provider": provider.name,
            "profile_name": profile_name,
            "profile_path": str(profile_dir),
            "selected_profile_name": selected_profile,
            "selected_profile_path": str(selected_dir),
            "forced_profile": state.get("forced_profile"),
            "polluted_profiles": polluted_profiles,
            "last_manual_opened_at": state.get("last_manual_opened_at"),
            "exists": profile_dir.exists(),
            "selected_exists": selected_dir.exists(),
            "locked": locked,
            "any_locked": any_locked,
            "selected_ok": selected_ok,
            "selected_reason": selected_reason,
            "ok": ok,
            "reason": reason,
            "profiles": entries,
        }

    def chrome_profile_entries(self, provider: ProviderConfig, backend_name: str | None = "chrome") -> list[dict[str, object]]:
        base_name = self.profile_name_for_backend(provider, backend_name)
        names = [base_name, *[f"{base_name}-{suffix}" for suffix in CHROME_PROFILE_RECOVERY_SUFFIXES]]
        state = self._profile_state().get(provider.name, {}).get("chrome", {})
        polluted_profiles = state.get("polluted_profiles") if isinstance(state.get("polluted_profiles"), dict) else {}
        entries: list[dict[str, object]] = []
        for name in names:
            path = self.persistent_profile_path_for_backend(provider, backend_name, name)
            ok, reason = self._chrome_profile_is_healthy(path)
            pollution = polluted_profiles.get(name) if isinstance(polluted_profiles.get(name), dict) else None
            entries.append(
                {
                    "name": name,
                    "path": str(path),
                    "exists": path.exists(),
                    "locked": self.chrome_profile_is_locked(path),
                    "ok": ok,
                    "reason": reason,
                    "is_recovery": name != base_name,
                    "polluted": pollution is not None,
                    "pollution": pollution,
                }
            )
        return entries

    def selected_chrome_profile_name(self, provider: ProviderConfig, backend_name: str | None = "chrome") -> str:
        return self._select_healthy_chrome_profile(provider, backend_name, log=False)

    def set_chrome_profile_preference(
        self,
        provider_name: str,
        *,
        forced_profile: str | None,
        last_manual_opened_at: str | None = None,
    ) -> dict[str, object]:
        state = self._profile_state()
        provider_state = dict(state.get(provider_name) or {})
        chrome_state = dict(provider_state.get("chrome") or {})
        if forced_profile:
            chrome_state["forced_profile"] = forced_profile
        else:
            chrome_state.pop("forced_profile", None)
        if last_manual_opened_at:
            chrome_state["last_manual_opened_at"] = last_manual_opened_at
        provider_state["chrome"] = chrome_state
        state[provider_name] = provider_state
        self._write_profile_state(state)
        return chrome_state

    def mark_chrome_profile_polluted(
        self,
        provider: ProviderConfig,
        backend_name: str | None = "chrome",
        *,
        profile_name: str | None = None,
        reason: str = "",
    ) -> dict[str, object]:
        selected = profile_name or self.selected_chrome_profile_name(provider, backend_name)
        state = self._profile_state()
        provider_state = dict(state.get(provider.name) or {})
        chrome_state = dict(provider_state.get("chrome") or {})
        polluted_profiles = dict(chrome_state.get("polluted_profiles") or {})
        polluted_profiles[selected] = {
            "marked_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "reason": reason,
        }
        chrome_state["polluted_profiles"] = polluted_profiles
        provider_state["chrome"] = chrome_state
        state[provider.name] = provider_state
        self._write_profile_state(state)

        next_profile = self.selected_chrome_profile_name(provider, backend_name)
        chrome_state = dict(self._profile_state().get(provider.name, {}).get("chrome", {}))
        if next_profile and next_profile != selected:
            chrome_state["forced_profile"] = next_profile
            provider_state = dict(state.get(provider.name) or {})
            provider_state["chrome"] = chrome_state
            state[provider.name] = provider_state
            self._write_profile_state(state)

        LOGGER.warning(
            "provider=%s backend=chrome quarantined profile=%s; next_profile=%s reason=%s",
            provider.name,
            selected,
            next_profile,
            reason,
        )
        return {
            "provider": provider.name,
            "profile_name": selected,
            "next_profile_name": next_profile,
            "chrome_profile": self.chrome_profile_health(provider, backend_name),
        }

    def clean_chrome_profile_site_data(
        self,
        provider: ProviderConfig,
        backend_name: str | None = "chrome",
        *,
        profile_name: str | None = None,
        switch_to_recovery: bool = False,
    ) -> dict[str, object]:
        selected = profile_name or self.selected_chrome_profile_name(provider, backend_name)
        profile_dir = self.persistent_profile_path_for_backend(provider, backend_name, selected)
        if self.chrome_profile_is_locked(profile_dir):
            raise RuntimeError(
                f"Chrome profile is in use or has an ambiguous lock: {selected}. "
                "Close the project Chrome normally before maintenance."
            )
        default_dir = profile_dir / "Default"
        removed: list[str] = []
        skipped: list[str] = []

        targets = [profile_dir / name for name in CHROME_PROFILE_LOCK_FILES]
        targets.extend(default_dir / name for name in CHROME_PROFILE_SITE_DATA_DIRS)
        targets.extend(default_dir / name for name in CHROME_PROFILE_SITE_DATA_FILES)

        for target in targets:
            if not target.exists() and not target.is_symlink():
                continue
            try:
                if target.is_symlink() or not target.is_dir():
                    target.unlink()
                else:
                    shutil.rmtree(target)
                removed.append(str(target))
            except Exception as exc:
                skipped.append(f"{target}: {exc}")

        state = self._profile_state()
        provider_state = dict(state.get(provider.name) or {})
        chrome_state = dict(provider_state.get("chrome") or {})
        chrome_state["last_cleanup_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        chrome_state["last_cleanup_profile"] = selected
        chrome_state["last_cleanup_removed"] = len(removed)
        polluted_profiles = dict(chrome_state.get("polluted_profiles") or {})
        polluted_profiles.pop(selected, None)
        if polluted_profiles:
            chrome_state["polluted_profiles"] = polluted_profiles
        else:
            chrome_state.pop("polluted_profiles", None)
        if switch_to_recovery:
            chrome_state["forced_profile"] = "recovery"
        provider_state["chrome"] = chrome_state
        state[provider.name] = provider_state
        self._write_profile_state(state)

        return {
            "provider": provider.name,
            "profile_name": selected,
            "profile_path": str(profile_dir),
            "removed": removed,
            "skipped": skipped,
            "switched_to_recovery": switch_to_recovery,
            "chrome_profile": self.chrome_profile_health(provider, backend_name),
        }

    def _select_healthy_chrome_profile(
        self,
        provider: ProviderConfig,
        backend_name: str | None,
        *,
        log: bool = True,
    ) -> str:
        base_name = self.profile_name_for_backend(provider, backend_name)
        recovery_names = [f"{base_name}-{suffix}" for suffix in CHROME_PROFILE_RECOVERY_SUFFIXES]
        chrome_state = self._profile_state().get(provider.name, {}).get("chrome", {})
        forced_profile = chrome_state.get("forced_profile")
        polluted_profiles = chrome_state.get("polluted_profiles") if isinstance(chrome_state.get("polluted_profiles"), dict) else {}
        known_profiles = [base_name, *recovery_names]
        if forced_profile in known_profiles:
            candidates = [forced_profile, *[name for name in known_profiles if name != forced_profile]]
        elif forced_profile == "recovery":
            candidates = [*recovery_names, base_name]
        else:
            candidates = [base_name, *recovery_names]
        if provider.name == "airchina":
            # Manual preparation and inspection must target the same identity.
            # Availability is checked by new_page; inspection UIs may still show
            # the selected-but-locked profile without silently changing it.
            return candidates[0]
        last_reason = ""
        polluted_fallback: str | None = None
        for profile_name in candidates:
            profile_dir = self.persistent_profile_path_for_backend(provider, backend_name, profile_name)
            ok, reason = self._chrome_profile_is_healthy(profile_dir, allow_missing=True)
            polluted = profile_name in polluted_profiles
            if ok and not polluted:
                if log and profile_name != base_name:
                    LOGGER.warning(
                        "provider=%s backend=chrome using recovery profile=%s because primary profile is unhealthy: %s",
                        provider.name,
                        profile_name,
                        last_reason or "unknown",
                    )
                return profile_name
            if ok and polluted and polluted_fallback is None:
                polluted_fallback = profile_name
            last_reason = reason
            if log:
                if polluted:
                    reason = f"profile quarantined: {polluted_profiles.get(profile_name, {}).get('reason', 'unknown')}"
                LOGGER.warning(
                    "provider=%s backend=chrome profile=%s unhealthy: %s",
                    provider.name,
                    profile_name,
                    reason,
                )
        return polluted_fallback or candidates[-1]

    def _profile_state_path(self) -> Path:
        return self.app_config.runtime_dir / "browser_profiles" / PROFILE_STATE_FILENAME

    def _read_legacy_profile_state(self) -> dict[str, Any]:
        path = self._profile_state_path()
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    def _profile_state(self) -> dict[str, Any]:
        if self._state_store is None:
            return self._read_legacy_profile_state()
        legacy_path = self._profile_state_path()
        if legacy_path.exists():
            legacy = self._read_legacy_profile_state()
            if legacy:
                merged = {**legacy, **(self._state_store.get(PROFILE_STATE_KEY, {}) or {})}
                self._write_profile_state(merged)
            try:
                legacy_path.unlink()
            except OSError:
                pass
        stored = self._state_store.get(PROFILE_STATE_KEY, {})
        return stored if isinstance(stored, dict) else {}

    def _write_profile_state(self, state: dict[str, object]) -> None:
        payload = {
            **state,
            "_updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        }
        if self._state_store is not None:
            self._state_store.set(PROFILE_STATE_KEY, payload)
            legacy_path = self._profile_state_path()
            if legacy_path.exists():
                try:
                    legacy_path.unlink()
                except OSError:
                    pass
            return
        atomic_write_text(self._profile_state_path(), json.dumps(payload, ensure_ascii=False, indent=2))

    def profile_state_revision(self) -> str | int | None:
        if self._state_store is not None:
            self._profile_state()
            revision = self._state_store.updated_at(PROFILE_STATE_KEY)
            if revision is not None:
                return revision
        path = self._profile_state_path()
        return path.stat().st_mtime_ns if path.exists() else None

    @staticmethod
    def _singleton_lock_has_live_owner(profile_dir: Path) -> bool | None:
        lock_path = profile_dir / "SingletonLock"
        if not lock_path.is_symlink():
            return None
        try:
            target = os.readlink(lock_path)
        except OSError:
            return None
        match = re.fullmatch(r"(.+)-(\d+)", target)
        if not match or os.name != "posix":
            return None
        host, pid_text = match.groups()
        if host != socket.gethostname():
            return True
        pid = int(pid_text)
        if pid <= 0:
            return None
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return None
        try:
            proc = subprocess.run(
                ["ps", "-p", str(pid), "-o", "comm="],
                capture_output=True,
                text=True,
                timeout=1,
                check=False,
            )
        except Exception:
            return True
        command = (proc.stdout or "").strip().lower()
        if proc.returncode != 0:
            return False
        if not command:
            return True
        return "chrome" in command or "chromium" in command

    @classmethod
    def chrome_profile_is_locked(cls, profile_dir: Path) -> bool:
        present = any(
            (profile_dir / name).exists() or (profile_dir / name).is_symlink()
            for name in CHROME_PROFILE_LOCK_FILES
        )
        if not present:
            return False
        return cls._singleton_lock_has_live_owner(profile_dir) is not False

    @classmethod
    def _chrome_profile_is_healthy(
        cls,
        profile_dir: Path,
        *,
        allow_missing: bool = False,
    ) -> tuple[bool, str]:
        if not profile_dir.exists():
            return (True, "profile does not exist yet") if allow_missing else (False, "profile not created yet")
        if cls.chrome_profile_is_locked(profile_dir):
            lock_file = next(
                name for name in CHROME_PROFILE_LOCK_FILES
                if (profile_dir / name).exists() or (profile_dir / name).is_symlink()
            )
            return False, f"profile lock present: {lock_file}"
        preferences = profile_dir / "Default" / "Preferences"
        if preferences.exists():
            try:
                json.loads(preferences.read_text(encoding="utf-8"))
            except Exception as exc:
                return False, f"invalid Preferences JSON: {exc}"
        return True, "ok"

    @staticmethod
    def _is_chrome_backend(backend_name: str | None) -> bool:
        return str(backend_name or "").strip().lower() == "chrome"

    @staticmethod
    def _dedupe_backend_names(names: list[str | None]) -> list[str]:
        return list(dict.fromkeys([str(name).strip().lower() for name in names if str(name or "").strip()]))

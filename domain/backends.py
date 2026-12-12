"""Pure browser-backend capability metadata (no Playwright or implementation imports)."""

from __future__ import annotations

from dataclasses import dataclass
import os


ANTI_DETECT_FLAG = "FLIGHT_TRACKER_ENABLE_ANTI_DETECT_BACKENDS"
ANTI_DETECT_BACKENDS = frozenset({"rebrowser", "patchright", "camoufox"})


@dataclass(frozen=True, slots=True)
class BackendCapabilities:
    supports_storage_state: bool
    supports_credential_login: bool
    supports_persistent_profile: bool = False


@dataclass(frozen=True, slots=True)
class BackendSpec:
    name: str
    module_name: str
    class_name: str
    description: str
    safety_tier: str
    capabilities: BackendCapabilities


BACKEND_SPECS: tuple[BackendSpec, ...] = (
    BackendSpec(
        name="playwright",
        module_name="backends.playwright",
        class_name="PlaywrightBackend",
        description="Standard Playwright Chromium backend.",
        safety_tier="stable",
        capabilities=BackendCapabilities(
            supports_storage_state=True,
            supports_credential_login=True,
        ),
    ),
    BackendSpec(
        name="rebrowser",
        module_name="backends.rebrowser",
        class_name="RebrowserBackend",
        description="Rebrowser Playwright replacement with stealth patches.",
        safety_tier="experimental",
        capabilities=BackendCapabilities(
            supports_storage_state=False,
            supports_credential_login=False,
        ),
    ),
    BackendSpec(
        name="patchright",
        module_name="backends.patchright",
        class_name="PatchrightBackend",
        description="Patchright Chromium backend with anti-detection fixes.",
        safety_tier="experimental",
        capabilities=BackendCapabilities(
            supports_storage_state=False,
            supports_credential_login=False,
        ),
    ),
    BackendSpec(
        name="camoufox",
        module_name="backends.camoufox",
        class_name="CamoufoxBackend",
        description="Camoufox anti-detect Firefox backend.",
        safety_tier="experimental",
        capabilities=BackendCapabilities(
            supports_storage_state=False,
            supports_credential_login=False,
        ),
    ),
    BackendSpec(
        name="chrome",
        module_name="backends.chrome",
        class_name="SystemChromeBackend",
        description="System Google Chrome with a persistent provider profile.",
        safety_tier="stable",
        capabilities=BackendCapabilities(
            supports_storage_state=False,
            supports_credential_login=True,
            supports_persistent_profile=True,
        ),
    ),
    BackendSpec(
        name="chrome_cdp",
        module_name="backends.chrome_cdp",
        class_name="CdpChromeBackend",
        description="System Google Chrome launched normally and attached over CDP.",
        safety_tier="experimental",
        capabilities=BackendCapabilities(
            supports_storage_state=False,
            supports_credential_login=False,
            supports_persistent_profile=True,
        ),
    ),
)

_SPEC_BY_NAME = {spec.name: spec for spec in BACKEND_SPECS}


def anti_detect_backends_enabled() -> bool:
    return os.getenv(ANTI_DETECT_FLAG, "").strip().lower() in {"1", "true", "yes", "on"}


def backend_is_enabled(name: str | None) -> bool:
    normalized = str(name or "").strip().lower()
    return normalized not in ANTI_DETECT_BACKENDS or anti_detect_backends_enabled()


def backend_spec(name: str | None) -> BackendSpec | None:
    return _SPEC_BY_NAME.get(str(name or "").strip().lower())


def known_backend_names() -> list[str]:
    return [spec.name for spec in BACKEND_SPECS]

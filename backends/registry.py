"""Browser backend runtime registry built from domain capability specs."""

from __future__ import annotations

from dataclasses import dataclass

from domain.backends import (
    ANTI_DETECT_FLAG as _ANTI_DETECT_FLAG,
    BACKEND_SPECS,
    BackendCapabilities,
    anti_detect_backends_enabled,
    backend_is_enabled,
)
from .base import BrowserBackend
from .playwright import PlaywrightBackend


@dataclass(frozen=True, slots=True)
class BackendDefinition:
    name: str
    description: str
    safety_tier: str
    capabilities: BackendCapabilities
    cls: type[BrowserBackend] | None = None
    unavailable_reason: str = ""

    @property
    def available(self) -> bool:
        return self.cls is not None and not self.unavailable_reason


_BACKENDS: dict[str, type[BrowserBackend]] = {
    "playwright": PlaywrightBackend,
}
_DEFINITIONS: dict[str, BackendDefinition] = {}
_OPTIONAL_LOADED = False


def _load_optional_backends() -> None:
    """Lazy-load backend implementations and keep failure reasons for diagnostics."""
    global _OPTIONAL_LOADED
    if _OPTIONAL_LOADED:
        return

    for spec in BACKEND_SPECS:
        try:
            if spec.name == "playwright":
                cls = PlaywrightBackend
            else:
                module = __import__(spec.module_name, fromlist=[""])
                cls = getattr(module, spec.class_name)
            _BACKENDS[spec.name] = cls
            _DEFINITIONS[spec.name] = BackendDefinition(
                name=spec.name,
                description=spec.description,
                safety_tier=spec.safety_tier,
                capabilities=spec.capabilities,
                cls=cls,
            )
        except Exception as exc:
            _DEFINITIONS[spec.name] = BackendDefinition(
                name=spec.name,
                description=spec.description,
                safety_tier=spec.safety_tier,
                capabilities=spec.capabilities,
                cls=None,
                unavailable_reason=f"{type(exc).__name__}: {exc}",
            )
    _OPTIONAL_LOADED = True


def backend_definition(name: str | None) -> BackendDefinition | None:
    normalized = str(name or "").strip().lower()
    if not normalized:
        return None
    _load_optional_backends()
    return _DEFINITIONS.get(normalized)


def backend_capabilities(name: str | None) -> BackendCapabilities:
    definition = backend_definition(name)
    if definition is None:
        return BackendCapabilities(
            supports_storage_state=False,
            supports_credential_login=False,
        )
    return definition.capabilities


def known_backend_names() -> list[str]:
    _load_optional_backends()
    return list(_DEFINITIONS.keys())


def selectable_backend_names() -> list[str]:
    _load_optional_backends()
    return [name for name in _DEFINITIONS if backend_is_enabled(name)]


def available_backend_names() -> list[str]:
    _load_optional_backends()
    return [
        name
        for name, definition in _DEFINITIONS.items()
        if backend_is_enabled(name) and definition.available
    ]


def backend_registry_payload() -> list[dict[str, object]]:
    _load_optional_backends()
    payload = []
    for definition in _DEFINITIONS.values():
        enabled = backend_is_enabled(definition.name)
        unavailable_reason = definition.unavailable_reason
        if not enabled:
            unavailable_reason = (
                f"disabled; set {_ANTI_DETECT_FLAG}=1 to enable experimental anti-detect backends"
            )
        payload.append({
            "name": definition.name,
            "description": definition.description,
            "safety_tier": definition.safety_tier,
            "enabled": enabled,
            "available": enabled and definition.available,
            "unavailable_reason": unavailable_reason,
            "capabilities": {
                "supports_storage_state": definition.capabilities.supports_storage_state,
                "supports_credential_login": definition.capabilities.supports_credential_login,
                "supports_persistent_profile": definition.capabilities.supports_persistent_profile,
            },
        })
    return payload


def create_backend(name: str) -> BrowserBackend:
    normalized = str(name or "").strip().lower()
    definition = backend_definition(normalized)
    if definition is None:
        raise ValueError(
            f"Unknown browser backend: {name!r}. "
            f"Known: {known_backend_names()}"
        )
    if not backend_is_enabled(normalized):
        raise ValueError(
            f"Browser backend {normalized!r} is disabled by default. "
            f"Set {_ANTI_DETECT_FLAG}=1 to enable it explicitly."
        )
    if definition.cls is None:
        raise ValueError(
            f"Browser backend {normalized!r} is unavailable: "
            f"{definition.unavailable_reason}"
        )
    return definition.cls()


def register_backend(name: str, cls: type[BrowserBackend]) -> None:
    normalized = str(name or "").strip().lower()
    if not normalized:
        raise ValueError("backend name cannot be empty")
    _BACKENDS[normalized] = cls
    _DEFINITIONS[normalized] = BackendDefinition(
        name=normalized,
        description="Registered custom backend.",
        safety_tier="custom",
        capabilities=BackendCapabilities(
            supports_storage_state=False,
            supports_credential_login=False,
        ),
        cls=cls,
    )

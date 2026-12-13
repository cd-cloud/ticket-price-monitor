"""Compatibility re-exports; canonical definitions live in domain.browser_environment."""

from domain.fingerprint import SCRIPT_DIGEST
from domain.browser_environment import (
    PRESETS,
    BrowserEnvironment,
    BrowserEnvironmentError,
    environment_key,
    environment_summary,
    expand_environment_preset,
    launch_options,
    parse_browser_environment,
)

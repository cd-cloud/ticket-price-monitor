"""Lazy compatibility shim; adapter implementation lives in experiments.airchina_source_adapter."""

import importlib

_EXPORTS = {
    "build_query_service",
    "create_airchina_source",
    "flyclaw_records_from_report",
    "query_airchina_plan",
    "query_airchina_source",
}


def __getattr__(name: str):
    if name in _EXPORTS:
        module = importlib.import_module("experiments.airchina_source_adapter")
        return getattr(module, name)
    raise AttributeError(name)

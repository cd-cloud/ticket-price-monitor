"""Module alias; implementation lives in providers.airchina.network_diagnostics."""
import importlib as _importlib
import sys as _sys

_sys.modules[__name__] = _importlib.import_module("providers.airchina.network_diagnostics")

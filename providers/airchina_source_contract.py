"""Module alias; implementation lives in providers.airchina.source_contract."""
import importlib as _importlib
import sys as _sys

_sys.modules[__name__] = _importlib.import_module("providers.airchina.source_contract")

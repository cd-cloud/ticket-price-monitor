"""Module alias; implementation lives in providers.airchina.result_wait."""
import importlib as _importlib
import sys as _sys

_sys.modules[__name__] = _importlib.import_module("providers.airchina.result_wait")

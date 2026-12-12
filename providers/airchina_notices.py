"""Module alias; implementation lives in providers.airchina.notices."""
import importlib as _importlib
import sys as _sys

_sys.modules[__name__] = _importlib.import_module("providers.airchina.notices")

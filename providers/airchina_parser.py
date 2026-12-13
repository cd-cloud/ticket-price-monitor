"""Module alias; implementation lives in providers.airchina.parser."""
import importlib as _importlib
import sys as _sys

_sys.modules[__name__] = _importlib.import_module("providers.airchina.parser")

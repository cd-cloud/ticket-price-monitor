"""Module alias; implementation lives in providers.ctrip.parser."""
import importlib as _importlib
import sys as _sys

_sys.modules[__name__] = _importlib.import_module("providers.ctrip.parser")

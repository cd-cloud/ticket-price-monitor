"""Module alias; implementation lives in providers.ctrip.tail_operations."""
import importlib as _importlib
import sys as _sys

_sys.modules[__name__] = _importlib.import_module("providers.ctrip.tail_operations")

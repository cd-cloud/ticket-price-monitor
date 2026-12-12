"""Module alias; implementation lives in providers.feizhu.tail_runner."""
import importlib as _importlib
import sys as _sys

_sys.modules[__name__] = _importlib.import_module("providers.feizhu.tail_runner")

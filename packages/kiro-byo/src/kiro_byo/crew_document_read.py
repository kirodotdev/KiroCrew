"""Compatibility import for Cardinal built-in tooling."""
from importlib import import_module as _import_module
import sys as _sys
_sys.modules[__name__] = _import_module(".tooling.crew_document_read", __package__)

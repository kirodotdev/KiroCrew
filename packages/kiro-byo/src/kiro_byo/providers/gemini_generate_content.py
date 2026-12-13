"""Compatibility import for the shared Cardinal wire library."""
from importlib import import_module as _import_module
import sys as _sys
_sys.modules[__name__] = _import_module('.wire.gemini_generate_content', __package__)

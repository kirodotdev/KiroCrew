"""Compatibility import for the shared Cardinal wire library; no executor here."""
from importlib import import_module as _import_module
import sys as _sys
_sys.modules[__name__] = _import_module(".wire.gemini_interactions", __package__)

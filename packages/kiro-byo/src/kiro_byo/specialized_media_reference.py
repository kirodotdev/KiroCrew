"""Compatibility import for the Cardinal optional module; no executor here."""
from importlib import import_module as _import_module
import sys as _sys
_sys.modules[__name__] = _import_module(".cardinal_modules.tool_layer.specialized_media_reference", __package__)

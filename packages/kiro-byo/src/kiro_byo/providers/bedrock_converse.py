"""Compatibility import for the shared Cardinal wire library."""
from importlib import import_module as _import_module
import sys as _sys
_sys.modules[__name__] = _import_module('.wire.bedrock_converse', __package__)

"""Compatibility seam for optional Format Module (Crew parser reuse)."""
from ..cardinal_modules.catalog import installed
if installed("format_module"):
    from importlib import import_module as _import_module
    import sys as _sys
    _sys.modules[__name__] = _import_module("..cardinal_modules.format_module.crew_document_read", __package__)
else:
    class DocumentReadError(RuntimeError):
        pass
    def extract_document(path, check):
        raise DocumentReadError("Cardinal Format Module is not installed")

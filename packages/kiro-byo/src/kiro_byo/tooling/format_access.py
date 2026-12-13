"""Tool-facing Format port, with direct optional-package dispatch.

No parser import before optional-package admission. Tool retains filesystem
admission, member policy, output pagination and provider wire translation.
Only fixed operations can load the optional Format implementation.
"""
from ..cardinal_modules import catalog


class FormatAccessError(ValueError):
    """Expected Format failure at the Tool boundary."""


def read_format(kind, path, *args, **kwargs):
    if kind not in {'inspect', 'package', 'media', 'document'}:
        raise ValueError('unknown Format operation')
    if not catalog.installed('format_module'):
        raise FormatAccessError('Cardinal Format Module is not installed')
    from ..cardinal_modules.format_module.formats import inspect, read_original, FormatError
    if kind == 'document':
        from ..crew_document_read import extract_document, DocumentReadError
        try:
            return extract_document(path, *args, **kwargs)
        except (OSError, DocumentReadError, FormatError) as exc:
            raise FormatAccessError(str(exc)) from exc
    if kind == 'package':
        from ..cardinal_modules.format_module.package_read import read_package
        operation = read_package
    else:
        operation = inspect if kind == 'inspect' else read_original
    try:
        return operation(path, *args, **kwargs)
    except (OSError, FormatError) as exc:
        raise FormatAccessError(str(exc)) from exc

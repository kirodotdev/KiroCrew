"""Canonical end-user plugin archive names for the 0.6.5 App upload contract.

Filenames are UX/protocol labels, NOT trust or authorization boundaries: each
installer still verifies the actual ZIP members, manifest identity and hashes.
"""
from __future__ import annotations

ARCHIVE_NAMES = {
    'tiga': 'Tiga.zip',
    'dyna': 'Dyna.zip',
    'gaia': 'Gaia.zip',
}


def require_archive_name(plugin_id: str, filename: str | None) -> None:
    """Reject missing, old, alias, differently cased or path-like names."""
    expected = ARCHIVE_NAMES.get(plugin_id)
    if expected is None:
        raise ValueError('unknown BYO plugin identity')
    if filename != expected:
        raise ValueError(f'安装包名称必须是 {expected}；不接受旧名称、别名或缺失文件名')

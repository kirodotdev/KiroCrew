"""Build read-only and read-write SQLite URIs from a filesystem path.

The one builder for these URIs: two spellings of one URI is how they diverge.
"""

from __future__ import annotations

from pathlib import Path


def _with_empty_authority(uri: str) -> str:
    """Rewrite a ``file://host/share/...`` URI to SQLite's empty-authority form.

    ``Path.as_uri()`` turns a Windows UNC path into ``file://host/share/...``, and
    SQLite rejects any authority other than empty or ``localhost``. The
    ``file:////host/share/...`` spelling carries the same path behind an empty
    authority, which Windows reads as the UNC share. Every other URI is returned as is.
    """
    if uri.startswith("file://") and not uri.startswith("file:///"):
        return "file:////" + uri[len("file://") :]
    return uri


def read_only_uri(path: Path) -> str:
    """A ``mode=ro`` SQLite URI for *path* that opens exactly that file.

    ``as_uri()`` percent-encodes ``#``, ``%`` and ``?``, which a raw ``file:{path}``
    would hand to SQLite as a fragment, an escape and a query, so the connection
    would open a DIFFERENT database. Pass the result to
    ``sqlite3.connect(..., uri=True)``.
    """
    return f"{_with_empty_authority(path.absolute().as_uri())}?mode=ro"


def read_write_uri(path: Path) -> str:
    """A ``mode=rw`` SQLite URI for *path*: opens that existing file, never creates one.

    Quoted and UNC-safe exactly as :func:`read_only_uri`.
    """
    return f"{_with_empty_authority(path.absolute().as_uri())}?mode=rw"

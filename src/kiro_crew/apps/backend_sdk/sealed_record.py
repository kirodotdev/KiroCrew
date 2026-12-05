"""A spawned backend reads its app's sealed record (seam level 54).

The record ``ctx.sealed_record`` keeps: one JSON object per app in the data home's
``host-exec-grants/`` folder, which every sandbox seals read-only, the backend's own
included, and which only the gateway writes. A spawned backend can only read it: the
write is the gateway's, through the in-process context, and a write from inside the
sandbox would fail on the seal.
"""

from __future__ import annotations

import os
from typing import Any

from kiro_crew.apps import sealed_record_sdk
from kiro_crew.apps.backend_sdk.audit import APP_NAME_ENV

__all__ = ["SealedRecordUnreadable", "read_sealed_record"]

#: Raised when the record exists and cannot be read as one
#: (``apps.sealed_record_sdk.SealedRecordUnreadable``, an ``OSError``).
SealedRecordUnreadable = sealed_record_sdk.SealedRecordUnreadable


def read_sealed_record(app_name: str | None = None) -> dict[str, Any] | None:
    """This spawned backend's own app record, or ``None`` when it has none.

    ``apps.sealed_record_sdk.read_record`` for the ``KIROCREW_APP_NAME`` the gateway
    set when it spawned this process. *app_name*, when given, must be that same name:
    any other name, and a process the gateway did not name, raise ``LookupError``
    before anything is opened, so a backend reads only its own app's record. An
    in-process app reads ``ctx.sealed_record.read()``.

    Raises :data:`SealedRecordUnreadable` when the record exists and cannot be read as
    one (a link, a hardlinked or non-regular file, over 64 KiB, not a JSON object, or
    an error reading it); treat that as "cannot trust it", never as "no record". It
    blocks on the filesystem: call it off the event loop.
    """
    own = os.environ.get(APP_NAME_ENV, "").strip()
    if not own:
        raise LookupError(
            f"no app name: read_sealed_record is for a backend the gateway spawned (it "
            f"sets {APP_NAME_ENV}); an in-process app reads ctx.sealed_record"
        )
    if app_name is not None and app_name != own:
        raise LookupError("a backend reads only its own app's sealed record")
    return sealed_record_sdk.read_record(own)

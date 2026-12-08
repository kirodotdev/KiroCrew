"""``ctx.sealed_record``: one JSON record per app that only the gateway writes (seam level 54).

An app whose own decision must rest on a fact no agent can forge (which folder its
owner registered, say, before it runs code outside the sandbox) cannot keep that fact
in its data directory: every sandboxed process can write there. This seam keeps it in
the data home's ``host-exec-grants/`` folder instead (``host_exec_grants.GRANTS_LEAF``),
the direct crew-home child every sandbox seals read-only, the app backend's own
included, that cannot be renamed around and that only the gateway writes. Each app has
exactly one record there, ``<app>.record.json``, named from the app's own name; an app
name is kebab case (``manifest_names.app_name_error``), so the record never reads as an
app's enable marker, which is the bare name.

**Only the gateway writes it.** :func:`write_record` is offered to an app only as
``ctx.sealed_record.write``, which an in-process app's hooks hold and which names the
context's own app. A spawned backend is sandboxed, and the folder is read-only there in
every mode, so a write from it fails at the open; the backend SDK offers it the read
alone (``backend_sdk.read_sealed_record``). The attribution is the context's, as for
``ctx.audit``: in-process code runs in the gateway with the gateway's reach, so the seam
removes the private path, not process isolation.

**The write.** The record is a JSON object of at most :data:`MAX_RECORD_BYTES`, written
whole through a temp file and one rename inside the folder, opened without following a
link (``platform_compat.pinned_directory``): on POSIX the temp file is created and
renamed relative to that descriptor, and on Windows the held folder cannot be renamed or
replaced while the write runs. A link at the folder's name refuses the write. One
Security Event Log row per call: ``allowed``, written fail-closed after the record is
staged and before it is published, so a record is never published unrecorded; ``denied``
for a refused name or record; ``failed`` when it did not land.

**The read fails closed.** ``None`` only when no record exists. A link at the folder or
the record, a hardlinked or non-regular record, one over the cap, one that is not UTF-8
JSON or not an object, and any error opening or reading it raise
:class:`SealedRecordUnreadable`, never ``None``: "cannot read" must not pass for "none
yet", which an app would read as a first start.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from kiro_crew.apps.host_exec_grants import GRANTS_LEAF

logger = logging.getLogger(__name__)

#: The record's file name is the app's name and this suffix, under ``GRANTS_LEAF``.
RECORD_SUFFIX = ".record.json"
#: The largest record, in UTF-8 bytes of its JSON text, a write takes and a read accepts.
MAX_RECORD_BYTES = 64 * 1024
#: The operation half of every Security Event Log row, after ``<app>.``.
WRITE_OPERATION = "sealed_record.write"


class SealedRecordUnreadable(OSError):
    """The app's record exists in a state that cannot be read as its record.

    A link or reparse point, a hardlinked or non-regular file, a record over the cap,
    one that is not UTF-8 JSON or not a JSON object, or an error opening or reading it.
    Raised instead of answering ``None``, which means only that no record exists.
    """


def record_name(app_name: str) -> str:
    """``<app_name>.record.json``, or ``ValueError`` for a name no app can have.

    The name is held to the app-name contract every install door applies, so a path
    separator, a dot, ``..``, an empty or a reserved name is refused before any path is
    built.
    """
    from kiro_crew.apps.manifest_names import app_name_error

    if not isinstance(app_name, str):
        raise ValueError("an app record is named by an app name")
    error = app_name_error(app_name)
    if error is not None:
        raise ValueError(f"not an app name, so it names no record: {error}")
    return app_name + RECORD_SUFFIX


def _leaf() -> Path:
    from kiro_crew.config.paths import config_dir

    return config_dir() / GRANTS_LEAF


def _refuse_constant(value: str) -> Any:
    raise ValueError(f"{value} is not a JSON value")


def read_record(app_name: str) -> dict[str, Any] | None:
    """*app_name*'s record as a dict, or ``None`` when it has none.

    Raises ``ValueError`` for a name that is not an app's and
    :class:`SealedRecordUnreadable` for a record that exists and cannot be read as one.
    It blocks on the filesystem: call it off the event loop.
    """
    from kiro_crew import platform_compat

    name = record_name(app_name)
    try:
        pin = platform_compat.pinned_directory(_leaf(), links_only=True)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SealedRecordUnreadable(
            f"the sealed record folder is not a real folder or cannot be opened "
            f"({type(exc).__name__})"
        ) from exc
    with pin:
        try:
            text = pin.read_text(name, max_bytes=MAX_RECORD_BYTES)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise SealedRecordUnreadable(
                f"{name} is a link, not a private regular file, over "
                f"{MAX_RECORD_BYTES} bytes or unreadable ({type(exc).__name__})"
            ) from exc
    try:
        record = json.loads(text, parse_constant=_refuse_constant)
    except ValueError as exc:
        raise SealedRecordUnreadable(f"{name} is not JSON") from exc
    if not isinstance(record, dict):
        raise SealedRecordUnreadable(f"{name} is not a JSON object")
    return record


def _audit_refusal(app_name: str, error: str) -> None:
    """One denial row for a name that is not an app's; best effort, the refusal stands."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="app_sdk",
            operation=WRITE_OPERATION,
            outcome="denied",
            source="app_sdk",
            resources=repr(app_name)[:80],
            error=error,
        )
    except Exception:  # noqa: BLE001 - the refusal must survive audit unavailability
        logger.debug("sealed record denial audit failed", exc_info=True)


def write_record(app_name: str, record: dict[str, Any]) -> None:
    """Replace *app_name*'s record with *record*. GATEWAY ONLY (``ctx.sealed_record``).

    *record* is a ``dict`` whose JSON text (keys sorted, NaN and infinities refused) is
    at most :data:`MAX_RECORD_BYTES`. Raises ``ValueError`` or ``TypeError`` for a
    refused name or record before anything is written, and ``OSError`` when the record
    did not land: the folder is a link or not a folder, the write or its publishing
    rename failed (in a sandbox, the read-only seal), or its ``allowed`` row could not
    be recorded. Blocks on the filesystem and the audit write: call it off the event
    loop.
    """
    from kiro_crew import atomic_write, platform_compat
    from kiro_crew.apps.audit_sdk import AuditSDK
    from kiro_crew.owner_only_files import mkdirs_owner_only

    try:
        name = record_name(app_name)
    except ValueError as exc:
        _audit_refusal(app_name, str(exc))
        raise
    audit = AuditSDK(app_name, named_by_gateway=True)
    if not isinstance(record, dict):
        audit.record(WRITE_OPERATION, "denied", resources=name, error="not a JSON object")
        raise TypeError("an app record is a dict (a JSON object)")
    try:
        text = json.dumps(record, sort_keys=True, indent=1, allow_nan=False)
    except (TypeError, ValueError) as exc:
        audit.record(WRITE_OPERATION, "denied", resources=name, error="not JSON")
        raise type(exc)(f"the record is not JSON: {exc}") from exc
    content = text.encode("utf-8")
    shown = f"{name} bytes={len(content)}"
    if len(content) > MAX_RECORD_BYTES:
        audit.record(WRITE_OPERATION, "denied", resources=shown, error="over the size cap")
        raise ValueError(f"the record is {len(content)} bytes; the cap is {MAX_RECORD_BYTES}")

    def _record_before_publish(_fd: int) -> None:
        try:
            audit.record_or_raise(WRITE_OPERATION, "allowed", resources=shown)
        except Exception as exc:  # noqa: BLE001 - any unrecorded write is refused
            raise OSError(f"the write could not be recorded ({type(exc).__name__})") from exc

    leaf = _leaf()
    try:
        mkdirs_owner_only(leaf)
        with platform_compat.pinned_directory(leaf, links_only=True) as pin:
            pinned = atomic_write.pinned_parent_replace_supported()
            atomic_write.atomic_write(
                leaf / name,
                content,
                parent_dir_fd=pin.fileno() if pinned else None,
                on_staged=_record_before_publish,
            )
    except OSError as exc:
        audit.record(WRITE_OPERATION, "failed", resources=shown, error=type(exc).__name__)
        raise


class SealedRecordSDK:
    """``ctx.sealed_record``: this app's own record, read and written by the gateway.

    Bound to the context's own app name, so it reads and writes that app's record and
    no other. ``read()`` is :func:`read_record` and ``write(record)`` is
    :func:`write_record`; both block, so an event-loop handler calls them through
    ``asyncio.to_thread``. Not gated by a permission: the record is the app's own, and
    only in-process code, which runs in the gateway, holds the writer.
    """

    __slots__ = ("_app_name",)

    def __init__(self, app_name: str) -> None:
        self._app_name = app_name

    def read(self) -> dict[str, Any] | None:
        """The record, or ``None`` when there is none; :class:`SealedRecordUnreadable`
        when it exists and cannot be read as one."""
        return read_record(self._app_name)

    def write(self, record: dict[str, Any]) -> None:
        """Replace the record with *record* (a ``dict`` of at most 64 KiB as JSON)."""
        write_record(self._app_name, record)

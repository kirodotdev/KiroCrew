"""An installed app's owner-only ceiling files: which one core may serve, its read and its write.

An app declares its ceiling files in ``app.json`` (``ownerCeilings``, grammar in
:mod:`kiro_crew.apps.owner_ceiling_shape`). Core shows each one on the app's page and
writes it when the owner saves (``apps.owner_ceilings_routes``, owner only). The app reads
the file itself and is given no way to write it.

**Which file core will touch.** A declaration only names a file; core decides whether
that file is one it serves (:func:`serving_refusal`), and refuses every other one, so a
manifest cannot point core's owner-only writer at a file core uses for something else.
The file must:

1. be a single ``.json`` name at the data-home root that starts with the app's own name,
   ``-`` as ``_`` (checked at manifest validation, and again here);
2. belong to a first-party app: a built-in this build ships, or a former built-in with a
   row in the adoption pin table. Core's own records at the data-home root carry names
   any third-party app could also start with (an app called ``aws-service`` and the
   ``aws_service_consent.json`` record), and only a first-party app had core put a file
   of its own there;
3. already be on both halves of core's floor over the agent: the agent's file tools
   refuse it (``security._CREW_SECRET_LEAVES``) and every sandbox masks it or mounts it
   read-only (``sandbox._CREW_HIDDEN_LEAVES`` or ``_CREW_READONLY_LEAVES``). This module
   reads those tables and never changes them: a ceiling the agent could write would
   constrain nothing, and adding a file to the floor is a core decision;
4. not be one the sandbox treats as a credential (``sandbox._CREW_HARDLINK_REFUSED_LEAVES``):
   the owner sees a ceiling's values in plain text.

**Read.** Every read takes the file as it is, without following a link at its name
(``platform_compat.open_file_no_reparse``), as a regular file with one name and under
:data:`MAX_FILE_BYTES`. An absent file is the empty ceiling. Anything else that cannot
be read, a file that is not UTF-8 JSON with an object at its root, and a declared field
whose stored value this page could not have written (:func:`owner_ceiling_shape.stored_values`)
each read as a state that shows no form and refuses a write.

**Write.** One read-modify-write per file under an in-process lock (the gateway is the
only writer, so no lock file an agent could hold): the file is read again, its
``revision`` must equal the one the owner's page was showing (:func:`_revision`: the
file's bytes, or their absence, together with the declaration the page was given, so an
app update that changes the declaration under an open form refuses that form's save too), the declared keys are replaced with the checked values and
every other key is kept as it is, and the result is published through the masked
staging directory (``hidden_leaf_staging.publish_through_auth_store_staging``), so no
temp beside the file ever holds the payload. A state the read refuses refuses the
write, and nothing is written.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kiro_crew.apps import owner_ceiling_shape

logger = logging.getLogger(__name__)

#: The largest ceiling file read. A ceiling is a handful of settings.
MAX_FILE_BYTES = 256 * 1024

STATE_OK = "ok"
STATE_ABSENT = "absent"
STATE_UNREADABLE = "unreadable"
STATE_CORRUPT = "corrupt"
STATE_OUTSIDE_SHAPE = "outside_shape"
STATE_REFUSED = "refused"
#: The states a form may be saved over.
WRITABLE_STATES = frozenset({STATE_OK, STATE_ABSENT})

#: Refusal codes, one per reason a file is not served (:func:`serving_refusal`).
NOT_A_FILE_NAME = "owner_ceiling_file_invalid"
NOT_FIRST_PARTY = "owner_ceiling_app_not_first_party"
NOT_ON_FLOOR = "owner_ceiling_not_fenced"
IS_CREDENTIAL = "owner_ceiling_is_credential"
FLOOR_UNKNOWN = "owner_ceiling_floor_unreadable"


class CeilingWriteRefused(Exception):
    """A write refused before anything was written; ``code`` names why."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class CeilingView:
    """One declared ceiling as the owner's page shows it."""

    declaration: dict[str, Any]
    state: str
    values: dict[str, Any] = field(default_factory=dict)
    revision: str = ""
    error: str = ""
    #: The declared top-level key an ``outside_shape`` file fails on.
    error_field: str = ""

    def to_dict(self) -> dict[str, Any]:
        body: dict[str, Any] = {**self.declaration, "state": self.state, "revision": self.revision}
        if self.state in WRITABLE_STATES:
            body["values"] = self.values
        elif self.state != STATE_REFUSED:
            # Only the owner reads this, and fixing the file by hand is the only way on.
            body["path"] = str(ceiling_path(self.declaration["file"]))
        if self.error:
            body["error"] = self.error
        if self.error_field:
            body["errorField"] = self.error_field
        return body


def _is_first_party(app_name: str) -> bool:
    """Whether *app_name* is a built-in this build ships or a pinned former built-in."""
    from kiro_crew.apps.builtin_adoption_pins import adoption_pin  # noqa: PLC0415
    from kiro_crew.apps.execution import shipped_builtin_app_root  # noqa: PLC0415

    return shipped_builtin_app_root(app_name) is not None or adoption_pin(app_name) is not None


def serving_refusal(app_name: str, file: str) -> str:
    """Why core will not serve *file* as *app_name*'s ceiling, or ``""`` when it will.

    Fails closed: a table that cannot be read refuses (:data:`FLOOR_UNKNOWN`).
    """
    if not owner_ceiling_shape.is_ceiling_file_name(file, app_name):
        return NOT_A_FILE_NAME
    try:
        from kiro_crew import sandbox, security  # noqa: PLC0415

        if not _is_first_party(app_name):
            return NOT_FIRST_PARTY
        on_floor = file in security._CREW_SECRET_LEAVES and (
            file in sandbox._CREW_HIDDEN_LEAVES or file in sandbox._CREW_READONLY_LEAVES
        )
        if not on_floor:
            return NOT_ON_FLOOR
        if file in sandbox._CREW_HARDLINK_REFUSED_LEAVES:
            return IS_CREDENTIAL
    except Exception:  # noqa: BLE001 - an unknown answer is a refusal
        logger.warning("could not tell whether an app's ceiling file is served", exc_info=True)
        return FLOOR_UNKNOWN
    return ""


def ceiling_path(file: str) -> Path:
    """The ceiling *file* in the data home (``KIROCREW_HOME`` honoured)."""
    from kiro_crew.config.paths import config_dir  # noqa: PLC0415

    return config_dir() / file


def _read_bytes(path: Path) -> bytes | None:
    """The file's bytes, ``None`` when absent; raises ``OSError`` for anything unreadable."""
    from kiro_crew import platform_compat  # noqa: PLC0415
    from kiro_crew.bounded_read import bounded_read_fd  # noqa: PLC0415

    try:
        # Non-blocking, so a FIFO planted at the name is refused by the type check below
        # instead of holding the open, and the file lock with it, until a writer comes.
        fd = platform_compat.open_file_no_reparse(path, nonblocking=True)
    except FileNotFoundError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise OSError(f"{path.name} is not a regular file with one name")
        data = bounded_read_fd(fd, MAX_FILE_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_FILE_BYTES:
        raise OSError(f"{path.name} is larger than {MAX_FILE_BYTES} bytes")
    return data


def _revision(declaration: dict[str, Any], data: bytes | None) -> str:
    """What a save must name: the file's bytes (or their absence) and the declaration.

    A save replaces every declared key, so it is only right against the fields the page
    showed; with the bytes alone, a form opened before an app update that declares one
    more field would save without it and delete that field's stored value.
    """
    shape = json.dumps(declaration, sort_keys=True, separators=(",", ":")).encode("utf-8")
    body = b"absent" if data is None else b"file:" + data
    return hashlib.sha256(shape + b"\0" + body).hexdigest()


def _read_document(path: Path) -> tuple[str, dict[str, Any], bytes | None, str]:
    """``(state, document, bytes, error)`` for the file at *path* (bytes ``None`` when absent)."""
    try:
        data = _read_bytes(path)
    except OSError as exc:
        return STATE_UNREADABLE, {}, None, str(exc) or type(exc).__name__
    if data is None:
        return STATE_ABSENT, {}, None, ""
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return STATE_CORRUPT, {}, data, f"not UTF-8 JSON: {exc}"
    if not isinstance(document, dict):
        return STATE_CORRUPT, {}, data, "the file's root is not a JSON object"
    return STATE_OK, document, data, ""


def read_ceiling(app_name: str, declaration: dict[str, Any]) -> CeilingView:
    """The declared ceiling's view: its state and, when readable, its declared values."""
    refusal = serving_refusal(app_name, declaration.get("file", ""))
    if refusal:
        return CeilingView(declaration, STATE_REFUSED, error=refusal)
    view, _document = _read_view(declaration)
    return view


def _read_view(declaration: dict[str, Any]) -> tuple[CeilingView, dict[str, Any]]:
    state, document, data, error = _read_document(ceiling_path(declaration["file"]))
    revision = "" if state == STATE_UNREADABLE else _revision(declaration, data)
    if state != STATE_OK:
        return CeilingView(declaration, state, revision=revision, error=error), {}
    try:
        values = owner_ceiling_shape.stored_values(declaration["fields"], document)
    except owner_ceiling_shape.ValuesRefused as exc:
        view = CeilingView(
            declaration, STATE_OUTSIDE_SHAPE, revision=revision, error=str(exc), error_field=exc.key
        )
        return view, {}
    return CeilingView(declaration, STATE_OK, values=values, revision=revision), document


#: One lock per ceiling file, so two saves of one file never interleave.
_LOCKS_GUARD = threading.Lock()
_FILE_LOCKS: dict[str, threading.Lock] = {}  # process-cache-ok: unheld locks, no state


def _file_lock(file: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _FILE_LOCKS.setdefault(file, threading.Lock())


def write_ceiling(
    app_name: str,
    declaration: dict[str, Any],
    values: Any,
    revision: Any,
    *,
    before_publish: Callable[[list[str]], None],
) -> CeilingView:
    """Replace the declared fields of the ceiling with *values*; the new view.

    Raises :class:`CeilingWriteRefused` (nothing written) for a file core does not serve,
    values that do not fit the declaration, a file in a state the page cannot save over,
    a *revision* that is not the current one (:func:`_revision`), and a result over
    :data:`MAX_FILE_BYTES` (which the next read would refuse); ``OSError`` when the
    publish fails. *before_publish* is called with the declared keys the write replaces, under the
    lock and after every check: the route's fail-closed audit row, so a raise there
    writes nothing.
    """
    file = declaration["file"]
    refusal = serving_refusal(app_name, file)
    if refusal:
        raise CeilingWriteRefused(refusal, f"core does not serve {file} for this app")
    if not isinstance(revision, str):
        raise CeilingWriteRefused("owner_ceiling_invalid", "revision must be a string")
    try:
        checked = owner_ceiling_shape.check_values(declaration["fields"], values)
    except owner_ceiling_shape.ValuesRefused as exc:
        raise CeilingWriteRefused("owner_ceiling_invalid", str(exc)) from exc
    from kiro_crew.hidden_leaf_staging import publish_through_auth_store_staging  # noqa: PLC0415

    with _file_lock(file):
        view, document = _read_view(declaration)
        if view.state not in WRITABLE_STATES:
            raise CeilingWriteRefused(
                f"owner_ceiling_{view.state}", view.error or f"the file is {view.state}"
            )
        if view.revision != revision:
            raise CeilingWriteRefused(
                "owner_ceiling_changed",
                "the file or its declaration changed since the page read it",
            )
        declared = {f["key"] for f in declaration["fields"]}
        kept = {k: v for k, v in document.items() if k not in declared}
        payload = json.dumps({**kept, **checked}, indent=2, sort_keys=True)
        if len(payload.encode("utf-8")) > MAX_FILE_BYTES:
            # The read refuses a file over the cap, so publishing one would leave a
            # ceiling nobody can edit here again.
            raise CeilingWriteRefused(
                "owner_ceiling_too_large", f"the saved file would be over {MAX_FILE_BYTES} bytes"
            )
        before_publish(sorted(declared))
        publish_through_auth_store_staging(ceiling_path(file), payload)
        written, _document = _read_view(declaration)
    return written


__all__ = [
    "MAX_FILE_BYTES",
    "CeilingView",
    "CeilingWriteRefused",
    "ceiling_path",
    "read_ceiling",
    "serving_refusal",
    "write_ceiling",
]

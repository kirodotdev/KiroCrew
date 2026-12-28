"""The file diff engine: both sides to text, redacted for the audience, diffed by git.

One request names a file, a base and a view. A worker thread (never the event
loop) stages both sides (``sides``), turns each into the view's text
(``formats.normalize_to_file``), runs the credential pass over each WHOLE text
when the audience needs one (``redact_stream``; none at all for the dashboard
owner with their redaction switch OFF), and runs
``git diff --no-index --histogram -U3`` over the two texts with the hardened
argv and env. The patch and both texts are indexed (``index``) and stored as one
cache entry (``cache``) keyed by :func:`content_key`, so pages are served by
seeking, without recomputing.

Each computation has a deadline of :data:`DEADLINE_BASE_SECS` plus
:data:`DEADLINE_PER_MB_SECS` per MiB of the larger side
(:data:`DEADLINE_PER_MB_REDACTED_SECS` when its sides go through a credential
pass, :data:`DEADLINE_PER_MB_RAW_BYTES_SECS` when that pass reads raw bytes and
that allowance stays under the cap), at most :data:`DEADLINE_MAX_SECS`. Requests
for the same file, base, view, audience and file state share one running job
(:func:`submit`), which keeps running after the request that started it gives
up waiting. Only once no request has asked for it in :data:`_ABANDONED_SECS`
while another job waits for a worker does it stop, at its next scan step.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import dataclasses
import hashlib
import json
import logging
import os
import stat
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.dashboard.file_diff import (
    cache,
    disposition,
    fingerprint,
    formats,
    formats_stream,
    index,
    media_mime,
    pair_budget,
    redact_stream,
    safe_open,
    wide_text,
)
from kiro_crew.dashboard.file_diff.sides import (
    GIT_HARDENED,
    DiffRefusal,
    Side,
    git_env,
    honours_file_mode,
    path_is_ignored,
    remaining,
    repo_of,
    resolve_ref,
    run_git,
    sources_differ,
    stage_git,
    stage_snapshot,
    stage_working,
    worktree_matches_base,
)
from kiro_crew.git_output import git_output_args
from kiro_crew.security.text_redaction import _CRED_CLASS

logger = logging.getLogger(__name__)

#: Bumped when anything the engine or a normalizer writes changes shape, so old
#: entries miss. "4": pages follow the diff's one drawing policy (``meta.json``
#: ``escapes``), so an id of the earlier page format is never rebuilt into this
#: one. "5": a workbook's ``cells`` view dates serial 60 as 1900-02-29, so a Cells
#: diff cached before is computed again. "6": a notebook's ``cells`` view lists
#: markdown attachments and ends every text with a newline, and a ``listing``
#: keeps same-name entries in archive order. "7": a ``listing`` hashes an old
#: GNU sparse tar member instead of writing ``-``. "8": the clean-checkout probe,
#: JSON numbers, the SVG sniff, archive path keys and staged-byte limits change.
#: "9": marked UTF-16/UTF-32 text is decoded in the text view.
ENGINE_VERSION = "9"
DEADLINE_BASE_SECS = 10.0
DEADLINE_PER_MB_SECS = 1.0
#: The same, for a request whose sides go through a credential pass. The pass and
#: the wide-text check read every byte of both sides: about 2.4 s per MiB of the
#: larger side on the host that sized this, against about 0.1 s without a pass.
DEADLINE_PER_MB_REDACTED_SECS = 5.0
#: The same, for a pass over the sides' raw bytes (a ``hex`` dump, ``media``).
#: Each side is read in every wide reading it may hold: with a dump's byte pass,
#: its UTF-8 read-back and the dump's text pass that is 46 to 49 s per MiB of the
#: larger side for two sides of a shared library, and 22 s for two sides of an
#: image, on the host that sized this.
DEADLINE_PER_MB_RAW_BYTES_SECS = 75.0
DEADLINE_MAX_SECS = 600.0
#: How long a finished job answers a repeat request before a new one recomputes.
FINISHED_JOB_TTL_SECS = 30.0
#: Views that render a side's bytes rather than its text: the credential pass
#: runs on the bytes before they are rendered.
_BYTE_VIEWS = frozenset({"hex"})
#: Bytes of a media side scanned per step for a redacted audience, and the least
#: overlap kept between steps. A step that ends inside a run that could hold a
#: credential carries the whole run into the next step as well (up to one step's
#: size), so a credential longer than the overlap is still seen whole.
_MEDIA_SCAN_CHUNK = 1 << 20
_MEDIA_SCAN_OVERLAP = 8 * 1024
#: What ends a run a scan step carries: whitespace and the printable ASCII that is
#: not a credential character (``security.text_redaction._CRED_CLASS``), as text and
#: as bytes. Everything else continues the run: a credential character, NUL (a
#: credential at UTF-16 or UTF-32 spacing), any other control character and any
#: non-ASCII byte or character, so an invisible character the detectors read past
#: (U+200B, U+00AD) cannot cut a credential at the step edge.
_RUN_BREAK_CHARS: frozenset[str] = frozenset(
    c for c in map(chr, range(0x20, 0x7F)) if c not in _CRED_CLASS
) | frozenset("\t\n\r\x0b\x0c")
_RUN_BREAK_BYTES = frozenset(ord(c) for c in _RUN_BREAK_CHARS)
_WORKERS = 2
#: Jobs waiting for a worker at once; a new one past it takes the place of the
#: waiting job asked for longest ago.
_MAX_WAITING = 4
#: A waiting job no request asked for in this long is dropped before it runs, and a
#: running one stops at its next scan step while another waits. The viewer asks
#: every half second after each answer, and the route holds a request up to 3 s,
#: so a view still open asks well inside it.
_ABANDONED_SECS = 15.0

#: The audience reads every side as written: the owner, with their switch OFF.
REDACTION_NONE = "none"
#: The owner, with their switch OFF, on a composed companion: the companion's own
#: patterns ran, the core credential pass stood down.
REDACTION_OWNER_VIEW = "owner_view"
#: The audience reads every side through the credential pass.
REDACTION_CREDENTIALS = "credentials"
#: The modes from the least redacted to the most: an entry may be served to a
#: request whose own mode is the same or less redacted, never more.
_MODE_RANK = {REDACTION_NONE: 0, REDACTION_OWNER_VIEW: 1, REDACTION_CREDENTIALS: 2}


def redaction_mode(redactor: Callable[[str], str] | None) -> str:
    """The audience mode a file-view *redactor* (``_file_view_redactor``'s verdict) computes for."""
    if redactor is None:
        return REDACTION_NONE
    # The owner-view pass (``handlers/files.py`` ``_owner_view_pass``) marks itself.
    marked = getattr(redactor, "redaction_mode", None)
    return REDACTION_OWNER_VIEW if marked == REDACTION_OWNER_VIEW else REDACTION_CREDENTIALS


def serves(entry_mode: str, request_mode: str) -> bool:
    """Whether an entry computed for *entry_mode* may answer a request needing *request_mode*."""
    return _MODE_RANK[entry_mode] >= _MODE_RANK[request_mode]


#: New in every gateway process. A redacted entry carries it in its key, so no entry
#: a credential pass wrote outlives the process whose rules (its detectors, its
#: composed companion's patterns) wrote it.
_PROCESS_RULES = uuid.uuid4().hex


def rules_token(mode: str) -> str:
    """The rule set a *mode* entry is computed under, or ``""`` for ``none`` (no pass ran).

    This process's :data:`_PROCESS_RULES`, the platform's governance generation
    (moved by every context install, a companion composed or replaced included)
    and the owner's published redaction setting: the same two values
    ``platform.context._scan_verdict`` keys its kept verdicts on. Both are
    process values read under their own lock or as one int, so any thread may
    call this.
    """
    if mode == REDACTION_NONE:
        return ""
    from kiro_crew import redaction_seams
    from kiro_crew.platform.context import governance_generation

    return f"{_PROCESS_RULES}:{governance_generation()}:{redaction_seams.generation()}"


BASE_HEAD = "head"
BASE_INDEX = "index"
BASE_SNAPSHOT = "snapshot"
BASE_REF_PREFIX = "ref:"

_SIDES = ("old", "new")
_META_FILE = "meta.json"
#: Patch bytes one hunks page carries, at most (its first segment always goes).
PAGE_MAX_BYTES = 16 * 1024 * 1024


def deadline_secs(size_bytes: int, redacted: bool = False, raw_bytes: bool = False) -> float:
    """The time one diff may take, given its larger side's size.

    *redacted* says the sides go through a credential pass, which earns the
    larger per-MiB allowance. *raw_bytes* says a pass reads the sides' raw
    bytes, which earns its own while that stays under :data:`DEADLINE_MAX_SECS`:
    past it the diff keeps the allowance it has without, so a pass the cap may
    not cover does not hold a worker for the whole cap.
    """
    mib = size_bytes / 2**20
    raw = DEADLINE_BASE_SECS + DEADLINE_PER_MB_RAW_BYTES_SECS * mib
    if raw_bytes and raw <= DEADLINE_MAX_SECS:
        return raw
    per_mb = DEADLINE_PER_MB_REDACTED_SECS if redacted else DEADLINE_PER_MB_SECS
    return min(DEADLINE_MAX_SECS, DEADLINE_BASE_SECS + per_mb * mib)


def valid_base(base: str) -> bool:
    """Whether *base* is one this engine accepts (the ref itself is checked by git)."""
    if base in (BASE_HEAD, BASE_INDEX, BASE_SNAPSHOT):
        return True
    return base.startswith(BASE_REF_PREFIX) and 0 < len(base) - len(BASE_REF_PREFIX) <= 255


@dataclass(frozen=True)
class DiffRequest:
    """One diff to compute.

    *identity* is what tells two requests for the same file apart: the working
    file's stat, or the recorded change's hash for a ``snapshot`` base. *change*
    is that recorded change. *redactor* is None when the audience reads both
    sides as written. *rules* is :func:`rules_token` for the request's mode, read
    when the request is made unless the caller passes it.
    """

    path: str
    base: str = BASE_HEAD
    view: str = ""
    identity: str = ""
    size_hint: int = 0
    redactor: Callable[[str], str] | None = field(default=None, compare=False)
    change: Mapping[str, Any] | None = field(default=None, compare=False)
    rules: str = ""

    def __post_init__(self) -> None:
        # A ``none`` request ran no pass, so no rule set decides it; a redacted one
        # always names the rules in force, so its keys never match another set's.
        if self.mode == REDACTION_NONE:
            object.__setattr__(self, "rules", "")
        elif not self.rules:
            object.__setattr__(self, "rules", rules_token(self.mode))

    @property
    def mode(self) -> str:
        return redaction_mode(self.redactor)

    def _parts(self) -> list[str]:
        parts = [ENGINE_VERSION, self.path, self.base, self.view, self.mode]
        return [*parts, self.rules] if self.rules else parts

    def job_key(self) -> str:
        parts = [*self._parts(), self.identity]
        return hashlib.sha256(json.dumps(parts).encode("utf-8", "surrogatepass")).hexdigest()

    def slot_key(self) -> str:
        """The job key without *identity*: one file's diff, whatever its stat is now."""
        parts = self._parts()
        return hashlib.sha256(json.dumps(parts).encode("utf-8", "surrogatepass")).hexdigest()


def content_key(
    old: Side,
    new: Side,
    *,
    base: str,
    kind: str,
    view: str,
    mode: str,
    rules: str = "",
    name: str = "",
) -> str:
    """The cache key: what the sides hold, how they are compared, and for whom.

    *rules* (:func:`rules_token`) is part of a redacted entry's key; a ``none``
    entry's key has no rule set in it, so it is kept across restarts. *name* is
    part of a ``media`` entry's key only: ``/blob`` answers with the file's name
    and the type that name gives, so two files holding the same bytes each get
    their own entry.
    """
    base_kind = BASE_REF_PREFIX if base.startswith(BASE_REF_PREFIX) else base
    parts: list[Any] = [
        ENGINE_VERSION,
        [old.exists, old.sha256, old.mode],
        [new.exists, new.sha256, new.mode],
        base_kind,
        kind,
        view,
        mode,
    ]
    if rules:
        parts.append(rules)
    if view == "media":
        parts.append(["name", name])
    if sources_differ(old, new):
        # Equal served bytes, different files: not the entry of an unchanged pair.
        parts.append("sources-differ")
    if new.same_as_base:
        # Other bytes that git finds equal: not the entry of a file that really changed.
        parts.append("same-as-base")
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------- summaries


def _side_json(side: Side, lines: int | None) -> dict[str, Any]:
    # No digest: a hash of the raw bytes is a fingerprint of text the credential pass may
    # have masked, so it stays on the gateway (``same_bytes`` is the one answer it gives).
    out: dict[str, Any] = {"exists": side.exists, "size": side.size}
    if side.mode:
        out["mode"] = side.mode
    if lines is not None:
        out["lines"] = lines
    return out


def _views(kind: str) -> list[str]:
    return list(formats.available_views(kind))  # type: ignore[arg-type]


def refusal_summary(
    exc: DiffRefusal,
    *,
    kind: str = "text",
    view: str = "",
    old: Side | None = None,
    new: Side | None = None,
    diff_id: str = "",
    redactor: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """The summary of a diff that could not be computed.

    ``reason_detail`` can name what the repository holds (a config key a refusal
    quotes, such as a filter driver's name), so it goes through the audience's
    *redactor* like every side the diff serves.
    """
    views = _views(kind)
    empty = Side(exists=False, raw=None, size=0, sha256="")
    out: dict[str, Any] = {
        "diff_id": diff_id,
        "status": "not_git" if exc.reason == "not_git" else "error",
        "reason": exc.reason,
        "kind": kind,
        "view": view or views[0],
        "views": views,
        "redacted": False,
        "redacted_count": 0,
        "old": _side_json(old or empty, None),
        "new": _side_json(new or empty, None),
        "stats": {"additions": 0, "deletions": 0, "hunks": 0},
    }
    if exc.detail:
        out["reason_detail"] = exc.detail if redactor is None else redactor(exc.detail)
    if exc.http_status != 200:
        out["_http_status"] = exc.http_status
    return out


def computing_summary(diff_id: str = "") -> dict[str, Any]:
    """The summary of a diff still being computed: the client polls the same URL again."""
    empty = {"exists": False, "size": 0}
    return {
        "diff_id": diff_id,
        "status": "computing",
        "kind": "text",
        "view": "text",
        "views": ["text"],
        "redacted": False,
        "redacted_count": 0,
        "old": dict(empty),
        "new": dict(empty),
        "stats": {"additions": 0, "deletions": 0, "hunks": 0},
    }


# --------------------------------------------------------------------- computing


def _stage(
    req: DiffRequest,
    staging: Path,
    deadline: float,
    deadline_for: Callable[[int], float] | None = None,
) -> tuple[Side, Side]:
    old_raw, new_raw = staging / "old.raw", staging / "new.raw"
    if req.base == BASE_SNAPSHOT:
        if req.change is None:
            raise DiffRefusal("base_missing", "no_recorded_change")
        return stage_snapshot(req.change, staging, deadline=deadline, deadline_for=deadline_for)
    env = git_env()
    repo = repo_of(req.path, env=env, deadline=deadline)
    if req.base == BASE_HEAD:
        spec = f"HEAD:{repo.rel}"
    elif req.base == BASE_INDEX:
        # The stage is spelled out: ``:<n>:<path>`` would read a file named
        # ``0:x`` as stage 0 of ``x``.
        spec = f":0:{repo.rel}"
    else:
        oid = resolve_ref(req.base[len(BASE_REF_PREFIX) :], repo, env=env, deadline=deadline)
        spec = f"{oid}:{repo.rel}"
    # Staging lives in the cache's disk budget: a side larger than what the budget leaves
    # it is over the cap (``too_large``) and is never copied, so a pair cannot fill the
    # disk before the entry's own budget check in ``compute``.
    budget = cache.budget_bytes()
    old = stage_git(
        spec, repo, old_raw, env=env, deadline=deadline, deadline_for=deadline_for, limit=budget
    )
    if deadline_for is not None:
        deadline = max(deadline, deadline_for(old.size))  # the base's budget holds for the rest
    new = stage_working(
        req.path, new_raw, deadline=deadline, deadline_for=deadline_for, limit=budget - old.size
    )
    if (old.mode or new.mode) and not honours_file_mode(repo, env=env, deadline=deadline):
        # git ignores the executable bit here, so a mode change is no change.
        old, new = dataclasses.replace(old, mode=""), dataclasses.replace(new, mode="")
    if old.exists and new.exists and old.sha256 != new.sha256 and new.raw is not None:
        if worktree_matches_base(old, new.raw, repo, env=env, deadline=deadline):
            new = dataclasses.replace(new, same_as_base=True)
    if not old.exists and new.exists and path_is_ignored(repo, env=env, deadline=deadline):
        new = dataclasses.replace(new, ignored=True)
    return old, new


def _head_bytes(*sides: Side) -> bytes:
    """The first bytes of the first side that holds any: an empty side names no kind."""
    for side in sides:
        if side.raw is not None and side.size > 0:
            with safe_open.open_read(side.raw) as fh:
                return bytes(fh.read(media_mime.HEAD_BYTES))
    return b""


def _refused(text: str, redactor: Callable[[str], str]) -> bool:
    """Whether a view check refuses *text* for the audience *redactor* serves.

    The owner's own view with the switch off keeps only a composed policy's own
    patterns: a check refuses there exactly when that pass would change the
    text. Every other audience gets the delivery gates' unconditional scan.
    """
    if redaction_mode(redactor) == REDACTION_OWNER_VIEW:
        return redactor(text) != text
    from kiro_crew.security.exfil import refuses

    return refuses(text, redactor)


def _core_flagged(window: bytes, redactor: Callable[[str], str]) -> bool:
    """The binary and wide-text detectors, for an audience that needs the core pass."""
    if redaction_mode(redactor) == REDACTION_OWNER_VIEW:
        return False
    from kiro_crew.platform.context import (
        binary_content_is_flagged,
        scan_verdicts_not_kept,
        wide_content_is_flagged,
    )

    # A window is bytes no gate scans again: its verdict would only evict the
    # verdicts the shared cache keeps for other uploads.
    with scan_verdicts_not_kept():
        return binary_content_is_flagged(window) or wide_content_is_flagged(window)


def _wide_flagged(
    window: bytes, block: bytes, scan: wide_text.Scan, redactor: Callable[[str], str]
) -> bool:
    """Whether a scan step holds wide-encoded text the audience of *redactor* must not get.

    *window* is the step with its byte carry, *block* its new bytes, *scan* the
    side's wide readings so far. The delivery gates' detector
    (``wide_content_is_flagged``) lifts each run of ASCII on its own, so a
    credential with a character outside ASCII inside it (an invisible joiner in
    ``Bearer``) is two runs to it and matches nothing. Each wide reading of the
    step, taken with the step before it (``wide_text.Scan``), goes through the
    same check a text side gets, where the pass reads past such a character.
    """
    if redaction_mode(redactor) != REDACTION_OWNER_VIEW:
        from kiro_crew.platform.context import scan_verdicts_not_kept, wide_content_is_flagged

        with scan_verdicts_not_kept():  # as in ``_core_flagged``
            if wide_content_is_flagged(window):
                return True
    return any(_refused(text, redactor) for text in scan.step(block))


def _utf8_left_after_byte_pass(masked: bytes, redactor: Callable[[str], str]) -> bool:
    """Whether a step of the byte pass's output, read as UTF-8, still holds what *redactor* masks.

    The byte pass reads each byte as one Latin-1 character, so a credential
    whose UTF-8 form holds a multi-byte character (an invisible joiner inside a
    key name) reads as other characters there and is not masked. Its output is
    read back as UTF-8, a step at a time, so each side goes through the byte
    pass once: anything still masked would reach the dump.
    """
    if masked.isascii():
        return False  # the two readings are the same characters
    left = masked.decode("utf-8", errors="replace")
    return redactor(left) != left


def _vet_media_side(side: Side, req: DiffRequest, kind: str, deadline: float) -> None:
    """Refuse a raw side ``/blob`` would serve to an audience that needs the credential pass.

    The kind is detected from one side's first bytes, so the other side may be
    text under a media name; and media is a container that can carry a token
    (a PDF's text, image metadata). The side must detect as *kind* itself, and
    no chunk of it may hold what the delivery gates refuse. Chunks overlap
    (:func:`_carry`) so a credential across an edge is seen whole.
    """
    if side.raw is None or side.size == 0 or req.redactor is None:
        return  # an empty side is the empty text: no bytes for /blob to leak
    if formats.detect_kind(req.path, _head_bytes(side)) != kind:
        raise DiffRefusal("unsupported", "media_kind_mismatch")
    scan = wide_text.Scan()
    for window, block in _raw_windows(side.raw, deadline):
        text = window.decode("utf-8", errors="replace")
        if (
            _refused(text, req.redactor)
            or _core_flagged(window, req.redactor)
            or _wide_flagged(window, block, scan, req.redactor)
        ):
            raise DiffRefusal("unsupported", "media_credential_detected")


def _carry(window: Any, breaks: frozenset[Any]) -> Any:
    """The end of *window* the next scan step starts with.

    At least :data:`_MEDIA_SCAN_OVERLAP` units, extended back over the run the
    window ends in (every unit not in *breaks*), up to :data:`_MEDIA_SCAN_CHUNK`
    units: a credential that crosses the step edge lies inside one such run, so
    the next step holds it whole however long it is. That holds for the units
    read as characters (UTF-8 text, Latin-1 bytes). Wide text is carried by
    ``wide_text.Scan``: the bytes of one of its invisible characters can be
    bytes that end a run here.
    """
    start = max(0, len(window) - _MEDIA_SCAN_OVERLAP)
    floor = max(0, len(window) - _MEDIA_SCAN_CHUNK)
    while start > floor and window[start - 1] not in breaks:
        start -= 1
    return window[start:]


def _raw_windows(path: Path, deadline: float) -> Iterator[tuple[bytes, bytes]]:
    """The bytes of *path* in steps: each step with its carry, and its new bytes alone.

    The first overlaps the step before it (:func:`_carry` sets the overlap); the
    second is what ``wide_text.Scan`` is fed.
    """
    tail = b""
    with safe_open.open_read(path) as fh:
        while True:
            remaining(deadline)
            _stop_if_abandoned()
            block = fh.read(_MEDIA_SCAN_CHUNK)
            if not block:
                return
            window = tail + block
            yield window, block
            tail = _carry(window, _RUN_BREAK_BYTES)


def _vet_byte_side(side: Side, req: DiffRequest, deadline: float) -> None:
    """Refuse a byte view (``hex``) of a side holding wide-encoded credential text.

    The byte redaction pass reads each byte as one Latin-1 character, so it
    matches a credential written in contiguous ASCII. A UTF-16 or UTF-32 string,
    common inside executables and registry exports, reads as characters split by
    NUL bytes and matches nothing, and its bytes would reach the dump unmasked.
    The delivery gates' wide-text detector finds it; a flagged side is refused
    rather than shown, for every audience that needs the core credential pass.
    A UTF-8 credential the byte pass cannot see is refused after that pass
    instead (:func:`_utf8_left_after_byte_pass`), for every audience with a pass.
    """
    if side.raw is None or side.size == 0 or req.redactor is None:
        return
    scan = wide_text.Scan()
    for window, block in _raw_windows(side.raw, deadline):
        if _wide_flagged(window, block, scan, req.redactor):
            raise DiffRefusal("unsupported", "wide_credential_detected")


#: Views besides ``text`` whose output is the source's own characters read as
#: UTF-8.
_SOURCE_TEXT_VIEWS = frozenset({("csv", "cells"), ("json", "pretty")})


def _copies_source_text(kind: str, view: str) -> bool:
    """Whether *view* writes the source's bytes out as the characters UTF-8 makes of them."""
    return view == "text" or (kind, view) in _SOURCE_TEXT_VIEWS


def _vet_wide_text_side(side: Side, req: DiffRequest, deadline: float) -> None:
    """Refuse a text view of a side holding wide-encoded credential text.

    The kind is detected from one side's first bytes, so the other side can be
    the same file saved as UTF-16 or UTF-32 (a Windows editor's default, later
    saved again as UTF-8). Read as UTF-8 its characters sit between NUL bytes,
    the text pass matches nothing, and the credential would be served under
    ``redacted: true``. Each step of the side is read as the wide text it holds
    (:func:`_wide_flagged`); a flagged side is refused rather than shown, for
    every audience with a pass. A wide side with no credential in it still shows.

    A side the text view will decode with a wide codec is also read as the
    single-byte and UTF-8 text its raw bytes spell: a single-byte writer can
    append an ASCII or UTF-8 credential to a marked wide file, and the wide
    decode would turn it into other code points the text pass cannot match.
    """
    if side.raw is None or side.size == 0 or req.redactor is None:
        return
    head = _head_bytes(side)
    wide = (
        formats_stream.wide_text_encoding(head, final=len(head) < formats_stream.HEAD_BYTES)
        is not None
    )
    scan = wide_text.Scan()
    for window, block in _raw_windows(side.raw, deadline):
        if _wide_flagged(window, block, scan, req.redactor):
            raise DiffRefusal("unsupported", "wide_credential_detected")
        if wide and (
            _refused(window.decode("latin-1"), req.redactor)
            or _refused(window.decode("utf-8", errors="replace"), req.redactor)
        ):
            raise DiffRefusal("unsupported", "wide_credential_detected")


def _vet_pdf_text(side: Side, req: DiffRequest, staging: Path, name: str, deadline: float) -> None:
    """Refuse a PDF side whose decoded text holds a credential, or that cannot be read.

    A PDF's text sits in compressed streams the byte scan cannot read, and the
    viewer renders it whole. The text is extracted by the bounded extractor the
    ``extracted`` view uses; a failed extraction refuses too (fail closed).
    """
    if side.raw is None or side.size == 0 or req.redactor is None:
        return
    out = staging / f"{name}.pdftext"
    try:
        result = formats.normalize_to_file("pdf", "extracted", side.raw, out, deadline=deadline)
        if result.reason == "timeout":
            raise DiffRefusal("timeout")  # the deadline, not the side, stopped the read
        if not result.ok:
            raise DiffRefusal("unsupported", "media_unverified")
        with safe_open.open_read(out, "r", encoding="utf-8", errors="replace") as fh:
            tail = ""
            while True:
                remaining(deadline)
                _stop_if_abandoned()
                block = fh.read(_MEDIA_SCAN_CHUNK)
                if not block:
                    return
                window = tail + block
                if _refused(window, req.redactor):
                    raise DiffRefusal("unsupported", "media_credential_detected")
                tail = _carry(window, _RUN_BREAK_CHARS)
    finally:
        out.unlink(missing_ok=True)


def _status(req: DiffRequest, old: Side, new: Side) -> str:
    if not old.exists and new.exists and req.base in (BASE_HEAD, BASE_INDEX):
        return "untracked"
    same_bytes = old.exists == new.exists and (old.sha256 == new.sha256 or new.same_as_base)
    if same_bytes and not _mode_changed(old, new) and not sources_differ(old, new):
        return "clean"
    return "modified"


def _mode_changed(old: Side, new: Side) -> bool:
    """Whether git would report the file's mode as changed (both modes known, and different)."""
    return bool(old.mode and new.mode and old.mode != new.mode)


#: Text-source views that escape characters the source writes raw: a CSV field's
#: newline becomes ``\\n``. (JSON pretty re-escapes only what the source already
#: wrote escaped, and a raw newline in a JSON string falls back to the text.)
_ESCAPING_TEXT_VIEWS = frozenset({("csv", "cells")})


def _escapes_text(kind: str, view: str) -> bool:
    """Whether *view* of a text *kind* writes the source's characters escaped."""
    return (kind, view) in _ESCAPING_TEXT_VIEWS


def _text_of(
    side: Side,
    staging: Path,
    name: str,
    kind: str,
    view: str,
    deadline: float,
    redactor: Callable[[str], str] | None = None,
    checksum_key: bytes | None = None,
    max_bytes: int | None = None,
) -> Path:
    """*side* normalized to the view's text, at ``<name>.norm``, at most *max_bytes* long.

    A side that does not exist or holds no bytes is the empty text, written
    directly: no format parser reads it (an empty file is no valid notebook,
    workbook, document or archive), so an added or deleted file of any kind
    diffs as all-added or all-removed.
    """
    dst = staging / f"{name}.norm"
    if side.raw is None or side.size == 0:
        safe_open.write_bytes(dst, b"")
        return dst
    result = formats.normalize_to_file(
        kind,  # type: ignore[arg-type]
        view,  # type: ignore[arg-type]
        side.raw,
        dst,
        deadline=deadline,
        cell_redactor=redactor,
        checksum_key=checksum_key,
        max_bytes=max_bytes,
    )
    if not result.ok:
        # A partial text is never diffed, cached or served.
        dst.unlink(missing_ok=True)
        raise DiffRefusal(result.reason or "unsupported")
    remaining(deadline)
    return dst


#: The largest text ``git diff`` compares (xdiff's ``MAX_XDIFF_SIZE``, 1023 MiB): past it
#: git fails the diff, so a side whose text is larger is ``too_large`` before it is run.
GIT_DIFF_MAX_BYTES = 1023 * 1024 * 1024


def _git_diff(staging: Path, deadline: float) -> Path:
    patch = staging / "patch"
    # Discovery stops at the cache: no repository around the data home is read.
    env = {**git_env(), "GIT_CEILING_DIRECTORIES": str(staging.parent)}
    with safe_open.open_write(patch) as fh:
        r = run_git(
            [
                # Pinned so no system git config changes the patch the index parses.
                *git_output_args(),
                "diff",
                "--no-index",
                "--histogram",
                "-U3",
                "--text",
                "--no-textconv",
                "--no-ext-diff",
                "--",
                "old.txt",
                "new.txt",
            ],
            cwd=str(staging),
            env=env,
            deadline=deadline,
            stdout=fh,
            stderr=subprocess.DEVNULL,
        )
    # --no-index answers 1 for "differs".
    if r.returncode not in (0, 1):
        raise DiffRefusal("unreadable", "git_diff_failed")
    return patch


def _small(staging: Path) -> dict[str, str] | None:
    old_txt, new_txt = staging / "old.txt", staging / "new.txt"
    if pair_budget.bytes_over_budget(old_txt.stat().st_size + new_txt.stat().st_size):
        return None
    try:
        with safe_open.open_read(old_txt) as fh:
            original = bytes(fh.read()).decode("utf-8")
        with safe_open.open_read(new_txt) as fh:
            current = bytes(fh.read()).decode("utf-8")
    except UnicodeDecodeError:
        # A side holds bytes that are not UTF-8. The viewer diffs an inline pair
        # itself, from text in which those bytes all read alike; the paged hunks
        # come from git, which compared the bytes.
        return None
    if not pair_budget.within_pair_budget(original, current):
        return None
    return {"original": original, "current": current}


def _compute_into(
    req: DiffRequest, staging: Path, job: Job, started: float
) -> tuple[dict[str, Any], str | None]:
    """The summary, and the diff id to publish *staging* as (None: nothing to keep)."""
    redacted = req.redactor is not None
    deadline = started + deadline_secs(req.size_hint, redacted)

    def deadline_for(size: int) -> float:
        return started + deadline_secs(max(size, req.size_hint), redacted)

    old, new = _stage(req, staging, deadline, deadline_for)
    kind = formats.detect_kind(req.path, _head_bytes(new, old))
    views = _views(kind)
    view = req.view if req.view in views else views[0]
    # Once the raw-bytes allowance would pass the cap, a byte view keeps the plain
    # one, as the larger one would not cover its pass either: a diff that cannot
    # finish in it does not hold a worker five times as long.
    deadline = started + deadline_secs(
        max(old.size, new.size, req.size_hint),
        redacted and view not in _BYTE_VIEWS,
        raw_bytes=redacted and (view in _BYTE_VIEWS or view == "media"),
    )
    diff_id = content_key(
        old,
        new,
        base=req.base,
        kind=kind,
        view=view,
        mode=req.mode,
        rules=req.rules,
        name=os.path.basename(req.path),
    )
    job.diff_id = diff_id
    if new.ignored:
        # git ignores the file and the base has none: git reports no change, and the
        # file is no addition. Nothing is published, so the verdict is never a cached one.
        return _clean_summary(diff_id, kind, view, views, old, new, same_bytes=False), None
    if old.over_cap or new.over_cap:
        return (
            refusal_summary(
                DiffRefusal("too_large"),
                kind=kind,
                view=view,
                old=old,
                new=new,
                diff_id=diff_id,
                redactor=req.redactor,
            ),
            None,
        )
    if not old.exists and not new.exists:
        raise DiffRefusal("unreadable", "not_found", http_status=404)
    hit = cache.entry(diff_id)
    if hit is not None:
        cache.touch(hit)
        try:
            return json.loads(safe_open.read_text(hit / cache.SUMMARY_FILE)), None
        except OSError:
            pass  # evicted since the lookup: a miss, so compute it again
    status = _status(req, old, new)
    line_counts: dict[str, int | None] = {"old": None, "new": None}
    stats = {"additions": 0, "deletions": 0, "hunks": 0}
    small = None
    redacted = False
    redacted_count = 0
    escapes = False
    reading = redact_stream.reading(side.raw for side in (old, new))  # both sides
    if view == "media":
        with reading:
            for name, side in zip(_SIDES, (old, new)):
                if side.raw is None:
                    (staging / f"{name}.raw").unlink(missing_ok=True)
                elif req.redactor is not None:
                    # ``/blob`` serves these bytes as they are: a pass's audience gets clean media.
                    try:
                        _vet_media_side(side, req, kind, deadline)
                        if kind == "pdf":
                            _vet_pdf_text(side, req, staging, name, deadline)
                    except DiffRefusal as exc:
                        if status == "clean":
                            return _clean_summary(diff_id, kind, view, views, old, new, exc), None
                        return (
                            refusal_summary(
                                exc,
                                kind=kind,
                                view=view,
                                old=old,
                                new=new,
                                diff_id=diff_id,
                                redactor=req.redactor,
                            ),
                            None,
                        )
    else:
        try:
            with reading:
                redacted, redacted_count, line_counts = _texts(
                    req, staging, (old, new), kind, view, deadline, fingerprint.diff_key(diff_id)
                )
        except DiffRefusal as exc:
            if status == "clean":
                return _clean_summary(diff_id, kind, view, views, old, new, exc), None
            return (
                refusal_summary(
                    exc,
                    kind=kind,
                    view=view,
                    old=old,
                    new=new,
                    diff_id=diff_id,
                    redactor=req.redactor,
                ),
                None,
            )
        # One drawing policy for every page of this diff: a byte that is not UTF-8
        # on either side escapes the text of every piece alike (``index._shown``).
        escapes = any(
            index.holds_non_utf8(txt)
            for txt in (staging / f"{name}.txt" for name in _SIDES)
            if txt.is_file()
        )
        patch = _git_diff(staging, deadline)
        counts = index.index_patch(patch, staging / "hunks.bin", lambda: remaining(deadline))
        stats = {
            "additions": counts.additions,
            "deletions": counts.deletions,
            "hunks": counts.hunks,
        }
        small = _small(staging)
    summary: dict[str, Any] = {
        "diff_id": diff_id,
        "status": status,
        "kind": kind,
        "view": view,
        "views": views,
        "redacted": redacted,
        # How many credential values the pass replaced: the viewer says
        # credentials are hidden only when this is above zero.
        "redacted_count": redacted_count,
        "same_bytes": old.exists == new.exists and (old.sha256 == new.sha256 or new.same_as_base),
        "old": _side_json(old, line_counts["old"]),
        "new": _side_json(new, line_counts["new"]),
        "stats": stats,
    }
    if small is not None:
        summary["small"] = small
    meta = {
        "mode": req.mode,
        "rules": req.rules,
        "name": os.path.basename(req.path),
        "escapes": escapes,
    }
    safe_open.write_text(staging / _META_FILE, json.dumps(meta))
    safe_open.write_text(staging / cache.SUMMARY_FILE, json.dumps(summary))
    return summary, diff_id


def _clean_summary(
    diff_id: str,
    kind: str,
    view: str,
    views: list[str],
    old: Side,
    new: Side,
    refused: DiffRefusal | None = None,
    *,
    same_bytes: bool = True,
) -> dict[str, Any]:
    """The summary of a pair already known to be unchanged, whose views could not be built.

    The two sides hold the same bytes, so the answer is "no changes" however large they
    are or whatever a view would refuse. Nothing is published with it (no raw media side,
    no text), so the caller returns it with no diff id to keep. *refused* is the refusal
    the view met, kept only for the route's audit (``disposition.REFUSAL_KEY``).
    """
    out: dict[str, Any] = {
        "diff_id": diff_id,
        "status": "clean",
        "kind": kind,
        "view": view,
        "views": views,
        "redacted": False,
        "redacted_count": 0,
        "same_bytes": same_bytes,
        "old": _side_json(old, None),
        "new": _side_json(new, None),
        "stats": {"additions": 0, "deletions": 0, "hunks": 0},
    }
    if refused is not None:
        out[disposition.REFUSAL_KEY] = [refused.reason, refused.detail]
    return out


#: The head every credential placeholder the redactor writes starts with
#: (``[REDACTED: credential]``, ``[REDACTED: encoded credential]``).
_PLACEHOLDER_HEAD = "[REDACTED"


class _CountingRedactor:
    """*redactor*, counting the placeholders its calls add.

    A placeholder already in the text it is given (a capture-time pass, an
    earlier pass of this diff) is not counted again, so ``replaced`` is how many
    values this diff's passes hid. It carries the wrapped redactor's
    ``redaction_mode``, which ``redaction_mode`` reads. Each call is a scan step
    (:func:`_stop_if_abandoned`).
    """

    def __init__(self, redactor: Callable[[str], str]) -> None:
        self._redactor = redactor
        self.redaction_mode = getattr(redactor, "redaction_mode", None)
        self.replaced = 0

    def __call__(self, text: str) -> str:
        _stop_if_abandoned()
        out = self._redactor(text)
        if out is not text and out != text:
            self.replaced += max(0, out.count(_PLACEHOLDER_HEAD) - text.count(_PLACEHOLDER_HEAD))
        return out


def _texts(
    req: DiffRequest,
    staging: Path,
    sides: tuple[Side, Side],
    kind: str,
    view: str,
    deadline: float,
    checksum_key: bytes | None = None,
) -> tuple[bool, int, dict[str, int | None]]:
    """Both sides as indexed ``<name>.txt``; whether a credential pass ran, how many values it hid, and line counts.

    *checksum_key* keys the checksums a redacted audience sees, one key for both sides.

    Each derived writer (``.masked``, ``.pre``, ``.norm``, ``.txt``) may write only the
    bytes the cache budget leaves, stops with ``too_large`` before it passes that, and
    its staged input is removed once it is complete.
    """
    budget = cache.budget_bytes()

    def allowance() -> int:
        left = budget - cache.staged_bytes(staging)
        if left < 0:
            raise DiffRefusal("too_large")
        return left

    def derive(write: Callable[..., None], src: Path, dst: Path) -> Path:
        """*dst* written from *src* within :func:`allowance`; *src* released after."""
        try:
            write(src, dst, req.redactor, deadline=deadline, limit=allowance())
        except redact_stream.RedactionTimeout as exc:
            raise DiffRefusal("timeout") from exc
        except safe_open.WriteCapExceeded as exc:
            raise DiffRefusal("too_large") from exc
        if src.parent == staging:
            src.unlink(missing_ok=True)
        return dst

    counting = _CountingRedactor(req.redactor) if req.redactor is not None else None
    # The vets run the pass over scan windows whose text is never shown: they get the
    # plain redactor, so only the passes that write a side count what they hid.
    vet_req = req
    if counting is not None:
        req = dataclasses.replace(req, redactor=counting)
    redacted = False
    line_counts: dict[str, int | None] = {"old": None, "new": None}

    def check() -> None:
        remaining(deadline)

    for side in sides:
        if view in _BYTE_VIEWS and side.size > formats_stream.HEX_MAX_BYTES:
            # Past the dump's cap the answer is the same whatever the bytes hold,
            # so no credential pass spends the deadline on them first.
            raise DiffRefusal("too_large")
    if _copies_source_text(kind, view):
        # Both sides before either is written: a refusal serves neither.
        for side in sides:
            _vet_wide_text_side(side, vet_req, deadline)
    norms: dict[str, Path] = {}
    for name, side in zip(_SIDES, sides):
        if req.redactor is not None and view in _BYTE_VIEWS and side.raw is not None:
            # A dump of the bytes hides a credential from the text pass that
            # follows, so the bytes are redacted first.
            _vet_byte_side(side, vet_req, deadline)
            masked = derive(redact_stream.redact_bytes_file, side.raw, staging / f"{name}.masked")
            for window, _block in _raw_windows(masked, deadline):
                if _utf8_left_after_byte_pass(window, req.redactor):
                    raise DiffRefusal("unsupported", "wide_credential_detected")
            side = dataclasses.replace(side, raw=masked, size=masked.stat().st_size)
        if req.redactor is not None and _escapes_text(kind, view) and side.raw is not None:
            # This view escapes the text (a newline inside a CSV field becomes
            # ``\\n``), which splits a credential the pass after it would match:
            # the source is redacted first.
            pre = derive(redact_stream.redact_file, side.raw, staging / f"{name}.pre")
            side = dataclasses.replace(side, raw=pre, size=pre.stat().st_size)
        norms[name] = _text_of(
            side, staging, name, kind, view, deadline, req.redactor, checksum_key, allowance()
        )
        for done in (side.raw, staging / f"{name}.raw"):
            if done is not None and done.parent == staging:
                done.unlink(missing_ok=True)  # the normalized text replaces its source
    with redact_stream.reading(norms.values()):  # a view's text can be longer than its source
        for name, norm in norms.items():
            txt = staging / f"{name}.txt"
            if req.redactor is None:
                replace_with_retry(norm, txt)
            else:
                derive(redact_stream.redact_file, norm, txt)
                redacted = True
            if txt.stat().st_size > GIT_DIFF_MAX_BYTES:
                raise DiffRefusal("too_large")  # git's diff refuses it: never a failed diff
            line_counts[name] = index.index_lines(txt, staging / f"{name}.lines.bin", check)
            if kind == "sheet" and view == "cells":
                index.index_sheets(txt, staging / f"{name}.sheets.json", check)
    return redacted, (counting.replaced if counting is not None else 0), line_counts


def compute(req: DiffRequest, job: Job | None = None) -> dict[str, Any]:
    """Compute the diff *req* names, synchronously; its ``FileDiffSummary``.

    A summary carrying ``_http_status`` is a refusal the route answers with that
    status instead of 200. Blocking: callers run it on a worker thread.
    """
    job = job or Job()
    started = time.monotonic()
    staging = cache.new_staging()
    published = False
    try:
        summary, diff_id = _compute_into(req, staging, job, started)
        if diff_id is not None:
            budget = cache.budget_bytes()  # read once: the same limit admits and evicts
            if cache.staged_bytes(staging) > budget:
                # The entry just written is never evicted, so one larger than the whole
                # budget would hold the cache over its limit: it is refused instead.
                raise DiffRefusal("too_large")
            cache.publish_and_fit(staging, diff_id, budget=budget)
            published = True
        return summary
    except DiffRefusal as exc:
        kind = formats.detect_kind(req.path, b"")
        new = None if req.base == BASE_SNAPSHOT else _working_file_side(req.path)
        return refusal_summary(
            exc, kind=kind, view=req.view, new=new, diff_id=job.diff_id, redactor=req.redactor
        )
    finally:
        if not published:
            cache.discard(staging)


def _working_file_side(path: str) -> Side | None:
    """Whether the working file exists, for a refusal raised before either side was staged.

    A refusal such as ``unsafe_repo_driver`` comes before staging, yet the viewer
    still offers to download the current file, so its existence is reported from an
    ``lstat`` that reads no content and follows no link.
    """
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return Side(exists=True, raw=None, size=st.st_size, sha256="")


# --------------------------------------------------------------------- jobs


class Job:
    """One running (or recently finished) computation, shared by identical requests."""

    __slots__ = (
        "asked",
        "delivered",
        "diff_id",
        "finished_at",
        "future",
        "git_base",
        "identity",
        "slot",
    )

    def __init__(self, *, git_base: bool = False, identity: str = "", slot: str = "") -> None:
        self.future: concurrent.futures.Future[dict[str, Any]] = concurrent.futures.Future()
        self.diff_id = ""
        # The working file's identity this job was started for (``DiffRequest.identity``):
        # a later poll that sees another one is not answered with this job's result, once
        # (see ``wait``), and the file's slot key.
        self.identity = identity
        self.slot = slot
        self.finished_at = 0.0
        # A request has answered with the finished result (see ``wait``).
        self.delivered = False
        # The old side is read from git (HEAD, the index or a ref), which can move
        # while the working file's stat, the only identity the job key holds, stays.
        self.git_base = git_base
        # When a request last asked for it (``submit``): a waiting job no request
        # has asked for in ``_ABANDONED_SECS`` is dropped before it runs, and a
        # running one stops while another waits (``_stop_if_abandoned``).
        self.asked = 0.0


#: The job table's clock, one binding a test can freeze.
_monotonic = time.monotonic
_jobs: dict[str, Job] = {}
#: ``DiffRequest.slot_key`` to the job key of that file's newest job.
_slots: dict[str, str] = {}
#: A slot to how many polls in a row were refused a finished job because the file had
#: moved on since it started. After ``_MAX_WITHHELD`` the next poll is answered with a
#: finished job (one state old): a file written for as long as a diff takes would
#: otherwise stay ``computing`` for as long as the writes go on.
_withheld: dict[str, int] = {}
_MAX_WITHHELD = 3
#: Jobs no worker has taken yet, with their job keys and requests (``_drain``).
_waiting: list[tuple[str, Job, DiffRequest]] = []
#: ``_drain`` calls handed to the pool and not started: at least one per waiting
#: job, and never more than ``_MAX_WAITING``.
_drains = 0
_jobs_lock = threading.Lock()
#: The job this worker thread runs (``_run``); unset outside one.
_running = threading.local()
_executor: concurrent.futures.ThreadPoolExecutor | None = None


def _pool() -> concurrent.futures.ThreadPoolExecutor:
    global _executor
    with _jobs_lock:
        if _executor is None:
            _executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=_WORKERS, thread_name_prefix="file-diff"
            )
        return _executor


def _reusable(job: Job, now: float) -> bool:
    if not job.future.done():
        return True
    if now - job.finished_at > FINISHED_JOB_TTL_SECS:
        return False
    result = job.future.result()
    if result.get("status") in ("error", "not_git") or job.git_base:
        # A result that finished between two summary polls is kept for the next
        # poll, which answers with it; once one request has carried it, the next
        # request computes again. A failure, so the viewer's retry is fresh; a
        # git base, because a commit, a stage or a moved ref changes the old side
        # without changing the working file the job key names.
        if job.delivered:
            return False
    # A clean answer needs no cache entry: the viewer reads nothing past it, and one a view
    # refused (``_clean_summary``) is published with none.
    return (
        result.get("status") in ("error", "not_git", "clean")
        or cache.entry(job.diff_id) is not None
    )


def _forget(place: int) -> None:
    """Drop the waiting job at *place* unrun; caller holds ``_jobs_lock``.

    Its future is never set and it leaves the table, so a request still waiting
    on it answers ``computing`` when its wait ends and the next one starts afresh.
    """
    key, job, _req = _waiting.pop(place)
    if _jobs.get(key) is job:
        del _jobs[key]


def _drop_abandoned(now: float) -> None:
    """Forget waiting jobs no request asked for lately; caller holds ``_jobs_lock``.

    A view the reader has closed stops asking, so its job gives up its place
    before it runs instead of holding an open view behind it. A running one gives
    up its worker instead (:func:`_stop_if_abandoned`).
    """
    for place in range(len(_waiting) - 1, -1, -1):
        if now - _waiting[place][1].asked > _ABANDONED_SECS:
            _forget(place)


def _stop_if_abandoned() -> None:
    """Stop the job this worker runs if no request asked for it lately and another waits.

    The running counterpart of :func:`_forget`: it leaves the table first, so a
    viewer that comes back starts afresh, then refuses with ``timeout``, which
    nobody reads.
    """
    job = getattr(_running, "job", None)
    if job is None or not _waiting or _monotonic() - job.asked <= _ABANDONED_SECS:
        return
    with _jobs_lock:
        now = _monotonic()
        _drop_abandoned(now)  # a waiting job nobody asks for either is no reason to stop
        # A request may have asked for this one since.
        if not _waiting or now - job.asked <= _ABANDONED_SECS:
            return
        for key in [k for k, j in _jobs.items() if j is job]:
            del _jobs[key]
    raise DiffRefusal("timeout")


def _drain() -> None:
    """Run the waiting job asked for most recently, the one a reader is looking at."""
    global _drains
    with _jobs_lock:
        _drains -= 1
        _drop_abandoned(_monotonic())
        if not _waiting:
            return
        newest = max(range(len(_waiting)), key=lambda i: _waiting[i][1].asked)
        _key, job, req = _waiting.pop(newest)
    _run(job, req)


def _run(job: Job, req: DiffRequest) -> None:
    _running.job = job
    try:
        result = compute(req, job)
    except Exception:
        logger.exception("file diff failed for %s", req.path)
        result = refusal_summary(DiffRefusal("unreadable", "internal_error"), diff_id=job.diff_id)
    finally:
        _running.job = None
    job.finished_at = _monotonic()
    job.future.set_result(result)


def submit(req: DiffRequest) -> Job:
    """The job computing *req*: a running or fresh one for the same request, else a new one.

    At most ``_MAX_WAITING`` jobs wait for a worker. A waiting job no request has
    asked for in ``_ABANDONED_SECS`` is forgotten (a running one stops while
    another waits), a new job past the limit takes the place of the one asked
    for longest ago, and a free worker takes the job asked for most recently,
    so a view the reader closed never holds an open one.
    Blocking: a kept job's cache entry is checked on disk. Call it off the event loop.
    """
    global _drains
    key, slot = req.job_key(), req.slot_key()
    now = _monotonic()
    pool = _pool()
    with _jobs_lock:
        _drop_abandoned(now)
        for stale in [k for k, j in _jobs.items() if not _reusable(j, now)]:
            del _jobs[stale]
        for gone in [s for s, k in _slots.items() if k not in _jobs]:
            del _slots[gone]
        for gone_slot in [w for w in list(_withheld) if w not in _slots]:
            _withheld.pop(gone_slot, None)
        job = _jobs.get(key)
        if job is not None:
            job.asked = now
            return job
        # A file that keeps changing has a new identity on every poll. Starting a
        # job per poll would queue them without bound, and each poll would wait on
        # its own newest job, so the viewer would see "computing" for as long as
        # the writes go on. Until a request has carried that file's last job's
        # result, a poll joins that job, whatever the file's state is now.
        # A snapshot's identity is its recorded change, which never moves, and two
        # chats' changes to one file are different diffs: it never joins.
        joins = req.base != BASE_SNAPSHOT
        current = _jobs.get(_slots.get(slot, "")) if joins else None
        # A job that has finished for an older state of the file is not joined: its result
        # would be the answer to a file that has been saved since. A running one is joined,
        # so one file never holds more than one running job, and ``wait`` does not hand
        # its result to a poll that sees a newer file.
        if current is not None and not current.delivered:
            kept = (
                not current.future.done()
                or current.identity == req.identity
                or _withheld.get(slot, 0) >= _MAX_WITHHELD
            )
            if not kept:
                _withheld[slot] = _withheld.get(slot, 0) + 1
            else:
                current.asked = now
                return current
        if len(_waiting) >= _MAX_WAITING:
            _forget(min(range(len(_waiting)), key=lambda i: _waiting[i][1].asked))
        job = Job(git_base=joins, identity=req.identity, slot=slot)
        job.asked = now
        _jobs[key] = job
        if joins:
            _slots[slot] = key
        _waiting.append((key, job, req))
        if _drains < len(_waiting):
            _drains += 1
            pool.submit(_drain)
    return job


async def wait(job: Job, timeout: float, *, identity: str | None = None) -> dict[str, Any] | None:
    """*job*'s summary, or None when it is still running after *timeout* seconds.

    Giving up never stops the job: the next request for it finds it running. With
    *identity* (the file state the caller saw), a job started for another one is withheld:
    it ends as unread, so the caller's next poll computes the newer file. After
    ``_MAX_WITHHELD`` such polls in a row the job's result is handed out, so a file that
    keeps changing settles on a result one state old instead of staying ``computing``.
    """
    pending: asyncio.Future[dict[str, Any]] = asyncio.wrap_future(job.future)
    try:
        result: dict[str, Any] = await asyncio.wait_for(asyncio.shield(pending), timeout)
    except asyncio.TimeoutError:
        return None
    # Single dict operations, not under ``_jobs_lock``: this runs on the event loop, and
    # ``submit`` holds that lock across disk checks.
    if identity is not None and identity != job.identity and job.slot:
        held = _withheld.get(job.slot, 0)
        if held < _MAX_WITHHELD:
            _withheld[job.slot] = held + 1
            return None
    _withheld.pop(job.slot, None)
    job.delivered = True
    return result


# --------------------------------------------------------------------- reading


def entry_state(diff_id: str) -> tuple[str, str] | None:
    """The audience mode and :func:`rules_token` the entry was computed under, or None when gone."""
    path = cache.entry(diff_id)
    if path is None:
        return None
    try:
        meta = json.loads(safe_open.read_text(path / _META_FILE))
        mode, rules = meta.get("mode"), meta.get("rules", "")
    except (OSError, ValueError, AttributeError):
        return None
    if mode not in _MODE_RANK or not isinstance(rules, str):
        return None
    return mode, rules


def entry_mode(diff_id: str) -> str | None:
    """The audience mode the entry was computed for, or None when it is gone."""
    state = entry_state(diff_id)
    return None if state is None else state[0]


def current_rules(entry_mode: str, entry_rules: str) -> bool:
    """Whether an entry of *entry_mode* computed under *entry_rules* holds the rules in force.

    A ``none`` entry ran no pass and always does; a redacted one only under the
    :func:`rules_token` it recorded.
    """
    return entry_mode == REDACTION_NONE or entry_rules == rules_token(entry_mode)


def _entry_escapes(path: Path) -> bool | None:
    """The entry's drawing policy (``meta.json`` ``escapes``); None when it names none."""
    try:
        escapes = json.loads(safe_open.read_text(path / _META_FILE)).get("escapes")
    except (OSError, ValueError, AttributeError):
        return None
    return escapes if isinstance(escapes, bool) else None


def read_summary(diff_id: str) -> dict[str, Any] | None:
    path = cache.entry(diff_id)
    if path is None:
        return None
    cache.touch(path)
    try:
        return json.loads(safe_open.read_text(path / cache.SUMMARY_FILE))
    except (OSError, ValueError):
        return None


def _hunk_json(h: index.Hunk, sheets: dict[str, index.SheetHeaders] | None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "index": h.index,
        "old_start": h.old_start,
        "old_lines": h.old_lines,
        "new_start": h.new_start,
        "new_lines": h.new_lines,
        "header": h.header,
        "patch": h.patch,
    }
    if h.line_cut:
        out["line_cut"] = True
        out["line_bytes"] = h.line_bytes
        out["line_next_offset"] = h.line_next_offset
    if sheets is not None:
        # The sheet of the segment's first line: on the new side, or on the old
        # side when the segment only removes.
        side, line = ("new", h.new_start) if h.has_added else ("old", h.old_start)
        out["sheet"] = sheets[side].sheet_at(max(1, line))
    return out


def hunks_page(diff_id: str, start: int, count: int) -> dict[str, Any] | None:
    """``FileDiffHunksPage`` of segments ``start .. start + count - 1``, or None when gone.

    ``total`` counts segments (``index.SEGMENT_MAX_LINES`` lines and
    ``index.SEGMENT_MAX_BYTES`` bytes each at most), and one page carries at most
    :data:`PAGE_MAX_BYTES` of patch text, so it may hold fewer than *count*. A
    ``cells`` diff names each segment's ``sheet`` (None for a CSV).
    """
    path = cache.entry(diff_id)
    if path is None or not (path / "hunks.bin").is_file():
        return None
    cache.touch(path)
    summary = read_summary(diff_id) or {}
    sheets: dict[str, index.SheetHeaders] | None = None
    if summary.get("view") == "cells" and summary.get("kind") in ("csv", "sheet"):
        sheets = {side: index.load_sheets(path / f"{side}.sheets.json") for side in _SIDES}
    try:
        hunks = index.read_hunks(
            path / "patch",
            path / "hunks.bin",
            start,
            count,
            max_bytes=PAGE_MAX_BYTES,
            escape=_entry_escapes(path),
        )
        # Inside the guard too: another computation can evict the entry between
        # the read above and this stat.
        total = index.hunk_count(path / "hunks.bin")
    except OSError:
        return None  # a file of the entry that is gone or not a regular file: expired
    return {"hunks": [_hunk_json(h, sheets) for h in hunks], "total": total}


def lines_page(
    diff_id: str, side: str, start: int, count: int, offset: int | None = None
) -> dict[str, Any] | None:
    """``FileDiffLinesPage`` of one side's lines ``start ..``, or None when gone.

    A page holds at most :data:`PAGE_MAX_BYTES` of line text, so it may hold
    fewer than *count* lines; the client steps by the lines it received. With *offset*
    it holds one part of line *start* (``index.read_line_part``) and its ``next_offset``.
    """
    if side not in _SIDES:
        return None
    path = cache.entry(diff_id)
    if path is None or not (path / f"{side}.lines.bin").is_file():
        return None
    cache.touch(path)
    summary = read_summary(diff_id) or {}
    total = int((summary.get(side) or {}).get("lines") or 0)
    cuts: list[tuple[int, int, int]] = []
    try:
        if offset is not None:
            text, lines_bin = path / f"{side}.txt", path / f"{side}.lines.bin"
            escape = _entry_escapes(path)
            part = index.read_line_part(text, lines_bin, start, offset, escape=escape)
            if part is None:
                return {"start": start, "lines": [], "total_lines": total, "next_offset": None}
            return {
                "start": start,
                "lines": [part.text],
                "total_lines": total,
                "offset": offset,
                "next_offset": part.next_offset,
            }
        lines = index.read_lines(
            path / f"{side}.txt",
            path / f"{side}.lines.bin",
            start,
            count,
            max_bytes=PAGE_MAX_BYTES,
            cuts=cuts,
            escape=_entry_escapes(path),
        )
    except OSError:
        return None  # a file of the entry that is gone or not a regular file: expired
    page: dict[str, Any] = {"start": start, "lines": lines, "total_lines": total}
    if cuts:
        # A line past index.LINE_CUT_BYTES came back cut: say which, and its size.
        page["cut_lines"] = [
            {"line": n, "bytes": size, "next_offset": shown} for n, size, shown in cuts
        ]
    return page


@dataclass(frozen=True)
class MediaSide:
    """One raw side of a ``media`` diff: its file, its name and its own content type."""

    raw: Path
    name: str
    content_type: str = media_mime.OCTET_STREAM


def media_side(diff_id: str, side: str) -> MediaSide | None:
    """The raw bytes of one side of a ``media`` diff, or None."""
    if side not in _SIDES:
        return None
    path = cache.entry(diff_id)
    if path is None:
        return None
    summary = read_summary(diff_id) or {}
    raw = path / f"{side}.raw"
    # Checked without following a link: the route serves the file by this name.
    if summary.get("view") != "media" or not safe_open.check_regular(raw):
        return None
    try:
        name = str(json.loads(safe_open.read_text(path / _META_FILE)).get("name", ""))
    except (OSError, ValueError, AttributeError):
        name = ""
    content_type = media_mime.file_mime(raw, name or side)
    if content_type is None:
        return None  # evicted since the check: expired
    return MediaSide(raw=raw, name=name or side, content_type=content_type)


__all__ = [
    "BASE_HEAD",
    "BASE_INDEX",
    "BASE_REF_PREFIX",
    "BASE_SNAPSHOT",
    "GIT_HARDENED",
    "DiffRefusal",
    "DiffRequest",
    "Job",
    "compute",
    "computing_summary",
    "content_key",
    "deadline_secs",
    "current_rules",
    "entry_mode",
    "entry_state",
    "hunks_page",
    "lines_page",
    "MediaSide",
    "media_side",
    "read_summary",
    "refusal_summary",
    "rules_token",
    "submit",
    "valid_base",
    "wait",
]

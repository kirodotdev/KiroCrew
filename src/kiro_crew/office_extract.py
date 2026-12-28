"""Office parsing that can be stopped, for the dashboard's sheet, preview, deck and search routes.

A 15 KB workbook can hold a parse for many seconds, and the parse runs inside
library calls nothing can interrupt, so a worker thread that starts one is gone
until it ends. The parse therefore runs in a child process
(``kiro_crew.office_extract_child``) that is ended at the caller's deadline, under
the memory and CPU ceilings the PDF extractor's child has (``kiro_crew.pdf_extract``).

The child only parses. The sensitive-path screen and its audit row, the archive
vet of a Word or slide file being previewed or searched, and all redaction stay in
this process: the child has neither the audit log nor the redaction policy.

:func:`extract_text`, :func:`extract_slides` and :func:`extract_blocks` take the
arguments and give the answers of the ``doc_parser`` / ``doc_blocks`` functions they
are named for, a document that cannot be parsed reading as empty. What they add is
:class:`OfficeParseStopped`: a document a CEILING stopped is not an empty one.

Cost: a child is 0.15 to 0.25 s of interpreter start and imports. An
:class:`OfficeExtractor` serves several documents in turn from one child.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import threading
import time
from typing import IO, Any

from kiro_crew import platform_compat
from kiro_crew.bounded_read import bounded_read
from kiro_crew.doc_blocks import LaidText
from kiro_crew.doc_parser import _admit, _vet_archive_inventory, join_slides
from kiro_crew.office_extract_child import MAX_REPLY_BYTES
from kiro_crew.pdf_extract import _KILL_WAIT_SECS, _end_tree, _windows_ceiling
from kiro_crew.sandbox import (
    _EXTRACTOR_MAX_AS_BYTES,
    RLIMIT_PROFILE_EXTRACTOR,
    popen_limited,
    scrub_env,
)

logger = logging.getLogger(__name__)

#: Wall clock for one document when the caller names no deadline. It equals the
#: child's CPU ceiling, so a parse gets the same allowance by either clock.
PARSE_SECS = 60.0
#: Largest document sent to the child: the dashboard's own upload and preview cap.
_MAX_DOCUMENT_BYTES = 50 * 1024 * 1024
#: Share of a search's remaining time its row walk may use, so the rows it has
#: read come back before the deadline ends the child.
_ROWS_SHARE = 0.9


class OfficeParseFailed(Exception):
    """The parser rejected the document."""


class OfficeParseStopped(Exception):
    """A ceiling, not the document's own format, ended the parse.

    ``kind`` is ``timeout``, ``cpu``, ``memory``, ``killed`` (the kernel's OOM
    killer), ``too_large`` (the document or its reply), ``spawn`` or ``unbounded``
    (no child, or no ceiling to put on it), or ``protocol`` (it ended some other way).
    """

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind

    @property
    def out_of_time(self) -> bool:
        return self.kind in ("timeout", "cpu")

    @property
    def parser_broke(self) -> bool:
        """The parser failed, which says nothing about the document."""
        return self.kind in ("spawn", "unbounded", "protocol")


class OfficeExtractor:
    """One child that parses documents in turn, started on first use. Not thread-safe.

    A child that was stopped, broke, or grew large is dropped, and the next
    document gets a new one.
    """

    def __init__(self) -> None:
        self._proc: subprocess.Popen[bytes] | None = None

    def __enter__(self) -> OfficeExtractor:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._drop()

    def run(self, op: str, data: bytes, *, deadline: float, **args: object) -> Any:
        """The child's result for *op* on *data*, or a raise by *deadline* (``time.monotonic``)."""
        if time.monotonic() >= deadline:
            raise OfficeParseStopped("timeout")
        if len(data) > _MAX_DOCUMENT_BYTES:
            raise OfficeParseStopped("too_large")
        proc = self._proc = self._proc or _spawn()
        # Read after the spawn: starting a child spends the caller's time too.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            self._drop()
            raise OfficeParseStopped("timeout")
        lock = threading.Lock()
        state = "running"

        def expire() -> None:
            nonlocal state
            with lock:
                if state == "running":
                    state = "expired"
                    # Ends both pipes, which is what wakes the blocked write or read.
                    _end_tree(proc)

        timer = threading.Timer(min(remaining, threading.TIMEOUT_MAX), expire)
        timer.daemon = True
        timer.start()
        reply = None
        try:
            reply = _exchange(proc, {"op": op, "size": len(data), **args}, data)
        finally:
            timer.cancel()
            with lock:
                expired, state = state == "expired", "done"
            if expired or reply is None or reply.get("reuse") is not True:
                # With no reply the child is ending by itself, and its exit
                # status says why: let it finish before ending it.
                self._drop(grace=_KILL_WAIT_SECS if reply is None else 0.0)
        if expired:
            raise OfficeParseStopped("timeout")
        if reply is None:
            raise OfficeParseStopped(_exit_kind(proc.returncode))
        if "result" in reply:
            return reply["result"]
        if reply.get("error") == "parse":
            raise OfficeParseFailed(str(reply.get("detail")))
        kind = reply.get("error")
        raise OfficeParseStopped(kind if kind in ("memory", "too_large") else "protocol")

    def _drop(self, grace: float = 0.0) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            _end_tree(proc)
            try:
                proc.wait(timeout=_KILL_WAIT_SECS)
            except subprocess.TimeoutExpired:
                logger.warning("office_extract: parser child %d did not end", proc.pid)
        for pipe in (proc.stdin, proc.stdout):
            try:
                if pipe is not None:
                    pipe.close()
            except OSError:
                pass  # the unsent rest of a document, to a child that is gone


def _spawn() -> subprocess.Popen[bytes]:
    # The document is untrusted input to a parser, so the child gets the scrubbed
    # environment. openpyxl imports numpy when it is there, whose BLAS reserves
    # address space per thread, enough on a many-core host to pass the ceiling.
    env = {**scrub_env(), "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
    try:
        proc = popen_limited(
            platform_compat.isolated_python_argv(
                "-P", "-m", "kiro_crew.office_extract_child", f"--max-rss={_EXTRACTOR_MAX_AS_BYTES}"
            ),
            profile=RLIMIT_PROFILE_EXTRACTOR,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            # Windows has no rlimit: its ceiling is a Job object, attached while
            # the child has executed no instruction (0 on POSIX).
            creationflags=platform_compat.CREATE_SUSPENDED,
        )
    except OSError as exc:
        logger.warning("office_extract: cannot start parser child: %s", exc)
        raise OfficeParseStopped("spawn") from exc
    if platform_compat.IS_WINDOWS:
        ceiling = _windows_ceiling(proc)
        if ceiling is not None:
            raise OfficeParseStopped(ceiling)
    return proc


def _exchange(proc: subprocess.Popen[bytes], request: dict, data: bytes) -> dict | None:
    """Send one request and read its reply; ``None`` when the child gave no whole one."""
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(json.dumps(request).encode() + b"\n")
        proc.stdin.write(data)
        proc.stdin.flush()
    except OSError:
        pass  # the child ended early; what it said, if anything, is on stdout
    try:
        line = proc.stdout.readline(MAX_REPLY_BYTES + 2)
        reply = json.loads(line) if line.endswith(b"\n") else None
    except (OSError, ValueError):
        return None
    return reply if isinstance(reply, dict) else None


def _exit_kind(returncode: int | None) -> str:
    if returncode is not None and returncode < 0:
        if -returncode == getattr(signal, "SIGXCPU", None):
            return "cpu"
        if -returncode == getattr(signal, "SIGKILL", None):
            return "killed"
    return "protocol"


def _run(
    op: str, data: bytes, deadline: float | None, office: OfficeExtractor | None, **args: Any
) -> Any:
    if deadline is None:
        deadline = time.monotonic() + PARSE_SECS
    if office is not None:
        return office.run(op, data, deadline=deadline, **args)
    with OfficeExtractor() as one:
        return one.run(op, data, deadline=deadline, **args)


def _document(
    fmt: str, path: str, filename: str, fileobj: IO[bytes] | None, canonical_gate: bool, op: str
) -> bytes | None:
    """The bytes of a *fmt* document this process admits and vets, or ``None``."""
    if _admit(path, "", filename, operation=op, canonical_gate=canonical_gate) != fmt:
        return None
    if fileobj is not None:
        return _vetted_bytes(path, fileobj)
    try:
        with open(path, "rb") as opened:
            return _vetted_bytes(path, opened)
    except OSError as exc:
        logger.warning("Failed to read %s: %s", path, exc)
        return None


def _vetted_bytes(path: str, fileobj: IO[bytes]) -> bytes | None:
    if not _vet_archive_inventory(path, fileobj):
        return None
    fileobj.seek(0)
    return bounded_read(fileobj, _MAX_DOCUMENT_BYTES + 1)


def extract_text(
    path: str,
    filename: str = "",
    max_chars: int | None = None,
    fileobj: IO[bytes] | None = None,
    *,
    canonical_gate: bool = False,
    layout: bool = False,
    deadline: float | None = None,
    office: OfficeExtractor | None = None,
) -> str:
    """:func:`kiro_crew.doc_parser.extract_text` for a .docx or .pptx, parsed in the child."""
    if os.path.splitext(filename or path)[1].lower() == ".pptx":
        found = extract_slides(
            path,
            filename,
            max_chars,
            fileobj,
            canonical_gate=canonical_gate,
            deadline=deadline,
            office=office,
        )
        return join_slides(found)
    data = _document("docx", path, filename, fileobj, canonical_gate, "extract_text")
    if data is None:
        return ""
    try:
        return _unpack(_run("text", data, deadline, office, max_chars=max_chars, layout=layout))
    except OfficeParseFailed as exc:
        logger.warning("Failed to extract text from %s: %s", path, exc)
        return ""


def extract_slides(
    path: str,
    filename: str = "",
    max_chars: int | None = None,
    fileobj: IO[bytes] | None = None,
    *,
    canonical_gate: bool = False,
    deadline: float | None = None,
    office: OfficeExtractor | None = None,
) -> list[tuple[int, str]]:
    """:func:`kiro_crew.doc_parser.extract_slides`, not strict, parsed in the child."""
    data = _document("pptx", path, filename, fileobj, canonical_gate, "extract_slides")
    if data is None:
        return []
    try:
        found = _run("slides", data, deadline, office, max_chars=max_chars)
    except OfficeParseFailed as exc:
        logger.warning("Failed to extract slides from %s: %s", path, exc)
        return []
    return [(number, text) for number, text in found]


def extract_blocks(
    path: str,
    filename: str = "",
    fileobj: IO[bytes] | None = None,
    *,
    layout: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """:func:`kiro_crew.doc_blocks.extract_blocks`, parsed in the child."""
    data = _document("docx", path, filename, fileobj, False, "extract_blocks")
    if data is None:
        return [], False
    try:
        found = _run("blocks", data, None, None, layout=layout)
    except OfficeParseFailed as exc:
        logger.warning("Failed to extract blocks from %s: %s", path, exc)
        return [], False
    return _unpack(found["blocks"]), found["truncated"]


def deck_text(data: bytes, ext: str, *, slide_walk: bool, max_chars: int, deadline: float) -> str:
    """The text the panel would draw from *data*; :class:`OfficeParseFailed` if not read whole."""
    return _run("deck", data, deadline, None, ext=ext, slide_walk=slide_walk, max_chars=max_chars)


def sheet_cells(data: bytes, *, deadline: float | None, **caps: int) -> dict:
    """The raw cells of a workbook (:func:`kiro_crew.office_extract_child.sheet`), NOT redacted."""
    return _run("sheet", data, deadline, None, **caps)


def workbook_rows(
    data: bytes, *, deadline: float, office: OfficeExtractor | None = None, **caps: int
) -> dict:
    """A search's rows of a workbook (:func:`kiro_crew.office_extract_child.rows`), NOT redacted."""
    now = time.monotonic()
    # A clock reading, not a duration: a new child's start-up spends this time too,
    # and ``time.monotonic`` is one clock for every process of the host.
    stop_at = now + min(deadline - now, PARSE_SECS) * _ROWS_SHARE
    return _run("rows", data, deadline, office, stop_at=stop_at, **caps)


def _unpack(value: Any) -> Any:
    """Undo :func:`kiro_crew.office_extract_child._pack`."""
    if isinstance(value, list):
        return [_unpack(item) for item in value]
    if isinstance(value, dict):
        if "$laid" in value:
            text, breaks, removed = value["$laid"]
            return LaidText(text, map(tuple, breaks), map(tuple, removed))
        return {key: _unpack(item) for key, item in value.items()}
    return value

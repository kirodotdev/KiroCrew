"""Kiro steering files API — list / read / create / update / delete.

Steering files are plain markdown documents that Kiro injects into every
session as always-on project or personal conventions.  Two locations are in
play, and they are loaded by two different mechanisms:

* ``~/.kiro/steering/**/*.md`` — **global** (``user`` source).  kiro-cli loads
  these for every session, and the dashboard's own CC-backend injection
  (:func:`kiro_crew.context._load_steering_resources`) adds this directory
  the way kiro-cli inherits it.
* ``<project>/.kiro/steering/**/*.md`` — **workspace** (``workspace`` source).
  kiro-cli loads these because the session subprocess runs with the slot's
  project directory as its cwd; the CC-backend injection anchors the agent
  config's relative ``file://.kiro/steering/**/*.md`` resource at that
  project for the same result.

These endpoints back the Steering tab under Agent Capabilities, surfacing which
steering documents are in effect.

Path handling mirrors the skills browser (``handlers/_shared_skill_roots.py``): traversal,
absolute paths, ``~`` expansion, non-``.md`` suffixes, symlinked intermediate
directories and sensitive locations are all rejected before any read or write.
A LEAF symlink is listed and readable — read-only — when its resolved target
passes the session loader's admission gate against the source's LINK trust
base (:func:`kiro_crew.context.steering_target_admissible`: ``$HOME`` for
``user``, the steering root itself for ``workspace`` — ``_link_trust_base``);
it never resolves for write. A leaf symlink whose target lies OUTSIDE that
base is listed by name only (``readable: False``): kiro-cli still loads it, but
the dashboard never reads or names its target.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import logging
import os
import re
import stat
import string
import threading
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable, Iterator

from aiohttp import web

from kiro_crew import pinned_fs
from kiro_crew.atomic_write import (
    atomic_write,
    open_access_control_source,
    pinned_parent_replace_supported,
)
from kiro_crew.constants import WINDOWS_DEVICE_STEMS
from kiro_crew.context import steering_target_admissible, steering_target_refusal
from kiro_crew.dashboard.chat_folders_paths import _share_as_drive
from kiro_crew.dashboard.handlers.prompts_authoring import _utf8_or_none
from kiro_crew.dashboard.handlers.prompts_paths import _is_path_too_long_error
from kiro_crew.dashboard.handlers.prompts_reading import _code_parser
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.executors import discovery_executor, subprocess_executor
from kiro_crew.frontmatter import STEERING_LOADER, set_frontmatter_fields, split_frontmatter
from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes_nolink
from kiro_crew.platform_compat_links import is_link_or_junction, strip_extended_length_prefix
from kiro_crew.program_resolution import home_collapsed
from kiro_crew.security import is_sensitive_path, is_sensitive_write_path
from kiro_crew.slugs import slug_hash_fallback

from ._shared import (
    _is_restricted_session,
    _read_session_key,
    active_project_dir,
    active_project_state,
    body_not_object_error,
    string_field_error,
)
from .steering_cloud import list_cloud_steering_blocking

logger = logging.getLogger(__name__)

# Hard caps — keep the endpoints bounded regardless of what is on disk.
STEERING_MAX_FILES = 500
# Directory entries the listing walk reads per root, documents or not.
STEERING_MAX_WALK_ENTRIES = 20_000
STEERING_FILE_MAX_BYTES = 256 * 1024

# ``user`` → ~/.kiro/steering, ``workspace`` → <project>/.kiro/steering
STEERING_SOURCES = ("user", "workspace")

# The ``inclusion`` modes the Kiro steering format defines
# (https://kiro.dev/docs/steering/). The tab REPORTS what each document
# declares and lets an author change it; what the harness then DOES with the
# declaration is the harness's own business, documented upstream. Kiro Crew
# does not act on the value.
STEERING_INCLUSION_MODES: tuple[str, ...] = ("always", "fileMatch", "manual", "auto")

# What an absent or unrecognized declaration is reported as — Kiro's documented
# default. ``inclusion_declared`` carries the raw spelling beside it, so a typo
# can be shown as a typo rather than silently normalized away.
STEERING_INCLUSION_DEFAULT = "always"

# Case-insensitive lookup that also canonicalizes the spelling, so ``FileMatch``
# and ``filematch`` both report as the documented ``fileMatch``.
_INCLUSION_CANONICAL = {mode.lower(): mode for mode in STEERING_INCLUSION_MODES}

# Listing metadata is author-supplied free text (a heading, a declared mode, a
# glob).  One cap for all of it, so a pathological single line cannot inflate a
# 500-entry response.
_STEERING_META_MAX_CHARS = 200

# Request field → front-matter key, for the optional mode edit on ``PUT``.
# Ordered so a document gaining both reads the way Kiro's documentation writes
# them. Only these two are writable: the endpoint edits a document's
# DECLARATION, and everything else in its front matter belongs to the author.
# ``name`` and ``description`` are deliberately NOT writable here. They matter —
# they are what the on-demand index shows the model — but an author sets them by
# editing the document, and no caller has ever sent them. Accepting a field
# nothing writes is surface that has to be reasoned about at every review and
# defended at every security pass, for no behavior.
STEERING_WRITABLE_FIELDS: tuple[tuple[str, str], ...] = (
    ("inclusion", "inclusion"),
    ("file_match_pattern", "fileMatchPattern"),
)

# Precondition header: the ``project_key`` the client was listed, echoed back
# on a workspace write so a re-pointed chat slot cannot redirect it. A header
# rather than a body field because DELETE carries no body.
STEERING_PROJECT_HEADER = "X-Steering-Project"

#: Holds an update's ``base_hash`` compare and its write together: two dashboard saves cannot
#: both pass one base. An outside writer takes no lock; its gap is between read and replace.
_STEERING_WRITE_LOCK = threading.Lock()
#: One worker runs every update, so saves waiting on the lock wait in its queue, not on
#: discovery workers the steering reads and the other dashboard listings share.
_write_pool: EnqueueOnlyThreadPoolExecutor | None = None  # process-cache-ok: one thread, no data
_write_pool_lock = threading.Lock()
#: The pool's one build in flight, shared by saves that arrive during it.
_write_pool_build: Future[Any] | None = None  # process-cache-ok: a pool build, no per-test data


def _content_hash(data: bytes) -> str:
    """The edit base for a file holding *data*: a GET hands it out, a PUT presents it."""
    return hashlib.sha256(data).hexdigest()


def _write_executor() -> EnqueueOnlyThreadPoolExecutor:
    """The single-worker pool steering updates run on, built on first use."""
    global _write_pool
    with _write_pool_lock:
        if _write_pool is None:
            _write_pool = EnqueueOnlyThreadPoolExecutor(
                max_workers=1, thread_name_prefix="mc-steering-write"
            )
        return _write_pool


async def _write_pool_off_loop() -> EnqueueOnlyThreadPoolExecutor:
    """The write pool, built on a :func:`subprocess_executor` worker when missing.

    Its constructor starts threads, so the event loop never builds it. Saves that
    arrive during a build share it, as :func:`channel_settings_pool_off_loop` does.
    """
    global _write_pool_build
    while (pool := _write_pool) is None:
        build = _write_pool_build
        if build is None or build.done():
            build = _write_pool_build = subprocess_executor().submit(_write_executor)
        await asyncio.shield(asyncio.wrap_future(build))
    return pool


# ``O_NOFOLLOW`` does not exist on Windows — ``getattr`` keeps the flag optional
# so a write there raises no AttributeError. Where the flag is absent the write
# paths fall back to an lstat/open/fstat identity check (same defense, one extra
# syscall) rather than trusting the kernel to refuse the symlink.
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)

# Whether create/delete can address the leaf relative to a pinned parent
# descriptor. supports_pinned_walk covers the openat capability itself; the extras
# name the other descriptor-relative syscalls these paths issue -- os.unlink for
# delete and for create's rollback, os.stat for the identity check that rollback
# verifies against (pinned_fs.unlink_verified; os.lstat is not a supports_dir_fd
# member even on Linux, the capability belongs to os.stat). Where this is False
# (Windows) the by-name O_EXCL|O_NOFOLLOW create and the by-name unlink are the
# floor, unchanged.
_DIR_FD_SUPPORTED = pinned_fs.supports_pinned_walk() and {os.unlink, os.stat}.issubset(
    os.supports_dir_fd
)

# Filenames are user-visible document names: word chars, dash, dot, space and
# nested folders.  Anything else is rewritten on create, and a segment the
# rewrite leaves with no ASCII letter or digit becomes a stable hash of what was
# typed (see _safe_rel_name).
_NAME_ALLOWED = re.compile(r"[^A-Za-z0-9._/ -]")
#: A segment keeping one of these after the rewrite stays readable; one keeping
#: none falls back to a hash of what was typed (see _hashed_segment).
_ASCII_ALNUM = frozenset(string.ascii_letters + string.digits)
#: Separator of the parts of a steering name (``team/style.md``): the API takes
#: "/" on every OS, and the name is resolved under its root with ``Path`` later.
_STEERING_NAME_SEP = "/"

#: Byte budget for the relative name ``<...>.md`` a create writes, mirroring
#: prompts/skills (``MAX_PROMPT_NAME_BYTES``). ``_safe_rel_name`` screens the
#: character set but imposes no length, so a long name reaches the write and the
#: host refuses the joined path: POSIX caps a single component at 255 bytes, and
#: a Windows host without ``LongPathsEnabled`` caps the whole path at ``MAX_PATH``
#: (260) -- surfaced there as a bare ``FileNotFoundError`` from ``CreateFileW``,
#: an uncoded 500 indistinguishable from a real write failure. Bounding the whole
#: name before the write (nesting ``a/b/c`` blows the limit on short segments
#: too) turns a long NAME into a coded 400 on every host. A name inside the bound
#: can still make a joined path the host refuses -- a deep project folder on a
#: Windows host without long paths -- and :func:`_create_path_too_long` maps that
#: refusal onto the same coded 400 after the write is tried.
MAX_STEERING_NAME_BYTES = 200

#: Module-level so a test can take the Windows by-name branch on any host.
_IS_WINDOWS = os.name == "nt"
#: ``ERROR_PATH_NOT_FOUND``: what ``CreateDirectoryW`` answers for a directory
#: path past ``MAX_PATH`` on a host without long-path support.
_WINERROR_PATH_NOT_FOUND = 3


def _sel():
    """Late-binding sel() — allows monkeypatching at parent package level."""
    import kiro_crew.dashboard.handlers as _pkg  # circular import

    return _pkg.sel()


def _audit_unread(tool_name: str, tool_kind: str, outcome: str, metadata: dict) -> None:
    """SEL-record content a read gate would not hand back.

    A silent fallback is what makes a planted alias invisible: the surface keeps
    answering — an entry with no description, a 404 — so nothing above it can see
    that a read was refused rather than merely empty. SEL is operator-side and
    unreachable through the endpoint, so recording the event here leaves the HTTP
    response no more of an oracle than it already was.

    *outcome* is coarse on purpose, and the coarseness is the gate's rather than
    a choice: ``safe_read_file_bytes_nolink`` judges and reads through ONE
    descriptor and answers a bare ``None`` — a refused inode (hardlinked,
    non-regular, escaped its root, sensitive) and an ordinary read failure are
    indistinguishable there, and re-``stat``-ing the path to tell them apart
    would be another by-name look at the input these reads exist to stop
    trusting. So the audit line records THAT the bytes were withheld, never why.
    Same wrapper as ``prompts._audit_unread``, kept module-local like ``_sel``.

    Best-effort: a listing or a detail view must not fail because an audit write
    did.
    """
    try:
        _sel().log_tool_invocation(
            session_key="",
            agent="api",
            source="dashboard",
            tool_name=tool_name,
            tool_kind=tool_kind,
            outcome=outcome,
            metadata=metadata,
        )
    except Exception:  # noqa: BLE001 — an audit write must not break the response
        logger.debug("Could not audit an unread %s", tool_kind, exc_info=True)


def _redact_meta(text: str) -> str:
    """Redact credentials + exfiltration URLs from listing metadata.

    Metadata (the first-heading description, the display path) is never written
    back to disk, so redacting it is free — it mirrors ``_redact_prompt`` in
    ``handlers/prompts_reading.py``. Editor CONTENT is deliberately NOT redacted: the
    detail response is what the textarea saves back, so a redaction there would
    overwrite the user's own file with ``[REDACTED]`` markers.
    """
    from kiro_crew.security import redact
    out = redact(text)
    return out


def _display_path(path: Path | str) -> str:
    """*path* with the real home at its front written as ``~``, so a response does not show it.

    The home is matched exactly, as given and as resolved through a link, and only
    as the path's leading folders, with any Windows extended-length prefix dropped
    from the path and from the home.
    """
    home = Path.home()
    homes = tuple(strip_extended_length_prefix(str(h)) for h in (home, home.resolve()))
    return home_collapsed(strip_extended_length_prefix(str(path)), homes, fold_case=False)


def steering_roots(project_dir: Path | None = None) -> list[tuple[str, Path]]:
    """Return ``(source, path)`` pairs for the steering locations.

    Unlike the skills roots this does NOT filter on existence: the tab must be
    able to show "no global steering yet" and create the first file, so a
    missing directory is still a valid (empty) root.  Sensitive locations are
    still excluded.
    """
    out: list[tuple[str, Path]] = []
    user_dir = Path.home() / ".kiro" / "steering"
    if not is_sensitive_path(str(user_dir)):
        out.append(("user", user_dir))
    if project_dir:
        ws_dir = Path(project_dir) / ".kiro" / "steering"
        if not is_sensitive_path(str(ws_dir)) and ws_dir != user_dir:
            out.append(("workspace", ws_dir))
    return out


def _first_line(text: str) -> str:
    """Cheap description: the first markdown heading, else the first prose line, outside code.

    A CommonMark parse finds the fenced and indented code, only once a line that may be code
    (a fence, or four columns in) comes first.
    """
    lines = text.splitlines()
    code: list[list[int]] | None = None
    for number, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped == "---":
            continue
        lead = line.expandtabs(4)
        if code is None and (
            len(lead) - len(lead.lstrip(" ")) >= 4 or stripped.startswith(("```", "~~~"))
        ):
            tokens = _code_parser().parse("\n".join(lines))  # one line break per line, as above
            code = [t.map for t in tokens if t.map and t.type in ("code_block", "fence")]
        if code and any(start <= number < end for start, end in code):
            continue
        if stripped.startswith("#"):
            return re.sub(r"^#+\s*", "", stripped).strip()[:_STEERING_META_MAX_CHARS]
        return stripped[:_STEERING_META_MAX_CHARS]
    return ""


def _empty_meta() -> dict[str, str]:
    """Metadata for a document whose head could not be read."""
    return {
        "description": "",
        "inclusion": STEERING_INCLUSION_DEFAULT,
        "inclusion_declared": "",
        "file_match_pattern": "",
    }


def _head_meta(path: Path, within_root: Path, cap: int = 2048) -> dict[str, str]:
    """Listing metadata for one document, from a single bounded head read.

    Returns ``description``, ``inclusion`` (canonical, always one of
    :data:`STEERING_INCLUSION_MODES`), ``inclusion_declared`` (verbatim, ``""``
    when the field is absent, so the tab can report a typo as a typo) and
    ``file_match_pattern``.

    ONE read for all four.  The scan already pays an ``lstat`` + ``resolve`` +
    ``stat`` per entry over as many as :data:`STEERING_MAX_FILES` documents, so
    a second open per field would add a whole pass over the slowest half of
    ``GET /api/steering``.

    The description comes from the document BODY, not from the raw head: reading
    the head would summarize a document opening with front matter as its first
    declaration, showing ``inclusion: manual`` in the Steering tab where the
    author's title belongs.
    """
    # Read through the guarded reader, not ``path.open()``: the scan above rejects
    # a SYMLINK and a sensitive PATH, and a hardlink defeats both — the entry's own
    # path stays innocently inside the steering root while its inode is
    # ``~/.aws/credentials``, whose first line would then be published as this
    # document's description. ``safe_read_file_bytes_nolink`` fstat()s the opened
    # descriptor and refuses ``st_nlink > 1``, so the inode validated is the inode
    # read. ``cap + 1`` so a full slice stays distinguishable from a file exactly
    # ``cap`` bytes long; only ``cap`` is decoded.
    try:
        raw = safe_read_file_bytes_nolink(
            _share_as_drive(str(path)),
            within_root=str(within_root),
            max_bytes=cap + 1,
            allow_truncate=True,
        )
    except (OSError, FileTooLargeError):
        return _empty_meta()
    if raw is None:
        # The entry keeps its slot with no description — byte-identical in the
        # response to a document that has none, so the listing is no oracle for
        # which files the gate protects. The withholding is recorded operator-side
        # instead; see _audit_unread for why the outcome names no cause.
        _audit_unread("api_steering_list", "steering", "error", {"path": str(path)})
        return _empty_meta()
    truncated = len(raw) > cap
    # utf-8-sig drops one leading byte-order mark, which would otherwise hide the
    # column-0 frontmatter fence and list a manual document as always.
    head = raw[:cap].decode("utf-8-sig", errors="replace")
    fields, body = split_frontmatter(head, STEERING_LOADER)
    if not fields and body == head:
        # ``split_frontmatter`` already returns the text AFTER a fence that
        # closed, even one holding no real ``key: value`` fields — a
        # comment-only block. ``body == head`` is what tells the two apart
        # from here: it is unchanged only when no dialect-recognized fence
        # was found at all, so the whole slice IS the body — the behavior
        # this listing had before it understood front matter at all. Treating
        # "no fields" as "no fence" overwrote a correctly split body with the
        # RAW head, which starts with the fence and whatever it holds — a
        # comment-only block's own ``#`` line then reads as the document's
        # first markdown heading, publishing the front matter's comment as
        # the description instead of the title after it.
        #
        # The one exception is a block that runs PAST the head slice: there
        # is no closing fence to find, the "body" is the truncated front
        # matter itself, and describing the document by its first
        # declaration is the bug this function fixes. Both openers: a CRLF
        # document starts ``---\r\n``, and missing that let the raw head
        # through — re-exposing ``inclusion:`` as the description, which is
        # the bug this function exists to fix.
        opens_fence = head.startswith("---\n") or head.startswith("---\r\n")
        body = "" if (truncated and opens_fence) else head
    else:
        # The body starts on the closer's line: ``--- # end of front matter`` keeps the comment.
        body = "".join(body.splitlines(keepends=True)[1:])
    declared = fields.get("inclusion", "").strip()
    return {
        "description": _first_line(body),
        "inclusion": _INCLUSION_CANONICAL.get(declared.lower(), STEERING_INCLUSION_DEFAULT),
        "inclusion_declared": declared[:_STEERING_META_MAX_CHARS],
        "file_match_pattern": (
            fields.get("fileMatchPattern", "").strip()[:_STEERING_META_MAX_CHARS]
        ),
    }


def _sorted_entries(directory: str, limit: int) -> list[os.DirEntry[str]]:
    """At most *limit* entries of *directory* in ``Path`` sort order; none if unreadable."""
    try:
        with os.scandir(directory) as it:
            return sorted(itertools.islice(it, limit), key=lambda e: os.path.normcase(e.name))
    except OSError:
        return []


def _is_real_dir(entry: os.DirEntry[str]) -> bool:
    """Whether the walk may descend *entry*: a directory, and not a link or junction.

    A link swapped in after this answer is still bounded by the walk's entry
    budget, and every listed file passes the listing's own trust-base checks.
    """
    try:
        if not entry.is_dir(follow_symlinks=False):
            return False
    except OSError:
        return False
    return not is_link_or_junction(entry.path)


def _bounded_entries(directory: str, budget: int) -> tuple[list[os.DirEntry[str]], bool]:
    """At most *budget* sorted entries of *directory*, and whether any were left out.

    One entry past the budget is asked for, so a cut is told from an exact fit;
    with no budget left the directory is not read and counts as cut.
    """
    if budget <= 0:
        return [], True
    entries = _sorted_entries(directory, budget + 1)
    return entries[:budget], len(entries) > budget


def _steering_candidates(
    root: Path, done: Callable[[], bool], on_truncated: Callable[[], None]
) -> Iterator[Path]:
    """Lazily yield the ``*.md`` paths under *root*, in ``sorted(rglob)`` order.

    The walk never descends a linked directory (a symlink, or a junction on
    Windows, which ``rglob`` treats as a real directory there): a junction
    pointing back at its own parent made the walk endless, holding a
    discovery-pool worker. A leaf link to a file is still yielded, and so is a
    directory whose own name matches, as ``rglob`` yielded it, for the caller's
    admission checks to refuse. Depth-first over sorted entries, yielding an
    entry before descending it, reproduces ``Path`` ordering. *done* is asked
    before every step, so the walk stops the moment the caller's cap is met,
    and at most :data:`STEERING_MAX_WALK_ENTRIES` entries are kept in all.
    Past that budget no directory is read, the entries already gathered are
    still yielded, and *on_truncated* is called once with a warning logged.
    """
    budget = STEERING_MAX_WALK_ENTRIES
    truncated = False
    pending = [str(root)]
    stack: list[Iterator[os.DirEntry[str]]] = []
    while (pending or stack) and not done():
        if pending:
            entries, cut = _bounded_entries(pending.pop(), budget)
            budget -= len(entries)
            stack.append(iter(entries))
            if cut and not truncated:
                truncated = True
                logger.warning("steering walk stopped at %d entries", STEERING_MAX_WALK_ENTRIES)
                on_truncated()
            continue
        entry = next(stack[-1], None)
        if entry is None:
            stack.pop()
            continue
        if os.path.normcase(entry.name).endswith(".md"):
            yield Path(entry.path)
        if _is_real_dir(entry):
            pending.append(entry.path)


def list_steering_blocking(project_dir: Path | None = None) -> dict[str, Any]:
    """Blocking scan of both steering roots — run on the discovery pool.

    Returns ``{"files": [...], "roots": [...], "project": "<display path>"}``.
    Each file entry: ``{key, name, rel, source, path, size, description,
    inclusion, inclusion_declared, file_match_pattern, linked, editable,
    readable, target}`` where ``key`` is ``"<source>/<rel>"``. ``linked``
    marks a leaf symlink; ``target`` carries its resolved display path
    (``""`` otherwise) and ``editable`` is False exactly for linked entries.
    ``readable`` is False for a link whose target is outside the link trust
    base: it is listed by name only, and its key does not resolve for read.
    A root's ``truncated`` is True when its walk hit ``STEERING_MAX_WALK_ENTRIES``.
    """
    files: list[dict[str, Any]] = []
    roots: list[dict[str, Any]] = []
    for source, root in steering_roots(project_dir):
        exists = root.is_dir()
        root_info: dict[str, Any] = {
            "source": source,
            "path": _redact_meta(_display_path(root)),
            "exists": exists,
            "truncated": False,
        }
        roots.append(root_info)
        if not exists:
            continue
        base = _base_for(source, project_dir)
        if base is None:
            continue
        try:
            base_resolved = base.resolve(strict=True)
        except OSError:
            continue
        if not _contained(root, base_resolved):
            continue
        for entry in _steering_candidates(
            root,
            lambda: len(files) >= STEERING_MAX_FILES,
            lambda: root_info.update(truncated=True),
        ):
            if len(files) >= STEERING_MAX_FILES:
                break
            if entry.name.startswith("."):
                continue
            linked = entry.is_symlink()
            try:
                resolved = entry.resolve(strict=True)
            except (OSError, RuntimeError):
                # RuntimeError is a symlink LOOP (pathlib raises it instead of
                # ELOOP) — reachable because leaf links are resolved at all;
                # one loop.md must hide itself, not 500 the whole listing.
                continue
            # Reject symlinked intermediate directories that escape the trust
            # base (a leaf symlink whose target is still contained is fine).
            if not _contained(entry.parent, base_resolved):
                continue
            if linked:
                # A leaf symlink is listed READ-ONLY when its resolved target
                # passes the same admission gate the session loader applies
                # (regular file, not sensitive, under this source's link
                # trust base — see _link_trust_base: $HOME for `user`, the
                # steering root itself for `workspace`). For `user` these
                # files load into every session, so hiding them made the tab
                # disagree with what the agent actually reads. The key still
                # refuses to resolve for write (see resolve_steering_file),
                # so the entry is not editable.
                link_base = _link_trust_base(source, root, base_resolved)
                refusal = steering_target_refusal(resolved, link_base)
                if refusal is not None:
                    logger.debug("steering document not admitted: reason=%s", refusal)
                    # kiro-cli follows a leaf link wherever it points, so a
                    # target outside the link trust base still loads. List the
                    # name so the tab does not under-report, but never open,
                    # read or name the target: past the path resolution above,
                    # the decision comes from the resolved path string alone,
                    # and the entry carries no target, size or head metadata.
                    # Listing does show that the target exists (a dangling
                    # link stays hidden). A sensitive target stays
                    # hidden, as does anything inside the base that failed the
                    # gate (a directory, a sensitive file).
                    if _target_outside(resolved, link_base) and not is_sensitive_path(
                        str(resolved)
                    ):
                        files.append(_unshown_link_entry(source, root, entry))
                    continue
            elif not resolved.is_file() or is_sensitive_path(str(resolved)):
                continue
            try:
                size = int(entry.stat().st_size)
            except OSError:
                continue
            rel = entry.relative_to(root).as_posix()
            # A linked document's head lives in its target, which can sit
            # outside the steering root — bind that read to the same link
            # trust base the admission gate above just checked it against.
            meta = (
                _head_meta(resolved, _link_trust_base(source, root, base_resolved))
                if linked
                else _head_meta(entry, root)
            )
            files.append({
                "key": f"{source}/{rel}",
                "name": entry.name,
                "rel": rel,
                "source": source,
                "path": _redact_meta(_display_path(entry)),
                "size": size,
                "description": _redact_meta(meta["description"]),
                # ``inclusion`` comes from a closed vocabulary, so it needs no
                # redaction; the two free-text fields beside it do.
                "inclusion": meta["inclusion"],
                "inclusion_declared": _redact_meta(meta["inclusion_declared"]),
                "file_match_pattern": _redact_meta(meta["file_match_pattern"]),
                "linked": linked,
                "editable": not linked,
                "readable": True,
                "target": _redact_meta(_display_path(resolved)) if linked else "",
            })
    return {
        "files": files,
        "roots": roots,
        "project": _redact_meta(_display_path(project_dir)) if project_dir else "",
    }


def _split_key(key: str) -> tuple[str, str] | None:
    """Split ``"<source>/<rel>"`` — rejecting traversal and odd input."""
    if not key or "\\" in key or "\x00" in key:
        return None
    source, _, rel = key.partition("/")
    if source not in STEERING_SOURCES or not rel:
        return None
    if rel.startswith("/") or rel.startswith("~") or ".." in rel.split("/"):
        return None
    # A Windows name cannot hold ':', so a segment with one is a drive
    # ("C:" makes ``root / rel`` leave the root) or a stream name. POSIX
    # file names may hold ':' and keep working.
    if _IS_WINDOWS and ":" in rel:
        return None
    if not rel.endswith(".md"):
        return None
    return source, rel


def _base_for(source: str, project_dir: Path | None) -> Path | None:
    """The trust base a steering root must resolve underneath."""
    if source == "user":
        return Path.home()
    return Path(project_dir) if project_dir else None


def _link_trust_base(source: str, root: Path, base_resolved: Path) -> Path:
    """The base a leaf symlink's resolved TARGET must stay under.

    ``user`` gets ``$HOME`` — the session loader's own anchor, and the parity
    this latitude exists for: those linked targets already load into every
    session. ``workspace`` has no such loader (kiro-cli reads that root
    itself), so a repository-committed link earns no latitude beyond the
    steering root: with the whole project as the base, ``leak.md -> ../../.env``
    would turn the steering GET into a verbatim reader for any file in the
    project.
    """
    return base_resolved if source == "user" else root


def _target_outside(resolved: Path, link_base: Path) -> bool:
    r"""True iff *resolved* lies outside *link_base*, judged from the path alone.

    No ``stat`` of *resolved*: the caller lists such a link without opening
    its target. A link to the base directory itself is not outside it, and an
    unresolvable base answers False, so both stay hidden. Windows' ``\\?\``
    prefix is folded off both sides first, lexically: a resolve racing a swap
    of the target keeps it, and a target inside its base must not be listed as
    unreadable for that spelling alone.
    """
    try:
        base_real = link_base.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    resolved = strip_extended_length_prefix(resolved)
    base_real = strip_extended_length_prefix(base_real)
    return resolved != base_real and not str(resolved).startswith(str(base_real) + os.sep)


def _unshown_link_entry(source: str, root: Path, entry: Path) -> dict[str, Any]:
    """Listing entry for a leaf link whose target is outside its trust base.

    The name is listed so the tab matches what kiro-cli loads, but nothing
    about the target travels: no path, size or head metadata, and
    ``readable`` is False because the read path refuses the key.
    """
    rel = entry.relative_to(root).as_posix()
    meta = _empty_meta()
    return {
        "key": f"{source}/{rel}",
        "name": entry.name,
        "rel": rel,
        "source": source,
        "path": _redact_meta(_display_path(entry)),
        "size": 0,
        "description": meta["description"],
        "inclusion": meta["inclusion"],
        "inclusion_declared": meta["inclusion_declared"],
        "file_match_pattern": meta["file_match_pattern"],
        "linked": True,
        "editable": False,
        "readable": False,
        "target": "",
    }


def _deepest_existing(path: Path) -> Path | None:
    """Walk up until an existing directory is found (bounded by the fs root)."""
    probe = path
    while not probe.exists():
        parent = probe.parent
        if parent == probe:
            return None
        probe = parent
    return probe


def _contained(candidate: Path, base_resolved: Path) -> bool:
    """True iff *candidate* resolves to ``base_resolved`` or below it.

    Resolving the deepest EXISTING ancestor and comparing against the trust
    base is what catches a symlinked intermediate directory (e.g. a
    ``~/.kiro/steering`` symlink pointing at ``/etc``) — comparing against the
    root itself would happily follow such a link.
    """
    probe = _deepest_existing(candidate)
    if probe is None:
        return False
    try:
        probe_resolved = probe.resolve(strict=True)
    except OSError:
        return False
    # Windows' ``\\?\`` prefix folded off both sides first, so one resolve
    # keeping it is not read as an escape. Lexical only.
    probe_resolved = strip_extended_length_prefix(probe_resolved)
    base_resolved = strip_extended_length_prefix(base_resolved)
    return probe_resolved == base_resolved or base_resolved in probe_resolved.parents


def resolve_steering_file(
    key: str,
    project_dir: Path | None,
    *,
    for_write: bool = False,
    follow_links: bool = False,
) -> Path | None:
    """Resolve ``key`` to an absolute steering file path, or None if rejected.

    With ``for_write`` the target need not exist yet (the deepest existing
    ancestor is validated instead) and write-protected locations are rejected
    too.  Without it the target must already be a regular file.

    ``follow_links`` is READ-only latitude: a leaf symlink resolves to its
    target when that target passes the loader's admission gate against this
    source's LINK trust base (regular file, not sensitive, under ``$HOME``
    for ``user`` or the steering root itself for ``workspace`` — see
    ``_link_trust_base``), matching what the listing shows. It is
    deliberately not the default: update and delete resolve with the default
    and must keep refusing a leaf symlink, or PUT would truncate — and DELETE
    unlink — a file that is not a steering document.
    """
    parts = _split_key(key)
    if parts is None:
        return None
    source, rel = parts
    root = next((p for s, p in steering_roots(project_dir) if s == source), None)
    base = _base_for(source, project_dir)
    if root is None or base is None:
        return None
    try:
        base_resolved = base.resolve(strict=True)
    except OSError:
        return None
    target = root / rel
    if is_sensitive_path(str(target)) or (for_write and is_sensitive_write_path(str(target))):
        return None
    if not _contained(target.parent, base_resolved):
        return None
    if for_write:
        return target
    # Reject a symlink at the LEAF outright — not just one escaping the trust
    # base. A link that still resolves inside the base (e.g.
    # ``.kiro/steering/rules.md -> ../../README.md``) would otherwise let PUT
    # truncate, and DELETE unlink, a file that is not a steering document.
    # The read path opts into following it via ``follow_links``, gated on the
    # loader's own admission predicate.
    try:
        if target.is_symlink():
            if not follow_links:
                return None
            resolved = target.resolve(strict=True)
            if not steering_target_admissible(
                resolved, _link_trust_base(source, root, base_resolved)
            ):
                return None
            return resolved
        resolved = target.resolve(strict=True)
    except (OSError, RuntimeError):
        # RuntimeError is pathlib's symlink-loop signal — a loop.md is "not
        # found", the same answer a dangling link gets.
        return None
    if not resolved.is_file() or is_sensitive_path(str(resolved)):
        return None
    if resolved != target and not _contained(resolved, base_resolved):
        return None
    return resolved


def _hashed_segment(clean: str, original: str) -> str:
    """Return *clean*, or a stable hash of *original* when the rewrite erased it.

    A segment written wholly outside :data:`_NAME_ALLOWED` (``编码规范``) rewrites
    to dashes only, so every such name of one length would derive the same file.
    A segment that keeps an ASCII letter or digit, or that the rewrite left
    untouched, stays as it is.
    """
    if clean == original or any(c in _ASCII_ALNUM for c in clean):
        return clean
    return slug_hash_fallback(original, "steering")


def _safe_rel_name(raw: str) -> str:
    """Normalize a user-supplied steering filename to a safe relative path."""
    original = raw.strip()
    clean = _NAME_ALLOWED.sub("-", original)
    # The rewrite is one character for one and never yields "/", so *clean* and
    # *original* share their length and slash positions: slicing and splitting
    # both the same way pairs each written segment with the text it came from.
    start = len(clean) - len(clean.lstrip(_STEERING_NAME_SEP).lstrip())
    end = len(clean.rstrip(_STEERING_NAME_SEP).rstrip())
    clean_segs = clean[start:end].split(_STEERING_NAME_SEP)
    original_segs = original[start:end].split(_STEERING_NAME_SEP)
    pairs = [(seg, orig) for seg, orig in zip(clean_segs, original_segs) if seg not in ("", ".", "..")]
    if not pairs:
        return ""
    segments = [_hashed_segment(seg, orig) for seg, orig in pairs[:-1]]
    # The last segment is judged by its stem, so ``编码规范`` and ``编码规范.md``
    # name the same file; its ``.md`` is always written back.
    last, last_orig = pairs[-1]
    if last.endswith(".md"):
        last, last_orig = last[:-3], last_orig[:-3]
    segments.append(f"{_hashed_segment(last, last_orig) if last else ''}.md")
    return _STEERING_NAME_SEP.join(segments)


def _blocked(request: web.Request, operation: str) -> web.Response | None:
    """Restricted (incognito/guest) sessions may read steering but not write it."""
    if _is_restricted_session(request.app["state"], request):
        _sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation=operation,
            outcome="denied",
            source="dashboard",
            resources="restricted_session_block",
        )
        return web.json_response(
            {
                "error": "restricted session cannot modify steering files",
                "code": "restricted_session",
            },
            status=403,
        )
    return None


def _too_large(err: str) -> web.Response:
    """The 413 for a file past the cap, from a ``"toolarge:<size>"`` token: a read and a based save."""
    size = err.split(":", 1)[1]
    return web.json_response(
        {
            "error": f"file too large ({size} bytes; cap {STEERING_FILE_MAX_BYTES})",
            "code": "file_too_large",
        },
        status=413,
    )


def _not_found() -> web.Response:
    """The one 404 every steering verb answers.

    A key that never resolved and a read the descriptor gate withheld share
    this body on purpose, so the reply is no oracle for which files the gate
    protects. One helper keeps the two from drifting apart.
    """
    return web.json_response({"error": "not found", "code": "steering_not_found"}, status=404)


# ── Blocking filesystem transactions (run on the discovery pool) ──
#
# Each of these is ONE complete transaction — stat + open + write, or the
# identity check + truncate + write — so the whole thing lands off the event
# loop. A project on a slow or network filesystem must never stall the loop
# (and with it every chat and the heartbeat) for the duration of a write.
# They return a short error token; the handlers map tokens to HTTP status.


def _resolve_and_read_blocking(
    key: str, project_dir: Path | None
) -> tuple[str, str, str | None, str]:
    """Resolve *key* and read it — one transaction, entirely off the event loop.

    Returns ``(content, display_path, error token or None, hash of the bytes read)``.

    The read goes through ``hooks.safe_read_file_bytes_nolink()`` with
    ``within_root`` set to the steering root, which is what binds the bytes to
    the authorized location: the helper opens with ``O_NOFOLLOW``, ``fstat``s
    the descriptor (rejecting hardlinks and non-regular files), and then
    verifies the OPENED descriptor's real path resolves inside that root and is
    not sensitive. ``O_NOFOLLOW`` alone only guards the final path component,
    so without ``within_root`` an ancestor directory swapped for a symlink
    between resolution and open could still escape the tree.

    A LINKED entry (leaf symlink the listing admitted read-only) resolves to
    its target, which can sit outside the steering root — that read is bound
    to the source's LINK trust base instead (``$HOME`` for ``user``, the
    steering root itself for ``workspace`` — ``_link_trust_base``), the same
    anchor ``steering_target_admissible`` admits the target against. The
    descriptor checks still apply to the inode actually opened, so a link
    retargeted after resolution can reach nothing outside the base the
    listing admitted from.

    The ``lstat`` below only supplies the size for the 413 message; the file
    can still grow past the cap before the descriptor read, in which case the
    helper raises ``FileTooLargeError`` — caught here so that race yields 413
    rather than a 500.
    """
    target = resolve_steering_file(key, project_dir, follow_links=True)
    if target is None:
        return "", "", "notfound", ""
    display = _redact_meta(_display_path(target))
    parts = _split_key(key)
    root = (
        next((p for s, p in steering_roots(project_dir) if s == parts[0]), None) if parts else None
    )
    if root is None or parts is None:
        return "", display, "notfound", ""
    # The nominal path and the resolved one disagree exactly when the leaf is a
    # link — recheck the leaf itself rather than comparing paths, since an
    # ordinary file can also resolve elsewhere through allowed ancestor links.
    try:
        linked = (root / parts[1]).is_symlink()
    except OSError:
        linked = False
    base = _base_for(parts[0], project_dir)
    if base is None:
        return "", display, "notfound", ""
    within_root = _link_trust_base(parts[0], root, base) if linked else root
    try:
        pre = target.lstat()
    except OSError:
        return "", display, "notfound", ""
    if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
        return "", display, "notfound", ""
    if pre.st_size > STEERING_FILE_MAX_BYTES:
        return "", display, f"toolarge:{pre.st_size}", ""
    try:
        data = safe_read_file_bytes_nolink(
            _share_as_drive(str(target)),
            within_root=str(within_root),
            max_bytes=STEERING_FILE_MAX_BYTES,
        )
    except FileTooLargeError:
        # Grew past the cap between the lstat and the descriptor read.
        return "", display, f"toolarge:>{STEERING_FILE_MAX_BYTES}", ""
    if data is None:
        return "", display, "readfailed", ""
    # utf-8-sig: the editor gets the text without a leading byte-order mark, so a
    # mode edit finds the column-0 fence and a save writes the file without it.
    return data.decode("utf-8-sig", errors="replace"), display, None, _content_hash(data)


def _create_path_too_long(exc: OSError) -> bool:
    """True when a create's *exc* is the host refusing the joined path for its length.

    The shared :func:`_is_path_too_long_error` covers ``ENAMETOOLONG`` and the
    Windows codes that name the length. On Windows the by-name create also sees a
    too-long path as a plain ``FileNotFoundError``: ``os.open`` is the CRT
    ``_wopen``, which sets no ``winerror``, and ``mkdir`` answers
    ``ERROR_PATH_NOT_FOUND``. ``Path.mkdir(parents=True)`` has already made every
    parent it could, and ``os.open`` runs after that mkdir, so when the failing
    path's parent is a directory a missing parent is not the cause and the length
    is. Any other code keeps the generic ``writefailed`` answer.
    """
    if _is_path_too_long_error(exc):
        return True
    if not _IS_WINDOWS or not isinstance(exc, FileNotFoundError):
        return False
    if getattr(exc, "winerror", None) not in (None, _WINERROR_PATH_NOT_FOUND):
        return False
    if not exc.filename:
        return False
    try:
        return Path(os.fsdecode(exc.filename)).parent.is_dir()
    except (OSError, TypeError, ValueError):
        return False


def _create_file_blocking(target: Path, content: str) -> tuple[str | None, str]:
    """Create *target* with *content*; return ``(error token or None, display path)``."""
    display = _redact_meta(_display_path(target))
    if not _DIR_FD_SUPPORTED:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # O_EXCL — never clobber a file that appeared between the check and
            # the write, and never follow a symlink planted at the target path
            # (O_EXCL already refuses an existing symlink, so this is safe where
            # O_NOFOLLOW is unavailable).
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW, 0o600)
            # newline="": steering documents round-trip through the editor, and
            # Windows newline translation on every save would accumulate carriage
            # returns (CRLF -> CR CR LF -> ...). Write exactly what was sent.
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    return "invalid_name", display
                f.write(content)
        except FileExistsError:
            return "exists", display
        except OSError as exc:
            if _create_path_too_long(exc):
                return "pathtoolong", display
            logger.warning("steering create failed: %s", type(exc).__name__)
            return "writefailed", display
        return None, display

    # Ensure the tree by name first (the same contract prompts uses: callers
    # create their own tree roots), then create only the leaf relative to a
    # descriptor pinning the parent chain, so a directory swapped for a link
    # after resolution cannot redirect the create.
    #
    # open_dir_pinned here, NOT pin_parent as the update and delete paths use.
    # Those two are handed the RESOLVED leaf, so pin_parent can walk the chain
    # resolution already canonicalized. Create is handed ``root / rel`` with
    # ``for_write`` True -- the target need not exist yet and only the deepest
    # EXISTING ancestor was resolved, for containment -- so there is no canonical
    # chain to be faithful to and open_dir_pinned's own realpath is the first
    # resolution rather than a second one. pin_parent on this path would also
    # refuse the symlinked ancestors ``_contained`` deliberately allows above the
    # trust base (a symlinked $HOME, /tmp on macOS) and break create outright.
    # What remains is the by-name mkdir(parents=True) below, which follows a link
    # already sitting on the chain; that is the floor create inherits.
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        dir_fd = pinned_fs.open_dir_pinned(target.parent, what="steering directory")
    except pinned_fs.PinnedPathRefusal:
        # A linked or non-directory ancestor -- steering collapses to writefailed
        # rather than distinguishing a linked-root token here.
        return "writefailed", display
    except OSError as exc:
        if _create_path_too_long(exc):
            return "pathtoolong", display
        logger.warning("steering create failed: %s", type(exc).__name__)
        return "writefailed", display
    try:
        # The O_EXCL create, the short-write loop, the in-guard close and the
        # identity-checked rollback are pinned_fs.write_new_file_pinned's, shared
        # with the skill and prompt creates so the sequence is right in one place.
        # Only the error taxonomy is this surface's: an occupied name is "exists",
        # every other refusal collapses to "writefailed". 0o600 is the steering
        # document mode on both branches. The encoded bytes are handed over as-is
        # -- the byte-exactness the fdopen path above gets from newline="".
        pinned_fs.write_new_file_pinned(dir_fd, target.name, content.encode("utf-8"), mode=0o600)
    except FileExistsError:
        return "exists", display
    except OSError as exc:
        if _create_path_too_long(exc):
            return "pathtoolong", display
        logger.warning("steering create failed: %s", type(exc).__name__)
        return "writefailed", display
    finally:
        os.close(dir_fd)
    return None, display


def _base_refusal(target: Path, root: Path, base_hash: str, src_fd: int | None) -> str | None:
    """None when *target* still holds the editor's base, else the refusal the save gets.

    Read as the GET reads (in *root*), closed before the write (Windows), and refused as the
    GET refuses: ``"toolarge:<size>"`` past the cap, ``"notfound"`` for a read it withholds.
    A name that does not lead to *src_fd*, the inode the write replaces, is a ``"conflict"``."""
    try:
        data = safe_read_file_bytes_nolink(
            _share_as_drive(str(target)), within_root=str(root), max_bytes=STEERING_FILE_MAX_BYTES
        )
        moved = src_fd is not None and not os.path.samestat(os.fstat(src_fd), target.lstat())
    except FileTooLargeError as exc:
        return f"toolarge:{exc.size if exc.size is not None else f'>{STEERING_FILE_MAX_BYTES}'}"
    except OSError:
        return "notfound"
    if data is None:
        return "notfound"
    return None if not moved and _content_hash(data) == base_hash else "conflict"


def _update_file_blocking(
    target: Path, content: str, base: tuple[Path, str] | None = None
) -> str | None:
    """Overwrite *target* with *content* atomically; return an error token or None.

    The write goes through ``atomic_write()`` (unique temp file in the same
    directory, then ``os.replace``) rather than truncate-then-write: on a nearly
    full filesystem a truncate followed by a failed or partial write would
    destroy the user's existing steering document, and the whole point of this
    endpoint is that the file is the user's own content.

    ``os.replace`` swaps the directory entry rather than writing through it, so
    it cannot follow a symlink raced into place after the check below — and no
    truncate happens at all, which is why this needs no descriptor-identity
    check of its own.

    With *base* (root, ``base_hash``), a file changed since that read is kept (``"conflict"``),
    and one the read refuses gets its refusal.
    """
    with _STEERING_WRITE_LOCK:
        return _update_file_locked(target, content, base)


def _update_file_locked(target: Path, content: str, base: tuple[Path, str] | None) -> str | None:
    """The body of :func:`_update_file_blocking`, run under its lock."""
    try:
        pre = target.lstat()
    except OSError:
        return "notfound"
    if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
        return "notfound"
    # Pin the parent chain and hand atomic_write the descriptor so its temp
    # create and publishing rename run relative to it -- the mkstemp + replace
    # are otherwise by-name, leaving an ancestor swapped after the lstat above
    # able to redirect where the replacement lands. os.replace already swaps the
    # directory entry rather than following the leaf, so this closes the residual
    # ancestor window without weakening the ACL carry below.
    #
    # BEFORE the access-control source is opened, so the leaf is only ever
    # addressed through this descriptor: a directory replaced at the parent's name
    # in between would otherwise supply the mode and ACL while the write published
    # into the pinned original.
    #
    # pin_parent, NOT open_dir_pinned: ``resolve_steering_file`` hands the update
    # path the RESOLVED leaf (``for_write`` False), so this parent chain is already
    # canonical and pin_parent walks exactly it, refusing a component that has
    # since become a link. Resolving it again here would follow that link instead.
    #
    # None where the platform cannot walk a parent by descriptor or cannot stage
    # and rename through one: atomic_write refuses a descriptor it cannot use, so
    # both capabilities are asked rather than assumed to move together.
    dir_fd: int | None = None
    if _DIR_FD_SUPPORTED and pinned_parent_replace_supported():
        try:
            dir_fd = pinned_fs.pin_parent(str(target.parent), what="steering directory")
        except pinned_fs.PinnedPathRefusal:
            return "writefailed"
        except OSError:
            return "notfound"
    src_fd: int | None = None
    try:
        # Hand atomic_write a descriptor on the existing file so it can read the
        # access-control xattrs off it. mode= carries permission BITS only, so a
        # named POSIX ACL (system.posix_acl_access) the owner
        # set is otherwise silently dropped the moment the replace installs a fresh
        # inode -- handing back a file protected more narrowly than the one it
        # replaced.
        #
        # Without a pinned parent open_access_control_source returns None on a
        # platform with no xattr syscalls, which is what keeps this write working
        # on Windows: nothing to carry there, and a read handle held open across
        # the write would make os.replace fail with PermissionError on every save.
        try:
            src_fd = open_access_control_source(target, dir_fd=dir_fd)
        except OSError:
            # The file vanished or turned into a link between the lstat above and
            # here; treat it the same as the lstat miss above.
            return "notfound"
        # Preserve the file's existing permissions rather than forcing 0o600: a
        # project steering file checked out group-readable should not be silently
        # tightened by a save.
        # preserve_access_control_from is ADDITIVE to mode=: bits plus the ACL.
        #
        # Read off the descriptor where there is one, so the bits and the ACL come
        # from the same inode. ``pre`` is the by-name lstat above and is only the
        # fallback on the unpinned floor, where nothing was pinned to disagree
        # with it.
        mode = stat.S_IMODE(os.fstat(src_fd).st_mode) if src_fd is not None else (
            stat.S_IMODE(pre.st_mode)
        )
        if base is not None and (refusal := _base_refusal(target, *base, src_fd)) is not None:
            return refusal
        atomic_write(
            target,
            content,
            fsync=True,
            mode=mode,
            newline="",
            preserve_access_control_from=src_fd,
            parent_dir_fd=dir_fd,
            preserve_windows_dacl=True,
        )
    except OSError as exc:
        logger.warning("steering update failed: %s", type(exc).__name__)
        return "writefailed"
    finally:
        for fd in (src_fd, dir_fd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
    return None


class _DeclarationError(ValueError):
    """A mode edit the endpoint refuses, carrying its machine-readable code."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def _apply_declaration(content: str, body: dict[str, Any]) -> str:
    """Apply the request's optional mode edit to *content*'s front matter.

    Absent field → left alone. Empty string → the key is REMOVED, which is how
    a document goes back to having no declaration at all (implicitly
    ``always``). Anything else is written verbatim.

    Done server-side rather than by having the editor splice YAML into its own
    textarea: the body is the user's document, the writer preserves it byte for
    byte, and a client that got the splice subtly wrong would corrupt a file
    whose whole purpose is to be read by the agent.
    """
    updates: dict[str, str | None] = {}
    for field, key in STEERING_WRITABLE_FIELDS:
        if field not in body:
            continue
        raw = body[field]
        if raw is None:
            raw = ""
        if not isinstance(raw, str):
            raise _DeclarationError(f"{field} must be a string", "steering_field_type")
        value = raw.strip()
        if len(value) > _STEERING_META_MAX_CHARS:
            raise _DeclarationError(
                f"{field} exceeds {_STEERING_META_MAX_CHARS} characters",
                "steering_field_too_long",
            )
        updates[key] = value or None
    if not updates:
        return content

    if "inclusion" in updates:
        declared = updates["inclusion"]
        if declared is not None and declared.lower() not in _INCLUSION_CANONICAL:
            raise _DeclarationError(
                f"unknown inclusion mode {declared!r}; expected one of "
                + ", ".join(STEERING_INCLUSION_MODES),
                "steering_unknown_inclusion",
            )
        if declared is not None:
            updates["inclusion"] = _INCLUSION_CANONICAL[declared.lower()]

    try:
        out = set_frontmatter_fields(content, updates, STEERING_LOADER)
    except ValueError as exc:
        raise _DeclarationError(str(exc), "steering_field_unrepresentable") from exc

    # The edit may change only the fields it names. Removing a key can hand the
    # line kept below it to a block scalar above, which then reads it as content.
    # Checked against the RESULT, like the pattern check below.
    fields, _ = split_frontmatter(out, STEERING_LOADER)
    before, _ = split_frontmatter(content, STEERING_LOADER)
    unnamed = (before.keys() | fields.keys()) - updates.keys()
    if any(before.get(k) != fields.get(k) for k in unnamed):
        raise _DeclarationError(
            "this edit would also change another front-matter field",
            "steering_edit_changes_other_field",
        )

    # A fileMatch document with no pattern can never match, so it would be
    # withheld forever with nothing to explain why. Checked against the RESULT,
    # so a request that only flips the mode passes when the document already
    # carries a pattern.
    resolved = _INCLUSION_CANONICAL.get(fields.get("inclusion", "").strip().lower(), "")
    if resolved == "fileMatch" and not fields.get("fileMatchPattern", "").strip():
        raise _DeclarationError(
            "fileMatch needs a fileMatchPattern; without one the document never applies",
            "steering_file_match_needs_pattern",
        )
    return out


def _delete_file_blocking(target: Path) -> str | None:
    """Unlink *target*; return an error token or None.

    ``resolve_steering_file`` hands back the RESOLVED leaf here (``for_write``
    False), so *target* is symlink-free by construction. ``unlink`` never follows
    a symlink either, so a link raced into place after resolution loses only the
    link itself. When the platform supports it the unlink runs relative to a
    descriptor pinning the parent chain, which additionally closes the window in
    which an ancestor directory is swapped for a link between resolution and the
    unlink: ``pin_parent`` walks the chain that resolution already canonicalized,
    so a component that has since become a link fails ``O_NOFOLLOW`` and the
    delete is refused rather than redirected.
    """
    if not _DIR_FD_SUPPORTED:
        try:
            target.unlink()
        except FileNotFoundError:
            return "notfound"
        except OSError as exc:
            logger.warning("steering delete failed: %s", type(exc).__name__)
            return "deletefailed"
        return None

    try:
        dir_fd = pinned_fs.pin_parent(str(target.parent), what="steering directory")
    except pinned_fs.PinnedPathRefusal:
        # A linked or non-directory ancestor means the file the caller resolved is
        # no longer reachable through the tree it named -- the same outcome as a
        # by-name unlink finding it gone.
        return "notfound"
    except FileNotFoundError:
        return "notfound"
    except OSError as exc:
        logger.warning("steering delete failed: %s", type(exc).__name__)
        return "deletefailed"
    try:
        os.unlink(target.name, dir_fd=dir_fd)
    except FileNotFoundError:
        return "notfound"
    except OSError as exc:
        logger.warning("steering delete failed: %s", type(exc).__name__)
        return "deletefailed"
    finally:
        os.close(dir_fd)
    return None


def _save_blocking(
    key: str, project_dir: Path | None, content: str, base_hash: str | None
) -> str | None:
    """One steering update, run whole on the write pool: resolve, find its root, write.

    Every step stats paths that can wait on a slow mount, so none of them takes a
    discovery worker a read needs.
    """
    target = _resolve_blocking(key, project_dir, False)
    if target is None:
        return "notfound"
    root = next((p for s, p in steering_roots(project_dir) if s == key.split("/", 1)[0]), None)
    if base_hash is not None and root is None:
        return "notfound"
    base = None if base_hash is None or root is None else (root, base_hash)
    return _update_file_blocking(target, content, base)


def _resolve_blocking(key: str, project_dir: Path | None, for_write: bool = False) -> Path | None:
    """Positional wrapper so ``resolve_steering_file`` can go through ``_offload``.

    Resolution itself is filesystem metadata work (``is_dir``, ``lstat``,
    ``resolve``) and must not run on the event loop either — on a
    network-backed project even a stat storm is enough to stall it.
    """
    return resolve_steering_file(key, project_dir, for_write=for_write)


def _offload(fn: Any, *args: Any) -> Any:
    """Run a blocking steering transaction on the dashboard discovery pool."""
    return asyncio.get_running_loop().run_in_executor(discovery_executor(), fn, *args)


async def api_steering(request: web.Request) -> web.Response:
    """GET /api/steering — list the effective steering files (both roots)."""
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(request, "steering.list")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    project_dir, project_state = active_project_state(state, _read_session_key(request))
    # A tree walk + per-file stat/head-read over two roots is browser-triggerable
    # blocking FS work: keep it off the event loop (same pool as /api/prompts).
    result = await _offload(list_steering_blocking, project_dir)
    # Kiro cloud's documents, list-only. Added here and not in the scan above: that
    # scan also feeds the per-chat steering list, whose rows a chat can switch off.
    # Under a bound of their own, so a full local listing never hides them.
    cloud_files, truncated = await _offload(list_cloud_steering_blocking, STEERING_MAX_FILES)
    result["cloud_truncated"] = truncated
    result["files"] += cloud_files
    # Why there is no project, not just that there isn't one: the tab disables
    # workspace scope either way, but "no project set" and "your open chats are
    # on different projects" are different problems, and a UI told only ``None``
    # reports the first when it means the second.
    result["project_state"] = project_state
    # Travels back on every workspace write as a precondition — see
    # _project_precondition().
    result["project_key"] = _project_key(project_dir)
    _sel().log_tool_invocation(
        session_key="",
        agent="api",
        source="dashboard",
        tool_name="api_steering_list",
        tool_kind="steering",
        outcome="ok",
        metadata={"count": len(result["files"])},
    )
    return web.json_response(result)


async def api_steering_create(request: web.Request) -> web.Response:
    """POST /api/steering — create a steering file.

    Body: ``{name, content, source?}`` — ``source`` defaults to ``workspace``
    when a project directory is active, else ``user``.
    """
    denied = _blocked(request, "steering.create")
    if denied is not None:
        return denied
    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "steering.create")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if (not_object := body_not_object_error(body)) is not None:
        return not_object
    content = body.get("content", "")
    if not isinstance(content, str) or not content.strip():
        return web.json_response(
            {"error": "content is required", "code": "content_required"}, status=400
        )
    encoded = _utf8_or_none(content)
    if encoded is None:
        return web.json_response(
            {"error": "content is not valid UTF-8 text", "code": "content_not_encodable"},
            status=400,
        )
    if len(encoded) > STEERING_FILE_MAX_BYTES:
        return web.json_response(
            {
                "error": f"content too large (cap {STEERING_FILE_MAX_BYTES} bytes)",
                "code": "content_too_large",
            },
            status=413,
        )
    project_dir, project_state = active_project_state(state, _read_session_key(request))
    source = str(body.get("source") or ("workspace" if project_dir else "user"))
    if source not in STEERING_SOURCES:
        return web.json_response({"error": "invalid source", "code": "invalid_source"}, status=400)
    if source == "workspace" and project_dir is None:
        # Refuse rather than write to a guess. ``reason`` lets the dialog say
        # which fix applies — bind a project, or close the chat that disagrees —
        # instead of reporting an unexplained rejection.
        detail = (
            "open chats are bound to different projects, so there is no single "
            "project to write to"
            if project_state == "ambiguous"
            else "no project is set for this chat"
        )
        # No `reason` field: nothing reads it. The cause-specific `detail` above
        # and `project_state` on the listing already carry which case this is,
        # and a field with no consumer is a contract nobody is holding up.
        return web.json_response(
            {
                "error": f"cannot create a workspace steering file: {detail}",
                "code": "steering_workspace_unavailable",
            },
            status=400,
        )
    if (bad_name := string_field_error("name", body.get("name", ""))) is not None:
        return bad_name
    rel = _safe_rel_name(str(body.get("name", "")))
    if not rel:
        return web.json_response({"error": "name is required", "code": "name_required"}, status=400)
    if _IS_WINDOWS and any(
        seg.split(".", 1)[0].rstrip(" ").casefold() in WINDOWS_DEVICE_STEMS
        for seg in rel.split(_STEERING_NAME_SEP)
    ):
        _sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation="steering.create",
            outcome="denied",
            source="dashboard",
            resources=f"{source}/{rel}",
        )
        return web.json_response(
            {"error": "invalid steering path", "code": "invalid_steering_path"}, status=400
        )
    if len(rel.encode("utf-8")) > MAX_STEERING_NAME_BYTES:
        # Bound the name before the write: the host would otherwise refuse a
        # long name, and a coded 400 lets the dashboard tell the user to shorten
        # it. A shorter name the host still refuses for the joined path's length
        # is mapped onto the same 400 after the create below.
        _sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation="steering.create",
            outcome="denied",
            source="dashboard",
            resources=f"{source}/{rel}",
        )
        return web.json_response(
            {"error": "steering name is too long", "code": "name_too_long"},
            status=400,
        )
    if source == "workspace":
        # Same precondition as the detail writes: creating into a project the
        # client is no longer looking at plants the file where nobody will find
        # it, and can overwrite-by-name in the project it landed in.
        stale = _project_precondition(request, project_dir, "steering.create")
        if stale is not None:
            return stale
    key = f"{source}/{rel}"
    target = await _offload(_resolve_blocking, key, project_dir, True)
    if target is None:
        return web.json_response(
            {"error": "invalid steering path", "code": "invalid_steering_path"}, status=400
        )
    err, display = await _offload(_create_file_blocking, target, content)
    if err == "exists":
        return web.json_response(
            {"error": f"'{rel}' already exists", "code": "steering_exists"}, status=409
        )
    if err == "invalid_name":
        _sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation="steering.create",
            outcome="denied",
            source="dashboard",
            resources=key,
        )
        return web.json_response(
            {"error": "invalid steering path", "code": "invalid_steering_path"}, status=400
        )
    if err == "pathtoolong":
        # The name passed its own bound, but joined onto this project's folder the
        # host refused the path for its length. Same coded 400 and audit as the
        # bound above, so the dashboard can tell the user to shorten the name.
        _sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation="steering.create",
            outcome="denied",
            source="dashboard",
            resources=key,
        )
        return web.json_response(
            {
                "error": "steering name is too long for its destination path",
                "code": "name_too_long",
            },
            status=400,
        )
    if err is not None:
        return web.json_response({"error": "write failed", "code": "write_failed"}, status=500)
    _sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="steering.create",
        outcome="success",
        source="dashboard",
        resources=key,
    )
    return web.json_response({"ok": True, "key": key, "path": display})


def _project_key(project_dir: Path | None) -> str:
    """Opaque fingerprint of the project a workspace-scoped response resolved to.

    A digest of the absolute path rather than the path itself: it travels back on
    a mutation as a precondition, and the display path is both lossy (``~``
    collapsed, credential-redacted) and needlessly revealing for a value whose
    only job is equality.
    """
    if project_dir is None:
        return ""
    return hashlib.sha256(str(project_dir).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _project_precondition(
    request: web.Request, project_dir: Path | None, operation: str
) -> web.Response | None:
    """Refuse a workspace-scoped write whose project is not the one the client saw.

    A chat slot's project is MUTABLE: the tab lists project A, the slot is
    re-pointed at B, and a delete issued from the still-visible listing resolves
    B and removes B's file of the same name. The session key alone cannot close
    that — it names a slot, and the slot is exactly what moved — so a workspace
    write must state which project it believed it was acting on and be refused
    when the server resolves a different one. Read-only paths are unguarded: a
    stale read shows the wrong file but destroys nothing, and the save that would
    act on it comes back through here.

    ``409``, not ``400``: the request was well-formed and the client's view was
    simply superseded, which is what tells the UI to refresh rather than to
    correct the payload. An ABSENT header fails closed for the same reason the
    resolver does — a caller that cannot say which project it meant has not
    earned a write to one.
    """
    seen = request.headers.get(STEERING_PROJECT_HEADER, "")
    actual = _project_key(project_dir)
    if seen and actual and seen == actual:
        return None
    # Audited like any other refusal to write (see _blocked()): a denial nobody
    # records is a denial nobody can review, and a stale-header burst is exactly
    # the shape a confused — or hostile — client produces. Enqueued rather than
    # synchronous because the write is already refused, so this record gates
    # nothing; it reports a decision already made.
    _sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation=operation,
        outcome="denied",
        source="dashboard",
        resources="steering_project_changed",
    )
    return web.json_response(
        {
            # States the fact, not the remedy: the remedy differs by verb (a
            # mid-edit save cannot be retried, a create/delete just needs the
            # refreshed list), so the client supplies localized copy keyed off
            # `code` and this text is the diagnostic fallback.
            "error": (
                "the project this steering file belongs to is no longer the " "active project"
            ),
            "code": "steering_project_changed",
        },
        status=409,
    )


async def api_steering_detail(request: web.Request) -> web.Response:
    """GET/PUT/DELETE /api/steering/{key} — read, update, or delete one file."""
    if request.method == "GET":
        from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

        owner_denied = await require_owner_for_dashboard_caller(request, "steering.read")
        if owner_denied is not None:
            return owner_denied
    state: DashboardState = request.app["state"]
    key = request.match_info["key"]
    project_dir = active_project_dir(state, _read_session_key(request))
    # Only ``workspace/`` keys resolve against the mutable project; ``user/``
    # keys are anchored to $HOME and need no precondition.
    workspace_scoped = key.split("/", 1)[0] == "workspace"

    if request.method == "GET":

        def _audit(outcome: str) -> None:
            _sel().log_tool_invocation(
                session_key="",
                agent="api",
                source="dashboard",
                tool_name="api_steering_read",
                tool_kind="steering",
                outcome=outcome,
                metadata={"key": key},
            )

        # Resolve + read as ONE offloaded transaction: the read needs the
        # steering root to pass as ``within_root``, and splitting them would
        # widen the check-to-use window between resolution and open.
        content, display, err, digest = await _offload(_resolve_and_read_blocking, key, project_dir)
        if err and err.startswith("toolarge:"):
            _audit("too_large")
            return _too_large(err)
        if err is not None:
            if err == "readfailed":
                # The descriptor gate refused the bytes (or the read failed)
                # AFTER the key resolved. Answered below as the very 404 an
                # unknown key answers, so the response is no oracle — but
                # audited as ``error`` rather than ``not_found``, or the
                # operator's log would call a withheld read a typo. Coarse on
                # purpose; see _audit_unread.
                _audit_unread("api_steering_read", "steering", "error", {"key": key})
            else:
                _audit("not_found")
            return _not_found()
        _audit("ok")
        # Content is returned verbatim, NOT credential-redacted, and that is
        # deliberate: this response populates the editor and is written straight
        # back on save, so redacting here would overwrite the user's own file
        # with [REDACTED] markers. Only the owner or an admitted teammate gets
        # here (the gate at the top). Same reasoning as api_skill_detail.
        # Listing metadata IS redacted — see _redact_meta().
        return web.json_response(
            {
                "key": key,
                "content": content,
                "hash": digest,
                "path": display,
                "source": key.split("/", 1)[0],
            }
        )

    if request.method == "DELETE":
        denied = _blocked(request, "steering.delete")
        if denied is not None:
            return denied
        # Body-scope import, like the sibling gates in this package
        # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
        # reaches back into sibling handler modules, so importing the helper at
        # module scope from here would close a cycle.
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

        owner_denied = await require_owner_dashboard_request(request, "steering.delete")
        if owner_denied is not None:
            return owner_denied
        if workspace_scoped:
            stale = _project_precondition(request, project_dir, "steering.delete")
            if stale is not None:
                return stale
        target = await _offload(_resolve_blocking, key, project_dir, False)
        if target is None:
            return _not_found()
        err = await _offload(_delete_file_blocking, target)
        if err == "notfound":
            return _not_found()
        if err is not None:
            return web.json_response(
                {"error": "delete failed", "code": "delete_failed"}, status=500
            )
        _sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation="steering.delete",
            outcome="success",
            source="dashboard",
            resources=key,
        )
        return web.json_response({"ok": True})

    # PUT
    denied = _blocked(request, "steering.update")
    if denied is not None:
        return denied
    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "steering.update")
    if owner_denied is not None:
        return owner_denied
    if workspace_scoped:
        stale = _project_precondition(request, project_dir, "steering.update")
        if stale is not None:
            return stale
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if (not_object := body_not_object_error(body)) is not None:
        return not_object
    content = body.get("content", "")
    if not isinstance(content, str) or not content.strip():
        return web.json_response(
            {"error": "content is required", "code": "content_required"}, status=400
        )
    try:
        content = _apply_declaration(content, body)
    except _DeclarationError as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=400)
    encoded = _utf8_or_none(content)
    if encoded is None:
        return web.json_response(
            {"error": "content is not valid UTF-8 text", "code": "content_not_encodable"},
            status=400,
        )
    if len(encoded) > STEERING_FILE_MAX_BYTES:
        return web.json_response(
            {
                "error": f"content too large (cap {STEERING_FILE_MAX_BYTES} bytes)",
                "code": "content_too_large",
            },
            status=413,
        )
    # Optional edit base, as in the skill editor: a save presenting the GET's ``hash`` is
    # refused (409) when the file changed since. A save without one writes as before.
    base_hash = body.get("base_hash")
    if "base_hash" in body and (
        not isinstance(base_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", base_hash)
    ):
        return web.json_response(
            {"error": "malformed base_hash", "code": "base_hash_required"}, status=400
        )
    err = await asyncio.get_running_loop().run_in_executor(
        await _write_pool_off_loop(), _save_blocking, key, project_dir, content, base_hash
    )
    if err == "notfound":
        return _not_found()
    if err and err.startswith("toolarge:"):
        return _too_large(err)
    if err == "conflict":
        return web.json_response(
            {"error": "file changed since it was read", "code": "content_conflict"}, status=409
        )
    if err is not None:
        return web.json_response({"error": "write failed", "code": "write_failed"}, status=500)
    _sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="steering.update",
        outcome="success",
        source="dashboard",
        resources=key,
    )
    # Echo the stored text and its resolved declaration. A mode edit rewrites
    # the front matter server-side, so the editor that sent the OLD text would
    # otherwise keep showing it and re-send it on the next save, undoing the
    # change it just made.
    fields, _ = split_frontmatter(content, STEERING_LOADER)
    declared = fields.get("inclusion", "").strip()
    return web.json_response(
        {
            "ok": True,
            "content": content,
            # Of the bytes written: the update encodes UTF-8 with no newline translation.
            "hash": _content_hash(content.encode("utf-8")),
            "inclusion": _INCLUSION_CANONICAL.get(declared.lower(), STEERING_INCLUSION_DEFAULT),
            "inclusion_declared": declared[:_STEERING_META_MAX_CHARS],
            "file_match_pattern": fields.get("fileMatchPattern", "").strip()[
                :_STEERING_META_MAX_CHARS
            ],
        }
    )

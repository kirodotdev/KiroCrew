"""Project suggestion: offer the repository a new chat's first message names.

A chat opened from the plain "New" button starts in the birth default project
(``dashboard.default_project`` or the workspace directory). When its first
message names a git repository, by path or by the basename of a project the
gateway already knows, the dashboard offers to move the chat there. The card
reuses the project pill's route (``POST /api/chat/slots/{slot}/project``), so
every refusal the route makes is the card's refusal too and there is no second
writer of ``slot.project``. With ``dashboard.project_suggestions_auto_apply``
on, the client posts the same route straight away and the card offers an undo.

Three properties are deliberate:

* **From the next message, never this one.** The first turn is dispatched in
  the same request that appends the first message, before this runs, so a pick
  made from the card takes effect from the next turn (the route's deferred
  reset). The card says so.
* **One shot per chat.** ``_project_suggest_from`` is set at birth and cleared
  on the first attempt, before any await, whatever the outcome.
* **Deterministic.** No model call: a path in the message, or a unique
  basename match against known projects. Anything ambiguous stays silent.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.executors import discovery_executor

logger = logging.getLogger(__name__)

# Bounds on what user text can make the gateway probe.
_MAX_MESSAGE_CHARS = 2000
_MAX_PATH_CANDIDATES = 5
_MIN_NAME_CHARS = 3
# Parent hops from a named subfolder to its repository root.
_MAX_REPO_HOPS = 12

# A path-like token: absolute (``/x``), home (``~`` or ``~/x``), explicitly
# relative (``./x``, ``../x``), a Windows drive (``C:\\x``), or a relative
# token that holds a separator (``repos/app``). Quotes and backticks around it
# are stripped by the group boundaries.
_PATH_CHARS = r"""[^\s"'`()\[\]<>]"""
_PATH_TOKEN = re.compile(
    r"""(?:^|(?<=[\s"'`(\[]))"""
    rf"""((?:~|[A-Za-z]:)?{_PATH_CHARS}*[/\\]{_PATH_CHARS}*|~)"""
)
_NAME_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_TRAILING_PUNCT = ".,;:!?"


def _path_candidates(message: str) -> list[str]:
    """Path-like tokens of *message*, in order, trailing punctuation trimmed."""
    out: list[str] = []
    for match in _PATH_TOKEN.finditer(message[:_MAX_MESSAGE_CHARS]):
        token = match.group(1).rstrip(_TRAILING_PUNCT)
        # A URL is not a local path.
        if not token or "://" in token or token.startswith("//"):
            continue
        if token not in out:
            out.append(token)
        if len(out) >= _MAX_PATH_CANDIDATES:
            break
    return out


def _repo_root(resolved: str) -> str:
    """The git work tree holding *resolved* (itself included), or ``""``.

    ``.git`` may be a directory or, in a linked worktree, a file. Blocking.
    """
    current = resolved
    for _ in range(_MAX_REPO_HOPS):
        if os.path.exists(os.path.join(current, ".git")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return ""


def _judge(raw: str, base: str) -> str:
    """The repository root *raw* names, or ``""`` when the route would refuse it.

    Relative text resolves against *base*, the chat's current project. Applies
    the route's lexical UNC refusal before any filesystem call, then
    ``probe_project_dir`` and the sensitive-path and data-home checks, to the
    repository root as well as to the named path. Blocking: run off the loop.
    """
    from kiro_crew.dashboard.chat_handlers import probe_project_dir
    from kiro_crew.hook_runtime.windows_paths import unc_root_refused
    from kiro_crew.sandbox_workspace import voice_runtime_workspace_conflict

    try:
        expanded = os.path.expanduser(raw)
    except ValueError:
        return ""
    if unc_root_refused(expanded) or (base and unc_root_refused(base)):
        return ""
    if not os.path.isabs(expanded):
        if not base:
            return ""
        expanded = os.path.join(base, expanded)
    probed = probe_project_dir(expanded)
    if probed is None:
        return ""
    resolved, is_dir, sensitive = probed
    if not is_dir or sensitive:
        return ""
    root = _repo_root(resolved)
    if not root:
        return ""
    if root != resolved:
        probed = probe_project_dir(root)
        if probed is None or not probed[1] or probed[2]:
            return ""
    # ``backend=None`` is the strict answer, the one the route gives when the
    # chat's backend cannot be read.
    if voice_runtime_workspace_conflict(root, backend=None) is not None:
        return ""
    return root


def _pick(message: str, base: str, known: list[str]) -> str:
    """The one repository *message* names, or ``""``. Blocking: run off the loop.

    A path in the message wins. Otherwise a word that is the basename of
    exactly one known project picks it; two projects with that basename, or
    two words naming different projects, is ambiguous and picks nothing.
    """
    current = os.path.realpath(base) if base else ""
    for raw in _path_candidates(message):
        root = _judge(raw, base)
        if root and root != current:
            return root
    by_name: dict[str, set[str]] = {}
    for entry in known:
        try:
            real = os.path.realpath(os.path.expanduser(entry))
        except (OSError, ValueError):
            continue
        name = os.path.basename(real).casefold()
        if len(name) >= _MIN_NAME_CHARS and real != current:
            by_name.setdefault(name, set()).add(real)
    words = {w.casefold() for w in _NAME_TOKEN.findall(message[:_MAX_MESSAGE_CHARS])}
    hits: set[str] = set()
    for word in words:
        dirs = by_name.get(word)
        if not dirs:
            continue
        if len(dirs) > 1:
            return ""
        hits |= dirs
    if len(hits) != 1:
        return ""
    root = _judge(next(iter(hits)), "")
    # The known entry must be the repository itself, not a folder inside one.
    return root if root and root == next(iter(hits)) else ""


def _eligible(state: DashboardState, slot: _ChatSlot, birth: str, history_key: str) -> bool:
    """Whether the chat is still the one the card is for, on its birth project."""
    return bool(
        birth
        and state._slots.get(slot.key) is slot
        and slot_history_key(slot) == history_key
        and not slot._project_picked
        and slot.project == birth
        and not slot.blocks_reads
    )


def schedule_project_suggestion(state: DashboardState, slot: _ChatSlot, message: str) -> None:
    """Start :func:`maybe_suggest_project` as a tracked background task.

    Called from the send route after the first turn is dispatched, for the
    owner's own typed message only. Claims the one shot here, synchronously,
    so two sends cannot both start one.
    """
    birth = slot._project_suggest_from
    if not birth:
        return
    slot._project_suggest_from = ""
    user_rows = sum(1 for m in slot.messages if m.get("role") == "user")
    if user_rows > 1:
        return
    task = asyncio.create_task(maybe_suggest_project(state, slot, message, birth))
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


async def maybe_suggest_project(
    state: DashboardState, slot: _ChatSlot, message: str, birth: str
) -> None:
    """Send one ``slot_project_suggestion`` card, or nothing. Every failure is silent."""
    from kiro_crew.dashboard.file_api.project_dirs import (
        _known_project_dirs,
        _slot_project_snapshot,
    )

    history_key = slot_history_key(slot)
    if not _eligible(state, slot, birth, history_key):
        return
    loop = asyncio.get_running_loop()
    try:
        cfg = await loop.run_in_executor(None, KiroCrewConfig.load)
    except Exception:  # noqa: BLE001 — no config, no suggestion
        logger.debug("Project suggestion: config load failed", exc_info=True)
        return
    if not cfg.dashboard.project_suggestions_enabled:
        return
    # Snapshotted on the loop: slots and folders are mutated by other coroutines.
    snapshot = _slot_project_snapshot(state)
    snapshot.extend(
        str(f.get("project_dir"))
        for f in state._folders
        if isinstance(f, dict) and isinstance(f.get("project_dir"), str) and f.get("project_dir")
    )

    def _compute() -> str:
        return _pick(message, birth, _known_project_dirs(snapshot))

    try:
        # Off the loop: every probe is a syscall on a path the user typed,
        # which can sit on a slow or network mount.
        path = await loop.run_in_executor(discovery_executor(), _compute)
    except Exception:  # noqa: BLE001 — a missed suggestion is the safe outcome
        logger.debug("Project suggestion: candidate probe failed", exc_info=True)
        return
    # The person may have picked a project, or the slot been reset, meanwhile.
    if not path or not _eligible(state, slot, birth, history_key):
        return
    payload = {
        "slot": slot.key,
        "path": path,
        "previous": birth,
        "applied": bool(cfg.dashboard.project_suggestions_auto_apply),
        "ts": time.time(),
    }
    # Host owner sockets only: paths are the host's own filesystem, and an App
    # Kit credential or a teammate's socket must not learn them.
    try:
        delivered = await state.deliver_ws_host_owners("slot_project_suggestion", payload)
    except Exception:  # noqa: BLE001 — a dropped card is not worth an error
        logger.debug("Project suggestion: WS delivery failed", exc_info=True)
        return
    logger.info(
        "Project suggestion for slot %s (applied=%s, delivered to %d client(s))",
        slot.key,
        payload["applied"],
        delivered,
    )

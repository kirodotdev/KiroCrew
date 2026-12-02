"""Code-channel workspace: one git worktree per channel, its diff and context bar.

Lifecycle, all driven by the core's hooks (:func:`register`):

* **bind / turn start** — :meth:`WorkspaceService.ensure`. When the binding's
  project (else the project its session was created with) is in a git
  repository, cut a worktree on a channel-derived branch from the repository's
  default branch (``origin/HEAD``, else ``HEAD``), record the base sha, and
  point the bound dashboard session at it. A project that is not a repository,
  or no project, gets no worktree and no error. Then publish the context bar.
  Idempotent: a second call reuses the record.
* **turn end** — :meth:`WorkspaceService.refresh`. Republish the context bar
  (branch, PR, CI) and the Code tab's diff, each only when it changed.

Removing a channel's worktree when the channel is archived is not done here; it
belongs to the code-channel wrap-up, which owns the archive path.

Nothing here raises into the turn: every failure degrades (no worktree, no
view, no PR item) and is logged. A Slack error that means this channel cannot
take properties or views (``not_agent_channel``...) switches publishing off for
that channel; the core's client hands one that means the install cannot use
code channels to the feature's process latch.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import os
import subprocess
import time
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable, Callable

from kiro_crew.platform.context import redact_via_context
from kiro_crew.security import is_sensitive_path
from kiro_crew.sel import sel
from kiro_crew.slack.code_channels.models import (  # noqa: F401 - publishing.call reads them
    CodeChannelApiError,
    CodeChannelError,
)
from kiro_crew.slack.code_channels.workspace import checkout_reads, folders, git_ops, publishing
from kiro_crew.slack.code_channels.workspace.board_cache import BoardCache
from kiro_crew.slack.code_channels.workspace.code_tab import CodeTab
from kiro_crew.slack.code_channels.workspace.context_bar import PR_CI_UNREAD, BarState
from kiro_crew.slack.code_channels.workspace.diff import (
    CLEAN,
    MASK_LINES,
    MAX_VIEW_BYTES,
    OMITTED,
    UNREAD,
    WITHHOLD,
    DiffGroup,
    assemble,
    assemble_groups,
    render_untracked,
    screen_tracked,
)
from kiro_crew.slack.code_channels.workspace.pr import (
    PrLookup,
    find_pull_request,
    pull_request_by_number,
)
from kiro_crew.slack.code_channels.workspace.publishing import (  # noqa: F401 - re-exported
    _FENCED,
    BarExtras,
    _fence_admits,
    _fork_point,
    _view_gate,
    _write_refusal,
    resource_for,
)
from kiro_crew.slack.code_channels.workspace.remote import (  # noqa: F401 - publishing reads it
    RepoRef,
    parse_remote,
)
from kiro_crew.slack.code_channels.workspace.store import (
    REPAIRED,
    WorkspaceRecord,
    WorkspaceStore,
)
from kiro_crew.slack.code_channels.workspace.worker_diff import worker_groups
from kiro_crew.slack.code_channels.workspace.worker_prs import WorkerPrs
from kiro_crew.slack.code_channels.workspace.worker_status import WorkerStatus

if TYPE_CHECKING:
    from kiro_crew.slack.code_channels.board.model import BoardSnapshot

logger = logging.getLogger(__name__)

#: Most untracked files rendered into one diff, and the bytes of their listing.
_MAX_UNTRACKED = 500
_UNTRACKED_LIST_CAP = 256 * 1024
#: How much whole-file-context diff is read and screened per refresh. Files past
#: it are left out (with the truncation note), never shown unscreened.
_SCAN_BYTES = 8 * MAX_VIEW_BYTES

#: How often the folder watcher reads which sessions in a channel's folder are
#: running (an in-memory read of the dashboard's slots; no git, no Slack call).
_WATCH_SECS = 15.0
#: While a board row is working or waiting, the longest the board goes without a
#: refresh: the watcher's backstop for whatever the event triggers missed (and
#: what keeps the board's "Updated" stamp and elapsed times current).
BOARD_BACKSTOP_SECS = 60.0

#: Slack answers that mean "this channel cannot take views or properties": the
#: workspace stops publishing for the channel instead of retrying every turn.
#: The install-wide answers (``feature_disabled`` / ``missing_scope`` /
#: ``not_allowed_token_type``) are not here: the core's client hands every
#: refusal to the feature's process latch, which a reconnect re-probe lifts, and
#: persisting them per channel would keep a channel dark after the scope is
#: granted.
#: ``is_archived`` is not here either: an unarchive undoes it, so it is retried
#: like a transient error, and nothing is published while the binding is
#: stamped archived (:func:`_archived`).
_CHANNEL_DISABLING_ERRORS = frozenset(
    {
        "not_agent_channel",
        "not_authorized",
        "channel_not_found",
        "enterprise_is_restricted",
        "restricted_action",
        "user_not_enabled",
        "app_not_installed_on_team",
    }
)

#: ``worktree_skipped`` reasons that describe the project or host, so a later
#: bind would decide the same. Any other reason is a git error and is retried,
#: at most :data:`_MAX_BIND_ATTEMPTS` times in all. The ``git_*`` and
#: ``broken_gitfile`` reasons are git refusing to open the project folder at all.
WORKTREE_REFUSED = "worktree_refused"  # git_ops.WorktreeRefused: the repository refuses one
_SETTLED_SKIPS = frozenset(
    {
        "",
        "no_project",
        "project_missing",
        "not_a_repo",
        "broken_gitfile",
        "git_dubious_ownership",
        "git_permission_denied",
        "git_probe_failed",
        "sensitive_path",
        "sandbox_unavailable",
        WORKTREE_REFUSED,
    }
)
_MAX_BIND_ATTEMPTS = 3


def worktree_settled(record: WorkspaceRecord) -> bool:
    """Whether the channel's session can run now: it has its worktree, its
    project needs none (a settled skip), or every bind attempt failed. A git
    error is unsettled only while a retry is left: once the attempts are spent
    no later turn could get a worktree, so the session runs in its project."""
    return (
        bool(record.worktree)
        or record.worktree_skipped in _SETTLED_SKIPS
        or record.bind_attempts >= _MAX_BIND_ATTEMPTS
    )


#: What a refresh publishes and so writes back; every other field is the bind's.
#: The channel's own PR as the last read found it (``refresh_pr``).
_PR_FIELDS = (
    "pr_number",
    "pr_url",
    "pr_state",
    "pr_ci",
    "pr_for",
    "pr_title",
    "pr_review",
    "pr_mergeable",
    "pr_ci_read",
)
_REFRESH_FIELDS = (
    *_PR_FIELDS,
    "resource_hash",
    "pr_status_hash",
    "bar_hash",
    "diff_hash",
    "view_id",
    "diff_workers",
)


def _pr_identity(repo: Any, branch: str) -> str:
    """``host/owner/name@branch`` a cached PR belongs to; "" with no forge repo
    or no branch (a detached HEAD has no PR of its own)."""
    if repo is None or not branch:
        return ""
    return f"{repo.host}/{repo.slug}@{branch}"


def _clear_pr(record: WorkspaceRecord) -> None:
    record.pr_number, record.pr_url, record.pr_state, record.pr_ci = 0, "", "", ""
    record.pr_for = record.pr_title = record.pr_review = record.pr_mergeable = ""
    record.pr_ci_read = PR_CI_UNREAD


#: What a rebind that re-adopts the same worktree keeps from the stored record (its
#: PR too, until the next pass re-reads it: an unanswered read is no evidence it went).
_ADOPTED_FIELDS = (
    "folder_id",
    "pointed_session",
    "view_id",
    "diff_hash",
    "diff_workers",
    "pr_status_hash",
    *_PR_FIELDS,
)
#: What every replacement keeps, whatever tree it binds: the channel's diff tab
#: (its id, and whether it was built with the board, which travels with it).
#: The tab belongs to the channel, so a rebind to another repository (or to a
#: folder with no worktree) must still be able to remove the tab the old tree's
#: diff opened.
#: The channel's pr_status (what was sent) is the channel's too.
_CHANNEL_FIELDS = ("view_id", "diff_workers", "pr_status_hash")

#: Longest the archive's cleanup waits for a bind still cutting the worktree.
_QUIET_WAIT_SECS = 120.0

#: Points a dashboard session at a directory; returns whether it was applied.
ProjectSetter = Callable[[str, str], Awaitable[bool]]
#: Reads the project a dashboard session currently has ("" when unknown).
ProjectReader = Callable[[str], Awaitable[str]]
PrFinder = Callable[..., Awaitable[PrLookup]]
#: Reads the channel conductor's work board (``None``: no board for this channel).
BoardReader = Callable[[Any], Awaitable["BoardSnapshot | None"]]
#: Publishes the board message; gets the binding and the snapshot.
BoardPublisher = Callable[[Any, "BoardSnapshot"], Awaitable[Any]]

#: How often a refresh only the board triggered re-reads the channel's own PR.
_PR_TTL_LIVE = 60.0
#: How long a worker's PR reading is reused before ``gh`` is asked again: a live
#: PR's CI moves, a merged or closed one does not.
_PR_TTL_SETTLED = 900.0
#: Debounce for refreshes the board's triggers arm (turn starts, approvals,
#: ledger writes), so a burst of reports costs one publish.
BOARD_DEBOUNCE_SECS = 3.0


def _audit(operation: str, outcome: str, resources: str, error: str = "") -> None:
    try:
        sel().log_api_access(
            caller="slack",
            operation=operation,
            outcome=outcome,
            source="slack",
            resources=resources,
            error=error,
        )
    except Exception:  # pragma: no cover - the audit must never break a turn
        logger.debug("code channel SEL write failed", exc_info=True)


def _git_failed(record: WorkspaceRecord, exc: BaseException, resources: str) -> WorkspaceRecord:
    """A git call at bind that timed out or hit an OS error, as a counted failure.

    Not a settled reason: the attempt is stored and counted like any git error,
    so the bind cap stops a repo whose git always times out.
    """
    timed_out = isinstance(exc, subprocess.TimeoutExpired)
    record.worktree_skipped = "worktree_timeout" if timed_out else "worktree_error"
    _audit("code_channel_worktree", "error", resources, record.worktree_skipped)
    return record


def _turn_ended(before: tuple[bool, int] | None, now: tuple[bool, int], observed: bool) -> bool:
    """Whether a session's turn finished since the last watch pass.

    Running then idle is the plain case. A turn short enough to start and end
    between two passes shows only as a new generation; a session that appeared
    and already ran one does too, once the channel has been watched before (the
    first pass after a restart only records what it sees).
    """
    running, generation = now
    if running:
        return False
    if before is None:
        return observed and generation > 0
    return before[0] or before[1] != generation


def _turn_started(before: tuple[bool, int] | None, now: tuple[bool, int], observed: bool) -> bool:
    """Whether a session is running a turn it was not running at the last watch pass.

    Idle then running is the plain case; a new generation while still running is
    a later turn that started after the last one ended between two passes. Like
    :func:`_turn_ended`, the first pass after a restart only records what it sees.
    """
    running, generation = now
    if not running:
        return False
    if before is None:
        return observed
    return not before[0] or before[1] != generation


def _redact_bytes(data: bytes) -> bytes:
    """``data`` through the outbound redaction the active platform installs, as UTF-8."""
    if not data:
        return data
    return redact_via_context(data.decode("utf-8", "replace")).encode("utf-8")


def _screen_worker(cwd: str, raw: bytes, truncated: bool) -> tuple[bytes, bool]:
    """A worker's commits screened as the channel's own diff is, then redacted.

    The whole-file screen first (a hunk from the middle of a key has neither
    marker, so line-level redaction alone would miss it): a withheld file or an
    unreadable section shows as cut.
    """
    body, cut = screen_tracked(
        raw,
        truncated=truncated,
        classify=_classify_version,
        mask=redact_via_context,
        sensitive=lambda rel: is_sensitive_path(os.path.join(cwd, rel)),
    )
    return _redact_bytes(body), cut


def _worker_header(index: int, total: int, row: Any) -> str:
    """``Helper agent 2 of 5: Fix login · branch feat/x · PR #12 open · working``."""
    from kiro_crew.slack.code_channels.board import model
    from kiro_crew.slack.code_channels.board.render import pr_text

    parts = [f"Helper agent {index} of {total}: {row.title}", f"branch {row.branch}"]
    pr = pr_text(row)
    if pr:
        parts.append(pr)
    parts.append(model.row_label(row))
    return redact_via_context(" · ".join(parts))


def _classify_version(text: str) -> str:
    """One complete file version against the outbound credential policy.

    Line by line catches everything a shown line holds whole; anything only the
    whole text reveals (a PEM key's body) means the file is never shown.
    """
    redacted = redact_via_context(text)
    if redacted == text:
        return CLEAN
    if redacted == "\n".join(redact_via_context(line) for line in text.split("\n")):
        return MASK_LINES
    return WITHHOLD


def _stamped_archived(channel_id: str) -> bool:
    """Whether the STORED binding is stamped archived, for refusing a new worktree.

    Unlike :func:`_archived` (which decides whether to publish, and lets the
    caller's copy stand in), only the store counts here, and an unreadable store
    counts as archived: cutting a worktree is the action to refuse, since the one
    an Archive removed would be cut again and orphaned. Blocking.
    """
    from kiro_crew.slack.code_channels.store import store as channel_store

    try:
        stored = channel_store().get_binding(channel_id)
    except Exception:
        logger.debug("code channel %s: binding unreadable", channel_id, exc_info=True)
        return True
    return stored is not None and bool(stored.archived_at)


def _gate_open() -> bool:
    """The core's one gate: toggle on AND the install can run code channels."""
    from kiro_crew.slack.code_channels.binding import code_channels_on, live_config

    try:
        return code_channels_on(live_config())
    except Exception:
        logger.debug("code-channel gate failed; treating as off", exc_info=True)
        return False


def _archived(binding: Any) -> bool:
    """Whether the channel is archived, as its stored binding says now.

    *binding* may be a snapshot from before an archive or an unarchive, so the
    channel store's current binding decides; *binding* only stands in when the
    store cannot be read. Reads the store: call it off the event loop.
    """
    try:
        from kiro_crew.slack.code_channels.store import store as channel_store

        current = channel_store().get_binding(str(binding.channel_id or ""))
    except Exception:
        current = None
    return bool(getattr(current if current is not None else binding, "archived_at", 0))


#: Refused status hand-backs in a row after which the watch stops re-sending one.
_STATUS_RETRIES = 4


def _activation_admits(binding: Any) -> bool:
    """The channel and its origin admit the bot (Off or Review refuse); fails closed."""
    from kiro_crew.slack.code_channels import surface
    from kiro_crew.slack.code_channels.binding import live_config

    try:
        return bool(surface.channel_admits(live_config(), binding))
    except Exception:
        return False


def _clear_aggregate(binding: Any) -> None:
    """Clear the conductor slot's ``work_aggregate`` (its board is not shown). Never raises."""
    try:
        from kiro_crew.slack.code_channels import board as board_pkg
        from kiro_crew.slack.code_channels import surface

        board_pkg.clear_aggregate(
            surface.dashboard_state(), str(getattr(binding, "session_key", "") or "")
        )
    except Exception:
        logger.debug("code channel: work aggregate not cleared", exc_info=True)


def _sharing_unknown(channel_id: str) -> bool:
    """Whether the channel's "is it shared?" reading is missing or stale (being re-read)."""
    from kiro_crew.slack.code_channels import audience

    try:
        return bool(channel_id) and audience.channel_shared(channel_id) is None
    except Exception:
        return False


def _board_refused_permanently(channel_id: str) -> bool:
    """Whether Slack's last answer to the channel's board was one no retry cures."""
    from kiro_crew.slack.code_channels.board import publisher

    try:
        return publisher.refused_permanently(channel_id)
    except Exception:
        return False


async def _set_status(channel_id: str, status: str) -> bool:
    """The channel's Slack session status, through the core's status writer."""
    from kiro_crew.slack.code_channels import status as channel_status

    try:
        return await channel_status.set_status(channel_id, status)
    except Exception:
        logger.debug("code channel status %s not set", status, exc_info=True)
        return False


async def _clear_status(channel_id: str) -> bool:
    """Move the channel to ``active``; True once no clear is owed (Slack took it,
    or refused it for good), False when a later pass must try again."""
    from kiro_crew.slack.code_channels import status as channel_status

    await _set_status(channel_id, "active")
    return not channel_status.owes_clear(channel_id)


def _trusted_worktree(record: WorkspaceRecord) -> bool:
    """Blocking: whether the record's worktree is really this channel's.

    The record is a file on disk. Before the gateway reads files under the
    worktree outside any sandbox (the diff's new-file sections), git must
    confirm the record (:func:`git_ops.is_channel_worktree`) and neither path
    may be a sensitive one. A record that fails is logged and SEL-recorded, and
    the read does not happen.
    """
    ok = (
        bool(record.worktree and record.repo_root)
        and not is_sensitive_path(record.worktree)
        and not is_sensitive_path(record.repo_root)
        and git_ops.is_channel_worktree(
            record.repo_root, record.worktree, record.branch, record.team_id, record.channel_id
        )
    )
    if not ok:
        logger.warning(
            "code channel %s: workspace record does not match git; ignored", record.channel_id
        )
        _audit(
            "code_channel_worktree",
            "denied",
            f"channel={record.channel_id} path={record.worktree} branch={record.branch}",
            "record does not name this channel's registered worktree",
        )
    return ok


def _remembered_root(channel: str, top: str, branch: str, team: str) -> str:
    """Blocking: the checkout to cut the channel's worktree beside, for top level ``top``.

    ``top`` unless the channel's binding remembers the checkout its worktree
    was first cut from AND git confirms ``top`` as this channel's worktree of
    that checkout (:func:`git_ops.is_channel_worktree`).
    """
    from kiro_crew.slack.code_channels.store import store as channel_store

    binding = channel_store().get_binding(channel)
    remembered = str(getattr(binding, "repo_root", "") or "")
    if not remembered or os.path.realpath(remembered) == os.path.realpath(top):
        return top
    if is_sensitive_path(remembered) or not os.path.isdir(remembered):
        return top
    if git_ops.is_channel_worktree(remembered, top, branch, team, channel):
        return remembered
    return top


def _removed_channel_tree(channel: str, project: str, branch: str) -> tuple[str, str] | None:
    """Blocking: ``(checkout, subdir)`` when the missing ``project`` is (a directory
    in) the channel's own worktree destination beside its remembered checkout.

    Only that exact destination counts: a missing project anywhere else is not
    this channel's tree, and is reported missing as before.
    """
    from kiro_crew.slack.code_channels.store import store as channel_store

    binding = channel_store().get_binding(channel)
    remembered = str(getattr(binding, "repo_root", "") or "")
    if not remembered or is_sensitive_path(remembered) or not os.path.isdir(remembered):
        return None
    dest = os.path.realpath(git_ops.channel_destination(remembered, branch))
    if project != dest and not project.startswith(dest + os.sep):
        return None
    return os.path.realpath(remembered), os.path.relpath(project, dest)


def _remember_root(channel: str, root: str, worktree: str, branch: str, team: str) -> None:
    """Blocking: record ``root`` on the channel's binding. Never raises.

    A root that IS the worktree (a rebuild that could not recover the checkout)
    is never remembered: it would make the wrong answer permanent. Nor is a
    remembered root replaced while git still confirms the tree as this
    channel's tree of it (a bind from some other top level that adopted the
    same tree by branch).
    """
    if os.path.realpath(root) == os.path.realpath(worktree):
        return
    from kiro_crew.slack.code_channels.store import StoreWriteError
    from kiro_crew.slack.code_channels.store import store as channel_store

    try:
        binding = channel_store().get_binding(channel)
        if binding is None or binding.repo_root == root:
            return
        kept = binding.repo_root
        if kept and os.path.isdir(kept) and not is_sensitive_path(kept):
            if git_ops.is_channel_worktree(kept, worktree, branch, team, channel):
                return
        channel_store().update_binding(channel, repo_root=root)
    except StoreWriteError:
        logger.warning("code channel %s: workspace root not remembered", channel)
    except Exception:
        # A hint only: losing it must not cost the record that was just built.
        logger.warning("code channel %s: workspace root not remembered", channel, exc_info=True)


def _bindings_by_channel() -> dict[str, Any]:
    """Every stored code-channel binding by channel id (blocking: run off the loop).

    An unreadable store reads as no bindings, so the watch skips every channel
    rather than refreshing one from a stand-in.
    """
    try:
        from kiro_crew.slack.code_channels.store import store

        return {b.channel_id: b for b in store().bindings()}
    except Exception:
        logger.debug("code channel watch: bindings unreadable", exc_info=True)
        return {}


async def _stored_binding(binding: Any) -> Any:
    """The channel store's current binding for *binding*'s channel and team, else *binding*."""
    from kiro_crew.slack.code_channels.store import store

    try:
        stored = await asyncio.to_thread(store().get_binding, str(binding.channel_id or ""))
    except Exception:
        return binding
    if stored is None or stored.team_id != binding.team_id:
        return binding
    return stored


def _find_slot(state: Any, session_key: str) -> Any | None:
    """The dashboard slot for a slot key or a linked/effective session key."""
    if state is None or not session_key:
        return None
    slots = getattr(state, "_slots", {}) or {}
    slot = slots.get(session_key)
    if slot is None and hasattr(state, "get_linked_slot"):
        slot = state.get_linked_slot(session_key)
    if slot is None:
        from kiro_crew.dashboard.chat_utils import effective_session_key

        slot = next(
            (s for s in list(slots.values()) if effective_session_key(s) == session_key),
            None,
        )
    return slot


def dashboard_project_reader(state_getter: Callable[[], Any]) -> ProjectReader:
    """A :data:`ProjectReader`: the project a dashboard session currently has."""

    async def _read(session_key: str) -> str:
        slot = _find_slot(state_getter(), session_key)
        return str(getattr(slot, "project", "") or "") if slot is not None else ""

    return _read


def dashboard_project_setter(state_getter: Callable[[], Any]) -> ProjectSetter:
    """A :data:`ProjectSetter` that applies the dashboard's own ``set_project`` path.

    The same function the ``set_project`` MCP directive runs: sensitive-path and
    data-home-overlap refusals, recent-projects bookkeeping, and the deferred
    session reset that makes the next turn cold-start in the new directory.
    ``session_key`` may be a slot key or a linked/effective session key.
    """

    async def _set(session_key: str, path: str) -> bool:
        state = state_getter()
        slot = _find_slot(state, session_key)
        if slot is None:
            return False
        current = str(getattr(slot, "project", "") or "")
        same = await asyncio.to_thread(lambda: os.path.realpath(current) == os.path.realpath(path))
        if same:
            return True
        from kiro_crew.dashboard.session_directive_apply import _set_project

        where = f"session={session_key} project={path}"
        try:
            result = await _set_project(state, slot, {"project": path})
        except Exception as exc:  # _DirectiveDenied: a refused path
            logger.warning("code channel: session project not moved to worktree: %s", exc)
            _audit("code_channel_session_project", "denied", where, str(exc)[:200])
            return False
        if str(result).startswith("Error"):
            _audit("code_channel_session_project", "denied", where, str(result)[:200])
            return False
        _audit("code_channel_session_project", "allowed", where)
        return True

    return _set


class WorkspaceService(BoardCache, CodeTab, WorkerPrs, WorkerStatus):
    """Owns every code channel's workspace. One instance per gateway."""

    def __init__(
        self,
        client: Callable[[], Any],
        *,
        store: WorkspaceStore | None = None,
        set_project: ProjectSetter | None = None,
        project_of: ProjectReader | None = None,
        find_pr: PrFinder = find_pull_request,
        find_pr_number: PrFinder = pull_request_by_number,
        create_folder: folders.FolderCreator = folders.create_channel_folder,
        read_board: BoardReader | None = None,
        publish_board: BoardPublisher | None = None,
        clock: Callable[[], float] | None = None,
        extras: BarExtras | None = None,
    ) -> None:
        #: Returns the core's ``CodeChannelsClient`` (``None`` before Slack connects).
        self._client = client
        #: The bar's channel actions and dashboard link (``None``: repo/branch/PR only).
        self._extras = extras
        self._create_folder = create_folder
        self._watch: asyncio.Future[None] | None = None
        #: Per channel: ``slot key -> (turn running, turn generation)`` at the last
        #: watch pass.
        self._seen: dict[str, dict[str, tuple[bool, int]]] = {}
        #: Per channel: the status the watcher last set for its workers.
        self._working: dict[str, str] = {}
        #: Per channel: until when (monotonic) the watcher leaves that status alone,
        #: because its board was dropped only while the sharing reading was re-read.
        self._status_hold: dict[str, float] = {}
        #: Per channel: the conductor slot the watch last followed (cleared on forget).
        self._conductor_of: dict[str, str] = {}
        #: Per channel: status hand-backs Slack refused in a row (see _status_gave_up).
        self._status_failures: dict[str, int] = {}
        #: Per channel: the conductor slot's turn generation at the last watch pass.
        self._conductor_gen: dict[str, int] = {}
        self._crowded: set[str] = set()
        self._store = store or WorkspaceStore()
        self._set_project = set_project
        self._project_of = project_of
        self._find_pr = find_pr
        self._find_pr_number = find_pr_number
        #: ``worker project folder -> (read at, repository)`` (see _foreign_workers).
        self._project_repos: dict[str, tuple[float, RepoRef | None]] = {}
        #: ``(host, repo slug, branch, number) -> (read at, lookup)`` for worker PRs.
        self._worker_prs: dict[tuple[str, str, str, int], tuple[float, PrLookup]] = {}
        #: See :class:`~.code_tab.CodeTab`: the withdraw backoff, and who was told.
        self._withdraw_wait: dict[str, tuple[float, float]] = {}
        self._withdraw_told: set[str] = set()
        #: ``channel key -> whether the last pass's Code tab is up`` (``show_code_tab``).
        self._diff_up: dict[str, bool] = {}
        #: Per channel whose owed Code tab the board's scope (or Off / Review)
        #: refuses: when the watch arms its next takedown pass, and the wait after.
        self._takedown_retry: dict[str, tuple[float, float]] = {}
        self._read_board = read_board
        self._publish_board = publish_board
        self._clock = clock or time.monotonic
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: dict[str, asyncio.Future[None]] = {}
        self._binds: dict[str, asyncio.Future[WorkspaceRecord | None]] = {}
        self._again: set[str] = set()
        self._again_delay: dict[str, float] = {}
        #: The newest binding a trigger handed :meth:`schedule_refresh`, per channel:
        #: each pass refreshes it, not the first trigger's (a rebind meanwhile).
        self._latest_binding: dict[str, Any] = {}
        #: Channels with a conductor-turn refresh pending (as opposed to board-only).
        self._full: set[str] = set()
        #: When each channel's own PR was last read (monotonic), for :data:`_PR_TTL_LIVE`.
        self._channel_pr_read: dict[str, float] = {}
        #: The last board each channel read (the watch's status reads it between
        #: refreshes).
        self._boards: dict[str, BoardSnapshot] = {}
        #: The conductor session each cached board was read for (see _cached_board).
        self._board_owner: dict[str, str] = {}
        #: When each channel's board was last read and published (monotonic).
        self._board_refreshed: dict[str, float] = {}
        #: The keys of the bar each channel last built (what the agent's tool reports).
        self._bar_base_keys: dict[str, list[str]] = {}
        #: Channels whose bound session has a turn running (the bar's Stop).
        self._turning: set[str] = set()
        #: The bar state each channel last published from, so a turn start can
        #: add Stop without a git read.
        self._bar_states: dict[str, BarState] = {}
        #: The digest of the bar each channel's last successful send carried: what
        #: Slack shows, whichever publisher (refresh or turn start) sent it.
        self._sent_bar: dict[str, str] = {}
        #: One bar send per channel at a time (publishing.send_bar). Never dropped
        #: (as ``_locks``): a send still holding it would race a new lock's send.
        self._bar_send_locks: dict[str, asyncio.Lock] = {}

    def _lock(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock

    # ── bind ────────────────────────────────────────────────────────────────

    async def ensure(
        self, binding: Any, *, strict: bool = False, bar: bool = True
    ) -> WorkspaceRecord | None:
        """Make (or reuse) the channel's workspace and publish its context bar.

        The bind itself (worktree creation, which can take a while on a large
        repository) runs as ONE task per channel, shielded from the caller: a
        caller that times out or is cancelled leaves it running, and the next
        caller joins it instead of starting a second ``git worktree add``.

        None when the gate is shut or there is no channel. A setup failure is
        logged and also answers None, unless ``strict``: then it is raised, so
        a caller can tell "no workspace wanted" from "the workspace failed".
        ``bar=False`` skips the bar (:meth:`plan_session`'s stand-in passes no write fence).
        """
        team, channel = str(binding.team_id or ""), str(binding.channel_id or "")
        if not channel or not _gate_open():
            return None
        key = f"{team}:{channel}"
        try:
            async with self._lock(key):
                if await asyncio.to_thread(_stamped_archived, channel):
                    # Every path to a workspace comes through here (a bind, a
                    # message, a turn's start or end, a resume): an archived
                    # channel gets no tree back, or the one its Archive removed
                    # would be cut again and orphaned (no cleanup runs after).
                    return None
                record = await asyncio.to_thread(self._store.get, team, channel)
                fresh = record is None or not await asyncio.to_thread(
                    self._record_matches, record, binding
                )
                task = self._binds.get(key) if fresh else None
                if fresh and task is None:
                    task = asyncio.ensure_future(self._bind_and_store(binding, key))
                    self._binds[key] = task
                    task.add_done_callback(self._bind_done(key))
            if task is not None:
                record = await asyncio.shield(task)
            if record is None:
                return None
            if (
                not fresh
                and record.worktree
                and record.pointed_session != str(getattr(binding, "session_key", "") or "")
            ):
                await self._point_once(binding, key)  # a replacement session
            session = str(getattr(binding, "session_key", "") or "")
            if session and record.session_key != session:
                # The bar's session actions (Stop, the dashboard link) follow the
                # live binding whatever the worktree: a record made before its
                # session existed (plan_session), or one with no tree to point
                # (a non-git project), would otherwise never learn it. The cached
                # bar was built for the session the record carried, so it goes
                # whoever writes the new one (_point_once above, or here). Like
                # the pointing mark, this is bookkeeping: an unwritable store
                # never fails the turn (the next ensure tries again).
                try:
                    async with self._lock(key):
                        self._bar_states.pop(key, None)
                        current = await asyncio.to_thread(self._store.get, team, channel)
                        if current is not None and current.session_key != session:
                            current.session_key = session
                            await asyncio.to_thread(self._store.put, current)
                        if current is not None:
                            record = current
                except Exception:
                    logger.warning(
                        "code channel %s: session not recorded on the workspace",
                        channel,
                        exc_info=True,
                    )
        except Exception:
            if strict:
                raise
            logger.warning("code channel %s: workspace setup failed", channel, exc_info=True)
            return None
        # The bar is set at bind; turn ends keep it current. A turn start on a
        # known channel costs no git or Slack call. The bar is cosmetic: its
        # failure is logged and never fails the workspace it describes.
        try:
            due = bar and (fresh or not record.bar_hash)
            if due and not await asyncio.to_thread(_archived, binding):
                async with self._lock(key):
                    current = await asyncio.to_thread(self._store.get, team, channel)
                    if current is not None:
                        before = (current.bar_hash, current.slack_off)
                        await self._publish_bar(current, binding)
                        if (current.bar_hash, current.slack_off) != before:
                            await asyncio.to_thread(self._store.put, current)
                        record = current
        except Exception:
            logger.warning("code channel %s: context bar not published", channel, exc_info=True)
        return record

    def _bind_done(self, key: str) -> Callable[[asyncio.Future[Any]], None]:
        def _done(_task: asyncio.Future[Any]) -> None:
            self._binds.pop(key, None)

        return _done

    async def _bind_and_store(self, binding: Any, key: str) -> WorkspaceRecord | None:
        """The one bind for a channel, stored under the channel's lock."""
        record = await self._bind(binding)
        async with self._lock(key):
            current = await asyncio.to_thread(self._store.get, record.team_id, record.channel_id)
            if not record.worktree and record.worktree_skipped not in _SETTLED_SKIPS:
                # Attempts count per project: a new project starts its own.
                same = current is not None and (current.project_dir, current.resolved_project) == (
                    record.project_dir,
                    record.resolved_project,
                )
                record.bind_attempts = (current.bind_attempts if current and same else 0) + 1
            if current is not None and record.worktree and current.worktree == record.worktree:
                # The same tree re-adopted (a repaired or re-pointed record): its
                # folder, the session already pointed and the open tab carry over.
                for name in _ADOPTED_FIELDS:
                    setattr(record, name, getattr(current, name))
            elif current is not None:
                # Another tree: its diff is published afresh (diff_hash stays
                # empty), but the tab it replaces or removes is the channel's.
                for name in _CHANNEL_FIELDS:
                    setattr(record, name, getattr(current, name))
            try:
                await asyncio.to_thread(self._store.put, record)
            except Exception:
                if record.worktree or record.worktree_skipped not in _SETTLED_SKIPS:
                    raise  # a tree to point, or an attempt to count: the write matters
                # A settled skip is the answer either way: unrecorded, it is
                # decided again next turn, and this turn runs in its project.
                logger.warning("code channel %s: workspace not recorded", key, exc_info=True)
        # Point the session ONCE, from the bind that made the worktree: a later
        # turn start never moves it again, so a project the user picks afterwards
        # holds and no mid-conversation reset is ever armed by this package.
        if record.worktree:
            await self._point_once(binding, key)
        return record

    async def _point_once(self, binding: Any, key: str) -> None:
        """Point ``binding``'s session at the worktree unless that session already was.

        Keyed by session: the bind's own session is pointed once, and a
        replacement session that later takes over the channel is pointed once
        too, while a project either session's user picks afterwards holds.
        """
        session = str(getattr(binding, "session_key", "") or "")
        team, channel = str(binding.team_id or ""), str(binding.channel_id)
        record = await asyncio.to_thread(self._store.get, team, channel)
        if record is None or not record.worktree or not session:
            return
        if record.pointed_session == session:
            return
        if not await self._point_session(binding, record):
            return
        # The session runs in the tree now. Recording that is bookkeeping: an
        # unwritten mark only re-points the same session to the same tree later.
        try:
            async with self._lock(key):
                current = await asyncio.to_thread(self._store.get, team, channel)
                if current is not None:
                    current.pointed_session = session
                    current.session_key = session
                    await asyncio.to_thread(self._store.put, current)
        except Exception:
            logger.warning("code channel %s: pointed session not recorded", channel, exc_info=True)

    @staticmethod
    def _record_matches(record: WorkspaceRecord, binding: Any) -> bool:
        """Whether ``record`` still describes ``binding``'s project.

        A binding that reports the session's CURRENT project names the worktree
        (or a directory in it) once the session was pointed there; that is the
        same workspace, not a new project to cut another worktree from.
        """
        project = str(getattr(binding, "project_dir", None) or "")
        if record.worktree_skipped == REPAIRED:
            return False  # its stored base was malformed: rebind to re-derive it
        if record.worktree and not os.path.isdir(record.worktree):
            return False
        if (
            not record.worktree
            and record.worktree_skipped not in _SETTLED_SKIPS
            and record.bind_attempts < _MAX_BIND_ATTEMPTS
        ):
            return False  # a git error, not a property of the project: try again
        if record.project_dir == project:
            return True
        if not (record.worktree and project):
            return False
        tree = os.path.realpath(record.worktree)
        real = os.path.realpath(project)
        return real == tree or real.startswith(tree.rstrip(os.sep) + os.sep)

    async def _session_project(self, binding: Any) -> str:
        """The project the bound session was created with ("" when unknown).

        A binding with no project of its own still runs its session SOMEWHERE
        (the dashboard's default project, else the workspace directory); when
        that is a git repository, two channels would otherwise share its checkout.
        """
        if self._project_of is None:
            return ""
        key = str(getattr(binding, "session_key", "") or "")
        if not key:
            return ""
        try:
            return str(await self._project_of(key) or "")
        except Exception:
            logger.debug("code channel: session project unreadable", exc_info=True)
            return ""

    async def _bind(self, binding: Any) -> WorkspaceRecord:
        team, channel = str(binding.team_id or ""), str(binding.channel_id)
        raw_project = str(getattr(binding, "project_dir", None) or "")
        project = raw_project or await self._session_project(binding)
        record = WorkspaceRecord(
            team_id=team,
            channel_id=channel,
            session_key=str(getattr(binding, "session_key", "") or ""),
            project_dir=raw_project,
            resolved_project=project,
        )
        if not project:
            record.worktree_skipped = "no_project"
            return record
        title = str(getattr(binding, "title", "") or getattr(binding, "name", "") or "")
        branch = git_ops.channel_branch(title, team, channel)
        recovered: tuple[str, str] | None = None
        try:
            project_real = await asyncio.to_thread(os.path.realpath, project)
            if not await asyncio.to_thread(os.path.isdir, project_real):
                # The session's project is gone. When it was this channel's own
                # worktree (removed by hand, its branch kept), the checkout the
                # tree was cut from is the project, and the tree is cut again.
                recovered = await asyncio.to_thread(
                    _removed_channel_tree, channel, project_real, branch
                )
                if recovered is None:
                    record.worktree_skipped = "project_missing"
                    return record
                project_real = recovered[0]
            root, refusal, git_line = await asyncio.to_thread(
                git_ops.toplevel_or_refusal, project_real
            )
        except git_ops.SandboxUnavailable as exc:
            record.worktree_skipped = "sandbox_unavailable"
            _audit("code_channel_worktree", "denied", f"channel={channel}", str(exc)[:200])
            return record
        except (subprocess.TimeoutExpired, OSError) as exc:
            return _git_failed(record, exc, f"channel={channel} project={project}")
        if not root:
            # git's reason, so /create-pr can name it. Redact the whole line, then
            # clip: a clip first can cut a credential URL before redaction sees it.
            record.worktree_skipped = "not_a_repo" if refusal == "not_a_git_repository" else refusal
            _audit(
                "code_channel_worktree",
                "denied",
                f"channel={channel} project={project}",
                f"{record.worktree_skipped}: {redact_via_context(git_line)[:300]}",
            )
            return record
        rel = recovered[1] if recovered is not None else os.path.relpath(project_real, root)
        record.subdir = "" if rel == "." else rel
        # A record rebuilt while the session already runs in the channel's
        # worktree sees that worktree as the top level. The checkout it was cut
        # from is remembered on the binding (the gateway's own write, in the
        # fenced store), never inferred from git's layout, and is used only
        # when the gate confirms the top level as this channel's tree of it.
        top = root
        try:
            root = await asyncio.to_thread(_remembered_root, channel, root, branch, team)
        except git_ops.SandboxUnavailable as exc:
            record.worktree_skipped = "sandbox_unavailable"
            _audit("code_channel_worktree", "denied", f"channel={channel}", str(exc)[:200])
            return record
        except (subprocess.TimeoutExpired, OSError) as exc:
            return _git_failed(record, exc, f"channel={channel} project={project}")
        record.repo_root = root
        if await asyncio.to_thread(is_sensitive_path, root):
            record.worktree_skipped = "sensitive_path"
            _audit(
                "code_channel_worktree",
                "denied",
                f"channel={channel} root={root}",
                "sensitive path",
            )
            return record
        made: git_ops.CreatedWorktree | str
        try:
            if root != top:
                # The remembered root confirmed ``top`` as this channel's tree:
                # adopt it as it stands (its HEAD may be off the channel branch).
                made = await asyncio.to_thread(git_ops.adopt_confirmed_worktree, root, top, branch)
            else:
                # The route's own lock: a create can now delete a recorded leftover
                # at the derived path, so it must not run beside a dashboard create
                # for the same repository.
                async with git_ops.repo_lock(root):
                    made = await asyncio.to_thread(git_ops.create_or_adopt_worktree, root, branch)
        except git_ops.SandboxUnavailable as exc:
            record.worktree_skipped = "sandbox_unavailable"
            _audit(
                "code_channel_worktree", "denied", f"channel={channel} root={root}", str(exc)[:200]
            )
            return record
        except (subprocess.TimeoutExpired, OSError) as exc:
            return _git_failed(record, exc, f"channel={channel} root={root} branch={branch}")
        if isinstance(made, str):
            refused = isinstance(made, git_ops.WorktreeRefused)
            # A refusal is settled (no retry could pass): the session runs in its
            # project at once, instead of each turn being refused until the
            # attempts run out. Any other reason is a git error, retried.
            record.worktree_skipped = WORKTREE_REFUSED if refused else str(made)
            _audit(
                "code_channel_worktree",
                "denied" if refused else "error",
                f"channel={channel} root={root} branch={branch}",
                str(made),
            )
            return record
        record.worktree, record.branch = made.path, made.branch
        record.base_sha, record.base_ref = made.base_sha, made.base_ref
        await asyncio.to_thread(_remember_root, channel, root, made.path, branch, team)
        _audit(
            "code_channel_worktree",
            "allowed",
            f"channel={channel} root={root} branch={branch} path={made.path} adopted={made.adopted}",
        )
        return record

    def _session_dir(self, record: WorkspaceRecord) -> str:
        if not record.worktree:
            return ""
        path = os.path.join(record.worktree, record.subdir) if record.subdir else record.worktree
        return path if os.path.isdir(path) else record.worktree

    async def _point_session(self, binding: Any, record: WorkspaceRecord) -> bool:
        """Point the bound session at the worktree; True when it now runs there."""
        target = await asyncio.to_thread(self._session_dir, record)
        if not target or self._set_project is None:
            return False
        key = str(getattr(binding, "session_key", "") or record.session_key)
        if not key:
            return False
        applied = await self._set_project(key, target)
        if not applied:
            logger.info("code channel %s: session %s kept its project", record.channel_id, key)
        return applied

    # ── the channel's folder and the sessions working in it ─────────────────

    async def plan_session(
        self,
        state: Any,
        *,
        channel_id: str,
        team_id: str,
        title: str,
        channel_name: str,
        project_dir: str,
        parent_folder_id: str,
    ) -> tuple[str, str] | None:
        """Before the channel's session exists: its worktree, and a folder for it.

        Returns ``(folder_id, session_project)`` — the channel's own folder,
        nested under ``parent_folder_id`` with the worktree as its project, and
        the directory the session should start in — or ``None`` when the
        channel gets no worktree (no git project, gate shut, a refusal). The
        session created in that folder starts in the worktree, and so does every
        session later filed under it, a conductor's workers included.
        """
        pending = SimpleNamespace(
            team_id=team_id,
            channel_id=channel_id,
            session_key="",
            project_dir=project_dir,
            title=title,
        )
        record = await self.ensure(pending, bar=False)
        if record is None or not record.worktree:
            return None
        session_dir = await asyncio.to_thread(self._session_dir, record)
        name = folders.folder_name(channel_name, title, channel_id)
        folder_id = await self._create_folder(state, parent_folder_id, name, session_dir)
        if not folder_id:
            return None
        key = f"{team_id}:{channel_id}"
        async with self._lock(key):
            current = await asyncio.to_thread(self._store.get, team_id, channel_id)
            if current is not None:
                current.folder_id = folder_id
                await asyncio.to_thread(self._store.put, current)
        return folder_id, session_dir

    def start_watch(self, state_getter: Callable[[], Any]) -> None:
        """Watch the sessions filed in every channel's folder (idempotent).

        A conductor's workers run in their own sessions, so the bound session's
        turn hooks never see their turns end. Every :data:`_WATCH_SECS` the
        watcher reads which sessions are filed under each channel's folder or
        run in its worktree, and whether a turn is running in them; a turn that ended
        schedules the same refresh a bound turn does, a turn that started does
        too (debounced) for a channel with a work board, and while only workers
        are running the channel shows Slack's working status.
        """
        if self._watch is not None and not self._watch.done():
            return

        async def _loop() -> None:
            while True:
                await asyncio.sleep(_WATCH_SECS)
                try:
                    await self.watch_tick(state_getter())
                except Exception:
                    logger.warning("code channel folder watch failed", exc_info=True)

        # A fresh context: the loop outlives the turn that started it, so it must
        # not inherit that turn's write fence (the status driver would tie its
        # writes to a turn that has ended).
        self._watch = asyncio.get_running_loop().create_task(_loop(), context=contextvars.Context())

    async def watch_tick(self, state: Any) -> None:
        """One pass of :meth:`start_watch` over every bound channel.

        Two kinds of session are watched per channel. The sessions filed in its
        folder (the channel's worktree is theirs, so their turns change the diff).
        And the conductor's WORKERS, by lineage, wherever they are filed and
        whatever worktree they run in: the code-channel store's worker records
        for the bound session plus every session the channel's last board names
        (one level only: a worker's own sessions are in neither). A worker that
        started fresh from main in its own worktree is still on the board and in
        the channel's status.
        """
        if state is None:
            return
        if not _gate_open():
            # Code channels were switched off: nothing is watched any more, so
            # nothing the watch set may outlive it (status, sidebar aggregate).
            for key in sorted(self._known_channels()):
                await self._forget_channel(key, state)
            return
        bound = await asyncio.to_thread(_bindings_by_channel)
        live: set[str] = set()
        for record in await asyncio.to_thread(self._store.all):
            # The channel's stored binding, not a stand-in: the board's scope
            # check reads its archive stamp and anchor. An unbound or archived
            # channel is not watched (and is forgotten below).
            binding = bound.get(record.channel_id)
            if binding is None or binding.archived_at:
                continue
            if await asyncio.to_thread(_archived, record):
                continue  # Slack refuses every write there until it is unarchived
            if not _activation_admits(binding):
                # Off or Review: the watch writes nothing there. It is forgotten
                # below, which only hands back the one status the watch itself set.
                # A tab that may carry helper agents is owed its takedown: the
                # watch arms a pass while the flag is on disk (not while Slack
                # turned the channel's views off), backing off, so a broken retry
                # chain (a timer let go, an archive, a restart) is picked up again.
                self._arm_takedown(record, binding)
                continue
            # The same while the channel is On but the board's scope refuses it:
            # the obligation is on disk, whatever the board message or the
            # workers do.
            refused = record.diff_workers and not self._board_still_admitted(binding)
            self._arm_takedown(record, binding, refused=refused)
            # A ``slack_off`` record (Slack refused its bar or Code tab) is still
            # watched: only those two writes check it, while its board keeps
            # publishing, so its workers' turns must still refresh it.
            if binding.session_key and binding.session_key != record.session_key:
                # The record learns a replacement session only when it points
                # a worktree at it; the binding names the current conductor.
                record = replace(record, session_key=binding.session_key)
            key = record.key
            live.add(key)
            if record.session_key:
                self._conductor_of[key] = record.session_key
            # The cached board decides the status and the workers watched: a
            # channel that turned shared since loses it here, within one pass
            # (a Stop does not: the helper agents can run again), not only at
            # its next refresh, which is armed now so the board comes back as
            # soon as the scope admits it again.
            if self._drop_board_unless_admitted(binding, key):
                self.schedule_refresh(binding, delay=BOARD_DEBOUNCE_SECS)
            if record.worktree and not record.folder_id:
                # A record rebuilt after it was lost has no folder: find it again
                # (the base's recovery). A channel with none is still watched by
                # its workers' lineage below.
                await self._recover_folder(state, record)
            folder = (
                await asyncio.to_thread(
                    folders.sessions_in,
                    folders.live_slots(state),
                    folders.subtree_ids(state, record.folder_id),
                    record.worktree,
                )
                if record.worktree
                else {}
            )
            workers = self._lineage_of(state, record)
            seen = {**workers, **folder}
            observed = key in self._seen
            before = self._seen.get(key, {})
            self._seen[key] = seen
            now = {k: run for k, (run, _gen) in seen.items()}
            ended = [k for k, entry in seen.items() if _turn_ended(before.get(k), entry, observed)]
            # A session that vanished since the last pass, running or idle: an
            # idle worker the owner closed must leave the board too (an idle
            # board has no backstop to notice it).
            ended += [k for k in before if k not in seen]
            started = [
                k for k, entry in seen.items() if _turn_started(before.get(k), entry, observed)
            ]
            channel = binding
            if ended:
                self.schedule_refresh(channel)
            elif started and (self._cached_board(key) is not None or workers):
                # A worker picked work up: the channel's work board shows it.
                self.schedule_refresh(channel, delay=BOARD_DEBOUNCE_SECS)
            elif not observed and await self._has_board(record):
                # The first pass since the gateway started: a board it posted
                # before the restart is read again, which re-arms the backstop.
                self.schedule_refresh(channel, delay=BOARD_DEBOUNCE_SECS)
            elif self._board_due(key, workers):
                self.schedule_refresh(channel, delay=BOARD_DEBOUNCE_SECS)
            running = sorted(k for k, (run, _gen) in folder.items() if run)
            if len(running) > 1 and key not in self._crowded:
                self._crowded.add(key)
                logger.warning(
                    "code channel %s: %d sessions running in one worktree at once (%s); "
                    "its workers should take turns",
                    record.channel_id,
                    len(running),
                    ", ".join(running),
                )
            elif len(running) <= 1:
                self._crowded.discard(key)
            # A folderless channel's watch holds only workers: the conductor's
            # own running turn still owns the status (it shows Slack's Stop).
            conductor = _find_slot(state, record.session_key)
            if record.session_key:
                now.setdefault(record.session_key, bool(getattr(conductor, "turn_running", False)))
            self._note_conductor_turns(key, conductor)
            if not self._board_still_admitted(binding):
                # The board's scope refuses this channel (shared, relinked ...):
                # the conductor's workers, known by lineage, drive no status
                # there. What the watch set for them is handed back by
                # _worker_status, never over the conductor's own running turn.
                # Lineage decides, not location: a worker filed in the channel's
                # folder at creation is still the conductor's worker.
                now = {k: run for k, run in now.items() if k not in workers}
                # The cached board's waiting rows must not set ``suspended`` either
                # (the scope can refuse here after admitting it earlier this pass).
                self._forget_board(key, binding.channel_id)
                if not _sharing_unknown(binding.channel_id):
                    self._status_hold.pop(key, None)  # a confirmed refusal holds nothing
            await self._worker_status(record, now)
        # Archived, unbound or Slack-refused channels: whatever the watch set for
        # them (status, caches, timers, the sidebar aggregate) is let go.
        for key in sorted(self._known_channels() - live):
            await self._forget_channel(key, state)

    def _arm_takedown(self, record: WorkspaceRecord, binding: Any, *, refused: bool = True) -> None:
        """Arm a pass for *record*'s owed Code tab, at most once per backoff.

        Only while a tab that may carry helper agents is owed (``diff_workers``),
        the board is *refused* there, and Slack has not turned the channel's
        views off (nothing could be sent; the rebind that clears it takes over).
        """
        from kiro_crew.slack.code_channels.workspace.code_tab import (
            WITHDRAW_BACKOFF_MAX_SECS,
            WITHDRAW_BACKOFF_SECS,
        )

        key = record.key
        if not (record.diff_workers and refused and not record.slack_off):
            self._takedown_retry.pop(key, None)
            return
        now = self._clock()
        due, wait = self._takedown_retry.get(key, (0.0, WITHDRAW_BACKOFF_SECS))
        if now < due:
            return
        self._takedown_retry[key] = (now + wait, min(wait * 2, WITHDRAW_BACKOFF_MAX_SECS))
        self.schedule_refresh(binding)

    def _known_channels(self) -> set[str]:
        """Every channel the watch holds state for."""
        return (
            set(self._seen)
            | set(self._boards)
            | set(self._working)
            | set(self._status_hold)
            | set(self._conductor_of)
            | set(self._channel_pr_read)
            | set(self._conductor_gen)
        )

    async def _forget_channel(self, key: str, state: Any) -> None:
        """Let go of everything the watch holds for a channel it stops watching.

        A status the watch set (``processing`` / ``suspended``) is handed back as
        ``active`` once, the conductor slot's ``work_aggregate`` is cleared, and
        the board package's per-channel triggers, timers and publish state go too.
        Never raises.
        """
        channel = key.split(":", 1)[1] if ":" in key else key
        for table in (
            self._seen,
            self._boards,
            self._board_owner,
            self._board_refreshed,
            self._status_hold,
            self._channel_pr_read,
            self._conductor_gen,
            self._bar_base_keys,
            self._bar_states,
            self._sent_bar,
        ):
            table.pop(key, None)
        self._crowded.discard(key)
        conductor = self._conductor_of.get(key, "")
        if key in self._working:
            slot = _find_slot(state, conductor) if conductor else None
            if bool(getattr(slot, "turn_running", False)):
                # The conductor's own live turn owns the status now: leave it.
                self._working.pop(key, None)
                self._status_failures.pop(key, None)
            elif await _set_status(channel, "active"):
                self._working.pop(key, None)
                self._status_failures.pop(key, None)
            elif self._status_gave_up(key):
                self._working.pop(key, None)
            # Otherwise kept (with its conductor): the next pass hands it back again.
        if key not in self._working:
            self._conductor_of.pop(key, None)
            self._status_failures.pop(key, None)
        try:
            from kiro_crew.slack.code_channels import board as board_pkg

            board_pkg.clear_aggregate(state, conductor)
            board_pkg.forget_channel(channel)
        except Exception:
            logger.debug("code channel %s: board state not forgotten", channel, exc_info=True)

    async def _recover_folder(self, state: Any, record: WorkspaceRecord) -> bool:
        """A record rebuilt after it was lost has no ``folder_id`` (only
        :meth:`plan_session` sets it): find the channel's folder again, the one
        whose project is the channel's tree, and store it. True when found."""
        session_dir = await asyncio.to_thread(self._session_dir, record)
        if not session_dir:
            return False
        snapshot = list(getattr(state, "_folders", None) or ())
        folder_id = await asyncio.to_thread(folders.folder_for_project, snapshot, session_dir)
        if not folder_id:
            return False
        async with self._lock(record.key):
            current = await asyncio.to_thread(self._store.get, record.team_id, record.channel_id)
            if current is None or current.worktree != record.worktree:
                return False
            if not current.folder_id:
                current.folder_id = folder_id
                try:
                    await asyncio.to_thread(self._store.put, current)
                except OSError:
                    logger.warning(
                        "code channel %s: folder not stored", record.channel_id, exc_info=True
                    )
                    return False
            record.folder_id = current.folder_id
        return True

    @property
    def store(self) -> WorkspaceStore:
        """The service's record store (one lock for every writer of it)."""
        return self._store

    async def republish_bar(self, binding: Any) -> str | None:
        """Publish the context bar now (the agent changed its own items).

        Returns ``""`` when the bar is current, a Slack error code (or
        ``publish_failed``) when it is not, and ``None`` when there is no
        workspace record to publish from (the caller publishes the agent's items).
        """
        return await publishing.republish_bar(self, binding)

    def _write_fence(self, binding: Any, *, board: bool) -> Callable[[], bool] | None:
        return publishing.write_fence(self, binding, board=board)

    def _forget_board(self, key: str, channel_id: str, *, hold: bool = True) -> bool:
        """Drop the channel's cached board; True when there was one.

        When the only doubt is a sharing reading gone stale (it is re-read on the
        refusal), the status the watch set for the board's workers is held for
        up to :data:`BOARD_BACKSTOP_SECS` rather than dropped and set again.
        ``hold=False`` (the conductor was replaced: not a sharing doubt) arms none.
        """
        had = self._boards.pop(key, None) is not None
        self._board_owner.pop(key, None)
        self._board_refreshed.pop(key, None)
        if hold and had and key in self._working and _sharing_unknown(channel_id):
            self._status_hold.setdefault(key, self._clock() + BOARD_BACKSTOP_SECS)
        return had

    @contextlib.asynccontextmanager
    async def channel_quiet(self, team_id: str, channel_id: str) -> AsyncIterator[None]:
        """Hold the channel's lock with no bind in flight (the archive's cleanup).

        A bind still cutting the worktree is waited for first (bounded), so the
        cleanup sees what it made; a refresh in flight finishes before the lock
        is granted.
        """
        key = f"{team_id}:{channel_id}"
        for _ in range(2):
            bind = self._binds.get(key)
            if bind is None:
                break
            await asyncio.wait({bind}, timeout=_QUIET_WAIT_SECS)
        async with self._lock(key):
            yield

    async def on_turn_start(self, binding: Any, _event: Any = None) -> None:
        """Turn-start hook: make sure the workspace exists before the model runs.

        Admitted at the stop fence: a Stop during it leaves its bar and diff
        writes unsent (``SurfaceClient._call``); the tree itself is still cut.
        The bar gains Stop while the turn runs, rebuilt from its last state (no
        git read); a fresh channel's first bar already carries it.
        """
        from kiro_crew.slack.code_channels import surface

        self._forget_worker_status(binding)
        self._turning.add(f"{binding.team_id or ''}:{binding.channel_id or ''}")
        token = surface.admit()
        try:
            await self.ensure(binding)
            try:
                await self._turn_bar(binding)
            except Exception:
                logger.debug("code channel %s: Stop not shown", binding.channel_id, exc_info=True)
        finally:
            surface.release(token)

    async def on_turn_end(self, binding: Any, _event: Any = None) -> None:
        """Turn-end hook: schedule :meth:`refresh` and return at once.

        A diff of a large tree and two ``gh`` reads can outlast the core's hook
        timeout, and the turn must not wait on Slack views. One refresh runs per
        channel at a time; a turn ending while one runs queues exactly one rerun,
        so the last turn's state is always what gets published (without Stop). A
        turn that was stopped schedules no refresh: Slack's Stop silences the rest
        of that turn. Only the Stop item its start added comes off, one bar send
        from the bar's last state in a pass of its own (``surface.own_pass``),
        else an idle channel would keep offering Stop.
        """
        from kiro_crew.slack.code_channels import surface

        self._forget_worker_status(binding)
        self._turning.discard(f"{binding.team_id or ''}:{binding.channel_id or ''}")
        if not surface.channel_stopped(str(binding.channel_id or "")):
            self.schedule_refresh(binding)
            return
        with surface.own_pass():
            try:
                await self._turn_bar(binding)
            except Exception:
                logger.debug("code channel %s: Stop not cleared", binding.channel_id, exc_info=True)

    def schedule_refresh(self, binding: Any, *, delay: float = 0.0) -> None:
        """Run :meth:`refresh` for the channel soon; coalesces with one in flight.

        *delay* is a debounce: the first run waits that long, so the triggers
        that arrive together (several workers reporting at once) share it.
        """
        key = f"{binding.team_id or ''}:{binding.channel_id or ''}"
        self._latest_binding[key] = binding
        if delay <= 0:
            self._full.add(key)  # a turn end: re-read the channel's own PR
        if key in self._tasks:
            self._again.add(key)
            # A rerun keeps the longest debounce asked of it, so a burst of
            # starts, approvals and ledger moves mid-refresh costs one more pass.
            self._again_delay[key] = max(self._again_delay.get(key, 0.0), delay)
            return

        async def _run() -> None:
            try:
                wait = delay
                while True:
                    if wait > 0:
                        await asyncio.sleep(wait)
                    self._again.discard(key)
                    # This pass absorbs every trigger so far, their debounce too.
                    self._again_delay.pop(key, None)
                    full = key in self._full
                    self._full.discard(key)
                    # The channel's binding as the store holds it now, else the
                    # newest trigger's: the scope check refuses a stale one, so a
                    # rebind mid-loop (or a late trigger carrying the old copy)
                    # must not drop every rerun.
                    current = await _stored_binding(self._latest_binding.get(key, binding))
                    if full:
                        await self.refresh(current)
                    else:
                        await self.refresh(current, recheck_pr=False)
                    if key not in self._again:
                        return
                    wait = self._again_delay.pop(key, 0.0)
            finally:
                self._tasks.pop(key, None)
                self._again_delay.pop(key, None)
                self._latest_binding.pop(key, None)

        self._tasks[key] = asyncio.ensure_future(_run())

    async def drain(self) -> None:
        """Wait for every scheduled refresh (shutdown, tests)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)

    def bar_base_keys(self, team_id: str, channel_id: str) -> list[str] | None:
        """The keys the workspace's own bar items took at the last bar build, or ``None``."""
        keys = self._bar_base_keys.get(f"{team_id}:{channel_id}")
        return list(keys) if keys is not None else None

    async def _board_for(self, binding: Any) -> BoardSnapshot | None:
        if self._read_board is None:
            return None
        try:
            return await self._read_board(binding)
        except Exception:
            logger.warning("code channel %s: board read failed", binding.channel_id, exc_info=True)
            return None

    async def refresh(self, binding: Any, *, recheck_pr: bool = True) -> None:
        """Republish the context bar, the diff and the work board after a turn.

        The board's own pass (``surface.own_pass``): only a Stop of the work that
        scheduled it, or one during its own awaits (admitted at the stop fence),
        leaves the rest unsent. A Stop of the conductor's turn does not stop its
        helper agents, so their next event publishes whatever changed.
        """
        from kiro_crew.slack.code_channels import surface

        channel = str(binding.channel_id or "")
        with surface.own_pass():
            if channel and surface.channel_stopped(channel):
                # The work that scheduled this pass was stopped: it writes
                # nothing, and one pass in a clean context publishes instead.
                from kiro_crew.slack.code_channels import board as board_pkg

                board_pkg.settle(channel, unsent=True)
                return
            token = surface.admit()
            try:
                with checkout_reads.reading():  # one pass's git answers, asked once
                    await self._refresh(binding, recheck_pr=recheck_pr)
            finally:
                surface.release(token)

    async def _refresh(self, binding: Any, *, recheck_pr: bool = True) -> None:
        """Republish the context bar, the diff and the work board, each only on change.

        A refresh only the board triggered (``recheck_pr=False``: a worker's turn
        start, a tool approval, a ledger write) re-reads the channel's own PR at
        most once per :data:`_PR_TTL_LIVE`, so a busy board does not cost two
        ``gh`` calls a report; any turn END in the channel (the conductor's or a
        worker's) always re-reads it.

        Callers go through :meth:`schedule_refresh`: it is what keeps refreshes
        of one channel serial, which the board's post-and-pin needs.
        """
        from kiro_crew.slack.code_channels import board as board_pkg

        team, channel = str(binding.team_id or ""), str(binding.channel_id or "")
        if not channel or not _gate_open():
            return
        if await asyncio.to_thread(_archived, binding):
            # Slack refuses every write to an archived channel; an unarchive
            # (``lifecycle``) clears the stamp and the next turn publishes again.
            return
        if not _activation_admits(binding):
            # The operator set the channel or its origin to Off or Review: worker
            # activity refreshes nothing there (no bar, no diff tab, no board),
            # the same rule the message path and the agent's own writes obey.
            self._forget_board(f"{team}:{channel}", channel)
            self._status_hold.pop(f"{team}:{channel}", None)
            _clear_aggregate(binding)
            # A Code tab that may carry helper agents comes down now; until it
            # does, the pass is re-armed (with backoff), never dropped.
            try:
                down = await self._take_down_owed(team, channel)
            except Exception:
                logger.warning("code channel %s: Code tab not taken down", channel, exc_info=True)
                down = False
            board_pkg.settle(channel, unsent=not down)
            return
        if await asyncio.to_thread(self._store.get, team, channel) is None:
            await self.ensure(binding)
        # The gh, git and Slack work -- the board's ledger read and the board
        # message included -- runs on a snapshot WITHOUT
        # the channel lock, which a turn start's ensure() takes: a reply right
        # after a turn must not wait on the last turn's refresh. Refreshes of one
        # channel are already serial (schedule_refresh), and the store has its
        # own thread lock; the channel lock is held only to merge the result back.
        record = await asyncio.to_thread(self._store.get, team, channel)
        if record is None:
            board_pkg.keep_pending(channel)  # unreadable store: a pending re-publish stays
            return
        key = f"{team}:{channel}"
        self._note_conductor(binding)
        start = (record.bar_hash, record.diff_hash, record.view_id)
        start_owed = record.diff_workers
        board = read = await self._board_for(binding)
        if board is None:
            # Refused or gone: forget it now, so a failure below never leaves
            # the last admitted board cached for the bar to re-send.
            self._forget_board(key, channel)
        # A read the scope refused only in passing (session map busy, sharing not
        # freshly read) leaves the board owed: re-armed under settle's backoff,
        # and the re-armed pass reads it under the scope check again.
        passing = read is None and self._scope_refused_in_passing(binding)
        unsent = read is not None  # until this pass's writes are known to have landed
        if board is not None:
            try:
                board = await self._fill_worker_prs(record, board)
            except Exception:
                # The forge reads fail alone: the rows go out without PR and CI.
                logger.warning("code channel %s: worker PRs unread", channel, exc_info=True)
        try:
            now = self._clock()
            last = self._channel_pr_read.get(key)
            if recheck_pr or last is None or now - last >= _PR_TTL_LIVE:
                await self._refresh_pr(record)
                self._channel_pr_read[key] = now
            # The bar's one board item (the Workers counts) is scope-checked right
            # before its send, and sent again below once this pass's board is
            # known; only the board's writes decide if the board landed.
            await self._publish_bar(record, binding)  # the channel's own
            if _activation_admits(binding):
                # Asked again: the bar's work above takes seconds.
                await self._publish_resource(record, binding)
                await publishing.publish_pr_status(self, record, binding)
        except Exception:
            # The channel's own steps need git and gh; the board needs neither,
            # so their failure never keeps the board from going out.
            logger.warning("code channel %s: refresh failed", channel, exc_info=True)
        # The Code tab carries the helper agents' commits beside the channel's
        # diff: sent only while the board's scope admits them. One that carries
        # them, or must replace one that did, and did not land leaves the pass
        # unsent (the board read or not), so it is re-armed until it lands.
        owed = board is not None or record.diff_workers
        try:
            landed = await self._publish_diff(record, binding, board, replacing=record.diff_workers)
        except Exception:
            logger.warning("code channel %s: Code tab not published", channel, exc_info=True)
            landed = not owed
        try:
            if board is not None and not self._board_still_admitted(binding):
                # The channel turned shared (or its slot was relinked) during the
                # channel's own steps: the board is not shown there.
                self._forget_board(key, channel)
                board = None
            if board is not None:
                self._boards[key] = board
                self._board_owner[key] = str(binding.session_key or "")
                self._status_hold.pop(key, None)
            if read is not None and board is None:
                # The board read was admitted but a later re-check refused it: the
                # sidebar summary (published with the board) is cleared instead.
                _clear_aggregate(binding)
            # A board read and then refused or fenced is unsent: the re-armed pass
            # reads it again, under the scope check.
            held = board is None
            # The PR tabs before the board, so the board (and its Workers tab)
            # can link each one; the channel's own PR gets its tab with no board.
            # It never raises. (The Code tab, published above, can displace a PR
            # tab at the cap; :func:`.publishing.call` then runs one more pass so
            # the board drops that link.)
            await self._publish_pr_tabs(binding, record, board)
            if board is not None and self._publish_board is not None:
                # The board's pointers live on the channel's surface record,
                # not this one, so nothing here merges back for it.
                done = await self._publish_board(binding, board)
                if done in board_pkg.PUBLISHED and landed:
                    self._board_refreshed[key] = self._clock()  # published means sent
                # A failure or the edit gap re-arms in the publisher; a refusal drops.
                held = done in board_pkg.UNSENT
            unsent = (read is not None and held) or not landed
        except Exception:
            logger.warning("code channel %s: board publish failed", channel, exc_info=True)
            if read is not None:
                # The board this pass read was never published: the sidebar
                # summary of the pass before is not left standing for it.
                _clear_aggregate(binding)
        try:
            # The bar's Workers item follows the board this pass cached (or
            # dropped); unchanged, the digest makes this no call at all.
            await self._publish_bar(record, binding)
        except Exception:
            logger.warning("code channel %s: bar not resent", channel, exc_info=True)
        # A board this pass read and did not get to Slack (fenced by a Stop,
        # refused at the send, failed), or a Code tab owed, goes again (``board.settle``).
        board_pkg.settle(channel, unsent=unsent or passing or not landed)
        async with self._lock(key):
            current = await asyncio.to_thread(self._store.get, team, channel)
            if current is None:
                return
            if (current.worktree, current.branch) != (record.worktree, record.branch):
                # Rebound meanwhile: what this pass sent described the old tree,
                # so the new tree's bar and diff are sent again, and a tab this
                # pass opened stays removable. The PR read was the old branch's,
                # so the rerun reads the new one's whatever its trigger.
                current.bar_hash, current.diff_hash = "", ""
                # The tab is the channel's, one per channel: when this pass
                # opened or removed it and nothing has touched it since, this
                # pass's id is what Slack shows; otherwise the stored one is.
                if current.view_id == start[2] and (
                    record.view_id != start[2] or record.diff_workers != start_owed
                ):
                    # The tab is as this pass left it: its id and whether it may
                    # carry helper agents move together.
                    current.view_id = record.view_id
                    current.diff_workers = record.diff_workers
                else:
                    current.diff_workers = current.diff_workers or record.diff_workers
                self._channel_pr_read.pop(key, None)
                self._sent_bar.pop(key, None)
                # The channel's pr_status is what this pass last sent, whichever tree.
                current.pr_status_hash = record.pr_status_hash
                raced = True
            else:
                # Someone else published while this pass ran (a turn start's
                # first bar): Slack shows whichever landed last, so the stored
                # digest is not trusted and the bar is sent again.
                raced = (current.bar_hash, current.diff_hash, current.view_id) != start
                for name in _REFRESH_FIELDS:
                    setattr(current, name, getattr(record, name))
                # A turn start may have sent the bar while this pass ran: the
                # stored digest is the last send that landed, not this pass's.
                current.bar_hash = self._sent_bar.get(key, current.bar_hash)
                if raced:
                    current.bar_hash = ""
                    self._sent_bar.pop(key, None)
            current.slack_off = current.slack_off or record.slack_off
            try:
                await asyncio.to_thread(self._store.put, current)
            except OSError:
                # An unreadable store abandons the write (never rewritten
                # empty); the next refresh tries again.
                logger.warning("code channel %s: refresh not stored", channel, exc_info=True)
                return
        if raced:
            self._again.add(key)  # schedule_refresh's loop runs one more pass

    def _checkout_dir(self, record: WorkspaceRecord) -> str:
        """The tree the session works in: the worktree, else the original repo."""
        return record.worktree or record.repo_root

    async def _refresh_pr(self, record: WorkspaceRecord) -> None:
        return await publishing.refresh_pr(self, record)

    async def _bar_state(self, record: WorkspaceRecord) -> BarState:
        return await publishing.bar_state(self, record)

    async def _bar_extras(self, record: WorkspaceRecord, *, has_pr: bool) -> dict[str, Any]:
        return await publishing.bar_extras(self, record, has_pr=has_pr)

    async def _publish_bar(self, record: WorkspaceRecord, binding: Any = None) -> bool:
        return await publishing.publish_bar(self, record, binding)

    async def _send_bar(
        self, record: WorkspaceRecord, state: BarState, binding: Any = None
    ) -> bool:
        return await publishing.send_bar(self, record, state, binding)

    async def _turn_bar(self, binding: Any) -> None:
        await publishing.turn_bar(self, binding)

    async def _publish_pr_tabs(
        self, binding: Any, record: WorkspaceRecord, board: BoardSnapshot | None
    ) -> None:
        """Native pull-request tabs for the channel's newest open PRs (:mod:`..tabs`).

        The channel's own PR and its workers' -- the ones the context bar and the
        board show, from this same pass -- at most two, newest first.
        """
        if record.slack_off:
            return
        from kiro_crew.slack.code_channels import tabs

        own = (
            tabs.PrRef(record.pr_number, record.pr_url, record.pr_state)
            if record.pr_number
            else None
        )
        rows = board.rows if board is not None else ()
        # A board that could not be read (or PRs the forge did not answer for)
        # leaves its tabs alone: only PRs SEEN merged or closed lose theirs.
        await tabs.sync_pr_tabs(
            binding,
            tabs.wanted_prs(own, rows),
            settled=tabs.settled_prs(own, rows),
            own=record.pr_number if own is not None else 0,
        )

    async def _publish_resource(self, record: WorkspaceRecord, binding: Any = None) -> None:
        await publishing.publish_resource(self, record, binding)

    def _build_diff(
        self,
        record: WorkspaceRecord,
        board: BoardSnapshot | None = None,
        trees: dict[str, str] | None = None,
    ) -> tuple[str, str, str] | None:
        """Blocking: the worktree's diff against its base, capped (see :mod:`.diff`).

        With a work board whose workers have commits on their own branches, the
        tab shows the COMBINED change: the channel's own diff first, then each
        worker's committed changes under a header naming the worker, its branch
        and its PR (:func:`.worker_diff.worker_groups`), screened and redacted
        as the channel's own diff is.
        """
        cwd = record.worktree
        if not os.path.isdir(cwd):
            return None
        try:
            refusal = git_ops.checkout_filter(cwd)
            if refusal:
                logger.warning("code channel %s: diff skipped, %s", record.channel_id, refusal)
                return None
            if not _trusted_worktree(record):
                return None
            base = _fork_point(cwd, record)
            tracked = git_ops.tracked_diff(cwd, base, cap=_SCAN_BYTES)
            if tracked is None:
                return None
            body, body_cut = screen_tracked(
                tracked[0],
                truncated=tracked[1],
                classify=_classify_version,
                mask=redact_via_context,
                sensitive=lambda rel: is_sensitive_path(os.path.join(cwd, rel)),
            )
            listing = git_ops.untracked_files(cwd, cap=_UNTRACKED_LIST_CAP)
            names, names_cut = listing if listing is not None else ([], False)
            chunks: list[bytes] = []
            unread = False  # a new file this platform cannot read safely (Windows)
            remaining = MAX_VIEW_BYTES - len(body)
            for rel in names[:_MAX_UNTRACKED]:
                if remaining <= 0:
                    names_cut = True
                    break
                if is_sensitive_path(os.path.join(cwd, rel)):
                    names_cut = True  # never read a credential-shaped path
                    continue
                section = render_untracked(cwd, rel, budget=remaining)
                if section is None or section in (OMITTED, UNREAD):  # not shown: say why
                    unread, names_cut = unread or section == UNREAD, names_cut or section == OMITTED
                    continue
                # The same whole-file screen as tracked files: a rendered new
                # file is one hunk holding the whole file, and line-level
                # redaction of its "+"-prefixed lines misses a key's body.
                section, withheld = screen_tracked(
                    section,
                    truncated=False,
                    classify=_classify_version,
                    mask=redact_via_context,
                    sensitive=lambda rel: is_sensitive_path(os.path.join(cwd, rel)),
                )
                if withheld or not section:
                    names_cut = True
                    continue
                chunks.append(section)
                remaining -= len(section)
            names_cut = names_cut or len(names) > _MAX_UNTRACKED
            branch = checkout_reads.branch_in_thread(cwd) or record.branch
            workers: list[DiffGroup] = []
            if board is not None:
                workers = worker_groups(
                    cwd,
                    board,
                    branch,
                    trees or {},
                    scan_bytes=_SCAN_BYTES,
                    screen=lambda raw, cut: _screen_worker(cwd, raw, cut),
                    header=_worker_header,
                )
        except git_ops.SandboxUnavailable:
            return None
        # Every byte bound for Slack goes through the gateway's outbound
        # redaction (credentials + exfiltration URLs) BEFORE it is sized, cut
        # and hashed: a key the agent wrote into a file must never reach the
        # channel, and the size cap must hold for what is actually sent.
        if workers:
            channel_group = DiffGroup(
                header=redact_via_context(f"Channel branch {branch} (conductor)"),
                tracked=_redact_bytes(body),
                tracked_truncated=body_cut,
                untracked=tuple(_redact_bytes(chunk) for chunk in chunks),
                untracked_truncated=names_cut,
                untracked_unread=unread,
            )
            built = assemble_groups([channel_group, *workers])
        else:
            built = assemble(
                _redact_bytes(body),
                tracked_truncated=body_cut,
                untracked=[_redact_bytes(chunk) for chunk in chunks],
                untracked_truncated=names_cut,
                untracked_unread=unread,
            )
        base_label = (git_ops.default_branch_name(cwd) if record.base_ref else "") or base[:12]
        return built.content, redact_via_context(base_label), redact_via_context(branch)

    async def _call(
        self,
        method: str,
        record: WorkspaceRecord,
        *args: Any,
        room_for: str = "",
        fence: Callable[[], bool] | None = None,
        uncertain: list[bool] | None = None,
        **kwargs: Any,
    ) -> Any:
        return await publishing.call(
            self,
            method,
            record,
            *args,
            room_for=room_for,
            fence=fence,
            uncertain=uncertain,
            **kwargs,
        )


def register(registry: Any, service: WorkspaceService) -> None:
    """Attach the workspace to the core's turn hooks (the only entry point).

    The hooks fire only while the core's gate is open; the service checks the
    same gate itself (``binding.code_channels_on``).
    """
    registry.on_turn_start(service.on_turn_start)
    registry.on_turn_end(service.on_turn_end)

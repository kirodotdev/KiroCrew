"""Per-channel workspace records, persisted so a restart picks up where it left off.

One small JSON document in the data home's ``routing`` directory (beside the
code-channel store), keyed by ``team_id:channel_id``. The record names the
directory the gateway reads outside any sandbox for the diff, so it sits where
the security floors already fence the whole directory from agents (read and
write refused, masked in every sandbox tier, pre-created); only the gateway
opens it. It
holds pointers and digests only (worktree path, branch, base sha, the hash of
the last published diff and context bar, the PR last seen), never repository
content. The branch name is derived from the channel, so a lost or evicted
record is recoverable: the next bind adopts the worktree that branch holds.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from kiro_crew.atomic_write import atomic_write

logger = logging.getLogger(__name__)

#: Records kept; the least recently touched one is dropped past this.
MAX_RECORDS = 1000

#: The workspace store's file, in the data home's fenced ``routing`` directory.
WORKSPACE_STORE_FILENAME = "slack-code-channel-workspaces.json"


@dataclass
class WorkspaceRecord:
    """Everything the workspace layer remembers about one code channel."""

    team_id: str
    channel_id: str
    session_key: str = ""
    #: The project the binding resolved, before any worktree.
    project_dir: str = ""
    #: The git toplevel of ``project_dir`` ("" when it is not a repository).
    repo_root: str = ""
    worktree: str = ""
    branch: str = ""
    base_sha: str = ""
    base_ref: str = ""
    #: ``project_dir`` relative to ``repo_root`` ("" when it IS the root).
    subdir: str = ""
    #: Why no worktree was made ("" when one was, or none was needed).
    worktree_skipped: str = ""
    #: Binds that ended without a worktree on a retryable (git) error.
    bind_attempts: int = 0
    #: The session key last pointed at the worktree (each session once, at bind
    #: or when a replacement session takes over the channel).
    pointed_session: str = ""
    #: The project the bind actually used: the binding's own project, else the
    #: one the bound session was created with (the dashboard default).
    resolved_project: str = ""
    #: The channel's own sidebar folder (its project is the worktree), or "".
    folder_id: str = ""
    diff_hash: str = ""
    view_id: str = ""
    #: The Code tab up was built with the work board, so it may carry helper
    #: agents' commits: owed a channel-only tab, or none, once the board's
    #: scope refuses them (kept across a restart).
    diff_workers: bool = False
    bar_hash: str = ""
    pr_number: int = 0
    pr_url: str = ""
    pr_state: str = ""
    pr_ci: str = ""
    #: Whose PR the ``pr_*`` fields are: ``host/owner/name@branch`` of the
    #: checkout when it was found. Shown and kept only while that still matches.
    pr_for: str = ""
    pr_title: str = ""
    #: The PR's review decision and mergeable state (:class:`.pr.PullRequest`).
    pr_review: str = ""
    pr_mergeable: str = ""
    #: The CI the last read that settled it found for this PR (``pr_ci`` drops a
    #: stale one for the bar); ``context_bar.PR_CI_UNREAD`` until one does.
    pr_ci_read: str = "unread"
    #: Digest of the ``agent_resource`` last sent for the channel's PR.
    resource_hash: str = ""
    #: Digest of the ``pr_status`` last sent (the value and the PR it came from).
    pr_status_hash: str = ""
    #: A channel-specific Slack error that turned this channel's views off.
    slack_off: str = ""
    updated_at: float = field(default_factory=time.time)

    @property
    def key(self) -> str:
        return record_key(self.team_id, self.channel_id)


def record_key(team_id: str, channel_id: str) -> str:
    return f"{team_id}:{channel_id}"


_FIELDS = {f.name for f in fields(WorkspaceRecord)}
#: Declared type of every field (annotations are strings under ``__future__``).
_TYPES = {f.name: f.type for f in fields(WorkspaceRecord)}
_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
#: The only base refs a bind records (see ``git_ops.create_or_adopt_worktree``).
_BASE_REFS = frozenset({"", "refs/remotes/origin/HEAD"})
#: What binds recorded before they named the ref in full: read as that full ref, which
#: a local branch or tag called ``origin/HEAD`` cannot stand in for.
_SHORT_BASE_REFS = {"origin/HEAD": "refs/remotes/origin/HEAD"}  # short-origin-ok: older records
#: ``worktree_skipped`` on a loaded record whose diff base was malformed: the next
#: turn start rebinds it, which re-adopts the same worktree and re-derives the base.
REPAIRED = "record_repaired"


def _typed(name: str, value: object) -> bool:
    kind = _TYPES[name]
    if kind == "bool":
        return isinstance(value, bool)
    if isinstance(value, bool):
        return False  # bool is an int subclass, never a valid count or stamp
    if kind == "str":
        return isinstance(value, str)
    if kind == "int":
        return isinstance(value, int)
    if kind == "float":
        return isinstance(value, (int, float))
    return False


def _from_dict(raw: object) -> WorkspaceRecord | None:
    """A record from its stored form; ``None`` only when it names no channel.

    The file is data the gateway later hands to git and compares as numbers, so
    a field of the wrong type falls back to its default instead of raising
    mid-turn, and a ``base_sha`` that is not a full object id (or a ``base_ref``
    the bind never records) never reaches git: the base is dropped and the
    record marked :data:`REPAIRED`, so the next turn start rebinds and re-derives
    it. The rest of the record (its folder, the session already pointed) is kept.
    """
    if not isinstance(raw, dict):
        return None
    data = {k: v for k, v in raw.items() if k in _FIELDS}
    if not isinstance(data.get("team_id"), str) or not isinstance(data.get("channel_id"), str):
        return None
    data = {k: v for k, v in data.items() if _typed(k, v)}
    sha = data.get("base_sha", "")
    if data.get("base_ref") in _SHORT_BASE_REFS:
        data["base_ref"] = _SHORT_BASE_REFS[data["base_ref"]]
    if data.get("base_ref", "") not in _BASE_REFS:
        data.pop("base_ref")
        sha = "-"  # the base is unknown either way
    if sha and not _SHA.fullmatch(sha):
        data.pop("base_sha", None)
        if data.get("worktree"):
            data["worktree_skipped"] = REPAIRED
    try:
        return WorkspaceRecord(**data)
    except TypeError:
        return None


class WorkspaceStore:
    """Thread-safe load/save of :class:`WorkspaceRecord` (blocking; call off-loop)."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()

    def _file(self) -> Path:
        if self._path is None:
            from kiro_crew.config.paths import config_dir
            from kiro_crew.slack.code_channels.store import STORE_DIRNAME

            self._path = config_dir() / STORE_DIRNAME / WORKSPACE_STORE_FILENAME
        return self._path

    def _read(self, *, for_update: bool = False) -> dict[str, WorkspaceRecord]:
        """The records on disk.

        *for_update* is the read a rewrite starts from: only a missing file
        reads as empty, and any other read error (a transient EACCES/EIO)
        propagates, so the write is abandoned instead of publishing an empty
        store over every record. A file that reads but does not parse starts
        empty either way; each record is recoverable by re-adopting its
        channel's worktree.
        """
        path = self._file()
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError:
            if for_update:
                raise
            logger.warning("code channel workspace store unreadable at %s; starting empty", path)
            return {}
        try:
            raw = json.loads(text)
        except ValueError:
            logger.warning("code channel workspace store unparseable at %s; starting empty", path)
            return {}
        out: dict[str, WorkspaceRecord] = {}
        for item in raw.get("records", []) if isinstance(raw, dict) else []:
            rec = _from_dict(item)
            if rec is not None:
                out[rec.key] = rec
        return out

    def _write(self, records: dict[str, WorkspaceRecord]) -> None:
        # A record that still owes a Code tab takedown (``diff_workers``) is kept
        # whatever the cap: dropping it would forget a tab Slack may still show.
        owed = [r for r in records.values() if r.diff_workers]
        rest = sorted(
            (r for r in records.values() if not r.diff_workers),
            key=lambda r: r.updated_at,
            reverse=True,
        )[: max(0, MAX_RECORDS - len(owed))]
        ordered = sorted(owed + rest, key=lambda r: r.updated_at, reverse=True)
        path = self._file()
        os.makedirs(path.parent, exist_ok=True)
        payload = {"version": 1, "records": [asdict(r) for r in ordered]}
        atomic_write(path, json.dumps(payload, indent=1, sort_keys=True), restrict_to_owner=True)

    def get(
        self, team_id: str, channel_id: str, *, for_update: bool = False
    ) -> WorkspaceRecord | None:
        """The channel's record; *for_update* raises on an unreadable file (:meth:`_read`)."""
        with self._lock:
            return self._read(for_update=for_update).get(record_key(team_id, channel_id))

    def all(self) -> list[WorkspaceRecord]:
        """Every record (a snapshot)."""
        with self._lock:
            return list(self._read().values())

    def put(self, record: WorkspaceRecord) -> None:
        with self._lock:
            records = self._read(for_update=True)
            record.updated_at = time.time()
            records[record.key] = record
            self._write(records)

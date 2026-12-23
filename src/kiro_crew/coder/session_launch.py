"""Turn a saved Coder profile into a running remote session for one Crew session.

A session with no recorded choice runs locally. Preparing reserves the registry
row before any compute exists, then finds, creates or starts the workspace,
adopting it only when owner, template and uuid match.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterable, NamedTuple, Optional

from kiro_crew.atomic_write import atomic_write
from kiro_crew.coder.client import CoderClient, CoderClientError
from kiro_crew.coder.registry import WorkspaceBindingRegistry
from kiro_crew.coder.remote_worker import (
    CoderShell,
    RemoteWorkerLaunch,
)
from kiro_crew.config.session_environments import PROVIDER_IDS
from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener_for
from kiro_crew.platform_compat import file_lock
from kiro_crew.session_environment import (
    SessionEnvironmentUnavailable,
    report_start_stage,
    session_environments_enabled,
)
from kiro_crew.session_environments.routing import (
    prepare_vm_session,
    profile_provider,
)

logger = logging.getLogger(__name__)

PROVIDER_ID = "coder"
#: The providers a choice row may record. The profile id still decides the
#: provider at launch (``session_environments.routing.profile_provider``); the row
#: says where it ran.
#: ``connected_computers.provider.PROVIDER_ID``: an enrolled computer, not a
#: configured profile, so it is in no ``config.session_environments`` list.
CONNECTED_COMPUTER_PROVIDER_ID = "connected_computer"
#: ``connected_servers.pool_choices.PROVIDER_ID``: a chat whose agent runs on a
#: connected Kiro Crew Server's runner pool, in a workspace lease.
CONNECTED_SERVER_POOL_PROVIDER_ID = "connected_server_pool"
#: ``connected_servers.folder_choices.PROVIDER_ID``: a chat in a connected server's
#: shared folder, whose agent runs in the folder's lease, in one of its sessions.
CONNECTED_SERVER_FOLDER_PROVIDER_ID = "connected_server_folder"
#: The providers whose harness runs on a server runner, not here: the chat's
#: runtime only pipes to it, so any harness may run there (no KAS fence needed).
SERVER_RUNNER_PROVIDERS = frozenset(
    {CONNECTED_SERVER_POOL_PROVIDER_ID, CONNECTED_SERVER_FOLDER_PROVIDER_ID}
)
CHOICE_PROVIDERS = frozenset(PROVIDER_IDS) | {
    CONNECTED_COMPUTER_PROVIDER_ID,
    CONNECTED_SERVER_POOL_PROVIDER_ID,
    CONNECTED_SERVER_FOLDER_PROVIDER_ID,
}
#: Placement keys a row may carry beside its provider and configuration
#: (``server`` and ``lease`` name a server pool chat's workspace lease, ``connected_servers.runner_session``;
#: ``folder`` and ``session`` a shared folder chat's folder and folder session,
#: ``connected_servers.folder_choices``; ``label`` the name the person picked it by,
#: shown when a live list omits the choice; ``fork_from`` the lease whose sandbox the
#: chat's own starts as a copy of, until it has), each a short string.
_PLACEMENT_KEYS = (
    "pool",
    "server",
    "lease",
    "folder",
    "session",
    "label",
    "fork_from",
    "tools",
)
_PLACEMENT_VALUE_MAX = 256
#: The row key holding a pick that waits for the chat's next message
#: (:meth:`SessionEnvironmentChoices.set_next`): a row of its own, or ``{}`` for this machine.
_NEXT_KEY = "next"
#: The provider tag of a row a chat bound to Kiro Cloud Sessions wrote. That
#: provider was removed; such a row still reads, so the chat is refused with
#: :data:`KIRO_CLOUD_REMOVED` instead of being moved or reported as corrupt.
#: Never written: :meth:`SessionEnvironmentChoices.set` takes ``CHOICE_PROVIDERS``.
REMOVED_KIRO_CLOUD_PROVIDER_ID = "kiro_cloud"
KIRO_CLOUD_REMOVED = "Kiro Cloud Sessions were removed; start a new chat"
_READABLE_PROVIDERS = CHOICE_PROVIDERS | {REMOVED_KIRO_CLOUD_PROVIDER_ID}
WORKSPACE_PREFIX = "crewenv"
DEFAULT_STOP_AFTER_MINUTES = 60
_CHOICES_VERSION = 1
_PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_RUNNING = "running"
_STARTABLE = frozenset({"stopped", "failed", "canceled"})
_MAX_SESSION_KEY = 512
#: How long a finished subagent's row is kept: a continuation (and its own
#: children) re-resolve through it. Equals the subagent conversation TTL.
ENDED_ROW_TTL_SECS = 6 * 3600


class SessionEnvironmentChoices:
    """Durable session -> profile choices. Atomic, owner-only, lock-serialized.

    Every bound session gets an empty marker under ``bound/`` before its row.
    Connected computers also get an atomic, provider-typed marker so a lost row
    cannot change their placement while enabled. With either placement switch
    off they run locally; a failed store never stops unbound chats.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.lock_path = self.path.with_suffix(".lock")
        self.bound_dir = self.path.parent / "bound"

    def _marker(self, session_key: str) -> Path:
        digest = hashlib.sha256(session_key.encode("utf-8")).hexdigest()[:32]
        return self.bound_dir / digest

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Hold the choices file lock for one read-modify-write."""
        with open(self.lock_path, "a+b", opener=owner_only_opener_for(self.lock_path)) as lock_fd:
            with file_lock(lock_fd.fileno(), exclusive=True, required=True):
                yield

    def _mark_bound(self, session_key: str) -> None:
        mkdirs_owner_only(self.bound_dir)
        self._marker(session_key).touch(mode=0o600, exist_ok=True)

    def may_be_bound(self, session_key: str) -> bool:
        """Whether ``session_key`` was ever bound and not cleared: its marker remains
        (an unreadable marker counts as yes). Checked without the choices file."""
        return self._may_be_bound(session_key)

    @staticmethod
    def _computer_preview_off() -> bool:
        from kiro_crew.connected_computers.flag import preview_on

        return not preview_on()

    def _computer_marker(self, session_key: str) -> Path:
        return self._marker(session_key).with_suffix(f".{CONNECTED_COMPUTER_PROVIDER_ID}")

    def _may_be_computer_bound(self, session_key: str) -> bool:
        """The marker's filename carries the provider, without a choices-file read."""
        try:
            self._computer_marker(session_key).stat()
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return True

    def _may_be_bound(self, session_key: str) -> bool:
        try:
            self._marker(session_key).stat()
        except FileNotFoundError:
            return self._may_be_computer_bound(session_key)
        except OSError:
            return True
        return True

    def _read(self) -> dict[str, dict[str, Any]]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            # Never bound: every session is local. (No exists() check: it races.)
            return {}
        except (OSError, UnicodeDecodeError) as exc:
            raise SessionEnvironmentUnavailable(
                "session environment choices are unreadable"
            ) from exc
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            # Fail closed: never silently flip a session between remote and local.
            raise SessionEnvironmentUnavailable(
                "session environment choices are unreadable"
            ) from exc
        if not isinstance(raw, dict):
            raise SessionEnvironmentUnavailable("session environment choices are invalid")
        sessions = raw.get("sessions")
        if raw.get("version") != _CHOICES_VERSION or not isinstance(sessions, dict):
            raise SessionEnvironmentUnavailable("session environment choices are invalid")
        return sessions

    def get(self, session_key: str) -> Optional[str]:
        """The profile id this session runs on, or None for a local session."""
        resolved = self.resolve(session_key)
        return resolved[0] if resolved is not None else None

    def resolve(self, session_key: str) -> Optional[tuple[str, str]]:
        """``(profile id, owner key)`` or None for local; the owner is the
        session itself or, for a subagent, the root it inherited from. Always
        None while the developer flag is off."""
        resolved = self.resolve_choice(session_key)
        return resolved[:2] if resolved is not None else None

    def resolve_choice(self, session_key: str) -> Optional[tuple[str, str, str]]:
        """``(profile id, owner session key, recorded provider)``, or None for a
        local session. Always None while the developer flag is off."""
        if not session_environments_enabled():
            return None
        computer_bound = self._may_be_computer_bound(session_key)
        if computer_bound and self._computer_preview_off():
            return None
        try:
            sessions = self._read()
        except SessionEnvironmentUnavailable:
            if self._may_be_bound(session_key):
                raise
            return None
        entry = sessions.get(session_key)
        if (
            isinstance(entry, dict)
            and entry.get("provider") == CONNECTED_COMPUTER_PROVIDER_ID
            and self._computer_preview_off()
        ):
            return None
        if computer_bound and (
            not isinstance(entry, dict) or entry.get("provider") != CONNECTED_COMPUTER_PROVIDER_ID
        ):
            raise SessionEnvironmentUnavailable("this session's environment choice is missing")
        if entry is None and self._may_be_bound(session_key):
            # Bound, but its row (or the whole file) is gone: refuse, never go local.
            raise SessionEnvironmentUnavailable("this session's environment choice is missing")
        if entry is None:
            return None
        # Only a remote choice writes a row, so a row this build cannot read refuses
        # rather than reading as "local".
        if not isinstance(entry, dict):
            raise SessionEnvironmentUnavailable("session environment choices are invalid")
        provider = entry.get("provider")
        if not isinstance(provider, str) or provider not in _READABLE_PROVIDERS:
            raise SessionEnvironmentUnavailable("session environment choices are invalid")
        profile = entry.get("configuration")
        if not isinstance(profile, str) or not _PROFILE_ID_RE.match(profile):
            raise SessionEnvironmentUnavailable("session environment choices are invalid")
        owner = entry.get("parent", session_key)
        if not isinstance(owner, str) or not owner or len(owner) > _MAX_SESSION_KEY:
            # A malformed inheritance row must not fall back to "local".
            raise SessionEnvironmentUnavailable("session environment choices are invalid")
        return profile, owner, provider

    def inherit(self, child_key: str, parent_key: str) -> Optional[str]:
        """Bind ``child_key`` to its parent's root workspace; the profile, or
        None when the parent runs locally."""
        if not child_key or len(child_key) > _MAX_SESSION_KEY or child_key == parent_key:
            raise ValueError("session key is invalid")
        if not session_environments_enabled():
            return None
        if (
            self._may_be_computer_bound(parent_key) or self._may_be_computer_bound(child_key)
        ) and self._computer_preview_off():
            # Preserve the stored placement for re-enabling; inherit no remote work.
            return None
        # A local parent and a never-bound child have nothing to read or write, so
        # an unreadable file refuses only the subagents of a bound session.
        if self.resolve(parent_key) is None and not self._may_be_bound(child_key):
            return None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._locked():
            sessions = self._read()
            before = set(sessions)
            if self._may_be_computer_bound(child_key):
                # A continuing child's lost row must not be replaced by its parent's.
                self.resolve_choice(child_key)
            parent = self.resolve_choice(parent_key)
            prior = sessions.get(child_key)
            if parent is None and "parent" in (prior or {}):
                # A continuation whose finished parent's row has aged out keeps
                # its own placement -- profile and provider -- since an
                # environment is fixed for a session's life.
                parent = self.resolve_choice(child_key)
            if parent is None:
                if sessions.pop(child_key, None) is not None:
                    self._write(_pruned(sessions), before)
                elif self._may_be_bound(child_key):
                    raise SessionEnvironmentUnavailable(
                        "this session's environment choice is missing"
                    )
                return None
            profile, owner, provider = parent
            if provider == CONNECTED_COMPUTER_PROVIDER_ID and self._computer_preview_off():
                return None
            sessions[child_key] = {
                "provider": provider,
                "configuration": profile,
                "parent": owner,
            }
            self._write(_pruned(sessions), before)
            if provider != CONNECTED_COMPUTER_PROVIDER_ID:
                self._computer_marker(child_key).unlink(missing_ok=True)
            return profile

    def forget_inherited(self, child_key: str) -> bool:
        """Mark ``child_key``'s :meth:`inherit` row ended; True if marked. Kept for
        :data:`ENDED_ROW_TTL_SECS` so its continuations still resolve remote."""
        if not child_key or len(child_key) > _MAX_SESSION_KEY:
            raise ValueError("session key is invalid")
        # Not `_locked()`: only a missing directory, found by this open, means
        # nothing was ever bound; the critical section's own errors propagate.
        try:
            lock_fd = open(self.lock_path, "a+b", opener=owner_only_opener_for(self.lock_path))
        except FileNotFoundError:
            return False
        with lock_fd:
            with file_lock(lock_fd.fileno(), exclusive=True, required=True):
                sessions = self._read()
                before = set(sessions)
                entry = sessions.get(child_key)
                if not isinstance(entry, dict) or "parent" not in entry:
                    return False
                entry["ended"] = str(int(time.time()))
                self._write(_pruned(sessions), before)
                return True

    def _write(self, sessions: dict[str, dict[str, Any]], before: Iterable[str] = ()) -> None:
        """Write ``sessions``; ``before`` are the keys read under the same lock, and
        the marker of each one the write drops goes after it (a row and its marker
        leave together, so a marker without a row means the row was lost)."""
        # Markers first, so a crash between the two errs toward refusing.
        for key, entry in sessions.items():
            if isinstance(entry, dict) and entry.get("provider") == CONNECTED_COMPUTER_PROVIDER_ID:
                mkdirs_owner_only(self.bound_dir)
                atomic_write(self._computer_marker(key), "", fsync=True, restrict_to_owner=True)
            self._mark_bound(key)
        payload = {"version": _CHOICES_VERSION, "sessions": sessions}
        atomic_write(
            self.path,
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            fsync=True,
            restrict_to_owner=True,
        )
        for key in set(before) - set(sessions):
            self._marker(key).unlink(missing_ok=True)
            self._computer_marker(key).unlink(missing_ok=True)

    def placement(self, session_key: str) -> dict[str, str]:
        """The placement keys on ``session_key``'s own row (empty when
        it has none). Read without the lock; never raises on an unreadable store."""
        try:
            entry = self._read().get(session_key)
        except SessionEnvironmentUnavailable:
            return {}
        if not isinstance(entry, dict):
            return {}
        return {k: entry[k] for k in _PLACEMENT_KEYS if isinstance(entry.get(k), str)}

    def pool_chats(self) -> list[str]:
        """The sessions whose own row names a lease on a server's runner pool."""
        return [
            key
            for key, row in self._read().items()
            if isinstance(row, dict)
            and row.get("provider") == CONNECTED_SERVER_POOL_PROVIDER_ID
            and "parent" not in row
            and row.get("lease")
        ]

    def sole_lease(self, session_key: str) -> Optional[tuple[str, str]]:
        """``(server, lease)`` of ``session_key``'s pool lease when no other row needs it:
        one that names it, starts as a copy of it, or is a subagent still running in it."""
        sessions = self._read()
        own = sessions.get(session_key)
        if not isinstance(own, dict) or own.get("provider") != CONNECTED_SERVER_POOL_PROVIDER_ID:
            return None
        server, lease = own.get("server"), own.get("lease")
        if not (isinstance(server, str) and isinstance(lease, str) and server and lease):
            return None
        for key, row in sessions.items():
            if key == session_key:
                continue
            if not isinstance(row, dict):
                return None
            if row.get("parent") == session_key and "ended" not in row:
                return None
            pick = row.get(_NEXT_KEY)
            for named in (row, pick if isinstance(pick, dict) else {}):
                if lease in (named.get("lease"), named.get("fork_from")):
                    return None
        return server, lease

    def forget_lease(self, session_key: str, lease_id: str) -> None:
        """Drop ``session_key``'s row if it still names ``lease_id``, which has ended."""
        with self._locked_rows() as sessions:
            row = sessions.get(session_key)
            if isinstance(row, dict) and row.get("lease") == lease_id:
                self._put(sessions, set(sessions), session_key, None)

    def set(
        self,
        session_key: str,
        profile_id: Optional[str],
        provider: str = PROVIDER_ID,
        *,
        placement: Optional[dict[str, str]] = None,
    ) -> None:
        """Bind a session to a profile, or clear it (None) so it runs locally.

        ``provider`` is the provider ``profile_id`` resolves to, recorded on the row.
        ``placement`` adds the placement keys (:data:`_PLACEMENT_KEYS`).
        """
        if not session_key or len(session_key) > _MAX_SESSION_KEY:
            raise ValueError("session key is invalid")
        row = None if profile_id is None else _choice_row(profile_id, provider, placement)
        with self._locked_rows() as sessions:
            held = sessions.get(session_key)
            if row is not None and isinstance(held, dict) and _same_choice(held, row):
                # A start recording its lease must not drop the pick that waits.
                if _NEXT_KEY in held:
                    row[_NEXT_KEY] = held[_NEXT_KEY]
            self._put(sessions, set(sessions), session_key, row)

    def note(self, session_key: str, key: str, value: str) -> None:
        """Keep one more placement value on the row ``session_key`` has; no row, no-op."""
        if key not in _PLACEMENT_KEYS or not value or len(value) > _PLACEMENT_VALUE_MAX:
            raise ValueError("placement is invalid")
        with self._locked_rows() as sessions:
            row = sessions.get(session_key)
            if isinstance(row, dict) and row.get(key) != value:
                self._put(sessions, set(sessions), session_key, {**row, key: value})

    def _put(
        self,
        sessions: dict[str, dict[str, Any]],
        before: Iterable[str],
        session_key: str,
        row: Optional[dict[str, Any]],
    ) -> None:
        """Write ``row`` as ``session_key``'s own (None: it runs locally), under the lock."""
        if row is None:
            sessions.pop(session_key, None)
        else:
            sessions[session_key] = row
        self._write(sessions, before)
        if row is None:
            # After the row is gone: a crash in between errs toward refusing.
            self._marker(session_key).unlink(missing_ok=True)
        if row is None or row.get("provider") != CONNECTED_COMPUTER_PROVIDER_ID:
            self._computer_marker(session_key).unlink(missing_ok=True)

    # -- a pick that waits for the chat's next message -----------------------------------

    def set_next(
        self,
        session_key: str,
        profile_id: Optional[str],
        provider: str = PROVIDER_ID,
        *,
        placement: Optional[dict[str, str]] = None,
    ) -> bool:
        """Keep a pick (None: this machine) beside the choice ``session_key`` runs on.

        Nothing the session runs reads it until :meth:`take_next` makes it the
        choice. Picking the current choice again drops a waiting pick. False when
        the session has no choice row to keep it on, so nothing was written.
        """
        pick: dict[str, Any] = (
            {} if profile_id is None else _choice_row(profile_id, provider, placement)
        )
        with self._locked_rows() as sessions:
            row = sessions.get(session_key)
            if not isinstance(row, dict):
                return False
            row = {k: v for k, v in row.items() if k != _NEXT_KEY}
            if not _same_choice(row, pick):
                row[_NEXT_KEY] = pick
            self._put(sessions, set(sessions), session_key, row)
            return True

    def next_choice(self, session_key: str) -> Optional[NextChoice]:
        """The pick waiting for ``session_key``'s next message, or None. Read without
        the lock; never raises on an unreadable store."""
        try:
            row = self._read().get(session_key)
        except SessionEnvironmentUnavailable:
            return None
        pick = row.get(_NEXT_KEY) if isinstance(row, dict) else None
        if not isinstance(pick, dict):
            return None
        return NextChoice(pick.get("configuration"), str(pick.get("label") or ""))

    def take_next(self, session_key: str) -> Optional[dict[str, Any]]:
        """Make the waiting pick the session's choice; the row it replaced, for
        :meth:`put_back`, or None when no pick waited."""
        with self._locked_rows() as sessions:
            row = sessions.get(session_key)
            pick = row.get(_NEXT_KEY) if isinstance(row, dict) else None
            if not isinstance(pick, dict):
                return None
            self._put(sessions, set(sessions), session_key, dict(pick) or None)
            return row

    def put_back(self, session_key: str, row: dict[str, Any]) -> None:
        """Undo :meth:`take_next`: the session runs on ``row`` and its pick waits again."""
        with self._locked_rows() as sessions:
            self._put(sessions, set(sessions), session_key, row)

    @contextmanager
    def _locked_rows(self) -> Iterator[dict[str, dict[str, Any]]]:
        """The rows, read under the store's exclusive lock and held through the block."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._locked():
            yield self._read()


class NextChoice(NamedTuple):
    """A pick waiting for the chat's next message: its profile id (None: this machine)
    and the name it was picked by, when one was saved."""

    profile: Optional[str]
    label: str


def _choice_row(
    profile_id: str, provider: str, placement: Optional[dict[str, str]]
) -> dict[str, Any]:
    """The row recording ``profile_id`` on ``provider``; ``ValueError`` when invalid."""
    row: dict[str, Any] = {"provider": provider, "configuration": profile_id}
    for key, value in (placement or {}).items():
        if key not in _PLACEMENT_KEYS or not isinstance(value, str):
            raise ValueError("placement is invalid")
        if len(value) > _PLACEMENT_VALUE_MAX:
            raise ValueError("placement is invalid")
        if value:
            row[key] = value
    if not _PROFILE_ID_RE.match(profile_id):
        raise ValueError("profile id is invalid")
    if provider not in CHOICE_PROVIDERS:
        raise ValueError("provider is invalid")
    return row


def _same_choice(row: object, other: dict[str, Any]) -> bool:
    """Whether two rows name one profile of one provider."""
    return isinstance(row, dict) and all(
        row.get(k) == other.get(k) for k in ("provider", "configuration")
    )


def _pruned(sessions: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """``sessions`` without ended rows older than :data:`ENDED_ROW_TTL_SECS`."""
    cutoff = time.time() - ENDED_ROW_TTL_SECS
    stale = [
        key
        for key, entry in sessions.items()
        if isinstance(entry, dict)
        and str(entry.get("ended", "")).isdigit()
        and int(entry["ended"]) < cutoff
    ]
    for key in stale:
        del sessions[key]
    return sessions


@dataclass(frozen=True)
class PreparedRemoteSession:
    launch: RemoteWorkerLaunch
    workdir: str
    workspace: str
    profile_id: str
    #: The profile's display name, for the model-facing context line.
    profile_name: str = ""
    #: This prepare created the workspace, so an existing conversation is told it is empty.
    created: bool = False


async def _login_runner(argv: list[str], env: dict[str, str], cwd: Path) -> bytes:
    """CoderClient runner on the CLI's stored login: an empty token (which
    would override it) is dropped, HOME passed through, output kept bounded."""
    if not env.get("CODER_SESSION_TOKEN"):
        env = {k: v for k, v in env.items() if k != "CODER_SESSION_TOKEN"}
    for name in ("HOME", "XDG_CONFIG_HOME", "USER"):
        if name in os.environ:
            env.setdefault(name, os.environ[name])
    client = CoderClient(argv[0], env.get("CODER_URL", ""), "", cwd)
    return await client._run(argv, env, cwd)


def resolve_coder_bin() -> str:
    """Absolute path to ``coder``: the gateway may run with a minimal PATH."""
    from kiro_crew.env import augmented_path

    found = shutil.which("coder") or shutil.which("coder", path=augmented_path())
    if found:
        return found
    raise SessionEnvironmentUnavailable(
        "the Coder CLI is not installed on the gateway machine; install it and run coder login"
    )


class CoderSessionEnvironments:
    """Prepare Coder-backed remote sessions from saved profiles."""

    provider_id = PROVIDER_ID

    def __init__(
        self,
        config: Any,
        data_home: Path,
        *,
        coder_bin: Optional[str] = None,
        client_factory: Optional[Callable[[str, str], CoderClient]] = None,
        stop_after_minutes: int = DEFAULT_STOP_AFTER_MINUTES,
    ) -> None:
        self._config = config
        self.data_home = Path(data_home)
        self._coder_bin = coder_bin
        self._client_factory = client_factory
        self.stop_after_minutes = stop_after_minutes
        self.registry = WorkspaceBindingRegistry(self.data_home / "coder" / "session-envs.json")
        self.choices = SessionEnvironmentChoices(self.data_home / "coder" / "session-choices.json")

    @property
    def url(self) -> str:
        url = getattr(self._config, "coder_url", "") or ""
        if not url:
            raise SessionEnvironmentUnavailable(
                "no Coder URL is configured in Session Environments"
            )
        return url

    def profile(self, profile_id: str) -> Any:
        # Refuses an id that a profile of another provider also uses.
        profile_provider(self._config, profile_id)
        for profile in getattr(self._config, "profiles", []) or []:
            if profile.id == profile_id:
                return profile
        raise SessionEnvironmentUnavailable(
            f"session environment profile {profile_id!r} is not configured"
        )

    def _bin(self) -> str:
        return self._coder_bin or resolve_coder_bin()

    def _client(self) -> CoderClient:
        if self._client_factory is not None:
            return self._client_factory(self._bin(), self.url)
        return CoderClient(self._bin(), self.url, "", self.data_home, runner=_login_runner)

    async def prepare(
        self, session_key: str, profile_id: str, *, progress_key: Optional[str] = None
    ) -> PreparedRemoteSession:
        """Reserve, find-or-create, start and verify this session's workspace.

        ``progress_key`` is the session whose start is reported: a subagent
        prepares its root's workspace, but the start, and its cleanup, are its own."""
        from kiro_crew.coder.retention import session_lifecycle

        lifecycle = session_lifecycle(session_key)
        # Invalidate queued closes, then wait out an archive's stop/stamp.
        lifecycle.generation += 1
        async with lifecycle.lock:
            return await self._prepare(session_key, profile_id, progress_key or session_key)

    async def _prepare(
        self, session_key: str, profile_id: str, progress_key: str
    ) -> PreparedRemoteSession:
        profile = self.profile(profile_id)
        # Clear a pending deletion (or refuse mid-delete). Registry calls run
        # off-loop: its lock is single-shot on the loop.
        from kiro_crew.coder.retention import resume_check

        await asyncio.to_thread(resume_check, self.registry, session_key)
        client = self._client()
        try:
            owner, owner_id = await client.current_user()
        except CoderClientError as exc:
            raise SessionEnvironmentUnavailable(
                "the gateway is not signed in to Coder; run coder login on the gateway machine"
            ) from exc
        binding = await asyncio.to_thread(
            self.registry.allocate,
            session_key,
            template=profile.template,
            preset="",
            prefix=WORKSPACE_PREFIX,
            owner_name=owner,
            deployment_id=self.url,
        )
        created = False

        def verify_workspace(workspace: Any) -> None:
            if workspace.owner not in (owner, owner_id):
                raise SessionEnvironmentUnavailable(
                    "this session's workspace belongs to another Coder user"
                )
            if workspace.template != profile.template:
                raise SessionEnvironmentUnavailable(
                    "this session's workspace uses a different template"
                )
            if binding.workspace_uuid and binding.workspace_uuid != workspace.uuid:
                raise SessionEnvironmentUnavailable(
                    "this session's workspace name now names another workspace"
                )

        try:
            workspace = await client.get_workspace(binding.workspace_name)
            if workspace is not None:
                # Names are reusable: verify before start, and again after.
                verify_workspace(workspace)
            if workspace is None or workspace.status != _RUNNING:
                report_start_stage(progress_key, "provisioning")
            if workspace is None:
                if binding.workspace_uuid:
                    # Had a workspace and it is gone: never recreate silently.
                    raise SessionEnvironmentUnavailable(
                        "this session's workspace was deleted outside Kiro Crew"
                    )
                if binding.template != profile.template:
                    # Never created: record the template browse, health and the sweep verify.
                    binding = await asyncio.to_thread(
                        self.registry.replace, replace(binding, template=profile.template)
                    )
                created = True
                workspace = await client.create_workspace(
                    name=binding.workspace_name,
                    template=profile.template,
                    preset="",
                    stop_after_minutes=self.stop_after_minutes,
                )
            elif workspace.status != _RUNNING:
                if workspace.status not in _STARTABLE:
                    raise SessionEnvironmentUnavailable(
                        f"this session's workspace is {workspace.status or 'unavailable'}; try again shortly"
                    )
                workspace = await client.start_workspace(binding.workspace_name)
        except CoderClientError as exc:
            raise SessionEnvironmentUnavailable(
                f"Coder could not start the workspace: {exc}"
            ) from exc
        verify_workspace(workspace)
        if not binding.workspace_uuid or binding.state != _RUNNING:
            binding = await asyncio.to_thread(
                self.registry.replace,
                replace(binding, workspace_uuid=workspace.uuid, owner_id=owner_id, state=_RUNNING),
            )
        launch = RemoteWorkerLaunch(
            binding.binding_id,
            CoderShell(self._bin(), binding.workspace_name, self.url),
        )
        return PreparedRemoteSession(
            launch,
            profile.workdir,
            binding.workspace_name,
            profile.id,
            getattr(profile, "name", "") or profile.id,
            created=created,
        )

    async def prepare_if_chosen(self, session_key: str) -> Optional[PreparedRemoteSession]:
        """Prepare the chosen environment, or None when the session runs locally."""
        if not session_key:
            return None
        profile_id = await asyncio.to_thread(self.choices.get, session_key)
        if profile_id is None:
            return None
        return await self.prepare(session_key, profile_id)


async def prepare_for_session(
    session_key: Optional[str],
    *,
    before_compute: Optional[Callable[[], None]] = None,
) -> Optional[PreparedRemoteSession]:
    """A prepared remote session, or None to run locally.

    Remote only when a choice is recorded; a later failure raises, never falls back."""
    if not isinstance(session_key, str) or not session_key:
        return None
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.paths import data_home

    home = await asyncio.to_thread(data_home)
    choices = SessionEnvironmentChoices(home / "coder" / "session-choices.json")
    resolved = await asyncio.to_thread(choices.resolve_choice, session_key)
    if resolved is None:
        return None
    profile_id, owner_key, recorded_provider = resolved
    if recorded_provider == REMOVED_KIRO_CLOUD_PROVIDER_ID:
        # Its conversation lives in Kiro's cloud: neither runnable nor movable.
        raise SessionEnvironmentUnavailable(KIRO_CLOUD_REMOVED)
    # Cleared by the caller when the start ends (providers/acp.py).
    report_start_stage(session_key, "checking")
    # A server runner's chat is prepared before ``before_compute``: that check is
    # that this runtime can fence a workspace's tools, and the harness of such a
    # chat runs on the runner, so any harness may (SERVER_RUNNER_PROVIDERS).
    if recorded_provider == CONNECTED_SERVER_POOL_PROVIDER_ID:
        # The agent itself runs on a server's runner; nothing is prepared here
        # but the lease it runs in (connected_servers.runner_session).
        from kiro_crew.connected_servers.runner_session import prepare_runner_session

        return await prepare_runner_session(choices, session_key, owner_key, profile_id)  # type: ignore[return-value]
    if recorded_provider == CONNECTED_SERVER_FOLDER_PROVIDER_ID:
        # The same, in a shared folder's lease and one of the folder's sessions.
        from kiro_crew.connected_servers.folder_choices import prepare_folder_session

        return await prepare_folder_session(choices, session_key, owner_key, profile_id)  # type: ignore[no-any-return]
    if before_compute is not None:
        # Refuse an unsupported runtime before any workspace starts.
        before_compute()
    if recorded_provider == CONNECTED_COMPUTER_PROVIDER_ID:
        # The user's own computer: enrolled, never provisioned, never moved.
        from kiro_crew.connected_computers.provider import prepare_connected_session

        return await prepare_connected_session(session_key, profile_id)
    config = live.snapshot()
    if config is None:
        config = await asyncio.to_thread(KiroCrewConfig.load)
    section = config.session_environments
    # A sprite or boxd session is prepared by its own provider; None is Coder.
    vm = await prepare_vm_session(
        section, home, session_key, owner_key, profile_id, recorded_provider
    )
    if vm is not None:
        return vm
    environments = CoderSessionEnvironments(section, home)
    # Keyed by the owner, so a subagent reuses its root's workspace; the start
    # stage stays on the starting session, which clears it when the start ends.
    prepared = await environments.prepare(owner_key, profile_id, progress_key=session_key)
    from kiro_crew.coder.session_browse import session_health
    from kiro_crew.session_environment import register_remote_health

    # The [RESOURCES] refresh measures this session's workspace through Coder.
    register_remote_health(session_key, session_health)
    return prepared


async def forget_subagent_environment(child_key: str) -> None:
    """Mark a finished subagent's inherited environment row ended (best effort)."""
    if not child_key:
        return
    from kiro_crew.config.paths import data_home
    from kiro_crew.session_environment import forget_remote_health

    # In memory first: the child's health read must go even when the row cannot.
    forget_remote_health(child_key)
    try:
        home = await asyncio.to_thread(data_home)
        choices = SessionEnvironmentChoices(home / "coder" / "session-choices.json")
        await asyncio.to_thread(choices.forget_inherited, child_key)
    except Exception:  # noqa: BLE001 -- runs in a finished run's finally; must not raise
        logger.info("Could not drop the environment row of %s", child_key, exc_info=True)


async def inherit_environment_for_subagent(parent_key: str, child_key: str) -> bool:
    """Bind a subagent to its parent's environment; True when remote. Raises
    :class:`SessionEnvironmentUnavailable` when the choice cannot be read or written."""
    if not parent_key or not child_key:
        return False
    from kiro_crew.config.paths import data_home

    home = await asyncio.to_thread(data_home)
    choices = SessionEnvironmentChoices(home / "coder" / "session-choices.json")
    try:
        profile = await asyncio.to_thread(choices.inherit, child_key, parent_key)
    except (OSError, ValueError) as exc:
        raise SessionEnvironmentUnavailable(
            "could not give this subagent its parent's session environment"
        ) from exc
    return profile is not None

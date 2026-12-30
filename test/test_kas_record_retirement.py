"""A cron run's KAS session record goes once nothing in Kiro Crew can load it.

A ``persistent`` session ends with a runtime kill that keeps the engine's record. Two
cron paths delete such records through ``released_sessions``: the run-transcript
prune, for a stateless run, and the reset after a persistent job's run. A
writing-style rewrite's pending delete is synced to disk before its prompt.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew import history as history_mod
from kiro_crew import kas_record_retirement, released_sessions
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.cron_service.run_residue import (
    RUN_TRANSCRIPT_TTL_SECS,
    prune_stale_run_transcripts,
)
from kiro_crew.history import ConversationLog

JOB = "abcd1234"
RUN_KEY = f"cron:{JOB}:0f0f0f0f"
SID = "sess_3f2a9c1e-7b4d-4e8a-9c2f-1a2b3c4d5e6f"
OTHER_SID = "sess_0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d"
CHAT_MAP_KEY = "dashboard:chat-1-100"
NOW = 1_800_000_000.0
#: Later than any delete a test schedules at the real clock with no delay.
FAR = 4_000_000_000.0
#: A prune clock after the real one and one before it, so no verdict reads the real clock.
CLOCKS = (NOW, 1_000_000_000.0)


def _kas_provider(sid: str = SID) -> SimpleNamespace:
    return SimpleNamespace(is_kas_backend=True, session_id=sid)


def _entries() -> dict[str, dict]:
    directory = released_sessions.released_sessions_dir()
    if not directory.exists():
        return {}
    return {p.stem: json.loads(p.read_text()) for p in sorted(directory.glob("*.json"))}


def _due_ids(now: float) -> set[str]:
    return {e.session_id for e in released_sessions.due(now)}


# -- stateless cron runs ---------------------------------------------------------------


class TestAStatelessRunRegistersItsSession:
    def test_a_kas_run_writes_an_entry_owned_by_the_run_key(self):
        assert kas_record_retirement.note_stateless_run_session(RUN_KEY, _kas_provider())
        entry = _entries()[SID]
        assert entry["owner"] == RUN_KEY
        assert entry["backend"] == ACP_BACKEND_KAS
        # Not due before the run's transcript could be pruned for its age.
        assert entry["delete_at"] - entry["released_at"] > RUN_TRANSCRIPT_TTL_SECS

    @pytest.mark.parametrize("key", [f"cron:{JOB}", f"cron:{JOB}:reviewer", CHAT_MAP_KEY])
    def test_a_key_that_is_not_a_stateless_run_writes_nothing(self, key):
        assert not kas_record_retirement.note_stateless_run_session(key, _kas_provider())
        assert _entries() == {}

    def test_a_run_on_another_backend_writes_nothing(self):
        provider = SimpleNamespace(is_kas_backend=False, session_id=SID)
        assert not kas_record_retirement.note_stateless_run_session(RUN_KEY, provider)
        assert _entries() == {}


class TestARewritesEntryIsSyncedToDisk:
    """A writing-style rewrite's pending delete outlives a power loss after its prompt.
    Every other writer keeps the plain atomic write."""

    def test_only_the_rewrites_entry_syncs_its_file_folder_and_data_home(self, monkeypatch):
        # The folder exists before the rewrite, made with no sync as the sandbox's
        # pre-create makes it, and the data home that names it is synced all the same.
        writes: list[tuple[str, bool]] = []
        synced: list[Path] = []
        real_write = released_sessions.atomic_write
        directory = released_sessions.released_sessions_dir()
        directory.mkdir(parents=True, exist_ok=True)

        def write(path, content, **kwargs):
            writes.append((Path(path).stem, kwargs.get("fsync", False)))
            real_write(path, content, **kwargs)

        monkeypatch.setattr(released_sessions, "atomic_write", write)
        monkeypatch.setattr(
            released_sessions, "fsync_dir", lambda path, **_kw: synced.append(Path(path))
        )

        assert kas_record_retirement.register_record_retirement(SID, delay_secs=110.0)
        assert kas_record_retirement.note_stateless_run_session(RUN_KEY, _kas_provider(OTHER_SID))

        assert writes == [(SID, True), (OTHER_SID, False)]
        assert synced == [directory, directory.parent]
        assert set(_entries()) == {SID, OTHER_SID}

    def test_a_folder_a_cron_run_made_still_has_its_data_home_synced(self, monkeypatch, tmp_path):
        # The cron run's plain write makes the folder and syncs nothing. The rewrite after
        # it finds the folder there and still syncs the data home that names it.
        synced: list[Path] = []
        directory = tmp_path / "released-sessions"
        monkeypatch.setattr(released_sessions, "released_sessions_dir", lambda: directory)
        monkeypatch.setattr(
            released_sessions, "fsync_dir", lambda path, **_kw: synced.append(Path(path))
        )

        assert kas_record_retirement.note_stateless_run_session(RUN_KEY, _kas_provider(OTHER_SID))
        assert directory.is_dir() and synced == []
        assert kas_record_retirement.register_record_retirement(SID, delay_secs=110.0)

        assert synced == [directory, tmp_path]

    @pytest.mark.parametrize("new", [("released-sessions",), ("crew", "released-sessions")])
    def test_each_folder_the_entry_makes_has_its_parent_synced(self, monkeypatch, tmp_path, new):
        # A new folder is named only in its parent, so each parent up to the first folder
        # that existed is synced before the registration reports success.
        synced: list[Path] = []
        directory = tmp_path.joinpath(*new)
        monkeypatch.setattr(released_sessions, "released_sessions_dir", lambda: directory)
        monkeypatch.setattr(
            released_sessions, "fsync_dir", lambda path, **_kw: synced.append(Path(path))
        )

        assert kas_record_retirement.register_record_retirement(SID, delay_secs=110.0)

        made = [tmp_path.joinpath(*new[: depth + 1]) for depth in range(len(new))]
        assert synced == [directory, *(folder.parent for folder in reversed(made))]
        assert (directory / f"{SID}.json").is_file()

    @pytest.mark.parametrize("made_first", [False, True], ids=["new_folder", "folder_made_first"])
    def test_a_parent_sync_that_fails_refuses_the_registration(
        self, monkeypatch, tmp_path, made_first
    ):
        directory = tmp_path / "released-sessions"
        if made_first:
            directory.mkdir()
        monkeypatch.setattr(released_sessions, "released_sessions_dir", lambda: directory)

        def sync(path, **_kw):
            if Path(path) == tmp_path:
                raise OSError(errno.EIO, "the device did not take the write")

        monkeypatch.setattr(released_sessions, "fsync_dir", sync)
        assert not kas_record_retirement.register_record_retirement(SID, delay_secs=110.0)


@pytest.fixture
def log(tmp_path) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    return log


def _write_run(log: ConversationLog, key: str, *, mtime: float) -> None:
    with history_mod.allow_on_loop_persist():
        log.append(key, "user", "run")
        log.update_metadata(key, {"cron_run": "ephemeral"})
    os.utime(log._path(key), (mtime, mtime))


class TestThePruneDeletesTheRecordWithTheTranscript:
    """On the prune's own clock: one before the real one and one after it."""

    @pytest.mark.parametrize("now", CLOCKS)
    def test_a_pruned_run_makes_its_record_due_now(self, log, now):
        released_sessions.schedule(
            SID, backend=ACP_BACKEND_KAS, delay_secs=30 * 86400, now=now, owner=RUN_KEY
        )
        _write_run(log, RUN_KEY, mtime=now - RUN_TRANSCRIPT_TTL_SECS - 3600)
        assert SID not in _due_ids(now)

        assert prune_stale_run_transcripts(active_keys=frozenset(), now=now, log=log) == 1

        assert not log._path(RUN_KEY).exists()
        # Due at the prune's own time T, the reaper's wall clock: not later.
        assert _entries()[SID]["delete_at"] == now
        assert SID in _due_ids(now)

    @pytest.mark.parametrize("now", CLOCKS)
    def test_a_kept_run_keeps_its_record(self, log, now):
        released_sessions.schedule(
            SID, backend=ACP_BACKEND_KAS, delay_secs=30 * 86400, now=now, owner=RUN_KEY
        )
        _write_run(log, RUN_KEY, mtime=now - 60)

        assert prune_stale_run_transcripts(active_keys=frozenset(), now=now, log=log) == 0

        assert log._path(RUN_KEY).exists()
        assert SID not in _due_ids(now + 1)

    @pytest.mark.parametrize("now", CLOCKS)
    def test_only_the_pruned_runs_record_is_expedited(self, log, now):
        kept = f"cron:{JOB}:1a1a1a1a"
        released_sessions.schedule(
            SID, backend=ACP_BACKEND_KAS, delay_secs=30 * 86400, now=now, owner=RUN_KEY
        )
        released_sessions.schedule(
            OTHER_SID, backend=ACP_BACKEND_KAS, delay_secs=30 * 86400, now=now, owner=kept
        )
        _write_run(log, RUN_KEY, mtime=now - RUN_TRANSCRIPT_TTL_SECS - 3600)
        _write_run(log, kept, mtime=now - 60)

        prune_stale_run_transcripts(active_keys=frozenset(), now=now, log=log)

        assert _due_ids(now + 1) == {SID}


class TestTheCronClaimRegistersTheRunsSession:
    """The one place a cron run claims its session (``_acquire_with_model_fallback``)."""

    async def _claim(self, monkeypatch, key: str, provider) -> None:
        from unittest.mock import AsyncMock

        from cron_gateway_integration_helpers import _make_llm_job

        from kiro_crew import execution_context, mate_worker
        from kiro_crew.slack.gateway import GatewayOrchestrator

        monkeypatch.setattr(execution_context, "bind_session_execution", MagicMock())
        monkeypatch.setattr(mate_worker, "note_worker_session", MagicMock())
        gw = SimpleNamespace(sessions=MagicMock(), ctx_builder=SimpleNamespace(), _cfg=MagicMock())
        gw.sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
        # Composed onto the orchestrator, whose module globals its body runs on.
        await GatewayOrchestrator._acquire_with_model_fallback(
            gw, _make_llm_job(model=""), MagicMock(), key, "default"
        )

    @pytest.mark.asyncio
    async def test_a_stateless_kas_run_is_registered_at_its_claim(self, monkeypatch):
        await self._claim(monkeypatch, RUN_KEY, _kas_provider())

        assert _entries()[SID]["owner"] == RUN_KEY

    @pytest.mark.asyncio
    async def test_a_persistent_jobs_claim_registers_nothing(self, monkeypatch):
        await self._claim(monkeypatch, f"cron:{JOB}", _kas_provider())

        assert _entries() == {}


# -- a persistent cron job's ended session ----------------------------------------------

PERSISTENT_KEY = f"cron:{JOB}"


def _cron_gateway(provider, *, reset: bool = True, live_after: tuple[str, ...] = ()):
    """An orchestrator stand-in whose session manager holds *provider* on the key."""
    from unittest.mock import AsyncMock

    sessions = MagicMock()
    sessions.get_provider = MagicMock(
        side_effect=lambda key: provider if key in (PERSISTENT_KEY, RUN_KEY) else None
    )

    async def do_reset(key, **_kwargs):
        if reset:
            # What a real reset leaves: the key's session is gone; *live_after* still run.
            sessions.session_keys = MagicMock(return_value=list(live_after))
        return reset

    sessions.reset = AsyncMock(side_effect=do_reset)
    sessions.session_keys = MagicMock(return_value=[PERSISTENT_KEY])
    sessions.is_busy = MagicMock(return_value=not reset)
    sessions.turn_holder = MagicMock(return_value=None)
    return SimpleNamespace(
        sessions=sessions,
        subagent_mgr=None,
        _cron_injecting={},
        cron_svc=MagicMock(),
        _cron_runs_holding=set(),
    )


async def _end_run(gw, key: str = PERSISTENT_KEY) -> None:
    from cron_gateway_integration_helpers import _make_llm_job

    from kiro_crew.slack import gateway

    await gateway._cron_end_run_session(gw, _make_llm_job(id=JOB), key)


class TestAPersistentJobsEndedSessionIsDeleted:
    """A ``cron:`` key is never resumed, so the session its reset ended has no reader."""

    @pytest.mark.asyncio
    async def test_a_reset_that_ended_the_session_schedules_its_record_now(self):
        gw = _cron_gateway(_kas_provider())

        await _end_run(gw)

        gw.sessions.reset.assert_awaited_once()
        assert _entries()[SID].get("owner") is None
        assert SID in _due_ids(FAR)

    @pytest.mark.asyncio
    async def test_a_declined_reset_keeps_it(self):
        gw = _cron_gateway(_kas_provider(), reset=False)
        # The decline alone keeps it, even where the live list would not show the session.
        gw.sessions.session_keys = MagicMock(return_value=[])

        await _end_run(gw)

        assert _entries() == {}

    @pytest.mark.asyncio
    async def test_pending_sub_agents_keep_it(self):
        gw = _cron_gateway(_kas_provider())
        gw._cron_injecting[PERSISTENT_KEY] = 1

        await _end_run(gw)

        gw.sessions.reset.assert_not_awaited()
        assert _entries() == {}

    @pytest.mark.asyncio
    async def test_a_session_a_live_session_still_serves_keeps_it(self):
        gw = _cron_gateway(_kas_provider(), live_after=(PERSISTENT_KEY,))

        await _end_run(gw)

        assert _entries() == {}

    @pytest.mark.asyncio
    async def test_a_stateless_runs_session_is_left_to_the_prune(self):
        gw = _cron_gateway(_kas_provider())

        await _end_run(gw, RUN_KEY)

        assert _entries() == {}

    @pytest.mark.asyncio
    async def test_another_backend_keeps_it(self):
        gw = _cron_gateway(SimpleNamespace(is_kas_backend=False, session_id=SID))

        await _end_run(gw)

        assert _entries() == {}

    @pytest.mark.asyncio
    async def test_the_reset_after_the_last_sub_agent_schedules_it_too(self):
        from kiro_crew.slack.gateway import GatewayOrchestrator

        gw = _cron_gateway(_kas_provider())

        await GatewayOrchestrator._reset_cron_parent_when_idle(
            gw, SimpleNamespace(id="sub-1"), PERSISTENT_KEY
        )

        gw.sessions.reset.assert_awaited_once()
        assert SID in _due_ids(FAR)

    @pytest.mark.asyncio
    async def test_a_declined_reset_after_the_last_sub_agent_keeps_it(self):
        from kiro_crew.slack.gateway import GatewayOrchestrator

        gw = _cron_gateway(_kas_provider(), reset=False)
        gw.sessions.session_keys = MagicMock(return_value=[])

        await GatewayOrchestrator._reset_cron_parent_when_idle(
            gw, SimpleNamespace(id="sub-1"), PERSISTENT_KEY
        )

        assert _entries() == {}


class TestEveryFailureKeepsTheRecord:
    """A delete that cannot be shown safe, or cannot be written, is not scheduled."""

    def test_a_process_the_sandbox_launched_writes_nothing(self, monkeypatch):
        from kiro_crew import sandbox_launch_mark

        monkeypatch.setattr(sandbox_launch_mark, "launched_in_sandbox", lambda: True)

        assert not kas_record_retirement.note_stateless_run_session(RUN_KEY, _kas_provider())
        assert _entries() == {}

    @pytest.mark.parametrize("error", [OSError("disk full"), ValueError("bad id")])
    def test_an_entry_that_cannot_be_written_answers_false(self, monkeypatch, error):
        def refuse(*_args, **_kwargs):
            raise error

        monkeypatch.setattr(released_sessions, "schedule", refuse)

        assert not kas_record_retirement.note_stateless_run_session(RUN_KEY, _kas_provider())

    @pytest.mark.parametrize("sid", ["", None])
    def test_a_provider_with_no_session_id_writes_nothing(self, sid):
        provider = SimpleNamespace(is_kas_backend=True, session_id=sid)

        assert not kas_record_retirement.note_stateless_run_session(RUN_KEY, provider)
        assert (
            kas_record_retirement.ended_cron_session(
                _cron_gateway(provider).sessions, PERSISTENT_KEY
            )
            == ""
        )
        assert not kas_record_retirement.retire_ended_cron_session(MagicMock(), "")
        assert _entries() == {}

    def test_an_empty_prune_expedites_nothing(self):
        assert kas_record_retirement.expedite_run_records([]) == 0

    def test_an_unlistable_entry_folder_is_logged_not_raised(self, monkeypatch):
        def unlistable(*_args, **_kwargs):
            raise OSError("cannot list")

        monkeypatch.setattr(released_sessions, "expedite", unlistable)

        assert kas_record_retirement.expedite_run_records([RUN_KEY], now=NOW) == 0

    def test_an_unreadable_provider_reads_as_no_session(self):
        sessions = MagicMock()
        sessions.get_provider = MagicMock(side_effect=RuntimeError("registry busy"))

        assert kas_record_retirement.ended_cron_session(sessions, PERSISTENT_KEY) == ""

    def test_a_live_session_whose_provider_cannot_be_read_is_skipped(self):
        other = "sess_0b1c2d3e-0000-4a6b-8c7d-9e0f1a2b3c4d"
        sessions = MagicMock()
        sessions.session_keys = MagicMock(return_value=["broken", "cron:other"])
        providers = {"cron:other": SimpleNamespace(session_id=other)}

        def get_provider(key):
            if key == "broken":
                raise RuntimeError("torn down meanwhile")
            return providers[key]

        sessions.get_provider = MagicMock(side_effect=get_provider)

        assert kas_record_retirement.retire_ended_cron_session(sessions, SID)
        assert not kas_record_retirement.retire_ended_cron_session(sessions, other)

    def test_an_unreadable_live_list_keeps_the_record(self):
        sessions = MagicMock()
        sessions.session_keys = MagicMock(side_effect=RuntimeError("registry busy"))

        assert not kas_record_retirement.retire_ended_cron_session(sessions, SID)
        assert _entries() == {}

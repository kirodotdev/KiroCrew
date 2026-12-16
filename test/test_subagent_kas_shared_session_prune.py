"""The prune cleans a continued conversation's session only with the last run folder holding it."""

from __future__ import annotations

import json
import os
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.subagent_persistence as sp
from conftest import requires_symlinks
from kiro_crew import released_sessions, sandbox_launch_mark
from kiro_crew.subagent import SubagentManager
from kiro_crew.subagent_parts.run_limits import _CONVERSATION_TTL_SECS

RESULT_TTL = 3600
PAST_TTL = 2 * RESULT_TTL
SHARED = "sess_shared_chain"


@pytest.fixture(autouse=True)
def _not_sandboxed(_floor_monkeypatch):
    _floor_monkeypatch.setattr(sandbox_launch_mark, "launched_in_sandbox", lambda: False)


def _seed(agent_id, *, parent, keep, age, record=True, sid=SHARED, new=True, **more):
    """A run on *sid* from *parent*, live when *age* is None, with no record if not *record*."""
    key = f"subagent:{parent}" if parent else ""
    identity = dict(session_id=sid, provider="kas", keep=keep, conversation_key=key) | more
    if new:
        sp.create_agent_folder(agent_id, task=agent_id)
    sp.update_state(agent_id, **identity)
    if record:
        sp.remember_live_cleanup_identity(agent_id, **identity)
    if age is not None:
        sp.write_tombstone(agent_id, cause="delivered", recovery_action="none")
        _age(agent_id, age)


def _age(agent_id: str, age: float) -> None:
    ts_path = sp._agent_dir(agent_id) / "tombstone.json"
    tombstone = json.loads(ts_path.read_text())
    # flake-ok: back-dated on the live clock, far from either window's edge
    tombstone["died"] = time.time() - age
    ts_path.write_text(json.dumps(tombstone))


def _prune() -> None:
    sp.prune_stale_tombstones(7, RESULT_TTL)  # flake-ok: retention windows only


def _queued(session_id: str) -> bool:
    return (released_sessions.released_sessions_dir() / f"{session_id}.json").exists()


def _kept(*agent_ids: str) -> list[bool]:
    return [sp._agent_dir(agent_id).is_dir() for agent_id in agent_ids]


def test_pruning_a_released_first_run_keeps_the_session_a_kept_continuation_resumes():
    _seed("prune_first", parent="", keep=False, age=PAST_TTL)
    _seed("prune_newest", parent="prune_first", keep=True, age=60)
    _seed("prune_bare", parent="prune_first", keep=True, age=60, record=False)  # by state alone

    _prune()

    assert not _queued(SHARED)
    assert _kept("prune_first", "prune_newest", "prune_bare") == [False, True, True]


@pytest.mark.asyncio
async def test_a_first_runs_ttl_sweep_keeps_its_continuations_session(close_subagent_managers):
    idle = _CONVERSATION_TTL_SECS + 3600
    _seed("sweep_first", parent="", keep=True, age=idle)
    _seed("sweep_newest", parent="sweep_first", keep=True, age=60)
    sessions = MagicMock(forget_conversation=MagicMock(return_value=SHARED), reset=AsyncMock())
    sessions.conversation_provider = MagicMock(return_value="kas")
    manager = SubagentManager(sessions=sessions, ctx_builder=None)  # type: ignore[arg-type]
    now = time.monotonic()
    manager._conversations["subagent:sweep_first"] = now - idle
    manager._conversations["subagent:sweep_newest"] = now - 60

    await manager._sweep_conversations_async(now)

    assert "subagent:sweep_first" not in manager._conversations
    assert sp.read_state("sweep_first")["keep"] is False
    _prune()
    assert not _queued(SHARED)


@pytest.mark.parametrize(
    "middle_keep, newest_parent, newest_age",
    [(True, "hold_first", None), (True, "hold_middle", PAST_TTL), (False, "hold_first", PAST_TTL)],
    ids=["in_flight", "owner_kept", "owner_gone"],
)
def test_a_session_a_later_run_folder_records_outlives_the_first_runs_folder(
    middle_keep, newest_parent, newest_age
):
    """In ``owner_gone`` the sweep's grace keeps the others once the first folder goes."""
    _seed("hold_first", parent="", keep=False, age=PAST_TTL)
    _seed("hold_middle", parent="hold_first", keep=middle_keep, age=PAST_TTL)
    _seed("hold_newest", parent=newest_parent, keep=True, age=newest_age)

    _prune()

    assert not _queued(SHARED)
    assert _kept("hold_first", "hold_middle", "hold_newest") == [False, True, True]


@pytest.mark.parametrize(
    "ids, keep, parent, written",
    [
        (("gone_first", "gone_middle", "gone_newest"), True, 0, 3),
        (("gone_first", "gone_middle", "gone_newest"), False, 1, 3),
        (("gone_c", "gone_b", "gone_a"), False, 1, 3),
        (("lost_first", "lost_middle", "lost_newest"), True, 0, 0),
        (("lost_first", "lost_middle", "lost_newest"), True, 0, 1),
    ],
    ids=["one_conversation", "chain_released", "newest_first", "published_only", "first_recorded"],
)
def test_the_last_folder_that_records_a_session_queues_its_delete(ids, keep, parent, written):
    past = PAST_TTL + sp._UNREADABLE_STATE_GRACE_SECS
    _seed(ids[0], parent="", keep=False, age=past)
    _seed(ids[1], parent=ids[0], keep=keep, age=past)
    _seed(ids[2], parent=ids[parent], keep=True, age=past)
    _seed("gone_acp", parent="", keep=True, age=60, provider="acp")  # the same id elsewhere
    sp.publish_live_cleanup_identity(ids[0], session_id="sess_later", provider="kas")
    for agent_id in ids[written:]:  # their writes failed, as did the one for sess_later
        os.remove(sp._CleanupIdentitySweepReader(sp._subagents_dir()).record_file(agent_id))

    _prune()

    assert _queued(SHARED) and _queued("sess_later")
    assert _kept(*ids) == [False, False, False]


@pytest.mark.parametrize("bare", ["never_written", "unreadable", "second_generation", "published"])
@pytest.mark.parametrize("until", ["its_folder_goes", "the_window_closes"])
def test_a_folder_with_no_trusted_record_keeps_the_session_until_it_goes(bare, until, monkeypatch):
    _seed("bare_first", parent="", keep=False, age=None)
    # Its own later session, which a continue of it resumes, stays while the folder does.
    _seed("bare_first", parent="", keep=False, age=PAST_TTL, sid="sess_bare_own", new=False)
    sid, rec = "sess_bare_gen1" if bare == "second_generation" else SHARED, bare != "never_written"
    _seed("bare_newest", parent="bare_first", keep=True, age=60, record=rec, sid=sid)
    record = sp._CleanupIdentitySweepReader(sp._subagents_dir()).record_file("bare_newest")
    if bare == "unreadable":  # a record that does not parse, and a restart lost the live identity
        with open(record, "w", encoding="utf-8") as fh:
            fh.write("{")
        monkeypatch.delitem(sp._LIVE_CLEANUP_IDENTITIES, "bare_newest")
    elif bare == "second_generation":  # only its state names the session it moved on to
        sp.update_state("bare_newest", session_id=SHARED)
    elif bare == "published":  # published in this process, and its record's write failed
        os.remove(record)

    _prune()

    assert not _queued(SHARED) and not _queued("sess_bare_own")
    assert _kept("bare_first", "bare_newest") == [True, True]

    if until == "its_folder_goes":
        sp.delete_agent_folder("bare_newest")
    else:
        _age("bare_first", sp._UNRECLAIMABLE_LOOKUP_MAX_AGE_SECS + PAST_TTL)
    _prune()

    assert _queued(SHARED) and _queued("sess_bare_own")
    assert _kept("bare_first", "bare_newest") == [False, until == "the_window_closes"]


@pytest.mark.parametrize("made_first", [False, True], ids=["made_mid_sweep", "named_mid_sweep"])
def test_a_continue_made_during_the_sweep_keeps_the_session(monkeypatch, made_first):
    _seed("late_a", parent="", keep=False, age=PAST_TTL, sid="sess_late_a")
    _seed("late_first", parent="", keep=False, age=PAST_TTL)
    if made_first:
        sp.create_agent_folder("late_newest", task="late_newest")
    read_state, continued = sp.read_state, []

    def continue_first(agent_id):
        # Read after the sweep listed the folders and decided for late_a.
        if agent_id == "late_first" and not continued:
            continued.append(agent_id)
            _seed("late_newest", parent=agent_id, keep=True, age=None, new=not made_first)
        return read_state(agent_id)

    monkeypatch.setattr(sp, "read_state", continue_first)
    _prune()

    assert _queued("sess_late_a") and not _queued(SHARED)
    assert _kept("late_a", "late_first", "late_newest") == [False, False, True]


def test_a_holder_whose_folder_goes_once_it_is_read_holds_nothing(monkeypatch):
    _seed("read_first", parent="", keep=False, age=PAST_TTL)
    _seed("read_newest", parent="read_first", keep=True, age=60)
    run_sessions, remove = sp._run_sessions, sp.delete_agent_folder
    # Each folder the holder check reads goes, with its record, once it was read.
    monkeypatch.setattr(sp, "_run_sessions", lambda d, r: [run_sessions(d, r), remove(d.name)][0])
    _prune()
    assert _queued(SHARED) and _kept("read_first", "read_newest") == [False, False]


def test_the_holder_check_reads_a_record_once_and_each_state_once_a_sweep(monkeypatch):
    _seed("memo_kept", parent="", keep=True, age=60)
    sp.create_agent_folder("memo_running", task="memo_running")
    cls = sp._CleanupIdentitySweepReader
    read, reads = cls.read, []
    monkeypatch.setattr(cls, "read", lambda r, a, *x: reads.append(a) or read(r, a, *x))
    read_state, states = sp._read_state_at, []
    monkeypatch.setattr(sp, "_read_state_at", lambda d: states.append(d.name) or read_state(d))
    for sids in (("sess_due1", "sess_due2"), ("sess_due3",)):
        for sid in sids:
            _seed(sid, parent="", keep=False, age=PAST_TTL, sid=sid)
        _prune()
        assert all(map(_queued, sids))
    assert reads.count("memo_kept") == 1 and states.count("memo_kept") == 2
    record = cls(sp._subagents_dir()).record_file("memo_running")
    assert "memo_running" not in reads and not os.path.exists(os.path.dirname(record))
    state = sp._agent_dir("memo_kept") / "state.json"
    before, text = os.stat(state), state.read_text(encoding="utf-8")
    with open(state, "r+", encoding="utf-8") as fh:  # in place, the same size and mtime
        fh.write(text.replace(f'"{SHARED}"', '"sess_due4"'.ljust(len(SHARED) + 2)))
    os.utime(state, ns=(before.st_atime_ns, before.st_mtime_ns))
    _seed("sess_due4", parent="", keep=False, age=PAST_TTL, sid="sess_due4")
    _prune()
    assert not _queued("sess_due4")


CHAIN_SID = "6f1c2a7e-0b5d-4c3e-9a8f-2d4b6c8e0a1f"  # Codex takes only a lower-case UUID
CHAIN = ("chain_first", "chain_newest")


def _chain(tmp_path, provider, newest_home, *, ages, newest_keep):
    """*CHAIN* on one *provider* session, the newest in Codex home *newest_home*: each's file.

    Home ``alias`` is a link to the first run's home ``one``."""
    files = []
    if newest_home == "alias":
        (tmp_path / "one").mkdir()
        (tmp_path / "alias").symlink_to(tmp_path / "one", target_is_directory=True)
    for agent_id, parent, keep, age, home in (
        (CHAIN[0], "", False, ages[0], "one"),
        (CHAIN[1], CHAIN[0], newest_keep, ages[1], newest_home),
    ):
        store = {"codex_home": str(tmp_path / home)} if provider == "codex" else {}
        path = sp.kiro_sessions_dir() / f"{CHAIN_SID}.jsonl"
        if store:
            path = tmp_path / home / "sessions" / "2026" / "12" / "15"
            path /= f"rollout-2026-12-15T10-00-00-{CHAIN_SID}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n", encoding="utf-8")
        files.append(path)
        _seed(
            agent_id, parent=parent, keep=keep, age=age, sid=CHAIN_SID, provider=provider, **store
        )
    return files


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider, newest_home, answer",
    [
        ("acp", "one", "not_disposed"),
        ("codex", "one", "not_disposed"),
        ("codex", "two", "released"),
        pytest.param("codex", "alias", "not_disposed", marks=requires_symlinks),
    ],
    ids=["kiro_cli", "codex", "codex_another_home", "codex_same_home_by_link"],
)
async def test_a_release_keeps_the_session_a_continuation_records_in_its_store(
    provider, newest_home, answer, tmp_path, close_subagent_managers
):
    first, newest = _chain(tmp_path, provider, newest_home, ages=(60, 60), newest_keep=True)
    sessions = MagicMock(forget_conversation=MagicMock(return_value=CHAIN_SID))
    sessions.conversation_provider = MagicMock(return_value=provider)
    manager = SubagentManager(sessions=sessions, ctx_builder=None)  # type: ignore[arg-type]

    ok, detail = await manager.release_conversation_async(CHAIN[0])

    assert ok and detail.split(":")[0] == answer
    assert [first.exists(), newest.exists()] == [answer == "not_disposed", True]


@pytest.mark.parametrize(
    "provider, newest_home, newest_due",
    [
        ("acp", "one", False),
        ("codex", "one", False),
        ("codex", "two", False),
        ("acp", "one", True),
        pytest.param("codex", "alias", False, marks=requires_symlinks),
    ],
    ids=["kiro_cli", "codex", "codex_another_home", "last_folder", "codex_same_home_by_link"],
)
def test_a_prune_keeps_the_session_a_continuation_records_in_its_store(
    provider, newest_home, newest_due, tmp_path
):
    past = PAST_TTL + sp._UNREADABLE_STATE_GRACE_SECS
    ages = (past, past if newest_due else 60)
    first, newest = _chain(tmp_path, provider, newest_home, ages=ages, newest_keep=not newest_due)

    _prune()

    held = newest_home != "two" and not newest_due
    assert [first.exists(), newest.exists()] == [held, held or newest_home == "two"]
    assert _kept(*CHAIN) == [False, not newest_due]


def test_a_folder_kept_for_its_scratch_parent_keeps_its_session(monkeypatch):
    from kiro_crew import agent_scratch_trees

    _seed("bf_run", parent="", keep=False, age=PAST_TTL, sid="sess_bf")
    sp.update_state("bf_run", parent_session="dashboard:chat-1-1790000000")
    monkeypatch.setattr(agent_scratch_trees, "backfill_parent", lambda key, parent: False)
    _prune()
    assert not _queued("sess_bf") and _kept("bf_run") == [True]

    monkeypatch.setattr(agent_scratch_trees, "backfill_parent", lambda key, parent: True)
    _prune()
    assert _queued("sess_bf") and _kept("bf_run") == [False]


@pytest.mark.parametrize("named", ["sess_now", "sess_old"], ids=["named_last", "named_first"])
@pytest.mark.parametrize("past", [False, True], ids=["in_window", "past_window"])
def test_a_folder_a_failed_cleanup_keeps_still_has_the_session_it_names(named, past, monkeypatch):
    """Inside the retry window the kept folder still has it; past it every session goes."""
    failing = "sess_old" if named == "sess_now" else "sess_now"
    age = PAST_TTL + (sp._UNRECLAIMABLE_LOOKUP_MAX_AGE_SECS if past else 0)
    _seed("fail_run", parent="", keep=False, age=None, sid="sess_old")
    _seed("fail_run", parent="", keep=False, age=age, sid="sess_now", new=False)
    sp.update_state("fail_run", session_id=named)
    cleanup = sp._cleanup_session_files_sync
    monkeypatch.setattr(
        sp, "_cleanup_session_files_sync", lambda s, *a, **k: s != failing and cleanup(s, *a, **k)
    )

    _prune()

    assert _queued(named) == past and _kept("fail_run") == [not past]

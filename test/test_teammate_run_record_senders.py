"""What a sub-agent run keeps through a restart: one mark, "a teammate's words are in here".

The session record and a teammate's steer, before it is delivered, set
``turn_sender.RECORD_MARK_KEY`` on the run's record and on its conversation's first run's
record. It is never cleared. A continuation that comes through a restart reads only that
first record (``deny_override.continuation_senders_known``): marked, or unreadable, it
takes no chat mode and asks. Before a restart nothing changes; the live senders decide.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from teammate_caller import enable_teammates

from kiro_crew import subagent_persistence_layout
from kiro_crew.dashboard import deny_override
from kiro_crew.shared_crew import turn_sender
from kiro_crew.subagent_parts import admission_surface
from kiro_crew.subagent_persistence import read_state, update_state

WHO = ("ssm:a11ce0000001",)


@pytest.fixture(autouse=True)
def _shared_crew(_floor_monkeypatch):
    enable_teammates(_floor_monkeypatch)


@pytest.fixture
def records(tmp_path, monkeypatch):
    monkeypatch.setattr(subagent_persistence_layout, "_SUBAGENTS_DIR", tmp_path)

    def write(agent_id: str, raw: str | None = None, **fields) -> None:
        folder = tmp_path / agent_id
        folder.mkdir()
        (folder / "state.json").write_text(
            json.dumps(fields) if raw is None else raw, encoding="utf-8"
        )

    return write


def _state() -> SimpleNamespace:
    return SimpleNamespace(subagents=SimpleNamespace(_agents={}))


async def _continued(state, conv_id: str) -> tuple[bool, tuple[str, ...]]:
    """Whether a continuation after a restart follows the mode, and who it rests on."""
    known = await deny_override.continuation_senders_known(state, conv_id)
    with deny_override.spawn_mode(None, known, ()):
        senders = admission_surface._take_spawn_senders(
            state.subagents, "next", False, f"subagent:{conv_id}"
        )
    return known, senders


@pytest.mark.asyncio
async def test_an_owner_only_conversation_keeps_its_mode_after_a_restart(records) -> None:
    """What most people have: no teammate ever wrote, so nothing is marked or asked."""
    records("r0", conversation_key="", cwd="/w")
    records("r1", conversation_key="subagent:r0")
    assert await _continued(_state(), "r0") == (True, ())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "record",
    [
        {turn_sender.RECORD_MARK_KEY: True},
        {"spawn_senders": list(WHO)},  # this branch's earlier builds
    ],
    ids=["marked", "a-sender-list"],
)
async def test_a_marked_conversation_asks_after_a_restart(records, record) -> None:
    records("r0", conversation_key="", **record)
    assert await _continued(_state(), "r0") == (False, turn_sender.UNNAMED)


@pytest.mark.asyncio
async def test_an_unreadable_first_record_counts_as_marked(records) -> None:
    records("r0", raw="{not json")
    assert await _continued(_state(), "r0") == (False, turn_sender.UNNAMED)


@pytest.mark.asyncio
async def test_with_no_shared_crew_no_record_is_read(records, _floor_monkeypatch) -> None:
    """No teammate exists, so not even an unreadable record makes the owner ask."""
    _floor_monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    records("r0", raw="{not json")
    assert await _continued(_state(), "r0") == (True, ())


@pytest.mark.asyncio
async def test_a_conversation_that_started_here_is_decided_live(records) -> None:
    """Before a restart nothing changes: no record is read."""
    state = _state()
    with deny_override.spawn_mode(None, True, WHO):
        admission_surface._take_spawn_senders(state.subagents, "r0", False, "")
    records("r0", conversation_key="", **{turn_sender.RECORD_MARK_KEY: True})
    assert await deny_override.continuation_senders_known(state, "r0") is True


def test_an_empty_sender_list_from_this_branch_is_no_mark() -> None:
    assert turn_sender.record_marked({"spawn_senders": []}) is False
    assert turn_sender.record_marked({}) is False


def test_a_record_with_the_mark_reads_as_before(records) -> None:
    """What a build that keeps no mark reads of a new record: every field it knows."""
    records("r0", cwd="/w", keep=True, conversation_key="", **{turn_sender.RECORD_MARK_KEY: True})
    state = read_state("r0")
    assert state is not None and state["cwd"] == "/w" and state["keep"] is True
    assert update_state("r0", session_id="s1") is True
    assert read_state("r0")[turn_sender.RECORD_MARK_KEY] is True, "a merge keeps the field"


@pytest.mark.asyncio
async def test_a_continuations_mark_reaches_its_first_runs_record(records) -> None:
    """So the one record a continuation after a restart reads names every run of it."""
    records("r0", conversation_key="")
    records("r1", conversation_key="subagent:r0")

    async def write(run, _what, **fields):
        return update_state(run.id, **fields)

    run = SimpleNamespace(id="r1", conversation_key="subagent:r0", _folder_seeded=True)
    manager = SimpleNamespace(_write_state_off_loop=write)
    assert await turn_sender.save_mark(manager, run)
    assert read_state("r0")[turn_sender.RECORD_MARK_KEY] is True
    assert read_state("r1")[turn_sender.RECORD_MARK_KEY] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("seeded", "writes", "saved"),
    [(False, None, True), (True, True, True), (True, False, False), (True, "raise", False)],
    ids=["not-seeded", "written", "skipped", "raised"],
)
async def test_a_steer_that_adds_a_teammate_marks_the_run_first(seeded, writes, saved) -> None:
    """The route refuses the steer when the run's record could not take the mark."""
    seen: list[dict] = []

    async def write(_run, _what, **fields):
        if writes == "raise":
            raise OSError("disk")
        seen.append(fields)
        return writes

    run = SimpleNamespace(id="r0", conversation_key="", _folder_seeded=seeded)
    assert await turn_sender.save_mark(SimpleNamespace(_write_state_off_loop=write), run) is saved
    if seeded and writes is True:
        assert seen == [{turn_sender.RECORD_MARK_KEY: True}]


@pytest.mark.asyncio
async def test_a_main_build_record_that_withholds_the_owners_grants_still_does(
    records, monkeypatch
) -> None:
    """A run a non-owner's channel turn reached (``owner_grants_withheld``, no mark): its
    resume after a restart still dispatches withheld and follows no chat mode."""
    from kiro_crew import subagent_restart_resume as resume
    from kiro_crew.messaging import owner_grants

    record = {"id": "r0", "conversation_key": "", "session_id": "s1", "owner_grants_withheld": True}
    records("r0", **record)
    seen: list[tuple[bool, bool, tuple[str, ...]]] = []

    async def _continue(*_a, **_k):
        seen.append(
            (
                owner_grants.DISPATCH_WITHHELD.get(),
                deny_override.SPAWN_FOLLOWS_CHAT_MODE.get(),
                deny_override.SPAWN_SENDERS.get(),
            )
        )
        return SimpleNamespace(id="r1", done=False, error="")

    monkeypatch.setattr(resume, "_refusal", lambda _s: "")
    monkeypatch.setattr("kiro_crew.session_map.session_files_resumable", lambda *_a: True)
    monkeypatch.setattr(resume, "resumes_so_far", lambda *_a, **_k: 0)
    monkeypatch.setattr(resume, "note_resumes", lambda *_a, **_k: True)
    manager = SimpleNamespace(recorded_cwd=lambda _i: "", continue_conversation_async=_continue)
    assert await resume.resume_orphan(manager, "r0", record) == "r1"
    assert seen == [(True, False, ())]
    # The mark is not what withholds it: the record has none and still withholds.
    assert turn_sender.record_marked(record) is False


@pytest.mark.asyncio
async def test_an_owner_run_a_teammate_steered_on_a_main_build_ends_as_main_leaves_it(
    records,
) -> None:
    """On main a teammate's steer ends the run's chat mode and saves nothing about it, and
    after a restart the owner's continuation answers as the owner's turn does. Here the
    unmarked record is read the same way: no wider, and no narrower."""
    records("r0", conversation_key="", session_id="s1", cwd="/w")
    for asking_follows in (True, False):
        state = _state()
        known = await deny_override.continuation_senders_known(state, "r0")
        with deny_override.spawn_mode(None, asking_follows and known, ()):
            follows = deny_override.SPAWN_FOLLOWS_CHAT_MODE.get()
            senders = admission_surface._take_spawn_senders(
                state.subagents, "r1", False, "subagent:r0"
            )
        assert (follows, senders) == (asking_follows, ()), "as main: the asking turn decides"

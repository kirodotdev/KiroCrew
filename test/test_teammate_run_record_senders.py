"""A sub-agent run's senders travel through a restart in its ``state.json``.

The session record and a steer that adds someone write ``spawn_senders``
(``turn_sender.RECORD_SENDERS_KEY``). A continuation no held run names reads them back
(``deny_override.continuation_senders_known``). A record an older build wrote has no
such field: the continuation then follows no mode in a chat a teammate may have written
in, and is as before in one where none did. A build that does not know the field reads
the record as before.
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
from kiro_crew.subagent_persistence_state import read_state, update_state

WHO = ("ssm:a11ce0000001",)


@pytest.fixture
def records(tmp_path, monkeypatch):
    monkeypatch.setattr(subagent_persistence_layout, "_SUBAGENTS_DIR", tmp_path)

    def write(agent_id: str, **fields) -> None:
        folder = tmp_path / agent_id
        folder.mkdir()
        (folder / "state.json").write_text(json.dumps(fields), encoding="utf-8")

    return write


def _state() -> SimpleNamespace:
    slot = SimpleNamespace(key="chat-1")
    manager = SimpleNamespace(_agents={})
    return SimpleNamespace(subagents=manager, owner_id="", get_slot=lambda _k: slot)


@pytest.fixture
def chat_participants(monkeypatch):
    """Who wrote in the chat, as ``participants.ordered`` lists them."""
    people: list[dict] = []
    monkeypatch.setattr("kiro_crew.shared_crew.participants.ordered", lambda _slot: people)
    return people


def test_a_record_an_older_build_wrote_names_nobody_known() -> None:
    assert turn_sender.recorded({"conversation_key": "subagent:r0"}) is None
    assert turn_sender.recorded({turn_sender.RECORD_SENDERS_KEY: []}) == ()
    assert turn_sender.recorded({turn_sender.RECORD_SENDERS_KEY: list(WHO)}) == WHO


def test_a_record_with_the_senders_reads_as_before(records) -> None:
    """What a build that keeps no senders reads of a new record: every field it knows."""
    records("r0", cwd="/w", keep=True, conversation_key="", **{"spawn_senders": list(WHO)})
    state = read_state("r0")
    assert state is not None and state["cwd"] == "/w" and state["keep"] is True
    assert update_state("r0", session_id="s1") is True
    assert read_state("r0")["spawn_senders"] == list(WHO), "a merge keeps the field"


@pytest.mark.asyncio
async def test_a_continuation_after_a_restart_names_the_saved_senders(
    records, _floor_monkeypatch
) -> None:
    enable_teammates(_floor_monkeypatch)
    records("r0", conversation_key="", **{turn_sender.RECORD_SENDERS_KEY: list(WHO)})
    records("r1", conversation_key="subagent:r0", **{turn_sender.RECORD_SENDERS_KEY: []})
    state = _state()
    assert await deny_override.continuation_senders_known(state, "r0", "dashboard:chat-1")
    with deny_override.spawn_mode(None, True, ()):
        senders = admission_surface._take_spawn_senders(state.subagents, "r2", False, "subagent:r0")
    assert senders == WHO


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("preview", "teammate_wrote", "follows"),
    [(True, True, False), (True, False, True), (False, True, True)],
    ids=["a-teammate-wrote", "only-the-owner-wrote", "no-shared-crew"],
)
async def test_a_continuation_of_an_older_builds_record(
    records, chat_participants, _floor_monkeypatch, preview, teammate_wrote, follows
) -> None:
    if preview:
        enable_teammates(_floor_monkeypatch)
    else:
        _floor_monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    if teammate_wrote:
        chat_participants.append({"id": "ssm-teammate-principal"})
    records("r0", conversation_key="")
    state = _state()
    known = await deny_override.continuation_senders_known(state, "r0", "dashboard:chat-1")
    assert known is follows


@pytest.mark.asyncio
async def test_a_held_run_answers_without_reading_the_records(records) -> None:
    state = _state()
    state.subagents._agents["r0"] = SimpleNamespace(id="r0", conversation_key="")
    # No record at all: a held run of the conversation names who it rests on.
    assert await deny_override.continuation_senders_known(state, "r0", "dashboard:chat-1")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("seeded", "writes", "saved"),
    [(False, None, True), (True, True, True), (True, False, False), (True, "raise", False)],
    ids=["not-seeded", "written", "skipped", "raised"],
)
async def test_a_steer_that_adds_a_teammate_saves_them_first(seeded, writes, saved) -> None:
    """The route refuses the steer when the record could not take them
    (``run_control._senders_saved``)."""
    from kiro_crew.dashboard.messaging_api.run_control import _senders_saved

    seen: list[dict] = []

    async def write(_run, _what, **fields):
        if writes == "raise":
            raise OSError("disk")
        seen.append(fields)
        return writes

    run = SimpleNamespace(id="r0", _folder_seeded=seeded, _spawn_senders=WHO)
    state = SimpleNamespace(subagents=SimpleNamespace(_write_state_off_loop=write))
    assert await _senders_saved(state, run) is saved
    if seeded and writes is True:
        assert seen == [{turn_sender.RECORD_SENDERS_KEY: list(WHO)}]

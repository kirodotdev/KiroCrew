"""Which running turns a planned restart records for the next boot to resume.

A one-request ``POST /v1/responses`` turn is left out: its caller has gone, and
resuming it would run tools nobody waits for. Every other running turn is recorded,
the frozen ``/v1/chat/completions`` route's one-request sessions included.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from chat_resume_all_helpers import dispatched_fixture  # noqa: F401
from chat_resume_all_helpers import _drain, _frames, _interrupted
from chat_test_helpers import _make_state

from kiro_crew import remote_turn
from kiro_crew.dashboard import crew_api_responses
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry
from kiro_crew.dashboard import restart_resume


def _slot(*, running: bool = True, exempt: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        _turn_in_flight_generation=1 if running else 0, _dashboard_card_exempt=exempt
    )


@pytest.mark.asyncio
async def test_a_planned_restart_records_every_running_turn_but_a_one_request_api_turn(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(restart_resume, "config_dir", lambda: tmp_path)
    state = SimpleNamespace(
        _slots={
            "chat-1": _slot(),
            "idle": _slot(running=False),
            # The Crew API's one-request session, named and marked by its route.
            "resp-0123abcd": _slot(exempt=True),
            # The frozen route's one-request session.
            "oai-chatcmpl-1": _slot(exempt=True),
            # A person's own chat that happens to carry the prefix.
            "resp-notes": _slot(),
        }
    )
    await restart_resume.record_running_slots(state)
    recorded = json.loads(restart_resume.intent_path().read_text(encoding="utf-8"))
    assert recorded == ["chat-1", "oai-chatcmpl-1", "resp-notes"]


@pytest.fixture(params=["revoked", "expired"])
def ended_turn(request, tmp_path, monkeypatch) -> str:
    """The session name of a turn whose remote credential has ended, by the real record."""
    clock = SimpleNamespace(now=1_000_000.0)
    monkeypatch.setattr(la, "sel", MagicMock())
    monkeypatch.setattr(entry, "sel", MagicMock())
    store = la.LocalAuthorization(tmp_path / "grants" / "state.json", b"k" * 32, lambda: clock.now)
    terms = entry.EntryTerms(
        "Night runner", ["responses:write"], [], {}, None, 1, la.KIND_OWNER_REMOTE
    )
    grant_id = entry.create(store, terms, caller="owner")[0]["grant_id"]
    assert store.works_now(grant_id)
    if request.param == "revoked":
        assert store.revoke_grant(grant_id, caller="owner")
    else:
        clock.now += 24 * 3600
    assert not store.works_now(grant_id)
    return remote_turn.SLOT_PREFIX + "0123abcd" * 4


@pytest.mark.asyncio
async def test_a_turn_of_an_ended_remote_credential_is_not_recorded(
    ended_turn, tmp_path, monkeypatch
):
    monkeypatch.setattr(restart_resume, "config_dir", lambda: tmp_path)
    state = SimpleNamespace(_slots={"chat-1": _slot(), ended_turn: _slot(exempt=True)})
    await restart_resume.record_running_slots(state)
    recorded = json.loads(restart_resume.intent_path().read_text(encoding="utf-8"))
    assert recorded == ["chat-1"]


def test_a_turn_of_an_ended_remote_credential_is_not_resumed_when_a_record_names_it(
    ended_turn, tmp_path, monkeypatch, dispatched
):
    """The record is a file sandboxed code can write, and a crash can leave the tab open."""
    monkeypatch.setattr(restart_resume, "config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    for name in ("chat-1", ended_turn):
        _interrupted(state.get_or_create_slot(name))
    restart_resume.write_intent([ended_turn, "chat-1"])

    async def _boot() -> None:
        await restart_resume.resume_after_restart(state)
        await _drain(state)

    frames = _frames(state)
    asyncio.run(_boot())
    ((_event, outcome),) = [c.args for c in frames.call_args_list]
    assert outcome["resumed"] == ["chat-1"]
    dispatched.started.assert_awaited_once()


def test_the_prefix_is_the_one_the_responses_route_names_its_session_with():
    """Both of them: the owner's own turn, and one of the owner's remote credential."""
    source = crew_api_responses.__file__
    with open(source, encoding="utf-8") as handle:
        text = handle.read()
    prefix = restart_resume.ONE_REQUEST_API_PREFIX
    assert f'owners = "{prefix}" if remote is None else remote_turn.SLOT_PREFIX\n' in text
    assert "slot_key = (owners if grant is None else GRANT_SLOT_PREFIX) + " in text
    assert remote_turn.SLOT_PREFIX.startswith(prefix)

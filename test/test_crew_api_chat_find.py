"""How a Crew API route that names one chat finds it: the chats it reaches are those
``GET /v1/crew/chats`` lists to the same caller, and it builds that chat's row alone. An
open chat the caller may not see is looked up as an id no chat has is: no row is built.

A real dashboard state with one chat of each kind the list leaves out.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard import (
    crew_api_chat_items,
    crew_api_chat_rows,
    crew_api_chat_stream_route,
    crew_api_chats,
)
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.state import visibility_fields
from kiro_crew.shared_crew.contracts import AttributionAvailability, SessionAttribution
from kiro_crew.shared_crew.identity import ssm_principal

OWNER = "U_HOST_OWNER"
GRANT = "grt_aaaaaaaaaaaaaaaa"
MINE, KIM = ssm_principal("f00dfeed0001", "Own"), ssm_principal("f00dfeed0002", "Kim")
_KEY = crew_api_chat_rows.id_key(b"s" * 32)


@pytest.fixture(params=[False, True], ids=["alone", "shared_crew"])
def state(request, tmp_path: Path, monkeypatch) -> Any:
    """Chats of every kind, with Shared Crew off and on."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.token_secret._get_secret", lambda: b"s" * 32)
    monkeypatch.setattr("kiro_crew.dashboard.crew_api_models.usable_models", lambda: [])
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: request.param)
    monkeypatch.setattr(
        "kiro_crew.shared_crew.owner.owner_principal_ids", lambda _owner: frozenset({MINE.id})
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.local_authorization.gateway_local_authorization",
        lambda: SimpleNamespace(chat_list_access=lambda _grant: (False, False)),
    )
    made = _make_state(tmp_path)
    made.owner_id = OWNER

    def chat(key: str, *, by: Any = MINE, **fields: Any) -> None:
        slot = made.get_or_create_slot(key, memory_mode=fields.pop("memory_mode", "persistent"))
        slot._attribution = SessionAttribution(
            creator=by, availability=AttributionAvailability.RECORDED
        )
        for name, value in fields.items():
            setattr(slot, name, value)

    chat("plain")
    chat("incognito", memory_mode="incognito")
    chat("temporary", memory_mode="temporary")
    chat("turning", _pending_memory_mode="incognito")
    chat("notes-1", _app="notes")
    chat("grant_chat_a", _app=f"local-grant:{GRANT}")
    chat("grant_chat_b", _app="local-grant:grt_bbbbbbbbbbbbbbbb")
    chat("channel", channel_origin=True)
    chat("slack", linked_session_key="slack:C1:1700000000.000100")
    chat("exempt", _dashboard_card_exempt=True)
    chat("resp-g-abc")
    chat("workflow-9", linked_session_key="dashboard:elsewhere")
    chat("kims", by=KIM)
    # Two slots on one transcript: both listed, or only one of them.
    chat("twin_a")
    chat("twin_b", linked_session_key="dashboard:twin_a")
    chat("half_a", memory_mode="incognito")
    chat("half_b", linked_session_key="dashboard:half_a")
    # Open, and passed over by the list: being built, ready and untaken, another name's slot.
    chat("building")
    made._slots_under_construction.add("building")
    chat("ready")
    made._ready_workers = {"plain": SimpleNamespace(key="ready", before=frozenset())}
    chat("renamed")
    made._slots["alias"] = made._slots.pop("renamed")
    return made


def _ids(state: Any) -> set[str]:
    every = {crew_api_chat_rows.chat_id(_KEY, slot_history_key(s)) for s in state._slots.values()}
    return every | {"chat_" + "0" * 32, "chat_\u00e9", "no id"}


async def _listed(state: Any, **who: Any) -> set[str]:
    ctx = crew_api_chats._Context(who.pop("grant", None), OWNER, **who)
    return {row["id"] for row in await crew_api_chats._rows(state, ctx, titles=False)}


@pytest.mark.asyncio
async def test_a_chat_is_found_exactly_when_the_list_shows_it_to_the_caller(state) -> None:
    items, route = crew_api_chat_items._find, crew_api_chat_stream_route._find
    asked = _ids(state)
    owner = await _listed(state)
    teammate = await _listed(state, any_creator=True)
    app = await _listed(state, grant=GRANT, door=True)
    assert len(owner) == 3 and len(teammate) == 4 and len(app) == 1
    assert {i for i in asked if await items(state, i)} == owner
    assert {i for i in asked if await items(state, i, any_creator=True)} == teammate
    assert {i for i in asked if await route(state, i)} == owner
    assert {i for i in asked if await route(state, i, GRANT)} == app


@pytest.mark.asyncio
async def test_of_two_slots_on_one_transcript_each_route_keeps_its_own(state) -> None:
    twins = crew_api_chat_rows.chat_id(_KEY, "dashboard:twin_a")
    row, slot, _ctx = await crew_api_chat_stream_route._find(state, twins)
    assert (row["key"], slot.key) == ("twin_a", "twin_a")
    assert (await crew_api_chat_items._find(state, twins))[0].key == "twin_b"
    half = crew_api_chat_rows.chat_id(_KEY, "dashboard:half_a")
    assert (await crew_api_chat_stream_route._find(state, half))[1].key == "half_b"


@pytest.fixture
def built(state, monkeypatch) -> list[str]:
    """The slot key of every sidebar row built."""
    keys: list[str] = []
    real = type(state).serialize_slot

    def _counted(self: Any, slot: Any, **kw: Any) -> dict[str, Any]:
        keys.append(slot.key)
        return real(self, slot, **kw)

    monkeypatch.setattr(type(state), "serialize_slot", _counted)
    return keys


@pytest.mark.asyncio
async def test_finding_a_chat_builds_its_row_alone(state, built) -> None:
    plain = crew_api_chat_rows.chat_id(_KEY, "dashboard:plain")
    assert await crew_api_chat_items._find(state, plain)
    assert await crew_api_chat_stream_route._find(state, plain)
    assert built == ["plain", "plain"]


@pytest.mark.asyncio
async def test_no_row_is_built_for_a_chat_the_caller_may_not_see(state, built) -> None:
    items, route = crew_api_chat_items._find, crew_api_chat_stream_route._find
    owner = await _listed(state)
    teammate = await _listed(state, any_creator=True)
    app = await _listed(state, grant=GRANT, door=True)
    asked = _ids(state)
    built.clear()
    for hidden in asked - owner:
        assert await items(state, hidden) is None
        assert await route(state, hidden) is None
    for hidden in asked - teammate:
        assert await items(state, hidden, any_creator=True) is None
    for hidden in asked - app:
        assert await route(state, hidden, GRANT) is None
    assert built == []


@pytest.mark.asyncio
async def test_every_open_chat_is_judged_whatever_id_is_asked(state, monkeypatch) -> None:
    judged: list[str] = []
    for module, name in ((crew_api_chat_rows, "listed"), (crew_api_chat_stream_route, "own_chat")):
        real = getattr(module, name)

        def _counted(row: Any, slot: Any, *args: Any, _real: Any = real, **kw: Any) -> bool:
            judged.append(slot.key)
            return _real(row, slot, *args, **kw)

        monkeypatch.setattr(module, name, _counted)
    every = [slot.key for slot in state._slots.values()]
    for asked in sorted(i for i in _ids(state) if crew_api_chat_items._is_chat_id(i)):
        for find in (
            crew_api_chat_items._find(state, asked),
            crew_api_chat_stream_route._find(state, asked),
            crew_api_chat_stream_route._find(state, asked, GRANT),
        ):
            judged.clear()
            await find
            assert judged == every


def test_the_fields_the_check_reads_are_the_rows_own(state) -> None:
    state._slots.pop("alias")
    state._slots_under_construction.clear()
    state._ready_workers = {}
    slack = state.get_or_create_slot("born_in_slack")
    slack.linked_session_key = "slack:1700000000.000200"
    slack._slack_channel, slack._slack_thread_ts = "C1", "1700000000.000200"
    slots = list(state._slots.values())
    rows = state.serialize_slots()
    fields = visibility_fields(state, slots)
    assert [f["key"] for f in fields] == [row["key"] for row in rows] and len(rows) > 15
    for field, row in zip(fields, rows, strict=True):
        assert {name: value or None for name, value in field.items()} == {
            name: row.get(name) or None for name in field
        }
    assert fields[-1]["slack_origin_thread_ts"] == "1700000000.000200"

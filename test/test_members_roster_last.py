"""``GET /api/members?last=1``: the last roster the gateway built, for a page's first screen.

It must cost no build, say what the gateway holds in memory now, never outlive a change of
the config, and be answered to nobody the full roster refuses.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state

from kiro_crew import crew_pause, members
from kiro_crew.config.loader import config_path
from kiro_crew.dashboard import members_roster_last
from kiro_crew.dashboard.handlers import members_roster
from kiro_crew.eventlog import types
from kiro_crew.eventlog.service import get_service, set_service

OWNER = "roster-owner"
CREW = "radar"
SLOT = "member-radar"


@pytest.fixture(autouse=True)
def _fresh_eventlog(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch):
    _floor_monkeypatch.setattr(members, "data_home", lambda: tmp_path)
    set_service(None)
    yield
    set_service(None)


def _write_config(*names: str) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    agents = {name: {"kiro_agent": "kirocrew", "description": "d"} for name in names}
    path.write_text(json.dumps({"agents": agents}), encoding="utf-8")


@pytest.fixture
def state(tmp_path: Path):
    _write_config(CREW)
    built = _make_state(tmp_path)
    built.owner_id = OWNER
    members.write_dm_binding(CREW, member=CREW, slot_key=SLOT)
    get_service().ensure(CREW, CREW)
    return built


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    real = members_roster._build_roster
    calls: list[int] = []

    async def counted(state):
        calls.append(1)
        return await real(state)

    monkeypatch.setattr(members_roster, "_build_roster", counted)
    return calls


async def _ask(state, path: str = "/api/members", *, user: str = OWNER, app_id: str = ""):
    app = web.Application()
    app["state"] = state
    request = make_mocked_request("GET", path, app=app)
    request["app"] = app_id
    request["user"] = user
    return await members_roster.api_members(request)


async def _body(state, path: str = "/api/members") -> dict:
    answer = await _ask(state, path)
    assert answer.status == 200
    return json.loads(answer.body)


def _row(body: dict, name: str = CREW) -> dict:
    return next(row for row in body["members"] if row["name"] == name)


@pytest.mark.asyncio
async def test_the_last_roster_is_the_one_built_and_costs_no_build(state, builds) -> None:
    fresh = await _body(state)
    last = await _body(state, "/api/members?last=1")
    assert last == {"members": fresh["members"], "last": True}
    assert "last" not in fresh
    assert builds == [1]


@pytest.mark.asyncio
async def test_with_no_roster_built_yet_it_is_built(state, builds) -> None:
    body = await _body(state, "/api/members?last=1")
    assert "last" not in body
    assert _row(body)["slot_key"] == SLOT
    assert builds == [1]


@pytest.mark.asyncio
async def test_an_ordinary_read_is_never_given_the_last_roster(state, builds) -> None:
    await _body(state)
    for path in ("/api/members", "/api/members?last=0", "/v1/crew/owner/bots?last=1"):
        assert "last" not in await _body(state, path)
    assert builds == [1] * 4


@pytest.mark.asyncio
@pytest.mark.parametrize("names", [["renamed"], [], [CREW, "added"]])
async def test_a_changed_config_gives_a_new_roster(state, builds, names) -> None:
    await _body(state)
    _write_config(*names)
    body = await _body(state, "/api/members?last=1")
    assert "last" not in body
    shown = {row["name"] for row in body["members"]}
    assert set(names) <= shown
    assert (CREW in shown) is (CREW in names)
    assert builds == [1, 1]


@pytest.mark.asyncio
async def test_a_roster_whose_config_is_unknown_is_not_kept(state, builds) -> None:
    await _body(state)
    members_roster_last.keep_rows(state, None, [])
    assert "last" not in await _body(state, "/api/members?last=1")
    assert builds == [1, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user", "app_id", "status"), [("somebody-else", "", 403), (OWNER, "some-app", 404)]
)
async def test_who_the_roster_refuses_is_refused_the_last_one(state, user, app_id, status) -> None:
    await _body(state)
    full = await _ask(state, user=user, app_id=app_id)
    last = await _ask(state, "/api/members?last=1", user=user, app_id=app_id)
    assert (last.status, last.body) == (full.status, full.body)
    assert last.status == status


@pytest.mark.asyncio
async def test_it_says_which_bots_work_and_are_paused_now(state, monkeypatch) -> None:
    assert _row(await _body(state))["running"] is False
    state._slots[SLOT] = state.get_or_create_slot("chat-1")
    monkeypatch.setattr(type(state._slots[SLOT]), "running", property(lambda self: True))
    monkeypatch.setattr(crew_pause, "root_paused", lambda key: key == SLOT)
    row = _row(await _body(state, "/api/members?last=1"))
    assert (row["running"], row["paused"]) == (True, True)
    monkeypatch.setattr(crew_pause, "root_paused", lambda key: False)
    assert "paused" not in _row(await _body(state, "/api/members?last=1"))


@pytest.mark.asyncio
async def test_a_message_since_the_build_moves_its_bot_up(state) -> None:
    before = _row(await _body(state))
    now = time.time()
    get_service().append(CREW, types.MEMBER_MESSAGE, {"ts": now, "preview": "Done."})
    row = _row(await _body(state, "/api/members?last=1"))
    assert row["last_active_ts"] == now > before["last_active_ts"]
    assert row["projections"]["asOfSeq"] > before["projections"]["asOfSeq"]
    assert row["projections"]["values"]["roster"]["last_message"] == "Done."
    assert row["last_message"] == "Done."
    # What the next read starts from is the build, not this answer.
    assert state._last_roster.rows[0]["last_active_ts"] == before["last_active_ts"]


@pytest.mark.asyncio
async def test_a_preview_stays_the_builds_while_the_log_says_nothing_new(state) -> None:
    get_service().append(CREW, types.MEMBER_MESSAGE, {"ts": 5.0, "preview": "An older line."})
    await _body(state)
    # The build read the preview from the chat itself; the log's copy can be behind it.
    state._last_roster.rows[0].update(last_message="Done.", last_message_stopped=True)
    get_service().append(CREW, types.MEMBER_MESSAGE, {"ts": 9.0})
    row = _row(await _body(state, "/api/members?last=1"))
    assert (row["last_message"], row["last_message_stopped"]) == ("Done.", True)
    get_service().append(CREW, types.MEMBER_MESSAGE, {"ts": 10.0, "preview": "On it."})
    row = _row(await _body(state, "/api/members?last=1"))
    assert row["last_message"] == "On it."
    assert "last_message_stopped" not in row


@pytest.mark.asyncio
async def test_a_bot_first_talked_to_since_the_build_shows_its_work(state, monkeypatch) -> None:
    _write_config(CREW, "newcomer")
    await _body(state)
    built = _row(await _body(state), "newcomer")
    assert (built["slot_key"], built["projections"]["asOfSeq"]) == ("", 0)
    now = time.time()
    get_service().ensure("newcomer", "newcomer")
    get_service().append("newcomer", types.MEMBER_BINDING, {"slot_key": "member-newcomer"})
    get_service().append("newcomer", types.MEMBER_MESSAGE, {"ts": now, "preview": "Hi."})
    slot = state._slots["member-newcomer"] = state.get_or_create_slot("chat-1")
    monkeypatch.setattr(type(slot), "running", property(lambda self: True))
    last = await _body(state, "/api/members?last=1")
    assert last["last"] is True
    row = _row(last, "newcomer")
    assert (row["slot_key"], row["running"]) == ("member-newcomer", True)
    assert (row["last_active_ts"], row["last_message"]) == (now, "Hi.")


@pytest.mark.asyncio
async def test_a_bot_whose_log_has_no_known_owner_takes_nothing_from_it(state) -> None:
    before = _row(await _body(state))
    state._last_roster.rows[0]["projections"] = {"asOfSeq": -1, "values": {}}
    get_service().append(CREW, types.MEMBER_MESSAGE, {"ts": time.time(), "preview": "Done."})
    row = _row(await _body(state, "/api/members?last=1"))
    assert row["projections"] == {"asOfSeq": -1, "values": {}}
    assert row["last_active_ts"] == before["last_active_ts"]


@pytest.mark.asyncio
async def test_a_first_message_to_default_since_the_build_lists_it(state) -> None:
    _write_config(CREW, members_roster.RESERVED_DEFAULT_MEMBER)
    members.write_dm_binding("default", member="default", slot_key="member-default")
    # Built twice: the first build after this config change is not kept as the last one.
    await _body(state)
    assert _row(await _body(state), "default")["has_user_dm_message"] is False
    state._slots["member-default"] = SimpleNamespace(
        messages=[{"role": "user", "content": "hi"}], running=False
    )
    last = await _body(state, "/api/members?last=1")
    assert last["last"] is True
    assert _row(last, "default")["has_user_dm_message"] is True


def test_folded_state_is_given_from_memory_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    service = get_service()
    service.ensure("held", "held")
    service.append("held", types.MEMBER_MESSAGE, {"ts": 5.0})
    service.ensure("busy", "busy")
    busy = SimpleNamespace(acquire=lambda blocking: False)
    real = service._slug_lock
    monkeypatch.setattr(service, "_slug_lock", lambda slug: busy if slug == "busy" else real(slug))
    monkeypatch.setattr(service, "_get_log", lambda *a, **k: pytest.fail("read a log"))
    given = service.snapshots_in_memory(["held", "busy", "never-loaded"])
    assert list(given) == ["held"]
    assert given["held"]["values"][types.PROJ_ROSTER]["last_active_ts"] == 5.0

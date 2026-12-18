"""``POST /api/chat/slots`` with ``parent``: the host owner nests a new tab under an open one.

Phase 1 of the owner-named tab parent RFC. The edge is ``_nest_parent`` on the slot, kept
apart from ``_created_by``: the sidebar's lineage join nests the row there with
``via: "nest"``, and nothing that decides reach, approvals, lineage or turn attribution
reads it.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from dashboard_handlers_core_coverage_helpers import fake_sel_fixture  # noqa: F401
from dashboard_handlers_core_coverage_helpers import _req
from dashboard_owner_helpers import as_owner
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse, registers by import

from kiro_crew import crew_log as lg
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.crew_log import CrewLog, emit
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import state as st
from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
from kiro_crew.dashboard.nest_parent import NEST_VIA, witnessed_nest_parent
from kiro_crew.dashboard.state import SlotOrigin, _attach_slot_parents
from kiro_crew.members import DM_SLOT_KEY_PREFIX, DM_SLOT_MODE
from kiro_crew.testing.wait import async_wait_until

PARENT = "tab-parent"
GATEWAY = "gateway"


@pytest.fixture(autouse=True)
def _crew_log_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    _floor_monkeypatch.setattr(st, "_lineage_seed_in_flight", False)
    # A seed the frame asks for runs inline, so none outlives its test.
    _floor_monkeypatch.setattr(
        "kiro_crew.executors.maintenance_executor",
        lambda: type("_Inline", (), {"submit": staticmethod(lambda fn, *a, **k: fn(*a, **k))}),
    )
    stp.reset_for_tests()
    yield
    stp.reset_for_tests()


@pytest.fixture
def state(tmp_path, monkeypatch) -> Any:
    state = _make_state(tmp_path)
    cfg = KiroCrewConfig()
    monkeypatch.setattr(chat_handlers, "KiroCrewConfig", SimpleNamespace(load=lambda: cfg))
    monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", lambda *a, **k: None)
    state.get_or_create_slot(PARENT)
    stp.projection().ensure_seeded()
    return state


def _app(state: Any, *middlewares: Any) -> web.Application:
    app = web.Application(middlewares=list(middlewares))
    app["state"] = state
    app.router.add_post("/api/chat/slots", chat_handlers.api_chat_slot_create)
    return app


async def _post(app: web.Application, body: dict, headers: dict | None = None, params=None):
    state = app["state"]
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/chat/slots", json=body, headers=headers or {}, params=params or {}
        )
        status, payload = response.status, await response.json()
        await async_wait_until(
            lambda: state._slots_broadcast_timer is None,
            describe=lambda: "a trailing slots push is still armed",
        )
    return status, payload


async def _create(state: Any, body: dict, headers: dict | None = None) -> tuple[int, dict]:
    return await _post(as_owner(_app(state)), body, headers)


def _frame_row(state: Any, key: str) -> dict:
    return {row["key"]: row for row in state.serialize_slots()}[key]


def _unit(sid: str, slot: str, *, parent: str | None = None) -> None:
    handle = CrewLog.create(lg.KIND_SESSION, sid, owner="raymond", agent="kirocrew", slot=slot)
    data: dict[str, Any] = {
        "agent": "kirocrew",
        "slot": slot,
        "model": "opus",
        "cwd": "/w",
        "owner": "raymond",
        "resumed": False,
    }
    if parent:
        data["parent"] = {"slot": parent}
    handle.append("session/opened", data, src=GATEWAY)
    del handle


# ── the owner's request ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_owners_create_nests_under_the_named_tab_in_the_next_settled_frame(state):
    """No crew-log record exists for either tab, so the fold is empty: the rule runs
    ahead of the join's empty-fold return."""
    before = set(state._slots)

    status, payload = await _create(state, {"parent": PARENT})

    assert status == 200, payload
    (key,) = set(state._slots) - before
    child = state._slots[key]
    assert (child._nest_parent, child._nest_minted, child._created_by) == (PARENT, True, "")
    row = _frame_row(state, key)
    assert "lineage_pending" not in row
    assert row["parent"] == {"slot": PARENT, "key": PARENT, "via": NEST_VIA}
    assert _frame_row(state, PARENT)["parent"] is None


@pytest.mark.asyncio
async def test_a_create_with_no_parent_carries_no_nest_edge(state):
    before = set(state._slots)

    assert (await _create(state, {}))[0] == 200

    (key,) = set(state._slots) - before
    assert state._slots[key]._nest_parent == ""
    assert _frame_row(state, key)["parent"] is None


@web.middleware
async def _internal_caller(request: web.Request, handler):
    """What ``token_auth`` leaves on an internal-secret request (an agent, a Bot, a
    cron script): the grant, and no ``app`` claim at all."""
    request["internal_auth"] = True
    return await handler(request)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "caller", ["teammate", "app-token", "pane-relay", "internal-caller", "attested-cron"]
)
async def test_a_parent_from_anyone_but_the_host_owner_is_refused_and_creates_nothing(
    state, monkeypatch, caller
):
    from kiro_crew.shared_crew import teammate_access

    monkeypatch.setattr(teammate_access, "teammate_passes_owner_gate", lambda r: True)
    app = as_owner(_app(state))
    headers: dict[str, str] = {}
    if caller == "teammate":
        headers = {"X-Test-User": "kiro-user.teammate-ana"}
    elif caller == "app-token":
        headers = {"X-Test-App": "notes"}
    elif caller == "pane-relay":
        headers = {PANE_RELAY_MARKER: "1"}
    elif caller == "internal-caller":
        app = _app(state, _internal_caller)
    else:
        # Refused on its own rule even if a cron's request read as the owner's.

        async def cron_creator(request):
            return "cron:job-1"

        monkeypatch.setattr(chat_handlers, "cron_slot_creator", cron_creator)
    before = set(state._slots)

    status, payload = await _post(app, {"parent": PARENT}, headers)

    assert (status, payload.get("code")) == (403, "owner_only")
    assert set(state._slots) == before


def _cron_tab(state):
    slot = state.get_or_create_slot("tab-cron-opened")
    slot._origin = SlotOrigin.CRON
    slot._created_by = "cron:job-1"
    return slot.key


def _gateway_cron_tab(state):
    return state.get_or_create_slot("cron-job-1").key


def _member_thread(state):
    return state.get_or_create_slot(f"{DM_SLOT_KEY_PREFIX}radar", mode=DM_SLOT_MODE).key


def _app_tab(state):
    return state.get_or_create_slot("tab-app", app="notes").key


def _closed_tab(state):
    key = state.get_or_create_slot("tab-closed").key
    state._slots.pop(key)
    return key


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "parent_of",
    [
        pytest.param(lambda state: "tab-unknown", id="unknown"),
        pytest.param(_closed_tab, id="closed"),
        pytest.param(_cron_tab, id="cron-opened"),
        pytest.param(_gateway_cron_tab, id="cron-run-tab"),
        pytest.param(_member_thread, id="member-thread"),
        pytest.param(_app_tab, id="app-owned"),
        pytest.param(lambda state: 7, id="not-a-string"),
    ],
)
async def test_a_parent_the_new_tab_may_not_nest_under_is_a_400_that_creates_nothing(
    state, parent_of
):
    parent = parent_of(state)
    before = set(state._slots)

    status, payload = await _create(state, {"parent": parent})

    assert (status, payload.get("code")) == (400, "invalid_parent")
    assert set(state._slots) == before


@pytest.mark.asyncio
async def test_the_new_tabs_own_key_is_not_a_parent(state):
    before = set(state._slots)

    status, payload = await _create(state, {"name": "tab-self", "parent": "tab-self"})

    assert (status, payload.get("code")) == (400, "invalid_parent")
    assert set(state._slots) == before


@pytest.mark.asyncio
async def test_a_request_that_addresses_an_open_tab_leaves_its_parent_unchanged(state):
    state.get_or_create_slot("tab-other")
    assert (await _create(state, {"name": "tab-child", "parent": PARENT}))[0] == 200

    status, _ = await _create(state, {"name": "tab-child", "parent": "tab-other"})

    assert status == 200
    assert state._slots["tab-child"]._nest_parent == PARENT


# ── the edge grants nothing ─────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["send", "read", "close"])
async def test_the_parents_agent_gets_not_creator_on_the_nested_tab(state, operation):
    """The parent is a session an agent made, which is fenced to the sessions it
    created; a tab nested under it is not one of them. The control is a child the
    same parent did create, which the fence lets through."""
    from kiro_crew.dashboard.approval_inheritance import _verified_child
    from kiro_crew.dashboard.chat_turn.crew_log_attribution import _crew_log_lineage
    from kiro_crew.dashboard.chat_turn.own_child_lineage import _vouched_creator_of

    state._slots[PARENT]._created_by = "tab-lead"
    before = set(state._slots)
    assert (await _create(state, {"parent": PARENT}))[0] == 200
    (nested,) = set(state._slots) - before
    assert state._slots[nested]._nest_parent == PARENT
    created = state.get_or_create_slot("tab-created")
    created._created_by = PARENT

    def authorize(target: str) -> Any:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(sc, "caller_slot_key", lambda *a, **k: PARENT)
            mp.setattr(sc, "session_control_enabled", lambda: True)
            mp.setattr(sc, "_resolve_slot", lambda *a, **k: state._slots.get(target))
            return sc.authorize_target(
                state, caller_session_key=f"dashboard:{PARENT}", target=target, operation=operation
            )

    with pytest.raises(sc.SessionControlError) as refused:
        authorize(nested)
    assert refused.value.code == "not_creator"
    try:
        authorize(created.key)
    except sc.SessionControlError as exc:
        assert exc.code != "not_creator", exc.code

    child = state._slots[nested]
    assert _verified_child(child, PARENT) is False
    assert _vouched_creator_of(nested, state._slots) == ""
    assert _crew_log_lineage(child) == ("", "")


# ── the join ────────────────────────────────────────────────────────────────


def _nested(key: str, parent: str) -> dict:
    """A slot row for a tab this process nested: ``serialize_slot`` writes the
    witnessed ``nest_parent`` and nothing else here."""
    return {"key": key, "nest_parent": parent}


@pytest.mark.parametrize("parent_ran_a_turn", [False, True])
def test_a_closed_parent_with_no_creator_leaves_the_citation_and_no_key(parent_ran_a_turn):
    if parent_ran_a_turn:
        _unit("s-p", PARENT)
    stp.projection().ensure_seeded()

    rows = [_nested("tab-n", PARENT)]  # the parent is closed: not in this payload
    _attach_slot_parents(rows)

    assert rows[0]["parent"] == {"slot": PARENT, "key": None, "via": NEST_VIA}


def test_a_closed_parent_session_create_made_nests_under_its_open_creator():
    """The parent ran a turn, so its fold node cites its creator; the walk above the
    closed parent follows that creator edge."""
    _unit("s-c", "tab-creator")
    _unit("s-p", PARENT, parent="tab-creator")
    stp.projection().ensure_seeded()

    rows = [{"key": "tab-creator"}, _nested("tab-n", PARENT)]
    _attach_slot_parents(rows)

    assert rows[1]["parent"] == {
        "slot": PARENT,
        "key": "tab-creator",
        "ancestor": True,
        "via": NEST_VIA,
    }


def test_a_creator_edge_wins_over_a_nest_parent():
    _unit("s-c", "tab-creator")
    stp.projection().ensure_seeded()
    rows = [
        {"key": "tab-creator"},
        {"key": PARENT},
        {**_nested("tab-n", PARENT), "created_by": "tab-creator", "lineage_minted": True},
    ]
    _attach_slot_parents(rows)

    assert rows[2]["parent"] == {"slot": "tab-creator", "key": "tab-creator"}


def test_a_nested_tab_that_ran_a_turn_still_nests():
    """Its own fold node has no ``parent_slot``: no creator edge, so the nest rule
    still applies."""
    _unit("s-p", PARENT)
    _unit("s-n", "tab-n")
    stp.projection().ensure_seeded()

    rows = [{"key": PARENT}, _nested("tab-n", PARENT)]
    _attach_slot_parents(rows)

    assert rows[1]["parent"] == {"slot": PARENT, "key": PARENT, "via": NEST_VIA}


def test_with_the_crew_log_off_no_row_nests(monkeypatch):
    monkeypatch.delenv(emit.CREW_LOG_ENV, raising=False)
    rows = [{"key": PARENT}, _nested("tab-n", PARENT)]
    _attach_slot_parents(rows)
    assert rows[1]["parent"] is None


def test_a_restored_nest_parent_reaches_no_row(state):
    """Read back from the metadata line it is a claim: the slot keeps it so a save
    writes it again, and the frame carries none."""
    restored = state.get_or_create_slot("tab-restored")
    restored._nest_parent = PARENT

    assert witnessed_nest_parent(restored) == ""
    row = _frame_row(state, "tab-restored")
    assert (row["nest_parent"], row["parent"]) == ("", None)


# ── the token a host-side script sends ──────────────────────────────────────

_PEER_PID = 4242
_SECRET = "test-internal-secret"


@pytest.fixture
def owner_process(monkeypatch):
    from kiro_crew import member_memory_auth as auth

    monkeypatch.setattr("kiro_crew.dashboard.handlers.is_loopback", lambda _r: True)
    monkeypatch.setattr(auth, "_request_peer_pid", lambda _request: _PEER_PID)
    monkeypatch.setattr(
        auth.platform_compat,
        "get_process_start_id",
        lambda pid: "synthetic-start" if pid == _PEER_PID else None,
    )
    monkeypatch.setattr(auth, "_verified_host_process", lambda pid: pid == _PEER_PID)
    monkeypatch.setattr(auth, "_gateway_spawned_app_backend", lambda _pid: None)


async def _local_token(owner_id: str) -> str:
    """The token ``GET /api/token/local?ttl=1h`` mints, as a host-side refresher asks."""
    from kiro_crew.dashboard.handlers import core as core_mod

    response = await core_mod.api_token_local(
        _req(
            app={"local_secret": "right", "state": SimpleNamespace(owner_id=owner_id)},
            headers={"X-Local-Secret": "right"},
            query={"ttl": "1h"},
        )
    )
    assert response.status == 200, response.body
    return json.loads(response.body)["token"]


def _real_auth_app(state: Any) -> web.Application:
    from kiro_crew.dashboard.token_auth import token_auth_middleware

    return _app(
        state,
        token_auth_middleware(
            mixed_internal_paths=frozenset({"/api/chat"}), internal_secret=_SECRET
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("owner_id", ["", "owner-1"])
async def test_the_local_owner_token_on_the_query_is_the_host_owner(
    state, fake_sel, owner_process, owner_id
):
    """``POST /api/chat/slots?token=<the /api/token/local mint>``, through the real auth
    middleware: the token's subject is the configured owner, or ``local-app`` with none
    configured, and it carries no app claim, so ``is_host_owner_dashboard_request``
    admits it."""
    state.owner_id = owner_id
    token = await _local_token(owner_id)
    before = set(state._slots)

    status, payload = await _post(
        _real_auth_app(state), {"parent": PARENT}, params={"token": token}
    )

    assert status == 200, payload
    (key,) = set(state._slots) - before
    assert state._slots[key]._nest_parent == PARENT


@pytest.mark.asyncio
async def test_the_internal_secret_is_not_the_host_owner(state, fake_sel):
    before = set(state._slots)

    status, payload = await _post(
        _real_auth_app(state), {"parent": PARENT}, headers={"X-Internal-Secret": _SECRET}
    )

    assert (status, payload.get("code")) == (403, "owner_only")
    assert set(state._slots) == before

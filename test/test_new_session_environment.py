"""A session a chat starts runs on the same kind of machine as that chat.

``session_create`` and a fork record the environment the chat they came from is on,
so a session a conductor opens on a runner starts on that runner type, on a lease
of its own, and never on the gateway machine.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from chat_test_helpers import _make_state
from member_memory_helpers import make_request

from kiro_crew import session_environment as se
from kiro_crew.dashboard import create_rate_limit
from kiro_crew.dashboard.chat_fork import ForkResult, fork_slot, resolve_fork_source
from kiro_crew.dashboard.chat_utils import effective_session_key, slot_history_key
from kiro_crew.dashboard.handlers.session_control import api_session_control_create

POOL = "connected_server_pool"
FOLDER = "connected_server_folder"
RUNNER_TYPE = "ps-0123456789ab_g-abcdefghijklmnop-abcdefgh"
SHARED_FOLDER = "ps-0123456789ab_f-abcdefghijklmnop"


@pytest.fixture(autouse=True)
def _environments_on(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_DEV_MODE", "1")
    create_rate_limit.reset_for_tests()
    yield
    create_rate_limit.reset_for_tests()


def _create(state, caller, body: dict | None = None):
    async def go():
        return await api_session_control_create(
            make_request(
                state,
                "/api/session-control/create",
                body={"title": "worker", **(body or {})},
                internal=True,
                session=slot_history_key(caller),
            )
        )

    response = asyncio.run(go())
    return response.status, json.loads(response.text)


def _row(slot):
    key = effective_session_key(slot)
    return se._choices().resolve_choice(key), se._choices().placement(key)


def _caller_on(state, profile, provider, placement):
    caller = state.get_or_create_slot("chat-1")
    se._choices().set(effective_session_key(caller), profile, provider, placement=placement)
    return caller


@pytest.mark.parametrize(
    "profile, provider, placement, want_profile, want_provider, want_placement",
    [
        pytest.param(
            RUNNER_TYPE,
            POOL,
            {
                "server": "ps-0123456789ab",
                "pool": "g-abcdefghijklmnop-abcdefgh",
                "lease": "l-parent",
                "label": "Linux on Acme",
            },
            RUNNER_TYPE,
            POOL,
            {"label": "Linux on Acme"},
            id="server-runner-gets-its-own-lease",
        ),
        pytest.param(
            SHARED_FOLDER,
            FOLDER,
            {"folder": "f-abcdefghijklmnop", "lease": "l-1", "session": "fs-abcdefghijklmnop"},
            SHARED_FOLDER,
            FOLDER,
            {},
            id="shared-folder-gets-its-own-session",
        ),
        pytest.param("dev", "coder", {}, "dev", "coder", {}, id="saved-environment"),
    ],
)
def test_a_created_session_runs_where_its_creator_does(
    tmp_path, profile, provider, placement, want_profile, want_provider, want_placement
):
    state = _make_state(tmp_path)
    caller = _caller_on(state, profile, provider, placement)

    status, payload = _create(state, caller)

    assert status == 200, payload
    child = state.get_slot(payload["target"])
    key = effective_session_key(child)
    # Its own row, owned by itself: it never joins its creator's lease.
    assert _row(child) == ((want_profile, key, want_provider), want_placement)
    assert payload["environment"] == (want_placement.get("label") or want_profile)


def test_a_session_can_start_in_a_copy_of_its_creators_sandbox(tmp_path):
    state = _make_state(tmp_path)
    placement = {"server": "ps-0123456789ab", "lease": "l-parent", "label": "Linux on Acme"}
    caller = _caller_on(state, RUNNER_TYPE, POOL, placement)

    status, payload = _create(state, caller, {"fork_sandbox": True})

    assert status == 200, payload
    assert payload["fork_sandbox"] is True
    child = state.get_slot(payload["target"])
    key = effective_session_key(child)
    # The lease to copy, never as the child's own.
    want = {"label": "Linux on Acme", "fork_from": "l-parent"}
    assert _row(child) == ((RUNNER_TYPE, key, POOL), want)
    # A session that copy opens in the ordinary way copies nothing.
    status, payload = _create(state, child)
    assert status == 200, payload
    assert _row(state.get_slot(payload["target"]))[1] == {"label": "Linux on Acme"}


@pytest.mark.parametrize(
    "where",
    [
        pytest.param(None, id="this-machine"),
        pytest.param((RUNNER_TYPE, POOL, {}), id="not-placed-yet"),
        pytest.param((SHARED_FOLDER, FOLDER, {"lease": "l-1"}), id="shared-folder"),
        pytest.param(("dev", "coder", {}), id="saved-environment"),
    ],
)
@pytest.mark.parametrize("dry_run", [True, False])
def test_a_session_with_no_sandbox_of_its_own_has_none_to_copy(tmp_path, where, dry_run):
    state = _make_state(tmp_path)
    caller = _caller_on(state, *where) if where else state.get_or_create_slot("chat-1")
    before = state.live_slot_count()

    status, payload = _create(state, caller, {"fork_sandbox": True, "dry_run": dry_run})

    assert (status, payload["code"]) == (409, "fork_unsupported")
    assert state.live_slot_count() == before


@pytest.mark.parametrize(
    "body, code",
    [
        pytest.param({"fork_sandbox": "yes"}, None, id="not-a-boolean"),
        pytest.param({"fork_sandbox": True, "crew": "ops"}, "fork_with_crew", id="with-a-crew"),
    ],
)
def test_a_copy_that_cannot_be_read_or_kept_apart_is_refused(tmp_path, body, code):
    state = _make_state(tmp_path)
    caller = _caller_on(state, RUNNER_TYPE, POOL, {"lease": "l-parent"})
    before = state.live_slot_count()

    status, payload = _create(state, caller, body)

    assert status == 400, payload
    assert code is None or payload["code"] == code
    assert state.live_slot_count() == before


def test_a_session_created_from_a_local_chat_stays_local(tmp_path):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")

    status, payload = _create(state, caller)

    assert status == 200, payload
    assert "environment" not in payload
    assert _row(state.get_slot(payload["target"])) == (None, {})


@pytest.mark.parametrize("dry_run", [True, False])
def test_an_unreadable_placement_creates_nothing(tmp_path, dry_run):
    state = _make_state(tmp_path)
    caller = _caller_on(state, RUNNER_TYPE, POOL, {})
    se.choices_path().write_text("{", encoding="utf-8")
    before = state.live_slot_count()

    status, payload = _create(state, caller, {"dry_run": dry_run})

    assert status == 409
    assert payload["code"] == "environment_unavailable"
    assert state.live_slot_count() == before


def test_a_create_whose_record_fails_leaves_no_placement(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    caller = _caller_on(state, RUNNER_TYPE, POOL, {})
    placed: list[str] = []

    def fail(key, _metadata):
        placed.append(key)
        assert se._choices().get(key) == RUNNER_TYPE  # recorded before the birth line
        raise OSError("disk full")

    monkeypatch.setattr(state.conversation_log, "update_metadata", fail)
    with pytest.raises(OSError, match="disk full"):
        _create(state, caller)

    assert len(placed) == 1
    assert se._choices().get(placed[0]) is None


def _fork(state, source):
    async def go():
        frozen = await resolve_fork_source(source, audit_caller="test")
        return await fork_slot(
            state,
            frozen,
            at_index=None,
            at_message_id=None,
            direction="head",
            prompt="",
            mode_override=None,
            request_app="",
            origin="user",
            count_user_session=False,
            jev_route_allowed=False,
            folder_principal="",
            audit_caller="test",
        )

    return asyncio.run(go())


def test_a_fork_runs_where_its_source_does(tmp_path):
    state = _make_state(tmp_path)
    source = _caller_on(state, RUNNER_TYPE, POOL, {"lease": "l-parent"})
    source.append("user", "hello", "user")
    source.append("assistant", "hi", "assistant")

    result = _fork(state, source)

    assert isinstance(result, ForkResult), getattr(result, "text", result)
    key = effective_session_key(result.slot)
    assert _row(result.slot) == ((RUNNER_TYPE, key, POOL), {})


def test_a_withdrawn_fork_leaves_no_placement(tmp_path, monkeypatch):
    from kiro_crew.dashboard import chat_fork

    state = _make_state(tmp_path)
    source = _caller_on(state, RUNNER_TYPE, POOL, {})
    source.append("user", "hello", "user")

    async def fail(_state, slot, **_kwargs):
        if slot is not source:
            raise OSError("disk full")
        return True

    monkeypatch.setattr(chat_fork, "save_slot_off_loop", fail)
    with pytest.raises(OSError, match="disk full"):
        _fork(state, source)

    rows = json.loads(se.choices_path().read_text(encoding="utf-8"))["sessions"]
    assert list(rows) == [effective_session_key(source)]


def test_a_ready_worker_opened_elsewhere_is_told_apart(tmp_path):
    """The check ``ready_worker.take`` runs before it hands one over."""
    from kiro_crew.dashboard.session_control_parts.session_create_environment import (
        same_environment,
    )

    state = _make_state(tmp_path)
    caller = _caller_on(state, RUNNER_TYPE, POOL, {"lease": "l-parent"})
    _status, payload = _create(state, caller)
    child = state.get_slot(payload["target"])

    assert asyncio.run(same_environment(caller, child)) is True
    se._choices().set(effective_session_key(caller), "dev", "coder")
    assert asyncio.run(same_environment(caller, child)) is False


def test_a_created_session_starts_on_a_lease_of_its_own(tmp_path, monkeypatch):
    """The child's first start asks the same runner type for a new workspace lease."""
    from types import SimpleNamespace

    from kiro_crew.coder.session_launch import prepare_for_session
    from kiro_crew.connected_servers import idle, pool_client, store

    asked: list[dict] = []

    async def request_lease(_url, _token, body):
        asked.append(body)
        return {"id": "l-child", "state": "active", "pool_name": "Linux", "runner_name": "r1"}

    async def get_lease(*_args):
        raise AssertionError("the child must not reach its creator's lease")

    monkeypatch.setattr(store, "server", lambda _id: {"name": "Acme", "url": "https://x"})
    monkeypatch.setattr(store, "connection", lambda _id: SimpleNamespace(token="t"))
    monkeypatch.setattr(idle, "lease_fields", lambda _id: {})
    monkeypatch.setattr(pool_client, "request_lease", request_lease)
    monkeypatch.setattr(pool_client, "get_lease", get_lease)
    state = _make_state(tmp_path)
    caller = _caller_on(state, RUNNER_TYPE, POOL, {"lease": "l-parent"})
    _status, payload = _create(state, caller)
    key = effective_session_key(state.get_slot(payload["target"]))

    prepared = asyncio.run(prepare_for_session(key))

    assert prepared.lease_id == "l-child"
    assert [body["pools"] for body in asked] == [["g-abcdefghijklmnop-abcdefgh"]]
    assert se._choices().placement(key)["lease"] == "l-child"
    assert se._choices().placement(effective_session_key(caller))["lease"] == "l-parent"

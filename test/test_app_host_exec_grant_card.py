"""``ctx.lifecycle.request_host_exec_grant``: an app's missing grant, only on the owner's yes.

An install that turned an app on before its host-exec grant existed has a record that
says on and no grant. The app asks, the gateway raises one person-only card per app in
the caller's dashboard tab, and only the owner's own answer, given through the
dashboard's decide route, writes the grant. These pin each gate condition of the seam:
the app's own name only; the record on and governance permitting it, read again under
the record lock before the write; an answer only the owner gives (a teammate, an app
token, an internal-secret caller and an answer no person gave write nothing); the
owner's no kept for the process; one card per app; a Security Event Log row for every
decision, the ``allowed`` one fail-closed before the grant; and ``"asked"`` past the
wait. Every test drives a real ``DashboardState`` and, for an
answer, the real ``POST /api/approvals/{id}/{action}`` route.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.apps import audit_sdk, host_exec_grant_card, host_exec_grants
from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.host_exec_grants import grant_host_exec, host_exec_granted
from kiro_crew.apps.lifecycle_sdk import AppLifecycleSDK
from kiro_crew.dashboard.handlers.sessions import api_approval_resolve
from kiro_crew.shared_crew.contracts import (
    ACTOR_REQUEST_KEY,
    ActorContext,
    Principal,
    PrincipalKind,
    Transport,
)
from kiro_crew.shared_crew.owner import owner_principal
from kiro_crew.testing.wait import async_wait_until, await_until

APP = "grant-probe"
OTHER = "grant-other"
SLOT_KEY = "dashboard:selected"
TEXT = "An agent asks to run this app's work on this machine. Allow it?"
PURPOSE = "Allow lets the agent's calls go ahead."
OPERATION = f"{APP}.host_exec_grant"


@pytest.fixture(autouse=True)
def _hermetic_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.push_slots_update = MagicMock()
    st.owner_id = ""
    return st


@pytest.fixture
def rows(monkeypatch) -> list[dict[str, Any]]:
    """Every row the seam writes through the audit writer, the ``critical`` flag included."""
    written: list[dict[str, Any]] = []

    class _Sel:
        def log_api_access(self, **row: Any) -> None:
            written.append(dict(row))

    monkeypatch.setattr(audit_sdk, "sel", lambda: _Sel())
    return written


def _record(tmp_path, app: str, *, enabled: bool) -> None:
    """``installed.json`` for *app*: what an older install and a forger both have."""
    folder = tmp_path / "apps" / app
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "installed.json").write_text(
        json.dumps({"name": app, "version": "1", "enabled": enabled, "origin": "registry"}),
        encoding="utf-8",
    )


@pytest.fixture
def enabled(tmp_path) -> None:
    """Both apps read enabled and neither holds a grant."""
    from kiro_crew.apps.manager import is_app_enabled

    for app in (APP, OTHER):
        _record(tmp_path, app, enabled=True)
        assert is_app_enabled(app) is True
        assert host_exec_granted(app) is False


class _App(dict):
    pass


class _Req:
    """The aiohttp request an app's in-process route is answering, as far as the seam reads."""

    def __init__(self, state: Any, *, session_key: str = SLOT_KEY) -> None:
        self.headers = {"X-Session-Key": session_key} if session_key else {}
        self.app = _App(state=state) if state is not None else _App()


def _lifecycle(tmp_path, app: str = APP) -> AppLifecycleSDK:
    """The ``ctx.lifecycle`` the gateway builds for *app*."""
    lifecycle = build_app_context(app, tmp_path / "data" / app).lifecycle
    assert lifecycle is not None
    return lifecycle


def _ask(tmp_path, state: Any, app: str = APP, *, wait: float = 20.0) -> "asyncio.Task[str]":
    call = _lifecycle(tmp_path, app).request_host_exec_grant(
        _Req(state), text=TEXT, purpose=PURPOSE, wait_secs=wait
    )
    return asyncio.get_running_loop().create_task(call)


def _cards(state: Any, app: str = APP) -> list[dict[str, Any]]:
    prefix = f"{host_exec_grant_card.APPROVAL_ID_PREFIX}{app}-"
    return [r for aid, r in state._pending_approvals.items() if aid.startswith(prefix)]


async def _card(state: Any, app: str = APP) -> dict[str, Any]:
    await async_wait_until(lambda: _cards(state, app), describe=lambda: f"no card for {app}")
    return _cards(state, app)[0]


def _decide_app(state: Any, principal: Principal, *, internal: bool = False, app: str = ""):
    @web.middleware
    async def _person(request: web.Request, handler: Any) -> web.StreamResponse:
        if internal:
            request["internal_auth"] = True
        else:
            request["app"] = app
            request["user"] = "local-app"
        request[ACTOR_REQUEST_KEY] = ActorContext(
            principal=principal, request_id="r", transport=Transport.HTTP
        )
        return await handler(request)

    http_app = web.Application(middlewares=[_person])
    http_app["state"] = state
    http_app.router.add_post("/api/approvals/{id}/{action}", api_approval_resolve)
    return http_app


async def _decide(
    state: Any,
    card: dict[str, Any],
    action: str,
    principal: Principal,
    *,
    internal: bool = False,
    app: str = "",
) -> int:
    http_app = _decide_app(state, principal, internal=internal, app=app)
    async with TestClient(TestServer(http_app)) as client:
        resp = await client.post(
            f"/api/approvals/{card['id']}/{action}",
            params={"origin": "coordinator", "slot": card["slot"], "instance": card["instance"]},
            json={},
        )
        return resp.status


def _teammate_request() -> dict[str, Any]:
    teammate = Principal(id="p_teammate", kind=PrincipalKind.HUMAN)
    return {
        ACTOR_REQUEST_KEY: ActorContext(
            principal=teammate, request_id="t", transport=Transport.HTTP
        )
    }


def _ops(rows: list[dict[str, Any]], app: str = APP) -> list[tuple[str, str]]:
    return [
        (r["outcome"], r.get("error", ""))
        for r in rows
        if r["operation"] == f"{app}.host_exec_grant"
    ]


async def _expire(state: Any, card: dict[str, Any], app: str = APP) -> None:
    """End an open card unanswered and wait for its task, so nothing outlives the test."""
    pending = host_exec_grant_card._pending[app]
    state.resolve_state_approval(card["id"], False)
    assert await await_until(pending, what="the expired card's task") is False


# ── the seam ────────────────────────────────────────────────────────────────


def test_the_seam_is_published_at_level_seventy_four(tmp_path) -> None:
    assert APP_SDK_LEVEL >= 74
    method = _lifecycle(tmp_path).request_host_exec_grant
    params = inspect.signature(method).parameters
    assert list(params) == ["request", "text", "purpose", "wait_secs"]
    assert all(
        params[name].kind is inspect.Parameter.KEYWORD_ONLY
        for name in ("text", "purpose", "wait_secs")
    )
    assert params["wait_secs"].default == host_exec_grant_card.DEFAULT_GRANT_WAIT_SECS == 20.0


# ── the app's own name only ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_owners_yes_writes_the_apps_own_grant_and_no_other(
    tmp_path, state, enabled, rows
) -> None:
    task = _ask(tmp_path, state)
    card = await _card(state)
    assert card["person_only"] is True
    assert card["slot"] == "selected"
    assert card["source"] == APP
    assert card["tool"] == f"{APP}: allow it to run its work on this machine"
    # The gateway's sentence closes the detail line, whatever the app wrote before it.
    guard = f"Allow does the same as turning {APP} on in the App Store. "
    guard += f"If you never turned {APP} on, reject."
    assert card["tool_input"] == TEXT
    assert card["tool_purpose"] == f"{PURPOSE} {guard}"

    assert await _decide(state, card, "approve", owner_principal()) == 200
    assert await await_until(task, what="the call") == "granted"

    assert host_exec_granted(APP) is True
    assert host_exec_granted(OTHER) is False
    assert _ops(rows) == [("asked", ""), ("allowed", "")]
    asked, allowed = rows
    for row in rows:
        assert row["caller"] == f"app:{APP}" and row["source"] == "app"
    assert asked["resources"] == f"approval={card['id']} slot=selected"
    assert allowed["resources"] == f"approval={card['id']}"
    assert allowed.get("critical") is True and asked.get("critical") is not True
    # The grant stands now: the next call answers at once, with no card and no row.
    assert (
        await _lifecycle(tmp_path).request_host_exec_grant(_Req(state), text=TEXT, purpose=PURPOSE)
        == "granted"
    )
    assert _cards(state) == [] and len(rows) == 2


@pytest.mark.asyncio
async def test_no_argument_names_an_app_and_a_self_built_sdk_asks_for_no_one(
    tmp_path, state, enabled, rows
) -> None:
    lifecycle = _lifecycle(tmp_path)
    for keyword in ("app_name", "name", "app"):
        with pytest.raises(TypeError):
            await lifecycle.request_host_exec_grant(  # type: ignore[call-arg]
                _Req(state), text=TEXT, purpose=PURPOSE, **{keyword: OTHER}
            )
    # An SDK the app builds itself, for another app's name or for its own, is not the
    # gateway's: it is refused before anything is read.
    for app in (OTHER, APP):
        with pytest.raises(LookupError):
            await AppLifecycleSDK(app).request_host_exec_grant(
                _Req(state), text=TEXT, purpose=PURPOSE, wait_secs=0
            )
    assert state._pending_approvals == {}
    assert host_exec_granted(OTHER) is False and host_exec_granted(APP) is False
    assert rows == []


@pytest.mark.asyncio
async def test_a_name_that_is_not_an_app_name_raises_no_card(state, rows) -> None:
    lifecycle = AppLifecycleSDK("../grant-probe", named_by_gateway=True)
    answer = await lifecycle.request_host_exec_grant(
        _Req(state), text=TEXT, purpose=PURPOSE, wait_secs=0
    )
    assert answer == ""
    assert state._pending_approvals == {}
    assert [(r["outcome"], r["error"]) for r in rows] == [("denied", "not an app name")]


# ── the record on, and governance ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_record_that_says_off_raises_no_card(tmp_path, state, rows) -> None:
    _record(tmp_path, APP, enabled=False)
    for app in (APP, "never-installed"):
        answer = await _lifecycle(tmp_path, app).request_host_exec_grant(
            _Req(state), text=TEXT, purpose=PURPOSE, wait_secs=0
        )
        assert answer == ""
        assert _ops(rows, app) == [("denied", "the app is not turned on")]
    assert state._pending_approvals == {}
    assert host_exec_granted(APP) is False


@pytest.mark.asyncio
async def test_a_disable_before_the_answer_wins(tmp_path, state, enabled, rows) -> None:
    task = _ask(tmp_path, state)
    card = await _card(state)
    _record(tmp_path, APP, enabled=False)
    assert await _decide(state, card, "approve", owner_principal()) == 200
    assert await await_until(task, what="the call") == ""

    assert host_exec_granted(APP) is False
    assert _ops(rows) == [("asked", ""), ("denied", "the app is not turned on")]


@pytest.mark.asyncio
async def test_a_policy_that_denies_the_app_raises_no_card(
    tmp_path, state, enabled, rows, monkeypatch
) -> None:
    from kiro_crew.apps import manager

    monkeypatch.setattr(manager, "_app_activation_denied", lambda _name: "denied by policy")
    answer = await _lifecycle(tmp_path).request_host_exec_grant(
        _Req(state), text=TEXT, purpose=PURPOSE, wait_secs=0
    )
    assert answer == ""
    assert state._pending_approvals == {}
    assert host_exec_granted(APP) is False
    # The policy's own text stays in its governance row; this row names the refusal.
    assert _ops(rows) == [("denied", "governance does not permit activating the app")]


@pytest.mark.asyncio
async def test_a_policy_that_denies_the_app_before_the_answer_wins(
    tmp_path, state, enabled, rows, monkeypatch
) -> None:
    from kiro_crew.apps import manager

    task = _ask(tmp_path, state)
    card = await _card(state)
    monkeypatch.setattr(manager, "_app_activation_denied", lambda _name: "denied by policy")
    assert await _decide(state, card, "approve", owner_principal()) == 200
    assert await await_until(task, what="the call") == ""

    assert host_exec_granted(APP) is False
    assert _ops(rows)[-1] == ("denied", "governance does not permit activating the app")


@pytest.mark.asyncio
async def test_a_check_that_raises_asks_nobody(tmp_path, state, enabled, rows, monkeypatch) -> None:
    from kiro_crew.apps import manager

    def _unreadable(_name: str) -> bool:
        raise OSError("record unreadable")

    monkeypatch.setattr(manager, "is_app_enabled", _unreadable)
    answer = await _lifecycle(tmp_path).request_host_exec_grant(
        _Req(state), text=TEXT, purpose=PURPOSE, wait_secs=0
    )
    assert answer == ""
    assert state._pending_approvals == {}
    assert _ops(rows) == [("denied", "the app's record or policy could not be read")]


@pytest.mark.asyncio
async def test_no_dashboard_to_ask_raises_no_card(tmp_path, enabled, rows) -> None:
    answer = await _lifecycle(tmp_path).request_host_exec_grant(
        _Req(None), text=TEXT, purpose=PURPOSE, wait_secs=0
    )
    assert answer == ""
    assert _ops(rows) == [("denied", "no dashboard to ask")]


def test_the_grant_is_written_under_the_record_lock_after_its_row(
    enabled, rows, monkeypatch
) -> None:
    """``disable_app`` holds the same lock, so it cannot land between check and write."""
    from kiro_crew.apps import manager_records

    seen: list[tuple[int, int]] = []

    def _grant(name: str) -> bool:
        held = getattr(manager_records._record_lock_state, "held", {}).get(name, 0)
        seen.append((held, len(rows)))
        return True

    monkeypatch.setattr(host_exec_grants, "grant_host_exec", _grant)
    assert host_exec_grant_card._grant_if_still_allowed(APP, "approval=x") == ("allowed", "")
    assert seen == [(1, 1)]
    assert rows[0]["outcome"] == "allowed" and rows[0]["critical"] is True


@pytest.mark.asyncio
async def test_a_grant_whose_row_cannot_land_is_not_written(
    tmp_path, state, enabled, monkeypatch
) -> None:
    written: list[dict[str, Any]] = []

    class _FullSel:
        def log_api_access(self, **row: Any) -> None:
            if row.get("critical"):
                raise OSError("no space left on device")
            written.append(dict(row))

    monkeypatch.setattr(audit_sdk, "sel", lambda: _FullSel())
    task = _ask(tmp_path, state)
    card = await _card(state)
    assert await _decide(state, card, "approve", owner_principal()) == 200
    assert await await_until(task, what="the call") == ""

    assert host_exec_granted(APP) is False
    assert _ops(written)[-1] == (
        "failed",
        "the grant could not be recorded in the security event log",
    )


@pytest.mark.asyncio
async def test_a_grant_that_cannot_be_written_says_so(
    tmp_path, state, enabled, rows, monkeypatch
) -> None:
    monkeypatch.setattr(host_exec_grants, "grant_host_exec", lambda _name: False)
    task = _ask(tmp_path, state)
    card = await _card(state)
    assert await _decide(state, card, "approve", owner_principal()) == 200
    assert await await_until(task, what="the call") == ""
    assert _ops(rows) == [
        ("asked", ""),
        ("allowed", ""),
        ("failed", "the grant could not be written"),
    ]


# ── an answer only the owner gives ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_teammates_yes_writes_nothing(tmp_path, state, enabled, rows) -> None:
    from kiro_crew.shared_crew import decisions as shared_decisions

    task = _ask(tmp_path, state)
    card = await _card(state)
    reply = shared_decisions.resolve_state_approval(
        state, _teammate_request(), card["id"], True, "approved", "t1"
    )
    assert reply is not None and reply[0] == 200
    assert await await_until(task, what="the call") == ""

    assert host_exec_granted(APP) is False
    assert _ops(rows)[-1] == ("denied", "the answer was not the owner's own")


@pytest.mark.asyncio
async def test_an_app_tokens_answer_is_refused_and_writes_nothing(
    tmp_path, state, enabled, rows, monkeypatch
) -> None:
    """An app token resolves no state-level card, with the session approval grant or without."""
    from kiro_crew.dashboard import chat_handlers

    async def _granted(_request: Any, _app: str, **_kw: Any) -> bool:
        return True

    task = _ask(tmp_path, state)
    card = await _card(state)
    # Without the grant the caller gate refuses the app.
    for app in (APP, OTHER):
        assert await _decide(state, card, "approve", owner_principal(), app=app) != 200
    # With it, the app's leg consults only slot approvals: the card is not one.
    monkeypatch.setattr(chat_handlers, "session_grant", _granted)
    for app in (APP, OTHER):
        assert await _decide(state, card, "approve", owner_principal(), app=app) == 404
    assert _cards(state) == [card]
    assert not task.done()
    assert host_exec_granted(APP) is False

    await _expire(state, card)
    assert await await_until(task, what="the call") == ""
    assert host_exec_granted(APP) is False
    assert _ops(rows)[-1] == ("denied", "no answer from the owner")


@pytest.mark.asyncio
async def test_a_yes_no_person_gave_writes_nothing(tmp_path, state, enabled, rows) -> None:
    """The bare resolver a Trust/YOLO sweep, auto-approval or a channel button uses
    settles the card with no verified person behind it: no grant."""
    task = _ask(tmp_path, state)
    card = await _card(state)
    assert state.resolve_approval(card["id"], True) is True
    assert await await_until(task, what="the call") == ""

    assert host_exec_granted(APP) is False
    assert _ops(rows)[-1] == ("denied", "the answer was not the owner's own")


@pytest.mark.asyncio
async def test_an_internal_secret_callers_yes_writes_nothing(tmp_path, state, enabled) -> None:
    """A local process holding the internal secret answers as the system principal."""
    from kiro_crew.shared_crew.identity import INTERNAL_COMPONENT

    task = _ask(tmp_path, state)
    card = await _card(state)
    await _decide(state, card, "approve", Principal.system(INTERNAL_COMPONENT), internal=True)
    if not task.done():
        await _expire(state, card)
    assert await await_until(task, what="the call") == ""
    assert host_exec_granted(APP) is False


# ── the owner's no is kept ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_owners_no_writes_nothing_and_raises_no_second_card(
    tmp_path, state, enabled, rows
) -> None:
    task = _ask(tmp_path, state)
    card = await _card(state)
    assert await _decide(state, card, "reject", owner_principal()) == 200
    assert await await_until(task, what="the call") == ""
    assert host_exec_granted(APP) is False

    again = await _lifecycle(tmp_path).request_host_exec_grant(
        _Req(state), text=TEXT, purpose=PURPOSE, wait_secs=0
    )
    assert again == ""
    assert _cards(state) == []
    assert _ops(rows) == [
        ("asked", ""),
        ("denied", "the owner declined"),
        ("denied", "the owner already declined"),
    ]

    # The no is the one app's: another app's owner is still asked.
    other = _ask(tmp_path, state, OTHER, wait=0)
    assert await await_until(other, what="the other call") == "asked"
    await _expire(state, await _card(state, OTHER), OTHER)


@pytest.mark.asyncio
async def test_a_teammates_no_keeps_nothing(tmp_path, state, enabled, rows) -> None:
    from kiro_crew.shared_crew import decisions as shared_decisions

    task = _ask(tmp_path, state)
    card = await _card(state)
    shared_decisions.resolve_state_approval(
        state, _teammate_request(), card["id"], False, "rejected", "t1"
    )
    assert await await_until(task, what="the call") == ""
    assert _ops(rows)[-1] == ("denied", "no answer from the owner")

    second = _ask(tmp_path, state, wait=0)
    assert await await_until(second, what="the second call") == "asked"
    fresh = await _card(state)
    assert fresh["id"] != card["id"]
    await _expire(state, fresh)


@pytest.mark.asyncio
async def test_a_no_given_while_a_call_waits_on_its_checks_raises_no_second_card(
    tmp_path, state, enabled, monkeypatch
) -> None:
    """The remembered no is read again after the checks' awaits."""

    def _owner_says_no_meanwhile(app: str) -> str:
        host_exec_grant_card._declined.add(app)
        return ""

    monkeypatch.setattr(host_exec_grant_card, "_refusal", _owner_says_no_meanwhile)
    answer = await _lifecycle(tmp_path).request_host_exec_grant(
        _Req(state), text=TEXT, purpose=PURPOSE, wait_secs=0
    )
    assert answer == ""
    assert state._pending_approvals == {}


# ── one card per app, and the wait ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_wait_answers_asked_and_one_card_per_app_stays_open(
    tmp_path, state, enabled, rows
) -> None:
    first = await _lifecycle(tmp_path).request_host_exec_grant(
        _Req(state), text=TEXT, purpose=PURPOSE, wait_secs=0
    )
    second = await _lifecycle(tmp_path).request_host_exec_grant(
        _Req(state), text="another question", purpose=PURPOSE, wait_secs=0
    )
    assert first == second == "asked"
    card = await _card(state)
    assert len(_cards(state)) == 1
    assert card["tool_input"] == TEXT
    assert host_exec_granted(APP) is False

    # Another app's ask is its own card beside it.
    assert await await_until(_ask(tmp_path, state, OTHER, wait=0), what="other") == "asked"
    other = await _card(state, OTHER)
    assert len(_cards(state)) == 1 and len(_cards(state, OTHER)) == 1

    # The open card still takes the owner's yes, and a later call finds the grant.
    pending = host_exec_grant_card._pending[APP]
    assert await _decide(state, card, "approve", owner_principal()) == 200
    assert await await_until(pending, what="the card's task") is True
    assert (
        await _lifecycle(tmp_path).request_host_exec_grant(
            _Req(state), text=TEXT, purpose=PURPOSE, wait_secs=0
        )
        == "granted"
    )
    assert host_exec_granted(OTHER) is False
    await _expire(state, other, OTHER)
    assert [outcome for outcome, _ in _ops(rows)] == ["asked", "allowed"]


@pytest.mark.asyncio
async def test_a_grant_written_while_a_call_waits_raises_no_second_card(
    tmp_path, state, enabled, monkeypatch
) -> None:
    def _owner_said_yes_meanwhile(app: str) -> str:
        grant_host_exec(app)
        return ""

    monkeypatch.setattr(host_exec_grant_card, "_refusal", _owner_said_yes_meanwhile)
    answer = await _lifecycle(tmp_path).request_host_exec_grant(
        _Req(state), text=TEXT, purpose=PURPOSE
    )
    assert answer == "granted"
    assert state._pending_approvals == {}


@pytest.mark.parametrize(
    ("wait", "bounded"),
    [
        (0, 0.0),
        (5, 5.0),
        (12.5, 12.5),
        (30, 30.0),
        (3600, 30.0),
        (-1, 20.0),
        (float("nan"), 20.0),
        (True, 20.0),
        ("5", 20.0),
        (None, 20.0),
    ],
)
def test_the_wait_is_clamped(wait: object, bounded: float) -> None:
    assert host_exec_grant_card.bounded_wait(wait) == bounded


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "purpose", "error"),
    [
        (None, PURPOSE, TypeError),
        (TEXT, b"bytes", TypeError),
        ("   ", PURPOSE, ValueError),
        (TEXT, "", ValueError),
        ("x" * 2001, PURPOSE, ValueError),
        (TEXT, "y" * 2001, ValueError),
    ],
)
async def test_the_card_lines_are_checked_before_anything_is_read(
    tmp_path, state, enabled, rows, text: Any, purpose: Any, error: type[Exception]
) -> None:
    with pytest.raises(error):
        await _lifecycle(tmp_path).request_host_exec_grant(
            _Req(state), text=text, purpose=purpose, wait_secs=0
        )
    assert state._pending_approvals == {}
    assert rows == []

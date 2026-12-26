"""One caller identity per computer-use invoke, and the desktop agent's reading of it.

The real invoke handler runs the real dispatcher over the shipped fake backend, behind
two stand-ins for the auth middleware: the verified-secret grant, and the Unix-socket
peer check, which attests a declared ``X-Session-Key`` only when it is the calling
process's own key and refuses any other (``peer=None`` is a transport with no peer
check). The desktop agent is bound as the gateway binds it, over a dashboard state
with a desktop chat and an ordinary chat; the hold is one on injected fakes.

A key no transport attested never has a root, and is a desktop caller while a desktop
turn is live; outside one it reads as its lineage, like any key.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from computer_use_api_helpers import (  # noqa: F401 -- fixtures are requested by name
    _reset_ctx,
    home_fixture,
    mock_sel_fixture,
    no_agent_spec_rewrite,
    no_real_probe,
    profiles_dir_fixture,
)

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent import identity
from kiro_crew.computer_use.desktop_agent.hold import REFUSAL_NOT_RUNNING, Hold
from kiro_crew.computer_use.types import OBS_SUPPRESSED_DESKTOP_NOTE
from kiro_crew.dashboard.handlers import computer_use as cu_api
from kiro_crew.dashboard.handlers.computer_use_desktop_agent import bind_desktop_agent
from kiro_crew.dashboard.state_parts.slot_directory import SlotOrigin
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend

DESK = "dashboard:chat-1-100"
OTHER = "dashboard:chat-2-100"
UNRESOLVED = "unresolved:4242"
DRAW = {"app": "Fake Draw"}
SEE_FILES = {"app": "Fake Files", "screenshot": True}


def _slot(key: str, origin: str) -> SimpleNamespace:
    return SimpleNamespace(key=key, _origin=origin, created_at="2026-12-16T00:00:00+00:00")


#: The dashboard's slots: one desktop chat and one ordinary chat.
BOTH = {
    "chat-1-100": _slot("chat-1-100", SlotOrigin.DESKTOP_AGENT),
    "chat-2-100": _slot("chat-2-100", SlotOrigin.USER),
}
ORDINARY_ONLY = {"chat-2-100": BOTH["chat-2-100"]}


@pytest.fixture
def fake(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    (home / "computer_use.json").write_text(json.dumps({"enabled": True}), encoding="utf-8")
    shots = tmp_path / "shots"
    shots.mkdir()
    monkeypatch.setattr(cu_service, "_shot_dir", lambda: str(shots))

    def fresh() -> None:
        cu_backend.reset_shared_backend()
        cu_service.reset_shared_service()
        cu_index.reset_shared_index()

    fresh()
    backend = cu_backend.get_shared_backend()
    assert isinstance(backend, FakeComputerUseBackend)
    backend.shots = shots  # type: ignore[attr-defined]
    try:
        yield backend
    finally:
        fresh()


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> Iterator[Hold]:
    """The gateway's hold on fakes: the person never touches the input devices."""
    fresh = Hold(
        idle_reader=lambda _type: 3600.0,
        frontmost=lambda _pid: True,
        clock=lambda: 1000.0,
        settle_wait=lambda _secs: None,
    )
    monkeypatch.setattr(fresh, "_start_poller_locked", lambda: None)
    monkeypatch.setattr(hold_mod, "_HOLD", fresh)
    try:
        yield fresh
    finally:
        fresh.reset()


@pytest.fixture
def scopes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The session keys the invoke leg opened a live-view frame scope for."""
    opened: list[str] = []
    real = cu_api.frame_scope

    def recording(*, session_key: str, withheld: bool = False, **scope: Any) -> Any:
        if not withheld:  # a withheld call publishes no scope
            opened.append(session_key)
        return real(session_key=session_key, withheld=withheld, **scope)

    monkeypatch.setattr(cu_api, "frame_scope", recording)
    return opened


def _app(peer: "str | None", slots: dict[str, Any], *, macos: bool = True) -> web.Application:
    @web.middleware
    async def middleware(request: web.Request, handler: Any) -> web.StreamResponse:
        request["internal_auth"] = True
        declared = request.headers.get("X-Session-Key", "")
        if declared and peer is not None:
            if declared != peer:
                return web.json_response(
                    {"error": "Forbidden", "code": "peer_session_mismatch"}, status=403
                )
            request["peer_verified"] = True
        return await handler(request)

    app = web.Application(middlewares=[middleware])
    app["state"] = SimpleNamespace(owner_id="", _slots=dict(slots))
    app.router.add_post("/api/computer-use/invoke", cu_api.api_computer_use_invoke)
    bind_desktop_agent(app, is_macos=lambda: macos)
    return app


async def _invoke(
    peer: "str | None",
    *,
    header: str,
    body: str,
    tool: str,
    args: dict[str, Any],
    slots: "dict[str, Any] | None" = None,
    macos: bool = True,
) -> tuple[int, dict[str, Any]]:
    """POST one call as the shim's process for *peer* would, naming *header* and *body*."""
    headers = {"X-Session-Key": header} if header else {}
    app = _app(peer, BOTH if slots is None else slots, macos=macos)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/computer-use/invoke",
            json={"tool": tool, "args": args, "session_key": body},
            headers=headers,
        )
        return resp.status, await resp.json()


def _calls(backend: Any, name: str) -> list[dict[str, Any]]:
    return [kwargs for method, kwargs in backend.calls if method == name]


def _denied_audits(mock_sel: Any) -> list[dict[str, Any]]:
    return [
        call.kwargs
        for call in mock_sel.log_api_access.call_args_list
        if call.kwargs.get("operation") == cu_api.OP_INVOKE
        and call.kwargs.get("outcome") == "denied"
    ]


def _paused_desktop_run(held: Hold) -> None:
    held.start_run(DESK)
    held.pause()


# ── one identity per request ──


@pytest.mark.asyncio
async def test_a_body_key_that_differs_from_the_header_is_refused(
    fake, held, mock_sel, scopes
) -> None:
    """The desktop chat's process declares its own, verified key in the header and
    names an ordinary chat in the body: the call is refused before it is dispatched."""
    _paused_desktop_run(held)
    status, body = await _invoke(
        DESK, header=DESK, body=OTHER, tool="computer_launch_app", args=DRAW
    )
    assert status == 403
    assert body["code"] == "session_key_mismatch"
    assert _calls(fake, "launch_app") == []
    assert scopes == []
    assert len(_denied_audits(mock_sel)) == 1


@pytest.mark.asyncio
async def test_a_declared_body_key_with_no_header_is_refused(fake, held, mock_sel, scopes) -> None:
    """A body key with no header names a caller nothing verified."""
    _paused_desktop_run(held)
    status, body = await _invoke(DESK, header="", body=OTHER, tool="computer_launch_app", args=DRAW)
    assert status == 403
    assert body["code"] == "session_key_mismatch"
    assert _calls(fake, "launch_app") == []
    assert scopes == []
    assert len(_denied_audits(mock_sel)) == 1


# ── the desktop agent's reading of an attested and an unattested key ──


@pytest.mark.asyncio
async def test_an_unattested_caller_cannot_act_or_see_while_the_run_is_paused(
    fake, held, mock_sel, scopes
) -> None:
    """A transport with no peer check takes the header on the caller's word: while a
    desktop turn is live (a paused run's turn is still open) that caller is a desktop
    caller with no root."""
    _paused_desktop_run(held)
    status, body = await _invoke(
        None, header=OTHER, body=OTHER, tool="computer_launch_app", args=DRAW
    )
    assert status == 200
    assert REFUSAL_NOT_RUNNING in body["text"]
    assert _calls(fake, "launch_app") == []
    status, body = await _invoke(
        None, header=OTHER, body=OTHER, tool="computer_get_state", args=SEE_FILES
    )
    assert status == 200
    assert "Fake Files" in body["text"]
    assert OBS_SUPPRESSED_DESKTOP_NOTE in body["text"]
    assert [call["want_image"] for call in _calls(fake, "snapshot")] == [False]
    assert list(fake.shots.iterdir()) == []
    assert scopes == []


@pytest.mark.asyncio
async def test_an_unresolved_caller_acts_on_nothing_while_a_desktop_turn_is_live(
    fake, held, scopes
) -> None:
    """The desktop chat's run is going: a caller the shim could not name is a desktop
    caller with no root, so it acts on nothing and its screenshots follow the switch."""
    held.start_run(DESK)
    status, body = await _invoke(
        None, header="", body=UNRESOLVED, tool="computer_launch_app", args=DRAW
    )
    assert status == 200
    assert REFUSAL_NOT_RUNNING in body["text"]
    assert _calls(fake, "launch_app") == []
    status, body = await _invoke(
        None, header="", body=UNRESOLVED, tool="computer_get_state", args=SEE_FILES
    )
    assert OBS_SUPPRESSED_DESKTOP_NOTE in body["text"]
    assert [call["want_image"] for call in _calls(fake, "snapshot")] == [False]
    assert list(fake.shots.iterdir()) == []
    assert scopes == []


@pytest.mark.asyncio
async def test_an_attested_ordinary_session_is_unaffected(fake, held, scopes) -> None:
    _paused_desktop_run(held)
    status, body = await _invoke(
        OTHER, header=OTHER, body=OTHER, tool="computer_launch_app", args=DRAW
    )
    assert status == 200
    assert "Error:" not in body["text"]
    assert len(_calls(fake, "launch_app")) == 1
    fake.calls.clear()
    status, body = await _invoke(
        OTHER, header=OTHER, body=OTHER, tool="computer_get_state", args=SEE_FILES
    )
    assert OBS_SUPPRESSED_DESKTOP_NOTE not in body["text"]
    assert [call["want_image"] for call in _calls(fake, "snapshot")] == [True]
    # One image for the launch's refresh, one for the state.
    assert len(list(fake.shots.iterdir())) == 2
    assert scopes == [OTHER, OTHER]
    # A desktop run's target is named only by its own chat's calls.
    assert (held.snapshot().target_app, held.snapshot().target_pid) == ("", 0)


@pytest.mark.asyncio
async def test_the_attested_desktop_root_acts_during_its_running_run(fake, held, scopes) -> None:
    held.start_run(DESK)
    status, body = await _invoke(
        DESK, header=DESK, body=DESK, tool="computer_launch_app", args=DRAW
    )
    assert status == 200
    assert "Error:" not in body["text"]
    assert len(_calls(fake, "launch_app")) == 1
    assert (held.snapshot().target_app, held.snapshot().target_pid) == ("Fake Draw", 4104)
    # Its screenshots still follow the switch, which is off.
    status, body = await _invoke(
        DESK, header=DESK, body=DESK, tool="computer_get_state", args=SEE_FILES
    )
    assert OBS_SUPPRESSED_DESKTOP_NOTE in body["text"]
    assert scopes == []


def _never_ran(_held: Hold) -> None:
    """No desktop run on this gateway yet."""


def _ran_and_ended(held: Hold) -> None:
    """The desktop agent was used here: the hold still names its run, whose turn ended."""
    held.start_run(DESK)
    held.turn_ended(DESK)
    assert (held.snapshot().session_key, held.snapshot().turn_open) == (DESK, False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "header, named", [(OTHER, OTHER), ("", UNRESOLVED)], ids=["ordinary", "unresolved"]
)
@pytest.mark.parametrize(
    "slots, macos, history",
    [
        (ORDINARY_ONLY, True, _never_ran),
        (BOTH, False, _never_ran),
        (BOTH, True, _never_ran),
        (BOTH, True, _ran_and_ended),
    ],
    ids=["no_desktop_chat", "not_macos", "desktop_chat_exists", "desktop_run_ended"],
)
async def test_an_unattested_caller_acts_and_sees_while_no_desktop_turn_is_live(
    fake,
    held,
    scopes,
    slots: dict[str, Any],
    macos: bool,
    history: Callable[[Hold], None],
    header: str,
    named: str,
) -> None:
    """A GUI-launched shim's unresolved key and an ordinary key no peer check attested
    are ordinary callers while no desktop turn is live, however the desktop agent was
    used before: the mutating verb is dispatched and the screenshot is kept."""
    history(held)
    status, body = await _invoke(
        None,
        header=header,
        body=named,
        tool="computer_launch_app",
        args=DRAW,
        slots=slots,
        macos=macos,
    )
    assert status == 200
    assert "Error:" not in body["text"]
    assert len(_calls(fake, "launch_app")) == 1
    fake.calls.clear()
    status, body = await _invoke(
        None,
        header=header,
        body=named,
        tool="computer_get_state",
        args=SEE_FILES,
        slots=slots,
        macos=macos,
    )
    assert status == 200
    assert OBS_SUPPRESSED_DESKTOP_NOTE not in body["text"]
    assert [call["want_image"] for call in _calls(fake, "snapshot")] == [True]
    # One image for the launch's refresh, one for the state.
    assert len(list(fake.shots.iterdir())) == 2
    assert scopes == [named, named]
    # Neither call named the desktop run's target.
    assert (held.snapshot().target_app, held.snapshot().target_pid) == ("", 0)


@pytest.mark.parametrize("macos", [True, False], ids=["macos", "not_macos"])
def test_an_unattested_desktop_root_key_has_no_root_when_the_run_starts_after_it_is_read(
    held, macos: bool
) -> None:
    """The desktop chat's own key, unattested, read while no desktop turn is live: it
    is a desktop caller with no root, so the run an ask starts right after the reading
    still refuses it. The same key attested is the run's root and acts. The reading is
    the same on any platform."""
    from kiro_crew.computer_use import desktop_agent

    _app(None, BOTH, macos=macos)
    try:
        caller = desktop_agent.desktop_caller(DESK, attested=False)
        assert caller == identity.DesktopCaller(desktop=True, root=None)
        held.start_run(DESK)
        assert desktop_agent.hold_refusal("computer_click", caller) == REFUSAL_NOT_RUNNING
        live = desktop_agent.desktop_caller(DESK, attested=False)
        assert live == identity.DesktopCaller(desktop=True, root=None)
        assert desktop_agent.hold_refusal("computer_click", live) == REFUSAL_NOT_RUNNING
        attested = desktop_agent.desktop_caller(DESK, attested=True)
        assert attested == identity.DesktopCaller(desktop=True, root=DESK)
        assert desktop_agent.hold_refusal("computer_click", attested) is None
    finally:
        identity.clear_lookups()

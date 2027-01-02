"""A dashboard chat's "Use workflows" choice: Kiro Agent's ``workflowLaunch`` option.

The chat's value is read from what its live session reports and written per chat
with ``session/set_config_option``; a chat with no session yet shows, and its first
session takes before its first prompt, the person's own pick. Only that pick is
remembered for new chats: a value the agent reports or restores never is.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from acp_runtime_helpers import _make_runtime
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_acp_harness_wire_parity import _fast_no_report_ceiling  # noqa: F401 - used by name
from test_kas_workflows_off_switch_wire import _new_and_load, _session_new

from kiro_crew.acp.client import AcpError, AcpProcessDied, AcpTimeoutError
from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    METHOD_SESSION_NEW,
    METHOD_SET_CONFIG_OPTION,
)
from kiro_crew.dashboard.chat import api_chat_slot_selection_capabilities
from kiro_crew.dashboard.handlers import _shared
from kiro_crew.dashboard.handlers.chat_workflow_launch import (
    api_chat_slot_workflow_launch,
    own_pick_reader,
)
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.kas_workflows import chat as kas_chat
from kiro_crew.kas_workflows import launch_setting
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

#: Kiro Agent's own names for its values (``workflow-launch-setting.ts``).
_NAMES = {
    "when-asked": "When asked",
    "large-tasks": "Large tasks only",
    "delegate-all": "Delegate all work",
}


def _option(value: str, *, option_id: str = "workflowLaunch", **extra: str) -> dict:
    return {
        "id": option_id,
        "name": "Workflow use",
        "type": "select",
        "currentValue": value,
        "options": [{"value": v, "name": n} for v, n in _NAMES.items()],
        **extra,
    }


def _answer(value: str) -> dict:
    return {"value": value, "options": [{"value": v, "name": n} for v, n in _NAMES.items()]}


def _provider(backend: str, options: list[dict]) -> AcpProvider:
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=backend)
    client = MagicMock()
    client.backend = backend
    client.runtime = SimpleNamespace(acp_backend=backend)
    client.session_id = "sid-1"
    client.acp_config_options = options
    client.has_active_turn = MagicMock(return_value=False)

    async def _write(config_id: str, value: str) -> None:
        # Kiro Agent answers with the session's full configOptions, which the
        # session keeps in place of the old ones.
        client.acp_config_options = [_option(value)]

    client.set_config_option = AsyncMock(side_effect=_write)
    provider._client = client
    return provider


def _state(*slot_keys: str) -> MagicMock:
    state = MagicMock(spec=DashboardState)
    state._slots = {key: _ChatSlot(key) for key in slot_keys}
    return state


def _saved_sessions(*session_keys: str) -> SimpleNamespace:
    """A session map in which only *session_keys* have a saved session to bring back."""
    return SimpleNamespace(
        may_resume=lambda key: key in session_keys, get_native_fork=lambda key: None
    )


#: The session manager of a chat that never had a session.
_NO_SAVED_SESSIONS = SimpleNamespace(_session_map=_saved_sessions(), _fold_key=lambda key: key)


def _app(provider: object, **providers: object) -> web.Application:
    """The two routes over a chat ``test`` on *provider* and one per name in *providers*."""
    live = {"dashboard:test": provider, **{f"dashboard:{k}": p for k, p in providers.items()}}
    state = _state("test", *providers)
    state.sessions = MagicMock()
    state.sessions.get_provider = MagicMock(side_effect=live.get)
    state.sessions.try_acquire = AsyncMock(return_value=True)
    state.sessions.release = MagicMock()
    state.sessions._fold_key = MagicMock(side_effect=lambda key: key)
    state.sessions._session_map = _saved_sessions()
    app = web.Application()
    app["state"] = state
    app.router.add_get(
        "/api/chat/slots/{slot}/selection-capabilities", api_chat_slot_selection_capabilities
    )
    app.router.add_post("/api/chat/slots/{slot}/workflow-launch", api_chat_slot_workflow_launch)
    return app


def _own_pick(app: web.Application, slot: str = "test") -> str:
    """The chat's own pick, as a session start of the chat reads it."""
    return own_pick_reader(app["state"])(f"dashboard:{slot}")


async def _remember(value: str) -> None:
    await launch_setting.remember_pick(value, launch_setting.accept_pick())


async def _cold(session_key: str = "dashboard:chat-new", own_pick: str = "") -> dict | None:
    """What a chat with no session yet offers."""
    return await launch_setting.capability(
        None, session_key, ACP_BACKEND_KAS, own_pick=own_pick, sessions=_NO_SAVED_SESSIONS
    )


@pytest.fixture
def owner(monkeypatch):
    """The dashboard owner's browser: the owner gate lets the request through."""
    monkeypatch.setattr(_shared, "require_owner_dashboard_request", AsyncMock(return_value=None))


@pytest.fixture
def live_reads(monkeypatch):
    """The parts of the live selection-capabilities read this file does not pin."""
    monkeypatch.setattr(AcpProvider, "supports_effort", lambda self: False)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers._own_models_field", AsyncMock(return_value={})
    )


@pytest.fixture
def workflows_on(monkeypatch):
    """Kiro Workflows is on for new dashboard chats."""
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)


@pytest.fixture
def cold_kas_chat(monkeypatch, workflows_on):
    """A chat with no session yet that would start on Kiro Agent."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers._configured_backend_for_slot",
        AsyncMock(return_value=ACP_BACKEND_KAS),
    )


# ── Reading the option ──


@pytest.mark.parametrize(
    "option",
    [
        _option("large-tasks"),
        # Another Kiro client also matches it by category; a write names the own id.
        _option("large-tasks", option_id="workflowUse", category="workflowLaunch"),
    ],
)
def test_the_option_is_read_by_its_id_or_its_category(option):
    # Given: a session that reports the option beside another one
    reported = [{"id": "model", "type": "select", "currentValue": "auto"}, option]

    # When: the option is read
    read = launch_setting.offered_option(reported)

    # Then: it carries the agent's value, its own id and the agent's names
    assert read is not None
    assert read.config_id == option["id"]
    assert read.answer() == _answer("large-tasks")


@pytest.mark.parametrize("reported", [None, [], [{"id": "model", "currentValue": "auto"}], "x"])
def test_a_session_without_the_option_offers_none(reported):
    assert launch_setting.offered_option(reported) is None


# ── A chat with a live session ──


@pytest.mark.asyncio
async def test_a_pick_is_written_to_the_live_session_and_remembered(owner, live_reads):
    # Given: a Kiro Agent chat on the agent's default
    provider = _provider(ACP_BACKEND_KAS, [_option("when-asked")])
    app = _app(provider)
    async with TestClient(TestServer(app)) as client:
        caps = await (await client.get("/api/chat/slots/test/selection-capabilities")).json()
        assert caps["workflow_launch"] == _answer("when-asked")

        # When: the person picks another value
        resp = await client.post(
            "/api/chat/slots/test/workflow-launch", json={"value": "delegate-all"}
        )

        # Then: the session is set, the answer is the agent's read-back, and new chats start on it
        assert resp.status == 200
        assert await resp.json() == {"ok": True, "workflow_launch": _answer("delegate-all")}
        caps = await (await client.get("/api/chat/slots/test/selection-capabilities")).json()
        assert caps["workflow_launch"] == _answer("delegate-all")
    provider._client.set_config_option.assert_awaited_once_with("workflowLaunch", "delegate-all")
    app["state"].sessions.try_acquire.assert_awaited_once_with("dashboard:test")
    app["state"].sessions.release.assert_called_once_with("dashboard:test", wake_queue=True)
    assert launch_setting.load_remembered() == "delegate-all"
    # And: the chat keeps it as a setting of its own, saved with it
    assert _own_pick(app) == "delegate-all"
    assert app["state"]._slots["test"]._dirty is True


@pytest.mark.asyncio
async def test_a_refused_write_keeps_the_value_and_remembers_nothing(owner, live_reads):
    # Given: a session whose agent refuses the write
    provider = _provider(ACP_BACKEND_KAS, [_option("when-asked")])
    provider._client.set_config_option = AsyncMock(side_effect=AcpError("Invalid params"))
    app = _app(provider)
    async with TestClient(TestServer(app)) as client:
        # When: the person picks another value
        resp = await client.post(
            "/api/chat/slots/test/workflow-launch", json={"value": "large-tasks"}
        )

        # Then: the person is told, the chat reads the value it had, and nothing is remembered
        assert resp.status == 502
        body = await resp.json()
        assert body["code"] == "workflow_launch_refused"
        assert "keeps its earlier setting" in body["error"]
        caps = await (await client.get("/api/chat/slots/test/selection-capabilities")).json()
        assert caps["workflow_launch"]["value"] == "when-asked"
    app["state"].sessions.release.assert_called_once_with("dashboard:test", wake_queue=True)
    assert launch_setting.load_remembered() is None
    assert _own_pick(app) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", [AcpTimeoutError("no answer"), AcpProcessDied("gone")])
async def test_a_write_that_got_no_answer_is_not_reported_as_refused(owner, live_reads, lost):
    # Given: a session whose agent may have taken the write, but never answered it
    provider = _provider(ACP_BACKEND_KAS, [_option("when-asked")])
    provider._client.set_config_option = AsyncMock(side_effect=lost)
    app = _app(provider)
    async with TestClient(TestServer(app)) as client:
        # When: the person picks another value
        resp = await client.post(
            "/api/chat/slots/test/workflow-launch", json={"value": "large-tasks"}
        )
        body = await resp.json()

    # Then: the answer claims neither value, and nothing is kept or remembered
    assert resp.status == 502
    assert body["code"] == "workflow_launch_unconfirmed"
    assert "could not be confirmed" in body["error"]
    assert "earlier setting" not in body["error"]
    app["state"].sessions.release.assert_called_once_with("dashboard:test", wake_queue=True)
    assert launch_setting.load_remembered() is None
    assert _own_pick(app) == ""


@pytest.mark.asyncio
async def test_a_live_pick_that_could_not_be_saved_says_so_beside_the_read_back(
    owner, live_reads, monkeypatch
):
    # Given: an earlier pick new chats start on, and a data home that takes no write
    await _remember("when-asked")
    monkeypatch.setattr(
        launch_setting, "_save_remembered", MagicMock(side_effect=OSError("disk full"))
    )
    app = _app(_provider(ACP_BACKEND_KAS, [_option("when-asked")]))
    async with TestClient(TestServer(app)) as client:
        # When: the person picks a value the live session takes
        resp = await client.post(
            "/api/chat/slots/test/workflow-launch", json={"value": "delegate-all"}
        )

        # Then: the answer is the session's new value, and says the pick was not saved
        assert resp.status == 200
        assert await resp.json() == {
            "ok": True,
            "workflow_launch": _answer("delegate-all"),
            "not_saved": True,
        }
        caps = await (await client.get("/api/chat/slots/test/selection-capabilities")).json()
        assert caps["workflow_launch"] == _answer("delegate-all")
    # And: the chat keeps the value its session runs, so a later start of it does not go
    # back to the earlier one, while new chats still start on that
    assert _own_pick(app) == "delegate-all"
    assert launch_setting.load_remembered() == "when-asked"


@pytest.mark.asyncio
async def test_an_agent_reported_value_is_never_remembered(owner, live_reads, workflows_on):
    # Given: a chat whose loaded session restored a value nobody picked here
    provider = _provider(ACP_BACKEND_KAS, [_option("large-tasks")])
    app = _app(provider)
    async with TestClient(TestServer(app)) as client:
        # When: the chat is read, and a new session reports a value of its own
        caps = await (await client.get("/api/chat/slots/test/selection-capabilities")).json()
        handle = SimpleNamespace(
            config_options=[_option("delegate-all")], set_config_option=AsyncMock()
        )
        await launch_setting.apply_pick(handle, "dashboard:chat-other")

    # Then: the chat shows the agent's value, and a new chat still starts on the default
    assert caps["workflow_launch"]["value"] == "large-tasks"
    handle.set_config_option.assert_not_awaited()
    assert launch_setting.load_remembered() is None
    assert not (launch_setting._pick_path()).exists()
    new_chat = await _cold()
    assert new_chat is not None and new_chat["value"] == launch_setting.DEFAULT_VALUE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backend", "options"),
    [
        # A Kiro Agent session offered no option: workflows off, a legacy session, a mode
        # the workflows gate leaves out.
        (ACP_BACKEND_KAS, [{"id": "model", "type": "select", "currentValue": "auto"}]),
        # Another harness's option of the same id is not read.
        (ACP_BACKEND_CLAUDE, [_option("when-asked")]),
        (ACP_BACKEND_KIRO, [_option("when-asked")]),
    ],
)
async def test_a_chat_whose_session_offers_no_option_exposes_none(
    owner, live_reads, backend, options
):
    provider = _provider(backend, options)
    app = _app(provider)
    async with TestClient(TestServer(app)) as client:
        caps = await (await client.get("/api/chat/slots/test/selection-capabilities")).json()
        resp = await client.post(
            "/api/chat/slots/test/workflow-launch", json={"value": "large-tasks"}
        )
        assert resp.status == 409
        assert (await resp.json())["code"] == "workflow_launch_not_offered"
    assert "workflow_launch" not in caps
    provider._client.set_config_option.assert_not_awaited()
    assert launch_setting.load_remembered() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("busy", "lease", "body", "status", "code"),
    [
        # A write mid-turn would read the agent's output beside the streaming turn.
        (True, True, {"value": "large-tasks"}, 409, "turn_in_flight"),
        # A channel turn holds the lease before its prompt is in flight.
        (False, False, {"value": "large-tasks"}, 409, "turn_in_flight"),
        (False, True, {"value": "sometimes"}, 400, "invalid_value"),
        (False, True, {"value": 3}, 400, "invalid_value"),
        (False, True, {}, 400, "invalid_value"),
    ],
)
async def test_a_write_that_cannot_be_made_safely_changes_nothing(
    owner, live_reads, busy, lease, body, status, code
):
    provider = _provider(ACP_BACKEND_KAS, [_option("when-asked")])
    provider._client.has_active_turn = MagicMock(return_value=busy)
    app = _app(provider)
    app["state"].sessions.try_acquire = AsyncMock(return_value=lease)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/slots/test/workflow-launch", json=body)
        assert resp.status == status
        assert (await resp.json())["code"] == code
    provider._client.set_config_option.assert_not_awaited()
    app["state"].sessions.release.assert_not_called()
    assert launch_setting.load_remembered() is None


@pytest.mark.asyncio
async def test_only_the_dashboard_owner_may_pick(monkeypatch, live_reads):
    # Given: a caller the owner gate refuses (an agent's own internal credential)
    denied = web.json_response({"error": "owner only", "code": "owner_only"}, status=403)
    monkeypatch.setattr(_shared, "require_owner_dashboard_request", AsyncMock(return_value=denied))
    provider = _provider(ACP_BACKEND_KAS, [_option("when-asked")])
    app = _app(provider)
    async with TestClient(TestServer(app)) as client:
        # When: it picks a value
        resp = await client.post(
            "/api/chat/slots/test/workflow-launch", json={"value": "delegate-all"}
        )

    # Then: nothing is written or remembered
    assert resp.status == 403
    provider._client.set_config_option.assert_not_awaited()
    assert launch_setting.load_remembered() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("warm", [True, False])
async def test_an_app_tokens_pick_is_refused_and_written_to_the_audit_log(monkeypatch, warm):
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew import sel
    from kiro_crew.dashboard.handlers import workflows as workflow_handlers

    # Given: an installed app's token picking a value for a chat
    audited: list[tuple[str, str]] = []
    on_loop: list[bool] = []

    def _audit(_request, operation, outcome, **_kw):
        audited.append((operation, outcome))
        on_loop.append(threading.current_thread() is loop_thread)

    loop_thread = threading.current_thread()
    monkeypatch.setattr(workflow_handlers, "_audit_authorization", _audit)
    monkeypatch.setattr(sel, "sel_is_warm", lambda: warm)
    provider = _provider(ACP_BACKEND_KAS, [_option("when-asked")])
    request = make_mocked_request(
        "POST",
        "/api/chat/slots/test/workflow-launch",
        app=_app(provider),
        match_info={"slot": "test"},
    )
    request["app"] = "some-app"

    # When: the route reads the request
    resp = await api_chat_slot_workflow_launch(request)

    # Then: it is refused as before, nothing is written, and the refusal is audited
    assert resp.status == 403 and b"dashboard_user_required" in resp.body
    provider._client.set_config_option.assert_not_awaited()
    assert audited == [("chat.slot_workflow_launch", "denied")]
    # A cold log can retry its set-up in this call, so only a warm one runs on the loop.
    assert on_loop == [warm]


# ── A chat with no session yet ──


@pytest.mark.asyncio
async def test_a_new_chat_offers_the_default_until_the_person_picks(workflows_on):
    read = await _cold()
    # The agent's names are known only to a live session.
    assert read == {"value": "when-asked", "options": [{"value": v} for v in _NAMES]}


@pytest.mark.asyncio
async def test_a_pick_in_a_new_chat_is_kept_for_it_and_for_every_new_chat(owner, cold_kas_chat):
    # Given: a chat with no session yet
    app = _app(None)
    async with TestClient(TestServer(app)) as client:
        # When: the person picks a value in it
        resp = await client.post(
            "/api/chat/slots/test/workflow-launch", json={"value": "large-tasks"}
        )

        # Then: the chat shows it, its first session will take it, and new chats start on it
        assert resp.status == 200
        assert (await resp.json())["workflow_launch"]["value"] == "large-tasks"
        caps = await (await client.get("/api/chat/slots/test/selection-capabilities")).json()
        assert caps["workflow_launch"]["value"] == "large-tasks"
    assert _own_pick(app) == "large-tasks"
    assert launch_setting.load_remembered() == "large-tasks"
    other = await _cold("dashboard:chat-other")
    assert other is not None and other["value"] == "large-tasks"


@pytest.mark.asyncio
async def test_a_pick_in_one_new_chat_leaves_another_chats_own_pick(owner, cold_kas_chat):
    # Given: two new chats
    app = _app(None, other=None)
    async with TestClient(TestServer(app)) as client:
        # When: the person picks a value in each
        for slot, value in (("test", "large-tasks"), ("other", "delegate-all")):
            url = f"/api/chat/slots/{slot}/workflow-launch"
            assert (await client.post(url, json={"value": value})).status == 200

    # Then: each keeps its own, and a third starts on the last pick
    assert _own_pick(app, "test") == "large-tasks"
    assert _own_pick(app, "other") == "delegate-all"
    third = await _cold("dashboard:chat-c")
    assert third is not None and third["value"] == "delegate-all"


@pytest.mark.asyncio
async def test_no_number_of_other_chats_picks_drops_a_chats_own(owner, cold_kas_chat):
    # Given: a chat with a pick, then more chats than any in-memory list would hold
    app = _app(None)
    slots = app["state"]._slots
    async with TestClient(TestServer(app)) as client:
        await client.post("/api/chat/slots/test/workflow-launch", json={"value": "large-tasks"})
    for n in range(1100):
        slots[f"c{n}"] = _ChatSlot(f"c{n}")
        slots[f"c{n}"].workflow_launch = "delegate-all"

    # Then: the chat still has it
    assert _own_pick(app) == "large-tasks"


@pytest.mark.asyncio
async def test_a_new_chat_keeps_a_pick_that_could_not_be_saved_for_new_chats(
    owner, cold_kas_chat, monkeypatch
):
    # Given: a chat with an earlier pick, and a data home that takes no write
    app = _app(None)
    app["state"]._slots["test"].workflow_launch = "when-asked"
    monkeypatch.setattr(
        launch_setting, "_save_remembered", MagicMock(side_effect=OSError("read-only home"))
    )
    async with TestClient(TestServer(app)) as client:
        # When: the person picks another value
        resp = await client.post(
            "/api/chat/slots/test/workflow-launch", json={"value": "large-tasks"}
        )
        body = await resp.json()

    # Then: the chat keeps it, as a chat with a live session does, and says what was not saved
    assert resp.status == 200
    assert body["not_saved"] is True and body["workflow_launch"]["value"] == "large-tasks"
    assert _own_pick(app) == "large-tasks"
    assert launch_setting.load_remembered() is None


@pytest.mark.asyncio
async def test_a_pick_reaches_the_session_a_background_start_registers_meanwhile(
    owner, live_reads, monkeypatch, workflows_on
):
    # Given: a chat with no session, whose background start registers one while the pick reads
    app = _app(None)
    started = _provider(ACP_BACKEND_KAS, [_option("when-asked")])

    async def _backend(slot: object) -> str:
        app["state"].sessions.get_provider = MagicMock(return_value=started)
        return ACP_BACKEND_KAS

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._configured_backend_for_slot", _backend)
    async with TestClient(TestServer(app)) as client:
        # When: the person picks a value
        resp = await client.post(
            "/api/chat/slots/test/workflow-launch", json={"value": "large-tasks"}
        )
        assert resp.status == 200

    # Then: the running session was set to it
    started._client.set_config_option.assert_awaited_once_with("workflowLaunch", "large-tasks")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("remembered", "own_pick", "shown"),
    [
        ("delegate-all", "", ""),  # its session keeps its own value, which only a load tells
        ("delegate-all", "large-tasks", "large-tasks"),
        (None, "", "when-asked"),  # nobody ever picked, so no session was set to another value
    ],
)
async def test_a_chat_whose_saved_session_is_not_loaded_never_shows_the_new_chat_value(
    owner, cold_kas_chat, remembered, own_pick, shown
):
    # Given: a chat from before a restart, and the value new chats start on
    if remembered:
        await _remember(remembered)
    app = _app(None)
    app["state"].sessions._session_map = _saved_sessions("dashboard:test")
    app["state"]._slots["test"].workflow_launch = own_pick

    # When: its choice is read before its session is loaded
    async with TestClient(TestServer(app)) as client:
        caps = await (await client.get("/api/chat/slots/test/selection-capabilities")).json()

    # Then: it shows its own pick, or that the value is not known, over the known values
    assert caps["workflow_launch"]["value"] == shown
    assert [entry["value"] for entry in caps["workflow_launch"]["options"]] == list(_NAMES)


@pytest.mark.asyncio
async def test_a_pick_whose_save_fails_never_undoes_a_later_pick(monkeypatch):
    # Given: new chats on when-asked, and a pick of large-tasks whose save is held
    await _remember("when-asked")
    real_save = launch_setting._save_remembered
    loop = asyncio.get_running_loop()
    first_saving = asyncio.Event()
    release_first = threading.Event()

    def _save(value: str) -> None:
        if value == "large-tasks":
            loop.call_soon_threadsafe(first_saving.set)
            release_first.wait(default_timeout())
            raise OSError("disk full")
        real_save(value)

    monkeypatch.setattr(launch_setting, "_save_remembered", _save)
    first = asyncio.ensure_future(_remember("large-tasks"))
    try:
        await await_until(first_saving, what="the first pick's save")

        # When: another chat picks delegate-all, and then the first save fails
        second_pick = _remember("delegate-all")
        second = asyncio.ensure_future(second_pick)
        # The second pick has run up to its first wait, or to its end.
        await async_wait_until(
            lambda: inspect.getcoroutinestate(second_pick) != inspect.CORO_CREATED
        )
        release_first.set()
        with pytest.raises(OSError):
            await await_until(first, what="the first pick")
        await await_until(second, what="the second pick")
    finally:
        release_first.set()

    # Then: every new chat starts on the later pick
    assert launch_setting.load_remembered() == "delegate-all"


@pytest.mark.asyncio
async def test_a_slow_live_pick_does_not_replace_a_later_pick_as_the_default(
    owner, live_reads, cold_kas_chat
):
    # Given: a live chat whose agent takes its time over the person's pick
    provider = _provider(ACP_BACKEND_KAS, [_option("when-asked")])
    write = provider._client.set_config_option.side_effect
    writing, answer = asyncio.Event(), asyncio.Event()

    async def _slow_write(config_id: str, value: str) -> None:
        writing.set()
        await answer.wait()
        await write(config_id, value)

    provider._client.set_config_option = AsyncMock(side_effect=_slow_write)
    app = _app(provider, other=None)
    async with TestClient(TestServer(app)) as client:
        slow = asyncio.ensure_future(
            client.post("/api/chat/slots/test/workflow-launch", json={"value": "large-tasks"})
        )
        try:
            await await_until(writing, what="the live write")

            # When: the person then picks another value in a new chat, and the write ends last
            resp = await client.post(
                "/api/chat/slots/other/workflow-launch", json={"value": "delegate-all"}
            )
            assert resp.status == 200
        finally:
            answer.set()
        first = await slow
        assert first.status == 200 and "not_saved" not in await first.json()

    # Then: each chat keeps its own, and new chats start on the later one
    assert _own_pick(app, "test") == "large-tasks"
    assert _own_pick(app, "other") == "delegate-all"
    assert launch_setting.load_remembered() == "delegate-all"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("session_key", "backend", "enabled"),
    [
        ("dashboard:chat-new", ACP_BACKEND_KAS, False),  # Kiro Workflows off
        ("dashboard:chat-new", ACP_BACKEND_KIRO, True),  # another harness
        ("cron:nightly", ACP_BACKEND_KAS, True),  # not a dashboard chat
    ],
)
async def test_a_new_chat_that_will_not_get_the_option_exposes_none(
    monkeypatch, session_key, backend, enabled
):
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: enabled)
    read = await launch_setting.capability(
        None, session_key, backend, own_pick="", sessions=_NO_SAVED_SESSIONS
    )
    assert read is None


@pytest.mark.asyncio
async def test_an_unusable_pick_file_reads_as_no_pick(workflows_on):
    path = launch_setting._pick_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    for content in ("not json", '{"value": "../../etc"}', '["delegate-all"]'):
        path.write_text(content, encoding="utf-8")
        assert launch_setting.load_remembered() is None


# ── A new session takes the pick before its first prompt ──


def _handle(value: str, *, offered: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        config_options=[_option(value)] if offered else [],
        set_config_option=AsyncMock(),
    )


def _chat_with_pick(value: str) -> None:
    """``dashboard:chat-a`` is an open chat whose own pick is *value*, as the gateway wires it."""
    state = _state("chat-a", "chat-new")
    state._slots["chat-a"].workflow_launch = value
    launch_setting.install_own_picks(own_pick_reader(state))


@pytest.mark.asyncio
async def test_a_new_session_takes_the_chats_own_pick_over_the_remembered_one():
    _chat_with_pick("large-tasks")
    await _remember("delegate-all")

    handle = _handle("when-asked")
    await launch_setting.apply_pick(handle, "dashboard:chat-a")
    handle.set_config_option.assert_awaited_once_with("workflowLaunch", "large-tasks")

    fresh = _handle("when-asked")
    await launch_setting.apply_pick(fresh, "dashboard:chat-new")
    fresh.set_config_option.assert_awaited_once_with("workflowLaunch", "delegate-all")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pick", "handle"),
    [
        (None, _handle("when-asked")),  # nobody picked: the agent's default stands
        ("large-tasks", _handle("large-tasks")),  # already on it
        ("delegate-all", _handle("when-asked", offered=False)),  # no option offered
        ("cautious", _handle("when-asked")),  # a value this session does not offer
    ],
)
async def test_a_new_session_is_sent_nothing_without_a_pick_it_can_take(monkeypatch, pick, handle):
    monkeypatch.setattr(launch_setting, "load_remembered", lambda: pick)
    await launch_setting.apply_pick(handle, "dashboard:chat-new")
    handle.set_config_option.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_restored_session_takes_only_the_chats_own_pick():
    """The person may have changed a chat's value while no session of it ran."""
    _chat_with_pick("large-tasks")
    await _remember("delegate-all")

    # A chat whose own pick is not the value its session was saved with
    changed = _handle("when-asked")
    await launch_setting.apply_pick(changed, "dashboard:chat-a", restored=True)
    changed.set_config_option.assert_awaited_once_with("workflowLaunch", "large-tasks")

    # A chat with none keeps its saved value: the remembered one is for new chats
    unchanged = _handle("when-asked")
    await launch_setting.apply_pick(unchanged, "dashboard:chat-new", restored=True)
    unchanged.set_config_option.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_gateway_start_gives_session_starts_the_chats_own_picks(monkeypatch):
    # Given: a gateway whose restored chat holds a pick, and none of its other hooks
    from kiro_crew.dashboard import background_tasks, kas_workflow_triggers
    from kiro_crew.dashboard.handlers import kas_workflows
    from kiro_crew.dashboard.server_runtime import workflow_startup
    from kiro_crew.kas_workflows import router

    monkeypatch.setattr(background_tasks, "read_interrupted", lambda: None)
    monkeypatch.setattr(background_tasks, "install", lambda _state: None)
    monkeypatch.setattr(kas_workflows, "observe_turn_starter", lambda _state: None)
    monkeypatch.setattr(kas_workflows, "start_kas_boot_recovery", lambda _state: None)
    monkeypatch.setattr(kas_workflow_triggers, "install_kas_workflow_triggers", lambda _state: None)
    monkeypatch.setattr(router, "install_turn_starter", lambda _starter: None)
    state = _state("chat-1")
    state.workflow_startup_stopping = False
    state._slots["chat-1"].workflow_launch = "delegate-all"
    handle = _handle("large-tasks")
    # When: the start installs the workflow hooks, then the chat's saved session is restored
    await workflow_startup._install_kas_workflow_hooks(state)
    await launch_setting.apply_pick(handle, "dashboard:chat-1", restored=True)
    # Then: the session runs the chat's pick
    handle.set_config_option.assert_awaited_once_with("workflowLaunch", "delegate-all")


@pytest.mark.asyncio
async def test_a_refused_pick_leaves_the_session_on_the_agents_value(monkeypatch):
    monkeypatch.setattr(launch_setting, "load_remembered", lambda: "delegate-all")
    handle = _handle("when-asked")
    handle.set_config_option = AsyncMock(side_effect=AcpError("Invalid params"))
    await launch_setting.apply_pick(handle, "dashboard:chat-new")  # does not raise
    handle.set_config_option.assert_awaited_once()


@pytest.fixture
def applied(monkeypatch):
    """Each pick a session start applies, as ``(session id, chat's session key, restored)``."""
    calls: list[tuple[str, str, bool]] = []

    async def _apply(handle, session_key: str, *, restored: bool = False) -> None:
        calls.append((handle.session_id, session_key, restored))

    monkeypatch.setattr(launch_setting, "apply_pick", _apply)
    return calls


@pytest.mark.asyncio
async def test_a_workflows_session_takes_the_pick_inside_its_start(monkeypatch, applied):
    # Each start awaits it before it hands the session on, so the first prompt waits.
    await _new_and_load(monkeypatch, starter=True)
    assert [(key, restored) for _sid, key, restored in applied] == [
        ("dashboard:chat-7", False),
        ("dashboard:chat-7", True),
    ]


@pytest.mark.asyncio
async def test_one_start_marks_a_refused_tools_notice_and_sends_the_pick(
    monkeypatch, tmp_path, workflows_on
):
    # Given: a chat with a pick, whose new session's start notice names a refused tool
    sid = "new-sid"
    await _remember("delegate-all")
    runtime, _, _ = _make_runtime()
    runtime._acp_backend = ACP_BACKEND_KAS
    runtime._harness.bundle_engine_version = "0.66.187-node22.23.4"
    runtime._workflow_sink = MagicMock()

    async def _agents(agent, **_kw):
        return SessionExtras(
            custom_agents=[{"id": agent, "prompt": "", "tools": ["*"]}],
            withheld_credentials_notice="a line",
            notice_names_refusal=True,
        )

    async def _send(method, params, timeout=None):
        if method == METHOD_SESSION_NEW:
            modes = {"currentModeId": "a", "availableModes": [{"id": "a"}]}
            return {"sessionId": sid, "modes": modes, "configOptions": [_option("when-asked")]}
        return {}

    picks: list[tuple[dict, bool]] = []

    async def _send_pick(method, params):
        assert method == METHOD_SET_CONFIG_OPTION
        picks.append((params, sid in runtime._unclaimed_new_sessions))
        answer = asyncio.get_running_loop().create_future()
        answer.set_result({"configOptions": [_option(params["value"])]})
        return answer

    monkeypatch.setattr(runtime, "_kas_custom_agents", _agents)
    monkeypatch.setattr(runtime, "_send_and_await", _send)
    monkeypatch.setattr(runtime, "send_request_for_answer", _send_pick)

    # When: the session starts
    handle = await runtime.create_session(
        cwd=str(tmp_path), agent="a", mcp_servers=[], session_key="dashboard:chat-7"
    )

    # Then: the handle carries the notice's mark, and the pick went out while the
    # session was still unclaimed
    assert handle.kas_notice_names_refusal is True
    pick = {"sessionId": sid, "configId": "workflowLaunch", "value": "delegate-all"}
    assert picks == [(pick, True)]
    assert sid not in runtime._unclaimed_new_sessions


@pytest.mark.asyncio
async def test_a_session_started_without_workflows_takes_no_pick(monkeypatch, applied):
    await _new_and_load(monkeypatch, starter=False)
    assert applied == []


@pytest.mark.asyncio
async def test_a_kiro_cli_start_takes_no_pick(monkeypatch, applied):
    # harness-parity H13: a kiro-cli start awaits nothing it did not await before.
    await _session_new(ACP_BACKEND_KIRO, monkeypatch)
    assert applied == []

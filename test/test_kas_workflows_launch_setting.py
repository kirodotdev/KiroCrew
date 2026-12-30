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

from kiro_crew.acp.client import AcpError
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
from kiro_crew.dashboard.handlers.chat_workflow_launch import api_chat_slot_workflow_launch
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


@pytest.fixture(autouse=True)
def _no_chat_picks(_floor_monkeypatch):
    """No chat starts out with a pick of its own; the remembered one is per test home."""
    _floor_monkeypatch.setattr(launch_setting, "_CHAT_PICKS", {})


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


def _app(provider: object) -> web.Application:
    slot = _ChatSlot("test")
    state = MagicMock(spec=DashboardState)
    state._slots = {slot.key: slot}
    state.sessions = MagicMock()
    state.sessions.get_provider = MagicMock(return_value=provider)
    state.sessions.try_acquire = AsyncMock(return_value=True)
    state.sessions.release = MagicMock()
    state.sessions._fold_key = MagicMock(side_effect=lambda key: key)
    app = web.Application()
    app["state"] = state
    app.router.add_get(
        "/api/chat/slots/{slot}/selection-capabilities", api_chat_slot_selection_capabilities
    )
    app.router.add_post("/api/chat/slots/{slot}/workflow-launch", api_chat_slot_workflow_launch)
    return app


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
    assert await launch_setting.pick_for("dashboard:test") is None


@pytest.mark.asyncio
async def test_a_live_pick_that_could_not_be_saved_says_so_beside_the_read_back(
    owner, live_reads, monkeypatch
):
    # Given: a chat whose earlier pick was kept, and a data home that takes no write now
    await launch_setting.record_pick("dashboard:test", "when-asked")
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
    # And: a later new session of this chat, and every new chat, still start on the earlier pick
    assert await launch_setting.pick_for("dashboard:test") == "when-asked"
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
    new_chat = await launch_setting.capability(None, "dashboard:chat-new", ACP_BACKEND_KAS)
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
async def test_an_app_tokens_pick_is_refused_and_written_to_the_audit_log(monkeypatch):
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard.handlers import workflows as workflow_handlers

    # Given: an installed app's token picking a value for a chat
    audited: list[tuple[str, str]] = []
    monkeypatch.setattr(
        workflow_handlers,
        "_audit_authorization",
        lambda _request, operation, outcome, **_kw: audited.append((operation, outcome)),
    )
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


# ── A chat with no session yet ──


@pytest.mark.asyncio
async def test_a_new_chat_offers_the_default_until_the_person_picks(workflows_on):
    read = await launch_setting.capability(None, "dashboard:chat-new", ACP_BACKEND_KAS)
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
    assert await launch_setting.pick_for("dashboard:test") == "large-tasks"
    assert launch_setting.load_remembered() == "large-tasks"
    other = await launch_setting.capability(None, "dashboard:chat-other", ACP_BACKEND_KAS)
    assert other is not None and other["value"] == "large-tasks"


@pytest.mark.asyncio
async def test_a_pick_in_one_new_chat_leaves_another_chats_own_pick(workflows_on):
    # Given: two new chats, each with a pick of its own
    await launch_setting.record_pick("dashboard:chat-a", "large-tasks")
    await launch_setting.record_pick("dashboard:chat-b", "delegate-all")

    # Then: each keeps its own, and a third starts on the last pick
    assert await launch_setting.pick_for("dashboard:chat-a") == "large-tasks"
    assert await launch_setting.pick_for("chat-a") == "large-tasks"
    assert await launch_setting.pick_for("dashboard:chat-b") == "delegate-all"
    third = await launch_setting.capability(None, "dashboard:chat-c", ACP_BACKEND_KAS)
    assert third is not None and third["value"] == "delegate-all"


@pytest.mark.asyncio
async def test_a_pick_that_could_not_be_saved_is_not_kept(monkeypatch, workflows_on):
    def _fail(_value: str) -> None:
        raise OSError("read-only home")

    monkeypatch.setattr(launch_setting, "_save_remembered", _fail)
    with pytest.raises(OSError):
        await launch_setting.record_pick("dashboard:chat-a", "large-tasks")
    assert await launch_setting.pick_for("dashboard:chat-a") is None


@pytest.mark.asyncio
async def test_a_pick_whose_save_fails_never_undoes_a_later_pick(monkeypatch, workflows_on):
    # Given: a chat on when-asked, and a pick of large-tasks whose save is held
    await launch_setting.record_pick("dashboard:chat-a", "when-asked")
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
    first = asyncio.ensure_future(launch_setting.record_pick("dashboard:chat-a", "large-tasks"))
    try:
        await await_until(first_saving, what="the first pick's save")

        # When: another tab picks delegate-all, and then the first save fails
        second_pick = launch_setting.record_pick("dashboard:chat-a", "delegate-all")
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

    # Then: the chat and every new chat start on the later pick
    assert await launch_setting.pick_for("dashboard:chat-a") == "delegate-all"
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
    assert await launch_setting.capability(None, session_key, backend) is None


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


@pytest.mark.asyncio
async def test_a_new_session_takes_the_chats_own_pick_over_the_remembered_one():
    await launch_setting.record_pick("dashboard:chat-b", "delegate-all")
    await launch_setting.record_pick("dashboard:chat-a", "large-tasks")
    await launch_setting.record_pick("dashboard:chat-b", "delegate-all")  # remembered last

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
async def test_a_refused_pick_leaves_the_session_on_the_agents_value(monkeypatch):
    monkeypatch.setattr(launch_setting, "load_remembered", lambda: "delegate-all")
    handle = _handle("when-asked")
    handle.set_config_option = AsyncMock(side_effect=AcpError("Invalid params"))
    await launch_setting.apply_pick(handle, "dashboard:chat-new")  # does not raise
    handle.set_config_option.assert_awaited_once()


@pytest.fixture
def applied(monkeypatch):
    """Each pick a session start applies, as ``(session id, chat's session key)``."""
    calls: list[tuple[str, str]] = []

    async def _apply(handle, session_key: str) -> None:
        calls.append((handle.session_id, session_key))

    monkeypatch.setattr(launch_setting, "apply_pick", _apply)
    return calls


@pytest.mark.asyncio
async def test_a_new_workflows_session_takes_the_pick_inside_its_start(monkeypatch, applied):
    # The start awaits it before it hands the session on, so the first prompt waits.
    await _new_and_load(monkeypatch, starter=True)
    assert applied == [("pinned-new-sid", "dashboard:chat-7")], "the load restores; it applies none"


@pytest.mark.asyncio
async def test_one_start_marks_a_refused_tools_notice_and_sends_the_pick(
    monkeypatch, tmp_path, workflows_on
):
    # Given: a chat with a pick, whose new session's start notice names a refused tool
    sid = "new-sid"
    await launch_setting.record_pick("dashboard:chat-7", "delegate-all")
    runtime, _, _ = _make_runtime()
    runtime._acp_backend = ACP_BACKEND_KAS
    runtime._workflow_sink = MagicMock()

    async def _agents(agent, **_kw):
        return SessionExtras(
            custom_agents=[{"id": agent, "prompt": "", "tools": []}],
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

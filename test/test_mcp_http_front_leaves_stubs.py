"""A chat that met a backend, or the daemon, still down does not run stubs for its life.

The first session that finds a person's backend down keeps its stub, which starts it; a
grant that comes meanwhile waits for that start, at most ``START_WAIT_SECS``. A session
left on stubs moves to the front once, before a later turn, when gatewayd says it would
serve them, the chat holds no live work, and no server that may hold state was called.
"""

from __future__ import annotations

import asyncio
import math
import os
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from acp_runtime_helpers import _feed, _make_runtime, _register, _start_reader, _stop_reader
from mcp_http_front_helpers import grant_frame, release, start_front
from test_kas_mcp_reinject_unchanged_set import _session

from kiro_crew.acp import front_upgrade_fabric as upgrade
from kiro_crew.acp import kas_mcp_session_scope
from kiro_crew.acp.client import AcpError
from kiro_crew.fabric_session_verdict import Tri
from kiro_crew.mcp_gateway import http_front, http_front_probes, http_session
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.testing.wait import async_wait_until, finished

TOKEN = "54" * 32
_NO_WAIT = 0.0


def _argv(server: str) -> list[str]:
    return ["--server", server, "--target-hash", "h", "--work-dir", "/w"]


def _frame(*servers: str, **more: Any) -> dict[str, Any]:
    return {
        **grant_frame(
            TOKEN, "stub-54", "dashboard:c1", servers={name: _argv(name) for name in servers}
        ),
        **more,
    }


@pytest_asyncio.fixture
async def up(monkeypatch):
    """A front whose person's backends are up once named in the yielded set."""
    monkeypatch.setattr(
        http_front, "_register_for", lambda name, *_a: {"server_name": name, "poolable": True}
    )
    monkeypatch.setattr(
        PoolKey, "from_register", lambda r: SimpleNamespace(stable_hash=lambda: r["server_name"])
    )
    monkeypatch.setattr(http_front, "_open_ahead", lambda _grant: None)
    running: set[str] = set()
    await start_front(None, backend_up=lambda r: r["server_name"] in running)
    http_front._STATE["retreated"] = lambda _r: False
    yield running
    await http_front.stop()
    release()


async def _served(frame: dict[str, Any]) -> list[str]:
    prepared = await http_front.prepare_per_chat(frame, os.getpid(), os.getpid())
    return http_front.apply_grant(frame, os.getpid(), os.getpid(), prepared)["served"]


@pytest.mark.asyncio
async def test_rf_row_54_a_grant_waits_for_a_backend_another_chat_is_starting(up, monkeypatch):
    looked: list[float] = []
    look_again = asyncio.Event()

    async def between_looks(secs: float) -> None:
        looked.append(secs)
        await look_again.wait()

    waits = SimpleNamespace(**{**vars(asyncio), "sleep": between_looks})
    monkeypatch.setattr(http_front_probes, "asyncio", waits)
    # The first chat's stub starts it: nothing to wait for.
    assert await finished(_served(_frame("third")), "the first grant") == []
    second = asyncio.ensure_future(_served(_frame("third", token="5" * 64)))
    third = asyncio.ensure_future(_served(_frame("third", token="4" * 64)))
    # Each has found the backend down and waits to look again.
    await async_wait_until(lambda: len(looked) == 2 or second.done() or third.done())
    assert not second.done() and not third.done()
    up.add("third")
    look_again.set()
    assert await finished(second, "the second grant") == ["third"]
    assert await finished(third, "the third grant") == ["third"]


@pytest.mark.asyncio
async def test_rf_row_54_a_backend_that_stays_down_is_waited_for_once(up, monkeypatch):
    monkeypatch.setattr(
        http_front_probes, "START_WAIT_SECS", _NO_WAIT
    )  # flake-ok: none or unbounded
    assert await _served(_frame("third")) == []
    assert await finished(_served(_frame("third", token="5" * 64)), "a bounded wait") == []
    monkeypatch.setattr(
        http_front_probes, "START_WAIT_SECS", math.inf
    )  # flake-ok: none or unbounded
    # Given up on: the next chats do not wait for it again.
    assert await finished(_served(_frame("third", token="4" * 64)), "no wait") == []


@pytest.mark.asyncio
async def test_rf_row_54_a_regrant_and_a_crew_server_wait_for_nothing(up, monkeypatch):
    monkeypatch.setattr(
        http_front_probes, "START_WAIT_SECS", math.inf
    )  # flake-ok: none or unbounded
    assert await _served(_frame("third")) == []
    assert await finished(_served(_frame("kirocrew-core", token="5" * 64)), "a crew grant")
    assert await finished(_served(_frame("third", regrant=True)), "a re-grant") == ["third"]


@pytest.mark.asyncio
async def test_rf_row_54_asking_what_is_ready_grants_nothing(up):
    up.add("third")
    frame = _frame("third", "slow", "kirocrew-core", ready=True)
    del frame["token"]
    prepared = await http_front.prepare_per_chat(frame, os.getpid(), os.getpid())
    answer = http_front.apply_grant(frame, os.getpid(), os.getpid(), prepared)
    assert answer == {"type": "http-ready", "ready": ["third", "kirocrew-core"]}
    assert http_front._GRANTS == {} and http_front_probes._STARTS == {}


@pytest.mark.asyncio
async def test_rf_row_54_another_server_under_a_crew_name_is_never_ready(up):
    """A grant leaves it on its stub though its backend is up: a move would change nothing."""

    async def attested(register: dict[str, Any]) -> bool:
        return register["server_name"] != "kirocrew-debug"

    http_front._STATE["attested"] = attested
    up.update({"kirocrew-debug", "third"})
    frame = _frame("kirocrew-debug", "third", "kirocrew-core")
    prepared = await http_front.prepare_per_chat(dict(frame, ready=True), os.getpid(), os.getpid())
    asked = dict(frame, ready=True)
    answer = http_front.apply_grant(asked, os.getpid(), os.getpid(), prepared)
    assert sorted(answer["ready"]) == await _served(frame) == ["kirocrew-core", "third"]


def _entries(*names: str) -> list[dict[str, Any]]:
    return [
        {"name": n, "command": "py", "args": ["-m", http_session.STUB_MODULE, *_argv(n)]}
        for n in names
    ]


@pytest.mark.asyncio
async def test_rf_row_54_a_start_notes_the_stubs_the_front_could_serve():
    """No daemon holds a listener for this socket, so every stub stays."""
    entries = _entries("third", "kirocrew-core")
    out = await http_session.serve_over_http("/none", os.getpid(), "dashboard:c1", "tok", entries)
    assert out == entries
    kept = http_session.kept_stubs("tok")
    assert kept is not None and sorted(kept.servers) == ["kirocrew-core", "third"]
    # A confined session's own servers never go on the front.
    await http_session.serve_over_http(
        "/none", os.getpid(), "dashboard:c2", "tok2", _entries("third"), confined=True
    )
    assert http_session.kept_stubs("tok2") is None
    http_session.revoke_http_session(
        SimpleNamespace(_http_grant_stub_tokens={"s": "tok"}, _mcp_gateway_socket=""), "s"
    )
    assert http_session.kept_stubs("tok") is None


def _on_stubs(token: str) -> SimpleNamespace:
    return SimpleNamespace(
        session_id="sid",
        stub_session_token=token,
        mcp_projection_fingerprint="sent",
        _last_stop_reason="",
    )


class _Provider:
    def __init__(self, key: str = "dashboard:c1") -> None:
        self._session_key = key
        self._handle = _on_stubs("tok")
        self._mcp_reinject_pending = False

    def mark_mcp_config_changed(self) -> None:
        self._mcp_reinject_pending = True


@pytest.fixture
def chat(monkeypatch):
    """A chat on one stub, and what gatewayd and the gateway answer about it."""
    http_session._KEPT_STUBS["tok"] = http_session.KeptStubs("/s", 4242, {"third": _argv("third")})
    says = SimpleNamespace(ready=["third"], busy=False, asked=0, provider=_Provider())

    async def ready(_kept: Any) -> list[str]:
        says.asked += 1
        return says.ready

    async def must_stay(_key: str) -> bool:
        return says.busy

    monkeypatch.setattr(http_session, "ready_on_front", ready)
    monkeypatch.setattr(upgrade, "_must_stay", must_stay)
    return says


async def _turn(says: Any, ends: str = "end_turn") -> bool:
    """One turn that *ends* so ("" for no answer); whether it sent the session's set again."""
    await upgrade.upgrade_at_turn(says.provider)
    says.provider._handle._last_stop_reason = ends
    marked, says.provider._mcp_reinject_pending = says.provider._mcp_reinject_pending, False
    return marked


@pytest.mark.asyncio
async def test_rf_row_54_a_chat_on_a_stub_moves_once_at_a_later_turn(chat):
    assert not await _turn(chat) and chat.asked == 0  # the start's own turn
    assert await _turn(chat)
    # A set that kept its stub again is not tried again.
    assert not await _turn(chat)


@pytest.mark.parametrize("ends", ["", "stale_recover"])
@pytest.mark.asyncio
async def test_a_message_sent_again_after_a_throttle_is_no_later_turn(chat, ends):
    """The person still waits for the first one's answer, so the resend moves nothing."""
    assert not await _turn(chat, ends)
    assert not await _turn(chat, ends) and not await _turn(chat)
    assert chat.asked == 0
    assert await _turn(chat)


@pytest.mark.parametrize("more, moves", [(0, True), (1, False)])
@pytest.mark.parametrize("where", ["declared", "stubs"])
@pytest.mark.asyncio
async def test_a_chat_with_many_servers_is_never_moved(chat, more, moves, where):
    """Each server the load connects again rebuilds the chat's tools while the person waits."""
    names = [f"s{n}" for n in range(upgrade.SERVERS_AT_A_TURN + more)]
    if where == "declared":
        chat.provider._handle._mcp_report = SimpleNamespace(declared=tuple(names))
    else:
        http_session._KEPT_STUBS["tok"].servers = {name: _argv(name) for name in names}
    await _turn(chat)
    assert await _turn(chat) is moves
    assert chat.asked == moves


@pytest.mark.asyncio
async def test_rf_row_54_live_work_or_a_backend_still_down_puts_the_move_off(chat):
    await _turn(chat)
    chat.busy = True
    assert not await _turn(chat)
    chat.busy, chat.ready = False, []
    assert not await _turn(chat)
    chat.ready = ["third"]
    assert await _turn(chat)


@pytest.mark.asyncio
async def test_rf_row_54_a_chat_with_no_stub_asks_nothing(chat):
    http_session._KEPT_STUBS.clear()
    assert not await _turn(chat) and not await _turn(chat)
    assert chat.asked == 0


def _call(session_id: str, server: str = "", *, method: str = "session/update", **more: Any) -> Any:
    kiro = {"toolOrigin": "default", **({"serverName": server} if server else {})}
    update = {"sessionUpdate": "tool_call", "toolCallId": "t1", "_meta": {"kiro": kiro}, **more}
    return {"method": method, "params": {"sessionId": session_id, "update": update}}


async def _read(
    *frames: dict[str, Any], children: dict[str, str] | None = None, sink: Any = None
) -> bool:
    """Whether the reader noted a call for session ``sid``, on stub token ``tok``, from *frames*."""
    runtime, stream, _proc = _make_runtime()
    runtime._http_grant_stub_tokens = {"sid": "tok"}
    runtime._announced_children.update(children or {})
    runtime._workflow_sink = sink
    queue = _register(runtime, "sid")["sid"]
    reader = await _start_reader(runtime)
    try:
        for frame in (*frames, {"method": "session/update", "params": {"sessionId": "sid"}}):
            _feed(stream, {"jsonrpc": "2.0", **frame})
        while "update" in (await finished(queue.get(), "the last frame")).params:
            pass
    finally:
        await _stop_reader(reader)
    kept = http_session.kept_stubs("tok")
    assert kept is not None
    return kept.called


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "frame, noted",
    [
        (_call("sid", "puppeteer"), True),
        (
            _call("sid", "npm:@playwright/mcp", sessionUpdate="tool_call_update"),
            True,
        ),
        (_call("sid", rawInput={"tool_id": "puppeteer::open", "arguments": {}}), True),
        (_call("sid", rawInput={"tool_id": "tool::puppeteer::open"}), True),
        (_call("sid", rawInput={"tool_id": "tool::kirocrew-core::wait"}), False),
        (_call("step", "puppeteer"), True),
        (_call("sid", "kirocrew-core"), False),
        (_call("sid", rawInput={"command": "ls"}), False),
        (_call("other", "puppeteer"), False),
        (_call("sid", "puppeteer", sessionUpdate="agent_message_chunk"), False),
    ],
    ids=[
        "named",
        "scoped update",
        "tool id",
        "long tool id",
        "crew tool id",
        "step",
        "crew",
        "built in",
        "other chat",
        "text",
    ],
)
@pytest.mark.asyncio
async def test_rf_row_54_the_reader_notes_a_call_that_may_leave_state(chat, frame, noted):
    assert await _read(frame, children={"step": "sid"}) is noted


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_a_workflow_steps_call_counts_for_its_chat_when_the_sink_takes_its_start(chat):
    start = {"sessionId": "step", "parentSessionId": "sid", "workflowId": "w", "nodeId": "n"}
    sink = SimpleNamespace(
        claims_notification=lambda method: method == "_kiro/workflow/node_start",
        watches_notification=lambda _method: False,
        on_notification=lambda *_a: None,
    )
    frames = ({"method": "_kiro/workflow/node_start", "params": start}, _call("step", "puppeteer"))
    assert await _read(*frames, sink=sink)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_chat_whose_live_step_is_no_longer_known_keeps_its_stubs(chat, monkeypatch):
    """What that step calls next is counted for no chat, so the page it opens has no other guard."""
    monkeypatch.setattr(upgrade, "_STEP_CHATS_MAX", 1)
    runtime = SimpleNamespace(_session_queues={"sid": None})
    http_session.note_http_session(
        runtime, "sid", "tok", SimpleNamespace(_session_key="dashboard:c1")
    )
    kept = http_session.kept_stubs("tok")
    assert kept is not None
    upgrade.note_step(runtime, {"sessionId": "first", "parentSessionId": "sid"})
    assert kept.called is False
    upgrade.note_step(runtime, {"sessionId": "second", "parentSessionId": "sid"})
    assert kept.called is True


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("shares", [True, False])
@pytest.mark.asyncio
async def test_a_sub_agents_call_counts_for_the_chat_whose_servers_it_uses(chat, shares):
    """Its page is open in the chat's own copy of the server, and outlives the child."""
    if shares:
        kas_mcp_session_scope.share_parent_scope("subagent:one", "dashboard:c1")
    runtime = SimpleNamespace(_announced_children={})
    http_session.note_http_session(
        runtime, "sid", "tok", SimpleNamespace(_session_key="dashboard:c1")
    )
    http_session.note_http_session(
        runtime, "child", "", SimpleNamespace(_session_key="subagent:one")
    )
    upgrade.note_call(runtime, "child", _call("child", "puppeteer")["params"])
    kept = http_session.kept_stubs("tok")
    assert kept is not None and kept.called is shares


@pytest.mark.asyncio
async def test_rf_row_54_with_the_fabric_off_the_reader_notes_nothing(chat, monkeypatch):
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    monkeypatch.setattr(upgrade, "note_call", pytest.fail)
    assert not await _read(_call("sid", "puppeteer"))


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_rf_row_54_a_chat_that_called_a_server_with_state_is_never_moved(chat):
    """The move's close would end the open page or login, and nobody asked for it."""
    await _turn(chat)
    await _read(_call("sid", "puppeteer"))
    assert not await _turn(chat) and not await _turn(chat)
    assert chat.asked == 0 and upgrade._MOVED == {}


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_rf_row_54_a_call_made_while_the_move_is_decided_keeps_the_chat(chat, monkeypatch):
    async def must_stay(_key: str) -> bool:
        http_session._KEPT_STUBS["tok"].called = "puppeteer"
        return False

    monkeypatch.setattr(upgrade, "_must_stay", must_stay)
    await _turn(chat)
    assert not await _turn(chat) and upgrade._MOVED == {}


@pytest.mark.parametrize("sent", [True, False])
@pytest.mark.asyncio
async def test_rf_row_54_a_move_that_sent_nothing_is_not_the_chats_one(chat, sent):
    """The composed set can equal the running one; the chat then keeps its one move."""
    await _turn(chat)
    assert await _turn(chat)
    if sent:  # the reload has a stub token of its own, and here a stub left again
        chat.provider._handle = _on_stubs("new")
        http_session._KEPT_STUBS["new"] = http_session.KeptStubs("/s", 4242, {"fourth": []})
        await _turn(chat)
    # The same answer is not tried again at every turn; another one is.
    assert not await _turn(chat)
    chat.ready = ["third", "fourth"]
    assert await _turn(chat) is not sent


@pytest.fixture
def running(chat, monkeypatch, runtime_fabric_on):
    """A chat on one stub on a real runtime, past its first turn; its composes run ``hook``."""
    provider, sent, _batch = _session(monkeypatch)
    provider._handle.stub_session_token = "tok"
    provider._handle.mcp_projection_fingerprint = "sent"
    provider._handle._last_stop_reason = "end_turn"
    now = SimpleNamespace(provider=provider, handle=provider._handle, sent=sent, tries=0, says=chat)

    async def compose(*_a: Any, **_kw: Any) -> Any:
        now.tries += 1
        return now.hook()

    def fails() -> None:
        raise OSError("the spec is unreadable")

    now.hook = fails
    monkeypatch.setattr(provider._runtime, "_kas_custom_agents", compose)
    return now


@pytest.mark.asyncio
async def test_rf_row_54_a_move_that_cannot_be_composed_refuses_no_turn(running):
    """No config changed, so the set the session runs is the right one: the turns run on it."""
    for _ in range(3):
        await running.provider.apply_pending_mcp_reinjection()
        assert running.sent == [] and running.provider._handle is running.handle
        assert running.provider._mcp_reinject_pending is False
    assert running.tries == 1  # the failure is not met again at every turn
    # A config change that cannot be composed is refused still, as on main, each time.
    for _ in range(2):
        running.provider.mark_mcp_config_changed()
        with pytest.raises(AcpError, match="could not be applied"):
            await running.provider.apply_pending_mcp_reinjection()
        assert running.provider._mcp_reinject_pending is True and running.sent == []


@pytest.mark.asyncio
async def test_rf_row_54_a_config_change_during_a_failed_move_is_owed(running):
    def changed_meanwhile() -> None:
        running.provider.mark_mcp_config_changed()
        raise OSError("the spec is unreadable")

    running.hook = changed_meanwhile
    await running.provider.apply_pending_mcp_reinjection()
    assert running.provider._mcp_reinject_pending is True
    with pytest.raises(AcpError, match="could not be applied"):
        await running.provider.apply_pending_mcp_reinjection()


@pytest.mark.parametrize("step", ["ready_on_front", "_engine_native", "_must_stay"])
@pytest.mark.asyncio
async def test_rf_row_54_a_config_change_while_the_move_is_decided_is_no_move(
    running, monkeypatch, step
):
    """It may have taken a server away, so its failed compose refuses the turn, as on main."""
    owner = http_session if step == "ready_on_front" else upgrade
    answer = {"ready_on_front": ["third"], "_engine_native": False, "_must_stay": False}[step]

    async def changed_meanwhile(*_a: Any) -> Any:
        running.provider.mark_mcp_config_changed()
        return answer

    monkeypatch.setattr(owner, step, changed_meanwhile)
    for tries in (1, 2, 3):
        with pytest.raises(AcpError, match="could not be applied"):
            await running.provider.apply_pending_mcp_reinjection()
        assert running.provider._mcp_reinject_pending is True and running.tries == tries
    kept = http_session.kept_stubs("tok")
    assert running.sent == [] and upgrade._MOVED == {}
    assert not kept.moving and not kept.tried


@pytest.mark.asyncio
async def test_rf_row_54_a_change_while_the_move_is_decided_outlives_a_cancel(running, monkeypatch):
    async def must_stay(_key: str) -> bool:
        running.provider.mark_mcp_config_changed()
        return False

    def stopped() -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(upgrade, "_must_stay", must_stay)
    running.hook = stopped
    with pytest.raises(asyncio.CancelledError):
        await running.provider.apply_pending_mcp_reinjection()
    assert running.provider._mcp_reinject_pending is True and running.sent == []


@pytest.mark.asyncio
async def test_rf_row_54_a_cancelled_move_is_tried_at_the_next_turn(running):
    def stopped() -> None:
        raise asyncio.CancelledError

    running.hook = stopped
    for tries in (1, 2):
        with pytest.raises(asyncio.CancelledError):
            await running.provider.apply_pending_mcp_reinjection()
        assert running.tries == tries and running.sent == []
        assert running.provider._mcp_reinject_pending is False


@pytest.mark.parametrize(
    ("native", "full"),
    [(Tri.YES, False), (Tri.UNKNOWN, False), (OSError("unreadable"), False), (Tri.NO, True)],
)
@pytest.mark.asyncio
async def test_rf_row_54_a_chat_the_resend_would_take_off_its_engine_is_not_moved(
    running, monkeypatch, native, full
):
    def read(*_a: Any) -> Tri:
        if isinstance(native, Exception):
            raise native
        return native

    async def lacks_a_web_place(*_a: Any) -> bool:
        return full

    running.provider._shared_runtime = True
    monkeypatch.setattr(upgrade, "read_engine_native", read)
    monkeypatch.setattr(upgrade, "lacks_a_web_place", lacks_a_web_place)
    await running.provider.apply_pending_mcp_reinjection()
    assert running.tries == 0 and running.sent == [] and upgrade._MOVED == {}


@pytest.mark.asyncio
async def test_rf_row_54_a_session_with_no_recorded_set_is_not_moved(running):
    """Main closes such a session before it composes: a failure would then cost it."""
    running.handle.mcp_projection_fingerprint = ""
    await running.provider.apply_pending_mcp_reinjection()
    assert running.tries == 0 and running.sent == []

"""A brokered ``spawn_sub_agents`` reply plays no second turn once its parent turn lands.

Behind the MCP broker (``kirocrew-core`` stubbed through ``mcp_gateway.stub_servers``)
the tool's backend is pooled: its write lands in the broker, not kiro-cli's pipe. It
then sends a *relayed* mark (``relayed_ids`` and the digest of the text written), held
under the spawning attempt like a written one, for a parent on kiro-cli. That
attempt's landing confirms the mark only when kiro-cli reported, in the parent's own
ACP session, a completed call with the same text (``kiro_crew.spawn_call_receipts``).
The reply names each child by its run id, so two calls never share a digest. A stub's error frame for a relay it lost is
not the reply, and a broker spill changes it, so a turn that lands on either still
gets every completion: a duplicate, never a loss.

The end-to-end cases drive the real tool through the real stdio loop as a pooled
backend, hand its mark body to the real ``mark-collected`` route, feed kiro-cli's
captured MCP frames (``test/fixtures/acp_frames/kiro/spec-servers-off-wire-live.jsonl``,
identity and text replaced) through a real ``AcpSessionHandle`` on a kiro runtime,
and count the completion turns the real channel, cron and tab routes inject. No
broker, stub, model or kiro-cli runs: the gateway HTTP the tool calls, the children's
runs and the injection step are fakes, as in ``test_spawn_sub_agents_duplicate_never_loss``.

New names are imported inside the tests, so with the change reverted a test fails at
its call rather than at collection.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from handlers_messaging_coverage_helpers import _payload, _Req, _state
from mcp_shared_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _framing_undetected,
    _LoopHarness,
    _tools_call,
)
from test_spawn_sub_agents_duplicate_never_loss import (
    CHANNEL_PARENTS,
    MARK,
    _channel_gateway,
    _channel_route,
    _drive_cron_turn,
    _new_sessions,
    _poll_done,
    _returned_child,
    _run_as_far_as_it_goes,
)
from test_spawn_sub_agents_settle_at_release import (  # noqa: F401 -- `done` is a fixture
    _DASHBOARD_TAB,
    _SLACK_TAB,
    _drive_tab_parent,
    done,
)

import kiro_crew.mcp_shared as mcp_shared
from kiro_crew import install_liveness, mcp_core
from kiro_crew.acp._dispatch_parts.session_update_parser import parse_session_update
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.acp_backends import ACP_BACKEND_KIRO, ACP_BACKENDS_KNOWN
from kiro_crew.testing.wait import wait_until

CHANNEL = CHANNEL_PARENTS[0]

#: The parent's ACP session on its kiro-cli runtime.
SCOPE = "kiro-session-1"

#: kiro-cli's ACP ``toolCallId`` for the call. kiro-cli 3.8.1 sends the MCP request's
#: ``_meta.progressToken`` as a request-scoped token unrelated to it (``1`` in the
#: observed call).
TOOL_CALL = "toolu_bdrk_spawn_1"

_CAPTURE = Path(__file__).parent / "fixtures/acp_frames/kiro/spec-servers-off-wire-live.jsonl"


# ── the backend: real tool, real stdio loop ──────────────────────────────────


class _Backend:
    """The gateway the tool calls: children done at once; every body recorded whole."""

    def __init__(self, ids: list[str], result_of: Any = None) -> None:
        self.ids = ids
        self._spawned = iter(ids)
        self._result_of = result_of or (lambda aid: f"{aid} finished")
        self.marks: list[dict[str, Any]] = []
        self.frames: list[tuple[Any, Any]] = []

    def post(self, path: str, body: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        if path == "/api/spawn":
            return {"id": next(self._spawned)}
        if path == MARK:
            self.marks.append(dict(body))
        return {}

    def get(self, path: str, **_kw: Any) -> dict[str, Any]:
        aid = path.rsplit("/", 1)[1]
        # The agent's name, as the gateway reports it: every child runs ``default``.
        return {"done": True, "agent": "default", "result": self._result_of(aid)}

    def respond(self, written: bool = True) -> Any:
        def respond(req_id: Any, result: Any, error: dict | None = None) -> bool:
            self.frames.append((req_id, result))
            return written

        return respond

    def reply(self) -> dict[str, Any]:
        ((_req_id, result),) = [f for f in self.frames if f[0] == 1]
        return result

    def reply_text(self) -> str:
        return self.reply()["content"][0]["text"]


def _run_tool(
    monkeypatch: pytest.MonkeyPatch,
    ids: list[str],
    parent: str,
    *,
    pooled: bool,
    written: bool = True,
    result_of: Any = None,
    offload: bool = False,
) -> _Backend:
    """One ``spawn_sub_agents`` call of ``len(ids)`` members through the real loop,
    with a ``progressToken`` like the one kiro-cli 3.8.1 sent on the observed call.

    *offload* runs it as a shared Crew backend does (``offload_calls``)."""
    if pooled:
        monkeypatch.setenv(
            install_liveness.POOLED_BACKEND_ENV, install_liveness.POOLED_BACKEND_VALUE
        )
    else:
        monkeypatch.delenv(install_liveness.POOLED_BACKEND_ENV, raising=False)
    backend = _Backend(ids, result_of)
    loop_kwargs = {"offload_calls": True} if offload else None
    harness_ = _LoopHarness(monkeypatch, mcp_core._call_tool_deferrable, loop_kwargs)
    monkeypatch.setattr(mcp_shared, "respond", backend.respond(written))
    call = _tools_call(1, "spawn_sub_agents")
    call["params"]["arguments"] = {"agents": [{"prompt": f"t{i}"} for i in range(len(ids))]}
    call["params"]["_meta"] = {"progressToken": "1"}
    with (
        patch.object(mcp_core, "_post", side_effect=backend.post),
        patch.object(mcp_core, "_get", side_effect=backend.get),
        patch.object(mcp_core, "sel"),
        patch.dict("os.environ", {"KIROCREW_SESSION_KEY": parent}),
    ):
        try:
            harness_.send(call)
            wait_until(lambda: any(f[0] == 1 for f in backend.frames))
            # One dispatch thread answers both in order: once the ping is answered,
            # the call's answer and the hook after it are done.
            harness_.send({"jsonrpc": "2.0", "id": 2, "method": "ping"})
            wait_until(lambda: any(f[0] == 2 for f in backend.frames))
        finally:
            harness_.close()
    monkeypatch.delenv(install_liveness.POOLED_BACKEND_ENV, raising=False)
    return backend


def _children(n: int, first: int = 0) -> list[str]:
    return [f"child-{i}" for i in range(first, first + n)]


@pytest.mark.parametrize("pooled", [True, False], ids=["pooled", "direct"])
def test_a_pooled_reply_is_the_direct_one_and_marked_relayed_with_its_digest(
    monkeypatch: pytest.MonkeyPatch, pooled: bool
) -> None:
    backend = _run_tool(monkeypatch, ["a1", "a2"], CHANNEL, pooled=pooled)
    direct = _run_tool(monkeypatch, ["a1", "a2"], CHANNEL, pooled=False)

    assert backend.reply_text() == direct.reply_text(), "the pooled reply differs"
    records = [json.loads(block) for block in backend.reply_text().split("\n\n")]
    assert [r.get("id") for r in records if r.get("status") == "completed"] == ["a1", "a2"]
    if pooled:
        from kiro_crew.spawn_call_receipts import reply_digest

        assert backend.marks == [
            {
                "parent_session": CHANNEL,
                "relayed_ids": ["a1", "a2"],
                "digest": reply_digest(backend.reply_text()),
            }
        ]
    else:
        assert backend.marks == [{"parent_session": CHANNEL, "ids": ["a1", "a2"], "written": True}]


@pytest.mark.parametrize("relayed", [True, False], ids=["relayed", "written"])
def test_a_relayed_mark_is_posted_once_when_the_post_fails(relayed: bool) -> None:
    """A relayed mark is sent from the dispatch thread that answers every session of
    the backend, so a failed POST is not retried; a written mark is retried once."""
    from kiro_crew.subagent_read_collected import MARK_TIMEOUTS, post_mark_collected

    with patch.object(mcp_core, "_post", side_effect=OSError("refused")) as post:
        post_mark_collected(
            ["a1"], CHANNEL, tool="spawn_sub_agents", relayed="reply" if relayed else None
        )

    assert post.call_count == (1 if relayed else len(MARK_TIMEOUTS))
    assert len(MARK_TIMEOUTS) > 1


def test_a_pooled_reply_marks_nothing_without_a_whole_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = _run_tool(monkeypatch, ["a1", "a2"], CHANNEL, pooled=True, written=False)

    assert backend.marks == []


def test_two_calls_whose_children_return_the_same_text_have_different_digests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each record names its child, so equal results never make two replies equal."""
    same = lambda aid: "ALPHA"  # noqa: E731 - every child answers the same
    first = _run_tool(monkeypatch, ["a1"], CHANNEL, pooled=True, result_of=same)
    second = _run_tool(monkeypatch, ["b1"], CHANNEL, pooled=True, result_of=same)

    assert first.marks[0]["digest"] != second.marks[0]["digest"]


def test_a_pooled_member_past_the_response_cut_is_left_for_its_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.validation import MAX_RESPONSE_LEN

    size = MAX_RESPONSE_LEN // 3 + 100
    backend = _run_tool(
        monkeypatch, _children(3), CHANNEL, pooled=True, result_of=lambda aid: "y" * size
    )

    (body,) = backend.marks
    assert body["relayed_ids"] == _children(2)


# ── the report: a real session handle on a kiro runtime ──────────────────────


def _captured_mcp_frames() -> tuple[dict[str, Any], dict[str, Any]]:
    """kiro-cli's own ``tool_call`` and terminal ``tool_call_update`` for one MCP call."""
    updates = [
        json.loads(line)["params"]["update"]
        for line in _CAPTURE.read_text(encoding="utf-8").splitlines()
        if '"probe-toolcall-1"' in line
    ]
    (call,) = [u for u in updates if u["sessionUpdate"] == "tool_call"]
    (completed,) = [u for u in updates if u.get("status") == "completed"]
    return call, completed


def _kiro_cli_frames(
    text: str,
    *,
    server: str = "kirocrew-core",
    tool: str = "spawn_sub_agents",
    status: str = "completed",
    call: str = TOOL_CALL,
    display: str | None = None,
) -> list[dict[str, Any]]:
    """The captured frames for this call: its identity on the call frame alone, its
    MCP result as ``rawOutput.items[].Json.content[].text``. *display* adds a
    top-level ``content`` block, which a frame may carry beside the result."""
    captured_call, captured_done = _captured_mcp_frames()
    call_frame, done_frame = copy.deepcopy(captured_call), copy.deepcopy(captured_done)
    call_frame["toolCallId"] = done_frame["toolCallId"] = call
    call_frame["_meta"]["kiro"] = {"toolName": tool, "mcpServerName": server}
    done_frame["status"] = status
    done_frame["rawOutput"]["items"][0]["Json"]["content"][0]["text"] = text
    if display is not None:
        done_frame["content"] = [{"type": "content", "content": {"type": "text", "text": display}}]
    return [call_frame, done_frame]


def _kiro_cli_handle(scope: str = SCOPE) -> AcpSessionHandle:
    runtime = MagicMock()
    runtime.acp_backend = ACP_BACKEND_KIRO
    runtime.pid = None
    runtime.is_alive = MagicMock(return_value=True)
    runtime.send_notification = AsyncMock()
    runtime.supports_image_prompt = False
    return AcpSessionHandle(scope, asyncio.Queue(), runtime)


def _report(
    *frames: dict[str, Any], session: str = SCOPE, ownerless: bool = False, scope: str = SCOPE
) -> None:
    """kiro-cli's frames, as the parent's own handle reads them off the runtime."""
    handle = _kiro_cli_handle(scope)
    for update in frames:
        handle._handle_update(
            JsonRpcMessage(
                method="session/update",
                params={"sessionId": session, "update": update},
                fanout_no_owner=ownerless,
            )
        )


_REPLY = json.dumps({"agent": "a1", "id": "a1", "status": "completed", "text": "done"})
_ERROR = "MCP error -32603: the relay was lost"


def _key(text: str = _REPLY, session: str = SCOPE) -> tuple[str, str]:
    from kiro_crew import spawn_call_receipts

    return (session, spawn_call_receipts.reply_digest(text))


def _taken(text: str = _REPLY) -> set[tuple[str, str]]:
    from kiro_crew import spawn_call_receipts

    return spawn_call_receipts.take([_key(text)])


def _noted() -> set[tuple[str, str]]:
    """Every reply noted, under any session."""
    from kiro_crew import spawn_call_receipts

    return set(spawn_call_receipts._receipts)


@pytest.mark.parametrize(
    ("frames", "noted"),
    [
        (_kiro_cli_frames(_REPLY), True),
        (_kiro_cli_frames(_REPLY, tool="kirocrew-core___spawn_sub_agents"), True),
        (_kiro_cli_frames(_REPLY, tool="mcp__kirocrew-core__spawn_sub_agents"), True),
        (_kiro_cli_frames(_REPLY, display=_ERROR), True),
        (_kiro_cli_frames(_REPLY, server="probe"), False),
        (_kiro_cli_frames(_REPLY, tool="spawn_status"), False),
        (_kiro_cli_frames(_REPLY, tool="my_app__spawn_sub_agents"), False),
        (_kiro_cli_frames(_ERROR, display=_REPLY), None),
        (_kiro_cli_frames(_REPLY, status="failed"), False),
        (_kiro_cli_frames(_REPLY)[1:], False),
    ],
    ids=[
        "core-spawn-completed",
        "server-qualified-name",
        "mcp-qualified-name",
        "display-text-differs",
        "other-server",
        "other-core-tool",
        "app-tool-ending-in-the-name",
        "error-result-under-matching-display",
        "failed",
        "no-call-frame",
    ],
)
def test_the_handle_reports_only_a_core_spawn_calls_completed_mcp_result(
    frames: list[dict[str, Any]], noted: bool | None
) -> None:
    _report(*frames)

    if noted is None:
        # The error text is what kiro-cli received, so that is what is noted.
        assert _noted() == {_key(_ERROR)}
    else:
        assert _noted() == ({_key()} if noted else set())


@pytest.mark.parametrize(
    "route", ["child-frame", "sessionless-lone-session", "sessionless-fanned-out"]
)
def test_a_frame_that_does_not_name_the_session_reports_nothing(route: str) -> None:
    """A lone session also gets a co-tenant's sessionless frame, unmarked."""
    if route == "child-frame":
        _report(*_kiro_cli_frames(_REPLY), session="kiro-child-9")
    else:
        _report(*_kiro_cli_frames(_REPLY), session="", ownerless=route.endswith("fanned-out"))

    assert _noted() == set()


def test_another_harness_reports_nothing() -> None:
    server_names: dict[str, str] = {}
    tool_names: dict[str, str] = {}
    for update in _kiro_cli_frames(_REPLY):
        parse_session_update(
            update,
            tool_input_cache={},
            mcp_server_name_cache=server_names,
            tool_name_cache=tool_names,
            cache_scope=SCOPE,
            harness_backend="codex",
            spawn_receipts=True,
        )

    assert _noted() == set()


@pytest.mark.parametrize(
    ("statuses", "confirms"),
    [
        (["completed", "completed"], True),
        (["completed", "failed"], False),
        (["failed", "completed"], False),
    ],
    ids=["same-success-twice", "success-then-failure", "failure-then-success"],
)
def test_a_call_whose_reports_disagree_confirms_nothing(
    statuses: list[str], confirms: bool
) -> None:
    call_frame, _ = _kiro_cli_frames(_REPLY)
    _report(call_frame, *(_kiro_cli_frames(_REPLY, status=s)[1] for s in statuses))

    assert _taken() == ({_key()} if confirms else set())


def test_a_call_that_reports_two_texts_confirms_neither() -> None:
    other = json.dumps({"agent": "a1", "id": "a1", "status": "completed", "text": "else"})
    call_frame, _ = _kiro_cli_frames(_REPLY)
    _report(call_frame, _kiro_cli_frames(_REPLY)[1], _kiro_cli_frames(other)[1])

    assert _noted() == set()


def test_the_report_is_the_whole_mcp_result_past_the_display_cut() -> None:
    reply = json.dumps({"agent": "a1", "id": "a1", "text": "x" * 9000})
    _report(*_kiro_cli_frames(reply))

    assert _taken(reply) == {_key(reply)}


def test_reports_are_bounded_and_each_is_taken_once() -> None:
    from kiro_crew import spawn_call_receipts

    assert spawn_call_receipts.RECEIPTS_CAP == 1024
    texts = [f"reply {i}" for i in range(spawn_call_receipts.RECEIPTS_CAP + 1)]
    for i, text in enumerate(texts):
        spawn_call_receipts.note_terminal("s", f"c{i}", text)
    keys = [_key(text, "s") for text in texts]

    assert spawn_call_receipts.take([keys[0]]) == set(), "the oldest was kept past the cap"
    assert spawn_call_receipts.take([keys[1], keys[-1]]) == {keys[1], keys[-1]}
    assert spawn_call_receipts.take([keys[1]]) == set(), "a report was taken twice"


def _drop_reports(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The drop reports the receipt store logged, without its prefix."""
    prefix = "spawn_sub_agents receipts: "
    return [
        record.getMessage().removeprefix(prefix)
        for record in caplog.records
        if record.name == "kiro_crew.spawn_call_receipts" and record.getMessage().startswith(prefix)
    ]


def test_dropped_reports_are_counted_and_said_once_by_the_release_that_misses_one(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from kiro_crew import spawn_call_receipts

    texts = [f"reply {i}" for i in range(spawn_call_receipts.RECEIPTS_CAP + 2)]
    for i, text in enumerate(texts):
        spawn_call_receipts.note_terminal("s", f"c{i}", text)
    with caplog.at_level("WARNING", logger="kiro_crew.spawn_call_receipts"):
        assert spawn_call_receipts.take([_key(texts[-1], "s")]) == {_key(texts[-1], "s")}
        assert _drop_reports(caplog) == [], "a release that missed nothing reported a drop"
        assert spawn_call_receipts.take([_key(texts[0], "s")]) == set()
        assert spawn_call_receipts.take([_key(texts[1], "s")]) == set()

    assert _drop_reports(caplog) == [
        "2 report(s) and 2 call record(s) dropped at the 1024 cap since the last such "
        "report; 1 reply(ies) this release asked about had no report, so their children's "
        "completions are delivered"
    ]


def test_call_records_past_the_cap_do_not_report_a_reply_drop(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Every reply was taken; only old call records fell off. A later miss is not
    the cap's, so nothing is said about drops."""
    from kiro_crew import spawn_call_receipts

    for i in range(spawn_call_receipts.RECEIPTS_CAP + 1):
        spawn_call_receipts.note_terminal("s", f"c{i}", f"reply {i}")
        spawn_call_receipts.take([_key(f"reply {i}", "s")])
    with caplog.at_level("WARNING", logger="kiro_crew.spawn_call_receipts"):
        assert spawn_call_receipts.take([_key("never noted", "s")]) == set()

    assert _drop_reports(caplog) == []


@pytest.mark.parametrize(
    ("session", "call"), [("", "c"), ("s" * 129, "c"), ("s", ""), ("s", "c" * 129)]
)
def test_no_reply_is_noted_under_an_id_out_of_bounds(session: str, call: str) -> None:
    from kiro_crew import spawn_call_receipts

    spawn_call_receipts.note_terminal(session, call, _REPLY)

    assert _noted() == set()


def test_the_kiro_cli_provider_names_the_session_its_handle_reports_under() -> None:
    """The route reads the parent's real provider, wrapped or bare (a task run's or a
    sub-agent's session); the report is keyed by its handle."""
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.agent_sdk.capabilities import capabilities_of
    from kiro_crew.providers.acp import AcpProvider

    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=ACP_BACKEND_KIRO)
    handle = _kiro_cli_handle()
    provider._client = AcpSessionProvider(handle, handle._runtime)  # type: ignore[assignment]

    assert capabilities_of(provider).reports_spawn_call_receipts is True
    assert provider.session_id == handle._session_id == SCOPE
    bare = provider._client
    assert capabilities_of(bare).reports_spawn_call_receipts is True
    assert bare.session_id == SCOPE
    assert capabilities_of(None).reports_spawn_call_receipts is False


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_only_kiro_cli_reports_spawn_call_receipts(backend: str) -> None:
    from kiro_crew.agent_sdk.capabilities import UNKNOWN_BACKEND_CAPABILITIES, capabilities_for

    assert capabilities_for(backend).reports_spawn_call_receipts is (backend == ACP_BACKEND_KIRO)
    assert UNKNOWN_BACKEND_CAPABILITIES.reports_spawn_call_receipts is False


# ── the gateway: the real route, the real ledger, the real channel route ─────


def _on_kiro_cli(sessions: Any, key: str) -> None:
    """The parent's provider carries kiro-cli's capabilities record: only such a
    session reports the call, so only it holds a relayed mark, scoped to its ACP
    session."""
    from kiro_crew.agent_sdk.capabilities import capabilities_for

    provider = sessions.get_provider(key)
    provider.capabilities = capabilities_for(ACP_BACKEND_KIRO)
    provider.session_id = SCOPE


def _on_another_harness(sessions: Any, key: str) -> None:
    """The parent's provider is another harness with a real session id: only its
    capabilities record refuses the relayed mark."""
    from kiro_crew.agent_sdk.capabilities import capabilities_for

    provider = sessions.get_provider(key)
    provider.capabilities = capabilities_for("codex")
    provider.session_id = SCOPE


async def _post_marks(
    state: Any, bodies: list[dict[str, Any]], status: int = 200, code: str = ""
) -> None:
    from kiro_crew.dashboard.handlers import messaging

    for body in bodies:
        response = await messaging.api_spawn_mark_collected(_Req(state, body))
        assert response.status == status, _payload(response)
        if code:
            assert _payload(response)["code"] == code


async def _channel_parent(
    backends: list[_Backend],
    *,
    reports: list[list[dict[str, Any]]],
    lands: bool = True,
    reports_first: bool = False,
    marks_after_release: bool = False,
    status: int = 200,
    code: str = "",
    kiro: bool = True,
) -> dict[str, Any]:
    """The parent turn holds the session; its tool reads each child done, each reply's
    mark reaches the route and kiro-cli's handle reads *reports* (in either order),
    each child's completion takes the channel route, and the turn ends."""
    sessions = _new_sessions()
    ids = [aid for backend in backends for aid in backend.ids]
    marks = [mark for backend in backends for mark in backend.marks]
    infos = [_returned_child(aid, CHANNEL) for aid in ids]
    gateway = _channel_gateway(sessions, *infos)
    await sessions.get_or_create(CHANNEL)
    if kiro:
        _on_kiro_cli(sessions, CHANNEL)
    else:
        _on_another_harness(sessions, CHANNEL)
    _poll_done(sessions, gateway.subagent_mgr, CHANNEL, *ids)
    state = _state(subagents=gateway.subagent_mgr, sessions=sessions)
    state.get_slot.return_value = None
    if reports_first:
        for frames in reports:
            _report(*frames)
    if not marks_after_release:
        await _post_marks(state, marks, status, code)
    held = [info.id for info in infos if getattr(info, "_inline_state", "") == "pending"]
    routes = [_channel_route(gateway, info, CHANNEL) for info in infos]
    for route in routes:
        await _run_as_far_as_it_goes(route)
    if not reports_first:
        for frames in reports:
            _report(*frames)
    if lands:
        sessions.note_turn_landed(CHANNEL)
    sessions.release(CHANNEL)
    if marks_after_release:
        await _post_marks(state, marks, status, code)
        held = [info.id for info in infos if getattr(info, "_inline_state", "") == "pending"]
    await asyncio.wait_for(asyncio.gather(*routes, *getattr(gateway, "_inline_tasks", ())), 30)
    injected = [call.args[0].id for call in gateway._inject_with_retry.await_args_list]
    return {
        "held": held,
        "injected": sorted(injected),
        "delivered": sum(1 for info in infos if info._report_delivered),
    }


def _reply_report(backend: _Backend, call: str = TOOL_CALL) -> list[dict[str, Any]]:
    return _kiro_cli_frames(backend.reply_text(), call=call)


@pytest.mark.asyncio
@pytest.mark.parametrize("n", [2, 4])
@pytest.mark.parametrize("reports_first", [False, True], ids=["mark-first", "report-first"])
async def test_a_brokered_reply_whose_turn_lands_plays_no_completion_turn(
    monkeypatch: pytest.MonkeyPatch, n: int, reports_first: bool
) -> None:
    """The issue: each child the call already returned came back as one more parent
    turn. Its turn landed with kiro-cli reporting the reply, so none does."""
    backend = await asyncio.to_thread(_run_tool, monkeypatch, _children(n), CHANNEL, pooled=True)

    seen = await _channel_parent(
        [backend], reports=[_reply_report(backend)], reports_first=reports_first
    )

    assert seen == {"held": _children(n), "injected": [], "delivered": n}


@pytest.mark.asyncio
async def test_a_direct_reply_whose_turn_lands_plays_no_completion_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The unbrokered baseline, unchanged: a written mark needs no report."""
    backend = await asyncio.to_thread(_run_tool, monkeypatch, _children(4), CHANNEL, pooled=False)

    seen = await _channel_parent([backend], reports=[])

    assert seen == {"held": _children(4), "injected": [], "delivered": 4}


@pytest.mark.asyncio
async def test_a_parent_on_another_harness_holds_no_relayed_mark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It could never report the call, so the completions are delivered as on main,
    not parked until the turn ends."""
    backend = await asyncio.to_thread(_run_tool, monkeypatch, _children(2), CHANNEL, pooled=True)

    seen = await _channel_parent([backend], reports=[_reply_report(backend)], kiro=False)

    assert seen == {"held": [], "injected": _children(2), "delivered": 2}


@pytest.mark.asyncio
@pytest.mark.parametrize("report", ["stub-error-frame", "failed", "other-session", "other-reply"])
async def test_a_turn_that_lands_without_this_calls_reply_gets_every_completion(
    monkeypatch: pytest.MonkeyPatch, report: str
) -> None:
    """The relay lost the reply and the stub answered the call with an error frame,
    so the model went on and the turn landed; or kiro-cli failed the call; or the
    reply showed up under another session; or the session reported another call's
    reply. Nothing is confirmed."""
    backend = await asyncio.to_thread(_run_tool, monkeypatch, _children(4), CHANNEL, pooled=True)
    if report == "other-session":
        _report(*_reply_report(backend), session="kiro-session-2", scope="kiro-session-2")
    frames = {
        "stub-error-frame": [_kiro_cli_frames(_ERROR)],
        "failed": [_kiro_cli_frames(backend.reply_text(), status="failed")],
        "other-session": [],
        "other-reply": [_kiro_cli_frames(_REPLY, call="toolu_bdrk_other")],
    }[report]

    seen = await _channel_parent([backend], reports=frames)

    assert seen == {"held": _children(4), "injected": _children(4), "delivered": 4}


@pytest.mark.asyncio
async def test_a_reply_the_broker_spilled_gets_every_completion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Past the spill threshold the broker forwards a prefix and a file path, so the
    children past the prefix never reached the turn inline. kiro-cli reports the
    spilled text, which is not the reply the backend wrote: nothing is confirmed."""
    from kiro_crew.mcp_gateway.spill import maybe_spill_response

    backend = await asyncio.to_thread(
        _run_tool, monkeypatch, _children(4), CHANNEL, pooled=True, result_of=lambda a: a * 1500
    )
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "result": backend.reply()}).encode() + b"\n"
    with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
        spilled = json.loads(maybe_spill_response(line, "kirocrew-core", 4096))
    spilled_text = spilled["result"]["content"][0]["text"]
    assert spilled_text != backend.reply_text(), "the broker did not spill the reply"

    seen = await _channel_parent([backend], reports=[_kiro_cli_frames(spilled_text)])

    assert seen == {"held": _children(4), "injected": _children(4), "delivered": 4}


@pytest.mark.asyncio
async def test_a_turn_that_does_not_land_gets_every_completion_despite_the_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = await asyncio.to_thread(_run_tool, monkeypatch, _children(2), CHANNEL, pooled=True)

    seen = await _channel_parent([backend], reports=[_reply_report(backend)], lands=False)

    assert seen == {"held": _children(2), "injected": _children(2), "delivered": 2}


@pytest.mark.asyncio
async def test_a_mark_that_arrives_after_the_turn_released_holds_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = await asyncio.to_thread(_run_tool, monkeypatch, _children(2), CHANNEL, pooled=True)

    seen = await _channel_parent(
        [backend], reports=[_reply_report(backend)], marks_after_release=True
    )

    assert seen == {"held": [], "injected": _children(2), "delivered": 2}


@pytest.mark.asyncio
async def test_two_calls_in_one_turn_are_confirmed_each_by_its_own_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the first call's reply reached kiro-cli: only the second's children
    come back as completions."""
    first = await asyncio.to_thread(_run_tool, monkeypatch, _children(2), CHANNEL, pooled=True)
    second = await asyncio.to_thread(
        _run_tool, monkeypatch, _children(2, first=2), CHANNEL, pooled=True
    )

    seen = await _channel_parent([first, second], reports=[_reply_report(first, "toolu_bdrk_a")])

    assert seen == {"held": _children(4), "injected": _children(2, first=2), "delivered": 4}


@pytest.mark.asyncio
async def test_a_reply_lost_beside_an_equal_result_is_still_delivered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two calls in one turn whose children return the same text: only the first
    reply reached kiro-cli. Its report does not confirm the second call, whose
    children come back as completions: a duplicate at worst, never a loss."""
    same = lambda aid: "ALPHA"  # noqa: E731 - every child answers the same
    first = await asyncio.to_thread(
        _run_tool, monkeypatch, _children(1), CHANNEL, pooled=True, result_of=same
    )
    second = await asyncio.to_thread(
        _run_tool, monkeypatch, _children(1, first=1), CHANNEL, pooled=True, result_of=same
    )

    seen = await _channel_parent([first, second], reports=[_reply_report(first)])

    assert seen == {"held": _children(2), "injected": _children(1, first=1), "delivered": 2}


@pytest.mark.asyncio
@pytest.mark.parametrize("written_first", [False, True], ids=["relayed-first", "written-first"])
async def test_a_written_mark_for_the_same_child_needs_no_report(
    monkeypatch: pytest.MonkeyPatch, written_first: bool
) -> None:
    """A direct read (``spawn_status``) wrote the result into kiro-cli's pipe, and the
    pooled call's reply was lost: the written evidence stands, in either order."""
    backend = await asyncio.to_thread(_run_tool, monkeypatch, _children(2), CHANNEL, pooled=True)
    written = {"parent_session": CHANNEL, "ids": _children(2), "written": True}
    backend.marks = [written, *backend.marks] if written_first else [*backend.marks, written]

    seen = await _channel_parent([backend], reports=[_kiro_cli_frames(_ERROR)])

    assert seen == {"held": _children(2), "injected": [], "delivered": 2}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {"digest": "short"},
        {"digest": "0" * 63 + "G"},
        {},
    ],
    ids=["short-digest", "not-hex", "no-digest"],
)
async def test_a_malformed_relayed_mark_is_refused_and_holds_nothing(
    fields: dict[str, Any],
) -> None:
    backend = _Backend(_children(2))
    backend.marks = [{"parent_session": CHANNEL, "relayed_ids": backend.ids, **fields}]

    seen = await _channel_parent([backend], reports=[], status=400, code="invalid_relayed_mark")

    assert seen == {"held": [], "injected": _children(2), "delivered": 2}


# ── the cron parent: the real cron callback over the real lease ──────────────


def _relayed_mark(backend: _Backend, *, reported: bool) -> Any:
    """The tool's own relayed mark body, flagged as the route flags it."""

    def mark(sessions: Any, mgr: Any, key: str, *ids: str) -> None:
        from kiro_crew.dashboard.messaging_api.run_control import _flag_collected_inline

        (body,) = backend.marks
        assert sorted(body["relayed_ids"]) == sorted(ids)
        _on_kiro_cli(sessions, key)
        _poll_done(sessions, mgr, key, *ids)
        state = SimpleNamespace(subagents=mgr, sessions=sessions)
        _flag_collected_inline(state, list(body["relayed_ids"]), key, relay=body["digest"])
        if reported:
            _report(*_reply_report(backend))

    return mark


@pytest.mark.asyncio
async def test_a_cron_turn_that_lands_with_the_reply_reported_plays_no_second_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = await asyncio.to_thread(
        _run_tool, monkeypatch, _children(2), "cron:j1:r1", pooled=True
    )

    seen = await _drive_cron_turn(
        ending="lands", children=2, mark=_relayed_mark(backend, reported=True)
    )

    assert seen["injected"] == []
    assert all(info._report_delivered for info in seen["infos"])
    assert seen["orch"]._cron_injecting == {}


@pytest.mark.asyncio
async def test_a_cron_turn_that_lands_without_the_reply_injects_into_its_own_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Revoked at a landed release, the completion is counted before the cron
    ``finally`` decides its reset, as a revoked one of a turn that did not land is."""
    backend = await asyncio.to_thread(
        _run_tool, monkeypatch, _children(1), "cron:j1:r1", pooled=True
    )

    seen = await _drive_cron_turn(
        ending="lands", children=1, mark=_relayed_mark(backend, reported=False)
    )
    (info,) = seen["infos"]

    assert seen["injected"] == [info.id]
    assert seen["inject_session"] is seen["turn_session"], "the injection cold-started"
    assert seen["orch"]._cron_injecting == {}
    assert seen["orch"]._inline_parked == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("reported", [True, False], ids=["reported", "not-reported"])
async def test_a_cron_completion_whose_record_is_gone_at_the_release_is_delivered(
    monkeypatch: pytest.MonkeyPatch, reported: bool
) -> None:
    """A record dropped between the mark and the release confirms nothing, and its
    completion is counted before the cron ``finally`` decides its reset."""
    backend = await asyncio.to_thread(
        _run_tool, monkeypatch, _children(1), "cron:j1:r1", pooled=True
    )
    flag = _relayed_mark(backend, reported=reported)

    def mark_then_drop(sessions: Any, mgr: Any, key: str, *ids: str) -> None:
        flag(sessions, mgr, key, *ids)
        lookup = mgr.get.side_effect

        def get(aid: str) -> Any:
            # Gone for the release hook only: the route still has the record.
            names = {frame.function for frame in inspect.stack(0)}
            return None if "_settle_inline" in names else lookup(aid)

        mgr.get.side_effect = get

    seen = await _drive_cron_turn(ending="lands", children=1, mark=mark_then_drop)
    (info,) = seen["infos"]

    assert seen["injected"] == [info.id]
    assert seen["inject_session"] is seen["turn_session"], "the injection cold-started"
    assert seen["orch"]._cron_injecting == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["deadline", "failure", "reap"])
async def test_a_cron_turn_that_does_not_land_revokes_a_relayed_mark_despite_the_reply(
    monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    backend = await asyncio.to_thread(
        _run_tool, monkeypatch, _children(1), "cron:j1:r1", pooled=True
    )

    seen = await _drive_cron_turn(
        ending=ending, children=1, mark=_relayed_mark(backend, reported=True)
    )
    (info,) = seen["infos"]

    if ending == "reap":
        # A reaped cron run keeps its result owed to the next start, as on main.
        assert seen["injected"] == []
        assert info._report_undelivered is True
    else:
        assert seen["injected"] == [info.id]
    assert seen["orch"]._inline_parked == {}


# ── a parent a dashboard tab shows: the real tab route ───────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("parent", [_DASHBOARD_TAB, _SLACK_TAB], ids=["dashboard-tab", "slack-tab"])
@pytest.mark.parametrize("reported", [True, False], ids=["reported", "not-reported"])
async def test_a_tab_parent_is_settled_by_a_relayed_mark_only_with_its_reply(
    monkeypatch: pytest.MonkeyPatch,
    done: Any,  # noqa: F811 -- the fixture imported above
    parent: tuple[str, str],
    reported: bool,
) -> None:
    backend = await asyncio.to_thread(_run_tool, monkeypatch, ["child-1"], parent[0], pooled=True)

    seen = await _drive_tab_parent(
        done, parent, lands=True, mark=_relayed_mark(backend, reported=reported)
    )

    assert seen["acked_while_live"] is False, "acknowledged under the live turn"
    # Not reported: the completion is queued as the tab's next turn, once.
    assert len(seen["chats"]) == (0 if reported else 1), seen["chats"]
    assert seen["info"]._report_delivered is reported
    assert done.orch._inline_parked == {}

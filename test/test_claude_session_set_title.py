"""Each claude session Crew creates carries Crew's own name for it, at no model request.

claude-agent-acp 0.115.0 titles an unnamed session from its first prompt with a model
request (``generate_session_title``), and asks again at every prompt while that yields no
title; it generates nothing over a title it was given. So the ``session/new`` envelope names
the session (``options.title``): a cold start, the new session a failed restore falls back
to, a request re-issued after a model substitution and a fresh conversation. The start sends
no request of its own for it. A session that was restored or forked keeps its title.
``session/set_title`` goes out when Crew stores another title for the chat of a running
session (``session_names``). Both go only to a handshake that advertises
``sessionCapabilities.title``, as the live 0.115.0 captures do. The shared host
(``ClaudeHarness``) does the same through the session's own state, and takes the adapter's
echo of a rename off its reader.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
from pathlib import Path
from typing import Any

import pytest
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _no_ambient_pin_setting  # noqa: F401
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from test_acp_client_agent_started_turns import _client as _reading_client
from test_acp_client_agent_started_turns import _feed
from test_claude_requested_mode import _WireAdapter, _wired_client
from test_claude_shared_runtime import _claude_runtime, _LoadPlane, _Plane, _prepare

from kiro_crew import session_names
from kiro_crew.acp import client_claude_session_name
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness import claude as claude_mod
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeDead, AcpRuntimeError
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    METHOD_SESSION_LOAD,
    METHOD_SESSION_NEW,
    METHOD_SESSION_RESUME,
    METHOD_SESSION_SET_TITLE,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_CREW_NAMES_SESSION,
)
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

_SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
_FIXTURES = Path(__file__).parent / "fixtures"
_LOGGER = "kiro_crew.acp.client"
_ADVERTISED = {"sessionCapabilities": {"fork": {}, "title": {}}}


def _renames(sent: list[tuple[str, dict]]) -> list[dict]:
    return [params for method, params in sent if method == METHOD_SESSION_SET_TITLE]


def _names_given(sent: list[tuple[str, dict]], method: str) -> list[object]:
    """The name in each *method* request's envelope; None where it carries none."""
    return [
        params["_meta"]["claudeCode"]["options"].get("title")
        for name, params in sent
        if name == method
    ]


def _echo_frame(session_id: str, title: str) -> dict:
    """The ``session_info_update`` the adapter sends before it answers a rename."""
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": session_id,
            "update": {"sessionUpdate": "session_info_update", "title": title},
        },
    }


def _echo(session_id: str, title: str) -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(_echo_frame(session_id, title))


# ── The set, the name and the capability ──


def test_only_the_claude_harness_is_named_by_crew():
    assert ACP_BACKENDS_CREW_NAMES_SESSION == frozenset({ACP_BACKEND_CLAUDE})
    assert ACP_BACKEND_KIRO not in ACP_BACKENDS_CREW_NAMES_SESSION
    assert ACP_BACKEND_KAS not in ACP_BACKENDS_CREW_NAMES_SESSION


def test_the_name_says_whose_session_it_is_and_which_one():
    assert claude_mod.session_title("Fix the login bug") == "Kiro Crew: Fix the login bug"
    assert claude_mod.session_title("") == "Kiro Crew"


def _capture_capabilities(path: Path) -> dict:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return next(
        row["result"]["agentCapabilities"]
        for row in rows
        if isinstance(row.get("result"), dict) and "agentCapabilities" in row["result"]
    )


@pytest.mark.parametrize("capture", ["session.jsonl", "new-conversation-live.jsonl"])
def test_the_pinned_adapter_advertises_the_verb(capture):
    """claude-agent-acp 0.115.0, the lane pin, sends ``sessionCapabilities.title: {}``."""
    path = _FIXTURES / "acp_frames" / "claude" / capture
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[0])["_meta"][
        "agent_version"
    ] == ("0.115.0")
    assert claude_mod.advertises_session_title(_capture_capabilities(path)) is True


@pytest.mark.parametrize(
    "capabilities",
    [
        None,
        {},
        {"loadSession": True},
        {"sessionCapabilities": None},
        {"sessionCapabilities": {"fork": {}}},
        {"sessionCapabilities": {"title": True}},
        {"sessionCapabilities": {"title": None}},
        "title",
    ],
)
def test_a_handshake_without_the_object_does_not_advertise_it(capabilities):
    assert claude_mod.advertises_session_title(capabilities) is False


def test_an_older_adapter_does_not_advertise_the_verb():
    """The 0.100.0 capture the wire rig answers from has no ``sessionCapabilities``."""
    path = _FIXTURES / "claude_mode_pin" / "requested-auto-applied.jsonl"
    assert claude_mod.advertises_session_title(_capture_capabilities(path)) is False


def test_only_the_echo_of_the_name_that_was_sent_is_the_echo():
    name = "Kiro Crew: Billing"
    assert claude_mod.is_session_title_echo(_echo("s-1", name), name) is True
    # A title from elsewhere, or a frame carrying more than the title, is not.
    assert claude_mod.is_session_title_echo(_echo("s-1", "Kiro Crew"), name) is False
    assert claude_mod.is_session_title_echo(_echo("s-1", "Fix the login bug"), name) is False
    with_meta = _echo("s-1", name)
    with_meta.params["update"]["_meta"] = {"jetbrains": {}}
    assert claude_mod.is_session_title_echo(with_meta, name) is False
    request = JsonRpcMessage.from_dict({**_echo_frame("s-1", name), "id": 7})
    assert claude_mod.is_session_title_echo(request, name) is False
    other = JsonRpcMessage.from_dict(
        {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s-1"}}
    )
    assert claude_mod.is_session_title_echo(other, name) is False
    assert claude_mod.is_session_title_echo(None, name) is False


# ── The per-chat client's start ──

#: The session key ``_wired_client`` gives its client, and what names an untitled chat.
_KEY = "sk"


class _TitledWire(_WireAdapter):
    """``_WireAdapter`` whose handshake advertises ``session/set_title`` (``advertise``)
    and ``session/fork``, as 0.115.0's does, and which answers both as that release:
    a rename with its ``session_info_update`` echo first, then ``{"title": ...}``.

    ``fail_load`` refuses every ``session/load``. ``substitute`` answers the first
    ``session/new`` with the policy advisory that names that model. ``during_new`` runs
    while a ``session/new`` is being answered.
    """

    def __init__(
        self,
        client,
        monkeypatch,
        *,
        advertise=True,
        fail_load=False,
        substitute="",
        during_new=None,
        **kw,
    ):
        super().__init__(client, monkeypatch, **kw)
        capabilities = self.recorded["initialize"].setdefault("agentCapabilities", {})
        capabilities["sessionCapabilities"] = (
            dict(_ADVERTISED["sessionCapabilities"]) if advertise else {"fork": {}}
        )
        self.fail_load = fail_load
        self.substitute = substitute
        self.during_new = during_new

    def _answer(self, rid: int, **frame: Any) -> int:
        self._frame({"jsonrpc": "2.0", "id": rid, **frame})
        return rid

    async def _send(self, method, params, on_id=None):
        rid = len(self.sent) + 1
        if on_id is not None:
            on_id(rid)
        if method == METHOD_SESSION_NEW and self.substitute:
            model, self.substitute = self.substitute, ""
            self.sent.append((method, params))
            advisory = f'Model "opus" is restricted by your settings. Using {model} instead.'
            return self._answer(
                rid, error={"code": -32603, "message": "x", "data": {"details": advisory}}
            )
        if method == METHOD_SESSION_NEW and self.during_new is not None:
            await self.during_new()
        if method == "session/fork":
            self.sent.append((method, params))
            return self._answer(rid, result={"sessionId": "s-fork"})
        if method == METHOD_SESSION_LOAD and self.fail_load:
            self.sent.append((method, params))
            return self._answer(rid, error={"code": -32002, "message": "Resource not found"})
        if method == METHOD_SESSION_SET_TITLE:
            self.sent.append((method, params))
            self._frame(_echo_frame(params["sessionId"], params["title"]))
            return self._answer(rid, result={"title": params["title"]})
        return await super()._send(method, params)


def _titled_client(tmp_path, agents_dir, monkeypatch, path="new", **wire_kw):
    client, plain = _wired_client(tmp_path, agents_dir, monkeypatch, path, requested=None)
    del plain
    return client, _TitledWire(client, monkeypatch, **wire_kw)


async def _start(client: AcpClient) -> None:
    """A cold start's two steps that name the session: before the spawn, and after it."""
    await client._prepare_claude_held_asks()
    await client._initialize_session()


async def _settled(client: AcpClient) -> None:
    """Let the renames handed to the loop go out, and their tasks end."""
    for _ in range(3):
        await asyncio.sleep(0)
    if client._claude_name_tasks:
        await asyncio.wait(set(client._claude_name_tasks), timeout=FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("title", "name"),
    [("Fix the login bug", "Kiro Crew: Fix the login bug"), ("", f"Kiro Crew: {_KEY}")],
    ids=["titled-chat", "untitled-chat"],
)
async def test_a_new_session_is_named_in_its_envelope(
    tmp_path, agents_dir, monkeypatch, title, name
):
    """No request of its own: a prompt right behind the start finds the session named."""
    if title:
        ConversationLog().set_title(_KEY, title)
    client, wire = _titled_client(tmp_path, agents_dir, monkeypatch)

    await _start(client)
    await _settled(client)

    assert client._session_id == "s-new" and wire.killed == []
    assert _names_given(wire.sent, METHOD_SESSION_NEW) == [name]
    assert _renames(wire.sent) == []


@pytest.mark.asyncio
async def test_a_restored_session_keeps_its_title(tmp_path, agents_dir, monkeypatch):
    """A title the operator gave the session in Claude Code is not overwritten."""
    ConversationLog().set_title(_KEY, "Fix the login bug")
    client, wire = _titled_client(tmp_path, agents_dir, monkeypatch, path="load")

    await _start(client)
    await _settled(client)

    assert client._resumed is True and client._session_id == "s-old"
    assert _names_given(wire.sent, METHOD_SESSION_LOAD) == [None]
    assert _names_given(wire.sent, METHOD_SESSION_NEW) == [] and _renames(wire.sent) == []


@pytest.mark.asyncio
async def test_the_session_a_failed_restore_creates_is_named(tmp_path, agents_dir, monkeypatch):
    client, wire = _titled_client(tmp_path, agents_dir, monkeypatch, path="load", fail_load=True)

    await _start(client)

    assert client._resumed is False and client._session_id == "s-new"
    assert _names_given(wire.sent, METHOD_SESSION_LOAD) == [None]
    assert _names_given(wire.sent, METHOD_SESSION_NEW) == [f"Kiro Crew: {_KEY}"]


@pytest.mark.asyncio
async def test_the_fork_a_start_made_keeps_its_title(tmp_path, agents_dir, monkeypatch):
    """``session/fork`` writes the fork a title of its own, which stops the request."""
    client, wire = _titled_client(tmp_path, agents_dir, monkeypatch)
    client._fork_request = ("s-src", "msg-1")

    await _start(client)
    await _settled(client)

    assert client._resumed is True and client._session_id == "s-fork"
    assert _names_given(wire.sent, METHOD_SESSION_LOAD) == [None]
    assert _names_given(wire.sent, METHOD_SESSION_NEW) == [] and _renames(wire.sent) == []


@pytest.mark.asyncio
async def test_a_request_issued_again_after_a_model_substitution_is_named(
    tmp_path, agents_dir, monkeypatch
):
    client, wire = _titled_client(tmp_path, agents_dir, monkeypatch, substitute="served-model")

    await _start(client)

    assert client._session_id == "s-new" and client._model == "served-model"
    assert _names_given(wire.sent, METHOD_SESSION_NEW) == [f"Kiro Crew: {_KEY}"] * 2


@pytest.mark.asyncio
async def test_a_handshake_that_does_not_advertise_the_verb_is_sent_no_name(
    tmp_path, agents_dir, monkeypatch
):
    client, wire = _titled_client(tmp_path, agents_dir, monkeypatch, advertise=False)

    await _start(client)
    ConversationLog().set_title(_KEY, "Fix the login bug")
    await _settled(client)

    assert client._session_id == "s-new"
    assert _names_given(wire.sent, METHOD_SESSION_NEW) == [None]
    assert _renames(wire.sent) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["new", "load"])
async def test_a_title_stored_while_the_session_starts_is_sent_after_the_start(
    tmp_path, agents_dir, monkeypatch, path
):
    """A chat can be titled during a cold start, after the envelope was built."""

    async def _store() -> None:
        await asyncio.to_thread(ConversationLog().set_title, _KEY, "Fix the login bug")

    client, wire = _titled_client(tmp_path, agents_dir, monkeypatch, path=path, during_new=_store)
    if path == "load":
        real_send = wire._send

        async def _send(method, params, on_id=None):
            if method == METHOD_SESSION_LOAD:
                await _store()
            return await real_send(method, params, on_id=on_id)

        monkeypatch.setattr(client, "_send_request", _send)

    await _start(client)
    await _settled(client)

    sid = {"new": "s-new", "load": "s-old"}[path]
    assert _renames(wire.sent) == [{"sessionId": sid, "title": "Kiro Crew: Fix the login bug"}]


@pytest.mark.asyncio
async def test_a_title_stored_while_the_label_is_read_is_the_name(
    tmp_path, agents_dir, monkeypatch
):
    read = session_names.session_label

    def _overtaken(session_key: str) -> str:
        label = read(session_key)
        monkeypatch.setattr(session_names, "session_label", read)
        ConversationLog().set_title(session_key, "The newer title")
        return label

    ConversationLog().set_title(_KEY, "The older title")
    monkeypatch.setattr(session_names, "session_label", _overtaken)
    client, wire = _titled_client(tmp_path, agents_dir, monkeypatch)

    await _start(client)
    await _settled(client)

    assert _names_given(wire.sent, METHOD_SESSION_NEW) == ["Kiro Crew: The older title"]
    assert _renames(wire.sent) == [{"sessionId": "s-new", "title": "Kiro Crew: The newer title"}]


@pytest.mark.asyncio
async def test_a_fresh_conversation_is_named_in_its_envelope(tmp_path, agents_dir, monkeypatch):
    client, wire = _titled_client(tmp_path, agents_dir, monkeypatch)
    await _start(client)
    ConversationLog().set_title(_KEY, "Fix the login bug")
    await _settled(client)
    monkeypatch.setattr(client, "_is_process_alive", lambda: True)
    del wire.sent[:]

    await client.new_conversation()
    await _settled(client)

    assert _names_given(wire.sent, METHOD_SESSION_NEW) == ["Kiro Crew: Fix the login bug"]
    assert _renames(wire.sent) == []


# ── A chat that gets another title ──


@pytest.mark.asyncio
async def test_a_stored_title_renames_the_running_session_of_that_chat_once(
    tmp_path, agents_dir, monkeypatch
):
    client, wire = _titled_client(tmp_path, agents_dir, monkeypatch)
    await _start(client)

    ConversationLog().set_title("another-chat", "Not this one")
    writer = threading.Thread(target=ConversationLog().set_title, args=(_KEY, "Fix the login bug"))
    writer.start()
    writer.join(FALLBACK_TIMEOUT_SECS)
    # A save of the chat writes its title again: the same name is not sent twice.
    ConversationLog().set_title(_KEY, "Fix the login bug")
    await _settled(client)

    assert _renames(wire.sent) == [{"sessionId": "s-new", "title": "Kiro Crew: Fix the login bug"}]


@pytest.mark.asyncio
async def test_two_titles_heard_in_the_other_order_end_on_the_stored_one(
    tmp_path, agents_dir, monkeypatch
):
    """Each of two threads stores a title, and the first is heard after the second."""
    client, wire = _titled_client(tmp_path, agents_dir, monkeypatch)
    await _start(client)
    stored, told = threading.Event(), threading.Event()
    tell = session_names.title_stored

    def _late(*args: Any) -> None:
        if threading.current_thread() is first:
            stored.set()
            assert told.wait(FALLBACK_TIMEOUT_SECS)
        tell(*args)

    monkeypatch.setattr(session_names, "title_stored", _late)
    first = threading.Thread(target=ConversationLog().set_title, args=(_KEY, "The older title"))
    first.start()
    await async_wait_until(stored.is_set, timeout=FALLBACK_TIMEOUT_SECS)
    ConversationLog().set_title(_KEY, "The newer title")
    await _settled(client)
    told.set()
    first.join(FALLBACK_TIMEOUT_SECS)
    await _settled(client)

    assert _renames(wire.sent) == [{"sessionId": "s-new", "title": "Kiro Crew: The newer title"}]


@pytest.mark.asyncio
async def test_a_title_that_was_not_stored_renames_nothing(tmp_path, agents_dir, monkeypatch):
    """A transcript that starts with a message keeps that line, so it takes no title."""
    client, wire = _titled_client(tmp_path, agents_dir, monkeypatch)
    await _start(client)
    path = ConversationLog()._path(_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"role": "user", "content": "hello"}) + "\n", encoding="utf-8")

    ConversationLog().set_title(_KEY, "Fix the login bug")
    await _settled(client)

    assert _renames(wire.sent) == []


@pytest.mark.asyncio
async def test_a_pooled_session_is_named_for_the_chat_that_claims_it(
    tmp_path, agents_dir, monkeypatch
):
    """A pooled process creates its session before any chat has it."""
    ConversationLog().set_title("dashboard:chat-7", "Fix the login bug")
    client, wire = _titled_client(tmp_path, agents_dir, monkeypatch)
    client._session_key = None
    await _start(client)
    assert _names_given(wire.sent, METHOD_SESSION_NEW) == ["Kiro Crew"]

    for handed_off in client.rekey("dashboard:chat-7"):
        if handed_off is not None:
            await handed_off
    await async_wait_until(lambda: _renames(wire.sent), timeout=FALLBACK_TIMEOUT_SECS)

    assert _renames(wire.sent) == [{"sessionId": "s-new", "title": "Kiro Crew: Fix the login bug"}]


@pytest.mark.asyncio
async def test_a_title_stored_while_a_claim_reads_the_label_is_the_name(
    tmp_path, agents_dir, monkeypatch
):
    ConversationLog().set_title("dashboard:chat-7", "The older title")
    client, wire = _titled_client(tmp_path, agents_dir, monkeypatch)
    client._session_key = None
    await _start(client)
    await _settled(client)
    reading, stored = threading.Event(), threading.Event()
    read = session_names.session_label

    def _slow(session_key: str) -> str:
        label = read(session_key)
        reading.set()
        assert stored.wait(FALLBACK_TIMEOUT_SECS)
        return label

    monkeypatch.setattr(session_names, "session_label", _slow)
    client.rekey("dashboard:chat-7")
    await async_wait_until(reading.is_set, timeout=FALLBACK_TIMEOUT_SECS)
    ConversationLog().set_title("dashboard:chat-7", "The newer title")
    stored.set()
    await _settled(client)

    assert [r["title"] for r in _renames(wire.sent)] == [
        "Kiro Crew: The older title",
        "Kiro Crew: The newer title",
    ]


_REFUSED = {"error": {"code": -32002, "message": "Resource not found"}}


def _following_client(**kw: Any) -> tuple[AcpClient, asyncio.StreamReader, Any]:
    """A client on a real stream whose open session follows the titles of ``_KEY``."""
    client, reader, proc = _reading_client(**kw)
    client._session_id, client._session_key = "s1", _KEY
    client._initialize_result = {"agentCapabilities": _ADVERTISED}
    client._claude_name_loop = asyncio.get_running_loop()
    session_names.follow_titles(client)
    return client, reader, proc


async def _title(client: AcpClient, title: str) -> None:
    """Save *title* on the client's chat, and let the rename it causes go out."""
    ConversationLog().set_title(_KEY, title)
    await _settled(client)


async def _renamed_reader(reply: str) -> tuple[AcpClient, asyncio.StreamReader, int]:
    """A client on a real stream, renamed, with the adapter's *reply* on the stream."""
    client, reader, proc = _following_client(on_turn=lambda _client: None)
    await _title(client, "Billing")
    frame = json.loads(proc.stdin.write.call_args.args[0])
    assert frame["method"] == METHOD_SESSION_SET_TITLE
    assert frame["params"] == {"sessionId": "s1", "title": "Kiro Crew: Billing"}
    if reply == "ok":
        _feed(reader, _echo_frame("s1", "Kiro Crew: Billing"))
        _feed(reader, {"jsonrpc": "2.0", "id": frame["id"], "result": {"title": "x"}})
    elif reply == "error":
        _feed(reader, {"jsonrpc": "2.0", "id": frame["id"], **_REFUSED})
    return client, reader, frame["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["ok", "error", "silent"])
@pytest.mark.parametrize("read_by", ["prompt", "request", "idle"])
async def test_the_answer_to_a_rename_disturbs_no_reader(caplog, reply, read_by):
    """Nothing waits for it, and whichever reader meets it reads on to its own frames."""
    caplog.set_level(logging.DEBUG, logger="kiro_crew.acp.client")
    client, reader, rename_id = await _renamed_reader(reply)

    if read_by == "idle":
        client._maybe_start_idle_reader()
        await async_wait_until(lambda: reader._waiter is not None, timeout=FALLBACK_TIMEOUT_SECS)
        await client._stop_idle_reader()
        assert client._agent_turn_pending() is False
    elif read_by == "request":
        _feed(reader, {"jsonrpc": "2.0", "id": 90, "result": {"mine": True}})
        assert await client._wait_for_response(90, timeout=FALLBACK_TIMEOUT_SECS) == {"mine": True}
    else:
        _feed(reader, {"jsonrpc": "2.0", "id": 90, "result": {"stopReason": "end_turn"}})
        actions = []
        async with contextlib.aclosing(client._prompt_loop(90, 5.0)) as loop:
            async for action, msg in loop:
                actions.append((action, msg.id))
                if action == "complete":
                    break
        assert actions[-1] == ("complete", 90)
        assert "error" not in [action for action, _ in actions]
    await client._stop_idle_reader()

    assert rename_id not in [frame.id for frame in client._buffer]
    assert list(client._claude_title_requests) == ([rename_id] if reply == "silent" else [])
    logged = [r for r in caplog.records if "was not renamed" in r.getMessage()]
    assert [r.levelno for r in logged] == ([logging.DEBUG] if reply == "error" else [])


def _titles_written(client: AcpClient) -> list[str]:
    frames = [json.loads(call.args[0]) for call in client._process.stdin.write.call_args_list]
    return [f["params"]["title"] for f in frames if f.get("method") == METHOD_SESSION_SET_TITLE]


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["ok", "error", "silent"])
async def test_the_next_save_of_a_title_sends_only_a_refused_rename_again(reply):
    client, reader, _rename_id = await _renamed_reader(reply)
    _feed(reader, {"jsonrpc": "2.0", "id": 90, "result": {"mine": True}})
    await client._wait_for_response(90, timeout=FALLBACK_TIMEOUT_SECS)

    await _title(client, "Billing")

    assert _titles_written(client) == ["Kiro Crew: Billing"] * (2 if reply == "error" else 1)


@pytest.mark.asyncio
async def test_a_refusal_of_an_older_name_leaves_the_newer_one():
    """The refusal belongs to the name its own request carried, not to the last one sent."""
    client, reader, rename_id = await _renamed_reader("silent")
    await _title(client, "Invoices")
    _feed(reader, {"jsonrpc": "2.0", "id": rename_id, **_REFUSED})
    _feed(reader, {"jsonrpc": "2.0", "id": 90, "result": {"mine": True}})
    await client._wait_for_response(90, timeout=FALLBACK_TIMEOUT_SECS)

    await _title(client, "Invoices")

    assert _titles_written(client) == ["Kiro Crew: Billing", "Kiro Crew: Invoices"]


@pytest.mark.asyncio
async def test_a_rename_a_dead_process_cannot_take_ends_nothing(caplog):
    client, _reader, proc = _following_client()
    proc.stdin.write.side_effect = BrokenPipeError()
    caplog.set_level(logging.DEBUG, logger="kiro_crew.acp.client")

    await _title(client, "Billing")

    assert [r.levelno for r in caplog.records if "was not renamed" in r.getMessage()] == [
        logging.DEBUG
    ]
    # Not held as given: the next save of the title sends it again.
    await _title(client, "Billing")
    assert _titles_written(client) == ["Kiro Crew: Billing"] * 2
    assert client._claude_title_requests == {}, "a rename that was never written is waited for"


@pytest.mark.asyncio
async def test_a_process_that_answers_no_rename_leaves_a_bounded_number_waited_for():
    client, reader, _proc = _following_client()
    most = client_claude_session_name._OPEN_RENAMES_MAX
    for number in range(most + 3):
        await _title(client, f"Title {number}")

    names = [f"Kiro Crew: Title {number}" for number in range(most + 3)]
    assert _titles_written(client) == names
    assert list(client._claude_title_requests.values()) == names[-most:]

    # The newest rename's refusal is still taken: the next save of its title sends it again.
    _feed(reader, {"jsonrpc": "2.0", "id": max(client._claude_title_requests), **_REFUSED})
    _feed(reader, {"jsonrpc": "2.0", "id": 90, "result": {"mine": True}})
    await client._wait_for_response(90, timeout=FALLBACK_TIMEOUT_SECS)
    await _title(client, f"Title {most + 2}")
    assert _titles_written(client) == [*names, names[-1]]


@pytest.mark.asyncio
@pytest.mark.parametrize("raises", [False, True], ids=["unreadable-files", "no-thread"])
async def test_a_title_that_could_not_be_read_renames_nothing(monkeypatch, raises):
    """The session keeps its name, and the next save sends the title that is stored then."""
    client, _reader, _proc = _following_client()
    await _title(client, "Billing")

    def _unread(_key: str) -> None:
        if raises:
            raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patched:
        patched.setattr(session_names, "session_label", _unread)
        client._follow_claude_name()
        renames = set(client._claude_name_tasks)
        await _settled(client)
    assert [task.exception() for task in renames] == [None]
    assert _titles_written(client) == ["Kiro Crew: Billing"]

    await _title(client, "Invoices")
    assert _titles_written(client) == ["Kiro Crew: Billing", "Kiro Crew: Invoices"]


# ── The shared host ──


@pytest.fixture
def harness(monkeypatch):
    async def _argv() -> list[str]:
        return ["/opt/bin/claude-agent-acp"]

    monkeypatch.setattr(claude_mod, "_resolve_claude_argv", _argv)
    monkeypatch.setattr(claude_mod, "_claude_adapter_installed_version", lambda _argv: "0.94.0")
    return harness_for(ACP_BACKEND_CLAUDE)


def test_the_request_goes_out_as_the_runtime_built_it(harness):
    for method in (METHOD_SESSION_NEW, METHOD_SESSION_LOAD, METHOD_SESSION_RESUME):
        params = {"sessionId": "s-1", "cwd": "/w", "mcpServers": []}
        sent, agent = harness.session_request(
            method, params, "kirocrew", agent_capabilities=_ADVERTISED
        )
        assert sent is params and agent == "kirocrew"


@pytest.mark.parametrize("advertised", [True, False], ids=["advertised", "not-advertised"])
def test_a_shared_session_the_host_created_is_named(harness, tmp_path, advertised):
    plane = _Plane({"sessionId": "s-1", "modes": {"currentModeId": "default"}})
    rt = _claude_runtime(plane)
    rt._agent_capabilities = _ADVERTISED if advertised else {"loadSession": True}

    handle = asyncio.run(
        rt.create_session(cwd=str(tmp_path), agent="kirocrew", session_key="dashboard:chat-7")
    )

    assert handle.session_id == "s-1"
    name = "Kiro Crew: chat-7" if advertised else None
    assert _names_given(plane.sent, METHOD_SESSION_NEW) == [name]
    assert _renames(plane.sent) == []
    asyncio.run(rt.terminate_session("s-1"))


def test_a_shared_session_the_host_restored_keeps_its_title(harness, tmp_path):
    plane = _LoadPlane()
    rt = _claude_runtime(plane)
    rt._can_load_session = True
    rt._agent_capabilities = _ADVERTISED

    handle = asyncio.run(
        rt.load_session(
            "", "s-5", cwd=str(tmp_path), agent="kirocrew", session_key="dashboard:chat-7"
        )
    )

    assert handle.session_id == "s-5"
    assert _names_given(plane.sent, METHOD_SESSION_LOAD) == [None]
    assert _renames(plane.sent) == []
    asyncio.run(rt.terminate_session("s-5"))


@pytest.mark.parametrize(
    "refusal",
    [None, AcpRuntimeError("set_title refused"), AcpRuntimeDead("the adapter exited")],
    ids=["answered", "refused", "dead"],
)
def test_a_shared_session_is_renamed_on_the_hosts_connection(harness, tmp_path, caplog, refusal):
    """A rename nobody waits for: what it meets is logged, and ends nothing."""
    plane = _Plane(
        {"sessionId": "s-1", "modes": {"currentModeId": "default"}},
        refuse=METHOD_SESSION_SET_TITLE if refusal else "",
        refusal=refusal,
    )
    rt = _claude_runtime(plane)
    rt._agent_capabilities = _ADVERTISED
    caplog.set_level(logging.DEBUG, logger="kiro_crew.acp.client")

    async def _run() -> Any:
        await rt.create_session(cwd=str(tmp_path), agent="kirocrew", session_key="dashboard:chat-7")
        state = rt._session_harness_states["s-1"]
        ConversationLog().set_title("dashboard:chat-7", "Fix the login bug")
        await _settled(state)
        taken = harness_echo(rt, state)
        ConversationLog().set_title("dashboard:chat-7", "Fix the login bug")
        await _settled(state)
        await rt.terminate_session("s-1")
        return taken

    def harness_echo(rt: Any, state: Any) -> list[bool]:
        return [
            rt._harness.take_session_frame(state, _echo("s-1", title))
            for title in ("Kiro Crew: Fix the login bug", "Kiro Crew: chat-7", "Another title")
        ]

    # The echo of the name just sent is taken; any other title goes on to the session.
    assert asyncio.run(_run()) == [refusal is None, False, False]
    # A name the session did not take is sent again with the next save of the title.
    sends = 2 if refusal else 1
    assert (
        _renames(plane.sent)
        == [{"sessionId": "s-1", "title": "Kiro Crew: Fix the login bug"}] * sends
    )
    logged = [r for r in caplog.records if "was not renamed" in r.getMessage()]
    assert [r.levelno for r in logged] == ([logging.DEBUG] * sends if refusal else [])


def test_a_frame_of_no_known_session_is_not_taken(harness, tmp_path):
    state = asyncio.run(_prepare(harness, tmp_path))
    assert harness.take_session_frame(None, _echo("s-1", state._claude_named_as)) is False
    asyncio.run(harness.end_session(state))


# ── Where the name is given ──


def test_the_shared_start_never_reads_or_sends_the_title():
    """Adapt, not widen: the capability, the name and the verb are the claude client's and
    the claude harness's, never the start every backend runs."""
    source = (_SRC / "acp" / "client_start.py").read_text(encoding="utf-8")
    for spelling in (
        "METHOD_SESSION_SET_TITLE",
        "session/set_title",
        "advertises_session_title",
        "session_names",
        "CLAUDE_SESSION_TITLE",
    ):
        assert spelling not in source


def test_a_kiro_client_follows_no_title():
    client = AcpClient(acp_backend=ACP_BACKEND_KIRO, session_key="dashboard:chat-7")
    assert not hasattr(client, "crew_title_stored")
    assert client not in session_names._FOLLOWERS

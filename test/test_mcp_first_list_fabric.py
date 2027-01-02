"""With the runtime fabric on, a call to a server whose tool list is not known waits for it.

Only the server's own tool list says which argument of a call is a folder, so a call
written before the gateway read that list runs in the server's folder and not in the
chat's. A real gatewayd and real server processes throughout; the chats here send their
handshake and then call, as a session that comes back to a new process does.
"""

from __future__ import annotations

import asyncio
import os
import sys
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from mcp_first_list_helpers import GIT, Gateway, text
from mcp_resource_subscription_helpers import INIT_PARAMS

from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import abort, app_call
from kiro_crew.mcp_gateway import backend_caller_scope as caller_scope
from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import first_list_fabric as first_list
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import per_chat_copy
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, default_timeout

#: The longest a call waits, as shipped.
LIMIT = first_list.WAIT_SECS
#: What is logged of a server whose list did not come in time.
NO_LIST = "gave no tool list in time"

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.xdist_group("mcp_gateway"),
    pytest.mark.skipif(
        sys.platform == "win32", reason="the real-daemon helpers dial a unix socket"
    ),
    pytest.mark.usefixtures("runtime_fabric_on"),
]


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, short_sock_dir: Path) -> Gateway:
    # Only the tests of the limit reach it: a slow host never cuts another one's wait short.
    monkeypatch.setattr(first_list, "WAIT_SECS", default_timeout())
    return Gateway(monkeypatch, short_sock_dir / "gw.sock", tmp_path)


def _listed(gateway: Gateway) -> bool:
    return caller_scope.state(gateway.backend()).tool_scopes is not None


@pytest.mark.parametrize(
    ("tool", "given", "folder_argument"),
    [("status", {"repo_path": "."}, "repo_path"), ("save", {"text": "hi"}, "directory")],
    ids=["given as a dot", "left out"],
)
async def test_the_first_call_goes_to_the_chats_folder_when_nobody_listed(
    gateway: Gateway,
    caplog: pytest.LogCaptureFixture,
    tool: str,
    given: dict[str, Any],
    folder_argument: str,
) -> None:
    async with gateway:
        chat = await gateway.chat("a")
        await chat.use(tool, **given)

    assert gateway.calls() == [(tool, {**given, folder_argument: str(chat.folder)})]
    methods = [frame["method"] for frame in gateway.frames("")]
    assert methods.count("tools/list") == 1
    assert methods.index("tools/list") < methods.index("tools/call")
    assert NO_LIST not in caplog.text


async def test_ten_calls_at_once_wait_for_one_list_request(gateway: Gateway) -> None:
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "held"}
    async with gateway:
        chats = [await gateway.chat("a"), await gateway.chat("b")]
        sent = [(chat, await chat.send("status", repo_path=".")) for chat in chats * 5]
        await gateway.asked_for_its_list()
        for chat in chats:
            await chat.handled()
        assert gateway.calls() == [], "no call goes ahead of the list"
        kept = [p for p in gateway.backend()._pending_requests.values() if p.tool_name]

        gateway.release()

        answers = [await chat.answer(rid) for chat, rid in sent]
    assert answers == [str(chat.folder) for chat, _rid in sent]
    assert len(gateway.frames("tools/list")) == 1
    went_out = [args for _tool, args in gateway.calls()]
    assert [p.tool_arguments for p in kept] == went_out, "an app's view is told what ran"


async def test_a_call_that_gives_no_arguments_waits_like_the_others(gateway: Gateway) -> None:
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "held"}
    async with gateway:
        chat = await gateway.chat("a")
        given: list[Any] = [{"name": "save"}, {"name": "echo"}, None]
        sent = [await chat.post("tools/call", params) for params in given]
        await gateway.asked_for_its_list()
        # Without an id no answer is owed, so there is nothing to wait for.
        frame = {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "grow"}}
        await chat.conn._send(frame)
        await gateway.reached(1)

        gateway.release()

        assert [await chat.answer(rid) for rid in sent] == ["Saved", "ok", "KeyError: 'name'"]
    at_the_server = [(f["name"], f["arguments"]) for f in gateway.frames("tools/call")]
    saved = ("save", {"directory": str(chat.folder)})
    assert at_the_server == [("grow", None), saved, ("echo", None), (None, None)]


async def test_a_list_that_comes_in_pages_is_read_to_its_end(gateway: Gateway) -> None:
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "pages"}
    async with gateway:
        chat = await gateway.chat("a")
        await chat.use("save", text="hi")
        await chat.use("save", text="again")

    assert [args["directory"] for _tool, args in gateway.calls()] == [str(chat.folder)] * 2
    assert len(gateway.frames("tools/list")) == 5, "one request a page, and no second reading"


# ── a list that does not come in time ──


@pytest.mark.parametrize("list_answer", ["never", "error"])
async def test_without_a_list_a_folder_argument_is_told_by_its_name(
    gateway: Gateway,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    list_answer: str,
) -> None:
    assert 0 < LIMIT <= 4.0, "a person waits no longer than that"
    monkeypatch.setattr(first_list, "WAIT_SECS", 0.0)
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": list_answer}
    async with gateway:
        chat = await gateway.chat("a")
        assert await chat.use("status", repo_path=".") == str(chat.folder)

        # The wait is over for good: a second one would have no end here.
        monkeypatch.setattr(first_list, "WAIT_SECS", None)
        assert await chat.use("status", repo_path="sub") == str(chat.folder / "sub")
        assert await chat.use("status", repo_path="/else/where") == "/else/where"
        await chat.use("echo", text=".", path="x.py")
        assert gateway.calls()[-1] == ("echo", {"text": ".", "path": "x.py"}), "no folder: as sent"
        assert await chat.answer(await chat.post("tools/call", {"name": "echo"})) == "ok"
        own = gateway.own_folder()
        assert await chat.use("run", command="pwd", cwd=".") == str(own), "as with the list known"
        # A URL further down can be plain data, so it does not keep the folder as it came.
        assert await chat.use("status", repo_path=".", data={"url": "x"}) == str(chat.folder)
        other = await gateway.chat("b")
        for one in (other, chat):
            assert await one.use("status", repo_path=".") == str(one.folder)

        # A folder left out stays left out: the server names what it misses, or uses its own.
        assert "repo_path" in await chat.use("status")
        await chat.use("save", text="hi")
        assert (own / "saved.txt").exists()
    assert len(gateway.frames("tools/list")) == 1
    assert caplog.text.count(NO_LIST) == 1


async def test_a_list_request_that_is_never_answered_ends(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While it is open, a stop of gatewayd waits for it as for a call."""
    monkeypatch.setattr(first_list, "WAIT_SECS", 0.0)
    monkeypatch.setattr(caller_scope, "_INTERNAL_CALL_TIMEOUT_SECS", 0.0)
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "never"}
    async with gateway:
        chat = await gateway.chat("a")
        await chat.use("status", repo_path=".")
        await gateway.asked_for_its_list()
        pending = gateway.backend()._pending_requests
        await async_wait_until(lambda: not pending, describe=lambda: f"still open: {pending}")


async def test_a_list_that_comes_late_is_used_from_then_on(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(first_list, "WAIT_SECS", 0.0)
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "held"}
    async with gateway:
        chat = await gateway.chat("a")
        assert await chat.use("status", repo_path=".") == str(chat.folder)
        assert not _listed(gateway)

        gateway.release()
        await async_wait_until(lambda: _listed(gateway), describe=lambda: "the late list was lost")

        await chat.use("save", text="hi")
    assert gateway.calls()[-1] == ("save", {"text": "hi", "directory": str(chat.folder)})
    assert len(gateway.frames("tools/list")) == 1


async def test_a_silent_server_holds_no_call_of_another_server(gateway: Gateway) -> None:
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "never"}
    async with gateway:
        chat, files = await gateway.chat("a"), await gateway.chat("a", "files")
        held = await chat.send("status", repo_path=".")
        await gateway.asked_for_its_list()

        assert await files.use("status", repo_path=".") == str(files.folder)

        await chat.handled()
        assert not chat.answered(held) and gateway.calls() == []


# ── calls given up, and a server that goes, during the wait ──


@pytest.mark.parametrize("how", ["cancelled", "disconnected", "stopped"])
async def test_a_call_given_up_during_the_wait_leaves_nothing_behind(
    gateway: Gateway, how: str
) -> None:
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "held"}
    async with gateway:
        stays, leaves = await gateway.chat("a"), await gateway.chat("b")
        given_up = await leaves.send("status", repo_path=".")
        await gateway.asked_for_its_list()
        await leaves.handled()
        pending = gateway.backend()._pending_requests

        if how == "cancelled":
            await leaves.cancel(given_up)
        elif how == "disconnected":
            await leaves.conn.close()
        else:
            await abort.send_abort(str(gateway.sock), [os.getpid()])
        await async_wait_until(
            lambda: all(p.stub_uuid != leaves.conn.stub_uuid for p in pending.values()),
            describe=lambda: f"still held: {pending}",
        )
        gateway.release()

        assert await stays.use("status", repo_path=".") == str(stays.folder)
        assert not leaves.answered(given_up)
        assert not pending
    assert gateway.calls() == [("status", {"repo_path": str(stays.folder)})]
    assert gateway.frames("notifications/cancelled") == [], "the server never saw the call"


async def test_calls_waiting_when_the_server_dies_run_once_on_its_replacement(
    gateway: Gateway, caplog: pytest.LogCaptureFixture
) -> None:
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "never,answer"}
    async with gateway:
        a, b = await gateway.chat("a"), await gateway.chat("b")
        sent = [
            (a, await a.send("status", repo_path=".")),
            (b, await b.send("status", repo_path=".")),
            (a, await a.send("status", repo_path="sub")),
        ]
        await gateway.asked_for_its_list()
        await a.handled()
        await b.handled()

        await gateway.kill()

        want = [str(a.folder), str(b.folder), str(a.folder / "sub")]
        assert [await chat.answer(rid) for chat, rid in sent] == want
    assert sorted(args["repo_path"] for _tool, args in gateway.calls()) == sorted(want)
    assert len(gateway.frames("launch")) == 2
    assert NO_LIST not in caplog.text


async def test_a_call_waiting_when_a_running_server_is_replaced_runs_on_the_next_one(
    gateway: Gateway,
) -> None:
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "never,answer"}
    async with gateway:
        chat = await gateway.chat("a")
        held = await chat.send("status", repo_path=".")
        await gateway.asked_for_its_list()
        await chat.handled()
        old = gateway.backend()
        gate = caller_scope.state(old).call_gate

        async with old.stdin._mc_write_lock:  # a call written to the old one would stop here
            replaced = asyncio.create_task(gateway.replace())
            await async_wait_until(
                lambda: not gate.waiting, describe=lambda: "a call is on its way to the old one"
            )
            # A connection that was busy when the chats were told comes to wait on this later.
            gone = caller_scope.gone_event(old)
            assert gone is not None and gone.is_set()
        await replaced

        assert await chat.answer(held) == str(chat.folder)
    assert gateway.calls() == [("status", {"repo_path": str(chat.folder)})]


async def test_a_call_whose_write_fails_is_answered_and_the_others_run_on_a_replacement(
    gateway: Gateway,
) -> None:
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "deaf,answer"}
    async with gateway:
        a, b = await gateway.chat("a"), await gateway.chat("b")
        async with gateway.backend().stdin._mc_write_lock:  # until both are held
            lost = await a.send("status", repo_path=".")
            other = await b.send("status", repo_path=".")
            await async_wait_until(
                lambda: len(gateway.backend()._pending_requests) == 3,
                describe=lambda: "the two calls and the list request never met",
            )

        # It may have run, as for any write that fails: the chat is told, once.
        error = (await a.conn.wait_for(lambda m: m.get("id") == lost))["error"]
        assert "stdin closed" in error["message"], error
        assert await b.answer(other) == str(b.folder)
    assert gateway.calls() == [("status", {"repo_path": str(b.folder)})]


async def test_a_call_sent_again_after_the_server_lost_its_session_keeps_the_folder(
    gateway: Gateway,
) -> None:
    gateway.env[GIT] = {"FAKE_FOLDER_LOST": "1"}
    async with gateway:
        chat = await gateway.chat("a")
        assert await chat.use("status", repo_path=".") == str(chat.folder)

    assert len(gateway.frames("initialize")) == 2
    assert gateway.calls() == [("status", {"repo_path": str(chat.folder)})] * 2


@pytest.mark.parametrize("tool", ["echo", "remember"], ids=["at once", "in turn"])
async def test_a_chat_confined_during_the_wait_is_cut_off_before_its_calls_are_written(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "held", "FAKE_FOLDER_WRITER": "1"}
    denied: list[str] = []
    monkeypatch.setattr(gw, "_audit_peer_denied", denied.append)
    token = claim_mod.mint_stub_session_token()
    claim = partial(
        claim_mod.send_claim,
        str(gateway.sock),
        UNALLOCATABLE_PID,
        "dashboard:a",
        stub_session_token=token,
        work_dir=str(gateway.project("a")),
    )
    async with gateway:
        await claim()
        confined, free = await gateway.chat("a", token=token), await gateway.chat("b")
        given_up = [await confined.send(tool, text="1"), await confined.send(tool, text="2")]
        await gateway.asked_for_its_list()
        await confined.handled()
        runs = await free.send(tool, text="3")
        await free.handled()
        inboxes = gateway.backend()._stub_inboxes

        # Its runtime has a sandbox of its own from now on, which a shared server is not in.
        await claim(acp_backend="kas", sandbox_mode="strict")
        gateway.release()

        assert await free.answer(runs) == "3"
        await async_wait_until(
            lambda: confined.conn.stub_uuid not in inboxes,
            describe=lambda: "the connection stays open",
        )
        assert not any(confined.answered(rid) for rid in given_up)
        await free.handled()
    assert gateway.calls() == [(tool, {"text": "3"})]
    assert gateway.frames("notifications/cancelled") == [], "the server never saw the calls"
    assert denied == [f"stub {confined.conn.stub_uuid}: inside a confined runtime"]


# ── the order of calls, and what stays once the list is known ──


@pytest.mark.parametrize(
    "tools",
    [["echo"] * 4, ["remember"] * 4, ["remember", "echo", "echo", "echo"]],
    ids=["at once", "in turn", "one of each"],
)
async def test_one_chats_calls_keep_their_order(gateway: Gateway, tools: list[str]) -> None:
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "held", "FAKE_FOLDER_WRITER": "1"}
    async with gateway:
        chat = await gateway.chat("a")
        sent = [await chat.send(tool, text=str(n)) for n, tool in enumerate(tools[:3])]
        await gateway.asked_for_its_list()
        await chat.handled()
        backend = gateway.backend()

        async with backend.stdin._mc_write_lock:
            gateway.release()
            await async_wait_until(lambda: _listed(gateway), describe=lambda: "no list")
            # The held calls are on their way out, and this one comes in behind them.
            sent.append(await chat.send(tools[3], text="3"))
            await async_wait_until(
                lambda: len(backend._pending_requests) == 4, describe=lambda: "the call was lost"
            )

        assert [await chat.answer(rid) for rid in sent] == ["0", "1", "2", "3"]
        turns = {tool for tool in tools if caller_scope.gates_call(backend, tool)}
        assert turns == {"remember"} & set(tools)
    assert gateway.calls() == [(tool, {"text": str(n)}) for n, tool in enumerate(tools)]


async def test_calls_that_waited_take_turns_like_any_others(gateway: Gateway) -> None:
    gateway.env[GIT] = {
        "FAKE_FOLDER_LIST": "held",
        "FAKE_FOLDER_WRITER": "1",
        "FAKE_FOLDER_ANSWERS": "held",
    }
    async with gateway:
        chats = [await gateway.chat(name) for name in "abc"]
        sent = [(chat, await chat.send("remember", text=chat.folder.name)) for chat in chats]
        await gateway.asked_for_its_list()
        for chat in chats:
            await chat.handled()
        gate = caller_scope.state(gateway.backend()).call_gate

        gateway.release()

        await async_wait_until(lambda: not gate.waiting, describe=lambda: "the calls still wait")
        at_the_server = []
        for turn in (1, 2, 3):
            await gateway.reached(turn)
            for chat in chats:
                await chat.handled()  # the server has read whatever was written by now
            at_the_server.append(len(gateway.calls()))
            gateway.release_answer()
        assert at_the_server == [1, 2, 3], "the next goes out when the last one was answered"
        assert [await chat.answer(rid) for chat, rid in sent] == ["a", "b", "c"]


async def test_calls_that_waited_run_on_the_next_server_when_theirs_dies(gateway: Gateway) -> None:
    gateway.env[GIT] = {
        "FAKE_FOLDER_LIST": "held,answer",
        "FAKE_FOLDER_WRITER": "1",
        "FAKE_FOLDER_ANSWERS": "held",
    }
    async with gateway:
        chats = [await gateway.chat(name) for name in "abc"]
        sent = [await chat.send("remember", text=chat.folder.name) for chat in chats]
        await gateway.asked_for_its_list()
        for chat in chats:
            await chat.handled()
        gate = caller_scope.state(gateway.backend()).call_gate
        gateway.release()
        await gateway.reached(1)
        await async_wait_until(
            lambda: len(gate.queued()) == 2, describe=lambda: f"{gate.queued()} wait for a turn"
        )

        await gateway.kill()

        died = await chats[0].conn.wait_for(lambda m: m.get("id") == sent[0])
        assert "error" in died, "it had reached the server that died"
        for turn in (2, 3):
            await gateway.reached(turn)
            gateway.release_answer()
        assert [await chat.answer(rid) for chat, rid in zip(chats[1:], sent[1:])] == ["b", "c"]


@pytest.mark.parametrize("tool", ["status", "remember"], ids=["at once", "in turn"])
async def test_a_call_a_tools_own_view_makes_waits_too(gateway: Gateway, tool: str) -> None:
    """It comes on no connection of a chat, so there is none to ask before it is written."""
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "held", "FAKE_FOLDER_WRITER": "1"}
    async with gateway:
        chat = await gateway.chat("a")
        params = {"name": tool, "arguments": {"repo_path": ".", "text": "hi"}}
        view = asyncio.create_task(
            app_call._roundtrip(
                gateway.backend(),
                {"jsonrpc": "2.0", "id": "view", "method": "tools/call", "params": params},
                caller=CallerContext(session_key="dashboard:a"),
                timeout=default_timeout(),
            )
        )
        await gateway.asked_for_its_list()

        gateway.release()

        assert text(await view) == {"status": str(chat.folder), "remember": "hi"}[tool]


async def test_chats_that_waited_for_one_browser_each_read_their_own_page(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(caller_scope, "_TAB_TENANCY", [True])  # as the owner announces it
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "held", "FAKE_FOLDER_BROWSER": "1"}
    async with gateway:
        chats = [await gateway.chat("a"), await gateway.chat("b")]
        pages = [chat.folder.as_uri() for chat in chats]
        for chat, page in zip(chats, pages):
            await chat.send("browser_navigate", url=page)
            await chat.handled()
        reads = []
        for chat in chats:
            reads.append(await chat.send("browser_read"))
            await chat.handled()
        await gateway.asked_for_its_list()

        gateway.release()

        assert [await chat.answer(rid) for chat, rid in zip(chats, reads)] == pages
    assert len(gateway.frames("launch")) == 1, "no page of the list is taken for the whole"


async def test_nothing_is_left_of_the_wait_when_no_tool_takes_turns(gateway: Gateway) -> None:
    async with gateway:
        chat = await gateway.chat("a")
        await chat.use("echo", text="hi")
        backend = gateway.backend()

        assert caller_scope.state(backend).call_gate is None
        assert caller_scope.gone_event(backend) is None, "the connection reads its chat alone"


# ── servers and states the wait is not for ──


async def test_kiro_crews_own_servers_are_neither_asked_nor_held(gateway: Gateway) -> None:
    gateway.env[GIT] = {"FAKE_FOLDER_LIST": "never", "FAKE_FOLDER_IDENTITY": "1"}
    async with gateway:
        chat = await gateway.chat("a")
        await chat.use("status", repo_path=".")

    assert gateway.calls() == [("status", {"repo_path": "."})]
    assert gateway.frames("tools/list") == []


async def test_a_chats_own_copy_is_neither_asked_nor_held(gateway: Gateway) -> None:
    """It runs in the chat's folder, and the front asks it for the lists its chat was given."""
    async with gateway:
        chat = await gateway.chat("a")
        launch = per_chat_copy.PerChatLaunch(
            wrap_kwargs={},
            background_scope=False,
            scoped=False,
            wrapped_by_crew=False,
            rlimit_profile="",
            env={},
            work_dir=str(chat.folder),
            scope_owner="dashboard:a",
        )
        per_chat_copy.remember_launch(gateway.backend(), launch)
        await chat.use("status", repo_path=".")

    assert gateway.calls() == [("status", {"repo_path": "."})]
    assert gateway.frames("tools/list") == []


async def test_a_server_is_not_asked_before_its_handshake(gateway: Gateway) -> None:
    async with gateway:
        chat = await gateway.connect("a")
        await chat.use("echo")
        assert gateway.frames("tools/list") == [], "it would be refused, and not asked again"

        await chat.ask("initialize", INIT_PARAMS)
        assert await chat.use("status", repo_path=".") == str(chat.folder)


async def test_a_tool_the_server_adds_is_known_once_the_chat_reads_the_new_list(
    gateway: Gateway,
) -> None:
    async with gateway:
        chat = await gateway.chat("a", lists=True)
        await chat.use("grow")
        await chat.conn.wait_for(lambda m: m.get("method") == "notifications/tools/list_changed")
        await chat.ask("tools/list")

        assert await chat.use("later", cwd=".") == str(chat.folder)


async def test_with_the_switch_off_the_call_goes_out_as_it_came(
    runtime_fabric_off: None, gateway: Gateway
) -> None:
    async with gateway:
        chat = await gateway.chat("a")
        await chat.use("status", repo_path=".")

    assert gateway.calls() == [("status", {"repo_path": "."})]
    assert gateway.frames("tools/list") == []

"""Runtime Fabric on, the batch write guard reads a call once (``acp/batch_guard_fabric.py``).

KAS and kiro-cli say one call several times over: most of their ``tool_call`` and
``tool_call_update`` frames carry the whole command and arguments, and the event of a
permission request holds them too, filled in from the ``tool_call``. Held here:

* how often a call's command is split and its texts are read, off as on main, and on;
* that nothing the guard keeps, answers or logs differs from main: the recorded sessions of
  KAS and kiro-cli and seeded random batches feed two windows, one per side of the switch,
  and the two are compared after every step;
* which pieces of a text are read for tokens, and that the ones left out hold none.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_frame_replay_harness import CORPUS, fixture_dir_name, read_fixture

from kiro_crew.acp import batch_guard, batch_guard_tokens
from kiro_crew.acp._dispatch import classify_notification, liveness_key
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    EVENT_PERMISSION_REQUEST,
    EVENT_TOOL_CALL,
    AcpEvent,
    JsonRpcMessage,
)

SWITCH = "KIROCREW_RUNTIME_FABRIC"

_SHA = "1f69e7c13c1bb4c1b0bb1fa5b1e2f75c73a25ae0"
_PUSH = f"git push origin {_SHA}:main"
_META = {"kiro": {"toolOrigin": "default"}}


def _kept(window) -> dict:
    """All that a window holds. What a member was last read from is the switch's own and
    takes no part in comparing members; the seen keys of one batch are added in a set's
    order, which no two windows share."""
    return {
        "members": dict(window._members),
        "order": list(window._members),
        "open": list(window._open),
        "seen": set(window.seen._keys),
        "resumed": window.seen.resumed,
        "dropped": window.seen.dropped,
        "pending": window._pending,
        "next": window._next,
        "tail": window._tail,
        "guessed": window._guessed,
        "refused": list(window._refused),
        "unrecorded": window._unrecorded,
        "overflowed": window._overflowed,
        "feeding": window._feeding,
    }


# ── what one call costs ──


def _update(update: dict) -> JsonRpcMessage:
    return JsonRpcMessage(method="session/update", params={"sessionId": "s1", "update": update})


def _call_frames(call_id: str, command: str, output: str) -> list[JsonRpcMessage]:
    """The five frames the engine sends for one command (``bundle-tool-path.jsonl``)."""
    call = {"toolCallId": call_id, "_meta": _META}
    call["rawInput"] = {"command": command, "description": "Next step"}
    first = {"title": "Next step", "kind": "execute", "status": "pending"}
    request = {
        "sessionId": "s1",
        "toolCall": {"toolCallId": call_id, "status": "pending", "title": command},
        "options": [{"optionId": "accept", "name": "Allow", "kind": "allow_once"}],
        "_meta": {"kiro": {"toolId": "run_command", "command": command}},
    }
    begun = {"sessionUpdate": "tool_call_update", "status": "in_progress", **call}
    text = [{"type": "content", "content": {"type": "text", "text": output}}]
    return [
        _update({"sessionUpdate": "tool_call", **first, **call}),
        JsonRpcMessage(id=call_id, method="session/request_permission", params=request),
        _update(begun),
        _update(begun),
        _update({**begun, "status": "completed", "content": text}),
    ]


def _handle(
    session_id: str = "s1", backend: str = ACP_BACKEND_KAS
) -> tuple[AcpSessionHandle, list[str]]:
    runtime = MagicMock()
    runtime.acp_backend = backend
    runtime._remote_workspace = None
    for method in ("send_response", "send_error", "send_notification"):
        setattr(runtime, method, AsyncMock())
    handle = AcpSessionHandle(session_id, asyncio.Queue(), runtime)
    handle._batch_window.set_feeding(True)
    steered: list[str] = []

    async def steer(text, *, origin="user"):
        steered.append(text)
        return True

    handle.steer = steer  # type: ignore[method-assign]
    return handle, steered


async def _run(handle: AcpSessionHandle, frames: list[JsonRpcMessage]) -> list[bool]:
    """Feed *frames* to the handle's own readers and approve each request; the answers."""
    answers = []
    for msg in frames:
        action = classify_notification(msg)
        if action == "permission":
            event = handle._build_permission_event(msg)
            if event is not None:
                answers.append(await handle.approve_tool(event.request_id))
        elif action in ("update", "subagent_activity"):
            handle._handle_update(msg)
    return answers


@pytest.fixture
def reads(monkeypatch) -> SimpleNamespace:
    """The number of commands split, and the texts read for tokens."""
    seen = SimpleNamespace(commands=0, texts=[])
    split, tokens = batch_guard._program_commands_and_redirects, batch_guard.tokens_of

    def splitting(command):
        seen.commands += 1
        return split(command)

    def reading(text, **options):
        seen.texts.append(text)
        return tokens(text, **options)

    monkeypatch.setattr(batch_guard, "_program_commands_and_redirects", splitting)
    monkeypatch.setattr(batch_guard, "tokens_of", reading)
    monkeypatch.setattr(batch_guard, "guard_settings", lambda: (True, ()))
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "splits_off", "splits_on"),
    [
        # Off, each of the five events asks for the class and whether the call mints ids.
        pytest.param("git log --oneline -3 | head", 10, 1, id="a read"),
        # A write is split once more to see whether it mints them, off for each event.
        pytest.param("git commit -q -m 'keep the reader'", 15, 2, id="a write"),
    ],
)
async def test_a_call_the_engine_repeats_is_read_once(
    fabric_off_and_on, reads, command, splits_off, splits_on
):
    handle, _steered = _handle()
    frames = _call_frames("c1", command, "3 files changed")
    assert await _run(handle, frames) == [True]
    assert reads.commands == (splits_on if fabric_off_and_on else splits_off)
    arguments = [text for text in reads.texts if '"description"' in text]
    assert len(arguments) == (1 if fabric_off_and_on else 5)
    # The result is said once, and read once on both sides.
    assert len(reads.texts) - len(arguments) == 1


@pytest.mark.asyncio
async def test_the_verdict_of_a_batched_write_splits_no_command_again(fabric_off_and_on, reads):
    handle, steered = _handle()
    look = _call_frames("look", "git log --oneline -3", f"{_SHA[:9]} fix")
    push = _call_frames("push", _PUSH, "ok")
    await _run(handle, [look[0], push[0]])
    before = reads.commands
    assert await _run(handle, [push[1]]) == [False]
    assert _SHA[:12] in steered[0]
    # Off: the class, whether it mints ids (which asks for the class first), the class again.
    assert reads.commands - before == (0 if fabric_off_and_on else 4)


def test_a_call_that_changes_is_read_once_per_change(runtime_fabric_on, reads):
    window = batch_guard.BatchWindow()
    batch_guard.note_dispatched(window, _shell("c", "git status"))
    for command in ("git status", "git log", "git log", "git log"):
        batch_guard.note_refined(window, _shell("c", command))
    assert reads.commands == 2


def test_a_member_keeps_a_long_text_as_the_digest_of_all_of_it(runtime_fabric_on):
    event = _shell("c", "echo " + "Xx" * 500_000)
    window = batch_guard.BatchWindow()
    batch_guard.note_dispatched(window, event)
    said, _klass = window._members["c"].reading
    whole = (batch_guard._command_of(event), batch_guard._input_text(event))
    kept = [part for part in said if isinstance(part, str)]
    assert kept == [liveness_key(text) for text in whole]
    assert max(map(len, kept)) <= 512


# ── what makes a reading stale ──


def _shell(call_id: str, command: str, **more) -> AcpEvent:
    return AcpEvent(
        kind=EVENT_TOOL_CALL,
        tool_call_id=call_id,
        is_shell=True,
        raw_tool_params={"command": command, **more},
    )


def _tool(call_id: str, name: str, server: str = "", kind: str = "", **args) -> AcpEvent:
    return AcpEvent(
        kind=EVENT_TOOL_CALL,
        tool_call_id=call_id,
        tool_name=name,
        mcp_server_name=server,
        tool_kind=kind,
        raw_tool_params=args,
    )


class _Transport:
    """What ``screen_approval`` needs of a client."""

    supports_refusal_steer = True
    backend = ACP_BACKEND_KAS

    def __init__(self, window) -> None:
        self._batch_window = window
        self.said: list[str] = []

    async def steer(self, text, *, origin="user"):
        self.said.append(text)
        return True


class _Sides:
    """Two windows fed the same calls, one as on main and one with the switch on; every
    step compares what each answered, steered, logged and keeps."""

    def __init__(self, monkeypatch, caplog, *, gated: bool = False, extra=()) -> None:
        self.now = 0.0
        self._env, self._log = monkeypatch, caplog
        self.enabled, self.extra = True, tuple(extra)
        monkeypatch.setattr(batch_guard, "guard_settings", lambda: (self.enabled, self.extra))
        caplog.set_level(logging.DEBUG, logger=batch_guard.logger.name)
        self.off, self.on = (
            _Transport(batch_guard.BatchWindow(lambda: self.now, gated=gated)) for _ in range(2)
        )

    def _each(self):
        for switch, side in (("0", self.off), ("1", self.on)):
            self._env.setenv(SWITCH, switch)
            self._log.clear()
            yield side

    def _logged(self) -> list[tuple[str, str]]:
        own = [r for r in self._log.records if r.name == batch_guard.logger.name]
        return [(record.levelname, record.getMessage()) for record in own]

    def _same(self, answers: list) -> object:
        off, on = answers
        assert on == off
        assert _kept(self.on._batch_window) == _kept(self.off._batch_window)
        assert self.on.said == self.off.said
        return on[0]

    def feed(self, step, *args) -> object:
        return self._same([(step(s._batch_window, *args), self._logged()) for s in self._each()])

    async def approve(self, event) -> str | None:
        answers = []
        for side in self._each():
            answers.append((await batch_guard.screen_approval(side, event), self._logged()))
        return self._same(answers)

    def member(self, key: str):
        return self.on._batch_window._members[key]


@pytest.fixture
def sides(monkeypatch, caplog) -> _Sides:
    return _Sides(monkeypatch, caplog)


_LOOK = _shell("look", "git log -3")


def _hidden(command: str) -> AcpEvent:
    """A shell call whose command stands in the tool input; its arguments do not show it."""
    return AcpEvent(
        kind=EVENT_TOOL_CALL,
        tool_call_id="c",
        is_shell=True,
        raw_tool_params={"rev": _SHA},
        tool_input=json.dumps({"command": command}),
    )


def _decide(text: str) -> AcpEvent:
    return _tool("c", "work_ledger_record", "kirocrew-work", action="decide", decision=text)


def _deep(part: str, bound: int) -> str:
    """*part* near the end of the *bound* characters the guard reads of a text, with 600
    blanks or more behind it: whatever it is, the text keeps its length, start and end."""
    return "word " * ((bound - 800) // 5) + part.ljust(700)


_COMMAND_READ = batch_guard.MAX_CLASSIFIED_COMMAND_CHARS
_TEXT_READ = batch_guard.MAX_SCANNED_TEXT_CHARS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "then"),
    [
        pytest.param(_shell("c", "git status"), _shell("c", _PUSH), id="whole"),
        pytest.param(_hidden("git status"), _hidden("git push"), id="command"),
        pytest.param(_decide("merged"), _decide(_SHA), id="arguments"),
        # A reading holds a long text by its key alone, and the verdict takes the class that
        # goes with it. These say something else by one character: a line break before ``git
        # push`` makes it a command, and ``z`` for the first digit makes a sha a plain word.
        pytest.param(
            _shell("c", _deep(f" {_PUSH}", _COMMAND_READ)),
            _shell("c", _deep(f"\n{_PUSH}", _COMMAND_READ)),
            id="whole-long",
        ),
        pytest.param(
            _hidden(_deep(" git push", _COMMAND_READ)),
            _hidden(_deep("\ngit push", _COMMAND_READ)),
            id="command-long",
        ),
        pytest.param(
            _decide(_deep(f"z{_SHA[1:]}", _TEXT_READ)),
            _decide(_deep(_SHA, _TEXT_READ)),
            id="arguments-long",
        ),
        # A frame may name only the server, and the permission request the tool.
        pytest.param(
            _tool("c", "", "kirocrew-work", decision=_SHA),
            _tool("c", "work_ledger_record", "kirocrew-work", decision=_SHA),
            id="tool",
        ),
    ],
)
async def test_a_frame_that_says_something_else_is_read(sides, first, then):
    sides.feed(batch_guard.note_dispatched, _LOOK)
    sides.feed(batch_guard.note_dispatched, first)
    sides.feed(batch_guard.note_refined, then)
    assert _SHA[:12] in (await sides.approve(then) or "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool",
    [
        pytest.param(
            {
                "mcp_server_name": "someone-elses",
                "tool_name": "run",
                "raw_tool_params": {"command": _PUSH},
            },
            id="of-a-server",
        ),
        pytest.param(
            {
                "tool_name": "use_aws",
                "raw_tool_params": {
                    "service_name": "s3api",
                    "operation_name": "create-bucket",
                    "parameters": {"bucket": _SHA},
                },
            },
            id="built-in",
        ),
    ],
)
async def test_a_named_tool_with_a_command_is_no_shell_call(sides, tool):
    # A harness may mark both as shell, and a command that writes can be read from both. The
    # tables name neither tool, so the guard judges neither.
    call = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="c", is_shell=True, **tool)
    sides.feed(batch_guard.note_dispatched, _LOOK)
    sides.feed(batch_guard.note_dispatched, call)
    assert sides.member("c").klass == ""
    assert await sides.approve(call) is None


@pytest.mark.asyncio
async def test_a_peer_its_request_names_late_is_judged_as_what_it_is(sides):
    args = {"item_id": "it_7c0ffee1"}
    sides.feed(batch_guard.note_dispatched, _tool("look", "", "kirocrew-work", **args))
    push = _shell("push", _PUSH)
    sides.feed(batch_guard.note_dispatched, push)
    assert await sides.approve(_tool("look", "work_ledger_read", "kirocrew-work", **args)) is None
    assert _SHA[:12] in (await sides.approve(push) or "")


def test_arguments_sent_before_the_guard_was_on_are_read_once_it_is(monkeypatch, caplog):
    sides = _Sides(monkeypatch, caplog, gated=True)
    push = _shell("push", _PUSH)
    sides.feed(batch_guard.note_dispatched, push)
    assert sides.member("push").tokens == frozenset()
    sides.feed(batch_guard.BatchWindow.set_feeding, True)
    sides.feed(batch_guard.note_refined, push)
    assert sides.member("push").tokens == {_SHA}


@pytest.mark.asyncio
async def test_the_same_text_is_read_again_once_it_is_a_file_writes(sides):
    # In a file write ``#333`` is a colour. The second announcement names no file write, so
    # there it is a number; the member is a file write still, and so is what its request says.
    args = {"path": "/w/a.css", "text": f"color: #333; /* {_SHA} */"}
    sides.feed(batch_guard.note_dispatched, _tool("c", "fs_write", **args))
    sides.feed(batch_guard.note_dispatched, _tool("c", "read_file", **args))
    assert sides.member("c").tokens == {_SHA, "333"}
    await sides.approve(_tool("c", "read_file", **args))
    assert sides.member("c").tokens == {_SHA}


class _Unreadable:
    def __str__(self) -> str:
        raise RuntimeError("no text")


@pytest.mark.asyncio
async def test_a_write_that_could_not_be_read_is_refused(sides):
    sides.feed(batch_guard.note_dispatched, _LOOK)
    broken = _shell("push", "git push", note=_Unreadable())
    sides.feed(batch_guard.note_dispatched, broken)
    assert sides.on._batch_window._unrecorded == {"push"}
    assert await sides.approve(broken) == batch_guard.UNJUDGED_REFUSAL
    # Announced well, and unreadable only when it asks.
    sides.feed(batch_guard.note_dispatched, _shell("send", "git push"))
    broken = _shell("send", "git push", note=_Unreadable())
    sides.feed(batch_guard.note_refined, broken)
    assert await sides.approve(broken) == batch_guard.UNJUDGED_REFUSAL


@pytest.mark.asyncio
async def test_a_request_that_names_no_tool_is_judged_by_its_own_class(sides):
    # The member keeps the class its announcement gave it; the request has none, whether it
    # is read or says what the last frame said.
    sides.feed(batch_guard.note_dispatched, _LOOK)
    sides.feed(batch_guard.note_dispatched, _shell("push", _PUSH))
    nameless = AcpEvent(kind=EVENT_PERMISSION_REQUEST, tool_call_id="push")
    assert await sides.approve(nameless) is None
    assert await sides.approve(nameless) is None
    assert sides.member("push").klass == batch_guard.WRITE


@pytest.mark.asyncio
async def test_an_operators_prefix_is_still_looked_for_at_the_verdict(sides):
    sides.extra = ("make deploy",)
    sides.feed(batch_guard.note_dispatched, _LOOK)
    deploy = _shell("go", f"make deploy REV={_SHA}")
    sides.feed(batch_guard.note_dispatched, deploy)
    assert _SHA[:12] in (await sides.approve(deploy) or "")


# ── the same as main, over recordings and random batches ──


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_KIRO], ids=fixture_dir_name)
async def test_every_recorded_session_leaves_the_same_window(backend, monkeypatch):
    monkeypatch.setattr(batch_guard, "guard_settings", lambda: (True, ()))
    calls = set()
    for path in sorted((CORPUS / fixture_dir_name(backend)).glob("*.jsonl")):
        _header, recorded = read_fixture(path)
        frames = [JsonRpcMessage.from_dict(frame) for frame in recorded]
        sessions = {(m.params or {}).get("sessionId") for m in frames}
        for session in sorted(s for s in sessions if s):
            sides = []
            for switch in ("0", "1"):
                monkeypatch.setenv(SWITCH, switch)
                sides.append((switch, *_handle(session, backend)))
            for msg in (m for m in frames if (m.params or {}).get("sessionId") == session):
                after = []
                for switch, handle, steered in sides:
                    monkeypatch.setenv(SWITCH, switch)
                    answers = await _run(handle, [msg])
                    after.append((answers, steered, _kept(handle._batch_window)))
                assert after[0] == after[1], path.name
                calls |= {(path.name, call_id) for call_id in after[0][2]["members"]}
    assert len(calls) > 10, "the recordings hold few calls: little was compared"


_COMMANDS = (
    "git log --oneline -3",
    "gh pr view 7 --json headRefOid",
    "gh pr merge 7 --squash --match-head-commit {v}",
    "git push origin {v}:main",
    'cd /w && git commit -q -m "merge {v}" && git push',
    "gh pr create -t fix -b 'see {v}'",
    "aws s3 cp s3://b/{v} - | head",
    "python3 - <<'PY'\nprint('{v}')\nPY",
    "make deploy REV={v}",
    "echo {v} > /w/a.css; cat /w/a.css",
    "",
)


class _Session:
    """A made-up model at work: values nobody saw yet and ones already on the page."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.values = [_SHA, "#4512"]

    def value(self) -> str:
        rng = self.rng
        if rng.random() < 0.6:
            self.values.append(
                rng.choice(
                    (
                        f"{rng.getrandbits(160):040x}",
                        f"{rng.getrandbits(36):09x}",
                        f"it_{rng.getrandbits(32):08x}",
                        f"chat-{rng.randrange(9999)}-{rng.randrange(10**10)}",
                        f"#{rng.randrange(10, 99999)}",
                        f"pull/{rng.randrange(9999)}",
                        f"07:{rng.randrange(10, 60)}:45Z",
                    )
                )
            )
        value = rng.choice(self.values[-4:])
        return value[:9] if value.isalnum() and rng.random() < 0.3 else value

    def event(self, call_id: str) -> AcpEvent:
        rng, value = self.rng, self.value()
        if rng.random() < 0.65:
            more = {"note": _Unreadable()} if rng.random() < 0.04 else {"description": "Next"}
            return _shell(call_id, rng.choice(_COMMANDS).replace("{v}", value), **more)
        css = {"path": "/w/a.css", "text": f"color: #333; /* {value} */"}
        work = {"action": rng.choice(("create", "decide")), "decision": f"merged as {value}"}
        return rng.choice(
            (
                _tool(call_id, "fs_write", **css),
                _tool(call_id, "read_file", **css),
                _tool(call_id, "", kind="edit", path="/w/b.py", text=f"SHA = '{value}'"),
                _tool(call_id, "work_ledger_read", "kirocrew-work", item_id=value),
                _tool(call_id, "work_ledger_record", "kirocrew-work", **work),
                _tool(call_id, "", "kirocrew-work", **work),
                _tool(call_id, "session_create", "kirocrew-dashboard", title="reviewer"),
                _tool(call_id, "session_send", "kirocrew-dashboard", target=value),
                _tool(call_id, "query", "someone-elses", text=f"find {value}"),
                AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=call_id),
            )
        )


#: The frames of one call, in the engine's order.
_FRAMES = ("dispatched", "approval", "refined", "refined", "printed", "settled")


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(12))
async def test_random_batches_get_the_same_answers(seed, monkeypatch, caplog):
    """A made-up session of batches whose calls' frames interleave: most frames repeat the
    call, some say another one or are lost, and text, prompts, turns, a sub-agent's call, a
    guard going on and off and calls that never end come between."""
    session = _Session(seed)
    rng = session.rng
    gated = seed % 2 == 0
    extra = ("make deploy",) if seed % 3 == 0 else ()
    sides = _Sides(monkeypatch, caplog, gated=gated, extra=extra)
    sides.feed(batch_guard.BatchWindow.set_feeding, True)
    if seed % 4 == 3:
        sides.feed(batch_guard.mark_resumed)
    refusals = 0
    for batch in range(25):
        lanes = {f"c{batch}-{i}": list(_FRAMES) for i in range(rng.randrange(2, 5))}
        said = {call_id: session.event(call_id) for call_id in lanes}
        printed = dict.fromkeys(lanes, "")
        while lanes:
            sides.now += 400.0 if rng.random() < 0.02 else 1.0
            between = rng.random()
            if between < 0.05:
                sides.feed(batch_guard.note_text, f"next: {session.value()} ")
            elif between < 0.06:
                sides.feed(batch_guard.note_prompt, f"Patrol {session.value()}.")
            elif between < 0.07:
                sides.feed(batch_guard.note_child_call, rng.choice(sorted(said)))
            elif between < 0.075:
                sides.feed(batch_guard.BatchWindow.reset)
            elif between < 0.09 and gated:
                sides.feed(batch_guard.BatchWindow.set_feeding, rng.random() < 0.7)
            call_id = rng.choice(sorted(lanes))
            frame = lanes[call_id].pop(0)
            if not lanes[call_id]:
                del lanes[call_id]
            event = said[call_id] if rng.random() < 0.85 else session.event(call_id)
            if rng.random() < 0.04:
                continue
            if frame == "dispatched":
                sides.feed(batch_guard.note_dispatched, event)
            elif frame == "refined":
                sides.feed(batch_guard.note_refined, event)
            elif frame == "approval":
                refusals += bool(await sides.approve(event))
            else:
                printed[call_id] += f"{session.value()} done\n"
                note = getattr(batch_guard, f"note_{frame}")
                sides.feed(note, call_id, printed[call_id])
    assert refusals, "no write was refused: the seed compares little"


# ── which pieces of a text are read for tokens ──

#: Every kind of token a piece holds, each alone.
_TOKENS = (
    *(_SHA, _SHA[:7], _SHA[:9].upper(), "abcdef1", "deadbee1", "1deadbee", "it_7c0ffee1"),
    *("it_deadbeef", "art_deadbeef", "art_" + "0a" * 16, "1793952328", "17939523280000000000"),
    *("#45", "#451234", "chat-5018-1793952328", "chat-1-2", "pull/4512", "pulls/7", "runs/9"),
    "issues/31/comments",
)
#: What no piece holds: what only looks like a token, what is read from the whole text (the
#: number after ``gh pr merge`` or ``"pr":``, a time), and characters of other scripts.
_NEAR = (
    *("deadbeef", "123456789", "#a", "#1", "chat-x-1", "chat-1", "runs/", "pull", "it_", "_"),
    *("it_7c0ffee", "art_12", "words", "x2", "a/b.py", "0" * 90, "pulls-7", "xruns/12"),
    *("gh pr merge", "gh pr merge 7", '"pr": 17', "07:30:45"),
    *("naïve", "第12行", "１２３４５", "²", "\ud800", "\U0001f600"),
)
_BETWEEN = (*" \n-/#:,_\"'\\(", "", "\\n", "\x1f", "\x85", "\xa0", "\u3000", "。", "é", "—")


@pytest.mark.parametrize("hash_numbers", [True, False])
def test_the_pieces_left_out_hold_no_token(monkeypatch, hash_numbers):
    rng = random.Random(7)
    parts = _TOKENS + _NEAR
    texts = [a + between + b for a in parts for between in _BETWEEN for b in parts]
    for _ in range(3000):
        drawn = [rng.choice(parts) + rng.choice(_BETWEEN) for _ in range(rng.randrange(3, 30))]
        texts.append("".join(drawn))
    found = []
    for switch in ("0", "1"):
        monkeypatch.setenv(SWITCH, switch)
        read = batch_guard_tokens.tokens_of
        found.append([read(text, hash_numbers=hash_numbers) for text in texts])
        alone = [read(token, hash_numbers=hash_numbers) for token in _TOKENS]
        assert [bool(a) for a in alone] == [hash_numbers or "#" not in t for t in _TOKENS]
    off, on = found
    assert [t for t, a, b in zip(texts, off, on) if a != b] == []


def test_only_a_piece_that_can_hold_a_token_is_read_by_characters(fabric_off_and_on, monkeypatch):
    read: list[str] = []
    real = batch_guard_tokens._piece_tokens

    def reading(piece, *rest):
        read.append(piece)
        real(piece, *rest)

    monkeypatch.setattr(batch_guard_tokens, "_piece_tokens", reading)
    line = "def step_2(self, x): return self.rows[x:120]  # src/a_b.py, 第 2 行\n"
    assert batch_guard_tokens.tokens_of(line * 40 + f"commit {_SHA}") == {_SHA}
    assert read == [_SHA] if fabric_off_and_on else len(read) > 400

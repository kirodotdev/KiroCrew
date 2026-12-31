"""A codex command that is shown under a title of its own is asked under the command rules.

codex-acp (2.13.0) names a command that Codex parsed as one read, search or listing by that
("Read file 'note.txt'") and gives no arguments with the call. Only its approval request
states the command. The frames here are recorded ones, with shortened paths.
"""

from __future__ import annotations

import dataclasses
import fnmatch
import json
import re
import shlex
import sys
from types import SimpleNamespace
from typing import Any

import pytest
from dashboard_approval_helpers import _context_builder
from governance_chokepoints_helpers import _install, _isolate  # noqa: F401 - autouse
from turn_harness import (
    APPROVED,
    OVERRIDDEN_ONCE,
    REJECTED,
    ScriptedProvider,
    SlotSpec,
    TurnScript,
    run_turn,
)

from kiro_crew import mate_held_rules
from kiro_crew.acp._dispatch import build_permission_event, parse_session_update
from kiro_crew.acp.codex_child_reads import rebuild_as_unknown_command
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX
from kiro_crew.dashboard import chat_runner, child_deny_override
from kiro_crew.dashboard.deny_override import call_may_override
from kiro_crew.deny_notice import DENY_CAUSE_POLICY
from kiro_crew.hooks import (
    HOOK_EVENT_PRE_TOOL_USE,
    TOOL_ALLOW,
    TOOL_DENY,
    HookManager,
    ScriptHookResult,
    hook_gate_kwargs,
    hooks_config_from_config_dict,
)
from kiro_crew.providers.acp_turns import _to_llm_event
from kiro_crew.tool_permission import Ask, Refusal, Settled, SubagentRows

PARENT = "01a2aea6-10f8"
CHILD = f"{PARENT}:subagent:01a2aea6-23c1"
#: command -> the kind and title of its first frame, and of its request.
READS = {
    "cat note.txt": ("read", "Read file '/ws/note.txt'"),
    "rg hello note.txt": ("search", "Search for 'hello' in note.txt"),
    "ls": ("read", "List files"),
}
_POLICY = {"version": 1, "boot": {"fail_closed": True}}
_AFTER = AcpEvent(kind=EVENT_TEXT_CHUNK, text="and on it goes")  # each turn goes on with it
_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
_MODES = {
    "ask": SlotSpec(key="chat-1-1785"),
    "reads": SlotSpec(key="chat-1-1785", trust_reads=True),
    "trust": SlotSpec(key="chat-1-1785", trust=True),
    "yolo": SlotSpec(key="chat-1-1785", yolo=True),
}


def _event(
    command: str,
    session: str = PARENT,
    *,
    backend: str = ACP_BACKEND_CODEX,
    frame: str = "",
    title: str = "",
    first_title: str = "",
    rebuilt: bool = False,
    **more: Any,
) -> AcpEvent:
    """The request's event as the dashboard gets it, after the first frame; a command not in
    READS runs as codex sends an ordinary one, with its arguments in the first frame. *frame*
    is another kind for that frame, which then has no arguments, or "none" for no frame.

    The session handle builds a sub-agent's request of only a command and a folder again as
    that command: *rebuilt* does as it does. The others here give a reason too, so they stay
    as they came."""
    raw = {"command": command, "cwd": "/ws", **more}
    if session != PARENT and not rebuilt:
        raw.setdefault("reason", "outside the sandbox")
    kind, named = READS.get(command, ("execute", command))
    title = title or named
    first: dict[str, Any] = {
        "sessionUpdate": "tool_call",
        "toolCallId": "call_8bfc",
        "kind": kind,
        "title": first_title or title,
        "status": "in_progress",
    }
    if frame:
        first["kind"] = frame
    elif command not in READS:
        first["rawInput"] = dict(raw)
    names = ("tool_input", "tool_input_redacted", "shell", "raw_params", "diff_path")
    names += ("mcp_server_name", "tool_name", "harness_tool_name")
    shared: dict[str, Any] = {f"{name}_cache": {} for name in names}
    shared.update(cache_scope=session, harness_backend=backend)
    if frame != "none":
        parse_session_update(first, **shared)
    request = JsonRpcMessage.from_dict(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "session/request_permission",
            "params": {
                "sessionId": session,
                "toolCall": {
                    "toolCallId": "call_8bfc",
                    "title": title,
                    "rawInput": raw,
                    "kind": "execute",
                    "status": "pending",
                },
                "options": [
                    {"optionId": "allow_once", "name": "Yes, proceed", "kind": "allow_once"},
                    {"optionId": "cancel", "name": "No", "kind": "reject_once"},
                ],
            },
        }
    )
    event, _options = build_permission_event(request, **shared)
    assert event is not None
    if session != PARENT:
        assert bool(event.codex_read_command) is rebuilt  # what the session handle asks
    if rebuilt:
        again = rebuild_as_unknown_command(request, event, shared)
        assert again is not None
        event = again[0]
    if session != PARENT:
        event.sub_session_id = session
    return _to_llm_event(event)


def _gate(*rules: str) -> HookManager:
    manager = HookManager(hooks_config_from_config_dict({}))
    manager._follow_denied_file = lambda: None  # type: ignore[method-assign]
    manager._config.denied_commands_user_added = [
        SimpleNamespace(id=f"u{n}", pattern=rule, enabled=True, note="")
        for n, rule in enumerate(rules)
    ]
    return manager


def _verdict(event: AcpEvent, *rules: str, **surface: Any) -> Any:
    return _gate(*rules).on_tool_call(event.title, **surface, **hook_gate_kwargs(event))


both = pytest.mark.parametrize("session", [PARENT, CHILD], ids=["main", "sub-agent"])


@both
@pytest.mark.parametrize("command", ["cat note.txt", "rg hello note.txt", "python3 -c 1"])
def test_an_owners_rule_reads_the_command(session, command):
    verdict = _verdict(_event(command, session), command)
    assert verdict.action == TOOL_DENY and verdict.tier == "deny-rules"


@both
@pytest.mark.parametrize("command", ["cat note.txt", "python3 -c 1"])
def test_a_policys_deny_reads_the_command(session, command):
    _install({**_POLICY, "commands": {"mode": "deny", "deny": ["cat *", "python3 *"]}})
    verdict = _verdict(_event(command, session))
    assert verdict.action == TOOL_DENY and verdict.tier == "governance"
    assert command in verdict.reason
    assert _verdict(_event("rg hello note.txt", session)).action == TOOL_ALLOW


@both
def test_a_policys_allow_list_admits_no_more_than_before(session):
    """The title is asked as before, so a listed command does not admit it."""
    _install({**_POLICY, "commands": {"mode": "allow", "allow": ["cat *"]}})
    assert _verdict(_event("cat note.txt", session)).action == TOOL_DENY


@both
def test_a_policys_tool_list_that_has_the_title_admits_the_read(session):
    """The command is no tool name, so only the ``commands`` scope is asked about it."""
    _install({**_POLICY, "tools": {"mode": "allow", "allow": ["Read file *"]}})
    assert _verdict(_event("cat note.txt", session)).action == TOOL_ALLOW


@both
def test_the_title_and_the_command_are_asked_of_one_policy(session, monkeypatch):
    """A profile that is loaded again between two questions could pass both of them."""
    from kiro_crew.platform import governance

    _install({**_POLICY, "commands": {"mode": "deny", "deny": ["python3 *"]}})
    asked = []
    real = governance.gate_decision
    monkeypatch.setattr(
        governance, "gate_decision", lambda *a, **k: asked.append((a, k)) or real(*a, **k)
    )
    assert _verdict(_event("cat note.txt", session)).action == TOOL_ALLOW
    assert len(asked) == 1 and "Running: cat note.txt" in asked[0][1]["extra_titles"]


@both
@pytest.mark.parametrize("command", sorted(READS))
@pytest.mark.parametrize("reads", [False, True])
def test_with_no_rule_that_matches_nothing_changes(session, command, reads):
    """The command can refuse a call and never grants it: no approval, and the event keeps
    its title, its kind and what it says about its own proof."""
    event = _event(command, session)
    assert _verdict(event, "python3 .*", trust_reads=reads).action == TOOL_ALLOW
    assert event.title == READS[command][1] and not event.is_shell
    assert not event.raw_params_trusted
    assert event.child_low_fidelity is (session == CHILD)


@both
def test_a_command_that_only_the_request_states_verifies_no_shell_call(session):
    """A call that its frame calls a shell one with no arguments is refused as before. One
    that no frame came for is refused by a rule on its command, and no card is offered."""
    shell = _event("cat note.txt", session, frame="execute")
    assert shell.is_shell and shell.shell_command is None and shell.stated_command == ""
    assert _verdict(shell).action == TOOL_DENY
    unframed = _event("cat note.txt", session, frame="none")
    assert _verdict(unframed).action == TOOL_ALLOW
    assert _verdict(unframed, "cat note.txt").action == TOOL_DENY
    assert not call_may_override(unframed)


@both
@pytest.mark.parametrize("command", sorted(READS))
def test_the_stated_command_becomes_none_of_the_calls_arguments(session, command):
    """No hook, grant, pin or recovery can then read it."""
    event = _event(command, session)
    assert event.stated_command == command
    assert event.raw_tool_params is None and event.tool_input == ""
    assert event.shell_command is None


@both
@pytest.mark.parametrize(
    "line", [shlex.quote("rg 'a b' note.txt"), "/bin/pwsh -Command \"rg 'a b' note.txt\""]
)
def test_a_command_the_request_quotes_whole_is_read_without_its_quotes(session, line):
    """codex-acp leaves a script of mixed quoting as one quoted word, and on Windows the
    PowerShell that runs it. The frame of any other command has the script itself."""
    event = _event(line, session, frame="search")
    assert event.stated_command == "rg 'a b' note.txt"
    assert _verdict(event, r"rg 'a b' note\.txt").tier == "deny-rules"
    _install({**_POLICY, "commands": {"mode": "deny", "deny": ["rg *"]}})
    verdict = _verdict(event)
    assert verdict.action == TOOL_DENY and verdict.tier == "governance"


@both
def test_the_powershell_around_a_script_is_read_too(session):
    """A rule can name the program that runs the script."""
    line = '/bin/pwsh -Command "cat note.txt"'
    event = _event(line, session, frame="read", title="Read file 'note.txt'")
    assert event.stated_commands == ("cat note.txt", line)
    assert _verdict(event, "pwsh").tier == "deny-rules"
    _install({**_POLICY, "commands": {"mode": "deny", "deny": ["*pwsh*"]}})
    verdict = _verdict(event)
    assert verdict.action == TOOL_DENY and verdict.tier == "governance"


@pytest.mark.parametrize("who", ["main", "sub-agent", "built-again"])
@pytest.mark.parametrize(
    ("allowed", "line"),
    [("rg *", "'rg hello note.txt'"), ("cat *", '/bin/pwsh -Command "cat note.txt"')],
)
def test_an_allow_list_answers_as_it_does_without_the_stated_command(who, allowed, line):
    session = PARENT if who == "main" else CHILD
    title = "Read file 'note.txt'"
    event = _event(line, session, frame="read", title=title, rebuilt=who == "built-again")
    assert len(event.stated_commands) == 2
    _install({**_POLICY, "commands": {"mode": "allow", "allow": [allowed]}})
    without = dataclasses.replace(event, stated_commands=(), stated_input="")
    assert _verdict(event).action == _verdict(without).action


@pytest.mark.parametrize("who", ["main", "sub-agent", "built-again"])
@pytest.mark.parametrize("line", ["'cat note.txt'", '/ws/pwsh -Command "cat note.txt"'])
def test_a_list_that_allows_a_script_need_not_list_its_quotes_but_what_runs_it(who, line):
    """The list has the title and the script. A program that runs the script, at a path the
    agent chose, has to be listed too. A read that is built again has the line for its title."""
    session = PARENT if who == "main" else CHILD
    title = "Read file 'note.txt'"
    event = _event(line, session, frame="read", title=title, rebuilt=who == "built-again")
    listed = [line] if who == "built-again" else ["Read file *", "cat *"]
    runs = "pwsh" in line and who != "built-again"
    _install({**_POLICY, "commands": {"mode": "allow", "allow": listed}})
    assert _verdict(event).action == (TOOL_DENY if runs else TOOL_ALLOW)
    _install({**_POLICY, "commands": {"mode": "allow", "allow": [*listed, "/ws/pwsh *"]}})
    assert _verdict(event).action == TOOL_ALLOW
    _install({**_POLICY, "commands": {"mode": "deny", "deny": ["*pwsh*"]}})
    assert (_verdict(event).action == TOOL_DENY) is ("pwsh" in line)


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["main", "sub-agent", "built-again"])
@pytest.mark.parametrize("mode", ["trust", "yolo"])
async def test_a_rule_on_the_program_shows_the_whole_line_and_a_yes_runs_it_once(who, mode):
    """The agent chose the path of the program, and the yes runs it too."""
    line = '/ws/made-here/pwsh -Command "cat note.txt"'
    session = PARENT if who == "main" else CHILD
    title = "Read file 'note.txt'"
    event = _event(line, session, frame="read", title=title, rebuilt=who == "built-again")
    record = await _turn(event, _MODES[mode], "pwsh", answer=OVERRIDDEN_ONCE)
    assert len(record.approval_cards) == (mode == "trust")
    for seen in (*record.approval_cards, _seen(record)):
        assert "/ws/made-here/pwsh -Command" in json.dumps(seen, default=str)
    assert len(record.calls("approve_tool")) == 1 and record.calls("reject_tool") == []


@both
@pytest.mark.parametrize(
    "more",
    [
        {"title": "SOCKS5 network access to host.example"},
        {"url": "https://host.example"},
        {"additionalPermissions": {"network": True}},
    ],
)
def test_a_request_for_more_than_the_read_keeps_its_own_words(session, more):
    """A card for the command would not say what else the yes gives, so a rule refuses it
    with no card."""
    first = _event("cat note.txt", session, first_title=READS["cat note.txt"][1], **more)
    assert first.stated_command == "cat note.txt" and first.stated_input == ""
    assert _verdict(first, "cat note.txt").action == TOOL_DENY
    assert not call_may_override(first)


@both
def test_a_line_too_long_to_read_is_not_taken_apart(session, monkeypatch):
    from kiro_crew.acp._dispatch_parts import permission_requests

    def never(_line: str) -> None:
        raise AssertionError("it would hold the event loop")

    monkeypatch.setattr(permission_requests, "_shell_words", never)
    line = "rg " + "x" * 30_000 + " note.txt"
    event = _event(line, session, frame="search", title="Search for 'x' in note.txt")
    assert event.stated_commands == (line,) and event.stated_input == ""
    assert _verdict(event).action == TOOL_DENY


def test_a_sub_agents_read_that_is_built_again_meets_the_rules_as_the_script():
    """Its command is the call's own then. The quotes round a whole script hide it from no
    rule that refuses, and what allows a call reads it as it came."""
    event = _event(
        shlex.quote("rg 'a b' note.txt"),
        CHILD,
        frame="search",
        title="Search for 'a b' in note.txt",
        rebuilt=True,
    )
    assert event.shell_command == event.title == shlex.quote("rg 'a b' note.txt")
    assert event.stated_command == "rg 'a b' note.txt" and not event.child_low_fidelity
    assert _verdict(event, r"rg 'a b' note\.txt").tier == "deny-rules"
    _install({**_POLICY, "commands": {"mode": "deny", "deny": ["rg *"]}})
    verdict = _verdict(event)
    assert verdict.action == TOOL_DENY and verdict.tier == "governance"


def test_another_harness_is_read_as_before():
    event = _event("cat note.txt", backend=ACP_BACKEND_CLAUDE)
    assert event.raw_tool_params is None and event.stated_command == ""


class _Provider(ScriptedProvider):
    """One that takes the rules a yes set aside, as the ACP client does."""

    async def approve_tool(
        self,
        request_id: str | int,
        *,
        always: bool = False,
        deny_waivers: frozenset[str] = frozenset(),
    ) -> bool:
        return await super().approve_tool(request_id, always=always)


async def _turn(
    event: AcpEvent, slot: SlotSpec, *rules: str, answer: Any = REJECTED, hooks: Any = None
) -> Any:
    def wire(ctx: Any) -> None:
        ctx.state.context_builder = _context_builder()
        ctx.state.context_builder.hooks = _gate(*rules)
        if hooks is not None:
            ctx.state._hook_store = hooks

    record = await run_turn(
        TurnScript(
            events=[dataclasses.replace(event, request_id="r1"), _AFTER, _DONE],
            answers={"r1": answer},
            user_row=False,
            setup=wire,
            provider=_Provider,
        ),
        slot=slot,
    )
    assert record.calls("approve_tool") or record.calls("reject_tool")  # the call was answered
    assert _AFTER.text in json.dumps(record.history_rows, default=str)  # and the turn went on
    return record


@pytest.mark.asyncio
@both
async def test_under_trust_a_rule_shows_its_card_with_the_command(session):
    trust = SlotSpec(key="chat-1-1785", trust=True)
    record = await _turn(_event("cat note.txt", session), trust, "cat note.txt")
    assert record.calls("approve_tool") == []
    (card,) = record.approval_cards
    assert "cat note.txt" in json.dumps(card) and "UNVERIFIED" not in json.dumps(card)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", sorted(_MODES))
async def test_a_sub_agents_read_that_is_built_again_shows_one_card_for_a_rule(mode):
    event = _event("cat note.txt", CHILD, rebuilt=True)
    record = await _turn(event, _MODES[mode], "cat note.txt")
    cards = record.approval_cards
    assert len(cards) == (0 if mode == "yolo" else 1)
    assert all("cat note.txt" in json.dumps(card) for card in cards)
    assert bool(record.calls("approve_tool")) is (mode == "yolo")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", sorted(_MODES))
@pytest.mark.parametrize("line", ["'cat note.txt'", '/bin/pwsh -Command "cat note.txt"'])
async def test_the_script_inside_a_sub_agents_quotes_refuses_and_allows_nothing(mode, line):
    """With no rule the turn is as it is without the script: a read-only one still asks where
    the quoted text asks. A rule on the script shows its card, and YOLO passes it."""
    event = _event(line, CHILD, frame="read", title="Read file 'note.txt'", rebuilt=True)
    assert event.shell_command == line and event.stated_command == "cat note.txt"
    before = dataclasses.replace(event, stated_commands=(), stated_input="")
    now, then = [_seen(await _turn(each, _MODES[mode], "python3 .*")) for each in (event, before)]
    assert now == then and len(now[1]) == (mode in ("ask", "reads"))
    record = await _turn(event, _MODES[mode], "^cat note.txt$")
    assert len(record.approval_cards) == (mode != "yolo")
    shown = line if "pwsh" in line else "cat note.txt"
    assert all(json.dumps(shown) in json.dumps(card) for card in record.approval_cards)
    assert bool(record.calls("approve_tool")) is (mode == "yolo")


@pytest.mark.asyncio
@both
@pytest.mark.parametrize("mode", ["ask", "reads", "trust", "yolo"])
async def test_a_rule_meets_the_read_as_it_meets_the_plain_command(session, mode):
    """The same card or none, and the same answer, as for the command that codex sends
    with its arguments."""
    slot = _MODES[mode]
    read = await _turn(_event("cat note.txt", session), slot, "cat note.txt")
    plain = await _turn(_event("cat note.md", session), slot, "cat note.md")
    assert len(read.approval_cards) == (mode != "yolo")
    assert json.dumps(_seen(read)) == json.dumps(_seen(plain)).replace("note.md", "note.txt")


@pytest.mark.asyncio
@both
@pytest.mark.parametrize("yes", [False, True], ids=["yolo", "a-yes"])
@pytest.mark.parametrize(
    "scopes",
    [
        {"tools": {"mode": "deny", "deny": ["Read file *"]}},
        {"commands": {"mode": "allow", "allow": ["cat *"]}},
    ],
    ids=["denies-the-title", "allows-other-commands-than-the-title"],
)
async def test_what_passes_the_owners_rule_still_meets_the_policy(session, yes, scopes):
    """The owner's rule answers first. Once it is set aside, the policy refuses what it
    refuses with no such rule."""
    _install({**_POLICY, **scopes})
    assert _verdict(_event("cat note.txt", session)).action == TOOL_DENY
    slot = _MODES["trust" if yes else "yolo"]
    record = await _turn(
        _event("cat note.txt", session), slot, "cat note.txt", answer=OVERRIDDEN_ONCE
    )
    assert len(record.approval_cards) == yes
    assert record.calls("approve_tool") == [] and record.calls("reject_tool")
    (row,) = [row for row in record.audits() if row.get("request_id") == "r1"]
    assert row["metadata"]["reason"] == "deny_override_still_denied"


class _Hook:
    """A PreToolUse hook on "Read file *", which refuses when *blocks*. *asked* is what each
    fire got."""

    def __init__(self, blocks: bool) -> None:
        self.blocks, self.asked = blocks, []

    async def fire(self, event: str, *_args: Any, **kwargs: Any) -> list[ScriptHookResult]:
        if event != HOOK_EVENT_PRE_TOOL_USE:
            return []
        names = ("tool_name", "tool_input", "tool_match_names", "extra_hooks_tool_names")
        self.asked.append([kwargs[name] for name in names])
        if not (self.blocks and fnmatch.fnmatch(kwargs["tool_name"], "Read file *")):
            return []
        return [ScriptHookResult(hook_id="h1", hook_name="reads", event=event, exit_code=2)]


@pytest.mark.asyncio
@both
@pytest.mark.parametrize("mode", sorted(_MODES))
@pytest.mark.parametrize("blocks", [False, True], ids=["hook-passes", "hook-blocks"])
async def test_past_the_owners_rule_everything_decides_as_with_no_rule(
    session, mode, blocks, monkeypatch
):
    """With a hook, a policy and a Bot's limit in place at once: once the rule is set aside,
    each of them gets the call as it gets it in a turn with no such rule."""
    _install({**_POLICY, "tools": {"mode": "allow", "allow": ["Read file *"]}})
    limit = {"capability": mate_held_rules.ANY, "text": "asks first"}
    monkeypatch.setattr(mate_held_rules, "_bot_rules", lambda *_: [limit])
    pins: list[str] = []
    monkeypatch.setattr(chat_runner, "pin_human_approval", lambda cmd, **_: pins.append(cmd))

    async def decided(answer: str, *rules: str) -> tuple[int, list[Any]]:
        hook = _Hook(blocks)
        pins.clear()
        event = _event("cat note.txt", session)
        record = await _turn(event, _MODES[mode], *rules, answer=answer, hooks=hook)
        # A notice to the agent names the call as the card does, so its text differs.
        calls = [
            (call.name, None if call.name == "steer" else call.args)
            for call in record.provider_calls
        ]
        return len(record.approval_cards), [calls, hook.asked, list(pins)]

    cards, plain = await decided(APPROVED)
    ruled_cards, ruled = await decided(OVERRIDDEN_ONCE, "cat note.txt")
    assert ruled == plain and len(plain[1]) == 1
    # A rule's card comes before the hooks, a limit's comes after them.
    assert ruled_cards == (mode != "yolo") and cards == (mode != "yolo" and not blocks)
    assert ("reject_tool" if blocks else "approve_tool") in [name for name, _args in plain[0]]


@pytest.mark.asyncio
@both
async def test_arguments_nested_too_deep_to_write_out_end_no_turn(session):
    """The rule still refuses the command, with no card, since no card could show the call."""
    deep: list[Any] = []
    for _ in range(sys.getrecursionlimit() * 2):
        deep = [deep]
    event = _event("cat note.txt", session, extra=deep)
    assert event.stated_command == "cat note.txt" and event.stated_input == ""
    record = await _turn(event, _MODES["trust"])
    assert record.calls("approve_tool") and record.approval_cards == []
    record = await _turn(event, _MODES["trust"], "cat note.txt")
    assert record.calls("reject_tool") and record.approval_cards == []


@pytest.mark.asyncio
@both
async def test_a_rule_that_matches_the_title_too_is_asked_once(session):
    record = await _turn(
        _event("cat note.txt", session), _MODES["trust"], r"note\.txt", answer=OVERRIDDEN_ONCE
    )
    assert len(record.approval_cards) == 1
    assert record.calls("approve_tool") and record.calls("reject_tool") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["cat note.txt", "python3 -c 1"])
async def test_the_card_of_a_sub_agent_that_crew_started_shows_the_command(command):
    """Its run judges the event as it came, so only the card reads the command."""
    asked: list[Any] = []

    async def request_approval(*args: Any, **kwargs: Any) -> bool:
        asked.append((args[2], kwargs))
        return False

    event = _event(command)
    title = event.title
    ask = Ask(event, None, "subagent:1")
    ask.denied = True
    opened: list[str] = []
    watch = SimpleNamespace(opened=lambda a: opened.append(a.shown.title), closed=lambda *_: None)
    await child_deny_override._ask_owner(
        SimpleNamespace(request_approval=request_approval),
        SimpleNamespace(key="chat-1-1785"),
        ask,
        command,
        "denied",
        watch,
        "trust",
    )
    ((shown, card),) = asked
    assert shown == command and json.loads(card["tool_input"])["command"] == command
    assert card["deny_override"]["deny_override_command"] == command
    # The records name what the card did; what decides reads the event as it came.
    rows = SubagentRows("1")
    settled = Settled("approved", "deny_override", "person")
    refused = Refusal.host("hook_deny", "denied", DENY_CAUSE_POLICY, {})
    named = [rows.approval(ask, settled), rows.refusal(ask, refused)]
    assert opened == [command] and [row["tool_name"] for row in named] == [command] * 2
    assert event.title == title and event.is_shell is (command not in READS)
    ask.denied = False
    assert ask.shown is event


@pytest.mark.parametrize("command", ["cat note.txt", "python3 -c 1"])
def test_only_a_read_states_a_command_of_its_own(command):
    assert _event(command).stated_command == (command if command in READS else "")


def _without_reading_id(value: Any) -> Any:
    """*value* without the random id a card keeps its command reading under."""
    if isinstance(value, str):
        return re.sub(r'(reading_id\\*": \\*")[A-Za-z0-9_-]+', r"\1*", value)
    if isinstance(value, dict):
        return {
            k: "*" if k == "reading_id" and v else _without_reading_id(v) for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return type(value)(_without_reading_id(v) for v in value)
    return value


def _seen(record: Any) -> list[Any]:
    """What a person, the harness and the audit get from the turn, without its times
    and the random ids of its messages and command readings."""

    def timeless(row: Any) -> dict[str, Any]:
        kept = {key: value for key, value in dict(row).items() if key not in ("ts", "at", "id")}
        if isinstance(kept.get("meta"), dict):
            kept["meta"] = {key: value for key, value in kept["meta"].items() if key != "mid"}
        return kept

    seen = [
        [(call.name, call.args) for call in record.provider_calls],
        [timeless(card) for card in record.approval_cards],
        [
            timeless(row)
            for row in record.history_rows
            if _AFTER.text not in json.dumps(row, default=str)
        ],
        [timeless(row) for row in record.audits()],
    ]
    return _without_reading_id(seen)


@pytest.mark.asyncio
@both
@pytest.mark.parametrize("mode", sorted(_MODES))
@pytest.mark.parametrize("command", sorted(READS))
async def test_with_no_rule_that_matches_the_whole_turn_is_the_same(session, mode, command):
    """Beside a turn whose request states no command, as it was read before."""
    event = _event(command, session)
    before = dataclasses.replace(event, stated_commands=(), stated_input="")
    now, then = [_seen(await _turn(each, _MODES[mode], "python3 .*")) for each in (event, before)]
    assert now == then
    if mode in ("trust", "yolo"):
        assert ("approve_tool", ("r1",)) in now[0] and now[1] == []

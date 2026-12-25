"""A session record that exists but cannot be read.

For a session that may carry an MCP selection (``worker_mcp_selection.may_carry_selection``:
a sub-agent run, a workflow or task-runner step, or a session whose record this process
read carrying one) its selection is unknown: ``session_scope`` and ``starter_scope``
raise ``SelectionUnreadable`` instead of answering no selection, which is every server.
Pinned with the Runtime Fabric on, for each reader of the selection: the tool gate
refuses every call that names a server, the spec projection raises, a KAS start is
refused, a grant writes nothing, the starter ceiling is unknown, and the turn's
``[WORKER MCP]`` block is left out without failing the turn. A session not known to
carry one (a person's own chat, which never does) reads no selection, as with the
switch off: nothing is refused. A missing record is still no selection, and with the
fabric off nothing is read and nothing is refused. The grant routes and
``worker_capabilities`` pin their answers in their own suites.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from kiro_crew import execution_context, mcp_grant_record
from kiro_crew import worker_mcp_selection as sel
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef, bind_session_execution
from kiro_crew.hooks import TOOL_DENY, HookManager, ToolCall

KEY = "dashboard:narrowed-worker"
GRANTER = "dashboard:conductor"
#: A person's own chat: a tab no session created, whose record carries no selection.
OWNER = "dashboard:chat-1"
WORKER = "kirocrew-worker"
_SPEC = {
    "name": "kirocrew",
    "tools": ["@kirocrew-core", "@slack", "@puppeteer"],
    "mcpServers": {"kirocrew-core": {}, "slack": {}, "puppeteer": {}},
}


def _bind(key: str, selection: Any, *, bare: bool = False) -> None:
    bind_session_execution(
        key,
        ExecutionContext(
            None,
            MemoryStoreRef("default"),
            "template",
            "kirocrew",
            mcp_selection=selection,
            mcp_bare=bare,
        ),
    )


def _read(key: str) -> None:
    """Read *key*'s selection while its record reads, as a start or a turn does first."""
    sel.session_scope(key)


def _damage(key: str) -> None:
    """Break the transcript's first line, the one the record is read from."""
    from kiro_crew.history import ConversationLog

    path = ConversationLog()._path(key)
    data = path.read_bytes()
    path.write_bytes(b"\xff\xfe{damaged" + data[data.index(b"\n") :])


def _judge(server: str, key: str = KEY):
    return HookManager().judge(
        ToolCall(title="call", mcp_server=server, mcp_tool="go"), session_key=key
    )


@pytest.fixture
def broken(monkeypatch):
    """Session keys whose record read raises, as an unreadable first line does."""
    keys: set[str] = set()
    calls: list[str] = []
    real = execution_context.read_session_execution

    def read(key: str, **kw: Any) -> Any:
        calls.append(key)
        if key in keys:
            raise execution_context._unavailable("session record is unreadable")
        return real(key, **kw)

    monkeypatch.setattr(execution_context, "read_session_execution", read)
    return keys, calls


# ── with the Runtime Fabric on ───────────────────────────────────────────────


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_damaged_record_refuses_every_call_naming_a_server() -> None:
    _bind(KEY, ("slack",))
    assert _judge("slack").tier != "mcp-not-given"
    _damage(KEY)

    for server in ("puppeteer", "slack", "kirocrew-core"):
        verdict = _judge(server)
        assert (verdict.action, verdict.tier) == (TOOL_DENY, "mcp-not-given"), server
        assert verdict.reason.startswith(f"{sel.UNREADABLE_CODE}: {server} was refused"), server
        assert verdict.security_deny is False


@pytest.mark.usefixtures("runtime_fabric_on")
def test_every_scope_reader_raises_for_a_record_that_cannot_be_read(broken, caplog) -> None:
    keys, _calls = broken
    _bind(KEY, ("slack",))
    _read(KEY)
    keys.add(KEY)

    with caplog.at_level(logging.WARNING, logger=sel.__name__):
        for reader in (sel.session_scope, sel.starter_scope):
            with pytest.raises(sel.SelectionUnreadable) as raised:
                reader(KEY)
            assert raised.value.code == sel.UNREADABLE_CODE
            assert isinstance(raised.value, sel.SelectionRefused)
        with pytest.raises(sel.SelectionUnreadable):
            sel.narrowed_for_session(dict(_SPEC), KEY)
        # Claude's strict flag is read off it: no selection would drop the restriction.
        with pytest.raises(sel.SelectionUnreadable):
            sel.guard_scope(KEY)
    assert any("unreadable for its MCP selection" in r.getMessage() for r in caplog.records)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_the_starter_of_a_session_is_unknown_when_its_record_cannot_be_read(
    broken, monkeypatch
) -> None:
    from kiro_crew import history, subagent_persistence

    keys, _calls = broken
    _bind(GRANTER, ())
    monkeypatch.setattr(subagent_persistence, "read_state", lambda run: {"parent_session": GRANTER})
    assert sel.starter_ceiling("subagent:r1") == ((), False)
    keys.add(GRANTER)
    with pytest.raises(sel.SelectionUnreadable):
        sel.starter_ceiling("subagent:r1")

    def unreadable_state(run: str) -> Any:
        raise OSError("state.json is unreadable")

    monkeypatch.setattr(subagent_persistence, "read_state", unreadable_state)
    with pytest.raises(sel.SelectionUnreadable):
        sel.starter_ceiling("subagent:r1")
    monkeypatch.setattr(
        history.ConversationLog, "get_metadata_status", lambda self, key: ({}, False)
    )
    with pytest.raises(sel.SelectionUnreadable):
        sel.starter_ceiling(KEY)
    # A starter that was never recorded is still none.
    monkeypatch.setattr(
        history.ConversationLog, "get_metadata_status", lambda self, key: ({}, True)
    )
    assert sel.starter_ceiling(KEY) is None


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_grant_from_a_granter_whose_record_cannot_be_read_writes_nothing(broken) -> None:
    keys, _calls = broken
    _bind(KEY, ())
    _bind(GRANTER, ("slack",))
    _read(GRANTER)
    before = execution_context.read_session_execution(KEY)
    keys.add(GRANTER)

    with pytest.raises(sel.SelectionUnreadable):
        mcp_grant_record.grant(
            KEY, ("puppeteer",), granter=GRANTER, backend="kas", spec_of=lambda _r: dict(_SPEC)
        )

    assert execution_context.read_session_execution(KEY) == before


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_kas_start_on_a_record_that_cannot_be_read_is_refused(broken, tmp_path) -> None:
    from kiro_crew.acp.harness import harness_for
    from kiro_crew.acp.session_handle import AcpAgentUnavailable
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    keys, _calls = broken
    _bind(KEY, ())
    _read(KEY)
    keys.add(KEY)

    with pytest.raises(AcpAgentUnavailable, match="cannot be read"):
        asyncio.run(
            harness_for(ACP_BACKEND_KAS).session_extras(
                WORKER, work_dir=str(tmp_path), session_key=KEY
            )
        )


@pytest.mark.usefixtures("runtime_fabric_on")
def test_the_worker_block_is_left_out_and_the_turn_goes_on(broken, tmp_path, monkeypatch) -> None:
    from kiro_crew import fabric_worker_mcp
    from kiro_crew.context import ContextBuilder
    from kiro_crew.context_assembly import worker_mcp
    from kiro_crew.memory import MemoryStore

    keys, _calls = broken
    _bind(KEY, ())
    _read(KEY)
    keys.add(KEY)
    builder = ContextBuilder(memory=MemoryStore(workspace=tmp_path / "ws"))

    assert worker_mcp.turn_block(builder, KEY, WORKER, rebuilt=True) == ""
    # The rows read, then the record stops reading before the block is worded.
    monkeypatch.setattr(
        fabric_worker_mcp, "_not_given", lambda *_a: ((("puppeteer", "puppeteer"),), 0)
    )
    assert worker_mcp.turn_block(builder, KEY, WORKER, rebuilt=True) == ""


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "key",
    ["subagent:r9", "wf:run1:step1", "wf-pool:run1:w1", "taskrunner:run1"],
    ids=["sub-agent", "workflow", "warm-pool", "task-runner"],
)
def test_a_session_only_automation_starts_is_refused_unread_before_any_read(broken, key) -> None:
    keys, calls = broken
    keys.add(key)

    assert sel.may_carry_selection(key)
    with pytest.raises(sel.SelectionUnreadable):
        sel.session_scope(key)
    assert (sel.gate_refusal(key, "kirocrew-cron") or "").startswith(sel.UNREADABLE_CODE)
    assert key in calls


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    ("key", "selection", "bare"),
    [
        ("dashboard:chat-2", (), False),
        ("dashboard:chat-3", ("slack",), False),
        ("cron:job1", (), True),
    ],
    ids=["worker-default", "narrowed-or-fork", "bare-step"],
)
def test_a_session_read_carrying_a_selection_is_refused_once_unread(
    broken, key, selection, bare
) -> None:
    """A worker another session opened, a fork that inherits its selection, a record
    that keeps nothing: each was read carrying one, so an unreadable record is unknown."""
    keys, _calls = broken
    _bind(key, selection, bare=bare)
    assert not sel.may_carry_selection(key)
    _read(key)
    keys.add(key)

    assert sel.may_carry_selection(key)
    with pytest.raises(sel.SelectionUnreadable):
        sel.session_scope(key)
    with pytest.raises(sel.SelectionUnreadable):
        sel.starter_scope(key)
    for server in ("kirocrew-cron", "kirocrew-core"):
        assert (sel.gate_refusal(key, server) or "").startswith(sel.UNREADABLE_CODE), server


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("read_first", [True, False], ids=["read-before", "never-read"])
def test_a_persons_own_chat_whose_record_cannot_be_read_refuses_nothing(
    broken, caplog, read_first
) -> None:
    """It never carries a selection, so an unreadable record is no selection, as on main:
    no call is refused, no reader raises and a spec is projected whole."""
    keys, _calls = broken
    _bind(OWNER, None)
    if read_first:
        _read(OWNER)
    keys.add(OWNER)
    spec = dict(_SPEC)

    assert not sel.may_carry_selection(OWNER)
    with caplog.at_level(logging.WARNING, logger=sel.__name__):
        assert sel.session_scope(OWNER) == (None, False)
        assert sel.starter_scope(OWNER) == (None, False)
    assert sel.narrowed_for_session(spec, OWNER) is spec
    for server in ("kirocrew-cron", "slack", "kirocrew-core"):
        assert sel.gate_refusal(OWNER, server) is None, server
        assert _judge(server, OWNER).tier != "mcp-not-given", server
    assert any("not known to carry an MCP selection" in r.getMessage() for r in caplog.records)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_the_sessions_read_carrying_a_selection_are_bounded_oldest_out(monkeypatch) -> None:
    monkeypatch.setattr(sel, "_MAX_SEEN_SELECTED", 2)
    for key in ("dashboard:w1", "dashboard:w2", "dashboard:w3"):
        _bind(key, ())
        _read(key)

    assert [
        sel.may_carry_selection(k) for k in ("dashboard:w1", "dashboard:w2", "dashboard:w3")
    ] == [
        False,
        True,
        True,
    ]


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_damaged_record_of_a_persons_own_chat_refuses_no_call() -> None:
    """The first line of the chat's transcript damaged mid-turn, as on the test box."""
    _bind(OWNER, None)
    assert _judge("kirocrew-cron", OWNER).tier != "mcp-not-given"
    _damage(OWNER)

    for server in ("kirocrew-cron", "slack", "puppeteer"):
        assert _judge(server, OWNER).tier != "mcp-not-given", server


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_persons_own_granter_whose_record_cannot_be_read_fences_nothing(broken) -> None:
    """A grant from a person's own chat is fenced by every server it holds, read or not."""
    keys, _calls = broken
    _bind(KEY, ())
    _bind(OWNER, None)
    _read(OWNER)
    keys.add(OWNER)

    mcp_grant_record.grant(
        KEY, ("puppeteer",), granter=OWNER, backend="kas", spec_of=lambda _r: dict(_SPEC)
    )

    assert sel.selection_of(execution_context.read_session_execution(KEY)) == ("puppeteer",)


class _Projected(Exception):
    """Raised where a KAS start projects its spec, once the selection is read."""


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_kas_start_of_a_persons_own_chat_projects_every_server_unread(
    broken, tmp_path, monkeypatch
) -> None:
    from kiro_crew.acp.harness import harness_for, kas_projection
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    keys, _calls = broken
    _bind(OWNER, None)
    keys.add(OWNER)
    seen: list[Any] = []

    def project(request: Any) -> Any:
        seen.append(request.mcp_scope)
        raise _Projected

    monkeypatch.setattr(kas_projection, "project", project)

    with pytest.raises(_Projected):
        asyncio.run(
            harness_for(ACP_BACKEND_KAS).session_extras(
                WORKER, work_dir=str(tmp_path), session_key=OWNER
            )
        )
    assert seen == [(None, False)]


# ── a missing record, and the Runtime Fabric off ─────────────────────────────


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_missing_record_is_still_no_selection() -> None:
    spec = dict(_SPEC)

    assert sel.session_scope("dashboard:never-bound") == (None, False)
    assert sel.starter_scope("dashboard:never-bound") == (None, False)
    assert sel.narrowed_for_session(spec, "dashboard:never-bound") is spec
    assert sel.gate_refusal("dashboard:never-bound", "puppeteer") is None


def test_off_nothing_is_read_and_nothing_is_refused(broken, monkeypatch) -> None:
    keys, calls = broken
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    keys.add(KEY)
    spec = dict(_SPEC)

    assert sel.session_scope(KEY) == (None, False)
    assert sel.starter_scope(KEY) == (None, False)
    assert sel.narrowed_for_session(spec, KEY) is spec
    assert sel.gate_refusal(KEY, "puppeteer") is None
    assert _judge("puppeteer").tier != "mcp-not-given"
    assert KEY not in calls


def test_the_refusal_names_the_code_and_says_the_record_cannot_be_read() -> None:
    exc = sel.SelectionUnreadable(KEY)

    assert exc.code == sel.UNREADABLE_CODE == "mcp_selection_unreadable"
    assert KEY in str(exc) and "cannot be read" in str(exc)
    # A ValueError, so the readers that answer a failed record read with 409 (the
    # ``worker_capabilities`` route) answer this one the same way.
    assert isinstance(exc, ValueError)

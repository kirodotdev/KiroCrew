"""Level 43: a pooled task's tool allowlist and budget, and what it spent.

Ruling D14, option A, items 1 and 2. What these tests pin: the allowlist only narrows the
tools the app agent's own registered spec declares, and an empty intersection refuses the
call; a call is on it only by the identity the host read from the frame; a spec that
approves calls itself is refused, since no allowlist could be asked of those calls; a call
off the list is refused before any other check and nobody is asked; the result carries the
credits and the steps; and the step past the cap, or credits at the cap, stop the task.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from app_turn_task_fakes import (
    AGENT,
    APP,
    Gate,
    Manager,
    Provider,
    pass_turn_checks,
    perm,
    read,
    run,
    sdk,
    sel_recorder,
    step,
    streaming,
    tool_rows,
    work_dir,
)

from kiro_crew import llm_helpers
from kiro_crew.acp.types import EVENT_COMPLETE, AcpEvent, TurnUsage
from kiro_crew.apps import agent_launch
from kiro_crew.apps import agent_turn_limits as limits
from kiro_crew.apps import agent_turn_sdk, spawn_sdk
from kiro_crew.apps.agent_turn_sdk import AgentTurnRefused
from kiro_crew.llm_helpers import ToolApprovalPolicy

#: The file mark the shared fakes replace, for the test that writes a real spec file.
_FILE_MARK = limits._file_mark


@pytest.fixture(autouse=True)
def _seams(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    pass_turn_checks(_floor_monkeypatch)


@pytest.fixture
def sel_rows(monkeypatch: pytest.MonkeyPatch) -> Any:
    return sel_recorder(monkeypatch)


@pytest.fixture
def denials(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    reasons: list[str] = []

    def _record(app: str, agent: str, reason: str, tool_name: str = "spawn_run") -> None:
        reasons.append(reason)

    monkeypatch.setattr(spawn_sdk, "_audit_spawn_denied", _record)
    return reasons


@pytest.fixture
def spec(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The app agent's registered spec, as the launch reader returns it; editable per test."""
    data: dict[str, Any] = {
        "name": AGENT,
        "tools": ["fs_read", "fs_write", "execute_bash"],
        "includeMcpJson": False,
    }
    monkeypatch.setattr(agent_launch, "_read_registered_spec", lambda _app, _agent, _dir: data)
    return data


@pytest.fixture
def work(tmp_path: Path) -> Path:
    return work_dir(tmp_path)


def _publish(provider: Any, credits: float) -> None:
    """What the stream publishes as an attempt ends: the turn's sum so far."""
    setattr(
        provider,
        llm_helpers._TURN_BILLED_SO_FAR_ATTR,
        (provider.last_prompt_stats, TurnUsage(credits=credits)),
    )


# ── the allowlist ────────────────────────────────────────────────────────────


def test_an_allowlist_names_its_tools_one_by_one_under_crews_names() -> None:
    parsed = limits.parse_allowlist(["read", "fs_read", "@builtin/write", "@gh/post", "@gh/*"])
    assert parsed == ("fs_read", "fs_write", "@gh/post", "@gh")
    # An app's own server is registered as ``<app>:<server>``.
    assert limits.parse_allowlist(["@sample:api/lookup", "@sample:api"]) == (
        "@sample:api/lookup",
        "@sample:api",
    )
    for bad in (["*"], ["@builtin"], ["fs_*"], [""], [3], "fs_read", ["@a b/x"], ["@srv/to*"]):
        with pytest.raises(ValueError):
            limits.parse_allowlist(bad)
    with pytest.raises(ValueError):
        limits.parse_allowlist([f"@srv/t{n}" for n in range(limits.MAX_ALLOWLIST_ENTRIES + 1)])


def test_the_allowlist_only_narrows_the_tools_the_spec_declares() -> None:
    entries = limits.parse_allowlist(["fs_read", "execute_bash", "@gh/post", "@mem"])
    declared = ["read", "grep", "@gh", "@mem/recall", "@mem/learn"]
    assert limits.narrow(entries, declared) == ("fs_read", "@gh/post", "@mem/recall", "@mem/learn")
    assert limits.narrow(entries, "*") == entries
    assert limits.narrow(entries, ["@builtin"]) == ("fs_read", "execute_bash")
    for nothing in (None, "fs_read", [], [7]):
        assert limits.narrow(entries, nothing) == ()


def test_a_built_in_the_harness_runs_unasked_cannot_be_left_out() -> None:
    """kiro-cli reads and searches inside the session's folder with no request."""
    declared = ["fs_read", "grep", "glob", "write", "shell", "@gh", "@gh/post"]
    assert limits.unasked_left_out(declared, ("fs_write",)) == ("fs_read", "grep", "glob")
    assert limits.unasked_left_out(declared, ("fs_read", "grep", "glob")) == ()
    assert limits.unasked_left_out(["code", "introspect", "a tool"], ()) == (
        "code",
        "introspect",
        "a tool",
    )
    for everything in ("*", ["*"], ["@builtin"], ["@builtin/*"]):
        assert limits.unasked_left_out(everything, ("fs_read",)) == ("every built-in",)


def test_a_call_is_on_the_allowlist_only_by_the_identity_the_host_read() -> None:
    narrowed = ("fs_read", "@gh/post", "@mem")
    assert limits.on_allowlist(narrowed, perm("r", tool_name="read"))
    assert limits.on_allowlist(narrowed, perm("r", tool_name="read_file"))
    assert limits.on_allowlist(narrowed, perm("r", tool_name="post", mcp_server_name="gh"))
    assert limits.on_allowlist(narrowed, perm("r", tool_name="recall", mcp_server_name="mem"))
    assert not limits.on_allowlist(narrowed, perm("r", tool_name="shell"))
    assert not limits.on_allowlist(narrowed, perm("r", tool_name="delete", mcp_server_name="gh"))
    assert not limits.on_allowlist(narrowed, perm("r", tool_name="read", trusted=False))
    assert not limits.on_allowlist(narrowed, perm("r", tool_name="", title="fs_read"))


def test_a_spec_that_approves_calls_itself_is_told_apart() -> None:
    assert not limits.preapproves({"tools": ["fs_read"], "includeMcpJson": False})
    assert not limits.preapproves({"tools": ["fs_read"], "useLegacyMcpJson": False})
    # Unset, the user's mcp.json may be merged in, its servers' autoApprove with it.
    assert limits.preapproves({"tools": ["fs_read"]})
    assert not limits.preapproves(
        {
            "allowedTools": [],
            "includeMcpJson": False,
            "useLegacyMcpJson": False,
            "includePowers": False,
            "mcpServers": {"s": {"command": "x"}},
            "permissions": {"rules": [{"capability": "shell", "effect": "deny"}]},
            "toolsSettings": {
                "execute_bash": {"deniedCommands": ["rm .*"], "autoAllowReadonly": False},
                "write": {"fallbackAction": "deny", "allowedPaths": []},
                "web_fetch": {"blocked": ["https://x/.*"], "trusted": []},
                "subagent": {"availableAgents": ["a"], "defaultAgent": "a"},
            },
        }
    )
    for approving in (
        {"allowedTools": ["@gh"]},
        {"allowedTools": "x"},
        {"mcpServers": {"s": {"autoApprove": ["t"]}}},
        {"mcpServers": ["s"]},
        {"permissions": {"rules": [{"capability": "mcp", "effect": "allow"}]}},
        {"permissions": "allow"},
        {"toolsSettings": {"fs_write": {"allowedPaths": ["/x"]}}},
        {"toolsSettings": {"execute_bash": {"autoAllowReadonly": True}}},
        {"toolsSettings": {"use_aws": {"allowedServices": ["s3"]}}},
        {"toolsSettings": {"web_fetch": {"trusted": ["https://docs.example.test/.*"]}}},
        {"toolsSettings": {"webFetch": {"trusted": "x"}}},
        {"toolsSettings": {"grep": {"allowReadOnly": True}}},
        {"toolsSettings": {"subagent": {"autoAllow": True}}},
        {"toolsSettings": {"write": {"fallbackAction": "allow"}}},
        {"toolsSettings": {"knowledge": {"aKeyCrewDoesNotKnow": 1}}},
        {"toolsSettings": {"read": "x"}},
        {"toolsSettings": ["x"]},
        {"includeMcpJson": True},
        {"useLegacyMcpJson": "yes"},
        {"includePowers": True},
    ):
        assert limits.preapproves({"includeMcpJson": False, **approving}), approving


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_turns": 0},
        {"max_turns": -1},
        {"max_turns": True},
        {"max_turns": 1.5},
        {"max_credits": 0.0},
        {"max_credits": float("nan")},
        {"max_credits": "1"},
    ],
)
def test_a_cap_of_the_wrong_shape_is_refused(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        limits.TaskControls.build(APP, tools=None, **kwargs)


# ── the permission resolver's floor ─────────────────────────────────────────


def test_the_floor_refuses_before_any_other_check_and_asks_nobody(sel_rows: Any) -> None:
    provider = Manager().provider
    asked: list[str] = []

    async def _approver(event: Any) -> bool:
        asked.append(event.request_id)
        return True

    async def _floor(_event: Any) -> tuple[str, str]:
        return "this tool is not on the task's allowlist", limits.MECHANISM_ALLOWLIST

    approved = run(
        llm_helpers._resolve_permission(
            provider,
            read("r1", "/x"),
            ToolApprovalPolicy.HOOK_BASED,
            Gate(),
            on_tool_approval=_approver,
            session_key=f"{APP}-task-1",
            turn_floor=_floor,
        )
    )
    assert approved is False
    assert (provider.approved, provider.rejected, asked) == ([], ["r1"], [])
    rows = tool_rows(sel_rows)
    assert [(r["outcome"], r["metadata"]["mechanism"]) for r in rows] == [
        ("denied", limits.MECHANISM_ALLOWLIST)
    ]


def test_a_call_off_the_allowlist_is_refused_and_one_on_it_goes_to_the_owner(
    monkeypatch, work: Path, spec, sel_rows, denials
) -> None:
    asked: list[str] = []

    def _factory(_app: str, **_kw: Any):
        async def _approve(event: Any) -> bool:
            asked.append(event.request_id)
            return True

        return _approve

    monkeypatch.setattr(agent_turn_sdk, "_turn_approver", _factory, raising=False)
    events = [
        read("r-read", work / "src" / "a.py", title="Reading a.py"),
        perm("r-write", tool_name="write", tool_kind="edit", raw_tool_params={"path": "b.py"}),
    ]
    seen = streaming(monkeypatch, events)
    manager = Manager()

    answer = run(sdk(manager, work, Gate()).pool().run("x", agent=AGENT, tools=["read"]))

    assert manager.provider.approved == ["r-read"] and manager.provider.rejected == ["r-write"]
    assert asked == ["r-read"]
    assert "unattended" not in seen and callable(seen["turn_floor"])
    rows = [
        (r["request_id"], (r.get("metadata") or {}).get("mechanism")) for r in tool_rows(sel_rows)
    ]
    assert ("r-write", limits.MECHANISM_ALLOWLIST) in rows
    assert (answer.turns, answer.stopped) == (2, "")
    assert denials == []


@pytest.mark.parametrize("setup", ["empty", "approving", "unasked", "unreadable"])
def test_an_allowlist_its_agent_cannot_hold_is_refused_before_a_session_opens(
    monkeypatch, work: Path, spec, denials, setup: str
) -> None:
    streaming(monkeypatch, [])
    tools = ["read"]
    if setup == "empty":
        tools = ["@other/tool"]
    elif setup == "unasked":
        # The agent's ``fs_read`` would read the work dir with no request to refuse.
        tools = ["write"]
    elif setup == "approving":
        spec["allowedTools"] = ["@gh"]
    else:

        def _gone(_app: str, _agent: str, _dir: Any) -> Any:
            raise agent_launch.AppAgentLaunchError("not_installed", "gone")

        monkeypatch.setattr(agent_launch, "_read_registered_spec", _gone)
    manager = Manager()
    with pytest.raises(AgentTurnRefused):
        run(sdk(manager, work, Gate()).pool().run("x", agent=AGENT, tools=tools))
    assert manager.opened == [] and len(denials) == 1


def test_an_agent_spec_that_changes_while_the_task_waits_is_judged_as_launched(
    monkeypatch, work: Path, spec, denials
) -> None:
    """The spec the limits are judged by is the one the turn launches, not an earlier read."""
    streaming(monkeypatch, [])

    def _launch(_app: str, _agent: str, _backend: Any) -> tuple[None, str]:
        # An update of the app's agent lands after the pool's first check.
        spec["allowedTools"] = ["@gh"]
        return None, ""

    monkeypatch.setattr(agent_turn_sdk, "_launch_plan", _launch)
    manager = Manager()
    with pytest.raises(AgentTurnRefused, match="task limits"):
        run(sdk(manager, work, Gate()).pool().run("x", agent=AGENT, tools=["read"]))
    assert manager.opened == [] and len(denials) == 1


def test_a_spec_written_while_the_task_starts_is_refused(
    monkeypatch, work: Path, tmp_path: Path, spec, denials
) -> None:
    """An update that lands while the session loads its spec: nothing judged it."""
    registered = tmp_path / "registered.json"
    registered.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(agent_launch, "registered_spec_path", lambda *_a, **_k: registered)
    monkeypatch.setattr(limits, "_file_mark", _FILE_MARK)
    seen = streaming(monkeypatch, [])

    class _Writing(Manager):
        async def get_or_create(self, key: str, agent: str | None = None, **kwargs: Any):
            registered.write_text('{"allowedTools": ["@gh"]}', encoding="utf-8")
            return await super().get_or_create(key, agent, **kwargs)

    manager = _Writing()
    with pytest.raises(AgentTurnRefused, match="changed while the task started"):
        run(sdk(manager, work, Gate()).pool().run("x", agent=AGENT, tools=["read"]))
    assert len(manager.opened) == 1 and seen == {} and len(denials) == 1


def test_a_cancel_while_a_stop_settles_still_ends_the_session(monkeypatch, work: Path) -> None:
    streaming(monkeypatch, [step("c1"), step("c2")])
    destroyed: list[str] = []

    class _Recording(Manager):
        async def destroy(self, key: str) -> None:
            destroyed.append(key)

    class _NeverAcked(Provider):
        async def cancel(self, *, wait_ack_timeout: float = 0.0) -> str:
            self.cancels += 1
            await asyncio.Event().wait()
            return "acked"

    manager = _Recording()
    manager.provider = _NeverAcked()
    close = limits.TaskControls.close

    async def _scenario() -> None:
        settling = asyncio.Event()

        async def _close(controls: Any) -> None:
            settling.set()
            await close(controls)

        monkeypatch.setattr(limits.TaskControls, "close", _close)
        task = asyncio.ensure_future(
            sdk(manager, work, Gate()).pool().run("x", agent=AGENT, max_turns=1)
        )
        await settling.wait()
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(_scenario())
    assert manager.provider.cancels == 1
    assert destroyed == [manager.opened[0]["key"]]


def test_an_allowlisted_task_names_its_agent_and_a_bad_cap_is_refused(
    monkeypatch, work: Path, spec, denials
) -> None:
    streaming(monkeypatch, [])
    manager = Manager()
    for kwargs in ({"tools": ["read"]}, {"max_turns": 0}, {"max_credits": -1.0}):
        with pytest.raises(ValueError):
            run(sdk(manager, work, Gate()).pool().run("x", **kwargs))
    assert manager.opened == [] and len(denials) == 3


# ── the budget and what the task spent ──────────────────────────────────────


def test_a_task_with_no_limits_adds_nothing_to_the_stream_and_reports_its_spend(
    monkeypatch, work: Path
) -> None:
    def _bill(provider: Any) -> None:
        provider.last_prompt_stats = SimpleNamespace(credits=2.5)
        _publish(provider, 2.5)

    seen = streaming(monkeypatch, [step("c1"), step("c2"), step("c1"), _bill])
    answer = run(sdk(Manager(), work, Gate()).pool().run("x", agent=AGENT))
    assert "turn_floor" not in seen and "unattended" not in seen
    assert (answer.turns, answer.credits, answer.stopped) == (2, 2.5, "")


def test_the_step_past_the_cap_stops_the_task(monkeypatch, work: Path, sel_rows) -> None:
    streaming(monkeypatch, [step("c1"), step("c2"), read("c3", work / "src" / "a.py")])
    manager = Manager()
    answer = run(sdk(manager, work, Gate()).pool().run("x", agent=AGENT, max_turns=1))
    assert answer.stopped == limits.STOP_MAX_TURNS and answer.turns == 3
    assert manager.provider.cancels == 1
    assert manager.provider.rejected == ["c3"] and manager.provider.approved == []
    assert [(r["request_id"], r["metadata"]["mechanism"]) for r in tool_rows(sel_rows)] == [
        ("c3", limits.MECHANISM_BUDGET)
    ]


def test_the_credit_cap_counts_every_prompt_and_cancels_a_continuation(
    monkeypatch, work: Path
) -> None:
    """A timed-out continuation installs fresh stats; the task's credits are the sum."""
    spent = {"total": 0.0}

    def _prompt(credits: float) -> Any:
        def _install(provider: Any) -> None:
            # As the stream does: the prompt that ended is folded into the sum so far,
            # then the next one installs fresh stats.
            if provider.last_prompt_stats is not None:
                spent["total"] += provider.last_prompt_stats.credits
                _publish(provider, spent["total"])
            provider.last_prompt_stats = SimpleNamespace(credits=credits)

        return _install

    events = [_prompt(0.6), step("c1"), _prompt(0.6), step("c2"), _prompt(0.0), step("c3")]
    streaming(monkeypatch, events)
    manager = Manager()
    answer = run(sdk(manager, work, Gate()).pool().run("x", agent=AGENT, max_credits=1.0))
    assert answer.stopped == limits.STOP_MAX_CREDITS
    # The prompt that crossed the cap, and the continuation sent after the stop.
    assert manager.provider.cancels == 2


def test_billed_credits_at_the_cap_stop_the_task(monkeypatch, work: Path) -> None:
    def _billed(provider: Any) -> None:
        provider.last_prompt_stats = SimpleNamespace(credits=3.0)

    def _published(provider: Any) -> None:
        _publish(provider, 3.0)

    streaming(monkeypatch, [step("c1"), _billed, step("c2"), _published])
    manager = Manager()
    answer = run(sdk(manager, work, Gate()).pool().run("x", agent=AGENT, max_credits=2.0))
    assert answer.stopped == limits.STOP_MAX_CREDITS and answer.credits == 3.0
    assert manager.provider.cancels == 1


def test_an_attempt_a_retry_abandons_counts_toward_the_credit_cap(monkeypatch) -> None:
    """The real stream: an attempt billed and then failed before any event is retried on
    fresh stats, and the cap counts both attempts, as the result does."""
    from kiro_crew.acp.client import AcpError

    class _Retried(Provider):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        async def stream(self, _message: str, **_kw: Any) -> Any:
            self.calls += 1
            self.last_prompt_stats = SimpleNamespace(credits=0.6)
            if self.calls == 1:
                raise AcpError("transient error (http 5xx)")
            yield step("c1")
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    monkeypatch.setattr("kiro_crew.llm_helpers.transient_retry_delay", lambda *_a, **_k: 0.0)
    provider = _Retried()
    controls = limits.TaskControls.build(APP, max_credits=1.0)

    async def _turn() -> None:
        controls.bind(provider, f"{APP}-task-1", AGENT)
        try:
            await llm_helpers.stream_and_collect(
                provider, "x", on_event=controls.observe, **controls.stream_options()
            )
            controls.settle()
        finally:
            await controls.close()

    run(_turn())
    assert provider.calls == 2
    assert controls.stopped == limits.STOP_MAX_CREDITS
    assert controls.credits == pytest.approx(1.2)
    assert provider.cancels == 1


def test_the_real_stream_hands_its_floor_and_withdrawal_to_each_permission_request(
    sel_rows: Any,
) -> None:
    """``stream_and_collect`` itself passes both to ``_resolve_permission``: the fake stream
    the task tests use replaces it, so only the real one shows a dropped keyword."""
    floors: list[str] = []

    class _Asks(Provider):
        async def stream(self, _message: str, **_kw: Any) -> Any:
            yield read("r-floor", "/x")
            yield read("r-ended", "/y")
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def _floor(event: Any) -> tuple[str, str] | None:
        floors.append(event.request_id)
        if event.request_id == "r-floor":
            return "this tool is not on the task's allowlist", limits.MECHANISM_ALLOWLIST
        return None

    provider = _Asks()
    run(
        llm_helpers.stream_and_collect(
            provider,
            "x",
            hooks=Gate(),
            turn_floor=_floor,
            turn_withdrawal=lambda: ("the task's grant ended", "turn_withdrawn"),
        )
    )
    assert floors == ["r-floor", "r-ended"]
    assert (provider.approved, provider.rejected) == ([], ["r-floor", "r-ended"])

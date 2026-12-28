"""``ctx.members.run``'s unattended rung: an App's own ``turns.unattended`` list.

A member turn of an App whose installed grant holds ``turns.unattended`` runs a call on
that list unasked, with the checks a Crew API turn of the grant uses; every other call
goes to the owner's card (``apps/app_member_unattended.py``).
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import hooks as hooks_mod
from kiro_crew.acp.types import (
    EVENT_PERMISSION_REQUEST,
    EVENT_TOOL_CALL,
    AcpEvent,
)
from kiro_crew.apps import app_member_unattended as mu
from kiro_crew.dashboard import chat_runner, remote_credential_stops
from kiro_crew.hooks import HookManager, HooksConfig
from kiro_crew.llm_helpers import OUTCOME_REJECTED_TRANSPORT_FLOOR
from kiro_crew.testing.wait import async_wait_until, finished

APP = "worker-app"
GRANT = "lag_1"


def _run(coro: Any) -> Any:
    return asyncio.run(finished(coro, "the member turn's step"))


@pytest.fixture(name="world")
def world_fixture(monkeypatch) -> dict[str, Any]:
    """A listed tool, a permitting policy, a person nobody needs, and a SEL that records."""
    from kiro_crew import mate_held_rules, person_ask
    from kiro_crew.apps import crew_api_grant
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard import crew_api_unattended as cu
    from kiro_crew.dashboard import local_authorization as la

    world: dict[str, Any] = {
        "listed": (APP, "fs_read"),
        "permits": True,
        "preview": True,
        "held": False,
        "person": False,
        "confirm": False,
        "stopped": False,
        "writes": 0,
        "rows": [],
        "sel_fails": False,
        "hook": None,
        "hook_calls": 0,
        "on_row": lambda: None,
    }

    def _listed(grant_id: str, _event: Any, *, own_bots: bool = False) -> Any:
        assert grant_id == GRANT and own_bots is True
        return world["listed"]

    class _Sel:
        def log_tool_invocation(self, **row: Any) -> None:
            if world["sel_fails"]:
                raise OSError("disk full")
            world["rows"].append(row)
            world["on_row"]()

    async def _needs_person(_event: Any, **_kw: Any) -> bool:
        return world["person"]

    monkeypatch.setattr(cu, "listed_call", _listed)
    monkeypatch.setattr(cu, "_policy_permits", lambda: world["permits"])
    monkeypatch.setattr(cu, "_preview_on", lambda: world["preview"])
    monkeypatch.setattr(mate_held_rules, "call_is_held", lambda: world["held"])
    monkeypatch.setattr(person_ask, "needs_person", _needs_person)
    monkeypatch.setattr(
        chat_runner, "_operator_confirms_call", lambda _state, _event: world["confirm"]
    )
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Sel())
    monkeypatch.setattr(crew_api_grant, "record_writes", lambda _app: world["writes"])
    monkeypatch.setattr(crew_api_grant, "record_writer_active", lambda _app: False)
    store = SimpleNamespace(stopped_in_memory=lambda _gid: world["stopped"])
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)

    async def _hook(*_a: Any, **_kw: Any) -> str | None:
        world["hook_calls"] += 1
        return world["hook"]

    monkeypatch.setattr("kiro_crew.hooks.permission_pre_tool_block", _hook)
    return world


#: The confirm check itself, which the ``world`` fixture answers for.
_REAL_CONFIRMS = chat_runner._operator_confirms_call


def _rung(hooks: HookManager | None = None) -> mu.MemberUnattended:
    return mu.MemberUnattended(
        APP,
        GRANT,
        session_key="k",
        agent="scout",
        hooks=hooks or HookManager(),
        remote_mark=remote_credential_stops.count(),
    )


def _event(**kw: Any) -> Any:
    return SimpleNamespace(
        request_id="r1", tool_kind="read", title="fs_read", child_low_fidelity=False, **kw
    )


class _Owner:
    def __init__(self) -> None:
        self.asked: list[Any] = []

    async def __call__(self, event: Any) -> bool:
        self.asked.append(event)
        return False


def test_a_listed_call_runs_unasked_audited_first(world) -> None:
    owner = _Owner()
    rung = _rung()
    assert _run(rung.approver(owner)(_event())) is True
    assert owner.asked == []
    (row,) = world["rows"]
    assert row["outcome"] == "auto_approved" and row["critical"] is True
    assert row["tool_name"] == "fs_read" and row["source"] == "app_member"
    assert row["metadata"]["reason"] == "turns_unattended" and row["metadata"]["grant"] == GRANT
    # The transport's last check, under its lock, lets it through.
    assert rung.withdrawal() is None


def test_the_operator_confirm_check_runs_off_the_event_loop(world, monkeypatch) -> None:
    """After a degraded config load that check reads the config files on every call."""
    from kiro_crew.dashboard import chat_runner

    ran_on: list[int] = []

    def _confirms(_state: Any, _event: Any) -> bool:
        ran_on.append(threading.get_ident())
        return False

    monkeypatch.setattr(chat_runner, "_operator_confirms_call", _confirms)
    assert _run(_rung().approver(_Owner())(_event())) is True
    assert ran_on and threading.get_ident() not in ran_on


@pytest.mark.parametrize(
    "change",
    [
        {"listed": None},  # off the list, revoked, paused, App off: listed_call says no
        {"permits": False},
        {"held": True},
        {"person": True},
        {"confirm": True},
        {"sel_fails": True},
        {"hook": "blocked by the owner's hook"},
    ],
)
def test_every_other_call_asks_the_owner(world, change) -> None:
    world.update(change)
    owner = _Owner()
    rung = _rung()
    assert _run(rung.approver(owner)(_event())) is False
    assert len(owner.asked) == 1
    assert [r["outcome"] for r in world["rows"]] == []
    # Nothing this rung approved is in flight, so the transport check is a no-op.
    assert rung.withdrawal() is None


def test_a_sub_agent_call_whose_arguments_did_not_reach_the_host_asks(world) -> None:
    owner = _Owner()
    assert _run(_rung().approver(owner)(_event_low())) is False
    assert len(owner.asked) == 1


def _event_low() -> Any:
    return SimpleNamespace(
        request_id="r2", tool_kind="read", title="fs_read", child_low_fidelity=True
    )


def test_a_change_during_the_audit_withdraws_it_to_the_owner(world, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_unattended as cu

    # Read before the owner's hooks, before the audit row and after it.
    calls = iter([(APP, "fs_read"), (APP, "fs_read"), None])
    monkeypatch.setattr(cu, "listed_call", lambda _gid, _event, **_kw: next(calls))
    owner = _Owner()
    assert _run(_rung().approver(owner)(_event())) is False
    assert len(owner.asked) == 1
    assert [r["outcome"] for r in world["rows"]] == ["auto_approved", "auto_approve_declined"]


@pytest.mark.parametrize(
    "change", [{"stopped": True}, {"writes": 1}, {"permits": False}, {"preview": False}]
)
def test_a_revoke_or_app_change_after_the_last_read_withdraws_under_the_lock(world, change) -> None:
    rung = _rung()
    assert _run(rung.approver(_Owner())(_event())) is True
    world.update(change)
    assert rung.withdrawal() is not None


#: A listed call and the ``hooks.confirm_tools`` pattern that names it.
CONFIRMED = [
    pytest.param({"tool_name": "fs_write"}, "fs_write", id="built-in"),
    pytest.param({"tool_name": "list", "mcp_server_name": "tracker"}, "@tracker/*", id="mcp"),
    # Antigravity's id reaches the pattern only through the name it stands for.
    pytest.param(
        {"harness_tool_id": "antigravity#edit_file", "title": "Run edit_file?"},
        "fs_write",
        id="engine-own-id",
    ),
]


def _listed_event(call: dict[str, str]) -> Any:
    named = {"tool_name": "", "mcp_server_name": "", "harness_tool_id": "", "title": "", **call}
    return SimpleNamespace(
        request_id="r1",
        tool_kind="edit",
        child_low_fidelity=False,
        mcp_identity_trusted=True,
        **named,
    )


@pytest.mark.parametrize(("call", "pattern"), CONFIRMED)
def test_a_confirm_pattern_that_lands_during_the_audit_asks_the_owner(
    world, monkeypatch, call, pattern
) -> None:
    monkeypatch.setattr(chat_runner, "_operator_confirms_call", _REAL_CONFIRMS)
    hooks, owner = HookManager(), _Owner()
    world["on_row"] = lambda: hooks.reload(HooksConfig(confirm_tools=[pattern]))
    rung = _rung(hooks)
    assert _run(rung.approver(owner)(_listed_event(call))) is False
    assert len(owner.asked) == 1
    assert _outcomes(world) == ["auto_approved", "auto_approve_declined"]
    assert rung.withdrawal() is None  # nothing this rung approved is in flight


@pytest.mark.parametrize(("call", "pattern"), CONFIRMED)
def test_a_confirm_pattern_that_lands_after_the_last_read_withdraws_under_the_lock(
    world, monkeypatch, call, pattern
) -> None:
    monkeypatch.setattr(chat_runner, "_operator_confirms_call", _REAL_CONFIRMS)
    hooks = HookManager()
    rung = _rung(hooks)
    assert _run(rung.approver(_Owner())(_listed_event(call))) is True
    hooks.reload(HooksConfig(confirm_tools=["web_fetch", "@other/*"]))
    assert rung.withdrawal() is None  # a pattern for another tool holds nothing
    hooks.reload(HooksConfig(confirm_tools=[pattern]))
    assert rung.withdrawal() is not None
    _run(rung.floor(_listed_event(call)))
    assert _outcomes(world) == ["auto_approved", "auto_approve_declined"]


def test_a_confirm_list_that_cannot_be_matched_under_the_lock_withdraws(world) -> None:
    hooks = HookManager()
    rung = _rung(hooks)
    assert _run(rung.approver(_Owner())(_event())) is True
    hooks.reload(SimpleNamespace(confirm_tools_unknown=False, confirm_tools=[None]))  # type: ignore[arg-type]
    assert rung.withdrawal() is not None


def test_a_later_call_the_gate_approved_is_never_withdrawn_by_the_rung(world) -> None:
    # The gate approves the next request itself, so the approver never runs for it: the
    # turn's floor, asked first for every request, clears the slot.
    rung = _rung()
    assert _run(rung.approver(_Owner())(_event())) is True
    world["writes"] = 1
    _run(rung.floor(_event()))
    assert rung.withdrawal() is None


def test_another_apps_listed_call_is_withdrawn_to_the_owner(world) -> None:
    world["listed"] = ("other-app", "fs_read")
    owner = _Owner()
    assert _run(_rung().approver(owner)(_event())) is False
    assert len(owner.asked) == 1
    assert [r["outcome"] for r in world["rows"]] == ["auto_approved", "auto_approve_declined"]


def test_the_next_owner_asked_call_is_never_withdrawn_by_the_rung(world) -> None:
    rung = _rung()
    assert _run(rung.approver(_Owner())(_event())) is True
    world["listed"] = None
    world["stopped"] = True
    assert _run(rung.approver(_Owner())(_event())) is False
    assert rung.withdrawal() is None


def test_a_turn_has_no_rung_without_a_grant_that_holds_the_entitlement(world, monkeypatch) -> None:
    monkeypatch.setattr(mu, "_grant_holding_entitlement", lambda _app: None)
    assert _run(mu.for_turn(APP, session_key="k", agent="scout", hooks=object())) is None
    monkeypatch.setattr(mu, "_grant_holding_entitlement", lambda _app: GRANT)
    assert _run(mu.for_turn(APP, session_key="k", agent="scout", hooks=None)) is None
    world["preview"] = False
    assert _run(mu.for_turn(APP, session_key="k", agent="scout", hooks=object())) is None
    world["preview"] = True
    rung = _run(mu.for_turn(APP, session_key="k", agent="scout", hooks=object()))
    assert isinstance(rung, mu.MemberUnattended)


def test_both_unattended_paths_run_the_one_shared_check(monkeypatch) -> None:
    # A Crew API turn of the grant and an App's own Bot turn clear a call through the same
    # owner, so a fix to the checks, the audit or the re-read reaches both.
    from kiro_crew.dashboard import crew_api_app_turn
    from kiro_crew.dashboard import crew_api_unattended as cu

    calls: list[tuple[str, bool]] = []

    async def _spy(
        grant_id: str, event: Any, state: Any, row: Any, *, own_bots: bool = False
    ) -> None:
        calls.append((row["source"], own_bots))
        return None

    monkeypatch.setattr(cu, "audited_listed_call", _spy)
    monkeypatch.setattr(cu, "listed_call", lambda _gid, _event, **_kw: (APP, "fs_read"))

    async def _no_hook(*_a: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr("kiro_crew.hooks.permission_pre_tool_block", _no_hook)
    monkeypatch.setattr(crew_api_app_turn, "grant_of", lambda _slot: GRANT)

    class _Client:
        async def approve_tool(self, request_id: str, *, withdraw_if: Any = None) -> bool:
            raise AssertionError("nothing is approved when the shared check says no")

    turn = SimpleNamespace(
        slot=SimpleNamespace(agent="kirocrew", key="s"),
        session_key="k",
        state=SimpleNamespace(),
        client=_Client(),
        _gate_failed_closed=True,
    )
    assert _run(cu.approve_listed_call(turn, _event(), False, {})) == ""
    owner = _Owner()
    assert _run(_rung().approver(owner)(_event())) is False
    assert calls == [("crew_api", False), ("app_member", True)]


def _outcomes(world: dict[str, Any]) -> list[str]:
    return [r["outcome"] for r in world["rows"]]


def test_an_approval_in_flight_when_the_turn_ends_early_is_recorded_withdrawn(world) -> None:
    rung = _rung()
    assert _run(rung.approver(_Owner())(_event())) is True
    _run(rung.settle(ended_early=True))
    assert _outcomes(world) == ["auto_approved", "auto_approve_declined"]
    _, declined = world["rows"]
    assert declined["source"] == "app_member" and declined["metadata"]["grant"] == GRANT


def test_an_approval_the_check_refused_is_recorded_withdrawn_once(world) -> None:
    rung = _rung()
    assert _run(rung.approver(_Owner())(_event())) is True
    world["stopped"] = True
    assert rung.withdrawal() is not None
    _run(rung.floor(_event()))
    _run(rung.settle(ended_early=True))
    assert _outcomes(world) == ["auto_approved", "auto_approve_declined"]


def test_a_sent_approval_writes_no_withdrawn_row(world) -> None:
    rung = _rung()
    assert _run(rung.approver(_Owner())(_event())) is True
    assert rung.withdrawal() is None
    _run(rung.floor(_event()))
    _run(rung.settle(ended_early=True))
    assert _outcomes(world) == ["auto_approved"]


def test_the_withdrawn_row_is_the_shared_helpers_row(world, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_unattended as cu

    seen: list[Any] = []

    async def _spy(row: Any, meta: Any) -> None:
        seen.append((row, meta))

    monkeypatch.setattr(cu, "withdrawn", _spy)
    rung = _rung()
    assert _run(rung.approver(_Owner())(_event())) is True
    _run(rung.settle(ended_early=True))
    assert len(seen) == 1 and seen[0][0]["source"] == "app_member"


def test_a_sent_approval_is_never_recorded_withdrawn_when_the_turn_then_ends_early(world) -> None:
    rung = _rung()
    assert _run(rung.approver(_Owner())(_event())) is True
    assert rung.withdrawal() is None  # the transport's check passes and it sends
    rung.answered(True)
    _run(rung.settle(ended_early=True))  # a long tool run, then the turn times out
    assert _outcomes(world) == ["auto_approved"]


@pytest.mark.parametrize("answer", ["none", "error", "refused", "sent"])
def test_an_approval_counts_only_once_the_transport_answered(world, answer) -> None:
    """No answer until the turn's deadline, an error or a refusal records the approval
    withdrawn; the turn ends either way."""
    from kiro_crew import llm_helpers
    from kiro_crew.llm_helpers import ToolApprovalPolicy

    class _Provider:
        approval_withdrawable = True

        def __init__(self) -> None:
            self.reached = asyncio.Event()

        async def approve_tool(self, _request_id: str, *, withdraw_if: Any = None) -> bool:
            assert withdraw_if is not None and withdraw_if() is False
            self.reached.set()
            if answer == "none":
                await asyncio.Event().wait()
            if answer == "error":
                raise ConnectionResetError("pipe broken")
            return answer == "sent"

    decided: list[str] = []

    async def _go() -> None:
        rung, provider = _rung(), _Provider()
        task = asyncio.ensure_future(
            llm_helpers._resolve_permission(
                provider,
                AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id="r1", title="Look at notes"),
                ToolApprovalPolicy.HOOK_BASED,
                None,
                on_tool_approval=rung.approver(_Owner()),
                turn_floor=rung.floor,
                turn_withdrawal=rung.withdrawal,
                turn_approval_answered=rung.answered,
                on_decision=lambda outcome, *_rest: decided.append(outcome),
            )
        )
        await provider.reached.wait()
        if answer == "none":
            task.cancel()  # what the turn's own deadline does
        if answer in ("sent", "refused"):
            assert await task is (answer == "sent")
        else:
            with pytest.raises((asyncio.CancelledError, ConnectionResetError)):
                await task
        await rung.settle(ended_early=answer != "refused")

    _run(_go())
    mine = [r["outcome"] for r in world["rows"] if r.get("source") == "app_member"]
    assert mine == ["auto_approved"] + ([] if answer == "sent" else ["auto_approve_declined"])
    # One approval, one row: the gate that sent it adds none of its own, yet still tells its
    # caller, and a refusal keeps its row.
    approvals = [r for r in world["rows"] if r["outcome"] == "auto_approved"]
    assert [r["request_id"] for r in approvals] == ["r1"]
    assert decided.count("auto_approved") == (answer == "sent")
    assert len(world["rows"]) == {"sent": 1, "refused": 3}.get(answer, 2)


@pytest.mark.parametrize(
    ("ends", "recorded", "told", "gate_rows"),
    [
        ("sent", True, [True], []),
        ("sent", False, [True], ["auto_approved"]),
        ("not_sent", True, [False], [OUTCOME_REJECTED_TRANSPORT_FLOOR]),
        ("raises", True, [], []),
    ],
)
def test_the_gate_tells_the_turn_how_a_send_ended_and_adds_a_row_only_when_it_wrote_none(
    world, ends, recorded, told, gate_rows
) -> None:
    from kiro_crew import llm_helpers
    from kiro_crew.llm_helpers import ToolApprovalPolicy

    class _Provider:
        async def approve_tool(self, _request_id: str) -> bool:
            if ends == "raises":
                raise ConnectionResetError("pipe broken")
            return ends == "sent"

    heard: list[bool] = []

    def _answered(sent: bool) -> bool:
        heard.append(sent)
        # The turn's own row, when it wrote one, is there before the gate decides on its own.
        assert world["rows"] == []
        return recorded

    async def _yes(_event: Any) -> bool:
        return True

    ask = llm_helpers._resolve_permission(
        _Provider(),
        AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id="r1", title="Look at notes"),
        ToolApprovalPolicy.HOOK_BASED,
        None,
        on_tool_approval=_yes,
        turn_approval_answered=_answered,
    )
    if ends == "raises":
        with pytest.raises(ConnectionResetError):
            _run(ask)
    else:
        assert _run(ask) is (ends == "sent")
    assert heard == told
    assert [r["outcome"] for r in world["rows"]] == gate_rows


def test_an_approval_the_rung_did_not_clear_keeps_the_gates_own_row(world) -> None:
    rung = _rung()
    assert rung.answered(True) is False
    assert _run(rung.approver(_Owner())(_event())) is True
    assert (rung.answered(True), rung.answered(True)) == (True, False)


def test_a_refusal_under_the_lock_after_a_passing_precheck_is_recorded_withdrawn(world) -> None:
    rung = _rung()
    assert _run(rung.approver(_Owner())(_event())) is True
    assert rung.withdrawal() is None  # the gate's precheck
    world["stopped"] = True  # revoked before the transport takes its write lock
    assert rung.withdrawal() is not None  # the transport's read under the lock
    _run(rung.floor(_event()))
    _run(rung.settle(ended_early=True))
    assert _outcomes(world) == ["auto_approved", "auto_approve_declined"]


def test_the_owners_hooks_run_only_for_a_listed_call(world) -> None:
    assert _run(_rung().approver(_Owner())(_event())) is True
    assert world["hook_calls"] == 1
    world["listed"] = None
    assert _run(_rung().approver(_Owner())(_event())) is False
    assert world["hook_calls"] == 1


def test_a_cancel_while_the_first_audit_row_is_written_withdraws_it(world, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_unattended as cu

    started, release = threading.Event(), threading.Event()

    class _SlowSel:
        def log_tool_invocation(self, **row: Any) -> None:
            if row["outcome"] == "auto_approved":
                started.set()
                assert release.wait(30)
            world["rows"].append(row)

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _SlowSel())

    async def _go() -> None:
        row = {"session_key": "k", "agent": "scout", "source": "app_member"}
        task = asyncio.ensure_future(
            cu.audited_listed_call(GRANT, _event(), None, row, own_bots=True)
        )
        await async_wait_until(started.is_set)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 30)

    _run(_go())
    assert sorted(_outcomes(world)) == ["auto_approve_declined", "auto_approved"]


@pytest.fixture(name="hook_runs")
def hook_runs_fixture(world, monkeypatch, tmp_path) -> dict[str, Any]:
    """Three real Hooks-page hooks whose commands are recorded, not spawned."""
    store = hooks_mod.ScriptHookStore(tmp_path)
    for name, matcher in (("all", "*"), ("by-title", "ls*"), ("by-name", "execute_bash")):
        store.create(
            {"name": name, "event": "PreToolUse", "command": f"echo {name}", "matcher": matcher}
        )
    runs: dict[str, Any] = {"ran": [], "deny": ""}

    async def _spawn(hook: Any, *_a: Any, **_kw: Any) -> Any:
        runs["ran"].append(hook.name)
        return hooks_mod.ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            exit_code=2 if hook.name == runs["deny"] else 0,
        )

    monkeypatch.setattr(hooks_mod, "run_script_hook", _spawn)
    monkeypatch.setattr(hooks_mod, "permission_pre_tool_block", _REAL_BLOCK)
    monkeypatch.setattr(hooks_mod, "_global_script_hook_store", store)
    return runs


_REAL_BLOCK = hooks_mod.permission_pre_tool_block


def _call(kind: str, title: str, *, command: str = "ls -l", call_id: str = "c1", **kw: Any) -> Any:
    return AcpEvent(
        kind=kind,
        request_id="r1",
        tool_call_id=call_id,
        title=title,
        raw_tool_params={"command": command},
        **kw,
    )


async def _frame(event: Any) -> None:
    """The informational run a turn gives the Hooks-page hooks at a tool-call frame."""
    await hooks_mod.fire_tool_hooks(
        hooks_mod.get_global_hook_store(),
        event.title,
        event.tool_input,
        session_key="k",
        raw_tool_params=event.raw_tool_params,
    )


@pytest.mark.parametrize("deny", ["all", "by-name"])
def test_a_hook_that_blocks_leaves_the_call_to_the_owner(world, hook_runs, deny) -> None:
    hook_runs["deny"] = deny
    owner = _Owner()

    async def _go() -> bool:
        rung = _rung()
        await _frame(_call(EVENT_TOOL_CALL, "ls -l"))
        ask = _call(EVENT_PERMISSION_REQUEST, "Running: ls -l", tool_name="execute_bash")
        return await rung.approver(owner)(ask)

    assert _run(_go()) is False
    assert len(owner.asked) == 1 and world["rows"] == []
    # The frame does not name the tool, so one more matcher meets the request.
    assert hook_runs["ran"][:2] == ["all", "by-title"]
    assert sorted(hook_runs["ran"][2:]) == ["all", "by-name", "by-title"]


def test_a_hook_that_passed_the_description_still_judges_the_command(
    world, hook_runs, monkeypatch
) -> None:
    """The frame names the call by its description and the request by its command: a hook
    that reads only the name is asked again, and its block leaves the call to the owner."""
    named: list[str] = []
    spawn = hooks_mod.run_script_hook

    async def _by_name(hook: Any, context: str, payload: dict, **kw: Any) -> Any:
        result = await spawn(hook, context, payload, **kw)
        named.append(payload["tool_name"])
        result.exit_code = 2 if payload["tool_name"] == "rm notes" else 0
        return result

    monkeypatch.setattr(hooks_mod, "run_script_hook", _by_name)
    owner = _Owner()

    async def _go() -> bool:
        rung = _rung()
        await _frame(_call(EVENT_TOOL_CALL, "Tidy the folder", command="rm notes"))
        ask = _call(EVENT_PERMISSION_REQUEST, "rm notes", command="rm notes")
        return await rung.approver(owner)(ask)

    assert _run(_go()) is False
    assert named == ["Tidy the folder", "rm notes"]
    assert len(owner.asked) == 1 and world["rows"] == []


def test_a_hook_that_passed_the_mcp_wrapper_still_judges_the_real_arguments(
    world, hook_runs, monkeypatch
) -> None:
    """The frame gives a hook a deferred MCP call's wrapper, the request its arguments."""
    inputs: list[Any] = []
    spawn = hooks_mod.run_script_hook

    async def _by_input(hook: Any, context: str, payload: dict, **kw: Any) -> Any:
        result = await spawn(hook, context, payload, **kw)
        inputs.append(payload["tool_input"])
        result.exit_code = 2 if "path" in payload["tool_input"] else 0
        return result

    monkeypatch.setattr(hooks_mod, "run_script_hook", _by_input)
    owner = _Owner()
    wrapped = {"tool_id": "files::read", "arguments": {"path": "notes"}}
    named = {"mcp_server_name": "files", "tool_name": "read"}

    async def _go() -> bool:
        rung = _rung()
        for kind in (EVENT_TOOL_CALL, EVENT_PERMISSION_REQUEST):
            call = _call(kind, "Read a file", **named)
            call.raw_tool_params = wrapped
            if kind == EVENT_TOOL_CALL:
                await _frame(call)
        return await rung.approver(owner)(call)

    assert _run(_go()) is False
    assert inputs == [wrapped, wrapped["arguments"]]
    assert len(owner.asked) == 1 and world["rows"] == []


def test_a_hook_that_passed_the_frame_is_asked_again_for_the_same_call(world, hook_runs) -> None:
    """Nothing in the payload changes, but what the hook reads for itself does."""
    owner = _Owner()

    async def _go() -> tuple[bool, bool]:
        rung = _rung()
        await _frame(_call(EVENT_TOOL_CALL, "make"))
        first = await rung.approver(owner)(_call(EVENT_PERMISSION_REQUEST, "make"))
        await _frame(_call(EVENT_TOOL_CALL, "make", call_id="c2"))
        hook_runs["deny"] = "all"
        ask = _call(EVENT_PERMISSION_REQUEST, "make", call_id="c2")
        return first, await rung.approver(owner)(ask)

    assert _run(_go()) == (True, False)
    assert hook_runs["ran"] == ["all"] * 4
    assert len(owner.asked) == 1 and _outcomes(world) == ["auto_approved"]


@pytest.mark.parametrize("second", ["blocks", "times out", "exits 1", "raises", "cannot be read"])
def test_a_second_hook_run_without_a_pass_leaves_the_call_to_the_owner(
    world, hook_runs, monkeypatch, second
) -> None:
    """Each hook passes at the frame. No answer but a pass at the request runs the call."""
    owner = _Owner()

    async def _fails(hook: Any, *_a: Any, **_kw: Any) -> Any:
        if second == "raises":
            raise RuntimeError("no hook process")
        failed = {"blocks": {"exit_code": 2}, "exits 1": {"exit_code": 1}}
        return hooks_mod.ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            **failed.get(second, {"error": "Timed out after 5s"}),
        )

    def _unreadable() -> Any:
        raise OSError("hooks.json")

    async def _go() -> bool:
        rung = _rung()
        await _frame(_call(EVENT_TOOL_CALL, "make"))
        assert hook_runs["ran"] == ["all"]
        monkeypatch.setattr(hooks_mod, "run_script_hook", _fails)
        if second == "cannot be read":
            monkeypatch.setattr(hooks_mod, "_global_script_hook_store", None)
            monkeypatch.setattr(hooks_mod, "persisted_hook_store", _unreadable)
        return await rung.approver(owner)(_call(EVENT_PERMISSION_REQUEST, "make"))

    assert _run(_go()) is False
    assert len(owner.asked) == 1 and world["rows"] == []

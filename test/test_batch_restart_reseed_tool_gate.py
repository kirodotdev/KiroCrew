"""A batch seed sent again after a kill meets the conductor's tool gate as it stands now.

``work_dispatch_batch.carry_on`` resumes a bound session, it is not a new start: the
item's approval was spent at its start, so the gate's "needs a person" does not stop
it, and the reseeded worker's own tool calls then meet the live PreToolUse gate in the
chat's current mode (a card when neither YOLO nor Trust is on). An explicit person or
Bot rule the gate holds now, a deny or a hold written after the restart, stops it: the
item keeps its ``blocked`` report, naming the rule, as a refused restart pass does.

The kill, the next boot and the doubles are ``test_batch_restart_reseed``'s; the gate
here is the real one (``_tool_gate_refusal``) on the gateway's own approval state, and
the worker's call goes through main's real decider.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_batch_restart_real_writes import _live_crew_log  # noqa: F401 - autouse
from test_batch_restart_real_writes import CONDUCTOR, _Gateway  # noqa: F401
from test_batch_restart_reseed import _boot, _Boot, _kill_at_the_seed, _next_boot, _starts
from test_batch_restart_tool_gate import _no_spec_hooks  # noqa: F401 - autouse
from test_batch_restart_tool_gate import _governance_deny, _held

from kiro_crew import work_ledger as wl
from kiro_crew.acp.types import AcpEvent
from kiro_crew.dashboard import chat_runner  # noqa: F401 - composes tool_approval's names
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard import worker_orphans
from kiro_crew.dashboard.chat_turn import tool_approval
from kiro_crew.hooks import HookManager, HooksConfig

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: The real gate, read before the harness's floor stands a pass-all in for it.
_REAL_GATE = batch._tool_gate_refusal


def _person_chat(slot: Any, agent: str) -> None:
    """*slot* as a person's dashboard chat with nothing granted: no Trust of any kind."""
    slot.agent, slot._app, slot._trust = agent, "", False
    slot.project, slot.agent_kind = "", ""
    slot._trust_reads, slot._trust_scope = False, ""
    slot.linked_session_key = ""
    slot.unattended = False
    # The grants a restored chat starts with: none (``slot_turns.init_turns_fields``).
    slot._trusted_patterns, slot._trusted_pattern_deadlines = set(), {}
    slot._deny_waivers = set()
    slot._trust_owner_set = False


def _live_gate(monkeypatch, gateway: _Gateway, tmp_path, *, yolo: bool = False) -> list[dict]:
    """The real tool gate on the gateway's approval state; returns its SEL rows."""
    from kiro_crew import sel as sel_module
    from kiro_crew.hook_runtime.script_hooks import ScriptHookStore

    monkeypatch.setattr(batch, "_tool_gate_refusal", _REAL_GATE)
    state = gateway.state
    state.context_builder.hooks = HookManager(HooksConfig())
    state._hook_store = ScriptHookStore(tmp_path / "hooks", load=False)
    state.is_yolo_active = lambda: yolo
    state.yolo_reaches = lambda slot, channel_origin=False: True
    _person_chat(gateway.slots[CONDUCTOR], "kirocrew-conductor")
    rows: list[dict] = []
    writer = MagicMock()
    writer.log_api_access = lambda **row: rows.append(row)
    monkeypatch.setattr(sel_module, "sel", lambda: writer)
    return rows


def _workers_call(state: Any, slot: Any) -> tuple[bool, bool, bool]:
    """The reseeded worker's own ``work_report`` call through main's decider.

    Returns (answered by the decider, approved with no card, rejected with no card):
    a call the decider leaves unanswered goes on to the approval card.
    """
    client = MagicMock()
    client.approve_tool = AsyncMock(return_value=True)
    client.reject_tool = AsyncMock(return_value=True)
    client.session_id = ""
    turn = MagicMock(client=client, slot=slot, state=state, session_key=f"dashboard:{slot.key}")
    turn._native_tracker, turn._native_child_tc = {}, set()
    turn._refusal_notices, turn._refusal_reasons = [], []
    turn._wt_pending_coding, turn.assistant_text = set(), ""
    turn._card_origin = False
    turn._directive_self_wake = None
    turn._directive_channel_origin = False
    turn._spec_hooks, turn._spec_hooks_cwd = [], None
    turn._spec_hooks_unreadable = False
    turn._pre_tool_hooks_fired = False
    title = "@kirocrew-dashboard/work_report"
    event = AcpEvent(
        kind="permission_request",
        title=title,
        wire_title=title,
        tool_kind="other",
        tool_name="work_report",
        mcp_server_name="kirocrew-dashboard",
        raw_tool_params={"status": "done"},
        mcp_identity_trusted=True,
        raw_params_trusted=True,
        harness_tool_id="kirocrew-dashboard___work_report",
    )
    decide = tool_approval._decide_permission_request
    names = {"sel": MagicMock(), "_broadcast_auto_tool": lambda *a: "work_report"}
    with patch.dict(decide.__globals__, names):
        flow = asyncio.run(decide(turn, event))
    approved, rejected = client.approve_tool.await_count == 1, client.reject_tool.await_count == 1
    return flow is not None, approved, rejected


@pytest.mark.parametrize("yolo", [False, True], ids=["no-yolo", "yolo-live"])
def test_a_reseed_the_gate_says_needs_a_person_for_goes_on_and_its_calls_meet_the_gate(
    monkeypatch, tmp_path, yolo
) -> None:
    """The item's start was approved once; the reseed resumes it. Its worker's own call
    then draws a card unless the chat's live mode answers it (YOLO here)."""
    gateway = _Gateway(monkeypatch)
    item_id = _kill_at_the_seed(monkeypatch, gateway)
    worker = wl.read_work_item(CONDUCTOR, item_id).worker_session_key
    _next_boot(monkeypatch, gateway, worker_back=True)
    boot = _Boot(monkeypatch, gateway)
    rows = _live_gate(monkeypatch, gateway, tmp_path, yolo=yolo)
    _person_chat(gateway.slots[worker], "kirocrew-worker")
    if not yolo:
        conductor = gateway.slots[CONDUCTOR]
        gate = _REAL_GATE(gateway.state, conductor, f"dashboard:{CONDUCTOR}")
        assert asyncio.run(gate) == "needs a person"
    assert _boot(gateway) == 0  # nothing told: it went on
    (sent,) = boot.sends
    assert sent["target"] == worker and sent["message"].startswith(batch.RESEED_PREFACE)
    assert _starts(item_id) == 2
    assert wl.read_work_item(CONDUCTOR, item_id).status is None
    (row,) = [r for r in rows if r["operation"] == "work_dispatch.reseed_check"]
    assert (row["outcome"], row["error"]) == ("allowed", "")
    assert row["resources"].endswith(f"item={item_id}")
    answered, approved, rejected = _workers_call(gateway.state, gateway.slots[worker])
    # No YOLO: the decider answers nothing, so the call draws the approval card.
    assert (answered, approved, rejected) == (yolo, yolo, False)


@pytest.mark.parametrize(
    ("rule", "words"),
    [
        (_governance_deny, "a rule denies work_dispatch in this chat"),
        (_held, "a Bot rule holds work_dispatch in this chat"),
    ],
    ids=["deny", "hold"],
)
def test_a_deny_or_hold_written_after_the_restart_stops_the_reseed(
    monkeypatch, tmp_path, rule, words
) -> None:
    gateway = _Gateway(monkeypatch)
    item_id = _kill_at_the_seed(monkeypatch, gateway)
    _next_boot(monkeypatch, gateway, worker_back=True)
    boot = _Boot(monkeypatch, gateway)
    # Trust on and YOLO live: only the rule written now can stop it.
    rows = _live_gate(monkeypatch, gateway, tmp_path, yolo=True)
    gateway.slots[CONDUCTOR]._trust = True
    rule(monkeypatch)
    assert _boot(gateway) == 1
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.status == "blocked"
    assert item.summary == f"{worker_orphans.UNSEEDED_SUMMARY} Not started again: {words}."
    assert boot.sends == [] and _starts(item_id) == 1
    (row,) = [r for r in rows if r["operation"] == "work_dispatch.reseed_check"]
    assert row["outcome"] == "denied" and row["caller"] == f"dashboard:{CONDUCTOR}"
    assert row["error"].startswith("denied" if rule is _governance_deny else "held")


@pytest.mark.parametrize(
    ("answer", "stops"),
    [
        ("", False),
        ("needs a person", False),
        ("hook", False),
        ("gate error", False),
        ("no agent", False),
        ("held", True),
        *((why, True) for why in sorted(batch._CLOSE_ONLY)),
    ],
)
def test_only_an_explicit_rule_stops_a_reseed(monkeypatch, answer, stops) -> None:
    """Every answer the gate gives, and whether the reseed stops on it: the explicit
    person or Bot rules do, the answers that only ask for a person (or could not
    answer) do not, because the start they guard was already approved."""
    gateway = _Gateway(monkeypatch)
    item_id = _kill_at_the_seed(monkeypatch, gateway)
    _next_boot(monkeypatch, gateway, worker_back=True)
    boot = _Boot(monkeypatch, gateway)

    async def answered(state, slot, sk, *, answers=None) -> str:
        return answer

    monkeypatch.setattr(batch, "_tool_gate_refusal", answered)
    assert _boot(gateway) == (1 if stops else 0)
    assert len(boot.sends) == (0 if stops else 1)
    if stops:
        summary = wl.read_work_item(CONDUCTOR, item_id).summary
        words = batch._REFUSAL_WORDS.get(answer, answer)
        assert summary == f"{worker_orphans.UNSEEDED_SUMMARY} Not started again: {words}."

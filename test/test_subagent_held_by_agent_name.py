"""A sub-agent's permission request names the agent its run started.

``mate_held_rules.held_for`` finds a moved Bot by the member id on a session's record
and by the Bot its agent name resolves to. The sub-agent ladder hands it that name, as
the dashboard chat, a channel and the task runner hand it theirs, so a run whose record
carries no member id is still held by the Bot its agent names. A run no held Bot names is
approved as before. The name is the one the run started with, so a switch to another
agent mid-run does not end the hold.

Every case runs the whole turn (``SubagentManager._run_inner``) under a parent that
stored ``auto``: once with nobody to ask, once with an approver.
"""

from __future__ import annotations

import functools
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from subagent_helpers import _mock_sessions

from kiro_crew import execution_context, mate_config_migration, mate_held_rules
from kiro_crew.config import paths as paths_mod
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent

pytestmark = pytest.mark.usefixtures(
    "healthy_host_memory", "ample_host_free_memory", "close_subagent_managers"
)

CHAT = "dashboard:default"
STEP = "wf:run-1:0"
WORKER = "kirocrew-mate-worker"
HELPER = "kirocrew-worker"
LIMIT = "shell commands ask a person"
#: A save cut short: the record ends before its closing brace.
CUT_OFF = '{\n  "held_rules": {\n    "alice": {\n      "member_id": "m-alice"'
#: Complete, but no JSON: its text still names Bot ``zxc``.
NOT_JSON = '{"held_rules": {"zxc": {"member_id": "m-zxc", "rul\n}'
APPROVED = ("approved", "approved")
HELD = ("refused", "asked")


def _held(**bots: str) -> dict:
    """A record holding the shell for each Bot name, under its recorded member id."""
    rules = [{"text": LIMIT, "capability": "shell"}]
    return {
        mate_held_rules.HELD_KEY: {n: {"member_id": m, "rules": rules} for n, m in bots.items()}
    }


BOTS = {"alice": "m-alice", "bob": "m-bob", "default": "", "mate": "m-mate"}
#: A record with every key a save writes. A case that names it gets it saved by the
#: product's own writer and then loses one comma: complete, ending in its brace, no JSON.
LOST_COMMA = {
    "migrated": ["alice", "bob"],
    "migrated_ids": {"alice": "m-alice", "bob": "m-bob"},
    "threads": {"alice": {"from": "kirocrew", "repointed": [], "done": True}},
    **_held(alice="m-alice"),
}
_BUILT_IN = ("kirocrew", HELPER, "kirocrew-conductor", WORKER, "kirocrew-mate-conductor")
_BUILT_IN += ("kirocrew-guest", "default", "mate")


def _case(
    agents, ledger, named="", template="kirocrew", member="", parent=CHAT, switch="", kind="execute"
):
    """One run: ``config.agents``, the limits record, the agent the spawn names, the template
    and member id on its record, its parent, an agent it switches to, the tool kind it asks for."""
    return SimpleNamespace(**locals())


#: Bot ``alice`` held; Bot ``a`` of two on agent ``shared`` held; a held Bot named ``kirocrew``.
_alice = functools.partial(_case, BOTS, _held(alice="m-alice"))
_pair = functools.partial(_case, {"a": "m-a", "b": "m-b"}, _held(a="m-a"), template="shared")
_kirocrew = functools.partial(_case, {"kirocrew": "m-k"}, _held(kirocrew="m-k"))


def _install(case: SimpleNamespace, home, monkeypatch) -> None:
    """Point the limits record and ``config.agents`` at *case*'s own, under *home*."""
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    (home / "mates" / "agents").mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: home)
    ledger = home / "mates" / "migrated.json"
    if isinstance(case.ledger, str):
        ledger.write_text(case.ledger, encoding="utf-8")
    elif case.ledger is not None:
        mate_config_migration._write_ledger(case.ledger)
    if case.ledger is LOST_COMMA:
        ledger.write_text(
            ledger.read_text(encoding="utf-8").replace("],", "]", 1), encoding="utf-8"
        )
    cfg = KiroCrewConfig.load()
    cfg.agents = {n: KiroCrewAgentConfig(member_id=m, kiro_agent=n) for n, m in case.agents.items()}
    monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(lambda: cfg))


async def _run(case: SimpleNamespace, home, monkeypatch, *, attended: bool = False, event=None):
    """Run *case*'s turn to its one tool request: the provider, and what the approver was told."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.hooks import ToolHookResult
    from kiro_crew.session import SessionManager, _Session
    from kiro_crew.subagent import SubagentInfo, SubagentManager

    _install(case, home, monkeypatch)
    store = SessionManager(KiroCrewConfig())
    store._sessions[case.parent] = _Session(provider=SimpleNamespace(session_id="p"), agent="")
    store.set_approval_policy(case.parent, "auto")
    sessions = _mock_sessions()
    sessions.get_approval_policy = store.get_approval_policy
    sessions.approval_revocation = store.approval_revocation
    provider = sessions.get_or_create.return_value[0]

    async def _stream(*_a, **_kw):
        if case.switch:
            yield LLMEvent(kind="agent_switched", text=case.switch)
        yield event or LLMEvent(
            kind=EVENT_PERMISSION_REQUEST, request_id=1, title="a call", tool_kind=case.kind
        )

    provider.stream = MagicMock(side_effect=lambda *a, **kw: _stream())
    provider.approve_tool = AsyncMock()
    provider.reject_tool = AsyncMock()
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("msg", None))
    ctx.hooks.on_tool_call = MagicMock(return_value=ToolHookResult.allow())
    ctx.hooks.auto_approve_subagent_tools = False
    told: list[list[str]] = []

    async def _approver(_event, _ask_key=""):
        told.append(mate_held_rules.current_held())
        return True

    approver = {"on_tool_approval": _approver} if attended else {}
    manager = SubagentManager(sessions=sessions, ctx_builder=ctx, default_turn_limit=10, **approver)
    execution = execution_context.execution_for_store("", template_id=case.template)
    if case.member:  # a Bot's own record carries its member id and its store
        store_ref = execution_context.MemoryStoreRef(f"member-{case.member}", case.member)
        execution = execution_context.ExecutionContext(
            case.member, store_ref, "template", case.template, "persistent", "", case.template
        )
    info = SubagentInfo(execution_context=execution, id="kid01", task="t", agent=case.named)
    info.parent_session_key = case.parent
    manager._log_spawned(info)
    manager._agents[info.id] = info
    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch("kiro_crew.subagent.update_state"),
        patch("kiro_crew.subagent.create_agent_folder", MagicMock(), create=True),
    ):
        await manager._run_inner(info, "subagent:kid01")
    assert not info.error
    return provider, told


async def _answer(case: SimpleNamespace, home, monkeypatch, *, attended: bool) -> str:
    """``approved`` (the parent's ``auto``), ``refused`` (nobody to ask) or ``asked`` (a person)."""
    provider, told = await _run(case, home, monkeypatch, attended=attended)
    if told:
        unreadable = isinstance(case.ledger, str) or case.ledger is LOST_COMMA
        limit = mate_held_rules.UNREADABLE if unreadable else LIMIT
        assert told == [[limit]]
        return "asked"
    answered = (provider.approve_tool.await_count, provider.reject_tool.await_count)
    assert answered in ((1, 0), (0, 1))
    return "approved" if answered == (1, 0) else "refused"


async def _both(case: SimpleNamespace, tmp_path, monkeypatch) -> tuple[str, str]:
    """The answer with nobody to ask, and with an approver attached."""
    alone = await _answer(case, tmp_path / "alone", monkeypatch, attended=False)
    return alone, await _answer(case, tmp_path / "attended", monkeypatch, attended=True)


#: A run its record does not tie to the held Bot, and its agent name does.
_BY_NAME = {
    "the spawn names the Bot's agent": _alice(named="alice"),
    "the run inherits the Bot's agent": _alice(template="alice"),
    "under a workflow's step": _alice(named="alice", parent=STEP),
    "it switches to another agent mid-run": _alice(named="alice", switch="kirocrew"),
    "limits recorded with no member id": _case({"alice": ""}, _held(alice=""), template="alice"),
    "a damaged record names the Bot": _case({**BOTS, "zxc": "m-zxc"}, NOT_JSON, named="zxc"),
}
#: A run no held Bot names, by its record or by its agent: the parent's ``auto`` answers.
_UNNAMED = {
    "no limits record at all": _case(BOTS, None),
    "another Bot is held": _alice(named=HELPER),
    "a run with no agent name": _alice(template=""),
    "a Bot with no held limit": _alice(template=WORKER, member="m-bob"),
    "that Bot's helper on a named template": _alice(named=HELPER, template=WORKER, member="m-bob"),
    "the worker template with no member id": _alice(template=WORKER),
    "a call the held Bot's limit does not cover": _alice(named="alice", kind="read"),
    "an agent two Bots run, no member id": _pair(),
    "the unheld Bot of two on one agent": _pair(member="m-b"),
    "under a workflow's step": _alice(parent=STEP),
    "a cut-off record and no agent name": _case(BOTS, CUT_OFF, template=""),
    "a damaged record that names another Bot": _case(BOTS, NOT_JSON),
    "a damaged save, run on another template": _case(BOTS, LOST_COMMA, named=HELPER),
    "a Bot named like a template, run on another": _kirocrew(named=HELPER),
    **{f"the built-in name {name}": _alice(named=name) for name in _BUILT_IN},
}
#: A run whose record carries the held Bot's member id: held with or without a name.
_BY_RECORD = {
    "the held Bot's own run": _alice(template=WORKER, member="m-alice"),
    "its helper on a named template": _alice(named=HELPER, template=WORKER, member="m-alice"),
    "the held Bot of two on one agent": _pair(member="m-a"),
    "a cut-off record and a member id": _case(BOTS, CUT_OFF, template=WORKER, member="m-bob"),
}
#: A name that holds its parent session too. Each id names the parent's row: what
#: a session under that name and record already gets (``_parent_is_held``).
_AS_ITS_PARENT = {
    "S9a a cut-off record holds every named session": _case(BOTS, CUT_OFF),
    "S9f an empty record holds every named session": _case(BOTS, ""),
    "S11a a held Bot named like a template": _kirocrew(),
    "S5d a run on the held Bot's agent": _alice(named="alice", template=WORKER, member="m-bob"),
    "S12a a damaged save: a plain run on kirocrew": _case(BOTS, LOST_COMMA),
    "S12b a damaged save: a run on an unheld moved Bot's agent": _case(BOTS, LOST_COMMA, "bob"),
    "S12e a record that is a list": _case(BOTS, "[]"),
}
_RUNS = [
    *((f"by name: {k}", c, HELD) for k, c in _BY_NAME.items()),
    *((f"unnamed: {k}", c, APPROVED) for k, c in _UNNAMED.items()),
    *((f"by record: {k}", c, HELD) for k, c in _BY_RECORD.items()),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("case, want", [r[1:] for r in _RUNS], ids=[r[0] for r in _RUNS])
async def test_a_sub_agent_is_held_when_a_held_bot_names_its_run(case, want, tmp_path, monkeypatch):
    assert await _both(case, tmp_path, monkeypatch) == want


async def _parent_is_held(case: SimpleNamespace, home, monkeypatch) -> bool:
    """Whether a scheduled job's turn on the run's agent name, on the ladder that
    already names its agent (``llm_helpers``), is refused its shell call."""
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission

    _install(case, home, monkeypatch)
    steers = {"supports_steer": True, "supports_refusal_steer": True, "steer": AsyncMock()}
    provider = SimpleNamespace(approve_tool=AsyncMock(), reject_tool=AsyncMock(), **steers)
    event = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST, title="call", request_id="r1", tool_kind="execute"
    )
    name, auto = case.named or case.template, ToolApprovalPolicy.AUTO_APPROVE
    with patch("kiro_crew.permission_floor.refusal_for", return_value=None):
        await _resolve_permission(provider, event, auto, None, agent=name)
    answered = (provider.approve_tool.await_count, provider.reject_tool.await_count)
    assert answered in ((1, 0), (0, 1))
    return answered == (0, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_AS_ITS_PARENT.values()), ids=list(_AS_ITS_PARENT))
async def test_a_name_that_holds_its_parent_holds_the_sub_agent(case, tmp_path, monkeypatch):
    assert await _parent_is_held(case, tmp_path / "parent", monkeypatch)
    assert await _both(case, tmp_path, monkeypatch) == HELD


@pytest.mark.asyncio
@pytest.mark.parametrize("named, column", [(HELPER, HELPER), ("", "kirocrew")])
async def test_the_unattended_cloud_audit_row_names_the_runs_agent(
    named, column, tmp_path, monkeypatch
):
    """A cloud command that cannot be undone, run with nobody to ask, leaves one audit
    row and still runs; its ``agent`` is the run's, the template's for a run that names none."""
    from test_soft_confirm import _off
    from test_trust_yolo_rule_table import shell

    from kiro_crew.security import soft_confirm

    case = _case(BOTS, None, named=named, parent="cron:j1")
    audit = MagicMock()
    soft_confirm.reset_cache()
    try:
        with (
            patch.object(soft_confirm, "off_state", return_value=_off()),
            patch("kiro_crew.sel.sel", return_value=audit),
        ):
            call = shell(1, "aws s3 rb s3://bucket", raw_params_trusted=True, shell_classified=True)
            provider, _told = await _run(case, tmp_path / "home", monkeypatch, event=call)
    finally:
        soft_confirm.reset_cache()

    rows = [c.kwargs for c in audit.log_tool_invocation.call_args_list]
    unattended = [r for r in rows if r["outcome"] == soft_confirm.UNATTENDED_OUTCOME]
    assert [row["agent"] for row in unattended] == [column]
    provider.approve_tool.assert_awaited_once()

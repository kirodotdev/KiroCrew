"""The K0 session verdict: its answers match the checks in place today, and the join
refusal table names every code the source gives."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew import fabric_session_verdict as verdict
from kiro_crew import session_environment, session_hibernate, session_mounts
from kiro_crew.acp import chat_runtime_sharing, chat_runtime_sharing_fabric
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.fabric_session_verdict import SessionFacts, Tri

_SRC = Path(kiro_crew.__file__).resolve().parent
_KEY = "chat-1-1"

#: The slots no rule reads yet, each at a value its owner's rule will act on.
_UNREAD = {
    "masks": Tri.UNKNOWN,
    "resumable": False,
    "engine_native": Tri.YES,
}


def _todays_refusal(sharing, *, remote: bool) -> str:
    return sharing.chat_sharing_ineligible_reason(
        session_key=_KEY,
        memory_mode="persistent",
        sharing_enabled=True,
        backend=ACP_BACKEND_KAS,
        member_context=False,
        remote_workspace=remote,
        kas_engine_ready=True,
        harness_enabled=True,
    )


@pytest.mark.parametrize("sharing", [chat_runtime_sharing, chat_runtime_sharing_fabric])
@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("remote", [False, True])
def test_joining_is_refused_as_the_eligibility_rule_refuses_it(monkeypatch, sharing, bound, remote):
    monkeypatch.setattr(session_mounts, "confined", lambda key: bound and key == _KEY)
    facts = verdict.facts_at_placement(_KEY, remote_workspace=remote)
    assert facts == SessionFacts(bound_work_dir=bound, remote_workspace=remote)
    refusal = verdict.join_refusal(facts)
    assert refusal == _todays_refusal(sharing, remote=remote)
    assert verdict.may_join_shared_engine(facts) is (refusal == "")


@pytest.mark.parametrize("remote", [False, True])
def test_early_hibernation_is_held_as_the_workspace_hold_holds_it(monkeypatch, remote):
    monkeypatch.setattr(
        session_environment,
        "remote_workspace_for",
        lambda key: ("env", "/work") if remote else None,
    )
    monkeypatch.setattr(session_environment, "session_environments_enabled", lambda: False)
    facts = SessionFacts(remote_workspace=remote)
    assert verdict.may_hibernate_early(facts) is not session_hibernate.workspace_hold(_KEY)


def test_with_every_slot_unset_no_answer_restricts_anything():
    facts = SessionFacts()
    assert all(getattr(facts, slot) is None for slot in _UNREAD)
    assert verdict.join_refusal(facts) == ""
    assert verdict.may_join_shared_engine(facts) is True
    assert verdict.http_replace_scope(facts) == "all"
    assert verdict.may_hibernate_early(facts) is True


@pytest.mark.parametrize("slot", sorted(_UNREAD))
def test_a_slot_without_a_rule_changes_no_answer(slot):
    """The package that gives *slot* its rule drops the slot from ``_UNREAD``."""
    facts = SessionFacts(**{slot: _UNREAD[slot]})
    assert verdict.join_refusal(facts) == ""
    assert verdict.http_replace_scope(facts) == "all"
    assert verdict.may_hibernate_early(facts) is True


@pytest.mark.parametrize(
    ("declared", "start", "scope"),
    [
        (False, "pending", "all"),
        (False, None, "all"),
        (False, "hand_back", "control_plane"),
        (True, "pending", "none"),
        (True, "hand_back", "none"),
    ],
)
def test_the_front_replaces_what_the_registry_and_the_kept_rule_leave_it(declared, start, scope):
    facts = SessionFacts(registry_declared=declared, org_rule_start=start)
    assert verdict.http_replace_scope(facts) == scope
    assert verdict.may_join_shared_engine(facts) and verdict.may_hibernate_early(facts)


# ── JOIN_REFUSALS, read from the source ──────────────────────────────────────────

#: The functions whose string returns are join refusals.
_RULES = frozenset({"chat_sharing_ineligible_reason", "join_refusal"})


def _strings(node: ast.AST | None) -> set[str]:
    """Every non-empty string literal in *node*."""
    if node is None:
        return set()
    return {
        n.value
        for n in ast.walk(node)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value
    }


def _codes(source: str) -> set[str]:
    """The join refusal codes one module gives or lists.

    What a rule in ``_RULES`` returns, what is assigned to a name ``refusal``, a literal
    first argument of ``record_refused``, and the members of a ``*_REFUSALS`` set.
    """
    out: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name in _RULES:
            for inner in ast.walk(node):
                if isinstance(inner, ast.Return):
                    out |= _strings(inner.value)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = {t.id for t in targets if isinstance(t, ast.Name)}
            if "refusal" in names or any(n.endswith("_REFUSALS") for n in names):
                if "JOIN_REFUSALS" not in names:
                    out |= _strings(node.value)
        elif isinstance(node, ast.Call) and node.args:
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name == "record_refused" and isinstance(node.args[0], ast.Constant):
                out |= _strings(node.args[0])
    return out


def _sharing_modules() -> dict[str, str]:
    """The package's modules that take part in the share decision, by path: those that
    name ``chat_sharing_ineligible_reason``, ``chat_runtime_share`` or this verdict."""
    marks = ("chat_sharing_ineligible_reason", "chat_runtime_share", "fabric_session_verdict")
    out = {}
    for path in sorted(_SRC.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if path.stem == "fabric_session_verdict" or any(mark in source for mark in marks):
            out[path.relative_to(_SRC).as_posix()] = source
    return out


_MAIN_MODULES = ("acp/chat_runtime_sharing.py", "providers/chat_share.py")


@pytest.mark.xdist_group("tree_scan_fabric_session_verdict")
def test_every_join_refusal_code_in_the_source_is_in_the_table():
    modules = _sharing_modules()
    used = {rel: codes for rel, source in modules.items() if (codes := _codes(source))}
    for rel in (
        *_MAIN_MODULES,
        "acp/chat_runtime_sharing_fabric.py",
        "providers/chat_share_fabric.py",
        "limits_off.py",
        "fabric_session_verdict.py",
    ):
        assert rel in used, f"the harvest found no code in {rel}; this pin would be vacuous"
    table = {row.code for row in verdict.JOIN_REFUSALS}
    assert len(table) == len(verdict.JOIN_REFUSALS)
    missing = {rel: sorted(codes - table) for rel, codes in used.items() if codes - table}
    assert not missing, f"add these to JOIN_REFUSALS: {missing}"


def test_each_main_twin_is_a_code_mains_own_modules_give():
    main = set().union(*(_codes((_SRC / rel).read_text(encoding="utf-8")) for rel in _MAIN_MODULES))
    assert {row.main_twin for row in verdict.JOIN_REFUSALS} - {None} == main


@pytest.mark.parametrize(
    "source",
    [
        "def chat_sharing_ineligible_reason():\n    return 'x_new'\n",
        "def join_refusal(f):\n    return 'x_new' if f else ''\n",
        "async def f():\n    refusal = 'x_new'\n",
        "def f():\n    metrics.record_refused('x_new', backend=None)\n",
        "OWN_REFUSALS: Final = OTHER | {'x_new'}\n",
    ],
)
def test_the_harvest_sees_a_code_in_each_shape(source):
    assert _codes(source) == {"x_new"}

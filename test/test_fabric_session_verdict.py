"""The K0 session verdict: its answers match the checks in place today, and the join
refusal table names every code the source gives."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew

# Loaded here, so it never binds a name of session_environment this file patches.
import kiro_crew.coder.session_launch  # noqa: F401
import kiro_crew.platform.context as platform_context
from kiro_crew import fabric_session_verdict as verdict
from kiro_crew import session_environment, session_hibernate, session_mounts
from kiro_crew.acp import chat_runtime_sharing, chat_runtime_sharing_fabric, kas_engine_native
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.fabric_session_verdict import SessionFacts, Tri
from kiro_crew.metrics import chat_runtime_share
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.platform.interfaces import SessionMasks
from kiro_crew.providers import chat_share, chat_share_fabric
from kiro_crew.shared_crew import containment

_SRC = Path(kiro_crew.__file__).resolve().parent
_KEY = "chat-1-1"


@pytest.fixture(autouse=True)
def engine_reads(_floor_monkeypatch):
    """What each placement asked about the engine's own servers; the engine starts none."""
    asked = []

    def engine_native(backend, agent, work_dir, session_key):
        asked.append((backend, agent, work_dir, session_key))
        return Tri.NO

    _floor_monkeypatch.setattr(kas_engine_native, "engine_native", engine_native)
    return asked


def _facts(*, remote: bool = False) -> SessionFacts:
    return verdict.facts_at_placement(
        _KEY, remote_workspace=remote, backend=ACP_BACKEND_KAS, agent="a", work_dir="/w"
    )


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
def test_joining_is_refused_as_the_eligibility_rule_refuses_it(
    monkeypatch, sharing, bound, remote, engine_reads
):
    monkeypatch.setattr(session_mounts, "confined", lambda key: bound and key == _KEY)
    facts = _facts(remote=remote)
    assert facts == SessionFacts(
        bound_work_dir=bound, remote_workspace=remote, masks=Tri.NO, engine_native=Tri.NO
    )
    assert engine_reads == [(ACP_BACKEND_KAS, "a", "/w", _KEY)]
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


def _edition(monkeypatch, sandbox) -> None:
    monkeypatch.setattr(
        platform_context, "current_context", lambda: SimpleNamespace(sandbox=sandbox)
    )


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (SessionMasks(), Tri.NO),
        (SessionMasks(hidden_dirs=("/state",)), Tri.YES),
        (SessionMasks(readonly_dirs=("/state/a",)), Tri.YES),
        (SessionMasks(hidden_dirs=("/state",), readonly_dirs=("/state/a",)), Tri.YES),
        (SimpleNamespace(hidden_dirs=None, readonly_dirs=()), Tri.UNKNOWN),
        (RuntimeError("no answer"), Tri.UNKNOWN),
        (PlatformCompositionError("no edition"), Tri.UNKNOWN),
    ],
)
def test_masks_are_read_for_the_session_from_either_list(monkeypatch, answer, expected):
    asked = []

    def session_masks(identity):
        asked.append(identity.session_key)
        if isinstance(answer, Exception):
            raise answer
        return answer

    _edition(monkeypatch, SimpleNamespace(session_masks=session_masks))
    facts = _facts()
    assert (facts.masks, asked) == (expected, [_KEY])
    refused = "session_masks_unreadable" if expected is Tri.UNKNOWN else ""
    assert verdict.join_refusal(facts) == refused


@pytest.mark.parametrize("hard", [False, True])
def test_hard_limits_refuse_a_shared_engine_after_mains_own_refusals(monkeypatch, hard):
    monkeypatch.setattr(containment, "hard_limits_on", lambda: hard)
    facts = _facts()
    assert facts.hard_limits is hard
    assert verdict.join_refusal(facts) == ("shared_crew_hard_limits" if hard else "")
    own = SessionFacts(hard_limits=hard, bound_work_dir=True)
    assert verdict.join_refusal(own) == "session_workspace"


def test_an_edition_without_the_method_masks_nothing(monkeypatch):
    _edition(monkeypatch, SimpleNamespace())
    assert verdict.read_masks(_KEY) is Tri.NO


@pytest.mark.parametrize("masks", [None, Tri.NO, Tri.UNKNOWN, Tri.YES])
def test_only_a_masked_session_keys_its_tree(monkeypatch, masks):
    monkeypatch.setattr(chat_share, "share_tree_root_of", lambda key: f"root-of-{key}")
    tree = chat_share_fabric.mask_tree(SessionFacts(masks=masks), _KEY)
    assert tree == (f"root-of-{_KEY}" if masks is Tri.YES else "")
    assert chat_share_fabric.mask_tree(None, _KEY) == ""


@pytest.mark.parametrize(
    ("native", "refusal"),
    [
        (None, ""),
        (Tri.NO, ""),
        (Tri.YES, "session_engine_native"),
        (Tri.UNKNOWN, "session_engine_native"),
    ],
)
def test_an_engine_that_starts_servers_itself_is_not_shared(native, refusal):
    assert verdict.join_refusal(SessionFacts(engine_native=native)) == refusal


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("parent", [None, *Tri])
@pytest.mark.parametrize("child", [None, *Tri])
def test_a_child_rides_a_shared_engine_only_when_neither_side_has_engine_servers(
    shared, parent, child
):
    facts = [None if v is None else SessionFacts(engine_native=v) for v in (parent, child)]
    counted = {parent, child} & {Tri.YES, Tri.UNKNOWN}
    assert verdict.child_may_ride(*facts, serves_other_chats=shared) is (not shared or not counted)


@pytest.mark.parametrize(("resumable", "early"), [(None, True), (True, True), (False, False)])
def test_a_session_that_cannot_be_resumed_never_hibernates_early(resumable, early):
    facts = SessionFacts(resumable=resumable)
    assert verdict.may_hibernate_early(facts) is early
    assert verdict.join_refusal(facts) == "" and verdict.http_replace_scope(facts) == "all"


def test_with_every_slot_unset_no_answer_restricts_anything():
    facts = SessionFacts()
    assert facts == SessionFacts(
        masks=None, registry_declared=None, org_rule_start=None, resumable=None, engine_native=None
    )
    assert verdict.join_refusal(facts) == ""
    assert verdict.may_join_shared_engine(facts) is True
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


@pytest.mark.parametrize("on", [False, True])
def test_every_code_of_the_table_is_a_metric_reason_with_the_fabric_on(monkeypatch, on):
    """Off, main's own codes only, so main's label set is unchanged."""
    monkeypatch.setattr(chat_runtime_share, "runtime_fabric_on", lambda: on)
    points = []
    monkeypatch.setattr(
        chat_runtime_share, "emit_counter", lambda _name, attrs: points.append(attrs["reason"])
    )
    for row in verdict.JOIN_REFUSALS:
        chat_runtime_share.record_refused(row.code)
    assert points == [
        row.code if on or row.main_twin else chat_runtime_share.OTHER
        for row in verdict.JOIN_REFUSALS
    ]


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

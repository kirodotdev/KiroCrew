"""The agent a start is judged as is the agent that start runs, on every start path.

Two start paths take a backend a caller named: a new chat (``session_create`` /
``work_dispatch``), whose turns start ``kiro_agent or slot.agent``, and a
sub-agent run. Each row crosses a member record or not, a record template empty
or not, an agent named or not, a caller slot on a hooked agent or not, and a
backend configuration gives or not. For each: the agent judged equals the agent
started, and a hooked agent on a backend configuration does not give never opens
(a new chat has no card, so it is refused 409; a run with nobody to ask is
refused before its first prompt). No test asserts user-facing words.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
from source_corpus import parsed_candidates, untraced
from test_session_create_backend_guards import (  # noqa: F401 - fixtures are found by name
    _CALLER,
    _HOOKED,
    _UNGUARDED,
    _default_backend,
    _fresh_create_budget,
    _post,
    _selectable,
    _session_harness_preview_on,
    state,
)
from test_spawn_backend_guards import (  # noqa: F401 - fixtures are found by name
    _OFF,
    _drive,
    _run_info,
    _run_manager,
    agents,
    canary,
)

from kiro_crew import subagent_backend_guards as guards
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.config.loader import KiroCrewConfig, resolve_agent_bindings
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef, bind_session_execution
from kiro_crew.session_agent_selection import resolve_session_agent_bindings

#: The caller's record: none, or a record of *kind* whose template is *template*.
_RECORDS = [
    ("none", None, None),
    ("template-empty", "template", ""),
    ("template-unguarded", "template", _UNGUARDED),
    ("member-empty", "member", ""),
    ("member-unguarded", "member", _UNGUARDED),
]


@pytest.fixture
def judged(monkeypatch) -> list[str]:
    """Every agent name ``start_guards`` judged, in order."""
    names: list[str] = []
    real = guards.start_guards

    def spy(*args: Any, **kwargs: Any) -> tuple[str, tuple[str, ...]]:
        name, lost = real(*args, **kwargs)
        names.append(name)
        return name, lost

    monkeypatch.setattr(guards, "start_guards", spy)
    return names


def _turn_starts(state, target: str) -> str:  # noqa: F811
    """The agent the new chat's turns start, as their start call reads it."""
    child = state.get_slot(target)
    bindings = resolve_session_agent_bindings(
        resolve_agent_bindings,
        KiroCrewConfig.load(),
        slot_history_key(child),
        child.agent or None,
        child.project,
        agent_kind=child.agent_kind,
    )
    return bindings.kiro_agent or child.agent or guards.DEFAULT_AGENT


@pytest.mark.parametrize("configured", [False, True], ids=["unconfigured", "configured"])
@pytest.mark.parametrize("slot_agent", ["", _HOOKED], ids=["slot-plain", "slot-hooked"])
@pytest.mark.parametrize("named", ["", _UNGUARDED], ids=["unnamed", "named"])
@pytest.mark.parametrize("record", _RECORDS, ids=[r[0] for r in _RECORDS])
def test_a_new_chat_is_judged_as_the_agent_its_turns_start(
    state, judged, monkeypatch, record, named, slot_agent, configured  # noqa: F811
):
    if configured:
        _default_backend(monkeypatch, _OFF)
    caller = state.get_slot(_CALLER)
    caller.agent = slot_agent
    _row, kind, template = record
    if kind is not None:
        execution = ExecutionContext(None, MemoryStoreRef("default"), kind, template)
        bind_session_execution(slot_history_key(caller), execution)
    slots = len(state._slots)

    status, payload = _post(state, {"backend": _OFF, **({"agent": named} if named else {})})

    if status == 200:
        starts = _turn_starts(state, payload["target"])
        assert judged == [starts], payload
        assert not (starts == _HOOKED and not configured), "a hooked agent opened unasked"
    else:
        assert (status, payload["code"]) == (409, guards.REFUSED_REASON), payload
        assert judged == [_HOOKED] and not configured
        assert len(state._slots) == slots


@pytest.mark.usefixtures("agents", "healthy_host_memory", "close_subagent_managers")
@pytest.mark.parametrize("configured", [False, True], ids=["unconfigured", "configured"])
@pytest.mark.parametrize("named", ["", _HOOKED], ids=["unnamed", "named-hooked"])
@pytest.mark.parametrize(
    "record",
    [r for r in _RECORDS if r[1] == "template"] + [("template-hooked", "template", _HOOKED)],
)
def test_a_sub_agent_run_is_judged_as_the_agent_its_session_starts(
    canary, judged, record, named, configured  # noqa: F811
):
    """The parent's slot plays no part: a run's start names its own agent or none.

    A ``member`` record with an empty selection name is refused at the run's own
    start; a bot's member record runs as its worker, which
    ``test_spawn_backend_guards`` covers.
    """
    layer = canary({_OFF} if configured else {ACP_BACKEND_KAS})
    mgr = _run_manager(layer)
    _row, kind, template = record
    info = _run_info(named, _OFF)
    info.execution_context = ExecutionContext(None, MemoryStoreRef("default"), kind, template)

    raised = _drive(mgr, info, **({"acp_backend": _OFF} if configured else {}))

    opened = [agent or guards.DEFAULT_AGENT for _key, agent, _backend in layer.opened]
    expected = named or template or guards.DEFAULT_AGENT
    assert judged and set(judged) == {expected}, (judged, opened, raised)
    if expected == _HOOKED and not configured:
        assert isinstance(raised, RuntimeError) and layer.prompts == []
        assert opened in ([], [expected])
    else:
        assert opened == [expected], (opened, raised)


# --- Every start takes its agent from the one function ---------------------------

#: ``(file, call)`` of each session start under ``src/`` whose ``agent=`` it scans.
_STARTS = {
    ("dashboard/chat_turn/eager_spawn.py", "get_or_create"),
    ("dashboard/chat_turn/turn_admission.py", "_inherited_default_model"),
    ("dashboard/chat_turn/turn_admission.py", "dict"),
    ("dashboard/chat_turn/prompt_assembly.py", "run_in_embed_pool"),
}


#: The session-start calls whose ``agent=`` must come from ``requested_start_agent``.
_HAND_SPELLED_CALLS = ("get_or_create", "acquire")


def _agent_args(tree: ast.AST, calls: tuple[str, ...]) -> list[ast.expr]:
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in calls:
            found.extend(k.value for k in node.keywords if k.arg == "agent")
    return found


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _is_starting_agent(expr: ast.expr) -> bool:
    if not isinstance(expr, ast.Call):
        return False
    func = expr.func
    return (func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")) == (
        "requested_start_agent"
    )


def test_every_chat_start_takes_its_agent_from_the_one_function():
    import kiro_crew

    root = Path(kiro_crew.__file__).parent
    for rel, call in sorted(_STARTS):
        args = _agent_args(_parse(root / rel), (call,))
        assert args, f"{rel}: no {call}(agent=...) left to scan"
        assert all(_is_starting_agent(a) for a in args), f"{rel}: {call} builds its own agent"
    # No start under src/ spells the chat's agent by hand any more. A call to one of
    # these names spells the name in the file's NFKC-folded text, so only the files
    # holding one are parsed, each once, with the coverage tracer off.
    with untraced():
        for path, _text, tree in parsed_candidates(
            require_any=_HAND_SPELLED_CALLS, skip_syntax_errors=False
        ):
            for arg in _agent_args(tree, _HAND_SPELLED_CALLS):
                text = ast.unparse(arg)
                assert "slot.agent" not in text or _is_starting_agent(arg), (path, text)

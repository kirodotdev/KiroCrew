"""The agent budget facade keeps the patch seams the one module had.

``kiro_crew.agent_budget`` is a mirror facade (:mod:`kiro_crew._facade_mirror`) over the
``kiro_crew.agent_budget_price`` owner (what one session or claim costs), and keeps the
budget itself. Callers, tests and documents still reach every name as
``kiro_crew.agent_budget.<name>``, and the moved code reads its names as plain module
globals, so a patch through the facade reaches that code only because the mirror writes it
into every module holding the name.

``test/test_facade_mirror_guards.py`` holds every mirrored facade to the shared rules. These
tests pin what is particular to this facade: every name the test trees patch through it
reaches every module holding it; the owners are exactly the ``agent_budget_*.py`` siblings
and ``fabric_engine_capacity`` (the floor and the throttles the lease table reads too),
none importing the facade at run time; the code the facade keeps stays bound on it; and
every name the owner defines stays visible to type checkers.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path
from types import ModuleType

import facade_mirror_scan
import pytest
import source_corpus

from kiro_crew import _facade_mirror, agent_budget

pytestmark = pytest.mark.xdist_group(name="tree_scan_agent_budget_facade")

#: Checks ``test_facade_shared_checks.py`` runs against this module's helpers; each is
#: the same for every facade, so it is written once there and parametrized per module.
SHARED_FACADE_CHECKS = ("known_seams", "corpus_gate")

FACADE = "kiro_crew.agent_budget"
OWNER_PREFIX = "kiro_crew.agent_budget_"
CAPACITY_OWNER = "kiro_crew.fabric_engine_capacity"
PACKAGE_DIR = Path(agent_budget.__file__).resolve().parent
_THIS_FILE = Path(__file__).resolve()

#: Names the test trees are known to patch through the facade, one of each seam it has:
#: the gateway's one budget, the clock module, the cache age and the person's overdraft.
#: The scan below must find all of them, so a scanner that stops matching goes red.
_KNOWN_SEAMS = frozenset({"AGENT_BUDGET", "time", "LIMIT_TTL_SECS", "PERSON_OVERDRAFT"})

#: The code the facade keeps for itself: bound on it, never served from an owner.
_KEPT = frozenset({"logger", "AgentBudget", "AGENT_BUDGET", "PERSON_BURST_SLOTS", "_Held"})


def _index() -> _facade_mirror.MirrorIndex:
    return agent_budget.__dict__[_facade_mirror.INDEX_ATTRIBUTE]


def _owner_paths() -> dict[str, Path]:
    siblings = {
        f"{OWNER_PREFIX}{path.stem[len('agent_budget_'):]}": path
        for path in sorted(PACKAGE_DIR.glob("agent_budget_*.py"))
    }
    return {**siblings, CAPACITY_OWNER: PACKAGE_DIR / "fabric_engine_capacity.py"}


def _family() -> list[ModuleType]:
    import sys

    return [agent_budget, *(sys.modules[name] for name in _index().owners)]


def _test_tree_files() -> list[Path]:
    root = source_corpus.repo_root()
    tests = root / "test"
    out = []
    for path in source_corpus.repo_files_named(".py"):
        rel = path.relative_to(root).as_posix()
        if rel == "conftest.py" or path.is_relative_to(tests) or "/tests/" in rel:
            out.append(path)
    return out


@functools.lru_cache(maxsize=1)
def _corpus_patched_names() -> frozenset[str]:
    """Every name the test trees patch through the facade, scanned once per worker."""
    found: set[str] = set()
    for path in _test_tree_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        if "agent_budget" not in text:
            continue
        names = facade_mirror_scan.patched_names(text, {FACADE: FACADE})
        found |= names.get(FACADE, set())
    return frozenset(found)


def test_a_facade_patch_of_every_scanned_name_reaches_every_module_holding_it() -> None:
    """The reach the unsplit module had: a write to ``agent_budget.<name>`` was what every
    reader of that name read. Each module of the family that binds a patched name must
    see the patched object, and the undo must restore all of them."""
    family = _family()
    missed: dict[str, list[str]] = {}
    for name in sorted(_corpus_patched_names()):
        if not hasattr(agent_budget, name):
            continue
        sentinel = object()
        holders = [module for module in family if name in vars(module)]
        originals = {module.__name__: vars(module)[name] for module in holders}
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(agent_budget, name, sentinel)
            stale = [m.__name__ for m in holders if vars(m).get(name) is not sentinel]
            if getattr(agent_budget, name) is not sentinel:
                stale.append(FACADE)
        stale += [
            f"{m.__name__} (undo)"
            for m in holders
            if vars(m).get(name) is not originals[m.__name__]
        ]
        if stale:
            missed[name] = stale
    assert missed == {}
    assert _index().divergent() == ()


def test_a_patch_of_a_moved_figure_reaches_the_owner_and_the_facade() -> None:
    """A name both bind (a cost the budget reads and the owner's price reads) is one name:
    a write through the facade lands in both, and the undo restores both."""
    from kiro_crew import agent_budget_price

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(agent_budget, "SESSION_COST_MB", 256)
        assert (agent_budget.SESSION_COST_MB, agent_budget_price.SESSION_COST_MB) == (256, 256)
    assert agent_budget_price.SESSION_COST_MB == agent_budget.SESSION_COST_MB == 128


def test_the_owners_are_every_agent_budget_sibling_and_the_capacity_and_none_imports_the_facade() -> (
    None
):
    """``_OWNERS`` lists every ``agent_budget_*.py`` sibling and the capacity, and no owner imports the facade
    outside ``TYPE_CHECKING``."""
    assert sorted(_index().owners) == sorted(_owner_paths())
    at_run_time: dict[str, list[int]] = {}
    for owner, path in _owner_paths().items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        guarded = {
            id(stmt)
            for node in tree.body
            if isinstance(node, ast.If) and ast.unparse(node.test) == "TYPE_CHECKING"
            for stmt in ast.walk(node)
        }
        lines = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            and node.module == FACADE
            and id(node) not in guarded
        ]
        if lines:
            at_run_time[owner] = lines
    assert at_run_time == {}


def test_the_facade_binds_the_code_it_keeps_for_itself() -> None:
    """The kept code stays defined in ``agent_budget.py``: bound there, served by no owner."""
    assert sorted(_KEPT - set(vars(agent_budget))) == []
    assert sorted(_KEPT & set(_index().exports)) == []


def test_the_test_tree_walk_reaches_this_file() -> None:
    walked = {path.resolve() for path in _test_tree_files()}
    assert _THIS_FILE in walked

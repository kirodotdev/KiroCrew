"""The decision bands and budgets have one home, and every loop binds that one value.

``kiro_crew.decision_thresholds`` holds the yes and no bands, the pick bar, the risk
stop, the waits and the budgets. Every loop that asks the decision model reads them
from there, so a band moved for one cannot leave another on the old value.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew import decision_thresholds
from kiro_crew.browser_harness import decide, reflex

_PKG = Path(kiro_crew.__file__).resolve().parent

#: Each shared name, and the modules that read it under that name.
_BOUND = {
    "TEXT_WAIT_S": (decide,),
    "IMAGE_WAIT_S": (decide,),
    "YES": (decide,),
    "NO": (decide,),
    "PICK_P_MIN": (decide,),
    "BOX_CONFIDENCE_MIN": (decide,),
    "RISK_STOP": (reflex,),
    "MAX_STEPS": (reflex,),
    "DEFAULT_STEPS": (reflex,),
    "MAX_SECONDS": (reflex,),
    "DEFAULT_SECONDS": (reflex,),
    "DEFAULT_DECISIONS": (reflex,),
    "MAX_DECISIONS": (reflex,),
    "REALTIME_LATENCY_MS": (decide,),
}


@pytest.mark.parametrize("name", sorted(_BOUND))
def test_each_reader_binds_the_shared_object(name: str) -> None:
    shared = getattr(decision_thresholds, name)
    assert [m.__name__ for m in _BOUND[name] if getattr(m, name) is not shared] == []


def _assigned_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else []
        if isinstance(node, ast.AnnAssign):
            targets = [node.target]
        names |= {t.id for t in targets if isinstance(t, ast.Name)}
    return names


def test_no_loop_keeps_a_copy_of_a_shared_threshold() -> None:
    """A module-level assignment of a shared name in a loop's package would be a
    second copy that a change to the shared value leaves behind."""
    roots = (_PKG / "browser_harness", _PKG / "computer_use" / "desktop_agent")
    copies = {
        f"{path.relative_to(_PKG).as_posix()}:{name}"
        for root in roots
        for path in sorted(root.rglob("*.py"))
        for name in _assigned_names(path) & set(_BOUND)
        # The live view's own cap on the steps it keeps, not a loop's budget.
        if (path.name, name) != ("live_hub.py", "MAX_STEPS")
    }
    assert copies == set()


def test_the_copy_scan_sees_an_assignment(tmp_path: Path) -> None:
    """The scan above reads module-level assignments, so a planted copy is found."""
    planted = tmp_path / "planted.py"
    planted.write_text("YES = 0.7\nx: float = 0.5\n", encoding="utf-8")
    assert _assigned_names(planted) == {"YES", "x"}


def test_the_realtime_bar_is_the_text_wait() -> None:
    """A provider that typically answers after the wait never answers in time."""
    assert decision_thresholds.REALTIME_LATENCY_MS == decision_thresholds.TEXT_WAIT_S * 1000

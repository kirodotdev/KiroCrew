"""What this computer hands a pod is decided in one place.

``pod/sign_in.py`` decides it for the boot and for every route (``offers``,
``lend_facts``, ``resolve``). The primitives that decision is built from are found in the
source, not listed: a module that calls one outside the two allowed homes computes its own
answer, and a page or route that does so can say a mode works while the boot hands the
pod no sign-in.
"""

from __future__ import annotations

import ast
from pathlib import Path

import kiro_crew
from kiro_crew import pod_host_sign_in

_ROOT = Path(kiro_crew.__file__).resolve().parent
#: Where the primitives live, and the one module that decides from them.
_ALLOWED = {"pod_host_sign_in.py", "pod/sign_in.py"}


def _primitives() -> set[str]:
    """The lend's eligibility functions, read from ``pod_host_sign_in``'s own source."""
    tree = ast.parse(Path(pod_host_sign_in.__file__).read_text(encoding="utf-8"))
    names = {
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and not node.name.startswith("_")
    }
    wanted = {"host_can_lend", "lend_grant_held", "owner_lend_allowed", "host_socket_for_pod"}
    assert wanted <= names, f"pod_host_sign_in no longer defines {sorted(wanted - names)}"
    return wanted


def _callers(names: set[str]) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for path in sorted(_ROOT.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in names:
                found.setdefault(path.relative_to(_ROOT).as_posix(), set()).add(name)
    return found


def test_only_the_decision_calls_the_lends_primitives() -> None:
    callers = _callers(_primitives())
    assert "pod/sign_in.py" in callers, "the decision no longer reads the lend's facts"
    outside = {module: sorted(names) for module, names in callers.items() if module not in _ALLOWED}
    assert not outside, (
        "these modules decide what this computer hands a pod on their own; read "
        f"kiro_crew.pod.sign_in.offers / lend_facts instead: {outside}"
    )

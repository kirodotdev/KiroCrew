"""The gated watch's shared rules import nothing from the auto-nudge service.

``monitoring/gated_rules.py`` and ``monitoring/gated_tick.py`` are read by the auto-nudge
loop and by the Event service's watch rows. The auto-nudge package is retired once every
watch runs on Event, so the shared rules may not lean on it, at module level or
inside a function.

``kiro_crew.autonudge_judge`` is NOT an exception to that rule, because it is not part of
the service: it is the ``nudge.wake`` judge's evidence module, which both engines read and
which stays when ``autonudge_service`` and the ``kiro_crew.autonudge`` facade are deleted.
The shared rules import it, so it is held to the same rule here.
"""

from __future__ import annotations

import ast
from pathlib import Path

import kiro_crew

PACKAGE = Path(kiro_crew.__file__).resolve().parent
SHARED = ("monitoring/gated_rules.py", "monitoring/gated_tick.py", "autonudge_judge.py")
FORBIDDEN = ("kiro_crew.autonudge_service", "kiro_crew.autonudge")


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def _forbidden(module: str) -> bool:
    return any(module == name or module.startswith(name + ".") for name in FORBIDDEN)


def test_the_shared_rules_import_nothing_from_the_auto_nudge_service() -> None:
    offending = {
        relative: sorted(m for m in _imports(PACKAGE / relative) if _forbidden(m))
        for relative in SHARED
    }
    assert {k: v for k, v in offending.items() if v} == {}


def test_the_scan_sees_a_function_level_import(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        "def f():\n    from kiro_crew.autonudge_service import gate\n", encoding="utf-8"
    )
    assert any(_forbidden(m) for m in _imports(sample))


def test_the_judge_s_evidence_module_is_not_read_as_the_service() -> None:
    assert not _forbidden("kiro_crew.autonudge_judge")
    assert _forbidden("kiro_crew.autonudge")
    assert _forbidden("kiro_crew.autonudge_service.gate")

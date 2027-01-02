"""What ``events/`` still borrows from the auto-nudge service, by module and name.

The auto-nudge package is deleted once every watch runs on the Event service, so Event
may lean on it only for the names listed here, and the step that deletes it moves each
first (``pr6f-design.md``, section 5). A new import of the package under ``events/``, a
new name from it, or a listed ``model`` name read at module level fails here; so does a
row nothing imports any more, so the list only shrinks.
"""

from __future__ import annotations

import ast
from pathlib import Path

import kiro_crew

PACKAGE = Path(kiro_crew.__file__).resolve().parent
SERVICE = "kiro_crew.autonudge_service"

#: (file under the package, module, name): imported where, and why it is still there.
ALLOWED = {
    (
        "events/ledger_source.py",
        "kiro_crew.autonudge_service.patrol_floor",
        "_PATROL_BACKSTOP_SECS",
    ): "module top: the patrol backstop a ledger watch shares with the loop",
    (
        "events/ledger_source.py",
        "kiro_crew.autonudge_service.patrol_floor",
        "_STAMP_SKEW_SECS",
    ): "module top: the stamp skew the same backstop reads",
    (
        "events/pr_watch.py",
        "kiro_crew.autonudge_service.model",
        "keep_monitor_budget_awake",
    ): "inside a function: the runtime budget reads awake time, on the loop's clock",
    (
        "events/pr_watch_gated.py",
        "kiro_crew.autonudge_service.model",
        "runtime_elapsed",
    ): "inside a function: a gated row's runtime budget and wake header, on the loop's clock",
    (
        "events/pr_watch_gated.py",
        "kiro_crew.autonudge_service.model",
        "nudge_cycle_header",
    ): "inside a function: the [auto-nudge cycle N] header a gated wake opens with",
    (
        "events/pr_watch_gated.py",
        "kiro_crew.autonudge_service.model",
        "terminal_wake_line",
    ): "inside a function: the [monitor finished] line of a gated watch's final turn",
    (
        "events/pr_watch_gated.py",
        "kiro_crew.autonudge_service.model",
        "credit_held_runtime",
    ): "inside a function: a released approval hold hands its span back, as the loop's does",
    (
        "events/pr_watch_gated.py",
        "kiro_crew.autonudge_service.model",
        "SUBJECT_READ_SECS",
    ): "inside a function: how often a held gated row reads its pull request, as a held loop",
}

#: ``model`` names Event may read only inside a function, never at module level.
FUNCTION_ONLY = {"kiro_crew.autonudge_service.model"}


def _service_imports(path: Path) -> list[tuple[str, str, bool]]:
    """``(module, name, at module level)`` for every import of the service in *path*."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    top = {id(node) for node in tree.body}
    found: list[tuple[str, str, bool]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(SERVICE):
            found.extend((node.module, alias.name, id(node) in top) for alias in node.names)
        elif isinstance(node, ast.Import):
            found.extend(
                (alias.name, "", id(node) in top)
                for alias in node.names
                if alias.name.startswith(SERVICE)
            )
    return found


def _all() -> dict[tuple[str, str, str], bool]:
    rows: dict[tuple[str, str, str], bool] = {}
    for path in sorted((PACKAGE / "events").rglob("*.py")):
        relative = path.relative_to(PACKAGE).as_posix()
        for module, name, at_top in _service_imports(path):
            rows[(relative, module, name)] = at_top
    return rows


def test_events_import_from_the_service_only_what_the_list_allows() -> None:
    assert sorted(set(_all()) - set(ALLOWED)) == []


def test_every_row_of_the_list_is_still_needed() -> None:
    assert sorted(set(ALLOWED) - set(_all())) == []


def test_the_model_helpers_are_read_inside_functions() -> None:
    assert [key for key, at_top in _all().items() if at_top and key[1] in FUNCTION_ONLY] == []


def test_the_scan_sees_both_import_forms(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        "import kiro_crew.autonudge_service.gate\n"
        "def f():\n    from kiro_crew.autonudge_service.model import runtime_elapsed\n",
        encoding="utf-8",
    )
    assert sorted(_service_imports(sample)) == [
        ("kiro_crew.autonudge_service.gate", "", True),
        ("kiro_crew.autonudge_service.model", "runtime_elapsed", False),
    ]

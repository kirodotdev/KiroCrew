"""Sibling of ``rf_switch_guards.py``: the row a guard's finding asks for, spelled out.

A guard that finds something no table lists (a seam, a Guard 4 row, a twin, a switch-on
difference, a switch-off exception) prints the file and the line to add under its finding,
so the author does not learn each table's columns from its failure. This module only words
those lines: no guard asks it whether a finding is one.

A part only a person knows is left as ``<...>`` or as a ``TODO`` reason, so a line pasted
unread stays red where that part is judged: the line is a form, not a permission. A
finding that is a defect (switch off differs from main, a pin no ledger may hold) gets no
line.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import ModuleType
from typing import Iterable

DATA_FILE = "test/runtime_fabric_guard_data.py"
GUARD4_FILE = "test/runtime_fabric_guard4_rows.tsv"
GUARD3_FILE = "test/runtime_fabric_guard3_ids.tsv"
MOVED_FILE = "test/runtime_fabric_moved_names.tsv"
EXCEPTIONS_FILE = "test/runtime_fabric_off_exceptions.tsv"
LEDGER_FILE = "test/runtime_fabric_on_differs.tsv"
#: black's line length here (pyproject.toml): a longer entry is printed split as black does.
_LINE = 100


def add(where: str, *rows: str, then: str = "") -> str:
    """The lines under a finding: *rows*, as they go into *where*."""
    noun = "this row" if len(rows) == 1 else "these rows"
    return "\n".join([f"  add {noun} to {where}:", *rows, *([f"  {then}"] if then else [])])


def seam(module: str, qual: str) -> str:
    """An entry of ``SWITCH_SEAMS`` (or ``OFF_PINNED``) for one function."""
    line = f'    ("{module}", "{qual}"),'
    if len(line) + 4 <= _LINE:
        return f"    {line}"
    return f'        (\n            "{module}",\n            "{qual}",\n        ),'


def seam_hint(module: str, qual: str) -> str:
    return add(
        f"{DATA_FILE}, SWITCH_SEAMS",
        seam(module, qual),
        then="then `off-projection` prints its Guard 4 row",
    )


def guard4_row(
    g: ModuleType, data: ModuleType, module: str, qual: str, root: Path, kind: str = ""
) -> str | None:
    """The whole ``runtime_fabric_guard4_rows.tsv`` line ``pin`` writes for one function
    (*kind* ``ungated`` for a main function edited without a switch read), or None where
    main at ``MAIN_BASE`` is not in this clone: its columns cannot be known there."""
    rev = getattr(data, "MAIN_BASE", "")
    if not rev or g._gm._commit(g.REPO, rev) is None:
        return None
    lanes = getattr(data, "FILE_LANE", {})
    new, _log = g.pin({(module, qual)}, {}, data, rev, root, lambda rel: lanes.get(rel, "?"))
    row = new.get((module, qual))
    if row is None:
        return None
    if kind:
        row.kind, row.reason = kind, g.TODO_REASON
    return "\t".join(getattr(row, field) for field in g.ROW_FIELDS)


def guard4_hint(
    g: ModuleType, data: ModuleType, module: str, qual: str, root: Path, kind: str = ""
) -> str:
    row = guard4_row(g, data, module, qual, root, kind)
    if row is None:
        return (
            "  its row needs main's side, which this clone lacks: in a full clone run\n"
            f"  python3 scripts/rf_switch_guards.py off-projection --paths src/{module.replace('.', '/')}.py"
        )
    todo = "TODO" in row.split("\t")[g.ROW_FIELDS.index("reason")]
    then = "read our lines against main's, then write the reason in place of TODO" if todo else ""
    return add(GUARD4_FILE, row, then=then)


def exception_row(root: Path, differs: str) -> str:
    """The next ``runtime_fabric_off_exceptions.tsv`` line, for a ruled difference."""
    held = (root / EXCEPTIONS_FILE).read_text(encoding="utf-8").splitlines()[1:]
    return f"{len([r for r in held if r]) + 1}\t{differs}\t<who sees it>\t`<file.py::the test that pins it>`"


def off_load_hint(root: Path, module: str) -> str:
    """For a module a switch-off start loads and main's does not."""
    return "\n".join(
        (
            f"  if it need not load off, load it on the on branch only; if it is ruled, or holds main's "
            f'moved code (then it is a BYTE_MOVE entry, `"{module}": "<lane>"`),',
            add(
                f"{DATA_FILE}, OFF_BOOT_EXCEPTIONS",
                f'    "{module}": "<the line that loads it, and why main loads none>",',
            ),
            add(
                EXCEPTIONS_FILE,
                exception_row(root, f"`{module}` is loaded; main has no such module"),
            ),
        )
    )


def off_settings_hint(root: Path, lines: Iterable[str]) -> str:
    """For ``judge_off_settings`` *lines*: the rows of each path served off that main lacks."""
    head = "served off, not by main: "
    paths = [line[len(head) :] for line in lines if line.startswith(head)]
    if not paths:
        return ""
    said = ", ".join(f"`{p}`" for p in paths)
    entries = [f'    "{p}",' for p in paths]
    return "\n".join(
        (
            "  hide it off; if it is ruled,",
            add(f"{DATA_FILE}, OFF_SETTINGS_EXTRA", *entries),
            add(EXCEPTIONS_FILE, exception_row(root, f"The settings registry serves {said}")),
        )
    )


def off_all_hint(module: str, names: Iterable[str]) -> str:
    """For names a module's ``__all__`` lists off that main's does not."""
    listed = ", ".join(json.dumps(n) for n in sorted(names))
    return add(f"{DATA_FILE}, OFF_ALL_ADDED", f'    "{module}": frozenset({{{listed}}}),')


def moved_hint(names: Iterable[tuple[str, str]]) -> str:
    """For names main binds in a module that this tree's same module no longer answers."""
    rows = [f"{old}\t{name}\t<new module>:{name}\tmoved" for old, name in sorted(names)]
    return add(
        MOVED_FILE,
        *rows,
        then="and raise the count in test_s6_the_data_file_holds_one_row_per_name",
    )


def twin_row(source: str, digest: str, reconciled: str, own: bool) -> str:
    """The twin-table line of a function no row lists."""
    twins = "<the twin: kiro_crew.some_fabric:function, more after a comma>"
    return "\t".join((source, digest, twins) if own else (source, digest, reconciled, "", twins))


def guard3_hint(new: Iterable[str]) -> str:
    """For the ids Guard 3 calls ``new``. An id whose COPY-NAME row does not fit its
    failure has a row already, a collection error (no ``::``) is no test, and a fixture
    error is fixed, not listed: none gets one."""
    ids = [
        tid
        for tid in new
        if "::" in tid and " [COPY-NAME," not in tid and " [failed on " not in tid
    ]
    if not ids:
        return ""
    rows = [
        f"{tid}\t<class>\t<lane>\t<why main's test fails off though off is main>" for tid in ids
    ]
    return add(
        GUARD3_FILE,
        *rows,
        then="class: MOVED-SEAM, HELPER, RULED or COPY-NAME; a real difference off is fixed, not listed",
    )


def ledger_hint(reds: Iterable[str]) -> str:
    """For the ids the ON lane calls unexplained."""
    rows = [f"{tid}\t<row>\tintended_row_ok\t<what differs on, by design>" for tid in reds]
    if not rows:
        return ""
    return add(
        f"{LEDGER_FILE}, in id order",
        *rows,
        then="row: the line of test/runtime_fabric_on_rows.tsv that says it; a defect on is fixed, not listed",
    )

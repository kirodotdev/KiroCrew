"""Sibling of ``rf_switch_guards.py``: ``repin``, the one re-pin after a merge of main.

After the branch merges main, the main the tree holds (``main_in_tree``) is newer than
``MAIN_BASE``, and ``pin`` refuses until the two agree. ``repin`` does the whole step:

1. takes that main as ``MAIN_BASE``, and writes it to
   ``test/runtime_fabric_guard_data.py`` only once step 5 ran and needs no person, so
   until then every ``repin`` starts from the old one with the same test files due;
2. re-pins every Guard 4 row against it (``pin``), adds an ``ungated`` row for each main
   function the tree now edits without a switch read and drops the ``ungated`` rows of
   those it no longer edits. ``pin`` puts ``TODO_REASON`` back on a shaped or ungated
   row whose main function changed, so ``G4-no-reason`` asks a person to read it again;
3. prints only what a person reads: a new or dropped row, a kind or ``delta`` (our
   ordered ``-``/``+`` lines against main's function) that changed, a reason set
   back to ``TODO``, and one that still reads ``TODO`` from an earlier run. A row whose
   digest moved only with main's edit merged is counted;
4. lists the twin rows whose main function main changed (``rf_switch_guards_twins``):
   a person carries main's change into each twin, then runs ``pin-twins``;
5. runs Guard 3 on the test files both this branch and main changed since the old
   ``MAIN_BASE`` (``--no-guard3`` prints the command instead) and prints what needs a
   person: an id that needs a class or passes now, a file that ran no test, a run that
   did not finish.

Exit 0 when nothing needs a person, 1 when a printed item does, 2 when the main the tree
holds is not named here. Once this PR has landed there is nothing to re-pin (exit 0).
Like the rest of Guard 4 it reads main through ``rf_switch_guards.REPO``, so *root* is
that repository.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import ModuleType

#: The line of the guard data module this command rewrites.
_MAIN_BASE = re.compile(r'^MAIN_BASE = "([0-9a-f]{7,64})"$', re.M)


def bump_main_base(path: Path, held: str) -> str:
    """Set ``MAIN_BASE`` in the data module at *path* to *held* (12 hex digits) and
    return the value it had."""
    text = path.read_text(encoding="utf-8")
    found = _MAIN_BASE.search(text)
    if found is None:
        raise RuntimeError(f"repin: no MAIN_BASE line in {path}")
    path.write_text(text[: found.start(1)] + held[:12] + text[found.end(1) :], encoding="utf-8")
    return found.group(1)


def row_changes(old: dict, new: dict, todo: str) -> tuple[list[str], int, int]:
    """What a person reads after a re-pin, how many of those lines need a person, and how
    many rows moved only with main's edit merged (digest changed, nothing else)."""
    lines: list[str] = []
    needs = quiet = 0
    for key in sorted(set(old) | set(new)):
        name = f"{key[0]}:{key[1]}"
        was, now = old.get(key), new.get(key)
        if was is None:
            lines.append(f"new    {name} ({now.kind}){': ' + now.reason if now.reason else ''}")
            needs += now.reason.startswith("TODO")
            continue
        if now is None:
            lines.append(f"gone   {name} ({was.kind})")
            continue
        said = len(lines)
        if was.kind != now.kind:
            lines.append(f"kind   {name}: {was.kind} -> {now.kind}")
        if was.delta != now.delta:
            lines.append(f"delta  {name} ({now.kind}): {was.delta or '-'} -> {now.delta or '-'}")
        if now.reason == todo and was.reason != todo:
            lines.append(f"reason {name} ({now.kind}): main's function changed; was: {was.reason}")
        todo_left = now.reason.startswith("TODO")
        if todo_left and len(lines) == said:
            lines.append(f"todo   {name} ({now.kind}): its reason is not written yet")
        if len(lines) > said:
            needs += todo_left
        elif was.digest != now.digest:
            quiet += 1
    return lines, needs, quiet


def affected_tests(gm: ModuleType, root: Path, old: str, held: str) -> list[str]:
    """The test files Guard 3 runs again: ``test/**/test_*.py`` files this branch modifies
    against *held* that main changed between *old* and *held*, so their main copy moved."""

    def names(*args: str) -> set[str]:
        proc = gm._git(root, "diff", "--name-only", "-z", *args, "--", "test")
        if proc.returncode:
            raise RuntimeError(f"git diff {' '.join(args)}: {proc.stderr.strip()}")
        return {p for p in proc.stdout.split("\0") if p}

    both = names("--diff-filter=M", held, "HEAD") & names(old, held)
    return sorted(p for p in both if Path(p).name.startswith("test_") and p.endswith(".py"))


def _guard4(g: ModuleType, gu: ModuleType, data: ModuleType, root: Path, held: str, rows: dict):
    """The Guard 4 rows re-pinned against *held*, with the ungated set recomputed."""
    edited = set(gu.edited_main_functions(g, data, root, held))
    ungated = {k for k, row in rows.items() if row.kind == gu.UNGATED}
    keep = {k: row for k, row in rows.items() if k not in ungated - edited}
    seams = set(data.SWITCH_SEAMS) | g.copy_seams(root, data) | set(data.OFF_PINNED) | edited
    lane_of = lambda rel: data.FILE_LANE.get(rel, "?")  # noqa: E731
    pinned, log = g.pin(seams, keep, data, held, root, lane_of)
    for key in edited - ungated:
        if key in pinned and key not in rows:
            pinned[key].kind, pinned[key].reason = gu.UNGATED, g.TODO_REASON
    return {**keep, **pinned}, log


def _twins(g: ModuleType, gm: ModuleType, root: Path, held: str, why: str) -> list[str]:
    """One line per twin row whose main function main changed: a person ports it."""
    gt = g._sibling("rf_switch_guards_twins")
    how = gt.Shape(held, None, False, why)
    out = []
    for row in gt.read_table(root, own=False):
        verdict = gt.judge(g, gm, root, row, how, frozenset())
        if not verdict.ok:
            first = verdict.why.splitlines()[0]
            out.append(
                f"twin   {row.source}: {first} Port {', '.join(row.twins)}, then: "
                f"python3 scripts/rf_switch_guards.py pin-twins {row.source}"
            )
    return out


def _guard3(g: ModuleType, data: ModuleType, files: list[str], held: str, workers: str):
    """Guard 3 on *files* against *held*: the lines to print and how many need a person."""
    runnable, skipped = g.runnable_main_tests(files, held)
    lines = [f"guard3 skip {rel}: {why}" for rel, why in skipped]
    if not runnable:
        return lines, 0
    out = g._g3.artifact_dir(g.REPO, held)
    report, code = g.run_main_tests(runnable, held, workers, [], out)
    verdict = g.judge_run(
        report, code, runnable, data.GUARD3_KNOWN, data.MUST_BE_ZERO, data.GUARD3_ALL_SKIP
    )
    needs = 0
    for key in g._g3.RED_KEYS:
        for tid in verdict[key]:
            lines.append(f"guard3 {key}: {tid}")
            needs += 1
    if hint := g._rows.guard3_hint(verdict["new"]):
        lines.append(hint)
    record = {"main": held, "files": runnable, "pytest_exit": code, "verdict": verdict}
    g._g3.write_artifact(out, {**record, "pytest_args": [], "red": bool(needs)})
    where = g._g3.shown(out, g.REPO)
    lines.append(f"guard3: {len(runnable)} file(s), pytest exit {code}, evidence {where}")
    return lines, needs


def repin(
    g: ModuleType,
    data: ModuleType,
    root: Path,
    rows_path: Path,
    data_path: Path,
    guard3_workers: str | None,
) -> int:
    """The whole re-pin after a merge of main (the module docstring); returns the exit."""
    gm, gu = g._gm, g._sibling("rf_switch_guards_ungated")
    held, why = gm.main_in_tree(root, data.MAIN_BASE)
    if held is None and why.startswith(f"{gm.LANDED}:"):
        print(f"repin: nothing to re-pin, {why}")
        return 0
    if held is None:
        print(f"repin: the main this tree holds is not named here: {why} ({gm.SPEC})")
        return 2
    old = data.MAIN_BASE
    moved = held != gm._commit(root, old)
    if moved:
        data.MAIN_BASE = held[:12]
    before = g.read_rows(rows_path)
    after, log = _guard4(g, gu, data, root, held, before)
    g.write_rows(after, rows_path)
    lines, needs, quiet = row_changes(before, after, g.TODO_REASON)
    skips = [f"skip   {line[5:]}" for line in log if line.startswith("skip ")]
    lines += skips
    needs += len(skips)  # a row kept unread: ``off-projection`` is red on it
    twins = _twins(g, gm, root, held, why)
    lines += twins
    needs += len(twins)
    files = affected_tests(gm, root, old, held)
    if files and guard3_workers is None:
        lines.append(
            "guard3 to run: python3 scripts/rf_switch_guards.py main-tests --paths "
            + " ".join(files)
        )
        due = 1
    elif files:
        more, due = _guard3(g, data, files, held, guard3_workers)
        lines += more
    else:
        due = 0
    needs += due
    if moved and due:  # the diff since the old value is what names the tests still due
        print(f"MAIN_BASE stays {old} until repin runs Guard 3 with nothing for a person")
    elif moved:
        bump_main_base(data_path, held)
        print(f"MAIN_BASE {old} -> {held[:12]} ({why})")
    for line in lines:
        print(line)
    print(
        f"repin: {len(after)} Guard 4 row(s) against {held[:12]}, {quiet} moved only with "
        f"main's edit; {len(files)} test file(s) for Guard 3; "
        + (f"{needs} item(s) need a person ({gm.SPEC})" if needs else "nothing needs a person")
    )
    return 1 if needs else 0

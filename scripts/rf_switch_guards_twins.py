"""Sibling of ``rf_switch_guards.py``: the twin pins.

A twin is a function in a fabric-only module written from another function: the
switch-on copy of its logic. The switch guards prove only that switch off equals main, so
a fix on main to the function a twin was written from stays green there while the twin
keeps main's old lines (DEF-1). This pin is how that fix reaches the person who must port
it. Two tables, read by ``test_fabric_copies_follow_main.py``:

``test/runtime_fabric_twin_sources.tsv`` (``main  main_digest  reconciled  span  twins``)
    A main function, the digest of main's own function at ``reconciled`` (the main commit
    the twins were last reconciled with), an optional span and the twins. Before this PR
    lands a row is judged against main's function at the main the tree holds
    (``main_in_tree``: the first parent of CI's merge, the main a merge of main brought
    in), so every clone shape judges main's edits and none judges the branch's own.
    ``span`` is empty for the whole function, or a JSON list of ``[anchor, count]``: the
    statement whose first line holds *anchor* and the *count* statements from it in its
    block, for a twin that copied only that part of a long function.
``test/runtime_fabric_twin_own_sources.tsv`` (``source  digest  twins``)
    A function of this branch's own (main has none) that a twin was written from, with the
    digest of its switch-off projection. Judged on the tree.

Once the PR has landed (``main_in_tree`` says ``landed:``), both tables are diff-scoped
(D5f): a row is judged only when the change's own diff edits its function, and it must then
be re-pinned in that same change. Where the main the tree holds cannot be named, a main row
skips naming why. Re-pin with ``python3 scripts/rf_switch_guards.py pin-twins ROW...``
(``all`` for every row).
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

MAIN_TABLE = "test/runtime_fabric_twin_sources.tsv"
OWN_TABLE = "test/runtime_fabric_twin_own_sources.tsv"
MAIN_FIELDS = ("main", "main_digest", "reconciled", "span", "twins")
OWN_FIELDS = ("source", "digest", "twins")
#: The statement lists a span anchor is looked for in, at any depth (with the bodies of
#: ``except`` and ``case`` clauses).
_BLOCKS = ("body", "orelse", "finalbody")
#: git's answers for a blob a partial clone lacks while lazy fetching is off.
_ABSENT = re.compile(
    r"could not fetch [0-9a-f]{40,64} from promisor remote|bad object|missing blob object"
)
#: The lines of ``git log -L`` a failure message shows before it cuts the rest.
_HISTORY_LINES = 80


@dataclass
class TwinRow:
    """One row of either table: *source* is ``module:qual``, *digest* its pinned digest."""

    source: str
    digest: str
    twins: tuple[str, ...]
    reconciled: str = ""
    span: tuple[tuple[str, int], ...] = ()
    own: bool = False

    @property
    def module(self) -> str:
        return self.source.split(":", 1)[0]

    @property
    def qual(self) -> str:
        return self.source.split(":", 1)[1]


def read_table(repo: Path, own: bool) -> list[TwinRow]:
    path = repo / (OWN_TABLE if own else MAIN_TABLE)
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines()[1:]:
        if not line:
            continue
        if own:
            source, digest, twins = line.split("\t")
            rows.append(TwinRow(source, digest, tuple(twins.split(",")), own=True))
            continue
        source, digest, reconciled, span, twins = line.split("\t")
        spans = tuple((a, int(n)) for a, n in json.loads(span)) if span else ()
        rows.append(TwinRow(source, digest, tuple(twins.split(",")), reconciled, spans))
    return rows


def write_table(repo: Path, rows: list[TwinRow], own: bool) -> None:
    body = ["\t".join(OWN_FIELDS if own else MAIN_FIELDS)]
    for r in sorted(rows, key=lambda r: r.source):
        twins = ",".join(r.twins)
        if own:
            body.append("\t".join((r.source, r.digest, twins)))
        else:
            span = json.dumps([list(s) for s in r.span]) if r.span else ""
            body.append("\t".join((r.source, r.digest, r.reconciled, span, twins)))
    (repo / (OWN_TABLE if own else MAIN_TABLE)).write_text("\n".join(body) + "\n", "utf-8")


# ── reading a function ───────────────────────────────────────────────────────────


class Unread(Exception):
    """The source cannot be read in this clone (a blob a blobless clone lacks)."""


def module_paths(module: str) -> tuple[tuple[str, bool], ...]:
    parts = Path("src", *module.split("."))
    return (
        (parts.with_suffix(".py").as_posix(), False),
        ((parts / "__init__.py").as_posix(), True),
    )


def source_at(
    gm: ModuleType, repo: Path, rev: str | None, module: str
) -> tuple[str, bool, str] | None:
    """``(text, is_package, path)`` of *module* in the tree at *repo* (*rev* None) or in
    git at *rev*; None when it is not there. A blob the clone lacks raises :class:`Unread`."""
    for rel, pkg in module_paths(module):
        if rev is None:
            if (repo / rel).is_file():
                return (repo / rel).read_text(encoding="utf-8"), pkg, rel
            continue
        listed = gm._git(repo, "ls-tree", "-z", "--name-only", rev, "--", rel)
        if listed.returncode or rel not in listed.stdout.split("\0"):
            continue
        shown = gm._git(repo, "show", f"{rev}:{rel}")
        if shown.returncode == 0:
            return shown.stdout, pkg, rel
        if _ABSENT.search(shown.stderr):
            raise Unread(f"main's blob of {rel} at {rev[:11]} is not in this blobless clone")
        raise RuntimeError(f"git show {rev}:{rel}: {shown.stderr.strip()}")
    return None


def _statements(fn: ast.AST) -> list[tuple[ast.stmt, list[ast.stmt], int]]:
    """Every statement of *fn* at any depth, with the list it sits in and its index."""
    out: list[tuple[ast.stmt, list[ast.stmt], int]] = []

    def walk(stmts: list[ast.stmt]) -> None:
        for i, stmt in enumerate(stmts):
            out.append((stmt, stmts, i))
            for block in _BLOCKS:
                inner = getattr(stmt, block, None)
                if isinstance(inner, list):
                    walk(inner)
            for part in [*getattr(stmt, "handlers", []), *getattr(stmt, "cases", [])]:
                walk(part.body)

    walk(getattr(fn, "body", []))
    return out


def body_digest(
    g: ModuleType, found: tuple[str, bool, str], row: TwinRow, copies: frozenset[str]
) -> tuple[str, int, int]:
    """The digest of *row*'s function (switch folded off, Guard 4's projection) in
    *found*, or of its span, and the function's first and last line there. Raises
    KeyError when the function is gone and ValueError when a span anchor is."""
    text, is_package, _rel = found
    node = g.find_function(ast.parse(text), row.qual)
    if node is None:
        raise KeyError(row.qual)
    lines = (node.lineno, node.end_lineno or node.lineno)
    projected = g.project(text, row.module, row.qual, copies, is_package)
    if not row.span:
        return str(g.digest_of(projected)), *lines
    fn = g.find_function(ast.parse(str(projected)), row.qual.rsplit(".", 1)[-1])
    order = _statements(fn)
    parts = []
    for anchor, count in row.span:
        hits = [(b, i) for s, b, i in order if anchor in ast.unparse(s).split("\n", 1)[0]]
        if len(hits) != 1:
            raise ValueError(f"span anchor {anchor!r} matches {len(hits)} statements, not 1")
        block, i = hits[0]
        parts.append(g._canon(block[i : i + count]))
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16], *lines


# ── the shape of the clone ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class Shape:
    """How this clone judges the rows: against *held* (the main the tree holds, before
    the landing), against the change from *base* (after it), or neither, with *why*."""

    held: str | None
    base: str | None
    landed: bool
    why: str


def change_base(gm: ModuleType, repo: Path) -> str | None:
    """Once landed, the commit this change is measured from: the merge-base of HEAD with
    a main ref when that is not HEAD (a branch), else HEAD's first parent (a push to
    main, GitHub's merge of a later PR). None when that parent is not in the clone."""
    head = gm._commit(repo, "HEAD")
    for ref in gm.MAIN_REFS:
        if gm._commit(repo, ref) is None:
            continue
        found = gm._git(repo, "merge-base", "HEAD", ref)
        if found.returncode == 0 and found.stdout.strip() != head:
            return found.stdout.strip()
    return gm._commit(repo, "HEAD^1")


def shape(gm: ModuleType, repo: Path, pinned: str) -> Shape:
    held, why = gm.main_in_tree(repo, pinned)
    if held is not None:
        return Shape(held, None, False, why)
    if why.startswith(f"{gm.LANDED}:"):
        return Shape(None, change_base(gm, repo), True, why)
    return Shape(None, None, False, why)


# ── the verdict ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Verdict:
    ok: bool
    skip: bool
    why: str


def _pin_hint(gm: ModuleType, row: TwinRow) -> str:
    return f"  python3 scripts/rf_switch_guards.py pin-twins {row.source}\n({gm.SPEC})"


def _history(
    gm: ModuleType, repo: Path, rel: str, lines: tuple[int, int], since: str, held: str
) -> str:
    """``git log -L`` of the function's lines since *since*: run when the clone holds
    *since* (and cut at :data:`_HISTORY_LINES`), else only the command to run."""
    cmd = ["log", "-L", f"{lines[0]},{lines[1]}:{rel}", f"{since}..{held[:12]}"]
    shown = "git " + " ".join(cmd)
    if gm._commit(repo, since) is None:
        return f"  {shown}   (run it in a full clone)"
    log = gm._git(repo, *cmd, "--no-color")
    if log.returncode:
        return f"  {shown}   (git: {log.stderr.strip()[:200]})"
    body = log.stdout.splitlines()
    more = len(body) - _HISTORY_LINES
    cut = body[:_HISTORY_LINES] + ([f"... {more} more lines"] if more > 0 else [])
    return f"  {shown}\n" + "\n".join(f"    {line}" for line in cut)


def judge(
    g: ModuleType, gm: ModuleType, repo: Path, row: TwinRow, how: Shape, copies: frozenset[str]
) -> Verdict:
    """Whether *row* holds in the clone at *repo*, judged the way *how* says."""
    twins = ", ".join(row.twins)
    if how.landed:
        return _judge_change(g, gm, repo, row, how, twins, copies)
    if row.own:
        return _judge_own(g, gm, repo, row, twins, copies)
    if how.held is None:
        return Verdict(
            False, True, f"main's {row.source} is not judged here: {how.why} ({gm.SPEC})"
        )
    try:
        found = source_at(gm, repo, how.held, row.module)
    except Unread as exc:
        return Verdict(False, True, f"{exc}: the depth-2 jobs judge {row.source}")
    if found is None:
        return Verdict(
            False,
            False,
            (
                f"main at {how.held[:11]} has no {row.module}: main moved or removed the function "
                f"{twins} was written from. Find where it went, then move or drop its row in "
                f"{MAIN_TABLE} ({gm.SPEC})"
            ),
        )
    try:
        now, first, last = body_digest(g, found, row, frozenset())
    except (KeyError, ValueError) as exc:
        return Verdict(
            False,
            False,
            (
                f"main's {row.source} at {how.held[:11]}: {exc}. Main moved or reshaped what "
                f"{twins} was written from: find it, then fix the row in {MAIN_TABLE} ({gm.SPEC})"
            ),
        )
    if now == row.digest:
        return Verdict(True, False, "")
    return Verdict(
        False,
        False,
        (
            f"main changed {row.source} after {row.reconciled}, the main {twins} was reconciled "
            f"with (digest {now} at {how.held[:11]}, pinned {row.digest}). Main's change:\n"
            f"{_history(gm, repo, found[2], (first, last), row.reconciled, how.held)}\n"
            f"Carry it into each twin (or note why it does not apply), then re-pin after the "
            f"merge of main:\n{_pin_hint(gm, row)}"
        ),
    )


def _judge_own(
    g: ModuleType, gm: ModuleType, repo: Path, row: TwinRow, twins: str, copies: frozenset[str]
) -> Verdict:
    """An own row before the landing: the tree's function, a plain ratchet."""
    found = source_at(gm, repo, None, row.module)
    try:
        if found is None:
            raise KeyError(row.module)
        now, *_ = body_digest(g, found, row, copies)
    except (KeyError, ValueError) as exc:
        return Verdict(
            False,
            False,
            (f"{row.source}: {exc} is gone: move or drop its row in {OWN_TABLE} ({gm.SPEC})"),
        )
    if now == row.digest:
        return Verdict(True, False, "")
    return Verdict(
        False,
        False,
        (
            f"{row.source} changed since {twins} was written from it (digest {now}, pinned "
            f"{row.digest}). Carry the change into each twin (or note why it does not apply), "
            f"then re-pin:\n{_pin_hint(gm, row)}"
        ),
    )


def _judge_change(
    g: ModuleType,
    gm: ModuleType,
    repo: Path,
    row: TwinRow,
    how: Shape,
    twins: str,
    copies: frozenset[str],
) -> Verdict:
    """Landed (D5f): judged only when this change edits the row's function, which must
    then be re-pinned in the same change."""
    if how.base is None:
        return Verdict(False, True, f"{how.why}, and the change's base is not in this clone")
    try:
        before = source_at(gm, repo, how.base, row.module)
    except Unread as exc:
        return Verdict(False, True, f"{exc}: the depth-2 jobs judge {row.source}")
    after = source_at(gm, repo, None, row.module)
    table = OWN_TABLE if row.own else MAIN_TABLE

    def digest(found: tuple[str, bool, str] | None) -> str | None:
        try:
            return body_digest(g, found, row, copies)[0] if found is not None else None
        except (KeyError, ValueError):
            return None

    old, new = digest(before), digest(after)
    if old == new or new == row.digest:
        return Verdict(True, False, "")
    if new is None:
        return Verdict(
            False,
            False,
            (
                f"this change removes or reshapes {row.source}, which {twins} was written from: "
                f"move or drop its row in {table} in the same change ({gm.SPEC})"
            ),
        )
    return Verdict(
        False,
        False,
        (
            f"this change edits {row.source}, which {twins} was written from, and does not "
            f"re-pin it (digest {new}, pinned {row.digest}). Carry the change into each twin (or "
            f"note why it does not apply), then re-pin in the same change:\n{_pin_hint(gm, row)}"
        ),
    )


def twins_gone(g: ModuleType, repo: Path, row: TwinRow) -> list[str]:
    """The twins of *row* this tree no longer holds."""
    gone = []
    for twin in row.twins:
        module, qual = twin.split(":", 1)
        path = next(
            (repo / rel for rel, _pkg in module_paths(module) if (repo / rel).is_file()), None
        )
        tree = ast.parse(path.read_text(encoding="utf-8")) if path is not None else None
        if tree is None or g.find_function(tree, qual) is None:
            gone.append(twin)
    return gone


def missing_row(
    g: ModuleType,
    gm: ModuleType,
    repo: Path,
    how: Shape,
    source: str,
    copies: dict[str, frozenset[str]],
) -> str:
    """The table line for *source* (``module:qual``), a function no row lists: in the main
    table when main binds it, else in the own-source table."""
    module, _, qual = source.partition(":")
    main = how.base if how.landed else how.held
    for own, rev in ((False, main), (True, None)):
        row = TwinRow(source, "", (), own=own)
        mine = copies.get(module, frozenset()) if own else frozenset()
        try:
            found = source_at(gm, repo, rev, module) if qual and (own or rev) else None
            digest = body_digest(g, found, row, mine)[0] if found is not None else ""
        except KeyError:
            continue
        if digest:
            line = g._rows.twin_row(source, digest, (main or "")[:12], own)
            return str(g._rows.add(OWN_TABLE if own else MAIN_TABLE, line))
    return f"  {source} names no function of main's or of this tree (module:function)"


# ── pin-twins ────────────────────────────────────────────────────────────────────


def pin_twins(
    g: ModuleType,
    gm: ModuleType,
    repo: Path,
    pinned: str,
    names: list[str],
    copies: dict[str, frozenset[str]],
) -> list[str]:
    """Re-pin the rows *names* names (``module:qual``; ``all`` for every row) and return
    one line per change. A main row is pinned to main's function at the main the tree
    holds, with ``reconciled`` that main; once landed, to the tree, with the change's
    base. An own row is pinned to the tree. A name that matches no row raises."""
    how = shape(gm, repo, pinned)
    if not how.landed and how.held is None:
        raise RuntimeError(f"pin-twins: the main this tree holds is not named here: {how.why}")
    tables = {own: read_table(repo, own) for own in (False, True)}
    known = {row.source for rows in tables.values() for row in rows}
    if names != ["all"] and (unknown := sorted(set(names) - known)):
        raise RuntimeError(
            f"pin-twins: no row for {', '.join(unknown)}\n"
            + "\n".join(missing_row(g, gm, repo, how, name, copies) for name in unknown)
        )
    log: list[str] = []
    for own, rows in tables.items():
        for row in rows:
            if names != ["all"] and row.source not in names:
                continue
            rev = None if (own or how.landed) else how.held
            found = source_at(gm, repo, rev, row.module)
            if found is None:
                raise RuntimeError(f"pin-twins: {row.module} is not at {rev or 'the tree'}")
            mine = copies.get(row.module, frozenset()) if rev is None else frozenset()
            new, *_ = body_digest(g, found, row, mine)
            reconciled = (how.held or how.base or "")[:12]
            if new != row.digest or (not own and reconciled != row.reconciled):
                log.append(
                    f"{row.source}: {row.digest} -> {new}" + ("" if own else f" at {reconciled}")
                )
            row.digest = new
            if not own:
                row.reconciled = reconciled
        write_table(repo, rows, own)
    return log

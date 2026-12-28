#!/usr/bin/env python3
"""PR Hygiene: a change to an adopted app's wheel copy names its app-repo twin.

Once ``src/kiro_crew/apps/adoption-pins.json`` pins a former built-in, a host
that adopted it runs the app's own repository at the pinned commit, never the
wheel copy. A change that lands only in the wheel copy
(``src/kiro_crew/apps/builtins/<dir>/`` or ``website/src/apps/<name>/``) is
therefore lost for every adopted user. The change goes to the app repository
first, and the PR body names that commit or pull request on its own line:

    App repo: <owner>/<repo>@<commit sha, 7-40 hex>
    App repo: <owner>/<repo>#<pull request number>

where ``<owner>/<repo>`` is the pin row's ``repository``. One line per changed
app. An optional list bullet is accepted; the slug compares case-insensitively.

Exempt: deleting a wheel-copy file (removing the copy loses nothing), and test
files (they never ship to a user). A name counts as pinned when the merge
base, the base tip or the head pins it.

Usage:
    adopted_wheel_copy_check.py NAME_STATUS_FILE PINS_FILE [PINS_FILE ...]

NAME_STATUS_FILE is ``git diff --name-status --no-renames <merge-base> <head>``.
Each PINS_FILE is one revision's ``adoption-pins.json``; an empty file is a
revision without the table. The PR body comes from the PR_BODY environment
variable and is only ever read as data.

LIMIT, stated plainly: this checks that a well-formed line names the right
repository, not that the commit exists or carries the same change. Judging
that is the reviewers' job.

A wheel copy core already deleted cannot come back. When a name's row carries
``deletedCopy`` in any of the tables and the base tip holds no non-test file
under one of its two wheel-copy trees, a PR that ADDS a non-test file under that
tree fails whatever the body says: no ``App repo:`` line lets it through, since
the app lives only in its own repository and the file would ship to nobody. A
branch cut before the deletion re-adds such code with a brand-new file, which
merges cleanly after the deletion, or with a rebase that resolves a conflict by
keeping a file, which turns it into an add against the new base. The base tip
is read, never the merge base, which still holds the copy for such a branch;
it is the same ``BASE_TIP`` as below, so the same event limit applies.
Each tree is read on its own: a row can carry ``deletedCopy`` while its page
under ``website/src/apps/<name>/`` still ships, and that page stays under the
``App repo:`` rule. Deletions and modifications stay under the rule above, and
test files stay exempt.

A PR that adds or changes a pin row also names, per changed row, the core
commit whose wheel copy the pinned app-repo commit was ported from:

    Wheel-copy base: <name>@<core commit sha, 7-40 hex>

and that app's wheel copy (non-test files) at the base tip must equal the
wheel copy at that commit. A wheel-copy change on the base after the port base
therefore fails the pin PR until the app repository takes it and the line
names a newer base. The base tip is the one at the PR event that ran the
check: nothing re-runs it when the base moves, so a pin PR's approver edits
the body (or pushes) right before approving to compare the current tip. The
base tip, not the head, is compared: a pin PR
often changes the wheel copy itself (its ``app.json`` version, which a first
pin must equal), and the PR's own wheel-copy changes are what the
``App repo:`` line above already covers. A row is changed when the head
table's row differs from the merge base table's row of the same name: the
first PINS_FILE is the merge base, the last is the head. The base tip comes
from the BASE_TIP environment variable, and the comparison reads git trees
only (``git diff-tree``), so the named commit must be in the checkout. A
changed row whose app has no non-test wheel-copy file at the base tip (the
copy was deleted and the row kept) needs no line: there is no wheel copy left
for the pinned commit to fall behind.

Exit 0 = pass; 1 = fail.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from typing import Callable, Iterable, Iterator

BUILTINS_DIR = "src/kiro_crew/apps/builtins/"
WEBSITE_APPS_DIR = "website/src/apps/"
BASE_PREFIX = "Wheel-copy base:"
# builtin_adoption_pins.DELETED_COPY_KEY; this file runs alone from the base tip.
DELETED_COPY_KEY = "deletedCopy"
_HEX = frozenset("0123456789abcdef")
# The escapes git's quote_c_style writes as one letter; any other quoted byte is
# three octal digits.
_C_LETTER_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}

_REPOSITORY_RE = re.compile(r"https://github\.com/([A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100})")
MARKER_RE = re.compile(
    r"^ {0,3}(?:[-*+] +)?App repo: +(?P<slug>[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}?)"
    r"(?:@(?P<sha>[0-9a-f]{7,40})|#(?P<pr>[1-9][0-9]*))\.? *$"
)


def load_pins(texts: list[str]) -> dict[str, str]:
    """Map each pinned name to its ``owner/repo`` slug, across every revision.

    Raises ValueError on a table that is present but unreadable: a gate that
    cannot see the pins must not pass.
    """
    pins: dict[str, str] = {}
    for text in texts:
        if not text.strip():
            continue
        data = json.loads(text)
        for row in data.get("pins", []):
            name = row.get("name")
            match = _REPOSITORY_RE.fullmatch(str(row.get("repository", "")))
            if not isinstance(name, str) or not name or match is None:
                raise ValueError(f"unreadable pin row: {row!r}")
            pins[name] = match.group(1)
    return pins


def wheel_copy_dirs(name: str) -> tuple[str, str]:
    """The two wheel-copy trees of a pinned app: backend package and frontend."""
    return f"{BUILTINS_DIR}{name.replace('-', '_')}/", f"{WEBSITE_APPS_DIR}{name}/"


def _is_test_path(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (
        "/test/" in path
        or "/tests/" in path
        or "/__tests__/" in path
        or name.startswith("test_")
        or name == "conftest.py"
        or ".test." in name
        or ".spec." in name
    )


def _unquoted(path: str) -> str:
    """The name git spells as *path*: a C-quoted spelling decoded, any other as it is.

    git quotes a name that holds a control character (a TAB among them, so the
    columns still split on TAB), a double quote, a backslash or a non-ASCII byte:
    ``"src/kiro_crew/apps/builtins/x/caf\\303\\251.py"``. This file runs alone
    from the base tip, so it carries its own copy of the decoding.
    """
    if len(path) < 2 or not (path.startswith('"') and path.endswith('"')):
        return path
    body, out, at = path[1:-1], bytearray(), 0
    while at < len(body):
        if body[at] != "\\":
            out += body[at].encode("utf-8", "surrogateescape")
            at += 1
        elif body[at + 1 : at + 2] in _C_LETTER_ESCAPES:
            out.append(_C_LETTER_ESCAPES[body[at + 1]])
            at += 2
        elif re.fullmatch(r"[0-3][0-7]{2}", body[at + 1 : at + 4]):
            out.append(int(body[at + 1 : at + 4], 8))
            at += 4
        else:
            return path
    return out.decode("utf-8", "replace")


def _wheel_copy_changes(name_status: str, names: Iterable[str]) -> Iterator[tuple[str, str, str]]:
    """``(status letter, name, path)`` per non-test wheel-copy path the diff adds or modifies."""
    for line in name_status.splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or parts[0].startswith("D"):
            continue
        for path in map(_unquoted, parts[1:]):
            if _is_test_path(path):
                continue
            for name in names:
                if path.startswith(wheel_copy_dirs(name)):
                    yield parts[0][:1], name, path


def changed_apps(name_status: str, pins: dict[str, str]) -> dict[str, list[str]]:
    """Pinned name -> the wheel-copy paths the diff adds or modifies."""
    hits: dict[str, list[str]] = {}
    for _status, name, path in _wheel_copy_changes(name_status, pins):
        hits.setdefault(name, []).append(path)
    return hits


def deleted_copies(texts: list[str]) -> set[str]:
    """Names whose row carries ``deletedCopy`` in any revision's table."""
    return {name for text in texts for name, row in _rows(text).items() if DELETED_COPY_KEY in row}


def resurrected(
    name_status: str, pin_texts: list[str], ships: Callable[[str], bool]
) -> dict[str, list[str]]:
    """Name -> the non-test files the diff adds to a deleted copy's tree the base tip lacks.

    *ships* answers whether the base tip holds a non-test file under one
    :func:`wheel_copy_dirs` tree; it is asked once per tree.
    """
    load_pins(pin_texts)  # an unreadable table fails closed before any row is read
    held: dict[str, bool] = {}
    hits: dict[str, list[str]] = {}
    for status, name, path in _wheel_copy_changes(name_status, sorted(deleted_copies(pin_texts))):
        if status != "A":
            continue
        tree = next(d for d in wheel_copy_dirs(name) if path.startswith(d))
        if tree not in held:
            held[tree] = ships(tree)
        if not held[tree]:
            hits.setdefault(name, []).append(path)
    return hits


def _shown(paths: list[str]) -> str:
    # A decoded name may hold a newline; repr's escapes keep it on one line so
    # it cannot start a workflow command such as ``::error::``.
    names = ", ".join(repr(path)[1:-1] for path in paths[:3])
    return names + (f" (+{len(paths) - 3} more)" if len(paths) > 3 else "")


def named_slugs(body: str) -> set[str]:
    """Lower-cased ``owner/repo`` of every well-formed marker line."""
    out: set[str] = set()
    for raw in body.replace("\r", "").split("\n"):
        match = MARKER_RE.match(raw.rstrip())
        if match:
            out.add(match.group("slug").lower())
    return out


def check(
    name_status: str,
    pin_texts: list[str],
    body: str,
    ships: Callable[[str], bool] = lambda _tree: True,
) -> list[str]:
    """One error line per changed pinned app whose repository the body never names.

    A file :func:`resurrected` reports is left to :func:`check_resurrections`,
    since no line lets it through.
    """
    pins = load_pins(pin_texts)
    named = named_slugs(body)
    revived = {p for paths in resurrected(name_status, pin_texts, ships).values() for p in paths}
    errors = []
    for name, paths in sorted(changed_apps(name_status, pins).items()):
        slug = pins[name]
        paths = [p for p in paths if p not in revived]
        if paths and slug.lower() not in named:
            errors.append(
                f"{name}: {_shown(paths)} -- add 'App repo: {slug}@<commit>'"
                f" or 'App repo: {slug}#<PR>'"
            )
    return errors


def check_resurrections(
    name_status: str, pin_texts: list[str], ships: Callable[[str], bool]
) -> list[str]:
    """One error line per deleted copy the diff adds files back to."""
    pins = load_pins(pin_texts)
    return [
        f"{name}: {_shown(paths)} -- drop these files from this PR and send the change to"
        f" {pins[name]}"
        for name, paths in sorted(resurrected(name_status, pin_texts, ships).items())
    ]


class CannotCompare(Exception):
    """The wheel copy at a named base cannot be read, so the check must not pass."""


def _rows(text: str) -> dict[str, dict]:
    if not text.strip():
        return {}
    return {row.get("name"): row for row in json.loads(text).get("pins", [])}


def changed_rows(pin_texts: list[str]) -> list[str]:
    """Names whose head row (last table) differs from the merge-base row (first table)."""
    if len(pin_texts) < 2:
        return []
    before, after = _rows(pin_texts[0]), _rows(pin_texts[-1])
    return sorted(name for name, row in after.items() if before.get(name) != row)


def named_bases(body: str) -> dict[str, set[str]]:
    """App name -> every sha its well-formed ``Wheel-copy base:`` lines name."""
    out: dict[str, set[str]] = {}
    for raw in body.replace("\r", "").split("\n"):
        line = raw.rstrip()
        text = line.lstrip(" ")
        if len(line) - len(text) > 3:
            continue
        if text[:2] in ("- ", "* ", "+ "):
            text = text[2:].lstrip(" ")
        if not text.startswith(BASE_PREFIX):
            continue
        value = text[len(BASE_PREFIX) :].strip()
        if value.endswith("."):
            value = value[:-1]
        name, sep, sha = value.partition("@")
        if sep and name and 7 <= len(sha) <= 40 and set(sha) <= _HEX:
            out.setdefault(name, set()).add(sha)
    return out


def git_wheel_copy_drift(revision: str) -> Callable[[str, str], list[str]]:
    """A comparer: non-test wheel-copy paths that differ between ``base`` and ``revision``."""

    def compare(base: str, name: str) -> list[str]:
        if not revision:
            raise CannotCompare("BASE_TIP is not set, so there is no base tip to compare")
        # Bytes, decoded below: text mode turns a CR inside a name into a newline.
        proc = subprocess.run(
            ["git", "diff-tree", "-r", "-z", "--name-only", "--no-renames"]
            + [f"{base}^{{commit}}", f"{revision}^{{commit}}", "--", *wheel_copy_dirs(name)],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise CannotCompare(
                f"{name}: cannot read the wheel copy at {base}"
                f" ({proc.stderr.decode('utf-8', 'replace').strip()}); name a full commit sha on main"
            )
        names = proc.stdout.decode("utf-8").split("\0")
        return sorted(p for p in names if p and not _is_test_path(p))

    return compare


def git_wheel_copy_ships(revision: str) -> Callable[[str], bool]:
    """A probe: whether ``revision`` holds a non-test file of the app's wheel copy.

    With no revision it answers True, so the row still needs its base line and the
    comparer then fails closed as before.
    """

    def ships(name: str) -> bool:
        return _holds_non_test_file(revision, name, wheel_copy_dirs(name)) if revision else True

    return ships


def git_tree_ships(revision: str) -> Callable[[str], bool]:
    """A probe: whether ``revision`` holds a non-test file under one wheel-copy tree.

    With no revision it fails closed: a file added to a deleted copy is never let
    through unread.
    """

    def ships(tree: str) -> bool:
        if not revision:
            raise CannotCompare(f"{tree}: BASE_TIP is not set, so the base tip cannot be read")
        return _holds_non_test_file(revision, tree, (tree,))

    return ships


def _holds_non_test_file(revision: str, label: str, trees: tuple[str, ...]) -> bool:
    # Bytes, decoded below: text mode turns a CR inside a name into a newline.
    proc = subprocess.run(
        ["git", "ls-tree", "-r", "-z", "--name-only", f"{revision}^{{commit}}", "--", *trees],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        reason = proc.stderr.decode("utf-8", "replace").strip()
        raise CannotCompare(f"{label}: cannot read the wheel copy at {revision} ({reason})")
    return any(p and not _is_test_path(p) for p in proc.stdout.decode("utf-8").split("\0"))


def check_bases(
    pin_texts: list[str],
    body: str,
    compare: Callable[[str, str], list[str]],
    ships: Callable[[str], bool] = lambda _name: True,
) -> list[str]:
    """One error line per changed pin row whose wheel copy moved after its named base.

    A row whose app ships no wheel copy at the base tip (*ships* answers False) is
    held to nothing.
    """
    pins = load_pins(pin_texts)
    bases = named_bases(body)
    errors = []
    for name in changed_rows(pin_texts):
        if not ships(name):
            continue
        shas = bases.get(name, set())
        if not shas:
            errors.append(
                f"{name}: this PR adds or changes its pin row -- add 'Wheel-copy base:"
                f" {name}@<commit>' naming the core commit the pinned app-repo commit was"
                " ported from"
            )
            continue
        if len(shas) > 1:
            errors.append(f"{name}: {len(shas)} 'Wheel-copy base:' lines differ -- keep one")
            continue
        (sha,) = shas
        drift = compare(sha, name)
        if drift:
            errors.append(
                f"{name}: the wheel copy changed after {sha}: {_shown(drift)} -- port it to"
                f" {pins[name]}, pin that commit, then name the new base"
            )
    return errors


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__, file=sys.stderr)
        return 1
    with open(argv[1], encoding="utf-8") as fh:
        name_status = fh.read()
    pin_texts = []
    for path in argv[2:]:
        with open(path, encoding="utf-8") as fh:
            pin_texts.append(fh.read())
    body = os.environ.get("PR_BODY", "")
    tip = os.environ.get("BASE_TIP", "")
    try:
        tree_ships = git_tree_ships(tip)
        revived_errors = check_resurrections(name_status, pin_texts, tree_ships)
        errors = check(name_status, pin_texts, body, tree_ships)
        base_errors = check_bases(
            pin_texts, body, git_wheel_copy_drift(tip), git_wheel_copy_ships(tip)
        )
    except ValueError as exc:
        print(
            f"::error::adoption-pins.json is unreadable, so the wheel-copy check cannot run: {exc}"
        )
        return 1
    except CannotCompare as exc:
        print(f"::error::The pinned app's wheel copy cannot be compared with its base: {exc}")
        return 1
    if not revived_errors and not errors and not base_errors:
        print("No adopted app's wheel copy changes without its app-repo commit.")
        return 0
    if revived_errors:
        print(
            "::error::This PR adds files to a built-in app copy that core already deleted. The app"
            " now lives only in its own repository, so these files would ship to nobody, and an"
            " 'App repo:' line does not let them through. A branch cut before the deletion, or a"
            " rebase that kept the files, brings them back. Drop these files from this PR and make"
            " the change in the app's repository instead."
        )
        for line in revived_errors:
            print(f"  {line}")
    if errors:
        print(
            "::error::This PR changes the wheel copy of an adopted app. Adopted hosts run the"
            " app's own repository, so they never get this change. Land it in the app repository"
            " first, then name that commit or PR in the PR body (no push needed)."
        )
        for line in errors:
            print(f"  {line}")
    if base_errors:
        print(
            "::error::This PR pins an app whose wheel copy is not the one its app-repo commit was"
            " ported from, so adopting it would drop a wheel-copy change. Port every change since"
            " the base to the app repository, pin that commit, and name the base in the PR body."
        )
        for line in base_errors:
            print(f"  {line}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))

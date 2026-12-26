#!/usr/bin/env python3
"""check_home_folder_names.py -- refuse an added line that names a home folder after a person.

A path such as ``/home/<First Last>/...``, ``/Users/<First Last>/...`` or
``<drive>:\\Users\\<First Last>\\...`` in a test, a doc or an example points at somebody's
account, and no example needs one: a folder no account owns (``/srv/shared files``,
``D:\\data``) shows the same space or punctuation. This gate refuses that shape on the
lines a change adds: a home root, then a folder name of two or more capitalised words.

## Partial on purpose

CI's ``Internal Content Scan`` judges a change's added lines against a ruleset kept
outside this repository (``docs/system-specs/oss-fork-boundaries.md``), so no local run
can reproduce it. This is a local check for one shape, so a contributor hears about it
before pushing. A pass here is not a prediction of that scan's verdict, and the gate's
output says so. The shape is a pattern rather than a list of names, which keeps to that
spec's rule against wordlists in ``scripts/``.

A home folder named with one word (``/home/u``, ``/Users/me``) is this repository's
ordinary placeholder and passes, as do ``/home/<user>``, ``$HOME`` and ``~``.

## Usage

    # enforce on the lines this branch added (exit 1 on a hit, 2 when the base is unreadable)
    HOME_FOLDER_BASE_REF=origin/main python3 scripts/check_home_folder_names.py

    # report the whole tree's hits, enforce nothing (exit 0)
    python3 scripts/check_home_folder_names.py

    # self-test: one probe per shape, each verdict asserted
    python3 scripts/check_home_folder_names.py --test
"""

from __future__ import annotations

import importlib.util
import itertools
import os
import re
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE_ENV = "HOME_FOLDER_BASE_REF"
PARTIAL = (
    "This is a partial local check; CI's Internal Content Scan, whose rules are private, "
    "stays the verdict."
)

#: ``/home/`` or ``/Users/`` (a macOS home, or a Windows one written with forward
#: slashes), or a drive's ``\Users\`` with its backslashes escaped or not.
HOME_ROOT = re.compile(r"(?:/(?:home|Users)/|\b[A-Za-z]:\\+Users\\+)")
#: Letter-led words joined by single spaces: the folder name right after the root.
_FOLDER_WORDS = re.compile(r"[^\W\d_][\w'.-]*(?: [^\W\d_][\w'.-]*)*")


def person_named_home_folders(line: str) -> list[str]:
    """Each home folder on ``line`` whose name opens with two or more capitalised words.

    That is how a person's display name names their folder, while a placeholder is one
    word or lower case. Only the capitalised words count, so prose that runs on after
    the name (``under /home/<First Last> or elsewhere``) still names the folder.
    """
    names = []
    for root in HOME_ROOT.finditer(line):
        words = _FOLDER_WORDS.match(line, root.end())
        if words is None:
            continue
        capitalised = list(
            itertools.takewhile(lambda word: word[0].isupper(), words.group().split(" "))
        )
        if len(capitalised) >= 2:
            names.append(" ".join(capitalised))
    return names


def read_lines(path: str) -> list[str] | None:
    """The lines git holds for ``path``, split on ``\\n`` alone as git counts them.

    A symlink's content in git is its target path, so that is what is read. Bytes that
    are not UTF-8 are replaced rather than skipping the file, so a home folder in a
    Latin-1 text file is still seen. ``None`` only when the path cannot be opened.
    """
    full = os.path.join(REPO_ROOT, path)
    try:
        if os.path.islink(full):
            return [os.readlink(full)]
        with open(full, encoding="utf-8", errors="replace", newline="") as handle:
            return handle.read().split("\n")
    except OSError:
        return None


def _hits(path: str, lines: list[str], only: set[int] | None) -> list[str]:
    found = []
    for number, line in enumerate(lines, start=1):
        if only is not None and number not in only:
            continue
        if person_named_home_folders(line):
            found.append(f"  {path}:{number}: {line.strip()[:200]}")
    return found


_SCOPE_MODULE = None


def _scope():
    """The shared diff plumbing in ``scripts/ratchet_scope.py``, loaded by path."""
    global _SCOPE_MODULE
    if _SCOPE_MODULE is None:
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ratchet_scope.py")
        spec = importlib.util.spec_from_file_location("ratchet_scope", script)
        if spec is None or spec.loader is None:
            raise SystemExit(f"cannot load {script}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _SCOPE_MODULE = module
    return _SCOPE_MODULE


def report_tree() -> int:
    # Bytes, decoded here: text mode turns a CR inside a name into a newline.
    tracked = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8", "replace").split("\0")
    found = []
    for path in sorted(p for p in tracked if p):
        lines = read_lines(path)
        if lines is not None:
            found.extend(_hits(path, lines, None))
    print("\n".join(found[:40]))
    if len(found) > 40:
        print(f"  ... and {len(found) - 40} more")
    print(
        f"::notice::home-folder gate (partial): {len(found)} line(s) in the tree name a home "
        f"folder after a person. Not enforced: only lines a change adds are gated. {PARTIAL}"
    )
    return 0


def enforce_diff(base: str) -> int:
    scope = _scope()
    frm = scope.resolve_base(base)
    try:
        added = {path: scope.added_lines_at(frm, path) for path in scope.changed_paths_at(frm)}
    except subprocess.CalledProcessError as exc:
        print(
            f"::error::home-folder gate: cannot diff against {frm}, so no added line was "
            f"checked. Fetch the base commit and run again.\n{exc.stderr}"
        )
        return 2
    found, unread = [], []
    for path, numbers in added.items():
        if not numbers:
            continue
        lines = read_lines(path)
        if lines is None:
            unread.append(path)
            continue
        found.extend(_hits(path, lines, numbers))
    if unread:
        print(
            f"::notice::home-folder gate: {len(unread)} changed path(s) could not be opened "
            f"and were not read: {', '.join(unread)}"
        )
    if not found:
        print(
            f"home-folder gate (partial): {len(added)} changed file(s), no added line names "
            f"a home folder after a person. {PARTIAL}"
        )
        return 0
    print(
        f"::error::home-folder gate (partial): {len(found)} added line(s) name a home folder "
        "after a person. Use a folder no account owns instead, such as /srv/shared files or "
        f"D:\\data. {PARTIAL}"
    )
    print("\n".join(found))
    return 1


def _path(separator: str, *parts: str) -> str:
    """A probe path, built from parts so this file's own text holds no hit."""
    return separator.join(parts)


#: ``(name, line, whether the gate refuses it)``.
PROBES: tuple[tuple[str, str, bool], ...] = (
    ("posix home", _path("/", "", "home", "Jane Doe", ".kiro", "crew"), True),
    ("macos home", _path("/", "", "Users", "John Smith", "notes.md"), True),
    ("windows home", _path("\\", "C:", "Users", "Jane Doe", ".kiro"), True),
    ("escaped windows home", _path("\\\\", "D:", "Users", "Jane Doe", "x"), True),
    ("windows home with forward slashes", _path("/", "C:", "Users", "Jane Doe", "x"), True),
    (
        "name at the end of a quoted value",
        'HOME="' + _path("/", "", "home", "Jane Doe") + '"',
        True,
    ),
    ("prose after the name", "under " + _path("/", "", "home", "Jane Doe") + " or here", True),
    ("three words and an apostrophe", _path("/", "", "Users", "Mary O'Brien Smith", "x"), True),
    ("non-ASCII name", _path("/", "", "home", "José Núñez", "x"), True),
    ("one-word placeholder", _path("/", "", "home", "Jane", ".kiro"), False),
    ("angle placeholder", _path("/", "", "home", "<user>", ".kiro"), False),
    ("lower-case words", _path("/", "", "home", "a b", ".kiro"), False),
    ("one capitalised word then prose", _path("/", "", "home", "Jane said hi"), False),
    ("folder no account owns", _path("/", "", "srv", "Shared Files", "x"), False),
    ("home root inside a word", _path("\\", "xC:", "Users", "Jane Doe"), False),
)


def self_test() -> int:
    failures = []
    for name, line, refused in PROBES:
        if bool(person_named_home_folders(line)) != refused:
            failures.append(f"  {name}: expected {'a hit' if refused else 'no hit'} on {line!r}")
    if failures:
        print("home-folder gate self-test FAILED:")
        print("\n".join(failures))
        return 1
    print(f"home-folder gate self-test: {len(PROBES)} probes agree")
    return 0


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    if "--test" in argv:
        return self_test()
    base = os.environ.get(BASE_ENV, "").strip()
    return enforce_diff(base) if base else report_tree()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

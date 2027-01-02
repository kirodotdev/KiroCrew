#!/usr/bin/env python3
"""Select the test files that must still run when a diff touches ONE surface.

Why this exists
---------------
Most of this repo's tests only exercise their own surface, so a backend-only
diff has no way to affect the frontend specs (and vice versa). Skipping the
opposite surface's tests on a single-surface diff is a large CI saving.

The catch is that a minority of tests are *cross-surface parity guards*: they
live in one suite but assert against the OTHER surface's source (e.g. a pytest
test that reads ``website/src/utils/sanitize.ts`` to prove the redaction mirror
still matches, or an Electron test that reads
``src/kiro_crew/computer_use/permissions.py``). Skipping one of those is how a
drift bug ships green.

So this script does NOT try to enumerate the guards (a list that must be
complete to be safe). It inverts the question and enumerates only the files it
can *positively prove* are single-surface. Everything else -- every guard, every
file it cannot classify, every file added tomorrow -- lands in the must-run set
and keeps running. A mistake in the heuristic therefore costs CI time, not a
skipped guard.

Usage
-----
    ci-surface-tests.py --surface backend    # pytest files that must still run
    ci-surface-tests.py --surface frontend   # vitest/electron specs that must run
    ci-surface-tests.py --surface backend --for-windows   # the list a Windows run gets

``--for-windows`` prints, on any host, the list this script prints on Windows, so
one job can name the list every Windows shard of a run must hold.

Prints one repo-relative path per line (empty output = nothing needs to run).
``--summary`` adds counts on stderr. Exit 2 on a usage/environment error, and 3
when a must-run file's name cannot be listed one per line (``listable`` in
``scripts/ci_test_selection_enforce.py``); in
either case the caller MUST fall back to running the full suite.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import sys
from pathlib import Path

# The repository root joins sys.path only when it is missing. A test process that
# loads this file already has it behind ``test/``; moved to the front there, it
# would make a child that a later test spawns import the root ``conftest.py`` as
# ``conftest``.
_ROOT_DIR = str(Path(__file__).resolve().parents[1])
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)
from scripts.ci_test_selection_enforce import listable  # noqa: E402

# ---------------------------------------------------------------------------
# What counts as "the other surface" for a BACKEND (pytest) file.
#
# Deliberately broad: a bare mention of the frontend tree, the Electron shell,
# the packaging/signing inputs, the skills tree or a TS/TSX filename is enough
# to keep the file in the must-run set. Over-matching only costs CI time.
# ---------------------------------------------------------------------------
# One alternative a row: the lower-case literal every match of it starts with,
# then its pattern. The literal is what lets `_mentions_backend_foreign` find
# the few places a match can start instead of trying every one.
_BACKEND_FOREIGN_PARTS = (
    ("website", r"website"),  # the frontend tree, in any quoting/joining style
    ("electron", r"electron"),
    ("packaging", r"packaging"),  # build-desktop.sh, signing entitlements, ...
    ("node_modules", r"node_modules"),
    ("skills", r"\bskills\b"),  # repo-root skills/ tree (read by some guards)
    ("docker", r"\bdocker\b"),
    (".ts", r"\.tsx?\b"),  # a TypeScript filename appearing in an assertion
    (".mjs", r"\.mjs\b"),
    (".plist", r"\.plist\b"),
    ("tsconfig.json", r"tsconfig\.json"),  # the frontend's config file, by bare name
    ("entitlements", r"entitlements"),
    ("npm", r"\bnpm\b"),
    ("vitest", r"vitest"),
    ("playwright", r"playwright"),
)
_BACKEND_FOREIGN = re.compile(
    "|".join(f"(?:{pattern})" for _literal, pattern in _BACKEND_FOREIGN_PARTS), re.IGNORECASE
)
_BACKEND_FOREIGN_STARTS = tuple(
    (literal, re.compile(pattern, re.IGNORECASE)) for literal, pattern in _BACKEND_FOREIGN_PARTS
)
# The characters outside ASCII that `re.IGNORECASE` matches with an ASCII
# letter (dotted and dotless i, long s, the Kelvin sign). `str.lower` does not
# turn each into that letter in place, so a text holding one is searched whole.
_FOLDS_TO_ASCII = "\u0130\u0131\u017f\u212a"


def _mentions_backend_foreign(text: str) -> bool:
    """`bool(_BACKEND_FOREIGN.search(text))`, found at the places a match can start.

    Every alternative starts with its literal, whatever the case, so a match
    starts where the lower-cased text holds one. Searching for the literals and
    trying only the alternative there gives the same answer as trying every
    alternative at every character, which is what makes the pattern slow on a
    file with no match.
    """
    lowered = text.lower()
    if len(lowered) != len(text) or any(char in text for char in _FOLDS_TO_ASCII):
        return bool(_BACKEND_FOREIGN.search(text))
    for literal, pattern in _BACKEND_FOREIGN_STARTS:
        at = lowered.find(literal)
        while at != -1:
            if pattern.match(text, at):
                return True
            at = lowered.find(literal, at + 1)
    return False


# ---------------------------------------------------------------------------
# What counts as "the other surface" for a FRONTEND (vitest / electron) file.
#
# Two distinct escape styles both have to be caught, which is exactly what an
# eyeball grep kept missing:
#   1. string literals   -- '../../../src/kiro_crew/connections/registry.json'
#   2. path segments     -- path.resolve(__dirname, '..', '..', '..', 'test')
#
# Backend-owned config extensions close the last bare-name gap: a spec reads
# pyproject.toml / setup.cfg / a workflow .yml through a pre-computed root
# constant, so neither the escape forms nor a package name appear on the
# referencing line. .yaml is almost backend-owned (workflows, compose);
# website/AUTOSDE.yaml is the one frontend-owned exception, and per the
# header above over-matching it only costs CI time.
# ---------------------------------------------------------------------------
# One alternative a row, and each starts with a literal: `re` looks for that directly,
# so searching the rows one by one takes a tenth of the time of their alternation,
# which is tried at every character. `(?<=\bword)` after a word is the `\b` before it.
_FRONTEND_FOREIGN_PARTS = (
    r"\.\./\.\./\.\./",  # ../../../ escape upward
    r"\.\.[\\/]\.\.[\\/]\.\.",  # ../../.. joined form
    r"""'\.\.['"]\s*,\s*['"]\.\.['"]\s*,""",  # '..', '..', ... segments
    r""""\.\.['"]\s*,\s*['"]\.\.['"]\s*,""",
    r"kiro_crew",  # backend package by name
    r"packaging(?<=\bpackaging)\b",
    r"skills(?<=\bskills)\b",
    r"test[\\/]fixtures",  # shared parity fixtures
    r"docker(?<=\bdocker)\b",
    r"\.py\b",  # a Python file in an assertion
    r"\.toml\b",  # backend-owned config extensions
    r"\.cfg\b",
    r"\.ya?ml\b",
)
_FRONTEND_FOREIGN = re.compile("|".join(_FRONTEND_FOREIGN_PARTS))
_FRONTEND_FOREIGN_SEARCHES = tuple(map(re.compile, _FRONTEND_FOREIGN_PARTS))

# Backend test roots. MUST cover every entry in setup.cfg `testpaths` --
# test_ci_surface_tests.py asserts exactly that, because an unenumerated root is
# worse than an unclassified file: the reduced run passes explicit paths, so a
# root that is never walked never runs at all (it does not fall back to
# "keep running" the way an unclassifiable file does).
_BACKEND_ROOTS = ("test", "transfer", "src/kiro_crew/apps/builtins", "src/kiro_crew/crew_image")
_BACKEND_GLOBS = ("test_*.py",)

# Frontend spec roots. MUST cover every root in vitest's `test.include`
# (website/vite.config.ts) -- test_ci_surface_tests.py asserts that, for the same
# reason as _BACKEND_ROOTS: an unenumerated root is never walked, so it never
# runs at all rather than falling back to "keep running".
# website/electron is scanned too (its guards belong to the always-on
# electron-test job); the frontend-test scope step filters it out before handing
# paths to vitest.
_FRONTEND_SPECS = (
    ("website/src", ("*.test.ts", "*.test.tsx")),
    ("website/integration", ("*.test.ts", "*.test.tsx")),
    ("website/electron", ("*.test.js",)),
)


def _repo_root() -> Path:
    """Resolve the repo root from this file's location (scripts/<me>)."""
    return Path(__file__).resolve().parents[1]


def _iter_files(
    root: Path, rel_dir: str, globs: tuple[str, ...], ignore_case: bool = False
) -> list[Path]:
    """Files under ``rel_dir`` whose name matches one of ``globs``.

    ``ignore_case`` matches the name whatever its case, which is how a glob
    behaves on Windows; without it the case must match, as on POSIX. Either
    way the name is matched here and never by ``rglob``, whose case rule
    follows the host: each list then comes out the same on any host, a Windows
    shard and the Linux job that names its digest included.
    """
    wanted = [pattern.lower() if ignore_case else pattern for pattern in globs]

    def matches(name: str) -> bool:
        if ignore_case:
            name = name.lower()
        return any(fnmatch.fnmatchcase(name, pattern) for pattern in wanted)

    found: list[Path] = []
    for folder, folders, names in os.walk(root / rel_dir):
        folders[:] = [name for name in folders if name != "node_modules"]
        found += [Path(folder, name) for name in names if matches(name)]
    return [path for path in found if path.is_file()]


def _is_cross_surface(path: Path, pattern: re.Pattern[str]) -> bool:
    """True when the file mentions the other surface -- or cannot be read.

    Fail CLOSED: an unreadable/undecodable file is treated as cross-surface so
    it keeps running. Never let an IO error silently drop a guard.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True
    if pattern is _BACKEND_FOREIGN:
        return _mentions_backend_foreign(text)
    if pattern is _FRONTEND_FOREIGN:
        return any(part.search(text) for part in _FRONTEND_FOREIGN_SEARCHES)
    return bool(pattern.search(text))


def _is_windows() -> bool:
    """Whether the emitted paths will be consumed by a Windows pytest run.

    A named seam rather than an inline ``os.name`` read so tests can exercise the
    Windows branch without simulating the platform: patching ``os.name`` globally
    also switches ``pathlib.Path`` to ``WindowsPath``, which cannot be
    instantiated on POSIX.
    """
    return os.name == "nt"


def _windows_collect_ignore(root: Path) -> frozenset[str]:
    """Bare test filenames that ``test/conftest.py`` refuses to collect on Windows.

    Read from the same file conftest reads, so the two cannot drift.
    """
    listfile = root / "test" / "windows-collect-ignore.txt"
    try:
        text = listfile.read_text(encoding="utf-8")
    except OSError:
        # Fail OPEN here, deliberately. A missing list must not silently empty
        # the target set (that would skip real coverage); emitting the unfiltered
        # list at worst reproduces today's behaviour.
        return frozenset()
    names = (ln.split("#", 1)[0].strip() for ln in text.splitlines())
    return frozenset(n for n in names if n)


def collect(surface: str, for_windows: bool = False) -> list[str]:
    """Repo-relative paths that must still run for a single-surface diff.

    ``for_windows`` applies the Windows filter below whatever the host is.
    """
    root = _repo_root()
    must_run: list[str] = []
    windows = for_windows or _is_windows()

    if surface == "backend":
        for rel_dir in _BACKEND_ROOTS:
            for path in _iter_files(root, rel_dir, _BACKEND_GLOBS, ignore_case=windows):
                if _is_cross_surface(path, _BACKEND_FOREIGN):
                    must_run.append(path.relative_to(root).as_posix())
    else:
        for rel_dir, globs in _FRONTEND_SPECS:
            for path in _iter_files(root, rel_dir, globs, ignore_case=windows):
                if _is_cross_surface(path, _FRONTEND_FOREIGN):
                    must_run.append(path.relative_to(root).as_posix())

    if windows:
        # These paths are consumed as EXPLICIT pytest arguments, and an explicit
        # argument bypasses both `collect_ignore` and the `pytest_ignore_collect`
        # hook -- verified, not assumed. So conftest's Windows exclusion does not
        # protect this path, and emitting a POSIX-only suite here collects it and
        # fails the Windows shards on any diff that takes the reduced scope.
        #
        # Rebuild the entries as `test/`-relative paths rather than matching on
        # the bare filename. The list is consumed by `test/conftest.py`, whose
        # `pytest_ignore_collect` hook matches a listed name only directly under
        # `test/` -- so the exclusion covers `test/<name>` and nothing else.
        # A basename match would also drop a same-named suite under `transfer/`
        # or the apps-builtins tree, which no conftest excludes and Windows
        # collects fine: a silently skipped guard, the one outcome this
        # selector's deny-by-default contract forbids.
        #
        # Join the string rather than going through pathlib: these are already
        # `as_posix()` forms, so the separator is known, and it keeps the filter
        # independent of which Path flavour the host provides.
        excluded = {f"test/{name}" for name in _windows_collect_ignore(root)}
        must_run = [rel for rel in must_run if rel not in excluded]

    return sorted(set(must_run))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--surface",
        required=True,
        choices=("backend", "frontend"),
        help="which suite to select files from",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="also print counts to stderr",
    )
    parser.add_argument(
        "--for-windows",
        action="store_true",
        help="print the list a Windows run gets, whatever this host is",
    )
    args = parser.parse_args(argv)

    paths = collect(args.surface, for_windows=args.for_windows)

    if args.summary:
        root = _repo_root()
        # Counted by the rule the list above was selected by.
        loose = args.for_windows or _is_windows()
        if args.surface == "backend":
            total = sum(len(_iter_files(root, d, _BACKEND_GLOBS, loose)) for d in _BACKEND_ROOTS)
        else:
            total = sum(len(_iter_files(root, d, g, loose)) for d, g in _FRONTEND_SPECS)
        print(
            f"{args.surface}: {len(paths)} must-run / {total} total "
            f"({total - len(paths)} provably single-surface, skippable)",
            file=sys.stderr,
        )

    unlistable = [rel for rel in paths if not listable([rel])]
    if unlistable:
        print(
            f"{len(unlistable)} must-run file(s) cannot be listed one per line, "
            f"such as {unlistable[0]!r}: the caller runs the full suite.",
            file=sys.stderr,
        )
        return 3
    # UTF-8 whatever the host's locale: the list is read back as UTF-8 by the
    # pytest plugin and hashed as bytes by the job that names its digest. A
    # Windows shard would otherwise write a non-ASCII path in its code page.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    for rel in paths:
        print(rel)
    return 0


if __name__ == "__main__":  # pragma: no cover - thin CLI wrapper
    sys.exit(main())

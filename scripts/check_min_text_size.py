#!/usr/bin/env python3
"""check_min_text_size.py — gate dashboard text set below 10px.

``website/AGENTS.md`` (Rules, Typography): "no text below 10px". The
``website/AUTOSDE.yaml`` rule ``no-text-below-minimum`` carries the pattern but
is advisory. This is its deterministic half: it fails on an added CODE line
(not a comment) under ``website/src`` that sets an arbitrary Tailwind size of
0-9px, such as ``text-[9px]`` or ``text-[9.5px]``.

shortcut: only the ``text-[Npx]`` spelling is matched. The same size written
as an inline ``fontSize``, in rem, or in a CSS file is caught only by review;
add a pattern here if one of those shows up in a diff.

## What is exempt, and why

* Comments — prose about a class is not a class on screen.
* Test files and generated files (``*.gen.ts``) — data, judged at their source.

## Why diff-scoped and not whole-tree

``main`` still carries a 9px badge from before this gate; failing every PR on
it would charge that line to whoever pushed next. A size only reaches ``main``
through a diff that wrote it, so judging added lines is complete for
regression. The whole-tree count is still printed as a non-failing report.

## Usage

    # enforce on the lines this branch added (exit 1 on any violation)
    MIN_TEXT_SIZE_BASE_REF=origin/main python3 scripts/check_min_text_size.py

    # report the whole-tree hits, enforce nothing (exit 0)
    python3 scripts/check_min_text_size.py

    # self-test: plant one probe per rule, assert each verdict
    python3 scripts/check_min_text_size.py --test
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCAN_ROOT = "website/src/"

# The pattern of website/AUTOSDE.yaml `no-text-below-minimum`.
SMALL_TEXT = re.compile(r"\btext-\[[0-9](?:\.[0-9]+)?px\]")
TEST_PATH = re.compile(r"(?:\.(?:test|spec)\.tsx?$|/__tests__/|^website/src/test/)")


def _load(name: str):
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), f"{name}.py")
    spec = importlib.util.spec_from_file_location(name, script)
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load {script}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The comment blanker the emoji-icon gate already walks strings and regexes with.
_blank_comments = _load("check_emoji_icons").blank_comments


def in_scope(path: str) -> bool:
    if not path.startswith(SCAN_ROOT) or not path.endswith((".ts", ".tsx")):
        return False
    return not (path.endswith(".gen.ts") or TEST_PATH.search(path))


def scan_source(raw: str, lines: set[int] | None = None) -> list[tuple[int, str]]:
    """``(line, sizes)`` for each code line setting text below 10px, limited to ``lines``."""
    hits = []
    for no, code in enumerate(_blank_comments(raw).split("\n"), 1):
        if lines is not None and no not in lines:
            continue
        found = SMALL_TEXT.findall(code)
        if found:
            hits.append((no, " ".join(dict.fromkeys(found))))
    return hits


def read_text(path: str) -> str | None:
    try:
        with open(os.path.join(REPO_ROOT, path), encoding="utf-8") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError):
        return None


def report_tree() -> int:
    # Bytes, decoded here: text mode turns a CR inside a name into a newline.
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "--", SCAN_ROOT],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8").split("\0")
    total = 0
    for path in sorted(p for p in tracked if p and in_scope(p)):
        for no, sizes in scan_source(read_text(path) or ""):
            print(f"  {path}:{no}  {sizes}")
            total += 1
    print(f"::notice::min-text-size gate: {total} line(s) below 10px in the tree (not enforced)")
    return 0


def enforce_diff(base: str) -> int:
    scope = _load("ratchet_scope")
    frm = scope.resolve_base(base)
    try:
        paths = [p for p in scope.changed_paths_at(frm) if in_scope(p)]
    except subprocess.CalledProcessError as exc:
        raise SystemExit(
            f"::error::min-text-size gate: cannot diff against {frm} — the base commit is "
            f"not present. Fetch it, or unset MIN_TEXT_SIZE_BASE_REF to report only.\n"
            f"{exc.stderr}"
        )
    bad = []
    for path in paths:
        raw = read_text(path)
        if raw is None:
            continue
        for no, sizes in scan_source(raw, scope.added_lines_at(frm, path)):
            bad.append(f"  {path}:{no}  {sizes}")
    if not bad:
        print(f"min-text-size gate: {len(paths)} changed file(s), no text below 10px added")
        return 0
    print(
        "::error::min-text-size gate: an added line sets text below 10px. The smallest "
        "size on the dashboard scale is text-[10px] (website/AGENTS.md Typography, "
        "website/AUTOSDE.yaml no-text-below-minimum)."
    )
    print("\n".join(bad))
    return 1


PROBES: list[tuple[str, str, int]] = [
    # (name, source, expected hit count)
    ("9px class", '<span className="text-[9px]">x</span>', 1),
    ("decimal size", "const c = 'px-1 text-[9.5px]'", 1),
    ("zero size", "cn('text-[0px]', a)", 1),
    ("10px is the floor", '<span className="text-[10px]">x</span>', 0),
    ("two-digit size", "const c = 'text-[13px] text-[12px]'", 0),
    ("leading size is not a text size", "const c = 'leading-[9px]'", 0),
    ("size in a line comment", "const a = 1 // text-[9px] was too small", 0),
    ("size in a block comment", "/*\n  text-[8px]\n*/\nconst a = 1", 0),
    ("two sizes on one line", "const c = 'text-[8px] sm:text-[9px]'", 1),
]


def self_test() -> int:
    failures = []
    for name, src, want in PROBES:
        got = len(scan_source(src))
        if got != want:
            failures.append(f"  {name}: expected {want} hit(s), got {got}")
    for path, want in (
        ("website/src/pages/chat/BrowserLiveTimeline.tsx", True),
        ("website/src/lib/format.ts", True),
        ("website/src/pages/chat/BrowserLiveTimeline.test.tsx", False),
        ("website/src/test/foo.tsx", False),
        ("website/src/components/commandPalette/settingsRegistry.gen.ts", False),
        ("website/src/tailwind-adopted-app-classes.css", False),
        ("src/kiro_crew/foo.ts", False),
    ):
        if in_scope(path) != want:
            failures.append(f"  in_scope({path!r}) should be {want}")
    if failures:
        print("min-text-size gate self-test FAILED:")
        print("\n".join(failures))
        return 1
    print(f"min-text-size gate self-test: {len(PROBES)} probes agree OK")
    return 0


def main(argv: list[str]) -> int:
    if "--test" in argv:
        return self_test()
    base = os.environ.get("MIN_TEXT_SIZE_BASE_REF", "").strip()
    report_tree()
    return enforce_diff(base) if base else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

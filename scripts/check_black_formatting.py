#!/usr/bin/env python3
"""check_black_formatting.py -- black as a real gate, behind a shrinking baseline.

## The problem this replaces

``AGENTS.md`` lists ``black src/kiro_crew test`` as a gate to run before every
commit, and CI does not check it. That combination is worse than having no gate,
because the instruction is not merely unenforced, it is actively harmful to
follow: every file in the baseline under ``src/`` and ``test/`` is not
black-clean, so running the documented command reformats lines that have
nothing to do with the change being made. A contributor who obeys the
documentation buries their own diff; one who notices has to knowingly skip a
documented gate and hope no reviewer objects. Both outcomes were observed on real PRs.

The bulk format pass that would make the command safe has been "pending" long
enough for the note in ``ci.yml`` to go stale by a factor of three (it estimates
~406 files). Blocking enforcement on that pass landing is what let this rot, so
this gate does not wait for it.

## The ratchet

Every file is required to be black-clean *except* those recorded in the baseline:

* a file **not** in the baseline must be clean -- no new unformatted code lands,
  which is the property the missing gate was supposed to provide;
* a file **in** the baseline that has *become* clean must be **removed** from it,
  so the list shrinks instead of rotting.

Nothing demands that a baselined file be reformatted, so no PR is forced to carry
unrelated churn. Touching one is still free: it stays listed until someone
formats it deliberately.

This deliberately mirrors ``check_per_file_coverage.py`` -- same offender/graduate
vocabulary, same prune-only refresh -- because the repository already solved
"large pre-existing violation set, must only shrink" once, and a second shape for
the same problem is a second thing to learn.

## Scope

The "new offender" verdict covers only the files THIS change touches. Judging the
whole tree sounds stricter but is not: the base branch keeps merging files that
are not black-clean until this gate is live, and CI evaluates a PR's merge ref, so
an unscoped gate reddens a PR for someone else's file with no rebase involved. That
happened three times while landing this, which is how the scoping earned its place.

When no base ref is resolvable -- a bare push, a detached checkout -- the scope
falls back to the whole tree rather than to nothing: a scoping mechanism that fails
open would disable the gate exactly when its inputs are unusual.

The same scope also bounds the WORK. Black runs only on the changed Python files
under ``src/`` and ``test/``: a file this change does not touch cannot be its
offender and cannot graduate on its own. Fork PRs always land on a hosted runner,
where black over the whole tree takes ~13 min and ``backend-lint`` timed out at
25 min about one run in three, so this keeps the black step to seconds.

Three conditions still force the whole tree, because each can change the verdict
for files the diff never names: an undeterminable scope, ``RATCHET_SCOPE_WHOLE_TREE``
(the main-branch audit), and an edit to anything in ``FULL_TREE_TRIGGERS`` (the
black pin and config in ``pyproject.toml``, or the exemption list in
``.github/black-baseline.txt``). A ``pyproject.toml`` edit counts only when the
black requirement CI installs (``--group dev``, through its ``include-group``
entries) or the ``[tool.black]`` table differs from the base: a dependency
pin elsewhere in the file cannot change how black formats, and treating it as a
trigger made such a PR run ~20 min of black on a hosted runner and time out. An
unreadable base keeps it a trigger. A baseline edit that only deletes entries is the
exception: it adds the deleted paths to the scope instead, since removing an
exemption can only matter for those files. The gate scripts themselves are NOT triggers: an
edit to them changes how the verdict is computed, not which files are dirty, and
making them triggers meant a PR that edits the gate could never finish
``backend-lint`` on a hosted runner (three heads of the scoping change itself timed
out at 25 min, black alone taking 14m44s). A gate bug is caught by this module's
own tests and by the whole-tree audit on ``main``.

## Refreshing

``--update-baseline`` only ever DELETES lines: entries that are now clean, and
entries whose file is gone. It never adds a path, so a new offender can never be
silenced by running the refresh -- that is the one rule which keeps the gate from
being a formality. There is deliberately no operation that adds one. Because it
only deletes, it runs black on the listed files alone, not on the whole tree.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASELINE = ROOT / ".github" / "black-baseline.txt"
BASELINE_REL = ".github/black-baseline.txt"
PYPROJECT_REL = "pyproject.toml"
# The dependency group CI installs (`--group dev` in ci.yml); black comes from it.
CI_GROUP = "dev"
DEFAULT_TARGETS = ("src", "test")
# Pinned so the gate cannot start disagreeing with the documented command when a
# contributor's black defaults differ. Matches ci.yml and AGENTS.md.
TARGET_VERSION = "py310"
WOULD_REFORMAT = re.compile(r"^would reformat (.+)$")
# A change to any of these can alter black's verdict for files the diff never names
# (a new pin or config reformats differently; a baseline edit changes who is exempt),
# so it is judged on the whole tree. The gate scripts are deliberately absent: see
# "Scope" above.
FULL_TREE_TRIGGERS = frozenset(
    {
        PYPROJECT_REL,
        BASELINE_REL,
    }
)
BLACK_PIN = re.compile(r"""^\s*["']black==([^"'\s]+)["']""", re.MULTILINE)
HEADER = """\
# Files that are not black-clean yet. The gate requires every OTHER file to be
# clean, so this list can only shrink.
#
# Do NOT add a path here to make a red gate green: a new offender means the file
# needs `black --target-version py310 <path>`, not an exemption. The refresh
# command below only deletes lines, so it cannot add one for you.
#
# Refresh (after formatting something listed here):
#   python3 scripts/check_black_formatting.py --update-baseline
"""


def _unformatted(targets: tuple[str, ...]) -> set[str]:
    """Return repo-relative paths black would reformat, via one black run."""
    existing = [name for name in targets if (ROOT / name).exists()]
    if not existing:
        raise SystemExit(f"none of the targets {targets} exist under {ROOT}")
    # Every environment runs black through the recycling wrapper, GitHub-hosted
    # CI included. The compiled Black wheel that x86_64 runners install retains
    # memory per worker across files (docs/ci/ci-and-reviews.md), and a hosted
    # `ubuntu-latest` VM has no cgroup cap, so a native pool exhausts the whole
    # 16 GB host and the runner is torn down mid-step (exit 143) rather than one
    # worker being OOM-killed. One file per worker bounds that retention.
    launcher = [str(Path(__file__).with_name("bounded_black.py"))]
    proc = subprocess.run(
        [
            sys.executable,
            *launcher,
            "--check",
            "--target-version",
            TARGET_VERSION,
            *existing,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    # black exits 1 for "would reformat", 123 for an internal error. Only the
    # former is a verdict; the latter must not read as "everything is clean".
    if proc.returncode not in (0, 1):
        sys.stderr.write(proc.stderr)
        sys.stderr.write(f"black failed with exit code {proc.returncode}\n")
        raise SystemExit(123)
    found: set[str] = set()
    for line in proc.stderr.splitlines():
        match = WOULD_REFORMAT.match(line.strip())
        if not match:
            continue
        # black reports a file found under a directory argument as an absolute
        # path, and a file named on the command line as given, relative to its
        # own cwd (ROOT), not this process's. Resolve against ROOT and store
        # repo-relative paths, so baseline entries match in every checkout.
        raw = Path(match.group(1))
        try:
            relative = (ROOT / raw).resolve().relative_to(ROOT)
        except ValueError:
            raise SystemExit(f"black reported a path outside the repository: {raw}")
        found.add(relative.as_posix())
    # Exit 1 with nothing parsed is NOT "zero offenders". `python -m black` also
    # exits 1 when the module is absent, so an environment without black would
    # otherwise look like a fully formatted tree -- and `--update-baseline` would
    # then write an EMPTY baseline over every recorded path, destroying the
    # ratchet in a way no gate run afterwards could detect. Exit 0 with nothing
    # parsed is the real "all clean" answer and stays allowed.
    if proc.returncode == 1 and not found:
        sys.stderr.write(proc.stderr)
        raise SystemExit(
            "black exited 1 but reported no 'would reformat' file. Refusing to "
            "treat that as a clean tree: it is what a missing or broken black "
            "looks like, and acting on it would erase the baseline."
        )
    return found


def _require_pinned_black() -> None:
    """Refuse a prune unless the running black is the pin: a prune revokes a file's exemption."""
    pyproject = ROOT / "pyproject.toml"
    match = BLACK_PIN.search(pyproject.read_text(encoding="utf-8"))
    if match is None:
        raise SystemExit(f"no black== pin found in {pyproject}")
    pinned = match.group(1)
    try:
        installed = importlib.metadata.version("black")
    except importlib.metadata.PackageNotFoundError:
        installed = "(not installed)"
    if installed != pinned:
        raise SystemExit(
            f"refusing to prune: black {installed} is running, not the pinned "
            f"{pinned}; pip install 'black=={pinned}'"
        )


def _load_scope():
    """The shared diff-scope answer (see scripts/ratchet_scope.py).

    Loaded by path, not imported: ``scripts/`` is not a package, so a plain
    import would resolve only by accident of ``sys.path[0]`` -- and not at all
    when a test loads this gate by path. The resolver lives there because three
    merge-ref ratchets need the identical answer to "which files does THIS
    change touch"; a private copy per gate is how they would come to disagree.
    """
    script = ROOT / "scripts" / "ratchet_scope.py"
    spec = importlib.util.spec_from_file_location("ratchet_scope", script)
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load {script}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _scoped_targets(changed: set[str] | None) -> tuple[str, ...] | None:
    """The files black must look at for this change, or None for the whole tree."""
    if changed is None or changed & FULL_TREE_TRIGGERS:
        return None
    roots = tuple(f"{name}/" for name in DEFAULT_TARGETS)
    return tuple(
        sorted(
            path
            for path in changed
            if path.endswith((".py", ".pyi")) and path.startswith(roots) and (ROOT / path).is_file()
        )
    )


def _base_baseline(scope_label: str) -> set[str] | None:
    """The baseline's entries at the base this change is diffed against, or None."""
    scope = _load_scope()
    base = scope.base_ref(scope_label, cwd=ROOT)
    shown = scope.show_at(base, BASELINE_REL, cwd=ROOT) if base else None
    if shown is None:
        return None
    lines = (line.strip() for line in shown.splitlines())
    return {line for line in lines if line and not line.startswith("#")}


def _group_name(name: str) -> str:
    """A dependency-group name as PEP 735 compares it: ``dev_base`` is ``dev-base``."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _group_black_pins(groups: dict, name: str, seen: frozenset[str] = frozenset()) -> set[str]:
    """Every ``black`` requirement the dependency group *name* installs, through its
    ``include-group`` entries; a cycle or a missing group adds nothing. *groups* is
    keyed by normalized name."""
    name = _group_name(name)
    if name in seen or not isinstance(groups.get(name), list):
        return set()
    pins: set[str] = set()
    for item in groups[name]:
        if isinstance(item, dict) and isinstance(item.get("include-group"), str):
            pins |= _group_black_pins(groups, item["include-group"], seen | {name})
        elif isinstance(item, str) and re.match(r"\s*black\s*(?:[=<>!~;\[@]|$)", item):
            pins.add(item.strip())
    return pins


def _black_settings(text: str) -> tuple[object, list[str]] | None:
    """What black's verdict reads from pyproject.toml: ``[tool.black]`` and the black
    requirement(s) CI installs (``--group dev``, resolved through its includes), or None."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    groups = data.get("dependency-groups")
    if isinstance(groups, dict):
        normalized = {_group_name(key): value for key, value in groups.items()}
        pins = sorted(_group_black_pins(normalized, CI_GROUP))
    else:
        pins = []
    tool = data.get("tool", {})
    if not isinstance(tool, dict):
        return None
    return tool.get("black"), pins


def _same_settings(a: object, b: object) -> bool:
    """Equal including TOML types: ``100`` and ``100.0`` (or ``1`` and ``true``) differ."""
    return json.dumps(a, sort_keys=True, default=repr) == json.dumps(
        b, sort_keys=True, default=repr
    )


def _base_pyproject(scope_label: str) -> str | None:
    """pyproject.toml at the base this change is diffed against, or None."""
    scope = _load_scope()
    base = scope.base_ref(scope_label, cwd=ROOT)
    shown = scope.show_at(base, PYPROJECT_REL, cwd=ROOT) if base else None
    # show_at decodes with replacement, so U+FFFD marks bytes that were not UTF-8:
    # such a base was never a valid config to compare against.
    if shown is None or "\ufffd" in shown:
        return None
    return shown


def _rescope_pyproject(changed: set[str], scope_label: str) -> tuple[set[str], str | None]:
    """Drop a pyproject.toml edit that leaves black's pin and config as they were.

    Returns the scope and, when the edit still forces the tree, why.
    """
    if PYPROJECT_REL not in changed:
        return changed, None
    old = _base_pyproject(scope_label)
    if old is None:
        return changed, "pyproject.toml at the base could not be read"
    head = ROOT / PYPROJECT_REL
    try:
        text = head.read_text(encoding="utf-8") if head.is_file() else None
    except (OSError, UnicodeError):
        return changed, "pyproject.toml could not be read"
    before = _black_settings(old)
    after = _black_settings(text) if text is not None else None
    if before is None or not _same_settings(before, after) or not before[1]:
        return changed, "the black pin or [tool.black] changed"
    return changed - {PYPROJECT_REL}, None


def _rescope_baseline_deletion(
    changed: set[str], scope_label: str, current: set[str]
) -> tuple[set[str], str | None]:
    """Replace a deletion-only baseline edit with the paths it removed.

    Removing an entry only revokes an exemption, so checking exactly the removed
    paths reaches the same verdict as the whole tree. An added or changed entry
    could exempt any file, so it (or an unreadable base) still forces the tree.
    Returns the scope and, when a baseline edit still forces the tree, why.
    """
    if changed & FULL_TREE_TRIGGERS != {BASELINE_REL}:
        return changed, None
    old = _base_baseline(scope_label)
    if old is None:
        return changed, "the baseline at the base could not be read"
    if not current <= old:
        return changed, "the baseline edit adds an entry"
    return (changed - {BASELINE_REL}) | (old - current), None


def _read_baseline(path: Path) -> list[str]:
    if not path.is_file():
        raise SystemExit(
            f"baseline {path} is missing; restore it from git rather than regenerating "
            "it, since a regenerated baseline would silently absorb every offender "
            "added since it was recorded"
        )
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _write_baseline(path: Path, paths: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(f"{entry}\n" for entry in sorted(paths))
    path.write_text(HEADER + body, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument(
        "--update-baseline",
        action="store_true",
        help="prune entries that are now clean or gone; never adds a path",
    )
    args = parser.parse_args(argv)

    if args.update_baseline:
        _require_pinned_black()

    baseline = set(_read_baseline(args.baseline))

    if args.update_baseline:
        if not any((ROOT / target).exists() for target in DEFAULT_TARGETS):
            raise SystemExit(f"none of the targets {DEFAULT_TARGETS} exist under {ROOT}")
        # A prune can only drop entries, so only the listed files can change its
        # answer: black over the whole tree took minutes to say the same thing.
        listed = tuple(sorted(entry for entry in baseline if (ROOT / entry).is_file()))
        unformatted = _unformatted(listed) if listed else set()
        survivors = baseline & unformatted
        pruned = len(baseline) - len(survivors)
        _write_baseline(args.baseline, survivors)
        print(f"pruned {pruned} entr(y/ies); {len(survivors)} remain")
        return 0

    changed, scope_label = _load_scope().changed_paths()
    why_full: str | None = None
    # The scope log counts what the change touched, not what is left after rescoping.
    touched = len(changed) if changed is not None else 0
    if changed is not None:
        changed, why_full = _rescope_pyproject(changed, scope_label)
    if changed is not None and why_full is None:
        changed, why_full = _rescope_baseline_deletion(changed, scope_label, baseline)
    targets = _scoped_targets(changed)
    print(f"black gate scope: {scope_label}", end="")
    if changed is None:
        print("")
    elif targets is None:
        reason = why_full or "a black-config or baseline file changed"
        print(f" ({touched} changed file(s); whole tree, {reason})")
    else:
        print(f" ({touched} changed file(s); {len(targets)} checked)")

    if targets is None:
        unformatted = _unformatted(DEFAULT_TARGETS)
    elif targets:
        unformatted = _unformatted(targets)
    else:
        unformatted = set()
    unlisted = unformatted - baseline
    if changed is None or targets is None:
        graduated = sorted(baseline - unformatted)
    else:
        # Only a baselined file this change touched can have become clean, plus any
        # entry whose file no longer exists (a delete or rename shows only the new
        # path in the diff, so the old entry would otherwise go stale unseen).
        missing = {entry for entry in baseline if not (ROOT / entry).is_file()}
        graduated = sorted(((baseline & changed) | missing) - unformatted)
    if changed is None:
        new_offenders = sorted(unlisted)
    else:
        # Only THIS change's files can be its offenders. Without this the gate
        # reports files the base branch merged after the baseline was recorded,
        # so a PR's colour would depend on other people's formatting hygiene --
        # observed three times while landing this gate, once per rebase.
        new_offenders = sorted(unlisted & changed)

    for path in new_offenders:
        print(
            f"::error file={path}::not black-formatted. Run: black --target-version {TARGET_VERSION} {path}"
        )
    if graduated:
        print(
            f"::error::{len(graduated)} baselined file(s) are now black-clean. "
            "Remove them so the baseline keeps shrinking: "
            "python3 scripts/check_black_formatting.py --update-baseline"
        )
        for path in graduated:
            print(f"  {path}")

    if new_offenders or graduated:
        print(
            f"\nblack gate FAILED: {len(new_offenders)} new offender(s), "
            f"{len(graduated)} graduated entr(y/ies) to prune."
        )
        return 1

    print(
        "black gate passed: nothing in scope is unformatted outside the baseline "
        f"({len(baseline)} known-unformatted file(s) still listed)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Build the unified diff an AI review lane reads, with whole-file deletion bodies omitted.

A pull request that deletes a large tree (a built-in app's copy, say) produces a
diff that is mostly removed lines, and every review lane that caps its diff fails
closed past 1,000,000 bytes. A deleted file has no behaviour left to judge line by
line, so this prints ``git diff --no-color <range>`` with ONE difference: each
whole-file deletion (``--diff-filter=D``, so never a rename, a copy or a type
change) keeps its git header, through ``+++ /dev/null``, and its body is replaced
by one stub line naming the path and its removed-line count from
``git diff --numstat`` (``-`` for a binary file). One line at the top says how many
bodies were omitted. Every other file keeps every hunk, removed lines included, and
with nothing to omit the output is exactly git's.

Every git call that renders or counts content reads attributes from the base
commit (``git --attr-source=<base-commit>``), never from the checkout. A git too
old for that option renders the patch with ``--text --no-textconv --no-ext-diff``
instead, and says so on stderr.

A deletion on a security-relevant path keeps its whole body, so the removal of a
guard is read rather than summarized. That set is not a list of this module's own.
It is the union of:

* ``SENSITIVE_GLOBS`` in ``.github/scripts/sensitive_change_review.py``, the paths
  Sensitive Change Review gates (``*`` crosses ``/``, as ``fnmatch`` has it);
* the ``SCOPE-SURFACE`` array in ``.github/workflows/security-scope-review.yml``,
  the surface Security Scope Review arms on (git pathspecs, read with the same
  one-quoted-entry-per-line contract the fork scope lane extracts);
* ``KEPT_BEYOND_THE_GATE_LISTS`` below, which names only what neither gate covers.

Both gate lists are read with git from ``--base-commit`` (the base commit) and
parsed, never imported or executed, so a pull request cannot narrow the set that
decides which of its own deletions get read. When either list cannot be read,
nothing is omitted.

The lanes run this file from its base-commit blob, never from the checkout: the
checkout holds the change under review, and the program that decides which of
its lines a reviewer reads must not be one that change can edit.

Usage: review_diff.py --base-commit <base-sha> <range>   (the patch is written to stdout)
Exit codes: 0 the patch was written, 2 git could not produce it or bad arguments.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import re
import subprocess
import sys
from typing import Mapping, NamedTuple, Optional, Sequence

GLOBS_SOURCE = ".github/scripts/sensitive_change_review.py"
GLOBS_NAME = "SENSITIVE_GLOBS"
SURFACE_SOURCE = ".github/workflows/security-scope-review.yml"
SURFACE_BEGIN = "SCOPE-SURFACE-BEGIN"
SURFACE_END = "SCOPE-SURFACE-END"
# The fork scope lane's own extraction rule: one single-quoted pathspec per line.
_SURFACE_ENTRY = re.compile(r"^\s*'([^']+)'\s*$")

#: Security-relevant paths that neither gate list names, matched like
#: ``SENSITIVE_GLOBS``. These are only for keeping a deletion's body here: adding
#: them to ``SENSITIVE_GLOBS`` would widen what Sensitive Change Review demands.
KEPT_BEYOND_THE_GATE_LISTS: tuple[str, ...] = (
    # The route access tables: which route is labelled what, and which requests
    # token auth lets through untouched.
    "src/kiro_crew/dashboard/route_access.py",
    "src/kiro_crew/dashboard/token_auth*.py",
    # The evaluators that read the keystone policy files (security_policy.json,
    # profiles/, admission_policy.json). The keystone path list itself lives
    # under src/kiro_crew/security/, which SENSITIVE_GLOBS already covers.
    "src/kiro_crew/platform/governance*",
    "src/kiro_crew/platform/admission.py",
    # The CI gates and review rules: deleting one whole removes a check.
    ".github/workflows/*",
    ".github/scripts/*",
    ".github/actions/*",
    ".github/review-prompts/*",
    ".github/CODEOWNERS",
    "scripts/check_*.py",
    "semgrep/*",
    "AUTOSDE.yaml",
    "website/AUTOSDE.yaml",
    # The tests AGENTS.md names as the pins of its security invariants and gates.
    "test/test_sandbox_governance_mask.py",
    "test/test_denied_commands_security.py",
    "test/test_security_gate_liveness.py",
    "test/test_mcp_cron_security_scripts.py",
    "test/test_cloud_config.py",
    "test/test_flake_pattern_ratchet.py",
)

#: Starts every line this module adds, so no reader can take one for diff content.
MARKER = b"[review-diff]"

# git's C-style path quoting (``quote_c_style`` with ``core.quotePath`` on, git's
# default): these bytes get a letter escape, every other control byte, DEL and
# every byte >= 0x80 an octal one.
_LETTER_ESCAPES = {
    0x07: b"a",
    0x08: b"b",
    0x09: b"t",
    0x0A: b"n",
    0x0B: b"v",
    0x0C: b"f",
    0x0D: b"r",
    0x22: b'"',
    0x5C: b"\\",
}
# A file's section of a patch begins at a line starting "diff --git ". No other
# patch line can: every hunk line starts with " ", "+", "-" or "\".
_SECTION_START = re.compile(rb"(?m)^(?=diff --git )")
# Where a section's header ends and its body begins.
_BODY_START = (b"@@ ", b"Binary files ", b"GIT binary patch")


class GitError(Exception):
    """git could not produce what was asked for."""


class Rendering(NamedTuple):
    """The git options that decide how content is rendered and counted."""

    #: Options before the git subcommand.
    prefix: tuple[str, ...]
    #: Options for the patch.
    patch: tuple[str, ...]
    #: Options for the deletion counts.
    counts: tuple[str, ...]


class KeptPaths(NamedTuple):
    """The deleted paths whose body stays in the diff."""

    #: ``fnmatch`` globs, where ``*`` also matches ``/``.
    globs: tuple[str, ...]
    #: git pathspecs with no magic: a file, or a directory and all below it.
    pathspecs: tuple[str, ...]

    def keeps(self, path: str) -> bool:
        if any(fnmatch.fnmatchcase(path, glob) for glob in self.globs):
            return True
        for spec in self.pathspecs:
            root = spec.rstrip("/")
            if path == root or path.startswith(root + "/"):
                return True
        return False


def sensitive_globs_from_source(text: str) -> tuple[str, ...]:
    """``SENSITIVE_GLOBS`` out of the gate's source, parsed and never executed."""
    for node in ast.parse(text).body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name, value = node.target.id, node.value
        elif (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            name, value = node.targets[0].id, node.value
        else:
            continue
        if name != GLOBS_NAME or value is None:
            continue
        globs = ast.literal_eval(value)
        if isinstance(globs, (tuple, list)) and globs and all(isinstance(g, str) for g in globs):
            return tuple(globs)
    raise ValueError(f"{GLOBS_NAME} is not a non-empty literal sequence of strings")


def surface_from_workflow(text: str) -> tuple[str, ...]:
    """The pathspecs between the ``SCOPE-SURFACE`` sentinels of the scope lane."""
    inside = False
    entries: list[str] = []
    for line in text.splitlines():
        if SURFACE_BEGIN in line:
            inside = True
            continue
        if SURFACE_END in line:
            inside = False
            continue
        match = _SURFACE_ENTRY.match(line) if inside else None
        if match:
            entries.append(match.group(1))
    if not entries:
        raise ValueError(f"no pathspec between {SURFACE_BEGIN} and {SURFACE_END}")
    return tuple(entries)


def kept_paths_from_sources(sensitive_source: str, surface_workflow: str) -> KeptPaths:
    return KeptPaths(
        globs=sensitive_globs_from_source(sensitive_source) + KEPT_BEYOND_THE_GATE_LISTS,
        pathspecs=surface_from_workflow(surface_workflow),
    )


def quote_path(name: bytes) -> bytes:
    """``name`` as git prints it in a patch header."""
    if not any(b < 0x20 or b >= 0x7F or b in _LETTER_ESCAPES for b in name):
        return name
    out = bytearray(b'"')
    for b in name:
        if b in _LETTER_ESCAPES:
            out += b"\\" + _LETTER_ESCAPES[b]
        elif b < 0x20 or b >= 0x7F:
            out += b"\\%03o" % b
        else:
            out.append(b)
    out += b'"'
    return bytes(out)


def deletion_header(path: bytes) -> bytes:
    """The first line of a deleted file's section of the patch."""
    return b"diff --git " + quote_path(b"a/" + path) + b" " + quote_path(b"b/" + path)


def _git(args: Sequence[str], cwd: Optional[str], env: Optional[Mapping[str, str]]) -> bytes:
    """Run git, returning its stdout. Its stderr goes to ours, as a bare `git diff` does."""
    proc = subprocess.run(["git", *args], cwd=cwd, env=env, stdout=subprocess.PIPE)
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} exited {proc.returncode}")
    return proc.stdout


def _warn(message: str) -> None:
    print(f"::warning::review_diff: {message}", file=sys.stderr)


def attr_source_supported(
    base_commit: str, cwd: Optional[str] = None, env: Optional[Mapping[str, str]] = None
) -> bool:
    """Whether this git reads attributes from ``base_commit`` (``--attr-source``)."""
    proc = subprocess.run(
        [
            "git",
            f"--attr-source={base_commit}",
            "rev-parse",
            "--verify",
            "-q",
            f"{base_commit}^{{commit}}",
        ],
        cwd=cwd,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc.returncode == 0


def rendering(
    base_commit: str, cwd: Optional[str] = None, env: Optional[Mapping[str, str]] = None
) -> Rendering:
    """Attributes from the base commit, or, where git cannot, every file as text."""
    if attr_source_supported(base_commit, cwd, env):
        return Rendering((f"--attr-source={base_commit}",), (), ())
    _warn(
        "this git cannot read attributes from the base commit (--attr-source); "
        "rendering the patch with --text --no-textconv --no-ext-diff"
    )
    return Rendering(
        (), ("--text", "--no-textconv", "--no-ext-diff"), ("--no-textconv", "--no-ext-diff")
    )


def _kept_paths(
    base_commit: str,
    render: Rendering,
    cwd: Optional[str],
    env: Optional[Mapping[str, str]],
) -> Optional[KeptPaths]:
    try:
        globs_text = _git([*render.prefix, "show", f"{base_commit}:{GLOBS_SOURCE}"], cwd, env)
        surface_text = _git([*render.prefix, "show", f"{base_commit}:{SURFACE_SOURCE}"], cwd, env)
        return kept_paths_from_sources(globs_text.decode("utf-8"), surface_text.decode("utf-8"))
    except (GitError, SyntaxError, TypeError, UnicodeDecodeError, ValueError) as exc:
        _warn(
            f"the security-relevant path lists at {base_commit} could not be read ({exc}); "
            "omitting no deletion body"
        )
        return None


def _deleted_files(
    rng: str, render: Rendering, cwd: Optional[str], env: Optional[Mapping[str, str]]
) -> dict[bytes, str]:
    """Each whole-file deletion's raw path and its removed-line count (``-`` if binary).

    The same porcelain ``git diff`` with the same rename detection as the patch, so a
    file git pairs as a rename is ``R`` here and never listed.
    """
    args = ["diff", "--no-color", *render.counts, "--numstat", "-z", "--diff-filter=D", rng]
    out = _git([*render.prefix, *args], cwd, env)
    removed: dict[bytes, str] = {}
    for record in out.split(b"\0"):
        if not record:
            continue
        _added, gone, path = record.split(b"\t", 2)
        removed[path] = gone.decode("ascii")
    return removed


def _is_deletion(section: bytes) -> bool:
    for line in section.split(b"\n")[1:]:
        if line.startswith(b"deleted file mode "):
            return True
        if line.startswith((b"--- ",) + _BODY_START):
            return False
    return False


def _stub(section: bytes, path: bytes, removed: str) -> bytes:
    """``section`` cut to its header, then one line naming what was dropped."""
    header: list[bytes] = []
    for line in section.split(b"\n"):
        if line.startswith(_BODY_START):
            break
        header.append(line)
    while header and not header[-1]:
        header.pop()
    note = b"%s body omitted: %s was deleted whole (removed lines: %s)" % (
        MARKER,
        quote_path(path),
        removed.encode("ascii"),
    )
    return b"\n".join(header + [note]) + b"\n"


def _summary(count: int) -> bytes:
    if count == 1:
        what = b"1 whole-file deletion below shows only its git header"
    else:
        what = b"%d whole-file deletions below show only their git header" % count
    return (
        b"%s %s and a stub line naming the path and its removed-line count "
        b'("-" for a binary file), not its removed lines. Every other change, and every '
        b"deletion on a security-relevant path, is shown in full.\n" % (MARKER, what)
    )


def build(
    rng: str,
    base_commit: str,
    cwd: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> bytes:
    """The review diff for ``rng``: git's patch with whole-file deletion bodies omitted."""
    render = rendering(base_commit, cwd, env)
    patch = _git([*render.prefix, "diff", "--no-color", *render.patch, rng], cwd, env)
    kept = _kept_paths(base_commit, render, cwd, env)
    if kept is None:
        return patch
    try:
        deleted = _deleted_files(rng, render, cwd, env)
    except (UnicodeDecodeError, ValueError) as exc:
        _warn(f"could not read the deleted-file list ({exc}); omitting no deletion body")
        return patch
    omit = {
        deletion_header(path): (path, removed)
        for path, removed in deleted.items()
        if not kept.keeps(path.decode("utf-8", "surrogateescape"))
    }
    if not omit:
        return patch
    sections: list[bytes] = []
    omitted = 0
    for section in _SECTION_START.split(patch):
        hit = omit.get(section.split(b"\n", 1)[0])
        if hit is not None and _is_deletion(section):
            sections.append(_stub(section, *hit))
            omitted += 1
        else:
            sections.append(section)
    if omitted < len(omit):
        # Fails toward MORE content: an unmatched deletion keeps its whole body.
        _warn(f"{len(omit) - omitted} deleted file(s) not found in the patch keep their body")
    if not omitted:
        return patch
    return _summary(omitted) + b"".join(sections)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Print the review diff for RANGE, whole-file deletion bodies omitted."
    )
    parser.add_argument(
        "--base-commit",
        required=True,
        help="the base commit the security-relevant path lists are read from",
    )
    parser.add_argument("range", help="the git diff range, such as <merge-base>..<head>")
    args = parser.parse_args(argv)
    for value in (args.base_commit, args.range):
        if not value or value.startswith("-"):
            print(f"::error::review_diff: not a revision: {value!r}", file=sys.stderr)
            return 2
    try:
        out = build(args.range, args.base_commit)
    except GitError as exc:
        print(f"::error::review_diff: {exc}", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(out)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())

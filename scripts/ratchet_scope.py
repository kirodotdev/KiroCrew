#!/usr/bin/env python3
"""ratchet_scope.py -- one answer to "which files and lines does THIS change touch".

The merge-ref ratchets (``check_black_formatting.py``,
``check_subprocess_encoding.py``, ``check_agent_sdk_boundary.py``,
``check_sync_io_in_async.py``) record a pre-existing violation set as legacy and
then judge only what the change in front of them adds. All four need the same pair
of answers -- the changed-file set and the added-line set -- and they must agree:
a scope fix applied to one private copy and not the others would make the same
added line red under one gate and green under another, for no reason a
contributor could see.

Two gate families share this module and differ ONLY in how the base is named.
The merge-ref family above discovers the checkout shape itself
(``changed_paths()`` / ``added_lines()``). ``check_brand_name.py``,
``check_harness_parity.py`` and ``check_focus_cue.py`` are handed an explicit
base ref instead (``*_BASE_REF``, resolved inside Actions to the PR's
``base.sha`` so a run never picks up base moves landing after it started); they
use the ``*_at`` entry points below (``resolve_base`` / ``changed_paths_at`` /
``added_lines_at``), which keep that env-provided base semantics while sharing
the diff PARSING — N private parsers meant the same added line could be judged
differently by different gates, and a scope fix to one copy left the others
wrong.

``changed_paths`` names each checkout shape it tries and reports the winner,
because they fail in ways that look alike and an earlier version of the black
gate silently fell back to whole-tree scope on CI. ``added_lines`` reads the diff
endpoints that SAME answer named, so both descriptions are of one diff -- an
added-line set computed against a different base than the changed-file set is
worse than no added-line set at all.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

#: Set to a non-empty value to make :func:`changed_paths` answer "whole tree".
#:
#: A diff scope is the right question on a pull request and the WRONG one on a
#: push to a branch that is already the base: there ``origin/main...HEAD`` is
#: empty, so every consuming ratchet judges zero files and reports green
#: whatever the tree holds. A caller that means to measure an integrated tree
#: says so here rather than relying on a diff that happens to be empty.
WHOLE_TREE_ENV = "RATCHET_SCOPE_WHOLE_TREE"

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

#: The variables that set git's global pathspec mode. git refuses
#: ``--literal-pathspecs`` beside the glob or icase one, so no call here inherits one.
_PATHSPEC_MODES = frozenset(
    {"GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"}
)


def _git_names() -> Any:
    """``scripts/git_names.py``, the one reader of a patch header's quoted names.

    Loaded on first use, so a gate that copies this file alone into a scratch
    repository and calls only the ``*_at`` entry points needs no copy of it.
    """
    scripts = os.path.dirname(os.path.abspath(__file__))
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import git_names  # noqa: E402  (reused, not copied)

    return git_names


def _run_git(
    args: tuple[str, ...], cwd: Path, *, check: bool = False
) -> subprocess.CompletedProcess:
    """``git *args`` in *cwd*, both streams as str, with no pathspec mode set.

    A ``-z`` listing is captured as bytes and decoded here: text mode turns a CR
    inside a name into a newline. Any other output keeps text mode.
    """
    env = {key: value for key, value in os.environ.items() if key not in _PATHSPEC_MODES}
    if "-z" not in args:
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            check=check,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
    raw = subprocess.run(["git", *args], cwd=cwd, capture_output=True, env=env)
    out, err = raw.stdout.decode("utf-8", "replace"), raw.stderr.decode("utf-8", "replace")
    if check and raw.returncode != 0:
        raise subprocess.CalledProcessError(raw.returncode, raw.args, out, err)
    return subprocess.CompletedProcess(raw.args, raw.returncode, out, err)


def _git(*args: str) -> tuple[int, str]:
    proc = _run_git(args, ROOT)
    return proc.returncode, proc.stdout


def _git_strict(*args: str) -> str:
    """Run git, returning stdout and RAISING ``CalledProcessError`` on failure.

    The explicit-base entry points use this instead of :func:`_git` because
    their callers fail CLOSED: an env-base gate that cannot see its base must
    refuse to pass, and the exception carries git's stderr so each gate can
    fold it into its own gate-named message. ``errors="replace"`` for the same
    reason as everywhere else here: ``--text`` makes git emit the content of a
    file that is not valid UTF-8, and a strict decode would raise inside
    ``subprocess`` — a traceback instead of a verdict.
    """
    return _run_git(args, ROOT, check=True).stdout


def _base_branch_refs() -> tuple[str, ...]:
    """The base-branch refs to probe, nearest first.

    A pull request names its base in ``GITHUB_BASE_REF``; a push names the
    branch it landed on in ``GITHUB_REF_NAME``. A release branch is probed
    before ``main`` so a backport is scoped against the branch it targets
    rather than against everything ``main`` merged since the cut. ``main`` is
    always kept as the last resort: a ref this checkout does not have makes git
    fail, and the probe then moves on to the next one, so a run outside CI (or
    a test repository with only ``main``) behaves exactly as before.

    Every ref is spelled in full. git reads a short ``origin/main`` as a local
    branch or tag of that name before the remote's, and a bare ``main`` as a tag
    before the branch, so a namesake would be probed in their place.
    """
    branch = os.environ.get("GITHUB_BASE_REF", "").strip()
    if not branch and os.environ.get("GITHUB_EVENT_NAME") == "push":
        branch = os.environ.get("GITHUB_REF_NAME", "").strip()
    head: tuple[str, ...] = ()
    if branch and branch != "main":
        head = (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}")
    return (*head, "refs/remotes/origin/main", "refs/heads/main")


def _first_parent_is_base() -> bool:
    """True when HEAD's FIRST parent is the base branch's commit.

    Two checkout shapes answer "HEAD is a merge", and they need opposite diffs:

    * CI's ``pull_request`` merge ref puts the BASE first, so ``HEAD^1..HEAD``
      is exactly this change.
    * A local ``git merge origin/main`` on a feature branch puts the FEATURE
      tip first, so ``HEAD^1..HEAD`` is only what main brought in and the
      branch's own commits are invisible -- every consuming ratchet then
      under-scopes, and a local run passes a gate CI goes on to fail.

    Which shape this is is decided by which parent the base branch can reach:
    on the CI shape ``HEAD^1`` IS a commit of the base. The base refs tried
    here are the same list (:func:`_base_branch_refs`), in the same order, as
    the three-dot fallback's, so
    a checkout with only a local ``main`` (a merge made ON main has its prior
    tip as ``HEAD^1``, which ``main`` reaches) still recognises the shape. A
    failing git -- neither ref resolvable -- answers False, so an
    unrecognisable merge falls through to the three-dot attempts rather than
    trusting a parent order nothing verified.
    """
    for base in _base_branch_refs():
        code, _ = _git("merge-base", "--is-ancestor", "HEAD^1", base)
        if code == 0:
            return True
    return False


def _pr_own_head() -> str:
    """The PR's own head commit: ``HEAD^2`` on a CI pull-request merge-commit.

    ``actions/checkout`` on a ``pull_request`` event produces a synthetic MERGE
    commit (``refs/pull/N/merge`` = base_tip merged with PR_head).  The PR's own
    commits live under ``HEAD^2`` (the second parent).

    Diffing from ``resolve_base(base.sha)`` to the working tree (= the merge
    commit) therefore spans base.sha through the merge commit -- it includes
    every file the base branch changed AFTER the PR was opened.  On a stale PR
    that means hundreds of test files appear "changed" and the stability gate
    repeats the near-full suite (observed on a stale PR: 268 files, 3 passes).

    The return value is ``"HEAD^2"`` only when THREE conditions all hold: the
    process is running in a GitHub Actions ``pull_request`` event
    (``GITHUB_EVENT_NAME``), HEAD is a merge commit, and the first parent is
    reachable from the base branch.  All other cases -- local runs, push events,
    a shallow clone where the ancestry probe cannot complete -- return ``"HEAD"``,
    leaving :func:`changed_paths_at` and :func:`resolve_base` with their existing
    working-tree-diff semantics.
    """
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        return "HEAD"
    code, out = _git("rev-list", "--parents", "-n", "1", "HEAD")
    if code == 0 and len(out.split()) >= 3 and _first_parent_is_base():
        return "HEAD^2"
    return "HEAD"


def changed_paths() -> tuple[set[str] | None, str]:
    """This change's paths plus how they were determined, for the log.

    Several checkout shapes have to work and they fail in ways that look alike, so
    each attempt is named and the winner is printed. Guessing silently is what let
    an earlier version of the black gate fall back to whole-tree scope on CI
    without saying so, and then report a file the base branch had merged.

    * A ``pull_request`` checkout leaves HEAD as the MERGE commit, whose tree is
      the base tree plus this change. So ``diff HEAD^1 HEAD`` is exactly this
      change -- but only once ``_first_parent_is_base`` confirms, against a
      resolvable base ref, that ``HEAD^1`` really is the base: a local
      ``git merge origin/main`` is ALSO a merge at HEAD, with the parents the
      other way around, and taking ``HEAD^1..HEAD`` there would scope to what
      main brought in instead of this change.
    * ``diff HEAD^1 HEAD^2`` is equivalent but needs BOTH parents' trees, which a
      shallow clone may not have.
    * Locally HEAD is the branch tip -- or an unrecognised merge -- so the
      three-dot diff against the base branch is the right question, plus the edits
      not committed yet.

    None means undeterminable, and the caller must then judge the whole tree
    rather than nothing: a scope that fails open disables the gate exactly when
    its inputs are unusual.

    ``WHOLE_TREE_ENV`` short-circuits to that same None, for a caller whose
    question really is about a whole tree. It is checked FIRST so the answer
    cannot depend on which checkout shape a run happens to have -- an empty
    diff is indistinguishable from a clean change, and that ambiguity is what
    the override exists to remove.
    """
    if os.environ.get(WHOLE_TREE_ENV, "").strip():
        return None, f"whole tree ({WHOLE_TREE_ENV} set)"
    code, out = _git("rev-list", "--parents", "-n", "1", "HEAD")
    is_merge = code == 0 and len(out.split()) >= 3
    attempts: list[tuple[str, list[str]]] = []
    # `-z` prints each path verbatim; line output C-quotes a non-ASCII name, and
    # the quoted spelling matches no file a gate then reads.
    if is_merge and _first_parent_is_base():
        attempts.append(("merge HEAD^1..HEAD", ["diff", "--name-only", "-z", "HEAD^1", "HEAD"]))
        attempts.append(("merge parents", ["diff", "--name-only", "-z", "HEAD^1", "HEAD^2"]))
    for base in _base_branch_refs():
        attempts.append((f"{base}...HEAD", ["diff", "--name-only", "-z", f"{base}...HEAD"]))
    for label, args in attempts:
        code, out = _git(*args)
        if code == 0:
            paths = {path for path in out.split("\0") if path.strip()}
            return paths | (_uncommitted_paths() if label.endswith("...HEAD") else set()), label
    return None, "undeterminable (judging the whole tree)"


def _uncommitted_paths() -> set[str]:
    """Paths with edits that are not committed yet, new files included.

    The gates read the working tree, so a run before the commit has to judge these files
    too: a new file nobody added yet would otherwise pass here and fail in CI. CI checks
    out clean, so there this is empty.
    """
    paths: set[str] = set()
    for args in (
        ("diff", "--name-only", "--no-renames", "-z", "HEAD"),
        ("ls-files", "--others", "--exclude-standard", "-z"),
    ):
        code, out = _git(*args)
        if code == 0:
            paths |= {path for path in out.split("\0") if path.strip()}
    return paths


def base_ref(scope_label: str, *, cwd: Path | None = None) -> str | None:
    """The commit a ``changed_paths`` label diffs this change against, or None.

    Both merge labels diff from ``HEAD^1``; ``<base>...HEAD`` diffs from
    ``merge-base(<base>, HEAD)``. An unknown label or a failing git is None, so
    a caller that needs the base cannot silently read a different one.
    """
    if scope_label in ("merge HEAD^1..HEAD", "merge parents"):
        return "HEAD^1"
    if scope_label.endswith("...HEAD"):
        code, out = _git_result("merge-base", scope_label[: -len("...HEAD")], "HEAD", cwd=cwd)
        return out.strip() if code == 0 and out.strip() else None
    return None


def added_lines(scope_label: str) -> dict[str, set[int]] | None:
    """Repo-relative path -> line numbers this change ADDED, or None.

    Uses the diff endpoints named by ``changed_paths``' label, so the added set
    and the changed-file set describe the same base. An unknown label (or a
    failing git) degrades to None -- the added-line rule is then skipped
    rather than guessed, and a caller's count rules still apply.

    The consuming ratchets scan violations from the WORKING TREE, so the line
    numbers here must describe the same file state. For the ``<base>...HEAD``
    label -- the local-run shape -- the diff therefore runs from
    ``merge-base(<base>, HEAD)`` to the working tree (a single-commit
    ``git diff``), matching :func:`added_lines_at`. Diffing to HEAD instead
    would number lines by HEAD's copy of each file: on a tree with uncommitted
    edits, a pre-existing violation can then sit on a line number the HEAD diff
    counts as added, and the gate reports it as new even though committing the
    identical bytes makes it pass. On a clean tree the two diffs are equal, so
    CI -- which checks out clean -- is unaffected. The merge-base (not the base
    TIP) keeps three-dot semantics: a tip diff would count the reversal of the
    base branch's own later commits as this change's added lines. The two merge
    labels are CI checkout shapes with a clean tree and keep their committed
    endpoints; ``merge parents`` has no working-tree form at all.

    Each file's path is read off its ``+++`` line as ``git apply`` reads it
    (``git_names.header_path``): git C-quotes a name holding a non-ASCII byte, a
    quote or a control character there, and writes a TAB after one holding a
    space. That line is read only before the file's first hunk, so an added line
    whose text starts with ``++ `` is never taken for one.
    """
    if scope_label == "merge HEAD^1..HEAD":
        args = ["diff", "--unified=0", "HEAD^1", "HEAD"]
    elif scope_label == "merge parents":
        args = ["diff", "--unified=0", "HEAD^1", "HEAD^2"]
    elif scope_label.endswith("...HEAD"):
        base = base_ref(scope_label)
        if base is None:
            return None
        args = ["diff", "--unified=0", base]
    else:
        return None
    names = _git_names()
    # Bytes, decoded here: text mode turns a CR inside an added line into a newline,
    # and the rest of that line could then pass for a file header.
    proc = subprocess.run(
        names.git_argv("--no-pager", *args),
        cwd=ROOT,
        capture_output=True,
        env=names.git_env(),
    )
    if proc.returncode != 0:
        return None
    added: dict[str, set[int]] = {}
    current: str | None = None
    in_header = True
    # Not splitlines: a name or an added line can hold U+2028, which it ends a line at.
    for line in proc.stdout.decode("utf-8", "replace").split("\n"):
        if line.startswith("diff --git "):
            current, in_header = None, True
            continue
        if in_header and line.startswith("+++ "):
            current = names.header_path(line)  # None for /dev/null
        if line.startswith("@@"):
            in_header = False
        if in_header or current is None:
            continue
        match = _HUNK_RE.match(line)
        if match:
            start = int(match.group(1))
            count = int(match.group(2)) if match.group(2) is not None else 1
            added.setdefault(current, set()).update(range(start, start + count))
    return added


# ---------------------------------------------------------------------------
# Explicit-base entry points, for the env-base gate family
# ---------------------------------------------------------------------------


def parse_added_lines(diff_text: str, *, anchor_deletions: bool = False) -> set[int]:
    """1-based post-image line numbers the hunk headers in ``diff_text`` mark.

    For ONE file's ``--unified=0`` diff: only ``@@`` headers are read, so the
    caller must have scoped the diff to a single path
    (``git diff <frm> -- <path>``). There is deliberately no ``+++``
    attribution here — git QUOTES a path holding a non-ASCII byte on those
    lines, and a ``+++ b/`` parser silently drops that file's hunks. Path
    discovery belongs to :func:`changed_paths_at`, whose ``-z`` output is
    never quoted.

    A deletion-only hunk reads ``+<start>,0``: the change removed lines and
    added none, so by default it contributes nothing (``range(start, start)``
    is empty). ``anchor_deletions=True`` records ``start`` instead, for a gate
    that must see WHERE lines were removed — the focus-cue gate exists to
    catch a deleted cue line, which is invisible to the pure added set.
    """
    lines: set[int] = set()
    for raw in diff_text.splitlines():
        match = _HUNK_RE.match(raw)
        if match is None:
            continue
        start = int(match.group(1))
        count = int(match.group(2)) if match.group(2) is not None else 1
        if count == 0:
            if anchor_deletions:
                lines.add(start)
            continue
        lines.update(range(start, start + count))
    return lines


def resolve_base(base: str) -> str:
    """The commit an env-provided base ref measures against, ANNOUNCED.

    ``merge-base`` is the honest divergence point, but a shallow CI clone
    fetches the base commit as its own tip with no shared history, so it often
    has none -- the base tip is then the fallback. This is resolution, not
    parsing: it is the one step the env-base family does differently from the
    resolver above, so it stays a separate function the gates call once per
    run.

    The fallback is a DEGRADED answer and this function says so on the way past,
    because a verdict computed against the wrong base is otherwise
    indistinguishable from one computed against the right base. Measuring a
    working tree against the base TIP rather than the divergence point puts
    every commit the base gained since the fork into the comparison, and the
    direction is worth naming precisely rather than assumed:

    * A line the BASE removed after the fork is absent from the tip and present
      here, so it reads as a line THIS branch added. An added-line gate can
      then report a violation on a line the branch never wrote. That is the
      common case and it over-blocks.
    * A line the base ADDED after the fork reads as a deletion, which widens
      ``changed_paths_at`` to files the branch never touched.
    * It can also fail OPEN, narrowly: a line the base added independently and
      identically is in both trees, so it appears as no change at all and the
      gate stops attributing it to the branch that did add it.

    Announced on stdout as a workflow command, matching the gates that call it,
    and as a ``warning`` on the fallback path so it surfaces as an annotation
    instead of a log line nobody opens. Announcing the SUCCESS path too is
    deliberate: a run that prints nothing cannot be told from one whose
    announcement was lost, which is the same unfalsifiable-pass problem one
    layer up.

    Printed unconditionally, with no once-per-base guard, because "once per
    run" above is a counted fact rather than a hope: each of the seven
    consumers reaches this from a single un-looped call site in its own
    ``main``. A guard would be a branch nothing can enter.
    """
    code, out = _git("merge-base", base, "HEAD")
    if code == 0:
        resolved = out.strip()
        print(f"::notice::ratchet-scope: base {base} measured at merge-base {resolved}.")
        return resolved
    print(
        f"::warning::ratchet-scope: `git merge-base {base} HEAD` found no shared "
        f"history, so this run measures against the base TIP {base} instead of the "
        f"divergence point. Every commit the base gained since the fork is inside "
        f"the comparison: a line the base REMOVED reads as one this branch added, "
        f"so a violation may be reported against a line the branch never wrote. "
        f"Fetch enough history for a merge-base to make the verdict exact."
    )
    return base


def changed_paths_at(frm: str) -> list[str]:
    """Paths the diff from ``frm`` to the PR head (or working tree) touches, in git's order.

    The explicit-base counterpart of :func:`changed_paths`: the caller names
    the base (CI passes the PR's ``base.sha`` through ``*_BASE_REF``, so a run
    never picks up base moves landing after it started) and applies its own
    scope filter to the returned paths. ``-z`` is what makes the answer
    trustworthy: without it git quotes any path holding an unusual byte, and a
    parser reading quoted output silently drops that file — a gate that skips
    a changed file is worse than no gate. ``--diff-filter=d`` drops deletions:
    a removed file has no lines to judge.

    On a CI ``pull_request`` checkout :func:`_pr_own_head` returns ``HEAD^2``
    (detecting the CI merge-commit shape), so the diff runs ``HEAD^1..HEAD``
    rather than from *frm* to the working tree.  ``HEAD^1`` is the base-branch
    tip; ``HEAD`` is the merge commit; the diff is exactly what the PR
    contributes to the merge, using merged path names that exist in the working
    tree.  That keeps main-branch moves landing after the PR was opened out of
    scope: on a stale PR every test file main touched would otherwise count as a
    PR change (observed: 268 files, 3×).  On that shape *frm* is not used.
    The guard requires ``GITHUB_EVENT_NAME == "pull_request"``, so local runs
    and push events always reach the *frm*-to-working-tree path.

    Note: :func:`added_lines_at` still diffs from *frm* to the working tree on
    every shape.  The two functions therefore describe different bases on a CI
    merge-commit checkout.  Callers that feed ``changed_paths_at``'s output into
    ``added_lines_at`` (the ratchet gates) will see lines from *frm* to the merge
    commit for each returned path, which may include lines main added to a
    file the PR also touched.

    On push events and local non-merge-commit runs the diff target is the
    working tree and *frm* is used normally, which preserves existing behaviour
    including uncommitted local edits.

    A list, not a set, because git emits the names path-sorted and the
    consuming gates' reports inherit that order — a set would make a
    violation listing nondeterministic. A failing git raises
    ``subprocess.CalledProcessError`` so each caller can fail CLOSED with its
    own gate-named message; unlike :func:`changed_paths`, which degrades to
    whole-tree scope, an env-base gate that cannot see its base must refuse to
    pass, not widen.
    """
    if _pr_own_head() == "HEAD^2":
        # CI pull_request merge-commit: use HEAD^1..HEAD to scope to the PR's
        # own contribution.  HEAD^1 is the base-branch tip; diffing to HEAD
        # (the merge commit) gives exactly what the PR adds, using the MERGED
        # path names that match the working tree -- a rename main introduced
        # is reflected here, while a bare diff against HEAD^2 would return the
        # pre-merge path that no longer exists in the checked-out tree.
        out = _git_strict("diff", "--name-only", "-z", "--diff-filter=d", "HEAD^1", "HEAD")
    else:
        # push events / local runs: diff to working tree (captures uncommitted changes).
        out = _git_strict("diff", "--name-only", "-z", "--diff-filter=d", frm)
    return [p for p in out.split("\0") if p]


def added_lines_at(frm: str, path: str, *, anchor_deletions: bool = False) -> set[int]:
    """1-based line numbers the diff from ``frm`` to the working tree adds.

    Base-to-working-tree, so a local run sees edits that are not committed
    yet, which is the only form in which a local run is useful; CI checks out
    a clean tree where that equals base-to-HEAD. ``--text`` forces hunks even
    for a path ``.gitattributes`` marks ``-diff``: git would otherwise report
    only "Binary files differ", leaving nothing to scan and passing the file
    silently. Per PATH rather than whole-diff, matching how the env-base gates
    consume it — see :func:`parse_added_lines` for why single-path diffs need
    no ``+++`` attribution. The path is read literally: as a pathspec,
    ``te[s]t.py`` would also match ``test.py`` and add that file's hunks.
    """
    diff = _git_strict(
        "--literal-pathspecs",
        "diff",
        # A developer's own diff tool prints no hunks, and no line would count as added.
        "--no-ext-diff",
        "--no-textconv",
        "--unified=0",
        "--no-color",
        "--text",
        frm,
        "--",
        path,
    )
    return parse_added_lines(diff, anchor_deletions=anchor_deletions)


# ── change-shaped base resolver (added for test/test_flake_pattern_ratchet.py) ──


def _git_result(*args: str, cwd: Path | None = None) -> tuple[int, str]:
    """Run git under *cwd* (default: the repo root), returning ``(code, stdout)``."""
    proc = _run_git(args, cwd or ROOT)
    return proc.returncode, proc.stdout


def _readable(rev: str, *, cwd: Path | None = None) -> bool:
    return _git_result("cat-file", "-e", f"{rev}^{{commit}}", cwd=cwd)[0] == 0


def _merge_base_with(ref: str, *, cwd: Path | None = None) -> str | None:
    if not _readable(ref, cwd=cwd):
        return None
    code, out = _git_result("merge-base", "HEAD", ref, cwd=cwd)
    return out.strip() if code == 0 and out.strip() else None


def change_merge_base(
    env_name: str = "FLAKE_RATCHET_BASE",
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[str | None, str]:
    """``(the commit this change is measured against, how it was found)``, or ``(None, why not)``.

    Shared base resolver for a change-SHAPED comparison (the fork- and
    merge_group-aware counterpart of :func:`resolve_base`, which answers a
    single-env-ref question). Order:

    * ``env[env_name]`` when set to a resolvable revision (``FLAKE_RATCHET_BASE``
      by default); an unresolvable value returns ``None`` with a reason.
    * On CI, the merge commit's first parent for a pull request
      (``GITHUB_BASE_REF``) or a ``push``/``merge_group`` event
      (``GITHUB_EVENT_NAME``). A shallow clone with no parent object skips here.
      Only a GitHub runner has that merge commit (``GITHUB_ACTIONS``): on a branch
      that merged its base, the first parent is the change's own commit.
    * The NEWER merge-base of ``refs/remotes/upstream/<base>`` and
      ``refs/remotes/origin/<base>``: a fork's ``origin`` is the fork, which can
      lag the canonical base, so choosing by ancestry keeps the comparison
      honest. Where only one of the two resolves, that one wins.
    * The local ``refs/heads/<base>`` branch, as a last resort.

    Each ref is spelled in full, for the reason :func:`_base_branch_refs` gives.

    With none readable (a shallow local clone with no remote), ``None`` is
    returned: a caller falls through to its own "compared nothing" path and
    never judges against a stale stored count.

    *cwd* and *env* exist so a self-test can run inside a scratch repository
    with its own environment; both default to the repository root and
    ``os.environ``.
    """
    environ = os.environ if env is None else env
    override = environ.get(env_name, "").strip()
    if override:
        found = _merge_base_with(override, cwd=cwd)
        if found is None:
            return None, f"{env_name}={override} has no merge-base with HEAD"
        return found, f"the merge-base with {override} ({env_name})"
    pr_base = environ.get("GITHUB_BASE_REF", "").strip()
    event = environ.get("GITHUB_EVENT_NAME", "")
    code, out = _git_result("rev-list", "--parents", "-n", "1", "HEAD", cwd=cwd)
    parents = out.split()[1:] if code == 0 else []
    if parents and _readable(parents[0], cwd=cwd):
        if pr_base and len(parents) >= 2 and environ.get("GITHUB_ACTIONS") == "true":
            return parents[0], "the pull request merge commit's first parent"
        if not pr_base and event in ("push", "merge_group"):
            return parents[0], f"the {event} commit's first parent"
    branch = pr_base or "main"
    candidates: list[tuple[str, str]] = []
    for remote in ("upstream", "origin"):
        remote_ref = f"refs/remotes/{remote}/{branch}"
        found = _merge_base_with(remote_ref, cwd=cwd)
        if found is not None:
            candidates.append((found, remote_ref))
    if candidates:
        best, ref = candidates[0]
        for other, other_ref in candidates[1:]:
            if (
                other != best
                and _git_result("merge-base", "--is-ancestor", best, other, cwd=cwd)[0] == 0
            ):
                best, ref = other, other_ref
        return best, f"the merge-base with {ref}"
    local_ref = f"refs/heads/{branch}"
    local = _merge_base_with(local_ref, cwd=cwd)
    if local is not None:
        return local, f"the merge-base with {local_ref}"
    return None, (
        f"no merge-base with refs/remotes/upstream/{branch}, refs/remotes/origin/{branch}"
        f" or {local_ref} is readable"
    )


def change_files(
    base: str,
    *,
    cwd: Path | None = None,
) -> list[tuple[str | None, str | None]]:
    """``(path at base, path now)`` for each file the working tree changes against *base*.

    The counterpart of :func:`changed_paths_at` for a change-shaped
    comparison: a new file has no base path, a deleted one no current path,
    git's rename detection pairs the two, and a copy (``--find-copies``) is
    reported as a new file. Untracked files are included so a run before a
    commit sees what the commit will hold.
    """
    code, out = _git_result("diff", "--name-status", "-M", "-C", "-z", base, "--", cwd=cwd)
    if code != 0:
        raise RuntimeError(f"git diff against {base} failed")
    fields = out.split("\0")
    pairs: list[tuple[str | None, str | None]] = []
    index = 0
    while index < len(fields) and fields[index]:
        status = fields[index][0]
        if status in "RC":
            src, dst = fields[index + 1], fields[index + 2]
            pairs.append((src, dst) if status == "R" else (None, dst))
            index += 3
            continue
        path = fields[index + 1]
        pairs.append(
            (None, path) if status == "A" else (path, None) if status == "D" else (path, path)
        )
        index += 2
    code, out = _git_result("ls-files", "--others", "--exclude-standard", "-z", cwd=cwd)
    pairs.extend((None, path) for path in out.split("\0") if code == 0 and path)
    return pairs


def show_at(base: str, path: str, *, cwd: Path | None = None) -> str | None:
    """``path``'s text at *base*, or ``None`` if the file was absent there."""
    code, out = _git_result("show", f"{base}:{path}", cwd=cwd)
    return out if code == 0 else None

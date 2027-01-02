#!/usr/bin/env python3
"""AcceptSpec evaluator - the deterministic half of the conductor's patrol.

The conductor NEVER judges whether a work item succeeded; this script does,
and the conductor only reads its verdicts. Script-first: the decision is an
exit code and a JSON document, not a model's impression of a transcript.

Usage:
    python3 accept_eval.py < items.json
    python3 accept_eval.py --help      # this block, on stderr, exit 2

The input arrives on STDIN. Invoked with nothing piped in (a terminal) or with
``-h``/``--help``, this script prints this block and exits 2 instead of
blocking on a read that would look like a hang.

stdin (JSON):
    {"items": [
        {"id": "item-1", "accept": {"kind": "pr_checks", "pr": 123,
                                     "repo": "owner/name"}},
        {"id": "item-2", "accept": {"kind": "pr_merged", "pr": 123,
                                     "repo": "owner/name", "head": "<sha>"}},
        {"id": "item-3", "accept": {"kind": "file", "path": "/abs/path",
                                     "exists": true, "min_bytes": 1}},
        {"id": "item-4", "accept": {"kind": "human_approval"}},
        {"id": "item-5", "accept": {"kind": "edition_check",
                                     "check": "name", "ref": "ID-1"}},
        {"id": "item-6", "accept": {"kind": "git_commit", "repo": "/abs/repo",
                                     "branch": "feat/x", "base": "<sha>"}}
    ]}

Kinds:
    pr_checks       every check on a GitHub pull request is green
                    (``gh pr checks``). A pass names the head commit it
                    judged; a head that moved while the checks were read is
                    pending.
    pr_merged       a GitHub pull request is merged (``gh pr view``; an open
                    one is pending, a closed-unmerged one fails). ``repo`` is
                    required here. A pass names the merged head and merge
                    commit. Optional ``head`` (a hex commit id, such as the
                    one a ``pr_checks`` pass names): a PR merged at another
                    head fails.
    file            a path exists (or, with ``"exists": false``, does not).
                    The evidence names its size and modification time.
                    Optional, only with ``exists`` true: ``min_bytes`` (a
                    regular file at least that large) and ``newer_than`` (an
                    ISO-8601 time with a zone the file was modified after).
                    With explicit ``"exists": true``, ``"verdict_line": true``
                    additionally requires a regular file whose first line is
                    ``verdict: pass``. Evidence is a fixed verdict label.
    human_approval  never machine-evaluated; always ``pending``.
    edition_check   an installed edition answers a named check (below).
    git_commit      a local branch carries at least one commit that its base
                    commit does not (``git rev-list --count``); none yet, or no
                    such branch yet, is pending. ``repo`` must be an absolute
                    path (a relative one is refused), ``branch`` a branch name,
                    ``base`` the commit's hex id. A pass's evidence also lists
                    the files the branch changes (``diff --name-only``) and the
                    untracked paths (``ls-files --others``). Read-only and
                    offline: only ``rev-parse``, ``rev-list``, ``diff`` and
                    ``ls-files``, never ``status``, in an environment that
                    refuses every transport, so a partial clone's missing
                    object is an error, never a fetch.

``edition_check`` asks an installed edition. It runs
``kirocrew acceptance-check --json <check> <ref>``, which the public build
answers with exit 2 for every check, so here it answers ``error`` ("no edition
provides the acceptance check"). An edition that provides the check prints one JSON object
naming the same ``check``, ``ref`` and ``verdict`` as its exit code: 0 pass,
8 pending, 1 fail, 3 needs a person (read as ``refused``), 4 could not answer
(read as ``error``). Exit 2 means only that no edition provides that check.
The check names are the edition's; the core knows none of them. The edition
contract, and how an edition provides the command, is specified in
``docs/system-specs/modules/platform-context.md`` ("Acceptance check command").

stdout (JSON):
    {"results": [{"id": "...", "verdict": "pass|fail|pending|refused|error",
                  "evidence": "..."}]}

Exit code: 0 when evaluation ran (verdicts carry the outcome); 2 on malformed
input. A per-item problem is a verdict, never a crash - one bad spec must not
hide the others' results.

THE SECURITY INVARIANT (deliberate, do not weaken):

    No model-authored argv ever reaches subprocess.

A spec is written by a model, and this script runs as an approved wrapper, so a
spec that could name a command would make this script a general way to run one.
No constraint on ``argv`` fixes that shape. A generic ``cmd`` kind with an
allowlist is defeated by (1) bare interpreters on it, so ``python -c <payload>``
runs anything; (2) a basename-only check, so ``/tmp/git`` executes an arbitrary
binary under an allowlisted name; and (3) plain ``git reset --hard`` -
allowlisted, and destructive. (3) is the one that settles it. Kiro Crew's denied-command floor
inspects the ``execute_bash`` command string, which here reads
``python3 .../accept_eval.py``; the real argv arrives on stdin and is executed
with ``shell=False``, so a denied command never appears in any string the hook
examines. A generic executor behind an approved wrapper therefore REMOVES the
deny floor for whatever it accepts, and the bypass is the wrapper rather than
the list - which is why there is no command list to tighten.

So every argv this script runs is built HERE, from a fixed template, out of
narrowly-typed spec fields. ``_SELF_BUILT_COMMANDS`` is the internal assertion
that this stayed true: it is not a model-facing allowlist, it is a fail-closed
check that a handler did not start passing through something it was given.

HOW TO WIDEN IT (the supported path):

    Add a new ``kind`` whose handler builds its own argv. Never re-introduce a
    kind that takes a command, an argv array, or a shell string from the spec.

A ``pytest`` kind would take test paths and build ``["pytest", *paths]``; an
``npm_script`` kind would take a script name and build ``["npm", "run", name]``.
Each such addition is a deliberate, reviewable decision about one more binary,
and it keeps the invariant above intact by construction. Start narrow and add
kinds as real work items need them.

Other properties:
- No shell. argv arrays only, subprocess.run(shell=False).
- Per-check timeout (TIMEOUT_SECS). A hung check is an "error" verdict.
- Evidence is tail-capped so a chatty check cannot flood the conductor's turn.
- A ``refused`` verdict is one the conductor must surface to the user, never
  retry around.
- ``pr_checks`` that comes back PENDING on a DRAFT pull request is ``refused``,
  not waited on. A draft is the author's own statement that the PR is not ready
  for review, so an unfinished check run on one is a person's turn, not a
  machine's. This deliberately covers a draft whose checks are merely still
  running: the evaluator holds no state across cycles and cannot tell that apart
  from a readiness check gated on the draft flag, which never resolves - and the
  remedy is the same either way, and one the author owes anyway. A draft whose
  checks have RESOLVED is judged on them like any other PR (a green draft
  passes).

Stdlib-only, Python 3.8+.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

#: Binaries this script itself invokes, from argv it builds. NOT a spec-facing
#: allowlist - nothing in a spec can name a command at all. This exists so a
#: handler that ever passes spec input into `_exec` fails closed instead of
#: executing it, which is the regression the `cmd` kind's removal prevents.
#: `gh` serves `pr_checks`, its head and draft probes and `pr_merged`'s `pr view`;
#: `kirocrew` serves `edition_check` and runs exactly one fixed subcommand,
#: `acceptance-check --json <check> <ref>`; `git` serves `git_commit` and runs
#: only `rev-parse --verify`, `rev-list --count`, `diff --name-only` between two
#: commits and `ls-files --others`.
_SELF_BUILT_COMMANDS = {"gh", "kirocrew", "git"}

TIMEOUT_SECS = 300
EVIDENCE_TAIL_CHARS = 500

#: gh pr checks exits 8 when checks are still running (gh >= 2.30).
_GH_PENDING_EXIT = 8

#: The GitHub ``owner/name`` ``pr_merged`` accepts. Applied with ``fullmatch``:
#: a ``$`` anchor also matches before a trailing newline. ASCII classes only,
#: and an owner cannot start with ``-``, so the value can never read as a flag.
_GH_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")

#: ``edition_check``'s two fields, applied with ``fullmatch``: a ``$`` anchor
#: also matches before a trailing newline. ASCII classes only, and both must
#: start with a letter or digit, so neither can ever read as a flag.
_CHECK_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
_CHECK_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

#: ``git_commit``'s ``branch`` and ``base``, applied with ``fullmatch``. A branch
#: starts with a letter or digit and holds no ``..``, so it can never read as a
#: flag or a revision range; ``base`` is a lower-case hex commit id (SHA-1 or
#: SHA-256, abbreviated to no fewer than 7).
_GIT_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
_GIT_BASE = re.compile(r"[0-9a-f]{7,64}")

#: ``file``'s metadata pins. Each tightens a presence check, so none may ride on
#: ``"exists": false``.
_FILE_PINS = ("min_bytes", "newer_than")

#: Return fixed evidence even when the first line contains arbitrary report text.
_REPORT_VERDICTS = {
    b"verdict: pass": ("pass", "verdict: pass"),
    b"verdict: fail": ("fail", "verdict: fail"),
    b"verdict: not needed": ("fail", "verdict: not needed"),
}
_NO_VERDICT_LINE = ("fail", "no verdict line")
#: Include room for CRLF and reject a truncated line that starts with a verdict.
_REPORT_LINE_LIMIT = max(map(len, _REPORT_VERDICTS)) + len(b"\r\n")


def _git_env():
    """The environment every ``git`` call runs in: offline, whatever the repo says.

    The repository is one an agent wrote, and this evaluator runs on the trusted
    side, so its own ``.git/config`` must not choose a program to run. A partial
    clone fetches a missing object on demand from inside a plain read
    (``rev-parse``, ``rev-list``), through the repo's ``remote.<name>.uploadpack``
    or a ``<helper>::`` transport. ``GIT_NO_LAZY_FETCH`` stops that on git 2.45+;
    an empty ``GIT_ALLOW_PROTOCOL`` refuses every transport on any git, so a
    missing object is an ``error`` instead. Inherited ``GIT_*`` variables go
    first, so none can point git at another repository or config.
    """
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(
        {
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_ALLOW_PROTOCOL": "",
            "GIT_PROXY_COMMAND": "",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.fsmonitor",
            "GIT_CONFIG_VALUE_0": "false",
        }
    )
    return env


#: ``kirocrew acceptance-check`` exit codes and the report verdict each must
#: carry. The report has to agree with the exit code before either is
#: believed: a crash also exits 1, and a crash is not a failed check. Exit 4 is
#: the edition's own "this check exists but could not answer" (a ref the check
#: does not accept, or its system unreachable); it reads as ``error``, with the
#: edition's summary as the evidence.
_EDITION_EXIT_VERDICTS = {0: "pass", 1: "fail", 3: "needs_person", 4: "error", 8: "pending"}

#: Exit 2 has one meaning: no installed edition provides the check. The
#: evaluator validated both fields and always passes both, so it is a check name
#: no installed edition knows (the public ``kirocrew`` knows none), or a
#: ``kirocrew`` too old to have ``acceptance-check``, whose argparse exits 2. A
#: check that exists but rejects a ref answers exit 4 instead.
_EDITION_USAGE_EXIT = 2


def _tail(text: str) -> str:
    text = (text or "").strip()
    return text[-EVIDENCE_TAIL_CHARS:] if len(text) > EVIDENCE_TAIL_CHARS else text


def _run_bounded(args, **kwargs):
    """``subprocess.run``, except that on Windows a timeout also ends the child's tree.

    CPython's Windows timeout kills only the direct child and then waits, with no
    bound, for every holder of the output pipes, so a launcher's descendant (Git
    for Windows' ``cmd\\git.exe``, a ``.cmd`` shim's child) holds the call past
    ``TIMEOUT_SECS``. ``platform_compat.run_killing_tree_on_timeout`` ends the
    tree and re-raises the same ``TimeoutExpired``. Run as a bare file with no
    ``kiro_crew`` importable, this is plain ``subprocess.run``, so the script
    stays stdlib-only.
    """
    try:
        # Imported here, not at the top: a standalone run has no kiro_crew.
        from kiro_crew import platform_compat

        run = getattr(platform_compat, "run_killing_tree_on_timeout", subprocess.run)
    except ImportError:
        run = subprocess.run
    return run(args, **kwargs)  # noqa: S603 - argv array, no shell, script-built


def _exec(argv, cwd=None):
    """Run one SCRIPT-BUILT argv without a shell; return ``(problem, proc)``.

    Exactly one half is not ``None``. ``problem`` is a ready
    ``(verdict, evidence)`` pair for the cases where no process ran at all.

    Every caller must pass an argv it constructed itself. The guard below is an
    internal invariant, not a spec gate: reaching it with something outside
    ``_SELF_BUILT_COMMANDS`` means a handler leaked spec input into an exec path,
    so it refuses rather than runs. It lives HERE, in the one exec seam, which
    is why adding a second invocation did not add a second way past it.
    """
    raw = str(argv[0])
    if raw not in _SELF_BUILT_COMMANDS:
        return (
            (
                "refused",
                f"evaluator bug: {raw!r} is not a command this script builds; "
                "no spec field may name a command",
            ),
            None,
        )
    try:
        proc = _run_bounded(
            [str(a) for a in argv],
            cwd=cwd or None,
            env=_git_env() if raw == "git" else None,
            capture_output=True,
            text=True,
            # Pin the decode instead of inheriting the locale: on Windows the
            # default is the ANSI code page, which mangles a check's UTF-8
            # output, and `errors="replace"` keeps genuinely undecodable bytes
            # from raising - a check's OUTPUT must never turn its verdict into a
            # crash, since the evidence is only ever read by a human.
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT_SECS,
        )
    except subprocess.TimeoutExpired:
        return (("error", f"timed out after {TIMEOUT_SECS}s"), None)
    except FileNotFoundError:
        return (("error", f"{raw!r} not found on PATH"), None)
    except OSError as exc:
        return (("error", f"could not run: {exc}"), None)
    return (None, proc)


def _run(argv, cwd=None):
    """Run one SCRIPT-BUILT check and map its exit into a verdict."""
    raw = str(argv[0])
    problem, proc = _exec(argv, cwd)
    if proc is None:
        return problem or ("error", "could not run")
    output = _tail(proc.stdout + "\n" + proc.stderr)
    if proc.returncode == 0:
        return ("pass", output or "exit 0")
    if raw == "gh" and proc.returncode == _GH_PENDING_EXIT:
        return ("pending", output or "checks still running")
    # gh exits 1 both for a failing check (the table is on stdout) and for any
    # error (no such PR, no checks reported; stderr only), and 2 or 4 for a
    # cancel or a missing login. Only the table is a verdict on the work.
    if raw == "gh" and not (proc.returncode == 1 and proc.stdout.strip()):
        return ("error", f"gh could not read the checks: exit {proc.returncode}: {output}")
    return ("fail", f"exit {proc.returncode}: {output}")


def _pr_is_draft(pr, repo=None):
    """Is this pull request still a draft? ``True`` only on an unambiguous yes.

    Asked ONLY to explain a check run that came back pending - see the
    ``pr_checks`` handler for why the order matters.

    The probe is deliberately one-sided. Anything other than a clean ``true`` -
    gh absent, no such PR, an auth failure, a forge without the field - returns
    ``False``, and the pending verdict then stands exactly as it did before, so
    a probe that cannot answer never invents a refusal.
    """
    argv = ["gh", "pr", "view", str(pr)]
    if repo:
        argv += ["--repo", str(repo)]
    argv += ["--json", "isDraft", "-q", ".isDraft"]
    problem, proc = _exec(argv)
    if problem is not None or proc is None or proc.returncode != 0:
        return False
    return proc.stdout.strip().lower() == "true"


def _pr_head(pr, repo=None):
    """The pull request's head commit id, or ``None`` when ``gh`` cannot say.

    Read before and after ``gh pr checks`` so a pass can name the one head it
    judged. Like the draft probe it is one-sided: a probe that cannot answer
    leaves the check's verdict standing and the evidence says the head is unknown.
    """
    argv = ["gh", "pr", "view", str(pr)]
    if repo:
        argv += ["--repo", str(repo)]
    argv += ["--json", "headRefOid", "-q", ".headRefOid"]
    problem, proc = _exec(argv)
    if problem is not None or proc is None or proc.returncode != 0:
        return None
    head = proc.stdout.strip().lower()
    return head if _GIT_BASE.fullmatch(head) else None


def _pr_merged(accept):
    """Has this GitHub pull request merged? ``MERGED`` passes.

    ``OPEN`` is ``pending``, because it can still merge; ``CLOSED`` fails,
    because a closed pull request that did not merge carries no merged code. A
    ``gh`` that cannot answer (no such PR, no auth) is an ``error``, never a
    ``fail``: it says nothing about the work.

    ``repo`` is required, unlike ``pr_checks``: without it ``gh`` resolves the
    number against whatever checkout the evaluator runs in.

    The evidence names the PR's final head and its merge commit, so a pass says
    which code merged. With ``head`` set, ``MERGED`` passes only when the final head
    is that commit: a push after the check that ``head`` came from merged code no
    check judged, so it fails. A squash or rebase merge writes a new commit, which
    is why the PR's own head, not the merge commit's ancestry, is compared.
    """
    pr = accept.get("pr")
    # bool is an int subclass; a non-positive number would reach gh as a flag.
    if not isinstance(pr, int) or isinstance(pr, bool) or pr < 1:
        return ("error", "pr_merged spec needs a positive integer pr")
    repo = accept.get("repo")
    if not isinstance(repo, str) or not _GH_REPO.fullmatch(repo):
        return ("error", "pr_merged spec needs a repo of the form owner/name")
    want = accept.get("head")
    if want is not None and (not isinstance(want, str) or not _GIT_BASE.fullmatch(want)):
        return ("error", "pr_merged head must be a lower-case hex commit id, 7-64 chars")
    argv = ["gh", "pr", "view", str(pr), "--repo", repo, "--json", "state,headRefOid,mergeCommit"]
    problem, proc = _exec(argv)
    if proc is None:
        return problem or ("error", "could not run")
    output = _tail(proc.stdout + "\n" + proc.stderr)
    if proc.returncode != 0:
        return ("error", f"could not read PR #{pr} in {repo}: exit {proc.returncode}: {output}")
    try:
        view = json.loads(proc.stdout)
    except (ValueError, RecursionError):
        view = None
    if not isinstance(view, dict):
        return ("error", f"PR #{pr} in {repo} reported an unreadable view: {output}")
    state = str(view.get("state") or "").upper()
    head = str(view.get("headRefOid") or "").lower()
    merge = view.get("mergeCommit")
    merge = str(merge.get("oid") or "") if isinstance(merge, dict) else ""
    if want is not None and not head and state in ("MERGED", "OPEN"):
        return ("error", f"PR #{pr} in {repo} reported no head commit to compare with {want}")
    if state == "MERGED":
        if want is not None and not head.startswith(want):
            return (
                "fail",
                f"PR #{pr} in {repo} merged at head {head}, not the checked head {want}: "
                "commits landed after that check",
            )
        return ("pass", f"PR #{pr} in {repo} is merged; head {head}, merge commit {merge}")
    if state == "OPEN":
        moved = ""
        if want is not None and not head.startswith(want):
            moved = f"; its head is now {head}, not {want}, so merging it there fails"
        return ("pending", f"PR #{pr} in {repo} is open and not merged yet{moved}")
    if state == "CLOSED":
        return ("fail", f"PR #{pr} in {repo} was closed without merging")
    return ("error", f"PR #{pr} in {repo} reported an unknown state: {output}")


def _kirocrew_on_path():
    """Name the ``kirocrew`` this evaluator runs, for evidence only.

    The argv stays the bare name, resolved from ``PATH`` by the operating
    system, so this never picks the binary; it only says which one ``PATH``
    holds. That one need not be the install the gateway runs from (a shim
    beside a virtual environment, say), and an answer of ``error`` is easier
    to act on when it names it.
    """
    found = shutil.which("kirocrew")
    return f"kirocrew on PATH is {found}" if found else "no kirocrew on PATH"


def _edition_report(stdout):
    """The one JSON object ``kirocrew acceptance-check --json`` prints, or ``None``."""
    try:
        report = json.loads(stdout or "")
    except (ValueError, RecursionError):
        return None
    return report if isinstance(report, dict) else None


def _edition_check(accept):
    """Has an edition's own check on this reference passed?

    The edition does the reading and judging; this handler validates the two
    fields, builds the one fixed argv, and maps the answer. The exit code and the
    report's ``verdict`` must agree, and the report must name the check and the
    reference that were asked about, before either is believed. Anything else is
    an ``error``: an unexpected exit is a broken environment, not a verdict on the
    work, so it must never read as ``fail`` - or, worse, as ``pass``.

    ``needs_person`` (exit 3) becomes ``refused``: the check says waiting cannot
    change its answer and a person decides, and the conductor surfaces a
    ``refused`` verdict to the user rather than polling it. ``error`` (exit 4)
    stays ``error``, carrying the edition's own reason: the check exists but
    could not answer, which is never a verdict on the work.
    """
    check = accept.get("check")
    if not isinstance(check, str) or not _CHECK_NAME.fullmatch(check):
        return (
            "error",
            "edition_check spec needs a check name: a lower-case letter, then up to 31 "
            "lower-case letters, digits or hyphens",
        )
    ref = accept.get("ref")
    if not isinstance(ref, str) or not _CHECK_REF.fullmatch(ref):
        return (
            "error",
            "edition_check spec needs a ref: a letter or digit, then up to 127 letters, "
            "digits, dots, underscores or hyphens",
        )
    problem, proc = _exec(["kirocrew", "acceptance-check", "--json", check, ref])
    if proc is None:
        return problem or ("error", "could not run")
    output = _tail(proc.stdout + "\n" + proc.stderr)
    if proc.returncode == _EDITION_USAGE_EXIT:
        return (
            "error",
            f"no installed edition provides the acceptance check {check!r}: "
            f"kirocrew acceptance-check exited 2 ({output or 'no output'}); "
            f"{_kirocrew_on_path()}",
        )
    expected = _EDITION_EXIT_VERDICTS.get(proc.returncode)
    report = _edition_report(proc.stdout)
    if (
        expected is None
        or report is None
        or report.get("verdict") != expected
        or report.get("check") != check
        or report.get("ref") != ref
    ):
        return (
            "error",
            f"kirocrew acceptance-check exit {proc.returncode} came without a matching "
            f"report for {check} {ref}: {output}; {_kirocrew_on_path()}",
        )
    summary = _tail(str(report.get("summary") or "")) or f"{check} {ref}: {expected}"
    if expected == "error":
        return ("error", f"{summary} -- the edition's check could not answer")
    if expected == "needs_person":
        return ("refused", f"{summary} -- waiting will not change this; a person decides")
    return (expected, summary)


def _git_commit(accept):
    """Does a local branch carry a commit its base does not?

    For work that ends in a local commit rather than a pull request. Passes when
    ``git rev-list --count refs/heads/<branch> --not <base>`` is at least 1, and
    the pass names what the commit holds (``_commit_contents``); a
    branch that does not exist yet, or holds nothing past its base, is
    ``pending``. A base that is not a commit in the repository, or a path that is
    not a repository, is ``error``: neither says anything about the work.

    ``repo`` must be absolute: a relative one would resolve against whatever
    directory the evaluator runs in, so it is ``refused`` rather than guessed.
    Every argv is built here; ``branch`` is read only as ``refs/heads/<branch>``,
    so it cannot name a tag, a remote ref or a revision expression.
    """
    repo = accept.get("repo")
    if not isinstance(repo, str) or not repo or "\x00" in repo:
        return ("error", "git_commit spec needs a repo path")
    if not os.path.isabs(repo):
        return (
            "refused",
            f"git_commit repo {repo!r} is not an absolute path; the evaluator will not "
            "guess which checkout a relative path means -- name the repository's "
            "absolute path",
        )
    branch = accept.get("branch")
    if not isinstance(branch, str) or not _GIT_BRANCH.fullmatch(branch) or ".." in branch:
        return (
            "error",
            "git_commit spec needs a branch: a letter or digit, then up to 199 letters, "
            "digits, dots, slashes, underscores or hyphens, with no '..'",
        )
    base = accept.get("base")
    if not isinstance(base, str) or not _GIT_BASE.fullmatch(base):
        return ("error", "git_commit spec needs a base: a lower-case hex commit id, 7-64 chars")
    ref = f"refs/heads/{branch}"

    problem, proc = _exec(
        ["git", "-C", repo, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"]
    )
    if proc is None:
        return problem or ("error", "could not run")
    if proc.returncode != 0:
        output = _tail(proc.stdout + "\n" + proc.stderr)
        return ("error", f"base {base} is not a commit in {repo}: exit {proc.returncode}: {output}")

    problem, proc = _exec(["git", "-C", repo, "rev-parse", "--verify", "--quiet", ref])
    if proc is None:
        return problem or ("error", "could not run")
    if proc.returncode == 1:
        return ("pending", f"branch {branch} does not exist in {repo} yet")
    if proc.returncode != 0:
        output = _tail(proc.stdout + "\n" + proc.stderr)
        return (
            "error",
            f"could not read branch {branch} in {repo}: exit {proc.returncode}: {output}",
        )
    head = proc.stdout.strip()

    problem, proc = _exec(["git", "-C", repo, "rev-list", "--count", ref, "--not", base])
    if proc is None:
        return problem or ("error", "could not run")
    output = _tail(proc.stdout + "\n" + proc.stderr)
    if proc.returncode != 0:
        return (
            "error",
            f"could not count commits on {branch} in {repo}: exit {proc.returncode}: {output}",
        )
    try:
        count = int(proc.stdout.strip())
    except ValueError:
        return ("error", f"git rev-list gave no count for {branch} in {repo}: {output}")
    if count > 0:
        found = f"{branch} in {repo} has {count} commit(s) past {base}; head {head}"
        return ("pass", _commit_contents(found, repo, base, ref))
    return ("pending", f"{branch} in {repo} has no commit past {base} yet")


def _name_list(label, names, room):
    """``label (N): a, b, +K more``, as many names as fit in ``room`` characters."""
    if not names:
        return f"{label}: none"
    head = f"{label} ({len(names)})"
    shown: list = []
    for name in names:
        rest = len(names) - len(shown) - 1
        line = head + ": " + ", ".join([*shown, name]) + (f", +{rest} more" if rest else "")
        if len(line) > room:
            break
        shown.append(name)
    if not shown:
        return head
    rest = len(names) - len(shown)
    return head + ": " + ", ".join(shown) + (f", +{rest} more" if rest else "")


def _commit_contents(found, repo, base, ref):
    """``found`` plus the files the branch changes and the untracked paths beside it.

    Evidence only: the verdict is already ``pass``, and neither read can change it.
    Both reads list names and never read file content through the repo's config:
    ``diff --name-only <base>...<ref>`` (from the merge base, so a branch rebased
    onto a newer base lists only its own files) compares two commits and
    touches no working tree, so no clean
    filter runs (``--no-ext-diff --no-textconv`` rule out the other drivers), and
    ``ls-files --others`` only lists paths. ``git status`` is never run: it
    refreshes the index, which runs the repo's clean filters on the trusted side.
    """
    room = (EVIDENCE_TAIL_CHARS - len(found) - 4) // 2
    parts = [found]
    for label, argv in (
        (
            "files",
            [
                "git",
                "-C",
                repo,
                "diff",
                "--name-only",
                "--no-renames",
                "--no-ext-diff",
                "--no-textconv",
                f"{base}...{ref}",
                "--",
            ],
        ),
        (
            "untracked",
            ["git", "-C", repo, "ls-files", "--others", "--exclude-standard", "--directory"],
        ),
    ):
        _problem, proc = _exec(argv)
        if proc is None or proc.returncode != 0:
            parts.append(f"{label}: unknown")
        else:
            parts.append(_name_list(label, proc.stdout.splitlines(), room))
    evidence = "; ".join(parts)
    # A long repo path and branch leave no room for even the counts: keep the
    # commit line alone rather than run past the cap.
    return evidence if len(evidence) <= EVIDENCE_TAIL_CHARS else found


def _parse_instant(value):
    """An ISO-8601 time that carries a zone, or ``None``.

    A trailing ``Z`` is read as UTC, which ``fromisoformat`` accepts only from
    Python 3.11. A time with no zone is refused rather than read as local time,
    which would move with the evaluator's host.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text[-1:] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.utcoffset() is not None else None


def _file_report(path: str, min_bytes: int | None, since: datetime | None) -> tuple[str, str]:
    """Judge one open regular file so a path swap cannot lend another file's verdict.

    A nonblocking open lets the regular-file check reject a FIFO without waiting
    for a writer. An unbuffered read keeps even read-ahead out of the report body.
    """
    try:
        try:
            from kiro_crew import platform_compat
        except ImportError:
            # The standalone script can use the POSIX flags directly. Windows
            # needs platform_compat's reparse-point open to keep the same guarantee.
            if not (hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_NONBLOCK")):
                return _NO_VERDICT_LINE
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        else:
            fd = platform_compat.open_file_no_reparse(path, nonblocking=True, links_only=True)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return _NO_VERDICT_LINE
            if min_bytes is not None and info.st_size < min_bytes:
                return _NO_VERDICT_LINE
            if since is not None and datetime.fromtimestamp(info.st_mtime, timezone.utc) <= since:
                return _NO_VERDICT_LINE
            with os.fdopen(fd, "rb", buffering=0, closefd=False) as report:
                line = report.readline(_REPORT_LINE_LIMIT)
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return _NO_VERDICT_LINE

    if line.endswith(b"\r\n"):
        line = line[:-2]
    elif line.endswith(b"\n"):
        line = line[:-1]
    return _REPORT_VERDICTS.get(line, _NO_VERDICT_LINE)


def _file(accept):
    """Does a path exist (or not), and, when pinned, is it the file the work made?

    Presence alone passes an empty stub or a file left from an earlier round, so
    the metadata pins hold the file to a floor (``min_bytes``) or a time
    (``newer_than``). ``verdict_line`` checks a report that could exist even if
    its check failed. A pin on a path that must be gone has nothing to judge.

    The ``accept_eval`` tool screens and resolves a path before this runs.
    Metadata uses ``lstat`` and report opens refuse a link at the final name,
    so a link swapped in after screening cannot supply the target's evidence.
    """
    path = accept.get("path")
    if not isinstance(path, str) or not path:
        return ("error", "file spec needs a path")
    # bool() would coerce, and a truthy `{"exists": "false"}` must not
    # invert an absence check into a presence check; reject non-booleans
    # (including 1/0 — the pr guard already refuses bool as an int).
    exists = accept.get("exists", True)
    if not isinstance(exists, bool):
        return ("error", "file spec needs a boolean exists")
    verdict_line = "verdict_line" in accept
    if verdict_line and (accept["verdict_line"] is not True or accept.get("exists") is not True):
        return ("error", "file verdict_line must be true and requires exists: true")
    pins = [name for name in _FILE_PINS if accept.get(name) is not None]
    if pins and not exists:
        return (
            "error",
            "file min_bytes and newer_than apply only to a path that must exist",
        )
    min_bytes = accept.get("min_bytes")
    if min_bytes is not None and (
        not isinstance(min_bytes, int) or isinstance(min_bytes, bool) or min_bytes < 0
    ):
        return ("error", "file min_bytes must be a non-negative integer")
    newer_than = accept.get("newer_than")
    since = _parse_instant(newer_than) if newer_than is not None else None
    if newer_than is not None and since is None:
        return ("error", "file newer_than must be an ISO-8601 time with a zone")
    if verdict_line:
        return _file_report(path, min_bytes, since)

    target = Path(path)
    have = target.exists()
    if not have:
        return ("pass" if not exists else "fail", f"{path} does not exist")
    if not exists:
        return ("fail", f"{path} exists")
    try:
        info = os.lstat(path)
    except OSError as exc:
        return ("error", f"{path} exists but could not be read: {exc}")
    if stat.S_ISLNK(info.st_mode):
        seen = f"{path} exists (a symbolic link)"
        if pins:
            return ("fail", f"{seen}; min_bytes and newer_than judge the file itself, not a link")
        return ("pass", seen)
    modified = datetime.fromtimestamp(info.st_mtime, timezone.utc)
    regular = stat.S_ISREG(info.st_mode)
    seen = f"{info.st_size} bytes" if regular else "not a regular file"
    seen = f"{path} exists ({seen}, modified {modified.isoformat(timespec='seconds')})"
    if not regular and min_bytes is not None:
        return ("fail", f"{seen}; min_bytes needs a regular file")
    if min_bytes is not None and info.st_size < min_bytes:
        return ("fail", f"{seen}; under min_bytes {min_bytes}")
    if since is not None and modified <= since:
        return ("fail", f"{seen}; not modified after {newer_than}")
    return ("pass", seen)


def _evaluate(item):
    accept = item.get("accept") or {}
    kind = accept.get("kind")
    if kind == "pr_checks":
        pr = accept.get("pr")
        # bool is an int subclass, and `{"pr": true}` must not become `gh pr
        # checks True`; reject it with the same message as any other non-int.
        if not isinstance(pr, int) or isinstance(pr, bool):
            return ("error", "pr_checks spec needs an integer pr")
        repo = accept.get("repo")
        argv = ["gh", "pr", "checks", str(pr)]
        if repo:
            argv += ["--repo", str(repo)]
        before = _pr_head(pr, repo)
        verdict, evidence = _run(argv)
        if verdict == "pass":
            # ``gh pr checks`` judges whatever head the PR has when it runs and
            # does not say which, so the head is read on both sides of it: only
            # an unchanged one is the head this pass is about.
            after = _pr_head(pr, repo)
            if before and after and before != after:
                return (
                    "pending",
                    f"PR #{pr}'s head moved from {before} to {after} while its checks "
                    "were read; evaluate it again",
                )
            if before and before == after:
                return ("pass", f"head {before}: {evidence}")
            return ("pass", f"head unknown (gh could not read it): {evidence}")
        # The draft probe runs only behind a pending verdict. A draft's checks
        # can still pass in repos with no check gated on the draft flag, so the
        # probe must not pre-empt `gh pr checks`, and skipping it on pass/fail
        # costs nothing.
        #
        # A pending draft is refused ON PURPOSE even when its checks are merely
        # still running: a stateless evaluator cannot tell that apart from a
        # draft-gated check that never resolves. Marking it ready is a bounded
        # step the author owes anyway; waiting can poll for an hour on a
        # condition no cycle could change.
        if verdict == "pending" and _pr_is_draft(pr, repo):
            return (
                "refused",
                f"PR #{pr} is a draft and its checks have not finished; a draft "
                "is not a review-ready PR, and where readiness is gated on the "
                "draft flag no further polling resolves it -- mark it ready for "
                "review or change the acceptance kind",
            )
        return (verdict, evidence)
    if kind == "pr_merged":
        return _pr_merged(accept)
    if kind == "edition_check":
        return _edition_check(accept)
    if kind == "git_commit":
        return _git_commit(accept)
    if kind == "file":
        return _file(accept)
    if kind == "human_approval":
        # Never machine-evaluated; the conductor asks the person.
        return ("pending", "awaiting human approval - not machine-checkable")
    if kind == "cmd":
        # Named explicitly so the removal reads as a decision rather than a gap:
        # a conductor carrying an older skill gets a message that tells it what
        # to do instead, not a bare "unknown kind".
        return (
            "refused",
            "the 'cmd' kind was removed: a spec may not name a command to run. "
            "Use 'pr_checks' for CI-backed acceptance (it covers 'the tests "
            "pass', since CI runs them), or ask for a new purpose-built kind",
        )
    return ("error", f"unknown accept kind {kind!r}")


def _usage_text() -> str:
    """The Usage..exit-code part of the module docstring, verbatim.

    Sliced out of ``__doc__`` instead of duplicated, so help a caller reads can
    never drift from the contract documented above it. ``python -OO`` strips
    docstrings, hence the one-line fallback.
    """
    doc = __doc__ or ""
    start = doc.find("Usage:")
    end = doc.find("THE SECURITY INVARIANT")
    if start < 0 or end <= start:
        return "Usage: python3 accept_eval.py < items.json"
    return doc[start:end].rstrip()


def _stdin_is_a_tty() -> bool:
    """Is stdin a terminal? A closed or detached stdin counts as not one."""
    try:
        return bool(sys.stdin is not None and sys.stdin.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def main() -> int:
    args = sys.argv[1:]
    if "-h" in args or "--help" in args or _stdin_is_a_tty():
        # Run with nothing piped in, the json.load below blocks on a read that
        # never completes: from a caller's side that is a tool timeout, an
        # approval spent, and no output - not "you forgot the input". Say what
        # the input is and stop. Exit 2 is the code malformed input already
        # uses, so nothing that pipes real input sees a new outcome.
        print(_usage_text(), file=sys.stderr)
        return 2
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = None
    document, code = evaluate_document(payload)
    print(json.dumps(document, indent=2) if code == 0 else json.dumps(document))
    return code


def evaluate_document(payload) -> tuple:
    """Evaluate one parsed ``{"items": [...]}`` document; return ``(document, exit code)``.

    The whole contract behind stdin, so the ``kirocrew-work`` ``accept_eval`` tool
    imports this rather than a copy of it: same kinds, same refusals, same output.
    """
    try:
        items = payload["items"]
        assert isinstance(items, list)
    except Exception:
        return {"error": 'stdin must be JSON: {"items": [...]}'}, 2
    results = []
    for position, item in enumerate(items):
        # ID extraction happens INSIDE the guard. A non-object entry
        # (``{"items": [1, {"id": "valid"}]}``) raises on ``.get`` before the
        # handler runs, and an uncaught raise here would abort the whole
        # evaluation and hide every sibling verdict - the exact failure the
        # per-item try exists to prevent. The positional fallback keeps a
        # malformed entry identifiable in the output.
        item_id = f"#{position}"
        try:
            if not isinstance(item, dict):
                raise TypeError(f"item must be a JSON object, got {type(item).__name__}")
            item_id = str(item.get("id", item_id))
            verdict, evidence = _evaluate(item)
        except Exception as exc:  # one bad spec must not hide the rest
            verdict, evidence = "error", f"evaluator bug on this item: {exc}"
        results.append({"id": item_id, "verdict": verdict, "evidence": evidence})
    return {"results": results}, 0


if __name__ == "__main__":
    raise SystemExit(main())

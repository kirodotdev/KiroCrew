"""Which head ``green_age.py --pr N`` measures.

The verdict is about one commit: its merge base with ``origin/main`` is the base the
PR's green was measured on, and its tree says what the PR's files hold. With ``--pr``
that commit is the checkout's HEAD only while HEAD is PR N's published head or the
loop's clean re-check of it, kept local
(``docs/request-for-change/rfc-green-age-local-recheck.md`` section 5). A checkout of
anything else (main's tip, another branch, a stale copy of the PR) is measured at PR
N's published head. The PR's file list is paired with that head only when the PR
still has the head after the list is read, and a head that cannot be found, or that
moved, gives no verdict at all.

The repositories and helpers are ``test_prepare_pr_green_age``'s: real git on disk,
with only the host's answers about the PR, its file list and its head, stubbed at the
script's runner.
"""

from __future__ import annotations

import re
import subprocess
from types import ModuleType

import pytest
import test_prepare_pr_green_age as green_age_tests
from test_prepare_pr_green_age import Pair, _commit, _git, _git_runs_in, _run_main, _seed, _write

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# The fixtures, bound for this module.
mod = green_age_tests.mod
pair = green_age_tests.pair
repo_templates = green_age_tests.repo_templates

_STORE = "src/kiro_crew/ledger/store.py"
_STORE_LINES = "".join(f"LINE_{n} = {n}\n" for n in range(20))
_KINDS = {"src/kiro_crew/ledger/kinds.py": "KINDS = ('a',)\n"}


def _git_version() -> tuple[int, int]:
    out = subprocess.run(
        ["git", "--version"], capture_output=True, check=True, timeout=FALLBACK_TIMEOUT_SECS
    ).stdout.decode()
    m = re.search(r"(\d+)\.(\d+)", out)
    assert m, out
    return int(m.group(1)), int(m.group(2))


needs_merge_tree_write_tree = pytest.mark.skipif(
    _git_version() < (2, 38),
    reason="git < 2.38 has no merge-tree --write-tree, so a clean re-check reads as the PR head",
)


def _pr_on_host(
    mod: ModuleType, monkeypatch, *, files: list[str], head: str | list[str]
) -> list[list[str]]:
    """Answer the script's reads of PR #42 on the host, its file list and its published
    head, and pass every other command to the real runner. ``head`` is one answer, or
    the answers in order with the last one repeated. Returns every command, in order."""
    real_run = mod.run
    heads = [head] if isinstance(head, str) else list(head)
    calls: list[list[str]] = []

    def fake_run(args):
        calls.append(list(args))
        if args[:1] != ["gh"]:
            return real_run(args)
        if "repos/{owner}/{repo}/pulls/42/files" in args:
            return 0, "\n".join(files) + "\n", ""
        if "repos/{owner}/{repo}/pulls/42" in args:
            return 0, (heads.pop(0) if len(heads) > 1 else heads[0]) + "\n", ""
        return 1, "", "unexpected host call"

    monkeypatch.setattr(mod, "run", fake_run)
    return calls


def _clean_local_re_check(pair: Pair, moved: str, text: str) -> str:
    """The loop's green exit-30 re-check, kept local: the PR's head, then main moves
    ``moved``, then the PR branch is rebased onto it. Returns the PR's published head."""
    _seed(pair, {_STORE: _STORE_LINES})
    pr_head = pair.branch_changes({_STORE: _STORE_LINES.replace("LINE_0 = 0", "LINE_0 = 1")})
    pair.base_gains({moved: text})
    _git(pair.work, "fetch", "-q", "origin")
    _git(pair.work, "rebase", "-q", "refs/remotes/origin/main")
    return pr_head


@pytest.mark.parametrize("checkout", ["main", "another-branch"])
def test_pr_mode_measures_the_prs_head_from_a_checkout_that_is_not_the_pr(
    mod, monkeypatch, pair, capsys, checkout
) -> None:
    """Run from a checkout of main's tip, or of another branch that edits the PR's
    file, the checkout's own merge base is main's tip, so a PR whose base moved
    beside its file would read FRESH."""
    seed = _git(pair.work, "rev-parse", "HEAD")
    pr_head = pair.branch_changes({_STORE: "VALUE = 2\n"})
    pair.base_gains(_KINDS)
    _git(pair.work, "switch", "-q", "main")
    _git(pair.work, "pull", "-q", "--ff-only")
    if checkout == "another-branch":
        _git(pair.work, "switch", "-q", "-c", "other")
        _write(pair.work, _STORE, "VALUE = 9\n")
        _commit(pair.work, "another branch edits the same file")
    _pr_on_host(mod, monkeypatch, files=[_STORE], head=pr_head)

    code = _run_main(mod, monkeypatch, pair, "--pr", "42")
    payload = mod.summarize(pr="42")

    assert code == mod.EXIT_STALE
    assert payload["ci_base"] == seed
    assert [(o["moved"], o["class"]) for o in payload["overlap"]] == [
        ("src/kiro_crew/ledger/kinds.py", "same-dir")
    ]


@needs_merge_tree_write_tree
@pytest.mark.parametrize(
    ("moved", "text"),
    [
        ("src/kiro_crew/ledger/kinds.py", "KINDS = ('a',)\n"),
        (_STORE, _STORE_LINES.replace("LINE_19 = 19", "LINE_19 = 0")),
    ],
    ids=["main-moved-a-sibling", "main-moved-another-line-of-the-same-file"],
)
def test_pr_mode_reads_the_loops_clean_local_re_check_as_fresh(
    mod, monkeypatch, pair, capsys, moved, text
) -> None:
    """A green exit-30 re-check moves the loop's branch to the rebase and keeps it
    local, so the next reading measures that local head and the loop does not repeat
    the work (rfc-green-age-local-recheck.md section 5). Its tree is the PR's change
    replayed onto a newer base."""
    pr_head = _clean_local_re_check(pair, moved, text)
    _pr_on_host(mod, monkeypatch, files=[_STORE], head=pr_head)

    code = _run_main(mod, monkeypatch, pair, "--pr", "42")

    assert code == mod.EXIT_FRESH
    assert _git(pair.work, "rev-parse", "HEAD") != pr_head


def test_pr_mode_measures_the_published_head_over_an_older_revision_of_the_pr(
    mod, monkeypatch, pair, capsys
) -> None:
    """A checkout left on an earlier revision of the PR, which its author has added a
    commit to since, reads the PR's files as that revision has them. The new commit
    makes a workflow call a file main changed; the old revision does not make it."""
    callee = ".github/workflows/platform-tests.yml"
    caller = ".github/workflows/macos-on-demand.yml"
    _seed(pair, {callee: "on: workflow_call\n", caller: "name: macos\n"})
    pair.branch_changes({caller: "name: macos on demand\n"})
    _git(pair.work, "switch", "-q", "-c", "authors-copy")
    _write(pair.work, caller, f"jobs:\n  tests:\n    uses: ./{callee}\n")
    pr_head = _commit(pair.work, "the author's next commit calls the workflow")
    _git(pair.work, "switch", "-q", "feature")
    pair.base_gains({callee: "on: workflow_call\njobs: {}\n"})
    _pr_on_host(mod, monkeypatch, files=[caller], head=pr_head)

    code = _run_main(mod, monkeypatch, pair, "--pr", "42")
    payload = mod.summarize(pr="42")

    assert code == mod.EXIT_STALE
    assert [(o["moved"], o["mine"], o["class"]) for o in payload["overlap"]] == [
        (callee, caller, "same-dir")
    ]


@pytest.mark.parametrize("copy", ["main-moved-a-sibling-first", "the-copy-held-mains-change"])
def test_pr_mode_measures_the_published_head_over_a_copy_from_before_a_rebase(
    mod, monkeypatch, pair, capsys, copy
) -> None:
    """The author rebased the PR onto a newer base and force-pushed, and this checkout
    is left on the pre-rebase revision: the same change on the older base. When that
    copy already held the change main gained (it picked the commit up itself), its tree
    equals the published head merged into its base, so only the copy's older base
    tells it from the loop's clean re-check. Main moved nothing of the PR's after the
    rebase, so the published head is fresh."""
    pair.branch_changes({_STORE: "VALUE = 2\n"})
    if copy == "the-copy-held-mains-change":
        for rel, text in _KINDS.items():
            _write(pair.work, rel, text)
        _commit(pair.work, "the copy picks up main's change itself")
    pair.base_gains(_KINDS)
    _git(pair.work, "fetch", "-q", "origin")
    _git(pair.work, "switch", "-q", "-c", "authors-copy")
    _git(pair.work, "rebase", "-q", "refs/remotes/origin/main")
    pr_head = _git(pair.work, "rev-parse", "HEAD")
    _git(pair.work, "switch", "-q", "feature")
    pair.base_gains({"docs/readme.md": "hello again\n"})
    _pr_on_host(mod, monkeypatch, files=[_STORE], head=pr_head)

    code = _run_main(mod, monkeypatch, pair, "--pr", "42")
    payload = mod.summarize(pr="42")

    assert code == mod.EXIT_FRESH
    assert payload["ci_base"] == _git(pair.work, "rev-parse", f"{pr_head}~1")


def test_pr_mode_fetches_the_prs_head_this_checkout_lacks(mod, monkeypatch, pair, capsys) -> None:
    """A checkout that never saw the PR's branch reads its head from
    ``refs/pull/<N>/head``."""
    _git(pair.upstream, "switch", "-q", "-c", "pr-42")
    _write(pair.upstream, _STORE, "VALUE = 2\n")
    pr_head = _commit(pair.upstream, "the PR's head")
    _git(pair.upstream, "update-ref", "refs/pull/42/head", pr_head)
    _git(pair.upstream, "switch", "-q", "main")
    _git(pair.upstream, "branch", "-q", "-D", "pr-42")
    pair.base_gains(_KINDS)
    _git(pair.work, "pull", "-q", "--ff-only")
    _pr_on_host(mod, monkeypatch, files=[_STORE], head=pr_head)

    code = _run_main(mod, monkeypatch, pair, "--pr", "42")

    assert code == mod.EXIT_STALE
    assert _git(pair.work, "cat-file", "-t", pr_head) == "commit"


@pytest.mark.parametrize(
    ("head", "reason"),
    [
        ("1" * 40, "fetching refs/pull/42/head from origin did not bring it"),
        ("main", "named no head commit"),
    ],
    ids=["a-commit-nowhere", "not-a-commit-id"],
)
def test_pr_mode_without_the_prs_head_is_an_environment_error_not_a_green(
    mod, monkeypatch, pair, capsys, head, reason
) -> None:
    """A head neither this checkout nor ``refs/pull/<N>/head`` holds cannot be
    measured, and the checkout's own HEAD says nothing about the PR."""
    pair.base_gains(_KINDS)
    _git(pair.work, "pull", "-q", "--ff-only")
    _pr_on_host(mod, monkeypatch, files=[_STORE], head=head)

    code = _run_main(mod, monkeypatch, pair, "--pr", "42")

    err = capsys.readouterr().err
    assert code == mod.EXIT_ENV
    assert "green age: unavailable" in err and reason in err


def test_pr_mode_gives_no_verdict_when_the_pr_moves_between_its_two_reads(
    mod, monkeypatch, pair, capsys
) -> None:
    """The PR's head is read before its file list and again after it. A push between
    the two pairs the first head with the next head's files, which can read FRESH for
    a stale PR, so a head that moved gives no verdict."""
    first = pair.branch_changes({_STORE: "VALUE = 2\n"})
    pair.base_gains(_KINDS)
    _git(pair.work, "switch", "-q", "main")
    _git(pair.work, "pull", "-q", "--ff-only")
    _pr_on_host(mod, monkeypatch, files=[_STORE], head=[first, "2" * 40])

    code = _run_main(mod, monkeypatch, pair, "--pr", "42")

    assert code == mod.EXIT_ENV
    assert "unavailable (PR #42 is at 222222222222 now" in capsys.readouterr().err


def test_pr_mode_on_a_git_without_merge_tree_write_tree_measures_the_published_head(
    mod, monkeypatch, pair, capsys
) -> None:
    """``git merge-tree --write-tree`` arrived in git 2.38, and an older git refuses
    the option. That reads as no clean rebase, so the clean re-check is measured at
    the PR's published head: the loop repeats the re-check, and nothing stale reads
    as fresh."""
    pr_head = _clean_local_re_check(pair, "src/kiro_crew/ledger/kinds.py", "KINDS = ('a',)\n")
    _pr_on_host(mod, monkeypatch, files=[_STORE], head=pr_head)
    newer_git = mod.run
    refused: list[list[str]] = []

    def older_git(args):
        if args[:2] == ["git", "merge-tree"]:
            refused.append(list(args))
            return 129, "", "error: unknown option `write-tree'"
        return newer_git(args)

    monkeypatch.setattr(mod, "run", older_git)

    code = _run_main(mod, monkeypatch, pair, "--pr", "42")

    assert refused
    assert code == mod.EXIT_STALE


def test_a_head_the_caller_names_is_paired_with_the_pr_by_one_read_after_its_files(
    mod, monkeypatch, pair
) -> None:
    """``pr_status.py`` passes the PR's published head itself. That head is read once
    more, after the file list, to pair the two, and nothing is fetched or replayed."""
    pr_head = pair.branch_changes({_STORE: "VALUE = 2\n"})
    pair.base_gains(_KINDS)
    _git(pair.work, "switch", "-q", "main")
    calls = _pr_on_host(mod, monkeypatch, files=[_STORE], head=pr_head)
    _git_runs_in(mod, monkeypatch, pair.work)

    payload = mod.summarize(pr="42", head=pr_head)

    assert payload["stale"] is True
    head_reads = [i for i, args in enumerate(calls) if "repos/{owner}/{repo}/pulls/42" in args]
    list_reads = [i for i, a in enumerate(calls) if "repos/{owner}/{repo}/pulls/42/files" in a]
    assert len(head_reads) == 1 and list_reads and head_reads[0] > max(list_reads)
    assert not [a for a in calls if a[:2] == ["git", "merge-tree"] or "refs/pull/42/head" in a]


def test_a_head_the_caller_names_gives_no_verdict_once_the_pr_has_moved(
    mod, monkeypatch, pair
) -> None:
    """``pr_status.py`` reads the PR's head before it asks for the green age. After a
    push in between, the file list describes another head, so the reading is
    unavailable rather than paired with the wrong list."""
    pr_head = pair.branch_changes({_STORE: "VALUE = 2\n"})
    pair.base_gains(_KINDS)
    _git(pair.work, "switch", "-q", "main")
    _pr_on_host(mod, monkeypatch, files=[_STORE], head="2" * 40)
    _git_runs_in(mod, monkeypatch, pair.work)

    payload = mod.summarize(pr="42", head=pr_head)

    assert payload["ok"] is False
    assert payload["reason"].startswith("PR #42 is at 222222222222 now")


def test_the_pr_number_is_checked_before_it_names_a_ref(mod) -> None:
    """The number also names the ref a missing head is fetched from, where anything
    but digits could name another ref, so a bad one is refused before any command."""
    issued: list[list[str]] = []

    def runner(args):
        issued.append(list(args))
        return 0, "1" * 40, ""

    for pr in ("42/head:refs/heads/main", "42\n"):
        with pytest.raises(mod.EnvError):
            mod._published_head(pr, runner)
    assert issued == []

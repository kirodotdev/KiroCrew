"""``rf_switch_guards_merge.main_in_tree``: the main commit a check of the tree against
main reads, at every clone shape the guards run on.

Every repo here is synthetic: a seed whose ``main`` is ``c0 -> c1 -> c2`` and whose PR
branch ``pr`` (from ``c0``) adds the guard rows file (``p1``) and edits ``f`` (``p2``).
``merged`` is ``pr`` with ``c1`` merged in (a branch-shape merge, first parent ``p2``),
``ci`` is CI's merge of ``pr`` into ``c1`` (first parent ``c1``), ``squash`` is a
merge-queue squash of ``pr`` onto ``c1`` (one parent) and ``replayed`` is the PR's two
commits written again on ``c1`` (no merge commit). Main edits ``h`` in ``c1``.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

REPO = Path(__file__).resolve().parents[1]


def _script(name: str) -> ModuleType:
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
        assert spec is not None and spec.loader is not None
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


g = _script("rf_switch_guards")
gm = _script("rf_switch_guards_merge")
gu = _script("rf_switch_guards_ungated")


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    ).stdout.strip()


def _module(f: int, h: int) -> str:
    return f"def f(a):\n    return a + {f}\n\n\ndef h(a):\n    return a * {h}\n"


def _commit(repo: Path, rel: str, text: str, message: str) -> str:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text, encoding="utf-8")
    _git(repo, "add", rel)
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def seed(tmp_path: Path) -> SimpleNamespace:
    repo = tmp_path / "seed"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    c0 = _commit(repo, "src/kiro_crew/m.py", _module(1, 1), "c0")
    _git(repo, "checkout", "-q", "-b", "pr")
    p1 = _commit(repo, gm.ROWS_FILE, "module\tfunction\n", "p1: rows")
    p2 = _commit(repo, "src/kiro_crew/m.py", _module(3, 1), "p2: edit f")
    _git(repo, "checkout", "-q", "main")
    c1 = _commit(repo, "src/kiro_crew/m.py", _module(1, 2), "c1: edit h")
    _git(repo, "checkout", "-q", "-b", "ci")
    _git(repo, "merge", "-q", "--no-ff", "-m", "ci merge", "pr")
    _git(repo, "checkout", "-q", "-b", "squash", "main")
    _git(repo, "merge", "-q", "--squash", "pr")
    _git(repo, "commit", "-q", "-m", "squash")
    _git(repo, "checkout", "-q", "-b", "merged", "pr")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge main", "main")
    _git(repo, "checkout", "-q", "-b", "replayed", c1)
    _commit(repo, gm.ROWS_FILE, "module\tfunction\n", "p1 again")
    _commit(repo, "src/kiro_crew/m.py", _module(3, 2), "p2 again")
    _git(repo, "checkout", "-q", "main")
    c2 = _commit(repo, "other.txt", "c2", "c2")

    def clone(branch: str, depth: int | None = None, *extra: str) -> Path:
        dest = tmp_path / f"{branch}-{depth}-{len(extra)}"
        more = ["--depth", str(depth)] if depth else []
        _git(tmp_path, "clone", "-q", *more, *extra, "--branch", branch, repo.as_uri(), str(dest))
        return dest

    return SimpleNamespace(clone=clone, c0=c0, c1=c1, c2=c2, p1=p1, p2=p2)


def test_main_in_tree_is_the_merge_base_once_main_is_merged_past_the_pin(seed) -> None:
    repo = seed.clone("merged")  # origin/main is c2, which the branch has not merged
    assert gm.main_in_tree(repo, seed.c0)[0] == seed.c1
    assert gm.main_in_tree(repo, seed.c1)[0] == seed.c1
    assert "origin/main" in gm.main_in_tree(repo, seed.c0)[1]


def test_the_ungated_rows_hold_after_a_merge_of_main(seed) -> None:
    """Against the main the tree holds only our edit of ``f`` is ours; against the stale
    pin main's own edit of ``h`` reads as ours too (Mac report DEF-4)."""
    repo = seed.clone("merged")
    data = SimpleNamespace(SWITCH_SEAMS={}, OFF_PINNED={}, SWITCH_COPIES={})
    held = gm.main_in_tree(repo, seed.c0)[0]
    assert held is not None
    assert set(gu.edited_main_functions(g, data, repo, held)) == {("kiro_crew.m", "f")}
    assert set(gu.edited_main_functions(g, data, repo, seed.c0)) == {
        ("kiro_crew.m", "f"),
        ("kiro_crew.m", "h"),
    }


@pytest.mark.parametrize("branch", ["ci", "squash"])
def test_main_in_tree_is_the_first_parent_of_a_ci_or_queue_commit_at_depth_two(
    seed, branch: str
) -> None:
    repo = seed.clone(branch, 2)  # no main ref, MAIN_BASE absent: CI's checkout
    assert gm.main_in_tree(repo, seed.c0)[0] == seed.c1
    assert gm.main_past_pin(repo, seed.c1) == seed.c1  # CI's merge reads main live


@pytest.mark.parametrize("branch", ["ci", "squash"])
def test_main_in_tree_names_why_at_depth_one(seed, branch: str) -> None:
    sha, why = gm.main_in_tree(seed.clone(branch, 1), seed.c0)
    assert sha is None and "not in this clone" in why and "depth 1" in why


def test_main_in_tree_names_why_without_a_main_ref(seed) -> None:
    repo = seed.clone("replayed")
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    sha, why = gm.main_in_tree(repo, seed.c1)
    assert sha is None and "no main ref" in why


def test_main_in_tree_reads_the_main_a_branch_merge_brought_in(seed) -> None:
    """No main ref reaches the main a branch-shape merge took (a stale ref, a merge of a
    named sha or of another remote): the merge's second parent names it, with a commit
    on top of the merge too, never the stale pin."""
    repo = seed.clone("merged")
    _git(repo, "update-ref", "refs/remotes/origin/main", seed.c0)  # older than c1
    sha, how = gm.main_in_tree(repo, seed.c0)
    assert sha == seed.c1 and "merged" in how
    _commit(repo, "src/kiro_crew/n.py", "n = 1\n", "a commit after the merge")
    assert gm.main_in_tree(repo, seed.c0)[0] == seed.c1
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    assert gm.main_in_tree(repo, seed.c0)[0] == seed.c1
    assert gm.main_in_tree(repo, "")[0] == seed.c1
    assert gm.main_past_pin(repo, seed.c0) == seed.c1


def test_the_ungated_rows_hold_after_a_merge_no_main_ref_reaches(seed) -> None:
    repo = seed.clone("merged")
    _git(repo, "update-ref", "refs/remotes/origin/main", seed.c0)
    data = SimpleNamespace(SWITCH_SEAMS={}, OFF_PINNED={}, SWITCH_COPIES={})
    held = gm.main_in_tree(repo, seed.c0)[0]
    assert held is not None
    assert set(gu.edited_main_functions(g, data, repo, held)) == {("kiro_crew.m", "f")}


def test_main_in_tree_names_why_without_a_merge_base_in_a_shallow_clone(seed) -> None:
    repo = seed.clone("merged", 1, "--no-single-branch")
    sha, why = gm.main_in_tree(repo, seed.c1)
    assert sha is None and "no merge-base of HEAD and refs/remotes/origin/main" in why


def test_main_in_tree_keeps_the_pin_when_the_main_ref_is_older(seed) -> None:
    repo = seed.clone("replayed")  # no merge commit names the main it holds
    _git(repo, "update-ref", "refs/remotes/origin/main", seed.c0)
    assert gm.main_in_tree(repo, seed.c1)[0] == seed.c1
    assert gm.main_in_tree(repo, "")[0] == seed.c0


def test_main_in_tree_refuses_a_pin_outside_heads_history(seed) -> None:
    with pytest.raises(RuntimeError, match="not in HEAD's history"):
        gm.main_in_tree(seed.clone("merged"), seed.c2)


def test_main_in_tree_is_none_once_main_holds_the_rows_file(seed) -> None:
    repo = seed.clone("pr")  # origin/main as if the PR landed: CI's merge of it
    _git(repo, "update-ref", "refs/remotes/origin/main", "refs/remotes/origin/ci")
    sha, why = gm.main_in_tree(repo, seed.c0)
    assert sha is None and "landed" in why


def test_main_past_pin_is_none_while_the_tree_holds_the_pinned_main(seed) -> None:
    repo = seed.clone("merged")
    assert gm.main_past_pin(repo, seed.c1) is None
    assert gm.main_past_pin(repo, seed.c0) == seed.c1
    assert gm.main_past_pin(seed.clone("ci", 1), seed.c0) is None


def test_pin_refuses_a_main_base_the_tree_has_moved_past(seed) -> None:
    """``pin`` writes main's columns against MAIN_BASE: after a merge of main past it the
    columns would name one main and MAIN_BASE another, so it refuses and names the sha."""
    repo = seed.clone("merged")
    refusal = g.stale_pin(repo, seed.c0)
    assert refusal is not None and f'MAIN_BASE = "{seed.c1[:12]}"' in refusal
    assert g.stale_pin(repo, seed.c1) is None
    assert g.stale_pin(seed.clone("ci", 1), seed.c0) is None  # not named: pin reads the pin


def test_pr_head_is_the_second_parent_of_cis_merge_and_nothing_else(seed) -> None:
    """The commit a twin-source pin judges when it does not judge the tree: the PR head,
    which only CI's merge (first parent main) holds as a parent. A branch-shape merge's
    second parent is main, so there, as on every other shape, the tree is judged."""
    assert gm.pr_head(seed.clone("ci")) == seed.p2
    assert gm.pr_head(seed.clone("ci", 2)) == seed.p2
    assert gm.pr_head(seed.clone("ci", 1)) is None  # the parents are not in the clone
    for branch in ("merged", "squash", "replayed", "pr"):
        assert gm.pr_head(seed.clone(branch)) is None, branch
    repo = seed.clone("merged", None, "--no-tags")  # a clone of its own to commit on
    _commit(repo, "src/kiro_crew/n.py", "n = 1\n", "a commit after the merge")
    assert gm.pr_head(repo) is None


# ── M1: the guards across the landing of this PR ────────────────────────────────
#
# A second synthetic repo. Main ``m0`` holds ``f``; the PR (``pr``, from ``m0``) makes
# ``f`` a seam and pins its Guard 4 row against ``m0`` (MAIN_BASE). Main then edits
# ``f`` cleanly (``m1``) and lands an unrelated commit (``m2``), so the pins lag main by
# one pinned-function edit when the PR lands as a squash (``land``). After it, main
# edits the seam again (``seam_edit``), and GitHub tests the merge of a later PR into
# landed main (``gh_after``: branched after the landing; ``gh_before``: branched
# before it, so its head lacks the rows file).

_M_MAIN = "def f(a):\n    b = a + 1\n    return b\n\n\ndef u(a):\n    return a - 1\n"
_M_SEAM = (
    "from kiro_crew.edition_locks import runtime_fabric_on\n\n\n"
    "def f(a):\n    if runtime_fabric_on():\n        return 0\n    b = a + 1\n    return b\n\n\n"
    "def u(a):\n    return a - 1\n"
)
_SEAMS = {("kiro_crew.m", "f")}
_DATA = SimpleNamespace(SWITCH_SEAMS={("kiro_crew.m", "f"): "L1"}, SWITCH_COPIES={}, OFF_PINNED={})


def _github_merge(repo: Path, branch: str, base: str, head: str) -> None:
    """GitHub's test merge of *head* into *base*: first parent *base*, its own message."""
    _git(repo, "checkout", "-q", "-b", branch, base)
    _git(repo, "merge", "-q", "--no-ff", "-m", f"Merge {head} into {base}", head)


@pytest.fixture
def landing(tmp_path: Path, monkeypatch) -> SimpleNamespace:
    repo = tmp_path / "landing"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    m0 = _commit(repo, "src/kiro_crew/m.py", _M_MAIN, "m0")
    _git(repo, "checkout", "-q", "-b", "pr")
    (repo / "src/kiro_crew/m.py").write_text(_M_SEAM, encoding="utf-8")
    monkeypatch.setattr(g, "REPO", repo)
    rows, _ = g.pin(_SEAMS, {}, _DATA, m0, repo)
    (repo / "test").mkdir()
    g.write_rows(rows, repo / gm.ROWS_FILE)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "pr: f is a seam, its row pinned at m0")
    _git(repo, "checkout", "-q", "main")
    m1 = _commit(repo, "src/kiro_crew/m.py", _M_MAIN.replace("return b\n", "return b * 2\n"), "m1")
    _commit(repo, "other.txt", "m2", "m2")
    _git(repo, "checkout", "-q", "-b", "before", "main")
    _commit(repo, "src/kiro_crew/u.py", "u = 1\n", "a PR branched before the landing")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--squash", "pr")
    _git(repo, "commit", "-q", "-m", "land")
    land = _git(repo, "rev-parse", "HEAD")
    _git(repo, "branch", "land")
    _git(repo, "checkout", "-q", "-b", "after", land)
    after = _commit(repo, "src/kiro_crew/m.py", _seam_edited(repo), "a PR branched after")
    _github_merge(repo, "gh_after", land, after)
    _github_merge(repo, "gh_before", land, _git(repo, "rev-parse", "before"))
    _git(repo, "checkout", "-q", "-b", "seam_edit", land)
    _commit(repo, "src/kiro_crew/m.py", _seam_edited(repo), "main edits the seam")

    def clone(branch: str, depth: int | None = None) -> Path:
        dest = tmp_path / f"{branch}-{depth}"
        more = ["--depth", str(depth)] if depth else []
        _git(tmp_path, "clone", "-q", *more, "--branch", branch, repo.as_uri(), str(dest))
        if branch in ("land", "seam_edit"):  # a push to main: origin/main is HEAD
            _git(dest, "update-ref", "refs/remotes/origin/main", "HEAD")
        monkeypatch.setattr(g, "REPO", dest)
        return dest

    return SimpleNamespace(clone=clone, m0=m0, m1=m1, land=land)


def _seam_edited(repo: Path) -> str:
    text = (repo / "src/kiro_crew/m.py").read_text(encoding="utf-8")
    return text.replace("    b = a + 1\n", "    b = a + 3\n")


def _drift_red(repo: Path, pinned: str) -> tuple[list[str], str]:
    """Guard 4 on *repo* as the whole-tree test judges it: the findings left red, and why
    the rest were set aside ("" when none was)."""
    rows = g.read_rows(repo / gm.ROWS_FILE)
    red, aside, why = g.judge_tree(repo, _DATA, rows, _SEAMS, pinned)
    return [str(f) for f in red], why if aside else ""


def test_m1_the_landing_squash_of_lagging_pins_is_green(landing) -> None:
    """Main edited the pinned ``f`` after MAIN_BASE and landed one unrelated commit: the
    squash that lands the PR judges every row against its first parent, main without
    the PR, so main's merged edit is main's."""
    for depth in (2, None):
        repo = landing.clone("land", depth)
        assert gm.main_in_tree(repo, landing.m0)[0] not in (None, landing.land)
        assert _drift_red(repo, landing.m0) == ([], "")
        assert gm.landed(repo, landing.m0) is None


@pytest.mark.parametrize(
    "branch, depth", [("seam_edit", 2), ("seam_edit", None), ("gh_after", 2), ("gh_after", None)]
)
def test_m1_a_seam_edit_after_the_landing_is_green(landing, branch: str, depth) -> None:
    """Once main holds the rows file, off == main by construction: a drift pin finds no
    bug, so a later edit of a seam is set aside, naming the landing."""
    repo = landing.clone(branch, depth)
    red, why = _drift_red(repo, landing.m0)
    assert red == [] and why.startswith("landed:"), (red, why)
    assert gm.landed(repo, landing.m0) == why


def test_m1_githubs_merge_of_a_pr_from_before_the_landing_is_landed_not_its_head(
    landing,
) -> None:
    """The head of a PR branched before the landing lacks the rows file, like main did:
    GitHub's merge into landed main must not read that head as the main it holds."""
    repo = landing.clone("gh_before", 2)
    held, why = gm.main_in_tree(repo, landing.m0)
    assert held is None and why.startswith("landed:"), (held, why)


def test_m1_structural_guard_4_findings_stay_after_the_landing(landing) -> None:
    """Landed mode sets aside drift only: an unpinned seam is still red."""
    repo = landing.clone("seam_edit", 2)
    rows = g.read_rows(repo / gm.ROWS_FILE)
    seams = _SEAMS | {("kiro_crew.m", "u")}
    red, _aside, _why = g.judge_tree(repo, _DATA, rows, seams, landing.m0)
    assert [f.rule for f in red] == ["G4-unpinned"]


def test_m1_a_static_pin_after_the_landing_skips_naming_it(landing, monkeypatch) -> None:
    import runtime_fabric_main_parent as mp

    monkeypatch.setattr(mp, "REPO", landing.clone("seam_edit", 2))
    monkeypatch.setattr(mp, "_pinned_main", lambda: landing.m0)
    assert mp.main_parent() is None
    with pytest.raises(
        pytest.skip.Exception, match="the value is 'ours', not its pin, and landed:"
    ):
        mp.static_pin("ours", "pin", "the value")
    assert mp.static_pin("same", "same", "the value") == "same"


def test_m1_with_no_main_ref_only_the_drift_that_needs_mains_side_is_set_aside(seed) -> None:
    """Not landed, and no main named: as S16, only the G4-drift of a row that stores a
    ``main_digest`` skips, naming why; an absolute row's drift and the rest stay."""
    repo = seed.clone("replayed")
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    rows = {
        ("kiro_crew.m", "covered"): SimpleNamespace(main_digest="abc"),
        ("kiro_crew.m", "absolute"): SimpleNamespace(main_digest=""),
    }

    def finding(rule: str, fn: str) -> SimpleNamespace:
        return SimpleNamespace(rule=rule, detail=f"kiro_crew.m:{fn}: off projection x, pinned y")

    covered = finding("G4-drift", "covered")
    found = [covered, finding("G4-drift", "absolute"), finding("G4-stale", "covered")]
    aside, why = gm.drift_aside(found, rows, repo, seed.c1)
    assert aside == [covered] and "no main ref" in why
    assert gm.landed(repo, seed.c1) is None
    assert gm.drift_aside(found, rows, seed.clone("merged"), seed.c0) == ([], "")


@pytest.mark.parametrize("guard", ["off-settings", "main-tests"])
def test_m1_a_main_reading_cli_arm_after_the_landing_exits_zero_naming_it(
    landing, capsys, guard: str
) -> None:
    landing.clone("seam_edit", 2)  # sets g.REPO
    assert g.main([guard]) == 0
    assert "not judged, landed:" in capsys.readouterr().out

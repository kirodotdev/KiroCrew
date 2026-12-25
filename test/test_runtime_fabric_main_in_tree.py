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
    _git(repo, "config", "uploadpack.allowFilter", "true")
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


def test_a_blobless_clone_names_no_main_whose_files_it_lacks(seed) -> None:
    """CI's ``filter: blob:none`` checkout holds every commit and tree, and the files of
    HEAD alone: a check that reads main's file skips there and is judged in a full clone."""
    blobless = seed.clone("merged", None, "--filter=blob:none", "--no-checkout")
    held, why = gm.main_in_tree(blobless, seed.c0)
    assert held is None and f"main {seed.c1[:11]}: 1 of its files" in why
    assert gm.files_missing(seed.clone("merged"), seed.c1) is None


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


# ── M1: the guards across the landing of this PR ────────────────────────────────
#
# A second synthetic repo. Main ``m0`` holds ``f``, ``u`` and ``t``; the PR (``pr``, from
# ``m0``) makes ``f`` and ``t`` seams, pins ``f``'s Guard 4 row against ``m0``
# (MAIN_BASE), writes the twin ``m_fabric.t_on`` from ``t`` and pins main's ``t`` at
# ``m0`` in the twin table. Main then edits ``f`` cleanly (``m1``) and lands an unrelated
# commit (``m2``), so the pins lag main by one pinned-function edit when the PR lands as
# a squash (``land``). After it, main edits the seam again (``seam_edit``), and GitHub
# tests the merge of a later PR into landed main (``gh_after``: branched after the
# landing; ``gh_before``: branched before it, so its head lacks the rows file).
#
# D5, before the landing: ``main_t`` is a main that edits ``t`` after ``m0``. ``ci_t``
# and ``ci_m2`` are GitHub's merges of ``pr`` into ``main_t`` and ``m2``; ``pr_merged`` is
# the PR's own merge of ``main_t``, ``pr_merged_more`` a commit on it, ``ci_more`` GitHub's
# merge of that into ``main_t``, and ``pr_repinned`` the merge with the twin ported and
# re-pinned. After the landing, ``twin_edit`` edits ``t``'s off code without a re-pin,
# ``twin_repinned`` does and re-pins, and ``twin_on_edit`` edits only ``t``'s on branch.

_M_MAIN = (
    "def f(a):\n    b = a + 1\n    return b\n\n\ndef u(a):\n    return a - 1\n\n\n"
    "def t(a):\n    c = a * 5\n    return c\n"
)
_M_SEAM = (
    "from kiro_crew.edition_locks import runtime_fabric_on\n\n\n"
    "def f(a):\n    if runtime_fabric_on():\n        return 0\n    b = a + 1\n    return b\n\n\n"
    "def u(a):\n    return a - 1\n\n\n"
    "def t(a):\n    if runtime_fabric_on():\n        from kiro_crew.m_fabric import t_on\n\n"
    "        return t_on(a)\n    c = a * 5\n    return c\n"
)
_M_TWIN = "def t_on(a):\n    c = a * 5\n    return c + 1\n"
_M_OWN = "def o(a):\n    return a\n"
_SEAMS = {("kiro_crew.m", "f")}
_DATA = SimpleNamespace(SWITCH_SEAMS={("kiro_crew.m", "f"): "L1"}, SWITCH_COPIES={}, OFF_PINNED={})
_T = "kiro_crew.m:t"
gt = _script("rf_switch_guards_twins")


def _github_merge(repo: Path, branch: str, base: str, head: str) -> None:
    """GitHub's test merge of *head* into *base*: first parent *base*, its own message."""
    base, head = _git(repo, "rev-parse", base), _git(repo, "rev-parse", head)
    _git(repo, "checkout", "-q", "-b", branch, base)
    _git(repo, "merge", "-q", "--no-ff", "-m", f"Merge {head} into {base}", head)


def _edit(repo: Path, rel: str, old: str, new: str, message: str) -> str:
    text = (repo / rel).read_text(encoding="utf-8")
    assert old in text, (rel, old)
    return _commit(repo, rel, text.replace(old, new), message)


def _write_twin_tables(repo: Path, m0: str) -> None:
    """The PR's twin tables: main's ``t`` at *m0*, and its own ``o``."""
    row = gt.TwinRow(_T, "", ("kiro_crew.m_fabric:t_on",), m0[:12])
    row.digest = gt.body_digest(g, gt.source_at(gm, repo, m0, "kiro_crew.m"), row, frozenset())[0]
    own = gt.TwinRow("kiro_crew.own:o", "", ("kiro_crew.m_fabric:t_on",), own=True)
    own.digest = gt.body_digest(g, gt.source_at(gm, repo, None, "kiro_crew.own"), own, frozenset())[
        0
    ]
    gt.write_table(repo, [row], own=False)
    gt.write_table(repo, [own], own=True)


def _port_and_repin(repo: Path, pinned: str, message: str) -> None:
    """Carry main's change into the twin (a person's step), re-pin ``t``, commit."""
    twin = repo / "src/kiro_crew/m_fabric.py"
    twin.write_text(twin.read_text(encoding="utf-8") + "\n# ported\n", encoding="utf-8")
    assert gt.pin_twins(g, gm, repo, pinned, [_T], {})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


@pytest.fixture
def landing(tmp_path: Path, monkeypatch) -> SimpleNamespace:
    repo = tmp_path / "landing"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    m0 = _commit(repo, "src/kiro_crew/m.py", _M_MAIN, "m0")
    _git(repo, "checkout", "-q", "-b", "pr")
    (repo / "src/kiro_crew/m.py").write_text(_M_SEAM, encoding="utf-8")
    (repo / "src/kiro_crew/m_fabric.py").write_text(_M_TWIN, encoding="utf-8")
    (repo / "src/kiro_crew/own.py").write_text(_M_OWN, encoding="utf-8")
    monkeypatch.setattr(g, "REPO", repo)
    rows, _ = g.pin(_SEAMS, {}, _DATA, m0, repo)
    (repo / "test").mkdir()
    g.write_rows(rows, repo / gm.ROWS_FILE)
    _write_twin_tables(repo, m0)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "pr: f and t are seams, their rows pinned at m0")
    _git(repo, "checkout", "-q", "main")
    m1 = _commit(repo, "src/kiro_crew/m.py", _M_MAIN.replace("return b\n", "return b * 2\n"), "m1")
    m2 = _commit(repo, "other.txt", "m2", "m2")
    _git(repo, "checkout", "-q", "-b", "before", "main")
    _commit(repo, "src/kiro_crew/u.py", "u = 1\n", "a PR branched before the landing")
    _git(repo, "checkout", "-q", "-b", "main_t", m2)
    main_t = _edit(
        repo, "src/kiro_crew/m.py", "    return c\n", "    return c * 7\n", "main edits t"
    )
    _github_merge(repo, "ci_t", main_t, "pr")
    _github_merge(repo, "ci_m2", m2, "pr")
    _git(repo, "branch", "main_m2", m2)
    _git(repo, "checkout", "-q", "-b", "pr_merged", "pr")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge main", main_t)
    _git(repo, "checkout", "-q", "-b", "pr_merged_more", "pr_merged")
    _commit(repo, "other2.txt", "x", "a commit on the merge, no re-pin")
    _github_merge(repo, "ci_more", main_t, "pr_merged_more")
    _git(repo, "checkout", "-q", "-b", "pr_repinned", "pr_merged")
    _port_and_repin(repo, m0, "port t's change into t_on, re-pin")
    _github_merge(repo, "ci_repinned", main_t, "pr_repinned")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--squash", "pr")
    _git(repo, "commit", "-q", "-m", "land")
    land = _git(repo, "rev-parse", "HEAD")
    _git(repo, "branch", "land")
    _git(repo, "checkout", "-q", "-b", "after", land)
    after = _commit(repo, "src/kiro_crew/m.py", _seam_edited(repo), "a PR branched after")
    _github_merge(repo, "gh_after", land, after)
    _github_merge(repo, "gh_before", land, "before")
    _git(repo, "checkout", "-q", "-b", "seam_edit", land)
    _commit(repo, "src/kiro_crew/m.py", _seam_edited(repo), "main edits the seam")
    for branch, old, new in (
        ("twin_edit", "    c = a * 5\n", "    c = a * 8\n"),
        ("twin_on_edit", "return t_on(a)\n", "return t_on(a) or 0\n"),
    ):
        _git(repo, "checkout", "-q", "-b", branch, land)
        _edit(repo, "src/kiro_crew/m.py", old, new, f"{branch}: main edits t")
    # Re-pinned on a commit past the landing (at ``land`` itself the tree is still the
    # landing squash, judged against its first parent), then pushed as one commit.
    _git(repo, "checkout", "-q", "-b", "twin_repinned", land)
    _edit(repo, "src/kiro_crew/m.py", "    c = a * 5\n", "    c = a * 8\n", "main edits t")
    _port_and_repin(repo, m0, "port it and re-pin")
    _git(repo, "reset", "-q", "--soft", land)
    _git(repo, "commit", "-q", "-m", "twin_repinned: main edits t, ports it and re-pins")
    _git(repo, "checkout", "-q", "main")

    def clone(branch: str, depth: int | None = None, main: str | None = None) -> Path:
        """*branch* cloned at *depth*; *main* (a branch) is where ``origin/main`` points,
        and a push to main (``land``, ``seam_edit``, ``twin_*``) has it at HEAD."""
        dest = tmp_path / f"{branch}-{depth}-{main}"
        more = ["--depth", str(depth)] if depth else []
        _git(tmp_path, "clone", "-q", *more, "--branch", branch, repo.as_uri(), str(dest))
        if main is not None:
            _git(dest, "update-ref", "refs/remotes/origin/main", f"refs/remotes/origin/{main}")
        elif branch in ("land", "seam_edit") or branch.startswith("twin_"):
            _git(dest, "update-ref", "refs/remotes/origin/main", "HEAD")
        monkeypatch.setattr(g, "REPO", dest)
        return dest

    return SimpleNamespace(clone=clone, m0=m0, m1=m1, land=land, main_t=main_t)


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


def test_m1_off_projection_after_the_landing_needs_no_pinned_main(
    landing, monkeypatch, capsys
) -> None:
    """A depth-two checkout of a later PR lacks MAIN_BASE, and nothing is compared with it
    any more: the structural checks still run."""
    data = SimpleNamespace(**vars(_DATA), MAIN_BASE=landing.m0, FILE_LANE={})
    repo = landing.clone("seam_edit", 2)  # sets g.REPO
    rows = g.read_rows(repo / gm.ROWS_FILE)
    monkeypatch.setattr(g, "load_data", lambda: data)
    monkeypatch.setattr(g, "fabric_predicate", lambda _data: lambda _module: False)
    monkeypatch.setattr(g, "read_rows", lambda *_a: rows)
    code = g.main(["off-projection"])
    out = capsys.readouterr().out
    assert code == 0 and "Guard 4 off-projection: 0 finding(s)" in out, out


@pytest.mark.parametrize("guard", ["pin", "off-projection"])
def test_a_lane_run_reads_only_that_lanes_seams(landing, monkeypatch, guard) -> None:
    """``pin --lane`` writes no other lane's row, and a lane with no file is no whole run."""
    lanes = {"src/kiro_crew/m.py": "L1", "src/kiro_crew/own.py": "L2"}
    data = SimpleNamespace(**vars(_DATA), MAIN_BASE=landing.m0, FILE_LANE=lanes)
    asked: list[list[str]] = []
    landing.clone("pr")  # sets g.REPO
    monkeypatch.setattr(g, "load_data", lambda: data)
    monkeypatch.setattr(g, "fabric_predicate", lambda _data: lambda _module: False)
    monkeypatch.setattr(g, "_projection_cli", lambda _a, _d, paths: asked.append(paths) or 0)
    assert g.main([guard, "--lane", "L1"]) == 0
    assert g.main([guard, "--lane", "L9"]) == 2
    assert g.main([guard]) == 0
    assert asked == [["src/kiro_crew/m.py"], []]


# ── D5 and M1: the twin pins across the same history ────────────────────────────


def _twin_verdicts(repo: Path, pinned: str) -> list[tuple[str, object]]:
    """Every twin row of *repo* as ``test_fabric_copies_follow_main.py`` judges it."""
    how = gt.shape(gm, repo, pinned)
    rows = gt.read_table(repo, False) + gt.read_table(repo, True)
    return [(row.source, gt.judge(g, gm, repo, row, how, frozenset())) for row in rows]


def _twin_red(repo: Path, pinned: str) -> list[str]:
    """The failure messages of the twin rows of *repo*; a skip is itself a failure here."""
    red = []
    for source, verdict in _twin_verdicts(repo, pinned):
        assert not verdict.skip, (source, verdict.why)
        if not verdict.ok:
            red.append(verdict.why)
    return red


@pytest.mark.parametrize(
    "branch, depth",
    [
        ("land", 2),
        ("land", None),
        ("seam_edit", 2),
        ("gh_after", 2),
        ("twin_on_edit", 2),
        ("twin_on_edit", None),
    ],
)
def test_m1_the_twin_pins_hold_across_the_landing_and_a_later_seam_edit(
    landing, branch: str, depth
) -> None:
    """The landing squash reads main's ``t`` at its first parent (main changed only
    ``f``). After the landing, an edit of a seam (``f``, or ``t``'s on branch) changes no
    twin source's switch-off code."""
    assert _twin_red(landing.clone(branch, depth), landing.m0) == []


@pytest.mark.parametrize("depth", [2, None])
def test_m1_a_twin_source_edit_after_the_landing_without_a_re_pin_is_red(landing, depth) -> None:
    (why,) = _twin_red(landing.clone("twin_edit", depth), landing.m0)
    assert f"this change edits {_T}" in why and "does not re-pin it" in why, why
    assert f"pin-twins {_T}" in why and gm.SPEC in why, why


@pytest.mark.parametrize("depth", [2, None])
def test_m1_a_twin_source_edit_after_the_landing_with_its_re_pin_is_green(landing, depth) -> None:
    assert _twin_red(landing.clone("twin_repinned", depth), landing.m0) == []


@pytest.mark.parametrize("depth", [2, None])
def test_d5_cis_merge_is_red_once_main_changed_a_twin_source(landing, depth) -> None:
    """CI's merge reads main's ``t`` at its first parent. Main changed it after the
    reconcile sha, so the row is red, naming main's history of it, the twin, the pin
    command and the spec."""
    (why,) = _twin_red(landing.clone("ci_t", depth), landing.m0)
    assert f"main changed {_T} after {landing.m0[:12]}" in why, why
    assert "kiro_crew.m_fabric:t_on" in why and "re-pin after the merge of main" in why, why
    assert "git log -L" in why and f"pin-twins {_T}" in why and gm.SPEC in why, why
    if depth is None:
        assert "main edits t" in why, why  # the history, run where the clone holds m0
    else:
        assert "(run it in a full clone)" in why, why


@pytest.mark.parametrize("branch, depth, main", [("ci_m2", 2, None), ("pr", None, "main_m2")])
def test_d5_the_prs_own_edit_of_a_twin_source_is_not_main_changing_it(
    landing, branch: str, depth, main
) -> None:
    """The PR made ``t`` a seam. CI's merge into a main that did not edit ``t``, and the
    PR's own tree, read main's function, so the PR's edit does not count."""
    assert _twin_red(landing.clone(branch, depth, main), landing.m0) == []


@pytest.mark.parametrize(
    "branch, depth, main",
    [("pr_merged", None, "main_t"), ("pr_merged_more", None, "main_t"), ("ci_more", 2, None)],
)
def test_d5_after_a_merge_of_a_main_that_changed_a_twin_source_it_asks_for_the_re_pin(
    landing, branch: str, depth, main
) -> None:
    """The PR merged a main that edited ``t`` and did not re-pin. On that merge, on a
    commit on it and in CI's merge of that commit, the row is red (never a skip that
    blames the clone) and asks for the re-pin after the merge of main."""
    (why,) = _twin_red(landing.clone(branch, depth, main), landing.m0)
    assert "re-pin after the merge of main" in why, why


@pytest.mark.parametrize(
    "branch, depth, main", [("pr_repinned", None, "main_t"), ("ci_repinned", 2, None)]
)
def test_d5_the_re_pin_after_the_merge_of_main_is_green(landing, branch: str, depth, main) -> None:
    assert _twin_red(landing.clone(branch, depth, main), landing.m0) == []


def test_d5_a_main_row_where_no_main_is_named_skips_saying_why(landing) -> None:
    """One commit, no main ref, no merge of main: main's side cannot be read, so the main
    row skips naming why. An own row is the tree's, so it is still judged."""
    verdicts = dict(_twin_verdicts(landing.clone("pr", 1), landing.m0))
    main_row, own_row = verdicts[_T], verdicts["kiro_crew.own:o"]
    assert main_row.skip and "is not judged here" in main_row.why and gm.SPEC in main_row.why
    assert own_row.ok, own_row


def test_d5_an_own_row_is_a_ratchet_on_the_tree(landing) -> None:
    repo = landing.clone("pr", None, "main_m2")
    (repo / "src/kiro_crew/own.py").write_text("def o(a):\n    return a + 1\n", "utf-8")
    (why,) = _twin_red(repo, landing.m0)
    assert "kiro_crew.own:o changed since" in why and "pin-twins kiro_crew.own:o" in why, why


# ── D6: repin, the one re-pin after a merge of main ─────────────────────────────
#
# A third synthetic repo. Main ``r0`` holds ``f``, ``s``, ``w``, ``k`` and a test file.
# The PR makes ``f`` a seam (kind main), ``s`` a seam whose off path adds ``+ 0`` (a
# shaped row with a reason), edits ``w`` with no switch read (an ungated row) and adds a
# test to the test file, all pinned against ``r0`` (MAIN_BASE). Main ``r1`` edits ``f``,
# the untouched lines of ``s`` and the test file; ``pr_merged`` is the PR's merge of it,
# and ``pr_merged_k`` a commit on that which edits ``k``. ``main_clean`` edits only ``f``
# and ``pr_clean`` merges it.

_R_MAIN = (
    "def f(a):\n    b = a + 1\n    return b\n\n\n"
    "def s(a):\n    x = a * 2\n    z = x - 0\n    y = z + 1\n    return y\n\n\n"
    "def w(a):\n    return a - 1\n\n\ndef k(a):\n    return a + 9\n"
)
_R_PR = (
    "from kiro_crew.edition_locks import runtime_fabric_on\n\n\n"
    "def f(a):\n    if runtime_fabric_on():\n        return 0\n    b = a + 1\n    return b\n\n\n"
    "def s(a):\n    if runtime_fabric_on():\n        return 1\n    x = a * 2\n    z = x - 0\n"
    "    y = z + 1\n    return y + 0\n\n\n"
    "def w(a):\n    return a - 2\n\n\ndef k(a):\n    return a + 9\n"
)
_R_TEST = "def test_m():\n    assert 1\n"
_R_DATA = "test/runtime_fabric_guard_data.py"
_R_SEAMS = {("kiro_crew.m", "f"): "L1", ("kiro_crew.m", "s"): "L1"}
gr = _script("rf_switch_guards_repin")


def _r_data(main_base: str) -> SimpleNamespace:
    return SimpleNamespace(
        MAIN_BASE=main_base[:12],
        SWITCH_SEAMS=dict(_R_SEAMS),
        SWITCH_COPIES={},
        OFF_PINNED={},
        FILE_LANE={},
        GUARD3_KNOWN=(),
        MUST_BE_ZERO=frozenset(),
        GUARD3_ALL_SKIP={},
    )


@pytest.fixture
def repinning(tmp_path: Path, monkeypatch) -> SimpleNamespace:
    repo = tmp_path / "repinning"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "test").mkdir()
    (repo / "test/test_m.py").write_text(_R_TEST, encoding="utf-8")
    _git(repo, "add", "test/test_m.py")
    r0 = _commit(repo, "src/kiro_crew/m.py", _R_MAIN, "r0")
    _git(repo, "checkout", "-q", "-b", "pr")
    (repo / "src/kiro_crew/m.py").write_text(_R_PR, encoding="utf-8")
    (repo / "test/test_m.py").write_text(_R_TEST + "\n\ndef test_pr():\n    assert 1\n", "utf-8")
    (repo / _R_DATA).write_text(f'MAIN_BASE = "{r0[:12]}"\n', encoding="utf-8")
    monkeypatch.setattr(g, "REPO", repo)
    seams = set(_R_SEAMS) | {("kiro_crew.m", "w")}
    rows, _ = g.pin(seams, {}, _r_data(r0), r0, repo)
    rows[("kiro_crew.m", "s")].reason = "ruled: the off path adds zero"
    rows[("kiro_crew.m", "w")].kind = gu.UNGATED
    rows[("kiro_crew.m", "w")].reason = "read: our edit of w"
    g.write_rows(rows, repo / gm.ROWS_FILE)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "pr: rows pinned at r0")
    _git(repo, "checkout", "-q", "-b", "main_clean", r0)
    _edit(repo, "src/kiro_crew/m.py", "    return b\n", "    return b * 2\n", "main edits f")
    _git(repo, "checkout", "-q", "main")
    (repo / "test/test_m.py").write_text("import os\n\n\n" + _R_TEST, encoding="utf-8")
    _git(repo, "add", "test/test_m.py")
    text = _R_MAIN.replace("    return b\n", "    return b * 2\n").replace("x - 0", "x - 1")
    r1 = _commit(repo, "src/kiro_crew/m.py", text, "r1: main edits f, s and the test")
    for branch, other in (("pr_merged", "main"), ("pr_clean", "main_clean")):
        _git(repo, "checkout", "-q", "-b", branch, "pr")
        _git(repo, "merge", "-q", "--no-ff", "-m", f"merge {other}", other)
    _git(repo, "checkout", "-q", "-b", "pr_merged_k", "pr_merged")
    _edit(repo, "src/kiro_crew/m.py", "    return a + 9\n", "    return a + 10\n", "edit k")
    _git(repo, "checkout", "-q", "main")

    def clone(branch: str, depth: int | None = None, main: str | None = None) -> Path:
        dest = tmp_path / f"r-{branch}-{depth}-{main}"
        more = ["--depth", str(depth)] if depth else []
        _git(tmp_path, "clone", "-q", *more, "--branch", branch, repo.as_uri(), str(dest))
        if main is not None:
            _git(dest, "update-ref", "refs/remotes/origin/main", f"refs/remotes/origin/{main}")
        monkeypatch.setattr(g, "REPO", dest)
        return dest

    return SimpleNamespace(clone=clone, r0=r0, r1=r1)


def _repin(repo: Path, data: SimpleNamespace, capsys, workers=None) -> tuple[int, str]:
    code = gr.repin(g, data, repo, repo / gm.ROWS_FILE, repo / _R_DATA, workers)
    return code, capsys.readouterr().out


def test_d6_repin_bumps_main_base_and_prints_only_what_a_person_reads(repinning, capsys) -> None:
    """After a merge of main: the rows move to the main the tree holds, ``f`` (main's
    edit merged) is only counted, ``s`` (main edited its function) gets ``TODO`` back and
    is printed, and the test file main changed is named for Guard 3, which MAIN_BASE
    waits for."""
    repo = repinning.clone("pr_merged")
    data = _r_data(repinning.r0)
    code, out = _repin(repo, data, capsys)
    assert code == 1, out
    assert f"MAIN_BASE stays {repinning.r0[:12]} until repin runs Guard 3" in out, out
    assert (repo / _R_DATA).read_text(encoding="utf-8") == f'MAIN_BASE = "{repinning.r0[:12]}"\n'
    printed = [line for line in out.splitlines() if not line.startswith(("MAIN_BASE", "repin:"))]
    assert printed == [
        "reason kiro_crew.m:s (shaped): main's function changed; was: ruled: the off path "
        "adds zero",
        "guard3 to run: python3 scripts/rf_switch_guards.py main-tests --paths test/test_m.py",
    ], out
    assert "1 moved only with main's edit" in out and "2 item(s) need a person" in out, out
    rows = g.read_rows(repo / gm.ROWS_FILE)
    seams = set(_R_SEAMS) | {("kiro_crew.m", "w")}
    red, _aside, _why = g.judge_tree(repo, data, rows, seams, data.MAIN_BASE)
    assert [(f.rule, f.detail.split(":", 2)[1]) for f in red] == [("G4-no-reason", "s")]


def test_d6_repin_again_once_the_reasons_are_read_needs_no_one(
    repinning, capsys, monkeypatch
) -> None:
    repo = repinning.clone("pr_merged")
    data = _r_data(repinning.r0)
    monkeypatch.setattr(gr, "_guard3", lambda *_a: ([], 0))
    _repin(repo, data, capsys, "4")
    rows = g.read_rows(repo / gm.ROWS_FILE)
    rows[("kiro_crew.m", "s")].reason = "ruled again: the off path still adds zero"
    g.write_rows(rows, repo / gm.ROWS_FILE)
    code, out = _repin(repo, data, capsys)
    assert code == 0 and out.splitlines()[-1].endswith("nothing needs a person"), out
    assert "MAIN_BASE" not in out and g.read_rows(repo / gm.ROWS_FILE) == rows


@pytest.mark.parametrize("first", ["stopped", "not-run", "red"])
def test_d6_main_base_waits_for_a_guard_3_with_nothing_for_a_person(
    repinning, capsys, monkeypatch, first
) -> None:
    """``repin`` stopped in Guard 3, told not to run it, or red in it: each later one has
    the same test file due and still counts the reason left at ``TODO``. The one whose
    Guard 3 needs no one moves MAIN_BASE."""
    repo = repinning.clone("pr_merged")
    ran: list[list[str]] = []

    def base() -> str:
        return (repo / _R_DATA).read_text(encoding="utf-8").split('"')[1]

    def stopped(*_args):
        raise KeyboardInterrupt

    monkeypatch.setattr(gr, "_guard3", stopped if first == "stopped" else lambda *_a: (["red"], 1))
    if first == "stopped":
        with pytest.raises(KeyboardInterrupt):
            _repin(repo, _r_data(base()), capsys, "4")
        capsys.readouterr()
    else:
        _repin(repo, _r_data(base()), capsys, "4" if first == "red" else None)
    assert base() == repinning.r0[:12]

    def green(_g, _data, files, *_args):
        ran.append(files)
        return [], 0

    monkeypatch.setattr(gr, "_guard3", green)
    code, out = _repin(repo, _r_data(base()), capsys, "4")
    assert ran == [["test/test_m.py"]]
    assert code == 1 and "1 item(s) need a person" in out, out
    assert "todo   kiro_crew.m:s (shaped): its reason is not written yet" in out, out
    assert f"MAIN_BASE {repinning.r0[:12]} -> {repinning.r1[:12]}" in out, out
    assert base() == repinning.r1[:12]


def test_d6_repin_of_a_clean_merge_of_main_needs_no_one(repinning, capsys) -> None:
    repo = repinning.clone("pr_clean", None, "main_clean")
    code, out = _repin(repo, _r_data(repinning.r0), capsys)
    assert code == 0 and "1 moved only with main's edit" in out, out
    assert "nothing needs a person" in out, out


def test_d6_repin_adds_an_ungated_row_for_a_new_edit_of_a_main_function(repinning, capsys) -> None:
    code, out = _repin(repinning.clone("pr_merged_k"), _r_data(repinning.r0), capsys)
    assert code == 1 and f"new    kiro_crew.m:k (ungated): {g.TODO_REASON}" in out, out


def test_d6_repin_where_no_main_is_named_refuses_and_once_landed_has_nothing_to_do(
    repinning, landing, capsys
) -> None:
    code, out = _repin(repinning.clone("pr", 1), _r_data(repinning.r0), capsys)
    assert code == 2 and "not named here" in out and gm.SPEC in out, out
    repo = landing.clone("seam_edit", 2)
    code = gr.repin(g, _r_data(landing.m0), repo, repo / gm.ROWS_FILE, repo / _R_DATA, None)
    out = capsys.readouterr().out
    assert code == 0 and "nothing to re-pin, landed:" in out, out


def test_repin_is_red_on_a_row_whose_function_is_gone(repinning, capsys, monkeypatch) -> None:
    """The old row stays, and ``off-projection`` calls it stale on the next run."""
    repo = repinning.clone("pr_merged")
    monkeypatch.setattr(gr, "_guard3", lambda *_a: ([], 0))
    data = _r_data(repinning.r0)
    _repin(repo, data, capsys, "4")
    data.SWITCH_SEAMS = frozenset({*data.SWITCH_SEAMS, ("kiro_crew.m", "renamed_away")})
    rows = g.read_rows(repo / gm.ROWS_FILE)
    rows[("kiro_crew.m", "s")].reason = "ruled again"
    g.write_rows(rows, repo / gm.ROWS_FILE)
    code, out = _repin(repo, data, capsys)
    assert "skip   kiro_crew.m:renamed_away: function not found" in out, out
    assert code == 1 and "1 item(s) need a person" in out, out


def test_pin_with_a_root_writes_that_checkouts_rows(repinning, monkeypatch, capsys) -> None:
    repo = repinning.clone("pr_merged_k")
    here = repo.parent / "invoking.tsv"
    before = (repo / gm.ROWS_FILE).read_text(encoding="utf-8")
    here.write_text(before, encoding="utf-8")
    monkeypatch.setattr(g._projection_cli.__globals__["read_rows"], "__defaults__", (here,))
    monkeypatch.setattr(g._projection_cli.__globals__["write_rows"], "__defaults__", (here,))
    asked: list[Path] = []
    data = SimpleNamespace(**{**vars(_r_data(repinning.r0)), "FILE_LANE": {}})
    monkeypatch.setattr(g, "load_data", lambda path=None: asked.append(path) or data)
    monkeypatch.setattr(g, "fabric_predicate", lambda _data: lambda _module: False)
    code = g.main(["pin", "--root", str(repo), "--main", repinning.r0])
    assert code == 0, capsys.readouterr().out
    assert asked == [repo / "test/runtime_fabric_guard_data.py"]
    assert here.read_text(encoding="utf-8") == before
    assert (repo / gm.ROWS_FILE).read_text(encoding="utf-8") != before

"""The shell half of ``review_rounds.py``, and how the two GPT workflows wire it.

``test_review_rounds.py`` covers the decisions. This file runs the sourced shell helpers
with a stand-in model call and a stand-in ``gh``, and pins the steps of both lanes.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from ai_review_workflows_helpers import _workflow
from test_review_rounds import run_rounds
from yaml_helpers import load_yaml_text

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / ".github" / "scripts"
PROMPTS = ROOT / ".github" / "review-prompts"
LANES = {"codex-review.yml": "codex-review", "fork-gpt-review.yml": "gpt-review"}
MARKER = "<!-- codex-ai-review -->"

needs_bash = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None or shutil.which("git") is None,
    reason="the review scripts run on the Linux runner; needs bash and git",
)


def _git_version() -> tuple[int, int]:
    if shutil.which("git") is None:
        return 0, 0
    said = subprocess.run(
        ["git", "--version"], capture_output=True, encoding="utf-8", timeout=FALLBACK_TIMEOUT_SECS
    ).stdout
    found = re.search(r"(\d+)\.(\d+)", said)
    return (int(found[1]), int(found[2])) if found else (0, 0)


needs_git_delta = pytest.mark.skipif(
    _git_version() < (2, 41),
    reason="git < 2.41 has no --attr-source, so every review is a first one",
)


def _steps(workflow: str) -> list[dict]:
    jobs = load_yaml_text(_workflow(workflow))["jobs"]
    found = [j["steps"] for j in jobs.values() if any(s.get("id") == "round" for s in j["steps"])]
    assert len(found) == 1, workflow
    return found[0]


def _bash(script: str, cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    # The host's `python3` may be a version-manager shim that answers in one project only.
    python = f'python3() {{ {shlex.quote(sys.executable)} "$@"; }}'
    return subprocess.run(
        ["bash", "-c", f"set -uo pipefail\n{python}\n{script}"],
        cwd=cwd,
        env={**os.environ, **env},
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@pytest.fixture()
def staged(tmp_path: Path) -> Path:
    """The directory the planning step stages the scripts and prompts into."""
    out = tmp_path / "round"
    out.mkdir()
    for source in (
        *(SCRIPTS / n for n in ("review_rounds.py", "gpt-discovery.sh", "review-round.sh")),
        SCRIPTS / "review-merge-base.sh",
        *(PROMPTS / f"gpt-{n}.md" for n in ("first-review", "re-review", "review-lenses")),
    ):
        shutil.copy(source, out / source.name)
    return out


# --- the wide discovery ---

#: Stands in for each lane's ``gpt_call LABEL OUT LOG WALL COMMAND... PROMPT``.
_GPT_CALL = """
gpt_call() {
  local label="$1" out="$2" log="$3"
  echo "$label" >> calls
  printf '%s' "${@: -1}" > "prompt-${label#pass 1.}"
  case " $DEAD " in *" ${label#pass 1.} "*) { seq 2000; cat "why-${label#pass 1.}" || echo "stream lost"; } > "$log"; return 1 ;; esac
  printf 'BLOCKING -- src/%s.py:1 -- defect %s\\nTrigger: t\\nOutcome: o\\nAnchor: defect\\n' \
    "${label#pass 1.}" "${label#pass 1.}" > "$out"
}
export GPT_MODELS_USED="$PWD/used"; : > used; echo BASE > base.md
. round/gpt-discovery.sh
gpt_discover round found.md log.txt base.md codex exec; echo "rc=$?"
"""


def _discover(staged: Path, dead: str = "") -> subprocess.CompletedProcess[str]:
    return _bash(_GPT_CALL, staged.parent, DEAD=dead)


@needs_bash
def test_eight_passes_in_two_waves_become_one_candidate_list(staged: Path) -> None:
    done = _discover(staged)
    assert "rc=0" in done.stdout, done.stdout + done.stderr
    calls = (staged.parent / "calls").read_text("utf-8").split("\n")[:-1]
    assert sorted(calls) == [f"pass 1.{n}" for n in range(1, 9)]
    assert {c[-1] for c in calls[:4]} == {"1", "2", "3", "4"}, "the second wave starts last"
    found = (staged.parent / "found.md").read_text("utf-8")
    assert all(f"defect {n}" in found for n in range(1, 9))
    prompts = [(staged.parent / f"prompt-{n}").read_text("utf-8") for n in range(1, 9)]
    assert all(p.startswith("BASE") for p in prompts) and len(set(prompts)) == 8
    assert "defect 3" in prompts[4] and "defect 3" not in prompts[0]


@needs_bash
@pytest.mark.parametrize(("dead", "rc"), [("2 7", 0), ("2 5 7", 1)])
def test_a_discovery_with_under_six_answers_is_incomplete(staged: Path, dead: str, rc: int) -> None:
    done = _discover(staged, dead)
    assert f"rc={rc}" in done.stdout, done.stdout + done.stderr
    calls = (staged.parent / "calls").read_text("utf-8")
    assert all(calls.count(f"pass 1.{n}\n") == 2 for n in dead.split()), "one retry each"
    assert calls.count("pass 1.1\n") == 1
    assert (staged.parent / "found.md").exists() is (rc == 0)
    assert "stream lost" in (staged.parent / "log.txt").read_text("utf-8")


@needs_bash
def test_a_refused_pass_is_seen_behind_the_ones_that_failed_after_it(staged: Path) -> None:
    refusal = "ERROR: This request has been flagged for potentially high-risk cyber activity"
    assert all(refusal in _workflow(name) for name in LANES)
    (staged.parent / "why-1").write_text(f"{refusal}. {'More text. ' * 20}\n", encoding="utf-8")
    assert "rc=1" in _discover(staged, "1 2 3 4 5 6 7 8").stdout
    searched = (staged.parent / "log.txt").read_bytes()[-4000:].decode()
    assert any(line.startswith(refusal) for line in searched.splitlines())


# --- planning against a real repository ---


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _commit(repo: Path, name: str, text: str) -> str:
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def pull(tmp_path: Path) -> dict[str, str]:
    """A base that moved, and one change on the old base and again on the new one."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main", "--object-format=sha1")
    old_base = _commit(repo, "a.txt", "".join(f"line {n}\n" for n in range(40)))
    old = _commit(repo, "b.txt", "one\ntwo\n")
    _git(repo, "checkout", "-q", old_base)
    base = _commit(repo, "c.txt", "someone else's work\n")
    rebased = _commit(repo, "b.txt", "one\ntwo\n")
    _git(repo, "remote", "add", "origin", str(repo))
    return dict(repo=str(repo), old_base=old_base, base=base, old=old, rebased=rebased)


def _plan(staged: Path, pull: dict[str, str], comments: list[dict], **env: str):
    """Run ``round_plan`` as the step does, with ``gh`` answering from *comments*."""
    tools = staged.parent / "bin"
    tools.mkdir(exist_ok=True)
    (staged.parent / "gh.json").write_text(json.dumps([comments]), encoding="utf-8")
    (tools / "gh").write_text(
        '#!/bin/sh\n[ -z "$GH_FAILS" ] || exit 1\ncase "$2" in\n'
        '*/compare/*) p="${2##*/compare/}"; p="${p%%\\?*}"; git merge-base "${p%%...*}" "${p##*...}" ;;\n'
        f'*) cat "{staged.parent}/gh.json" ;;\nesac\n',
        encoding="utf-8",
    )
    (tools / "gh").chmod(0o755)
    outputs = staged.parent / "outputs"
    outputs.write_text("", encoding="utf-8")
    done = _bash(
        f'. "{staged}/review-round.sh"; sleep() {{ :; }}\n'
        f'round_plan "{staged}" gpt "{MARKER}" /dev/null; echo "rc=$?"',
        Path(pull["repo"]),
        PATH=f"{tools}{os.pathsep}{os.environ['PATH']}",
        GITHUB_OUTPUT=str(outputs),
        **{
            **dict(REPO="o/r", GH_TOKEN="x", PR="1", BASE_SHA=pull["base"], HEAD=pull["rebased"]),
            **dict(RANGE=f"{pull['base']}..{pull['rebased']}", GH_FAILS="", HUMAN_OVERRIDE=""),
            **env,
        },
    )
    rows = (row.partition("=") for row in outputs.read_text("utf-8").splitlines())
    return done, {key: value for key, _, value in rows}


def _passed(staged: Path, fork: str, head: str, login: str = "github-actions[bot]") -> dict:
    """The lane's own comment for a review of *fork*..*head* that left nothing open."""
    old = staged.parent / "old-round"
    old.mkdir(exist_ok=True)
    files = {"none.json": "[]", "x.patch": "", "pass.md": f"No findings.\n[GPT-REVIEWED] {head}\n"}
    for name, text in files.items():
        (old / name).write_text(text, encoding="utf-8")
    none, patch, review = (str(old / name) for name in files)
    common = ("--marker", MARKER, "--head", head, "--comments", none, "--out", str(old))
    run_rounds("plan", *common, "--fork", fork, "--patch", patch, "--intent", os.devnull)
    line = run_rounds("record", *common, "--review", review, "--outcome", "clear").strip()
    assert line.startswith("<!-- ai-review-round"), line
    return dict(id=7, user=dict(login=login), body=f"{MARKER}\n{line}\n## GPT")


@needs_bash
def test_the_first_push_is_a_first_review(staged: Path, pull: dict[str, str]) -> None:
    done, outputs = _plan(staged, pull, [])
    assert "rc=0" in done.stdout, done.stdout + done.stderr
    assert (outputs["mode"], outputs["wide"]) == ("first", "true")


@needs_bash
@needs_git_delta
def test_a_rebase_after_a_pass_reads_nothing(staged: Path, pull: dict[str, str]) -> None:
    done, outputs = _plan(staged, pull, [_passed(staged, pull["old_base"], pull["old"])])
    assert outputs["mode"] == "carry", done.stdout + done.stderr


@needs_bash
@needs_git_delta
def test_a_new_target_branch_adds_the_commits_between(staged: Path, pull: dict[str, str]) -> None:
    """A stacked pull request that moves onto main now holds its parent's commits too."""
    seen = _passed(staged, pull["base"], pull["rebased"])
    _, outputs = _plan(staged, pull, [seen], RANGE=f"{pull['old_base']}..{pull['rebased']}")
    assert outputs["mode"] == "delta"
    assert "someone else's work" in (staged / "delta.diff").read_text("utf-8")


@needs_bash
@needs_git_delta
def test_a_branch_behind_its_base_shows_only_its_own_changes(
    staged: Path, pull: dict[str, str]
) -> None:
    """The checkout is GitHub's merge commit, so the range starts at the tip of the base."""
    _git(Path(pull["repo"]), "checkout", "-q", pull["base"])
    _git(Path(pull["repo"]), "merge", "-q", "--no-ff", "-m", "merge", pull["old"])
    env = dict(RANGE=f"{pull['base']}..HEAD", HEAD=pull["old"])
    _plan(staged, pull, [], **env)
    fork = json.loads((staged / "plan.json").read_text("utf-8"))["fork"]
    assert fork == pull["old_base"]
    done, outputs = _plan(staged, pull, [_passed(staged, fork, pull["old"])], **env)
    assert outputs["mode"] == "carry", done.stdout


_SAME = "if x:\n  one\n  two\n  three\n  run\n\n"
_GUARDED = _SAME.replace("  run\n", "  guard\n  run\n")


@needs_bash
@needs_git_delta
@pytest.mark.parametrize(
    ("before", "reviewed", "base", "now", "places"),
    [
        (_SAME * 9, _SAME * 8 + _GUARDED, "top\n" * 30 + _SAME * 9, None, []),
        (_SAME * 9, _GUARDED + _SAME * 8, _SAME * 9, _SAME * 8 + _GUARDED, [5, 53]),
        ("a\nb\nc\n", "a\nmine\nc\n", "a\ntheirs\nc\n", "a\nboth\nc\n", [2, 2, 2, 2, 2, 2]),
        ("a\n", "a\nb\n", "a\n", "a\nb\r\n", [2, 2]),
        ("a\n", "a\nb\n", "a\n", "a\nb", [2, 2]),
        ("a\n", "a\nb\n", "a\n", "a\n", [2]),
    ],
    ids=["base-moved", "moved-to-a-twin", "conflict", "crlf", "no-final-newline", "taken-back"],
)
def test_git_says_what_the_author_changed(
    staged: Path, tmp_path: Path, before: str, reviewed: str, base: str, now: str, places: list
) -> None:
    repo = tmp_path / "work"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main", "--object-format=sha1")
    _git(repo, "remote", "add", "origin", str(repo))
    fork = _commit(repo, "f.txt", before)
    head = _commit(repo, "f.txt", reviewed)
    _git(repo, "checkout", "-q", fork)
    tip = _commit(repo, "f.txt", base)
    if now is None:
        _git(repo, "cherry-pick", head)
    after = _git(repo, "rev-parse", "HEAD") if now is None else _commit(repo, "f.txt", now)
    seen = [_passed(staged, fork, head)]
    env = dict(BASE_SHA=tip, HEAD=after, RANGE=f"{tip}..{after}")
    done, outputs = _plan(staged, dict(repo=str(repo), base=tip, rebased=after), seen, **env)
    assert outputs["mode"] == ("delta" if places else "carry"), done.stdout + done.stderr
    ranges = json.loads((staged / "plan.json").read_text("utf-8"))["ranges"]
    assert ranges == ({"f.txt": places} if places else {})


def _tree(repo: Path, start: str, files: dict[str, str]) -> str:
    """A commit on *start* that holds exactly *files*."""
    _git(repo, "checkout", "-q", start)
    _git(repo, "rm", "-q", "-r", "--ignore-unmatch", ".")
    for name, text in files.items():
        (repo / name).write_text(text, encoding="utf-8")
    return _commit(repo, "same.txt", "x\n")


def _after_a_conflict(
    staged: Path, tmp_path: Path, fork: dict, reviewed: dict, base: dict, now: dict
):
    """Plan the round after a pass of *reviewed*, with the change now *now* on *base*."""
    repo = tmp_path / "work"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main", "--object-format=sha1")
    _git(repo, "remote", "add", "origin", str(repo))
    first = _commit(repo, "same.txt", "x\n")
    start = _tree(repo, first, fork)
    head = _tree(repo, start, reviewed)
    tip = _tree(repo, start, base)
    after = _tree(repo, tip, now)
    env = dict(BASE_SHA=tip, HEAD=after, RANGE=f"{tip}..{after}")
    pull = dict(repo=str(repo), base=tip, rebased=after)
    return _plan(staged, pull, [_passed(staged, start, head)], **env)


_OLD, _MINE, _THEIRS = "a\nb\nc\n", "a\nmine\nc\n", "a\ntheirs\nc\n"
_TYPE = "CONFLICT (draft): notes"
_LONG = "".join(f"line {n}\n" for n in range(20))


@needs_bash
@needs_git_delta
@pytest.mark.parametrize(
    ("fork", "reviewed", "base", "now", "shown"),
    [
        ({"f": _OLD}, {"f": _MINE}, {}, {"f": _MINE}, {"f": "+a\n+mine\n+c"}),
        ({"f g": _OLD}, {"f g": _MINE}, {}, {"f g": _MINE}, {"f g": "+a\n+mine\n+c"}),
        ({"f\tg": _OLD}, {"f\tg": _MINE}, {}, {"f\tg": _MINE}, {r"f\tg": "+a\n+mine\n+c"}),
        ({_TYPE: _OLD}, {_TYPE: _MINE}, {}, {_TYPE: _MINE}, {_TYPE: "+a\n+mine\n+c"}),
        ({"f": _OLD}, {"f": _MINE}, {}, {}, {}),
        ({"f": _OLD}, {}, {"f": _THEIRS}, {}, {"f": "-a\n-theirs\n-c"}),
        ({"f": _OLD}, {}, {"f": _THEIRS}, {"f": _THEIRS}, {}),
        (
            {"f": _LONG},
            {"f": _LONG + "mine\n"},
            {},
            {"g": _LONG + "more\n"},
            {"g": "+" + _LONG.replace("\n", "\n+") + "more"},
        ),
        (
            {"f": _OLD, "t": _OLD},
            {"f": _MINE, "t": _MINE},
            {"t": _THEIRS},
            {"f": _MINE, "t": _MINE},
            {"f": "+a\n+mine\n+c", "t": "-theirs"},
        ),
    ],
    ids=[
        *(
            "base-deleted",
            "a-space",
            "a-tab",
            "a-name-like-a-conflict",
            "base-deleted-and-taken",
            "author-deleted",
        ),
        *("author-deleted-and-base-taken", "base-deleted-then-renamed", "with-a-text-conflict"),
    ],
)
def test_a_deleted_file_is_compared_with_the_base(
    staged: Path, tmp_path: Path, fork: dict, reviewed: dict, base: dict, now: dict, shown: dict
) -> None:
    done, outputs = _after_a_conflict(staged, tmp_path, fork, reviewed, base, now)
    assert outputs["mode"] == ("delta" if shown else "carry"), done.stdout + done.stderr
    ranges = json.loads((staged / "plan.json").read_text("utf-8"))["ranges"]
    assert set(ranges) == set(shown)
    delta = (staged / "delta.patch").read_text("utf-8")
    assert all(lines in delta for lines in shown.values()), delta


@needs_bash
@needs_git_delta
def test_a_rename_conflict_is_no_carry(staged: Path, tmp_path: Path) -> None:
    """Git keeps the renamed file, so the comparison alone would say nothing changed."""
    mine = {"g": _LONG + "mine\n"}
    done, outputs = _after_a_conflict(staged, tmp_path, {"f": _LONG}, mine, {}, mine)
    assert outputs["mode"] == "first" and "::warning::" in done.stdout, done.stdout + done.stderr


@needs_bash
def test_a_memory_line_someone_else_posted_is_ignored(staged: Path, pull: dict[str, str]) -> None:
    _, outputs = _plan(
        staged, pull, [_passed(staged, pull["old_base"], pull["old"], login="author")]
    )
    assert outputs["mode"] == "first"


@needs_bash
def test_a_reviewed_commit_that_is_gone_gives_a_first_review(
    staged: Path, pull: dict[str, str]
) -> None:
    done, outputs = _plan(staged, pull, [_passed(staged, pull["old_base"], "d" * 40)])
    assert outputs["mode"] == "first" and "::warning::" in done.stdout


@needs_bash
def test_comments_that_cannot_be_read_fail_the_step(staged: Path, pull: dict[str, str]) -> None:
    done, outputs = _plan(staged, pull, [], GH_FAILS="1")
    assert "rc=1" in done.stdout and not outputs


@needs_bash
def test_an_override_plans_nothing_and_keeps_the_memory(staged: Path, pull: dict[str, str]) -> None:
    done, outputs = _plan(
        staged, pull, [_passed(staged, pull["old_base"], pull["old"])], HUMAN_OVERRIDE="true"
    )
    assert "rc=0" in done.stdout and not outputs
    assert len(json.loads((staged / "comments.json").read_text("utf-8"))[0]) == 1


# --- the wiring of both lanes ---


@pytest.mark.parametrize("workflow", LANES)
class TestBothLanesUseTheRounds:
    def test_the_scripts_and_prompts_come_from_the_base_commit(self, workflow: str) -> None:
        step = next(s for s in _steps(workflow) if s.get("id") == "round")
        assert 'git show "$BASE_SHA:.github/$f"' in step["run"]
        for name in (
            *("review_rounds.py", "gpt-discovery.sh", "review-merge-base.sh"),
            "scope_redact.py",
        ):
            assert name in step["run"]
        assert "continue-on-error" not in step

    def test_a_carried_verdict_runs_no_model_and_says_so_in_a_script(self, workflow: str) -> None:
        steps = _steps(workflow)
        for step in steps:
            if "discovery pass" in str(step.get("name")) or "falsification pass" in str(
                step.get("name")
            ):
                assert "steps.round.outputs.mode != 'carry'" in step["if"], step["name"]
        carry = next(s for s in steps if str(s.get("name")).startswith("Carry the earlier"))
        assert "steps.round.outputs.mode == 'carry'" in carry["if"]
        assert "review_rounds.py" in carry["run"] and "codex exec" not in carry["run"]

    def test_the_script_sorts_the_items_before_the_gate_reads_them(self, workflow: str) -> None:
        run = next(s["run"] for s in _steps(workflow) if s.get("id") == "gpt_pass2")
        assert run.index("codex-review-output.md") < run.index("review_rounds.py")
        assert run.index("scope_redact.py") < run.index("classify --lane gpt")
        assert run.index("classify --lane gpt") < run.index("--- block substantiation")

    def test_every_comment_the_lane_writes_carries_the_memory(self, workflow: str) -> None:
        run = next(s["run"] for s in _steps(workflow) if "record --lane gpt" in s.get("run", ""))
        assert run.count('[ -z "$state" ] || echo "$state"') == run.count('echo "$MARKER"') >= 1


def test_both_lanes_run_the_same_round_commands() -> None:
    def calls(workflow: str) -> list[str]:
        text = "\n".join(s.get("run", "") for s in _steps(workflow))
        return [line.strip() for line in text.splitlines() if "review_rounds.py" in line]

    one, two = (calls(name) for name in LANES)
    assert len(one) == len(two) >= 6

"""The memory of the Opus, Design and First Principles lanes.

``test_review_rounds.py`` covers the decisions of a lane with a list. Here each push runs
the shell helpers the workflow sources, against a real repository, with ``gh`` answering
from the comment the last push left.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from ai_review_workflows_helpers import _workflow
from test_review_rounds_shell import needs_git_delta
from yaml_helpers import load_yaml_text

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / ".github" / "scripts"
MARKERS = {
    "opus": "<!-- claude-ai-review -->",
    "design": "<!-- design-review -->",
    "first-principles": "<!-- first-principles-review -->",
}
WORKFLOWS = {
    "claude-review.yml": "opus",
    "fork-opus-review.yml": "opus",
    "design-review.yml": "design",
    "fork-design-review.yml": "design",
    "first-principles-review.yml": "first-principles",
    "fork-first-principles-review.yml": "first-principles",
}
GOAL = "fix: keep the last page\n\n## Problem\n\nThe last page is lost.\n"

needs_bash = pytest.mark.skipif(
    sys.platform == "win32" or not all(map(shutil.which, ("bash", "git", "jq"))),
    reason="the review scripts run on the Linux runner; needs bash, git and jq",
)

_PLAN = """
. round/review-round.sh; sleep() { :; }; cd repo
round_plan "$DIR" "$LANE" "$MARKER" "$DIR/../intent.txt" && round_carry "$DIR" "$LANE"
"""
_SAVE = """
. round/review-round.sh
round_save "$DIR" "$LANE" "$MARKER" "$OUTCOME" comment.md review.md
"""
_GH = """#!/bin/sh
case "$2" in
*/compare/*) p="${2##*/compare/}"; p="${p%%\\?*}"; git merge-base "${p%%...*}" "${p##*...}" ;;
*) cat "$GH_COMMENTS" ;;
esac
"""


def _lines(count: int, word: str = "line") -> str:
    return "".join(f"{word} {n}\n" for n in range(count))


class Pull:
    """A pull request and one lane on it: ``push`` is a new head and that head's run."""

    def __init__(self, tmp: Path, lane: str) -> None:
        self.tmp, self.lane, self.marker = tmp, lane, MARKERS[lane]
        self.round, self.repo, self.text = tmp / "round", tmp / "repo", GOAL
        self.comment = ""
        for folder in (self.repo, tmp / "bin"):
            folder.mkdir()
        (tmp / "bin" / "gh").write_text(_GH, encoding="utf-8")
        (tmp / "bin" / "gh").chmod(0o755)
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", str(self.repo))
        self.base = self.commit({"base.txt": "base\n"})
        self.files: dict[str, str | bytes] = {"a.py": _lines(20)}

    def bash(self, script: str, **env: str) -> str:
        # The host's `python3` may be a version-manager shim that answers in one project only.
        python = f'python3() {{ {shlex.quote(sys.executable)} "$@"; }}'
        done = subprocess.run(
            ["bash", "-c", f"set -uo pipefail\n{python}\n{script}"],
            cwd=self.tmp,
            env={**os.environ, "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}"}
            | {"REPO": "o/r", "GH_TOKEN": "x", "PR": "1", "BASE_SHA": self.base}
            | {"GH_COMMENTS": str(self.tmp / "gh.json"), "GITHUB_OUTPUT": str(self.tmp / "out")}
            | {"DIR": str(self.round), "LANE": self.lane, "MARKER": self.marker}
            | env,
            capture_output=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
            + list(args),
            cwd=self.repo,
            capture_output=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def commit(self, files: dict[str, str | bytes]) -> str:
        for name, text in files.items():
            raw = text.encode() if isinstance(text, str) else text
            (self.repo / name).write_bytes(raw)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def rebase(self) -> None:
        self.git("checkout", "-q", self.base)
        self.base = self.commit({"base.txt": "base\nmore\n"})

    def plan(self, override: bool = False, **files: str) -> str:
        """The round step on a new head; returns its mode."""
        self.files |= {f"{name}.py": text for name, text in files.items()}
        self.git("checkout", "-q", self.base)
        self.head = self.commit(self.files)
        shutil.rmtree(self.round, ignore_errors=True)
        self.round.mkdir()
        for name in ("review_rounds.py", "review-round.sh", "review-merge-base.sh"):
            shutil.copy(SCRIPTS / name, self.round / name)
        prompt = ROOT / ".github" / "review-prompts" / "opus-re-review.md"
        shutil.copy(prompt, self.round / prompt.name)
        said = [{"user": {"login": "github-actions[bot]"}, "body": self.comment}]
        (self.tmp / "gh.json").write_text(json.dumps([said]), encoding="utf-8")
        (self.tmp / "intent.txt").write_text(self.text, encoding="utf-8")
        (self.tmp / "out").write_text("", encoding="utf-8")
        self.bash(
            _PLAN,
            HEAD=self.head,
            RANGE=f"{self.base}..{self.head}",
            HUMAN_OVERRIDE=str(override).lower(),
        )
        rows = (row.partition("=") for row in (self.tmp / "out").read_text("utf-8").splitlines())
        self.outputs = {key: value for key, _, value in rows}
        return self.outputs.get("mode", "")

    def save(self, outcome: str, review: str = "", stamped: bool = True) -> str:
        """The posting step for *outcome*; returns the comment it leaves."""
        stamp = f"[{self.lane.upper()}-REVIEWED] {self.head}\n" if stamped else ""
        (self.tmp / "review.md").write_text(review, encoding="utf-8")
        body = f"{self.marker}\n## Review\n\n{review}{stamp}"
        (self.tmp / "comment.md").write_text(body, encoding="utf-8")
        self.bash(_SAVE, HEAD=self.head, OUTCOME=outcome)
        self.comment = (self.tmp / "comment.md").read_text("utf-8")
        return self.comment

    def script(self, *args: str) -> str:
        return self.bash(
            'python3 -I "$DIR/review_rounds.py" "$@"'.replace('"$@"', " ".join(args)),
            HEAD=self.head,
        )


@needs_bash
@needs_git_delta
@pytest.mark.parametrize("lane", ["design", "first-principles"])
class TestAPassStays:
    @pytest.fixture
    def pull(self, tmp_path: Path, lane: str) -> Pull:
        pull = Pull(tmp_path, lane)
        assert pull.plan() == "first"
        line = pull.save("PASS").split("\n")[1]
        assert line.startswith(f"<!-- ai-review-round v=1 lane={lane} ")
        return pull

    def test_a_small_fix_keeps_it_and_runs_no_model(self, pull: Pull) -> None:
        assert pull.plan(a=_lines(20) + "a fix\n") == "carry"
        said = json.loads(Path(pull.outputs["exec_file"]).read_text("utf-8"))["result"]
        assert said.split("\n")[0].endswith("-Verdict: PASS")
        assert f"[{pull.lane.upper()}-REVIEWED] {pull.head}" in said

    def test_a_new_goal_is_judged_and_a_new_approach_text_is_not(self, pull: Pull) -> None:
        pull.text = GOAL + "\n## What changed\n\nAnother way to say it.\n"
        assert pull.plan() == "carry"
        pull.text = GOAL.replace("The last page", "Every page")
        assert pull.plan() == "first"

    def test_many_small_pushes_add_up(self, pull: Pull) -> None:
        modes = []
        for size in (60, 120):
            modes.append(pull.plan(b=_lines(size)))
            pull.save("PASS")
        assert modes == ["carry", "first"]

    def test_a_large_change_is_read_by_its_share(self, pull: Pull) -> None:
        pull.plan(b=_lines(1000))
        pull.save("PASS")
        assert pull.plan(c=_lines(400)) == "carry"
        assert pull.plan(c=_lines(600)) == "first"

    def test_a_rewritten_line_counts_once(self, pull: Pull) -> None:
        pull.plan(b=_lines(150))
        pull.save("PASS")
        rewritten = "".join(f"new {n}\n" for n in range(100))
        assert pull.plan(b=rewritten + _lines(150).split("line 99\n")[1]) == "carry"

    def test_lines_removed_in_one_place_do_not_hide_lines_added_in_another(
        self, pull: Pull
    ) -> None:
        pull.plan(b=_lines(160))
        pull.save("PASS")
        assert pull.plan(b=_lines(80), c=_lines(80, "new")) == "first"

    def test_a_changed_binary_file_ends_it(self, pull: Pull) -> None:
        """A patch shows no line of one, so its size says nothing about the change."""
        pull.files["logo.png"] = b"\0" * 5000
        assert pull.plan() == "first"
        pull.save("PASS")
        assert pull.plan(a=_lines(20) + "a fix\n") == "carry", "the same image"
        pull.files["logo.png"] = b"\1" * 5000
        assert pull.plan() == "first"

    def test_a_text_that_quotes_a_binary_change_keeps_it(self, pull: Pull) -> None:
        quoted = "Binary files a/x and b/x differ\n"
        assert pull.plan(b=f"{quoted}after a carriage return\r{quoted}") == "carry"

    def test_a_block_is_never_carried(self, pull: Pull) -> None:
        pull.plan(b=_lines(200))
        assert "ai-review-round" not in pull.save("BLOCK")
        assert pull.plan() == "first"
        pull.rebase()
        assert pull.plan() == "first"

    def test_a_decision_by_a_person_holds_for_the_goal_it_was_given_for(self, pull: Pull) -> None:
        pull.plan(b=_lines(200))
        pull.save("BLOCK")
        assert pull.plan(override=True) == "" and not pull.outputs
        pull.save("override", stamped=False)
        pull.rebase()
        assert pull.plan(b=_lines(200) + "a fix\n") == "carry"
        assert "a person released" in pull.outputs["why"]
        pull.save("PASS")
        assert pull.plan(b=_lines(200) + _lines(150, "new")) == "first"
        pull.text = GOAL.replace("The last page", "Every page")
        assert pull.plan(b=_lines(200)) == "first"

    @pytest.mark.parametrize(("outcome", "stamped"), [("UNKNOWN", True), ("PASS", False)])
    def test_a_run_with_no_verdict_keeps_the_last_pass(
        self, pull: Pull, outcome: str, stamped: bool
    ) -> None:
        before = pull.comment.split("\n")[1]
        pull.plan(b=_lines(200))
        assert pull.save(outcome, stamped=stamped).split("\n")[1] == before


def _opus_item(line: int, trigger: str, note: str = "", anchor: str = "defect") -> str:
    return (
        f"**BLOCKING — a.py:{line}{note}**\n`code`\nTrigger: {trigger}\n"
        f"Outcome: a row is lost\nAnchor: {anchor}\nFix: x\n\n"
    )


@needs_bash
@needs_git_delta
class TestOpusListOnlyShrinks:
    @pytest.fixture
    def pull(self, tmp_path: Path) -> Pull:
        pull = Pull(tmp_path, "opus")
        assert pull.plan(a=_lines(100)) == "first"
        pull.save(
            "blocked",
            "**Two saves are lost.**\n\n"
            + _opus_item(5, "the user saves twice")
            + _opus_item(90, "the disk fills during export"),
        )
        return pull

    def _state(self, pull: Pull) -> list[str]:
        text = pull.script("prompt", "--lane opus", '--out "$DIR"', "--delta /x/delta.diff")
        return [line for line in text.splitlines() if line.startswith("[R")]

    def test_titles_that_only_name_a_place_stay_two_items(self, pull: Pull) -> None:
        assert pull.plan(a=_lines(100).replace("line 4\n", "line 4 fixed\n")) == "delta"
        assert self._state(pull) == ["[R1-1]", "[R1-2]"]

    def test_the_prompt_names_the_delta_and_the_open_items(self, pull: Pull) -> None:
        pull.plan(a=_lines(100).replace("line 4\n", "line 4 fixed\n"))
        text = pull.script("prompt", "--lane opus", '--out "$DIR"', "--delta /x/delta.diff")
        assert "`/x/delta.diff`" in text and "the disk fills during export" in text
        assert "line 4 fixed" in (pull.round / "delta.diff").read_text("utf-8")

    def _classified(self, pull: Pull, *items: str) -> str:
        review = pull.tmp / "r.md"
        text = f"**A row is lost.**\n\n{''.join(items)}[BLOCK-MERGE] {pull.head}\n"
        review.write_text(text + f"[OPUS-REVIEWED] {pull.head}\n", encoding="utf-8")
        pull.script("classify", "--lane opus", '--out "$DIR"', f'--review "{review}"')
        return review.read_text("utf-8")

    def test_another_claim_at_the_place_of_an_open_item_is_new(self, pull: Pull) -> None:
        """The item there may be fixed by an edit elsewhere, so its place vouches for nothing."""
        pull.plan(a=_lines(100).replace("line 4\n", "line 4 fixed\n"))
        assert "[BLOCK-MERGE]" not in self._classified(pull, _opus_item(92, "no room is left"))

    def test_a_new_item_next_to_a_repeated_one_does_not_block(self, pull: Pull) -> None:
        pull.plan(a=_lines(100).replace("line 4\n", "line 4 fixed\n"))
        again = _opus_item(90, "the disk fills during export")
        text = self._classified(pull, _opus_item(85, "the clock goes back"), again)
        assert again.strip() in text and "the clock goes back" not in text

    def test_new_items_on_old_code_move_and_take_the_reason_with_them(self, pull: Pull) -> None:
        pull.plan(a=_lines(100).replace("line 4\n", "line 4 fixed\n"))
        text = self._classified(pull, _opus_item(50, "the queue is empty"))
        assert text == f"No findings.\n\n[OPUS-REVIEWED] {pull.head}\n"
        shown = pull.save("clear", text)
        assert "- LATER a.py:50 -- the queue is empty" in shown
        pull.rebase()
        assert pull.plan() == "carry"


def _steps(workflow: str) -> list[dict]:
    jobs = load_yaml_text(_workflow(workflow))["jobs"]
    found = [j["steps"] for j in jobs.values() if any(s.get("id") == "round" for s in j["steps"])]
    assert len(found) == 1, workflow
    return found[0]


@pytest.mark.parametrize("workflow", WORKFLOWS)
class TestEveryLaneIsWired:
    def test_the_scripts_come_from_the_base_and_an_older_base_reviews_in_full(
        self, workflow: str
    ) -> None:
        run = next(s["run"] for s in _steps(workflow) if s.get("id") == "round")
        assert 'git show "$BASE_SHA:.github/$f"' in run
        lane = WORKFLOWS[workflow]
        assert f'round_plan "$round" {lane} "{MARKERS[lane]}"' in run
        assert run.index("grep -q '^round_carry()'") < run.index('. "$round/review-round.sh"')

    def test_a_release_by_a_person_has_a_goal_to_remember(self, workflow: str) -> None:
        steps = _steps(workflow)
        plan = next(s for s in steps if s.get("id") == "round")
        if "pr-intent.txt" not in plan["run"]:
            assert WORKFLOWS[workflow] == "opus"  # it judges the code, so it keeps no goal
            return
        assert "human_override" not in str(plan.get("if"))
        goal = next(s for s in steps if s.get("id") == "intent")
        assert goal["env"]["INTENT"] == "${{ runner.temp }}/pr-intent.txt"
        assert "human_override" not in str(goal.get("if"))
        assert steps.index(goal) < steps.index(plan)

    def test_a_carried_verdict_calls_no_model(self, workflow: str) -> None:
        steps = _steps(workflow)
        at = next(n for n, s in enumerate(steps) if s.get("id") == "round")
        calls = [s for s in steps if "claude-code-action" in str(s.get("uses"))]
        assert calls and all(steps.index(s) > at for s in calls)
        # A retry and a resume both follow a first call that ran.
        follows = ("rate_limit.outputs.retry == 'true'", "discover_done.outputs.resume == 'true'")
        first = [s for s in calls if not any(word in s["if"] for word in follows)]
        assert first
        for step in first:
            assert "steps.round.outputs.mode != 'carry'" in step["if"], step["name"]

    def test_the_carried_text_takes_the_path_of_a_models_text(self, workflow: str) -> None:
        readers = [
            s["env"]["EXEC_FILE"]
            for s in _steps(workflow)
            if "steps.round.outputs.exec_file" in str(s.get("env"))
        ]
        assert len(readers) == 1 and readers[0].startswith("${{ steps.round.outputs.exec_file ||")

    def test_the_memory_goes_in_last(self, workflow: str) -> None:
        run = next(s["run"] for s in _steps(workflow) if s.get("id") == "post")
        lines = [line.strip() for line in run.splitlines()]
        saves = [n for n, line in enumerate(lines) if line.startswith('round_save "$round" ')]
        assert saves, workflow
        assert all(f'"$round" {WORKFLOWS[workflow]} "$MARKER"' in lines[n] for n in saves)
        if "guarded_comment_upsert() {" in lines:
            assert lines[saves[-1] + 1].startswith("guarded_comment_upsert ")

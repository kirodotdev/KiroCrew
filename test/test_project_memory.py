"""``project_memory.py``: which recorded decisions and running projects a review is given."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from ai_review_workflows_helpers import _flat, _review_prompt, _workflow
from yaml_helpers import load_yaml_text

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / ".github" / "scripts"
GUIDE = ROOT / ".github" / "review-prompts" / "project-memory.md"
DECISIONS = "docs/decisions"
PROJECTS = "docs/request-for-change"
LANES = ("codex-review.yml", "fork-gpt-review.yml")

NAMED = "also named in"
SUPERSEDED = "superseded, in whole or in part, by"
TEXT = ":text on the base commit: "
PLAYS = ((1, "once"), (2, "twice"))

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _decision(title: str, says: str, head: str = "") -> str:
    return f"# {title}\n\n{head}\n## Decision\n\n{says}\n\n## Reason\n\nIt was asked for.\n"


def _project(title: str, status: str) -> str:
    return f"---\nstatus: {status}\n---\n\n# {title}\n\nThe plan.\n"


RECORDS = {
    f"{DECISIONS}/README.md": "# Decisions about the voice reply\n",
    f"{DECISIONS}/2026-01-01-voice-reply-plays-once.md": _decision(
        "A voice reply plays once", "The voice reply plays once and never repeats."
    ),
    f"{DECISIONS}/2026-01-02-voice-reply-plays-twice.md": _decision(
        "A voice reply plays twice",
        "The voice reply plays twice.",
        "Supersedes: [2026-01-01-voice-reply-plays-once.md](2026-01-01-voice-reply-plays-once.md)\n",
    ),
    f"{DECISIONS}/2026-01-03-cron-names.md": _decision(
        "A schedule keeps its name", "Renaming a schedule keeps its history."
    ),
    f"{DECISIONS}/2026-01-04-cron-colours.md": _decision(
        "A schedule has a colour",
        "Each schedule gets a colour.",
        "Supersedes: 2026-01-03-cron-names.md (only the colour half)\n",
    ),
    f"{PROJECTS}/rfc-voice.md": _project("The voice reply streams", "in-progress"),
    f"{PROJECTS}/rfc-voice-idea.md": _project("The voice reply sings", "draft"),
    f"{PROJECTS}/rfc-voice-old.md": _project("The voice reply is a file", "superseded"),
    f"{PROJECTS}/rfc-voice-done.md": _project("The voice reply has a button", "implemented"),
}


class Repo:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.round = root / "round"
        self.round.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        self.write(RECORDS)
        self.base = self.commit("records")
        for source in (SCRIPTS / "project_memory.py", SCRIPTS / "review-round.sh", GUIDE):
            shutil.copy(source, self.round / source.name)

    def git(self, *args: str) -> str:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        return subprocess.run(
            ["git", *identity, *args],
            cwd=self.root,
            capture_output=True,
            check=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        ).stdout.strip()

    def write(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")

    def commit(self, message: str) -> str:
        self.git("add", "docs")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def pick(self, intent: str, path: str = "src/notes.py") -> list[str]:
        """The records the script shows, in order."""
        (self.round / "intent.txt").write_text(intent, encoding="utf-8")
        (self.round / "current.patch").write_text(
            f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n", encoding="utf-8"
        )
        self.said = subprocess.run(
            [sys.executable, "-I", str(self.round / "project_memory.py"), "--base", self.base]
            + ["--intent", str(self.round / "intent.txt")]
            + ["--patch", str(self.round / "current.patch")]
            + ["--guide", str(self.round / GUIDE.name), "--out", str(self.round / "memory")],
            cwd=self.root,
            capture_output=True,
            check=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        ).stdout
        rows = [row for row in self.said.splitlines() if row.startswith("  `docs/")]
        return [os.path.basename(row.split("`")[1]) for row in rows]


@pytest.fixture()
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path / "repo")


def test_the_nearest_records(repo: Repo) -> None:
    """No draft, no plan that was dropped, and never the index."""
    assert repo.pick("fix: the voice reply plays again\nIt stopped.") == [
        "2026-01-02-voice-reply-plays-twice.md",
        "2026-01-01-voice-reply-plays-once.md",
        "rfc-voice.md",
        "rfc-voice-done.md",
    ]
    assert "**A voice reply plays twice** (decision)" in repo.said
    assert "The voice reply plays twice.\n" in repo.said, "the reader sees what was decided"
    assert "**The voice reply streams** (project, in-progress)" in repo.said
    assert f"`{repo.round / 'memory'}/` under the same file name" in repo.said
    assert "__" not in repo.said


def test_the_changed_paths_are_enough(repo: Repo) -> None:
    assert repo.pick("fix: it\n", "src/voice_reply.py")[0].startswith("2026-01-02-voice")


def test_a_change_near_no_record_gets_no_section(repo: Repo) -> None:
    assert repo.pick("fix: zebra\n", "src/zebra.py") == []
    assert repo.said == ""


def test_a_cited_record_comes_first_and_names_the_one_that_supersedes_it(repo: Repo) -> None:
    old, new = (f"2026-01-0{n}-voice-reply-plays-{w}.md" for n, w in PLAYS)
    assert repo.pick(f"fix: colour\nSee docs/decisions/{old}.")[0] == old
    assert f"(decision; the description cites it; {SUPERSEDED} `{new}`)" in repo.said
    assert {old, new} <= set(os.listdir(repo.round / "memory"))


ONE, BEFORE, AFTER = (f"2026-03-0{day}-kites-turn-{day}.md" for day in (2, 1, 3))


@pytest.mark.parametrize(
    ("name", "head", "says", "told"),
    [
        (AFTER, f"Supersedes: [the turn]({ONE})\n", "", SUPERSEDED),
        (AFTER, f"Supersedes: {ONE} (in part)\n", f"Not all of {ONE}.", SUPERSEDED),
        (AFTER, f"Supersedes: 2026-01-03-cron-names.md,\n  `{ONE}`\n", "", SUPERSEDED),
        (AFTER, f"Supersedes: none (`{ONE}` stands)\n", "", NAMED),
        (AFTER, f"Supersedes: 2026-01-03-cron-names.md\nRelated: {ONE}\n", "", NAMED),
        (AFTER, "", f"It replaces a clause of `../decisions/{ONE}`.", NAMED),
        (AFTER, "", f"See archive/{ONE} and {ONE}.bak.", ""),
        (BEFORE, "", f"Changed later, by {ONE}.", ""),
    ],
)
def test_the_entries_that_can_have_changed_one(
    repo: Repo, name: str, head: str, says: str, told: str
) -> None:
    """Only the `Supersedes:` line retires an entry. The reader gets the others as well."""
    repo.write(
        {
            f"{DECISIONS}/{ONE}": _decision("Kites turn", "Every kite turns."),
            f"{DECISIONS}/{name}": _decision("Kites", says or "Kites.", head),
        }
    )
    repo.base = repo.commit("kites")
    assert ONE in repo.pick(f"fix: it\n{ONE}")
    row = next(row for row in repo.said.split("\n- **") if f"`{DECISIONS}/{ONE}`" in row)
    for how in (SUPERSEDED, NAMED):
        assert (f"{how} `{name}`)" in row) == (how == told), row
    can_settle = (repo.round / "memory" / "settles.txt").read_text(encoding="utf-8").splitlines()
    assert (ONE in can_settle) == (told != SUPERSEDED)


@pytest.mark.parametrize(
    ("status", "told"), [("accepted", True), ("draft", False), ('"draft"', False)]
)
def test_a_plan_is_told_with_an_agreed_one_that_names_it(
    repo: Repo, status: str, told: bool
) -> None:
    plan = "---\nstatus: {}\nsupersedes: [{}]\n---\n# {}\n\nA bus.\n"
    repo.write(
        {
            f"{PROJECTS}/rfc-old-bus.md": plan.format("partial", "", "The old bus"),
            f"{PROJECTS}/rfc-new-bus.md": plan.format(
                status, '"rfc-old-bus.md#why"', "The new bus"
            ),
        }
    )
    repo.base = repo.commit("plans")
    repo.pick("fix: it\nfollows rfc-old-bus.md")
    assert (f"{NAMED} `rfc-new-bus.md`)" in repo.said) == told


def test_every_record_the_description_cites_is_shown(repo: Repo) -> None:
    names = [f"2026-04-{day:02}-zebra-{day}.md" for day in range(1, 13)]
    repo.write({f"{DECISIONS}/{name}": _decision(name, "Stripes.") for name in names})
    repo.base = repo.commit("zebras")
    repo.write({f"{PROJECTS}/zebra-framework.md": _project("Zebras", "draft")})
    repo.base = repo.commit("a project with a name of its own")
    assert "zebra-framework.md" in repo.pick("fix: it\nzebra-framework.md", "src/it.py")
    unknown = " ".join(f"2020-01-{day:02}-no-such-record.md" for day in range(1, 29))
    assert repo.pick(f"fix: it\n{unknown} {' '.join(names)}", "src/it.py")[:12] == names


def test_the_list_is_utf_8_on_a_pipe_with_another_encoding(repo: Repo) -> None:
    repo.pick("fix: voice reply\n")
    script = repo.round / "project_memory.py"
    args = ["--base", repo.base, "--intent", repo.round / "intent.txt"]
    args += ["--patch", repo.round / "current.patch", "--guide", repo.round / GUIDE.name]
    args += ["--out", repo.round / "memory"]
    told = subprocess.run(
        [sys.executable, "-I", "-c"]
        + [
            "import io, runpy, sys\n"
            "sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='cp1252')\n"
            "sys.argv = sys.argv[1:]\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')"
        ]
        + [str(arg) for arg in (script, *args)],
        cwd=repo.root,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert told.returncode == 0, told.stderr
    assert told.stdout.decode("utf-8") == repo.said


def test_a_pull_request_cannot_write_its_own_memory(repo: Repo) -> None:
    old = f"{DECISIONS}/2026-01-02-voice-reply-plays-twice.md"
    new = f"{DECISIONS}/2026-01-09-voice-reply-is-free.md"
    repo.write({old: _decision("A voice reply is free", "Anything goes for the voice reply.")})
    repo.write({new: _decision("A voice reply is free", "Anything goes for the voice reply.")})
    repo.commit("rewrite the record")
    said = repo.pick(f"fix: voice reply\nSee {new}")
    assert os.path.basename(new) not in said
    assert "Anything goes" not in repo.said
    kept = (repo.round / "memory" / os.path.basename(old)).read_text(encoding="utf-8")
    assert "The voice reply plays twice." in kept, "the full text is the base commit's too"


def test_the_list_stays_short(repo: Repo) -> None:
    repo.write(
        {
            f"{DECISIONS}/2026-02-{day:02}-voice-{day}.md": _decision(f"Voice {day}", "Voice.")
            for day in range(1, 29)
        }
    )
    repo.base = repo.commit("many records")
    said = repo.pick("fix: voice reply\n")
    assert len([name for name in said if name.startswith("20")]) == 10


def test_a_long_list_is_cut(repo: Repo) -> None:
    """The records the description cites stay."""
    names = [f"2026-05-01-kite-{number:03}.md" for number in range(120)]
    first, rest = names[:3], " ".join(names[3:])
    repo.write({f"{DECISIONS}/{name}": _decision(name, f"A kite. {rest}") for name in names})
    repo.base = repo.commit("kites")
    said = repo.pick(f"fix: it\n{' '.join(first)}", "src/it.py")
    assert said[:3] == first and len(said) < 3 + 10, "the 10 nearest do not all fit"
    assert len(repo.said.encode()) < 20_000 + len(GUIDE.read_bytes()) + 500


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="the review scripts run on the Linux runner; needs bash",
)
class TestRoundMemory:
    def _run(self, repo: Repo, intent: str = "round/intent.txt") -> str:
        python = f'python3() {{ {shlex.quote(sys.executable)} "$@"; }}'
        (repo.round / "current.patch").write_text("", encoding="utf-8")
        (repo.round / "intent.txt").write_text("fix: the voice reply\n", encoding="utf-8")
        done = subprocess.run(
            [
                "bash",
                "-c",
                f'set -uo pipefail\n{python}\n. round/review-round.sh\nround_memory round "{intent}"',
            ],
            cwd=repo.root,
            env={**os.environ, "BASE_SHA": repo.base, "HEAD": "HEAD"},
            capture_output=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout

    def test_a_lane_that_staged_the_script_gets_the_list(self, repo: Repo) -> None:
        assert self._run(repo) == ""
        memory = (repo.round / "memory.md").read_text(encoding="utf-8")
        assert "2026-01-02-voice-reply-plays-twice.md" in memory

    def test_a_review_runs_without_the_list_when_the_script_fails(self, repo: Repo) -> None:
        assert "::warning::" in self._run(repo, "no-such-file")
        assert not (repo.round / "memory.md").exists()

    @pytest.mark.parametrize("guide", ["", None])
    def test_a_list_without_its_guide_is_no_list(self, repo: Repo, guide: str | None) -> None:
        """The adjudicator may settle a finding by a record only when the records reached it."""
        (repo.round / GUIDE.name).unlink()
        if guide is not None:
            (repo.round / GUIDE.name).write_text(guide, encoding="utf-8")
        assert "::warning::" in self._run(repo)
        assert not (repo.round / "memory.md").exists()

    def _decided(self, repo: Repo, intent: str) -> tuple[list[str], str]:
        script = (SCRIPTS / "project_memory.py").read_text(encoding="utf-8")
        repo.write({".github/scripts/project_memory.py": script})
        repo.git("add", ".github")
        base = repo.commit("the script")
        (repo.round / "intent.txt").write_text(intent, encoding="utf-8")
        python = f'python3() {{ {shlex.quote(sys.executable)} "$@"; }}'
        # The shell of a workflow step stops at the first command that fails.
        script = f"set -euo pipefail\n{python}\n. round/review-round.sh\n"
        done = subprocess.run(
            ["bash", "-c", script + "round_decided round round/intent.txt"],
            cwd=repo.root,
            env={**os.environ, "BASE_SHA": base if intent != "no script" else repo.base},
            capture_output=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        assert done.returncode == 0, done.stderr
        lines = done.stdout.splitlines()
        copies = [line.split(TEXT) for line in lines if TEXT in line]
        assert len(copies) == sum(":status: " in line for line in lines)
        others = [line.partition(", copy: ") for line in lines if ", copy: " in line]
        copies += [[line.split(": ")[-1], copy] for line, _, copy in others]
        for path, copy in copies:
            text = subprocess.check_output(
                ["git", "show", f"{base}:{path}"], cwd=repo.root, timeout=FALLBACK_TIMEOUT_SECS
            )
            assert (repo.root / copy).read_bytes() == text, "the checkout may hold another one"
        told = [line.partition(", copy: ")[0] for line in lines if TEXT not in line]
        return told, done.stderr

    @pytest.mark.parametrize(
        ("intent", "told"),
        [
            ("[entry](docs/decisions/{0}), again {0}, 2026-01-08-never-was.md", ["{0}"]),
            ("a project, rfc-voice.md, has its own line", []),
            ("{0}x, {0}.patch, {0}-old and draft-{0} are other files", []),
            ("see _{0}_.", ["{0}"]),
            ("a wrong folder, docs/request-for-change/{0} or notes/{0}", []),
            ("another file, my_{0}", []),
            ("a full link, https://github.com/o/r/blob/main/docs/decisions/{0}#why", ["{0}"]),
            ("a hint of the template <!-- such as {0} -->", []),
            ("nothing is linked", []),
            ("", []),
        ],
    )
    def test_first_principles_is_told_which_linked_entries_the_base_carries(
        self, repo: Repo, intent: str, told: list[str]
    ) -> None:
        name = "2026-01-04-cron-colours.md"
        lines, warned = self._decided(repo, intent.format(name))
        assert lines == [f"{DECISIONS}/{path.format(name)}:status: accepted" for path in told]
        assert warned == ""

    def test_an_entry_is_told_with_every_later_one(self, repo: Repo) -> None:
        """Alone, it is evidence for a shape that a later entry took back.

        A later one has no status of its own here: the description does not link it.
        """
        old, new = (f"{DECISIONS}/2026-01-0{n}-voice-reply-plays-{w}.md" for n, w in PLAYS)
        last = f"{DECISIONS}/2026-01-09-voice-reply-is-silent.md"
        supersedes = f"Supersedes: {os.path.basename(new)}\n"
        aside, loud = (f"{DECISIONS}/2026-01-0{n}-voice-{n}.md" for n in (7, 8))
        repo.write(
            {
                last: _decision("A voice reply is silent", "No sound.", supersedes),
                aside: _decision("A voice reply has a sound", f"See {old}."),
                loud: _decision("It is loud", "Loud.", f"Supersedes: {os.path.basename(aside)}\n"),
                f"{PROJECTS}/rfc-mute.md": _project(f"Against {old}", "accepted"),
            }
        )
        repo.commit("a third entry")
        lines, _ = self._decided(repo, f"restores {old}")
        assert lines == [
            f"{old}:status: partial",
            f"{old}:{SUPERSEDED}: {new}",
            f"{old}:{SUPERSEDED}: {last}",
            f"{old}:{NAMED}: {aside}",
            f"{aside}:{SUPERSEDED}: {loud}",
            f"{old}:{NAMED}: {PROJECTS}/rfc-mute.md",
        ]
        repo.base = repo.git("rev-parse", "HEAD")
        repo.pick(f"fix: it\n{old}")
        later = ", ".join(f"`{os.path.basename(path)}`" for path in (new, last))
        beside = f"`{os.path.basename(aside)}` ({SUPERSEDED} `{os.path.basename(loud)}`)"
        assert f"{SUPERSEDED} {later}; {NAMED} {beside}, `rfc-mute.md`)" in repo.said
        names = {os.path.basename(path) for path in (new, last, aside, loud)}
        assert names <= set(os.listdir(repo.round / "memory"))

    def test_first_principles_runs_without_the_entries_when_the_script_is_gone(
        self, repo: Repo
    ) -> None:
        lines, warned = self._decided(repo, "no script")
        assert lines == [] and "::warning::" in warned

    def test_a_base_without_the_script_asks_for_nothing(self, repo: Repo) -> None:
        (repo.round / "project_memory.py").unlink()
        assert self._run(repo) == ""
        assert not (repo.round / "memory.md").exists()


@pytest.mark.parametrize("workflow", LANES)
def test_a_lane_takes_the_script_from_the_base(workflow: str) -> None:
    runs = [
        step.get("run", "")
        for job in load_yaml_text(_workflow(workflow))["jobs"].values()
        for step in job["steps"]
    ]
    staging = [run for run in runs if "scripts/project_memory.py" in run]
    assert staging, workflow
    for run in staging:
        assert "git show" in run and "BASE_SHA" in run, "never the checkout under review"
        assert "review-prompts/project-memory.md" in run
    inorder = "\n".join(runs)
    used = re.search(r"\bround_plan ", inorder)
    assert used, "the list is made"
    assert inorder.index("scripts/project_memory.py") < used.start(), "from the staged copy"


@pytest.mark.parametrize("prefix", ["", "fork-"])
def test_first_principles_judges_without_the_list(prefix: str) -> None:
    """With it, the lane passed a product shape that only a draft supports."""
    assert "project_memory.py" not in _workflow(f"{prefix}first-principles-review.yml")
    contract = _flat((GUIDE.parent / "first-principles.md").read_text(encoding="utf-8"))
    assert "or an entry under docs/decisions/ that the RFC status list names" in contract
    assert "names no non-draft RFC or decision entry that covers this shape" in contract
    # The text the lane reads, so the published digest covers what chose the entries.
    told = 'round_decided "$round" "$RUNNER_TEMP/pr-intent.txt" >> "$RUNNER_TEMP/rfc-status.txt"'
    assert told in _workflow(f"{prefix}first-principles-review.yml")


def test_the_records_are_chosen_by_the_description_the_reviewer_gets() -> None:
    """All of it: the prompt has its first 8,000 bytes, and a record can be cited past them.

    The function comes from the base commit, and an older one does not have it.
    """
    known = "! declare -F round_memory > /dev/null"
    steps = load_yaml_text(_workflow("codex-review.yml"))["jobs"]["codex-review"]["steps"]
    run = next(step["run"] for step in steps if "round_memory " in step.get("run", ""))
    read, kept, used, cut = (
        run.index(text)
        for text in (
            'raw="$(gh pr view',
            """printf '%s\\n' "$intent" > "$round/description.txt\"""",
            f'{known} || round_memory "$round" "$round/description.txt"',
            "head -c 8000 |",
        )
    )
    assert read < kept < used < cut and run.count("gh pr view") == 1
    steps = load_yaml_text(_workflow("fork-gpt-review.yml"))["jobs"]["fork-gpt-review"]["steps"]
    capture = next(step for step in steps if step.get("id") == "intent")
    assert """printf '%s' "$intent" > "$INTENT_FILE.whole\"""" in capture["run"]
    plan = next(step for step in steps if "round_plan " in step.get("run", ""))
    assert f'{known} || round_memory "$round" "$INTENT_FILE.whole"' in plan["run"]
    assert plan["env"]["INTENT_FILE"] == capture["env"]["INTENT_FILE"]


def test_the_records_that_can_settle_a_finding(repo: Repo) -> None:
    """A decision that no later one supersedes. The gate takes no other name from a ruling."""
    old, new = "2026-05-04-a-yak-is-red.md", "2026-05-05-a-yak-is-blue.md"
    repo.write(
        {
            f"{DECISIONS}/{old}": _decision("A yak is red", "Red."),
            f"{DECISIONS}/{new}": _decision("It is blue", "Blue.", f"Supersedes: {old}\n"),
            f"{PROJECTS}/rfc-yak.md": _project("Yaks", "partial"),
        }
    )
    repo.base = repo.commit("yaks")
    said = repo.pick(f"fix: it\n{old} rfc-yak.md", "src/it.py")
    assert {old, "rfc-yak.md"} <= set(said) and new not in said, "a row names it"
    names = (repo.round / "memory" / "settles.txt").read_text(encoding="utf-8").splitlines()
    assert [name for name in names if "yak" in name] == [new]


def test_the_end_of_a_long_description_counts_too(repo: Repo) -> None:
    name = "2026-05-03-a-zebra-has-stripes.md"
    repo.write({f"{DECISIONS}/{name}": _decision("A zebra has stripes", "Stripes.")})
    repo.base = repo.commit("zebra")
    assert name in repo.pick(f"fix: it\n{'A check ran. ' * 700}Zebra stripes.", "src/it.py")


def test_the_labels_of_the_description_choose_no_record(repo: Repo) -> None:
    names = [f"{DECISIONS}/2026-05-01-a-title.md", f"{DECISIONS}/2026-05-02-a-description.md"]
    repo.write({name: _decision(name[-14:-3], "Short.") for name in names})
    repo.base = repo.commit("labels")
    said = repo.pick("Title: fix: the voice reply\n\nDescription:\nIt plays twice.")
    assert said and not {os.path.basename(name) for name in names} & set(said)


def test_the_gpt_prompt_names_the_list_and_does_not_hold_it(tmp_path: Path) -> None:
    """The prompt is one command-line argument. With the list in it, a large one is refused."""
    (tmp_path / "plan.json").write_text('{"mode": "full"}', encoding="utf-8")
    command = [sys.executable, "-I", str(SCRIPTS / "review_rounds.py"), "prompt", "--lane", "gpt"]
    command += ["--out", str(tmp_path), "--delta", "delta.diff"]

    def said() -> str:
        return subprocess.run(
            command,
            capture_output=True,
            check=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        ).stdout

    assert said() == ""
    (tmp_path / "memory.md").write_text("A voice reply plays once. " * 900, encoding="utf-8")
    assert f"`{tmp_path / 'memory.md'}` in full" in said()
    assert "plays once" not in said() and len(said()) < 500


@pytest.mark.parametrize("workflow", ["claude", "fork-opus", "design", "fork-design"])
def test_a_lane_that_searches_on_its_own_gets_no_list(workflow: str) -> None:
    """Opus and Design named the broken decision as often without the list."""
    assert "project_memory.py" not in _workflow(f"{workflow}-review.yml")


@pytest.mark.parametrize("workflow", LANES)
def test_the_adjudicator_gets_the_records_the_finder_had(workflow: str) -> None:
    text = _workflow(workflow)
    assert text.count("memory.md") >= 1
    assert "MEMORY: ${{ steps.adj_input.outputs.memory }}" in text


def test_the_guide_does_not_let_a_record_hide_a_dangerous_defect() -> None:
    guide = _flat(GUIDE.read_text(encoding="utf-8"))
    assert "All of it is from the BASE commit." in guide
    assert "It is no reason to drop a security, crash or data-loss finding" in guide
    assert "adds or edits is a proposal, not a decision" in guide
    assert "An entry the pull request adds to replace the record does not change that" in guide
    assert "A `draft` project decides nothing." in guide
    assert "Judge what no record here settles exactly as you would without it." in guide
    contract = _flat(_review_prompt("gpt-block-adjudication"))
    assert "DOWNGRADE with `reason=recorded-decision:<file name of the record>`" in contract

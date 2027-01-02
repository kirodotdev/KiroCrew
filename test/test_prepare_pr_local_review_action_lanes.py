"""local_review.py's UX, First Principles, Design and Security Scope lanes.

Each lane is briefed from its own CI workflow on the base commit, runs only when that
workflow's ``id: scope`` step would run it on the diff, and the UX lane refuses a UI
diff that comes with no screenshot. Hermetic: the synthetic repo is the parity repo of
``test_prepare_pr_local_review.py`` and every ``gh`` call fails.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import test_prepare_pr_local_review as _lr
from push_guard_helpers import _git

local_review = _lr.local_review
_parity_repo_template = _lr._parity_repo_template
parity_repo = _lr.parity_repo
no_gh = _lr.no_gh
_no_model_listing = _lr._no_model_listing
pr_status_verdict = _lr._load("_pp_status_verdict_lanes", "pr_status_verdict.py")

NEW_LANES = {
    "ux": "ux-review.yml",
    "first-principles": "first-principles-review.yml",
    "design": "design-review.yml",
    "security-scope": "security-scope-review.yml",
}
#: A minimal PNG: the lanes check the file exists, not what it shows.
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16


def _commit(repo: Path, files: dict[str, bytes], message: str = "feat: touch the lanes") -> None:
    for rel, body in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)


def _assemble(repo: Path, tmp_path: Path, evidence=None):
    return local_review.assemble(
        str(repo), "main", str(tmp_path / "out"), str(tmp_path / "stage"), evidence=evidence
    )


def _wrapper_lines(workflow: str, skip: int = 0) -> list[str]:
    """The long literal lines of the ``prompt:`` blocks after the first ``skip``.

    Lines carrying a ``${{ }}`` expression or a staged ``.review-`` path are left out:
    the brief substitutes and remaps those, so they are not verbatim by design.
    """
    text = (_lr.WORKFLOWS_DIR / workflow).read_text(encoding="utf-8")
    scalars = local_review.block_scalars(text, ("prompt",))[skip:]
    assert scalars, workflow
    lines = [line for s in scalars for line in s.text.splitlines() if len(line.strip()) > 40]
    return [line for line in lines if "${{" not in line and ".review-" not in line]


def test_each_new_lane_is_briefed_from_its_own_workflow(parity_repo, tmp_path, no_gh):
    _commit(
        parity_repo,
        {
            "website/src/Pill.tsx": b"export const Pill = 1;\n",
            "src/kiro_crew/security/rule.py": b"RULE = 1\n",
            "temp-screenshots/pill.png": PNG,
        },
    )
    summary = _assemble(parity_repo, tmp_path)
    assert summary["refused"] == []
    assert set(NEW_LANES) <= set(summary["tasks"])
    lanes = {lane["name"]: lane for lane in summary["lanes"]}
    for name, workflow in NEW_LANES.items():
        assert lanes[name]["contract"] == ".github/workflows/" + workflow
        assert lanes[name]["shape"] == "action-prompts"
        assert lanes[name]["ci_model"] == "us.anthropic.claude-opus-5-5"
        brief = Path(summary["tasks"][name]).read_text(encoding="utf-8")
        # The UX blind stage, its first prompt, has a brief of its own.
        lines = _wrapper_lines(workflow, skip=1 if name == "ux" else 0)
        missing = [line for line in lines if line.strip() not in brief]
        assert not missing, (name, missing[:3])
    blind = summary["pre_tasks"]["ux"]
    blind_text = Path(blind["brief"]).read_text(encoding="utf-8")
    assert "pr.diff" not in blind_text and "authentic.patch" not in blind_text
    assert blind["reply_to"].endswith("ux-blind-read.md")
    stage = tmp_path / "stage"
    shots = (stage / "ux-screenshots.txt").read_text(encoding="utf-8").split()
    # An opaque copy of the committed blob: the blind reader learns nothing from its name.
    assert shots == [str(stage / "evidence" / "shot-01.png")]
    assert Path(shots[0]).read_bytes() == PNG
    assert (stage / "ux-screenshot-map.txt").read_text(encoding="utf-8") == (
        "shot-01.png\ttemp-screenshots/pill.png\n"
    )
    assert (stage / "authentic.patch").read_text(encoding="utf-8") == (stage / "pr.diff").read_text(
        encoding="utf-8"
    )
    assert (stage / ".review-prompts" / "first-principles.md").is_file()
    assert (stage / ".review-prompts-scope" / "security-scope.md").is_file()
    assert summary["samples"]["gpt"] == len(_lenses(parity_repo))


def _lenses(repo: Path) -> list[str]:
    """The catalog the fixture's base commit gives CI's first review."""
    path = "main:.github/review-prompts/gpt-review-lenses.md"
    catalog = "\n".join(_git(repo, "show", path).splitlines())
    return [text.strip() for text in catalog.split("\n===\n")]


def test_a_ui_diff_with_no_screenshot_refuses_only_the_ux_brief(parity_repo, tmp_path, no_gh):
    _commit(parity_repo, {"website/src/Pill.tsx": b"export const Pill = 1;\n"})
    summary = _assemble(parity_repo, tmp_path)
    assert "ux" not in summary["tasks"] and "ux" not in summary["pre_tasks"]
    assert len(summary["refused"]) == 1 and "--screenshot" in summary["refused"][0]
    assert {"gpt", "opus", "design", "first-principles"} <= set(summary["tasks"])


def test_the_cli_exits_2_for_that_refusal_and_takes_screenshot_flags(
    parity_repo, tmp_path, no_gh, capsys
):
    _commit(parity_repo, {"website/src/Pill.tsx": b"export const Pill = 1;\n"})
    base = [
        "--worktree",
        str(parity_repo),
        "--base",
        "main",
        "--json",
        "--served-models",
        _lr.SERVED_PINS,
    ]
    refused = base + ["--out-dir", str(tmp_path / "o1"), "--stage-dir", str(tmp_path / "s1")]
    assert local_review.main(refused) == local_review.EXIT_ENV
    assert "ux" not in json.loads(capsys.readouterr().out)["tasks"]
    shot = tmp_path / "shot.png"
    shot.write_bytes(PNG)
    body = tmp_path / "body.md"
    body.write_text("**Goal:** a pill that toggles off.\n", encoding="utf-8")
    given = base + ["--out-dir", str(tmp_path / "o2"), "--stage-dir", str(tmp_path / "s2")]
    given += ["--screenshot", str(shot), "--body-file", str(body)]
    assert local_review.main(given) == local_review.EXIT_OK
    assert "ux" in json.loads(capsys.readouterr().out)["tasks"]
    intent = (tmp_path / "s2" / "pr-intent.txt").read_text(encoding="utf-8")
    assert "a pill that toggles off" in intent
    copy = tmp_path / "s2" / "evidence" / "shot-01.png"
    assert (tmp_path / "s2" / "ux-screenshots.txt").read_text(encoding="utf-8") == str(copy) + "\n"


def test_lanes_whose_scope_step_skips_the_diff_get_no_brief(parity_repo, tmp_path, no_gh):
    summary = _assemble(parity_repo, tmp_path)  # the fixture commit touches changed.py only
    assert set(summary["skipped"]) == {"ux", "first-principles", "security-scope"}
    assert sorted(summary["tasks"]) == ["design", "gpt", "opus"]
    for name in summary["skipped"]:
        assert not (tmp_path / "out" / "local-review-{}.md".format(name)).exists()


def test_committed_media_is_read_from_the_head_not_the_working_tree(parity_repo, tmp_path, no_gh):
    _commit(
        parity_repo,
        {
            "website/src/Pill.tsx": b"export const Pill = 1;\n",
            "temp-screenshots/pill.png": PNG,
            "temp-screenshots/flow.mp4": b"\0\0\0\x18ftypmp42",
        },
    )
    (parity_repo / "temp-screenshots" / "pill.png").write_bytes(b"an unpushed retake")
    summary = _assemble(parity_repo, tmp_path)
    stage = tmp_path / "stage"
    assert (stage / "evidence" / "shot-01.png").read_bytes() == PNG
    assert (stage / "ux-recordings.txt").read_text(
        encoding="utf-8"
    ) == "temp-screenshots/flow.mp4\n"
    assert "recordings: 1" in (stage / "design-evidence.txt").read_text(encoding="utf-8")
    assert "ux" in summary["tasks"]


def test_the_force_label_runs_a_lane_its_paths_would_skip(parity_repo, tmp_path, monkeypatch):
    real = local_review.run

    def fake(args, cwd=None):
        if args[:3] == ["gh", "pr", "view"] and "number" in args:
            return 0, json.dumps({"number": 41}), ""
        if args[:4] == ["gh", "pr", "view", "41"] and "labels" in args:
            return 0, json.dumps({"labels": [{"name": "Security-Scope-Review"}]}), ""
        if args and args[0] == "gh":
            return 127, "", "gh: not found"
        return real(args, cwd=cwd)

    monkeypatch.setattr(local_review, "run", fake)
    summary = _assemble(parity_repo, tmp_path)
    assert "security-scope" in summary["tasks"]
    assert "security-scope" not in summary["skipped"]


def test_a_lane_model_for_a_skipped_lane_does_not_abort_the_round(parity_repo, tmp_path, no_gh):
    summary = local_review.assemble(
        str(parity_repo),
        "main",
        str(tmp_path / "out"),
        str(tmp_path / "stage"),
        lane_models={"ux": "claude-opus-5.5"},
    )
    assert "ux" in summary["skipped"] and "gpt" in summary["tasks"]


def test_a_lane_model_for_a_refused_lane_does_not_abort_the_round(parity_repo, tmp_path, no_gh):
    _commit(parity_repo, {"website/src/Pill.tsx": b"export const Pill = 1;\n"})
    summary = local_review.assemble(
        str(parity_repo),
        "main",
        str(tmp_path / "out"),
        str(tmp_path / "stage"),
        lane_models={"ux": "claude-opus-5.5"},
    )
    assert "ux" not in summary["tasks"] and "--screenshot" in summary["refused"][0]
    assert "gpt" in summary["tasks"]


def test_unreadable_labels_brief_a_lane_a_label_could_force(parity_repo, tmp_path, monkeypatch):
    real = local_review.run

    def fake(args, cwd=None):
        if args[:3] == ["gh", "pr", "view"] and "number" in args:
            return 0, json.dumps({"number": 41}), ""
        if args and args[0] == "gh":
            return 1, "", "HTTP 502: Bad Gateway"
        return real(args, cwd=cwd)

    monkeypatch.setattr(local_review, "run", fake)
    summary = _assemble(parity_repo, tmp_path)
    assert "security-scope" in summary["tasks"] and "security-scope" not in summary["skipped"]


@pytest.mark.parametrize(
    "answer, briefed",
    [
        ((1, "", "HTTP 502: Bad Gateway"), True),
        ((1, "", "no pull requests found for branch"), False),
        ((1, "", "could not determine current branch: not on any branch"), False),
    ],
    ids=["outage-briefs", "no-pr-skips", "detached-head-skips"],
)
def test_a_failed_pr_lookup_is_not_read_as_no_pr(
    parity_repo, tmp_path, monkeypatch, answer, briefed
):
    real = local_review.run

    def fake(args, cwd=None):
        if args and args[0] == "gh":
            return answer
        return real(args, cwd=cwd)

    monkeypatch.setattr(local_review, "run", fake)
    summary = _assemble(parity_repo, tmp_path)
    assert ("security-scope" in summary["tasks"]) is briefed


@pytest.mark.parametrize("flag", ["--body-file", "--screenshot"])
def test_a_missing_evidence_file_is_a_usage_error(parity_repo, tmp_path, flag):
    with pytest.raises(SystemExit) as raised:
        local_review.main(["--worktree", str(parity_repo), flag, str(tmp_path / "nope.md")])
    assert raised.value.code == 2


def test_a_write_grant_is_turned_into_a_reply_for_a_read_only_reviewer(
    parity_repo, tmp_path, no_gh
):
    _commit(parity_repo, {"src/kiro_crew/hooks.py": b"HOOK = 1\n"})
    summary = _assemble(parity_repo, tmp_path)
    brief = Path(summary["tasks"]["security-scope"]).read_text(encoding="utf-8")
    assert "You are read-only: put each file it would write in your reply" in brief
    assert "Read every repository file it names at the base" in brief
    assert (
        "__HEAD_SHA__" not in brief and "[SCOPE-REVIEWED] {}".format(summary["head_sha"]) in brief
    )
    # The wrapper sends the reviewer to the staged file, so it carries the head too.
    staged = (tmp_path / "stage" / ".review-prompts-scope" / "security-scope.md").read_text(
        encoding="utf-8"
    )
    assert "__HEAD_SHA__" not in staged and summary["head_sha"] in staged


def test_a_tests_only_diff_skips_first_principles_like_its_exclude_filter(
    parity_repo, tmp_path, no_gh
):
    _commit(parity_repo, {"src/kiro_crew/tests/test_x.py": b"X = 1\n"})
    summary = _assemble(parity_repo, tmp_path)
    assert "first-principles" in summary["skipped"]


def test_a_scope_step_with_no_readable_filter_is_a_parity_failure():
    workflow = (
        "jobs:\n  review:\n    steps:\n      - name: Decide\n        id: scope\n"
        '        run: |\n          echo surface=true >> "$GITHUB_OUTPUT"\n'
    )
    host = local_review._action.Host(vars(local_review))
    with pytest.raises(local_review.ParityError, match="neither"):
        local_review._action.scope_of(host, workflow, local_review.block_scalars(workflow), "x.yml")


def _row(name, conclusion="FAILURE", run=7):
    return {"name": name, "status": "COMPLETED", "conclusion": conclusion, "workflowRunId": run}


#: The Lint Gate annotation ci.yml's hold step writes, as read from a held head.
HELD = [
    "AI Review Hold: an AI review lane published BLOCK for this head, so the heavy jobs are "
    "held. See the job summary."
]


def test_lint_and_coverage_gate_reds_are_attributed_to_the_ai_review_hold():
    rollup = [
        _row("GPT 6.2 Review"),
        _row("Lint Gate"),
        _row("Coverage Gate"),
        _row("Backend Lint & Type Check", "SUCCESS"),
        _row("Frontend Lint", "SUCCESS"),
    ]
    seen = []
    gates = pr_status_verdict.ai_hold_gates(rollup, lambda entry: seen.append(entry) or HELD)
    assert gates == {("Lint Gate", 7), ("Coverage Gate", 7)}
    assert [e["name"] for e in seen] == ["Lint Gate"]


@pytest.mark.parametrize(
    "rollup, annotations",
    [
        ([_row("GPT 6.2 Review"), _row("Lint Gate"), _row("Backend Lint & Type Check")], HELD),
        ([_row("Design Review"), _row("Lint Gate", "TIMED_OUT")], ["The job timed out."]),
        ([_row("GPT 6.2 Review"), _row("Lint Gate")], None),
        ([_row("UX Review"), _row("Coverage Gate")], HELD),
    ],
    ids=["a-lint-job-failed", "no-hold-annotation", "annotations-unreadable", "lint-gate-green"],
)
def test_a_red_without_the_hold_annotation_is_not_attributed_to_the_hold(rollup, annotations):
    assert pr_status_verdict.ai_hold_gates(rollup, lambda entry: annotations) == set()


def test_a_coverage_gate_timeout_is_not_attributed_to_the_hold():
    rollup = [_row("GPT 6.2 Review"), _row("Lint Gate"), _row("Coverage Gate", "TIMED_OUT")]
    assert pr_status_verdict.ai_hold_gates(rollup, lambda entry: HELD) == {("Lint Gate", 7)}


def test_a_later_runs_coverage_gate_red_is_not_attributed_to_the_held_run():
    rollup = [_row("Lint Gate", run=7), _row("Coverage Gate", run=8)]
    assert pr_status_verdict.ai_hold_gates(rollup, lambda entry: HELD) == {("Lint Gate", 7)}


def test_an_evidence_only_diff_gets_the_no_image_report_not_a_refusal(parity_repo, tmp_path, no_gh):
    # The screenshot is on the base, so the branch's diff is its deletion alone.
    _git(parity_repo, "checkout", "-q", "main")
    _commit(parity_repo, {"temp-screenshots/old.png": PNG}, "docs: an old screenshot")
    _git(parity_repo, "checkout", "-q", "feature")
    _git(parity_repo, "merge", "-q", "--no-edit", "main")
    (parity_repo / "temp-screenshots" / "old.png").unlink()
    _git(parity_repo, "add", "-A")
    _git(parity_repo, "commit", "-m", "chore: drop an old screenshot")
    summary = _assemble(parity_repo, tmp_path)
    assert "ux" in summary["tasks"] and summary["refused"] == []
    assert "ux" not in summary["pre_tasks"]
    reply = (tmp_path / "stage" / "ux-blind-read.md").read_text(encoding="utf-8")
    assert reply.startswith("BLIND READ NOT PERFORMED:")


def test_a_lane_ci_hands_the_pr_text_points_its_brief_at_that_file(parity_repo, tmp_path, no_gh):
    summary = _assemble(parity_repo, tmp_path)
    brief = Path(summary["tasks"]["design"]).read_text(encoding="utf-8")
    intent_section = brief.rsplit("PR intent", 1)[1]
    assert str(tmp_path / "stage" / "pr-intent.txt") in intent_section
    assert "CI gives it none" not in intent_section


def test_an_open_prs_title_heads_the_body_draft(parity_repo, tmp_path, monkeypatch):
    real = local_review.run

    def fake(args, cwd=None):
        if args[:3] == ["gh", "pr", "view"] and "title" in args:
            return 0, "feat: the published title\n", ""
        if args and args[0] == "gh":
            return 127, "", "gh: not found"
        return real(args, cwd=cwd)

    monkeypatch.setattr(local_review, "run", fake)
    body = tmp_path / "body.md"
    body.write_text("the draft body\n", encoding="utf-8")
    evidence = local_review._action.Evidence([], str(body))
    _assemble(parity_repo, tmp_path, evidence=evidence)
    intent = (tmp_path / "stage" / "pr-intent.txt").read_text(encoding="utf-8")
    assert intent.startswith("Title: feat: the published title\n") and "the draft body" in intent


def test_each_lint_gate_run_is_judged_on_its_own_rows():
    rollup = [
        _row("Backend Lint & Type Check", run=6),
        _row("Lint Gate", "TIMED_OUT", run=6),
        _row("Lint Gate", run=7),
        _row("Coverage Gate", run=7),
    ]
    annotations = {6: ["The job timed out."], 7: HELD}
    held = pr_status_verdict.ai_hold_gates(rollup, lambda e: annotations[e["workflowRunId"]])
    assert held == {("Lint Gate", 7), ("Coverage Gate", 7)}


@pytest.mark.parametrize(
    "value, count", [(3, 3), ("3", 3), ("three", 1), (None, 1), (0, 1), (float("inf"), 1)]
)
def test_a_profile_sample_count_is_read_as_a_positive_int(value, count):
    assert local_review._action.sample_count(value) == count


def test_the_base_copy_command_keeps_the_evidence_flags(parity_repo, tmp_path, monkeypatch):
    base_sha = _lr._skill_on_base(parity_repo)
    monkeypatch.setattr(local_review, "__file__", str(_lr._older_install(tmp_path)))
    monkeypatch.setattr(local_review.tempfile, "tempdir", str(tmp_path))
    flags = ("--screenshot", "/shots/pill.png", "--body-file", "/drafts/body.md")
    hint = local_review.stale_copy_hint(str(parity_repo), base_sha, "main", flags)
    assert hint is not None
    run_line = next(line for line in hint if "local_review.py" in line and "--worktree" in line)
    base_copy = _lr.local_review.run(
        ["git", "cat-file", "blob", "{}:{}".format(base_sha, _lr.SKILL_RELPATH)],
        cwd=str(parity_repo),
    )[1]
    # This branch's base copy defines both flags, so the printed command carries both.
    assert '"--screenshot"' in base_copy and '"--body-file"' in base_copy
    for flag in flags:
        assert flag in run_line


@pytest.mark.parametrize(
    "script_text, kept, dropped",
    [
        (
            '"--screenshot" "--body-file"',
            ["--base", "main", "--screenshot", "a.png", "--body-file", "b.md"],
            [],
        ),
        ('"--body-file"', ["--base", "main", "--body-file", "b.md"], ["--screenshot"]),
        ("", ["--base", "main"], ["--body-file", "--screenshot"]),
    ],
    ids=["both-defined", "one-defined", "older-copy"],
)
def test_a_printed_rerun_forwards_only_evidence_flags_the_base_copy_defines(
    script_text, kept, dropped
):
    arguments = ["--base", "main", "--screenshot", "a.png", "--body-file", "b.md"]
    assert local_review._quoting.forwardable(arguments, script_text) == (kept, dropped)


def test_unnamed_lanes_keep_distinct_names_when_one_is_skipped(parity_repo, tmp_path, no_gh):
    _git(parity_repo, "checkout", "-q", "main")
    profile = "".join(
        '[[review.reviewers]]\ncontract = ".github/workflows/{}"\nshape = "action-prompts"\n'
        'model = "claude-opus-5.5"\n\n'.format(name)
        for name in ("ux-review.yml", "design-review.yml")
    )
    _commit(parity_repo, {".prepare-pr.toml": profile.encode("utf-8")}, "chore: a custom profile")
    _git(parity_repo, "checkout", "-q", "feature")
    _git(parity_repo, "merge", "-q", "--no-edit", "main")
    _commit(parity_repo, {"notes.txt": b"a note\n"}, "chore: a note")
    summary = _assemble(parity_repo, tmp_path)
    assert sorted(summary["skipped"]) == ["reviewer1"]
    assert sorted(summary["tasks"]) == ["reviewer2"]


def test_the_gpt_brief_numbers_the_lenses_ci_uses(parity_repo, tmp_path, no_gh):
    """Each local sample takes one lens, as each pass of CI's first review does."""
    summary = _assemble(parity_repo, tmp_path)
    brief = Path(summary["tasks"]["gpt"]).read_text(encoding="utf-8")
    lenses = [f"LENS {n}: {text}" for n, text in enumerate(_lenses(parity_repo), 1)]
    assert len(lenses) > 1 and [lens for lens in lenses if lens not in brief] == []
    assert brief.count("\nLENS ") == len(lenses)
    assert brief.index(lenses[-1]) < brief.index("FALSIFICATION PASS")
    opus = Path(summary["tasks"]["opus"]).read_text(encoding="utf-8")
    assert "LENS 1: " not in opus


def test_a_brief_names_the_recorded_decisions_near_the_change(
    parity_repo, tmp_path, no_gh, monkeypatch
):
    """The lanes that get the list in CI get it here, and it comes from the target branch's
    tip: the branch forked before the target had the script or a lane that names it."""
    _git(parity_repo, "checkout", "-q", "main")
    record = "docs/decisions/2026-01-01-a-pill-is-round.md"
    late = "2026-01-02-a-pill-is-red.md"
    text = b"# A pill is round\n\n## Decision\n\nEvery pill has round ends.\n"
    action = local_review._action
    lane = ".github/workflows/codex-review.yml"
    today = (parity_repo / lane).read_bytes()
    assert b"project_memory.py" in today
    before = today.replace(b"project_memory.py", b"absent.py")
    _commit(parity_repo, {lane: before}, "ci: a lane from before the list")
    _git(parity_repo, "checkout", "-q", "feature")
    _git(parity_repo, "merge", "-q", "--no-edit", "main")
    _commit(parity_repo, {"src/pill.py": b"ROUND = False\n"}, "feat: a square pill")
    _git(parity_repo, "checkout", "-q", "main")
    staged = {
        name: (_lr.REPO_ROOT / name).read_bytes()
        for name in (action.MEMORY_SCRIPT, action.MEMORY_GUIDE)
    }
    _commit(
        parity_repo,
        {**staged, lane: today, record: text, f"docs/decisions/{late}": text},
        "ci: pick the recorded decisions",
    )
    _git(parity_repo, "checkout", "-q", "feature")
    body = tmp_path / "body.md"
    # First Principles reads the first 8,000 bytes: an entry that is only linked later has no line.
    shot = "![a shot](shot.png)"
    body.write_text(f"{shot}Against {record}. {'A long text. ' * 700}{late}\n", encoding="utf-8")
    ran, run = [], local_review.run
    monkeypatch.setattr(
        local_review, "run", lambda args, cwd=None: ran.append(args) or run(args, cwd)
    )
    evidence = action.Evidence([], str(body))
    summary = _assemble(parity_repo, tmp_path, evidence=evidence)
    picked = next(args for args in ran if "--git" in args)
    assert Path(picked[picked.index("--git") + 1]).is_absolute(), "never one from the worktree"
    assert sum(args[:3] == ["gh", "pr", "view"] and "title" in args for args in ran) == 1
    chosen_by = (Path(summary["stage_dir"]) / "memory-intent.txt").read_text(encoding="utf-8")
    assert "[image removed]Against docs/" in chosen_by, "CI's GPT lane drops the media first"
    briefs = {n: Path(p).read_text(encoding="utf-8") for n, p in summary["tasks"].items()}
    told = {name for name, brief in briefs.items() if record in brief}
    assert told == {"gpt"}
    assert "Every pill has round ends." in briefs["gpt"]
    assert "A long text." in briefs["gpt"], "the draft that chose the records is the intent"
    assert "the description cites it" in briefs["gpt"], "the draft body, before the PR has it"
    status = (Path(summary["stage_dir"]) / "rfc-status.txt").read_text(encoding="utf-8")
    assert f"{record}:status: accepted" in status.splitlines()
    assert late in briefs["gpt"] and late not in status, "CI takes links from the text"
    kept = Path(summary["stage_dir"]) / "memory" / Path(record).name
    assert kept.read_text(encoding="utf-8").startswith("# A pill is round")


def test_a_base_that_lost_the_lenses_gets_no_brief(parity_repo, tmp_path, no_gh):
    """CI stops on the same file; a base from before the lenses does not name it."""
    _git(parity_repo, "checkout", "-q", "main")
    _git(parity_repo, "rm", "-q", ".github/review-prompts/gpt-review-lenses.md")
    _git(parity_repo, "commit", "-q", "-m", "ci: drop the lenses")
    _git(parity_repo, "checkout", "-q", "feature")
    _git(parity_repo, "rebase", "-q", "main")
    with pytest.raises(local_review.ParityError, match="gpt-review-lenses.md"):
        _assemble(parity_repo, tmp_path)
    assert (
        local_review._action.with_lenses(local_review, "a lane", "no lenses here", None) == "a lane"
    )

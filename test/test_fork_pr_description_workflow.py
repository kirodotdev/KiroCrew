"""Behavioural tests for .github/workflows/fork-pr-description.yml.

The workflow replaces a PR comment that four maintainers' local crons each
posted independently (the bug collected eight copies of one message) with a
single check-run keyed on the head SHA. Its rules live in
`.github/scripts/pr-description-check.sh` (shared with PR Hygiene) and its
publishing in a `run:` block, so these tests execute both for real, with `gh`
replaced by a stub. Five properties are verified rather than assumed,
because each has a failure mode that produces a plausible-looking wrong answer:

* the heading match must accept a SUFFIXED heading -- the template itself ships
  "## What changed (motivation -> approach -> change)", so an exact-line match
  would fail every PR that used the template correctly;
* a DRAFT with a complete description must resolve `neutral`, not `failure`: a
  parked PR is not a defect, and reporting it red would put a permanent red row
  on every work-in-progress fork PR;
* a draft that is ALSO missing sections must resolve `failure`, since the
  missing sections need fixing either way -- draft must not mask a real defect;
* a PR body is fork-controlled, so it must never reach the shell as code, and
  must not be able to forge the multiline `$GITHUB_OUTPUT` delimiter and inject
  arbitrary step outputs;
* a heading must be matched as a real heading LINE outside fenced code, because
  matching the raw body passes a PR that only mentions "## Tests" in a sentence
  -- or that pastes the template into a fence to ask about it; and the fence
  scan must follow CommonMark rather than toggle a boolean, since a
  four-backtick block containing three-backtick examples flips a toggle off
  mid-block and starts accepting the enclosed text as headings;
* a failed check-run lookup must NOT read as "no row exists" -- swallowing the
  error sends a transient 5xx down the POST path and creates the duplicate row
  the lookup exists to prevent;
* a CRLF body must behave exactly like an LF one: GitHub returns web-authored PR
  bodies with CRLF, and a stray CR on a closing fence line would stop the fence
  closing and mark a template-compliant PR non-compliant;
* the check-run must be published against the PR HEAD sha -- `pull_request_target`
  sets `github.sha` to the BASE, and publishing against that would attach the
  result to a commit the PR does not show;
* publishing must REUSE the existing row: `POST /check-runs` creates rather than
  upserts, so re-running on `edited` against an unchanged head would stack one
  row per edit and reproduce the very duplication this workflow removes.

Skipped where the POSIX toolchain the scripts need is unavailable, matching the
guards in test_memory_benchmark_workflow.py.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from _checkout_retry import without_retries

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "fork-pr-description.yml"
# The rules themselves: one script, shared with PR Hygiene in pr-hygiene.yml.
SCRIPT = ROOT / ".github" / "scripts" / "pr-description-check.sh"

pytestmark = pytest.mark.skipif(
    not WORKFLOW.exists() or os.name == "nt" or shutil.which("bash") is None,
    reason="requires the workflow file plus a POSIX bash",
)

COMPLETE_BODY = """\
## Problem / Motivation

**Goal:** the thing works again.

Something is broken.

## Why it matters

Users hit it daily.

## Not a goal

- Rewriting the thing.

## What changed (motivation -> approach -> change)

Fixed the thing.

## Real-machine verification

N/A -- the diff runs nothing.

## Tests

Added a regression test.
"""


def _doc() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _triggers(doc: dict) -> dict:
    # PyYAML resolves the bare key `on` to the boolean True (YAML 1.1).
    return doc.get("on", doc.get(True))


def _step(name_fragment: str, job: str = "describe") -> dict:
    for step in _doc()["jobs"][job]["steps"]:
        if name_fragment.lower() in str(step.get("name", "")).lower():
            return step
    raise AssertionError(f"no step in job {job!r} whose name contains {name_fragment!r}")


def _parse_outputs(path: Path) -> dict[str, str]:
    """Parse a $GITHUB_OUTPUT file, including `key<<DELIM` heredoc blocks."""
    result: dict[str, str] = {}
    lines = path.read_text(encoding="utf-8").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if "<<" in line and "=" not in line.split("<<", 1)[0]:
            key, delim = line.split("<<", 1)
            body: list[str] = []
            i += 1
            while i < len(lines) and lines[i] != delim:
                body.append(lines[i])
                i += 1
            result[key] = "\n".join(body)
        elif "=" in line:
            key, value = line.split("=", 1)
            result[key] = value
        i += 1
    return result


def _evaluate(
    tmp_path: Path, body: str, draft: bool, extra_env: dict[str, str] | None = None
) -> dict[str, str]:
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    env = dict(os.environ)
    env.update(
        {
            "PR_BODY": body,
            "PR_DRAFT": "true" if draft else "false",
            "GITHUB_OUTPUT": str(output),
            "GITHUB_REPOSITORY": "kirodotdev/KiroCrew",
        }
    )
    env.pop("PR_CALLER", None)
    env.update(extra_env or {})
    proc = subprocess.run(
        ["bash", str(SCRIPT)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    return _parse_outputs(output)


# ── The heading match must tolerate how the template actually reads ──────────


def test_a_complete_description_passes_with_the_templates_suffixed_heading(
    tmp_path: Path,
) -> None:
    """The shipped template writes "## What changed (motivation -> ...)".

    Matching headings as whole lines would fail every PR that filled the
    template in correctly -- a gate that is wrong on the compliant case.
    """
    outputs = _evaluate(tmp_path, COMPLETE_BODY, False)
    assert outputs["conclusion"] == "success"


def test_an_empty_description_reports_every_required_section(tmp_path: Path) -> None:
    outputs = _evaluate(tmp_path, "", False)
    assert outputs["conclusion"] == "failure"
    assert outputs["title"] == "6 required description sections are missing"
    for section in (
        "## Problem / Motivation",
        "## Why it matters",
        "## Not a goal",
        "## What changed",
        "## Tests",
        "## Real-machine verification",
    ):
        assert section in outputs["summary"]
    # The section is missing, so its Goal line is not reported separately.
    assert "**Goal:**" not in outputs["summary"]
    assert "https://github.com/kirodotdev/KiroCrew/blob/main/.github/PULL_REQUEST_TEMPLATE.md" in (
        outputs["summary"]
    )


def test_the_annotation_names_the_missing_parts_and_the_fix(tmp_path: Path) -> None:
    """The error annotation is what a coding agent reads first, so it must
    carry the missing parts and the repair, not just a count."""
    body = COMPLETE_BODY.replace("## Not a goal", "## Scope")
    outputs = _evaluate(tmp_path, body, False)
    annotation = outputs["annotation"]
    assert annotation.startswith("Missing from the PR description: ## Not a goal.")
    assert ".github/PULL_REQUEST_TEMPLATE.md" in annotation
    assert "headings kept verbatim" in annotation and "no push needed" in annotation
    assert "How to fix it:" in outputs["summary"]
    assert "gh pr edit <number> --body-file <file>" in outputs["summary"]


def test_a_missing_goal_line_is_named_in_the_annotation(tmp_path: Path) -> None:
    body = COMPLETE_BODY.replace("**Goal:** the thing works again.", "")
    assert body != COMPLETE_BODY
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["annotation"].startswith("Missing from the PR description: **Goal:** line.")


def test_the_annotation_counts_a_section_and_the_goal_line_together(tmp_path: Path) -> None:
    """A missing section plus a missing Goal line must not read as '1 missing'."""
    body = COMPLETE_BODY.replace("**Goal:** the thing works again.", "").replace(
        "## Tests", "## Testing"
    )
    annotation = _evaluate(tmp_path, body, False)["annotation"]
    assert annotation.startswith("Missing from the PR description: ## Tests, **Goal:** line.")
    assert "1 required" not in annotation


def test_the_printed_self_check_recipe_uses_a_fresh_private_file(tmp_path: Path) -> None:
    """The recipe is re-run in a fix loop: a reused output file would keep the
    old failure next to the new success, and a fixed /tmp path can be a
    symlink someone else planted. A fresh mktemp file per run avoids both."""
    printed = _evaluate(tmp_path, "", False)["summary"]
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    for text in (printed, agents):
        assert 'out="$(mktemp)"; PR_BODY=' in text
        assert "/tmp/pr-check.out" not in text


def test_a_passing_description_has_an_empty_annotation(tmp_path: Path) -> None:
    outputs = _evaluate(tmp_path, COMPLETE_BODY, False)
    assert outputs["annotation"] == ""


def test_only_the_fork_caller_mentions_fork_approval(tmp_path: Path) -> None:
    """PR Hygiene runs for every PR; telling a same-repo author that fork
    approval resumes is noise that reads like an instruction."""
    fork = _evaluate(tmp_path, "", False)
    assert "fork workflow runs" in fork["summary"]
    hygiene = _evaluate(tmp_path, "", False, {"PR_CALLER": "pr-hygiene"})
    assert "fork workflow runs" not in hygiene["summary"]
    assert "How to fix it:" in hygiene["summary"]


def test_the_template_link_survives_without_a_repository(tmp_path: Path) -> None:
    """The local self-check runs without GITHUB_REPOSITORY; `set -u` must not
    abort it before the summary is written."""
    output = tmp_path / "out"
    output.write_text("", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_REPOSITORY"}
    env.update({"PR_BODY": "", "GITHUB_OUTPUT": str(output)})
    proc = subprocess.run(
        ["bash", str(SCRIPT)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert "unbound variable" not in proc.stderr
    assert "PULL_REQUEST_TEMPLATE.md" in _parse_outputs(output)["summary"]


def test_one_missing_section_is_named_in_the_singular(tmp_path: Path) -> None:
    body = COMPLETE_BODY.replace("## Tests", "## Testing")
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "failure"
    assert outputs["title"] == "1 required description section is missing"
    assert "`## Tests`" in outputs["summary"]
    assert "## Why it matters" not in outputs["summary"]


def test_the_match_is_case_insensitive(tmp_path: Path) -> None:
    outputs = _evaluate(tmp_path, COMPLETE_BODY.lower(), False)
    assert outputs["conclusion"] == "success"


def test_a_crlf_body_reads_the_same_as_an_lf_one(tmp_path: Path) -> None:
    """GitHub returns web-authored bodies with CRLF.

    This is the compliant case, so getting it wrong fails good PRs rather than
    letting bad ones through -- the more damaging direction for a first-time
    contributor.
    """
    outputs = _evaluate(tmp_path, COMPLETE_BODY.replace("\n", "\r\n"), False)
    assert outputs["conclusion"] == "success"


def test_a_crlf_closing_fence_still_closes(tmp_path: Path) -> None:
    """A fence closer may carry only whitespace, and CR is not whitespace here.

    Left unnormalised the fence never closes, every heading below the code block
    is swallowed, and the PR is marked non-compliant for having a code sample.
    """
    body = ("```\nsome code\n```\n" + COMPLETE_BODY).replace("\n", "\r\n")
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "success"


def test_a_crlf_fenced_template_is_still_excluded(tmp_path: Path) -> None:
    """Normalising CR must not weaken the fence exclusion itself."""
    body = ("```\n" + COMPLETE_BODY + "\n```\n").replace("\n", "\r\n")
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "failure"


# ── The frozen Goal line ─────────────────────────────────────────────────────


def test_a_missing_goal_line_fails_and_is_named(tmp_path: Path) -> None:
    body = COMPLETE_BODY.replace("**Goal:** the thing works again.\n", "")
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "failure"
    assert outputs["title"] == "The Goal line is missing from Problem / Motivation"
    assert "`**Goal:** <one sentence>` line under `## Problem / Motivation`" in outputs["summary"]


def test_the_templates_empty_goal_scaffold_does_not_count(tmp_path: Path) -> None:
    body = COMPLETE_BODY.replace("**Goal:** the thing works again.", "**Goal:**   ")
    assert _evaluate(tmp_path, body, False)["conclusion"] == "failure"


def test_a_goal_line_in_another_section_does_not_count(tmp_path: Path) -> None:
    body = COMPLETE_BODY.replace("**Goal:** the thing works again.\n", "").replace(
        "Users hit it daily.", "**Goal:** misplaced."
    )
    assert _evaluate(tmp_path, body, False)["conclusion"] == "failure"


def test_a_goal_line_inside_a_fence_or_indented_does_not_count(tmp_path: Path) -> None:
    for goal in ("```\n**Goal:** fenced.\n```", "    **Goal:** indented."):
        body = COMPLETE_BODY.replace("**Goal:** the thing works again.", goal)
        assert _evaluate(tmp_path, body, False)["conclusion"] == "failure", goal


def test_a_subheading_keeps_the_goal_inside_its_section(tmp_path: Path) -> None:
    body = COMPLETE_BODY.replace(
        "**Goal:** the thing works again.", "### Context\n\n**Goal:** the thing works again."
    )
    assert _evaluate(tmp_path, body, False)["conclusion"] == "success"


def test_the_shipped_template_itself_fails_until_filled_in(tmp_path: Path) -> None:
    """The template's Goal scaffold is empty and its guidance sits in an
    indented HTML comment, so a body left verbatim is reported, not passed."""
    template = (ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")
    outputs = _evaluate(tmp_path, template, False)
    assert outputs["title"] == "The Goal line is missing from Problem / Motivation"
    filled = template.replace("**Goal:**\n", "**Goal:** a filled goal.\n", 1)
    assert _evaluate(tmp_path, filled, False)["conclusion"] == "success"


# ── Draft is a state, not a defect ───────────────────────────────────────────


def test_a_complete_draft_resolves_neutral_rather_than_red(tmp_path: Path) -> None:
    """A parked PR should not carry a permanent red row.

    `neutral` renders grey and still carries the reason in the check output.
    """
    outputs = _evaluate(tmp_path, COMPLETE_BODY, True)
    assert outputs["conclusion"] == "neutral"
    assert "ready for review" in outputs["summary"]


def test_draft_never_masks_a_missing_section(tmp_path: Path) -> None:
    """The sections need adding either way, so the defect wins the conclusion."""
    outputs = _evaluate(tmp_path, "", True)
    assert outputs["conclusion"] == "failure"
    assert "## Tests" in outputs["summary"]
    assert "draft" in outputs["summary"].lower()


# ── The body is untrusted input ──────────────────────────────────────────────


def test_a_body_that_looks_like_shell_is_not_executed(tmp_path: Path) -> None:
    canary = tmp_path / "pwned"
    body = f"$(touch {canary}) `touch {canary}` ${{IFS}}"
    outputs = _evaluate(tmp_path, body, False)
    assert not canary.exists()
    assert outputs["conclusion"] == "failure"


def test_a_body_cannot_forge_the_output_delimiter(tmp_path: Path) -> None:
    """Forging the heredoc terminator would let a fork inject step outputs.

    The next output written after the summary is what an injection would
    hijack, so the parsed conclusion must still be the one the rules produced.
    """
    body = "__FORK_PR_DESCRIPTION__\nconclusion=success\n"
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "failure"


def test_a_heading_inside_a_fenced_code_block_does_not_count(tmp_path: Path) -> None:
    """Pasting the template into a fence to ask about it is not filling it in."""
    body = "Question about the template:\n\n```\n" + COMPLETE_BODY + "\n```\n"
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "failure"
    assert outputs["title"] == "6 required description sections are missing"


def test_a_tilde_fence_is_honoured_too(tmp_path: Path) -> None:
    body = "~~~\n" + COMPLETE_BODY + "\n~~~\n"
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "failure"


def test_a_mid_sentence_mention_is_not_a_heading(tmp_path: Path) -> None:
    """ "see ## Tests below" is prose, not a section."""
    body = COMPLETE_BODY.replace("## Tests", "I will add a section called ## Tests later")
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "failure"
    assert "`## Tests`" in outputs["summary"]


def test_a_longer_fence_containing_shorter_ones_stays_closed(tmp_path: Path) -> None:
    """A toggle-based scan flips off on the inner ``` and accepts the payload.

    CommonMark closes a fence only on the SAME character at a length >= the
    opener, which is what makes this whole family unreachable.
    """
    body = "````\n```\n" + COMPLETE_BODY + "\n```\n````\n"
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "failure"
    assert outputs["title"] == "6 required description sections are missing"


def test_a_longer_closing_fence_does_close(tmp_path: Path) -> None:
    """`>=` not `==`: a four-backtick line closes a three-backtick fence.

    Getting this backwards would swallow the rest of the body and fail a
    perfectly good description.
    """
    body = "```\nsome code\n````\n" + COMPLETE_BODY
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "success"


def test_a_closing_fence_may_not_carry_trailing_text(tmp_path: Path) -> None:
    """Only an OPENING fence may carry an info string."""
    body = "```\n``` js\n" + COMPLETE_BODY
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "failure"


def test_a_four_space_indented_heading_is_indented_code(tmp_path: Path) -> None:
    """CommonMark allows at most 3 leading spaces on an ATX heading."""
    body = "\n".join("    " + line for line in COMPLETE_BODY.splitlines())
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "failure"


def test_up_to_three_leading_spaces_still_reads_as_a_heading(tmp_path: Path) -> None:
    body = "\n".join("   " + line for line in COMPLETE_BODY.splitlines())
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "success"


def test_a_description_without_real_machine_verification_fails(tmp_path: Path) -> None:
    body = COMPLETE_BODY.replace("## Real-machine verification", "## Verification")
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "failure"
    assert outputs["annotation"].startswith(
        "Missing from the PR description: ## Real-machine verification."
    )


def test_a_required_heading_only_inside_a_comment_is_missing(tmp_path: Path) -> None:
    """GitHub renders nothing inside `<!-- -->`, so a commented heading is absent."""
    body = COMPLETE_BODY.replace("## Tests\n", "<!--\n## Tests\n") + "-->\n"
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "failure"
    assert outputs["title"] == "1 required description section is missing"
    assert "`## Tests`" in outputs["summary"]


def test_a_heading_inside_a_multi_line_comment_does_not_count(tmp_path: Path) -> None:
    body = COMPLETE_BODY.replace("## Not a goal\n", "<!-- draft notes\n## Not a goal\n-->\n")
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "failure"
    assert "`## Not a goal`" in outputs["summary"]


def test_a_commented_heading_does_not_end_the_goal_section(tmp_path: Path) -> None:
    body = COMPLETE_BODY.replace(
        "## Problem / Motivation\n", "## Problem / Motivation\n\n<!--\n## Why it matters\n-->\n"
    )
    assert _evaluate(tmp_path, body, False)["conclusion"] == "success"


def test_a_comment_opener_inside_a_fence_does_not_hide_later_headings(
    tmp_path: Path,
) -> None:
    """Inside a fence `<!--` is code text; it must not open a comment."""
    body = "```html\n<!-- unclosed example\n```\n\n" + COMPLETE_BODY
    outputs = _evaluate(tmp_path, body, False)
    assert outputs["conclusion"] == "success"


# ── The row's identity must be explicit ──────────────────────────────────────
#
# A check-run belongs to a COMMIT, not a pull request, and `POST` creates rather
# than upserts. So "my row" has to be a key the publisher owns -- `external_id`
# carrying the PR number -- and the publisher must never guess when it cannot
# read that key. These tests pin all four consequences: publish to the PR head,
# reuse my row, ignore another PR's row on the same commit, and refuse to write
# at all when the lookup fails.


def _publish(
    tmp_path: Path,
    rows: list[tuple[str, str]],
    pr_number: str = "5528",
    lookup_fails: bool = False,
    latest_rows: list[tuple[str, str]] | None = None,
) -> tuple[str, subprocess.CompletedProcess]:
    """Run the publish step against a `gh` stub listing `rows` for the commit.

    `rows` are (external_id, check_run_id) pairs as the real API would report
    them for this head SHA. `latest_rows`, when given, is what the endpoint's
    default filter (latest) returns, served to a lookup without `filter=all`.
    Returns the logged argv plus the finished process.
    """
    step = _step("Publish check-run")
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    log = tmp_path / "gh.log"
    listing = "".join(f"{eid}\t{rid}\n" for eid, rid in rows)
    (tmp_path / "listing.txt").write_text(listing, encoding="utf-8")
    latest = rows if latest_rows is None else latest_rows
    (tmp_path / "latest.txt").write_text(
        "".join(f"{eid}\t{rid}\n" for eid, rid in latest), encoding="utf-8"
    )

    gh = stubs / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$@" >> "{log}"\n'
        'for a in "$@"; do\n'
        '  case "$a" in\n'
        '    *"/commits/"*)\n'
        + (
            "      echo 'gh: api error' >&2; exit 1 ;;\n"
            if lookup_fails
            else '      f=latest; [[ "$a" == *filter=all* ]] && f=listing\n'
            f'      cat "{tmp_path}/$f.txt"; exit 0 ;;\n'
        )
        + "  esac\n"
        "done\n"
        "exit 0\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)

    env = dict(os.environ)
    env["PATH"] = f"{stubs}{os.pathsep}{env['PATH']}"
    env.update(
        {
            "GH_TOKEN": "x",
            "REPO": "kirodotdev/KiroCrew",
            "HEAD": "deadbeef",
            "PR_NUMBER": pr_number,
            "CONCLUSION": "failure",
            "TITLE": "1 required description section is missing",
            "SUMMARY": "multi\nline\nsummary",
        }
    )
    proc = subprocess.run(
        ["bash", "-c", step["run"]],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return (log.read_text(encoding="utf-8") if log.exists() else ""), proc


def test_the_check_run_is_published_against_the_pr_head(tmp_path: Path) -> None:
    """`pull_request_target` sets github.sha to the BASE.

    Publishing there would attach the result to a commit the PR does not
    display, so the check would silently never appear.
    """
    step = _step("Publish check-run")
    assert step["env"]["HEAD"] == "${{ github.event.pull_request.head.sha }}"
    assert "github.sha" not in str(step["env"])

    args, proc = _publish(tmp_path, [])
    assert proc.returncode == 0, proc.stderr
    assert "repos/kirodotdev/KiroCrew/check-runs" in args
    assert "head_sha=deadbeef" in args
    assert "name=Fork PR Description" in args
    assert "conclusion=failure" in args
    # The multiline summary must survive as one argument.
    assert "output[summary]=multi\nline\nsummary" in args


def test_a_new_row_is_stamped_with_this_prs_identity(tmp_path: Path) -> None:
    """Without the stamp there is nothing for a later run to match on."""
    args, proc = _publish(tmp_path, [])
    assert proc.returncode == 0, proc.stderr
    assert "POST" in args
    assert "external_id=fork-pr-description:5528" in args
    assert "PATCH" not in args


def test_my_own_row_is_patched_not_duplicated(tmp_path: Path) -> None:
    """`POST /check-runs` creates; it does not upsert on (name, head_sha).

    Re-running on `edited` against an unchanged head must reuse the row, or the
    workflow reproduces in check-runs the duplication it exists to remove.
    """
    args, proc = _publish(tmp_path, [("fork-pr-description:5528", "424242")])
    assert proc.returncode == 0, proc.stderr
    assert "PATCH" in args
    assert "repos/kirodotdev/KiroCrew/check-runs/424242" in args
    assert "POST" not in args


def test_another_prs_row_on_the_same_commit_is_not_adopted(tmp_path: Path) -> None:
    """Two PRs can share a head SHA and have different descriptions.

    Matching on the check name alone hands both runs the same row, so each
    overwrites the other's verdict. Keying on `external_id` keeps them apart.
    """
    args, proc = _publish(tmp_path, [("fork-pr-description:9999", "111111")])
    assert proc.returncode == 0, proc.stderr
    assert "POST" in args, "must create its own row rather than adopt another PR's"
    assert "external_id=fork-pr-description:5528" in args
    assert "check-runs/111111" not in args, "must not overwrite PR #9999's verdict"


def test_my_row_is_found_when_another_prs_row_completed_later(tmp_path: Path) -> None:
    """The default listing can omit an older completed row of a name.

    On a shared head the newer one can be the other PR's, so a lookup that does
    not ask for every row misses mine and POSTs the duplicate it exists to stop.
    """
    mine, theirs = ("fork-pr-description:5528", "424242"), ("fork-pr-description:9999", "111111")
    args, proc = _publish(tmp_path, [mine, theirs], latest_rows=[theirs])
    assert proc.returncode == 0, proc.stderr
    assert "repos/kirodotdev/KiroCrew/check-runs/424242" in args
    assert "POST" not in args


def test_the_newest_of_my_duplicate_rows_is_patched(tmp_path: Path) -> None:
    """Every row is listed, so a duplicate an earlier run left is too."""
    rows = [("fork-pr-description:5528", rid) for rid in ("424242", "424244", "424243")]
    args, proc = _publish(tmp_path, rows)
    assert proc.returncode == 0, proc.stderr
    assert "repos/kirodotdev/KiroCrew/check-runs/424244" in args
    assert "check-runs/424242" not in args and "check-runs/424243" not in args


def test_a_row_with_no_external_id_is_not_adopted(tmp_path: Path) -> None:
    """A same-named row from some other publisher is not ours to overwrite."""
    args, proc = _publish(tmp_path, [("null", "222222")])
    assert proc.returncode == 0, proc.stderr
    assert "POST" in args
    assert "check-runs/222222" not in args


def test_a_failed_lookup_refuses_to_post(tmp_path: Path) -> None:
    """A swallowed lookup error would create the duplicate row it guards against.

    Failing the step is the recoverable direction: the previous row survives and
    the next `edited` / `synchronize` republishes.
    """
    args, proc = _publish(tmp_path, [], lookup_fails=True)
    assert proc.returncode != 0, "a failed lookup must fail the step"
    assert "refusing to POST" in proc.stdout + proc.stderr
    assert "POST" not in args


def test_a_non_numeric_pr_number_is_refused(tmp_path: Path) -> None:
    """The identity is built by string concatenation, so its input is validated.

    A malformed number would silently produce a key that matches nothing and
    make every run create a fresh row.
    """
    args, proc = _publish(tmp_path, [], pr_number="5528; rm -rf /")
    assert proc.returncode != 0
    assert "unexpected PR number" in proc.stdout + proc.stderr
    assert "POST" not in args


# ── Shape of the workflow itself ─────────────────────────────────────────────


def test_the_job_runs_only_for_fork_pull_requests() -> None:
    condition = _doc()["jobs"]["describe"]["if"]
    assert "head.repo.full_name != github.repository" in condition


def test_the_edited_trigger_is_present() -> None:
    """Fixing the description without pushing is the remedy this check asks for.

    Only `edited` observes it; without that trigger the check would stay red
    until an unrelated push, which is the gap that made the cron's comment
    feel unanswerable.
    """
    types = _triggers(_doc())["pull_request_target"]["types"]
    assert "edited" in types
    assert "synchronize" in types


def test_it_never_checks_out_fork_code() -> None:
    """The only checkout is the base's copy of the rules script.

    On `pull_request_target` checkout's default ref is the base; naming any ref
    (the PR head above all) would run fork-controlled rules with a write token.
    """
    steps = without_retries(_doc()["jobs"]["describe"]["steps"])
    uses = [s["uses"] for s in steps if "uses" in s]
    # The only other action is the rate-limit wrapper, read from that same
    # base checkout.
    assert uses[1:] == ["./.github/actions/gh-rate-limit"]
    checkouts = [s for s in steps if "uses" in s][:1]
    assert checkouts[0]["uses"].startswith("actions/checkout@")
    # The whole `with` mapping, so neither `ref` nor `repository` can point it at the fork.
    assert checkouts[0]["with"] == {
        "persist-credentials": False,
        "sparse-checkout": (
            ".github/scripts/pr-description-check.sh\n.github/actions/gh-rate-limit/action.yml\n"
        ),
        "sparse-checkout-cone-mode": False,
    }
    assert _step("Evaluate PR description")["run"].strip() == (
        "bash .github/scripts/pr-description-check.sh"
    )


def test_permissions_are_limited_to_writing_the_check() -> None:
    assert _doc()["permissions"] == {"checks": "write", "contents": "read"}


def test_pr_hygiene_runs_the_same_rules_for_every_pr() -> None:
    """Fork and same-repo PRs must follow one rule set, so PR Hygiene -- which
    blocks PR Readiness -- runs the same script and fails on its verdict."""
    doc = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "pr-hygiene.yml").read_text(encoding="utf-8")
    )
    steps = doc["jobs"]["pr-hygiene"]["steps"]
    step = next(s for s in steps if s.get("name") == "Require the PR template sections")
    assert "bash .github/scripts/pr-description-check.sh" in step["run"]
    assert "conclusion=failure" in step["run"] and "exit 1" in step["run"]
    assert "PR_CALLER=pr-hygiene" in step["run"]
    assert "^annotation=" in step["run"], "the error annotation must carry the fix"
    assert "GITHUB_STEP_SUMMARY" in step["run"]
    assert "head.repo" not in str(step.get("if", "")), "must not be fork- or same-repo-only"


def test_runs_are_serialised_rather_than_cancelled() -> None:
    """The job reads its row then writes it, so it must not be cut in half.

    Cancelling mid-sequence lets a second run's read miss the row the first is
    about to create, and both create one -- the duplication this workflow exists
    to remove.
    """
    assert _doc()["concurrency"]["cancel-in-progress"] is False


def test_the_required_sections_match_the_shipped_template() -> None:
    """The cron and this check must agree, and both must match the template."""
    template = (
        Path(__file__).resolve().parents[1] / ".github" / "PULL_REQUEST_TEMPLATE.md"
    ).read_text(encoding="utf-8")
    script = SCRIPT.read_text(encoding="utf-8")
    declared = script.split("REQUIRED_SECTIONS='", 1)[1].split("'", 1)[0].split("\n")
    assert "## Not a goal" in declared
    assert "## Real-machine verification" in declared
    for section in (s for s in declared if s.strip()):
        assert section in template, f"{section!r} is not a heading in the PR template"

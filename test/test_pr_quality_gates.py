"""Regression tests for the PR quality gates.

These pin the behaviours that are easy to break silently by editing YAML:
the triggers a gate needs to be fixable without a code push, the
added-lines-only scoping that keeps a gate from blaming a PR for
pre-existing code, the advisory-vs-blocking contract of each lane, and --
most importantly -- that `pr-readiness.yml` does not force-pass a failing
Design Review.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from _checkout_retry import without_retries
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import skill_text

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"

# PR Size, PR Scope, Cross-Platform Portability, Spec Touch and Screenshot
# Evidence are steps of this one read-only job: one runner start per event instead of one
# per policy. The licence gate (`dependency-review.yml`) stays its own workflow
# because it needs `pull-requests: write`, and permissions are per job.
POLICY_WORKFLOW = "pr-policy.yml"
POLICY_JOB = "pr-policy"
# The workflow files the fold retired. Pinned absent so one cannot quietly come
# back as a second copy of a policy that now lives in pr-policy.yml.
FOLDED_WORKFLOWS = (
    "pr-size.yml",
    "pr-scope.yml",
    "cross-platform.yml",
    "screenshot-evidence.yml",
)


def _read(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def _policy_steps() -> list[dict]:
    return yaml.safe_load(_read(POLICY_WORKFLOW))["jobs"][POLICY_JOB]["steps"]


def _policy_step(name: str) -> dict:
    step = next((s for s in _policy_steps() if s.get("name") == name), None)
    assert step is not None, f"step {name!r} not found in {POLICY_WORKFLOW}"
    return step


_FORK_BLOCK_HEADER = 'echo "**No write access on this repository?**'


def _screenshot_remediation(wf: str) -> tuple[str, str]:
    """Split the screenshot gate's step-summary remediation into the advice
    every author reads and the block scoped to authors without write access.

    Returns ``(general, fork_only)``. The remediation is the run of ``echo``
    lines from the ``### Screenshot evidence required`` heading to the redirect
    that writes them into the step summary. The fork block opens at its bold
    header and closes at the first bare ``echo`` (a blank line) after it;
    ``general`` is everything else. Anchoring on the header rather than on line
    numbers keeps the split stable while the surrounding wording is edited, and
    the header is required to occur exactly once so the scoped block cannot
    quietly be duplicated or split into an unscoped copy.
    """
    start = wf.index('echo "### Screenshot evidence required"')
    end = wf.index('} >> "$GITHUB_STEP_SUMMARY"', start)
    remediation = wf[start:end]
    assert remediation.count(_FORK_BLOCK_HEADER) == 1, "exactly one scoped fork block"
    head, rest = remediation.split(_FORK_BLOCK_HEADER, 1)
    blank = re.search(r"^[ \t]*echo\n", rest, re.MULTILINE)
    assert blank is not None, "the fork block must close with a blank echo"
    fork_only = _FORK_BLOCK_HEADER + rest[: blank.start()]
    return head + rest[blank.end() :], fork_only


class TestScreenshotEvidence:
    """The gate must be satisfiable by editing the PR body alone."""

    def test_reruns_on_body_edit_and_label_change(self):
        # Without `edited`, a contributor who adds the screenshots to the
        # description cannot turn the check green without a no-op push.
        # Without `labeled`, the escape hatch has the same problem.
        wf = _read(POLICY_WORKFLOW)
        types_line = next(ln for ln in wf.splitlines() if "types:" in ln)
        for needed in ("edited", "labeled", "unlabeled"):
            assert needed in types_line, f"missing '{needed}' trigger"

    def test_has_escape_hatch_label(self):
        # A gate with no exemption path forces contributors to paste a
        # meaningless screenshot to get green, which defeats the purpose.
        assert "no-screenshots" in _read(POLICY_WORKFLOW)

    def test_excludes_non_visual_frontend_paths(self):
        # Tests, type declarations and locale catalogues change constantly
        # with no visual delta; gating on them trains bad habits.
        wf = _read(POLICY_WORKFLOW)
        for excluded in (
            ":(exclude)website/src/**/*.test.tsx",
            ":(exclude)website/src/test/**",
            ":(exclude)website/src/**/*.d.ts",
        ):
            assert excluded in wf, f"should exclude {excluded}"

    def test_body_is_only_pattern_matched(self):
        # The PR body is untrusted author input. It must never be eval'd or
        # interpolated into a shell command.
        wf = _read(POLICY_WORKFLOW)
        assert 'body="$(gh api' in wf
        assert "eval" not in wf

    def test_has_fork_friendly_body_marker(self):
        # Fork contributors cannot add labels, so the body marker must exist
        # as a self-service waiver alongside the label.
        wf = _read(POLICY_WORKFLOW)
        assert "<!-- no-visual-delta -->" in wf
        # The marker is attacker-controlled text: fixed-string match only.
        assert "grep -qF -- '<!-- no-visual-delta -->'" in wf

    def test_marker_requires_justification(self):
        # A bare marker is a silent bypass; the waiver must carry a reviewable
        # claim and fail loudly without one.
        wf = _read(POLICY_WORKFLOW)
        assert "why no screenshots?" in wf.lower()
        assert "marker without a justification" in wf

    def test_marker_waiver_warns_instead_of_passing_silently(self):
        # A reviewer scanning the run log must see that evidence was waived.
        wf = _read(POLICY_WORKFLOW)
        assert (
            "::warning::'<!-- no-visual-delta -->' marker present" in wf
        ), "waiver must emit a warning annotation naming the marker"

    def test_remediation_sends_evidence_through_gh_attach_not_the_tree(self):
        """Evidence is a GitHub attachment on the description, uploaded with
        `gh pr create|edit --attach` (or dragged into the web editor); the
        remediation must name that procedure, with the local-path convention
        the description uses and the size limits, and must not send an author
        to pin a raw URL to a commit. Committing the files is offered to ONE
        population only: authors without write access, whom the upload
        endpoint answers with a 404 (cli/cli#14302) and who therefore have no
        CLI path to an attachment at all. Everyone who can attach must not be
        told to commit -- that is the rule the committed-screenshot sweep left
        behind, and this test is its ratchet.

        The ratchet is stated against the REGION, not against one phrase. The
        whole-file check on the swept-out wording is kept, but it pins a single
        historical sentence, so on its own a reworded "commit them under
        temp-screenshots/" would pass it. The region check is what has teeth:
        outside the fork block, `commit` may occur only inside the negation
        that states the rule, and neither a `git add` nor a `temp-screenshots/`
        path may appear at all. The fork block is located by its header, which
        must occur exactly once, so the scoped advice cannot be duplicated into
        an unscoped copy and pass by being "inside a fork block" somewhere.
        """
        wf = _read(POLICY_WORKFLOW)
        assert "gh pr edit $PR --body-file <body.md> --attach" in wf
        # The create-time hint names the subcommand without spelling out the
        # full command: test_workflow_pr_create_handoff.py treats any run block
        # containing that literal as a step that opens pull requests.
        assert "works the same way on the \\`create\\` subcommand" in wf
        assert "gh >= 2.99" in wf
        assert "![alt](./evidence/after.png)" in wf
        assert "![](./evidence/demo.mp4)" in wf
        assert "https://github.com/user-attachments/assets/... URL" in wf
        assert "Dragging the file into the" in wf
        assert "10 MB per image/GIF, 100 MB per video" in wf
        assert "raw/<sha>" not in wf
        assert "Commit the images under" not in wf

        general, fork_only = _screenshot_remediation(wf)
        # Every author reads the general region, so it states the rule and
        # contains no instruction to commit in any wording: the only lines
        # allowed to mention committing are the ones negating it.
        assert "not committed." in general
        for line in general.splitlines():
            if re.search(r"\bcommit", line, re.IGNORECASE):
                assert "not committed" in line, f"unscoped commit advice: {line.strip()!r}"
        assert "git add" not in general
        assert "temp-screenshots/" not in general
        # The scoped block names who it is for, why the attach path is closed
        # to them, both alternatives that remain, and the forced add the
        # ignore rule makes necessary.
        assert "cli/cli#14302" in fork_only
        assert "Drag the file into the description in the web UI" in fork_only
        assert "git add -f temp-screenshots/<topic>/after.png" in fork_only
        # The accepted-evidence check itself is unchanged: an attachment URL,
        # a markdown image, an HTML tag and a still-linked committed path all
        # satisfy the gate.
        assert (
            "'!\\[[^]]*\\]\\([^)]+\\)|<img[[:space:]]|<video[[:space:]]|temp-screenshots/|user-attachments/'"
            in wf
        )

    def test_the_no_write_access_fallback_is_documented_where_an_author_meets_it(self):
        """A contributor without write access cannot attach at all, so the
        committed fallback has to be readable in all three places they look:
        the PR template they fill in, the gate's remediation when it reds them,
        and the ignore rule that would otherwise make `git add` silently drop
        the file. Leaving any one of them at "never committed" is what made the
        screenshot workflow a dead end for fork PRs."""
        root = WORKFLOWS.parents[1]
        template = (root / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")
        assert "WITHOUT write access on this repository" in template
        assert "cli/cli#14302" in template
        assert "git add -f" in template
        ignore = (root / ".gitignore").read_text(encoding="utf-8")
        assert "temp-screenshots/\n" in ignore, "the default stays ignored for everyone else"
        assert "git add -f temp-screenshots/<dir>/shot.png" in ignore
        assert "cli/cli#14302" in ignore

    def test_the_exception_is_reconciled_with_the_rule_and_its_merge_time_cost_is_stated(self):
        """The fallback is an EXCEPTION to a standing rule, so the documents
        that record WHY committing is banned must carry it too -- a reader who
        meets the rule's reasons stated absolutely, and the fallback elsewhere,
        cannot tell which one is current. And a committed file does not stop at
        review time: the squash lands it on `main` and its blob in history for
        good, which the author must be told before they choose that path and
        the maintainer must have a step for at merge. Each place states the
        part that is its own; the reason lives once, in rationale.md."""
        root = WORKFLOWS.parents[1]
        skills = root / "src" / "kiro_crew" / "builtin_skills" / "kirocrew-dev"
        rationale = (skills / "kirocrew-prepare-pr" / "references" / "rationale.md").read_text(
            encoding="utf-8"
        )
        section = rationale.split("## Why screenshots are attachments, not commits", 1)[1]
        section = section.split("\n## ", 1)[0]
        # The WHY document names the exception, scopes it, and says why the
        # rule survives it.
        assert "The one scoped exception: a contributor with no write access" in section
        assert "cli/cli#14302" in section
        assert "The exception does not weaken the rule for anyone who CAN attach" in section
        # ... and is honest about the irreversible half: a deletion commit does
        # not take a blob out of history.
        assert "which part is irreversible" in section
        assert "only a history rewrite removes it" in section
        assert "chore(evidence): drop the committed review media of #<n>" in section

        # The maintainer-facing merge-time steps live in the CI doc.
        ci_doc = (root / "docs" / "ci" / "ci-and-reviews.md").read_text(encoding="utf-8")
        assert "**What happens to committed evidence at merge.** It merges." in ci_doc
        assert "chore(evidence): drop the committed review media of #<n>" in ci_doc
        assert "only a history rewrite" in ci_doc
        assert "never does so silently" in ci_doc
        # The UX-lane summary states the rule with its exception attached, not
        # as unconditional.
        assert "uploaded as a GitHub attachment, not\ncommitted: the author" not in ci_doc
        assert "except by a fork contributor, whom the upload endpoint refuses" in ci_doc

        # The author-facing instruction states the cost where the author
        # chooses the path: the PR template, the gate's remediation, and the
        # skill an agent reads. None of them restates the reason.
        cost = "a committed file merges into main's"
        template = (root / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")
        assert cost in template and "the blob stays" in template
        wf = _read(POLICY_WORKFLOW)
        assert cost in wf and 'echo "blob stays."' in wf
        prepare = skill_text((skills / "kirocrew-prepare-pr" / "SKILL.md"))
        contract = (
            skills / "kirocrew-prepare-pr" / "references" / "pr-description-contract.md"
        ).read_text(encoding="utf-8")
        assert "references/pr-description-contract.md" in prepare
        assert "never committed, bar one scoped exception" in contract
        assert "never committed. See below." not in prepare + contract
        assert "is in `main`'s history for good" in prepare
        assert "references/rationale.md" in prepare

        # The two other standing statements of the rule are scoped, not absolute.
        stt = (root / "docs" / "system-specs" / "modules" / "stt-streaming.md").read_text(
            encoding="utf-8"
        )
        assert "**UI evidence is attached, never committed.**" not in stt
        assert "never committed by anyone who can attach" in stt
        assert "references/rationale.md" in stt
        worktree = skill_text((skills / "kirocrew-worktree-dev" / "SKILL.md"))
        assert "never committed — with write access, which\nthis agent has" in worktree
        assert "see kirocrew-prepare-pr's *Screenshots*" in worktree

    def test_the_ci_doc_describes_the_committed_read_as_the_script_performs_it(self):
        """The CI doc's Design-lane paragraph describes where committed media is
        read from. Every lane that admits it sources one script, and that
        script reads each blob with `git cat-file` at `HEAD_SHA` -- there is no
        working-tree read for a same-repo pull request to take instead. A doc
        sentence that enumerates a per-lane mechanism ("same-repo only",
        "from the checkout on a same-repo PR") describes a path the script does
        not have. So the paragraph is checked against the script, not against
        a fixed wording: it names the script, states the object-store read, and
        carries neither enumeration. The wording around those anchors is free
        to change."""
        root = WORKFLOWS.parents[1]
        script = (root / ".github" / "scripts" / "pr-committed-evidence.sh").read_text(
            encoding="utf-8"
        )
        assert 'git cat-file blob "$HEAD_SHA:$path"' in script
        ci_doc = (root / "docs" / "ci" / "ci-and-reviews.md").read_text(encoding="utf-8")
        paragraph = ci_doc.split("The Design trigger accepts the same evidence", 1)[1]
        paragraph = paragraph.split("\n\n", 1)[0]
        assert ".github/scripts/pr-committed-evidence.sh" in paragraph
        assert "object store" in paragraph
        assert "same-repo only" not in paragraph
        assert "from the checkout on a same-repo PR" not in paragraph
        assert "fork head is never checked" not in paragraph

    def test_the_committed_path_states_its_own_ceiling_next_to_the_instruction(self):
        """`Limits: 10 MB per image/GIF, 100 MB per video.` describes the
        ATTACHMENT path. The committed path the next paragraph offers a fork
        author is read by `pr-committed-evidence.sh`, which skips EVERY blob
        over 10 MB, video included; an author who commits a 12 MB recording
        because the line above invited it has their evidence skipped with a
        warning nobody reads and is then blocked for supplying none. So each
        place an author meets the commit instruction states the committed
        ceiling beside it, and names where a bigger recording goes instead: the
        description via the web editor, which the attachment path reads at
        100 MB. The script's ceiling itself is pinned in
        test_ai_review_workflows_ux_committed_evidence.py and is not this test's to move."""
        root = WORKFLOWS.parents[1]
        skills = root / "src" / "kiro_crew" / "builtin_skills" / "kirocrew-dev"
        template = (root / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")
        wf = _read(POLICY_WORKFLOW)
        prepare = skill_text((skills / "kirocrew-prepare-pr" / "SKILL.md"))
        # The attachment limits stay where they are, and the committed ceiling
        # is stated in the same block as the `git add -f` it applies to, after
        # the attachment limits and before the merge-time cost. Whitespace is
        # collapsed so the template's hard wraps do not decide the outcome; each
        # phrase fits inside one `echo` line of the remediation, whose quoting
        # survives the collapse.
        for text in (template, wf):
            flat = " ".join(text.split())
            add = "git add -f temp-screenshots/<topic>/after.png"
            ceiling = "ONE limit for a committed file: 10 MB, video"
            cost = "a committed file merges into main's"
            assert "10 MB per image/GIF, 100 MB per video" in flat
            assert ceiling in flat
            assert flat.index("100 MB per video") < flat.index(add) < flat.index(ceiling)
            assert flat.index(ceiling) < flat.index(cost)
            assert "a bigger file is skipped, not reviewed" in flat
            assert "A recording over 10 MB" in flat
            assert "web UI, where the 100 MB video limit" in flat
        # The skill's fork bullet carries the same ceiling in its own words,
        # and its attachment bullet keeps the attachment figures.
        assert "10 MB per image or GIF, 100 MB per video" in prepare
        fork_bullet = next(
            ln for ln in prepare.splitlines() if ln.startswith("- **Push access is required")
        )
        assert "10 MB per file, video included" in fork_bullet
        assert "a bigger recording is dragged in, not committed" in fork_bullet
        assert "same limits" in fork_bullet

    def test_a_committed_file_in_a_format_the_lane_declines_is_named_not_dropped(self):
        """A `*) continue ;;` catch-all in `pr-committed-evidence.sh`'s
        extension sort, ABOVE `committed_found` and above every `::warning::`,
        leaves an `after.svg` an author committed without a trace: the step
        summarises `0 media path(s)`, the lane blocks the author for supplying
        no evidence, and nothing names the file or the reason. The rule this
        pins: a media extension reads the bytes; a text sidecar (README,
        notes, a JSON provenance record, a capture log) or a dotfile is
        skipped in silence and uncounted, so it is not a warning on every run;
        ANY other extension is counted and refused with a warning naming the
        file, still without a blob read, below the control-character guard
        (the warning interpolates the path). The skill's format list must say
        the same thing as the script -- listing SVG as accepted while both
        evidence scripts drop it is the trap -- and the reason SVG is out is stated
        where an author reads it. Executed coverage of the script lives in
        test_ai_review_workflows_ux_committed_evidence.py."""
        root = WORKFLOWS.parents[1]
        script = (root / ".github" / "scripts" / "pr-committed-evidence.sh").read_text(
            encoding="utf-8"
        )
        prepare = skill_text(
            (
                root
                / "src"
                / "kiro_crew"
                / "builtin_skills"
                / "kirocrew-dev"
                / "kirocrew-prepare-pr"
                / "SKILL.md"
            )
        )
        media = "*.png|*.jpg|*.jpeg|*.webp|*.gif|*.webm|*.mp4|*.mov) ;;"
        quiet = ".*|*.txt|*.md|*.json|*.yaml|*.yml|*.csv|*.log|*.html) continue ;;"
        svg = '*.svg) refuse="SVG is opened as markup, not pixels; export the image as PNG" ;;'
        other = "*.*) refuse="
        counted = "committed_found=$((committed_found + 1))"
        guard = "*[[:cntrl:]]*)"
        refusal = 'echo "::warning::SKIPPED ($refuse): $path"'
        tree = 'meta="$(git ls-tree -l'
        for needle in (media, quiet, svg, other, counted, guard, refusal, tree):
            assert script.count(needle) == 1, needle
        # The sort runs on the basename, so a hidden parent directory does not
        # hide the media inside it, and no silent `*) continue` sits between a
        # refused extension and the counter.
        assert 'case "${lower##*/}" in' in script
        order = [script.index(x) for x in (media, quiet, svg, other, counted, guard, refusal, tree)]
        assert order == sorted(order), order
        # The catch-all `*) continue` that stays is the extensionless tier
        # (README, LICENSE); every dotted name meets a `refuse=` arm first.
        assert script.index(other) < script.index("    *) continue ;;\n  esac\n  committed_found")
        # A refused name costs no object read: the refusal is above the tree
        # metadata read, the budget and `cat-file`.
        assert script.index(refusal) < script.index('"$committed_read" -ge')
        assert script.index(refusal) < script.index("git cat-file blob")
        # The skill does not list SVG as an accepted format, states why it is
        # out where the format list is, and its fork bullet says the committed
        # path takes the same formats and names what it skips.
        formats = next(
            ln for ln in prepare.splitlines() if ln.startswith("- **Limits and formats:**")
        )
        assert "PNG, JPEG, GIF, WebP, MP4, MOV, WebM" in formats
        assert "SVG, " not in formats
        assert "**No SVG**, attached or committed" in formats
        assert "opens it as markup, not pixels" in formats
        fork_bullet = next(
            ln for ln in prepare.splitlines() if ln.startswith("- **Push access is required")
        )
        assert "same formats (another format is skipped with a warning naming it)" in fork_bullet
        # The attachment script's own SVG exclusion is the reason the skill
        # states; the two scripts agree on the mime table.
        attach = (root / ".github" / "scripts" / "pr-attachment-evidence.sh").read_text(
            encoding="utf-8"
        )
        assert "SVG is left out on" in attach and "SVG" in script
        for line in ("image/png) ext=png", "video/webm) ext=webm"):
            assert line in attach and line in script
        assert "image/svg" not in attach.split('case "$mime" in')[1].split("esac")[0]

    def test_body_reaches_grep_via_here_strings_not_pipes(self):
        # Under `set -uo pipefail` a `printf '%s' "$body" | grep -q` pipeline
        # can report 141: grep -q exits on the first match, the printf writer
        # dies of SIGPIPE, and the `if` reads false even though the pattern
        # matched -- real evidence misreported as missing. A here-string has
        # no writer process to kill, so the status is grep's alone.
        wf = yaml.safe_load(_read(POLICY_WORKFLOW))
        steps = wf["jobs"][POLICY_JOB]["steps"]
        step = next(
            (s for s in steps if s.get("name") == "Require visual evidence in the PR body"),
            None,
        )
        assert step is not None, "step 'Require visual evidence in the PR body' not found"
        # The rationale comments legitimately name the forbidden form, so only
        # code lines are scanned. The invariant is positive: every grep in the
        # step reads from a here-string and none sits behind a pipe, which a
        # substring test for "| grep" cannot pin (`|grep`, `| /bin/grep`, and
        # `| LC_ALL=C grep` would all slip past it).
        code = [ln for ln in step["run"].splitlines() if not ln.lstrip().startswith("#")]
        grep_lines = [ln for ln in code if re.search(r"\bgrep\b", ln)]
        assert len(grep_lines) == 3, (
            "expected exactly three body checks (evidence, marker, justification), got: "
            f"{grep_lines}"
        )
        # A grep pattern may legitimately contain literal `|` alternation, so
        # the pipe test targets "a pipe feeding grep" (with or without spacing,
        # a path prefix, or interposed env assignments), not any `|` at all.
        piped_grep = re.compile(r"\|\s*(?:[\w./=-]+\s+)*(?:[\w./-]+/)?grep\b")
        for ln in grep_lines:
            assert not piped_grep.search(
                ln
            ), f"the PR body must never reach grep through a pipe: {ln!r}"
            assert re.search(
                r'<<<\s*"\$\{?body\}?"', ln
            ), f"each body check must read from a here-string: {ln!r}"


@pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="the evidence step runs under bash on ubuntu-latest",
)
class TestScreenshotEvidenceBodyLogic:
    """Execute the real evidence step against fixture PR bodies.

    Textual pins cannot prove the branch logic; this extracts the actual
    ``run:`` script from the YAML and runs it with ``gh`` stubbed to return a
    fixture body, so the waiver semantics are locked by behavior.
    """

    def _run_step(
        self,
        tmp_path: Path,
        body: str,
        exempt: str = "false",
        gh_status: int = 0,
        fail_first: int = 0,
    ):
        wf = yaml.safe_load(_read(POLICY_WORKFLOW))
        steps = wf["jobs"][POLICY_JOB]["steps"]
        step = next(
            (s for s in steps if s.get("name") == "Require visual evidence in the PR body"),
            None,
        )
        assert step is not None, "step 'Require visual evidence in the PR body' not found"
        body_file = tmp_path / "body.txt"
        body_file.write_text(body, encoding="utf-8")
        # `gh api ... --jq '.body // ""'` prints the raw body: stub it with cat.
        # The sentinel proves the stub (not a real gh on PATH) served the call.
        # `cat` is the last command, so a failed read is the stub's own exit
        # status -- which the step now reports as a read failure instead of
        # silently treating the empty body as a description carrying no
        # evidence. That distinction is what keeps a broken harness from
        # reporting itself as the gate's verdict.
        sentinel = tmp_path / "gh-stub-invoked"
        gh = tmp_path / "gh"
        attempts = tmp_path / "gh-attempts"
        stub = f'#!/bin/sh\ntouch "{sentinel}"\nprintf x >> "{attempts}"\n'
        if gh_status:
            # Stand in for an API failure on every attempt (5xx, rate limit).
            stub += f'echo "gh: could not reach the API" >&2\nexit {gh_status}\n'
        elif fail_first:
            # Transient: fail the first N attempts, then serve the body. The
            # attempt tape doubles as the counter.
            stub += (
                f'if [ "$(wc -c < "{attempts}")" -le {fail_first} ]; then\n'
                '  echo "gh: temporarily unavailable" >&2\n'
                "  exit 1\n"
                "fi\n"
                f'cat "{body_file}"\n'
            )
        else:
            stub += f'cat "{body_file}"\n'
        gh.write_text(stub, encoding="utf-8", newline="\n")
        gh.chmod(0o755)
        self._attempts_file = attempts
        summary = tmp_path / "summary.md"
        summary.touch()
        # HERMETIC env, not `**os.environ`. The step's outcome is decided entirely
        # by environment variables, and inheriting the ambient one made that
        # outcome depend on whatever else the process had been doing: `BASH_ENV`
        # would make `bash -c` source a file before the script runs, and a stray
        # `PATH`, `EXEMPT`, `LC_*` or `GH_*` value reaches the same branches the
        # assertions read. Enumerating what the script needs is also self-documenting
        # -- anything absent here is something the step must not depend on.
        env = {
            # tmp_path first so the `gh` stub wins; the system dirs follow because
            # the script needs printf/grep/cat and the stub's shell.
            "PATH": f"{tmp_path}{os.pathsep}/usr/local/bin{os.pathsep}/usr/bin{os.pathsep}/bin",
            # Starve any real gh of credentials so a stub-resolution failure
            # can never turn into a live API call.
            "GH_TOKEN": "",
            "GITHUB_TOKEN": "",
            # The patterns are ASCII and every fixture body is ASCII, so pin the
            # collation rather than inheriting a locale that changes what `grep -i`
            # and the `[[:space:]]` class match.
            "LC_ALL": "C",
            "EXEMPT": exempt,
            "REPO": "example/repo",
            "PR": "1",
            "GITHUB_STEP_SUMMARY": str(summary),
            # A here-string larger than the pipe buffer is backed by a temp
            # file; keep that file under the test's own directory instead of
            # the shared /tmp.
            "TMPDIR": str(tmp_path),
        }
        result = subprocess.run(
            ["bash", "-c", step["run"]],
            # Every write the script performs is at an absolute path, but the
            # child must still not inherit pytest's CWD (the repo root): any
            # future relative write belongs under the test's own directory.
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        if exempt != "true":
            # The label path exits before reading the body; every other path
            # must have gone through the stub.
            assert sentinel.exists(), "gh stub was never invoked"
        return result

    def test_marker_with_justification_passes_with_warning(self, tmp_path):
        body = (
            "<!-- no-visual-delta -->\n"
            "**Why no screenshot:** internal string builder change, rendered\n"
            "output is byte-identical.\n"
        )
        result = self._run_step(tmp_path, body)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "::warning::" in result.stdout
        assert "<!-- no-visual-delta -->" in result.stdout

    def test_marker_alone_fails_with_explanation(self, tmp_path):
        result = self._run_step(tmp_path, "<!-- no-visual-delta -->\njust trust me\n")
        assert result.returncode == 1, result.stdout + result.stderr
        assert "marker without a justification" in result.stdout

    def test_empty_justification_does_not_waive(self, tmp_path):
        # A justification label with nothing after the colon is still a bare
        # marker: the claim must carry content.
        body = "<!-- no-visual-delta -->\n**Why no screenshot:**\n"
        result = self._run_step(tmp_path, body)
        assert result.returncode == 1, result.stdout + result.stderr
        # Naming the branch is what makes this test mean anything. Exit 1 alone
        # is also what a body that never arrived produces, so the bare returncode
        # assertion held whether or not the marker was ever seen and rejected.
        assert "marker without a justification" in result.stdout, result.stdout

    def test_emphasis_opening_justification_waives(self, tmp_path):
        # A reason that opens with markdown emphasis is still a reason.
        body = "<!-- no-visual-delta -->\n**Why no screenshot:** *pure rename*, no delta.\n"
        result = self._run_step(tmp_path, body)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "::warning::" in result.stdout

    def test_image_beats_marker(self, tmp_path):
        # Real evidence satisfies the gate outright: a body carrying both a
        # screenshot and an unjustified marker passes on the screenshot.
        body = "<!-- no-visual-delta -->\n![shot](https://example.test/x.png)\n"
        result = self._run_step(tmp_path, body)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Visual evidence found" in result.stdout

    def test_no_marker_no_image_still_fails(self, tmp_path):
        result = self._run_step(tmp_path, "A visual change with no evidence.\n")
        assert result.returncode == 1, result.stdout + result.stderr
        # Assert the sentence, not just `::error::`: the step has three error
        # branches (unreadable body, marker without justification, no evidence)
        # and only the last one is the verdict under test.
        assert "carries no screenshot or recording" in result.stdout, result.stdout
        # The remediation the author reads is the attach procedure, with this
        # PR's number already in the command.
        summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
        assert "gh pr edit 1 --body-file <body.md> --attach" in summary, summary
        assert "temp-screenshots/<feature>/" not in summary, summary

    def test_unreadable_body_is_not_reported_as_missing_evidence(self, tmp_path):
        # A failed API read is not an absent screenshot. Discarding both gh's
        # status and its stderr makes a transient failure leave the body empty,
        # so the run tells the author their description carries no evidence,
        # sending them to fix a description that is already
        # correct. It must still fail closed (this gate is required) while
        # naming the read as the cause.
        body = "![shot](https://example.test/x.png)\n"
        result = self._run_step(tmp_path, body, gh_status=1)
        assert result.returncode == 1, result.stdout + result.stderr
        assert "Could not read this PR's description" in result.stdout, result.stdout
        assert "carries no screenshot or recording" not in result.stdout, result.stdout
        # Pin the retry budget: a read that never succeeds is attempted three
        # times and then gives up, rather than once or forever.
        assert self._attempts_file.read_bytes() == b"xxx", self._attempts_file.read_bytes()

    def test_transient_read_failure_is_absorbed_by_the_retry(self, tmp_path):
        # The failure class this gate trips on is transient, so a first-attempt
        # 5xx must not cost the author a manual re-run: the retry reads the
        # body on a later attempt and the gate judges the real description.
        body = "![shot](https://example.test/x.png)\n"
        result = self._run_step(tmp_path, body, fail_first=1)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Visual evidence found" in result.stdout, result.stdout
        assert self._attempts_file.read_bytes() == b"xx", self._attempts_file.read_bytes()

    def test_image_in_body_still_passes(self, tmp_path):
        result = self._run_step(tmp_path, "![shot](https://example.test/x.png)\n")
        assert result.returncode == 0, result.stdout + result.stderr

    def test_oversized_body_with_early_evidence_passes(self, tmp_path):
        # Regression pin for the SIGPIPE misreport: with `printf | grep -q`
        # under pipefail, a body larger than the pipe buffer whose evidence
        # sits in the first chunk makes grep exit before the writer finishes,
        # the writer dies of SIGPIPE, and the pipeline reports 141 -- real
        # evidence read as absent. The here-string form must pass this.
        body = "![shot](https://example.test/x.png)\n" + "x" * (1 << 20) + "\n"
        result = self._run_step(tmp_path, body)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Visual evidence found" in result.stdout

    def test_label_waiver_unchanged(self, tmp_path):
        # The marker is an additional path; the label path must keep working.
        result = self._run_step(tmp_path, "no evidence at all", exempt="true")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "'no-screenshots' label present" in result.stdout


@pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="the detection step runs under bash on ubuntu-latest",
)
class TestScreenshotEvidenceSurfaceDetection:
    """Execute the real surface-detection step with ``git`` stubbed.

    This step decides whether the evidence step runs at all, so a wrong
    ``visual=false`` is a silent bypass of a required gate rather than a
    visible failure. The cases below pin which of the two empty results --
    "nothing visual changed" and "the diff could not be computed" -- produced
    the answer.
    """

    def _run_detect(self, tmp_path: Path, git_stdout: str = "", git_status: int = 0):
        wf = yaml.safe_load(_read(POLICY_WORKFLOW))
        steps = wf["jobs"][POLICY_JOB]["steps"]
        step = next(
            (s for s in steps if s.get("name") == "Detect user-visible frontend changes"),
            None,
        )
        assert step is not None, "step 'Detect user-visible frontend changes' not found"
        git = tmp_path / "git"
        if git_status:
            body = f'echo "fatal: bad object" >&2\nexit {git_status}\n'
        else:
            body = f'printf %s "{git_stdout}"\n'
        git.write_text(f"#!/bin/sh\n{body}", encoding="utf-8", newline="\n")
        git.chmod(0o755)
        outputs = tmp_path / "outputs.txt"
        outputs.touch()
        env = {
            # tmp_path first so the `git` stub wins the lookup.
            "PATH": f"{tmp_path}{os.pathsep}/usr/local/bin{os.pathsep}/usr/bin{os.pathsep}/bin",
            "LC_ALL": "C",
            "BASE_SHA": "1111111111111111111111111111111111111111",
            "HEAD_SHA": "2222222222222222222222222222222222222222",
            "GITHUB_OUTPUT": str(outputs),
            "TMPDIR": str(tmp_path),
        }
        result = subprocess.run(
            ["bash", "-c", step["run"]],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        return result, outputs.read_text(encoding="utf-8")

    def test_visual_path_sets_visual_true(self, tmp_path):
        result, outputs = self._run_detect(tmp_path, git_stdout="website/src/components/Foo.tsx\n")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "visual=true" in outputs, outputs

    def test_no_visual_path_sets_visual_false(self, tmp_path):
        result, outputs = self._run_detect(tmp_path, git_stdout="")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "visual=false" in outputs, outputs

    def test_uncomputable_diff_fails_instead_of_skipping_the_gate(self, tmp_path):
        # The failure this pins: a failed `git diff` swallowed into the same
        # empty string as "nothing visual changed" makes the step write
        # visual=false, the evidence step's `if:` go false, and a REQUIRED
        # check report green having examined nothing. Failing open on a gate
        # is worse than a false red, so the diff failure must surface.
        result, outputs = self._run_detect(tmp_path, git_status=128)
        assert result.returncode == 1, result.stdout + result.stderr
        assert "Could not compute the diff" in result.stdout, result.stdout
        assert "visual=false" not in outputs, outputs


def _repo_adding(tmp_path: Path, changed: str, text: str) -> tuple[Path, dict[str, str]]:
    """A real two-commit repo whose head commit adds ``changed`` holding ``text``.

    A policy step's answer comes from git's pathspec matching, which a stubbed
    ``git`` cannot exercise. Returns the repo and the git env to run the step in.
    """
    if shutil.which("git") is None:
        pytest.skip("git not available")
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.test",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.test",
    }
    env.update(git_maintenance_off_entries(env))

    def git(*args: str) -> None:
        subprocess.run(
            ["git", *args], cwd=repo, env=env, check=True, capture_output=True, timeout=30
        )

    git("init", "-q")
    (repo / "README").write_text("base\n", encoding="utf-8")
    git("add", "README")
    git("commit", "-q", "-m", "base")
    target = repo / changed
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    git("add", changed)
    git("commit", "-q", "-m", "change")
    return repo, env


@pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="the detection step runs under bash on ubuntu-latest",
)
class TestScreenshotEvidencePathspecs:
    """Run the real surface-detection step against a real two-commit repo.

    Each case commits one changed path on top of a base commit and reads the
    ``visual=`` output the step writes.
    """

    def _detect(self, tmp_path: Path, changed: str) -> str:
        repo, env = _repo_adding(tmp_path, changed, "x\n")
        outputs = tmp_path / "outputs.txt"
        outputs.touch()
        result = subprocess.run(
            ["bash", "-c", _policy_step("Detect user-visible frontend changes")["run"]],
            cwd=repo,
            env={**env, "GITHUB_OUTPUT": str(outputs)},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return outputs.read_text(encoding="utf-8")

    @pytest.mark.parametrize(
        "changed",
        [
            "website/src/index.css",
            "website/src/tailwind-theme.css",
            "website/src/styles/theme.css",
            "website/src/components/Foo.tsx",
        ],
    )
    def test_visual_surface_is_detected(self, tmp_path, changed):
        assert "visual=true" in self._detect(tmp_path, changed)

    @pytest.mark.parametrize(
        "changed",
        [
            "website/src/main.ts",
            "website/src/components/Foo.test.tsx",
            "src/kiro_crew/app.css",
        ],
    )
    def test_non_visual_path_is_not_detected(self, tmp_path, changed):
        assert "visual=false" in self._detect(tmp_path, changed)


class TestCrossPlatform:
    """Findings must be confined to lines the PR actually adds."""

    def test_scans_added_lines_only(self):
        wf = _read(POLICY_WORKFLOW)
        assert "grep -E '^\\+'" in wf
        assert "grep -vE '^\\+\\+\\+'" in wf

    def test_filters_prose_before_matching(self):
        # A docstring quoting ``shell=True`` to explain why it is avoided must
        # not fail the gate.
        wf = _read(POLICY_WORKFLOW)
        assert "grep -vE '^\\+[[:space:]]*#'" in wf
        assert "grep -vF '``'" in wf

    def test_no_encoding_rule(self):
        # A line regex cannot decide this: nested calls truncate the lookahead
        # and multi-line calls split `encoding=` onto another line. Both give
        # FALSE failures on correct code,
        # so the rule is deliberately absent and its absence is documented.
        wf = _read(POLICY_WORKFLOW)
        assert "deliberately NO" in wf, "the absence must stay documented"
        # No rule may actually grep for the encoding kwarg.
        rule_lines = [ln for ln in wf.splitlines() if ln.lstrip().startswith("hits=")]
        assert rule_lines, "expected at least one scan rule"
        for ln in rule_lines:
            assert "encoding" not in ln, f"encoding rule reintroduced: {ln.strip()[:80]}"

    def test_excludes_vendor_and_compat_module(self):
        wf = _read(POLICY_WORKFLOW)
        assert ":(exclude)src/kiro_crew/_vendor/**" in wf
        assert ":(exclude)src/kiro_crew/platform_compat.py" in wf

    def test_has_escape_hatch_label(self):
        assert "posix-only-approved" in _read(POLICY_WORKFLOW)


@pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="the scan step runs under bash on ubuntu-latest",
)
class TestCrossPlatformPathspecs:
    """Run the real scan step over a real repo whose head adds one ``/opt/`` literal."""

    def _scan(self, tmp_path: Path, changed: str) -> subprocess.CompletedProcess[str]:
        repo, env = _repo_adding(tmp_path, changed, 'PROBE = "/opt/probe"\n')
        return subprocess.run(
            ["bash", "-c", _policy_step("Scan added lines for non-portable patterns")["run"]],
            cwd=repo,
            env={**env, "EXEMPT": "false", "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md")},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )

    @pytest.mark.parametrize(
        "changed",
        [
            "src/kiro_crew/probe.py",
            "src/kiro_crew/platform_lock_compat.py",
            "src/kiro_crew/pkg/probe.py",
        ],
    )
    def test_added_line_is_scanned(self, tmp_path, changed):
        result = self._scan(tmp_path, changed)
        assert result.returncode == 1, result.stdout + result.stderr
        assert "Absolute POSIX path literal" in result.stdout, result.stdout

    @pytest.mark.parametrize(
        "changed", ["src/kiro_crew/platform_compat.py", "src/kiro_crew/platform_compat_probe.py"]
    )
    def test_compat_layer_is_not_scanned(self, tmp_path, changed):
        result = self._scan(tmp_path, changed)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "No added Python lines" in result.stdout, result.stdout

    @pytest.mark.parametrize(
        ("text", "flagged"),
        [
            ("import fcntl\n", True),
            ("import pty as _pty\n", True),
            ("from termios import tcgetattr\n", True),
            ("import resource, sys\n", True),
            ("if platform_compat.IS_POSIX:\n    import fcntl\n", False),
            ("try:\n    import resource as _resource\nexcept ImportError:\n    pass\n", False),
            ("import ptyprocess\n", False),
            ("from resources import load\n", False),
        ],
    )
    def test_module_level_posix_only_import(self, tmp_path, text, flagged):
        repo, env = _repo_adding(tmp_path, "src/kiro_crew/probe.py", text)
        result = subprocess.run(
            ["bash", "-c", _policy_step("Scan added lines for non-portable patterns")["run"]],
            cwd=repo,
            env={**env, "EXEMPT": "false", "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md")},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        assert (result.returncode == 1) is flagged, result.stdout + result.stderr
        assert ("POSIX-only module" in result.stdout) is flagged, result.stdout


class TestPrScope:
    """Scope breadth is advisory: it must never fail the build."""

    def test_never_exits_nonzero(self):
        # Scoped to the step: the job it shares with the blocking policies
        # does exit 1, in their steps and in the verdict.
        run = _policy_step("Measure diff breadth")["run"]
        assert "exit 1" not in run, "PR Scope must stay advisory"

    def test_requires_both_thresholds(self):
        # Breadth alone or size alone is legitimately self-contained; only the
        # combination reviews badly.
        wf = _read(POLICY_WORKFLOW)
        assert '-gt "$MAX_AREAS" ] && [' in wf
        assert "MAX_LINES" in wf

    def test_excludes_vendor_and_screenshots(self):
        wf = _read(POLICY_WORKFLOW)
        assert ":(exclude)src/kiro_crew/_vendor/**" in wf
        assert ":(exclude)temp-screenshots/**" in wf


@pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="the measure step runs under bash on ubuntu-latest",
)
class TestPrScopeMeasureLogic:
    """Execute the real scope-measurement step with ``git`` stubbed.

    The step is advisory by contract (it never exits nonzero), which is
    exactly why a swallowed read failure is invisible: a failed ``git diff``
    collapses onto the same empty string as "no files changed", and
    the step reports a verdict -- "No reviewable files changed." -- about a
    diff it never obtained. These cases pin which of the two empty results
    produced the answer, without loosening the advisory contract.
    """

    def _run_measure(
        self,
        tmp_path: Path,
        files_out: str = "",
        numstat_out: str = "",
        git_status: int = 0,
        numstat_status: int = 0,
    ):
        wf = yaml.safe_load(_read(POLICY_WORKFLOW))
        steps = wf["jobs"][POLICY_JOB]["steps"]
        step = next((s for s in steps if s.get("name") == "Measure diff breadth"), None)
        assert step is not None, "step 'Measure diff breadth' not found"
        files_file = tmp_path / "files.txt"
        files_file.write_text(files_out, encoding="utf-8")
        numstat_file = tmp_path / "numstat.txt"
        numstat_file.write_text(numstat_out, encoding="utf-8")
        git = tmp_path / "git"
        if git_status:
            body = f'echo "fatal: bad object" >&2\nexit {git_status}\n'
        else:
            # The step reads the same range twice (`--name-only`, then
            # `--numstat`); serve each call the matching fixture.
            numstat_body = (
                f'echo "fatal: bad object" >&2; exit {numstat_status}'
                if numstat_status
                else f'cat "{numstat_file}"'
            )
            body = (
                'case "$*" in\n'
                f"  *--numstat*) {numstat_body} ;;\n"
                f'  *) cat "{files_file}" ;;\n'
                "esac\n"
            )
        git.write_text(f"#!/bin/sh\n{body}", encoding="utf-8", newline="\n")
        git.chmod(0o755)
        summary = tmp_path / "summary.md"
        summary.touch()
        env = {
            # tmp_path first so the `git` stub wins the lookup.
            "PATH": f"{tmp_path}{os.pathsep}/usr/local/bin{os.pathsep}/usr/bin{os.pathsep}/bin",
            "LC_ALL": "C",
            "BASE_SHA": "1111111111111111111111111111111111111111",
            "HEAD_SHA": "2222222222222222222222222222222222222222",
            # Thresholds come from the step's own env stanza so the test
            # exercises the values the workflow actually ships.
            "MAX_AREAS": str(step["env"]["MAX_AREAS"]),
            "MAX_LINES": str(step["env"]["MAX_LINES"]),
            "GITHUB_STEP_SUMMARY": str(summary),
            "TMPDIR": str(tmp_path),
        }
        result = subprocess.run(
            ["bash", "-c", step["run"]],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        return result, summary.read_text(encoding="utf-8")

    def test_measured_diff_reports_scope(self, tmp_path):
        result, summary = self._run_measure(
            tmp_path,
            files_out="src/kiro_crew/session/state.py\n",
            numstat_out="10\t2\tsrc/kiro_crew/session/state.py\n",
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "distinct areas: 1" in result.stdout, result.stdout
        assert "### PR scope" in summary, summary

    def test_empty_diff_is_a_real_verdict(self, tmp_path):
        # A diff that READS successfully and is empty keeps its existing
        # meaning: nothing reviewable changed.
        result, _ = self._run_measure(tmp_path, files_out="", numstat_out="")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "No reviewable files changed." in result.stdout, result.stdout

    def test_uncomputable_diff_refuses_the_verdict_but_stays_advisory(self, tmp_path):
        # The failure this pins: a failed `git diff` swallowed into the same
        # empty string as "no files changed" makes the step claim
        # "No reviewable files changed." having measured nothing. The step must
        # refuse to report any scope claim -- while still exiting 0,
        # because this gate's advisory contract (test_never_exits_nonzero)
        # is deliberate.
        result, summary = self._run_measure(tmp_path, git_status=128)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "read failure" in result.stdout, result.stdout
        assert "::warning::" in result.stdout, result.stdout
        assert "No reviewable files changed." not in result.stdout, result.stdout
        assert "Scope looks self-contained." not in result.stdout, result.stdout
        assert "NOT measured" in summary, summary

    def test_uncomputable_line_count_also_refuses(self, tmp_path):
        # The second read of the same range has the same failure mode, and its
        # old form additionally piped the failure into `awk`, which summed
        # nothing into a legitimate-looking 0.
        result, summary = self._run_measure(
            tmp_path,
            files_out="src/kiro_crew/session/state.py\n",
            numstat_status=128,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "read failure" in result.stdout, result.stdout
        assert "Scope looks self-contained." not in result.stdout, result.stdout
        assert "NOT measured" in summary, summary


class TestPrPolicyFold:
    """The read-only policies share one job; these pin what makes that safe.

    The check on the pull request is one row, and a run REPLACES that row for
    its head SHA. So a policy that skipped on some event would let that event's
    run mask a red the previous run had found. Every policy therefore runs on
    every event, each one is `continue-on-error` so a red does not stop the
    rest from reporting, and one verdict step reads every outcome and fails
    the job. The job's token is read-only, and a policy that needs a write
    scope (the licence gate's failure comment) keeps its own workflow rather
    than widening the token every step shares.
    """

    # The one step whose `if:` is legitimately not an event filter: the
    # evidence step runs only when the detect step saw a user-visible surface.
    _CONDITIONAL = {
        "Require visual evidence in the PR body": "steps.visual.outputs.visual == 'true'",
    }
    _POLICY_IDS = {
        "pr-size",
        "pr-scope",
        "cross-platform",
        "spec-touch",
        "visual",
        "screenshot-evidence",
    }

    def test_the_folded_workflows_are_gone(self):
        present = [name for name in FOLDED_WORKFLOWS if (WORKFLOWS / name).exists()]
        assert (
            present == []
        ), f"policy workflows that should have folded into {POLICY_WORKFLOW}: {present}"

    def test_the_job_is_read_only_and_the_write_scoped_gate_stays_separate(self):
        # Permissions are per job. Every step shares this token, so the floor
        # is `read`; the licence gate needs `write` for its failure comment and
        # therefore keeps its own workflow, with its own token.
        wf = yaml.safe_load(_read(POLICY_WORKFLOW))
        assert wf["permissions"] == {"contents": "read", "pull-requests": "read"}
        for step in _policy_steps():
            assert "permissions" not in step, step.get("name")
            assert "dependency-review-action" not in str(step.get("uses", "")), step.get("name")
        license_gate = yaml.safe_load(_read("dependency-review.yml"))
        assert license_gate["permissions"]["pull-requests"] == "write"
        (job,) = license_gate["jobs"].values()
        assert any("dependency-review-action" in str(s.get("uses", "")) for s in job["steps"])

    def test_one_job_subscribed_to_the_union_of_the_policies_trigger_lists(self):
        wf = yaml.safe_load(_read(POLICY_WORKFLOW))
        assert list(wf["jobs"]) == [POLICY_JOB]
        assert wf["jobs"][POLICY_JOB]["name"] == "PR Policy"
        triggers = wf.get(True, wf.get("on"))
        assert set(triggers) == {"pull_request"}
        assert set(triggers["pull_request"]["types"]) == {
            "opened",
            "synchronize",
            "reopened",
            "edited",
            "labeled",
            "unlabeled",
        }
        assert wf["concurrency"]["cancel-in-progress"] is True
        assert "pull_request.number" in wf["concurrency"]["group"]

    def test_every_policy_runs_on_every_event(self):
        # No `if:` that reads github.event.action: an event filter on a policy
        # step is the masking bug the class docstring describes.
        policy_steps = [s for s in _policy_steps() if s.get("id") in self._POLICY_IDS]
        assert {s["id"] for s in policy_steps} == self._POLICY_IDS
        for step in policy_steps:
            cond = step.get("if")
            expected = self._CONDITIONAL.get(step["name"])
            assert cond == expected, f"{step['name']!r}: if={cond!r}"
            assert step.get("continue-on-error") is True, step["name"]

    def test_the_verdict_reads_every_policy_outcome_and_only_the_readiness_report_follows(self):
        # After the verdict comes one step: the Screenshot Evidence report PR
        # Readiness reads (test_pr_readiness_screenshot_evidence.py pins it).
        steps = _policy_steps()
        verdict = steps[-2]
        assert steps[-1]["name"] == "Report Screenshot Evidence to PR Readiness"
        assert verdict["name"] == "Fail the job for every red policy"
        assert "continue-on-error" not in verdict
        outcomes = verdict["env"]["OUTCOMES"]
        for step_id in self._POLICY_IDS:
            assert f"${{{{ steps.{step_id}.outcome }}}}" in outcomes, step_id
        assert "${{" not in verdict["run"], "outcomes reach the script via env only"
        assert "exit 1" in verdict["run"]
        assert "::error title=" in verdict["run"]

    def test_the_two_checkouts_keep_the_size_script_on_the_default_branch(self):
        # The diff policies read the PR's merge commit; PR Size and Spec Touch run
        # the default branch's script so a pull request cannot edit the script
        # that judges it.
        checkouts = [
            s
            for s in without_retries(_policy_steps())
            if str(s.get("uses", "")).startswith("actions/checkout@")
        ]
        assert len(checkouts) == 2
        pr_checkout, base_checkout = checkouts
        assert pr_checkout["with"]["fetch-depth"] == 2
        assert "ref" not in pr_checkout["with"]
        assert base_checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}"
        assert base_checkout["with"]["path"] == "base"
        for c in checkouts:
            assert c["with"]["persist-credentials"] is False
        assert (
            "python3 base/.github/scripts/pr_size.py check"
            in _policy_step("Measure files and hours open")["run"]
        )
        assert (
            "python3 base/.github/scripts/spec_touch.py AGENTS.md"
            in _policy_step("Warn when code changes but its owning spec does not")["run"]
        )

    def test_the_size_override_handler_reruns_this_workflow(self):
        rerun = next(
            s
            for s in yaml.safe_load(_read("pr-size-override.yml"))["jobs"]["record"]["steps"]
            if s.get("name") == "Re-run PR Size"
        )
        assert f"workflows/{POLICY_WORKFLOW}/runs" in rerun["run"]
        for name in FOLDED_WORKFLOWS:
            assert f"workflows/{name}/runs" not in rerun["run"], name

    def test_the_watchdog_knows_the_fold(self):
        # The fold moved a fleet route; the watchdog's inventory is pinned to the
        # routed set by its own test, this one just names the intent. The module
        # is loaded the way its own tests load it (it has a parts package that
        # resolves through sys.modules), so the helper does the import.
        from ci_runner_watchdog_helpers import wd

        assert POLICY_WORKFLOW in wd.WATCHED_WORKFLOWS
        assert POLICY_WORKFLOW in wd.HEAL_SAFE_PULL_REQUEST_WORKFLOWS
        assert "dependency-review.yml" in wd.WATCHED_WORKFLOWS
        assert not set(FOLDED_WORKFLOWS) & set(wd.WATCHED_WORKFLOWS)


class TestDesignReviewBlocks:
    """A BLOCK verdict must reach the required `PR Readiness` status.

    Design, UX and First Principles all gate now: a real BLOCK on any of the
    three fails its own check, which `pr-readiness.yml` folds into the required
    `PR Readiness` status. None may be force-passed into the advisory bucket.
    """

    def test_readiness_blocks_every_opinion_lane(self):
        # The whole point of the promotion: no advisory bucket force-passes UX
        # and First Principles (or Design), so a red opinion lane produces a
        # red PR Readiness.
        wf = _read("pr-readiness.yml")
        assert (
            'passed+=("$label (advisory)")' not in wf
        ), "no opinion lane may be force-passed; a BLOCK must reach readiness"
        assert 'failed+=("$label (BLOCK)")' in wf

    def test_all_three_lanes_share_the_one_blocking_branch(self):
        # Both readers -- the fork check-run reader and the same-repo
        # workflow-run reader -- must route all three lanes through the
        # BLOCK-only failing branch, so the wiring cannot drift for one lane.
        wf = _read("pr-readiness.yml")
        branch = (
            '[ "$label" = "Design Review" ] || [ "$label" = "UX Review" ] '
            '|| [ "$label" = "First Principles Review" ]'
        )
        assert wf.count(branch) == 2, "both readiness readers must block all three lanes"

    @pytest.mark.parametrize("name", ["design-review.yml", "fork-design-review.yml"])
    def test_prompt_no_longer_claims_block_is_advisory(self, name):
        # The prompt must not tell the model "BLOCK does NOT block the merge",
        # which would teach it to under-use the verdict that actually gates.
        wf = _read(name)
        assert "does NOT block the merge" not in wf
        assert "BLOCK (advisory)" not in wf
        assert "blocks PR readiness" in wf

    @pytest.mark.parametrize("name", ["design-review.yml", "fork-design-review.yml"])
    def test_falsification_step_and_block_budget(self, name):
        # Raising the stakes of BLOCK requires a matching precision bar.
        wf = _read(name)
        assert "FALSIFY BEFORE YOU BLOCK" in wf
        assert "at most 1 BLOCK per" in wf

    def test_same_repo_gate_fails_only_on_block(self):
        # The readiness wiring is only safe because every non-BLOCK outcome --
        # including an errored or throttled run -- exits 0.
        wf = _read("design-review.yml")
        gate = wf.split("Design review status (gates on BLOCK)")[1]
        assert "PASS|CONCERNS)" not in gate
        assert "PASS)" in gate
        assert "exit 1 ;;" in gate
        # The wildcard (errored / no verdict) branch must not fail.
        tail = gate.split("BLOCK)")[1]
        assert "exit 0" in tail, "an incomplete review must never block"


REVIEW_PROMPTS = Path(__file__).resolve().parents[1] / ".github" / "review-prompts"

UX_LANES = ["ux-review.yml", "fork-ux-review.yml"]
DESIGN_LANES = ["design-review.yml", "fork-design-review.yml"]
FP_CONTRACT = "first-principles.md"


def _read_prompt(name: str) -> str:
    return (REVIEW_PROMPTS / name).read_text(encoding="utf-8")


def _flat(text: str) -> str:
    """Collapse whitespace so an assertion survives prompt re-wrapping."""
    return " ".join(text.split())


class TestAdvisoryLanesStateTheirRealAuthority:
    """A lane told its verdict is inert calibrates every borderline case down.

    Each of these prompts once opened by disclaiming authority the workflow
    does in fact grant. A reviewer that believes a BLOCK changes nothing has no
    reason to spend one, so decidable defects settle on CONCERNS -- the tier
    nothing gates on. Design, UX and First Principles now ALL fail `PR
    Readiness` on a BLOCK, so every one of these prompts must state that
    authority plainly rather than disclaim it.
    """

    @pytest.mark.parametrize("name", UX_LANES + DESIGN_LANES)
    def test_workflow_prompt_does_not_disclaim_its_own_authority(self, name):
        wf = _flat(_read(name))
        assert "Nothing you emit blocks the merge" not in wf
        assert "do not gate" not in wf
        assert "does NOT block the merge" not in wf

    def test_first_principles_contract_does_not_disclaim_its_authority(self):
        contract = _flat(_read_prompt(FP_CONTRACT))
        assert "Nothing you emit blocks the merge" not in contract
        assert "do not gate" not in contract
        assert "does NOT block the merge" not in contract

    @pytest.mark.parametrize("name", DESIGN_LANES)
    def test_design_prompt_says_a_block_reaches_readiness(self, name):
        assert "blocks PR readiness" in _flat(_read(name))

    @pytest.mark.parametrize("name", UX_LANES)
    def test_ux_prompt_says_a_block_reaches_readiness(self, name):
        # UX was promoted: the prompt must state the real authority a BLOCK now
        # carries, and must not keep the old "does not gate" disclaimer that
        # calibrated borderline calls down to CONCERNS.
        wf = _flat(_read(name))
        assert "blocks PR readiness" in wf
        assert "does not by itself gate PR readiness" not in wf

    def test_first_principles_says_a_block_reaches_readiness(self):
        contract = _flat(_read_prompt(FP_CONTRACT))
        assert "blocks PR readiness" in contract
        assert "does not by itself gate PR readiness" not in contract

    def test_first_principles_routes_a_block_grade_subtraction_to_blockers(self):
        # The observed failure: a conclusion meeting this lane's own strongest
        # BLOCK criterion ("an item's zero option costs nobody anything") was
        # written into `### Subtractions`, which carries no verdict, so the
        # verdict stayed CONCERNS and nothing was required to act on it.
        contract = _flat(_read_prompt(FP_CONTRACT))
        assert "belongs under Blockers" in contract


class TestDecidableFindingsExitTheTieBreaker:
    """`prefer CONCERNS` is a one-way ratchet until something exits it.

    Preferring the lower tier is right for a matter of taste and wrong for a
    fact read off the diff. With no exception, a mechanically decidable defect
    lands on the advisory tier exactly like a preference does, and the two
    become indistinguishable to whoever reads the verdict.
    """

    @pytest.mark.parametrize("name", UX_LANES)
    def test_ux_tie_breaker_carries_a_closed_exception_list(self, name):
        wf = _flat(_read(name))
        assert "Tie-breaker: when torn between BLOCK and PASS, choose PASS with a note" in wf
        # Six decidable exits: an evidence gap (a control no supplied
        # screenshot shows -- the lane cannot evaluate it, so a pass would
        # misreport an unreached verdict as a mild one), the two notice rules,
        # a primary control the blind reader could not use, a hard element
        # swap and text a screenshot shows that a user cannot read. Each is
        # read off the screenshot list, the screenshots, the blind-read report
        # or the diff, not judged.
        assert "The tie-breaker does NOT apply to the six below" in wf
        assert "An evidence gap (lens 12 or 13)" in wf
        assert "cannot evaluate: missing" in wf
        assert "hedges about state the code already holds" in wf
        assert "assert what happened" in wf
        assert "A primary control (lens 12) the blind reader misread" in wf
        assert "A hard swap (lens 13)" in wf
        assert "Text a screenshot shows that a user cannot read (lens 12" in wf

    @pytest.mark.parametrize("name", UX_LANES)
    def test_ux_unreadable_text_blocks_even_when_the_capture_is_suspected(self, name):
        # A lane that calls text "nearly unreadable" and passes it with a note,
        # on a guess that a headless capture drew a "glass" surface wrong,
        # ships a defect users see on real machines. Unreadable text is a
        # BLOCK, and a suspected artifact keeps the BLOCK until a real-browser
        # re-shot.
        wf = _flat(_read(name))
        assert "Readability (a BLOCK, never a note)" in wf
        assert "body text below WCAG AA, 4.5:1" in wf
        assert "text clipped or cut off by its container" in wf
        assert "overlaps other text or a control" in wf
        assert "is neither a PASS nor a note" in wf
        assert "`unverified -- blocking until re-shot`" in wf
        assert "re-shoot in a real browser" in wf
        assert "the screenshot by name plus the text it shows" in wf
        # The falsify step must accept the screenshot itself: an unreadable
        # label is visible only in the pixels, never in a diff line.
        assert "for the readability exit, the screenshot is the evidence" in wf
        # Scoped to text the diff touches (or what it sits on): untouched
        # muted chrome elsewhere in a full-page shot is a note, not a BLOCK.
        assert "Unreadable text the diff does not touch is a note" in wf
        assert "never a measured ratio" in wf

    @pytest.mark.parametrize("name", UX_LANES + DESIGN_LANES)
    def test_every_mandated_block_carries_a_falsification_step(self, name):
        # The design lanes established the precedent that raising the stakes of
        # BLOCK requires a matching precision bar. An exception list that
        # MANDATES a BLOCK raises them for that path, so it owes the same step:
        # a rule admitted for being readable off the diff has to be read off the
        # diff, or it becomes a licence to spend the verdict on a resemblance.
        assert "FALSIFY BEFORE YOU BLOCK" in _flat(_read(name))

    def test_first_principles_exception_carries_a_falsification_step(self):
        assert "FALSIFY BEFORE YOU BLOCK" in _flat(_read_prompt(FP_CONTRACT))

    def test_first_principles_tie_breaker_exempts_the_rider_combination(self):
        contract = _flat(_read_prompt(FP_CONTRACT))
        assert "Tie-breaker: when torn between BLOCK and PASS, choose PASS with a note" in contract
        # Three combinations are settled by reading, not by degree: (a) an
        # unverified premise on a core availability path, (b) the rider, (c) a
        # product-shape change with no non-draft RFC on the base and no
        # maintainer override -- which is also the lane's only "cannot
        # evaluate": the recorded decision is the one piece of evidence it
        # requires and cannot produce.
        assert "Three combinations are settled by reading the diff" in contract
        assert "PRODUCT-SHAPE CHANGE WITHOUT A RECORDED DECISION" in contract
        assert "This is the one `cannot evaluate` this lane has" in contract
        assert "CANNOT EVALUATE -- REQUIRED EVIDENCE ABSENT" not in contract
        assert "product-shape change without accepted RFC" in contract
        assert "UNVERIFIED PREMISE ON A CORE AVAILABILITY PATH" in contract
        assert "an item is riding along" in contract
        assert "When all four hold the defect is already" in contract

    def test_first_principles_lower_the_concern_names_the_exception(self):
        # `When unsure, LOWER the concern` sits far from the tie-breaker and
        # would otherwise re-impose the ratchet the exception just lifted.
        contract = _flat(_read_prompt(FP_CONTRACT))
        assert "When unsure, LOWER the concern" in contract
        assert "The three exceptions are named at the" in contract
        assert "there is no fourth" in contract


FP_LANES = ["first-principles-review.yml", "fork-first-principles-review.yml"]


class TestMissingEvidenceIsABlockNotAConcern:
    """A lane that cannot evaluate must say so with the verdict that has teeth.

    A UI change with no admissible screenshot leaves the UX blind read
    unperformed; a CONCERNS on it scores green in pr-readiness. A verdict the
    lane could not reach must not read as "looked and found little".
    """

    @pytest.mark.parametrize("name", UX_LANES)
    def test_ux_lane_blocks_on_an_evidence_gap(self, name):
        wf = _flat(_read(name))
        assert "cannot evaluate: missing" in wf
        assert "the verdict cannot be PASS" not in wf
        assert "or the evidence is incomplete" not in wf
        # A recording gap is a gap like any other, and a description image
        # the evidence step did not admit does not close one.
        assert "a BLOCK like every gap" in wf
        assert "the evidence step did not admit" in wf

    def test_fork_ux_lane_keeps_its_own_limitation_out_of_the_block(self):
        # The fork lane has no blind reader. That is the LANE's limitation, not
        # an evidence gap the author can close, so it must be a PASS that names
        # the limitation rather than block a fork contributor for something they
        # cannot fix.
        wf = _flat(_read("fork-ux-review.yml"))
        assert "names this lane's limitation" in wf
        assert "The absent blind read is not this exit" in wf

    @pytest.mark.parametrize("name", DESIGN_LANES)
    def test_design_lane_blocks_when_it_has_not_seen_the_surface(self, name):
        wf = _flat(_read(name))
        assert "CANNOT EVALUATE -- REQUIRED EVIDENCE MISSING" in wf
        assert "cannot evaluate: missing <screenshot or recording of X>" in wf
        # Evidence must be of THIS revision: an image hosted off a commit
        # outside the PR, or one that depicts another PR, is not evidence.
        assert "hosted off a commit outside this PR" in wf

    @pytest.mark.parametrize("name", DESIGN_LANES)
    def test_design_lane_reads_evidence_presence_off_a_fetched_list_not_the_description(self, name):
        """The Design reviewer has no shell to fetch with, so a bare URL in the
        description would count as evidence whether or not it renders -- a
        fabricated or dead user-attachments URL would bypass the trigger. Both
        lanes therefore run the same allowlisted fetch the UX lanes source and
        hand the reviewer one evidence file; the prompt names that file, not
        the description, as the predicate."""
        raw = _read(name)
        wf = _flat(raw)
        assert "- name: Collect rendered evidence" in raw
        assert "pr-attachment-evidence.sh" in raw
        assert "EVIDENCE: ${{ runner.temp }}/design-evidence.txt" in raw
        assert "Read ${{ runner.temp }}/design-evidence.txt" in wf
        assert "the evidence list the workflow wrote (RENDERED EVIDENCE above)" in wf
        assert "a URL that did not download is not evidence" in wf
        assert "is read off the evidence list and the diff, not judged" in wf
        assert "the evidence list naming no downloaded attachment" in wf
        # The old predicate -- presence read off the description's text -- is gone.
        assert "no screenshot or recording attached to its description" not in wf
        assert "is read off the description and the diff" not in wf
        # A transport failure is presence unconfirmed, capped at CONCERNS, never
        # a BLOCK: the UX lane fails its run on the same failure.
        assert "presence is unconfirmed, not absent" in wf
        # The sourced script is PR-controlled on a same-repo pull request, so
        # the step runs before any Bedrock credential exists in the job.
        steps = yaml.safe_load(raw)["jobs"][name[: -len(".yml")]]["steps"]
        evidence_at = next(
            i for i, s in enumerate(steps) if s.get("name") == "Collect rendered evidence"
        )
        creds_at = next(
            i for i, s in enumerate(steps) if "configure-aws-credentials" in s.get("uses", "")
        )
        review_at = next(
            i for i, s in enumerate(steps) if s.get("name") == "Design review (Opus 5.5)"
        )
        assert evidence_at < creds_at < review_at
        if name == "fork-design-review.yml":
            # The fork lane fetches from the trusted base checkout and must be
            # allowed to reach the asset host user-attachments redirects to.
            assert '"$GITHUB_WORKSPACE/.github/scripts/pr-attachment-evidence.sh"' in raw
            # Whole allowlist tokens, so a host that merely contains the name
            # as a substring cannot satisfy the check.
            harden = next(
                s
                for s in yaml.safe_load(raw)["jobs"]["fork-design-review"]["steps"]
                if s.get("name") == "Harden runner (egress allowlist)"
            )
            endpoints = set(harden["with"]["allowed-endpoints"].split())
            assert {
                "github.com:443",
                "github-production-user-asset-6210df.s3.amazonaws.com:443",
            } <= endpoints, sorted(endpoints)
        else:
            # The same-repo lane also admits the committed media the revision
            # adds or changes -- through the SAME shared script the fork lanes
            # source, sourced after the attachment script, never through a
            # loop of its own: an inline copy once listed with
            # `--diff-filter=AM` (which drops a renamed screenshot, as the
            # script's own contract says) and re-spelled the mode gate and the
            # mime table with no size cap or skip counting. The reviewer is
            # told this list means the evidence rendered, so admission is the
            # script's byte typing and mode gate, exercised by execution in
            # test_ai_review_workflows_ux*.py, not a name plus existence.
            attach = '"$GITHUB_WORKSPACE/.github/scripts/pr-attachment-evidence.sh"'
            committed = '"$GITHUB_WORKSPACE/.github/scripts/pr-committed-evidence.sh"'
            assert attach in raw and committed in raw
            assert raw.index(attach) < raw.index(committed)
            assert "--diff-filter" not in raw
            assert 'file --mime-type -b -- "$path"' not in raw
            assert '[ -L "$path" ]' not in raw
            assert "image/png|image/jpeg" not in raw
            assert "HEAD_SHA: ${{ github.event.pull_request.head.sha }}" in raw
            assert (
                "committed images this revision adds or changes, read from the object "
                "store and typed by their bytes: $committed_kept" in raw
            )

    def test_first_principles_reads_rfc_status_from_the_base_commit(self):
        contract = _flat(_read_prompt(FP_CONTRACT))
        assert "PRODUCT SHAPE NEEDS A RECORDED DECISION" in contract
        # A PR that flips `status:` or ships the RFC beside the change has
        # proposed a decision, not recorded one.
        assert "never from the checkout or the diff" in contract
        assert "/ai-review override first-principles <head sha>" in contract
        for name in FP_LANES:
            wf = _read(name)
            # The list is produced by the same step, from the same base sha, as
            # the contract -- the PR cannot edit either.
            assert "RFC_STATUS: ${{ runner.temp }}/rfc-status.txt" in wf
            assert "git grep -E '^status:[[:space:]]*[A-Za-z-]+' \"$BASE_SHA\"" in wf
            assert "':(exclude)docs/request-for-change/README.md'" in wf
            assert "rfc-status.txt" in _flat(wf)

    def test_first_principles_accepts_a_same_pr_doc_update_for_a_non_large_change(self):
        # Only a large change goes RFC-first as its own PR; a fix inside a
        # covered shape updates the RFC wording in the same PR, unblocked.
        contract = _flat(_read_prompt(FP_CONTRACT))
        assert "A same-PR doc update beside a non-large change is the expected form" in contract
        assert "this lens gates only its product-shape case" in contract

    def test_first_principles_product_shape_gate_is_not_a_request_for_a_document(self):
        # The lane may not ask for an RFC to be written; lens 9 reports that a
        # record is absent and names the two ways it gets made. Both sentences
        # must coexist or the gate contradicts the anti-noise bar.
        contract = _flat(_read_prompt(FP_CONTRACT))
        assert "Do NOT ask for a written artifact" in contract
        assert "Lens 9 is not a way around this" in contract

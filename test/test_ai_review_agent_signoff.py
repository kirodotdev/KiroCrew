"""Agent sign-off: an AI agent signs from its owner's account, labelled, quoting their permission.

``.github/scripts/agent_signoff.py`` defines the marker; ``ai-review-human-override.yml``
and ``sensitive_change_review.py`` apply them. Each refusal case runs the real code path: the
handler step against a stubbed ``gh``, a lane's resolve step, and the gate's ``evaluate``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from ai_review_workflows_helpers import (
    _bash,
    _child_env,
    _github_outputs,
    _proc_log,
    _script_file,
    _step_script,
    _stub_path,
    _workflow,
    _write_stub,
)
from skill_script_helpers import load_skill_script

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".github" / "scripts"
AGENT_SIGNOFF_PATH = SCRIPTS / "agent_signoff.py"
RELEASE_RECORD_PATH = SCRIPTS / "release_record.py"
agent_signoff = load_skill_script("agent_signoff_under_test", AGENT_SIGNOFF_PATH)
gate = load_skill_script(
    "sensitive_change_review_under_agent_test", SCRIPTS / "sensitive_change_review.py"
)
review_contract = load_skill_script(
    "review_contract_under_agent_test",
    ROOT
    / "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/_review_contract.py",
)

HEAD = "a" * 40
REPO = "o/r"
OWNER = "owner"
# The earlier marker carried a grant link; it is still read, and the link is ignored.
# Built from parts so the doc linter does not read it as a citation.
OLD_GRANT_URL = f"https://github.com/{REPO}/blob/main/" + "/".join(["docs", "decisions", "x.md"])
REASON = "the finding does not apply to this change"


PERMISSION = "yes, override false positives on my PRs"


def marked(
    login: str = OWNER,
    url: str | None = None,
    visible: str | None = None,
    permission: str | None = PERMISSION,
) -> str:
    """The lines an agent adds to its comment: the marker, the visible line, the permission."""
    shown = f"Agent sign-off on behalf of @{login}." if visible is None else visible
    asked = "" if permission is None else f"\nHuman permission: {permission}"
    grant = "" if url is None else f" grant={url}"
    return f"<!-- agent-signoff on_behalf_of={login}{grant} -->\n{shown}{asked}"


class TestTheRules:
    def test_no_marker_is_a_persons_record(self) -> None:
        result = agent_signoff.parse_marker("plain text", OWNER)
        assert result["present"] is False

    def test_a_valid_marker_needs_no_grant(self) -> None:
        result = agent_signoff.parse_marker(f"x\n{marked()}\n", OWNER)
        assert result["ok"] and result["on_behalf_of"] == OWNER

    def test_the_earlier_marker_with_a_grant_link_is_still_read(self) -> None:
        assert agent_signoff.parse_marker(marked(url=OLD_GRANT_URL), OWNER)["ok"]

    def test_a_valid_marker_carries_the_persons_words(self) -> None:
        result = agent_signoff.parse_marker(f"x\n{marked()}\n", OWNER)
        assert result["permission"] == PERMISSION

    def test_the_permission_is_quoted_as_posted(self) -> None:
        body = marked(permission=None) + "\n\nHuman permission: Yes, release `gpt` only.\n"
        result = agent_signoff.parse_marker(body, OWNER)
        assert result["ok"], result["notice"]
        assert result["permission"] == "Yes, release `gpt` only."

    def test_a_backticked_question_beside_the_marker_is_quoted(self) -> None:
        line = 'Human permission: "yes" (answer to: "Apply the `no-screenshots` waiver?")'
        body = marked(permission=None) + "\n" + line + "\n"
        result = agent_signoff.parse_marker(body, OWNER)
        assert result["ok"], result["notice"]
        assert result["permission"] == line.split(": ", 1)[1]

    def test_an_html_comment_in_the_question_is_quoted_whole(self) -> None:
        line = 'Human permission: "yes" (answer to: "Add the `<!-- no-visual-delta -->` line?")'
        result = agent_signoff.parse_marker(marked(permission=None) + "\n" + line + "\n", OWNER)
        assert result["ok"], result["notice"]
        assert "<!-- no-visual-delta -->" in result["permission"]

    def test_a_permission_hidden_in_an_html_comment_is_refused(self) -> None:
        body = marked(permission=None) + "\nHuman permission: <!-- go ahead with it -->\n"
        result = agent_signoff.parse_marker(body, OWNER)
        assert result["present"] and not result["ok"]

    def test_bold_permission_label_is_read(self) -> None:
        body = marked(permission=None) + f"\n**Human permission:** {PERMISSION}"
        assert agent_signoff.parse_marker(body, OWNER)["ok"]

    @pytest.mark.parametrize(
        "body",
        [
            marked(permission=None),
            marked(permission="ok"),
            marked(permission="x" * 501),
            marked() + f"\nHuman permission: {PERMISSION}",
            marked(permission=None) + f"\n<!-- Human permission: {PERMISSION} -->",
        ],
    )
    def test_a_sign_off_without_one_permission_line_is_refused(self, body: str) -> None:
        result = agent_signoff.parse_marker(body, OWNER)
        assert result["present"] and not result["ok"]
        assert "Human permission:" in result["notice"]

    def test_the_permission_line_never_fills_a_template_field(self) -> None:
        kept = agent_signoff.without_signoff_lines(f"{marked()}\nWhat rule changed: x y z")
        assert "permission" not in kept.lower() and "What rule changed" in kept

    def test_crlf_lines_are_read(self) -> None:
        body = f"x\n{marked()}\n".replace("\n", "\r\n")
        assert agent_signoff.parse_marker(body, OWNER)["ok"]

    @pytest.mark.parametrize(
        ("body", "needle"),
        [
            (marked(login="someone-else"), "an agent signs only for the account it posts from"),
            # Near-misses are judged and refused, never read as a person's record.
            ("text " + marked(), "must stand on a line of its own"),
            (
                marked().replace("agent-signoff", "Agent-signoff", 1),
                "must stand on a line of its own",
            ),
            (marked().replace("<!-- ", "<!--", 1), "must stand on a line of its own"),
            ("Agent sign-off on behalf of @owner.", "must stand on a line of its own"),
            (
                marked(visible="<!--\nAgent sign-off on behalf of @owner.\n-->"),
                "more than one agent sign-off marker",
            ),
            (
                marked(visible="<!-- hidden\nAgent sign-off on behalf of @owner.\n-->"),
                "needs one visible line",
            ),
            (marked(visible=""), "needs one visible line"),
            (
                marked(visible="Agent sign-off on behalf of @someone-else."),
                "needs one visible line",
            ),
            ("<!-- agent-signoff on_behalf_of=owner -->", "needs one visible line"),
            ("<!-- agent-signoff on_behalf_of=owner grant= -->", "malformed"),
            (marked() + "\n" + marked(), "more than one"),
        ],
    )
    def test_each_bad_marker_is_refused(self, body: str, needle: str) -> None:
        result = agent_signoff.parse_marker(body, OWNER)
        assert result["present"] and not result["ok"]
        assert needle in result["notice"]

    @pytest.mark.parametrize(
        "body",
        [
            f"The syntax is `{marked().splitlines()[0]}` on a line.",
            f"Quote it as ``{marked().splitlines()[0]}`` too.",
            f"Example:\n\n```text\n{marked()}\n```\n",
            f"Example:\n\n~~~~\n{marked()}\n~~~~\n",
            f"See `Agent sign-off on behalf of @{OWNER}.` in the docs.",
            # A comment opener inside the span is code, so it opens no comment.
            "The marker starts `<!-- agent-signoff on_behalf_of=` on its own line.",
            "See `<!-- agent-signoff` above.\n\n<!-- a note -->",
        ],
    )
    def test_a_marker_quoted_in_code_is_neither_accepted_nor_refused(self, body: str) -> None:
        assert agent_signoff.has_marker(body) is False
        result = agent_signoff.parse_marker(body, OWNER)
        assert result["present"] is False and result["ok"] is False and result["notice"] == ""

    @pytest.mark.parametrize(
        "body",
        [
            # A fence delimiter inside an HTML comment opens nothing.
            f"<!-- note\n```\n-->\n{marked()}\n",
            # A span never runs across lines, so it cannot swallow a real marker.
            f"Ran `pytest\n{marked()}\nok` here.",
            # A span that may cross a line leaves its paragraph as it is.
            f"Ran `pytest\n-q` Agent sign-off on behalf of @{OWNER}. `ok`",
            # An indented fence (in a list item) and an unclosed fence are kept as text.
            f"1. ran tests\n   ```\n   pytest\n\n{marked()}\n",
            f"> ```\n> quoted\n\n{marked()}\n",
            f"Example:\n```\n{marked()}\n",
            # An indented opener's column-0 closer is not a new opener.
            f"  ```\n  x\n```\nAgent sign-off on behalf of @{OWNER}.\n```\ny\n```\n",
            # Escapes, raw HTML, autolinks and indented code change what is code.
            f"\\` Agent sign-off on behalf of @{OWNER}. \\`",
            f'<span title="`">a</span> Agent sign-off on behalf of @{OWNER}. <span title="`">',
            f"<https://a.example/`> Agent sign-off on behalf of @{OWNER}. <https://b.example/`>",
            f"<div>\n```\n{marked()}\n```\n</div>",
            f"<pre>\n\n`Agent sign-off on behalf of @{OWNER}.`\n\n</pre>",
            f"text\n\n    `Agent sign-off on behalf of @{OWNER}.`\n",
            # A Unicode space or a lone carriage return ends a line differently.
            f"```\n```\u00a0\n```\nAgent sign-off on behalf of @{OWNER}.\n```\n",
            f"```\n```\rAgent sign-off on behalf of @{OWNER}.\n```\n",
            # A declaration or CDATA ends where GitHub ends it, not at a fence.
            f"<!X\n```\n>\nAgent sign-off on behalf of @{OWNER}.\n```\n",
            f"<![CDATA[\n```\n]]>\nAgent sign-off on behalf of @{OWNER}.\n```\n",
            # Backticks in separate inline contexts do not pair.
            f"<!-- ` --> Agent sign-off on behalf of @{OWNER}. `",
            f"| `a | Agent sign-off on behalf of @{OWNER}. | b` |",
            f'[x](https://e.example "`") Agent sign-off on behalf of @{OWNER}. `',
            # A fence that interrupts a paragraph is kept as text.
            f"text\n```\nx\n```\nAgent sign-off on behalf of @{OWNER}.\n```\ny\n```\n",
            # A fence GitHub opens mid-paragraph, or after an inline comment, is not skipped
            # into making its closer an opener.
            f"text\n```\nx\n\n```\n{marked()}\n```\n",
            f"a <!-- b\n\n```\n-->\n\n```\n{marked()}\n```\n",
            # A table row or a comment elsewhere in the paragraph splits the backticks.
            f"Left `first | Agent sign-off on behalf of @{OWNER}. | second` right\n--- | ---",
            f"<!-- a note\n`--> Agent sign-off on behalf of @{OWNER}.`",
            # A comment open past its line can close inside what looks like a span.
            f"<!-- note\n\n`--> Agent sign-off on behalf of @{OWNER}.`",
            # An extended autolink runs through a backtick to the next space.
            f"Notes: https://example.com/`Agent sign-off on behalf of @{OWNER}.` here.",
            f"Notes: www.example.com/`Agent sign-off on behalf of @{OWNER}.` here.",
            f"Notes: x`Agent sign-off on behalf of @{OWNER}.`y here.",
        ],
    )
    def test_misread_code_never_hides_a_real_marker(self, body: str) -> None:
        assert agent_signoff.has_marker(body)
        assert agent_signoff.parse_marker(body, OWNER)["present"]

    def test_a_removed_fence_never_joins_the_text_around_it(self) -> None:
        body = "Agent sign-off\n\n```\nx\n```\n\nOn behalf of @review-team."
        assert agent_signoff.has_marker(body) is False
        assert agent_signoff.parse_marker(body, OWNER)["present"] is False

    def test_parse_marker_and_has_marker_agree(self) -> None:
        body = f"``` `\n` {marked()}"
        assert agent_signoff.has_marker(body) == agent_signoff.parse_marker(body, OWNER)["present"]

    def test_code_beside_a_real_marker_does_not_hide_it(self) -> None:
        quoted = f"```\n{marked(login='someone-else')}\n```"
        assert agent_signoff.parse_marker(f"{quoted}\n{marked()}\n", OWNER)["ok"]
        # A marker outside code still needs a line of its own, even beside a code span.
        result = agent_signoff.parse_marker(f"`x` {marked()}", OWNER)
        assert result["present"] and not result["ok"]
        assert "must stand on a line of its own" in result["notice"]
        # The visible line in code does not stand in for the one outside it.
        visible_in_code = marked(visible=f"`Agent sign-off on behalf of @{OWNER}.`")
        result = agent_signoff.parse_marker(visible_in_code, OWNER)
        assert result["present"] and not result["ok"]
        assert "needs one visible line" in result["notice"]

    def test_prose_about_agent_sign_off_is_still_a_persons_record(self) -> None:
        body = "I checked this myself; no agent sign-off on behalf of anyone was used."
        assert agent_signoff.parse_marker(body, OWNER)["present"] is False

    def test_the_record_line_takes_only_a_login(self) -> None:
        line = agent_signoff.render_record(OWNER)
        assert line == "<!-- ai-review-agent-signoff on_behalf_of=owner grant=none -->"
        # A lane run from before the grant entry was dropped reads it with this pattern.
        assert re.fullmatch(
            r"<!-- ai-review-agent-signoff on_behalf_of=(\S+) grant=(\S+) -->", line
        )
        for bad in ("x y", "owner -->", ""):
            with pytest.raises(ValueError):
                agent_signoff.render_record(bad)


class TestTheOverrideHandler:
    """Run the real "Validate and record the decision" step against a stubbed GitHub API."""

    def _run(
        self,
        tmp_path: Path,
        body: str,
        *,
        actor: str = OWNER,
        head_repo: str = REPO,
        permission: str = "write",
    ):
        bash = _bash()
        if bash is None or shutil.which("jq") is None:
            pytest.skip("the handler step is Bash and shells out to jq")
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        notices = tmp_path / "notices.txt"
        notices.touch()
        (tmp_path / "pr.json").write_text(
            json.dumps(
                {"head": {"sha": HEAD, "repo": {"full_name": head_repo}}, "user": {"login": OWNER}}
            ),
            encoding="utf-8",
            newline="\n",
        )
        _write_stub(
            bin_dir / "gh",
            'case "$*" in\n'
            f'  *"--method POST"*"/comments"*) cat >> "{notices}"; printf "\\n--\\n" >> "{notices}"; exit 0 ;;\n'
            f'  */pulls/*) cat "{tmp_path / "pr.json"}"; exit 0 ;;\n'
            f'  */permission*) printf "{permission}\\n"; exit 0 ;;\n'
            "esac\n"
            'echo "unexpected gh call: $*" >&2\n'
            "exit 9\n",
        )
        _write_stub(bin_dir / "sleep", "exit 0\n")
        out_file = tmp_path / "gh-output"
        out_file.touch()
        step = _step_script(
            _workflow("ai-review-human-override.yml"), "Validate and record the decision"
        )
        proc = subprocess.run(
            [bash, "-e", _script_file(tmp_path, step)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=tmp_path,
            env=_child_env(
                {
                    **os.environ,
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                    "RELEASE_RECORD": str(RELEASE_RECORD_PATH),
                    "AGENT_SIGNOFF": str(AGENT_SIGNOFF_PATH),
                    "RELEASE_RECORD_TODAY": "2026-12-18",
                    "GH_TOKEN": "stub",
                    "REPO": REPO,
                    "PR": "1",
                    "ACTOR": actor,
                    "COMMENT_AUTHOR": actor,
                    "COMMENT_ID": "42",
                    "COMMENT_BODY": body,
                    "GITHUB_OUTPUT": str(out_file),
                }
            ),
        )
        return proc, notices.read_text(encoding="utf-8")

    @staticmethod
    def _cmd(lane: str = "gpt", tail: str | None = None) -> str:
        extra = marked() if tail is None else tail
        return f"/ai-review override {lane} {HEAD} false-positive: {REASON}\n{extra}"

    @staticmethod
    def _record(notices: str) -> dict:
        return {
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": json.loads(notices.split("\n--\n")[0])["body"],
        }

    def test_an_agent_sign_off_is_recorded_as_one(self, tmp_path: Path) -> None:
        proc, notices = self._run(tmp_path, self._cmd())

        assert proc.returncode == 0, _proc_log(proc)
        record = self._record(notices)
        lines = record["body"].split("\n")
        assert lines[0] == (
            f"<!-- ai-review-human-override target=gpt head={HEAD} actor={OWNER} source=42 -->"
        )
        assert lines[1].endswith("author_is_actor=true -->")
        assert lines[2] == "<!-- ai-review-agent-signoff on_behalf_of=owner grant=none -->"
        assert "## Agent sign-off recorded" in record["body"]
        assert "Human judgment recorded" not in record["body"]
        assert f"**Human permission** quoted by the agent:\n\n> {PERMISSION}\n" in record["body"]
        assert review_contract.parse_override_record(record) == ("gpt", HEAD, OWNER)

    @pytest.mark.parametrize(
        ("kwargs", "cmd_kwargs", "needle"),
        [
            ({}, {"tail": marked(login="someone-else")}, "on behalf of @someone-else"),
            ({}, {"tail": "<!-- agent-signoff broken -->"}, "malformed"),
            ({}, {"tail": marked(permission=None)}, "Human permission:"),
            (
                {},
                {"tail": "Agent sign-off on behalf of @owner."},
                "must stand on a line of its own",
            ),
            ({"head_repo": "fork/r"}, {}, "fork pull request"),
            ({}, {"lane": "all"}, "never `all`"),
            ({"permission": "read"}, {}, "only a repository writer"),
        ],
    )
    def test_each_refusal_records_nothing(
        self, tmp_path: Path, kwargs: dict, cmd_kwargs: dict, needle: str
    ) -> None:
        proc, notices = self._run(tmp_path, self._cmd(**cmd_kwargs), **kwargs)

        assert proc.returncode == 1, _proc_log(proc)
        assert needle in notices
        assert "ai-review-human-override target=" not in notices

    def test_a_person_is_recorded_exactly_as_before(self, tmp_path: Path) -> None:
        proc, notices = self._run(tmp_path, self._cmd(tail=""))

        assert proc.returncode == 0, _proc_log(proc)
        body = self._record(notices)["body"]
        assert "ai-review-agent-signoff" not in body
        assert "## Human judgment recorded" in body


class TestLanesNameTheAgentSignOff:
    """Run each same-repo lane's real "Resolve human override" step on a stubbed comment feed."""

    @pytest.mark.parametrize(
        "workflow",
        [
            "claude-review.yml",
            "codex-review.yml",
            "design-review.yml",
            "first-principles-review.yml",
            "ux-review.yml",
            "security-scope-review.yml",
        ],
    )
    @pytest.mark.parametrize(
        ("third_line", "want"),
        [
            (
                "<!-- ai-review-agent-signoff on_behalf_of=owner -->",
                "Agent sign-off on behalf of @owner",
            ),
            ("## Human judgment recorded", "Human judgment by @owner"),
        ],
    )
    def test_the_note_says_who_signed(
        self, tmp_path: Path, workflow: str, third_line: str, want: str
    ) -> None:
        bash = _bash()
        if bash is None:
            pytest.skip("the read block is Bash")
        body = (
            f"<!-- ai-review-human-override target=all head={HEAD} actor=owner source=42 -->\n"
            "<!-- ai-review-override-record class=false-positive issue=none "
            f"author_is_actor=false -->\n{third_line}\n"
        )
        (tmp_path / "reply.json").write_text(
            json.dumps([{"user": {"login": "github-actions[bot]"}, "body": body}]),
            encoding="utf-8",
        )
        _write_stub(tmp_path / "gh", f'cat "{tmp_path / "reply.json"}"\n')
        out = tmp_path / "out"
        out.touch()
        step = _step_script(_workflow(workflow), "Resolve human override")
        proc = subprocess.run(
            [bash, "-e", _script_file(tmp_path, "sleep() { :; }\n" + step)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=tmp_path,
            env=_child_env(
                {
                    "PATH": _stub_path(tmp_path),
                    "GH_TOKEN": "",
                    "GH_CONFIG_DIR": str(tmp_path),
                    "REPO": REPO,
                    "PR": "1",
                    "HEAD": HEAD,
                    "TMPDIR": str(tmp_path),
                    "GITHUB_OUTPUT": str(out),
                }
            ),
        )
        assert proc.returncode == 0, _proc_log(proc)
        outputs = _github_outputs(out)
        assert outputs["active"] == "true"
        assert outputs["by"] == want


class TestTheRerunStep:
    """Run the handler's real re-run step for a same-repo lane against a stubbed GitHub API."""

    def _run(
        self,
        tmp_path: Path,
        *,
        agent: bool,
        created_at: str,
        rerun_ok: bool = True,
    ):
        bash = _bash()
        if bash is None or shutil.which("jq") is None:
            pytest.skip("the re-run step is Bash and shells out to jq")
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        notices = tmp_path / "notices.txt"
        reruns = tmp_path / "reruns.txt"
        run = {
            "id": 77,
            "head_sha": HEAD,
            "status": "completed",
            "pull_requests": [{"number": 1}],
        }
        if created_at:
            run["created_at"] = created_at
        (tmp_path / "runs.json").write_text(
            json.dumps({"workflow_runs": [run]}), encoding="utf-8", newline="\n"
        )
        _write_stub(
            bin_dir / "gh",
            'case "$*" in\n'
            f'  *"/issues/1/comments"*) cat >> "{notices}"; printf "\\n--\\n" >> "{notices}"; exit 0 ;;\n'
            f'  *"/actions/runs/77/rerun"*) printf "%s\\n" "$*" >> "{reruns}"; '
            f'[ "$RERUN_OK" = "1" ] && exit 0; echo "gh: Forbidden (HTTP 403)" >&2; exit 1 ;;\n'
            f'  *"/actions/workflows/codex-review.yml/runs"*) cat "{tmp_path / "runs.json"}"; exit 0 ;;\n'
            '  *"pr-readiness.yml/dispatches"*) exit 0 ;;\n'
            "esac\n"
            'echo "unexpected gh call: $*" >&2\n'
            "exit 9\n",
        )
        step = _step_script(
            _workflow("ai-review-human-override.yml"),
            "Re-run line reviewers with the human decision",
        )
        proc = subprocess.run(
            [bash, "-e", _script_file(tmp_path, step)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=tmp_path,
            env=_child_env(
                {
                    **os.environ,
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                    "GH_TOKEN": "stub",
                    "REPO": REPO,
                    "PR": "1",
                    "HEAD": HEAD,
                    "HEAD_REPO": REPO,
                    "HEAD_REF": "feature",
                    "TARGET": "gpt",
                    "IS_FORK": "false",
                    "DEFAULT_BRANCH": "main",
                    "AGENT_SIGNOFF_RECORD": "true" if agent else "false",
                    "AGENT_SIGNOFF": str(AGENT_SIGNOFF_PATH),
                    "RERUN_OK": "1" if rerun_ok else "0",
                    # The step's mktemp error file lands in this test's own directory.
                    "TMPDIR": str(tmp_path),
                }
            ),
        )
        read = lambda p: p.read_text(encoding="utf-8") if p.exists() else ""  # noqa: E731
        return proc, read(notices), read(reruns)

    @pytest.mark.parametrize(
        "created_at",
        [
            "2026-12-19T11:18:40Z",
            # A created_at that cannot be read counts as old.
            "",
            "yesterday",
        ],
    )
    def test_an_agent_record_on_an_old_run_re_runs_and_says_why_the_note_differs(
        self, tmp_path: Path, created_at: str
    ) -> None:
        proc, notices, reruns = self._run(tmp_path, agent=True, created_at=created_at)
        assert proc.returncode == 0, _proc_log(proc)
        assert "actions/runs/77/rerun" in reruns
        assert notices.count("\n--\n") == 1, notices
        assert "started before agent sign-off reached `main`" in notices
        assert "Human judgment" in notices and "A new push starts fresh runs" in notices

    @pytest.mark.parametrize(
        ("agent", "created_at"),
        [
            (True, agent_signoff.SIGNOFF_SINCE),
            (True, "2026-12-20T00:00:00Z"),
            (False, "2026-12-01T00:00:00Z"),
        ],
    )
    def test_a_current_run_or_a_persons_record_posts_nothing(
        self, tmp_path: Path, agent: bool, created_at: str
    ) -> None:
        proc, notices, reruns = self._run(tmp_path, agent=agent, created_at=created_at)
        assert proc.returncode == 0, _proc_log(proc)
        assert "actions/runs/77/rerun" in reruns
        assert notices == ""

    @pytest.mark.parametrize(
        ("agent", "want", "never"),
        [
            (True, "Agent sign-off recorded, but", "Human judgment recorded"),
            (False, "Human judgment recorded, but", "Agent sign-off recorded"),
        ],
    )
    def test_the_rerun_failure_notice_names_the_record(
        self, tmp_path: Path, agent: bool, want: str, never: str
    ) -> None:
        proc, notices, _ = self._run(
            tmp_path, agent=agent, created_at="2026-12-20T00:00:00Z", rerun_ok=False
        )
        assert proc.returncode == 0, _proc_log(proc)
        assert want in notices and never not in notices, notices
        # A run that was not re-run gets no old-run notice: nothing will say anything.
        assert "started before agent sign-off" not in notices

    def test_an_old_run_that_cannot_be_re_run_says_a_re_run_would_not_help(
        self, tmp_path: Path
    ) -> None:
        proc, notices, _ = self._run(
            tmp_path, agent=True, created_at="2026-12-01T00:00:00Z", rerun_ok=False
        )
        assert proc.returncode == 0, _proc_log(proc)
        # GitHub refuses a re-run past its window, so no manual re-run is suggested:
        # the old-run notice names the push that works.
        assert "could not be re-run automatically" not in notices
        assert notices.count("\n--\n") == 1, notices
        assert "they could not be re-run" in notices
        assert "A new push starts fresh runs" in notices

    def test_a_current_run_that_cannot_be_re_run_still_names_a_manual_re_run(
        self, tmp_path: Path
    ) -> None:
        proc, notices, _ = self._run(
            tmp_path, agent=True, created_at="2026-12-20T00:00:00Z", rerun_ok=False
        )
        assert proc.returncode == 0, _proc_log(proc)
        assert "could not be re-run automatically: **GPT 6.2**" in notices


class TestFootersNameTheSignOff:
    """The GPT and Opus override footers say which kind of record the lane read."""

    @staticmethod
    def _footer(workflow: str, step_name: str, by: str, tmp_path: Path) -> str:
        bash = _bash()
        if bash is None:
            pytest.skip("the footer is Bash")
        step = _step_script(_workflow(workflow), step_name)
        start = step.index('case "$OVERRIDE_BY" in')
        # The case block and the one echo that follows it.
        end = step.index("\n", step.index("echo ", step.index("esac", start)))
        proc = subprocess.run(
            [bash, "-eu", _script_file(tmp_path, step[start:end])],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=_child_env({"PATH": os.environ.get("PATH", ""), "OVERRIDE_BY": by, "HEAD": HEAD}),
        )
        assert proc.returncode == 0, _proc_log(proc)
        return proc.stdout

    @pytest.mark.parametrize(
        ("workflow", "step_name"),
        [
            ("claude-review.yml", "Post Opus 5.5 review summary"),
            ("codex-review.yml", "Post/update review comment"),
        ],
    )
    @pytest.mark.parametrize(
        ("by", "want", "never"),
        [
            (
                "Agent sign-off on behalf of @owner",
                "an agent sign-off",
                "human decision",
            ),
            ("Human judgment by @owner", "an authorized human decision", "agent sign-off"),
            ("", "an authorized human decision", "agent sign-off"),
        ],
    )
    def test_the_footer_names_the_record_kind(
        self, tmp_path: Path, workflow: str, step_name: str, by: str, want: str, never: str
    ) -> None:
        footer = self._footer(workflow, step_name, by, tmp_path)
        assert want in footer and never not in footer, footer

    @pytest.mark.parametrize("workflow", ["claude-review.yml", "codex-review.yml"])
    def test_the_machine_read_verdict_token_is_unchanged(self, workflow: str) -> None:
        assert "human override accepted" in _workflow(workflow)


TEMPLATE = f"""## Sensitive change review
- Head commit: {HEAD}
- What rule changed: the git push floor now also blocks --mirror.
- Before -> after (what was allowed/blocked, now): --mirror was allowed, now it is blocked.
- Worst case if wrong (breaks commands / leaks secret / locks user out): a normal push could be blocked.
- Evidence checked (which sandbox result proves it): macOS Seatbelt run in the PR body, both cases.
- No regression:
  - Tools still work (which tools/commands were run, result): read, write, git status, git push all passed.
  - Backward compatible (old config / old data / old callers still work, how checked): old denied_commands.json loads unchanged.
  - Existing tests (which suites passed on this head): test_security and test_sandbox passed.
- How to undo: revert this one commit.
"""


def _pr(head_repo: str = REPO) -> dict:
    return {
        "number": 1,
        "head": {"sha": HEAD, "repo": {"full_name": head_repo}},
        "base": {"repo": {"full_name": REPO, "default_branch": "main"}},
        "user": {"login": OWNER},
    }


def _comment(body: str, login: str = OWNER) -> dict:
    return {"id": 900, "user": {"login": login, "type": "User"}, "body": body}


def _evaluate(comments=None, reviews=None, pr=None):
    return gate.evaluate(
        pr or _pr(),
        ["src/kiro_crew/sandbox.py"],
        reviews or [],
        lambda login: "write",
        head=HEAD,
        comments=comments if comments is not None else [_comment(TEMPLATE + "\n" + marked())],
    )


class TestSensitiveChangeAgentSignOff:
    def test_an_agent_template_passes_labelled(self) -> None:
        verdict = _evaluate()
        assert verdict.ok, verdict.messages
        assert "Agent sign-off on behalf of @owner" in verdict.messages[0]
        assert "not an approval" in verdict.messages[0]

    def test_a_persons_own_template_passes_as_before(self) -> None:
        verdict = _evaluate(comments=[_comment(TEMPLATE)])
        assert verdict.ok
        assert verdict.messages[0].startswith("@owner posted a complete reasoning template")

    @pytest.mark.parametrize(
        ("tail", "needle"),
        [
            (marked(login="someone-else"), "on behalf of @someone-else"),
            ("<!-- agent-signoff broken -->", "malformed"),
            (marked(permission=None), "Human permission:"),
        ],
    )
    def test_a_bad_marker_never_counts_as_the_authors_record(self, tail: str, needle: str) -> None:
        verdict = _evaluate(comments=[_comment(TEMPLATE + "\n" + tail)])
        assert not verdict.ok
        assert any(needle in m for m in verdict.messages), verdict.messages

    def test_a_head_named_only_in_the_sign_off_lines_does_not_count(self) -> None:
        stale = TEMPLATE.replace(HEAD, "b" * 40)
        tail = marked(permission=f'"yes" (answer to: "sign {HEAD}?")')
        verdict = _evaluate(comments=[_comment(stale + "\n" + tail)])
        assert not verdict.ok
        assert any("does not name the current head" in m for m in verdict.messages)

    def test_a_fork_pr_is_refused_whatever_is_posted(self) -> None:
        verdict = _evaluate(pr=_pr(head_repo="fork/r"))
        assert not verdict.ok and verdict.fork

    def test_an_agent_marked_approval_never_counts(self) -> None:
        review = {
            "user": {"login": "reviewer", "type": "User"},
            "state": "APPROVED",
            "commit_id": HEAD,
            "body": TEMPLATE + "\n" + marked(login="reviewer"),
        }
        verdict = _evaluate(comments=[], reviews=[review])
        assert not verdict.ok
        assert any("never counts as an approval" in m for m in verdict.messages), verdict.messages
        # A near-miss spelling is still an agent's mark.
        review["body"] = TEMPLATE + "\nreviewed <!--Agent-SignOff on_behalf_of=reviewer -->"
        assert not _evaluate(comments=[], reviews=[review]).ok

    def test_the_sign_off_lines_never_fill_an_empty_field(self) -> None:
        blank_undo = TEMPLATE.replace(
            "- How to undo: revert this one commit.\n", "- How to undo:\n"
        )
        verdict = _evaluate(comments=[_comment(blank_undo + marked())])
        assert not verdict.ok
        assert any("How to undo" in m for m in verdict.messages), verdict.messages
        # An attribution split by an HTML comment leaves no fragment to fill it either.
        split = marked(visible="Agent sign-off on behalf<!--\n-->\nof @owner.")
        assert not _evaluate(comments=[_comment(blank_undo + split)]).ok

    def test_a_marker_quoted_in_code_leaves_a_persons_record_as_before(self) -> None:
        quoted = f"\nThe agent syntax, for reference:\n\n```\n{marked()}\n```\n"
        verdict = _evaluate(comments=[_comment(TEMPLATE + quoted)])
        assert verdict.ok, verdict.messages
        assert verdict.messages[0].startswith("@owner posted a complete reasoning template")
        review = {
            "user": {"login": "reviewer", "type": "User"},
            "state": "APPROVED",
            "commit_id": HEAD,
            "body": TEMPLATE + f"\nNot an agent: `{marked(login='reviewer').splitlines()[0]}`",
        }
        assert _evaluate(comments=[], reviews=[review]).ok

    def test_an_inline_marker_never_passes_as_the_authors_record(self) -> None:
        verdict = _evaluate(comments=[_comment(TEMPLATE + "\nsee " + marked())])
        assert not verdict.ok
        assert any("must stand on a line of its own" in m for m in verdict.messages)

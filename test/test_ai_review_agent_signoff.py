"""Agent sign-off: an AI agent signs from its owner's account, labelled, under a recorded grant.

``.github/scripts/agent_signoff.py`` defines the marker and the grant; ``ai-review-human-override.yml``
and ``sensitive_change_review.py`` apply them. Each refusal case runs the real code path: the
handler step against a stubbed ``gh``, a lane's resolve step, and the gate's ``evaluate``.
"""

from __future__ import annotations

import json
import os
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
GRANT_PATH = "docs/decisions/2026-12-18-agents-may-sign-off-for-owner.md"
GRANT_URL = f"https://github.com/{REPO}/blob/main/{GRANT_PATH}"
GRANT_TEXT = "# Grant\n\nAgent sign-off grant: @owner\n"
REASON = "the finding does not apply to this change"
# A path that climbs out of docs/decisions, built from parts so the doc linter
# does not read it as a citation.
UP_AND_OUT = "/".join(["docs", "decisions", "..", "..", "AGENTS.md"])


def marked(login: str = OWNER, url: str = GRANT_URL, visible: str | None = None) -> str:
    """The two lines an agent adds to its comment."""
    shown = f"Agent sign-off on behalf of @{login}." if visible is None else visible
    return f"<!-- agent-signoff on_behalf_of={login} grant={url} -->\n{shown}"


class TestTheRules:
    def test_no_marker_is_a_persons_record(self) -> None:
        result = agent_signoff.parse_marker("plain text", OWNER, REPO, "main")
        assert result["present"] is False

    def test_a_valid_marker_names_its_grant(self) -> None:
        result = agent_signoff.parse_marker(f"x\n{marked()}\n", OWNER, REPO, "main")
        assert result["ok"] and result["grant_path"] == GRANT_PATH

    def test_crlf_lines_are_read(self) -> None:
        body = f"x\n{marked()}\n".replace("\n", "\r\n")
        assert agent_signoff.parse_marker(body, OWNER, REPO, "main")["ok"]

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
            ("<!-- agent-signoff on_behalf_of=owner -->", "malformed"),
            (marked() + "\n" + marked(), "more than one"),
            (marked(url="https://example.com/x"), "is not a link to an entry"),
            (
                marked(url=f"https://github.com/{REPO}/blob/feature/{GRANT_PATH}"),
                "the grant must be an entry on `main`",
            ),
            (
                marked(url=f"https://github.com/other/repo/blob/main/{GRANT_PATH}"),
                "the grant must be an entry on `main`",
            ),
            (
                marked(url=f"https://github.com/{REPO}/blob/main/{UP_AND_OUT}"),
                "is not a link to an entry",
            ),
        ],
    )
    def test_each_bad_marker_is_refused(self, body: str, needle: str) -> None:
        result = agent_signoff.parse_marker(body, OWNER, REPO, "main")
        assert result["present"] and not result["ok"]
        assert needle in result["notice"]

    def test_prose_about_agent_sign_off_is_still_a_persons_record(self) -> None:
        body = "I checked this myself; no agent sign-off on behalf of anyone was used."
        assert agent_signoff.parse_marker(body, OWNER, REPO, "main")["present"] is False

    def test_the_grant_must_name_the_login(self) -> None:
        assert agent_signoff.grant_problems(GRANT_TEXT, "Owner") == []
        assert agent_signoff.grant_problems(GRANT_TEXT, "someone-else")
        assert agent_signoff.grant_problems("Agent sign-off grant: @owner2\n", OWNER)

    def test_the_repository_grant_is_well_formed(self) -> None:
        entry = ROOT / "docs/decisions/2026-12-18-agents-may-sign-off-for-bolichen97.md"
        assert agent_signoff.grant_problems(entry.read_text(encoding="utf-8"), "bolichen97") == []

    def test_the_record_line_takes_only_a_login_and_a_grant_path(self) -> None:
        line = agent_signoff.render_record(OWNER, GRANT_PATH)
        assert line == f"<!-- ai-review-agent-signoff on_behalf_of=owner grant={GRANT_PATH} -->"
        for bad in (("x y", GRANT_PATH), (OWNER, "docs/x.md"), (OWNER, GRANT_PATH + " -->")):
            with pytest.raises(ValueError):
                agent_signoff.render_record(*bad)


class TestTheOverrideHandler:
    """Run the real "Validate and record the decision" step against a stubbed GitHub API."""

    def _run(
        self,
        tmp_path: Path,
        body: str,
        *,
        actor: str = OWNER,
        grant_mode: str = "ok",
        grant_text: str = GRANT_TEXT,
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
        grant_reads = tmp_path / "grant-reads"
        grant_reads.touch()
        (tmp_path / "grant.md").write_text(grant_text, encoding="utf-8", newline="\n")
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
            "  */contents/docs/decisions/*)\n"
            f'    printf "%s\\n" "$*" >> "{grant_reads}"\n'
            '    case "$GRANT_MODE" in\n'
            f'      ok) cat "{tmp_path / "grant.md"}"; exit 0 ;;\n'
            '      notfound) echo "gh: Not Found (HTTP 404)" >&2; exit 1 ;;\n'
            '      *) echo "gh: Bad Gateway (HTTP 502)" >&2; exit 1 ;;\n'
            "    esac ;;\n"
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
                    "GRANT_MODE": grant_mode,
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
                    "WORKFLOW_SHA": "c" * 40,
                    "DEFAULT_BRANCH": "main",
                    "GITHUB_OUTPUT": str(out_file),
                }
            ),
        )
        return proc, notices.read_text(encoding="utf-8"), grant_reads.read_text(encoding="utf-8")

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

    def test_a_granted_agent_sign_off_is_recorded_as_one(self, tmp_path: Path) -> None:
        proc, notices, grant_reads = self._run(tmp_path, self._cmd())

        assert proc.returncode == 0, _proc_log(proc)
        record = self._record(notices)
        lines = record["body"].split("\n")
        assert lines[0] == (
            f"<!-- ai-review-human-override target=gpt head={HEAD} actor={OWNER} source=42 -->"
        )
        assert lines[1].endswith("author_is_actor=true -->")
        assert lines[2] == f"<!-- ai-review-agent-signoff on_behalf_of=owner grant={GRANT_PATH} -->"
        assert "## Agent sign-off recorded" in record["body"]
        assert "Human judgment recorded" not in record["body"]
        # The grant is read at the commit the workflow runs from.
        assert f"contents/{GRANT_PATH}?ref={'c' * 40}" in grant_reads
        assert review_contract.parse_override_record(record) == ("gpt", HEAD, OWNER)

    @pytest.mark.parametrize(
        ("kwargs", "cmd_kwargs", "needle"),
        [
            ({}, {"tail": marked(login="someone-else")}, "on behalf of @someone-else"),
            ({}, {"tail": "<!-- agent-signoff broken -->"}, "malformed"),
            (
                {},
                {"tail": "Agent sign-off on behalf of @owner."},
                "must stand on a line of its own",
            ),
            ({"grant_mode": "notfound"}, {}, "is not an entry on `main`"),
            ({"grant_mode": "flaky"}, {}, "could not be READ"),
            ({"grant_text": "Agent sign-off grant: @someone-else\n"}, {}, "does not grant"),
            ({"head_repo": "fork/r"}, {}, "fork pull request"),
            ({}, {"lane": "all"}, "never `all`"),
            ({"permission": "read"}, {}, "only a repository writer"),
        ],
    )
    def test_each_refusal_records_nothing(
        self, tmp_path: Path, kwargs: dict, cmd_kwargs: dict, needle: str
    ) -> None:
        proc, notices, _ = self._run(tmp_path, self._cmd(**cmd_kwargs), **kwargs)

        assert proc.returncode == 1, _proc_log(proc)
        assert needle in notices
        assert "ai-review-human-override target=" not in notices

    def test_a_person_is_recorded_exactly_as_before(self, tmp_path: Path) -> None:
        proc, notices, grant_reads = self._run(tmp_path, self._cmd(tail=""))

        assert proc.returncode == 0, _proc_log(proc)
        body = self._record(notices)["body"]
        assert "ai-review-agent-signoff" not in body
        assert "## Human judgment recorded" in body
        assert grant_reads == ""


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
                f"<!-- ai-review-agent-signoff on_behalf_of=owner grant={GRANT_PATH} -->",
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


def _grants(path: str) -> str | None:
    return GRANT_TEXT if path == GRANT_PATH else None


def _evaluate(comments=None, reviews=None, pr=None, read_grant=_grants):
    return gate.evaluate(
        pr or _pr(),
        ["src/kiro_crew/sandbox.py"],
        reviews or [],
        lambda login: "write",
        head=HEAD,
        comments=comments if comments is not None else [_comment(TEMPLATE + "\n" + marked())],
        read_grant=read_grant,
    )


class TestSensitiveChangeAgentSignOff:
    def test_a_granted_agent_template_passes_labelled(self) -> None:
        verdict = _evaluate()
        assert verdict.ok, verdict.messages
        assert "Agent sign-off on behalf of @owner" in verdict.messages[0]
        assert "not an approval" in verdict.messages[0]

    def test_a_persons_own_template_passes_as_before(self) -> None:
        verdict = _evaluate(comments=[_comment(TEMPLATE)])
        assert verdict.ok
        assert verdict.messages[0].startswith("@owner posted a complete reasoning template")

    @pytest.mark.parametrize(
        ("tail", "read_grant", "needle"),
        [
            (marked(login="someone-else"), _grants, "on behalf of @someone-else"),
            ("<!-- agent-signoff broken -->", _grants, "malformed"),
            (marked(), lambda path: None, "is not on the default branch"),
            (marked(), lambda path: "Agent sign-off grant: @x\n", "has no line"),
        ],
    )
    def test_a_bad_marker_never_counts_as_the_authors_record(
        self, tail: str, read_grant, needle: str
    ) -> None:
        verdict = _evaluate(comments=[_comment(TEMPLATE + "\n" + tail)], read_grant=read_grant)
        assert not verdict.ok
        assert any(needle in m for m in verdict.messages), verdict.messages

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

    def test_an_inline_marker_never_passes_as_the_authors_record(self) -> None:
        verdict = _evaluate(comments=[_comment(TEMPLATE + "\nsee " + marked())])
        assert not verdict.ok
        assert any("must stand on a line of its own" in m for m in verdict.messages)

    def test_the_grant_reader_stays_inside_docs_decisions(self) -> None:
        assert gate.read_grant_file(UP_AND_OUT) is None
        assert gate.read_grant_file(
            "docs/decisions/2026-12-18-agents-may-sign-off-for-bolichen97.md"
        )

    def test_the_checker_checks_out_the_grant_entries(self) -> None:
        assert "            docs/decisions\n" in _workflow("sensitive-change-review.yml")

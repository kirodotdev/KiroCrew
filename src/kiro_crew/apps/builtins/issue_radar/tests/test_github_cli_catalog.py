"""Every ``gh`` argv this app builds is a command its manifest declares to ``ctx.github_cli``.

The gateway runs ``gh`` for an installed app only for an argv that matches, whole, one of
the frozen catalog commands the manifest lists in ``permissions.githubCli``
(``kiro_crew.apps.github_cli_commands``). This drives every GitHub client function through
a recording runner and matches each argv it built against the manifest's own list, so a
new call shape fails here before the catalog refuses it at run time, and a listed entry
that no call builds fails too.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.apps import github_cli_commands as catalog
from kiro_crew.apps.builtins.issue_radar.backend import comment_batch
from kiro_crew.apps.builtins.issue_radar.backend import github_client as gc
from kiro_crew.apps.builtins.issue_radar.backend import github_transport
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_MANIFEST = Path(__file__).resolve().parent.parent / "app.json"
_SHA = "a" * 40
_CURSOR = "Y3Vyc29yOnYyOpHOAA=="


def _declared() -> list[str]:
    return json.loads(_MANIFEST.read_text(encoding="utf-8"))["permissions"]["githubCli"]


@pytest.fixture()
def built(monkeypatch) -> list[tuple[list[str], str | None]]:
    """Every argv (after ``gh``) the client builds, answered so each path runs to its end."""
    seen: list[tuple[list[str], str | None]] = []

    def _run(argv, *, timeout, input_text, gh_bin):
        args = list(argv[1:])
        seen.append((args, input_text))
        joined = " ".join(args)
        out = ""
        if args[:2] == ["api", "user"]:
            out = "octocat\n"
        elif "graphql" in args:
            out = '{"data": {}}'
            if "issues(states:OPEN" in joined and "after=" not in joined:
                page = {"pageInfo": {"hasNextPage": True, "endCursor": _CURSOR}, "nodes": []}
                out = json.dumps({"data": {"repository": {"issues": page}}})
        elif args[:4] == ["api", "--method", "POST", "repos/o/r/labels"]:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="HTTP 422")
        elif "merge-async" in joined and "PUT" in args:
            out = json.dumps({"uuid": "abc-123"})
        elif joined.endswith("repos/o/r/pulls/7"):
            out = json.dumps({"node_id": "PR_kwDOAbc", "head": {"sha": _SHA}})
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    monkeypatch.setattr(github_transport, "run", _run)
    return seen


_CALLS: list[Any] = [
    lambda: gc.verify_repo_access("o", "r"),
    lambda: gc.get_current_login(),
    lambda: gc.list_open_issues("o", "r"),
    lambda: gc.list_open_issues_first_page("o", "r"),
    lambda: gc.list_closed_issues("o", "r"),
    lambda: gc.probe_open_list("o", "r", "issue"),
    lambda: gc.probe_open_list("o", "r", "pr"),
    lambda: gc.list_recent_open_issues("o", "r", limit=30),
    lambda: gc.list_repo_comments_since(
        "o", "r", since="2026-01-02T03:04:05Z", page=2, mention="Crew-Bot"
    ),
    lambda: gc.list_repo_comments_since("o", "r", since="2026-01-02T03:04:05Z", page=1, mention=""),
    lambda: gc.list_contributed_repos("octocat"),
    lambda: gc.list_repo_labels("o", "r"),
    lambda: gc.list_repo_collaborators("o", "r"),
    lambda: gc.get_issue_detail("o", "r", 5),
    lambda: gc.get_ref_summary("o", "r", 5),
    lambda: gc.list_issue_timeline("o", "r", 5),
    lambda: gc.list_pr_timeline("o", "r", 5),
    lambda: gc.list_issue_blocked_by("o", "r", 5),
    lambda: gc.list_open_pulls("o", "r"),
    lambda: gc.list_open_pulls_first_page("o", "r"),
    lambda: gc.list_closed_pulls("o", "r"),
    lambda: gc.get_pr_detail("o", "r", 7),
    lambda: gc.list_pr_checks("o", "r", _SHA),
    lambda: gc.search_pulls(
        "o", "r", state="open", author="alice", assignee="bob", review_requested="carol", limit=301
    ),
    lambda: gc.search_pulls("o", "r", state="closed", author="alice", limit=301),
    lambda: gc.search_pulls("o", "r", state="merged", review_requested="carol", limit=301),
    lambda: gc.list_pr_workflow_runs("o", "r", _SHA),
    lambda: gc.list_recent_workflow_runs("o", "r"),
    lambda: gc.fetch_pr_summaries("o", "r", "open"),
    lambda: gc.fetch_pr_summaries("o", "r", "closed"),
    lambda: gc.fetch_pr_readiness("o", "r", "open"),
    lambda: gc.fetch_pr_readiness("o", "r", "closed"),
    lambda: gc.fetch_pr_readiness_by_number("o", "r", [1, 22, 333]),
    lambda: gc.fetch_pr_summaries_by_number("o", "r", [1, 22, 333]),
    lambda: gc._batch_dependency_graph("o", "r", timeout=FALLBACK_TIMEOUT_SECS),
    lambda: gc.search_viewer_open_pull_heads([("o", "r"), ("o2", "r2")]),
    lambda: gc.add_issue_labels("o", "r", 5, ["bug"]),
    lambda: gc.remove_issue_label("o", "r", 5, "area/ui x"),
    lambda: gc.set_issue_state("o", "r", 5, "closed", "completed"),
    lambda: gc.set_issue_assignees("o", "r", 5, ["alice"]),
    lambda: gc.create_label("o", "r", "bug", "ff0000", "d"),
    lambda: gc.set_pr_state("o", "r", 7, "closed"),
    lambda: gc.submit_pr_review("o", "r", 7, "COMMENT", "x", _SHA),
    lambda: gc.add_issue_comment("o", "r", 5, "hi"),
    lambda: gc.reply_to_comment_thread("o", "r", 7, comment_batch.TARGET_PULL, "123", "hi"),
    lambda: gc.merge_pull_request("o", "r", 7, "squash", _SHA),
    lambda: gc.enable_auto_merge("o", "r", 7, "squash"),
    lambda: gc.disable_auto_merge("o", "r", 7),
    lambda: gc.cancel_workflow_run("o", "r", 99),
    lambda: gc.rerun_workflow_run("o", "r", 99, failed_only=False),
    lambda: gc.rerun_workflow_run("o", "r", 99, failed_only=True),
]


def test_every_built_argv_is_a_declared_command(built) -> None:
    for call in _CALLS:
        try:
            call()
        except Exception:  # noqa: BLE001 - an answer a reader rejects still built its argv
            pass
    declared = _declared()
    used: set[str] = set()
    assert built
    for args, stdin in built:
        matched = catalog.match(args, declared)
        assert matched is not None, f"not a declared command: {args}"
        command, hostname = matched.command, matched.hostname
        assert matched.args == tuple(args), "the copy's argv is already canonical"
        assert hostname == ""
        assert stdin is None or command.reads_stdin, command.id
        used.add(command.id)
    assert declared == catalog.declared_commands(declared)
    assert set(declared) == used

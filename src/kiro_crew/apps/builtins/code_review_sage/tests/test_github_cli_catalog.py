"""Every ``gh`` argv this app builds is a command its manifest declares to ``ctx.github_cli``.

The gateway runs ``gh`` for an installed app only for an argv that matches, whole, one of
the frozen catalog commands the manifest lists in ``permissions.githubCli``
(``kiro_crew.apps.github_cli_commands``). This drives every reader through a recording
runner and matches each argv against the manifest's own list.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.apps import github_cli_commands as catalog

_APP_ROOT = Path(__file__).resolve().parent.parent
if str(_APP_ROOT) not in sys.path:
    sys.path.insert(0, str(_APP_ROOT))

from sage_lib import discovery, pipeline, review_driver  # noqa: E402  (app root added above)

_FAKE_GH = os.path.abspath(os.path.join(os.sep, "usr", "bin", "gh"))


def _declared() -> list[str]:
    manifest = json.loads((_APP_ROOT / "app.json").read_text(encoding="utf-8"))
    return manifest["permissions"]["githubCli"]


@pytest.fixture()
def built(monkeypatch) -> list[list[str]]:
    seen: list[list[str]] = []

    def _run(argv, *, timeout):
        seen.append(list(argv[1:]))
        out = ""
        if argv[1:3] == ["api", "user"]:
            out = "octocat\n"
        elif argv[1:3] == ["search", "prs"]:
            out = "[]"
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    monkeypatch.setattr(discovery, "gh_bin", lambda: _FAKE_GH)
    monkeypatch.setattr(discovery, "_run_gh", _run)
    return seen


def test_every_built_argv_is_a_declared_command(built) -> None:
    calls = (
        lambda: discovery.current_login(),
        lambda: discovery.list_user_repos(),
        lambda: discovery.list_user_repos(limit=7),
        lambda: discovery.list_contributed_repos("octocat"),
        lambda: discovery.list_review_requested(),
        lambda: pipeline.list_open_prs("o", "r", host="github.com"),
        lambda: pipeline.list_open_prs("o", "r", host="ghe.example.test"),
        lambda: review_driver._pull_revisions("github.com", "o", "r", 7),
        lambda: discovery.run_gh_json(
            "repos/o/r/pulls/7/reviews", jq=".[]", paginate=True, host="github.com"
        ),
        lambda: discovery.run_gh_json(
            "repos/o/r/pulls/7/reviews/55/comments", jq=".[]", paginate=True, host="github.com"
        ),
        lambda: discovery.run_gh_json(
            "repos/o/r/pulls/7/files", jq=".[]", paginate=True, host="github.com"
        ),
    )
    for call in calls:
        try:
            call()
        except Exception:  # noqa: BLE001 - an answer a reader rejects still built its argv
            pass
    declared = _declared()
    used: set[str] = set()
    assert built
    for args in built:
        matched = catalog.match(args, declared)
        assert matched is not None, f"not a declared command: {args}"
        assert matched.args == tuple(args), "the copy's argv is already canonical"
        used.add(matched.command.id)
    assert declared == catalog.declared_commands(declared)
    assert set(declared) == used

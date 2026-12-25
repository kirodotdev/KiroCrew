"""The completion message never lists a home- or variable-relative path as a root path.

`_collect_artifact_paths` fills the "Artifacts (open with your file tools):" list
of a finished workflow's `[Workflow completion event]`. A result that says
``~/reports/q3.md`` names a file under the home folder; listing it as
``/reports/q3.md`` sends the launching agent to a file at the filesystem root
that does not exist. The same holds for ``${HOME}/...``, ``$(pwd)/...`` and
``%USERPROFILE%/...``.
An absolute path is listed as before, whatever punctuation stands before it.
"""

from __future__ import annotations

import pytest
from named_cases_helpers import named_cases

from kiro_crew import platform_compat
from kiro_crew.dashboard.workflow_inject import _collect_artifact_paths, _summarize


def _paths(text: str) -> list[str]:
    out: list[str] = []
    _collect_artifact_paths(text, out)
    return out


@pytest.fixture(params=[False, True], ids=["posix-gateway", "windows-gateway"])
def gateway(request, monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", request.param)
    return request.param


@pytest.mark.parametrize(
    "text",
    [
        "Saved the report to ~/reports/q3.md",
        "wrote ${HOME}/out/summary.json",
        "see $(pwd)/build/index.html",
        "notes in ~/C++/notes/q3.md",
        "draft at ~/proj-/drafts/q3.md",
        "mail in ~/me@host/inbox/q3.md",
        "kept in ${HOME}/a:b/c/q3.md",
        "Wrote %USERPROFILE%/reports/q3.md",
    ],
    ids=[
        "tilde",
        "braced-var",
        "command-subst",
        "plus-folder",
        "dash-folder",
        "at-folder",
        "colon-folder",
        "percent-var",
    ],
)
def test_a_relative_path_is_not_listed_cut_to_the_root(gateway, text: str) -> None:
    assert _paths(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "Saved the report to /tmp/out/q3.md",
        "(/tmp/out/q3.md)",
        "`/tmp/out/q3.md`",
        '"/tmp/out/q3.md"',
        "path=/tmp/out/q3.md",
        "[report](/tmp/out/q3.md)",
        "{/tmp/out/q3.md}",
        *named_cases(
            "test_an_absolute_path_after_a_relative_one_is_still_listed",
            "text",
            [
                "~/reports/q3.md /tmp/out/q3.md",
                "(~/reports/q3.md, /tmp/out/q3.md)",
                "`$(pwd)/q3.md` and `/tmp/out/q3.md`",
                '["~/reports/q3.md","/tmp/out/q3.md"]',
            ],
        ),
    ],
)
def test_an_absolute_path_is_still_listed(gateway, text: str) -> None:
    assert _paths(text) == ["/tmp/out/q3.md"]


def test_the_completion_message_lists_no_root_path_for_a_home_file(gateway) -> None:
    msg = _summarize(
        {
            "run_id": "wf_000042",
            "name": "report",
            "status": "finished",
            "result": {"report": "~/reports/q3.md", "data": "/tmp/out/q3.csv"},
        }
    )
    assert "- `/reports/q3.md`" not in msg, msg
    assert "- `/tmp/out/q3.csv`" in msg, msg

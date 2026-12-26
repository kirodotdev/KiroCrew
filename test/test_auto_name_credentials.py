"""A run name is chosen from the spec with its credentials already taken out."""

from __future__ import annotations

import pytest
from redaction_structured_cases import PEM_BEGIN, PEM_BODY, PEM_END

from kiro_crew.dashboard.handlers_project import _run_to_project
from kiro_crew.task_planner import auto_name
from kiro_crew.task_reporter import notify
from kiro_crew.taskrunner import TaskRun
from kiro_crew.testing.synthetic_credentials import github_classic


def test_a_private_key_line_is_not_a_run_name() -> None:
    spec = f"{PEM_BEGIN}\n{PEM_BODY}\n{PEM_END}\nrotate the deploy key\n"
    name = auto_name(spec)
    assert all(line[:12] not in name for line in PEM_BODY.split("\n"))
    assert name == "rotate the deploy key"


def test_a_key_with_no_end_gives_an_empty_name() -> None:
    assert auto_name(f"{PEM_BEGIN}\n{PEM_BODY}\n") == ""


def test_a_token_heading_names_nothing_of_the_token() -> None:
    token = github_classic()
    name = auto_name(f"# Task: use {token} to publish\n")
    assert token[:12] not in name and name


def test_a_long_public_link_as_heading_still_names_the_run() -> None:
    url = "https://docs.example.com/guides/" + "section/" * 20 + "index.html"
    assert auto_name(f"# {url}\nmore\n") == url[:60]


def test_a_long_hyphenated_file_name_heading_names_the_run() -> None:
    title = "-".join(["release", "notes", "draft"] * 8) + ".md"
    assert auto_name(f"# {title}\n") == title[:60]


def test_a_long_spec_file_name_names_the_run() -> None:
    stem = "-".join(["migrate", "billing", "tables"] * 6)
    assert auto_name("plain body", f"/specs/{stem}.md").lower() == stem[:60]


def test_a_key_inside_a_long_run_leaves_no_part_of_it_in_the_name() -> None:
    key = github_classic()
    name = auto_name(f"# deploy-notes-{key}-" + "x" * 80 + "\n")
    assert name
    assert all(key[i : i + 8] not in name for i in range(len(key) - 7))


_KEY_SPEC = f"{PEM_BEGIN}\n{PEM_BODY}\n"


def _unnamed_run(spec_path: str = "") -> TaskRun:
    return TaskRun(
        spec_path=spec_path, spec_content=_KEY_SPEC, task_id="t1", name=auto_name(_KEY_SPEC)
    )


def _no_key_body(text: str) -> bool:
    return all(line[:12] not in text for line in PEM_BODY.split("\n"))


def test_an_unnamed_run_is_listed_by_its_task_id() -> None:
    shown = _run_to_project(_unnamed_run())["name"]
    assert shown == "t1" and _no_key_body(shown)


@pytest.mark.asyncio
async def test_an_unnamed_run_is_notified_under_its_spec_file_name() -> None:
    seen: list[str] = []

    async def callback(title: str, _body: str, *_a, **_k) -> None:
        seen.append(title)

    await notify("done", "body", _unnamed_run("/specs/rotate_keys.md"), callback)
    assert seen and seen[0].startswith("[rotate_keys] ") and _no_key_body(seen[0])


@pytest.mark.asyncio
async def test_an_unnamed_run_begins_its_workflow_under_its_task_id() -> None:
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.taskrunner_parts.workflow_port import _workflow_begin

    service = MagicMock()
    service.begin_host_run = AsyncMock(return_value="wf1")
    host = MagicMock(_workflow_service=service)
    await _workflow_begin(host, _unnamed_run())
    assert service.begin_host_run.await_args.kwargs["name"] == "t1"

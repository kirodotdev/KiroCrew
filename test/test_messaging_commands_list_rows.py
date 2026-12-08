"""``/cron list``, ``/spawn list`` and the ``/spawn`` echoes keep each entry on one line.

These replies are shared by every chat bridge. A cron message or a sub-agent task is
free-form text and often spans lines (a briefing with a bullet list, a code block, a
quote), so each reply quotes it as a one-line preview: a line break inside a row ends
the row early and leaves its schedule tail on a later line, or inside a code block or
quote that the text opened.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from kiro_crew.cron import CronService
from kiro_crew.messaging.commands import (
    _CRON_MESSAGE_PREVIEW_CHARS,
    _SPAWN_ECHO_CHARS,
    _SPAWN_TASK_PREVIEW_CHARS,
    _cron_list,
    spawn_task_reply,
)
from kiro_crew.subagent_wait_reasons import QUEUED_REASON_LOW_MEMORY
from kiro_crew.telegram.renderer import md_to_telegram_html_safe

MULTI_LINE_TEXTS = {
    "bullets": "Morning briefing:\n- weather\n- calendar\n- open PRs for the team today",
    "heading": "# Daily digest\nSummarise the overnight alerts and post them here",
    "fence": "```bash\nls -la\n```\nthen report the result to me every morning",
    "long_fence": "```python\nprint('a line long enough to run past where a preview is cut')\n```",
    "quote": "> quote\n> more quote lines in a row here for the scheduled job",
    "blank_line": "Check the build.\n\nIf it is red, ping me with the failing job name.",
}


@pytest.fixture
def cron_service(tmp_path):
    svc = CronService(base_dir=tmp_path)
    jobs = {
        name: svc.add_job(name, text, cron_expr="*/5 * * * *")
        for name, text in MULTI_LINE_TEXTS.items()
    }
    jobs["single"] = svc.add_job(
        "single", "Check the build and tell me the result", cron_expr="*/5 * * * *"
    )
    return svc, jobs


def _message_cell(svc: CronService, job_id: str) -> str:
    """The message cell of *job_id*'s row: ``status `id` | `schedule` | message | ⏭ …``."""
    (row,) = [line for line in _cron_list(svc, {}).splitlines() if job_id in line]
    return row.split(" | ")[2]


def test_every_cron_job_is_one_row_with_its_schedule_tail(cron_service):
    svc, jobs = cron_service
    lines = _cron_list(svc, {}).splitlines()
    assert lines[0] == "*Your cron jobs:*"
    rows = lines[1:]
    assert len(rows) == len(jobs), rows
    for name, job in jobs.items():
        (row,) = [line for line in rows if job.id in line]
        assert "⏭ in" in row, (name, row)


def test_a_telegram_cron_list_has_no_row_inside_a_quote_or_code_block(cron_service):
    svc, jobs = cron_service
    html = md_to_telegram_html_safe(_cron_list(svc, {}))
    assert "<blockquote>" not in html and "<pre>" not in html, html
    rows = html.splitlines()[1:]
    assert len(rows) == len(jobs), rows
    assert all("⏭ in" in row for row in rows), rows
    (fence_row,) = [row for row in rows if jobs["fence"].id in row]
    assert "ls -la" in fence_row, fence_row


@pytest.mark.parametrize(
    "message",
    [
        "Check the build and tell me the result",
        "Run `make test` and tell me the result",
        "a" * _CRON_MESSAGE_PREVIEW_CHARS,
    ],
    ids=["shorter_than_the_preview", "with_inline_code", "as_long_as_the_preview"],
)
def test_a_single_line_message_that_fits_the_preview_is_shown_as_written(tmp_path, message):
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job("single", message, cron_expr="*/5 * * * *")
    assert _message_cell(svc, job.id) == message


def test_a_longer_single_line_message_shows_its_first_preview_characters_then_an_ellipsis(
    tmp_path,
):
    message = "Check the build, then tell me the result and the name of every failing job"
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job("long", message, cron_expr="*/5 * * * *")
    assert _message_cell(svc, job.id) == message[:_CRON_MESSAGE_PREVIEW_CHARS] + "…"


def _running_subagents() -> SimpleNamespace:
    """A manager whose running sub-agents carry the multi-line texts as their tasks."""
    running = [
        SimpleNamespace(id=f"a{i}", started=0.0, task=text)
        for i, text in enumerate(MULTI_LINE_TEXTS.values())
    ]
    return SimpleNamespace(running=running)


@pytest.mark.asyncio
async def test_every_running_subagent_is_one_row():
    manager = _running_subagents()
    reply = await spawn_task_reply("list", manager) or ""
    rows = reply.splitlines()[1:]
    assert len(rows) == len(manager.running), rows
    assert all(re.match(r"🔹 `a\d`", row) for row in rows), rows


@pytest.mark.asyncio
async def test_a_long_task_shows_its_first_preview_characters_then_an_ellipsis():
    task = "Review each open pull request and sum it up in one short line. " * 3
    one_line = " ".join(task.split())
    listing = SimpleNamespace(running=[SimpleNamespace(id="a0", started=0.0, task=task)])
    (row,) = (await spawn_task_reply("list", listing) or "").splitlines()[1:]
    assert row.split(" | ")[2] == one_line[:_SPAWN_TASK_PREVIEW_CHARS] + "…", row
    info = SimpleNamespace(id="s1", done=False, error="", queued=False, queued_reason="")
    spawner = SimpleNamespace(spawn=lambda _task, **_kwargs: info, max_concurrent=4)
    echo = (await spawn_task_reply(task, spawner) or "").splitlines()[1]
    assert echo == f"_{one_line[:_SPAWN_ECHO_CHARS]}…_", echo


@pytest.mark.asyncio
async def test_a_telegram_spawn_list_has_no_row_inside_a_quote_or_code_block():
    manager = _running_subagents()
    html = md_to_telegram_html_safe(await spawn_task_reply("list", manager) or "")
    assert "<blockquote>" not in html and "<pre>" not in html, html
    assert len(html.splitlines()[1:]) == len(manager.running), html


@pytest.mark.asyncio
@pytest.mark.parametrize("task", list(MULTI_LINE_TEXTS.values()), ids=list(MULTI_LINE_TEXTS))
@pytest.mark.parametrize("queued", [False, True], ids=["spawned", "queued"])
async def test_the_spawn_echo_quotes_the_task_on_one_line(task, queued):
    info = SimpleNamespace(
        id="s1",
        done=False,
        error="",
        queued=queued,
        queued_reason=QUEUED_REASON_LOW_MEMORY if queued else "",
        queued_reason_detail="low memory: 3.2 GB available, need 4 GB" if queued else "",
    )
    manager = SimpleNamespace(spawn=lambda _task, **_kwargs: info, max_concurrent=4)
    reply = await spawn_task_reply(task, manager) or ""
    lines = reply.splitlines()
    assert len(lines) == 2, reply
    assert lines[0].startswith("⏳ Queued subagent" if queued else "🚀 Spawned subagent"), reply
    assert lines[1].startswith("_") and lines[1].endswith("_"), reply
    html = md_to_telegram_html_safe(reply)
    assert "<blockquote>" not in html and "<pre>" not in html, html

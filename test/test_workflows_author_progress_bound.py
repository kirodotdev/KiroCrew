"""The progress lines of a failing authoring loop carry a bounded error list.

Each failed attempt keeps at most ``_AUTHOR_ERRORS_PER_ATTEMPT`` errors, each cut
to ``_AUTHOR_ERROR_CHARS`` characters, plus one ``+N more errors`` marker. The
line that tells the person the script was invalid is built from that list, and a
run stores it as a ``log`` event, so its size does not grow with the validator's
error count. The retry prompt still carries every error whole.
"""

from __future__ import annotations

import pytest

import kiro_crew.workflows.service as svc_mod
from kiro_crew.testing.wait import async_wait_until
from kiro_crew.workflows.service import (
    _AUTHOR_ERROR_CHARS,
    _AUTHOR_ERRORS_PER_ATTEMPT,
    _AUTHOR_RETRIES,
    WorkflowService,
)
from kiro_crew.workflows.validate import validate

pytestmark = pytest.mark.asyncio

_ATTEMPTS = _AUTHOR_RETRIES + 1
_GOOD = (
    'META = {"name": "demo", "description": "d"}\n'
    "async def workflow(ctx):\n"
    "    ctx.log('hi')\n"
    "    return {'ok': True}\n"
)
_LONG_NAME = "a" * 400


class _Provider:
    pass


class _Sessions:
    async def get_or_create(self, key, **kw):
        return _Provider(), True, False

    def release(self, key, *, cleanup=False):
        pass

    async def destroy(self, key):
        pass


def _reply(count: int) -> str:
    """A script with ``count`` validator errors, each naming a long dunder."""
    bad = "\n".join(f"x{i} = __e{i}_{_LONG_NAME}__" for i in range(count))
    return bad + "\n" + _GOOD


def _import_reply(count: int) -> str:
    """A script with ``count`` validator errors, each a short import line."""
    return "".join(f"import os{i}\n" for i in range(count)) + _GOOD


def _stub_model(monkeypatch, reply: str) -> list[str]:
    prompts: list[str] = []

    async def generate(provider, message, **kwargs):
        prompts.append(message)
        return reply

    monkeypatch.setattr(svc_mod, "stream_and_collect", generate)
    return prompts


def _marker(count: int) -> str:
    return f"+{count - _AUTHOR_ERRORS_PER_ATTEMPT} more errors"


def _invalid_lines(messages: list[str]) -> list[str]:
    return [m for m in messages if m.startswith("Script was invalid (")]


def _bound(count: int) -> int:
    """The longest progress line for ``count`` long errors, from the constants."""
    frame = "Script was invalid () — revising (attempt 2/3)…"
    separators = 2 * _AUTHOR_ERRORS_PER_ATTEMPT
    return (
        len(frame)
        + _AUTHOR_ERRORS_PER_ATTEMPT * _AUTHOR_ERROR_CHARS
        + separators
        + len(_marker(count))
    )


async def _author_lines(
    monkeypatch, count: int, *, long_errors: bool = True
) -> tuple[dict, list[str], list[str]]:
    prompts = _stub_model(monkeypatch, (_reply if long_errors else _import_reply)(count))
    svc = WorkflowService(sessions=_Sessions(), persist=False)
    messages: list[str] = []
    out = await svc.author("make a thing", on_progress=messages.append)
    return out, messages, prompts


async def test_progress_line_is_bounded_and_counts_the_rest(monkeypatch) -> None:
    """Twelve long errors give a line within the constants' bound, with the marker."""
    count = _AUTHOR_ERRORS_PER_ATTEMPT + 7
    _out, messages, _prompts = await _author_lines(monkeypatch, count)

    lines = _invalid_lines(messages)
    assert len(lines) == _AUTHOR_RETRIES
    for line in lines:
        assert len(line) <= _bound(count)
        assert f"; {_marker(count)})" in line
        assert f"__e{_AUTHOR_ERRORS_PER_ATTEMPT - 1}_" in line
        assert f"__e{_AUTHOR_ERRORS_PER_ATTEMPT}_" not in line


async def test_progress_line_does_not_grow_with_the_error_count(monkeypatch) -> None:
    """Four thousand errors give a line as long as four hundred do, but for the count."""
    _o1, small, _p1 = await _author_lines(monkeypatch, 400, long_errors=False)
    _o2, large, _p2 = await _author_lines(monkeypatch, 4000, long_errors=False)

    assert len(_invalid_lines(large)) == _AUTHOR_RETRIES
    extra = len(_marker(4000)) - len(_marker(400))
    assert [len(m) - extra for m in _invalid_lines(large)] == [
        len(m) for m in _invalid_lines(small)
    ]
    assert all(len(m) <= _bound(4000) for m in _invalid_lines(large))


async def test_retry_prompt_keeps_the_last_error_whole(monkeypatch) -> None:
    """The next attempt's prompt holds the last error's full name, uncut."""
    count = _AUTHOR_ERRORS_PER_ATTEMPT + 7
    _out, _messages, prompts = await _author_lines(monkeypatch, count)

    assert len(prompts) == _ATTEMPTS
    assert f"'__e{count - 1}_{_LONG_NAME}__'" in prompts[1]
    assert f"'__e{count - 1}_{_LONG_NAME}__'" in prompts[2]


async def test_run_from_an_intent_stores_bounded_log_events(monkeypatch) -> None:
    """The log events of a run started from an intent hold no unbounded line."""
    count = 4000
    _stub_model(monkeypatch, _import_reply(count))
    svc = WorkflowService(sessions=_Sessions(), persist=False)

    out = await svc.start_from_intent("make a thing", session_key="s", author="s")
    run_id = out["run_id"]

    def _done():
        snap = svc.status(run_id)
        return snap if snap and snap["status"] != "running" else None

    await async_wait_until(_done, describe=lambda: f"run {run_id}: {svc.status(run_id)}")
    events = svc.result(run_id)["events"]
    logs = [e["data"]["message"] for e in events if e["type"] == "log"]
    failed = [e["data"]["error"] for e in events if e["type"] == "run_failed"]

    assert svc.status(run_id)["status"] == "failed"
    assert len(failed) == 1
    for attempt in range(1, _ATTEMPTS + 1):
        assert f"attempt {attempt}/{_ATTEMPTS}: {_marker(count)}" in failed[0]
    assert max(len(m) for m in logs) <= _bound(count)


async def test_control_short_errors_give_the_same_progress_line(monkeypatch) -> None:
    """Three short errors give a line that joins the validator's errors whole."""
    reply = "import os\nimport sys\nimport re\n" + _GOOD
    errors = validate(reply).errors
    assert len(errors) == 3 and all(len(error) <= _AUTHOR_ERROR_CHARS for error in errors)
    _stub_model(monkeypatch, reply)
    svc = WorkflowService(sessions=_Sessions(), persist=False)
    messages: list[str] = []

    out = await svc.author("make a thing", on_progress=messages.append)

    joined = "; ".join(errors)
    assert messages == [
        "Drafting the workflow script (attempt 1/3)…",
        f"Script was invalid ({joined}) — revising (attempt 2/3)…",
        f"Script was invalid ({joined}) — revising (attempt 3/3)…",
    ]
    assert out["errors"][:3] == [f"attempt 1/3: {error}" for error in errors]
    assert len(out["errors"]) == 9


async def test_control_valid_reply_sends_no_invalid_line(monkeypatch) -> None:
    """A valid first reply sends the drafting and validated lines only."""
    _stub_model(monkeypatch, _GOOD)
    svc = WorkflowService(sessions=_Sessions(), persist=False)
    messages: list[str] = []

    out = await svc.author("make a thing", on_progress=messages.append)

    assert out["ok"] is True
    assert messages == ["Drafting the workflow script (attempt 1/3)…", "Script validated: demo"]


async def test_control_returned_errors_keep_each_attempts_bounded_list(monkeypatch) -> None:
    """Twelve long errors return, per attempt, five cut errors and the marker."""
    count = _AUTHOR_ERRORS_PER_ATTEMPT + 7
    errors = validate(_reply(count)).errors
    assert len(errors) == count
    out, _messages, _prompts = await _author_lines(monkeypatch, count)

    per_attempt = _AUTHOR_ERRORS_PER_ATTEMPT + 1
    assert len(out["errors"]) == _ATTEMPTS * per_attempt
    for attempt in range(_ATTEMPTS):
        label = f"attempt {attempt + 1}/{_ATTEMPTS}: "
        entries = out["errors"][attempt * per_attempt : (attempt + 1) * per_attempt]
        assert entries[:-1] == [
            label + error[:_AUTHOR_ERROR_CHARS] for error in errors[:_AUTHOR_ERRORS_PER_ATTEMPT]
        ]
        assert entries[-1] == label + _marker(count)

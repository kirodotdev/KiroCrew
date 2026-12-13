"""The failure text a run stores when its script (or its in-run author) raises.

The text goes on the ``run_failed`` event and on ``RunResult.error``, and from
there into the run record, the run list and the chat. It is redacted and cut to
``MAX_RUN_ERROR_CHARS``, and a ``repr`` that raises is stored as
``<Type>(<unprintable>)`` instead of ending the run without a terminal event.
"""

from __future__ import annotations

import sys
from typing import Any

import pytest

from kiro_crew.workflows import runner as runner_mod
from kiro_crew.workflows.runner import RunResult, WorkflowRunner

pytestmark = pytest.mark.asyncio

NOW = "2026-06-18T00:00:00Z"
LIMIT = getattr(runner_mod, "MAX_RUN_ERROR_CHARS", 0)
CUT_MARK = "…"
# A credential shape built from parts, so no literal token sits in this file.
SECRET = "xoxb-" + "1234567890" + "-" + "1234567890123" + "-" + "AbCdEfGhIjKlMnOpQrStUvWx"
# A list nested far past the recursion limit: its ``repr`` and ``str`` raise
# ``RecursionError`` on every interpreter, with no dependence on a digit limit.
DEEP_LIST = (
    "def deep():\n"
    "    value = []\n"
    "    for _ in range(100000):\n"
    "        value = [value]\n"
    "    return value\n"
)


async def _echo(prompt: str, opts: dict) -> str:
    return f"echo:{prompt}"


async def _run(source: str, **kw: Any) -> RunResult:
    """``run()`` as a result; a raise out of it is reported as a failed assertion."""
    runner = WorkflowRunner(agent_fn=_echo)
    try:
        return await runner.run(source, run_id="wf_err", now=NOW, **kw)
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(f"run() raised {type(exc).__name__} out of its own failure handler")


def _raise_source(expr: str, prelude: str = "") -> str:
    return f'META = {{"name": "raises"}}\n{prelude}async def workflow(ctx):\n    raise {expr}\n'


def _failed(res: RunResult):
    assert res.ok is False
    last = res.events[-1]
    assert last.type == "run_failed"
    return last


async def test_a_huge_exception_message_is_stored_cut() -> None:
    """A 50,000 character message is stored as one bounded text, the same on the
    event and on the result, still starting with the exception's own repr."""
    res = await _run(_raise_source('ValueError("x" * 50_000)'))
    last = _failed(res)
    assert last.data["where"] == "exec"
    assert res.error == last.data["error"]
    assert res.error.startswith("ValueError('xxx")
    assert 0 < LIMIT < len(res.error) <= LIMIT + len(CUT_MARK)
    assert res.error.endswith(CUT_MARK)


async def test_a_credential_in_the_exception_message_is_not_stored() -> None:
    """A recognized credential shape in the message is redacted from the stored text."""
    source = _raise_source('ValueError("call failed with " + ctx.args["tok"])')
    res = await _run(source, args={"tok": SECRET})
    last = _failed(res)
    assert SECRET not in last.data["error"]
    assert SECRET not in res.error
    assert res.error == last.data["error"]
    assert res.error.startswith("ValueError('call failed with ")


async def test_an_int_past_the_digit_limit_in_the_exception_still_ends_the_run() -> None:
    """The ``repr`` of an exception holding an int past the interpreter's digit
    limit raises; the run still records ``run_failed`` and returns a result."""
    getter = getattr(sys, "get_int_max_str_digits", None)
    setter = getattr(sys, "set_int_max_str_digits", None)
    if getter is None or setter is None:
        pytest.skip("this interpreter has no integer digit limit")
    saved = getter()
    setter(4300)
    try:
        res = await _run(_raise_source("ValueError(10 ** 5000)"))
    finally:
        setter(saved)
    last = _failed(res)
    assert last.data["where"] == "exec"
    assert res.error == last.data["error"] == "ValueError(<unprintable>)"


async def test_an_exception_whose_repr_raises_still_ends_the_run() -> None:
    """The same stand-in text, reached without the interpreter's digit limit."""
    res = await _run(_raise_source("ValueError(deep())", DEEP_LIST))
    last = _failed(res)
    assert last.data["where"] == "exec"
    assert res.error == last.data["error"] == "ValueError(<unprintable>)"


async def test_a_parallel_branch_that_fails_unprintably_still_logs_its_failure() -> None:
    """A branch whose exception cannot be printed leaves its failed-task log line,
    with ``<unprintable>`` as the message, and the run carries on."""
    source = (
        'META = {"name": "fan"}\n'
        f"{DEEP_LIST}"
        "def boom():\n"
        "    raise ValueError(deep())\n"
        "async def workflow(ctx):\n"
        '    return await ctx.parallel([lambda: boom(), lambda: ctx.agent("b")])\n'
    )
    res = await _run(source)
    assert res.ok, res.error
    assert res.result == [None, "echo:b"]
    logs = [e.data["message"] for e in res.events if e.type == "log"]
    assert logs == ["parallel task 0 failed: ValueError: <unprintable>"]


async def test_an_agent_call_that_fails_unprintably_is_recorded_as_a_failed_call() -> None:
    """An agent function that raises an exception that cannot be printed leaves the
    call recorded with ``<unprintable>`` as its error, resolved to ``None``."""

    async def _unprintable_agent(prompt: str, opts: dict) -> str:
        value: list = []
        for _ in range(100_000):
            value = [value]
        raise ValueError(value)

    source = (
        'META = {"name": "one"}\n'
        "async def workflow(ctx):\n"
        '    return await ctx.agent("say ok", label="ok")\n'
    )
    runner = WorkflowRunner(agent_fn=_unprintable_agent)
    try:
        res = await runner.run(source, run_id="wf_agent", now=NOW)
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(f"run() raised {type(exc).__name__}") from None
    assert res.ok, res.error
    assert res.result is None
    assert res.agent_errors == {0: "ValueError: <unprintable>"}
    finished = [e for e in res.events if e.type == "agent_finished"]
    assert [e.data["ok"] for e in finished] == [False]


async def test_an_authoring_failure_with_a_long_message_is_stored_cut() -> None:
    """An author step that raises with a 50,000 character message is stored cut on
    the event and on the result, each with its own prefix."""

    async def _failing_author(intent: str, *, on_progress=None):
        raise RuntimeError("y" * 50_000)

    res = await _run("", intent="x", author_fn=_failing_author)
    last = _failed(res)
    assert last.data["where"] == "author"
    event_text = last.data["error"]
    assert event_text.startswith("authoring error: RuntimeError('yyy")
    assert res.error.startswith("authoring: RuntimeError('yyy")
    assert 0 < LIMIT
    assert len(event_text) <= len("authoring error: ") + LIMIT + len(CUT_MARK)
    assert len(res.error) <= len("authoring: ") + LIMIT + len(CUT_MARK)


async def test_control_a_short_exception_is_stored_as_its_repr() -> None:
    """Control: a short, secret-free exception reads as its repr on both."""
    res = await _run(_raise_source('ValueError("bad total")'))
    last = _failed(res)
    assert res.error == last.data["error"] == "ValueError('bad total')"


async def test_control_a_script_base_exception_is_recorded_as_a_failed_run() -> None:
    """Control: a ``BaseException`` the script raises ends the run as ``run_failed``
    with its repr, and ``run()`` returns."""
    res = await _run(_raise_source('BaseException("gave up")'))
    last = _failed(res)
    assert last.data["where"] == "exec"
    assert res.error == last.data["error"] == "BaseException('gave up')"

"""A script's META is any pure literal; the service writes its name and values as text.

``WorkflowService.start`` names a run from ``META["name"]`` when the caller gives no
name. The run's stored name and the reply's ``name`` are the text of that literal, so
the run record, the start reply, the run list and the run detail are all written by
``json.dumps(..., allow_nan=False)``. ``WorkflowService.author`` returns META as plain
JSON: a value JSON cannot write comes back as its text, any other META comes back as
the same literal. The Workflows app backend's ``/validate`` reply carries META the same way.
"""

from __future__ import annotations

import ast
import json
from typing import Any, Optional

import pytest

import kiro_crew.workflows.service as svc_mod
from kiro_crew.apps.builtins.workflows.server import handle_validate
from kiro_crew.testing.wait import async_wait_until
from kiro_crew.workflows.service import WorkflowService

pytestmark = pytest.mark.asyncio

# An int of about 4,800 decimal digits, past the interpreter's digit limit for text.
HUGE_INT = "0x" + "f" * 4000

NOT_TEXT_NAMES = [
    pytest.param("7", id="int"),
    pytest.param("2.5", id="float"),
    pytest.param("True", id="bool"),
    pytest.param("['nightly', 2]", id="list"),
    pytest.param("('nightly', 2)", id="tuple"),
    pytest.param("{'a': 1}", id="mapping"),
    pytest.param("b'nightly'", id="bytes"),
    pytest.param("{'nightly'}", id="set"),
    pytest.param("2j", id="complex"),
    pytest.param("...", id="ellipsis"),
    pytest.param("(b'a',)", id="tuple-of-bytes"),
    pytest.param("{(1, 2): 'x'}", id="mapping-with-tuple-key"),
    pytest.param(HUGE_INT, id="int-past-digit-limit"),
]


class _Provider:
    """Stands in for the authoring session's model handle."""


class _Sessions:
    """Hands out the stand-in handle; the scripts here never call a model."""

    async def get_or_create(self, key, **kw):
        return _Provider(), True, False

    def release(self, key, *, cleanup=False):
        pass

    async def destroy(self, key):
        pass


def _source(meta_literal: str) -> str:
    return f"META = {meta_literal}\nasync def workflow(ctx):\n    return 1\n"


def _named(name_literal: str) -> str:
    return _source("{'name': %s, 'description': 'd'}" % name_literal)


def _service() -> WorkflowService:
    return WorkflowService(sessions=_Sessions(), persist=False)


def _json_problem(label: str, value: Any) -> Optional[str]:
    """The text of the failure when ``value`` is not written by strict JSON, else None."""
    try:
        json.dumps(value, allow_nan=False)
    except Exception as exc:  # noqa: BLE001 - a raise is reported as a failed assertion
        return f"{label} raised {type(exc).__name__}"
    return None


async def _start(svc: WorkflowService, source: str, **kwargs: Any) -> dict:
    try:
        out = await svc.start(source, args={}, author="s", session_key="s", **kwargs)
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"start raised {type(exc).__name__}: {str(exc)[:80]}")
    assert "run_id" in out, out
    return out


async def _finish(svc: WorkflowService, run_id: str) -> str:
    def _done():
        snap = svc.status(run_id)
        return snap["status"] if snap and snap["status"] != "running" else None

    return await async_wait_until(_done, describe=lambda: f"run {run_id}: {svc.status(run_id)}")


async def _route_problems(svc: WorkflowService, out: dict) -> list[str]:
    """What a route cannot write as strict JSON about the run, and a run that did not finish."""
    run_id = out["run_id"]
    status = await _finish(svc, run_id)
    found = [
        _json_problem("start reply", out),
        _json_problem("run list", {"runs": svc.list_runs()}),
        _json_problem("run detail", svc.result(run_id)),
        None if status == "finished" else f"run ended {status}",
    ]
    return [item for item in found if item]


async def _problems(svc: WorkflowService, out: dict) -> list[str]:
    """Route problems plus a reply or stored name that is not the same text."""
    stored = svc.registry.get(out["run_id"]).name
    found = [
        *await _route_problems(svc, out),
        None if isinstance(out["name"], str) else f"reply name is {type(out['name']).__name__}",
        None if isinstance(stored, str) else f"stored name is {type(stored).__name__}",
        None if stored == out["name"] else f"stored name {stored!r} differs from the reply",
    ]
    return [item for item in found if item]


@pytest.mark.parametrize("literal", NOT_TEXT_NAMES)
async def test_a_name_that_is_not_text_names_the_run_as_text(literal: str) -> None:
    svc = _service()
    out = await _start(svc, _named(literal))
    assert await _problems(svc, out) == []


@pytest.mark.parametrize(
    "literal,expected",
    [
        pytest.param("7", "7", id="int"),
        pytest.param("['nightly', 2]", "['nightly', 2]", id="list"),
        pytest.param("b'nightly'", "b'nightly'", id="bytes"),
        pytest.param("{'nightly'}", "{'nightly'}", id="one-member-set"),
        pytest.param("{'a': 1}", "{'a': 1}", id="mapping"),
    ],
)
async def test_the_run_name_is_the_text_of_the_literal(literal: str, expected: str) -> None:
    svc = _service()
    out = await _start(svc, _named(literal))
    await _finish(svc, out["run_id"])
    assert out["name"] == expected
    assert svc.registry.get(out["run_id"]).name == expected


async def test_a_name_with_no_finite_value_leaves_the_run_under_its_id() -> None:
    svc = _service()
    out = await _start(svc, _named("1e999"))
    await _finish(svc, out["run_id"])
    assert out["name"] == ""
    assert svc.registry.get(out["run_id"]).name == out["run_id"]
    assert await _route_problems(svc, out) == []


@pytest.mark.parametrize(
    "meta_value",
    [pytest.param("{'nightly'}", id="set"), pytest.param("b'nightly'", id="bytes")],
)
async def test_author_returns_a_meta_value_json_cannot_write_as_text(
    monkeypatch, meta_value: str
) -> None:
    source = _source("{'name': 'triage', 'description': 'd', 'phases': %s}" % meta_value)

    async def fake_stream(provider, message, **kw):
        return source

    monkeypatch.setattr(svc_mod, "stream_and_collect", fake_stream)
    out = await _service().author("triage the red CI run")
    assert out["ok"] is True
    assert _json_problem("author reply", out) is None
    assert out["meta"]["phases"] == str(ast.literal_eval(meta_value))


@pytest.mark.parametrize(
    "meta_value",
    [pytest.param("{'nightly'}", id="set"), pytest.param("b'nightly'", id="bytes")],
)
async def test_the_app_validate_reply_carries_a_meta_value_json_cannot_write_as_text(
    meta_value: str,
) -> None:
    source = _source("{'name': 'triage', 'description': 'd', 'phases': %s}" % meta_value)
    reply = handle_validate({"source": source})
    assert reply["ok"] is True
    assert _json_problem("validate reply", reply) is None
    assert reply["meta"]["phases"] == str(ast.literal_eval(meta_value))


# Controls: a text name, a caller's name, no name at all, and a META that is plain JSON.


async def test_control_a_text_meta_name_is_returned_and_stored_unchanged() -> None:
    svc = _service()
    out = await _start(svc, _named("'report'"))
    await _finish(svc, out["run_id"])
    assert out["name"] == "report"
    assert svc.registry.get(out["run_id"]).name == "report"


async def test_control_a_name_the_caller_gives_wins_over_a_meta_name_that_is_not_text() -> None:
    svc = _service()
    out = await _start(svc, _named("b'nightly'"), name="given")
    await _finish(svc, out["run_id"])
    assert out["name"] == "given"
    assert svc.registry.get(out["run_id"]).name == "given"


@pytest.mark.parametrize(
    "meta_literal",
    [
        pytest.param("{'description': 'd'}", id="no-name-key"),
        pytest.param("{'name': None, 'description': 'd'}", id="none"),
        pytest.param("{'name': '', 'description': 'd'}", id="empty-text"),
    ],
)
async def test_control_no_name_leaves_the_reply_empty_and_the_run_under_its_id(
    meta_literal: str,
) -> None:
    svc = _service()
    out = await _start(svc, _source(meta_literal))
    await _finish(svc, out["run_id"])
    assert not out["name"]
    assert svc.registry.get(out["run_id"]).name == out["run_id"]


async def test_control_an_authored_meta_that_is_plain_json_comes_back_equal(monkeypatch) -> None:
    meta = {"name": "triage", "description": "d", "phases": ["read", "fix"]}
    source = _source(repr(meta))

    async def fake_stream(provider, message, **kw):
        return source

    monkeypatch.setattr(svc_mod, "stream_and_collect", fake_stream)
    out = await _service().author("triage the red CI run")
    assert out["ok"] is True
    assert out["meta"] == meta
    assert out["source"] == source


async def test_control_the_app_validate_reply_for_a_plain_json_meta_is_equal() -> None:
    meta = {"name": "triage", "description": "d", "phases": ["read", "fix"]}
    reply = handle_validate({"source": _source(repr(meta))})
    assert reply == {"ok": True, "errors": [], "meta": meta}

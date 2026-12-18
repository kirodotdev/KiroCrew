"""``POST /api/telemetry/onboarding-step``: owner only, two closed fields, nothing stored.

Driven against the real handler with a mocked request, so the gate, the body
rules and the closed value lists are the production ones.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from body_stream_helpers import BodyStreamPayload
from multidict import CIMultiDict

from kiro_crew.dashboard.handlers import telemetry_onboarding_step as mod
from kiro_crew.metrics import feature_usage as fu


class _Rec:
    enabled = True

    def __init__(self) -> None:
        self.counters: list[dict] = []

    def counter(self, name, value=1, *, attrs=None, **kwargs) -> None:
        self.counters.append({"name": name, "attrs": dict(attrs or {})})


def _call(
    raw: bytes,
    *,
    owner: bool = True,
    first_run_finished: bool = False,
    content_type: str = "application/json",
):
    rec = _Rec()
    refusal = None if owner else web.json_response({"code": "owner_only"}, status=403)
    request = make_mocked_request(
        "POST",
        "/api/telemetry/onboarding-step",
        headers=CIMultiDict({"Content-Length": str(len(raw)), "Content-Type": content_type}),
        payload=BodyStreamPayload(raw),
    )
    with (
        patch.object(mod, "require_owner_dashboard_request", AsyncMock(return_value=refusal)),
        patch.object(mod, "_first_run_finished", return_value=first_run_finished),
        patch("kiro_crew.metrics.provider.get_recorder", return_value=rec),
    ):
        resp = asyncio.run(mod.api_onboarding_step(request))
    steps = [c["attrs"] for c in rec.counters if c["name"] == fu.ONBOARDING_STEP]
    return resp, steps


def _body(step: object, action: object) -> bytes:
    return json.dumps({"step": step, "action": action}).encode()


@pytest.mark.parametrize(
    ("step", "action"),
    [
        ("start", "sign_in"),
        ("start", "kiro_cli"),
        ("start", "own_harness"),
        ("start", "skip"),
        ("import", "done"),
        ("import", "skip"),
        ("tour", "done"),
        ("tour", "skip"),
    ],
)
def test_a_reported_step_is_counted_and_answers_204(step, action):
    resp, steps = _call(_body(step, action))
    assert resp.status == 204
    assert steps == [{"step": step, "action": action}]


def test_unknown_values_are_counted_as_other():
    resp, steps = _call(_body("drop table", "/home/user/project"))
    assert resp.status == 204
    assert steps == [{"step": "other", "action": "other"}]


def test_the_step_the_gateway_counts_itself_is_other_from_a_client():
    _resp, steps = _call(_body("first_message", "done"))
    assert steps == [{"step": "other", "action": "done"}]


def test_the_first_page_is_not_counted_once_first_run_is_finished():
    resp, steps = _call(_body("start", "skip"), first_run_finished=True)
    assert resp.status == 204
    assert steps == []


def test_only_the_first_page_waits_on_first_run():
    resp, steps = _call(_body("tour", "done"), first_run_finished=True)
    assert resp.status == 204
    assert steps == [{"step": "tour", "action": "done"}]


def test_unreadable_first_run_state_counts_no_first_page(monkeypatch):
    from kiro_crew.config.loader import KiroCrewConfig

    # An unparseable file loads as defaults, which say first run is unfinished.
    defaults = KiroCrewConfig()
    defaults._base_unreadable = True
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: defaults))
    assert mod._first_run_finished() is True

    def broken(cls):
        raise OSError("config unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(broken))
    assert mod._first_run_finished() is True


def test_a_non_owner_is_refused_and_nothing_is_counted():
    resp, steps = _call(_body("start", "skip"), owner=False)
    assert resp.status == 403
    assert steps == []


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        json.dumps(["start", "skip"]).encode(),
        json.dumps({"step": "start"}).encode(),
        json.dumps({"step": "start", "action": "skip", "session": "chat-1-2"}).encode(),
        _body(3, "skip"),
        _body("start", None),
        _body("x" * 33, "skip"),
        json.dumps({}).encode(),
    ],
)
def test_any_other_body_shape_is_refused_and_nothing_is_counted(raw):
    resp, steps = _call(raw)
    assert resp.status == 400
    assert json.loads(resp.body)["code"]
    assert steps == []


def test_a_body_without_a_json_content_type_is_refused():
    resp, steps = _call(_body("start", "skip"), content_type="text/plain")
    assert resp.status == 415
    assert steps == []


def test_an_oversized_body_is_refused():
    resp, steps = _call(b"{" + b" " * 400 + b"}")
    assert resp.status == 413
    assert steps == []


def test_the_route_is_registered_as_a_post_on_the_dashboard_server():
    from kiro_crew.dashboard.routes import system

    with open(system.__file__, encoding="utf-8") as fh:
        text = fh.read()
    assert 'add_post("/api/telemetry/onboarding-step", handlers.api_onboarding_step)' in text

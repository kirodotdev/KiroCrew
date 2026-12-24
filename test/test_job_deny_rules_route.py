"""``PUT /api/crons/{job_id}/deny-rules``: who may answer, what a body must hold,
and what each answer saves, runs and refuses."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.config.loader import config_dir
from kiro_crew.cron import CronStoreBusy
from kiro_crew.dashboard import cron_deny_allow
from kiro_crew.dashboard.handlers import job_deny_rules
from kiro_crew.shared_crew.contracts import Principal

_KEY = r"\bterraform\s+destroy\b"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (config_dir() / ".vault").mkdir(parents=True)


def _job() -> SimpleNamespace:
    return SimpleNamespace(
        id="job1",
        message="nightly",
        agent_id="",
        agent_sequence=[],
        script="",
        command="",
        project_path="",
        execution_context=None,
        deny_rule_allows=[],
        deny_rule_allows_pin="",
    )


class _Request(dict):
    """The parts of an aiohttp request the handler reads."""

    def __init__(self, body: object, state: object, **fields: object) -> None:
        super().__init__(fields)
        self.match_info = {"job_id": "job1"}
        self.app = {"state": state}
        self._body = body

    async def json(self) -> object:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _state(job: object = None, **crons: object) -> MagicMock:
    store = MagicMock()
    store.get_job_async = AsyncMock(return_value=_job() if job is None else job)
    store.update_job_async = AsyncMock(return_value=object())
    store.trigger_run = MagicMock(return_value=True)
    for name, value in crons.items():
        setattr(store, name, value)
    return MagicMock(crons=store, _notification_log=[])


async def _call(body: object, state: object = None, *, owner: bool = True, **fields: object):
    with (
        patch.object(
            job_deny_rules, "require_owner_dashboard_request", AsyncMock(return_value=None)
        ),
        patch(
            "kiro_crew.dashboard.handlers.source_providers.is_host_owner_dashboard_request",
            return_value=owner,
        ),
        patch.object(job_deny_rules, "_sel"),
        patch.object(cron_deny_allow, "offerable_key", side_effect=lambda k: k == _KEY),
        patch.object(cron_deny_allow, "refusal_offered", return_value=True),
    ):
        resp = await job_deny_rules.api_cron_deny_rules(_Request(body, state or _state(), **fields))
    return resp.status, json.loads(resp.body)


def _work() -> str:
    return cron_deny_allow.work_digest(_job())


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", [{"internal_auth": True}, {"app": "some-app"}])
async def test_a_machine_caller_or_an_app_is_refused(home, fields):
    status, body = await _call({"allow": _KEY, "work": _work()}, **fields)
    assert (status, body["code"]) == (403, "owner_only")


@pytest.mark.asyncio
async def test_a_teammate_is_refused(home):
    status, body = await _call({"allow": _KEY, "work": _work()}, owner=False)
    assert (status, body["code"]) == (403, "owner_only")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body, code",
    [
        (ValueError("not json"), "invalid_json"),
        ({}, "invalid_body"),
        ({"allow": _KEY, "remove": _KEY}, "invalid_body"),
        ({"allow": "  "}, "invalid_body"),
        ({"allow": _KEY}, "invalid_body"),
        ({"allow": "x" * 3000, "work": ""}, "invalid_body"),
        (["allow"], "invalid_body"),
    ],
)
async def test_a_malformed_body_is_refused(home, body, code):
    status, answer = await _call(body)
    assert (status, answer["code"]) == (400, code)


@pytest.mark.asyncio
async def test_a_rule_that_cannot_be_allowed_is_refused(home):
    status, body = await _call({"allow": "rm -rf /", "work": _work()})
    assert (status, body["code"]) == (403, "rule_not_allowable")


@pytest.mark.asyncio
async def test_an_allow_saves_and_commits_the_rule(home):
    state = _state()
    status, body = await _call({"allow": _KEY, "work": _work()}, state)
    assert (status, body["rules"]) == (200, [_KEY])
    saved = state.crons.update_job_async.await_args.kwargs
    assert saved["deny_rule_allows"] == [_KEY] and saved["deny_rule_allows_pin"]
    state.push_refresh.assert_called_once_with("crons")


@pytest.mark.asyncio
async def test_a_remove_of_a_rule_not_allowed_changes_nothing(home):
    state = _state()
    status, body = await _call({"remove": _KEY}, state)
    assert (status, body["rules"]) == (200, [])
    state.crons.update_job_async.assert_not_called()


@pytest.mark.asyncio
async def test_allow_once_starts_the_run_or_says_it_is_running(home):
    state = _state()
    status, _ = await _call({"once": _KEY, "work": _work()}, state)
    assert status == 200
    on_done = state.crons.trigger_run.call_args.kwargs["on_done"]
    # Admitted under the caller who allowed it; this request publishes no actor.
    assert state.crons.trigger_run.call_args.kwargs.get("initiator") == Principal.unknown().id
    with patch.object(cron_deny_allow, "offerable_key", return_value=True):
        assert cron_deny_allow.run_waivers(cron_deny_allow.run_view(_job())) == frozenset({_KEY})
        on_done()  # the triggered task ended: its grant is gone
        assert cron_deny_allow.run_waivers(cron_deny_allow.run_view(_job())) == frozenset()
    busy = _state(trigger_run=MagicMock(return_value=False))
    status, body = await _call({"once": _KEY, "work": _work()}, busy)
    assert (status, body["code"]) == (409, "already_running")


@pytest.mark.asyncio
async def test_a_missing_job_is_not_found(home):
    state = _state()
    state.crons.get_job_async = AsyncMock(return_value=None)
    status, body = await _call({"allow": _KEY, "work": _work()}, state)
    assert (status, body["code"]) == (404, "job_not_found")


@pytest.mark.asyncio
async def test_a_job_at_its_cap_takes_no_more_rules(home):
    with patch.object(
        cron_deny_allow, "verified_allows", return_value=[f"r{i}" for i in range(32)]
    ):
        status, body = await _call({"allow": _KEY, "work": _work()})
    assert (status, body["code"]) == (409, "too_many_rules")


@pytest.mark.asyncio
async def test_an_unwritable_audit_refuses_the_change(home):
    state = _state()
    with (
        patch.object(
            job_deny_rules, "require_owner_dashboard_request", AsyncMock(return_value=None)
        ),
        patch(
            "kiro_crew.dashboard.handlers.source_providers.is_host_owner_dashboard_request",
            return_value=True,
        ),
        patch.object(job_deny_rules, "_sel", side_effect=OSError("sel down")),
        patch.object(cron_deny_allow, "offerable_key", return_value=True),
        patch.object(cron_deny_allow, "refusal_offered", return_value=True),
    ):
        resp = await job_deny_rules.api_cron_deny_rules(
            _Request({"allow": _KEY, "work": _work()}, state)
        )
    assert resp.status >= 500
    state.crons.update_job_async.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error, status, code",
    [(CronStoreBusy("busy"), 503, "store_busy"), (RuntimeError("disk"), 500, "save_failed")],
)
async def test_a_store_failure_answers_without_a_grant(home, error, status, code):
    state = _state(update_job_async=AsyncMock(side_effect=error))
    got, body = await _call({"allow": _KEY, "work": _work()}, state)
    assert (got, body["code"]) == (status, code)
    state.push_refresh.assert_not_called()


@pytest.mark.asyncio
async def test_an_allow_that_lost_its_race_is_a_conflict(home):
    with patch.object(cron_deny_allow, "commit_allows", return_value=False):
        status, body = await _call({"allow": _KEY, "work": _work()})
    assert (status, body["code"]) == (409, "conflict")

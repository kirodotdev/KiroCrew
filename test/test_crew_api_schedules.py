"""``/v1/crew/schedules``: an app's and the owner's schedules, kept in the cron store.

The route harness is ``test_crew_api_grant_turn``'s: a middleware that sets what token
auth sets for a verified credential, and a stand-in for ``_run_chat`` that writes rows
to the session the run made. The cron store is a real ``CronService`` in a temporary
directory, whose callback hands a schedule's job to ``crew_api_schedule_runs.fire`` as
the gateway's cron callback does. Each answer is checked against the contract's schema.
"""

from __future__ import annotations

import asyncio
import copy
import gc
import time
import warnings
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
import pytest_asyncio
import yaml
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from jsonschema import Draft202012Validator
from test_crew_api_response_tools import _ToolTurn
from test_crew_api_responses import _hermetic_home, _Turn  # noqa: F401 -- autouse fixture

from kiro_crew.cron import _TIMER_POLL_SECS, CronService, CronStoreBusy
from kiro_crew.cron_service import schedule
from kiro_crew.cron_service.execution import apply_run_record, run_parks_one_shot
from kiro_crew.cron_service.model import CronJob, CronSchedule
from kiro_crew.cron_service.store import _KNOWN_JOB_KEYS, _job_from_record, job_record
from kiro_crew.dashboard import crew_api_auth, crew_api_grant_turn
from kiro_crew.dashboard import crew_api_response_reads as response_reads
from kiro_crew.dashboard import crew_api_schedule_runs as runs
from kiro_crew.dashboard import crew_api_schedules as schedules
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.chat_utils import TEXT_INJECTED_META_KEY
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, ROUTES
from kiro_crew.dashboard.local_authorization import LocalCredential
from kiro_crew.dashboard.routes import crew_api
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, default_timeout
from kiro_crew.validation import MAX_CRON_MESSAGE, MAX_SHORT_STRING

OWNER = "U_OWNER"
AS_OWNER = {"X-Test-User": OWNER}
GRANT, OTHER_GRANT = "grt_0123456789abcdef", "grt_fedcba9876543210"
BOT, OWNER_MODEL = "reviewer", "kirocrew"
ROSTER = {BOT: "member-1"}
SCOPES = "schedules:manage bots:chat responses:write conversations:read"
EVERY = {"every_secs": 3600}
ASK = {"name": "Morning summary", "model": BOT, "message": "Summarize", "schedule": EVERY}
PATHS = {
    ("GET", schedules.PATH),
    ("POST", schedules.PATH),
    ("PATCH", schedules.ITEM_PATH),
    ("DELETE", schedules.ITEM_PATH),
    ("POST", schedules.RUN_PATH),
}
_SPEC = Path(__file__).resolve().parents[1] / "docs/request-for-change/assets/crew-api"
_COMPONENTS = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))
_PUBLIC = yaml.safe_load((_SPEC / "crew-public.yaml").read_text(encoding="utf-8"))["paths"]


def _valid(name: str, body: Any) -> None:
    schema = {"$ref": f"#/components/schemas/{name}", "components": _COMPONENTS["components"]}
    Draft202012Validator(schema).validate(body)


def _as_grant(grant_id: str = GRANT, scopes: str = SCOPES, ents: str = "schedules.manage"):
    return {
        "Authorization": f"Bearer test.{grant_id}.fixture",
        "X-Test-Grant": grant_id,
        "X-Test-Scopes": scopes,
        "X-Test-Ents": ents,
    }


@web.middleware
async def _identity(request: web.Request, handler: Any) -> web.StreamResponse:
    """Stands in for token auth: the owner, or a verified app credential."""
    grant_id = request.headers.get("X-Test-Grant")
    if grant_id is None:
        request["user"] = request.headers.get("X-Test-User", "")
        request["app"] = ""
        request["is_dashboard_user"] = True
        return await handler(request)
    request["user"] = f"app:{grant_id}"
    request["app"] = f"local-grant:{grant_id}"
    request["is_dashboard_user"] = False
    request[CREDENTIAL_KEY] = LocalCredential(
        client_id="notely-desktop",
        grant_id=grant_id,
        scopes=frozenset(request.headers["X-Test-Scopes"].split()),
        namespace="default",
        entitlements=frozenset(request.headers.get("X-Test-Ents", "").split()),
    )
    return await handler(request)


class _Grants:
    """Both grants are active, hold the scope with its entitlement and may run ``BOT``."""

    def __init__(self) -> None:
        self.rows = {
            grant_id: {
                "status": la.ACTIVE,
                "scopes": SCOPES.split(),
                "entitlements": ["schedules.manage"],
                "bots": [BOT],
            }
            for grant_id in (GRANT, OTHER_GRANT)
        }

    def grant(self, grant_id: str) -> dict[str, Any] | None:
        return self.rows.get(grant_id)

    def verify(self, token: str) -> LocalCredential | None:
        grant_id = token.split(".")[1]
        row = self.grant(grant_id)
        if row is None:
            return None
        return LocalCredential(
            client_id="notely-desktop",
            grant_id=grant_id,
            scopes=frozenset(row["scopes"]),
            namespace="default",
            entitlements=frozenset(row["entitlements"]),
        )

    def refused_as(self, token: str) -> tuple[str, str]:
        grant_id = token.split(".")[1]
        return (la.REVOKED, grant_id) if grant_id not in self.rows else ("", "")

    def bots_a_turn_may_run(self, grant_id: str, now_is: Any) -> list[str]:
        row = self.rows.get(grant_id)
        if row is None or row["status"] != la.ACTIVE or "bots:chat" not in row["scopes"]:
            return []
        return list(row["bots"])

    def memory_setting(self, grant_id: str) -> str:
        return "read"


@pytest.fixture
def grants(monkeypatch) -> _Grants:
    found = _Grants()
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: found)
    for module in (crew_api_grant_turn, runs):
        monkeypatch.setattr(module, "_bot_identities", lambda cfg: dict(ROSTER))
        monkeypatch.setattr(module, "KiroCrewConfig", SimpleNamespace(load=lambda: object()))
    return found


@pytest_asyncio.fixture
async def client(tmp_path, monkeypatch, grants):
    seen = Mock(spec=["log_api_access", "log_tool_invocation"])
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: seen)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.push_refresh = MagicMock()
    state.owner_id = OWNER
    state.sessions.reset = AsyncMock(return_value=True)

    async def _models() -> list[dict[str, Any]]:
        return [{"id": OWNER_MODEL}, {"id": BOT}]

    monkeypatch.setattr(schedules, "usable_models_off_loop", _models)
    monkeypatch.setattr(runs, "usable_models_off_loop", _models)
    turn = _Turn()
    monkeypatch.setattr(runs, "_run_chat", turn)
    fired: list[str | None] = []

    async def _on_job(job: CronJob) -> str | None:
        # What the gateway's cron callback does with a schedule of this API.
        assert runs.is_schedule_job(job)
        outcome = await runs.fire(state, job, crons)
        fired.append(outcome)
        return outcome

    crons = CronService(base_dir=tmp_path / "cron", on_job=_on_job)
    state.crons = crons
    app = web.Application(middlewares=[_identity])
    app["state"] = state
    crew_api.register(app)
    async with TestClient(TestServer(app)) as test_client:
        test_client.state = state
        test_client.turn = turn
        test_client.fired = fired
        test_client.grants = grants
        test_client.sel = seen
        yield test_client
    await crons.stop()


async def _call(client, method: str, path: str, body: Any = None, headers: Any = None):
    sent = _as_grant() if headers is None else headers
    kwargs: dict[str, Any] = {"headers": sent}
    if body is not None:
        kwargs["json"] = body
    response = await client.request(method, path, **kwargs)
    return response, await response.json()


async def _create(client, body: Any = None, headers: Any = None):
    return await _call(client, "POST", schedules.PATH, ASK if body is None else body, headers)


def _item(schedule_id: str, run: bool = False) -> str:
    path = schedules.RUN_PATH if run else schedules.ITEM_PATH
    return path.replace("{schedule_id}", schedule_id)


def _error(response, body: Any, status: int, code: str, param: str = "") -> None:
    assert response.status == status, body
    _valid("Error", body)
    assert body["error"]["code"] == code
    assert response.headers["Crew-API-Version"] == "1.0"
    if param:
        assert body["error"]["param"] == param


async def _settled(client, schedule_id: str, headers: Any = None) -> dict[str, Any]:
    """The schedule once its run's outcome is in the store."""
    job_id = schedule_id.removeprefix("sch_")

    def landed() -> bool:
        job = client.state.crons.get_job(job_id)
        return (
            job is not None
            and job.last_run_ts is not None
            and not client.state.crons.is_running(job_id)
        )

    await async_wait_until(landed)
    response, body = await _call(client, "GET", schedules.PATH, headers=headers)
    assert response.status == 200, body
    return next(row for row in body["data"] if row["id"] == schedule_id)


# ── the contract ─────────────────────────────────────────────────────────────


def test_the_five_routes_serve_an_app_under_their_own_rows() -> None:
    app = web.Application()
    crew_api.register(app)
    served = {(r.method, r.resource.canonical) for r in app.router.routes()}
    assert PATHS <= served
    assert PATHS <= crew_api_auth.APP_SERVED_ROUTES
    for key in PATHS:
        assert ROUTES[key].scopes == frozenset({"schedules:manage"})
        assert ROUTES[key].entitlements == ("schedules.manage",)
        assert route_access.ROUTES[key].tier == route_access.PREVIEW
        method = key[0].lower()
        op = _PUBLIC[key[1]][method]
        assert op["x-crew-status"] == "available"
        assert op["x-crew-available-to"] == ["owner", "app"]


@pytest.mark.asyncio
async def test_an_app_creates_lists_changes_and_deletes_its_schedule(client) -> None:
    response, created = await _create(client)
    assert response.status == 201, created
    _valid("Schedule", created)
    assert created["id"].startswith("sch_")
    assert (created["model"], created["status"], created["last_run"]) == (BOT, "active", None)
    assert created["schedule"] == EVERY
    assert created["next_run_at"] is not None
    job = client.state.crons.get_job(created["id"].removeprefix("sch_"))
    assert job.created_by == runs.owner_tag(GRANT)
    response, listed = await _call(client, "GET", schedules.PATH)
    _valid("ScheduleList", listed)
    assert [row["id"] for row in listed["data"]] == [created["id"]]
    change = {"name": "Evening", "schedule": {"cron": "0 18 * * *", "timezone": "Asia/Shanghai"}}
    response, changed = await _call(client, "PATCH", _item(created["id"]), change)
    assert response.status == 200, changed
    _valid("Schedule", changed)
    assert changed["name"] == "Evening"
    assert changed["schedule"] == {"cron": "0 18 * * *", "timezone": "Asia/Shanghai"}
    response, paused = await _call(client, "PATCH", _item(created["id"]), {"status": "paused"})
    assert (paused["status"], paused["next_run_at"]) == ("paused", None)
    response, resumed = await _call(client, "PATCH", _item(created["id"]), {"status": "active"})
    assert resumed["status"] == "active"
    response, deleted = await _call(client, "DELETE", _item(created["id"]))
    assert response.status == 200, deleted
    _valid("Deleted", deleted)
    assert deleted == {"id": created["id"], "object": "schedule", "deleted": True}
    assert client.state.crons.get_job(job.id) is None


@pytest.mark.asyncio
async def test_a_run_waiting_out_its_start_delay_is_the_next_run(client) -> None:
    # Hourly: its next match is an hour after it was made, so every read below agrees on it.
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    # The due-scan claimed this match's run, which waits out its start delay.
    claim = crons._claim_run(job_id, "scheduled")
    claim.waiting_until = 1_700_000_500.0
    _, listed = await _call(client, "GET", schedules.PATH)
    assert listed["data"][0]["next_run_at"] == 1_700_000_500
    _, changed = await _call(client, "PATCH", _item(created["id"]), {"name": "Renamed"})
    assert changed["next_run_at"] == 1_700_000_500
    crons._runs.release(job_id, claim)
    _, listed = await _call(client, "GET", schedules.PATH)
    assert listed["data"][0]["next_run_at"] == created["next_run_at"]


@pytest.mark.asyncio
async def test_each_caller_reaches_only_its_own_schedules(client) -> None:
    _, mine = await _create(client)
    _, owners = await _create(client, {**ASK, "model": OWNER_MODEL}, headers=AS_OWNER)
    # A job the Schedule page made is not a schedule of this API.
    page_job = await client.state.crons.add_job_async("page", "hello", every_secs=3600)
    other = _as_grant(OTHER_GRANT)
    _, listed = await _call(client, "GET", schedules.PATH, headers=other)
    assert listed["data"] == []
    _, listed = await _call(client, "GET", schedules.PATH, headers=AS_OWNER)
    assert [row["id"] for row in listed["data"]] == [owners["id"]]
    for schedule_id in (mine["id"], f"sch_{page_job.id}", "sch_nope", "nope"):
        for method, path, body in (
            ("PATCH", _item(schedule_id), {"name": "x"}),
            ("DELETE", _item(schedule_id), None),
            ("POST", _item(schedule_id, run=True), None),
        ):
            response, answer = await _call(client, method, path, body, headers=other)
            _error(response, answer, 404, "not_found")
    assert client.state.crons.get_job(mine["id"].removeprefix("sch_")).name == ASK["name"]


@pytest.mark.asyncio
async def test_an_app_needs_the_entitlement_the_scope_and_a_bot_of_its_grant(client) -> None:
    response, body = await _create(client, headers=_as_grant(ents=""))
    _error(response, body, 403, "entitlement_required")
    response, body = await _create(client, headers=_as_grant(scopes="bots:chat"))
    _error(response, body, 403, "insufficient_scope")
    response, body = await _create(client, headers=_as_grant(scopes="schedules:manage"))
    _error(response, body, 403, "insufficient_scope")
    response, body = await _create(client, {**ASK, "model": OWNER_MODEL})
    _error(response, body, 404, "model_not_found")
    response, body = await _create(client, {**ASK, "model": "nobody"}, headers=AS_OWNER)
    _error(response, body, 404, "model_not_found")
    assert client.state.crons.list_jobs(include_disabled=True) == []


@pytest.mark.parametrize(
    ("body", "param"),
    [
        ({**ASK, "tools": []}, "tools"),
        ({**ASK, "name": ""}, "name"),
        ({**ASK, "message": 3}, "message"),
        ({**ASK, "schedule": {"every_secs": 59}}, "schedule.every_secs"),
        ({**ASK, "schedule": {"every_secs": True}}, "schedule.every_secs"),
        ({**ASK, "schedule": {"every_secs": 60.5}}, "schedule.every_secs"),
        ({**ASK, "schedule": {"every_secs": 60, "cron": "* * * * *"}}, "schedule"),
        ({**ASK, "schedule": {"cron": "* * *"}}, "schedule.cron"),
        ({**ASK, "schedule": {"cron": "0 0 31 2 *"}}, "schedule.cron"),
        ({**ASK, "schedule": {"at": 1}}, "schedule.at"),
        ({**ASK, "schedule": {**EVERY, "timezone": "Mars/Base"}}, "schedule.timezone"),
        ({**ASK, "schedule": {**EVERY, "timezone": "local"}}, "schedule.timezone"),
        ({**ASK, "schedule": {**EVERY, "timezone": " LOCAL"}}, "schedule.timezone"),
        ({**ASK, "schedule": {**EVERY, "every": 1}}, "schedule.every"),
        ({**ASK, "conversation": "conv_unknown"}, "conversation"),
        ({**ASK, "conversation": "chat_1"}, "conversation"),
    ],
)
@pytest.mark.asyncio
async def test_a_body_the_contract_does_not_allow_is_refused(client, body, param) -> None:
    response, answer = await _create(client, body)
    _error(response, answer, 400, "invalid_request", param)
    assert client.state.crons.list_jobs(include_disabled=True) == []


@pytest.mark.asyncio
async def test_a_whole_number_written_with_a_decimal_point_is_taken(client) -> None:
    # JSON does not tell 60 from 60.0, and many clients write seconds as floats.
    response, created = await _create(client, {**ASK, "schedule": {"every_secs": 60.0}})
    assert response.status == 201, created
    assert created["schedule"]["every_secs"] == 60
    assert type(created["schedule"]["every_secs"]) is int
    at = float(int(time.time()) + 3600)
    response, created = await _create(client, {**ASK, "schedule": {"at": at}})
    assert response.status == 201, created
    assert created["schedule"]["at"] == int(at)


@pytest.mark.asyncio
async def test_a_policy_that_turns_cron_off_refuses_a_schedule_before_it_is_written(
    client, monkeypatch
) -> None:
    from kiro_crew import mcp_cron

    asked: list[str | None] = []

    def deny(session_key: str | None = None) -> str:
        asked.append(session_key)
        return "Error: cron scheduling blocked by governance policy: off"

    monkeypatch.setattr(mcp_cron, "_vet_cron_capability_governance", deny)
    for headers in (None, AS_OWNER):
        body = ASK if headers is None else {**ASK, "model": OWNER_MODEL}
        response, answer = await _create(client, body, headers=headers)
        _error(response, answer, 403, "cron_disabled")
    assert asked == ["cron:crew_api_schedules"] * 2
    assert client.state.crons.list_jobs(include_disabled=True) == []


@pytest.mark.asyncio
async def test_an_update_cannot_set_an_at_time_or_change_nothing(client) -> None:
    _, created = await _create(client)
    in_an_hour = {"at": int(time.time()) + 3600}
    response, body = await _call(client, "PATCH", _item(created["id"]), {"schedule": in_an_hour})
    _error(response, body, 400, "invalid_request", "schedule.at")
    response, body = await _call(client, "PATCH", _item(created["id"]), {})
    _error(response, body, 400, "invalid_request")
    response, body = await _call(client, "PATCH", _item(created["id"]), {"status": "off"})
    _error(response, body, 400, "invalid_request", "status")


@pytest.mark.asyncio
async def test_a_schedule_that_changed_hands_under_the_lock_is_not_found(
    client, monkeypatch
) -> None:
    _, created = await _create(client)

    async def moved(*_args: Any, **_kwargs: Any) -> bool:
        raise PermissionError("Cron job ownership violation")

    monkeypatch.setattr(client.state.crons, "enable_job_async", moved)
    response, body = await _call(client, "PATCH", _item(created["id"]), {"status": "paused"})
    _error(response, body, 404, "not_found")


@pytest.mark.asyncio
async def test_an_edit_is_not_saved_if_its_pause_fails(client, monkeypatch) -> None:
    _, created = await _create(client)
    crons = client.state.crons

    async def busy(*_args: Any, **_kwargs: Any) -> bool:
        raise CronStoreBusy("busy")

    monkeypatch.setattr(crons, "enable_job_async", busy)
    response, body = await _call(
        client, "PATCH", _item(created["id"]), {"status": "paused", "message": "New message"}
    )
    _error(response, body, 503, "instance_unavailable")
    job = crons.get_job(created["id"].removeprefix("sch_"))
    assert (job.enabled, job.message) == (True, created["message"])


@pytest.mark.asyncio
async def test_a_pause_with_an_invalid_cron_is_refused_before_any_write(client) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    before = copy.copy(client.state.crons.get_job(job_id))
    response, body = await _call(
        client,
        "PATCH",
        _item(created["id"]),
        {"status": "paused", "schedule": {"cron": "61 * * * *"}},
    )
    _error(response, body, 400, "invalid_request", "schedule.cron")
    job = client.state.crons.get_job(job_id)
    assert (job.enabled, job.schedule) == (True, before.schedule)
    response, row = await _call(client, "GET", schedules.PATH)
    assert response.status == 200, row
    assert row["data"][0]["status"] == "active"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("edit", "param"),
    [
        ({"name": "a\nb"}, ""),
        ({"name": "x" * (MAX_SHORT_STRING + 1)}, ""),
        ({"message": "x" * (MAX_CRON_MESSAGE + 1)}, "message"),
    ],
    ids=["multiline-name", "long-name", "long-message"],
)
async def test_a_pause_with_invalid_fields_changes_nothing(client, edit, param) -> None:
    _, created = await _create(client)
    crons = client.state.crons
    job_id = created["id"].removeprefix("sch_")
    before = job_record(crons.get_job(job_id))
    response, body = await _call(
        client, "PATCH", _item(created["id"]), {"status": "paused", **edit}
    )
    _error(response, body, 400, "invalid_request", param)
    assert job_record(crons.get_job(job_id)) == before


@pytest.mark.asyncio
async def test_an_app_keeps_at_most_the_limit_and_the_owner_has_none(client, monkeypatch) -> None:
    monkeypatch.setattr(schedules, "GRANT_SCHEDULES_MAX", 2)
    for _ in range(2):
        response, body = await _create(client)
        assert response.status == 201, body
    response, body = await _create(client)
    _error(response, body, 403, "schedule_limit_reached")
    assert len(client.state.crons.list_jobs(include_disabled=True)) == 2
    # Another grant and the owner count on their own.
    response, _ = await _create(client, headers=_as_grant(OTHER_GRANT))
    assert response.status == 201
    for _ in range(3):
        response, _ = await _create(client, {**ASK, "model": OWNER_MODEL}, headers=AS_OWNER)
        assert response.status == 201


@pytest.mark.asyncio
async def test_creates_at_the_same_moment_cannot_both_take_the_last_place(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(schedules, "GRANT_SCHEDULES_MAX", 1)
    answers = await asyncio.gather(*(_create(client) for _ in range(4)))
    assert sorted(response.status for response, _ in answers) == [201, 403, 403, 403]
    assert len(client.state.crons.list_jobs(include_disabled=True)) == 1


@pytest.mark.asyncio
async def test_a_retry_with_the_same_key_creates_one_schedule(client) -> None:
    headers = {**_as_grant(), "Idempotency-Key": "k-1"}
    first, one = await _create(client, headers=headers)
    second, two = await _create(client, headers=headers)
    assert (first.status, second.status) == (201, 201)
    assert one["id"] == two["id"]
    assert len(client.state.crons.list_jobs(include_disabled=True)) == 1


@pytest.mark.asyncio
async def test_a_keyed_retry_of_a_random_day_replays_the_first_create(client) -> None:
    # R(28-31) in February draws a day that may not exist. The retry of a create that
    # was saved draws the same day, so it replays the 201 rather than answering 400.
    asked = {**ASK, "schedule": {"cron": "0 0 R(28-31) 2 *"}}
    for attempt in range(40):
        headers = {**_as_grant(), "Idempotency-Key": f"feb-{attempt}"}
        first, created = await _create(client, asked, headers=headers)
        if first.status == 201:
            break
    else:
        pytest.fail("no key drew a day February has")
    for _ in range(10):
        again, replayed = await _create(client, asked, headers=headers)
        assert again.status == 201, replayed
        assert replayed["id"] == created["id"]
    assert len(client.state.crons.list_jobs(include_disabled=True)) == 1


def test_a_key_run_once_refuses_draws_no_seed_from_it() -> None:
    # A key with a byte the server kept as a surrogate cannot be encoded: it gets a
    # fresh seed, and run_once answers it with its 400.
    from multidict import CIMultiDict

    def keyed(*keys: str) -> Any:
        return SimpleNamespace(
            headers=CIMultiDict((schedules.idempotency.HEADER, key) for key in keys)
        )

    who = schedules._Who(grant_id=None)
    for keys in (["k\udcff"], ["a", "b"], [""]):
        assert schedules._keyed_seed(keyed(*keys), who) is None
    seed = schedules._keyed_seed(keyed("k-1"), who)
    assert seed is not None and seed == schedules._keyed_seed(keyed("k-1"), who)


@pytest.mark.asyncio
async def test_an_oversized_emoji_message_is_refused(client) -> None:
    # Each emoji is 4 bytes as UTF-8 and 12 characters JSON-escaped: under the turn's
    # input limit, but the schedule answered would not fit the idempotency record.
    asked = {**ASK, "message": "\U0001f642" * 23000}
    response, body = await _create(client, asked, headers=_as_grant())
    _error(response, body, 400, "invalid_request", "message")
    assert client.state.crons.list_jobs(include_disabled=True) == []
    # Just under the bound is a schedule like any other.
    fits = {**ASK, "message": "\U0001f642" * (schedules.MESSAGE_JSON_MAX // 12 - 1)}
    response, created = await _create(client, fits, headers=_as_grant())
    assert response.status == 201, created


@pytest.mark.asyncio
async def test_a_message_over_the_store_cap_is_refused_on_create(client) -> None:
    response, body = await _create(client, {**ASK, "message": "x" * (MAX_CRON_MESSAGE + 1)})
    _error(response, body, 400, "invalid_request", "message")
    assert client.state.crons.list_jobs(include_disabled=True) == []


@pytest.mark.asyncio
async def test_no_answer_carries_the_quota_headers_the_spec_marks_not_served(client) -> None:
    created_response, created = await _create(
        client, {**ASK, "model": OWNER_MODEL}, headers=AS_OWNER
    )
    answers = [created_response]
    for method, path, body in (
        ("GET", schedules.PATH, None),
        ("PATCH", _item(created["id"]), {"name": "x"}),
        ("POST", _item(created["id"], run=True), None),
    ):
        response, _ = await _call(client, method, path, body, headers=AS_OWNER)
        answers.append(response)
    await _settled(client, created["id"], headers=AS_OWNER)
    response, _ = await _call(client, "DELETE", _item(created["id"]), headers=AS_OWNER)
    answers.append(response)
    for response in answers:
        assert response.status < 300
        assert not {h for h in response.headers if h.startswith("X-Crew-Quota-")}
    for method, pattern in PATHS:
        marks = _PUBLIC[pattern][method.lower()]["x-crew-not-served-yet"]
        assert marks == {
            "response-headers": [
                "X-Crew-Quota-Limit",
                "X-Crew-Quota-Remaining",
                "X-Crew-Quota-Reset",
            ]
        }


# ── runs ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("as_owner", [False, True])
async def test_a_schedule_run_is_dispatched_as_automation(client, as_owner) -> None:
    headers = AS_OWNER if as_owner else _as_grant()
    model = OWNER_MODEL if as_owner else BOT
    _, created = await _create(client, {**ASK, "model": model}, headers=headers)
    job = client.state.crons.get_job(created["id"].removeprefix("sch_"))

    assert await runs.fire(client.state, job, client.state.crons) == "Done."
    assert len(client.turn.entered) == 1
    assert client.turn.entered[0]["kwargs"]["_sound_automation"] is True
    # Nobody typed it: the owner's run is the schedule's, a grant's the app's.
    assert client.turn.entered[0]["kwargs"]["_turn_actor"] == ("cron" if as_owner else "app")


@pytest.mark.asyncio
@pytest.mark.parametrize("as_owner", [False, True])
async def test_a_run_with_a_tool_call_keeps_and_summarizes_its_reply(
    client, monkeypatch, as_owner
) -> None:
    headers = AS_OWNER if as_owner else _as_grant()
    model = OWNER_MODEL if as_owner else BOT
    _, created = await _create(client, {**ASK, "model": model}, headers=headers)
    job = client.state.crons.get_job(created["id"].removeprefix("sch_"))
    monkeypatch.setattr(runs, "_run_chat", _ToolTurn())
    # The schedule's line holds the reply's text, not the call: a run is read from its
    # rows, as it always was.
    assert await runs.fire(client.state, job, client.state.crons) == "Let me look. Found it."
    response, kept = await _call(
        client, "GET", f"/v1/responses/{job.crew_api_response}", headers=headers
    )
    assert response.status == 200, kept
    # The record keeps the reply alone, as one message: the call was the live answer's.
    assert [(i["type"], i["content"][0]["text"]) for i in kept["output"]] == [
        ("message", "Let me look. Found it.")
    ]
    assert kept["status"] == "completed"


@pytest.mark.asyncio
async def test_a_run_is_a_turn_of_the_grant_kept_as_a_response(client) -> None:
    _, created = await _create(client)
    response, started = await _call(client, "POST", _item(created["id"], run=True))
    assert response.status == 202, started
    _valid("ScheduleRun", started)
    assert started["schedule"] == created["id"]
    row = await _settled(client, created["id"])
    _valid("Schedule", row)
    assert row["last_run"]["status"] == "ok"
    assert row["last_run"]["response"] == started["response"]
    entered = client.turn.entered[0]
    slot = entered["slot"]
    # A grant's session: every tool call waits for the owner.
    assert slot._app == f"local-grant:{GRANT}"
    assert slot.agent == BOT
    assert slot.messages[0]["meta"][TEXT_INJECTED_META_KEY] is True
    assert entered["kwargs"]["_directive_user_origin"] is False
    assert entered["message"] == ASK["message"]
    # Its session is gone, and its turn reads back to the app alone.
    assert slot.key not in client.state._slots
    response, kept = await _call(client, "GET", f"/v1/responses/{started['response']}")
    assert response.status == 200, kept
    assert kept["status"] == "completed"
    assert kept["output"][0]["content"][0]["text"] == "Done."
    response, other = await _call(
        client, "GET", f"/v1/responses/{started['response']}", headers=_as_grant(OTHER_GRANT)
    )
    assert response.status == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("as_owner", [False, True])
@pytest.mark.parametrize("ending", ["completed", "failed", "cancelled", "refused"])
async def test_a_run_registers_its_session_until_cleanup(
    client, monkeypatch, as_owner, ending
) -> None:
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    headers = AS_OWNER if as_owner else _as_grant()
    model = OWNER_MODEL if as_owner else BOT
    client.turn.release = asyncio.Event()
    if ending == "failed":
        client.turn.raises = RuntimeError("turn failed")
    _, created = await _create(client, {**ASK, "model": model}, headers=headers)
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    inspected: list[tuple[str, bool]] = []
    original_spawn = runs.spawn_guarded_turn
    fenced: list[str] = []
    original_fence = crons._fence_run_keys

    def fence(job_id, claim, stack):
        keys = original_fence(job_id, claim, stack)
        fenced.extend(keys)
        return keys

    monkeypatch.setattr(crons, "_fence_run_keys", fence)

    def spawn(state, slot, coroutine):
        key = effective_session_key(slot)
        inspected.append(
            (key, crons._active_session_keys.get(job_id, {}).get(key) is crons._claims[job_id])
        )
        if ending == "refused":
            coroutine.close()
            raise runs.Refusal(429, "concurrency_limit", "no turn available")
        return original_spawn(state, slot, coroutine)

    monkeypatch.setattr(runs, "spawn_guarded_turn", spawn)
    try:
        response, started = await _call(
            client, "POST", _item(created["id"], run=True), headers=headers
        )
        assert response.status == 202, started
        if ending != "refused":
            await asyncio.wait_for(client.turn.started.wait(), timeout=default_timeout())
            assert inspected[0][0] in crons.active_session_keys()
            if ending == "cancelled":
                assert await crons.cancel(job_id)
                assert fenced == [inspected[0][0]]
            else:
                client.turn.release.set()
        await _settled(client, created["id"], headers=headers)
        assert inspected and inspected[0][0].startswith("dashboard:resp-")
        assert inspected[0][1], "the run's actual session was not registered under its claim"
        # As a POST /v1/responses turn: its slot is removed and its session not reset.
        client.state.sessions.reset.assert_not_awaited()
        assert job_id not in crons._active_session_keys
        assert not crons._finished_session_keys
    finally:
        client.turn.release.set()


@pytest.mark.asyncio
async def test_an_owner_run_maps_its_approval_slot_to_its_response(client) -> None:
    from kiro_crew.dashboard.crew_api_public_approvals import _turn_of

    _, created = await _create(client, {**ASK, "model": OWNER_MODEL}, headers=AS_OWNER)
    response, started = await _call(
        client, "POST", _item(created["id"], run=True), headers=AS_OWNER
    )
    assert response.status == 202, started
    await _settled(client, created["id"], headers=AS_OWNER)
    slot = client.turn.entered[0]["slot"]
    assert _turn_of({"slot": slot.key, "origin": "native"}) == started["response"]


@pytest.mark.asyncio
@pytest.mark.parametrize("with_done", [False, True])
async def test_an_admission_refused_run_never_started_and_counts_no_failure(
    client, monkeypatch, with_done
) -> None:
    from kiro_crew.shared_crew.admission import ReasonCode
    from kiro_crew.shared_crew.turn_gate import note_admission_ended

    async def refused(_state, slot, _message, **_kwargs):
        note_admission_ended(
            slot, SimpleNamespace(work=SimpleNamespace(reason=ReasonCode.CREW_ACTIVE_LIMIT))
        )
        if with_done:
            slot.append("done", "", "done")

    monkeypatch.setattr(runs, "_run_chat", refused)
    _, created = await _create(client)
    job = client.state.crons.get_job(created["id"].removeprefix("sch_"))
    for _ in range(3):
        job.run_never_started = False
        assert await runs.fire(client.state, job) is None
        assert job.run_never_started is True
        assert job.last_status == "error"
        assert job.consecutive_failures == 0
        assert job.enabled and not job.auto_paused
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_a_run_a_cron_profile_would_govern_otherwise_is_refused(
    client, monkeypatch, tmp_path
) -> None:
    # The turn's tools are judged on its resp- session (the dashboard surface): a
    # profile bound to the cron surface would not reach them, so the run is refused.
    import json

    from kiro_crew.platform import governance_profiles as gp

    profiles = tmp_path / "profiles"
    profiles.mkdir()
    monkeypatch.setattr(gp, "_PROFILES_DIR", profiles)
    (profiles / "cron.json").write_text(
        json.dumps(
            {
                "name": "cron",
                "bind": {"type": "surface", "id": "cron"},
                "channels": {"members": {"mode": "allow", "allow": ["discord"]}},
            }
        )
    )
    gp.reset_store()
    try:
        _, created = await _create(client)
        job = client.state.crons.get_job(created["id"].removeprefix("sch_"))
        assert await runs.fire(client.state, job) is None
        assert client.turn.entered == []
        assert job.fire_time_denied
        assert runs._GOVERNED_APART in job.last_error
        assert job.consecutive_failures == 0
        # Refused before it writes anything: no conversation, so no event either.
        kept = client.state._crew_api_schedule_runs.conversations._dir()
        assert not kept.exists() or list(kept.glob("conv_*")) == []
    finally:
        gp.reset_store()


@pytest.mark.asyncio
async def test_a_run_continues_the_conversation_it_names(client) -> None:
    response, conversation = await _call(client, "POST", "/v1/conversations", {})
    assert response.status == 200, conversation
    _, created = await _create(client, {**ASK, "conversation": conversation["id"]})
    for _ in range(2):
        _, started = await _call(client, "POST", _item(created["id"], run=True))
        await _settled(client, created["id"])
        await async_wait_until(
            lambda: started["response"] not in client.state._crew_api_schedule_runs.store.live
        )
    response, items = await _call(client, "GET", f"/v1/conversations/{conversation['id']}/items")
    assert response.status == 200, items
    texts = [part["text"] for item in items["data"] for part in item["content"]]
    assert texts.count(ASK["message"]) == 2
    # The second turn was given the first one as context.
    assert ASK["message"] in client.turn.entered[1]["message"]
    assert "Done." in client.turn.entered[1]["message"]


def _give_workspace(client, conversation_id: str) -> None:
    """Mark *conversation_id*'s record as one made with ``crew``."""
    import json

    from kiro_crew import session_mounts
    from kiro_crew.dashboard.crew_api_conversations import WORKSPACE_FIELD

    store = client.state._crew_api_schedule_runs.conversations
    path = store._path(conversation_id)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw[WORKSPACE_FIELD] = session_mounts.to_record(
        session_mounts.SessionWorkspace(roots=("/w/apps/app",), workdir="/w/apps/app/proj")
    )
    path.write_text(json.dumps(raw), encoding="utf-8")


@pytest.mark.asyncio
async def test_a_conversation_made_with_crew_is_never_scheduled(client) -> None:
    # A scheduled run binds no working directory, so it would run elsewhere than its record.
    response, conversation = await _call(client, "POST", "/v1/conversations", {})
    assert response.status == 200, conversation
    _give_workspace(client, conversation["id"])
    response, body = await _create(client, {**ASK, "conversation": conversation["id"]})
    _error(response, body, 400, "invalid_request", "conversation")


@pytest.mark.asyncio
async def test_a_run_never_continues_a_conversation_made_with_crew(client) -> None:
    response, conversation = await _call(client, "POST", "/v1/conversations", {})
    _, created = await _create(client, {**ASK, "conversation": conversation["id"]})
    _give_workspace(client, conversation["id"])
    await _call(client, "POST", _item(created["id"], run=True))
    await _settled(client, created["id"])
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_a_restart_hold_rejects_run_before_reserving_a_response(client, monkeypatch) -> None:
    _, created = await _create(client)
    crons = client.state.crons
    schedule_runs = runs.runs_of(client.state)
    expect = Mock(wraps=schedule_runs.expect)
    monkeypatch.setattr(schedule_runs, "expect", expect)
    crons.hold_claims(True)
    try:
        response, body = await _call(client, "POST", _item(created["id"], run=True))
        _error(response, body, 503, "instance_unavailable")
        assert response.headers["Retry-After"] == "1"
        expect.assert_not_called()
    finally:
        crons.hold_claims(False)


@pytest.mark.asyncio
async def test_a_second_run_while_one_runs_is_refused(client) -> None:
    client.turn.release = asyncio.Event()
    _, created = await _create(client)
    response, _ = await _call(client, "POST", _item(created["id"], run=True))
    assert response.status == 202
    await asyncio.wait_for(client.turn.started.wait(), timeout=default_timeout())
    response, body = await _call(client, "POST", _item(created["id"], run=True))
    _error(response, body, 409, "schedule_running")
    client.turn.release.set()
    await _settled(client, created["id"])


@pytest.mark.asyncio
async def test_a_second_run_before_the_first_reaches_its_turn_keeps_the_first_id(
    client, monkeypatch
) -> None:
    gate = asyncio.Event()
    real_fire = runs.fire

    async def held(state: Any, job: CronJob, cron_svc: CronService | None = None) -> str | None:
        await gate.wait()  # a gate the first run has not passed yet
        return await real_fire(state, job, cron_svc)

    monkeypatch.setattr(runs, "fire", held)
    _, created = await _create(client)
    first, started = await _call(client, "POST", _item(created["id"], run=True))
    assert first.status == 202
    second, body = await _call(client, "POST", _item(created["id"], run=True))
    _error(second, body, 409, "schedule_running")
    gate.set()
    row = await _settled(client, created["id"])
    assert row["last_run"]["response"] == started["response"]


@pytest.mark.asyncio
async def test_a_run_a_gate_refused_keeps_its_id_as_failed(client, monkeypatch) -> None:
    async def refused(state: Any, job: CronJob, cron_svc: CronService | None = None) -> str | None:
        return None  # what the cron callback does when its fire-time gate says no

    monkeypatch.setattr(runs, "fire", refused)
    _, created = await _create(client)
    _, started = await _call(client, "POST", _item(created["id"], run=True))
    response_id = started["response"]

    store = client.state._crew_api_schedule_runs.store
    # Kept by a task the run's end starts; the record on disk is what the route reads.
    # Read off the loop, as the routes read it: the save holds the file while it runs.
    await async_wait_until(lambda: store.load(response_id) is not None, off_loop=True)
    response, body = await _call(client, "GET", f"/v1/responses/{response_id}")
    assert response.status == 200, body
    assert (body["status"], body["error"]["message"]) == ("failed", runs.NOT_STARTED)


@pytest.mark.asyncio
async def test_a_run_whose_response_is_not_kept_names_none(client, monkeypatch) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    assert await client.state.crons.run_job(job_id)
    assert client.state.crons.get_job(job_id).crew_api_response.startswith("resp_")

    async def lost(*_args: Any, **_kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(runs, "_record", lost)
    assert await client.state.crons.run_job(job_id)
    row = await _settled(client, created["id"])
    assert "response" not in row["last_run"]


@pytest.mark.asyncio
async def test_a_grant_ended_another_way_loses_its_schedule_at_its_next_run(client) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    del client.grants.rows[GRANT]  # expired, or the app revoked its own token
    assert await client.state.crons.run_job(job_id)
    await async_wait_until(lambda: client.state.crons.get_job(job_id) is None)
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_a_schedule_whose_grant_was_revoked_does_not_run_at_its_first_fire(client) -> None:
    # The revoke's cleanup ran before the create reached disk, so it removed nothing.
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    del client.grants.rows[GRANT]
    job = client.state.crons.get_job(job_id)
    assert await runs.fire(client.state, job, client.state.crons) is None
    assert client.turn.entered == []
    assert (job.last_status, job.fire_time_denied) == ("error", True)
    await async_wait_until(lambda: client.state.crons.get_job(job_id) is None)


@pytest.mark.asyncio
async def test_a_run_that_finds_its_conversation_busy_counts_no_failure(client) -> None:
    _, conversation = await _call(client, "POST", "/v1/conversations", {})
    _, created = await _create(client, {**ASK, "conversation": conversation["id"]})
    job_id = created["id"].removeprefix("sch_")
    conversations = client.state._crew_api_schedule_runs.conversations
    assert conversations.claim(conversation["id"])  # another turn runs in it
    try:
        assert await client.state.crons.run_job(job_id)
    finally:
        conversations.release(conversation["id"])
    job = client.state.crons.get_job(job_id)
    assert job.last_status == "error"
    assert job.consecutive_failures == 0
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_a_one_shot_retried_on_a_busy_conversation_writes_one_history_row(client) -> None:
    # The one-shot stays queued while its conversation is busy and is retried on every
    # timer pass; only the first refusal writes a row to the index every job shares.
    _, conversation = await _call(client, "POST", "/v1/conversations", {})
    at = {"at": int(time.time()) + 3600}
    _, created = await _create(client, {**ASK, "schedule": at, "conversation": conversation["id"]})
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    conversations = client.state._crew_api_schedule_runs.conversations
    assert conversations.claim(conversation["id"])  # another turn runs in it
    try:
        for _ in range(3):
            await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
        rows, _total = await crons.get_history().get_job_history(job_id)
        assert len(rows) == 1
        # A person's own Run during the wait still writes its row.
        assert await crons.run_job(job_id)
        rows, _total = await crons.get_history().get_job_history(job_id)
        assert len(rows) == 2
    finally:
        conversations.release(conversation["id"])
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_an_overdue_one_shot_kept_on_a_busy_conversation_lists_its_next_attempt(
    client, monkeypatch
) -> None:
    # Due while its conversation is busy, the one-shot is refused and stays enabled,
    # so the list names the timer's next attempt rather than no next run.
    _, conversation = await _call(client, "POST", "/v1/conversations", {})
    crons = client.state.crons
    job = await crons.add_job_async(
        ASK["name"],
        ASK["message"],
        at_ts=time.time() - 3600,
        created_by=runs.owner_tag(GRANT),
        agent_id=BOT,
        persistent_session=False,
        hide_in_chat=True,
        crew_api_conversation=conversation["id"],
    )
    conversations = client.state._crew_api_schedule_runs.conversations
    assert conversations.claim(conversation["id"])  # another turn runs in it
    try:
        await crons._run_claimed_manual(job.id, crons._claim_run(job.id, "scheduled"))
    finally:
        conversations.release(conversation["id"])
    attempted = crons.get_job(job.id)
    assert attempted.enabled and attempted.last_run_ts is not None
    ManualClock(start=attempted.last_run_ts + 1).install(monkeypatch, schedule)
    response, body = await _call(client, "GET", schedules.PATH)
    assert response.status == 200, body
    row = next(row for row in body["data"] if row["id"] == schedules.ID_PREFIX + job.id)
    assert row["next_run_at"] == int(attempted.last_run_ts + _TIMER_POLL_SECS)


@pytest.mark.asyncio
async def test_a_removed_schedules_refusal_is_not_kept(client) -> None:
    # The refusal memory holds only live schedules: one deleted while it waited never
    # fires again to clear its own entry, so the next write drops it.
    schedule_runs = runs.runs_of(client.state)
    schedule_runs.refused["gone0000"] = ("failed: busy", True, None, None)
    _, conversation = await _call(client, "POST", "/v1/conversations", {})
    at = {"at": int(time.time()) + 3600}
    _, created = await _create(client, {**ASK, "schedule": at, "conversation": conversation["id"]})
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    assert schedule_runs.conversations.claim(conversation["id"])
    try:
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    finally:
        schedule_runs.conversations.release(conversation["id"])
    assert set(schedule_runs.refused) == {job_id}


@pytest.mark.asyncio
async def test_a_quiet_one_shot_retry_preserves_the_first_response(client, monkeypatch) -> None:
    _, conversation = await _call(client, "POST", "/v1/conversations", {})
    at = {"at": int(time.time()) + 3600}
    _, created = await _create(client, {**ASK, "schedule": at, "conversation": conversation["id"]})
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    schedule_runs = runs.runs_of(client.state)
    save = Mock(wraps=schedule_runs.store.save)
    monkeypatch.setattr(schedule_runs.store, "save", save)
    assert schedule_runs.conversations.claim(conversation["id"])
    try:
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
        first = crons.get_job(job_id).crew_api_response
        assert first and schedule_runs.store.load(first)["response"]["status"] == "failed"
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
        assert (save.call_count, crons.get_job(job_id).crew_api_response) == (1, first)

        response, started = await _call(client, "POST", _item(created["id"], run=True))
        assert response.status == 202, started
        await _settled(client, created["id"])
        promised = started["response"]
        assert promised != first and crons.get_job(job_id).crew_api_response == promised
        assert schedule_runs.store.load(promised)["response"]["status"] == "failed"
    finally:
        schedule_runs.conversations.release(conversation["id"])


@pytest.mark.asyncio
async def test_a_refusal_whose_response_was_not_saved_is_saved_on_the_next_retry(
    client, monkeypatch
) -> None:
    # After a failed Response write (a full disk), the next identical retry writes the
    # Response again, and the streak still writes one history row.
    _, conversation = await _call(client, "POST", "/v1/conversations", {})
    at = {"at": int(time.time()) + 3600}
    _, created = await _create(client, {**ASK, "schedule": at, "conversation": conversation["id"]})
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    schedule_runs = runs.runs_of(client.state)
    real_save = schedule_runs.store.save
    failing = [True]

    def save(record: Any) -> None:
        if failing[0]:
            raise OSError("no space left on device")
        real_save(record)

    monkeypatch.setattr(schedule_runs.store, "save", save)
    assert schedule_runs.conversations.claim(conversation["id"])
    try:
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
        assert not crons.get_job(job_id).crew_api_response
        failing[0] = False
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
        kept = crons.get_job(job_id).crew_api_response
        assert kept and schedule_runs.store.load(kept)["response"]["status"] == "failed"
        # The failed write did not reopen the streak: still one history row.
        rows, _total = await crons.get_history().get_job_history(job_id)
        assert len(rows) == 1
    finally:
        schedule_runs.conversations.release(conversation["id"])


@pytest.mark.asyncio
async def test_a_paused_grant_skips_the_run_and_an_ended_one_fails_it(client) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    client.grants.rows[GRANT]["status"] = la.PAUSED
    assert await client.state.crons.run_job(job_id)
    assert client.turn.entered == []
    assert client.fired[-1] == runs.GRANT_PAUSED_SKIP
    assert client.state.crons.get_job(job_id).last_status is None
    client.grants.rows[GRANT]["status"] = la.ACTIVE
    client.grants.rows[GRANT]["bots"] = []
    assert await client.state.crons.run_job(job_id)
    assert client.turn.entered == []
    job = client.state.crons.get_job(job_id)
    assert (job.last_status, job.last_error) == ("error", "the app may no longer run this Bot")
    # The run is kept as failed, so its id reads why.
    response, kept = await _call(client, "GET", f"/v1/responses/{job.crew_api_response}")
    assert response.status == 200, kept
    assert kept["status"] == "failed"
    # Nor may the app run it now.
    response, body = await _call(client, "POST", _item(created["id"], run=True))
    _error(response, body, 404, "model_not_found")


@pytest.mark.asyncio
async def test_a_fair_admission_refusal_leaves_a_one_shot_queued(client, monkeypatch) -> None:
    # A full or expired admission queue started nothing: the one-shot stays enabled
    # and due, counts no failure, and its turn is never entered.
    from types import SimpleNamespace

    from kiro_crew.shared_crew import admission_gate
    from kiro_crew.shared_crew.admission import ReasonCode

    async def refuse(coro: Any, **_kwargs: Any) -> Any:
        coro.close()
        raise admission_gate.AdmissionRefused(SimpleNamespace(reason=ReasonCode.CREW_ACTIVE_LIMIT))

    monkeypatch.setattr(admission_gate, "admit_and_run", refuse)
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
        gc.collect()
    # The refused run built no turn, so no coroutine was left unawaited.
    assert not [w for w in caught if "never awaited" in str(w.message)]
    job = crons.get_job(job_id)
    assert job.enabled and not run_parks_one_shot(job)
    assert job.consecutive_failures == 0
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_an_admitted_run_binds_its_turns_session_to_the_admitted_root(
    client, monkeypatch
) -> None:
    # Admitted under the cron key, the turn runs on a session of its own: that
    # session is bound to the same root and budget, so a subagent the turn starts is
    # charged to the root and holds it.
    from types import SimpleNamespace

    from kiro_crew.shared_crew import admission_gate
    from kiro_crew.shared_crew.turn_gate import mark_admitted

    bound: list[tuple[str, str, str]] = []
    service = SimpleNamespace(bind_session=lambda *args: bound.append(args))

    async def admit(coro: Any, **_kwargs: Any) -> Any:
        with mark_admitted("work-1"):
            task = asyncio.ensure_future(coro)
        return await task

    # Only the schedule run path sees the fake service; every other reader keeps
    # the real one (fair admission off).
    gate = SimpleNamespace(
        **{name: getattr(admission_gate, name) for name in dir(admission_gate)},
    )
    gate.admit_and_run = admit
    gate.installed_service = lambda: service
    monkeypatch.setattr(runs, "admission_gate", gate)
    # A one-shot: a recurring schedule's timer claim waits out a random delay first.
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    await client.state.crons._run_claimed_manual(
        job_id, client.state.crons._claim_run(job_id, "scheduled")
    )
    assert [(key.startswith("cron:"), root) for key, _budget, root in bound] == [(False, "work-1")]
    assert bound[0][1] == admission_gate.AUTOMATION_PRINCIPAL.id


@pytest.mark.asyncio
async def test_a_policy_turned_off_while_the_run_waits_for_admission_refuses_it(
    client, monkeypatch
) -> None:
    # The fire-time gate ran before the wait: the check is made again once admitted,
    # so a cron policy turned off meanwhile starts no turn and counts no failure.
    from cron_gate_pool_stub import run_gate_inline

    from kiro_crew import executors, mcp_cron

    monkeypatch.setattr(executors, "run_in_cron_gate_pool", run_gate_inline)
    monkeypatch.setattr(
        mcp_cron, "vet_job_at_fire_time", lambda job: "Error: cron scheduling blocked"
    )
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    assert await client.state.crons.run_job(job_id)
    job = client.state.crons.get_job(job_id)
    assert client.turn.entered == []
    assert (job.last_status, job.consecutive_failures) == ("error", 0)
    assert "cron scheduling blocked" in (job.last_error or "")


@pytest.mark.asyncio
@pytest.mark.parametrize("promised", [False, True])
async def test_a_bot_paused_while_the_run_waits_for_admission_skips_it(
    client, monkeypatch, promised
) -> None:
    # The paused-Bot skip ran before the wait: it is made again once admitted, so a
    # pause made meanwhile starts no turn, counts no failure and keeps the last run.
    from kiro_crew import bot_pause, crew_pause
    from kiro_crew.shared_crew import admission_gate

    pause_in_wait = paused = False
    # As the admission service does, an admitted run that raises is settled as failed.
    failed: list[BaseException] = []

    async def admit(coro: Any, **_kwargs: Any) -> Any:
        nonlocal paused
        paused = pause_in_wait
        try:
            return await coro
        except BaseException as exc:
            failed.append(exc)
            raise

    gate = SimpleNamespace(
        **{name: getattr(admission_gate, name) for name in dir(admission_gate)},
    )
    gate.admit_and_run = admit
    monkeypatch.setattr(runs, "admission_gate", gate)
    monkeypatch.setattr(crew_pause, "paused_roots", lambda: ["member-reviewer"] if paused else [])
    monkeypatch.setattr(bot_pause, "paused_bot_for_job", lambda _job, _cfg: BOT if paused else "")
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    assert await client.state.crons.run_job(job_id)
    completed = (await _settled(client, created["id"]))["last_run"]
    assert completed["status"] == "ok"
    # Still never started while the skip is saved: a deadline there counts no failure.
    unstarted_in_save: list[bool] = []
    real_keep_refused = runs._keep_refused

    async def keep_refused(*args: Any, **kwargs: Any) -> Any:
        unstarted_in_save.append(client.state.crons.get_job(job_id).run_never_started)
        return await real_keep_refused(*args, **kwargs)

    monkeypatch.setattr(runs, "_keep_refused", keep_refused)
    pause_in_wait = True
    response_id = client.state._crew_api_schedule_runs.expect(job_id) if promised else None
    assert await client.state.crons.run_job(job_id)
    assert unstarted_in_save == ([True] if promised else [])
    assert len(client.turn.entered) == 1
    assert client.fired[-1] == bot_pause.PAUSED_SKIP
    assert failed == []
    job = client.state.crons.get_job(job_id)
    assert (job.last_status, job.consecutive_failures) == ("ok", 0)
    assert (await _settled(client, created["id"]))["last_run"] == completed
    if response_id is not None:
        response, kept = await _call(client, "GET", f"/v1/responses/{response_id}")
        assert response.status == 200, kept
        assert kept["error"]["message"] == bot_pause.PAUSED_SKIP


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("hide_in_chat", False),
        ("new_chat_per_run", True),
        ("minimal_context", True),
        ("model", "claude-sonnet-4"),
        ("channel", "C0123"),
        ("approval_mode", "auto"),
        ("on_tab_close", "fresh"),
        ("persistent_session", True),
        # Stored by truthiness downstream: the string would save True.
        ("persistent_session", "false"),
    ],
)
@pytest.mark.asyncio
async def test_the_schedule_page_cannot_save_a_setting_a_schedule_run_ignores(
    client, monkeypatch, field, value
) -> None:
    # A setting saved and then silently not used is worse than a clear refusal; the
    # same field sent with the value the job already holds still saves.
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import cron as cron_handlers
    from kiro_crew.dashboard.handlers.cron import api_cron_update

    async def owner(*_args: Any) -> None:
        return None  # the dashboard owner's own session, the caller the page is

    monkeypatch.setattr(cron_handlers, "require_owner_dashboard_request", owner)

    @web.middleware
    async def as_owner(request: web.Request, handler: Any) -> Any:
        request["user"] = "local-app"
        request["app"] = ""
        return await handler(request)

    page = web.Application(middlewares=[as_owner])
    page["state"] = client.state
    page.router.add_route("PATCH", "/api/crons/{job_id}", api_cron_update)
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    job = client.state.crons.get_job(job_id)
    before = job_record(job)
    async with TestClient(TestServer(page)) as schedule_page:
        response = await schedule_page.patch(f"/api/crons/{job_id}", json={field: value})
        body = await response.json()
        assert response.status == 400, body
        assert (body["code"], body["field"]) == ("unsupported_for_crew_api_schedule", field)
        assert job_record(client.state.crons.get_job(job_id)) == before
        same = {"hide_in_chat": job.hide_in_chat, "name": "Renamed"}
        response = await schedule_page.patch(f"/api/crons/{job_id}", json=same)
        assert response.status == 200, await response.text()


@pytest.mark.asyncio
async def test_a_one_shot_waiting_for_admission_reads_as_never_started(client, monkeypatch) -> None:
    # A wake deadline that cancels the wait must not consume a one-shot that never
    # dispatched: the marker is set for the wait and cleared once admitted.
    from types import SimpleNamespace

    from kiro_crew.shared_crew import admission_gate

    seen: list[bool] = []

    async def admit(coro: Any, **_kwargs: Any) -> Any:
        seen.append(job.run_never_started)
        return await coro

    gate = SimpleNamespace(
        **{name: getattr(admission_gate, name) for name in dir(admission_gate)},
    )
    gate.admit_and_run = admit
    monkeypatch.setattr(runs, "admission_gate", gate)
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    job = client.state.crons.get_job(job_id)
    audited: list[bool] = []
    real_audit = runs._audit

    async def audit(*args: Any, **kwargs: Any) -> Any:
        audited.append(job.run_never_started)
        return await real_audit(*args, **kwargs)

    monkeypatch.setattr(runs, "_audit", audit)
    assert await runs.fire(client.state, job, client.state.crons) is not None
    # Still unstarted through the preparation after admission, cleared at dispatch.
    assert seen == [True] and audited and all(audited)
    assert job.run_never_started is False


def test_a_random_day_is_judged_as_the_store_pins_it() -> None:
    # The store pins a bare R day of the month to 1-28; judged unpinned, a draw of 30
    # or 31 would refuse 0 0 R 2 * on some tries and accept it on others.
    for _ in range(60):
        assert schedules._schedule_kwargs({"cron": "0 0 R 2 *"}, update=False)


def test_the_cron_a_schedule_saves_is_the_one_its_check_judged() -> None:
    # A random field is pinned once, and that pinned expression is judged and saved:
    # an accepted schedule always has a next run, whatever the pick.
    from kiro_crew.cron_service.model import CronSchedule
    from kiro_crew.cron_service.schedule import never_fires

    for _ in range(60):
        try:
            saved = schedules._schedule_kwargs({"cron": "0 0 R(28-31) 2 *"}, update=False)
        except schedules._Bad:
            continue
        assert "R" not in saved["cron_expr"]
        assert not never_fires(CronSchedule(kind="cron", cron_expr=saved["cron_expr"]))


@pytest.mark.asyncio
async def test_a_run_that_raises_before_dispatch_is_a_failed_run(client, monkeypatch) -> None:
    # Not one left waiting: a one-shot whose run raised is parked as failed rather
    # than fired again on every timer pass.
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job = client.state.crons.get_job(created["id"].removeprefix("sch_"))

    async def broken(_job: Any) -> Any:
        raise RuntimeError("the transcript cannot be written")

    monkeypatch.setattr(runs, "_judge", broken)
    with pytest.raises(RuntimeError):
        await runs.fire(client.state, job, client.state.crons)
    assert job.run_never_started is False


@pytest.mark.asyncio
async def test_a_paused_grant_does_not_park_a_one_shot(client) -> None:
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job = client.state.crons.get_job(created["id"].removeprefix("sch_"))
    client.grants.rows[GRANT]["status"] = la.PAUSED
    assert await runs.fire(client.state, job, client.state.crons) == runs.GRANT_PAUSED_SKIP
    assert not run_parks_one_shot(job)
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_a_paused_one_shot_writes_one_history_row_while_it_waits(client) -> None:
    # A one-shot is retried on every timer pass while its grant is paused; only the
    # first skip writes a row to the history index that every job shares.
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    client.grants.rows[GRANT]["status"] = la.PAUSED
    crons = client.state.crons
    for _ in range(3):
        assert await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    assert client.fired[-1] == runs.GRANT_PAUSED_SKIP
    rows, _total = await crons.get_history().get_job_history(job_id)
    assert len(rows) == 1
    # A person's own Run during the wait still writes its row.
    assert await crons.run_job(job_id)
    rows, _total = await crons.get_history().get_job_history(job_id)
    assert len(rows) == 2


@pytest.mark.asyncio
async def test_schedules_manage_reads_only_its_own_schedule_runs(client, monkeypatch) -> None:
    # An app that schedules a run reads that run's Response; any other turn still
    # needs conversations:read or responses:write.
    audit = MagicMock()
    monkeypatch.setattr(response_reads, "sel", lambda: audit)
    only = _as_grant(scopes="schedules:manage bots:chat")
    _, created = await _create(client, headers=only)
    response, started = await _call(client, "POST", _item(created["id"], run=True), {}, only)
    assert response.status == 202, started
    await _settled(client, created["id"], headers=only)
    path = f"/v1/responses/{started['response']}"
    response, read = await _call(client, "GET", path, headers=only)
    assert response.status == 200, read
    assert read["id"] == started["response"]
    # The same grant's own POST /v1/responses turn is not a schedule run.
    response, turn = await _call(client, "POST", "/v1/responses", {"model": BOT, "input": "Hi"})
    assert response.status == 200, turn
    response, body = await _call(client, "GET", f"/v1/responses/{turn['id']}", headers=only)
    _error(response, body, 403, "insufficient_scope")
    # Nor is a run in a named conversation, whose earlier turns were in its context.
    _, conversation = await _call(client, "POST", "/v1/conversations", {})
    named = {**ASK, "conversation": conversation["id"]}
    _, in_conversation = await _create(client, named, headers=only)
    response, ran = await _call(client, "POST", _item(in_conversation["id"], run=True), {}, only)
    assert response.status == 202, ran
    await _settled(client, in_conversation["id"], headers=only)
    response, body = await _call(client, "GET", f"/v1/responses/{ran['response']}", headers=only)
    _error(response, body, 403, "insufficient_scope")
    # Every run of that schedule, a run refused before its turn included.
    conversations = client.state._crew_api_schedule_runs.conversations
    assert conversations.claim(conversation["id"])  # another turn runs in it
    try:
        response, refused = await _call(
            client, "POST", _item(in_conversation["id"], run=True), {}, only
        )
        assert response.status == 202, refused
        await async_wait_until(
            lambda: client.state.crons.get_job(
                in_conversation["id"].removeprefix("sch_")
            ).crew_api_response
            == refused["response"]
        )
    finally:
        conversations.release(conversation["id"])
    path_refused = f"/v1/responses/{refused['response']}"
    response, body = await _call(client, "GET", path_refused, headers=only)
    _error(response, body, 403, "insufficient_scope")
    # Another app's grant never reads it, and nor does one without the entitlement.
    other = _as_grant(OTHER_GRANT, scopes="schedules:manage bots:chat")
    response, body = await _call(client, "GET", path, headers=other)
    _error(response, body, 404, "not_found")
    lapsed = _as_grant(scopes="schedules:manage bots:chat", ents="")
    response, body = await _call(client, "GET", path, headers=lapsed)
    _error(response, body, 403, "entitlement_required")
    assert body["error"]["entitlement"] == "schedules.manage"
    denied = [
        call.kwargs["resources"]
        for call in audit.log_api_access.call_args_list
        if call.kwargs["outcome"] == "denied"
    ]
    assert denied == [
        f"response={turn['id']} found=yes code=insufficient_scope",
        f"response={ran['response']} found=yes code=insufficient_scope",
        f"response={refused['response']} found=yes code=insufficient_scope",
        f"response={started['response']} code=entitlement_required",
    ]
    # The owner reads its own runs as before, and not the app's.
    _, mine = await _create(client, {**ASK, "model": OWNER_MODEL}, headers=AS_OWNER)
    response, ran = await _call(client, "POST", _item(mine["id"], run=True), {}, AS_OWNER)
    assert response.status == 202, ran
    await _settled(client, mine["id"], headers=AS_OWNER)
    response, read = await _call(
        client, "GET", f"/v1/responses/{ran['response']}", headers=AS_OWNER
    )
    assert response.status == 200, read
    response, body = await _call(client, "GET", path, headers=AS_OWNER)
    _error(response, body, 404, "not_found")


@pytest.mark.asyncio
async def test_a_keyed_run_replays_after_the_bot_is_taken_from_the_grant(client) -> None:
    # The replay starts no turn, so a Bot outside the grant does not stop it;
    # a new key is still refused.
    _, created = await _create(client)
    keyed = {**_as_grant(), "Idempotency-Key": "run-1"}
    first, one = await _call(client, "POST", _item(created["id"], run=True), {}, keyed)
    assert first.status == 202, one
    client.grants.rows[GRANT]["bots"] = []
    again, two = await _call(client, "POST", _item(created["id"], run=True), {}, keyed)
    assert again.status == 202, two
    assert two["response"] == one["response"]
    fresh = {**_as_grant(), "Idempotency-Key": "run-2"}
    response, body = await _call(client, "POST", _item(created["id"], run=True), {}, fresh)
    _error(response, body, 404, "model_not_found")


@pytest.mark.asyncio
async def test_a_keyed_run_replays_after_the_schedule_is_deleted(client) -> None:
    # The schedule is looked up only for a run about to start. Another key, no key or
    # another grant's same key finds it gone.
    _, created = await _create(client)
    path = _item(created["id"], run=True)
    keyed = {**_as_grant(), "Idempotency-Key": "run-1"}
    first, one = await _call(client, "POST", path, {}, keyed)
    assert first.status == 202, one
    await _settled(client, created["id"])
    response, deleted = await _call(client, "DELETE", _item(created["id"]))
    assert response.status == 200, deleted
    again, two = await _call(client, "POST", path, {}, keyed)
    assert again.status == 202, two
    assert two == one
    other = {**_as_grant(OTHER_GRANT), "Idempotency-Key": "run-1"}
    for headers in ({**_as_grant(), "Idempotency-Key": "run-2"}, _as_grant(), other):
        response, body = await _call(client, "POST", path, {}, headers)
        _error(response, body, 404, "not_found")


@pytest.mark.asyncio
async def test_a_revoke_deletes_the_grants_schedules(client) -> None:
    _, mine = await _create(client)
    _, others = await _create(client, headers=_as_grant(OTHER_GRANT))
    assert await schedules.remove_grant_schedules(client.state, GRANT) == 1
    assert client.state.crons.get_job(mine["id"].removeprefix("sch_")) is None
    assert client.state.crons.get_job(others["id"].removeprefix("sch_")) is not None


class _CountedLock(asyncio.Lock):
    """``create_lock``, counting each ask for it."""

    def __init__(self) -> None:
        super().__init__()
        self.asked = 0

    async def acquire(self) -> Literal[True]:
        self.asked += 1
        return await super().acquire()


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["waiting for the lock", "writing"])
async def test_a_create_racing_a_revoke_leaves_no_schedule_of_the_grant(
    client, monkeypatch, when
) -> None:
    crons = client.state.crons
    lock = _CountedLock()
    monkeypatch.setattr(runs.runs_of(client.state), "create_lock", lock)
    entered, go = asyncio.Event(), asyncio.Event()
    add = crons.add_job_async

    async def held_add(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        await go.wait()
        return await add(*args, **kwargs)

    if when == "writing":
        monkeypatch.setattr(crons, "add_job_async", held_add)
        create = asyncio.ensure_future(_create(client))
        await asyncio.wait_for(entered.wait(), timeout=default_timeout())
    else:
        await lock.acquire()
        create = asyncio.ensure_future(_create(client))
        # Past every check that reads the grant: it asked for the lock.
        await async_wait_until(lambda: lock.asked == 2)
    del client.grants.rows[GRANT]  # the owner revoked it
    asked = lock.asked
    cleanup = asyncio.ensure_future(schedules.remove_grant_schedules(client.state, GRANT))
    # Done, or waiting for the lock.
    await async_wait_until(lambda: cleanup.done() or lock.asked > asked)
    if when == "writing":
        go.set()
    else:
        lock.release()
    response, body = await asyncio.wait_for(create, timeout=default_timeout())
    await asyncio.wait_for(cleanup, timeout=default_timeout())
    if when == "writing":
        # Judged before the revoke: made, then deleted by the cleanup.
        assert response.status == 201, body
    else:
        _error(response, body, 401, "token_revoked")
    assert crons.list_jobs(include_disabled=True) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["delete", "revoke"])
async def test_a_removed_schedule_ends_its_run_in_flight(client, how) -> None:
    client.turn.release = asyncio.Event()  # never set: only a cancel ends the turn
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    response, _ = await _call(client, "POST", _item(created["id"], run=True))
    assert response.status == 202
    await asyncio.wait_for(client.turn.started.wait(), timeout=default_timeout())
    assert client.state.crons.is_running(job_id)
    if how == "delete":
        response, deleted = await _call(client, "DELETE", _item(created["id"]))
        assert response.status == 200, deleted
    else:
        assert await schedules.remove_grant_schedules(client.state, GRANT) == 1
    assert client.state.crons.get_job(job_id) is None
    await async_wait_until(lambda: not client.state.crons.is_running(job_id))


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "run"), [("GET", None), ("DELETE", False), ("POST", True)])
async def test_an_unreadable_store_answers_503_not_an_empty_list_or_404(
    client, monkeypatch, method, run
) -> None:
    from kiro_crew.cron_service.store import CronStoreUnreadable

    _, created = await _create(client)

    def unreadable() -> None:
        raise CronStoreUnreadable("the cron store could not be read")

    monkeypatch.setattr(client.state.crons, "raise_if_store_unreadable", unreadable)
    path = schedules.PATH if run is None else _item(created["id"], run=run)
    response, body = await _call(client, method, path)
    _error(response, body, 503, "instance_unavailable")
    assert client.state.crons.get_job(created["id"].removeprefix("sch_")) is not None


@pytest.mark.asyncio
async def test_a_manual_run_cancelled_during_judgement_keeps_its_id(client, monkeypatch) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    judging = None

    async def held_judge(job):
        nonlocal judging
        judging = asyncio.current_task()
        entered.set()
        await release.wait()

    monkeypatch.setattr(runs, "_judge", held_judge)
    _, created = await _create(client)
    response, started = await _call(client, "POST", _item(created["id"], run=True))
    assert response.status == 202
    await asyncio.wait_for(entered.wait(), timeout=default_timeout())
    assert judging is not None
    judging.cancel()
    await _settled(client, created["id"])
    response, kept = await _call(client, "GET", f"/v1/responses/{started['response']}")
    assert response.status == 200, kept
    assert (kept["status"], kept["error"]["message"]) == ("failed", runs.STOPPED)
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_a_run_the_cron_service_cancels_mid_turn_keeps_its_id_as_failed(client) -> None:
    client.turn.release = asyncio.Event()  # never set: the turn is still running
    _, created = await _create(client)
    crons = client.state.crons
    job = crons.get_job(created["id"].removeprefix("sch_"))
    job.crew_api_response = "resp_previous"
    response_id = client.state._crew_api_schedule_runs.expect(job.id)
    crons._runs.claim(job.id, "manual")  # the claim POST .../run takes
    try:
        # What the cron deadline does: cancel the callback while the turn runs.
        running = asyncio.ensure_future(runs.fire(client.state, job, crons))
        await asyncio.wait_for(client.turn.started.wait(), timeout=default_timeout())
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    finally:
        crons._claims.pop(job.id, None)
    # No teardown took the claim, so the run's own merge carries this outcome.
    assert (job.crew_api_response, job.crew_api_status) == (response_id, "error")
    response, kept = await _call(client, "GET", f"/v1/responses/{response_id}")
    assert response.status == 200, kept
    assert (kept["status"], kept["error"]["message"]) == ("failed", runs.STOPPED)
    # The cron service's own handler counts a deadline; the run counts nothing.
    assert job.consecutive_failures == 0


@pytest.mark.asyncio
async def test_a_run_cancelled_during_conversation_create_releases_the_claim(
    client, monkeypatch
) -> None:
    _, created = await _create(client)
    state = client.state
    job = state.crons.get_job(created["id"].removeprefix("sch_"))
    conversations = state._crew_api_schedule_runs.conversations
    creating = asyncio.Event()
    conversation_id = None
    to_thread = asyncio.to_thread

    async def held(fn, *args, **kwargs):
        nonlocal conversation_id
        result = await to_thread(fn, *args, **kwargs)
        if fn == conversations.create:
            conversation_id = kwargs["conversation_id"]
            creating.set()
            await asyncio.Future()
        return result

    monkeypatch.setattr(asyncio, "to_thread", held)
    running = asyncio.create_task(runs.fire(state, job))
    try:
        await asyncio.wait_for(creating.wait(), timeout=default_timeout())
        assert conversation_id is not None
        assert conversations.is_busy(conversation_id)
    finally:
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, timeout=default_timeout())
    assert not conversations.is_busy(conversation_id)


@pytest.mark.asyncio
async def test_a_cancelled_run_keeps_its_failed_response_and_is_the_last_run(client) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    response, first = await _call(client, "POST", _item(created["id"], run=True))
    assert response.status == 202, first
    previous = (await _settled(client, created["id"]))["last_run"]
    assert (previous["status"], previous["response"]) == ("ok", first["response"])
    client.turn.started.clear()
    client.turn.release = asyncio.Event()  # never set: only the cancel ends the turn
    response, second = await _call(client, "POST", _item(created["id"], run=True))
    assert response.status == 202, second
    await asyncio.wait_for(client.turn.started.wait(), timeout=default_timeout())
    running = crons._claims[job_id].task
    assert running is not None
    # What Cancel run on the Schedule page does.
    assert await crons.cancel(job_id)
    await asyncio.wait({running}, timeout=default_timeout())
    assert running.done()
    response, kept = await _call(client, "GET", f"/v1/responses/{second['response']}")
    assert response.status == 200, kept
    assert (kept["status"], kept["error"]["message"]) == ("failed", runs.STOPPED)
    last_run = (await _settled(client, created["id"]))["last_run"]
    assert (last_run["status"], last_run["response"]) == ("error", second["response"])
    assert last_run["at"] >= previous["at"]


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["_record", "_note_turn"])
async def test_a_run_cancelled_while_keeping_its_turn_remains_readable(
    client, monkeypatch, step
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    original = getattr(runs, step)

    async def held(*args, **kwargs):
        if step == "_record":
            result = await original(*args, **kwargs)
        entered.set()
        await release.wait()
        return result if step == "_record" else await original(*args, **kwargs)

    monkeypatch.setattr(runs, step, held)
    _, created = await _create(client)
    crons = client.state.crons
    job = crons.get_job(created["id"].removeprefix("sch_"))
    run_store = client.state._crew_api_schedule_runs
    response_id = run_store.expect(job.id)
    crons._runs.claim(job.id, "manual")  # the claim POST .../run takes
    running = asyncio.create_task(runs.fire(client.state, job, crons))
    try:
        await asyncio.wait_for(entered.wait(), timeout=default_timeout())
        running.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, timeout=default_timeout())
        assert response_id not in run_store.store.live
        assert (job.crew_api_response, job.crew_api_status) == (response_id, "error")
        response, kept = await _call(client, "GET", f"/v1/responses/{response_id}")
        assert response.status == 200, kept
        assert (kept["id"], kept["status"]) == (response_id, "completed")
    finally:
        release.set()
        if not running.done():
            running.cancel()
            await asyncio.wait({running}, timeout=default_timeout())
        crons._claims.pop(job.id, None)


@pytest.mark.asyncio
async def test_a_failed_turn_counts_a_failure_and_a_denial_counts_none(client) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    client.turn.raises = RuntimeError("the engine stopped")
    assert await client.state.crons.run_job(job_id)
    job = client.state.crons.get_job(job_id)
    assert (job.last_status, job.consecutive_failures) == ("error", 1)
    client.turn.raises = None
    client.grants.rows[GRANT]["bots"] = []
    assert await client.state.crons.run_job(job_id)
    job = client.state.crons.get_job(job_id)
    assert (job.last_status, job.consecutive_failures) == ("error", 1)


@pytest.mark.asyncio
async def test_a_refused_run_writes_a_denial_row_and_counts_no_failure(client, monkeypatch) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    client.grants.rows[GRANT]["bots"] = []
    assert await client.state.crons.run_job(job_id)
    client.grants.rows[GRANT]["bots"] = [BOT]
    # A pause between the judgement and the turn's registration.
    monkeypatch.setattr(runs, "_still_runs", lambda *_args: False)
    assert await client.state.crons.run_job(job_id)
    job = client.state.crons.get_job(job_id)
    assert (job.last_status, job.consecutive_failures) == ("error", 0)
    assert client.turn.entered == []
    rows = [
        call.kwargs
        for call in client.sel.log_api_access.call_args_list
        if call.kwargs["operation"] == runs.OPERATION
    ]
    assert [row["error"] for row in rows if row["outcome"] == "denied"] == [
        "the app may no longer run this Bot",
        "the app's access changed before the run",
    ]
    assert all(ASK["message"] not in str(row) for row in rows)


@pytest.mark.asyncio
async def test_a_schedule_whose_only_run_was_skipped_has_no_last_run(client) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    client.grants.rows[GRANT]["status"] = la.PAUSED
    assert await client.state.crons.run_job(job_id)
    assert client.state.crons.get_job(job_id).last_run_ts is not None
    response, listed = await _call(client, "GET", schedules.PATH)
    assert response.status == 200, listed
    assert listed["data"][0]["last_run"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("promised", [False, True])
async def test_a_paused_grant_preserves_the_last_completed_run(client, promised) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    assert await client.state.crons.run_job(job_id)
    completed = (await _settled(client, created["id"]))["last_run"]
    assert completed["status"] == "ok"
    assert completed["response"].startswith("resp_")
    assert completed["at"] > 0
    client.grants.rows[GRANT]["status"] = la.PAUSED
    response_id = client.state._crew_api_schedule_runs.expect(job_id) if promised else None
    assert await client.state.crons.run_job(job_id)
    assert len(client.turn.entered) == 1
    assert client.fired[-1] == runs.GRANT_PAUSED_SKIP
    assert (await _settled(client, created["id"]))["last_run"] == completed
    if response_id is not None:
        response, kept = await _call(client, "GET", f"/v1/responses/{response_id}")
        assert response.status == 200, kept
        assert kept["error"]["message"] == runs.GRANT_PAUSED_SKIP


@pytest.mark.asyncio
async def test_an_unexpected_run_failure_does_not_reuse_the_previous_response(
    client, monkeypatch
) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    assert await client.state.crons.run_job(job_id)
    previous = client.state.crons.get_job(job_id).crew_api_response
    assert previous.startswith("resp_")

    async def unreadable(_job):
        raise OSError("grant could not be read")

    monkeypatch.setattr(runs, "_judge", unreadable)
    assert await client.state.crons.run_job(job_id)
    job = client.state.crons.get_job(job_id)
    # This run's own failed Response, never the previous run's.
    assert job.crew_api_response.startswith("resp_") and job.crew_api_response != previous
    assert (await _settled(client, created["id"]))["last_run"] == {
        "at": int(job.crew_api_run_at),
        "status": "error",
        "response": job.crew_api_response,
    }
    assert job.last_error == "grant could not be read"


# ── the cron store keeps the run fields ────────────────────────────────────────


def test_the_store_keeps_a_schedules_conversation_and_last_response() -> None:
    job = CronJob(
        id="ab12cd34",
        name="n",
        message="m",
        schedule=CronSchedule(kind="every", every_secs=60),
        crew_api_conversation="conv_1",
        crew_api_response="resp_1",
        crew_api_run_at=1234.5,
        crew_api_status="ok",
    )
    loaded = _job_from_record(job_record(job))
    assert (loaded.crew_api_conversation, loaded.crew_api_response) == ("conv_1", "resp_1")
    assert (loaded.crew_api_run_at, loaded.crew_api_status) == (1234.5, "ok")
    assert "crew_api_status" in _KNOWN_JOB_KEYS
    assert "crew_api_status" not in job_record(CronJob(id="x", name="n", message="m"))
    plain = job_record(CronJob(id="x", name="n", message="m"))
    assert "crew_api_conversation" not in plain and "crew_api_response" not in plain
    assert "crew_api_run_at" in _KNOWN_JOB_KEYS
    assert "crew_api_run_at" not in plain
    assert _job_from_record(plain).crew_api_run_at == 0.0
    target = CronJob(id="ab12cd34", name="n", message="m")
    apply_run_record(target, job)
    assert target.crew_api_response == "resp_1"
    assert target.crew_api_run_at == 1234.5
    assert target.crew_api_status == "ok"
    assert target.crew_api_conversation == ""


def test_only_a_message_job_of_this_api_is_a_schedule() -> None:
    def job(**kw: Any) -> CronJob:
        return CronJob(id="x", name="n", message="m", **kw)

    assert runs.is_schedule_job(job(created_by="crew-api:owner"))
    assert runs.is_schedule_job(job(created_by="crew-api:grt_1"))
    assert not runs.is_schedule_job(job(created_by="crew-api:"))
    assert not runs.is_schedule_job(job(created_by="app:notely"))
    assert not runs.is_schedule_job(job(created_by="crew-api:owner", script="x.py:f"))
    assert not runs.is_schedule_job(job(created_by="crew-api:owner", command="ls"))
    assert runs.grant_of_tag(runs.owner_tag(None)) is None
    assert runs.grant_of_tag(runs.owner_tag("grt_1")) == "grt_1"


@pytest.mark.parametrize("value", [None, True, "bad", float("nan"), float("inf"), 10**400])
def test_the_store_guards_a_schedules_outcome_time(value) -> None:
    record = job_record(CronJob(id="x", name="n", message="m"))
    record["crew_api_run_at"] = value
    assert _job_from_record(record).crew_api_run_at == 0.0

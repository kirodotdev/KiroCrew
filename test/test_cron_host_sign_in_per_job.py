"""A job's own ``wait_for_host_sign_in``: who sets it, where it is kept, where it shows.

The agent that creates a job sets it false through ``cron_add`` / ``cron_update``
when the job calls no tool that needs the host's own sign-in; a person can change
it on the Schedule page. Omitted, and on every existing job, it is true: the run
waits as before. Only an edition with a host sign-in offers it. How a waiting job
is held is ``test_cron_host_sign_in_hold.py``'s.
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Iterator

import pytest
from cron_gateway_integration_helpers import _make_llm_job

from kiro_crew import mcp_cron_tool_list, preflight
from kiro_crew.config import KiroCrewConfig
from kiro_crew.cron_service import fields as cron_fields
from kiro_crew.cron_service.store import _job_from_record, job_record
from kiro_crew.mcp_cron_list_render import _render_cron_list_compact
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.context import reset_context, set_context
from kiro_crew.platform.defaults import DefaultIdentityProvider
from kiro_crew.platform.interfaces import CredentialFreshness

#: How long a test waits for a probe or caller thread it released to finish.
#: Under the suite's per-test timeout, so a stalled handoff fails as an
#: assertion naming the thread instead of hanging until the worker is killed.
_HANDOFF_TIMEOUT_SECS = 30.0


class _HostSignIn(DefaultIdentityProvider):
    def __init__(self, expired: bool = False) -> None:
        self.expired = expired
        self.calls = 0

    def credential_freshness(self) -> CredentialFreshness | None:
        self.calls += 1
        return CredentialFreshness(expired=self.expired, remedy="Sign in again.")


@pytest.fixture
def edition() -> Iterator:
    """Install *identity* as the edition's."""

    def _install(identity: object) -> None:
        base = build_default_context(KiroCrewConfig())
        set_context(dataclasses.replace(base, identity=identity))

    yield _install
    reset_context()


def _tool(name: str) -> dict:
    return next(t for t in mcp_cron_tool_list._list_tools() if t["name"] == name)


# ── Where it is offered ──


@pytest.mark.parametrize("tool", ["cron_add", "cron_update"])
def test_the_public_edition_never_offers_it(edition, tool) -> None:
    edition(DefaultIdentityProvider())
    assert preflight.has_host_sign_in() is False
    assert "wait_for_host_sign_in" not in _tool(tool)["inputSchema"]["properties"]


@pytest.mark.parametrize("tool", ["cron_add", "cron_update"])
def test_an_edition_with_a_host_sign_in_offers_it_to_the_agent(edition, tool) -> None:
    edition(_HostSignIn())
    prop = _tool(tool)["inputSchema"]["properties"]["wait_for_host_sign_in"]
    assert prop["type"] == "boolean"
    # The agent is told when to set it false.
    assert "calls no tool that needs" in prop["description"]


def test_cron_list_names_a_job_set_not_to_wait() -> None:
    off = _make_llm_job(id="off", name="digest", wait_for_host_sign_in=False)
    on = _make_llm_job(id="on", name="build-watch")
    text = _render_cron_list_compact([off, on])
    block_off, block_on = text.split("• ")[1:3]
    assert "wait_for_host_sign_in=false" in block_off
    assert "wait_for_host_sign_in" not in block_on


def test_a_script_job_set_not_to_wait_keeps_its_result_preview() -> None:
    job = dataclasses.replace(
        _make_llm_job(id="s", name="count", wait_for_host_sign_in=False),
        script="~/count.py:run",
        last_status="ok",
        last_result="42 rows",
    )
    text = _render_cron_list_compact([job])
    assert "result=42 rows" in text
    assert "wait_for_host_sign_in=false" in text


@pytest.mark.parametrize(
    ("given", "stored"), [({"wait_for_host_sign_in": False}, False), ({}, True)]
)
def test_cron_add_passes_the_agent_choice(named_cron_caller, given, stored) -> None:
    from unittest.mock import patch

    from kiro_crew.mcp_cron import _call_tool_locally

    with patch("kiro_crew.mcp_cron.CronService") as svc_cls:
        svc_cls.return_value.add_job.return_value = _make_llm_job(id="abc")
        _call_tool_locally("cron_add", {"name": "news", "message": "m", "every": 3600, **given})
        assert svc_cls.return_value.add_job.call_args.kwargs["wait_for_host_sign_in"] is stored


@pytest.mark.parametrize("value", [False, True])
def test_cron_update_flips_it(named_cron_caller, value) -> None:
    from unittest.mock import patch

    from kiro_crew.mcp_cron import _call_tool_locally

    with patch("kiro_crew.mcp_cron.CronService") as svc_cls:
        svc = svc_cls.return_value
        # The ownership gate reads the stored row's owner.
        svc.get_job.return_value = _make_llm_job(id="abc", session_key=named_cron_caller)
        svc.update_job.return_value = _make_llm_job(
            id="abc", session_key=named_cron_caller, wait_for_host_sign_in=value
        )
        out = _call_tool_locally("cron_update", {"job_id": "abc", "wait_for_host_sign_in": value})
        update = svc.update_job.call_args
        assert update is not None, out
        assert update.kwargs["wait_for_host_sign_in"] is value


def test_the_tool_schema_refuses_a_non_boolean() -> None:
    from kiro_crew.validation import CRON_ADD_SCHEMA, ValidationError, validate_tool_args

    with pytest.raises(ValidationError):
        validate_tool_args(
            CRON_ADD_SCHEMA,
            {"name": "n", "message": "m", "every": 60, "wait_for_host_sign_in": "no"},
        )


# ── Where it is kept ──


def test_a_new_or_existing_job_waits() -> None:
    assert _make_llm_job().wait_for_host_sign_in is True
    record = job_record(_make_llm_job())
    # A waiting job saves to the bytes a build before the field wrote.
    assert "wait_for_host_sign_in" not in record
    assert _job_from_record(record).wait_for_host_sign_in is True


@pytest.mark.parametrize("value", [False, True])
def test_the_store_keeps_the_job_choice(value) -> None:
    back = _job_from_record(job_record(_make_llm_job(wait_for_host_sign_in=value)))
    assert back.wait_for_host_sign_in is value


@pytest.mark.parametrize(("value", "kept"), [(False, False), (True, True), (None, True)])
def test_an_update_sets_it_and_only_false_turns_the_wait_off(value, kept) -> None:
    job = _make_llm_job(wait_for_host_sign_in=not kept)
    cron_fields.apply_job_update(job, {"wait_for_host_sign_in": value}, None)
    assert job.wait_for_host_sign_in is kept


def test_an_update_that_does_not_name_it_leaves_it_alone() -> None:
    job = _make_llm_job(wait_for_host_sign_in=False)
    cron_fields.apply_job_update(job, {"name": "renamed"}, None)
    assert job.wait_for_host_sign_in is False


def test_a_job_built_without_it_waits_and_one_built_with_false_does_not() -> None:
    def _build(**kw):
        return cron_fields.build_job(name="j", message="m", every_secs=3600, **kw)

    assert _build().wait_for_host_sign_in is True
    assert _build(wait_for_host_sign_in=False).wait_for_host_sign_in is False


def _routes(svc):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from aiohttp import web

    from kiro_crew.dashboard.handlers import cron as h

    @web.middleware
    async def identity(request, handler):
        request["user"] = "local-app"
        request["app"] = ""
        return await handler(request)

    app = web.Application(middlewares=[identity])
    app["state"] = SimpleNamespace(
        crons=svc, owner_id="", push_refresh=MagicMock(), has_slot=MagicMock(return_value=False)
    )
    app.router.add_get("/api/crons", h.api_crons)
    app.router.add_post("/api/crons", h.api_crons_create)
    app.router.add_patch("/api/crons/{job_id}", h.api_cron_update)
    return app


@pytest.mark.asyncio
async def test_the_dashboard_refuses_a_non_boolean_on_create_and_update(tmp_path) -> None:
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.cron import CronService

    svc = CronService(base_dir=tmp_path)
    async with TestClient(TestServer(_routes(svc))) as client:
        base = {"name": "digest", "message": "Say hello.", "every": 3600}
        bad = await client.post("/api/crons", json={**base, "wait_for_host_sign_in": "false"})
        assert bad.status == 400
        assert (await bad.json())["code"] == "invalid_wait_for_host_sign_in"
        assert svc.list_jobs() == []
        ok = await client.post("/api/crons", json=base)
        assert ok.status == 200, await ok.text()
        job_id = svc.list_jobs()[0].id
        bad = await client.patch(f"/api/crons/{job_id}", json={"wait_for_host_sign_in": 0})
        assert bad.status == 400
        assert (await bad.json())["code"] == "invalid_wait_for_host_sign_in"
        assert svc.list_jobs()[0].wait_for_host_sign_in is True


@pytest.mark.asyncio
async def test_a_wait_only_patch_makes_card_undo_stale(tmp_path) -> None:
    from types import SimpleNamespace

    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.cron import CronService
    from kiro_crew.dashboard.change_cards_readers import cron_job_revision

    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    legacy = SimpleNamespace(**{k: v for k, v in vars(job).items() if k != "wait_for_host_sign_in"})
    revision = cron_job_revision(legacy)
    assert cron_job_revision(job) == revision
    async with TestClient(TestServer(_routes(svc))) as client:
        response = await client.patch(f"/api/crons/{job.id}", json={"wait_for_host_sign_in": False})
        assert response.status == 200, await response.text()
    assert cron_job_revision(svc.get_job(job.id)) != revision
    assert (
        await svc.remove_job_if_async(
            job.id,
            expected_revision=revision,
            revision_of=cron_job_revision,
            actor="dashboard",
            source="card_undo",
        )
        == "changed"
    )
    assert svc.get_job(job.id).wait_for_host_sign_in is False


@pytest.mark.asyncio
@pytest.mark.parametrize("held", [False, True], ids=["gate-timeout", "host-sign-in"])
async def test_only_a_host_sign_in_hold_is_labelled_and_persisted(edition, tmp_path, held) -> None:
    from unittest.mock import AsyncMock, patch

    from aiohttp.test_utils import TestClient, TestServer
    from cron_gateway_integration_helpers import _make_gw_for_llm
    from test_cron_host_sign_in_hold import _EXPIRED, _gateway_callback, _Identity

    from kiro_crew.cron import CronService
    from kiro_crew.executors import CronQueueTimeout
    from kiro_crew.testing.wait import await_until

    edition(_Identity(_EXPIRED))
    gw = _make_gw_for_llm()
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    async with _gateway_callback(gw) as (on_job, stream, _):
        svc._on_job = on_job
        if held:
            assert await await_until(asyncio.ensure_future(svc.run_job(job.id)), what="held run")
        else:
            with patch(
                "kiro_crew.slack.gateway.run_in_cron_gate_pool",
                AsyncMock(side_effect=CronQueueTimeout(1.0)),
            ):
                assert await await_until(
                    asyncio.ensure_future(svc.run_job(job.id)), what="starved run"
                )
        stream.assert_not_awaited()

    kind = "host_sign_in_held" if held else "never_started"
    reloaded = CronService(base_dir=tmp_path)
    stored = reloaded.get_job(job.id)
    assert stored.last_error_kind == kind
    assert stored.consecutive_failures == 0
    rows, total = await svc._history.get_job_history(job.id)
    assert total == 1
    assert rows[0]["last_error_kind"] == kind
    # An old chat's Continue cannot complete a later run that never started.
    assert not await reloaded.record_continued_run_async(job.id, "old reply", 4102444800.0)
    async with TestClient(TestServer(_routes(reloaded))) as client:
        response = await client.get("/api/crons")
        assert response.status == 200, await response.text()
        row = (await response.json())["jobs"][0]
        assert row["host_sign_in_held"] is held
        assert row["host_sign_in_waiting"] is held

    # A later successful run clears the stored hold, including after a restart.
    assert await await_until(asyncio.ensure_future(reloaded.run_job(job.id)), what="successful run")
    assert CronService(base_dir=tmp_path).get_job(job.id).last_error_kind == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("waits", [True, False], ids=["waits", "wait-turned-off"])
async def test_a_held_run_stays_held_after_the_wait_is_turned_off(edition, tmp_path, waits) -> None:
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.cron import CronService

    edition(_HostSignIn(expired=True))
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    stored = svc.get_job(job.id)
    stored.last_status = "error"
    stored.last_error_kind = "host_sign_in_held"
    stored.wait_for_host_sign_in = waits
    async with TestClient(TestServer(_routes(svc))) as client:
        response = await client.get("/api/crons")
        assert response.status == 200, await response.text()
        row = (await response.json())["jobs"][0]
    assert row["host_sign_in_held"] is True
    assert row["host_sign_in_waiting"] is waits
    assert row["wait_for_host_sign_in"] is waits


@pytest.mark.asyncio
@pytest.mark.parametrize("notice", [True, False], ids=["notice-on", "notice-off"])
async def test_with_the_sign_in_notice_off_a_held_run_shows_as_an_error(
    edition, tmp_path, notice
) -> None:
    from types import SimpleNamespace

    from _hot_reload_helpers import prime_live_sections
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.cron import CronService

    prime_live_sections(SimpleNamespace(cron=SimpleNamespace(sign_in_notice=notice)), "cron")
    edition(_HostSignIn(expired=True))
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    stored = svc.get_job(job.id)
    stored.last_status = "error"
    stored.last_error_kind = "host_sign_in_held"
    stored.wait_for_host_sign_in = False
    async with TestClient(TestServer(_routes(svc))) as client:
        response = await client.get("/api/crons")
        assert response.status == 200, await response.text()
        row = (await response.json())["jobs"][0]
    assert row["host_sign_in_held"] is notice
    assert row["host_sign_in_waiting"] is False
    assert row["last_status"] == "error"
    assert row["wait_for_host_sign_in"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("now", "waiting"),
    [("fresh", False), ("expired", True), ("no-answer", True)],
)
async def test_a_held_run_stops_waiting_once_the_sign_in_reads_fresh(
    edition, tmp_path, monkeypatch, now, waiting
) -> None:
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.cron import CronService

    identity = _HostSignIn(expired=now != "fresh")
    edition(identity)
    asked: list[None] = []
    if now == "no-answer":

        def _no_answer() -> None:
            asked.append(None)
            return None

        monkeypatch.setattr(preflight, "host_sign_in_expired_now", _no_answer)
    svc = CronService(base_dir=tmp_path)
    for name in ("digest", "report"):
        stored = svc.get_job(svc.add_job(name=name, message="m", every_secs=3600).id)
        stored.last_status = "error"
        stored.last_error_kind = "host_sign_in_held"
    async with TestClient(TestServer(_routes(svc))) as client:
        response = await client.get("/api/crons")
        assert response.status == 200, await response.text()
        rows = (await response.json())["jobs"]
    # The held run stays held (never a failure) after the sign-in is back;
    # only the wait ends.
    assert [r["host_sign_in_held"] for r in rows] == [True, True]
    assert [r["host_sign_in_waiting"] for r in rows] == [waiting, waiting]
    # One freshness read for the whole board, besides has_host_sign_in's own.
    if now == "no-answer":
        assert (identity.calls, len(asked)) == (1, 1)
    else:
        assert identity.calls == 2


@pytest.mark.asyncio
async def test_a_board_with_no_held_run_reads_freshness_only_once(edition, tmp_path) -> None:
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.cron import CronService

    identity = _HostSignIn(expired=True)
    edition(identity)
    svc = CronService(base_dir=tmp_path)
    svc.add_job(name="digest", message="m", every_secs=3600)
    async with TestClient(TestServer(_routes(svc))) as client:
        response = await client.get("/api/crons")
        assert response.status == 200, await response.text()
        row = (await response.json())["jobs"][0]
        assert (row["host_sign_in_held"], row["host_sign_in_waiting"]) == (False, False)
    assert identity.calls == 1


@pytest.mark.asyncio
async def test_a_held_job_that_never_fires_reads_never_runs_not_waiting(edition, tmp_path) -> None:
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.cron import CronService

    edition(_HostSignIn(expired=True))
    svc = CronService(base_dir=tmp_path)
    stored = svc.get_job(svc.add_job(name="digest", message="m", cron_expr="0 0 31 2 *").id)
    stored.last_status = "error"
    stored.last_error_kind = "host_sign_in_held"
    async with TestClient(TestServer(_routes(svc))) as client:
        response = await client.get("/api/crons")
        assert response.status == 200, await response.text()
        row = (await response.json())["jobs"][0]
    # Signing in again or turning the wait off cannot make it run: Never runs wins.
    assert (row["never_runs"], row["host_sign_in_held"], row["host_sign_in_waiting"]) == (
        True,
        True,
        False,
    )


@pytest.mark.asyncio
async def test_a_board_does_not_wait_again_for_a_probe_still_running(
    edition, tmp_path, monkeypatch
) -> None:
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.cron import CronService

    edition(_HostSignIn(expired=True))
    # has_host_sign_in already waited its bound and fell back to an earlier True;
    # the probe it joined is still running.
    monkeypatch.setattr(preflight, "has_host_sign_in", lambda: True)
    monkeypatch.setattr(preflight, "host_sign_in_probe_pending", lambda: True)
    asked: list[None] = []

    def _expiry_read() -> bool:
        asked.append(None)
        return True

    monkeypatch.setattr(preflight, "host_sign_in_expired_now", _expiry_read)
    svc = CronService(base_dir=tmp_path)
    stored = svc.get_job(svc.add_job(name="digest", message="m", every_secs=3600).id)
    stored.last_status = "error"
    stored.last_error_kind = "host_sign_in_held"
    async with TestClient(TestServer(_routes(svc))) as client:
        response = await client.get("/api/crons")
        assert response.status == 200, await response.text()
        row = (await response.json())["jobs"][0]
    assert asked == []
    assert row["host_sign_in_waiting"] is True


def test_the_expiry_read_gives_no_answer_when_the_probe_does_not(edition, monkeypatch) -> None:
    identity = _Stuck()
    monkeypatch.setattr(preflight, "_CREDENTIAL_FRESHNESS_TIMEOUT_SECS", 0)
    edition(identity)
    try:
        assert preflight.host_sign_in_expired_now() is None
    finally:
        _finish(identity)
    from kiro_crew.testing.wait import default_timeout

    # A probe that answers with no reading gives no answer either.
    monkeypatch.setattr(preflight, "_CREDENTIAL_FRESHNESS_TIMEOUT_SECS", default_timeout())
    edition(DefaultIdentityProvider())
    assert preflight.host_sign_in_expired_now() is None


@pytest.mark.asyncio
async def test_a_reminder_row_carries_neither_field(edition, tmp_path) -> None:
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.cron import CronService

    edition(_HostSignIn())
    svc = CronService(base_dir=tmp_path)
    svc.add_job(name="remind", message="stand up", every_secs=3600, notify_only=True)
    svc.add_job(name="digest", message="m", every_secs=3600)
    async with TestClient(TestServer(_routes(svc))) as client:
        response = await client.get("/api/crons")
        assert response.status == 200, await response.text()
        rows = {r["name"]: r for r in (await response.json())["jobs"]}
    assert "wait_for_host_sign_in" not in rows["remind"]
    assert "host_sign_in_held" not in rows["remind"]
    assert "host_sign_in_waiting" not in rows["remind"]
    assert rows["digest"]["wait_for_host_sign_in"] is True


class _Stuck(DefaultIdentityProvider):
    """A probe that answers only once ``release`` is set, counting its calls."""

    def __init__(self) -> None:
        import threading

        self.release = threading.Event()
        self.calls = 0
        self.released: bool | None = None

    def credential_freshness(self) -> CredentialFreshness | None:
        self.calls += 1
        self.released = self.release.wait(_HANDOFF_TIMEOUT_SECS)
        return CredentialFreshness(expired=False, remedy="Sign in again.")


def _finish(identity: _Stuck) -> None:
    identity.release.set()
    running = preflight._host_sign_in_probe
    if running is not None:
        running[0].join(_HANDOFF_TIMEOUT_SECS)
        assert not running[0].is_alive(), "the released probe did not finish"
        assert identity.released is not False, "the probe was never released"


def test_a_probe_that_never_answers_offers_nothing(edition, monkeypatch) -> None:
    identity = _Stuck()
    # No wait at all: the probe is still running when the bound is up.
    monkeypatch.setattr(preflight, "_CREDENTIAL_FRESHNESS_TIMEOUT_SECS", 0)
    edition(identity)
    try:
        assert preflight.has_host_sign_in() is False
        assert "wait_for_host_sign_in" not in _tool("cron_add")["inputSchema"]["properties"]
    finally:
        _finish(identity)
    # The listing's call joined the probe still running: one probe in all.
    assert identity.calls == 1


def test_a_call_made_while_a_probe_runs_gets_that_probe_answer(edition, monkeypatch) -> None:
    import threading

    from kiro_crew.testing.wait import default_timeout

    identity = _Stuck()
    monkeypatch.setattr(preflight, "_CREDENTIAL_FRESHNESS_TIMEOUT_SECS", 0)
    edition(identity)
    try:
        assert preflight.has_host_sign_in() is False  # nothing known yet
        worker, outcome = preflight._host_sign_in_probe
        joined = threading.Event()

        class _Seen:
            """The running probe, telling the test when the second caller waits on it."""

            def is_alive(self) -> bool:
                return worker.is_alive()

            def join(self, timeout=None) -> None:
                joined.set()
                worker.join(timeout)

        monkeypatch.setattr(preflight, "_host_sign_in_probe", (_Seen(), outcome))
        monkeypatch.setattr(preflight, "_CREDENTIAL_FRESHNESS_TIMEOUT_SECS", default_timeout())
        answers: list[bool] = []
        second = threading.Thread(target=lambda: answers.append(preflight.has_host_sign_in()))
        second.start()
        assert joined.wait(default_timeout())
        identity.release.set()
        second.join(_HANDOFF_TIMEOUT_SECS)
        assert not second.is_alive(), "the second caller did not finish"
    finally:
        _finish(identity)
    assert answers == [True]
    assert identity.calls == 1


def test_a_call_whose_wait_runs_out_gets_the_last_answer(edition, monkeypatch) -> None:
    edition(_HostSignIn())
    assert preflight.has_host_sign_in() is True
    identity = _Stuck()
    monkeypatch.setattr(preflight, "_CREDENTIAL_FRESHNESS_TIMEOUT_SECS", 0)
    edition(identity)
    try:
        assert preflight.has_host_sign_in() is True
        assert preflight.has_host_sign_in() is True
    finally:
        _finish(identity)
    assert identity.calls == 1
    # Once it has ended, the next call probes again: this probe's answer, not the last.
    from kiro_crew.testing.wait import default_timeout

    monkeypatch.setattr(preflight, "_CREDENTIAL_FRESHNESS_TIMEOUT_SECS", default_timeout())
    edition(DefaultIdentityProvider())
    assert preflight.has_host_sign_in() is False


def test_a_failed_probe_still_fails_closed(edition) -> None:
    from kiro_crew.platform.context import PlatformCompositionError

    class _Broken(DefaultIdentityProvider):
        def credential_freshness(self) -> CredentialFreshness | None:
            raise PlatformCompositionError("not composed")

    edition(_Broken())
    with pytest.raises(PlatformCompositionError):
        preflight.has_host_sign_in()


def test_validating_a_cron_tool_name_never_runs_the_probe(edition, monkeypatch) -> None:
    from kiro_crew import mcp_cron
    from kiro_crew.mcp_discovery_managed import _managed_tools_in_process

    edition(_HostSignIn())
    full = [t["name"] for t in mcp_cron._list_tools()]

    def _refuse() -> bool:
        raise AssertionError("the host sign-in probe ran")

    monkeypatch.setattr(preflight, "has_host_sign_in", _refuse)
    assert mcp_cron._list_tool_names() == full
    assert _managed_tools_in_process("kirocrew-cron") == full


# The per-test reset (``_forget_host_sign_in_probe`` in
# ``test/conftest_resets_host_sign_in_probe.py``) must clear the probe and its last
# answer between tests. Both run in one xdist group, so they share a worker and its
# process-wide values.
@pytest.mark.xdist_group("host_sign_in_probe_reset")
@pytest.mark.parametrize("turn", ["first", "second"])
def test_a_later_test_starts_with_no_probe_and_no_answer(edition, turn) -> None:
    assert preflight._host_sign_in_probe is None, f"the {turn} test found a probe"
    assert preflight._host_sign_in_last is None, f"the {turn} test found an answer"
    edition(_HostSignIn())
    assert preflight.has_host_sign_in() is True
    assert preflight._host_sign_in_last is not None


def test_a_probe_whose_slot_was_cleared_does_not_publish(edition, monkeypatch) -> None:
    identity = _Stuck()
    monkeypatch.setattr(preflight, "_CREDENTIAL_FRESHNESS_TIMEOUT_SECS", 0)
    edition(identity)
    assert preflight.has_host_sign_in() is False
    worker, _ = preflight._host_sign_in_probe
    # What the per-test reset does while an earlier test's probe still runs.
    preflight._host_sign_in_probe = None
    identity.release.set()
    worker.join(_HANDOFF_TIMEOUT_SECS)
    assert not worker.is_alive(), "the released probe did not finish"
    assert preflight._host_sign_in_last is None

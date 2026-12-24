"""The Dashboard tab's Refresh press: runs the page's scripts, one press per 30 s."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew.dashboard import page_refresh
from kiro_crew.dashboard.handlers import member_dashboard_refresh as route
from kiro_crew.testing.clock import ManualClock

#: The real reader, before ``_wire`` stubs it.
_REAL_SOURCES = route._sources


@pytest.fixture(autouse=True)
def _recording_on(_floor_monkeypatch):
    """The suite runs with the crew log off; these tests are about a page that can
    record, and the ones about a switch that is off set it themselves."""
    _floor_monkeypatch.setattr(page_refresh, "recording_off", lambda: "")

    async def _not_paused(_slug: str) -> bool:
        return False

    _floor_monkeypatch.setattr(page_refresh, "bot_paused", _not_paused)


def _wire(monkeypatch) -> list[tuple]:
    ran: list[tuple] = []

    async def resolve(_request: Any) -> tuple[str, str]:
        return "ada-bot", "ada"

    async def owner_ok(_request: Any, _op: str) -> None:
        return None

    async def run(crons: Any, slug: str, member: str) -> int:
        ran.append((crons, slug, member))
        return 1

    monkeypatch.setattr(route, "_resolve", resolve)
    monkeypatch.setattr(route, "require_owner_dashboard_request", owner_ok)

    async def not_teammate(*_a: Any) -> bool:
        return False

    monkeypatch.setattr(route, "_teammate_reader", not_teammate)
    monkeypatch.setattr(route, "_refuse_agent_caller", lambda *_a: None)
    monkeypatch.setattr(page_refresh, "run_page_refresh", run)
    monkeypatch.setattr(
        route, "_sources", lambda _slug, _member, _types=None: [{"type": "ci", "at": None}]
    )

    async def no_jobs(_request: Any, _slug: str) -> dict[str, str]:
        return {}

    monkeypatch.setattr(route, "_job_types", no_jobs)
    return ran


def _press(app: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    request = make_mocked_request(
        "POST", "/api/members/ada-bot/dashboard/refresh?member=ada", app=app
    )
    response = asyncio.run(route.api_member_dashboard_refresh(request))
    return response.status, json.loads(response.body)


def test_a_press_runs_the_scripts_and_a_second_press_inside_30s_is_refused(monkeypatch) -> None:
    ran = _wire(monkeypatch)
    clock = ManualClock(monotonic_start=1000.0)
    clock.install(monkeypatch, route)
    state = SimpleNamespace(crons=object())
    app = {"state": state}
    status, body = _press(app)
    assert status == 200 and body["started"] == 1 and body["wait_s"] == 30
    assert ran == [(state.crons, "ada-bot", "ada")]
    clock.advance(5)
    for _ in range(5):  # a burst of presses starts nothing more
        status, body = _press(app)
        assert status == 429 and body["code"] == "refresh_too_soon" and body["wait_s"] == 25
    assert len(ran) == 1
    clock.advance(25)
    status, _body = _press(app)
    assert status == 200 and len(ran) == 2


def test_a_script_that_never_landed_a_record_reads_as_failed(monkeypatch) -> None:
    from kiro_crew.crew_log import projection

    package = {
        "model": {
            "types": {
                "ci_state": {"label": "CI", "source": {"fold": "custom", "path": "latest.ci.data"}},
            }
        },
        "refresh": [{"type": "ci", "every_min": 10}, {"type": "boom", "every_min": 10}],
    }
    monkeypatch.setattr(page_refresh, "applied_package", lambda _slug: (2, package))
    monkeypatch.setattr(route, "_dashboard_slot", lambda _member, _slug: "s1")
    value = {
        "latest": {"ci": {"data": {}, "at": "2026-12-17T18:00:00+00:00", "writer": "cron:j1"}},
        "failures": [
            {"writer": "cron:j2", "at": "2026-12-17T18:01:00+00:00", "error": "upstream 503"}
        ],
    }
    monkeypatch.setattr(
        projection, "read_slot_projection", lambda *_a, **_k: SimpleNamespace(value=value)
    )
    rows = {
        r["type"]: r
        for r in route._sources("ada-bot", "ada", {"j1": "ci", "j2": "boom", "off:boom": "boom"})
    }
    assert rows["ci"]["at"] and rows["ci"]["failed_at"] is None
    # A source is named by the label of the field that shows it, else by its type.
    assert rows["ci"]["label"] == "CI" and rows["boom"]["label"] == "boom"
    # An off job (new or changed, waiting for the owner) is said so.
    assert rows["boom"]["off"] is True and rows["ci"]["off"] is False
    # Each source names its job, for the owner's link to it in Schedule.
    assert rows["ci"]["job"] == "j1" and rows["boom"]["job"] == "j2"
    assert rows["boom"]["failed_at"] == "2026-12-17T18:01:00+00:00"
    assert rows["boom"]["last_error"] == "upstream 503"


def test_another_writers_record_does_not_hide_the_jobs_failure(monkeypatch) -> None:
    from kiro_crew.crew_log import projection

    package = {"model": {"types": {}}, "refresh": [{"type": "ci", "every_min": 10}]}
    monkeypatch.setattr(page_refresh, "applied_package", lambda _slug: (2, package))
    monkeypatch.setattr(route, "_dashboard_slot", lambda _member, _slug: "s1")
    value = {
        # A user's own cron wrote ``ci`` after the page's job failed.
        "latest": {"ci": {"data": {}, "at": "2026-12-17T18:05:00+00:00", "writer": "cron:mine"}},
        "failures": [
            {"writer": "cron:j1", "at": "2026-12-17T18:01:00+00:00", "error": "upstream 503"}
        ],
    }
    monkeypatch.setattr(
        projection, "read_slot_projection", lambda *_a, **_k: SimpleNamespace(value=value)
    )
    (row,) = route._sources("ada-bot", "ada", {"j1": "ci"})
    assert row["at"] == "2026-12-17T18:05:00+00:00"
    assert row["failed_at"] == "2026-12-17T18:01:00+00:00" and row["last_error"] == "upstream 503"


def test_the_records_are_read_from_the_slot_the_page_reads(monkeypatch) -> None:
    """A malformed DM binding does not hide the records the page itself shows."""
    from kiro_crew import members as members_mod
    from kiro_crew.crew_log import projection
    from kiro_crew.dashboard.handlers import member_dashboard

    package = {"model": {"types": {}}, "refresh": [{"type": "ci", "every_min": 10}]}
    monkeypatch.setattr(page_refresh, "applied_package", lambda _slug: (2, package))
    monkeypatch.setattr(members_mod, "read_dm_binding", lambda _slug: None)
    monkeypatch.setattr(member_dashboard, "_member_thread_slot", lambda *_a: ("page-slot", None))
    read: list[str] = []
    value = {"latest": {"ci": {"data": {}, "at": "2026-12-17T18:05:00+00:00", "writer": "cron:j1"}}}

    def _read(slot, *_a, **_k):
        read.append(slot)
        return SimpleNamespace(value=value)

    monkeypatch.setattr(projection, "read_slot_projection", _read)
    (row,) = route._sources("ada-bot", "ada", {"j1": "ci"})
    assert read == ["page-slot"]
    assert row["at"] == "2026-12-17T18:05:00+00:00"


def test_a_press_that_starts_nothing_says_so_and_keeps_the_window(monkeypatch) -> None:
    _wire(monkeypatch)

    async def none_started(*_a: Any) -> int:
        return 0

    monkeypatch.setattr(page_refresh, "run_page_refresh", none_started)
    app = {"state": SimpleNamespace(crons=object())}
    status, body = _press(app)
    assert status == 409 and body["code"] == "refresh_not_started"
    status, body = _press(app)  # not rate-limited: the first press was not spent
    assert status == 409 and body["code"] == "refresh_not_started"


def test_the_state_read_is_the_owners_or_a_teammates(monkeypatch) -> None:
    from aiohttp import web

    _wire(monkeypatch)

    async def refuse(_request: Any, _op: str) -> web.Response:
        return web.json_response({"code": "owner_only"}, status=403)

    monkeypatch.setattr(route, "require_owner_dashboard_request", refuse)
    request = make_mocked_request(
        "GET", "/api/members/ada-bot/dashboard/refresh?member=ada", app={"state": SimpleNamespace()}
    )
    response = asyncio.run(route.api_member_dashboard_refresh_read(request))
    assert response.status == 403

    async def teammate(*_a: Any) -> bool:
        return True

    monkeypatch.setattr(route, "_teammate_reader", teammate)
    response = asyncio.run(route.api_member_dashboard_refresh_read(request))
    assert response.status == 200


def test_another_sources_job_failure_is_not_this_sources(monkeypatch) -> None:
    from kiro_crew.crew_log import projection

    package = {
        "model": {"types": {}},
        "refresh": [{"type": "ci", "every_min": 10}, {"type": "tickets", "every_min": 10}],
    }
    monkeypatch.setattr(page_refresh, "applied_package", lambda _slug: (2, package))
    monkeypatch.setattr(route, "_dashboard_slot", lambda _member, _slug: "s1")
    # The ci job wrote a tickets record, then failed: the fold marks that row failed.
    row = {"data": {}, "at": "2026-12-17T18:00:00+00:00", "writer": "cron:j1"}
    value = {"latest": {"tickets": {**row, "failed_at": "2026-12-17T18:01:00+00:00"}}}
    monkeypatch.setattr(
        projection, "read_slot_projection", lambda *_a, **_k: SimpleNamespace(value=value)
    )
    rows = {r["type"]: r for r in route._sources("ada-bot", "ada", {"j1": "ci", "j2": "tickets"})}
    assert rows["tickets"]["at"] and rows["tickets"]["failed_at"] is None


def test_the_refresh_bar_masks_with_the_platform_redactor(monkeypatch) -> None:
    """A label the page masks by the active platform's patterns is masked in the bar."""
    from kiro_crew.dashboard.handlers import member_dashboard_refresh
    from kiro_crew.platform import context

    monkeypatch.setattr(context, "redact_via_context", lambda text: text.replace("hush", "[X]"))
    assert member_dashboard_refresh._scrub("CI hush") == "CI [X]"


def test_an_unreadable_page_reads_as_unreadable_never_as_no_scripts(monkeypatch) -> None:
    """The bar shows its read-failed notice: a page that cannot be read is not a page
    with no refresh scripts, which would hide the bar."""
    _wire(monkeypatch)

    def unreadable(_slug: str) -> Any:
        raise page_refresh.PageUnreadable("pin does not hash to its digest")

    monkeypatch.setattr(page_refresh, "applied_package", unreadable)
    monkeypatch.setattr(route, "_sources", _REAL_SOURCES)
    request = make_mocked_request(
        "GET", "/api/members/ada-bot/dashboard/refresh?member=ada", app={}
    )
    response = asyncio.run(route.api_member_dashboard_refresh_read(request))
    assert response.status == 503
    assert json.loads(response.body)["code"] == "refresh_state_unreadable"


def test_a_job_listing_that_fails_is_not_read_as_no_jobs(monkeypatch) -> None:
    """Read as empty, every job that is off would look on."""

    async def fails(_crons: Any, _slug: str) -> list[Any]:
        raise OSError("cron store busy")

    monkeypatch.setattr(page_refresh, "refresh_jobs", fails)
    request = make_mocked_request("GET", "/", app={"state": SimpleNamespace(crons=object())})
    with pytest.raises(route.RefreshStateUnreadable):
        asyncio.run(route._job_types(request, "ada-bot"))


def test_an_unreadable_cron_store_listed_as_empty_reads_as_unreadable(monkeypatch) -> None:
    """The store lists as empty and sets its unreadable latch: that empty list is not
    "no jobs", or a job that is off would look runnable."""

    class _UnreadableStore:
        def raise_if_store_unreadable(self) -> None:
            raise OSError("the cron store could not be read")

    async def empty(_crons: Any, _slug: str) -> list[Any]:
        return []

    monkeypatch.setattr(page_refresh, "refresh_jobs", empty)
    request = make_mocked_request(
        "GET", "/", app={"state": SimpleNamespace(crons=_UnreadableStore())}
    )
    with pytest.raises(route.RefreshStateUnreadable):
        asyncio.run(route._job_types(request, "ada-bot"))


def test_a_press_on_an_unreadable_cron_store_is_unreadable_not_off(monkeypatch) -> None:
    """A store that cannot be read starts nothing, and that is not "each one is off"."""
    _wire(monkeypatch)

    async def none_started(*_a: Any) -> int:
        return 0

    class _UnreadableStore:
        def raise_if_store_unreadable(self) -> None:
            raise OSError("the cron store could not be read")

    monkeypatch.setattr(page_refresh, "run_page_refresh", none_started)
    status, body = _press({"state": SimpleNamespace(crons=_UnreadableStore())})
    assert status == 503 and body["code"] == "refresh_state_unreadable"
    # Not spent: nothing ran.
    status, body = _press({"state": SimpleNamespace(crons=_UnreadableStore())})
    assert status == 503


def test_the_state_read_takes_no_foreign_key_under_the_prefix_as_a_source(monkeypatch) -> None:
    ours = SimpleNamespace(
        id="j1", managed_by=page_refresh.managed_key("ada-bot", "ci"), enabled=False
    )
    theirs = SimpleNamespace(
        id="j2", managed_by="dashboard-refresh:ada-bot:ci:nightly", enabled=False
    )

    class _Store:
        async def list_jobs_async(self, include_disabled: bool = False) -> list[Any]:
            return [ours, theirs]

        def raise_if_store_unreadable(self) -> None:
            return None

    request = make_mocked_request("GET", "/", app={"state": SimpleNamespace(crons=_Store())})
    assert asyncio.run(route._job_types(request, "ada-bot")) == {"j1": "ci", "off:ci": "ci"}


@pytest.mark.parametrize("off", ["the Crew Dashboard", "the crew log"])
def test_a_press_while_nothing_records_starts_nothing_and_says_why(monkeypatch, off) -> None:
    ran = _wire(monkeypatch)
    monkeypatch.setattr(page_refresh, "recording_off", lambda: off)
    status, body = _press({"state": SimpleNamespace(crons=object())})
    assert status == 409 and body["code"] == "refresh_not_recording" and off in body["error"]
    assert ran == []
    monkeypatch.setattr(page_refresh, "recording_off", lambda: "")
    status, _body = _press({"state": SimpleNamespace(crons=object())})
    assert status == 200  # the refused press did not spend the 30 s


def test_the_state_read_says_whether_a_refresh_can_record(monkeypatch) -> None:
    _wire(monkeypatch)
    request = make_mocked_request(
        "GET",
        "/api/members/ada-bot/dashboard/refresh?member=ada",
        app={"state": SimpleNamespace(crons=object())},
    )
    monkeypatch.setattr(page_refresh, "recording_off", lambda: "the crew log")
    body = json.loads(asyncio.run(route.api_member_dashboard_refresh_read(request)).body)
    assert body["recording"] is False
    monkeypatch.setattr(page_refresh, "recording_off", lambda: "")
    body = json.loads(asyncio.run(route.api_member_dashboard_refresh_read(request)).body)
    assert body["recording"] is True


def test_a_press_on_a_paused_bot_starts_nothing_and_says_so(monkeypatch) -> None:
    """A paused Bot's own schedule skips every run, so a press would claim a start
    that never runs: it is refused, spends nothing, and the read says paused."""
    ran = _wire(monkeypatch)

    async def paused(_slug: str) -> bool:
        return True

    monkeypatch.setattr(page_refresh, "bot_paused", paused)
    status, body = _press({"state": SimpleNamespace(crons=object())})
    assert status == 409 and body["code"] == "refresh_bot_paused" and ran == []
    request = make_mocked_request(
        "GET",
        "/api/members/ada-bot/dashboard/refresh?member=ada",
        app={"state": SimpleNamespace(crons=object())},
    )
    body = json.loads(asyncio.run(route.api_member_dashboard_refresh_read(request)).body)
    assert body["paused"] is True

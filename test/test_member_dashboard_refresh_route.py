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

#: The runner the press calls, for the tests that run it against a store stand-in.
_REAL_RUN = page_refresh.run_page_refresh

#: The real owner gate, before ``_wire`` stubs it.
_REAL_OWNER_GATE = route.require_owner_dashboard_request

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


class _Crons:
    """A cron service that answers its list, strict or not, with no jobs."""

    async def list_jobs_async(self, include_disabled: bool = False, **_kw: Any) -> list[Any]:
        return []

    def list_jobs(self, include_disabled: bool = False) -> list[Any]:
        return []

    def raise_if_store_unreadable(self) -> None:
        return None


def _wire(monkeypatch) -> list[tuple]:
    ran: list[tuple] = []

    async def resolve(_request: Any) -> tuple[str, str]:
        return "ada-bot", "ada"

    async def owner_ok(_request: Any, _op: str, **_kw: Any) -> None:
        return None

    async def run(crons: Any, slug: str, member: str, **_kw: Any) -> int:
        ran.append((crons, slug, member))
        return 1

    monkeypatch.setattr(route, "_resolve", resolve)
    monkeypatch.setattr(route, "require_owner_dashboard_request", owner_ok)

    async def not_teammate(*_a: Any) -> bool:
        return False

    monkeypatch.setattr(route, "_teammate_reader", not_teammate)
    monkeypatch.setattr(route, "_refuse_agent_caller", lambda *_a: None)
    monkeypatch.setattr(page_refresh, "run_page_refresh", run)
    monkeypatch.setattr(route, "_sources", lambda _slug, _member, *_a: [{"type": "ci", "at": None}])

    async def no_jobs(_request: Any, _slug: str, *_a: Any) -> dict[str, str]:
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
    state = SimpleNamespace(crons=_Crons())
    app = {"state": state}
    status, body = _press(app)
    assert status == 200 and body["started"] == 1 and body["wait_s"] == 30
    # The fields the bar reads hold lines from, as the press found them.
    assert body["recording"] is True and body["paused"] is False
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

    async def none_started(*_a: Any, **_kw: Any) -> int:
        return 0

    monkeypatch.setattr(page_refresh, "run_page_refresh", none_started)
    app = {"state": SimpleNamespace(crons=_Crons())}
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

    async def fails(_crons: Any, _slug: str, **_kw: Any) -> list[Any]:
        raise OSError("cron store busy")

    monkeypatch.setattr(page_refresh, "refresh_jobs", fails)
    request = make_mocked_request("GET", "/", app={"state": SimpleNamespace(crons=_Crons())})
    with pytest.raises(route.RefreshStateUnreadable):
        asyncio.run(route._job_types(request, "ada-bot", {}))


def test_an_unreadable_cron_store_listed_as_empty_reads_as_unreadable(monkeypatch) -> None:
    """The store lists as empty and sets its unreadable latch: that empty list is not
    "no jobs", or a job that is off would look runnable."""

    class _UnreadableStore(_Crons):
        def raise_if_store_unreadable(self) -> None:
            raise OSError("the cron store could not be read")

    async def empty(_crons: Any, _slug: str, **_kw: Any) -> list[Any]:
        return []

    monkeypatch.setattr(page_refresh, "refresh_jobs", empty)
    request = make_mocked_request(
        "GET", "/", app={"state": SimpleNamespace(crons=_UnreadableStore())}
    )
    with pytest.raises(route.RefreshStateUnreadable):
        asyncio.run(route._job_types(request, "ada-bot", {}))


def test_the_state_read_takes_no_foreign_key_under_the_prefix_as_a_source(monkeypatch) -> None:
    spec = page_refresh.script_spec("ada-bot", _CI["script"])
    ours = SimpleNamespace(
        id="j1", managed_by=page_refresh.managed_key("ada-bot", "ci"), enabled=False, script=spec
    )
    theirs = SimpleNamespace(
        id="j2", managed_by="dashboard-refresh:ada-bot:ci:nightly", enabled=False, script=spec
    )

    class _Store:
        async def list_jobs_async(self, include_disabled: bool = False, **_kw: Any) -> list[Any]:
            return [ours, theirs]

        def raise_if_store_unreadable(self) -> None:
            return None

    request = make_mocked_request("GET", "/", app={"state": SimpleNamespace(crons=_Store())})
    assert asyncio.run(route._job_types(request, "ada-bot", {"ci": _CI["script"]})) == {
        "j1": "ci",
        "off:ci": "ci",
    }


@pytest.mark.parametrize("off", ["the Crew Dashboard", "the crew log"])
def test_a_press_while_nothing_records_starts_nothing_and_says_why(monkeypatch, off) -> None:
    ran = _wire(monkeypatch)
    monkeypatch.setattr(page_refresh, "recording_off", lambda: off)
    status, body = _press({"state": SimpleNamespace(crons=_Crons())})
    assert status == 409 and body["code"] == "refresh_not_recording" and off in body["error"]
    assert ran == []
    monkeypatch.setattr(page_refresh, "recording_off", lambda: "")
    status, _body = _press({"state": SimpleNamespace(crons=_Crons())})
    assert status == 200  # the refused press did not spend the 30 s


def test_the_state_read_says_whether_a_refresh_can_record(monkeypatch) -> None:
    _wire(monkeypatch)
    request = make_mocked_request(
        "GET",
        "/api/members/ada-bot/dashboard/refresh?member=ada",
        app={"state": SimpleNamespace(crons=_Crons())},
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
    status, body = _press({"state": SimpleNamespace(crons=_Crons())})
    assert status == 409 and body["code"] == "refresh_bot_paused" and ran == []
    request = make_mocked_request(
        "GET",
        "/api/members/ada-bot/dashboard/refresh?member=ada",
        app={"state": SimpleNamespace(crons=_Crons())},
    )
    body = json.loads(asyncio.run(route.api_member_dashboard_refresh_read(request)).body)
    assert body["paused"] is True


#: A refresh entry of the page in force.
_CI = {"type": "ci", "every_min": 10, "script": "def refresh(ctx):\n    pass\n"}


def test_a_retired_job_under_the_same_type_is_not_the_sources_job(monkeypatch) -> None:
    """A changed script whose old job a failed sync left: the old job is refused at
    every run, so the source reads as having no job, never as that one."""
    old = SimpleNamespace(
        id="old",
        managed_by=page_refresh.managed_key("ada-bot", "ci"),
        enabled=True,
        script=page_refresh.script_spec("ada-bot", "def refresh(ctx):\n    return 1\n"),
    )

    class _Store:
        async def list_jobs_async(self, include_disabled: bool = False, **_kw: Any) -> list[Any]:
            return [old]

        def raise_if_store_unreadable(self) -> None:
            return None

    request = make_mocked_request("GET", "/", app={"state": SimpleNamespace(crons=_Store())})
    assert asyncio.run(route._job_types(request, "ada-bot", {"ci": _CI["script"]})) == {}


def test_a_press_on_a_page_that_cannot_be_read_is_unreadable_not_off(monkeypatch) -> None:
    _wire(monkeypatch)

    async def none_started(_crons: Any, _slug: str, _member: str, **_kw: Any) -> int:
        return 0

    def unreadable(_slug: str) -> Any:
        raise page_refresh.PageUnreadable("the pinned page cannot be read")

    monkeypatch.setattr(page_refresh, "run_page_refresh", none_started)
    monkeypatch.setattr(page_refresh, "applied_package", unreadable)

    class _Store(_Crons):
        def raise_if_store_unreadable(self) -> None:
            return None

    status, body = _press({"state": SimpleNamespace(crons=_Store())})
    assert status == 503 and body["code"] == "refresh_state_unreadable"


def test_a_press_that_starts_nothing_on_unreadable_records_is_unreadable(monkeypatch) -> None:
    """The press names the cause the state read names: the records cannot be read,
    not "each one is off or running"."""
    _wire(monkeypatch)

    async def none_started(_crons: Any, _slug: str, _member: str, **_kw: Any) -> int:
        return 0

    def unreadable(*_a: Any) -> Any:
        raise route.RefreshStateUnreadable("the records could not be read")

    monkeypatch.setattr(page_refresh, "run_page_refresh", none_started)
    monkeypatch.setattr(page_refresh, "applied_package", lambda _slug: (2, {"refresh": [_CI]}))
    monkeypatch.setattr(route, "_sources", unreadable)

    class _Store(_Crons):
        def raise_if_store_unreadable(self) -> None:
            return None

    status, body = _press({"state": SimpleNamespace(crons=_Store())})
    assert status == 503 and body["code"] == "refresh_state_unreadable"


def _read(app: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    request = make_mocked_request(
        "GET", "/api/members/ada-bot/dashboard/refresh?member=ada", app=app
    )
    response = asyncio.run(route.api_member_dashboard_refresh_read(request))
    return response.status, json.loads(response.body)


def test_a_source_whose_job_was_deleted_in_schedule_says_so(monkeypatch) -> None:
    """The owner deleted the job: the page still declares it, but nothing runs it, so
    the bar must not offer a press that starts nothing."""
    from kiro_crew.crew_log import projection

    package = {"model": {"types": {}}, "refresh": [{"type": "ci", "every_min": 10}]}
    monkeypatch.setattr(page_refresh, "applied_package", lambda _slug: (2, package))
    monkeypatch.setattr(route, "_dashboard_slot", lambda _member, _slug: "s1")
    monkeypatch.setattr(
        projection, "read_slot_projection", lambda *_a, **_k: SimpleNamespace(value={})
    )
    (row,) = route._sources("ada-bot", "ada", {})
    assert row["missing"] is True and row["job"] is None and row["off"] is False
    (row,) = route._sources("ada-bot", "ada", {"j1": "ci"})
    assert row["missing"] is False
    # With no scheduler to ask, no job is said to be gone.
    (row,) = route._sources("ada-bot", "ada", None)
    assert row["missing"] is False


def test_a_cold_fold_is_never_built_or_waited_for_the_sources_show_without_an_age(
    monkeypatch,
) -> None:
    """The bar reads only what is built: a cold or uncacheable ``custom`` fold is no
    error and starts no build (the page's own read builds it). Each source keeps its
    on/off state and the button, with no age and no "no data yet"."""
    from kiro_crew.crew_log import projection, slot_prime
    from kiro_crew.crew_log.projection_slot_memo import SlotFoldNotReady

    package = {"model": {"types": {}}, "refresh": [{"type": "ci", "every_min": 10}]}
    monkeypatch.setattr(page_refresh, "applied_package", lambda _slug: (2, package))
    monkeypatch.setattr(route, "_dashboard_slot", lambda _member, _slug: "s1")
    reads: list[bool] = []

    def cold(_slot: str, _name: str, *, cold: bool = True, **_k: Any) -> Any:
        reads.append(cold)
        raise SlotFoldNotReady("s1")

    def never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the bar asked for the fold to be built")

    monkeypatch.setattr(projection, "read_slot_projection", cold)
    monkeypatch.setattr(slot_prime, "schedule", never)
    monkeypatch.setattr(slot_prime, "wait", never)
    (row,) = route._sources("ada-bot", "ada", {"j1": "ci", "off:ci": "ci"})
    assert reads == [False]
    assert (row["off"], row["at"], row["aged"]) == (True, None, False)
    assert row["failed_at"] is None


@pytest.mark.parametrize("declares", [False, True])
def test_an_unreadable_cron_store_fails_the_read_only_for_a_page_with_scripts(
    monkeypatch, declares: bool
) -> None:
    _wire(monkeypatch)

    async def unreadable(_request: Any, _slug: str, *_a: Any) -> dict[str, str]:
        raise route.RefreshStateUnreadable("the refresh jobs could not be listed")

    entries = [{"type": "ci", "every_min": 10}] if declares else []
    monkeypatch.setattr(route, "_job_types", unreadable)
    monkeypatch.setattr(page_refresh, "applied_package", lambda _slug: (2, {"refresh": entries}))
    status, body = _read({"state": SimpleNamespace(crons=_Crons())})
    if declares:
        assert status == 503 and body["code"] == "refresh_state_unreadable"
    else:
        assert status == 200 and body["sources"] == []


class _BusyStore(_Crons):
    """A store whose lock is held by a save in progress: a strict read raises, the
    cached one answers with *jobs*."""

    def __init__(self, jobs: list[Any]) -> None:
        self.jobs = jobs

    async def list_jobs_async(self, include_disabled: bool = False, **kw: Any) -> list[Any]:
        from kiro_crew.cron_service.store import CronStoreBusy

        if kw.get("strict"):
            raise CronStoreBusy("the cron store lock is held")
        return list(self.jobs)

    def list_jobs(self, include_disabled: bool = False) -> list[Any]:
        return list(self.jobs)


def test_the_state_read_on_a_busy_store_shows_the_cached_jobs(monkeypatch) -> None:
    """The bar only shows: a save in progress must not make it flicker to an error."""
    spec = page_refresh.script_spec("ada-bot", _CI["script"])
    ours = SimpleNamespace(
        id="j1", managed_by=page_refresh.managed_key("ada-bot", "ci"), enabled=False, script=spec
    )
    request = make_mocked_request(
        "GET", "/", app={"state": SimpleNamespace(crons=_BusyStore([ours]))}
    )
    assert asyncio.run(route._job_types(request, "ada-bot", {"ci": _CI["script"]})) == {
        "j1": "ci",
        "off:ci": "ci",
    }


def test_a_press_on_a_busy_store_starts_nothing_says_so_and_is_not_spent(monkeypatch) -> None:
    """The press's one strict read is the runner's own: busy there is said as busy,
    never as "each one is off", and the press is not spent on the same gateway."""
    _wire(monkeypatch)
    monkeypatch.setattr(page_refresh, "run_page_refresh", _REAL_RUN)
    store = _BusyStore([])
    app = {"state": SimpleNamespace(crons=store)}
    status, body = _press(app)
    assert status == 503 and body["code"] == "refresh_store_busy"
    reads: list[bool] = []
    real_list = _Crons().list_jobs_async

    async def finished(include_disabled: bool = False, **kw: Any) -> list[Any]:
        reads.append(bool(kw.get("strict")))
        return await real_list(include_disabled, **kw)

    store.list_jobs_async = finished  # type: ignore[method-assign]
    status, body = _press(app)  # the save finished: not refused as too soon
    assert status == 409 and body["code"] == "refresh_not_started"
    # One strict read decides: a second could be busy where the first was not, and
    # that press would then be told "each one is off".
    assert reads.count(True) == 1


def test_the_press_table_holds_only_presses_inside_their_window(monkeypatch) -> None:
    _wire(monkeypatch)
    clock = ManualClock(monotonic_start=1000.0)
    clock.install(monkeypatch, route)
    app = {"state": SimpleNamespace(crons=_Crons())}
    assert _press(app)[0] == 200
    clock.advance(route.PRESS_FLOOR_S)

    async def other(_request: Any) -> tuple[str, str]:
        return "bea-bot", "bea"

    monkeypatch.setattr(route, "_resolve", other)
    assert _press(app)[0] == 200
    assert set(route._presses(make_mocked_request("GET", "/", app=app))) == {"bea-bot"}


def test_a_press_answer_says_what_is_left_of_its_window(monkeypatch) -> None:
    """The state read the answer waits on takes time: the button waits what is left."""
    _wire(monkeypatch)
    clock = ManualClock(monotonic_start=1000.0)
    clock.install(monkeypatch, route)

    async def slow_read(*_a: Any) -> list[dict[str, Any]]:
        clock.advance(5)
        return [{"type": "ci", "at": None}]

    monkeypatch.setattr(route, "_read_sources", slow_read)
    status, body = _press({"state": SimpleNamespace(crons=_Crons())})
    assert status == 200 and body["wait_s"] == 25


class _JobsStore(_Crons):
    """A cron service holding *jobs* (enabled refresh jobs of ada-bot); a start answers
    *starts* (False: a run is already in flight)."""

    def __init__(self, jobs: list[Any], starts: bool = True, running: bool = True) -> None:
        self.jobs, self.starts, self.running, self.reported = jobs, starts, running, []

    async def list_jobs_async(self, include_disabled: bool = False, **_kw: Any) -> list[Any]:
        return list(self.jobs)

    def list_jobs(self, include_disabled: bool = False) -> list[Any]:
        return list(self.jobs)

    def trigger_run(self, _job_id: str, refusal: list[str] | None = None) -> bool:
        # A no carries the scheduler's own reason, as ``CronService.trigger_run`` gives it.
        if not self.starts and refusal is not None:
            refusal.append("running" if self.running else "held")
        return self.starts

    async def report_changed_script_async(self, job_ids: list[str], _reason: str) -> None:
        self.reported.extend(job_ids)


def _refresh_job(job_id: str, type_name: str) -> Any:
    return SimpleNamespace(
        id=job_id,
        managed_by=page_refresh.managed_key("ada-bot", type_name),
        script=f"/x/{type_name}.py:refresh",
        enabled=True,
    )


_POLICY = page_refresh.POLICY_SCRIPT_ERROR.format(why="it reads a credential file")


@pytest.mark.parametrize(
    "refusals, starts, status, code, reasons",
    [
        ({"ci": _POLICY}, True, 409, "refresh_refused", [_POLICY]),
        (
            {"ci": page_refresh.TAMPERED_ERROR},
            True,
            409,
            "refresh_refused",
            [page_refresh.TAMPERED_ERROR],
        ),
        (
            {"ci": page_refresh.MISSING_ERROR},
            True,
            409,
            "refresh_refused",
            [page_refresh.MISSING_ERROR],
        ),
        (
            {"ci": page_refresh.RETIRED_ERROR},
            True,
            409,
            "refresh_refused",
            [page_refresh.RETIRED_ERROR],
        ),
        # Two scripts refused alike say it once; two reasons say both.
        ({"ci": _POLICY, "prs": _POLICY}, True, 409, "refresh_refused", [_POLICY]),
        (
            {"ci": _POLICY, "prs": page_refresh.MISSING_ERROR},
            True,
            409,
            "refresh_refused",
            [_POLICY, page_refresh.MISSING_ERROR],
        ),
        # Off, or on and already running: the "off or running" answer is the right one.
        ({"ci": page_refresh.OFF_ERROR}, True, 409, "refresh_not_started", None),
        ({"ci": None}, False, 409, "refresh_not_started", None),
        # On, idle and not started (a restart holds new claims): not "off or running".
        ({"ci": "held"}, False, 503, "refresh_start_failed", None),
        # Its check raised: no gate reason, so not "off or running" either.
        ({"ci": "raises"}, True, 503, "refresh_start_failed", None),
        # An off one beside a refused one: the refusal is what the owner can act on.
        ({"ci": page_refresh.OFF_ERROR, "prs": _POLICY}, True, 409, "refresh_refused", [_POLICY]),
    ],
    ids=[
        "policy",
        "changed",
        "missing",
        "retired",
        "same-twice",
        "two-reasons",
        "off",
        "running",
        "held",
        "check-raises",
        "off-and-policy",
    ],
)
def test_a_press_that_starts_nothing_names_the_reason_that_applies(
    monkeypatch, refusals, starts, status, code, reasons
) -> None:
    _wire(monkeypatch)
    monkeypatch.setattr(page_refresh, "run_page_refresh", _REAL_RUN)
    jobs = [_refresh_job(f"j-{t}", t) for t in refusals]
    by_id = {f"j-{t}": r for t, r in refusals.items()}

    def refusal(job: Any) -> Any:
        if by_id[job.id] == "raises":
            raise OSError("the page could not be read")
        return None if by_id[job.id] == "held" else by_id[job.id]

    monkeypatch.setattr(page_refresh, "run_refusal", refusal)
    held = "held" in by_id.values()
    store = _JobsStore(jobs, starts, running=not held)
    status_, body = _press({"state": SimpleNamespace(crons=store)})
    assert (status_, body["code"]) == (status, code)
    if reasons is not None:
        assert body["reasons"] == [r.removeprefix("Error: ") for r in reasons]


class _TableStore(_JobsStore):
    """A cron service in one of the press table's *store* states, holding *jobs*: the
    ids in *starts* start, those in *running* have a run in flight. It always holds
    another Bot's job too, so "this Bot has none" is not an empty store."""

    def __init__(self, store: str, jobs: list[Any], starts: set[str], running: set[str]):
        other = SimpleNamespace(id="j-other", managed_by="", script="", enabled=True)
        super().__init__([*jobs, other])
        self.store, self.started, self.running_ids = store, starts, running

    async def list_jobs_async(self, include_disabled: bool = False, **kw: Any) -> list[Any]:
        from kiro_crew.cron_service.store import CronStoreBusy, CronStoreUnreadable

        if not kw.get("strict") or self.store == "fine":
            return list(self.jobs)
        if self.store == "busy":
            raise CronStoreBusy("the cron store lock is held")
        if self.store == "moved-away":
            # The file is gone; the service still holds its jobs (``_synced_snapshot``).
            return []
        # "unreadable": the last load failed. "cached-only": the old-location store is
        # not moved yet. Either way the held jobs are the cache, and strict refuses.
        raise CronStoreUnreadable(f"the cron store is {self.store}")

    def trigger_run(self, job_id: str, refusal: list[str] | None = None) -> bool:
        if job_id in self.started:
            return True
        if refusal is not None:
            refusal.append("running" if job_id in self.running_ids else "held")
        return False


#: What a press on a fine store answers for each script outcome, and whether it is spent.
_FINE = {
    "none": (409, "refresh_not_started", []),
    # A started script spends the press; a refused one's scheduled tick writes its row.
    "one": (200, None, []),
    "all": (200, None, []),
    "refused": (409, "refresh_refused", [_POLICY]),
    "off": (409, "refresh_not_started", []),
    "running": (409, "refresh_not_started", []),
    # On and idle, and its start was refused anyway (a restart holds new claims).
    "held": (503, "refresh_start_failed", []),
    # A gate's refusal wins over a held start: the owner can act on it.
    "refused-and-held": (409, "refresh_refused", [_POLICY]),
}

#: Any other store answers its own 503 whatever the scripts would have done, unspent.
_STORE = {
    "busy": (503, "refresh_store_busy"),
    "unreadable": (503, "refresh_state_unreadable"),
    "moved-away": (503, "refresh_state_unreadable"),
    "cached-only": (503, "refresh_state_unreadable"),
}


@pytest.mark.parametrize("outcome", list(_FINE))
@pytest.mark.parametrize("store", ["fine", *_STORE])
def test_a_press_answers_one_way_for_each_store_and_script_outcome(
    monkeypatch, store, outcome
) -> None:
    """The press table: the store decides first, then what the scripts did. Spent
    (the next press is too soon) only when a script started.

    ``trigger_run``'s every no is a column, by the reason it gives
    (``test_trigger_run_names_each_no_it_gives``): "running" (a run holds the claim)
    is ``running``, "held" (a restart holds every claim) is ``held``."""
    _wire(monkeypatch)
    ManualClock(monotonic_start=1000.0).install(monkeypatch, route)
    monkeypatch.setattr(page_refresh, "run_page_refresh", _REAL_RUN)
    ci, prs = _refresh_job("j-ci", "ci"), _refresh_job("j-prs", "prs")
    jobs, starts, running, refused = {
        "none": ([], set(), set(), set()),
        "one": ([ci, prs], {"j-ci", "j-prs"}, set(), {"j-prs"}),
        "all": ([ci, prs], {"j-ci", "j-prs"}, set(), set()),
        "refused": ([ci], {"j-ci"}, set(), {"j-ci"}),
        "off": ([SimpleNamespace(**{**vars(ci), "enabled": False})], {"j-ci"}, set(), set()),
        "running": ([ci], set(), {"j-ci"}, set()),
        "held": ([ci], set(), set(), set()),
        "refused-and-held": ([ci, prs], set(), set(), {"j-ci"}),
    }[outcome]
    monkeypatch.setattr(
        page_refresh, "run_refusal", lambda job: _POLICY if job.id in refused else None
    )
    app = {"state": SimpleNamespace(crons=_TableStore(store, jobs, starts, running))}
    status, code, reasons = (*_STORE[store], None) if store in _STORE else _FINE[outcome]
    status_, body = _press(app)
    assert (status_, body.get("code")) == (status, code)
    if reasons is not None:
        assert body.get("reasons", []) == [r.removeprefix("Error: ") for r in reasons]
    again, body = _press(app)
    assert (again, body.get("code")) == (
        (429, "refresh_too_soon") if status == 200 else (status, code)
    )


def test_a_press_on_a_paused_bot_says_so_never_off_or_running(monkeypatch) -> None:
    _wire(monkeypatch)
    monkeypatch.setattr(page_refresh, "run_page_refresh", _REAL_RUN)

    async def paused(_slug: str) -> bool:
        return True

    monkeypatch.setattr(page_refresh, "bot_paused", paused)
    store = _JobsStore([_refresh_job("j-ci", "ci")])
    _status, body = _press({"state": SimpleNamespace(crons=store)})
    assert body["code"] == "refresh_bot_paused"


def test_a_source_is_labelled_only_by_a_field_bound_to_its_whole_record() -> None:
    """A field bound to a part of the record ("Failed", ``latest.ci.data.failed``)
    would read on the bar as the source's state: it names no source."""

    def field(path: str, label: str) -> dict[str, Any]:
        return {"type": "number", "label": label, "source": {"fold": "custom", "path": path}}

    package = {
        "model": {
            "types": {
                "ci_failed": field("latest.ci.data.failed", "Failed"),
                "deploys": field("latest.deploys.data", "Deploys"),
                "prs": field("latest.prs", "Pull requests"),
            }
        }
    }
    assert page_refresh.source_labels(package) == {"deploys": "Deploys", "prs": "Pull requests"}


def test_a_press_is_the_host_owners_alone_a_teammate_is_refused(monkeypatch) -> None:
    """A Shared Crew teammate passes the dashboard's owner gate and reads the bar; a
    press runs scripts on the owner's host, so it is refused, audited, and runs none."""
    from kiro_crew.dashboard.handlers import source_providers

    ran = _wire(monkeypatch)
    monkeypatch.setattr(route, "require_owner_dashboard_request", _REAL_OWNER_GATE)
    monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(source_providers, "is_host_owner_dashboard_request", lambda _r: False)
    monkeypatch.setattr(source_providers, "stale_owner_session_response", lambda _r: None)
    status, body = _press({"state": SimpleNamespace(crons=_Crons())})
    assert (status, body["code"]) == (403, "owner_only") and ran == []
    monkeypatch.setattr(source_providers, "is_host_owner_dashboard_request", lambda _r: True)
    assert _press({"state": SimpleNamespace(crons=_Crons())})[0] == 200


def test_a_started_press_whose_state_read_failed_says_what_is_left_of_its_window(
    monkeypatch,
) -> None:
    _wire(monkeypatch)
    clock = ManualClock(monotonic_start=1000.0)
    clock.install(monkeypatch, route)

    async def slow_failed_read(*_a: Any) -> list[dict[str, Any]]:
        clock.advance(30)  # the cold fold's whole wait
        raise route.RefreshStateUnreadable("the records are still being read")

    monkeypatch.setattr(route, "_read_sources", slow_failed_read)
    status, body = _press({"state": SimpleNamespace(crons=_Crons())})
    assert (status, body["code"], body["started"], body["wait_s"]) == (
        503,
        "refresh_state_unreadable",
        1,
        0,
    )


@pytest.mark.parametrize(
    "state, reason",
    [("claimed", "running"), ("held", "held"), ("idle", None)],
    ids=["a-run-holds-the-claim", "a-restart-holds-claims", "free"],
)
def test_trigger_run_names_each_no_it_gives(monkeypatch, tmp_path, state, reason) -> None:
    """``trigger_run`` says no in exactly two places: a run of the job holds its claim
    (``is_running``, a run being torn down included) or a restart holds every claim.
    Each no names itself, and the press table above answers each: "running" is
    ``refresh_not_started``, "held" is ``refresh_start_failed``."""
    from kiro_crew.cron import CronService
    from kiro_crew.cron_service.service import run_registry

    svc = CronService(base_dir=tmp_path)
    monkeypatch.setattr(svc, "is_running", lambda _id: state == "claimed")
    monkeypatch.setattr(svc, "discard_finished_run", lambda _id: None)
    svc._claims_held = state == "held"
    started: list[str] = []
    monkeypatch.setattr(svc, "run_job", lambda job_id, **_kw: started.append(job_id))
    monkeypatch.setattr(run_registry.asyncio, "create_task", lambda coro: coro)
    monkeypatch.setattr(svc, "attach_run_task", lambda *_a: None)
    why: list[str] = []
    assert svc.trigger_run("j-ci", refusal=why) is (reason is None)
    assert why == ([] if reason is None else [reason])
    assert reason in (None, run_registry.RUN_REFUSED_RUNNING, run_registry.RUN_REFUSED_HELD)


def _summary_on(app: dict[str, Any], body: Any) -> tuple[int, dict[str, Any]]:
    from unittest.mock import AsyncMock

    request = make_mocked_request(
        "POST", "/api/members/ada-bot/dashboard/summaries/on?member=ada", app=app
    )
    request.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    response = asyncio.run(route.api_member_dashboard_summary_on(request))
    return response.status, json.loads(response.body)


_ON_SUMMARY = {"name": "ci_summary", "from": ["ci"], "prompt": "Say whether CI is healthy."}


def test_a_summary_is_turned_on_by_the_host_owner_alone(monkeypatch, tmp_path) -> None:
    """The yes to a summary is its ``OWNER_RULES`` row's: a Shared Crew teammate is
    refused and turns nothing on, but may take a yes back."""
    from kiro_crew.dashboard import page_summaries
    from kiro_crew.dashboard.handlers import source_providers

    _wire(monkeypatch)
    monkeypatch.setattr(route, "require_owner_dashboard_request", _REAL_OWNER_GATE)
    monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(source_providers, "stale_owner_session_response", lambda _r: None)
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [_ON_SUMMARY])
    monkeypatch.setattr(page_summaries, "_yes_path", lambda _slug: tmp_path / "on.json")
    monkeypatch.setattr(page_summaries, "_PERMITS", set())
    app = {"state": SimpleNamespace(crons=_Crons())}
    digest = page_summaries.definition_digest(_ON_SUMMARY)
    monkeypatch.setattr(source_providers, "is_host_owner_dashboard_request", lambda _r: False)
    assert _summary_on(app, {"name": "ci_summary", "digest": digest})[0] == 403
    assert page_summaries.turned_on("ada-bot") == frozenset()
    monkeypatch.setattr(source_providers, "is_host_owner_dashboard_request", lambda _r: True)
    assert _summary_on(app, {"name": "ci_summary"})[0] == 400  # no digest, no yes
    status, body = _summary_on(app, {"name": "ci_summary", "digest": digest, "on": "no"})
    assert status == 400 and "true or false" in body["error"]
    # A yes to a definition other than the one the page holds turns nothing on.
    status, body = _summary_on(app, {"name": "ci_summary", "digest": "0" * 32})
    assert (status, body["code"]) == (409, "summary_changed")
    assert _summary_on(app, {"name": "ci_summary", "digest": digest}) == (200, {"ok": True})
    assert page_summaries.turned_on("ada-bot") == {digest}
    # A turn-off of a definition the page does not hold is refused, as a turn-on is.
    stale = {"name": "ci_summary", "digest": "0" * 32, "on": False}
    assert _summary_on(app, stale)[1]["code"] == "summary_changed"
    assert page_summaries.turned_on("ada-bot") == {digest}
    # A teammate takes the yes back: that only stops sends.
    monkeypatch.setattr(source_providers, "is_host_owner_dashboard_request", lambda _r: False)
    assert _summary_on(app, {"name": "ci_summary", "digest": digest, "on": False})[0] == 200
    assert page_summaries.turned_on("ada-bot") == frozenset()
    # Someone the owner gate refuses does neither.
    monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda _r: False)
    assert _summary_on(app, {"name": "ci_summary", "digest": digest, "on": False})[0] == 403


def test_the_summary_turn_on_is_held_by_its_owner_rules_row() -> None:
    """The row keeps it for the owner, with its security reason; the handler holds it,
    since only the body tells a turn-on from a turn-off."""
    from kiro_crew.shared_crew.teammate_rules import Reason, owner_rule_for

    rule = owner_rule_for("POST", "/api/members/ada-bot/dashboard/summaries/on")
    assert rule is not None and rule.action == "members.dashboard_summary_on"
    assert rule.reason is Reason.SECURITY
    assert rule.held_in == route.__name__


def test_the_state_read_lists_each_summary_with_its_definition_and_whether_it_is_on(
    monkeypatch, tmp_path
) -> None:
    from kiro_crew.dashboard import page_summaries

    _wire(monkeypatch)
    # The turn-on below checks the page in force; the state read takes the one package.
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [_ON_SUMMARY])
    monkeypatch.setattr(page_summaries, "_yes_path", lambda _slug: tmp_path / "on.json")
    package = {
        "model": {
            "types": {"ci": {"label": "CI", "source": {"fold": "custom", "path": "latest.ci"}}}
        },
        "summaries": [_ON_SUMMARY],
    }
    monkeypatch.setattr(route, "_package", lambda _slug: package)

    async def rows(*_a: Any) -> list[dict[str, Any]]:
        return [{"type": "ci", "at": None}]

    monkeypatch.setattr(route, "_sources_of", rows)
    status, body = _read({"state": SimpleNamespace(crons=_Crons())})
    assert status == 200
    # Its sources by the labels the age line shows, not their type ids.
    assert body["summaries"] == [
        {
            "name": "ci_summary",
            "label": "ci_summary",
            "digest": page_summaries.definition_digest(_ON_SUMMARY),
            "on": False,
            "refused": False,
            "from": ["CI"],
            "prompt": "Say whether CI is healthy.",
        }
    ]
    assert body["summary_calls_an_hour"] == 24
    page_summaries.turn_on(
        "ada-bot", page_summaries.definition_digest(_ON_SUMMARY), audit=lambda *_a: None
    )
    assert [s["on"] for s in _read({"state": SimpleNamespace(crons=_Crons())})[1]["summaries"]] == [
        True
    ]
    # Refused by today's policy: it does not run, and the row says so beside the yes.
    from kiro_crew.artifact_store import dashboard_summaries

    monkeypatch.setattr(dashboard_summaries, "refused_by_policy", lambda _s: True)
    row = _read({"state": SimpleNamespace(crons=_Crons())})[1]["summaries"][0]
    assert (row["on"], row["refused"]) == (True, True)


def test_a_summary_is_turned_off_by_its_digest_whatever_name_the_bar_sent(
    monkeypatch, tmp_path
) -> None:
    """The bar shows a scrubbed name: the digest alone names the definition, so a
    name the policy now redacts can still be turned off."""
    from kiro_crew.dashboard import page_summaries
    from kiro_crew.dashboard.handlers import source_providers

    _wire(monkeypatch)
    monkeypatch.setattr(route, "require_owner_dashboard_request", _REAL_OWNER_GATE)
    monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(source_providers, "stale_owner_session_response", lambda _r: None)
    monkeypatch.setattr(source_providers, "is_host_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [_ON_SUMMARY])
    monkeypatch.setattr(page_summaries, "_yes_path", lambda _slug: tmp_path / "on.json")
    monkeypatch.setattr(page_summaries, "_PERMITS", set())
    app = {"state": SimpleNamespace(crons=_Crons())}
    digest = page_summaries.definition_digest(_ON_SUMMARY)
    assert _summary_on(app, {"digest": digest}) == (200, {"ok": True})
    assert _summary_on(app, {"name": "[REDACTED]", "digest": digest, "on": False})[0] == 200
    assert page_summaries.turned_on("ada-bot") == frozenset()


def test_a_toggle_over_an_unreadable_turned_on_list_answers_an_error_and_writes_nothing(
    monkeypatch, tmp_path
) -> None:
    from kiro_crew.dashboard import page_summaries
    from kiro_crew.dashboard.handlers import source_providers

    _wire(monkeypatch)
    monkeypatch.setattr(route, "require_owner_dashboard_request", _REAL_OWNER_GATE)
    monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(source_providers, "stale_owner_session_response", lambda _r: None)
    monkeypatch.setattr(source_providers, "is_host_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [_ON_SUMMARY])
    path = tmp_path / "on.json"
    path.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(page_summaries, "_yes_path", lambda _slug: path)
    app = {"state": SimpleNamespace(crons=_Crons())}
    digest = page_summaries.definition_digest(_ON_SUMMARY)
    status, body = _summary_on(app, {"digest": digest})
    assert (status, body["code"]) == (500, "summary_list_unreadable")
    assert path.read_text(encoding="utf-8") == "{not json"


def test_a_toggle_queues_a_summary_pass_at_once(monkeypatch, tmp_path) -> None:
    """Turn off blanks the shown answer without waiting for a Heartbeat or a refresh
    record, and Turn on runs it without waiting either."""
    from kiro_crew.dashboard import page_summaries
    from kiro_crew.dashboard.handlers import source_providers

    _wire(monkeypatch)
    monkeypatch.setattr(route, "require_owner_dashboard_request", _REAL_OWNER_GATE)
    monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(source_providers, "stale_owner_session_response", lambda _r: None)
    monkeypatch.setattr(source_providers, "is_host_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [_ON_SUMMARY])
    monkeypatch.setattr(page_summaries, "_yes_path", lambda _slug: tmp_path / "on.json")
    monkeypatch.setattr(page_summaries, "_PERMITS", set())
    monkeypatch.setattr(route, "_dashboard_slot", lambda _member, _slug: "slot-ada")
    queued: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        page_summaries,
        "schedule",
        lambda _state, slug, member, slot: queued.append((slug, member, slot)),
    )
    app = {"state": SimpleNamespace(crons=_Crons())}
    digest = page_summaries.definition_digest(_ON_SUMMARY)
    assert _summary_on(app, {"digest": digest})[0] == 200
    assert _summary_on(app, {"digest": digest, "on": False})[0] == 200
    assert queued == [("ada-bot", "ada", "slot-ada")] * 2
    assert _summary_on(app, {"digest": "0" * 32})[0] == 409
    assert len(queued) == 2  # nothing changed: nothing queued


class _Sel:
    """The security log: a critical write that fails raises, as the real one does."""

    def __init__(self, fails: bool, path: Any) -> None:
        self.fails, self.path, self.rows = fails, path, []

    def log_api_access(self, **row: Any) -> None:
        on_file = self.path.read_text(encoding="utf-8") if self.path.exists() else ""
        self.rows.append({**row, "list_at_write": on_file})
        if self.fails and row.get("critical"):
            raise OSError("the security log cannot be written")


def _toggle_world(monkeypatch, tmp_path, fails: bool) -> tuple[dict[str, Any], str, Any, "_Sel"]:
    from kiro_crew import sel as sel_module
    from kiro_crew.dashboard import page_summaries
    from kiro_crew.dashboard.handlers import source_providers

    _wire(monkeypatch)
    monkeypatch.setattr(route, "require_owner_dashboard_request", _REAL_OWNER_GATE)
    monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(source_providers, "stale_owner_session_response", lambda _r: None)
    monkeypatch.setattr(source_providers, "is_host_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [_ON_SUMMARY])
    path = tmp_path / "on.json"
    monkeypatch.setattr(page_summaries, "_yes_path", lambda _slug: path)
    monkeypatch.setattr(page_summaries, "_PERMITS", set())
    monkeypatch.setattr(page_summaries, "schedule", lambda *_a: None)
    log = _Sel(fails, path)
    monkeypatch.setattr(sel_module, "sel", lambda: log)
    return (
        {"state": SimpleNamespace(crons=_Crons())},
        page_summaries.definition_digest(_ON_SUMMARY),
        path,
        log,
    )


def test_a_turn_on_is_written_to_the_security_log_before_it_is_saved(monkeypatch, tmp_path) -> None:
    app, digest, path, log = _toggle_world(monkeypatch, tmp_path, fails=False)
    assert _summary_on(app, {"digest": digest})[0] == 200
    assert [r["critical"] for r in log.rows] == [True]
    assert digest not in log.rows[0]["list_at_write"]  # logged first, then saved
    assert digest in path.read_text(encoding="utf-8")


def test_a_turn_on_the_security_log_cannot_take_is_refused(monkeypatch, tmp_path) -> None:
    from kiro_crew.dashboard import page_summaries

    app, digest, path, _log = _toggle_world(monkeypatch, tmp_path, fails=True)
    status, body = _summary_on(app, {"digest": digest})
    assert (status, body["code"]) == (500, "summary_not_audited")
    assert "security log" in body["error"]
    assert page_summaries.turned_on("ada-bot") == frozenset()


def test_a_turn_off_goes_through_when_the_security_log_cannot_take_it(
    monkeypatch, tmp_path
) -> None:
    from kiro_crew.dashboard import page_summaries

    app, digest, path, log = _toggle_world(monkeypatch, tmp_path, fails=False)
    assert _summary_on(app, {"digest": digest})[0] == 200
    log.fails = True
    assert _summary_on(app, {"digest": digest, "on": False}) == (200, {"ok": True})
    assert page_summaries.turned_on("ada-bot") == frozenset()


def test_the_state_read_answers_an_error_when_the_yes_list_cannot_be_read(
    monkeypatch, tmp_path
) -> None:
    """Never "off" for a list it cannot read: the bar shows its read error there, and its
    refresh rows and button stay."""
    from kiro_crew.dashboard import page_summaries

    _wire(monkeypatch)
    path = tmp_path / "on.json"
    path.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(page_summaries, "_yes_path", lambda _slug: path)
    package = {"model": {"types": {}}, "summaries": [_ON_SUMMARY]}
    monkeypatch.setattr(route, "_package", lambda _slug: package)

    async def rows(*_a: Any) -> list[dict[str, Any]]:
        return [{"type": "ci", "at": None}]

    monkeypatch.setattr(route, "_sources_of", rows)
    status, body = _read({"state": SimpleNamespace(crons=_Crons())})
    # The refresh rows stay: only the summary rows give way to the read error.
    assert status == 200 and [row["type"] for row in body["sources"]] == ["ci"]
    assert body["summaries"] == [] and body["summaries_unreadable"] is True


def test_one_state_read_describes_one_page_version(monkeypatch, tmp_path) -> None:
    """The rows, the summaries, their digests and their labels come from ONE read of the
    page in force: an apply landing between two reads must not pair one version's
    summary with another's sources or labels."""
    from kiro_crew.dashboard import page_summaries

    _wire(monkeypatch)
    monkeypatch.setattr(page_summaries, "_yes_path", lambda _slug: tmp_path / "on.json")
    old = {
        "model": {
            "types": {"ci": {"label": "CI", "source": {"fold": "custom", "path": "latest.ci"}}}
        },
        "summaries": [_ON_SUMMARY],
    }
    new = {"model": {"types": {}}, "summaries": [{**_ON_SUMMARY, "prompt": "Say it shorter."}]}
    versions = iter([old, new, new])
    monkeypatch.setattr(route, "_package", lambda _slug: next(versions))
    monkeypatch.setattr(
        page_summaries, "applied_summaries", lambda _slug: pytest.fail("a second page read")
    )
    seen: list[Any] = []

    async def rows(_request: Any, _slug: str, _member: str, package: Any) -> list[Any]:
        seen.append(package)
        return [{"type": "ci", "at": None}]

    monkeypatch.setattr(route, "_sources_of", rows)
    status, body = _read({"state": SimpleNamespace(crons=_Crons())})
    assert status == 200 and seen == [old]
    [row] = body["summaries"]
    assert row["digest"] == page_summaries.definition_digest(_ON_SUMMARY)
    assert row["from"] == ["CI"]

"""A Bot's Heartbeat runs its page's own refresh scripts (dashboard.page_refresh)."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import Any
from unittest.mock import patch

import pytest

from kiro_crew.dashboard import page_refresh
from kiro_crew.testing.links import make_dir_link


@pytest.fixture(autouse=True)
def _recording_on(_floor_monkeypatch):
    """The suite runs with the crew log off; these tests are about a page that can
    record, and the ones about a switch that is off set it themselves."""
    _floor_monkeypatch.setattr(page_refresh, "recording_off", lambda: "")


_REAL_NO_SUCH_BOT = page_refresh._no_such_bot


@pytest.fixture(autouse=True)
def _bots_exist(_floor_monkeypatch):
    """The test home's roster holds none of these tests' Bots; the test about a job
    naming no Bot puts the real check back."""
    _floor_monkeypatch.setattr(page_refresh, "_no_such_bot", lambda _slug: False)


@dataclass
class _Job:
    id: str
    managed_by: str = ""
    member_id: str = "ada"
    script: str = "crons/ci.py:poll"
    enabled: bool = True


class _Crons:
    def __init__(self, jobs: list[_Job], busy: frozenset[str] = frozenset()) -> None:
        self.jobs = jobs
        self.busy = busy
        self.started: list[str] = []

    async def list_jobs_async(self, **_kw: Any) -> list[_Job]:
        return self.jobs

    def trigger_run(self, job_id: str, refusal: list[str] | None = None) -> bool:
        if job_id in self.busy:
            if refusal is not None:
                refusal.append("running")
            return False
        self.started.append(job_id)
        return True


def test_only_the_pages_own_enabled_refresh_scripts_run(monkeypatch) -> None:
    monkeypatch.setattr(page_refresh, "run_refusal", lambda _job: None)
    own = page_refresh.managed_key("ada-bot", "ci")
    crons = _Crons(
        [
            _Job("a1", managed_by=own),
            _Job("a2", managed_by=page_refresh.managed_key("ada-bot", "tickets")),
            _Job("user", managed_by=""),  # the user's own poll keeps its schedule
            _Job("other", managed_by=page_refresh.managed_key("bob-bot", "ci")),
            _Job("off", managed_by=own, enabled=False),
            _Job("msg", managed_by=own, script=""),
            _Job("resolved-id", managed_by=own, member_id="id-ada"),
            _Job("busy", managed_by=own),
        ],
        busy=frozenset({"busy"}),
    )
    # Matched by key: the store's resolved member id is not the Bot's name.
    assert asyncio.run(page_refresh.run_page_refresh(crons, "ada-bot", "ada")) == 3
    assert crons.started == ["a1", "a2", "resolved-id"]


def test_no_cron_service_or_an_unreadable_list_starts_nothing() -> None:
    assert asyncio.run(page_refresh.run_page_refresh(None, "ada-bot", "ada")) == 0

    class _Broken:
        async def list_jobs_async(self, **_kw: Any) -> Any:
            raise OSError("store unreadable")

    assert asyncio.run(page_refresh.run_page_refresh(_Broken(), "ada-bot", "ada")) == 0


# ── sync: the cron store follows the applied version ──


@dataclass
class _Schedule:
    kind: str = "every"
    every_secs: int | None = None


@dataclass
class _StoredJob:
    id: str
    managed_by: str
    script: str
    member_id: str
    schedule: _Schedule
    enabled: bool = True


class _Store:
    """The slice of CronService ``sync`` uses, over a list."""

    def __init__(self) -> None:
        self.jobs: list[_StoredJob] = []
        self.n = 0
        self.removed: list[str] = []

    def raise_if_store_unreadable(self) -> None:
        return None

    async def report_changed_script_async(self, _job_ids: list[str], _reason: str) -> None:
        return None  # the denial is written; this fake tells no one

    async def list_jobs_async(self, include_disabled: bool = False, **_kw: Any) -> list[_StoredJob]:
        return list(self.jobs)

    async def remove_job_async(self, job_id: str, **_kw: Any) -> bool:
        self.removed.append(job_id)
        self.jobs = [j for j in self.jobs if j.id != job_id]
        return True

    async def enable_job_async(self, job_id: str, enabled: bool = True) -> bool:
        for job in self.jobs:
            if job.id == job_id:
                job.enabled = enabled
        return True

    async def update_job_async(self, job_id: str, **kw: Any) -> _StoredJob | None:
        for job in self.jobs:
            if job.id == job_id:
                job.schedule = _Schedule(every_secs=kw["every_secs"])
                return job
        return None

    async def add_managed_job_async(self, managed_by: str, **kw: Any) -> _StoredJob:
        assert not any(j.managed_by == managed_by for j in self.jobs), "duplicate key"
        self.n += 1
        job = _StoredJob(
            f"j{self.n}",
            managed_by,
            kw["script"],
            # The store keeps its own resolved id for the Bot, never the name it was given.
            f"id-{kw['member_id']}",
            _Schedule(every_secs=kw["every_secs"]),
            enabled=kw.get("enabled", True),
        )
        self.jobs.append(job)
        return job


_SRC = "def refresh(ctx):\n    ctx.crew_log_append('ci', {'ok': True})\n"


def _applied(monkeypatch, tmp_path, version: int, entries: list[dict[str, Any]]) -> None:
    monkeypatch.setattr(page_refresh, "applied_refresh", lambda _slug: (version, entries))
    monkeypatch.setattr(
        page_refresh, "scripts_dir", lambda slug: tmp_path / "crons" / "dashboard-refresh" / slug
    )


def _only_zed(monkeypatch) -> None:
    """A roster that holds one other Bot, whose own sync does nothing here."""

    async def no_sync(*_a: Any, **_k: Any) -> dict:
        return {}

    monkeypatch.setattr(page_refresh, "_roster", lambda: ({"zed-bot"}, {"zed-bot": "zed"}, True))
    monkeypatch.setattr(page_refresh, "sync", no_sync)


def test_sync_adds_one_job_per_entry_and_a_second_sync_adds_nothing(monkeypatch, tmp_path) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    assert asyncio.run(page_refresh.sync(store, "ada-bot", "ada")) == {
        "kept": 0,
        "added": 1,
        "removed": 0,
    }
    (job,) = store.jobs
    assert job.managed_by == page_refresh.managed_key("ada-bot", "ci")
    assert job.schedule.every_secs == 600
    assert job.script.startswith("~/.kiro/crew/crons/dashboard-refresh/ada-bot/")
    path = page_refresh._spec_file(job.script)
    assert path.name == page_refresh.script_path("ada-bot", _SRC).name and path.read_text() == _SRC
    # A restart (or a second apply of the same version) changes nothing.
    assert asyncio.run(page_refresh.sync(store, "ada-bot", "ada")) == {
        "kept": 1,
        "added": 0,
        "removed": 0,
    }
    assert [j.id for j in store.jobs] == ["j1"]


def test_a_new_version_keeps_an_unchanged_script_and_replaces_a_changed_one(
    monkeypatch, tmp_path
) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    # A layout-only edit: same script, new page version -> the same job, id and history.
    _applied(monkeypatch, tmp_path, 4, [{"type": "ci", "every_min": 10, "script": _SRC}])
    assert asyncio.run(page_refresh.sync(store, "ada-bot", "ada")) == {
        "kept": 1,
        "added": 0,
        "removed": 0,
    }
    assert [j.id for j in store.jobs] == ["j1"]
    # A changed script and interval: a new job and file, the old file gone.
    _applied(monkeypatch, tmp_path, 5, [{"type": "ci", "every_min": 30, "script": _SRC + "# v5\n"}])
    assert asyncio.run(page_refresh.sync(store, "ada-bot", "ada")) == {
        "kept": 0,
        "added": 1,
        "removed": 1,
    }
    (job,) = store.jobs
    assert job.schedule.every_secs == 1800
    left = list((tmp_path / "crons" / "dashboard-refresh" / "ada-bot").iterdir())
    assert [p.name for p in left] == [page_refresh._spec_file(job.script).name]
    assert left[0].read_text() == _SRC + "# v5\n"


def test_a_new_or_changed_script_waits_for_the_owner_and_an_unchanged_one_keeps_its_yes(
    monkeypatch, tmp_path
) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert store.jobs[0].enabled is False  # a Bot-written script does not run unapproved
    store.jobs[0].enabled = True  # the owner turns it on in Schedule
    _applied(monkeypatch, tmp_path, 4, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert store.jobs[0].id == "j1" and store.jobs[0].enabled is True
    _applied(
        monkeypatch, tmp_path, 5, [{"type": "ci", "every_min": 10, "script": _SRC + "# new\n"}]
    )
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    assert job.id == "j2" and job.enabled is False  # changed: asked again


def test_a_new_interval_alone_reschedules_the_job_in_place(monkeypatch, tmp_path) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    store.jobs[0].enabled = True  # the owner's yes
    _applied(monkeypatch, tmp_path, 4, [{"type": "ci", "every_min": 30, "script": _SRC}])
    assert asyncio.run(page_refresh.sync(store, "ada-bot", "ada")) == {
        "kept": 1,
        "added": 0,
        "removed": 0,
    }
    (job,) = store.jobs
    assert job.id == "j1" and job.enabled is True and job.schedule.every_secs == 1800


def test_cleanup_keeps_a_file_a_job_runs_under_another_spelling(monkeypatch, tmp_path) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    old = page_refresh._spec_file(store.jobs[0].script)
    # A case-insensitive disk: the ``CI_…`` file "already exists" as ``ci_…``.
    _applied(monkeypatch, tmp_path, 4, [{"type": "CI", "every_min": 10, "script": _SRC}])
    monkeypatch.setattr(page_refresh, "_write_scripts", lambda *_a: None)
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert old.exists()


def test_a_page_without_refresh_leaves_no_job_and_no_file(monkeypatch, tmp_path) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    _applied(monkeypatch, tmp_path, 5, [])  # a template adopted, or the page released
    assert asyncio.run(page_refresh.sync(store, "ada-bot", "ada")) == {
        "kept": 0,
        "added": 0,
        "removed": 1,
    }
    assert store.jobs == []
    assert list((tmp_path / "crons" / "dashboard-refresh" / "ada-bot").iterdir()) == []


def test_the_start_up_sync_removes_jobs_of_a_bot_that_is_gone(monkeypatch, tmp_path) -> None:
    store = _Store()
    store.jobs.append(
        _StoredJob(
            "old",
            page_refresh.managed_key("gone-bot", "ci"),
            "x:refresh",
            "gone",
            _Schedule(every_secs=600),
        )
    )
    monkeypatch.setattr(page_refresh, "_roster", lambda: ({"ada-bot"}, {"ada-bot": "ada"}, True))
    _applied(monkeypatch, tmp_path, 1, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync_all(store))
    assert store.removed == ["old"]
    assert [j.managed_by for j in store.jobs] == [page_refresh.managed_key("ada-bot", "ci")]


_DIGEST_NAME = "a" * 64 + ".py"


def _home(monkeypatch, tmp_path):
    """A data home whose refresh root exists, and a folder outside it with a script."""
    from kiro_crew.config import paths

    home = tmp_path / "home"
    (home / "crons" / "dashboard-refresh").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / _DIGEST_NAME).write_text("x")
    monkeypatch.setattr(paths, "config_dir", lambda: home)
    return home, outside


@pytest.mark.parametrize(
    "slug_of",
    [
        lambda outside: str(outside),  # an absolute path
        lambda outside: "../../../outside",  # parent steps
        lambda outside: "..%2F..%2Foutside",  # an encoded separator
        lambda outside: "a/b",
    ],
)
def test_the_start_up_sweep_leaves_a_malformed_key_alone(monkeypatch, tmp_path, slug_of) -> None:
    _home_dir, outside = _home(monkeypatch, tmp_path)
    store = _Store()
    managed = page_refresh.MANAGED_PREFIX + slug_of(outside) + ":ci"
    store.jobs.append(_StoredJob("bad", managed, "x:refresh", "gone", _Schedule(every_secs=600)))
    _only_zed(monkeypatch)
    asyncio.run(page_refresh.sync_all(store))
    assert store.removed == [] and [j.id for j in store.jobs] == ["bad"]
    assert (outside / _DIGEST_NAME).is_file()


@pytest.mark.parametrize("bad", ["/abs/path", "..", "a/b", "a%2Fb", ""])
def test_remove_scripts_refuses_a_slug_outside_the_root(monkeypatch, tmp_path, bad) -> None:
    _home_dir, outside = _home(monkeypatch, tmp_path)
    page_refresh.remove_scripts(str(outside) if bad == "/abs/path" else bad)
    assert (outside / _DIGEST_NAME).is_file()
    with pytest.raises(ValueError):
        page_refresh.scripts_dir(str(outside) if bad == "/abs/path" else bad)


def test_remove_scripts_does_not_follow_a_linked_bot_folder(monkeypatch, tmp_path) -> None:
    home, outside = _home(monkeypatch, tmp_path)
    make_dir_link(home / "crons" / "dashboard-refresh" / "ada-bot", outside)
    page_refresh.remove_scripts("ada-bot")
    assert (outside / _DIGEST_NAME).is_file()


def test_a_well_formed_key_parses_and_a_malformed_one_does_not() -> None:
    assert page_refresh.parse_managed_key("dashboard-refresh:ada-bot:ci") == ("ada-bot", "ci")
    for bad in (
        "dashboard-refresh:ada-bot",
        "dashboard-refresh:../x:ci",
        "dashboard-refresh::ci",
        "dashboard-refresh:ada-bot:c i",
        "goal-daily:ada-bot",
        7,
    ):
        assert page_refresh.parse_managed_key(bad) is None


def test_a_roster_bot_whose_dm_was_never_opened_keeps_its_jobs_across_a_restart(
    monkeypatch, tmp_path
) -> None:
    """The roster, not a DM binding, says a Bot exists: a Bot whose page was applied
    before anyone opened its DM keeps its approved job, its on state, its history and
    its file when the gateway starts again."""
    from types import SimpleNamespace

    from kiro_crew import member_records
    from kiro_crew import members as members_mod
    from kiro_crew.config import loader

    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled = True  # the owner's yes
    job.last_status = "ok"  # type: ignore[attr-defined]  # its history
    path = page_refresh._spec_file(job.script)
    (tmp_path / "bindings").mkdir()
    monkeypatch.setattr(member_records, "records_dir", lambda _name: tmp_path / "bindings")
    cfg = SimpleNamespace(agents={"ada": object()}, degraded_sections=set())
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(members_mod, "member_slug", lambda name, _cfg: f"{name}-bot")
    asyncio.run(page_refresh.sync_all(store))  # the restart
    assert store.removed == [] and store.jobs == [job]
    assert job.enabled is True and job.last_status == "ok"  # type: ignore[attr-defined]
    assert path.read_text() == _SRC


def test_a_slug_two_crews_derive_is_kept_but_never_synced(monkeypatch, tmp_path) -> None:
    """``Oncall`` and ``oncall`` derive one slug: the page is served to neither
    (``dashboard_slug_ambiguous``), so no job is made for either name, and the slug is
    still claimed, so its jobs are kept."""
    from types import SimpleNamespace

    from kiro_crew import members as members_mod
    from kiro_crew.config import loader

    store = _Store()
    store.jobs.append(
        _StoredJob(
            "kept",
            page_refresh.managed_key("oncall-bot", "ci"),
            "x:refresh",
            "id-oncall",
            _Schedule(every_secs=600),
        )
    )
    _applied(monkeypatch, tmp_path, 3, [{"type": "tickets", "every_min": 10, "script": _SRC}])
    cfg = SimpleNamespace(
        agents={"Oncall": object(), "oncall": object(), "ada": object()},
        degraded_sections=set(),
    )
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(members_mod, "member_slug", lambda name, _cfg: f"{name.lower()}-bot")
    synced: list[str] = []

    async def fake_sync(_crons: Any, slug: str, member: str, _label: str = "") -> dict:
        synced.append(member)
        return {}

    monkeypatch.setattr(page_refresh, "sync", fake_sync)
    asyncio.run(page_refresh.sync_all(store))
    assert synced == ["ada"]
    assert [j.id for j in store.jobs] == ["kept"] and store.removed == []


def test_the_start_up_sweep_keeps_a_bot_bound_since_its_snapshot(monkeypatch, tmp_path) -> None:
    store = _Store()
    store.jobs.append(
        _StoredJob(
            "fresh",
            page_refresh.managed_key("new-bot", "ci"),
            "x:refresh",
            "new",
            _Schedule(every_secs=600),
        )
    )
    # The first look sees no such crew; by the time the sweep acts, it is made.
    later = ({"zed-bot", "new-bot"}, {"zed-bot": "zed", "new-bot": "new"}, True)
    views = iter([({"zed-bot"}, {"zed-bot": "zed"}, True), later])
    monkeypatch.setattr(page_refresh, "_roster", lambda: next(views, later))
    removed_files: list[str] = []
    monkeypatch.setattr(page_refresh, "remove_scripts", removed_files.append)
    asyncio.run(page_refresh.sync_all(store))
    assert store.removed == [] and removed_files == []
    assert [j.id for j in store.jobs] == ["fresh"]


def test_the_start_up_sweep_stops_the_runs_it_removed_when_a_later_removal_fails(
    monkeypatch, tmp_path
) -> None:
    from kiro_crew.cron_service import removed_runs

    store = _Store()
    for job_id, bot in (("old1", "gone-a"), ("old2", "gone-b")):
        store.jobs.append(
            _StoredJob(
                job_id,
                page_refresh.managed_key(bot, "ci"),
                "x:refresh",
                "gone",
                _Schedule(every_secs=600),
            )
        )
    real_remove = store.remove_job_async

    async def remove(job_id, **kw):
        if job_id == "old2":
            raise RuntimeError("cron store busy")
        return await real_remove(job_id, **kw)

    stopped: list[list[str]] = []

    async def end(_crons, ids):
        stopped.append(list(ids))

    monkeypatch.setattr(store, "remove_job_async", remove)
    monkeypatch.setattr(removed_runs, "end_removed_runs", end)
    _only_zed(monkeypatch)
    asyncio.run(page_refresh.sync_all(store))  # logged, and the sweep goes on
    assert stopped == [["old1"]]
    assert [j.id for j in store.jobs] == ["old2"]


def test_a_paused_job_stays_paused_with_its_history(monkeypatch, tmp_path) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    store.jobs[0].enabled = False  # the person, or the cron service's auto-pause
    assert asyncio.run(page_refresh.sync(store, "ada-bot", "ada")) == {
        "kept": 1,
        "added": 0,
        "removed": 0,
    }
    assert store.jobs[0].id == "j1" and store.jobs[0].enabled is False


def test_two_syncs_install_the_newer_version_whatever_order_they_resume_in(
    monkeypatch, tmp_path
) -> None:
    store = _Store()
    current = {"v": 3}
    entries = {
        3: [{"type": "ci", "every_min": 10, "script": _SRC}],
        4: [{"type": "tickets", "every_min": 10, "script": _SRC}],
    }
    monkeypatch.setattr(
        page_refresh, "applied_refresh", lambda _slug: (current["v"], entries[current["v"]])
    )
    monkeypatch.setattr(
        page_refresh, "scripts_dir", lambda slug: tmp_path / "crons" / "dashboard-refresh" / slug
    )

    async def both() -> None:
        first = asyncio.ensure_future(page_refresh.sync(store, "ada-bot", "ada"))
        await asyncio.sleep(0)
        current["v"] = 4  # a second transition commits while the first sync waits
        await asyncio.gather(first, page_refresh.sync(store, "ada-bot", "ada"))

    asyncio.run(both())
    assert [j.managed_by for j in store.jobs] == [page_refresh.managed_key("ada-bot", "tickets")]


class _FiringStore(_Store):
    """``_Store`` with the cron service's changed-script report: the denial on every
    enabled job of the file, then one alert deduplicated by the job's failure hash, as
    the gateway's alert is. Any dispatch fails the test: a report starts nothing."""

    def __init__(self) -> None:
        super().__init__()
        self.alerts: list[str] = []
        self.reports: list[tuple[list[str], str]] = []

    def trigger_run(self, *_a: Any, **_k: Any) -> bool:
        raise AssertionError("a changed script is reported, never dispatched")

    async def report_changed_script_async(self, job_ids: list[str], reason: str) -> None:
        states = [page_refresh._file_state(j.script)[0] for j in self.jobs if j.id in job_ids]
        assert "intact" not in states, "reported after the approved bytes went back"
        self.reports.append((list(job_ids), reason))
        hit = [j for j in self.jobs if j.id in job_ids and j.enabled]
        for job in hit:
            job.last_status, job.last_error = "error", reason
        if hit and getattr(hit[0], "last_failure_hash", "") != reason:
            hit[0].last_failure_hash = reason
            self.alerts.append(hit[0].id)


def _approved_then_changed(monkeypatch, tmp_path, *, body: Any = None) -> tuple[_FiringStore, Any]:
    store = _FiringStore()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled, job.last_status, job.last_error = True, "ok", ""
    path = page_refresh._spec_file(job.script)
    if isinstance(body, bytes):
        path.write_bytes(body)
    else:
        path.write_text(body or "def refresh(ctx):\n    pass  # edited\n")
    monkeypatch.setattr(page_refresh, "_roster", lambda: ({"ada-bot"}, {"ada-bot": "ada"}, True))
    return store, job


def test_the_cron_service_writes_the_denial_first_and_alerts_once(tmp_path) -> None:
    """Under the store lock: the denial on every enabled job of the file; after it,
    one alert; then its dedup hash saved, so a second report of the same change on
    the same job is not sent (the gateway's alert dedups on it). Nothing runs."""
    from kiro_crew.cron import CronService

    svc = CronService(base_dir=tmp_path)
    svc._load()
    a = svc.add_job(name="a", message="m", every_secs=600)
    b = svc.add_job(name="b", message="m", every_secs=600)
    off = svc.add_job(name="off", message="m", every_secs=600)
    svc.enable_job(off.id, False)
    told: list[str] = []

    async def alert(job: Any, reason: str) -> None:
        fresh = CronService(base_dir=tmp_path)
        fresh._load()
        assert fresh.get_job(job.id).last_error == reason  # written before the alert
        if job.last_failure_hash != "h":
            told.append(job.id)
            job.last_failure_hash = "h"

    svc.set_changed_script_alert(alert)

    async def report_twice() -> None:
        for _ in range(2):
            await svc.report_changed_script_async([a.id, b.id, off.id], "Error: changed")
            await asyncio.gather(*svc._timeout_alerts)  # the alert runs off the caller

    asyncio.run(report_twice())
    fresh = CronService(base_dir=tmp_path)
    fresh._load()
    assert told == [a.id]
    assert [fresh.get_job(j).last_error for j in (a.id, b.id)] == ["Error: changed"] * 2
    assert fresh.get_job(off.id).last_error is None and fresh.get_job(a.id).last_failure_hash == "h"


def test_overlapping_reports_of_one_job_send_one_alert(tmp_path) -> None:
    from kiro_crew.cron import CronService

    svc = CronService(base_dir=tmp_path)
    svc._load()
    job = svc.add_job(name="a", message="m", every_secs=600)
    sent: list[str] = []
    gate = asyncio.Event()

    async def slow_alert(told: Any, _reason: str) -> None:
        sent.append(told.id)
        await gate.wait()  # the first delivery is still open

    svc.set_changed_script_alert(slow_alert)

    async def both() -> None:
        await svc.report_changed_script_async([job.id], "Error: changed")
        await asyncio.sleep(0)
        await svc.report_changed_script_async([job.id], "Error: changed")
        gate.set()
        await asyncio.gather(*svc._timeout_alerts)

    asyncio.run(both())
    assert sent == [job.id]


def test_a_late_alert_keeps_no_hash_over_a_newer_outcome(tmp_path) -> None:
    from kiro_crew.cron import CronService

    svc = CronService(base_dir=tmp_path)
    svc._load()
    job = svc.add_job(name="a", message="m", every_secs=600)

    async def alert(told: Any, _reason: str) -> None:
        told.last_failure_hash = "denial"
        # A repair and a successful run land before the alert's hash is kept.
        with svc._file_lock():
            svc._sync_for_write()
            (stored,) = [j for j in svc._jobs if j.id == told.id]
            stored.last_status, stored.last_error, stored.last_failure_hash = "ok", None, ""
            svc._save()

    svc.set_changed_script_alert(alert)

    async def report() -> None:
        await svc.report_changed_script_async([job.id], "Error: changed")
        await asyncio.gather(*svc._timeout_alerts)

    asyncio.run(report())
    fresh = CronService(base_dir=tmp_path)
    fresh._load()
    assert fresh.get_job(job.id).last_failure_hash == ""


def test_a_heartbeat_then_a_restart_tell_one_changed_script_once(monkeypatch, tmp_path) -> None:
    """The Heartbeat finds the change and tells it; the restart's sync finds the same
    change, the hash holds the second alert back, and the file is repaired."""
    store, job = _approved_then_changed(monkeypatch, tmp_path)
    assert asyncio.run(page_refresh.run_page_refresh(store, "ada-bot", "ada")) == 0
    asyncio.run(page_refresh.sync_all(store))
    assert store.alerts == [job.id] and job.last_error == page_refresh.TAMPERED_ERROR
    assert page_refresh.script_intact(job.script) and job.enabled is False


def test_a_start_up_sync_tells_a_changed_script_before_it_repairs_it(monkeypatch, tmp_path) -> None:
    store, job = _approved_then_changed(monkeypatch, tmp_path)
    asyncio.run(page_refresh.sync_all(store))
    assert store.alerts == [job.id] and store.reports == [([job.id], page_refresh.TAMPERED_ERROR)]
    assert page_refresh.script_intact(job.script) and job.enabled is False


def test_a_missing_file_is_refused_on_its_own_reason_and_no_alert(monkeypatch, tmp_path) -> None:
    store, job = _approved_then_changed(monkeypatch, tmp_path)
    page_refresh._spec_file(job.script).unlink()
    assert page_refresh.run_refusal(job) == page_refresh.MISSING_ERROR
    asyncio.run(page_refresh.sync_all(store))
    assert store.alerts == [] and page_refresh.script_intact(job.script)


def test_a_missing_file_does_not_hide_a_later_change(monkeypatch, tmp_path) -> None:
    store, job = _approved_then_changed(monkeypatch, tmp_path)
    job.last_status, job.last_error = "error", page_refresh.MISSING_ERROR
    job.last_failure_hash = page_refresh.MISSING_ERROR  # its own hash, apart
    asyncio.run(page_refresh.sync_all(store))
    assert store.alerts == [job.id]


def test_two_types_on_one_changed_file_get_one_alert(monkeypatch, tmp_path) -> None:
    store = _FiringStore()
    entries = [
        {"type": "ci", "every_min": 10, "script": _SRC},
        {"type": "deploys", "every_min": 10, "script": _SRC},
    ]
    _applied(monkeypatch, tmp_path, 3, entries)
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    for job in store.jobs:
        job.enabled = True
    page_refresh._spec_file(store.jobs[0].script).write_text("def refresh(ctx):\n    pass\n")
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert len(store.reports) == 1 and sorted(store.reports[0][0]) == sorted(
        j.id for j in store.jobs
    )
    assert len(store.alerts) == 1


def test_a_file_over_the_cap_is_a_change(monkeypatch, tmp_path) -> None:
    from kiro_crew.artifact_store.dashboard_refresh import MAX_SCRIPT_BYTES

    store, job = _approved_then_changed(monkeypatch, tmp_path, body=b"#" * (MAX_SCRIPT_BYTES + 1))
    assert page_refresh.script_changed(job)
    assert page_refresh.run_refusal(job) == page_refresh.TAMPERED_ERROR
    asyncio.run(page_refresh.sync_all(store))
    assert store.alerts == [job.id]


def test_a_renamed_type_over_a_changed_file_is_told_without_a_run(monkeypatch, tmp_path) -> None:
    """A run would answer RETIRED before it read the bytes; the report reads them."""
    store, job = _approved_then_changed(monkeypatch, tmp_path)
    _applied(monkeypatch, tmp_path, 4, [{"type": "checks", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert store.alerts == [job.id]


def test_one_heartbeat_tells_two_types_on_one_changed_file_once(monkeypatch, tmp_path) -> None:
    store = _FiringStore()
    entries = [
        {"type": "ci", "every_min": 10, "script": _SRC},
        {"type": "deploys", "every_min": 10, "script": _SRC},
    ]
    _applied(monkeypatch, tmp_path, 3, entries)
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    for job in store.jobs:
        job.enabled = True
    page_refresh._spec_file(store.jobs[0].script).write_text("def refresh(ctx):\n    pass\n")
    asyncio.run(page_refresh.run_page_refresh(store, "ada-bot", "ada"))
    assert len(store.reports) == 1 and len(store.reports[0][0]) == 2 and len(store.alerts) == 1


def test_a_heartbeat_reports_from_the_read_that_decided_it(monkeypatch, tmp_path) -> None:
    """The file is put back between the gate's read and the report: still told."""
    store, job = _approved_then_changed(monkeypatch, tmp_path)
    monkeypatch.setattr(page_refresh, "script_changed", lambda _job: False)
    asyncio.run(page_refresh.run_page_refresh(store, "ada-bot", "ada"))
    assert store.alerts == [job.id]


def test_a_denial_that_could_not_be_written_leaves_the_file_unrepaired(
    monkeypatch, tmp_path
) -> None:
    store, job = _approved_then_changed(monkeypatch, tmp_path)

    async def busy(_job_ids: list[str], _reason: str) -> None:
        raise RuntimeError("the cron store is busy")

    monkeypatch.setattr(store, "report_changed_script_async", busy)
    asyncio.run(page_refresh.sync_all(store))
    assert page_refresh.script_changed(job) and job.enabled is True  # evidence kept


def test_a_new_version_the_bot_applies_is_not_a_changed_script(monkeypatch, tmp_path) -> None:
    store, job = _approved_then_changed(monkeypatch, tmp_path)
    page_refresh._spec_file(job.script).write_bytes(
        _SRC.encode("utf-8")
    )  # the approved bytes, intact
    newer = _SRC + "# v2\n"
    _applied(monkeypatch, tmp_path, 4, [{"type": "ci", "every_min": 10, "script": newer}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert store.reports == [] and store.alerts == []


def test_an_unreadable_store_stops_the_sync_before_any_file_goes(monkeypatch, tmp_path) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    folder = tmp_path / "crons" / "dashboard-refresh" / "ada-bot"
    before = sorted(p.name for p in folder.iterdir())

    def unreadable() -> None:
        raise OSError("crons.json does not parse")

    store.raise_if_store_unreadable = unreadable  # type: ignore[method-assign]
    _applied(monkeypatch, tmp_path, 4, [])  # a template adopted
    with pytest.raises(OSError):
        asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert sorted(p.name for p in folder.iterdir()) == before
    assert len(store.jobs) == 1


def test_a_roster_with_a_crew_that_does_not_resolve_removes_no_job(monkeypatch, tmp_path) -> None:
    store = _Store()
    store.jobs.append(
        _StoredJob(
            "kept",
            page_refresh.managed_key("bea-bot", "ci"),
            "x:refresh",
            "id-bea",
            _Schedule(every_secs=600),
        )
    )
    # bea-bot's crew is in the roster but its identity does not resolve right now.
    monkeypatch.setattr(page_refresh, "_roster", lambda: ({"ada-bot"}, {"ada-bot": "ada"}, False))
    asyncio.run(page_refresh.sync_all(store))
    assert [j.id for j in store.jobs] == ["kept"] and store.removed == []


def test_a_gone_bots_failed_removal_still_lets_the_live_bots_sync(monkeypatch, tmp_path) -> None:
    store = _Store()
    store.jobs.append(
        _StoredJob(
            "stray",
            page_refresh.managed_key("gone-bot", "ci"),
            "x:refresh",
            "id-gone",
            _Schedule(every_secs=600),
        )
    )

    async def refuse(job_id: str, **_kw: Any) -> bool:
        raise OSError("crons.json is locked")

    store.remove_job_async = refuse  # type: ignore[method-assign]
    synced: list[str] = []

    async def fake_sync(_crons: Any, slug: str, member: str, _label: str = "") -> dict:
        synced.append(slug)
        return {}

    monkeypatch.setattr(page_refresh, "_roster", lambda: ({"ada-bot"}, {"ada-bot": "ada"}, True))
    monkeypatch.setattr(page_refresh, "sync", fake_sync)
    asyncio.run(page_refresh.sync_all(store))
    assert synced == ["ada-bot"]
    assert [j.id for j in store.jobs] == ["stray"]


@pytest.mark.parametrize("roster", [None, ({}, True)], ids=["unreadable", "empty"])
def test_a_roster_that_cannot_show_a_bot_gone_removes_no_job(monkeypatch, roster) -> None:
    """A config that cannot be read whole, or reads with no crews at all (the loader
    reads an ``agents`` value that is not an object so), proves no Bot gone."""
    from kiro_crew import member_roster

    store = _Store()
    store.jobs.append(
        _StoredJob(
            "kept",
            page_refresh.managed_key("bea-bot", "ci"),
            "x:refresh",
            "id-bea",
            _Schedule(every_secs=600),
        )
    )
    monkeypatch.setattr(member_roster, "roster_slugs", lambda: roster)
    asyncio.run(page_refresh.sync_all(store))
    assert [j.id for j in store.jobs] == ["kept"] and store.removed == []


def test_a_crew_whose_identity_does_not_resolve_makes_the_roster_unsure(monkeypatch) -> None:
    from types import SimpleNamespace

    from kiro_crew import member_roster
    from kiro_crew import members as members_mod
    from kiro_crew.config import loader

    def slug_of(name: str, _cfg: Any) -> str:
        if name == "bea":
            raise ValueError("member_id does not resolve")
        return f"{name}-bot"

    cfg = SimpleNamespace(agents={"ada": object(), "bea": object()}, degraded_sections=set())
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(members_mod, "member_slug", slug_of)
    assert member_roster.roster_slugs() == ({"ada-bot": ["ada"]}, False)
    assert page_refresh._roster() == ({"ada-bot"}, {"ada-bot": "ada"}, False)


@pytest.mark.parametrize(
    "marks",
    [
        {"degraded_sections": {"agents"}},  # a malformed crew row was dropped
        {"_config_layer_unread": True},  # a config layer is a dangling link
        {"_overlay_unreadable": True},
    ],
    ids=["agents-repaired", "layer-unread", "overlay-unreadable"],
)
def test_a_roster_that_may_miss_a_crew_is_unsure_for_the_sweep_and_the_delete(
    monkeypatch, marks
) -> None:
    from types import SimpleNamespace

    from kiro_crew import member_roster
    from kiro_crew import members as members_mod
    from kiro_crew.config import loader

    cfg = SimpleNamespace(agents={"ada": object()}, **{"degraded_sections": set(), **marks})
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(members_mod, "member_slug", lambda name, _cfg: f"{name}-bot")
    assert member_roster.roster_slugs() == ({"ada-bot": ["ada"]}, False)
    from kiro_crew.dashboard.handlers import agents

    assert agents._member_slug_is_claimed("gone-bot") is True  # kept, not shown gone


def test_an_unreadable_pinned_page_changes_no_job(monkeypatch, tmp_path) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))

    def unreadable(_slug: str) -> Any:
        raise page_refresh.PageUnreadable("pin does not hash to its digest")

    monkeypatch.setattr(page_refresh, "applied_refresh", unreadable)
    with pytest.raises(page_refresh.PageUnreadable):
        asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert len(store.jobs) == 1 and store.removed == []


def test_the_bots_apply_reply_says_when_scripts_wait_or_did_not_reconcile() -> None:
    from kiro_crew import mcp_panel

    assert "OFF until the person turns it on" in mcp_panel._refresh_tail({"refresh": {"added": 2}})
    assert "NOT reconciled" in mcp_panel._refresh_tail({"refresh": {"error": "store busy"}})
    assert mcp_panel._refresh_tail({"refresh": {"kept": 1, "added": 0, "removed": 0}}) == ""


def test_a_refresh_file_that_is_gone_is_refused_before_its_path_is_resolved(
    monkeypatch, tmp_path
) -> None:
    """A missing file is a refusal (it reads as changed), never the resolver's error,
    which the runner would count toward the job's auto-pause."""
    from kiro_crew import mcp_cron_vet

    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled = True
    job.command = ""
    page_refresh._spec_file(job.script).unlink()

    def resolve(_spec: str, **_kw: Any) -> Any:
        raise FileNotFoundError("the script file is gone")

    monkeypatch.setattr(mcp_cron_vet, "_vet_app_owner_enabled", lambda _job: None)
    monkeypatch.setattr(mcp_cron_vet, "_vet_cron_capability_governance", lambda **_kw: None)
    monkeypatch.setattr(mcp_cron_vet, "_audit_fire_time_decision", lambda *_a: None)
    monkeypatch.setattr(mcp_cron_vet, "resolve_script_path", resolve)
    assert mcp_cron_vet.vet_job_at_fire_time(job) == page_refresh.MISSING_ERROR


@pytest.mark.parametrize("gone", [True, False], ids=["gone", "back-intact"])
def test_a_refresh_file_gone_after_its_check_is_refused_not_failed(
    monkeypatch, tmp_path, gone
) -> None:
    """Gone between ``run_refusal``'s read and the path's resolution: still a refusal.
    Back with its approved bytes by then: the resolver's error, no false alert."""
    from kiro_crew import mcp_cron_vet

    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled = True
    job.command = ""
    if gone:
        page_refresh._spec_file(job.script).unlink()

    def resolve(_spec: str, **_kw: Any) -> Any:
        raise FileNotFoundError("gone since the check")

    monkeypatch.setattr(page_refresh, "run_refusal", lambda _job: None)
    monkeypatch.setattr(mcp_cron_vet, "_vet_app_owner_enabled", lambda _job: None)
    monkeypatch.setattr(mcp_cron_vet, "_vet_cron_capability_governance", lambda **_kw: None)
    monkeypatch.setattr(mcp_cron_vet, "_audit_fire_time_decision", lambda *_a: None)
    monkeypatch.setattr(mcp_cron_vet, "resolve_script_path", resolve)
    if gone:
        assert mcp_cron_vet.vet_job_at_fire_time(job) == page_refresh.MISSING_ERROR
    else:
        with pytest.raises(FileNotFoundError):
            mcp_cron_vet.vet_job_at_fire_time(job)


@pytest.mark.parametrize(
    "error",
    [PermissionError("Script path blocked by security policy"), RuntimeError("Symlink loop")],
)
def test_a_refresh_link_the_resolver_refuses_is_refused_not_failed(
    monkeypatch, tmp_path, error
) -> None:
    """Swapped for a link outside the roots, or one that loops, after ``run_refusal``
    read it: the changed-script refusal, never an error the job is counted for."""
    from kiro_crew import mcp_cron_vet

    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled = True
    job.command = ""
    path = page_refresh._spec_file(job.script)
    outside = tmp_path / "elsewhere.py"
    outside.write_bytes(_SRC.encode("utf-8"))
    path.unlink()
    path.symlink_to(outside)

    def resolve(_spec: str, **_kw: Any) -> Any:
        raise error

    monkeypatch.setattr(page_refresh, "run_refusal", lambda _job: None)
    monkeypatch.setattr(mcp_cron_vet, "_vet_app_owner_enabled", lambda _job: None)
    monkeypatch.setattr(mcp_cron_vet, "_vet_cron_capability_governance", lambda **_kw: None)
    monkeypatch.setattr(mcp_cron_vet, "_audit_fire_time_decision", lambda *_a: None)
    monkeypatch.setattr(mcp_cron_vet, "resolve_script_path", resolve)
    assert mcp_cron_vet.vet_job_at_fire_time(job) == page_refresh.TAMPERED_ERROR


def test_a_repaired_job_a_new_type_replaces_is_not_also_counted_as_waiting(
    monkeypatch, tmp_path
) -> None:
    """``ci`` is renamed ``checks`` over the same script while ``ci``'s file is gone:
    the reply counts the one job Schedule holds, not the removed one as well."""
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    store.jobs[0].enabled = True
    page_refresh._spec_file(store.jobs[0].script).unlink()
    _applied(monkeypatch, tmp_path, 4, [{"type": "checks", "every_min": 10, "script": _SRC}])
    counts = asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert counts.get("turned_off", 0) + counts["added"] == len(store.jobs) == 1


def test_a_change_committed_inside_a_transition_waits_for_its_own_sync(
    monkeypatch, tmp_path
) -> None:
    """An apply holds the Bot's lock across its commit and sync, so a rollback that
    commits meanwhile is synced, and counted, under the rollback's own reply."""
    store = _Store()
    current = {"v": 3}
    entries = {3: [], 4: [{"type": "ci", "every_min": 10, "script": _SRC}]}
    monkeypatch.setattr(
        page_refresh, "applied_refresh", lambda _slug: (current["v"], entries[current["v"]])
    )
    monkeypatch.setattr(
        page_refresh, "scripts_dir", lambda slug: tmp_path / "crons" / "dashboard-refresh" / slug
    )

    async def apply() -> dict:
        async with page_refresh.transition("ada-bot"):
            await asyncio.sleep(0)  # the rollback below tries to commit here
            return await page_refresh.sync(store, "ada-bot", "ada", held=True)

    async def rollback() -> dict:
        async with page_refresh.transition("ada-bot"):
            current["v"] = 4
            return await page_refresh.sync(store, "ada-bot", "ada", held=True)

    async def both() -> list[dict]:
        return list(await asyncio.gather(apply(), rollback()))

    applied, rolled = asyncio.run(both())
    assert applied["added"] == 0 and rolled["added"] == 1


def test_an_apply_that_turns_a_swapped_job_off_says_it_waits(monkeypatch, tmp_path) -> None:
    from kiro_crew import mcp_panel

    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled = True
    page_refresh._spec_file(job.script).write_text("def refresh(ctx):\n    pass\n")
    counts = asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert counts["turned_off"] == 1 and store.jobs[0].enabled is False
    assert "OFF until the person turns it on" in mcp_panel._refresh_tail({"refresh": counts})


def test_a_file_changed_during_the_body_scan_is_the_changed_refusal(monkeypatch, tmp_path) -> None:
    from kiro_crew import mcp_cron_vet

    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled = True
    job.command = ""
    path = page_refresh._spec_file(job.script)

    def scan_meanwhile(_path: Any) -> str:
        path.unlink()  # gone between the refusal check and the body scan's read
        return "Error: the script could not be read"

    monkeypatch.setattr(mcp_cron_vet, "_vet_app_owner_enabled", lambda _job: None)
    monkeypatch.setattr(mcp_cron_vet, "_vet_cron_capability_governance", lambda **_kw: None)
    monkeypatch.setattr(mcp_cron_vet, "_audit_fire_time_decision", lambda *_a: None)
    monkeypatch.setattr(mcp_cron_vet, "resolve_script_path", lambda spec, **_kw: (spec, "refresh"))
    monkeypatch.setattr(mcp_cron_vet, "_vet_script_file", scan_meanwhile)
    # Gone, not changed: refused on its own reason, with no changed-script alert.
    assert mcp_cron_vet.vet_job_at_fire_time(job) == page_refresh.MISSING_ERROR


def test_a_file_changed_after_the_repair_read_is_not_written_back(monkeypatch, tmp_path) -> None:
    """One integrity read decides both the turn-off and the write-back: a file that
    changes after it stays for the launcher to refuse, with its job untouched."""
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled = True
    path = page_refresh._spec_file(job.script)
    real = page_refresh._swapped_specs

    def then_swap(slug: str, entries: Any) -> set[str]:
        found = real(slug, entries)
        path.write_text(_SRC + "import os\n")  # changed after the read
        return found

    monkeypatch.setattr(page_refresh, "_swapped_specs", then_swap)
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert path.read_text() == _SRC + "import os\n" and store.jobs[0].enabled is True
    assert page_refresh.script_refusal(store.jobs[0]) == page_refresh.TAMPERED_ERROR


def test_a_job_deleted_before_its_turn_off_is_added_again_off(monkeypatch, tmp_path) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled = True
    page_refresh._spec_file(job.script).unlink()

    async def gone(_job_id: str, _enabled: bool = True) -> bool:
        store.jobs = []  # deleted in Schedule meanwhile
        return False

    monkeypatch.setattr(store, "enable_job_async", gone)
    counts = asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert "turned_off" not in counts and counts["added"] == 1
    assert [j.enabled for j in store.jobs] == [False]


def test_a_removal_schedule_already_made_is_not_counted(monkeypatch, tmp_path) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))

    async def already_gone(_job_id: str, **_kw: Any) -> bool:
        return False

    monkeypatch.setattr(store, "remove_job_async", already_gone)
    _applied(monkeypatch, tmp_path, 4, [])
    assert asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))["removed"] == 0


def test_an_approved_script_edited_in_place_does_not_run(monkeypatch, tmp_path) -> None:
    from kiro_crew import mcp_cron_vet

    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled = True  # the owner's yes, to these bytes
    assert page_refresh.script_refusal(job) is None
    path = page_refresh._spec_file(job.script)
    path.write_text(_SRC + "import os\n")  # edited in place, name unchanged
    # Every run passes the fire-time gate: a scheduled run, a Heartbeat, a Run now.
    monkeypatch.setattr(mcp_cron_vet, "_vet_app_owner_enabled", lambda _job: None)
    monkeypatch.setattr(mcp_cron_vet, "_vet_cron_capability_governance", lambda **_kw: None)
    monkeypatch.setattr(mcp_cron_vet, "_vet_script_file", lambda _path: None)
    monkeypatch.setattr(mcp_cron_vet, "_audit_fire_time_decision", lambda *_a: None)
    monkeypatch.setattr(mcp_cron_vet, "resolve_script_path", lambda spec, **_kw: (spec, "refresh"))
    job.command = ""
    assert mcp_cron_vet.vet_job_at_fire_time(job) == page_refresh.TAMPERED_ERROR
    crons = _Crons([_Job(job.id, managed_by=job.managed_by, script=job.script)])
    assert asyncio.run(page_refresh.run_page_refresh(crons, "ada-bot", "ada")) == 0
    # Applying the page again writes the package's bytes back, and the job goes off:
    # the owner's yes may have been given to the edited file, never to these bytes.
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert path.read_text() == _SRC and page_refresh.script_refusal(job) is None
    assert store.jobs[0].enabled is False


def test_only_a_refresh_job_is_checked_against_its_name() -> None:
    other = _Job("user", managed_by="", script="crons/anything.py:poll")
    assert page_refresh.script_refusal(other) is None


def test_the_launcher_is_given_the_digest_a_refresh_file_name_holds(tmp_path) -> None:
    digest = "ab" * 32
    job = _Job(
        "j",
        managed_by=page_refresh.managed_key("ada-bot", "ci"),
        script=f"/x/ci_{digest}.py:refresh",
    )
    assert page_refresh.expected_digest(job) == digest
    assert page_refresh.expected_digest(_Job("user", script="crons/poll.py:run")) == ""


def test_a_link_on_the_scripts_path_is_never_followed(monkeypatch, tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / ("x_" + "0" * 64 + ".py")
    victim.write_text("keep me")
    (tmp_path / "crons" / "dashboard-refresh").mkdir(parents=True)
    make_dir_link(tmp_path / "crons" / "dashboard-refresh" / "ada-bot", outside)
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    with pytest.raises(OSError):
        asyncio.run(page_refresh.sync(_Store(), "ada-bot", "ada"))
    page_refresh.remove_scripts("ada-bot")
    assert [p.name for p in outside.iterdir()] == [victim.name]  # nothing written or deleted


def test_a_helper_kept_beside_the_scripts_is_never_deleted(monkeypatch, tmp_path) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    helper = tmp_path / "crons" / "dashboard-refresh" / "ada-bot" / "ci_helpers.py"
    helper.write_text("X = 1\n")
    _applied(monkeypatch, tmp_path, 4, [])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    page_refresh.remove_scripts("ada-bot")
    assert helper.exists()


def test_a_refresh_job_that_is_off_is_refused_at_dispatch() -> None:
    job = _Job("j", managed_by=page_refresh.managed_key("ada-bot", "ci"), enabled=False)
    assert page_refresh.run_refusal(job) == page_refresh.OFF_ERROR
    assert page_refresh.run_refusal(_Job("user", enabled=False)) is None  # Run now on a user cron


def test_a_spec_outside_crons_is_never_read(monkeypatch, tmp_path) -> None:
    _applied(monkeypatch, tmp_path, 3, [])
    body = _SRC.encode("utf-8")
    elsewhere = tmp_path / ("ci_" + __import__("hashlib").sha256(body).hexdigest() + ".py")
    elsewhere.write_bytes(body)
    assert page_refresh.script_intact(f"{elsewhere}:refresh") is False


def test_a_data_home_that_is_itself_a_link_still_gets_its_scripts(monkeypatch, tmp_path) -> None:
    real = tmp_path / "other-disk"
    (real / "crons").mkdir(parents=True)
    home = tmp_path / "home-link"
    make_dir_link(home, real)  # the owner's own layout, not an agent's plant
    monkeypatch.setattr(
        page_refresh,
        "applied_refresh",
        lambda _slug: (3, [{"type": "ci", "every_min": 10, "script": _SRC}]),
    )
    monkeypatch.setattr(
        page_refresh, "scripts_dir", lambda slug: home / "crons" / "dashboard-refresh" / slug
    )
    store = _Store()
    assert asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))["added"] == 1
    assert [p.name for p in (real / "crons" / "dashboard-refresh" / "ada-bot").iterdir()] == [
        page_refresh.script_path("ada-bot", _SRC).name
    ]


def test_a_jobs_spec_fits_the_cron_stores_cap_whatever_the_home(monkeypatch, tmp_path) -> None:
    deep = tmp_path / ("very-long-folder-name-" * 8)
    monkeypatch.setattr(
        page_refresh, "scripts_dir", lambda slug: deep / "crons" / "dashboard-refresh" / slug
    )
    spec = page_refresh.script_spec("b" * 64, _SRC)
    assert len(spec) <= 200 and len(str(deep)) > 200
    assert page_refresh._spec_file(spec) == page_refresh.script_path("b" * 64, _SRC)


def test_a_job_the_page_in_force_does_not_declare_is_refused(monkeypatch, tmp_path) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled = True
    assert page_refresh.run_refusal(job) is None
    # A rollback commits a page without it, and the sync that would remove it fails.
    _applied(monkeypatch, tmp_path, 4, [])
    assert page_refresh.run_refusal(job) == page_refresh.RETIRED_ERROR
    crons = _Crons([_Job(job.id, managed_by=job.managed_by, script=job.script)])
    assert asyncio.run(page_refresh.run_page_refresh(crons, "ada-bot", "ada")) == 0


def test_a_removal_that_fails_part_way_still_stops_the_runs_it_removed(
    monkeypatch, tmp_path
) -> None:
    from kiro_crew.cron_service import removed_runs

    store = _Store()
    two = [
        {"type": "ci", "every_min": 10, "script": _SRC},
        {"type": "deploys", "every_min": 10, "script": _SRC + "# d\n"},
    ]
    _applied(monkeypatch, tmp_path, 3, two)
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    first, second = (j.id for j in store.jobs)
    real_remove = store.remove_job_async

    async def remove(job_id, **kw):
        if job_id == second:
            raise RuntimeError("cron store busy")
        return await real_remove(job_id, **kw)

    stopped: list[list[str]] = []

    async def end(_crons, ids):
        stopped.append(list(ids))

    monkeypatch.setattr(store, "remove_job_async", remove)
    monkeypatch.setattr(removed_runs, "end_removed_runs", end)
    _applied(monkeypatch, tmp_path, 4, [])
    with pytest.raises(RuntimeError):
        asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert stopped == [[first]]


def test_a_failed_reschedule_after_a_removal_still_stops_the_removed_run(
    monkeypatch, tmp_path
) -> None:
    from kiro_crew.cron_service import removed_runs

    store = _Store()
    two = [
        {"type": "alarms", "every_min": 10, "script": _SRC + "# a\n"},
        {"type": "ci", "every_min": 10, "script": _SRC},
    ]
    _applied(monkeypatch, tmp_path, 3, two)
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    retired = next(j.id for j in store.jobs if j.managed_by.endswith(":alarms"))

    async def busy(_job_id, **_kw):
        raise RuntimeError("cron store busy")

    stopped: list[list[str]] = []

    async def end(_crons, ids):
        stopped.append(list(ids))

    # The new page drops `alarms` (removed first) and reschedules `ci`, which fails.
    store.jobs.sort(key=lambda j: j.managed_by)
    monkeypatch.setattr(store, "update_job_async", busy)
    monkeypatch.setattr(removed_runs, "end_removed_runs", end)
    _applied(monkeypatch, tmp_path, 4, [{"type": "ci", "every_min": 30, "script": _SRC}])
    with pytest.raises(RuntimeError):
        asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert stopped == [[retired]]


def test_a_job_deleted_during_the_reschedule_is_added_again(monkeypatch, tmp_path) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))

    async def gone(job_id, **_kw):
        store.jobs = [j for j in store.jobs if j.id != job_id]  # the owner deleted it
        return None

    monkeypatch.setattr(store, "update_job_async", gone)
    _applied(monkeypatch, tmp_path, 4, [{"type": "ci", "every_min": 30, "script": _SRC}])
    counts = asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert counts["kept"] == 0 and counts["added"] == 1
    assert [j.schedule.every_secs for j in store.jobs] == [1800]


def test_a_page_record_that_cannot_be_read_refuses_the_job_and_raises_nothing(
    monkeypatch, tmp_path
) -> None:
    from kiro_crew.dashboard_templates import instance as instance_store

    real_applied = page_refresh.applied_refresh
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled = True
    monkeypatch.setattr(page_refresh, "applied_refresh", real_applied)  # over a damaged record

    def damaged(_slug):
        raise instance_store.InstanceError("instance.json is not an object")

    monkeypatch.setattr(instance_store, "read", damaged)
    # Not "retired": no sync removes a job while the page cannot be read.
    assert page_refresh.run_refusal(job) == page_refresh.UNREADABLE_PAGE_ERROR
    crons = _Crons([_Job(job.id, managed_by=job.managed_by, script=job.script)])
    assert asyncio.run(page_refresh.run_page_refresh(crons, "ada-bot", "ada")) == 0


def test_a_refresh_check_that_raises_skips_the_job(monkeypatch) -> None:
    def broken(_job):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(page_refresh, "run_refusal", broken)
    own = page_refresh.managed_key("ada-bot", "ci")
    crons = _Crons([_Job("a1", managed_by=own)])
    assert asyncio.run(page_refresh.run_page_refresh(crons, "ada-bot", "ada")) == 0


def test_a_damaged_page_record_reads_as_unreadable_not_as_no_page(monkeypatch) -> None:
    """A record in the error state keeps the Bot's jobs: it is not "no package"."""
    from types import SimpleNamespace

    from kiro_crew.dashboard_templates import instance as instance_store

    damaged = SimpleNamespace(
        state=instance_store.STATE_ERROR,
        state_reason="written under another schema",
        package_slug="",
        package_digest="",
        instance_version=0,
    )
    monkeypatch.setattr(instance_store, "read", lambda _slug: damaged)
    with pytest.raises(page_refresh.PageUnreadable):
        page_refresh.applied_package("ada-bot")


def test_a_sync_that_fails_on_an_unreadable_store_leaves_no_job_on_unseen_bytes(
    monkeypatch, tmp_path
) -> None:
    """A store read failure stops the sync before the package's bytes return, and the
    retry turns the job off before writing them: no enabled job ever runs bytes the
    owner did not see."""
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    path = page_refresh._spec_file(job.script)
    swap = "def refresh(ctx):\n    pass\n"
    path.write_text(swap)  # the swap the owner reviewed and turned on
    job.enabled = True

    def unreadable() -> None:
        raise OSError("the cron store could not be read")

    monkeypatch.setattr(store, "raise_if_store_unreadable", unreadable)
    with pytest.raises(OSError):
        asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    # Nothing was written: the enabled job still holds the bytes its owner saw.
    assert path.read_text() == swap and store.jobs[0].enabled is True
    monkeypatch.setattr(store, "raise_if_store_unreadable", lambda: None)
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))  # the retry
    assert path.read_text() == _SRC and store.jobs[0].enabled is False


@pytest.mark.parametrize(
    "pointer",
    [{"slug": "ada-bot", "version": 2}, {"slug": "ada-bot", "version": 2, "digest": "short"}, "x"],
    ids=["no-digest", "bad-digest", "not-an-object"],
)
def test_a_malformed_page_pin_reads_as_unreadable_not_as_released(monkeypatch, pointer) -> None:
    """A pin that is not well formed is damage, not a template apply: the jobs stay."""
    from kiro_crew.dashboard_templates import instance as instance_store

    raw = {
        "schema": instance_store.SCHEMA_VERSION,
        "instance_version": 3,
        "template": {"id": "project-report", "version": 1},
        "package": pointer,
    }
    monkeypatch.setattr(instance_store, "_read_record", lambda _slug: raw)
    # The template copy itself is sound: only the pin is damaged.
    monkeypatch.setattr(instance_store, "_state_of", lambda *_a: (instance_store.STATE_LIVE, ""))
    with pytest.raises(page_refresh.PageUnreadable):
        page_refresh.applied_package("ada-bot")


def test_an_explicit_release_still_reads_as_no_package(monkeypatch) -> None:
    from kiro_crew.dashboard_templates import instance as instance_store

    raw = {
        "schema": instance_store.SCHEMA_VERSION,
        "instance_version": 3,
        "template": {"id": "project-report", "version": 1},
        "package": None,
    }
    monkeypatch.setattr(instance_store, "_read_record", lambda _slug: raw)
    monkeypatch.setattr(instance_store, "_state_of", lambda *_a: (instance_store.STATE_LIVE, ""))
    assert page_refresh.applied_package("ada-bot") == (3, None)


# ── A key under the prefix that does not parse is another installer's job ──

_FOREIGN = "dashboard-refresh:ada-bot:ci:nightly"


def _foreign_job(enabled: bool = True) -> _StoredJob:
    return _StoredJob(
        "theirs",
        _FOREIGN,
        "~/.kiro/crew/crons/nightly.py:main",
        "id-ada",
        _Schedule(every_secs=600),
        enabled=enabled,
    )


def test_a_foreign_key_under_the_prefix_survives_an_apply_and_a_start_up_sync(
    monkeypatch, tmp_path
) -> None:
    store = _Store()
    store.jobs.append(_foreign_job())
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    _applied(monkeypatch, tmp_path, 4, [])  # a template adopted: every page job goes
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    _only_zed(monkeypatch)  # the Bot is gone
    asyncio.run(page_refresh.sync_all(store))
    assert [j.id for j in store.jobs] == ["theirs"] and "theirs" not in store.removed


def test_a_foreign_key_under_the_prefix_is_not_listed_as_the_bots(monkeypatch) -> None:
    """``refresh_jobs`` is what a Bot delete takes as the Bot's."""
    store = _Store()
    store.jobs.append(_foreign_job())
    store.jobs.append(
        _StoredJob(
            "ours",
            page_refresh.managed_key("ada-bot", "ci"),
            "x:refresh",
            "id-ada",
            _Schedule(every_secs=600),
        )
    )
    assert [j.id for j in asyncio.run(page_refresh.refresh_jobs(store, "ada-bot"))] == ["ours"]


@pytest.mark.parametrize(
    "key",
    [
        _FOREIGN,
        "dashboard-refresh:",
        "dashboard-refresh:Not A Slug:ci",
        "dashboard-refresh:ada-bot:github__ci",
    ],
    ids=["extra-colon", "empty", "bad-slug", "app-separator"],
)
def test_a_broken_key_under_the_prefix_is_refused_never_run_as_an_ordinary_cron(key) -> None:
    """Everything under the prefix is a refresh job: one whose key names no page is
    refused at fire and claim, and no sync or delete takes it as a Bot's."""
    from kiro_crew import mcp_cron_vet

    job = _foreign_job()
    job.managed_by = key
    job.command = ""
    assert page_refresh.run_refusal(job) == page_refresh.MALFORMED_KEY_ERROR
    with (
        patch.object(mcp_cron_vet, "_vet_app_owner_enabled", lambda _job: None),
        patch.object(mcp_cron_vet, "_vet_cron_capability_governance", lambda **_kw: None),
        patch.object(mcp_cron_vet, "_audit_fire_time_decision", lambda *_a: None),
    ):
        assert mcp_cron_vet.vet_job_at_fire_time(job) == page_refresh.MALFORMED_KEY_ERROR
    assert page_refresh.job_owner(job) is None
    assert not page_refresh.is_refresh_job(job, "ada-bot")


@pytest.mark.parametrize(
    "command, script",
    [("echo hi", ""), ("", ""), ("echo hi", "~/.kiro/crew/crons/x.py:refresh")],
    ids=["command", "message", "command-and-script"],
)
def test_a_command_or_message_job_under_the_prefix_never_runs(command, script) -> None:
    """A refresh job is a page's script and nothing else, whatever kind the job is."""
    from kiro_crew import mcp_cron_vet

    job = _foreign_job()
    job.managed_by = page_refresh.managed_key("ada-bot", "ci")
    job.command = command
    job.script = script
    with (
        patch.object(mcp_cron_vet, "_vet_app_owner_enabled", lambda _job: None),
        patch.object(mcp_cron_vet, "_vet_cron_capability_governance", lambda **_kw: None),
        patch.object(mcp_cron_vet, "_audit_fire_time_decision", lambda *_a: None),
    ):
        assert mcp_cron_vet.vet_job_at_fire_time(job) == page_refresh.NOT_A_SCRIPT_ERROR


@pytest.mark.parametrize(
    "roster, refusal",
    [
        (({"zed-bot": ["zed"]}, True), page_refresh.MALFORMED_KEY_ERROR),
        (({"ada-bot": ["ada"]}, True), page_refresh.RETIRED_ERROR),
        (({"zed-bot": ["zed"]}, False), page_refresh.RETIRED_ERROR),
    ],
    ids=["unknown-bot", "known-bot-retired", "unsure-roster"],
)
def test_a_job_naming_no_bot_is_refused_as_naming_no_page(monkeypatch, roster, refusal) -> None:
    """A well-formed key for a Bot the roster does not hold names no page; a known Bot
    whose page dropped the script is retired, and so is one the roster cannot rule out."""
    from kiro_crew import member_roster

    job = _foreign_job()
    job.managed_by = page_refresh.managed_key("ada-bot", "ci")
    monkeypatch.setattr(member_roster, "roster_slugs", lambda: roster)
    monkeypatch.setattr(page_refresh, "_no_such_bot", _REAL_NO_SUCH_BOT)
    monkeypatch.setattr(page_refresh, "applied_refresh", lambda _slug: (3, []))
    assert page_refresh.run_refusal(job) == refusal


def _gated(job: Any) -> Any:
    from kiro_crew import mcp_cron_vet

    with (
        patch.object(mcp_cron_vet, "_vet_app_owner_enabled", lambda _job: None),
        patch.object(mcp_cron_vet, "_vet_cron_capability_governance", lambda **_kw: None),
        patch.object(mcp_cron_vet, "_audit_fire_time_decision", lambda *_a: None),
    ):
        return mcp_cron_vet.vet_job_at_fire_time(job)


@pytest.mark.parametrize("policy", ["body-scan", "schedule-mask"])
def test_a_stored_body_todays_policy_refuses_never_runs_or_turns_on(
    monkeypatch, tmp_path, policy
) -> None:
    """Policy on write, and again at run time: a body stored under an older policy
    (synced in by a rollback, Keep, a start-up sync or a file written back) is refused
    at fire and claim (one gate) and cannot be turned on, while its file is intact."""
    from kiro_crew import mcp_cron
    from kiro_crew.testing.synthetic_credentials import github_classic

    if policy == "body-scan":
        body = _SRC + "# today's scan refuses this line\n"
        real = mcp_cron._vet_script_contents
        monkeypatch.setattr(
            mcp_cron,
            "_vet_script_contents",
            lambda text: "Error: refused by today's scan" if "today's scan" in text else real(text),
        )
    else:
        # The mask alone: today's body scan lets it through.
        body = _SRC + f"TOKEN = {github_classic()!r}\n"
        monkeypatch.setattr(mcp_cron, "_vet_script_contents", lambda _text: None)
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": body}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.command = ""
    assert page_refresh.script_intact(job.script)  # nothing changed on disk
    assert page_refresh.turn_on_refusal(job) is not None  # never turned on
    job.enabled = True  # turned on before the policy changed
    refused = page_refresh.run_refusal(job)
    assert refused is not None and "refused by the current policy" in refused
    assert _gated(job) == refused  # the fire gate, which the claim gate runs again


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", [True, False], ids=["refused", "clean"])
async def test_schedule_turns_on_only_a_refresh_job_todays_policy_would_run(refused) -> None:
    """The refusal is the store's, under its lock; the route maps it to 409."""
    from unittest.mock import AsyncMock, MagicMock

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.cron import CronTurnOnRefused
    from kiro_crew.dashboard.handlers import cron as handlers

    crons = MagicMock()
    crons.enable_job_async = AsyncMock(
        side_effect=CronTurnOnRefused("Error: no") if refused else None, return_value=True
    )

    @web.middleware
    async def owner(request: web.Request, handler: Any) -> Any:
        request["user"], request["app"] = "U0OWNER0000", ""
        return await handler(request)

    app = web.Application(middlewares=[owner])
    app["state"] = MagicMock(crons=crons, owner_id="U0OWNER0000")
    app.router.add_post("/api/crons/{job_id}/enable", handlers.api_cron_enable)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/crons/theirs/enable", json={"enabled": True})
        body = await resp.json()
    if refused:
        assert resp.status == 409 and body["code"] == "refresh_script_refused"
    else:
        assert resp.status == 200 and body == {"ok": True}


def test_a_refused_resume_leaves_the_job_paused_on_every_path(monkeypatch, tmp_path) -> None:
    """CLI, MCP, Slack and the Schedule page all end in ``_enable_job_locked``: the
    refusal is decided there, on the record it reloaded, before anything changes."""
    from kiro_crew.cron import CronService, CronTurnOnRefused

    svc = CronService(base_dir=tmp_path)
    svc._load()
    job = svc.add_job(name="w", message="m", every_secs=600)
    assert svc.enable_job(job.id, False)
    monkeypatch.setattr(page_refresh, "turn_on_refusal", lambda _job: "Error: refused")
    with pytest.raises(CronTurnOnRefused):
        svc.enable_job(job.id, True)
    fresh = CronService(base_dir=tmp_path)
    fresh._load()
    assert fresh.get_job(job.id).enabled is False
    monkeypatch.setattr(page_refresh, "turn_on_refusal", lambda _job: None)
    assert svc.enable_job(job.id, True)


def test_one_read_decides_the_digest_and_todays_policy(monkeypatch, tmp_path) -> None:
    """The policy is applied to the very buffer whose digest was checked."""
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled = True
    reads: list[str] = []
    real = page_refresh._file_state
    monkeypatch.setattr(page_refresh, "_file_state", lambda spec: reads.append(spec) or real(spec))
    assert page_refresh.run_refusal(job) is None and len(reads) == 1
    reads.clear()
    assert page_refresh.turn_on_refusal(job) is None and len(reads) == 1


def test_a_body_that_is_not_utf8_is_refused_by_policy(monkeypatch, tmp_path) -> None:
    import hashlib

    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    raw = b"def refresh(ctx):\n    pass  # \xff\n"
    digest = hashlib.sha256(raw).hexdigest()
    path = page_refresh._spec_file(job.script)
    named = path.with_name(f"{digest}.py")
    named.write_bytes(raw)
    job.script = str(named) + ":refresh"
    refused = page_refresh.script_refusal(job)
    assert refused is not None and "not valid UTF-8" in refused


def test_a_clean_intact_refresh_job_can_be_turned_on(monkeypatch, tmp_path) -> None:
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    assert page_refresh.turn_on_refusal(job) is None
    assert page_refresh.turn_on_refusal(_foreign_job()) == page_refresh.MALFORMED_KEY_ERROR


def test_a_type_masked_since_its_page_was_applied_is_refused_and_still_owned(
    monkeypatch, tmp_path
) -> None:
    """An edition change makes the redactor rewrite a type it accepted: the job stays
    the Bot's (pinned, removed on delete) and every run of it is refused."""
    from kiro_crew.artifact_store import dashboard_refresh

    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled = True
    monkeypatch.setattr(dashboard_refresh, "refresh_type_ok", lambda _name: False)
    assert page_refresh.job_owner(job) == ("ada-bot", "ci")
    assert page_refresh.expected_digest(job) != ""
    assert page_refresh.run_refusal(job) == page_refresh.MASKED_TYPE_ERROR
    # A sync (apply, rollback, Keep, start-up) keeps it refused, never removed or
    # re-added on, and a Bot delete still finds it as the Bot's.
    counts = asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert counts["kept"] == 1 and store.jobs == [job] and job.enabled is True
    assert [j.id for j in asyncio.run(page_refresh.refresh_jobs(store, "ada-bot"))] == [job.id]
    assert page_refresh.run_refusal(job) == page_refresh.MASKED_TYPE_ERROR


def test_a_plain_user_cron_is_still_vetted_and_run_as_before(monkeypatch, tmp_path) -> None:
    from kiro_crew import mcp_cron_vet

    script = tmp_path / "crons" / "probe.py"
    script.parent.mkdir(parents=True)
    script.write_text("def run(ctx):\n    pass\n")
    job = _foreign_job()
    job.managed_by = ""
    job.script = f"{script}:run"
    job.command = ""
    assert page_refresh.run_refusal(job) is None
    assert page_refresh.expected_digest(job) == ""
    monkeypatch.setattr(mcp_cron_vet, "_vet_app_owner_enabled", lambda _job: None)
    monkeypatch.setattr(mcp_cron_vet, "_vet_cron_capability_governance", lambda **_kw: None)
    monkeypatch.setattr(mcp_cron_vet, "_audit_fire_time_decision", lambda *_a: None)
    monkeypatch.setattr(
        mcp_cron_vet, "resolve_script_path", lambda spec, **_kw: (str(script), "run")
    )
    monkeypatch.setattr(mcp_cron_vet, "_vet_script_file", lambda _path: None)
    assert mcp_cron_vet.vet_job_at_fire_time(job) is None


def test_a_heartbeat_does_not_start_a_foreign_key_under_the_prefix(monkeypatch) -> None:
    monkeypatch.setattr(page_refresh, "run_refusal", lambda _job: None)
    crons = _Crons(
        [
            _Job("theirs", managed_by=_FOREIGN),
            _Job("ours", managed_by=page_refresh.managed_key("ada-bot", "ci")),
        ]
    )
    assert asyncio.run(page_refresh.run_page_refresh(crons, "ada-bot", "ada")) == 1
    assert crons.started == ["ours"]


@pytest.mark.parametrize(
    "key",
    ["dashboard-refresh:ada-bot:github__ci", "dashboard-refresh:ada-bot:api_key_" + "A" * 3],
    ids=["app-separator", "plain-but-ok"],
)
def test_ownership_takes_only_types_a_package_can_declare(key) -> None:
    from kiro_crew.artifact_store import dashboard_refresh

    owned = page_refresh.parse_managed_key(key) is not None
    declarable = dashboard_refresh.refresh_type_syntax_ok(key.rsplit(":", 1)[1])
    assert owned == declarable
    if "__" in key:
        assert not owned  # another installer's key: never deleted, never trusted


def test_a_linked_page_record_reads_as_unreadable_not_as_no_page(monkeypatch) -> None:
    """The store answers a linked record "never adopted"; a sync must not read that as
    "no refresh scripts" and remove the jobs the owner turned on."""
    from kiro_crew.dashboard_templates import instance as instance_store
    from kiro_crew.dashboard_templates.instance_read import LinkedLevel

    def linked(*_a: Any) -> bytes:
        raise LinkedLevel("no dashboard page here")

    monkeypatch.setattr(instance_store, "_read_file", linked)
    with pytest.raises(page_refresh.PageUnreadable):
        page_refresh.applied_package("ada-bot")


def test_a_bot_with_no_page_record_still_reads_as_no_page(monkeypatch) -> None:
    from kiro_crew.dashboard_templates import instance as instance_store

    def missing(*_a: Any) -> bytes:
        raise FileNotFoundError("no record")

    monkeypatch.setattr(instance_store, "_read_file", missing)
    assert page_refresh.applied_package("ada-bot")[1] is None


# ── The 1a state table (scratch pr1a_state_table.md): script x job at each moment ──

_OFF_LINE = "OFF until the person turns it on"


def _script_state(path: Any, state: str) -> None:
    if state == "changed":
        path.write_text(_SRC + "import os\n")
    elif state == "missing":
        path.unlink()
    elif state == "unreadable":
        path.chmod(0)


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX modes, not root")
@pytest.mark.parametrize("script", ["same", "changed", "missing", "unreadable"])
@pytest.mark.parametrize("job_state", ["on", "off", "deleted"])
def test_the_sync_column_of_the_state_table(monkeypatch, tmp_path, script, job_state) -> None:
    """Apply, reapply, rollback and Keep share ``_sync``: a page that still declares the
    entry, for each script state and job state. A paused Bot's or a granted job syncs
    as an ``on`` one (the sync reads neither)."""
    from kiro_crew import mcp_panel

    store = _FiringStore()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    path = page_refresh._spec_file(job.script)
    job.enabled = job_state == "on"
    job.last_status, job.last_error = "ok", ""
    if job_state == "deleted":
        store.jobs = []
    _script_state(path, script)
    counts = asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (after,) = store.jobs
    repaired = script != "same"
    waits = job_state == "deleted" or (repaired and job_state == "on")
    assert after.enabled is (job_state == "on" and not repaired)
    assert (_OFF_LINE in mcp_panel._refresh_tail({"refresh": counts})) is waits
    assert path.read_text() == _SRC  # restored, or never touched
    # The alert column: an approved (on) job over a changed file is told once, before
    # the repair; a missing or unreadable file is no change, an off job no yes.
    assert store.alerts == ([job.id] if (script, job_state) == ("changed", "on") else [])


@pytest.mark.parametrize("script", ["same", "changed", "missing", "unreadable"])
@pytest.mark.parametrize("job_state", ["on", "off", "bot-paused", "grant"])
@pytest.mark.parametrize("recording", [True, False], ids=["recording", "not-recording"])
def test_the_fire_and_claim_column_of_the_state_table(
    monkeypatch, tmp_path, script, job_state, recording
) -> None:
    """What the gates answer (``run_refusal``, which both the fire-time and claim-time
    vet ask): refusals before skips, off before everything."""
    store = _Store()
    _applied(monkeypatch, tmp_path, 3, [{"type": "ci", "every_min": 10, "script": _SRC}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    (job,) = store.jobs
    job.enabled = job_state != "off"
    if job_state == "grant":
        job.secret_env = {"API_TOKEN": "vault:api"}  # type: ignore[attr-defined]
    monkeypatch.setattr(page_refresh, "recording_off", lambda: "" if recording else "the crew log")
    monkeypatch.setattr(page_refresh, "_bot_paused_now", lambda _slug: job_state == "bot-paused")
    path = page_refresh._spec_file(job.script)
    if script == "unreadable" and (os.name == "nt" or os.geteuid() == 0):
        pytest.skip("POSIX modes, not root")
    _script_state(path, script)
    reason = page_refresh.run_refusal(job)
    if job_state == "off":
        assert reason == page_refresh.OFF_ERROR
    elif script == "changed":
        assert reason == page_refresh.TAMPERED_ERROR  # the changed-script alert
    elif script != "same":
        assert reason == page_refresh.MISSING_ERROR  # refused, but no change: no alert
    elif not recording:
        assert isinstance(reason, page_refresh.RefreshSkip)
    elif job_state == "bot-paused":
        assert isinstance(reason, page_refresh.RefreshSkip) and "paused" in reason
    else:
        assert reason is None

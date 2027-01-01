"""A Bot delete from the Dashboard keeps what a Bot re-made meanwhile owns.

``_delete_crew_member`` (the Dashboard's ``DELETE /api/agents/{name}`` and an app's
retire) removes the record under ``memory_store_namespace_lock`` and, before it gives
that lock back, the things keyed by the Bot's slug: goal check-ins, page refresh jobs,
script files and book rows. ``kirocrew agent create`` commits its record under the same
lock, so a Bot it makes on that slug lands after those removals. The cron store is
listed inside that hold, after the record went. The Bot's own schedules are paused
after the lock is given back and, when that listing worked, only jobs listed there.

Each test here drives ``_delete_crew_member``. The second process is a second thread
that runs the CLI's own create. ``flock`` counts a second descriptor in the same
process as another holder, and the lock's re-entry is per thread, so the thread meets
the lock as a process does, and the homes pinned for the test hold for it.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
from cli_commands_coverage_helpers import _ns

from kiro_crew import cli_commands as cc
from kiro_crew import memory_stores, platform_compat
from kiro_crew.config import config_dir
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.cron import CronService
from kiro_crew.cron_service import removed_runs
from kiro_crew.cron_service.store import CronStoreBusy, CronStoreUnreadable
from kiro_crew.dashboard import goal_reminder, page_refresh, page_summaries, page_upgrade
from kiro_crew.dashboard.handlers import agents as agents_mod
from kiro_crew.member_goals import CADENCES
from kiro_crew.members import member_slug

BOT = "race-bot"
OTHER = "bystander"
_SRC = "def refresh(ctx):\n    ctx.crew_log_append('ci', {'ok': True})\n"
#: Longest any one step may take before the test calls it a hang.
_WAIT_SECS = 60.0

#: Where a re-create is started once the record is gone, by the call it comes before.
#: The first six calls are made while the delete holds the namespace lock.
POINTS = (
    "before_listing",
    "before_first_job_removal",
    "before_last_job_removal",
    "before_script_removal",
    "before_summary_rows",
    "before_upgrade_row",
    "before_ending_runs",
    "before_pause_listing",
)


def _seed_things(slug: str, svc: CronService) -> str:
    """What a Bot on *slug* owns outside its record: check-ins, a refresh job and its
    script file, summary rows and its turned-on list, its upgrade row, and one schedule
    that runs as the Bot, whose job id is returned. A managed job the slug already
    holds is kept, as the gateway's own installers keep it."""
    held = {j.managed_by for j in svc.list_jobs(include_disabled=True)}
    for cadence in CADENCES:
        if goal_reminder.managed_key(slug, cadence) not in held:
            svc.add_managed_job(
                goal_reminder.managed_key(slug, cadence),
                name=f"{slug} {cadence}",
                message="x",
                cron_expr="0 9 * * *",
            )
    spec = page_refresh.script_spec(slug, _SRC)
    page_refresh._write_scripts(slug, [{"type": "ci", "every_min": 10, "script": _SRC}], {spec})
    if page_refresh.managed_key(slug, "ci") not in held:
        svc.add_managed_job(
            page_refresh.managed_key(slug, "ci"),
            name=f"Dashboard refresh: {slug} ci",
            message="x",
            every_secs=600,
            script=spec,
            enabled=False,
        )
    now = time.time()
    assert page_summaries._book_call(slug, now, now)
    yes = page_summaries._yes_path(slug)
    yes.parent.mkdir(parents=True, exist_ok=True)
    yes.write_text(json.dumps(["a-definition"]), encoding="utf-8")
    page_upgrade.mark_noted(slug, 3)
    # A schedule that wakes the Bot, stored as one made for a Bot is.
    own = svc.add_job(f"{slug} own schedule", "do it", every_secs=3600)
    own.member_id = slug
    svc._save()
    return str(own.id)


def _things(slug: str) -> dict[str, int]:
    """How many of each slug-keyed thing Bot *slug* has now, read from disk."""
    jobs = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    check_ins = {goal_reminder.managed_key(slug, c) for c in CADENCES}
    try:
        scripts = sum(1 for _ in page_refresh.scripts_dir(slug).iterdir())
    except FileNotFoundError:
        scripts = 0
    return {
        "goal check-ins": sum(1 for j in jobs if j.managed_by in check_ins),
        "refresh jobs": sum(1 for j in jobs if (page_refresh.job_owner(j) or ("",))[0] == slug),
        "script files": scripts,
        "summary rows": int(slug in page_summaries._read_book()),
        "turned-on list": int(page_summaries._yes_path(slug).exists()),
        "upgrade row": int(slug in page_upgrade._read_book_strict()),
    }


def _schedule_is_on(job_id: str) -> bool | None:
    """Whether the schedule *job_id* is on, read from disk; ``None`` when it is gone."""
    jobs = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    found = [j for j in jobs if j.id == job_id]
    return bool(found[0].enabled) if found else None


_ALL = {
    "goal check-ins": len(CADENCES),
    "refresh jobs": 1,
    "script files": 1,
    "summary rows": 1,
    "turned-on list": 1,
    "upgrade row": 1,
}
_NONE = dict.fromkeys(_ALL, 0)


def _seed() -> tuple[CronService, str, dict[str, str]]:
    """The default crew, a bystander and ``race-bot``, each with its things; the slug
    of ``race-bot`` and each Bot's own schedule id by name."""
    cfg = KiroCrewConfig()
    cfg.agents = {
        "kirocrew": KiroCrewAgentConfig(kiro_agent="kirocrew"),
        OTHER: KiroCrewAgentConfig(kiro_agent="kirocrew"),
        BOT: KiroCrewAgentConfig(kiro_agent="kirocrew"),
    }
    cfg.default_agent = "kirocrew"
    cfg.save()
    svc = CronService(base_dir=config_dir())
    own = {name: _seed_things(member_slug(name, cfg), svc) for name in (OTHER, BOT)}
    return svc, member_slug(BOT, cfg), own


def _namespace_lock_path() -> Any:
    return (
        memory_stores.memory_stores_root().resolve()
        / memory_stores.MEMBER_BACKUPS_DIR_NAME
        / ".namespace.lock"
    )


def _is_the_namespace_lock(fd: int) -> bool:
    return os.path.samestat(os.fstat(fd), os.stat(_namespace_lock_path()))


def _namespace_lock_is_held() -> bool:
    """Whether any thread or process holds the namespace lock right now."""
    path = _namespace_lock_path()
    try:
        fd = os.open(path, os.O_RDWR)
    except FileNotFoundError:
        return False
    try:
        with platform_compat.file_lock(fd, wait=False):
            return False
    except OSError:
        return True
    finally:
        os.close(fd)


class _Recreate:
    """``kirocrew agent create --name race-bot`` from a second thread, then the new
    Bot's own things, as the gateway makes them once the Bot exists."""

    def __init__(self) -> None:
        self.thread: threading.Thread | None = None
        self.error: BaseException | None = None
        self.lock_was_held: bool | None = None
        self.own_schedule = ""

    def _run(self) -> None:
        try:
            cc._handle_agent(
                _ns(
                    agent_action="create",
                    name=BOT,
                    display_name="",
                    kiro_agent="kirocrew",
                    workspace="",
                    memory_store="default",
                    model=None,
                    backend=None,
                )
            )
            slug = member_slug(BOT, KiroCrewConfig.load())
            self.own_schedule = _seed_things(slug, CronService(base_dir=config_dir()))
        except BaseException as exc:  # noqa: BLE001 - SystemExit is the CLI's refusal
            self.error = exc

    def fire(self) -> None:
        """Start the create, once. While nobody holds the namespace lock the create is
        free to land right here, so it is waited for: the caller goes on only after
        the new Bot and its things exist. Under a hold the create cannot land, so the
        caller goes on and the create lands when the hold ends."""
        if self.thread is not None:
            return
        self.lock_was_held = _namespace_lock_is_held()
        self.thread = threading.Thread(target=self._run, name="cli-create", daemon=True)
        self.thread.start()
        if not self.lock_was_held:
            self.finish()

    def finish(self) -> None:
        assert self.thread is not None, "the re-create never started"
        self.thread.join(_WAIT_SECS)
        assert not self.thread.is_alive(), "kirocrew agent create did not return"
        if self.error is not None:
            raise AssertionError(f"kirocrew agent create failed: {self.error!r}")


def _land_at(point: str, monkeypatch: pytest.MonkeyPatch, svc: CronService, fire: Any) -> None:
    """Call *fire* right before the call *point* names."""
    if point == "before_listing":
        real_strict = page_refresh.strict_jobs

        async def strict(crons: Any) -> list[Any]:
            fire()
            return await real_strict(crons)

        monkeypatch.setattr(page_refresh, "strict_jobs", strict)
    elif point in ("before_first_job_removal", "before_last_job_removal"):
        real_remove = svc.remove_job
        last = len(CADENCES) + 1  # the check-ins, then the refresh job
        calls = 0

        def remove(job_id: str, **kwargs: Any) -> bool:
            nonlocal calls
            calls += 1
            if point == "before_first_job_removal" or calls == last:
                fire()
            return real_remove(job_id, **kwargs)

        monkeypatch.setattr(svc, "remove_job", remove)
    elif point == "before_ending_runs":
        real_end = removed_runs.end_removed_runs

        async def end(crons: Any, job_ids: Any) -> None:
            fire()
            await real_end(crons, job_ids)

        monkeypatch.setattr(removed_runs, "end_removed_runs", end)
    elif point == "before_pause_listing":
        # The pause lists with ``strict`` alone, right after its own roster check; the
        # listings for the jobs also ask for the disabled ones.
        real_list = svc.list_jobs_async

        async def listing(include_disabled: bool = False, **kwargs: Any) -> list[Any]:
            if not include_disabled:
                fire()
            return await real_list(include_disabled, **kwargs)

        monkeypatch.setattr(svc, "list_jobs_async", listing)
    else:
        owner, name = {
            "before_script_removal": (page_refresh, "remove_scripts"),
            "before_summary_rows": (page_summaries, "forget"),
            "before_upgrade_row": (page_upgrade, "forget"),
        }[point]
        real = getattr(owner, name)

        def hooked(slug: str) -> None:
            fire()
            real(slug)

        monkeypatch.setattr(owner, name, hooked)


def _dashboard_delete(svc: CronService, name: str = BOT, **door: Any) -> str:
    """The delete ``DELETE /api/agents/{name}`` runs, on a gateway with this cron store;
    *door* is what another caller of ``_delete_crew_member`` passes on top."""

    async def run() -> str:
        return await asyncio.wait_for(
            agents_mod._delete_crew_member(SimpleNamespace(crons=svc), name, **door),
            _WAIT_SECS,
        )

    return asyncio.run(run())


def test_a_plain_delete_removes_the_bots_things_and_no_one_elses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc, slug, own = _seed()
    other = member_slug(OTHER, KiroCrewConfig.load())
    calls = {"job listing": 0, "pause listing": 0, "summary rows": 0}
    real_strict, real_list, real_forget = (
        page_refresh.strict_jobs,
        svc.list_jobs_async,
        page_summaries.forget,
    )

    async def strict(crons: Any) -> list[Any]:
        calls["job listing"] += 1
        return await real_strict(crons)

    async def listing(include_disabled: bool = False, **kwargs: Any) -> list[Any]:
        calls["pause listing"] += not include_disabled
        return await real_list(include_disabled, **kwargs)

    def forget(row_slug: str) -> None:
        calls["summary rows"] += 1
        real_forget(row_slug)

    monkeypatch.setattr(page_refresh, "strict_jobs", strict)
    monkeypatch.setattr(svc, "list_jobs_async", listing)
    monkeypatch.setattr(page_summaries, "forget", forget)

    assert _dashboard_delete(svc) == "deleted"

    assert BOT not in KiroCrewConfig.load().agents
    assert _things(slug) == _NONE
    assert _schedule_is_on(own[BOT]) is False  # paused and kept: it is the person's
    assert _things(other) == _ALL
    assert _schedule_is_on(own[OTHER]) is True
    # Each step runs once: the teardown after the record repeats none of them.
    assert calls == {"job listing": 1, "pause listing": 1, "summary rows": 1}


def test_a_slug_another_crew_still_derives_keeps_its_things(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc, slug, own = _seed()
    monkeypatch.setattr(agents_mod, "_member_slug_is_claimed", lambda _slug: True)

    assert _dashboard_delete(svc) == "deleted"

    assert BOT not in KiroCrewConfig.load().agents
    assert _things(slug) == _ALL
    assert _schedule_is_on(own[BOT]) is True


@pytest.mark.parametrize("point", POINTS)
def test_a_bot_recreated_during_the_delete_keeps_its_things(
    point: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """For a create started before each call in ``POINTS``: the Bot that exists when
    the delete and the create have both ended has each slug-keyed thing it made, and
    the schedule it made is on."""
    svc, slug, own = _seed()
    other = member_slug(OTHER, KiroCrewConfig.load())
    recreate = _Recreate()
    _land_at(point, monkeypatch, svc, recreate.fire)

    assert _dashboard_delete(svc) == "deleted"
    recreate.finish()

    assert member_slug(BOT, KiroCrewConfig.load()) == slug  # the same slug, a new Bot
    assert _things(slug) == _ALL
    assert _schedule_is_on(recreate.own_schedule) is True
    assert _things(other) == _ALL
    assert _schedule_is_on(own[OTHER]) is True
    # The listing and the five removal calls are made under the record's hold, so the
    # create waited there.
    assert recreate.lock_was_held is (point not in ("before_ending_runs", "before_pause_listing"))


def test_a_cancelled_delete_removes_the_slugs_things_and_ends_their_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A delete cancelled while its worker is removing the jobs: the worker is waited
    for, the record and each slug-keyed thing go, and every removed job, the last one
    included, is handed to ``end_removed_runs`` (replaced here by a recorder)."""
    svc, slug, _own = _seed()
    go = threading.Event()
    on_loop: list[Any] = []  # the test's loop and its "reached" event, set by run()
    real_remove = svc.remove_job
    last = len(CADENCES) + 1
    calls = 0

    def remove(job_id: str, **kwargs: Any) -> bool:
        nonlocal calls
        calls += 1
        if calls == last:
            loop, reached = on_loop[0]
            loop.call_soon_threadsafe(reached.set)
            assert go.wait(_WAIT_SECS)
        return real_remove(job_id, **kwargs)

    monkeypatch.setattr(svc, "remove_job", remove)
    ended: list[str] = []

    async def end(crons: Any, job_ids: Any) -> None:
        ended.extend(job_ids)

    monkeypatch.setattr(removed_runs, "end_removed_runs", end)

    async def run() -> None:
        loop, reached = asyncio.get_running_loop(), asyncio.Event()
        on_loop.append((loop, reached))
        task = asyncio.ensure_future(
            agents_mod._delete_crew_member(SimpleNamespace(crons=svc), BOT)
        )
        await asyncio.wait_for(reached.wait(), _WAIT_SECS)
        task.cancel()
        # The loop runs its queued callbacks in order: ``task.cancel()`` queued the
        # task's wake-up with the cancellation, so the task takes it while the worker
        # still waits, and the worker is let go after that.
        loop.call_soon(go.set)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, _WAIT_SECS)

    asyncio.run(run())

    assert BOT not in KiroCrewConfig.load().agents
    assert _things(slug) == _NONE
    assert len(ended) == last
    assert not _namespace_lock_is_held()


def test_a_delete_cancelled_while_one_run_is_ended_still_ends_the_other_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A delete cancelled while ``end_removed_runs`` waits for the first removed job's
    run to end: the run of each other removed job is ended too, and the delete is then
    cancelled. Each removed job is made to read as running, and the cron service's
    ``cancel`` is replaced by a recorder that waits inside its first call."""
    svc, _slug, _own = _seed()
    ended: list[str] = []

    async def run() -> None:
        in_first, let_go = asyncio.Event(), asyncio.Event()

        async def cancel(job_id: str, **kwargs: Any) -> None:
            if not in_first.is_set():
                in_first.set()
                await let_go.wait()
            ended.append(job_id)

        monkeypatch.setattr(svc, "is_running", lambda job_id: True)
        monkeypatch.setattr(svc, "cancel", cancel)
        task = asyncio.ensure_future(
            agents_mod._delete_crew_member(SimpleNamespace(crons=svc), BOT)
        )
        await asyncio.wait_for(in_first.wait(), _WAIT_SECS)
        task.cancel()
        let_go.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, _WAIT_SECS)

    asyncio.run(run())

    assert len(ended) == len(CADENCES) + 1
    assert BOT not in KiroCrewConfig.load().agents


def test_a_namespace_lock_never_given_stops_the_delete_before_the_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another holder keeps the namespace lock, and the delete's own request for it is
    handed a ceiling of zero through ``file_lock``'s ``timeout``, which the POSIX and
    the Windows acquire both read: the delete raises, and the record and each thing are
    still there."""
    svc, slug, own = _seed()
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:
        with memory_stores.memory_store_namespace_lock():
            holding.set()
            release.wait(_WAIT_SECS)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert holding.wait(_WAIT_SECS)
    real_lock = platform_compat.file_lock

    def file_lock(fd: int, *args: Any, **kwargs: Any) -> Any:
        if kwargs.get("wait", True) and _is_the_namespace_lock(fd):
            kwargs["timeout"] = 0.0
        return real_lock(fd, *args, **kwargs)

    monkeypatch.setattr(platform_compat, "file_lock", file_lock)
    try:
        with pytest.raises(OSError):
            _dashboard_delete(svc)
    finally:
        release.set()
        holder.join(_WAIT_SECS)

    assert BOT in KiroCrewConfig.load().agents
    assert _things(slug) == _ALL
    assert _schedule_is_on(own[BOT]) is True


def test_a_page_sync_of_the_bot_does_not_hold_the_delete_up() -> None:
    """The delete takes no sync lock: it ends while a page sync of the Bot holds it."""
    svc, slug, _own = _seed()

    async def run() -> str:
        async with page_refresh.transition(slug):
            return await asyncio.wait_for(
                agents_mod._delete_crew_member(SimpleNamespace(crons=svc), BOT), _WAIT_SECS
            )

    assert asyncio.run(run()) == "deleted"
    assert _things(slug) == _NONE


@pytest.mark.parametrize("cause", ["busy", "unreadable"])
def test_a_cron_store_that_cannot_be_listed_keeps_the_jobs_and_files(
    cause: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing in the record's hold fails (the store is busy, or it reads as empty
    and is marked unreadable): the record and the book rows still go, the jobs and the
    script file stay, and the Bot's schedule is paused by the pause's own listing. The
    same end state as on main."""
    svc, slug, own = _seed()

    async def busy(crons: Any) -> list[Any]:
        raise CronStoreBusy("the cron store is busy")

    marked = [cause == "unreadable"]

    def unreadable() -> None:
        if marked.pop():
            marked.append(False)
            raise CronStoreUnreadable("the cron store could not be read")
        marked.append(False)

    if cause == "busy":
        monkeypatch.setattr(page_refresh, "strict_jobs", busy)
    else:
        monkeypatch.setattr(svc, "raise_if_store_unreadable", unreadable)

    assert _dashboard_delete(svc) == "deleted"

    assert BOT not in KiroCrewConfig.load().agents
    kept = {"goal check-ins": len(CADENCES), "refresh jobs": 1, "script files": 1}
    assert _things(slug) == {**_NONE, **kept}
    assert _schedule_is_on(own[BOT]) is False


#: Where a job for the slug is made after the delete started and before its listing.
WINDOW = ("before_the_records_worker", "in_the_hold_before_the_record", "in_the_hold_after_it")


@pytest.mark.parametrize("kind", ["check_in", "refresh", "own_schedule"])
@pytest.mark.parametrize("point", WINDOW)
def test_a_job_made_for_the_slug_during_the_delete_ends_as_on_main(
    kind: str, point: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another process adds a job for the slug after the delete started: right before
    the worker that removes the record starts, inside its hold right before the record
    goes, or inside it right after. A check-in job and a refresh job are removed, the
    refresh job's script file with it, and a schedule that runs as the Bot is turned
    off and kept."""
    svc, slug, _own = _seed()
    cadence = list(CADENCES)[0]
    if kind == "check_in":
        # One check-in is off when the delete starts and is turned on during it.
        key = goal_reminder.managed_key(slug, cadence)
        (off,) = [j for j in svc.list_jobs(include_disabled=True) if j.managed_by == key]
        assert svc.remove_job(off.id, actor="test", source="test")
    late: list[str] = []

    def make(*_args: Any) -> None:
        if late:
            return
        other = CronService(base_dir=config_dir())
        if kind == "check_in":
            job = other.add_managed_job(
                goal_reminder.managed_key(slug, cadence),
                name="late check-in",
                message="x",
                cron_expr="0 9 * * *",
            )
        elif kind == "refresh":
            second = _SRC + "# second\n"
            spec = page_refresh.script_spec(slug, second)
            entries = [
                {"type": "ci", "every_min": 10, "script": _SRC},
                {"type": "late", "every_min": 10, "script": second},
            ]
            page_refresh._write_scripts(slug, entries, {spec})
            job = other.add_managed_job(
                page_refresh.managed_key(slug, "late"),
                name="late refresh",
                message="x",
                every_secs=600,
                script=spec,
                enabled=False,
            )
        else:
            job = other.add_job(
                name="late schedule", message="do it", cron_expr="0 6 * * *", agent_id=BOT
            )
        late.append(str(job.id))

    door: dict[str, Any] = {}
    if point == "before_the_records_worker":
        real_drained = agents_mod._drained_to_thread

        async def drained(fn: Any, *args: Any) -> Any:
            if getattr(fn, "__name__", "") == "_delete_member":
                await asyncio.to_thread(make)
            return await real_drained(fn, *args)

        monkeypatch.setattr(agents_mod, "_drained_to_thread", drained)
    elif point == "in_the_hold_before_the_record":
        door["before_write"] = make
    else:
        from kiro_crew.dashboard import crew_api_bot_wake_view

        real_forget = crew_api_bot_wake_view.forget_bot

        def forget_bot(name: str) -> Any:
            make()
            return real_forget(name)

        monkeypatch.setattr(crew_api_bot_wake_view, "forget_bot", forget_bot)

    assert _dashboard_delete(svc, **door) == "deleted"

    assert late, "the job was never made"
    assert BOT not in KiroCrewConfig.load().agents
    assert _things(slug) == _NONE  # no job left, and no job without its script file
    if kind == "own_schedule":
        assert _schedule_is_on(late[0]) is False
    else:
        assert _schedule_is_on(late[0]) is None


def test_a_job_removal_that_raises_keeps_the_script_file_of_the_jobs_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second job removal raises: the jobs not removed stay, and so does the
    script file the refresh job among them runs. The record and the book rows go."""
    svc, slug, _own = _seed()
    real_remove = svc.remove_job
    calls = 0

    def remove(job_id: str, **kwargs: Any) -> bool:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("the store went away")
        return real_remove(job_id, **kwargs)

    monkeypatch.setattr(svc, "remove_job", remove)

    assert _dashboard_delete(svc) == "deleted"

    assert BOT not in KiroCrewConfig.load().agents
    left = {"goal check-ins": len(CADENCES) - 1, "refresh jobs": 1, "script files": 1}
    assert _things(slug) == {**_NONE, **left}


@pytest.mark.parametrize(
    ("door", "actor"),
    [({}, "dashboard"), ({"caller": "app:test", "source": "app_context"}, "app_context")],
    ids=["route", "app"],
)
def test_each_job_removal_names_the_door_that_asked(
    door: dict[str, Any], actor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, _slug, _own = _seed()
    real_remove = svc.remove_job
    actors: list[Any] = []

    def remove(job_id: str, **kwargs: Any) -> bool:
        actors.append((kwargs.get("actor"), kwargs.get("source")))
        return real_remove(job_id, **kwargs)

    monkeypatch.setattr(svc, "remove_job", remove)

    assert _dashboard_delete(svc, **door) == "deleted"

    assert actors == [(actor, "agent.delete")] * (len(CADENCES) + 1)


def _cli_delete(name: str) -> None:
    cc._handle_agent(_ns(agent_action="delete", name=name))


class _Gate:
    """One side stops inside its namespace hold until the other side asks for the
    namespace lock. That request opens the gate: it is made while the holder is
    stopped, and ``asked_while_held`` says it found the lock taken."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.inside = threading.Event()
        self.go = threading.Event()
        self.asked_while_held = False
        self._holder: int | None = None
        real_lock = platform_compat.file_lock

        def file_lock(fd: int, *args: Any, **kwargs: Any) -> Any:
            if (
                self.inside.is_set()
                and not self.go.is_set()
                and threading.get_ident() != self._holder
                and kwargs.get("wait", True)
                and _is_the_namespace_lock(fd)
            ):
                self.asked_while_held = _namespace_lock_is_held()
                self.go.set()
            return real_lock(fd, *args, **kwargs)

        monkeypatch.setattr(platform_compat, "file_lock", file_lock)

    def stop_here(self) -> None:
        if self.inside.is_set():
            return
        self._holder = threading.get_ident()
        self.inside.set()
        assert self.go.wait(_WAIT_SECS), "the other side never asked for the lock"


def _in_thread(fn: Any, *args: Any) -> tuple[threading.Thread, list[BaseException]]:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            fn(*args)
        except BaseException as exc:  # noqa: BLE001 - SystemExit is the CLI's refusal
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, errors


def _joined(thread: threading.Thread, errors: list[BaseException]) -> None:
    thread.join(_WAIT_SECS)
    assert not thread.is_alive(), "the CLI command did not return"
    assert not errors, errors


@pytest.fixture
def _no_run_stopper(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI delete asks no gateway to cancel a run."""
    from kiro_crew import cli_commands_gateway_api

    class _Stopper:
        def before_removal(self, job_id: str) -> None:
            return None

    monkeypatch.setattr(cli_commands_gateway_api, "_RunStopper", _Stopper)


@pytest.mark.parametrize("first", ["cli", "dashboard"])
def test_a_dashboard_delete_and_a_cli_delete_both_end(
    first: str, monkeypatch: pytest.MonkeyPatch, _no_run_stopper: None
) -> None:
    """Each delete holds the namespace lock while the other asks for it, in both
    orders. The holder is stopped inside its hold until that request is made, so the
    second finds the lock taken, waits for the first, and both end within the test's
    limit."""
    svc, slug, _own = _seed()
    other = member_slug(OTHER, KiroCrewConfig.load())
    gate = _Gate(monkeypatch)
    real_remove = svc.remove_job
    cli_service_remove = CronService.remove_job

    if first == "dashboard":
        # The dashboard delete stops inside its hold, at its first job removal.
        def remove(job_id: str, **kwargs: Any) -> bool:
            gate.stop_here()
            return real_remove(job_id, **kwargs)

        monkeypatch.setattr(svc, "remove_job", remove)
        cli: list[Any] = []

        def start_cli() -> None:
            assert gate.inside.wait(_WAIT_SECS)
            cli.append(_in_thread(_cli_delete, OTHER))

        starter = threading.Thread(target=start_cli, daemon=True)
        starter.start()
        assert _dashboard_delete(svc) == "deleted"
        starter.join(_WAIT_SECS)
        _joined(*cli[0])
    else:
        # The CLI delete stops inside its hold, at its first job removal.
        def cli_remove(self: CronService, job_id: str, **kwargs: Any) -> bool:
            if self is not svc:
                gate.stop_here()
            return cli_service_remove(self, job_id, **kwargs)

        monkeypatch.setattr(CronService, "remove_job", cli_remove)
        thread, errors = _in_thread(_cli_delete, OTHER)
        assert gate.inside.wait(_WAIT_SECS), "the CLI delete never reached its teardown"
        assert _dashboard_delete(svc) == "deleted"
        _joined(thread, errors)

    assert gate.asked_while_held
    agents = KiroCrewConfig.load().agents
    assert BOT not in agents and OTHER not in agents
    assert _things(slug) == _NONE
    assert _things(other) == _NONE


@pytest.mark.parametrize("first", ["cli", "dashboard"])
def test_a_dashboard_delete_and_a_cli_create_both_end(
    first: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The create of another Bot holds the namespace lock while the delete asks for
    it, and the other way round. The holder is stopped inside its hold until that
    request is made, so the second finds the lock taken, waits for the first, and both
    end within the test's limit."""
    svc, slug, _own = _seed()
    gate = _Gate(monkeypatch)
    made = "newcomer"

    def create() -> None:
        cc._handle_agent(
            _ns(
                agent_action="create",
                name=made,
                display_name="",
                kiro_agent="kirocrew",
                workspace="",
                memory_store="default",
                model=None,
                backend=None,
            )
        )

    if first == "cli":
        real_provision = memory_stores._provision_member_memory

        def provision(*args: Any, **kwargs: Any) -> str:
            gate.stop_here()  # inside ``provision_member_memory``'s namespace hold
            return real_provision(*args, **kwargs)

        monkeypatch.setattr(memory_stores, "_provision_member_memory", provision)
        thread, errors = _in_thread(create)
        assert gate.inside.wait(_WAIT_SECS), "the create never reached the namespace lock"
        assert _dashboard_delete(svc) == "deleted"
        _joined(thread, errors)
    else:
        real_remove = svc.remove_job
        cli: list[Any] = []

        def remove(job_id: str, **kwargs: Any) -> bool:
            gate.stop_here()
            return real_remove(job_id, **kwargs)

        monkeypatch.setattr(svc, "remove_job", remove)

        def start_create() -> None:
            assert gate.inside.wait(_WAIT_SECS)
            cli.append(_in_thread(create))

        starter = threading.Thread(target=start_create, daemon=True)
        starter.start()
        assert _dashboard_delete(svc) == "deleted"
        starter.join(_WAIT_SECS)
        _joined(*cli[0])

    assert gate.asked_while_held
    agents = KiroCrewConfig.load().agents
    assert BOT not in agents and made in agents
    assert _things(slug) == _NONE

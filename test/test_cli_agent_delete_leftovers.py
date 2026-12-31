"""``kirocrew agent delete`` runs the dashboard delete's teardown.

The CLI delete and ``DELETE /api/agents/{name}`` share ``_remove_member_leftovers``:
the avatar, the goal check-in schedules, the worktrees and the private template
copy all go with the record, whichever surface deleted it. Each item removed
prints one line. A step that fails leaves the delete committed and the other
steps run; the command names the failure on stderr and exits 1.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from cli_commands_coverage_helpers import _ns

from kiro_crew import agent_state
from kiro_crew import cli_commands as cc
from kiro_crew import crewmate_worktree
from kiro_crew.config import config_dir
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.config.paths import kiro_agents_dir, mate_agents_dir
from kiro_crew.cron import CronService
from kiro_crew.cron_service.store import _CRONS_FILE, CronStoreBusy
from kiro_crew.dashboard import goal_reminder, page_refresh, page_summaries
from kiro_crew.dashboard.agent_admin import avatars
from kiro_crew.dashboard.crew_api_schedule_runs import OWNER_TAG
from kiro_crew.dashboard.handlers import agents as agents_facade
from kiro_crew.member_goals import CADENCES
from kiro_crew.members import member_slug

CREW = "design-crew"


def _write_template(agents_dir: Path, stem: str) -> None:
    spec = {"name": stem, "model": "claude-x", "tools": ["ReadFile"]}
    (agents_dir / f"{stem}.json").write_text(json.dumps(spec), encoding="utf-8")


def _seed(agents_dir: Path) -> CronService:
    """A default crew and ``design-crew``: a private copy, a staged avatar, check-ins."""
    _write_template(agents_dir, "kirocrew")
    _write_template(agents_dir, CREW)
    agent_state.set_fork_info(CREW, forked_from="kirocrew", private_to=CREW)
    cfg = KiroCrewConfig()
    cfg.agents = {
        "kirocrew": KiroCrewAgentConfig(kiro_agent="kirocrew"),
        CREW: KiroCrewAgentConfig(kiro_agent=CREW),
    }
    cfg.default_agent = "kirocrew"
    cfg.save()
    avatar_dir = avatars._avatars_dir()
    avatar_dir.mkdir(parents=True, exist_ok=True)
    (avatar_dir / f"{avatars._avatar_stem(CREW)}.pending.png").write_bytes(b"\x89PNG")
    svc = CronService(base_dir=config_dir())
    svc.add_job("unrelated", "do it", every_secs=3600)
    for slug in (member_slug(CREW, cfg), member_slug("kirocrew", cfg)):
        for cadence in CADENCES:
            svc.add_managed_job(
                goal_reminder.managed_key(slug, cadence),
                name=f"{slug} {cadence}",
                message="x",
                cron_expr="0 9 * * *",
            )
        svc.add_managed_job(
            page_refresh.managed_key(slug, "ci"),
            name=f"Dashboard refresh: {slug} ci",
            message="x",
            every_secs=600,
            enabled=False,
        )
    return svc


def _job_names() -> list[str]:
    jobs = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    return sorted(j.name for j in jobs)


def _delete(agents_dir: Path) -> None:
    with patch("kiro_crew.agent.KIRO_AGENTS_DIR", agents_dir):
        cc._handle_agent(_ns(agent_action="delete", name=CREW))


def test_cli_delete_removes_what_the_dashboard_delete_removes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    _seed(agents_dir)
    kept_slug = member_slug("kirocrew", KiroCrewConfig.load())

    _delete(agents_dir)

    assert CREW not in KiroCrewConfig.load().agents
    assert not (agents_dir / f"{CREW}.json").exists()
    assert agent_state.get_fork_info(CREW) is None
    assert (agents_dir / "kirocrew.json").exists()
    assert avatars._pending_avatar_path(CREW) is None
    # Only the deleted crew's check-ins go; another crew's and a plain job stay.
    assert _job_names() == sorted(
        [
            "unrelated",
            f"Dashboard refresh: {kept_slug} ci",
            *(f"{kept_slug} {c}" for c in CADENCES),
        ]
    )
    out = capsys.readouterr()
    lines = out.out.splitlines()
    assert lines[0] == f"Deleted agent: {CREW}"
    assert "Removed avatar" in lines
    assert f"Removed private template copy: {CREW}" in lines
    assert sum(line.startswith("Removed goal check-in: ") for line in lines) == len(CADENCES)
    # A page refresh job is reported as one, never as a goal check-in.
    slug = member_slug(CREW, KiroCrewConfig())
    assert f"Removed page refresh job: Dashboard refresh: {slug} ci" in lines
    assert not any("goal check-in: Dashboard refresh" in line for line in lines)
    assert out.err == ""


def _own_schedule(svc: CronService, name: str, crew: str) -> str:
    """A schedule that wakes *crew*, as one made for a Bot is stored."""
    job = svc.add_job(name, "do it", every_secs=3600)
    job.member_id = member_slug(crew, KiroCrewConfig.load())
    svc._save()
    return job.id


def test_the_deleted_crews_schedules_are_paused_and_kept(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Every run would fail with the crew gone; the schedule itself is the person's."""
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    svc = _seed(agents_dir)
    own = _own_schedule(svc, "nightly report", CREW)
    others = _own_schedule(svc, "weekly report", "kirocrew")

    _delete(agents_dir)

    after = {j.id: j for j in CronService(base_dir=config_dir()).list_jobs(include_disabled=True)}
    assert after[own].user_paused and not after[own].enabled
    assert after[others].enabled
    assert "Paused schedule: nightly report" in capsys.readouterr().out.splitlines()


def test_only_what_runs_as_the_deleted_crew_is_paused(tmp_path: Path) -> None:
    """A Crew API schedule stores the name alone; a reminder or a script runs no agent."""
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    svc = _seed(agents_dir)
    slug = member_slug(CREW, KiroCrewConfig.load())

    def add(name: str, **fields: object) -> None:
        job = svc.add_job(name, "do it", every_secs=3600)
        for field, value in fields.items():
            setattr(job, field, value)

    add("api schedule", agent_id=CREW, created_by="crewapi:grant")
    add("reminder", member_id=slug, notify_only=True)
    add("script", member_id=slug, script="print(1)")
    add("command", member_id=slug, command="true")
    add("app schedule", agent_id=CREW, created_by="app:notes")
    svc._save()

    _delete(agents_dir)

    after = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    names = {"api schedule", "reminder", "script", "command", "app schedule"}
    assert {j.name for j in after if j.name in names and not j.enabled} == {"api schedule"}


def test_a_schedule_whose_agent_is_still_installed_stays_on(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A Bot of the older agent sync shares its name with an installed agent, which stays."""
    agents_dir = kiro_agents_dir()
    agents_dir.mkdir(parents=True, exist_ok=True)
    svc = _seed(agents_dir)
    agent_state.clear_fork_info(CREW)
    svc.add_job("runs the agent", "do it", every_secs=3600).agent_id = CREW
    for tag in (OWNER_TAG, "crew-api:gone"):
        job = svc.add_job(tag, "do it", every_secs=3600)
        job.agent_id, job.created_by = CREW, tag
    # A Bot without an id, on a store of its own: only the captured selection names it.
    legacy = svc.add_job("runs the old bot", "do it", every_secs=3600)
    legacy.agent_id = CREW
    legacy.execution_context = {
        **(legacy.execution_context or {}),
        "selection_kind": "member",
        "selection_name": CREW,
    }
    svc._save()
    own = _own_schedule(svc, "runs the bot", CREW)

    _delete(agents_dir)

    assert CREW not in KiroCrewConfig.load().agents
    assert (agents_dir / f"{CREW}.json").exists()
    after = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    on = {j.name for j in after if j.enabled}
    assert {"runs the agent", OWNER_TAG} <= on
    # The Bot's own two, and the one of an app that may run nothing.
    assert not on & {"runs the bot", "runs the old bot", "crew-api:gone"}
    assert own in {j.id for j in after}
    assert "Paused schedule: runs the agent" not in capsys.readouterr().out


@pytest.mark.parametrize("unreadable", [False, True])
def test_the_deleted_bots_own_file_keeps_no_schedule_on(tmp_path: Path, unreadable: bool) -> None:
    """A Bot's file in ``mates/agents`` stays after the delete, and is no agent to run. An
    agent whose spec cannot be read is not installed for certain."""
    user_dir = kiro_agents_dir()
    user_dir.mkdir(parents=True, exist_ok=True)
    svc = _seed(tmp_path)
    agent_state.clear_fork_info(CREW)
    mates = mate_agents_dir()
    mates.mkdir(parents=True, exist_ok=True)
    _write_template(mates, CREW)
    if unreadable:
        (user_dir / f"{CREW}.json").write_text("{not json", encoding="utf-8")
    for tag in ("", OWNER_TAG):
        job = svc.add_job(f"by name {tag}", "do it", every_secs=3600)
        job.agent_id, job.created_by = CREW, tag
    svc._save()

    _delete(user_dir)

    assert (mates / f"{CREW}.json").exists()
    after = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    named = [j for j in after if j.name.startswith("by name")]
    assert len(named) == 2 and not any(j.enabled for j in named)


def test_the_deleted_bots_private_copy_keeps_no_schedule_on() -> None:
    """The copy is in the person's agents folder until the delete takes it, under the same name."""
    agents_dir = kiro_agents_dir()
    agents_dir.mkdir(parents=True, exist_ok=True)
    svc = _seed(agents_dir)
    svc.add_job("by name", "do it", every_secs=3600).agent_id = CREW
    svc._save()

    _delete(agents_dir)

    assert not (agents_dir / f"{CREW}.json").exists()
    after = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    assert not next(j for j in after if j.name == "by name").enabled


@pytest.mark.parametrize(
    "asked",
    [
        "kiro_crew.agent_discovery.list_agents",
        "kiro_crew.dashboard.crew_api_schedule_runs.usable_models_off_loop",
    ],
)
def test_a_schedule_that_cannot_be_judged_is_paused(
    monkeypatch: pytest.MonkeyPatch, asked: str
) -> None:
    """The Bot is gone and no second delete comes: an error must not leave it on."""
    agents_dir = kiro_agents_dir()
    agents_dir.mkdir(parents=True, exist_ok=True)
    svc = _seed(agents_dir)
    agent_state.clear_fork_info(CREW)
    job = svc.add_job("by name", "do it", every_secs=3600)
    job.agent_id, job.created_by = CREW, OWNER_TAG
    svc._save()

    def _fails(*_args: object, **_kwargs: object) -> None:
        raise OSError("no listing")

    monkeypatch.setattr(asked, _fails)
    _delete(agents_dir)

    after = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    assert not next(j for j in after if j.name == "by name").enabled


def test_one_schedule_that_cannot_be_paused_does_not_keep_the_next_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    svc = _seed(agents_dir)
    first = _own_schedule(svc, "nightly report", CREW)
    second = _own_schedule(svc, "weekly report", CREW)
    pause = CronService.enable_job

    def busy_once(self: CronService, job_id: str, *args: Any, **kwargs: Any) -> bool:
        if job_id == first:
            raise CronStoreBusy("cron store busy, please retry")
        return pause(self, job_id, *args, **kwargs)

    monkeypatch.setattr(CronService, "enable_job", busy_once)
    with pytest.raises(SystemExit):
        _delete(agents_dir)

    after = {j.id: j for j in CronService(base_dir=config_dir()).list_jobs(include_disabled=True)}
    assert after[first].enabled and not after[second].enabled
    assert "could not pause the schedules" in capsys.readouterr().err


def test_schedules_that_cannot_be_paused_are_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    svc = _seed(agents_dir)
    _own_schedule(svc, "nightly report", CREW)

    def busy(*_args: object, **_kwargs: object) -> bool:
        raise CronStoreBusy("cron store busy, please retry")

    monkeypatch.setattr(CronService, "enable_job", busy)
    with pytest.raises(SystemExit):
        _delete(agents_dir)

    assert CREW not in KiroCrewConfig.load().agents
    assert capsys.readouterr().err.strip() == f"Error: could not pause the schedules of '{CREW}'"


def test_a_failed_step_is_reported_and_the_rest_still_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    _seed(agents_dir)

    with (
        patch.object(agents_facade, "_remove_avatar_files", lambda _name: None),
        pytest.raises(SystemExit) as exc,
    ):
        _delete(agents_dir)

    assert exc.value.code == 1
    assert CREW not in KiroCrewConfig.load().agents
    # The avatar could not go, and the steps after it still ran.
    assert avatars._pending_avatar_path(CREW) is not None
    assert not (agents_dir / f"{CREW}.json").exists()
    assert not any(name.startswith(member_slug(CREW, KiroCrewConfig())) for name in _job_names())
    out = capsys.readouterr()
    assert f"Deleted agent: {CREW}" in out.out
    assert f"Removed private template copy: {CREW}" in out.out
    assert out.err.strip() == f"Error: could not remove the avatar of '{CREW}'"


def test_worktrees_print_one_line_each_and_a_failed_lookup_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    _seed(agents_dir)
    monkeypatch.setattr(
        crewmate_worktree, "remove_for_member", lambda *_a, **_k: (["/ws/done"], ["/ws/dirty"])
    )

    _delete(agents_dir)

    lines = capsys.readouterr().out.splitlines()
    assert "Removed worktree: /ws/done" in lines
    assert "Kept worktree: /ws/dirty" in lines

    cfg = KiroCrewConfig.load()
    cfg.agents[CREW] = KiroCrewAgentConfig(kiro_agent="kirocrew")
    cfg.save()
    monkeypatch.setattr(crewmate_worktree, "remove_for_member", lambda *_a, **_k: None)
    with pytest.raises(SystemExit) as exc:
        _delete(agents_dir)
    assert exc.value.code == 1
    assert CREW not in KiroCrewConfig.load().agents
    assert capsys.readouterr().err.strip() == f"Error: could not remove the worktrees of '{CREW}'"


def test_an_unreadable_cron_store_is_a_failed_step_not_none_to_remove(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unreadable store lists as empty; reading that as "no check-ins" would
    exit 0 while the schedules come back once the file is repaired."""
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    _seed(agents_dir)
    slug = member_slug(CREW, KiroCrewConfig.load())
    page_summaries._write_book({slug: {"ci_summary": {"hash": "h"}}, "other": {}})
    (config_dir() / _CRONS_FILE).write_text("{not json", encoding="utf-8")

    with pytest.raises(SystemExit) as exc:
        _delete(agents_dir)
    # The page summaries' rows go apart from the cron store that could not be read.
    assert page_summaries._read_book() == {"other": {}}

    assert exc.value.code == 1
    assert CREW not in KiroCrewConfig.load().agents
    out = capsys.readouterr()
    assert f"Removed private template copy: {CREW}" in out.out
    assert out.err.splitlines() == [
        f"Error: could not remove the goal check-ins of '{CREW}'",
        f"Error: could not remove the page refresh jobs of '{CREW}'",
        f"Error: could not pause the schedules of '{CREW}'",
    ]


def test_the_cli_delete_ends_each_jobs_run_in_the_gateway_first(tmp_path: Path) -> None:
    """The CLI's store holds none of the gateway's runs: a refresh script or a check-in
    still going is ended through the gateway's Cancel run before its job goes."""
    from kiro_crew import cli_commands_gateway_api

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    _seed(agents_dir)
    slug = member_slug(CREW, KiroCrewConfig.load())
    ours = sorted(
        j.id
        for j in CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
        if (j.managed_by or "").endswith(slug) or f":{slug}:" in (j.managed_by or "")
    )
    asked: list[str] = []

    class _Stopper:
        def before_removal(self, job_id: str) -> None:
            assert job_id in {
                j.id for j in CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
            }, "asked after the job was removed"
            asked.append(job_id)

    with patch.object(cli_commands_gateway_api, "_RunStopper", _Stopper):
        _delete(agents_dir)
    assert sorted(asked) == ours and len(ours) == len(CADENCES) + 1


def test_a_refresh_job_removal_that_fails_reports_only_that_kind(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The check-ins went and the refresh job did not: each is said as it is."""
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    _seed(agents_dir)
    real_remove = CronService.remove_job

    def remove(self: CronService, job_id: str, **kw: Any) -> bool:
        job = next(j for j in self.list_jobs(include_disabled=True) if j.id == job_id)
        if page_refresh.job_owner(job) is not None:
            raise OSError("crons.json is locked")
        return real_remove(self, job_id, **kw)

    with patch.object(CronService, "remove_job", remove), pytest.raises(SystemExit):
        _delete(agents_dir)
    out = capsys.readouterr()
    lines = out.out.splitlines()
    assert sum(line.startswith("Removed goal check-in: ") for line in lines) == len(CADENCES)
    assert out.err.splitlines() == [f"Error: could not remove the page refresh jobs of '{CREW}'"]


def test_a_sandboxed_delete_refuses_before_anything_is_removed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The cron store is read-only in the sandbox, so the delete must not commit first."""
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    _seed(agents_dir)
    jobs_before = _job_names()

    with patch("kiro_crew.sandbox_launch_mark.launched_in_sandbox", return_value=True):
        with pytest.raises(SystemExit) as exc:
            _delete(agents_dir)

    assert exc.value.code == 1
    assert "cannot run inside the agent sandbox" in capsys.readouterr().err
    assert CREW in KiroCrewConfig.load().agents
    assert (agents_dir / f"{CREW}.json").exists()
    assert _job_names() == jobs_before

"""Every remote command that may restart a crew's gateway runs on the restart budget.

Fixtures and the recording runner are ``test_instances_remote_update``'s own.
"""

from __future__ import annotations

import inspect

import pytest
from test_instances_remote_update import (
    _WHEN_IDLE,
    _busy,
    _finished,
    _manager,
    _patch_runner,
    _Runner,
)


@pytest.mark.asyncio
class TestRestartBudget:
    """Every remote command that may restart the gateway runs on the restart budget.

    The runner's own default covers an ssh connect plus a restart of about a
    minute with no margin, and its timeout reads as a failed restart of a crew
    that did come back. The idle-gated ``restart --when-idle --max-wait 0`` is
    one command whether it answers busy or restarts, so it carries the budget on
    every ask; a busy answer returns at once whatever the budget.
    """

    async def test_the_update_jobs_idle_gated_restart_and_its_polls(self, tmp_path, monkeypatch):
        from kiro_crew.instances.remote_update import (
            REMOTE_RESTART_TIMEOUT_SECS,
            REMOTE_UPDATE_TIMEOUT_SECS,
        )

        reg, mgr = _manager(tmp_path)
        reg.add(name="Box", ssh_host="box-alias", instance_id="box")
        runner = _Runner((0, ""), _busy(1, 0), (0, ""))
        _patch_runner(monkeypatch, runner)

        await mgr.start_remote_update("box")
        job = await _finished(mgr, "box")

        assert job["state"] == "succeeded"
        assert runner.calls[0][0].startswith("update")
        assert [sub for sub, _ in runner.calls[1:]] == [_WHEN_IDLE, _WHEN_IDLE]
        assert runner.calls[0][1]["timeout_secs"] == REMOTE_UPDATE_TIMEOUT_SECS
        assert runner.calls[1][1]["timeout_secs"] == REMOTE_RESTART_TIMEOUT_SECS
        assert runner.calls[2][1]["timeout_secs"] == REMOTE_RESTART_TIMEOUT_SECS
        await mgr.shutdown()

    async def test_the_update_jobs_forced_restart(self, tmp_path, monkeypatch):
        from kiro_crew.instances.remote_update import REMOTE_RESTART_TIMEOUT_SECS

        reg, mgr = _manager(tmp_path)
        reg.add(name="Box", ssh_host="box-alias", instance_id="box")
        runner = _Runner((0, ""))
        _patch_runner(monkeypatch, runner)

        await mgr.start_remote_update("box", force=True)
        job = await _finished(mgr, "box")

        assert job["state"] == "succeeded"
        assert [sub for sub, _ in runner.calls] == ["restart"]
        assert runner.calls[0][1]["timeout_secs"] == REMOTE_RESTART_TIMEOUT_SECS
        await mgr.shutdown()

    async def test_the_restart_routes_idle_gated_and_forced_restarts(self, tmp_path, monkeypatch):
        from kiro_crew.instances.remote_update import REMOTE_RESTART_TIMEOUT_SECS

        reg, mgr = _manager(tmp_path)
        reg.add(name="Box", ssh_host="box-alias", instance_id="box")
        runner = _Runner(_busy(2, 0), (0, ""), (0, ""))
        _patch_runner(monkeypatch, runner)

        busy = await mgr.restart_remote("box")
        idle = await mgr.restart_remote("box")
        forced = await mgr.restart_remote("box", force=True)

        assert busy["code"] == "busy" and idle["ok"] is True and forced["ok"] is True
        assert [sub for sub, _ in runner.calls] == [_WHEN_IDLE, _WHEN_IDLE, "restart"]
        assert [kw["timeout_secs"] for _, kw in runner.calls] == [REMOTE_RESTART_TIMEOUT_SECS] * 3
        await mgr.shutdown()

    async def test_an_ssm_restart_carries_the_same_budget(self, tmp_path, monkeypatch):
        from kiro_crew.instances.remote_update import REMOTE_RESTART_TIMEOUT_SECS

        reg, mgr = _manager(tmp_path)
        reg.add(
            name="Box",
            connection_method="ssm",
            ssm_target="i-0abc123456789def0",
            instance_id="box",
        )
        runner = _Runner((0, ""))
        _patch_runner(monkeypatch, runner)

        assert (await mgr.restart_remote("box", force=True))["ok"] is True
        assert runner.calls[0][0] == "restart"
        assert runner.calls[0][1]["timeout_secs"] == REMOTE_RESTART_TIMEOUT_SECS
        await mgr.shutdown()

    def test_the_budget_is_the_connect_ceiling_plus_the_restarts_own_stop_and_boot_limits(self):
        from kiro_crew import cli_server_restart as cli
        from kiro_crew.instances import remote_update as ru
        from kiro_crew.instances.constants import MINT_TIMEOUT_CEILING_SECS
        from kiro_crew.instances.ssm_token_mint import run_remote_kirocrew_ssm
        from kiro_crew.instances.token_mint import run_remote_kirocrew

        assert ru._RESTART_STOP_TIMEOUT_SECS == cli._RESTART_STOP_TIMEOUT
        assert ru._RESTART_READY_TIMEOUT_MAX_SECS == cli._RESTART_READY_TIMEOUT_MAX
        assert ru.REMOTE_RESTART_TIMEOUT_SECS == (
            MINT_TIMEOUT_CEILING_SECS + cli._RESTART_STOP_TIMEOUT + cli._RESTART_READY_TIMEOUT_MAX
        )
        # Longer than either runner's own default, sized for a token mint.
        for runner in (run_remote_kirocrew, run_remote_kirocrew_ssm):
            default = inspect.signature(runner).parameters["timeout_secs"].default
            assert ru.REMOTE_RESTART_TIMEOUT_SECS > default, runner.__name__

    def test_every_remote_command_must_name_its_budget(self):
        from kiro_crew.instances import ssh_tunnel_manager_remote_ops as ops

        budget = inspect.signature(ops._run_remote_subcommand).parameters["timeout_secs"]
        assert budget.kind is inspect.Parameter.KEYWORD_ONLY
        assert budget.default is inspect.Parameter.empty


#: What a crew with an update armed on it reports in its ``/api/status``.
_ARMED = (True, {"update_armed_at": 1764650000.0})


@pytest.mark.asyncio
class TestArmedUpdateBudget:
    """A crew that reports an armed update gets the apply budget on every restart command.

    Its new gateway applies the update before it serves, so a foreground or
    in-place restart there waits the apply bound before its ready window. The
    hub reads the crew's ``/api/status`` once per route call and once per idle
    wait; anything but a positive number in ``update_armed_at`` keeps the
    plain restart budget.
    """

    async def test_the_restart_routes_idle_gated_and_forced_restarts(self, tmp_path, monkeypatch):
        from kiro_crew.instances.remote_update import REMOTE_RESTART_APPLY_TIMEOUT_SECS

        reg, mgr = _manager(tmp_path, status=_ARMED)
        reg.add(name="Box", ssh_host="box-alias", instance_id="box")
        runner = _Runner((0, ""), (0, ""))
        _patch_runner(monkeypatch, runner)

        idle = await mgr.restart_remote("box")
        forced = await mgr.restart_remote("box", force=True)

        assert idle["ok"] is True and forced["ok"] is True
        assert [sub for sub, _ in runner.calls] == [_WHEN_IDLE, "restart"]
        assert [kw["timeout_secs"] for _, kw in runner.calls] == [
            REMOTE_RESTART_APPLY_TIMEOUT_SECS
        ] * 2
        assert mgr.status_reads == ["box", "box"]
        await mgr.shutdown()

    async def test_the_update_jobs_restart_now(self, tmp_path, monkeypatch):
        from kiro_crew.instances.remote_update import REMOTE_RESTART_APPLY_TIMEOUT_SECS

        reg, mgr = _manager(tmp_path, status=_ARMED)
        reg.add(name="Box", ssh_host="box-alias", instance_id="box")
        runner = _Runner((0, ""))
        _patch_runner(monkeypatch, runner)

        await mgr.start_remote_update("box", force=True)
        job = await _finished(mgr, "box")

        assert job["state"] == "succeeded"
        assert [sub for sub, _ in runner.calls] == ["restart"]
        assert runner.calls[0][1]["timeout_secs"] == REMOTE_RESTART_APPLY_TIMEOUT_SECS
        assert mgr.status_reads == ["box"]
        await mgr.shutdown()

    async def test_every_ask_of_the_update_jobs_idle_gated_restart(self, tmp_path, monkeypatch):
        from kiro_crew.instances.remote_update import (
            REMOTE_RESTART_APPLY_TIMEOUT_SECS,
            REMOTE_UPDATE_TIMEOUT_SECS,
        )

        reg, mgr = _manager(tmp_path, status=_ARMED)
        reg.add(name="Box", ssh_host="box-alias", instance_id="box")
        runner = _Runner((0, ""), _busy(1, 0), (0, ""))
        _patch_runner(monkeypatch, runner)

        await mgr.start_remote_update("box")
        job = await _finished(mgr, "box")

        assert job["state"] == "succeeded"
        assert runner.calls[0][0].startswith("update")
        assert runner.calls[0][1]["timeout_secs"] == REMOTE_UPDATE_TIMEOUT_SECS
        assert [sub for sub, _ in runner.calls[1:]] == [_WHEN_IDLE, _WHEN_IDLE]
        assert [kw["timeout_secs"] for _, kw in runner.calls[1:]] == [
            REMOTE_RESTART_APPLY_TIMEOUT_SECS
        ] * 2
        assert mgr.status_reads == ["box"]
        await mgr.shutdown()

    @pytest.mark.parametrize(
        "status",
        [
            (True, {}),
            (True, {"update_armed_at": None}),
            (True, {"update_armed_at": 0}),
            (True, {"update_armed_at": True}),
            (True, {"update_armed_at": "1"}),
            (True, ["update_armed_at"]),
            (False, {"code": "capability_peer_not_connected"}),
            RuntimeError("peer read failed"),
        ],
        ids=["empty", "null", "zero", "bool", "string", "not-a-dict", "failed-read", "raises"],
    )
    async def test_anything_but_an_armed_crew_keeps_the_restart_budget(
        self, tmp_path, monkeypatch, status
    ):
        from kiro_crew.instances.remote_update import REMOTE_RESTART_TIMEOUT_SECS

        reg, mgr = _manager(tmp_path, status=status)
        reg.add(name="Box", ssh_host="box-alias", instance_id="box")
        runner = _Runner((0, ""), (0, ""))
        _patch_runner(monkeypatch, runner)

        assert (await mgr.restart_remote("box"))["ok"] is True
        assert (await mgr.restart_remote("box", force=True))["ok"] is True
        assert [kw["timeout_secs"] for _, kw in runner.calls] == [REMOTE_RESTART_TIMEOUT_SECS] * 2
        assert mgr.status_reads == ["box", "box"]
        await mgr.shutdown()

    def test_the_apply_budget_is_the_restart_budget_plus_the_apply_bound(self):
        from kiro_crew import update_next_start
        from kiro_crew.instances import remote_update as ru

        assert ru.REMOTE_RESTART_APPLY_TIMEOUT_SECS == (
            ru.REMOTE_RESTART_TIMEOUT_SECS + update_next_start.APPLY_BOUND_SECS
        )

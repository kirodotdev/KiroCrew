"""A preflight that never ended still counts as one that may have made the host's files.

What is pinned: the owner's attach and check record ``probe_pending`` before the preflight
is sent and clear it with its outcome, so a gateway that stops inside one does not make a
later detach say nothing was made; and an ssh exit that may end a script already running
keeps the folder sentence too.
"""

from __future__ import annotations

import sys
from typing import Any

import pytest
from test_hosts_attach_routes import APP, _attach_body, _call
from test_hosts_attach_routes import world as _world_fixture

from kiro_crew.apps import hosts_attach as ha
from kiro_crew.dashboard import handlers_hosts_attach as routes

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")
world = _world_fixture


def _watch_preflight(world: Any, monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    seen: list[bool] = []
    preflight = ha.preflight

    async def watched(job: Any) -> Any:
        fresh = world.state.cloud_launch_store.get(job.id)
        seen.append(fresh.attach.get(ha.PROBE_PENDING) is True and ha.folder_made(fresh))
        return await preflight(job)

    monkeypatch.setattr(ha, "preflight", watched)
    return seen


@pytest.mark.asyncio
async def test_an_attach_and_a_check_mark_the_probe_until_it_ends(world, monkeypatch) -> None:
    seen = _watch_preflight(world, monkeypatch)
    status, body = await _call(
        world, "owner", "POST", routes.ATTACHED_PATH, _attach_body(acknowledged=True)
    )
    assert status == 201, body
    jid = body["job_id"]
    assert world.state.cloud_launch_store.get(jid).attach[ha.PROBE_PENDING] is False
    status, body = await _call(
        world, "owner", "POST", f"/api/hosts/attached/{jid}/check", {"app": APP}
    )
    assert status == 200, body
    assert seen == [True, True]
    assert world.state.cloud_launch_store.get(jid).attach[ha.PROBE_PENDING] is False


@pytest.mark.parametrize("code", ["ssh_failed", "control_wedged"])
def test_an_ssh_exit_that_may_end_a_running_script_keeps_the_folder(code) -> None:
    lost = {"ok": False, "reached": False, "code": code, "missing": ["x"]}
    assert ha.preflight_facts(lost)["folder_made"] is True


@pytest.mark.parametrize("code", ["cannot_reach", "auth_failed", "host_key_unknown"])
def test_an_ssh_exit_before_the_connection_made_nothing(code) -> None:
    refused = {"ok": False, "reached": False, "code": code, "missing": ["x"]}
    assert "folder_made" not in ha.preflight_facts(refused)

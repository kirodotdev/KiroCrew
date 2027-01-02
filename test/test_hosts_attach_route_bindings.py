"""The attach routes: what a confirmation is bound to, and what a per-host call is told.

What is pinned: a confirmation that sends back the account it showed attaches only that
account (the owner action card sends it too); a launch record that cannot be read is named
in the list and refuses a per-host call ``launch_record_unreadable``, never ``unknown_host``;
a target app name of more than one segment is ``unknown_app``, not a server error; a Check
row names the page; and an attach or a Check whose host was detached meanwhile is refused.
"""

from __future__ import annotations

import sys
import time
from typing import Any

import pytest
import test_hosts_attach_routes as base
from test_hosts_attach_routes import APP, PAGE, _attach_body, _attached, _call, _ops

from kiro_crew.apps import hosts_attach as ha
from kiro_crew.dashboard import handlers_hosts_attach as routes

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")
world = base.world


@pytest.mark.asyncio
async def test_a_confirmation_attaches_only_the_account_it_showed(world) -> None:
    status, shown = await _call(world, "owner", "POST", routes.ATTACHED_PATH, _attach_body())
    assert status == 400 and shown["remote_user"] == "fakeuser"
    body = _attach_body(acknowledged=True, remote_user="someone-else", hostname=shown["hostname"])
    status, answer = await _call(world, "owner", "POST", routes.ATTACHED_PATH, body)
    assert status == 400 and answer["code"] == routes.NOT_ACKNOWLEDGED
    assert answer["remote_user"] == "fakeuser" and "not the one shown" in answer["error"]
    assert world.state.cloud_launch_store.list() == []
    assert "changed=yes" in _ops(world, routes.ATTACH_OPERATION)[-1]["resources"]
    body = _attach_body(acknowledged=True, remote_user="fakeuser", hostname=shown["hostname"])
    status, answer = await _call(world, "owner", "POST", routes.ATTACHED_PATH, body)
    assert status == 201, answer


def test_the_owner_action_card_sends_the_account_it_showed() -> None:
    from kiro_crew.owner_actions.request_kinds import _attach_args

    args = {"destination": "builder@box", "port": 0, "label": ""}
    facts = {"install": "one", "user": "builder", "hostname": "box.example.test"}
    sent = _attach_args(args, facts, APP)
    assert sent["remote_user"] == "builder" and sent["hostname"] == "box.example.test"


@pytest.mark.asyncio
async def test_an_unreadable_record_is_named_not_answered_as_gone(world) -> None:
    jid = await _attached(world)
    path = world.state.cloud_launch_store._root / f"{jid}.json"
    path.write_text("{not json", encoding="utf-8")
    status, body = await _call(world, "owner", "GET", routes.ATTACHED_PATH)
    assert status == 200 and body["hosts"] == [] and body["unreadable"] == [jid]
    for action in ("check", "detach"):
        status, body = await _call(
            world, "owner", "POST", f"/api/hosts/attached/{jid}/{action}", {"app": APP}
        )
        assert status == 409 and body["code"] == "launch_record_unreadable", (action, body)


def test_a_target_name_of_two_segments_is_no_app(tmp_path, monkeypatch) -> None:
    from kiro_crew.owner_actions import kinds_hosts

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    assert kinds_hosts.app_refusal("team/tool")[0] == kinds_hosts.UNKNOWN_APP


@pytest.mark.asyncio
async def test_a_check_row_names_the_page(world) -> None:
    jid = await _attached(world)
    path = f"/api/hosts/attached/{jid}/check"
    status, _ = await _call(world, "owner", "POST", path, {"app": APP, "page_app": PAGE})
    assert status == 200
    (row,) = _ops(world, routes.CHECK_OPERATION)
    assert row["outcome"] == "allowed" and f"page={PAGE}" in row["resources"]


def _detached_while_checked(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    real = ha.preflight

    async def then_detached(job: Any) -> dict:
        answer = await real(job)
        fresh = world.state.cloud_launch_store.get(job.id)
        fresh.removal_requested_at = time.time()
        world.state.cloud_launch_store.save(fresh)
        return answer

    monkeypatch.setattr(ha, "preflight", then_detached)


@pytest.mark.asyncio
async def test_a_check_of_a_host_detached_meanwhile_is_refused(world, monkeypatch) -> None:
    jid = await _attached(world)
    _detached_while_checked(world, monkeypatch)
    path = f"/api/hosts/attached/{jid}/check"
    status, body = await _call(world, "owner", "POST", path, {"app": APP, "page_app": PAGE})
    assert status == 409 and body["code"] == "unknown_host"
    (row,) = _ops(world, routes.CHECK_OPERATION)
    assert row["outcome"] == "denied" and f"page={PAGE}" in row["resources"]


@pytest.mark.asyncio
async def test_an_attach_of_a_host_detached_meanwhile_is_refused(world, monkeypatch) -> None:
    _detached_while_checked(world, monkeypatch)
    status, body = await _call(
        world, "owner", "POST", routes.ATTACHED_PATH, _attach_body(acknowledged=True)
    )
    assert status == 409 and body["code"] == "unknown_host"
    assert [r["outcome"] for r in _ops(world, routes.ATTACH_OPERATION)] == ["denied"]


@pytest.mark.asyncio
async def test_a_check_refused_for_a_detach_leaves_the_last_preflight(world) -> None:
    """No check ran, so its refusal is not what the detach reads the host's facts from."""
    jid = await _attached(world)
    before = world.state.cloud_launch_store.get(jid)
    before.removal_requested_at = 0.0
    world.state.cloud_launch_store.save(before)
    kept = before.attach["preflight"]
    world.state.cloud_launch_store.keep_removal_request(jid, time.time())
    path = f"/api/hosts/attached/{jid}/check"
    status, _ = await _call(world, "owner", "POST", path, {"app": APP})
    assert status in (404, 409)
    assert world.state.cloud_launch_store.get(jid).attach["preflight"] == kept

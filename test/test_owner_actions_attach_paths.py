"""An attach, a check and a detach answer the same on the owner's page and as an owner action.

The page routes (``dashboard/handlers_hosts_attach.py``) and an owner action a chat asked
for (``owner_actions.executor.perform`` with ``via=card``) both run
``owner_actions/kinds_hosts.py``. What is pinned here is that both carry what an attached
host's record and view hold: the default name ``user@host[:port]``,
``attach.destination``, the preflight's ``reached`` kept as ``attach.folder_made``,
``can_run_pods``, the port on the audit row, and the "nothing was made" detach sentence
for a host the product never reached. The card's line names the host the same way.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

import pytest
from test_hosts_attach_routes import _attach_body, _call, _ops, world  # noqa: F401

from kiro_crew.apps import hosts_attach as ha
from kiro_crew.dashboard import handlers_hosts_attach as routes
from kiro_crew.owner_actions import executor
from kiro_crew.owner_actions.model import Actor
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")

APP = "fleet-app"


async def _by_card(world: Any, kind: str, args: dict) -> tuple[int, dict]:  # noqa: F811
    return await executor.perform(world.state, kind, args, Actor(via="card", app=APP, tool="t"))


def _attached_view(answer: dict) -> dict:
    host = answer["host"]
    assert host["removal"] == "detach"
    return host


@pytest.mark.parametrize("path", ["page", "card"])
@pytest.mark.asyncio
async def test_both_paths_attach_with_the_round_13_record(world, path) -> None:  # noqa: F811
    body = _attach_body(acknowledged=True, port=2222)
    if path == "page":
        status, answer = await _call(world, "owner", "POST", routes.ATTACHED_PATH, body)
    else:
        body.pop("page_app")
        status, answer = await _by_card(world, "host.attach", body)
    assert status == 201, answer
    host = _attached_view(answer)
    assert host["label"] == "fakeuser@box.example.test:2222"
    assert host["attach"]["destination"] == "builder@box.example.test"
    assert answer["preflight"]["reached"] is True and host["can_run_pods"] is True
    (job,) = world.state.cloud_launch_store.list()
    assert job.attach["folder_made"] is True
    (row,) = _ops(world, routes.ATTACH_OPERATION)
    assert "port=2222" in row["resources"] and f"via={path}" in row["resources"]


@pytest.mark.parametrize("path", ["page", "card"])
@pytest.mark.asyncio
async def test_both_paths_check_keep_the_folder_made_flag(world, path) -> None:  # noqa: F811
    status, answer = await _call(
        world, "owner", "POST", routes.ATTACHED_PATH, _attach_body(acknowledged=True)
    )
    job_id = answer["job_id"]
    ask = {"app": APP, "job_id": job_id}
    if path == "page":
        status, answer = await _call(
            world, "owner", "POST", f"{routes.ATTACHED_PATH}/{job_id}/check", {"app": APP}
        )
    else:
        status, answer = await _by_card(world, "host.check", ask)
    assert status == 200 and answer["preflight"]["reached"] is True
    assert world.state.cloud_launch_store.get(job_id).attach["folder_made"] is True


@pytest.mark.parametrize("path", ["page", "card"])
@pytest.mark.asyncio
async def test_both_paths_say_nothing_was_made_on_a_host_never_reached(
    world, path, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.setenv("FAKE_SSH_FAIL", "ssh: Could not resolve hostname box: Name not known")
    status, answer = await _call(
        world, "owner", "POST", routes.ATTACHED_PATH, _attach_body(acknowledged=True)
    )
    assert status == 201 and answer["preflight"]["reached"] is False
    job_id = answer["job_id"]
    if path == "page":
        status, answer = await _call(
            world, "owner", "POST", f"{routes.ATTACHED_PATH}/{job_id}/detach", {"app": APP}
        )
    else:
        status, answer = await _by_card(world, "host.detach", {"app": APP, "job_id": job_id})
    assert status == 200 and answer["left_behind"] == ha.NOTHING_MADE


@pytest.mark.parametrize("path", ["page", "card"])
@pytest.mark.asyncio
async def test_both_paths_attach_for_the_install_they_looked_at(
    world, path, monkeypatch  # noqa: F811
) -> None:
    """The command line can install the app anew without the lock of this process."""
    from kiro_crew.owner_actions import kinds_hosts

    install = {"now": "one"}
    monkeypatch.setattr(ha, "current_install", lambda _app: install["now"])

    def _offered() -> bool:
        install["now"] = "two"
        return True

    monkeypatch.setattr(kinds_hosts, "attach_lane_offered", _offered)
    body = _attach_body(acknowledged=True)
    if path == "page":
        status, answer = await _call(world, "owner", "POST", routes.ATTACHED_PATH, body)
    else:
        body.pop("page_app")
        status, answer = await _by_card(world, "host.attach", body)
    assert status == 400 and answer["code"] == ha.UNKNOWN_APP
    assert world.state.cloud_launch_store.list() == []


@pytest.mark.parametrize("end", ["detached", "uninstalled"])
@pytest.mark.parametrize("path", ["page", "card"])
@pytest.mark.asyncio
async def test_a_machine_detached_while_it_is_checked_is_no_success(
    world, path, end, monkeypatch  # noqa: F811
) -> None:
    """An uninstall only asks for the detach; the sweep does it later. A detach that starts
    while the check runs waits for it to end."""
    detaches: list[Any] = []

    async def detached_meanwhile(job: Any) -> dict:
        if end == "detached":
            detaches.append(asyncio.ensure_future(ha.detach(world.state, job)))
            store = world.state.cloud_launch_store
            await async_wait_until(lambda: store.get(job.id).removal_requested_at)
            assert not detaches[0].done()
        else:
            ha.ask_to_detach(world.state.cloud_launch_store, APP)
        return {"ok": True, "reached": True}

    monkeypatch.setattr(ha, "preflight", detached_meanwhile)
    body = _attach_body(acknowledged=True)
    if path == "page":
        status, answer = await _call(world, "owner", "POST", routes.ATTACHED_PATH, body)
    else:
        body.pop("page_app")
        status, answer = await _by_card(world, "host.attach", body)
    assert status == 409 and answer["code"] == "unknown_host"
    for detach in detaches:
        assert (await asyncio.wait_for(detach, FALLBACK_TIMEOUT_SECS))[0].removed_at


@pytest.mark.asyncio
async def test_a_detach_waits_for_the_first_check_of_the_machine(
    world, monkeypatch  # noqa: F811
) -> None:
    """The first check makes the pods folder: a detach during it says that it did."""
    read, waited = asyncio.Event(), asyncio.Event()
    real_made, real_runs = ha.folder_made, getattr(ha, "work_runs", None)

    def made(job: Any) -> bool:
        read.set()
        return real_made(job)

    def runs(state: Any, job_id: str) -> bool:
        said = bool(real_runs is not None and real_runs(state, job_id))
        if said:
            waited.set()
        return said

    async def checking(_job: Any) -> dict:
        # Ends once the detach read what was made, or waits for this check: whichever first.
        ends = [asyncio.ensure_future(read.wait()), asyncio.ensure_future(waited.wait())]
        await asyncio.wait(ends, return_when=asyncio.FIRST_COMPLETED)
        for each in ends:
            each.cancel()
        return {"ok": True, "reached": True}

    monkeypatch.setattr(ha, "folder_made", made)
    monkeypatch.setattr(ha, "work_runs", runs, raising=False)
    monkeypatch.setattr(ha, "preflight", checking)
    body = _attach_body(acknowledged=True)
    attach = asyncio.ensure_future(_call(world, "owner", "POST", routes.ATTACHED_PATH, body))
    await async_wait_until(lambda: world.state.cloud_launch_store.list())
    (job,) = world.state.cloud_launch_store.list()
    where = f"{routes.ATTACHED_PATH}/{job.id}/detach"
    status, answer = await _call(world, "owner", "POST", where, {"app": APP})
    assert status == 200 and answer["left_behind"] != ha.NOTHING_MADE
    assert (await asyncio.wait_for(attach, FALLBACK_TIMEOUT_SECS))[0] == 409


@pytest.mark.asyncio
async def test_a_yes_is_for_the_install_that_the_question_named(world) -> None:  # noqa: F811
    body = _attach_body(acknowledged=True)
    body.pop("page_app")
    for which in ("install", "asking_install"):
        status, answer = await _by_card(world, "host.attach", {**body, which: "an-earlier-one"})
        assert status == 400 and answer["code"] == ha.UNKNOWN_APP
        assert world.state.cloud_launch_store.list() == []
    status, answer = await _by_card(world, "host.attach", {**body, "install": f"one-{APP}"})
    assert status == 201, answer
    (job,) = world.state.cloud_launch_store.list()
    assert job.attach["install"] == job.attach["asked_install"] == f"one-{APP}"


@pytest.mark.parametrize("path", ["page", "card"])
@pytest.mark.asyncio
async def test_a_machine_of_an_earlier_install_is_detached_and_not_checked(
    world, path, monkeypatch  # noqa: F811
) -> None:
    status, answer = await _call(
        world, "owner", "POST", routes.ATTACHED_PATH, _attach_body(acknowledged=True)
    )
    job_id = answer["job_id"]
    monkeypatch.setattr(ha, "current_install", lambda _app: "two")
    for kind, wanted in (("check", 404), ("detach", 200)):
        if path == "page":
            where = f"{routes.ATTACHED_PATH}/{job_id}/{kind}"
            status, answer = await _call(world, "owner", "POST", where, {"app": APP})
        else:
            status, answer = await _by_card(world, f"host.{kind}", {"app": APP, "job_id": job_id})
        assert status == wanted, answer


def test_the_cards_line_names_the_host_by_its_default_name() -> None:
    from kiro_crew.owner_actions.request_kinds import _line_attach

    facts = {
        "destination": "kc-attach",
        "name": "dev@127.0.0.1:2222",
        "user": "dev",
        "host_key_checked": True,
    }
    line = _line_attach(facts, "Fleet")
    assert line.startswith("Fleet asks to attach dev@127.0.0.1:2222 (ssh destination kc-attach,")
    assert "runs as dev" in line
    same = _line_attach({**facts, "name": "kc-attach"}, "Fleet")
    assert "ssh destination" not in same


def test_resolving_a_destination_gives_the_default_name(world) -> None:  # noqa: F811
    from kiro_crew.owner_actions.kinds_hosts import resolve_destination

    facts = asyncio.run(resolve_destination("builder@box.example.test", 2222))
    assert facts["name"] == "fakeuser@box.example.test:2222"


@pytest.mark.parametrize("path", ["page", "card"])
@pytest.mark.asyncio
async def test_both_paths_refuse_where_the_attach_lane_is_not_offered(
    world, path, monkeypatch  # noqa: F811
) -> None:
    from kiro_crew.apps import hosts_sdk as hosts

    monkeypatch.setattr(hosts, "runs_here", lambda lane: not getattr(lane, "posix_only", True))
    body = _attach_body(acknowledged=True)
    if path == "page":
        status, answer = await _call(world, "owner", "POST", routes.ATTACHED_PATH, body)
    else:
        body.pop("page_app")
        status, answer = await _by_card(world, "host.attach", body)
    assert status == 400 and answer["code"] == hosts.UNKNOWN_PROVIDER
    assert world.state.cloud_launch_store.list() == []

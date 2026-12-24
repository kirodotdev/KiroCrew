"""A server on the front is Kiro Crew's own by its launch, never by its name alone.

Kiro Crew's own servers skip the wait for the organization's sandbox rule. A person's
server declared under one of their names is another server: a first grant leaves it on its
stub, which the engine starts or refuses as on main, and where a grant does hold it (a
re-grant after its launch changed) its requests wait for the rule like any other's.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from typing import Any, Optional

import pytest
import pytest_asyncio
from mcp_http_front_helpers import grant_frame, release, start_front

from kiro_crew.mcp_gateway import gatewayd, gatewayd_fabric, http_front, http_rule
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.testing.wait import finished

TOKEN = "a7" * 32


def _argv(server: str) -> list[str]:
    return ["--server", server, "--target-hash", "h", "--work-dir", "/w"]


def _frame(*servers: str, **more: Any) -> dict[str, Any]:
    return {
        **grant_frame(
            TOKEN, "stub-29", "dashboard:c1", servers={name: _argv(name) for name in servers}
        ),
        **more,
    }


@pytest_asyncio.fixture
async def front(monkeypatch):
    monkeypatch.setattr(
        http_front, "_register_for", lambda name, *_a: {"server_name": name, "poolable": True}
    )
    monkeypatch.setattr(http_front, "_open_ahead", lambda _grant: None)
    await start_front(None)
    yield http_front
    await http_front.stop()
    release()


async def _granted(frame: dict[str, Any]) -> dict[str, Any]:
    prepared = await http_front.prepare_per_chat(frame, os.getpid(), os.getpid())
    return http_front.apply_grant(frame, os.getpid(), os.getpid(), prepared)


@pytest.mark.asyncio
async def test_rf_row_29_another_server_under_a_crew_name_keeps_its_stub(front):
    async def attested(register: dict[str, Any]) -> bool:
        return register["server_name"] != "kirocrew-core"

    front._STATE["attested"] = attested
    front._STATE["backend_up"] = lambda _register: True
    answer = await _granted(_frame("kirocrew-core", "kirocrew-cron", "third"))
    assert answer["served"] == ["kirocrew-cron", "third"]
    (grant,) = front._GRANTS.values()
    assert grant.own == {"kirocrew-cron"}


@pytest.mark.asyncio
async def test_rf_row_29_one_a_regrant_holds_waits_for_the_rule(front, monkeypatch):
    async def attested(_register: dict[str, Any]) -> bool:
        return False

    front._STATE["attested"] = attested
    await _granted(_frame("kirocrew-core", regrant=True))
    (grant,) = front._GRANTS.values()
    asked = asyncio.ensure_future(http_rule.held_back(grant, "kirocrew-core"))
    await asyncio.sleep(0)
    assert not asked.done()  # an own server is answered at once
    http_rule._put(grant, http_rule.HAND_BACK)
    assert "sandbox" in str(await finished(asked, "the rule"))


@pytest.mark.asyncio
async def test_rf_row_29_a_check_that_fails_is_not_an_answer_for_it(front):
    async def attested(_register: dict[str, Any]) -> bool:
        raise OSError("config unreadable")

    front._STATE["attested"] = attested
    answer = await _granted(_frame("kirocrew-core"))
    assert answer["served"] == []


class _Pool:
    def __init__(self, backend: Any = None) -> None:
        self.backend = backend

    async def get(self, _key: Any) -> Any:
        return self.backend


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "running, checked, own",
    [(True, None, True), (False, None, False), (None, True, True), (None, False, False)],
)
async def test_rf_row_29_the_daemon_asks_its_spawn_check(
    monkeypatch, running: Optional[bool], checked: Optional[bool], own: bool
):
    """A running backend answers for its launch; else the target is checked as at a spawn."""
    monkeypatch.setattr(
        PoolKey, "from_register", lambda _r: SimpleNamespace(server_name="kirocrew-core")
    )
    probes: list[Any] = []

    async def fake_start(*args: Any) -> int:
        probes.append(args[-1])
        return 1

    monkeypatch.setattr(http_front, "start", fake_start)
    monkeypatch.setattr(gatewayd_fabric.http_listener, "adopt_handed", lambda _fd: object())
    monkeypatch.setattr(gatewayd_fabric.backend_record, "set_target", lambda *_a: None)
    asked: list[str] = []

    async def resolve(_resolver: Any, _key: Any) -> Any:
        return "/bin/launcher", ["mcp-core"], {}, "/w"

    def spawns_own(name: str, *_a: Any, **_k: Any) -> Any:
        asked.append(name)
        return checked

    monkeypatch.setattr(gatewayd, "_resolve_target_off_loop", resolve)
    monkeypatch.setattr(gatewayd, "_spawns_own_control_plane", spawns_own)
    backend = None if running is None else SimpleNamespace(is_alive=True, control_plane=running)
    await gatewayd_fabric.start_front(
        None, 3, "/sock", _Pool(backend), gatewayd_fabric.logging.getLogger("t"), object()
    )
    assert await probes[0]({"server_name": "kirocrew-core"}) is own
    assert asked == ([] if running is not None else ["kirocrew-core"])


@pytest.mark.asyncio
@pytest.mark.parametrize("newer", ["regrant", "http_rule"])
async def test_a_regrant_prepared_late_keeps_the_newer_verdict(front, newer):
    """A re-grant whose answer timed out is still being prepared when the rule changes."""
    front._STATE["backend_up"] = lambda _register: True
    me = os.getpid()
    old = _frame("third", regrant=True, rule=http_rule.NOT_IN_FORCE)
    late = await http_front.prepare_per_chat(old, me, me)
    await _granted(old)
    (grant,) = front._GRANTS.values()
    if newer == "regrant":
        await _granted(dict(old, rule=http_rule.STOPPED))
    else:
        changed = {"stub_session_token": "stub-29", "rule": http_rule.STOPPED}
        assert http_rule.apply_rule(changed, me, me)["grants"] == 1
    assert http_front.apply_grant(old, me, me, late)["type"] == "http-granted"
    assert grant.rule == http_rule.STOPPED
    # One that arrived after it is taken.
    await _granted(old)
    assert grant.rule == http_rule.NOT_IN_FORCE

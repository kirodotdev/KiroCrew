"""With the runtime fabric off, a session start hands on main's stubs.

Main's ``session/new`` stamps only a person's start priority on its pooled stubs,
and main's ``session/load`` stamps nothing. The conductor origin (a conductor spec,
or a session that owns a work ledger) is the fabric's: off, a start reads no ledger,
keeps no ``turn_class`` row and writes no origin onto a stub. The same holds for the
stub token a start notes for an HTTP grant, which only the fabric mints.
"""

from __future__ import annotations

from typing import Any

import pytest
from work_ledger_helpers import _isolated_home  # noqa: F401 -- autouse data-home pin
from work_ledger_helpers import CONDUCTOR

from kiro_crew import turn_class
from kiro_crew import work_ledger as wl
from kiro_crew.call_origin import ORIGIN_ENV
from kiro_crew.mcp_gateway import http_session
from kiro_crew.mcp_gateway.session_servers import attach_stub_start_priority
from kiro_crew.start_priority import StartPriority

#: (agent, session key): a plain agent, a conductor spec, a ledger owner.
STARTS = [
    ("worker", "chat-9-plain"),
    ("kirocrew-conductor", "chat-8-spec"),
    ("worker", CONDUCTOR),
]
IDS = ["plain", "conductor-spec", "ledger-owner"]
PRIORITIES = [StartPriority.BACKGROUND, StartPriority.FOREGROUND]


class _Reached(Exception):
    """The array reached the step after the stamp; the start goes no further."""


def _entries() -> list[dict[str, Any]]:
    return [{"name": "kirocrew-core", "command": "kirocrew", "env": []}]


@pytest.fixture
def started(monkeypatch, tmp_path):
    """A runtime whose start stops right after the pooled stubs are stamped, and
    the ledger reads the start made."""
    from acp_runtime_helpers import _make_runtime

    import kiro_crew.acp.runtime as acp_runtime

    wl.ensure_conductor(CONDUCTOR, goal="g")
    turn_class.forget()
    reads: list[str] = []
    for name in ("read_conductor", "read_binding"):
        real = getattr(wl, name)
        monkeypatch.setattr(
            wl, name, lambda *a, _real=real, _n=name, **k: (reads.append(_n), _real(*a, **k))[1]
        )
    monkeypatch.setattr(
        acp_runtime,
        "_pooled_session_servers_and_ref_spec",
        lambda *_a, **_kw: (_entries(), None, (), ()),
    )
    handed_on: list[list[dict[str, Any]]] = []

    async def _next_step(pooled: list[dict[str, Any]], *_a: Any, **_kw: Any) -> Any:
        handed_on.append(pooled)
        raise _Reached

    rt, _reader, _proc = _make_runtime()
    rt._work_dir = tmp_path
    rt._can_load_session = True
    monkeypatch.setattr(rt, "_unpooled_control_planes", _next_step)
    return rt, handed_on, reads


def _assert_as_main(handed: list[dict[str, Any]], expected, reads: list[str]) -> None:
    assert handed == expected
    assert not any(e.get("name") == ORIGIN_ENV for s in handed for e in s.get("env") or [])
    assert reads == []
    assert turn_class._CACHE == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("priority", PRIORITIES, ids=["background", "person"])
@pytest.mark.parametrize(("agent", "key"), STARTS, ids=IDS)
async def test_off_a_new_session_stamps_only_its_start_priority(
    started, tmp_path, agent, key, priority, monkeypatch
):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    rt, handed_on, reads = started
    with pytest.raises(_Reached):
        await rt.create_session(cwd=tmp_path, agent=agent, session_key=key, start_priority=priority)
    _assert_as_main(handed_on[0], attach_stub_start_priority(_entries(), priority), reads)


@pytest.mark.asyncio
@pytest.mark.parametrize("priority", PRIORITIES, ids=["background", "person"])
@pytest.mark.parametrize(("agent", "key"), STARTS, ids=IDS)
async def test_off_a_loaded_session_stamps_nothing(
    started, tmp_path, agent, key, priority, monkeypatch
):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    rt, handed_on, reads = started
    with pytest.raises(_Reached):
        await rt.load_session(
            "", "s-1", cwd=tmp_path, agent=agent, session_key=key, start_priority=priority
        )
    _assert_as_main(handed_on[0], _entries(), reads)


def test_off_a_session_notes_no_stub_token_and_its_end_sends_no_revoke(monkeypatch):
    """Off no grant is minted, so main sends gatewayd nothing when a session ends."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from types import SimpleNamespace

    sent: list[str] = []
    monkeypatch.setattr(http_session, "_spawn_revoke", lambda _sock, stub: sent.append(stub))
    rt = SimpleNamespace(_mcp_gateway_socket="/sock")
    http_session.note_http_session(rt, "s-1", "stub-1")
    http_session.revoke_http_session(rt, "s-1")
    assert vars(rt) == {"_mcp_gateway_socket": "/sock"}
    assert [s for s in sent if s] == []


def test_on_a_session_end_revokes_the_token_it_noted(monkeypatch, runtime_fabric_on):
    from types import SimpleNamespace

    sent: list[str] = []
    monkeypatch.setattr(http_session, "_spawn_revoke", lambda _sock, stub: sent.append(stub))
    rt = SimpleNamespace(_mcp_gateway_socket="/sock")
    http_session.note_http_session(rt, "s-1", "stub-1")
    http_session.revoke_http_session(rt, "s-1")
    assert sent == ["stub-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("load", [False, True], ids=["new", "load"])
@pytest.mark.parametrize(("agent", "key"), STARTS[1:], ids=IDS[1:])
async def test_on_both_starts_name_a_conductor(
    started, tmp_path, runtime_fabric_on, agent, key, load
):
    rt, handed_on, _reads = started
    with pytest.raises(_Reached):
        if load:
            await rt.load_session("", "s-1", cwd=tmp_path, agent=agent, session_key=key)
        else:
            await rt.create_session(cwd=tmp_path, agent=agent, session_key=key)
    origins = [e for s in handed_on[0] for e in s.get("env") or [] if e.get("name") == ORIGIN_ENV]
    assert [e["value"] for e in origins] == ["conductor"]

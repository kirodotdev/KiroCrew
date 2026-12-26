"""The daemon's owner check does not take a pid number alone as the owner.

``_owner_sender_refusal`` admits a frame from the owner pid or from a process the
owner exec-supervises. Two gaps let another process at this uid pass it:

* the owner pid was recycled: the owning gateway exited and another process took
  its number before the owner-liveness sweeper stopped the daemon. The start time
  read before the bind (``gatewayd._OWNER_START_TIME``) must still match.
* the owner runs Python through the dynamic loader, so its image reads as the
  loader, not as Python, and the exec-supervisor walk took the gateway for a
  supervising launcher: every process under it passed as the owner's successor.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway.daemon import control

OWNER_PID = os.getpid()


class _Writer:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def write(self, data: bytes) -> None:
        self.sent.append(json.loads(data.decode("utf-8")))

    async def drain(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _daemon(_floor_monkeypatch):
    _floor_monkeypatch.setattr(gw, "_OWNER_PID", OWNER_PID)
    _floor_monkeypatch.setattr(gw, "_OWNER_START_TIME", "owner-start")
    _floor_monkeypatch.setattr(gw, "SecurityEventLog", lambda: MagicMock())
    _floor_monkeypatch.setattr(control.socketsec, "PEER_IDENTITY_SUPPORTED", True)
    _floor_monkeypatch.setattr(control.socketsec, "get_peer_pid", lambda _w: OWNER_PID)


async def _stand_down() -> tuple[dict[str, Any], asyncio.Event]:
    """Send a ``stand-down`` from the patched peer pid; the reply and the stop event."""
    writer, stop = _Writer(), asyncio.Event()
    frame = {"type": "stand-down", "caller_fingerprint": "not-this-code"}
    assert await control._serve_control_frame(frame, writer, MagicMock(), stop_event=stop)
    assert len(writer.sent) == 1
    return writer.sent[0], stop


# ── a recycled owner pid ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_process_that_took_the_owners_pid_number_is_not_the_owner(monkeypatch) -> None:
    monkeypatch.setattr(gw, "_get_process_start_id", lambda pid: "a-later-process")
    reply, stop = await _stand_down()
    assert reply["type"] == "stand-down-rejected"
    assert "no longer runs the process that started this daemon" in reply["reason"]
    assert not stop.is_set()


@pytest.mark.asyncio
async def test_an_owner_pid_whose_start_time_cannot_be_read_now_is_not_the_owner(
    monkeypatch,
) -> None:
    monkeypatch.setattr(gw, "_get_process_start_id", lambda pid: None)
    reply, stop = await _stand_down()
    assert reply["type"] == "stand-down-rejected"
    assert not stop.is_set()


@pytest.mark.asyncio
async def test_the_owner_with_its_own_start_time_is_still_the_owner(monkeypatch) -> None:
    monkeypatch.setattr(gw, "_get_process_start_id", lambda pid: "owner-start")
    reply, stop = await _stand_down()
    assert reply["type"] == "standing-down"
    assert stop.is_set()


@pytest.mark.asyncio
async def test_an_owner_whose_start_time_was_never_read_keeps_the_pid_rule(monkeypatch) -> None:
    monkeypatch.setattr(gw, "_OWNER_START_TIME", None)

    def _unexpected(pid: int) -> str:
        raise AssertionError("no baseline: the start time is not read again")

    monkeypatch.setattr(gw, "_get_process_start_id", _unexpected)
    reply, stop = await _stand_down()
    assert reply["type"] == "standing-down"
    assert stop.is_set()


@pytest.mark.asyncio
async def test_an_exec_successor_of_a_recycled_owner_pid_is_refused(monkeypatch) -> None:
    successor = OWNER_PID + 1
    monkeypatch.setattr(control.socketsec, "get_peer_pid", lambda _w: successor)
    monkeypatch.setattr(control.platform_compat, "is_exec_supervisor_of", lambda *_a: True)
    monkeypatch.setattr(gw, "_get_process_start_id", lambda pid: "a-later-process")
    reply, stop = await _stand_down()
    assert reply["type"] == "stand-down-rejected"
    assert not stop.is_set()


# ── a loader-run owner ────────────────────────────────────────────

LOADER_OWNER, AGENT_SHELL, TOOL_PROCESS = 2_000_101, 2_000_102, 2_000_103
LOADER = "/lib64/ld-linux-x86-64.so.2"


def _tree(monkeypatch, images: dict[int, str], parents: dict[int, int]) -> None:
    monkeypatch.setattr(platform_compat, "process_executable_path", lambda pid: images.get(pid))
    monkeypatch.setattr(platform_compat, "get_ppid", lambda pid: parents.get(pid, -1))


def test_a_loader_run_owner_does_not_supervise_its_grandchild(monkeypatch) -> None:
    _tree(
        monkeypatch,
        {LOADER_OWNER: LOADER, AGENT_SHELL: "/usr/bin/bash", TOOL_PROCESS: "/usr/bin/nc"},
        {TOOL_PROCESS: AGENT_SHELL, AGENT_SHELL: LOADER_OWNER, LOADER_OWNER: 1},
    )
    assert platform_compat.is_exec_supervisor_of(LOADER_OWNER, TOOL_PROCESS) is False


def test_a_loader_run_owner_does_not_supervise_its_child(monkeypatch) -> None:
    _tree(
        monkeypatch,
        {LOADER_OWNER: LOADER, AGENT_SHELL: "/usr/bin/bash"},
        {AGENT_SHELL: LOADER_OWNER, LOADER_OWNER: 1},
    )
    assert platform_compat.is_exec_supervisor_of(LOADER_OWNER, AGENT_SHELL) is False


def test_a_loader_run_process_between_supervisor_and_successor_refuses(monkeypatch) -> None:
    supervisor = 2_000_110
    _tree(
        monkeypatch,
        {supervisor: "/home/u/.toolbox/bin/toolbox-exec", LOADER_OWNER: LOADER},
        {AGENT_SHELL: LOADER_OWNER, LOADER_OWNER: supervisor, supervisor: 1},
    )
    assert platform_compat.is_exec_supervisor_of(supervisor, AGENT_SHELL) is False


def test_a_native_launcher_still_supervises_its_restarted_gateway(monkeypatch) -> None:
    supervisor, successor = 2_000_110, 2_000_111
    _tree(
        monkeypatch,
        {supervisor: "/home/u/.toolbox/bin/toolbox-exec", successor: LOADER},
        {successor: supervisor, supervisor: 1},
    )
    assert platform_compat.is_exec_supervisor_of(supervisor, successor) is True


@pytest.mark.parametrize(
    "exe, is_loader",
    [
        ("/lib64/ld-linux-x86-64.so.2", True),
        ("/lib/ld-linux-aarch64.so.1", True),
        ("/lib/ld-musl-x86_64.so.1", True),
        ("/usr/lib64/ld-2.26.so", True),
        ("/lib64/ld64.so.2", True),
        ("/lib/ld64.so.1", True),
        ("/usr/lib/x86_64-linux-musl/libc.so", True),
        ("/lib/libc.musl-x86_64.so.1", True),
        ("/usr/lib/libcrypto.so.3", False),
        ("/usr/lib/ld.so", True),
        ("/home/u/.toolbox/bin/toolbox-exec", False),
        ("/usr/bin/ldd", False),
        ("/usr/bin/python3.12", False),
    ],
)
def test_what_counts_as_a_dynamic_loader_image(exe: str, is_loader: bool) -> None:
    assert platform_compat._is_dynamic_loader_path(exe) is is_loader

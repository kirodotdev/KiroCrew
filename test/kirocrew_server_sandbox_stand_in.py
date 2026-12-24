"""A sandbox service on this computer that speaks E2B's API, for journeys that need one.

Run as a program, so the server, the gateway and a browser all reach it over HTTP::

    python kirocrew_server_sandbox_stand_in.py --dir <folder> --ready <file>

It writes its address to ``--ready`` once it listens (port 0, loopback). A sandbox
is a folder and the processes started in it, each a real one: what the pool runs
there is run, suspending one stops them (``SIGSTOP``), bringing it back continues
them, and killing one ends them. Linux only: it finds a sandbox's processes by the
mark their environment carries, in ``/proc``.

``GET /stand-in/sandboxes`` answers each sandbox and its state, for a test to read.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import shutil
import signal
import struct
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiohttp import web
from spawn_test_helpers import unblocked_signals

API_KEY = "stand-in-key"
MARK = "KIROCREW_STAND_IN_SANDBOX"
#: Where the provider's client puts the sandbox's id: ``49983-<id>.<domain>``.
_DAEMON_PREFIX = "49983-"


@dataclass
class Box:
    id: str
    folder: Path
    metadata: dict[str, str]
    started: float
    ends: float
    state: str = "running"
    #: Every state it has been in, oldest first.
    seen: list[str] = field(default_factory=lambda: ["running"])

    def to(self, state: str) -> None:
        self.state = state
        self.seen.append(state)


def _when(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def _frame(message: dict[str, Any], flags: int = 0) -> bytes:
    data = json.dumps(message).encode()
    return struct.pack(">BI", flags, len(data)) + data


def _stat(pid: int) -> int:
    """The parent of ``pid``; 0 when it is gone."""
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def marked_pids(name: str, value: str) -> list[int]:
    """The processes with ``name=value`` in their environment, and all they started."""
    mark = f"{name}={value}".encode()
    parents: dict[int, int] = {}
    found: set[int] = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        parents[pid] = _stat(pid)
        with contextlib.suppress(OSError):
            if mark in (entry / "environ").read_bytes().split(b"\0"):
                found.add(pid)
    grew = True
    while grew:
        more = {pid for pid, parent in parents.items() if parent in found} - found
        found |= more
        grew = bool(more)
    return sorted(found - {os.getpid()})


def _signal(box: Box, signum: int) -> None:
    for pid in marked_pids(MARK, box.id):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signum)


class StandIn:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.boxes: dict[str, Box] = {}
        self.app = web.Application(middlewares=[self._signed_in])
        router = self.app.router
        router.add_post("/sandboxes", self.create)
        router.add_get("/v2/sandboxes", self.list)
        router.add_get("/sandboxes/{id}", self.show)
        router.add_delete("/sandboxes/{id}", self.kill)
        router.add_post("/sandboxes/{id}/timeout", self.keep)
        router.add_post("/sandboxes/{id}/pause", self.pause)
        router.add_post("/sandboxes/{id}/connect", self.connect)
        router.add_put("/sandboxes/{id}/paused-retention", self.keep)
        router.add_post("/process.Process/Start", self.start)
        router.add_get("/stand-in/sandboxes", self.states)

    @web.middleware
    async def _signed_in(self, request: web.Request, handler: Any) -> web.StreamResponse:
        platform = request.path.startswith(("/sandboxes", "/v2/"))
        if platform and request.headers.get("X-API-Key") != API_KEY:
            return web.json_response({"code": 401, "message": "Invalid API key"}, status=401)
        return await handler(request)

    def _box(self, request: web.Request) -> Box:
        box = self.boxes.get(request.match_info["id"])
        if box is None:
            raise web.HTTPNotFound(text=json.dumps({"code": 404, "message": "no such sandbox"}))
        return box

    def _row(self, box: Box) -> dict[str, Any]:
        return {
            "sandboxID": box.id,
            "startedAt": _when(box.started),
            "endAt": _when(box.ends),
            "state": box.state,
            "envdAccessToken": "daemon-" + box.id,
            "domain": None,
        }

    async def create(self, request: web.Request) -> web.Response:
        body = await request.json()
        box_id = f"box{len(self.boxes) + 1}"
        folder = self.folder / box_id
        folder.mkdir(parents=True)
        # What a template's image gives a login shell: Kiro Crew on PATH.
        (folder / ".bash_profile").write_text(
            f'export PATH="{Path(sys.executable).parent}:$PATH"\n', encoding="utf-8"
        )
        now = time.time()
        box = Box(box_id, folder, dict(body.get("metadata") or {}), now, now + body["timeout"])
        self.boxes[box_id] = box
        return web.json_response(self._row(box), status=201)

    async def list(self, request: web.Request) -> web.Response:
        from urllib.parse import parse_qsl, unquote

        asked = {unquote(k): unquote(v) for k, v in parse_qsl(request.query.get("metadata", ""))}
        return web.json_response(
            [
                self._row(b)
                for b in self.boxes.values()
                if b.state != "killed" and asked.items() <= b.metadata.items()
            ]
        )

    async def show(self, request: web.Request) -> web.Response:
        box = self._box(request)
        if box.state == "killed":
            return web.json_response({"code": 404, "message": "no such sandbox"}, status=404)
        return web.json_response(self._row(box))

    async def keep(self, request: web.Request) -> web.Response:
        body = await request.json()
        seconds = body.get("timeout", body.get("pausedRetentionSeconds"))
        self._box(request).ends = time.time() + seconds
        return web.Response(status=204)

    async def pause(self, request: web.Request) -> web.Response:
        box = self._box(request)
        _signal(box, signal.SIGSTOP)
        box.to("paused")
        return web.Response(status=204)

    async def connect(self, request: web.Request) -> web.Response:
        box = self._box(request)
        if box.state == "paused":
            _signal(box, signal.SIGCONT)
            box.to("running")
        return web.json_response(self._row(box))

    async def kill(self, request: web.Request) -> web.Response:
        box = self._box(request)
        self._end(box)
        return web.Response(status=204)

    def _end(self, box: Box) -> None:
        _signal(box, signal.SIGKILL)
        box.to("killed")
        shutil.rmtree(box.folder, ignore_errors=True)

    async def start(self, request: web.Request) -> web.StreamResponse:
        """The sandbox daemon's process call: run the command, answer how it ended."""
        box_id = request.host.partition(".")[0].removeprefix(_DAEMON_PREFIX)
        box = self.boxes.get(box_id)
        if box is None or request.headers.get("X-Access-Token") != "daemon-" + box_id:
            return web.json_response({"code": 401, "message": "Invalid token"}, status=401)
        raw = await request.read()
        process = json.loads(raw[5:])["process"]
        env = {
            **os.environ,
            **process.get("envs", {}),
            "HOME": str(box.folder),
            "TMPDIR": str(box.folder),
            MARK: box.id,
        }
        with unblocked_signals():
            ran = await asyncio.create_subprocess_exec(
                process["cmd"], *process["args"], cwd=box.folder, env=env
            )
        code = await ran.wait()
        response = web.StreamResponse(headers={"Content-Type": "application/connect+json"})
        await response.prepare(request)
        await response.write(_frame({"event": {"start": {"pid": ran.pid}}}))
        await response.write(_frame({"event": {"end": {"exited": True, "exitCode": code}}}))
        await response.write(_frame({}, flags=2))
        await response.write_eof()
        return response

    async def states(self, _request: web.Request) -> web.Response:
        return web.json_response(
            [{"id": b.id, "state": b.state, "seen": b.seen} for b in self.boxes.values()]
        )

    def close(self) -> None:
        for box in self.boxes.values():
            if box.state != "killed":
                self._end(box)


async def _serve(folder: Path, ready: Path) -> None:
    stand_in = StandIn(folder)
    runner = web.AppRunner(stand_in.app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    ended = asyncio.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(signum, ended.set)
    part = ready.with_suffix(".part")
    part.write_text(f"127.0.0.1:{port}", encoding="utf-8")
    part.replace(ready)  # rename-ok: runs on Linux only
    try:
        await ended.wait()
    finally:
        stand_in.close()
        await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--ready", type=Path, required=True)
    given = parser.parse_args()
    asyncio.run(_serve(given.dir, given.ready))

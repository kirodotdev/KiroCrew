"""``kirocrew server runner``: the agent an organization runs on its own machines.

It registers with the server once, using the one-time registration token an
admin minted or a pool's reusable enrollment token, and keeps the runner token
it gets back in an owner-only file in its state directory, so a restart never
needs a new registration (an ``--ephemeral`` runner keeps it in memory only and
exits after its one lease). Then it
long-polls the server for its leases' work and reports each outcome. While the
server cannot be reached it backs off, up to :data:`BACKOFF_MAX` seconds, and its
leases' commands keep running.

A pool runner also reports its facts with every poll, rotates its token when a
poll asks, holds a folder per lease (:mod:`.runner_pool_agent`), keeps its
platform from removing it while it holds one (``--protect``), and on the first
SIGTERM drains: nothing new is placed on it, and it exits once its leases end.
A second SIGTERM exits at once. The next start lifts a drain the runner asked
for itself (``drained.json`` in its state directory); one an admin set stays.

The server URL must be ``https://`` unless it names this machine's loopback: the
runner token and every snapshot key travel on that connection.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import logging
import os
import platform
import shutil
import signal
import subprocess  # nosec B404 - docker info, argv only
import sys
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, Sequence
from urllib.parse import urlsplit

import aiohttp

from kiro_crew.atomic_write import atomic_write
from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.pools.disabled_members import ACTION_LEASE_STOP
from kiro_crew.kirocrew_server.pools.leases import (
    ACTION_LEASE_EXEC,
    ACTION_LEASE_SAVE,
    ACTION_LEASE_START,
    LEASE_ACTIONS,
)
from kiro_crew.kirocrew_server.pools.runner_routes import DRAIN_PATH, ROTATE_PATH
from kiro_crew.kirocrew_server.pools.runner_settings import (
    ISOLATION_CONTAINER,
    ISOLATION_PROCESS,
    recommended_capacity,
)
from kiro_crew.kirocrew_server.pools.snapshots import SNAPSHOT_PATH
from kiro_crew.kirocrew_server.pools.store_pools import LEASE_WORKSPACE
from kiro_crew.kirocrew_server.pools.suspend import ACTION_LEASE_SUSPEND
from kiro_crew.kirocrew_server.pools.transfers import (
    COLLECTED_PATH,
    CONTENT_TYPE,
    MAX_COLLECT_BYTES,
    UPLOAD_PATH,
)
from kiro_crew.kirocrew_server.sandboxes import runner_snapshots
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError, short_detail
from kiro_crew.kirocrew_server.sandboxes.lease_isolation import (
    NESTED_AUTO,
    NESTED_CHOICES,
    parse_isolations,
    pick_nested,
    supported_isolations,
    sysbox_in,
)
from kiro_crew.kirocrew_server.sandboxes.runner_lease_purge import LeasePurge
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import (
    LEASES_ONLY_ENGINE,
    PROTECTIONS,
    LeaseWorkspaces,
    Protection,
    detect_facts,
    pack_collected,
    protection_for,
    run_lease_command,
    unpack_upload,
)
from kiro_crew.kirocrew_server.sandboxes.runner_suspend import (
    QUIET_POLL_SECONDS,
    QUIET_REQUEST_SECONDS,
    kill_leftovers,
)
from kiro_crew.kirocrew_server.sandboxes.runners import (
    BODY_MAX_BYTES,
    LONG_POLL_SECONDS,
    POLL_PATH,
    REGISTER_PATH,
    REPORT_PATH,
)
from kiro_crew.kirocrew_server.sandboxes.session_host import HOST_DIR, SessionHost, host_url
from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener
from kiro_crew.platform_compat import make_process_undumpable
from kiro_crew.relay_client.protocol import is_loopback_host

logger = logging.getLogger(__name__)

DEFAULT_STATE_DIR = Path("~/.kiro/kirocrew-server-runner")
STATE_FILE = "runner.json"
#: Written when this runner asks the server to drain it (its own SIGTERM); the
#: next start lifts that drain. A drain an admin set has no such file and stays.
DRAINED_FILE = "drained.json"
TOKEN_ENV = "KIROCREW_SERVER_RUNNER_TOKEN"
ENROLLMENT_TOKEN_ENV = "KIROCREW_SERVER_ENROLLMENT_TOKEN"
SNAPSHOT_SCRATCH = "snapshots"
#: The long poll while a lease command runs, so its result is reported promptly.
EXEC_POLL_SECONDS = 1.0
#: What one report may weigh, a little under what the server reads.
REPORT_MAX_BYTES = BODY_MAX_BYTES - 4096
#: The longest one snapshot upload or download may take.
SNAPSHOT_TRANSFER_SECONDS = 3600.0
#: Leases a runner holds at once unless ``--capacity`` says otherwise.
DEFAULT_CAPACITY = 4
BACKOFF_MIN = 1.0
BACKOFF_MAX = 60.0
#: Seconds a request may take beyond the long poll itself.
REQUEST_SLACK = 20.0

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_REFUSED = 3


class AgentError(Exception):
    """A setting or answer the runner cannot work with; the message never holds a token."""


class Unauthorized(AgentError):
    """The server refused the runner token: it was deleted or disabled."""


class Refused(AgentError):
    """The server answered a 4xx that asking again cannot change (a spent token, a label it does not grant)."""


def server_url_problem(url: str) -> Optional[str]:
    try:
        parts = urlsplit(url)
        parts.port  # raises ValueError for a port that is not a number
    except ValueError:
        return "the server URL does not parse"
    if not parts.hostname or parts.username is not None or parts.query or parts.fragment:
        return "the server URL must be a scheme, a host and an optional port"
    if parts.scheme == "https":
        return None
    if parts.scheme == "http" and is_loopback_host(parts.hostname):
        return None
    return "the server URL must be https:// (http:// only on this machine's loopback)"


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.lower()}"


class RunnerState:
    """The runner's identity in ``<state dir>/runner.json``, owner-only."""

    def __init__(self, state_dir: Path) -> None:
        self.dir = state_dir
        self.path = state_dir / STATE_FILE

    def load(self, server: str) -> Optional[tuple[str, str]]:
        """``(runner id, runner token)`` stored for ``server``, if any."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("server") != server:
            return None
        runner_id, token = data.get("runner_id"), data.get("runner_token")
        if isinstance(runner_id, str) and isinstance(token, str) and token:
            return runner_id, token
        return None

    def save(self, server: str, runner_id: str, token: str) -> None:
        self._write({"server": server, "runner_id": runner_id, "runner_token": token})

    def retire(self, server: str, runner_id: str) -> None:
        """Forget the token and remember the retirement, so a restart serves no lease here."""
        self._write({"server": server, "runner_id": runner_id, "retired": True})

    def retired(self, server: str) -> bool:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return (
            isinstance(data, dict) and data.get("server") == server and data.get("retired") is True
        )

    def mark_drained(self, server: str) -> None:
        """Remember that this runner drained itself on ``server``."""
        mkdirs_owner_only(self.dir)
        body = json.dumps({"server": server}).encode("utf-8")
        atomic_write(self.dir / DRAINED_FILE, body, mode=0o600, restrict_to_owner=True)

    def drained(self, server: str) -> bool:
        try:
            data = json.loads((self.dir / DRAINED_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(data, dict) and data.get("server") == server

    def clear_drained(self) -> None:
        (self.dir / DRAINED_FILE).unlink(missing_ok=True)

    def _write(self, data: dict[str, Any]) -> None:
        mkdirs_owner_only(self.dir)
        body = json.dumps(data)
        atomic_write(self.path, body.encode("utf-8"), mode=0o600, restrict_to_owner=True)


def _transfers(item: dict[str, Any]) -> bool:
    """Whether the work moves a snapshot of the lease's folder."""
    payload = item.get("payload")
    return item.get("action") == ACTION_LEASE_SAVE or (
        item.get("action") == ACTION_LEASE_START
        and isinstance(payload, dict)
        and bool(payload.get("restore"))
    )


async def _in_thread(work: Callable[..., Any], *args: Any) -> Any:
    """``work`` in a thread, which a cancelled caller waits for: what cancels it removes
    the folder the thread is still reading or writing."""
    task = asyncio.ensure_future(asyncio.to_thread(work, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait({task})
        raise


class RunnerAgent:
    def __init__(
        self,
        *,
        server: str,
        token: str,
        name: str,
        labels: Sequence[str],
        capacity: int,
        state_dir: Path,
        engine: str,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        long_poll: float = LONG_POLL_SECONDS,
        ephemeral: bool = False,
        facts: Optional[dict[str, Any]] = None,
        protection: Optional[Protection] = None,
        lease_image: str = "",
        lease_isolations: Sequence[str] = (),
        nested: str = "",
        lease_engine: str = "",
        keep_token: Optional[Callable[[str, str], None]] = None,
        confine: bool = False,
    ) -> None:
        problem = server_url_problem(server)
        if problem:
            raise AgentError(problem)
        self.server = _origin(server)
        self._token = token
        self.name = name
        self.labels = list(labels)
        self.capacity = capacity
        self.state = RunnerState(state_dir)
        #: ``docker`` or ``podman``, or :data:`LEASES_ONLY_ENGINE` for none.
        self.engine = engine
        self.sleep = sleep
        self.long_poll = long_poll
        self.runner_id = ""
        self._runner_token = ""
        self._results: list[dict[str, Any]] = []
        self._stopping = asyncio.Event()
        self.ephemeral = ephemeral
        self.facts = dict(facts) if facts is not None else detect_facts(engine)
        self.protection = protection
        self.workspaces = LeaseWorkspaces(state_dir)
        self.pooled = False
        #: Set by the first stop of a pool runner: it takes no more work and exits once idle.
        self.draining = False
        self._drain_told = False
        #: This runner drained itself before it last stopped: lift that on the server.
        self._lift_drain = self.state.drained(self.server)
        #: Its pool retires a runner after a lease: exit once idle and never serve again.
        self.retiring = False
        self._served_lease = False
        self._protected: Optional[bool] = None
        self.lease_image = lease_image
        #: What lease commands may run in here, the primary first (``lease_isolation``).
        self.lease_isolations = tuple(lease_isolations) or (
            ISOLATION_CONTAINER if lease_image else ISOLATION_PROCESS,
        )
        self.nested = nested
        #: The container engine binary lease containers run on, when there is one.
        self.lease_engine = lease_engine
        #: Where a rotated runner token goes instead of the state file: a desktop
        #: client keeps it in its secrets vault (``connected_servers.desktop_runner``).
        self.keep_token = keep_token
        #: Leases without a container start in this computer's sandbox
        #: (:mod:`.lease_confinement`): the runner is its person's own computer.
        self.confine = confine
        #: Lease commands running in the background, by work id, with their lease.
        self._running: dict[int, tuple[str, asyncio.Task[dict[str, Any]]]] = {}
        #: Each workspace lease's long-lived processes (its container) and agents.
        self._shells: dict[str, LeaseShell] = {}
        self._hosts: dict[str, SessionHost] = {}
        self._hosts_resumed = False
        #: This sandbox may be suspended at any moment (:mod:`.runner_suspend`): no
        #: long poll, until a lease start says the chat is back.
        self._quiet = False

    def __repr__(self) -> str:
        return f"RunnerAgent(server={self.server!r}, name={self.name!r})"

    def info(self) -> dict[str, Any]:
        from kiro_crew import __version__

        return {
            "version": __version__,
            "platform": sys.platform,
            "machine": platform.machine(),
            "engine": self.engine,
            # What an admin may offer this runner's leases (``pools.runner_settings``).
            "isolations": list(self.lease_isolations),
            "nested": self.nested or None,
        }

    # -- the server ------------------------------------------------------------------
    async def _post(
        self,
        http: aiohttp.ClientSession,
        path: str,
        body: dict[str, Any],
        *,
        bearer: str = "",
        timeout: float = REQUEST_SLACK,
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
        async with http.post(
            self.server + path,
            json=body,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout),
            allow_redirects=False,
        ) as resp:
            if resp.status == 401:
                raise Unauthorized("the server refused this runner's token")
            try:
                data = await resp.json(content_type=None)
            except (ValueError, aiohttp.ContentTypeError):
                data = None
            if resp.status >= 400 or not isinstance(data, dict):
                message = ""
                if isinstance(data, dict) and isinstance(data.get("error"), dict):
                    message = short_detail(data["error"].get("message") or "")
                text = f"{path} answered {resp.status} {message}".strip()
                if 400 <= resp.status < 500 and resp.status not in (408, 429):
                    raise Refused(text)
                raise AgentError(text)
            return data

    async def register(self, http: aiohttp.ClientSession) -> None:
        """Become a runner: the stored identity, else spend the registration token."""
        stored = self.state.load(self.server)
        if stored is not None:
            # Already registered with this server: a used registration token stays spent.
            self.runner_id, self._runner_token = stored
            return
        if self._token.startswith(ids.RUNNER_TOKEN_PREFIX):
            self._runner_token = self._token
            return
        body: dict[str, Any] = {
            "name": self.name,
            "labels": self.labels,
            "capacity": self.capacity,
            "info": self.info(),
        }
        if self._token.startswith(ids.POOL_ENROLL_TOKEN_PREFIX):
            body.update(enrollment_token=self._token, facts=self.facts, ephemeral=self.ephemeral)
        elif self._token.startswith(ids.REGISTRATION_TOKEN_PREFIX):
            body["registration_token"] = self._token
        else:
            raise AgentError(
                "the token must be a registration token (pcreg_...), a pool enrollment"
                " token (pcs_pool_...) or a runner token"
            )
        answer = await self._post(http, REGISTER_PATH, body)
        runner_id, token = answer.get("runner_id"), answer.get("runner_token")
        if not isinstance(runner_id, str) or not isinstance(token, str) or not token:
            raise AgentError("the server's registration answer is malformed")
        self.ephemeral = bool(answer.get("ephemeral", self.ephemeral))
        self.pooled = bool(answer.get("pool_id"))
        self._keep(runner_id, token)
        logger.info("registered with %s as runner %s", self.server, runner_id)

    def _keep(self, runner_id: str, token: str) -> None:
        """Hold the runner's identity; only a runner that outlives its lease writes it down."""
        if self.keep_token is not None:
            self.keep_token(runner_id, token)
        elif not self.ephemeral:
            self.state.save(self.server, runner_id, token)
        self.runner_id, self._runner_token = runner_id, token

    async def rotate(self, http: aiohttp.ClientSession) -> None:
        """Swap the runner token for a new one; the old one works until that is used."""
        answer = await self._post(http, ROTATE_PATH, {}, bearer=self._runner_token)
        token = answer.get("runner_token")
        if not isinstance(token, str) or not token.startswith(ids.RUNNER_TOKEN_PREFIX):
            raise AgentError("the server's rotation answer is malformed")
        try:
            self._keep(self.runner_id, token)
        except Exception as exc:  # noqa: BLE001 - whatever keeps it: disk or vault
            # Not kept, so not used: the server asks again at the next poll.
            raise AgentError(f"the new runner token could not be kept: {short_detail(exc)}")
        logger.info("rotated this runner's token")

    async def tell_draining(self, http: aiohttp.ClientSession) -> None:
        await self._post(http, DRAIN_PATH, {"draining": True}, bearer=self._runner_token)
        self._drain_told = True
        self._lift_drain = False
        try:
            self.state.mark_drained(self.server)
        except OSError as exc:
            logger.warning("could not record that this runner drained: %s", exc)
        logger.info(
            "draining: no new work; exiting once %d lease(s) end", len(self.workspaces.live())
        )

    async def cycle(self, http: aiohttp.ClientSession, *, wait: Optional[float] = None) -> int:
        """Report what is done, poll once, do the work it brings; the items done."""
        long_poll = self.long_poll if wait is None else wait
        if self._running:
            # A command finishing is reported within a second, not at the next long poll.
            long_poll = min(long_poll, EXEC_POLL_SECONDS)
        slack = REQUEST_SLACK
        if self._quiet:
            long_poll, slack = 0.0, QUIET_REQUEST_SECONDS
        self._harvest()
        if not self._hosts_resumed:
            self._resume_hosts(http)
        await self._report(http)
        if self.draining and not self._drain_told:
            await self.tell_draining(http)
        elif self._lift_drain and not self.draining:
            # Stopped while draining, now started again: it takes work once more.
            await self._post(http, DRAIN_PATH, {"draining": False}, bearer=self._runner_token)
            self._lift_drain = False
            with contextlib.suppress(OSError):
                self.state.clear_drained()
            logger.info("started again after draining: taking new work")
        answer = await self._post(
            http,
            POLL_PATH,
            {
                "wait": long_poll,
                "info": self.info(),
                "facts": self.facts,
                "working": sorted(self._running),
                # The lease folders kept here, so the server can name any whose lease is over.
                "leases": sorted(self.workspaces.live()),
            },
            bearer=self._runner_token,
            timeout=long_poll + slack,
        )
        if "rotate" in answer:
            self.pooled = True
        if answer.get("stale_leases"):
            await self._end_stale(answer["stale_leases"])
        if answer.get("retire") is True and not self.retiring:
            # The server already takes no new lease here: nothing to tell it.
            self.retiring = self.draining = self._drain_told = True
            logger.info(
                "retired by its pool: exiting once %d lease(s) end", len(self.workspaces.live())
            )
        if answer.get("rotate") is True and not self._quiet:
            # A new token lost to a suspension would leave this runner without one.
            await self.rotate(http)
        work = answer.get("work")
        items = work if isinstance(work, list) else []
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("action") == ACTION_LEASE_EXEC and isinstance(item.get("id"), int):
                self._start_exec(item, http)
                continue
            if _transfers(item) and isinstance(item.get("id"), int):
                await self._start_transfer(item, http)
                continue
            self._results.append(await self.do(item, http))
        await self._report(http)
        return len(items)

    async def _report(self, http: aiohttp.ClientSession) -> None:
        """Tell the server what is done, in as many reports as its size limit takes."""
        while self._results:
            size, count = 0, 0
            for result in self._results:
                size += len(json.dumps(result)) + 2
                if count and size > REPORT_MAX_BYTES:
                    break
                count += 1
            body = {"results": self._results[:count]}
            await self._post(http, REPORT_PATH, body, bearer=self._runner_token)
            del self._results[:count]

    async def do(
        self, item: dict[str, Any], http: Optional[aiohttp.ClientSession] = None
    ) -> dict[str, Any]:
        """Do one work item; the result the server is told (never a secret)."""
        work_id = item.get("id")
        action = item.get("action")
        raw_payload = item.get("payload")
        payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
        if action in LEASE_ACTIONS:
            return await self._lease_work(work_id, str(action), item, payload, http)
        logger.warning("work %s asks for %r, which this runner does not do", work_id, action)
        return {"id": work_id, "ok": False, "detail": f"unknown work {action!r}"}

    # -- session hosts ------------------------------------------------------------------
    def shell_for(self, lease_id: str) -> LeaseShell:
        shell = self._shells.get(lease_id)
        if shell is None:
            engine = self.lease_engine or None
            shell = self._shells[lease_id] = LeaseShell(
                lease_id,
                self.workspaces.path(lease_id),
                engine=engine if self.lease_image else None,
                image=self.lease_image,
                confine=self.confine,
            )
        return shell

    async def _start_transfer(self, item: dict[str, Any], http: aiohttp.ClientSession) -> None:
        """Save or restore a lease's folder in the background, polling meanwhile.

        A large folder takes long to pack and move, and a runner that did not poll for
        all of it would be taken for lost, with every lease it holds.
        """
        raw = item.get("payload")
        lease_id = str(raw.get("lease_id", "")) if isinstance(raw, dict) else ""
        if item.get("action") == ACTION_LEASE_START:
            # An earlier start of it, for a server that gave it up, would write here too.
            await self._stop_work(lease_id)
        task = asyncio.ensure_future(self.do(item, http))
        self._running[int(item["id"])] = (lease_id, task)

    def _resume_hosts(self, http: aiohttp.ClientSession) -> None:
        """Serve again the chats this runner held when it last stopped.

        A chat lease outlives a restart of its runner, and its agent is reached
        only through the lease's session host, which a lease start begins; with no
        new start coming, a held chat's folder (one a host already wrote to) gets
        its host back here, once per process.
        """
        self._hosts_resumed = True
        for lease_id in sorted(self.workspaces.live() - set(self._hosts)):
            with contextlib.suppress(SandboxError):
                if (self.workspaces.path(lease_id) / HOST_DIR).is_dir():
                    self._start_host(lease_id, http)

    def _start_host(self, lease_id: str, http: Optional[aiohttp.ClientSession]) -> None:
        if http is None or lease_id in self._hosts:
            return
        host = SessionHost(
            lease_id,
            self.shell_for(lease_id),
            host_url(self.server, lease_id),
            lambda: self._runner_token,
        )
        self._hosts[lease_id] = host
        host.start(http)

    async def _end_lease_processes(self, lease_id: str) -> None:
        host = self._hosts.pop(lease_id, None)
        if host is not None:
            await host.stop()
        shell = self._shells.pop(lease_id, None)
        if shell is not None:
            await shell.end()

    # -- lease commands ----------------------------------------------------------------
    def _start_exec(self, item: dict[str, Any], http: aiohttp.ClientSession) -> None:
        """Run a lease's command in the background; its result goes in a later report."""
        work_id = int(item["id"])
        raw = item.get("payload")
        payload: dict[str, Any] = raw if isinstance(raw, dict) else {}
        lease_id = str(payload.get("lease_id", ""))
        task = asyncio.ensure_future(self._exec(work_id, item, payload, http))
        self._running[work_id] = (lease_id, task)

    async def _exec(
        self,
        work_id: int,
        item: dict[str, Any],
        payload: dict[str, Any],
        http: Optional[aiohttp.ClientSession] = None,
    ) -> dict[str, Any]:
        lease_id = str(payload.get("lease_id", ""))
        command = payload.get("command")
        timeout = payload.get("timeout")
        upload_id = str(payload.get("upload_id") or "")
        raw_collect = payload.get("collect")
        collect = (
            [p for p in raw_collect if isinstance(p, str)] if isinstance(raw_collect, list) else []
        )
        skipped: list[str] = []
        try:
            if lease_id != item.get("lease_id") or not isinstance(command, str):
                raise SandboxError("the work names another lease")
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                raise SandboxError("the command has no timeout")
            folder = self.workspaces.path(lease_id)
            if upload_id:
                await self._fetch_upload(http, lease_id, upload_id, folder)
            engine = self.lease_engine or None
            isolation = self.workspaces.isolation(lease_id) or self.lease_isolations[0]
            code, output, detail = await run_lease_command(
                command,
                folder,
                timeout=float(timeout),
                lease_id=lease_id,
                engine=engine if self.lease_image else None,
                image=self.lease_image,
                isolation=isolation,
                nested=self.nested,
                confine=self.confine,
            )
            if collect:
                skipped = await self._store_collected(
                    http, lease_id, str(payload.get("exec_id") or ""), folder, collect
                )
        except (SandboxError, OSError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
            return {"id": work_id, "ok": False, "detail": short_detail(exc)}
        if skipped:
            note = "not found in the folder: " + ", ".join(skipped[:8])
            detail = f"{detail}; {note}" if detail else note
        return {
            "id": work_id,
            "ok": code is not None,
            "detail": detail,
            "exit_code": code,
            "output": output,
        }

    def _transfer_url(self, template: str, **parts: str) -> str:
        return self.server + template.format(**parts)

    async def _fetch_upload(
        self,
        http: Optional[aiohttp.ClientSession],
        lease_id: str,
        upload_id: str,
        folder: Path,
    ) -> None:
        """Download the command's upload and unpack it into the lease's folder."""
        if http is None or not ids.UPLOAD_ID_RE.fullmatch(upload_id):
            raise SandboxError("the command names no upload")
        archive = self._scratch() / f"{upload_id}.tgz"
        try:
            async with http.get(
                self._transfer_url(UPLOAD_PATH, lease_id=lease_id, upload_id=upload_id),
                headers={"Authorization": f"Bearer {self._runner_token}"},
                timeout=aiohttp.ClientTimeout(total=SNAPSHOT_TRANSFER_SECONDS),
                allow_redirects=False,
            ) as resp:
                if resp.status >= 400:
                    raise SandboxError(f"the upload download answered {resp.status}")
                with open(archive, "wb", opener=owner_only_opener) as out:
                    async for chunk in resp.content.iter_chunked(1 << 20):
                        out.write(chunk)
            await asyncio.to_thread(unpack_upload, archive, folder)
        finally:
            archive.unlink(missing_ok=True)

    async def _store_collected(
        self,
        http: Optional[aiohttp.ClientSession],
        lease_id: str,
        exec_id: str,
        folder: Path,
        paths: list[str],
    ) -> list[str]:
        """Pack the command's ``collect`` paths and store them; the paths not found."""
        if http is None or not ids.EXEC_ID_RE.fullmatch(exec_id):
            raise SandboxError("the command names no exec id")
        archive = self._scratch() / f"{exec_id}.out.tgz"
        try:
            skipped = await asyncio.to_thread(
                pack_collected, folder, paths, archive, MAX_COLLECT_BYTES
            )
            with open(archive, "rb") as body:
                async with http.put(
                    self._transfer_url(COLLECTED_PATH, lease_id=lease_id, exec_id=exec_id),
                    data=body,
                    headers={
                        "Authorization": f"Bearer {self._runner_token}",
                        "Content-Type": CONTENT_TYPE,
                    },
                    timeout=aiohttp.ClientTimeout(total=SNAPSHOT_TRANSFER_SECONDS),
                    allow_redirects=False,
                ) as resp:
                    if resp.status >= 400:
                        raise SandboxError(f"storing the collected files answered {resp.status}")
        finally:
            archive.unlink(missing_ok=True)
        return skipped

    def _harvest(self) -> None:
        """Move finished lease commands' results into the next report."""
        for work_id, (_lease, task) in list(self._running.items()):
            if not task.done():
                continue
            del self._running[work_id]
            if task.cancelled():
                self._results.append({"id": work_id, "ok": False, "detail": "the lease ended"})
            else:
                self._results.append(task.result())

    async def _stop_work(self, lease_id: str) -> None:
        """Stop what runs in the background for the lease, and wait until it has."""
        tasks = [task for lease, task in self._running.values() if lease == lease_id]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _lease_work(
        self,
        work_id: Any,
        action: str,
        item: dict[str, Any],
        payload: dict[str, Any],
        http: Optional[aiohttp.ClientSession],
    ) -> dict[str, Any]:
        lease_id = str(payload.get("lease_id", ""))
        raw_secrets = item.get("secrets")
        key = raw_secrets.get("snapshot_key") if isinstance(raw_secrets, dict) else None
        try:
            if lease_id != item.get("lease_id"):
                raise SandboxError("the work names another lease")
            if action == ACTION_LEASE_START:
                restore = str(payload.get("restore") or "")
                if restore:
                    detail = await self._restore(http, lease_id, restore, key)
                else:
                    detail = await self.workspaces.start(lease_id)
                isolation = str(payload.get("isolation") or "")
                if isolation:
                    if isolation not in self.lease_isolations:
                        raise SandboxError(
                            f"this runner runs leases in {', '.join(self.lease_isolations)},"
                            f" not {isolation}"
                        )
                    self.workspaces.set_isolation(lease_id, isolation)
                self._served_lease, self._quiet = True, False
                if payload.get("kind") == LEASE_WORKSPACE:
                    # A chat's lease: its agents run here, reached through the server.
                    self._start_host(lease_id, http)
            elif action == ACTION_LEASE_SAVE:
                detail = await self._save(http, lease_id, str(payload.get("snapshot_id")), key)
            elif action == ACTION_LEASE_SUSPEND:
                detail = await self._quiesce(lease_id)
            elif action == ACTION_LEASE_STOP:
                detail = await self._stop_for(lease_id, payload, http)
            else:
                detail = await self._end_lease(lease_id, purge=payload.get("purge") is True)
        except (SandboxError, OSError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
            logger.warning("work %s (%s) failed: %s", work_id, action, exc)
            return {"id": work_id, "ok": False, "detail": short_detail(exc)}
        return {"id": work_id, "ok": True, "detail": detail}

    async def _quiesce(self, lease_id: str) -> str:
        """Stop the lease's work and take its secrets back; its folder stays."""
        await self._clear(lease_id)
        self._quiet = True
        return "ready to be suspended"

    async def _clear(self, lease_id: str) -> None:
        folder = self.workspaces.path(lease_id)
        if not folder.is_dir():
            raise SandboxError("this runner has no folder for the lease")
        await self._stop_work(lease_id)
        await self._end_lease_processes(lease_id)
        await kill_leftovers(lease_id)
        await asyncio.to_thread(self.shell_for(lease_id).secrets.clear)

    async def _stop_for(
        self, lease_id: str, payload: dict[str, Any], http: Optional[aiohttp.ClientSession]
    ) -> str:
        """Stop what runs in the lease for a member who was disabled; its folder stays.

        With ``held``, only the agents that hold a sign-in themselves, as when a folder is
        shared.
        """
        host = self._hosts.get(lease_id)
        if payload.get("held") is True:
            if host is not None:
                await host.stop_held()
            return "agents with a sign-in of their own stopped"
        if payload.get("alone") is not True:
            if host is not None:
                await host.stop_member(str(payload.get("member") or ""))
            return "their agents stopped"
        await self._clear(lease_id)
        if host is not None:
            # With no agent and no sign-in, for when the lease is taken back.
            self._start_host(lease_id, http)
        return "stopped"

    async def _end_lease(self, lease_id: str, *, purge: bool) -> str:
        """Stop the lease's work and remove its folder; with ``purge``, all it left."""
        await self._stop_work(lease_id)
        await self._end_lease_processes(lease_id)
        purger = self._purger(lease_id) if purge else None
        if purger is not None:
            await purger.containers()
        return await self.workspaces.end(lease_id, purger)

    async def _end_stale(self, raw: object) -> None:
        """Clear the folders the server says no live lease here owns (a lost runner's)."""
        for entry in raw if isinstance(raw, list) else []:
            if not isinstance(entry, dict):
                continue
            lease_id = str(entry.get("lease_id") or "")
            if lease_id not in self.workspaces.live():
                continue
            try:
                detail = await self._end_lease(lease_id, purge=entry.get("purge") is True)
            except (SandboxError, OSError) as exc:
                logger.warning("could not clear ended lease %s: %s", lease_id, exc)
                continue
            logger.info("cleared ended lease %s: %s", lease_id, detail)

    def _purger(self, lease_id: str) -> LeasePurge:
        """What removes everything a lease left on this runner (``cleanup.purge``)."""
        engine = self.lease_engine if self.lease_image else ""
        return LeasePurge(lease_id, engine=engine or None, image=self.lease_image)

    def _snapshot_url(self, snapshot_id: str) -> str:
        if not ids.SNAPSHOT_ID_RE.fullmatch(snapshot_id):
            raise SandboxError("the work names no snapshot")
        return self.server + SNAPSHOT_PATH.format(snapshot_id=snapshot_id)

    def _scratch(self) -> Path:
        scratch = self.state.dir / SNAPSHOT_SCRATCH
        mkdirs_owner_only(scratch)
        return scratch

    async def _save(
        self,
        http: Optional[aiohttp.ClientSession],
        lease_id: str,
        snapshot_id: str,
        key: Optional[str],
    ) -> str:
        """Pack, encrypt and upload the lease's folder; the folder stays until ``lease_end``."""
        if http is None or not key:
            raise SandboxError("the save work carries no snapshot key")
        url = self._snapshot_url(snapshot_id)
        sealed = self._scratch() / f"{snapshot_id}.snap"
        # The links to its secrets go first: they point out of the folder, which a
        # restore refuses, and the next runner places its own.
        await asyncio.to_thread(self.shell_for(lease_id).secrets.clear)
        try:
            size = await _in_thread(
                runner_snapshots.pack,
                self.workspaces.path(lease_id),
                sealed,
                base64.b64decode(key),
                snapshot_id,
            )
            with open(sealed, "rb") as body:
                async with http.put(
                    url,
                    data=body,
                    headers={"Authorization": f"Bearer {self._runner_token}"},
                    timeout=aiohttp.ClientTimeout(total=SNAPSHOT_TRANSFER_SECONDS),
                    allow_redirects=False,
                ) as resp:
                    if resp.status >= 400:
                        raise SandboxError(f"the snapshot upload answered {resp.status}")
        finally:
            sealed.unlink(missing_ok=True)
        return f"snapshot saved ({size} bytes)"

    async def _restore(
        self,
        http: Optional[aiohttp.ClientSession],
        lease_id: str,
        snapshot_id: str,
        key: Optional[str],
    ) -> str:
        """Download, decrypt and unpack the lease's snapshot into a fresh folder."""
        if http is None or not key:
            raise SandboxError("the start work carries no snapshot key")
        url = self._snapshot_url(snapshot_id)
        folder = self.workspaces.path(lease_id)
        sealed = self._scratch() / f"{snapshot_id}.snap"
        try:
            async with http.get(
                url,
                headers={"Authorization": f"Bearer {self._runner_token}"},
                timeout=aiohttp.ClientTimeout(total=SNAPSHOT_TRANSFER_SECONDS),
                allow_redirects=False,
            ) as resp:
                if resp.status >= 400:
                    raise SandboxError(f"the snapshot download answered {resp.status}")
                with open(sealed, "wb", opener=owner_only_opener) as out:
                    async for chunk in resp.content.iter_chunked(1 << 20):
                        out.write(chunk)
            await _in_thread(
                runner_snapshots.unpack, sealed, folder, base64.b64decode(key), snapshot_id
            )
        finally:
            sealed.unlink(missing_ok=True)
        return "workspace restored"

    # -- the loop --------------------------------------------------------------------
    def stop(self) -> None:
        """The first stop of a pool runner holding leases drains; any other stop is now."""
        if self.pooled and not self.draining and self.workspaces.live():
            self.draining = True
            return
        self._stopping.set()

    def _done(self) -> bool:
        """Whether this runner has nothing left to do: drained, or its one lease over."""
        idle = not self.workspaces.live() and not self._running
        if self.draining and idle:
            return True
        return self.ephemeral and self._served_lease and idle

    async def _protect(self, http: aiohttp.ClientSession) -> None:
        if self.protection is None:
            return
        busy = bool(self.workspaces.live())
        # ECS protection expires; a busy runner renews it every cycle it is busy.
        if busy == self._protected and not (busy and self.protection.name == "ecs"):
            return
        try:
            await self.protection.set(http, busy)
            self._protected = busy
        except (aiohttp.ClientError, asyncio.TimeoutError, SandboxError, OSError) as exc:
            logger.warning("could not set %s protection: %s", self.protection.name, exc)

    async def run(self, http: Optional[aiohttp.ClientSession] = None) -> int:
        owned = http is None
        session = http or aiohttp.ClientSession()
        backoff = BACKOFF_MIN
        try:
            if self.state.retired(self.server):
                logger.info("this runner was retired after a lease; it serves no more leases")
                return EXIT_OK
            while not self._stopping.is_set():
                try:
                    if not self._runner_token:
                        await self.register(session)
                    await self.cycle(session)
                    await self._protect(session)
                    backoff = BACKOFF_MIN
                    if self._done():
                        logger.info("no leases left; this runner exits")
                        break
                    if self._quiet:
                        await self._pause(QUIET_POLL_SECONDS)
                except Unauthorized as exc:
                    if self.retiring:
                        # Its pool retired it once idle: the refusal is the end it expects.
                        break
                    logger.error("%s; register this runner again", exc)
                    return EXIT_REFUSED
                except Refused as exc:
                    if not self._runner_token:
                        # Registering again with the same token gets the same answer.
                        logger.error("the server refused to register this runner: %s", exc)
                        return EXIT_REFUSED
                    logger.warning(
                        "the server refused a call (%s); retrying in %.0fs", exc, backoff
                    )
                    await self._pause(backoff)
                    most = QUIET_POLL_SECONDS if self._quiet else BACKOFF_MAX
                    backoff = min(backoff * 2, most)
                except (aiohttp.ClientError, asyncio.TimeoutError, AgentError) as exc:
                    logger.warning(
                        "the server is unreachable (%s); retrying in %.0fs",
                        short_detail(exc) or type(exc).__name__,
                        backoff,
                    )
                    await self._pause(backoff)
                    most = QUIET_POLL_SECONDS if self._quiet else BACKOFF_MAX
                    backoff = min(backoff * 2, most)
            if self.retiring:
                self._forget_retired()
            return EXIT_OK
        finally:
            for _lease, task in self._running.values():
                task.cancel()
            for lease_id in list(self._hosts):
                await self._hosts.pop(lease_id).stop()
            if owned:
                await session.close()

    def _forget_retired(self) -> None:
        if self.keep_token is not None or self.ephemeral:
            return
        try:
            self.state.retire(self.server, self.runner_id)
        except OSError as exc:
            logger.warning("could not record this runner's retirement: %s", exc)

    async def _pause(self, seconds: float) -> None:
        stopping = asyncio.ensure_future(self._stopping.wait())
        try:
            await asyncio.wait(
                {stopping, asyncio.ensure_future(self.sleep(seconds))},
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            stopping.cancel()


# -- the command ------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kirocrew server runner",
        description="Hold a Kiro Crew Server's runner leases on this machine.",
    )
    parser.add_argument("--server", required=True, help="the server's public URL")
    parser.add_argument(
        "--token",
        default="",
        help=f"a registration token (pcreg_...) or runner token; or set {TOKEN_ENV}",
    )
    parser.add_argument(
        "--enrollment-token",
        default="",
        help=f"a pool's enrollment token (pcs_pool_...); or set {ENROLLMENT_TOKEN_ENV}",
    )
    parser.add_argument(
        "--ephemeral",
        action="store_true",
        help="serve one lease, keep the runner token in memory only, then exit",
    )
    parser.add_argument(
        "--gpu", type=int, default=None, help="GPUs this machine offers leases (a placement fact)"
    )
    parser.add_argument(
        "--lease-image",
        default="",
        help="run each lease's commands in a fresh container of this image (docker or podman)",
    )
    parser.add_argument(
        "--unisolated-leases",
        action="store_true",
        help="run lease commands as this runner's own user without --ephemeral: anyone who"
        " may use the pool can then read this runner's token",
    )
    parser.add_argument(
        "--protect",
        choices=PROTECTIONS,
        default="",
        help="keep the platform from removing this runner while it holds a lease",
    )
    parser.add_argument("--name", default=platform.node() or "runner", help="this runner's name")
    parser.add_argument(
        "--labels",
        default="",
        help="comma-separated labels, each one the registration token grants",
    )
    parser.add_argument(
        "--capacity",
        type=int,
        default=None,
        help="the most leases it holds at once (default: what its CPU and memory"
        f" recommend, else {DEFAULT_CAPACITY}. An admin can"
        " change it on the runner's page",
    )
    parser.add_argument(
        "--lease-isolation",
        default="auto",
        help="auto (everything this runner can run lease commands in) or a comma-separated"
        " list of container, container_nested and process; the first is the one it is"
        " offered for until an admin offers it for more on its page",
    )
    parser.add_argument(
        "--nested",
        choices=NESTED_CHOICES,
        default=NESTED_AUTO,
        help="how a container_nested lease gets its own engine: auto (sysbox when Docker"
        " has it, else rootless podman), sysbox, podman, privileged (root on this host)"
        " or off",
    )
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR), help="where it keeps state")
    parser.add_argument(
        "--engine",
        choices=("docker", "podman", LEASES_ONLY_ENGINE),
        default="docker",
        help=f"the container engine --lease-image runs on; {LEASES_ONLY_ENGINE} for none",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = (
        args.enrollment_token
        or args.token
        or os.environ.get(ENROLLMENT_TOKEN_ENV, "")
        or os.environ.get(TOKEN_ENV, "")
    )
    state_dir = Path(args.state_dir).expanduser().resolve()
    labels = [label.strip().lower() for label in args.labels.split(",") if label.strip()]
    capacity = args.capacity
    try:
        mkdirs_owner_only(state_dir)
        facts = detect_facts(args.engine, gpu=args.gpu)
        if not token and RunnerState(state_dir).load(_origin(args.server)) is None:
            raise AgentError(
                f"--token or --enrollment-token (or {TOKEN_ENV}) is required to register"
            )
        if args.ephemeral and not token.startswith(ids.POOL_ENROLL_TOKEN_PREFIX):
            raise AgentError("--ephemeral needs a pool enrollment token (pcs_pool_...)")
        lease_engine = shutil.which(args.engine) if args.engine in ("docker", "podman") else None
        nested = (
            pick_nested(
                args.nested,
                engine=args.engine,
                has_sysbox=_docker_has_sysbox(lease_engine) if args.engine == "docker" else False,
                uid=os.getuid() if hasattr(os, "getuid") else None,
            )
            if lease_engine and args.lease_image
            else ""
        )
        lease_isolations = supported_isolations(
            parse_isolations(args.lease_isolation),
            lease_image=args.lease_image,
            engine=lease_engine or "",
            nested=nested,
            process_ok=args.ephemeral or args.unisolated_leases,
        )
        if capacity is None:
            capacity = recommended_capacity(facts, lease_isolations[:1]) or DEFAULT_CAPACITY
        problem = lease_isolation_problem(
            # A registered runner serves leases too: it joins the static runners' pool.
            pooled=token.startswith((ids.POOL_ENROLL_TOKEN_PREFIX, ids.REGISTRATION_TOKEN_PREFIX)),
            ephemeral=args.ephemeral,
            lease_image=args.lease_image,
            engine=args.engine,
            unisolated=args.unisolated_leases,
        )
        if problem:
            raise AgentError(problem)
        agent = RunnerAgent(
            server=args.server,
            token=token,
            name=args.name,
            labels=labels,
            capacity=capacity,
            state_dir=state_dir,
            engine=args.engine,
            ephemeral=args.ephemeral,
            facts=facts,
            protection=protection_for(args.protect),
            lease_image=args.lease_image,
            lease_isolations=lease_isolations,
            nested=nested,
            lease_engine=lease_engine or "",
        )
    except (AgentError, SandboxError, OSError) as exc:
        print(f"kirocrew server runner: {short_detail(exc)}", file=sys.stderr)
        return EXIT_USAGE
    return asyncio.run(_serve(agent))


def _docker_has_sysbox(binary: Optional[str]) -> bool:
    """Whether this machine's Docker has the Sysbox runtime, for nested leases."""
    if not binary:
        return False
    try:
        done = subprocess.run(
            [binary, "info", "--format", "{{json .Runtimes}}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and sysbox_in(done.stdout)


def lease_isolation_problem(
    *,
    pooled: bool,
    ephemeral: bool,
    lease_image: str,
    engine: str,
    unisolated: bool,
) -> str:
    """Why this runner may not hold leases as set up; ``""`` when it may.

    A lease's command runs either in a container of ``--lease-image`` (it sees only
    its folder) or as this runner's own user, who can read the runner's token file.
    The second needs a runner that keeps no token on disk (``--ephemeral``), or the
    operator's ``--unisolated-leases``.
    """
    if lease_image and engine == LEASES_ONLY_ENGINE:
        return "--lease-image needs a container engine (--engine docker or podman)"
    if pooled and not (lease_image or ephemeral or unisolated):
        return (
            "a pool runner runs lease commands in containers (--lease-image), or as this"
            " user only with --ephemeral; --unisolated-leases accepts that the pool's"
            " members can read this runner's token"
        )
    return ""


async def _serve(agent: RunnerAgent) -> int:
    # A lease command runs as this user: keep it out of this process's memory and environ.
    make_process_undumpable()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(signum, agent.stop)
    return await agent.run()

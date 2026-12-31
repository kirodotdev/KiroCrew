"""``kirocrew cron remove`` stops the removed job's run in progress, as Cancel run does.

The CLI removes a job through a ``CronService`` of its own, which holds none of the
gateway's runs, so a run left going would keep its turn to its timeout and then deliver
for a job that is gone. With a gateway up the CLI first asks its Cancel run route, from a
person's terminal only: the ``home`` fixture stands in for one.

The gateway here is a real ``CronService`` behind the real cancel route on a loopback
test server. The CLI's peer-proved transport is replaced with a plain loopback request
to that server: the stand-in records no gateway identity for the proof to match.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import http.client
import io
import json
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Iterator
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew import cli_commands, cli_restart_idle, port_resolution
from kiro_crew.auth_refusal_text import AUTH_REFUSAL_TEXT
from kiro_crew.cli_server_peer import _GatewayPeerRefused
from kiro_crew.cloud import aws
from kiro_crew.config.loader import config_dir
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.dashboard.handlers.cron import api_cron_cancel
from kiro_crew.testing.wait import async_wait_until

KEY = "acme:owner/nightly-report"
_PORT = 54321


@pytest.fixture()
def home(tmp_path, monkeypatch) -> Iterator[Any]:
    root = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(root))
    (config_dir() / "crons").mkdir(parents=True)
    monkeypatch.setattr(cli_commands, "_internal_secret", lambda port: "s3cret-for-test")
    # A person's terminal, as the reporter ran it; the agent markers are already
    # hidden and the confinement probe pinned off (conftest, once cloud.aws is loaded).
    monkeypatch.setattr(cli_restart_idle, "_stdout_is_terminal", lambda: True)
    assert not aws._in_agent_session(), "precondition: outside every agent process"
    with patch("kiro_crew.cli_commands.sel"), patch("kiro_crew.sel.sel"):
        yield root


class _Gateway:
    """A gateway's ``CronService`` whose agent runs hold until released, behind Cancel run."""

    def __init__(self) -> None:
        self.started: set[str] = set()
        self.delivered: list[str] = []
        self.release = asyncio.Event()
        self.sends: list[str] = []

        async def on_job(job: CronJob) -> None:
            self.started.add(job.id)
            await self.release.wait()
            self.delivered.append(job.id)

        self.svc = CronService(base_dir=config_dir(), on_job=on_job)
        self.svc._sessions = MagicMock(_sessions={}, reset=AsyncMock())
        self.svc._sessions.tearing_down.return_value = []
        app = web.Application()
        app["state"] = MagicMock(crons=self.svc)
        app.router.add_post("/api/crons/{job_id}/cancel", api_cron_cancel)
        self.server = TestServer(app)

    def send(self, req: urllib.request.Request, port: int, timeout: float, operation: str):
        """The CLI's transport, as a plain loopback request that no proxy setting reroutes."""
        self.sends.append(req.full_url)
        return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            req, timeout=timeout
        )

    async def running_job(self, *, managed: bool = False) -> tuple[str, asyncio.Task]:
        if managed:
            job = await asyncio.to_thread(
                self.svc.add_managed_job, KEY, name="nightly", message="report", every_secs=3600
            )
        else:
            job = await self.svc.add_job_async("nightly", "report", every_secs=3600)
        assert self.svc.trigger_run(job.id)
        await async_wait_until(lambda: job.id in self.started, describe=lambda: "never started")
        task = self.svc._claims[job.id].task
        assert task is not None
        return job.id, task

    async def settled(self, task: asyncio.Task) -> None:
        """Let go of the hold: a run the remove left going would now deliver."""
        self.release.set()
        await async_wait_until(task.done, describe=lambda: "the run never settled")


@contextlib.asynccontextmanager
async def _gateway_up(monkeypatch) -> AsyncIterator[_Gateway]:
    """A gateway the CLI resolves and reaches; an ``async with`` helper, not an async fixture."""
    gw = _Gateway()
    await gw.server.start_server()
    monkeypatch.setattr(
        port_resolution, "resolve_client_port_ex", lambda _p: (gw.server.port, True)
    )
    monkeypatch.setattr(cli_commands, "_gateway_send", gw.send)
    try:
        yield gw
    finally:
        gw.release.set()
        await gw.server.close()
        await asyncio.wait_for(gw.svc.stop(), timeout=30)


def _remove(**fields: Any) -> object:
    """Run ``kirocrew cron remove`` as the CLI does; return its exit code."""
    args = argparse.Namespace(cron_action="remove", job_id=None, managed_by=None)
    vars(args).update(fields)
    try:
        cli_commands._cron(args)
    except SystemExit as exc:
        return exc.code
    return 0


def _on_disk(job_id: str) -> bool:
    return CronService(base_dir=config_dir()).get_job(job_id) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["id", "managed-by"])
async def test_removing_a_running_job_stops_its_run(home, monkeypatch, capsys, by) -> None:
    # From a person's terminal outside every agent process (``home``), as reported.
    async with _gateway_up(monkeypatch) as gateway:
        jid, task = await gateway.running_job(managed=by == "managed-by")

        fields = {"job_id": jid} if by == "id" else {"managed_by": KEY}
        assert await asyncio.to_thread(_remove, **fields) == 0

        assert not gateway.svc.is_running(jid), "the removed job's run is still going"
        gateway.svc._sessions.reset.assert_awaited_with(
            f"cron:{jid}", ends_conversation=True, scope=ANY
        )
        lines = capsys.readouterr().out.splitlines()
        assert lines[0] == f"Cancelled the run in progress: {jid}"
        assert lines[1].startswith(f"Removed job: {jid}"), lines
        assert not _on_disk(jid)
        await gateway.settled(task)
        assert gateway.delivered == [], "the removed job's run still delivered its result"
        assert not gateway.svc._history._job_path(jid).exists(), "the removed job kept history"


@pytest.mark.asyncio
async def test_removing_a_job_with_no_run_in_progress_reads_as_before(
    home, monkeypatch, capsys
) -> None:
    async with _gateway_up(monkeypatch) as gateway:
        jid = (await gateway.svc.add_job_async("nightly", "report", every_secs=3600)).id

        assert await asyncio.to_thread(_remove, job_id=jid) == 0

        assert gateway.sends == [f"http://127.0.0.1:{gateway.server.port}/api/crons/{jid}/cancel"]
        assert capsys.readouterr()[:] == (f"Removed job: {jid}\n", "")
        assert not _on_disk(jid)


@pytest.mark.asyncio
async def test_two_removes_at_once_stop_the_run_once(home, monkeypatch, capsys) -> None:
    async with _gateway_up(monkeypatch) as gateway:
        jid, task = await gateway.running_job()

        codes = await asyncio.gather(
            asyncio.to_thread(_remove, job_id=jid), asyncio.to_thread(_remove, job_id=jid)
        )

        assert sorted(codes) == [0, 1], codes
        out, err = capsys.readouterr()
        assert out.splitlines().count(f"Cancelled the run in progress: {jid}") == 1, out
        assert out.splitlines().count(f"Removed job: {jid}") == 1, out
        assert err == f"Job not found: {jid}\n"
        await gateway.settled(task)
        assert gateway.delivered == []


def _answering(status: int, body: dict | bytes):
    def send(req, port, timeout, operation):
        raw = io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
        if status == 200:
            return contextlib.nullcontext(raw)
        raise urllib.error.HTTPError(req.full_url, status, "status", {}, raw)

    return send


def _raising(exc: BaseException):
    def send(req, port, timeout, operation):
        raise exc

    return send


def _no_send(req, port, timeout, operation):
    raise AssertionError(f"the CLI dialled {req.full_url}")


_MISMATCH = {"error": "Forbidden", "code": "internal_auth_mismatch"}
_LATE = f"the gateway on port {_PORT} did not answer in time"
_FAILED = f"the request to the gateway on port {_PORT} failed: "
_RESET = ConnectionResetError(104, "Connection reset by peer")


@pytest.mark.parametrize(
    ("send", "expected"),
    [
        (_answering(200, {"ok": True, "name": "nightly"}), ("stopped", "")),
        # The run ended; only a one-shot's pause missed the store.
        (_answering(409, {"error": "e", "code": "cron_pause_not_saved"}), ("stopped", "")),
        (_answering(409, {"error": "job is not running"}), ("idle", "")),
        (_answering(404, {"error": "job not found"}), ("idle", "")),
        (
            _answering(409, {"error": "unreadable", "code": "cron_store_unreadable"}),
            ("refused", "unreadable"),
        ),
        (_answering(403, _MISMATCH), ("refused", AUTH_REFUSAL_TEXT["internal_auth_mismatch"])),
        (_answering(500, b"<html>oops</html>"), ("refused", "500 status")),
        (
            _raising(urllib.error.URLError(ConnectionRefusedError(111, "refused"))),
            ("no_gateway", ""),
        ),
        (_raising(urllib.error.URLError(TimeoutError("timed out"))), ("unanswered", _LATE)),
        (_raising(TimeoutError("timed out")), ("unanswered", _LATE)),
        # Past connect, the gateway may have taken the request: never read as idle.
        (_raising(urllib.error.URLError(_RESET)), ("unanswered", f"{_FAILED}{_RESET}")),
        (_raising(_RESET), ("unanswered", f"{_FAILED}{_RESET}")),
        (
            _raising(http.client.IncompleteRead(b"")),
            ("unanswered", f"{_FAILED}IncompleteRead(0 bytes read)"),
        ),
        (
            _raising(_GatewayPeerRefused("not this install's gateway")),
            ("unanswered", "gateway ownership not verified: not this install's gateway"),
        ),
    ],
    ids=[
        "stopped",
        "stopped-pause-not-saved",
        "not-running",
        "not-listed",
        "store-unreadable",
        "credential-mismatch",
        "not-json",
        "nothing-listening",
        "connect-timeout",
        "read-timeout",
        "reset-while-sending",
        "reset-while-reading",
        "answer-cut-off",
        "unproven-peer",
    ],
)
def test_each_gateway_answer_reads_as_stopped_idle_or_a_problem(home, monkeypatch, send, expected):
    monkeypatch.setattr(port_resolution, "resolve_client_port_ex", lambda _p: (_PORT, True))
    monkeypatch.setattr(cli_commands, "_gateway_send", send)

    assert cli_commands._stop_cron_run("0badc0de") == expected


@pytest.mark.parametrize(
    ("listed", "named", "send", "code", "err"),
    [
        (True, False, _no_send, 0, ""),
        (False, True, _no_send, 1, "Job not found: <id>\n"),
        (True, True, _raising(urllib.error.URLError(ConnectionRefusedError(111, "x"))), 0, ""),
        (
            True,
            True,
            _answering(403, _MISMATCH),
            0,
            "Warning: a run of <id> may still be in progress: "
            f"{AUTH_REFUSAL_TEXT['internal_auth_mismatch']}\n",
        ),
        (
            True,
            True,
            _raising(http.client.IncompleteRead(b"")),
            0,
            f"Warning: a run of <id> may still be in progress: {_FAILED}IncompleteRead(0 bytes read)\n",
        ),
    ],
    ids=["no-port-named", "unknown-id", "nothing-listening", "stop-refused", "answer-cut-off"],
)
def test_a_remove_that_stops_no_run_removes_as_before(
    home, monkeypatch, capsys, listed, named, send, code, err
) -> None:
    jid = "0badc0de"
    if listed:
        jid = CronService(base_dir=config_dir()).add_job("nightly", "report", every_secs=3600).id
    monkeypatch.setattr(port_resolution, "resolve_client_port_ex", lambda _p: (_PORT, named))
    monkeypatch.setattr(cli_commands, "_gateway_send", send)

    assert _remove(job_id=jid) == code

    out = f"Removed job: {jid}\n" if listed else ""
    assert capsys.readouterr()[:] == (out, err.replace("<id>", jid))
    assert not _on_disk(jid)


def _two_jobs_under_the_key() -> tuple[str, str]:
    """A store holding the key twice, as an installer race or a hand edit leaves it."""
    svc = CronService(base_dir=config_dir())
    jid = svc.add_managed_job(KEY, name="nightly", message="report", every_secs=3600).id
    path = config_dir() / _CRONS_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    jobs = data["jobs"] if isinstance(data, dict) else data
    jobs.append(dict(jobs[0], id="deadbeef"))
    path.write_text(json.dumps(data), encoding="utf-8")
    return jid, "deadbeef"


def _in_turn(sends: list[str], *answers):
    """The CLI's transport, answering each ask with the next of *answers*."""
    left = list(answers)

    def send(req, port, timeout, operation):
        sends.append(req.full_url)
        return left.pop(0)(req, port, timeout, operation)

    return send


def test_managed_by_asks_a_gateway_that_did_not_answer_no_more(home, monkeypatch, capsys) -> None:
    first, second = _two_jobs_under_the_key()
    sends: list[str] = []
    late = _raising(TimeoutError("timed out"))
    monkeypatch.setattr(port_resolution, "resolve_client_port_ex", lambda _p: (_PORT, True))
    monkeypatch.setattr(cli_commands, "_gateway_send", _in_turn(sends, late))

    assert _remove(managed_by=KEY) == 0

    assert len(sends) == 1, "a gateway that did not answer in time was asked again"
    out, err = capsys.readouterr()
    assert out.splitlines() == [f"Removed job: {j} (managed by {KEY})" for j in (first, second)]
    assert err.splitlines() == [
        f"Warning: a run of {first} may still be in progress: {_LATE}",
        f"Warning: a run of {second} may still be in progress: "
        f"not asked, as the ask for {first} failed",
    ]
    assert not _on_disk(first) and not _on_disk(second)


def test_managed_by_still_asks_after_an_answer_about_one_job(home, monkeypatch, capsys) -> None:
    first, second = _two_jobs_under_the_key()
    sends: list[str] = []
    failed, ok = _answering(500, b"<html>oops</html>"), _answering(200, {"ok": True})
    monkeypatch.setattr(port_resolution, "resolve_client_port_ex", lambda _p: (_PORT, True))
    monkeypatch.setattr(cli_commands, "_gateway_send", _in_turn(sends, failed, ok))

    assert _remove(managed_by=KEY) == 0

    assert len(sends) == 2, "an answer about one job stopped the asks for the rest"
    out, err = capsys.readouterr()
    assert err == f"Warning: a run of {first} may still be in progress: 500 status\n"
    assert out.splitlines() == [
        f"Removed job: {first} (managed by {KEY})",
        f"Cancelled the run in progress: {second}",
        f"Removed job: {second} (managed by {KEY})",
    ]
    assert not _on_disk(first) and not _on_disk(second)


def test_managed_by_asks_no_more_once_no_gateway_is_named(home, monkeypatch, capsys) -> None:
    first, second = _two_jobs_under_the_key()
    looked: list[None] = []

    def no_port(_p):
        looked.append(None)  # with several gateways up, each look warns
        return _PORT, False

    monkeypatch.setattr(port_resolution, "resolve_client_port_ex", no_port)
    monkeypatch.setattr(cli_commands, "_gateway_send", _no_send)

    assert _remove(managed_by=KEY) == 0

    assert len(looked) == 1, "the port was looked up again after none was named"
    out, err = capsys.readouterr()
    assert (out.splitlines(), err) == (
        [f"Removed job: {j} (managed by {KEY})" for j in (first, second)],
        "",
    )


@pytest.mark.parametrize(
    "inside",
    ["its-own-run", "an-agent-chat", "a-shared-runtime-agent", "an-agent-cgroup"],
)
@pytest.mark.parametrize("by", ["id", "managed-by"])
def test_a_remove_from_inside_an_agent_or_a_job_asks_no_cancel(
    home, monkeypatch, capsys, inside, by
) -> None:
    # The CLI cannot tell whether the run is the one it belongs to, and the cancel
    # would end it before the removal: it removes as before, as a job's own cron
    # tools would end the run.
    jid = (
        CronService(base_dir=config_dir())
        .add_managed_job(KEY, name="nightly", message="report", every_secs=3600)
        .id
    )
    if inside == "its-own-run":
        monkeypatch.setenv("KIROCREW_SESSION_KEY", f"cron:{jid}")
    elif inside == "an-agent-chat":
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:chat-1")
    elif inside == "a-shared-runtime-agent":
        monkeypatch.setenv("KIROCREW_RUNTIME_AGENT", "kirocrew")
    else:
        monkeypatch.setattr(aws, "_agent_confinement", lambda: True)
    monkeypatch.setattr(port_resolution, "resolve_client_port_ex", lambda _p: (_PORT, True))
    monkeypatch.setattr(cli_commands, "_gateway_send", _no_send)

    assert _remove(**({"job_id": jid} if by == "id" else {"managed_by": KEY})) == 0

    removed = f"Removed job: {jid}" + ("" if by == "id" else f" (managed by {KEY})")
    assert capsys.readouterr()[:] == (f"{removed}\n", "")
    assert not _on_disk(jid)


@pytest.mark.parametrize("by", ["id", "managed-by"])
def test_a_remove_whose_output_is_not_a_terminal_asks_no_cancel(
    home, monkeypatch, capsys, by
) -> None:
    # A job's command or script child writes to a pipe, and may carry no marker.
    jid = (
        CronService(base_dir=config_dir())
        .add_managed_job(KEY, name="nightly", message="report", every_secs=3600)
        .id
    )
    monkeypatch.setattr(cli_restart_idle, "_stdout_is_terminal", lambda: False)
    monkeypatch.setattr(port_resolution, "resolve_client_port_ex", lambda _p: (_PORT, True))
    monkeypatch.setattr(cli_commands, "_gateway_send", _no_send)

    assert _remove(**({"job_id": jid} if by == "id" else {"managed_by": KEY})) == 0

    removed = f"Removed job: {jid}" + ("" if by == "id" else f" (managed by {KEY})")
    assert capsys.readouterr()[:] == (f"{removed}\n", "")
    assert not _on_disk(jid)

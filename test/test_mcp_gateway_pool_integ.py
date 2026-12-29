"""Integration test: several REAL stub processes must share ONE backend.

A pooling failure is silent: the stub degrades to per-session ``exec`` and every
call still works. So this module counts backends from the outside, by having the
spawned server append a line per launch, instead of reading the pool's private dict.

The only platform branch is where the endpoint is placed.
``test_pool_integ_is_never_silently_skipped_on_windows`` keeps a Windows skip from
removing the only proof of pooling there.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fake_pool_mcp_server import recorded

from kiro_crew import code_fingerprint as cf
from kiro_crew import platform_compat as pc
from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import transport
from kiro_crew.testing.wait import async_wait_until, finished

_FAKE_SERVER = Path(__file__).with_name("fake_pool_mcp_server.py")

#: How long to wait for a stub to register, drive a frame through the gateway
#: and get the reply back. Generous because Windows process creation plus a
#: named-pipe round trip is far slower than a unix socket, and a flaky timeout
#: here would read as "pooling broke".
_REPLY_TIMEOUT = 60.0

#: When a stub closes stdout early, how long to wait for its stderr to close and
#: how much of it to quote in the failure.
_STDERR_DRAIN_SECS = 5.0
_STDERR_TAIL_CHARS = 2000


@pytest.fixture(autouse=True)
def _no_git_fingerprint(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """``run_gatewayd`` warms ``code_fingerprint()`` in-process without a git spawn.

    A cold read would run git on this checkout. Nothing here reads the value, so the
    trusted-git resolver is pinned to "absent" (the mtime rule). The cache is cleared
    on both sides so the pinned value neither reuses a real one nor leaks out.
    """
    monkeypatch.setattr(cf, "trusted_git_bin", lambda: None)
    cf.code_fingerprint.cache_clear()
    yield
    cf.code_fingerprint.cache_clear()


def _endpoint_dir() -> str | None:
    """Where to put the test endpoint.

    POSIX binds under ``/tmp`` because ``AF_UNIX`` caps ``sun_path`` at ~104 bytes and
    macOS ``tmp_path`` exceeds it. Windows named pipes use the platform default.
    """
    return None if pc.IS_WINDOWS else "/tmp"


def _init_frame(req_id: int) -> str:
    return (
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pool-integ", "version": "0.0.0"},
                },
            }
        )
        + "\n"
    )


async def _spawn_stub(
    *,
    socket_path: Path,
    server: str,
    agent: str,
    work_dir: Path,
    home: Path,
    poolable: bool = True,
    session_key: str = "",
    env_json: str = "",
    env_file: Path | None = None,
    target: Path = _FAKE_SERVER,
) -> asyncio.subprocess.Process:
    """Launch a REAL stub process, exactly as the rewriter's overlay would.

    ``target``: the server script the stub names; its bytes are the key's
    ``binary_version``, so editing a copy of the fake re-keys it as an upgrade does.
    ``poolable``: the backend may be shared by connections with the same PoolKey.
    ``session_key``: the session this stub serves, named the way the gateway names
    it: a session token in the stub's env and a ``claim`` binding that token to
    this process (the stub's runtime) before the stub registers. Empty makes
    gatewayd send ``caller=None``.
    ``env_json``: folded into ``effective_env_hash``, a real pool dimension to vary.
    ``env_file``: the same from a file, which the stub reads again when it reconnects.
    """
    env = {**_clean_env(), "KIROCREW_HOME": str(home)}
    env.pop(claim_mod.STUB_SESSION_TOKEN_ENV, None)
    if session_key:
        env["KIROCREW_SESSION_KEY"] = session_key
        token = claim_mod.mint_stub_session_token()
        await claim_mod.send_claim(str(socket_path), os.getpid(), session_key, None, token)
        env[claim_mod.STUB_SESSION_TOKEN_ENV] = token
    else:
        env.pop("KIROCREW_SESSION_KEY", None)
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "kiro_crew.mcp_gateway.stub",
        "--server",
        server,
        "--agent",
        agent,
        "--target-command",
        sys.executable,
        "--target-args",
        str(target),
        "--work-dir",
        str(work_dir),
        "--socket",
        str(socket_path),
        "--sandbox-mode",
        "off",
        "--approval-mode",
        "auto",
        *(["--env-json", env_json] if env_json else []),
        *(["--env-file", str(env_file)] if env_file else []),
        *(["--poolable"] if poolable else []),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        # The stub's own cwd is pinned to the workspace it serves: left unset it
        # inherits pytest's cwd (the checkout), and a real process tree rooted
        # there is exactly the leak the hygiene sweep exists to catch.
        cwd=work_dir,
        # KIROCREW_HOME redirects the stub's fallback audit log into the test's
        # own tree, so a degradation is observable instead of landing in the
        # developer's real home.
        env=env,
    )


def _clean_env() -> dict[str, str]:
    # Drop any inherited channel id: it feeds PoolKey.channel_id, and a value
    # leaking in from the developer's shell would silently change partitioning.
    return {k: v for k, v in os.environ.items() if k != "KIROCREW_CHANNEL_ID"}


async def _drive_frame(proc: asyncio.subprocess.Process, frame: str, req_id: int) -> dict:
    """Write one arbitrary JSON-RPC frame through the stub and read its reply."""
    assert proc.stdin is not None and proc.stdout is not None
    stdin, stdout = proc.stdin, proc.stdout
    stdin.write(frame.encode("utf-8"))
    await stdin.drain()

    async def _read_reply() -> dict:
        while True:
            line = await stdout.readline()
            if not line:
                # The stub is exiting: its stderr names why it degraded.
                assert proc.stderr is not None
                # Read in chunks so a timeout keeps what already arrived. The
                # failure is already decided; the bound only caps the diagnostics.
                err = b""
                try:
                    async with asyncio.timeout(_STDERR_DRAIN_SECS):  # flake-ok: diagnostics only
                        while chunk := await proc.stderr.read(65536):
                            err += chunk
                except TimeoutError:
                    err += b"\n<stderr still open>"
                tail = err.decode("utf-8", "replace")[-_STDERR_TAIL_CHARS:]
                raise AssertionError(f"stub closed stdout before replying; stderr tail:\n{tail}")
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == req_id:
                return msg

    return await asyncio.wait_for(_read_reply(), timeout=_REPLY_TIMEOUT)


async def _drive_initialize(proc: asyncio.subprocess.Process, req_id: int) -> dict:
    """Write one ``initialize`` through the stub and return the parsed reply.

    The pool spawns lazily -- the Register handshake alone creates no backend --
    so a real frame is required to force the spawn-or-reuse decision. Getting
    the reply back also proves the whole chain (stub -> gateway -> backend ->
    stub) carried it, not merely that a process appeared.
    """
    return await _drive_frame(proc, _init_frame(req_id), req_id)


async def _drive_tool_call(proc: asyncio.subprocess.Process, req_id: int) -> dict:
    """Write one ``tools/call`` through the stub.

    ``initialize`` carries no caller block (gatewayd injects on forwarded
    requests, and the handshake is cached across stubs), so proving injection
    needs a per-turn frame.
    """
    frame = (
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": "noop", "arguments": {}},
            }
        )
        + "\n"
    )
    return await _drive_frame(proc, frame, req_id)


async def _reap(procs: list[asyncio.subprocess.Process]) -> None:
    """Tear down stubs through the portable primitive.

    Not ``os.killpg``/``signal.SIGKILL``: those names do not exist on Windows, and the
    ``AttributeError`` escapes handlers written for ``ProcessLookupError``/``OSError``.
    """
    for p in procs:
        if p.returncode is None:
            try:
                await pc.kill_process_tree_async(p.pid, pc.SIGKILL)
            except Exception:  # noqa: BLE001 - teardown must never mask a failure
                pass
    for p in procs:
        try:
            await finished(p.wait(), "process wait")
        except (asyncio.TimeoutError, ProcessLookupError, AssertionError):
            pass


@pytest.mark.asyncio
async def test_a_stub_that_quits_early_is_failed_with_its_stderr(tmp_path: Path) -> None:
    """A stub's early EOF quotes its stderr, even while a child still holds it open."""
    # The child reads the frame before quitting, so the write never races its exit.
    # Its own child keeps stderr open, as a degraded stub's child can, until the
    # test closes stdin.
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import subprocess, sys; sys.stdin.readline(); sys.stderr.write('why-it-quit');"
        " sys.stderr.flush(); subprocess.Popen([sys.executable, '-c',"
        " 'import sys; sys.stdin.read()'], stdout=subprocess.DEVNULL)",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=tmp_path,
    )
    try:
        with pytest.raises(AssertionError, match="(?s)why-it-quit.*stderr still open"):
            await _drive_frame(proc, _init_frame(1), 1)
    finally:
        assert proc.stdin is not None
        proc.stdin.close()
        await _reap([proc])


def _launch_count(log: Path) -> int:
    """How many backend processes the pool actually created."""
    return len(recorded(log))


def _observed_callers(log: Path) -> list[str]:
    """The session key each ``tools/call`` reached the backend carrying."""
    return recorded(log)


@pytest.mark.asyncio
async def test_two_stubs_on_one_backend_are_told_apart(tmp_path: Path, short_sock_dir) -> None:
    """Each session's calls reach the SHARED backend carrying its own identity.

    gatewayd injects the caller block only when the backend advertised
    ``kirocrew.caller-identity`` in a REAL ``initialize`` response, which the in-process
    stub seam never sends. So two real stubs read back what the backend was handed.
    """
    endpoint_root = short_sock_dir
    sock = endpoint_root / "gw.sock"
    work_dir = tmp_path / "ws"
    work_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    launch_log = tmp_path / "launches.txt"
    caller_log = tmp_path / "callers.txt"

    def _resolver(_key: object) -> tuple[str, list[str], dict[str, str], str]:
        return (
            sys.executable,
            [str(_FAKE_SERVER), str(launch_log), str(caller_log)],
            {},
            str(work_dir),
        )

    stop = asyncio.Event()
    daemon = asyncio.create_task(
        gw.run_gatewayd(
            socket_path=sock,
            max_backends=8,
            idle_timeout_secs=300,
            stop_event=stop,
            target_resolver=_resolver,
            prewarm_count=0,
        )
    )
    procs: list[asyncio.subprocess.Process] = []
    try:
        await async_wait_until(
            lambda: transport.endpoint_exists(sock),
            off_loop=True,
            describe=lambda: "gatewayd never bound its endpoint",
        )

        keys = ["dashboard:alice", "dashboard:bob"]
        for i, key in enumerate(keys):
            proc = await _spawn_stub(
                socket_path=sock,
                server="fake",
                agent="probe",
                work_dir=work_dir,
                home=home,
                session_key=key,
            )
            procs.append(proc)
            reply = await _drive_initialize(proc, req_id=i + 1)
            assert "result" in reply, f"stub {key} got no initialize result: {reply}"
            reply = await _drive_tool_call(proc, req_id=100 + i)
            assert "result" in reply, f"stub {key} got no tools/call result: {reply}"

        assert _launch_count(launch_log) == 1, (
            "the two stubs did not share a backend, so this run says nothing "
            "about telling co-tenants apart"
        )

        observed = _observed_callers(caller_log)
        assert observed == keys, (
            f"the shared backend saw {observed!r}, expected {keys!r}. An empty "
            "string means nothing injected a caller block -- the backend cannot "
            "tell its co-tenants apart and every session-scoped path in it "
            "silently falls back to unattached behaviour. Two identical values "
            "would mean worse: one session's identity applied to another's call."
        )
    finally:
        await _reap(procs)
        stop.set()
        await asyncio.wait_for(daemon, timeout=30)


@pytest.mark.asyncio
async def test_worker_and_conductor_stubs_on_one_backend_keep_their_own_identity(
    tmp_path: Path, short_sock_dir
) -> None:
    """Two crewmate workers and a conductor share ONE backend, and each call
    reaches it as its own session.

    The worker's base servers are stubbed under ``kirocrew-mate-worker`` while a
    conductor's are under ``kirocrew-mate-conductor``. The pool has no agent
    dimension, so the three land on one process; what keeps them apart is the
    caller block on each forwarded call. Two workers of different crewmates are
    the case to prove: neither may see the other's session key.
    """
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT
    from kiro_crew.mcp_gateway.mate_overlays import MATE_WORKER_AGENT

    sock = short_sock_dir / "gw.sock"
    work_dir = tmp_path / "ws"
    work_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    launch_log = tmp_path / "launches.txt"
    caller_log = tmp_path / "callers.txt"

    def _resolver(_key: object) -> tuple[str, list[str], dict[str, str], str]:
        return (
            sys.executable,
            [str(_FAKE_SERVER), str(launch_log), str(caller_log)],
            {},
            str(work_dir),
        )

    stop = asyncio.Event()
    daemon = asyncio.create_task(
        gw.run_gatewayd(
            socket_path=sock,
            max_backends=8,
            idle_timeout_secs=300,  # flake-ok: eviction ceiling, never reached by this test
            stop_event=stop,
            target_resolver=_resolver,
            prewarm_count=0,
        )
    )
    procs: list[asyncio.subprocess.Process] = []
    sessions = [
        (MATE_WORKER_AGENT, "dashboard:chat-11"),
        (MATE_CONDUCTOR_AGENT, "dashboard:chat-12"),
        (MATE_WORKER_AGENT, "dashboard:chat-13"),
    ]
    try:
        await async_wait_until(
            lambda: transport.endpoint_exists(sock),
            off_loop=True,
            describe=lambda: "gatewayd never bound its endpoint",
        )
        for i, (agent, key) in enumerate(sessions):
            proc = await _spawn_stub(
                socket_path=sock,
                server="fake",
                agent=agent,
                work_dir=work_dir,
                home=home,
                session_key=key,
            )
            procs.append(proc)
            reply = await _drive_initialize(proc, req_id=i + 1)
            assert "result" in reply, f"stub {key} got no initialize result: {reply}"
        # Interleaved calls, last stub first, so an identity that stuck to the
        # backend from an earlier call would show up on a later one.
        for i, proc in reversed(list(enumerate(procs))):
            reply = await _drive_tool_call(proc, req_id=100 + i)
            assert "result" in reply, f"stub {sessions[i][1]} got no tools/call result: {reply}"

        assert _launch_count(launch_log) == 1, "the three stubs did not share a backend"
        observed = _observed_callers(caller_log)
        assert observed == [key for _agent, key in reversed(sessions)], observed
    finally:
        await _reap(procs)
        stop.set()
        await asyncio.wait_for(daemon, timeout=_REPLY_TIMEOUT)


@pytest.mark.asyncio
async def test_two_UNNAMED_stubs_on_one_backend_get_distinct_namespaces(
    tmp_path: Path, short_sock_dir
) -> None:
    """Co-tenants gatewayd cannot NAME must still be separable.

    With ``caller=None`` a pooled backend would key state on its own shared pid, so
    two unnamed co-tenants would share one ``unresolved:<pid>`` namespace. Each call
    must carry a distinct, non-empty per-connection nonce instead. The nonce is
    asserted, not the identity: a host may legitimately name a stub.
    """
    endpoint_root = short_sock_dir
    sock = endpoint_root / "gw.sock"
    work_dir = tmp_path / "ws"
    work_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    launch_log = tmp_path / "launches.txt"
    caller_log = tmp_path / "callers.txt"
    tenant_log = tmp_path / "tenants.txt"

    def _resolver(_key: object) -> tuple[str, list[str], dict[str, str], str]:
        return (
            sys.executable,
            [str(_FAKE_SERVER), str(launch_log), str(caller_log), str(tenant_log)],
            {},
            str(work_dir),
        )

    stop = asyncio.Event()
    daemon = asyncio.create_task(
        gw.run_gatewayd(
            socket_path=sock,
            max_backends=8,
            idle_timeout_secs=300,
            stop_event=stop,
            target_resolver=_resolver,
            prewarm_count=0,
        )
    )
    procs: list[asyncio.subprocess.Process] = []
    try:
        await async_wait_until(
            lambda: transport.endpoint_exists(sock),
            off_loop=True,
            describe=lambda: "gatewayd never bound its endpoint",
        )

        for i in range(2):
            proc = await _spawn_stub(
                socket_path=sock,
                server="fake",
                agent="probe",
                work_dir=work_dir,
                home=home,
                session_key="",
            )
            procs.append(proc)
            reply = await _drive_initialize(proc, req_id=i + 1)
            assert "result" in reply, f"unnamed stub {i} got no initialize result: {reply}"
            reply = await _drive_tool_call(proc, req_id=100 + i)
            assert "result" in reply, f"unnamed stub {i} got no tools/call result: {reply}"

        assert _launch_count(launch_log) == 1, (
            "the two stubs did not share a backend, so this run says nothing "
            "about separating unnamed co-tenants"
        )

        nonces = _observed_callers(tenant_log)
        assert len(nonces) == 2, f"expected one nonce per call, got {nonces!r}"
        assert all(nonces), (
            f"a call reached the shared backend with no nonce: {nonces!r}. With no "
            "identity and no nonce the backend has nothing left but its own pid, "
            "which is the SHARED process -- both co-tenants land in one namespace."
        )
        assert nonces[0] != nonces[1], (
            f"both unnamed co-tenants got the same nonce {nonces[0]!r}. One "
            "namespace for two sessions is the failure: each one's own "
            "fingerprint check still passes, so a wrong-target action is silent."
        )
    finally:
        await _reap(procs)
        stop.set()
        await asyncio.wait_for(daemon, timeout=30)


@pytest.mark.asyncio
async def test_real_stubs_sharing_a_key_share_one_backend(tmp_path: Path, short_sock_dir) -> None:
    """THE pooling assertion: 3 real stub processes -> exactly 1 MCP server.

    Also asserts partitioning in the same run: a fourth stub under a DIFFERENT
    agent must get its OWN backend. Reuse alone would pass even if PoolKey
    ignored the agent entirely, which would silently break isolation between
    agents -- a correctness bug, not merely a lost optimisation.
    """
    endpoint_root = short_sock_dir
    sock = endpoint_root / "gw.sock"
    work_dir = tmp_path / "ws"
    work_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    launch_log = tmp_path / "launches.txt"

    def _resolver(_key: object) -> tuple[str, list[str], dict[str, str], str]:
        # Every key resolves to the same target, so the ONLY thing that can
        # make the pool spawn twice is the key differing -- which is exactly
        # the property under test.
        return (sys.executable, [str(_FAKE_SERVER), str(launch_log)], {}, str(work_dir))

    stop = asyncio.Event()
    daemon = asyncio.create_task(
        gw.run_gatewayd(
            socket_path=sock,
            max_backends=8,
            idle_timeout_secs=300,
            stop_event=stop,
            target_resolver=_resolver,
            prewarm_count=0,
        )
    )
    procs: list[asyncio.subprocess.Process] = []
    try:
        await async_wait_until(
            lambda: transport.endpoint_exists(sock),
            off_loop=True,
            describe=lambda: "gatewayd never bound its endpoint",
        )

        # --- three stubs, one identical key -------------------------------
        for i in range(3):
            proc = await _spawn_stub(
                socket_path=sock,
                server="fake",
                agent="probe",
                work_dir=work_dir,
                home=home,
            )
            procs.append(proc)
            reply = await _drive_initialize(proc, req_id=i + 1)
            assert "result" in reply, f"stub {i} got no initialize result: {reply}"

        assert _launch_count(launch_log) == 1, (
            f"3 stubs sharing one PoolKey spawned {_launch_count(launch_log)} "
            "backends, expected 1 — pooling is not taking effect. Note this "
            "fails the same way whether the pool double-spawned or the stubs "
            "degraded to per-session exec, which is the point: both are the "
            "silent no-saving failure this test exists to make loud."
        )

        # No stub may have taken the degrade path; a fallback would still have
        # answered initialize, so the reply assertions above cannot see it.
        fallback = home / "logs" / "stub_fallback.jsonl"
        assert not fallback.exists(), f"a stub degraded to per-session exec: {fallback.read_text()}"

        # a different agent SHARES it
        # Measured on real processes: the agent name never reaches the backend,
        # so a second agent declaring this server identically has asked for the
        # process that is already running.
        # On a live host this is worth up to five duplicate backends per common
        # server. Everything that DOES change the process -- command, env, work
        # dir, binary -- is its own PoolKey dimension and still partitions,
        # which the declared-env control at the end of this test measures.
        other = await _spawn_stub(
            socket_path=sock,
            server="fake",
            agent="other-agent",
            work_dir=work_dir,
            home=home,
        )
        procs.append(other)
        reply = await _drive_initialize(other, req_id=99)
        assert "result" in reply, f"second-agent stub got no result: {reply}"

        assert _launch_count(launch_log) == 1, (
            f"a stub under a different agent produced "
            f"{_launch_count(launch_log)} backends total, expected 1 — the "
            "agent is partitioning the pool again, so two agents with identical "
            "server config each burn their own MCP server process."
        )
        assert not fallback.exists(), (
            f"the second agent's stub degraded to per-session exec: " f"{fallback.read_text()}"
        )

        # --- negative control: a real difference still partitions ----------
        # Without this, the assertion above would also pass if the key had
        # stopped partitioning at all. A declared env is the cheapest real
        # dimension to vary here: the resolver hands every key the same target,
        # so ``effective_env_hash`` is the only thing that can differ.
        partitioned = await _spawn_stub(
            socket_path=sock,
            server="fake",
            agent="probe",
            work_dir=work_dir,
            home=home,
            env_json=json.dumps({"DECLARED": "different"}),
        )
        procs.append(partitioned)
        reply = await _drive_initialize(partitioned, req_id=100)
        assert "result" in reply, f"declared-env stub got no result: {reply}"

        assert _launch_count(launch_log) == 2, (
            f"a stub declaring different env produced "
            f"{_launch_count(launch_log)} backends total, expected 2 — the key "
            "has stopped partitioning on execution shape, which would make the "
            "sharing assertion above meaningless."
        )
    finally:
        await _reap(procs)
        stop.set()
        try:
            await asyncio.wait_for(daemon, timeout=30)
        except asyncio.TimeoutError:  # pragma: no cover - daemon shutdown hang
            daemon.cancel()


@pytest.mark.asyncio
async def test_pooled_stubs_get_the_backends_instructions_after_a_respawn_too(
    tmp_path: Path, short_sock_dir
) -> None:
    """MCP ``instructions`` reach every stub of a pooled backend, unchanged.

    gatewayd replays a cached ``initialize`` result to later stubs; after the backend
    dies a new stub must get the replacement's text. The fake stamps its pid into it.
    """
    sock = short_sock_dir / "gw.sock"
    work_dir = tmp_path / "ws"
    work_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    launch_log = tmp_path / "launches.txt"
    # The fake answers ``tools/call`` only while it records callers.
    caller_log = tmp_path / "callers.txt"

    def _resolver(_key: object) -> tuple[str, list[str], dict[str, str], str]:
        return (
            sys.executable,
            [str(_FAKE_SERVER), str(launch_log), str(caller_log)],
            {"FAKE_POOL_INSTRUCTIONS": "Use the fake well."},
            str(work_dir),
        )

    stop = asyncio.Event()
    daemon = asyncio.create_task(
        gw.run_gatewayd(
            socket_path=sock,
            max_backends=8,
            idle_timeout_secs=300,
            stop_event=stop,
            target_resolver=_resolver,
            prewarm_count=0,
        )
    )
    procs: list[asyncio.subprocess.Process] = []
    try:
        await async_wait_until(
            lambda: transport.endpoint_exists(sock),
            off_loop=True,
            describe=lambda: "gatewayd never bound its endpoint",
        )

        async def _instructions_of_a_new_stub(req_id: int) -> str:
            proc = await _spawn_stub(
                socket_path=sock, server="fake", agent="probe", work_dir=work_dir, home=home
            )
            procs.append(proc)
            reply = await _drive_initialize(proc, req_id=req_id)
            assert "result" in reply, reply
            return reply["result"].get("instructions", "")

        first = await _instructions_of_a_new_stub(1)
        second = await _instructions_of_a_new_stub(2)
        backends = recorded(launch_log)
        assert len(backends) == 1, backends
        assert first == f"Use the fake well. pid={backends[0]}"
        assert second == first, "the cached initialize did not replay the instructions"

        await pc.kill_process_tree_async(int(backends[0]), pc.SIGKILL)
        # The next forwarded call finds the backend gone and respawns it; the call
        # that hits the dead one fails retryably, so drive calls (bounded) until one
        # is answered by the replacement.
        for attempt in range(10):
            reply = await _drive_tool_call(procs[0], req_id=100 + attempt)
            if "result" in reply and len(recorded(launch_log)) == 2:
                break
        backends = recorded(launch_log)
        assert len(backends) == 2, backends
        dead = first.removeprefix("Use the fake well. pid=")
        third = await _instructions_of_a_new_stub(3)
        assert third.startswith("Use the fake well. pid="), third
        served_by = third.removeprefix("Use the fake well. pid=")
        assert served_by != dead, "a stub after the respawn was replayed the dead backend's result"
        assert served_by in backends, (served_by, backends)
        fallback = home / "logs" / "stub_fallback.jsonl"
        assert not fallback.exists(), fallback.read_text(encoding="utf-8")
    finally:
        await _reap(procs)
        stop.set()
        try:
            await asyncio.wait_for(daemon, timeout=30)
        except asyncio.TimeoutError:  # pragma: no cover - daemon shutdown hang
            daemon.cancel()


@pytest.mark.asyncio
async def test_real_stubs_without_poolable_get_their_own_backend(
    tmp_path: Path, short_sock_dir
) -> None:
    """The decoupling assertion: a stub exists either way, sharing does not.

    3 non-poolable stubs with one PoolKey must give 3 backends AND no exec fallback:
    the stub must stay in the path to give an MCP Apps callback an address.
    """
    endpoint_root = short_sock_dir
    sock = endpoint_root / "gw.sock"
    work_dir = tmp_path / "ws"
    work_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    launch_log = tmp_path / "launches.txt"

    def _resolver(_key: object) -> tuple[str, list[str], dict[str, str], str]:
        return (sys.executable, [str(_FAKE_SERVER), str(launch_log)], {}, str(work_dir))

    stop = asyncio.Event()
    daemon = asyncio.create_task(
        gw.run_gatewayd(
            socket_path=sock,
            # Deliberately smaller than the number of private backends: they are
            # outside this budget, so a cap of 1 must not throttle or reject
            # them. A shared-budget implementation fails here.
            max_backends=1,
            idle_timeout_secs=300,
            stop_event=stop,
            target_resolver=_resolver,
            prewarm_count=0,
        )
    )
    procs: list[asyncio.subprocess.Process] = []
    # pid -> the process's start-time identity token, read WHILE it is alive.
    # The survivor check below is a PID-reuse guard, not a bare existence probe:
    # a recycled pid compares unequal (or unreadable -> ``None``), so a new,
    # unrelated process landing on a reaped backend's pid number cannot read as
    # one of our backends surviving.
    backend_ids: dict[int, str | None] = {}
    try:
        await async_wait_until(
            lambda: transport.endpoint_exists(sock),
            off_loop=True,
            describe=lambda: "gatewayd never bound its endpoint",
        )

        for i in range(3):
            proc = await _spawn_stub(
                socket_path=sock,
                server="fake",
                agent="probe",
                work_dir=work_dir,
                home=home,
                poolable=False,
            )
            procs.append(proc)
            reply = await _drive_initialize(proc, req_id=i + 1)
            assert "result" in reply, f"stub {i} got no initialize result: {reply}"

        assert _launch_count(launch_log) == 3, (
            f"3 non-poolable stubs sharing one PoolKey produced "
            f"{_launch_count(launch_log)} backends, expected 3 — they were "
            "collapsed onto a shared backend, which is the silent cross-session "
            "sharing this path exists to avoid."
        )

        fallback = home / "logs" / "stub_fallback.jsonl"
        assert not fallback.exists(), (
            "a non-poolable stub degraded to per-session exec instead of going "
            f"through the gateway, so it has no callback address: "
            f"{fallback.read_text()}"
        )
        # The fake server records under ``<log>.d/<pid>.txt``, so the file names
        # are the backend pids the daemon is answerable for. Capture each pid's
        # start-time identity HERE, while the backend is still alive and before
        # the reap below, so the post-teardown survivor check can tell a genuine
        # survivor from a reaped pid recycled onto an unrelated process.
        backend_ids = {
            int(p.stem): pc.process_start_time(int(p.stem))
            for p in Path(f"{launch_log}.d").iterdir()
        }
        assert len(backend_ids) == 3
        # Every token must be readable HERE: the backends are alive at this
        # point, so a ``None`` means the identity probe itself failed, not that
        # a pid was reused. Asserting it keeps the survivor check below from
        # passing vacuously -- an all-``None`` capture would make every pid
        # "not a survivor" regardless of what the pool actually did.
        assert all(
            token is not None for token in backend_ids.values()
        ), f"could not read a start-time identity for a live backend: {backend_ids}"
    finally:
        await _reap(procs)
        stop.set()
        try:
            await asyncio.wait_for(daemon, timeout=30)
        except asyncio.TimeoutError:  # pragma: no cover - daemon shutdown hang
            daemon.cancel()
    # ``shutdown_all`` reaps private backends, so none may outlive ``run_gatewayd``.
    # Survivors are matched by ``process_start_time``, not bare ``pid_exists``: a
    # reaped pid can be recycled. A token unreadable at capture (``None``) is not counted.
    survivors = [
        pid
        for pid, token in backend_ids.items()
        if token is not None and pc.pid_exists(pid) and pc.process_start_time(pid) == token
    ]
    assert not survivors, (
        f"private backends {survivors} outlived run_gatewayd: their reap was not "
        "joined by shutdown_all"
    )


@pytest.mark.asyncio
async def test_a_credential_added_during_a_restart_ends_the_sharing(
    tmp_path: Path, short_sock_dir, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two open chats share a backend until their server's env names a credential.

    A shared backend never gets an ``OAUTH*`` key, so each stub that reconnects after
    the edit must be served a backend of its own, as a new chat's would be. The edit
    lands after each stub's first attempt failed, so after it first read the env.
    """
    monkeypatch.setenv("KIROCREW_MCP_LOG", "INFO")
    sock = short_sock_dir / "gw.sock"
    work_dir = tmp_path / "ws"
    work_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    launch_log = tmp_path / "launches.txt"
    # Named so that the fake answers ``tools/call``.
    caller_log = tmp_path / "callers.txt"
    env_file = tmp_path / "env.json"
    env_file.write_text(json.dumps({"MODE": "1"}), encoding="utf-8")

    def _resolver(_key: object) -> tuple[str, list[str], dict[str, str], str]:
        args = [str(_FAKE_SERVER), str(launch_log), str(caller_log)]
        return (sys.executable, args, {}, str(work_dir))

    async def _missed_the_gateway(proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        while line := await proc.stderr.readline():
            if b"gateway not back yet" in line:
                return
        raise AssertionError("the stub quit instead of waiting for the gateway")

    async def _start(stop: asyncio.Event) -> asyncio.Task[None]:
        daemon = asyncio.create_task(
            gw.run_gatewayd(
                socket_path=sock,
                max_backends=8,
                idle_timeout_secs=300,
                stop_event=stop,
                target_resolver=_resolver,
                prewarm_count=0,
            )
        )
        await async_wait_until(
            lambda: transport.endpoint_exists(sock),
            off_loop=True,
            describe=lambda: "gatewayd never bound its endpoint",
        )
        return daemon

    stop = asyncio.Event()
    daemon = await _start(stop)
    procs: list[asyncio.subprocess.Process] = []
    try:
        for i in range(2):
            proc = await _spawn_stub(
                socket_path=sock,
                server="fake",
                agent="probe",
                work_dir=work_dir,
                home=home,
                env_file=env_file,
            )
            procs.append(proc)
            assert "result" in await _drive_initialize(proc, req_id=i + 1)
        assert _launch_count(launch_log) == 1

        stop.set()
        await asyncio.wait_for(daemon, timeout=30)
        for proc in procs:
            await asyncio.wait_for(_missed_the_gateway(proc), timeout=_REPLY_TIMEOUT)
        env_file.write_text(
            json.dumps({"MODE": "1", "OAUTH_TOKEN": "secret://name"}), encoding="utf-8"
        )
        stop = asyncio.Event()
        daemon = await _start(stop)

        # Each reconnecting stub replays ``initialize``, which starts its backend.
        await async_wait_until(
            lambda: _launch_count(launch_log) >= 3,
            timeout=_REPLY_TIMEOUT,
            off_loop=True,
            describe=lambda: f"{_launch_count(launch_log) - 1} backends for 2 reconnected stubs",
        )
        for i, proc in enumerate(procs):
            assert (await _drive_tool_call(proc, req_id=10 + i))["id"] == 10 + i
        assert _launch_count(launch_log) == 3
    finally:
        await _reap(procs)
        stop.set()
        try:
            await asyncio.wait_for(daemon, timeout=30)
        except asyncio.TimeoutError:  # pragma: no cover - daemon shutdown hang
            daemon.cancel()


def _windows_collect_ignore() -> list[str]:
    """Read the Windows exclusion list from its DATA FILE, not conftest's runtime state.

    conftest fills its set only when ``platform_compat.IS_WINDOWS``, so on Linux, where
    this guard runs, it is empty and every membership check would pass vacuously.
    ``windows-collect-ignore.txt`` is also read by ``scripts/ci-surface-tests.py``.
    """
    listfile = Path(__file__).with_name("windows-collect-ignore.txt")
    found = [
        name
        for name in (
            ln.split("#", 1)[0].strip() for ln in listfile.read_text(encoding="utf-8").splitlines()
        )
        if name
    ]
    assert found, (
        f"could not read any excluded filenames from {listfile.name} — this "
        "guard has gone blind and would pass no matter what was excluded"
    )
    return found


def test_pool_integ_is_never_silently_skipped_on_windows() -> None:
    """Guard the coverage, not the code.

    Windows silently filters via ``windows-collect-ignore.txt`` (whole files) and
    ``windows-expected-failures.txt`` (node ids). A skipped test asserts nothing, so
    this guard runs on Linux and fails if the pooling proof lands in either list.
    """
    this_file = Path(__file__).name

    assert this_file not in set(_windows_collect_ignore()), (
        f"{this_file} was added to windows-collect-ignore.txt — the only positive "
        "proof that pooling happens would stop running on Windows"
    )

    listfile = Path(__file__).with_name("windows-expected-failures.txt")
    if listfile.exists():
        entries = [
            ln.strip()
            for ln in listfile.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.startswith("#")
        ]
        offenders = [e for e in entries if e.startswith(f"test/{this_file}::")]
        assert not offenders, f"pooling assertions were added to the Windows skip list: {offenders}"


def test_every_consumer_of_the_fake_reads_it_through_recorded() -> None:
    """Whoever spawns the fake must read its history through ``recorded``.

    The fake writes one file per pid under ``<log>.d/``, so opening the log path
    yields an empty list that looks like a broken gateway. The import is found in the
    AST, since plain text would accept a mention in a comment.
    """
    import ast

    fake = "fake_pool_mcp_server"
    test_dir = Path(__file__).parent
    scanned = 0
    offenders: list[str] = []
    # rglob, not glob: a consumer under test/e2e/ would spawn the same fake and
    # inherit the same layout.
    for path in sorted(test_dir.rglob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        if f"{fake}.py" not in source:
            continue
        scanned += 1
        binds = any(
            isinstance(node, ast.ImportFrom)
            and node.module == fake
            and any(alias.name == "recorded" for alias in node.names)
            for node in ast.walk(ast.parse(source))
        )
        if not binds:
            offenders.append(str(path.relative_to(test_dir)))

    assert not offenders, (
        f"these modules spawn {fake} but do not import its `recorded` reader, so "
        f"they read the per-pid layout themselves and go blind when it moves: "
        f"{offenders}"
    )
    # A guard that found nobody to check would pass while saying nothing, which is
    # the one way this could go green after the fake is renamed out from under it.
    assert scanned, f"no module names {fake}.py — this guard has gone blind"


@pytest.mark.asyncio
async def test_backends_hosting_stub_covers_exclusive() -> None:
    """The stub lookup must cover exclusive (private) backends too: a
    private stub rekeys like a pooled one, and omitting it would leave the
    previous caller's subscriptions routing to the new owner."""
    from kiro_crew.mcp_gateway.pool import BackendPool

    class _Stub:
        def __init__(self, inboxes: dict) -> None:
            self._stub_inboxes = inboxes

    pool = BackendPool(max_backends=4)
    pooled = _Stub({"s-pooled": object()})
    private = _Stub({"s-private": object()})
    pool._backends["d1"] = pooled  # type: ignore[assignment]
    pool._exclusive["d2"] = private  # type: ignore[assignment]
    assert pool.backends_hosting_stub("s-pooled") == [pooled]
    assert pool.backends_hosting_stub("s-private") == [private]
    assert pool.backends_hosting_stub("s-none") == []


# admission: a private-stub storm

#: Private (non-poolable) stubs launched at once. The storm the spawn gate exists
#: for is ~30 such stubs; every one is a full Python process importing
#: ``kiro_crew`` plus its backend, so this suite runs a smaller storm with a
#: proportionally smaller gate. The assertions are the same shape at any size.
_STORM_STUBS = 12
_STORM_CAPACITY = 3
_STORM_INIT_DELAY = 0.4


def _windows(log: Path) -> list[tuple[float, float]]:
    """``(launch, initialized)`` epoch pairs the slow fake recorded."""
    out: list[tuple[float, float]] = []
    for ln in recorded(log):
        parts = ln.split()
        if len(parts) == 3:
            out.append((float(parts[1]), float(parts[2])))
    return out


def _max_overlap(windows: list[tuple[float, float]]) -> int:
    events = sorted(
        [(a, 1) for a, _ in windows] + [(b, -1) for _, b in windows], key=lambda e: (e[0], e[1])
    )
    live = peak = 0
    for _, delta in events:
        live += delta
        peak = max(peak, live)
    return peak


@pytest.mark.asyncio
async def test_a_private_stub_storm_is_admitted_a_few_at_a_time_and_all_reach_ready(
    tmp_path: Path, short_sock_dir, monkeypatch: pytest.MonkeyPatch
) -> None:
    """THE admission assertion, from the outside.

    ``_STORM_STUBS`` non-poolable stubs register at once (``max_backends`` does not
    bound them). Every stub is answered, at most ``_STORM_CAPACITY`` spawn+initialize
    windows overlap (from the fake's stamps), and no stub falls back to exec.
    """
    sock = short_sock_dir / "gw.sock"
    work_dir = tmp_path / "ws"
    work_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    launch_log = tmp_path / "launches.txt"
    window_log = tmp_path / "windows.txt"

    def _resolver(_key: object) -> tuple[str, list[str], dict[str, str], str]:
        return (
            sys.executable,
            [str(_FAKE_SERVER), str(launch_log)],
            {
                "FAKE_POOL_INIT_DELAY_SECS": str(_STORM_INIT_DELAY),
                "FAKE_POOL_WINDOW_LOG": str(window_log),
            },
            str(work_dir),
        )

    stop = asyncio.Event()
    daemon = asyncio.create_task(
        gw.run_gatewayd(
            socket_path=sock,
            max_backends=8,
            idle_timeout_secs=300,
            stop_event=stop,
            target_resolver=_resolver,
            prewarm_count=0,
            spawn_concurrency=_STORM_CAPACITY,
            spawn_concurrency_min=1,
            spawn_concurrency_max=8,
            spawn_queue_wait_secs=120.0,
            initialize_timeout_secs=30.0,
        )
    )
    procs: list[asyncio.subprocess.Process] = []
    try:
        await async_wait_until(
            lambda: transport.endpoint_exists(sock),
            off_loop=True,
            describe=lambda: "gatewayd never bound its endpoint",
        )

        for _ in range(_STORM_STUBS):
            procs.append(
                await _spawn_stub(
                    socket_path=sock,
                    server="fake",
                    agent="storm",
                    work_dir=work_dir,
                    home=home,
                    poolable=False,
                )
            )
        replies = await asyncio.gather(
            *(_drive_initialize(proc, req_id=i + 1) for i, proc in enumerate(procs)),
            return_exceptions=True,
        )
        failures = [r for r in replies if isinstance(r, BaseException) or "result" not in r]
        assert (
            not failures
        ), f"{len(failures)} of {_STORM_STUBS} stubs never got initialize answered: {failures[:3]}"

        assert _launch_count(launch_log) == _STORM_STUBS, "one private backend per stub"
        windows = _windows(window_log)
        assert len(windows) == _STORM_STUBS
        peak = _max_overlap(windows)
        assert peak <= _STORM_CAPACITY, (
            f"{peak} spawn+initialize windows were open at once; the gate allows "
            f"{_STORM_CAPACITY}. Without admission all {_STORM_STUBS} fork together."
        )
        assert peak >= 2, "the storm never overlapped at all, so the bound was not exercised"
        assert not (
            home / "logs" / "stub_fallback.jsonl"
        ).exists(), "a stub fell back to a per-session exec: capacity must queue, never degrade"
    finally:
        await _reap(procs)
        stop.set()
        await asyncio.wait_for(daemon, timeout=60)

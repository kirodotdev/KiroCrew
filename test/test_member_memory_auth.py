"""Ordinary authentication stays independent of canonical memory routing."""

import asyncio
import os
import socket
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request

from kiro_crew import execution_context
from kiro_crew import member_memory_auth as auth
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers import _shared
from kiro_crew.execution_context import bind_session_execution, read_session_execution
from kiro_crew.testing.ids import UNALLOCATABLE_PID

env = _member_env


@pytest.mark.asyncio
async def test_internal_request_captures_one_member_before_other_work(env):
    req = request(env, internal=True)
    scope = await _shared.member_request_scope(req)
    assert scope.store == "member-alice"
    await env.bind_session_async("dashboard:bob", "member-bob")
    await asyncio.to_thread(
        bind_session_execution,
        "dashboard:alice",
        read_session_execution("dashboard:bob"),
        replace_existing=True,
    )
    again = await _shared.member_request_scope(req)
    assert again is scope
    assert again.execution.member_id == "alice"


@pytest.mark.asyncio
async def test_untrusted_header_does_not_authenticate_memory_request(env):
    scope = await _shared.member_request_scope(request(env, internal=False))
    assert not scope.verified
    assert scope.execution is None


@pytest.mark.asyncio
async def test_bare_session_header_is_not_a_verified_scope(env, monkeypatch):
    """An internal caller's own word about its session buys no member scope."""
    read = Mock(side_effect=AssertionError("unexpected canonical read"))
    monkeypatch.setattr(execution_context, "read_session_execution", read)

    scope = await _shared.member_request_scope(request(env, internal=True, attested=False))

    assert scope.session == "dashboard:alice"
    assert not scope.verified
    assert scope.store is None
    assert scope.execution is None
    read.assert_not_called()


@pytest.mark.asyncio
async def test_kernel_attested_peer_keeps_its_member_scope(env):
    scope = await _shared.member_request_scope(request(env, internal=True))

    assert scope.verified
    assert scope.store == "member-alice"


@pytest.mark.asyncio
async def test_signed_token_attests_the_key_it_verifies_to(env, monkeypatch):
    monkeypatch.setattr(auth, "verify_session_token", lambda token: "dashboard:alice")

    scope = await _shared.member_request_scope(
        request(env, internal=True, attested=False, session_token="signed")
    )

    assert scope.verified
    assert scope.store == "member-alice"


@pytest.mark.asyncio
async def test_token_naming_another_session_attests_neither(env, monkeypatch):
    monkeypatch.setattr(auth, "verify_session_token", lambda token: "dashboard:bob")

    scope = await _shared.member_request_scope(
        request(env, internal=True, attested=False, session_token="signed")
    )

    assert scope.session == "dashboard:alice"
    assert not scope.verified
    assert scope.store is None


@pytest.mark.asyncio
async def test_missing_canonical_member_is_not_global(env):
    from kiro_crew.history import ConversationLog

    key = "dashboard:missing"
    await asyncio.to_thread(ConversationLog().update_metadata, key, {"memory_store": "member-bob"})
    scope = await _shared.member_request_scope(request(env, session=key, internal=True))
    assert not scope.verified
    assert scope.store is None


@pytest.mark.asyncio
async def test_code_cron_uses_captured_execution_without_a_transcript(env):
    from kiro_crew.cron import CronJob
    from kiro_crew.execution_context import resolve_member_execution

    execution = resolve_member_execution(KiroCrewConfig.load(), "alice")
    job = CronJob(
        id="member-cron",
        name="synthetic",
        message="run",
        execution_context=execution.to_record(),
        member_id="alice",
        memory_store="member-alice",
        script="scripts/example.py:run",
    )
    env.state.crons = SimpleNamespace(_jobs=[job])

    scope = await _shared.member_request_scope(
        request(env, session="cron:member-cron", internal=True)
    )

    assert scope.verified
    assert scope.store == "member-alice"
    assert scope.execution == execution


@pytest.mark.asyncio
async def test_missing_code_cron_record_does_not_fall_back_to_global(env):
    from kiro_crew.cron import CronJob

    env.state.crons = SimpleNamespace(
        _jobs=[
            CronJob(
                id="broken-cron",
                name="synthetic",
                message="run",
                member_id="alice",
                memory_store="member-alice",
            )
        ]
    )

    scope = await _shared.member_request_scope(
        request(env, session="cron:broken-cron", internal=True)
    )

    assert not scope.verified
    assert scope.store is None


@pytest.mark.parametrize("peer", [None, False, 0])
def test_owner_bootstrap_requires_positive_peer_identity(monkeypatch, peer):
    monkeypatch.setattr(auth, "_request_peer_pid", lambda req: peer)
    monkeypatch.setattr(auth.platform_compat, "get_process_start_id", lambda pid: None)
    assert not auth.local_owner_bootstrap_allowed(SimpleNamespace())


@pytest.mark.parametrize(
    "host,backend,allowed", [(False, False, False), (True, False, True), (False, True, True)]
)
def test_owner_bootstrap_keeps_host_or_tracked_backend_permission(
    monkeypatch, host, backend, allowed
):
    monkeypatch.setattr(auth, "_request_peer_pid", lambda req: 123)
    monkeypatch.setattr(auth.platform_compat, "get_process_start_id", lambda pid: "start-id")
    monkeypatch.setattr(auth, "_verified_host_process", lambda pid: host)
    monkeypatch.setattr(
        auth, "_gateway_spawned_app_backend", lambda pid: "demo-app" if backend else None
    )
    assert auth.local_owner_bootstrap_allowed(SimpleNamespace()) is allowed


def test_owner_bootstrap_provenance_names_the_spawned_backend_that_owns_the_caller(
    monkeypatch,
):
    """A caller owned by a gateway-spawned backend is attributed to that app."""
    monkeypatch.setattr(auth, "_request_peer_pid", lambda req: 123)
    monkeypatch.setattr(auth.platform_compat, "get_process_start_id", lambda pid: "start-id")
    monkeypatch.setattr(auth, "_verified_host_process", lambda pid: False)
    monkeypatch.setattr(auth, "_gateway_spawned_app_backend", lambda pid: "demo-app")
    assert auth.local_owner_bootstrap_provenance(SimpleNamespace()) == auth.LocalOwnerProvenance(
        app="demo-app", basis="spawned-app"
    )


def test_owner_bootstrap_provenance_prefers_the_app_name_over_an_anonymous_host_verdict(
    monkeypatch,
):
    """An unsandboxed backend also passes as a host process; the app name still wins.

    The registry answer is what the audit record needs, so the attribution does
    not depend on which leg happens to be consulted first.
    """
    monkeypatch.setattr(auth, "_request_peer_pid", lambda req: 123)
    monkeypatch.setattr(auth.platform_compat, "get_process_start_id", lambda pid: "start-id")
    monkeypatch.setattr(auth, "_verified_host_process", lambda pid: True)
    monkeypatch.setattr(auth, "_gateway_spawned_app_backend", lambda pid: "demo-app")
    provenance = auth.local_owner_bootstrap_provenance(SimpleNamespace())
    assert provenance is not None
    assert provenance.app == "demo-app"


def test_owner_bootstrap_provenance_leaves_a_host_process_unattributed(monkeypatch):
    monkeypatch.setattr(auth, "_request_peer_pid", lambda req: 123)
    monkeypatch.setattr(auth.platform_compat, "get_process_start_id", lambda pid: "start-id")
    monkeypatch.setattr(auth, "_verified_host_process", lambda pid: True)
    monkeypatch.setattr(auth, "_gateway_spawned_app_backend", lambda pid: None)
    assert auth.local_owner_bootstrap_provenance(SimpleNamespace()) == auth.LocalOwnerProvenance(
        app=None, basis=auth._host_process_basis()
    )


def test_owner_bootstrap_provenance_is_none_when_neither_leg_admits(monkeypatch):
    monkeypatch.setattr(auth, "_request_peer_pid", lambda req: 123)
    monkeypatch.setattr(auth.platform_compat, "get_process_start_id", lambda pid: "start-id")
    monkeypatch.setattr(auth, "_verified_host_process", lambda pid: False)
    monkeypatch.setattr(auth, "_gateway_spawned_app_backend", lambda pid: None)
    assert auth.local_owner_bootstrap_provenance(SimpleNamespace()) is None


@pytest.mark.parametrize("host", [True, False])
def test_owner_bootstrap_provenance_lets_the_host_leg_decide_when_the_registry_raises(
    monkeypatch, host
):
    """A registry that cannot answer names no app and widens nothing.

    Admission then rests on the host leg alone, exactly as for a caller no
    backend owns: the attribution is lost, the verdict is unchanged.
    """
    monkeypatch.setattr(auth, "_request_peer_pid", lambda req: 123)
    monkeypatch.setattr(auth.platform_compat, "get_process_start_id", lambda pid: "start-id")
    monkeypatch.setattr(auth, "_verified_host_process", lambda pid: host)

    def _boom(pid):
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(auth, "_gateway_spawned_app_backend", _boom)
    provenance = auth.local_owner_bootstrap_provenance(SimpleNamespace())
    if host:
        assert provenance == auth.LocalOwnerProvenance(app=None, basis=auth._host_process_basis())
    else:
        assert provenance is None
    assert auth.local_owner_bootstrap_allowed(SimpleNamespace()) is host


def test_gateway_spawned_app_backend_names_no_app_when_the_registry_cannot_import(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def _refuse_backend(name, *args, **kwargs):
        if name == "kiro_crew.apps.backend":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _refuse_backend)
    assert auth._gateway_spawned_app_backend(123) is None


def test_unknown_process_incarnation_never_bootstraps_owner(monkeypatch):
    monkeypatch.setattr(auth, "_request_peer_pid", lambda req: 123)
    monkeypatch.setattr(auth.platform_compat, "get_process_start_id", lambda pid: None)
    provenance = Mock(return_value=True)
    monkeypatch.setattr(auth, "_verified_host_process", provenance)
    backend = Mock(return_value="demo-app")
    monkeypatch.setattr(auth, "_gateway_spawned_app_backend", backend)
    assert not auth.local_owner_bootstrap_allowed(SimpleNamespace())
    provenance.assert_not_called()
    backend.assert_not_called()


@pytest.mark.parametrize(
    "platform,answer", [("linux", None), ("linux", False), ("darwin", None), ("darwin", True)]
)
def test_unknown_or_sandboxed_host_provenance_refuses_owner(monkeypatch, platform, answer):
    monkeypatch.setattr(auth.sys, "platform", platform)
    monkeypatch.setattr(auth.platform_compat, "process_namespaces_match", lambda *a: answer)
    monkeypatch.setattr(
        auth.platform_compat,
        "process_mount_namespaces_match_without_user_namespaces",
        lambda *a: None,
    )
    monkeypatch.setattr(auth.platform_compat, "process_is_sandboxed", lambda *a: answer)
    assert not auth._verified_host_process(123)


@pytest.mark.parametrize("peer", ["match", "mismatch", "unverifiable"])
def test_owner_bootstrap_checks_unix_peer_before_process_provenance(monkeypatch, peer):
    from kiro_crew.dashboard import token_auth
    from kiro_crew.mcp_gateway import socketsec

    sock = object()
    monkeypatch.setattr(token_auth, "_unix_request_socket", lambda _request: sock)
    monkeypatch.setattr(
        socketsec, "check_peer_is_self", lambda _sock: socketsec.PeerCredResult(peer)
    )
    read_pid = Mock(return_value=123)
    provenance = Mock(return_value=True)
    monkeypatch.setattr(socketsec, "get_peer_pid", read_pid)
    monkeypatch.setattr(auth.platform_compat, "get_process_start_id", lambda _pid: "start-id")
    monkeypatch.setattr(auth, "_verified_host_process", provenance)
    monkeypatch.setattr(auth, "_unix_peer_unchanged", lambda *_a: True)

    assert auth.local_owner_bootstrap_allowed(SimpleNamespace()) is (peer == "match")
    if peer == "match":
        # Before the host check, and once more after it.
        assert read_pid.call_args_list == [((sock,),)] * 2
        provenance.assert_called_once_with(123)
    else:
        read_pid.assert_not_called()
        provenance.assert_not_called()


@pytest.mark.parametrize(
    "server,client",
    [
        (None, None),
        (("192.0.2.1", 1000), ("127.0.0.1", 2000)),
        (("127.0.0.1", 1000), ("192.0.2.2", 2000)),
    ],
)
def test_owner_bootstrap_requires_both_tcp_endpoints_to_be_loopback(monkeypatch, server, client):
    from kiro_crew.dashboard import token_auth

    monkeypatch.setattr(token_auth, "_unix_request_socket", lambda _request: None)
    resolve = Mock(return_value=123)
    monkeypatch.setattr(auth.platform_compat, "get_tcp_peer_pid", resolve)
    transport = SimpleNamespace(
        get_extra_info=lambda name: {"sockname": server, "peername": client}[name]
    )
    assert not auth.local_owner_bootstrap_allowed(SimpleNamespace(transport=transport))
    resolve.assert_not_called()


def test_owner_bootstrap_requires_transport_and_available_tcp_resolver(monkeypatch):
    from kiro_crew.dashboard import token_auth

    monkeypatch.setattr(token_auth, "_unix_request_socket", lambda _request: None)
    monkeypatch.setattr(auth.platform_compat, "get_tcp_peer_pid", None)
    assert not auth.local_owner_bootstrap_allowed(SimpleNamespace())
    transport = SimpleNamespace(get_extra_info=lambda _name: ("127.0.0.1", 1234))
    assert not auth.local_owner_bootstrap_allowed(SimpleNamespace(transport=transport))


class _Transport:
    """An accepted connection's transport, weak-referenceable as asyncio's are."""

    def __init__(self, server, client):
        self._extra = {"sockname": server, "peername": client}

    def get_extra_info(self, name):
        return self._extra[name]


@pytest.mark.parametrize("pid", [123, True, None])
def test_owner_bootstrap_uses_exact_tcp_pair_and_valid_process_identity(monkeypatch, pid):
    from kiro_crew.dashboard import token_auth

    monkeypatch.setattr(token_auth, "_unix_request_socket", lambda _request: None)
    server, client = ("::1", 1234, 0, 0), ("::1", 5678, 0, 0)
    transport = _Transport(server, client)
    resolve = Mock(return_value=pid)
    provenance = Mock(return_value=True)
    monkeypatch.setattr(auth.platform_compat, "get_tcp_peer_pid", resolve)
    monkeypatch.setattr(auth.platform_compat, "get_tcp_peer_pids", lambda *_a: {pid})
    monkeypatch.setattr(auth.platform_compat, "get_process_start_id", lambda _pid: "start-id")
    monkeypatch.setattr(auth, "_verified_host_process", provenance)
    assert auth.local_owner_bootstrap_allowed(SimpleNamespace(transport=transport)) is (pid == 123)
    resolve.assert_called_once_with(server[:2], client[:2])
    if pid == 123:
        provenance.assert_called_once_with(123)
    else:
        provenance.assert_not_called()


def test_owner_bootstrap_resolves_a_tcp_caller_once_per_connection(monkeypatch):
    from kiro_crew.dashboard import token_auth

    monkeypatch.setattr(token_auth, "_unix_request_socket", lambda _request: None)
    server, client = ("127.0.0.1", 1234), ("127.0.0.1", 5678)
    resolve = Mock(return_value=123)
    start_ids = {123: "start-a"}
    monkeypatch.setattr(auth.platform_compat, "get_tcp_peer_pid", resolve)
    owners = {123}
    monkeypatch.setattr(auth.platform_compat, "get_tcp_peer_pids", lambda *_a: owners)
    monkeypatch.setattr(auth.platform_compat, "get_process_start_id", start_ids.get)
    kept_alive = SimpleNamespace(transport=_Transport(server, client))

    assert [auth._request_peer_pid(kept_alive) for _ in range(3)] == [123, 123, 123]
    assert resolve.call_count == 1
    # A new connection resolves its own caller, whatever an earlier one resolved.
    assert auth._request_peer_pid(SimpleNamespace(transport=_Transport(server, client))) == 123
    assert resolve.call_count == 2
    # A recycled pid on the kept-alive connection is resolved afresh, never trusted.
    start_ids[123] = "start-b"
    assert auth._request_peer_pid(kept_alive) == 123
    assert resolve.call_count == 3
    # One that left the connection before its start id was read names nobody.
    owners.clear()
    assert auth._request_peer_pid(SimpleNamespace(transport=_Transport(server, client))) is None


@pytest.fixture
def unix_peer(monkeypatch):
    """A request on a real unix socket whose peer is this process."""
    if sys.platform == "win32":
        pytest.skip("AF_UNIX")
    from kiro_crew.dashboard import token_auth

    left, right = socket.socketpair(socket.AF_UNIX)
    monkeypatch.setattr(token_auth, "_unix_request_socket", lambda _request: left)
    monkeypatch.setattr(auth, "_gateway_spawned_app_backend", lambda _pid: None)
    monkeypatch.setattr(auth, "_verified_host_process", lambda _pid: True)
    start_id = auth.platform_compat.get_process_start_id(os.getpid())
    with left, right:
        yield SimpleNamespace(protocol=SimpleNamespace(unix_peer=(os.getpid(), start_id)))


@pytest.fixture
def pidfds(monkeypatch):
    """``(opened, closed)``: every pidfd the socket gave, and every one closed."""
    opened, closed = [], []
    real, close = auth.platform_compat.unix_socket_peer_pidfd, os.close

    def opens(sock):
        fd = real(sock)
        opened.append(fd)
        return fd

    def closes(fd):
        closed.append(fd)
        close(fd)

    monkeypatch.setattr(auth.platform_compat, "unix_socket_peer_pidfd", opens)
    monkeypatch.setattr(auth, "os", Mock(wraps=os, close=closes))
    return opened, closed


def _answers(request):
    """What the owner-token mint and the session-less check each make of the caller."""
    return auth.local_owner_bootstrap_allowed(request), bool(auth._request_peer_pids(request))


def _socket_of(request):
    from kiro_crew.dashboard import token_auth

    return token_auth._unix_request_socket(request)


def test_a_running_unix_peer_is_named_by_its_pidfd(monkeypatch, unix_peer, pidfds):
    opened, closed = pidfds
    if auth.platform_compat.unix_socket_peer_pidfd(_socket_of(unix_peer)) in (None, -1):
        pytest.skip("this kernel has no SO_PEERPIDFD (Linux 6.5)")
    os.close(opened.pop())
    unix_peer.protocol.unix_peer = None  # Not read where there is a pidfd.
    assert _answers(unix_peer) == (True, True)
    # Exited, whatever process has the number now; a check that raises closes it too.
    for running in (lambda *_a: False, Mock(side_effect=OSError)):
        monkeypatch.setattr(auth.platform_compat, "pidfd_is_running", running)
        assert not auth.local_owner_bootstrap_allowed(unix_peer)
    assert opened and closed == opened


@pytest.mark.parametrize("zombie", [False, True])
@pytest.mark.parametrize("noted", ["same", "earlier-process", "other-pid", "nothing"])
def test_without_a_pidfd_a_unix_peer_is_the_one_noted_at_accept(
    monkeypatch, unix_peer, noted, zombie
):
    monkeypatch.setattr(auth.platform_compat, "unix_socket_peer_pidfd", lambda _sock: -1)
    monkeypatch.setattr(auth.platform_compat, "pid_is_zombie", lambda _pid: zombie)
    pid, start_id = unix_peer.protocol.unix_peer
    unix_peer.protocol.unix_peer = {
        "same": (pid, start_id),
        "earlier-process": (pid, "earlier"),
        "other-pid": (UNALLOCATABLE_PID, start_id),
        "nothing": None,
    }[noted]
    named = noted == "same" and not zombie
    assert _answers(unix_peer) == (named, named)


def test_a_peer_that_cannot_be_read_is_not_named(monkeypatch, unix_peer):
    """Linux with ``SO_PEERPIDFD``: no pidfd means the process that connected has ended."""
    monkeypatch.setattr(auth.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(auth.platform_compat, "unix_socket_peer_pidfd", lambda _sock: None)
    assert _answers(unix_peer) == (False, False)


@pytest.mark.parametrize("app", [None, "probe-app"])
def test_a_pid_reused_during_the_owner_check_is_refused(monkeypatch, app):
    start_ids = {123: "first"}

    def lookup(pid):
        start_ids[pid] = "second"
        return app

    monkeypatch.setattr(auth, "_request_peer_pid", lambda _request: 123)
    monkeypatch.setattr(auth.platform_compat, "get_process_start_id", start_ids.get)
    monkeypatch.setattr(auth, "_gateway_spawned_app_backend", lookup)
    monkeypatch.setattr(auth, "_verified_host_process", lambda _pid: True)
    assert not auth.local_owner_bootstrap_allowed(SimpleNamespace())


def test_owner_bootstrap_probe_exception_cannot_grant_permission(monkeypatch):
    monkeypatch.setattr(auth, "_request_peer_pid", Mock(side_effect=OSError("probe unavailable")))
    provenance = Mock(return_value=True)
    monkeypatch.setattr(auth, "_verified_host_process", provenance)
    assert not auth.local_owner_bootstrap_allowed(SimpleNamespace())
    provenance.assert_not_called()


@pytest.mark.parametrize("authenticated,key", [(False, "dashboard:alice"), (True, 42), (True, "")])
def test_request_identity_does_not_read_a_missing_or_untrusted_session(
    monkeypatch, authenticated, key
):
    req = SimpleNamespace(
        get=lambda name: authenticated if name == "internal_auth" else False,
        headers={"X-Session-Key": key},
    )
    read = Mock(side_effect=AssertionError("unexpected canonical read"))
    monkeypatch.setattr(auth, "read_session_execution", read)
    assert auth.memory_request_identity(req) == (None, False)
    read.assert_not_called()


@pytest.mark.parametrize("failure", [OSError("unreadable"), ValueError("malformed")])
def test_authenticated_session_identity_refuses_unreadable_canonical_record(monkeypatch, failure):
    req = SimpleNamespace(
        get=lambda name: True if name == "internal_auth" else True,
        headers={"X-Session-Key": "dashboard:alice", "X-Session-Token": "token"},
    )
    monkeypatch.setattr(auth, "verify_session_token", lambda _token: "dashboard:alice")
    read = Mock(side_effect=failure)
    monkeypatch.setattr(auth, "read_session_execution", read)
    assert auth.memory_request_identity(req) == (None, False)
    read.assert_called_once_with("dashboard:alice")


def test_tcp_request_requires_signed_session_token(monkeypatch):
    req = SimpleNamespace(
        get=lambda name: True if name == "internal_auth" else False,
        headers={"X-Session-Key": "dashboard:alice", "X-Session-Token": "forged"},
    )
    monkeypatch.setattr(auth, "verify_session_token", lambda _token: "dashboard:bob")
    read = Mock()
    monkeypatch.setattr(auth, "read_session_execution", read)
    assert auth.memory_request_identity(req) == (None, False)
    read.assert_not_called()


def test_verified_unix_peer_can_authenticate_without_token(monkeypatch):
    req = SimpleNamespace(
        get=lambda name: {"internal_auth": True, "peer_verified": True}.get(name, False),
        headers={"X-Session-Key": "dashboard:alice"},
    )
    monkeypatch.setattr(auth, "read_session_execution", Mock(return_value=object()))
    assert auth.memory_request_identity(req) == ("dashboard:alice", True)


@pytest.mark.parametrize(
    ("platform", "basis"),
    [
        ("linux", "linux-namespace-match"),
        ("darwin", "darwin-unsandboxed"),
        ("win32", "win32-outside-agents"),
    ],
)
def test_owner_bootstrap_provenance_names_the_host_leg_that_admitted(monkeypatch, platform, basis):
    """The mint's success row can tell a verified host leg from the Windows one."""
    monkeypatch.setattr(auth, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(auth, "_request_peer_pid", lambda req: 123)
    monkeypatch.setattr(auth.platform_compat, "get_process_start_id", lambda pid: "start-id")
    monkeypatch.setattr(auth, "_verified_host_process", lambda pid: True)
    monkeypatch.setattr(auth, "_gateway_spawned_app_backend", lambda pid: None)
    provenance = auth.local_owner_bootstrap_provenance(SimpleNamespace())
    assert provenance == auth.LocalOwnerProvenance(app=None, basis=basis)

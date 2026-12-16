"""Regression: `pod_up` must mint the pod token in the gateway, not in the
sandboxed `pod up` child.

The bug: from a crew-member session, `pod_up` failed with HTTP 403
``member_owner_token_refused`` even though the pod came up healthy. The pod
route ``/api/token/local`` gates on ``local_owner_bootstrap_allowed``, which on
Linux requires the CALLER to share the gateway's user + mount namespaces (or be
a gateway-spawned app backend). The token was minted by the ``kirocrew pod up``
child, and that child is spawned through the sandbox (``sandboxed_spawn_argv``),
so on Linux it runs in its OWN user namespace -- a namespace the pod gateway (a
host-namespace ``systemd --user`` unit) cannot certify as the local owner.

The fix moved the mint out of the `pod up` child: the child is booted with
``--no-token`` so it never dials the pod's token route at all. A pod start now mints
in no process, and the owner's sign-in is the pods seam's (``ctx.pods.mint_token``),
minted in the gateway, which shares the pod gateway's host namespace and IS accepted,
for the owner's own dashboard request.

No process here detaches, enters a namespace, starts a gateway or mints a real
token: every process tree and kernel response is synthetic.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from kiro_crew import member_memory_auth as auth
from kiro_crew import platform_compat as pc


# Step 1 -- the differentiator, at the gate that actually refused.
@pytest.fixture
def linux_owner_gate(monkeypatch):
    """Drive ``local_owner_bootstrap_allowed`` on a synthetic Linux host.

    The pod gateway is pid 100 in the host namespace. Callers are judged by
    whether their kernel namespaces match it.
    """
    namespaces = {100: "host", 200: "host", 300: "member-sandbox"}
    monkeypatch.setattr(auth, "os", SimpleNamespace(**{**vars(os), "getpid": lambda: 100}))
    monkeypatch.setattr(auth, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: f"start-{pid}")
    monkeypatch.setattr(
        pc, "process_namespaces_match", lambda pid, other: namespaces[pid] == namespaces[other]
    )
    # No app backend is registered on the pod gateway, so _gateway_spawned_app_backend
    # names no app for any pid -- the pod gateway spawned no app backend.
    monkeypatch.setattr(auth, "_gateway_spawned_app_backend", lambda pid: None)

    def _request_for(pid):
        monkeypatch.setattr(auth, "_request_peer_pid", lambda request: pid)
        return SimpleNamespace(get={"internal_auth": True}.get, headers={})

    return SimpleNamespace(namespaces=namespaces, request_for=_request_for)


def test_the_gateway_process_is_certified_as_the_local_owner(linux_owner_gate):
    """The gateway (host namespace, pid 200) IS the local owner.

    This is the process that mints after the fix, and the pod accepts it.
    """
    assert auth.local_owner_bootstrap_allowed(linux_owner_gate.request_for(200)) is True


def test_a_sandboxed_member_child_is_refused_as_the_local_owner(linux_owner_gate):
    """A `pod up` child in the member sandbox's own namespace (pid 300) is refused.

    This IS the bug: minting from that process yields member_owner_token_refused.
    The fix stops minting there, it does NOT widen this gate -- the gate's answer
    for a foreign-namespace process is unchanged.
    """
    assert auth.local_owner_bootstrap_allowed(linux_owner_gate.request_for(300)) is False


# The `pod up --no-token` CLI switch the gateway relies on.
class _CfgStub:
    """A PodConfig stand-in exposing only the attributes `_up` reads directly."""

    live_port = 0


@pytest.mark.parametrize("json_output", [True, False])
def test_pod_up_no_token_skips_the_mint_and_emits_empty_token(monkeypatch, capsys, json_output):
    """`pod up --no-token --json` boots the pod but never mints a token.

    The child that would otherwise dial the pod's token route is exactly the
    sandboxed process the pod refuses; --no-token stops it dialling at all. The
    handle's token is empty (the gateway supplies its own).
    """
    import argparse
    import json as _json
    from pathlib import Path

    from kiro_crew.pod import cli as pod_cli
    from kiro_crew.pod import runtime as rt

    class _Mutex:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(pod_cli, "_require_up_user_bus", lambda name: None)
    monkeypatch.setattr(pod_cli, "_resolve_or_die", lambda c, n: Path("/co"))
    monkeypatch.setattr(pod_cli.prov, "has_venv", lambda c: True)
    monkeypatch.setattr(pod_cli.prov, "has_dist", lambda c: True)
    monkeypatch.setattr(rt, "derive_port", lambda c, n: 7100)
    monkeypatch.setattr(rt, "is_scenario_ref", lambda s: False)
    monkeypatch.setattr(rt, "pod_name_mutex", lambda c, n: _Mutex())
    monkeypatch.setattr(rt, "pod_plane_mutex", lambda c: _Mutex())
    monkeypatch.setattr(rt, "pin_checkout", lambda *a, **k: None)
    # An already-active pod is a restart: keeps the derived port and skips
    # allocation, so the boot path needs no port-probe stubbing.
    monkeypatch.setattr(rt, "is_active", lambda c, n: True)
    # On a Windows host that restart is adopted only under a live supervisor.
    monkeypatch.setattr(rt.win_backend, "unsupervised_reason", lambda c, n: None)
    monkeypatch.setattr(pod_cli, "_home_holds_state", lambda c, n: True)
    monkeypatch.setattr(rt, "write_env_file", lambda *a, **k: None)
    monkeypatch.setattr(rt, "read_env_file", lambda *a, **k: {})
    monkeypatch.setattr(rt, "embeddings_disabled", lambda env: False)
    monkeypatch.setattr(pod_cli, "_wait_healthy", lambda *a, **k: 200)
    monkeypatch.setattr(pod_cli, "_audit", lambda *a, **k: None)

    def _no_mint(*_a, **_k):
        pytest.fail("--no-token must not mint a pod token")

    monkeypatch.setattr(rt, "mint_token", _no_mint)

    args = argparse.Namespace(
        name="demo",
        json=json_output,
        no_token=True,
        ttl="2h",
        seed="",
        provision=False,
        approval=None,
        crons=False,
        no_embeddings=False,
        wait_secs=None,
    )
    pod_cli._up(_CfgStub(), args)

    captured = capsys.readouterr()
    assert captured.err == ""
    if json_output:
        handle = _json.loads(captured.out)
        assert handle["status"] == "up"
        assert handle["token"] == ""
    else:
        assert "token    : (skipped by request: --no-token)" in captured.out
        assert "ownership" not in captured.out
        assert "open     :" not in captured.out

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

import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from dev_fleet_host_fixtures import gateway_ctx_fixture  # noqa: F401 - fixture
from dev_fleet_pod_trust_helpers import _pod_trust_open  # noqa: F401 - fixture

from kiro_crew import member_memory_auth as auth
from kiro_crew import platform_compat as pc
from kiro_crew.apps.builtins.dev_fleet import worktree_ops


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


# Step 2 -- the fix as it stands: no pod start mints, in any process. The child boots
# --no-token, the handle carries no credential, and the owner's sign-in is
# ``ctx.pods.mint_token``'s (``_pod_token``), minted in the gateway for the owner's own
# dashboard request.
@pytest.fixture
def pod_up_stubs(monkeypatch):
    from kiro_crew.apps import pods_sdk
    from kiro_crew.pod import runtime as rt

    def _no_mint(*_a, **_k):
        pytest.fail("a pod start must never mint a pod token")

    monkeypatch.setattr(rt, "mint_token", _no_mint)
    monkeypatch.setattr(pods_sdk.AppPodsSDK, "mint_token", _no_mint)
    monkeypatch.setattr(worktree_ops, "_pod_checkout_guard", AsyncMock(return_value=None))
    monkeypatch.setattr(worktree_ops.runtime, "_warm_build_path", AsyncMock(return_value=None))
    monkeypatch.setattr(worktree_ops.runtime, "_find_cli", lambda: ["kirocrew"])
    monkeypatch.setattr(worktree_ops.runtime, "_POD_AVAILABLE", False)
    monkeypatch.setattr(worktree_ops, "_pod_env", lambda: {})
    monkeypatch.setattr(worktree_ops.repository, "_repo", lambda: "/repo")
    monkeypatch.setattr(
        worktree_ops.repository,
        "_find_worktree",
        AsyncMock(return_value=({"path": "/repo/kc-wt-x"}, None)),
    )
    return os.path.realpath("/repo/kc-wt-x")


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", [True, False], ids=["gateway", "backend"])
async def test_pod_up_boots_no_token_and_hands_on_none(
    monkeypatch, pod_up_stubs, gateway_ctx, bound
):
    """The member-session path the bug broke: the start mints in no process.

    The child is booted --no-token, so it never dials the pod's token route, and a
    token an older CLI still printed is handed to nobody. In the gateway (an agent's
    start) and in the backend (the page's), the pod runtime's mint and the pods seam's
    are never reached."""
    from kiro_crew.apps.builtins.dev_fleet import _host

    if not bound:
        monkeypatch.setattr(_host, "_ctx", None)
    checkout = pod_up_stubs
    booted = {"name": "kc-wt-x", "status": "up", "port": 7100, "checkout": checkout}
    run_cmd = AsyncMock(return_value=(0, json.dumps({**booted, "token": "tok-cli"}), ""))
    monkeypatch.setattr(worktree_ops.runtime, "_run_cmd", run_cmd)

    result = await worktree_ops._pod_up_locked("kc-wt-x")

    assert result == {**booted, "ok": True}
    assert run_cmd.await_args.args[0][-3:] == ["--checkout", checkout, "--no-token"]


@pytest.mark.asyncio
async def test_pod_token_in_the_backend_refuses_without_minting(monkeypatch, pod_up_stubs):
    """The backend binds no context, so it has no ``ctx.pods`` to mint through: a
    sign-in asked of it is refused by name, before any guard or mint runs."""
    from kiro_crew.apps.builtins.dev_fleet import _host, pods_seam

    monkeypatch.setattr(_host, "_ctx", None)
    guard = AsyncMock(return_value=None)
    monkeypatch.setattr(worktree_ops, "_pod_checkout_guard", guard)

    result = await worktree_ops._pod_token("kc-wt-x", {"app": ""})

    assert result == {
        "ok": False,
        "refused": pods_seam.UNAVAILABLE,
        "error": pods_seam.SIGN_IN_UNAVAILABLE,
    }
    guard.assert_not_awaited()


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

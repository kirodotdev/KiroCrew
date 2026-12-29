"""A backend gatewayd spawns does not inherit one chat's identity from the daemon's env.

gatewayd's environment is the gateway's, and a gateway started from an agent shell
carries that chat's ``KIROCREW_SESSION_KEY``, ``KIROCREW_CHANNEL_ID`` and stub token.
A pooled backend serves every chat routed to it, so any of those values in its
environment names a chat that is not the caller. ``env_target_resolver`` drops them
for every backend, a Kiro Crew control plane and a third-party server alike, and
keeps the gateway-wide variables a backend does read.
"""

from __future__ import annotations

import pytest
from mcp_launch_approval_helpers import (
    _APPROVED_CMD,
    _approval_module,
    _approvals_for,
    _pool_key,
    _target_spec,
)

from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway.daemon import launch as daemon_launch

#: Opts this module out of the conftest fixture that approves every gatewayd launch:
#: each test approves the one launch it resolves, as the operator's store would.
ENFORCE_LAUNCH_APPROVAL = True

#: What a chat's process tree carries, as a gateway started from it would inherit.
CHAT_ENV = {
    "KIROCREW_SESSION_KEY": "slack:1765000000.000999",
    "KIROCREW_CHANNEL_ID": "C0OTHERCHAT",
    "KIROCREW_HOST_PID": "4242",
    "KIROCREW_SESSION_LABEL": "other chat",
    "KIROCREW_STUB_SESSION_TOKEN": "b" * 64,
}


@pytest.fixture
def chat_shell_env(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "workspace"))
    (tmp_path / "workspace" / "_default").mkdir(parents=True)
    # An unowned daemon: control-plane binding keeps the environment's port.
    monkeypatch.setattr(gw, "_OWNER_PID", 0)
    for name, value in CHAT_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("KIROCREW_BOUND_PORT", "47211")
    return tmp_path


@pytest.mark.parametrize("server", ["srv", "kirocrew-cron", "kirocrew-core"])
def test_the_backend_env_names_no_chat(chat_shell_env, monkeypatch, server):
    target_var = "KIROCREW_MCP_TARGET_" + server.upper().replace("-", "_")
    monkeypatch.setenv(target_var, _target_spec(_APPROVED_CMD))
    mod = _approval_module()
    mod._write(
        mod.approvals_path(), mod._document(_approvals_for(mod, server, _APPROVED_CMD, []), {})
    )

    target = gw.env_target_resolver(_pool_key(server))

    assert target is not None
    env = target[2]
    assert sorted(set(CHAT_ENV) & set(env)) == []
    # Gateway-wide settings a backend reads still arrive.
    assert env["KIROCREW_HOME"] == str(chat_shell_env / "home")
    assert env["KIROCREW_BOUND_PORT"] == "47211"
    assert env.get("PATH")


def test_the_dropped_names_are_the_ones_their_producers_use():
    from kiro_crew.acp.session_label import SESSION_LABEL_ENV
    from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV

    assert set(daemon_launch.CHAT_IDENTITY_ENV) == set(CHAT_ENV)
    assert {SESSION_LABEL_ENV, STUB_SESSION_TOKEN_ENV} <= set(daemon_launch.CHAT_IDENTITY_ENV)

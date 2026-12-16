# SPDX-License-Identifier: Apache-2.0
"""A tool switched off on a server pi is handed is hidden there, not left reachable.

pi mounts only what its sealed handoff file names (``harness.pi.pi_mcp_handoff_payload``).
An ordinary pi chat receives a user's servers as pooled broker stubs, so a
``disabledTools`` list in the agent spec or ``~/.kiro/settings/mcp.json`` reached pi
nowhere and every tool of that server was declared to the model (#51901). The handoff
now gives each switched-off tool ``hidden`` exposure in the server's ``toolExposure``,
which pi registers but neither declares nor lets a call reach.
"""

from __future__ import annotations

import base64
import json

import test_member_mount_deepseek as deepseek_mount
from acp_pi_backend_helpers import _PiLaunchRig

import kiro_crew.validation  # noqa: F401 - break the legacy import cycle first
from kiro_crew.acp.harness.pi import pi_mcp_handoff_payload
from kiro_crew.acp.types import ACP_BACKEND_PI

agents_dir = deepseek_mount.agents_dir

NONCE, KEY = "a" * 32, bytes(range(32))
FACTS = {"name": "facts", "type": "stdio", "command": "facts-stub", "args": [], "env": []}
OTHER = {**FACTS, "name": "other", "command": "other-stub"}


def _servers(payload: bytes, key: bytes = KEY, nonce: str = NONCE) -> dict:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    body = json.loads(payload)
    plain = AESGCM(key).decrypt(
        base64.b64decode(body["iv"]), base64.b64decode(body["sealed"]), nonce.encode()
    )
    return json.loads(plain)["servers"]


def test_a_switched_off_tool_is_hidden_on_the_server_pi_is_handed() -> None:
    switched_off = frozenset({("facts", "get_fact"), ("facts", "list_*")})
    payload, names = pi_mcp_handoff_payload([FACTS, OTHER], NONCE, KEY, switched_off=switched_off)
    assert names == ("facts", "other")
    servers = _servers(payload)
    assert servers["facts"]["exposure"] == "direct"
    assert servers["facts"]["toolExposure"] == {"get_fact": "hidden", "list_*": "hidden"}
    assert "toolExposure" not in servers["other"]


def test_a_brace_group_in_a_glob_hides_each_branch() -> None:
    # kiro-cli globs only an entry with a wildcard; one without is an exact name.
    switched_off = frozenset({("facts", "{get,put}_*"), ("facts", "{odd}")})
    payload, _names = pi_mcp_handoff_payload([FACTS], NONCE, KEY, switched_off=switched_off)
    assert _servers(payload)["facts"]["toolExposure"] == {
        "get_*": "hidden",
        "put_*": "hidden",
        "{odd}": "hidden",
    }


def test_a_pattern_pi_cannot_match_withholds_the_server_whole() -> None:
    held: dict[str, str] = {}
    payload, names = pi_mcp_handoff_payload(
        [FACTS, OTHER],
        NONCE,
        KEY,
        withheld_out=held,
        switched_off=frozenset({("facts", "get_fac?")}),
    )
    assert names == ("other",)
    assert held == {"facts": "tool_limit"}
    assert "facts" not in _servers(payload)


def test_an_ordinary_pi_session_reads_the_global_switch_offs(agents_dir, tmp_path) -> None:
    """The issue's case: ``disabledTools`` on a server in ``~/.kiro/settings/mcp.json``."""
    (tmp_path / "settings-mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "facts": {
                        "command": "/opt/facts",
                        "disabledTools": ["get_fact", "list_fact_topics"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    client = deepseek_mount._client(tmp_path, "dashboard_abc123", backend=ACP_BACKEND_PI)
    client._resolve_session_mcp_servers()
    assert {("facts", "get_fact"), ("facts", "list_fact_topics")} <= client._pi_switched_off_tools


def test_the_pi_launch_hands_the_pooled_stub_over_with_its_tools_hidden(
    monkeypatch, tmp_path
) -> None:
    rig = _PiLaunchRig(monkeypatch, tmp_path)
    client = rig.client

    def _resolve():
        client._pi_switched_off_tools = frozenset({("facts", "get_fact")})
        return []

    monkeypatch.setattr(client, "_resolve_session_mcp_servers", _resolve)
    monkeypatch.setattr(client, "_pooled_mcp_servers", lambda: [dict(FACTS)])
    try:
        rig.run()
        _path, payload = client._pi_mcp_handoff
        servers = _servers(payload, rig.adapter._mcp_key, rig.adapter._nonce)
        assert servers["facts"]["toolExposure"] == {"get_fact": "hidden"}
    finally:
        client._reset_state()

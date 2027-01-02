"""With the runtime fabric on, the channel facade a session mounted is still recognised.

Each session's own stdio server starts there through the lazy launcher
(``acp.kas_mcp_lazy_launch``), around Kiro Crew's KAS launcher. The reply grant
(``channel_host.reply_grant``) reads the facade through both, and through nothing else.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.acp import kas_env_launch, kas_mcp_lazy_launch, kas_mcp_session_scope
from kiro_crew.channel_host import bot_grant, reply_grant
from kiro_crew.config.paths import data_home

MOUNTED = {"slack": ("slack-momo", "momo")}


def _sent(*, shim: bool) -> dict[str, Any]:
    """The array element a KAS session is sent for the facade, with the fabric on."""
    entry = bot_grant.facade_entry("slack-momo", "momo", str(data_home()))
    if shim:
        entry = kas_env_launch.launch_through_shim(
            dict(entry), session_key="shared", agent_id="mate", server="slack", env={}
        )
    pairs = [{"name": k, "value": v} for k, v in entry["env"].items()]
    element = {"name": "slack", **entry, "env": pairs, "type": "stdio"}
    sent = kas_mcp_session_scope._scoped_element(element, "s-1")
    assert kas_mcp_lazy_launch.is_wrapped(sent)
    return sent


def _mounted(element: dict[str, Any]) -> dict[str, tuple[str, str]]:
    session = SimpleNamespace(_handle=SimpleNamespace(_mcp_wire_servers=[element]))
    return reply_grant.mounted_facades(session)


@pytest.mark.parametrize("shim", [True, False], ids=["through-both", "lazy-only"])
def test_the_facade_is_read_through_the_lazy_launcher(runtime_fabric_on, shim):
    assert _mounted(_sent(shim=shim)) == MOUNTED


@pytest.mark.parametrize(
    "changed",
    [
        lambda e: {**e, "command": "/usr/bin/env"},
        lambda e: {**e, "args": ["-c", "print()", *e["args"]]},
        lambda e: {**e, "args": [*e["args"], "--extra"]},
        lambda e: {**e, "args": e["args"][: e["args"].index("--") + 1]},
        lambda e: {**e, "args": [a for a in e["args"] if a != "--gen"]},
    ],
    ids=["another-program", "arguments-before", "arguments-after", "no-server", "no-generation"],
)
def test_a_command_that_is_not_the_launchers_own_proves_nothing(runtime_fabric_on, changed):
    assert _mounted(changed(_sent(shim=True))) == {}


def test_unwrapped_undoes_wrapped_and_leaves_any_other_entry():
    entry = {"command": "/bin/server", "args": ["--port", "0"], "env": {"A": "b"}}
    wrapped = kas_mcp_lazy_launch.wrapped(entry, kas_mcp_lazy_launch.MODE_SESSION)
    assert kas_mcp_lazy_launch.unwrapped(wrapped) == entry
    assert kas_mcp_lazy_launch.unwrapped(entry) is None
    assert kas_mcp_lazy_launch.unwrapped(None) is None

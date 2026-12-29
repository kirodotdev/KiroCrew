"""A script cron's MCP bridge drops a managed entry's own pins without a warning.

A managed server's spec entry carries the pins ``agent._managed_mcp_env`` writes: the
``KIROCREW_HOME`` override and, on a governed host, the cache-only markers. Any other
reserved key in that ``env`` is dropped and reported, even when it restates the
gateway's own value.
"""

from __future__ import annotations

import logging
from unittest.mock import MagicMock, patch

from cron_script_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cron_caller_is_named,
    _crons_dir_tracks_patched_home,
)

from kiro_crew import agent as agent_mod
from kiro_crew.platform import policy_distribution as pd


def _handshake_proc() -> MagicMock:
    proc = MagicMock()
    proc.stdout.readline.return_value = '{"jsonrpc":"2.0","id":1,"result":{}}\n'
    return proc


def test_the_bridge_drops_a_managed_entrys_own_pins_quietly(monkeypatch, tmp_path, caplog):
    from kiro_crew.cron_script import McpToolClient, _resolve_mcp_server

    _resolve_mcp_server.cache_clear()
    home = str(tmp_path / "crew-home")
    monkeypatch.setenv("KIROCREW_HOME", home)
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "ambient")
    monkeypatch.setattr(agent_mod, "_valid_override_home", lambda: home)
    monkeypatch.setattr(pd, "central_ceiling_installed", lambda: True)
    monkeypatch.setattr(pd, "effective_max_cache_age", lambda: 600)
    pins = agent_mod._managed_mcp_env()
    assert pd.POLICY_CACHE_ONLY_ENV in pins, "PRECONDITION: a governed host's markers"
    spec_env = {**pins, "KIROCREW_SESSION_KEY": "ambient"}
    with (
        patch(
            "kiro_crew.cron_script._resolve_mcp_server",
            return_value=(("kirocrew-cron",), spec_env),
        ),
        patch("kiro_crew.cron_script.wrap_argv", return_value=(["kirocrew-cron"], None)),
        patch("kiro_crew.cron_script.cgroup_scope_argv", side_effect=lambda argv: list(argv)),
        patch("kiro_crew.cron_script.popen_limited", return_value=_handshake_proc()) as popen,
        caplog.at_level(logging.WARNING, logger="kiro_crew.env"),
    ):
        McpToolClient("kirocrew-cron").close()

    passed_env = popen.call_args.kwargs["env"]
    assert passed_env["KIROCREW_HOME"] == home
    drops = [r.getMessage() for r in caplog.records if "is reserved" in r.getMessage()]
    assert len(drops) == 1 and "'KIROCREW_SESSION_KEY'" in drops[0]

"""One rewrite pass reports a server whose declared env a shared backend would withhold once.

The fact the warning reports (this server's declared env would be withheld, so it is
left unwrapped, and which knob pools it) is the same for every agent spec that
declares the server in one pass. Logging it per agent wrote one line per agent on
every agent-spec rebuild. The decision itself, which servers stay unwrapped with
which env, must not change.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.mcp_gateway import rewriter
from kiro_crew.mcp_gateway.rewriter import _WRAPPER_MARKER, rewrite_agents

_LOGGER = "kiro_crew.mcp_gateway.rewriter"
_CMD = sys.executable


@pytest.fixture(autouse=True)
def _pinned_pool_inputs(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    # Read no real config: forwarding is off unless a test turns it on, and the
    # identity set is empty.
    _floor_monkeypatch.setattr(rewriter, "forward_declared_env_enabled", lambda: False)
    _floor_monkeypatch.setattr(rewriter, "pool_identity_env_keys", lambda: frozenset())


def _tree(
    root: Path,
    agents: dict[str, dict[str, Any]],
    settings: dict[str, Any] | None = None,
) -> None:
    src = root / "agents"
    src.mkdir(parents=True, exist_ok=True)
    (root / "settings").mkdir(exist_ok=True)
    (root / "settings" / "mcp.json").write_text(json.dumps({"mcpServers": settings or {}}))
    for name, servers in agents.items():
        (src / f"{name}.json").write_text(
            json.dumps({"name": name, "mcpServers": servers, "tools": ["*"]})
        )


def _pass(root: Path, stub_servers: frozenset[str]) -> None:
    rewrite_agents(
        source_dir=root / "agents",
        overlay_dir=root / "mcp-gateway" / "agents",
        socket_path=root / "gw.sock",
        work_dir=root / "wd",
        sandbox_mode="auto",
        approval_mode="interactive",
        stub_servers=stub_servers,
        pooling_enabled=True,
    )


def _overlay(root: Path, agent: str) -> dict[str, Any]:
    return json.loads((root / "mcp-gateway" / "agents" / f"{agent}.json").read_text())


def _withheld_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == _LOGGER and "would be withheld from a shared backend" in r.getMessage()
    ]


def _server(env: dict[str, str] | None = None, arg: str = "a") -> dict[str, Any]:
    entry: dict[str, Any] = {"command": _CMD, "args": [arg]}
    if env is not None:
        entry["env"] = env
    return entry


def test_many_agents_declaring_one_server_log_one_line(tmp_path, caplog) -> None:
    agents = {f"agent-{i}": {"srv": _server({"K": "v"}, f"a{i}")} for i in range(5)}
    _tree(tmp_path, agents)

    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        _pass(tmp_path, frozenset({"srv"}))

    lines = _withheld_lines(caplog)
    assert len(lines) == 1, lines
    assert "'srv'" in lines[0] and "mcp_gateway.forward_declared_env is off" in lines[0]
    # The decision is unchanged: every agent's own entry stays unwrapped, env kept.
    for i in range(5):
        entry = _overlay(tmp_path, f"agent-{i}")["mcpServers"]["srv"]
        assert _WRAPPER_MARKER not in entry
        assert entry["env"] == {"K": "v"}
        assert entry["args"] == [f"a{i}"]


def test_a_later_pass_logs_it_again(tmp_path, caplog) -> None:
    _tree(tmp_path, {f"agent-{i}": {"srv": _server({"K": "v"})} for i in range(3)})
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        _pass(tmp_path, frozenset({"srv"}))
        # A changed source forces the next call into a full pass, not the cache. Two
        # seconds: a volume with coarse stamps stores a smaller step as the stamp it had.
        path = tmp_path / "agents" / "agent-0.json"
        st = path.stat()
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
        _pass(tmp_path, frozenset({"srv"}))

    assert len(_withheld_lines(caplog)) == 2, _withheld_lines(caplog)


def test_each_server_is_logged_once_in_one_pass(tmp_path, caplog) -> None:
    agents = {
        f"agent-{i}": {"one": _server({"K": "v"}), "two": _server({"L": "w"}, "b")}
        for i in range(3)
    }
    _tree(tmp_path, agents)
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        _pass(tmp_path, frozenset({"one", "two"}))

    lines = _withheld_lines(caplog)
    assert len(lines) == 2, lines
    assert sum("'one'" in m for m in lines) == 1 and sum("'two'" in m for m in lines) == 1


def test_a_settings_server_also_declared_by_agents_is_logged_once(tmp_path, caplog) -> None:
    _tree(
        tmp_path,
        {f"agent-{i}": {"srv": _server({"K": "v"})} for i in range(3)},
        settings={"srv": _server({"K": "v"}, "g")},
    )
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        _pass(tmp_path, frozenset({"srv"}))

    lines = _withheld_lines(caplog)
    assert len(lines) == 1, lines
    assert "'srv'" in lines[0] and "forward_declared_env" in lines[0]
    for i in range(3):
        entry = _overlay(tmp_path, f"agent-{i}")["mcpServers"]["srv"]
        assert _WRAPPER_MARKER not in entry and entry["env"] == {"K": "v"}


def test_two_servers_sharing_an_alias_are_each_logged(tmp_path, caplog) -> None:
    # ``foo/bar`` and ``foo-bar`` are two servers with one alias; each is reported.
    _tree(
        tmp_path,
        {"agent-0": {}},
        settings={"foo/bar": _server({"K": "v"}, "x"), "foo-bar": _server({"L": "w"}, "y")},
    )
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        _pass(tmp_path, frozenset({"foo/bar", "foo-bar"}))

    lines = _withheld_lines(caplog)
    assert len(lines) == 2, lines
    assert sum("'foo/bar'" in m for m in lines) == 1 and sum("'foo-bar'" in m for m in lines) == 1


def test_credential_keys_with_forwarding_on_are_logged_once(
    tmp_path, caplog, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rewriter, "forward_declared_env_enabled", lambda: True)
    _tree(tmp_path, {f"agent-{i}": {"srv": _server({"OAUTH_TOKEN": "x"})} for i in range(3)})
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        _pass(tmp_path, frozenset({"srv"}))

    lines = _withheld_lines(caplog)
    assert len(lines) == 1, lines
    assert "rotating-secret/credential keys are never forwarded" in lines[0]
    for i in range(3):
        assert _WRAPPER_MARKER not in _overlay(tmp_path, f"agent-{i}")["mcpServers"]["srv"]


def test_a_server_with_no_env_is_not_logged_and_stays_wrapped(tmp_path, caplog) -> None:
    _tree(tmp_path, {f"agent-{i}": {"srv": _server()} for i in range(3)})
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        _pass(tmp_path, frozenset({"srv"}))

    assert _withheld_lines(caplog) == []
    for i in range(3):
        assert _overlay(tmp_path, f"agent-{i}")["mcpServers"]["srv"].get(_WRAPPER_MARKER) is True

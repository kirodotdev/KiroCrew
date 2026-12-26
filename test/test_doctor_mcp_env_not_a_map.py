"""``kirocrew doctor``'s MCP Tools section with an ``env`` that is not an object.

A hand-edited ``mcpServers`` entry can carry ``env`` as a list (``["KEY=VALUE"]``,
the docker-compose spelling), a string or a number. Doctor finishes every section,
the summary and the verdict for each of them. A list of pairs is read as its keys
and values; any other shape is handed to the real ``probe_server``, which answers
it with its own row
(``mcp_discovery_probe._ENV_NOT_A_MAP_ERROR``) before any spawn. Doctor's output
names env keys or the shape, never an env value.
"""

from __future__ import annotations

import io
import json
import sys
from unittest.mock import patch

import pytest
from cli_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _doctor_reads_the_warm_probe_cache,
    _write_agent_config,
)

from kiro_crew.mcp_cleanup import ALWAYS_ON_BIN_MCP_SERVERS

_BAD = "kirocrew-core"
# Every spec gate open, so the probed set is the same on every platform.
_NO_GATE: frozenset[str] = frozenset()
_SECRET = "s3cr3t-value-never-printed"


def _spec(path, env_value, **entry) -> None:
    refs = [f"@{n}" for n in ALWAYS_ON_BIN_MCP_SERVERS]
    servers = {
        n: {"command": sys.executable, "args": ["-c", "pass"]} for n in ALWAYS_ON_BIN_MCP_SERVERS
    }
    servers[_BAD].update(env=env_value, **entry)
    _write_agent_config(path, tools=refs, allowed=refs, servers=servers)


def _probe(seen: dict, *, real: bool = False):
    from kiro_crew.mcp_discovery_probe import probe_server as real_probe

    async def fake(target):
        seen[target.name] = target.env
        refs = isinstance(target.env, dict) and any(
            str(v).startswith("secret://") for v in target.env.values()
        )
        odd = target.env and (refs or not isinstance(target.env, dict))
        if target.name == _BAD and (odd or real):
            return await real_probe(target)
        target.status, target.tools, target.error = "ok", ["t"], ""
        return target

    return patch("kiro_crew.cli_doctor.probe_server", side_effect=fake)


def _run(tmp_path, capsys, env_value) -> tuple[str, list[str], dict]:
    from kiro_crew.cli_doctor import _doctor_mcp_tools

    agent_path = tmp_path / "kirocrew.json"
    _spec(agent_path, env_value)
    issues: list[str] = []
    seen: dict = {}
    with _probe(seen):
        _doctor_mcp_tools(agent_path, issues, gated_off=_NO_GATE)
    return capsys.readouterr().out, issues, seen


@pytest.mark.parametrize(
    "env_value",
    [f"TOKEN={_SECRET}", 8080, ["AB"], [f"TOKEN={_SECRET}", "NO_EQUALS_SIGN"], [f"={_SECRET}"]],
    # ``["AB"]`` is a bare item, never the pair ``{"A": "B"}`` that ``dict()`` makes of it.
    ids=["string", "number", "two-char-list", "list-with-a-bare-item", "list-with-an-empty-key"],
)
def test_an_env_doctor_cannot_read_is_reported_not_raised(tmp_path, capsys, env_value):
    from kiro_crew.mcp_discovery_probe import _ENV_NOT_A_MAP_ERROR

    out, issues, seen = _run(tmp_path, capsys, env_value)

    assert f"@{_BAD}: ❌ {_ENV_NOT_A_MAP_ERROR}" in out
    assert f"@{_BAD} probe" in issues
    assert _SECRET not in out
    # Every other managed server is still probed and shown.
    assert set(seen) == set(ALWAYS_ON_BIN_MCP_SERVERS)
    assert out.count("✅ 1 tool") == len(ALWAYS_ON_BIN_MCP_SERVERS) - 1


@pytest.mark.parametrize(
    "env_value, probed_env",
    [
        ([f"TOKEN={_SECRET}", "MODE=a=b"], {"TOKEN": _SECRET, "MODE": "a=b"}),
        ([["TOKEN", _SECRET], ["MODE", "x"]], {"TOKEN": _SECRET, "MODE": "x"}),
    ],
    ids=["key-equals-value-strings", "two-item-pairs"],
)
def test_a_list_of_pairs_is_read_as_its_keys_and_values(tmp_path, capsys, env_value, probed_env):
    out, issues, seen = _run(tmp_path, capsys, env_value)

    assert seen[_BAD] == probed_env
    assert type(seen[_BAD]) is dict
    assert issues == []
    assert out.count("✅ 1 tool") == len(ALWAYS_ON_BIN_MCP_SERVERS)
    # The advisory names the keys and the shape, never a value.
    assert f"@{_BAD}: ⚠️  env is a list, read here as 'MODE', 'TOKEN'" in out
    assert _SECRET not in out


@pytest.mark.parametrize(
    "key, value, row",
    [
        ("NAME\ud800", _SECRET, "⚠️  env is a list, read here as 'NAME\\ud800';"),
        ("NAME\ud800", f"secret://{_SECRET}", "❌ not probed: env NAME\\ud800 holds"),
        ("\x1b[2J", _SECRET, "⚠️  env is a list, read here as '\\x1b[2J';"),
        ("\x1b[2J", f"secret://{_SECRET}", "❌ not probed: env \\x1b[2J holds"),
        ("A\nB", f"secret://{_SECRET}", "❌ not probed: env A\\nB holds"),
    ],
    ids=["surrogate-warn", "surrogate-row", "control-warn", "control-row", "newline-row"],
)
def test_a_key_is_printed_escaped(tmp_path, monkeypatch, key, value, row):
    from kiro_crew.cli_doctor import _doctor_mcp_tools

    agent_path = tmp_path / "kirocrew.json"
    _spec(agent_path, [f"{key}={value}"])
    buf = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(buf, encoding="utf-8", errors="strict"))
    monkeypatch.setattr("kiro_crew.mcp_discovery_probe._served_by_gateway", lambda name: False)
    seen: dict = {}
    with _probe(seen):
        _doctor_mcp_tools(agent_path, [], gated_off=_NO_GATE)
    sys.stdout.flush()
    out = buf.getvalue().decode("utf-8")

    assert seen[_BAD] == {key: value}
    assert f"@{_BAD}: {row}" in out
    assert len(seen) == len(ALWAYS_ON_BIN_MCP_SERVERS)
    assert "\x1b" not in out
    assert _SECRET not in out


def test_a_disabled_entry_with_a_list_env_starts_no_process(tmp_path, capsys):
    from kiro_crew.cli_doctor import _doctor_mcp_tools

    agent_path = tmp_path / "kirocrew.json"
    _spec(agent_path, [f"TOKEN={_SECRET}"], disabled=True)
    issues: list[str] = []
    started: list[str] = []

    async def start(server, *_args, **_kwargs):
        started.append(server.name)
        server.status, server.error = "error", "started"
        return server

    starts = patch("kiro_crew.mcp_discovery_probe._probe_on_private_loop", side_effect=start)
    with _probe({}, real=True), starts:
        _doctor_mcp_tools(agent_path, issues, gated_off=_NO_GATE)
    out = capsys.readouterr().out

    assert started == []
    assert f"@{_BAD}: ℹ️  disabled in its mcpServers entry, so it is not started" in out
    assert f"@{_BAD} probe" not in issues
    assert _SECRET not in out


@pytest.mark.parametrize(
    "env_value, probed_env",
    [({"A": _SECRET}, {"A": _SECRET}), (None, {}), ([], {}), ("", {}), ({}, {})],
    ids=["object", "null", "empty-list", "empty-string", "empty-object"],
)
def test_an_object_or_empty_env_probes_as_an_object(tmp_path, capsys, env_value, probed_env):
    """An object is probed as a copy, and an empty or null env probes with none."""
    out, issues, seen = _run(tmp_path, capsys, env_value)

    assert seen[_BAD] == probed_env
    assert type(seen[_BAD]) is dict
    assert issues == []
    assert out.count("✅ 1 tool") == len(ALWAYS_ON_BIN_MCP_SERVERS)
    assert "env is a list" not in out
    assert _SECRET not in out


def test_an_object_env_is_a_copy_not_the_spec_map(tmp_path):
    """The probe target never aliases the spec's own env map."""
    from kiro_crew.cli_doctor import _doctor_mcp_tools

    agent_path = tmp_path / "kirocrew.json"
    _spec(agent_path, {"A": "1"})

    async def mutating(target):
        target.env["MUTATED"] = "x"
        target.status, target.tools, target.error = "ok", [], ""
        return target

    with patch("kiro_crew.cli_doctor.probe_server", side_effect=mutating):
        _doctor_mcp_tools(agent_path, [], gated_off=_NO_GATE)
    assert json.loads(agent_path.read_text(encoding="utf-8"))["mcpServers"][_BAD]["env"] == {
        "A": "1"
    }


def test_a_gateway_routed_list_env_is_not_a_failed_probe(tmp_path, capsys, monkeypatch):
    """A list env with a secret:// value, served by the running gateway, is no failure."""
    monkeypatch.setattr("kiro_crew.mcp_discovery_probe._served_by_gateway", lambda name: True)
    out, issues, seen = _run(tmp_path, capsys, [f"TOKEN=secret://{_SECRET}"])

    assert seen[_BAD] == {"TOKEN": f"secret://{_SECRET}"}
    assert f"@{_BAD} probe" not in issues
    assert "unknown error" not in out
    assert f"@{_BAD}: ℹ️  served by the running gateway" in out
    # The list-format advisory still shows.
    assert "env is a list, read here as 'TOKEN';" in out
    assert _SECRET not in out

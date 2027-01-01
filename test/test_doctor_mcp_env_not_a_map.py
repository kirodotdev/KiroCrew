"""``kirocrew doctor``'s MCP Tools section with an ``env`` that is not an object.

A hand-edited ``mcpServers`` entry can carry ``env`` as a list (``["KEY=VALUE"]``,
the docker-compose spelling), a string or a number. Doctor finishes every section,
the summary and the verdict for each of them. A list of pairs whose keys are variable
names is read as its keys and values; any other shape is handed to the real ``probe_server``, which answers
it with its own row
(``mcp_discovery_probe._ENV_NOT_A_MAP_ERROR``) before any spawn. Doctor's output
gives a list's entry count or the shape, never a name read from a list or an env value.
"""

from __future__ import annotations

import io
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
    [
        f"TOKEN={_SECRET}",
        8080,
        ["AB"],
        [f"TOKEN={_SECRET}", "NO_EQUALS_SIGN"],
        [f"={_SECRET}"],
        [[f"TOKEN={_SECRET}", "MODE=x"]],
    ],
    # ``["AB"]`` is a bare item, never the pair ``{"A": "B"}`` that ``dict()`` makes of it.
    # A pair whose key holds ``=`` is two assignments, not a key: its value is never shown.
    ids=[
        "string",
        "number",
        "two-char-list",
        "list-with-a-bare-item",
        "list-with-an-empty-key",
        "nested-assignments",
    ],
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
    "value", [None, 5, True, ["x"], {"a": "b"}], ids=["null", "number", "bool", "list", "object"]
)
def test_a_pair_whose_value_is_not_a_string_never_logs_its_key(tmp_path, capsys, caplog, value):
    """A pair with a non-string value is not read: its key, which can be a pasted credential,
    reaches neither the output nor the log, and the probe's shape row reports the list."""
    from kiro_crew.cli_doctor import _doctor_mcp_tools
    from kiro_crew.mcp_discovery_probe import _ENV_NOT_A_MAP_ERROR

    agent_path = tmp_path / "kirocrew.json"
    # A command that does not exist: a map reaching the probe would pass its env
    # sanitizer, which logs a dropped key, and then stop before any spawn.
    _spec(agent_path, ["MODE=x", [_SECRET, value]], command=str(tmp_path / "no-such-server"))
    issues: list[str] = []
    caplog.set_level("DEBUG")
    with _probe({}, real=True):
        _doctor_mcp_tools(agent_path, issues, gated_off=_NO_GATE)
    out = capsys.readouterr().out

    assert f"@{_BAD}: ❌ {_ENV_NOT_A_MAP_ERROR}" in out
    assert f"@{_BAD} probe" in issues
    assert "env is a list, read here" not in out
    assert _SECRET not in out
    assert _SECRET not in caplog.text


@pytest.mark.parametrize(
    "env_value, probed_env",
    [
        ([f"TOKEN={_SECRET}", "MODE=a=b"], {"TOKEN": _SECRET, "MODE": "a=b"}),
        ([["TOKEN", _SECRET], ["MODE", "x"]], {"TOKEN": _SECRET, "MODE": "x"}),
        # A pair keeps any name dict() kept: a dotted one, a Windows one with parentheses.
        ([["spring.config.location", "x"], ["ProgramFiles(x86)", "y"]], None),
    ],
    ids=["key-equals-value-strings", "two-item-pairs", "pair-names-not-identifiers"],
)
def test_a_list_of_pairs_is_read_as_its_keys_and_values(tmp_path, capsys, env_value, probed_env):
    out, issues, seen = _run(tmp_path, capsys, env_value)

    assert seen[_BAD] == (probed_env or dict(env_value))
    assert type(seen[_BAD]) is dict
    assert issues == []
    assert out.count("✅ 1 tool") == len(ALWAYS_ON_BIN_MCP_SERVERS)
    # The advisory gives the shape and a count, never a name or a value.
    assert f"@{_BAD}: ⚠️  env is a list, read here as 2 entries;" in out
    assert not [k for k in seen[_BAD] if k in out]
    assert _SECRET not in out


def test_a_list_item_that_reads_as_a_name_is_never_printed(tmp_path, capsys):
    """A padded token splits at its padding into a valid name; doctor prints only a count."""
    token = "dGVzdHNlY3JldA=="
    out, issues, seen = _run(tmp_path, capsys, [token])

    assert seen[_BAD] == {"dGVzdHNlY3JldA": "="}
    assert f"@{_BAD}: ⚠️  env is a list, read here as 1 entry;" in out
    assert "dGVzdHNlY3JldA" not in out


_LIST_ROW = "❌ env must be an object"


@pytest.mark.parametrize(
    "env_value, row",
    [
        ({"NAME\ud800": f"secret://{_SECRET}"}, "❌ not probed: env NAME\\ud800 holds"),
        ({"\x1b[2J": f"secret://{_SECRET}"}, "❌ not probed: env \\x1b[2J holds"),
        ({"A\nB": f"secret://{_SECRET}"}, "❌ not probed: env A\\nB holds"),
        ([f"NAME\ud800={_SECRET}"], _LIST_ROW),
        ([f"\x1b[2J={_SECRET}"], _LIST_ROW),
        ([f"postgres://u:{_SECRET}@h/db?sslmode=require"], _LIST_ROW),
    ],
    ids=["surrogate-row", "control-row", "newline-row", "surrogate-list", "control-list", "uri"],
)
def test_a_key_is_printed_escaped(tmp_path, monkeypatch, env_value, row):
    """A key in a probe row is escaped; a list item whose key is no variable name is not read."""
    from kiro_crew.cli_doctor import _doctor_mcp_tools

    agent_path = tmp_path / "kirocrew.json"
    _spec(agent_path, env_value)
    buf = io.BytesIO()
    wrapper = io.TextIOWrapper(buf, encoding="utf-8", errors="strict")
    monkeypatch.setattr(sys, "stdout", wrapper)
    monkeypatch.setattr("kiro_crew.mcp_discovery_probe._served_by_gateway", lambda name: False)
    seen: dict = {}
    try:
        with _probe(seen):
            _doctor_mcp_tools(agent_path, [], gated_off=_NO_GATE)
        wrapper.flush()
        out = buf.getvalue().decode("utf-8")
    finally:
        wrapper.detach()

    assert seen[_BAD] == env_value
    assert f"@{_BAD}: {row}" in out
    assert "postgres" not in out
    assert len(seen) == len(ALWAYS_ON_BIN_MCP_SERVERS)
    assert "\x1b" not in out
    assert _SECRET not in out


@pytest.mark.parametrize(
    "flag, row, issue",
    [
        (True, "ℹ️  disabled in its mcpServers entry, so it is not started", None),
        (None, "❌ disabled is NoneType, not true or false, so it is not started", "disabled"),
        (1, "❌ disabled is int, not true or false, so it is not started", "disabled"),
        ("false", "❌ disabled is str(len 5), not true or false, so it is not started", "disabled"),
    ],
    ids=["true", "null", "one", "quoted-false"],
)
def test_a_disabled_entry_with_a_list_env_starts_no_process(tmp_path, capsys, flag, row, issue):
    from kiro_crew.cli_doctor import _doctor_mcp_tools

    agent_path = tmp_path / "kirocrew.json"
    _spec(agent_path, [f"TOKEN={_SECRET}"], disabled=flag)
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
    assert f"@{_BAD}: {row}" in out
    assert f"@{_BAD} probe" not in issues
    assert [i for i in issues if i.startswith(f"@{_BAD} ")] == (
        [f"@{_BAD} {issue}"] if issue else []
    )
    assert _SECRET not in out


@pytest.mark.parametrize(
    "env_value",
    [{"K3Y_NAME": f"secret://{_SECRET}"}, [f"K3Y_NAME=secret://{_SECRET}"]],
    ids=["object", "list"],
)
def test_an_entry_withheld_for_its_secret_reference_is_an_issue(tmp_path, capsys, env_value):
    """The rebuild's withheld mute is not the user's switch: its row names the routing fix,
    no key or reference, starts nothing, and counts as a probe issue."""
    from kiro_crew.cli_doctor import _doctor_mcp_tools
    from kiro_crew.mcp_provenance import WITHHELD_KEY

    agent_path = tmp_path / "kirocrew.json"
    _spec(agent_path, env_value, disabled=True, **{WITHHELD_KEY: True})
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
    assert (
        f"@{_BAD}: ❌ not started: its env holds a secret:// reference, which is resolved "
        "only when the MCP gateway starts the server; route it through the MCP gateway"
    ) in out
    assert "disabled in its mcpServers entry" not in out
    assert [i for i in issues if i.startswith(f"@{_BAD} ")] == [f"@{_BAD} probe"]
    assert "K3Y_NAME" not in out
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


def test_an_object_env_is_a_copy_not_the_spec_map():
    """The probe target never aliases the spec's own env map."""
    from kiro_crew.cli_doctor import _probe_env

    spec_env = {"A": "1"}
    probed = _probe_env(spec_env)

    assert probed == spec_env
    assert probed is not spec_env


@pytest.mark.parametrize("served", [True, False], ids=["gateway-serves-it", "gateway-does-not"])
@pytest.mark.parametrize(
    "env_value, key",
    [
        ([f"TOKEN=secret://{_SECRET}"], "TOKEN"),
        # A pair's key can be any text, a credential pasted in the wrong slot included.
        ([["k3yL1keAT0ken", f"secret://{_SECRET}"]], "k3yL1keAT0ken"),
    ],
    ids=["assignment", "pair"],
)
def test_a_list_env_with_a_secret_is_an_env_issue(
    tmp_path, capsys, monkeypatch, served, env_value, key
):
    """The gateway drops a list env, so its secret:// value never reaches the server."""
    monkeypatch.setattr("kiro_crew.mcp_discovery_probe._served_by_gateway", lambda name: served)
    out, issues, seen = _run(tmp_path, capsys, env_value)

    assert seen[_BAD] == {key: f"secret://{_SECRET}"}
    assert key not in out
    assert f"@{_BAD} env" in issues
    assert f"@{_BAD} probe" not in issues
    assert "served by the running gateway" not in out
    assert (
        f"@{_BAD}: ❌ env is a list, so the gateway drops it and its secret:// value "
        "never reaches the server; write it as an object"
    ) in out
    assert "env is a list, read here as 1 entry;" in out
    assert _SECRET not in out


def test_a_gateway_routed_object_env_is_not_a_failed_probe(tmp_path, capsys, monkeypatch):
    """An object env with a secret:// value, served by the running gateway, is no failure."""
    monkeypatch.setattr("kiro_crew.mcp_discovery_probe._served_by_gateway", lambda name: True)
    out, issues, seen = _run(tmp_path, capsys, {"TOKEN": f"secret://{_SECRET}"})

    assert seen[_BAD] == {"TOKEN": f"secret://{_SECRET}"}
    assert not [i for i in issues if i.startswith(f"@{_BAD} ")]
    assert f"@{_BAD}: ℹ️  served by the running gateway" in out
    assert "env is a list" not in out
    assert _SECRET not in out

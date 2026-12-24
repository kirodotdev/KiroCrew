"""Per-agent rewriter wrapping guards.

A disabled server must never be wrapped: ``_build_stub_entry`` returns a fixed shape
that drops ``disabled``, which would re-enable the muted server in the overlay.
"""

from __future__ import annotations

import errno
import json
import os
import sys
from pathlib import Path

import pytest

from kiro_crew.mcp_cleanup import mcp_entry_is_muted, mcp_entry_is_registry_governed
from kiro_crew.mcp_gateway import rewriter
from kiro_crew.mcp_gateway.hashing import (
    expand_stub_flags,
    hash_effective_env,
    is_secret_env_key,
)
from kiro_crew.mcp_gateway.manager import is_credential_env_key
from kiro_crew.mcp_gateway.rewriter import (
    _WRAPPER_MARKER,
    _expand_env_map,
    _expand_env_placeholders,
    _injectable_settings_servers,
    _rewrite_single_spec,
    env_sidecar_dir_for_stubs,
    env_sidecar_name,
)
from kiro_crew.sandbox import scrub_agent_denied_env


class TestSettingsInjection:
    """``_injectable_settings_servers`` returns exactly the settings servers injected per agent.

    A returned server is injected as a stub at ACP ``session/new`` and wins over the raw
    entry kiro-cli merges; any other server is left to that merge. The rewriter never
    writes a settings overlay or touches the real settings file.
    """

    def _spec(self) -> dict:
        return {
            "mcpServers": {
                "alpha-mcp": {"command": sys.executable, "args": ["-a"]},
                "beta-mcp": {"command": sys.executable, "args": ["-b"]},
                "http-mcp": {"url": "https://example.invalid/mcp"},
            }
        }

    def test_unstubbed_stdio_server_is_not_injected(self) -> None:
        out = _injectable_settings_servers(self._spec(), frozenset(["beta-mcp"]))
        # beta is stubbed -> injected. alpha is NOT -> left to kiro-cli's own
        # merge of the real settings file.
        assert set(out) == {"beta-mcp"}

    def test_nothing_stubbed_injects_nothing(self) -> None:
        """The shipped default. Every server merges raw from the real
        settings file."""
        assert _injectable_settings_servers(self._spec(), frozenset()) == {}

    def test_alias_spelling_is_honoured(self) -> None:
        """The config may carry the slash-free alias while settings keeps the raw
        key; matching only the raw name would silently fail to inject a
        stubbed slash-named server."""
        spec = {"mcpServers": {"npm:@playwright/mcp": {"command": sys.executable}}}
        from kiro_crew.mcp_gateway.rewriter import mcp_server_alias

        alias = mcp_server_alias("npm:@playwright/mcp")
        assert alias != "npm:@playwright/mcp"
        out = _injectable_settings_servers(spec, frozenset([alias]))
        # Keyed by the RAW name, because the caller filters raw-keyed src_servers.
        assert set(out) == {"npm:@playwright/mcp"}

    @pytest.mark.parametrize("value", [True, "true", 1, {}], ids=repr)
    def test_a_muted_settings_server_is_never_injected(self, value: object) -> None:
        """Same fail-closed mute reading as the per-agent wrap guard.

        An injected settings stub is live in every agent's overlay, so a missed mute
        re-enables the server for every agent at once.
        """
        spec = {"mcpServers": {"muted-mcp": {"command": sys.executable, "disabled": value}}}
        assert _injectable_settings_servers(spec, frozenset(["muted-mcp"])) == {}

    def test_a_registry_governed_settings_server_is_never_injected(self) -> None:
        """Wider blast radius than the per-agent case: a settings server enters
        EVERY agent's overlay, so one injected stub would un-govern it
        everywhere."""
        spec = {"mcpServers": {"governed-mcp": {"command": sys.executable, "type": "registry"}}}
        assert _injectable_settings_servers(spec, frozenset(["governed-mcp"])) == {}

    def test_an_unmuted_settings_server_is_still_injected(self) -> None:
        spec = {"mcpServers": {"live-mcp": {"command": sys.executable, "disabled": False}}}
        assert set(_injectable_settings_servers(spec, frozenset(["live-mcp"]))) == {"live-mcp"}

    def test_http_server_is_never_injected_even_when_listed(self) -> None:
        """HTTP/SSE needs no stub and merges globally; injecting it would gain
        nothing."""
        out = _injectable_settings_servers(self._spec(), frozenset(["http-mcp"]))
        assert out == {}

    def test_end_to_end_no_settings_overlay_and_real_settings_untouched(
        self, tmp_path: Path
    ) -> None:
        """Drive the real ``rewrite_agents`` and inspect what it wrote.

        The unit tests above pin the producer; this pins the WIRING: the
        stubbed global lands wrapped in the agent overlay, no settings overlay
        appears anywhere under the overlay tree, and the real settings
        file is byte-identical afterwards.
        """
        from kiro_crew.mcp_gateway.rewriter import rewrite_agents

        source_dir = tmp_path / "agents"
        source_dir.mkdir()
        (source_dir / "kirocrew.json").write_text(
            json.dumps({"name": "kirocrew", "mcpServers": {}, "tools": ["*"]}), encoding="utf-8"
        )
        settings_dir = tmp_path / "settings"
        settings_dir.mkdir()
        (settings_dir / "mcp.json").write_text(json.dumps(self._spec()), encoding="utf-8")
        settings_before = (settings_dir / "mcp.json").read_bytes()

        overlay_dir = tmp_path / "overlay" / "agents"
        rewrite_agents(
            source_dir=source_dir,
            overlay_dir=overlay_dir,
            socket_path=tmp_path / "gw.sock",
            work_dir=tmp_path / "wd",
            stub_servers=frozenset(["beta-mcp"]),
        )

        overlay = json.loads((overlay_dir / "kirocrew.json").read_text(encoding="utf-8"))
        names = set(overlay["mcpServers"])
        # beta was stubbed: injected per-agent, wrapped. alpha and http were
        # not: they stay solely in the real settings file for kiro-cli's merge.
        assert "beta-mcp" in names
        assert "alpha-mcp" not in names
        assert "http-mcp" not in names
        # No settings overlay is written, and the real settings file is intact.
        assert not (overlay_dir.parent / "settings").exists()
        assert (settings_dir / "mcp.json").read_bytes() == settings_before

    @pytest.mark.parametrize("opt_out_key", ["includeMcpJson", "useLegacyMcpJson"])
    def test_an_agent_that_opts_out_of_the_global_file_gets_only_its_own_servers(
        self, tmp_path: Path, opt_out_key: str
    ) -> None:
        """``includeMcpJson: false`` means the overlay must not add global servers as stubs.

        Every wrapped entry is sent at ACP ``session/new``, so an injected stub would
        reach the session anyway and could clash with the agent's own tool names. The
        agent's own servers are kept; an agent without the opt-out still gets the stub.
        kiro-cli reads ``useLegacyMcpJson`` as the deprecated alias of the same flag.
        """
        from kiro_crew.mcp_gateway.rewriter import rewrite_agents

        source_dir = tmp_path / "agents"
        source_dir.mkdir()
        remote = {"url": "https://example.invalid/mcp"}
        own = {"command": sys.executable, "args": ["-own"]}
        (source_dir / "solo.json").write_text(
            json.dumps(
                {
                    "name": "solo",
                    opt_out_key: False,
                    "mcpServers": {"remote": remote, "own-mcp": own},
                    "tools": ["@remote", "@own-mcp"],
                }
            ),
            encoding="utf-8",
        )
        (source_dir / "kirocrew.json").write_text(
            json.dumps({"name": "kirocrew", "mcpServers": {}, "tools": ["*"]}), encoding="utf-8"
        )
        settings_dir = tmp_path / "settings"
        settings_dir.mkdir()
        (settings_dir / "mcp.json").write_text(json.dumps(self._spec()), encoding="utf-8")

        overlay_dir = tmp_path / "overlay" / "agents"
        rewrite_agents(
            source_dir=source_dir,
            overlay_dir=overlay_dir,
            socket_path=tmp_path / "gw.sock",
            work_dir=tmp_path / "wd",
            stub_servers=frozenset(["beta-mcp", "own-mcp"]),
        )

        solo = json.loads((overlay_dir / "solo.json").read_text(encoding="utf-8"))
        assert set(solo["mcpServers"]) == {"remote", "own-mcp"}
        assert solo["mcpServers"]["remote"] == remote
        assert solo["mcpServers"]["own-mcp"].get(_WRAPPER_MARKER) is True
        assert solo[opt_out_key] is False
        other = json.loads((overlay_dir / "kirocrew.json").read_text(encoding="utf-8"))
        assert other["mcpServers"]["beta-mcp"].get(_WRAPPER_MARKER) is True

    @pytest.mark.parametrize(
        ("key", "flag", "injected"),
        [
            ("includeMcpJson", None, True),
            ("includeMcpJson", True, True),
            ("includeMcpJson", False, False),
            ("useLegacyMcpJson", True, True),
            ("useLegacyMcpJson", False, False),
        ],
        ids=["absent", "true", "false", "legacy-true", "legacy-false"],
    )
    def test_injection_follows_the_include_mcp_json_flag(
        self, tmp_path: Path, key: str, flag: bool | None, injected: bool
    ) -> None:
        """kiro-cli reads an absent ``includeMcpJson`` as true, so only a literal
        ``false`` opts the agent out of the injected globals. ``useLegacyMcpJson``
        is the deprecated alias kiro-cli reads in its place."""
        spec: dict = {"name": "agent-a", "mcpServers": {}, "tools": ["*"]}
        if flag is not None:
            spec[key] = flag
        inject = _injectable_settings_servers(self._spec(), frozenset(["beta-mcp"]))
        new_spec, wrapped = _rewrite_single_spec(
            spec,
            stubs_dir=tmp_path / "stubs",
            socket_path=tmp_path / "gw.sock",
            work_dir=tmp_path / "wd",
            sandbox_mode="auto",
            approval_mode="interactive",
            stub_servers=frozenset(["beta-mcp"]),
            inject_servers=inject,
        )
        assert ("beta-mcp" in new_spec["mcpServers"]) is injected
        assert wrapped == (1 if injected else 0)

    @pytest.mark.parametrize(
        ("flags", "injected"),
        [
            ({"includeMcpJson": "x", "useLegacyMcpJson": False}, False),
            ({"includeMcpJson": None, "useLegacyMcpJson": False}, False),
            ({"includeMcpJson": "x", "useLegacyMcpJson": True}, True),
            ({"includeMcpJson": False, "useLegacyMcpJson": True}, False),
            ({"includeMcpJson": True, "useLegacyMcpJson": False}, True),
            ({"includeMcpJson": "x"}, True),
        ],
        ids=[
            "junk-then-false",
            "null-then-false",
            "junk-then-true",
            "false-wins",
            "true-wins",
            "junk",
        ],
    )
    def test_injection_reads_the_opt_in_the_kas_projection_reads(
        self, tmp_path: Path, flags: dict, injected: bool
    ) -> None:
        """The rewriter and the KAS projection read one opt-in, so they agree on it.

        ``kas_settings_mcp.include_mcp_json`` reads a non-bool ``includeMcpJson`` as
        unstated and lets ``useLegacyMcpJson`` decide; the rewriter opts out exactly
        when that reader answers ``False``.
        """
        from kiro_crew.acp.kas_settings_mcp import include_mcp_json

        spec: dict = {"name": "agent-a", "mcpServers": {}, "tools": ["*"], **flags}
        inject = _injectable_settings_servers(self._spec(), frozenset(["beta-mcp"]))
        new_spec, _wrapped = _rewrite_single_spec(
            spec,
            stubs_dir=tmp_path / "stubs",
            socket_path=tmp_path / "gw.sock",
            work_dir=tmp_path / "wd",
            sandbox_mode="auto",
            approval_mode="interactive",
            stub_servers=frozenset(["beta-mcp"]),
            inject_servers=inject,
        )
        assert ("beta-mcp" in new_spec["mcpServers"]) is injected
        assert injected is (include_mcp_json(spec) is not False)


def _rewrite(
    spec: dict,
    tmp_path: Path,
    *,
    stub_servers: frozenset[str] = frozenset(),
    pooling_enabled: bool = True,
    forward_env: bool = False,
) -> tuple[dict, int]:
    return _rewrite_single_spec(
        spec,
        stubs_dir=tmp_path / "stubs",
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "wd",
        sandbox_mode="auto",
        approval_mode="interactive",
        stub_servers=stub_servers,
        pooling_enabled=pooling_enabled,
        forward_env=forward_env,
    )


def test_disabled_poolable_server_is_not_wrapped(tmp_path: Path) -> None:
    """A poolable server explicitly disabled by the user is passed through with
    ``disabled`` intact and is NOT wrapped into a running stub."""
    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {
            "muted": {"command": "some-mcp", "poolable": True, "disabled": True},
        },
    }
    new_spec, wrapped = _rewrite(spec, tmp_path)
    entry = new_spec["mcpServers"]["muted"]

    assert wrapped == 0
    assert entry.get("disabled") is True  # mute preserved
    assert _WRAPPER_MARKER not in entry  # never wrapped into a live stub
    assert "poolable" not in entry  # internal hint stripped
    assert entry.get("command") == "some-mcp"  # original launch left intact


@pytest.mark.parametrize("value", ["true", "false", 1, 0, {}, [], None], ids=repr)
def test_a_non_boolean_mute_is_not_wrapped_either(tmp_path: Path, value: object) -> None:
    """The mute is read fail-closed, through the shared launch-decision predicate.

    A wrapped entry's name is subtracted by the session projections BEFORE their own
    mute check, so a non-boolean mute that got wrapped would launch as a live server.
    """
    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {"muted": {"command": sys.executable, "disabled": value}},
    }
    new_spec, wrapped = _rewrite(spec, tmp_path, stub_servers=frozenset({"muted"}))
    entry = new_spec["mcpServers"]["muted"]

    assert wrapped == 0
    assert _WRAPPER_MARKER not in entry
    assert entry.get("disabled") == value


def test_a_registry_governed_server_is_not_wrapped(tmp_path: Path) -> None:
    """A catalog-governed entry has nothing here to pool.

    The client either supplies the catalog command or drops the entry. Wrapping it
    would let the session projections subtract the name and launch it as a local process.
    """
    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {"governed": {"command": sys.executable, "type": "registry"}},
    }
    new_spec, wrapped = _rewrite(spec, tmp_path, stub_servers=frozenset({"governed"}))
    entry = new_spec["mcpServers"]["governed"]

    assert wrapped == 0
    assert _WRAPPER_MARKER not in entry
    assert entry.get("type") == "registry", "the marker must survive for the client's filter"
    assert entry.get("command") == sys.executable


def test_a_plain_type_does_not_block_pooling(tmp_path: Path) -> None:
    """Guard against over-correction: ``type: stdio`` is not a registry marker."""
    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {"live": {"command": sys.executable, "type": "stdio"}},
    }
    _, wrapped = _rewrite(spec, tmp_path, stub_servers=frozenset({"live"}))
    assert wrapped == 1


def test_an_explicit_false_is_not_a_mute(tmp_path: Path) -> None:
    """Fail-closed must not swallow the spelling that means "enabled"."""
    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {"live": {"command": sys.executable, "disabled": False}},
    }
    new_spec, wrapped = _rewrite(spec, tmp_path, stub_servers=frozenset({"live"}))

    assert wrapped == 1
    assert new_spec["mcpServers"]["live"].get(_WRAPPER_MARKER) is True


def test_only_a_server_the_tools_allowlist_names_is_wrapped(tmp_path: Path) -> None:
    """The session mounts every stub it is sent, whatever ``tools`` says, while
    kiro-cli offers a declared server's tools only when ``tools`` names it. A stub
    for the server the author left out would offer it anyway."""
    tickets = {"command": sys.executable, "args": ["-t"]}
    spec = {
        "name": "agent-a",
        "tools": ["read", "@notes-mcp"],
        "mcpServers": {"notes-mcp": {"command": sys.executable}, "tickets-mcp": tickets},
    }
    new_spec, wrapped = _rewrite(
        spec, tmp_path, stub_servers=frozenset({"notes-mcp", "tickets-mcp"})
    )

    assert wrapped == 1
    assert new_spec["mcpServers"]["notes-mcp"].get(_WRAPPER_MARKER) is True
    assert new_spec["mcpServers"]["tickets-mcp"] == tickets


def test_a_left_out_server_with_a_secret_reference_gets_a_refusing_stub(tmp_path: Path) -> None:
    """Its raw entry would start it with the literal ``secret://`` text, so a server
    ``tools`` leaves out gets a stub that starts nothing and offers no tools."""
    vault = {"command": sys.executable, "env": {"API_KEY": "secret://VAULT_TOKEN"}}
    spec = {"name": "agent-a", "tools": ["read"], "mcpServers": {"vault-mcp": vault}}
    new_spec, wrapped = _rewrite(spec, tmp_path, stub_servers=frozenset({"vault-mcp"}))

    assert wrapped == 1
    stub = new_spec["mcpServers"]["vault-mcp"]
    assert stub.get(_WRAPPER_MARKER) is True
    assert "--refuse" in expand_stub_flags(stub["args"])


class TestTheRegistryPredicate:
    """One reading of the marker for every site that decides a launch."""

    def test_the_marker_is_recognized(self) -> None:
        assert mcp_entry_is_registry_governed({"command": "x", "type": "registry"}) is True

    @pytest.mark.parametrize(
        "entry",
        [
            {"command": "x"},
            {"command": "x", "type": "stdio"},
            {"command": "x", "type": "Registry"},
            {"command": "x", "type": True},
            "",
            None,
        ],
        ids=repr,
    )
    def test_anything_else_is_not(self, entry: object) -> None:
        """Exact match, not a case-insensitive or truthy one: the value is the
        client's own discriminator and only ``"registry"`` means anything to it."""
        assert mcp_entry_is_registry_governed(entry) is False


class TestTheMutePredicate:
    """One reading of ``disabled`` for every site that decides a launch."""

    @pytest.mark.parametrize("value", [True, "true", "false", 1, 0, {}, [], None], ids=repr)
    def test_anything_but_a_literal_false_is_a_mute(self, value: object) -> None:
        assert mcp_entry_is_muted({"command": "x", "disabled": value}) is True

    @pytest.mark.parametrize("entry", [{"command": "x"}, {"command": "x", "disabled": False}])
    def test_absent_or_false_is_not(self, entry: dict) -> None:
        assert mcp_entry_is_muted(entry) is False

    @pytest.mark.parametrize("entry", ["", None, [], 0])
    def test_a_non_entry_is_not_a_mute(self, entry: object) -> None:
        """A malformed entry is handled by the caller that skips it, not read as a
        restriction it never expressed."""
        assert mcp_entry_is_muted(entry) is False


def test_enabled_listed_server_is_still_wrapped(tmp_path: Path) -> None:
    """Guard against over-correction: a listed server that is not disabled or
    denylisted is still wrapped into a stub."""
    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {
            "live": {"command": sys.executable},
        },
    }
    new_spec, wrapped = _rewrite(spec, tmp_path, stub_servers=frozenset({"live"}))
    entry = new_spec["mcpServers"]["live"]

    assert wrapped == 1
    assert entry.get(_WRAPPER_MARKER) is True


def test_unstubbed_server_is_left_for_the_session_to_launch(
    tmp_path: Path,
) -> None:
    """A server nobody stubbed gets NO stub, and its entry is untouched.

    Routing is a per-server opt-in; a stub for every server would add a daemon and a
    proxy per (server, session) to installs that asked for neither.
    """
    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {
            "stateful": {"command": "some-mcp"},
        },
    }
    new_spec, wrapped = _rewrite(spec, tmp_path)
    entry = new_spec["mcpServers"]["stateful"]

    assert wrapped == 0
    assert _WRAPPER_MARKER not in entry
    assert entry.get("command") == "some-mcp"
    # The internal hint never reaches kiro-cli.
    assert "poolable" not in entry


def test_allowlisted_server_gets_the_poolable_flag(tmp_path: Path) -> None:
    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {
            "shareable": {"command": sys.executable},
        },
    }
    new_spec, _ = _rewrite(spec, tmp_path, stub_servers=frozenset({"shareable"}))

    assert "--poolable" in expand_stub_flags(new_spec["mcpServers"]["shareable"]["args"])


def test_private_server_with_declared_env_is_not_warned_about(tmp_path: Path, caplog) -> None:
    """The pooled warnings must not fire for a connection-private backend.

    gatewayd forwards the full env to a private backend, so the warning would be false
    and its remedy ("stop sharing this server") names the state it is already in.
    """
    import logging

    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {
            "needs-env": {
                "command": sys.executable,
                "env": {"API_TOKEN": "x", "REGION": "us-west-2"},
            },
        },
    }
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.rewriter"):
        new_spec, wrapped = _rewrite(
            spec,
            tmp_path,
            stub_servers=frozenset({"needs-env"}),
            pooling_enabled=False,
        )

    assert wrapped == 1  # stubbed
    assert "--poolable" not in expand_stub_flags(new_spec["mcpServers"]["needs-env"]["args"])
    env_warnings = [r for r in caplog.records if "declares" in r.getMessage()]
    assert env_warnings == [], (
        "a private backend was warned about with pooled-backend advice: "
        f"{[r.getMessage() for r in env_warnings]}"
    )


def test_shared_server_with_declared_env_is_still_warned_about(tmp_path: Path, caplog) -> None:
    """The guard must not silence the case that IS real: a shared backend does
    drop the declared env, and an operator relying on it needs to know."""
    import logging

    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {
            "needs-env": {"command": sys.executable, "env": {"REGION": "us-west-2"}},
        },
    }
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.rewriter"):
        _rewrite(spec, tmp_path, stub_servers=frozenset({"needs-env"}))

    msgs = [r.getMessage() for r in caplog.records if "declares" in r.getMessage()]
    assert len(msgs) == 1, msgs


def test_unresolvable_bare_command_is_not_stubbed(tmp_path: Path, caplog) -> None:
    """A bare command that resolves nowhere on the gateway
    search path must NOT get a stub — gatewayd's spawn would ENOENT on every
    session and degrade it through a fallback exec. The entry is left for the
    session to launch directly (its own environment may still resolve it)."""
    import logging

    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {
            "ghost": {
                "command": "kirocrew-test-definitely-missing-cmd",
                "args": ["--serve"],
                "poolable": True,
            },
        },
    }
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.rewriter"):
        new_spec, wrapped = _rewrite(spec, tmp_path, stub_servers=frozenset({"ghost"}))

    entry = new_spec["mcpServers"]["ghost"]
    assert wrapped == 0
    assert _WRAPPER_MARKER not in entry
    assert entry.get("command") == "kirocrew-test-definitely-missing-cmd"
    assert "poolable" not in entry  # internal hint never reaches kiro-cli
    assert any(
        "cannot resolve" in r.getMessage() and "Use an absolute path" in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.parametrize("state", ["missing", "directory", "denied"])
@pytest.mark.parametrize("where", ["agent", "agent-vault-env", "settings"])
def test_a_dead_absolute_command_is_warned_about_as_a_file(
    tmp_path: Path, caplog, monkeypatch: pytest.MonkeyPatch, where: str, state: str
) -> None:
    """An absolute command searches no path, so the bare command's text and advice are wrong.

    The warning says what is wrong with the file, and names the spec file an
    agent's own server came from.
    """
    import logging

    from kiro_crew.mcp_gateway.rewriter import rewrite_agents

    command = tmp_path / "removed-install" / "python3.12"
    if state == "directory":
        command.mkdir(parents=True)
    if state == "denied":
        real_stat = os.stat

        def _stat(path, *args, **kwargs):
            if not isinstance(path, int) and os.fspath(path) == str(command):
                raise PermissionError(errno.EACCES, "Permission denied", str(command))
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(os, "stat", _stat)
    entry: dict = {"command": str(command)}
    if where == "agent-vault-env":
        entry["env"] = {"API_KEY": "secret://VAULT_TOKEN"}
    agent: dict = {"name": "worker", "tools": ["*"], "mcpServers": {}}
    (tmp_path / "settings").mkdir()
    if where == "settings":
        settings = {"mcpServers": {"ghost": entry}}
        (tmp_path / "settings" / "mcp.json").write_text(json.dumps(settings), encoding="utf-8")
    else:
        agent["mcpServers"]["ghost"] = entry
    spec_file = tmp_path / "agents" / "worker.json"
    spec_file.parent.mkdir()
    spec_file.write_text(json.dumps(agent), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.rewriter"):
        rewrite_agents(
            source_dir=spec_file.parent,
            overlay_dir=tmp_path / "overlay" / "agents",
            socket_path=tmp_path / "gw.sock",
            work_dir=tmp_path / "wd",
            stub_servers=frozenset({"ghost"}),
        )
    msgs = [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.mcp_gateway.rewriter" and repr(str(command)) in r.getMessage()
    ]
    assert len(msgs) == 1, msgs
    fault = {
        "missing": "does not exist",
        "directory": "is not an executable file",
        "denied": "cannot be checked (Permission denied)",
    }[state]
    assert fault in msgs[0]
    if state == "denied":
        assert "does not exist" not in msgs[0]
    assert "search path" not in msgs[0] and "Use an absolute path" not in msgs[0]
    assert (repr(str(spec_file)) in msgs[0]) is (where != "settings")


def test_resolvable_bare_command_lands_absolute_in_the_stub(tmp_path: Path) -> None:
    """A bare command that DOES resolve is
    baked into the stub as an absolute path, so gatewayd (running under the
    systemd --user PATH) can spawn it."""
    exe_dir, exe_name = str(Path(sys.executable).parent), Path(sys.executable).name
    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {
            "bare": {"command": exe_name, "env": {"PATH": exe_dir}},
        },
    }
    new_spec, wrapped = _rewrite(spec, tmp_path, stub_servers=frozenset({"bare"}), forward_env=True)

    assert wrapped == 1
    args = expand_stub_flags(new_spec["mcpServers"]["bare"]["args"])
    resolved = args[args.index("--target-command") + 1]
    assert Path(resolved).is_absolute(), resolved
    assert Path(resolved).name == exe_name


def test_env_declaring_server_is_declassified_when_forwarding_is_off(
    tmp_path: Path, caplog
) -> None:
    """With declared-env forwarding OFF, pooling a server
    that declares env spawns it WITHOUT that env — it dies at prime on every
    session, trips the breaker, and falls back anyway. Pre-classify: leave it
    unwrapped so the session applies the declared env itself."""
    import logging

    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {
            "needs-env": {
                "command": sys.executable,
                "env": {"API_TOKEN": "x"},
            },
        },
    }
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.rewriter"):
        off_spec, off_wrapped = _rewrite(
            spec, tmp_path, stub_servers=frozenset({"needs-env"}), forward_env=False
        )

    entry = off_spec["mcpServers"]["needs-env"]
    assert off_wrapped == 0
    assert _WRAPPER_MARKER not in entry
    assert entry.get("env") == {"API_TOKEN": "x"}  # session still gets the env
    assert any(
        "forward_declared_env" in r.getMessage() for r in caplog.records
    ), "the warning must name the knob that re-enables pooling"

    # ... and IS eligible when forwarding is on.
    on_spec, on_wrapped = _rewrite(
        spec, tmp_path, stub_servers=frozenset({"needs-env"}), forward_env=True
    )
    assert on_wrapped == 1
    assert on_spec["mcpServers"]["needs-env"].get(_WRAPPER_MARKER) is True


def test_secret_env_server_is_declassified_even_with_forwarding_on(
    tmp_path: Path,
) -> None:
    """Forwarding ON does not forward everything: rotating-secret and
    credential-scrub keys are still withheld from a shared backend (they are
    excluded from the PoolKey / re-stripped by the daemon scrub). A server
    whose declared env is entirely such keys keeps the exact cause-B
    crash-loop, so it must be declassified like the forwarding-off case."""
    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {
            "needs-secret": {
                "command": sys.executable,
                "env": {"OAUTH_TOKEN": "x"},
            },
        },
    }
    out_spec, wrapped = _rewrite(
        spec, tmp_path, stub_servers=frozenset({"needs-secret"}), forward_env=True
    )
    entry = out_spec["mcpServers"]["needs-secret"]
    assert wrapped == 0
    assert _WRAPPER_MARKER not in entry
    # The session still gets the declared secret to launch it directly.
    assert entry.get("env") == {"OAUTH_TOKEN": "x"}


def test_spec_env_path_wins_over_augmented_host_path(tmp_path: Path, monkeypatch) -> None:
    """The spec's env.PATH comes first in ``env.mcp_search_path``, ahead of the host PATH.

    ``shutil.which`` is faked so the order check is platform-independent; the real
    ``mcp_search_path`` is spied to prove the resolver delegates to it."""
    import os as _os

    from kiro_crew.mcp_gateway import rewriter as _rw

    spec_dir = tmp_path / "spec-bin"
    host_dir = tmp_path / "host-bin"
    spec_dir.mkdir()
    host_dir.mkdir()

    def _fake_which(cmd: str, path: str = "") -> str | None:
        for d in (path or "").split(_os.pathsep):
            if d in (str(spec_dir), str(host_dir)):
                return str(Path(d) / cmd)
        return None

    seen: list[str] = []
    real = _rw.mcp_search_path

    def _spy(env_path: str) -> str:
        seen.append(env_path)
        return real(env_path)

    monkeypatch.setattr(_rw.shutil, "which", _fake_which)
    monkeypatch.setattr(_rw, "mcp_search_path", _spy)
    monkeypatch.setenv("PATH", str(host_dir))

    resolved = _rw._resolve_target_command("dupe-mcp", {"PATH": str(spec_dir)}, None)

    assert resolved == str(spec_dir / "dupe-mcp"), resolved
    # The resolver delegated to the canonical helper with the SPEC's PATH.
    assert seen == [str(spec_dir)]


def test_non_string_env_path_does_not_abort_the_rewrite(tmp_path: Path) -> None:
    """A hand-edited spec can carry ``"PATH": 7``; joining it would TypeError
    out of the rewrite pass and disable pooling for every agent."""
    from kiro_crew.mcp_gateway import rewriter as _rw

    resolved = _rw._resolve_target_command(
        "kirocrew-test-definitely-missing-cmd", {"PATH": 7}, None
    )
    assert resolved == ""  # unresolvable, but no exception


def test_dead_absolute_command_is_not_stubbed(tmp_path: Path) -> None:
    """An absolute path that does not exist (or is not executable) fails the
    same predicate the agent-config resolver applies — no stub, so the failure
    surfaces in the session instead of a per-session pooled-spawn ENOENT."""
    from kiro_crew.mcp_gateway import rewriter as _rw

    assert _rw._resolve_target_command(str(tmp_path / "gone-mcp"), {}, None) == ""
    live = Path(sys.executable)
    assert _rw._resolve_target_command(str(live), {}, None) == str(live)


def test_windows_authored_path_key_is_honoured(tmp_path: Path, monkeypatch) -> None:
    """A spec authored on Windows spells the key ``"Path"``; an exact
    ``"PATH"`` lookup would ignore the operator's pin."""
    import os as _os

    from kiro_crew.mcp_gateway import rewriter as _rw

    spec_dir = tmp_path / "spec-bin"
    spec_dir.mkdir()

    def _fake_which(cmd: str, path: str = "") -> str | None:
        for d in (path or "").split(_os.pathsep):
            if d == str(spec_dir):
                return str(Path(d) / cmd)
        return None

    monkeypatch.setattr(_rw.shutil, "which", _fake_which)
    resolved = _rw._resolve_target_command("bare-mcp", {"Path": str(spec_dir)}, None)
    assert resolved == str(spec_dir / "bare-mcp"), resolved


def test_pooling_disabled_still_wraps_but_shares_nothing(tmp_path: Path) -> None:
    """Pooling off is not stubs off.

    With ``mcp_gateway.enabled`` false every listed server keeps its stub (so MCP Apps
    works) but none is shareable. A spec-level ``poolable: true`` opts nothing in.
    """
    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {
            "declared": {"command": sys.executable, "poolable": True},
            "listed": {"command": sys.executable},
        },
    }
    new_spec, wrapped = _rewrite(
        spec,
        tmp_path,
        stub_servers=frozenset({"listed"}),
        pooling_enabled=False,
    )

    assert wrapped == 1
    listed = new_spec["mcpServers"]["listed"]
    assert listed.get(_WRAPPER_MARKER) is True, "listed lost its stub"
    assert "--poolable" not in expand_stub_flags(listed["args"]), "listed still marked shareable"

    declared = new_spec["mcpServers"]["declared"]
    assert (
        declared.get(_WRAPPER_MARKER) is not True
    ), "a spec-level poolable key must not opt a server in"
    assert "poolable" not in declared, "the internal hint must never reach the overlay"


def test_rewriter_calls_restrict_to_owner_on_windows(tmp_path: Path, monkeypatch) -> None:
    """On Windows, overlay dirs go through make_owner_only_dir and files through restrict_to_owner.

    Otherwise credential sidecars stay readable under inherited ACLs. Directories must
    not use restrict_to_owner: its 0o600 on POSIX drops the execute bit for traversal.
    """
    from unittest.mock import patch

    from kiro_crew.mcp_gateway.rewriter import rewrite_agents

    # Scaffold a minimal agent spec with an env var (triggers sidecar write).
    source_dir = tmp_path / "agents"
    source_dir.mkdir()
    spec = {
        "name": "test-agent",
        "tools": ["*"],
        "mcpServers": {
            "myserver": {
                "command": sys.executable,
                "args": ["hello"],
                "env": {"SECRET_TOKEN": "s3cr3t"},
                "poolable": True,
            }
        },
    }
    (source_dir / "test-agent.json").write_text(__import__("json").dumps(spec), encoding="utf-8")

    restricted_paths: list[Path] = []
    made_owner_dirs: list[Path] = []

    def _mock_restrict(path):
        restricted_paths.append(Path(path))

    def _mock_make_owner_only_dir(path):
        """Record + actually create the directory (callers write into it)."""
        p = Path(path)
        p.mkdir(parents=True, exist_ok=True)
        made_owner_dirs.append(p)

    monkeypatch.setattr("kiro_crew.mcp_gateway.rewriter.platform_compat.IS_POSIX", False)
    monkeypatch.setattr("kiro_crew.mcp_gateway.rewriter.platform_compat.IS_WINDOWS", True)
    # The spec read and the source fingerprint both go through the hardened
    # no-reparse open, which under the simulated flag would call the real Win32
    # API; this test is about the lockdown of what gets WRITTEN, so read the
    # fixture plainly at both seams.
    monkeypatch.setattr(
        "kiro_crew.agent_discovery._read_spec_bytes", lambda real: Path(real).read_bytes()
    )
    monkeypatch.setattr("kiro_crew.hooks.safe_read_file_bytes", lambda raw: Path(raw).read_bytes())
    # Forwarding ON or the env-declaring fixture is declassified and no sidecar
    # write happens at all.
    monkeypatch.setattr("kiro_crew.mcp_gateway.rewriter.forward_declared_env_enabled", lambda: True)
    with (
        patch(
            "kiro_crew.mcp_gateway.rewriter.platform_compat.restrict_to_owner",
            side_effect=_mock_restrict,
        ),
        patch(
            "kiro_crew.mcp_gateway.rewriter.platform_compat.make_owner_only_dir",
            side_effect=_mock_make_owner_only_dir,
        ),
    ):
        rewrite_agents(
            source_dir=source_dir,
            overlay_dir=tmp_path / "overlay",
            socket_path=tmp_path / "gw.sock",
            work_dir=tmp_path / "wd",
            sandbox_mode="auto",
            approval_mode="interactive",
            stub_servers=frozenset(["myserver"]),
        )

    # Directories MUST go through make_owner_only_dir (0o700 + DACL), NOT
    # restrict_to_owner (0o600, breaks POSIX traverse).
    made_dir_names = [p.name for p in made_owner_dirs]
    assert (
        "overlay" in made_dir_names
    ), f"overlay_dir not via make_owner_only_dir: {made_owner_dirs}"
    assert "stubs" in made_dir_names, f"stubs_dir not via make_owner_only_dir: {made_owner_dirs}"

    # Files (env sidecar, overlay spec) are locked down on their TEMP name
    # BEFORE any content reaches them (atomic_write's restrict_to_owner=True
    # for the overlay, the hand-rolled temp-first order for the sidecar), so
    # the recorded paths are mkstemp names inside the target directory, not
    # the final published names.
    env_sidecars = [p for p in restricted_paths if "stubs" in str(p.parent)]
    assert env_sidecars, f"env sidecar file not restricted: {restricted_paths}"
    # The overlay agent spec's temp file lives in overlay/ directory. The
    # ".tmp" suffix pins atomic_write's mkstemp suffix — the only externally
    # observable trace of the temp-first ordering — so a suffix change there
    # is what breaks this line, not the rewriter.
    overlay_specs = [
        p for p in restricted_paths if p.suffix == ".tmp" and p.parent.name == "overlay"
    ]
    assert overlay_specs, f"overlay spec temp file not restricted: {restricted_paths}"


def test_rewriter_overlay_dirs_are_traversable_on_posix(tmp_path: Path) -> None:
    """Overlay and stubs directories must be 0o700 (owner rwx) on POSIX,
    not 0o600 (owner rw-) which would block traversal and break pooling.
    """
    from kiro_crew import platform_compat

    if not platform_compat.IS_POSIX:
        pytest.skip("POSIX-only: directory execute bit semantics")

    from kiro_crew.mcp_gateway.rewriter import rewrite_agents

    source_dir = tmp_path / "agents"
    source_dir.mkdir()
    spec = {
        "name": "test-agent",
        "mcpServers": {
            "myserver": {
                "command": sys.executable,
                "args": ["hello"],
                "env": {"SECRET_TOKEN": "s3cr3t"},
                "poolable": True,
            }
        },
    }
    (source_dir / "test-agent.json").write_text(__import__("json").dumps(spec), encoding="utf-8")

    overlay_dir = tmp_path / "overlay"
    rewrite_agents(
        source_dir=source_dir,
        overlay_dir=overlay_dir,
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "wd",
        sandbox_mode="auto",
        approval_mode="interactive",
        stub_servers=frozenset(["myserver"]),
    )

    # Both directories must be traversable (owner execute bit set).
    stubs_dir = overlay_dir.parent / "stubs"
    for d in (overlay_dir, stubs_dir):
        assert d.exists(), f"{d} not created"
        mode = d.stat().st_mode & 0o777
        assert mode == 0o700, (
            f"{d.name} has mode {oct(mode)}, expected 0o700 (owner rwx). "
            f"0o600 would break directory traversal."
        )


def test_overlay_lockdown_precedes_content(tmp_path: Path, monkeypatch) -> None:
    """The per-agent overlay writer locks the temp file down BEFORE content reaches it.

    Overlays carry env tokens. The file's SIZE is measured at lockdown time (zero means
    no payload yet), because a post-write stat would pass on the wrong order too.
    """
    from kiro_crew import platform_compat
    from kiro_crew.mcp_gateway.rewriter import rewrite_agents

    source_dir = tmp_path / "agents"
    _spec_with_env(source_dir)

    overlay_dir = tmp_path / "overlay" / "agents"
    sizes_by_dir: dict[str, list[int]] = {}
    real_restrict = platform_compat.restrict_to_owner

    def _measuring(target):
        p = Path(str(target))
        if p.is_file():
            sizes_by_dir.setdefault(p.parent.name, []).append(os.stat(p).st_size)
        return real_restrict(target)

    monkeypatch.setattr("kiro_crew.platform_compat.restrict_to_owner", _measuring)
    rewrite_agents(
        source_dir=source_dir,
        overlay_dir=overlay_dir,
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "wd",
        sandbox_mode="auto",
        approval_mode="interactive",
        stub_servers=frozenset(["myserver"]),
    )

    assert (overlay_dir / "test-agent.json").exists(), "premise: overlay written"
    agent_sizes = sizes_by_dir.get("agents", [])
    assert agent_sizes, f"per-agent overlay lockdown never ran: {sizes_by_dir}"
    assert all(
        s == 0 for s in agent_sizes
    ), f"an overlay file already held payload bytes at lockdown time: {agent_sizes}"


def _spec_with_env(source_dir: Path) -> None:
    """Minimal agent spec whose server declares an env block, which is what
    triggers the credential sidecar write."""
    source_dir.mkdir(parents=True, exist_ok=True)
    spec = {
        "name": "test-agent",
        "tools": ["*"],
        "mcpServers": {
            "myserver": {
                "command": sys.executable,
                "args": ["hello"],
                "env": {"SECRET_TOKEN": "s3cr3t"},
                "poolable": True,
            }
        },
    }
    (source_dir / "test-agent.json").write_text(json.dumps(spec), encoding="utf-8")


def _overlay_stub_args(overlay_dir: Path) -> list[str]:
    spec = json.loads((overlay_dir / "test-agent.json").read_text(encoding="utf-8"))
    return expand_stub_flags(spec["mcpServers"]["myserver"].get("args", []))


def test_env_sidecar_directory_goes_through_make_owner_only_dir(
    tmp_path: Path, monkeypatch
) -> None:
    """The credential sidecar directory is created by make_owner_only_dir.

    A chmod mode is inert on Windows, where only the DACL controls access.
    """
    from unittest.mock import patch

    from kiro_crew.mcp_gateway.rewriter import rewrite_agents

    # Sidecar machinery is under test, not pooling classification: forwarding
    # must be ON or the env-declaring fixture is declassified and no sidecar
    # is ever written.
    monkeypatch.setattr("kiro_crew.mcp_gateway.rewriter.forward_declared_env_enabled", lambda: True)

    source_dir = tmp_path / "agents"
    _spec_with_env(source_dir)
    made: list[Path] = []

    def _mock_make_owner_only_dir(path):
        p = Path(path)
        p.mkdir(parents=True, exist_ok=True)
        made.append(p)

    with patch(
        "kiro_crew.mcp_gateway.rewriter.platform_compat.make_owner_only_dir",
        side_effect=_mock_make_owner_only_dir,
    ):
        rewrite_agents(
            source_dir=source_dir,
            overlay_dir=tmp_path / "overlay",
            socket_path=tmp_path / "gw.sock",
            work_dir=tmp_path / "wd",
            sandbox_mode="auto",
            approval_mode="interactive",
            stub_servers=frozenset(["myserver"]),
        )

    assert "env" in [p.name for p in made], f"env sidecar dir not created owner-only: {made}"


def test_failed_sidecar_protection_leaves_no_readable_credentials(
    tmp_path: Path, monkeypatch
) -> None:
    """A lockdown failure must not leave the credentials on disk.

    Protection is applied to the temp file before any secret byte is written, so a
    failure leaves nothing behind and the stub gets no --env-file.
    """
    from unittest.mock import patch

    from kiro_crew.mcp_gateway.rewriter import rewrite_agents

    # Sidecar machinery is under test, not pooling classification: forwarding
    # must be ON or the env-declaring fixture is declassified and no sidecar
    # is ever written.
    monkeypatch.setattr("kiro_crew.mcp_gateway.rewriter.forward_declared_env_enabled", lambda: True)

    source_dir = tmp_path / "agents"
    _spec_with_env(source_dir)
    overlay_dir = tmp_path / "overlay"

    def _mock_make_owner_only_dir(path):
        Path(path).mkdir(parents=True, exist_ok=True)

    def _fail_only_for_the_sidecar(path):
        """Fail the sidecar's protection only.

        Raising for every path would also fail the overlay spec write, so the
        test would stop short of the behaviour under test.
        """
        if Path(path).parent.name == "env":
            raise OSError("SetNamedSecurityInfoW: access denied")

    monkeypatch.setattr("kiro_crew.mcp_gateway.rewriter.platform_compat.IS_POSIX", False)
    monkeypatch.setattr("kiro_crew.mcp_gateway.rewriter.platform_compat.IS_WINDOWS", True)
    # Same as the lockdown test above: keep the hardened spec read and source
    # fingerprint off the real Win32 open the simulated flag would select.
    monkeypatch.setattr(
        "kiro_crew.agent_discovery._read_spec_bytes", lambda real: Path(real).read_bytes()
    )
    monkeypatch.setattr("kiro_crew.hooks.safe_read_file_bytes", lambda raw: Path(raw).read_bytes())
    with (
        patch(
            "kiro_crew.mcp_gateway.rewriter.platform_compat.restrict_to_owner",
            side_effect=_fail_only_for_the_sidecar,
        ),
        patch(
            "kiro_crew.mcp_gateway.rewriter.platform_compat.make_owner_only_dir",
            side_effect=_mock_make_owner_only_dir,
        ),
    ):
        rewrite_agents(
            source_dir=source_dir,
            overlay_dir=overlay_dir,
            socket_path=tmp_path / "gw.sock",
            work_dir=tmp_path / "wd",
            sandbox_mode="auto",
            approval_mode="interactive",
            stub_servers=frozenset(["myserver"]),
        )

    # Nothing containing the secret may remain anywhere the rewriter wrote.
    # Scanning tmp_path, not overlay_dir: stubs_dir is `overlay_dir.parent /
    # "stubs"`, a SIBLING of the overlay, so an overlay-only scan would miss the
    # sidecar entirely and this assertion would be vacuous.
    leaked = [
        p
        for p in tmp_path.rglob("*")
        if p.is_file() and "s3cr3t" in p.read_text(encoding="utf-8", errors="replace")
    ]
    # The agent spec the test itself authored legitimately holds the value.
    leaked = [p for p in leaked if p != source_dir / "test-agent.json"]
    assert not leaked, f"credentials left on disk after failed protection: {leaked}"

    # And the stub must not be pointed at a sidecar we failed to protect.
    assert "--env-file" not in _overlay_stub_args(overlay_dir)


def test_stub_fingerprint_is_the_module_on_the_launch_line(tmp_path: Path) -> None:
    """``STUB_MODULE`` is both what the rewriter launches and what Sessions matches stubs by.

    The stub counters match by cmdline substring; a drifted copy silently reports zero.
    """
    from kiro_crew import subagent
    from kiro_crew.dashboard import session_memory
    from kiro_crew.mcp_gateway import STUB_MODULE, rewriter

    source_dir = tmp_path / "agents"
    overlay_dir = tmp_path / "overlay"
    source_dir.mkdir(parents=True, exist_ok=True)
    # No ``env`` block: an env-declaring server is declassified from pooling
    # unless forwarding is enabled, and this test is about the launch line.
    (source_dir / "test-agent.json").write_text(
        json.dumps(
            {
                "name": "test-agent",
                "tools": ["*"],
                "mcpServers": {"myserver": {"command": sys.executable, "args": ["hello"]}},
            }
        ),
        encoding="utf-8",
    )
    rewriter.rewrite_agents(
        source_dir=source_dir,
        overlay_dir=overlay_dir,
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "wd",
        sandbox_mode="off",
        approval_mode="auto",
        stub_servers=frozenset(["myserver"]),
    )
    args = _overlay_stub_args(overlay_dir)
    assert STUB_MODULE in args, f"launch line lost the stub module: {args}"
    # Both cmdline matchers must be that same string, not a private copy.
    assert session_memory._STUB_MARKER == STUB_MODULE
    assert subagent.STUB_MODULE == STUB_MODULE


# -- Env-var placeholder expansion (parity with kiro-cli's MCP expander) --
#
# When the broker is active, kiro-cli spawns the stub rather than the real
# stdio server, so kiro-cli's own ${env:VAR}/${VAR} expansion never runs over
# the declared env. The rewriter must resolve placeholders itself before
# writing the sidecar the brokered backend is spawned from, or the server gets
# the literal placeholder string.


def test_expand_env_placeholders_resolves_both_forms(monkeypatch) -> None:
    monkeypatch.setenv("MYVAR", "resolved-value")
    assert _expand_env_placeholders("${MYVAR}") == "resolved-value"
    assert _expand_env_placeholders("${env:MYVAR}") == "resolved-value"
    assert (
        _expand_env_placeholders("Bearer ${env:MYVAR} / ${MYVAR}")
        == "Bearer resolved-value / resolved-value"
    )


def test_expand_env_placeholders_unresolved_stays_literal_without_prefix(monkeypatch) -> None:
    """An unresolved reference is left literal, and the optional ``env:`` prefix
    is dropped on the miss -- matching kiro-cli's fallback."""
    monkeypatch.delenv("NOPE", raising=False)
    assert _expand_env_placeholders("${NOPE}") == "${NOPE}"
    assert _expand_env_placeholders("${env:NOPE}") == "${NOPE}"


def test_expand_env_unresolved_placeholder_is_warned_by_name(monkeypatch, caplog) -> None:
    """An unset placeholder is logged, escaped, with its name and server; no value is."""
    import logging

    monkeypatch.delenv("NOPE", raising=False)
    monkeypatch.setenv("MYVAR", "resolved-value")
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.rewriter"):
        out = _expand_env_map({"A": "${env:NOPE}", "B": "${MYVAR}", "C": "${X\nY}"}, server="srv")
    assert out == {"A": "${NOPE}", "B": "resolved-value", "C": "${X\nY}"}
    msgs = [r.getMessage() for r in caplog.records if "is unset" in r.getMessage()]
    assert len(msgs) == 2 and not any("\n" in m for m in msgs)
    assert "'NOPE'" in msgs[0] and "'srv'" in msgs[0]
    assert "resolved-value" not in caplog.text


def test_expand_env_placeholders_empty_value_is_substituted(monkeypatch) -> None:
    """An env var set to empty resolves to empty (kiro-cli parity: std::env::var
    returns Ok("") not a miss)."""
    monkeypatch.setenv("EMPTY", "")
    assert _expand_env_placeholders("${EMPTY}") == ""


def test_expand_env_map_expands_values_only(monkeypatch) -> None:
    monkeypatch.setenv("TOK", "abc123")
    out = _expand_env_map({"AUTH": "${env:TOK}", "PLAIN": "keep", "NUM": 5})
    assert out == {"AUTH": "abc123", "PLAIN": "keep", "NUM": 5}
    # Keys are never treated as placeholders.
    assert _expand_env_map({"${env:TOK}": "v"}) == {"${env:TOK}": "v"}


def test_rewriter_writes_resolved_env_to_sidecar(tmp_path: Path, monkeypatch) -> None:
    """With forwarding on, ${env:VAR} is resolved into the 0600 sidecar; misses stay literal.

    This is the only path that writes an env sidecar; otherwise kiro-cli launches the
    server and expands the env itself."""
    monkeypatch.setenv("MYVAR", "s3cr3t-token")
    monkeypatch.delenv("MISSING", raising=False)
    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {
            "srv": {
                "command": sys.executable,
                "env": {"AUTH": "${env:MYVAR}", "OTHER": "${MISSING}"},
            },
        },
    }
    _rewrite(spec, tmp_path, stub_servers=frozenset({"srv"}), forward_env=True)

    sidecar = env_sidecar_dir_for_stubs(tmp_path / "stubs") / env_sidecar_name("agent-a", "srv")
    written = json.loads(sidecar.read_text(encoding="utf-8"))
    assert written["AUTH"] == "s3cr3t-token"  # resolved
    assert written["OTHER"] == "${MISSING}"  # unresolved stays literal


def _configure_agent_env(monkeypatch, mapping: dict[str, str]) -> None:
    """Serve *mapping* as the configured ``agent.env``."""
    from types import SimpleNamespace

    loaded = SimpleNamespace(agent=SimpleNamespace(env=dict(mapping)))
    monkeypatch.setattr(
        "kiro_crew.config.KiroCrewConfig.load", staticmethod(lambda: loaded), raising=True
    )


def test_the_sidecar_resolves_a_variable_set_only_in_agent_env(tmp_path: Path, monkeypatch) -> None:
    """kiro-cli fills ``${VAR}`` from its child env, which ``agent.env`` feeds; so does the sidecar.

    A secret-named ``agent.env`` key stays a literal, as it does from ``os.environ``.
    """
    monkeypatch.delenv("KC33089_URL", raising=False)
    monkeypatch.delenv("OAUTH_KC33089", raising=False)
    _configure_agent_env(
        monkeypatch, {"KC33089_URL": "https://jira.example/rest", "OAUTH_KC33089": "k-1"}
    )
    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {
            "srv": {
                "command": sys.executable,
                "env": {"BASE": "${KC33089_URL}", "KEY": "${env:OAUTH_KC33089}"},
            },
        },
    }
    _rewrite(spec, tmp_path, stub_servers=frozenset({"srv"}), forward_env=True)

    sidecar = env_sidecar_dir_for_stubs(tmp_path / "stubs") / env_sidecar_name("agent-a", "srv")
    written = json.loads(sidecar.read_text(encoding="utf-8"))
    assert written["BASE"] == "https://jira.example/rest"
    assert written["KEY"] == "${OAUTH_KC33089}"
    assert "k-1" not in sidecar.read_text(encoding="utf-8")


def test_agent_env_wins_over_the_gateway_env_as_in_the_kiro_cli_child(monkeypatch) -> None:
    monkeypatch.setenv("KC33089_URL", "https://gateway.example")
    _configure_agent_env(monkeypatch, {"KC33089_URL": "https://agent-env.example"})
    assert _expand_env_placeholders("${KC33089_URL}") == "https://agent-env.example"


def test_two_agents_declaring_one_server_alike_share_its_sidecar(
    tmp_path: Path, monkeypatch
) -> None:
    """Identical declarations get SEPARATE sidecars holding IDENTICAL bytes.

    The file holds the full env, secrets included, and is read unfiltered for a private
    backend, so one file per declaration keeps one agent's credentials from another.
    """
    monkeypatch.setenv("MYVAR", "s3cr3t-token")
    paths = []
    for agent in ("gpu-dev", "kirocrew"):
        spec = {
            "name": agent,
            "tools": ["*"],
            "mcpServers": {
                "srv": {"command": sys.executable, "env": {"AUTH": "${env:MYVAR}"}},
            },
        }
        entry, _ = _rewrite(spec, tmp_path, stub_servers=frozenset({"srv"}), forward_env=True)
        flags = expand_stub_flags(entry["mcpServers"]["srv"]["args"])
        paths.append(flags[flags.index("--env-file") + 1])
    assert paths[0] != paths[1], "two agents' declarations landed on one file name"
    both = [json.loads(Path(p).read_text(encoding="utf-8")) for p in paths]
    assert both[0] == both[1] == {"AUTH": "s3cr3t-token"}


def test_a_rotating_secret_alone_still_splits_the_sidecars(tmp_path: Path, monkeypatch) -> None:
    """Two agents differing only in ``OAUTH_TOKEN`` keep separate sidecars.

    ``effective_env_hash`` excludes ``OAUTH``-prefixed keys, so a hash-only name would
    put both on one file and hand one agent's token to the other's backend.

    ``pooling_enabled=False`` is what makes this reachable: with pooling on, a
    secret-declaring server is left unwrapped and no sidecar carries a secret.
    """
    seen = {}
    for agent, token in (("gpu-dev", "token-a"), ("kirocrew", "token-b")):
        spec = {
            "name": agent,
            "tools": ["*"],
            "mcpServers": {
                "srv": {
                    "command": sys.executable,
                    "env": {"TOOL": "on", "OAUTH_TOKEN": token},
                },
            },
        }
        entry, _ = _rewrite(
            spec,
            tmp_path,
            stub_servers=frozenset({"srv"}),
            pooling_enabled=False,
            forward_env=True,
        )
        flags = expand_stub_flags(entry["mcpServers"]["srv"]["args"])
        seen[agent] = Path(flags[flags.index("--env-file") + 1])
    # Premise: the pool dimension really cannot tell these two apart.
    assert hash_effective_env({"TOOL": "on", "OAUTH_TOKEN": "token-a"}) == hash_effective_env(
        {"TOOL": "on", "OAUTH_TOKEN": "token-b"}
    )
    assert seen["gpu-dev"] != seen["kirocrew"]
    assert json.loads(seen["gpu-dev"].read_text(encoding="utf-8"))["OAUTH_TOKEN"] == "token-a"
    assert json.loads(seen["kirocrew"].read_text(encoding="utf-8"))["OAUTH_TOKEN"] == "token-b"


@pytest.mark.parametrize(
    "var",
    [
        # One representative per filter the source view composes:
        "AWS_SECRET_ACCESS_KEY",  # hashing.is_secret_env_key (ENV_SCRUB_PREFIXES)
        "AWS_ACCESS_KEY_ID",  # manager.is_credential_env_key
        "SSH_AUTH_SOCK",  # manager.is_credential_env_key (sandbox set)
        "SLACK_BOT_TOKEN",  # sandbox.scrub_agent_denied_env (channel tokens)
    ],
)
def test_expand_env_refuses_credential_source_names(monkeypatch, var) -> None:
    """A credential value cannot be smuggled under a benign declared key.

    Agent specs are agent-writable, so ``{"TOKEN": "${env:AWS_SECRET_...}"}``
    would carry a secret VALUE past the key-name forwarding filters into a
    pooled backend. A protected source name is a miss: the literal stays,
    exactly as if the variable were unset.
    """
    monkeypatch.setenv(var, "real-secret-value")
    assert _expand_env_placeholders(f"${{env:{var}}}") == f"${{{var}}}"
    out = _expand_env_map({"TOKEN": f"${{env:{var}}}"})
    assert out == {"TOKEN": f"${{{var}}}"}
    assert "real-secret-value" not in json.dumps(out)


def test_placeholder_source_env_mirrors_the_forwarder_filters(monkeypatch) -> None:
    """Pins the composition: the dereference view drops exactly the names the
    declared-key filters would refuse plus the channel-credential scrub, and
    keeps everything else. Guards against the two sides drifting apart."""
    monkeypatch.setenv("PLAIN_VAR", "ok")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "s")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "t")
    view = rewriter._placeholder_source_env()
    assert view["PLAIN_VAR"] == "ok"
    for name in view:
        assert not is_secret_env_key(name)
        assert not is_credential_env_key(name)
    assert "SLACK_BOT_TOKEN" not in view
    assert view == scrub_agent_denied_env(
        {
            k: v
            for k, v in os.environ.items()
            if not (is_secret_env_key(k) or is_credential_env_key(k))
        }
    )


# ── cmd.exe-safe launch argv (Windows cmd.exe quote-stripping) ──
#
# kiro-cli spawns MCP entries on Windows through ``cmd.exe /C``, which strips the outer
# quotes once a line holds more than two, so a quoted ``Program Files`` interpreter
# becomes ``C:\Program``. Stub flags ride in the base64url envelope, so only ``command``
# needs a metacharacter-free spelling (the 8.3 short form, when it has none).


@pytest.fixture(autouse=True)
def _fresh_cmd_safe_state():
    """Reset the per-element residual-hazard warning latch between tests."""
    rewriter._reset_cmd_unsafe_warnings()
    yield
    rewriter._reset_cmd_unsafe_warnings()


def _program_files_interpreter(tmp_path: Path) -> str:
    """A real executable whose path sits under a directory with a space."""
    exe_dir = tmp_path / "Program Files" / "Kiro Crew"
    exe_dir.mkdir(parents=True)
    exe = exe_dir / "python"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    return str(exe)


def test_wrapped_argv_is_cmd_safe_under_a_spaced_interpreter_path(
    tmp_path: Path, monkeypatch
) -> None:
    """Every element of a wrapped entry's launch argv is free of cmd.exe
    metacharacters when a short form exists for the interpreter path."""
    exe = _program_files_interpreter(tmp_path)
    # A clean short form, whatever the temp root holds. One that keeps a cmd
    # metacharacter is test_short_form_still_unsafe_falls_back_to_the_original.
    short = "C:\\PROGRA~1\\KIROCR~1\\python.exe"
    monkeypatch.setattr(sys, "executable", exe)
    monkeypatch.setattr("kiro_crew.mcp_gateway.rewriter.platform_compat.IS_WINDOWS", True)
    monkeypatch.setattr("kiro_crew.platform_compat.short_path_name", lambda p: short)

    spec = {"name": "agent-a", "tools": ["*"], "mcpServers": {"svc": {"command": exe}}}
    new_spec, wrapped = _rewrite(spec, tmp_path, stub_servers=frozenset({"svc"}))
    entry = new_spec["mcpServers"]["svc"]

    assert wrapped == 1
    for element in (entry["command"], *entry["args"]):
        assert not rewriter._CMD_UNSAFE.intersection(element), element
    assert entry["command"] == short


def test_wrapped_command_kept_and_warned_when_no_short_form_exists(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    """8.3 generation can be disabled per volume: the original path is kept
    (same file, still launchable by non-cmd spawners) and the residual hazard
    is logged ONCE with the remedy, so the failure is diagnosable instead of
    silent and a fleet of wrapped servers does not bury the diagnosis."""
    import logging

    exe = _program_files_interpreter(tmp_path)
    monkeypatch.setattr(sys, "executable", exe)
    monkeypatch.setattr("kiro_crew.mcp_gateway.rewriter.platform_compat.IS_WINDOWS", True)
    monkeypatch.setattr("kiro_crew.platform_compat.short_path_name", lambda p: "")

    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {"svc": {"command": exe}, "svc2": {"command": exe}},
    }
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.rewriter"):
        new_spec, wrapped = _rewrite(spec, tmp_path, stub_servers=frozenset({"svc", "svc2"}))

    assert wrapped == 2
    for name in ("svc", "svc2"):
        # original preserved, never a broken form
        assert new_spec["mcpServers"][name]["command"] == exe
    residual = [r.getMessage() for r in caplog.records if "metacharacter" in r.getMessage()]
    # Once per distinct hazardous element, not once per wrapped server -- and
    # the line names the remedy, not just the measurement.
    assert len(residual) == 1, residual
    assert "8.3" in residual[0]


def test_short_form_still_unsafe_falls_back_to_the_original(monkeypatch) -> None:
    """A short form that itself carries a metacharacter is not an improvement;
    the original spelling is kept for the guard to report."""
    monkeypatch.setattr("kiro_crew.mcp_gateway.rewriter.platform_compat.IS_WINDOWS", True)
    monkeypatch.setattr(
        "kiro_crew.platform_compat.short_path_name", lambda p: r"C:\PROGRA%1\py.exe"
    )
    original = r"C:\Program Files\py.exe"
    assert rewriter._cmd_safe_command(original) == original


def test_cmd_safe_command_reresolves_short_form_on_every_call(monkeypatch) -> None:
    """A removed 8.3 alias cannot remain cached across broker rewrites."""
    original = r"C:\Program Files\py.exe"
    short_forms = iter((r"C:\PROGRA~1\py.exe", r"C:\PROGRA~2\py.exe"))
    calls: list[str] = []

    def _next_short_form(path: str) -> str:
        calls.append(path)
        return next(short_forms)

    monkeypatch.setattr("kiro_crew.mcp_gateway.rewriter.platform_compat.IS_WINDOWS", True)
    monkeypatch.setattr("kiro_crew.platform_compat.short_path_name", _next_short_form)

    assert rewriter._cmd_safe_command(original) == r"C:\PROGRA~1\py.exe"
    assert rewriter._cmd_safe_command(original) == r"C:\PROGRA~2\py.exe"
    assert calls == [original, original]


def test_parenthesised_path_is_normalised_too(monkeypatch) -> None:
    """``(`` and ``)`` are cmd.exe grouping characters and become live the
    moment quote-stripping unquotes the line -- ``C:\\Program Files (x86)\\``
    is the everyday spelling of this hazard."""
    monkeypatch.setattr("kiro_crew.mcp_gateway.rewriter.platform_compat.IS_WINDOWS", True)
    monkeypatch.setattr(
        "kiro_crew.platform_compat.short_path_name", lambda p: r"C:\PROGRA~2\py.exe"
    )
    assert rewriter._cmd_safe_command(r"C:\Program Files (x86)\py.exe") == r"C:\PROGRA~2\py.exe"
    assert rewriter._cmd_safe_command(r"C:\Kiro(dev)\py.exe") == r"C:\PROGRA~2\py.exe"


def test_delayed_expansion_path_is_normalised_too(monkeypatch) -> None:
    """``!NAME!`` spans are expanded when cmd.exe delayed expansion is enabled."""
    monkeypatch.setattr("kiro_crew.mcp_gateway.rewriter.platform_compat.IS_WINDOWS", True)
    monkeypatch.setattr("kiro_crew.platform_compat.short_path_name", lambda p: r"C:\TOOLS~1\py.exe")
    assert rewriter._cmd_safe_command(r"C:\Tools!beta\py.exe") == r"C:\TOOLS~1\py.exe"


def test_cmd_safe_command_is_inert_on_posix() -> None:
    """POSIX spawns never route through cmd.exe: a spaced path is untouched."""
    if rewriter.platform_compat.IS_WINDOWS:
        pytest.skip("POSIX-only behaviour")
    assert rewriter._cmd_safe_command("/opt/has space/python") == "/opt/has space/python"


def test_already_safe_command_is_returned_unchanged(monkeypatch) -> None:
    """A metacharacter-free path is never rewritten -- no API call, no churn in
    the overlay bytes (the rewrite fingerprint depends on them)."""
    monkeypatch.setattr("kiro_crew.mcp_gateway.rewriter.platform_compat.IS_WINDOWS", True)

    def _boom(path: str) -> str:
        raise AssertionError("short-path resolution must not run for safe paths")

    monkeypatch.setattr("kiro_crew.platform_compat.short_path_name", _boom)
    assert rewriter._cmd_safe_command(r"C:\Python312\python.exe") == r"C:\Python312\python.exe"


class _FakeKernel32:
    """``GetShortPathNameW`` with the documented two-call size protocol:
    call one (NULL buffer) answers the length INCLUDING the NUL, call two
    fills the buffer and answers the length EXCLUDING it."""

    def __init__(self, short: str | None, *, lie_on_second_call: bool = False):
        self._short = short
        self._lie = lie_on_second_call

    def GetShortPathNameW(self, path, buf, buflen):  # noqa: N802 - Win32 name
        if self._short is None:
            return 0
        if buf is None:
            return len(self._short) + 1
        if self._lie:
            return buflen  # "buffer too small": answer >= the size passed in
        buf.value = self._short
        return len(self._short)


def _fake_windll(kernel32: _FakeKernel32):
    def factory(name: str, **kwargs):
        assert name == "kernel32"
        assert kwargs.get("use_last_error") is True
        return kernel32

    return factory


def test_short_path_name_two_call_protocol(monkeypatch) -> None:
    """The buffer protocol runs on CI everywhere: a regression here would
    return '' on every Windows host and silently disable the launch fix."""
    import ctypes

    from kiro_crew import platform_compat

    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        _fake_windll(_FakeKernel32(r"C:\PROGRA~1\py.exe")),
        raising=False,
    )
    assert platform_compat.short_path_name(r"C:\Program Files\py.exe") == r"C:\PROGRA~1\py.exe"


def test_short_path_name_returns_empty_on_api_failure(monkeypatch) -> None:
    """A zero-length first answer (path missing, API error) is '' -- never a
    fabricated path, never an exception."""
    import ctypes

    from kiro_crew import platform_compat

    monkeypatch.setattr(ctypes, "WinDLL", _fake_windll(_FakeKernel32(None)), raising=False)
    assert platform_compat.short_path_name(r"C:\gone\py.exe") == ""


def test_short_path_name_returns_empty_when_buffer_reported_too_small(
    monkeypatch,
) -> None:
    """A second answer >= the allocated size means the result cannot be
    trusted (the path changed between calls): '' rather than a torn value."""
    import ctypes

    from kiro_crew import platform_compat

    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        _fake_windll(_FakeKernel32(r"C:\PROGRA~1\py.exe", lie_on_second_call=True)),
        raising=False,
    )
    assert platform_compat.short_path_name(r"C:\Program Files\py.exe") == ""


@pytest.mark.skipif(not rewriter.platform_compat.IS_WINDOWS, reason="Windows API")
def test_cmd_safe_command_contract_on_real_windows(tmp_path: Path) -> None:
    """On a real Windows kernel the result is either a metacharacter-free
    spelling of the same file, or the original unchanged (a volume without
    8.3 aliases may make GetShortPathNameW fail OR succeed with the long
    spelling; both must degrade to the original, never a broken form)."""
    spaced = tmp_path / "short name probe"
    spaced.mkdir()
    target = spaced / "probe.txt"
    target.write_text("x")
    got = rewriter._cmd_safe_command(str(target))
    if got != str(target):
        assert os.path.exists(got)
        assert not rewriter._CMD_UNSAFE.intersection(got)


def _unencoded_json_reads(source: str) -> list[int]:
    """Line numbers of ``json.loads(<path>.read_text(...))`` with no encoding."""
    import ast

    found: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        if ast.unparse(node.func) not in ("json.loads", "json.load"):
            continue
        if not node.args:
            continue
        inner = node.args[0]
        if not isinstance(inner, ast.Call):
            continue
        if not ast.unparse(inner.func).endswith(".read_text"):
            continue
        if not any(k.arg == "encoding" for k in inner.keywords):
            found.append(inner.lineno)
    return found


# Parsers fed straight from ``read_text``: the stdlib pair plus the module's
# user-JSON reader used on the global settings file.
_JSON_TEXT_PARSERS = ("json.loads", "json.load", "loads_user_json", "loads_user_jsonc")

# An ``except`` naming any of these catches ``UnicodeDecodeError``.
_CATCHES_DECODE_ERROR = frozenset(
    {"UnicodeDecodeError", "UnicodeError", "ValueError", "Exception", "BaseException"}
)


def _json_text_reads(source: str) -> list[tuple[int, bool]]:
    """``(line, guarded)`` for each JSON parse of a ``<path>.read_text(...)``.

    ``guarded`` is True when the call sits in the body of some enclosing
    ``try`` whose handlers catch ``UnicodeDecodeError`` (by name or through a
    base class). A handler or ``finally`` block does not count as guarded.
    """
    import ast

    tree = ast.parse(source)
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent

    def _catches(handler: ast.ExceptHandler) -> bool:
        if handler.type is None:
            return True
        types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
        return any(ast.unparse(t).rsplit(".", 1)[-1] in _CATCHES_DECODE_ERROR for t in types)

    def _guarded(node: ast.AST) -> bool:
        child, parent = node, parents.get(node)
        while parent is not None:
            if isinstance(parent, ast.Try) and child in parent.body:
                if any(_catches(h) for h in parent.handlers):
                    return True
            child, parent = parent, parents.get(parent)
        return False

    found: list[tuple[int, bool]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        if ast.unparse(node.func) not in _JSON_TEXT_PARSERS:
            continue
        inner = node.args[0]
        if isinstance(inner, ast.NamedExpr):
            inner = inner.value
        if not isinstance(inner, ast.Call):
            continue
        if not ast.unparse(inner.func).endswith(".read_text"):
            continue
        found.append((inner.lineno, _guarded(node)))
    return sorted(found)


class TestRewriterDecodesJsonAsUtf8:
    """Agent specs and the settings file are decoded as UTF-8, not the host code page.

    A code-page decode either raises ``UnicodeDecodeError`` (a ``ValueError`` that
    neither except arm catches, so the whole pass aborts) or writes mojibake silently.
    """

    @staticmethod
    def _unrepresentable_char() -> str:
        """A character the host's text code page cannot encode, or ``""``.

        Picked against the live code page rather than hardcoded: which
        characters survive depends on the host (cp1252 cannot take the CJK
        one, cp950 cannot take the accented one), and a UTF-8 host encodes
        every candidate -- the case with no divergence to show.
        """
        import locale

        code_page = locale.getpreferredencoding(False)
        for candidate in ("張", "é", "Ж", "क"):
            try:
                candidate.encode(code_page)
            except UnicodeEncodeError:
                return candidate
        return ""

    def test_agent_spec_round_trips_a_character_outside_the_code_page(self, tmp_path: Path) -> None:
        import locale

        from kiro_crew.mcp_gateway.rewriter import rewrite_agents

        needle = self._unrepresentable_char()
        if not needle:
            pytest.skip("this host's code page encodes every probe character")
        # Guard the guard: a representable needle passes against a code-page
        # decode too, which would make this test prove nothing.
        with pytest.raises(UnicodeEncodeError):
            needle.encode(locale.getpreferredencoding(False))

        source_dir = tmp_path / "agents"
        source_dir.mkdir()
        spec = {
            "name": f"agent-{needle}",
            "mcpServers": {
                "myserver": {
                    "command": sys.executable,
                    "args": [f"kirocrew-{needle}-arg"],
                    "poolable": True,
                }
            },
        }
        # Written the way an editor or the Kiro IDE writes it: UTF-8 bytes,
        # non-ASCII literal rather than escaped.
        (source_dir / "agent.json").write_text(
            json.dumps(spec, indent=2, ensure_ascii=False), encoding="utf-8"
        )

        overlay_dir = tmp_path / "overlay"
        rewrite_agents(
            source_dir=source_dir,
            overlay_dir=overlay_dir,
            socket_path=tmp_path / "gw.sock",
            work_dir=tmp_path / "wd",
            sandbox_mode="auto",
            approval_mode="interactive",
            stub_servers=frozenset(["myserver"]),
        )

        overlay = overlay_dir / "agent.json"
        assert overlay.is_file(), "the agent produced no overlay at all"
        # Compare decoded VALUES, not raw bytes: the overlay writer escapes
        # non-ASCII, so the literal character is absent from the file text
        # whether or not the source decoded correctly.
        written = json.dumps(json.loads(overlay.read_text(encoding="utf-8")), ensure_ascii=False)
        assert needle in written, (
            "the overlay lost a character the source spec carried, so the "
            "source was decoded as the host code page instead of UTF-8"
        )

    def test_undecodable_agent_spec_skips_only_that_agent(self, tmp_path: Path) -> None:
        """Bytes that are not valid UTF-8 skip only that agent.

        The ``UnicodeDecodeError`` is a ``ValueError``; unhandled it would abort the pass
        for every other agent. Runs on every platform: the bytes are invalid UTF-8.
        """
        from kiro_crew.mcp_gateway.rewriter import rewrite_agents

        source_dir = tmp_path / "agents"
        source_dir.mkdir()
        good = {
            "name": "healthy",
            "mcpServers": {"myserver": {"command": sys.executable, "poolable": True}},
        }
        (source_dir / "healthy.json").write_text(json.dumps(good), encoding="utf-8")
        # 0x81 is a continuation byte with no lead byte: invalid UTF-8 anywhere.
        (source_dir / "corrupt.json").write_bytes(b'{"name": "\x81\x81", "mcpServers": {}}')

        overlay_dir = tmp_path / "overlay"
        rewrite_agents(
            source_dir=source_dir,
            overlay_dir=overlay_dir,
            socket_path=tmp_path / "gw.sock",
            work_dir=tmp_path / "wd",
            sandbox_mode="auto",
            approval_mode="interactive",
            stub_servers=frozenset(["myserver"]),
        )

        assert (overlay_dir / "healthy.json").is_file(), (
            "one undecodable spec took down the whole rewrite pass; the healthy "
            "agent beside it got no overlay"
        )

    def test_every_json_read_pins_utf8(self) -> None:
        """A ratchet, because the defect is one omitted keyword and reads clean.

        The behavioural test passes either way on a UTF-8 runner; this scan fails on
        every platform and also covers the settings-file read.
        """
        import importlib

        from kiro_crew.mcp_gateway import rewriter as rw

        # The facade joined with its owners, which hold most of the reads.
        source = "".join(
            Path(importlib.import_module(name).__file__ or "").read_text(encoding="utf-8")
            for name in (rw.__name__, *rw._REWRITER_OWNERS)
        )
        offenders = _unencoded_json_reads(source)
        assert offenders == [], (
            "rewriter.py decodes JSON with the host code page at line(s) "
            f"{offenders}; pass encoding='utf-8' -- these files are UTF-8 "
            "JSON written by an editor, the Kiro IDE, or this module itself"
        )

    def test_the_ratchet_can_actually_fail(self) -> None:
        """A scan that matches nothing passes for the wrong reason."""
        assert _unencoded_json_reads(
            "import json\nfrom pathlib import Path\nx = json.loads(Path('a').read_text())\n"
        ) == [3]
        assert (
            _unencoded_json_reads(
                "import json\nfrom pathlib import Path\n"
                "x = json.loads(Path('a').read_text(encoding='utf-8'))\n"
            )
            == []
        )

    def test_every_json_read_catches_a_decode_error(self) -> None:
        """Every JSON read of a file sits under an except that catches ``UnicodeDecodeError``.

        A ``(OSError, json.JSONDecodeError)`` tuple lets it through, and no behaviour test
        reaches these arms, so this scan is the only guard.
        """
        import importlib

        from kiro_crew.mcp_gateway import rewriter as rw

        # The facade joined with its owners, which hold most of the reads.
        source = "".join(
            Path(importlib.import_module(name).__file__ or "").read_text(encoding="utf-8")
            for name in (rw.__name__, *rw._REWRITER_OWNERS)
        )
        reads = _json_text_reads(source)
        assert len(reads) >= 3, (
            f"the scan found only {reads}; rewriter.py has at least three "
            "JSON reads of a file, so the matcher has stopped seeing them"
        )
        unguarded = [line for line, guarded in reads if not guarded]
        assert unguarded == [], (
            "rewriter.py parses JSON from read_text at line(s) "
            f"{unguarded} with no enclosing except that catches "
            "UnicodeDecodeError; one non-UTF-8 file would then abort the "
            "rewrite pass instead of being skipped"
        )

    def test_the_decode_error_ratchet_can_actually_fail(self) -> None:
        """Each shape the scan must reject, and each it must accept."""
        head = "import json\nfrom pathlib import Path\n"
        read = "    x = json.loads(Path('a').read_text(encoding='utf-8'))\n"

        def scan(body: str) -> list[tuple[int, bool]]:
            return _json_text_reads(head + body)

        assert scan("x = json.loads(Path('a').read_text(encoding='utf-8'))\n") == [(3, False)]
        assert scan("try:\n" + read + "except (OSError, json.JSONDecodeError):\n    pass\n") == [
            (4, False)
        ]
        assert scan("try:\n    pass\nexcept OSError:\n" + read) == [
            (6, False)
        ], "a read inside the handler is not guarded by it"
        assert scan(
            "try:\n"
            + read
            + "except (OSError, json.JSONDecodeError, UnicodeDecodeError):\n    pass\n"
        ) == [(4, True)]
        assert scan("try:\n" + read + "except Exception:\n    pass\n") == [(4, True)]
        assert scan(
            "try:\n    try:\n    " + read + "    except OSError:\n        pass\n"
            "except ValueError:\n    pass\n"
        ) == [(5, True)], "an outer try that catches it still guards the read"
        assert scan(
            "try:\n    y = loads_user_json(Path('a').read_text(encoding='utf-8'))\n"
            "except OSError:\n    pass\n"
        ) == [(4, False)]

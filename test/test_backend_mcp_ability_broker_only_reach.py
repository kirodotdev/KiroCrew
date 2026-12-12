"""pi's card and doctor row must say a tool-off there costs the whole server.

A ``broker-only`` harness (pi) has no per-tool deny channel, so the launch
withholds every server one of whose tools is switched off -- Crew's own
``kirocrew-core`` included (``acp.client_mcp_array._broker_only_spec_mounts``).
That is the whole-server reach the ability card exists to declare before a
session runs, and the card must declare it for pi as it does for goose.

The declaration changes no mount: the member-mount row below drives the real
resolver and pins that a narrowed member server stays withheld on pi.
"""

from __future__ import annotations

import json
import logging
import re
from types import SimpleNamespace

import pytest
import test_member_mount_deepseek as deepseek_mount

import kiro_crew.validation  # noqa: F401 - break the legacy import cycle first
from kiro_crew.acp import client_mcp_array
from kiro_crew.agent_sdk import backend_mcp_ability as mcp_mod
from kiro_crew.agent_sdk.backends import ACP_BACKEND_PI
from kiro_crew.members import MEMBER_DISPATCH_SERVER, MEMBER_PANEL_SERVER
from kiro_crew.providers.mirrors import (
    MIRRORS,
    PROJECTIONS,
    McpProjection,
    PerToolDeny,
    ProjectionKind,
)

# The deepseek module's spec-on-disk fixture and minimal client: pi's resolver is the
# same mirror-less branch.
agents_dir = deepseek_mount.agents_dir
_client = deepseek_mount._client
_names = deepseek_mount._names


def _pi_mounts(disabled_tools: frozenset) -> set[str]:
    """The names pi's launch hands the gate extension for this projection."""
    client = SimpleNamespace(_session_key="", _channel_id="", _stub_session_token="")
    projection = SimpleNamespace(
        servers=[
            {"name": "kirocrew-core", "command": "kirocrew", "args": ["mcp", "core"], "env": {}},
            {"name": "probe-server", "command": "probe-mcp", "args": [], "env": {}},
        ],
        disabled_tools=disabled_tools,
    )
    out = client_mcp_array._broker_only_spec_mounts(client, projection)  # type: ignore[arg-type]
    return {str(e.get("name")) for e in out}


def test_pi_withholds_a_narrowed_server_whole_control_plane_included() -> None:
    """The behaviour the card describes, driven on the real launch code."""
    assert _pi_mounts(frozenset()) == {"kirocrew-core", "probe-server"}
    assert _pi_mounts(frozenset({("probe-server", "delete_all")})) == {"kirocrew-core"}
    assert _pi_mounts(frozenset({("kirocrew-core", "spawn_run")})) == {"probe-server"}


def test_pi_card_declares_the_whole_server_reach_it_has() -> None:
    """The card reads the same reach the launch above enacts."""
    ability = mcp_mod.ability_for(ACP_BACKEND_PI)
    assert ability.per_tool_deny == PerToolDeny.WHOLE_SERVER.value
    assert ability.costs_whole_server is True
    assert ability.costs_control_plane is True
    payload = mcp_mod.ability_payload(ACP_BACKEND_PI)
    assert payload["per_tool_deny"] == "whole-server"
    assert payload["costs_whole_server"] is True
    assert payload["spared_servers"] == []


def test_every_harness_that_narrows_by_withholding_declares_a_reach() -> None:
    """A mirror and a broker-only harness both narrow the array; neither may stay silent."""
    for backend, declared in PROJECTIONS.items():
        if declared.kind in (ProjectionKind.MIRROR, ProjectionKind.BROKER_ONLY):
            assert mcp_mod.ability_for(backend).per_tool_deny, backend


def test_doctor_names_pi_among_the_harnesses_that_can_withhold_crews_own_servers(
    capsys,
) -> None:
    """The cross-harness caveat a chooser reads before switching to pi."""
    from kiro_crew import cli_doctor

    cli_doctor._doctor_backend_ability_cards(
        SimpleNamespace(agent=SimpleNamespace(acp_backend="claude"))
    )
    flat = " ".join(capsys.readouterr().out.split())
    named = re.search(r"On (.+?), switching a single MCP tool off", flat)
    assert named, flat
    listed = [name.strip() for name in named.group(1).split(",")]
    assert cli_doctor._backend_policy_label(ACP_BACKEND_PI) in listed, listed


def test_every_other_harness_card_reads_its_own_declaration() -> None:
    """Only the broker-only kind gains a reach; every other card is its record's own.

    A mirror's reach comes from its projection and its rulings from the mirror, and a
    ``native`` or ``external`` harness still declares none, so nothing beside pi moves.
    """
    for backend, declared in PROJECTIONS.items():
        if declared.kind is ProjectionKind.BROKER_ONLY:
            continue
        payload = mcp_mod.ability_payload(backend)
        reach = declared.per_tool_deny
        assert payload["per_tool_deny"] == (reach.value if reach else ""), backend
        assert mcp_mod._broker_only_dispositions(backend) == {}, backend
        if declared.kind is ProjectionKind.MIRROR:
            assert backend in MIRRORS, backend
        else:
            assert payload["ineffective"] == [], backend
            assert payload["costs_whole_server"] is False, backend


@pytest.mark.parametrize("reach", [None, PerToolDeny.PER_CALL, PerToolDeny.SETTINGS_FILE])
def test_a_broker_only_projection_declares_only_the_reach_its_launch_has(reach) -> None:
    """The launch has one way to narrow a broker-only array, so the record has one answer.

    A ``per-call`` or ``settings-file`` claim would tell the card that a narrowed server
    stays mounted, and saying nothing would put the silent card back.
    """
    with pytest.raises(ValueError, match="must declare per_tool_deny=whole-server"):
        McpProjection(
            kind=ProjectionKind.BROKER_ONLY,
            reason="a reason",
            tracking="docs/x.md#y",
            per_tool_deny=reach,
        )


def test_the_member_mount_reader_sees_the_reach_on_pi(agents_dir, tmp_path) -> None:
    """``_withhold_is_the_only_deny_channel`` reads the declaration, and pi's says so."""
    client = _client(tmp_path, deepseek_mount.MEMBER_KEY, backend=ACP_BACKEND_PI)
    assert client._withhold_is_the_only_deny_channel() is True


@pytest.mark.parametrize("kind", [ProjectionKind.NATIVE, ProjectionKind.EXTERNAL])
def test_a_native_or_external_projection_still_may_not_declare_a_reach(kind) -> None:
    extra = {"projection": "kiro_crew.acp.a_module", "tracking": "docs/x.md#y"}
    fields = extra if kind is ProjectionKind.EXTERNAL else {}
    with pytest.raises(ValueError, match="only meaningful for a mirror"):
        McpProjection(
            kind=kind, reason="a reason", per_tool_deny=PerToolDeny.WHOLE_SERVER, **fields
        )


def test_a_pi_member_mount_for_a_narrowed_server_stays_withheld(
    agents_dir, tmp_path, caplog
) -> None:
    """The one non-display reader of the reach gives pi's member mounts the same answer.

    Its one caller, ``_member_mount_withheld``, reaches that reader only after the
    unhonoured set has already withheld a narrowed server, so the member
    session-control server with a switched-off tool is withheld by that earlier check,
    whatever the declaration says, and the panel beside it still mounts.
    """
    client = _client(tmp_path, deepseek_mount.MEMBER_KEY, backend=ACP_BACKEND_PI)
    assert MEMBER_DISPATCH_SERVER in _names(client._resolve_session_mcp_servers())

    (tmp_path / "settings-mcp.json").write_text(
        json.dumps({"mcpServers": {MEMBER_DISPATCH_SERVER: {"disabledTools": ["a_tool"]}}}),
        encoding="utf-8",
    )
    client = _client(tmp_path, deepseek_mount.MEMBER_KEY, backend=ACP_BACKEND_PI)
    with caplog.at_level(logging.WARNING, logger=client_mcp_array.logger.name):
        names = _names(client._resolve_session_mcp_servers())
    assert MEMBER_DISPATCH_SERVER not in names, names
    assert MEMBER_PANEL_SERVER in names, names
    ours = [r.getMessage() for r in caplog.records if r.name == client_mcp_array.logger.name]
    assert any("could not put that restriction in force" in m for m in ours), ours

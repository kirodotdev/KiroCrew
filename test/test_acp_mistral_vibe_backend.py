"""The Mistral Vibe backend: vocabulary, the launch record, and the routing state.

Vibe is selectable with ``Routing.VERIFIED_SEEDED_SETTINGS``: Crew seeds
``VIBE_DEFAULT_AGENT=ask`` plus the auto-approve clamp variables
(``VIBE_ENABLE_AUTO_APPROVE``, ``VIBE_BYPASS_TOOL_PERMISSIONS``,
``VIBE_DISABLED_AGENTS``) into the child's environment -- a config layer Vibe
resolves ABOVE its user and project TOML files -- and reads the profile Vibe
resolved back off the ``modes`` block of the session-opening response before the
first prompt, refusing unless the current mode is ``ask`` AND the advertised mode
list is exactly ``ask``. Live captures on mistral-vibe 3.0.3
(``test/fixtures/acp_frames/mistral-vibe/routing-live.jsonl``) show a write asking and a
rejected write leaving no file even with ``bypass_tool_permissions = true`` in the
config file, while the same file without the seed auto-approved.

This file pins the vocabulary: the backend id, its memberships, its
``SelfServedLaunch`` record (binary ``vibe-acp``, no adapter package), its
selectability, and its absence from the capability sets it has no evidence for.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import acp_backends, platform_compat
from kiro_crew.acp.harness import process_adapter_for
from kiro_crew.acp.harness.mistral_vibe import MistralVibeLaunch
from kiro_crew.agent_sdk import backends as sdk_backends
from kiro_crew.agent_sdk import tool_gate as gate
from kiro_crew.agent_sdk.backends_launch import (
    ACP_BACKEND_NODE_ADAPTER_PACKAGES,
    ACP_BACKEND_PROCESS_NAMES,
    ACP_BACKENDS_INTERNAL_SANDBOX,
    ACP_BACKENDS_SELF_SERVED_ACP,
    launch_for,
)
from kiro_crew.agent_sdk.backends_mcp import (
    ACP_BACKENDS_MARKDOWN_AGENT_SPECS,
    ACP_BACKENDS_SESSION_MCP_ARRAY,
    ACP_BACKENDS_SPEC_SERVERS_OFF_WIRE,
    ACP_BACKENDS_USER_LEVEL_AGENT_SPECS_ONLY,
)
from kiro_crew.agent_sdk.backends_members import (
    ACP_BACKENDS_MEMBER_CAPABILITIES,
    ACP_BACKENDS_MEMBER_DISPATCH,
    ACP_BACKENDS_MEMBER_PANEL,
)
from kiro_crew.agent_sdk.backends_models import (
    ACP_BACKENDS_ADVERTISED_MODEL_SELECTION,
    ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION,
    ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION,
    effort_config_option_id,
)
from kiro_crew.agent_sdk.backends_routing import (
    ACP_BACKEND_ROUTING,
    ACP_BACKENDS_META_IDENTITY,
    Routing,
    permission_config_for,
    permission_setting_for,
    routing_for,
)
from kiro_crew.agent_sdk.backends_sessions import (
    ACP_BACKENDS_ACP_CLIENT_SPAWNABLE,
    ACP_BACKENDS_ACP_RUNTIME,
    ACP_BACKENDS_SESSION_EVICTION,
    ACP_BACKENDS_SESSION_SHARING,
)
from kiro_crew.agent_sdk.backends_turns import (
    ACP_BACKENDS_COMPACT,
    ACP_BACKENDS_CONTEXT_RECYCLE,
    ACP_BACKENDS_HARNESS_MANAGED_COMPACTION,
    ACP_BACKENDS_INLINE_COMPACTION,
    ACP_BACKENDS_KIRO_SLASH_COMMANDS,
    ACP_BACKENDS_STEER,
    ACP_BACKENDS_STEERING_REQUEST,
    ACP_BACKENDS_UNMARKED_COMPACTION_PAIR,
)

VIBE = acp_backends.ACP_BACKEND_MISTRAL_VIBE

#: This harness's launch record. The override variable, the binary and the argv
#: tail are read from here rather than from module constants, because the record is
#: where they are declared and a second spelling could drift from it.
_MISTRAL_VIBE_LAUNCH = launch_for(sdk_backends.ACP_BACKEND_MISTRAL_VIBE)


# ── Vocabulary ──


def test_mistral_vibe_is_a_known_backend() -> None:
    """Known gates the kwarg: an unrecognized value would silently spawn kiro-cli."""
    assert VIBE == "mistral-vibe"
    assert VIBE in sdk_backends.ACP_BACKENDS_KNOWN


def test_mistral_vibe_is_selectable_because_routing_is_verified() -> None:
    """VERIFIED_SEEDED_SETTINGS puts Vibe in the baseline selectable set.

    Selectability is a claim that a session's tool calls reach the host permission
    gate; the seed plus the session-response read-back establish it, so Vibe is in
    ``BASELINE_SELECTABLE_BACKENDS`` and survives a config load.
    """
    assert routing_for(VIBE) is Routing.VERIFIED_SEEDED_SETTINGS
    assert VIBE in sdk_backends.BASELINE_SELECTABLE_BACKENDS
    assert VIBE in sdk_backends.selectable_backends()


def test_register_selectable_backend_accepts_mistral_vibe_idempotently() -> None:
    """The one gate that makes a backend selectable accepts a verified routing."""
    before = sdk_backends.selectable_backends()
    sdk_backends.register_selectable_backend(VIBE)
    assert sdk_backends.selectable_backends() == before


def test_mistral_vibe_is_in_independent_setup() -> None:
    """First-run setup can complete without Kiro CLI for harnesses that launch independently."""
    assert VIBE in sdk_backends.ACP_BACKENDS_INDEPENDENT_SETUP


def test_mistral_vibe_carries_its_mcp_servers_on_the_session_array() -> None:
    """Membership here is what gives a Vibe session Crew's own tools.

    vibe-acp consumes the ``session/new`` ``mcpServers`` array itself (captured
    live on mistral-vibe 3.0.3: a stdio element was spawned and asked
    ``initialize``/``tools/list`` -- ``test/fixtures/acp_frames/mistral-vibe/routing-live.jsonl``),
    so the array is the channel and carries Crew's pooled broker stubs
    (``broker-only`` projection in ``providers/mirrors/registry.py``).
    """
    assert VIBE in ACP_BACKENDS_SESSION_MCP_ARRAY


def test_mistral_vibe_model_and_effort_ride_config_options() -> None:
    """The ``model`` and ``thinking`` selects advertised on ``session/new`` are the
    channels a model or effort switch travels down (captured on 3.0.3)."""
    assert VIBE in ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION
    assert VIBE in ACP_BACKENDS_ADVERTISED_MODEL_SELECTION
    assert VIBE in ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION
    assert effort_config_option_id(VIBE) == "thinking"


def test_mistral_vibe_is_acp_client_spawnable() -> None:
    """Vibe is launched one process per session by ``AcpClient``."""
    assert VIBE in ACP_BACKENDS_ACP_CLIENT_SPAWNABLE


def test_mistral_vibe_is_not_in_the_capability_sets_it_has_no_evidence_for() -> None:
    """Absence is a decision here, not an oversight, so it is pinned as one.

    Each of these would make a claim the wire does not support: a shared process,
    a steer method, an internal sandbox that would displace the credential mask,
    session sharing, or an effort channel. The compaction sets are NOT among them:
    the harness advertises ``compact`` (measured live, 3.1.0, on
    ``test/fixtures/acp_frames/mistral-vibe/compact-live.jsonl``), so those three
    memberships are pinned in the companion test.
    """
    assert VIBE not in ACP_BACKENDS_ACP_RUNTIME
    assert VIBE not in ACP_BACKENDS_STEER
    assert VIBE not in ACP_BACKENDS_STEERING_REQUEST
    assert VIBE not in ACP_BACKENDS_INTERNAL_SANDBOX
    assert VIBE not in ACP_BACKENDS_SESSION_SHARING
    assert VIBE not in ACP_BACKENDS_SESSION_EVICTION
    assert VIBE in ACP_BACKENDS_COMPACT
    assert VIBE in ACP_BACKENDS_INLINE_COMPACTION
    assert VIBE in ACP_BACKENDS_UNMARKED_COMPACTION_PAIR
    assert VIBE not in ACP_BACKENDS_HARNESS_MANAGED_COMPACTION
    assert VIBE not in ACP_BACKENDS_CONTEXT_RECYCLE
    assert VIBE not in ACP_BACKENDS_KIRO_SLASH_COMMANDS
    assert VIBE not in ACP_BACKENDS_MARKDOWN_AGENT_SPECS
    assert VIBE not in ACP_BACKENDS_USER_LEVEL_AGENT_SPECS_ONLY
    assert VIBE not in ACP_BACKENDS_SPEC_SERVERS_OFF_WIRE
    assert VIBE not in ACP_BACKENDS_MEMBER_CAPABILITIES
    assert VIBE not in ACP_BACKENDS_MEMBER_DISPATCH
    assert VIBE not in ACP_BACKENDS_MEMBER_PANEL
    assert VIBE not in ACP_BACKENDS_META_IDENTITY


# ── The launch record ──


def test_mistral_vibe_launch_record_names_the_binary_and_no_adapter() -> None:
    """``vibe-acp`` is the ACP server; no npm adapter is needed.

    The published Python package ``mistral-vibe`` ships the ``vibe-acp`` executable,
    which serves ACP (JSON-RPC 2.0 over stdin/stdout) directly.
    """
    assert _MISTRAL_VIBE_LAUNCH.binary == "vibe-acp"
    assert _MISTRAL_VIBE_LAUNCH.acp_args == ()
    assert _MISTRAL_VIBE_LAUNCH.bin_env_var == "MISTRAL_VIBE_ACP_BIN"
    assert _MISTRAL_VIBE_LAUNCH.protocol_version == 1
    assert _MISTRAL_VIBE_LAUNCH.label == "Mistral Vibe"


def test_mistral_vibe_install_command_is_pip_not_npm() -> None:
    """Vibe is a Python package; the install command reflects that."""
    assert (
        "pip" in _MISTRAL_VIBE_LAUNCH.install_command
        or "uv" in _MISTRAL_VIBE_LAUNCH.install_command
    )
    assert "npm" not in _MISTRAL_VIBE_LAUNCH.install_command


def test_mistral_vibe_missing_hint_names_the_python_install() -> None:
    """The hint tells the operator what to install: a Python package, not npm.

    The hint says "not an npm adapter" to steer the operator away from the wrong
    installer; the assertion checks the positive signal (pip/uv) rather than the
    absence of the word "npm", which appears in the corrective context.
    """
    assert "pip" in _MISTRAL_VIBE_LAUNCH.missing_hint or "uv" in _MISTRAL_VIBE_LAUNCH.missing_hint
    assert "python" in _MISTRAL_VIBE_LAUNCH.missing_hint.lower()


def test_mistral_vibe_is_self_served_acp() -> None:
    """Vibe serves ACP from its own binary; its whole launch is in the table."""
    assert VIBE in ACP_BACKENDS_SELF_SERVED_ACP


def test_mistral_vibe_process_name_is_the_binary() -> None:
    """The PID-file reclaim recognises a vibe-acp child by its argv0 basename."""
    assert ACP_BACKEND_PROCESS_NAMES[VIBE] == "vibe-acp"


def test_mistral_vibe_is_not_a_node_adapter() -> None:
    """Vibe is a Python binary, not a Node entry script."""
    assert VIBE not in ACP_BACKEND_NODE_ADAPTER_PACKAGES


# ── The harness adapter ──


def test_mistral_vibe_has_a_process_adapter() -> None:
    """``AcpClient`` launches one vibe-acp process per session through this adapter."""
    adapter = process_adapter_for(VIBE)
    assert adapter is not None
    assert isinstance(adapter, MistralVibeLaunch)
    assert adapter.backend == VIBE


def test_mistral_vibe_launch_backend_id_matches() -> None:
    """The adapter's backend id is the vocabulary constant, not a literal."""
    assert MistralVibeLaunch.backend == sdk_backends.ACP_BACKEND_MISTRAL_VIBE


# ── The routing state ──


def test_mistral_vibe_routing_is_verified_seeded_settings_not_absent() -> None:
    """The routing table names Vibe with the seeded-settings mechanism.

    A ``.get(backend, Routing.UNVERIFIED)`` read is deliberate: an id the table
    does not name fails closed rather than inheriting a neighbour's mechanism.
    Vibe IS named, with ``VERIFIED_SEEDED_SETTINGS``, so the session-response
    read-back runs for it.
    """
    assert VIBE in ACP_BACKEND_ROUTING
    assert ACP_BACKEND_ROUTING[VIBE] is Routing.VERIFIED_SEEDED_SETTINGS


def test_mistral_vibe_seeded_permission_setting_is_the_env_pair() -> None:
    """The primary seed is ``VIBE_DEFAULT_AGENT=ask``, an env var Vibe resolves above
    its config files; the read-back compares ``modes.currentModeId`` against it."""
    assert permission_setting_for(VIBE) == ("VIBE_DEFAULT_AGENT", "ask")
    assert permission_config_for(VIBE) == ("", "")


def test_mistral_vibe_is_in_enforced_routings() -> None:
    """VERIFIED_SEEDED_SETTINGS is in ENFORCED_ROUTINGS: a session whose read-back
    fails is refused, and the OS credential mask applies to the child."""
    assert routing_for(VIBE) in gate.ENFORCED_ROUTINGS
    assert gate.is_enforced(VIBE)


# ── The spawn seed ──


def test_mistral_vibe_spawn_seed_carries_the_clamp_variables() -> None:
    """The seed is four ``VIBE_*`` variables, the primary read from the routing
    table so the seed, the read-back and the refusal cannot drift apart."""
    from kiro_crew.acp.harness import mistral_vibe as mistral_vibe_mod

    seed = dict(mistral_vibe_mod._MISTRAL_VIBE_ROUTING_SEED_ENV)
    assert seed["VIBE_DEFAULT_AGENT"] == permission_setting_for(VIBE)[1]
    assert seed["VIBE_ENABLE_AUTO_APPROVE"] == "false"
    assert seed["VIBE_BYPASS_TOOL_PERMISSIONS"] == "false"
    assert "auto-approve" in seed["VIBE_DISABLED_AGENTS"]
    assert "accept-edits" in seed["VIBE_DISABLED_AGENTS"]
    assert sorted(mistral_vibe_mod.MISTRAL_VIBE_REQUIRED_MODE_IDS) == ["ask"]


# ── The read-back ──


def _vibe_client(backend: str = VIBE):
    """A minimal stand-in exposing the two attributes the verifier reads."""
    from unittest.mock import MagicMock

    client = MagicMock()
    client.backend = backend
    return client


def _session_resp(modes: object) -> dict:
    return {"sessionId": "s", "modes": modes}


def test_verify_mistral_vibe_session_mode_accepts_exactly_ask() -> None:
    """currentModeId=ask with availableModes exactly [ask] passes."""
    from kiro_crew.acp import client_mistral_vibe_session

    resp = _session_resp({"currentModeId": "ask", "availableModes": [{"id": "ask"}]})
    client_mistral_vibe_session._verify_session_mode(_vibe_client(), resp)


def test_verify_mistral_vibe_session_mode_refuses_a_non_ask_current_mode() -> None:
    """A restored/created session in auto-approve is refused before the first prompt."""
    from kiro_crew.acp import client_mistral_vibe_session
    from kiro_crew.acp.transport_errors import AcpToolGateUnroutable

    resp = _session_resp(
        {
            "currentModeId": "auto-approve",
            "availableModes": [{"id": "ask"}, {"id": "auto-approve"}],
        }
    )
    with pytest.raises(AcpToolGateUnroutable):
        client_mistral_vibe_session._verify_session_mode(_vibe_client(), resp)


def test_verify_mistral_vibe_session_mode_refuses_when_a_bypass_mode_is_still_advertised() -> None:
    """currentModeId=ask but accept-edits still available: the clamp did not take
    effect (a config source outranked the seed), so the session is refused."""
    from kiro_crew.acp import client_mistral_vibe_session
    from kiro_crew.acp.transport_errors import AcpToolGateUnroutable

    resp = _session_resp(
        {
            "currentModeId": "ask",
            "availableModes": [{"id": "ask"}, {"id": "accept-edits"}],
        }
    )
    with pytest.raises(AcpToolGateUnroutable):
        client_mistral_vibe_session._verify_session_mode(_vibe_client(), resp)


def test_verify_mistral_vibe_session_mode_refuses_an_omitted_modes_block() -> None:
    """No modes block at all is INDETERMINATE, not a pass."""
    from kiro_crew.acp import client_mistral_vibe_session
    from kiro_crew.acp.transport_errors import AcpToolGateUnroutable

    with pytest.raises(AcpToolGateUnroutable):
        client_mistral_vibe_session._verify_session_mode(_vibe_client(), {"sessionId": "s"})


def test_the_vibe_client_class_reads_back_the_session_mode() -> None:
    """The read-back rides the shared hook, not a vibe-only branch: the backend is
    in ``_SESSION_MODE_READ_BACK_BACKENDS`` and its client class fills the hook, so
    the session-open call sites and the mid-session tripwire both reach it, and the
    base hook stays a no-op for every other backend (harness-parity H5/H13)."""
    from kiro_crew.acp.client import AcpClient, MistralVibeAcpClient
    from kiro_crew.acp.client_class import _SESSION_MODE_READ_BACK_BACKENDS

    assert type(AcpClient(acp_backend=VIBE)) is MistralVibeAcpClient
    assert MistralVibeAcpClient._reads_back_session_mode is True
    assert VIBE in _SESSION_MODE_READ_BACK_BACKENDS
    assert AcpClient._reads_back_session_mode is False
    AcpClient._verify_session_mode(_vibe_client("goose"), {"sessionId": "s"})


# ── Capability set containment ──


def test_every_capability_set_is_a_subset_of_known_backends() -> None:
    """H8: every capability set is a subset of ACP_BACKENDS_KNOWN."""
    known = sdk_backends.ACP_BACKENDS_KNOWN
    for name in dir(sdk_backends):
        if not name.startswith("ACP_BACKENDS_"):
            continue
        value = getattr(sdk_backends, name)
        if isinstance(value, frozenset):
            assert value <= known, f"{name} has members outside ACP_BACKENDS_KNOWN: {value - known}"


def test_mistral_vibe_in_session_mcp_array_is_a_subset_of_known() -> None:
    """The session MCP array set contains Vibe and stays within known backends."""
    assert VIBE in ACP_BACKENDS_SESSION_MCP_ARRAY
    assert ACP_BACKENDS_SESSION_MCP_ARRAY <= sdk_backends.ACP_BACKENDS_KNOWN


def test_mistral_vibe_in_acp_client_spawnable_is_a_subset_of_known() -> None:
    """The client-spawnable set contains Vibe and stays within known backends."""
    assert VIBE in ACP_BACKENDS_ACP_CLIENT_SPAWNABLE
    assert ACP_BACKENDS_ACP_CLIENT_SPAWNABLE <= sdk_backends.ACP_BACKENDS_KNOWN


def test_mistral_vibe_in_independent_setup_is_a_subset_of_known() -> None:
    """The independent-setup set contains Vibe and stays within known backends."""
    assert VIBE in sdk_backends.ACP_BACKENDS_INDEPENDENT_SETUP
    assert sdk_backends.ACP_BACKENDS_INDEPENDENT_SETUP <= sdk_backends.ACP_BACKENDS_KNOWN


# ── Re-exports ──


def test_mistral_vibe_is_reexported_from_acp_backends_shim() -> None:
    """The shim re-exports the vocabulary so existing call sites keep working."""
    assert acp_backends.ACP_BACKEND_MISTRAL_VIBE == "mistral-vibe"


def test_mistral_vibe_is_reexported_from_acp_types() -> None:
    """``acp.types`` re-exports the vocabulary for existing importers."""
    import kiro_crew.acp.types as acp_types

    assert "ACP_BACKEND_MISTRAL_VIBE" in vars(acp_types)


def test_mistral_vibe_compaction_pair_is_classified() -> None:
    """The measured vibe pair is classified and the unmarked codex arm is not lenient.

    The capture is Live: a ``tool_call`` (``kind: other``, the start title), the
    completed update on the start's own ``toolCallId``, then ``end_turn``. The two
    prohibitions hold: no marker, no pass (an unmarked pass needs the pairing), and
    a FAILED update is read by nobody.
    """
    from kiro_crew.acp._dispatch_parts.adapter_signals import (
        parse_codex_compaction_update,
    )

    start = {
        "sessionUpdate": "tool_call",
        "toolCallId": "vibe-call-9",
        "kind": "other",
        "status": "in_progress",
        "title": "Compacting conversation history...",  # the wire literal, pinned
    }
    complete = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "vibe-call-9",
        "status": "completed",
    }
    assert parse_codex_compaction_update(start, None, allow_unmarked=False) is None
    assert parse_codex_compaction_update(start, None, allow_unmarked=True) == "started"
    # The terminal completes ONLY on the start's own id.
    assert (
        parse_codex_compaction_update(complete, "vibe-call-9", allow_unmarked=True) == "completed"
    )
    assert parse_codex_compaction_update(complete, None, allow_unmarked=True) is None
    assert parse_codex_compaction_update(complete, "vibe-call-8", allow_unmarked=True) is None
    # A failed update is read by nobody: the prompt errors instead.
    failed = {**complete, "status": "failed"}
    assert parse_codex_compaction_update(failed, "vibe-call-9", allow_unmarked=True) is None
    # An ordinary "other" call never reads as a compaction.
    ordinary = {**start, "title": "Compacting nothing"}
    assert parse_codex_compaction_update(ordinary, None, allow_unmarked=True) is None


# ── Tool identity on the wire: ``_meta.tool_name`` ──


def test_vibe_meta_tool_name_drives_the_classifier_and_the_name_cache() -> None:
    """A vibe tool_call frame states its tool flat in ``_meta.tool_name``
    (``write_file`` in ``routing-live.jsonl``); the classifier carries it as the
    trusted tool name and the name cache reads it, so the permission event's
    governance sees the real tool and not the prose title."""
    from kiro_crew.acp._dispatch import classify_tool_call, stated_harness_tool_name

    update = {
        "sessionUpdate": "tool_call",
        "toolCallId": "tool-call-1",
        "kind": "edit",
        "title": "Writing /work/probe.txt",
        "_meta": {"tool_name": "write_file", "effect_kind": "file_write"},
    }
    identity = classify_tool_call(update)
    assert identity.tool_name == "write_file"
    assert identity.tool_identity_trusted is True
    assert identity.is_shell is False
    assert stated_harness_tool_name(VIBE, update) == "write_file"


def test_vibe_meta_tool_name_is_not_read_from_prose_title() -> None:
    """The title is formatter prose ("Writing /work/probe.txt"); without
    ``_meta.tool_name`` a prose title is not a name and yields empty."""
    from kiro_crew.acp._dispatch import stated_harness_tool_name

    update = {
        "sessionUpdate": "tool_call",
        "toolCallId": "tool-call-2",
        "kind": "edit",
        "title": "Writing /work/probe.txt",
    }
    assert stated_harness_tool_name(VIBE, update) == ""


def test_vibe_mode_update_issue_names_only_a_mode_move() -> None:
    """The tripwire's shared reader, judged on vibe's routing row: a
    ``current_mode_update`` naming a non-ask mode is an issue; any other update,
    or one naming ``ask``, is a no-op."""
    from kiro_crew.acp.harness import _common

    assert _common.mode_update_issue({"sessionUpdate": "agent_message", "text": "hi"}, VIBE) == (
        "",
        "",
    )
    assert _common.mode_update_issue(
        {"sessionUpdate": "current_mode_update", "currentModeId": "ask"}, VIBE
    ) == ("", "ask")
    issue, observed = _common.mode_update_issue(
        {"sessionUpdate": "current_mode_update", "currentModeId": "auto-approve"}, VIBE
    )
    assert issue
    assert observed == "auto-approve"


def test_vibe_client_binds_the_mid_session_tripwire() -> None:
    """``MistralVibeAcpClient`` fills the third read-back hook too, so the
    mid-session mode tripwire reaches vibe exactly as it reaches goose."""
    from kiro_crew.acp import client_mistral_vibe, client_mistral_vibe_session

    assert client_mistral_vibe.MistralVibeAcpClient._reads_back_session_mode is True
    assert (
        client_mistral_vibe.MistralVibeAcpClient._tripwire_session_mode
        is client_mistral_vibe_session._tripwire_session_mode
    )


# ── OIDC credential handoff (mistral-vibe >= 3.1 deprecated the .env tokens) ──


def test_mistral_vibe_declares_both_credential_stores() -> None:
    """API-key mode (``~/.vibe/.env``) and OIDC mode (``~/.vibe/oidc_tokens.json``)
    are both on the read-gate floor and both spared for the child, so the agent's
    file tools cannot read the OIDC bundle while the sandboxed child can."""
    from kiro_crew.agent_sdk import host_auth

    declaration = host_auth.declaration_for(VIBE)
    assert ".vibe/.env" in declaration.credential_leaves
    assert ".vibe/oidc_tokens.json" in declaration.credential_leaves
    assert declaration.adapter_own_leaves == declaration.credential_leaves
    # The leaf is fenced for the agent's own tools, not only masked for the child.
    from kiro_crew.security.paths_lists import _SENSITIVE_HOME_DIRS

    assert ".vibe/oidc_tokens.json" in _SENSITIVE_HOME_DIRS


def test_mistral_vibe_signed_out_signature_matches_vibe_32_error() -> None:
    """The 3.2.x child answers session/new with -32000 "Sign in to Mistral to
    continue." when no reachable store holds a token; the signature lets the
    client map that to the signed-out message instead of a raw JSON-RPC frame."""
    from kiro_crew.agent_sdk import host_auth

    assert host_auth.reports_signed_out(
        VIBE, '{"code": -32000, "message": "Sign in to Mistral to continue."}'
    )
    assert not host_auth.reports_signed_out(VIBE, "some transient transport error")


def _vibe_home_with(tmp_path, mechanism: str | None) -> dict:
    home = tmp_path / ".vibe"
    home.mkdir(exist_ok=True)
    if mechanism is not None:
        (home / "auth_mechanism.json").write_text(
            json.dumps({"version": 1, "mechanism": mechanism, "source": "explicit"})
        )
    return {"VIBE_HOME": str(home), "HOME": str(tmp_path)}


def test_oidc_handoff_skips_api_key_mode(tmp_path, monkeypatch) -> None:
    """No ``auth_mechanism.json`` (or ``api_key``) means the .env/env key route
    needs no keyring, so nothing is written and the child is not re-seeded."""
    from kiro_crew.acp.harness import _vibe_oidc_handoff

    monkeypatch.setattr(_vibe_oidc_handoff, "_keyring_bundle", lambda env: "SHOULD_NOT_BE_USED")
    for mechanism in (None, "api_key"):
        env = _vibe_home_with(tmp_path, mechanism)
        assert _vibe_oidc_handoff.prepare_oidc_file_store(env) is False
        assert not (tmp_path / ".vibe" / "oidc_tokens.json").exists()


@pytest.mark.skipif(
    not platform_compat.IS_LINUX,
    reason="the handoff runs only on Linux, where the Secret Service keyring lives",
)
def test_oidc_handoff_uses_existing_file_store(tmp_path, monkeypatch) -> None:
    """A file store that already holds the bundle is enough: no keyring read."""
    from kiro_crew.acp.harness import _vibe_oidc_handoff

    env = _vibe_home_with(tmp_path, "oidc")
    bundle = '{"version":1,"id_token":"x"}'
    (tmp_path / ".vibe" / "oidc_tokens.json").write_text(
        json.dumps({"version": 1, "entries": {_vibe_oidc_handoff._KEYRING_ENTRY: bundle}})
    )
    monkeypatch.setattr(_vibe_oidc_handoff, "_keyring_bundle", lambda env: "SHOULD_NOT_BE_USED")
    assert _vibe_oidc_handoff.prepare_oidc_file_store(env) is True
    # untouched
    assert _vibe_oidc_handoff.file_store_holds_bundle(tmp_path / ".vibe")


@pytest.mark.skipif(
    not platform_compat.IS_LINUX,
    reason="the handoff materializes a 0600 bundle only on Linux",
)
def test_oidc_handoff_materializes_file_store_from_keyring(tmp_path, monkeypatch) -> None:
    """Keyring-only sign-in: the unlocked bundle is copied into the file store
    (mode 0600, vibe's own format) and the child is told to use the file store."""
    import os

    from kiro_crew.acp.harness import _vibe_oidc_handoff

    env = _vibe_home_with(tmp_path, "oidc")
    bundle = '{"version":1,"id_token":"secret-bundle"}'
    monkeypatch.setattr(_vibe_oidc_handoff, "_keyring_bundle", lambda environ: bundle)
    assert _vibe_oidc_handoff.prepare_oidc_file_store(env) is True
    path = tmp_path / ".vibe" / "oidc_tokens.json"
    assert path.exists()
    assert os.stat(path).st_mode & 0o777 == 0o600
    payload = json.loads(path.read_text())
    assert payload["version"] == 1
    assert payload["entries"][_vibe_oidc_handoff._KEYRING_ENTRY] == bundle


def test_oidc_handoff_fails_closed_without_keyring_access(tmp_path, monkeypatch) -> None:
    """A locked/absent keyring item changes nothing: no file, no seed, the child
    fails to sign in exactly as it would without the handoff."""
    from kiro_crew.acp.harness import _vibe_oidc_handoff

    env = _vibe_home_with(tmp_path, "oidc")
    monkeypatch.setattr(_vibe_oidc_handoff, "_keyring_bundle", lambda environ: "")
    assert _vibe_oidc_handoff.prepare_oidc_file_store(env) is False
    assert not (tmp_path / ".vibe" / "oidc_tokens.json").exists()


def test_oidc_handoff_is_linux_only(tmp_path, monkeypatch) -> None:
    """Off Linux vibe reaches its own keychain; the handoff never runs."""
    from kiro_crew import platform_compat
    from kiro_crew.acp.harness import _vibe_oidc_handoff

    env = _vibe_home_with(tmp_path, "oidc")
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    monkeypatch.setattr(_vibe_oidc_handoff, "_keyring_bundle", lambda environ: "SHOULD_NOT_BE_USED")
    assert _vibe_oidc_handoff.prepare_oidc_file_store(env) is False


def test_vibe_spawn_seeds_token_store_file_only_when_oidc_handoff_applies(monkeypatch) -> None:
    """``VIBE_TOKEN_STORE=file`` lands in the spawn env exactly when the handoff
    prepared the file store; the static routing seed never carries it."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.acp.harness import _vibe_oidc_handoff
    from kiro_crew.acp.harness import mistral_vibe as mistral_vibe_mod

    assert _vibe_oidc_handoff.TOKEN_STORE_ENV_VAR not in dict(
        mistral_vibe_mod._MISTRAL_VIBE_ROUTING_SEED_ENV
    )

    async def _run(handoff_result: bool) -> dict:
        monkeypatch.setattr(
            mistral_vibe_mod._vibe_oidc_handoff,
            "prepare_oidc_file_store",
            lambda environ: handoff_result,
        )
        monkeypatch.setattr(
            mistral_vibe_mod.launch_mod,
            "resolve_self_served_launch",
            AsyncMock(return_value=("vibe-acp", ["vibe-acp"], "vibe-acp", "vibe-acp")),
        )
        monkeypatch.setattr(
            mistral_vibe_mod.launch_mod,
            "_run_preflight_bounded",
            AsyncMock(return_value=()),
        )
        session = MagicMock()
        session._extra_env = {}
        session._prepare_session_mcp = AsyncMock()
        ctx = MagicMock()
        ctx.session = session
        ctx.sandbox_mode = "strict"
        await mistral_vibe_mod.MistralVibeLaunch().resolve_spawn(ctx)
        return session._extra_env

    env = asyncio.run(_run(True))
    assert env["VIBE_TOKEN_STORE"] == "file"
    assert env["VIBE_DEFAULT_AGENT"] == permission_setting_for(VIBE)[1]
    env = asyncio.run(_run(False))
    assert "VIBE_TOKEN_STORE" not in env

"""The goose backend: vocabulary, the routing seed, and the read-back.

The read-back is what this file mostly exists for. Every other ratchet in the tree
already holds goose to a declaration -- that it has a label, an install probe, a
credential leaf, a column in every bucket -- and a declaration is exactly the thing
that can be true while the behaviour is absent. What no other test reaches is
:meth:`AcpClient._verify_goose_routing`: whether a session whose mode is not the
required one is actually REFUSED, on both the path that creates a session and the path
that restores one.

That second path is the one with teeth. The environment seed governs a session goose
creates; it does not govern one goose already has. So a resumed session can come back
in the auto-approving mode with the seed still in the child's environment, and the only
thing standing between that and a session where no tool call reaches the host gate is
the read-back running on the load response too.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
from pathlib import Path

import pytest
from redaction_structured_cases import github_classic

from kiro_crew import acp_backends
from kiro_crew.acp import client as acp_client
from kiro_crew.acp.client import AcpClient, AcpToolGateUnroutable
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.agent_sdk import backends as sdk_backends
from kiro_crew.agent_sdk import tool_gate as gate

GOOSE = acp_backends.ACP_BACKEND_GOOSE

#: This harness's launch record. The override variable, the binary and the argv
#: tail are read from here rather than from module constants, because the record is
#: where they are declared and a second spelling could drift from it.
_GOOSE_LAUNCH = sdk_backends.launch_for(sdk_backends.ACP_BACKEND_GOOSE)


# ── Vocabulary ──


def test_goose_is_a_known_and_selectable_backend() -> None:
    """Known gates the kwarg; selectable is what the switch may persist."""
    assert GOOSE == "goose"
    assert GOOSE in sdk_backends.ACP_BACKENDS_KNOWN
    assert GOOSE in sdk_backends.BASELINE_SELECTABLE_BACKENDS


def test_goose_routing_is_verified_seeded_settings() -> None:
    """Not UNVERIFIED, and the difference is a measurement rather than a preference.

    ``register_selectable_backend`` refuses UNVERIFIED with no opt-out, so this is the
    membership that lets the backend be offered at all. It is asserted against the
    enum member rather than its string so a rename cannot silently pass.
    """
    assert sdk_backends.routing_for(GOOSE) is sdk_backends.Routing.VERIFIED_SEEDED_SETTINGS
    assert sdk_backends.routing_for(GOOSE) in gate.ENFORCED_ROUTINGS


def test_the_seeded_setting_names_the_environment_variable_and_the_required_mode() -> None:
    """One pair names what is supplied, what is read back, and what a refusal reports.

    The KEY is an environment variable rather than a config field, which is the whole
    reason this harness needs no file: goose resolves the mode from its environment
    ABOVE its own config file.
    """
    assert sdk_backends.permission_setting_for(GOOSE) == ("GOOSE_MODE", "approve")


def test_goose_carries_its_mcp_servers_on_the_session_array() -> None:
    """Membership here is what gives a goose session Crew's own tools."""
    assert GOOSE in sdk_backends.ACP_BACKENDS_SESSION_MCP_ARRAY


def test_goose_is_not_in_the_capability_sets_it_has_no_evidence_for() -> None:
    """goose stays out of sets the wire gives no evidence for.

    An internal sandbox would displace the credential mask goose depends on. goose is
    in ``ACP_BACKENDS_COMPACT`` (see the sibling test).
    """
    assert GOOSE not in sdk_backends.ACP_BACKENDS_ACP_RUNTIME
    assert GOOSE not in sdk_backends.ACP_BACKENDS_STEER
    assert GOOSE not in sdk_backends.ACP_BACKENDS_INTERNAL_SANDBOX
    assert GOOSE not in sdk_backends.ACP_BACKENDS_SESSION_SHARING


def test_goose_compacts_inline_on_a_driven_capture() -> None:
    """goose 1.64.0 serves a manual ``/compact`` and finishes it inside the turn.

    ``test/fixtures/acp_frames/goose/compact-live.jsonl`` is the drive:
    ``usage_update.used`` climbed 1181 -> 1267 -> 1353 -> 1438, the ``/compact`` turn
    ended with ``end_turn`` and no status frame, and the next ordinary turn read
    1280. So Crew compacts it, and it is neither harness-managed nor recycled.
    """
    assert GOOSE in sdk_backends.ACP_BACKENDS_COMPACT
    assert GOOSE in sdk_backends.ACP_BACKENDS_INLINE_COMPACTION
    harness_managed = getattr(sdk_backends, "ACP_BACKENDS_HARNESS_MANAGED_COMPACTION", None)
    assert harness_managed is not None, "agent_sdk.backends declares no harness-managed set"
    assert GOOSE not in harness_managed
    recycle = getattr(sdk_backends, "ACP_BACKENDS_CONTEXT_RECYCLE", None)
    assert recycle is not None, "agent_sdk.backends declares no context-recycle set"
    assert GOOSE not in recycle


def test_goose_takes_effort_through_its_own_advertised_option() -> None:
    """goose joins the effort channel under ``thinking_effort``, and its option decides.

    ``effort-live.jsonl`` is the evidence: a thinking model is offered off through max
    and a write of ``high`` reads back ``high``.
    """
    assert GOOSE in sdk_backends.ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION
    assert GOOSE in sdk_backends.ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION
    assert sdk_backends.effort_config_option_id(GOOSE) == "thinking_effort"
    assert sdk_backends.effort_config_option_value(GOOSE, "high") == "high"


def test_goose_serves_session_load_so_it_needs_no_load_workaround() -> None:
    """It answers ``session/load`` and NOT ``session/resume``, so no set keys a workaround.

    Pinned because the sibling harness onboarded before it is the mirror image, and a
    membership copied across on resemblance would send this one a method it refuses.
    """
    load_without_modes = getattr(sdk_backends, "ACP_BACKENDS_LOAD_WITHOUT_MODES", frozenset())
    assert GOOSE not in load_without_modes
    resume_without_load = getattr(sdk_backends, "ACP_BACKENDS_RESUME_WITHOUT_LOAD", None)
    if resume_without_load is not None:
        assert GOOSE not in resume_without_load


# ── The read-back ──


def _stub(backend: str = GOOSE) -> AcpClient:
    """The client class that serves *backend*, without a spawn or a transport.

    Built through ``__new__`` because the real ``__init__`` resolves a binary and builds
    a transport, and the method under test reads neither -- it reads one response dict
    and the backend id. ``backend`` is a read-only property over ``_acp_backend``, so the
    attribute it reads is what gets set. goose's own members live on ``GooseAcpClient``.
    """
    cls = AcpClient._client_class_by_backend.get(backend, AcpClient)
    client = cls.__new__(cls)
    client._acp_backend = backend
    client._available_mode_ids = []
    client._modes_advertised = False
    client._session_key = ""
    client._agent = ""
    client._spec_zero_tools = False
    return client


def _session_response(mode: str | None, *, advertised: bool = True) -> dict:
    """A ``session/new`` / ``session/load`` result shaped as goose 1.64.0 sends one."""
    resp: dict = {"sessionId": "goose-session-1"}
    if advertised:
        resp["modes"] = {
            "currentModeId": mode,
            "availableModes": [
                {"id": "auto", "name": "auto", "description": "Automatically approve tool calls"},
                {"id": "approve", "name": "approve", "description": "Ask before every tool call"},
                {
                    "id": "smart_approve",
                    "name": "smart_approve",
                    "description": "Ask only for sensitive tool calls",
                },
            ],
        }
    return resp


def test_the_required_mode_passes() -> None:
    """The mode goose reports IS the required one, so the session proceeds."""
    _stub()._verify_goose_routing(_session_response("approve"))


def test_the_auto_approving_mode_refuses_the_session() -> None:
    """The whole point: a session that auto-approves is one where the gate never runs.

    ``auto`` is the harness's OWN default, so this is the state an unseeded session
    lands in -- not an exotic misconfiguration.
    """
    with pytest.raises(AcpToolGateUnroutable) as excinfo:
        _stub()._verify_goose_routing(_session_response("auto"))
    assert "auto" in str(excinfo.value)


def test_the_sensitive_only_mode_refuses_the_session() -> None:
    """``smart_approve`` is refused, and refusing it is a judgement worth pinning.

    It asks for calls the HARNESS considers sensitive. A call it considers ordinary is
    a call that never reaches Crew's gate, so a mode that asks sometimes cannot stand
    in for one that always asks -- and it is the mode most likely to be mistaken for
    good enough.
    """
    with pytest.raises(AcpToolGateUnroutable):
        _stub()._verify_goose_routing(_session_response("smart_approve"))


def test_a_response_with_no_modes_block_refuses_rather_than_passing() -> None:
    """Fail closed on a shape this read was not verified against.

    goose always reports a modes block, so its absence means the response is not the
    one measured -- an older build, a different harness answering, or a shape change.
    Passing here would be reading "no evidence" as "no problem".
    """
    with pytest.raises(AcpToolGateUnroutable):
        _stub()._verify_goose_routing(_session_response(None, advertised=False))


def test_an_empty_current_mode_refuses() -> None:
    """A modes block present but carrying no current mode is also unconfirmed."""
    with pytest.raises(AcpToolGateUnroutable):
        _stub()._verify_goose_routing(_session_response(""))


def test_the_read_back_is_scoped_to_goose() -> None:
    """Another backend's session response must not be judged by goose's rule.

    The method is called from the SHARED session path, so this is what keeps it from
    becoming a condition every other backend pays for -- including kiro-cli, whose own
    modes block carries agent ids rather than permission modes and would otherwise be
    refused by a rule that is not about it.
    """
    for other in (acp_backends.ACP_BACKEND_KIRO, acp_backends.ACP_BACKEND_OPENCODE):
        client = _stub(other)
        assert client._reads_back_session_mode is False, other
        assert not hasattr(client, "_verify_goose_routing"), other
        client._verify_session_mode(_session_response("auto"))
    assert _stub()._reads_back_session_mode is True


def test_a_class_that_reads_no_mode_back_refuses_goose() -> None:
    """goose's session contract is its client class: a class without it refuses.

    An edition's subclass of ``AcpClient``, or the goose class not imported, would
    otherwise start a goose session whose mode nothing reads back.
    """

    class _Edition(AcpClient):
        pass

    with pytest.raises(AcpError, match="reads back the session mode"):
        _Edition(acp_backend=GOOSE)
    assert type(AcpClient(acp_backend=GOOSE)).__name__ == "GooseAcpClient"


@pytest.mark.parametrize("path", ["session/new", "session/load"])
def test_both_session_paths_call_the_read_back(path: str) -> None:
    """One call site per path, asserted on the source rather than by driving a spawn.

    The restore path is the one that would be easy to omit and impossible to notice:
    a session created correctly and then resumed permissive looks healthy from the
    outside. So the presence of BOTH calls is pinned structurally, the way the tool
    gate pins one preflight per enforced harness.
    """
    import ast
    import inspect
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(AcpClient._initialize_session)))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_verify_session_mode"
    ]
    assert len(calls) == 2, (
        "the routing read-back must run on the session/new response AND on the "
        f"session/load response; found {len(calls)} call site(s)"
    )


def test_the_auto_mode_is_never_sent() -> None:
    """Crew must not put the auto-approving mode on the wire.

    ``session/set_mode`` ACCEPTS it on this harness -- verified live -- so a call site
    that offered it would let a session Crew vouched for turn the host gate off. The
    client defines no constant for it, so there is nothing to pass by accident.
    """
    assert not hasattr(acp_client, "_GOOSE_MODE_AUTO")
    _key, required = sdk_backends.permission_setting_for(GOOSE)
    assert required != "auto"
    # The seed is the ONLY place a mode value enters the child, and it carries the
    # required one -- so the auto mode has no path onto the wire by construction rather
    # than by a call site remembering not to send it.
    assert required == "approve"


def test_the_restore_read_back_is_not_inside_the_load_try() -> None:
    """A refusal must not be reachable by the handler that treats it as a failed load.

    ``AcpToolGateUnroutable`` subclasses ``AcpError``, which the ``session/load`` block
    swallows, so a refusal there would leave an auto-approving session ungated. Checked
    structurally: the only runtime symptom is a session that works.
    """
    import ast
    import inspect
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(AcpClient._initialize_session)))

    def _calls_read_back(node: ast.AST) -> bool:
        return any(
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "_verify_session_mode"
            for n in ast.walk(node)
        )

    for handler_owner in ast.walk(tree):
        if not isinstance(handler_owner, ast.Try):
            continue
        # The protected BODY and the handlers are where a refusal would be caught. The
        # ``else`` clause is not: it runs after the try completes, so a raise there
        # propagates past every handler.
        for guarded in list(handler_owner.body) + [
            stmt for h in handler_owner.handlers for stmt in h.body
        ]:
            assert not _calls_read_back(guarded), (
                "the routing read-back sits inside a try whose handler catches AcpError, "
                "so its refusal is logged as a failed load and the permissive session runs"
            )


def test_goose_gets_its_own_mcp_array_at_both_session_call_sites() -> None:
    """Membership in the array set must be ANSWERED, not merely declared.

    ``_pooled_mcp_servers`` returns ``[]`` for backends in ``MIRRORS``, so one with no
    splice of its own would silently get ``mcpServers: []``.
    """
    import ast
    import inspect
    import textwrap

    # Two arrays are composed for a goose session: the initial session/new in
    # ``_new_session_following_substitution`` and session/load in
    # ``_initialize_session``. Each splices the client class's own servers
    # (``_harness_session_mcp_servers``), which ``GooseAcpClient`` fills.
    from kiro_crew.acp.client import GooseAcpClient

    splices = 0
    for method in (
        AcpClient._new_session_following_substitution,
        AcpClient._initialize_session,
    ):
        tree = ast.parse(textwrap.dedent(inspect.getsource(method)))
        splices += sum(
            1
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_harness_session_mcp_servers"
        )
    assert splices == 2, (
        "goose is in ACP_BACKENDS_SESSION_MCP_ARRAY, so its client class's array must be "
        f"spliced into the initial session/new and session/load; found {splices}"
    )
    # The goose client class answers that hook with goose's own array.
    client = GooseAcpClient.__new__(GooseAcpClient)
    placed = [{"name": "kirocrew-core", "command": "x", "args": [], "env": []}]
    client._goose_session_mcp_servers = lambda: placed  # type: ignore[method-assign]
    assert client._harness_session_mcp_servers() == placed
    assert AcpClient.__new__(AcpClient)._harness_session_mcp_servers() == []


def test_the_model_channel_matches_what_the_mirror_rules() -> None:
    """The mirror rules ``model`` DELIVERED as a config option, so the sets must agree.

    Outside these two, ``_apply_startup_model`` sends the kiro ``set_model`` method
    instead and the advertised selects are never persisted -- a documented capability
    the wire never receives.
    """
    assert GOOSE in sdk_backends.ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION
    assert GOOSE in sdk_backends.ACP_BACKENDS_ADVERTISED_MODEL_SELECTION


def test_goose_owns_its_own_sessions() -> None:
    """Without this, ``session/load`` is never SENT and the restore read-back is dead code.

    The pre-check computes a kiro transcript path for a backend outside this set and
    skips the load when that file is absent -- which it always is for a harness keeping
    its sessions in its own store. Every resume would silently start fresh, and the
    read-back that guards the restore path could never run.
    """
    assert GOOSE in sdk_backends.ACP_BACKENDS_HARNESS_OWNED_SESSIONS


# ── MCP identity, and the deny set that rides on it ──
#
# The bug these pin: a spec ``mcp.deny`` set was silently ineffective on goose. The
# identity readers knew codex's ``rawInput {server, tool}`` and kiro's ``_meta.kiro``;
# goose's ``rawInput`` is the tool's own arguments and it states the identity in
# ``_meta.goose.toolCall``. So the deny check found no identity to match AND the
# compensating "unidentified MCP approval -> refuse" guard was gated on codex's marker,
# which goose does not set. On an auto-approve path the switched-off tool ran.


CORPUS = Path(__file__).parent / "fixtures" / "acp_frames" / "goose"


def _corpus_update(fixture: str, tool_call_id: str) -> dict:
    """The ``tool_call`` update for *tool_call_id*, read from the committed corpus.

    Read rather than transcribed: a hand copy drifts from the wire silently, for
    example by losing its ``_meta``.
    """
    for line in (CORPUS / fixture).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        frame = json.loads(line)
        update = ((frame.get("params") or {}) if isinstance(frame.get("params"), dict) else {}).get(
            "update"
        )
        if not isinstance(update, dict):
            continue
        if update.get("sessionUpdate") == "tool_call" and update.get("toolCallId") == tool_call_id:
            return update
    raise AssertionError(f"no tool_call {tool_call_id!r} in {fixture}")


def _goose_shell_update() -> dict:
    """The builtin shell ``tool_call`` from the live turn capture."""
    return _corpus_update("turn-live.jsonl", "call_live_1")


def _goose_tool_call_frame() -> dict:
    """The ``tool_call`` update from the live MCP capture.

    Its ``rawInput`` is the tool's arguments (empty here), with no ``server`` or
    ``tool`` key, which is why the rawInput channel cannot answer on this harness.
    """
    return _corpus_update("mcp-stdio-mount-live.jsonl", "call_live_1")


def test_the_shell_fixture_carries_the_harness_tool_identity() -> None:
    """The committed shell frame must still carry ``_meta.goose.toolCall``.

    goose sends no ACP ``kind`` here, so this pair is the only tool identity on the
    frame; an over-scrubbed fixture fails here.
    """
    update = _goose_shell_update()
    assert update["_meta"]["goose"]["toolCall"] == {
        "toolName": "shell",
        "extensionName": "developer",
    }
    # And the two volatile keys the reduction is FOR are gone.
    assert set(update["_meta"]["goose"]) == {"toolCall"}


def test_the_builtin_shell_frame_classifies_as_a_command() -> None:
    """``meta_builtin_shell`` answers where ``kind`` is silent.

    Crew advertises ``terminal: false``, which selects goose's own non-terminal shell
    branch, and that branch emits no ``kind``. So ``is_shell_kind`` says False on a real
    command, the command-deny tier never sees it, and under an auto-approve policy it
    runs. The meta channel is what makes the classification possible at all.
    """
    from kiro_crew.acp._dispatch import is_shell_kind, meta_builtin_shell

    update = _goose_shell_update()
    assert "kind" not in update
    assert is_shell_kind(update.get("kind")) is False
    assert meta_builtin_shell(update) is True


def test_a_served_tool_is_not_read_as_the_harness_shell() -> None:
    """The MCP frame from the same corpus must not match the builtin-shell pair."""
    from kiro_crew.acp._dispatch import meta_builtin_shell

    assert meta_builtin_shell(_goose_tool_call_frame()) is False


def test_the_live_frame_yields_the_server_and_the_bare_tool() -> None:
    """The identity readers answer from goose's own channel, prefix stripped.

    goose spells its tool name as ``<extension>__<tool>``; the deny set and the canonical
    ``mcp__<server>__<tool>`` both spell the BARE tool, so the reader reconciles the two
    rather than leaving every comparison to do it.
    """
    from kiro_crew.acp._dispatch import _kiro_mcp_server_name, _kiro_tool_name

    frame = _goose_tool_call_frame()
    assert _kiro_mcp_server_name(frame) == "crew-probe"
    assert _kiro_tool_name(frame) == "crew_probe_echo"


def test_a_goose_builtin_is_not_misidentified_as_mcp() -> None:
    """The builtin shell names an extension, and it must still report NO MCP server.

    goose sets ``extensionName: developer`` on its shell; a non-empty server would make
    ``child_mcp_identity_trusted`` and ``_is_mcp_tool_approval`` treat a host command as MCP.
    """
    from kiro_crew.acp._dispatch import _kiro_mcp_server_name, _kiro_tool_name

    builtin = _goose_shell_update()
    assert builtin["_meta"]["goose"]["toolCall"]["extensionName"] == "developer"
    assert _kiro_mcp_server_name(builtin) == ""
    assert _kiro_tool_name(builtin) == "shell"


def test_the_kiro_channel_is_unchanged() -> None:
    """The first channel still answers exactly as it did, and wins when both are present.

    Pinned because the readers were generalized in place: a regression here would move
    every existing backend's identity, not just goose's.
    """
    from kiro_crew.acp._dispatch import _kiro_mcp_server_name, _kiro_tool_name

    kiro_frame = {
        "_meta": {"kiro": {"mcpServerName": "kirocrew-core", "toolName": "memory_recall"}}
    }
    assert _kiro_mcp_server_name(kiro_frame) == "kirocrew-core"
    assert _kiro_tool_name(kiro_frame) == "memory_recall"
    # No prefix stripping on this channel: kiro-cli already spells the bare tool.
    assert (
        _kiro_tool_name({"_meta": {"kiro": {"mcpServerName": "s", "toolName": "s__t"}}}) == "s__t"
    )


def test_a_denied_goose_mcp_tool_is_rejected_and_audited() -> None:
    """The end of the chain: a deny set entry must reject the permission request.

    Driven through ``_deny_spec_disabled_tool`` with the identity the live frame yields,
    because that is the function the auto-approve path consults. Before the fix it
    returned False here -- no identity, so nothing to match -- and the caller went on to
    approve.
    """
    import asyncio

    from kiro_crew.acp.types import AcpEvent

    client = _stub()
    client._spec_denied_tools = {("crew-probe", "crew_probe_echo")}
    client._session_id = "goose-session-1"
    rejected: list = []
    audited: list = []

    async def _reject(request_id: str) -> None:
        rejected.append(request_id)

    client.reject_tool = _reject  # type: ignore[method-assign]
    client._audit_spec_restriction = lambda **kw: audited.append(kw)  # type: ignore[method-assign]

    event = AcpEvent(
        kind="permission_request",
        request_id="perm-1",
        mcp_server_name="crew-probe",
        tool_name="crew_probe_echo",
        mcp_identity_trusted=True,
    )
    assert asyncio.run(client._deny_spec_disabled_tool(event))
    assert rejected == ["perm-1"]
    assert audited and audited[0]["outcome"] == "denied"
    assert audited[0]["reason"] == "spec_disabled_tool"
    assert audited[0]["tool_name"] == "mcp__crew-probe__crew_probe_echo"


def test_a_goose_mcp_approval_is_recognised_without_codex_marker() -> None:
    """The unidentified-approval refusal must cover goose too.

    That guard is what catches an MCP approval the client cannot resolve. It was gated on
    codex's ``_meta.is_mcp_tool_approval``, which goose never sets, so on goose it could
    not fire at all -- leaving the auto-approve path with neither a deny match nor a
    refusal.
    """
    from kiro_crew.acp.client import _identified_mcp_call, _is_mcp_tool_approval
    from kiro_crew.acp.types import AcpEvent, JsonRpcMessage

    msg = JsonRpcMessage(id="perm-1", method="session/request_permission", params={})
    identified = AcpEvent(
        kind="permission_request",
        request_id="perm-1",
        mcp_server_name="crew-probe",
        tool_name="crew_probe_echo",
        mcp_identity_trusted=True,
    )
    assert _is_mcp_tool_approval(msg, identified) is True
    assert _identified_mcp_call(identified) == ("crew-probe", "crew_probe_echo")

    # A builtin: no server named, so neither signal fires and the refusal stays off.
    builtin = AcpEvent(kind="permission_request", request_id="perm-2")
    assert _is_mcp_tool_approval(msg, builtin) is False
    assert _identified_mcp_call(builtin) is None

    # codex's own path is untouched: its marker alone still answers True.
    codex_msg = JsonRpcMessage(
        id="perm-3",
        method="session/request_permission",
        params={"_meta": {"is_mcp_tool_approval": True}},
    )
    assert _is_mcp_tool_approval(codex_msg) is True


def test_the_command_deny_tier_reaches_a_classified_goose_shell_call() -> None:
    """Classification is not the point; what it UNLOCKS is.

    The command-deny tier is handed the executable command, not the title, and it is
    reached only for a call the client resolved as a shell command. So the deny is
    asserted against the command the corpus frame actually carries.
    """
    from kiro_crew.hooks import TOOL_DENY, HookManager, HooksConfig

    update = _goose_shell_update()
    command = update["rawInput"]["command"]
    assert command == "echo goose-wire-probe"

    mgr = HookManager(HooksConfig(auto_deny_tools=[command]))
    result = mgr.on_tool_call(update["title"], command=command, is_shell=True)
    assert result.action == TOOL_DENY


def test_a_tool_call_no_channel_classified_is_refused_on_the_auto_approve_path() -> None:
    """Fail closed: neither an ACP ``kind`` nor a ``_meta`` identity means REFUSE.

    The frame is the corpus shell frame without ``_meta``. With no human to ask and no
    way to check either deny set, the request is rejected and audited.
    """
    import asyncio

    from kiro_crew.acp.types import AcpEvent, JsonRpcMessage

    client = _stub()
    client._spec_denied_tools = {("some-server", "some-tool")}
    client._session_id = "goose-session-1"
    client._tool_call_unclassified = {}
    rejected: list = []
    audited: list = []

    async def _reject(request_id: str) -> None:
        rejected.append(request_id)

    client.reject_tool = _reject  # type: ignore[method-assign]
    client._audit_spec_restriction = lambda **kw: audited.append(kw)  # type: ignore[method-assign]
    client._note_pi_gate_asked = lambda _msg: None  # type: ignore[method-assign]

    stripped = dict(_goose_shell_update())
    stripped.pop("_meta")
    from kiro_crew.acp._dispatch import meta_builtin_shell

    assert meta_builtin_shell(stripped) is False
    assert "kind" not in stripped
    client._tool_call_unclassified["call_live_1"] = True

    event = AcpEvent(
        kind="permission_request",
        request_id="perm-9",
        tool_call_id="call_live_1",
    )
    client._build_permission_event = lambda _msg: event  # type: ignore[method-assign]

    async def _never(_request_id: str) -> None:  # pragma: no cover - must not run
        raise AssertionError("an unclassified call must not be approved")

    client.approve_tool = _never  # type: ignore[method-assign]

    async def _no_spec_deny(_event) -> bool:
        return False

    client._deny_spec_disabled_tool = _no_spec_deny  # type: ignore[method-assign]

    msg = JsonRpcMessage(id="perm-9", method="session/request_permission", params={})
    asyncio.run(client._handle_permission(msg))

    assert rejected == ["perm-9"]
    assert audited and audited[0]["outcome"] == "denied"
    assert audited[0]["reason"] == "spec_disabled_tool_unclassified_call"
    assert audited[0]["tool_name"] == "tool__unclassified"


def test_an_identified_mcp_call_is_not_caught_by_the_unclassified_refusal() -> None:
    """The refusal must not swallow a harness that omits ``kind`` on MCP frames.

    Several do, which is why the predicate is keyed on the cache rather than on
    ``shell_classified``: a call whose identity IS recoverable belongs to the MCP checks
    below it, not to this one.
    """
    from kiro_crew.acp.types import AcpEvent

    client = _stub()
    client._tool_call_unclassified = {"call_x": True}

    identified = AcpEvent(
        kind="permission_request",
        request_id="perm-1",
        tool_call_id="call_x",
        mcp_server_name="crew-probe",
        tool_name="crew_probe_echo",
        mcp_identity_trusted=True,
    )
    assert client._unclassified_tool_call(identified) is False

    anonymous = AcpEvent(kind="permission_request", request_id="perm-2", tool_call_id="call_x")
    assert client._unclassified_tool_call(anonymous) is True


@pytest.mark.parametrize("kind", ["execute"])
def test_a_harness_that_sends_kind_still_classifies_through_kind(kind: str) -> None:
    """codex, opencode and pi send ``kind`` on a shell call, and that path is untouched.

    The meta channel is an ADDITIONAL answer, not a replacement: a frame carrying
    ``kind: execute`` and no ``_meta`` classifies exactly as it did, and is not reported
    as this harness's builtin shell.
    """
    from kiro_crew.acp._dispatch import is_shell_kind, meta_builtin_shell

    frame = {
        "sessionUpdate": "tool_call",
        "toolCallId": "call_other",
        "title": "Running: ls -la",
        "kind": kind,
        "rawInput": {"command": "ls -la"},
    }
    assert is_shell_kind(frame["kind"]) is True
    assert meta_builtin_shell(frame) is False


def test_the_shared_builder_caches_the_shell_signal_for_the_permission_event() -> None:
    """The event builder must APPLY the channel, and cache it as RESOLVED.

    Caching is the whole mechanism: the permission request that follows carries no kind
    and no ``_meta``, so it inherits the classification through the toolCallId cache.
    Caching it as resolved also matters -- an unresolved entry downgrades the child event
    to low fidelity and takes the identity-keyed grants with it.
    """
    from kiro_crew.acp._dispatch import _build_tool_call_event

    shell_cache: dict[str, bool] = {}
    event = _build_tool_call_event(
        _goose_shell_update(),
        tool_input_cache={},
        shell_cache=shell_cache,
        raw_params_cache={},
        mcp_server_name_cache={},
        tool_name_cache={},
    )
    assert event.is_shell is True
    assert shell_cache["call_live_1"] is True
    # And the same frame's identity is still not an MCP server.
    assert event.mcp_server_name == ""


def test_the_client_tool_call_path_classifies_and_records_the_verdict() -> None:
    """``AcpClient``'s own tool_call handler reads the channel and fills both caches.

    A separate site from the shared builder -- the worker-pool dispatch runs through the
    client -- so it is covered separately rather than assumed to agree.
    """
    from kiro_crew.acp.types import AcpPromptStats, JsonRpcMessage

    client = _stub()
    client._tool_call_inputs = {}
    client._tool_call_input_redacted = {}
    client._tool_call_is_shell = {}
    client._tool_call_unclassified = {}
    client._tool_call_mcp_server = {}
    client._tool_call_tool_name = {}
    client._tool_call_params = {}
    client._tool_call_diff_path = {}
    client.last_prompt_stats = AcpPromptStats()

    msg = JsonRpcMessage(
        method="session/update",
        params={"sessionId": "goose-session-1", "update": _goose_shell_update()},
    )
    event = client._extract_tool_event(msg)

    assert event is not None
    assert event.is_shell is True
    assert client._tool_call_is_shell["call_live_1"] is True
    # Classified, so the fail-closed refusal does not apply to it.
    assert client._tool_call_unclassified["call_live_1"] is False
    # A builtin is not a served tool.
    assert client._tool_call_mcp_server["call_live_1"] == ""


def test_a_frame_with_no_channel_is_recorded_as_unclassified() -> None:
    """The other half of the same site: nothing said anything, and that is remembered."""
    from kiro_crew.acp.types import AcpPromptStats, JsonRpcMessage

    client = _stub()
    client._tool_call_inputs = {}
    client._tool_call_input_redacted = {}
    client._tool_call_is_shell = {}
    client._tool_call_unclassified = {}
    client._tool_call_mcp_server = {}
    client._tool_call_tool_name = {}
    client._tool_call_params = {}
    client._tool_call_diff_path = {}
    client.last_prompt_stats = AcpPromptStats()

    stripped = dict(_goose_shell_update())
    stripped.pop("_meta")
    msg = JsonRpcMessage(
        method="session/update",
        params={"sessionId": "goose-session-1", "update": stripped},
    )
    event = client._extract_tool_event(msg)

    assert event is not None
    assert event.is_shell is False
    assert client._tool_call_unclassified["call_live_1"] is True


def test_the_refusal_is_scoped_to_harnesses_that_publish_a_channel() -> None:
    """A kind-less frame is refused on goose and NOT on a harness with no channel.

    A small corpus cannot prove a ``kind`` is never missing, so the refusal applies only
    where the harness opted into an identity channel.
    """
    from kiro_crew.acp.types import AcpEvent

    assert acp_backends.ACP_BACKENDS_META_IDENTITY == {GOOSE}

    # The SAME unclassified event, cached identically, on each backend in turn.
    def _client(backend: str) -> AcpClient:
        client = _stub(backend)
        client._tool_call_unclassified = {"call_x": True}
        return client

    event = AcpEvent(kind="permission_request", request_id="perm-1", tool_call_id="call_x")

    assert _client(GOOSE)._unclassified_tool_call(event) is True
    for other in (
        # kiro-cli publishes a channel and is still OUT: four of its built-ins send no
        # classification (test_the_kiro_corpus_records_built_ins_that_classify_as_nothing).
        acp_backends.ACP_BACKEND_KIRO,
        acp_backends.ACP_BACKEND_OPENCODE,
        acp_backends.ACP_BACKEND_CODEX,
        acp_backends.ACP_BACKEND_CLAUDE,
        acp_backends.ACP_BACKEND_PI,
    ):
        assert _client(other)._unclassified_tool_call(event) is False, other


def test_an_opencode_shaped_kindless_frame_is_not_refused() -> None:
    """The frame Design's concern is about, on the backend it is about.

    opencode publishes no identity channel, so a frame of its that happened to omit
    ``kind`` -- a tool class the corpus never recorded -- must reach the auto-approve path
    exactly as it does today rather than being denied on Crew's missing evidence.
    """
    import asyncio

    from kiro_crew.acp.types import AcpEvent, JsonRpcMessage

    approved: list = []
    rejected: list = []

    client = _stub(acp_backends.ACP_BACKEND_OPENCODE)
    client._spec_denied_tools = {("some-server", "some-tool")}
    client._session_id = "opencode-session-1"
    client._tool_call_unclassified = {"call_oc": True}
    client._note_pi_gate_asked = lambda _msg: None  # type: ignore[method-assign]
    client._audit_spec_restriction = lambda **_kw: None  # type: ignore[method-assign]

    async def _approve(request_id: str) -> None:
        approved.append(request_id)

    async def _reject(request_id: str) -> None:  # pragma: no cover - must not run
        rejected.append(request_id)

    client.approve_tool = _approve  # type: ignore[method-assign]
    client.reject_tool = _reject  # type: ignore[method-assign]

    event = AcpEvent(kind="permission_request", request_id="perm-oc", tool_call_id="call_oc")
    client._build_permission_event = lambda _msg: event  # type: ignore[method-assign]

    async def _no_spec_deny(_event) -> bool:
        return False

    client._deny_spec_disabled_tool = _no_spec_deny  # type: ignore[method-assign]

    msg = JsonRpcMessage(id="perm-oc", method="session/request_permission", params={})
    asyncio.run(client._handle_permission(msg))

    assert approved == ["perm-oc"]
    assert rejected == []


def _tool_call_updates(directory: Path) -> list[tuple[str, dict]]:
    """Every committed ``tool_call`` update under one backend's corpus directory."""
    found: list[tuple[str, dict]] = []
    for path in sorted(directory.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            frame = json.loads(line)
            params = frame.get("params") if isinstance(frame.get("params"), dict) else {}
            update = params.get("update")
            if isinstance(update, dict) and update.get("sessionUpdate") == "tool_call":
                found.append((path.name, update))
    return found


def _recorded_calls_classified_as_nothing(backend: str) -> list[str]:
    """``<file>:<tool>`` for each recorded ``tool_call`` the client caches as unclassified.

    Each frame goes through ``AcpClient._extract_tool_event``, which writes the cache
    ``_unclassified_tool_call`` refuses on, so no second predicate stands beside it. A
    superset of what is refused: a call that never asks permission is counted too. Fails
    on a corpus with no ``tool_call``, which would otherwise measure nothing.
    """
    from acp_frame_replay_harness import fixture_dir_name

    from kiro_crew.acp._dispatch import _kiro_tool_name
    from kiro_crew.acp.types import AcpPromptStats, JsonRpcMessage

    corpus = Path(__file__).parent / "fixtures" / "acp_frames" / fixture_dir_name(backend)
    updates = _tool_call_updates(corpus)
    assert updates, f"{backend!r} records no tool_call to measure"
    client = _stub(backend)
    for cache in (
        "_tool_call_inputs",
        "_tool_call_input_redacted",
        "_tool_call_is_shell",
        "_tool_call_unclassified",
        "_tool_call_mcp_server",
        "_tool_call_tool_name",
        "_tool_call_params",
        "_tool_call_diff_path",
    ):
        setattr(client, cache, {})
    client.last_prompt_stats = AcpPromptStats()
    denied: list[str] = []
    for name, update in updates:
        msg = JsonRpcMessage(method="session/update", params={"sessionId": "s", "update": update})
        client._extract_tool_event(msg)
        if client._tool_call_unclassified.get(update["toolCallId"]):
            denied.append(f"{name}:{_kiro_tool_name(update)}")
    return denied


def test_every_opted_in_backend_classifies_each_recorded_tool_call() -> None:
    """The measurement membership in ``ACP_BACKENDS_META_IDENTITY`` owes, per backend.

    No committed ``tool_call`` frame of a member may be one the client caches as
    unclassified. Derived from the corpus, so a new member is measured without editing
    this test.
    """
    for backend in sorted(acp_backends.ACP_BACKENDS_META_IDENTITY):
        unclassified = _recorded_calls_classified_as_nothing(backend)
        assert unclassified == [], (
            f"{backend!r} is in ACP_BACKENDS_META_IDENTITY, so a session refuses a "
            f"tool_call the client cannot classify -- and it cannot classify these recorded "
            f"frames: {unclassified}. Either the harness omits every channel on a real tool "
            "class (then shrink the set) or the fixture misrepresents the wire."
        )


def test_the_kiro_corpus_records_built_ins_that_classify_as_nothing() -> None:
    """Why kiro-cli is not a member: four of its built-ins send no classification.

    Live on kiro-cli 3.1.0 (``kiro/tool-classes-*-live.jsonl``, one built-in per turn),
    ``todo_list``, ``knowledge``, ``subagent`` and ``goal`` carry no ACP
    ``kind`` and no MCP server, only ``_meta.kiro.toolName``. ``knowledge`` and
    ``subagent`` then ask permission, so admitting kiro-cli would refuse both on any
    session whose spec enables them.
    """
    found = _recorded_calls_classified_as_nothing(acp_backends.ACP_BACKEND_KIRO)
    assert {entry.split(":", 1)[1] for entry in found} == {
        "todo_list",
        "knowledge",
        "subagent",
        "goal",
    }, found


def _deny_set_client(backend: str, placed: list[str]) -> AcpClient:
    """A stubbed client on the auto-approve path with a deny set and a known array."""
    client = _stub(backend)
    client._spec_denied_tools = {("some-server", "some-tool")}
    client._session_id = f"{backend}-session-1"
    client._tool_call_unclassified = {}
    client._session_mcp_servers = lambda: [  # type: ignore[method-assign]
        {"name": name, "command": "x", "args": [], "env": {}} for name in placed
    ]
    client._note_pi_gate_asked = lambda _msg: None  # type: ignore[method-assign]

    async def _no_spec_deny(_event) -> bool:
        return False

    client._deny_spec_disabled_tool = _no_spec_deny  # type: ignore[method-assign]
    return client


def test_a_trusted_identity_naming_an_unplaced_server_is_refused() -> None:
    """Drift, not absence: a renamed builtin extension must not pass as MCP-served.

    The channel is present and trusted; it names a server Crew never placed on the array
    and which is not the harness's own extension. The readers would file the call as an
    MCP tool -- so not a command, so the command-deny tier is skipped, and not in any deny
    set, so approved. Crew knows the session's whole server universe, so this is refused.
    """
    import asyncio

    from kiro_crew.acp.types import AcpEvent, JsonRpcMessage

    client = _deny_set_client(GOOSE, placed=["crew-probe"])
    rejected: list = []
    audited: list = []

    async def _reject(request_id: str) -> None:
        rejected.append(request_id)

    async def _never(_request_id: str) -> None:  # pragma: no cover - must not run
        raise AssertionError("a foreign server must not be approved")

    client.reject_tool = _reject  # type: ignore[method-assign]
    client.approve_tool = _never  # type: ignore[method-assign]
    client._audit_spec_restriction = lambda **kw: audited.append(kw)  # type: ignore[method-assign]

    # goose's shell frame as a future release might send it: the extension renamed.
    drifted = AcpEvent(
        kind="permission_request",
        request_id="perm-d",
        tool_call_id="call_live_1",
        mcp_server_name="dev",
        tool_name="shell",
        mcp_identity_trusted=True,
    )
    client._build_permission_event = lambda _msg: drifted  # type: ignore[method-assign]
    msg = JsonRpcMessage(id="perm-d", method="session/request_permission", params={})
    asyncio.run(client._handle_permission(msg))

    assert rejected == ["perm-d"]
    assert audited and audited[0]["reason"] == "spec_disabled_tool_foreign_server"
    assert audited[0]["tool_name"] == "mcp__dev__shell"


def test_a_placed_server_and_the_builtin_extension_are_not_foreign() -> None:
    """The two identities a goose session legitimately carries both pass this check."""
    from kiro_crew.acp.types import AcpEvent

    client = _deny_set_client(GOOSE, placed=["crew-probe"])

    placed = AcpEvent(
        kind="permission_request",
        request_id="p",
        mcp_server_name="crew-probe",
        tool_name="crew_probe_echo",
        mcp_identity_trusted=True,
    )
    assert client._foreign_mcp_identity(placed) is False

    # goose's own extension, carried by its non-shell builtins (text_editor and friends).
    builtin = AcpEvent(
        kind="permission_request",
        request_id="b",
        mcp_server_name="developer",
        tool_name="text_editor",
        mcp_identity_trusted=True,
    )
    assert client._foreign_mcp_identity(builtin) is False

    # An untrusted name is never judged: the payload's prose is not evidence.
    untrusted = AcpEvent(
        kind="permission_request", request_id="u", mcp_server_name="dev", tool_name="shell"
    )
    assert client._foreign_mcp_identity(untrusted) is False


def test_the_foreign_server_check_is_scoped_to_array_backends() -> None:
    """kiro-cli's servers reach it through the agent file, so its array is not the universe."""
    from kiro_crew.acp.types import AcpEvent

    event = AcpEvent(
        kind="permission_request",
        request_id="k",
        mcp_server_name="anything",
        tool_name="tool",
        mcp_identity_trusted=True,
    )
    assert (
        _deny_set_client(acp_backends.ACP_BACKEND_KIRO, placed=[])._foreign_mcp_identity(event)
        is False
    )
    assert _deny_set_client(GOOSE, placed=[])._foreign_mcp_identity(event) is True


def _mode_update_frames() -> list[dict]:
    """Every ``current_mode_update`` in the live session-load capture, as sent."""
    frames = []
    for line in (CORPUS / "session-load-live.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        frame = json.loads(line)
        params = frame.get("params") if isinstance(frame.get("params"), dict) else {}
        update = params.get("update")
        if isinstance(update, dict) and update.get("sessionUpdate") == "current_mode_update":
            frames.append(frame)
    return frames


def test_a_mid_session_move_off_the_required_mode_stops_the_harness() -> None:
    """The read-back proves where a session STARTED; this holds it there.

    In ``auto`` no permission request reaches Crew, so this notification is the last
    chance to refuse: the harness is killed and the turn fails with the gate's reason.
    """
    import asyncio

    from kiro_crew.acp.types import JsonRpcMessage

    frames = _mode_update_frames()
    modes = [f["params"]["update"]["currentModeId"] for f in frames]
    # This assertion is the corpus pin on the THIRD verified-range fact -- that goose
    # emits a current_mode_update when the mode moves -- and it is the fail-OPEN one: a
    # re-capture on a release that stopped emitting it fails here rather than shipping a
    # tripwire that never fires.
    assert "auto" in modes and "approve" in modes, modes

    client = _stub()
    client._session_id = "goose-session-1"
    client._session_key = ""
    killed: list = []

    async def _kill(force: bool = False) -> None:
        killed.append(force)

    client._kill_process = _kill  # type: ignore[method-assign]

    auto = next(f for f in frames if f["params"]["update"]["currentModeId"] == "auto")
    with pytest.raises(AcpToolGateUnroutable):
        asyncio.run(
            client._tripwire_goose_mode(
                JsonRpcMessage(**{k: auto[k] for k in ("method", "params")})
            )
        )
    assert killed == [True]

    # The required mode, re-emitted on load, is a no-op: nothing killed, nothing raised.
    approve = next(f for f in frames if f["params"]["update"]["currentModeId"] == "approve")
    asyncio.run(
        client._tripwire_goose_mode(JsonRpcMessage(**{k: approve[k] for k in ("method", "params")}))
    )
    assert killed == [True]


def test_the_mode_tripwire_is_gated_on_the_read_back_predicate() -> None:
    """Every other backend's frames pass straight through; the kiro path gains no call."""
    import asyncio

    from kiro_crew.acp.types import JsonRpcMessage

    auto = next(
        f for f in _mode_update_frames() if f["params"]["update"]["currentModeId"] == "auto"
    )
    from unittest.mock import AsyncMock

    for backend in sorted(acp_backends.ACP_BACKENDS_KNOWN - {GOOSE}):
        client = _stub(backend)
        client._kill_process = AsyncMock()  # type: ignore[method-assign]
        assert client._reads_back_session_mode is False, backend
        asyncio.run(
            client._tripwire_session_mode(
                JsonRpcMessage(**{k: auto[k] for k in ("method", "params")})
            )
        )
        assert client._kill_process.await_count == 0, backend


def test_the_mode_tripwire_log_scrubs_the_reported_mode(caplog) -> None:
    """The error line carries the same scrubbed mode the audit row does, not the raw id."""
    import asyncio

    from kiro_crew.acp.types import JsonRpcMessage

    secret = github_classic(seed=16)
    client = _stub()
    client._session_id = "goose-session-1"

    async def _kill(force: bool = False) -> None:
        return None

    client._kill_process = _kill  # type: ignore[method-assign]
    frame = JsonRpcMessage(
        method="session/update",
        params={
            "sessionId": "goose-session-1",
            "update": {"sessionUpdate": "current_mode_update", "currentModeId": secret},
        },
    )
    with caplog.at_level(logging.ERROR), pytest.raises(AcpToolGateUnroutable):
        asyncio.run(client._tripwire_goose_mode(frame))

    lines = [r.getMessage() for r in caplog.records if "mid-session" in r.getMessage()]
    assert lines, caplog.text
    assert all(secret not in line for line in lines), lines


def test_the_codex_rawinput_channel_still_answers_first() -> None:
    """codex resolves through ``rawInput``, and that path must not have moved."""
    from kiro_crew.acp.client import _identified_mcp_call
    from kiro_crew.acp.types import AcpEvent

    codex = AcpEvent(
        kind="permission_request",
        request_id="perm-1",
        raw_tool_params={"server": "codex-server", "tool": "codex_tool"},
        raw_params_trusted=True,
    )
    assert _identified_mcp_call(codex) == ("codex-server", "codex_tool")


# ── The spawn seam ──


def test_the_install_command_and_the_resolved_binary_cannot_drift() -> None:
    """The driver seam reads the record rather than restating what it holds."""
    from kiro_crew.agent_sdk.backends import launch_for
    from kiro_crew.agent_sdk.drivers import acp as acp_driver

    record = launch_for(sdk_backends.ACP_BACKEND_GOOSE)
    assert (
        acp_driver.self_served_install_command(sdk_backends.ACP_BACKEND_GOOSE)
        == record.install_command
    )
    assert record.binary == "goose"
    assert record.acp_args == ("acp",)
    assert record.spawn_label == "goose acp"


def test_the_install_command_is_goose_s_installer_for_this_platform() -> None:
    """Windows gets goose's PowerShell installer, every other host its shell one."""
    from kiro_crew.agent_sdk.backends import GOOSE_TESTED_VERSION, launch_for
    from kiro_crew.agent_sdk.backends_launch import GOOSE_WINDOWS_INSTALL_COMMAND

    command = launch_for(sdk_backends.ACP_BACKEND_GOOSE).install_command
    if os.name == "nt":
        assert command == GOOSE_WINDOWS_INSTALL_COMMAND
    else:
        assert command.endswith(f"download_cli.sh | GOOSE_VERSION={GOOSE_TESTED_VERSION} bash")


def test_the_windows_install_command_downloads_into_a_new_folder_and_removes_it() -> None:
    from kiro_crew.agent_sdk.backends_launch import (
        GOOSE_TESTED_VERSION,
        GOOSE_WINDOWS_INSTALL_COMMAND,
    )

    steps = GOOSE_WINDOWS_INSTALL_COMMAND
    assert steps.startswith("$gooseVersion = $env:GOOSE_VERSION; ")
    assert steps.count("$env:GOOSE_VERSION") == 3
    assert "Join-Path $env:TEMP ([guid]::NewGuid())" in steps
    assert "'" not in steps
    order = [
        "New-Item -ItemType Directory -Path $gooseInstall -ErrorAction Stop | Out-Null; try { ",
        f'$env:GOOSE_VERSION="{GOOSE_TESTED_VERSION}"; ',
        "Push-Location -LiteralPath $gooseInstall -ErrorAction Stop; try { ",
        "-OutFile download_cli.ps1 -ErrorAction Stop; "
        "powershell -NoProfile -ExecutionPolicy Bypass -File .\\download_cli.ps1; ",
        'if ($LASTEXITCODE -ne 0) { throw "the goose installer exited $LASTEXITCODE" } } ',
        "finally { Pop-Location } } ",
        "finally { $env:GOOSE_VERSION = $gooseVersion; ",
        "Remove-Item -Recurse -Force -LiteralPath $gooseInstall }",
    ]
    assert [steps.index(step) for step in order] == sorted(steps.index(step) for step in order)


def test_the_argv_names_the_builtin_extension() -> None:
    """Supplying ``mcpServers`` REPLACES this harness's configured extensions.

    So a session handed Crew's servers and nothing else carries no shell and no file
    tools at all. The builtin is named on the argv to restore them, and it is pinned
    here because the failure it prevents is silent: the session works, and the agent
    simply has fewer tools than anyone expected.
    """
    assert acp_client._GOOSE_BUILTIN_ARG == "--with-builtin"
    assert acp_client._GOOSE_BUILTIN_DEVELOPER == "developer"


def test_the_resolution_ladder_prefers_the_explicit_override(monkeypatch, tmp_path) -> None:
    """Override, then mise, then PATH -- the plain-binary ladder, not the Node one.

    Executability is stubbed because it differs by platform (mode bit vs
    ``_WINDOWS_RUNNABLE_HOOK_SUFFIXES``). The lower rung is a sentinel so goose on PATH
    cannot pass it.
    """
    fake = tmp_path / "goose"
    fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    monkeypatch.setattr(acp_client.platform_compat, "is_executable_file", lambda _p: True)
    monkeypatch.setattr(acp_client, "_mise_which", lambda _name: "/never/reached")
    monkeypatch.setenv(_GOOSE_LAUNCH.bin_env_var, str(fake))
    resolved, _searched = acp_client._resolve_self_served_bin(sdk_backends.ACP_BACKEND_GOOSE)
    assert resolved == (acp_client._normalize_exe_casing(str(fake)) or str(fake))


def test_a_non_runnable_override_falls_through_to_mise(monkeypatch, tmp_path) -> None:
    """An override naming something unrunnable must not shadow a working install.

    Pointing the variable at a text file is a typo, and answering with it would report
    the harness present and then fail at spawn with an exec error instead of the
    ladder's own remedy message.
    """
    notes = tmp_path / "notes.txt"
    notes.write_text("hello", encoding="utf-8")
    monkeypatch.setattr(acp_client.platform_compat, "is_executable_file", lambda _p: False)
    monkeypatch.setattr(acp_client, "_mise_which", lambda _name: "/opt/mise/goose")
    monkeypatch.setenv(_GOOSE_LAUNCH.bin_env_var, str(notes))
    resolved, _searched = acp_client._resolve_self_served_bin(sdk_backends.ACP_BACKEND_GOOSE)
    assert resolved == "/opt/mise/goose"


def test_an_absent_binary_reports_what_was_searched(monkeypatch, tmp_path) -> None:
    """``(None, search_path)`` rather than a raise from inside the resolver.

    The augmented path is stubbed to an empty directory rather than the environment
    being emptied: the resolver ADDS well-known bin directories to whatever ``PATH``
    holds, so a host that has the harness installed would resolve it through one of
    those and this test would pass or fail on the recording machine's contents.
    """
    monkeypatch.delenv(_GOOSE_LAUNCH.bin_env_var, raising=False)
    monkeypatch.setattr(acp_client, "_mise_which", lambda _name: None)
    monkeypatch.setattr(acp_client, "augmented_path", lambda _p: str(tmp_path))
    resolved, searched = acp_client._resolve_self_served_bin(sdk_backends.ACP_BACKEND_GOOSE)
    assert resolved is None
    assert searched == str(tmp_path)


# ── Auth ──


def test_the_credential_declaration_is_internally_consistent() -> None:
    """``adapter_own_leaves`` must be a subset of the leaves the floor was given.

    Excluding a leaf the declaration never fenced is either a no-op or an attempt to
    open something the host fenced for another reason, so the relationship is checked
    rather than assumed.
    """
    from kiro_crew.agent_sdk.host_auth import declaration_for

    decl = declaration_for(GOOSE)
    assert decl.credential_leaves == (
        ".config/goose/secrets.yaml",
        "AppData/Roaming/Block/goose/config/secrets.yaml",
    )
    assert set(decl.adapter_own_leaves) <= set(decl.credential_leaves)
    assert decl.home_override_env_vars == ("XDG_CONFIG_HOME", "APPDATA")
    # The override replaces the ``.config`` PREFIX, so the relocated file keeps two
    # segments -- an override spelling of the final segment alone would fence a path
    # the harness never writes and leave the real one readable.
    assert decl.override_relative_leaves == (
        "goose/secrets.yaml",
        "Block/goose/config/secrets.yaml",
    )
    assert decl.host_logout_retires_children is False


def test_the_windows_config_folder_is_fenced_like_the_posix_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """goose keeps its config in ``%APPDATA%\\Block\\goose\\config`` on Windows.

    There, and at that folder's default under the home, the file tools may not read
    ``secrets.yaml`` or edit any of the three files, and the two permission files
    stay readable: the same answers ``~/.config/goose`` gets. The tables are
    platform-independent data, so this runs on every host.
    """
    from kiro_crew.security.paths import sensitive_path_refusal, sensitive_write_path_refusal

    home, roaming = tmp_path / "home", tmp_path / "roaming"
    home.mkdir()
    # Path.home() reads HOME on POSIX and USERPROFILE on Windows.
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(roaming))
    default = home / "AppData" / "Roaming"
    for folder in (roaming / "Block" / "goose" / "config", default / "Block" / "goose" / "config"):
        assert sensitive_path_refusal(str(folder / "secrets.yaml")), folder
        for name in ("secrets.yaml", "permission.yaml", "config.yaml"):
            assert sensitive_write_path_refusal(str(folder / name)), folder / name
        for name in ("permission.yaml", "config.yaml"):
            assert sensitive_path_refusal(str(folder / name)) is None, folder / name


def test_every_declared_home_override_is_scrubbed_from_a_child_env() -> None:
    """A declared override that is not scrubbed hands a child the relocated store."""
    import importlib.util
    import pathlib
    import sys

    name = "deny_diff_for_goose"
    path = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "deny_diff.py"
    assert path.is_file(), f"the deny-diff helper moved: {path}"
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered BEFORE exec: this script's dataclasses resolve their own string
    # annotations through ``sys.modules[cls.__module__]``, so executing it unregistered
    # raises at class-creation time rather than at use.
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        assert "XDG_CONFIG_HOME" in module._INHERITED_HOME_OVERRIDE_ENV_VARS
    finally:
        sys.modules.pop(name, None)


def test_the_sign_in_remedy_renders_as_prose() -> None:
    """It reaches a div with no markdown pass, so backticks and ``--`` reach the reader."""
    from kiro_crew.agent_sdk.host_auth import declaration_for

    remedy = declaration_for(GOOSE).sign_in_remedy
    assert "`" not in remedy
    assert "--" not in remedy
    assert "goose configure" in remedy


class TestAReleaseOutsideTheVerifiedRangeIsNamedAtHandshake:
    """The one fail-open wire fact gets its signal before the first prompt (Design)."""

    @pytest.fixture(autouse=True)
    def _fresh_process_memory(self, monkeypatch):
        monkeypatch.setattr(acp_client, "_goose_versions_noted", set())

    def _client(self, tmp_path, version, backend=sdk_backends.ACP_BACKEND_GOOSE):
        client = AcpClient(work_dir=tmp_path, acp_backend=backend)
        client._agent_version = version
        return client

    @staticmethod
    def _hits(caplog):
        return [r.getMessage() for r in caplog.records if "routing contract" in r.getMessage()]

    def test_a_release_is_named_once_per_process(self, tmp_path, caplog):
        with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.client"):
            self._client(tmp_path, "1.51.0")._note_goose_version()
            self._client(tmp_path, "1.51.0")._note_goose_version()
            self._client(tmp_path, "2.0.0")._note_goose_version()
        assert len(self._hits(caplog)) == 2

    @pytest.mark.parametrize("version", ["1.64.0", "1.64.9"])
    def test_the_verified_range_is_silent(self, tmp_path, caplog, version):
        with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.client"):
            self._client(tmp_path, version)._note_goose_version()
        assert not self._hits(caplog)

    @pytest.mark.parametrize(
        "version", ["1.65.0", "1.61.1", "1.640.1", "1.610.1", "1.6.0", "", "1.62.0", "1.63.0"]
    )
    def test_another_or_unknown_release_is_logged_with_both_versions(
        self, tmp_path, caplog, version
    ):
        """The trailing dot on the prefix keeps 1.640.x, 1.610.x and 1.6.x outside the range."""
        with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.client"):
            self._client(tmp_path, version)._note_goose_version()
        hits = self._hits(caplog)
        assert len(hits) == 1
        assert acp_client.GOOSE_VERIFIED_VERSION_PREFIX in hits[0]
        assert (version or "unknown") in hits[0]

    def test_other_harnesses_are_untouched(self, tmp_path, caplog):
        with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.client"):
            for backend in (sdk_backends.ACP_BACKEND_PI, sdk_backends.ACP_BACKEND_KIRO):
                client = self._client(tmp_path, "9.9.9", backend)
                assert not hasattr(client, "_note_goose_version"), backend
                client._note_harness_adapter_version()
        assert not [r for r in caplog.records if r.name == "kiro_crew.acp.client"]

    def test_it_runs_at_the_handshake(self):
        from kiro_crew.acp import client_goose_session

        source = inspect.getsource(AcpClient._initialize_session)
        assert "self._agent_version = agent_version_from_init(init_resp)" in source
        assert "self._note_harness_adapter_version()" in source
        assert acp_client.GooseAcpClient._note_harness_adapter_version is (
            client_goose_session._note_harness_adapter_version
        )

    def test_the_verified_prefix_is_the_recorded_handshake(self):
        """The range is anchored on the version the corpus binary actually reported."""
        frames = (CORPUS / "handshake-live.jsonl").read_text(encoding="utf-8").splitlines()
        reported = [
            json.loads(line)["result"]["agentInfo"]["version"]
            for line in frames
            if '"agentInfo"' in line
        ]
        assert reported, "the handshake corpus carries no agentInfo"
        assert all(v.startswith(acp_client.GOOSE_VERIFIED_VERSION_PREFIX) for v in reported)


# ── the drift refusals do not wait for a deny set goose never carries ───────────────


def _no_deny_set_client(backend: str, placed: list[str] | None = None) -> AcpClient:
    """A stubbed client on the auto-approve path with an EMPTY deny set -- a real goose
    session's shape, since the goose projection carries no ``denied_tools`` by ruling."""
    client = _stub(backend)
    client._spec_denied_tools = frozenset()
    client._session_id = f"{backend}-session-1"
    client._tool_call_unclassified = {}
    client._session_mcp_servers = lambda: [  # type: ignore[method-assign]
        {"name": name, "command": "x", "args": [], "env": {}} for name in (placed or [])
    ]
    client._note_pi_gate_asked = lambda _msg: None  # type: ignore[method-assign]
    return client


def test_goose_judges_its_requests_with_an_empty_deny_set() -> None:
    """The predicate is what makes a site build the event; goose is in without a deny set."""
    client = _no_deny_set_client(GOOSE)
    assert client._judges_permission_requests is True
    for other in (
        acp_backends.ACP_BACKEND_CLAUDE,
        acp_backends.ACP_BACKEND_CODEX,
        acp_backends.ACP_BACKEND_OPENCODE,
        acp_backends.ACP_BACKEND_PI,
        acp_backends.ACP_BACKEND_KIRO,
    ):
        assert _no_deny_set_client(other)._judges_permission_requests is False, other
    with_deny = _no_deny_set_client(acp_backends.ACP_BACKEND_CODEX)
    with_deny._spec_denied_tools = {("s", "t")}
    assert with_deny._judges_permission_requests is True


def test_an_unclassified_call_is_refused_on_goose_without_a_deny_set() -> None:
    """A real goose session carries no deny set, so the refusal must not wait for one:
    it fires on the empty set."""
    import asyncio

    from kiro_crew.acp.types import AcpEvent, JsonRpcMessage

    client = _no_deny_set_client(GOOSE)
    client._tool_call_unclassified["call_live_1"] = True
    rejected: list = []
    audited: list = []

    async def _reject(request_id: str) -> None:
        rejected.append(request_id)

    async def _never(_request_id: str) -> None:  # pragma: no cover - must not run
        raise AssertionError("an unclassified call must not be approved")

    client.reject_tool = _reject  # type: ignore[method-assign]
    client.approve_tool = _never  # type: ignore[method-assign]
    client._audit_spec_restriction = lambda **kw: audited.append(kw)  # type: ignore[method-assign]
    event = AcpEvent(kind="permission_request", request_id="perm-nd", tool_call_id="call_live_1")
    client._build_permission_event = lambda _msg: event  # type: ignore[method-assign]

    msg = JsonRpcMessage(id="perm-nd", method="session/request_permission", params={})
    asyncio.run(client._handle_permission(msg))

    assert rejected == ["perm-nd"]
    assert audited[0]["reason"] == "spec_disabled_tool_unclassified_call"


def test_a_foreign_server_is_refused_on_goose_without_a_deny_set() -> None:
    import asyncio

    from kiro_crew.acp.types import AcpEvent, JsonRpcMessage

    client = _no_deny_set_client(GOOSE, placed=["crew-probe"])
    rejected: list = []
    audited: list = []

    async def _reject(request_id: str) -> None:
        rejected.append(request_id)

    async def _never(_request_id: str) -> None:  # pragma: no cover - must not run
        raise AssertionError("a foreign identity must not be approved")

    client.reject_tool = _reject  # type: ignore[method-assign]
    client.approve_tool = _never  # type: ignore[method-assign]
    client._audit_spec_restriction = lambda **kw: audited.append(kw)  # type: ignore[method-assign]
    event = AcpEvent(
        kind="permission_request",
        request_id="perm-nf",
        tool_call_id="call_f",
        mcp_server_name="renamed_developer",
        tool_name="shell",
        mcp_identity_trusted=True,
    )
    client._build_permission_event = lambda _msg: event  # type: ignore[method-assign]

    msg = JsonRpcMessage(id="perm-nf", method="session/request_permission", params={})
    asyncio.run(client._handle_permission(msg))

    assert rejected == ["perm-nf"]
    assert audited[0]["reason"] == "spec_disabled_tool_foreign_server"


def test_a_classified_goose_call_is_still_approved_without_a_deny_set() -> None:
    """Judging is not refusing: a classified call on the empty set is approved as before."""
    import asyncio

    from kiro_crew.acp.types import AcpEvent, JsonRpcMessage

    client = _no_deny_set_client(GOOSE, placed=["crew-probe"])
    client._tool_call_unclassified["call_ok"] = False
    approved: list = []

    async def _approve(request_id: str) -> None:
        approved.append(request_id)

    async def _never(_request_id: str) -> None:  # pragma: no cover - must not run
        raise AssertionError("a classified call must not be refused")

    client.approve_tool = _approve  # type: ignore[method-assign]
    client.reject_tool = _never  # type: ignore[method-assign]
    event = AcpEvent(kind="permission_request", request_id="perm-ok", tool_call_id="call_ok")
    client._build_permission_event = lambda _msg: event  # type: ignore[method-assign]

    msg = JsonRpcMessage(id="perm-ok", method="session/request_permission", params={})
    asyncio.run(client._handle_permission(msg))
    assert approved == ["perm-ok"]


def test_a_harness_outside_the_set_builds_nothing_without_a_deny_set() -> None:
    """Every other backend keeps the prior answer: a plain approve, no option ids.

    The event is built for the approval floor alone; nothing it advertised is
    recorded, so the answer this site sends is the one it always sent."""
    import asyncio

    from kiro_crew.acp.types import JsonRpcMessage

    client = _no_deny_set_client(acp_backends.ACP_BACKEND_CLAUDE)
    client._tool_call_unclassified["call_c"] = True
    approved: list = []

    async def _approve(request_id: str) -> None:
        approved.append(request_id)

    built: list = []
    client._permission_options = {}

    def _build(msg):
        from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, AcpEvent

        built.append(msg.id)
        client._permission_options[msg.id] = {"once": "allow"}
        return AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id=msg.id)

    client.approve_tool = _approve  # type: ignore[method-assign]
    client._build_permission_event = _build  # type: ignore[method-assign]

    msg = JsonRpcMessage(id="perm-c", method="session/request_permission", params={})
    asyncio.run(client._handle_permission(msg))
    assert approved == ["perm-c"]
    assert built == ["perm-c"], "the approval floor needs the event"
    assert "perm-c" not in client._permission_options


def test_the_drift_refusals_run_on_both_answering_sites() -> None:
    """Structural, in the codex file's idiom: the event-yielding loop and the auto-approve
    site both run ``_refuse_identity_drift`` beside the spec refusal, and the streaming
    loop writes the cache it reads."""
    for site in ("_dispatch_events", "_handle_permission"):
        body = inspect.getsource(getattr(AcpClient, site))
        assert "self._refuse_identity_drift(" in body, site
        assert "self._deny_spec_disabled_tool(" in body, site
    stream = inspect.getsource(AcpClient.send_message_stream)
    assert "if self._judges_permission_requests:" in stream
    assert "self._extract_tool_event(msg)" in stream


# ── An unconfigured harness: the declared message, and no retry ──

#: The ``session/new`` error goose 1.64.0 returns when no provider is configured,
#: copied off the live wire (``goose acp``, empty config home). 1.50.1 and 1.52.0
#: said ``Failed to resolve provider:``, which the same signature matches.
_GOOSE_NO_PROVIDER_ERROR = {
    "code": -32603,
    "message": "Internal error",
    "data": "Failed to resolve provider and model: Configuration value not found: GOOSE_PROVIDER",
}


def _startup_client(backend: str, spawns: list[int]) -> AcpClient:
    """A client whose every ``session/new`` answers the live no-provider error.

    Shaped the way ``_send_request`` raises it, so the startup ladder sees the same
    ``AcpError`` text a real goose child produces.
    """
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.acp.client import AcpError

    client = AcpClient(acp_backend=backend)
    client._process = None
    client._session_id = None
    client._kill_process = AsyncMock()
    client._cleanup_failed_live_spawn = AsyncMock()
    client._snapshot_process_tree = AsyncMock()

    def _reset():
        # The real reset drops the process handle, which is what makes the next
        # pass spawn again; without it a retry would silently be a no-op.
        client._process = None
        client._session_id = None

    client._reset_state = _reset

    async def _spawn():
        spawns.append(1)
        client._process = MagicMock()
        client._process.returncode = None

    async def _session_new():
        raise AcpError(f"JSON-RPC error: {_GOOSE_NO_PROVIDER_ERROR}")

    client._spawn = _spawn
    client._initialize_session = _session_new
    return client


def test_an_unconfigured_goose_names_the_fix_and_is_not_retried() -> None:
    import asyncio

    from kiro_crew.acp.client import AcpAuthRequired, AcpError
    from kiro_crew.agent_sdk import host_auth

    spawns: list[int] = []
    client = _startup_client(GOOSE, spawns)
    with pytest.raises(AcpError) as info:
        asyncio.run(client.ensure_ready())
    assert str(info.value) == host_auth.signed_out_message(GOOSE)
    # One spawn: a fresh process reads the same missing provider.
    assert spawns == [1]
    assert info.value.transient is False
    # Not the Kiro sign-in type: the dashboard would mark a valid kiro-cli login
    # as signed out over a goose setup gap.
    assert not isinstance(info.value, AcpAuthRequired)
    assert info.value.auth_required is False


def test_the_goose_phrase_does_not_classify_another_harness() -> None:
    """Scoped per harness: kiro-cli meeting the same words keeps its retry."""
    import asyncio

    from kiro_crew.acp.client import AcpAuthRequired, AcpError

    spawns: list[int] = []
    client = _startup_client(acp_backends.ACP_BACKEND_KIRO, spawns)
    with pytest.raises(AcpError) as info:
        asyncio.run(client.ensure_ready())
    assert not isinstance(info.value, AcpAuthRequired)
    assert spawns == [1, 1]


def test_a_cancel_answers_the_open_permission_request_as_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ACP: after ``session/cancel`` the client answers every open permission request.

    goose holds a cancelled turn open until its permission request is answered, so a
    Stop from a surface that did not reject the open approval first waited out the
    whole ack budget and hard-killed the process. The frame is the live capture's own.
    """
    import asyncio
    import threading
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.acp.types import JsonRpcMessage

    frame = next(
        json.loads(line)
        for line in (CORPUS / "turn-live.jsonl").read_text(encoding="utf-8").splitlines()
        if '"session/request_permission"' in line
    )
    audited: list[dict] = []
    recorder = MagicMock()
    recorder.log_tool_invocation = lambda **kw: audited.append(kw)
    resolved_on: list[object] = []

    def _sel() -> MagicMock:
        # An unwarmed sel() initialises on the calling thread, so it must be
        # resolved inside the off-loop hop, never on the event loop.
        resolved_on.append(threading.current_thread())
        return recorder

    monkeypatch.setattr(acp_client.sel_module, "sel", _sel)
    client = AcpClient(work_dir=tmp_path, acp_backend=GOOSE)
    proc = MagicMock()
    proc.returncode = None
    proc.stdin.drain = AsyncMock()
    client._process = proc
    client._session_id = frame["params"]["sessionId"]
    client._build_permission_event(
        JsonRpcMessage(id=frame["id"], method=frame["method"], params=frame["params"])
    )

    asyncio.run(client.cancel_session())

    # The cancelled approval is a denial Crew made, so it is audited like one.
    assert [(a["outcome"], a["request_id"]) for a in audited] == [
        ("rejected_on_cancel", frame["id"])
    ]
    assert resolved_on and threading.main_thread() not in resolved_on

    written = [
        json.loads(line)
        for call in proc.stdin.write.call_args_list
        for line in call.args[0].decode().splitlines()
    ]
    assert [w.get("method") for w in written] == ["session/cancel", None]
    assert written[1] == {
        "jsonrpc": "2.0",
        "id": frame["id"],
        "result": {"outcome": {"outcome": "cancelled"}},
    }
    # Answered once: a second cancel has nothing left to answer.
    asyncio.run(client.cancel_session())
    assert len(proc.stdin.write.call_args_list) == len(written) + 1


def test_a_keyring_only_goose_is_told_how_to_store_its_key_where_it_can_read_it() -> None:
    """The one goose sign-in that ``goose configure`` alone cannot fix.

    The sandboxed child cannot reach the OS keyring (frame from goose 1.52.0), so the
    POSIX message names the file-storage switch; ``goose configure`` alone keeps the keyring.
    """
    from kiro_crew.acp.client import _format_acp_error

    text = _format_acp_error({"code": -32000, "message": "Authentication required"}, backend=GOOSE)

    if os.name == "nt":
        assert "`goose configure` in a PowerShell terminal" in text
        assert "GOOSE_DISABLE_KEYRING unset" in text
        assert "secrets.yaml" not in text
    else:
        assert "GOOSE_DISABLE_KEYRING=true goose configure` in a terminal" in text
        assert "keyring" in text
        assert "secrets.yaml" in text


# ── Reasoning effort, per model ──────────────────────────────────────────────


def _effort_frames() -> list[dict]:
    """Every frame of ``effort-live.jsonl``, header excluded."""
    lines = (CORPUS / "effort-live.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines[1:]]


def _config_option_sets() -> list[list[dict]]:
    """Each ``configOptions`` array the capture carries, in wire order."""
    sets = []
    for frame in _effort_frames():
        result = frame.get("result") or {}
        update = (frame.get("params") or {}).get("update") or {}
        options = result.get("configOptions") or update.get("configOptions")
        if options:
            sets.append(options)
    return sets


def _thinking_effort(options: list[dict]) -> tuple[str, list[str]]:
    for option in options:
        if option.get("id") == "thinking_effort":
            return option["currentValue"], [v["value"] for v in option["options"]]
    raise AssertionError("no thinking_effort option in this configOptions array")


def _goose_provider(tmp_path, options: list[dict]):
    """An ``AcpProvider`` on goose with one captured ``configOptions`` array stored."""
    from kiro_crew.providers.acp import AcpProvider

    provider = AcpProvider(acp_backend=GOOSE, work_dir=tmp_path, model="claude-sonnet-4")
    provider._client._acp_config_options = options
    return provider


class TestGooseEffortReachesAThinkingModel:
    """The capture is one live session: thinking model, a write, then a model switch."""

    def test_the_capture_shows_the_option_following_the_model(self) -> None:
        """The premise: goose offers levels on a thinking model and ``off`` alone otherwise."""
        sets = [_thinking_effort(options) for options in _config_option_sets()]
        full = ["off", "low", "medium", "high", "max"]
        assert sets[0] == ("off", full)
        # The write of ``high`` on the thinking model, as update then result.
        assert sets[1] == ("high", full)
        assert sets[2] == ("high", full)
        # The switch to a model with no extended thinking, and a write there.
        assert sets[3:] == [("off", ["off"])] * 4

    def test_a_thinking_session_offers_the_control(self, tmp_path) -> None:
        provider = _goose_provider(tmp_path, _config_option_sets()[0])

        assert provider.supports_effort() is True
        assert provider.get_valid_effort_levels() == ["off", "low", "medium", "high", "max"]
        assert provider.accepts_effort_level("high") is True
        # Absent from goose's vocabulary, so hidden rather than folded.
        assert provider.accepts_effort_level("xhigh") is False

    @pytest.mark.asyncio
    async def test_the_level_is_written_under_thinking_effort(self, tmp_path) -> None:
        from unittest.mock import AsyncMock, call

        provider = _goose_provider(tmp_path, _config_option_sets()[0])
        provider._client.set_config_option = AsyncMock()

        await provider._set_effort_config_option("high")

        # goose's own option id, and only the requested level: no ladder walk.
        assert provider._client.set_config_option.await_args_list == [
            call("thinking_effort", "high")
        ]

    def test_a_non_thinking_model_offers_no_control(self, tmp_path) -> None:
        """``off`` alone: every write reads back ``off``, so no dropdown is offered."""
        provider = _goose_provider(tmp_path, _config_option_sets()[-1])

        assert provider.supports_effort() is False

    def test_a_model_switch_update_withdraws_the_control(self, tmp_path) -> None:
        """The live update after the switch is what moves the answer, not a re-spawn."""
        from kiro_crew.acp.types import JsonRpcMessage

        provider = _goose_provider(tmp_path, _config_option_sets()[0])
        assert provider.supports_effort() is True
        switch = [
            frame
            for frame in _effort_frames()
            if ((frame.get("params") or {}).get("update") or {}).get("sessionUpdate")
            == "config_option_update"
        ][1]
        # The capture is one session, so the client runs the session it names.
        provider._client._session_id = switch["params"]["sessionId"]

        provider._client._handle_config_option_update(
            JsonRpcMessage(method=switch["method"], params=switch["params"])
        )

        assert provider.supports_effort() is False

    @pytest.mark.asyncio
    async def test_a_live_set_model_withdraws_the_control(self, tmp_path) -> None:
        """``AcpProvider.set_model`` reads goose's answer to the ``model`` write itself.

        The real path, not the notification handler: the switch goes through
        ``AcpClient.set_config_option``, whose wait only buffers the
        ``config_option_update`` that arrives first, so the answer must come from
        the result's own ``configOptions``. The wire frames are the capture's.
        """
        from kiro_crew.acp.types import JsonRpcMessage

        frames = _effort_frames()
        # The model switch: goose's update, then the result of request id 5.
        switch_update, switch_result = frames[4], frames[5]
        assert switch_result["id"] == 5
        assert _thinking_effort(switch_result["result"]["configOptions"]) == ("off", ["off"])
        provider = _goose_provider(tmp_path, _config_option_sets()[0])
        client = provider._client
        client._session_id = "goose-session-1"
        assert provider.supports_effort() is True

        sent: list[tuple[str, dict]] = []
        wire = [JsonRpcMessage.from_dict(switch_update), JsonRpcMessage.from_dict(switch_result)]

        async def _send_request(method, params, **_kwargs):
            sent.append((method, params))
            return 5

        async def _read_message(timeout=None, *, check_cancel=True):
            return wire.pop(0) if wire else None

        client._send_request = _send_request
        client._read_message = _read_message

        await provider.set_model("llama3.2:3b")

        assert sent[0] == (
            "session/set_config_option",
            {"sessionId": "goose-session-1", "configId": "model", "value": "llama3.2:3b"},
        )
        assert provider.supports_effort() is False
        # The off-only model takes no effort write after the switch.
        assert [params["configId"] for _method, params in sent] == ["model"]

    def test_the_knowledge_pool_sends_nothing_on_an_off_only_option(self) -> None:
        from kiro_crew.knowledge.llm_pool import _select_effort_level

        assert _select_effort_level("high", ["off"]) is None
        assert _select_effort_level("high", ["off", "low", "medium", "high", "max"]) == "high"
        # An option with no recognisable level at all keeps the lazy-backend attempt.
        assert _select_effort_level("high", ["minimal"]) == "high"

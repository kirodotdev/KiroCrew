"""H6 completeness pins for the harness-parity invariants.

Split out of ``test_harness_parity.py`` by responsibility (the 2,000-line cap):
this module holds the H6 completeness gate -- every per-host answer on the
runtime path asserted equal to its membership table for every known backend,
plus the declaration list every backend-identity comparison on that path must
be recorded in. The original module stays the import path for the shared
fixtures below; tests here import them from there.
"""

from __future__ import annotations

import ast
import glob
import inspect
import os
import sys
import textwrap
from unittest.mock import MagicMock, patch

import pytest
from test_harness_parity_fixtures import (  # noqa: F401  (shared fixtures/helpers)
    _DENY_SET_NON_ENFORCEMENT,
    _REPO_ROOT,
    _SELECT_ONLY_SESSION_RESP,
    _deny_set_readers,
    _handle_for,
    _runtime_for,
)

from kiro_crew.acp import client as acp_client
from kiro_crew.acp import runtime as acp_runtime
from kiro_crew.acp.types import OWN_STEERING_REQUEST_METHODS
from kiro_crew.acp_backends import (
    ACP_BACKENDS_ADVERTISED_MODEL_SELECTION,
    ACP_BACKENDS_KIRO_FAMILY,
)
from kiro_crew.agent_sdk.backends import (
    ACP_BACKENDS_KNOWN,
    ACP_BACKENDS_STEER,
    ACP_BACKENDS_STEER_RETRACT,
    ACP_BACKENDS_STEERING_REQUEST,
)
from kiro_crew.agent_sdk.backends_routing import Routing
from kiro_crew.providers import acp as providers_acp
from kiro_crew.providers import mirrors

# H6 completeness — every per-host answer on the runtime path reads its table
# ---------------------------------------------------------------------------
#
# H5 and H6 each catch a SITE: the added-line gate catches a negative identity
# test, and the assertions above catch one capability granted by negation. Neither
# catches the shape below, which is the one that reaches a user: a site that answers
# a per-host question correctly for the hosts it was written against,
# from an identity test or from "is this host on the shared runtime", while a
# membership table already holds the answer. Every one of them read correctly with
# kiro and KAS and answered wrongly for the third host the moment one arrived --
# steer advertised then met with ``-32601``, a configured effort silently dropped,
# an empty model picker, an entitlement probe that could not heal the snapshot it
# exists for.
#
# So this section is a COMPLETENESS gate rather than another per-site pin. It has
# two halves, and the second is what makes it a gate:
#
#   1. Every answer below is asserted equal to its table FOR EVERY BACKEND IN
#      ``ACP_BACKENDS_KNOWN``, not only for the ones the site was written against.
#      A host that is not on the runtime today still goes through the answer, so a
#      divergence is caught before that host is ever admitted.
#   2. Every backend-identity comparison in the runtime-path modules must be
#      DECLARED below with a reason. A new one goes red until its author either
#      points it at a table or records why identity is the honest answer there.
#
# Half 2 is the part a future author meets. It cannot decide whether a reason is
# good -- a reviewer does that -- but it makes adding a seventh site a deliberate
# act with a written justification instead of a line nobody notices.

#: The runtime-path modules: every ``runtime*.py`` and ``session_handle*.py`` file in
#: ``acp/``, read from the tree so a module split off either one is scanned too.
_RUNTIME_PATH_MODULES = tuple(
    sorted(
        os.path.relpath(path, _REPO_ROOT).replace(os.sep, "/")
        for pattern in ("runtime*.py", "session_handle*.py")
        for path in glob.glob(os.path.join(_REPO_ROOT, "src", "kiro_crew", "acp", pattern))
    )
)

#: Backend-identity comparisons the runtime path is allowed to make, keyed by
#: ``(module, enclosing function)``, with why a table cannot answer instead. A
#: comparison against an ``ACP_BACKEND_*`` constant that is not listed here fails
#: :func:`test_every_runtime_path_identity_test_is_declared`.
_DECLARED_IDENTITY_TESTS: dict[tuple[str, str], str] = {
    (
        "src/kiro_crew/acp/runtime_session_setup.py",
        "registry_record_waits",
    ): "codex is the one array harness whose own config's MCP servers Crew switches "
    "off (``acp.harness.codex``), so nothing but the session array can start a "
    "withheld server there and a registry withhold need not wait for a host frame; "
    "no capability table records which harness ignores its own MCP config",
    (
        "src/kiro_crew/acp/session_handle_tool_silence.py",
        "note_kas_subtask_frame",
    ): "Positive KAS gate (H5): only KAS streams a native sub-agent on its parent's own "
    "session, each frame naming the subtask in ``agentSubtaskId``; kiro-cli streams a "
    "child under the child's own ``sessionId``, so no table holds this answer.",
    (
        "src/kiro_crew/acp/runtime_session_create.py",
        "create_session",
    ): "the KAS engine that registered a member's agent loads the operator's global "
    "~/.kiro/steering tree itself, with no switch for it "
    "(kas_steering.inheritance_off_notice), so that session records the load as "
    "native; kiro-cli's launch record already carries it, a Kiro Cloud sandbox "
    "registers no agent, and no other harness reads that tree",
    (
        "src/kiro_crew/acp/runtime_session_create.py",
        "_finish_create_session",
    ): "wording only: the Kiro CLI harness is the one launch that runs kiro-cli's v2 "
    "engine, which leaves out of its modes a file kiro-cli lists as the v3 agent "
    "format, so only its mode refusal may name that format "
    "(``side_readonly_spec.unavailable_mode_explanation``); the refusal itself is "
    "raised for every harness alike, and no capability table holds an engine version",
    (
        "src/kiro_crew/acp/runtime_session_setup.py",
        "_mirrored_session_mcp",
    ): "codex-acp folds whitespace in every server name it registers (codex_name, "
    "codex's own adapter rule), so a Bot chat's record matches its offers under that "
    "spelling; no other harness renames a server it is handed",
    (
        "src/kiro_crew/acp/runtime_spawn_entry.py",
        "spawn",
    ): "moving kiro-cli's broken KAS extract aside and retrying is a repair for the "
    "KAS relay alone (kiro-cli's v3 engine copy); every other harness, Kiro CLI "
    "included, starts exactly as before",
    (
        "src/kiro_crew/acp/runtime_liveness.py",
        "_drain_stderr",
    ): "the broken-KAS-extract stderr latch feeds only the KAS repair; a non-KAS "
    "runtime never latches it. "
    '"V3 is currently not supported on this system" is kiro-cli refusing the v3 '
    "engine KAS runs on, so the host verdict it records is KAS's alone "
    "(``mark_backend_unservable`` of KAS). No other harness runs that engine, and "
    "recording it from another child would move KAS off a host on a line about "
    "something else.",
    (
        "src/kiro_crew/acp/session_handle_turn.py",
        "_build",
    ): (
        "the per-turn context breakdown and time-to-first-token opt-in is a "
        "_meta.kiro key only the KAS engine defines; every other harness must be "
        "sent a prompt without it"
    ),
    (
        "src/kiro_crew/acp/runtime_remote_workspace.py",
        "check_remote_workspace_supported",
    ): "A remote session environment is fenced by unmounting the built-in file and "
    "shell tools through the custom-agent tool allowlist KAS carries on the wire "
    "(kas_custom_agents). KAS is the only host that sends that allowlist, so a "
    "positive identity test refuses every other harness instead of letting one run "
    "the agent's local tools on the gateway machine.",
    (
        "src/kiro_crew/acp/session_handle_permissions.py",
        "reject_tool",
    ): "``_meta.kiro.rejectionReason`` on a one-time Deny is a key only the KAS engine "
    "reads (it hands the text to the model); every other harness must be sent the bare "
    "reject, so a positive identity test keeps the key off their wire.",
    (
        "src/kiro_crew/acp/session_handle_permissions.py",
        "_build_permission_event",
    ): "``_meta.kiro.consent`` on a permission request is KAS's own vocabulary (toolId "
    "plus consent capability). No other harness sends it, and reading it elsewhere would "
    "mint a non-shell verdict from a shape that backend never promised.",
    (
        "src/kiro_crew/acp/session_handle_permissions.py",
        "_deny_spec_disabled_tool",
    ): "Antigravity's rawInput is the model-written tool arguments, so only the "
    "harness-published _meta.mcp identity may feed the spec-deny refusal there "
    "(shared spec_denied_identity); codex writes rawInput itself and keeps the "
    "cached pair. No membership table holds which harness owns its rawInput.",
    (
        "src/kiro_crew/acp/session_handle_permissions.py",
        "_tripwire_spec_disabled_tool",
    ): "the same _meta.mcp-only identity rule for the completed-call tripwire: "
    "reading Antigravity's rawInput server/tool would let a planted pair in the "
    "arguments trip (or dodge) the wire, so only the _meta.mcp caches count there.",
    (
        "src/kiro_crew/acp/runtime_spawn_launch.py",
        "_switch_off_mcp_for_toolless_spawn",
    ): "``_kiro/mcp/toggle`` is a KAS engine extension notification, and only KAS starts "
    "the user's mcp.json servers for an agent that sets includeMcpJson false. "
    "Sending it to any other harness would put an unknown method on its wire.",
    (
        "src/kiro_crew/acp/runtime_spawn_launch.py",
        "_spawn_admitted",
    ): "Only native Kiro loads the alias agent files and workspace resource-inheritance "
    "setting used to bound skill metadata. Other harnesses must keep their own spawn plans.",
    (
        "src/kiro_crew/acp/runtime_spawn_launch.py",
        "_initialize_handshake",
    ): "``_meta.kiro.settings.memory`` is a KAS engine setting: while orchestrator memory "
    "is on, a local KAS process starts with native memory disabled so no device default "
    "can turn it on. No other harness defines the key, so a positive identity test keeps "
    "it off their handshake.",
    (
        "src/kiro_crew/acp/runtime_session_setup.py",
        "_guard_unresolved_mcp_refs",
    ): "Only kiro-cli launches the agent spec's own ``mcpServers`` (via ``--agent``) and "
    "reports each one's start, so only there is the spec's list the set an unattended run "
    "can wait for. KAS holds entries back by registry mode and keeps its own managed "
    "readiness wait; any other host may never report a spec server, and waiting there "
    "would cost every webhook and cron run the whole bound.",
    (
        "src/kiro_crew/acp/runtime_session_setup.py",
        "_unpooled_control_planes",
    ): "Kiro alone loads its native agent spec without a mirror or wire agent. "
    "Its unpooled managed stdio declarations need a per-session token override; "
    "other harnesses already carry identity through their own projections.",
    (
        "src/kiro_crew/acp/runtime_session_setup.py",
        "_session_label_elements",
    ): "The session label rides a per-session element for the same reason the token "
    "does in ``_unpooled_control_planes``: only native Kiro launches spec servers from "
    "a shared process with no session-valued environment. KAS carries the label on its "
    "per-session wire agent, and mirrored hosts project their own arrays.",
    (
        "src/kiro_crew/acp/runtime_session_setup.py",
        "_pooled_session_servers_and_ref_spec",
    ): "Only KAS subtracts a crewmate worker's stubbed servers from its own custom-agent "
    "projection, so only there must the pooled lookup be keyed by the worker session "
    "(mcp_gateway.mate_overlays). Every other host keeps the by-name lookup it had.",
    (
        "src/kiro_crew/acp/runtime_session_setup.py",
        "_kas_worker_stub_names",
    ): "The subtraction set is consumed only by the KAS harness's projection "
    "(kas_custom_agents worker_stub_names); no harness property means 'this host "
    "projects the worker's servers itself and must withhold the stubbed ones'.",
    (
        "src/kiro_crew/acp/runtime_session_load.py",
        "load_session",
    ): "KAS alone must have its custom agents re-attached on resume, and no harness "
    "property means 'this host needs its agent re-sent'. Adding one would cost the "
    "kiro path an awaited step it does not need (H13). Its mode refusal also asks "
    "whether the harness is Kiro CLI's, as ``_finish_create_session`` does, for the "
    "wording alone.",
    (
        "src/kiro_crew/acp/session_handle_turn.py",
        "command_is_native",
    ): "``_kiro.dev/commands/execute`` is kiro-cli's own RPC. The positive test is what "
    "makes every other harness fail CLOSED onto the prompt transport instead of "
    "inheriting a kiro-only verb (H5/H6).",
    (
        "src/kiro_crew/acp/session_handle_model_selection.py",
        "set_model",
    ): "KAS is deliberately absent from ``ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION``: it "
    "advertises the option and accepts the resolved id, so the member ladder would only "
    "add retries after a terminal failure and would turn a refusal into a silent "
    "stay-on-default. The reason is recorded at the branch.",
    (
        "src/kiro_crew/acp/session_handle_model_selection.py",
        "ensure_served_default",
    ): "The served-default backfill reads kiro-cli's own ``currentModelId`` semantics. "
    "Another host reaching it would have its resolved id rewritten from a list it did "
    "not author. KAS has its own narrower arm: it moves only an ``auto`` default its "
    "own ``model`` select does not list, onto an id that select does list.",
    (
        "src/kiro_crew/acp/session_handle_model_selection.py",
        "store_config_options",
    ): "KAS sends no ``models`` object, so its ``model`` select's ``currentValue`` is "
    "the only place it names the model a session runs. It stays out of "
    "``ACP_BACKENDS_ADVERTISED_MODEL_SELECTION`` because that select is its catalog, "
    "not its advertised list, so only the current value is adopted, and only here.",
    (
        "src/kiro_crew/acp/session_handle_model_selection.py",
        "absorb_config_options",
    ): "From engine 0.66.117 KAS sends its ``model`` select in a "
    "``config_option_update`` rather than in ``session/new``, so on KAS that update "
    "runs the same select reader as the answer. Other backends keep their own "
    "select in the answer, and the update only replaces their options.",
    (
        "src/kiro_crew/acp/session_handle_model_selection.py",
        "settle_kas_model_select",
    ): "Only KAS answers ``session/new`` without the ``model`` select it then sends "
    "separately (engine 0.66.117 and later), so only a KAS start waits for it before "
    "the served-default check; every other backend's answer already carries its list.",
    (
        "src/kiro_crew/acp/session_handle_compaction.py",
        "_kas_compact_request",
    ): "``_kiro/session/compact`` is KAS's own extension verb, advertised in its "
    "``initialize`` extensionMethods. Every other ``ACP_BACKENDS_COMPACT`` member "
    "compacts on the ``/compact`` prompt, so the positive test keeps them on it.",
    (
        "src/kiro_crew/acp/session_handle_kas.py",
        "kas_command_call",
    ): "``_kiro/session/context``, ``_kiro/knowledge`` and ``_kiro/codeIntelligence`` are "
    "KAS's own extension verbs behind a person's ``/context``, ``/knowledge`` and "
    "``/code``. The positive test keeps them off every other harness's wire.",
    (
        "src/kiro_crew/acp/session_handle_dispatch.py",
        "_dispatch_events",
    ): "Only kiro-cli answers a cancelled prompt ahead of the ``_kiro.dev/metadata`` frame "
    "that bills it (live probe, 3.1.0), so only there does the stopped turn read one more "
    "frame. No other harness sends that frame, and the read would spend its grace on every Stop.",
    (
        "src/kiro_crew/acp/session_handle_turn.py",
        "_bill_frame",
    ): "A ``turn_completion`` is KAS's own billing frame, and the dispatch loop reads it "
    "only behind the same positive KAS gate (``_handle_update_frame``). Closing a cut "
    "turn bills it under that gate too, so no other harness's session_info_update is "
    "read as a bill (H5).",
    (
        "src/kiro_crew/acp/session_handle_updates.py",
        "_handle_update_frame",
    ): "KAS emits its own notification discriminants. The positive gate restores those "
    "displays without touching the kiro parser, and returns None for anything not "
    "KAS-specific so shared frames still fall through (H5).",
    ("src/kiro_crew/acp/session_handle_kas.py", "_observed_turn_boundary"): "An observed turn "
    "(a KAS workflow step's engine turn) ends on KAS's own ``turn_start``/``turn_end`` kinds, "
    "which ``kas_wire.turn_boundary`` parses. No other harness emits them or runs an engine turn "
    "Crew did not start, so every other host answers None rather than read a shape it never sent.",
}


#: A ``model`` select and nothing else — the shape a host advertises when it has no
#: ``models`` object, which is what the advertised-selection table decides about.
@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_steer_advertisement_matches_the_steer_table(backend):
    """H6: the handle advertises steer iff the host is in a steer table.

    User steer reads ``ACP_BACKENDS_STEER`` or ``ACP_BACKENDS_STEERING_REQUEST``
    (the latter with the handshake's ``_meta.steering.supported``); a deny notice reads ``ACP_BACKENDS_STEER`` alone.

    Ran for every known backend, which is the point: this answer was a literal
    ``True`` for years and was honest only while ``AcpRuntime`` served one host.
    """
    handle = _handle_for(backend)
    # A ``_session/steering`` member steers only once its handshake advertised it;
    # one whose own request the handle speaks (``OWN_STEERING_REQUEST_METHODS``:
    # goose) is offered it without.
    assert handle.supports_steer is (
        backend in ACP_BACKENDS_STEER or backend in OWN_STEERING_REQUEST_METHODS
    )
    handle._runtime.initialize_result = {"_meta": {"steering": {"supported": True}}}
    assert handle.supports_steer is (
        backend in ACP_BACKENDS_STEER or backend in ACP_BACKENDS_STEERING_REQUEST
    )
    assert handle.supports_refusal_steer is (backend in ACP_BACKENDS_STEER)
    assert handle.supports_steer_retract is (backend in ACP_BACKENDS_STEER_RETRACT)


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_agent_activation_by_mode_matches_the_routing_table(backend):
    """H6: ``session/set_mode`` names a Crew agent iff the host is governed by a spec.

    The hosts an agent spec governs are exactly the hosts that HAVE an agent to
    activate, so the routing table already answers this and the runtime must not
    re-derive it from "is this kiro".
    """
    from kiro_crew import acp_tool_gate

    expected = acp_tool_gate.routing_for(backend) is acp_tool_gate.Routing.AGENT_SPEC
    assert _runtime_for(backend)._activates_agent_by_mode() is expected


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_the_model_select_fold_matches_the_advertised_selection_table(backend):
    """H6: a ``model`` select becomes the advertised list iff the host opted in.

    Both readers go through one fold, so asserting the fold covers the session-init
    capture and the entitlement probe together.
    """
    from kiro_crew.acp.session_handle import (
        advertised_models_from_session,
        models_from_config_options,
    )

    opted_in = backend in ACP_BACKENDS_ADVERTISED_MODEL_SELECTION
    assert (models_from_config_options(_SELECT_ONLY_SESSION_RESP, backend) is not None) is opted_in
    folded = advertised_models_from_session(_SELECT_ONLY_SESSION_RESP, backend)
    assert bool(folded) is opted_in


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_the_session_mcp_array_is_mirror_built_for_exactly_the_mirrored_hosts(backend):
    """H6: the runtime builds its array through a projection iff the host has a mirror.

    Read from the mirror registry rather than from a backend name, so a host added to
    ``providers.mirrors`` inherits the projection instead of reaching ``session/new``
    with an array nothing narrowed. The host that needs one is the host whose MCP
    surface Crew describes rather than the host that reaches its servers natively, and
    that is exactly what the registry answers.

    The mirror is a recording double that answers like the REGISTRY -- an instance for
    a backend in ``MIRRORS``, ``None`` for the rest -- so this asserts the ROUTE for every
    known backend without standing up seven real agent specs. Handing every backend a
    mirror instead would make the seam project for a host that has none, and the test
    would stop measuring the decision it exists to pin. Each real mirror's own projection
    is pinned by its own module's tests.
    """
    import asyncio

    from kiro_crew.providers.mirrors.base import SessionProjection

    projected: list[dict] = []

    class _Recording:
        def session_projection(self, agent, **kwargs):
            projected.append(kwargs)
            return SessionProjection(params={"mcpServers": [{"name": "projected"}]})

    rt = _runtime_for(backend)
    with (
        patch.object(
            acp_runtime,
            "mirror_for",
            lambda b: _Recording() if mirrors.has_mirror(b) else None,
        ),
        patch.object(acp_runtime, "pooled_session_servers", lambda *a, **k: [{"name": "brokered"}]),
        patch.object(acp_runtime, "injection_server_names", lambda *a, **k: frozenset()),
    ):
        out = asyncio.run(
            rt._mirrored_session_mcp(
                "kirocrew", work_dir="/tmp", session_key="s-parity", channel_id="c-parity"
            )
        )
    mirrored = mirrors.has_mirror(backend)
    assert (out is not None) is mirrored
    # Not just the return: a host that reached the projection and then discarded it
    # would pass the line above on a None, and one that skipped it would pass on an
    # array. Both halves are the answer.
    assert bool(projected) is mirrored
    if mirrored:
        # The identity a mirrored host can receive no other way -- a codex stdio
        # server starts from env_clear() plus an allowlist.
        assert projected[0]["session_key"] == "s-parity"
        assert projected[0]["channel_id"] == "c-parity"
        # This runtime authors no native permission file, so a mirror in claude's
        # class must fail closed here rather than deliver tools Crew cannot gate.
        assert projected[0]["permission_surface_owned"] is False


#: The spec's per-tool deny set is not one check -- it is three enforcement ROLES, and a
#: transport carrying a subset is a restriction whose gap is invisible from the other
#: side. Each row names the site that fills the role on each driver, because the two
#: spell them differently: ``AcpClient`` answers the unidentified-approval case inline on
#: the auto-approve site it alone has, while ``AcpSessionHandle``, having a single
#: answering site, names a method for it.
_DENY_SET_ROLES: tuple[tuple[str, str, str], ...] = (
    (
        "refuse a call whose identity IS in the deny set",
        "_deny_spec_disabled_tool",
        "_deny_spec_disabled_tool",
    ),
    (
        "refuse an MCP approval whose call cannot be identified",
        "_handle_permission",
        "_refuse_unidentifiable_mcp_approval",
    ),
    (
        "notice a call in the deny set that COMPLETED anyway",
        "_tripwire_spec_disabled_tool",
        "_tripwire_spec_disabled_tool",
    ),
)


#: Sites that hold the deny set without enforcing it: the two writers and the capability
#: predicate that reports whether this session judges its own requests. Listed so the
#: gate below can tell a new ENFORCEMENT reader from a new bookkeeping one.
def test_every_deny_set_enforcement_role_is_filled_on_both_drivers():
    """H5/H6: a restriction is enforced on every transport or on none.

    This is the gate the port needed and did not have. ``AcpClient`` fills three roles;
    the first port of them to ``AcpSessionHandle`` carried two, and nothing was red --
    the missing one was the post-hoc tripwire, so a codex release that stopped prompting
    would have made the restriction silently inert on the runtime transport only.

    Two halves. Every declared role's site must exist on its driver and actually read the
    set, so a site renamed or gutted goes red. And every client site that reads the set
    must be either a declared role or declared bookkeeping, so a FOURTH role added there
    cannot ship without a row -- and adding the row forces naming the handle's site.
    """
    client_readers = set().union(
        *(
            _deny_set_readers(sys.modules[name], "_spec_denied_tools")
            for name in (acp_client.__name__, *acp_client._CLIENT_OWNERS)
        )
    )
    # The handle's methods live in its facade's owner modules; read them all, as the
    # client half above does.
    handle_facade = sys.modules[acp_runtime.AcpSessionHandle.__module__]
    handle_readers = set().union(
        *(
            _deny_set_readers(sys.modules[name], "spec_denied_tools")
            for name in (handle_facade.__name__, *handle_facade._SESSION_HANDLE_OWNERS)
        )
    )

    missing: list[str] = []
    for role, client_site, handle_site in _DENY_SET_ROLES:
        if client_site not in client_readers:
            missing.append(f"AcpClient.{client_site} no longer reads the deny set ({role})")
        if handle_site not in handle_readers:
            missing.append(f"AcpSessionHandle.{handle_site} no longer reads the deny set ({role})")
    assert not missing, "a declared deny-set role is unfilled:\n  " + "\n  ".join(missing)

    declared = {client_site for _role, client_site, _h in _DENY_SET_ROLES}
    undeclared = client_readers - declared - _DENY_SET_NON_ENFORCEMENT
    assert not undeclared, (
        "AcpClient reads the deny set in a place this table does not name: "
        f"{sorted(undeclared)}. If it enforces the restriction, add a _DENY_SET_ROLES row "
        "naming the AcpSessionHandle site that fills the same role -- a role on one "
        "transport only is a gap invisible from the other. If it merely holds the set, "
        "add it to _DENY_SET_NON_ENFORCEMENT."
    )


def test_the_projection_seam_is_never_awaited_on_a_shared_construction_path():
    """H13: the array decision is a synchronous registry read, not an awaited seam.

    ``_mirrored_session_mcp`` answering ``None`` for a non-mirrored host is not enough.
    Awaiting it still puts a coroutine, a call frame and a failure point on the kiro and
    KAS construction paths in service of an adapter -- and ``load_session`` states that
    requirement for its own resume path in as many words ("reach a comparison and STOP:
    no awaited step, nothing to unwind"). So every await of the seam must sit under an
    ``if has_mirror(...)``.

    Structural because the property IS structural: a behavioural test cannot tell an
    unconditional await that returned ``None`` from a guard that never entered, since
    both leave the same array. The behavioural half -- that the array is mirror-built
    for exactly the mirrored hosts -- is
    :func:`test_the_session_mcp_array_is_mirror_built_for_exactly_the_mirrored_hosts`.
    """
    import ast
    import inspect
    import textwrap

    unguarded: list[str] = []
    seen = 0
    for name in ("create_session", "load_session"):
        tree = ast.parse(textwrap.dedent(inspect.getsource(getattr(acp_runtime.AcpRuntime, name))))
        guards = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.Call)
            and isinstance(node.test.func, ast.Name)
            and node.test.func.id == "has_mirror"
        ]
        guarded = {id(child) for guard in guards for child in ast.walk(guard)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Await) or not isinstance(node.value, ast.Call):
                continue
            func = node.value.func
            if isinstance(func, ast.Attribute) and func.attr == "_mirrored_session_mcp":
                seen += 1
                if id(node) not in guarded:
                    unguarded.append(f"{name}:{node.lineno} (relative to the method)")

    # A vacuous green is the failure mode this guards against second: a rename that
    # left no await to find would otherwise report "all guarded".
    assert seen == 2, f"expected one guarded seam await per session-start path, found {seen}"
    assert not unguarded, (
        "the projection seam is awaited outside an `if has_mirror(...)` guard, so a host "
        "with no mirror pays an awaited adapter step on its construction path (H13):\n  "
        + "\n  ".join(unguarded)
    )


def test_every_runtime_path_identity_test_is_declared():
    """H6 completeness: a NEW backend-identity test on the runtime path goes red here.

    The equality tests above pin the answers that exist. This pins the SET of sites
    allowed to answer from identity at all, so one more cannot arrive unnoticed --
    which is how every site in the declaration list below arrived.
    """
    import ast

    assert "src/kiro_crew/acp/runtime.py" in _RUNTIME_PATH_MODULES and any(
        rel.startswith("src/kiro_crew/acp/session_handle") for rel in _RUNTIME_PATH_MODULES
    ), f"the runtime-path module glob found neither family: {_RUNTIME_PATH_MODULES}"
    undeclared: list[str] = []
    for rel in _RUNTIME_PATH_MODULES:
        path = os.path.join(_REPO_ROOT, rel)
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=rel)
        scope: list[str] = []

        def visit(node, scope=scope, rel=rel):
            pushed = False
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scope.append(node.name)
                pushed = True
            if isinstance(node, ast.Compare):
                for cmp_node in [node.left, *node.comparators]:
                    name = getattr(cmp_node, "id", None)
                    if not (isinstance(name, str) and name.startswith("ACP_BACKEND_")):
                        continue
                    if name.startswith("ACP_BACKENDS_"):
                        continue  # a set membership test IS the sanctioned form
                    where = scope[-1] if scope else "<module>"
                    if (rel, where) not in _DECLARED_IDENTITY_TESTS:
                        undeclared.append(f"{rel}:{node.lineno} in {where}() compares {name}")
            for child in ast.iter_child_nodes(node):
                visit(child)
            if pushed:
                scope.pop()

        visit(tree)

    assert not undeclared, (
        "backend-identity test(s) on the runtime path with no entry in "
        "_DECLARED_IDENTITY_TESTS. Point the site at the membership table that already "
        "answers it, or add an entry saying why identity is the honest answer there:\n  "
        + "\n  ".join(undeclared)
    )


def test_the_identity_test_declarations_are_all_still_live():
    """A declaration whose site is gone must be pruned, so the list cannot rot.

    Without this the allowlist only ever grows, and a stale entry silently
    pre-approves a future site that happens to land in the same function.
    """
    import ast

    seen: set[tuple[str, str]] = set()
    for rel in _RUNTIME_PATH_MODULES:
        path = os.path.join(_REPO_ROOT, rel)
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=rel)
        scope: list[str] = []

        def visit(node, scope=scope, rel=rel):
            pushed = False
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scope.append(node.name)
                pushed = True
            if isinstance(node, ast.Compare):
                for cmp_node in [node.left, *node.comparators]:
                    name = getattr(cmp_node, "id", None)
                    if (
                        isinstance(name, str)
                        and name.startswith("ACP_BACKEND_")
                        and not name.startswith("ACP_BACKENDS_")
                        and scope
                    ):
                        seen.add((rel, scope[-1]))
            for child in ast.iter_child_nodes(node):
                visit(child)
            if pushed:
                scope.pop()

        visit(tree)

    stale = sorted(set(_DECLARED_IDENTITY_TESTS) - seen)
    assert not stale, f"prune these dead _DECLARED_IDENTITY_TESTS entries: {stale}"


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_merge_card_kept_prompt_rule_is_kiro_only(backend: str) -> None:
    """H5: only the Kiro "kept the prompt" contract consumes an unlanded merge card.

    The turn below left before landing after a real ``end_turn``: on kiro-cli
    and on KAS (the default, which also runs the Kiro CLI pick) the live
    session kept the prompt, so its card is consumed. No other harness has been
    checked against that contract, so its card stays queued and a wrong guess
    sends it twice instead of losing it.
    """
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_runner import STOP_REASON_END_TURN
    from kiro_crew.dashboard.chat_turn.turn_stats import _merge_cards_reached_the_model

    turn = SimpleNamespace(
        client=providers_acp.AcpProvider(acp_backend=backend),
        _turn_lands=False,
        _empty_verdict_left_prompt_unanswered=False,
        _compaction_completed=False,
        _had_empty_response_verdict=False,
        _recovering_compaction=False,
        _stop_reason=STOP_REASON_END_TURN,
        _terminal_synthetic=False,
        _turn_emitted=True,
        needs_conversation_discard=False,
        needs_session_reset=False,
    )
    assert _merge_cards_reached_the_model(turn) is (backend in ACP_BACKENDS_KIRO_FAMILY)

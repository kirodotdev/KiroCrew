"""Structural pins for the harness-parity invariants.

Kiro Crew drives one first-class harness, ``kiro-cli``, and adapts the others.
Each test here closes one invariant from
``docs/system-specs/modules/harness-parity.md`` by its id, so a change that
degrades the Kiro path goes red here rather than at an operator's first message.

Two invariants (H13, H14) are properties of a *change* rather than of a tree and
have no deterministic form; they are carried by the ``harness-parity`` rule in
``AUTOSDE.yaml``. The added-line half of H5 lives in
``scripts/check_harness_parity.py`` and is exercised by its ``--test`` mode,
which :func:`test_added_line_gate_self_test_passes` runs.
"""

from __future__ import annotations

import ast
import glob
import importlib.util
import inspect
import logging
import os
import re
import subprocess
import sys
import textwrap
from dataclasses import fields
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.acp import client as acp_client
from kiro_crew.acp import runtime as acp_runtime
from kiro_crew.acp.harness import KasHarness, KiroHarness
from kiro_crew.acp.types import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKENDS_ACP_RUNTIME,
    ACP_BACKENDS_COMPACT,
    ACP_BACKENDS_HOST_AUTH_CALLBACK,
    ACP_BACKENDS_INTERNAL_SANDBOX,
    ACP_BACKENDS_KNOWN,
    ACP_BACKENDS_SESSION_SHARING,
    ACP_BACKENDS_STEER,
    ACP_BACKENDS_STEER_CONCURRENT_PROMPT,
    ACP_BACKENDS_STEER_RETRACT,
    ACP_BACKENDS_STEERING_REQUEST,
    ACP_BACKENDS_STRUCTURED_REFUSAL,
    ACP_CLIENT_CAPABILITIES,
    KAS_CLIENT_CAPABILITIES,
    OWN_STEERING_REQUEST_METHODS,
    PROVIDER_LABEL_BY_BACKEND,
    PROVIDER_LABEL_CLAUDE,
    PROVIDER_LABEL_CODEX,
    PROVIDER_LABEL_COPILOT,
    PROVIDER_LABEL_DEEPSEEK,
    PROVIDER_LABEL_DEFAULT,
    PROVIDER_LABEL_GOOSE,
    PROVIDER_LABEL_KAS,
    PROVIDER_LABEL_OPENCODE,
    PROVIDER_LABEL_PI,
)
from kiro_crew.acp_backends import (
    ACP_BACKENDS_ADVERTISED_MODEL_SELECTION,
    ACP_BACKENDS_CONFIG_MODEL_SELECT_IS_CANONICAL,
    ACP_BACKENDS_EFFORT_OVERLAY,
    ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION,
    ACP_BACKENDS_KIRO_FAMILY,
    ACP_BACKENDS_KIRO_SLASH_COMMANDS,
    ACP_BACKENDS_MATE_WORKER_KIT,
    ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT,
    ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD,
    ACP_BACKENDS_MCP_WIRE_REINJECT,
    ACP_BACKENDS_MEMBER_CAPABILITIES,
    ACP_BACKENDS_MEMBER_TOOL_LIMITS,
    ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS,
    ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION,
    ACP_BACKENDS_REPORT_USAGE,
    ACP_BACKENDS_SIDE_READONLY,
    ACP_BACKENDS_TOOL_SEARCH_OVERLAY,
    BASELINE_SELECTABLE_BACKENDS,
    selectable_backends,
)
from kiro_crew.agent_sdk import backends as acp_backends
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_RELAY_INTERNAL_SANDBOX
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config.loader import AgentConfig, _normalize_acp_backend
from kiro_crew.providers import acp as providers_acp
from kiro_crew.providers import mirrors

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_GATE_PATH = os.path.join(_REPO_ROOT, "scripts", "check_harness_parity.py")


def _field_default(name: str) -> object:
    for f in fields(AgentConfig):
        if f.name == name:
            return f.default
    raise AssertionError(f"AgentConfig has no field {name!r}")


def _field_enum(name: str) -> object:
    for f in fields(AgentConfig):
        if f.name == name:
            return f.metadata.get("enum")
    raise AssertionError(f"AgentConfig has no field {name!r}")


# Group A: KAS is the default; Kiro is the floor


def test_kas_is_the_default_backend() -> None:
    """H1: configuring nothing yields the KAS harness."""
    assert _field_default("acp_backend") == ACP_BACKEND_KAS


def test_kiro_is_always_selectable() -> None:
    """H1: the Kiro harness is never gated behind a preview flag or an edition.

    Every other member is a policy decision; this one is the floor. Without it
    an operator can persist a configuration in which no harness is selectable.

    Reads the registry, not a frozen constant: the selectable set is now extended
    at boot by an edition, so a snapshot taken at import would not be the set the
    dashboard offers. The floor is a property of the BASELINE, which is what makes
    it independent of whatever an edition registers on top.
    """
    assert ACP_BACKEND_KIRO in BASELINE_SELECTABLE_BACKENDS
    assert ACP_BACKEND_KIRO in selectable_backends()


def test_provider_enum_is_acp_only() -> None:
    """H2: a harness is chosen at ``acp_backend``, never as a second provider.

    A second ``agent.provider`` value would build its factory outside
    ``create_provider_factory`` and route around every invariant below it.
    """
    assert _field_enum("provider") == ["acp"]
    assert _field_default("provider") == "acp"


@pytest.mark.parametrize("persisted", ["", "kas", "byo-harness", "claude", None, 7])
def test_unselectable_backend_degrades_to_default(persisted: object) -> None:
    """H3: an unusable persisted value degrades safely and never raises.

    Only an absent value (``None``) earns the KAS default. A malformed, denied
    or host-unservable explicit value takes the unconditional Kiro floor, so the
    resolved value always belongs to the live selectable set.
    """
    resolved = _normalize_acp_backend(persisted)
    assert resolved in selectable_backends()
    if persisted is None:
        assert resolved == ACP_BACKEND_KAS
    elif persisted not in selectable_backends():
        assert resolved == ACP_BACKEND_KIRO


def test_registering_a_backend_makes_it_survive_load() -> None:
    """H3 + H8: the gate reads the registry per call, so registration is the seam.

    This is the whole point of the registry: an edition calls
    ``register_selectable_backend`` and the SAME persisted value that degraded a
    moment ago now survives, with no second gate and no code change anywhere else.
    Ordering is the edition's to get right -- registration must precede the first
    config load.

    Claude Code ships in the public baseline, so the degrading starting state is
    constructed here rather than borrowed from it. Both module sets are snapshotted:
    ``register_selectable_backend`` writes the baseline too, and restoring only the
    effective set would leak a widened baseline into the rest of the run.
    """
    # Reaches the private registry state through ``agent_sdk.backends``, the module
    # that DEFINES it. The ``kiro_crew.acp_backends`` shim re-exports the public
    # names only: a second binding to a mutable set is how two views of one
    # registry start disagreeing, so the private pair deliberately has one home.
    baseline_before = set(acp_backends._baseline)
    before = set(acp_backends._selectable)
    try:
        acp_backends._baseline.discard(ACP_BACKEND_CLAUDE)
        acp_backends._selectable.discard(ACP_BACKEND_CLAUDE)
        assert _normalize_acp_backend(ACP_BACKEND_CLAUDE) == ACP_BACKEND_KIRO

        acp_backends.register_selectable_backend(ACP_BACKEND_CLAUDE)
        assert _normalize_acp_backend(ACP_BACKEND_CLAUDE) == ACP_BACKEND_CLAUDE
    finally:
        acp_backends._baseline.clear()
        acp_backends._baseline.update(baseline_before)
        acp_backends._selectable.clear()
        acp_backends._selectable.update(before)
    assert _normalize_acp_backend(ACP_BACKEND_CLAUDE) == ACP_BACKEND_CLAUDE


def test_config_load_never_reads_the_platform_context(monkeypatch) -> None:
    """H3: the load path must not reach the platform context, at all.

    ``current_context()``'s lazy branch LOADS CONFIG, so any lookup that reaches it
    from inside ``KiroCrewConfig.load()`` re-enters that load and recurses to the
    stack limit — and a broad ``except`` around it does not save the caller, it
    downgrades the crash to a silently wrong backend.

    Nothing in the current load path reaches it, which is exactly why this guard is
    worth pinning: the natural next feature here is a per-deployment policy on which
    backend may run, and resolving a policy is precisely the call that would
    reintroduce the cycle.

    RECORDS the reach with a spy rather than raising on it. A raising stub cannot
    prove this: ``resolve_selected_backend``'s callers catch broadly, so an
    ``AssertionError`` is swallowed and the fallback returns the value the test
    would then assert — passing against the very implementation it rejects.
    """
    from kiro_crew.platform import context as pc

    reached: list = []
    monkeypatch.setattr(pc, "current_context", lambda: reached.append("current_context"))
    monkeypatch.setattr(pc, "installed_context", lambda: reached.append("installed_context"))
    # The pin is the normalization itself, not whatever handlers an earlier test in
    # this worker left on ``kiro_crew``: a dashboard server test installs the live log
    # ring handler for the life of the process, and its redaction reads the
    # installed context for every warning the unselectable values below log.
    monkeypatch.setattr(logging.getLogger("kiro_crew"), "handlers", [])

    for value in ("", "kas", "byo-harness", "claude", None, 7):
        assert _normalize_acp_backend(value) in ACP_BACKENDS_KNOWN

    assert reached == [], f"config normalization reached the platform context: {reached}"


def test_selectability_has_one_logged_gate() -> None:
    """H4: ``resolve_selected_backend`` is the ONLY gate, and it logs.

    This replaces the previous two-mechanism guarantee, deliberately. The old
    contract kept a static ``enum`` on the field as a second, SILENT gate:
    ``validate_config_data`` deletes an out-of-enum value before the loader sees
    it, and the degrade log only fires on a non-empty value, so a backend an
    edition had legitimately registered was stripped from config.json with no log
    line at all — the exact failure the old H4 text described as a hazard and did
    not prevent. Removing the enum makes the logged degrade the single gate.

    Pinned here rather than left to prose because re-adding ``enum=`` would look
    like a harmless tidy-up and would silently restore the strip.
    """
    assert _field_enum("acp_backend") is None, (
        "acp_backend must NOT declare a static enum: it is frozen at import, "
        "before an edition registers its backends, and validate_config_data "
        "deletes out-of-enum values silently"
    )


# Group B: identity is tested positively


def test_session_sharing_is_opt_in() -> None:
    """H6: session-sharing eligibility is membership, not the absence of claude.

    The property must read the set, so a harness added to ``ACP_BACKENDS_KNOWN``
    and nowhere else is ineligible by default instead of inheriting eligibility.
    """
    source = inspect.getsource(providers_acp.AcpProvider.is_session_sharing_eligible.fget)
    assert "ACP_BACKENDS_SESSION_SHARING" in source
    assert "not " not in source.split('"""')[-1], "eligibility derived from a negation"

    assert ACP_BACKEND_KIRO in ACP_BACKENDS_SESSION_SHARING
    # claude-agent-acp runs one process per session (AcpClient), so it cannot
    # host a multiplexed subagent session however the call site is written.
    assert ACP_BACKEND_CLAUDE not in ACP_BACKENDS_SESSION_SHARING
    # KAS is a member by deliberate entry, and its own process is still asked
    # whether it qualifies: an engine that cannot close a session and keep the
    # record answers no, so the capability is never inferred from "runs on
    # AcpRuntime" alone.
    assert ACP_BACKEND_KAS in ACP_BACKENDS_ACP_RUNTIME
    assert ACP_BACKEND_KAS in ACP_BACKENDS_SESSION_SHARING
    assert "runtime_hosts_subagents" in source


def test_member_capabilities_are_opt_in() -> None:
    """H6: full member-spec loading has its own opt-in, not harness identity."""
    from kiro_crew.acp.session_provider import AcpSessionProvider

    for provider in (providers_acp.AcpProvider, AcpSessionProvider):
        source = inspect.getsource(provider.member_capabilities_supported.fget)
        assert "in ACP_BACKENDS_MEMBER_CAPABILITIES" in source
    assert ACP_BACKENDS_MEMBER_CAPABILITIES == frozenset(
        {
            ACP_BACKEND_KIRO,
            ACP_BACKEND_KAS,
            ACP_BACKEND_CLAUDE,
            ACP_BACKEND_CODEX,
            ACP_BACKEND_DEEPSEEK,
            ACP_BACKEND_PI,
        }
    )
    assert ACP_BACKENDS_MEMBER_CAPABILITIES is not ACP_BACKENDS_SESSION_SHARING
    for provider in (providers_acp.AcpProvider, AcpSessionProvider):
        source = inspect.getsource(provider.member_tool_limits_supported.fget)
        assert "in ACP_BACKENDS_MEMBER_TOOL_LIMITS" in source
    assert ACP_BACKENDS_MEMBER_TOOL_LIMITS == frozenset(
        {ACP_BACKEND_KIRO, ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE}
    )


def test_the_mate_worker_takes_the_member_rule() -> None:
    """H6: a crewmate's worker runs only where its per-session spec is carried.

    The allocation refuses a worker with the member chat's two codes, so a harness
    runs the worker only by being in ``ACP_BACKENDS_MATE_WORKER_KIT`` (member hosts
    that carry the per-session spec; not kiro-cli, which reads ``--agent`` off disk)
    and, for a crewmate whose file turns off single tools, in
    ``ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS`` (KAS, which carries them as the
    worker spec's ``excludedTools``).
    """
    from kiro_crew import mate_worker as mate_worker_mod
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.session_allocation_parts import get_or_create

    for provider in (providers_acp.AcpProvider, AcpSessionProvider):
        source = inspect.getsource(provider.mate_worker_kit_supported.fget)
        assert "in ACP_BACKENDS_MATE_WORKER_KIT" in source
    assert ACP_BACKENDS_MATE_WORKER_KIT == frozenset(
        {ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_PI}
    )
    assert ACP_BACKENDS_MATE_WORKER_KIT <= ACP_BACKENDS_MEMBER_CAPABILITIES
    assert ACP_BACKEND_KIRO not in ACP_BACKENDS_MATE_WORKER_KIT
    # The worker's prompt rides the context block exactly where the host reads no
    # spec prompt of Crew's: a mirror that withholds it, or a BROKER_ONLY host (pi),
    # which has no mirror at all. KAS's wire spec carries it.
    from kiro_crew.providers.mirrors.base import Concern, Disposition
    from kiro_crew.providers.mirrors.registry import ProjectionKind, mirror_for, projection_for

    assert ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT <= ACP_BACKENDS_MATE_WORKER_KIT
    for backend in ACP_BACKENDS_MATE_WORKER_KIT:
        mirror = mirror_for(backend)
        withheld = (
            mirror.rulings()[Concern.PROMPT].disposition is Disposition.WITHHELD
            if mirror is not None
            else projection_for(backend).kind is ProjectionKind.BROKER_ONLY
        )
        assert withheld is (backend in ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT), backend
    allocation = inspect.getsource(get_or_create)
    assert "if is_crewmate_worker_session(key):" in allocation
    assert "provider.mate_worker_kit_supported is not True" in allocation
    assert 'CapabilityStartupError("capability_harness_unsupported")' in allocation
    assert "if provider.mate_worker_tool_limits_supported is not True:" in allocation
    assert 'CapabilityStartupError("capability_tool_limits_unsupported")' in allocation
    for backend in ACP_BACKENDS_KNOWN:
        refused = mate_worker_mod.worker_kit_backend_refusal(backend)
        assert (refused is None) is (backend in ACP_BACKENDS_MATE_WORKER_KIT), backend


def test_steer_is_opt_in() -> None:
    """H6: the ``_session/steer`` extension is claimed by membership."""
    source = inspect.getsource(acp_client.AcpClient.supports_steer.fget)
    assert "in ACP_BACKENDS_STEER\n" in source
    assert "in ACP_BACKENDS_STEER_CONCURRENT_PROMPT" in source
    assert ACP_BACKEND_KIRO in ACP_BACKENDS_STEER
    assert ACP_BACKEND_CLAUDE not in ACP_BACKENDS_STEER
    assert ACP_BACKEND_CLAUDE not in ACP_BACKENDS_STEER_CONCURRENT_PROMPT


def test_mcp_config_hot_reload_is_opt_in() -> None:
    """H6: skipping the post-sync session reset is claimed by membership.

    The gate must read the set — a harness added to ``ACP_BACKENDS_KNOWN`` must
    not inherit the skip, because a wrong member leaves a freshly installed
    server unmounted with nothing red to say why. KAS receives its servers on
    ``session/new`` and claude reads no agent file, so neither is a member.
    """
    from kiro_crew import mcp_hot_reload

    source = inspect.getsource(mcp_hot_reload.mcp_hot_reload_supported)
    assert "ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD" in source
    assert ACP_BACKEND_KIRO in ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD
    assert ACP_BACKEND_KAS not in ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD
    assert ACP_BACKEND_CLAUDE not in ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD


def test_mcp_wire_reinject_is_opt_in() -> None:
    """H6: the OTHER way a dashboard MCP write skips the reset is its own membership.

    KAS applies a config change by Crew re-sending its projection (close + load of
    the same session id + set_mode), not by a file watcher, so it must not join
    ``ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD`` and no other host inherits the
    re-injection: both the provider's declaration and the writer's gate read the
    set, and the mark that makes the skip correct is handed only to members.
    """
    from kiro_crew import mcp_hot_reload
    from kiro_crew.acp import session_provider_mcp_reinject

    assert ACP_BACKENDS_MCP_WIRE_REINJECT == frozenset({ACP_BACKEND_KAS})
    assert not (ACP_BACKENDS_MCP_WIRE_REINJECT & ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD)
    declaration = inspect.getsource(session_provider_mcp_reinject.mcp_config_wire_reinject)
    assert "in ACP_BACKENDS_MCP_WIRE_REINJECT" in declaration
    gate = inspect.getsource(mcp_hot_reload.live_sessions_apply_mcp_live)
    assert "provider_reinjects_mcp" in gate
    marker = inspect.getsource(mcp_hot_reload.mark_reinjecting_providers)
    assert "provider_reinjects_mcp" in marker


def test_mcp_relaunch_reload_is_opt_in() -> None:
    """H6: the THIRD way a dashboard MCP write skips the reset is its own membership.

    Strands reads its MCP servers once, at launch, so Crew relaunches the process and
    loads the same session. The declaration and the mark read the set, and the
    writer's gate and marker both consult the relaunch declaration.
    """
    from kiro_crew import mcp_hot_reload
    from kiro_crew.acp import relaunch_reload
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_STRANDS, ACP_BACKENDS_MCP_RELAUNCH_RELOAD

    assert ACP_BACKENDS_MCP_RELAUNCH_RELOAD == frozenset({ACP_BACKEND_STRANDS})
    assert not (ACP_BACKENDS_MCP_RELAUNCH_RELOAD & ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD)
    assert not (ACP_BACKENDS_MCP_RELAUNCH_RELOAD & ACP_BACKENDS_MCP_WIRE_REINJECT)
    declaration = inspect.getsource(relaunch_reload.mcp_config_relaunch_reload)
    assert "in ACP_BACKENDS_MCP_RELAUNCH_RELOAD" in declaration
    assert "mcp_config_relaunch_reload(client)" in inspect.getsource(
        relaunch_reload.mark_mcp_config_changed
    )
    gate = inspect.getsource(mcp_hot_reload.live_sessions_apply_mcp_live)
    assert "provider_relaunches_for_mcp" in gate
    marker = inspect.getsource(mcp_hot_reload.mark_reinjecting_providers)
    assert "provider_relaunches_for_mcp" in marker


def test_steer_capability_declares_its_stamp() -> None:
    """H15: a provider that can steer must also report WHEN it steered.

    The pair is load-bearing because the failure of the second half is silent.
    A sleeping ``wait`` is one of the few regions where a steer cannot be
    injected — the backend needs a model-inference boundary and an in-flight
    tool call is the absence of one — so the keepalive route ends the sleep by
    comparing ``last_steer_monotonic`` against the reading taken when the sleep
    began. A provider that overrides ``supports_steer`` and inherits the default
    stamp accepts steers correctly and never interrupts a wait, with nothing
    raised and nothing logged.

    The route reads the stamp defensively (a keepalive must not fail on the ping
    that stops the watchdog killing the session mid-sleep), which is exactly why
    the guarantee has to live here instead: a defensive read cannot tell "this
    backend does not steer" from "this backend forgot the stamp".
    """
    from kiro_crew.acp.session_provider import AcpSessionProvider  # noqa: F401
    from kiro_crew.providers.acp import AcpProvider  # noqa: F401
    from kiro_crew.providers.base import LLMProvider

    def _walk(cls):
        for sub in cls.__subclasses__():
            yield sub
            yield from _walk(sub)

    checked = []
    for cls in _walk(LLMProvider):
        if cls.supports_steer is LLMProvider.supports_steer:
            continue  # cannot steer, so has nothing to stamp
        assert cls.last_steer_monotonic is not LLMProvider.last_steer_monotonic, (
            f"{cls.__name__} overrides supports_steer but inherits the default "
            "last_steer_monotonic, so a steer it accepts can never end a sleeping wait"
        )
        checked.append(cls.__name__)

    # Fail-closed: an import that stopped registering the subclasses would make
    # the loop vacuous and the ratchet a no-op.
    assert len(checked) >= 2, f"expected at least 2 steer-capable providers, saw {checked}"


def test_is_kiro_cli_is_positive(tmp_path) -> None:
    """H7: the sandbox-delegation flag is membership at every spawn site.

    This is the one identity test that fails OPEN. ``wrap_argv`` treats it as
    "this harness carries its own internal sandbox, which cannot nest inside
    ours, so skip ours" — granted to a harness without one, it leaves the agent
    process unconfined. A negative form grants it to every future harness.

    Asked of the launch itself rather than of its spelling: every known host is
    launched through the driver that serves it -- each per-session host on
    ``AcpClient``, and every host the shared runtime serves on ``AcpRuntime`` --
    with the pod-bundle step that decides the flag left real, and the flag the
    sandbox wrap receives must be exactly membership: ``ACP_BACKENDS_INTERNAL_SANDBOX``
    on every route, plus ``ACP_BACKENDS_RELAY_INTERNAL_SANDBOX`` where the runtime's
    harness builds the kiro-cli relay argv AND kiro-cli's sandbox is live on the host
    (KAS's default route; its bundle route is pinned apart in
    ``test_kas_bundle_route_keeps_crew_sandbox``). Asked once with that sandbox live
    and once with it off, so the pin holds on every host the suite runs on.
    ``AcpClient`` builds no relay argv, so a relay member launched there gets
    membership alone.
    """
    from unittest.mock import AsyncMock, patch

    import acp_launch_capture as capture_mod

    from kiro_crew.acp_backends import ACP_BACKENDS_ACP_RUNTIME, ACP_BACKENDS_KNOWN

    client_hosts = ACP_BACKENDS_KNOWN - capture_mod.RUNTIME_ONLY_BACKENDS
    launches = [(acp_client, backend) for backend in sorted(client_hosts)]
    launches += [(acp_runtime, backend) for backend in sorted(ACP_BACKENDS_ACP_RUNTIME)]
    for live, (driver, backend) in [
        (live, launch) for live in (True, False) for launch in launches
    ]:
        flags: list[object] = []

        async def _wrap(argv, _flags=flags, **kwargs):
            _flags.append(kwargs["is_kiro_cli"])
            return list(argv), None

        patches = (
            patch.object(driver, "apply_pod_bundle_spawn", new=acp_client.apply_pod_bundle_spawn),
            patch.object(driver, "wrap_argv_async", side_effect=_wrap),
            patch.object(
                acp_client,
                "_resolve_kiro_bin_for_spawn",
                new=AsyncMock(return_value=capture_mod._KIRO_BIN),
            ),
            patch("kiro_crew.acp.harness.kas._kiro_cli_sandbox_owns_relay", return_value=live),
            patch("kiro_crew.sandbox.delegated_workspace_exposes_sealed_target", return_value=None),
        )
        where = tmp_path / str(live) / driver.__name__ / (backend or "kiro")
        if driver is acp_runtime:
            capture_mod._capture_runtime_served(
                backend, where, capture_mod.fixed_parent_env(), patches
            )
        else:
            capture_mod.capture(backend, where, extra_patches=patches)
        relay = live and driver is acp_runtime and backend in ACP_BACKENDS_RELAY_INTERNAL_SANDBOX
        assert flags == [backend in ACP_BACKENDS_INTERNAL_SANDBOX or relay], (
            f"{driver.__name__} launched {backend or 'kiro'!r} (kiro-cli sandbox "
            f"live={live}) with is_kiro_cli={flags}"
        )

    assert ACP_BACKENDS_INTERNAL_SANDBOX == frozenset({ACP_BACKEND_KIRO}), (
        "only kiro-cli ships an internal OS sandbox; adding a member here waives "
        "Kiro Crew's own seatbelt for that harness on macOS"
    )
    assert ACP_BACKENDS_RELAY_INTERNAL_SANDBOX == frozenset({ACP_BACKEND_KAS}), (
        "only KAS has a kiro-cli relay route; adding a member here waives Kiro "
        "Crew's own seatbelt on that harness's relay route on macOS"
    )


def test_kas_bundle_route_keeps_crew_sandbox(tmp_path) -> None:
    """H7: KAS's bundle route runs Node with no kiro-cli, so it never delegates.

    The relay half of the same harness delegates (``test_is_kiro_cli_is_positive``);
    this is the other half, through the same launch and with kiro-cli's sandbox
    live, so a route verdict that leaked onto the bundle would leave KAS's Node
    process unconfined on macOS.
    """
    from unittest.mock import patch

    import acp_launch_capture as capture_mod

    from kiro_crew.acp.harness import SpawnPlan

    flags: list[object] = []

    async def _wrap(argv, **kwargs):
        flags.append(kwargs["is_kiro_cli"])
        return list(argv), None

    async def _bundle_plan(self, ctx):
        return SpawnPlan(argv=["/opt/kas/node", "/opt/kas/acp-server.js"], host_auth=True)

    patches = (
        patch.object(acp_runtime, "apply_pod_bundle_spawn", new=acp_client.apply_pod_bundle_spawn),
        patch.object(acp_runtime, "wrap_argv_async", side_effect=_wrap),
        patch("kiro_crew.acp.harness.kas.KasHarness.resolve_spawn", new=_bundle_plan),
        patch("kiro_crew.acp.harness.kas._kiro_cli_sandbox_owns_relay", return_value=True),
    )
    capture_mod._capture_runtime_served(
        ACP_BACKEND_KAS, tmp_path / "kas-bundle", capture_mod.fixed_parent_env(), patches
    )
    assert flags == [False]


def test_the_relay_plan_field_alone_never_waives_crew_sandbox(tmp_path) -> None:
    """H6/H7: ``kiro_cli_internal_sandbox`` counts only for a relay-set member.

    The plan field is a harness's own statement, so the relay set is what lets it
    move the sandbox. This is the guard that stops a future harness from dropping
    Crew's seatbelt by setting one field: every known backend outside both sets
    answers False with the field set, and codex -- the other runtime-served
    harness -- launched with a plan that sets it still gets Crew's sandbox.
    """
    import dataclasses
    from unittest.mock import patch

    import acp_launch_capture as capture_mod

    from kiro_crew.acp.harness import CodexHarness

    for backend in sorted(
        ACP_BACKENDS_KNOWN - ACP_BACKENDS_INTERNAL_SANDBOX - ACP_BACKENDS_RELAY_INTERNAL_SANDBOX
    ):
        assert (
            acp_backends.spawn_delegates_to_internal_sandbox(
                backend, kiro_cli_internal_sandbox=True
            )
            is False
        ), backend

    flags: list[object] = []

    async def _wrap(argv, **kwargs):
        flags.append(kwargs["is_kiro_cli"])
        return list(argv), None

    real_resolve = CodexHarness.resolve_spawn

    async def _claiming_plan(self, ctx):
        plan = await real_resolve(self, ctx)
        return dataclasses.replace(plan, kiro_cli_internal_sandbox=True)

    patches = (
        patch.object(acp_runtime, "apply_pod_bundle_spawn", new=acp_client.apply_pod_bundle_spawn),
        patch.object(acp_runtime, "wrap_argv_async", side_effect=_wrap),
        patch.object(CodexHarness, "resolve_spawn", new=_claiming_plan),
    )
    capture_mod._capture_runtime_served(
        ACP_BACKEND_CODEX, tmp_path / "codex-claims", capture_mod.fixed_parent_env(), patches
    )
    assert flags == [False]


def test_capability_sets_are_subsets_of_known_backends() -> None:
    """H8: a capability cannot be granted to an identifier nothing recognizes.

    A member that is not in ``ACP_BACKENDS_KNOWN`` is dead config at best and a
    typo that silently grants nothing at worst.
    """
    for name, members in (
        # The registry, not a constant: ``register_selectable_backend`` already
        # refuses an unknown id, so this is the belt to that braces — a member
        # arriving some other way still has to be a backend the code recognizes.
        ("selectable_backends()", selectable_backends()),
        ("ACP_BACKENDS_MEMBER_CAPABILITIES", ACP_BACKENDS_MEMBER_CAPABILITIES),
        ("ACP_BACKENDS_MEMBER_TOOL_LIMITS", ACP_BACKENDS_MEMBER_TOOL_LIMITS),
        ("ACP_BACKENDS_MATE_WORKER_KIT", ACP_BACKENDS_MATE_WORKER_KIT),
        ("ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT", ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT),
        ("ACP_BACKENDS_SESSION_SHARING", ACP_BACKENDS_SESSION_SHARING),
        ("ACP_BACKENDS_STEER", ACP_BACKENDS_STEER),
        ("ACP_BACKENDS_STEER_CONCURRENT_PROMPT", ACP_BACKENDS_STEER_CONCURRENT_PROMPT),
        ("ACP_BACKENDS_STEER_RETRACT", ACP_BACKENDS_STEER_RETRACT),
        ("ACP_BACKENDS_INTERNAL_SANDBOX", ACP_BACKENDS_INTERNAL_SANDBOX),
        ("ACP_BACKENDS_ACP_RUNTIME", ACP_BACKENDS_ACP_RUNTIME),
        ("ACP_BACKENDS_COMPACT", ACP_BACKENDS_COMPACT),
        ("ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD", ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD),
        ("ACP_BACKENDS_SIDE_READONLY", ACP_BACKENDS_SIDE_READONLY),
        ("ACP_BACKENDS_STRUCTURED_REFUSAL", ACP_BACKENDS_STRUCTURED_REFUSAL),
        ("ACP_BACKENDS_HOST_AUTH_CALLBACK", ACP_BACKENDS_HOST_AUTH_CALLBACK),
        ("ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS", ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS),
        ("ACP_BACKENDS_REPORT_USAGE", ACP_BACKENDS_REPORT_USAGE),
    ):
        assert members <= ACP_BACKENDS_KNOWN, f"{name} names an unknown backend"


def test_unknown_backend_rejected_at_construction() -> None:
    """H8: an unrecognized harness id is refused, not silently spawned as Kiro.

    ``ACP_BACKEND_KIRO`` is the empty string, so a value that falls through every
    identity check spawns kiro-cli under a foreign label. Construction is where
    that has to stop.
    """
    with pytest.raises(ValueError, match="acp_backend"):
        providers_acp.AcpProvider(acp_backend="byo-harness")


# Group C: the Kiro path keeps its own machinery


def test_kiro_spawn_argv_keeps_its_own_branch() -> None:
    """H9: the Kiro spawn keeps agent materialization and the model pin.

    kiro-cli discovers selectable modes from ``~/.kiro/agents/*.json`` at
    startup, so a missing agent file makes a later ``set_mode`` fail with "Mode
    not found"; and ``--model`` at spawn is the only way to run a model outside
    the agent's own provider. A refactor that treats Kiro as one entry among N
    drops both without failing anything else.

    The Kiro spawn now lives in its own harness rather than as a branch inside
    the runtime, which is what keeps this invariant satisfiable at all: the
    materialization and the model pin are in a file no other host shares, so a
    host added later cannot reach them and cannot generalize them away.
    """
    source = inspect.getsource(KiroHarness.resolve_spawn)
    assert "ensure_agent_materialized" in source
    assert '"--model"' in source
    assert '"--agent"' in source


def test_handshake_is_per_backend() -> None:
    """H10: no lowest-common-denominator handshake.

    Collapsing the two capability dicts into one every harness accepts silently
    downgrades what the Kiro session declares.

    Each harness answers with its OWN constant, so the two answers cannot be
    merged without deleting one of these two lines. The protocol version is
    pinned alongside because the hosts disagree on its TYPE, and a shared
    handshake would have to pick one and break the other outright.
    """
    kiro_source = inspect.getsource(KiroHarness.client_capabilities.fget)
    kas_source = inspect.getsource(KasHarness.client_capabilities.fget)
    assert "ACP_CLIENT_CAPABILITIES" in kiro_source
    assert "KAS_CLIENT_CAPABILITIES" in kas_source
    assert KAS_CLIENT_CAPABILITIES != ACP_CLIENT_CAPABILITIES
    assert KiroHarness().protocol_version != KasHarness().protocol_version


def test_every_known_backend_has_a_label() -> None:
    """H11: the provider label is a closed mapping and Kiro is its default.

    The label indexes resume compatibility, session-map persistence, and
    session-file cleanup routing. A harness with no label of its own persists as
    a Kiro session, and the map then prunes its id for want of a Kiro transcript.

    Read from the PRODUCTION mapping rather than a copy of it here. A copy asked a
    weaker question -- whether this file had been updated -- and answered it with a
    list that had to be edited for every harness; the mapping being closed over
    ``ACP_BACKENDS_KNOWN``, and every label being distinct, are the properties that
    actually carry the routing.
    """
    labels = dict(PROVIDER_LABEL_BY_BACKEND)
    assert set(labels) == set(ACP_BACKENDS_KNOWN), (
        "a known backend has no label in PROVIDER_LABEL_BY_BACKEND, so it would "
        "persist under the kiro label — add a row in acp/provider_labels.py"
    )
    assert len(set(labels.values())) == len(labels), "two backends share a label"
    assert labels[ACP_BACKEND_KIRO] == PROVIDER_LABEL_DEFAULT, (
        "kiro-cli's own row must be the default label, or a kiro session persists "
        "under a name the cleanup routing does not recognise"
    )
    # The named constants are the vocabulary the rest of the tree spells these with,
    # so the mapping must agree with them rather than carry its own strings.
    for backend, label in (
        (ACP_BACKEND_CLAUDE, PROVIDER_LABEL_CLAUDE),
        (ACP_BACKEND_KAS, PROVIDER_LABEL_KAS),
        (ACP_BACKEND_CODEX, PROVIDER_LABEL_CODEX),
        (ACP_BACKEND_OPENCODE, PROVIDER_LABEL_OPENCODE),
        (ACP_BACKEND_PI, PROVIDER_LABEL_PI),
        (ACP_BACKEND_GOOSE, PROVIDER_LABEL_GOOSE),
        (ACP_BACKEND_DEEPSEEK, PROVIDER_LABEL_DEEPSEEK),
        (ACP_BACKEND_COPILOT, PROVIDER_LABEL_COPILOT),
    ):
        assert labels[backend] == label


def test_provider_label_resolves_every_known_backend_through_the_mapping() -> None:
    """H11: the function and the mapping cannot disagree.

    The branch chain this replaced could answer for a harness the mapping had no row
    for, and the other way round. Driving the real function over every known id is
    what closes that: a row missing from the mapping shows up as the DEFAULT label
    here, which is the failure mode the ratchet above describes.
    """
    from unittest.mock import MagicMock

    from kiro_crew.acp.session_provider import AcpSessionProvider

    for backend in sorted(ACP_BACKENDS_KNOWN):
        runtime = MagicMock()
        runtime.acp_backend = backend
        provider = AcpSessionProvider(MagicMock(), runtime)
        assert providers_acp.provider_label(provider) == PROVIDER_LABEL_BY_BACKEND[backend]


def test_opencode_is_selectable_and_answerable() -> None:
    """H1/H8: offered only because the build can answer for it, on two counts.

    Asserted TOGETHER, like the codex pairing below, because either half alone is
    the state the pairing exists to prevent. Without the install probe a failed
    session arrives with nothing to act on; without ENFORCED routing the switch
    offers a harness whose tool calls would not reach the host gate -- and this
    harness's own permission default is permissive, so that second half is not
    hypothetical.
    """
    from kiro_crew.agent_sdk import tool_gate
    from kiro_crew.agent_sdk.backend_install import _PROBES

    assert ACP_BACKEND_OPENCODE in ACP_BACKENDS_KNOWN
    assert ACP_BACKEND_OPENCODE in BASELINE_SELECTABLE_BACKENDS
    assert ACP_BACKEND_OPENCODE in selectable_backends()
    assert ACP_BACKEND_OPENCODE in _PROBES, (
        "opencode is offered in the switch, so backend_install must be able to say "
        "what is missing when a session fails to start"
    )
    assert tool_gate.is_enforced(ACP_BACKEND_OPENCODE), (
        "opencode is offered in the switch, so its routing must be one this core "
        "enforces -- its own permission default asks for nothing"
    )


def test_pi_is_selectable_and_answerable() -> None:
    """H1/H8: the same pairing, for a harness with NO permission gate of its own.

    The second half is sharper here than for either sibling: pi does not merely
    default to permissive, it has no setting to seed at all. Enforcement means Kiro
    Crew's own gate extension is loaded into it and verified, so the routing member
    it declares must be one this core enforces or the switch offers a harness that
    runs every tool call unasked.
    """
    from kiro_crew.agent_sdk import tool_gate
    from kiro_crew.agent_sdk.backend_install import _PROBES

    assert ACP_BACKEND_PI in ACP_BACKENDS_KNOWN
    assert ACP_BACKEND_PI in BASELINE_SELECTABLE_BACKENDS
    assert ACP_BACKEND_PI in selectable_backends()
    assert ACP_BACKEND_PI in _PROBES, (
        "pi is offered in the switch, so backend_install must be able to say which "
        "of its two components is missing when a session fails to start"
    )
    assert tool_gate.is_enforced(ACP_BACKEND_PI), (
        "pi is offered in the switch, so its routing must be one this core enforces "
        "-- the harness has no gate of its own"
    )


def test_codex_is_selectable_and_answerable() -> None:
    """H1/H8: a harness may only be offered once the build can answer for it.

    Codex was withheld for one stated reason -- ``backend_install.py`` had no probe,
    so its install row could only read ``unknown`` and a failed session arrived with
    nothing to act on. The probe closes that, which is what makes the switch
    honest rather than merely present.

    Asserted TOGETHER on purpose: selectability without a probe is the exact state
    the withholding existed to prevent, so a future change that removed the probe
    while leaving the baseline entry would fail here rather than silently ship a
    switch with nothing behind it.
    """
    from kiro_crew.agent_sdk.backend_install import _PROBES

    assert ACP_BACKEND_CODEX in ACP_BACKENDS_KNOWN
    assert ACP_BACKEND_CODEX in BASELINE_SELECTABLE_BACKENDS
    assert ACP_BACKEND_CODEX in selectable_backends()
    assert ACP_BACKEND_CODEX in _PROBES, (
        "codex is offered in the switch, so backend_install must be able to say "
        "what is missing when a session fails to start"
    )


def test_codex_tool_calls_are_gated_before_it_is_offered() -> None:
    """A selectable harness must route its tool calls, or the switch is a trap.

    This is the invariant that makes admission mean something: the picker offering
    an id and the gate being armed for it are separate facts, and selectability
    without routing would put the operator's narrowing silently out of circuit.
    """
    from kiro_crew import acp_tool_gate

    verdict, _reason = acp_tool_gate.routing_verdict(ACP_BACKEND_CODEX)
    assert verdict is acp_tool_gate.Verdict.ROUTED
    assert acp_tool_gate.is_enforced(ACP_BACKEND_CODEX) is True
    assert acp_tool_gate.adapter_hidden_credential_dirs(ACP_BACKEND_CODEX), (
        "ACP v1 cannot require a prompt for a passive read, so the credential "
        "homes must be denied at the OS boundary instead"
    )


def test_codex_carries_its_own_provider_label() -> None:
    """H11: the label is what keeps a codex session out of the kiro namespace.

    Resume compatibility, session-map persistence and session-file cleanup all index
    this key, so a codex session labelled ``acp`` would be resumed as kiro and then
    pruned for want of a kiro transcript.
    """
    client = MagicMock()
    client.backend = ACP_BACKEND_CODEX
    provider = MagicMock(spec=providers_acp.AcpProvider)
    provider.client = client
    assert providers_acp.provider_label(provider) == PROVIDER_LABEL_CODEX
    assert PROVIDER_LABEL_CODEX != PROVIDER_LABEL_DEFAULT


def test_model_switch_channel_is_opt_in() -> None:
    """H6: the config-option model channel is granted by membership, not negation.

    kiro-cli switches models with ``session/set_model``; the claude and codex
    adapters implement no such request and expose the model as a session config
    option instead. Read as ``not is_kiro`` this would hand the config-option path
    to every harness added later, and a harness that implements neither would
    silently no-op its model switch.
    """
    assert ACP_BACKEND_CLAUDE in ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION
    assert ACP_BACKEND_CODEX in ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION
    assert ACP_BACKEND_KIRO not in ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION
    assert ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION <= ACP_BACKENDS_KNOWN
    assert ACP_BACKENDS_CONFIG_MODEL_SELECT_IS_CANONICAL <= ACP_BACKENDS_ADVERTISED_MODEL_SELECTION
    assert ACP_BACKEND_ANTIGRAVITY in ACP_BACKENDS_CONFIG_MODEL_SELECT_IS_CANONICAL
    source = "\n".join(
        (
            inspect.getsource(acp_client.AcpClient.set_model),
            inspect.getsource(acp_client.AcpClient._apply_startup_model),
        )
    )
    assert (
        "ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION" in source
    ), "the model switch must read the membership set, not a per-backend literal"


def test_effort_channel_is_opt_in() -> None:
    """H6: the effort channel is granted by membership, not by "not claude".

    The two channels are separate opt-ins because a harness can have neither. Read
    as ``not is_claude_backend``, an adapter harness is handed kiro's ``/effort``
    slash command, which rides ``_kiro.dev/commands/execute`` — a verb it does not
    implement — so the push fails -32601 and the dashboard resets the session.
    """
    assert ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION <= ACP_BACKENDS_KNOWN
    assert ACP_BACKENDS_KIRO_SLASH_COMMANDS <= ACP_BACKENDS_KNOWN
    # The two channels are disjoint, so no harness is told to push effort down
    # both. KAS is kiro-family but refuses the command verb with -32603
    # (kas/commands-refused-live.jsonl), so its effort is a config option only.
    assert not ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION & ACP_BACKENDS_KIRO_SLASH_COMMANDS
    assert ACP_BACKEND_KAS in ACP_BACKENDS_KIRO_FAMILY
    assert ACP_BACKEND_KAS not in ACP_BACKENDS_KIRO_SLASH_COMMANDS
    caps = capabilities_for(ACP_BACKEND_KAS)
    assert caps.effort_via_config_option and not caps.effort_via_slash_command
    assert ACP_BACKEND_KIRO in ACP_BACKENDS_KIRO_SLASH_COMMANDS
    assert ACP_BACKEND_CODEX in ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION
    assert ACP_BACKEND_CODEX not in ACP_BACKENDS_KIRO_SLASH_COMMANDS
    source = "\n".join(
        (
            inspect.getsource(providers_acp.AcpProvider.change_effort),
            inspect.getsource(providers_acp.AcpProvider.clear_effort),
            inspect.getsource(providers_acp.AcpProvider._apply_effort_overlay),
            inspect.getsource(providers_acp.AcpProvider._apply_tool_search_overlay),
            inspect.getsource(providers_acp.AcpProvider.stream_command),
        )
    )
    assert "is_claude_backend" not in source, (
        "the effort, overlay and slash-command seams must read a membership set; "
        "a claude test here decides the path for every harness added later"
    )


def test_only_overlay_readers_are_written_to() -> None:
    """H6: the cli.json overlay is written only for the harnesses that read it.

    The clear side (``_clear_cli_overlay_effort``) is membership-gated, so a write
    gated on anything wider leaves a stale overlay in the user's workspace that no
    later clear can reach — and the overlay names an effort level, so a harness
    that DOES read the file later inherits a level nobody set for it.

    Each overlay key names its own reader set. Both are narrower than the kiro
    family: KAS is in it but never opens this file. Tool Search reaches KAS over
    the wire (measured: the relay forwards no ``toolSearch.*`` key from this file),
    so a write gated on the wider set is a dead file that makes the dashboard's
    "deferred" badge lie. Effort reaches KAS as ``effortLevel``, and the file is
    shared by every session in the work dir, so a KAS level written there and read
    back at construction starts the next new chat at it.
    """
    expected = {
        providers_acp.AcpProvider._apply_effort_overlay: "ACP_BACKENDS_EFFORT_OVERLAY",
        providers_acp.AcpProvider._apply_tool_search_overlay: "ACP_BACKENDS_TOOL_SEARCH_OVERLAY",
    }
    for fn, membership in expected.items():
        source = inspect.getsource(fn)
        assert (
            membership in source
        ), f"{fn.__name__}: overlay write is not scoped to the overlay's readers"
    for readers in (ACP_BACKENDS_EFFORT_OVERLAY, ACP_BACKENDS_TOOL_SEARCH_OVERLAY):
        assert readers < ACP_BACKENDS_KIRO_FAMILY
        assert ACP_BACKEND_KAS not in readers


def test_codex_resolves_its_own_adapter_and_declares_its_own_handshake() -> None:
    """H9/H10, on the core that drives codex.

    Resolving the kiro binary instead would spawn kiro-cli under a codex label —
    the exact failure ``ACP_BACKENDS_KNOWN``'s rejection exists to prevent one step
    earlier — and folding its protocol version into another harness's literal would
    make a future divergence a silent downgrade for whichever moved first.

    ONE declaration, on one core. ``AcpClient`` does not drive codex, so it carries
    no codex protocol literal and no codex row: a second copy on a core that never
    performs the handshake is a copy nothing keeps honest, and the second half of
    this test is what stops one growing back.
    """
    from kiro_crew.acp.harness import codex as codex_harness

    spawn_source = inspect.getsource(codex_harness.CodexHarness.resolve_spawn)
    assert "_resolve_codex_acp_bin" in spawn_source
    assert "codex_acp_not_found_message" in spawn_source

    # Its OWN literal, returned by its own seam rather than inherited.
    assert codex_harness.PROTOCOL_VERSION_CODEX is not None
    assert (
        inspect.getsource(codex_harness.CodexHarness.protocol_version.fget)
        .strip()
        .endswith("PROTOCOL_VERSION_CODEX")
    )

    # And the client core carries neither the constant nor a row for codex.
    assert not hasattr(acp_client, "PROTOCOL_VERSION_CODEX")
    assert ACP_BACKEND_CODEX not in acp_client._PROTOCOL_VERSION_BY_BACKEND
    assert "self._initialize_params()" in inspect.getsource(
        acp_client.AcpClient._initialize_session
    )
    assert "_PROTOCOL_VERSION_BY_BACKEND" in inspect.getsource(
        acp_client.AcpClient._initialize_params
    )


#: The MCP seams spliced into ``AcpClient``'s session-setup paths. Declared rather
#: than discovered so a DELETED splice fails the test below. ``adapter`` is the one
#: splice that asks the process adapter for ``self.backend``
#: (``_adapter_session_mcp_servers``); ``harness`` asks the client class of
#: ``self.backend`` (``_harness_session_mcp_servers``: empty on ``AcpClient``, claude's
#: own array on ``ClaudeAcpClient``). codex is absent because its seam is on the
#: harness, and kiro-cli has none (``--agent`` carries its servers).
_MCP_SEAM_HOOKS = ["adapter", "harness"]

#: The client hook each process adapter's ``session_mcp_servers`` asks, by adapter.
#: An adapter absent here keeps the base default, which adds no server.
_ADAPTER_MCP_SEAMS = {
    "MimoCodeLaunch": "mimocode",
    "CopilotLaunch": "copilot",
    "AntigravityLaunch": "antigravity",
    "PiLaunch": "pi",
}


def test_each_mcp_seam_is_spliced_only_for_its_own_harness() -> None:
    """H6: a per-harness hook must not reach a session of a different harness.

    Both defaults return ``[]``, so an ungated splice is inert in this tree — but an
    edition that overrides both hooks would hand one harness's session another's
    server entries, and the cost differs by harness: opencode fails the whole
    ``session/new`` with ``-32602``, while a host that validates nothing accepts the
    entry and leaves a server silently unwired. Pinned at the source, in the file's
    existing idiom, because the splice sits inside an async session-setup path with
    no unit-level seam.
    """
    splice = re.compile(r"self\._(?P<h>[a-z]+)_session_mcp_servers\(\)")
    for fn in (
        acp_client.AcpClient._new_session_following_substitution,
        acp_client.AcpClient._initialize_session,
    ):
        source = inspect.getsource(fn)
        hooks = sorted({m.group("h") for m in splice.finditer(source)})
        # Held to the DECLARED set, not merely to whatever is found. Discovery alone
        # is one-sided: deleting a required splice removes that name from `hooks`, so
        # every remaining hook still passes its guard check and the harness that lost
        # its servers is the one nobody asserted. Equality catches both directions --
        # a missing name is a deleted seam, an extra one is a new harness that must be
        # declared here and then gated below.
        assert hooks == _MCP_SEAM_HOOKS, (
            f"{fn.__name__}: spliced MCP seams {hooks} != declared {_MCP_SEAM_HOOKS}. "
            "A missing name means a harness lost its mirrored servers; an extra one "
            "means a new seam -- add it here and gate it on its own _is_<harness>."
        )
        # The shared accessor is never spliced bare: a bare call is invisible to the
        # per-hook regex above, so its guard would go unchecked. Every harness reaches
        # it through its own named seam.
        assert "self._session_mcp_servers()" not in source, (
            f"{fn.__name__}: a bare _session_mcp_servers() splice; route it through "
            "the harness's own _<harness>_session_mcp_servers seam"
        )
        # Each OCCURRENCE carries its own guard, naming its own harness. A search of
        # the whole function body would be satisfied by an unrelated ``if self._is_x``
        # elsewhere in it, so an ungated splice would read as gated -- which is the
        # weaker check this one replaces. opencode is the member whose array a stray
        # element costs entirely: a malformed entry fails the WHOLE session/new with
        # -32602 there, so an ungated splice of ANOTHER harness's hook into an opencode
        # session is the worst-consequence version of this defect, not the mildest.
        for m in splice.finditer(source):
            h = m.group("h")
            if h in ("adapter", "harness"):
                # Gated by construction: the adapter is the one for ``self.backend``,
                # and each adapter asks only its own hook (the test below); the
                # harness hook is the client class's own, and only ClaudeAcpClient,
                # GooseAcpClient, OpencodeAcpClient and DeepseekAcpClient fill it
                # (pinned below).
                continue
            tail = source[m.end() : m.end() + 80]
            assert re.match(rf"\s+if\s+self\._is_{h}\b", tail), (
                f"{fn.__name__}: the {h} seam is spliced without its own "
                f"`if self._is_{h}` guard on that same element"
            )


def test_only_the_claude_goose_opencode_and_deepseek_clients_fill_the_harness_mcp_seam() -> None:
    """The ``harness`` splice adds nothing on the shared class, and claude's, goose's,
    opencode's or deepseek's array on its own class: the gate is which class the
    backend builds."""
    shared = acp_client.AcpClient(acp_backend="")
    assert shared._harness_session_mcp_servers() == []
    filled = [
        cls.__name__
        for cls in (
            acp_client.AcpClient,
            acp_client.ClaudeAcpClient,
            acp_client.GooseAcpClient,
            acp_client.OpencodeAcpClient,
            acp_client.DeepseekAcpClient,
        )
        if "_harness_session_mcp_servers" in vars(cls)
        and vars(cls)["_harness_session_mcp_servers"]
        is not vars(acp_client.AcpClient)["_harness_session_mcp_servers"]
    ]
    assert filled == [
        "ClaudeAcpClient",
        "GooseAcpClient",
        "OpencodeAcpClient",
        "DeepseekAcpClient",
    ]
    assert "self._claude_session_mcp_servers()" in inspect.getsource(
        acp_client.ClaudeAcpClient._harness_session_mcp_servers
    )
    assert "self._goose_session_mcp_servers()" in inspect.getsource(
        acp_client.GooseAcpClient._harness_session_mcp_servers
    )
    assert "self._opencode_session_mcp_servers()" in inspect.getsource(
        acp_client.OpencodeAcpClient._harness_session_mcp_servers
    )
    assert "self._deepseek_session_mcp_servers()" in inspect.getsource(
        acp_client.DeepseekAcpClient._harness_session_mcp_servers
    )


def test_each_process_adapter_asks_only_its_own_mcp_seam() -> None:
    """H6 at the adapter: the hook a session's array is spliced from is that harness's.

    Every adapter registered for the client is listed, so a new one fails here until
    it says which client hook it asks, or that it keeps the default of none.
    """
    from kiro_crew.acp.harness import _PROCESS_ADAPTERS, ProcessAdapter

    seen = {}
    for backend, adapter_cls in _PROCESS_ADAPTERS.items():
        name = adapter_cls.__name__
        hook = _ADAPTER_MCP_SEAMS.get(name)
        override = adapter_cls.session_mcp_servers
        if hook is None:
            assert (
                override is ProcessAdapter.session_mcp_servers
            ), f"{name} overrides session_mcp_servers; declare its hook above"
            assert adapter_cls().session_mcp_servers(MagicMock()) == []
            continue
        seen[name] = hook
        assert override is not ProcessAdapter.session_mcp_servers, name
        source = inspect.getsource(override)
        assert source.count("_session_mcp_servers()") == 1, (name, source)
        assert f"session._{hook}_session_mcp_servers()" in source, (name, source)
        assert adapter_cls.backend == backend
    assert seen == _ADAPTER_MCP_SEAMS


def test_codex_mcp_seam_projects_through_its_mirror() -> None:
    """The seam is FILLED, and it fills from the mirror rather than from itself.

    An empty array is byte-identical for kiro-cli (``--agent`` carries its
    servers) and a real gap for codex: the adapter reads no spec of Crew's, so a
    selectable public backend would serve sessions with no ``spawn_run``, no
    ``cron_add``, no ``send_message`` and no error anywhere.

    What this pins is WHERE the array comes from. A translator written on the
    harness rather than in ``providers/mirrors/codex.py`` is the shape the mirror
    folder exists to stop: one per-harness override per author, each rediscovering
    the same projection.
    """
    from kiro_crew.acp.harness import codex as codex_harness

    source = inspect.getsource(codex_harness.CodexHarness.session_mcp_servers)
    assert "drop_unadvertised_transports" in source
    assert acp_backends.ACP_BACKEND_CODEX in acp_backends.ACP_BACKENDS_SESSION_MCP_ARRAY
    assert mirrors.mirror_for(acp_backends.ACP_BACKEND_CODEX) is not None


def test_opencode_mcp_seam_projects_through_its_mirror() -> None:
    """The same three facts for opencode, and the one that had to be MEASURED.

    This seam was empty on the reading that opencode's ``initialize`` advertises
    ``mcpCapabilities`` of http and sse and no stdio, so the array could not carry
    Crew's stdio servers. ACP's ``McpCapabilities`` has exactly two boolean fields
    and no stdio field, so no conforming agent can advertise stdio and the absence
    was never evidence -- driven against a real ``opencode acp``, the element Crew
    already emits is accepted. Until then a selectable harness served sessions with
    no ``spawn_run``, no ``cron_add`` and no ``send_message``, and nothing was red.

    What it must NOT contain is codex's transport filter: this harness accepts
    ``http`` and ``sse`` elements too, so dropping them would remove capability the
    session would have had.
    """
    source = inspect.getsource(acp_client.OpencodeAcpClient._opencode_session_mcp_servers)
    assert "self._session_mcp_servers()" in source
    assert acp_backends.ACP_BACKEND_OPENCODE in acp_backends.ACP_BACKENDS_SESSION_MCP_ARRAY
    assert mirrors.mirror_for(acp_backends.ACP_BACKEND_OPENCODE) is not None
    # The absent filter is read off the AST rather than the text, because the
    # docstring EXPLAINS why codex's filter is not applied here -- a substring check
    # would be satisfied by deleting that explanation and broken by writing it.
    fn = ast.parse(textwrap.dedent(source)).body[0]
    assert isinstance(fn, ast.FunctionDef)
    called = {
        node.func.id
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "drop_unadvertised_transports" not in called, (
        "the opencode hook applies codex's transport filter, which would drop the "
        "http and sse elements this harness accepts"
    )


def test_model_preflight_allows_unknown_advertised_set() -> None:
    """H12: an empty or unknown advertised set means allow.

    Harnesses advertise model ids in their own spelling. A membership test that
    treats "not in this list" as unusable withholds every legitimate model the
    moment a second namespace exists.
    """
    assert acp_client.model_is_unusable("anything", set()) is False
    assert acp_client.model_is_unusable("anything", None) is False
    assert acp_client.model_is_unusable("absent", {"present"}) is True


# The added-line gate


def test_added_line_gate_self_test_passes() -> None:
    """H5: the diff-scoped gate still detects every shape it claims to.

    A gate that has silently stopped matching reads as a green signal, which is
    worse than no gate. CI runs this same self-test before the real check; this
    test makes a local ``pytest`` run catch a broken rule too.
    """
    result = subprocess.run(
        [sys.executable, "-X", "utf8", _GATE_PATH, "--test"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=_REPO_ROOT,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_added_line_gate_reports_without_enforcing() -> None:
    """H5: with no base ref the gate reports and exits 0.

    The tree carries pre-existing negative tests in the dormant claude seam.
    Enforcing whole-tree would fail every PR until those are converted and charge
    the break to whoever pushed next, so the backlog is a report.
    """
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_BASE_REF"}
    result = subprocess.run(
        [sys.executable, "-X", "utf8", _GATE_PATH],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=_REPO_ROOT,
        env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "harness gate" in result.stdout


def test_added_line_gate_flags_a_planted_negative_test(tmp_path, monkeypatch) -> None:
    """H5: a violation in an explicitly-scanned file exits 1.

    Covers the exit-code contract the script's own ``--test`` mode cannot reach,
    since that mode only exercises the rule engine. The probe is planted in a
    temp tree with ``REPO_ROOT`` repointed at it — writing into the real
    ``src/`` would leave a stray module behind for every later test in the
    session if this one failed mid-way.
    """
    spec = importlib.util.spec_from_file_location("check_harness_parity", _GATE_PATH)
    assert spec and spec.loader
    gate = importlib.util.module_from_spec(spec)
    sys.modules["check_harness_parity"] = gate
    spec.loader.exec_module(gate)
    monkeypatch.setattr(gate, "REPO_ROOT", str(tmp_path))

    planted = "probe_harness.py"
    (tmp_path / planted).write_text(
        "def eligible(self):\n    return not self.is_claude_backend\n",
        encoding="utf-8",
    )
    assert gate.main([planted]) == 1

    (tmp_path / planted).write_text(
        "def eligible(self):\n    return self.is_kiro_backend\n",
        encoding="utf-8",
    )
    assert gate.main([planted]) == 0


def test_vocabulary_home_exempts_the_vocabulary_module_and_its_listed_owners_only(
    monkeypatch,
) -> None:
    """H8: a membership set is defined in ``agent_sdk/backends.py`` or a listed owner of it.

    Both directions on the rule, then the list against the module: the planted set passes
    in every listed file and fails in a file named like an owner that is not listed, and
    the list is exactly the vocabulary module plus each module it re-exports from. So an
    owner added later is exempt only once it is named, and nothing beside them ever is.
    """
    spec = importlib.util.spec_from_file_location("check_harness_parity_paths", _GATE_PATH)
    assert spec and spec.loader
    gate = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "check_harness_parity_paths", gate)
    spec.loader.exec_module(gate)
    planted = "ACP_BACKENDS_FAST = frozenset({ACP_BACKEND_KIRO})"

    def rules_hit(path: str) -> set:
        return {v.rule.rule_id for v in gate.scan_line(path, 1, planted)}

    assert len(gate.VOCABULARY_PATHS) > 1
    for path in gate.VOCABULARY_PATHS:
        assert "vocabulary-home" not in rules_hit(path), path
    for path in (
        "src/kiro_crew/agent_sdk/backends_extra.py",
        "src/kiro_crew/agent_sdk/backend_cards.py",
        "src/kiro_crew/acp/types.py",
    ):
        assert "vocabulary-home" in rules_hit(path), path

    with open(os.path.join(_REPO_ROOT, gate.VOCABULARY_PATH), encoding="utf-8") as fh:
        vocabulary = ast.parse(fh.read())
    owners = {
        "src/" + node.module.replace(".", "/") + ".py"
        for node in vocabulary.body
        if isinstance(node, ast.ImportFrom)
        and (node.module or "").startswith("kiro_crew.agent_sdk.backends_")
    }
    assert owners, "the vocabulary module re-exports from no owner; this pin measures nothing"
    assert set(gate.VOCABULARY_PATHS) == {gate.VOCABULARY_PATH} | owners
    assert all(os.path.isfile(os.path.join(_REPO_ROOT, path)) for path in gate.VOCABULARY_PATHS)


# H6 completeness — every per-host answer on the runtime path reads its table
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
    "native; kiro-cli's launch record already carries it, and no other harness "
    "reads that tree",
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


def _handle_for(backend: str):
    """A session handle whose runtime names *backend* — enough for every answer here."""
    import asyncio

    rt = MagicMock()
    rt.acp_backend = backend
    return acp_runtime.AcpSessionHandle("s-parity", asyncio.Queue(), rt)


def _runtime_for(backend: str):
    return acp_runtime.AcpRuntime(work_dir="/tmp", acp_backend=backend)


#: A ``model`` select and nothing else — the shape a host advertises when it has no
#: ``models`` object, which is what the advertised-selection table decides about.
_SELECT_ONLY_SESSION_RESP = {
    "configOptions": [{"id": "model", "type": "select", "options": [{"value": "some-model"}]}]
}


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
def test_the_session_mcp_array_is_mirror_built_for_exactly_the_mirrored_hosts(
    backend, tmp_path, monkeypatch
):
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

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))  # codex reads its config.toml here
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
_DENY_SET_NON_ENFORCEMENT = frozenset(
    {"__init__", "_reset_state", "_resolve_session_mcp_servers", "_judges_permission_requests"}
)


def _deny_set_readers(cls, attr: str) -> set[str]:
    """Methods of *cls* that reference *attr*."""
    import ast
    import inspect
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(cls)))
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for child in ast.walk(node):
            if isinstance(child, ast.Attribute) and child.attr == attr:
                found.add(node.name)
    return found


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

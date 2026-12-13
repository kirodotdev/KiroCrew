"""Kiro BYO shared-process ACP harness for KiroCrew 0.15.0-rc.6+.

This file is installed as a separate harness module on purpose: KiroCrew keeps
one adapter per host, and Kiro BYO follows that owner-module boundary rather
than injecting a second implementation into ``harness/__init__.py``.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from kiro_crew import agent as agent_mod
from kiro_crew.acp import kas_agents, kas_permissions, launch
from kiro_crew.acp.harness._common import MembershipHarness
from kiro_crew.acp.harness.kas import mate_worker_projection, resolve_projected_spec
from kiro_crew.acp.harness.base import (
    NotificationAliases,
    SessionExtras,
    SpawnContext,
    SpawnPlan,
    TeardownPolicy,
)
from kiro_crew.acp.types import (
    ACP_BACKEND_KIRO_BYO,
    ACP_CLIENT_CAPABILITIES,
    METHOD_SESSION_CLOSE,
    METHOD_SESSION_UPDATE,
)
from kiro_crew.config import paths
from kiro_crew.platform.governance import may_skip_gate_now
from kiro_crew.mate_worker import MATE_WORKER_AGENT, WorkerKitUnreadable

__all__ = ["KiroByoHarness"]


def _project_allowed_tools(
    spec: dict[str, object],
    agent_id: str,
    *,
    extra_grants: tuple[str, ...] = (),
) -> list[str] | None:
    """Project Crew's filtered saved-spec grants for compatibility.

    The BYO ACP runtime still makes a fresh host permission request for every
    executable Native/MCP call. These fields do not grant local execution.
    """
    authored = spec.get("allowedTools")
    if not isinstance(authored, list) and not extra_grants:
        return None
    raw = list(authored) if isinstance(authored, list) else []
    raw.extend(grant for grant in extra_grants if grant not in raw)

    # Kiro BYO is a backend on which Crew fires saved-spec hooks.  A no-prompt
    # grant would otherwise skip those hooks entirely, so determine the hook
    # coverage from the same verified spec snapshot used for this projection.
    # If a future Crew changes the KAS policy
    # helpers, losing one must disable no-prompt grants, not crash session
    # startup or invent a weaker replacement classifier. Crew will then see
    # each session/request_permission and apply the active Normal/Reads/Trust
    # mode, policy ceiling and PreToolUse gate itself.
    hook_matchers_for = getattr(kas_agents, "pre_tool_hook_matchers", None)
    withhold_for_hooks = getattr(kas_permissions, "withhold_hook_gated_auto_approval", None)
    approved_caps = getattr(kas_permissions, "auto_approved_capabilities", None)
    classify_grants = getattr(kas_permissions, "allowed_tools_to_permissions", None)
    if not all(callable(fn) for fn in
               (hook_matchers_for, withhold_for_hooks, approved_caps, classify_grants)):
        return []
    hook_matchers = hook_matchers_for(agent_id, spec)
    projected: list[str] = []
    for value in raw:
        if not isinstance(value, str) or not value.strip():
            continue
        entry = value.strip()

        # The governance ceiling is authoritative at SESSION START, not merely
        # when the agent file was last written.  Stale/hand-edited grants must
        # not outlive a policy change.  may_skip_gate_now fails closed.
        if not may_skip_gate_now(entry):
            continue

        # Reuse Crew's own allowedTools classification rather than maintaining a
        # second security vocabulary in this third-party adapter.  In particular
        # it intentionally withholds unscoped shell/filesystem grants because a
        # skipped permission request would bypass Crew's deny and sensitive-path
        # floor.  Unknown entries likewise remain prompt-only.
        policy = classify_grants([entry], agent_id=agent_id)
        policy = withhold_for_hooks(
            policy,
            hook_matchers,
            agent_id=agent_id,
        )
        if not approved_caps(policy):
            continue
        projected.append(entry)

    return projected


def _require_supported_tools_settings(spec: dict[str, object]) -> None:
    """Do not silently drop saved-spec policy the shared BYO gate cannot carry.

    RC3's direct ACP toolsSettings allowlist gate is not evidence that the
    shared runtime stamps these restrictions onto BYO permission requests.
    Crew's spawn gate owns subagent.availableAgents independently of this
    mirror. Leave that field to Crew; refuse other nonempty settings until
    their actual shared-session enforcement is verified.
    """
    if "toolsSettings" not in spec:
        return
    settings = spec["toolsSettings"]
    if not isinstance(settings, dict):
        raise RuntimeError("Kiro BYO cannot verify malformed Crew toolsSettings; session refused")
    # The native Crew spawn gate canonicalizes its own aliases. Reuse that
    # exact function instead of maintaining a second alias table. A missing
    # helper or conflicting alias must not turn an unknown restriction into a
    # supported policy. The canonical subagent-only case needs no translation.
    if any(name != "subagent" for name in settings):
        try:
            from kiro_crew.platform.tools_settings_aliases import canonical_tools_settings
        except ImportError:
            raise RuntimeError("Kiro BYO cannot verify Crew toolsSettings enforcement; session refused") from None
        settings, dropped = canonical_tools_settings(settings)
        if dropped or not isinstance(settings, dict):
            raise RuntimeError("Kiro BYO cannot verify conflicting Crew toolsSettings; session refused")
    for name, value in settings.items():
        if isinstance(value, dict) and not value:
            continue
        if (name == "subagent" and isinstance(value, dict)
                and set(value) == {"availableAgents"}
                and isinstance(value["availableAgents"], list)
                and all(isinstance(item, str) and item.strip() for item in value["availableAgents"])):
            continue
        raise RuntimeError("Kiro BYO cannot verify Crew toolsSettings enforcement; session refused. "
                           "Use a harness that supports this saved-agent policy.")


def _project_worker_for_byo(spec: dict[str, object], prompt_dir: Path, session_key: str, *, mounted: bool) -> dict[str, object]:
    """Use Crew's worker projection, refusing policy BYO cannot enforce.

    KAS-only template hooks, permissions and toolsSettings must never be silently
    dropped when a Mate Worker is launched through BYO. This has no fallback to
    older KiroCrew worker behavior.
    """
    if not isinstance(session_key, str) or not session_key.strip():
        raise RuntimeError("Kiro BYO worker session key is missing; refusing base-kit fallback")
    from inspect import signature
    from kiro_crew.mate_worker import worker_session_spec

    if not {"refuse_spec_policy", "refuse_tool_limits", "mounted"}.issubset(signature(worker_session_spec).parameters):
        raise RuntimeError("Crew worker policy-refusal contract unavailable; BYO worker launch refused")
    literal = dict(spec)
    literal["prompt"] = kas_agents.resolve_prompt(
        spec, agent_id=MATE_WORKER_AGENT, agents_dir=prompt_dir,
    )
    # Mirror currently declares neither full nor partial Worker limits to Crew.
    # The second read must make exactly the same refusal (including App turns).
    return worker_session_spec(literal, session_key, refuse_spec_policy=True,
                               refuse_tool_limits=True, mounted=mounted)


def _bot_app_descriptor_spec(base: dict[str, object], handoff: object) -> dict[str, object]:
    """Use only Crew's already filtered, mounted app aliases, from the mirror read.

    Do not resolve App grants again: doing so overwrites Crew's generation fence.
    The normal resolver still owns prompt paths and author policy. If its base
    differs from the mirror read, refuse rather than combine inconsistent policy.
    """
    if not isinstance(handoff, tuple) or len(handoff) not in (3, 4):
        raise RuntimeError("Kiro BYO Bot projection snapshot missing")
    projected, snapshot, names = handoff[:3]
    if not isinstance(projected, dict) or not isinstance(names, tuple):
        raise RuntimeError("Kiro BYO Bot projection snapshot malformed")
    # These are the policy-bearing fields consumed by the descriptor and Crew
    # gate. A second base read may not silently weaken the first observation.
    for field in ("prompt", "systemPrompt", "allowedTools", "excludedTools",
                  "toolsSettings", "hooks", "permissions"):
        if base.get(field) != projected.get(field):
            raise RuntimeError("Kiro BYO Bot base policy changed; retry with a new session")
    raw = base.get("tools")
    current = projected.get("tools")
    if raw == "*":
        raw = ["*"]
    if current == "*":
        current = ["*"]
    if raw == current:
        return base
    if (not isinstance(raw, list) or not isinstance(current, list)
            or not all(isinstance(t, str) and t.strip() for t in raw + current)):
        raise RuntimeError("Kiro BYO Bot tool projection changed; retry with a new session")
    # Crew app projection only appends @app:server references. Every other
    # difference means these are not compatible observations of the base.
    if current[:len(raw)] != raw:
        raise RuntimeError("Kiro BYO Bot tool projection changed; retry with a new session")
    extras = current[len(raw):]
    mounted = {n for n in names if isinstance(n, str)}
    if any(not t.startswith("@") or ":" not in t[1:] or "/" in t[1:]
           or any(ch in t for ch in "*?[") for t in extras):
        raise RuntimeError("Kiro BYO Bot unexpected non-App tool projection")
    return {**base, "tools": [*raw, *(t for t in extras if t[1:] in mounted)]}


def _require_worker_projection_match(spec: dict[str, object], handoff: object) -> None:
    """The mirror's tool policy and descriptor must describe the same Worker.

    Crew resolves the Worker kit for the MCP array before the descriptor. The
    latter also resolves its literal prompt; compare policy-bearing fields,
    not the prompt representation. Never combine a stale mounted array with a
    differently authorized kit. Crew retains per-call deny/approval ownership.
    """
    if not isinstance(handoff, tuple) or len(handoff) not in (3, 4) or not isinstance(handoff[0], dict):
        raise RuntimeError("Kiro BYO Worker projection snapshot missing")
    projected = handoff[0]
    for field in ("tools", "excludedTools", "allowedTools", "mcpServers",
                  "toolsSettings", "hooks", "permissions", "includeMcpJson"):
        if spec.get(field) != projected.get(field):
            raise RuntimeError("Kiro BYO Worker policy changed; retry with a new session")


class KiroByoHarness(MembershipHarness):
    """API-native multi-session ACP host.

    Crew owns orchestration, saved-agent projection and approvals. Kiro BYO owns
    provider transport, its durable session record, and the local tool executor.
    """

    backend = ACP_BACKEND_KIRO_BYO

    # A Bot's saved spec is only useful if the session reports the SAME agent
    # as active after session/new OR session/load. The host invokes the
    # per-session lifecycle before it exposes the session to a user/worker.
    # This is deliberately independent of Routing.ACP_PERMISSION_GATE: the
    # backend must NOT masquerade as Routing.AGENT_SPEC to enable set_mode.
    per_session_state = True

    async def prepare_session(
        self, *, work_dir: str | Path, agent: str | None, model: str,
        session_key: str, channel_id: str, memory_mode: str,
        options: object = None,
    ) -> dict[str, object]:
        del work_dir, model, channel_id
        if not isinstance(agent, str) or not agent.strip():
            raise RuntimeError("Kiro BYO agent identity is unavailable; refusing unverified session")

        def option(name: str) -> object:
            return options.get(name) if isinstance(options, dict) else getattr(options, name, None)

        include = option("include_memory")
        permission = option("permission_mode")
        side = option("side_read_only")
        if ((include is not None and type(include) is not bool)
                or (side is not None and type(side) is not bool)):
            raise RuntimeError("Kiro BYO refused malformed Crew privacy flags")
        try:
            from kiro_crew.crew_mode import conductor_agents
        except ImportError:
            conductor = False
        else:
            # This is Crew's prepared ACP agent id. Role only vetoes a second
            # local scheduler while the host's own tools are still starting.
            conductor = agent in conductor_agents()
        role = "conductor" if conductor else None
        if role is None:
            try:
                from kiro_crew.members import is_member_session_key, is_crewmate_worker_session
            except ImportError:
                # Older host: retain the existing explicit agent/graph vetoes.
                pass
            else:
                # Use Crew's own in-memory slot/worker registry, not a prompt,
                # display name, or a parallel session-key parser. This only
                # removes local delegation authority; it grants no tools.
                if is_member_session_key(session_key) is True:
                    role = "bot"
                elif is_crewmate_worker_session(session_key) is True:
                    role = "worker"
        state = {
            "expected_agent": agent,
            "host_options": {
                "memory_mode": memory_mode if memory_mode in ("persistent", "incognito", "temporary") else "unknown",
                "include_memory": include if type(include) is bool else None,
                "permission_mode": permission if isinstance(permission, str) else None,
                "side_read_only": side is True,
                "orchestration_role": role,
            },
        }
        # Reuse Crew's closed channel classifier, not a parallel slot parser.
        # The raw session key never crosses ACP for attribution.
        try:
            from kiro_crew.messaging.link import telemetry_channel_of
            channel = telemetry_channel_of(session_key)
        except Exception:
            # Optional diagnostic metadata must not interrupt session startup.
            channel = ""
        if channel in ("cron", "subagent", "taskrunner", "workflow", "workflow_pool", "workflow_author", "consolidation", "heartbeat", "background", "secretary", "side", "thread", "dashboard", "cli"):
            state["host_options"]["attribution_channel"] = channel
        if agent == "kirocrew-lite":
            def read_background_pin() -> str:
                from kiro_byo.host.crew_linkage import explicit_background_model

                try:
                    from kiro_crew.config.loader import KiroCrewConfig

                    return explicit_background_model(KiroCrewConfig.load().agent.resolve_model("background"))
                except (ImportError, OSError, ValueError) as exc:
                    raise RuntimeError("Kiro BYO cannot read Crew background model configuration") from exc

            state["background_model"] = await asyncio.to_thread(read_background_pin)
        elif agent == "kirocrew-knowledge":
            def read_knowledge_pin() -> str:
                from kiro_byo.host.crew_linkage import explicit_background_model
                from kiro_crew.config.loader import KiroCrewConfig
                return explicit_background_model(KiroCrewConfig.load().knowledge.extraction_model)
            state["background_model"] = await asyncio.to_thread(read_knowledge_pin)
        return state

    def session_meta(
        self, state: dict[str, object], mcp_servers: list[dict[str, object]],
        *, zero_tools: bool = False, builtin_tools: tuple[str, ...] | None = None,
        stub_token: str = "",
    ) -> dict[str, object]:
        # A total ban and an empty built-in selection are distinct Crew
        # restrictions. Nonempty selections use backend-specific names; do not
        # guess a translation or mistake visibility for authorization.
        knowledge = state.get("expected_agent") in ("kirocrew-knowledge", "kirocrew-lite")
        state.pop("require_zero_tools", None)
        state.pop("require_no_native_tools", None)
        if (type(zero_tools) is not bool or
                (builtin_tools is not None and not (type(builtin_tools) is tuple and not builtin_tools))):
            raise RuntimeError("Kiro BYO cannot verify the separate Crew zero_tools/builtin_tools projection; session refused")
        if (knowledge or zero_tools) and mcp_servers:
            raise RuntimeError("Kiro BYO zero-tool session cannot mount MCP servers")
        del mcp_servers, stub_token
        # Crew shallow-merges these top-level keys after building _meta.kiro.
        meta = {"kiro-byo/session-options": state["host_options"]}
        if zero_tools:
            state["require_zero_tools"] = True
            meta["kiro-byo/zero-tools"] = True
        if builtin_tools == () and not (zero_tools or knowledge):
            state["require_no_native_tools"] = True
            meta["kiro-byo/no-native-tools"] = True
        if "background_model" in state:
            from kiro_byo.host.crew_linkage import BACKGROUND_MODEL_META

            meta[BACKGROUND_MODEL_META] = state["background_model"]
        return meta

    async def after_session_start(
        self, state: dict[str, object], session_id: str, resp: dict[str, object],
        *, send_request: object, close_session: object, agent_version: str = "",
    ) -> None:
        del agent_version
        # The BYO ACP child derives BOTH fields from the AgentProjection it
        # actually parsed, not from the host's requested source filename.
        # This check MUST happen on load too; a persisted conversation could
        # carry another identity after the saved spec changed.
        expected = state["expected_agent"]
        state.pop("zero_tool_session_id", None)
        state.pop("mode_validated", None)
        modes = resp.get("modes") if isinstance(resp, dict) else None
        current = modes.get("currentModeId") if isinstance(modes, dict) else None
        entries = modes.get("availableModes") if isinstance(modes, dict) else None
        advertised = (
            isinstance(entries, list)
            and any(isinstance(entry, dict) and entry.get("id") == expected for entry in entries)
        )
        if (expected in ("kirocrew-knowledge", "kirocrew-lite")
                or state.get("require_zero_tools") is True):
            meta = resp.get("_meta") if isinstance(resp, dict) else None
            kiro = meta.get("kiro") if isinstance(meta, dict) else None
            policy = kiro.get("byoSessionPolicy") if isinstance(kiro, dict) else None
            if (not isinstance(policy, dict) or policy.get("zeroTools") is not True
                    or (send_request is None and policy.get("confirmed") is not True)
                    or policy.get("hostToolApprovalRequired") is not True
                    or type(policy.get("version")) is not int or policy["version"] != 1
                    or resp.get("sessionId") != session_id):
                await close_session()
                raise RuntimeError("Kiro BYO zero-tool projection not confirmed")
        if state.get("require_no_native_tools") is True:
            meta = resp.get("_meta") if isinstance(resp, dict) else None
            kiro = meta.get("kiro") if isinstance(meta, dict) else None
            policy = kiro.get("byoSessionPolicy") if isinstance(kiro, dict) else None
            if (not isinstance(policy, dict) or policy.get("nativeToolsDisabled") is not True
                    or (send_request is None and policy.get("confirmed") is not True)
                    or policy.get("hostToolApprovalRequired") is not True
                    or type(policy.get("version")) is not int or policy["version"] != 1
                    or resp.get("sessionId") != session_id):
                await close_session()
                raise RuntimeError("Kiro BYO native-tool restriction not confirmed")
        if current != expected or not advertised:
            await close_session()
            raise RuntimeError(
                f"Kiro BYO refused unverified session {session_id}: expected agent "
                f"{expected!r}, ACP active={current!r}; session closed before first prompt"
            )
        if send_request is not None:
            meta = resp.get("_meta")
            kiro = meta.get("kiro") if isinstance(meta, dict) else None
            policy = kiro.get("byoSessionPolicy") if isinstance(kiro, dict) else None
            try:
                response_id = resp.get("sessionId")
                if response_id is not None and response_id != session_id:
                    raise RuntimeError("Kiro BYO replied for a different ACP session")
                if not isinstance(policy, dict) or type(policy.get("version")) is not int or policy["version"] != 1:
                    raise RuntimeError("Kiro BYO session policy negotiation unavailable")
                def verify_policy(received: object) -> None:
                    # This is a restriction acknowledgement, never a grant.
                    # Restore/parent inheritance may tighten the requested policy.
                    expected = state["host_options"]
                    if (not isinstance(received, dict)
                            or type(received.get("version")) is not int
                            or received["version"] != 1
                            or received.get("confirmed") is not True
                            or received.get("hostToolApprovalRequired") is not True
                            or type(received.get("sideReadOnly")) is not bool
                            or (received.get("includeMemory") is not None
                                and type(received["includeMemory"]) is not bool)):
                        raise RuntimeError("Kiro BYO session policy acknowledgement invalid")
                    ranks = {"persistent": 0, "incognito": 1, "temporary": 2, "unknown": 2}
                    actual_mode = received.get("memoryMode")
                    expected_mode = expected.get("memory_mode")
                    if (not isinstance(actual_mode, str) or actual_mode not in ranks
                            or ranks[actual_mode] < ranks.get(expected_mode, 2)
                            or (expected.get("side_read_only") is True and received["sideReadOnly"] is not True)
                            or (expected.get("include_memory") is False and received.get("includeMemory") is not False)):
                        raise RuntimeError("Kiro BYO session policy acknowledgement weakens Crew restrictions")
                    if (expected.get("orchestration_role") in ("conductor", "bot", "worker")
                            and received.get("orchestrationRole") != expected["orchestration_role"]):
                        raise RuntimeError("Kiro BYO session orchestration restriction was not acknowledged")
                if policy.get("confirmed") is True:
                    if response_id != session_id:
                        raise RuntimeError("Kiro BYO session policy did not identify its session")
                    verify_policy(policy)
                else:
                    # Older hosts or Core builds need the original per-handle handshake.
                    ack = await send_request("_kiro/session/host_options", {
                        "sessionId": session_id, "version": 1, "options": state["host_options"],
                    })
                    if isinstance(ack, dict) and "result" in ack:
                        ack = ack["result"]
                    if not isinstance(ack, dict) or ack.get("applied") is not True:
                        raise RuntimeError("Kiro BYO session policy was not acknowledged")
                    verify_policy(ack.get("byoSessionPolicy"))
            except (Exception, asyncio.CancelledError):
                await close_session()
                raise
        # This is set only after Crew received the ACP response and the
        # active agent matched the one Crew requested.  It is NOT a model-turn
        # success or a Bot/Worker permissions certification.
        state["mode_validated"] = True
        if expected in ("kirocrew-knowledge", "kirocrew-lite"):
            state["zero_tool_session_id"] = session_id


    async def adopt_session_spec(
        self, state: dict[str, object], consumed_spec: dict[str, object] | None,
    ) -> None:
        """Confirm saved Bot intent against the exact projection sent to BYO.

        Crew invokes this immediately before session/new or session/load. Its
        default projector confirmation lives inside a SESSION_CONFIG routing
        branch; BYO uses ACP_PERMISSION_GATE, so merely declaring the member
        capability does NOT make that confirmation run. Reuse the official
        digest verifier here, refuse stale/missing projections, and carry its
        verdict into the handle for Crew's loaded_stamp() check.
        """
        from kiro_crew.agent_capabilities import CapabilityError
        from kiro_crew.agent_capabilities_consumed import confirm_consumed_projection

        agent_id = state["expected_agent"]
        try:
            gaps = await asyncio.to_thread(
                confirm_consumed_projection, agent_id, consumed_spec,
            )
        except CapabilityError as exc:
            raise RuntimeError(
                f"Kiro BYO refused saved Bot spec for {agent_id!r}: {exc.code}"
            ) from exc
        if gaps is not None:
            state["confirmed_template"] = agent_id
            state["projection_gaps"] = tuple(gaps)

    def bind_session_handle(self, state: dict[str, object], handle: object) -> None:
        """Expose the verified BYO member projection to Crew's own startup gate.

        Never stamp an ordinary chat or a session without saved intent. The
        handle receives this *only* after BYO reported a matching active mode.
        """
        template = state.get("confirmed_template")
        if template:
            handle.confirmed_projection_template = template
            handle.capability_projection_gaps = state.get("projection_gaps", ())
        # A host-side marker is written only after session/new or load was
        # received, mode-attested, and the host created a usable handle.
        # Fail closed on missing runtime metadata, without disrupting chat.
        if state.get("mode_validated"):
            sid = state.get("zero_tool_session_id")
            if (state.get("expected_agent") == "kirocrew-lite" and isinstance(sid, str)
                    and sid and getattr(handle, "session_id", None) == sid):
                handle.byo_zero_tool_session_id = sid
            try:
                from kiro_byo.host_acp_evidence import record_host_session_acceptance
                record_host_session_acceptance()
            except Exception:
                # Evidence reporting is best-effort and must never break a
                # valid host session if an App/runtime upgrade is in flight.
                pass

    @staticmethod
    def _installed_runtime_root() -> Path:
        # This is the same site-packages as the active KiroCrew interpreter;
        # -I must be able to import this package without PYTHONPATH or .pth.
        return Path(__file__).resolve().parents[3] / "kiro_byo"

    @classmethod
    def _installed_app_home(cls) -> str:
        state_file = cls._installed_runtime_root() / "_bootstrap_state.json"
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
            home = state.get("kiro_byo_home") if isinstance(state, dict) else None
            if (not isinstance(home, str) or not home.strip()
                    or not Path(home).is_dir()):
                raise ValueError("installed BYO data home is missing")
            return str(Path(home).resolve())
        except (OSError, ValueError, TypeError) as exc:
            raise RuntimeError(
                "Kiro BYO installed runtime/data binding is invalid; "
                "open Kiro BYO > Integration and reinstall the integration. "
                "Do not delete your provider configuration or history."
            ) from exc


    async def resolve_spawn(self, ctx: SpawnContext) -> SpawnPlan:
        # BYO's Python package is copied into *this Crew interpreter's*
        # site-packages.  Check that exact location before handing a child to
        # Crew: otherwise a partially installed App dies as an opaque
        # AcpRuntimeDead during the initialize handshake.
        runtime_root = self._installed_runtime_root()
        required = ("__main__.py", "cli.py", "acp/__init__.py",
                    "acp/acp_adapter.py", "acp/acp_server.py", "_bootstrap_state.json")
        missing = [member for member in required if not (runtime_root / member).is_file()]
        if missing:
            raise RuntimeError(
                "Kiro BYO ACP runtime is incomplete next to KiroCrew. "
                f"Missing: {', '.join(missing)}. "
                "Open Kiro BYO > Settings > KiroCrew, run Install/Update "
                "integration and fully restart Crew. Your configuration and "
                "history do not need to be deleted."
            )

        _binary, argv, spawn_label, stderr_label = await launch.resolve_self_served_launch(
            self.backend
        )
        # A lingering KIRO_BYO_BIN from an older integration (or an inherited
        # environment) can otherwise override the registered Crew Python with
        # an unrelated executable.  BYO is installed in Crew's own Python:
        # the executable for this child must therefore be sys.executable.
        # Keep Crew's ordinary spawn/sandbox/approval lifecycle unchanged.
        crew_python = str(Path(sys.executable).resolve())
        # Crew may resolve KIRO_BYO_BIN or a stale argv through its registry.
        # Its ownership of SpawnPlan/sandbox is intact, but our self-served
        # command must be exact even when only the arguments were overridden.
        # In particular, -I is required to prevent PYTHONPATH/user-site leaks.
        argv = [crew_python, "-I", "-u", "-m", "kiro_byo", "acp"]
        self._installed_app_home()  # fail before spawn if its state is invalid
        # Evidence of an actual host-adapter invocation, not an ACP handshake.
        # A failure to write telemetry must not block the host's ACP launch.
        try:
            from kiro_byo.bootstrap_patch import _record_activation
            _record_activation()
        except (OSError, ValueError, ImportError):
            pass
        return SpawnPlan(argv=argv, spawn_label=spawn_label, stderr_label=stderr_label)

    def apply_spawn_env(
        self,
        env: dict[str, str],
        *,
        spawned_binary: str | None = None,
        cli_owned_auth: bool = False,
    ) -> None:
        # The installer owns this binding; app_data_dir's directory layout is
        # not a substitute for its recorded path, especially with custom Crew
        # data roots on Windows (C: program / D: data).
        env["KIRO_BYO_HOME"] = self._installed_app_home()

    @property
    def verifies_agent_activation(self) -> bool:
        # The projection is carried on session/new/load and acknowledged as the
        # active mode. There is no spawn-time --agent flag to re-verify.
        return False

    @property
    def protocol_version(self) -> object:
        return 1

    @property
    def client_capabilities(self) -> dict[str, object]:
        return ACP_CLIENT_CAPABILITIES

    async def session_extras(
        self,
        agent: str,
        *,
        work_dir: str | Path | None,
        mcp_gateway_overlay: object = None,
        member_dispatch: bool = False,
        crew_panel: bool = False,
        session_key: str = "",
        engine_features: object = None,
        worker_stub_names: frozenset[str] | None = None,
        session_cwd: str | Path | None = None,
        ssh_auth_sock_forwarded: bool = False,
        governance_app: str | None = None,
        byo_mirror_snapshot: object = None,
    ) -> SessionExtras:
        # Newer Crew task/scheduler paths supply engine_features. This adapter
        # does not own engine policy; Crew applies it outside the saved-agent
        # projection. Accept the named host argument rather than failing the
        # whole scheduled task before an ACP session can start. Never forward
        # it as model or tool permissions, and never swallow other unknown keys.
        # Crew 0.12.1 also passes worker_stub_names, session_cwd and
        # ssh_auth_sock_forwarded to every harness (see base.Harness). The
        # built-in kiro/codex adapters accept them without using them; BYO does
        # the same so session start no longer fails with a TypeError.
        _ = (engine_features, worker_stub_names, ssh_auth_sock_forwarded, governance_app)
        if not agent:
            return SessionExtras()
        # Crew's shared runtime may be rooted in a different workspace from
        # this session. Its MCP mirror uses session_work_dir, not _work_dir.
        # Resolve the Saved Agent and its governance at that same scope.
        if session_cwd is not None:
            work_dir = session_cwd

        def _build() -> tuple[list[dict[str, object]], object]:
            agent_mod.require_fork_governance(agent, work_dir)
            try:
                agent_mod.ensure_agent_materialized(agent)
            except Exception:
                pass
            try:
                snapshot = agent_mod.require_fresh_derived_spec(agent, work_dir)
            except agent_mod.DerivedSpecStale as exc:
                from kiro_crew.acp.session_handle import AcpRuntimeError

                raise AcpRuntimeError(str(exc)) from exc
            agents_dir = paths.kiro_agents_dir()
            # Crew's DerivedSpecSnapshot is an observation of the exact spec
            # that produced the MCP array. A newer verified snapshot cannot
            # vouch for an older array. Keep the first observation for Crew's
            # post-consume bracket, and refuse a changed or missing one.
            if byo_mirror_snapshot is not None:
                if not isinstance(byo_mirror_snapshot, tuple) or len(byo_mirror_snapshot) != 4:
                    raise RuntimeError("Kiro BYO malformed Crew MCP projection snapshot; session refused")
                projected, mirror_snapshot = byo_mirror_snapshot[:2]
                if snapshot is not None or mirror_snapshot is not None:
                    if (snapshot is None or mirror_snapshot is None
                            or snapshot.agent != mirror_snapshot.agent
                            or snapshot.fingerprint != mirror_snapshot.fingerprint
                            or snapshot.spec is None or snapshot.spec != mirror_snapshot.spec
                            or projected != mirror_snapshot.spec):
                        raise RuntimeError("Kiro BYO derived Agent projection changed; retry with a new session")
                    snapshot = mirror_snapshot
            if snapshot is not None and snapshot.spec is not None:
                spec, prompt_dir = snapshot.spec, agents_dir
            else:
                # Crew 0.12 keeps conductor/worker and mate-owned specs
                # outside the ordinary user agents directory.  Reuse Crew's
                # source-defined resolver so BYO sees the same governed spec as
                # KAS instead of silently widening to a default agent.
                spec, prompt_dir = resolve_projected_spec(agents_dir, agent, work_dir)
            if agent == "kirocrew-mate-conductor" and session_key:
                from kiro_crew.bot_chat_app_tools import carries_app_tools
                if carries_app_tools(agent, session_key, ACP_BACKEND_KIRO_BYO):
                    spec = _bot_app_descriptor_spec(spec, byo_mirror_snapshot)
            _require_supported_tools_settings(spec)
            if agent == MATE_WORKER_AGENT:
                try:
                    spec = _project_worker_for_byo(spec, prompt_dir, session_key, mounted=member_dispatch)
                except WorkerKitUnreadable as exc:
                    from kiro_crew.acp.session_handle import AcpAgentUnavailable
                    raise AcpAgentUnavailable(str(exc), agent=agent) from exc
                _require_worker_projection_match(spec, byo_mirror_snapshot)
                _require_supported_tools_settings(spec)
            prompt = kas_agents.resolve_prompt(spec, agent_id=agent, agents_dir=prompt_dir)
            # Validate the actual Saved Agent snapshot before translating it.
            # Silently filtering malformed denials can widen the tool surface.
            for field in ("tools", "excludedTools", "allowedTools"):
                value = spec.get(field)
                if value is None or (field == "tools" and value == "*"):
                    continue
                if not isinstance(value, list) or any(
                    not isinstance(item, str) or not item.strip() for item in value
                ):
                    raise RuntimeError(f"Kiro BYO malformed Crew {field} projection; session refused")
            raw_tools = spec.get("tools")
            if raw_tools == "*":
                tools: object = ["*"]
            elif isinstance(raw_tools, list):
                tools = [t for t in raw_tools if isinstance(t, str) and t]
            else:
                tools = None
            # AcpRuntime injects the member servers in the session-level MCP
            # array. If this agent explicitly narrows tools, name those servers
            # exactly as the official KAS projection does. An absent or empty
            # list is restrictive in BYO; ["*"] already covers member mounts.
            if isinstance(tools, list) and tools and tools != ["*"]:
                if member_dispatch and "@kirocrew-dashboard" not in tools:
                    tools.append("@kirocrew-dashboard")
                if crew_panel and "@kirocrew-panel" not in tools:
                    tools.append("@kirocrew-panel")

            descriptor: dict[str, object] = {"id": agent, "prompt": prompt}
            if byo_mirror_snapshot is not None:
                # The host owns this exact set from the same projection used
                # by handle.spec_denied_tools. Do not infer identities from
                # lossy provider names or turn them into wildcard selectors.
                if (not isinstance(byo_mirror_snapshot, tuple) or len(byo_mirror_snapshot) != 4
                        or not isinstance(byo_mirror_snapshot[3], frozenset)):
                    raise RuntimeError("Kiro BYO malformed Crew MCP deny snapshot; session refused")
                denied = byo_mirror_snapshot[3]
                if any(not isinstance(pair, tuple) or len(pair) != 2
                       or any(not isinstance(part, str) or not part.strip() for part in pair)
                       for pair in denied):
                    raise RuntimeError("Kiro BYO malformed Crew MCP deny identity; session refused")
                if denied:
                    descriptor["byoDeniedMcpTools"] = [list(pair) for pair in sorted(denied)]
            if tools is not None:
                descriptor["tools"] = tools
            excluded = spec.get("excludedTools")
            if isinstance(excluded, list):
                # Keep authored MCP exclusions intact. Crew already owns the
                # kiro-cli qualified built-in vocabulary; fold only recognized
                # native refs into BYO's existing deny families, never grants.
                deny = list(excluded)
                qualified = [ref.strip() for ref in excluded if ref.strip().startswith("@builtin/")
                             or ref.strip() in {"fs_read", "fs_write", "execute_bash", "fsRead", "fsWrite",
                                                "executeCmd", "execute_cmd", "run_command",
                                                "control_bash_process", "control_pwsh_process", "fs_append"}]
                if qualified:
                    try:
                        from kiro_crew.platform.tool_names import canonical_kiro_cli_tool_name
                    except ImportError:
                        raise RuntimeError("Kiro BYO cannot verify qualified native-tool exclusions; session refused") from None
                    for ref in qualified:
                        if ref in ("@builtin/", "@builtin/*"):
                            canonical = "@builtin"
                        else:
                            canonical = canonical_kiro_cli_tool_name(ref)
                            # For a denial, the entire corresponding BYO
                            # capability family is withheld, including edits
                            # and managed processes. Unknown refs stay intact.
                            canonical = {"fs_read": "read", "fs_write": "write",
                                         "execute_bash": "shell", "run_command": "shell",
                                         "control_bash_process": "control_shell_process",
                                         "control_pwsh_process": "control_shell_process",
                                         "fs_append": "write"}.get(canonical, canonical)
                        if canonical not in deny:
                            deny.append(canonical)
                descriptor["excludedTools"] = deny

            # The approval-free member grants are Crew-owned and are filtered by
            # the same governance/hook ceiling as authored allowedTools before
            # Kiro BYO ever sees them. No provider/model detail crosses this seam.
            extra_grants: list[str] = []
            if member_dispatch:
                extra_grants.extend(agent_mod._MEMBER_DASHBOARD_GRANTS)
            if crew_panel:
                extra_grants.extend(
                    grant for grant in agent_mod._MEMBER_PANEL_GRANTS if grant not in extra_grants
                )
            allowed = ([] if not tools else
                       _project_allowed_tools(spec, agent, extra_grants=tuple(extra_grants)))
            if allowed is not None:
                descriptor["allowedTools"] = allowed
            return [descriptor], snapshot

        agents, snapshot = await asyncio.to_thread(_build)
        return SessionExtras(custom_agents=agents, derived_spec_snapshot=snapshot)

    def session_request(
        self, method: str, params: dict[str, object], agent: str | None,
        *, agent_capabilities: dict[str, object],
    ) -> tuple[dict[str, object], str | None]:
        # The single projected Agent is session-owned; do not assume the first
        # catalogue entry is the requested agent when Crew changes its shape.
        # A malformed or missing identity never defaults to unrestricted BYO.
        del agent_capabilities
        meta = params.get("_meta")
        kiro = meta.get("kiro") if isinstance(meta, dict) else None
        definitions = kiro.get("customAgents") if isinstance(kiro, dict) else None
        if not isinstance(definitions, list) or len(definitions) != 1:
            raise RuntimeError("Kiro BYO requires exactly one Crew-projected agent")
        definition = definitions[0]
        agent_id = definition.get("id") if isinstance(definition, dict) else None
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise RuntimeError("Kiro BYO projected agent is missing its identity")
        if agent and agent != agent_id:
            raise RuntimeError("Kiro BYO requested Agent differs from projected definition")
        if agent_id in ("kirocrew-knowledge", "kirocrew-lite") and (
                definition.get("tools") != [] or definition.get("allowedTools") not in (None, []) or
                params.get("mcpServers")):
            raise RuntimeError("Kiro BYO Knowledge requires an explicit zero-tool agent projection")
        return {
            **params,
            "_meta": {**meta, "kiro": {**kiro, "modeId": agent_id, "byoSessionOptionsVersion": 1}},
        }, agent

    def session_mcp_servers(
        self,
        requested: list[dict[str, object]],
        *,
        agent_capabilities: dict[str, object],
    ) -> list[dict[str, object]]:
        # Pass through unchanged. The Kiro BYO ACP process validates transport
        # support and fails session creation explicitly for unsupported HTTP/SSE;
        # it never silently drops a server.
        return requested

    @property
    def host_answered_methods(self) -> tuple[str, ...]:
        return ()

    async def answer_request(self, method: str) -> dict[str, object]:
        raise NotImplementedError(f"Kiro BYO answers its own host requests; {method!r} is not Crew's")

    @property
    def notification_aliases(self) -> NotificationAliases:
        return NotificationAliases(session_update=(METHOD_SESSION_UPDATE,))

    @property
    def teardown(self) -> TeardownPolicy:
        return TeardownPolicy(method=METHOD_SESSION_CLOSE, notification=False)

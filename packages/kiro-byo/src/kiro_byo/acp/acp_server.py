"""ACP v1 transport and request coordinator for the Kiro BYO backend.

KiroCrew owns the host's tasks, session intent and permissions. This module
coordinates the wire protocol and delegates durable-run recovery, live session
retirement and persistence to independently auditable execution seams.
"""

from __future__ import annotations

from ..cardinal.session_composition import session_task_state

import itertools
import json
import queue
import os
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, TextIO

from ..host.agent_projection import AgentProjection, from_session_params
from ..host.crew_linkage import BACKGROUND_MODEL_META, explicit_background_model
from ..diagnostics.resource_attribution import (
    attribute_session, form_admission, session_form_allowed, source_group,
)
from types import SimpleNamespace
from ..host.crew_orchestration_boundary import crew_agent_role, crew_owns_task_graph
from ..host.crew_session_options import (
    CrewSessionOptions, PERMISSION_MODES, VERSION as HOST_OPTIONS_VERSION,
    inherit_parent_privacy, initial_options, options_for,
)
from ..session.session_restore_projection import resolve_restored_agent_projection
from ..session.session_state import Session
from .acp_session_state import PendingClientRequest
from .acp_content import prompt_blocks_from_user_message, prompt_message, prompt_text
from ..policy_packs import get_policy_pack
from ..resource_contracts import ConfigError, ModelSpec, ProviderSpec
from ..config import KiroByoConfig, home_dir, load_config
from ..errors import ClientRequestError, SessionBusyError
from ..runtime.mcp_schema_validation import DEFERRED_TOOL_ACTIVE_LIMIT, DEFERRED_TOOL_SEARCH_NAME
from ..sandbox import SandboxError
from ..protocol import automatic_type_selection, default_type_selection_id
from ..protocol import (
    AGENT_NAME,
    AGENT_VERSION,
    parse_type_selection,
    canonical_selection_id,
    type_selection_id,
    EFFORT_CONFIG_ID,
    THINKING_CONFIG_ID,
    LEGACY_EFFORT_CONFIG_IDS,
    MODEL_CONFIG_ID,
    MODEL_ECHO,
    MODEL_UPPER,
    PROTOCOL_VERSION,
    initialize_result,
)
from ..diagnostics.telemetry import TurnTelemetry, TurnTelemetryStore, now_timestamp
from ..diagnostics.runtime_trace import RuntimeTraceStore
from ..runtime.provider_round_projection import VISIBLE_STREAMING_OFF, visible_streaming_mode
from ..cardinal.reasoning_control import transport_effort_level
from ..session.session_events import (
    append_lifecycle,
    clear_messages,
    derive_work_link,
    bind_work_link,
)
from ..runtime.turn_runner import TurnRunnerMixin
from ..runtime import turn_runner as turn_runner_module
from ..cardinal.system import CardinalSystem
from ..runtime.tool_dispatch_ports import ToolDispatchPorts
from ..cardinal.runtime_composition import compose_runtime_services
from ..cardinal.reasoning_options import ReasoningOptionsMixin
from ..session.session_compaction import SessionCompactionMixin
from ..session.session_store import SessionStoreMixin
from ..session.session_lifecycle import SessionLifecycleMixin
from ..session.live_registry import LiveSessionRegistry
from ..session.candidate_resources import session_candidate
from ..runtime.run_recovery import RunRecoveryMixin
from .acp_tool_bridge import AcpToolBridgeMixin
from ..runtime.agent_runtime import AgentSpec
from .acp_compat import adapter_for_session_params
from .acp_dispatch import ACP_REQUEST_HANDLERS
from .acp_collaboration_dispatch import AcpCollaborationDispatchMixin
from .acp_worker import AcpAgentCatalog
from .acp_wire_output import AcpWireOutputMixin, OutboundTransportError
from .acp_errors import INVALID_PARAMS, classify_exception, error_message, sanitized_error_site
from ..runtime.workspace_manager import WorkspaceError, WorkspaceManager
from .acp_conformance import conformance_report
from ..cardinal.recovery_policy import RecoveryPolicy
from ..host.host_work_link import work_link_from_params
from ..session.work_link_control import handle_work_bind_request
from ..state_io import _atomic_json_write, _file_transaction_lock
from ..host_acp_evidence import record_session_response

if TYPE_CHECKING:
    from ..runtime.mcp_client import McpManager
    from ..native_tools import NativeToolRuntime

ECHO_MODELS: tuple[tuple[str, str], ...] = (
    (MODEL_ECHO, "Kiro BYO Echo"),
    (MODEL_UPPER, "Kiro BYO Echo (uppercase)"),
)

# Stable, content-free reasons for selection governance failures. These are
# diagnostics, never authorization: selection_kind/source remain authoritative.
MODEL_UNAVAILABLE = "model_unavailable"
MODEL_EXCLUDED_FOR_CHAT = "excluded_for_chat"
MODEL_UNKNOWN = "unknown_model"


from . import acp_runtime_metadata

from . import acp_client_requests

# Crew sends one JSON-RPC object per line. This is a crash guard, not a
# business limit: ACP prompts may legitimately carry large content blocks, so
# the ceiling stays generous. The preflight and worker readers already bound
# their own pipes at 1 MiB.
_MAX_INBOUND_FRAME_CHARS = 32 * 1024 * 1024


class AcpServer(AcpCollaborationDispatchMixin, AcpWireOutputMixin, ReasoningOptionsMixin, SessionCompactionMixin, AcpToolBridgeMixin, SessionLifecycleMixin, RunRecoveryMixin, SessionStoreMixin, TurnRunnerMixin):
    @staticmethod
    def _session_storage_home() -> Path:
        return home_dir()

    @staticmethod
    def _session_storage_write(path: Path, payload: dict[str, Any]) -> None:
        _atomic_json_write(path, payload)

    def __init__(self, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> None:
        self.stdin = stdin
        self.stdout = stdout
        self._ids = itertools.count(1)
        self._live_sessions = LiveSessionRegistry()
        # Legacy aliases are the registry's exact containers and lock.
        self.sessions = self._live_sessions.sessions
        self._sessions_lock = self._live_sessions.lock
        self._initialize_wire_output()
        self._restoring_sessions = self._live_sessions.restoring
        self._retiring_sessions = self._live_sessions.retiring
        self._retirement_workers = self._live_sessions.workers
        self._client_requests = acp_client_requests.ClientRequestBroker()
        self._executor = ThreadPoolExecutor(max_workers=16, thread_name_prefix="kiro-byo-acp")
        # Crew owns the task queue. Bound outstanding frames rather than
        # silently accumulating unbounded provider work behind the pool.
        self._inbound_slots = threading.BoundedSemaphore(32)
        self._host_disconnected = threading.Event()
        self.telemetry = TurnTelemetryStore()
        self.runtime_trace = RuntimeTraceStore()
        self.workspace_manager = WorkspaceManager()
        self.acp_agent_catalog = AcpAgentCatalog()
        self._initialize_responded = threading.Event()
        self.cardinal_modules = compose_runtime_services(
            session_state=self._live_sessions,
            tool_dispatch=ToolDispatchPorts.bind(self),
            provider_dispatch=lambda *args, **kwargs: turn_runner_module.chat_completion_turn(*args, **kwargs),
            route_dispatch=lambda *args, **kwargs: CardinalSystem.route(*args, **kwargs),
            runtime_health=lambda: not self._host_disconnected.is_set() and not self._outbound_failed.is_set(),
        )

    @staticmethod
    def prompt_text(params: dict[str, Any]) -> str:
        """Compatibility entry point for the shared ACP content codec."""
        return prompt_text(params)

    @staticmethod
    def prompt_message(params: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Compatibility entry point for the shared ACP content codec."""
        return prompt_message(params)

    @staticmethod
    def _config() -> KiroByoConfig:
        # Selection uses saved capabilities. Provider management owns explicit
        # catalogue refresh outside the turn path.
        return load_config()

    @staticmethod
    def _configured_models(config: KiroByoConfig) -> list[tuple[str, str]]:
        return [(public_id, model.name) for public_id, model in config.public_models]

    _model_description = staticmethod(acp_runtime_metadata._model_description)

    @staticmethod
    def _type_model_entries(config: KiroByoConfig) -> list[tuple[str, str, str]]:
        """Return the active Mode's routing selections for an interactive ACP session.

        BYO Types are not global provider models. They are session-local routing
        selections, analogous to Crew's Jev choice. The shared dashboard/provider
        catalogue therefore stays concrete-only, while an interactive ACP session
        advertises the Type wire ids it can actually accept via ``session/set_model``.
        """
        if not config.models or config.mode_pack == "core":
            return []
        pack = get_policy_pack(config.mode_pack)
        if pack is None:
            raise ConfigError(f"mode.id {config.mode_pack!r} is not installed")
        if not pack.enabled:
            raise ConfigError(f"mode.id {pack.id!r} is not available yet")
        mode_name = str(pack.short_name or pack.display_name or pack.id).strip() or pack.id
        rows: list[tuple[str, str, str]] = []
        for policy in pack.policies:
            type_name = str(policy.display_name or policy.id).strip() or policy.id
            if type_name.lower().endswith(" type"):
                type_name = type_name[:-5].strip() or policy.id
            rows.append((
                type_selection_id(pack.id, policy.id),
                f"{mode_name} — {type_name}",
                str(policy.short_description or "").strip(),
            ))
        return rows

    @classmethod
    def models_payload(
        cls,
        current: str,
        config: KiroByoConfig,
        *,
        include_types: bool = False,
    ) -> dict[str, Any]:
        """Return ACP model-selection state.

        ``include_types`` is intentionally session-scoped. Generic/shared model
        catalogues use the default ``False`` and remain ``auto + concrete`` only.
        Interactive chat sessions opt in so every Type shown by the Crew picker is
        also a valid id in ``availableModels`` and can pass Crew's ACP validation.
        """
        # Identically named connections must remain separate groups, even
        # when a user intentionally gives two intermediaries the same label.
        from collections import Counter
        label_counts = Counter(provider.name for provider in config.providers)
        provider_labels = {
            provider.id: (
                f"{provider.name} ({provider.id})"
                if label_counts[provider.name] > 1 else provider.name
            ) for provider in config.providers
        }
        available: list[dict[str, Any]] = []
        for value, name, model in cls._available_model_entries(config):
            available.append({
                "modelId": value,
                "name": name,
                "description": (
                    cls._model_description(model, provider_labels.get(model.provider_id, ""))
                    if model is not None else name
                ),
            })

        type_ids: set[str] = set()
        if include_types:
            type_rows = cls._type_model_entries(config)
            type_ids = {value for value, _name, _description in type_rows}
            # Shared discovery keeps the compatibility sentinel; interactive
            # sessions expose only the actual forms and concrete models.
            insert_at = 1 if available and available[0].get("modelId") == "auto" else 0
            available[insert_at:insert_at] = [
                {"modelId": value, "name": name, "description": description}
                for value, name, description in type_rows
            ]

        if include_types and config.models:
            available = [row for row in available if row["modelId"] != "auto"]
        if include_types and canonical_selection_id(current) in type_ids:
            current_id = canonical_selection_id(current)
        elif include_types and config.models:
            if parse_type_selection(current) is not None or current == "auto":
                selected = cls._type_for_selection(config, current) if parse_type_selection(current) else config.mode_type
                canonical = type_selection_id(config.mode_pack, selected) if selected and config.mode_pack != "core" else cls.default_model(config)
                current_id = canonical if canonical in type_ids or config.resolve_model(canonical) else cls.default_model(config)
            else:
                current_id = current
        else:
            current_id = "auto" if parse_type_selection(current) is not None else current
        return {"availableModels": available, "currentModelId": current_id}

    @classmethod
    def _available_model_entries(
        cls, config: KiroByoConfig
    ) -> list[tuple[str, str, ModelSpec | None]]:
        if config.models:
            concrete = [
                (public_id, model.name, model) for public_id, model in config.public_models
            ]
            return [("auto", "Auto", None), *concrete]
        return [(value, name, None) for value, name in ECHO_MODELS]

    @classmethod
    def available_models(cls, config: KiroByoConfig) -> list[tuple[str, str]]:
        """Return the shared/global model catalogue (never Type routing ids)."""
        return [(value, name) for value, name, _model in cls._available_model_entries(config)]

    @classmethod
    def default_model(cls, config: KiroByoConfig) -> str:
        # Representative model for control surfaces before a prompt exists. Keep
        # the virtual mode sentinel out of this resolver or it would recursively
        # resolve to itself instead of a real upstream model.
        models = cls._configured_models(config) or list(ECHO_MODELS)
        valid = {key for key, _ in models}
        if config.default_model:
            resolved = config.resolve_model(config.default_model)
            if resolved is not None:
                _provider, model = resolved
                public_id = config.public_model_id(model)
                if public_id in valid:
                    return public_id
        for provider in config.providers:
            if provider.default_model:
                model = provider.model(provider.default_model)
                if model is not None:
                    public_id = config.public_model_id(model)
                    if public_id in valid:
                        return public_id
        return models[0][0]

    @classmethod
    def model_config(
        cls,
        current: str,
        config: KiroByoConfig,
        *,
        include_types: bool = False,
    ) -> dict[str, Any]:
        # ACP model catalogue and config-option ids must never diverge. Build
        # one canonical list; only the wire presentation differs.
        catalogue = cls.models_payload(current, config, include_types=include_types)
        return cls._model_option(catalogue)

    @staticmethod
    def _model_option(catalogue: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": "model",
            "name": "Model",
            "category": "model",
            "type": "select",
            "currentValue": catalogue["currentModelId"],
            "options": [
                {"value": row["modelId"], "name": row["name"]}
                for row in catalogue["availableModels"]
            ],
        }

    @classmethod
    def _session_models_payload(cls, session: Session, config: KiroByoConfig) -> dict[str, Any]:
        knowledge = session.agent.agent_id == "kirocrew-knowledge"
        catalogue = cls.models_payload(session.model, config, include_types=bool(config.models) and not knowledge and session_form_allowed(session))
        if not session_form_allowed(session):
            # models_payload already enumerates admitted concrete models. Avoid
            # an O(N²) identity scan for every disposable utility session.
            concrete_ids = {public_id for public_id, _ in config.public_models}
            if parse_type_selection(session.model) is not None or not config.resolve_model(session.model):
                catalogue["currentModelId"] = ""
            catalogue["availableModels"] = [row for row in catalogue["availableModels"]
                                            if row["modelId"] in concrete_ids]
        # Presentation safety net: the host resolves the model chip/title label
        # by finding currentModelId inside availableModels. The knowledge and
        # background filters above can drop the row the session is actually on
        # (e.g. a Type selection), which makes the host fall back to the raw
        # wire id. Re-add exactly the current row, display-only, so the host
        # always has its name. This never changes routing: the id, selection
        # and every filter result are untouched; one row is appended for naming.
        cls._ensure_current_model_named(catalogue, config)
        return catalogue

    @classmethod
    def _ensure_current_model_named(cls, catalogue: dict[str, Any], config: KiroByoConfig) -> None:
        """Guarantee ``currentModelId`` resolves to a named row for the host UI.

        If the session's current id is a Type selection or concrete model that
        the per-session filters removed, append its ``(modelId, name,
        description)`` so the host model chip and pin/title rows show the
        drawer's display name instead of the internal wire id. Provider-neutral:
        it reuses the same name builders as the live catalogue and never special
        cases any mode, model or provider.
        """
        current_id = str(catalogue.get("currentModelId") or "")
        if not current_id or current_id == "auto":
            return
        available = catalogue["availableModels"]
        if any(row.get("modelId") == current_id for row in available):
            return
        # Look up the authoritative name from the full, unfiltered catalogue the
        # drawer would advertise, then append only the current row.
        for value, name, description in cls._type_model_entries(config):
            if value == current_id:
                available.append({"modelId": value, "name": name, "description": description})
                return
        resolved = config.resolve_model(current_id)
        if resolved is not None:
            _provider, model = resolved
            provider_label = model.provider_name or model.provider_id
            available.append({
                "modelId": current_id,
                "name": model.name,
                "description": cls._model_description(model, provider_label),
            })

    @classmethod
    def _config_options(
        cls,
        session: Session,
        config: KiroByoConfig,
        *,
        catalogue: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if catalogue is None:
            catalogue = cls._session_models_payload(session, config)
        options = [cls._model_option(catalogue)]
        policy = session.host_options
        label = "Crew-controlled approvals (Normal / Reads / Trust / YOLO)"
        if policy.permission_mode:
            label = f"Crew controls approvals · last reported: {PERMISSION_MODES[policy.permission_mode]}"
        if policy.side_read_only:
            label += " · read-only"
        options.append({"id": "host_tool_approval", "name": "Host tool approval",
                        "type": "select",
                        "currentValue": "required" if session.host_tool_approval_required else "unconfigured",
                        "options": [{"value": "required", "name": label}]})
        # A Type owns effort internally. It may route to models with different
        # effort vocabularies (or no effort control at all), so exposing one
        # session-wide slider would promise a capability that does not exist.
        # Concrete-model sessions remain user-adjustable. Deep-thinking remains
        # a separate per-model BYO preference in both cases.
        if cls._type_for_selection(config, session.model) is None:
            resolved = config.resolve_model(session.model)
            model = resolved[1] if resolved is not None else None
            current_effort = (session.effort if session.effort_user_set
                              else cls._background_type_effort_default(model)
                              if session.selection_source == "background_type"
                              else cls._effort_default(model))
            effort = cls._effort_config(model, current_effort)
            if effort is not None:
                options.append(effort)
        return options

    _runtime_system_message = staticmethod(acp_runtime_metadata._runtime_system_message)

    def emit_text(self, session_id: str, text: str, *, is_thinking: bool = False) -> None:
        if not text:
            return
        # Official Kiro distinguishes model prose from pre-tool-call narration:
        # a reasoning/thinking chunk is folded by Crew and NEVER counted as the
        # turn's deliverable (see Crew acp/_dispatch.parse_text_chunk, which flags
        # is_thinking when an agent_message_chunk's inner content.type is
        # "thinking"/"reasoning"). Emitting narration that precedes a tool call as
        # plain "text" is what makes it leak into cron results as a second
        # notification. Mark it as thinking so only the final answer is the
        # deliverable, matching first-party behaviour.
        self.notify(
            "session/update",
            {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {
                        "type": "thinking" if is_thinking else "text",
                        "text": text,
                    },
                },
            },
        )

    def emit_runtime_error(self, session_id: str, message: str) -> None:
        self.emit_text(session_id, f"Kiro BYO error: {message}")

    def emit_usage_update(self, session_id: str, *, used: int, size: int) -> None:
        """Publish real provider context occupancy when both counts are known.

        Crew 0.9 treats ``usage_update`` as authoritative for its context meter and
        composer warning.  Never synthesize a reference window here: an unknown
        provider limit is better represented by no update than by a plausible but
        false number.
        """
        if used <= 0 or size <= 0:
            return
        self.notify(
            "session/update",
            {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": "usage_update",
                    "used": int(used),
                    "size": int(size),
                },
            },
        )
        # Kiro CLI V3 moved context telemetry onto standard session/update
        # ``session_info_update`` frames. Crew 0.9 understands both shapes and
        # deliberately treats the exact-token usage_update above as authoritative,
        # so emitting the percentage companion preserves today's Crew meter while
        # keeping the backend wire-compatible with current Kiro ACP clients.
        self.notify(
            "session/update",
            {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": "session_info_update",
                    "_meta": {
                        "kiro": {
                            "kind": "context_usage",
                            "usagePercentage": min(100.0, max(0.0, (float(used) / float(size)) * 100.0)),
                        }
                    },
                },
            },
        )

    def _notify_config_update(self, session: Session, config: KiroByoConfig) -> None:
        catalogue = self._session_models_payload(session, config)
        self.notify(
            "session/update",
            {
                "sessionId": session.session_id,
                "update": {
                    "sessionUpdate": "config_option_update",
                    "models": catalogue,
                    "configOptions": self._config_options(session, config, catalogue=catalogue),
                },
            },
        )

    @staticmethod
    def _type_for_selection(config: KiroByoConfig, selection: str, *, fallback: bool = True) -> str | None:
        selected = parse_type_selection(selection)
        if selected is None or config.mode_pack == "core":
            return None
        pack = get_policy_pack(config.mode_pack)
        if pack is None:
            raise ConfigError(f"mode.id {config.mode_pack!r} is not installed")
        if not pack.enabled:
            raise ConfigError(f"mode.id {pack.id!r} is not available yet")
        # Type ids are local to their Mode. A persisted selection from another
        # Mode is stale after a Mode switch and resolves to the new Mode's
        # declared default only on internal restore paths. Explicit user/model
        # selection (fallback=False) must reject it.
        if selected.mode_id != pack.id:
            return pack.default_policy if fallback else None
        if selected.type_id == "auto":
            return config.mode_type
        if pack.policy(selected.type_id) is not None:
            return selected.type_id
        return pack.default_policy if fallback else None

    @staticmethod
    def _explicit_concrete_model_request(config: KiroByoConfig, requested: str) -> bool:
        """Whether the host named a concrete model that cannot serve this chat.

        Conservative by design: empty requests, Type/Form ids, the Auto
        sentinel and echo-mode ids are different selection semantics and keep
        their existing handling. A model that exists but is excluded from chat
        still counts: the host named it explicitly and a silent default would
        misrepresent the choice.
        """
        value = str(requested or "").strip()
        if not value or not config.models:
            return False
        if value.lower() == "auto" or value in {MODEL_ECHO, MODEL_UPPER}:
            return False
        if parse_type_selection(value) is not None:
            return False
        return config.resolve_model(value) is None

    @staticmethod
    def _model_unavailable_availability(config: KiroByoConfig, requested: str) -> str:
        if config.models and config.resolve_catalogue_identity(requested) is not None:
            return MODEL_EXCLUDED_FOR_CHAT
        return MODEL_UNKNOWN

    @staticmethod
    def _error_site_here() -> str:
        """Actual call site for errors returned without an exception.

        Protocol validation failures have no traceback, so the emitting frame
        is the honest origin. The location is content-free.
        """
        try:
            frame = sys._getframe(1)
        except (AttributeError, ValueError):
            return "unknown"
        return f"{os.path.basename(frame.f_code.co_filename)}:{frame.f_lineno}:{frame.f_code.co_name}"

    @staticmethod
    def _exception_error_site(exc: BaseException) -> str:
        """Prefer an explicit construction site, else the traceback fallback.

        Delegated layers may attach their own sanitised ``error_site``. Never
        invent one: fall back to the innermost traceback frame and finally to
        an explicit sentinel so the diagnostic field is never empty.
        """
        explicit = getattr(exc, "error_site", "")
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
        return sanitized_error_site(exc) or "unknown"

    @classmethod
    def _selection_kind_for(cls, config: KiroByoConfig, selection: str) -> str:
        return "type" if cls._type_for_selection(config, selection, fallback=False) is not None else "concrete"

    @classmethod
    def _selection_truth_payload(cls, session: Session, config: KiroByoConfig) -> dict[str, Any]:
        actual = cls._selection_kind_for(config, session.model)
        return {
            "id": session.model,
            "kind": actual,
            "source": str(getattr(session, "selection_source", "") or "unknown"),
            "requested": str(getattr(session, "selection_requested", "") or ""),
            "routing_applied": actual == "type",
        }

    @staticmethod
    def _session_attribution_payload(
        session: Session, *, stage: str, host_adapter: str = "",
    ) -> dict[str, Any]:
        """Content-free ACP ingress evidence; never includes prompt or tool data."""
        source, basis, parent = attribute_session(session)
        allowed, reason = form_admission(session)
        options = options_for(session)
        agent = getattr(getattr(session, "agent", None), "agent_id", "")
        return {
            "harness": "kiro-byo",
            "pid": os.getpid(),
            "parent_pid": os.getppid(),
            "host_adapter": str(host_adapter or ""),
            "stage": stage,
            "agent_id": agent if isinstance(agent, str) else "",
            "crew_managed": bool(getattr(options, "crew_managed", False)),
            "options_confirmed": bool(getattr(options, "confirmed", False)),
            "memory_mode": str(getattr(options, "memory_mode", "") or ""),
            "attribution_channel": str(getattr(options, "attribution_channel", "") or ""),
            "orchestration_role": str(getattr(options, "orchestration_role", "") or ""),
            "parent_session_id": parent,
            "request_source": source,
            "request_source_basis": basis,
            "request_source_group": source_group(source),
            "form_allowed": allowed,
            "form_reason": reason,
            "model": str(getattr(session, "model", "") or ""),
            "selection_kind": str(getattr(session, "selection_kind", "") or ""),
            "selection_source": str(getattr(session, "selection_source", "") or ""),
            "selection_requested": str(getattr(session, "selection_requested", "") or ""),
        }

    def _ensure_selection_truth(self, session: Session, config: KiroByoConfig) -> dict[str, Any]:
        """Keep UI/session selection semantics aligned with the actual wire id."""
        if not session_form_allowed(session) and (parse_type_selection(session.model) is not None
                or session.selection_source in {"background_type", "default_type", "default_model",
                    "restore_fallback", "nonform_default", "core_auto", "mode_uninstalled_fallback"}
                or str(session.selection_source).startswith("background_auto")):
            # A late Crew scope acknowledgement must not turn an inherited
            # chat selection into an authorized utility model. Preserve the
            # rejected request for repair, but never substitute a billable pin.
            if not session.selection_requested and parse_type_selection(session.model) is not None:
                session.selection_requested = session.model
            session.model = ""
            session.selection_kind = "concrete"
            session.selection_source = "nonform_unavailable"
            session.background_mode_pack = session.background_mode_type = ""
            resolved = config.resolve_model(session.model)
            self._normalize_session_reasoning(session, resolved[1] if resolved else None)
        # An existing interactive session can outlive an uninstall. Its old
        # Type wire ID must not remain an apparent available model or block
        # the next ordinary prompt when no Mode plugin is installed.
        if config.mode_pack == "core" and parse_type_selection(session.model) is not None:
            retired_selection = session.model
            session.model = self.default_model(config)
            session.selection_kind = "concrete"
            session.selection_source = "mode_uninstalled_fallback"
            session.selection_requested = retired_selection
            session.effort = ""
            session.effort_user_set = False
            self._runtime_event("selection.mode_uninstalled", session,
                                data={"previous_selection": retired_selection, "fallback": session.model})
        elif parse_type_selection(session.model) is not None and config.models:
            selected = self._type_for_selection(config, session.model)
            if selected is not None:
                canonical = type_selection_id(config.mode_pack, selected)
                if session.model != canonical:
                    session.model = canonical
                    session.selection_source = "mode_reconciled"
                    session.selection_requested = canonical
                    self._normalize_session_reasoning(session, None)
        actual = self._selection_kind_for(config, session.model)
        stored = str(getattr(session, "selection_kind", "") or "unknown")
        if stored != actual:
            self._runtime_event(
                "selection.truth.corrected", session,
                data={
                    "selection": session.model,
                    "stored_kind": stored,
                    "actual_kind": actual,
                    "previous_source": str(getattr(session, "selection_source", "") or ""),
                },
            )
            session.selection_kind = actual
            if not str(getattr(session, "selection_source", "") or ""):
                session.selection_source = "runtime_reconciled"
        return self._selection_truth_payload(session, config)

    @classmethod
    def _resolved_model(
        cls,
        config: KiroByoConfig,
        session: Session,
    ) -> tuple[ProviderSpec, ModelSpec] | None:
        # Concrete selections resolve directly. A Type selection routes per-turn
        # in TurnRunnerMixin once the current prompt/context is known. For
        # control surfaces that need a representative model before a prompt
        # exists, run a neutral empty-task route under the selected Type.
        if not session_form_allowed(session):
            return config.resolve_model(session.model)
        selected_type = cls._type_for_selection(config, session.model)
        if selected_type is None:
            return config.resolve_model(session.model)
        from ..cardinal.mode_router import route_model

        decision = route_model(
            config, pack=config.mode_pack, policy=selected_type, prompt="", history=session.messages,
            has_image=False, tools_required=False, tools_available=False,
            reasoning_effort="",
            use_runtime_evidence=session.host_options.allows_runtime_evidence,
        )
        if decision is None and session.messages:
            # This representative resolution is also used for Crew-requested
            # compaction. A full transcript can exceed every model while the
            # existing bounded compaction stages still fit. Do not prevent the
            # host from compacting precisely when it needs to. Normal prompts
            # use Cardinal.select_type, never this history-free fallback.
            decision = route_model(
                config, pack=config.mode_pack, policy=selected_type, prompt="", history=(),
                has_image=False, tools_required=False, tools_available=False,
                reasoning_effort="", use_runtime_evidence=session.host_options.allows_runtime_evidence,
            )
        return (decision.provider, decision.model) if decision is not None else None

    @staticmethod
    def _is_kirocrew_background_agent(agent: AgentProjection) -> bool:
        """Only Crew's explicit lightweight-agent projection gets this exception.

        Session IDs, background-looking workspace paths and queue names are not
        proof of a role; the host must actually project ``kirocrew-lite``.
        """
        return str(getattr(agent, "agent_id", "") or "").strip() == "kirocrew-lite"

    @classmethod
    def _is_kirocrew_background_session(cls, session: Session) -> bool:
        return cls._is_kirocrew_background_agent(session.agent)

    @classmethod
    def _background_model_selection(
        cls, config: KiroByoConfig, requested: str, *, use_runtime_evidence: bool,
    ) -> tuple[tuple[ProviderSpec, ModelSpec] | None, Any]:
        """Only an explicitly configured concrete model may run utilities."""
        requested = explicit_background_model(requested)
        if not requested or parse_type_selection(requested) is not None:
            return None, None
        return config.resolve_model(requested), None

    @classmethod
    def _knowledge_model_selection(cls, config: KiroByoConfig, requested: str):
        requested = explicit_background_model(requested)
        if not requested:
            return None
        resolved, _ = cls._background_model_selection(config, requested, use_runtime_evidence=False)
        return resolved

    @staticmethod
    def _knowledge_model_hint(params: dict[str, Any]) -> str | None:
        meta = params.get("_meta")
        if isinstance(meta, dict) and BACKGROUND_MODEL_META in meta:
            value = meta[BACKGROUND_MODEL_META]
            if not isinstance(value, str):
                raise ValueError("Kiro BYO Knowledge model pin is malformed")
            return explicit_background_model(value)
        return AcpServer._background_model_hint(params)

    @staticmethod
    def _background_model_hint(params: dict[str, Any]) -> str | None:
        # The role-specific host envelope is authoritative, including an
        # explicitly cleared pin. A generic ACP model hint is legacy-only.
        meta = params.get("_meta")
        if isinstance(meta, dict) and BACKGROUND_MODEL_META in meta:
            value = meta[BACKGROUND_MODEL_META]
            if not isinstance(value, str):
                raise ValueError("Kiro BYO background model pin is malformed")
            return explicit_background_model(value)
        requested = adapter_for_session_params(params).session_hints(params).requested_model
        return explicit_background_model(requested) if requested else None

    def _set_model(
        self, session: Session, config: KiroByoConfig, requested: str, *, source: str = "user_set_config"
    ) -> bool:
        requested = str(requested or "").strip()
        background = self._is_kirocrew_background_session(session)
        knowledge = session.agent.agent_id == "kirocrew-knowledge"
        requested_type = None
        if not background and not knowledge and session_form_allowed(session):
            requested_type = (
                config.mode_type if requested.lower() == "auto" and config.models and config.mode_pack != "core"
                else self._type_for_selection(config, requested, fallback=False)
            )
        if requested_type is not None:
            if not config.models:
                return False
            session.model = type_selection_id(config.mode_pack, requested_type)
            session.selection_kind = "type"
            session.selection_source = str(source or "user_set_config")
            session.selection_requested = "auto" if automatic_type_selection(requested) else requested
            session.background_mode_pack = ""
            session.background_mode_type = ""
            append_lifecycle(
                session, "selection/changed",
                {"selection": session.model, "kind": "type", "source": session.selection_source, "requested": requested},
            )
            self._runtime_event("selection.changed", session, data=self._selection_truth_payload(session, config))
            # Type owns reasoning effort; a concrete model's manual override
            # must not persist as a hidden constraint after Type selection.
            self._normalize_session_reasoning(session, None)
            return True
        if not session_form_allowed(session) and (not explicit_background_model(requested)
                                                  or parse_type_selection(requested) is not None):
            return False
        core_auto = not background and requested.lower() == "auto" and config.mode_pack == "core"
        if knowledge:
            resolved = self._knowledge_model_selection(config, requested)
        elif background:
            resolved, _ = self._background_model_selection(
                config, requested, use_runtime_evidence=session.host_options.allows_runtime_evidence,
            )
        else:
            resolved = config.resolve_model(self.default_model(config) if core_auto else requested)
        if resolved is None:
            return False
        _provider, model = resolved
        new_selection = config.public_model_id(model)
        previous = config.resolve_model(session.model)
        if previous is None or previous[1].key != model.key:
            session.thinking_user_set = False
            session.thinking_mode = ""
        session.model = new_selection
        session.selection_kind = "concrete"
        session.selection_source = ("knowledge_model" if knowledge else
                                    "core_auto" if core_auto else str(source or "user_set_config"))
        session.selection_requested = requested
        session.background_mode_pack = ""
        session.background_mode_type = ""
        append_lifecycle(
            session, "selection/changed",
            {"selection": session.model, "kind": "concrete", "source": session.selection_source, "requested": requested},
        )
        self._runtime_event("selection.changed", session, data=self._selection_truth_payload(session, config))
        self._normalize_session_reasoning(session, model)
        return True


    # ---- Full-duplex control plane / durable sessions ----------------------

    def _replay_session_history(self, session: Session) -> None:
        """Replay persisted user/assistant text before ``session/load`` returns.

        ACP v1 requires load to reconstruct transcript state by sending ordinary
        ``session/update`` frames before the response.  KiroCrew 0.9 registers its
        live queue after load completes, so these frames do not duplicate its own
        transcript while standards-compliant clients still receive replay.
        """
        for message in session.messages:
            if not isinstance(message, dict):
                continue
            role = str(message.get("role") or "")
            if role not in {"user", "assistant"}:
                continue
            content = message.get("content")
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = "".join(
                    str(part.get("text") or "")
                    for part in content
                    if isinstance(part, dict) and part.get("type") == "text"
                )
            else:
                text = ""
            if not text:
                continue
            update = {
                "sessionUpdate": "user_message_chunk" if role == "user" else "agent_message_chunk",
                "content": {"type": "text", "text": text},
                "_meta": {"kiro": {"replay": True}},
            }
            self.notify("session/update", {"sessionId": session.session_id, "update": update})

    @contextmanager
    def _session_transition_fence(self, session_id: str):
        """Use the same cross-process turn ownership as prompt admission.

        Acquire under the existing history admission fence, then release the
        history fence before doing recovery work (which can read the ledger).
        """
        with ExitStack() as stack:
            try:
                with self._durable_run_store().history_fence():
                    stack.enter_context(_file_transaction_lock(
                        self._session_path(session_id).with_suffix(".turn"), timeout=0.01,
                    ))
            except (OSError, TimeoutError) as exc:
                raise SessionBusyError("session transition blocked by disk turn ownership") from exc
            yield

    def _restore_session(
        self,
        session_id: str,
        params: dict[str, Any],
        *,
        replay: bool,
    ) -> tuple[Session, KiroByoConfig]:
        # Reserve this ID before reading persistence or constructing runtimes.
        # Concurrent session/load, resume, close, and prompt cannot replace a
        # live turn or publish two different objects for the same ID.
        with self._live_sessions.restore_claim(session_id):
            with self._session_transition_fence(session_id):
                return self._restore_session_impl(session_id, params, replay=replay)

    def _restore_session_impl(
        self,
        session_id: str,
        params: dict[str, Any],
        *,
        replay: bool,
    ) -> tuple[Session, KiroByoConfig]:
        record = self._load_persisted_record(session_id)
        if record is None:
            raise KeyError(session_id)
        host_options, host_options_pending = initial_options(params, record)
        has_host_link, host_link = work_link_from_params(params)
        stored_link = derive_work_link(record.get("events") or [])
        host_options = inherit_parent_privacy(self, host_options, host_link if has_host_link else stored_link)
        old_session = self._get_session(session_id)
        config = self._config()
        fallback_selection = default_type_selection_id(config) if config.models and config.mode_pack != "core" else self.default_model(config)
        stored_model = str(record.get("model") or "").strip()
        model_id = stored_model or fallback_selection
        stored_selection_source = str(record.get("selection_source") or "restored_legacy")
        selection_source = stored_selection_source
        selection_requested = str(record.get("selection_requested") or "")
        # A stored concrete model that cannot resolve is replaced by the
        # declared default. Record why so the replacement stays observable and
        # never looks like the user's own choice.
        restore_fallback_from = ""
        restore_fallback_reason = ""
        # A pin inherited from a non-form source is rejected rather than
        # silently substituted with a billable model. Keep the evidence.
        restore_rejected_pin = ""
        restore_rejected_kind = ""
        restore_rejected_reason = ""
        background_mode_pack = str(record.get("background_mode_pack") or "")
        background_mode_type = str(record.get("background_mode_type") or "")
        effort = str(record.get("effort") or "")
        effort_user_set = bool(record.get("effort_user_set", False))
        selected_type = self._type_for_selection(config, model_id) if config.models else None
        if selected_type is not None and config.models:
            # Since 0.1.5 a Type always owns effort. Clear legacy session locks
            # persisted by 0.1.4 so an old concrete-model choice cannot filter
            # the Type's candidate pool after upgrade.
            effort = ""
            effort_user_set = False
            # A persisted Type from a previous Mode may no longer exist. Switching
            # Mode intentionally resets such stale selections to the new Mode's
            # declared default Type rather than treating it as a provider model.
            model_id = type_selection_id(config.mode_pack, selected_type)
            resolved = None
        elif model_id in {MODEL_ECHO, MODEL_UPPER} and not config.models:
            resolved = None
        else:
            resolved = config.resolve_model(model_id)
            if resolved is None:
                restore_fallback_from = model_id
                restore_fallback_reason = self._model_unavailable_availability(config, model_id)
                model_id = fallback_selection
                selection_source = "restore_fallback"
                if config.models and config.mode_pack != "core":
                    selected_type = self._type_for_selection(config, model_id)
                else:
                    selected_type = None
                    resolved = config.resolve_model(model_id) if config.models else None
        thinking_mode = str(record.get("thinking_mode") or "")
        thinking_user_set = bool(record.get("thinking_user_set", False))
        if selected_type is not None or selection_source == "restore_fallback":
            thinking_mode = ""
            thinking_user_set = False
        if (
            selected_type is None
            and resolved is not None
            and not effort_user_set
            and effort not in resolved[1].effort_supported_levels
        ):
            effort = self._effort_default(resolved[1])
        persisted_cwd = str(record.get("cwd") or "").strip()
        cwd, additional_directories = self._session_paths_from_params(
            params,
            expected_cwd=persisted_cwd,
        )
        agent = self._custom_agent_from_params(params)
        # Explicitly supplied empty/invalid current Crew agent projections are
        # authoritative: do not resurrect a deleted/disabled saved Agent from
        # BYO's old session history. Legacy clients that supply no projection
        # retain the previous read-only fallback (never persisted approvals).
        meta = params.get("_meta")
        kiro_meta = meta.get("kiro") if isinstance(meta, dict) else None
        # Any current Crew _meta.kiro envelope is authoritative about whether
        # it supplies an active Saved Agent. An absent customAgents key in such
        # an envelope does not authorise resurrecting an old Agent from disk.
        # A truly legacy ACP client without the Crew envelope retains the
        # backward-compatible display/prompt projection below (never grants).
        crew_reprojected_agents = isinstance(kiro_meta, dict)
        agent = resolve_restored_agent_projection(
            agent, record, crew_reprojected_agents=crew_reprojected_agents,
        )
        # Crew's slot lock governs Agent transitions. Accept the current host
        # projection while retaining local veto evidence from this live session.
        if agent.agent_id == "kirocrew-knowledge":
            if not agent.explicit_zero_tools or agent.allowed_tools:
                raise ValueError("Kiro BYO Knowledge restore requires explicit zero tools")
            projected = self._knowledge_model_hint(params)
            if projected is None:
                projected = selection_requested or model_id
            resolved = self._knowledge_model_selection(config, projected)
            if resolved is None:
                raise ValueError("Kiro BYO Knowledge extraction model unavailable; no Kiro fallback")
            model_id = config.public_model_id(resolved[1])
            selection_requested, selection_source = projected, "knowledge_model"
            selected_type = None
            background_mode_pack = background_mode_type = ""
        elif self._is_kirocrew_background_agent(agent):
            projected = self._background_model_hint(params)
            if projected is None:
                # Old Auto sessions are readable history, but their materialized
                # provider is not a saved background model pin.
                if stored_selection_source.startswith("background_auto") or stored_selection_source in ("background_type", "background_unavailable", "background_unconfigured"):
                    projected = explicit_background_model(selection_requested)
                else:
                    projected = explicit_background_model(record.get("model"))
            resolved, _ = self._background_model_selection(
                config, projected, use_runtime_evidence=host_options.allows_runtime_evidence,
            )
            model = resolved[1] if resolved is not None else None
            current = config.public_model_id(model) if model is not None else ""
            if current != model_id or model is None:
                thinking_mode, thinking_user_set = self._thinking_default(model), False
                effort, effort_user_set = self._effort_default(model), False
            model_id, selection_requested = current, projected
            selection_source = ("host_session_restore" if model is not None else
                                "background_unavailable" if projected else "background_unconfigured")
            background_mode_pack = ""
            background_mode_type = ""
            selected_type = None
        elif not selection_source.startswith("background_auto") and selection_source != "background_type":
            # A restored pinned/fallback selection did not execute under the
            # former background policy; never advertise stale provenance.
            background_mode_pack = ""
            background_mode_type = ""
        if agent.agent_id not in {"kirocrew-lite", "kirocrew-knowledge"} and not host_options_pending and not session_form_allowed(SimpleNamespace(agent=agent, host_options=host_options, host_work_link=host_link if has_host_link else stored_link)):
            # Re-evaluate the ORIGINAL selection, not the chat fallback above.
            # An explicitly supplied current host pin takes precedence; a
            # stored automatic/default selection is not a utility role pin.
            current_pin = adapter_for_session_params(params).session_hints(params).requested_model
            inherited_sources = {"default_type", "default_model", "restore_fallback", "nonform_default", "core_auto", "mode_uninstalled_fallback", "background_type"}
            saved_pin = selection_requested or str(record.get("model") or "")
            if not current_pin and (stored_selection_source in inherited_sources or stored_selection_source.startswith("background_auto")):
                saved_pin = ""
            selection_requested = current_pin or saved_pin
            model, _ = self._background_model_selection(config, selection_requested, use_runtime_evidence=False)
            model_id = config.public_model_id(model[1]) if model is not None else ""
            selection_source = "host_session_restore" if model_id else "nonform_unavailable"
            selected_type = None
            background_mode_pack = background_mode_type = ""
            if not model_id and selection_requested:
                # Restore re-runs form admission. A Form/Type pin can only come
                # from a form source; reject it openly instead of materialising
                # a billable model the source never asked for.
                restore_rejected_pin = selection_requested
                if parse_type_selection(selection_requested) is not None or selection_requested.lower() == "auto":
                    restore_rejected_kind = "form"
                    restore_rejected_reason = "nonform_source_rejects_form_pin"
                else:
                    restore_rejected_kind = "concrete"
                    restore_rejected_reason = "nonform_source_pin_unavailable"
            if model_id != str(record.get("model") or ""):
                effort = self._effort_default(model[1] if model else None)
                thinking_mode = self._thinking_default(model[1] if model else None)
                effort_user_set = thinking_user_set = False
        restore_fallback_data: dict[str, Any] | None = None
        restore_rejected_data: dict[str, Any] | None = None
        with session_candidate(release=self._release_session_resources,
                               current=self._get_session, trace=self.trace) as candidate:
            candidate.mcp = mcp = None if (host_options.side_read_only or agent.denies_all_tools) else self._mcp_from_params(
                params, share_catalog=not host_options.crew_managed,
            )
            candidate.native = native = None if agent.denies_native_tools else self._native_from_params(cwd, additional_directories)
            candidate.session = session = Session(
                **session_task_state(crew_managed=host_options.crew_managed),
                session_id=session_id,
                cwd=cwd,
                model=model_id,
                host_options=host_options,
                host_options_pending=host_options_pending,
                host_options_restoring=host_options_pending,
                crew_graph_owned_seen=bool(old_session and crew_owns_task_graph(old_session)),
                selection_kind="type" if selected_type is not None else "concrete",
                selection_source=selection_source,
                selection_requested=selection_requested,
                background_mode_pack=background_mode_pack,
                background_mode_type=background_mode_type,
                additional_directories=additional_directories,
                effort=effort,
                thinking_mode=thinking_mode,
                effort_user_set=effort_user_set,
                thinking_user_set=thinking_user_set,
                agent=agent,
                host_work_link=stored_link,
                messages=[m for m in record.get("messages", []) if isinstance(m, dict)],
                events=[e for e in record.get("events", []) if isinstance(e, dict)],
                mcp=mcp,
                native=native,
                created_at=float(record.get("created_at") or time.time()),
                loaded_tool_names=[
                    str(name) for name in (record.get("loaded_tool_names") or [])
                    if isinstance(name, str) and name
                ][-DEFERRED_TOOL_ACTIVE_LIMIT:],
                route_pins={
                    str(key): (str(value[0]), str(value[1]))
                    for key, value in (record.get("route_pins") or {}).items()
                    if isinstance(key, str)
                    and isinstance(value, (list, tuple))
                    and len(value) == 2
                    and all(isinstance(item, str) and item for item in value)
                } if isinstance(record.get("route_pins"), dict) else {},
                updated_at=float(record.get("updated_at") or time.time()),
                storage_revision=int(record.get("storage_revision", 0)),
                storage_loaded=True,
            )
            session.visible_streaming_negotiated = (
                adapter_for_session_params(params).supports_visible_streaming(params)
            )
            self._normalize_session_reasoning(
                session,
                resolved[1] if resolved is not None else None,
            )
            host_link_changed = bind_work_link(session, host_link) if has_host_link else False
            append_lifecycle(
                session,
                "session/resume",
                {
                    "source": "load" if replay else "resume",
                    "model_selection": model_id,
                    "selection_kind": session.selection_kind,
                    "selection_source": session.selection_source,
                    "selection_requested": session.selection_requested,
                    "host_adapter": adapter_for_session_params(params).name,
                },
            )
            if restore_fallback_from and stored_model and session.selection_source == "restore_fallback":
                attribution = self._session_attribution_payload(session, stage="restore")
                restore_fallback_data = {
                    "requested_model": restore_fallback_from,
                    "final_model": session.model,
                    "final_selection_kind": session.selection_kind,
                    "final_selection_source": session.selection_source,
                    "stored_selection_source": stored_selection_source,
                    "reason": restore_fallback_reason,
                    "request_source": attribution["request_source"],
                    "request_source_basis": attribution["request_source_basis"],
                }
                append_lifecycle(session, "selection/restore_fallback", dict(restore_fallback_data))
            elif restore_rejected_pin and session.selection_source == "nonform_unavailable":
                attribution = self._session_attribution_payload(session, stage="restore")
                restore_rejected_data = {
                    "requested_model": restore_rejected_pin,
                    "final_model": session.model,
                    "rejected_kind": restore_rejected_kind,
                    "reason": restore_rejected_reason,
                    "stored_selection_source": stored_selection_source,
                    "selection_source": session.selection_source,
                    "request_source": attribution["request_source"],
                    "request_source_basis": attribution["request_source_basis"],
                    "form_allowed": attribution["form_allowed"],
                }
                append_lifecycle(session, "selection/form_pin_rejected", dict(restore_rejected_data))
            # A fresh privacy restriction or host binding is durable before we
            # acknowledge it. An unchanged ordinary load remains read-only.
            privacy_changed = host_options.confirmed and host_options.record() != record.get("crew_privacy")
            if (host_link_changed or privacy_changed) and not self._persist_session(session):
                raise SessionBusyError("could not persist Crew session policy; reload session")
            self._reconcile_restored_durable_runs(session, session_id)
            if mcp is not None and not host_options_pending:
                mcp.start_background()
            candidate.publish(self._put_session, restoring=True)
        self._runtime_event(
            "selection.resolved", session, data=self._selection_truth_payload(session, config)
        )
        if restore_fallback_data is not None:
            self._runtime_event("selection.restore_fallback", session, data=restore_fallback_data)
        elif restore_rejected_data is not None:
            self._runtime_event("selection.form_pin_rejected", session, data=restore_rejected_data)
        if replay:
            self._replay_session_history(session)
        return session, config

    def _reconcile_restored_durable_runs(self, session: Session, session_id: str) -> None:
        """Classify orphaned runs without replay or erasing side-effect evidence."""
        # A run left in a non-terminal state means the previous harness process
        # disappeared before it could close the Run. Mark that fact explicitly;
        # hotfix6 exposes the recovery boundary but does not auto-replay side
        # effects or pretend child transcripts survived the restart.
        run_store = self._durable_run_store()
        pending_runs = [
            row for row in run_store.pending(session_id=session_id)
            if not run_store.is_lease_active(row)
        ]
        if pending_runs:
            reconciled = []
            for pending in pending_runs:
                run_id = str(pending.get("run_id") or "")
                if run_id:
                    state = run_store.restart_recovery_state(pending)
                    try:
                        run_store.mark_recovery(run_id, state)
                        reconciled.append(pending)
                    except ValueError:
                        # A concurrent healthy owner may have renewed a lease.
                        # Never classify that run as orphaned.
                        continue
            pending_runs = reconciled
            if pending_runs:
                try:
                    stale_agents = self._agent_state_store().mark_session_stale(session_id)
                except OSError as exc:
                    # Advisory projection must not prevent session reconciliation.
                    stale_agents = 0
                    self.trace(f"agent state projection unavailable: {type(exc).__name__}")
                append_lifecycle(
                    session, "run/recovery_pending",
                    {"run_ids": [str(row.get("run_id") or "") for row in pending_runs], "stale_agents": stale_agents},
                )
                self._runtime_event(
                    "run.recovery.pending", session,
                    data={"runs": len(pending_runs), "stale_agents": stale_agents},
                )

    def _delete_persisted_session(self, session_id: str) -> None:
        try:
            self._session_path(session_id).unlink(missing_ok=True)
            self._legacy_session_path(session_id).unlink(missing_ok=True)
        except OSError as exc:
            self.trace(f"session delete failed session={session_id}: {exc}")


    @staticmethod
    def _session_paths_from_params(
        params: dict[str, Any],
        *,
        expected_cwd: str = "",
    ) -> tuple[str, tuple[str, ...]]:
        """Validate ACP v1 ``cwd`` + ``additionalDirectories``.

        ACP owns these roots, not Kiro BYO's persisted session file. On
        load/resume the client must send the complete intended list again;
        omitting it means no extra roots. ``cwd`` is immutable for a persisted
        session, matching the stable v1 session setup contract.
        """
        cwd_raw = str(params.get("cwd") or expected_cwd or "").strip()
        if not cwd_raw:
            raise ValueError("cwd is required")
        cwd_path = Path(cwd_raw).expanduser()
        if not cwd_path.is_absolute():
            raise ValueError("cwd must be an absolute path")
        try:
            cwd_path = cwd_path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"cwd is unavailable: {exc}") from exc
        if not cwd_path.is_dir():
            raise ValueError(f"cwd is not a directory: {cwd_path}")

        if expected_cwd:
            try:
                expected = Path(expected_cwd).expanduser().resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise ValueError(f"persisted cwd is unavailable: {exc}") from exc
            if os.path.normcase(os.path.abspath(str(expected))) != os.path.normcase(os.path.abspath(str(cwd_path))):
                raise ValueError(
                    f"cwd does not match the persisted session root: expected {expected}, got {cwd_path}"
                )

        raw_extra = params.get("additionalDirectories", [])
        if raw_extra is None:
            raw_extra = []
        if not isinstance(raw_extra, list):
            raise ValueError("additionalDirectories must be an array of absolute directories")
        extras: list[str] = []
        seen: set[str] = set()
        cwd_key = os.path.normcase(os.path.abspath(str(cwd_path)))
        for raw in raw_extra:
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("additionalDirectories entries must be non-empty strings")
            candidate = Path(raw).expanduser()
            if not candidate.is_absolute():
                raise ValueError(f"additionalDirectories entry must be absolute: {raw}")
            try:
                candidate = candidate.resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise ValueError(f"additionalDirectories entry is unavailable: {raw}: {exc}") from exc
            if not candidate.is_dir():
                raise ValueError(f"additionalDirectories entry is not a directory: {candidate}")
            key = os.path.normcase(os.path.abspath(str(candidate)))
            if key == cwd_key or key in seen:
                continue
            seen.add(key)
            extras.append(str(candidate))
        return str(cwd_path), tuple(extras)

    @staticmethod
    def _mcp_from_params(params: dict[str, Any], *, share_catalog: bool) -> McpManager | None:
        raw_mcp = params.get("mcpServers")
        if not isinstance(raw_mcp, list) or not raw_mcp:
            return None
        from ..runtime.mcp_client import McpManager

        return McpManager(raw_mcp, share_catalog=share_catalog, require_live_catalog=not share_catalog)

    def _native_from_params(
        self,
        cwd: str,
        additional_directories: tuple[str, ...] = (),
    ) -> NativeToolRuntime | None:
        if not cwd:
            return None
        from ..native_tools import NativeToolRuntime

        try:
            return NativeToolRuntime(cwd, additional_roots=additional_directories)
        except (SandboxError, OSError) as exc:
            # A missing/unusable workspace must fail closed for host tools without
            # taking down text chat or Crew MCP. Never silently widen to process cwd.
            self.trace(f"native runtime disabled cwd={cwd!r}: {exc}")
            return None

    @staticmethod
    def _custom_agent_from_params(params: dict[str, Any]) -> AgentProjection:
        """Consume the saved Crew agent projection for this session.

        Tool visibility and the active agent's ``allowedTools`` are preserved.
        Each applicable call still crosses Crew's permission gate.
        """
        projection = from_session_params(params)
        meta = params.get("_meta")
        marker = "kiro-byo/zero-tools"
        total_ban = isinstance(meta, dict) and marker in meta
        if total_ban and meta[marker] is not True:
            raise ValueError("Kiro BYO malformed zero-tool restriction")
        if (total_ban or projection.agent_id in ("kirocrew-knowledge", "kirocrew-lite")) and (
                not projection.explicit_zero_tools or projection.allowed_tools or params.get("mcpServers")):
            raise ValueError("Kiro BYO requires an explicit zero-tool projection")
        native_marker = "kiro-byo/no-native-tools"
        if isinstance(meta, dict) and native_marker in meta:
            if meta[native_marker] is not True or not projection.active:
                raise ValueError("Kiro BYO malformed native-tool restriction")
            # Keep the native-only veto separate from authored MCP selectors;
            # a server really named "builtin" may still be mounted by Crew.
            projection = replace(projection, native_tools_disabled=True)
        return projection

    @staticmethod
    def _current_mode_id(session: Session) -> str:
        return session.agent.agent_id or "default"

    def _session_start_payload(
        self, session: Session, config: KiroByoConfig, *, restored: bool = False,
    ) -> dict[str, Any]:
        mode_id = self._current_mode_id(session)
        mode_name = session.agent.agent_id or "Default"
        mode_description = (
            "Crew saved agent projection"
            if session.agent.agent_id
            else "Kiro BYO default session mode"
        )
        # ``modes`` is intentionally present on *every* session/new and
        # session/load response. KiroCrew 0.9's shared AcpRuntime uses that
        # response field as positive evidence that a persisted session was really
        # restored. Omitting it on an ordinary Kiro BYO session makes a successful
        # backend load look like a failed resume to the host.
        recoverable: list[dict[str, Any]] = []
        if restored:
            try:
                for row in self._durable_run_store().list(limit=10, session_id=session.session_id):
                    resume = RecoveryPolicy.durable_run(row, strategy="resume")
                    replan = RecoveryPolicy.durable_run(row, strategy="replan")
                    if not resume.safe and not replan.safe:
                        continue
                    recoverable.append({
                        "runId": str(row.get("run_id") or ""),
                        "status": str(row.get("status") or ""),
                        "recoveryState": str(row.get("recovery_state") or "clean"),
                        "resume": bool(resume.safe),
                        "replan": bool(replan.safe),
                    })
            except OSError:
                recoverable = []
        catalogue = self._session_models_payload(session, config)
        return {
            "sessionId": session.session_id,
            "models": catalogue,
            "configOptions": self._config_options(session, config, catalogue=catalogue),
            "modes": {
                "availableModes": [
                    {
                        "id": mode_id,
                        "name": mode_name,
                        "description": mode_description,
                    }
                ],
                "currentModeId": mode_id,
            },
            "_meta": {
                "kiro": {
                    "byoSessionPolicy": {
                        **session.host_options.public(),
                        "zeroTools": session.agent.explicit_zero_tools and not session.agent.allowed_tools,
                        "nativeToolsDisabled": session.agent.denies_native_tools and session.native is None,
                        "crewRole": crew_agent_role(session.agent.agent_id)
                        or session.host_options.orchestration_role
                        or session.host_work_link.get("role") or "ordinary",
                    },
                    "durableRecovery": {
                        "runs": recoverable,
                        "methods": ["_kiro/run/retry", "_kiro/run/resume", "_kiro/run/replan"],
                    },
                    **({"byoWorkLink": dict(session.host_work_link)} if session.host_work_link else {}),
                }
            },
        }

    @property
    def _pending_client_requests(self) -> dict[str, PendingClientRequest]:
        """Compatibility view; the broker owns the registry and its lock."""
        return self._client_requests._pending_client_requests

    def _resolve_client_response(self, msg: dict[str, Any]) -> bool:
        return self._client_requests._resolve_client_response(msg)

    def _request_client(self, method: str, params: dict[str, Any], *,
                        timeout: float = 300.0, cancel_event: threading.Event | None = None,
                        should_interrupt: Callable[[], bool] | None = None) -> dict[str, Any]:
        return self._client_requests._request_client(
            method, params, send=self.send,
            transport_failed=self._outbound_failed.is_set,
            transport_error=lambda: self._outbound_failure,
            host_disconnected=self._host_disconnected.is_set,
            timeout=timeout, cancel_event=cancel_event, should_interrupt=should_interrupt,
        )

    _unwrap_steer_message = staticmethod(acp_client_requests._unwrap_steer_message)

    _emit_steer_info = acp_client_requests._emit_steer_info

    _queue_steer = acp_client_requests._queue_steer

    _clear_steers = acp_client_requests._clear_steers

    _emit_steer_consumed = acp_client_requests._emit_steer_consumed

    _interrupt_requested = staticmethod(acp_client_requests._interrupt_requested)


    def _handle_notification(self, method: str, params: dict[str, Any]) -> None:
        # Notifications must remain cheap and non-blocking. In particular cancel
        # is handled by the sole stdin reader while the prompt runs on a worker.
        if method != "session/cancel":
            return
        session_id = str(params.get("sessionId") or "")
        session = self._get_session(session_id)
        if session is not None:
            now = time.perf_counter()
            with session.state_lock:
                session.cancel_source = "client_session_cancel"
                session.cancel_requested_at = now
                active = bool(session.active_turn)
                elapsed_ms = (
                    max(0.0, (now - session.turn_started_at) * 1000.0)
                    if session.turn_started_at > 0.0 else -1.0
                )
                session.cancel_event.set()
            self._runtime_event(
                "control.cancel.requested",
                session,
                data={
                    "source": "client_session_cancel",
                    "active_turn": active,
                    "elapsed_ms": elapsed_ms,
                },
            )
            self._clear_steers(session)

    def _handle_initialize_request(self, req_id: Any, params: dict[str, Any]) -> None:
        del params
        self.result(
            req_id,
            initialize_result(visible_streaming=visible_streaming_mode() != VISIBLE_STREAMING_OFF),
        )
        self._initialize_responded.set()

    def _handle_connection_configuration_request(self, req_id: Any, params: dict[str, Any]) -> None:
        # Compatibility only: BYO has no KAS account picker or account settings.
        # Never load provider config, credentials, sessions or disk on this read.
        if params.get("observer") != "connection":
            self.error(req_id, -32602, "only the connection observer is supported")
            return
        self.result(req_id, {"view": {"observer": "connection"}, "settings": []})

    def _handle_session_new_request(self, req_id: Any, params: dict[str, Any]) -> None:
        t_session = time.perf_counter()
        try:
            host_options, host_options_pending = initial_options(params)
            _, host_work_link = work_link_from_params(params)
            host_options = inherit_parent_privacy(self, host_options, host_work_link)
        except ValueError as exc:
            self.error(req_id, -32602, str(exc))
            return
        try:
            config = self._config()
        except ConfigError as exc:
            self.error(req_id, -32602, f"Kiro BYO configuration error: {exc}")
            return
        t_config = time.perf_counter()
        session_id = f"kiro-byo-{uuid.uuid4()}"
        selected_model = default_type_selection_id(config) if config.models and config.mode_pack != "core" else self.default_model(config)
        selection_source = "default_type" if config.models and config.mode_pack != "core" else "default_model"
        selection_requested = ""
        background_mode_pack = ""
        background_mode_type = ""
        host_adapter = adapter_for_session_params(params)
        host_hints = host_adapter.session_hints(params)
        requested_model = host_hints.requested_model
        # The lightweight role accepts only its explicit native Crew selection.
        try:
            agent = self._custom_agent_from_params(params)
        except ValueError as exc:
            self.error(req_id, -32602, str(exc))
            return
        if agent.agent_id == "kirocrew-knowledge":
            try:
                selection_requested = self._knowledge_model_hint(params) or ""
            except ValueError as exc:
                self.error(req_id, -32602, str(exc))
                return
            resolved = self._knowledge_model_selection(config, selection_requested)
            if resolved is None:
                self.error(req_id, -32602, "Kiro BYO Knowledge: configured extraction model unavailable; no Kiro fallback")
                return
            selected_type = None
            selected_model = config.public_model_id(resolved[1])
            selection_source = "knowledge_model"
        elif self._is_kirocrew_background_agent(agent):
            try:
                selection_requested = self._background_model_hint(params) or ""
            except ValueError as exc:
                self.error(req_id, -32602, str(exc))
                return
            resolved, _ = self._background_model_selection(
                config, selection_requested, use_runtime_evidence=host_options.allows_runtime_evidence,
            )
            selected_type = None
            selected_model = config.public_model_id(resolved[1]) if resolved is not None else ""
            selection_source = ("host_session_new" if resolved is not None else
                                "background_unavailable" if selection_requested else "background_unconfigured")
        else:
            if requested_model:
                requested_type = self._type_for_selection(config, requested_model, fallback=False)
                if requested_type is not None:
                    selected_model = type_selection_id(config.mode_pack, requested_type)
                    selection_source = "host_session_new"
                    selection_requested = "auto" if automatic_type_selection(requested_model) else requested_model
                elif config.resolve_model(requested_model) is not None:
                    selected_model = requested_model
                    selection_source = "host_session_new"
                    selection_requested = requested_model
                elif requested_model.lower() == "auto" and config.models and config.mode_pack != "core":
                    selection_requested = "auto"
                    selected_model = default_type_selection_id(config)
                elif (not host_options_pending
                      and session_form_allowed(SimpleNamespace(
                          agent=agent, host_options=host_options, host_work_link=host_work_link,
                      ))
                      and self._explicit_concrete_model_request(config, requested_model)):
                    # An explicit concrete request that cannot serve this chat
                    # must not silently become the default model: that would
                    # misrepresent the host's choice to the user. Utility roles
                    # and non-form handles keep their own explicit paths below.
                    self.error(
                        req_id,
                        INVALID_PARAMS.code,
                        f"requested model is unavailable: {requested_model}",
                        data={
                            "reason_code": MODEL_UNAVAILABLE,
                            "requested_model": requested_model,
                            "availability": self._model_unavailable_availability(config, requested_model),
                            "error_site": self._error_site_here(),
                        },
                    )
                    return
            selected_type = self._type_for_selection(config, selected_model) if config.models else None
            if selected_type is not None:
                selected_model = type_selection_id(config.mode_pack, selected_type)
            resolved = config.resolve_model(selected_model) if config.models and selected_type is None else None
        if agent.agent_id not in {"kirocrew-lite", "kirocrew-knowledge"} and not host_options_pending and not session_form_allowed(SimpleNamespace(agent=agent, host_options=host_options, host_work_link=host_work_link)):
            # Applies to Core as well as all installed Mode packs. Crew may
            # start an unpinned handle and set the role model immediately after
            # session/new; allow that handshake, but no prompt until a pin lands.
            selection_requested = requested_model or ""
            resolved, _ = self._background_model_selection(config, selection_requested, use_runtime_evidence=False)
            selected_model = config.public_model_id(resolved[1]) if resolved is not None else ""
            selection_source = "host_session_new" if selected_model else "nonform_unavailable"
            selected_type = None
        effective_model = resolved[1] if resolved is not None else None
        # Types own effort internally and therefore start with no session-wide
        # effort state. Concrete-model sessions may still accept an explicit
        # host effort selection when that model actually advertises it.
        initial_effort = "" if selected_type is not None else self._effort_default(effective_model)
        initial_thinking = "" if selected_type is not None else self._thinking_default(effective_model)
        requested_effort = host_hints.requested_effort
        effort_user_set = False
        if (
            selected_type is None
            and effective_model is not None
            and requested_effort in effective_model.selectable_effort_levels
        ):
            initial_effort = requested_effort
            effort_user_set = True
        requested_thinking = host_hints.requested_thinking
        thinking_user_set = False
        if selected_type is None and effective_model is not None and requested_thinking in self._thinking_choices(effective_model):
            initial_thinking = requested_thinking
            thinking_user_set = True
        try:
            cwd, additional_directories = self._session_paths_from_params(params)
        except ValueError as exc:
            self.error(req_id, -32602, str(exc))
            return
        with session_candidate(release=self._release_session_resources,
                               current=self._get_session, trace=self.trace) as candidate:
            try:
                candidate.mcp = mcp = None if (host_options.side_read_only or agent.denies_all_tools) else self._mcp_from_params(
                    params, share_catalog=not host_options.crew_managed,
                )
            except Exception as exc:
                self.error(req_id, -32603, f"failed to start session MCP servers: {exc}")
                return
            t_mcp = time.perf_counter()
            candidate.native = native = None if agent.denies_native_tools else self._native_from_params(cwd, additional_directories)
            candidate.session = session = Session(
                **session_task_state(crew_managed=host_options.crew_managed),
                session_id=session_id,
                cwd=cwd,
                model=selected_model,
                host_options=host_options,
                host_options_pending=host_options_pending,
                selection_kind="type" if selected_type is not None else "concrete",
                selection_source=selection_source,
                selection_requested=selection_requested,
                background_mode_pack=background_mode_pack,
                background_mode_type=background_mode_type,
                effort=initial_effort,
                thinking_mode=initial_thinking,
                effort_user_set=effort_user_set,
                thinking_user_set=thinking_user_set,
                additional_directories=additional_directories,
                agent=agent,
                mcp=mcp,
                native=native,
            )
            session.visible_streaming_negotiated = host_adapter.supports_visible_streaming(params)
            if host_work_link:
                bind_work_link(session, host_work_link)
            append_lifecycle(
                session,
                "session/start",
                {
                    "source": "new",
                    "model_selection": selected_model,
                    "selection_kind": session.selection_kind,
                    "selection_source": session.selection_source,
                    "selection_requested": session.selection_requested,
                    "host_adapter": host_hints.host,
                },
            )
            if not self._persist_session(session):
                self.error(req_id, -32603, "Session checkpoint could not be saved")
                return
            # Warm up without making session/new wait for the MCP handshake.
            if mcp is not None and not host_options_pending:
                mcp.start_background()
            candidate.publish(self._put_session)
        self._runtime_event(
            "selection.resolved", session, data=self._selection_truth_payload(session, config)
        )
        self.result(req_id, self._session_start_payload(session, config))
        # Local evidence only: the installed Crew child emitted a successful
        # ACP response after initialize. This is NOT Bot/Worker certification.
        if self._initialize_responded.is_set() and not session.host_options_pending:
            record_session_response()
        # Ingress evidence distinguishes "Crew never reached BYO" from a later
        # ACP/session/admission failure. Privacy-gated like every runtime event.
        self._runtime_event(
            "acp.session.attributed", session,
            data=self._session_attribution_payload(
                session, stage="session_new", host_adapter=host_hints.host,
            ),
        )
        t_done = time.perf_counter()
        self.trace(
            f"session/new total={(t_done-t_session)*1000:.0f}ms "
            f"config={(t_config-t_session)*1000:.0f}ms "
            f"mcp_schedule={(t_mcp-t_config)*1000:.0f}ms "
            f"servers={len(mcp.servers) if mcp else 0} "
            f"cached_servers={len(mcp.catalog_cache_hits) if mcp else 0} "
            f"cached_tools={len(mcp.bindings) if mcp else 0} native_tools={len(native.specs()) if native else 0} "
            f"warmup={'awaiting_crew' if host_options_pending else 'background'}"
        )

    def _handle_host_options_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session = self._require_known_session(req_id, str(params.get("sessionId") or ""))
        if session is None:
            return
        if type(params.get("version")) is not int or params["version"] != HOST_OPTIONS_VERSION:
            self.error(req_id, -32602, "unsupported Crew session options version")
            return
        try:
            options = CrewSessionOptions.from_host(params.get("options"), confirmed=True)
        except ValueError as exc:
            self.error(req_id, -32602, str(exc))
            return
        if not session.turn_lock.acquire(blocking=False):
            self.error(req_id, -32002, "session is busy")
            return
        try:
            with self._sessions_lock:
                live = (self.sessions.get(session.session_id) is session
                        and not session.retired and not session.replacing)
            if not live or not session.host_options_pending:
                self.error(req_id, -32602, "session is not waiting for Crew options")
                return
            with self._session_transition_fence(session.session_id):
                self._assert_session_current(session)
                with session.state_lock:
                    previous = session.host_options
                    effective = (options.for_restore(previous) if session.host_options_restoring
                                 else options.restricted_by(previous))
                    session.host_options = inherit_parent_privacy(
                        self, effective, session.host_work_link,
                    )
                    saved = False
                    try:
                        saved = self._persist_session(session)
                    finally:
                        if not saved:
                            session.host_options = previous
                    if not saved:
                        self.error(req_id, -32603, "Crew session privacy checkpoint could not be saved")
                        return
                    if session.mcp is not None:
                        if session.host_options.side_read_only:
                            session.mcp.close()
                            session.mcp = None
                        else:
                            session.mcp.start_background()
                    session.host_options_pending = False
                    session.host_options_restoring = False
                self.result(req_id, {"applied": True, "byoSessionPolicy": session.host_options.public()})
                if self._initialize_responded.is_set():
                    record_session_response()
                # The late handshake is the first point where Crew's final
                # privacy/role projection is known; record the resolved scope.
                self._runtime_event(
                    "acp.session.attributed", session,
                    data=self._session_attribution_payload(session, stage="host_options"),
                )
        finally:
            session.turn_lock.release()

    def _handle_session_restore_request(
        self, req_id: Any, params: dict[str, Any], *, method: str
    ) -> None:
        t_session = time.perf_counter()
        session_id = str(params.get("sessionId") or "")
        if not session_id:
            self.error(req_id, -32602, "sessionId is required")
            return
        try:
            session, config = self._restore_session(
                session_id,
                params,
                replay=(method == "session/load"),
            )
        except SessionBusyError as exc:
            self.error(req_id, -32002, str(exc))
            return
        except KeyError:
            self.error(req_id, -32004, f"session not found: {session_id}")
            return
        except ConfigError as exc:
            self.error(req_id, -32602, f"Kiro BYO configuration error: {exc}")
            return
        except ValueError as exc:
            self.error(req_id, -32602, str(exc))
            return
        except Exception as exc:
            self.error(req_id, -32603, f"failed to restore session: {exc}")
            return
        self.result(req_id, self._session_start_payload(session, config, restored=True))
        self.trace(
            f"{method} total={(time.perf_counter()-t_session)*1000:.0f}ms "
            f"session={session_id} messages={len(session.messages)} "
            f"servers={len(session.mcp.servers) if session.mcp else 0} "
            f"cached_tools={len(session.mcp.bindings) if session.mcp else 0} "
            f"native_tools={len(session.native.specs()) if session.native else 0} "
            f"replay={method == 'session/load'}"
        )

    def _handle_session_list_request(self, req_id: Any, params: dict[str, Any]) -> None:
        cwd_filter = str(params.get("cwd") or "").strip()
        cursor_raw = str(params.get("cursor") or "").strip()
        try:
            offset = max(0, int(cursor_raw)) if cursor_raw else 0
        except ValueError:
            self.error(req_id, -32602, "invalid session/list cursor")
            return
        # Normalize malformed legacy timestamps before sorting. Raw float()
        # conversion here could fail the entire ACP session/list request even
        # though _session_info already handles corrupt historical values.
        infos = [info for record in self._persisted_session_records()
                 if (info := self._session_info(record)) is not None]
        infos.sort(key=lambda info: info.get("updatedAt", ""), reverse=True)
        if cwd_filter:
            infos = [info for info in infos if info.get("cwd") == cwd_filter]
        page_size = 100
        page = infos[offset : offset + page_size]
        result: dict[str, Any] = {"sessions": page}
        if offset + page_size < len(infos):
            result["nextCursor"] = str(offset + page_size)
        self.result(req_id, result)

    def _require_live_session(self, req_id: Any, params: dict[str, Any]) -> Session | None:
        """Shared public session control lookup; preserve ACP error codes."""
        session_id = str(params.get("sessionId") or "").strip()
        if not session_id:
            self.error(req_id, -32602, "sessionId is required")
            return None
        session = self._get_session(session_id)
        if session is None:
            self.error(req_id, -32004, f"session not found: {session_id}")
        return session

    def _handle_session_steer_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session = self._require_live_session(req_id, params)
        if session is None:
            return
        session_id = session.session_id
        message = str(params.get("message") or "")
        if not self._unwrap_steer_message(message):
            self.error(req_id, -32602, "steer message is required")
            return
        message_id = str(params.get("messageId") or "").strip() or f"steer-{uuid.uuid4()}"
        origin = str(params.get("origin") or "user")
        if origin not in {"user", "automation"}:
            self.error(req_id, -32602, "invalid steering origin")
            return
        queued, status = self._queue_steer(session, message, message_id, origin=origin)
        if status == "conflicting_message_id":
            self.error(req_id, -32602, "messageId already used for different steering text")
            return
        result: dict[str, Any] = {"queued": queued, "messageId": message_id}
        if status.startswith("duplicate_"):
            result["duplicate"] = status.removeprefix("duplicate_")
        elif not queued:
            result["dropped"] = status
        self.result(req_id, result)

    def _handle_session_steer_clear_request(self, req_id: Any, params: dict[str, Any]) -> None:
        """Crew retract contract: clear unread steers only, not the live turn.

        The answer acknowledges the clear operation, NOT delivery evidence.
        Only a nonempty drop emits the native explicit-clear notification.
        Crew owns edit/unsend/requeue and resends the other dropped messages.
        """
        session = self._require_live_session(req_id, params)
        if session is None:
            return
        from ..session.steering import retract_queued_steers
        retract_queued_steers(session, acknowledge=lambda: self.result(req_id, {"cleared": True}),
                              emit=self._emit_steer_info)

    def _handle_session_compact_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session = self._require_live_session(req_id, params)
        if session is None:
            return
        preserve_context = str(params.get("context") or "")
        self.result(
            req_id,
            {"success": self._run_manual_compaction(
                session, preserve_context=preserve_context
            )},
        )

    def _require_known_session(self, req_id: Any, session_id: str) -> Session | None:
        """Resolve shared Agent/Team/control RPC ownership with one ACP error contract."""
        session = self._get_session(session_id)
        if session is None:
            self.error(req_id, -32602, "unknown session")
        return session

    def _handle_session_set_config_option_request(
        self, req_id: Any, params: dict[str, Any]
    ) -> None:
        session_id = str(params.get("sessionId") or "")
        session = self._require_known_session(req_id, session_id)
        if session is None:
            return
        config_id = str(params.get("configId") or "")
        value = str(params.get("value") or "")
        try:
            config = self._config()
        except ConfigError as exc:
            self.error(req_id, -32602, f"Kiro BYO configuration error: {exc}")
            return

        # Model/config selection is the next-turn control plane. Never mutate a
        # session while its model/tool loop owns the turn lock; a simultaneous
        # selection would otherwise alter the active turn mid-flight.
        if not session.turn_lock.acquire(blocking=False):
            self.error(req_id, -32002, "session has an active turn; retry configuration after it completes")
            return
        # Even an invalid option must not reply before the lock is released:
        # clients often retry immediately when they receive an ACP error.
        self._begin_prompt_response_buffer(req_id)
        notify_changed = False
        try:
            with session.state_lock:
                if config_id == "host_tool_approval":
                    # Host gate is monotone and never persisted across sessions.
                    if value != "required":
                        self.error(req_id, -32602, "host tool approval cannot be disabled via ACP")
                        return
                    session.host_tool_approval_required = True
                elif config_id == MODEL_CONFIG_ID:
                    if not self._set_model(session, config, value):
                        self.error(req_id, -32602, f"unknown model: {value}")
                        return
                elif config_id == THINKING_CONFIG_ID:
                    if self._type_for_selection(config, session.model) is not None:
                        self.error(req_id, -32602, "deep-thinking is configured per model, not on a routed Type")
                        return
                    resolved = self._resolved_model(config, session)
                    if resolved is None:
                        self.error(req_id, -32602, "current model is no longer configured")
                        return
                    _provider, model = resolved
                    canonical = value.strip().lower()
                    if canonical not in self._thinking_choices(model):
                        self.error(req_id, -32602, f"unsupported deep-thinking mode for {model.name}: {value}")
                        return
                    session.thinking_mode = canonical
                    session.thinking_user_set = True
                elif config_id == EFFORT_CONFIG_ID or config_id in LEGACY_EFFORT_CONFIG_IDS:
                    if self._type_for_selection(config, session.model) is not None:
                        self.error(req_id, -32602, "reasoning effort is managed automatically by the active Type")
                        return
                    resolved = self._resolved_model(config, session)
                    if resolved is None:
                        self.error(req_id, -32602, "current model is no longer configured")
                        return
                    _provider, model = resolved
                    canonical = value.strip().lower()
                    # Crew's Default clears a concrete model's manual pin.
                    # Type selection is rejected above; no seven-form Auto
                    # strategy is activated by this control. Accept older
                    # spelling aliases for backward compatibility.
                    if canonical in {"", "auto", "default", "provider_default"}:
                        session.effort = self._effort_default(model)
                        session.effort_user_set = False
                    else:
                        if canonical not in model.selectable_effort_levels:
                            self.error(req_id, -32602, f"unsupported configurable effort for {model.name}: {value}")
                            return
                        session.effort = canonical
                        session.effort_user_set = True
                else:
                    self.error(req_id, -32602, f"unknown config option: {config_id}")
                    return
            self._persist_session(session)
            updated_options = self._config_options(session, config)
            self.result(req_id, {"configOptions": updated_options})
            notify_changed = True
        finally:
            # Every terminal response (success *or* failure) is fenced by the
            # released control lock. The queued ACP response is the client's
            # signal that the next model/effort operation is safe to send.
            session.turn_lock.release()
            terminal = self._take_prompt_response_buffer(req_id)
            if terminal is not None:
                self.send(terminal)
        if notify_changed:
            self._notify_config_update(session, config)

    def _handle_session_set_model_request(self, req_id: Any, params: dict[str, Any]) -> None:
        """Legacy ACP model picker: reject invalid or racing requests, never fake success."""
        session_id = str(params.get("sessionId") or "")
        session = self._require_known_session(req_id, session_id)
        if session is None:
            return
        requested = params.get("modelId")
        if not isinstance(requested, str) or not requested.strip():
            self.error(req_id, -32602, "modelId must be a non-empty string")
            return
        try:
            config = self._config()
        except ConfigError as exc:
            self.error(req_id, -32602, f"Kiro BYO configuration error: {exc}")
            return
        if not session.turn_lock.acquire(blocking=False):
            self.error(req_id, -32002, "session has an active turn; retry model selection after it completes")
            return
        self._begin_prompt_response_buffer(req_id)
        notify_changed = False
        try:
            with session.state_lock:
                if not self._set_model(session, config, requested):
                    self.error(req_id, -32602, f"unknown model: {requested}")
                    return
            self._persist_session(session)
            self.result(req_id, {})
            notify_changed = True
        finally:
            session.turn_lock.release()
            terminal = self._take_prompt_response_buffer(req_id)
            if terminal is not None:
                self.send(terminal)
        if notify_changed:
            self._notify_config_update(session, config)

    def _handle_session_set_mode_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        session = self._require_known_session(req_id, session_id)
        if session is None:
            return
        requested = str(params.get("modeId") or "").strip()
        current = self._current_mode_id(session)
        if not requested or requested != current:
            self.error(req_id, -32602, f"unknown mode: {requested or '<empty>'}")
            return
        self.result(req_id, {})


    @staticmethod
    def _prompt_blocks_from_user_message(message: dict[str, Any]) -> list[dict[str, Any]]:
        """Compatibility entry point for the shared ACP content codec."""
        return prompt_blocks_from_user_message(message)


    _handle_work_bind_request = handle_work_bind_request


    def handle(self, msg: dict[str, Any], *, received_at: float | None = None) -> None:
        method = msg.get("method")
        if method is None:
            return
        method = str(method)
        req_id = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if req_id is None:
            self._handle_notification(method, params)
            return
        if method == "session/prompt":
            self._handle_prompt_request(req_id, params, received_at=received_at)
            return
        if method in {"session/load", "session/resume"}:
            self._handle_session_restore_request(req_id, params, method=method)
            return

        handler_name = ACP_REQUEST_HANDLERS.get(method)
        if handler_name is None:
            self.error(req_id, -32601, f"method not found: {method}")
            return
        getattr(self, handler_name)(req_id, params)

    def _safe_handle(self, msg: dict[str, Any], received_at: float | None = None) -> None:
        # No new model/tool execution from queued work after the ACP peer exits.
        if self._host_disconnected.is_set() and str(msg.get("method")) in {
            "session/prompt", "_kiro/run/resume", "_kiro/run/retry", "_kiro/run/replan",
            "_kiro/agent/send", "_kiro/agent/resume", "_kiro/team/send", "_kiro/team/spawn",
            "_kiro/workspace/apply", "_kiro/workspace/remove", "_kiro/workspace/check",
            "_kiro/team/recycle", "_kiro/session/compact",
        }:
            if msg.get("id") is not None and not self._outbound_failed.is_set():
                self.error(msg["id"], -32002, "ACP host disconnected; execution not admitted")
            return
        params = msg.get("params")
        method = msg.get("method")
        session = None
        if (isinstance(params, dict) and params.get("sessionId") and method not in {
            "session/new", "session/load", "session/resume", "_kiro/session/host_options",
        }):
            session = self._get_session(str(params.get("sessionId") or ""))
        previous = getattr(self._wire_request_local, "session", None)
        self._wire_request_local.session = session
        try:
            # Late work-link binding can restrict a pooled session on this
            # prompt. Leave its wire frame out until the guarded turn binds it.
            meta = params.get("_meta") if isinstance(params, dict) else None
            kiro = meta.get("kiro") if isinstance(meta, dict) else None
            if not (isinstance(kiro, dict) and "byoWorkLink" in kiro):
                self._trace_acp_frame("acp.inbound", msg, session)
            if received_at is None:
                self.handle(msg)
            else:
                self.handle(msg, received_at=received_at)
        except Exception as exc:
            req_id = msg.get("id")
            request_session_id = (
                str(params.get("sessionId"))
                if isinstance(params, dict) and params.get("sessionId")
                else None
            )
            spec = classify_exception(exc, session_id=request_session_id)
            # Sanitised source location makes otherwise opaque errors actionable
            # without logging prompt text, provider payloads or keys. Session
            # busy is expected control flow and stays out of diagnostics.
            site = self._exception_error_site(exc)
            if not isinstance(exc, SessionBusyError):
                self.trace(
                    f"unhandled ACP error method={msg.get('method')!r} id={req_id!r}: "
                    f"{type(exc).__name__} reason={spec.reason_code} site={site}"
                )
            if req_id is not None:
                try:
                    self.error(
                        req_id,
                        spec.code,
                        error_message(exc, spec),
                        data={"reason_code": spec.reason_code, "error_site": site},
                    )
                except Exception:
                    pass
        finally:
            self._wire_request_local.session = previous

    def _submit_inbound(self, msg: dict[str, Any], received_at: float | None) -> None:
        if not self._inbound_slots.acquire(blocking=False):
            if msg.get("id") is not None:
                self.error(msg["id"], -32002, "ACP request capacity reached; host may retry after active work completes")
            return
        try:
            future = self._executor.submit(self._safe_handle, msg, received_at)
        except BaseException:
            self._inbound_slots.release()
            raise
        future.add_done_callback(lambda _: self._inbound_slots.release())

    def _discard_oversized_inbound_frame(self) -> None:
        """Advance stdin to the next line boundary after an over-long frame.

        Reads are bounded, so a client that never terminates the line cannot
        grow memory while we drain it.
        """
        while True:
            tail = self.stdin.readline(64 * 1024)
            if not tail or tail.endswith("\n"):
                return

    def run(self) -> int:
        """Run a full-duplex stdio JSON-RPC loop.

        The stdin reader NEVER executes a long prompt.  It only parses/routs
        frames, so responses to agent→client permission requests, cancellation,
        and steering can arrive while a provider HTTP request is in flight.
        """
        # Start the dedicated outbound writer before processing any frame so
        # send() enqueues instead of blocking the caller on the stdout pipe.
        self._start_outbound_writer()
        try:
            while True:
                raw = self.stdin.readline(_MAX_INBOUND_FRAME_CHARS + 1)
                if not raw:
                    break
                # Check before the oversized-frame branch: that branch returns
                # to the read loop without touching the writer, so a dead
                # stdout would otherwise stay unnoticed while every inbound
                # frame is over the limit.
                if self._outbound_failed.is_set():
                    raise OutboundTransportError("ACP stdout transport failed") from self._outbound_failure
                if len(raw) > _MAX_INBOUND_FRAME_CHARS:
                    # The prefix is not trustworthy JSON, so there is no id to
                    # answer. Consume the rest of the line first: dropping only
                    # the prefix would make the next read parse a fragment.
                    # When the read stopped on the newline itself, the stream is
                    # already aligned and draining would eat the next frame.
                    if not raw.endswith("\n"):
                        self._discard_oversized_inbound_frame()
                    self.trace(
                        f"inbound frame dropped pid={os.getpid()} "
                        f"reason=oversized limit_chars={_MAX_INBOUND_FRAME_CHARS}"
                    )
                    continue
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue

                received_at = time.perf_counter() if msg.get("method") == "session/prompt" else None
                # Responses to requests Kiro BYO issued to the Crew client must be
                # consumed by this one reader and handed to their prompt worker.
                if self._resolve_client_response(msg):
                    continue

                method = msg.get("method")
                # These stateless control reads cannot wait behind model turns,
                # a blocked credential store, or session creation workers.
                if method in {"initialize", "_kiro/configuration/getState"} and msg.get("id") is not None:
                    started = time.perf_counter()
                    self._safe_handle(msg)
                    self.trace(f"control pid={os.getpid()} method={method} elapsed_ms={(time.perf_counter()-started)*1000:.1f}")
                    continue
                # Cancel and steer are control-plane latency sensitive. They touch
                # only thread-safe events/queues, so handle them immediately rather
                # than letting a saturated worker pool delay them.
                if method == "session/cancel" and msg.get("id") is None:
                    self._safe_handle(msg)
                    continue
                if method in {"_session/steer", "_session/steer/clear"}:
                    self._safe_handle(msg)
                    continue

                self._submit_inbound(msg, received_at)
        finally:
            # Set before signalling sessions: permission waits and queued work
            # must observe disconnect even if no session is associated yet.
            self._host_disconnected.set()
            with self._sessions_lock:
                sessions = list(self.sessions.values())
            for session in sessions:
                self._signal_cancel(session, "server_shutdown")
            self._executor.shutdown(wait=True, cancel_futures=False)
            # Retiring sessions belong exclusively to their retirement worker.
            # Do not persist/close them again here: doing so can race deletion
            # or resurrect a session after a deferred session/delete.
            with self._sessions_lock:
                retirement_workers = list(self._retirement_workers)
            for worker in retirement_workers:
                worker.join(timeout=10.0)
            sessions = self._live_sessions.drain()
            for session in sessions:
                try:
                    self._persist_session(session)
                except Exception as exc:
                    self.trace(f"shutdown session persistence failed: {type(exc).__name__}")
                finally:
                    self._release_session_resources(session, suppress_errors=True)
            # All terminal frames (including shutdown persistence results) have
            # now been enqueued. Signal the writer to flush the remaining queue
            # and stop, then wait for it so the process does not exit mid-frame.
            if self._writer_started:
                try:
                    self._outbound.put_nowait(None)
                except queue.Full:
                    # A stalled stdout must not block process shutdown.
                    pass
                self._writer_thread.join(timeout=10.0)
            failures = self.cardinal_modules.stop()
            if failures:
                self.trace("Cardinal service shutdown incomplete: " + ", ".join(failures))
        return 0

def _force_utf8_std_streams() -> None:
    """ACP frames are UTF-8 on the wire. On Windows a child's stdout/stdin
    default to the system locale (e.g. GBK), so any non-ASCII byte breaks the
    parent's UTF-8 frame decode. Pin the real process streams to UTF-8 here, at
    the subprocess entry point, so BYO is reliable on non-UTF-8 hosts. Guarded
    so a stream that cannot be reconfigured (already wrapped, redirected) is left
    untouched rather than crashing startup."""
    for stream in (sys.stdin, sys.stdout):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8")
        except (ValueError, OSError):
            pass


def run_acp() -> int:
    _force_utf8_std_streams()
    started = time.perf_counter()
    server = AcpServer()
    server.trace(f"ready pid={os.getpid()} parent_pid={os.getppid()} harness=kiro-byo init_ms={(time.perf_counter()-started)*1000:.1f}")
    return server.run()

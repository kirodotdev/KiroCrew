"""Tool-side effect classification and last-moment host interruption gate.

The existing Crew grant remains authoritative. Unknown external tools are
potential writes; this policy does not grant authorization or dispatch tools.
"""
from __future__ import annotations

from typing import Any
from .mcp_schema_validation import DEFERRED_TOOL_SEARCH_NAME
from .native_tool_dispatch import _SPECIALIST_TOOLS

_RELAY_GATHERING_CAPABILITIES = frozenset({"fs_read", "web_fetch", "web_search"})
SAFE_TOOL_EFFECTS = frozenset({"pure", "read"})
_MUTATING_NATIVE_TOOLS = frozenset({
    "write", "edit", "delete_file", "shell", "execute_shell_process", "control_shell_process"
})


def tool_call_effect(session: Any, call: Any, classify: Any) -> str:
    """Provider-delegated search may be billable even though local search is read-only."""
    if call.name == "web_search":
        native = getattr(session, "native", None)
        if native is not None and native.has_tool(call.name):
            from ..providers.base import ToolCall
            try:
                arguments = ToolCall(call.call_id, call.name, call.arguments_text).validated_arguments()
            except (ValueError, TypeError):
                arguments = {}
            if arguments.get("strategy") == "provider_native":
                return "external_specialist"
    return classify(session, call.name)


class ToolEffectPolicyMixin:

    @staticmethod
    def _tool_interrupt_reason(session: Any) -> str:
        """Map ACP control-plane state to one native-tool interruption reason."""
        if session.cancel_event.is_set():
            return "cancelled"
        if session.steer_event.is_set():
            return "steered"
        return ""


    def _pre_dispatch_tool_interrupt(
        self, session: Any, call_id: str, tool_name: str, *, kind: str,
    ) -> tuple[str, str]:
        """Recheck Crew control state after approval and before side effects.

        Approval is not a license to dispatch after a cancel or steer arrives.
        The result is (message, outcome); an empty outcome means dispatch may
        proceed.  Callers are responsible for revoking any temporary grants.
        """
        reason = self._tool_interrupt_reason(session)
        if not reason:
            return "", ""
        message = (
            "Tool execution stopped before dispatch: user cancelled the turn."
            if reason == "cancelled" else
            "Tool execution stopped before dispatch: user steering changed the task."
        )
        self._emit_tool_status(session, call_id, status="failed", text=message)
        self._runtime_event(
            "tool.dispatch.blocked", session,
            data={"kind": kind, "call_id": call_id, "tool": tool_name, "reason": reason},
        )
        return message, reason


    @staticmethod
    def _tool_effect_class(session: Any, name: str) -> str:
        """Classify retry risk without trusting tool output text.

        MCP annotations are hints, so unknown third-party tools fail closed as
        possible writes. Native tools have app-owned capability contracts.
        """
        if not name:
            return "unknown_write"
        if name == DEFERRED_TOOL_SEARCH_NAME:
            return "pure"
        native = getattr(session, "native", None)
        if native is not None and native.has_tool(name):
            from ..native_specs import TOOL_ALIASES

            name = TOOL_ALIASES.get(name, name)
            if name in _SPECIALIST_TOOLS:
                return "external_specialist"
            try:
                capability = str(native.capability_for(name) or "")
            except Exception:
                capability = ""
            if capability in _RELAY_GATHERING_CAPABILITIES:
                return "read"
            if name == "write":
                return "idempotent_write"
            if name in _MUTATING_NATIVE_TOOLS or capability in {"fs_write", "shell"}:
                return "non_idempotent_write"
            return "unknown_write"
        # MCP annotations are untrusted server-supplied hints, not an enforced
        # permission or idempotency guarantee.  In particular, treating a
        # readOnlyHint as proven read-only could erase the execution transcript
        # after a failed turn and cause the model to replay external effects.
        # Until an authenticated Crew capability contract attests effects,
        # external tools must preserve the uncertain-side-effect boundary.
        return "unknown_write"


    @staticmethod
    def _relay_gathering_tool(session: Any, name: str) -> bool:
        """Whether a tool only gathers information (safe for the fast teammate).

        Fail-closed: MCP/third-party tools, shell and every write are NOT
        gathering, because their side effects cannot be proven from here.
        """
        if not name:
            return False
        if name == DEFERRED_TOOL_SEARCH_NAME:
            return True
        native = getattr(session, "native", None)
        if native is None or not native.has_tool(name):
            return False
        from ..native_specs import TOOL_ALIASES

        if TOOL_ALIASES.get(name, name) in _SPECIALIST_TOOLS:
            return False
        try:
            return native.capability_for(name) in _RELAY_GATHERING_CAPABILITIES
        except Exception:
            return False


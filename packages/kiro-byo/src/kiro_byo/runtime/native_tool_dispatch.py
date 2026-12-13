"""Native tool dispatch boundary for the ACP Turn Engine.

Only orchestrates existing policy, permission, scope, interruption and audit
contracts. NativeToolRuntime owns sandbox execution. No routing, Provider,
Durable Run admission, or Crew integration policy is defined here.
"""
from __future__ import annotations

import hashlib
import time
from typing import TYPE_CHECKING, Any

from ..cardinal.system import CardinalSystem
from ..session.paid_intents import paid_turn_current
from ..errors import ClientRequestError
from ..host.crew_session_options import options_for
from ..sandbox import SandboxError
from ..cardinal.specialist_receipt_contracts import SPECIALIST_TOOLS as _SPECIALIST_TOOLS

if TYPE_CHECKING:
    from ..native_tools import NativeInvocation


# Compatibility helper: local Saved Agent grants never bypass Crew's gate.
def _native_autoapproved(session: Any, invocation: NativeInvocation) -> bool:
    return False


# Legacy internal callers share the same admission implementation.
_claim_specialist_intent = CardinalSystem.reserve_specialist_intent


class NativeToolDispatchMixin:
    def _execute_native_tool(
        self, session: Any, call: Any, arguments: dict[str, Any]
    ) -> tuple[str, float, str]:
        from ..native_tools import NativeToolError, PermissionDecision, ToolValidationError

        self._runtime_event(
            "tool.call.started",
            session,
            data={"kind": "native", "call_id": call.call_id, "tool": call.name},
            content={"arguments": arguments},
        )
        invocation: NativeInvocation | None = None
        try:
            invocation = session.native.validate(call.name, arguments)
        except ToolValidationError as exc:
            result_text = f"Error: invalid {call.name} arguments: {exc}"
            self._emit_tool_call(session, call.call_id, call.name, arguments)
            self._emit_tool_status(session, call.call_id, status="failed", text=result_text)
            session.native.audit.record(
                session_id=session.session_id,
                call_id=call.call_id,
                tool=call.name,
                capability=session.native.capability_for(call.name),
                permission="not_requested",
                outcome="validation_failed",
                exit_code=None,
                detail=str(exc),
            )
            return result_text, 0.0, ""

        # The model can emit a stale or invented function call even when that
        # function was NOT in the current Saved Agent's advertised tool list.
        # Visibility is an execution constraint, not merely UI/model guidance.
        # This check must precede permission prompts and filesystem scope grants.
        available_native = {spec.name for spec in session.native.specs()}
        if invocation.spec.name not in self._native_visible_to_agent(session, available_native):
            result_text = "Permission denied: native tool is not visible to this Crew Saved Agent."
            self._emit_tool_call(session, call.call_id, invocation.spec.name, invocation.arguments)
            self._emit_tool_status(session, call.call_id, status="refused", text=result_text)
            session.native.audit.record(
                session_id=session.session_id,
                call_id=call.call_id,
                tool=invocation.spec.name,
                capability=invocation.spec.capability,
                permission="agent_tool_visibility",
                outcome="refused",
                exit_code=None,
            )
            return result_text, 0.0, ""

        decision = session.native.permission_engine.evaluate(invocation)
        if decision is PermissionDecision.DENY or (
            invocation.spec.name == "web_search"
            and invocation.arguments.get("strategy") == "provider_native"
            and options_for(session).side_read_only
        ):
            result_text = (
                f"Permission denied by the Kiro BYO native policy for {invocation.spec.name}."
            )
            self._emit_tool_call(session, call.call_id, invocation.spec.name, invocation.arguments)
            self._emit_tool_status(session, call.call_id, status="refused", text=result_text)
            session.native.audit.record(
                session_id=session.session_id,
                call_id=call.call_id,
                tool=invocation.spec.name,
                capability=invocation.spec.capability,
                permission="local_deny",
                outcome="refused",
                exit_code=None,
            )
            return result_text, 0.0, ""

        if invocation.spec.name == "edit" and "edits" in invocation.arguments:
            return self._execute_native_edit_batch(session, call, invocation)

        # Filesystem targets outside cwd/additionalDirectories are not an
        # automatic hard failure. Ask Crew/the user for that exact tool call,
        # then grant only the narrow directory roots needed by the invocation.
        # Crew owns any lasting approval; BYO releases each invocation's roots.
        try:
            scope_roots = session.native.required_scope_roots(invocation)
        except (SandboxError, NativeToolError, OSError) as exc:
            result_text = f"Error: {exc}"
            self._emit_tool_call(session, call.call_id, invocation.spec.name, invocation.arguments)
            self._emit_tool_status(session, call.call_id, status="failed", text=result_text)
            session.native.audit.record(
                session_id=session.session_id,
                call_id=call.call_id,
                tool=invocation.spec.name,
                capability=invocation.spec.capability,
                permission="not_requested",
                outcome="scope_resolution_failed",
                exit_code=None,
                detail=str(exc),
            )
            return result_text, 0.0, ""

        permission_choice, added_scope_roots, permission_already_requested, early = (
            self._approve_native_scope(session, call, invocation, scope_roots)
        )
        if early is not None:
            return early

        try:
            session.native.preflight(invocation)
        except (SandboxError, NativeToolError, OSError) as exc:
            if added_scope_roots:
                session.native.revoke_scope_roots(added_scope_roots)
            result_text = f"Error: {exc}"
            if not permission_already_requested:
                self._emit_tool_call(session, call.call_id, invocation.spec.name, invocation.arguments)
            self._emit_tool_status(session, call.call_id, status="failed", text=result_text)
            session.native.audit.record(
                session_id=session.session_id,
                call_id=call.call_id,
                tool=invocation.spec.name,
                capability=invocation.spec.capability,
                permission=permission_choice or "not_requested",
                outcome="preflight_failed",
                exit_code=None,
                detail=str(exc),
            )
            return result_text, 0.0, ""

        if permission_already_requested:
            allowed = True
        else:
            try:
                allowed = self._request_tool_permission(
                    session, call.call_id, invocation.spec.name, invocation.arguments
                )
            except ClientRequestError as exc:
                interruption = self._tool_interrupt_reason(session)
                if interruption == "cancelled":
                    return "", 0.0, "cancelled"
                if interruption == "steered":
                    result_text = "Interrupted before execution: user steering changed the task."
                    self._emit_tool_status(
                        session, call.call_id, status="failed", text=result_text
                    )
                    session.native.audit.record(
                        session_id=session.session_id,
                        call_id=call.call_id,
                        tool=invocation.spec.name,
                        capability=invocation.spec.capability,
                        permission="interrupted",
                        outcome="steered",
                        exit_code=130,
                        detail="permission wait interrupted by user steering",
                    )
                    return result_text, 0.0, "steered"
                allowed = False
                self.trace(
                    f"native permission request failed session={session.session_id} "
                    f"tool={invocation.spec.name}: {exc}"
                )
        if not allowed:
            if added_scope_roots:
                session.native.revoke_scope_roots(added_scope_roots)
            result_text = "Permission denied by the Kiro Crew host."
            self._emit_tool_status(session, call.call_id, status="refused", text=result_text)
            session.native.audit.record(
                session_id=session.session_id,
                call_id=call.call_id,
                tool=invocation.spec.name,
                capability=invocation.spec.capability,
                permission="denied",
                outcome="refused",
                exit_code=None,
            )
            return result_text, 0.0, ""

        pre_dispatch_message, interrupted = self._pre_dispatch_tool_interrupt(
            session, call.call_id, invocation.spec.name, kind="native"
        )
        if interrupted:
            if added_scope_roots:
                session.native.revoke_scope_roots(added_scope_roots)
            return pre_dispatch_message, 0.0, interrupted

        return self._run_authorized_native_invocation(
            session, call, invocation,
            permission_choice=permission_choice, added_scope_roots=added_scope_roots,
        )


    def _execute_native_edit_batch(
        self, session: Any, call: Any, invocation: NativeInvocation,
    ) -> tuple[str, float, str]:
        """Get a separate Crew verdict for every canonical target before any write."""
        from ..native_tools import NativeToolError

        edits = invocation.arguments["edits"]
        started = time.perf_counter()
        self._emit_tool_call(session, call.call_id, "edit", invocation.arguments)
        status, permission, interruption, touched = "failed", "not_requested", "", ()
        permission_ids: list[str] = []
        try:
            paths = session.native.edit_batch_paths(edits)
            for index, (path, item) in enumerate(zip(paths, edits)):
                interruption = self._tool_interrupt_reason(session)
                if interruption:
                    raise NativeToolError("Edit batch interrupted before writes.")
                turn_id = getattr(session, "active_turn_id", "") or session.session_id
                receipt = hashlib.sha256(f"{turn_id}:{call.call_id}:edit:{index}".encode()).hexdigest()[:24]
                child_id = "byo-edit-" + receipt
                permission_ids.append(child_id)
                args = {**item, "path": str(path)}
                if not self._request_tool_permission(session, child_id, "edit", args):
                    status, permission = "refused", "denied"
                    raise NativeToolError("Crew denied an edit target; no files were changed.")
            permission = "host_approved_each"
            self._emit_tool_status(session, call.call_id, status="in_progress")
            result = session.native.execute_edit_batch(
                edits, approved_paths=paths, interrupt_probe=lambda: self._tool_interrupt_reason(session),
            )
            text, interruption, touched = result.text, result.interruption, result.touched_paths
            if not interruption:
                status = "completed"
        except ClientRequestError:
            interruption = self._tool_interrupt_reason(session)
            permission = "unavailable"
            text = "Crew edit approval did not complete; no files were changed."
        except (NativeToolError, SandboxError, OSError) as exc:
            text = f"Error: {exc}"
        for child_id in permission_ids:
            self._emit_tool_status(session, child_id, status=status)
        self._emit_tool_status(session, call.call_id, status=status, text=text)
        session.native.audit.record(
            session_id=session.session_id, call_id=call.call_id, tool="edit",
            capability=invocation.spec.capability, permission=permission, outcome=status,
            exit_code=0 if status == "completed" else None, touched_paths=touched,
        )
        return text, (time.perf_counter() - started) * 1000.0, interruption

    def _approve_native_scope(
        self, session: Any, call: Any, invocation: NativeInvocation,
        scope_roots: tuple[Any, ...],
    ) -> tuple[str, tuple[Any, ...], bool, tuple[str, float, str] | None]:
        """Request only required directory roots; return a terminal result on refusal.

        Approval is rechecked for cancellation/steering *before* the grant.
        The caller releases the scope after this invocation.
        """
        from ..native_tools import NativeToolError

        permission_choice = ""
        added_scope_roots: tuple[Any, ...] = ()
        permission_already_requested = False
        if scope_roots:
            try:
                permission_choice = self._request_tool_permission_choice(
                    session, call.call_id, invocation.spec.name, invocation.arguments
                )
                permission_already_requested = True
            except ClientRequestError as exc:
                interruption = self._tool_interrupt_reason(session)
                if interruption == "cancelled":
                    return "", (), False, ("", 0.0, "cancelled")
                if interruption == "steered":
                    result_text = "Interrupted before execution: user steering changed the task."
                    self._emit_tool_status(
                        session, call.call_id, status="failed", text=result_text
                    )
                    session.native.audit.record(
                        session_id=session.session_id,
                        call_id=call.call_id,
                        tool=invocation.spec.name,
                        capability=invocation.spec.capability,
                        permission="interrupted",
                        outcome="steered",
                        exit_code=130,
                        detail="directory permission wait interrupted by user steering",
                    )
                    return "", (), False, (result_text, 0.0, "steered")
                self.trace(
                    f"native directory permission request failed session={session.session_id} "
                    f"tool={invocation.spec.name}: {exc}"
                )
                permission_choice = ""

            if not permission_choice:
                result_text = "Permission denied by the Kiro Crew host."
                self._emit_tool_status(session, call.call_id, status="refused", text=result_text)
                session.native.audit.record(
                    session_id=session.session_id,
                    call_id=call.call_id,
                    tool=invocation.spec.name,
                    capability=invocation.spec.capability,
                    permission="scope_denied",
                    outcome="refused",
                    exit_code=None,
                    touched_paths=tuple(str(root) for root in scope_roots),
                )
                return "", (), False, (result_text, 0.0, "")

            pre_dispatch_message, interrupted = self._pre_dispatch_tool_interrupt(
                session, call.call_id, invocation.spec.name, kind="native"
            )
            if interrupted:
                return "", (), False, (pre_dispatch_message, 0.0, interrupted)
            try:
                added_scope_roots = session.native.grant_scope_roots(scope_roots)
            except (SandboxError, NativeToolError, OSError) as exc:
                result_text = f"Error: approved directory scope could not be applied: {exc}"
                self._emit_tool_status(session, call.call_id, status="failed", text=result_text)
                session.native.audit.record(
                    session_id=session.session_id,
                    call_id=call.call_id,
                    tool=invocation.spec.name,
                    capability=invocation.spec.capability,
                    permission=permission_choice,
                    outcome="scope_grant_failed",
                    exit_code=None,
                    detail=str(exc),
                )
                return "", (), False, (result_text, 0.0, "")

        return permission_choice, added_scope_roots, permission_already_requested, None


    def _run_authorized_native_invocation(
        self, session: Any, call: Any, invocation: NativeInvocation,
        *, permission_choice: str, added_scope_roots: tuple[Any, ...],
    ) -> tuple[str, float, str]:
        from ..native_tools import NativeToolError

        """Execute after the last interruption fence and retain audit semantics.

        A one-time scope is revoked in a finally block, including tool errors.
        """
        self._emit_tool_status(session, call.call_id, status="in_progress")
        started = time.perf_counter()
        interruption = ""
        images = ()
        from ..providers.http_sse import observe_paid_requests
        with observe_paid_requests() as paid_effects:
            try:
                try:
                    paid_search = invocation.spec.name == "web_search" and invocation.arguments.get("strategy") == "provider_native"
                    if paid_search and options_for(session).side_read_only:
                        raise NativeToolError("Paid provider search is disabled in Crew read-only sessions")
                    paid_scope = getattr(session, "paid_turn", None)
                    if not CardinalSystem.reserve_specialist_intent(session, invocation.spec.name, invocation.arguments,
                                                                  expected_scope=paid_scope):
                        result_text = "Error: identical or excessive paid specialist request in this turn; request not sent."
                        native_status = "failed"
                        exit_code = None
                        touched_paths = ()
                        detail = "paid_specialist_intent_duplicate_or_budget"
                    else:
                        if paid_search:
                            # Reuse the existing specialist privacy scope, not the shared
                            # connection-health ledger in an incognito/temporary session.
                            from ..models.connection_health import connection_health_for, specialist_health_scope, specialist_request_scope
                            health = connection_health_for(session)
                            token = specialist_request_scope.set(str(getattr(session, "active_turn_id", "") or ""))
                            health_token = specialist_health_scope.set(health)
                            try:
                                native_result = session.native.execute(
                                    invocation, cancel_event=session.cancel_event,
                                    interrupt_probe=lambda: self._tool_interrupt_reason(session) or ("cancelled" if not paid_turn_current(session, paid_scope) else ""),
                                    provider_search_admitted=True,
                                )
                            finally:
                                specialist_health_scope.reset(health_token)
                                specialist_request_scope.reset(token)
                        elif invocation.spec.name in {"shell", "execute_shell_process", "control_shell_process",
                                                    "read", "read_files", "list_directory", "glob", "grep", "code_symbols", "code_query", "web_search"}:
                            native_result = session.native.execute(
                                invocation,
                                cancel_event=session.cancel_event,
                                interrupt_probe=lambda: self._tool_interrupt_reason(session),
                            )
                        elif invocation.spec.name in _SPECIALIST_TOOLS:
                            from ..models.connection_health import connection_health_for, specialist_health_scope, specialist_request_scope
                            token = specialist_request_scope.set(str(getattr(session, "active_turn_id", "") or ""))
                            health_token = specialist_health_scope.set(connection_health_for(session))
                            from ..specialized_transport import specialist_interrupt_scope
                            interrupt_token = specialist_interrupt_scope.set(lambda: bool(self._tool_interrupt_reason(session)) or
                                (not paid_turn_current(session, paid_scope) and
                                 (invocation.spec.name != "video_task" or invocation.arguments.get("action") == "submit")))
                            try:
                                native_result = session.native.execute(
                                    invocation,
                                    interrupt_probe=(lambda: self._tool_interrupt_reason(session) or
                                        ("cancelled" if not paid_turn_current(session, paid_scope) else ""))
                                    if invocation.spec.name in {"extract_structured", "analyze_image", "consult_text"} else None,
                                )
                            finally:
                                specialist_interrupt_scope.reset(interrupt_token)
                                specialist_health_scope.reset(health_token)
                                specialist_request_scope.reset(token)
                        else:
                            native_result = session.native.execute(invocation)
                        result_text = native_result.text
                        images = getattr(native_result, "inline_images", ())
                        exit_code = native_result.exit_code
                        native_status = "completed" if exit_code == 0 else "failed"
                        touched_paths = native_result.touched_paths
                        interruption = native_result.interruption
                        detail = ""
                except (SandboxError, NativeToolError, OSError) as exc:
                    result_text = f"Error: {exc}"
                    native_status = "failed"
                    exit_code = None
                    touched_paths = ()
                    detail = str(exc)
            finally:
                if added_scope_roots:
                    session.native.revoke_scope_roots(added_scope_roots)

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if interruption == "steered":
            native_status = "failed"
        uncertain = paid_effects[0] and native_status != "completed"
        if uncertain:
            result_text += "\nExternal execution or charge may have occurred; verify the result before repeating this request."
            self._runtime_event("tool.effect.uncertain", session, data={
                "kind": "native", "call_id": call.call_id, "tool": invocation.spec.name,
                "effect_class": "external_specialist", "reason": "paid_result_unconfirmed",
            })
        self._emit_tool_status(session, call.call_id, status=native_status, text=result_text)
        session.native.audit.record(
            session_id=session.session_id,
            call_id=call.call_id,
            tool=invocation.spec.name,
            capability=invocation.spec.capability,
            permission="scope_once" if permission_choice else "allowed",
            outcome=interruption or ("cancelled" if session.cancel_event.is_set() else native_status),
            exit_code=exit_code,
            touched_paths=touched_paths,
            detail=detail,
        )
        self._runtime_event(
            "tool.call.completed",
            session,
            data={
                "kind": "native",
                "call_id": call.call_id,
                "tool": invocation.spec.name,
                "status": native_status,
                "exit_code": exit_code,
                "elapsed_ms": elapsed_ms,
                "interruption": interruption,
            },
            content={"arguments": invocation.arguments, "result": result_text},
        )
        if session.cancel_event.is_set():
            return result_text, elapsed_ms, "cancelled"
        if uncertain:
            return result_text, elapsed_ms, "uncertain"
        if interruption == "steered" or session.steer_event.is_set():
            return result_text, elapsed_ms, "steered"
        if native_status == "completed" and images:
            from .mcp_result_media import InlineResult
            result_text = InlineResult(result_text, images)
        return result_text, elapsed_ms, ""

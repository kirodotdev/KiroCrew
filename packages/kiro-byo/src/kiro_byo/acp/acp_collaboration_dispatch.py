"""ACP Agent/Team/Workspace request handlers.

These handlers use AcpServer's established session, work and permission boundaries;
no lifecycle ownership or host approvals move into this dispatcher. The
request-method registry remains in acp_dispatch.py.
"""
from __future__ import annotations

from typing import Any

from ..runtime.agent_runtime import AgentSpec
from ..host.crew_orchestration_boundary import crew_owns_task_graph
from ..host.crew_session_options import options_for
from ..resource_contracts import ConfigError
from ..runtime.workspace_manager import WorkspaceError
from .acp_conformance import conformance_report


class AcpCollaborationDispatchMixin:
    def _trace_collaboration(self, event: str, session: Any, *, data: dict[str, Any]) -> None:
        trace = getattr(self, "_runtime_event", None)
        if callable(trace):
            trace(event, session, data=data)
        elif options_for(session).allows_learning:
            self.runtime_trace.record(event, session_id=session.session_id, data=data)

    def _reject_crew_owned_team_mutation(self, req_id: Any, session: Any) -> bool:
        """Host-owned workers must use Crew's original management controls.

        Read-only local diagnostics and cancellation of *existing* BYO tasks
        remain available; this guard neither calls nor impersonates Crew APIs.
        """
        if not crew_owns_task_graph(session):
            return False
        self.error(req_id, -32011, "Crew owns worker/Board changes; use native Crew controls")
        return True

    def _reject_host_team_management(self, req_id: Any, session: Any) -> bool:
        """Crew sessions do not expose mutable legacy Team/Board management."""
        if options_for(session).crew_managed:
            self.error(req_id, -32011, "Crew owns Team/Board management; use native Crew controls")
            return True
        return self._reject_crew_owned_team_mutation(req_id, session)

    def _handle_agent_list_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        session = self._require_known_session(req_id, session_id)
        if session is None:
            return
        plan_id = str(params.get("planId") or "")
        agents = [task.public_dict() for task in session.agent_registry.list(plan_id=plan_id)]
        self.result(req_id, {"agents": agents})

    def _handle_agent_send_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        task_id = str(params.get("taskId") or "")
        message = str(params.get("message") or "").strip()
        session = self._require_known_session(req_id, session_id)
        if session is None:
            return
        if self._reject_crew_owned_team_mutation(req_id, session):
            return
        if not task_id or not message:
            self.error(req_id, -32602, "taskId and message are required")
            return
        task = session.agent_registry.send_message(task_id, message)
        if task is None:
            self.error(req_id, -32602, "unknown agent task")
            return
        self._trace_collaboration(
            "agent.message.queued", session,
            data={"task_id": task_id, "status": task.status, "message_chars": len(message)},
        )
        self._project_agent_state(task, event="message_queued", session=session)
        self.result(req_id, {"agent": task.public_dict()})

    def _handle_agent_cancel_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        task_id = str(params.get("taskId") or "")
        session = self._require_known_session(req_id, session_id)
        if session is None:
            return
        runtime = getattr(session, "_kiro_agent_runtime", None)
        ok = bool(runtime.cancel(task_id)) if runtime is not None else session.agent_registry.cancel(task_id) is not None
        if not ok:
            self.error(req_id, -32602, "unknown agent task")
            return
        task = session.agent_registry.get(task_id)
        self._trace_collaboration(
            "agent.cancel.requested", session,
            data={"task_id": task_id, "status": task.status if task is not None else "unknown"},
        )
        if task is not None:
            self._project_agent_state(task, event="cancel_requested", session=session)
        self.result(req_id, {"agent": task.public_dict() if task is not None else None})

    def _handle_agent_resume_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        task_id = str(params.get("taskId") or "")
        message = str(params.get("message") or "").strip()
        session = self._require_known_session(req_id, session_id)
        if session is None:
            return
        if crew_owns_task_graph(session):
            self.error(req_id, -32011, "Crew owns worker execution; use native Worker controls")
            return
        if session.active_turn:
            self.error(req_id, -32002, "session is busy; queue a message or wait for the parent turn")
            return
        if session.agent_registry.get(task_id) is None:
            self.error(req_id, -32602, "unknown agent task")
            return
        result = self._resume_agent_task(session, task_id, message=message)
        task = session.agent_registry.get(task_id)
        self.result(
            req_id,
            {
                "agent": task.public_dict() if task is not None else None,
                "result": result.public_dict(),
                # A running result is an accepted continuation, NOT completion.
                "inProgress": result.status == "running",
                "messageQueued": result.status == "running" and bool(message),
            },
        )

    def _handle_team_list_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        session = self._require_known_session(req_id, session_id)
        if session is None:
            return
        registry = session.team_registry
        teams = ([row.public_dict(include_messages=False) for row in registry.list(session_id=session_id)]
                 if registry is not None else [])
        self.result(req_id, {"teams": teams})

    def _handle_team_get_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        team_id = str(params.get("teamId") or "")
        session = self._require_known_session(req_id, session_id)
        if session is None:
            return
        team = session.team_registry.get(team_id) if session.team_registry is not None else None
        if team is None or team.session_id != session_id:
            self.error(req_id, -32602, "unknown agent team")
            return
        payload = team.public_dict()
        payload["agents"] = [
            task.public_dict() for task in session.agent_registry.list(plan_id=team.plan_id)
        ]
        self.result(req_id, {"team": payload})

    def _handle_team_send_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        team_id = str(params.get("teamId") or "")
        sender = str(params.get("senderTaskId") or "")
        recipient = str(params.get("recipientTaskId") or "")
        message = str(params.get("message") or "").strip()
        session = self._require_known_session(req_id, session_id)
        if session is None:
            return
        if self._reject_host_team_management(req_id, session):
            return
        team = session.team_registry.get(team_id) if session.team_registry is not None else None
        target = session.agent_registry.get(recipient)
        if team is None or team.session_id != session_id or target is None or target.plan_id != team.plan_id:
            self.error(req_id, -32602, "invalid team recipient")
            return
        posted = session.team_registry.post_message(
            team_id, sender_task_id=sender, recipient_task_id=recipient, text=message
        )
        if posted is None:
            self.error(req_id, -32602, "invalid team message or member")
            return
        task = session.agent_registry.send_message(recipient, message)
        if task is None:
            # A task can be recycled between membership validation and inbox
            # delivery. Never leave a ghost "sent" message in the local Board.
            session.team_registry.retract_message(team_id, posted.message_id)
            self.error(req_id, -32602, "recipient task no longer exists")
            return
        self._trace_collaboration(
            "agent.team.message", session,
            data={"team_id": team_id, "sender": sender, "recipient": recipient, "message_chars": len(message)},
        )
        self.result(req_id, {"message": posted.public_dict(), "agent": task.public_dict()})

    def _handle_team_recycle_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        team_id = str(params.get("teamId") or "")
        task_id = str(params.get("taskId") or "")
        session = self._require_known_session(req_id, session_id)
        if session is None:
            return
        if self._reject_host_team_management(req_id, session):
            return
        team = session.team_registry.get(team_id) if session.team_registry is not None else None
        task = session.agent_registry.get(task_id)
        if team is None or task is None or task.plan_id != team.plan_id:
            self.error(req_id, -32602, "unknown team member")
            return
        if task.status == "running" or task.task_id == team.leader_task_id:
            self.error(req_id, -32011, "running or leader agents cannot be recycled")
            return
        if session.agent_registry.children(task_id):
            self.error(req_id, -32011, "agent still owns child agents; recycle descendants first")
            return
        workspace_id = task.workspace_id
        if not session.team_registry.remove_member(team_id, task_id):
            self.error(req_id, -32011, "agent cannot be recycled")
            return
        if not session.agent_registry.remove_task(task_id):
            # Preconditions above should make this unreachable, but keep the
            # team/registry boundary fail-closed rather than reporting success.
            session.team_registry.add_member(team_id, task_id)
            self.error(req_id, -32011, "agent registry refused recycle")
            return
        if workspace_id and bool(params.get("removeWorkspace", True)):
            try:
                self.workspace_manager.remove(workspace_id, force=bool(params.get("force", False)))
            except WorkspaceError:
                pass
        self._trace_collaboration(
            "agent.team.recycled", session, data={"team_id": team_id, "task_id": task_id}
        )
        self.result(req_id, {"recycled": True, "taskId": task_id})

    def _handle_team_board_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        team_id = str(params.get("teamId") or "")
        session = self._require_known_session(req_id, session_id)
        if session is None:
            return
        action = str(params.get("action") or "list").strip().lower()
        if action in {"add", "update"} and self._reject_host_team_management(req_id, session):
            return
        team = session.team_registry.get(team_id) if session.team_registry is not None else None
        if team is None or team.session_id != session_id:
            self.error(req_id, -32602, "unknown agent team")
            return
        try:
            if action == "add":
                # Validate the ACP array at the boundary. A string would
                # otherwise be treated as one dependency per character.
                dependencies = params.get("dependsOn", [])
                if not isinstance(dependencies, list):
                    raise ValueError("dependsOn must be a list of board item IDs")
                item = session.team_registry.add_board_item(
                    team_id, title=str(params.get("title") or ""),
                    owner_task_id=str(params.get("ownerTaskId") or ""),
                    depends_on=dependencies,
                )
                if item is None:
                    raise ValueError("invalid board item")
            elif action == "update":
                item = session.team_registry.update_board_item(
                    team_id, str(params.get("itemId") or ""),
                    status=str(params.get("status") or ""),
                    owner_task_id=str(params.get("ownerTaskId")) if "ownerTaskId" in params else None,
                    detail=str(params.get("detail")) if "detail" in params else None,
                )
                if item is None:
                    raise ValueError("unknown board item")
            elif action != "list":
                raise ValueError("action must be list, add, or update")
        except ValueError as exc:
            self.error(req_id, -32602, str(exc))
            return
        self.result(req_id, {"board": [row.public_dict() for row in team.board.values()]})

    def _resolve_dynamic_child_model(self, session: Session, objective: str) -> tuple[Any, Any] | None:
        config = self._config()
        selected_type = self._type_for_selection(config, session.model, fallback=False)
        if selected_type is not None:
            from ..cardinal.mode_router import route_model

            decision = route_model(
                config, pack=config.mode_pack, policy=selected_type, prompt=objective,
                history=list(session.messages), has_image=False, tools_required=True,
                tools_available=session.native is not None, reasoning_effort="",
                use_runtime_evidence=options_for(session).allows_runtime_evidence,
            )
            return (decision.provider, decision.model) if decision is not None else None
        return config.resolve_model(session.model)

    def _spawn_execution_options(
        self, req_id: Any, params: dict[str, Any],
    ) -> tuple[str, str, str, str, str] | None:
        """Validate a child agent's role, trust boundary and backend once."""
        role = str(params.get("role") or "worker").strip().lower()
        if role not in {"worker", "writer", "specialist"}:
            self.error(req_id, -32602, "role must be worker, writer, or specialist")
            return None
        backend = str(params.get("backend") or "model").strip().lower()
        if backend not in {"model", "acp"}:
            self.error(req_id, -32602, "backend must be model or acp")
            return None
        if backend == "acp" and role == "writer":
            self.error(req_id, -32602, "external ACP workers are read-only at this trust boundary")
            return None
        backend_id = str(params.get("agentId") or "").strip() if backend == "acp" else ""
        if backend == "acp" and self.acp_agent_catalog.get(backend_id) is None:
            self.error(req_id, -32602, "unknown or disabled external ACP agent")
            return None
        tool_policy = "isolated_write" if role == "writer" else "read_only"
        workspace_policy = "git_worktree" if role == "writer" else "shared_read"
        return role, backend, tool_policy, workspace_policy, backend_id

    def _resolve_explicit_child_model(
        self, provider_id: str, model_id: str,
    ) -> tuple[Any, Any] | None:
        """Resolve a manually pinned child without running dynamic route policy."""
        config = self._config()
        if not provider_id:
            return config.resolve_model(model_id)
        provider = next((row for row in config.providers if row.id == provider_id), None)
        model = next((row for row in (provider.models if provider is not None else ())
                      if row.model_id == model_id), None)
        return (provider, model) if provider is not None and model is not None else None

    def _reject_dynamic_child_model(
        self, req_id: Any, session: Session, team_id: str, task: Any,
        item: Any, error: str, *, config_error: bool = False,
    ) -> None:
        """One rollback path for failed dynamic model admission.

        The team/task receipt stays visible as failed, while a provisioned
        workspace and board item are retired without changing host permissions.
        """
        session.agent_registry.transition(task.task_id, "failed", error=error)
        if task.workspace_id:
            try:
                self.workspace_manager.remove(task.workspace_id, force=True)
            except WorkspaceError:
                pass
        if item is not None:
            session.team_registry.update_board_item(team_id, item.item_id, status="blocked")
        self.error(req_id, -32602, f"Kiro BYO configuration error: {error}" if config_error else error)

    def _handle_team_spawn_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        team_id = str(params.get("teamId") or "")
        objective = str(params.get("objective") or "").strip()
        session = self._require_known_session(req_id, session_id)
        if session is None:
            return
        if self._reject_host_team_management(req_id, session):
            return
        if session.active_turn:
            self.error(req_id, -32002, "session is busy; dynamic spawn is only admitted between parent turns")
            return
        team = session.team_registry.get(team_id) if session.team_registry is not None else None
        if team is None or team.session_id != session_id:
            self.error(req_id, -32602, "unknown agent team")
            return
        if not objective:
            self.error(req_id, -32602, "objective is required")
            return
        options = self._spawn_execution_options(req_id, params)
        if options is None:
            return
        role, backend, tool_policy, workspace_policy, backend_id = options
        if backend == "acp" and not options_for(session).allows_runtime_evidence:
            self.error(req_id, -32011, "External ACP has no negotiated privacy policy")
            return
        parent_task_id = str(params.get("parentTaskId") or team.leader_task_id)
        spec = AgentSpec(
            role=role, name=str(params.get("name") or f"{role}-dynamic"), objective=objective,
            model_policy="external" if backend == "acp" else "dynamic",
            tier_pool=str(params.get("tierPool") or "any"), tool_policy=tool_policy,
            authority="isolated_writer" if role == "writer" else "assist",
            reasoning_intent=str(params.get("reasoningIntent") or "inherit"), max_turns=8,
            sticky_model=True, required=False, backend=backend, backend_id=backend_id,
            workspace_policy=workspace_policy,
        )
        try:
            task = session.agent_registry.spawn_task(
                plan_id=team.plan_id, session_id=session_id, spec=spec,
                parent_task_id=parent_task_id, max_agents=team.max_agents, max_depth=team.max_depth,
            )
        except ValueError as exc:
            self.error(req_id, -32011, str(exc))
            return
        if not session.team_registry.add_member(team_id, task.task_id):
            session.agent_registry.remove_task(task.task_id)
            self.error(req_id, -32011, "agent team has reached max_agents")
            return
        with session.state_lock:
            session.agent_registry.attach_context(task.task_id, list(session.messages))
        item = session.team_registry.add_board_item(team_id, title=objective, owner_task_id=task.task_id)
        if role == "writer":
            try:
                lease = self.workspace_manager.provision(cwd=session.cwd, task_id=task.task_id)
            except WorkspaceError as exc:
                session.agent_registry.transition(task.task_id, "failed", error=str(exc))
                self.error(req_id, -32012, f"isolated writer workspace failed: {exc}")
                return
            session.agent_registry.set_workspace(
                task.task_id, path=lease.path, kind=lease.kind, state="ready", workspace_id=lease.workspace_id
            )
        if backend == "acp":
            session.agent_registry.pin_model(task.task_id, "acp", backend_id)
        else:
            explicit_model = str(params.get("modelId") or "")
            resolved = None
            if explicit_model:
                resolved = self._resolve_explicit_child_model(
                    str(params.get("providerId") or ""), explicit_model,
                )
            else:
                try:
                    resolved = self._resolve_dynamic_child_model(session, objective)
                except ConfigError as exc:
                    self._reject_dynamic_child_model(
                        req_id, session, team_id, task, item, str(exc), config_error=True,
                    )
                    return
            if resolved is None:
                self._reject_dynamic_child_model(
                    req_id, session, team_id, task, item, "no model is available for dynamic child",
                )
                return
            session.agent_registry.pin_model(task.task_id, resolved[0].id, resolved[1].model_id)
        self._project_agent_state(task, event="spawned", session=session)
        if item is not None:
            session.team_registry.update_board_item(team_id, item.item_id, status="running")
        result = self._resume_agent_task(session, task.task_id)
        if item is not None:
            terminal = "done" if result.status == "completed" else "cancelled" if result.status == "cancelled" else "blocked"
            session.team_registry.update_board_item(team_id, item.item_id, status=terminal)
        self._trace_collaboration(
            "agent.team.spawned", session,
            data={"team_id": team_id, "task_id": task.task_id, "role": role, "backend": backend, "status": result.status},
        )
        self.result(req_id, {"agent": task.public_dict(), "result": result.public_dict(), "team": team.public_dict(include_messages=False)})

    def _handle_workspace_list_request(self, req_id: Any, params: dict[str, Any]) -> None:
        del params
        self.result(req_id, {"workspaces": [row.public_dict() for row in self.workspace_manager.list()]})

    def _handle_workspace_get_request(self, req_id: Any, params: dict[str, Any]) -> None:
        lease = self.workspace_manager.get(str(params.get("workspaceId") or ""))
        if lease is None:
            self.error(req_id, -32602, "unknown workspace")
            return
        try:
            status = self.workspace_manager.status(lease.workspace_id)
        except WorkspaceError as exc:
            status = f"workspace error: {exc}"
        self.result(req_id, {"workspace": {**lease.public_dict(), "statusText": status}})

    def _handle_workspace_diff_request(self, req_id: Any, params: dict[str, Any]) -> None:
        workspace_id = str(params.get("workspaceId") or "")
        try:
            diff = self.workspace_manager.diff(workspace_id, binary=bool(params.get("binary", False)))
        except WorkspaceError as exc:
            self.error(req_id, -32012, str(exc))
            return
        self.result(req_id, {"workspaceId": workspace_id, "diff": diff})

    def _handle_workspace_check_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        session = self._require_known_session(req_id, session_id) if session_id else None
        if session_id and (session is None or self._reject_crew_owned_team_mutation(req_id, session)):
            return
        workspace_id = str(params.get("workspaceId") or "")
        argv = params.get("argv")
        if not isinstance(argv, list):
            self.error(req_id, -32602, "argv must be an array")
            return
        try:
            result = self.workspace_manager.run_check(workspace_id, [str(row) for row in argv], timeout=float(params.get("timeout", 300.0) or 300.0))
        except (WorkspaceError, TypeError, ValueError) as exc:
            self.error(req_id, -32012, str(exc))
            return
        self.result(req_id, {"workspaceId": workspace_id, "check": result})

    def _handle_workspace_compare_request(self, req_id: Any, params: dict[str, Any]) -> None:
        raw = params.get("workspaceIds")
        if not isinstance(raw, list) or not raw:
            self.error(req_id, -32602, "workspaceIds must be a non-empty array")
            return
        rows = self.workspace_manager.compare([str(row) for row in raw][:8])
        self.result(req_id, {"candidates": rows})

    def _handle_workspace_apply_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        session = self._require_known_session(req_id, session_id) if session_id else None
        if session_id and (session is None or self._reject_crew_owned_team_mutation(req_id, session)):
            return
        workspace_id = str(params.get("workspaceId") or "")
        if not workspace_id:
            self.error(req_id, -32602, "workspaceId is required")
            return
        try:
            result = self.workspace_manager.apply_candidate(workspace_id)
        except WorkspaceError as exc:
            self.error(req_id, -32012, str(exc))
            return
        if session is not None:
            self._trace_collaboration(
                "agent.workspace.applied", session,
                data={"workspace_id": workspace_id, "applied": bool(result.get("applied"))},
            )
        self.result(req_id, result)

    def _handle_workspace_remove_request(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        session = self._require_known_session(req_id, session_id) if session_id else None
        if session_id and (session is None or self._reject_crew_owned_team_mutation(req_id, session)):
            return
        try:
            removed = self.workspace_manager.remove(
                str(params.get("workspaceId") or ""), force=bool(params.get("force", False))
            )
        except WorkspaceError as exc:
            self.error(req_id, -32012, str(exc))
            return
        self.result(req_id, {"removed": removed})

    def _handle_acp_agents_list_request(self, req_id: Any, params: dict[str, Any]) -> None:
        del params
        try:
            rows = [row.public_dict() for row in self.acp_agent_catalog.load()]
        except Exception as exc:
            self.error(req_id, -32602, f"ACP agent catalog error: {exc}")
            return
        self.result(req_id, {"agents": rows})

    def _handle_acp_conformance_request(self, req_id: Any, params: dict[str, Any]) -> None:
        del params
        self.result(req_id, conformance_report())

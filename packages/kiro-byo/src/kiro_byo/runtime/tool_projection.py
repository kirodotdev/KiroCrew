"""Model-facing tool catalogue, specialist visibility and bounded discovery. Execution remains in the existing gated dispatchers."""
from __future__ import annotations

import json
from typing import Any

from ..host.crew_context_probe import _routing_user_text
from ..host.crew_turn_context import crew_artifact_tool_names_for_turn, crew_subagent_tool_names_for_turn
from ..host.crew_orchestration_boundary import crew_agent_role, crew_owns_task_graph
from ..host.crew_session_options import options_for
from .mcp_schema_validation import DEFERRED_TOOL_ACTIVE_LIMIT, NATIVE_TOOL_CATALOGUE
from .native_tool_dispatch import _SPECIALIST_TOOLS
from .tool_display import session_display_locale


class ToolProjectionMixin:
    def _prepare_native_tool_intents(self, session: Any, text: str) -> None:
        """Prime explicit requests so likely specialist calls need no search round."""
        from ..cardinal.mode_router import requested_specialist_tools

        native = getattr(session, "native", None)
        session.active_native_specialists = set()
        # Request evidence is computed independently of availability, so a
        # missing executor is distinguishable from Crew visibility filtering.
        # It is not an authorization decision or an invocation request.
        requested = set(requested_specialist_tools(text, tools=[
            {"function": {"name": name}} for name in _SPECIALIST_TOOLS
        ]))
        catalogue = {spec.name: spec for spec in native.specs()
                     if spec.name in _SPECIALIST_TOOLS} if native is not None else {}
        available = set(requested_specialist_tools(text, tools=[
            {"function": {"name": name, "parameters": spec.input_schema}}
            for name, spec in catalogue.items()
        ]))
        candidates = (type(self)._native_visible_to_agent(session, set(catalogue))
                      if native is not None and not session.agent.denies_all_tools else set())
        permitted = available & candidates
        session.specialist_visibility = {
            "requested": sorted(requested),
            "available": sorted(available),
            "permitted": sorted(permitted),
            "native_runtime_present": native is not None,
        } if requested else {}
        if candidates:
            schemas = [{"function": {"name": name, "parameters": catalogue[name].input_schema}}
                       for name in candidates]
            active = session.active_native_specialists
            # The same schema-aware matches were already computed above.
            # Intersect with current Crew visibility, never inherit approval.
            active.update(permitted)
            # Short follow-ups in any language may refer to the previous task.
            # Only inspect the immediately preceding user turn, with a fixed
            # message/text budget. This is visibility, never execution intent
            # or inherited approval. Current config and agent policy win.
            if not active and 0 < len(text.strip()) <= 160:
                prior = []
                with session.state_lock:
                    for row in reversed(session.messages[-16:]):
                        if not isinstance(row, dict):
                            continue
                        prior.append(row)
                        if row.get("role") == "user":
                            break
                if prior and prior[-1].get("role") == "user":
                    for row in prior[:-1]:
                        if row.get("role") != "assistant":
                            continue
                        calls = row.get("tool_calls")
                        if not isinstance(calls, list):
                            continue
                        for call in calls[:32]:
                            function = call.get("function") if isinstance(call, dict) else None
                            name = function.get("name") if isinstance(function, dict) else None
                            if isinstance(name, str) and name in candidates:
                                active.add(name)
                    content = prior[-1].get("content")
                    if isinstance(content, list):
                        content = " ".join(part["text"][-4096:] for part in content[-8:]
                            if isinstance(part, dict) and part.get("type") == "text"
                            and isinstance(part.get("text"), str))
                    if isinstance(content, str):
                        previous, _ = _routing_user_text(content[-4096:])
                        active.update(requested_specialist_tools(previous, tools=schemas))
                        if not active:
                            # A strong multilingual phrase in the last user
                            # request is a hint only; partial word matches are not.
                            for points, spec in self._rank_native_specialists(
                                session, previous[:500]
                            ):
                                if points >= 400:
                                    active.add(spec.name)

    @classmethod
    def _active_tools_for_turn(cls, session: Any) -> list[dict[str, Any]]:
        if session.agent.denies_all_tools:
            return []
        tools: list[dict[str, Any]] = []
        native_discovery = False
        native_names: set[str] = set()
        native_catalogue = {}
        if session.native is not None:
            from ..native_tools import NativeToolRuntime

            native_catalogue = {spec.name: spec for spec in session.native.specs()}
            available = set(native_catalogue)
            visible = cls._native_visible_to_agent(session, available)
            # Nine shared native specialist definitions are a small capability
            # surface, not a large deferred MCP catalogue. Expose qualified
            # definitions regardless of language or intent; execution remains
            # lazy and independently gated. Keep discovery for compatibility.
            if getattr(session, "active_native_specialists", None) is not None:
                native_names = visible & _SPECIALIST_TOOLS
                native_discovery = bool(native_names)
            if isinstance(session.native, NativeToolRuntime):
                tools.extend(session.native.tool_specs(
                    visible, ui_language=session_display_locale(session),
                    allow_provider_search=not options_for(session).side_read_only,
                ))
            else:
                # Preserve alternate native runtime bridges used by Crew/tests.
                tools.extend(session.native.tool_specs(visible))
        if not options_for(session).side_read_only and session.mcp is not None and session.mcp.servers and (session.agent.allows_any_mcp() or
                (hasattr(session.mcp, "has_crew_member_mount") and session.mcp.has_crew_member_mount())):
            visible_loaded = [
                name
                for name in session.loaded_tool_names
                if (binding := session.mcp.bindings.get(name)) is not None
                and (not hasattr(session.mcp, "is_live_binding") or session.mcp.is_live_binding(name))
                and cls._mcp_visible_to_agent(session, binding)
            ]
            # Crew's first-party browser is a stable, session-scoped MCP
            # capability. Expose it directly when the host has advertised it,
            # rather than depending on a model to guess a tool-search query.
            # The allowlist is checked both here and again on actual invocation.
            browser_names = session.mcp.crew_browser_tool_names(
                allowed=lambda binding: cls._mcp_visible_to_agent(session, binding)
            ) if hasattr(session.mcp, "crew_browser_tool_names") else ()
            skill_names = session.mcp.crew_skill_tool_names(
                allowed=lambda binding: cls._mcp_visible_to_agent(session, binding)
            ) if hasattr(session.mcp, "crew_skill_tool_names") else ()
            memory_names = session.mcp.crew_memory_tool_names(
                allowed=lambda binding: cls._mcp_visible_to_agent(session, binding)
            ) if hasattr(session.mcp, "crew_memory_tool_names") else ()
            policy = options_for(session)
            work_names = session.mcp.crew_work_tool_names(
                allowed=lambda binding: cls._mcp_visible_to_agent(session, binding)
            ) if (policy.crew_managed and policy.confirmed and crew_owns_task_graph(session)
                  and hasattr(session.mcp, "crew_work_tool_names")) else ()
            explicit_names = session.mcp.explicitly_selected_tool_names(
                session.agent.tools, allowed=lambda binding: cls._mcp_visible_to_agent(session, binding),
                include_small_servers=(policy.orchestration_role == "worker"
                                       or crew_agent_role(session.agent.agent_id) == "worker"
                                       or session.agent.agent_id == "kirocrew-mate-conductor"),
            ) if (policy.crew_managed and policy.confirmed
                  and hasattr(session.mcp, "explicitly_selected_tool_names")) else ()
            visible_loaded = list(dict.fromkeys([
                *visible_loaded, *browser_names, *skill_names, *memory_names, *work_names, *explicit_names,
                *crew_artifact_tool_names_for_turn(session, cls._mcp_visible_to_agent),
                *crew_subagent_tool_names_for_turn(session, cls._mcp_visible_to_agent),
            ]))
            # Older external tool bridges implement tool_specs(names) without
            # the new verification flag. Only our own manager owns that flag;
            # do not break ACP compatibility tests or alternate bridges.
            if hasattr(session.mcp, "is_live_binding"):
                visible_specs = session.mcp.tool_specs(visible_loaded, verified_only=True)
            else:
                visible_specs = session.mcp.tool_specs(visible_loaded)
            tools.extend([cls._discovery_schema(session.mcp, native_names, native_catalogue), *visible_specs])
        elif native_discovery:
            from .mcp_client import McpManager

            tools.append(cls._discovery_schema(McpManager, native_names, native_catalogue))
        return tools

    @staticmethod
    def _native_specialist_tasks(name: str, spec: Any = None) -> tuple[str, ...]:
        from ..cardinal.specialist_receipt_contracts import TASK_TOOL_PAIRS

        tasks = tuple(task for task, tool in TASK_TOOL_PAIRS if tool == name)
        if spec is not None and name in {"media_specialist", "semantic_search"}:
            key = "task" if name == "media_specialist" else "mode"
            configured = spec.input_schema["properties"][key]["enum"]
            tasks = tuple(task for task in tasks if task in configured)
        return tasks

    @classmethod
    def _discovery_schema(cls, manager: Any, native_names: set[str], native_catalogue: dict | None = None) -> dict[str, Any]:
        schema = manager.deferred_tool_search_schema()
        if native_names:
            function = schema["function"]
            catalogue = native_catalogue or {}
            def label(name):
                tasks = cls._native_specialist_tasks(name, catalogue.get(name))
                return name + " (" + ", ".join(tasks) + ")"
            function["description"] += (
                " Configured, agent-visible BYO specialist tools: "
                + "; ".join(label(name) for name in sorted(native_names))
                + ". These are separate models, not abilities of the current chat model. "
                "Use the user's request and conversation context in any language to select a canonical tool name. "
                "These qualified definitions are already supplied to the lead model; use them directly. The search catalogue remains available for inspection (limit 12). "
                "For requested BYO model capabilities, do not substitute local OS tools or scripts without user agreement. "
                "Availability is configuration only; execution requires host approval. "
                "Do not assume an unlisted capability is executable."
            )
        return schema

    def _deferred_tool_search_result(
        self, session: Any, arguments: dict[str, Any]
    ) -> tuple[str, float, int]:
        if session.agent.denies_all_tools:
            return json.dumps({"loaded": [], "error": "Crew agent declares zero tools"}), 0.0, 0
        server = str(arguments.get("server") or "").strip()
        if server == NATIVE_TOOL_CATALOGUE:
            return self._search_native_specialists(session, arguments)
        from .tool_catalog_search import normalize, prepare_score

        raw_limit = arguments.get("limit", 8)
        limit = min(12, max(1, raw_limit)) if type(raw_limit) is int else 8
        query = str(arguments.get("query") or "")[:500]
        native_ranked = self._rank_native_specialists(session, query)[:limit] if not server else []
        # Exact native function names are an unambiguous request for our own
        # catalogue, and need not wait for the host's MCP startup.
        if not server and any(normalize(spec.name) == normalize(query) for _, spec in native_ranked):
            return self._search_native_specialists(session, arguments)
        if session.mcp is None or (not server and not session.mcp.servers):
            if not server:
                return self._search_native_specialists(session, arguments)
            return json.dumps({"loaded": [], "error": "Crew tool bridge unavailable"}), 0.0, 0
        search_options = {
            "limit": limit, "server": server, "timeout": 20.0,
            "allowed": lambda binding: self._mcp_visible_to_agent(session, binding),
        }
        if hasattr(session.mcp, "is_live_binding"):
            search_options["verified_only"] = True
        matches, waited_ms = session.mcp.search_tools(query, **search_options)
        # One limit across both catalogues; a weak native match must not crowd
        # out a stronger host match. Use the existing Unicode score, not a new
        # ranker or a provider-specific branch.
        combined = [(points, spec.name, "native", spec) for points, spec in native_ranked]
        rank = prepare_score(query)
        combined.extend((rank(binding.tool_name, binding.public_name,
                               binding.description, json.dumps(binding.input_schema, ensure_ascii=False)),
                         binding.public_name, "mcp", binding) for binding in matches)
        selected = sorted(combined, key=lambda row: (-row[0], row[1], row[2]))[:limit]
        native_rows, native_added = self._activate_native_specialists(
            session, [item for _, _, kind, item in selected if kind == "native"])
        matches = [item for _, _, kind, item in selected if kind == "mcp"]
        loaded_names = [binding.public_name for binding in matches]
        with session.state_lock:
            existing = set(session.loaded_tool_names)
            newly_loaded = sum(1 for name in loaded_names if name not in existing)
            for name in loaded_names:
                if name in session.loaded_tool_names:
                    session.loaded_tool_names.remove(name)
                session.loaded_tool_names.append(name)
            if len(session.loaded_tool_names) > DEFERRED_TOOL_ACTIVE_LIMIT:
                del session.loaded_tool_names[:-DEFERRED_TOOL_ACTIVE_LIMIT]
        result_text = json.dumps(
            {
                "loaded": [
                    *native_rows,
                    *[{
                        "name": binding.public_name,
                        "server": binding.server_name,
                        "description": binding.description[:240],
                    }
                    for binding in matches],
                ],
                "loaded_count": len(matches) + len(native_rows),
                "newly_loaded": newly_loaded + native_added,
                "active_real_tools": len(session.loaded_tool_names),
                "instruction": (
                    "The listed function definitions are now available on the next "
                    "model step. Call the best match directly, or search again with "
                    "different keywords if none fits."
                ),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        self._runtime_event(
            "tool.search.completed",
            session,
            data={
                "query_chars": len(str(arguments.get("query") or "")),
                "loaded_count": len(matches) + len(native_rows),
                "newly_loaded": newly_loaded + native_added,
                "wait_ms": waited_ms,
            },
            content={"arguments": arguments, "result": result_text},
        )
        return result_text, waited_ms, newly_loaded + native_added

    def _rank_native_specialists(self, session: Any, query: str, *, list_all: bool = False) -> list[tuple[int, Any]]:
        from ..cardinal.specialist_receipt_contracts import TASK_TOOL_PAIRS
        from .tool_catalog_search import NATIVE_ALIASES, MEDIA_TASK_ALIASES, normalize, specialist_score

        native = getattr(session, "native", None)
        if native is None or getattr(session, "active_native_specialists", None) is None:
            return []
        specs = {item.name: item for item in native.specs() if item.name in _SPECIALIST_TOOLS}
        allowed = self._native_visible_to_agent(session, set(specs))
        if list_all:
            return [(1, specs[name]) for name in sorted(allowed)]
        # A canonical task/tool query (including an exact media alias) must
        # not fall through to a different operation merely sharing words.
        q = normalize(query)
        exact_tasks = {task for task, _ in TASK_TOOL_PAIRS if q == normalize(task)}
        if not exact_tasks:
            exact_tasks = {task for task, aliases in MEDIA_TASK_ALIASES.items()
                           if any(q == normalize(alias) for alias in aliases)}
        exact_tools = {name for name in _SPECIALIST_TOOLS if q == normalize(name)}
        ranked = []
        for name in sorted(allowed):
            tasks = self._native_specialist_tasks(name, specs[name])
            if (exact_tools and name not in exact_tools) or (exact_tasks and not exact_tasks.intersection(tasks)):
                continue
            aliases = (*NATIVE_ALIASES.get(name, ()), *tasks)
            if name == "media_specialist":
                aliases = tuple(alias for task in tasks for alias in (task, *MEDIA_TASK_ALIASES.get(task, ())))
                # Search the actual task vocabulary, not the all-task template.
                points = specialist_score(query, name, " ".join(tasks), aliases=aliases)
            else:
                points = specialist_score(query, name, specs[name].description, aliases=aliases)
            if points > 0:
                ranked.append((points, specs[name]))
        if any(points == 1000 for points, _ in ranked):
            ranked = [(points, spec) for points, spec in ranked if points == 1000]
        return sorted(ranked, key=lambda row: (-row[0], row[1].name))

    @staticmethod
    def _activate_native_specialists(session: Any, specs: list[Any]) -> tuple[list[dict[str, str]], int]:
        active = getattr(session, "active_native_specialists", None)
        if active is None or not specs:
            return [], 0
        matching = {spec.name for spec in specs}
        with session.state_lock:
            added = len(matching - active)
            active.update(matching)
        return [{"name": spec.name, "server": NATIVE_TOOL_CATALOGUE,
                 "description": spec.description[:240]} for spec in specs], added

    def _search_native_specialists(self, session: Any, arguments: dict[str, Any]) -> tuple[str, float, int]:
        query = str(arguments.get("query") or "")[:500]
        list_all = query.strip() == "*" and arguments.get("server") == NATIVE_TOOL_CATALOGUE
        default_limit = 12 if list_all else 8
        limit = arguments.get("limit", default_limit)
        limit = min(12, max(1, limit)) if type(limit) is int else default_limit
        ranked = self._rank_native_specialists(session, query, list_all=list_all)
        rows, added = self._activate_native_specialists(session, [spec for _, spec in ranked[:limit]])
        return json.dumps({
            "loaded": rows, "loaded_count": len(rows), "newly_loaded": added,
            "instruction": ("The listed tool definitions are available on the next model step. "
                            "Discovery is not execution or permission." if rows else
                            "No matching configured, agent-visible specialist. Use a canonical name or query * with server kiro-byo-native; "
                            "do not substitute another provider or local tool without user agreement."),
            **({"available_names": [spec.name for _, spec in self._rank_native_specialists(session, "", list_all=True)]} if not rows else {}),
        }), 0.0, added

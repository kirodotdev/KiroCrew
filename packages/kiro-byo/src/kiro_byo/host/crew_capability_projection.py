"""Crew-owned tool grants and live catalogue projection. Discovery does not grant execution permission."""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from .crew_turn_context import crew_browser_action_requested
from .crew_orchestration_boundary import crew_agent_role, crew_owns_task_graph
from .crew_session_options import options_for


class CrewCapabilityProjectionMixin:
    @staticmethod
    def _browser_action_requested(text: str) -> bool:
        return crew_browser_action_requested(text)

    @classmethod
    def _prepare_crew_browser_for_turn(cls, session: Any, text: str) -> None:
        """Avoid losing Crew browser when a cold MCP catalogue is still loading.

        No Crew settings file, local browser launcher or credential is accessed.
        We only wait for the caller-projected MCP catalogue; an absent or denied
        browser stays absent, and Crew's own browser tool decides fallback.
        """
        mcp = getattr(session, "mcp", None)
        if (mcp is None or not cls._browser_action_requested(text) or not mcp.servers):
            return
        # A cached Crew schema is not proof that this session's broker is ready.
        # Join the authenticated core handshake for explicit browser actions.
        if hasattr(mcp, "wait_for_live_crew_catalog") and "kirocrew-core" in mcp.servers:
            mcp.wait_for_live_crew_catalog("kirocrew-core", timeout=8.0)
        elif not mcp.catalog_ready():
            # Older/alternate bridges only expose the classic catalogue barrier.
            mcp.wait_for_catalog(timeout=8.0)

    @staticmethod
    def _prepare_crew_memory_for_turn(session: Any) -> None:
        """Give the projected core broker a bounded chance to finish its live handshake."""
        mcp = getattr(session, "mcp", None)
        if (options_for(session).allows_memory and mcp is not None
                and "kirocrew-core" in mcp.servers
                and hasattr(mcp, "wait_for_live_crew_catalog")):
            mcp.wait_for_live_crew_catalog("kirocrew-core", timeout=8.0)

    @staticmethod
    def _native_visible_to_agent(session: Any, available: set[str]) -> set[str]:
        # Crew only claims full Saved Agent loading for backends that explicitly
        # support it. Until such a projection arrives, a member control mount
        # is NOT authority to grant this harness's native shell/write/read.
        mcp = getattr(session, "mcp", None)
        if (mcp is not None and hasattr(mcp, "has_crew_member_mount")
                and mcp.has_crew_member_mount() and not session.agent.active):
            return set()
        policy = options_for(session)
        if policy.side_read_only:
            available = available & {
                "read", "read_files", "list_directory", "glob", "grep",
                "code_symbols", "code_query", "web_search", "web_fetch",
            }
        # Retired tool IDs must not reappear from stale catalogues.
        available = available - {"rsi_semantic_query"}
        return session.agent.allowed_native_names(available)

    @staticmethod
    def _mcp_visible_to_agent(session: Any, binding: Any) -> bool:
        """Combine saved-spec limits with Crew's separate member-session mount.

        The exception applies ONLY to the two Crew member control servers
        session-scoped by Crew. Host permissions, live-binding verification,
        explicit excludedTools and the Crew server's own identity verification
        are still mandatory; an ordinary third-party MCP gains nothing.
        """
        policy = options_for(session)
        if policy.side_read_only or session.agent.denies_all_tools:
            return False
        if binding.server_name == "kirocrew-core":
            # RC6's pinned_memory schema includes writes: expose only in an
            # attested persistent session, not in read-only/private sessions.
            if binding.tool_name == "pinned_memory" and not (
                policy.crew_managed and policy.confirmed and policy.allows_learning
            ):
                return False
            if binding.tool_name.startswith("memory_") and not (
                policy.allows_memory and (policy.allows_learning or binding.tool_name == "memory_recall")
            ):
                return False
            if binding.tool_name.startswith("learn_"):
                if not policy.allows_memory or (
                    not policy.allows_learning and binding.tool_name != "learn_list"
                ):
                    return False
            if not policy.allows_memory and binding.tool_name in {
                "list_sessions", "search_sessions", "get_session", "chat_history",
                "search_chat_history", "get_chat_session",
            }:
                return False
        names = dict(server_name=binding.server_name, tool_name=binding.tool_name,
                     public_name=binding.public_name)
        if session.agent.excludes_mcp(**names):
            return False
        mcp = session.mcp
        # With no confirmed full Saved Agent projection, restrict this member
        # thread to its own host-mounted control/panel tools only. Do not expose
        # a foreign MCP merely because the default Agent is 'unrestricted'.
        if (mcp is not None and hasattr(mcp, "has_crew_member_mount")
                and mcp.has_crew_member_mount() and not session.agent.active):
            return bool(hasattr(mcp, "is_crew_member_mount")
                        and mcp.is_crew_member_mount(binding.server_name))
        if session.agent.allows_mcp(**names):
            return True
        return bool(mcp is not None and hasattr(mcp, "is_crew_member_mount")
                    and mcp.is_crew_member_mount(binding.server_name))

    def _sync_host_capabilities(self, session: Any) -> None:
        """Reconcile current Crew-supplied session tools before a model turn.

        ACP v1 supplies MCP grants on session/new/load/resume, not through a
        standard live settings subscription. A bounded periodic tools/list on
        an *already authenticated* Crew broker detects schema changes without
        reading dashboard preferences or inventing new permissions.
        """
        mcp = getattr(session, "mcp", None)
        if mcp is None or not hasattr(mcp, "host_capability_snapshot"):
            return
        # Member control servers are session-specific; the first model turn
        # must not accidentally see only a stale/empty cached catalogue.
        if hasattr(mcp, "is_crew_member_mount") and hasattr(mcp, "wait_for_live_crew_catalog") and not options_for(session).side_read_only:
            policy = options_for(session)
            # Conductor/Worker mounts are not necessarily member DM mounts.
            # Share one bounded wait across the two native orchestration
            # servers, without waiting on unrelated third-party MCP startup.
            graph = policy.crew_managed and policy.confirmed and crew_owns_task_graph(session)
            servers = getattr(mcp, "servers", {})
            deadline = time.monotonic() + 8.0
            required = []
            for server_name in ("kirocrew-work", "kirocrew-dashboard", "kirocrew-panel"):
                native_graph_mount = graph and server_name in {"kirocrew-work", "kirocrew-dashboard"} and server_name in servers
                if native_graph_mount or mcp.is_crew_member_mount(server_name):
                    required.append(server_name)
            # Exact single-tool selectors in any confirmed Crew session need
            # the same cold handshake opportunity as Worker/Bot tool sets.
            # Only already-mounted servers participate; the normal visibility
            # and approval checks still decide which tools can execute.
            worker = policy.orchestration_role == "worker" or crew_agent_role(session.agent.agent_id) == "worker"
            bot_chat = session.agent.agent_id == "kirocrew-mate-conductor"
            if policy.crew_managed and policy.confirmed and not session.agent.denies_all_tools:
                if hasattr(mcp, "explicitly_selected_server_names"):
                    required.extend(mcp.explicitly_selected_server_names(
                        session.agent.tools, include_whole_servers=worker or bot_chat))
                elif worker or bot_chat:
                    # Compatibility with alternate bridges implementing the
                    # older live-catalogue interface.
                    selectors = {token.strip() for token in session.agent.tools
                                 if isinstance(token, str) and not any(ch in token for ch in "*?[")}
                    required.extend(name for name in sorted(servers)
                                    if (worker or ":" in name) and any(
                                        token == f"@{name}" or token.startswith(f"@{name}/")
                                        for token in selectors))
            for server_name in dict.fromkeys(required):
                mcp.wait_for_live_crew_catalog(server_name, timeout=max(0.0, deadline - time.monotonic()))
        if hasattr(mcp, "refresh_host_capabilities"):
            mcp.refresh_host_capabilities()
        allowed = lambda binding: self._mcp_visible_to_agent(session, binding)
        snapshot = mcp.host_capability_snapshot(allowed=allowed)
        available = set(snapshot["available_tools"])
        with session.state_lock:
            session.loaded_tool_names[:] = [
                name for name in session.loaded_tool_names if name in available
            ]
            fingerprint = hashlib.sha256(
                json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()[:16]
            if fingerprint == getattr(session, "host_capability_fingerprint", ""):
                return
            session.host_capability_fingerprint = fingerprint
        # Only safe names/statuses are traced. This is not a second settings DB
        # and never caches permissions or client-projected broker tokens.
        self._runtime_event(
            "crew.capabilities.changed", session,
            data={
                "fingerprint": fingerprint,
                "servers": snapshot["servers"],
                "verified_crew_servers": snapshot["verified_crew_servers"],
                "pending_crew_servers": snapshot["pending_crew_servers"],
                "failed_servers": snapshot["failed_servers"],
                "tool_count": len(available),
                "tool_names": sorted(available)[:200],  # names only; never tokens or schemas
                "tool_names_truncated": len(available) > 200,
                "crew_browser": snapshot["crew_browser"],
            },
        )

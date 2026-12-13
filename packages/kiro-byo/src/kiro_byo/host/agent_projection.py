"""Saved-agent projection for tool visibility and compatibility metadata.

Crew owns authorization, including auto-approval. Every executable tool request
that survives local hard checks returns through the host permission gate.
Legacy allowedTools matching helpers describe the projection, not a grant to execute.
"""
from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any

_NATIVE_TAGS: dict[str, frozenset[str]] = {
    "read": frozenset({"read", "read_files", "list_directory", "glob", "grep", "code_symbols", "code_query", "transcribe_audio", "analyze_image"}),
    "write": frozenset({"write", "edit", "delete_file", "generate_image", "synthesize_speech", "video_task", "media_specialist"}),
    "shell": frozenset({"shell", "execute_shell_process", "control_shell_process"}),
    "web": frozenset({"web_fetch", "web_search", "semantic_search"}),
}
# Remote text specialists need an explicit selector (or an all-tools spec),
# not an implicit grant from the ordinary read tag.
_ALL_NATIVE = frozenset({"consult_text", "extract_structured"}).union(*_NATIVE_TAGS.values())

# Old and canonical Kiro spellings accepted when a projected Crew spec predates
# V3 tags.  This is visibility only; NativeToolRuntime still canonicalizes at
# invocation time and Crew still owns approval.
_NATIVE_ALIASES: dict[str, str] = {
    "fs_read": "read",
    "read_file": "read",
    "read_files": "read_files",
    "list_directory": "list_directory",
    "file_search": "glob",
    "grep_search": "grep",
    "fs_write": "write",
    "str_replace": "edit",
    "delete_file": "delete_file",
    "deleteFile": "delete_file",
    "web_fetch": "web_fetch",
    "webFetch": "web_fetch",
    "web_search": "web_search",
    "webSearch": "web_search",
    "semanticSearch": "semantic_search",
    "generateImage": "generate_image",
    "transcribeAudio": "transcribe_audio",
    "analyzeImage": "analyze_image",
    "extractStructured": "extract_structured",
    "synthesizeSpeech": "synthesize_speech",
    "videoTask": "video_task",
    "execute_bash": "shell",
    "execute_cmd": "shell",
    "execute_bash_process": "execute_shell_process",
    "control_bash_process": "control_shell_process",
}


@dataclass(frozen=True)
class AgentProjection:
    agent_id: str = ""
    prompt: str = ""
    tools: tuple[str, ...] = ()
    tools_declared: bool = False
    excluded_tools: tuple[str, ...] = ()
    allowed_tools: tuple[str, ...] = ()
    native_tools_disabled: bool = False
    denied_mcp_tools: tuple[tuple[str, str], ...] = ()

    @property
    def active(self) -> bool:
        return bool(self.agent_id)

    @property
    def explicit_zero_tools(self) -> bool:
        """An explicit empty host projection must outrank member mount defaults."""
        return self.active and self.tools_declared and not self.tools

    @property
    def denies_all_tools(self) -> bool:
        """An active Saved Agent without a tool list is also restrictive.

        Keep explicit_zero_tools for wire provenance, but do not let member
        mounts, discovery or MCP startup widen an omitted/legacy projection.
        """
        return self.active and not self.tools

    @property
    def denies_native_tools(self) -> bool:
        """The native-only veto is independent of the MCP surface."""
        return (self.native_tools_disabled or self.denies_all_tools
                or any(token.strip() in {"*", "@builtin"} for token in self.excluded_tools))

    @property
    def unrestricted(self) -> bool:
        # A projected Saved Agent is an explicit capability boundary. KiroCrew
        # 0.10's KAS wire contract treats an omitted ``tools`` as NO tools, not
        # an invitation to the harness's default tool surface. Only sessions
        # without an active Saved Agent get the default host-governed surface.
        # Persisted pre-fix records with tools_declared=False also fail closed.
        return not self.active

    def allowed_native_names(self, available: set[str]) -> set[str]:
        if self.denies_native_tools:
            return set()
        allowed: set[str]
        if self.unrestricted:
            allowed = set(available)
        else:
            allowed = set()
            for token in self.tools:
                token = str(token).strip()
                if token in {"*", "@builtin"}:
                    allowed.update(available)
                elif token in _NATIVE_TAGS:
                    allowed.update(_NATIVE_TAGS[token])
                else:
                    canonical = _NATIVE_ALIASES.get(token, token)
                    if canonical in _ALL_NATIVE:
                        allowed.add(canonical)
                    elif any(ch in canonical for ch in "*?["):
                        # Visibility globs are bounded by the local native-tool
                        # catalogue; no unknown tool can be granted by a glob.
                        allowed.update(name for name in available
                                       if name in _ALL_NATIVE and fnmatchcase(name, canonical))
        for token in self.excluded_tools:
            token = str(token).strip()
            if token in {"*", "@builtin"}:
                allowed.clear()
                continue
            if token in _NATIVE_TAGS:
                allowed.difference_update(_NATIVE_TAGS[token])
                continue
            canonical = _NATIVE_ALIASES.get(token, token)
            # Kiro excludedTools may use shell-style tool-id patterns. A pattern
            # must filter the expanded canonical surface as well; otherwise a
            # saved Agent declaring excludedTools=["web_*"] can still run web tools.
            allowed = {
                name for name in allowed
                if not fnmatchcase(name, canonical)
                and not any(fnmatchcase(alias, token)
                            for alias, target in _NATIVE_ALIASES.items() if target == name)
            }
        return allowed.intersection(available)

    @staticmethod
    def _matches_any(patterns: tuple[str, ...], candidates: set[str]) -> bool:
        # Kiro allowedTools uses case-sensitive shell-style wildcards: ``*`` and
        # ``?``.  Match only trusted canonical/config spellings; model-authored
        # titles or arguments never participate in authorization.
        return any(fnmatchcase(candidate, pattern) for pattern in patterns for candidate in candidates)

    def auto_approves_native(self, name: str) -> bool:
        canonical = _NATIVE_ALIASES.get(str(name).strip(), str(name).strip())
        candidates = {canonical}
        # Accept old Kiro spellings as compatibility aliases, but do not expand
        # visibility tags (for example ``shell`` must not silently grant the new
        # long-running process tools).
        candidates.update(alias for alias, target in _NATIVE_ALIASES.items() if target == canonical)
        return self._matches_any(self.allowed_tools, candidates)

    def auto_approves_mcp(self, *, server_name: str, tool_name: str, public_name: str) -> bool:
        candidates = {
            f"@{server_name}",
            f"@{server_name}/{tool_name}",
            public_name,  # legacy foreign-harness spelling; exact/glob only.
        }
        return self._matches_any(self.allowed_tools, candidates)

    @staticmethod
    def _selector_matches(pattern: str, *, server_name: str, tool_name: str, public_name: str) -> bool:
        if pattern in {"*", "@mcp"}:
            return True
        # A bare @server applies to all tools of that server. Server/tool
        # wildcards match only qualified selectors, never another server's bare
        # tool name. This prevents exclusions such as @core/* from being ignored.
        if pattern == f"@{server_name}":
            return True
        return any(fnmatchcase(value, pattern) for value in (
            f"@{server_name}/{tool_name}", public_name,
            *(() if pattern.startswith(("@", "mcp__")) or pattern in _NATIVE_TAGS
               or _NATIVE_ALIASES.get(pattern, pattern) in _ALL_NATIVE else (tool_name,)),
        ))

    def excludes_mcp(self, *, server_name: str, tool_name: str, public_name: str) -> bool:
        """Explicit Agent exclusions remain authoritative over host mounts."""
        return ((server_name, tool_name) in self.denied_mcp_tools
                or any(self._selector_matches(str(token).strip(),
                    server_name=server_name, tool_name=tool_name, public_name=public_name)
                    for token in self.excluded_tools))

    def allows_any_mcp(self) -> bool:
        if self.unrestricted:
            return True
        # This is only an inexpensive search-surface prefilter. Exact allow and
        # deny checks MUST still be performed for each discovered tool.
        return any(
            str(token).strip() in {"*", "@mcp"}
            or str(token).strip().startswith(("@", "mcp__"))
            for token in self.tools
        ) or any(str(token).strip() and not str(token).strip() in _NATIVE_TAGS
                 and _NATIVE_ALIASES.get(str(token).strip(), str(token).strip()) not in _ALL_NATIVE
                 for token in self.tools)

    def allows_mcp(self, *, server_name: str, tool_name: str, public_name: str) -> bool:
        if self.unrestricted:
            visible = True
        else:
            visible = any(self._selector_matches(str(token).strip(),
                server_name=server_name, tool_name=tool_name, public_name=public_name)
                for token in self.tools)
        if not visible:
            return False
        return not self.excludes_mcp(server_name=server_name,
            tool_name=tool_name, public_name=public_name)


def parse_denied_mcp_tools(value: Any) -> tuple[tuple[str, str], ...]:
    """Crew's exact disabled (server, tool) pairs; malformed restrictions fail closed."""
    if not isinstance(value, list) or any(
        not isinstance(pair, list) or len(pair) != 2
        or any(not isinstance(part, str) or not part.strip() for part in pair)
        for pair in value
    ):
        raise ValueError("Crew saved Agent has malformed byoDeniedMcpTools")
    return tuple(sorted({(pair[0], pair[1]) for pair in value}))


def from_session_params(params: dict[str, Any]) -> AgentProjection:
    meta = params.get("_meta")
    if not isinstance(meta, dict):
        return AgentProjection()
    kiro = meta.get("kiro")
    if not isinstance(kiro, dict):
        return AgentProjection()
    agents = kiro.get("customAgents")
    if agents is None:
        return AgentProjection()
    if not isinstance(agents, list):
        raise ValueError("Crew customAgents projection must be a list")
    if any(not isinstance(raw, dict) or not isinstance(raw.get("id"), str)
           or not raw["id"].strip() for raw in agents):
        raise ValueError("Crew customAgents contains an invalid Agent definition")
    ids = [raw["id"].strip() for raw in agents]
    if len(set(ids)) != len(ids):
        raise ValueError("Crew customAgents contains duplicate Agent identities")
    mode_id = kiro.get("modeId")
    if mode_id is not None and not isinstance(mode_id, str):
        raise ValueError("Crew modeId must be a string")
    preferred = (mode_id or "").strip()
    valid_agents = agents
    if preferred:
        matches = [raw for raw in valid_agents
                   if str(raw.get("id") or "").strip() == preferred]
        if not matches and (valid_agents or preferred != "default"):
            raise ValueError(f"Crew requested saved Agent {preferred!r} but did not project its definition")
        ordered = matches
    elif len(valid_agents) <= 1:
        ordered = valid_agents
    else:
        # Without modeId the list is a catalogue, not authority to pick an
        # arbitrary Agent with potentially stronger prompts / tool permissions.
        raise ValueError("Crew projected multiple saved Agents without an active modeId")
    for raw in ordered:
        agent_id = str(raw.get("id") or "").strip()
        prompt = raw.get("prompt")
        # An authored Agent may intentionally have an empty prompt while still
        # carrying restrictive tools/excludedTools. Do not discard its identity
        # and accidentally widen the session back to default tool access.
        if prompt is None:
            prompt = ""
        if not isinstance(prompt, str):
            raise ValueError(f"Crew saved Agent {agent_id!r} has malformed prompt")
        tools_raw = raw.get("tools")
        excluded_raw = raw.get("excludedTools")
        allowed_raw = raw.get("allowedTools")
        for key, value in (("tools", tools_raw), ("excludedTools", excluded_raw),
                           ("allowedTools", allowed_raw)):
            if value is not None and (not isinstance(value, list)
                                      or any(not isinstance(item, str) or not item.strip() for item in value)):
                raise ValueError(f"Crew saved Agent {agent_id!r} has malformed {key}")
        tools = tuple(str(x).strip() for x in tools_raw if isinstance(x, str) and x.strip()) if isinstance(tools_raw, list) else ()
        excluded = tuple(str(x).strip() for x in excluded_raw if isinstance(x, str) and x.strip()) if isinstance(excluded_raw, list) else ()
        allowed_tools = tuple(str(x).strip() for x in allowed_raw if isinstance(x, str) and x.strip()) if isinstance(allowed_raw, list) else ()
        return AgentProjection(
            agent_id=agent_id,
            prompt=prompt,
            tools=tools,
            # Keep wire provenance for diagnostics, but missing ``tools`` is
            # restrictive even when a historical record used the old default.
            tools_declared=isinstance(tools_raw, list),
            excluded_tools=excluded,
            allowed_tools=allowed_tools,
            denied_mcp_tools=parse_denied_mcp_tools(raw.get("byoDeniedMcpTools", [])),
        )
    return AgentProjection()

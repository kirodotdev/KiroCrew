"""The skills KAS must not offer the model because only the user may start them.

KAS loads its default trees by itself and does not read ``disable-model-invocation``
(:func:`kiro_crew.frontmatter.user_only`), so without a rule it lists such a skill for
the model to start. The user's ``$name`` still loads it: Crew puts that body in the turn, or
the model reads it with ``skill_search``.
A skill Crew cannot load gets no rule, because nothing else could load it.
"""

from __future__ import annotations

import fnmatch
import json
import os
from collections.abc import Iterable, Iterator
from functools import cached_property
from pathlib import Path
from typing import Any

from kiro_crew.acp import skill_glob


def is_user_only(text: str) -> bool:
    """:func:`kiro_crew.frontmatter.user_only` of a skill file's *text*, read as Crew's catalog
    reads it: with or without a BOM, and with any line ending."""
    from kiro_crew.frontmatter import SKILL_LOADER, parse_frontmatter, user_only
    from kiro_crew.skills_body_reads import _normalize_skill_text

    return user_only(parse_frontmatter(_normalize_skill_text(text), SKILL_LOADER))


#: What a ``tools`` or ``excludedTools`` entry can match ``skill_search`` by on KAS: the
#: engine's id for the tool (``mcp_<server>_<tool>``, each dash an underscore) and the tags it carries.
_SEARCH_ON_KAS = (
    "mcp_kirocrew_core_skill_search",
    "@mcp",
    "@kirocrew-core",
    "@kirocrew-core/skill_search",
)


def _names_search(entry: Any) -> bool:
    """Whether a KAS tool-list *entry* matches ``skill_search``. The engine reads both lists
    this way: only ``*`` and ``?`` are special, and case counts."""
    pattern = entry.replace("[", "[[]") if isinstance(entry, str) else ""
    return any(fnmatch.fnmatchcase(name, pattern) for name in _SEARCH_ON_KAS)


def _has_skill_search(agent: str, spec: dict[str, Any]) -> bool:
    """Whether a KAS session of *agent*'s *spec* has Crew's ``skill_search``, which reads a skill
    by its key on every surface.

    A dashboard chat also puts a ``$name`` skill's body in the turn. A terminal chat, a
    channel, a scheduled job and a worker do not, so there the tool is the only way in.
    Switch-offs outside the spec count, read as the KAS projection reads them. Blocking.
    """
    from kiro_crew.acp.batch_guard import _rule_matches
    from kiro_crew.acp.default_crew_servers import _registry_mode, opted_out
    from kiro_crew.acp.kas_engine_loader import kas_exclusions
    from kiro_crew.acp.kas_tool_limits import kas_globs
    from kiro_crew.acp.session_mcp import session_mcp_disabled_tools
    from kiro_crew.agent_discovery import skill_search_refusal
    from kiro_crew.mcp_cleanup import mcp_server_muted_in_any_store

    servers, tools = spec.get("mcpServers"), spec.get("tools")
    if not isinstance(servers, dict) or "kirocrew-core" not in servers or _registry_mode():
        return False
    if skill_search_refusal(spec) is not None or opted_out(spec, "kirocrew-core"):
        return False
    if any(map(_names_search, kas_exclusions(spec))):
        return False
    if mcp_server_muted_in_any_store("kirocrew-core", servers["kirocrew-core"]):
        return False
    if any(
        server == "kirocrew-core" and fnmatch.fnmatchcase("skill_search", glob)
        for server, tool in session_mcp_disabled_tools(agent, spec=spec)
        for glob in kas_globs(tool) or [tool]
    ):
        return False
    permissions = spec.get("permissions")
    rules = permissions.get("rules") if isinstance(permissions, dict) else None
    for rule in rules if isinstance(rules, list) else ():
        if not isinstance(rule, dict) or rule.get("effect") != "deny":
            continue
        if rule.get("capability") in ("mcp", "all") and _rule_matches(
            rule, "kirocrew-core/skill_search", restrictive=True
        ):
            return False
    return tools == "*" or isinstance(tools, list) and any(map(_names_search, tools))


class SkillReach:
    """Who can load a skill file of one KAS session: Crew for the user, or KAS under the
    file's own name. Each folder is walked once, when it is first asked about. Blocking.

    *scope* is the session's mapped skills, ``None`` for the whole catalog, *project* the
    folder Crew reads them in, and *agent*'s *spec* what the turn adds to them.
    *workspaces* are the folders whose ``.kiro/skills`` KAS may have been matched in, and
    *resources* the paths of the spec's ``skill://`` entries. *crew_delivers* is
    ``False`` where Crew loads no skill for the agent, so KAS keeps each one.
    """

    def __init__(
        self,
        *,
        scope: list[str] | None,
        project: str | Path | None = None,
        agent: str = "",
        spec: dict[str, Any] | None = None,
        workspaces: Iterable[str | Path | None] = (),
        resources: Iterable[str] = (),
        crew_delivers: bool = True,
    ) -> None:
        self._scope = scope
        self._project = str(project) if project else None
        self._agent, self._spec = agent, spec or {}
        self._workspaces = list(dict.fromkeys(str(w) for w in workspaces if w))
        self._resource_globs = list(resources)
        self._crew_delivers = crew_delivers
        #: Whether Crew took any skill from KAS here, so a sub-agent's rules would differ.
        self.took_any = False

    @cached_property
    def _served(self) -> set[str]:
        """The user-only files Crew delivers in this scope, shared by one session start."""
        from kiro_crew.build_reuse import reuse
        from kiro_crew.skill_runtime.served import readable_user_only_files

        if not self._crew_delivers:
            return set()
        if self._agent and not _has_skill_search(self._agent, self._spec):
            return set()
        scope = None if self._scope is None else tuple(self._scope)
        spec = json.dumps(self._spec, sort_keys=True, default=str)
        return reuse(
            ("skills-served", scope, self._project, self._agent, spec),
            lambda: readable_user_only_files(
                self._project, self._scope, agent=self._agent, spec=self._spec
            ),
            weight=lambda files: sum(
                map(len, (*files, *(scope or ()), self._project or "", self._agent, spec))
            ),
        )

    @cached_property
    def _native_globs(self) -> list[str]:
        """The default trees KAS loads by itself."""
        from kiro_crew.acp.kas_skill_scope import _default_tree_globs

        return [g for w in (*self._workspaces, None) for g in _default_tree_globs(w)]

    def crew_loads(self, match: str) -> bool:
        """Whether Crew itself can load the user-only file at *match*, a path KAS matched.

        Never one of Kiro cloud's replica. Crew's catalog refuses files KAS reads: one
        linked from outside the folders it admits, and, for a whole-catalog agent, any in
        ``~/.kiro/skills`` that no extra skill path covers.
        """
        from kiro_crew.kiro_cloud_skills import replica_dir

        target = os.path.realpath(match)
        if Path(target).is_relative_to(os.path.realpath(replica_dir())):
            return False
        served = target in self._served
        self.took_any |= served
        return served

    def kas_loads(self, match: str) -> bool:
        """Whether KAS loads the file at *match* under its own name. True when the file
        cannot be read here: KAS reads it by itself."""
        from kiro_crew.acp import kas_skill_scope as scope

        path = Path(match)
        facts = scope._skill_facts(path)
        if facts is None:
            return True
        # Told by the patterns, not by a scan: one stops at a bound and skips hidden folders.
        if _matches_any(match, self._native_globs) and not _matches_any(
            match, self._resource_globs
        ):
            return facts.loads_native
        return facts.loads_resource


def session_reach(
    agent: str,
    spec: dict[str, Any],
    *,
    agents_dir: Path,
    work_dir: str | Path | None,
    session_dir: str | Path | None,
    session_key: str,
    kas_subagent: bool = False,
) -> SkillReach:
    """The one :class:`SkillReach` a session's skill copies and rules share.

    ``skill_search`` reads a project's skills only for a chat, whose tab names the project
    (``requesting_slot_project``), and only a chat's turn gets a ``$name`` body. A sub-agent's
    or a scheduled job's session (*session_key*) has neither, so there Crew is asked without
    a project, and a skill that only the project holds stays with KAS.

    A *kas_subagent* runs inside its parent's session, so Crew answers its
    ``skill_search`` in the parent's scope, and one KAS mounts by default has no Crew
    server at all. Crew delivers neither of them its own skills.
    """
    from kiro_crew.acp.kas_skill_scope import _resource_globs, _spec_globs
    from kiro_crew.agent_sdk.kas_project_hooks import CRON_SESSION_KEY_PREFIX
    from kiro_crew.subagent_persistence_layout import SUBAGENT_CONVERSATION_PREFIX

    # Not "no dashboard key": a chat linked to a channel runs under the channel's key.
    no_chat = session_key.startswith((SUBAGENT_CONVERSATION_PREFIX, CRON_SESSION_KEY_PREFIX))
    path, project = agents_dir / f"{agent}.json", session_dir or work_dir
    # The turn's scope (``session_skill_globs``), which gives a KAS session no inherited tree.
    scope = _spec_globs(agent, spec, path, project)
    if scope and not _resource_globs(spec, path, project):
        scope = []
    return SkillReach(
        scope=scope,
        agent=agent,
        spec=spec,
        project=None if no_chat else project,
        workspaces=(project, work_dir),
        resources=_resource_globs(spec, path, work_dir),
        crew_delivers=not kas_subagent,
    )


def as_subagent_parent(
    entry: dict[str, Any],
    own: tuple[dict[str, Any], ...],
    subagent: tuple[tuple[dict[str, Any], ...], tuple[str, ...]],
) -> dict[str, Any]:
    """The session agent's *entry* in a session that registers sub-agents beside it.

    KAS judges a sub-agent's call by both entries and a deny on either one refuses it, so
    a skill denied to the session agent is lost to its sub-agents, whatever their own
    entries say. They have no ``skill_search`` of their own to read it with. So the skill
    rules Crew gave the session agent (*own*) give way to a sub-agent's, and the copies a
    sub-agent gets join (*subagent*, both of one ``_skill_scope`` with ``kas_subagent``).
    A rule the entry's author wrote stays, one equal to Crew's included: Crew's come last.
    """
    rules, copies = subagent
    if rules == own and not copies:
        return entry
    permissions = entry.get("permissions")
    block = dict(permissions) if isinstance(permissions, dict) else {}
    held = block.get("rules")
    kept = list(held) if isinstance(held, list) else []
    for rule in own:
        for index in range(len(kept) - 1, -1, -1):
            if kept[index] == rule:
                del kept[index]
                break
    declared = entry.get("resources")
    resources = list(declared) if isinstance(declared, list) else []
    added = [copy for copy in copies if copy not in resources]
    # circular import: kas_agents reaches this module through the skill scope.
    from kiro_crew.acp.kas_agents import _audit_skill_scope

    # The projection recorded *own*; the trail has to show what KAS is really given.
    _audit_skill_scope(rules, str(entry.get("id") or ""), replaces=True)
    out = {**entry, "permissions": {**block, "rules": [*kept, *rules]}}
    return {**out, "resources": [*resources, *added]} if added else out


def _matches_any(path: str, globs: Iterable[str]) -> bool:
    """Whether one of *globs* can name *path*. A ``*`` also spans folders and matches a
    leading dot, so this can answer yes for a file ``glob`` would not list."""
    path = os.path.normpath(path)
    return any(
        fnmatch.fnmatch(path, spelled)
        for pattern in map(os.path.normpath, globs)
        for spelled in (pattern, pattern.replace(f"{os.sep}**{os.sep}", os.sep))
    )


def _with_hidden(globs: list[str]) -> Iterator[str]:
    """Each glob, and for one that ends in ``*/SKILL.md`` the same folder's dot-prefixed
    children: KAS loads those too, while ``*`` skips them."""
    for pattern in globs:
        yield pattern
        path = Path(pattern)
        if path.parent.name == "*":
            yield str(path.parent.parent / ".*" / path.name)


def user_only_names(globs: list[str], reach: SkillReach | None = None) -> set[str]:
    """The names KAS gives the user-only skills *globs* match, where Crew loads the skill
    instead (:meth:`SkillReach.crew_loads`). Blocking.

    A name that KAS also gives another matched skill, one it is to offer, is left out: a
    rule names skills, not files, and would take that skill away too. Every match is read:
    a scan that stopped early would leave the rest offered with nothing to say so.
    """
    from kiro_crew.acp import kas_skill_scope as scope
    from kiro_crew.dashboard.chat_folders_paths import _share_as_drive
    from kiro_crew.hooks import safe_read_prefix

    reach = reach or SkillReach(scope=globs, resources=globs)
    held: set[str] = set()
    others: dict[str, list[str]] = {}
    seen: set[str] = set()
    for pattern in _with_hidden(globs):
        # On Windows a link is vetted before anything is listed or stat-ed through it.
        for match, probe in sorted(skill_glob.matches(pattern, scope._matches)):
            if match in seen or not os.path.isfile(probe):
                continue
            seen.add(match)
            # The one read a start shares; a file it refuses to copy KAS still loads.
            facts = scope._skill_facts(Path(match))
            if facts is not None:
                name, user_only = facts.authored, facts.user_only
            else:
                raw = safe_read_prefix(_share_as_drive(probe), scope._FRONTMATTER_BYTES)
                if raw is None:
                    continue
                name = scope._name_in(raw, Path(match))
                user_only = is_user_only(raw.decode("utf-8", errors="replace"))
            if not name or not scope._literal(name):
                continue
            if user_only and reach.crew_loads(match):
                held.add(name)
            else:
                others.setdefault(name, []).append(match)
    return {name for name in held if not any(map(reach.kas_loads, others.get(name, ())))}

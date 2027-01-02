"""Which skill trees an agent, and a session's agent, may load.

Why a spec withholds Crew's ``skill_search``, whether an agent inherits the default skill
trees, the inherited globs, the resolved globs per agent and per session (with the error a
strict resolution raises), and the label of the harness a live provider serves, which
decides whether inherited trees count.

:mod:`kiro_crew.agent_discovery` stays the import path and the patch surface; see
:mod:`kiro_crew.agent_discovery_parts`.
"""

from __future__ import annotations

import fnmatch
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_discovery_parts.agent_roster import list_agents
from kiro_crew.agent_discovery_parts.spec_fields import (
    _SKILL_SEARCH_TOOL,
    SCOPE_PROJECT,
    expand_skill_uri,
    skill_resource_uris,
)
from kiro_crew.agent_discovery_parts.spec_reads import (
    AmbiguousAgentSpecError,
    _kiro_agents_dir,
    _read_agent_spec,
    declared_spec_claim,
)
from kiro_crew.agent_discovery_parts.spec_snapshot import parsed_agent_specs
from kiro_crew.agent_files import KIROCREW_DEFAULT_AGENT_NAMES, WORKER_AGENT_FILENAME
from kiro_crew.config.paths import project_agents_dir

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.skills import SkillsLoader

# Logs under the facade's name, which operators and tests filter on.
logger = logging.getLogger("kiro_crew.agent_discovery")


class SkillScopeResolutionError(ValueError):
    """The bound agent has an unavailable skill scope."""


# Named by the path callers import it from: a traceback or a log line renders the
# raised class as ``module.qualname``, so the owner module must not leak into it.
SkillScopeResolutionError.__module__ = "kiro_crew.agent_discovery"

#: The templates that see the whole catalog while they map no skill: every default
#: agent (:data:`~kiro_crew.agent_files.KIROCREW_DEFAULT_AGENT_NAMES`, which holds the
#: crewmate's conductor and worker beside ``kirocrew``) and the dispatch worker. The
#: worker maps exactly the default's ``skill://`` entries
#: (``_mirror_worker_skill_resources``), so an unmapped worker has an unmapped
#: dispatcher and sees what it sees. Built from the default-agent set so a name added
#: there gets the catalog in ``skill_search`` as it does in the startup directory.
WHOLE_CATALOG_TEMPLATES = KIROCREW_DEFAULT_AGENT_NAMES | {Path(WORKER_AGENT_FILENAME).stem}


def is_whole_catalog_template(agent: str | None) -> bool:
    """Whether *agent* sees the whole catalog while it maps no skill.

    A template in :data:`WHOLE_CATALOG_TEMPLATES`, or a crew's private copy of one:
    the dashboard forks a template on a crew's first definition edit and names the
    copy after the crew (``default.json``, ``default-2.json``), so the copy's name
    says nothing and only its lineage (``agent_state``) says it is the default
    agent. A copy that maps skills keeps its mapping like any agent, and a custom
    agent with no lineage to one of these templates is not widened. The lineage is
    read leniently: an unreadable sidecar answers ``False``, the narrower scope.
    """
    if not agent:
        return False
    if agent in WHOLE_CATALOG_TEMPLATES:
        return True
    from kiro_crew import agent_state

    seen: set[str] = set()
    name = agent
    while name and name not in seen:
        seen.add(name)
        fork = agent_state.get_fork_info(name)
        if fork is None:
            return False
        name = fork["forked_from"]
        if name in WHOLE_CATALOG_TEMPLATES:
            return True
    return False


def skill_search_refusal(spec: dict[str, Any]) -> str | None:
    """Why *spec* withholds Crew's ``skill_search``, or ``None`` when it allows it.

    THE one spelling of the check. The skill projection refuses a mapped agent's
    view with this reason, and :func:`can_inherit_skills` reads it to decide
    whether an unmapped agent can take its inherited skill trees.
    """
    excluded = spec.get("excludedTools", [])
    if isinstance(excluded, list) and any(
        isinstance(t, str) and (t == "@kirocrew-core" or fnmatch.fnmatchcase(_SKILL_SEARCH_TOOL, t))
        for t in excluded
    ):
        return "skill_search is explicitly excluded; bounded skill discovery requires it"
    servers = spec.get("mcpServers", {})
    if not isinstance(servers, dict):
        return "mcpServers must be an object"
    core = servers.get("kirocrew-core", {})
    if not isinstance(core, dict):
        return "kirocrew-core must be a server object"
    disabled = core.get("disabled", False)
    disabled_tools = core.get("disabledTools", [])
    if not isinstance(disabled, bool):
        return "kirocrew-core.disabled must be a boolean"
    if not isinstance(disabled_tools, list) or any(
        not isinstance(tool, str) for tool in disabled_tools
    ):
        return "kirocrew-core.disabledTools must be a list of strings"
    if disabled or "skill_search" in disabled_tools:
        return "skill_search is disabled; bounded skill discovery requires it"
    return None


def can_inherit_skills(spec: dict[str, Any]) -> bool:
    """Whether an unmapped custom agent's spec can take its inherited skill trees.

    Crew delivers inherited skills through ``skill_search``, so a spec that
    declares ``tools: []`` (the zero-tool contract) or withholds that tool
    (:func:`skill_search_refusal`) gets none, and so does one with no
    ``kirocrew-core`` entry whose tools are missing or ``"*"``: wiring search
    there would grant every Crew tool. Each would change what its author allowed;
    such an agent keeps the spawn it had and simply gets no skills.
    """
    tools = spec.get("tools")
    if isinstance(tools, list) and not tools:
        return False
    if skill_search_refusal(spec) is not None:
        return False
    servers = spec.get("mcpServers", {})
    if isinstance(servers, dict) and "kirocrew-core" in servers:
        return True
    # Without its own kirocrew-core entry the view gains one. Only an explicit
    # tool list keeps that to skill_search: a missing list or a "*" would hand
    # the agent every kirocrew-core tool its author never asked for.
    return isinstance(tools, list) and "*" not in tools


#: Whether a mapped crewmate conductor's skills ADD the user's ``~/.kiro/skills`` and
#: workspace ``.kiro/skills``. A one-release deprecation: the intended scope is the
#: mapping alone (``docs/decisions/``, "conductors stay simple"), and the next
#: release sets this to ``False`` and removes it.
MATE_CONDUCTOR_INHERITS_USER_SKILLS = True


def mate_conductor_scope(
    agent: str, spec: dict[str, Any], globs: list[str], project_dir: str | Path | None
) -> list[str]:
    """*globs* for *agent*, with the inherited trees added for the crewmate conductor.

    THE one place the rule lives, so no caller can skip it: ``agent_skill_globs``
    returns through it on every path (whatever ``inherit_defaults`` a caller
    passes), and KAS's ``kas_skill_scope._spec_globs`` calls it too. The
    crewmate's conductor maps only the skills its own prompt names
    (``service_agents._install_mate_conductor_agent``); that mapping ADDS to the
    user's ``~/.kiro/skills`` and workspace ``.kiro/skills``, never replaces them.
    Any other agent, an unmapped conductor (which inherits on its own rule) and a
    spec that may not inherit get *globs* unchanged. The crewmate worker's mapping
    is the crewmate's own Abilities choice, so it keeps the rule every mapped
    agent follows.
    """
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT

    if (
        not MATE_CONDUCTOR_INHERITS_USER_SKILLS
        or agent != MATE_CONDUCTOR_AGENT
        or not globs
        or not can_inherit_skills(spec)
    ):
        return globs
    return list(dict.fromkeys([*globs, *inherited_skill_globs(project_dir)]))


def inherited_skill_globs(
    project_dir: str | Path | None, *, kiro_home_dir: Path | None = None
) -> list[str]:
    """The skills a custom agent inherits from kiro-cli's default resources.

    Since kiro-cli 2.7 a custom agent inherits ``~/.kiro/skills`` and the
    workspace's ``.kiro/skills`` unless ``chat.disableInheritingDefaultResources``
    is set. Native launches set it to bound the startup catalog
    (``acp/skill_projection_parts/preparation.py``), so Crew supplies those trees
    instead, through the bounded directory and ``skill_search`` a mapped agent
    uses. Returns ``[]`` when the workspace opted out of inheritance.
    *kiro_home_dir* defaults to :func:`kiro_crew.config.paths.kiro_home`.

    A missing tree is left out. The workspace tree is workspace-controlled (a link
    to a network share, for one), so it is asked through
    :func:`kiro_crew.skills.project_skill_tree_present`: trust first, then the
    no-follow traversal, never a path-following probe.
    """
    from kiro_crew.agent_sdk.drivers import acp as acp_driver
    from kiro_crew.config import paths

    if not acp_driver.inherits_default_resources(project_dir):
        return []
    home = kiro_home_dir if kiro_home_dir is not None else paths.kiro_home()
    global_tree = home / "skills"
    globs = [str(global_tree / "*" / "SKILL.md")] if global_tree.is_dir() else []
    from kiro_crew.skills import project_skill_tree_present

    if project_dir and project_skill_tree_present(project_dir):
        globs.append(str(Path(project_dir) / ".kiro" / "skills" / "*" / "SKILL.md"))
    return globs


def agent_skill_globs(
    agent: str,
    agents_dir: Path | None = None,
    *,
    project_dir: str | Path | None = None,
    strict: bool = False,
    inherit_defaults: bool = False,
    session_key: str = "",
    member_id: str | None = None,
    skills: SkillsLoader | None = None,
) -> list[str]:
    """Return fnmatch globs for the skills mapped to *agent*, or ``[]``.

    An empty list means "this agent has no explicit skill mapping". Session
    discovery distinguishes the default catalog from an empty custom scope.
    Listing callers are best-effort: an unreadable, invalid, or sensitive-path
    agent file yields ``[]``. Session callers use ``strict=True`` so a missing
    custom template cannot silently widen its scope to the global catalog.
    Session callers also pass ``inherit_defaults=True``: a custom agent whose
    spec resolves with no ``skill://`` entry then gets
    :func:`inherited_skill_globs` rather than ``[]``.
    Resolved through :func:`declared_spec_claim` on the hardened parsed-spec
    snapshot for user-level agents; the selected path anchors relative skill URIs.
    Project agents keep precedence over the user-level pin.
    The crewmate conductor and worker resolve from the crewmate folder; *session_key*
    names the worker's crewmate (``mate_worker.mate_service_scope_spec``), or
    *member_id* does for a worker whose session is not opened yet.
    *skills* is the loader whose catalog serves the session's ``skill_search``. With
    it, the scope of a spec read from the agents directories also takes
    ``agent_sdk.named_skill_allows.with_named_skill_allows``, which reads that
    catalog. The session scope readers pass the loader their caller gives them.
    The startup skill directory passes none, so the named allows add nothing to
    that directory.
    """
    if not agent:
        return []
    from kiro_crew.mate_worker import mate_service_scope_spec

    data: dict[str, Any] | None
    path: Path | None
    mate = (
        mate_service_scope_spec(agent, session_key, member_id=member_id)
        if agents_dir is None
        else None
    )
    if mate is not None:
        data, path = mate
        if data is None:
            if strict:
                raise SkillScopeResolutionError(f"Cannot read skill scope for agent {agent!r}")
            return []
        globs = [
            g
            for uri in skill_resource_uris(data)
            if (g := expand_skill_uri(uri, path, project_dir=project_dir))
        ]
        if not globs and inherit_defaults and can_inherit_skills(data):
            return inherited_skill_globs(project_dir)
        # Whatever *inherit_defaults* says: every caller (the session scope, the
        # injection plan, the triggered-skill filter, KAS's deny rule) reads the
        # crewmate conductor's mapping through this one rule.
        return mate_conductor_scope(agent, data, globs, project_dir)
    path = None
    data = None
    if project_dir:
        roster = list_agents(agents_dir=agents_dir, project_dir=str(project_dir))
        winner = next((row for row in roster if row.name == agent), None)
        if winner is not None and winner.filename and winner.scope == SCOPE_PROJECT:
            path = project_agents_dir(str(project_dir)) / winner.filename
            data = _read_agent_spec(path, operation="agent_skill_globs", source="unknown")
            if strict and data is None:
                raise SkillScopeResolutionError(f"Cannot read skill scope for agent {agent!r}")
    if path is None:
        directory = agents_dir if agents_dir is not None else _kiro_agents_dir()
        rows = parsed_agent_specs(directory, operation="agent_skill_globs", source="unknown")
        try:
            claim = declared_spec_claim(
                directory,
                agent,
                operation="agent_skill_globs",
                source="unknown",
                parsed_rows=rows,
            )
        except AmbiguousAgentSpecError as exc:
            if strict:
                raise SkillScopeResolutionError(str(exc)) from exc
            return []
        if claim is not None:
            path, data = claim.path, claim.spec
        else:
            # A filename is an alias only when no spec declares the requested name.
            fallback = next(((spec, f) for spec, f in rows if f.stem == agent), None)
            if fallback is not None:
                data, path = fallback
    if path is None:
        # By name alone: a built-in template may not be written yet, while a
        # private copy whose file is gone has no scope to resolve.
        if strict and agent not in WHOLE_CATALOG_TEMPLATES:
            raise SkillScopeResolutionError(f"Cannot resolve skill scope for agent {agent!r}")
        return []
    globs = [
        g
        for uri in skill_resource_uris(data or {})
        if (g := expand_skill_uri(uri, path, project_dir=project_dir))
    ]
    # An unmapped whole-catalog template, a private copy included, sees the whole
    # catalog: it inherits no trees, and a named allow must not narrow it to one skill.
    whole_catalog = not globs and is_whole_catalog_template(agent)
    if (
        not globs
        and inherit_defaults
        and not whole_catalog
        and data is not None
        and can_inherit_skills(data)
    ):
        globs = inherited_skill_globs(project_dir)
    else:
        globs = mate_conductor_scope(agent, data or {}, globs, project_dir)
    if skills is not None and data is not None and not whole_catalog:
        from kiro_crew.agent_sdk.named_skill_allows import with_named_skill_allows

        return with_named_skill_allows(agent, data, globs, project_dir, skills)
    return globs


def served_provider_label(provider: object) -> str | None:
    """The label of the harness a live *provider* serves, or ``None`` without one.

    The same value ``context._skills_injection_plan`` is handed for a session
    (``context_provider_type``): ``"acp"`` for kiro-cli, ``"kas"``, ``"claude_code"``,
    ``"codex"`` and so on. ``None`` (no live session) is not kiro-cli.
    """
    from kiro_crew.agent_sdk import context_provider_of

    context_provider = context_provider_of(provider)
    if context_provider is None:
        return None
    try:
        return context_provider.context_provider_type
    except Exception:  # noqa: BLE001 -- an unreadable label is "unknown", not kiro-cli
        logger.debug("served_provider_label: label unreadable", exc_info=True)
        return None


#: A skill whose detail lives in a second skill, and that second skill. ``living-ui``
#: sends an author to ``living-ui-blocks`` for its helper code, which a crewmate
#: with no file tool reads only by key, so a scope that maps the first maps both.
_COMPANION_SKILLS = {"living-ui": "living-ui-blocks"}


def with_companion_skills(globs: list[str]) -> list[str]:
    """*globs* plus the companion of every skill a glob names by its ``SKILL.md``.

    A glob keeps the separator it was written with: a home-relative mapping on
    Windows expands with ``\\``, so both separators are matched, and the
    companion is spelled with the one the glob used.
    """
    out = list(globs)
    for glob in globs:
        for skill, companion in _COMPANION_SKILLS.items():
            for sep in ("/", "\\"):
                tail = f"{sep}{skill}{sep}SKILL.md"
                if glob.endswith(tail):
                    extra = f"{glob[: -len(tail)]}{sep}{companion}{sep}SKILL.md"
                    if extra not in out:
                        out.append(extra)
    return out


# This is called on the discovery/expansion worker, never on the event loop.
def session_skill_globs(
    session_key: str,
    fallback_agent: str,
    *,
    project_dir: str | Path | None = None,
    provider_type: str | None = None,
    skills: SkillsLoader | None = None,
) -> list[str] | None:
    """Use a member's bound template, not its dashboard display alias.

    An unmapped custom agent's inherited skill trees count only when
    *provider_type* names kiro-cli, the same rule as
    ``context._skills_injection_plan``. Callers pass the served harness
    (:func:`served_provider_label`), and ``None`` grants no inherited trees.
    Unlike that plan, the scope can also hold the skills of ``~/.kiro/skills`` and a
    trusted workspace's ``.kiro/skills`` that a custom agent's own ``permissions``
    allow by name (``agent_sdk.named_skill_allows.with_named_skill_allows``).
    *skills* is the loader whose catalog serves the session's ``skill_search``. Only
    a call that passes it adds those skills.
    A Bot's own chat that is told to read the ``decision-cards`` skill has that skill
    too, whatever template it runs (``decision_cards_note.scope_with_skill``).
    """
    from kiro_crew.execution_context import read_session_execution

    execution = read_session_execution(session_key) if session_key else None
    template = execution.template_id if execution and execution.template_id else fallback_agent
    from kiro_crew.context import label_inherits_kiro_defaults
    from kiro_crew.skill_scope_pin import pinned_skill_globs

    inherit = label_inherits_kiro_defaults(provider_type)
    pinned = pinned_skill_globs(
        session_key, project_dir=project_dir, strict=True, inherit_defaults=inherit
    )
    mapped = (
        pinned
        if pinned is not None
        else agent_skill_globs(
            template,
            project_dir=project_dir,
            strict=True,
            inherit_defaults=inherit,
            session_key=session_key,
            skills=skills,
        )
    )
    if not mapped and is_whole_catalog_template(template):
        return None
    if session_key and pinned is None:
        from kiro_crew.decision_cards_note import scope_with_skill

        mapped = scope_with_skill(session_key, fallback_agent, mapped)
    return with_companion_skills(mapped)


def child_skill_globs(
    template: str,
    member_id: str | None,
    *,
    project_dir: str | Path | None = None,
    provider_type: str | None = None,
    skills: SkillsLoader | None = None,
) -> list[str] | None:
    """:func:`session_skill_globs` for a session that is not opened yet.

    The scope a child running *template* on *member_id*'s record will have, read by
    the same rule: a Bot's worker from that Bot's merged kit, any other template from
    its own spec. A newborn holds no pin, so none is consulted. *skills* adds the
    named allows as it does there.
    """
    from kiro_crew.agent_sdk.provider_identity import PROVIDER_ACP

    mapped = agent_skill_globs(
        template,
        project_dir=project_dir,
        strict=True,
        inherit_defaults=provider_type == PROVIDER_ACP,
        member_id=member_id,
        skills=skills,
    )
    if not mapped and is_whole_catalog_template(template):
        return None
    return with_companion_skills(mapped)

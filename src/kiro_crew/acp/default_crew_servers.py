"""Crew's own servers a user's custom agent gets by default.

A custom agent is a user-level spec Kiro Crew did not write: one the user authored
or a tool such as AIM installed. Its spec grants what it declares, and the user has
no practical way to declare Crew's servers in it: their launch command, data-home
pin and session identity are Crew-internal. So a Crew session on such an agent gets
:data:`DEFAULT_CREW_SERVERS` added to the spec it runs on, with the managed launch
(:func:`kiro_crew.agent.managed_mcp_spec_entry`) and an ``@<server>`` grant. One
that grants the ``tool_search`` loader, and is not a Crew Mode conductor, also gets
every enabled installed app's servers keyed ``<app>:<server>``, the entries Crew's
default agent mounts, without their ``autoApprove``, except one a wildcard of its
own ``allowedTools`` would approve unasked.

ONE helper, called by every path that adds them, so they cannot drift:

* kiro-cli runs the agent's skill view, so the view preparation applies it to the
  authored spec before projecting
  (:func:`kiro_crew.acp.skill_projection_parts.preparation.prepare_native_skill_projection`);
  the per-session control-plane element then reads the view and carries identity
  as it does for ``kirocrew.json``.
* KAS projects the spec it resolved for the session, so
  :func:`kiro_crew.acp.harness.kas.resolve_projected_spec` applies it to a
  user-level spec before :func:`kiro_crew.acp.kas_agents.build_kas_custom_agents`.
* A mirrored harness in ``ACP_BACKENDS_DEFAULT_CREW_SERVERS_IN_ARRAY`` (claude,
  codex) builds its ``session/new`` array from the spec the shared translation
  resolves, so that one read applies it to a user-level spec
  (:func:`with_default_crew_servers_in_array`) where KAS does: before a project
  checkout's switch-offs are layered on. Those mirrors get Crew's own two servers
  only, never an app's. The mirror carries identity as it does for
  ``kirocrew.json``.

The same helper applies the custom agent's own opt-out to a server its spec
declares: the server is muted and its ``autoApprove`` and ``allowedTools`` grants
go (:func:`without_opted_out_servers`), so every path above runs the spec without it.

Nothing is written to the user's file. The servers add no new identity or memory
path: their tools resolve the caller from the session's own key, the same way they
do on Crew's default agent, so memory tools reach the store that session is already
bound to.

A custom agent that is not a Crew Mode conductor also gets each edition server the
edition names for custom agents (``McpToolingProvider.custom_agent_servers``), the
entry every spec Crew writes carries, minus its ``autoApprove`` and under the app
servers' wildcard rule, loader or not. On KAS a wildcard does not keep it out: it
mounts with an ``ask`` rule for its tools, so it still prompts, and an agent that
grants no tools gets it too. The spec a session on a given backend runs,
with whatever that backend's spawn adds, is :func:`session_spec_on`: the one answer
a read-only check judges a spec by, so the check and the spawns cannot disagree.

``kirocrew-work`` is deliberately not in the set: it serves only a session the
conductor bound to a ledger item and answers ``not_bound`` everywhere else.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Iterable, Iterator, TypeVar

from kiro_crew.acp.kas_engine_subagent_target import _ENGINE_TAGS
from kiro_crew.agent_spec_format import is_app_agent_launch_name, is_native_skill_alias_name
from kiro_crew.dashboard.side_readonly_spec import is_readonly_spec_description
from kiro_crew.user_json import copy_json_document

logger = logging.getLogger(__name__)

#: The servers a custom agent gets by default, in mount order.
DEFAULT_CREW_SERVERS: tuple[str, ...] = ("kirocrew-core", "kirocrew-cron")

_T = TypeVar("_T")

#: What one pass over many agents has read of the host state they share
#: (:func:`one_pass`); ``None`` outside a pass, where every call reads it afresh.
_PASS: ContextVar[dict[str, Any] | None] = ContextVar("default_crew_servers_pass", default=None)


def is_custom_agent(agent: str | None, spec: object) -> bool:
    """Whether *agent* is a user-level spec Kiro Crew did not write.

    Not custom: every spec Crew writes (``agent_files.OWNED_KIRO_AGENT_FILES``), the
    crewmate service agents, an app's registered agent (its containment is the app
    framework's), and Crew's derived copies (skill views, app launch copies and the
    side chat's read-only spec). Saved capability choices are authoritative;
    unreadable capability state adds nothing. Blocking file I/O for these lookups.
    """
    if not agent or not isinstance(spec, dict):
        return False
    from kiro_crew.agent_files import OWNED_KIRO_AGENT_FILES, is_mate_service_agent

    if f"{agent}.json" in OWNED_KIRO_AGENT_FILES or is_mate_service_agent(agent):
        return False
    if is_native_skill_alias_name(agent) or is_app_agent_launch_name(agent):
        return False
    if is_readonly_spec_description(spec.get("description")):
        return False
    from kiro_crew import agent_state

    try:
        if agent_state.get_capabilities(agent) is not None:
            return False
    except (OSError, ValueError):
        return False
    from kiro_crew.apps.manager import owning_app_for_agent

    return owning_app_for_agent(agent) is None


def crew_added_servers(agent: str | None, spec: object) -> tuple[str, ...]:
    """The :data:`DEFAULT_CREW_SERVERS` Crew added to *spec*, the spec a session runs.

    A server counts only when *agent* is a custom agent and the spec's entry for it
    is exactly the managed launch :func:`with_default_crew_servers` adds. An entry
    the author wrote (a mute, a ``disabledTools`` list, any other shape) is theirs
    and is not counted. Blocking file I/O, as :func:`is_custom_agent`.
    """
    if not isinstance(spec, dict) or not is_custom_agent(agent, spec):
        return ()
    declared = spec.get("mcpServers")
    if not isinstance(declared, dict):
        return ()
    from kiro_crew.agent import managed_mcp_spec_entry

    return tuple(
        server
        for server in DEFAULT_CREW_SERVERS
        if server in declared and declared[server] == managed_mcp_spec_entry(server)
    )


@contextmanager
def one_pass() -> Iterator[None]:
    """Within the block, read the host state every agent shares once, not once per agent.

    The edition's servers (``extra_mcp_servers()`` and ``mcp.json``), the installed
    apps' servers, each app's declared agents and kiro-cli's skill-view admission are
    the same for every agent a skill-view preparation or a doctor check walks. The
    apps' declared agents are what :func:`is_custom_agent` reads through
    ``owning_app_for_agent``, kept by :func:`kiro_crew.build_reuse.one_build`, which
    this block opens. Outside a block each call reads them afresh, so nothing a pass
    read outlives it. A nested block shares the outer one's reads.
    """
    if _PASS.get() is not None:
        yield
        return
    from kiro_crew.build_reuse import one_build

    token = _PASS.set({})
    try:
        with one_build():
            yield
    finally:
        _PASS.reset(token)


def _once(key: str, read: Callable[[], _T]) -> _T:
    """*read*'s answer, read once per :func:`one_pass` and on every call outside one."""
    memo = _PASS.get()
    if memo is None:
        return read()
    if key not in memo:
        memo[key] = read()
    value: _T = memo[key]
    return value


def _skill_view_projects() -> bool:
    from kiro_crew.acp.skill_projection import next_spawn_projects_skill_view

    return next_spawn_projects_skill_view()


def session_spec_on(backend: str, agent: str, spec: dict[str, Any]) -> dict[str, Any]:
    """*agent*'s user-level *spec* as a spawn on *backend* hands it to the session.

    For a read-only check that judges a spec by what its session reaches, so a server
    a spawn adds is counted exactly where it is added. The one place that says where:

    * KAS, on every spawn: the template's approved additions
      (``template_mcp_additions.merge_at_spawn``), then :func:`with_default_crew_servers`,
      in the order :func:`kiro_crew.acp.harness.kas.resolve_projected_spec` applies;
    * kiro-cli: :func:`with_default_crew_servers`, which the skill view applies, but
      only while a spawn would project one
      (:func:`kiro_crew.acp.skill_projection.next_spawn_projects_skill_view`);
      otherwise the spawn falls back to the authored agent;
    * a mirror in ``ACP_BACKENDS_DEFAULT_CREW_SERVERS_IN_ARRAY`` (claude, codex):
      :func:`with_default_crew_servers_in_array`, the copy its ``session/new`` array
      is built from: the template's approved additions, then only Crew's own two
      servers;
    * any other backend in ``ACP_BACKENDS_TEMPLATE_ADDITIONS_AT_SPAWN``: the
      template's approved additions alone;
    * any other backend: *spec* as written.

    Records no withheld approval (``audit=False``): that is a spawn's decision. Never
    raises: state that cannot be read judges *spec* as written, so a check never
    counts a server the session may lack. Blocking; the host state every agent shares
    is read once per :func:`one_pass`.
    """
    from kiro_crew.agent_sdk.backends import (
        ACP_BACKEND_KAS,
        ACP_BACKEND_KIRO,
        ACP_BACKENDS_DEFAULT_CREW_SERVERS_IN_ARRAY,
        ACP_BACKENDS_TEMPLATE_ADDITIONS_AT_SPAWN,
    )

    try:
        if backend in ACP_BACKENDS_DEFAULT_CREW_SERVERS_IN_ARRAY:
            return with_default_crew_servers_in_array(agent, spec) or spec
        if backend in ACP_BACKENDS_TEMPLATE_ADDITIONS_AT_SPAWN:
            from kiro_crew.template_mcp_additions import merge_at_spawn

            merged = merge_at_spawn(agent, spec)
            if backend == ACP_BACKEND_KAS:
                return with_default_crew_servers(agent, merged, audit=False, edition_ask_rules=True)
            return merged
        if backend == ACP_BACKEND_KIRO and _once("skill_view", _skill_view_projects):
            return with_default_crew_servers(agent, spec, audit=False)
    except Exception:
        logger.debug(
            "the %r session spec for %r could not be resolved", backend, agent, exc_info=True
        )
    return spec


def opted_out(spec: dict[str, Any], server: str) -> bool:
    """Whether *spec* withholds *server* whole.

    Each of these says so: ``managedToolPolicy.excludeServers`` naming it;
    ``excludedTools`` naming ``@<server>``, ``@<server>/*``, or the wildcards ``@*``
    and ``@mcp`` (every MCP server) and ``*`` (every tool); or a ``permissions`` rule that denies
    the ``mcp`` (or ``all``) capability with no ``exclude`` carve-out, for every
    resource or for ``<server>/*``. A per-tool exclusion or deny
    (``@kirocrew-core/spawn_run``) is not an opt-out: the server mounts and the
    spec's own rule keeps that tool off, natively on kiro-cli and KAS. A host that
    applies no per-tool ``excludedTools`` entry nor ``permissions`` asks
    :func:`narrowed_per_tool` instead, and leaves a server this names out of its
    array (:func:`withheld_whole`).

    The ``permissions`` block is read as written, before KAS's projection parses
    it: a block that projection refuses whole still says the author withholds the
    server, so the server is not added. Its globs match with no bounds;
    :func:`withheld_whole` is the bounded batch form the array and report paths use.
    """
    return _withholds(_whole_opt_outs(spec), server)


def _withholds(opt_outs: tuple[bool, set[str], set[str]], server: str) -> bool:
    """Whether *opt_outs* (:func:`_whole_opt_outs`) covers *server*, for :func:`opted_out`."""
    from fnmatch import fnmatchcase

    every, named, globs = opt_outs
    return every or server in named or any(fnmatchcase(server, g) for g in globs)


#: Bounds on the whole-server ``permissions`` globs :func:`withheld_whole` matches
#: (the array and report paths; :func:`opted_out` has none): how many and how long
#: (compiling one is not linear in its length), and the judged names' summed length
#: times the globs' summed length (matching). A spec past any of them, or with a
#: glob holding a ``[`` (a class costs far more to compile than its length says, and
#: KAS reads ``[`` literally), withholds every name it judges, failing closed.
_GLOB_COUNT_CAP = 32
_GLOB_LENGTH_CAP = 128
_GLOB_WORK_CAP = 1_000_000


def withheld_whole(spec: Any, names: Iterable[str]) -> frozenset[str]:
    """Which of *names* *spec* withholds whole (:func:`opted_out`).

    For a host that mounts every server of its ``session/new`` array with all its
    tools: such a server stays out of the array, where kiro-cli and KAS apply the
    same entries to its tools. The spec is read once and each name is a set lookup,
    plus glob matching within :data:`_GLOB_COUNT_CAP`, :data:`_GLOB_LENGTH_CAP` and
    :data:`_GLOB_WORK_CAP`; a glob holding a ``[`` withholds every name.
    :func:`opted_out` has neither rule. Nothing for a spec that is not an object.
    """
    if not isinstance(spec, dict):
        return frozenset()
    every, named, globs = _whole_opt_outs(spec)
    judged = {str(n) for n in names}
    if (
        every
        or any("[" in g for g in globs)
        or len(globs) > _GLOB_COUNT_CAP
        or max(map(len, globs), default=0) > _GLOB_LENGTH_CAP
        or sum(map(len, judged)) * sum(map(len, globs)) > _GLOB_WORK_CAP
    ):
        return frozenset(judged)
    from fnmatch import fnmatchcase

    return frozenset(n for n in judged if n in named or any(fnmatchcase(n, g) for g in globs))


def _whole_opt_outs(spec: dict[str, Any]) -> tuple[bool, set[str], set[str]]:
    """What *spec* withholds whole: (every server, the names, the server globs).

    A ``permissions`` rule counts when its effect is ``deny``, its capability is
    ``mcp`` or ``all``, it has no non-empty ``exclude``, and its ``match`` is absent
    or empty (KAS reads both as every resource) or holds a pattern whose server part
    matches the server and whose tool part is absent or only ``*``.
    """
    policy = spec.get("managedToolPolicy")
    servers = policy.get("excludeServers") if isinstance(policy, dict) else None
    named = {s for s in servers if isinstance(s, str)} if isinstance(servers, list) else set()
    excluded = spec.get("excludedTools")
    entries = {e for e in excluded if isinstance(e, str)} if isinstance(excluded, list) else set()
    # ``@mcp`` is KAS's own name for every MCP tool, which a v3 agent file may use.
    every = bool(entries & {"@*", "@mcp", "*"})
    for entry in entries:
        if entry.startswith("@"):
            named.add(entry[1:])
            if entry.endswith("/*"):
                named.add(entry[1:-2])
    permissions = spec.get("permissions")
    rules = permissions.get("rules") if isinstance(permissions, dict) else None
    globs: set[str] = set()
    for rule in rules if isinstance(rules, list) else ():
        if not isinstance(rule, dict) or rule.get("effect") != "deny" or rule.get("exclude"):
            continue
        if rule.get("capability") not in ("mcp", "all"):
            continue
        match = rule.get("match")
        if not match:
            every = True
            continue
        for pattern in match if isinstance(match, list) else ():
            if not isinstance(pattern, str):
                continue
            # Whole server: the tool part is only `*`s (absent counts too), so a
            # one-tool pattern such as `<server>/?` does not count.
            server_part, _, tool_part = pattern.partition("/")
            if not tool_part.strip("*"):
                (globs if any(c in server_part for c in "*?[") else named).add(server_part)
    return every, named, globs


def kas_tag_names() -> frozenset[str]:
    """Names whose ``@<name>`` KAS reads as a tag or tool of its own, not one server.

    Taken from the refs the KAS projection already knows: the MCP-wide tags an
    ``@*`` exclusion becomes (``@mcp``, ``@powers``) and the refs that select the
    sub-agent tool (``@builtin``, ``@subagent``). A server of such a name cannot be
    named by ``@<name>`` without naming every tool of that kind.
    """
    from kiro_crew.acp.kas_agents import _KAS_MCP_WILDCARD_EXCLUSIONS
    from kiro_crew.acp.kas_subagent_targets import _SUBAGENT_TOOL_NAMES

    refs = (*_KAS_MCP_WILDCARD_EXCLUSIONS, *_SUBAGENT_TOOL_NAMES)
    return frozenset(ref[1:] for ref in refs if ref.startswith("@"))


def kas_server_exclusion(name: str) -> str:
    """The ``excludedTools`` entry that withholds every tool of server *name* on KAS.

    ``@<name>``, unless KAS reads that as a tag of its own
    (``kas_engine_subagent_target._ENGINE_TAGS``): then ``@<name>/*``, which only the
    server's own tools carry, because ``@mcp`` would withhold every MCP tool of the
    session. ``builtin`` stays ``@builtin``, which also withholds the built-in tools:
    Crew's own readers take ``@builtin/*`` as every built-in tool
    (``tool_names._ALL_BUILTINS_REFS``), and no entry at all would let the server's
    tools through.

    shortcut: KAS's ``*`` also crosses ``/``, so ``@<name>/*`` also hides a server
    named ``<name>/<more>``. No KAS pattern names one server exactly then, and
    ``@<name>`` is broader; upgrade once KAS can exclude by server identity.
    """
    if name != "builtin" and name in _ENGINE_TAGS:
        return f"@{name}/*"
    return f"@{name}"


def _named_server(ref: object) -> str:
    """The server *ref* names literally (``@<server>``, ``@<server>/<tool>``), else ``""``.

    ``""`` for a glob server part and for a KAS tag (:func:`kas_tag_names`).
    """
    if not isinstance(ref, str) or not ref.strip().startswith("@"):
        return ""
    server = ref.strip()[1:].partition("/")[0]
    if not server or any(c in server for c in "*?[") or server in kas_tag_names():
        return ""
    return server


def _auto_approved(name: str, entry: dict[str, Any]) -> list[str]:
    """What the ``autoApprove`` of server *name*'s *entry* approves, as tool refs."""
    verbs = entry.get("autoApprove")
    if isinstance(verbs, list):
        return [f"@{name}/{verb}" for verb in verbs if isinstance(verb, str)]
    return [f"@{name}"] if verbs else []


def without_opted_out_servers(
    agent: str | None, spec: dict[str, Any], *, audit: bool = True
) -> dict[str, Any]:
    """*spec* with each server it declares and withholds whole muted, and its grants gone.

    A spec can declare a server in ``mcpServers`` and withhold it whole
    (:func:`opted_out`, read once for every declared name). The opt-out wins, in
    the session's copy only: the entry is muted (``disabled: true``), the mute
    KAS's projection, a kiro-cli skill view and a session array already honour
    (KAS also withdraws a shared-gateway stub of a muted server); the entry's
    ``autoApprove`` goes; and each ``allowedTools`` entry that names a withheld
    server literally (``@<server>``, ``@<server>/<tool>``) goes, whether the spec
    declares that server or a settings file supplies it.

    ``permissions`` is left exactly as written. KAS judges that block whole (its
    shape, each rule, the rule count), and so do the checks that add ``ask`` rules
    for a nested run, so editing it would change their answers for other servers.
    An ``allow`` rule naming a muted server approves nothing, since the session has
    no such server. ``tools``, ``excludedTools`` and every other key stay too, and
    an emptied ``allowedTools`` stays a list.

    :func:`with_default_crew_servers` calls this last, so each of its own decisions
    reads the spec as written. *audit* false skips the security-event record of the
    grants left out, for a read-only caller. Returns *spec* itself when nothing
    changes.
    """
    declared = spec.get("mcpServers")
    declared = declared if isinstance(declared, dict) else {}
    # No bounds, as `opted_out` has none: the names and the globs are both this
    # one spec's, and a bound would need an answer for the names it leaves unjudged.
    opt_outs = _whole_opt_outs(spec)
    off = frozenset(
        name for name in declared if isinstance(name, str) and _withholds(opt_outs, name)
    )
    allowed = spec.get("allowedTools")
    # Every entry that names a withheld server by its literal name goes, declared
    # or not: a server of that name may still reach the session from a settings
    # file. A glob entry and a KAS tag (`@mcp`) approve other servers too, so stay.
    granted = frozenset(
        _named_server(ref)
        for ref in (allowed if isinstance(allowed, list) else ())
        if _named_server(ref) and _withholds(opt_outs, _named_server(ref))
    )
    if not off and not granted:
        return spec
    out = copy_json_document(spec)
    changed = False
    left_out: list[str] = []
    for name in off:
        entry = out["mcpServers"][name]
        if isinstance(entry, dict) and (
            entry.get("disabled") is not True or "autoApprove" in entry
        ):
            left_out += _auto_approved(name, entry)
            entry["disabled"] = True
            entry.pop("autoApprove", None)
            changed = True
    if granted:
        left_out += [ref for ref in out["allowedTools"] if _named_server(ref) in granted]
        out["allowedTools"] = [
            ref for ref in out["allowedTools"] if _named_server(ref) not in granted
        ]
    if not changed and not left_out:
        return spec
    logger.debug("agent %r: muted %s, which its spec excludes", agent, ", ".join(sorted(off)))
    if left_out and audit:
        from kiro_crew.acp.kas_agents import _audit_permission_decision

        _audit_permission_decision(
            ", ".join(sorted(set(left_out))),
            "withheld",
            "the agent spec excludes the server",
            agent or "",
        )
    return out


def narrowed_per_tool(spec: dict[str, Any], server: str) -> bool:
    """Whether an ``excludedTools`` entry of *spec* may reach a tool of *server*.

    An MCP tool's id is ``@<server>/<tool>``, so an entry can match one only when
    its first character can match that ``@``: an ``@`` entry whose server part
    reaches *server* (``@<server>/<tool>``, ``@kirocrew-*/spawn_*``, ``@*``, the
    whole-server opt-outs too), or one that starts with a glob (``*``, ``?``,
    ``[``), which may cross the ``/``. A built-in name such as ``fs_write`` reaches
    none. A ``permissions`` deny rule for the ``mcp`` (or ``all``) capability
    counts the same way when it may reach a tool of *server*: no ``match`` (every
    resource), or a pattern whose server part matches it, with any tool part or
    ``exclude`` carve-out. A host that applies neither would run those tools, so
    it must not add the server.
    """
    if _permissions_reach_server(spec.get("permissions"), server):
        return True
    excluded = spec.get("excludedTools")
    if not isinstance(excluded, list):
        return False
    from kiro_crew.agent_sdk.mcp_refs import entry_reaches

    return any(
        isinstance(ref, str)
        and (
            ref[:1] in ("*", "?", "[")
            or (ref.startswith("@") and entry_reaches(ref.partition("/")[0], f"@{server}"))
        )
        for ref in excluded
    )


def _permissions_reach_server(permissions: object, server: str) -> bool:
    """Whether an authored ``permissions`` deny rule may reach any tool of *server*."""
    rules = permissions.get("rules") if isinstance(permissions, dict) else None
    if not isinstance(rules, list):
        return False
    from fnmatch import fnmatchcase

    for rule in rules:
        if not isinstance(rule, dict) or rule.get("effect") != "deny":
            continue
        if rule.get("capability") not in ("mcp", "all"):
            continue
        match = rule.get("match")
        if not match:
            return True
        if isinstance(match, list) and any(
            isinstance(p, str) and fnmatchcase(server, p.partition("/")[0]) for p in match
        ):
            return True
    return False


def _registry_mode() -> bool:
    """Whether the install is registry-governed, as the session mount reads it.

    Under an admin's MCP catalog the host decides which servers run, and KAS drops
    Crew's own (``kas_agents._project_mcp_servers`` says why), so a default added
    there would only hold the session at its readiness wait. The same answer
    :func:`kiro_crew.acp.session_mcp.kiro_control_plane_servers` mounts nothing on.
    """
    from kiro_crew.acp.session_mcp import _registry_mode as registry_mode

    return registry_mode()


def _grants_all(tools: list[Any]) -> bool:
    return "*" in tools


def _references(tools: list[Any], server: str) -> bool:
    """Whether *tools* already names *server*, whole or per tool.

    A per-tool grant (``@kirocrew-core/skill_search``) is the author narrowing the
    server, so the whole-server ref is not added beside it.
    """
    whole, prefix = f"@{server}", f"@{server}/"
    return any(isinstance(t, str) and (t == whole or t.startswith(prefix)) for t in tools)


def _wildcard_approves(spec: dict[str, Any], server: str) -> bool:
    """Whether a wildcard in *spec*'s own ``allowedTools`` would run *server* unasked.

    An entry that reaches ``@<server>`` without naming it (``"*"``, ``@*``,
    ``@<app>:*``). An app's server is third-party code, and an edition server is one
    the author never chose, so neither is added while one is there, even beside an
    entry naming it: the wildcard could still run the server's other tools unasked.
    """
    allowed = spec.get("allowedTools")
    if not isinstance(allowed, list):
        return False
    from kiro_crew.agent_sdk.mcp_refs import entry_reaches

    return any(
        isinstance(ref, str)
        and (ref == "*" or ref.startswith("@"))
        and not _references([ref], server)
        and entry_reaches(ref.partition("/")[0], f"@{server}")
        for ref in allowed
    )


def _with_ask_rules(raw: object, servers: list[str]) -> dict[str, Any] | None:
    """The spec's ``permissions`` block plus one ``ask`` rule over ``<server>/*`` each.

    ``None`` when the block would not carry them to KAS: it is not an object or its
    ``rules`` is not a list, or KAS's own parse (:func:`parse_user_permissions`)
    refuses the result or leaves a server's pattern out of every ``ask`` rule. The
    caller then leaves those servers out, since without the rule a wildcard would
    approve their calls unasked.
    """
    from kiro_crew.acp.kas_permissions import parse_user_permissions

    patterns = [f"{server}/*" for server in servers]
    rule = {"capability": "mcp", "match": patterns, "effect": "ask"}
    if raw is None:
        block: dict[str, Any] = {"rules": [rule]}
    elif isinstance(raw, dict) and isinstance(raw.get("rules", []), list):
        block = copy_json_document(raw)
        block["rules"] = [*block.get("rules", []), rule]
    else:
        return None
    parsed = parse_user_permissions(block)
    asked = {
        pattern
        for parsed_rule in parsed or ()
        if parsed_rule.get("effect") == "ask" and parsed_rule.get("capability") == "mcp"
        for pattern in parsed_rule.get("match") or ()
    }
    return block if all(pattern in asked for pattern in patterns) else None


def _edition_server_names() -> tuple[str, ...]:
    """The names ``McpToolingProvider.custom_agent_servers`` returns.

    Read through ``getattr``, so an edition provider that predates the method names
    none. No I/O of its own: the edition answers from its own state.
    """
    from kiro_crew.platform.context import current_context, safe_context_call

    def _read() -> tuple[str, ...]:
        reader = getattr(current_context().mcp_tooling, "custom_agent_servers", None)
        names = reader() if callable(reader) else ()
        return tuple(name for name in names if isinstance(name, str))

    names: tuple[str, ...] = safe_context_call(
        _read,
        fallback_factory=tuple,
        log_message="custom_agent_servers lookup failed; adding no edition server",
    )
    return names


def _seeded_edition_servers() -> dict[str, Any]:
    from kiro_crew.agent import seed_edition_servers

    seeded: dict[str, Any] = {}
    seed_edition_servers(seeded)
    return seeded


def _edition_servers(names: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    """The edition servers *names* a custom agent gets, minus ``autoApprove``.

    Each kept only when ``extra_mcp_servers()`` supplies it on this host, as
    :func:`kiro_crew.agent.seed_edition_servers` builds
    it for every spec Crew writes, so the env the user set on it applies here too.
    The caller filters :func:`_edition_server_names` first, so a spec that wants
    none costs no ``extra_mcp_servers()`` call and no ``mcp.json`` read, and within
    a :func:`one_pass` they are read once for every agent. Each entry is a copy, so
    an edit to one agent's spec never reaches another's.
    """
    if not names:
        return {}
    seeded = _once("edition", _seeded_edition_servers)
    return {
        name: copy_json_document(
            {field: value for field, value in seeded[name].items() if field != "autoApprove"}
        )
        for name in names
        if isinstance(seeded.get(name), dict)
    }


def _app_servers() -> dict[str, dict[str, Any]]:
    """Each enabled installed app's server as ``kirocrew.json`` mounts it, minus ``autoApprove``.

    Only an unaliased ``<app>:<server>`` key: a server whose declared name has a
    ``/`` is keyed by an alias, and an alias can be another server's.
    """
    from kiro_crew import agent as agent_mod

    mounted = (agent_mod._installed_default_spec() or {}).get("mcpServers")
    if not isinstance(mounted, dict):
        return {}
    owned = agent_mod._app_owned_mcp_keys()
    return {
        key: {field: value for field, value in entry.items() if field != "autoApprove"}
        for key, entry in mounted.items()
        if ":" in key and owned.get(key) and isinstance(entry, dict)
    }


def with_default_crew_servers(
    agent: str | None,
    spec: dict[str, Any],
    *,
    audit: bool = True,
    per_tool_limits_applied: bool = True,
    edition_ask_rules: bool = False,
) -> dict[str, Any]:
    """*spec* with :data:`DEFAULT_CREW_SERVERS` added when *agent* is a custom agent.

    A spec that grants the ``tool_search`` loader also gets :func:`_app_servers`,
    and any spec gets :func:`_edition_servers`, under the same rules, unless *agent*
    is a Crew Mode conductor: a conductor mounts only Crew's own servers
    (``crew_mode.conductor_agents``). An app or edition server a wildcard of the
    spec's own ``allowedTools`` would approve is not added (:func:`_wildcard_approves`).

    *edition_ask_rules* true is a host that applies a KAS ``permissions`` ``ask``
    rule over any ``allow`` (KAS picks the most restrictive match). There an edition
    server is added with an ``ask`` rule for ``<server>/*`` (:func:`_with_ask_rules`)
    whenever ``allowedTools`` is a non-empty list, unless it names the server and
    no wildcard reaches it after trimming entries as KAS's projection does. Its
    calls still prompt otherwise; a spec that grants no tools gets the edition
    servers alone. An opt-out still keeps one out, and so does a ``permissions``
    block that would not carry the rule.

    A server the custom agent's own spec declares and withholds whole is muted, and
    its ``autoApprove`` and ``allowedTools`` grants go
    (:func:`without_opted_out_servers`), on a registry-governed install too. That is
    the last step, so everything above is decided on the spec as written: which
    servers join, and which ``ask`` rules.

    Returns *spec* itself when nothing changes, else a new dict. Nothing is added
    on a registry-governed install (:func:`_registry_mode`). For each server:

    * skipped when the spec opts out (:func:`opted_out`);
    * skipped when the spec already declares it in ``mcpServers``, in any shape: the
      author's entry (a mute, a ``disabledTools`` list) is theirs and stays as it is,
      unless the spec also opts out of it (above);
    * skipped when its managed entry cannot be resolved (a closed gate);
    * skipped when ``tools`` is absent, malformed or an empty list: an agent that
      grants no tools at all stays tool-less, except for the edition servers
      *edition_ask_rules* adds.

    Otherwise the managed entry joins ``mcpServers`` and ``@<server>`` joins
    ``tools``, unless ``tools`` already grants everything or already names the
    server (a per-tool grant keeps its narrowing).

    *audit* false skips the security-event record of a withheld approval, for a
    read-only caller that must judge the spec as a spawn would.

    *per_tool_limits_applied* false is a host that mounts a server Crew adds with
    every tool, whatever the spec narrows: a default server :func:`narrowed_per_tool`
    names is not added, and no app or edition server is. An app's server is
    third-party code and an edition server one the author never chose, so no limit
    the spec sets on either may be lost, and codex runs a tool it marks
    ``readOnlyHint`` without asking.
    """
    if not is_custom_agent(agent, spec):
        return spec
    added = _with_added_servers(
        agent,
        spec,
        audit=audit,
        per_tool_limits_applied=per_tool_limits_applied,
        edition_ask_rules=edition_ask_rules,
    )
    return without_opted_out_servers(agent, added, audit=audit)


def _with_added_servers(
    agent: str | None,
    spec: dict[str, Any],
    *,
    audit: bool,
    per_tool_limits_applied: bool,
    edition_ask_rules: bool,
) -> dict[str, Any]:
    """What :func:`with_default_crew_servers` adds to a custom agent's *spec*, judged as written."""
    if _registry_mode():
        return spec
    tools = spec.get("tools")
    tool_less = False
    if tools == "*":
        tool_list: list[Any] | None = None
    elif isinstance(tools, list) and tools:
        tool_list = None if _grants_all(tools) else list(tools)
    elif edition_ask_rules and (tools is None or tools == []):
        tool_list, tool_less = [], True
    else:
        return spec
    declared = spec.get("mcpServers")
    if declared is not None and not isinstance(declared, dict):
        return spec
    from kiro_crew.agent import managed_mcp_spec_entry
    from kiro_crew.agent_sdk.tool_search import spec_grants_tool_search
    from kiro_crew.crew_mode import conductor_agents

    def wanted(server: str) -> bool:
        return not opted_out(spec, server) and not (declared and server in declared)

    added: dict[str, dict[str, Any]] = {}
    for server in () if tool_less else DEFAULT_CREW_SERVERS:
        entry = managed_mcp_spec_entry(server) if wanted(server) else None
        if isinstance(entry, dict):
            added[server] = entry
    allowed = spec.get("allowedTools") if edition_ask_rules else None
    allowed = (
        [ref.strip() if isinstance(ref, str) else ref for ref in allowed]
        if isinstance(allowed, list)
        else []
    )
    if not per_tool_limits_applied:
        added = {k: e for k, e in added.items() if not narrowed_per_tool(spec, k)}
    elif not tool_less and spec_grants_tool_search(spec) and agent not in conductor_agents():
        added.update(
            # A copy each: within a pass the read is shared by every agent.
            (key, copy_json_document(entry))
            for key, entry in _once("app_servers", _app_servers).items()
            if wanted(key)
            and not _wildcard_approves(
                {"allowedTools": allowed} if edition_ask_rules else spec, key
            )
        )
    asked: list[str] = []
    permissions: dict[str, Any] | None = None
    if per_tool_limits_applied and agent not in conductor_agents():
        # Filtered before any entry is built, so a spec that wants none reads nothing.
        names = []
        for name in _edition_server_names():
            if not wanted(name):
                continue
            if edition_ask_rules:
                if allowed and (
                    not _references(allowed, name)
                    or _wildcard_approves({"allowedTools": allowed}, name)
                ):
                    asked.append(name)
            elif _wildcard_approves(spec, name):
                continue
            names.append(name)
        edition = _edition_servers(tuple(names))
        asked = [name for name in asked if name in edition]
        if asked:
            permissions = _with_ask_rules(spec.get("permissions"), asked)
            if permissions is None:
                # The block would not carry the rule, so the wildcard would approve
                # the server's calls unasked: leave it out, as before.
                for name in asked:
                    edition.pop(name)
                asked = []
        added.update(edition)
    if not added:
        return spec
    out = copy_json_document(spec)
    out["mcpServers"] = {**(declared or {}), **added}
    if permissions is not None:
        out["permissions"] = permissions
    if tool_list is not None:
        refs = [f"@{name}" for name in added if not _references(tool_list, name)]
        out["tools"] = [*tool_list, *refs]
    allowed = out.get("allowedTools")
    if isinstance(allowed, list):
        from kiro_crew.agent_sdk.mcp_refs import entry_reaches
        from kiro_crew.platform.governance import may_skip_gate_now

        # A server carrying an ask rule already prompts whatever the list approves.
        gated = [
            f"@{server}"
            for server in added
            if server not in asked and not may_skip_gate_now(f"@{server}")
        ]

        def reaches_gated(ref: object) -> bool:
            # Only entries that reach a server added here are judged: a per-tool
            # ceiling withholds the server grant too, so a covering wildcard must
            # not auto-approve the newly mounted tools. Every other entry is the
            # author's and stays as written; the backends' own filters judge it.
            if not isinstance(ref, str):
                return False
            return any(
                ref == "*" or (ref.startswith("@") and entry_reaches(ref.partition("/")[0], server))
                for server in gated
            )

        withheld = [ref for ref in allowed if reaches_gated(ref)]
        out["allowedTools"] = [ref for ref in allowed if not reaches_gated(ref)]
        if withheld and audit:
            from kiro_crew.acp.kas_agents import _audit_permission_decision

            _audit_permission_decision(
                ", ".join(sorted(withheld)), "withheld", "governance ceiling", agent or ""
            )
    logger.debug("agent %r: adding Crew's default servers %s", agent, ", ".join(added))
    return out


def with_default_crew_servers_in_array(
    agent: str, spec: dict[str, Any] | None
) -> dict[str, Any] | None:
    """User-level *spec* as a mirror in ``ACP_BACKENDS_DEFAULT_CREW_SERVERS_IN_ARRAY`` reads it.

    Called by the read that resolves a mirrored session's spec
    (``session_mcp._agent_spec_and_snapshot_for``), on the user-level spec only, so
    a spec only a project checkout declares runs as written, as on KAS. The
    template's approved additions merge first, as KAS merges them; the array read's
    own merge after this one then finds each declared and adds nothing. These
    mirrors mount a server whole and apply no per-tool ``excludedTools``, so only Crew's own
    two servers are added, each only while no ``excludedTools`` entry may reach it.
    They grant no ``allowedTools`` approval, so a withheld approval is not
    recorded: the record would name an approval this host never grants. Blocking.
    """
    if not isinstance(spec, dict):
        return spec
    from kiro_crew.template_mcp_additions import merge_at_spawn

    spec = merge_at_spawn(agent, spec)
    return with_default_crew_servers(agent, spec, audit=False, per_tool_limits_applied=False)

"""The derived read-only agent spec a side turn runs under.

A side turn streams under ``ToolApprovalPolicy.READ_ONLY``: every permission
request that reaches the host gate is either proven read-only and auto-approved,
or rejected. That gate only sees the requests kiro-cli raises. A tool on the
agent's ``allowedTools`` (and an MCP server's ``autoApprove`` list, a
``toolsSettings`` ``allowed*`` / ``trusted*`` grant, a KAS ``permissions`` rule,
the servers pulled in by ``includeMcpJson``) is approved by the backend itself
and never raises one — so with the parent agent's own spec the side surface
would run the user's main-chat grants unattended, cron removals included
(``config/defaults.json`` pre-authorizes ``@kirocrew-cron/cron_remove_all`` and
``@kirocrew-core`` wholesale).

This module closes that gap at the spec: the side session is bound to
``<agent>--readonly``, a copy of the active agent's spec with every backend-side
grant emptied and the lifecycle ``hooks`` removed (shell commands the backend
runs with no permission request). Everything else — ``tools``, ``mcpServers``,
``resources``, the prompt, the model — is kept, so reads still work. A read
outside the session cwd raises a permission request the READ_ONLY gate judges;
kiro-cli runs ``fs_read`` / ``grep`` inside the cwd natively, so the spec also
carries ``deniedPaths`` for the host's credential paths, which kiro-cli refuses
itself.

Where the file lives, and why: kiro-cli discovers its selectable agents ONLY from
``~/.kiro/agents/*.json`` (user scope) and ``$PWD/.kiro/agents/*.json`` (the
session's project), at process start (``acp/runtime.py``, ``agent_parts/spec_rebuild.py``
``ensure_agent_materialized``). There is no private directory it can be pointed
at, and the project scope is the user's checkout — a tracked directory Kiro Crew
must not write into. So the derived spec is published into the user-level kiro
agent registry, ``~/.kiro/agents/<agent>--readonly.json``, the same directory
Kiro Crew already owns its managed specs in (``agent_files.py``) and apps
publish ``<app>--<agent>.json`` into (``apps/bridges._register_agents``). It is a
runtime resource: deterministic name, regenerated from the base spec on every
side turn, written atomically and only when its content changed, never
hand-edited (an edit is overwritten on the next turn).

The derived name must resolve to OUR file and nothing else, because kiro-cli
loads whichever spec declares the name — the project scope first. So publication
refuses (rather than overwrites or defers to) any other spec that claims the
name: a project-scope file declaring it, a second user-scope file declaring it,
or a file already at the derived path that does not carry this module's owner
marker in its ``description``.

Fail closed: a side turn that cannot derive or publish its spec is refused
(:class:`ReadOnlySpecError`, with a stable ``code``) — it never runs under the
base agent.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import stat
import threading
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from kiro_crew.platform.tools_settings_aliases import canonical_tools_settings
from kiro_crew.validation import is_registered_agent_name

logger = logging.getLogger(__name__)

_WINDOWS = os.name == "nt"

#: Suffix of the derived spec's name and filename stem. Two dashes, the same
#: separator apps use for ``<app>--<agent>`` (``apps/bridges._namespace``), so a
#: base agent whose name ends in ``-readonly`` is still distinguishable.
READONLY_SUFFIX = "--readonly"

#: Prefix of the derived spec's ``description``: the OWNER MARKER. A file at the
#: derived path whose description does not start with this is somebody else's
#: agent and is never overwritten. ``description`` is a first-class kiro-cli spec
#: field, so the marker survives ``deny_unknown_fields`` where a custom key would
#: not.
OWNER_MARKER = "Kiro Crew derived read-only spec"

#: Keys under ``toolsSettings.<tool>`` that pre-authorize without a prompt:
#: ``allowedCommands`` / ``allowedPaths`` / ``allowedServices`` …, the
#: ``subagent`` tool's ``trustedAgents`` (a trusted sub-agent's tool calls run
#: without a card), and ``shell.autoAllowReadonly`` (kiro-cli's own read-only
#: auto-approve, whose notion of read-only is not the host's). Matched by prefix
#: on purpose: a new ``allowed*`` / ``trusted*`` / ``auto*`` grant kiro-cli adds
#: must fail closed here, while ``denied*`` and ``available*`` keys — which only
#: narrow or list — are kept.
_TOOL_SETTING_GRANT_PREFIXES = ("allowed", "trusted", "auto")

#: The ``toolsSettings`` keys of kiro-cli's read tools get the credential
#: ``deniedPaths``: ``grep``, ``glob`` and the one key of the read alias group
#: that survives :func:`canonical_tools_settings` (``read``, else ``fs_read``).

#: Serializes a publication against the reaper's delete of the same registry.
#: Publication holds it from reading the base spec to writing the derived file;
#: the reaper holds it while it re-checks the base and unlinks. So a base that
#: comes back while a reap is deciding is either seen by that re-check, or the
#: publication runs after the unlink and writes the file again.
_SPEC_FILE_LOCK = threading.Lock()


class ReadOnlySpecError(RuntimeError):
    """The derived read-only spec could not be produced; the side turn must not run.

    ``code`` is stable and logged, so a refusal can be told apart from an agent
    that failed to load or a signed-out CLI:

    * ``unsafe_name`` — the base or derived name fails the agent-name grammar.
    * ``base_spec_missing`` — no spec declares the base agent in either scope.
    * ``base_spec_unreadable`` — the base spec exists but did not parse.
    * ``derived_name_shadowed`` — another spec (project scope, or a second
      user-scope file) declares the derived name, so kiro-cli would load it
      instead of the generated one.
    * ``derived_path_foreign`` — a file at the derived path is not this
      module's (no owner marker); it is left alone and the turn is refused.
    * ``spec_write_failed`` — the derived file could not be written.
    * ``base_spec_malformed`` — the base spec carries ``mcpServers`` or
      ``toolsSettings`` (or an entry under either) that is neither an object
      nor ``null``, so its grants cannot be found to empty.
    * ``credential_paths_unresolved`` — the credential paths the spec denies
      could not be resolved, so the spec would lack its ``deniedPaths``.
    """

    def __init__(self, code: str, detail: str):
        super().__init__(f"{detail} [{code}]")
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class PublishedSpec:
    """What :func:`publish_readonly_spec` produced.

    ``digest`` identifies the derived CONTENT (sha256 of its canonical JSON), so
    a caller holding a live session can tell whether the spec that session was
    spawned under is still the one on disk — kiro-cli reads the file at spawn,
    so a changed base needs a cold start to take effect.
    """

    name: str
    digest: str


def readonly_agent_name(base_name: str, source_id: str | None = None) -> str:
    """The derived agent name for *base_name* (no validation; see :func:`derive_readonly_spec`).

    ``<agent>--readonly`` for a user-scope base. For a PROJECT-scope base,
    ``<agent>--readonly-<8 hex>`` where the suffix digests *source_id* (the
    project's real path): two checkouts may each declare a project agent called
    ``helper``, and both publish into the one user-level registry, so the name
    itself has to say which source it was derived from — otherwise the two
    would contend for one file and a session could spawn on the other's spec.
    """
    if source_id is None:
        return f"{base_name}{READONLY_SUFFIX}"
    tag = hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:8]
    return f"{base_name}{READONLY_SUFFIX}-{tag}"


#: The two shapes :func:`readonly_agent_name` produces: ``<base>--readonly`` and
#: ``<base>--readonly-<8 hex>``. Always applied with ``fullmatch``.
_DERIVED_NAME_RE = re.compile(r"(?P<base>.+)--readonly(?:-[0-9a-f]{8})?")


def readonly_base_name(name: str) -> str | None:
    """The base agent *name* was derived from, or ``None`` when it has neither derived shape.

    The inverse of :func:`readonly_agent_name` on the NAME alone: it reads no
    file, so it cannot tell a generated spec from a user's own agent that
    happens to be called ``<x>--readonly``. Use it only to WORD a message; a
    decision about what a spec is goes through :func:`is_owned_readonly_spec`,
    which reads the owner marker.
    """
    match = _DERIVED_NAME_RE.fullmatch(name) if isinstance(name, str) else None
    return match.group("base") if match else None


def unavailable_mode_explanation(agent: str, *, kiro_cli_engine: bool = False) -> tuple[str, str]:
    """``(cause, remedy)`` for kiro-cli not advertising *agent* as a mode.

    *kiro_cli_engine* says the refusing session runs on the Kiro CLI harness, the
    one launch that drives kiro-cli's v2 engine: only there can the present-file
    answer name the v3 agent format (:func:`_ordinary_mode_explanation`).

    Completes the "Agent mode ... is not available" refusal the ACP layer raises,
    which puts the cause before its "Refusing to run the backend default mode"
    sentence and the remedy after it. For an ordinary agent
    :func:`_ordinary_mode_explanation` answers: a missing file gets
    ``kirocrew setup --agent-only`` (or, for a configured
    ``agent.default_agent`` setup never writes,
    :func:`missing_default_agent_explanation`), a present one the parse check. For a
    spec THIS module published both halves of that are wrong: setup never writes
    it (a side turn does, see :func:`publish_readonly_spec`), and it is usually
    PRESENT -- kiro-cli lists its agents once, at process start, so a process
    started before the side turn published it cannot select it, and the remedy
    says a new session fixes that. The spec is not a sub-agent either, which is
    the other way a caller reaches this message, so the remedy also names the
    base agent -- or says to omit ``agent``, since the host default is reached
    that way rather than by name.

    Which answer applies is decided by the owner marker on the file at the
    derived path, not by the name: a user's own agent that is merely called
    ``<x>--readonly`` keeps the ordinary answer. Blocking I/O (one bounded read
    through the hardened spec reader): the ACP callers run it off the loop.
    """
    base = readonly_base_name(agent)
    if base is None or not _is_published_readonly_spec(agent):
        return _ordinary_mode_explanation(agent, kiro_cli_engine=kiro_cli_engine)
    return (
        f"{agent!r} is the read-only spec Kiro Crew derives from {base!r} for side "
        "replies: a side turn writes it, `kirocrew setup` does not, and kiro-cli lists "
        "only the agents present when its process started.",
        "A new session starts a kiro-cli that lists it. It is not a sub-agent: to spawn "
        f"its source agent, name {base!r}, or omit 'agent' when that is the default agent.",
    )


#: kiro-cli reads ``useLegacyMcpJson`` as a deprecated alias of ``includeMcpJson``,
#: so a file that sets both is a duplicate field to its strict parser and the
#: whole agent is dropped, while Python's ``json`` (last key wins) reads it fine.
_ALIASED_SPEC_KEYS = (("includeMcpJson", "useLegacyMcpJson"),)

#: Fields of the agent format kiro-cli's v3 engine reads, and the two of the older
#: format. A file with a key among the first (an empty value counts, as it does to
#: kiro-cli) and none of the second is one
#: kiro-cli may list as "(v3 format)"; the check only decides when the refusal
#: points at that listing, never states kiro-cli's rule as the cause.
_V3_FORMAT_FIELDS = ("permissions", "excludedTools", "includePowers")
_V2_FORMAT_FIELDS = ("allowedTools", "toolsSettings")


def kas_offered() -> bool:
    """Whether a spawn naming backend ``kas`` would be admitted here now. Wording only."""
    from kiro_crew.kiro_on_kas_notice import kas_backend_offered

    try:
        return kas_backend_offered()
    except Exception:  # noqa: BLE001 -- wording only; the refusal is raised regardless
        logger.debug("could not tell whether backend kas is offered", exc_info=True)
        return False


def _home_relative(path: Path) -> str:
    """*path* as ``~/...`` when it sits under the home directory, else absolute."""
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except (RuntimeError, ValueError):
        return str(path)


def _ordinary_mode_explanation(agent: str, *, kiro_cli_engine: bool = False) -> tuple[str, str]:
    """``(cause, remedy)`` for an agent that is not a published read-only spec.

    A missing ``~/.kiro/agents/<agent>.json`` keeps the "likely missing" answer,
    except when *agent* is the configured ``agent.default_agent`` and not a spec
    setup writes: :func:`missing_default_agent_explanation` names the setting,
    and except for a Bot's agent: :func:`bot_agent_explanation` names the
    dashboard. A file that IS present was found but not listed, which means kiro-cli refused
    it or started before it was written, so the answer says that and points at
    ``kiro-cli agent validate``, the one check that reports kiro-cli's own parse
    error. A file that sets a key and its alias together names both
    keys, since that is a parse failure Python's ``json`` cannot see. On the Kiro
    CLI harness (*kiro_cli_engine*), a file shaped like the v3 agent format
    (:data:`_V3_FORMAT_FIELDS`, none of :data:`_V2_FORMAT_FIELDS`) is pointed at
    kiro-cli's own ``agent list``, which marks such a file, and at backend ``kas``,
    which serves it; ``validate`` passes such a file, so it is not the remedy there.
    """
    from kiro_crew.agent import kiro_agents_dir_path
    from kiro_crew.agent_discovery import _read_agent_spec
    from kiro_crew.shell_quoting import shell_quoted

    display = f"{_home_relative(kiro_agents_dir_path())}/{agent}.json"
    missing = (
        f"its {display} is likely missing.",
        "Run `kirocrew setup --agent-only` to materialize the agent config.",
    )
    # A name that is not one path component cannot name a file in the agents
    # directory, so the probe below is not tried for it.
    if not agent or agent in (".", "..") or "/" in agent or "\\" in agent or "\0" in agent:
        return missing
    target = kiro_agents_dir_path() / f"{agent}.json"
    try:
        present = os.path.isfile(target)
        data = (
            _read_agent_spec(target, operation="agent_mode_refusal", source="unknown")
            if present
            else None
        )
    except Exception:  # noqa: BLE001 -- wording only; the refusal is raised regardless
        logger.debug("could not read %s to word a mode refusal", target, exc_info=True)
        return missing
    if not present:
        return bot_agent_explanation(agent) or missing_default_agent_explanation(agent) or missing
    # Name the file that was probed: ``KIRO_HOME`` can move kiro-cli's agents
    # directory away from ``~/.kiro/agents``, and the command has to validate the
    # file kiro-cli dropped, not a copy at the default path.
    display = _home_relative(target)
    validate = f"`kiro-cli agent validate --path {shell_quoted(target)}`"
    if isinstance(data, dict):
        for key, alias in _ALIASED_SPEC_KEYS:
            if key in data and alias in data:
                return (
                    f"its {display} is present, but kiro-cli rejected it: it sets both "
                    f"{key!r} and {alias!r}, and kiro-cli reads {alias!r} as a deprecated "
                    f"alias of {key!r}, so the two are one duplicate field.",
                    f"Remove {alias!r} and keep {key!r}, then start a new session. "
                    f"{validate} shows kiro-cli's own verdict.",
                )
        if (
            kiro_cli_engine
            and any(k in data for k in _V3_FORMAT_FIELDS)
            and not any(k in data for k in _V2_FORMAT_FIELDS)
        ):
            return (
                f"its {display} is present, but kiro-cli did not list it. If `kiro-cli "
                "agent list` marks it (v3 format), it is an agent for kiro-cli's v3 "
                "engine, and Kiro Crew's Kiro CLI backend runs kiro-cli's v2 engine.",
                (
                    "Spawn it with backend 'kas', which runs kiro-cli's v3 engine."
                    if kas_offered()
                    else "No backend offered on this host runs kiro-cli's v3 engine."
                ),
            )
    return (
        f"its {display} is present, but kiro-cli did not list it: kiro-cli's own "
        "parser rejected the file, or kiro-cli started before the file was written.",
        f"Run {validate} to see kiro-cli's parse error. If it passes, start a new "
        "session so a fresh kiro-cli lists the agent.",
    )


def bot_agent_explanation(agent: str) -> tuple[str, str] | None:
    """``(cause, remedy)`` when *agent* is a Bot's agent, kept outside the agents folder.

    A Bot chats on the mate conductor and works through the mate worker, and a
    Bot may own its file; all three live in ``mates/agents/``
    (:func:`kiro_crew.config.paths.mate_agents_dir`), which kiro-cli does not
    list and ``kirocrew setup --agent-only`` does not write, so the setup remedy
    cannot fix one. The dashboard runs a Bot's chat, so the remedy points there.

    ``None`` for any other name, and on any probe failure. Blocking I/O (two
    stats): run it off the event loop. Never raises, since it only words a refusal.
    """
    # Deferred for import weight: mcp-core loads this module before it lists its
    # tools, and test_mcp_listing_import_budget caps what that path imports.
    from kiro_crew.agent_files import is_mate_service_agent
    from kiro_crew.config.paths import mate_agents_dir
    from kiro_crew.mate_worker import _mate_file_on_disk

    try:
        if not (is_mate_service_agent(agent) or _mate_file_on_disk(agent)):
            return None
        folder = _home_relative(mate_agents_dir())
    except Exception:  # noqa: BLE001 -- wording only; the refusal is raised regardless
        logger.debug("could not check whether %r is a Bot's agent", agent, exc_info=True)
        return None
    return (
        f"{agent!r} is a Bot's agent, which Kiro Crew keeps in {folder}/, not in the "
        "agents folder kiro-cli lists, and `kirocrew setup --agent-only` does not write it.",
        "Chat with the Bot from the dashboard's Bots page.",
    )


def missing_default_agent_explanation(agent: str) -> tuple[str, str] | None:
    """``(cause, remedy)`` when *agent* is ``agent.default_agent`` and has no spec file.

    Every session that names no agent (a plain chat, ``kirocrew chat``, an
    agent-less schedule) starts from ``agent.default_agent``. When that names an
    agent with no ``<agents dir>/<agent>.json``, ``kirocrew setup --agent-only``
    cannot repair it: setup writes only the specs Kiro Crew owns
    (:data:`~kiro_crew.agent_files.OWNED_KIRO_AGENT_FILES`) and never edits the
    setting, so the next plain session is refused the same way. The fix is the
    setting, the same remedy ``kirocrew doctor`` prints for this state.

    ``None`` when *agent* is not a registered agent name, is one of the specs
    setup writes, is not the configured default, or has a file; the caller then
    gives its own answer. Blocking I/O (a config load and one stat): run it off
    the event loop. Never raises, since it only words a refusal.
    """
    from kiro_crew.agent import kiro_agents_dir_path
    from kiro_crew.agent_files import OWNED_KIRO_AGENT_FILES

    if not is_registered_agent_name(agent) or f"{agent}.json" in OWNED_KIRO_AGENT_FILES:
        return None
    try:
        from kiro_crew.config import KiroCrewConfig

        if getattr(KiroCrewConfig.load().agent, "default_agent", "") != agent:
            return None
        target = kiro_agents_dir_path() / f"{agent}.json"
        if os.path.isfile(target):
            return None
    except Exception:  # noqa: BLE001 -- wording only; the refusal is raised regardless
        logger.debug("could not check agent.default_agent for %r", agent, exc_info=True)
        return None
    return (
        f"agent.default_agent names {agent!r}, which has no spec at "
        f"{_home_relative(target)}, and setup writes only Kiro Crew's own agents.",
        "Run `kirocrew config set agent.default_agent kirocrew`, or pick another "
        "default in the chat agent picker, then start a new session.",
    )


def _is_published_readonly_spec(name: str) -> bool:
    """Whether ``~/.kiro/agents/<name>.json`` is a regular file carrying the owner marker.

    ``False`` on any read failure: the caller then gives the ordinary answer,
    which is what it gave before this module existed.
    """
    # Function-local for two reasons. ``agent_discovery`` imports this module at
    # module scope (``is_internal_agent_spec`` reads the owner marker), so a
    # module-scope import back would be circular. ``kiro_crew.agent`` is heavy,
    # and this runs only on an already-failing mode refusal.
    from kiro_crew.agent import kiro_agents_dir_path
    from kiro_crew.agent_discovery import _read_agent_spec

    target = kiro_agents_dir_path() / f"{name}.json"
    try:
        if os.path.islink(target) or not os.path.isfile(target):
            return False
        data = _read_agent_spec(target, operation="agent_mode_refusal", source="unknown")
    except Exception:  # noqa: BLE001 -- wording only; the refusal is raised regardless
        logger.debug("could not read %s to word a mode refusal", target, exc_info=True)
        return False
    return is_owned_readonly_spec(data)


def spec_digest(spec: dict[str, Any]) -> str:
    """sha256 of the canonical JSON of *spec* (sorted keys, no whitespace)."""
    canonical = json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _grant_container(spec: dict[str, Any], key: str) -> dict[str, Any]:
    """``spec[key]`` as a mapping to scrub; absent or ``null`` carries no grant."""
    value = spec.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ReadOnlySpecError(
            "base_spec_malformed", f"{key} is a {type(value).__name__}, not an object"
        )
    return value


def _grant_entry(value: Any, key: str) -> dict[str, Any]:
    """One entry under *key*; ``null`` carries no grant, any other non-object is refused."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ReadOnlySpecError(
            "base_spec_malformed",
            f"an entry under {key} is a {type(value).__name__}, not an object",
        )
    return value


def credential_denied_paths() -> tuple[str, ...]:
    """kiro-cli ``deniedPaths`` globs for the host's credential paths.

    The targets are :func:`~kiro_crew.security.credential_rule_targets`: the mask's set and
    each profile-folder store under a moved folder, as the environment names it, and each one
    where its folder resolves to, from one root lookup; the same set the claude side session
    denies (``client_claude_session``), each as itself and as everything under it. Blocking
    (resolves the roots).
    """
    from kiro_crew.security import credential_rule_targets

    complete: list[bool] = []
    targets = credential_rule_targets(complete=complete)
    if complete:
        # A Git home that did not resolve: a link under it may lead where no path here
        # names, so the read-only session is not started on a partial list.
        raise RuntimeError("Git's home did not resolve, so the credential paths are partial")
    paths: list[str] = []
    for target in targets:
        paths.extend((target, f"{target.rstrip('/')}/**"))
    return tuple(dict.fromkeys(paths))


def derive_readonly_spec(
    base_spec: dict[str, Any],
    *,
    base_name: str,
    source_id: str | None = None,
    denied_read_paths: Collection[str] = (),
) -> dict[str, Any]:
    """A deep copy of *base_spec* with every backend-side grant emptied.

    Pure: no I/O, no logging. The derived spec declares its own ``name``
    (``<base>--readonly``) so no two files in the registry declare the base
    agent's name — ``agent.agent_spec_path`` refuses that ambiguity, and it is
    what ``reset_agent_model`` resolves the base agent by — and its
    ``description`` starts with :data:`OWNER_MARKER`, which is how publication
    tells its own file from a foreign one.

    What is emptied, and why each is a grant:

    * ``allowedTools`` → ``[]`` — kiro-cli approves these without a permission
      request; the exemption path the host gate never sees.
    * ``mcpServers.<name>.autoApprove`` → removed — the second route to the same
      exemption, per server (``platform.governance.strip_ungoverned_auto_approve``).
    * ``toolsSettings.<tool>.allowed*`` / ``trusted*`` / ``auto*`` → removed —
      per-tool pre-authorization (``allowedCommands`` runs a matching shell
      command unprompted; ``subagent.trustedAgents`` lets a sub-agent's tool
      calls run without a card; ``shell.autoAllowReadonly`` self-approves
      reads); ``denied*`` and ``available*`` keys stay.
    * ``includeMcpJson`` → ``False`` — the global ``mcp.json`` carries its own
      ``autoApprove`` lists, which this derivation cannot see or empty. Under
      READ_ONLY an MCP-served tool is never provably read-only anyway, so
      nothing the side chat can use is lost. ``useLegacyMcpJson``, kiro-cli's
      alias for the same field, is removed so the file does not declare it
      twice.
    * ``autoAllowReadonly`` → ``False`` when present — kiro-cli's own (retired)
      read-only auto-approve, whose notion of read-only is not the host's.
    * ``permissions`` → ``{"rules": []}`` when the base carries one — the KAS
      spelling of ``allowedTools``; the key's presence is what makes KAS load the
      file, so it is emptied, not dropped.
    * ``hooks`` → removed — kiro-cli lifecycle hooks (``agentSpawn``,
      ``userPromptSubmit``, ``preToolUse``, ``postToolUse``, ``stop``) are shell
      commands the backend runs with no permission request, several of them fed
      model-controlled input, and the read-only surface runs no tool call but a
      proven read. The host's SEL audit already records every side-turn tool
      decision, so the shipped bash audit hook is not needed here. Kiro Crew's
      own ``hooks.auto_approve_tools`` grant list goes with it.

    * ``toolsSettings.<read tool>.deniedPaths`` += *denied_read_paths* — kiro-cli
      runs ``fs_read`` / ``grep`` inside the session cwd with no permission
      request, so the gate never sees those reads; this list makes kiro-cli
      refuse them itself (:func:`credential_denied_paths`). Existing entries stay.

    ``tools``, ``mcpServers`` (minus ``autoApprove``), ``resources``, ``prompt``,
    ``model`` and every other key are untouched: mounting a tool is not
    approving it. A read outside the cwd goes through the gate.

    A ``mcpServers`` or ``toolsSettings`` value, or an entry under either, that
    is neither an object nor ``null`` raises ``base_spec_malformed``: its grants
    cannot be located, so the turn is refused rather than run with them.
    """
    if not is_registered_agent_name(base_name):
        raise ReadOnlySpecError(
            "unsafe_name", f"agent name {base_name!r} is not a valid agent name"
        )
    derived_name = readonly_agent_name(base_name, source_id)
    if not is_registered_agent_name(derived_name):
        raise ReadOnlySpecError(
            "unsafe_name", f"derived name {derived_name!r} exceeds the agent-name grammar"
        )
    spec = copy.deepcopy(base_spec)
    spec["name"] = derived_name
    base_description = spec.get("description")
    # A project-scope variant records the checkout it was derived from: its name
    # carries only a digest of that path, and the reaper needs the path itself to
    # tell a removed checkout from a live one (see reap_orphaned_readonly_specs).
    # JSON-quoted so any character a path can hold round-trips.
    source = f" in project {json.dumps(source_id)}" if source_id is not None else ""
    spec["description"] = (
        f"{OWNER_MARKER} of {base_name!r}{source}; generated on every side turn, do not edit."
        + (
            f" Base: {base_description}"
            if isinstance(base_description, str) and base_description
            else ""
        )
    )
    spec["allowedTools"] = []
    for server in _grant_container(spec, "mcpServers").values():
        _grant_entry(server, "mcpServers").pop("autoApprove", None)
    for tool_settings in _grant_container(spec, "toolsSettings").values():
        entry = _grant_entry(tool_settings, "toolsSettings")
        for key in [k for k in entry if str(k).startswith(_TOOL_SETTING_GRANT_PREFIXES)]:
            entry.pop(key, None)
    if denied_read_paths:
        tools_settings = spec.get("toolsSettings")
        if tools_settings is None:
            tools_settings = spec["toolsSettings"] = {}
        # kiro-cli (and Crew's KAS projection) read ONE key per alias group, the
        # one first in its group; adding `read` beside a base `fs_read` would
        # make that base deny the dropped one. Fold first, then add to the key
        # that survives.
        tools_settings, _ = canonical_tools_settings(tools_settings)
        spec["toolsSettings"] = tools_settings
        read_key = next((k for k in ("read", "fs_read") if k in tools_settings), "read")
        for tool in (read_key, "grep", "glob"):
            if tools_settings.get(tool) is None:
                tools_settings[tool] = {}
            entry = tools_settings[tool]
            existing = entry.get("deniedPaths")
            if existing is None:
                existing = []
            elif not isinstance(existing, list):
                raise ReadOnlySpecError(
                    "base_spec_malformed", f"toolsSettings.{tool}.deniedPaths is not a list"
                )
            entry["deniedPaths"] = existing + [p for p in denied_read_paths if p not in existing]
    spec.pop("useLegacyMcpJson", None)
    spec["includeMcpJson"] = False
    if "autoAllowReadonly" in spec:
        spec["autoAllowReadonly"] = False
    if "permissions" in spec:
        # An empty policy is still a policy, and the KEY's presence is what a
        # kiro-cli below ``SPEC_PERMISSIONS_MIN_VERSION`` -- or one whose
        # version cannot be established -- refuses the whole file for
        # (``deny_unknown_fields``). This file is published into the registry
        # kiro-cli loads agents from, so a refusal here costs the side turn the
        # very isolation this module exists to give it. Same gate, and same
        # removal of an inherited value, as the generated writers in
        # ``agent.py``; on an accepting release it derives ``{"rules": []}``
        # from the emptied grants above, which is what this line wrote. The
        # guard stays: a base carrying no block never gains one.
        from kiro_crew.agent import _write_derived_permissions

        _write_derived_permissions(spec, spec["allowedTools"], derived_name)
    spec.pop("hooks", None)
    return spec


def is_owned_readonly_spec(data: Any) -> bool:
    """True when *data* is a spec this module wrote (owner marker present)."""
    if not isinstance(data, dict):
        return False
    return is_readonly_spec_description(data.get("description"))


def is_readonly_spec_description(description: object) -> bool:
    """True when *description* carries this module's owner marker.

    The test :func:`is_owned_readonly_spec` applies to a raw spec, exposed on the
    field alone so a caller holding a discovery row (``AgentInfo.description``)
    rather than the parsed file asks the same question.
    """
    return isinstance(description, str) and description.startswith(OWNER_MARKER)


def _read_base_spec(base_name: str, project_dir: str | None) -> tuple[dict[str, Any], str | None]:
    """The spec kiro-cli would load for *base_name*, project scope first, and its source.

    The second element is ``None`` for a user-scope spec and the project's real
    path for a project-scope one — the source identity the derived NAME carries
    (see :func:`readonly_agent_name`).

    Mirrors kiro-cli's own order: ``$PWD/.kiro/agents`` (the session's project,
    which is also the cwd the side session is spawned in) before the user-level
    registry. A user-scope base no regular spec claims, or several claim with no pin,
    is read through links by
    :func:`kiro_crew.member_essential_context.linked_global_template_spec`. Every
    read goes through the hardened, size-capped reader every other agent-spec
    consumer uses. Function-local imports keep this module off the gateway boot
    path (``kiro_crew.agent`` is heavy and imports the ACP stack) and out of an
    import cycle with ``agent_discovery``.
    """
    from kiro_crew.agent import session_agent_spec_path
    from kiro_crew.agent_discovery import _read_agent_spec, project_agent_files, project_agent_name
    from kiro_crew.agent_files import is_mate_service_agent
    from kiro_crew.member_essential_context import linked_global_template_spec

    if project_dir:
        for spec_file in project_agent_files(
            project_dir, operation="side_readonly_spec", source="dashboard"
        ):
            if project_agent_name(spec_file) == base_name:
                data = _read_agent_spec(
                    spec_file, operation="side_readonly_spec", source="dashboard"
                )
                if data is None:
                    raise ReadOnlySpecError(
                        "base_spec_unreadable", f"project agent spec {spec_file} did not parse"
                    )
                return data, str(Path(project_dir).resolve())
    try:
        user_path = session_agent_spec_path(base_name)
    except ValueError as exc:  # two safe specs declare the same name
        if is_mate_service_agent(base_name):  # not the folder the parse read below reads
            raise ReadOnlySpecError("base_spec_unreadable", str(exc)) from exc
        user_path = None  # the parse read below takes identical copies as one spec
    try:
        linked = (
            None
            if user_path is not None
            else linked_global_template_spec(
                base_name, operation="side_readonly_spec", source="dashboard"
            )
        )
    except ValueError as exc:  # differing copies, or a broken pin
        raise ReadOnlySpecError("base_spec_unreadable", str(exc)) from exc
    if linked is not None:
        return linked[1], None
    if user_path is None:
        raise ReadOnlySpecError(
            "base_spec_missing", f"no agent spec declares {base_name!r} in either scope"
        )
    data = _read_agent_spec(user_path, operation="side_readonly_spec", source="dashboard")
    if data is None:
        raise ReadOnlySpecError("base_spec_unreadable", f"agent spec {user_path} did not parse")
    return data, None


def _refuse_if_shadowed(derived_name: str, target: Path, project_dir: str | None) -> None:
    """Refuse when any spec other than *target* would answer to *derived_name*.

    kiro-cli resolves ``--agent`` by declared ``name`` (or filename stem) across
    the project scope FIRST and then the user scope, so a project checkout that
    carries ``.kiro/agents/<agent>--readonly.json`` — or a second user-scope file
    declaring the name — would be loaded in place of the generated spec, with
    whatever grants it carries. Neither is ours to rewrite; the turn is refused.
    """
    from kiro_crew.agent import agent_spec_path
    from kiro_crew.agent_discovery import project_agent_files, project_agent_name

    if project_dir:
        for spec_file in project_agent_files(
            project_dir, operation="side_readonly_spec", source="dashboard"
        ):
            if spec_file.stem == derived_name or project_agent_name(spec_file) == derived_name:
                raise ReadOnlySpecError(
                    "derived_name_shadowed",
                    f"project spec {spec_file} declares {derived_name!r}; kiro-cli would load it "
                    "in place of the generated read-only spec",
                )
    try:
        claimant = agent_spec_path(derived_name)
    except ValueError as exc:
        raise ReadOnlySpecError("derived_name_shadowed", str(exc)) from exc
    if claimant is not None and claimant.resolve() != target.resolve():
        raise ReadOnlySpecError(
            "derived_name_shadowed",
            f"{claimant} declares {derived_name!r}; kiro-cli would load it in place of {target}",
        )


def publish_readonly_spec(base_name: str, project_dir: str | None = None) -> PublishedSpec:
    """Derive ``<base_name>--readonly`` from the live base spec and publish it.

    Returns the derived agent NAME the side session must be created with and the
    content digest. Reads the base spec (project
    scope first), derives, refuses a shadowed name or a foreign file at the
    target, and writes ``~/.kiro/agents/<derived>.json`` atomically — only when
    the file is absent or its content differs, so an unchanged base costs reads
    and no write. Refreshes the materialized-agent snapshot after a write so the
    name is known to ``resolve_agent_bindings`` on the same process.

    Synchronous and I/O-bound: call it off the event loop
    (``asyncio.to_thread``). Raises :class:`ReadOnlySpecError` on every failure;
    never returns a name whose file is not on disk. Holds
    :data:`_SPEC_FILE_LOCK` from the base read to the write, so the reaper
    cannot delete the file between this resolving its base and returning.
    """
    from kiro_crew.agent import _atomic_json_write, kiro_agents_dir_path

    try:
        denied_read_paths = credential_denied_paths()
    except (OSError, RuntimeError) as exc:
        raise ReadOnlySpecError(
            "credential_paths_unresolved", f"could not resolve the credential paths: {exc}"
        ) from exc
    with _SPEC_FILE_LOCK:
        base_spec, source_id = _read_base_spec(base_name, project_dir)
        derived = derive_readonly_spec(
            base_spec,
            base_name=base_name,
            source_id=source_id,
            denied_read_paths=denied_read_paths,
        )
        derived_name = derived["name"]
        agents_dir = kiro_agents_dir_path()
        target = agents_dir / f"{derived_name}.json"
        digest = spec_digest(derived)
        try:
            agents_dir.mkdir(parents=True, exist_ok=True)
            if target.is_symlink():
                # We only ever write regular files, so a link here is not ours.
                raise ReadOnlySpecError(
                    "derived_path_foreign", f"{target} is a symlink; refusing to write through it"
                )
            current = _read_current(target)
            if target.exists() and not is_owned_readonly_spec(current):
                raise ReadOnlySpecError(
                    "derived_path_foreign",
                    f"{target} exists and does not carry the {OWNER_MARKER!r} owner marker; "
                    "it is not overwritten",
                )
            _refuse_if_shadowed(derived_name, target, project_dir)
            if current != derived:
                _atomic_json_write(target, derived)
                logger.info("Side turn: published read-only agent spec %s", target)
                _refresh_materialized_snapshot()
        except OSError as exc:
            raise ReadOnlySpecError(
                "spec_write_failed", f"could not write {target}: {exc}"
            ) from exc
    return PublishedSpec(name=derived_name, digest=digest)


def _read_current(target: Path) -> dict[str, Any] | None:
    """The derived file's current content, or ``None`` when absent/unparseable."""
    try:
        with target.open(encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _refresh_materialized_snapshot() -> None:
    """Best-effort: let the in-process agent snapshot see the new name."""
    try:
        from kiro_crew.config.loader import refresh_materialized_agents

        refresh_materialized_agents()
    except Exception:  # noqa: BLE001 — the spec is on disk; the snapshot is a cache
        logger.debug("materialized-agent snapshot refresh failed", exc_info=True)


#: The head :func:`derive_readonly_spec` writes into ``description``: the owner
#: marker, the base name and, for a project-scope variant, the checkout as a JSON
#: string. Matched at the start only; the base's own description follows the
#: ``; generated`` clause and is never parsed.
_DESCRIPTION_HEAD_RE = re.compile(
    re.escape(OWNER_MARKER)
    + r" of '(?P<base>[^']+)'(?: in project (?P<source>\"(?:[^\"\\]|\\.)*\"))?; generated "
)


@dataclass(frozen=True)
class _ReapCandidate:
    """One owned derived file, what it was derived from, and its ``lstat`` when read."""

    path: Path
    name: str
    base: str
    source: str | None
    seen: os.stat_result
    data: dict[str, Any]


def reap_orphaned_readonly_specs(in_use: Collection[str] = ()) -> list[str]:
    """Remove the derived read-only specs whose base agent does not resolve.

    Publication writes ``<agent>--readonly.json`` (or a project variant) on
    every side turn and nothing else removes one, while kiro-cli lists every
    file in the registry as a selectable agent: a deleted base agent or a
    removed checkout would otherwise leave a stale read-only agent behind for
    good. (A file whose base is live but whose server paths died, which is what
    an update that moved the install leaves behind, is ``kirocrew doctor``'s to
    remove through :func:`remove_stale_readonly_spec`: judging it means
    stat-ing paths the spec text names, which the gateway never does unprompted
    on a shared, user-writable registry.) A file is removed only when ALL of
    these hold:

    * it is a regular ``.json`` file directly in the registry. ``lstat``
      decides, so a symlink, a directory or any other inode is never a
      candidate and is never followed; the hardened spec reader then refuses a
      hardlinked file.
    * its declared ``name`` equals its filename stem and is the derived name of
      the base its ``description`` names, and that ``description`` starts with
      the owner marker. A user's own agent called ``<x>--readonly`` carries no
      marker and is never touched.
    * no live session runs under it: *in_use* holds the agent names the session
      registry's providers were spawned with.
    * its base does not resolve where the publisher looks for it. For a
      user-scope ``<agent>--readonly``: no ``<agent>.json`` / ``<agent>.md``
      entry of any kind (a symlink included) exists, and
      :func:`kiro_crew.agent.agent_spec_path` finds no spec declaring the name
      (a name two specs declare still resolves). For a project variant: the
      checkout its ``description`` records is gone, or that checkout's
      ``.kiro/agents`` holds no entry named or declaring the agent. A variant
      whose checkout cannot be read, is a protected tree, is not recorded at
      all, or is recorded as a relative path is kept, as is one whose checkout
      or agents directory ``hooks.validate_file_path`` refuses (an untrusted
      UNC share, or a link into one, is never followed), and one whose agents
      directory holds a spec-named link (never followed either).

    The base is judged again under :data:`_SPEC_FILE_LOCK`, with an ``lstat``
    identity check, immediately before the unlink: a publication racing the
    reap either lands first and keeps its file, or lands after the unlink and
    writes it again. Nothing removed could have served a turn, because a side
    turn whose base does not resolve is refused (``base_spec_missing``) before a
    session exists, and a base that comes back regenerates its file on the next
    side turn.

    Blocking: one listing of the registry, one bounded read per name of a
    derived shape, and a declared-name scan only for a base with no same-named
    file. Run it off the event loop. Never raises; returns the names removed. A
    removal clears the agent-listing caches, which moves the spec generation
    every agents-dir memo revision carries, and refreshes the materialized-agent
    snapshot.
    """
    from kiro_crew.agent import kiro_agents_dir_path

    agents_dir = kiro_agents_dir_path()
    try:
        with os.scandir(agents_dir) as it:
            file_names = [entry.name for entry in it]
    except FileNotFoundError:
        return []
    except OSError:
        logger.debug("read-only spec reap: could not list %s", agents_dir, exc_info=True)
        return []
    live = {name for name in in_use if isinstance(name, str)}
    removed: list[str] = []
    for file_name in file_names:
        try:
            candidate = _owned_candidate(agents_dir, file_name)
            if candidate is None or candidate.name in live:
                continue
            if _orphan_reason(candidate, agents_dir) is None:
                continue
            with _SPEC_FILE_LOCK:
                reason = _orphan_reason(candidate, agents_dir)
                if reason is None or not _unlink_if_unchanged(candidate):
                    continue
        except Exception:  # noqa: BLE001 -- one file's failure keeps that file, not the sweep
            logger.debug("read-only spec reap: skipped %r", file_name, exc_info=True)
            continue
        removed.append(candidate.name)
        # ``%r``: the registry is shared with other tools, so a file name is untrusted.
        logger.info("Side panel: removed read-only agent spec %r (%s)", file_name, reason)
    if removed:
        _forget_listed_agents()
    return removed


#: What :func:`remove_stale_readonly_spec` did with the file it was handed.
RemovalOutcome = Literal["removed", "kept", "refused"]


def remove_stale_readonly_spec(path: Path) -> RemovalOutcome:
    """Remove the derived spec at *path* if it is provably this module's and stale.

    The path-bound removal ``kirocrew doctor`` runs for a derived spec whose
    server paths died (doctor scans a directory of its own choosing, so it
    cannot go through :func:`reap_orphaned_readonly_specs`, which resolves the
    live registry itself and judges only the base). Under
    :data:`_SPEC_FILE_LOCK` the file is read again and must pass the owner-shape
    check (a regular ``.json`` file, the owner marker, a declared name equal to
    its stem and derived from the base the marker names) AND
    :func:`_stale_reason` on that fresh content; it is then unlinked only if it
    is still the inode that was judged. So a file without the marker is never
    touched (``refused``), and a file a side turn rewrote healthy meanwhile, or
    whose dead paths are its base's own, is left alone (``kept``). The lock is
    this process's; against the gateway publishing from another process the
    inode check is the guard, the same one the reaper relies on. Never raises
    on a missing, foreign or changed file.
    """
    with _SPEC_FILE_LOCK:
        candidate = _owned_candidate(path.parent, path.name)
        if candidate is None:
            return "refused"
        if _stale_reason(candidate, path.parent) is None:
            return "kept"
        if not _unlink_if_unchanged(candidate):
            return "refused"
    logger.info("Removed stale read-only agent spec %r", path.name)
    _forget_listed_agents()
    return "removed"


def _forget_listed_agents() -> None:
    """Drop the agent listings a removal made stale."""
    from kiro_crew.agent_discovery import clear_list_agents_cache

    clear_list_agents_cache()
    _refresh_materialized_snapshot()


def _owned_candidate(agents_dir: Path, file_name: str) -> _ReapCandidate | None:
    """The derived spec at *file_name*, or ``None`` unless it is provably this module's."""
    if not file_name.endswith(".json"):
        return None
    name = file_name[: -len(".json")]
    if readonly_base_name(name) is None:
        return None
    path = agents_dir / file_name
    try:
        seen = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(seen.st_mode):
        return None
    from kiro_crew.agent_discovery import _read_agent_spec

    # ``unknown``: the reap is the gateway's own maintenance, not any channel's request.
    data = _read_agent_spec(path, operation="side_readonly_reap", source="unknown")
    if not isinstance(data, dict) or not is_owned_readonly_spec(data) or data.get("name") != name:
        return None
    head = _DESCRIPTION_HEAD_RE.match(str(data["description"]))
    if head is None:
        return None
    base = head.group("base")
    source: str | None = None
    if head.group("source") is not None:
        try:
            source = json.loads(head.group("source"))
        except ValueError:
            return None
        if not isinstance(source, str) or not source:
            return None
    if not is_registered_agent_name(base) or readonly_agent_name(base, source) != name:
        return None
    return _ReapCandidate(path=path, name=name, base=base, source=source, seen=seen, data=data)


def _stale_reason(candidate: _ReapCandidate, agents_dir: Path) -> str | None:
    """Why *candidate* should go, or ``None`` while it may still serve a turn.

    An orphan (its base does not resolve) first; otherwise a spec whose
    ``mcpServers`` point at paths that do not exist AND that its current base
    does not name, which is what an update that moved the install leaves behind
    once the base is rebuilt. A dead path the base itself carries (the user's
    MCP file sets it, say) is not staleness: the next side turn would derive the
    same path back, so the file mirrors its base and the base's own report owns
    the finding. The base is compared by text
    (:func:`kiro_crew.doctor_deadpath.server_path_rows`): none of its paths is
    probed. A base that cannot be read keeps the file. The copy's paths are
    judged from the content that was read, which :func:`_unlink_if_unchanged`
    pins to the inode on disk.

    The spec text is untrusted and a UNC path names a host, so on Windows a
    copy holding a UNC spelling outside the shares ``hooks.unc_probe_allowed``
    admits is kept without any path being probed: ``os.path.exists`` on one
    opens an SMB connection to that host. A project variant's base is read only
    through the checkout and agents directory :func:`_screened_checkout`
    admits, the same two screens the orphan check applies.
    """
    reason = _orphan_reason(candidate, agents_dir)
    if reason is not None:
        return reason
    if any(_unc_refused(value) for value in _server_strings(candidate.data)):
        return None
    from kiro_crew.doctor_deadpath import server_path_rows, spec_dead_paths

    dead = spec_dead_paths(candidate.data, candidate.path.name)
    if not dead:
        return None
    source = candidate.source
    if source is not None:
        # The orphan check above kept a checkout, or an agents directory, it
        # could not screen; reading the base would follow the same spelling.
        screened = _screened_checkout(source)
        if screened is None:
            return None
        source = screened[0]
    try:
        base, _source = _read_base_spec(candidate.base, source)
    except ReadOnlySpecError:
        return None
    # Raw values at the copy's dead locations against the base's raw values:
    # a ``DeadPath.path`` under a credential-shaped env key is redacted for
    # display and would match any value the base holds under that key.
    dead_at = {(dp.server, dp.where) for dp in dead}
    copy_rows = {row for row in server_path_rows(candidate.data) if row[:2] in dead_at}
    if copy_rows <= server_path_rows(base):
        return None
    return "server paths no longer exist"


def _server_strings(data: dict[str, Any]) -> Iterator[str]:
    """Every string under ``mcpServers`` a dead-path walk could probe: command, args, env values."""
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return
    for entry in servers.values():
        if not isinstance(entry, dict):
            continue
        if isinstance(entry.get("command"), str):
            yield entry["command"]
        if isinstance(entry.get("args"), list):
            yield from (arg for arg in entry["args"] if isinstance(arg, str))
        if isinstance(entry.get("env"), dict):
            yield from (val for val in entry["env"].values() if isinstance(val, str))


def _unc_refused(spelling: str) -> bool:
    """The Windows UNC trusted-root gate, as the hardened spec readers apply it to a path."""
    from kiro_crew.hooks import is_unc_shape, unc_probe_allowed

    return _WINDOWS and is_unc_shape(spelling) and not unc_probe_allowed(spelling)


def _orphan_reason(candidate: _ReapCandidate, agents_dir: Path) -> str | None:
    """Why *candidate*'s base does not resolve, or ``None`` while it may."""
    if candidate.source is None:
        if _user_base_resolves(candidate.base, agents_dir):
            return None
        return "base agent removed"
    return _project_orphan_reason(candidate.base, candidate.source)


def _user_base_resolves(base: str, agents_dir: Path) -> bool:
    """Whether a user-scope spec could still answer to *base*.

    A same-named entry of any kind counts before anything is parsed: the
    publisher's resolver skips a symlinked or unreadable file, but kiro-cli
    may not, and a kept file costs nothing.
    """
    from kiro_crew.agent import agent_spec_path
    from kiro_crew.agent_spec_format import agent_spec_candidates
    from kiro_crew.member_essential_context import linked_global_template_spec

    if any(os.path.lexists(path) for path in agent_spec_candidates(agents_dir, base)):
        return True
    try:
        if agent_spec_path(base, agents_dir=agents_dir) is not None:
            return True
        # The publisher reads a base no regular spec claims through a link
        # (:func:`_read_base_spec`), so the reaper must count the same base.
        return (
            linked_global_template_spec(base, operation="side_readonly_reap", source="unknown")
            is not None
        )
    except ValueError:
        return True


def _screened_checkout(source: str) -> tuple[str, Path] | None:
    """Recorded checkout *source* and its ``.kiro/agents``, canonical, or ``None`` when nothing may follow them.

    The recorded checkout is text read from a file in a shared directory.
    Publication records only an absolute resolved path, so a relative one is
    not ours. The checkout and then its agents directory each pass
    ``hooks.validate_file_path`` before anything follows them: it refuses an
    untrusted UNC spelling and reads a Windows link's own target before the
    link is traversed, because on Windows following either is an SMB
    connection to the host it names. Only the canonical paths it returns are
    probed or read; a refusal of either, or a project scope
    ``_project_scope_denied`` refuses, keeps the file.
    """
    from kiro_crew import hooks
    from kiro_crew.agent_discovery import _project_scope_denied
    from kiro_crew.config.paths import project_agents_dir

    if not os.path.isabs(source):
        return None
    checkout = hooks.validate_file_path(source)
    if checkout is None:
        return None
    if _project_scope_denied(checkout, operation="side_readonly_reap", source="unknown"):
        return None
    agents = hooks.validate_file_path(str(project_agents_dir(checkout)))
    if agents is None:
        return None
    return checkout, Path(agents)


def _project_orphan_reason(base: str, source: str) -> str | None:
    """Why checkout *source* does not declare *base*, or ``None`` while it may.

    Mirrors where :func:`_read_base_spec` looks (the checkout's
    ``.kiro/agents``) and widens it: an entry whose stem is the agent counts
    without being parsed, case-folded for a case-insensitive filesystem, and a
    spec-named entry that is not a regular file (a link, a junction) counts
    without being followed. Every failure other than "not there" keeps the file.
    """
    from kiro_crew.agent_discovery import project_agent_name
    from kiro_crew.agent_spec_format import is_agent_spec_name, spec_stem

    screened = _screened_checkout(source)
    if screened is None:
        return None
    checkout, agents = screened
    try:
        info = os.stat(checkout)
    except (FileNotFoundError, NotADirectoryError):
        return "project removed"
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        return "project removed"
    try:
        with os.scandir(agents) as it:
            entries = [(entry.name, entry.is_file(follow_symlinks=False)) for entry in it]
    except (FileNotFoundError, NotADirectoryError):
        return "project does not declare the agent"
    except OSError:
        return None
    folded = base.casefold()
    for entry_name, regular in entries:
        if not is_agent_spec_name(entry_name):
            continue
        if spec_stem(entry_name).casefold() == folded or not regular:
            return None
        if project_agent_name(agents / entry_name) == base:
            return None
    return "project does not declare the agent"


def _unlink_if_unchanged(candidate: _ReapCandidate) -> bool:
    """Unlink *candidate* only if its path still holds the regular file that was judged."""
    try:
        now = os.lstat(candidate.path)
    except OSError:
        return False
    seen = candidate.seen
    if not stat.S_ISREG(now.st_mode) or (
        now.st_dev,
        now.st_ino,
        now.st_size,
        now.st_mtime_ns,
    ) != (seen.st_dev, seen.st_ino, seen.st_size, seen.st_mtime_ns):
        return False
    try:
        os.unlink(candidate.path)
    except OSError:
        logger.debug("read-only spec reap: could not remove %r", candidate.path.name, exc_info=True)
        return False
    return True

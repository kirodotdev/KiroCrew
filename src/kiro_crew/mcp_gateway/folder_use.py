"""Declared and observed facts about a server's use of the project folder.

Roots keep a name per chat only when every source agrees. A vault reference in
any declaration, an edition listing, or an effective ``not_used`` answer keeps
the usual question and approval path. Aliases join these facts; saved launch
bindings use exact names and only the agent specs in the source directory.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Collection, Mapping

from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS, mcp_entry_is_muted
from kiro_crew.mcp_gateway import hazards
from kiro_crew.mcp_utils import mcp_server_alias

logger = logging.getLogger(__name__)

SOURCE_CREW = "crew"
SOURCE_EDITION = "edition"
SOURCE_LAUNCH = "launch"


def edition_folder_free() -> frozenset[str]:
    """Server names the edition declares folder-free; older editions declare none."""
    from kiro_crew.platform.context import current_context, safe_context_call

    def _read() -> frozenset[str]:
        reader = getattr(current_context().mcp_tooling, "folder_free_mcp_servers", None)
        names = reader() if callable(reader) else ()
        return frozenset(n for n in names if isinstance(n, str) and n)

    return safe_context_call(
        _read,
        fallback_factory=frozenset,
        log_message="folder_free_mcp_servers lookup failed; declaring no server folder-free",
    )


def edition_per_chat(names: Collection[str]) -> frozenset[str]:
    """*names* the edition keeps in each chat (``per_chat_mcp_servers``). BLOCKING.

    A name matches the edition's list by itself or its canonical alias. A name
    the operator lets receive the gateway's ssh-agent socket
    (``ssh_auth_sock_consent.mcp_gateway_backends_granted``, matched by the name or
    its alias, the name gatewayd serves the backend under) is left out: shared, its
    backend still gets the socket. So is a name with a vault reference in any
    declaration, which keeps its gateway routing: only the gateway resolves
    ``secret://``. An older edition, or a hook that fails, keeps none.
    """
    from kiro_crew import ssh_auth_sock_consent
    from kiro_crew.config.paths import kiro_agents_dir, mate_agents_dir
    from kiro_crew.platform.context import current_context, safe_context_call

    def _read() -> frozenset[str]:
        reader = getattr(current_context().mcp_tooling, "per_chat_mcp_servers", None)
        listed = reader() if callable(reader) else ()
        return frozenset(n for n in listed if isinstance(n, str) and n)

    listed: frozenset[str] = safe_context_call(
        _read,
        fallback_factory=frozenset,
        log_message="per_chat_mcp_servers lookup failed; keeping no server per chat",
    )
    if not listed:
        return frozenset()
    kept = frozenset(n for n in names if roots_observed(n, listed))
    if not kept:
        return kept
    vault = read_declarations(kiro_agents_dir(), mate_agents_dir()).vault
    granted = ssh_auth_sock_consent.mcp_gateway_backends_granted()
    return frozenset(
        n
        for n in kept
        if n not in granted and mcp_server_alias(n) not in granted and not roots_observed(n, vault)
    )


def folder_free_source(
    name: str,
    edition: frozenset[str] | None = None,
    stored_answer: str | None = None,
    *,
    asked_roots: bool = False,
    launch_free: bool = False,
) -> str | None:
    """A fact that clears the question; roots or ``uses_cwd`` contradict every other fact.

    *launch_free* (:meth:`FolderDeclarations.launch_free`) is Kiro Crew's own
    reading of the declared launch: no arg or env value names the chat's folder.
    It clears the question so sharing needs no answer, and a server that later
    asks a chat for its roots is still kept per chat.
    """
    if name in KIROCREW_BIN_MCP_SERVERS:
        return SOURCE_CREW
    if stored_answer == "uses_cwd" or asked_roots:
        return None
    if roots_observed(name, edition_folder_free() if edition is None else edition):
        return SOURCE_EDITION
    if launch_free:
        return SOURCE_LAUNCH
    return None


def roots_observed(name: str, observed_names: Collection[str]) -> bool:
    """Whether *name* or its canonical alias matches a recorded name."""
    if name in observed_names:
        return True
    alias = mcp_server_alias(name)
    return any(mcp_server_alias(observed) == alias for observed in observed_names)


def asks_for_roots(observed: Mapping[str, tuple[str, ...]], name: str) -> bool:
    """Whether the hazard ledger holds a roots request by *name* or its alias."""
    return roots_observed(
        name,
        frozenset(n for n, facts in observed.items() if hazards.HAZARD_ROOTS_REQUESTED in facts),
    )


def roots_keeps_per_chat(
    *,
    asked_roots: bool,
    any_vault_declaration: bool,
    edition_listed: bool,
    stored_answer: str | None,
) -> bool:
    """Apply roots only when no source disagrees with keeping this name per chat."""
    return (
        asked_roots
        and not any_vault_declaration
        and not edition_listed
        and stored_answer != "not_used"
    )


def effective_answer(
    name: str, answers: Mapping[str, str], bindings: Mapping[str, str], current_launch: str | None
) -> str | None:
    """Prefer the exact name's valid answer; otherwise consult launch-bound aliases."""
    from kiro_crew.config.integration_sections import effective_cwd_answer

    exact = effective_cwd_answer(answers.get(name), bindings.get(name), current_launch)
    if exact in {"not_used", "uses_cwd"}:
        return exact
    found = {
        effective_cwd_answer(answer, bindings.get(key), current_launch)
        for key, answer in answers.items()
        if roots_observed(name, (key,))
    }
    if "not_used" in found:
        return "not_used"
    if "uses_cwd" in found:
        return "uses_cwd"
    return None


@dataclass
class FolderDeclarations:
    """Value-free facts from the same source fleet for every roots reader."""

    vault: set[str] = field(default_factory=set)
    #: Aliases of servers a crewmate file (agent-writable) declares with a
    #: ``secret://`` env reference: never shared or admitted with no person's look,
    #: since the gateway is the only place the reference is resolved.
    mate_vault: set[str] = field(default_factory=set)
    launches: dict[str, set[str]] = field(default_factory=dict)
    complete: bool = True
    #: Names declared with a command, and those whose args or env name the
    #: chat's folder in some declaration (``change_card_mcp_server.detects_chat_folder``).
    stdio: set[str] = field(default_factory=set)
    folder_named: set[str] = field(default_factory=set)
    #: Names switched off (``disabled: true``) in some declaration.
    disabled: set[str] = field(default_factory=set)
    #: Names some declaration opts into the per-session label
    #: (``agent_sdk.agent_specs.declares_session_label``). A shared backend serves
    #: many chats, so it could carry no chat's label: such a server is never
    #: pooled, whatever the share list says.
    labelled: set[str] = field(default_factory=set)
    #: One digest per declared stdio launch read: the launch (name, command,
    #: args, env, disabled), the file that declares it and the tools the specs'
    #: ``tools`` grant its stub one by one, so a watcher can tell an added,
    #: changed or removed launch, or a changed grant, from an unrelated spec
    #: edit. In memory only.
    launch_digest: set[str] = field(default_factory=set)
    #: Set when a declaration file was read but would not parse: the read stays
    #: usable, but a server missing from it is not proven removed.
    some_unparsed: bool = False

    def folder_users(
        self,
        names: Collection[str],
        edition: frozenset[str],
        answers: Mapping[str, str],
        bindings: Mapping[str, str],
    ) -> frozenset[str]:
        """*names* that some declaration runs on the chat's folder, kept per chat.

        A declared fact (Kiro Crew's own server, the edition's list) or a
        ``not_used`` answer given for the current launch routes it anyway. An
        unreadable source keeps the rewriter's name-wide rule, and the
        declarations that were read still count: a source that could not be read
        never clears a folder signal another one carries.
        """
        return frozenset(
            name
            for name in names
            if roots_observed(name, self.folder_named)
            and name not in KIROCREW_BIN_MCP_SERVERS
            and not roots_observed(name, edition)
            and effective_answer(name, answers, bindings, self.launch(name)) != "not_used"
        )

    def labelled_among(self, names: Collection[str]) -> frozenset[str]:
        """*names* some read declaration opts into the session label, kept per chat.

        A declared contract, not a folder heuristic: no answer, edition listing
        or unreadable source clears it, and the declarations that were read
        still count when another source could not be. A name with a vault
        reference in any declaration keeps its gateway routing instead: the
        per-session element withholds the label from such an entry anyway
        (``acp.session_label``), and left unwrapped it would launch with the
        literal reference.
        """
        return frozenset(
            name
            for name in names
            if roots_observed(name, self.labelled) and not roots_observed(name, self.vault)
        )

    def launch_free(self, name: str) -> bool:
        """Whether every read declaration of *name* runs a command that names no folder."""
        return self.complete and name in self.stdio and name not in self.folder_named

    def launch(self, name: str) -> str | None:
        from kiro_crew.mcp_gateway.launch_approval import serialize_identities

        ids = self.launches.get(name)
        return serialize_identities(ids) if ids else None

    def per_chat(
        self,
        names: Collection[str],
        observed: Collection[str],
        edition: frozenset[str],
        answers: Mapping[str, str],
        bindings: Mapping[str, str],
    ) -> frozenset[str]:
        """One name-wide decision; an unreadable source cannot establish agreement."""
        if not self.complete:
            return frozenset()
        return frozenset(
            name
            for name in names
            if roots_keeps_per_chat(
                asked_roots=roots_observed(name, observed),
                any_vault_declaration=roots_observed(name, self.vault),
                edition_listed=roots_observed(name, edition),
                stored_answer=effective_answer(name, answers, bindings, self.launch(name)),
            )
        )


def _launch_digest(
    source: str, name: str, entry: Mapping[str, Any], granted: Collection[Any] = ()
) -> str:
    import hashlib
    import json

    from kiro_crew.agent_spec_format import without_volatile_mcp_entry_env
    from kiro_crew.mcp_gateway.rewriter_launch import (
        _managed_invocation,
        _resolve_target_command,
        _spec_args,
    )

    def sha(value: Any) -> str:
        text = json.dumps(value, sort_keys=True, default=str)
        return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()

    # ``<name>:<sha256 of the launch>:<sha256 of the declaring file>``, so a
    # watcher can tell WHICH server moved (``auto_share.changed_launch_names``)
    # and whether what it runs changed or only which agents declare it
    # (``auto_share.edited_launch_names``): the same server added to one more
    # agent is a new stub for that agent's chats, not a new launch for the
    # daemon. A hex digest holds no colon; a server name may.
    # The file's part also holds *granted* (:func:`_per_tool_grants`), the
    # ``--granted-tools`` the overlay writes on this stub, so a ``tools`` edit
    # reads as an overlay change, not a new launch.
    # The launch leaves out the VALUE of a per-launch env nonce
    # (``agent_spec_format.volatile_env_keys``), as the MCP source-file digest
    # does: a launcher re-stamps it into every agent spec on each launch, and a
    # nonce is not a grant. The key, every other env value, the command, the
    # args and ``disabled`` still count.
    stable = without_volatile_mcp_entry_env(entry)
    command, args, env = stable.get("command"), _spec_args(stable), stable.get("env")
    managed = _managed_invocation(name) if name in KIROCREW_BIN_MCP_SERVERS else None
    if isinstance(managed, dict) and managed.get("command"):
        # A reserved name launches the managed invocation, never the declared one
        # (``rewriter_launch._repair_control_plane_entry``), so a hand-written
        # ``command`` for ``kirocrew-core`` is not a new launch for the daemon.
        # Its env counts only as far as the rewriter's ownership rule
        # (``_owned_control_plane_env``) lets it reach the launch.
        command, args = str(managed["command"]), _spec_args(managed)
        env = _owned_env_quietly(env)
    elif isinstance(command, str) and command:
        # The command as the rewriter resolves it, which is what the daemon runs
        # and what the launch approval records (``rewriter_spec``): a bare name
        # and the absolute path it resolves to are one launch, so a tool that
        # rewrites one spelling into the other restarts nothing. A command that
        # resolves nowhere keeps its written spelling.
        pairs = env if isinstance(env, dict) else {}
        command = _resolve_target_command(command, pairs, None) or command
    # No args and an empty list launch the same argv, as do no env and an empty one.
    launch = [name, command, args, env or {}, stable.get("disabled")]
    return f"{name}:{sha(launch)}:{sha([source, list(granted)])}"


def _per_tool_grants(name: str, tools_by_file: Mapping[str, Any]) -> list[list[Any]]:
    """``[file, tools]`` for each file whose ``tools`` grants *name*'s stub one tool at a time.

    What ``rewriter_spec._build_stub_entry`` writes on that stub as
    ``--granted-tools``; Kiro Crew's own servers carry none.
    """
    from kiro_crew.agent_sdk.mcp_refs import per_tool_grants

    if name in KIROCREW_BIN_MCP_SERVERS:
        return []
    grants = ((path, per_tool_grants(tools, name)) for path, tools in tools_by_file.items())
    return sorted([path, sorted(tools)] for path, tools in grants if tools is not None)


def _owned_env_quietly(env: Any) -> dict[str, str]:
    """What ``rewriter_launch._owned_control_plane_env`` keeps of *env*, without its warnings.

    The digest runs on every declarations read, so the rewriter's per-drop
    warnings would repeat on each poll. A key this keeps that the rewriter
    drops costs a needless restart; the reverse would miss a real one, which
    ``test_the_reserved_digest_env_is_the_one_the_rewriter_launches`` pins.
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew.env import _SPEC_ENV_DENIED_PREFIXES, _SPEC_ENV_RESERVED_PREFIXES

    if not isinstance(env, dict):
        return {}
    prefixes = (*_SPEC_ENV_DENIED_PREFIXES, *_SPEC_ENV_RESERVED_PREFIXES)
    keys = agent_mod._HOME_DERIVING_ENV_KEYS | agent_mod._LAUNCHER_EXEC_ENV_KEYS
    return {
        k: v
        for k, v in env.items()
        if isinstance(k, str)
        and isinstance(v, str)
        and not k.upper().startswith(prefixes)
        and k.upper() not in keys
    }


#: ``ERROR_SHARING_VIOLATION`` and ``ERROR_LOCK_VIOLATION``: Windows refuses an open
#: while another process holds the file for a replace.
_SHARING_VIOLATIONS = (32, 33)


def read_declarations(source_dir: Path, mate_source_dir: Path | None = None) -> FolderDeclarations:
    """Read agent, settings and admitted crewmate declarations. BLOCKING, values discarded."""
    from kiro_crew.agent_discovery import read_agent_spec_strict
    from kiro_crew.agent_sdk.agent_specs import declares_session_label
    from kiro_crew.agent_spec_format import iter_agent_spec_files_strict
    from kiro_crew.change_card_mcp_server import detects_chat_folder
    from kiro_crew.gate_walk import one_walk
    from kiro_crew.mcp_file_save import HalfSaved, read_mcp_text
    from kiro_crew.mcp_gateway.hashing import hash_command
    from kiro_crew.mcp_gateway.mate_overlays import list_mate_sources, with_conductor_source
    from kiro_crew.mcp_gateway.secret_uri import secret_reference_keys
    from kiro_crew.mcp_provenance import is_missing_mute, is_withheld_mute
    from kiro_crew.user_json import loads_user_json

    facts = FolderDeclarations()
    # Each spec's ``tools``: a spec's own server is granted from its own, and a
    # settings server, injected into every spec under its alias, from each spec's.
    spec_tools: dict[str, Any] = {}

    def collect(
        spec: Any, *, source: str, binding: bool = False, mate: bool = False, injected: bool = False
    ) -> None:
        if isinstance(spec, dict) and not (binding or injected):
            spec_tools[source] = spec.get("tools")
        servers = spec.get("mcpServers") if isinstance(spec, dict) else None
        if not isinstance(servers, dict):
            return
        for name, entry in servers.items():
            # The rebuild's missing-program mute: nothing launches it, so it neither
            # nominates, vetoes nor re-keys a share; its program's return lifts it.
            if not isinstance(entry, dict) or is_missing_mute(entry):
                continue
            if not binding:
                if secret_reference_keys(entry.get("env")):
                    facts.vault.add(mcp_server_alias(name))
                    if mate:
                        facts.mate_vault.update((name, mcp_server_alias(name)))
                if entry.get("command"):
                    facts.stdio.add(name)
                    granted = (
                        _per_tool_grants(mcp_server_alias(name), spec_tools)
                        if injected
                        else _per_tool_grants(name, {source: spec.get("tools")})
                    )
                    facts.launch_digest.add(_launch_digest(source, name, entry, granted))
                    if detects_chat_folder(name, entry):
                        facts.folder_named.add(name)
                    if declares_session_label(entry):
                        facts.labelled.add(name)
                # The rebuild's own withhold of an unrouted ``secret://`` server
                # is not the owner's off: routing is what lifts it.
                if mcp_entry_is_muted(entry) and not is_withheld_mute(entry):
                    facts.disabled.add(name)
                continue
            command, args = entry.get("command"), entry.get("args")
            if isinstance(command, str) and command:
                argv = [str(a) for a in args] if isinstance(args, list) else []
                facts.launches.setdefault(name, set()).add(hash_command(command, argv))

    with one_walk():
        try:
            try:
                agent_paths = iter_agent_spec_files_strict(source_dir)
            except FileNotFoundError:
                agent_paths = []
            paths = with_conductor_source(list(agent_paths), mate_source_dir)
            if mate_source_dir is not None:
                mates = list_mate_sources(mate_source_dir)
                facts.complete = mates.complete
                paths.extend(mates.files)
            # Each file is read once, and both passes take that read.
            read: dict[Path, Any] = {}

            def spec_of(path: Path) -> Any:
                if path not in read:
                    try:
                        read[path] = read_agent_spec_strict(
                            path, operation="mcp_folder_facts", source="unknown"
                        )
                    except (OSError, ValueError) as exc:
                        read[path] = exc
                found = read[path]
                if isinstance(found, (OSError, ValueError)):
                    raise found
                return found

            for sources, binding in ((agent_paths, True), (paths, False)):
                for path in sources:
                    try:
                        collect(
                            spec_of(path),
                            source=str(path),
                            binding=binding,
                            mate=mate_source_dir is not None
                            and Path(path).is_relative_to(mate_source_dir),
                        )
                    except (OSError, ValueError) as exc:
                        # The rewriter and the row scan skip an invalid or unreadable
                        # spec too, so one bad file leaves every other launch readable.
                        # A Windows sharing violation (another writer replacing the file
                        # this moment) is not a spec that declares nothing: the read is
                        # incomplete, so a server it holds is not taken for removed
                        # (``auto_share.stale_on``) and the next look reads it again.
                        if getattr(exc, "winerror", None) in _SHARING_VIOLATIONS:
                            facts.complete = False
                        # A file that would not parse may still declare a server once
                        # it is fixed, so nothing it held is taken for removed either.
                        facts.some_unparsed = True
                        continue
            settings = source_dir.parent / "settings" / "mcp.json"
            try:
                collect(
                    loads_user_json(read_mcp_text(settings)),
                    source=str(settings),
                    injected=True,
                )
            except FileNotFoundError:
                pass
            except HalfSaved:
                facts.complete = False
            except ValueError:
                # Invalid settings inject no servers, as in the rewriter.
                facts.some_unparsed = True
        except OSError:
            facts.complete = False
            logger.warning("MCP folder facts could not read every source; keeping normal approvals")
    return facts


def roots_requesting(socket_path: str | Path = "") -> frozenset[str]:
    """Every name the gateway saw ask for roots. BLOCKING file read."""
    from kiro_crew.mcp_gateway.rewriter_overlay import records_dir

    try:
        observed = hazards.load_ledger(records_dir(socket_path)).as_dict()
    except OSError:
        return frozenset()
    return frozenset(n for n, facts in observed.items() if hazards.HAZARD_ROOTS_REQUESTED in facts)


def mate_vault_stems() -> set[str]:
    """Approval stems of servers a crewmate file declares with a ``secret://`` reference.

    The gateway start's pass leaves them out of its own admission
    (``LaunchApprovals.auto_withheld``). BLOCKING: one read of the declarations.
    shortcut: a second scan beside the rewriter's own; fold it into the rewrite
    pass if the gateway start's pre-bind time needs it.
    """
    from kiro_crew.config.paths import kiro_agents_dir, mate_agents_dir
    from kiro_crew.mcp_gateway.launch_approval import target_stem

    names = read_declarations(kiro_agents_dir(), mate_agents_dir()).mate_vault
    return {target_stem(n) for n in names}


def withhold_vault_launches(approvals: Any, spec: Any) -> None:
    """Add *spec*'s ``secret://`` servers to ``approvals.auto_withheld``, from the content rewritten.

    The rewrite pass calls it for each crewmate-folder spec just before it admits
    that spec's launches, so the check reads the same content the admission does:
    :func:`mate_vault_stems` reads the folder once before the pass, and a file
    rewritten in between must not get a vault launch admitted by itself.
    """
    from kiro_crew.mcp_gateway.launch_approval import target_stem
    from kiro_crew.mcp_gateway.secret_uri import secret_reference_keys

    servers = spec.get("mcpServers") if isinstance(spec, dict) else None
    if approvals is None or not isinstance(servers, dict):
        return
    for name, entry in servers.items():
        if isinstance(entry, dict) and secret_reference_keys(entry.get("env")):
            approvals.auto_withheld.update({target_stem(name), target_stem(mcp_server_alias(name))})

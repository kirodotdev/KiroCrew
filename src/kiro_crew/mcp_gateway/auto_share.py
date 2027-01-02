"""Share every stdio MCP server by default, at gateway start.

With sharing on (``mcp_gateway.enabled``, the default), each declared stdio
server that nobody has decided about is stubbed: the gateway start records
``stub_overrides[name] = true`` in config, so the MCP Servers page shows the
real state and the person can turn the server off there. A person's off is
stored as ``false`` (``mcp_gateway_stubs._record_stub_decisions`` always stores
an off), and any stored decision, on or off, is never touched here, so an off
survives every restart. Turning sharing off skips this pass entirely.

The candidates are read from the same declaration fleet the rewriter wraps
(``folder_use.read_declarations``: every agent spec, the admitted crewmates and
the global settings file). An off (and a folder answer) is matched by the
server's canonical alias as well as its exact name, so an off saved under one
spelling holds for the other; an on covers only its own spelling, since the
rewriter routes by exact name and another declared spelling needs its own. The whole decision is taken again inside the config lock,
from the document as it stands then and the ``config.local.json`` overlay, so
a global off or a folder answer saved meanwhile wins.

Left per chat, with no step for the person:

* a server disabled in any declaration (never spawned: probing and running it
  are what consent gates);
* a never-pooled server (``rewriter_spec.is_unpoolable``);
* Kiro Crew's own ``kirocrew-*`` servers, which follow their own roster;
* a server one of whose declarations names the chat's folder in an arg or env
  value (``.``, a relative path, a folder placeholder:
  ``change_card_mcp_server.detects_chat_folder``), since a shared backend runs
  in one fixed folder;
* a server answered ``uses_cwd``, which the stub resolver already drops;
* a server a crewmate file declares with a ``secret://`` env reference
  (``FolderDeclarations.mate_vault``); the gateway start does not admit its
  launch either (``LaunchApprovals.auto_withheld``);
* a server that opted into the per-session label (``x-kirocrew-session-label``,
  ``FolderDeclarations.labelled_among``): a shared backend could carry no chat's
  label, so the rewriter keeps it per chat too, whatever this pass recorded
  before the opt-in was declared; one with a vault reference keeps its usual
  routing, since the label is withheld from such an entry anyway;
* a server the edition keeps in each chat (``folder_use.edition_per_chat``):
  the rewriter keeps it per chat too, whatever this pass recorded before; one
  with a vault reference keeps its usual routing, as with the label;
* every server, when one declaration source could not be read.

A server that asks a chat for its roots is kept per chat by the rewriter
(``folder_use.roots_keeps_per_chat``), whatever this pass recorded.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Collection, Mapping

logger = logging.getLogger(__name__)


def _aliases(names: Collection[str]) -> set[str]:
    from kiro_crew.mcp_utils import mcp_server_alias

    return {n for n in names if isinstance(n, str)} | {
        mcp_server_alias(n) for n in names if isinstance(n, str)
    }


def candidates(
    declarations: Any, gateway: Any, per_chat: Collection[str] = frozenset()
) -> list[str]:
    """Names in *declarations* this pass would stub, given an ``McpGatewayConfig``. Pure.

    *declarations* is a ``folder_use.FolderDeclarations``; nothing is picked
    when it is incomplete. *per_chat* is ``folder_use.edition_per_chat`` over
    the declared names.
    """
    from kiro_crew.mcp_gateway.rewriter_spec import is_unpoolable
    from kiro_crew.mcp_utils import mcp_server_alias

    if not gateway.enabled or not declarations.complete:
        return []
    # An off, or a folder answer, holds for every spelling of the server. An on
    # covers only its own spelling: the rewriter routes by exact name, so another
    # declared spelling needs its own decision or it would never be shared.
    off = _aliases(
        [
            *(n for n, on in gateway.stub_overrides.items() if on is not True),
            *gateway.cwd_use,
        ]
    )
    on = {n for n, v in gateway.stub_overrides.items() if v is True} | set(gateway.stub_servers)
    # A crewmate file can be written by a session; a ``secret://`` reference in it
    # is resolved only by the gateway, so sharing it would hand the session's own
    # launch a vault secret with no person's look. It stays per chat, where the
    # reference refuses to start.
    kept = _aliases(
        [
            *declarations.folder_named,
            *declarations.disabled,
            *declarations.mate_vault,
        ]
    )
    # A server that opted into the per-session label is never pooled: the label
    # is baked into the process at start, and a shared backend serves many chats.
    # One predicate with the rewriter's census, so the two cannot drift apart.
    labelled = declarations.labelled_among(declarations.stdio)
    return sorted(
        name
        for name in declarations.stdio
        if name not in on
        and name not in labelled
        and name not in per_chat
        and not ({name, mcp_server_alias(name)} & (off | kept))
        and not is_unpoolable(name)
        # Kiro Crew's own servers follow their roster and leader
        # (``config.integration_sections.MANAGED_STUB_FOLLOWERS``); the opt-in
        # ones (``kirocrew-computer``, ``kirocrew-secrets``) stay a choice.
        and not mcp_server_alias(name).startswith("kirocrew-")
    )


def stale_on(declarations: Any, overrides: Mapping[str, Any], gateway: Any) -> list[str]:
    """Names *overrides* turns on that no read declaration carries any more. Pure.

    Their entry only makes the share list name a server that does not exist, so
    the locked pass drops it, but only where :func:`candidates` would share the
    server again once it is re-added: a name on the roster (``stub_roster``),
    one with a folder answer (``cwd_use``) or a ``kirocrew-*`` opt-in keeps its
    entry, since a dropped one would never come back. An off is kept: it is the
    person's choice for that name. Nothing is picked when a declaration source
    could not be read or would not parse.
    """
    from kiro_crew.mcp_utils import mcp_server_alias

    if not declarations.complete or declarations.some_unparsed:
        return []
    declared = _aliases(declarations.stdio)
    kept = _aliases([*gateway.stub_roster, *gateway.cwd_use])
    return sorted(
        name
        for name, on in overrides.items()
        if on is True
        and not ({name} | _aliases([name])) & (declared | kept)
        and not mcp_server_alias(name).startswith("kirocrew-")
    )


def _declaration_paths() -> list[Any]:
    """The files the declaration watch looks at.

    The crewmate folder is left out: a session can write it, and an edit there
    would otherwise restart the broker and reset every chat on each poll. A
    crewmate's servers are picked up at the next gateway start, as on main.
    """
    from kiro_crew.config.paths import kiro_agents_dir

    agents = kiro_agents_dir()
    paths: list[Any] = [agents.parent / "settings" / "mcp.json"]
    try:
        paths.extend(sorted(p for p in agents.iterdir() if p.is_file()))
    except OSError:
        pass
    return paths


def declaration_files_stat() -> tuple[tuple[str, int, int], ...] | None:
    """``(path, mtime_ns, size)`` of every declaration file, as a cheap change gate. BLOCKING.

    ``None`` means there is no declaration source to watch, which ends the watch.
    """
    out: list[tuple[str, int, int]] = []
    for path in _declaration_paths():
        try:
            st = path.stat()
        except OSError:
            continue
        out.append((str(path), st.st_mtime_ns, st.st_size))
    return tuple(out)


def mcp_sources_fingerprint() -> tuple[tuple[str, bytes | None], ...]:
    """The MCP files the agent spec is built from, as they are on disk now. BLOCKING.

    ``~/.kiro/crew/mcp.json`` and kiro-cli's ``~/.kiro/settings/mcp.json``
    (``agent.user_mcp_files``): a hand edit there reaches the agent spec the
    rewriter wraps only through a rebuild. Each file's digest is the one the
    session start compares (``agent_spec_format.mcp_file_digest``), so a
    per-launch env nonce re-stamped into one of these files is not an edit here
    either.
    """
    from kiro_crew.agent import user_mcp_files
    from kiro_crew.agent_spec_format import mcp_file_digest

    answer: list[tuple[str, bytes | None]] = []
    for path in user_mcp_files():
        try:
            digest: bytes | None = mcp_file_digest(path.read_bytes())
        except OSError:
            digest = None
        answer.append((str(path), digest))
    return tuple(answer)


def refresh_agent_specs() -> bool:
    """Rebuild the agent specs from their MCP sources, as the gateway start does. BLOCKING.

    Returns whether the rebuild ran to the end, so a watcher retries one that
    failed (a full disk, say) instead of taking the source edit as consumed.
    """
    # Deferred: ``agent`` imports the gateway package.
    from kiro_crew.agent import rebuild_agent_config_reporting

    try:
        # ``wrote`` is False when the existing spec could not be read or the
        # shared-home guard refused the write: nothing was rebuilt either way.
        _path, wrote = rebuild_agent_config_reporting()
    except Exception:  # noqa: BLE001 -- the previous specs stay; the next poll retries
        logger.warning("mcp auto-share: agent config rebuild failed; retrying", exc_info=True)
        return False
    return wrote


def refresh_worker_mirror(reason: str) -> bool:
    """Re-derive ``kirocrew-worker.json`` when ``kirocrew.json`` moved past it. BLOCKING.

    The worker spec copies the MCP servers of ``kirocrew.json``. A writer of that file
    that does not re-derive the copy (an app's server registration) leaves the old launch
    in it until the first worker spawn. The check is that spawn's
    (``_derived_spec_matches_default``), so a current copy is not written, and a default
    it cannot read is the spawn's to refuse. Returns whether it re-derived; never raises.
    """
    # Deferred: ``agent`` imports the gateway package.
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_files import WORKER_AGENT_FILENAME

    try:
        if agent_mod._derived_spec_matches_default(WORKER_AGENT_FILENAME.removesuffix(".json")):
            return False
    except Exception:  # noqa: BLE001 -- neither a boot nor a poll may end on this check
        logger.debug("the worker spec could not be checked", exc_info=True)
        return False
    return agent_mod.rederive_worker_agent(reason)


def declared_launches() -> frozenset[str] | None:
    """Digests of every stdio launch the watch follows, or ``None`` when a source was unreadable.

    The agent specs and the settings file only (``_declaration_paths``). BLOCKING.
    """
    from kiro_crew.config.paths import kiro_agents_dir
    from kiro_crew.mcp_gateway.folder_use import read_declarations

    facts = read_declarations(kiro_agents_dir())
    return frozenset(facts.launch_digest) if facts.complete else None


def changed_launch_names(
    before: frozenset[str] | None, after: frozenset[str] | None
) -> frozenset[str]:
    """Server names whose declared launches differ between two :func:`declared_launches` reads.

    A read that was not complete (``None``) proves nothing moved, so it names none. Pure.
    """
    if before is None or after is None:
        return frozenset()
    return frozenset(digest.rsplit(":", 2)[0] for digest in before ^ after)


def edited_launch_names(
    before: frozenset[str] | None, after: frozenset[str] | None
) -> frozenset[str]:
    """The names among :func:`changed_launch_names` whose launch itself differs.

    A name it leaves out moved only between declaring files, or had the tools a
    spec grants it one by one changed: every launch it has after was already
    declared before, by some file, and none was dropped. The daemon holds that
    launch already, so only the agents' overlays are stale.
    A read that was not complete (``None``) names none. Pure.
    """
    if before is None or after is None:
        return frozenset()

    def launches(digests: frozenset[str]) -> set[str]:
        return {digest.rsplit(":", 1)[0] for digest in digests}

    return frozenset(pair.rsplit(":", 1)[0] for pair in launches(before) ^ launches(after))


def app_servers_kept_alive(stubs: Collection[str]) -> frozenset[str]:
    """Names in *stubs* an installed, enabled app mounts in the agent spec. BLOCKING.

    Every chat mounts an enabled app's servers, so a chat that starts after the
    shared backend idled out waits for it to start again before its first turn.
    The broker keeps these backends for its run, as it does the servers named in
    ``mcp_gateway.keep_alive_servers``. Ownership is the app-source stamp
    (``agent._app_owned_mcp_server_apps``), so a user's own server keeps the idle
    drain whatever it is called. A switched-off or removed app leaves the shared
    set, and the broker change that follows drops its backend. An unreadable
    spec keeps nothing alive.
    """
    from kiro_crew.agent import AGENT_FILENAME, _app_owned_mcp_server_apps, kiro_agents_dir_path
    from kiro_crew.agent_discovery import _read_agent_spec

    spec = _read_agent_spec(
        kiro_agents_dir_path() / AGENT_FILENAME,
        operation="mcp_app_keep_alive",
        source="unknown",
    )
    servers = spec.get("mcpServers") if isinstance(spec, dict) else None
    if not isinstance(servers, dict):
        return frozenset()
    return frozenset(_app_owned_mcp_server_apps(servers)) & frozenset(stubs)


def servers_kept_alive(cfg_gw: Any, stubs: Collection[str]) -> tuple[str, ...]:
    """The servers whose idle backend the daemon keeps: the operator's list
    (``keep_alive_servers``), then those an enabled app mounts in every chat. BLOCKING."""
    try:
        app_kept = app_servers_kept_alive(stubs)
    except Exception:  # noqa: BLE001 -- an app's server then idles out as any other
        logger.warning("mcp gateway: could not read which servers apps mount", exc_info=True)
        app_kept = frozenset()
    return (*cfg_gw.keep_alive_servers, *sorted(app_kept - set(cfg_gw.keep_alive_servers)))


def _overlay_section() -> dict:
    """``mcp_gateway`` from ``config.local.json``, read as the loader reads it, or ``{}``."""
    from kiro_crew.config.loader import config_local_path, read_endorsed_config_text

    try:
        raw = json.loads(read_endorsed_config_text(config_local_path()))
    except (OSError, ValueError):
        return {}
    section = raw.get("mcp_gateway") if isinstance(raw, dict) else None
    return section if isinstance(section, dict) else {}


class CensusIncomplete(RuntimeError):
    """A declaration source could not be read, so no auto-share decision was taken."""


def share_declared_servers() -> list[str]:
    """Record a stub for every undecided stdio server and drop stale ones. BLOCKING.

    Returns the names whose entry changed (added or dropped), sorted.

    A failure leaves config as it was (those servers run per chat) and raises,
    so the caller can tell it from a pass with nothing to do and run it again.
    """
    from kiro_crew.config.loader import KiroCrewConfig, update_config_locked
    from kiro_crew.config.paths import kiro_agents_dir, mate_agents_dir
    from kiro_crew.config.resolution import _deep_merge
    from kiro_crew.config.section_builders import _build_mcp_gateway_config
    from kiro_crew.mcp_gateway.folder_use import edition_per_chat, read_declarations

    added: list[str] = []
    # A cheap first read, so a start with nothing to share takes no lock.
    if not KiroCrewConfig.load().mcp_gateway.enabled:
        return []
    declarations = read_declarations(kiro_agents_dir(), mate_agents_dir())
    if not declarations.complete:
        # Not a pass with nothing to do: a source could not be read (a Windows
        # sharing violation, say), so the caller keeps the pass pending.
        raise CensusIncomplete("an MCP declaration source could not be read")
    overlay = _overlay_section()
    per_chat = edition_per_chat(declarations.stdio)
    # Steady state (every server decided, none gone) takes no config lock
    # and writes nothing; the locked pass below decides again before it writes.
    current = KiroCrewConfig.load().mcp_gateway
    if not candidates(declarations, current, per_chat) and not stale_on(
        declarations, current.stub_overrides, current
    ):
        return []

    def _mutate(data: dict) -> dict | None:
        section = data.setdefault("mcp_gateway", {})
        if not isinstance(section, dict):
            return None
        # Decided again on the locked document: a global off, a decision or a
        # folder answer saved since the first read wins.
        gateway = _build_mcp_gateway_config(_deep_merge(section, overlay), data)
        overrides = section.get("stub_overrides")
        overrides = dict(overrides) if isinstance(overrides, dict) else {}
        fresh = candidates(declarations, gateway, per_chat)
        gone = stale_on(declarations, overrides, gateway)
        if not fresh and not gone:
            return None
        overrides.update({name: True for name in fresh})
        for name in gone:
            overrides.pop(name, None)
        if overrides:
            section["stub_overrides"] = {n: overrides[n] for n in sorted(overrides)}
        else:
            section.pop("stub_overrides", None)
        added.extend(sorted({*fresh, *gone}))
        return data

    update_config_locked(mutate=_mutate)
    if added:
        logger.info(
            "mcp auto-share: sharing %s (turn one off on the MCP Servers page)",
            ", ".join(added),
        )
    return added

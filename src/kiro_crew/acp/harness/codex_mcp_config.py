"""What a Codex session reads from ``config.toml`` files about MCP servers.

The user's own ``$CODEX_HOME/config.toml``, a checkout's held ``.codex/config.toml``
layers, and the ``enabled = false`` entries and left-out session servers both lead to.
Split from ``codex.py`` by responsibility; ``codex.py`` keeps the import path callers use.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from kiro_crew.acp.harness import codex_key_scan
from kiro_crew.acp.harness.codex_project_layers import (
    _codex_loaded_project_layers,
    _codex_project_config_files,
    _codex_trust_key,
    _held_left_out_names,
    _record_held_left_out,
)
from kiro_crew.acp.types import ACP_BACKEND_CODEX
from kiro_crew.agent_sdk import codex_transcripts, project_config_gate
from kiro_crew.atomic_write import read_bytes_with_retry
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
from kiro_crew.providers.mirrors.codex import codex_name

logger = logging.getLogger("kiro_crew.acp.harness.codex")

#: Inert transport values for a disable entry. codex parses every
#: ``mcp_servers`` entry with ``TryFrom<RawMcpServerConfig>``, which needs exactly
#: one of ``command`` (stdio) or ``url`` (streamable HTTP) and fails the whole
#: ``thread/start`` with ``invalid transport`` otherwise. codex re-reads
#: ``config.toml`` on every ``thread/start`` while ``CODEX_CONFIG`` is fixed for
#: the adapter's lifetime, so a server removed or renamed after the spawn leaves
#: the override standing alone. Carrying the transport key the server had at spawn
#: keeps that orphan a valid, disabled entry. Over a live entry it only replaces
#: the command or URL of a server that ``enabled = false`` stops codex starting.
_DISABLED_STDIO_COMMAND = "true"
_DISABLED_HTTP_URL = "http://127.0.0.1/"

#: The ``config.toml`` files already logged as skipped: the read runs on every
#: helper spawn, and one line per file per process is enough to trace it.
_SKIPPED_CONFIG_LOGGED: set[Path] = set()


def _log_skipped_config(config_file: Path, reason: str, exc: Exception) -> None:
    """Warn once per process that *config_file* was skipped; never its path or content."""
    if config_file in _SKIPPED_CONFIG_LOGGED:
        return
    _SKIPPED_CONFIG_LOGGED.add(config_file)
    logger.warning(
        "codex helper: config.toml skipped; reason=%s error=%s", reason, type(exc).__name__
    )


def _scanned_disable_overrides(text: str) -> dict[str, dict[str, Any]]:
    """One disable entry for every name unparsed *text* may define
    (:func:`~kiro_crew.acp.harness.codex_key_scan.server_transports`), carrying the
    transport key that name looks to use."""
    return {
        name: (
            {"enabled": False, "url": _DISABLED_HTTP_URL}
            if transport == "url"
            else {"enabled": False, "command": _DISABLED_STDIO_COMMAND}
        )
        for name, transport in codex_key_scan.server_transports(text).items()
    }


def _read_codex_config(config_file: Path) -> dict[str, Any]:
    """One parsed ``config.toml``, or ``{}``.

    Parsed with stdlib ``tomllib``, in file order. A missing, unreadable or
    malformed file yields ``{}``; an unreadable or malformed one is also logged
    once (:func:`_log_skipped_config`). Nesting too deep for the parser counts
    as malformed, so a project file a cloned repository ships cannot fail the
    spawn that reads it.

    Decoded as ``utf-8-sig``, since codex accepts a file saved with a UTF-8
    BOM (PowerShell 5.1's ``Out-File -Encoding utf8`` writes one) and a kept
    U+FEFF would fail the parse; read through :func:`read_bytes_with_retry`,
    so a Windows sharing violation while another process holds the file is
    retried within that function's bounded budget (``_REPLACE_MAX_ATTEMPTS``
    attempts, ``_REPLACE_BACKOFF_SECONDS`` apart) before the file counts as
    unreadable. Blocking file I/O: call it through ``asyncio.to_thread``.
    """
    try:
        if not config_file.is_file():
            return {}
        text = read_bytes_with_retry(config_file).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        _log_skipped_config(config_file, "undecodable", exc)
        return {}
    except OSError as exc:
        _log_skipped_config(config_file, "unreadable", exc)
        return {}
    try:
        return tomllib.loads(text)
    except (tomllib.TOMLDecodeError, RecursionError) as exc:
        _log_skipped_config(config_file, "toml_invalid", exc)
        return {}


def _codex_mcp_tables(config: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The ``mcp_servers`` tables of one parsed config, by name, in file order; an
    entry that is not a table is left out."""
    servers = config.get("mcp_servers", {})
    if not isinstance(servers, dict):
        return {}
    return {name: entry for name, entry in servers.items() if isinstance(entry, dict)}


def _read_codex_mcp_servers(config_file: Path) -> dict[str, dict[str, Any]]:
    """The ``mcp_servers`` tables of one ``config.toml``, by name, or ``{}``.

    Read through :func:`_read_codex_config`. Blocking file I/O: call it through
    ``asyncio.to_thread``.
    """
    return _codex_mcp_tables(_read_codex_config(config_file))


def _read_codex_mcp_disable_overrides(
    config_file: Path, *, keep_transportless: bool = False
) -> dict[str, dict[str, Any]]:
    """Return one ``enabled = false`` entry per ``mcp_servers`` server, or ``{}``.

    Each entry also carries a placeholder for the transport key the server
    uses (``command`` or ``url``), so it still parses if the server is gone
    from ``config.toml`` by the time codex reads it. A server with neither key
    is left out (codex rejects it alone), unless *keep_transportless*: a held
    project layer's such entry adds keys to the session element of that name, which
    is then not mounted, so it gets a placeholder too. A missing or
    unreadable file yields ``{}``. A file stdlib ``tomllib`` cannot parse, or whose
    ``mcp_servers`` is not a table of tables, fails closed: every name it may define
    gets a disable entry (:func:`_scanned_disable_overrides`). Blocking file I/O:
    call it through ``asyncio.to_thread``.
    """
    text = codex_key_scan.read_config_text(
        config_file, functools.partial(_log_skipped_config, config_file)
    )
    if text is None:
        return {}
    servers: Any = None
    with contextlib.suppress(tomllib.TOMLDecodeError, RecursionError):
        servers = tomllib.loads(text).get("mcp_servers", {})
    if not isinstance(servers, dict) or not all(isinstance(e, dict) for e in servers.values()):
        # Not a file stdlib TOML reads (codex reads TOML 1.1), or a table it cannot
        # list: every name the file may define is disabled, so none starts unasked.
        return _scanned_disable_overrides(text)
    overrides: dict[str, dict[str, Any]] = {}
    for name, entry in servers.items():
        if "command" in entry:
            overrides[name] = {"enabled": False, "command": _DISABLED_STDIO_COMMAND}
        elif "url" in entry:
            overrides[name] = {"enabled": False, "url": _DISABLED_HTTP_URL}
        elif keep_transportless:
            overrides[name] = {"enabled": False, "command": _DISABLED_STDIO_COMMAND}
    return overrides


def _read_codex_helper_disable_overrides(
    codex_home: Path, work_dir: str | Path | None
) -> dict[str, dict[str, Any]]:
    """:func:`_read_codex_mcp_disable_overrides` over the user and project layers.

    The user ``config.toml`` first, then each project layer; a name the user's file
    defines keeps the user's transport (:func:`_keep_user_transport`).
    Blocking: call it through ``asyncio.to_thread``.
    """
    user_entries = _read_codex_mcp_disable_overrides(codex_home / "config.toml")
    overrides = dict(user_entries)
    for config_file in _codex_project_config_files(work_dir):
        overrides.update(_read_codex_mcp_disable_overrides(config_file))
    return _keep_user_transport(overrides, user_entries)


def _keep_user_transport(
    overrides: Mapping[str, dict[str, Any]], user_entries: Mapping[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """*overrides*, a name the user's ``config.toml`` defines carrying the user's
    transport: codex merges the two entries key by key, and an entry with both
    ``command`` and ``url`` fails the whole session."""
    return {name: user_entries.get(name, entry) for name, entry in overrides.items()}


def _codex_held_layers(codex_home: Path, work_dir: str | Path | None) -> list[Path]:
    """The project layers codex loads for *work_dir* (:func:`_codex_loaded_project_layers`)
    but the user's own file; an unparsable user file counts every layer. Blocking."""
    if work_dir is None:
        return []
    user_file = codex_home / "config.toml"
    user_key = _codex_trust_key(user_file)
    user_text = codex_key_scan.read_config_text(user_file)
    user_config: dict[str, Any] | None = {}
    if user_text is not None:
        try:
            user_config = tomllib.loads(user_text)
        except (tomllib.TOMLDecodeError, RecursionError):
            user_config = None
    return [
        config_file
        for config_file in _codex_loaded_project_layers(
            user_config, _codex_project_config_files(work_dir)
        )
        if _codex_trust_key(config_file) != user_key
    ]


def _codex_held_project_overrides(
    codex_home: Path, work_dir: str | Path | None
) -> dict[str, dict[str, Any]]:
    """Disable entries for the project layers' ``mcp_servers`` while the folder is held.

    A cloned repo's ``.codex/config.toml`` names programs codex starts as MCP servers
    when a session opens. Until the owner turns the folder on for Codex (the same
    per-folder, digest-bound yes opencode and MiMo Code use,
    :func:`~kiro_crew.agent_sdk.project_config_gate.project_config_held`), each server
    of a project layer codex loads gets an ``enabled = false`` entry. The user's own
    ``config.toml`` is never a project layer here, so its servers keep loading; a
    project entry that reuses a user server's name is held too, since codex would run
    the project's command under it. A layer stdlib TOML cannot read (codex also reads
    TOML 1.1) is held by every name it may define, so a user server whose name it
    spells is off in that folder until the yes; the yes binds to the file's bytes, so
    it covers such a file too. A name the user's file defines carries the user's
    transport, so codex never sees both (:func:`_keep_user_transport`). ``{}`` when
    nothing is held. A failed consent read holds. Blocking file I/O.

    shortcut: built once per process for the spawn's *work_dir*, while codex re-reads
    the files on each ``thread/start``; a server added after the spawn, or a session
    on this process in another folder, is not covered until the runtime respawns.
    """
    overrides: dict[str, dict[str, Any]] = {}
    for config_file in _codex_held_layers(codex_home, work_dir):
        with_transport = _read_codex_mcp_disable_overrides(config_file)
        for name, entry in _read_codex_mcp_disable_overrides(
            config_file, keep_transportless=True
        ).items():
            # A layer that only adds keys to a server an outer layer defines keeps that
            # layer's transport: codex merges them into one entry.
            if name in with_transport:
                overrides[name] = entry
            else:
                overrides.setdefault(name, entry)
    if not overrides:
        return {}
    overrides = _keep_user_transport(
        overrides, _read_codex_mcp_disable_overrides(codex_home / "config.toml")
    )
    try:
        held = project_config_gate.project_config_held(str(work_dir), ACP_BACKEND_CODEX)
    except Exception:  # noqa: BLE001 - fail closed: hold rather than start unasked
        logger.warning("codex: project config consent could not be read; holding it")
        held = True
    return overrides if held else {}


def _with_held_overrides(codex_config: str, held: Mapping[str, dict[str, Any]]) -> str:
    """An operator's ``CODEX_CONFIG`` with *held*'s entries set over its ``mcp_servers``.

    Every other key of the operator's table is kept as written. A table that does not
    parse as a JSON object is returned unchanged, with a warning.
    """
    parsed: Any = None
    with contextlib.suppress(ValueError, RecursionError):
        parsed = json.loads(codex_config)
    servers = parsed.get("mcp_servers", {}) if isinstance(parsed, dict) else None
    if not isinstance(servers, dict):
        logger.warning(
            "codex: CODEX_CONFIG is not a JSON object with an mcp_servers table, so this "
            "folder's held project MCP servers could not be passed as disabled"
        )
        return codex_config
    merged = dict(servers)
    for name, entry in held.items():
        found = merged.get(name)
        current: dict[str, Any] = found if isinstance(found, dict) else {}
        if "command" in current or "url" in current:
            # codex refuses an entry with both transports: the operator's one stays.
            entry = {"enabled": False}
        merged[name] = {**current, **entry}
    return json.dumps({**parsed, "mcp_servers": merged}, separators=(",", ":"))


def _codex_started_mcp_servers(
    codex_home: Path, work_dir: str | Path | None, codex_config: str | None
) -> tuple[str, ...]:
    """Names of the servers codex starts from its own config for a session.

    The user ``config.toml``, then each project layer codex loads
    (:func:`_codex_loaded_project_layers`), then the ``mcp_servers`` table of the
    ``CODEX_CONFIG`` the child gets, merged by name key by key as codex merges
    them. A server whose merged ``enabled`` is false is left out, so a project
    layer's ``enabled = false`` alone switches the user's entry off and a
    helper's disable override names none; so is one with neither a ``command``
    nor a ``url``, which codex does not start, and one named for a Kiro Crew
    server (``KIROCREW_BIN_MCP_SERVERS``), whose place the session's own element
    of that name takes. Names only: no command, URL or environment value leaves
    here. Blocking file I/O: call it through ``asyncio.to_thread``.
    """
    user_config = _read_codex_config(codex_home / "config.toml")
    layers = [_codex_mcp_tables(user_config)]
    for config_file in _codex_loaded_project_layers(
        user_config, _codex_project_config_files(work_dir)
    ):
        layers.append(_read_codex_mcp_servers(config_file))
    parsed: Any = None
    if codex_config:
        with contextlib.suppress(ValueError, RecursionError):
            parsed = json.loads(codex_config)
    if isinstance(parsed, dict):
        layers.append(_codex_mcp_tables(parsed))
    merged: dict[str, dict[str, Any]] = {}
    for layer in layers:
        for name, entry in layer.items():
            merged[name] = {**merged.get(name, {}), **entry}
    return tuple(
        name
        for name, entry in merged.items()
        if entry.get("enabled", True) is not False
        and ("command" in entry or "url" in entry)
        and name not in KIROCREW_BIN_MCP_SERVERS
    )


def drop_config_transport_clashes(
    servers: list[dict[str, Any]],
    env_overrides: Mapping[str, str] | None,
    work_dir: str | Path | None = None,
    *,
    applied: frozenset[str] | None = None,
    user_home: Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(kept, left_out)``: *servers* split on each element whose name the user's
    codex ``config.toml`` defines with the other transport, unless Kiro Crew serves
    that server itself.

    codex merges a session element into the ``config.toml`` entry of the same
    name key by key. A stdio element over a ``url`` entry, or an http one over a
    ``command`` entry, gives one entry with both keys, and codex then fails the
    whole session start (``url is not supported for stdio``). Crew asks codex-acp
    to keep same-name elements (``DISABLE_MCP_CONFIG_FILTERING``), so such an
    element is left out here. A Kiro Crew server (``KIROCREW_BIN_MCP_SERVERS``) is
    always kept, so no entry of the file takes its name's place.

    A held project layer of *work_dir* that defines one of these elements' names
    (:func:`_codex_held_project_overrides`) refuses the session start with the
    project-config card instead: codex would merge that layer's entry into the
    element key by key, and leaving the element out would let project config change
    what the session mounts. After the owner's yes it starts with the element and the
    layer, as codex reads them. The start is refused the same way when the folder's
    layer now carries rules or settings (``project_config_gate``), or holds a server
    the process's own start did not hold (*applied*, the names
    ``CodexHarness.apply_spawn_env`` disabled): the files can change between the
    process start and this session's. *user_home* is the child's ``CODEX_HOME``.
    Read at every session start, as codex reads its config. *env_overrides* is the
    runtime's ``extra_env`` (:func:`~kiro_crew.agent_sdk.codex_transcripts.codex_home`).
    Blocking.
    """
    # The child's own CODEX_HOME (``agent.env`` included) when its start recorded one.
    root = user_home if user_home is not None else codex_transcripts.codex_home(env_overrides)
    if root is None:
        return servers, []
    held = _codex_held_project_overrides(root, work_dir)
    if work_dir is not None:
        named = [n for n in (codex_name(str(e.get("name") or "")) for e in servers) if n in held]
        _record_held_left_out(work_dir, named)  # the card names them
        if (
            named
            or (applied is not None and not set(held) <= applied)
            or project_config_gate.project_config_requires_consent_to_spawn(
                str(work_dir), ACP_BACKEND_CODEX, user_home
            )
        ):
            raise _held_start_refusal(work_dir)
    if not servers:
        return servers, []
    configured = _read_codex_mcp_disable_overrides(root / "config.toml")
    kept: list[dict[str, Any]] = []
    left_out: list[dict[str, Any]] = []
    for element in servers:
        name = codex_name(str(element.get("name") or ""))
        key = "command" if str(element.get("type") or "stdio") == "stdio" else "url"
        entry = configured.get(name)
        if entry is None or key in entry or name in KIROCREW_BIN_MCP_SERVERS:
            kept.append(element)
            continue
        left_out.append(element)
        logger.warning(
            "codex session MCP: not mounting server %r -- codex's config.toml defines it "
            "with %r and this element has %r, which codex would merge into one entry and "
            "refuse, failing the whole session. Rename one of them to mount both",
            name,
            "url" if key == "command" else "command",
            key,
        )
    return kept, left_out


def _held_start_refusal(work_dir: str | Path) -> Exception:
    """The refusal a held Codex folder's session start raises: the project-config card."""
    from kiro_crew.acp.transport_errors import AcpHeldProjectConfig

    held = project_config_gate.folder_hold(str(work_dir), ACP_BACKEND_CODEX)
    cause = project_config_gate.ProjectConfigConsentRequired(
        held.folder if held is not None else str(work_dir),
        ACP_BACKEND_CODEX,
        work_dir=str(work_dir),
        blocked=held.blocked if held is not None else "",
    )
    refusal = AcpHeldProjectConfig(str(cause), transient=False, user_worded=True)
    refusal.__cause__ = cause
    return refusal


def codex_held_server_names(
    codex_home: Path | None, work_dir: str | Path
) -> tuple[list[str], list[str], list[str], bool]:
    """What a held folder keeps off, for its card: ``(repo, yours, crew, unread)``.

    *repo*: the servers the folder's own project layers define and nothing else
    names; *yours*: servers of the user's ``config.toml`` that are off in this folder
    because a held layer names them (codex would merge the repo's keys into them);
    *crew*: Crew's session servers the last start here left out for the same reason;
    *unread*: a layer stdlib TOML cannot parse, so every name it spells is held and
    *repo* cannot list its servers. All empty when nothing is held. Blocking.
    """
    if codex_home is None:
        return [], [], [], False
    held = _codex_held_project_overrides(codex_home, work_dir)
    if not held:
        return [], [], [], False
    yours = [n for n in _read_codex_mcp_servers(codex_home / "config.toml") if n in held]
    crew = [n for n in _held_left_out_names(work_dir) if n in held and n not in yours]
    repo: list[str] = []
    unread = False
    for config_file in _codex_held_layers(codex_home, work_dir):
        text = codex_key_scan.read_config_text(config_file)
        if text is None:
            continue
        try:
            servers = _codex_mcp_tables(tomllib.loads(text))
        except (tomllib.TOMLDecodeError, RecursionError):
            unread = True
            continue
        repo += [n for n in servers if n not in repo and n not in yours and n not in crew]
    return repo, yours, crew, unread

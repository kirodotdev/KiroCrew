"""Copy the MCP sign-ins the Kiro CLI harness kept into Kiro Crew's sign-in vault, once.

The ``kiro-crew-copies-the-mcp-sign-ins-the-kiro-cli-harness-kept`` entry in
``docs/decisions/`` decides it. On an install that used Kiro CLI
(:func:`kiro_crew.kiro_cli_install.install_used_kiro_cli`), kiro-cli's v2 engine
kept each remote MCP server's OAuth sign-in as a pair of files in its cache
(:mod:`kiro_crew.mcp_grant`): ``<key>.token.json`` and ``<key>.registration.json``.
Kiro Crew's engine reads a sign-in from its own grant vault
(:mod:`kiro_crew.mcp_grant_kas`), never from that cache, so without a copy every
such server would ask to sign in again after the upgrade.

:func:`copy_kiro_cli_sign_ins` runs at gateway start, off the event loop, while
ordinary chats run on KAS and ``agent.kas_persist_mcp_sign_in`` is on. kiro-cli
names each pair only by a hash of its server's url, so the servers come from what
Kiro Crew is configured with (:func:`_servers`): the main agent spec, the mcp.json
files a KAS chat reads outside any workspace (Crew's global file and the one under
``KIRO_HOME``), and every agent spec in the agents directory. For each such server
a KAS chat signs in to through the vault
(:func:`kiro_crew.connections.mint_kas.kas_sign_in_urls`: no ``oauth`` block and
no headers), it copies the pair when the vault holds no saved sign-in for it:

* Read only. Each file is opened without following a link at its name, must be a
  regular file of at most :data:`MAX_FILE_BYTES`, and must parse as a JSON object.
  Nothing in kiro-cli's cache is changed or deleted, and kiro-cli 3.x's
  ``~/.kiro/secrets.json`` is not read.
* Each file read is an audit-only SEL read event (:data:`READ_ID`, registered in
  ``hooks._AUDIT_ONLY_READ_IDS``). A file whose ``success`` event cannot be
  recorded is dropped unread.
* Written in the engine's own format (``CredentialStorageManager`` in
  ``@kiro/agent``'s ``acp-server.js``, checked against KAS 0.66.179): a ``client``
  entry (``client_id``, ``client_secret`` when there is one, ``refresh_token_grant``,
  ``created_at``) and a ``tokens`` entry (``access_token``, ``refresh_token``,
  ``token_type``, ``expires_in``, ``scope``, ``created_at``, ``expires_at``), with
  each ``created_at`` taken from its file's modification time. Both land in one
  vault write, and only while none of the server's saved sign-in entries
  (:func:`kiro_crew.mcp_grant_kas.kas_saved_sign_in_names`) is held, so a sign-in
  made in Kiro Crew is never overwritten. An engine that keeps its sign-ins under
  the Kiro callback kinds (``kiro-path-*``) does not read these entries.
* Logged by server name and count only: no token, secret or url.

A pass that cannot finish now (chats not on KAS, persistence off, no server
configured, an mcp.json, the agents directory, a vault or a file that cannot be
read, an audit that cannot be recorded) records nothing, so the next start tries
again. A server only a workspace's mcp.json names is not copied: no workspace is
known at gateway start. A finished pass creates the ``O_EXCL`` marker
:data:`DONE_MARKER` next to ``kiro_cli_install``'s, and no later start reads
kiro-cli's cache for this.
"""

from __future__ import annotations

import errno
import json
import logging
import math
import os
import stat
import time
from pathlib import Path
from typing import Any, Iterator, Mapping

from kiro_crew import hooks as _hooks
from kiro_crew import mcp_grant, mcp_grant_kas
from kiro_crew.bounded_read import bounded_read_fd
from kiro_crew.config.paths import data_home
from kiro_crew.kiro_cli_install import create_marker, install_used_kiro_cli, kas_dir
from kiro_crew.platform_compat import is_link_or_junction, make_owner_only_dir, open_file_no_reparse
from kiro_crew.secrets import SecretVault

logger = logging.getLogger(__name__)

#: Created once the copy has run to the end on this data home.
DONE_MARKER = "copied-kiro-cli-mcp-sign-ins"
#: SEL label for each read of a kiro-cli sign-in file, in ``hooks._AUDIT_ONLY_READ_IDS``.
READ_ID = "mcp_grant_import.kiro_cli_sign_in"
#: A kiro-cli token or registration file is well under 1 KiB; anything over this is not one.
MAX_FILE_BYTES = 64 * 1024
#: What the engine writes for a client that may ask for a refresh token, its default.
_REFRESH_TOKEN_GRANT = "declared"


class _Unfinished(Exception):
    """The pass cannot finish now; the next gateway start tries again."""


def done() -> bool:
    """Whether the copy already ran to the end on this data home. Blocking."""
    try:
        directory = kas_dir()
        return not is_link_or_junction(directory) and os.path.lexists(directory / DONE_MARKER)
    except (OSError, ValueError):
        return False


def _audit(outcome: str) -> bool:
    return _hooks.emit_internal_read_audit(READ_ID, outcome)


def _read_object(path: Path) -> tuple[dict[str, Any], float] | None:
    """The JSON object in kiro-cli's file at *path* and its mtime, or ``None`` with none to copy.

    Raises :class:`_Unfinished` when the file could not be read now, or its read
    could not be audited.
    """
    try:
        fd = open_file_no_reparse(path, nonblocking=True)
    except (FileNotFoundError, NotADirectoryError):
        _audit("missing")
        return None
    except IsADirectoryError:
        _audit("not_regular")
        return None
    except OSError as exc:
        _audit("unreadable")
        if exc.errno == errno.ELOOP:
            logger.warning("not copying a kiro-cli MCP sign-in file that is a link")
            return None
        raise _Unfinished from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            _audit("not_regular")
            return None
        data = bounded_read_fd(fd, MAX_FILE_BYTES + 1)
    except OSError:
        _audit("unreadable")
        raise _Unfinished from None
    finally:
        os.close(fd)
    if len(data) > MAX_FILE_BYTES:
        _audit("too_large")
        return None
    if not _audit("success"):
        logger.warning("not copying kiro-cli MCP sign-ins: the SEL read audit is unavailable")
        raise _Unfinished
    try:
        value = json.loads(data, parse_constant=_refuse_constant)
    except (ValueError, RecursionError):
        return None
    return (value, info.st_mtime) if isinstance(value, dict) else None


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"not a JSON number: {name}")


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _milliseconds(seconds: float) -> int:
    return int(seconds * 1000)


def engine_tokens(token: dict[str, Any], mtime: float, *, now: float) -> dict[str, Any] | None:
    """The engine's ``tokens`` entry for kiro-cli's token file, or ``None`` when it holds none.

    ``None`` too for an access token that has expired with no refresh token to
    renew it. Fields as ``CredentialStorageManager.saveTokens`` writes them.
    """
    access, kind = _text(token.get("access_token")), _text(token.get("token_type"))
    if access is None or kind is None:
        return None
    refresh = _text(token.get("refresh_token"))
    created_at = _milliseconds(mtime)
    entry: dict[str, Any] = {"access_token": access}
    if refresh is not None:
        entry["refresh_token"] = refresh
    entry["token_type"] = kind
    lifetime = token.get("expires_in")
    if isinstance(lifetime, bool) or not isinstance(lifetime, (int, float)):
        lifetime = None
    elif not math.isfinite(lifetime) or lifetime <= 0:
        lifetime = None
    if lifetime is not None:
        entry["expires_in"] = lifetime
    scope = token.get("scope")
    if isinstance(scope, list) and all(isinstance(item, str) for item in scope):
        scope = " ".join(scope)
    if _text(scope) is not None:
        entry["scope"] = scope
    entry["created_at"] = created_at
    if lifetime is not None:
        entry["expires_at"] = created_at + _milliseconds(lifetime)
        if refresh is None and entry["expires_at"] <= _milliseconds(now):
            return None
    return entry


def engine_client(registration: dict[str, Any], mtime: float) -> dict[str, Any] | None:
    """The engine's ``client`` entry for kiro-cli's registration file, or ``None`` without a client id.

    Fields as ``CredentialStorageManager.saveClientRegistration`` writes them. A
    public client's ``client_secret`` is left out: the engine reads a present one,
    ``null`` included, as a secret to send.
    """
    client_id = _text(registration.get("client_id"))
    if client_id is None:
        return None
    entry: dict[str, Any] = {"client_id": client_id}
    secret = _text(registration.get("client_secret"))
    if secret is not None:
        entry["client_secret"] = secret
    entry["refresh_token_grant"] = _REFRESH_TOKEN_GRANT
    entry["created_at"] = _milliseconds(mtime)
    return entry


def _copy_one(
    url: str, paths: tuple[Path, Path], vault: SecretVault, held: frozenset[str], now: float
) -> bool:
    """Copy *url*'s kiro-cli sign-in, read from *paths*, into *vault*. True when this call wrote it."""
    saved = mcp_grant_kas.kas_saved_sign_in_names(url)
    if any(name in held for name in saved):
        return False
    token_path, registration_path = paths
    token = _read_object(token_path)
    if token is None:
        return False
    tokens = engine_tokens(token[0], token[1], now=now)
    if tokens is None:
        return False
    registration = _read_object(registration_path)
    if registration is None:
        return False
    client = engine_client(registration[0], registration[1])
    if client is None:
        return False
    values = {
        mcp_grant_kas.kas_client_entry_name(url): json.dumps(client),
        mcp_grant_kas.kas_tokens_entry_name(url): json.dumps(tokens),
    }
    return vault.set_many_if_absent_sync(values, unless_present=saved)


def _servers() -> list[tuple[str, str]] | None:
    """``(name, url)`` of each configured server a KAS chat signs in to through the vault.

    ``None`` while ordinary chats do not run on KAS; empty with sign-in
    persistence off or nothing configured. Blocking. Raises :class:`_Unfinished`
    when an mcp.json or the agents directory cannot be read.
    """
    from kiro_crew.connections.mint_kas import kas_sign_in_servers, kas_sign_in_urls

    main = kas_sign_in_servers()
    if main is None:
        return None
    if not main and not mcp_grant_kas.persistence_enabled():
        return []
    found = list(main.items())
    for servers in _other_configured_servers():
        found.extend(kas_sign_in_urls(servers).items())
    return found


def _other_configured_servers() -> Iterator[Mapping[str, Any]]:
    """The ``mcpServers`` of the mcp.json files read outside a workspace, then of each agent spec.

    Raises :class:`_Unfinished` when one of those files or the agents directory
    cannot be read. Blocking.
    """
    from kiro_crew import agent as _agent
    from kiro_crew.agent_discovery import iter_declared_specs
    from kiro_crew.agent_sdk.mcp_json_reach import settings_file_servers

    servers, complete = settings_file_servers()
    if not complete:
        logger.warning("not copying kiro-cli MCP sign-ins yet: an MCP settings file is unreadable")
        raise _Unfinished
    yield servers
    agents_dir = _agent.kiro_agents_dir_path()
    try:
        for _name, spec in iter_declared_specs(
            agents_dir, operation="mcp_grant_import", source="unknown"
        ):
            declared = spec.get("mcpServers")
            if isinstance(declared, dict):
                yield declared
    except FileNotFoundError:
        return
    except OSError:
        logger.warning("not copying kiro-cli MCP sign-ins yet: the agents directory is unreadable")
        raise _Unfinished from None


def copy_kiro_cli_sign_ins(*, now: float | None = None) -> int | None:
    """Copy the Kiro CLI harness's MCP sign-ins into the grant vault, once per data home.

    The count of servers copied, ``0`` on an install with nothing to copy or once
    the copy has run, and ``None`` when the pass could not finish (the next start
    tries again). Blocking file IO; call off the event loop. Never raises.
    """
    # The dashboard's own lock, imported here as the endpoint migration imports it.
    from kiro_crew.dashboard.handlers.mcp import _get_mcp_lock_sync

    try:
        if done() or not install_used_kiro_cli():
            return 0
        # One hold of the MCP lock a Disconnect takes while it purges a server,
        # unlinks kiro-cli's pair and judges the vault's sign-in, so the pass lists
        # the servers, reads the pairs and writes the vault wholly before or wholly
        # after it. A lock that cannot be taken raises: the next start tries again.
        with _get_mcp_lock_sync():
            servers = _servers()
            if not servers:
                # ``None``: chats are not on KAS; empty: persistence is off or
                # nothing is configured. Either can change, so nothing is recorded.
                return None
            count = _copy_all(servers, time.time() if now is None else now)
    except _Unfinished:
        return None
    except Exception as exc:  # noqa: BLE001 - a copy of old sign-ins never fails a start
        logger.warning("could not copy kiro-cli MCP sign-ins (%s)", type(exc).__name__)
        return None
    create_marker(DONE_MARKER)
    return count


def _copy_all(servers: list[tuple[str, str]], now: float) -> int:
    """Copy each server's sign-in; the count written. Raises :class:`_Unfinished`."""
    root = mcp_grant_kas.grant_store_root(data_home())
    held = mcp_grant_kas.kas_vault_names(store_root=root)
    if held is None:
        logger.warning("not copying kiro-cli MCP sign-ins: the MCP sign-in vault cannot be read")
        raise _Unfinished
    by_url: dict[str, list[str]] = {}
    for name, url in servers:
        if name not in by_url.setdefault(url, []):
            by_url[url].append(name)
    make_owner_only_dir(root.parent)
    make_owner_only_dir(root)
    if any(is_link_or_junction(path) for path in (root.parent, root, root / ".vault")):
        raise _Unfinished
    vault = SecretVault(root)
    copied: list[str] = []
    for url, names in by_url.items():
        try:
            paths = mcp_grant.grant_artifact_paths(url)
        except ValueError:
            # A url kiro-cli's cache key cannot be taken from (a port that is not a
            # number, a host IDNA refuses) has no sign-in to copy; the rest still do.
            logger.warning(
                "not copying the kiro-cli MCP sign-in of %s: its url does not parse",
                ", ".join(sorted(names)),
            )
            continue
        if _copy_one(url, paths, vault, held, now):
            copied.extend(names)
    if copied:
        logger.info(
            "copied %d MCP sign-in(s) from kiro-cli into Kiro Crew: %s",
            len(copied),
            ", ".join(sorted(copied)),
        )
    return len(copied)

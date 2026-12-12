"""The OAuth client secret a person enters for a remote MCP server, kept by Kiro Crew.

A pre-registered (confidential) OAuth client needs its secret at the token
endpoint, and a ``client-credentials`` server cannot connect without one. The
person enters it on the server's MCP Servers row; it is stored here, in the
gateway's MCP sign-in vault (``<data_home>/kas/mcp-grants/.vault/``), and never
in ``mcp.json``. At session start the KAS projection reads it for each server
whose entry names an ``oauth.clientId`` and hands it to an engine that takes
secrets through ``_kiro/mcp/oauth/setClientSecret``
(:func:`kiro_crew.acp.kas_client_secret.declared_clients`).

Keys:

- Crew's copy is ``crew.mcp.client-secret.<sha256>``, keyed by the server's url
  as written, client id and ``oauth.issuer`` together (:func:`target_id`), so a
  secret entered for one endpoint or issuer is never handed over for another. The engine's secret-store
  requests accept only ``kiro.mcp.*`` keys
  (:mod:`kiro_crew.acp.kas_secret_storage`), so an engine can never read,
  overwrite or delete it.
- The engine keeps its own copy, once Crew hands it over, as
  ``kiro.mcp.client-secret.<sha256>`` and the issuer it was accepted by as
  ``kiro.mcp.client-secret-issuer.<sha256>`` (kiro-agent
  ``mcp/oauth/client-secret-store.ts``). Removing the secret removes those too,
  so no engine started later signs in with it; a secret handed over while it
  was being removed is caught by
  :func:`kiro_crew.acp.kas_client_secret.deliver_prereg_clients`, which checks
  Crew's copy again once the engine has taken it.

The engine's digest is ``sha256(url.strip().lower() + "|" + clientId)``, so one
secret serves every declaration of a server with that client and issuer. A value
never reaches a log line, an error or a response: callers learn only whether a
secret is stored.
"""

from __future__ import annotations

import asyncio
import hashlib
import weakref
from collections.abc import Iterable
from pathlib import Path
from typing import Any

#: Crew's own copy of an entered secret.
CREW_KEY_PREFIX = "crew.mcp.client-secret."
#: A removed secret's marker, one per removed value: ``<prefix><digest>.<sha256(value)>``.
REMOVED_KEY_PREFIX = "crew.mcp.client-secret-removed."
#: A marker's value: :data:`FENCED` refuses the value (:func:`is_fenced`), and
#: :data:`LIFTED` is how a save of that value lifts it in the save's own write.
FENCED = "1"
LIFTED = "0"
#: The engine's copy, and the issuer it pinned the secret to.
_ENGINE_KEY_PREFIX = "kiro.mcp.client-secret."
_ENGINE_ISSUER_PREFIX = "kiro.mcp.client-secret-issuer."
#: Longest secret accepted, the engine store's own value cap.
MAX_SECRET_CHARS = 4096


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def target_digest(url: str, client_id: str) -> str:
    """The engine's digest of a server url and client id (``targetDigest``)."""
    from kiro_crew.mcp_grant_kas import _JS_TRIM_ASCII

    return _sha256(f"{url.strip(_JS_TRIM_ASCII).lower()}|{client_id}")


def target_id(url: str, client_id: str, issuer: str) -> str:
    """Which OAuth client a secret is for: *url* as written (only trimmed, since a
    path or query may be case-sensitive), *client_id* and *issuer* (``""`` for
    none). Not secret: the dashboard row carries it, and a save or removal names it."""
    from kiro_crew.mcp_grant_kas import _JS_TRIM_ASCII

    return _sha256("\0".join((url.strip(_JS_TRIM_ASCII), client_id, issuer)))


def crew_key(url: str, client_id: str, issuer: str) -> str:
    """The vault entry holding Crew's copy of the secret for this client."""
    return CREW_KEY_PREFIX + target_id(url, client_id, issuer)


def engine_keys(url: str, client_id: str, secret: str | None) -> tuple[str, ...]:
    """The engine's entries for this client: its secret, and with *secret* its issuer record."""
    digest = target_digest(url, client_id)
    keys = [_ENGINE_KEY_PREFIX + digest]
    if secret:
        keys.append(_ENGINE_ISSUER_PREFIX + _sha256(f"{digest}|{_sha256(secret)}"))
    return tuple(keys)


def _vault(data_home: str | Path | None) -> Any:
    from kiro_crew.config.paths import data_home as default_home
    from kiro_crew.mcp_grant_kas import grant_store_root
    from kiro_crew.secrets import SecretVault

    return SecretVault(grant_store_root(data_home if data_home is not None else default_home()))


def _read(vault: Any, key: str) -> Any:
    """``vault.get(key)``, named so the vault read audit records this module as the reader."""
    return vault.get(key)


def _read_with_revision(vault: Any, key: str) -> Any:
    """``vault.get_with_revision(key)``, named for the read audit as :func:`_read` is."""
    return vault.get_with_revision(key)


def _refuse_linked(data_home: str | Path | None) -> None:
    """Refuse a linked ``kas``, ``mcp-grants`` or ``.vault`` directory, as the engine's store does."""
    from kiro_crew.config.paths import data_home as default_home
    from kiro_crew.mcp_grant_kas import grant_store_root
    from kiro_crew.platform_compat import is_link_or_junction

    root = grant_store_root(data_home if data_home is not None else default_home())
    for path in (root.parent, root, root / ".vault"):
        if is_link_or_junction(path):
            raise OSError("the MCP sign-in store directory is a link")


def load(
    url: str, client_id: str, issuer: str, *, data_home: str | Path | None = None
) -> str | None:
    """The secret stored for this client, or ``None``. Blocking."""
    _refuse_linked(data_home)
    found = _vault(data_home).get(crew_key(url, client_id, issuer))
    value = found.reveal() if found is not None else ""
    return value or None


def stored_keys(*, data_home: str | Path | None = None) -> frozenset[str]:
    """Every Crew secret key in the vault, read without decrypting. Blocking."""
    _refuse_linked(data_home)
    return frozenset(
        str(row.get("name"))
        for row in _vault(data_home).list_items()
        if str(row.get("name", "")).startswith(CREW_KEY_PREFIX)
    )


def is_stored(url: str, client_id: str, issuer: str, keys: Iterable[str]) -> bool:
    """Whether *keys* (from :func:`stored_keys`) hold a secret for this client."""
    return crew_key(url, client_id, issuer) in set(keys)


#: Per event loop, one lock per client (url and client id): saves and removals of
#: one client's secret run one at a time, so the value a save replaces is the one it
#: fences. The dashboard routes are their only callers, all in the gateway process.
_CLIENT_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


def _client_lock(url: str, client_id: str) -> asyncio.Lock:
    locks = _CLIENT_LOCKS.setdefault(asyncio.get_running_loop(), {})
    return locks.setdefault(target_digest(url, client_id), asyncio.Lock())


async def store(
    url: str, client_id: str, issuer: str, secret: str, *, data_home: str | Path | None = None
) -> None:
    """Store *secret* for this client, replacing any other.

    The engine's copy of an older secret is left alone: the next session on an
    engine that takes secrets sends this one, which replaces it, and an engine
    that does not take them never reads either. The replaced value gets a removal
    marker, so a late engine write of it is refused as a removed one is.
    """
    if not secret or len(secret) > MAX_SECRET_CHARS:
        raise ValueError("the client secret must be 1 to 4096 characters")
    async with _client_lock(url, client_id):
        await asyncio.to_thread(_refuse_linked, data_home)
        vault = _vault(data_home)
        old = await asyncio.to_thread(_read, vault, crew_key(url, client_id, issuer))
        writes = {crew_key(url, client_id, issuer): secret}
        if old is not None and old.reveal() != secret:
            if not await asyncio.to_thread(
                _held_for_another_issuer, vault, url, client_id, issuer, old.reveal()
            ):
                # The replaced value is unwanted too: fence it like a removed one, so
                # a hand-off of it still in flight cannot be saved by the engine. One
                # store write, so a failed save neither keeps the new secret nor
                # fences the old.
                writes[removed_key(url, client_id, old.reveal())] = FENCED
        # The value being saved is wanted again: its own marker, if it has one, is
        # lifted in the same write, so a failed save leaves a late engine write of
        # it refused. ``clear`` holds the same lock, so none appears in between.
        marker = removed_key(url, client_id, secret)
        if await asyncio.to_thread(_read, vault, marker) is not None:
            writes[marker] = LIFTED
        await asyncio.to_thread(vault.set_many_sync, writes)


async def clear(
    url: str, client_id: str, issuer: str, *, data_home: str | Path | None = None
) -> None:
    """Remove the secret for this client: its removal marker, the engine's copy,
    Crew's, then the engine's copy again.

    The engine's copy goes whatever it holds: it may be an older secret the row
    replaced, which must not outlive the removal. A secret a server's own config
    names is sent again by the next session. It goes first, so a removal cut
    short leaves the row still showing a saved secret to remove.
    """
    async with _client_lock(url, client_id):
        await asyncio.to_thread(_refuse_linked, data_home)
        vault = _vault(data_home)
        found = await asyncio.to_thread(_read, vault, crew_key(url, client_id, issuer))
        if found is not None and await asyncio.to_thread(
            _held_for_another_issuer, vault, url, client_id, issuer, found.reveal()
        ):
            # The same value stays saved for this client under another issuer (a
            # multi-tenant client): it is still wanted, so neither it nor the
            # engine's copy is fenced or taken back. Only this row's copy goes.
            await vault.delete(crew_key(url, client_id, issuer))
            return
        if found is not None:
            # The engine's secret storage refuses to save this value again
            # (``kas_secret_storage``), so a hand-off still in flight cannot restore it.
            await vault.set(removed_key(url, client_id, found.reveal()), FENCED)
        await forget_engine_copy(url, client_id, data_home=data_home)
        await vault.delete(crew_key(url, client_id, issuer))
        # Again: a session that read Crew's copy before it went may have handed it
        # over in between, and its own re-check passed before the delete.
        await forget_engine_copy(url, client_id, data_home=data_home)


def _held_for_another_issuer(
    vault: Any, url: str, client_id: str, issuer: str, secret: str
) -> bool:
    """Whether *secret* is also saved for another configured target of this engine copy.

    The engine keeps one copy, and a removal marker, per ``target_digest`` (the url
    trimmed and lower-cased, and the client id), whatever the issuer. So a value two
    rows share stays wanted while either still holds it: another issuer at the same
    url (a multi-tenant client), or a url that differs only in case or surrounding
    whitespace. Each other target is read under its own exact url and issuer. The
    targets are the ones the MCP Servers inventory names; a saved secret no
    configured row names is not consulted. Blocking.
    """
    from kiro_crew.mcp_discovery import list_servers  # circular import

    digest = target_digest(url, client_id)
    this = target_id(url, client_id, issuer)
    others = {
        (s.url, getattr(s, "oauth_issuer", "") or "")
        for s in list_servers()
        if s.client_id == client_id
        and isinstance(s.url, str)
        and target_digest(s.url, client_id) == digest
    }
    for other_url, other_issuer in others:
        if target_id(other_url, client_id, other_issuer) == this:
            continue
        found = _read(vault, crew_key(other_url, client_id, other_issuer))
        if found is not None and found.reveal() == secret:
            return True
    return False


def is_fenced(marker: str | None) -> bool:
    """Whether a marker's stored text refuses its value (a lifted or absent one does not)."""
    return marker == FENCED


def removed_key_for_digest(digest: str, secret: str) -> str:
    """The marker that *secret* was removed for the client with engine digest *digest*.

    One key per removed value, so a later removal never overwrites an earlier one
    whose hand-off may still be in flight. Its name holds a hash, never the value.
    """
    return f"{REMOVED_KEY_PREFIX}{digest}.{_sha256(secret)}"


def removed_key(url: str, client_id: str, secret: str) -> str:
    """The marker that *secret* was removed on the row for this client."""
    return removed_key_for_digest(target_digest(url, client_id), secret)


async def lift_removed(
    url: str, client_id: str, secret: str, *, data_home: str | Path | None = None
) -> None:
    """Drop the marker for *secret*: it is wanted again (saved on the row, or named
    by the server's own config)."""

    await asyncio.to_thread(_refuse_linked, data_home)
    vault = _vault(data_home)
    key = removed_key(url, client_id, secret)
    if await asyncio.to_thread(_read, vault, key) is not None:
        await vault.delete(key)


def engine_copy_present(url: str, client_id: str, *, data_home: str | Path | None = None) -> bool:
    """Whether the engine's own copy of a secret for this client is in the vault. Blocking."""
    _refuse_linked(data_home)
    return _vault(data_home).get(engine_keys(url, client_id, None)[0]) is not None


def engine_copy_is(
    url: str, client_id: str, secret: str, *, data_home: str | Path | None = None
) -> bool:
    """Whether the engine's own copy for this client is *secret* itself. Blocking."""
    _refuse_linked(data_home)
    found = _vault(data_home).get(engine_keys(url, client_id, None)[0])
    return found is not None and found.reveal() == secret


async def forget_engine_copy(
    url: str, client_id: str, *, only_if: str | None = None, data_home: str | Path | None = None
) -> None:
    """Delete the engine's copy of this client's secret and its issuer record.

    With *only_if*, only while that copy is still *only_if*: an engine that has
    since taken a newer secret keeps it. The copy is deleted by the revision it
    was read at, so one another process stored in between is never deleted in
    its place, and the issuer record goes only with the copy it belongs to.
    """

    await asyncio.to_thread(_refuse_linked, data_home)
    vault = _vault(data_home)
    secret_key = engine_keys(url, client_id, None)[0]
    found = await asyncio.to_thread(_read_with_revision, vault, secret_key)
    if found is None:
        return
    value, revision = found
    old = value.reveal()
    if only_if is not None and old != only_if:
        return
    if await vault.delete_if_revision(secret_key, revision):
        for key in engine_keys(url, client_id, old)[1:]:
            await vault.delete(key)

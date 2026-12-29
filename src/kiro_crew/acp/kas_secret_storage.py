"""Crew as the KAS engine's store for remote MCP sign-ins (on by default).

When ``agent.kas_persist_mcp_sign_in`` is on (the default), the KAS handshake
declares ``_meta.kiro.secretStorage`` and the engine keeps an MCP server's OAuth
state through three connection-level requests that name no session:
``_kiro/secret/get {key}`` -> ``{value}``, ``_kiro/secret/store {key, value}``
and ``_kiro/secret/delete {key}``. Off (a stored ``false``, any non-``true``
value, or a config read that failed or degraded -- :func:`persistence_enabled`),
nothing is declared, the engine holds every grant in its own memory, and a stray
request is answered -32601 by the reader loop like any other unclaimed method.

The vault is the gateway's, not one person's: every session the gateway runs
reads the same grants. That is the access model the rest of Crew has (a Shared
Crew collaborator can use everything the Crew can) and the one the ``kiro``
backend has for the same sign-ins, which kiro-cli keeps host-wide in
``~/.aws/sso/cache``.

What is stored, and where:

- Only keys of the engine's MCP namespace are accepted,
  ``kiro.mcp.<sha256 hex>.<kind>``. The hash is the engine's own digest of the
  server URL, headers and OAuth config, so a changed server config reads as a
  different key and never inherits a grant. The engine's organization (identity
  provider) sign-in, set by an ``identityProvider`` block in ``mcp.json``, is one
  more key, ``kiro.mcp.idp.<sha256 hex>.session``, hashed from the issuer and
  client id. A stored client secret is ``kiro.mcp.client-secret.<sha256 hex>``
  and the issuer it was accepted by ``kiro.mcp.client-secret-issuer.<sha256 hex>``.
  An owner prefix, ``kiro.mcp.owner.<sha256 hex>.``, in front of any of these
  is stripped, so the entry is stored under the unprefixed key.
  Any other key, and a value over :data:`MAX_VALUE_CHARS`, is refused,
  so the engine cannot use Crew as a general key-value store.
- ``client``, ``kiro-path-client`` (the client registration, under either kind),
  ``tokens``, ``kiro-path-tokens`` (the sign-in, under either kind), the two
  client-secret keys, and the organization ``session``, persist, in a DEDICATED vault at
  ``<data_home>/kas/mcp-grants/.vault/``. It has its own key
  file and is neither the user Secrets vault (so it is not listed in Settings ->
  Secrets and cannot be granted to a cron) nor the Kiro sign-in vault (so a Kiro
  logout leaves MCP grants alone and the reverse). The whole ``kas`` directory is
  a keystone leaf the agent can neither read nor write, and is hidden from the
  sandbox.
- ``verifier``, ``discovery`` and ``first-party-document-refused`` only matter
  while a sign-in is running, so they stay in this runtime's memory and die with
  the engine process, exactly as every key does with the feature off. A client
  registration joins the vault only with the tokens it obtained; until then it
  is in memory too (:class:`SecretStorageServer`). So is a
  ``<kind>`` Crew does not know yet (a plain label only), with one WARNING per
  kind per gateway process naming the kind: a newer engine keeps connecting, and
  the line shows a kind that should be saved.

Values never leave this module except as the ``get`` answer on the engine's own
pipe: they are not logged (failures log an exception TYPE only), not put in an
error message, and the reader loop does not hand these frames to the opt-in raw
frame recorder.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import re
import weakref
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import parse_qs, urlsplit

from kiro_crew import mcp_grant_kas
from kiro_crew.mcp_grant_kas import PERSISTED_KINDS, TOKENS_KINDS, persistence_enabled

logger = logging.getLogger(__name__)

__all__ = [
    "MAX_VALUE_CHARS",
    "METHOD_SECRET_DELETE",
    "METHOD_SECRET_GET",
    "METHOD_SECRET_STORE",
    "SECRET_METHODS",
    "McpGrantStore",
    "SecretStorageRefused",
    "SecretStorageServer",
    "is_secret_method",
    "persistence_enabled",
    "with_secret_storage",
]

METHOD_SECRET_GET = "_kiro/secret/get"
METHOD_SECRET_STORE = "_kiro/secret/store"
METHOD_SECRET_DELETE = "_kiro/secret/delete"
SECRET_METHODS: frozenset[str] = frozenset(
    {METHOD_SECRET_GET, METHOD_SECRET_STORE, METHOD_SECRET_DELETE}
)


def is_secret_method(method: object) -> bool:
    """Is *method* one of the secret calls? Safe on any frame value.

    A frame's ``method`` is engine-controlled and may be a list or an object,
    which a set lookup would raise on, inside the reader loop that every
    multiplexed session shares.
    """
    return isinstance(method, str) and method in SECRET_METHODS


#: Kinds that only matter while a sign-in runs, kept in runtime memory.
#: ``first-party-document-refused`` (KAS 0.66.123) records that an authorization
#: server refused Kiro's client-metadata document; losing it costs one retry, and
#: keeping it would hold a stale refusal until a Disconnect.
_MEMORY_KINDS = ("verifier", "discovery", "first-party-document-refused")
#: The engine's MCP OAuth key shape: ``kiro.mcp.<sha256 hex>.<kind>``, any kind.
#: Which kinds are known, persisted or kept in memory is decided after the match.
_KEY_RE = re.compile(r"\Akiro\.mcp\.[0-9a-f]{64}\.([^.]+)\Z")
#: The engine's organization sign-in key: ``kiro.mcp.idp.<sha256 hex>.session``.
#: It holds that sign-in's tokens, so it persists like ``tokens``.
_IDP_SESSION_RE = re.compile(r"\Akiro\.mcp\.idp\.[0-9a-f]{64}\.session\Z")
#: A stored client secret, ``kiro.mcp.client-secret.<sha256 hex>``, and the issuer
#: it was accepted by, ``kiro.mcp.client-secret-issuer.<sha256 hex>`` (KAS 0.66.135,
#: ``client-secret-store.ts``). The hash covers the url and client id. A server
#: with a ``clientId`` reads the secret key on every connect and refuses to
#: connect when the read fails, so both persist.
_CLIENT_SECRET_RE = re.compile(r"\Akiro\.mcp\.client-secret\.[0-9a-f]{64}\Z")
_CLIENT_SECRET_ISSUER_RE = re.compile(r"\Akiro\.mcp\.client-secret-issuer\.[0-9a-f]{64}\Z")
#: The owner namespace an engine (kiro-cli 3.10.0's KAS, ``ownedSecretStorage``)
#: puts in front of every key above: ``kiro.mcp.owner.<sha256 hex>.<key>``, the
#: hash of the agent's place and server name. It is stripped once, so one grant
#: is stored under one name whichever engine wrote it: the vault is gateway-wide
#: anyway, and the presence and Disconnect checks read the unprefixed name.
_OWNER_PREFIX_RE = re.compile(r"\Akiro\.mcp\.owner\.[0-9a-f]{64}\.(?=kiro\.mcp\.)")
#: Kinds that outlive the engine process. The rest stay in runtime memory.
_PERSISTED_KINDS = frozenset(PERSISTED_KINDS)
_KNOWN_KINDS = _PERSISTED_KINDS | frozenset(_MEMORY_KINDS)
#: Unknown kinds already warned about in this gateway process, so each says so once.
_WARNED_UNKNOWN_KINDS: set[str] = set()
#: Largest value accepted, in characters. A client registration or token set is a
#: few KB; the cap stops a runaway value from bloating a vault that every get
#: re-reads whole.
MAX_VALUE_CHARS = 64 * 1024


#: The entry kinds that ARE the sign-in; the only ones gateway.log reports on.
_TOKENS_KINDS = frozenset(TOKENS_KINDS)
_KEY_PREFIX = "kiro.mcp."
#: How many hex characters of the engine's connection hash name a server in
#: gateway.log. The hash is the engine's digest of the server's connection
#: config, never a token, and a prefix keeps one server's lines easy to follow.
_SERVER_ID_CHARS = 12


class SecretStorageRefused(Exception):
    """A secret request Crew will not serve. The message never holds a value."""


def _is_secret_key(key: str) -> bool:
    return _CLIENT_SECRET_RE.match(key) is not None


def _is_sign_in_key(key: str) -> bool:
    """Whether *key* is a server's sign-in (``tokens`` or ``kiro-path-tokens``)."""
    match = _KEY_RE.match(key)
    return match is not None and match.group(1) in _TOKENS_KINDS


def _server_of(key: str) -> str:
    """The ``kiro.mcp.<hash>.`` prefix every entry of *key*'s server shares."""
    return key[: key.rindex(".") + 1]


def _token_pair_digest(value: str) -> str | None:
    """sha256 of the access and refresh token a sign-in *value* carries, or ``None``.

    A digest, so the server holds no token. A value that is not a JSON object
    with both tokens as non-empty strings has none.
    """
    try:
        doc = json.loads(value)
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict):
        return None
    pair = (doc.get("access_token"), doc.get("refresh_token"))
    if not all(isinstance(token, str) and token for token in pair):
        return None
    return hashlib.sha256(json.dumps(pair).encode("utf-8")).hexdigest()


#: What gateway.log says a clear did.
_CLEARED = "cleared: it was the entry this engine last read or saved"
_CLEARED_UNCHECKED = "cleared without a check: this engine never read or saved it"
_CLEAR_NOTHING_HELD = (
    "clear skipped: this engine holds no saved sign-in (read none, or already cleared)"
)
_CLEAR_REPLACED = (
    "clear skipped: the saved sign-in is no longer the one this engine"
    " last read or saved (replaced or already cleared)"
)
_CLEAR_OTHER_CLIENT = (
    "clear skipped: the saved sign-in was made with another client registration"
    " than the one this engine used"
)


class _SignInNames(NamedTuple):
    """The entry names of one server's sign-in, seen from one of its two name pairs.

    ``client`` goes with ``tokens`` and ``kiro-path-client`` with
    ``kiro-path-tokens``. The ``other_*`` names are the pair the key is not in.
    """

    server: str
    client: str
    tokens: str
    other_client: str
    other_tokens: str

    @property
    def other(self) -> _SignInNames:
        """The same sign-in seen from the other pair."""
        return _SignInNames(self.server, *self[3:], *self[1:3])


#: The two name pairs, as ``(client kind, tokens kind)``.
_PAIRS = (("client", "tokens"), ("kiro-path-client", "kiro-path-tokens"))


def _sign_in_names(key: str) -> _SignInNames | None:
    """The names *key*'s sign-in is stored under, or ``None`` for any other key."""
    if (match := _KEY_RE.match(key)) is None:
        return None
    server = key[: match.start(1)]
    for pair, other in (_PAIRS, _PAIRS[::-1]):
        if match.group(1) in pair:
            return _SignInNames(server, *(server + kind for kind in (*pair, *other)))
    return None


def _client_in(held: Mapping[str, str], names: _SignInNames) -> str | None:
    """The client *held* for ``names.tokens``: under its own name, else the other."""
    return held.get(names.client, held.get(names.other_client))


def _client_id(value: str) -> str:
    """The ``client_id`` of a registration, or the whole value when it carries none.

    Only to find the registration of a consent link, which carries nothing else.
    Whether two registrations are one client is :func:`_same_client`.
    """
    try:
        doc = json.loads(value)
    except (ValueError, RecursionError):
        return value
    found = doc.get("client_id") if isinstance(doc, dict) else None
    return found if isinstance(found, str) and found else value


def _same_client(one: str | None, other: str | None) -> bool:
    """Whether two registrations are one client to its server: one id, one secret.

    Never the whole value: the engine stores a registration it has just read once
    more, with a new ``created_at``. The secret counts because a server may answer
    a new registration with an old id and a new secret.
    """
    if one is None or other is None or one == other:
        return one == other
    return _client_id(one) == _client_id(other) and _client_secret(one) == _client_secret(other)


def _client_secret(value: str) -> object:
    """The ``client_secret`` of a registration, ``None`` when it carries none."""
    try:
        doc = json.loads(value)
    except (ValueError, RecursionError):
        return None
    return doc.get("client_secret") if isinstance(doc, dict) else None


#: Client registrations no sign-in has used yet, shared by the engines of this
#: gateway: ``(store root, client entry name) -> value``. The engine registers at
#: every session start on a server it is not signed in to, so without this each
#: new chat would register once more. An entry goes when a person is shown a
#: consent link made with it (:meth:`SecretStorageServer.link_shown`): the server
#: may refuse that link where nobody but the person sees it, so the next engine
#: must not inherit it.
_SHARED_CLIENTS: dict[tuple[str, str], str] = {}
#: The live engines of this gateway: a link one of them shows marks the copies of
#: its registration the others hold. An engine takes its marks with it.
_ENGINES: weakref.WeakSet[SecretStorageServer] = weakref.WeakSet()


def _log_subject(key: str) -> str | None:
    """What a log line calls an already-validated *key*, or ``None`` if it is not logged.

    Only the entries a connection stands or falls on are logged: the tokens and
    a stored client secret. Each is named by a hash prefix, never by its value.
    A client-secret key has no server hash, so it gets its own label.
    """
    if _is_secret_key(key):
        return f"MCP client secret {key.rsplit('.', 1)[-1][:_SERVER_ID_CHARS]}"
    if _is_sign_in_key(key):
        return f"MCP sign-in for server {key[len(_KEY_PREFIX) :][:_SERVER_ID_CHARS]}"
    return None


def _warn_unknown_kind(kind: str) -> None:
    """Say once per gateway process that *kind* (a plain label) is kept in memory only."""
    if kind in _WARNED_UNKNOWN_KINDS:
        return
    _WARNED_UNKNOWN_KINDS.add(kind)
    logger.warning(
        "MCP grant store: engine key kind %r is not known to Crew; keeping it in this"
        " engine's memory only, so it is not saved across sessions",
        kind,
    )


#: A refused key's last segment is named in the refusal only when it has this
#: shape, so an engine/gateway kind mismatch shows in gateway.log while an
#: arbitrary key (which could carry anything) is never echoed.
_KIND_LABEL_RE = re.compile(r"\A[a-z][a-z0-9-]{0,31}\Z")


def _namespace_refusal(key: str) -> SecretStorageRefused:
    """The refusal for a *key* outside the namespace, naming its kind when safe."""
    if key.startswith(_KEY_PREFIX):
        kind = key.rsplit(".", 1)[-1]
        if _KIND_LABEL_RE.match(kind) is not None:
            return SecretStorageRefused(f"key kind {kind!r} is outside the MCP sign-in namespace")
    return SecretStorageRefused("key is outside the MCP sign-in namespace")


def with_secret_storage(capabilities: dict[str, Any]) -> dict[str, Any]:
    """A copy of *capabilities* that also declares ``_meta.kiro.secretStorage``.

    A copy, never the argument: the harness hands out a module constant, and
    mutating it would turn the declaration on for every later spawn.
    """
    caps = copy.deepcopy(capabilities)
    caps.setdefault("_meta", {}).setdefault("kiro", {})["secretStorage"] = True
    return caps


class _SavedEntries:
    """One snapshot of the grant vault, opened entry by entry."""

    def __init__(self, vault: Any, entries: Mapping[str, Any]) -> None:
        self._vault = vault
        self._entries = entries
        #: The entries :meth:`client` opened, each once, for the read audit.
        self.opened: list[str] = []

    def __contains__(self, name: str) -> bool:
        return name in self._entries

    def revision(self, name: str) -> str | None:
        from kiro_crew.secrets.vault import entry_revision

        return entry_revision(self._entries[name]) if name in self._entries else None

    def client(self, name: str) -> str | None:
        """The registration saved as *name*; ``None`` when absent or it does not open.

        One that does not open is no use to its tokens either, so it is no client.
        """
        from cryptography.exceptions import InvalidTag

        if name not in self:
            return None
        key = self._vault._get_or_create_key()  # noqa: SLF001
        try:
            opened = self._vault._default_field(name, self._entries[name], key)  # noqa: SLF001
        except (ValueError, InvalidTag):
            return None
        if name not in self.opened:
            self.opened.append(name)
        return str(opened.reveal())

    def same_client(self, name: str, value: str) -> bool | None:
        """Whether *name* holds *value*'s client; ``None`` when it cannot be told."""
        client = self.client(name)
        return None if client is None else _same_client(client, value)

    def has_its_tokens(self, names: _SignInNames) -> bool:
        """Whether tokens are saved beside ``names.client``.

        The other pair's tokens count while their own client entry is absent or
        holds the same client: the engine moves a registration to the other name,
        deletes the first and leaves the tokens.
        """
        if names.tokens in self or names.other_tokens not in self:
            return names.tokens in self
        if names.other_client not in self:
            return True
        return _same_client(self.client(names.client), self.client(names.other_client))

    def served(self, names: _SignInNames) -> str | None:
        """The client a read of ``names.client`` is given: one its tokens are saved with."""
        return self.client(names.client) if self.has_its_tokens(names) else None

    def takes(self, names: _SignInNames, value: str) -> bool:
        """Whether *value* may be saved as ``names.client`` now, before new tokens.

        Only the client a read is already given, under this name or, for a move,
        under the other. Tokens saved under this name keep their own client.
        """
        if names.tokens in self:
            beside = self.client_beside(names)
            return beside is not None and self.same_client(beside, value) is True
        return any(_same_client(value, self.served(n)) for n in (names, names.other))

    def client_beside(self, names: _SignInNames) -> str | None:
        """The name of the client saved beside ``names.tokens``: the inverse."""
        if names.client in self:
            return names.client
        if names.other_client in self and names.other_tokens not in self:
            return names.other_client
        return None

    def pair(self, names: _SignInNames, value: str, client: str | None) -> dict[str, str | None]:
        """What saving the tokens *value* with *client* writes, as ``change`` takes it.

        No *client* is a sign-in without a registration (a configured
        ``clientId``), so no saved client may stay beside its tokens. The client a
        move left under this name goes back beside the tokens it obtained.
        """
        entries = {names.tokens: value, names.client: client}
        moved = self.client_beside(names.other) == names.client
        if moved and names.other_tokens in self:
            entries[names.other_client] = self.client(names.client)
        elif client is None and names.other_tokens not in self:
            entries[names.other_client] = None
        return entries


class _NothingToWrite(Exception):
    """Leaves the vault's read-modify-write with the file as it was."""


class McpGrantStore:
    """The dedicated vault holding persisted MCP client registration and ``tokens`` entries."""

    def __init__(self, data_home: str | Path) -> None:
        from kiro_crew.mcp_grant_kas import grant_store_root
        from kiro_crew.secrets import SecretVault

        # One layout, shared with the Connections probe's name-only presence check.
        self._root = grant_store_root(data_home)
        self._kas_dir = self._root.parent
        self._vault = SecretVault(self._root)

    def _assert_unlinked(self) -> None:
        """Refuse to work through a linked ``kas``, ``mcp-grants`` or ``.vault`` dir.

        Before a directory first exists, a link planted at its name could point the
        key file and ciphertext somewhere agent-readable. Same check as the Kiro
        sign-in store makes for ``kas`` and ``kas/.vault``.
        """
        from kiro_crew.platform_compat import is_link_or_junction

        for path in (self._kas_dir, self._root, self._root / ".vault"):
            if is_link_or_junction(path):
                raise SecretStorageRefused("MCP grant store directory is a link")

    def get(self, key: str) -> tuple[str, str] | None:
        """``(value, revision)`` stored for *key*, or ``None``. Blocking.

        The revision is a digest of the stored ciphertext, never of the value.
        """
        self._assert_unlinked()
        found = self._vault.get_with_revision(key)
        return None if found is None else (found[0].reveal(), found[1])

    def saved_client(self, names: _SignInNames) -> tuple[str, str] | None:
        """``(value, revision)`` of ``names.client`` while its tokens are saved. Blocking.

        Both are read from one snapshot. A client with no tokens beside it is
        ``None``: no sign-in uses it, and its server may have dropped it since.
        """
        self._assert_unlinked()
        saved = _SavedEntries(self._vault, self._vault._load_entries())  # noqa: SLF001
        try:
            value = saved.served(names)
        finally:
            self._audit(saved)
        return None if value is None else (value, saved.revision(names.client) or "")

    async def change(
        self, decide: Callable[[_SavedEntries], dict[str, str | None]]
    ) -> dict[str, str | None]:
        """Write what *decide* answers, in one vault write; return the new revisions.

        *decide* sees the entries under the vault's cross-process lock and maps
        each name to its new value, or to ``None`` to remove it. All of it lands
        or none does, and an answer that changes nothing leaves the file alone.
        """
        return await asyncio.to_thread(self.change_sync, decide)

    def change_sync(
        self, decide: Callable[[_SavedEntries], dict[str, str | None]]
    ) -> dict[str, str | None]:
        """:meth:`change` for a caller already off the event loop. Blocking."""
        self._assert_unlinked()
        return self._change_sync(decide)

    def _change_sync(
        self, decide: Callable[[_SavedEntries], dict[str, str | None]]
    ) -> dict[str, str | None]:
        from kiro_crew.secrets.vault import entry_revision

        vault = self._vault
        revisions: dict[str, str | None] = {}
        seen: list[_SavedEntries] = []

        def _mutate(entries: dict[str, Any]) -> dict[str, Any]:
            saved = _SavedEntries(vault, entries)
            seen.append(saved)
            changed = dict(entries)
            for name, value in decide(saved).items():
                if value is not None:
                    changed[name] = vault._encrypt_entry(name, value.encode())  # noqa: SLF001
                    revisions[name] = entry_revision(changed[name])
                elif changed.pop(name, None) is not None:
                    revisions[name] = None
            if not revisions:
                raise _NothingToWrite
            return changed

        try:
            vault._write_store(_mutate)  # noqa: SLF001
        except _NothingToWrite:
            pass
        finally:
            for saved in seen:
                self._audit(saved)
        return revisions

    @staticmethod
    def _audit(saved: _SavedEntries) -> None:
        """Put every entry *saved* opened on record, whatever came of the read."""
        from kiro_crew.secrets.vault import _note_reads

        if saved.opened:
            _note_reads(saved.opened)

    async def store(self, key: str, value: str) -> str:
        """Store *value*; return the revision of the entry this call wrote."""
        await asyncio.to_thread(self._assert_unlinked)
        return await self._vault.set_with_revision(key, value)

    async def store_if_revision(self, key: str, value: str, revision: str | None) -> str | None:
        """Store *value* only while *key* still has *revision* (``None``: only if absent).

        Returns the written entry's revision, or ``None`` when nothing was written.
        """
        await asyncio.to_thread(self._assert_unlinked)
        return await asyncio.to_thread(self._vault.set_if_revision_sync, key, value, revision)

    async def store_together(
        self, values: dict[str, str], again: Mapping[str, str | None] | None = None
    ) -> dict[str, str | None]:
        """Store one server's *values*, its tokens among them, in one vault write.

        All land or none does, and each tokens entry is saved with the client in
        *values* as :meth:`_SavedEntries.pair` says. Returns the new revisions.

        *again* maps the tokens entries an earlier write already saved to their
        revisions. One whose revision differs was refreshed or cleared by
        another engine since: that sign-in, client included, is left as it is.
        """
        again = again or {}

        def decide(saved: _SavedEntries) -> dict[str, str | None]:
            entries: dict[str, str | None] = {}
            for name, value in values.items():
                names = _sign_in_names(name)
                if names is None:
                    entries[name] = value
                elif name == names.tokens:
                    if name in again and saved.revision(name) != again[name]:
                        continue
                    entries.update(saved.pair(names, value, _client_in(values, names)))
            return entries

        return await self.change(decide)

    async def delete(self, key: str, revision: str | None = None) -> bool:
        """Delete *key*; with *revision*, only while the entry still has it.

        ``False`` when *revision* does not name the stored entry; ``True``
        otherwise, which without a revision does not mean an entry existed.
        """
        await asyncio.to_thread(self._assert_unlinked)
        if revision is None:
            await self._vault.delete(key)
            return True
        return await self._vault.delete_if_revision(key, revision)


def default_grant_store() -> McpGrantStore:
    """The gateway's one grant store, under the data home."""
    from kiro_crew.config.paths import data_home

    return McpGrantStore(data_home())


class SecretStorageServer:
    """Answers one engine process's ``_kiro/secret/*`` requests.

    One per spawned engine: its in-memory half (``verifier`` / ``discovery``)
    must die with that process, as the engine's own memory store would. Like
    that store it has no entry cap: the engine is the host's own child process,
    and each value is still capped at :data:`MAX_VALUE_CHARS`.

    Several engine processes share one persisted grant. A process whose refresh
    fails clears what it read, and that must not erase a fresh grant another
    process stored since. So the server remembers, per persisted key, the
    revision this process last read or wrote (``None``: it read nothing), and a
    delete removes only that entry. A key this process never touched is deleted
    outright: it holds no copy that could be stale.

    When it next authorizes after a read (before it refreshes), the engine
    re-saves the sign-in it read: the same access and refresh token, new
    timestamps. If another process refreshed in between, writing it would put a
    spent refresh token back over the live one. So the server remembers, per
    sign-in key, a digest of the token pair this process last read or wrote,
    and a store of that same pair is answered as saved but not written: the
    saved entry (or its absence) and its timestamps stay as they are, and so
    does the revision a delete checks, the one this process last read or wrote.
    Where the server takes a refresh token once, the engine's refresh with the
    spent one is refused and it reads the saved sign-in again. Every other store
    is written, the last writer winning.

    Saved tokens always sit beside the client registration that obtained them. A
    registration is kept in memory until its tokens arrive and both are written
    at once, so each engine's save is a whole pair, and a saved client with no
    tokens beside it is no sign-in's: a read answers none for it and the engine
    registers again. No read writes, and neither delete can part a pair another
    engine saved.

    A process signing in afresh while a saved sign-in may still be in use keeps
    that server's entries apart from the vault (:meth:`keep_apart`) until its own
    sign-in is saved or the hold is released with no unsaved sign-in held
    (:meth:`release_apart`), so an unfinished sign-in leaves the saved one as it was.
    A process kept for a refresh it may have sent writes only over the entries it
    read (:meth:`write_over_seen_only`).
    """

    def __init__(
        self, store: McpGrantStore | None = None, *, signs_in_organization: bool = False
    ) -> None:
        self._store = store if store is not None else default_grant_store()
        self._shared_root = str(self._store._root)  # noqa: SLF001
        # The engine the owner started from the organization sign-in row: its
        # store is the new sign-in, kept past a sign-out marker, which it lifts.
        self._signs_in_organization = signs_in_organization
        self._memory: dict[str, str] = {}
        self._seen: dict[str, str | None] = {}
        # Per sign-in key, a digest of the token pair in the entry this process
        # last read or wrote. Absent and ``None`` both mean nothing to compare.
        self._seen_pair: dict[str, str | None] = {}
        # The reader loop answers each request in its own task, so two requests
        # for one key can overlap; each persisted key's read-or-write and the
        # revision it records happen under its sign-in's lock. Bounded by the
        # namespace: one lock per sign-in this engine process has touched.
        self._locks: dict[str, asyncio.Lock] = {}
        # The last read outcome logged per ``tokens`` key, so an engine that asks
        # again with the same answer adds no line. Bounded like ``_locks``.
        self._logged_read: dict[str, str] = {}
        # Per client entry name: the registration this process was last given or
        # made (``_held``), the one it showed a person a link for, until that
        # sign-in ends or this process finds saved tokens (``_shown``), and the
        # last one it held at all (``_used``), which a delete leaves in place.
        self._held: dict[str, str] = {}
        self._shown: dict[str, str] = {}
        self._used: dict[str, str] = {}
        # The client entry names whose held registration was shown in a link, by this
        # engine or another. Stored once more, it is not handed on.
        self._linked: set[str] = set()
        # Per client entry name, the registration whose store is under way: a link
        # shown meanwhile finds it here.
        self._storing: dict[str, str] = {}
        _ENGINES.add(self)
        # Registrations this process gave up that stay saved for their tokens, as
        # (client entry name, registration).
        self._given_up: set[tuple[str, str]] = set()
        # Persisted keys answered from ``_memory`` instead of the vault, until a
        # write of a tokens entry among them lands (:meth:`keep_apart`) or their
        # hold is released with no unsaved sign-in of theirs (:meth:`release_apart`).
        self._kept_apart: frozenset[str] = frozenset()
        # The hold each kept-apart name belongs to: the token of the last
        # :meth:`keep_apart` that named it, and the number the next one gets.
        self._apart_owner: dict[str, int] = {}
        self._apart_tokens = 0
        # Names a keep_apart took over from a hold still on them: a sign-in landing
        # on one ends no hold. A delete of the name, or the end of its hold, clears it.
        self._taken_over: set[str] = set()
        # Whether a persisted store or delete lands only over the entry this
        # process last read or wrote (:meth:`write_over_seen_only`).
        self._over_seen_only = False

    def write_over_seen_only(self) -> None:
        """From now on read, write or delete a persisted entry only while it is the one seen.

        Seen: the entry this process last read or wrote, or none if it read none. So
        a sign-in another process completed meanwhile is never refreshed, replaced
        or removed by this one: a get of it answers none.
        """
        self._over_seen_only = True

    def keep_apart(self, names: Iterable[str]) -> int:
        """Keep the vault entries *names* (one server's saved sign-in) apart from the vault.

        From now on a get of one answers from this process's memory, so the engine
        starts with no saved sign-in and asks for one. A delete, as the reset
        before a sign-in sends for every credential, touches only that memory. A
        store goes there too, except the first store of a ``tokens`` or
        ``kiro-path-tokens`` entry: that is the completed sign-in, so it and every
        entry held for its server are written to the vault in one write
        (:meth:`McpGrantStore.store_together`), and once that write succeeds that
        server's names are served from the vault again. The deletes stay in
        memory: a vault entry the new sign-in does not store again stays as it
        was, except a client no saved tokens belong to any more. Names kept apart for other servers stay so. An earlier hold's sign-in
        stored after this call took its names over, and before this hold's delete
        of it or its release, is written to the vault but ends no hold.

        Returns the hold's token for :meth:`release_apart`. A later call naming
        the same names takes them over, so this token then releases none of them.
        """
        self._apart_tokens += 1
        held = frozenset(names)
        self._taken_over |= {name for name in held if name in self._apart_owner}
        self._apart_owner.update(dict.fromkeys(held, self._apart_tokens))
        self._kept_apart |= held
        return self._apart_tokens

    def release_apart(self, token: int) -> None:
        """Serve the names the hold *token* still owns from the vault again.

        Their entries held in memory are dropped, so a get reads the vault's
        entry, whoever wrote it since. A name a later :meth:`keep_apart` took
        over, or whose server's sign-in was saved, is not this hold's any more
        and is left alone. So is a server whose tokens store is being written,
        or was stored and its write failed: dropping that sign-in would hand the
        engine the vault's old one, so the server's names stay apart, as a failed
        write leaves them, until a write of a sign-in for it lands. The hold's
        takeover marks end here, so that write ends what is left of it.
        """
        owned = {name for name, owner in self._apart_owner.items() if owner == token}
        signed_in = {
            _server_of(name)
            for name in owned
            if self._writing(name) or (_is_sign_in_key(name) and name in self._memory)
        }
        released = {name for name in owned if _server_of(name) not in signed_in}
        for name in released:
            del self._apart_owner[name]
            self._memory.pop(name, None)
        self._kept_apart -= released
        self._taken_over -= owned

    def holds_apart(self, names: Iterable[str]) -> bool:
        """Whether any of *names* is kept apart from the vault now (:meth:`keep_apart`)."""
        return any(name in self._kept_apart for name in names)

    async def holds_unread_sign_in(self, mcp_url: str) -> bool:
        """Whether the vault holds a sign-in for *mcp_url* this process never read or wrote.

        One saved elsewhere since this engine last read, which its last connect cannot
        have used. Told by each entry's revision, so nothing is decrypted. False while
        this engine would not be given that entry: its names are kept apart, or it
        reads only entries it saw.
        """
        apart = self.holds_apart(mcp_grant_kas.kas_saved_sign_in_names(mcp_url))
        if apart or self._over_seen_only:
            return False
        if await mcp_grant_kas.kas_grant_observed(mcp_url) is not True:
            return False
        root = Path(self._shared_root)
        saved = await asyncio.to_thread(mcp_grant_kas.kas_grant_revisions, mcp_url, store_root=root)
        return any(self._seen.get(name) != revision for name, revision in saved.items())

    def _writing(self, key: str) -> bool:
        """Whether *key* is a sign-in whose store is being written: it holds its lock.

        A request for a kept-apart name holds the lock across an await only there.
        """
        lock = self._locks.get(key)
        return _is_sign_in_key(key) and lock is not None and lock.locked()

    def link_shown(self, url: str) -> None:
        """A person was shown the consent link *url*: stop sharing its registration.

        Only this engine keeps it, for the sign-in under way. The link names no
        server, so the entries are those this engine holds the link's client for.
        """
        try:
            ids = parse_qs(urlsplit(url).query).get("client_id", [])
        except ValueError:
            return  # No link anyone can open, so it names no client.
        for name, value in (*self._held.items(), *self._storing.items()):
            if _client_id(value) in ids and (names := _sign_in_names(name)) is not None:
                self._shown[name] = value
                for entry in (names.client, names.other_client):
                    if _same_client(_SHARED_CLIENTS.get(self._shared_at(entry)), value):
                        del _SHARED_CLIENTS[self._shared_at(entry)]
                    for engine in _ENGINES:
                        if engine._shared_at(entry) == self._shared_at(entry):
                            if _same_client(engine._held.get(entry), value):
                                engine._linked.add(entry)

    def _shared_at(self, name: str) -> tuple[str, str]:
        return (self._shared_root, name)

    def _hold(self, name: str, value: str) -> None:
        if not _same_client(self._held.get(name), value):
            self._linked.discard(name)
        self._held[name] = self._used[name] = value
        # An engine that uses a client again has not given it up.
        self._given_up -= self._gave_up(name, value)

    def _gave_up(self, name: str, value: str) -> set[tuple[str, str]]:
        """The entries of ``_given_up`` that are *value*'s client under *name*."""
        return {(n, v) for n, v in self._given_up if n == name and _same_client(v, value)}

    def _log_read(self, key: str, outcome: str, client_key_outcome: str) -> None:
        subject = _log_subject(key)
        if _is_secret_key(key):
            outcome = client_key_outcome
        if subject is None or self._logged_read.get(key) == outcome:
            return
        self._logged_read[key] = outcome
        logger.info("%s: %s", subject, outcome)

    async def answer(self, method: str, params: Any) -> dict[str, Any]:
        """Build the result for one secret request, or raise :class:`SecretStorageRefused`."""
        if not isinstance(params, dict):
            raise SecretStorageRefused("params must be an object")
        key = params.get("key")
        if not isinstance(key, str):
            raise SecretStorageRefused("key is outside the MCP sign-in namespace")
        key = _OWNER_PREFIX_RE.sub("", key, count=1)
        if (match := _KEY_RE.match(key)) is not None:
            kind = match.group(1)
            if kind not in _KNOWN_KINDS:
                # A kind a newer engine added: serve it from memory rather than
                # fail the connection, and say so once. Only a plain label is
                # accepted (and named), so a key never echoes arbitrary text.
                if _KIND_LABEL_RE.match(kind) is None:
                    raise _namespace_refusal(key)
                _warn_unknown_kind(kind)
            persisted = kind in _PERSISTED_KINDS
        elif (
            _IDP_SESSION_RE.match(key) is not None
            or _CLIENT_SECRET_RE.match(key) is not None
            or _CLIENT_SECRET_ISSUER_RE.match(key) is not None
        ):
            persisted = True
        else:
            raise _namespace_refusal(key)

        if persisted:
            # One lock per sign-in, not per entry: a save writes the pair. An entry
            # kept apart has its own, so it is answered while its sign-in is written.
            names = _sign_in_names(key)
            while True:
                apart = key in self._kept_apart
                lock_name = key if apart or names is None else names.server
                async with self._locks.setdefault(lock_name, asyncio.Lock()):
                    if (key in self._kept_apart) == apart:
                        return await self._answer_key(method, key, params, persisted)
        return await self._answer_key(method, key, params, persisted)

    async def _answer_key(
        self, method: str, key: str, params: dict[str, Any], persisted: bool
    ) -> dict[str, Any]:
        apart = key in self._kept_apart
        if method == METHOD_SECRET_GET:
            value = self._memory.get(key) if apart else await self._get(key, persisted)
            return {} if value is None else {"value": value}
        if method == METHOD_SECRET_STORE:
            value = params.get("value")
            if not isinstance(value, str):
                raise SecretStorageRefused("value must be a string")
            if len(value) > MAX_VALUE_CHARS:
                raise SecretStorageRefused("value is too large")
            if apart:
                await self._store_kept_apart(key, value)
            else:
                await self._store_value(key, value, persisted)
            return {}
        if method == METHOD_SECRET_DELETE:
            self._memory.pop(key, None)
            if apart:
                self._taken_over.discard(key)
                # As a delete of the saved entry does: the engine is done with it.
                self._held.pop(key, None)
                self._shown.pop(key, None)
            elif persisted:
                await self._delete_persisted(key)
            return {}
        raise SecretStorageRefused("unknown secret method")

    async def _store_kept_apart(self, key: str, value: str) -> None:
        """Hold *value* in memory; a tokens entry writes what is held to the vault.

        Everything held for that server (the names sharing its connection hash)
        goes in one vault write, so the new tokens and their registration land
        together or not at all; an entry changed during a write goes in the next
        one. Until no entry is left to write, a get of a held name is answered from
        memory, never from the vault's old entry. A failed write leaves the names
        kept apart and held; a write that lands ends their hold, so no
        :meth:`release_apart` reaches them. Not while a newer :meth:`keep_apart`
        took *key* over and has neither deleted it nor been released: that hold
        stays on.
        """
        self._memory[key] = value
        if not _is_sign_in_key(key):
            return
        server = _server_of(key)
        group = {name for name in self._kept_apart if name.startswith(server)} | {key}
        written: dict[str, str] = {}
        landed: dict[str, str] = {}
        revisions: dict[str, str | None] = {}
        while changed := {
            name: self._memory[name]
            for name in sorted(group)
            if name in self._memory and written.get(name) != self._memory[name]
        }:
            # With what was written before: tokens are always saved with their client.
            held = {**written, **changed}
            again = {n: r for n, r in revisions.items() if n in written and n not in changed}
            saved = await self._guarded(self._store.store_together(held, again))
            self._seen.update(saved)
            revisions.update(saved)
            written = held
            if key in saved:
                landed = held
        for name in written:
            self._memory.pop(name, None)
        if (names := _sign_in_names(key)) is not None:
            self._signed_in(names, _client_in(landed, names))
        if key not in self._taken_over:
            self._kept_apart -= group
            self._taken_over -= group
            for name in group:
                self._apart_owner.pop(name, None)
        self._seen_pair[key] = _token_pair_digest(value)
        if (subject := _log_subject(key)) is not None:
            logger.info("%s: sign-in saved", subject)

    async def _get(self, key: str, persisted: bool) -> str | None:
        if not persisted:
            return self._memory.get(key)
        names = _sign_in_names(key)
        if names is not None and key == names.client:
            return await self._get_client(names)
        try:
            found = await self._guarded(asyncio.to_thread(self._store.get, key))
        except SecretStorageRefused:
            self._log_read(key, "saved sign-in not read (store error)", "not read (store error)")
            raise
        if self._over_seen_only and (None if found is None else found[1]) != self._seen.get(key):
            # Not the entry this process last read or wrote: another process's,
            # which this one must not refresh or clear (write_over_seen_only).
            self._log_read(
                key,
                "saved sign-in not read: it is no longer the one this engine last read or saved",
                "not read: no longer the one this engine last read or saved",
            )
            return None
        if found is None:
            self._seen[key] = None
            self._seen_pair.pop(key, None)
            self._log_read(key, "no saved sign-in, the server will ask to sign in", "none saved")
            return None
        value, self._seen[key] = found
        if names is not None:
            self._seen_pair[key] = _token_pair_digest(value)
            # This engine now uses the saved sign-in, so it needs that one's client.
            self._shown.pop(names.client, None)
            self._shown.pop(names.other_client, None)
        self._log_read(key, "saved sign-in found", "found")
        return str(value)

    async def _get_client(self, names: _SignInNames) -> str | None:
        """The client this engine's next step needs.

        That of the link it showed, whose code only that client can swap; else the
        saved client of the saved sign-in; else a shared one; else none.
        """
        key = names.client
        found = await self._guarded(asyncio.to_thread(self._store.saved_client, names))
        if self._over_seen_only and (None if found is None else found[1]) != self._seen.get(key):
            return None  # another process's (write_over_seen_only)
        shown = self._shown.get(key)
        if found is not None and not self._gave_up(key, found[0]):
            if shown is None or _same_client(shown, found[0]):
                value, self._seen[key] = found
                self._hold(key, value)
                return str(value)
        self._seen[key] = None
        client = shown or _SHARED_CLIENTS.get(self._shared_at(key))
        if client is None:
            self._held.pop(key, None)
            return None
        self._hold(key, client)
        return client

    async def _store_client(self, names: _SignInNames, value: str) -> None:
        """Keep a registration until its tokens arrive.

        The client of saved tokens is written now: the engine moves a saved
        registration to the other name and then deletes the first. Saved under this
        name already, it stays as it is: a new revision would make another engine's
        delete of it miss. A saved client no read is given does not count, or the new
        one would be given to nobody. A store that fails leaves the registration held
        before: the engine is taken to give up a sign-in whose store was refused.
        """
        key = names.client
        both = (key, names.other_client)
        kept: dict[str, str | None] = {}

        def decide(saved: _SavedEntries) -> dict[str, str | None]:
            if not saved.takes(names, value) or self._replaced(saved, key):
                return {}
            if saved.same_client(key, value):
                kept[key] = saved.revision(key)
                return {}
            return {key: value}

        self._storing[key] = value
        try:
            revisions = await self._guarded(self._store.change(decide)) or kept
        finally:
            del self._storing[key]
        self._hold(key, value)
        # By id, as the link names it: its code is still swapped by this one.
        shown = [self._shown[name] for name in both if name in self._shown]
        if _client_id(value) in map(_client_id, shown):
            self._shown[key] = value
        else:
            self._shown.pop(key, None)
        if revisions:
            self._seen.update(revisions)
            return
        self._seen.setdefault(key, None)
        linked = any(n in self._linked and _same_client(self._held.get(n), value) for n in both)
        # Held and shown in a link: stored again, not registered again, so it may
        # be the one that link was refused for.
        if key not in self._shown and not linked:
            _SHARED_CLIENTS[self._shared_at(key)] = value

    async def _store_tokens(self, names: _SignInNames, value: str) -> bool:
        """Save the tokens and the client that obtained them in one write.

        ``False`` when nothing was written: the saved tokens are not the ones this
        engine saw (:meth:`write_over_seen_only`).
        """
        client = _client_in(self._held, names)

        def decide(saved: _SavedEntries) -> dict[str, str | None]:
            if self._replaced(saved, names.tokens):
                return {}
            entries = saved.pair(names, value, client).items()
            return {n: v for n, v in entries if v is not None or not self._replaced(saved, n)}

        revisions = await self._guarded(self._store.change(decide))
        self._seen.update(revisions)
        if revisions:
            self._signed_in(names, client)
        return bool(revisions)

    def _signed_in(self, names: _SignInNames, client: str | None) -> None:
        """This engine's sign-in with *client* was saved: it holds that client only."""
        for name in (names.client, names.other_client):
            self._shown.pop(name, None)
            _SHARED_CLIENTS.pop(self._shared_at(name), None)
            if client is None:
                self._held.pop(name, None)
        if client is not None:
            self._hold(names.client, client)

    def _touched(self, key: str) -> bool:
        """Whether a write of *key* is checked against the entry this engine saw."""
        return key in self._seen or self._over_seen_only

    def _replaced(self, saved: _SavedEntries, key: str) -> bool:
        """Whether *key* is another process's, for one that writes over seen entries only."""
        return self._over_seen_only and saved.revision(key) != self._seen.get(key)

    async def _store_value(self, key: str, value: str, persisted: bool) -> None:
        if not persisted:
            self._memory[key] = value
            return
        subject = _log_subject(key)
        if _CLIENT_SECRET_RE.match(key) is not None and await self._removed_on_row(key, value):
            logger.info("%s: not saved: removed on its MCP Servers row", subject)
            return
        lifting = None
        if _IDP_SESSION_RE.match(key) is not None and self._signs_in_organization:
            lifting = await self._signed_out_marker(key)
        elif _IDP_SESSION_RE.match(key) is not None and await self._signed_out(key):
            logger.info("organization sign-in: not saved: signed out on MCP Servers")
            return
        pair = _token_pair_digest(value) if _is_sign_in_key(key) else None
        if pair is not None and pair == self._seen_pair.get(key):
            logger.info(
                "%s: %s",
                subject,
                "sign-in not saved again: same tokens as this engine last read or saved",
            )
            return
        names = _sign_in_names(key)
        saved = True
        if lifting is not None:
            # The organization sign-in's own engine: the new sign-in and the lift
            # of the marker it was saved past land in one vault write, so a stop
            # between the two never leaves a saved sign-in no chat may renew. Only
            # that marker goes, so a sign-out landing meanwhile keeps its own.
            from kiro_crew import mcp_grant_kas

            marker = mcp_grant_kas.kas_idp_signed_out_marker_name(key)

            def decide(entries: _SavedEntries) -> dict[str, str | None]:
                # A sign-out that landed since the marker was read wrote a new
                # one: that sign-out wins, and nothing is written.
                if entries.revision(marker) != lifting:
                    return {}
                return {key: value, marker: None}

            written = await self._guarded(self._store.change(decide))
            if key not in written:
                logger.info("organization sign-in: not saved: signed out on MCP Servers meanwhile")
                return
            self._seen[key] = written[key]
        elif names is not None and key == names.client:
            await self._store_client(names, value)
        elif names is not None:
            saved = await self._store_tokens(names, value)
        elif not self._over_seen_only and not (
            # Any engine but the organization sign-in's own writes the organization
            # sign-in only over the entry it last read: a chat holding an older
            # sign-in never replaces one the owner signed in to since.
            _IDP_SESSION_RE.match(key) is not None
            and not self._signs_in_organization
        ):
            self._seen[key] = await self._guarded(self._store.store(key, value))
        else:
            revision = await self._guarded(
                self._store.store_if_revision(key, value, self._seen.get(key))
            )
            if revision is None:
                saved = False
            else:
                self._seen[key] = revision
        if not saved:
            if subject is not None:
                logger.info(
                    "%s: not saved: the saved entry is no longer the one this engine"
                    " last read or saved",
                    subject,
                )
            return
        if _CLIENT_SECRET_RE.match(key) is not None and await self._removed_on_row(key, value):
            # Removed while this write was on its way: the removal writes its
            # marker before it deletes anything, so a write it did not delete is
            # one that sees the marker here, and only this write's revision goes.
            await self._guarded(self._store.delete(key, self._seen[key]))
            self._seen[key] = None
            logger.info("%s: not kept: removed on its MCP Servers row", subject)
            return
        if (
            lifting is None
            and _IDP_SESSION_RE.match(key) is not None
            and await self._signed_out(key)
        ):
            # Signed out while this write was on its way: the sign-out writes its
            # marker before it deletes, so only this write's revision goes.
            await self._guarded(self._store.delete(key, self._seen[key]))
            self._seen[key] = None
            logger.info("organization sign-in: not kept: signed out on MCP Servers")
            return
        if _is_sign_in_key(key):
            self._seen_pair[key] = pair
        if subject is not None:
            logger.info("%s: %s", subject, "saved" if _is_secret_key(key) else "sign-in saved")

    async def _signed_out_marker(self, key: str) -> str | None:
        """The revision of *key*'s standing sign-out marker, or ``None`` when none stands."""
        from kiro_crew import mcp_grant_kas

        found = await self._guarded(
            asyncio.to_thread(self._store.get, mcp_grant_kas.kas_idp_signed_out_marker_name(key))
        )
        if found is None or found[0] != mcp_grant_kas.IDP_SIGNED_OUT:
            return None
        return found[1]

    async def _signed_out(self, key: str) -> bool:
        """Whether the owner signed out of this organization sign-in on MCP Servers.

        ``mint_kas_idp.forget_session`` leaves the marker; the organization
        sign-in's own engine lifts it once its new sign-in is saved.
        """
        from kiro_crew import mcp_grant_kas

        found = await self._guarded(
            asyncio.to_thread(self._store.get, mcp_grant_kas.kas_idp_signed_out_marker_name(key))
        )
        return found is not None and found[0] == mcp_grant_kas.IDP_SIGNED_OUT

    async def _removed_on_row(self, key: str, value: str) -> bool:
        """Whether the owner removed this very secret on its MCP Servers row.

        A hand-off that began before the removal can reach the engine after it;
        the marker the removal left for that value (``mcp_client_secret_store.clear``)
        keeps the engine from saving it again. Saving it again on the row, or a
        server config naming it, lifts that one marker.
        """
        from kiro_crew import mcp_client_secret_store as row_store

        digest = key.rsplit(".", 1)[1]
        found = await self._guarded(
            asyncio.to_thread(self._store.get, row_store.removed_key_for_digest(digest, value))
        )
        return row_store.is_fenced(None if found is None else found[0])

    async def _delete_client(self, names: _SignInNames) -> None:
        """Drop this engine's copy; remove the saved one only if no tokens need it.

        The saved one also goes when the other name holds the same client: that is
        the end of a move, and the tokens keep their client. Not when both names
        have tokens: each keeps its own copy.
        """
        key = names.client
        touched, revision = self._touched(key), self._seen.get(key)
        given_up: set[tuple[str, str]] = set()

        def decide(saved: _SavedEntries) -> dict[str, str | None]:
            if key not in saved or (touched and saved.revision(key) != revision):
                return {}
            if saved.has_its_tokens(names):
                value = saved.client(key)
                both = names.tokens in saved and names.other_tokens in saved
                if value is not None and (both or not saved.same_client(names.other_client, value)):
                    given_up.add((key, value))
                    return {}
            return {key: None}

        # Before this engine's own state, so a delete that failed can be retried.
        if not touched or revision is not None:
            await self._guarded(self._store.change(decide))
        # Here, not in ``decide``: it runs on a worker thread, and another server's
        # request may be reading the set on the loop.
        self._given_up |= given_up
        held = self._held.pop(key, None)
        self._shown.pop(key, None)
        # A delete before any read is a reset, so the shared one goes unseen too.
        if not touched or _same_client(_SHARED_CLIENTS.get(self._shared_at(key)), held):
            _SHARED_CLIENTS.pop(self._shared_at(key), None)
        self._seen[key] = None

    async def _delete_tokens(self, names: _SignInNames) -> str:
        """Remove the saved tokens if they are this engine's; return what was done.

        Not when they sit beside another client than the one this engine used: its
        refresh failed for its own client, which says nothing about these tokens.
        Their client goes too when it would pass for that of the other name's
        tokens, which were saved without one.
        """
        key = names.tokens
        touched, revision = self._touched(key), self._seen.get(key)
        used = self._used.get(names.client, self._used.get(names.other_client))
        outcome = ""

        def decide(saved: _SavedEntries) -> dict[str, str | None]:
            nonlocal outcome
            beside = saved.client_beside(names)
            if touched and saved.revision(key) != revision:
                outcome = _CLEAR_REPLACED
            elif used and beside and saved.same_client(beside, used) is False:
                outcome = _CLEAR_OTHER_CLIENT
            else:
                outcome = _CLEARED if touched else _CLEARED_UNCHECKED
                alone = names.other_tokens in saved and names.other_client not in saved
                if key in saved and alone:
                    return {key: None, names.client: None}
                return {key: None}
            return {}

        self._seen.update(await self._guarded(self._store.change(decide)))
        return outcome

    async def _delete_persisted(self, key: str) -> None:
        names = _sign_in_names(key)
        if names is not None and key == names.client:
            await self._delete_client(names)
            return
        if self._touched(key) and self._seen.get(key) is None:
            outcome = _CLEAR_NOTHING_HELD
        elif names is not None:
            outcome = await self._delete_tokens(names)
        elif key not in self._seen:
            await self._guarded(self._store.delete(key))
            outcome = _CLEARED_UNCHECKED
        elif await self._guarded(self._store.delete(key, self._seen[key])):
            outcome = _CLEARED
        else:
            outcome = _CLEAR_REPLACED
        # After a delete this process holds no copy: a repeat delete, before a
        # new read or write, is a no-op rather than an unconditional delete.
        self._seen[key] = None
        self._seen_pair.pop(key, None)
        # The only record of a clear: the branch tells this engine's own clear
        # from one by an engine that never read the sign-in.
        if (subject := _log_subject(key)) is not None:
            if _is_secret_key(key):
                outcome = outcome.replace("saved sign-in", "saved secret")
            logger.info("%s: %s", subject, outcome)

    @staticmethod
    async def _guarded(awaitable: Any) -> Any:
        """Await a vault call; turn any failure into a value-free refusal.

        A vault error's text can name a path; the engine gets only the category,
        and the local log gets only the exception type.
        """
        try:
            return await awaitable
        except SecretStorageRefused:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("MCP grant store failed (%s)", type(exc).__name__)
            raise SecretStorageRefused("MCP grant store error") from None

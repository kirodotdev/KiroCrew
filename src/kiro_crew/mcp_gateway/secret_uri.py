"""Resolve ``secret://NAME`` and ``secret://NAME#FIELD`` URIs in MCP server env.

At spawn time, env values matching the ``secret://`` scheme are resolved
against the local :class:`~kiro_crew.secrets.SecretVault`, and a name it does
not hold against the connected third-party backends, read-only
(:mod:`kiro_crew.secrets.backend`). Resolution is
in-memory only — the sidecar file on disk retains the raw URI template so
the secret is never persisted in plaintext outside the vault. The optional
``#FIELD`` picks one field of a typed item (:mod:`kiro_crew.secrets.items`);
without it the item's default field is used, so a reference to a plain
secret reads as it always did.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from kiro_crew.mcp_utils import mcp_server_alias
from kiro_crew.secrets import SecretVault
from kiro_crew.secrets.items import ItemError, parse_reference, resolve_field
from kiro_crew.secrets.vault import SecretValue

if TYPE_CHECKING:
    from kiro_crew.secrets.backend import SecretBackend

logger = logging.getLogger(__name__)


def _backend_split(whole: str) -> tuple[str, Optional[str]]:
    """``(title, field)`` of a reference read against a backend: split at the LAST ``#``.

    A field name never holds ``#``, a provider title may. The local vault keeps
    :func:`parse_reference`'s first-``#`` split, which its stored names rely on.
    """
    title, sep, field = whole.rpartition("#")
    return (title, field) if sep else (whole, None)


def _audit_remote(backend: SecretBackend, names: list[str], outcome: str, error: str) -> None:
    """One SEL row per backend a resolve asked: the names asked, never a value."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="gateway",
            operation="secrets_backend_resolve",
            outcome=outcome,
            source="gateway",
            resources=f"{backend.id}:" + ",".join(names),
            error=error,
        )
    except Exception:  # noqa: BLE001 -- the audit must never change the outcome
        logger.debug("SEL audit for a password manager resolve failed", exc_info=True)


#: Scheme prefix for a vault secret reference. Single source of truth: the
#: importer (``kiro_crew.secrets.migrate``) writes references with this prefix
#: and the source-provider check reads it, so both import it from here rather
#: than re-spelling the literal.
SECRET_URI_PREFIX = "secret://"
_SECRET_URI_PREFIX = SECRET_URI_PREFIX  # internal alias for existing call sites

#: Validation accepts EVERY name the vault write path can store, rejecting
#: only what can never round-trip: the empty name and names with
#: leading/trailing whitespace (``api_secrets_set`` ``.strip()``s the name
#: before storing, so such a reference can never match a stored entry — see
#: ``kiro_crew.dashboard.handlers.secrets``). No character-class policy is
#: applied here: an interior space, control, format, or private-use character
#: is storable, so refusing it would strand a real vault entry and abort MCP
#: spawn for a name the product's own write path accepted. The log-injection
#: concern that motivates charset filtering is closed at the SINK instead:
#: no error or log line raised by this module ever echoes the secret name —
#: every message names only the operator-declared env-var KEY. With nothing
#: echoed, a hostile name (bidi override, newline, zero-width) has no text to
#: forge.


def secret_reference_keys(env: object) -> list[str]:
    """The env-var KEYS of *env* whose value is a ``secret://`` reference, sorted.

    The one predicate every launch path asks before it hands an env block to a
    child it does not resolve itself. :func:`resolve_secret_uris` -- run on the
    gateway's backend spawn -- is the only resolver, so any other path that would
    start the server must refuse instead: passing the literal reference through
    makes the server start with a wrong credential rather than fail.

    Returns KEYS only, never a value or a secret name, so a caller may name them
    in a log line or an error (see the note below on why names are never echoed).
    Anything that is not a mapping of strings answers ``[]``.
    """
    if not isinstance(env, Mapping):
        return []
    return sorted(
        str(key)
        for key, value in env.items()
        if isinstance(value, str) and value.startswith(SECRET_URI_PREFIX)
    )


def routed_for_secret_reference(name: str, routed: Collection[str]) -> bool:
    """True when server *name* counts as routed by *routed*, for a ``secret://`` server.

    The ONE answer to "does the gateway start this server", shared by the
    agent-spec rebuild (which withholds an unrouted server that carries a
    reference) and the overlay rewriter (which wraps a routed one). The two
    must agree exactly: a server the rebuild lets through and the rewriter
    leaves unwrapped launches with the literal reference, and one the rebuild
    withholds while the rewriter would wrap it stays off with nothing said.

    Matches the exact name, or the slash-free alias on both sides: the routing
    list (``mcp_gateway.stub_servers``) may hold a raw name (``npm:@acme/mcp``)
    while the rebuilt spec keys the same server by its alias (``acme-mcp``).
    """
    if name in routed:
        return True
    alias = mcp_server_alias(name)
    return any(mcp_server_alias(r) == alias for r in routed if isinstance(r, str))


def unresolved_reference_remedy(registry_mode: bool) -> str:
    """What to do about a server withheld because nothing resolves its ``secret://`` value.

    Routing is the fix only where it can be: under MCP registry mode
    (*registry_mode*) the gateway serves none of the user's own servers and a
    listed one runs the catalog's entry, and where the gateway does not run at
    all no reference is resolved either.
    """
    if registry_mode:
        return (
            "This install is MCP registry-governed (agent.mcp_registry_mode), and "
            "while that mode is on no secret:// reference is resolved for your own "
            "servers, routed or not, and only a server the organization's MCP "
            "registry lists runs: remove the server, or ask the registry's "
            "administrator to list it."
        )
    from kiro_crew.mcp_gateway import is_gateway_supported  # deferred: read at call time

    if is_gateway_supported():
        return (
            "Turn on routing for the server in MCP Management, approve its launch "
            "there and restart, so the gateway starts it and resolves the reference "
            "from the vault."
        )
    return (
        "The MCP gateway does not run on this platform, so no reference can be "
        "resolved here: put the credential in the env directly, or remove the "
        "server."
    )


def _is_valid_secret_name(name: str) -> bool:
    """True if *name* could round-trip through the vault's storage boundary.

    Rejects only the empty name and leading/trailing whitespace (the store
    ``.strip()``s names, so such a reference can never match a stored entry).
    Every storable name — including interior spaces and unusual Unicode — is
    accepted; hostile characters are neutralized by never echoing names in
    errors, not by refusing to resolve them.
    """
    return bool(name) and name == name.strip()


def resolve_secret_uris(
    env: dict[str, str], config_dir: Path, *, subject: str = "MCP server"
) -> tuple[dict[str, str], set[str]]:
    """Return a copy of *env* with ``secret://NAME`` values resolved.

    Returns ``(resolved_env, secret_keys)`` where *secret_keys* is the set
    of env-var names that held a ``secret://`` URI and now contain plaintext.
    The caller MUST clear these keys from the returned dict after the child
    process has been spawned (``exec`` copies them into the child's address
    space) so that plaintext secrets do not linger in parent-process memory.

    *subject* names WHOSE env mapping is being resolved, and appears in every
    error this function raises. It exists because this resolver is not
    MCP-only: the DeepSeek Harness's ``agent.deepseek_env`` runs through it too,
    and a refusal telling that operator about an "MCP server" would send them to
    the wrong configuration surface. It never carries a secret name or value --
    see the note on :func:`_is_valid_secret_name`.

    Non-matching values pass through unchanged. Any value beginning with the
    ``secret://`` scheme is treated as a secret reference — including
    ``secret://`` with an empty or malformed name, which fails closed with a
    :exc:`ValueError` rather than passing the literal template through into the
    child's environment. Raises :exc:`ValueError` when a referenced secret does
    not exist in the vault — failing closed prevents an MCP server from
    starting with a missing credential.

    All referenced secrets are read from the vault in a single batch
    (:meth:`SecretVault.get_many`), so K references cost one store load and one
    key read rather than K of each.

    This function is intentionally synchronous: vault reads are local
    filesystem I/O and the caller (gatewayd spawn path) is already in an
    async context that would need ``await asyncio.to_thread(...)`` for a
    blocking call — keeping this sync lets the caller wrap it once.
    """
    resolved: dict[str, str] = {}
    secret_keys: set[str] = set()

    # First pass: classify each env value. Validate every secret reference's
    # name BEFORE touching the vault so a malformed URI fails closed without a
    # store read. ``pending`` maps env-var key -> secret name to resolve.
    pending: dict[str, tuple[str, str, Optional[str]]] = {}
    for key, value in env.items():
        if not value.startswith(_SECRET_URI_PREFIX):
            resolved[key] = value
            continue

        whole = value[len(_SECRET_URI_PREFIX) :]
        secret_name, field = parse_reference(whole)
        if not _is_valid_secret_name(whole):
            # Do NOT echo the raw reference: a malformed name can carry
            # control characters (CWE-117 log injection) and this ValueError
            # propagates to the spawn path's logs unsanitised. Name only the
            # env-var key, which is operator-declared config.
            raise ValueError(
                f"{subject} env var {key!r} has a malformed secret:// "
                f"reference: the name after 'secret://' must be non-empty with "
                f"no leading or trailing whitespace (stored names are "
                f"stripped, so such a reference can never match). "
                f"Fix the reference, then store the secret under "
                f"Settings > Secrets in the dashboard (or migrate it with "
                f"`kirocrew secrets import`)."
            )
        pending[key] = (whole, secret_name, field)

    if not pending:
        return resolved, secret_keys

    # Loaded only when a reference needs resolving: an MCP server's tool listing
    # never reaches here, so the backend registry stays off its import budget.
    from kiro_crew.secrets import backend as secret_backends

    vault = SecretVault(config_dir)
    # The whole text wins when it is stored, so its NAME#FIELD reading is read
    # (and decrypted) only for a reference whose whole text is not stored: a
    # second batch, needed only when a field reference misses as a whole name.
    fetched = dict(vault.get_items_many(sorted({whole for whole, _, _ in pending.values()})))
    fallback = {
        name
        for whole, name, field in pending.values()
        if field is not None and name and fetched.get(whole) is None
    }
    if fallback:
        fetched.update(vault.get_items_many(sorted(fallback)))

    def local_item(whole: str, secret_name: str, field: Optional[str]):
        # An entry stored under the whole text wins: a name holding ``#`` from
        # before field references existed keeps resolving as it always did.
        if secret_backends.is_connection_item(whole) or secret_backends.is_connection_item(
            secret_name
        ):
            return None, field
        item = fetched.get(whole)
        if item is not None:
            return item, None
        return (fetched.get(secret_name) if field is not None else None), field

    # The local vault first; a name it does not hold is asked of the connected
    # backends, by the NAME part alone (a backend has no pre-field names to
    # keep). Asked only when a reference missed locally, so a person who
    # connected nothing pays nothing; protected names are never asked.
    # A provider title may hold ``#`` too (its pane offers
    # ``secret://TITLE#username`` for a title like ``AWS#work``), and a field
    # name never does. So the whole text is asked first and wins there as it
    # does locally; only when it missed is the title before the LAST ``#``
    # asked, in a second pass, so a duplicate base title cannot fail a
    # reference whose whole title is unique.
    misses = [
        whole
        for whole, name, field in pending.values()
        if local_item(whole, name, field)[0] is None
    ]
    remote: dict[str, tuple[str, SecretValue]] = {}
    if misses:
        try:
            remote = secret_backends.resolve_missing(vault, set(misses), _audit_remote)
            bases = (
                {
                    _backend_split(whole)[0]
                    for whole in misses
                    if whole not in remote
                    and "#" in whole
                    and not secret_backends.is_connection_item(whole)
                }
                - set(remote)
                - set(misses)
            )
            if bases:
                remote.update(secret_backends.resolve_missing(vault, bases, _audit_remote))
        except secret_backends.ResolveFailure as failure:
            # The env-var keys only, as everywhere here; never the names.
            asked = set(failure.names)
            keys = sorted(
                key for key, (w, n, f) in pending.items() if {w, _backend_split(w)[0]} & asked
            )
            name = failure.backend.display_name
            raise ValueError(
                f"{subject} env var(s) {', '.join(repr(k) for k in keys)} reference "
                f"a secret that is not in the local vault, and {name} could not be "
                f"read ({failure.error.code}): {failure.error} Check {name} under "
                f"Settings > Secrets."
            ) from None

    for key, (whole, secret_name, field) in pending.items():
        item, field = local_item(whole, secret_name, field)
        if item is None and not secret_backends.is_connection_item(secret_name):
            item = remote.get(whole)
            if item is not None:
                field = None
            elif "#" in whole and not secret_backends.is_connection_item(whole):
                title, field = _backend_split(whole)
                item = None if secret_backends.is_connection_item(title) else remote.get(title)
        if item is None:
            raise ValueError(
                f"{subject} env var {key!r} references a secret that does not "
                f"exist in the vault (read the referenced name from the env "
                f"mapping's own entry under {key!r}). "
                f"Store it under Settings > Secrets in the dashboard (or "
                f"migrate it with `kirocrew secrets import`)."
            )
        item_type, plaintext = item
        try:
            resolved[key] = resolve_field(item_type, plaintext.reveal(), field)
        except ItemError as exc:
            # Names only the env-var key and the reason code: the field text
            # after ``#`` is operator config but the secret name next to it is
            # not echoed anywhere (see _is_valid_secret_name).
            raise ValueError(
                f"{subject} env var {key!r} references a field the vault item "
                f"does not have ({exc.code}). A reference is secret://NAME or "
                f"secret://NAME#FIELD; a login has username, password, notes "
                f"and url, a note has text, a secret has value."
            ) from None
        secret_keys.add(key)

    return resolved, secret_keys


def header_secret_refs(headers: object) -> list[str]:
    """Names of the headers whose value carries a ``secret://`` reference.

    Only an MCP server's ``env`` is resolved against the vault. A remote server's
    ``headers`` are read by the session runtime as written, so a reference there
    reaches the server as literal text. Callers use this to say so instead of
    letting the request fail with an authorization error that names nothing.

    Accepts both shapes a header block takes in this codebase: the config mapping
    (``{"X-Api-Key": "secret://NAME"}``) and the ACP wire list
    (``[{"name": "X-Api-Key", "value": "secret://NAME"}]``). Anything else yields
    no names. Matches the prefix anywhere in the value, because a value such as
    ``Bearer secret://NAME`` is just as unresolved as a bare reference. Never
    returns a value or a secret name -- only the header names, in first-seen
    order and de-duplicated.
    """
    pairs: list[tuple[object, object]] = []
    if isinstance(headers, dict):
        pairs = list(headers.items())
    elif isinstance(headers, (list, tuple)):
        pairs = [
            (item.get("name"), item.get("value")) for item in headers if isinstance(item, dict)
        ]
    out: list[str] = []
    seen: set[str] = set()
    for name, value in pairs:
        if (
            isinstance(name, str)
            and name
            and isinstance(value, str)
            and _SECRET_URI_PREFIX in value
            and name not in seen
        ):
            seen.add(name)
            out.append(name)
    return out


#: The supported way to supply a remote server's header today, named in every
#: refusal so the reader has the fix and not only the fault. Limited to kiro-cli
#: on purpose: kiro-cli expands ``${VAR}`` / ``${env:VAR}`` in a remote server's
#: headers itself, while Crew hands the other backends their headers as written.
REMOTE_HEADER_ALTERNATIVE = (
    "On the kiro-cli backend, use ${env:NAME} in the header value and set NAME in "
    "the Kiro Crew .env file; kiro-cli expands it at session time. Other backends "
    "receive the header as written"
)

#: Bounds on the header names one refusal spells out. A header name is
#: config-derived text bound for a log line and a dashboard row.
_HEADER_NAME_CAP = 64
_HEADER_NAMES_SHOWN = 8


def display_header_names(names: list[str]) -> str:
    """Header names for a message: printable characters only, bounded, quoted."""
    shown = []
    for name in names[:_HEADER_NAMES_SHOWN]:
        clean = "".join(ch for ch in name if ch.isprintable())[:_HEADER_NAME_CAP]
        shown.append(repr(clean or "?"))
    text = ", ".join(shown)
    if len(names) > _HEADER_NAMES_SHOWN:
        text += f" (+{len(names) - _HEADER_NAMES_SHOWN} more)"
    return text


def remote_header_secret_ref_error(headers: object) -> str:
    """One sentence explaining why a remote server's header will not authenticate.

    Empty when no header carries a ``secret://`` reference. Names the headers,
    never their values or the referenced secret names.
    """
    names = header_secret_refs(headers)
    if not names:
        return ""
    noun = "Header" if len(names) == 1 else "Headers"
    return (
        f"{noun} {display_header_names(names)} use{'s' if len(names) == 1 else ''} a "
        "secret:// reference, which is not resolved for a remote server: secret "
        "references are resolved only in a stdio server's env, so the server would "
        f"receive the reference as written. {REMOTE_HEADER_ALTERNATIVE}."
    )

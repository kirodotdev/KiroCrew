"""Secrets vault management API handlers for the dashboard."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Callable, Sequence
from pathlib import Path

from aiohttp import web

from kiro_crew.config.loader import (
    CRED_FEISHU_APP_ID,
    CRED_JIRA_API_TOKEN,
    CRED_MICROSOFT_APP_ID,
    CRED_MICROSOFT_APP_TENANT_ID,
    CRED_OWNER_ID,
    CRED_WAKATIME_API_KEY,
    CRED_WAKATIME_OAUTH_CLIENT_SECRET,
    CRED_WAKATIME_OAUTH_TOKENS,
    CRED_WECOM_BOT_ID,
    MANAGED_VAULT_FIXED_CONSUMERS,
    VAULT_CHANNEL_CREDENTIAL_KEYS,
    EnvFileWideEncodingError,
    KiroCrewConfig,
    config_dir,
    jira_global_token_applicable,
    jira_host_token_name,
    normalize_jira_host,
    read_env_text,
)
from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG
from kiro_crew.dashboard.handlers._shared import _owner_denial_response
from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
from kiro_crew.dashboard.origin import is_direct_local_request
from kiro_crew.dashboard.source_providers.gerrit import (
    GLOBAL_CREDENTIAL_NAME as GERRIT_GLOBAL_CREDENTIAL_NAME,
)
from kiro_crew.dashboard.source_providers.gerrit import (
    host_credential_name as gerrit_host_credential_name,
)
from kiro_crew.platform_compat import is_link_or_junction
from kiro_crew.secrets import SecretVault, items
from kiro_crew.secrets.vault import parse_rotate_by

logger = logging.getLogger(__name__)

# C0 controls (\x00-\x1f), DEL + C1 controls (\x7f-\x9f), and the Unicode line
# (U+2028) / paragraph (U+2029) separators — EXCLUDING tab/LF/CR, which are given
# their familiar \n/\r/\t spellings before this pattern runs (listing them here
# would double-escape them). C1 bytes (e.g. CSI \x9b) drive a terminal and
# U+2028/U+2029 break a line in a Unicode-aware log viewer, so both are
# log-injection vectors that must be neutralized alongside C0/DEL.
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]")


def _sel():
    """Late-binding sel() for test monkeypatch compatibility (see agents.py)."""
    import kiro_crew.dashboard.handlers as _pkg

    return _pkg.sel()


_MANAGED_KIND_JIRA_HOST_TOKEN = "jira_host_token"
# A Gerrit ``username:HTTP password`` pair for one listed host. One kind for both
# the lone-host global name and the per-host names: every row names its host, so
# the panel labels it by host and the hex-suffixed vault name stays a detail.
_MANAGED_KIND_GERRIT_HTTP_CREDENTIAL = "gerrit_http_credential"
# A Connections pre-registered OAuth client secret (``connections/oauth_clients``).
_MANAGED_KIND_CONNECTIONS_CLIENT_SECRET = "connections_client_secret"
# WakaTime OAuth read-auth secrets, managed by the WakaTime OAuth flow (the
# client secret entered on Settings, the tokens entry minted by the flow). Listed only when stored, so a cleanup labels them by owner rather than
# reading them as stray user secrets.
_MANAGED_KIND_WAKATIME_OAUTH = "wakatime_oauth"


def _connections_client_secret_owned(name: str) -> web.Response | None:
    """Refuse a generic vault write to a Connections client secret or access token.

    Those entries are one half of a two-store record whose other half lives in
    ``config.json``, and every change to them must also rebuild the agent spec
    and withdraw the slug's in-flight mint -- the OAuth-client routes do all of
    that under one lock. A write through this generic route would change the
    vault half alone and leave the runtime projection on the old credential, so
    the panel lists these entries but does not edit them. A card's access token
    (``connections/access_token``) is the same: its other half is the server entry
    that refers to it. Returns the 409 to send, or ``None`` when the name is not
    one of ours.
    """
    from kiro_crew.connections.access_token import managed_access_token_names
    from kiro_crew.connections.oauth_clients import managed_client_secret_names

    slug, owner = managed_client_secret_names().get(name), "a Connections OAuth app"
    if slug is None:
        slug, owner = managed_access_token_names().get(name), "a Connections access token"
    if slug is None:
        return None
    return web.json_response(
        {
            "error": f"this secret belongs to {owner}; "
            "change it under Settings → Connections & MCP",
            "code": "managed_by_connections",
            "slug": slug,
        },
        status=409,
    )


def _wakatime_oauth_tokens_owned(name: str) -> web.Response | None:
    """Refuse a generic vault write or delete of the WakaTime OAuth tokens entry.

    The OAuth flow rotates that entry under its token-mutation lock; a write or
    delete here would skip the lock, so a refresh in flight could store the
    tokens straight back. Disconnect revokes and clears it under the lock.
    Returns the 409 to send, or ``None`` when the name is not that entry.
    """
    if name != CRED_WAKATIME_OAUTH_TOKENS:
        return None
    return web.json_response(
        {
            "error": "this entry is managed by the WakaTime OAuth flow; remove it with "
            "POST /api/wakatime/oauth/disconnect",
            "code": "managed_by_wakatime_oauth",
        },
        status=409,
    )


# The ``.env`` keys the channel settings panels write: every channel token in
# VAULT_CHANNEL_CREDENTIAL_KEYS plus the channel identifiers. All of them are
# credential keys, so a ``secret://NAME`` line on any of them resolves NAME from
# the vault when the channel starts.
_CHANNEL_ENV_KEYS: frozenset[str] = frozenset(
    VAULT_CHANNEL_CREDENTIAL_KEYS
    | {
        CRED_OWNER_ID,
        CRED_WECOM_BOT_ID,
        CRED_MICROSOFT_APP_ID,
        CRED_MICROSOFT_APP_TENANT_ID,
        CRED_FEISHU_APP_ID,
    }
)


def _channel_referenced_names() -> frozenset[str] | None:
    """The vault names a channel key's ``.env`` line or environment value references.

    Parses ``.env`` the way ``load_credentials`` does, and also reads the
    process environment, whose value for a key overrides the file's. A missing
    file, and a UTF-16/32 file the credential readers treat as unset, reference
    nothing. Returns ``None`` when the file exists but cannot be read, so the
    caller fails closed. Blocking file IO: call via ``asyncio.to_thread``.
    """
    from kiro_crew.mcp_gateway.secret_uri import SECRET_URI_PREFIX

    try:
        text = read_env_text(Path(config_dir()) / ".env")
    except FileNotFoundError:
        text = ""
    except EnvFileWideEncodingError:
        text = ""
    except (OSError, UnicodeDecodeError):
        return None
    pairs: list[tuple[str, str]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        pairs.append((key.strip(), value.strip()))
    pairs.extend((key, os.environ.get(key, "")) for key in _CHANNEL_ENV_KEYS)
    return frozenset(
        value[len(SECRET_URI_PREFIX) :]
        for key, value in pairs
        if key in _CHANNEL_ENV_KEYS and value.startswith(SECRET_URI_PREFIX)
    )


def _server_references(text: str, names: set[str]) -> None:
    """Add to *names* each vault name a ``channel_servers.servers`` entry's env in the
    config text *text* references: the whole reference and, for ``NAME#FIELD``, the
    item it names, as the resolver may read either. Raises ``ValueError`` on text
    that is not JSON."""
    from kiro_crew.mcp_gateway.secret_uri import SECRET_URI_PREFIX

    data = json.loads(text)
    section = data.get("channel_servers") if isinstance(data, dict) else None
    servers = section.get("servers") if isinstance(section, dict) else None
    for entry in servers.values() if isinstance(servers, dict) else ():
        env = entry.get("env") if isinstance(entry, dict) else None
        for value in env.values() if isinstance(env, dict) else ():
            if isinstance(value, str) and value.startswith(SECRET_URI_PREFIX):
                whole = value[len(SECRET_URI_PREFIX) :]
                names.update((whole, items.parse_reference(whole)[0]))


def _channel_server_referenced_names() -> frozenset[str] | None:
    """The vault names a channel server entry references, in ``config.json`` or
    ``config.local.json``, as each is on disk and as its gateway-endorsed copy holds
    it (a pending edit may have taken an entry off the disk while the gateway still
    runs it). A missing file or copy references nothing; one that exists and cannot
    be read or parsed returns ``None``, so the caller fails closed. Blocking file IO.
    """
    from kiro_crew.config import loosening_provenance
    from kiro_crew.user_json import strip_utf8_bom

    names: set[str] = set()
    home = Path(config_dir())
    for leaf in (loosening_provenance.LEAF_CONFIG, loosening_provenance.LEAF_CONFIG_LOCAL):
        views: list[bytes] = []
        try:
            # Regular files only, both views: a FIFO or a device never blocks the read.
            views.append(loosening_provenance.read_regular_with_retry(home / leaf))
        except FileNotFoundError:
            pass
        except OSError:
            return None
        try:
            endorsed = loosening_provenance.endorsed_bytes(leaf, strict=True)
        except OSError:
            return None
        if endorsed is not None:
            views.append(endorsed)
        try:
            for view in views:
                # As the loader reads either: UTF-8, a leading BOM dropped.
                _server_references(strip_utf8_bom(view.decode("utf-8")), names)
        except (ValueError, RecursionError):
            return None
    return frozenset(names)


def _channel_reserved_names() -> frozenset[str] | None:
    """Every vault name a channel credential resolves from; ``None`` when one of
    the files naming them cannot be read."""
    env_names = _channel_referenced_names()
    server_names = _channel_server_referenced_names()
    if env_names is None or server_names is None:
        return None
    return env_names | server_names


async def _remote_channel_reserved(request: web.Request) -> Callable[[str], bool]:
    """Whether *request* may not write a vault name, by the channel-credential rule.

    Always ``False`` for the machine running the gateway. For any other caller,
    a name in ``VAULT_CHANNEL_CREDENTIAL_KEYS``, any name with the channel editor's
    prefix (``bot_channels.VAULT_NAME_PREFIX``), one a channel key's ``.env`` line or
    environment value references, or one a channel server's entry references; an
    unreadable ``.env`` or config view reserves every name. The files are read once,
    so the predicate itself never blocks.
    """
    if is_direct_local_request(request):
        return lambda _name: False
    from kiro_crew.bot_channels import VAULT_NAME_PREFIX

    referenced = await asyncio.to_thread(_channel_reserved_names)
    # Every name the channel editor stores, referenced yet or not (a token staged
    # before its entry is written, one a save rotated out): only the editor writes it.
    return lambda name: (
        name in VAULT_CHANNEL_CREDENTIAL_KEYS
        or name.startswith(VAULT_NAME_PREFIX)
        or referenced is None
        or name in referenced
    )


def _connected_computers_state_names() -> frozenset[str]:
    """The vault entries connected computers keeps its own state in."""
    from kiro_crew.connected_computers.devices import DEVICES_ENTRY
    from kiro_crew.connected_computers.local_store import LOCAL_ENTRY

    return frozenset({LOCAL_ENTRY, DEVICES_ENTRY})


def _connected_computers_state_owned(name: str) -> web.Response | None:
    """Refuse a generic vault write or delete of connected computers' own state.

    ``CONNECTED_COMPUTERS_LOCAL`` holds this computer's grants, its install
    identity and the queued remote revokes; ``CONNECTED_COMPUTERS_DEVICES`` holds
    a gateway's enrolled computers. Each is one JSON document written by
    compare-and-swap (``connected_computers.vault_doc``). Replacing it here would
    destroy that state, and a value that is not the document makes Off fail
    before it stops anything, so the routes neither edit nor list these entries.
    Returns the 409 to send, or ``None`` when the name is not one of them.
    """
    if name not in _connected_computers_state_names():
        return None
    return web.json_response(
        {
            "error": "this entry is connected computers' own state; change it under "
            "Settings → Connected computers",
            "code": "managed_by_connected_computers",
        },
        status=409,
    )


def _managed_name_owned(name: str) -> web.Response | None:
    """The 409 for a name a Connections client secret, the WakaTime OAuth tokens or
    connected computers' state owns."""
    for owner in (
        _connections_client_secret_owned,
        _wakatime_oauth_tokens_owned,
        _connected_computers_state_owned,
    ):
        owned = owner(name)
        if owned is not None:
            return owned
    return None


async def _channel_credential_owned(request: web.Request, name: str) -> web.Response | None:
    """Refuse a remote vault write to a name a channel credential resolves from.

    Every channel settings panel accepts a save only from the machine running
    the gateway (``is_direct_local_request``), so a remote or tunnelled session
    cannot plant a channel token or take a channel down. A channel token lives
    in the vault behind its ``.env`` reference, so this generic route must apply
    the same gate to it: to a name in ``VAULT_CHANNEL_CREDENTIAL_KEYS`` (where the
    channel save stores the token) and to any name a channel key's ``.env``
    line or environment value references. A ``.env`` that cannot be read is
    treated as referencing every name. Returns the 409 to send, or ``None``
    when the write may proceed.
    """
    if not (await _remote_channel_reserved(request))(name):
        return None
    return web.json_response(
        {
            "error": "this secret holds a channel credential, which a remote session "
            "cannot change; change it under Settings → Messaging Channels on the machine "
            "running the gateway",
            "code": "managed_by_channels",
        },
        status=409,
    )


async def reserved_name_check(request: web.Request) -> Callable[[str], bool]:
    """Whether a vault name is one this route's write would refuse, for *request*.

    The same three guards ``api_secrets_set`` applies (a Connections client
    secret, the WakaTime OAuth tokens, and, for a remote caller, a channel
    credential), as one blocking-free predicate a writer that picks its own name
    can test candidates with, inside the store lock. A ``.env`` that cannot be
    read reserves every name for a remote caller, as the route does.
    """
    channel = await _remote_channel_reserved(request)
    return lambda name: _managed_name_owned(name) is not None or channel(name)


def _managed_secret_config() -> tuple[list[str], bool, bool, bool, list[str]]:
    """Return managed-consumer config without making vault listing fail."""
    try:
        config = KiroCrewConfig.load()
    except Exception:
        # Secret names remain available when unrelated config is broken, while
        # the response carries a non-fatal hint so the UI does not misrepresent
        # "config unreadable" as "no managed integrations enabled".
        logger.debug("Could not load managed-secret configuration", exc_info=True)
        return ([], False, False, True, [])
    entries = config.dashboard.jira_auth
    hosts = [normalized for entry in entries if (normalized := normalize_jira_host(entry.host))]
    # Already normalized by the ``dashboard.gerrit_hosts`` coercer.
    gerrit_hosts = sorted(set(getattr(config.dashboard, "gerrit_hosts", ())))
    degraded: frozenset[str] = getattr(config, "degraded_sections", frozenset())
    managed_config_error = bool(degraded & {DEGRADED_WHOLE_CONFIG, "dashboard", "wakatime"})
    return (
        hosts,
        jira_global_token_applicable(entries),
        bool(config.wakatime.enabled),
        managed_config_error,
        gerrit_hosts,
    )


def _managed_secret_catalog(
    names: list[str],
    jira_hosts: list[str],
    jira_global_applicable: bool,
    wakatime_enabled: bool,
    gerrit_hosts: Sequence[str] = (),
) -> list[dict[str, str]]:
    """Describe managed vault names the current integration config can consume.

    One configured host may use the global token. Multiple hosts must use their
    per-host names. A single host's per-host name is also listed when already
    stored, because the runtime gives it precedence over the global fallback.
    Gerrit follows the same rule, with every row carrying its host so the user
    never has to derive the hex-suffixed name. Values and configured state are
    not duplicated here: callers already receive the complete ``names``
    membership list in the same response.
    """
    name_set = set(names)
    catalog: list[dict[str, str]] = []
    if wakatime_enabled:
        catalog.append(
            {
                "name": CRED_WAKATIME_API_KEY,
                "kind": MANAGED_VAULT_FIXED_CONSUMERS[CRED_WAKATIME_API_KEY],
            }
        )
    # The OAuth secrets are flow-managed, not entered here, so label each one
    # only when it is already stored (the Connections client-secret pattern).
    # Labelled whether or not WakaTime is enabled: the vault routes refuse the
    # tokens entry either way, so it must never show as a deletable custom secret.
    for oauth_name in (CRED_WAKATIME_OAUTH_CLIENT_SECRET, CRED_WAKATIME_OAUTH_TOKENS):
        if oauth_name in name_set:
            catalog.append({"name": oauth_name, "kind": _MANAGED_KIND_WAKATIME_OAUTH})
    if jira_global_applicable and jira_hosts:
        per_host_name = jira_host_token_name(jira_hosts[0])
        if per_host_name not in name_set:
            catalog.append(
                {
                    "name": CRED_JIRA_API_TOKEN,
                    "kind": MANAGED_VAULT_FIXED_CONSUMERS[CRED_JIRA_API_TOKEN],
                }
            )

    for host in sorted(set(jira_hosts)):
        name = jira_host_token_name(host)
        if not jira_global_applicable or name in name_set:
            catalog.append(
                {
                    "name": name,
                    "kind": _MANAGED_KIND_JIRA_HOST_TOKEN,
                    "host": host,
                }
            )
    # Gerrit: the lone listed host is served by the global name (unless its
    # per-host name is already stored, which the provider prefers); two or more
    # hosts each get their per-host name, and the global one stops applying.
    gerrit_global_applicable = len(gerrit_hosts) == 1
    for host in gerrit_hosts:
        name = gerrit_host_credential_name(host)
        if gerrit_global_applicable and name not in name_set:
            name = GERRIT_GLOBAL_CREDENTIAL_NAME
        catalog.append({"name": name, "kind": _MANAGED_KIND_GERRIT_HTTP_CREDENTIAL, "host": host})
    # Connections OAuth client secrets. Listed only when STORED: the entry field
    # lives on Settings → Connections & MCP, so the Secrets panel's job is to label an
    # existing entry with its owner (not offer an empty slot), and keep a cleanup
    # from reading it as a stray user secret. ``host`` carries the provider slug,
    # the same way the Jira rows carry their host.
    # A card's stored access token is listed the same way, for the same reason.
    from kiro_crew.connections.access_token import managed_access_token_names
    from kiro_crew.connections.oauth_clients import managed_client_secret_names

    owned = {**managed_client_secret_names(), **managed_access_token_names()}
    for name, slug in sorted(owned.items()):
        if name in name_set:
            catalog.append(
                {"name": name, "kind": _MANAGED_KIND_CONNECTIONS_CLIENT_SECRET, "host": slug}
            )
    return catalog


def _unused_stored_secrets(
    names: list[str],
    jira_hosts: list[str],
    jira_global_applicable: bool,
    wakatime_enabled: bool,
    gerrit_hosts: Sequence[str] = (),
) -> list[dict[str, str]]:
    """Classify stored integration names that runtime configuration will not use."""
    name_set = set(names)
    unused: list[dict[str, str]] = []
    if CRED_WAKATIME_API_KEY in name_set and not wakatime_enabled:
        unused.append({"name": CRED_WAKATIME_API_KEY, "reason": "wakatime_disabled"})
    if CRED_JIRA_API_TOKEN in name_set and jira_hosts:
        if not jira_global_applicable:
            unused.append({"name": CRED_JIRA_API_TOKEN, "reason": "jira_multi_host"})
        elif jira_host_token_name(jira_hosts[0]) in name_set:
            unused.append({"name": CRED_JIRA_API_TOKEN, "reason": "jira_host_precedence"})
    if GERRIT_GLOBAL_CREDENTIAL_NAME in name_set and gerrit_hosts:
        if len(gerrit_hosts) > 1:
            unused.append({"name": GERRIT_GLOBAL_CREDENTIAL_NAME, "reason": "gerrit_multi_host"})
        elif gerrit_host_credential_name(gerrit_hosts[0]) in name_set:
            unused.append(
                {"name": GERRIT_GLOBAL_CREDENTIAL_NAME, "reason": "gerrit_host_precedence"}
            )
    return unused


async def _owner_only(request: web.Request, operation: str) -> web.Response | None:
    """Return a 403 unless the caller is the configured dashboard owner.

    The `/api/secrets` routes read, overwrite and delete AES-256-GCM vault
    entries — machine-global, keystone-floor material that later sessions and
    other integrations consume. `token_auth_middleware` authenticates the
    request but does NOT restrict it to the owner: an app token or any other
    authenticated dashboard subject (e.g. a Slack-origin credential minted for
    a different subject) reaches these handlers. Gate them per-handler with the
    same predicate the sibling secret-adjacent handlers use
    (`agents.py`, `aws_consent.py`, `messaging.py`), and — matching those
    handlers — write a SEL audit record on the denial so a non-owner attempt on
    the vault is not silent. Returns the refusal to send, or ``None`` when the
    caller is the owner. The refusal is the 403 ``owner_only``, except for a
    session signed in before an owner was configured, which gets the 401
    ``stale_session_reauth`` every other owner gate gives it.
    """
    if is_owner_dashboard_request(request):
        return None
    # A bare enqueue: SEL is warmed at gateway startup (sel.warm_sel_singleton).
    # Guarded because a FAILED warm leaves construction to retry here
    # and possibly raise — the audit must never change the outcome.
    caller = str(request.get("user") or "unknown")
    # The app claim names a refused app token's app, as the shared owner gate's row does.
    claim = request.get("app")
    try:
        _sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome="denied",
            source="dashboard",
            resources="non_owner_block",
            app=claim if isinstance(claim, str) else "",
        )
    except Exception:  # pragma: no cover — audit must never change the outcome
        logger.debug("SEL audit for non-owner %s failed", operation, exc_info=True)
    # Deny decision made above; only the response label changes for a signed
    # pre-owner bootstrap subject (see stale_owner_session_response).
    return _owner_denial_response(request)


def _sanitize_for_log(value: str) -> str:
    r"""Neutralize control characters before a user-controlled value is logged.

    The secret ``name`` is free-form user input (request body or URL path
    segment) and only has leading/trailing whitespace trimmed, so interior
    control characters survive into the log sink and let a caller forge
    additional log lines / fake audit entries (CWE-117 log injection), or
    smuggle ANSI escape sequences (``\x1b[...``) into a terminal-backed viewer.

    Every C0 control character (``\x00``-``\x1f``), DEL and the C1 controls
    (``\x7f``-``\x9f``), and the Unicode line/paragraph separators
    (``\u2028`` / ``\u2029``) are escaped to a readable ``\xNN`` / ``\uNNNN``
    form so the value stays legible in the log but can no longer break onto a
    new line or drive a terminal. The common
    ``\n`` / ``\r`` / ``\t`` are given their familiar two-character spellings.
    The backslash is escaped first so the escapes themselves are unambiguous.
    """
    value = value.replace("\\", "\\\\")
    value = value.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")

    def _escape(m: "re.Match[str]") -> str:
        cp = ord(m.group())
        return f"\\x{cp:02x}" if cp <= 0xFF else f"\\u{cp:04x}"

    return _CONTROL_CHAR_RE.sub(_escape, value)


def _list_items(vault: SecretVault) -> list[dict[str, object]]:
    """Every stored item with its type, revision and public fields, sorted by name.

    A ``login`` carries its username and URLs (:func:`items.public_view`);
    those sit inside the ciphertext, so the typed entries are decrypted here,
    on the gateway, for the owner. No password, notes, note text or secret
    value is ever in the response.
    Blocking file IO: call via ``asyncio.to_thread``.
    """
    rows = sorted(vault.list_items(), key=lambda row: row["name"])
    typed = [row["name"] for row in rows if row["type"] != items.ITEM_TYPE_SECRET]
    # One entry that fails to decrypt must not hide the rest, nor itself: it
    # is listed as corrupt, so it can be deleted. A missing or unreadable key
    # still raises (the listing fails as before), because then every entry is
    # fine and the fix is restoring the key, not deleting anything.
    contents, unreadable = vault.get_items_readable(typed)
    out: list[dict[str, object]] = []
    for row in rows:
        item: dict[str, object] = dict(row)
        found = contents.get(row["name"])
        if row["name"] in unreadable:
            item["fields"] = {}
            item["corrupt"] = True
        elif found is not None:
            item_type, plaintext = found
            try:
                item["fields"] = items.public_view(item_type, plaintext.reveal())
            except items.ItemError:
                # The ciphertext authenticated but its content is not the
                # object its type promises: list the row so it can be deleted,
                # with nothing to show for it.
                item["fields"] = {}
                item["corrupt"] = True
        out.append(item)
    return out


async def api_secrets_list(request: web.Request) -> web.Response:
    """GET /api/secrets — list stored items (credential values are never exposed)."""
    denied = await _owner_only(request, "secrets_list")
    if denied is not None:
        return denied
    vault = SecretVault(config_dir())
    # `list_names` is synchronous: it reads the whole store off disk and parses
    # the JSON. Calling it directly would block the gateway's event loop for the
    # duration of that read, stalling every other request. `SecretVault.set` and
    # `.delete` already offload internally via `asyncio.to_thread`; this is the
    # one read path that does not, so it is wrapped here.
    try:
        listed = await asyncio.to_thread(_list_items, vault)
    except (OSError, ValueError) as exc:
        # The key (or the store) cannot be read, so no typed item can be
        # shown. One typed error, not every item marked corrupt: the fix is
        # restoring the key, and nothing should be deleted. The OS message
        # names a local path, so it is logged and never returned.
        logger.warning("Vault listing failed: %s", exc)
        return web.json_response(
            {
                "error": (
                    "The vault could not be read. If you restored a backup, "
                    "restore its .vault_key file too, then reload."
                ),
                "code": "vault_unreadable",
            },
            status=500,
        )
    # Connected computers' own state is not a secret anyone edits here: it is
    # neither listed nor writable (_connected_computers_state_owned).
    hidden = _connected_computers_state_names()
    listed = [item for item in listed if item["name"] not in hidden]
    names = [str(item["name"]) for item in listed]
    (
        jira_hosts,
        jira_global_applicable,
        wakatime_enabled,
        managed_config_error,
        gerrit_hosts,
    ) = await asyncio.to_thread(_managed_secret_config)
    payload: dict[str, object] = {
        "names": names,
        "items": listed,
        "managed": _managed_secret_catalog(
            names,
            jira_hosts,
            jira_global_applicable,
            wakatime_enabled,
            gerrit_hosts,
        ),
    }
    unused = _unused_stored_secrets(
        names,
        jira_hosts,
        jira_global_applicable,
        wakatime_enabled,
        gerrit_hosts,
    )
    # Present only when an entry carries a date, so a vault with none answers
    # exactly as before the field existed.
    rotate_by = await asyncio.to_thread(vault.rotate_by_dates)
    if rotate_by:
        payload["rotate_by"] = rotate_by
    if unused:
        payload["unused"] = unused
    if managed_config_error:
        payload["managed_error"] = True
    return web.json_response(payload)


def _ask_decision_model_again(name: str) -> None:
    """The entry *name* was saved or removed. When the decision model in use is sent it, what
    the model last failed with may be over."""
    from kiro_crew.config import live
    from kiro_crew.dashboard.handlers.secrets_usage_readers import reads_decision_key
    from kiro_crew.decisions import pause
    from kiro_crew.decisions.impl_systemone import VAULT_SECRET_NAME

    config = live.snapshot()
    if name != VAULT_SECRET_NAME or config is None:
        return
    if reads_decision_key(config.decisions.provider):
        pause.clear()


async def api_secrets_set(request: web.Request) -> web.Response:
    """POST /api/secrets — store or update a secret or a typed item.

    Body: ``{"name": "...", "value": "..."}`` stores a plain ``secret``.
    ``{"name": "...", "type": "login" | "note" | "secret", "fields": {...}}``
    stores a typed item; the field set per type and its validation are
    :func:`items.validate_item`. Updating an item of the same type, a field
    the listing never shows (:data:`items.KEPT_WHEN_ABSENT`) that the body
    leaves out keeps its stored value. Both write the same kind of vault entry for a
    ``secret``.
    """
    denied = await _owner_only(request, "secrets_set")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except ValueError:
        return web.json_response({"error": "Invalid JSON body", "code": "invalid_json"}, status=400)

    # A JSON body can legally be an array, string or number, and `name`/`value`
    # can legally be any JSON type. Calling `.strip()` on a non-string raised
    # AttributeError and surfaced as an HTTP 500 on well-formed-but-wrong input,
    # so both the container and the field types are checked before use.
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "Request body must be a JSON object", "code": "invalid_body"},
            status=400,
        )

    name = body.get("name")
    value = body.get("value")
    item_type = body.get("type", items.ITEM_TYPE_SECRET)
    fields = body.get("fields")

    if not isinstance(name, str):
        return web.json_response(
            {"error": "Secret name must be a string", "code": "invalid_name_type"},
            status=400,
        )
    if not isinstance(item_type, str) or item_type not in items.ITEM_TYPES:
        return web.json_response(
            {
                "error": f"Item type must be one of {sorted(items.ITEM_TYPES)}",
                "code": "invalid_type",
            },
            status=400,
        )
    if fields is None:
        # The plain-secret body: ``value`` is the one field.
        if not isinstance(value, str):
            return web.json_response(
                {"error": "Secret value must be a string", "code": "invalid_value_type"},
                status=400,
            )
        # Reject a value that is empty or whitespace-only, but store the ORIGINAL
        # value unchanged: a credential can legitimately contain leading/trailing
        # whitespace, and trimming it before storage would corrupt the secret and
        # break downstream authentication. Only the emptiness *check* strips.
        if not value.strip():
            return web.json_response(
                {"error": "Secret value is required", "code": "missing_value"}, status=400
            )
        if item_type != items.ITEM_TYPE_SECRET:
            return web.json_response(
                {"error": f"A {item_type} item needs 'fields'", "code": "missing_fields"},
                status=400,
            )
        fields = {items.FIELD_VALUE: value}
    elif not isinstance(fields, dict):
        return web.json_response(
            {"error": "Item fields must be an object", "code": "invalid_fields"}, status=400
        )

    name = name.strip()

    if not name:
        return web.json_response(
            {"error": "Secret name is required", "code": "missing_name"}, status=400
        )
    # ``#`` separates the name from a field in ``secret://NAME#FIELD``, so a
    # name carrying one could never be referenced.
    if items.REFERENCE_FIELD_SEPARATOR in name:
        return web.json_response(
            {
                "error": "Secret name must not contain '#' (it separates the field in a "
                "secret://NAME#FIELD reference)",
                "code": "invalid_name",
            },
            status=400,
        )
    owned = _managed_name_owned(name)
    if owned is not None:
        return owned
    owned = await _channel_credential_owned(request, name)
    if owned is not None:
        return owned

    cfg_dir = config_dir()
    vault = SecretVault(cfg_dir)
    # An optional rotate-by date: absent, null or "" stores none, as before the
    # field existed. A malformed one is dropped and logged; the value is saved
    # either way.
    raw_rotate_by = body.get("rotate_by")
    rotate_by = parse_rotate_by(raw_rotate_by)
    if rotate_by is None and raw_rotate_by not in (None, ""):
        logger.warning(
            "Vault entry '%s': rotate_by was dropped: it must be a date written YYYY-MM-DD",
            _sanitize_for_log(name),
        )
    # The revision names THIS write (a digest of its ciphertext, never the
    # value), so a caller that may delete it later can delete exactly it.
    try:
        # Passed only when there is one, so a write without a date makes main's call.
        dated = {"rotate_by": rotate_by} if rotate_by is not None else {}
        revision = await vault.set_item_with_revision(name, item_type, fields, **dated)
    except items.ItemError as exc:
        # Validated inside the vault write, after a field the request left
        # out has been filled from the stored item (items.KEPT_WHEN_ABSENT).
        return web.json_response({"error": str(exc), "code": exc.code}, status=400)
    except OSError as exc:
        # The vault write can fail for two different reasons, and the page must
        # not be told the wrong fix. ``atomic_write`` refuses to write through a
        # redirecting parent, so a ``.vault`` folder that is a symlink or junction
        # raises and the secret never lands at the link's target; any other
        # OSError (a full disk, a permission denial, a read-only filesystem) is a
        # plain write failure. Each maps to its own typed JSON error the
        # SecretsPanel can render, rather than an uncaught OSError that aiohttp
        # answers as a bare 500. The OS message names a local filesystem path, so
        # it is logged for diagnosis and never returned to the page.
        logger.warning(
            "Vault entry '%s' not stored via dashboard: %s",
            _sanitize_for_log(name),
            exc,
        )
        vault_dir = Path(cfg_dir) / ".vault"
        if is_link_or_junction(vault_dir):
            return web.json_response(
                {
                    "error": (
                        "The vault folder is a symlink, so a secret cannot be "
                        "saved into it safely. Replace the vault folder with a "
                        "real directory and try again."
                    ),
                    "code": "vault_folder_symlinked",
                },
                status=409,
            )
        return web.json_response(
            {
                "error": (
                    "Could not save to the vault: the folder could not be "
                    "written to. Check disk space and permissions, then try "
                    "again."
                ),
                "code": "vault_write_failed",
            },
            status=500,
        )
    logger.info("Vault entry '%s' stored via dashboard", _sanitize_for_log(name))
    _ask_decision_model_again(name)
    return web.json_response({"ok": True, "name": name, "type": item_type, "revision": revision})


async def api_secrets_delete(request: web.Request) -> web.Response:
    """DELETE /api/secrets/{name} — delete a secret."""
    denied = await _owner_only(request, "secrets_delete")
    if denied is not None:
        return denied
    name = request.match_info["name"]
    if not name:
        return web.json_response(
            {"error": "Secret name is required", "code": "missing_name"}, status=400
        )
    owned = _managed_name_owned(name)
    if owned is not None:
        return owned
    owned = await _channel_credential_owned(request, name)
    if owned is not None:
        return owned

    vault = SecretVault(config_dir())
    # `vault.delete` is a no-op when the name is absent, so an unconditional
    # `{"ok": true}` would report success for a mistyped name that was never
    # stored — the SecretsPanel then re-fetches and still shows the old entry,
    # leaving the user to think a delete failed silently. Check membership first
    # and return 404 so a missing name is an explicit, actionable error.
    names = await asyncio.to_thread(vault.list_names)
    if name not in names:
        return web.json_response({"error": "Secret not found", "code": "not_found"}, status=404)
    # ``?if_revision=`` deletes only the entry that write stored (a change
    # card's Undo), never a value saved over it since.
    if_revision = request.query.get("if_revision")
    if if_revision is not None:
        if not await vault.delete_if_revision(name, if_revision):
            return web.json_response(
                {"error": "The secret changed since it was saved", "code": "changed"},
                status=409,
            )
    else:
        await vault.delete(name)
    logger.info("Vault entry '%s' deleted via dashboard", _sanitize_for_log(name))
    _ask_decision_model_again(name)
    return web.json_response({"ok": True, "name": name})


def setup_secrets_routes(app: web.Application) -> None:
    """Register /api/secrets routes on the dashboard app."""
    # Imported here: that module imports this one for the owner gate.
    from kiro_crew.dashboard.handlers.secrets_usage import api_secrets_usage

    app.router.add_get("/api/secrets", api_secrets_list)
    app.router.add_get("/api/secrets/usage", api_secrets_usage)
    app.router.add_post("/api/secrets", api_secrets_set)
    app.router.add_delete("/api/secrets/{name}", api_secrets_delete)

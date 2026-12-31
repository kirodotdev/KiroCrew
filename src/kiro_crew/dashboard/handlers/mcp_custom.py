"""Manual MCP server management — add custom servers and edit specs.

Provides ``POST /api/mcp/custom`` (add one or more user-authored servers,
from the Add your own form or a pasted ``mcpServers`` JSON block) and
``PUT /api/mcp/custom/{name}`` (replace an installed server's spec).

This is the manual-install path for servers not in any registry.  It
REUSES the mcp.json write helpers from ``handlers/mcp.py`` (the file
lock + ``_set_kirocrew_entry`` / ``_replace_kirocrew_spec``) so there is
exactly one code path that mutates MCP config on disk.

Consent stance (mirrors discover-install): servers land
DISABLED unless the request carries ``enable: true`` — which the UI only
sends when the user ticks "Enable immediately", making the tick itself
the consent act.  Editing a spec never changes the enabled state.
"""

from __future__ import annotations

import asyncio
import json
import logging

from aiohttp import web

from kiro_crew.dashboard.handlers import mcp as _mcp
from kiro_crew.dashboard.handlers._shared import rebuild_agent_spec
from kiro_crew.dashboard.handlers.mcp import (
    _find_server_spec_anywhere,
    _get_kirocrew_entry,
    _get_mcp_lock,
    _is_valid_mcp_name,
    _mark_live_sessions,
    _replace_kirocrew_spec,
)
from kiro_crew.mcp_cleanup import mcp_entry_is_muted
from kiro_crew.mcp_discovery import MCP_REDACTED_HEADER_VALUE, redact_mcp_headers
from kiro_crew.mcp_file_save import read_mcp_text
from kiro_crew.mcp_provenance import MARKER_KEY, MOUNT_ONLY_KEY
from kiro_crew.mcp_server_policy import policy_refusal_response
from kiro_crew.mcp_utils import (
    INTERNAL_CLIENT_ID_KEY,
    INTERNAL_SCOPES_KEY,
    KIRO_OAUTH_KEY,
    KIRO_SCOPES_KEY,
    mcp_server_alias,
)
from kiro_crew.sel import sel
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

# Cap on servers per POST — a pasted README block is a handful of entries;
# anything larger is malformed input, not a use case.
_MAX_SERVERS_PER_ADD = 20

# The only keys a v1 custom spec may carry.  Tight allowlist: unknown keys
# are rejected by name rather than silently dropped or passed through to
# the process spawner.
# ``env`` values are often credentials (API keys, tokens), so reads redact them
# like header values. Unlike headers, env stays fully editable: names may be
# added or removed, and only a value sent back as the exact placeholder keeps
# its stored value (``_merge_stored_env``).
_STDIO_KEYS = {"command", "args", "env"}
# ``scopes`` and ``clientId`` are OAuth hints carried to the runtime verbatim.
# Kiro Crew validates only their SHAPE and never interprets them: the runtime
# owns the authorization exchange, so scope narrowing and client registration
# are its decisions, not ours.  A clientId is a public OAuth identifier — the
# corresponding secret never lives in an MCP spec — so neither key is redacted.
# ``headers`` carries per-request HTTP headers (typically credentials) to the
# runtime verbatim.  Unlike the OAuth hints its VALUES are secrets: reads
# redact them (``redact_mcp_headers``), and an edit keeps a stored value only
# under its own name and at its own ``url`` (``_merge_stored_headers``).
_REMOTE_ONLY_KEYS = {"scopes", "clientId", "headers"}
_REMOTE_KEYS = {"url"} | _REMOTE_ONLY_KEYS
_ALLOWED_SPEC_KEYS = _STDIO_KEYS | _REMOTE_KEYS


def _validate_spec(spec: object, carried_keys: frozenset[str] = frozenset()) -> str | None:
    """Return an error message for an invalid spec, or None when valid.

    A valid spec is an object with EITHER the stdio shape
    (``command`` + optional ``args``/``env``) OR the remote shape
    (``url``, http/https only) — exactly one of command/url.

    ``carried_keys`` are extra keys tolerated for THIS spec because they
    already exist on the entry being edited (e.g. ``disabledTools``,
    ``autoApprove`` written by other flows, or stored ``headers``, whose
    read placeholders the PUT resolves).  Without it a GET→PUT round-trip of an
    unmodified spec would 400, and stripping the key to get past
    validation would silently widen the agent's tool surface.  Fresh
    adds pass no carried keys — the tight allowlist still rejects
    genuinely unknown keys by name.
    """
    if not isinstance(spec, dict):
        return "spec must be an object"
    unknown = sorted(set(spec) - _ALLOWED_SPEC_KEYS - {"disabled"} - carried_keys)
    if unknown:
        return f"unknown spec key '{unknown[0]}'"

    has_command = "command" in spec
    has_url = "url" in spec
    if has_command and has_url:
        return "spec cannot have both 'command' and 'url'"
    if not has_command and not has_url:
        return "spec needs 'command' (stdio) or 'url' (remote)"

    if has_url:
        url = spec["url"]
        if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
            return "'url' must be an http(s) URL"
        for key in _STDIO_KEYS & set(spec):
            return f"'{key}' is not valid on a remote (url) server"
        # One shape rule per hint, applied to BOTH spellings. The wire spellings
        # are tolerated by name so an unmodified round trip still saves, but
        # tolerating a key is not the same as accepting any value in it -- without
        # this, the same field is accepted or rejected purely by which spelling
        # the caller used, and an invalid value reaches disk under a 200.
        for scopes_key in ("scopes", KIRO_SCOPES_KEY):
            if scopes_key in spec:
                scopes = spec[scopes_key]
                if not isinstance(scopes, list) or any(
                    not isinstance(scope, str) or not scope.strip() for scope in scopes
                ):
                    return f"'{scopes_key}' must be a list of non-empty strings"
        if "clientId" in spec:
            client_id = spec["clientId"]
            if not isinstance(client_id, str) or not client_id.strip():
                return "'clientId' must be a non-empty string"
        if KIRO_OAUTH_KEY in spec:
            oauth = spec[KIRO_OAUTH_KEY]
            if not isinstance(oauth, dict):
                return f"'{KIRO_OAUTH_KEY}' must be an object"
            # Only the hints are ours to shape-check; unrelated sub-keys
            # (``issuer``, ...) belong to the runtime and pass through.
            if INTERNAL_CLIENT_ID_KEY in oauth:
                nested_id = oauth[INTERNAL_CLIENT_ID_KEY]
                if not isinstance(nested_id, str) or not nested_id.strip():
                    return f"'{KIRO_OAUTH_KEY}.clientId' must be a non-empty string"
            if KIRO_SCOPES_KEY in oauth:
                nested = oauth[KIRO_SCOPES_KEY]
                if not isinstance(nested, list) or any(
                    not isinstance(scope, str) or not scope.strip() for scope in nested
                ):
                    return (
                        f"'{KIRO_OAUTH_KEY}.{KIRO_SCOPES_KEY}' must be a list of non-empty strings"
                    )
        if "headers" in spec:
            headers = spec["headers"]
            if not isinstance(headers, dict) or any(
                not isinstance(k, str) or not k.strip() or not isinstance(v, str)
                for k, v in headers.items()
            ):
                return "'headers' must be an object of string values"
            # Names and values travel into raw HTTP requests; a CR/LF or other
            # control character is a header-injection vector, never a legitimate
            # credential byte.
            if any(
                any(ord(ch) < 0x20 or ch == "\x7f" for ch in name + value)
                for name, value in headers.items()
            ):
                return "'headers' must not contain control characters"
            # A pasted spec copied from a read response carries the redaction
            # marker where the real values were.  Writing the marker verbatim
            # would store a nonsense credential that fails auth with no hint
            # why; stored headers round-trip via carried_keys instead.
            if "headers" not in carried_keys and MCP_REDACTED_HEADER_VALUE in headers.values():
                return "'headers' values are redacted in copied specs — enter the real value"
        return None

    command = spec["command"]
    if not isinstance(command, str) or not command.strip():
        return "'command' must be a non-empty string"
    for key in sorted(_REMOTE_ONLY_KEYS & set(spec)):
        return f"'{key}' is not valid on a stdio (command) server"
    args = spec.get("args", [])
    if not isinstance(args, list) or any(not isinstance(a, str) for a in args):
        return "'args' must be a list of strings"
    env = spec.get("env", {})
    if not isinstance(env, dict) or any(
        not isinstance(k, str) or not isinstance(v, str) for k, v in env.items()
    ):
        return "'env' must be an object of string values"
    # Same reason as headers: the marker from a read is not a value. An edit of
    # an entry with stored env tolerates it (``carried_keys``) and resolves it
    # per name against what is on disk.
    if "env" not in carried_keys and MCP_REDACTED_HEADER_VALUE in env.values():
        return "'env' values are redacted in copied specs — enter the real value"
    return None


def _update_carried(existing: dict) -> dict:
    """The fields of stored entry *existing* that a PUT keeps as they are.

    Stored ``headers`` are carried when the PUT sends no ``headers``: reads redact
    them, so leaving the key out must not drop the real credentials. A PUT that
    does send ``headers`` is resolved by ``_merge_stored_headers`` instead. An
    EMPTY stored map carries no credential, so it does not join the carried set.
    """
    return {
        k: v
        for k, v in existing.items()
        if (k not in _ALLOWED_SPEC_KEYS or (k == "headers" and v))
        and k != "disabled"
        and k != MARKER_KEY
        and k not in (KIRO_SCOPES_KEY, KIRO_OAUTH_KEY)
    }


def _update_refusal(submitted: object, existing: dict) -> tuple[str, str] | None:
    """Why a PUT of *submitted* over stored entry *existing* is refused, or None.

    Returns ``(message, code)``. Covers the spec's shape, a carried field other
    than ``headers`` sent with a different value, and a ``url`` change that would
    keep a stored header value; the submitted header values themselves are judged
    by the PUT. The ``mcp.server`` change card
    (``change_card_mcp_server.build_preview``) asks this too, so a card the person
    approves does not fail on Apply.
    """
    carried = _update_carried(existing)
    # Stored env values make the read's placeholder a legal value in this PUT.
    stored_env = {"env"} if _stored_env(existing) else set()
    err = _validate_spec(
        submitted,
        frozenset(carried) | {KIRO_SCOPES_KEY, KIRO_OAUTH_KEY, MARKER_KEY} | stored_env,
    )
    if err:
        return err, "invalid_spec"
    assert isinstance(submitted, dict)  # narrowed by _validate_spec
    for key, on_disk in carried.items():
        if key != "headers" and key in submitted and submitted[key] != on_disk:
            return (
                f"'{key}' is managed by other flows and cannot be edited here — revert it to save",
                "managed_field_not_editable",
            )
    # A stored header value is scoped to the address it was typed for. Keeping it
    # across a url change would silently re-point that credential at a different
    # origin — the next probe would send it there, and that cannot be undone. A
    # map that keeps none (each value typed again, or the header removed) may move.
    if (
        "headers" in carried
        and submitted.get("url", "") != existing.get("url", "")
        and _keeps_stored_header(submitted)
    ):
        return (
            "cannot change 'url' and keep a saved header value — it was given"
            " for the current URL. Type each header's value again, or remove"
            " the header.",
            "url_change_with_stored_headers",
        )
    return None


def _keeps_stored_header(submitted: dict) -> bool:
    """Whether a PUT of *submitted* would keep a stored header value.

    Leaving ``headers`` out keeps them all, and a value naming the placeholder
    keeps one (or is refused by ``_merge_stored_headers``).
    """
    headers = submitted.get("headers")
    if not isinstance(headers, dict):
        return True
    return any(MCP_REDACTED_HEADER_VALUE in str(value) for value in headers.values())


def _clean_spec(spec: dict) -> dict:
    """Normalized copy of a validated spec (drops empty optionals)."""
    out: dict = {}
    if "url" in spec:
        out["url"] = spec["url"]
        if spec.get("headers"):
            out["headers"] = dict(spec["headers"])
        if spec.get("scopes"):
            out["scopes"] = list(spec["scopes"])
        if spec.get("clientId"):
            out["clientId"] = spec["clientId"]
        return out
    out["command"] = spec["command"].strip()
    if spec.get("args"):
        out["args"] = list(spec["args"])
    if spec.get("env"):
        out["env"] = dict(spec["env"])
    return out


def _merge_stored_headers(stored: dict, submitted: object) -> tuple[dict[str, str] | None, str]:
    """Submitted headers with each placeholder resolved, or ``None`` and why not.

    Names may be added, removed or renamed. A value that is exactly the
    placeholder keeps the value stored under that same name, so a renamed or new
    header needs its value typed; any other value with visible text and without
    the placeholder in it is the user's. An empty or whitespace-only value, or
    one that only contains the placeholder, is refused: neither says clearly
    whether the user meant to keep the value or to replace it. The caller has
    already refused a kept value beside a changed ``url``. The reason names only
    header names, which the submission itself holds.
    """
    marker = MCP_REDACTED_HEADER_VALUE
    if not isinstance(submitted, dict):
        return None, "'headers' must be an object of string values"
    merged: dict[str, str] = {}
    for name, value in submitted.items():
        if value == marker:
            if name not in stored:
                return None, (
                    f"'{name}' has no saved value to keep. Type its value instead of"
                    f' "{marker}".'
                )
            merged[name] = stored[name]
        elif isinstance(value, str) and value.strip() and marker not in value:
            merged[name] = value
        elif not (value.strip() if isinstance(value, str) else value):
            return None, (
                f"'{name}' can't be empty. Put back \"{marker}\" exactly to keep"
                " its saved value, type a new value, or remove the header."
            )
        else:
            return None, (
                f"'{name}' mixes \"{marker}\" with other text. Put back"
                f' "{marker}" exactly to keep its saved value, or type a new value.'
            )
    return merged, ""


def _stored_env(existing: dict) -> dict[str, str]:
    """The stored entry's env map, or ``{}`` when it holds none a read redacted."""
    env = existing.get("env")
    return env if isinstance(env, dict) and env else {}


def _merge_stored_env(stored: dict, submitted: dict) -> tuple[dict[str, str] | None, str]:
    """Submitted env with each placeholder resolved to its stored value, or why not.

    A value that is exactly the placeholder keeps the value stored under that
    same name; a name with no stored value cannot keep one. A value that only
    contains the placeholder is refused, because it is neither a kept value nor
    a typed one. Any other value is the user's, and names not submitted are
    removed, as on an edit without redaction. The reason names only env names,
    which a read already shows.
    """
    marker = MCP_REDACTED_HEADER_VALUE
    merged: dict[str, str] = {}
    for name, value in submitted.items():
        if value == marker:
            if name not in stored:
                return None, (
                    f"'{name}' has no saved value to keep. Type its value instead of"
                    f' "{marker}".'
                )
            merged[name] = stored[name]
        elif marker in value:
            return None, (
                f"'{name}' mixes \"{marker}\" with other text. Put back"
                f' "{marker}" exactly to keep its saved value, or type a new value.'
            )
        else:
            merged[name] = value
    return merged, ""


def _resolve_oauth_hints(spec: dict, submitted: dict, existing: dict) -> str | None:
    """Let the submitted spec decide the OAuth hints, wire sibling included.

    Returns an error message when the submission tries to change an ``oauth``
    sub-key that is not one of the hints, or None on success.

    The store speaks ONE spelling (``scopes`` / ``clientId``); the wire spelling
    exists only in the emitted agent spec. But the scope-toggle preservation rule
    copies a global server's spec into the store verbatim, so an entry can already
    hold the wire form -- and those keys fall outside the editable set, so plain
    carried-key restoration puts them back untouched. With no internal key on disk
    the reader correctly falls through to that sibling, and the hint the user just
    removed keeps being requested while the API answers 200.

    So a wire hint is NOT foreign configuration to be carried: it is this entry's
    own hint in the other spelling. When the submitted spec states neither
    spelling of a hint, the field is cleared and the sibling goes with it; when it
    states either, that is authoritative. Sub-keys of ``oauth`` we never owned
    (``issuer``) always survive, matching the emit boundary's surgical edit.

    Tolerating the wire keys on input keeps an unmodified GET -> PUT round trip
    working; it does not make them a second editable vocabulary, because nothing
    here interprets them beyond "this hint is still stated".
    """
    if "url" not in spec:
        return None  # stdio entries carry no OAuth hints
    submitted_oauth = submitted.get(KIRO_OAUTH_KEY)
    prior = existing.get(KIRO_OAUTH_KEY)

    # Sub-keys that are neither hint belong to other flows, so they follow the
    # carried-key rule: matching what is already on disk is fine, anything else is
    # refused. A key with no prior value cannot be stored either -- accepting it
    # and writing nothing would turn an explicit refusal into a silent success.
    _prior_others = {
        k: v
        for k, v in (prior if isinstance(prior, dict) else {}).items()
        if k not in (INTERNAL_CLIENT_ID_KEY, KIRO_SCOPES_KEY)
    }
    if isinstance(submitted_oauth, dict):
        for k, value in submitted_oauth.items():
            if k in (INTERNAL_CLIENT_ID_KEY, KIRO_SCOPES_KEY):
                continue
            if k not in _prior_others or _prior_others[k] != value:
                return (
                    f"'{KIRO_OAUTH_KEY}.{k}' is managed by other flows and cannot be"
                    " edited here — revert it to save"
                )

    # The scopes hint has TWO wire spellings -- top-level and nested under
    # ``oauth`` -- and the reader falls through to either. Both therefore obey one
    # statement test, or a clear would drop the spelling it happened to check and
    # leave the other standing for the reader to resurrect.
    scopes_stated = (
        INTERNAL_SCOPES_KEY in submitted
        or KIRO_SCOPES_KEY in submitted
        or (isinstance(submitted_oauth, dict) and KIRO_SCOPES_KEY in submitted_oauth)
    )
    if not scopes_stated:
        spec.pop(KIRO_SCOPES_KEY, None)
    elif KIRO_SCOPES_KEY in submitted and INTERNAL_SCOPES_KEY not in submitted:
        spec[KIRO_SCOPES_KEY] = submitted[KIRO_SCOPES_KEY]

    # Rebuilt rather than carried: only sub-keys that are neither hint survive
    # untouched, and each hint is re-added solely when the submission states it in
    # a wire spelling AND leaves the internal one unstated. The internal spelling
    # is the one the store and the editor speak, so stating it settles the hint
    # outright -- copying a wire sibling back would leave the reader a fallback
    # that outlives the value it was told to use.
    siblings = dict(_prior_others)
    if isinstance(submitted_oauth, dict):
        if INTERNAL_CLIENT_ID_KEY in submitted_oauth and INTERNAL_CLIENT_ID_KEY not in submitted:
            siblings[INTERNAL_CLIENT_ID_KEY] = submitted_oauth[INTERNAL_CLIENT_ID_KEY]
        if KIRO_SCOPES_KEY in submitted_oauth and INTERNAL_SCOPES_KEY not in submitted:
            siblings[KIRO_SCOPES_KEY] = submitted_oauth[KIRO_SCOPES_KEY]
    if siblings:
        spec[KIRO_OAUTH_KEY] = siblings
    else:
        spec.pop(KIRO_OAUTH_KEY, None)
    return None


def _build_update_spec(
    submitted: object, existing: dict
) -> tuple[dict | None, tuple[str, str] | None]:
    """Build the spec a PUT stores, or its refusal, shared with the card preview."""
    refusal = _update_refusal(submitted, existing)
    if refusal:
        return None, refusal
    assert isinstance(submitted, dict)  # narrowed by _validate_spec
    carried = _update_carried(existing)
    replaced_headers: dict[str, str] | None = None
    on_disk = carried.get("headers")
    if on_disk is not None and "headers" in submitted:
        if submitted["headers"] != redact_mcp_headers(on_disk):
            replaced_headers, header_refusal = _merge_stored_headers(on_disk, submitted["headers"])
            if replaced_headers is None:
                return None, (header_refusal, "stored_headers_not_editable")
    spec = _clean_spec(submitted)
    stored_env = _stored_env(existing)
    if stored_env and spec.get("env"):
        merged_env, env_refusal = _merge_stored_env(stored_env, spec["env"])
        if merged_env is None:
            return None, (env_refusal, "env_placeholder_refused")
        spec["env"] = merged_env
    spec.update(carried)  # preserved verbatim, never dropped
    if replaced_headers is not None:
        spec["headers"] = replaced_headers
        if not replaced_headers:
            del spec["headers"]
    oauth_err = _resolve_oauth_hints(spec, submitted, existing)
    if oauth_err:
        return None, (oauth_err, "oauth_field_not_editable")
    return spec, None


def _load_kirocrew_config_strict() -> dict | None:
    """Load ``<data home>/mcp.json`` distinguishing MISSING from BROKEN.

    Returns ``{}`` when the file doesn't exist or is empty (a fresh add is fine), the
    parsed object when it's valid, and ``None`` when the file exists but
    is malformed.  A file that exists but cannot be read (held by another
    program, no permission) raises its ``OSError``: it may be valid, so the
    caller must not call it malformed.  The batch-add path must refuse to
    write in both cases: the lenient ``_load_json_or_empty`` coerces a broken
    file to ``{}``, and the subsequent atomic write would then silently
    replace EVERY configured server with just the new batch while reporting
    success.
    """
    try:
        text = read_mcp_text(_mcp._kirocrew_mcp_json())
    except FileNotFoundError:
        return {}
    except UnicodeDecodeError:
        return None
    try:
        data = loads_user_json(text, blank_ok=True)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    if "mcpServers" in data and not isinstance(data["mcpServers"], dict):
        return None
    return data


def _conflicting_names(names: dict[str, dict]) -> list[str]:
    """The submitted names some config scope already holds, sorted.

    Reads every scope's config file, so the caller runs it in a worker thread.
    """
    return sorted(n for n in names if _find_server_spec_anywhere(n) is not None)


async def _record_owner_servers(entries: dict[str, dict]) -> None:
    """Record the owner's remote servers so the dashboard sign-in can reach them.

    Best effort: a failed write leaves the server added and working, just not
    offered an in-place sign-in, and is logged rather than failing the request.
    A record that moves to another url or drops (a server turned local) takes
    the grant Crew held under the old one with it.
    """
    from kiro_crew.config.loader import update_config_locked
    from kiro_crew.connections import crew_oauth
    from kiro_crew.connections.owner_servers import record, replaced_urls
    from kiro_crew.dashboard.chat_utils import run_config_write

    dropped: dict[str, str] = {}

    def _record(cfg: dict) -> dict | None:
        dropped.update(replaced_urls(cfg, entries))
        return record(cfg, entries)

    try:
        await run_config_write(update_config_locked, mutate=_record)
    except Exception:  # noqa: BLE001 -- the add itself already landed
        logger.warning("could not record owner MCP servers %s", sorted(entries), exc_info=True)
        return
    await crew_oauth.cancel_owner_sign_ins(dropped)
    await crew_oauth.forget_owner_grants(dropped)


async def _rebuild_agent_config() -> bool:
    """Rebuild the agent spec so the change loads on the next session.

    True only when the spec was rewritten; the caller reports a False to the
    dashboard instead of claiming the change is live.
    """
    return await asyncio.to_thread(rebuild_agent_spec, "MCP custom write")


def _launch_spec(entry: dict) -> dict:
    """*entry* without the keys a save keeps apart from the spec, to tell a real edit."""
    return {k: v for k, v in entry.items() if k not in ("disabled", MARKER_KEY)}


def _loaded_by_new_sessions(names: list[str]) -> list[str]:
    """Those of *names* the default agent spec the rebuild just wrote mounts. Blocking.

    A new chat lacks one it left out (``mcp_dropped_servers``); unreadable, all are kept.
    """
    from kiro_crew.agent import AGENT_FILENAME, kiro_agents_dir_path
    from kiro_crew.agent_discovery import _read_agent_spec

    spec = _read_agent_spec(
        kiro_agents_dir_path() / AGENT_FILENAME, operation="mcp_restart_notice", source="dashboard"
    )
    mounted = (spec or {}).get("mcpServers")
    return [n for n in names if not isinstance(mounted, dict) or mcp_server_alias(n) in mounted]


def _tell_running_sessions(request: web.Request, names: list[str]) -> None:
    """Reach each running session with a change to *names*, without restarting any.

    A session that applies an MCP change at its next turn (KAS re-injects its
    projection, Strands relaunches) is marked for it, as the MCP Servers routes do
    (``mcp_agent_sync._mark_live_sessions``); kiro-cli watches its agent file. Every
    other session lists the servers in its MCP report's ``restart_to_load`` with one
    notice row in its chat. Best effort: the write already landed.
    """
    # Body-scope import: the chat runner is the only import path of its owners,
    # and importing it at module scope from a handler would close a cycle.
    from kiro_crew.dashboard.chat_runner import notice_mcp_restart_to_load

    _mark_live_sessions(request)
    try:
        notice_mcp_restart_to_load(request.app["state"], names)
    except Exception:  # noqa: BLE001 -- the write itself already landed
        logger.warning("could not tell running sessions about %s", names, exc_info=True)


async def api_mcp_custom_add(request: web.Request) -> web.Response:
    """POST /api/mcp/custom — add one or more user-authored MCP servers.

    Body: ``{"servers": {name: spec, ...}, "enable": bool=false,
    "mount_only": bool=false}``. ``mount_only`` is the change card's add: each entry
    is stamped :data:`MOUNT_ONLY_KEY`, so the rebuild mounts it without the
    whole-server grant a page add gets.
    Validates EVERY entry before writing ANY (no partial adds), and
    refuses to clobber existing servers (409 listing the conflicts). A server the
    organization's policy refuses (``mcp_server_policy``) is a 403 for the batch.
    """
    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "mcp_custom_add")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON body", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be an object", "code": "body_not_object"}, status=400
        )

    servers = body.get("servers")
    if not isinstance(servers, dict) or not servers:
        return web.json_response({"error": "'servers' must be a non-empty object"}, status=400)
    if len(servers) > _MAX_SERVERS_PER_ADD:
        return web.json_response(
            {"error": f"too many servers (max {_MAX_SERVERS_PER_ADD})"}, status=400
        )
    enable = body.get("enable", False)
    if not isinstance(enable, bool):
        return web.json_response({"error": "'enable' must be a boolean"}, status=400)
    mount_only = body.get("mount_only", False)
    if not isinstance(mount_only, bool):
        return web.json_response(
            {"error": "'mount_only' must be a boolean", "code": "invalid_mount_only"}, status=400
        )

    # Validate everything up front — one bad entry fails the whole batch
    # so a pasted block never half-applies.
    cleaned: dict[str, dict] = {}
    for name, spec in servers.items():
        if not isinstance(name, str) or not _is_valid_mcp_name(name):
            return web.json_response(
                {"error": f"invalid server name '{str(name)[:64]}'"}, status=400
            )
        err = _validate_spec(spec)
        if err:
            return web.json_response({"error": f"server '{name}': {err}"}, status=400)
        cleaned[name] = _clean_spec(spec)
    # A disabled entry under one of Kiro Crew's own names would mute that
    # server through the store, which no route may do.
    if not enable:
        for name in cleaned:
            builtin = await _mcp._builtin_server_refusal(name)
            if builtin is not None:
                return builtin
    blocked = await asyncio.to_thread(policy_refusal_response, cleaned, action="mcp_custom_add")
    if blocked is not None:
        return blocked

    async with _get_mcp_lock():
        # A commented store is the user's valid file: refused with the same
        # coded 409 the other writers answer, before the strict parse below
        # would call it malformed. A non-UTF-8 file falls through to that parse.
        try:
            await asyncio.to_thread(_mcp._refuse_commented_config, _mcp._kirocrew_mcp_json())
        except UnicodeDecodeError:
            pass
        # Load once, strictly: a malformed existing file must fail the
        # request, never be coerced to {} and overwritten (that would
        # destroy every configured server "successfully").  The read and the
        # collision scan below are blocking file IO, so like the write they
        # run in a worker thread while the lock is held.
        try:
            data = await asyncio.to_thread(_load_kirocrew_config_strict)
        except OSError:
            sel().log_api_access(
                caller="dashboard",
                operation="mcp_custom_add",
                outcome="error",
                source="dashboard",
                resources="mcp.json unreadable — write refused",
            )
            return _mcp._mcp_config_unreadable("the Kiro Crew mcp.json")
        if data is None:
            sel().log_api_access(
                caller="dashboard",
                operation="mcp_custom_add",
                outcome="error",
                source="dashboard",
                resources="mcp.json malformed — write refused",
            )
            return web.json_response(
                {
                    "error": "existing MCP config file is malformed — fix or"
                    f" remove {_mcp._kirocrew_mcp_json()} and retry"
                },
                status=500,
            )
        conflicts = await asyncio.to_thread(_conflicting_names, cleaned)
        if conflicts:
            sel().log_api_access(
                caller="dashboard",
                operation="mcp_custom_add",
                outcome="denied",
                source="dashboard",
                resources=f"custom:{','.join(conflicts)} collision",
            )
            return web.json_response(
                {"error": "name already in use", "conflicts": conflicts}, status=409
            )
        entries = data.setdefault("mcpServers", {})
        for name, spec in cleaned.items():
            entry = dict(spec)
            if not enable:
                entry["disabled"] = True
            if mount_only:
                entry[MOUNT_ONLY_KEY] = True
            entries[name] = entry
        # The secure store write applies an owner-only DACL to its temp file on
        # Windows — blocking filesystem work kept off the event loop.
        await _mcp._offload_named_write(_mcp._atomic_write, _mcp._kirocrew_mcp_json(), data)

    if enable:
        # A Connections card adds its entry here and then starts the sign-in for it.
        from kiro_crew.connections.connect_rollback import note_added

        note_added(cleaned)
    await _record_owner_servers(cleaned)
    spec_rewritten = await _rebuild_agent_config()

    added = sorted(cleaned)
    if spec_rewritten and enable:
        _tell_running_sessions(request, await asyncio.to_thread(_loaded_by_new_sessions, added))
    sel().log_api_access(
        caller="dashboard",
        operation="mcp_custom_add",
        outcome="ok",
        source="dashboard",
        resources=f"custom:{','.join(added)} enabled={enable}",
    )
    return web.json_response(
        {"ok": True, "added": added, "enabled": enable, "agent_spec_rewritten": spec_rewritten}
    )


async def api_mcp_custom_get(request: web.Request) -> web.Response:
    """GET /api/mcp/custom/{name} — the editable spec of one server.

    The servers list endpoint intentionally omits ``env``; the edit modal
    must prefill from the full spec or a save would silently drop the
    user's env vars. Env and header names remain visible, but their values
    are redaction markers that a PUT resolves back to the stored values.
    Reads the same scope PUT writes.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    denied = await require_owner_for_dashboard_caller(request, "mcp_custom_get")
    if denied is not None:
        return denied
    name = request.match_info.get("name", "")
    if not _is_valid_mcp_name(name):
        return web.json_response({"error": f"invalid server name '{name[:64]}'"}, status=400)

    async with _get_mcp_lock():
        entry = await asyncio.to_thread(_get_kirocrew_entry, name)
    if entry is None:
        return web.json_response({"error": f"server '{name}' not found"}, status=404)

    # The launch predicate (fail-closed), so the editor's chip and the table's
    # Disabled row agree on a non-boolean ``disabled``.
    enabled = not mcp_entry_is_muted(entry)
    spec = {k: v for k, v in entry.items() if k != "disabled"}
    for secret_map in ("headers", "env"):
        if secret_map in spec:
            spec[secret_map] = redact_mcp_headers(spec[secret_map])
    return web.json_response({"name": name, "spec": spec, "enabled": enabled})


async def _apply_to_broker(request: web.Request) -> None:
    """Have the running broker take an edited launch before the save answers.

    The page then says that new chats have it. The wait is bounded and a failure only
    leaves the change to the watch's next poll, so the save itself never fails here.
    """
    apply = getattr(request.app.get("state"), "_mcp_declarations_apply", None)
    if apply is None:
        return
    try:
        if not await apply():
            logger.info("mcp: the broker takes the edited server at its next poll")
    except Exception:  # noqa: BLE001 -- the save landed; the next poll applies it
        logger.warning("mcp: could not apply the edited server now", exc_info=True)


async def api_mcp_custom_update(request: web.Request) -> web.Response:
    """PUT /api/mcp/custom/{name} — replace an installed server's spec.

    404 when the name isn't a KiroCrew-managed entry.  The server's
    enabled/disabled state is preserved — editing is not consent to run.

    Keys outside the editable allowlist that already exist on the entry
    (``disabledTools``, ``autoApprove``, …) round-trip: the GET payload
    includes them, an unmodified save is accepted, and their on-disk
    values are preserved verbatim.  They cannot be edited or removed
    through this endpoint — dropping ``disabledTools`` on a save would
    silently widen the agent's tool surface.

    ``headers`` and ``env`` are redacted on read and stay editable: a value that
    is exactly the placeholder keeps the value stored under that same name, any
    other value replaces it, and names may be added or removed. Leaving
    ``headers`` out keeps the stored ones. A stored header value never follows a
    changed ``url``: such a save is refused unless every header it keeps has its
    value typed again.

    The authorship marker is the one exception: it records that Kiro Crew
    wrote an entry into a file it does NOT own, so it has no meaning in the
    store.  An unmodified round trip still SAVES with it present — refusing
    would strand the entry — but it is dropped rather than written back.  That
    keeps "the editor never writes the marker" structurally true: a hand-added
    marker in the store cannot ride a save back out and volunteer the entry
    for management on a shared surface.  A FRESH add carries no tolerated
    keys, so a pasted block naming it is still rejected outright.
    """
    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "mcp_custom_update")
    if denied is not None:
        return denied
    name = request.match_info.get("name", "")
    if not _is_valid_mcp_name(name):
        return web.json_response({"error": f"invalid server name '{name[:64]}'"}, status=400)

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON body", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be an object", "code": "body_not_object"}, status=400
        )
    submitted = body.get("spec")

    async with _get_mcp_lock():
        existing = await asyncio.to_thread(_get_kirocrew_entry, name)
        if existing is None:
            # Not in <data home>/mcp.json — either unknown, or managed by an
            # external scope this endpoint deliberately does not mutate.
            return web.json_response({"error": f"server '{name}' not found"}, status=404)

        spec, refusal = _build_update_spec(submitted, existing)
        if refusal:
            err, code = refusal
            return web.json_response({"error": err, "code": code}, status=400)
        assert spec is not None  # a successful build always returns a spec
        blocked = await asyncio.to_thread(
            policy_refusal_response, {name: spec}, action="mcp_custom_update"
        )
        if blocked is not None:
            return blocked
        # Same offload rationale as the add path: the store write is blocking
        # file IO (owner-only lockdown included, in-process on Windows).
        replaced = await _mcp._offload_named_write(_replace_kirocrew_spec, name, spec)
    if not replaced:
        return web.json_response({"error": f"server '{name}' not found"}, status=404)

    await _record_owner_servers({name: spec})
    spec_rewritten = await _rebuild_agent_config()
    if (
        spec_rewritten
        and not mcp_entry_is_muted(existing)
        and _launch_spec(spec) != _launch_spec(existing)
    ):
        await _apply_to_broker(request)
        _tell_running_sessions(request, await asyncio.to_thread(_loaded_by_new_sessions, [name]))

    sel().log_api_access(
        caller="dashboard",
        operation="mcp_custom_update",
        outcome="ok",
        source="dashboard",
        resources=f"custom:{name}",
    )
    return web.json_response({"ok": True, "name": name, "agent_spec_rewritten": spec_rewritten})

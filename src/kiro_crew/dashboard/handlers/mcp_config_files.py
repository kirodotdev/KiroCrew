"""Where the MCP config files are, and reading, refusing and writing them.

The server-name check and the toggle routes' typed body fields, the Kiro-global ``mcp.json`` path and the Kiro Crew one, the extra
provider scopes an edition adds, the files the servers list skips for their encoding, the
refusal of a commented (JSONC) file, the retrying read of the Kiro-global file, the atomic
write and its off-loop form, resolving which key of a file names a server, the synchronous
config lock the cleanup sweep takes, and the coded error bodies the toggle routes answer
when a file will not parse, read or write, or names no usable server.

Part of the ``kiro_crew.dashboard.handlers.mcp`` family: callers and tests reach every
name here as ``kiro_crew.dashboard.handlers.mcp.<name>``, and a patch there reaches this
module too (:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from functools import partial
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew import platform_compat
from kiro_crew.agent import SharedAgentHomeRefused, _atomic_json_write
from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.paths import data_home, kiro_home
from kiro_crew.mcp_utils import mcp_server_alias
from kiro_crew.user_json import has_json_comments, loads_user_jsonc

logger = logging.getLogger("kiro_crew.dashboard.handlers.mcp")


# Allowlist pattern for MCP server names.  Matches the convention used
# in AIM / kiro-cli (alphanumerics, dashes, underscores, slashes, dots,
# ``@`` for scoped names like ``@org/server``, and ``:`` for app-provided
# keys like ``<app>:<server>`` as enumerated from ``~/.kiro/agents/*.json``)
# and defends against command-injection into subprocess calls that pass the
# name as an argv element (e.g. a capability-manager `uninstall <name>` argv).
# A colon is not a shell metacharacter and names only ever travel as
# list-form argv elements, so admitting it does not widen that surface.
#
# The leading char must be alphanumeric or ``@`` so a name can't begin
# with ``.``, ``/``, or ``:``.  Path-traversal sequences (``..``) are
# rejected separately at validation time below.
_VALID_MCP_NAME_RE = re.compile(r"^[@a-zA-Z0-9][@a-zA-Z0-9/_.:-]*$")
_MAX_MCP_NAME_LEN = 128


def _is_valid_mcp_name(name: str) -> bool:
    """Return True if ``name`` is a well-formed, non-traversal MCP name."""
    if not name or len(name) > _MAX_MCP_NAME_LEN:
        return False
    if ".." in name:  # reject path traversal even if it matches the charset
        return False
    return bool(_VALID_MCP_NAME_RE.fullmatch(name))


# The file the agent spec builder copies from (``agent._kiro_mcp_json``), so a
# server the page writes reaches the chats: under ``KIRO_HOME`` when it is set.
# Override hooks read through the accessors below, never paths resolved at import
# time (``test_lazy_data_home_paths``); tests patch the hooks.
_GLOBAL_MCP_JSON: Path | None = None
_MCP_LOCK_PATH: Path | None = None


def _global_mcp_json() -> Path:
    """kiro-cli's global ``settings/mcp.json``: the override hook, else under ``kiro_home()``."""
    if _GLOBAL_MCP_JSON is not None:
        return _GLOBAL_MCP_JSON
    return kiro_home() / "settings" / "mcp.json"


def _mcp_lock_path() -> Path:
    """The sidecar lock beside :func:`_global_mcp_json`, unless its hook is set."""
    if _MCP_LOCK_PATH is not None:
        return _MCP_LOCK_PATH
    return _global_mcp_json().with_suffix(".lock")


# Surface label carried into the provenance decision so a declined rewrite names
# the file it declined to touch.
_KIRO_GLOBAL_SURFACE = "~/.kiro/settings/mcp.json"


# File-based lock for mcp.json — shared with bridges_mcp_config.py so that app
# registration and dashboard MCP handlers coordinate properly.
# Uses fcntl.flock on a sidecar .lock file (works cross-process too).


class _McpFileLockSync:
    """Synchronous sibling of :class:`_McpFileLock` for the guaranteed-cleanup
    sweep.

    The sweep is dispatched to a worker thread via ``run_in_executor`` (see the
    ``api_mcp_apply`` finally), so this blocking ``acquire_lock`` runs OFF the
    event loop — it must not, and does not, block the loop thread. Running it on
    a worker thread is what makes the cleanup both deadlock-free and
    run-to-completion: (a) the event loop stays free, so any other task that
    currently holds the MCP lock can resume and release it (a loop-blocking
    acquire here would wedge that release → deadlock); and (b) a worker thread is
    not cancelled when the request task is, so the purge finishes even when the
    apply was cancelled mid-flight.
    """

    def __enter__(self) -> None:
        try:
            _global_mcp_json().parent.mkdir(parents=True, exist_ok=True)
            _mcp_lock_path().touch(mode=0o600, exist_ok=True)
            # Non-truncating "r+", kept inline for the same reason as
            # :class:`_McpFileLock` in handlers/mcp.py.
            fd = open(_mcp_lock_path(), "r+")
        except OSError as exc:
            # Same report, same rationale as :class:`_McpFileLock`: the sweep
            # that takes this lock runs under a request's finally, so its
            # refusal is otherwise swallowed with the rest of the cleanup.
            logger.warning(
                "cannot open the mcp config lock %s (%s) -- writes to %s cannot be "
                "serialized, so this update is being skipped",
                _mcp_lock_path(),
                exc.strerror or exc,
                _global_mcp_json(),
            )
            raise
        try:
            platform_compat.acquire_lock(fd.fileno(), exclusive=True)
        except BaseException as exc:
            fd.close()
            # OSError only, as in :class:`_McpFileLock`: the lock's own
            # refusal, never this caller's lifecycle.
            if isinstance(exc, OSError):
                logger.warning("mcp config lock %s: %s", _mcp_lock_path(), exc)
            raise
        self._fd = fd

    def __exit__(self, *args: Any) -> None:
        try:
            platform_compat.release_lock(self._fd.fileno())
        finally:
            self._fd.close()


def _get_mcp_lock_sync() -> _McpFileLockSync:
    """Return a SYNCHRONOUS MCP config file lock (used by the cleanup sweep)."""
    return _McpFileLockSync()


class AmbiguousServerKey(LookupError):
    """*name* is the alias of two or more raw keys in one config map, none exact.

    Raised by :func:`_config_key_for` so that no caller can act on a guess. A
    write that picked one spelling would edit a configuration the user did not
    name; a write that took every spelling would delete a DISTINCT server --
    ``team/foo`` and ``other:team/foo`` both alias to ``team-foo`` and can be two
    servers. Readers treat it as "no entry in this map"; writers refuse and say so.
    """

    def __init__(self, name: str, count: int) -> None:
        super().__init__(
            f"server {name!r} is the alias of {count} entries in this config and none is "
            f"keyed {name!r}; edit the file directly"
        )
        self.name = name
        self.count = count


AmbiguousServerKey.__module__ = "kiro_crew.dashboard.handlers.mcp"


def _resolve_key_from_read(servers: Any, name: str, preferred: str | None = None) -> str | None:
    """The ONE key a writer acts on, computed from the read it is about to write.

    :func:`_config_key_for` on *servers* -- the map the caller has just loaded
    and will write back -- so presence, absence and spelling all come from the
    same read; nothing decided earlier is trusted about what the file holds now.
    *preferred* is the key the request-time preflight resolved for this store
    and it breaks exactly one tie: when the read is ambiguous (two raw keys
    alias to *name*, none exact -- a colliding sibling landed since the
    preflight) and *preferred* is one of them, that entry is the one the user's
    row stood for and it is the one acted on. It never asserts presence: a
    *preferred* key absent from the read is simply not there.
    """
    try:
        return _config_key_for(servers, name)
    except AmbiguousServerKey:
        if (
            preferred is not None
            and isinstance(servers, dict)
            and preferred in servers
            and mcp_server_alias(preferred) == name
        ):
            return preferred
        raise


def _config_key_for(servers: Any, name: str) -> str | None:
    """The ONE key of a ``mcpServers`` map that the row *name* stands for.

    A row is listed under its canonical alias (``list_servers`` step 3b folds
    ``npm:@playwright/mcp`` into ``playwright-mcp``), but the scope files keep
    whatever key the user or the installer wrote, so a lookup by the row's name
    alone MISSES a slash-named entry: the table then stamps the row from nothing
    (a shared disable reads as ``kirocrewManaged: false`` with no file to name)
    and an Uninstall reports ``removed`` while the definition stays in the file.

    Resolution is to exactly one key, never a set. The exact key wins when the
    map holds it: that is the entry step 3b keeps as the row's representative,
    and a raw key beside it (``team/foo`` beside ``team-foo``) is another
    server's configuration, which an Uninstall of this row must not touch. With
    no exact key, the single raw key whose alias is *name* is the row's source.
    Two or more raw keys and no exact key raise :class:`AmbiguousServerKey`;
    ``None`` when nothing names the server. A slash-free name is its own alias,
    so ordinary rows resolve to their own key.
    """
    if not isinstance(servers, dict):
        return None
    if name in servers:
        return name
    matches = [key for key in servers if isinstance(key, str) and mcp_server_alias(key) == name]
    if len(matches) > 1:
        raise AmbiguousServerKey(name, len(matches))
    return matches[0] if matches else None


def _config_entry_for(servers: Any, name: str) -> dict[str, Any] | None:
    """The entry :func:`_config_key_for` resolves *name* to, for a READ.

    ``None`` when no key names the server, when the resolved value is not a
    mapping, or when the name is ambiguous -- a read has nothing to stamp from
    a map it cannot pin to one entry; the row's own aggregate flags, which
    ``list_servers`` computed over every raw key, still carry the disable.
    """
    try:
        key = _config_key_for(servers, name)
    except AmbiguousServerKey:
        return None
    if key is None:
        return None
    entry = servers[key]
    return entry if isinstance(entry, dict) else None


def _string_identifier(body: dict, field: str) -> tuple[str, web.Response | None]:
    """Read one mutation identifier the dashboard's forms post.

    The field must be a STRING before normalization: a truthy non-string
    (array/object/number from a malformed client) otherwise reaches ``.strip()``
    and surfaces as HTTP 500 before any validation runs — past the point where
    such a handler would already hold the config lock or have touched
    persistence. Missing or blank leaves the handlers' required-field responses
    alone; only the TYPE contract is enforced here, and its 400 carries a stable
    machine-readable ``code``.
    """
    raw = body.get(field)
    if raw is None:
        raw = ""
    if isinstance(raw, str):
        return raw.strip(), None
    return "", web.json_response(
        {"error": f"{field} must be a string", "code": f"mcp.{field}_not_string"},
        status=400,
    )


def _enabled_field(body: dict) -> tuple[bool, web.Response | None]:
    """The ``enabled`` toggle field as a bool, or a 400 to return.

    ``(value, None)`` for a real boolean, ``(True, response)`` for anything else.
    An absent field means ``True``, the on default these routes already assumed.
    The toggle writes the value into ``mcp.json`` as given, so a non-boolean handed
    through raw -- the string ``"false"`` is the one that bites, since it is truthy
    -- would turn the server ON while the route answered ok. Only a real boolean is
    accepted, the same ``invalid_enabled`` refusal the cron, updates and webhook
    toggle routes already make, so every toggle route answers a bad ``enabled`` the
    same way.
    """
    enabled = body.get("enabled", True)
    if not isinstance(enabled, bool):
        return True, web.json_response(
            {"error": "enabled must be a boolean", "code": "invalid_enabled"}, status=400
        )
    return enabled, None


# ─── The Kiro Crew mcp.json, provider scopes, reads and writes ──────────

# Resolved per call, never captured at import: an import-time binding freezes
# the data home and defeats pod isolation, the lazy legacy-home migration and
# test isolation. The name below is an opt-in override (None = live home) so
# existing monkeypatch call sites keep working. See config.md "Data Home";
# dashboard/handlers/usage_store.py is the reference implementation.
_KIROCREW_MCP_JSON: Path | None = None


def _mcp_config_corrupt(name: str = "global mcp.json") -> web.Response:
    """The MCP config *name* (the global mcp.json unless said) did not parse."""
    return web.json_response(
        {"error": f"cannot parse {name}", "code": "config_corrupt"}, status=500
    )


def _change_names(changes: list[Any], *, uninstall: bool | None = None) -> list[str]:
    """The valid server names in an apply's *changes*, sorted, each once.

    *uninstall* keeps only the removals (``True``) or only the others (``False``).
    """
    return sorted(
        {
            n
            for c in changes
            if isinstance(c, dict)
            and (uninstall is None or bool(c.get("uninstall")) is uninstall)
            and (n := str(c.get("name", "")).strip())
            and _is_valid_mcp_name(n)
        }
    )


def _change_refused_text(names: list[str]) -> str:
    listed = ", ".join(sorted(names))
    return f"Not saved for {listed}: the entry changed in a file. Check the list, then try again."


def _mcp_change_refused(names: list[str]) -> web.Response:
    """An apply that a config file did not take for *names*: no file holds the server any
    more, or its key there is ambiguous. What held it before still does."""
    return web.json_response(
        {"error": _change_refused_text(names), "code": "mcp_change_refused"}, status=409
    )


def _mcp_not_saved(
    names: list[str], failed: McpConfigWriteFailed, *, partly: str | None, changed: list[str]
) -> web.Response:
    """An apply that stopped at a file it could not write. *names* are the changes left out,
    *partly* the one of them that another file did take, and *changed* the ones an earlier
    file did not take, for a reason of their own."""
    if partly not in names:
        partly = None  # its removal was finished after all, by the cleanup sweep
    whole = ", ".join(n for n in names if n != partly)
    said = f"Not saved for {whole}" if whole else f"Saved only in part for {partly}"
    if whole and partly:
        said += f", and only in part for {partly}"
    said += f": {failed.reason_text}."
    if changed:
        said += f" {_change_refused_text(changed)}"
    return web.json_response({"error": said, "code": "config_write_failed"}, status=500)


def _mcp_config_unreadable(name: str = "global mcp.json") -> web.Response:
    """The MCP config *name* (the global mcp.json unless said) exists but could not be read."""
    return web.json_response(
        {"error": f"cannot read {name}", "code": "config_unreadable"}, status=500
    )


def _mcp_config_busy(route: str) -> web.Response:
    """An MCP config file another process held past the read retry; the client retries.

    Call this inside the ``except`` block, where ``exc_info`` still sees it.
    """
    logger.warning("%s: an MCP config file stayed held after retries", route, exc_info=True)
    return web.json_response(
        {"error": "MCP config is busy; retry", "code": "mcp_config_busy"}, status=503
    )


def _read_global_mcp_text() -> str:
    """The global mcp.json's text, retrying the Windows sharing-violation window.

    Blocking, and the retry is off on the event loop: callers offload it. A
    ``PermissionError`` that outlasts the retry propagates to the caller.
    """
    from kiro_crew.atomic_write import read_bytes_with_retry
    from kiro_crew.mcp_file_save import read_settled

    path = _global_mcp_json()
    return read_settled(path, lambda: read_bytes_with_retry(path)).decode("utf-8")


def _load_config_or_refusal(
    path: Path, *, name: str = "global mcp.json"
) -> dict[str, Any] | web.Response:
    """Read a user MCP config for a read-modify-write, or the reply refusing it.

    A missing or empty file is an empty document. A file that does not decode, does not
    parse, or whose root or ``mcpServers`` is not an object is the user's text,
    not an empty one: a writer that treated it as empty would replace every
    server in it, so it is refused (:func:`_mcp_config_corrupt`) and its bytes
    stay untouched. A file that exists but cannot be read is refused as
    unreadable (:func:`_mcp_config_unreadable`). Comments parse here; the
    writers refuse a commented file separately (:func:`_refuse_commented_config`).
    *name* is how the refusal names the file.
    """
    loaded = _load_config_or_reason(path)
    if isinstance(loaded, dict):
        return loaded
    if loaded == "unreadable":
        return _mcp_config_unreadable(name)
    return _mcp_config_corrupt(name)


def _load_config_or_reason(path: Path) -> dict[str, Any] | str:
    """:func:`_load_config_or_refusal` for a caller with no reply.

    Answers the document, or ``"unreadable"`` (the file exists but could not be
    read) or ``"corrupt"`` (it does not decode, parse, or hold an object), so a
    caller can still name which refusal applies.
    """
    from kiro_crew.mcp_file_save import read_mcp_text

    try:
        data = loads_user_jsonc(read_mcp_text(path), blank_ok=True)
    except FileNotFoundError:
        return {"mcpServers": {}}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "corrupt"
    except OSError:
        return "unreadable"
    if not isinstance(data, dict) or not isinstance(data.setdefault("mcpServers", {}), dict):
        return "corrupt"
    return data


def _load_config_for_update(path: Path) -> dict[str, Any] | None:
    """:func:`_load_config_or_refusal` for a caller with no reply: ``None`` when refused."""
    loaded = _load_config_or_reason(path)
    return loaded if isinstance(loaded, dict) else None


def _mcp_write_failed(route: str, name: str = "global mcp.json") -> web.Response:
    """A failed MCP config write (the global mcp.json unless *name* says), answered
    with a code and a fixed sentence.

    The exception's own text is for the server log; the client switches on the
    code. Call this inside the ``except`` block, where ``exc_info`` still sees it.
    """
    logger.warning("%s: %s write failed", route, name, exc_info=True)
    file_name = name.split()[-1]
    return web.json_response(
        {"error": f"failed to write {file_name}", "code": "config_write_failed"}, status=500
    )


def _mcp_server_not_found(name: str) -> web.Response:
    """No scope configures a server by this name."""
    return web.json_response(
        {"error": f"server {name!r} not found", "code": "mcp_server_not_found"}, status=404
    )


def _mcp_spec_invalid(name: str, spec: Any) -> web.Response:
    """The server's entry is neither an object nor a bare command string."""
    return web.json_response(
        {
            "error": f"server {name!r} has invalid config type: {type(spec).__name__}",
            "code": "mcp_server_config_invalid",
        },
        status=500,
    )


def _kirocrew_mcp_json() -> Path:
    """Kiro Crew-scope ``mcp.json`` path, resolved against the live data home."""
    return _KIROCREW_MCP_JSON if _KIROCREW_MCP_JSON is not None else data_home() / "mcp.json"


def _extra_mcp_scopes() -> list:
    """Edition-contributed provider MCP config scopes (CPP seam).

    Public Default returns ``[]`` so the core writes the Kiro global only; a
    companion contributes additional provider scopes (e.g. Claude Code's
    ``~/.claude.json``). Deferred context read so this module never imports the
    platform package at load; fails closed to no extra scopes.
    """
    from kiro_crew.platform.context import current_context, safe_context_call

    return safe_context_call(
        lambda: list(current_context().mcp_tooling.extra_mcp_scopes()),
        fallback_factory=list,
        log_message="extra_mcp_scopes lookup failed; using none",
    )


async def api_mcp_global_scopes(request: web.Request) -> web.Response:
    """GET /api/mcp/scopes — extra provider global MCP scopes (CPP seam).

    Returns the provider-specific global scopes an edition contributes via
    ``extra_mcp_scopes()``, so the dashboard's Installed-Integrations "Globals"
    column can render a badge per scope instead of hardcoding a provider name.
    The public Default returns ``[]`` (the core manages only the Kiro global,
    which the UI renders unconditionally); a companion returns e.g.
    ``[{"id": "ccGlobal", "label": "Claude"}]``. ``id`` is the presence/apply
    key (``f"{scope.id}Global"``) the UI uses for toggle + apply.
    """
    scopes = [{"id": f"{s.id}Global", "label": s.label or s.id} for s in _extra_mcp_scopes()]
    return web.json_response({"scopes": scopes})


def _unreadable_mcp_files() -> list[dict[str, str]]:
    """Each MCP config file the servers list has to leave out, home as ``~``."""
    from kiro_crew.mcp_discovery import _load_mcp_json_by_source  # circular import

    skipped: list[tuple[Path, str]] = []
    _load_mcp_json_by_source(skipped=skipped)
    return [{"file": _shown_path(path), "reason": reason} for path, reason in skipped]


def _shown_path(path: Path) -> str:
    """*path* as the page names it, with the home folder as ``~``."""
    home = Path.home()
    return f"~/{path.relative_to(home).as_posix()}" if path.is_relative_to(home) else str(path)


async def api_mcp_unreadable_files(request: web.Request) -> web.Response:
    """GET /api/mcp/unreadable — the MCP config files the servers list skipped.

    A file that is not UTF-8 text (UTF-16, UTF-32, Latin-1), is not JSON, holds no
    object of servers or cannot be opened is skipped, so it adds no row to
    ``GET /api/mcp`` and nothing there says why its servers are missing. This names
    each one with its reason, never its content. An encoding gets the fixed repair
    reason the chat notice gives (``user_json.wide_bom_reason`` or
    ``user_json.NOT_UTF8_REASON``). ``agent_config_blocked`` is there while the agent
    config cannot be written because this account may not open Kiro Crew's own record
    files, so no chat gets a change to the list: the reason with the repair command.
    The scan reads files, so it runs off the loop.
    """
    from kiro_crew.host_import_ledger import blocked_record_files

    body: dict[str, object] = {"files": await asyncio.to_thread(_unreadable_mcp_files)}
    if why := await asyncio.to_thread(blocked_record_files):
        body["agent_config_blocked"] = f"{why}, then restart Kiro Crew."
    return web.json_response(body)


#: Error code for a write refused because the file holds JSONC (see below).
MCP_CONFIG_HAS_COMMENTS = "mcp_config_has_comments"


def _has_json_comments_on_disk(path: Path) -> bool:
    """Whether *path* parses only as JSONC (comments or trailing commas).

    Readers accept such a file (``loads_user_jsonc``), but every writer here
    emits plain JSON, so writing it back would drop the user's comments and
    commented-out servers. Writers refuse instead of rewriting it.
    """
    from kiro_crew.mcp_file_save import read_mcp_text

    try:
        text = read_mcp_text(path)
    except OSError:
        return False
    return has_json_comments(text)


class McpConfigHasComments(web.HTTPConflict):
    """A write refused because its target file holds JSONC.

    An HTTP 409 with a coded JSON body, so a handler that lets it propagate
    answers the client directly.
    """

    def __init__(self, path: Path) -> None:
        super().__init__(
            text=json.dumps(
                {
                    "error": (
                        f"{path} has comments or trailing commas; saving would rewrite "
                        "it as plain JSON and drop them. Remove them, or edit the file "
                        "directly."
                    ),
                    "code": MCP_CONFIG_HAS_COMMENTS,
                }
            ),
            content_type="application/json",
        )
        self.path = path


McpConfigHasComments.__module__ = "kiro_crew.dashboard.handlers.mcp"


def _user_mcp_config_paths() -> list[Path]:
    """The MCP config files a person edits by hand, which may hold JSONC."""
    return [
        _kirocrew_mcp_json(),
        _global_mcp_json(),
        *(scope.global_json for scope in _extra_mcp_scopes()),
    ]


def _refuse_commented_config(*paths: Path) -> None:
    """Raise :class:`McpConfigHasComments` when any of *paths* holds JSONC.

    The write helpers call it, so no writer can rewrite such a file; a handler
    with other side effects also calls it before the first of them, so its
    work is refused whole instead of stopping part way. A file that is not
    UTF-8 raises ``UnicodeDecodeError`` rather than reading as comment-free, so
    no writer replaces it; a route that runs this check up front answers that
    raise as ``config_corrupt``.
    """
    for path in paths:
        if _has_json_comments_on_disk(path):
            raise McpConfigHasComments(path)


def _load_json_or_empty(path: Path) -> dict[str, Any]:
    """Load JSON from a path; return empty dict on missing/malformed/unreadable.

    Catches the broad ``OSError`` (not just ``FileNotFoundError``) so a
    ``PermissionError`` or ``IsADirectoryError`` on a user-owned file like
    ``~/.claude.json`` won't crash ``api_mcp_apply`` mid-batch and leave
    partially-applied changes without a rebuild. ``UnicodeDecodeError`` covers a
    hand-edited file saved in a legacy code page, which is not valid UTF-8.
    """
    from kiro_crew.mcp_file_save import read_mcp_text

    try:
        data = loads_user_jsonc(read_mcp_text(path))
        return data if isinstance(data, dict) else {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}


async def _offload_config_write(fn, /, *args, **kwargs):
    """Run a store-writing helper in a worker thread, surviving cancellation.

    A worker thread cannot be cancelled, so the write always runs to completion;
    the job here is to keep the CALLER from unwinding before it does. Awaiting
    the future through ``asyncio.shield`` and, on ``CancelledError``, re-awaiting
    it guarantees the write has finished before the cancellation propagates.
    Without this, a cancelled request task would release the MCP lock (or begin
    teardown) while the thread is still mutating the store, letting a concurrent
    purge interleave with the stale write.

    The drain is a LOOP, not a single re-await, because the drain is itself
    cancellable: a second cancellation arriving while it is in flight would
    cancel the drain and unwind the caller with the worker still writing —
    exactly the window this function exists to close. Each re-shield absorbs one
    more cancellation, so the guarantees hold under REPEATED cancellation:

    * the write always runs to completion before this returns or raises;
    * if cancelled, ``CancelledError`` is re-raised AFTER the drain;
    * an exception from the write still propagates (and, as before, takes
      precedence over a pending cancellation).

    Same pattern as the dangling-uninstall sweep in ``mcp_config_purge``.
    """
    loop = asyncio.get_running_loop()
    future = loop.run_in_executor(None, partial(fn, *args, **kwargs))
    cancelled: asyncio.CancelledError | None = None
    while True:
        try:
            result = await asyncio.shield(future)
            break
        except asyncio.CancelledError as exc:
            # Remember the FIRST cancellation and keep draining. Once the future
            # is done, ``await shield(...)`` returns without suspending, so this
            # cannot spin: the loop turns only on an actual new cancellation.
            if cancelled is None:
                cancelled = exc
    if cancelled is not None:
        raise cancelled
    return result


class McpConfigWriteFailed(web.HTTPInternalServerError):
    """A settings file could not be written: the disk is full, or it is read-only.

    An HTTP 500 with a coded JSON body that names the file and the system's own
    words for the cause, so a handler that lets it propagate answers the client
    with them. The file keeps what it held: every write replaces it whole.
    """

    def __init__(self, cause: OSError) -> None:
        # A failed rename carries both names, and a writer's temp file means nothing to
        # the person: the settings file is the second, or the folder is what refused.
        named = cause.filename2 or cause.filename
        if named and cause.filename2 is None and Path(named).suffix == ".tmp":
            named = Path(named).parent
        shown = _shown_path(Path(named)) if named else "a settings file"
        self.reason_text = f"could not write {shown}" + (
            f" ({cause.strerror})" if cause.strerror else ""
        )
        super().__init__(
            text=json.dumps({"error": self.reason_text, "code": "config_write_failed"}),
            content_type="application/json",
        )


McpConfigWriteFailed.__module__ = "kiro_crew.dashboard.handlers.mcp"


async def _offload_named_write(fn, /, *args, **kwargs):
    """:func:`_offload_config_write`, raising :class:`McpConfigWriteFailed` on a failed write.

    ``SharedAgentHomeRefused`` is a refusal with an answer of its own, so it passes through.
    """
    try:
        return await _offload_config_write(fn, *args, **kwargs)
    except SharedAgentHomeRefused:
        raise
    except OSError as exc:
        logger.warning("an MCP settings file could not be written", exc_info=True)
        raise McpConfigWriteFailed(exc) from exc


async def _offload_noted_write(note: list, fn, /, *args, **kwargs):
    """:func:`_offload_named_write`, appending *fn*'s result to *note* in the worker.

    The note is written before a cancellation unwinds the caller, so a caller that
    must clean up after a write that landed can tell it did.
    """

    def _run():
        result = fn(*args, **kwargs)
        note.append(result)
        return result

    return await _offload_named_write(_run)


def _atomic_write(path: Path, data: dict) -> None:
    """Atomic JSON write; secret-aware for the store owned by Kiro Crew.

    That store is secret-bearing by construction (``env`` values and remote
    ``headers`` carry credentials), so it is published through
    :func:`kiro_crew.atomic_write.atomic_write` with ``restrict_to_owner=True``
    — the owner-only lockdown lands on the temp file BEFORE any payload byte,
    so the credential never exists in a file readable under the parent
    directory's inherited permissions.  The writer's default fail-closed
    policy is kept deliberately: a store this surface cannot protect is not
    written, and the caller's request fails visibly rather than publishing a
    credential another OS user could read.  On Windows the lockdown rewrites
    the file's DACL, so async callers hand the whole write to a worker
    thread rather than call this on the event loop.  Other paths (the shared
    global file, agent files) keep the mode-preserving helper — their
    lifecycles are owned by other tools.

    Raises :class:`McpConfigHasComments` when *path* is a hand-edited MCP config
    (:func:`_user_mcp_config_paths`) and the file on disk holds JSONC.
    """
    if path in _user_mcp_config_paths():
        _refuse_commented_config(path)
    try:
        _publish(path, data)
    except OSError as exc:
        # The writers name their temp file or nothing; the reader needs the file itself.
        exc.filename = str(path)
        raise


def _publish(path: Path, data: dict) -> None:
    """The write half of :func:`_atomic_write`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path == _kirocrew_mcp_json():
        # Imported here so the facade serves no extra module names.
        import os

        from kiro_crew.atomic_write import on_event_loop, refuse_linked_parent
        from kiro_crew.config import write_provenance
        from kiro_crew.mcp_file_save import save_in_place

        content = (json.dumps(data, indent=2) + "\n").encode("utf-8")
        refuse_linked_parent(path)
        if save_in_place(path, content):
            return
        # The store is sealed read-only in every sandbox, and this save is a new inode, so
        # it is recorded for the launcher's pin (``config.write_provenance``).
        atomic_write(
            path,
            content,
            restrict_to_owner=True,
            # A power cut must not leave the server list empty.
            fsync=not on_event_loop(),
            on_staged=write_provenance.staging_hook(path) if os.name == "posix" else None,
        )
    else:
        _atomic_json_write(path, data)

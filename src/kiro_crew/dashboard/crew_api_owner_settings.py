"""The Owner routes of the gateway-wide settings: ``/v1/crew/owner/settings``.

The dashboard's Settings pages are the usual place to read and change these, and
``kirocrew config`` does it on the gateway's own machine. These routes are for an owner's
program that is on another machine or cannot run a command there.

- ``GET`` answers each setting in :data:`SETTINGS` with the value the gateway loads, what
  ``config.json`` stores, which file sets it, whether and when a change takes effect, and
  one ``version`` for all of them. Each file is taken once, as the loader takes it at that
  moment, and nothing is written.
- ``PATCH`` takes that ``version`` and one or more settings, and saves all of them in
  one write or none of them.

While a save is on its way, a read may show a value that is not saved yet: read again for
the settled one.

A stored value nested past the config's nesting bound is answered as a line of text that says so.

The list is closed. Any other key is ``400 setting_not_available``: the answer does not
say whether such a key exists, and never holds its value. Nothing about sign-in,
credentials, listeners, sandboxing, approval, deny rules, policy, MCP servers or commands
is on it.

A value passes the check the dashboard makes for the same key
(``handlers.core._check_config_value``, and the two rules the Logs and Sub-agents
controls keep), and is saved through the same locked write. The version is compared, and
everything else that depends on the files is judged, inside that lock and on the bytes the
save starts from: once one caller's change is saved, another that read the same version
gets ``409 settings_changed``. A change is applied to the running gateway only after it is
on disk.

Who may call: the machine owner alone. :func:`owner_route` refuses an app credential
``403 owner_only`` and :func:`_host_owner_refusal` refuses a Shared Crew teammate, whose
rule is the ``gateway_settings.access`` row of ``shared_crew/teammate_rules.py``, and a
loopback internal caller. Both are refused before the body is read.

Every ``PATCH`` this route judges files its outcome in the security event log, with the
real caller and the ``version`` the request sent:

- A changed key files two rows with the stored value before and after: ``requested``
  before the save, and ``ok`` after it. When a ``requested`` row cannot be written, nothing
  is saved and the answer is ``503 audit_unavailable``. A log level that is stored already
  and only moves the running logger files the same two rows, with the level the logger ran
  at as the value before.
- The keys sent that change nothing file one ``ok`` row together, with ``changed: false``.
- A change that is not made files one row, after any ``requested`` ones: ``denied`` for a
  4xx and ``error`` for a 5xx, with the code, the listed settings the request named (``fields``), how many other keys it
  named (``unlisted``) and what the answer's ``param`` names (``field``). It holds no value.

The rows of a change that reached the lock are filed by the thread that saves it, right
after the save. Once the body is read, a cancelled request (a gateway that stops) still
runs to its end: the save, its rows and its effect, and the config lock is held until the
save is done. A process that is killed between the save and its ``ok`` row leaves the
``requested`` row alone, so a ``requested`` row with no outcome means "read the settings".

A caller refused ``403 owner_only`` files the owner gate's own row, which names no setting:
the body is not read. While the log cannot start there is no row, and every request is
``503 audit_unavailable``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import operator
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import Handler, owner_route
from kiro_crew.dashboard.crew_api_owner_bot_config import (
    _VIA,
    _audit,
    _audit_soon,
    _error,
    _same_json,
    _shown,
    audit_gated,
)
from kiro_crew.user_json import exceeds_nesting

logger = logging.getLogger(__name__)

READ_OPERATION: Final = "crew_api.owner_settings.read"
UPDATE_OPERATION: Final = "crew_api.owner_settings.update"

NOW: Final = "now"
NEW_SESSIONS: Final = "new_sessions"
RESTART: Final = "restart"

_BACKEND: Final = "agent.acp_backend"
_SUBAGENTS: Final = "agent.max_subagents"
_CRON_WORKERS: Final = "cron.max_workers"
_LOG_LEVEL: Final = "agent.log_level"
_MODEL: Final = "agent.model"
_ROUTED: Final = "agent.model_jev_route"
#: Every setting these routes read and write, and when a change reaches the running
#: gateway. A test holds ``restart`` to ``config.schema.requires_restart``.
SETTINGS: Final[Mapping[str, str]] = {
    "agent.model": NEW_SESSIONS,
    "agent.fallback_model": NOW,
    _BACKEND: NEW_SESSIONS,
    _SUBAGENTS: NOW,
    # The cron worker pool restarts with the new size by itself after a save.
    _CRON_WORKERS: NOW,
    _LOG_LEVEL: NOW,
    "timezone": NOW,
}

_BODY_FIELDS: Final = frozenset({"version", "settings"})
_BODY_MAX: Final = 16384
#: How much of a key the caller sent an answer or an audit row repeats.
_KEY_CHARS: Final = 100

#: The value before and after, by key.
_Changes = dict[str, tuple[Any, Any]]


class _Refused(Exception):
    """A change this route does not make: the contract error's parts."""

    def __init__(self, status: int, code: str, message: str, param: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.param = param


_TOO_DEEP: Final = "(a value nested too deeply to show)"


def _in_use(path: Path) -> bytes | None:
    """The bytes of the settings file at *path* that the loader parses now. ``None`` for none.

    BLOCKING. Where the sandbox seals the file that is the gateway-endorsed copy, so a hand
    edit that waits for review is not in them; a file with no copy, and every file elsewhere,
    is read as it is, on one handle that never waits. Not ``reconciled_bytes``, the loader's
    entry: it can take over a file an older release wrote, and this read writes nothing.

    shortcut: a save endorses before it publishes, so during one, and after one killed in
    between, this is the version on its way. Telling the two apart belongs to the writer.
    """
    from kiro_crew.config import loosening_provenance as provenance

    if provenance.enforcement_active():
        held = provenance.endorsed_bytes(path.name)
        if held is not None:
            return held
    try:
        raw = provenance.read_regular_with_retry(path)
    except FileNotFoundError:
        return None
    content = provenance._as_config_text(raw)
    if content is None:
        raise ValueError("not UTF-8")
    return content


def _document(content: bytes | None) -> dict[str, Any]:
    """*content* parsed as the loader parses it, bytes and all. No file is ``{}``."""
    if content is None:
        return {}
    try:
        doc = json.loads(content)
    except RecursionError as exc:
        raise ValueError("nested too deeply") from exc
    if not isinstance(doc, dict):
        raise ValueError("not a JSON object")
    return doc


def _entry(doc: Mapping[str, Any], key: str) -> tuple[bool, Any]:
    """Whether *doc* sets *key*, and to what."""
    node: Any = doc
    *sections, leaf = key.split(".")
    for section in sections:
        node = node.get(section) if isinstance(node, dict) else None
    return (True, node[leaf]) if isinstance(node, dict) and leaf in node else (False, None)


def _overrides(overlay: Mapping[str, Any], key: str) -> bool:
    """Whether ``config.local.json`` decides *key*: it sets it, or replaces its section."""
    section, _, leaf = key.partition(".")
    if leaf and section in overlay and not isinstance(overlay[section], dict):
        return True
    return _entry(overlay, key)[0]


def _unwritable_section(base: Mapping[str, Any], key: str) -> bool:
    """Whether *base* holds something other than an object where *key*'s section goes."""
    section, _, leaf = key.partition(".")
    return bool(leaf) and section in base and not isinstance(base[section], dict)


def _as_json(value: Any) -> Any:
    """*value*, or its text when it holds a number JSON has no form for, such as ``NaN``.

    One nested past the config's nesting bound cannot be encoded safely, and is said so.
    """
    if exceeds_nesting(value):
        return _TOO_DEEP
    try:
        json.dumps(value, allow_nan=False)
    except ValueError:
        return json.dumps(value)
    return value


def _loaded(base: dict[str, Any], overlay: dict[str, Any]) -> Any:
    """The config the gateway loads from these two documents, over the listed sections.

    Validation may change both, so the caller passes documents it reads nothing else from.

    The loader's own merge, validation and build, over the sections this route lists. Not
    ``KiroCrewConfig.load()`` or ``read_config_document()``: they read the files again, the
    first saves an old-format file in the new format, and the second can file a security
    event. ``test_the_value_is_the_one_the_loader_gives`` holds the two to one answer.
    """
    from kiro_crew.config.loader import config_path
    from kiro_crew.config.loader_pipeline import ConfigDocument, build_config
    from kiro_crew.config.resolution import _deep_merge
    from kiro_crew.config.validation import validate_config_data

    merged = _deep_merge(base, overlay)
    tops = {key.partition(".")[0] for key in SETTINGS}
    data = {top: merged[top] for top in tops if top in merged}
    return build_config(
        ConfigDocument(
            ticket=0,
            path=config_path(),
            data=validate_config_data(data),
            loaded=True,
            content_digest=None,
        )
    )


def _values(cfg: Any) -> dict[str, Any]:
    """The value of each listed setting in *cfg*, as the routes give it."""
    from kiro_crew.agent_sdk.backends import backend_to_stored, policy_denied_placeholder
    from kiro_crew.config.loader import MAX_SUBAGENTS_FIXED_FLOOR

    values = {key: operator.attrgetter(key)(cfg) for key in SETTINGS}
    # The load raises a pin below the floor before it builds; 0 sizes the cap by itself.
    if values[_SUBAGENTS]:
        values[_SUBAGENTS] = max(values[_SUBAGENTS], MAX_SUBAGENTS_FIXED_FLOOR)
    harness = str(values[_BACKEND])
    # A policy that denies every harness keeps one as a placeholder no session starts on.
    values[_BACKEND] = None if policy_denied_placeholder(harness) else backend_to_stored(harness)
    return values


def _loaded_values(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """The value of each listed setting the gateway loads from these two documents."""
    return _values(_loaded(base, overlay))


def _overlay_bytes() -> bytes | None:
    """``config.local.json``. BLOCKING. ``None`` for no file and one the loader leaves out."""
    from kiro_crew.config.loader_locations import config_local_path

    try:
        content = _in_use(config_local_path())
        _document(content)
    except (OSError, ValueError):
        return None
    return content


def _files() -> tuple[bytes | None, bytes | None]:
    """``config.json`` and ``config.local.json``, or ``ConfigReadError``. BLOCKING."""
    from kiro_crew.config.loader import ConfigReadError, config_path

    try:
        content = _in_use(config_path())
        _document(content)
    except (OSError, ValueError) as exc:
        raise ConfigReadError(f"config.json could not be read: {exc}") from exc
    return content, _overlay_bytes()


def _own(doc: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of *doc* the load may change. ``copy.deepcopy`` overflows on a deep value."""
    return _document(json.dumps(doc).encode())


def _version(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> str:
    """A digest of what the two documents hold for the listed settings.

    Those alone, so a save of another setting does not move it.
    """
    rows = [
        [key, _entry(base, key), _overrides(overlay, key), _entry(overlay, key)]
        for key in sorted(SETTINGS)
    ]
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:32]


def _allowed_backends() -> list[str]:
    """The harnesses this machine's policy allows: what ``GET`` lists and ``PATCH`` takes.

    A policy that denies every harness leaves one selectable as a placeholder, and no
    session starts on it: this list is then empty.
    """
    from kiro_crew.agent_sdk.backends import (
        backend_to_stored,
        policy_denied_placeholder,
        selectable_backends,
    )

    return sorted(
        backend_to_stored(b) for b in selectable_backends() if not policy_denied_placeholder(b)
    )


def _too_deep_to_save(doc: Mapping[str, Any]) -> bool:
    """Whether the writer's own encoding of *doc* overflows.

    shortcut: the save encodes from a deeper stack, so a document within a few levels of
    the limit passes here and is refused there; give both one bound if one is ever met.
    """
    try:
        json.dumps(doc, indent=2)
    except RecursionError:
        return True
    return False


def _startable(choices: list[str], loaded: Any) -> bool:
    """Whether the save's sandbox check takes one of *choices* under *loaded*. BLOCKING.

    A harness the check never judges answers at once. Only a policy that leaves none
    of those makes the read probe the sandbox, which loads the config.
    """
    from kiro_crew.agent_sdk.backends import backend_from_stored, resolve_selected_backend
    from kiro_crew.agent_sdk.tool_gate import is_enforced
    from kiro_crew.dashboard.handlers.core import _acp_backend_sandbox_refusal

    if any(not is_enforced(resolve_selected_backend(backend_from_stored(c))) for c in choices):
        return True
    configured = (str(loaded.agent.sandbox), loaded.agent.harness_sandbox)
    return any(not _acp_backend_sandbox_refusal(choice, configured) for choice in choices)


def _snapshot() -> dict[str, Any]:
    """The body both routes answer, all of it from one version of each file. BLOCKING."""
    from kiro_crew.config import loosening_provenance as provenance
    from kiro_crew.edition_locks import config_path_locked
    from kiro_crew.executors import cron_pool_size

    contents = _files()
    base, overlay = (_document(content) for content in contents)
    # Parsed again for the load, which may change what it is given.
    loaded = _loaded(*(_document(content) for content in contents))
    values = _values(loaded)
    choices = _allowed_backends()
    blocked = provenance.edit_waits(provenance.LEAF_CONFIG) or _too_deep_to_save(base)
    startable = _startable(choices, loaded)
    settings: dict[str, dict[str, Any]] = {}
    for key, takes_effect in SETTINGS.items():
        stored, saved = _entry(base, key)
        overridden = _overrides(overlay, key)
        settings[key] = {
            "value": _as_json(values[key]),
            "saved": _as_json(saved),
            "source": "local_override" if overridden else "config" if stored else "default",
            "writable": not (
                blocked
                or overridden
                or _unwritable_section(base, key)
                or config_path_locked(key)
                or (key == _BACKEND and not startable)
            ),
            "takes_effect": takes_effect,
            # The one listed setting that waits for its part, the cron worker pool, to restart.
            "restart_pending": key == _CRON_WORKERS and values[key] != cron_pool_size(),
        }
    settings[_BACKEND]["choices"] = choices
    return {"version": _version(base, overlay), "settings": settings}


_UNREADABLE: Final = "config.json could not be read as settings; nothing was saved"


async def _unreadable(request: web.Request, *, saved: bool = False) -> web.Response:
    from kiro_crew.notifications.config_syntax_note import ring_for_refused_save

    await ring_for_refused_save(request.app.get("state"))
    return _error(
        request,
        500,
        "config_unreadable",
        (
            "the settings were saved, but config.json could not be read back as settings"
            if saved
            else _UNREADABLE
        ),
    )


async def _answer(request: web.Request, *, saved: bool = False) -> web.Response:
    from kiro_crew.config.loader import ConfigReadError

    try:
        return web.json_response(await asyncio.to_thread(_snapshot))
    except ConfigReadError:
        if saved:
            return await _unreadable(request, saved=True)
        # A read is not a refused save: it does not ring the bell again.
        return _error(
            request, 500, "config_unreadable", "config.json could not be read as settings"
        )
    except Exception:
        logger.exception("the gateway settings could not be read")
        return _error(
            request,
            500,
            "internal_error",
            ("the settings were saved, but " if saved else "")
            + "the gateway could not answer; read the settings again",
        )


async def _read(request: web.Request) -> web.StreamResponse:
    if (denied := await _host_owner_refusal(request, READ_OPERATION)) is not None:
        return denied
    return await _answer(request)


# ── the change ────────────────────────────────────────────────────────────────


def _bad(message: str, param: str | None = None) -> _Refused:
    return _Refused(400, "invalid_request", message, param)


async def _body(request: web.Request) -> dict[str, Any]:
    """The request's JSON object, or :class:`_Refused`."""
    raw = bytearray()
    while len(raw) <= _BODY_MAX:
        try:
            chunk = await request.content.read(_BODY_MAX + 1 - len(raw))
        except web.RequestPayloadError:  # such as a body that is not its Content-Encoding
            raise _bad("the body could not be read") from None
        if not chunk:
            break
        raw.extend(chunk)
    if len(raw) > _BODY_MAX:
        raise _bad("the body is too large")
    try:
        body = json.loads(raw.decode(request.charset or "utf-8"))
    except (ValueError, LookupError, RecursionError):
        # LookupError: a Content-Type charset Python does not know.
        raise _bad("the body is not JSON") from None
    if not isinstance(body, dict):
        raise _bad("the body must be a JSON object")
    return body


def _sent(body: Mapping[str, Any]) -> dict[str, Any]:
    """What an audit row says of the request *body*: its version and settings, no value.

    Keys off the list are counted, not listed: the caller chose them, so they can be any
    text, and any number of them.
    """
    version, settings = body.get("version"), body.get("settings")
    named = settings if isinstance(settings, dict) else {}
    fields = sorted(key for key in named if key in SETTINGS)
    sent: dict[str, Any] = {
        "fields": fields,
        "version": _shown(version) if isinstance(version, str) else "",
    }
    if len(named) > len(fields):
        sent["unlisted"] = len(named) - len(fields)
    return sent


def _version_and_settings(body: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """``(version, settings)`` of the request *body*, or :class:`_Refused`."""
    unknown = sorted(set(body) - _BODY_FIELDS)
    if unknown:
        name = unknown[0][:_KEY_CHARS]
        raise _bad(f"unknown field {name!r}", name)
    version = body.get("version")
    if not isinstance(version, str) or not version:
        raise _bad("version must be the version the last read answered", "version")
    settings = body.get("settings")
    if not isinstance(settings, dict) or not settings:
        raise _bad("settings must be an object that names at least one setting", "settings")
    return version, settings


def _overlay_owned(key: str) -> _Refused:
    return _Refused(
        409,
        "config_overlay_owned",
        f"{key} is set in config.local.json, which overrides this setting;"
        " change or remove it there",
        key,
    )


def _new_backend(value: str) -> str:
    """The harness the stored *value* makes the gateway run."""
    from kiro_crew.agent_sdk.backends import backend_from_stored, resolve_selected_backend

    return resolve_selected_backend(backend_from_stored(value))


def _refuse_backend_policy(value: Any) -> None:
    """Refuse a harness this build has and this machine's policy does not allow.

    ``""`` stores no choice, so it is judged as the harness the gateway then runs. When the
    policy denies every harness, no value can be taken, and each gets the same answer.
    """
    from kiro_crew.agent_sdk.backends import (
        backend_to_stored,
        host_unservable_reason,
        registered_backends,
    )

    allowed = _allowed_backends()
    if not allowed:
        message = "this machine's policy allows no harness"
    elif not isinstance(value, str):
        return
    else:
        harness = value or backend_to_stored(_new_backend(value))
        # One the policy allows and this host cannot start is left to the value check.
        denied = {
            backend_to_stored(b) for b in registered_backends() if host_unservable_reason(b) is None
        }.difference(allowed)
        if harness not in denied:
            return
        message = f"this machine's policy does not allow the harness {harness!r}"
    raise _Refused(403, "locked_by_policy", message, _BACKEND)


def _spec(key: str) -> dict[str, Any]:
    from kiro_crew.dashboard.handlers.core import _editable_config_spec
    from kiro_crew.dashboard.handlers.updates_streams import _LOG_LEVELS

    if key == _LOG_LEVEL:
        # The Logs page's own control keeps this key out of the PATCH's rules.
        return {"type": "enum", "values": list(_LOG_LEVELS)}
    return _editable_config_spec(key) or {}


async def _checked(request: web.Request, settings: dict[str, Any]) -> dict[str, Any]:
    """The values to store for *settings*, or :class:`_Refused`. Writes nothing.

    What depends on the two files is judged under the lock (:func:`_save`): whether
    ``config.local.json`` sets a setting, and the cap on ``agent.max_subagents``, which is
    returned as sent.
    """
    from kiro_crew.dashboard.handlers.core import _check_config_value, _ConfigValueRefusal
    from kiro_crew.edition_locks import LOCKED_BY_POLICY, config_path_locked

    for key in sorted(settings):
        if key not in SETTINGS:
            name = key[:_KEY_CHARS]
            raise _Refused(
                400, "setting_not_available", f"{name!r} is not a setting this API serves", name
            )
    for key in sorted(settings):
        if config_path_locked(key):
            raise _Refused(403, "locked_by_policy", LOCKED_BY_POLICY, key)
    if _BACKEND in settings:
        _refuse_backend_policy(settings[_BACKEND])
    out: dict[str, Any] = {}
    new_backend: str | None = None
    # The harness first: a model sent beside it is judged on the harness it will run on.
    for key in sorted(settings, key=lambda k: (k != _BACKEND, k)):
        value = settings[key]
        if key == _SUBAGENTS:
            out[key] = value
            continue
        if key == _LOG_LEVEL and isinstance(value, str):
            value = value.upper()  # as the Logs page's route reads it
        checked = await _check_config_value(
            request, key, _spec(key), value, new_backend=new_backend
        )
        if isinstance(checked, _ConfigValueRefusal):
            raise _Refused(checked.status, checked.code or "invalid_request", checked.message, key)
        if checked.jev_route:
            raise _Refused(
                400,
                "invalid_request",
                "Choose Auto (decision model) in Settings. This API does not set it.",
                key,
            )
        out[key] = checked.value
        if key == _BACKEND:
            new_backend = _new_backend(checked.value)
    return out


def _change_row(version: str, key: str, before: Any, after: Any) -> dict[str, Any]:
    return {
        "field": key,
        "before": _shown(before),
        "after": _shown(after),
        "version": _shown(version),
    }


def _record_request(
    request: web.Request, version: str, changes: Mapping[str, tuple[Any, Any]]
) -> None:
    """One ``requested`` row per key about to change, or :class:`_Refused`. BLOCKING.

    Fail closed: a log that started can stop taking rows later, and only a critical
    write reports that.
    """
    try:
        for key in sorted(changes):
            _audit(
                request,
                UPDATE_OPERATION,
                "requested",
                _change_row(version, key, *changes[key]),
                critical=True,
            )
    except (OSError, RuntimeError):
        # RuntimeError: the log cannot sign a row (a damaged key, SelHmacKeyTooShort).
        raise _Refused(
            503, "audit_unavailable", "the change could not be recorded; nothing was saved"
        ) from None


def _subagent_cap(doc: dict[str, Any], overlay: dict[str, Any]) -> int:
    """The cap on ``agent.max_subagents`` that the two documents set together."""
    from kiro_crew.config.resolution import _deep_merge
    from kiro_crew.dashboard.handlers.core import _persisted_subagent_cap

    agent = _deep_merge(doc, overlay).get("agent")
    return _persisted_subagent_cap(agent if isinstance(agent, dict) else {})


def _logger_change(level: str) -> _Changes:
    """The ``agent.log_level`` change that *level* makes to the running logger alone."""
    running = logging.getLevelName(logging.getLogger("kiro_crew").level)
    return {} if running == level else {_LOG_LEVEL: (running, level)}


@dataclass
class _Saved:
    """What a save did."""

    #: Each key that moved on disk.
    changes: _Changes
    #: The log level, when it did not move on disk and the logger runs at another.
    logger_change: _Changes
    #: The value of each listed setting the gateway loaded before the save.
    before: dict[str, Any]
    #: Set when the logger could not be given its level.
    not_applied: _Refused | None = None


def _save(request: web.Request, version: str, values: Mapping[str, Any]) -> _Saved:
    """Save *values* in one locked write. BLOCKING.

    The document the write starts from and one read of the overlay, both inside the lock,
    answer everything here that depends on the files, so nothing can move between a check
    and the save. The change is recorded there too, before it is made.
    """
    from kiro_crew.config.loader import config_path, update_config_locked
    from kiro_crew.config.superseded_defaults import ack_explicit_write_tree
    from kiro_crew.dashboard.handlers.core import (
        _acp_backend_sandbox_refusal,
        _config_leaf_section,
        _max_subagents_problem,
    )

    done = _Saved({}, {}, {})

    def mutate(doc: dict[str, Any]) -> dict[str, Any] | None:
        overlay = _document(_overlay_bytes())
        if _version(doc, overlay) != version:
            raise _stale()
        for key in values:
            if _overrides(overlay, key):
                raise _overlay_owned(key)
        if _SUBAGENTS in values:
            if problem := _max_subagents_problem(values[_SUBAGENTS], _subagent_cap(doc, overlay)):
                raise _Refused(400, "invalid_request", problem, _SUBAGENTS)
        done.before = _loaded_values(_own(doc), _own(overlay))
        for key, value in values.items():
            in_config, saved = _entry(doc, key)
            if not (in_config and _same_json(saved, value)):
                done.changes[key] = (saved, value)
        if _MODEL in done.changes and _overrides(overlay, _ROUTED):
            raise _overlay_owned(_ROUTED)
        # Asked again here: the sandbox's mode is not in the version.
        if _BACKEND in done.changes:
            if refusal := _acp_backend_sandbox_refusal(values[_BACKEND]):
                raise _Refused(409, "acp_backend_sandbox_refused", refusal, _BACKEND)
        if done.changes:
            if any(_unwritable_section(doc, key) for key in done.changes):
                raise ValueError("a section of config.json is not an object")
        if _LOG_LEVEL in values and _LOG_LEVEL not in done.changes:
            done.logger_change = _logger_change(values[_LOG_LEVEL])
        _record_request(request, version, {**done.changes, **done.logger_change})
        for key, (_before, value) in done.changes.items():
            parts = key.split(".")
            section = _config_leaf_section(doc, parts)
            section[parts[-1]] = value
            if key == _MODEL:
                section.pop(_ROUTED.rpartition(".")[2], None)
            ack_explicit_write_tree(key, value)
        return doc if done.changes else None

    update_config_locked(config_path(), mutate=mutate)
    return done


def _commit(
    request: web.Request, sent: Mapping[str, Any], version: str, values: Mapping[str, Any]
) -> _Saved | _Refused:
    """Save *values*, move the logger, and file the row of how it ended. BLOCKING.

    All of it is one thread's work and it never raises: a cancelled request cannot stop a
    thread, so a save always has its rows (``apps/routes_registry.py`` does the same).
    """
    try:
        done = _save(request, version, values)
    except _Refused as exc:
        refused = exc
    except Exception as exc:
        refused = _save_failure(exc)
    else:
        _record(request, sent, version, values, done)
        return done
    _audit_refusal(request, sent, refused)
    return refused


def _save_failure(exc: Exception) -> _Refused:
    """The answer to an exception the locked write raised."""
    from kiro_crew.config.loader import ConfigReadError, ConfigWriteRefused, PendingEditBlocksSave

    if isinstance(exc, ConfigReadError):
        return _Refused(500, "config_unreadable", _UNREADABLE)
    if isinstance(exc, RecursionError):
        # The locked writer of every config save cannot encode a document this deep.
        return _Refused(
            500,
            "config_write_failed",
            "config.json holds a value nested too deeply to save; nothing was saved",
        )
    if isinstance(exc, PendingEditBlocksSave):
        return _Refused(409, exc.code, str(exc))
    if isinstance(exc, ConfigWriteRefused):
        # Not one of these settings: the document already holds a value no save may keep.
        return _Refused(500, "config_write_failed", str(exc))
    if isinstance(exc, (OSError, ValueError)):
        # ValueError: a section of config.json that is not an object.
        return _Refused(
            500, "config_write_failed", "config.json could not be written; nothing was saved"
        )
    return _unexpected(exc)


def _unexpected(exc: Exception) -> _Refused:
    logger.error("the change of the gateway settings raised", exc_info=exc)
    return _Refused(500, "internal_error", "the gateway could not answer; read the settings again")


def _refusal_row(sent: Mapping[str, Any], exc: _Refused) -> tuple[str, dict[str, Any]]:
    """The outcome and the row of a change that is not made: what was asked, not its value."""
    return "error" if exc.status >= 500 else "denied", {"field": exc.param or "", **sent}


def _audit_refusal(request: web.Request, sent: Mapping[str, Any], exc: _Refused) -> None:
    outcome, row = _refusal_row(sent, exc)
    _audit(request, UPDATE_OPERATION, outcome, row, error=exc.code)


def _record(
    request: web.Request,
    sent: Mapping[str, Any],
    version: str,
    values: Mapping[str, Any],
    done: _Saved,
) -> None:
    """File the rows of the save *done*, and give the logger its level. BLOCKING."""
    for key in sorted(done.changes):
        _audit(request, UPDATE_OPERATION, "ok", _change_row(version, key, *done.changes[key]))
    if same := sorted(set(values) - set(done.changes) - set(done.logger_change)):
        _audit(request, UPDATE_OPERATION, "ok", {**sent, "fields": same, "changed": False})
    if _LOG_LEVEL not in values:
        return
    try:
        applied = _apply_log_level()
    except Exception:
        logger.exception("the log level could not be applied")
        done.not_applied = _Refused(
            500,
            "internal_error",
            "the settings were saved, but the log level could not be applied;"
            " read the settings again",
            _LOG_LEVEL,
        )
        if done.logger_change:
            _audit_refusal(request, {**sent, "fields": [_LOG_LEVEL]}, done.not_applied)
        return
    if done.logger_change:
        # The level the logger now runs at: another save may have come in between.
        before = done.logger_change[_LOG_LEVEL][0]
        row = _change_row(version, _LOG_LEVEL, before, applied)
        _audit(request, UPDATE_OPERATION, "ok", row)


def _apply_log_level() -> str:
    """Give the logger the configured level, as the Logs page's route does, and return it.

    BLOCKING. ``-v`` starts the logger at another level than the configured one, and the
    config watcher skips a save that leaves the configured one as it was. The level is
    read back, not taken from the request, so a later save is not undone.
    """
    from kiro_crew.dashboard.handlers.updates_streams import apply_log_level

    level = str(_loaded_values(*(_document(c) for c in _files()))[_LOG_LEVEL])
    apply_log_level(level, source="Crew API")
    return level


def _remember(done: _Saved) -> None:
    """The Global memory line the dashboard's save writes, per changed key."""
    from kiro_crew.dashboard.handlers import change_cards

    for key in sorted(done.changes):
        change_cards._record_memory(
            ("PATCH", "/api/config/kirocrew"),
            {},
            {"path": key, "value": done.changes[key][1]},
            done.before.get(key),
            _VIA,
        )


async def _refusal(request: web.Request, exc: _Refused) -> web.Response:
    if exc.code == "config_unreadable":
        return await _unreadable(request)
    return _error(request, exc.status, exc.code, exc.message, exc.param)


async def _refuse(request: web.Request, sent: Mapping[str, Any], exc: _Refused) -> web.Response:
    """Refuse a change that never reached the lock: its one row, then the answer."""
    outcome, row = _refusal_row(sent, exc)
    await _audit_soon(request, UPDATE_OPERATION, outcome, row, error=exc.code)
    return await _refusal(request, exc)


async def _update(request: web.Request) -> web.StreamResponse:
    if (denied := await _host_owner_refusal(request, UPDATE_OPERATION)) is not None:
        return denied
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion
    from kiro_crew.dashboard.origin import mark_audit_claimed

    mark_audit_claimed(request)
    try:
        body = await _body(request)
    except _Refused as exc:
        return await _refuse(request, _sent({}), exc)
    except Exception as exc:
        return await _refuse(request, _sent({}), _unexpected(exc))
    return await run_to_completion(_change(request, body))


async def _stale_first(body: Mapping[str, Any], exc: _Refused) -> _Refused:
    """*exc*, or 409 when it judged a value and the version sent is already stale.

    A value is judged on the harness in the files, which the caller may not have read.
    """
    if exc.code not in ("invalid_request", "acp_backend_sandbox_refused"):
        return exc
    try:
        version, _settings = _version_and_settings(body)
        current = await asyncio.to_thread(lambda: _version(*map(_document, _files())))
    except Exception:
        return exc
    return exc if current == version else _stale()


def _stale() -> _Refused:
    return _Refused(
        409,
        "settings_changed",
        "a setting changed since this version was read; read the settings again",
        "version",
    )


async def _change(request: web.Request, body: Mapping[str, Any]) -> web.Response:
    """Judge, save and apply the change *body* asks for, and answer it."""
    from kiro_crew.dashboard.chat_utils_awaits import run_config_write
    from kiro_crew.dashboard.handlers.core import _hot_apply_after_write, _record_backend_setup

    sent = _sent(body)
    try:
        version, settings = _version_and_settings(body)
        values = await _checked(request, settings)
    except _Refused as exc:
        return await _refuse(request, sent, await _stale_first(body, exc))
    except Exception as exc:
        return await _refuse(request, sent, _unexpected(exc))
    done = await run_config_write(_commit, request, sent, version, values)
    if isinstance(done, _Refused):
        return await _refusal(request, done)
    _remember(done)
    if done.changes:
        await _hot_apply_after_write()
    if _BACKEND in values and not await _record_backend_setup(
        request, _new_backend(values[_BACKEND])
    ):
        return _error(
            request,
            503,
            "setup_marker_write_failed",
            "the settings were saved, but the record that setup is complete was not;"
            " read the settings, then send agent.acp_backend again",
            _BACKEND,
        )
    if done.not_applied is not None:
        return await _refusal(request, done.not_applied)
    return await _answer(request, saved=True)


def _route(step: Handler, operation: str) -> Handler:
    return audit_gated(owner_route(step, operation), step)


#: ``GET /v1/crew/owner/settings``.
api_owner_settings_read = _route(_read, READ_OPERATION)
#: ``PATCH /v1/crew/owner/settings``.
api_owner_settings_update = _route(_update, UPDATE_OPERATION)

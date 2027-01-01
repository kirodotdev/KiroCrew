"""Save or remove the ``KIRO_API_KEY`` Kiro Crew's own engine signs in with.

Two routes back Settings > Kiro account's "Use a Kiro API key" form:

``POST /api/kas-login/api-key`` ``{key?, first?}``
    Saves *key* as ``KIRO_API_KEY`` in the data home's ``.env`` (0600), and turns on
    what makes the engine sign in with it: ``agent.acp_backend`` (KAS),
    ``agent.kas_api_key_sign_in``, and
    ``agent.kas_api_key_first`` set to *first* when supplied, otherwise unchanged.
    With no *key*, only the settings change, which needs a key already set.
    Running agents are recycled only when
    the effective sign-in changes, so the next turn starts on the new sign-in.

``POST /api/kas-login/api-key/remove``
    Takes ``KIRO_API_KEY`` out of ``.env`` and turns both key settings off, then
    recycles running agents when a saved key was deleted or their effective sign-in
    changed. A key set in the gateway's own environment stays set and goes unused.

The key goes one way: it is never returned, logged or audited. Both routes are the
machine owner's alone, as a sign-in is (``kas_login._require_machine_owner``).
The config is written first and the ``.env`` second, with the config put back
when the ``.env`` write fails, the order every channel saver uses
(``handlers.messaging._write_env_or_roll_back``). Both routes hold the shared
config lock and the cross-process key-save lock the terminal saves take too
(``key_save_txn``). A launch-provided key prevents either route from writing ``.env``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator
from typing import Any

from aiohttp import web

logger = logging.getLogger(__name__)

#: The settings the form writes, in the ``agent`` section.
_SIGN_IN = "kas_api_key_sign_in"
_FIRST = "kas_api_key_first"
_BACKEND = "acp_backend"

#: A key is one token of printable ASCII, so it is one ``.env`` line that every
#: reader parses the same way. The bounds keep out a paste of a whole file.
_KEY_MIN_LEN = 8
_KEY_MAX_LEN = 4096
#: Characters a ``.env`` line would read as something other than the value.
_KEY_FORBIDDEN = frozenset("#\"'`\\")

#: A setting the config file did not hold before a write.
_ABSENT: Any = object()

#: The refusals a save gives, shared with the terminal save (``kas_api_key_save``).
HOST_UNSUPPORTED_TEXT = "Kiro Crew cannot install its KAS engine on this host."
KEY_FROM_ENVIRONMENT_TEXT = "The key is set where Kiro Crew is started. Replace it there instead."


def key_problem(key: str) -> str:
    """Why *key* cannot be saved, or ``""``. The text never quotes the key."""
    if not key:
        return "The key is empty."
    if len(key) < _KEY_MIN_LEN or len(key) > _KEY_MAX_LEN:
        return "That does not look like a Kiro API key."
    if any(ch in _KEY_FORBIDDEN or not ("!" <= ch <= "~") for ch in key):
        return "The key can hold only letters, digits and punctuation, with no spaces."
    return ""


def _launch_owns_key() -> bool:
    """The launch owns a key even when Docker moved its value into ``.env``."""
    from kiro_crew.config.loader import CRED_KIRO_API_KEY
    from kiro_crew.config.loader_credentials import env_owns_key

    return CRED_KIRO_API_KEY in os.environ.get("_KIROCREW_LAUNCH_CRED_KEYS", "").split() or bool(
        os.environ.get(CRED_KIRO_API_KEY) and not env_owns_key(CRED_KIRO_API_KEY)
    )


def key_status() -> dict[str, Any]:
    """Key source and priority for the owner; never any part of the key.

    Blocking (config and ``.env`` reads). A launch key wins over a saved one,
    regardless of which engine route is selected. Never raises.
    """
    from kiro_crew.agent_sdk.engine_sign_in import MACHINE, WORKLOAD, engine_sign_in
    from kiro_crew.config.loader import CRED_KIRO_API_KEY, KiroCrewConfig, read_env_file_credential

    out: dict[str, Any] = {
        "api_key_source": "",
        "api_key_first": False,
        "api_key_can_take_priority": False,
    }
    try:
        if _launch_owns_key():
            out["api_key_source"] = "launch"
        elif read_env_file_credential(CRED_KIRO_API_KEY).strip():
            out["api_key_source"] = "env_file"
        out["api_key_first"] = bool(KiroCrewConfig.load().agent.kas_api_key_first)
        out["api_key_can_take_priority"] = engine_sign_in(warn=False).kind not in (
            MACHINE,
            WORKLOAD,
        )
    except Exception:  # noqa: BLE001 - an unread key is no key to show
        logger.debug("could not read the KIRO_API_KEY status", exc_info=True)
    return out


def _key_set() -> bool:
    """A key is set where a launch reads it (the environment, then ``.env``)."""
    from kiro_crew.agent_sdk.kas_bundle import kiro_cli_api_key_set

    try:
        return kiro_cli_api_key_set(os.environ)
    except Exception:  # noqa: BLE001 - an unreadable .env holds no key we can use
        return False


def _locked(names: tuple[str, ...] = (_SIGN_IN, _FIRST)) -> bool:
    """This build ignores a local value for one of the settings the form writes."""
    from kiro_crew.edition_locks import config_path_locked

    return any(config_path_locked(f"agent.{name}") for name in names)


def settings_refusal_reason(
    names: tuple[str, ...] = (_SIGN_IN, _FIRST),
) -> tuple[str, str] | None:
    """``(code, sentence)`` when the build or the local overlay holds a setting. Blocking."""
    from kiro_crew.config.loader import overlay_pins

    if _locked(names):
        return "locked", "This build does not let these settings change."
    if any(overlay_pins("agent", name) for name in names):
        return (
            "local_override",
            "config.local.json overrides the key sign-in settings. "
            "Change that override and try again.",
        )
    return None


def _settings_refusal(
    names: tuple[str, ...] = (_SIGN_IN, _FIRST),
) -> web.Response | None:
    """Refuse settings held by the build or local overlay before writing. Blocking."""
    reason = settings_refusal_reason(names)
    if reason is None:
        return None
    return web.json_response({"error": reason[1], "code": reason[0]}, status=409)


def sign_in_values(first: bool | None = None) -> dict[str, bool | str]:
    """The ``agent`` settings a save writes: the KAS harness and the key sign-in."""
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    values: dict[str, bool | str] = {_BACKEND: ACP_BACKEND_KAS, _SIGN_IN: True}
    if isinstance(first, bool):
        values[_FIRST] = first
    return values


def host_unsupported() -> bool:
    """Kiro Crew's engine is neither installed nor installable on this host. Blocking."""
    from kiro_crew.agent_sdk import kas_bundle
    from kiro_crew.agent_sdk.backend_install import _engine_installable_here

    return kas_bundle.installed_bundle() is None and not _engine_installable_here()


def _write_agent_settings(values: dict[str, bool | str]) -> dict[str, Any]:
    """Set *values* in the ``agent`` section; return what each key held before.

    A key the file did not hold maps to ``_ABSENT``, so the rollback takes it
    out again rather than saving a default. The ``false`` that "Stop using key"
    and "Remove key" write is the owner's answer, so the load's one-shot removal
    of an earlier release's ``false`` (``config.superseded_defaults``) never takes
    it: the write stamps this build, which that removal never reads as earlier,
    and :func:`ack_explicit_write` runs first, under the lock, for a build it
    would. Blocking.
    """
    from kiro_crew.config.loader import update_config_locked
    from kiro_crew.config.superseded_defaults import ack_explicit_write

    before: dict[str, Any] = {}

    def _mutate(doc: dict) -> dict:
        agent = doc.setdefault("agent", {})
        if not isinstance(agent, dict):
            raise ValueError("the agent section of config.json is not an object")
        for name, value in values.items():
            ack_explicit_write(f"agent.{name}", value)
        for name, value in values.items():
            before[name] = agent.get(name, _ABSENT)
            agent[name] = value
        return doc

    update_config_locked(mutate=_mutate)
    return before


def _restore_agent_settings(before: dict[str, Any], written: dict[str, bool | str]) -> None:
    """Undo :func:`_write_agent_settings`: each key that still holds what *written* put
    there goes back to *before*. A key another writer changed since is theirs. Blocking."""
    from kiro_crew.config.loader import update_config_locked
    from kiro_crew.user_json import strict_json_equal

    def _mutate(doc: dict) -> dict:
        agent = doc.get("agent")
        if not isinstance(agent, dict):
            return doc  # replaced wholesale since: nothing of ours is left
        for name, value in before.items():
            if name not in agent or not strict_json_equal(agent[name], written.get(name)):
                continue
            if value is _ABSENT:
                agent.pop(name, None)
            else:
                agent[name] = value
        return doc

    update_config_locked(mutate=_mutate)


@contextlib.asynccontextmanager
async def _engines_left_to_route() -> AsyncIterator[None]:
    """The block a key route writes the sign-in in, then the watcher's cycle for it.

    The route knows the sign-in before and after its write, so it retires the engines
    itself, and only when that moved; the ``kas_engines`` restarter leaves a change
    dispatched in here to it (``engines_retired_by_caller``). The cycle runs on the way
    out, after the locks entered inside this block are released: one sweep per save.
    """
    from kiro_crew.dashboard.handlers.core import _hot_apply_after_write
    from kiro_crew.part_restarters import engines_retired_by_caller

    with engines_retired_by_caller():
        try:
            yield
        finally:
            await _hot_apply_after_write()


async def _commit(values: dict[str, bool | str], env: dict[str, str | None]) -> web.Response | None:
    """Write config, then ``.env``; undo config on failure under the shared lock."""
    from kiro_crew.dashboard.handlers import key_save_txn
    from kiro_crew.dashboard.handlers.messaging import _write_env_or_roll_back

    try:
        await asyncio.to_thread(key_save_txn.begin, "agent", values, env)
        before = await asyncio.to_thread(_write_agent_settings, values)
    except Exception as exc:  # noqa: BLE001 - any failed write is the same answer
        logger.warning("could not save the sign-in settings (%s)", type(exc).__name__)
        return web.json_response(
            {"error": "Could not save the settings.", "code": "config_write_failed"}, status=500
        )

    async def _rollback() -> None:
        await asyncio.to_thread(_restore_agent_settings, before, values)
        await asyncio.to_thread(key_save_txn.end)

    if env:
        try:
            await _write_env_or_roll_back(env, rollback=_rollback)
        except web.HTTPException as exc:
            # The shared writer's refusal already names the fix; config is restored.
            return web.Response(status=exc.status, text=exc.text, content_type=exc.content_type)
        except Exception as exc:  # noqa: BLE001 - the config is already put back
            logger.warning("could not write the .env file (%s)", type(exc).__name__)
            return web.json_response(
                {"error": "Could not save the key.", "code": "env_write_failed"}, status=500
            )
        await asyncio.to_thread(key_save_txn.end)
    return None


async def _retire_after_sign_in_change(request: web.Request, *, defer_sessions: bool) -> None:
    """Move running chats to the sign-in now in effect, with no credential gone.

    A priority switch leaves both credentials valid and the fingerprint unchanged, so
    *defer_sessions* marks holders for their next turn. A failed save or removal needs this
    too when another writer's change, which the undo keeps, moved the sign-in."""
    from kiro_crew.dashboard.handlers import kas_login

    service = getattr(request.app.get("state"), "kiro_prerequisite_service", None)
    fingerprint = await service.current_identity_fingerprint(allow_cached=False) if service else ""
    await kas_login._retire_runtimes_after_sign_out(
        request, fingerprint=fingerprint, spare_children=True, defer_sessions=defer_sessions
    )


async def api_kas_api_key_save(request: web.Request) -> web.Response:
    """POST /api/kas-login/api-key {key?, first?} -- sign the engine in with a key."""
    from kiro_crew.agent_sdk.engine_sign_in import engine_sign_in
    from kiro_crew.config.loader import CRED_KIRO_API_KEY
    from kiro_crew.dashboard.handlers import agents, kas_login, key_save_txn

    operation = "kas_api_key_save"
    denied = await kas_login._require_machine_owner(request, operation)
    if denied is not None:
        return denied
    body = await kas_login._read_json(request)
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    first = body.get("first")
    if "first" in body and not isinstance(first, bool):
        return web.json_response(
            {"error": "first must be a boolean", "code": "invalid_first"}, status=400
        )
    raw = body.get("key")
    if raw is not None and not isinstance(raw, str):
        return web.json_response(
            {"error": "key must be a string", "code": "invalid_key"}, status=400
        )
    key = (raw or "").strip()
    values = sign_in_values(first if isinstance(first, bool) else None)
    async with _engines_left_to_route(), agents._get_config_lock(), key_save_txn.held_async():
        # Only the settings this save writes: a pinned one it leaves alone refuses nothing.
        refusal = await asyncio.to_thread(_settings_refusal, tuple(values))
        if refusal is not None:
            return refusal
        env: dict[str, str | None] = {}
        if raw is not None:
            problem = key_problem(key)
            if problem:
                return web.json_response({"error": problem, "code": "invalid_key"}, status=400)
            if _launch_owns_key():
                return web.json_response(
                    {"error": KEY_FROM_ENVIRONMENT_TEXT, "code": "key_from_environment"},
                    status=409,
                )
            env[CRED_KIRO_API_KEY] = key
        elif not await asyncio.to_thread(_key_set):
            return web.json_response(
                {"error": "No KIRO_API_KEY is set on this machine.", "code": "no_key"}, status=400
            )
        if await asyncio.to_thread(host_unsupported):
            return web.json_response(
                {"error": HOST_UNSUPPORTED_TEXT, "code": "host_unsupported"}, status=409
            )
        before = await asyncio.to_thread(engine_sign_in, warn=False)
        failed = await _commit(values, env)
        after = await asyncio.to_thread(engine_sign_in, warn=False)
    await kas_login._audit(request, operation, "success" if failed is None else "failed")
    if (before.kind, before.identity) != (after.kind, after.identity):
        await _retire_after_sign_in_change(request, defer_sessions=before.kind != after.kind)
    return web.json_response({"ok": True}) if failed is None else failed


async def api_kas_api_key_remove(request: web.Request) -> web.Response:
    """POST /api/kas-login/api-key/remove -- stop signing the engine in with a key."""
    from kiro_crew.agent_sdk.engine_sign_in import engine_sign_in
    from kiro_crew.config.loader import CRED_KIRO_API_KEY, read_env_file_credential
    from kiro_crew.dashboard.handlers import agents, kas_login, key_save_txn

    operation = "kas_api_key_remove"
    denied = await kas_login._require_machine_owner(request, operation)
    if denied is not None:
        return denied
    async with _engines_left_to_route(), agents._get_config_lock(), key_save_txn.held_async():
        refusal = await asyncio.to_thread(_settings_refusal)
        if refusal is not None:
            return refusal
        env: dict[str, str | None] = {}
        if not _launch_owns_key():
            definitive: list[bool] = []
            saved = await asyncio.to_thread(
                read_env_file_credential, CRED_KIRO_API_KEY, definitive=definitive
            )
            if definitive != [True]:
                return web.json_response(
                    {"error": "Could not read the .env file.", "code": "env_unreadable"}, status=500
                )
            if saved:
                env[CRED_KIRO_API_KEY] = None
        before = await asyncio.to_thread(engine_sign_in, warn=False)
        failed = await _commit({_SIGN_IN: False, _FIRST: False}, env)
        after = await asyncio.to_thread(engine_sign_in, warn=False)
    moved = (before.kind, before.identity) != (after.kind, after.identity)
    if failed is not None:
        await kas_login._audit(request, operation, "failed")
        if moved:
            await _retire_after_sign_in_change(request, defer_sessions=before.kind != after.kind)
        return failed
    await kas_login._audit(request, operation, "success")
    if env or moved:
        await kas_login._retire_runtimes_after_sign_out(request)
    return web.json_response({"ok": True})

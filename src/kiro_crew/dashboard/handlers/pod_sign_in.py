"""Save how the pods ``kirocrew pod up`` starts sign in, and the Kiro API key they use.

``GET /api/pods/sign-in``
    :func:`state`: ``mode`` (the saved ``pods.sign_in``), ``has_key`` (whether
    ``POD_KIRO_API_KEY`` is in the data home's ``.env``), and the facts a page needs to
    say whether each mode would really sign a pod in: ``host_login_allowed``,
    ``host_signed_in``, ``lend_preview``, ``lend_grant``, ``host_login_locked``,
    ``lend_usable`` and ``usable`` (one bool per mode). No part of a credential is
    ever returned.

``POST /api/pods/sign-in``
    ``{"mode": "host" | "api_key" | "host_login", "key"?: str,
    "host_login_allowed"?: false}``. Saves *mode* as ``pods.sign_in`` and, with *key*,
    saves the key for pods as ``POD_KIRO_API_KEY`` in ``.env`` (0600), replacing one
    already saved. Answers the same shape as the GET, plus ``"ok": true``.
    ``api_key`` with no *key* needs a key already saved (``409 no_key``).
    ``host_login`` needs a stored Kiro Crew sign-in on this computer
    (``409 host_not_signed_in``) and a build that may lend it (``409 locked`` in an
    LTS build). From the owner it also records ``pods.host_login_allowed`` (the owner's
    consent, which lets the lend answer without the Feature Preview);
    ``host_login_allowed: false`` from the owner, with ``host`` or ``api_key`` as
    *mode*, withdraws it.

``POST /api/pods/sign-in/remove``
    Takes ``POD_KIRO_API_KEY`` out of ``.env``; a saved ``api_key`` goes back to
    ``host``.

A key a container launch set (``_KIROCREW_LAUNCH_CRED_KEYS``, which the image's
entrypoint writes back at every start) is neither replaced nor removed here:
``409 launch_key``. A ``config.local.json`` override refuses only a request that would
write the key it holds (``409 local_override``).

Who may call:

* The machine owner's own dashboard request (``kas_login._require_machine_owner``)
  may do everything. A Shared Crew teammate is refused ``403 owner_only``.
* An app token reaches these routes only through an approved ``permissions.api``
  entry at or under ``/api/pods/sign-in`` of an enabled app whose owner enable is
  recorded (``apps.core_route_grants.app_holds_route``), the grant
  ``/api/pods/host-sign-in/*`` uses. It may read and change ``mode`` only: a body
  with ``key`` and the remove are ``403 key_needs_owner``. It may choose
  ``host_login`` only once the owner has allowed it, and may not send
  ``host_login_allowed`` (``403 host_login_needs_owner``). That is the path an agent
  tool takes, so the key never passes through a chat and an agent never lends the
  owner's sign-in to pods for the first time.

The key goes one way, as ``KIRO_API_KEY``'s does (``kas_api_key``): it is never
returned, logged or audited. Unlike ``KIRO_API_KEY`` it is never in this gateway's own
environment either (``loader_credentials.UNEXPORTED_CREDENTIAL_KEYS``): a save writes
``.env`` only, and a remove also drops a copy an older build exported. Config is written first and ``.env`` second, and the
config is put back when the ``.env`` write fails, under the shared config lock.
Every write is recorded in the Security Event Log without the key.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import os
from collections.abc import Iterable
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.chat_utils_awaits import run_to_completion
from kiro_crew.dashboard.handlers.owner_action_answer import action_response

logger = logging.getLogger(__name__)

#: The routes' namespace for the app grant check.
NAMESPACE = "/api/pods/sign-in"
#: The config path the mode is saved at.
_MODE_PATH = ("pods", "sign_in")
#: The config path the owner's consent to lend this computer's sign-in is saved at.
_ALLOWED_PATH = ("pods", "host_login_allowed")
#: A setting the config file did not hold before a write.
_ABSENT: Any = object()

#: The ``via= session= app= tool=`` words of the owner action being run, appended to every
#: row it writes (``owner_actions.kinds_pods`` sets them around its call).
_ACTOR_WORDS: contextvars.ContextVar[str] = contextvars.ContextVar(
    "pod_sign_in_actor_words", default=""
)


def _app_holds(app: str, path: str) -> bool:
    """Whether app *app* holds the owner-approved grant for *path*. Blocking."""
    from kiro_crew.apps.core_route_grants import app_holds_route

    return app_holds_route(app, path, NAMESPACE)


def _audit(caller: str, operation: str, outcome: str, detail: str = "") -> None:
    """Record one decision in the Security Event Log; never the key. Blocking."""
    from kiro_crew.sel import sel

    try:
        sel().log_api_access(
            caller=caller,
            operation=f"pods.sign_in.{operation}",
            outcome=outcome,
            source="dashboard",
            resources=" ".join(part for part in (detail, _ACTOR_WORDS.get()) if part),
        )
    except Exception:  # noqa: BLE001 -- the decision stands either way
        logger.warning("pod sign-in: could not record a security event", exc_info=True)


def _refuse(caller: str, operation: str, status: int, code: str, message: str) -> web.Response:
    _audit(caller, operation, "denied", code)
    return web.json_response({"error": message, "code": code}, status=status)


async def _caller(request: web.Request, operation: str) -> tuple[Any, web.Response | None]:
    """``(answerer, None)``, or the refusal to answer with.

    The answerer (``owner_actions.model.Answerer``) is the machine owner by their own
    dashboard user, or ``app:<name>`` for a granted app's page, which is not the owner.
    """
    from kiro_crew.dashboard.handlers import kas_login
    from kiro_crew.owner_actions.model import Answerer

    app = request.get("app")
    if isinstance(app, str) and app:
        caller = Answerer(caller=f"app:{app}")
        if await asyncio.to_thread(_app_holds, app, request.path):
            return caller, None
        return caller, await asyncio.to_thread(
            _refuse,
            caller.caller,
            operation,
            403,
            "app_not_granted",
            "This app has no approved grant for the pod sign-in.",
        )
    denied = await kas_login._require_machine_owner(request, f"pods_sign_in_{operation}")
    return Answerer.of_request(request), denied


def _launch_owns_pod_key() -> bool:
    """A container launch set the key: its entrypoint writes it back at every start."""
    from kiro_crew.config.loader_credentials import CRED_POD_KIRO_API_KEY

    return CRED_POD_KIRO_API_KEY in os.environ.get("_KIROCREW_LAUNCH_CRED_KEYS", "").split()


def _launch_key_refusal() -> web.Response:
    return web.json_response(
        {
            "error": "The container's launch sets the Kiro API key for pods, and it is "
            "written back at every start. Change it in the container's configuration.",
            "code": "launch_key",
        },
        status=409,
    )


def _saved_key(definitive: list[bool] | None = None) -> str:
    """The ``POD_KIRO_API_KEY`` line of ``.env``, or ``""``. Blocking."""
    from kiro_crew.config.loader_credentials import (
        CRED_POD_KIRO_API_KEY,
        read_env_file_credential,
    )

    return read_env_file_credential(CRED_POD_KIRO_API_KEY, definitive=definitive).strip()


def _resolved(value: str) -> str:
    """*value* as a pod boot reads it (``pod.sign_in.usable_key``). Blocking."""
    from kiro_crew.pod import sign_in as pod_sign_in

    return pod_sign_in.usable_key(value)


def _live_port() -> int:
    """The dashboard port a pod's boot looks for this computer's socket on."""
    from kiro_crew.pod.config import PodConfig

    try:
        return PodConfig.load().live_port
    except Exception:  # noqa: BLE001 -- an unread pod config names no socket
        return 0


def state() -> dict[str, Any]:
    """The saved choice and whether each mode would sign a pod in. Blocking; never raises.

    For the owner or a granted app; no credential. ``host_signed_in``: this computer
    holds a Kiro Crew sign-in the lend may hand a pod. ``lend_usable``: a pod could
    borrow it now. ``usable``: per mode, whether this computer hands a pod booted in it a
    sign-in (``pod.sign_in.offers``).
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.sections_pods import POD_SIGN_IN_HOST
    from kiro_crew.pod import sign_in as pod_sign_in

    out: dict[str, Any] = {"mode": POD_SIGN_IN_HOST, "has_key": False}
    cfg = None
    try:
        cfg = KiroCrewConfig.load()
        out["mode"] = cfg.pods.sign_in
    except Exception:  # noqa: BLE001 -- an unread config is the default
        logger.debug("pod sign-in: could not read the config", exc_info=True)
    usable_key = False
    try:
        definitive: list[bool] = []
        saved = _saved_key(definitive)
        # ``None``: .env could not be read, so whether a key is saved is not known.
        out["has_key"] = bool(saved) if definitive == [True] else None
        usable_key = bool(saved) and bool(_resolved(saved))
    except Exception:  # noqa: BLE001 -- an unreadable .env holds no key we can use
        out["has_key"] = None
        logger.debug("pod sign-in: could not read .env", exc_info=True)
    # What a mode would do is the boot's own decision (pod/sign_in.py ``offers``).
    out["host_login_allowed"] = cfg is not None and cfg.pods.host_login_allowed is True
    out.update(pod_sign_in.lend_facts(cfg, _live_port(), "x" if usable_key else ""))
    return out


def _mode_refusal(names: Iterable[str] = ("sign_in",)) -> web.Response | None:
    """Refuse when this build, or ``config.local.json``, holds a ``pods`` key in *names*.

    *names* are the keys the request writes, so an override of another one (say
    ``pods.host_login_allowed``) does not stop a key rotation. Blocking.
    """
    from kiro_crew.config.loader import overlay_pins
    from kiro_crew.edition_locks import config_path_locked

    if config_path_locked(".".join(_MODE_PATH)):
        return web.json_response(
            {"error": "This build does not let this setting change.", "code": "locked"},
            status=409,
        )
    pinned = {"sign_in": _MODE_PATH, "host_login_allowed": _ALLOWED_PATH}
    if any(overlay_pins(*pinned[name]) for name in names if name in pinned):
        return web.json_response(
            {
                "error": "config.local.json sets pods.sign_in or pods.host_login_allowed. "
                "Change that override and try again.",
                "code": "local_override",
            },
            status=409,
        )
    return None


def _write_pods(values: dict[str, Any]) -> dict[str, Any]:
    """Set *values* in the ``pods`` section; return what each key held before. Blocking.

    A key the file did not hold maps to ``_ABSENT``, so the rollback takes it out again.
    """
    from kiro_crew.config.loader import update_config_locked

    before: dict[str, Any] = {}

    def _mutate(doc: dict) -> dict:
        section = doc.setdefault("pods", {})
        if not isinstance(section, dict):
            raise ValueError("the pods section of config.json is not an object")
        for name, value in values.items():
            before[name] = section.get(name, _ABSENT)
            section[name] = value
        return doc

    if values:
        update_config_locked(mutate=_mutate)
    return before


def _restore_pods(before: dict[str, Any], written: dict[str, Any]) -> None:
    """Undo :func:`_write_pods`: each key that still holds what *written* put there
    goes back to *before*. A key another writer changed since is theirs. Blocking."""
    from kiro_crew.config.loader import update_config_locked
    from kiro_crew.user_json import strict_json_equal

    def _mutate(doc: dict) -> dict:
        section = doc.setdefault("pods", {})
        if not isinstance(section, dict):
            return doc  # replaced wholesale since: nothing of ours is left
        for name, value in before.items():
            # Strict: a newer 0 is not the False this request wrote.
            if name not in section or not strict_json_equal(section[name], written.get(name)):
                continue
            if value is _ABSENT:
                section.pop(name, None)
            else:
                section[name] = value
        if not section:
            doc.pop("pods", None)
        return doc

    if before:
        update_config_locked(mutate=_mutate)


def _saved_pods() -> tuple[str, bool]:
    """``(pods.sign_in, pods.host_login_allowed)`` as the loader reads them. Blocking."""
    from kiro_crew.config.loader import KiroCrewConfig

    pods = KiroCrewConfig.load().pods
    return pods.sign_in, pods.host_login_allowed is True


async def _commit(values: dict[str, Any], env: dict[str, str | None]) -> web.Response | None:
    """Write the ``pods`` values, then ``.env``; put them back when ``.env`` fails."""
    from kiro_crew.config.loader_document import PendingEditBlocksSave
    from kiro_crew.dashboard.handlers import key_save_txn
    from kiro_crew.dashboard.handlers.messaging import _write_env_or_roll_back

    try:
        await asyncio.to_thread(key_save_txn.begin, "pods", values, env)
        before = await asyncio.to_thread(_write_pods, values)
    except PendingEditBlocksSave as exc:
        # The owner applies or discards that edit first; the dashboard's own answer.
        return web.json_response({"error": str(exc), "code": exc.code}, status=409)
    except Exception as exc:  # noqa: BLE001 - any other failed write is the same answer
        logger.warning("pod sign-in: could not save the mode (%s)", type(exc).__name__)
        return web.json_response(
            {"error": "Could not save the setting.", "code": "config_write_failed"}, status=500
        )
    if not env:
        return None

    async def _rollback() -> None:
        await asyncio.to_thread(_restore_pods, before, values)
        await asyncio.to_thread(key_save_txn.end)

    try:
        await _write_env_or_roll_back(env, rollback=_rollback)
    except web.HTTPException as exc:
        # The shared writer's refusal already names the fix; the mode is restored.
        return web.Response(status=exc.status, text=exc.text, content_type=exc.content_type)
    except Exception as exc:  # noqa: BLE001 - the mode is already put back
        logger.warning("pod sign-in: could not write the .env file (%s)", type(exc).__name__)
        return web.json_response(
            {"error": "Could not save the key.", "code": "env_write_failed"}, status=500
        )
    await asyncio.to_thread(key_save_txn.end)
    return None


async def _commit_and_audit(
    values: dict[str, Any],
    env: dict[str, str | None],
    caller: str,
    op: str,
    detail: str,
    failed_detail: str,
) -> web.Response | None:
    """:func:`_commit`, then the audit row for its outcome, as one unit to shield."""
    failed = await _commit(values, env)
    if failed is not None:
        await asyncio.to_thread(_audit, caller, op, "failed", failed_detail)
    else:
        await asyncio.to_thread(_audit, caller, op, "success", detail)
    return failed


async def api_pod_sign_in_get(request: web.Request) -> web.Response:
    """GET /api/pods/sign-in -- the saved mode and whether a key is saved."""
    _caller_name, denied = await _caller(request, "read")
    if denied is not None:
        return denied
    return web.json_response(await asyncio.to_thread(state))


async def api_pod_sign_in_save(request: web.Request) -> web.Response:
    """POST /api/pods/sign-in {mode, key?, host_login_allowed?} -- save the choice."""
    from kiro_crew.dashboard.handlers import kas_login

    caller, denied = await _caller(request, "save")
    if denied is not None:
        return denied
    body = await kas_login._read_json(request)
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    kind = "pod_sign_in.set_key" if "key" in body else "pod_sign_in.set_mode"
    return await _performed(request, kind, body, caller)


async def _performed(request: web.Request, kind: str, body: dict, caller: Any) -> web.Response:
    """Run owner action *kind* for this page's *caller* (the owner, or a granted app)."""
    from kiro_crew.owner_actions.executor import perform
    from kiro_crew.owner_actions.model import VIA_PAGE, Actor

    actor = Actor(via=VIA_PAGE, caller=caller.caller, host_owner=caller.host_owner)
    status, answer = await perform(request.app["state"], kind, body, actor)
    return action_response(status, answer)


async def save_choice(body: Any, caller: str, *, owner: bool) -> web.Response:
    """Save ``{mode, key?, host_login_allowed?}`` for *caller*: the route's whole decision.

    *caller* names who asked on every row; *owner* is whether that is the machine owner,
    the only one who sets the key or the consent to lend this computer's sign-in.
    """
    from kiro_crew.config.loader_credentials import CRED_POD_KIRO_API_KEY
    from kiro_crew.config.sections_pods import (
        POD_SIGN_IN_API_KEY,
        POD_SIGN_IN_HOST_LOGIN,
        POD_SIGN_IN_MODES,
    )
    from kiro_crew.dashboard.handlers import agents, key_save_txn
    from kiro_crew.dashboard.handlers.kas_api_key import key_problem
    from kiro_crew.edition import is_lts

    if not isinstance(body, dict):
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    mode = body.get("mode")
    if not isinstance(mode, str) or mode not in POD_SIGN_IN_MODES:
        return web.json_response(
            {
                "error": "mode must be 'host', 'api_key' or 'host_login'",
                "code": "invalid_mode",
            },
            status=400,
        )
    raw = body.get("key")
    if "key" in body and not isinstance(raw, str):
        return web.json_response(
            {"error": "key must be a string", "code": "invalid_key"}, status=400
        )
    if "key" in body and not owner:
        return await asyncio.to_thread(
            _refuse,
            caller,
            "save",
            403,
            "key_needs_owner",
            "Only the machine owner's own dashboard can set the key. A tool may change the mode.",
        )
    withdraw = body.get("host_login_allowed", None)
    if "host_login_allowed" in body and withdraw is not False:
        return web.json_response(
            {
                "error": "host_login_allowed can only be false; choose host_login to allow it",
                "code": "invalid_host_login_allowed",
            },
            status=400,
        )
    if withdraw is False and not owner:
        return await asyncio.to_thread(
            _refuse,
            caller,
            "save",
            403,
            "host_login_needs_owner",
            "Only the machine owner's own dashboard can change whether pods borrow "
            "this computer's sign-in.",
        )
    env: dict[str, str | None] = {}
    values: dict[str, Any] = {"sign_in": mode}
    # The key-save lock too: a terminal save on this host takes it (``key_save_txn``).
    async with agents._get_config_lock(), key_save_txn.held_async():
        _saved_mode, allowed = await asyncio.to_thread(_saved_pods)
        if withdraw is False:
            values["host_login_allowed"] = False
        if withdraw is False and mode == POD_SIGN_IN_HOST_LOGIN != _saved_mode:
            return web.json_response(
                {
                    "error": "host_login cannot be chosen while withdrawing it",
                    "code": "invalid_mode",
                },
                status=400,
            )
        # host_login's checks guard a switch to it or a new consent. A request that
        # keeps the mode (a key rotation, a withdrawal) chooses nothing they guard and
        # leaves the consent as it is; choosing host_login with no key grants it again.
        if (
            mode == POD_SIGN_IN_HOST_LOGIN
            and withdraw is not False
            and (mode != _saved_mode or (not allowed and "key" not in body))
        ):
            if is_lts():
                return await asyncio.to_thread(
                    _refuse,
                    caller,
                    "save",
                    409,
                    "locked",
                    "This build does not lend this computer's sign-in to pods.",
                )
            if not owner and not allowed:
                return await asyncio.to_thread(
                    _refuse,
                    caller,
                    "save",
                    403,
                    "host_login_needs_owner",
                    "The machine owner chooses this computer's sign-in for pods first, "
                    "from their own dashboard. A tool may switch to it after that.",
                )
            if not (await asyncio.to_thread(state))["host_signed_in"]:
                return await asyncio.to_thread(
                    _refuse,
                    caller,
                    "save",
                    409,
                    "host_not_signed_in",
                    "This computer has no Kiro Crew sign-in it can lend. Run "
                    "`kirocrew kas login` on this computer first; `kirocrew doctor` "
                    "says whether a stored sign-in can renew.",
                )
            if owner:
                values["host_login_allowed"] = True
        # Only what this request changes is written, and checked against an override:
        # a value already in effect (pinned there or not) is neither.
        in_effect = {"sign_in": _saved_mode, "host_login_allowed": allowed}
        for name in [n for n in values if values[n] == in_effect.get(n, _ABSENT)]:
            del values[name]
        refusal = await asyncio.to_thread(_mode_refusal, tuple(values))
        if refusal is not None:
            return refusal
        if isinstance(raw, str):
            key = raw.strip()
            problem = key_problem(key)
            if problem:
                return web.json_response({"error": problem, "code": "invalid_key"}, status=400)
            if _launch_owns_pod_key():
                return _launch_key_refusal()
            resolved = await asyncio.to_thread(_resolved, key)
            if not resolved:
                return await asyncio.to_thread(
                    _refuse,
                    caller,
                    "save",
                    409,
                    "no_key",
                    "That key did not resolve to a usable Kiro API key, so no pod could sign in "
                    "with it. Check the secret name and its value.",
                )
            env[CRED_POD_KIRO_API_KEY] = key
        elif mode == POD_SIGN_IN_API_KEY and "sign_in" in values:
            # Only a request that switches to api_key needs a key: one that keeps it
            # (say, withdrawing the consent) changes nothing a key serves.
            definitive: list[bool] = []
            saved = await asyncio.to_thread(_saved_key, definitive)
            if definitive != [True]:
                return web.json_response(
                    {"error": "Could not read the .env file.", "code": "env_unreadable"}, status=500
                )
            # The value just read, resolved: a second read could answer otherwise.
            if not saved or not await asyncio.to_thread(_resolved, saved):
                return await asyncio.to_thread(
                    _refuse,
                    caller,
                    "save",
                    409,
                    "no_key",
                    (
                        "No Kiro API key is saved for pods. The machine owner saves one first."
                        if not saved
                        else "The Kiro API key saved for pods resolves to no usable key "
                        "(a secret:// reference whose secret is gone, or a value that is "
                        "not a key). Restore that secret or save the key again."
                    ),
                )
        detail = f"mode={mode}" + (" key=replaced" if env else "")
        if "host_login_allowed" in values:
            detail += f" host_login_allowed={str(values['host_login_allowed']).lower()}"
        # A cancelled request still finishes both writes (or rolls the first back) and
        # writes its audit row, and keeps the config lock until they are done.
        failed = await run_to_completion(
            _commit_and_audit(values, env, caller, "save", detail, f"mode={mode}")
        )
    if failed is not None:
        return failed
    return web.json_response({"ok": True, **await asyncio.to_thread(state)})


async def api_pod_sign_in_remove(request: web.Request) -> web.Response:
    """POST /api/pods/sign-in/remove -- delete the key for pods; ``api_key`` goes to host."""
    caller, denied = await _caller(request, "remove")
    if denied is not None:
        return denied
    return await _performed(request, "pod_sign_in.remove_key", {}, caller)


async def remove_key(caller: str, *, owner: bool) -> web.Response:
    """Delete the key for pods for *caller*, the machine owner (*owner*) alone: the route's
    decision."""
    from kiro_crew.config.loader_credentials import CRED_POD_KIRO_API_KEY
    from kiro_crew.config.sections_pods import POD_SIGN_IN_API_KEY, POD_SIGN_IN_HOST
    from kiro_crew.dashboard.handlers import agents, key_save_txn

    if not owner:
        return await asyncio.to_thread(
            _refuse,
            caller,
            "remove",
            403,
            "key_needs_owner",
            "Only the machine owner's own dashboard can remove the key.",
        )
    async with agents._get_config_lock(), key_save_txn.held_async():
        definitive: list[bool] = []
        saved = await asyncio.to_thread(_saved_key, definitive)
        if definitive != [True]:
            return web.json_response(
                {"error": "Could not read the .env file.", "code": "env_unreadable"}, status=500
            )
        if _launch_owns_pod_key():
            return _launch_key_refusal()
        # Always a delete: an earlier line for the key may sit under an empty last one.
        env: dict[str, str | None] = {CRED_POD_KIRO_API_KEY: None}
        saved_mode, _allowed = await asyncio.to_thread(_saved_pods)
        # Only the mode the key served goes back; host_login stays as the owner chose.
        values = {"sign_in": POD_SIGN_IN_HOST} if saved_mode == POD_SIGN_IN_API_KEY else {}
        refusal = await asyncio.to_thread(_mode_refusal, tuple(values)) if values else None
        if refusal is not None:
            return refusal
        failed = await run_to_completion(
            _commit_and_audit(values, env, caller, "remove", "key=removed" if saved else "", "")
        )
    if failed is not None:
        return failed
    # A gateway an older build started with the key in .env exported it; take
    # that copy out too, so no helper started from now on inherits it.
    from kiro_crew.config.loader_credentials import drop_unexported_credentials

    drop_unexported_credentials()
    return web.json_response({"ok": True, **await asyncio.to_thread(state)})

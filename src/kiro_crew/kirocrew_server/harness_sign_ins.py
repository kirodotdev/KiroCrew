"""Each member's harness sign-ins, for the agents their chats run on this server's runners.

A person sets them up from their own desktop client when they connect
it to the server (and later in its Settings): for each agent harness they will
run here, the environment that signs it in (``KIRO_API_KEY`` for Kiro,
``ANTHROPIC_API_KEY`` or ``CLAUDE_CODE_OAUTH_TOKEN`` for Claude Code,
``DEEPSEEK_API_KEY`` for DeepSeek, a provider key for another). The server keeps it sealed
(:class:`~kiro_crew.kirocrew_server.secret_box.SecretBox`, context
``harness-sign-in:<member id>:<harness>``) and adds it to the session-channel
frames that start that member's harness work
(:mod:`kiro_crew.kirocrew_server.pools.session_channel`), so whatever the person
runs on a runner signs in as them, and nothing else ever reads it. Where the harness can
work so, a frame carries only what names the sign-in, and the server puts the credential
on the harness's model requests itself (:mod:`kiro_crew.kirocrew_server.pools.model_relay`).

Routes, for the member themselves (a browser session or their API token, since
the desktop client sets it up):

* ``GET /api/v1/me/harness-sign-ins``: each stored harness with its variable names
  and a hint of each value; never a value. Plus ``suggested``: the variables each
  known harness signs in with.
* ``PUT /api/v1/me/harness-sign-ins/{harness}`` ``{"env": {NAME: value}}``: replace
  that harness's sign-in.
* ``DELETE /api/v1/me/harness-sign-ins/{harness}``.

Each write is an audit row naming the harness and the variable names, never a
value. A variable name is an environment name a harness signs in with, never one
that changes how a process starts (:data:`REFUSED_NAMES`, :data:`REFUSED_PREFIXES`).
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from aiohttp import web

from kiro_crew.kirocrew_server.api_common import (
    ApiError,
    Route,
    call,
    ctx_of,
    json_ok,
    member_of,
    no_content,
    read_body,
)
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.secret_box import SecretBox, SecretBoxError

#: A harness id as a client names it (``kas``, ``claude``, ``codex``, ...).
HARNESS_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
NAME_RE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
MAX_VARIABLES = 8
MAX_VALUE_CHARS = 4096
#: Names that would change how the harness process starts or what it loads.
REFUSED_NAMES = frozenset(
    {"PATH", "HOME", "SHELL", "USER", "LOGNAME", "PWD", "TMPDIR", "IFS", "ENV", "BASH_ENV"}
)
REFUSED_PREFIXES = ("LD_", "DYLD_", "PYTHON", "NODE_", "KIROCREW_", "GIT_", "SSH_")
_BOX_KEY = "kirocrew_server.harness_sign_ins.box"


def context_for(member_id: str, harness: str) -> str:
    return f"harness-sign-in:{member_id}:{harness}"


def box_of(ctx: ServerContext) -> SecretBox:
    """The server's secret box: the settings service's, or one opened for this context."""
    from kiro_crew.kirocrew_server.settings import EXTRA_KEY

    box = getattr(ctx.extras.get(EXTRA_KEY), "box", None)
    if isinstance(box, SecretBox):
        return box
    cached = ctx.extras.get(_BOX_KEY)
    if not isinstance(cached, SecretBox):
        cached = ctx.extras[_BOX_KEY] = SecretBox.for_home(ctx.config.home)
    return cached


def suggested() -> dict[str, list[str]]:
    """The variables each harness declares it signs in with, by harness id."""
    from kiro_crew.agent_sdk.host_auth import server_sign_in_env

    return {harness: list(names) for harness, names in server_sign_in_env().items()}


def name_problem(name: str) -> Optional[str]:
    if not NAME_RE.fullmatch(name):
        return f"{name[:64]!r} is not an environment variable name"
    if name in REFUSED_NAMES or name.startswith(REFUSED_PREFIXES):
        return f"{name} changes how a process starts, so it cannot be a sign-in"
    return None


def check_env(raw: Any) -> dict[str, str]:
    """``raw`` as a sign-in environment, or :class:`ApiError` naming what is wrong."""
    if not isinstance(raw, dict) or not raw:
        raise ApiError(400, "invalid_env", "env names at least one variable.")
    if len(raw) > MAX_VARIABLES:
        raise ApiError(400, "invalid_env", f"env names at most {MAX_VARIABLES} variables.")
    env: dict[str, str] = {}
    for name, value in raw.items():
        problem = name_problem(name) if isinstance(name, str) else "a variable name is text"
        if problem:
            raise ApiError(400, "invalid_env", problem)
        if not isinstance(value, str) or not value or len(value) > MAX_VALUE_CHARS:
            raise ApiError(
                400, "invalid_env", f"{name} is 1 to {MAX_VALUE_CHARS} characters of text."
            )
        env[name] = value
    return env


def store_sign_in(
    ctx: ServerContext, member_id: str, harness: str, env: dict[str, str]
) -> dict[str, Any]:
    """Seal and keep ``member_id``'s sign-in for ``harness`` (runs under the store)."""
    from kiro_crew.kirocrew_server.settings import secret_hint

    sealed = box_of(ctx).seal(json.dumps(env, sort_keys=True), context_for(member_id, harness))
    hints = {name: secret_hint(value) for name, value in env.items()}
    return ctx.store.set_harness_sign_in(member_id, harness, sealed, hints).to_public()


def env_for(ctx: ServerContext, member_id: str, harness: str) -> Optional[dict[str, str]]:
    """``member_id``'s sign-in for ``harness``, or None (runs under the store)."""
    if not HARNESS_RE.fullmatch(harness or ""):
        return None
    stored = ctx.store.harness_sign_in(member_id, harness)
    if stored is None:
        return None
    try:
        env = json.loads(box_of(ctx).open(stored.sealed, context_for(member_id, harness)))
    except (SecretBoxError, ValueError):
        return None
    if not isinstance(env, dict):
        return None
    return {str(k): str(v) for k, v in env.items() if name_problem(str(k)) is None}


# -- routes ------------------------------------------------------------------------------

SIGN_IN_BODY: dict[str, Any] = {
    "type": "object",
    "required": ["env"],
    "additionalProperties": False,
    "properties": {
        "env": {
            "type": "object",
            "additionalProperties": {"type": "string", "maxLength": MAX_VALUE_CHARS},
            "maxProperties": MAX_VARIABLES,
        }
    },
}
_SIGN_IN: dict[str, Any] = {
    "type": "object",
    "properties": {
        "harness": {"type": "string"},
        "variables": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "hint": {"type": ["string", "null"]}},
            },
        },
        "updated_at": {"type": "number"},
    },
}


def _harness(request: web.Request) -> str:
    harness = request.match_info["harness"]
    if not HARNESS_RE.fullmatch(harness):
        raise ApiError(400, "invalid_harness", "Name a harness such as kas or claude.")
    return harness


async def list_sign_ins(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    rows = await call(ctx, ctx.store.harness_sign_ins, member.id)
    return json_ok({"harnesses": [r.to_public() for r in rows], "suggested": suggested()})


async def put_sign_in(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    harness = _harness(request)
    body = await read_body(request, SIGN_IN_BODY)
    env = check_env(body.get("env"))
    stored = await call(ctx, store_sign_in, ctx, member.id, harness, env)
    await call(
        ctx, ctx.audit, member, "harness_sign_in.set", member.id, harness=harness, names=sorted(env)
    )
    return json_ok({"harness": stored})


async def delete_sign_in(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    harness = _harness(request)
    removed = await call(ctx, ctx.store.delete_harness_sign_in, member.id, harness)
    if removed:
        await call(ctx, ctx.audit, member, "harness_sign_in.remove", member.id, harness=harness)
    return no_content()


_PATH = "/me/harness-sign-ins"
ROUTES: list[Route] = [
    Route(
        "GET",
        _PATH,
        list_sign_ins,
        "listHarnessSignIns",
        "Your harness sign-ins on this server: names and hints, never values",
        tag="account",
        response={
            "type": "object",
            "properties": {
                "harnesses": {"type": "array", "items": _SIGN_IN},
                "suggested": {"type": "object"},
            },
        },
    ),
    Route(
        "PUT",
        _PATH + "/{harness}",
        put_sign_in,
        "setHarnessSignIn",
        "Replace the environment one harness signs in with when it runs on this server",
        tag="account",
        body=SIGN_IN_BODY,
        response={"type": "object", "properties": {"harness": _SIGN_IN}},
    ),
    Route(
        "DELETE",
        _PATH + "/{harness}",
        delete_sign_in,
        "deleteHarnessSignIn",
        "Forget one harness's sign-in",
        tag="account",
        status=204,
    ),
]

__all__ = [
    "HARNESS_RE",
    "ROUTES",
    "check_env",
    "context_for",
    "env_for",
    "name_problem",
    "store_sign_in",
    "suggested",
]

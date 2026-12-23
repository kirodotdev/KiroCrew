"""First boot: a server with no administrator asks for one before anything else.

When setup is needed. While no member is an active admin and the config names
nobody who can sign in as one (no provider ``admin_groups``, and no
``auth.admins`` beside an identity provider or the loopback ``auth.dev_login``),
the server is in setup mode: ``GET /api/v1/info``
says ``setup_required``, the portal shows only the setup screen, and every other
``/api/v1`` call and every sign-in route answers ``503 setup_required``.

Who may set it up. Setup creates the first administrator as a local account
with a password, so whoever reaches the port first must not be able to claim
the server. ``POST /api/v1/setup`` therefore needs the *setup code*: 16 random
characters (about 78 bits), sealed in the database, that ``serve`` prints when
it starts in setup mode and ``kirocrew server admin setup-code`` prints
again on the server's host. The one exception is a request from loopback to a
server whose ``public_url`` is loopback: only someone on the machine can make
it, and they could read the code anyway. Wrong codes are limited per client
address (:class:`~kiro_crew.kirocrew_server.passwords.FailureLimiter`). The code
works once: setup drops it, and a server with an admin refuses setup.

Setup is one store transaction that creates the admin only while none exists
(:meth:`~kiro_crew.kirocrew_server.store_accounts.AccountRecords.create_first_admin`),
so two setup requests racing each other cannot both succeed. The answer signs
the new admin in, and the portal takes them to the admin settings.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from typing import Any, Optional

from aiohttp import web

from kiro_crew.kirocrew_server.api_common import (
    API_PREFIX,
    ApiError,
    Handler,
    call,
    ctx_of,
    json_ok,
    read_body,
)
from kiro_crew.kirocrew_server.config import ServerConfig
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.passwords import (
    MIN_PASSWORD_CHARS,
    FailureLimiter,
    PasswordPolicyError,
    address_key,
    hash_password,
)
from kiro_crew.kirocrew_server.secret_box import SecretBox, SecretBoxError
from kiro_crew.kirocrew_server.store import Store
from kiro_crew.kirocrew_server.store_accounts import (
    normalize_username,
    valid_email,
    valid_username,
)

logger = logging.getLogger(__name__)

EXTRA_KEY = "setup"
SETUP_PATH = API_PREFIX + "/setup"
CODE_CONTEXT = "setup-code"
#: No 0/O, 1/I/L or U: a code read off a terminal is typed back without guessing.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"
CODE_CHARS = 16
CODE_FAILURES_PER_WINDOW = 10
CODE_WINDOW_SECONDS = 900
#: Paths that answer in setup mode: the portal's own files and these.
_OPEN_PATHS = frozenset(
    {API_PREFIX + "/info", API_PREFIX + "/openapi.json", SETUP_PATH, "/auth/logout"}
)

SETUP_BODY: dict[str, Any] = {
    "type": "object",
    "required": ["username", "password"],
    "additionalProperties": False,
    "properties": {
        "code": {"type": "string", "maxLength": 64, "description": "The setup code serve printed"},
        "username": {"type": "string", "maxLength": 64, "x-trim": True},
        "email": {"type": "string", "maxLength": 254, "x-trim": True},
        "name": {"type": "string", "maxLength": 64, "x-trim": True},
        "password": {"type": "string", "maxLength": 256},
    },
}


# -- the code ----------------------------------------------------------------------------


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_CHARS))


def format_code(code: str) -> str:
    return "-".join(code[i : i + 4] for i in range(0, len(code), 4))


def normalize_code(text: str) -> str:
    return "".join(c for c in text.upper() if c.isalnum())


def ensure_code(store: Store, box: SecretBox) -> str:
    """The stored setup code, minting one when none is stored; formatted for reading."""
    sealed = store.setup_code_sealed()
    if sealed is None:
        sealed = store.keep_setup_code(box.seal(new_code(), CODE_CONTEXT))
    return format_code(box.open(sealed, CODE_CONTEXT))


def code_matches(store: Store, box: SecretBox, offered: str) -> bool:
    sealed = store.setup_code_sealed()
    if sealed is None:
        return False
    try:
        expected = box.open(sealed, CODE_CONTEXT)
    except SecretBoxError:
        return False
    return secrets.compare_digest(normalize_code(offered).encode(), expected.encode())


# -- whether setup is needed -------------------------------------------------------------


def has_admin_path(config: ServerConfig) -> bool:
    """Whether the config itself names someone who can sign in as the first admin.

    ``auth.admins`` counts only beside a way for those people to sign in: an
    identity provider, or the developer sign-in. The developer sign-in on its own
    names nobody, so a ``--dev`` trial still opens on setup instead of a sign-in
    page whose only way in makes whoever types an email an administrator.
    """
    auth = config.auth
    if any(getattr(p, "admin_groups", ()) for p in auth.providers):
        return True
    return bool(auth.admins) and bool(auth.providers or auth.dev_login)


def setup_needed(store: Store, config: ServerConfig) -> bool:
    return not has_admin_path(config) and not store.has_active_admin()


class SetupState:
    """Whether the server still needs setup; once it does not, it never does again."""

    def __init__(self, ctx: ServerContext) -> None:
        self._done = False
        self.failures = FailureLimiter(
            ctx.clock, limit=CODE_FAILURES_PER_WINDOW, window_seconds=CODE_WINDOW_SECONDS
        )

    def mark_done(self) -> None:
        self._done = True

    async def needed(self, ctx: ServerContext) -> bool:
        if self._done:
            return False
        needed = bool(await ctx.store.call(setup_needed, ctx.store, ctx.config))
        if not needed:
            self._done = True
        return needed


def state_of(ctx: ServerContext) -> SetupState:
    state: SetupState = ctx.extras[EXTRA_KEY]
    return state


def code_exempt(request: web.Request, config: ServerConfig) -> bool:
    """A loopback caller on a loopback server: only someone on the machine."""
    from kiro_crew.kirocrew_server.web_auth import is_loopback_peer

    return config.is_loopback and is_loopback_peer(request)


def announce(ctx: ServerContext) -> Optional[str]:
    """Print the setup code when the server needs setup; the code, or ``None``."""
    from kiro_crew.kirocrew_server.settings import settings_of

    if not setup_needed(ctx.store, ctx.config):
        return None
    code = ensure_code(ctx.store, settings_of(ctx).box)
    message = (
        f"This server has no administrator yet. Open {ctx.config.public_url}/ and enter"
        f" the setup code {code} to create one."
    )
    logger.warning("Kiro Crew Server: %s", message)
    print(message, flush=True)
    return code


# -- the middleware and the routes -------------------------------------------------------


@web.middleware
async def setup_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    """In setup mode, only the portal's files, ``/info`` and setup itself answer."""
    path = request.path
    gated = path.startswith(API_PREFIX + "/") or path.startswith("/auth/")
    if not gated or path in _OPEN_PATHS:
        return await handler(request)
    ctx = ctx_of(request)
    if await state_of(ctx).needed(ctx):
        if path.startswith(API_PREFIX + "/"):
            raise ApiError(503, "setup_required", "Create the first administrator first.")
        return web.Response(
            status=503,
            text="This server is being set up. Open its start page.",
            headers={"Cache-Control": "no-store"},
        )
    return await handler(request)


async def get_setup(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    needed = await state_of(ctx).needed(ctx)
    return json_ok(
        {
            "setup": {
                "required": needed,
                "code_required": needed and not code_exempt(request, ctx.config),
                "password_min_length": MIN_PASSWORD_CHARS,
            }
        }
    )


async def complete_setup(request: web.Request) -> web.StreamResponse:
    from kiro_crew.kirocrew_server.settings import settings_of
    from kiro_crew.kirocrew_server.web_auth import complete_sign_in, same_origin

    ctx = ctx_of(request)
    state = state_of(ctx)
    if not same_origin(request, ctx.config):
        raise ApiError(403, "origin_mismatch", "Set the server up from its own page.")
    body = await read_body(request, SETUP_BODY)
    if not await state.needed(ctx):
        raise ApiError(409, "already_set_up", "This server already has an administrator.")
    if not code_exempt(request, ctx.config):
        address = address_key(request.remote or "")
        wait = state.failures.retry_after(address)
        if wait:
            raise ApiError(429, "rate_limited", "Too many wrong setup codes. Wait and try again.")
        box = settings_of(ctx).box
        if not await call(ctx, code_matches, ctx.store, box, body.get("code", "")):
            state.failures.fail(address)
            await call(ctx, ctx.audit, "setup", "setup.refused", "", reason="wrong_code")
            raise ApiError(403, "setup_code_invalid", "That setup code is not this server's.")
    username = normalize_username(body["username"])
    email = body.get("email", "").lower()
    if not valid_username(username):
        raise ApiError(
            400,
            "invalid_username",
            "A username is lower-case letters, digits, '.', '_' or '-', up to 64 characters.",
        )
    if email and not valid_email(email):
        raise ApiError(400, "invalid_email", "That email address does not look right.")
    try:
        password_hash = await asyncio.to_thread(hash_password, body["password"])
    except PasswordPolicyError as exc:
        raise ApiError(400, "weak_password", str(exc)) from None
    member = await call(
        ctx,
        ctx.store.create_first_admin,
        username=username,
        email=email,
        name=body.get("name", "") or username,
        password_hash=password_hash,
    )
    state.mark_done()
    await call(ctx, ctx.store.drop_setup_code)
    await call(ctx, ctx.audit, member, "setup.complete", member.id, username=username)
    return await complete_sign_in(request, member, provider="local", next_path="/")


def install(app: web.Application, ctx: ServerContext) -> None:
    """Attach the setup state; the middleware and routes are placed by the server."""
    del app
    ctx.extras[EXTRA_KEY] = SetupState(ctx)

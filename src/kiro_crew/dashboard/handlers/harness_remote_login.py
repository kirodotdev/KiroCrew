"""Settings > Agent Harness: a harness's account sign-in for Kiro Crew Servers.

A chat on a Kiro Crew Server's runner signs its harness in with what
the person keeps on that server (``kirocrew_server.harness_sign_ins``). For a
harness that can sign another machine in with the person's own account rather
than an API key (Claude Code's ``claude setup-token``,
:func:`kiro_crew.agent_sdk.host_auth.remote_logins`), these routes run that
sign-in on this computer and keep its token in this computer's vault under the
variable's name, where a Kiro Crew Server's *Enable* finds it
(``connected_servers.harness_sign_ins.local_value``). This computer's own chats are
untouched: the vault entry is mapped into no local harness.

* ``GET /api/harness-remote-login``: ``{"harnesses": {id: {"env": NAME,
  "signedIn": bool}}}``, each harness with such a sign-in.
* ``POST /api/harness-remote-login/{harness}``: start it; answers the sign-in's
  ``id``, ``state`` and, once the command prints one, its ``url``.
* ``GET /api/harness-remote-login/{harness}/{login_id}``: the same, later.
* ``POST /api/harness-remote-login/{harness}/{login_id}/code`` ``{"code": ...}``:
  the code the sign-in page showed, for when the browser could not hand it back.
* ``DELETE /api/harness-remote-login/{harness}/{login_id}``: stop it.
* ``DELETE /api/harness-remote-login/{harness}``: forget the kept token.

Owner-only and never through the relay, under the same gate as every
``/api/connected-servers`` route (:func:`.connected_servers._gate`): it exists for
Kiro Crew Servers, so it is off where they are.
"""

from __future__ import annotations

from typing import Any, Optional

from aiohttp import web

from kiro_crew.connected_servers.remote_login import RemoteLogins
from kiro_crew.dashboard.handlers.connected_servers import _body, _error, _gate, _off_loop, _ok

LOGINS_KEY = web.AppKey("harness_remote_logins", RemoteLogins)
_MAX_CODE_CHARS = 512


def _logins(request: web.Request) -> RemoteLogins:
    return request.app[LOGINS_KEY]


def _declaration(request: web.Request) -> Optional[Any]:
    from kiro_crew.agent_sdk.host_auth import remote_logins

    return remote_logins().get(request.match_info.get("harness", ""))


def _signed_in(name: str) -> bool:
    from kiro_crew.config.paths import data_home
    from kiro_crew.secrets.vault import SecretVault

    try:
        return SecretVault(data_home()).get(name) is not None
    except Exception:  # noqa: BLE001 -- an unreadable vault holds nothing to show
        return False


async def api_remote_login_status(request: web.Request) -> web.Response:
    """GET: each harness with an account sign-in for Kiro Crew Servers, and whether it is kept."""
    from kiro_crew.agent_sdk.host_auth import remote_logins

    denied = await _gate(request, "harness_remote_login.read")
    if denied is not None:
        return denied

    def read() -> dict[str, Any]:
        return {
            harness: {"env": d.remote_login_env, "signedIn": _signed_in(d.remote_login_env)}
            for harness, d in remote_logins().items()
        }

    return _ok({"harnesses": await _off_loop(read)})


async def api_remote_login_start(request: web.Request) -> web.Response:
    """POST: run the harness's sign-in on this computer."""
    from kiro_crew.connected_servers.remote_login import (
        RemoteLogin,
        RemoteLoginError,
        resolve_command,
    )

    denied = await _gate(request, "harness_remote_login.start")
    if denied is not None:
        return denied
    declaration = _declaration(request)
    if declaration is None:
        return _error("This harness has no account sign-in for Kiro Crew Servers.", "NOT_FOUND")
    try:
        argv = resolve_command(declaration.remote_login_argv)
    except RemoteLoginError as exc:
        return _error(str(exc), exc.code, 409)
    login = RemoteLogin(
        harness=request.match_info["harness"],
        env_name=declaration.remote_login_env,
        pattern=declaration.remote_login_pattern,
        argv=argv,
    )
    try:
        await _off_loop(_logins(request).begin, login)
    except OSError:
        return _error("The sign-in could not start on this computer.", "START_FAILED", 500)
    await _off_loop(login.wait_for_address)
    return _ok({"login": login.view()})


def _login(request: web.Request) -> Optional[Any]:
    return _logins(request).get(
        request.match_info.get("harness", ""), request.match_info.get("login_id", "")
    )


async def api_remote_login_read(request: web.Request) -> web.Response:
    """GET: where a sign-in is."""
    denied = await _gate(request, "harness_remote_login.read")
    if denied is not None:
        return denied
    login = _login(request)
    if login is None:
        return _error("That sign-in has ended. Start it again.", "NOT_FOUND")
    return _ok({"login": login.view()})


async def api_remote_login_code(request: web.Request) -> web.Response:
    """POST: pass on the code the sign-in page showed."""
    denied = await _gate(request, "harness_remote_login.start")
    if denied is not None:
        return denied
    login = _login(request)
    if login is None:
        return _error("That sign-in has ended. Start it again.", "NOT_FOUND")
    code = (await _body(request)).get("code")
    if not isinstance(code, str) or not code.strip() or len(code) > _MAX_CODE_CHARS:
        return _error("Paste the code the sign-in page showed.", "INVALID_REQUEST")
    if any(ch in code.strip() for ch in "\r\n\x1b\x03\x04"):
        return _error("Paste the code the sign-in page showed.", "INVALID_REQUEST")
    await _off_loop(login.send_code, code)
    return _ok({"login": login.view()})


async def api_remote_login_cancel(request: web.Request) -> web.Response:
    """DELETE: stop a sign-in."""
    denied = await _gate(request, "harness_remote_login.start")
    if denied is not None:
        return denied
    login = _login(request)
    if login is not None:
        await _off_loop(login.stop)
    return _ok({"stopped": login is not None})


async def api_remote_login_forget(request: web.Request) -> web.Response:
    """DELETE: forget the token this computer keeps for Kiro Crew Servers."""
    from kiro_crew.config.paths import data_home
    from kiro_crew.secrets.vault import SecretVault

    denied = await _gate(request, "harness_remote_login.forget")
    if denied is not None:
        return denied
    declaration = _declaration(request)
    if declaration is None:
        return _error("This harness has no account sign-in for Kiro Crew Servers.", "NOT_FOUND")
    name = declaration.remote_login_env

    def forget() -> bool:
        vault = SecretVault(data_home())
        if vault.get(name) is None:
            return False
        vault.delete_sync(name)
        return True

    return _ok({"removed": await _off_loop(forget)})


async def _stop_logins(app: web.Application) -> None:
    logins = app.get(LOGINS_KEY)
    if logins is not None:
        logins.stop_all()


def install(app: web.Application) -> None:
    app[LOGINS_KEY] = RemoteLogins()
    app.on_shutdown.append(_stop_logins)
    base = "/api/harness-remote-login"
    app.router.add_get(base, api_remote_login_status)
    app.router.add_post(base + "/{harness}", api_remote_login_start)
    app.router.add_delete(base + "/{harness}", api_remote_login_forget)
    app.router.add_get(base + "/{harness}/{login_id}", api_remote_login_read)
    app.router.add_delete(base + "/{harness}/{login_id}", api_remote_login_cancel)
    app.router.add_post(base + "/{harness}/{login_id}/code", api_remote_login_code)


__all__ = [
    "LOGINS_KEY",
    "api_remote_login_cancel",
    "api_remote_login_code",
    "api_remote_login_forget",
    "api_remote_login_read",
    "api_remote_login_start",
    "api_remote_login_status",
    "install",
]

#!/usr/bin/env python3
"""ssh ``ProxyCommand`` for ``crew-sbx-<id>``: one fresh StartSshSession, then the plugin.

Usage (from the ``Host crew-sbx-*`` block that :mod:`.ssh_config` writes)::

    ProxyCommand '/path/to/python3' -m kiro_crew.managed_env.mint_and_attach %n

Every ssh invocation runs this once, so every invocation mints a new single-use tuple
(``StartSshSession`` is not idempotent). Nothing resumes a stopped sandbox: a sandbox that
is not RUNNING answers 409 and the line says so.

The bearer lives only in the dashboard's memory, so this process does not call the
service. It asks the dashboard's owner-only loopback route
``POST /api/managed-environments/<id>/ssh-session``, which goes through the client (known
ids only, its backoff). Where the dashboard is comes from the environment
of the ssh that runs this: ``KIROCREW_SBX_DASHBOARD`` (``http://127.0.0.1:<port>``, loopback
only), else the port the gateway already exports to every child it spawns
(``KIROCREW_BOUND_PORT``). This process mints its own owner credential the way
``kirocrew token`` does: it runs ``python -m kiro_crew token --port <port>``, which reads the
core's own local secret and asks the gateway's ``/api/token/local``. The dashboard passes
none to the ssh it spawns, and the credential lives only in this process's memory. The
answer is read into memory and handed to the plugin in the environment variable the plugin
names (``AWS_SSM_START_SESSION_RESPONSE``), never in argv, a file or a log. The answer also
names the Region the plugin starts in.

The plugin is ``session-manager-plugin``, found on PATH, then in the AWS tools' install dirs.

Any failure is one ``mint-and-attach:`` line on stderr and exit 255, so ssh reports a failed
connect and the caller's stderr capture carries the reason. A tuple, token or stream URL is
never printed.
"""

from __future__ import annotations

import contextlib
import errno
import ipaddress
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import NoReturn

from kiro_crew import inherited_signal_ignores, platform_compat
from kiro_crew.managed_env.remote import sandbox_id_from_host

ENV_DASHBOARD = "KIROCREW_SBX_DASHBOARD"
ENV_BOUND_PORT = (
    "KIROCREW_BOUND_PORT"  # exported by the core gateway to its children (port_resolution.py)
)
MINT_TIMEOUT_S = 30.0
PLUGIN_ENV_VAR = "AWS_SSM_START_SESSION_RESPONSE"
PLUGIN = "session-manager-plugin"
TIMEOUT_S = 90.0
_MESSAGE_MAX = 200

# The plain lines a crew row shows for the common failures (the core prefixes its own
# "ssh exited 255: " to whatever this prints).
TEXT_STOPPED = "Stopped. Resume it, then Connect."
TEXT_SIGN_IN = "Sign in under Settings > Kiro account, then Connect."
TEXT_NO_DASHBOARD = "Can't reach this Crew dashboard. Is it running?"
TEXT_NOT_THIS_GATEWAY = (
    "The dashboard on that port could not be proven to be this Crew's own gateway, so "
    "no session was asked for."
)
TEXT_NO_ALIAS = "This crew's connection settings are missing. Connect it again from Your crews."


class MintError(Exception):
    """The one-line reason; it never holds a tuple, token or URL."""


def _fail(message: str) -> None:
    sys.stderr.write(f"mint-and-attach: {message}\n")
    sys.stderr.flush()
    sys.exit(255)


def _loopback(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http":
        return False
    host = parts.hostname or ""
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _dashboard_base(env) -> str:
    """The dashboard URL: KIROCREW_SBX_DASHBOARD, else loopback on the gateway's bound port."""
    base = (env.get(ENV_DASHBOARD) or "").rstrip("/")
    if base:
        return base
    port = (env.get(ENV_BOUND_PORT) or "").strip()
    if port.isdigit() and 1 <= int(port) <= 65535:
        return f"http://127.0.0.1:{int(port)}"
    return ""


#: The minted link's lifetime: one ssh run needs it for seconds. A short TTL lets its nonce
#: expire at once instead of holding one of the gateway's bounded pending-link slots for the
#: CLI's 20-hour default, which would push out the owner's own unopened links.
MINT_TTL = "1m"


def mint_owner_token(base: str, env, run=subprocess.run) -> str:
    """Mint a fresh owner token the way ``kirocrew token`` does; held in memory, never logged.

    Runs the core CLI (``python -m kiro_crew token --port <port> --ttl 1m``) with this ssh's
    environment; stdout is the sign-in URL carrying ``token=``. Only a generic reason is raised:
    no output, URL or token is included.
    """
    port = urllib.parse.urlsplit(base).port
    if not port:
        raise MintError("the dashboard URL has no port")
    child = dict(env)
    try:
        res = run(
            [
                sys.executable,
                "-P",
                "-m",
                "kiro_crew",
                "token",
                "--port",
                str(port),
                "--ttl",
                MINT_TTL,
            ],
            env=child,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=MINT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise MintError(f"could not mint an owner token ({type(e).__name__})") from None
    if res.returncode != 0:
        raise MintError(f"could not mint an owner token (kirocrew token exit {res.returncode})")
    lines = [ln.strip() for ln in (res.stdout or "").splitlines() if "token=" in ln]
    token = (
        urllib.parse.parse_qs(urllib.parse.urlsplit(lines[-1]).query).get("token", [""])[0]
        if lines
        else ""
    )
    if not token:
        raise MintError("kirocrew token printed no token")
    return token


def mint_tuple(
    sandbox_id: str, env: dict | os._Environ = os.environ, opener=None, token_source=None
) -> dict:
    """One StartSshSession through the dashboard; returns the three tuple fields."""
    base = _dashboard_base(env)
    if not base:
        raise MintError(f"{TEXT_NO_DASHBOARD} ({ENV_DASHBOARD} and {ENV_BOUND_PORT} are not set)")
    if not _loopback(base):
        raise MintError(f"{ENV_DASHBOARD} must be an http loopback URL")
    token = (token_source or mint_owner_token)(base, env)
    url = f"{base}/api/managed-environments/{urllib.parse.quote(sandbox_id, safe='')}/ssh-session"
    url += "?" + urllib.parse.urlencode({"token": token})
    req = urllib.request.Request(url, data=b"", method="POST")
    # The POST carries a fresh owner token, so it goes only to a peer proven, on this
    # very connection, to be this install's gateway (the proof `kirocrew token` uses).
    # A foreign listener on the port, or on another loopback address `localhost`
    # resolves to, gets no byte.
    from kiro_crew import cli_server

    port = int(urllib.parse.urlsplit(base).port or 0)
    try:
        if opener is not None:
            resp_cm = opener.open(req, timeout=TIMEOUT_S)
        else:
            resp_cm = cli_server._owner_verified_secret_urlopen(
                req, port, TIMEOUT_S, operation="managed_env_ssh_session"
            )
        with resp_cm as resp:
            body = json.loads(resp.read())
    except cli_server._GatewayPeerRefused:
        raise MintError(TEXT_NOT_THIS_GATEWAY) from None
    except urllib.error.HTTPError as e:
        raise MintError(_http_reason(e)) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise MintError(f"{TEXT_NO_DASHBOARD} ({type(e).__name__})") from None
    if not isinstance(body, dict) or not all(
        isinstance(body.get(k), str) and body.get(k) for k in _TUPLE_KEYS
    ):
        raise MintError("the dashboard answer has no ssh tuple")
    return {k: body[k] for k in _TUPLE_KEYS}


#: The route's answer: the session's three fields and the Region the plugin starts in
#: (``instances.managed_env_ssh_region``; the route refuses when it is unset).
_TUPLE_KEYS = ("ssmSessionId", "streamUrl", "tokenValue", "region")


def _http_reason(e: urllib.error.HTTPError) -> str:
    try:
        body = json.loads(e.read())
    except Exception:  # noqa: BLE001 - any unreadable body just has no detail
        body = {}
    body = body if isinstance(body, dict) else {}
    if e.code == 409 and body.get("code") == "not_ready":
        return TEXT_STOPPED
    if e.code == 409 and body.get("code") == "not_signed_in":
        return TEXT_SIGN_IN
    if e.code == 409 and body.get("code") == "not_configured" and body.get("error"):
        return str(body["error"])[:_MESSAGE_MAX]
    if e.code in (401, 403):
        return f"the dashboard refused the request (HTTP {e.code}); sign in again"
    text = str(body.get("error") or "")[:_MESSAGE_MAX]
    return f"StartSshSession failed (HTTP {e.code}{': ' + text if text else ''})"


def plugin_env_and_argv(tup: dict, plugin: str, region: str) -> tuple[list[str], dict]:
    """The plugin argv and env: the tuple goes in the env var the plugin names."""
    session = json.dumps(
        {
            "SessionId": tup["ssmSessionId"],
            "StreamUrl": tup["streamUrl"],
            "TokenValue": tup["tokenValue"],
        }
    )
    env = {k: v for k, v in os.environ.items() if k != ENV_DASHBOARD}
    env[PLUGIN_ENV_VAR] = session
    return [plugin, PLUGIN_ENV_VAR, region, "StartSession"], env


def main(argv: list[str], *, execvpe=os.execvpe) -> None:
    if len(argv) != 2:
        _fail("usage: python -m kiro_crew.managed_env.mint_and_attach crew-sbx-<id>")
    sandbox_id = sandbox_id_from_host(argv[1])
    if not sandbox_id:
        _fail(f"{TEXT_NO_ALIAS} (host alias is not crew-sbx-<id>)")
    try:
        tup = mint_tuple(sandbox_id)
    except MintError as e:
        _fail(str(e))
    # The same lookup as the core's SSM probe: PATH, then the plugin's install dirs, so a
    # gateway started with a minimal PATH (Finder, the Dock) still finds it.
    from kiro_crew.deploy.engine import resolve_aws_tool_bin

    plugin = resolve_aws_tool_bin(PLUGIN)
    args, env = plugin_env_and_argv(tup, plugin, tup["region"])
    inherited_signal_ignores.default_interpreter_ignores()
    try:
        if platform_compat.IS_WINDOWS:
            _run_plugin_as_child(args, env)
        execvpe(plugin, args, env)
    except OSError as e:
        _fail(f"cannot run {plugin} ({type(e).__name__}); is session-manager-plugin on PATH?")


def _run_plugin_as_child(args: list[str], env: dict) -> NoReturn:
    """Stand in for ``execvpe`` on Windows, which has no in-place exec.

    CPython emulates it there as spawn-then-exit: the plugin gets a new pid whose
    parent is already gone, so a tree kill of this proxy misses it, or the proxy dies
    with ``0xC0000005`` before the plugin starts (``platform-compat.md``). Run the
    plugin as a child on this process's own stdio (ssh's pipes) instead, wait for it
    and exit with its code. The child joins a job that ends with this process, and
    this process ends once ssh does (``windows_bind_children_to_self``), so the plugin
    never outlives the connection. Same argv and env as the exec.

    Only a fully qualified program starts, because the session rides in its env.
    Windows ``shutil.which`` puts the current directory first, so a relative answer
    from the plugin lookup is a file in ssh's working directory, never the installed
    plugin: it and a bare name are looked up again by the plugin's own name, only in
    the fully qualified entries of the child's ``PATH`` (``CreateProcess`` would search
    the current directory too). Nothing found raises ``FileNotFoundError``. A host
    that refuses the job (a parent job that forbids nesting) still starts the plugin,
    as the KAS launcher and the stub fallback do: it stays this process's live child,
    so a tree kill of the proxy still reaches it.
    """
    from kiro_crew import provider_check_settings
    from kiro_crew.kas_env_shim import (
        _child_exit_status,
        windows_bind_children_to_self,
        windows_child_resolution,
    )

    qualified = provider_check_settings.is_fully_qualified

    command = args[0] if qualified(args[0]) else PLUGIN
    path = os.pathsep.join(e for e in env.get("PATH", "").split(os.pathsep) if qualified(e))
    resolved, _via = windows_child_resolution(command, {"PATH": path})
    if resolved is None or not qualified(resolved):
        raise FileNotFoundError(errno.ENOENT, "not found on its PATH", command)
    windows_bind_children_to_self()
    proc = subprocess.Popen([resolved, *args[1:]], env=env, stdin=0, stdout=1, stderr=2)
    try:
        rc = proc.wait()
    except BaseException:
        # A hard TerminateProcess on this process cannot be caught; the job ends the
        # plugin then. Anything catchable ends it here.
        with contextlib.suppress(OSError):
            proc.terminate()
        raise
    os._exit(_child_exit_status(rc))


if __name__ == "__main__":
    main(sys.argv)

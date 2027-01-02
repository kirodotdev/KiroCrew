"""The sign-in the gateway presents to a remote (``url``) MCP server.

The remote resource holder never borrows a session engine's OAuth grant. It
presents a bearer minted for that exact endpoint by, in this order:

1. an edition's provider, through the ``PlatformContext.remote_sign_in`` seam
   (:class:`RemoteSignInProvider`; the public default serves none);
2. the url entry's own ``headersHelper``, run through the gateway's sandboxed
   launcher for stdio MCP servers (:func:`run_helper`);

and otherwise refuses the subscribe ``not_signed_in``.

The bearer is never logged, stored on a record, or put in a reason.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Minted:
    """One bearer a provider minted. ``repr`` hides the token."""

    access_token: str
    #: Milliseconds since the epoch, 0 when unknown.
    expires_at_ms: int = 0

    def __repr__(self) -> str:  # never print the bearer
        return f"Minted(expires_at_ms={self.expires_at_ms})"


@dataclass(frozen=True)
class SignInProvider:
    """How the gateway signs in to one remote endpoint."""

    #: A short name for logs and reasons (no secret).
    name: str
    #: Mint a bearer, or ``None`` when there is no sign-in to mint from. An
    #: exception is a sign-in that cannot be had right now: the holder backs off
    #: and asks again rather than pausing.
    mint: Callable[[], Awaitable[Optional[Minted]]]
    #: Optional. Names the account the next :attr:`mint` would sign in as (any stable,
    #: non-secret string), or ``None`` when it cannot be read right now. A provider that
    #: leaves it unset cannot tell one account from another, so a bearer it mints is
    #: never shared across agent runtimes (:mod:`kiro_crew.mcp_gateway.remote_share`).
    account: Optional[Callable[[], Awaitable[Optional[str]]]] = None


#: The env var a ``headersHelper`` is run with: the url its headers will be sent to,
#: set by Kiro Crew (not the entry), so a helper can refuse a server it does not serve.
HELPER_TARGET_ENV = "KIROCREW_MCP_TARGET_URL"
#: How long one ``headersHelper`` run may take; a slower one gives no bearer.
HELPER_TIMEOUT_SECS = 10.0
#: Largest helper output read; a longer answer is no answer.
MAX_HELPER_OUTPUT_BYTES = 16 * 1024
#: How long a stopped helper is waited for before it is left to the reaper.
HELPER_STOP_SECS = 2.0
#: The only variables of the Kiro Crew process a helper inherits: what a command
#: needs to run, never a Crew, gateway, Kiro or cloud credential.
_HELPER_ENV_KEYS = frozenset(
    {"PATH", "HOME", "USER", "LOGNAME", "LANG", "SHELL", "TERM", "TZ", "TMPDIR", "SYSTEMROOT"}
)


def helper_argv(value: object) -> Optional[tuple[str, ...]]:
    """The argv of a url entry's ``headersHelper``: an argv list, or a string run as
    ``/bin/sh -c <string>`` as Claude-format ``.mcp.json`` files write it (POSIX
    only; a string is ignored on Windows). ``None`` when it names nothing runnable."""
    import os

    if isinstance(value, list):
        # A program to run, then string arguments; an empty one is a real argument
        # (``sh -c '...' "" account`` passes ``$0`` that way).
        if value and value[0] and all(isinstance(part, str) for part in value):
            return tuple(value)
        return None
    if isinstance(value, str) and value.strip() and os.name != "nt":
        return ("/bin/sh", "-c", value)
    return None


def _helper_env(url: str) -> dict[str, str]:
    """The environment a helper runs with: an allowlist of the process's variables
    (:data:`_HELPER_ENV_KEYS` and ``LC_*``), then the gateway backends' own scrub,
    plus the url. Never the gateway's or Kiro Crew's own sign-ins or tokens."""
    import os

    from kiro_crew.mcp_gateway.backend import _without_inherited_channel_credentials
    from kiro_crew.sandbox import _SENSITIVE_ENV_PREFIXES

    env = {
        key: value
        for key, value in os.environ.items()
        if (key.upper() in _HELPER_ENV_KEYS or key.startswith("LC_"))
        and not any(key.startswith(prefix) for prefix in _SENSITIVE_ENV_PREFIXES)
    }
    env = _without_inherited_channel_credentials(env)
    env[HELPER_TARGET_ENV] = url
    return env


#: What a user-manager scope launcher (``systemd-run --user --scope``) needs to
#: reach the user manager. The launcher gets them; the helper never does.
_SCOPE_LAUNCHER_ENV_KEYS = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")


def _scope_launcher_env(
    wrapped: list[str], argv: tuple[str, ...], env: dict[str, str]
) -> tuple[list[str], dict[str, str]]:
    """Give a launcher prefix in front of *argv* the user-manager connection it needs,
    and unset that connection again right before the helper runs."""
    import os

    prefix = wrapped[: len(wrapped) - len(argv)]
    keys = {key: os.environ[key] for key in _SCOPE_LAUNCHER_ENV_KEYS if os.environ.get(key)}
    if not prefix or tuple(wrapped[len(prefix) :]) != argv or not keys:
        return wrapped, env
    unset = ("/bin/sh", "-c", 'unset %s; exec "$@"' % " ".join(keys), "kirocrew-helper")
    return [*prefix, *unset, *argv], {**env, **keys}


class HelperFailed(Exception):
    """A ``headersHelper`` that could not answer this time (it timed out or exited
    non-zero). Carries no output: nothing the helper printed is kept."""


async def _read_capped(process: "asyncio.subprocess.Process") -> bytes:
    """The helper's stdout up to EOF, or one byte past the cap."""
    assert process.stdout is not None
    out = bytearray()
    while len(out) <= MAX_HELPER_OUTPUT_BYTES:
        chunk = await process.stdout.read(MAX_HELPER_OUTPUT_BYTES + 1 - len(out))
        if not chunk:
            break
        out += chunk
    return bytes(out)


async def run_helper(
    url: str, argv: tuple[str, ...], *, server: str = "", cwd: str = ""
) -> Optional[Minted]:
    """Run *argv* through the gateway's sandboxed launcher for stdio MCP servers, with
    the same env scrub and policy, in the session's checkout *cwd*, and read the
    bearer it prints.

    The helper prints a JSON object of headers; its ``Authorization: Bearer <token>``
    is the bearer (other headers are not presented by the holder). ``None``, fail
    closed, when it exits cleanly but prints no such header, prints more than
    :data:`MAX_HELPER_OUTPUT_BYTES`, or cannot run under the sandbox (a host with no
    sandbox where one applies). A helper that cannot be started, outlives
    :data:`HELPER_TIMEOUT_SECS` or exits non-zero raises (:class:`HelperFailed`): no
    bearer is presented, and the caller backs off and asks again rather than pausing
    every subscription on the link. Nothing it prints is logged.
    """
    import json
    import os
    from pathlib import Path

    from kiro_crew.mcp_gateway.backend import (
        READ_BUFFER_LIMIT_BYTES,
        BackendSandboxRefused,
        _sandboxed_backend_argv,
        _spawn_backend_process,
    )

    if cwd and not await asyncio.to_thread(lambda: os.path.isdir(cwd)):
        return None  # its checkout is gone: never run it somewhere else
    from kiro_crew import platform_compat

    if platform_compat.IS_WINDOWS:
        # shortcut: no Job-owned spawn here, so a hung child of the helper could
        # outlive a timeout; the holder runs no helper on Windows (an edition
        # provider still serves) until the helper spawn is Job-owned.
        return None
    env = _helper_env(url)
    try:
        wrapped, cleanup, sandboxed = await _sandboxed_backend_argv(
            list(argv), env, None, server=server
        )
    except BackendSandboxRefused:
        return None  # never started unwrapped where a sandbox applies
    wrapped, env = _scope_launcher_env(wrapped, argv, env)
    try:
        process = await _spawn_backend_process(
            wrapped,
            sandboxed=sandboxed,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=cwd or None,
            env=env,
            start_new_session=True,
            # Windows starts a command line, which needs the stream limit.
            limit=READ_BUFFER_LIMIT_BYTES,
        )
        finished = False
        # One deadline for the whole run: reading stdout and waiting for the exit.
        deadline = asyncio.get_running_loop().time() + HELPER_TIMEOUT_SECS
        try:
            out = await asyncio.wait_for(_read_capped(process), HELPER_TIMEOUT_SECS)
            if len(out) > MAX_HELPER_OUTPUT_BYTES:
                return None  # oversize: no bearer (the finally below stops it)
            left = max(0.0, deadline - asyncio.get_running_loop().time())
            await asyncio.wait_for(process.wait(), left)
            finished = True
        except asyncio.TimeoutError:
            raise HelperFailed("the headersHelper did not finish in time") from None
        finally:
            await _stop_helper(process, finished=finished)
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)
    if process.returncode != 0:
        raise HelperFailed(f"the headersHelper exited with status {process.returncode}")
    if not out or len(out) > MAX_HELPER_OUTPUT_BYTES:
        return None
    try:
        doc = json.loads(out)
    except (ValueError, UnicodeDecodeError, RecursionError):  # deep nesting is no answer
        return None
    if not isinstance(doc, dict):
        return None
    for name, value in doc.items():
        if isinstance(name, str) and name.lower() == "authorization" and isinstance(value, str):
            scheme, _, token = value.strip().partition(" ")
            token = token.strip()
            if scheme.lower() == "bearer" and token and not any(c in token for c in "\r\n "):
                return Minted(token)
    return None


async def _stop_helper(process: "asyncio.subprocess.Process", *, finished: bool) -> None:
    """End the helper with its whole process group (it was started in a session of
    its own, so a pipeline's children go too), then wait a bounded time.

    A helper that *finished* (exited and closed its stdout) is left alone: its
    group may be gone and its id reused. One that timed out, overflowed or was
    cancelled is stopped even when its own process exited, since a child still
    holding stdout keeps the group, and so its id, alive.
    """
    from kiro_crew import platform_compat

    if finished and process.returncode is not None:
        return
    try:
        if platform_compat.IS_WINDOWS:
            # shortcut: taskkill /T reaches the children only while the helper
            # itself runs (the hung-CLI case); give helpers a job object if one
            # that exits first while its child hangs turns up.
            await platform_compat.kill_process_tree_async(process.pid, platform_compat.SIGKILL)
        else:
            platform_compat.kill_process_group(process.pid, platform_compat.SIGKILL)
    except (OSError, ValueError):  # the group emptied, or is not ours to signal
        pass
    try:
        await asyncio.wait_for(process.wait(), HELPER_STOP_SECS)
    except asyncio.TimeoutError:
        pass


def helper_provider(
    url: str, argv: tuple[str, ...], *, server: str = "", cwd: str = ""
) -> SignInProvider:
    """The in-tree provider: a url entry's own ``headersHelper``, run as :func:`run_helper`."""
    import hashlib

    digest = hashlib.sha256("\x00".join(argv).encode("utf-8", "surrogateescape")).hexdigest()[:12]

    async def mint() -> Optional[Minted]:
        return await run_helper(url, argv, server=server, cwd=cwd)

    return SignInProvider(f"headers-helper:{digest}", mint)


def url_key(url: str) -> str:
    """The endpoint a bearer is bound to: scheme and host lowercased, the rest
    (port, path, query) exactly as written, so a different endpoint never matches."""
    from urllib.parse import urlsplit, urlunsplit

    text = url.strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        return text
    return urlunsplit(parts._replace(scheme=parts.scheme.lower(), netloc=parts.netloc.lower()))


def same_endpoint(a: str, b: str) -> bool:
    """Whether two urls name one endpoint (:func:`url_key`)."""
    return url_key(a) == url_key(b)


def provider_for(url: str) -> Optional[SignInProvider]:
    """The edition's provider for *url*'s exact endpoint, ``None`` when none serves it.

    A lookup that fails raises: the caller tells it apart from "no provider".
    """
    from kiro_crew.platform.context import current_context

    if not isinstance(url, str) or not url:
        return None
    found = current_context().remote_sign_in.provider_for(url)
    return found if isinstance(found, SignInProvider) else None

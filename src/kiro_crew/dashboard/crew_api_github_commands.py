"""``POST /v1/crew/github/commands/{command_id}``: the gateway runs a ``gh`` command for an installed App.

The App is the one whose grant the credential belongs to: a grant of kind ``installed``
(:mod:`kiro_crew.dashboard.local_authorization_installed`), whose App name token auth
read from the grant's record (``LocalCredential.app``), never from the token or the
``client_id`` a program chose. Any other caller is refused: a credential of another
kind is 403 ``entitlement_required`` naming ``github.run``, and a first-party session,
which has no App, is 404. Everything sits behind the ``installed_app_crew_api`` feature
preview: while it is off the handler answers 404 and reads nothing.

Token auth has already judged the credential's scope ``github:run`` and its entitlement
``github.run``, both of which only an installed App's grant can hold. The handler judges
it again with ``require_scope``, reads the body, judges the credential once more (the
client paces the body read, so the App may have been turned off meanwhile), and then
calls ``ctx.github_cli``'s own code (:class:`kiro_crew.apps.github_cli_sdk.GithubCliSDK`)
held to the one command the path names. That code reads the manifest, the owner's
enable and the approved commands again, matches the argv, checks the host and, for a
pull request write, the App's branch prefix, runs ``gh`` through the one spawn
chokepoint, and audits every refusal and every run with the source ``crew_api``.

The answer carries the exit code and the redacted output, each stream cut to
:data:`MAX_STREAM_BYTES` after redaction, never a token. Once ``gh`` may have started,
the answer is 200 even when it did not finish (``error`` says why): a write may have
reached GitHub, and a client that retries a 5xx on its own would send it again.
``Idempotency-Key`` is not read.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_errors import (
    CREW_API_VERSION,
    REQUEST_ID_HEADER,
    VERSION_HEADER,
    contract_error,
    request_id_for,
)

logger = logging.getLogger(__name__)

PATH: Final = "/v1/crew/github/commands/{command_id}"
#: The pattern the route registers: a command id holds ``/``, sent as ``%2F``.
ROUTE_PATTERN: Final = "/v1/crew/github/commands/{command_id:.+}"
ROUTE_KEY: Final = ("POST", PATH)
#: The route's action name in ``route_access`` and on its audit rows.
OPERATION: Final = "crew_api.github.commands.run"
SCOPE: Final = "github:run"
ENTITLEMENT: Final = "github.run"
#: The 403 code for a command this App may not run now; ``reason`` says why.
COMMAND_REFUSED: Final = "command_refused"
#: The most of one output stream the answer carries, in UTF-8 bytes, after redaction.
#: Proposed: the SDK's own stdin bound (``github_cli_sdk.MAX_INPUT_BYTES``).
MAX_STREAM_BYTES: Final = 1024 * 1024
#: The largest body read. Proposed: the SDK's bounds added up, its stdin (1 MiB) and
#: ``MAX_ARGS`` arguments of ``MAX_ARG_CHARS`` (64 x 64 KiB), rounded up.
BODY_MAX: Final = 5 * 1024 * 1024
DEFAULT_TIMEOUT_SECS: Final = 45.0
_FIELDS: Final = frozenset({"args", "input", "host", "timeout_seconds"})


class _BadRequest(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _audit(request: web.Request, error: str) -> None:
    """The denial row of a caller refused here; token auth audits an app credential's
    own decision, and the gh code audits the command."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=str(request.get("user") or "unknown"),
            operation=OPERATION,
            outcome="denied",
            source="crew-api",
            resources=PATH,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the audit row must never change the outcome
        logger.warning("No audit row written for a refused %s", OPERATION)


def _not_installed(request: web.Request, request_id: str) -> web.Response:
    """The 403 of a credential that is not an installed App's: only such a grant holds
    the entitlement."""
    _audit(request, "not_installed")
    return contract_error(
        403,
        "entitlement_required",
        f"needs {ENTITLEMENT}",
        request_id,
        extra={"entitlement": ENTITLEMENT},
    )


def _utf8(value: object) -> bool:
    """Whether *value* is a string that encodes to UTF-8; JSON lets a lone surrogate in."""
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _fields(raw: bytes) -> dict[str, Any]:
    """The body's fields, each checked for type and range before any use, or 400."""
    from kiro_crew.apps import github_cli_commands as commands
    from kiro_crew.apps.github_cli_sdk import MAX_INPUT_BYTES

    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:  # nested too deep
        raise _BadRequest(400, "invalid_request", "the body must be a JSON object") from exc
    if not isinstance(body, dict):
        raise _BadRequest(400, "invalid_request", "the body must be a JSON object")
    extra = sorted(set(body) - _FIELDS)
    if extra:
        raise _BadRequest(400, "unsupported_parameter", f"{extra[0]} is not supported")
    if "args" not in body:
        raise _BadRequest(400, "invalid_request", "args is required")
    args = body["args"]
    if (
        not isinstance(args, list)
        or not 0 < len(args) <= commands.MAX_ARGS
        or not all(_utf8(a) and "\x00" not in a and len(a) <= commands.MAX_ARG_CHARS for a in args)
    ):
        raise _BadRequest(400, "invalid_request", "args must be a list of strings")
    input_text = body.get("input")
    if input_text is not None and (
        not _utf8(input_text) or len(input_text.encode("utf-8")) > MAX_INPUT_BYTES
    ):
        raise _BadRequest(400, "invalid_request", "input must be a string within its size")
    timeout = body.get("timeout_seconds", DEFAULT_TIMEOUT_SECS)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise _BadRequest(400, "invalid_request", "timeout_seconds must be a number")
    try:
        timeout = float(timeout)
    except OverflowError as exc:  # an integer too large for a float
        raise _BadRequest(400, "invalid_request", "timeout_seconds is out of range") from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise _BadRequest(400, "invalid_request", "timeout_seconds must be positive")
    host = body.get("host", "")
    if not _utf8(host) or not host.isascii():
        raise _BadRequest(400, "invalid_request", "host must be an ASCII string")
    return {
        "args": args,
        "input_text": input_text,
        "pin_host": host,
        "timeout": timeout,
    }


async def _read_body(request: web.Request) -> dict[str, Any]:
    length = request.content_length
    if length is None:
        raise _BadRequest(400, "invalid_request", "the body must carry its length")
    if length > BODY_MAX:
        raise _BadRequest(413, "payload_too_large", "the body is too large")
    raw = await request.read()
    if len(raw) > BODY_MAX:
        raise _BadRequest(413, "payload_too_large", "the body is too large")
    return _fields(raw)


def _cut(text: str) -> tuple[str, bool]:
    """*text* cut to :data:`MAX_STREAM_BYTES` on a character boundary, and whether it was."""
    data = text.encode("utf-8")
    if len(data) <= MAX_STREAM_BYTES:
        return text, False
    return data[:MAX_STREAM_BYTES].decode("utf-8", errors="ignore"), True


def _answer_result(result: Any, command_id: str, request_id: str) -> web.Response:
    from kiro_crew.apps import github_cli_sdk as sdk

    if result.refused == sdk.INVALID_ARGUMENTS:
        return contract_error(
            400, "invalid_request", f"the arguments are not the command {command_id}", request_id
        )
    if result.refused:
        return contract_error(
            403,
            COMMAND_REFUSED,
            "this App may not run this command now",
            request_id,
            extra={"reason": result.refused},
        )
    if result.error in (sdk.GH_UNAVAILABLE, sdk.AUDIT_UNAVAILABLE):
        # Nothing ran: the gateway cannot run gh now, so a retry is harmless.
        return contract_error(
            503, "instance_unavailable", "the gateway cannot run gh now", request_id
        )
    stdout, cut_out = _cut(result.stdout)
    stderr, cut_err = _cut(result.stderr)
    return web.json_response(
        {
            "object": "crew.github.command_result",
            "command_id": command_id,
            "exit_code": None if result.error else result.returncode,
            "stdout": stdout,
            "stderr": stderr,
            "truncated": cut_out or cut_err,
            "error": result.error or None,
        }
    )


async def _answer(request: web.Request, request_id: str) -> web.Response:
    from kiro_crew import edition_locks
    from kiro_crew.apps.crew_api_grant import PREVIEW_NAME
    from kiro_crew.apps.github_cli_commands import COMMANDS
    from kiro_crew.apps.github_cli_sdk import GithubCliSDK
    from kiro_crew.dashboard.crew_api_auth import app_owner_only_routes, recheck_app_credential
    from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, require_scope
    from kiro_crew.dashboard.local_authorization import KIND_INSTALLED

    if not edition_locks.preview_on(PREVIEW_NAME):
        _audit(request, "preview_off")
        return contract_error(404, "not_found", "not found", request_id)
    # With this route's own key: an app credential is judged by its row again.
    if (denied := require_scope(request, ROUTE_KEY, app_owner_only_routes())) is not None:
        _audit(request, "scope")
        return denied
    credential = request.get(CREDENTIAL_KEY)
    if credential is None:
        # A first-party session: no App, so no command of an App.
        _audit(request, "no_app")
        return contract_error(404, "not_found", "not found", request_id)
    if credential.kind != KIND_INSTALLED or not credential.app:
        return _not_installed(request, request_id)
    command_id = request.match_info.get("command_id", "")
    if command_id not in COMMANDS:
        return contract_error(404, "not_found", "no such command", request_id)
    try:
        fields = await _read_body(request)
    except _BadRequest as bad:
        _audit(request, bad.code)
        return contract_error(bad.status, bad.code, bad.message, request_id)
    # The body read is paced by the client: the App may have been turned off, or lost
    # the scope or entitlement, meanwhile. Judge the credential as it is now.
    if (refused := await recheck_app_credential(request)) is not None:
        return refused
    fresh = request[CREDENTIAL_KEY]
    if fresh.grant_id != credential.grant_id:
        return contract_error(401, "invalid_token", "The access token is not valid.", request_id)
    if fresh.kind != KIND_INSTALLED or fresh.app != credential.app:
        return _not_installed(request, request_id)
    runner = GithubCliSDK(fresh.app, audit_source="crew_api")
    result = await asyncio.to_thread(lambda: runner.run(command_id=command_id, **fields))
    return _answer_result(result, command_id, request_id)


async def api_github_command(request: web.Request) -> web.Response:
    """Run one approved ``gh`` command for the installed App the credential belongs to."""
    request_id = request_id_for(request)
    response = await _answer(request, request_id)
    response.headers[REQUEST_ID_HEADER] = request_id
    response.headers[VERSION_HEADER] = CREW_API_VERSION
    return response


__all__ = [
    "BODY_MAX",
    "COMMAND_REFUSED",
    "ENTITLEMENT",
    "MAX_STREAM_BYTES",
    "OPERATION",
    "PATH",
    "ROUTE_KEY",
    "ROUTE_PATTERN",
    "SCOPE",
    "api_github_command",
]

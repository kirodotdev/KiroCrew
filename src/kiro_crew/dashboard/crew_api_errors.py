"""The Crew API's error body, request id and version header, for every ``/v1/`` answer.

A leaf module with no dashboard imports, so token auth can answer a ``/v1/`` refusal
in the same shape as an Owner route does without loading the handlers. The one
exception is ``/v1/chat/completions``, which is frozen and keeps its own refusal.

The error body is ``{"error": {"type", "code", "message", "param", "request_id"}}``.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping

from aiohttp import web

CREW_API_PATH_PREFIX = "/v1/"
# Frozen: its callers read the refusal it has always given, so it stays outside the
# contract. Matched exactly, the way token auth matches its internal paths.
_FROZEN_PATHS = frozenset({"/v1/chat/completions"})
# Owner routes refuse every app token, so token auth labels an app-scope refusal
# here ``owner_only``, the code the route itself gives.
OWNER_PATH_PREFIX = "/v1/crew/owner"

# shortcut: one fixed server version, and the request's own Crew-API-Version header is
# not read yet. Upgrade when the minor-version format is settled and a second minor
# version exists to negotiate between.
CREW_API_VERSION = "1.0"
VERSION_HEADER = "Crew-API-Version"
REQUEST_ID_HEADER = "X-Request-Id"

_REQUEST_ID_RE = re.compile(r"^req_[A-Za-z0-9_-]{1,64}$")

#: Ends the message of every 401: where a caller on this machine gets a credential.
#: One fixed sentence, the same for every caller, naming no port and no value.
CREDENTIAL_HINT = "On this machine, `kirocrew token --bearer` prints a credential for the owner."

# shortcut: only the statuses a route answers today (401, 403, 404, 409, 410, 429; 5xx is
# handled below). Any other status gets ``invalid_request_error`` / ``invalid_request``.
# Add a row with the first endpoint that can answer that status.
_ERROR_TYPES = {
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    409: "conflict_error",
    410: "resync_required_error",
    429: "rate_limit_error",
}
# A code whose type is its own, whatever its status says: 422 is shared with
# ``idempotency_key_reused``, an ``invalid_request_error``.
_CODE_TYPES = {"capability_unavailable": "capability_error"}
_REQUEST_ID_KEY = "crew_api_request_id"
# The code an error gets when the handler's body names none.
_DEFAULT_CODES = {
    401: "invalid_token",
    403: "owner_only",
    # A wrapped ``/api/*`` handler's flat 404 names no code (an artifact's twins).
    404: "not_found",
}


#: Routes whose middleware refusals (the LTS gate, the Bot prune gate) answer in the
#: contract shape too. Other routes keep the shape those gates give them today.
CONTRACT_REFUSAL_PREFIXES = (
    "/v1/crew/owner/cards",
    "/v1/crew/chats",
    "/v1/crew/inbound-webhooks",
)
#: The same for the one-Bot routes ``/v1/crew/owner/bots/{slug}``, its ``/avatar``, ``/wake`` and
#: ``/mcp-servers``, matched whole: the Bot's other routes, such as ``/goals``, keep their shape.
_CONTRACT_REFUSAL_PATHS = re.compile(
    r"/v1/crew/owner/bots/[^/]+(?:/avatar|/wake|/mcp-servers(?:/[^/]+)?)?"
)


def answers_refusals_in_contract_shape(path: str) -> bool:
    """Whether a gate's refusal of *path* is written as a contract error.

    *path* is the path as sent, not decoded: a server name such as ``npm:@a/b`` is sent
    as ``npm:@a%2Fb`` and stays one segment.
    """
    return _CONTRACT_REFUSAL_PATHS.fullmatch(path) is not None or any(
        path == p or path.startswith(p + "/") for p in CONTRACT_REFUSAL_PREFIXES
    )


def is_crew_api_path(path: str) -> bool:
    """Whether *path* is answered under the Crew API's contract."""
    return path.startswith(CREW_API_PATH_PREFIX) and path not in _FROZEN_PATHS


def is_owner_path(path: str) -> bool:
    """Whether *path* is an Owner route, which no app token may call."""
    return path.startswith(OWNER_PATH_PREFIX + "/")


def request_id_for(request: web.Request) -> str:
    """The caller's ``req_``-shaped ``X-Request-Id``, else one made for this request.

    A made id is kept on the request, so a handler and the gate around it name the
    same one.
    """
    supplied = request.headers.get(REQUEST_ID_HEADER, "")
    if _REQUEST_ID_RE.fullmatch(supplied):
        return supplied
    made = request.get(_REQUEST_ID_KEY)
    if not isinstance(made, str):
        made = request[_REQUEST_ID_KEY] = "req_" + uuid.uuid4().hex
    return made


def error_type(status: int, code: str = "") -> str:
    if code in _CODE_TYPES:
        return _CODE_TYPES[code]
    if status >= 500:
        return "server_error"
    return _ERROR_TYPES.get(status, "invalid_request_error")


def default_code(status: int) -> str:
    if status >= 500:
        return "internal_error"
    return _DEFAULT_CODES.get(status, "invalid_request")


def contract_error(
    status: int,
    code: str,
    message: str,
    request_id: str,
    headers: dict[str, str] | None = None,
    extra: Mapping[str, str | int] | None = None,
) -> web.Response:
    """A Crew API error response, with its request id and version headers set.

    *extra* holds the fields the contract adds to one code's body, such as
    ``entitlement`` on ``entitlement_required`` and the two ``seq`` numbers on
    ``resync_required``. It never replaces a fixed field.
    """
    if status == 401:
        message = f"{message} {CREDENTIAL_HINT}".strip()
    body = {
        "error": {
            **(extra or {}),
            "type": error_type(status, code),
            "code": code,
            "message": message,
            "param": None,
            "request_id": request_id,
        }
    }
    # The code is at ``error.code``. The error-code ratchet
    # (test_error_code_contract.py) reads only a top-level ``code`` on a
    # ``json_response``, so this sink is outside it;
    # test_crew_api_owner.py pins the code on every error instead.
    response = web.Response(
        text=json.dumps(body),
        status=status,
        content_type="application/json",
        headers=headers,
    )
    if status == 401:
        # RFC 9110 requires a challenge on a 401. Never ``Basic``: a browser answers
        # that scheme with its own login dialog.
        response.headers["WWW-Authenticate"] = 'Bearer error="invalid_token"'
    response.headers[REQUEST_ID_HEADER] = request_id
    response.headers[VERSION_HEADER] = CREW_API_VERSION
    return response


def method_not_supported(request: web.Request, allowed: str) -> web.Response:
    """The contract's answer to a method a routed Crew API path does not serve.

    *allowed* is the router's own ``Allow`` value, which RFC 9110 requires on a 405.
    """
    return contract_error(
        405,
        "method_not_supported",
        "A method this API does not support.",
        request_id_for(request),
        headers={"Allow": allowed},
    )

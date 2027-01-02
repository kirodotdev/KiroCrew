"""Test connection and Fetch models for one Strands provider entry.

``POST /api/strands-providers/test``: Settings > Agent Harness > Strands > Your
providers sends one small request with a test tool to a saved entry's base URL, on
the entry's own wire and with its first model, so a wrong key, a model-id typo, the
wrong wire or a rejected field shows up before a chat hits it
(``docs/request-for-change/rfc-strands-user-providers.md``, "Presets").

``POST /api/strands-providers/models``: the same card asks the entry's base URL for
its model list (``GET /models``, or ``/v1/models`` on the Anthropic wire) and puts
the ids in the entry's models list for the owner to save. Only ids that pass an
allowlist of model-id characters come back.

Both are owner-only: they spend the owner's key on a host the owner chose. The entry is read
from the saved config by id, never from the request body, so the request cannot
name a host or a key. The base URL rules run first (``https``, or ``http`` to this
machine); redirects are never followed, the whole exchange is bounded by
:data:`_TIMEOUT_S`, and the answer is a reason code, the vendor's status and at most
the name of a request field this module itself sent, or the allowlisted model ids
-- never the vendor's body, which may echo the key or the prompt.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import aiohttp
from aiohttp import web

from kiro_crew.agent_sdk.drivers.acp import strands_provider_request_shape
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections_agent_env import _is_loopback_host
from kiro_crew.config.strands_providers import _MODEL_RE as _MODEL_ID_RE
from kiro_crew.config.strands_providers import (
    strands_provider_entry,
    strands_provider_entry_issue,
)
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

logger = logging.getLogger(__name__)

_OPERATION = "strands_provider_test"
_TIMEOUT_S = 10.0
#: The most of a vendor reply this module reads: enough for a tool call or an error.
_MAX_BODY_BYTES = 64 * 1024
_TEST_PROMPT = "This is a connection test. Call the ping tool once."
_TOOL_NAME = "ping"
_TOOL_DESCRIPTION = "Answers a connection test. Takes no arguments."
_EMPTY_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}


def _request_for(
    entry: dict[str, Any], key: str, shape: dict[str, Any]
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """``(url, headers, body)`` of the test request on *entry*'s wire."""
    base = entry["base_url"].rstrip("/")
    model = entry["models"][0]
    wire = entry["wire"]
    # The entry's own extra headers first: their names never collide with the ones
    # set below, which the entry rules reserve.
    extra: dict[str, str] = dict(shape.get("headers") or {})
    if wire == "anthropic":
        headers = {**extra, "anthropic-version": "2023-06-01"}
        if key:
            if shape.get("bearer"):
                headers["Authorization"] = f"Bearer {key}"
            else:
                headers["x-api-key"] = key
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": 256,
            "messages": [{"role": "user", "content": _TEST_PROMPT}],
            "tools": [
                {
                    "name": _TOOL_NAME,
                    "description": _TOOL_DESCRIPTION,
                    "input_schema": _EMPTY_SCHEMA,
                }
            ],
        }
        # The gate's own rule (``_anthropic_build``): a trailing ``/v1`` is dropped,
        # because the SDK adds ``/v1/messages`` itself.
        if base.endswith("/v1"):
            base = base[: -len("/v1")]
        return f"{base}/v1/messages", headers, body
    headers = {**extra, **({"Authorization": f"Bearer {key}"} if key else {})}
    if wire == "openai-chat":
        # No max_tokens: the chat session sends none, and newer OpenAI models refuse
        # it (they take only max_completion_tokens), which would fail a good entry.
        body = {
            "model": model,
            "messages": [{"role": "user", "content": _TEST_PROMPT}],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": _TOOL_NAME,
                        "description": _TOOL_DESCRIPTION,
                        "parameters": _EMPTY_SCHEMA,
                    },
                }
            ],
        }
        if shape.get("chat_thinking"):
            body["thinking"] = shape["chat_thinking"]
        return f"{base}/chat/completions", headers, body
    body = {
        "model": model,
        "input": _TEST_PROMPT,
        "store": False,
        "max_output_tokens": 256,
        "tools": [
            {
                "type": "function",
                "name": _TOOL_NAME,
                "description": _TOOL_DESCRIPTION,
                "parameters": _EMPTY_SCHEMA,
            }
        ],
    }
    for dropped in shape.get("responses_drop", []):
        body.pop(dropped, None)
    return f"{base}/responses", headers, body


def _called_tool(wire: str, reply: object) -> bool:
    """Whether a 2xx *reply* on *wire* holds a call of the test tool."""
    if not isinstance(reply, dict):
        return False
    if wire == "anthropic":
        items = reply.get("content")
        return isinstance(items, list) and any(
            isinstance(i, dict) and i.get("type") == "tool_use" for i in items
        )
    if wire == "openai-chat":
        choices = reply.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return False
        message = choices[0].get("message")
        return isinstance(message, dict) and bool(message.get("tool_calls"))
    items = reply.get("output")
    return isinstance(items, list) and any(
        isinstance(i, dict) and i.get("type") == "function_call" for i in items
    )


_MODEL_WORDS = (
    "model_not_found",
    "model not found",
    "does not exist",
    "no such model",
    "unknown model",
    "invalid model",
)
_FIELD_WORDS = (
    "unsupported parameter",
    "unknown parameter",
    "unrecognized",
    "not supported",
    "extra inputs",
    "unexpected",
)


def strands_test_verdict(wire: str, status: int, text: str, sent: dict[str, Any]) -> dict[str, Any]:
    """The answer for a vendor reply: a code and status, never the reply itself.

    *sent* is the request body this module sent; only one of ITS field names may be
    returned, so nothing of the vendor's text reaches the caller.
    """
    if 300 <= status < 400:
        return {"ok": False, "code": "redirect", "status": status}
    if 200 <= status < 300:
        try:
            reply = json.loads(text)
        except ValueError:
            reply = None
        if _called_tool(wire, reply):
            return {"ok": True, "status": status}
        return {"ok": False, "code": "no_tool_call", "status": status}
    lowered = text.lower()
    if status in (401, 403):
        return {"ok": False, "code": "auth", "status": status}
    if status in (400, 404, 422) and "model" in lowered and any(w in lowered for w in _MODEL_WORDS):
        return {"ok": False, "code": "model_not_found", "status": status}
    if status in (400, 422) and any(w in lowered for w in _FIELD_WORDS):
        for field in sent:
            if field not in ("model", "messages", "input") and field in lowered:
                return {"ok": False, "code": "field_rejected", "status": status, "field": field}
    return {"ok": False, "code": "vendor_error", "status": status}


async def _exchange(
    url: str, headers: dict[str, str], body: dict[str, Any] | None, cap: int
) -> tuple[int, str] | dict[str, Any]:
    """``(status, text)`` of one request to *url*, or the failure's answer.

    A ``POST`` of *body*, or a ``GET`` when *body* is ``None``. At most *cap* bytes of
    the reply are read; redirects are never followed.
    """
    from urllib.parse import urlsplit

    from kiro_crew.http_proxy import ProxyUnavailable, resolve_proxy

    # trust_env stays False, so aiohttp never reads ~/.netrc and adds a login to a
    # vendor request. A server on this machine is reached directly; any other host
    # takes the env proxy chosen explicitly, which is how CN users reach global vendors.
    loopback = _is_loopback_host(urlsplit(url).hostname or "")
    try:
        proxy = None if loopback else resolve_proxy(url)
    except ProxyUnavailable:
        return {"ok": False, "code": "unreachable"}
    timeout = aiohttp.ClientTimeout(total=_TIMEOUT_S)
    try:
        # No decompression: the cap counts the bytes that arrive, so a small
        # compressed reply cannot expand past it in the gateway's buffer.
        headers = {**headers, "Accept-Encoding": "identity"}
        async with aiohttp.ClientSession(
            timeout=timeout, trust_env=False, auto_decompress=False
        ) as client:
            if body is None:
                call = client.get(url, headers=headers, allow_redirects=False, proxy=proxy)
            else:
                call = client.post(
                    url, json=body, headers=headers, allow_redirects=False, proxy=proxy
                )
            async with call as resp:
                # Until EOF or the cap: one read returns only what has arrived.
                raw = bytearray()
                while len(raw) < cap:
                    chunk = await resp.content.read(cap - len(raw))
                    if not chunk:
                        break
                    raw += chunk
                return resp.status, bytes(raw).decode("utf-8", errors="replace")
    except asyncio.TimeoutError:
        return {"ok": False, "code": "timeout"}
    except aiohttp.ClientError:
        return {"ok": False, "code": "unreachable"}


async def _send(
    entry: dict[str, Any], url: str, headers: dict[str, str], body: dict[str, Any]
) -> dict[str, Any]:
    answer = await _exchange(url, headers, body, _MAX_BODY_BYTES)
    if isinstance(answer, dict):
        return answer
    status, text = answer
    return strands_test_verdict(entry["wire"], status, text, body)


def _load_entry(entry_id: str) -> dict[str, Any] | None:
    return strands_provider_entry(KiroCrewConfig.load().agent.strands_providers, entry_id)


async def _checked_entry(
    request: web.Request, operation: str, action: str, unsupported: str, *, needs_model: bool
) -> web.Response | tuple[str, dict[str, Any], dict[str, Any], str]:
    """The saved entry the request names, its request shape and its key; or the refusal.

    Owner-only. The entry comes from the saved config by id; its base URL rules run
    before anything else is checked, and the key is read from the vault last.
    """
    denial = await require_owner_dashboard_request(request, operation)
    if denial is not None:
        return denial
    try:
        payload = await request.json()
    except (ValueError, UnicodeDecodeError):
        payload = None
    entry_id = payload.get("id") if isinstance(payload, dict) else None
    if not isinstance(entry_id, str) or not entry_id:
        return web.json_response(
            {"error": f"name the provider to {action}", "code": "invalid_body"}, status=400
        )
    entry = await asyncio.to_thread(_load_entry, entry_id)
    if entry is None:
        return web.json_response({"ok": False, "code": "unknown_entry"})
    if entry["wire"] not in ("openai-responses", "openai-chat", "anthropic"):
        return web.json_response(
            {"error": unsupported, "code": "unsupported_wire"},
            status=400,
        )
    issue = strands_provider_entry_issue(entry)
    if issue:
        # The base URL rules come first; any other refusal names the field only.
        code = "url_refused" if "base URL" in issue else "invalid_entry"
        if code == "url_refused":
            return web.json_response({"ok": False, "code": code})
        return web.json_response({"error": f"this provider {issue}", "code": code}, status=400)
    if needs_model and not entry["models"]:
        return web.json_response(
            {"error": "list a model for this provider first", "code": "no_model"}, status=400
        )
    try:
        shape, key = await asyncio.to_thread(strands_provider_request_shape, entry)
    except ValueError as exc:
        # A header's value, not the key: the remedy names a different field.
        code = "header_unusable" if type(exc).__name__ == "StrandsHeaderUnusable" else "no_key"
        return web.json_response({"ok": False, "code": code})
    return entry_id, entry, shape, key


async def api_strands_provider_test(request: web.Request) -> web.Response:
    """POST /api/strands-providers/test -- ``{"id": <entry id>}``; owner-only."""
    checked = await _checked_entry(
        request,
        _OPERATION,
        "test",
        "Test connection covers the wires with a base URL; start a chat to check this one",
        needs_model=True,
    )
    if isinstance(checked, web.Response):
        return checked
    entry_id, entry, shape, key = checked
    url, headers, body = _request_for(entry, key, shape)
    key = ""
    verdict = await _send(entry, url, headers, body)
    headers.clear()
    shape.get("headers", {}).clear()
    logger.info("strands provider test: entry=%r code=%s", entry_id, verdict.get("code", "ok"))
    return web.json_response(verdict)


_MODELS_OPERATION = "strands_provider_models"
#: A vendor's whole model list; OpenRouter's runs to several hundred KiB.
_MAX_MODELS_BYTES = 2 * 1024 * 1024
#: The most ids one answer carries. More than a saved entry holds, so the card
#: can tell the owner that the vendor listed more than fit.
_MAX_MODELS = 500


def _models_request_for(
    entry: dict[str, Any], key: str, shape: dict[str, Any]
) -> tuple[str, dict[str, str]]:
    """``(url, headers)`` of the model-list request on *entry*'s wire."""
    base = entry["base_url"].rstrip("/")
    # The entry's own extra headers go on this request too, as on the test one.
    extra: dict[str, str] = dict(shape.get("headers") or {})
    if entry["wire"] == "anthropic":
        headers = {**extra, "anthropic-version": "2023-06-01"}
        if key:
            if shape.get("bearer"):
                headers["Authorization"] = f"Bearer {key}"
            else:
                headers["x-api-key"] = key
        if base.endswith("/v1"):
            base = base[: -len("/v1")]
        # The Anthropic list pages at 20 by default; 1000 is its own maximum.
        return f"{base}/v1/models?limit=1000", headers
    return f"{base}/models", {**extra, **({"Authorization": f"Bearer {key}"} if key else {})}


def strands_models_verdict(
    status: int, text: str, key: str, header_values: tuple[str, ...] = ()
) -> dict[str, Any]:
    """The answer for a model-list reply: model ids that pass the allowlist, or a code.

    Both the OpenAI and the Anthropic list answer ``{"data": [{"id": ...}, ...]}``.
    An id is kept only when it passes the rule Save applies to a model id
    (``config/strands_providers.py``) and holds neither a non-empty *key* nor any
    non-empty one of *header_values* (the entry's secret header values),
    so nothing else of the vendor's text reaches the caller; duplicates are dropped
    and the list stops at :data:`_MAX_MODELS`.
    """
    if 300 <= status < 400:
        return {"ok": False, "code": "redirect", "status": status}
    if status in (401, 403):
        return {"ok": False, "code": "auth", "status": status}
    if status in (404, 405):
        return {"ok": False, "code": "not_listed", "status": status}
    if not 200 <= status < 300:
        return {"ok": False, "code": "vendor_error", "status": status}
    try:
        reply = json.loads(text)
    except (ValueError, RecursionError):
        # A body nested past the decoder's limit is not a model list either.
        reply = None
    data = reply.get("data") if isinstance(reply, dict) else None
    if not isinstance(data, list):
        return {"ok": False, "code": "bad_reply", "status": status}
    # Every vault value is a secret whatever its length: a short placeholder key
    # costs at most the ids that contain it, which the owner can still type in.
    secrets = [s for s in (key, *header_values) if s]
    models: list[str] = []
    for item in data:
        model = item.get("id") if isinstance(item, dict) else None
        if not isinstance(model, str) or not _MODEL_ID_RE.fullmatch(model):
            continue
        if any(secret in model for secret in secrets) or model in models:
            continue
        models.append(model)
        if len(models) == _MAX_MODELS:
            break
    if not models:
        return {"ok": False, "code": "no_models", "status": status}
    return {"ok": True, "status": status, "models": models}


async def api_strands_provider_models(request: web.Request) -> web.Response:
    """POST /api/strands-providers/models -- ``{"id": <entry id>}``; owner-only.

    Asks the saved entry's base URL for its model list, under the rules Test
    connection keeps. The answer is the ids for the card to put in the entry's
    models list; nothing is saved here.
    """
    checked = await _checked_entry(
        request,
        _MODELS_OPERATION,
        "list models for",
        "Fetch models covers the wires with a base URL; type this one's model ids in",
        needs_model=False,
    )
    if isinstance(checked, web.Response):
        return checked
    entry_id, entry, shape, key = checked
    url, headers = _models_request_for(entry, key, shape)
    answer = await _exchange(url, headers, None, _MAX_MODELS_BYTES)
    headers.clear()
    extra = shape.get("headers", {})
    if isinstance(answer, dict):
        verdict = answer
    else:
        verdict = strands_models_verdict(*answer, key, tuple(extra.values()))
    key = ""
    extra.clear()
    logger.info(
        "strands provider models: entry=%r code=%s count=%d",
        entry_id,
        verdict.get("code", "ok"),
        len(verdict.get("models", [])),
    )
    return web.json_response(verdict)

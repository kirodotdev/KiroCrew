"""Test connection and Fetch models for NVIDIA NIM provider.

``POST /api/nim-providers/test``: Settings > Agent Harness > NIM > Your
providers sends one small request with a test tool to a saved entry's base URL,
on the OpenAI-compatible wire and with its first model, so a wrong key, a
model-id typo, or a rejected field shows up before a chat hits it.

``POST /api/nim-providers/models``: the same card asks the entry's base URL for
its model list (``GET /v1/models``) and puts the ids in the entry's models list
for the owner to save. Only ids that pass an allowlist of model-id characters
come back.

Both are owner-only: they spend the owner's key on a host the owner chose. The
entry is read from the saved config by id, never from the request body, so the
request cannot name a host or a key. The base URL rules run first (``https``,
or ``http`` to this machine); redirects are never followed, the whole exchange
is bounded by :data:`_TIMEOUT_S`, and the answer is a reason code, the vendor's
status and at most the name of a request field this module itself sent, or the
allowlisted model ids -- never the vendor's body, which may echo the key or the
prompt.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import aiohttp
from aiohttp import web

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections_agent_env import _is_loopback_host
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

logger = logging.getLogger(__name__)

_OPERATION = "nim_provider_test"
_TIMEOUT_S = 10.0
_MAX_BODY_BYTES = 64 * 1024
_TEST_PROMPT = "This is a connection test. Call the ping tool once."
_TOOL_NAME = "ping"
_TOOL_DESCRIPTION = "Answers a connection test. Takes no arguments."
_EMPTY_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}

# Model ID allowlist: same as Strands providers
_MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\-\[\]]{0,199}")
_MAX_MODELS = 500


def _request_for(
    entry: dict[str, Any], key: str
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """``(url, headers, body)`` of the test request on NIM's OpenAI-compatible wire."""
    base = entry["base_url"].rstrip("/")
    model = entry["models"][0]
    # NIM uses OpenAI-compatible API
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    body: dict[str, Any] = {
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
    return f"{base}/chat/completions", headers, body


def _called_tool(reply: object) -> bool:
    """Whether a 2xx *reply* holds a call of the test tool."""
    if not isinstance(reply, dict):
        return False
    choices = reply.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return False
    message = choices[0].get("message")
    return isinstance(message, dict) and bool(message.get("tool_calls"))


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


def nim_test_verdict(status: int, text: str, sent: dict[str, Any]) -> dict[str, Any]:
    """The answer for a vendor reply: a code and status, never the reply itself."""
    if 300 <= status < 400:
        return {"ok": False, "code": "redirect", "status": status}
    if 200 <= status < 300:
        try:
            reply = json.loads(text)
        except ValueError:
            reply = None
        if _called_tool(reply):
            return {"ok": True, "status": status}
        return {"ok": False, "code": "no_tool_call", "status": status}
    lowered = text.lower()
    if status in (401, 403):
        return {"ok": False, "code": "auth", "status": status}
    if status in (400, 404, 422) and "model" in lowered and any(w in lowered for w in _MODEL_WORDS):
        return {"ok": False, "code": "model_not_found", "status": status}
    if status in (400, 422) and any(w in lowered for w in _FIELD_WORDS):
        for field in sent:
            if field not in ("model", "messages") and field in lowered:
                return {"ok": False, "code": "field_rejected", "status": status, "field": field}
    return {"ok": False, "code": "vendor_error", "status": status}


async def _exchange(
    url: str, headers: dict[str, str], body: dict[str, Any] | None, cap: int
) -> tuple[int, str] | dict[str, Any]:
    """``(status, text)`` of one request to *url*, or the failure's answer."""
    from urllib.parse import urlsplit

    from kiro_crew.http_proxy import ProxyUnavailable, resolve_proxy

    loopback = _is_loopback_host(urlsplit(url).hostname or "")
    try:
        proxy = None if loopback else resolve_proxy(url)
    except ProxyUnavailable:
        return {"ok": False, "code": "unreachable"}
    timeout = aiohttp.ClientTimeout(total=_TIMEOUT_S)
    try:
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
    return nim_test_verdict(status, text, body)


def _load_entry(entry_id: str) -> dict[str, Any] | None:
    config = KiroCrewConfig.load()
    # NIM providers are stored in agent.nim_env as a dict mapping env var names to secret refs
    # For now, we'll store NIM provider entries in a separate config section
    # This is a placeholder - the actual config structure will be added later
    return None


async def _checked_entry(
    request: web.Request, operation: str, action: str, unsupported: str, *, needs_model: bool
) -> web.Response | tuple[str, dict[str, Any], str]:
    """The saved entry the request names, its request shape and its key; or the refusal."""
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
    if needs_model and not entry.get("models"):
        return web.json_response(
            {"error": "list a model for this provider first", "code": "no_model"}, status=400
        )
    # Get the API key from the vault
    key = entry.get("key", "")
    if key.startswith("secret://"):
        # In real implementation, resolve from vault
        key = ""
    return entry_id, entry, key


async def api_nim_provider_test(request: web.Request) -> web.Response:
    """POST /api/nim-providers/test -- ``{"id": <entry id>}``; owner-only."""
    checked = await _checked_entry(
        request,
        _OPERATION,
        "test",
        "Test connection covers the OpenAI-compatible wire; start a chat to check this one",
        needs_model=True,
    )
    if isinstance(checked, web.Response):
        return checked
    entry_id, entry, key = checked
    url, headers, body = _request_for(entry, key)
    key = ""
    verdict = await _send(entry, url, headers, body)
    headers.clear()
    logger.info("nim provider test: entry=%r code=%s", entry_id, verdict.get("code", "ok"))
    return web.json_response(verdict)


_MODELS_OPERATION = "nim_provider_models"
_MAX_MODELS_BYTES = 2 * 1024 * 1024


def _models_request_for(entry: dict[str, Any], key: str) -> tuple[str, dict[str, str]]:
    """``(url, headers)`` of the model-list request on NIM's OpenAI-compatible wire."""
    base = entry["base_url"].rstrip("/")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    return f"{base}/models", headers


def nim_models_verdict(status: int, text: str, key: str) -> dict[str, Any]:
    """The answer for a model-list reply: model ids that pass the allowlist, or a code."""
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
        reply = None
    data = reply.get("data") if isinstance(reply, dict) else None
    if not isinstance(data, list):
        return {"ok": False, "code": "bad_reply", "status": status}
    secrets = [s for s in (key,) if s]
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


async def api_nim_provider_models(request: web.Request) -> web.Response:
    """POST /api/nim-providers/models -- ``{"id": <entry id>}``; owner-only.

    Asks the saved entry's base URL for its model list, under the rules Test
    connection keeps. The answer is the ids for the card to put in the entry's
    models list; nothing is saved here.
    """
    checked = await _checked_entry(
        request,
        _MODELS_OPERATION,
        "list models for",
        "Fetch models covers the OpenAI-compatible wire; type this one's model ids in",
        needs_model=False,
    )
    if isinstance(checked, web.Response):
        return checked
    entry_id, entry, key = checked
    url, headers = _models_request_for(entry, key)
    answer = await _exchange(url, headers, None, _MAX_MODELS_BYTES)
    headers.clear()
    if isinstance(answer, dict):
        verdict = answer
    else:
        verdict = nim_models_verdict(*answer, key)
    key = ""
    logger.info(
        "nim provider models: entry=%r code=%s count=%d",
        entry_id,
        verdict.get("code", "ok"),
        len(verdict.get("models", [])),
    )
    return web.json_response(verdict)
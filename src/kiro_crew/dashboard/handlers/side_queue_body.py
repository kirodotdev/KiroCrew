"""Reading the body of a side-queue edit: the new text of one queued side question.

:mod:`kiro_crew.dashboard.handlers.side` calls :func:`read_side_queue_body`.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.dashboard.handlers.prompts_authoring import _utf8_or_none


async def read_side_queue_body(request: web.Request, max_bytes: int) -> str | web.Response:
    """Parse ``{"content": str}`` from a side-queue edit. Returns the trimmed
    content, or the error response to send. Content over *max_bytes*, or with no
    UTF-8 form, is refused."""
    if not request.body_exists:
        return web.json_response({"error": "missing JSON body", "code": "missing_body"}, status=400)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON body", "code": "invalid_body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be a JSON object", "code": "invalid_body"},
            status=400,
        )
    content = body.get("content")
    if not isinstance(content, str):
        return web.json_response(
            {"error": "content must be a string", "code": "invalid_content"},
            status=400,
        )
    content = content.strip()
    if not content:
        return web.json_response(
            {"error": "content must not be empty", "code": "empty_content"},
            status=400,
        )
    encoded = _utf8_or_none(content)
    if encoded is None:
        return web.json_response(
            {"error": "content is not valid UTF-8 text", "code": "content_not_encodable"},
            status=400,
        )
    if len(encoded) > max_bytes:
        return web.json_response(
            {
                "error": f"content too long (max {max_bytes} bytes)",
                "code": "content_too_long",
            },
            status=400,
        )
    return content

"""Credential redaction of every relayed text and JSON body.

A relayed pane reaches the remote on the manager-held owner session, so a remote
handler that returns stored text without a credential scan (an editor read, a
stored definition) would hand a live credential to the capability holder. Rather
than find each such handler, the relay itself runs the hub's one peer-reply
redaction chain (``peer_redaction.redact_peer_text`` and, for JSON,
``handlers_instances_peer._redact_peer_payload``, the chain the chat proxy and
remote dispatch already use) over every text and JSON body before it leaves the
hub, whatever the remote owner's redaction switch says.

The body is buffered up to :data:`SCAN_MAX_BYTES`; a larger one is refused rather
than passed unscanned or buffered without limit. Binary bodies and streams
(``text/event-stream``, NDJSON) are not touched: a stream cannot be held whole,
and its frames are the chat transcript the remote already redacts per audience.
"""

from __future__ import annotations

import json
from typing import Any

from kiro_crew.security.redaction_switch import always_scan

#: The largest text or JSON body the relay scans. A dashboard read is far below
#: it (file reads are capped well under it on the remote).
SCAN_MAX_BYTES = 8 * 1024 * 1024

#: Text types that are streams, never held whole.
_STREAM_TYPES = frozenset({"text/event-stream", "application/x-ndjson", "application/jsonl"})


def scans_body(content_type: str | None) -> bool:
    """Whether a body of *content_type* is scanned: ``text/*``, JSON and XML
    (``application/json``, ``application/xml``, any ``+json`` or ``+xml`` type, an
    SVG among them), minus the stream types."""
    ct = (content_type or "").split(";")[0].strip().lower()
    if not ct or ct in _STREAM_TYPES:
        return False
    return (
        ct.startswith("text/")
        or ct in ("application/json", "application/xml")
        or ct.endswith(("+json", "+xml"))
    )


class BodyTooLarge(Exception):
    """The body passed :data:`SCAN_MAX_BYTES` and was not relayed."""


async def read_bounded(body_iter: Any, limit: int | None = None) -> bytes:
    """The whole body of *body_iter*, or :class:`BodyTooLarge` once it passes
    *limit* (default :data:`SCAN_MAX_BYTES`). Reading stops at the first chunk past
    the limit, so the hub never holds more than *limit* plus one chunk."""
    if body_iter is None:
        return b""
    if limit is None:
        limit = SCAN_MAX_BYTES
    chunks: list[bytes] = []
    total = 0
    async for chunk in body_iter.iter_chunked(65536):
        total += len(chunk)
        if total > limit:
            raise BodyTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


def _is_json(content_type: str | None) -> bool:
    ct = (content_type or "").split(";")[0].strip().lower()
    return ct == "application/json" or ct.endswith("+json")


class BodyUnredactable(Exception):
    """A JSON body the peer-redaction chain cannot walk (nested past the recursion
    limit, or a number Python will not decode); it is refused, never relayed."""


def _same_json(cleaned: str, text: str) -> bool:
    try:
        return bool(json.loads(cleaned) == json.loads(text.removeprefix("\ufeff")))
    except (ValueError, RecursionError):
        return False


def redact_body(raw: bytes, content_type: str | None = None) -> bytes:
    """*raw* through the peer-reply redaction chain, the one every other peer reply
    the hub relays already runs (``peer_redaction``): a body the remote crew sends
    is peer text however it reaches the browser.

    A JSON body (*content_type* ``application/json`` or ``+json``) goes through
    ``_redact_peer_payload``, which redacts string by string and keeps it JSON;
    one it cannot walk raises :class:`BodyUnredactable`. Any other body runs
    ``redact_peer_text``, decoded as UTF-8 with ``surrogateescape`` so bytes that
    are not UTF-8 survive unchanged. A body nothing in it matched goes out as sent."""
    from kiro_crew.dashboard.handlers_instances_peer import (  # lazy: a heavy handler module
        ProxyReplyUnredactable,
        _redact_peer_payload,
    )
    from kiro_crew.dashboard.peer_redaction import redact_peer_text

    text = raw.decode("utf-8", errors="surrogateescape")
    # In full whatever scope the hub request runs in: the owner's redaction switch
    # governs what the owner reads, never what a capability holder receives.
    with always_scan():
        if _is_json(content_type):
            try:
                cleaned = _redact_peer_payload(text)
            except ProxyReplyUnredactable:
                raise BodyUnredactable from None
            # The chain re-serializes every document; one it changed nothing in
            # is relayed byte for byte, so a clean range or file stays intact.
            if cleaned == text or _same_json(cleaned, text):
                return raw
            return cleaned.encode("utf-8", errors="surrogateescape")
        cleaned = redact_peer_text(text)
    if cleaned == text:
        return raw
    return cleaned.encode("utf-8", errors="surrogateescape")

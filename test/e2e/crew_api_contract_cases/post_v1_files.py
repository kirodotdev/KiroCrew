"""``POST /v1/files``: an image or a text file kept for its uploader.

The suite's app holds ``responses:write``, so it may upload too.
"""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case

#: The 8-byte PNG signature and a few bytes after it: enough for the type check.
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24


def _a_png(body: Any) -> None:
    assert body["id"].startswith("file_") and body["mime_type"] == "image/png", body
    assert body["bytes"] == len(PNG) and body["filename"] == "shot.png", body


def _a_text(body: Any) -> None:
    assert body["mime_type"] == "text/plain" and body["purpose"] == "user_data", body


CASES = [
    Case(
        "the owner uploads an image",
        OWNER,
        201,
        multipart={"purpose": "user_data", "file": ("shot.png", PNG, "image/png")},
        check=_a_png,
    ),
    Case(
        "the owner uploads any type the dashboard attaches",
        OWNER,
        201,
        multipart={"purpose": "user_data", "file": ("a.pdf", b"%PDF-1.7", "application/pdf")},
    ),
    Case(
        "an app uploads a text file",
        APP,
        201,
        multipart={"purpose": "user_data", "file": ("notes.txt", b"hello", "text/plain")},
        check=_a_text,
    ),
    Case(
        "an upload without a purpose is refused",
        OWNER,
        400,
        "invalid_request",
        multipart={"file": ("notes.txt", b"hello", "text/plain")},
    ),
    Case(
        "an app's svg is refused, whatever it is named",
        APP,
        422,
        "capability_unavailable",
        multipart={"purpose": "user_data", "file": ("logo.svg", b"<svg/>", "image/svg+xml")},
    ),
]

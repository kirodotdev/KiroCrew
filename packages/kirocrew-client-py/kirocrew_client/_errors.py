"""What a refused or unreadable answer looks like in Python."""

from __future__ import annotations

from typing import Any

import httpx
from pydantic import BaseModel


class CrewError(Exception):
    """Base of every error this package raises."""


class CrewApiError(CrewError):
    """The Kiro Crew answered with a status the operation documents as a refusal, or an unknown one.

    ``status`` is the HTTP status. ``body`` is the parsed error model when the
    answer matches the spec (``models.Error`` under /v1, ``models.OAuthError``
    for local authorization), else None; ``raw`` is the decoded JSON, or None.
    ``code`` is the Crew API error code or the OAuth error name. Handle a code
    you do not know by its status: the set of codes is open.
    """

    def __init__(self, response: httpx.Response, raw: Any, body: BaseModel | None) -> None:
        self.response = response
        self.status = response.status_code
        self.raw = raw
        self.body = body
        inner = raw.get("error") if isinstance(raw, dict) else None
        if isinstance(inner, dict):  # the Crew API error body
            self.code: str | None = inner.get("code")
            self.type: str | None = inner.get("type")
            self.message: str | None = inner.get("message")
            self.request_id: str | None = inner.get("request_id")
        elif isinstance(inner, str):  # the OAuth error body
            self.code, self.type = inner, "oauth_error"
            self.message = raw.get("error_description")
            self.request_id = None
        else:
            self.code = self.type = self.message = None
            self.request_id = None
        self.request_id = self.request_id or response.headers.get("x-request-id")
        retry = response.headers.get("retry-after")
        self.retry_after: float | None = float(retry) if retry and retry.replace(".", "", 1).isdigit() else None
        super().__init__(
            f"{response.request.method} {response.request.url.path} -> {self.status}"
            + (f" {self.code}" if self.code else "")
            + (f": {self.message}" if self.message else "")
            + (f" (request {self.request_id})" if self.request_id else "")
        )


class CrewResponseError(CrewError):
    """A success answer that does not match the spec. The client and the Kiro Crew disagree."""

    def __init__(self, response: httpx.Response, detail: str) -> None:
        self.response = response
        super().__init__(
            f"{response.request.method} {response.request.url.path} -> {response.status_code}, "
            f"but the body does not match the spec: {detail[:500]}"
        )

"""The hand-written part every generated operation calls through.

It owns four things the spec cannot generate: where the Kiro Crew is, how the
caller proves who it is, which Crew API version the client declares, and what a
refusal looks like in Python. The generated functions in ``_generated`` pass it
the method, the path and the types; they never touch HTTP themselves.

``Transport`` is the blocking form and ``AsyncTransport`` the asyncio form. Both
build the request and read the answer with the same code in ``_Base``; only the
sending differs.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ValidationError

from ._errors import CrewApiError, CrewResponseError

#: The Crew API version this client was generated from. Sent as Crew-API-Version.
API_VERSION = "1.0"
DEFAULT_BASE_URL = "http://127.0.0.1:5476"
DEFAULT_TIMEOUT = 60.0  # Allow the server's 30-second event wait plus request-processing headroom.
VERSION_HEADER = "Crew-API-Version"

Token = str | Callable[[], str] | None
AsyncToken = str | Callable[[], str] | Callable[[], Awaitable[str]] | None
SseEvent = tuple[str, str, str]


def _query_value(value: Any) -> Any:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return [_query_value(v) for v in value]
    return value


def _body(model: BaseModel) -> dict[str, Any]:
    """*model* as the JSON it sends: the fields the caller set."""
    payload = model.model_dump(mode="json", exclude_unset=True, by_alias=True)
    # On a turn ``None`` means no cap, and the gateway refuses a null one. Elsewhere a
    # null can ask for something, so it is sent.
    if type(model).__name__ == "CreateResponseRequest" and "crew" in payload:
        crew = payload["crew"]
        if crew is None or ("max_credits" in crew and crew["max_credits"] is None):
            del payload["crew"]
    return payload


class _SseReader:
    """Turns the lines of an event stream into ``(event, data, id)``."""

    def __init__(self) -> None:
        self._event = ""
        self._id = ""
        self._data: list[str] = []

    def feed(self, line: str) -> SseEvent | None:
        if line == "":
            return self.flush()
        if line.startswith(":"):
            return None  # a comment line; the gateway sends one as keep-alive
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "event":
            self._event = value
        elif field == "data":
            self._data.append(value)
        elif field == "id":
            self._id = value
        return None

    def flush(self) -> SseEvent | None:
        if not self._data:
            self._event = ""
            return None
        found = (self._event or "message", "\n".join(self._data), self._id)
        self._event, self._data = "", []
        return found


class _Base:
    def __init__(self, base_url: str, embed_credential: str | None, api_version: str | None) -> None:
        self.base_url = base_url.rstrip("/")
        self._embed_credential = embed_credential
        self.api_version = api_version

    def _auth_headers(self, auth: list[str], token: str | None) -> dict[str, str]:
        """The first way the operation accepts that this transport has a credential for."""
        for way in auth:
            if way == "bearer" and token:
                return {"Authorization": f"Bearer {token}"}
            if way.startswith("header:") and self._embed_credential:
                return {way.split(":", 1)[1]: self._embed_credential}
            # "cookie:" is the browser's embed cookie; a program sends the header form.
        return {}

    def _request(
        self,
        http: httpx.Client | httpx.AsyncClient,
        token: str | None,
        method: str,
        path: str,
        *,
        path_params: Mapping[str, Any],
        query: Mapping[str, Any],
        headers: Mapping[str, Any],
        body: Any,
        body_kind: str | None,
        auth: list[str],
    ) -> httpx.Request:
        url = path
        for name, value in path_params.items():
            url = url.replace("{" + name + "}", quote(str(value), safe=""))
        sent = {k: str(v) for k, v in headers.items() if v is not None}
        if VERSION_HEADER in headers and VERSION_HEADER not in sent and self.api_version:
            sent[VERSION_HEADER] = self.api_version
        sent.update(self._auth_headers(auth, token))
        params = {k: _query_value(v) for k, v in query.items() if v is not None}
        payload = _body(body) if isinstance(body, BaseModel) else body
        files = None
        if body_kind == "multipart":
            # A file part is bytes, a (filename, bytes[, type]) tuple or an open file;
            # every other part is a form field.
            files = {k: v for k, v in payload.items() if isinstance(v, (bytes, bytearray, tuple)) or hasattr(v, "read")}
            if not files:
                # httpx would send the fields urlencoded, which the route refuses.
                raise TypeError("a multipart body needs a file part: bytes, (filename, bytes[, type]) or an open file")
            payload = {k: v for k, v in payload.items() if k not in files}
        return http.build_request(
            method,
            self.base_url + url,
            params=params,
            headers=sent,
            json=payload if body_kind == "json" else None,
            data=payload if body_kind in ("form", "multipart") else None,
            files=files,
        )

    def _result(
        self,
        response: httpx.Response,
        ok: Mapping[int, type[BaseModel] | None],
        errors: Mapping[int, type[BaseModel] | None],
    ) -> Any:
        if response.status_code in ok:
            model = ok[response.status_code]
            if model is None:
                return response
            if "json" not in response.headers.get("content-type", ""):
                # For example a streamed answer to an operation typed to return a model.
                raise CrewResponseError(response, "the answer is not application/json")
            try:
                return model.model_validate(response.json())
            except (ValidationError, json.JSONDecodeError) as exc:
                raise CrewResponseError(response, str(exc)) from exc
        raise self.error(response, errors.get(response.status_code))

    @staticmethod
    def error(response: httpx.Response, model: type[BaseModel] | None) -> CrewApiError:
        """Turn a refusal into a CrewApiError, with the documented body when it parses."""
        raw: Any = None
        parsed: BaseModel | None = None
        try:
            raw = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raw = None
        if model is not None and raw is not None:
            try:
                parsed = model.model_validate(raw)
            except ValidationError:
                parsed = None
        return CrewApiError(response, raw, parsed)


class Transport(_Base):
    """One Kiro Crew, one credential, blocking calls.

    ``token`` is the Bearer credential: a string, or a function that returns the
    current one (local access tokens last 5 minutes, so an app that refreshes
    passes a function). It is never logged and never put in an error message.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        token: Token = None,
        *,
        embed_credential: str | None = None,
        api_version: str | None = API_VERSION,
        timeout: float = DEFAULT_TIMEOUT,
        http_client: httpx.Client | None = None,
    ) -> None:
        super().__init__(base_url, embed_credential, api_version)
        self._token = token
        # Redirects are answers here (the authorization request answers 302), so never followed.
        self._http = http_client or httpx.Client(timeout=timeout, follow_redirects=False)
        self._owns_http = http_client is None

    def bearer(self) -> str | None:
        return self._token() if callable(self._token) else self._token

    def build(self, method: str, path: str, **parts: Any) -> httpx.Request:
        token = self.bearer() if "bearer" in parts["auth"] else None
        return self._request(self._http, token, method, path, **parts)

    def call(
        self,
        method: str,
        path: str,
        *,
        ok: Mapping[int, type[BaseModel] | None],
        errors: Mapping[int, type[BaseModel] | None],
        **parts: Any,
    ) -> Any:
        return self._result(self._http.send(self.build(method, path, **parts)), ok, errors)

    def stream(self, request: httpx.Request, error_model: type[BaseModel] | None) -> Iterator[SseEvent]:
        """Send *request* once and yield ``(event, data, id)`` for each server-sent event."""
        request.headers["Accept"] = "text/event-stream"
        response = self._http.send(request, stream=True)
        try:
            if response.status_code != 200:
                response.read()
                raise self.error(response, error_model)
            reader = _SseReader()
            for line in response.iter_lines():
                found = reader.feed(line)
                if found:
                    yield found
            found = reader.flush()
            if found:
                yield found
        finally:
            response.close()

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> "Transport":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class AsyncTransport(_Base):
    """One Kiro Crew, one credential, asyncio calls. ``token`` may also be an async function."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        token: AsyncToken = None,
        *,
        embed_credential: str | None = None,
        api_version: str | None = API_VERSION,
        timeout: float = DEFAULT_TIMEOUT,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(base_url, embed_credential, api_version)
        self._token = token
        self._http = http_client or httpx.AsyncClient(timeout=timeout, follow_redirects=False)
        self._owns_http = http_client is None

    async def bearer(self) -> str | None:
        if not callable(self._token):
            return self._token
        token = self._token()
        if inspect.isawaitable(token):
            return await token
        return token

    async def build(self, method: str, path: str, **parts: Any) -> httpx.Request:
        token = await self.bearer() if "bearer" in parts["auth"] else None
        return self._request(self._http, token, method, path, **parts)

    async def call(
        self,
        method: str,
        path: str,
        *,
        ok: Mapping[int, type[BaseModel] | None],
        errors: Mapping[int, type[BaseModel] | None],
        **parts: Any,
    ) -> Any:
        return self._result(await self._http.send(await self.build(method, path, **parts)), ok, errors)

    async def stream(self, request: httpx.Request, error_model: type[BaseModel] | None) -> AsyncIterator[SseEvent]:
        """Send *request* once and yield ``(event, data, id)`` for each server-sent event."""
        request.headers["Accept"] = "text/event-stream"
        response = await self._http.send(request, stream=True)
        try:
            if response.status_code != 200:
                await response.aread()
                raise self.error(response, error_model)
            reader = _SseReader()
            async for line in response.aiter_lines():
                found = reader.feed(line)
                if found:
                    yield found
            found = reader.flush()
            if found:
                yield found
        finally:
            await response.aclose()

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "AsyncTransport":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

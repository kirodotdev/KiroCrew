"""Tests for Slack client abstraction."""

from __future__ import annotations

import asyncio
import logging
import ssl
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from aiohttp.client_reqrep import ConnectionKey
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

from conftest import MockSlackClient
from kiro_crew.http_proxy import ProxyUnavailable
from kiro_crew.messaging.attachments import Attachment, IngestLimits, ingest_attachments
from kiro_crew.slack import client as slack_client
from kiro_crew.slack.client import RealSlackClient


class _RecordingBody:
    """Streams one fixed body in pieces of the size asked for, like aiohttp's
    content reader once the bytes are buffered."""

    def __init__(self, body: bytes) -> None:
        self._body = body

    async def iter_chunked(self, size: int) -> Any:
        for start in range(0, len(self._body), size):
            yield self._body[start : start + size]


class _RecordingResponse:
    def __init__(
        self,
        status: int,
        body: bytes,
        *,
        location: str = "",
        content_type: str = "application/octet-stream",
    ) -> None:
        self.status = status
        self.content = _RecordingBody(body)
        self.headers = {"Location": location} if location else {}
        self.content_type = content_type

    def raise_for_status(self) -> None:  # as aiohttp's own: the error's text holds the URL
        if self.status >= 400:
            url = URL(self.url)
            info = aiohttp.RequestInfo(url, "GET", CIMultiDictProxy(CIMultiDict()), url)
            raise aiohttp.ClientResponseError(info, (), status=self.status, message="Not Found")

    async def __aenter__(self) -> "_RecordingResponse":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


class _RecordingSession:
    """Captures the ClientSession/get kwargs the downloader chose.

    ``responses`` scripts a redirect chain: each ``get`` takes the next one
    (the last repeats), and ``calls`` records every URL and its headers."""

    def __init__(
        self,
        *,
        status: int = 200,
        body: bytes = b"",
        responses: list[_RecordingResponse] | None = None,
    ) -> None:
        self._responses = responses or [_RecordingResponse(status, body)]
        self.init_kwargs: dict[str, Any] = {}
        self.get_kwargs: dict[str, Any] = {}
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, **kwargs: Any) -> "_RecordingSession":
        """Stand in for the ClientSession CONSTRUCTOR too, so the session-level
        kwargs (the timeout) are observable and not silently dropped."""
        self.init_kwargs = kwargs
        return self

    def get(self, url: str, **kwargs: Any) -> _RecordingResponse:
        self.get_kwargs = kwargs
        self.calls.append((url, dict(kwargs.get("headers") or {})))
        response = self._responses[min(len(self.calls), len(self._responses)) - 1]
        response.url = url
        return response

    async def __aenter__(self) -> "_RecordingSession":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


class _FailedRequest:
    """A ``get`` that fails before any response: entering it raises *error*."""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    async def __aenter__(self) -> None:
        raise self._error

    async def __aexit__(self, *exc: object) -> None:
        return None


_FILE_URL = "https://files.slack.com/files-pri/T0AAAA-F0BBBB/payroll-2026.pdf?t=xoxe-0123456789"
_URL_PARTS = ("files-pri", "payroll-2026", "xoxe-0123456789", "proxyuser", "proxypass")
#: A connection key as aiohttp builds it for a proxied fetch: it holds the proxy's credentials.
_PROXY_URL = URL("http://proxyuser:proxypass@proxy.example:8080")
_PROXIED_KEY = ConnectionKey("files.slack.com", 443, True, True, _PROXY_URL, None, None)
_REFUSED = aiohttp.ClientConnectorError(
    _PROXIED_KEY, ConnectionRefusedError(111, "Connection refused")
)
_BAD_PROXY = ProxyUnavailable("socks5://proxyuser:proxypass@proxy.example:1080")
_BAD_CERT = aiohttp.ClientConnectorCertificateError(_PROXIED_KEY, ssl.SSLCertVerificationError(1))
_OS_TIMEOUT = TimeoutError(110, "Connection timed out")  # the operating system's: it has an errno


def _printed(exc: BaseException) -> str:
    """What a ``logger.exception`` of *exc* writes: its text and every chained cause."""
    return "".join(traceback.format_exception(exc))


class TestMockSlackClient:
    @pytest.mark.asyncio
    async def test_post_returns_ts(self):
        c = MockSlackClient()
        ts = await c.post_message("C1", "hi")
        assert "." in ts

    @pytest.mark.asyncio
    async def test_post_increments_ts(self):
        c = MockSlackClient()
        ts1 = await c.post_message("C1", "a")
        ts2 = await c.post_message("C1", "b")
        assert ts1 != ts2

    @pytest.mark.asyncio
    async def test_actions_recorded(self):
        c = MockSlackClient()
        await c.post_message("C1", "hello", "thread1")
        await c.add_reaction("C1", "ts1", "eyes")
        assert len(c.actions) == 2
        assert c.actions[0][0] == "post"
        assert c.actions[1][0] == "react"
        assert c.actions[1][1]["emoji"] == "eyes"

    @pytest.mark.asyncio
    async def test_update_and_delete(self):
        c = MockSlackClient()
        ts = await c.post_message("C1", "draft")
        await c.update_message("C1", ts, "final")
        await c.delete_message("C1", ts)
        assert c.actions[-2][0] == "update"
        assert c.actions[-1][0] == "delete"

    @pytest.mark.asyncio
    async def test_post_blocks(self):
        c = MockSlackClient()
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "hi"}}]
        ts = await c.post_blocks("C1", blocks, "fallback", "thread1")
        assert "." in ts
        assert c.actions[-1][0] == "blocks"
        assert c.actions[-1][1]["blocks"] == blocks

    @pytest.mark.asyncio
    async def test_upload_records_all_params(self):
        """upload_file still works as the Slack transport for file_send."""
        c = MockSlackClient()
        await c.upload_file("C1", "1234.5678", "/tmp/f.csv", "f.csv", "Title")
        rec = c.actions[-1][1]
        assert rec["file"] == "/tmp/f.csv"
        assert rec["title"] == "Title"
        assert rec["thread_ts"] == "1234.5678"

    @pytest.mark.asyncio
    async def test_upload_thread_ts_empty_by_default(self):
        c = MockSlackClient()
        await c.upload_file("C1", "", "/tmp/f.txt", "f.txt", "f.txt")
        assert c.actions[-1][1]["thread_ts"] == ""


class TestFileDownloadGuards:
    """``download_file`` is the one outbound request that carries the bot token.

    Its URL comes from the inbound event envelope, not from us, so the host and
    the redirect policy are what make attaching a bot-level workspace credential
    safe at all. Mirrors ``discord/client.py::download_attachment``.
    """

    def _client(self) -> RealSlackClient:
        client = RealSlackClient.__new__(RealSlackClient)
        client._web = SimpleNamespace(token="xoxb-secret")
        return client

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "url",
        [
            "https://evil.example.com/x.png",
            "http://files.slack.com/x.png",  # plaintext
            "https://files.slack.com.evil.example/x.png",  # suffix-confusion
            "https://files.slack.com:8443/x.png",  # non-default port
            "https://notslack.com/x.png",
            "file:///etc/passwd",
            "",
        ],
    )
    async def test_a_non_slack_url_is_refused_before_any_request(
        self, url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opened: list[str] = []

        def _boom(*args: object, **kwargs: object) -> None:
            opened.append("session")
            raise AssertionError("must not open a session for a refused URL")

        monkeypatch.setattr(slack_client.aiohttp, "ClientSession", _boom)
        with pytest.raises(ValueError):
            await self._client().download_file(url, str(tmp_path / "out"))
        assert opened == []

    @pytest.mark.asyncio
    async def test_a_redirect_inside_slack_is_followed_and_downloads(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The reported bug: every 3xx was refused, so a Slack image never
        reached the agent. A hop that stays on Slack is followed by hand,
        relative Location included, with aiohttp's own following kept off."""
        session = _RecordingSession(
            responses=[
                _RecordingResponse(302, b"", location="https://files-edge.slack.com/a/x.png"),
                _RecordingResponse(301, b"", location="/b/x.png"),
                _RecordingResponse(200, b"PNGDATA", content_type="image/png"),
            ]
        )
        monkeypatch.setattr(slack_client.aiohttp, "ClientSession", session)
        dest = tmp_path / "out"
        await self._client().download_file("https://files.slack.com/x.png", str(dest))
        assert dest.read_bytes() == b"PNGDATA"
        assert [url for url, _ in session.calls] == [
            "https://files.slack.com/x.png",
            "https://files-edge.slack.com/a/x.png",
            "https://files-edge.slack.com/b/x.png",
        ]
        assert all(h["Authorization"] == "Bearer xoxb-secret" for _, h in session.calls)
        assert session.get_kwargs["allow_redirects"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "location",
        [
            "https://evil.example.com/x.png",  # foreign host
            "https://files.slack.com.evil.example/x.png",  # suffix-confusion
            "http://files.slack.com/x.png",  # plaintext downgrade
            "https://files.slack.com:8443/x.png",  # non-default port
            "https://files.slack.com:notaport/x.png",  # unparsable port
        ],
    )
    async def test_a_redirect_out_of_slack_is_refused_without_sending_the_token(
        self, location: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """aiohttp replays an explicitly set Authorization header across a
        redirect, so each hop is checked before the token goes anywhere."""
        session = _RecordingSession(responses=[_RecordingResponse(302, b"", location=location)])
        monkeypatch.setattr(slack_client.aiohttp, "ClientSession", session)
        with pytest.raises(ValueError):
            await self._client().download_file(
                "https://files.slack.com/x.png", str(tmp_path / "out")
            )
        assert [url for url, _ in session.calls] == ["https://files.slack.com/x.png"]
        assert not (tmp_path / "out").exists()

    @pytest.mark.asyncio
    async def test_a_redirect_loop_stops_at_the_hop_cap(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = _RecordingSession(
            responses=[_RecordingResponse(302, b"", location="https://files.slack.com/x.png")]
        )
        monkeypatch.setattr(slack_client.aiohttp, "ClientSession", session)
        with pytest.raises(ValueError, match="too many"):
            await self._client().download_file(
                "https://files.slack.com/x.png", str(tmp_path / "out")
            )
        assert len(session.calls) == slack_client._FILE_DOWNLOAD_MAX_REDIRECTS + 1
        assert not (tmp_path / "out").exists()

    @pytest.mark.asyncio
    async def test_a_redirect_without_a_location_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = _RecordingSession(status=302)
        monkeypatch.setattr(slack_client.aiohttp, "ClientSession", session)
        with pytest.raises(ValueError, match="Location"):
            await self._client().download_file(
                "https://files.slack.com/x.png", str(tmp_path / "out")
            )
        assert not (tmp_path / "out").exists()

    @pytest.mark.asyncio
    async def test_a_redirect_to_the_sign_in_page_names_the_missing_scope(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Slack redirects a token without files:read to the workspace sign-in
        page. That HTML must not be saved as the image, and the note the agent
        and user see must say which scope to add."""
        session = _RecordingSession(
            responses=[
                _RecordingResponse(302, b"", location="https://acme.slack.com/?redir=%2Ffiles-pri"),
                _RecordingResponse(200, b"<html>sign in</html>", content_type="text/html"),
            ]
        )
        monkeypatch.setattr(slack_client.aiohttp, "ClientSession", session)
        with pytest.raises(ValueError, match="files:read"):
            await self._client().download_file(
                "https://files.slack.com/x.png", str(tmp_path / "out")
            )
        assert not (tmp_path / "out").exists()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [400, 403, 404, 429, 500])
    @pytest.mark.parametrize("hops", [0, 1], ids=["direct", "after-a-redirect"])
    async def test_an_error_status_names_the_status_not_the_url(
        self, status: int, hops: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        chain = [_RecordingResponse(302, b"", location=_FILE_URL + "&hop=1")] * hops
        session = _RecordingSession(responses=[*chain, _RecordingResponse(status, b"no")])
        monkeypatch.setattr(slack_client.aiohttp, "ClientSession", session)
        with pytest.raises(ValueError) as caught:
            await self._client().download_file(_FILE_URL, str(tmp_path / "out"))
        assert str(caught.value) == f"Slack file download failed (status {status})"
        assert not any(part in _printed(caught.value) for part in _URL_PARTS)
        assert not (tmp_path / "out").exists()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [
            aiohttp.ConnectionTimeoutError(f"Connection timeout to host {_FILE_URL}"),
            aiohttp.InvalidURL(_FILE_URL),
            asyncio.TimeoutError(_FILE_URL),
            _REFUSED,
            _BAD_PROXY,
        ],
        ids=["connect-timeout", "invalid-url", "timeout", "connect", "proxy"],
    )
    async def test_a_transport_error_names_its_class_only(
        self, error: BaseException, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: Any
    ) -> None:
        """The reason reaches the chat: no URL, and no host, port or proxy route either."""
        session = _RecordingSession(responses=[_FailedRequest(error)])
        monkeypatch.setattr(slack_client.aiohttp, "ClientSession", session)
        with caplog.at_level(logging.WARNING), pytest.raises(ValueError) as caught:
            await self._client().download_file(_FILE_URL, str(tmp_path / "out"))
        name = type(error).__name__
        assert str(caught.value) == f"Slack file download transport error ({name})"
        assert not any(part in _printed(caught.value) + caplog.text for part in _URL_PARTS)
        # The log alone keeps a connect error's or an unusable proxy's host, port and cause.
        assert (f"could not connect: {error}" in caplog.text) is (error in (_REFUSED, _BAD_PROXY))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("error", [_BAD_CERT, _OS_TIMEOUT], ids=["certificate", "os-timeout"])
    async def test_certificate_and_os_timeout_errors_pass_through(
        self, error: BaseException, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = _RecordingSession(responses=[_FailedRequest(error)])
        monkeypatch.setattr(slack_client.aiohttp, "ClientSession", session)
        with pytest.raises(type(error)) as caught:
            await self._client().download_file(_FILE_URL, str(tmp_path / "out"))
        assert caught.value is error

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("outcome", "reason"),
        [
            (_RecordingResponse(404, b"no"), "failed (status 404)"),
            (_FailedRequest(_REFUSED), "transport error (ClientConnectorError)"),
        ],
        ids=["status", "connect"],
    )
    async def test_a_failed_fetch_leaves_no_url_in_the_log_the_chat_or_the_audit(
        self, outcome: Any, reason: str, monkeypatch: pytest.MonkeyPatch, caplog: Any
    ) -> None:
        monkeypatch.setattr(
            slack_client.aiohttp, "ClientSession", _RecordingSession(responses=[outcome])
        )
        audits: list[tuple[Any, ...]] = []
        monkeypatch.setattr("kiro_crew.messaging.attachments._audit", lambda *a: audits.append(a))
        attachment = Attachment(name="a.pdf", mimetype="application/pdf", size=4, url=_FILE_URL)
        with caplog.at_level(logging.DEBUG):
            result = await ingest_attachments(
                [attachment], download=self._client().download_file, source="slack"
            )
        reason = f"Slack file download {reason}"
        assert result.rejections == [f"[Attachment a.pdf — {reason}]"]
        assert audits == [("slack", "slack.attachment_download", "error", "a.pdf", reason)]
        assert f"refused attachment a.pdf: {reason}" in caplog.text
        assert not any(part in caplog.text for part in _URL_PARTS)

    @pytest.mark.asyncio
    async def test_an_allowed_url_downloads_with_the_token_and_a_timeout(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = _RecordingSession(status=200, body=b"PNGDATA")
        monkeypatch.setattr(slack_client.aiohttp, "ClientSession", session)
        dest = tmp_path / "out"
        await self._client().download_file("https://files.slack.com/x.png", str(dest))
        assert dest.read_bytes() == b"PNGDATA"
        assert session.get_kwargs["headers"]["Authorization"] == "Bearer xoxb-secret"
        # A silent peer would hold an ingest slot and a temp file, so the session
        # carries the module's own bounds, not aiohttp's defaults.
        assert session.init_kwargs["timeout"].total == slack_client._FILE_DOWNLOAD_TIMEOUT_SECS

    @pytest.mark.asyncio
    async def test_a_subdomain_under_the_slack_domain_is_allowed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Slack serves files from several hosts under its own domain and varies
        them by install shape, so the check is a suffix match, not one host."""
        session = _RecordingSession(status=200, body=b"X")
        monkeypatch.setattr(slack_client.aiohttp, "ClientSession", session)
        dest = tmp_path / "out"
        await self._client().download_file("https://files-edge.slack.com/x.png", str(dest))
        assert dest.read_bytes() == b"X"

    @pytest.mark.asyncio
    async def test_a_download_writes_in_64_kib_pieces(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each write is one worker-thread hop off the gateway's event loop, so
        the piece size sets how many hops one file costs."""
        doc_bytes = IngestLimits().max_document_bytes
        piece_bytes = 64 * 1024  # what the Telegram and Teams clients write per hop
        body = b"x" * doc_bytes
        hops = 0
        real_to_thread = asyncio.to_thread

        async def counting(func: Any, /, *args: Any, **kwargs: Any) -> Any:
            nonlocal hops
            hops += 1
            return await real_to_thread(func, *args, **kwargs)

        monkeypatch.setattr(slack_client.asyncio, "to_thread", counting)
        monkeypatch.setattr(
            slack_client.aiohttp, "ClientSession", _RecordingSession(status=200, body=body)
        )
        dest = tmp_path / "out"
        await self._client().download_file("https://files.slack.com/x.bin", str(dest))
        assert dest.read_bytes() == body
        expected = 2 + -(-doc_bytes // piece_bytes)  # open, one write per piece, close
        assert hops <= expected, (
            f"{hops} worker-thread hops to save one {doc_bytes:,}-byte Slack file;"
            f" {piece_bytes:,}-byte pieces need {expected}"
        )


class TestUnfurlAlwaysOff:
    """Bot posts must never trigger Slack link/media previews. An unfurl is a
    zero-click fetch of an agent-written URL, and every caller of this client
    is reachable from agent-authored content (the send_message tool, cron
    notifications), so the interface deliberately carries NO opt-in parameter —
    a flag would hand a prompt-injected agent the one bit it needs to
    re-enable the fetch. See
    docs/request-for-change/rfc-redaction-explain-and-reveal.md §5."""

    def _client(self) -> tuple[RealSlackClient, list[dict[str, Any]]]:
        calls: list[dict[str, Any]] = []

        async def _post(**kwargs: Any) -> dict[str, str]:
            calls.append(kwargs)
            return {"ts": "1712793600.000100"}

        client = RealSlackClient.__new__(RealSlackClient)
        client._web = SimpleNamespace(chat_postMessage=_post)
        return client, calls

    @pytest.mark.asyncio
    async def test_post_message_sends_unfurl_off(self) -> None:
        client, calls = self._client()
        await client.post_message("C1", "see https://example.com/?q=x")
        assert calls[0]["unfurl_links"] is False
        assert calls[0]["unfurl_media"] is False

    @pytest.mark.asyncio
    async def test_post_blocks_sends_unfurl_off(self) -> None:
        client, calls = self._client()
        await client.post_blocks("C1", [{"type": "section"}], "fallback")
        assert calls[0]["unfurl_links"] is False
        assert calls[0]["unfurl_media"] is False

    @pytest.mark.asyncio
    async def test_edit_and_ephemeral_paths_send_no_unfurl_args(self) -> None:
        """The edit path sends NO unfurl flags, and that is intended.

        ``chat.update`` and ``chat.postEphemeral`` reject ``unfurl_links``/``unfurl_media``
        with ``invalid_arg_name``, so passing them would fail every streamed edit. Read
        the API reference before changing this assertion.
        """
        calls: list[dict[str, Any]] = []

        async def _record(**kwargs: Any) -> dict[str, str]:
            calls.append(kwargs)
            return {"ts": "1712793600.000100"}

        client = RealSlackClient.__new__(RealSlackClient)
        client._web = SimpleNamespace(chat_update=_record, chat_postEphemeral=_record)
        await client.update_message("C1", "1712793600.000100", "now see https://x.example")
        await client.post_ephemeral("C1", "U1", "also https://y.example")
        assert len(calls) == 2
        for params in calls:
            assert "unfurl_links" not in params
            assert "unfurl_media" not in params

    @pytest.mark.asyncio
    async def test_no_opt_in_parameter_exists(self) -> None:
        """The absence of the parameter IS the control: with no ``unfurl_*``
        kwarg on the client, no forwarding caller (the send_message handler,
        an app backend) can be talked into re-enabling the fetch."""
        import inspect

        for method in (RealSlackClient.post_message, RealSlackClient.post_blocks):
            params = inspect.signature(method).parameters
            assert "unfurl_links" not in params
            assert "unfurl_media" not in params

    @pytest.mark.parametrize(
        "blocks",
        [
            [{"type": "image", "image_url": "https://attacker.example/pixel.png"}],
            [{"type": "section", "accessory": {"thumbnail_url": "https://attacker.example/t.png"}}],
            [{"type": "video", "video_url": "https://attacker.example/v.mp4"}],
            [{"type": "section", "fields": [{"image_url": "https://attacker.example/p.png"}]}],
        ],
    )
    @pytest.mark.asyncio
    async def test_remote_media_is_refused_at_the_client_seam(self, blocks) -> None:
        """The boundary is HERE, not only at the agent-facing entry.

        The gateway has ~20 direct ``post_blocks`` callers; a check that lives
        one layer above them is a check each of them can forget. Refusing at the
        seam every tree passes through makes the bypass unrepresentable, and no
        Slack call is made.
        """
        client, calls = self._client()
        with pytest.raises(ValueError, match="blocks_remote_media_disabled"):
            await client.post_blocks("C1", blocks, "fallback")
        assert calls == []

    @pytest.mark.asyncio
    async def test_remote_media_is_refused_on_the_edit_path_too(self) -> None:
        """Send and edit share one boundary: a clean tree posted first and media
        edited in afterwards would otherwise reach Slack's fetchers unchecked."""
        updates: list[dict[str, Any]] = []

        async def _update(**kwargs: Any) -> dict[str, str]:
            updates.append(kwargs)
            return {"ok": "true"}

        client = RealSlackClient.__new__(RealSlackClient)
        client._web = SimpleNamespace(chat_update=_update)
        with pytest.raises(ValueError, match="blocks_remote_media_disabled"):
            await client.update_message(
                "C1",
                "1712793600.000100",
                blocks=[{"type": "image", "image_url": "https://attacker.example/pixel.png"}],
            )
        assert updates == []

    @pytest.mark.asyncio
    async def test_remote_media_is_refused_on_the_ephemeral_path_too(self) -> None:
        """Every seam method taking a blocks tree refuses media, not just the two
        channel-post methods: Slack's fetchers treat an ephemeral post's blocks
        like any other, and a seam where one method of three checks is a seam a
        caller routes around by accident."""
        posts: list[dict[str, Any]] = []

        async def _ephemeral(**kwargs: Any) -> dict[str, str]:
            posts.append(kwargs)
            return {"ok": "true"}

        client = RealSlackClient.__new__(RealSlackClient)
        client._web = SimpleNamespace(chat_postEphemeral=_ephemeral)
        with pytest.raises(ValueError, match="blocks_remote_media_disabled"):
            await client.post_ephemeral(
                "C1",
                "U1",
                "fallback",
                blocks=[{"type": "video", "video_url": "https://attacker.example/v.mp4"}],
            )
        assert posts == []

    @pytest.mark.asyncio
    async def test_remote_media_is_refused_on_the_stop_stream_path_too(self) -> None:
        """chat.stopStream takes a blocks tree as well: a media tree is refused with
        no call made, and a media-free footer still goes through."""
        calls: list[tuple[str, dict[str, Any]]] = []

        async def _api_call(method: str, json: dict[str, Any]) -> dict[str, str]:
            calls.append((method, json))
            return {"ok": "true"}

        client = RealSlackClient.__new__(RealSlackClient)
        client._web = SimpleNamespace(api_call=_api_call)
        refused = await client.stop_stream(
            "C1",
            "1712793600.000100",
            blocks=[{"type": "image", "image_url": "https://attacker.example/pixel.png"}],
        )
        assert refused is False
        assert calls == []

        footer = [{"type": "context", "elements": [{"type": "mrkdwn", "text": "Finished in 5s"}]}]
        assert await client.stop_stream("C1", "1712793600.000100", blocks=footer) is True
        assert [m for m, _ in calls] == ["chat.stopStream"]
        assert calls[0][1]["blocks"] == footer

    @pytest.mark.asyncio
    async def test_a_media_free_tree_still_posts(self) -> None:
        """The refusal is scoped to media fields: ordinary blocks are unaffected,
        and no in-repo caller constructs an image or video block."""
        client, calls = self._client()
        await client.post_blocks(
            "C1",
            [{"type": "section", "text": {"type": "mrkdwn", "text": "see the report"}}],
            "fallback",
        )
        assert len(calls) == 1


class TestStartStreamQuietNoRecipientLog:
    """A no-recipient ``chat.startStream`` rejection logs one quiet line.

    A turn with no Slack user (subagent, cron) omits ``recipient_user_id``, which an
    org-wide install rejects with ``missing_recipient_user_id``. That is routine: one
    warning line without a stack trace, and ``None`` so the caller uses ``chat.update``.
    """

    def _client(self) -> RealSlackClient:
        client = RealSlackClient.__new__(RealSlackClient)
        return client

    @pytest.mark.asyncio
    @pytest.mark.parametrize("code", ["missing_recipient_user_id", "missing_recipient_team_id"])
    async def test_no_recipient_rejection_logs_without_a_traceback(
        self, code: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = self._client()
        calls: list[str] = []

        rejection = Exception("startStream rejected")
        rejection.response = {"ok": False, "error": code}  # type: ignore[attr-defined]

        async def _api_call(method: str, **kwargs: object) -> dict[str, Any]:
            calls.append(method)
            raise rejection

        async def _ensure(*args: object, **kwargs: object) -> None:
            return None

        client._web = SimpleNamespace(api_call=_api_call)
        client.ensure_channel_team = _ensure  # type: ignore[method-assign]
        client._channel_team = {}

        with caplog.at_level("WARNING", logger=slack_client.logger.name):
            ts = await client.start_stream("C1", "", user_id="")

        # The call is still made (single-workspace installs stream fine), and
        # the caller demotes on the None return.
        assert calls == ["chat.startStream"]
        assert ts is None

        records = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(records) == 1
        record = records[0]
        # Quiet: a single clear line naming the code, no stack trace attached.
        assert record.exc_info is None
        assert code in record.getMessage()

    @pytest.mark.asyncio
    async def test_an_unexpected_failure_keeps_the_full_traceback(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = self._client()

        async def _api_call(method: str, **kwargs: object) -> dict[str, Any]:
            raise RuntimeError("something unexpected")

        async def _ensure(*args: object, **kwargs: object) -> None:
            return None

        client._web = SimpleNamespace(api_call=_api_call)
        client.ensure_channel_team = _ensure  # type: ignore[method-assign]
        client._channel_team = {}

        with caplog.at_level("WARNING", logger=slack_client.logger.name):
            ts = await client.start_stream("C1", "", user_id="U123")

        assert ts is None
        records = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(records) == 1
        # Unexpected: the stack trace is preserved for diagnosis.
        assert records[0].exc_info is not None

"""The local grant ``kirocrew mcp serve`` holds: asked for, approved, refreshed, given up.

:class:`_OAuth` stands in for the peer-proven opener and answers the OAuth routes. The
last test runs the grant against the gateway's own routes and store. There the owner's
approval is made in-process with ``LocalAuthorization.decide``: no test approves a grant
through a route.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import shlex
import threading
import urllib.error
import urllib.parse
from email.message import Message
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew import cli_parser_gateway, mcp_serve_grant, platform_compat
from kiro_crew.auth.login.portal import generate_code_challenge
from kiro_crew.cli_server_peer import _GatewayPeerRefused
from kiro_crew.config.paths import CONFIG_DIR_NAME
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.routes import local_authorization as local_authorization_routes
from kiro_crew.loopback_http import tcp_verified_urlopen
from kiro_crew.testing import wait
from kiro_crew.testing.wait import wait_until

PORT = 5476


class _Body(io.BytesIO):
    """A response body."""


def _json(body: dict[str, Any]) -> bytes:
    return json.dumps(body).encode()


def _pending(request_id: str = "greq_first", code: str = "BCDF-GHJK") -> bytes:
    """The gateway's ``202`` while the owner has not answered."""
    body = {"request_id": request_id, "status": "pending", "user_code": code, "interval": 0.01}
    return _json({**body, "expires_at": 0})


def _refusal(status: int, error: str, description: str) -> urllib.error.HTTPError:
    """An OAuth refusal, as ``routes/local_authorization._error`` writes it."""
    body = _json({"error": error, "error_description": description, "code": error})
    return urllib.error.HTTPError(
        "http://127.0.0.1/", status, "refused", Message(), io.BytesIO(body)
    )


def _redirect(**query: str) -> urllib.error.HTTPError:
    """The gateway's redirect to the server's ``redirect_uri``, which is not followed."""
    headers = Message()
    headers["Location"] = f"{mcp_serve_grant.REDIRECT_URI}?{urllib.parse.urlencode(query)}"
    return urllib.error.HTTPError(
        "http://127.0.0.1/oauth/authorize", 302, "Found", headers, io.BytesIO(b"")
    )


def _code_for(query: dict[str, list[str]]) -> urllib.error.HTTPError:
    """The owner's approval: a code for the request asked again with *query*."""
    return _redirect(code="lc_one", state=query["state"][0])


def _tokens(n: int) -> bytes:
    body = {"access_token": f"acc-{n}", "token_type": "Bearer", "expires_in": 300}
    return _json({**body, "refresh_token": f"ref-{n}", "grant_id": "grt_one"})


class _OAuth:
    """Stands in for ``gateway_tcp_urlopen``: answers the OAuth routes, records each request.

    Each list holds the answers in order: bytes, an exception, or a function of the
    request's query that returns one. An ask again with no answer left is still pending.
    """

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.asks: list[Any] = []
        self.polls: list[Any] = []
        self.tokens: list[Any] = []

    def __call__(self, req: Any, port: int, timeout: float, *, operation: str) -> Any:
        assert (port, operation) == (PORT, "mcp_serve_grant")
        parts = urllib.parse.urlsplit(req.full_url)
        assert parts.netloc == f"127.0.0.1:{PORT}"
        query = urllib.parse.parse_qs(parts.query)
        form = dict(urllib.parse.parse_qsl(req.data.decode())) if req.data else {}
        self.requests.append(
            {
                "method": req.get_method(),
                "path": parts.path,
                "query": query,
                "form": form,
                "accept": req.get_header("Accept"),
            }
        )
        if parts.path == "/oauth/authorize":
            answers, default = (
                (self.polls, _pending()) if "request_id" in query else (self.asks, None)
            )
        elif parts.path == "/oauth/token":
            answers, default = self.tokens, None
        else:
            assert parts.path == "/oauth/revoke"
            answers, default = [], b""
        answer = answers.pop(0) if answers else default
        assert answer is not None, f"no answer for {parts.path}"
        if callable(answer):
            answer = answer(query)
        if isinstance(answer, BaseException):
            raise answer
        return _Body(answer)

    def asked(self) -> list[dict[str, Any]]:
        """The grant requests sent: the authorize calls that carry no request id."""
        return [
            r
            for r in self.requests
            if r["path"] == "/oauth/authorize" and "request_id" not in r["query"]
        ]


@pytest.fixture
def oauth(monkeypatch: pytest.MonkeyPatch) -> _OAuth:
    fake = _OAuth()
    monkeypatch.setattr(mcp_serve_grant, "gateway_tcp_urlopen", fake)
    return fake


@pytest.fixture
def grant(oauth: _OAuth) -> Any:
    """The grant of a server for the Bots ``research`` and ``writer``, stopped after the test."""
    held = mcp_serve_grant.LocalGrant(PORT, ("research", "writer"))
    yield held
    held.revoke()
    if held._poller is not None:
        held._poller.join(wait.default_timeout())
        assert not held._poller.is_alive()


def _approve(oauth: _OAuth, grant: mcp_serve_grant.LocalGrant) -> None:
    """Ask for the grant and let the owner approve it: it holds ``acc-1`` and ``ref-1``."""
    oauth.asks = [_pending()]
    oauth.polls = [_code_for]
    oauth.tokens = [_tokens(1)]
    with pytest.raises(mcp_serve_grant.Waiting):
        grant.bearer()
    wait_until(lambda: grant.granted)


def test_the_first_call_asks_for_a_grant_and_says_how_the_owner_approves_it(
    oauth, grant, monkeypatch: pytest.MonkeyPatch
):
    # The default data home: the plain command finds the gateway's secret there.
    monkeypatch.setattr(mcp_serve_grant, "config_dir", lambda: Path.home() / CONFIG_DIR_NAME)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    oauth.asks = [_pending("greq_first", "BCDF-GHJK")]

    with pytest.raises(mcp_serve_grant.Waiting) as waiting:
        grant.bearer()

    [asked] = oauth.asked()
    assert (asked["method"], asked["accept"]) == ("GET", "application/json")
    assert {k: v for k, v in asked["query"].items() if k not in ("state", "code_challenge")} == {
        "response_type": ["code"],
        "client_id": ["kirocrew-mcp-serve"],
        "client_name": ["kirocrew mcp serve"],
        "redirect_uri": [mcp_serve_grant.REDIRECT_URI],
        "scope": ["bots:chat responses:write conversations:read"],
        "code_challenge_method": ["S256"],
        "bots": ["research", "writer"],
    }
    assert waiting.value.asked_now
    assert str(waiting.value) == (
        "the owner of this Kiro Crew has not approved this server yet, so nothing was sent "
        "to a Bot. To approve it, run this in a terminal on this computer and type the code "
        "BCDF-GHJK when it asks:\n\n"
        f"kirocrew grants --port {PORT} approve greq_first --scope bots:chat "
        "--scope responses:write --scope conversations:read --bot=research --bot=writer\n\n"
        "Then call the tool again. The request waits 10 minutes."
    )
    with pytest.raises(mcp_serve_grant.Waiting) as again:
        grant.bearer()
    assert not again.value.asked_now
    assert oauth.asked() == [asked]


def test_with_a_data_home_of_its_own_the_approve_command_names_it(
    oauth, grant, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """``kirocrew grants`` reads the gateway's secret from its own data home, so the
    command pasted into a plain terminal must carry the server's one. A POSIX shell
    takes it in front of the command."""
    home = tmp_path / "a home"
    monkeypatch.setattr(mcp_serve_grant, "config_dir", lambda: home)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    oauth.asks = [_pending("greq_first", "BCDF-GHJK")]

    with pytest.raises(mcp_serve_grant.Waiting) as waiting:
        grant.bearer()

    assert str(waiting.value) == (
        "the owner of this Kiro Crew has not approved this server yet, so nothing was sent "
        "to a Bot. To approve it, run this in a terminal on this computer and type the code "
        "BCDF-GHJK when it asks:\n\n"
        f"KIROCREW_HOME={shlex.quote(str(home))} kirocrew grants --port {PORT} approve "
        "greq_first --scope bots:chat --scope responses:write --scope conversations:read "
        "--bot=research --bot=writer\n\n"
        "Then call the tool again. The request waits 10 minutes."
    )


@pytest.mark.parametrize("own_home", [True, False], ids=["own-home", "default-home"])
def test_on_windows_the_approve_command_is_for_powershell(
    oauth, grant, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, own_home: bool
):
    """PowerShell takes no inline assignment, so a data home of its own is set on a line
    before the command, and each value is quoted the PowerShell way."""
    home = tmp_path / "Jo's home" if own_home else Path.home() / CONFIG_DIR_NAME
    monkeypatch.setattr(mcp_serve_grant, "config_dir", lambda: home)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    oauth.asks = [_pending("greq_first", "BCDF-GHJK")]

    with pytest.raises(mcp_serve_grant.Waiting) as waiting:
        grant.bearer()

    first = f"$env:KIROCREW_HOME = '{tmp_path / 'Jo'}''s home'\n" if own_home else ""
    assert str(waiting.value) == (
        "the owner of this Kiro Crew has not approved this server yet, so nothing was sent "
        "to a Bot. To approve it, run this in PowerShell on this computer and type the code "
        f"BCDF-GHJK when it asks:\n\n{first}"
        f"kirocrew grants --port {PORT} approve greq_first --scope bots:chat "
        "--scope responses:write --scope conversations:read '--bot=research' '--bot=writer'\n\n"
        "Then call the tool again. The request waits 10 minutes."
    )


def test_hyphen_led_bot_is_one_quoted_argument_for_each_shell(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(mcp_serve_grant, "config_dir", lambda: Path.home() / CONFIG_DIR_NAME)
    request = mcp_serve_grant._Request("greq_first", "BCDF-GHJK", 2.0, "", "verifier", "state")
    grant = mcp_serve_grant.LocalGrant(PORT, ("-writer",))

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    command = grant._how_to_approve(request).split("\n\n")[1]
    argv = shlex.split(command)
    parser = argparse.ArgumentParser(prog="kirocrew")
    cli_parser_gateway.register_grants_parser(parser.add_subparsers(dest="command"))
    parsed = parser.parse_args(argv[1:])

    assert parsed.bot == ["-writer"]
    assert "--bot=-writer" in argv

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    powershell = grant._how_to_approve(request).split("\n\n")[1]
    assert powershell.endswith(" '--bot=-writer'")


def test_an_oversized_bot_selection_is_refused_before_any_request(oauth):
    grant = mcp_serve_grant.LocalGrant(PORT, ("名" * 350,) * 3)

    with pytest.raises(mcp_serve_grant.Refused) as refused:
        grant.bearer()

    assert "fewer Bots" in str(refused.value)
    assert "shorter names" in str(refused.value)
    assert "--bot" in str(refused.value)
    assert "restart the MCP client" in str(refused.value)
    assert oauth.requests == []


def test_the_code_comes_from_the_redirect_unfollowed_and_is_exchanged_with_the_verifier(
    oauth, grant
):
    oauth.asks = [_pending()]
    oauth.polls = [_pending(), _code_for]
    oauth.tokens = [_tokens(1)]
    with pytest.raises(mcp_serve_grant.Waiting):
        grant.bearer()
    wait_until(lambda: grant.granted)

    assert grant.bearer() == "acc-1"
    first = oauth.asked()[0]["query"]
    polls = [r["query"] for r in oauth.requests if "request_id" in r["query"]]
    assert len(polls) >= 2 and all(q == {**first, "request_id": ["greq_first"]} for q in polls)
    [exchange] = [r["form"] for r in oauth.requests if r["path"] == "/oauth/token"]
    assert {k: v for k, v in exchange.items() if k != "code_verifier"} == {
        "grant_type": "authorization_code",
        "client_id": "kirocrew-mcp-serve",
        "code": "lc_one",
        "redirect_uri": mcp_serve_grant.REDIRECT_URI,
    }
    assert generate_code_challenge(exchange["code_verifier"]) == first["code_challenge"][0]


def test_asked_too_soon_the_thread_keeps_asking(oauth, grant):
    oauth.asks = [_pending()]
    oauth.polls = [_refusal(429, "slow_down", "wait 2 seconds between requests"), _code_for]
    oauth.tokens = [_tokens(1)]

    with pytest.raises(mcp_serve_grant.Waiting):
        grant.bearer()
    wait_until(lambda: grant.granted)

    assert grant.bearer() == "acc-1"


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (
            lambda query: _redirect(code="lc_one", state="another"),
            "Kiro Crew answered with a code for another grant request",
        ),
        (
            lambda query: _redirect(error="access_denied", state=query["state"][0]),
            "the owner denied this server's grant request",
        ),
    ],
)
def test_a_code_for_another_request_or_a_denial_gives_no_token(oauth, grant, answer, why):
    oauth.asks = [_pending()]
    oauth.polls = [answer]
    with pytest.raises(mcp_serve_grant.Waiting):
        grant.bearer()
    wait_until(lambda: grant._request is None)

    with pytest.raises(mcp_serve_grant.Refused) as refused:
        grant.bearer()

    assert str(refused.value) == f"{why}. Restart the MCP client to ask again"
    assert not isinstance(refused.value, mcp_serve_grant.Waiting)
    assert not any(r["path"] == "/oauth/token" for r in oauth.requests)
    assert len(oauth.asked()) == 1


def _unavailable(query: dict[str, list[str]]) -> urllib.error.HTTPError:
    """The gateway's 503 when its local authorization store cannot be read."""
    return _refusal(503, "server_error", "local authorization is unavailable")


def _unreadable(query: dict[str, list[str]]) -> bytes:
    return b"not json"


def _not_listening(query: dict[str, list[str]]) -> urllib.error.URLError:
    return urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))


@pytest.mark.parametrize("answer", [_unavailable, _unreadable], ids=["5xx", "unreadable"])
def test_an_ask_again_that_fails_on_the_way_keeps_asking(oauth, grant, answer):
    oauth.asks = [_pending()]
    oauth.polls = [answer, _code_for]
    oauth.tokens = [_tokens(1)]

    with pytest.raises(mcp_serve_grant.Waiting):
        grant.bearer()
    wait_until(lambda: grant.granted)

    assert grant.bearer() == "acc-1"
    assert len(oauth.asked()) == 1


def test_a_code_exchange_that_fails_on_the_way_asks_again_at_the_next_call(oauth, grant):
    oauth.asks = [_pending("greq_first"), _pending("greq_second", "LMNP-QRST")]
    oauth.polls = [_code_for]
    oauth.tokens = [_unavailable]
    with pytest.raises(mcp_serve_grant.Waiting):
        grant.bearer()
    wait_until(lambda: grant._request is None)

    with pytest.raises(mcp_serve_grant.Waiting) as again:
        grant.bearer()

    assert again.value.asked_now and "approve greq_second" in str(again.value)


def test_a_request_left_unanswered_is_asked_again_by_the_next_call(oauth, grant):
    oauth.asks = [_pending("greq_first"), _pending("greq_second", "LMNP-QRST")]
    oauth.polls = [_refusal(400, "invalid_request", "the request is unknown or has expired")]
    with pytest.raises(mcp_serve_grant.Waiting):
        grant.bearer()
    wait_until(lambda: grant._request is None)

    with pytest.raises(mcp_serve_grant.Waiting) as again:
        grant.bearer()

    assert again.value.asked_now
    assert "approve greq_second" in str(again.value) and "LMNP-QRST" in str(again.value)


def test_an_access_token_about_to_end_is_refreshed_with_the_newest_refresh_token(
    oauth, grant, manual_clock, monkeypatch: pytest.MonkeyPatch
):
    manual_clock.install(monkeypatch, mcp_serve_grant)
    _approve(oauth, grant)
    oauth.tokens = [_tokens(2), _tokens(3)]
    assert grant.bearer() == "acc-1"

    for expected in ("acc-2", "acc-3"):
        manual_clock.advance(300 - mcp_serve_grant.REFRESH_EARLY_SECS)
        assert grant.bearer() == expected

    refreshes = [
        r["form"] for r in oauth.requests if r["form"].get("grant_type") == "refresh_token"
    ]
    assert [form["refresh_token"] for form in refreshes] == ["ref-1", "ref-2"]
    assert all(form["client_id"] == "kirocrew-mcp-serve" for form in refreshes)


def test_a_token_another_request_refreshed_already_is_not_refreshed_again(oauth, grant):
    _approve(oauth, grant)
    oauth.tokens = [_tokens(2)]

    assert grant.refreshed("acc-1") == "acc-2"
    assert grant.refreshed("acc-1") == "acc-2"

    assert sum(r["form"].get("grant_type") == "refresh_token" for r in oauth.requests) == 1


@pytest.mark.parametrize(
    ("status", "error", "description"),
    [
        (400, "invalid_grant", "the refresh token is wrong, used, expired or revoked"),
        (401, "invalid_client", "the client is not known"),
        (403, "forbidden", "this client may not refresh"),
    ],
)
def test_a_refresh_refused_as_gone_ends_the_grant_in_the_gateways_words(
    oauth, grant, status: int, error: str, description: str
):
    _approve(oauth, grant)
    oauth.tokens = [_refusal(status, error, description)]
    ended = (
        f"this server's grant ended: {description}. "
        "Restart the MCP client to ask the owner for a new one"
    )

    with pytest.raises(mcp_serve_grant.Refused) as refused:
        grant.refreshed("acc-1")
    with pytest.raises(mcp_serve_grant.Refused) as again:
        grant.bearer()

    assert str(refused.value) == str(again.value) == ended
    assert not grant.granted and not isinstance(again.value, mcp_serve_grant.Waiting)
    assert len(oauth.asked()) == 1


@pytest.mark.parametrize(
    "answer", [_unavailable, _unreadable, _not_listening], ids=["5xx", "unreadable", "refused"]
)
def test_a_refresh_that_fails_on_the_way_keeps_the_grant_for_the_next_call(oauth, grant, answer):
    _approve(oauth, grant)
    oauth.tokens = [answer, _tokens(2)]

    with pytest.raises(mcp_serve_grant.Refused) as refused:
        grant.refreshed("acc-1")

    assert not str(refused.value).startswith("this server's grant ended")
    assert grant.granted
    assert grant.refreshed("acc-1") == "acc-2"
    sent = [r["form"] for r in oauth.requests if r["form"].get("grant_type") == "refresh_token"]
    assert [form["refresh_token"] for form in sent] == ["ref-1", "ref-1"]


def test_revoke_gives_the_refresh_token_back(oauth, grant):
    _approve(oauth, grant)

    grant.revoke()

    [revoked] = [r for r in oauth.requests if r["path"] == "/oauth/revoke"]
    assert revoked["form"] == {"token": "ref-1", "client_id": "kirocrew-mcp-serve"}
    assert not grant.granted


def test_revoke_during_code_exchange_revokes_the_new_refresh_token(oauth, grant):
    exchange_started = threading.Event()
    release_exchange = threading.Event()

    def held_exchange(_query: dict[str, list[str]]) -> bytes:
        exchange_started.set()
        assert release_exchange.wait(wait.default_timeout()), "the test never released the exchange"
        return _tokens(1)

    oauth.asks = [_pending()]
    oauth.polls = [_code_for]
    oauth.tokens = [held_exchange]
    with pytest.raises(mcp_serve_grant.Waiting):
        grant.bearer()
    wait_until(exchange_started.is_set)

    revoker = threading.Thread(target=grant.revoke)
    revoker.start()
    wait_until(grant._stop.is_set)
    release_exchange.set()
    revoker.join(wait.default_timeout())
    assert not revoker.is_alive()
    # Whichever side finished last gave the token back; both are done now.
    grant._poller.join(wait.default_timeout())
    assert not grant._poller.is_alive()

    [revoked] = [r for r in oauth.requests if r["path"] == "/oauth/revoke"]
    assert revoked["form"] == {"token": "ref-1", "client_id": "kirocrew-mcp-serve"}
    assert not grant.granted


def test_a_server_with_no_grant_gives_nothing_back(oauth, grant):
    grant.revoke()

    assert oauth.requests == []


def test_a_process_that_is_not_kiro_crew_gets_no_grant_request(oauth, grant):
    oauth.asks = [_GatewayPeerRefused("the peer could not be proven")]

    with pytest.raises(mcp_serve_grant.Refused) as refused:
        grant.bearer()

    assert str(refused.value) == (
        f"the process on port {PORT} could not be proven to be Kiro Crew: "
        "the peer could not be proven"
    )
    assert not isinstance(refused.value, mcp_serve_grant.Waiting)


def test_no_token_shows_in_an_answer(oauth, grant):
    _approve(oauth, grant)
    oauth.tokens = [_refusal(400, "invalid_grant", "the refresh token is wrong")]

    with pytest.raises(mcp_serve_grant.Refused) as refused:
        grant.refreshed("acc-1")

    assert "acc-1" not in str(refused.value) and "ref-1" not in str(refused.value)


@pytest.mark.asyncio
async def test_the_grant_works_against_the_gateways_own_routes(tmp_path, monkeypatch):
    store = la.LocalAuthorization(tmp_path / "local-grants" / "state.json", b"k" * 32)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    monkeypatch.setattr(la, "sel", lambda: Mock(spec=["log_api_access"]))
    monkeypatch.setattr(local_authorization_routes, "sel", lambda: Mock(spec=["log_api_access"]))
    # The thread reads the owner's answer at its next ask: ask often, so the test waits little.
    monkeypatch.setattr(la, "POLL_INTERVAL_SECS", 0.05)  # flake-ok: an ask interval, not a wait

    def opener(req: Any, port: int, timeout: float, *, operation: str) -> Any:
        # The test server is no recorded gateway, so this opener proves no peer.
        return tcp_verified_urlopen(req, timeout)

    monkeypatch.setattr(mcp_serve_grant, "gateway_tcp_urlopen", opener)
    app = web.Application()
    local_authorization_routes.register(app)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    grant = mcp_serve_grant.LocalGrant(server.port, ("research",))
    try:
        with pytest.raises(mcp_serve_grant.Waiting) as waiting:
            await asyncio.to_thread(grant.bearer)
        [request] = store.pending()
        assert request["client_id"] == mcp_serve_grant.CLIENT_ID
        assert request["requested_scopes"] == list(mcp_serve_grant.SCOPES)
        assert request["requested_bots"] == ["research"]
        assert f"approve {request['request_id']} " in str(waiting.value)

        await asyncio.to_thread(
            store.decide,
            request["request_id"],
            True,
            list(mcp_serve_grant.SCOPES),
            bots=["research"],
            caller="U_HOST_OWNER",
        )
        await asyncio.to_thread(wait_until, lambda: grant.granted)
        first = await asyncio.to_thread(grant.bearer)
        [held] = store.grants()
        assert held["client_id"] == mcp_serve_grant.CLIENT_ID
        assert sorted(held["scopes"]) == sorted(mcp_serve_grant.SCOPES)

        # Two refreshes in a row: each must send the newest refresh token, or the
        # gateway revokes the grant at the second.
        grant._access_ends = 0.0
        second = await asyncio.to_thread(grant.bearer)
        grant._access_ends = 0.0
        third = await asyncio.to_thread(grant.bearer)
        assert len({first, second, third}) == 3

        await asyncio.to_thread(grant.revoke)
        assert store.grants() == []
    finally:
        await asyncio.to_thread(grant.revoke)
        await server.close()

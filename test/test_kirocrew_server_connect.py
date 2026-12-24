"""Kiro Crew Server ``/connect``: a Kiro Crew client gets a member API token.

The whole server runs (``build_app``); a person signs in with the developer
sign-in, approves on the consent page, and the "client" exchanges the code with
its PKCE verifier as a gateway would, from a browser-less session.
"""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
import pytest_asyncio
from kirocrew_server_helpers import Browser, Clock, make_ctx, running

from kiro_crew.kirocrew_server.api_common import API_PREFIX
from kiro_crew.kirocrew_server.config import ConfigError
from kiro_crew.kirocrew_server.connect import CODE_TTL_SECONDS, OOB_REDIRECT_URI, ConnectCodes
from kiro_crew.kirocrew_server.context import ServerContext

VERIFIER = "v" * 20 + "erifier-0123456789-abcdefghijk"
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
)
LOOPBACK = "http://127.0.0.1:7777/settings/remote-crew"
STATE = "state-1234567890"


class Env:
    def __init__(self, ctx: ServerContext, client: Any, clock: Clock) -> None:
        self.ctx, self.client, self.clock = ctx, client, clock

    def params(self, **over: str) -> dict[str, str]:
        params = {
            "client": "Kiro Crew on laptop",
            "redirect_uri": LOOPBACK,
            "state": STATE,
            "code_challenge": CHALLENGE,
            "code_challenge_method": "S256",
        }
        params.update(over)
        return params

    async def person(self) -> Browser:
        browser = Browser(self.client)
        await browser.dev_login("ada@corp.example", "Ada")
        return browser

    async def approve(self, browser: Browser, decision: str = "allow", **over: str) -> Any:
        form = {**self.params(**over), "csrf": browser.csrf, "decision": decision}
        return await browser.request("POST", "/connect/approve", data=form)

    async def code(self, **over: str) -> str:
        browser = await self.person()
        status, _, headers = await self.approve(browser, **over)
        assert status == 303
        query = parse_qs(urlsplit(headers["Location"]).query)
        assert query["state"] == [STATE]
        return query["code"][0]

    async def exchange(
        self, code: str, verifier: str = VERIFIER, redirect_uri: str = LOOPBACK
    ) -> tuple[int, Any]:
        client = Browser(self.client, origin="")
        status, payload, _ = await client.post(
            API_PREFIX + "/connect/token",
            {"code": code, "code_verifier": verifier, "redirect_uri": redirect_uri},
        )
        return status, payload


@pytest_asyncio.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock, connect={"redirect_uris": ["https://console.example.com/cb"]})
    async with running(ctx) as client:
        yield Env(ctx, client, clock)
    ctx.store.close()


@pytest.mark.asyncio
async def test_a_client_connects_and_its_token_lists_under_the_person(env: Env) -> None:
    browser = await env.person()
    status, page, _ = await browser.get("/connect", params=env.params())
    assert status == 200
    assert "Allow Kiro Crew on laptop to use your account?" in page
    assert browser.csrf in page
    code = await env.code()
    status, answer = await env.exchange(code)
    assert status == 200, answer
    assert answer["secret"].startswith("pcs_pat_")
    assert answer["token"]["name"] == "Kiro Crew on laptop"
    assert answer["member"]["email"] == "ada@corp.example"
    assert answer["server"]["public_url"] == env.ctx.config.public_url
    program = Browser(env.client, origin="")
    program.token = answer["secret"]
    status, me, _ = await program.get(API_PREFIX + "/me")
    assert status == 200 and me["auth"] == "api_token"
    status, tokens, _ = await program.get(API_PREFIX + "/me/tokens")
    assert [t["name"] for t in tokens["tokens"]] == ["Kiro Crew on laptop"]
    status, _, _ = await program.request(
        "DELETE", API_PREFIX + f"/me/tokens/{answer['token']['id']}"
    )
    assert status == 204
    status, _, _ = await program.get(API_PREFIX + "/me")
    assert status == 401


@pytest.mark.asyncio
async def test_a_code_works_once(env: Env) -> None:
    code = await env.code()
    assert (await env.exchange(code))[0] == 200
    status, answer = await env.exchange(code)
    assert status == 400 and answer["error"]["code"] == "invalid_grant"


@pytest.mark.asyncio
async def test_a_wrong_verifier_spends_the_code(env: Env) -> None:
    code = await env.code()
    status, answer = await env.exchange(code, verifier="w" * 43)
    assert status == 400 and answer["error"]["code"] == "invalid_grant"
    assert (await env.exchange(code))[0] == 400


@pytest.mark.asyncio
async def test_a_code_expires(env: Env) -> None:
    code = await env.code()
    env.clock.now += CODE_TTL_SECONDS + 1
    status, answer = await env.exchange(code)
    assert status == 400 and answer["error"]["code"] == "invalid_grant"


@pytest.mark.asyncio
async def test_the_exchange_must_name_the_same_redirect_uri(env: Env) -> None:
    code = await env.code()
    status, _ = await env.exchange(code, redirect_uri="http://127.0.0.1:7778/other")
    assert status == 400


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "uri",
    [
        "https://evil.example.com/cb",
        "http://crews.example.com/cb",
        "http://127.0.0.1:7777/cb#frag",
        "http://user@127.0.0.1:7777/cb",
        "javascript:alert(1)",
        "",
    ],
)
async def test_a_redirect_uri_must_be_loopback_or_registered(env: Env, uri: str) -> None:
    browser = await env.person()
    status, page, headers = await browser.get("/connect", params=env.params(redirect_uri=uri))
    assert status == 400
    assert "Location" not in headers
    assert "can't continue" in page
    status, _, headers = await env.approve(browser, redirect_uri=uri)
    assert status == 400 and "Location" not in headers


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "uri", ["https://console.example.com/cb", "http://localhost:9000/x", "http://[::1]:9/x"]
)
async def test_registered_and_loopback_redirect_uris_are_allowed(env: Env, uri: str) -> None:
    code = await env.code(redirect_uri=uri)
    assert (await env.exchange(code, redirect_uri=uri))[0] == 200


@pytest.mark.asyncio
async def test_the_paste_a_code_flow_shows_the_code(env: Env) -> None:
    browser = await env.person()
    status, page, headers = await env.approve(browser, redirect_uri=OOB_REDIRECT_URI)
    assert status == 200 and "Location" not in headers
    code = page.split('data-testid="connect-code">', 1)[1].split("<", 1)[0]
    assert len(code) == 14 and code.count("-") == 2
    typed = code.replace("-", " ").lower()
    status, answer = await env.exchange(typed, redirect_uri=OOB_REDIRECT_URI)
    assert status == 200, answer


@pytest.mark.asyncio
async def test_signed_out_the_page_offers_sign_in_and_comes_back(env: Env) -> None:
    browser = Browser(env.client)
    status, page, _ = await browser.get("/connect", params=env.params())
    assert status == 200
    back = "/connect?" + urlencode(env.params())
    assert urlencode({"provider": "corp", "next": back}).replace("&", "&amp;") in page
    assert 'action="/auth/dev-login"' in page


@pytest.mark.asyncio
async def test_an_approval_needs_the_session_csrf_and_origin(env: Env) -> None:
    browser = await env.person()
    form = {**env.params(), "csrf": "wrong", "decision": "allow"}
    status, _, headers = await browser.request("POST", "/connect/approve", data=form)
    assert status == 403 and "Location" not in headers
    other = Browser(env.client, origin="https://evil.example.com")
    other.cookies = dict(browser.cookies)
    form["csrf"] = browser.csrf
    status, _, _ = await other.request("POST", "/connect/approve", data=form)
    assert status == 403
    assert len(env.ctx.extras.get("connect_codes", ())) == 0


@pytest.mark.asyncio
async def test_deny_goes_back_with_access_denied(env: Env) -> None:
    browser = await env.person()
    status, _, headers = await env.approve(browser, decision="deny")
    assert status == 303
    query = parse_qs(urlsplit(headers["Location"]).query)
    assert query == {"error": ["access_denied"], "state": [STATE]}


@pytest.mark.asyncio
async def test_a_plain_challenge_is_refused(env: Env) -> None:
    browser = await env.person()
    status, _, _ = await browser.get("/connect", params=env.params(code_challenge_method="plain"))
    assert status == 400


@pytest.mark.asyncio
async def test_a_disabled_member_gets_no_token(env: Env) -> None:
    code = await env.code()
    member = env.ctx.store.members_by_email("ada@corp.example")[0]
    env.ctx.store.set_member_status(member.id, "disabled")
    status, answer = await env.exchange(code)
    assert status == 403 and answer["error"]["code"] == "member_disabled"


def test_codes_are_bounded() -> None:
    from kiro_crew.kirocrew_server.connect import ConnectRequest

    codes = ConnectCodes(Clock(), limit=3)
    request = ConnectRequest("c", LOOPBACK, STATE, CHALLENGE)
    first = codes.issue("m-1", request)
    for _ in range(3):
        codes.issue("m-1", request)
    assert len(codes) == 3
    assert codes.spend(first) is None


def test_config_refuses_a_plain_http_redirect_uri(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="connect.redirect_uris"):
        make_ctx(tmp_path, connect={"redirect_uris": ["http://console.example.com/cb"]})


def test_the_code_shrinks_to_one_line_on_a_phone_instead_of_breaking_anywhere() -> None:
    """A 14-character code broke mid-group on a 320px phone ("…-X" / "PBS")."""
    from kiro_crew.kirocrew_server.connect_page import STYLE

    rule = STYLE.split(".code{", 1)[1].split("}", 1)[0]
    assert "clamp(18px,6.4vw,26px)" in rule
    assert "break-all" not in rule
    assert "overflow-wrap:anywhere" in rule


@pytest.mark.asyncio
async def test_a_connected_token_is_marked_with_its_platform(env: Env) -> None:
    code = await env.code(platform="windows")
    status, answer = await env.exchange(code)
    assert status == 200, answer
    assert answer["token"]["source"] == "connect"
    assert answer["token"]["platform"] == "windows"
    program = Browser(env.client, origin="")
    program.token = answer["secret"]
    _, tokens, _ = await program.get(API_PREFIX + "/me/tokens")
    assert [(t["source"], t["platform"]) for t in tokens["tokens"]] == [("connect", "windows")]


@pytest.mark.asyncio
async def test_a_platform_the_server_does_not_know_is_dropped(env: Env) -> None:
    browser = await env.person()
    status, page, _ = await browser.get("/connect", params=env.params(platform="beos"))
    assert status == 200 and "beos" not in page
    code = await env.code(platform="beos")
    status, answer = await env.exchange(code)
    assert status == 200, answer
    assert answer["token"]["source"] == "connect"
    assert answer["token"]["platform"] is None


@pytest.mark.asyncio
async def test_a_token_made_on_the_keys_page_is_a_key(env: Env) -> None:
    browser = await env.person()
    status, answer, _ = await browser.post(API_PREFIX + "/me/tokens", {"name": "ci"})
    assert status in (200, 201), answer
    assert answer["token"]["source"] == "key"
    assert answer["token"]["platform"] is None

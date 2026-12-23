"""Kiro Crew Server first boot and local accounts: setup mode, the setup code,
the first administrator, password sign-in, its limits, and one-time password links."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from kirocrew_server_helpers import (
    IDP_ISSUER,
    PUBLIC_URL,
    Browser,
    Clock,
    make_ctx,
    raw_config,
    running,
)

from kiro_crew import cli_kirocrew_server
from kiro_crew.cli_parser_kirocrew_server import register_kirocrew_server_parser
from kiro_crew.kirocrew_server import setup, web_auth_local
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.passwords import (
    FailureLimiter,
    PasswordPolicyError,
    address_key,
    hash_password,
    verify_password,
)
from kiro_crew.kirocrew_server.settings import settings_of

REMOTE_URL = "https://crews.example.com"
REMOTE_HOST = "crews.example.com"
PASSWORD = "correct horse battery"
JSON = {"Accept": "application/json"}
CORP = {"id": "corp", "name": "Corp SSO", "issuer": IDP_ISSUER, "client_id": "crews-client"}


def fresh_ctx(tmp_path: Path, clock: Clock, *, public_url: str = PUBLIC_URL) -> ServerContext:
    """A server with no admin and no configured way to make one: setup mode."""
    return make_ctx(tmp_path, clock, public_url=public_url, auth={"providers": [CORP]})


def remote(client: Any) -> Browser:
    return Browser(client, host=REMOTE_HOST, origin=REMOTE_URL)


async def do_setup(browser: Browser, **over: Any) -> tuple[int, Any]:
    body = {"username": "root", "name": "Root", "password": PASSWORD, **over}
    status, payload, _ = await browser.request(
        "POST", "/api/v1/setup", json_body=body, headers=JSON
    )
    if status == 200:
        browser.csrf = payload["csrf"]
    return status, payload


async def password_login(browser: Browser, username: str, password: str) -> tuple[int, Any, Any]:
    status, payload, headers = await browser.request(
        "POST",
        "/auth/password",
        json_body={"username": username, "password": password},
        headers=JSON,
    )
    if status == 200:
        browser.csrf = payload["csrf"]
    return status, payload, headers


# -- passwords ---------------------------------------------------------------------------


def test_a_password_hash_is_salted_scrypt_and_checks_in_constant_form() -> None:
    first, second = hash_password(PASSWORD), hash_password(PASSWORD)
    assert first != second and first.startswith("scrypt$15$8$1$")
    assert verify_password(PASSWORD, first)
    assert not verify_password(PASSWORD + "!", first)
    assert not verify_password(PASSWORD, "")
    assert not verify_password(PASSWORD, "scrypt$99$8$1$AA==$AA==")


@pytest.mark.parametrize("password", ["short", "x" * 257, "twelve chars\n!"])
def test_the_policy_refuses_a_weak_password(password: str) -> None:
    with pytest.raises(PasswordPolicyError):
        hash_password(password)


def test_the_failure_limiter_slides_and_stays_bounded() -> None:
    clock = Clock()
    limiter = FailureLimiter(clock, limit=2, window_seconds=60, max_keys=3)
    limiter.fail("a")
    assert limiter.retry_after("a") == 0
    limiter.fail("a")
    assert limiter.retry_after("a") == 60
    clock.now += 30
    assert limiter.retry_after("a") == 30
    clock.now += 31
    assert limiter.retry_after("a") == 0
    for key in "bcde":
        limiter.fail(key)
    assert len(limiter) == 3


# -- setup mode --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_server_with_no_admin_answers_only_its_setup(tmp_path: Path) -> None:
    ctx = fresh_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        browser = Browser(client)
        status, answer, _ = await browser.get("/api/v1/info")
        info = answer["server"]
        assert status == 200 and info["setup_required"] is True and info["local_login"] is True
        status, body, _ = await browser.get("/api/v1/crews")
        assert status == 503 and body["error"]["code"] == "setup_required"
        assert (await browser.get("/auth/login?provider=corp"))[0] == 503
        assert (await browser.get("/"))[0] == 200
        status, answer, _ = await browser.get("/api/v1/setup")
        state = answer["setup"]
        assert state == {"required": True, "code_required": False, "password_min_length": 12}


@pytest.mark.asyncio
async def test_a_configured_admin_path_needs_no_setup(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        _status, answer, _ = await Browser(client).get("/api/v1/info")
        info = answer["server"]
    assert info["setup_required"] is False


@pytest.mark.parametrize(
    ("auth", "needed"),
    [
        ({"dev_login": True}, True),
        ({"dev_login": True, "admins": ["me@corp.example"]}, False),
        ({"admins": ["me@corp.example"]}, True),
        ({"providers": [CORP], "admins": ["me@corp.example"]}, False),
        ({"providers": [{**CORP, "admin_groups": ["ops"]}]}, False),
    ],
)
def test_setup_is_skipped_only_for_an_admin_who_can_sign_in(
    tmp_path: Path, auth: dict[str, Any], needed: bool
) -> None:
    ctx = make_ctx(tmp_path, Clock(), auth=auth)
    assert setup.setup_needed(ctx.store, ctx.config) is needed


@pytest.mark.asyncio
async def test_setup_on_loopback_creates_the_first_admin_and_signs_them_in(tmp_path: Path) -> None:
    ctx = fresh_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        browser = Browser(client)
        status, payload = await do_setup(browser, email="Root@Corp.Example")
        assert status == 200, payload
        member = payload["member"]
        assert member["role"] == "admin" and member["provider"] == "local"
        assert member["email"] == "root@corp.example"
        status, me, _ = await browser.get("/api/v1/me")
        assert status == 200 and me["member"]["id"] == member["id"]
        assert (await browser.get("/api/v1/admin/settings"))[0] == 200
        status, again = await do_setup(Browser(client))
        assert status == 409 and again["error"]["code"] == "already_set_up"
        _status, answer, _ = await browser.get("/api/v1/info")
        info = answer["server"]
        assert info["setup_required"] is False
    actions = [e.action for e in ctx.store.audit_entries()]
    assert "setup.complete" in actions and "auth.sign_in" in actions


@pytest.mark.asyncio
async def test_a_public_server_needs_its_setup_code_once(tmp_path: Path) -> None:
    ctx = fresh_ctx(tmp_path, Clock(), public_url=REMOTE_URL)
    code = setup.ensure_code(ctx.store, settings_of(ctx).box)
    assert code == setup.ensure_code(ctx.store, settings_of(ctx).box)
    async with running(ctx) as client:
        browser = remote(client)
        _status, answer, _ = await browser.get("/api/v1/setup")
        state = answer["setup"]
        assert state["code_required"] is True
        status, body = await do_setup(browser)
        assert status == 403 and body["error"]["code"] == "setup_code_invalid"
        status, body = await do_setup(browser, code="ABCD-EFGH-JKMN-PQRS")
        assert status == 403
        status, body = await do_setup(browser, code=code.lower().replace("-", " "))
        assert status == 200, body
        status, body = await do_setup(remote(client), code=code, username="second")
        assert status == 409
    assert ctx.store.setup_code_sealed() is None


@pytest.mark.asyncio
async def test_setup_refuses_another_origin_and_limits_wrong_codes(tmp_path: Path) -> None:
    ctx = fresh_ctx(tmp_path, Clock(), public_url=REMOTE_URL)
    setup.ensure_code(ctx.store, settings_of(ctx).box)
    async with running(ctx) as client:
        elsewhere = Browser(client, host=REMOTE_HOST, origin="https://evil.example")
        status, body = await do_setup(elsewhere)
        assert status == 403 and body["error"]["code"] == "origin_mismatch"
        browser = remote(client)
        for _ in range(setup.CODE_FAILURES_PER_WINDOW):
            assert (await do_setup(browser, code="WRONG"))[0] == 403
        status, body = await do_setup(browser, code="WRONG")
        assert status == 429 and body["error"]["code"] == "rate_limited"


@pytest.mark.asyncio
async def test_setup_checks_the_username_and_the_password(tmp_path: Path) -> None:
    ctx = fresh_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        status, body = await do_setup(Browser(client), username="Not Valid")
        assert status == 400 and body["error"]["code"] == "invalid_username"
        status, body = await do_setup(Browser(client), password="short")
        assert status == 400 and body["error"]["code"] == "weak_password"
    assert not ctx.store.has_active_admin()


def test_announce_prints_the_code_only_in_setup_mode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ctx = fresh_ctx(tmp_path, Clock(), public_url=REMOTE_URL)
    code = setup.announce(ctx)
    assert code and code in capsys.readouterr().out
    assert setup.announce(make_ctx(tmp_path / "other", Clock())) is None


def test_the_cli_prints_the_setup_code_again(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    parser = argparse.ArgumentParser(prog="kirocrew")
    register_kirocrew_server_parser(parser.add_subparsers(dest="command"))

    def run(*argv: str) -> int:
        return cli_kirocrew_server.run(parser.parse_args(["server", *argv]))

    home = tmp_path / "server"
    assert run("init", "--home", str(home), "--public-url", REMOTE_URL) == 0
    assert "setup code" in capsys.readouterr().out
    assert run("admin", "setup-code", "--home", str(home)) == 0
    first = capsys.readouterr().out
    assert run("admin", "setup-code", "--home", str(home)) == 0
    assert capsys.readouterr().out == first
    assert run("init", "--home", str(tmp_path / "port"), "--port", "9555") == 0
    assert "http://localhost:9555" in capsys.readouterr().out


# -- password sign-in --------------------------------------------------------------------


async def admin_browser(ctx: ServerContext, client: Any) -> Browser:
    browser = Browser(client)
    assert (await do_setup(browser))[0] == 200
    return browser


@pytest.mark.asyncio
async def test_a_local_account_signs_in_with_a_one_time_link(tmp_path: Path) -> None:
    ctx = fresh_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        admin = await admin_browser(ctx, client)
        status, made, _ = await admin.post(
            "/api/v1/admin/settings/users",
            {"username": "ada", "email": "ada@corp.example", "name": "Ada"},
        )
        assert status == 201, made
        assert made["account"]["has_password"] is False
        assert ctx.store.member(made["account"]["member_id"]).last_seen_at == 0
        token = made["link"].split("token=", 1)[1]
        assert made["link"].startswith(PUBLIC_URL + "/set-password#token=")
        person = Browser(client)
        status, who, _ = await person.post("/auth/password/link", {"token": token})
        assert status == 200 and who == {
            "username": "ada",
            "name": "Ada",
            "email": "ada@corp.example",
        }
        status, body, _ = await person.request(
            "POST", "/auth/password/set", json_body={"token": token, "password": "short"}
        )
        assert status == 400 and body["error"]["code"] == "weak_password"
        status, body, _ = await person.request(
            "POST",
            "/auth/password/set",
            json_body={"token": token, "password": PASSWORD},
            headers=JSON,
        )
        assert status == 200 and body["member"]["provider"] == "local"
        status, body, _ = await person.request(
            "POST", "/auth/password/set", json_body={"token": token, "password": PASSWORD}
        )
        assert status == 404 and body["error"]["code"] == "link_expired"
        status, body, _ = await password_login(Browser(client), "ADA@corp.example", PASSWORD)
        assert status == 200 and body["member"]["name"] == "Ada"
        # A password sign-in counts as being seen, as a provider's does.
        assert ctx.store.member(body["member"]["id"]).last_seen_at == ctx.clock()
        status, _body, _ = await password_login(Browser(client), "ada", PASSWORD + "x")
        assert status == 401


@pytest.mark.asyncio
async def test_a_reset_clears_the_password_and_ends_sessions(tmp_path: Path) -> None:
    ctx = fresh_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        admin = await admin_browser(ctx, client)
        _s, made, _ = await admin.post("/api/v1/admin/settings/users", {"username": "bob"})
        member_id = made["account"]["member_id"]
        token = made["link"].split("token=", 1)[1]
        person = Browser(client)
        await person.request(
            "POST",
            "/auth/password/set",
            json_body={"token": token, "password": PASSWORD},
            headers=JSON,
        )
        assert (await person.get("/api/v1/me"))[0] == 200
        # A token whoever took the account over minted outlives every session.
        _token, secret = ctx.store.create_api_token(member_id, "taker")
        robot = Browser(client)
        robot.token = secret
        assert (await robot.get("/api/v1/me"))[0] == 200
        status, reset, _ = await admin.post(f"/api/v1/admin/settings/users/{member_id}/reset")
        assert status == 200 and "token=" in reset["link"]
        assert (await person.get("/api/v1/me"))[0] == 401
        assert ctx.store.api_tokens(member_id) == []
        assert (await robot.get("/api/v1/me"))[0] == 401
        assert (await password_login(Browser(client), "bob", PASSWORD))[0] == 401
        status, _b, _ = await admin.post("/api/v1/admin/settings/users/m-nope/reset")
        assert status == 404
    assert "account.reset" in [e.action for e in ctx.store.audit_entries()]


@pytest.mark.asyncio
async def test_password_sign_in_is_limited_per_account_and_per_address(tmp_path: Path) -> None:
    clock = Clock()
    ctx = fresh_ctx(tmp_path, clock)
    async with running(ctx) as client:
        await admin_browser(ctx, client)
        for _ in range(5):
            assert (await password_login(Browser(client), "root", "wrong password!"))[0] == 401
        status, body, headers = await password_login(Browser(client), "root", PASSWORD)
        assert status == 429 and body["error"]["code"] == "rate_limited"
        assert int(headers["Retry-After"]) > 0
        clock.now += 901
        assert (await password_login(Browser(client), "root", PASSWORD))[0] == 200
        for i in range(20):
            await password_login(Browser(client), f"nobody{i}", "wrong password!")
        assert (await password_login(Browser(client), "root", PASSWORD))[0] == 429
    refused = [e.detail.get("reason") for e in ctx.store.audit_entries(limit=500)]
    assert "rate_limited" in refused and "bad_password" in refused


@pytest.mark.asyncio
async def test_a_parallel_burst_gets_no_more_guesses_than_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every try is counted before the password check awaits, so none races past it."""
    checked: list[str] = []

    def verify(password: str, stored: str) -> bool:
        checked.append(password)
        return False

    ctx = fresh_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        await admin_browser(ctx, client)
        monkeypatch.setattr(web_auth_local, "verify_password", verify)
        answers = await asyncio.gather(
            *(password_login(Browser(client), "root", f"guess number {i}") for i in range(30))
        )
    statuses = sorted(status for status, _body, _headers in answers)
    assert len(checked) == web_auth_local.ACCOUNT_FAILURES
    assert statuses == [401] * 5 + [429] * 25


def test_an_ipv6_client_is_limited_by_its_slash_64() -> None:
    assert address_key("2001:db8:1:2:aaaa::1") == address_key("2001:db8:1:2:ffff::9")
    assert address_key("2001:db8:1:2::1") == "2001:db8:1:2::/64"
    assert address_key("2001:db8:1:3::1") != address_key("2001:db8:1:2::1")
    assert address_key("::ffff:192.0.2.7") == "192.0.2.7"
    assert address_key("192.0.2.7") == "192.0.2.7"
    assert address_key("") == ""


def test_a_released_attempt_is_given_back() -> None:
    limiter = FailureLimiter(Clock(), limit=2, window_seconds=60)
    limiter.fail("a")
    limiter.fail("a")
    assert limiter.retry_after("a") > 0
    limiter.release("a")
    assert limiter.retry_after("a") == 0
    limiter.release("a")
    limiter.release("a")
    assert len(limiter) == 0


@pytest.mark.asyncio
async def test_password_sign_in_refuses_another_origin_and_a_disabled_account(
    tmp_path: Path,
) -> None:
    ctx = fresh_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        admin = await admin_browser(ctx, client)
        elsewhere = Browser(client, origin="https://evil.example")
        assert (await password_login(elsewhere, "root", PASSWORD))[0] == 403
        _s, made, _ = await admin.post(
            "/api/v1/admin/settings/users", {"username": "eve", "role": "member"}
        )
        token = made["link"].split("token=", 1)[1]
        ctx.store.use_password_link(token, hash_password(PASSWORD))
        ctx.store.set_member_status(made["account"]["member_id"], "disabled")
        status, body, _ = await password_login(Browser(client), "eve", PASSWORD)
        assert status == 403 and body["error"]["code"] == "member_disabled"


@pytest.mark.asyncio
async def test_password_sign_in_is_gone_when_turned_off(tmp_path: Path) -> None:
    raw = raw_config()
    raw["auth"]["local_login"] = False
    from kiro_crew.kirocrew_server.config import parse_config
    from kiro_crew.kirocrew_server.server import build_context

    ctx = build_context(parse_config(raw, tmp_path), clock=Clock())
    try:
        async with running(ctx) as client:
            assert (await password_login(Browser(client), "root", PASSWORD))[0] == 404
            _s, info, _ = await Browser(client).get("/api/v1/info")
    finally:
        ctx.store.close()
    assert info["server"]["local_login"] is False


@pytest.mark.asyncio
async def test_a_member_changes_their_own_password(tmp_path: Path) -> None:
    ctx = fresh_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        admin = await admin_browser(ctx, client)
        body = {"current_password": "not it at all", "new_password": PASSWORD + " 2"}
        status, refused, _ = await admin.post("/api/v1/me/password", body)
        assert status == 403 and refused["error"]["code"] == "bad_credentials"
        body["current_password"] = PASSWORD
        # What someone who knew the old password could hold: another browser, a token.
        other = await password_login(Browser(client), "root", PASSWORD)
        assert other[0] == 200
        member_id = other[1]["member"]["id"]
        ctx.store.create_api_token(member_id, "taker")
        assert (await admin.post("/api/v1/me/password", body))[0] == 204
        assert (await admin.get("/api/v1/me"))[0] == 200
        sessions = ctx.store._all("SELECT * FROM web_sessions WHERE member_id = ?", (member_id,))
        assert len(sessions) == 1
        assert ctx.store.api_tokens(member_id) == []
        assert (await password_login(Browser(client), "root", PASSWORD + " 2"))[0] == 200

"""A harness's account sign-in for Kiro Crew Servers (``connected_servers.remote_login``).

The command's terminal is a scripted stand-in fed with output captured from
``claude setup-token`` 2.1.x, so these tests read the address and the token from
what the real command prints and never start a sign-in. One test runs a real
program in the real terminal.
"""

from __future__ import annotations

import json
import queue
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.agent_sdk.host_auth import CLAUDE_CODE_OAUTH_TOKEN_ENV, remote_logins
from kiro_crew.connected_servers import harness_sign_ins, remote_login
from kiro_crew.connected_servers.remote_login import (
    CANCELLED,
    DONE,
    FAILED,
    WAITING,
    RemoteLogin,
    RemoteLogins,
    plain_text,
    sign_in_address,
)
from kiro_crew.dashboard.handlers import connected_servers as ps
from kiro_crew.dashboard.handlers import harness_remote_login as routes
from kiro_crew.testing.synthetic_credentials import synth
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ADDRESS = "https://claude.ai/oauth/authorize?I6buIqCV1RQlWu5PBTvcHa4dG58hzGSwvu9FlYSCv0co"
#: The address as 2.1.353 printed it: an OSC 8 link, words split by cursor moves.
BANNER = (
    "\x1b[2GBrowser\x1b[10Gdidn't\x1b[17Gopen?\x1b[39m\r\r\n\r\r\n"
    f"\x1b]8;id=1db50tm;{ADDRESS}\x07\x1b[38;5;248m{ADDRESS}\x1b[39m\x1b]8;;\x07\r\r\n\r\r\n"
    "\x1b[2GPaste\x1b[8Gcode\x1b[13Ghere\x1b[18Gif\x1b[21Gprompted\r\r\n"
)


def _token() -> str:
    return "sk-ant-oat01-" + synth(40, seed=5)


class FakeTerminal:
    """Output the test feeds, input it can read back; ``b""`` once stopped."""

    def __init__(self) -> None:
        self.out: "queue.Queue[bytes]" = queue.Queue()
        self.typed: list[bytes] = []
        self.stopped = threading.Event()

    def feed(self, text: str) -> None:
        self.out.put(text.encode("utf-8"))

    def read(self) -> bytes:
        return self.out.get(timeout=FALLBACK_TIMEOUT_SECS)

    def write(self, data: bytes) -> None:
        self.typed.append(data)

    def stop(self) -> None:
        self.stopped.set()
        self.out.put(b"")


def _login(saved: dict[str, str]) -> RemoteLogin:
    declaration = remote_logins()["claude"]
    return RemoteLogin(
        harness="claude",
        env_name=declaration.remote_login_env,
        pattern=declaration.remote_login_pattern,
        argv=["claude", "setup-token"],
        save=lambda name, value: saved.update({name: value}),
    )


def _wait(login: RemoteLogin, state: str) -> None:
    with login._changed:
        assert login._changed.wait_for(
            lambda: login.state == state, timeout=FALLBACK_TIMEOUT_SECS
        ), login.view()


def test_claude_declares_its_account_sign_in() -> None:
    declaration = remote_logins()["claude"]
    assert declaration.remote_login_argv == ("claude", "setup-token")
    assert declaration.remote_login_env == CLAUDE_CODE_OAUTH_TOKEN_ENV
    assert CLAUDE_CODE_OAUTH_TOKEN_ENV in declaration.server_credential_env


def test_the_address_is_read_from_the_link_and_cursor_moves_read_as_spaces() -> None:
    assert sign_in_address(BANNER) == ADDRESS
    assert "Paste code here if prompted" in " ".join(plain_text(BANNER).split())
    assert sign_in_address("no address here") == ""


def test_a_sign_in_keeps_the_token_and_never_shows_it() -> None:
    saved: dict[str, str] = {}
    login, terminal = _login(saved), FakeTerminal()
    RemoteLogins().begin(login, terminal)  # type: ignore[arg-type]
    terminal.feed(BANNER)
    login.wait_for_address(timeout=FALLBACK_TIMEOUT_SECS)
    assert login.view() == {"id": login.id, "harness": "claude", "state": WAITING, "url": ADDRESS}

    login.send_code("  the-code#the-state \n")
    assert terminal.typed == [b"the-code#the-state", b"\r"]
    token = _token()
    terminal.feed(f"\r\r\n\x1b[2GYour OAuth token:\r\r\n\x1b[2G{token}\x1b[39m\r\r\n")
    _wait(login, DONE)
    assert saved == {CLAUDE_CODE_OAUTH_TOKEN_ENV: token}
    assert token not in json.dumps(login.view())
    assert login._output == "" and terminal.stopped.is_set()


def test_a_refused_code_ends_the_sign_in_with_the_commands_reason() -> None:
    saved: dict[str, str] = {}
    login, terminal = _login(saved), FakeTerminal()
    RemoteLogins().begin(login, terminal)  # type: ignore[arg-type]
    terminal.feed(BANNER)
    terminal.feed("\x1b[3G\u2718 OAuth error: That code wasn't accepted.\r\r\n")
    _wait(login, FAILED)
    assert login.view()["error"] == "That code wasn't accepted."
    assert saved == {}


def test_a_command_that_ends_without_a_token_fails_and_a_new_sign_in_stops_the_old() -> None:
    saved: dict[str, str] = {}
    logins = RemoteLogins()
    first, first_terminal = _login(saved), FakeTerminal()
    logins.begin(first, first_terminal)  # type: ignore[arg-type]
    second, second_terminal = _login(saved), FakeTerminal()
    logins.begin(second, second_terminal)  # type: ignore[arg-type]
    assert first.state == CANCELLED and first_terminal.stopped.is_set()
    assert logins.get("claude", first.id) is None
    assert logins.get("claude", second.id) is second
    second_terminal.out.put(b"")
    _wait(second, FAILED)
    assert saved == {}


def test_a_remote_profile_finds_agent_harness_keys_and_the_kept_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.config.paths import config_dir
    from kiro_crew.secrets.vault import SecretVault

    token, deepseek = _token(), synth(32, seed=9)
    vault = SecretVault(config_dir())
    vault.set_sync(CLAUDE_CODE_OAUTH_TOKEN_ENV, token)
    vault.set_sync("DEEPSEEK_HARNESS_API_KEY", deepseek)
    monkeypatch.setattr(
        harness_sign_ins,
        "_agent_env_maps",
        lambda: {"deepseek": "deepseek_env"},
    )

    class Agent:
        deepseek_env = {"DEEPSEEK_API_KEY": "secret://DEEPSEEK_HARNESS_API_KEY"}

    class Config:
        agent = Agent()

    from kiro_crew.config import loader

    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: Config()))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    names = harness_sign_ins.sign_in_names({"claude": ["ANTHROPIC_API_KEY"]})
    assert names["claude"] == ["ANTHROPIC_API_KEY", CLAUDE_CODE_OAUTH_TOKEN_ENV]
    assert names["deepseek"] == ["DEEPSEEK_API_KEY"]
    assert harness_sign_ins.local_env("claude", names["claude"]) == {
        CLAUDE_CODE_OAUTH_TOKEN_ENV: token
    }
    assert harness_sign_ins.local_env("deepseek", names["deepseek"]) == {
        "DEEPSEEK_API_KEY": deepseek
    }
    local = harness_sign_ins.local_names(names)
    assert local["claude"] == [CLAUDE_CODE_OAUTH_TOKEN_ENV]
    assert local["deepseek"] == ["DEEPSEEK_API_KEY"]
    assert "kiro" not in local


@pytest.mark.asyncio
async def test_routes_run_the_sign_in_and_forget_the_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.config.paths import config_dir
    from kiro_crew.dashboard.route_access import ROUTES
    from kiro_crew.secrets.vault import SecretVault

    operations: list[tuple[str, str, str]] = []
    owner = [True]

    async def gate(request: web.Request, operation: str) -> Any:
        operations.append((request.method, request.match_info.route.resource.canonical, operation))
        return None if owner[0] else web.json_response({"code": "owner_only"}, status=403)

    monkeypatch.setattr(routes, "_gate", gate)
    monkeypatch.setattr(remote_login, "resolve_command", lambda argv: list(argv))
    terminal = FakeTerminal()
    terminal.feed(BANNER)
    real_begin = RemoteLogins.begin
    monkeypatch.setattr(
        RemoteLogins, "begin", lambda self, login: real_begin(self, login, terminal)
    )
    app = web.Application()
    routes.install(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        async with client.get("/api/harness-remote-login") as r:
            assert (await r.json())["harnesses"]["claude"] == {
                "env": CLAUDE_CODE_OAUTH_TOKEN_ENV,
                "signedIn": False,
            }
        async with client.post("/api/harness-remote-login/codex") as r:
            assert r.status == 404
        async with client.post("/api/harness-remote-login/claude") as r:
            login = (await r.json())["login"]
        assert login["state"] == WAITING and login["url"] == ADDRESS
        base = f"/api/harness-remote-login/claude/{login['id']}"
        async with client.post(base + "/code", json={"code": "a\nb"}) as r:
            assert r.status == 400
        async with client.post(base + "/code", json={"code": "the-code"}) as r:
            assert r.status == 200
        assert terminal.typed == [b"the-code", b"\r"]
        token = _token()
        terminal.feed(token + "\r\n")
        for _ in range(100):
            async with client.get(base) as r:
                body = await r.json()
            if body["login"]["state"] == DONE:
                break
            await __import__("asyncio").sleep(0.05)
        assert body["login"]["state"] == DONE and token not in json.dumps(body)
        assert SecretVault(config_dir()).get(CLAUDE_CODE_OAUTH_TOKEN_ENV).reveal() == token
        async with client.get("/api/harness-remote-login") as r:
            assert (await r.json())["harnesses"]["claude"]["signedIn"] is True
        async with client.delete("/api/harness-remote-login/claude") as r:
            assert await r.json() == {"removed": True}
        assert SecretVault(config_dir()).get(CLAUDE_CODE_OAUTH_TOKEN_ENV) is None
        async with client.get(base + "x") as r:
            assert r.status == 404
        async with client.delete(base) as r:
            assert r.status == 200
        owner[0] = False
        async with client.post("/api/harness-remote-login/claude") as r:
            assert r.status == 403
    finally:
        await client.close()
    for method, canonical, operation in operations:
        assert ROUTES[(method, canonical)].action == operation, canonical
    assert ps._gate is not routes._gate


# -- when the command, the vault or the person lets it down ------------------------------------


def test_a_token_the_vault_would_not_take_is_said_and_never_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def refuse(_name: str, value: str) -> None:
        raise OSError(f"disk full while writing {value}")

    login, terminal = _login({}), FakeTerminal()
    login.save = refuse
    login.start(terminal)  # type: ignore[arg-type]
    token = _token()
    terminal.feed(BANNER + token + "\r\n")
    _wait(login, FAILED)
    assert login.view()["error"] == "The token could not be saved to Secrets."
    assert token not in caplog.text and token not in json.dumps(login.view())


def test_a_sign_in_nobody_finished_is_ended_when_it_is_next_looked_at() -> None:
    now = [0.0]
    login, terminal = _login({}), FakeTerminal()
    login.clock = lambda: now[0]
    logins = RemoteLogins()
    logins.begin(login, terminal)  # type: ignore[arg-type]
    terminal.feed(BANNER)
    _wait(login, WAITING)
    now[0] = remote_login.LOGIN_TTL_SECONDS + 1
    found = logins.get("claude", login.id)
    assert found is login and login.state == FAILED and "too long" in login.error
    assert terminal.stopped.is_set()
    # A code typed after that goes nowhere.
    login.send_code("late")
    assert terminal.typed == []


def test_the_gateway_going_down_ends_the_sign_ins_in_progress() -> None:
    login, terminal = _login({}), FakeTerminal()
    logins = RemoteLogins()
    logins.begin(login, terminal)  # type: ignore[arg-type]
    logins.stop_all()
    assert login.state == CANCELLED and terminal.stopped.is_set()
    assert logins.get("claude", login.id) is None


def test_a_harness_that_is_not_installed_is_said_before_anything_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(remote_login.shutil, "which", lambda _name: None)
    with pytest.raises(remote_login.RemoteLoginError, match="claude is not installed") as raised:
        remote_login.resolve_command(("claude", "setup-token"))
    assert raised.value.code == "NOT_INSTALLED"
    monkeypatch.setattr(remote_login.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(remote_login.sys, "platform", "linux")
    assert remote_login.resolve_command(("claude", "x")) == ["/bin/claude", "x"]
    monkeypatch.setattr(remote_login.shutil, "which", lambda name: f"C:\\{name}.CMD")
    monkeypatch.setattr(remote_login.sys, "platform", "win32")
    assert remote_login.resolve_command(("claude", "x"))[1:] == ["/d", "/c", "C:\\claude.CMD", "x"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows runs it in a ConPTY")
def test_the_real_command_runs_in_a_terminal_and_its_token_is_kept(tmp_path: Path) -> None:
    """No stand-in terminal: a program that, like the harness, insists on a tty."""
    token = _token()
    program = tmp_path / "setup_token.py"
    program.write_text(
        "import os, sys\n"
        "assert sys.stdin.isatty() and os.get_terminal_size().columns > 200\n"
        f"print('Open {ADDRESS}', flush=True)\n"
        "code = input('Paste code here > ')\n"
        f"print({token!r} if code == 'the-code' else 'no')\n",
        encoding="utf-8",
    )
    saved: dict[str, str] = {}
    login = _login(saved)
    login.argv = [sys.executable, "-I", str(program)]
    login.start()
    try:
        _wait(login, WAITING)
        assert login.view()["url"] == ADDRESS
        login.send_code("the-code")
        _wait(login, DONE)
    finally:
        login.stop()
    assert saved == {CLAUDE_CODE_OAUTH_TOKEN_ENV: token}

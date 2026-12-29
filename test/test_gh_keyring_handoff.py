"""The gateway hands its own sandboxed ``gh`` the token ``gh`` keeps in the keyring.

Sandboxed commands cannot reach the session bus, so a ``gh`` the gateway runs in a
sandbox cannot read a keyring-stored sign-in by itself. For the gateway's own ``gh``
spawns (the source-provider runner, the private app-source fetch) the gateway reads that
one token outside the sandbox and passes it on in ``GH_TOKEN`` / ``GH_ENTERPRISE_TOKEN``.
The suite's guard stubs the keyring read for every test; these tests call the real one
against a recorded fake bus connection.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import source_corpus

from kiro_crew import dbus_client, gh_keyring_handoff, platform_compat

_REAL_KEYRING_TOKEN = gh_keyring_handoff._keyring_token

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the hand-off reads the Linux Secret Service"
)

_HOSTS_FILE_TOKEN = """github.com:
    users:
        octo:
            oauth_token: gho_file
    git_protocol: https
    oauth_token: gho_file
    user: octo
"""
_HOSTS_KEYRING = """github.com:
    users:
        octo:
    git_protocol: https
    user: octo
ghe.example.com:
    oauth_token: ghe_file
    user: octo
"""


# What gh's own config says.


def test_a_file_token_is_found_for_its_host_only() -> None:
    assert gh_keyring_handoff.config_holds_token(_HOSTS_FILE_TOKEN, "github.com")
    assert not gh_keyring_handoff.config_holds_token(_HOSTS_FILE_TOKEN, "ghe.example.com")


def test_a_keyring_login_has_no_file_token_at_the_host_level() -> None:
    assert not gh_keyring_handoff.config_holds_token(_HOSTS_KEYRING, "github.com")
    assert gh_keyring_handoff.config_holds_token(_HOSTS_KEYRING, "ghe.example.com")


def test_a_token_nested_under_a_user_does_not_count_for_the_host() -> None:
    text = "github.com:\n    users:\n        octo:\n            oauth_token: x\n    user: octo\n"
    assert not gh_keyring_handoff.config_holds_token(text, "github.com")


def test_an_empty_or_unknown_file_has_no_token() -> None:
    assert not gh_keyring_handoff.config_holds_token("", "github.com")
    assert not gh_keyring_handoff.config_holds_token("not: yaml: at all", "github.com")


# When the hand-off runs.


@pytest.fixture
def gh_home(tmp_path: Path) -> Path:
    (tmp_path / "gh").mkdir()
    return tmp_path


def _env(gh_home: Path, hosts: str | None, **extra: str) -> dict[str, str]:
    if hosts is not None:
        (gh_home / "gh" / "hosts.yml").write_text(hosts, encoding="utf-8")
    return {"GH_CONFIG_DIR": str(gh_home / "gh"), **extra}


@pytest.fixture
def keyring(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    def token(host: str, environ: Any) -> str:
        asked.append(host)
        return "gho_keyring"

    monkeypatch.setattr(gh_keyring_handoff, "_keyring_token", token)
    return asked


def test_a_keyring_login_hands_github_com_its_token(gh_home: Path, keyring: list[str]) -> None:
    env = _env(gh_home, _HOSTS_KEYRING)
    assert gh_keyring_handoff.gh_keyring_token_env("github.com", env) == {"GH_TOKEN": "gho_keyring"}
    assert keyring == ["github.com"]


def test_an_enterprise_cloud_tenant_gets_gh_token(gh_home: Path, keyring: list[str]) -> None:
    env = _env(gh_home, "acme.ghe.com:\n    user: octo\n")
    assert gh_keyring_handoff.gh_keyring_token_env("acme.ghe.com", env) == {
        "GH_TOKEN": "gho_keyring"
    }
    assert keyring == ["acme.ghe.com"]


def test_an_enterprise_host_gets_the_enterprise_variable(gh_home: Path, keyring: list[str]) -> None:
    env = _env(gh_home, "ghe2.example.com:\n    user: octo\n")
    assert gh_keyring_handoff.gh_keyring_token_env("ghe2.example.com", env) == {
        "GH_ENTERPRISE_TOKEN": "gho_keyring"
    }


@pytest.mark.parametrize(
    "hosts, extra",
    [
        (_HOSTS_FILE_TOKEN, {}),
        (_HOSTS_KEYRING, {"GH_TOKEN": "already"}),
        (_HOSTS_KEYRING, {"GITHUB_TOKEN": "already"}),
    ],
    ids=["file-token", "gh-token-env", "github-token-env"],
)
def test_a_token_the_child_already_has_means_no_keyring_read(
    gh_home: Path, keyring: list[str], hosts: str, extra: dict[str, str]
) -> None:
    assert (
        gh_keyring_handoff.gh_keyring_token_env("github.com", _env(gh_home, hosts, **extra)) == {}
    )
    assert keyring == []


def test_off_linux_nothing_is_read(
    gh_home: Path, keyring: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    assert gh_keyring_handoff.gh_keyring_token_env("github.com", _env(gh_home, None)) == {}
    assert keyring == []


# The keyring read itself, against a recorded connection.


class _Conn:
    def __init__(
        self, items: list[str], secret: object, *, locked: bool = False, reply: object = None
    ) -> None:
        self.calls: list[tuple[str, str, str, tuple]] = []
        self.items = items
        self.secret = secret
        self.locked = locked
        # A whole GetSecret reply body, instead of the (oayays) struct around *secret*.
        self.reply = reply
        self.closed = False

    def call(
        self, dest, path, interface, member, signature="", args=(), *, deadline
    ):  # noqa: ANN001, ANN201
        self.calls.append((path, interface, member, tuple(args)))
        if member == "OpenSession":
            return (None, "/org/freedesktop/secrets/session/s1")
        if member == "SearchItems":
            return ([], self.items) if self.locked else (self.items, [])
        if member == "GetSecret":
            if self.reply is not None:
                return (self.reply,)
            return (("/s", b"", self.secret, "text/plain"),)
        return ()

    def close(self) -> None:
        self.closed = True


def _with_bus(monkeypatch: pytest.MonkeyPatch, conn: _Conn) -> None:
    monkeypatch.setattr(dbus_client, "connect", lambda address, **kw: conn)


def test_the_read_asks_for_gh_s_own_item_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn(["/org/freedesktop/secrets/collection/login/1"], b"gho_keyring")
    _with_bus(monkeypatch, conn)
    env = {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/7/bus"}
    assert _REAL_KEYRING_TOKEN("github.com", env) == "gho_keyring"
    members = [c[2] for c in conn.calls]
    assert members == ["OpenSession", "SearchItems", "GetSecret", "Close"]
    assert conn.calls[1][3] == ({"service": "gh:github.com", "username": ""},)
    assert "Unlock" not in members
    assert conn.closed


def test_a_locked_item_is_never_read_or_unlocked(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn(["/item"], b"gho_keyring", locked=True)
    _with_bus(monkeypatch, conn)
    assert _REAL_KEYRING_TOKEN("github.com", {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/b"}) == ""
    # The one read loop walks every candidate bus (the explicit address, then
    # the per-user fallback), so a pass may repeat; what never happens on any
    # pass is reading or unlocking the locked item.
    members = [c[2] for c in conn.calls]
    assert "GetSecret" not in members
    assert "Unlock" not in members
    assert conn.closed


@pytest.mark.parametrize("secret", [b"", b"has space", b"\xff\xfe", "not-bytes", b"x" * 2000])
def test_a_secret_that_is_not_a_token_is_dropped(
    monkeypatch: pytest.MonkeyPatch, secret: object
) -> None:
    _with_bus(monkeypatch, _Conn(["/item"], secret))
    assert _REAL_KEYRING_TOKEN("github.com", {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/b"}) == ""


@pytest.mark.parametrize("error", ["DBusConnectError", "DBusNoListener"])
def test_no_bus_means_no_token(error: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(address: str, **kw: Any) -> Any:
        raise getattr(dbus_client, error)("nothing")

    monkeypatch.setattr(dbus_client, "connect", refuse)
    assert _REAL_KEYRING_TOKEN("github.com", {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/b"}) == ""


def test_a_failing_bus_call_means_no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn(["/item"], b"gho")

    def broken(*args: Any, **kw: Any) -> Any:
        raise dbus_client.DBusRemoteError("org.freedesktop.DBus.Error.ServiceUnknown")

    conn.call = broken  # type: ignore[method-assign]
    _with_bus(monkeypatch, conn)
    assert _REAL_KEYRING_TOKEN("github.com", {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/b"}) == ""
    assert conn.closed


@pytest.mark.parametrize("reply", [("/s", b""), 5, {"a": "b"}], ids=["short", "int", "dict"])
def test_a_reply_of_the_wrong_shape_means_no_token(
    monkeypatch: pytest.MonkeyPatch, reply: object
) -> None:
    conn = _Conn(["/item"], b"gho", reply=reply)
    _with_bus(monkeypatch, conn)
    try:
        token = _REAL_KEYRING_TOKEN("github.com", {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/b"})
    except LookupError as exc:
        pytest.fail(f"an unreadable reply escaped as {exc!r}")
    assert token == ""
    assert conn.closed


# The gateway's own gh spawns carry it, and nothing else does.


def test_only_the_two_gateway_gh_spawns_ask_for_the_token() -> None:
    """The hand-off reaches the source-provider ``gh`` child (standard tier) and the
    private app-source fetch's ``gh`` step (strict tier, which already passes that
    token to git). No agent shell, MCP server or other sandboxed child is handed it."""
    import ast

    root = Path(gh_keyring_handoff.__file__).resolve().parent
    callers: set[str] = set()
    for path, _text, tree in source_corpus.parsed_candidates(
        require_any=("gh_keyring_token_env",), skip_syntax_errors=False
    ):
        if path.name == "gh_keyring_handoff.py":
            continue
        for node in ast.walk(tree):
            name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)
            if name == "gh_keyring_token_env":
                callers.add(path.relative_to(root).as_posix())
    assert callers == {"dashboard/source_providers/runner.py", "apps/registry_pipeline/checkout.py"}


@pytest.mark.asyncio
async def test_the_source_provider_gh_child_gets_the_keyring_token(
    monkeypatch: pytest.MonkeyPatch, keyring: list[str], tmp_path: Path
) -> None:
    from kiro_crew.dashboard.source_providers import runner

    monkeypatch.setenv("GH_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    seen: dict[str, Any] = {}

    async def wrap(argv, *, mode="standard", env=None, _prepare=None):  # noqa: ANN001, ANN202
        seen["mode"] = mode
        seen["env"] = dict(env or {})
        raise RuntimeError("stop after the wrap")

    monkeypatch.setattr(runner, "_resolve_provider_executable", lambda executable: "/usr/bin/gh")
    monkeypatch.setattr(runner, "sandboxed_spawn_argv_async", wrap)
    monkeypatch.setattr(runner, "_audit_provider_cli", lambda *a, **k: None)
    with pytest.raises(runner.SourceProviderError):
        await runner._run_provider("gh", "api", "user", parse=lambda *a: None)
    assert seen["mode"] == "standard"
    assert seen["env"]["GH_TOKEN"] == "gho_keyring"
    assert keyring == ["github.com"]


@pytest.mark.asyncio
async def test_the_source_provider_glab_child_is_not_handed_a_gh_token(
    monkeypatch: pytest.MonkeyPatch, keyring: list[str]
) -> None:
    from kiro_crew.dashboard.source_providers import runner

    seen: dict[str, Any] = {}

    async def wrap(argv, *, mode="standard", env=None, _prepare=None):  # noqa: ANN001, ANN202
        seen["env"] = dict(env or {})
        raise RuntimeError("stop after the wrap")

    monkeypatch.setattr(runner, "_resolve_provider_executable", lambda executable: "/usr/bin/glab")
    monkeypatch.setattr(runner, "sandboxed_spawn_argv_async", wrap)
    monkeypatch.setattr(runner, "_audit_provider_cli", lambda *a, **k: None)
    with pytest.raises(runner.SourceProviderError):
        await runner._run_provider("glab", "api", "user", host="gitlab.com", parse=lambda *a: None)
    assert "GH_TOKEN" not in seen["env"]
    assert keyring == []

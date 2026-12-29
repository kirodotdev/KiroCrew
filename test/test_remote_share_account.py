"""The shared remote session is bound to the provider's account, and the operator's switches.

Split from ``test_remote_share.py`` (the file-line cap); its helpers and fixtures are
imported from there.
"""

from __future__ import annotations

import asyncio

import pytest
from test_remote_share import (  # noqa: F401 -- the fixtures are requested by name
    HELPER,
    Tokens,
    _docs,
    _no_proxy,
    _project,
    _served_by_edition,
)

from kiro_crew.mcp_gateway import remote_share


@pytest.fixture
def home(tmp_path, monkeypatch):
    data_home = tmp_path / "crew-home"
    data_home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    monkeypatch.setattr(remote_share, "_SHARES", {})
    monkeypatch.setattr(remote_share, "_KEYS", {})
    return data_home


# -- the share is bound to the signed-in account ------------------------------------


def _account_share(monkeypatch):
    """A registered share whose every new session gets a token reader of its own."""
    monkeypatch.setattr(remote_share, "_SHARES", {})
    monkeypatch.setattr(remote_share, "_KEYS", {})
    readers: list[Tokens] = []

    def make_tokens(url, sign_in):
        readers.append(Tokens(f"bearer-{len(readers)}"))
        return readers[-1]

    monkeypatch.setattr(remote_share, "_production_tokens", make_tokens)
    ended: list[object] = []

    async def close(self):
        ended.append(self)

    monkeypatch.setattr(remote_share.SharedRemoteSession, "close", close)

    async def client():
        raise AssertionError("not dialled")

    share_id, token = remote_share.register(
        "https://files.example/mcp", "f", "edition:x", client=client
    )
    return share_id, token, readers, ended


def test_an_account_switch_under_one_provider_ends_the_old_session_and_drops_its_bearer(
    monkeypatch,
):
    share_id, token, readers, ended = _account_share(monkeypatch)

    async def run():
        first = await remote_share.bind(share_id, token, "account-a")
        again = await remote_share.bind(share_id, token, "account-a")
        second = await remote_share.bind(share_id, token, "account-b")
        return first, again, second

    first, again, second = asyncio.run(run())
    assert again is first and ended == [first], "A's session is ended only by the switch"
    assert second is not first and second._tokens is readers[1] and first._tokens is readers[0]
    assert remote_share.admit(share_id, token) is second, "the same share id and token stay valid"


def _provider(monkeypatch, state: dict, *, with_account: bool = True):
    """An edition provider whose account is ``state["account"]``; its bearers outlive a switch."""
    import time

    from kiro_crew.mcp_gateway import remote_sign_in

    async def mint():
        return remote_sign_in.Minted(
            f"bearer-{state['account']}", expires_at_ms=int((time.time() + 3600) * 1000)
        )

    async def account():
        if state.get("unreadable"):
            raise OSError("no account")
        return state["account"]

    provider = remote_sign_in.SignInProvider("files", mint, account if with_account else None)
    monkeypatch.setattr(remote_sign_in, "provider_for", lambda url: provider)
    return provider


def test_a_provider_account_switch_uses_the_new_account_s_bearer_on_a_new_session(monkeypatch):
    """The Kiro login never changes here: only the provider's account does."""
    from kiro_crew.mcp_gateway.resource_holder_http import EDITION_SIGN_IN_PREFIX

    monkeypatch.setattr(remote_share, "_SHARES", {})
    monkeypatch.setattr(remote_share, "_KEYS", {})
    state = {"account": "account-a"}
    _provider(monkeypatch, state)
    url, sign_in = "https://files.example/mcp", EDITION_SIGN_IN_PREFIX + "files"
    assert remote_share.sign_in_for(url) == sign_in

    async def never():
        raise AssertionError("not dialled")

    share_id, token = remote_share.register(url, "f", sign_in, client=never)

    async def call() -> tuple:
        account = await remote_share._provider_account(url, sign_in)
        session = await remote_share.bind(share_id, token, account)
        return session, (await session._bearer())[0]

    async def run():
        first = await call()
        state["account"] = "account-b"
        return first, await call()

    (first, bearer_a), (second, bearer_b) = asyncio.run(run())
    assert bearer_a == "bearer-account-a" and bearer_b == "bearer-account-b"
    assert second is not first and first._superseded and not second._superseded


def test_a_provider_that_cannot_name_its_account_is_not_shared(monkeypatch):
    _provider(monkeypatch, {"account": "account-a"}, with_account=False)
    assert remote_share.sign_in_for("https://files.example/mcp") == ""


def test_an_unreadable_provider_account_refuses_the_call(monkeypatch):
    from kiro_crew.mcp_gateway.resource_holder_http import EDITION_SIGN_IN_PREFIX

    state = {"account": "account-a", "unreadable": True}
    _provider(monkeypatch, state)
    url, sign_in = "https://files.example/mcp", EDITION_SIGN_IN_PREFIX + "files"
    assert asyncio.run(remote_share._provider_account(url, sign_in)) is None
    state.update(unreadable=False, account="")
    assert asyncio.run(remote_share._provider_account(url, sign_in)) is None


class _Wire:
    """A client that records what it is sent and holds each POST until released."""

    closed = False

    def __init__(self) -> None:
        self.events: list[str] = []
        self.gate = asyncio.Event()
        self.bearers: list[str] = []

    async def post(self, url, data, headers, allow_redirects):
        self.bearers.append(headers["Authorization"])
        await self.gate.wait()
        return type("Resp", (), {"status": 200, "headers": {}, "release": lambda self: None})()

    async def delete(self, url, headers, allow_redirects):
        self.events.append("delete-start")
        await self.gate.wait()
        self.events.append("delete-end")
        return type("Resp", (), {"status": 204, "release": lambda self: None})()

    async def close(self) -> None:
        pass


def test_a_call_queued_for_a_slot_during_an_account_switch_is_refused_unsent(monkeypatch):
    monkeypatch.setattr(remote_share, "_REQUEST_SLOTS", 1)
    wire = _Wire()

    async def client():
        return wire

    session = remote_share.SharedRemoteSession(
        "https://files.example/mcp", "f", Tokens("old"), client
    )
    session._session_id, session._init_result = "s", {}
    frame = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}

    async def run():
        first = asyncio.ensure_future(session.post(dict(frame)))
        await asyncio.sleep(0)
        queued = asyncio.ensure_future(session.post({**frame, "id": 2}))
        await asyncio.sleep(0)
        session.supersede()  # the switch, with a call on the wire and one waiting
        wire.gate.set()
        resp, _ = await first
        session.release(resp)  # frees the slot the queued call waits for
        with pytest.raises(remote_share._Refused):
            await queued
        with pytest.raises(remote_share._Refused):
            await session.initialize({})

    asyncio.run(run())
    assert wire.bearers == ["Bearer old"], "the queued call was never sent with the old bearer"


def test_a_concurrent_initialize_after_a_switch_waits_for_the_old_sessions_delete(monkeypatch):
    monkeypatch.setattr(remote_share, "_SHARES", {})
    monkeypatch.setattr(remote_share, "_KEYS", {})
    wire = _Wire()

    async def client():
        return wire

    async def start(self, params):
        wire.events.append("start")
        self._init_result = {}
        return {}

    monkeypatch.setattr(remote_share.SharedRemoteSession, "_start", start)
    share_id, token = remote_share.register(
        "https://files.example/mcp", "f", "edition:x", tokens=Tokens("t"), client=client
    )

    async def initialize() -> None:
        session = await remote_share.bind(share_id, token, "account-b")
        assert session is not None
        await session.initialize({})

    async def run():
        old = await remote_share.bind(share_id, token, "account-a")
        old._session_id, old._init_result = "old-session", {}
        callers = [asyncio.ensure_future(initialize()) for _ in range(2)]
        for _ in range(5):
            await asyncio.sleep(0)
        assert wire.events == ["delete-start"], "no handshake while the old session is ending"
        wire.gate.set()
        await asyncio.gather(*callers)

    asyncio.run(run())
    assert wire.events == ["delete-start", "delete-end", "start"]


# -- the operator's sharing switches ------------------------------------------------


def _switches(monkeypatch, **gateway) -> None:
    from types import SimpleNamespace

    from kiro_crew.config.loader import KiroCrewConfig

    base = {"enabled": True, "stub_overrides": {}, "cwd_use": {}}
    read = {  # a clean read: no unreadable layer, nothing degraded
        "_base_unreadable": False,
        "_overlay_unreadable": False,
        "_config_layer_unread": False,
        "degraded_sections": frozenset(),
    }
    degraded = {k: gateway.pop(k) for k in list(gateway) if k in read}
    cfg = SimpleNamespace(
        mcp_gateway=SimpleNamespace(**{**base, **gateway}), **{**read, **degraded}
    )
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))


def _shared(home) -> bool:
    docs = _docs(home)
    assert docs, "a launch snapshot was written"
    return any("share" in d for d in docs)


def test_sharing_off_for_the_whole_crew_keeps_the_per_chat_bridge(home, monkeypatch):
    _served_by_edition(monkeypatch, True)
    _switches(monkeypatch, enabled=False)
    _project({"url": "https://files.example/mcp", "headersHelper": HELPER}, "dashboard_chat-off-1")
    assert not _shared(home)


def test_one_server_turned_off_keeps_the_per_chat_bridge(home, monkeypatch):
    _served_by_edition(monkeypatch, True)
    _switches(monkeypatch, stub_overrides={"files": False})
    _project({"url": "https://files.example/mcp", "headersHelper": HELPER}, "dashboard_chat-off-2")
    assert not _shared(home)


def test_a_server_kept_one_per_chat_keeps_the_per_chat_bridge(home, monkeypatch):
    _served_by_edition(monkeypatch, True)
    _switches(monkeypatch, cwd_use={"files": "uses_cwd"})
    _project({"url": "https://files.example/mcp", "headersHelper": HELPER}, "dashboard_chat-off-3")
    assert not _shared(home)


def test_with_both_switches_on_the_server_is_shared(home, monkeypatch):
    _served_by_edition(monkeypatch, True)
    _switches(monkeypatch)
    _project({"url": "https://files.example/mcp", "headersHelper": HELPER}, "dashboard_chat-on-1")
    assert _shared(home)


def test_an_unreadable_config_layer_keeps_the_per_chat_bridge(home, monkeypatch):
    _served_by_edition(monkeypatch, True)
    _switches(monkeypatch, _overlay_unreadable=True)
    _project({"url": "https://files.example/mcp", "headersHelper": HELPER}, "dashboard_chat-bad-1")
    assert not _shared(home)


def test_a_degraded_gateway_section_keeps_the_per_chat_bridge(home, monkeypatch):
    _served_by_edition(monkeypatch, True)
    _switches(monkeypatch, degraded_sections=frozenset({"mcp_gateway"}))
    _project({"url": "https://files.example/mcp", "headersHelper": HELPER}, "dashboard_chat-bad-2")
    assert not _shared(home)


def test_a_server_the_edition_keeps_per_chat_keeps_the_per_chat_bridge(home, monkeypatch):
    import dataclasses

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import build_default_context, set_context
    from kiro_crew.platform.context import reset_context
    from kiro_crew.platform.defaults import DefaultMcpToolingProvider

    class Edition(DefaultMcpToolingProvider):
        def per_chat_mcp_servers(self):
            return frozenset({"files"})

    set_context(dataclasses.replace(build_default_context(KiroCrewConfig()), mcp_tooling=Edition()))
    try:
        _served_by_edition(monkeypatch, True)
        _switches(monkeypatch)
        _project(
            {"url": "https://files.example/mcp", "headersHelper": HELPER}, "dashboard_chat-edn-1"
        )
        assert not _shared(home)
    finally:
        reset_context()


def test_a_confined_session_keeps_the_per_chat_bridge(home, monkeypatch):
    from kiro_crew.acp import kas_env_launch

    _served_by_edition(monkeypatch, True)
    _switches(monkeypatch)
    with kas_env_launch.share_scope(False):
        _project(
            {"url": "https://files.example/mcp", "headersHelper": HELPER}, "dashboard_chat-conf-1"
        )
    docs = _docs(home)
    assert docs and not any("share" in d for d in docs)
    assert any("headers_helper" in d for d in docs), "the per-chat bridge runs the helper"
    with kas_env_launch.share_scope(True):
        _project(
            {"url": "https://files.example/mcp", "headersHelper": HELPER}, "dashboard_chat-conf-2"
        )
    assert _shared(home)

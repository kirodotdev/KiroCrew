"""The shared remote session is one per provider account, and the operator's switches.

Split from ``test_remote_share.py`` (the file-line cap); its helpers and fixtures are
imported from there.
"""

from __future__ import annotations

import asyncio
import json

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


# -- one share per (endpoint, sign-in, account) -------------------------------------

URL = "https://files.example/mcp"


async def _never():
    raise AssertionError("not dialled")


def _entry(monkeypatch, *, tokens=None, client=_never):
    """The share bridge entry of one (endpoint, sign-in), its shares made per account."""
    monkeypatch.setattr(remote_share, "_SHARES", {})
    monkeypatch.setattr(remote_share, "_KEYS", {})
    made: list[str] = []

    def make_tokens(url, sign_in, account):
        made.append(account)
        return Tokens(f"bearer-{account}")

    monkeypatch.setattr(remote_share, "_production_tokens", make_tokens)
    share_id, token = remote_share.register(URL, "f", "edition:x", tokens=tokens, client=client)
    return remote_share.admit(share_id, token), made


def test_each_account_gets_a_share_of_its_own_and_a_switch_closes_the_old_one_whole(monkeypatch):
    entry, made = _entry(monkeypatch)
    ended: list[object] = []

    async def close(self):
        self.shut()
        ended.append(self)

    monkeypatch.setattr(remote_share.SharedRemoteSession, "close", close)

    async def run():
        first = await remote_share._session_for(entry, "account-a")
        again = await remote_share._session_for(entry, "account-a")
        second = await remote_share._session_for(entry, "account-b")
        return first, again, second

    first, again, second = asyncio.run(run())
    assert again is first and ended == [first], "A's share is ended only by the switch"
    assert (first.account, second.account) == ("account-a", "account-b")
    assert second is not first and second._tokens is not first._tokens
    assert first._closed and not second._closed
    assert list(entry.sessions) == ["account-b"], "only the current account's share is kept"


def _provider(monkeypatch, state: dict, *, with_account: bool = True):
    """An edition provider whose account is ``state["account"]``; its bearers outlive a switch."""
    import time

    from kiro_crew.mcp_gateway import remote_sign_in

    state.setdefault("minted", [])

    async def mint():
        state["minted"].append(state["account"])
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


def test_a_share_mints_only_for_its_own_account(monkeypatch):
    """The Kiro login never changes here: only the provider's account does."""
    from kiro_crew.mcp_gateway.resource_holder_http import EDITION_SIGN_IN_PREFIX

    state = {"account": "account-a"}
    _provider(monkeypatch, state)
    sign_in = EDITION_SIGN_IN_PREFIX + "files"
    assert remote_share.sign_in_for(URL) == sign_in
    reader = remote_share._production_tokens(URL, sign_in, "account-a")

    async def run():
        first = (await reader()).access_token
        state["account"] = "account-b"
        with pytest.raises(remote_share._Refused) as refused:
            await reader()
        return first, refused.value.status

    first, status = asyncio.run(run())
    assert first == "bearer-account-a" and status == 503
    assert state["minted"] == ["account-a"], "no bearer of the other account was ever minted"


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
        self.gate = asyncio.Event()
        self.bearers: list[str] = []
        self.deletes = 0

    async def post(self, url, data, headers, allow_redirects):
        self.bearers.append(headers["Authorization"])
        await self.gate.wait()
        return type("Resp", (), {"status": 200, "headers": {}, "release": lambda self: None})()

    async def delete(self, url, headers, allow_redirects):
        self.deletes += 1
        return type("Resp", (), {"status": 204, "release": lambda self: None})()

    async def close(self) -> None:
        pass


def test_a_call_queued_for_a_slot_when_the_account_switches_is_failed_and_never_replayed(
    monkeypatch,
):
    monkeypatch.setattr(remote_share, "_REQUEST_SLOTS", 1)
    wire = _Wire()

    async def client():
        return wire

    entry, _made = _entry(monkeypatch, tokens=Tokens("old"), client=client)
    frame = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}

    async def run():
        session = await remote_share._session_for(entry, "account-a")
        session._session_id, session._init_result = "s", {}
        first = asyncio.ensure_future(session.post(dict(frame)))
        await asyncio.sleep(0)
        queued = asyncio.ensure_future(session.post({**frame, "id": 2}))
        await asyncio.sleep(0)
        # The switch, with a call on the wire and one waiting for its slot.
        await remote_share._session_for(entry, "account-b")
        wire.gate.set()
        resp, _ = await first
        session.release(resp)  # frees the slot the queued call waits for
        with pytest.raises(remote_share._Closed) as refused:
            await queued
        with pytest.raises(remote_share._Refused):
            await session.initialize({})
        return refused.value

    refused = asyncio.run(run())
    assert wire.bearers == ["Bearer old"], "the queued call was never sent, on either account"
    # What the caller is told: its session ended because the account changed, which its
    # bridge answers with a new session and no resend (not a plain 404).
    answer = remote_share._refusal_for(refused, None)
    assert answer.status == 404 and b"account_changed" in answer.body


def test_the_bridge_does_not_resend_a_call_whose_session_ended_with_the_account():
    import io
    import urllib.error

    from kiro_crew.kas_share_bridge import REFUSAL_HEADER, ShareBridge

    bridge = ShareBridge("http://x/", {}, server="f", out=io.BytesIO(), err=io.StringIO())

    def refusal(code: str) -> urllib.error.HTTPError:
        body = io.BytesIO(json.dumps({"error": "e", "code": code}).encode())
        return urllib.error.HTTPError("http://x/", 404, "n", {REFUSAL_HEADER: "1"}, body)  # type: ignore[arg-type]

    assert bridge.resends_after_renewal is True
    bridge._http_error_reason(refusal("account_changed"))
    assert bridge.resends_after_renewal is False
    bridge._http_error_reason(refusal("session_not_found"))
    assert bridge.resends_after_renewal is True, "an ordinary forgotten session is resent as before"


def test_a_concurrent_initialize_during_a_switch_is_bound_to_the_share_of_the_account_it_read(
    monkeypatch,
):
    from aiohttp import web
    from test_remote_share import Upstream

    async def run():
        import aiohttp

        upstream = Upstream()
        app = web.Application()
        app.router.add_route("*", "/mcp", upstream.handle)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

        async def client():
            return aiohttp.ClientSession()

        entry, _made = _entry(monkeypatch, tokens=Tokens(), client=client)
        entry.url = f"http://127.0.0.1:{port}/mcp"
        try:
            old = await remote_share._session_for(entry, "account-a")
            old.url = entry.url
            real_send, release = old._send, asyncio.Event()

            async def slow(*args, **kwargs):
                await release.wait()
                return await real_send(*args, **kwargs)

            monkeypatch.setattr(old, "_send", slow)
            reading_a = asyncio.ensure_future(old.initialize({}))  # read account A, then waits
            await asyncio.sleep(0)
            new = await remote_share._session_for(entry, "account-b")
            new.url = entry.url
            release.set()
            with pytest.raises(remote_share._Refused):
                await reading_a
            _result, sid = await new.initialize({})
            return old, new, sid, upstream
        finally:
            await runner.cleanup()
            for session in (old, new):
                if session._client is not None:
                    await session._client.close()

    old, new, sid, upstream = asyncio.run(run())
    assert new.caller(sid) is not None and old.caller(sid) is None
    assert not old._callers, "the call that read account A never got a session on B's share"
    assert len(upstream.sessions) == 1, "only B's share started an upstream session"


def test_a_401_re_mint_after_a_switch_does_not_mint_the_other_account_s_bearer(monkeypatch):
    from aiohttp import web
    from test_remote_share import Upstream

    from kiro_crew.mcp_gateway.resource_holder_http import EDITION_SIGN_IN_PREFIX

    state = {"account": "account-a"}
    _provider(monkeypatch, state)
    sign_in = EDITION_SIGN_IN_PREFIX + "files"

    async def run():
        import aiohttp

        upstream = Upstream()  # accepts no bearer the provider mints: every call is a 401
        app = web.Application()
        app.router.add_route("*", "/mcp", upstream.handle)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

        async def client():
            return aiohttp.ClientSession()

        session = remote_share.SharedRemoteSession(
            f"http://127.0.0.1:{port}/mcp",
            "f",
            remote_share._production_tokens(URL, sign_in, "account-a"),
            client,
            "account-a",
        )
        session._session_id, session._init_result = "s1", {}
        real_send = session._send

        async def send(*args, **kwargs):
            try:
                return await real_send(*args, **kwargs)
            finally:
                state["account"] = "account-b"  # the switch lands while the call is on the wire

        monkeypatch.setattr(session, "_send", send)
        frame = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        try:
            with pytest.raises(remote_share._Refused) as remint:
                await session.post(dict(frame))
            with pytest.raises(remote_share._Refused) as later:
                await session.post({**frame, "id": 2})  # a bearer read after the switch
            return remint.value.status, later.value.status, len(upstream.seen)
        finally:
            await runner.cleanup()
            if session._client is not None:
                await session._client.close()

    remint, later, sent = asyncio.run(run())
    assert (remint, later) == (503, 503), "both refused as an account change, not a 401"
    assert state["minted"] == ["account-a"], "the other account's bearer was never minted"
    assert sent == 1, "nothing was sent after the switch"


def _route_request(method: str, sid: str):
    from types import SimpleNamespace

    return SimpleNamespace(
        method=method,
        headers={"X-Crew-Share": "id", "X-Crew-Share-Token": "tok", "Mcp-Session-Id": sid},
        get=lambda key, default=None: True if key == "internal_auth" else default,
        transport=None,
    )


def test_a_bridge_delete_with_an_unreadable_account_still_ends_its_downstream_session(
    monkeypatch,
):
    from kiro_crew.dashboard import origin

    monkeypatch.setattr(origin, "request_is_unix_socket", lambda request: True)

    async def owner(request):
        return True

    monkeypatch.setattr(remote_share, "_peer_is_owner", owner)
    state: dict = {}
    entry, _made = _entry(monkeypatch, tokens=Tokens())
    monkeypatch.setattr(remote_share, "admit", lambda i, t: entry)

    async def account(url, sign_in):
        return "account-a" if "ok" in state else None

    monkeypatch.setattr(remote_share, "_provider_account", account)

    async def run():
        state["ok"] = True
        session = await remote_share._session_for(entry, "account-a")
        sid = session._new_caller()
        caller = session.caller(sid)
        caller.unsent.add("kc-share-queued")  # a call of it still waiting for a slot
        del state["ok"]  # from now on the provider's account cannot be read
        refused = await remote_share.handle(_route_request("POST", sid))
        deleted = await remote_share.handle(_route_request("DELETE", sid))
        return session, sid, caller, refused, deleted

    session, sid, caller, refused, deleted = asyncio.run(run())
    assert refused.status == 503, "a call cannot run without a readable account"
    assert deleted.status == 204 and caller.closed, "its queued calls stop being sent"
    assert session.caller(sid) is None, "its downstream session ended"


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


@pytest.mark.parametrize(
    ("requested", "running", "allowed"),
    [
        # The process runs confined though standard was asked for: the per-chat bridge.
        ("standard", "strict", False),
        # Asked strict, the process runs standard: the running tier decides.
        ("strict", "standard", True),
        # No running tier recorded (nothing spawned yet): the requested one is read.
        ("standard", "", True),
        ("strict", "", False),
    ],
)
def test_a_session_is_shared_by_the_tier_its_process_runs_at(
    tmp_path, monkeypatch, requested, running, allowed
):
    import contextlib

    from test_worker_agent_spawn_gate import _DEFAULT_SPEC_ON_DISK, AGENT_FILENAME

    import kiro_crew.config.paths as paths_mod
    from kiro_crew import agent, agent_state
    from kiro_crew.acp import kas_env_launch
    from kiro_crew.acp.harness import harness_for
    from kiro_crew.acp.types import ACP_BACKEND_KAS

    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: tmp_path)
    monkeypatch.setattr(agent_state, "config_dir", lambda: tmp_path)
    (tmp_path / AGENT_FILENAME).write_text(json.dumps(_DEFAULT_SPEC_ON_DISK), encoding="utf-8")
    agent._install_worker_agent()
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: tmp_path)
    monkeypatch.setattr(agent, "require_fork_governance", lambda a, w: None)
    seen: list[bool] = []

    @contextlib.contextmanager
    def scope(allowed_now):
        seen.append(allowed_now)
        yield

    monkeypatch.setattr(kas_env_launch, "share_scope", scope)
    harness = harness_for(ACP_BACKEND_KAS)
    harness.spawn_sandbox_mode = requested
    asyncio.run(
        harness.session_extras(
            "kirocrew-worker", work_dir=str(tmp_path / "wd"), sandbox_tier=running
        )
    )
    assert seen == [allowed]


@pytest.mark.parametrize("handed", [True, False])
def test_only_a_harness_that_takes_it_is_handed_the_running_tier(handed):
    from types import SimpleNamespace

    from kiro_crew.acp import runtime_session_setup
    from kiro_crew.acp.harness import SessionExtras

    seen: dict = {}

    async def session_extras(agent, **kw):
        seen.update(kw)
        return SessionExtras()

    runtime = SimpleNamespace(
        _spawn_sandbox_tier="strict",
        _sandbox_mode="standard",
        _agent_capabilities={},
        _harness=SimpleNamespace(session_extras=session_extras, takes_sandbox_tier=handed),
        _mcp_gateway_overlay=None,
        _work_dir=None,
        _refuse_if_loader_unreachable=lambda *_a: None,
    )
    asyncio.run(runtime_session_setup._kas_custom_agents(runtime, "a"))
    assert seen.get("sandbox_tier") == ("strict" if handed else None)


def test_the_kas_harness_takes_the_running_tier_and_others_do_not():
    from kiro_crew.acp.harness import harness_for

    assert getattr(harness_for("kas"), "takes_sandbox_tier", False) is True
    assert getattr(harness_for("codex"), "takes_sandbox_tier", False) is False

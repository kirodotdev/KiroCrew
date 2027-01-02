"""Remote resource holder sign-in through a url entry's own ``headersHelper``.

Split from ``test_mcp_resource_subscription_remote.py`` (whose fixtures and
helpers it uses) to keep each file under the line cap: the helper runner, the
sign-in key and reader that present its bearer, and the shared-link rules for
sessions whose helper or entry changes.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from typing import Any, Optional

import pytest
import pytest_asyncio
from fake_streamable_http_mcp_server import FakeStreamableHttpServer
from test_mcp_resource_subscription_remote import (
    SERVER,
    SESSION,
    URI,
    URI2,
    _Provider,
    _service,
    _subscribed,
    _Vault,
)

from kiro_crew.mcp_gateway import resource_holder_http as rh
from kiro_crew.mcp_gateway.resource_holder_http import RemoteEntry
from kiro_crew.mcp_gateway.resource_subscriptions import (
    EVENT_PAUSED,
    EVENT_UPDATED,
    REFUSED_GATEWAY_UNAVAILABLE,
    REFUSED_NOT_SIGNED_IN,
    RecordingSink,
    ResourceSubscriptionService,
    SubscribeRefused,
)
from kiro_crew.testing.wait import async_wait_until

#: Many cases here start a real helper interpreter: one worker runs them all, so
#: no two workers cold-start helpers at once.
pytestmark = pytest.mark.xdist_group("remote-mcp-helper-processes")

#: The holder runs an entry's headersHelper on POSIX hosts only (it runs none on
#: Windows), so the tests that need a helper bearer run there only.
_POSIX_HELPER = pytest.mark.skipif(
    sys.platform == "win32", reason="the holder runs no headersHelper on Windows"
)


@pytest_asyncio.fixture
async def server():
    fake = await FakeStreamableHttpServer().start()
    yield fake
    await fake.stop()


@pytest.fixture(autouse=True)
def _no_leftover_links():
    yield
    assert not rh._LINKS, "a remote link outlived its holders"


def _helper_entry(server_url: str, token: str) -> dict:
    import sys

    script = "import json; print(json.dumps({'Authorization': 'Bearer %s'}))" % token
    return {"url": server_url, "headersHelper": [sys.executable, "-c", script]}


@pytest.mark.asyncio
@_POSIX_HELPER
async def test_a_headers_helper_entry_subscribes_and_no_entry_is_not_signed_in(
    tmp_path, server, monkeypatch
):
    from kiro_crew.mcp_gateway import backend as gateway_backend

    launched: list[tuple[list, dict]] = []

    async def launcher(argv, env, backend_tmp, secret_env_keys=(), *, server="", **_kw):
        launched.append((list(argv), dict(env)))
        return list(argv), None, False  # the launcher's answer on a host with no sandbox

    monkeypatch.setattr(gateway_backend, "_sandboxed_backend_argv", launcher)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "must-not-reach-the-helper")
    sink, vault = RecordingSink(), _Vault()
    entry = _helper_entry(server.url, "tok-1")
    service = _service(tmp_path, sink, vault, entry)
    service._remote_tokens = rh.provider_token_reader
    await service.start()
    try:
        await _subscribed(service)  # the in-tree sign-in source: the entry's own helper
        assert "Bearer tok-1" in server.auths
        # The helper ran through the gateway's sandboxed launcher for stdio servers,
        # with its env scrub and the target url set by Kiro Crew.
        assert launched and launched[0][0] == entry["headersHelper"]
        env = launched[0][1]
        assert env["KIROCREW_MCP_TARGET_URL"] == server.url
        assert "AWS_SECRET_ACCESS_KEY" not in env
        server.push(URI)
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, URI))
    finally:
        await service.close()
    # The same server with no helper (and no edition provider): not signed in.
    sink2 = RecordingSink()
    service2 = _service(tmp_path / "b", sink2, vault, {"url": server.url})
    service2._remote_tokens = rh.provider_token_reader
    await service2.start()
    try:
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribed(service2, uri=URI2)
        assert refused.value.code == REFUSED_NOT_SIGNED_IN
    finally:
        await service2.close()


@pytest.mark.asyncio
async def test_a_helper_is_never_run_unwrapped_where_a_sandbox_applies(monkeypatch):
    from kiro_crew.mcp_gateway import backend as gateway_backend
    from kiro_crew.mcp_gateway import remote_sign_in

    async def refused(*_a, **_kw):
        raise gateway_backend.BackendSandboxRefused("no sandbox on this host")

    async def must_not_spawn(*_a, **_kw):
        raise AssertionError("the helper was started outside the launcher")

    monkeypatch.setattr(gateway_backend, "_sandboxed_backend_argv", refused)
    monkeypatch.setattr(gateway_backend, "_spawn_backend_process", must_not_spawn)
    entry = _helper_entry("https://files.example/mcp", "tok-1")
    argv = remote_sign_in.helper_argv(entry["headersHelper"])
    assert argv is not None
    assert await remote_sign_in.run_helper("https://files.example/mcp", argv) is None


def _unwrapped_launcher(monkeypatch, *, windows_ok: bool = False) -> list[list[str]]:
    from kiro_crew.mcp_gateway import backend as gateway_backend

    if sys.platform == "win32" and not windows_ok:
        pytest.skip("the holder runs no headersHelper on Windows")

    launched: list[list[str]] = []

    async def launcher(argv, env, backend_tmp, secret_env_keys=(), *, server="", **_kw):
        launched.append(list(argv))
        return list(argv), None, False

    monkeypatch.setattr(gateway_backend, "_sandboxed_backend_argv", launcher)
    return launched


@pytest.mark.asyncio
async def test_a_helper_copied_onto_another_url_mints_nothing_for_this_one(monkeypatch):
    launched = _unwrapped_launcher(monkeypatch)
    url = "https://files.example/mcp"
    foreign = _helper_entry("https://other.example/mcp", "tok-1")

    async def lookup() -> Optional[RemoteEntry]:
        return rh.classify_entry(foreign)

    reader = rh.ProviderTokenReader(url, lookup)
    assert await reader() is None  # the entry is not this endpoint's
    assert launched == []  # and its helper never ran for it


@pytest.mark.asyncio
async def test_a_helper_that_prints_too_much_or_hangs_gives_no_bearer(monkeypatch, caplog):
    import logging
    import sys

    from kiro_crew.mcp_gateway import remote_sign_in

    _unwrapped_launcher(monkeypatch)
    url = "https://files.example/mcp"
    caplog.set_level(logging.DEBUG)
    big = "import json; print(json.dumps({'Authorization': 'Bearer secret-tok', 'x': 'y' * 20000}))"
    assert await remote_sign_in.run_helper(url, (sys.executable, "-c", big)) is None
    bad = "import sys; print('secret-tok not json'); sys.exit(0)"
    assert await remote_sign_in.run_helper(url, (sys.executable, "-c", bad)) is None
    failed = (
        "import json, sys; print(json.dumps({'Authorization': 'Bearer secret-tok'})); sys.exit(3)"
    )
    with pytest.raises(remote_sign_in.HelperFailed):  # no bearer; the caller backs off
        await remote_sign_in.run_helper(url, (sys.executable, "-c", failed))
    # The helper sleeps 30 s, so this deadline always expires first. Scoped to it:
    # the helper after it runs under the normal deadline.
    with monkeypatch.context() as short:
        short.setattr(remote_sign_in, "HELPER_TIMEOUT_SECS", 0.5)  # flake-ok: always expires
        slow = "import time; time.sleep(30)"
        with pytest.raises(remote_sign_in.HelperFailed):
            await remote_sign_in.run_helper(url, (sys.executable, "-c", slow))
    good = "import json; print(json.dumps({'Authorization': 'Bearer secret-tok'}))"
    minted = await remote_sign_in.run_helper(url, (sys.executable, "-c", good))
    assert minted is not None and minted.access_token == "secret-tok"
    assert "secret-tok" not in repr(minted)
    assert "secret-tok" not in caplog.text  # nothing a helper prints is logged


@pytest.mark.asyncio
async def test_a_helper_bearer_is_never_shared_across_owners_or_helpers(monkeypatch):
    _unwrapped_launcher(monkeypatch)
    url = "https://files.example/mcp"
    a, b = ("helper-a",), ("helper-b",)
    # Another helper, agent or checkout is another sign-in: another link and reader.
    key = rh.sign_in_key(url, "agent-a", "/w", a)
    assert key.startswith(rh.HELPER_SIGN_IN_PREFIX)
    assert key != rh.sign_in_key(url, "agent-a", "/w", b)
    assert key != rh.sign_in_key(url, "agent-b", "/w", a)
    assert key != rh.sign_in_key(url, "agent-a", "/v", a)
    assert rh.sign_in_key(url, "agent-a", "/w") == ""  # neither source: nothing to present
    assert rh.link_key(url, key) != rh.link_key(url, rh.sign_in_key(url, "agent-a", "/w", b))
    entry_a = rh.classify_entry(_helper_entry(url, "tok-a"))
    current = {"entry": entry_a}

    async def lookup() -> Optional[RemoteEntry]:
        return current["entry"]

    reader = rh.ProviderTokenReader(url, sign_in=rh.entry_sign_in(entry_a))
    reader.watch("s1\x00srv", lookup)
    first = await reader()
    assert first is not None and first.access_token == "tok-a"
    # The owner's entry now names another helper: it stops vouching for this
    # sign-in, so the reader presents nothing and names the owner as dropped.
    current["entry"] = rh.classify_entry(_helper_entry(url, "tok-b"))
    assert await reader() is None
    assert reader.dropped("s1\x00srv")


@pytest.mark.asyncio
async def test_two_helpers_for_one_url_never_share_a_link(tmp_path, server, monkeypatch):
    _unwrapped_launcher(monkeypatch)
    sink, vault = RecordingSink(), _Vault()
    entries = {
        SESSION: _helper_entry(server.url, "tok-1"),
        "dashboard:other": _helper_entry(server.url, "tok-2"),
    }
    service = _service(tmp_path, sink, vault, entries[SESSION])
    service._remote_tokens = rh.provider_token_reader

    async def remote_entry(session_key: str, name: str) -> Optional[RemoteEntry]:
        found = rh.classify_entry(entries.get(session_key))
        return None if found is None else replace(found, agent="agent-a", work_dir=str(tmp_path))

    service._remote_entry = remote_entry
    await service.start()
    try:
        server.bearer = {"tok-1", "tok-2"}  # either account's bearer
        await _subscribed(service)
        await _subscribed(service, session="dashboard:other")
        # One link per sign-in: each account's own upstream session and bearer.
        assert len(rh._LINKS) == 2
        assert {"Bearer tok-1", "Bearer tok-2"} <= set(server.auths)
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("older", [True, False])
@pytest.mark.parametrize("change", ["helper", "off"])
async def test_a_session_whose_sign_in_changed_leaves_the_shared_link(
    tmp_path, server, monkeypatch, older, change
):
    _unwrapped_launcher(monkeypatch)
    sink, vault = RecordingSink(), _Vault()
    other = "dashboard:other"
    entries: dict[str, Any] = {
        SESSION: _helper_entry(server.url, "tok-1"),
        other: _helper_entry(server.url, "tok-1"),
    }
    service = _service(tmp_path, sink, vault, entries[SESSION], ping=0.1)
    service._remote_tokens = rh.provider_token_reader

    async def remote_entry(session_key: str, name: str) -> Optional[RemoteEntry]:
        found = rh.classify_entry(entries.get(session_key))
        return None if found is None else replace(found, agent="agent-a", work_dir=str(tmp_path))

    service._remote_entry = remote_entry
    await service.start()
    try:
        server.bearer = "tok-1"
        await _subscribed(service)
        await _subscribed(service, session=other, uri=URI2)
        assert len(rh._LINKS) == 1  # one helper, one owner: one shared link
        # One session's spec now names another helper, or drops the server: that
        # session leaves the link, whether it subscribed first or last.
        leaving, staying = (SESSION, URI), (other, URI2)
        if not older:
            leaving, staying = staying, leaving
        entries[leaving[0]] = _helper_entry(server.url, "tok-9") if change == "helper" else None
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, leaving[1]))
        # The saved pause names the cause: another sign-in, or the server gone.
        why = "sign-in" if change == "helper" else "no longer has the remote server"
        assert why in sink.of(EVENT_PAUSED, leaving[1])[0].reason
        assert not sink.of(EVENT_PAUSED, staying[1])
        server.push(staying[1])
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, staying[1]))
        server.push(leaving[1])
        server.push(staying[1])
        await async_wait_until(lambda: len(sink.of(EVENT_UPDATED, staying[1])) == 2)
        assert not sink.of(EVENT_UPDATED, leaving[1])  # no update reaches the leaver
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_leaver_whose_pause_cannot_be_saved_gets_no_update(tmp_path, server, monkeypatch):
    _unwrapped_launcher(monkeypatch)
    sink, vault = RecordingSink(), _Vault()
    other = "dashboard:other"
    entries: dict[str, Any] = {
        SESSION: _helper_entry(server.url, "tok-1"),
        other: _helper_entry(server.url, "tok-1"),
    }
    service = _service(tmp_path, sink, vault, entries[SESSION], ping=0.1)
    service._remote_tokens = rh.provider_token_reader

    async def remote_entry(session_key: str, name: str) -> Optional[RemoteEntry]:
        found = rh.classify_entry(entries.get(session_key))
        return None if found is None else replace(found, agent="agent-a", work_dir=str(tmp_path))

    service._remote_entry = remote_entry
    await service.start()
    try:
        server.bearer = "tok-1"
        await _subscribed(service)
        await _subscribed(service, session=other, uri=URI2)
        leaver = service._holders[(other, SERVER)]
        saves = {"tries": 0}
        real_paused = leaver._paused

        async def failing_once(reason: str, code: str) -> bool:
            saves["tries"] += 1
            return False if saves["tries"] == 1 else await real_paused(reason, code)

        monkeypatch.setattr(leaver, "_paused", failing_once)
        entries[other] = None  # the server is switched off for that session
        await async_wait_until(lambda: saves["tries"] >= 1)
        # Off the link before its pause is saved: no update reaches it meanwhile.
        server.push(URI2)
        server.push(URI)
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, URI))
        assert not sink.of(EVENT_UPDATED, URI2)
        # The save is tried again on a later read, and lands.
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, URI2))
        assert not sink.of(EVENT_PAUSED, URI)
    finally:
        await service.close()


def _two_helper_sessions(tmp_path, server, monkeypatch, *, ping: float = 0.1) -> Any:
    _unwrapped_launcher(monkeypatch)
    sink, vault = RecordingSink(), _Vault()
    entries: dict[str, Any] = {
        SESSION: _helper_entry(server.url, "tok-1"),
        "dashboard:other": _helper_entry(server.url, "tok-1"),
    }
    service = _service(tmp_path, sink, vault, entries[SESSION], ping=ping)
    service._remote_tokens = rh.provider_token_reader

    def stored(agent, name, work_dir, session_key="", backend="") -> Optional[RemoteEntry]:
        value = entries.get(session_key)
        if value == "tools-off":  # the session switched one of the server's tools off
            value, denied = entries.get("tools-off-of", {}), True
        else:
            denied = False
        found = rh.classify_entry(value)
        if found is None:
            return None
        return replace(found, agent="agent-a", work_dir=str(tmp_path), tools_denied=denied)

    async def remote_entry(session_key: str, name: str) -> Optional[RemoteEntry]:
        return stored("agent-a", name, str(tmp_path), session_key)

    # An idle session's entry is read again from its saved identity (stored_entry).
    monkeypatch.setattr(rh, "stored_entry", stored)
    service._remote_entry = remote_entry
    return service, sink, entries


URI3 = "kirofiles://artifact/art_third/comments"


@pytest.mark.asyncio
async def test_an_in_flight_subscribe_never_puts_a_leaver_back(tmp_path, server, monkeypatch):
    service, sink, entries = _two_helper_sessions(tmp_path, server, monkeypatch)
    other = "dashboard:other"
    await service.start()
    try:
        server.bearer = "tok-1"
        await _subscribed(service)
        await _subscribed(service, session=other, uri=URI2)
        gate = server.hold_subscribe[URI3] = asyncio.Event()
        pending = asyncio.ensure_future(_subscribed(service, session=other, uri=URI3))
        await async_wait_until(lambda: ("resources/subscribe", URI3) in server.subscriptions)
        leaver = service._holders[(other, SERVER)]
        (link,) = rh._LINKS.values()
        entries[other] = None  # dropped while its subscribe's answer is on its way
        await async_wait_until(lambda: leaver not in link._holders)
        gate.set()
        with pytest.raises(SubscribeRefused):
            await pending
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, URI2))

        # The link starts a new session from its refs alone; once it is back, an
        # update for the staying session arrives and none for the leaver's URI.
        def pushed() -> bool:
            server.push(URI3)
            server.push(URI)
            return bool(sink.of(EVENT_UPDATED, URI))

        await async_wait_until(pushed)
        assert not sink.of(EVENT_UPDATED, URI3)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_leavers_pause_is_saved_after_the_link_closes(tmp_path, server, monkeypatch):
    service, sink, entries = _two_helper_sessions(tmp_path, server, monkeypatch)
    other = "dashboard:other"
    await service.start()
    try:
        server.bearer = "tok-1"
        await _subscribed(service)
        await _subscribed(service, session=other, uri=URI2)
        leaver = service._holders[(other, SERVER)]
        store_up = {"ok": False, "tries": 0}
        real_paused = leaver._paused

        async def saved_once_the_store_is_back(reason: str, code: str) -> bool:
            store_up["tries"] += 1
            return await real_paused(reason, code) if store_up["ok"] else False

        monkeypatch.setattr(leaver, "_paused", saved_once_the_store_is_back)
        entries[other] = None
        await async_wait_until(lambda: store_up["tries"] >= 1)
        # The last holder still on the link leaves, so the link closes...
        await service.unsubscribe(SESSION, SERVER, URI)
        await async_wait_until(lambda: not rh._LINKS)
        # ...and the leaver's pause is still saved once the store takes it.
        store_up["ok"] = True
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, URI2))
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_live_subscribe_renews_a_bearer_the_server_refuses(tmp_path, server, monkeypatch):
    provider = _Provider(monkeypatch, server.url, ["tok-1", "tok-2"])
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=30.0)
    service._remote_tokens = rh.provider_token_reader
    await service.start()
    try:
        await _subscribed(service)
        server.bearer = "tok-2"  # tok-1 expired between pings
        answer = await _subscribed(service, uri=URI2)
        assert "result" in answer and provider.mints == 2
        assert ("resources/subscribe", URI2) in server.subscriptions
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_any_read_that_drops_an_owner_cuts_its_delivery_at_once(
    tmp_path, server, monkeypatch
):
    service, sink, entries = _two_helper_sessions(tmp_path, server, monkeypatch, ping=30.0)
    other = "dashboard:other"
    await service.start()
    try:
        server.bearer = "tok-1"
        await _subscribed(service)
        await _subscribed(service, session=other, uri=URI2)
        leaver = service._holders[(other, SERVER)]
        (link,) = rh._LINKS.values()
        entries[other] = None
        # Any read of the link's reader (here a later admission's) finds it, with
        # no ping in between: the leaver is off delivery when the read returns.
        assert await link._tokens() is not None
        assert leaver not in link._holders
        assert all(leaver not in refs for refs in link._refs.values())
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, URI2))

        def pushed() -> bool:
            server.push(URI2)
            server.push(URI)
            return bool(sink.of(EVENT_UPDATED, URI))

        await async_wait_until(pushed)
        assert not sink.of(EVENT_UPDATED, URI2)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_fresh_bearer_refused_on_a_live_subscribe_pauses_sign_in_required(
    tmp_path, server, monkeypatch
):
    provider = _Provider(monkeypatch, server.url, ["tok-1", "tok-2", "tok-3"])
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=30.0)
    service._remote_tokens = rh.provider_token_reader
    await service.start()
    try:
        await _subscribed(service)
        server.bearer = "revoked"  # neither the held bearer nor a fresh one works
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribed(service, uri=URI2)
        assert refused.value.code == REFUSED_NOT_SIGNED_IN
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, URI))
        assert "sign-in" in sink.of(EVENT_PAUSED, URI)[0].reason
        assert provider.mints == 2  # one fresh mint, no reconnect and mint again
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_recheck_that_finds_the_entry_gone_cuts_delivery_at_once(
    tmp_path, server, monkeypatch
):
    service, sink, entries = _two_helper_sessions(tmp_path, server, monkeypatch, ping=30.0)
    other = "dashboard:other"
    await service.start()
    try:
        server.bearer = "tok-1"
        await _subscribed(service)
        await _subscribed(service, session=other, uri=URI2)
        leaver = service._holders[(other, SERVER)]
        (link,) = rh._LINKS.values()
        entries[other] = None
        with pytest.raises(SubscribeRefused):
            await _subscribed(service, session=other, uri=URI3)
        # The refusal itself took the session off delivery, with no read in between.
        assert leaver not in link._holders
        assert all(leaver not in refs for refs in link._refs.values())
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_401_retry_is_not_sent_for_a_session_that_left(tmp_path, server, monkeypatch):
    import sys

    service, sink, entries = _two_helper_sessions(tmp_path, server, monkeypatch, ping=30.0)
    other = "dashboard:other"
    token = tmp_path / "token"
    token.write_text("tok-1")
    script = (
        "import json, sys; t = open(sys.argv[1]).read(); "
        "print(json.dumps({'Authorization': 'Bearer ' + t}))"
    )
    helper = {"url": server.url, "headersHelper": [sys.executable, "-c", script, str(token)]}
    entries[SESSION] = entries[other] = helper
    await service.start()
    try:
        server.bearer = "tok-1"
        await _subscribed(service)
        await _subscribed(service, session=other, uri=URI2)
        leaver = service._holders[(other, SERVER)]
        (link,) = rh._LINKS.values()
        real_read = link._read_token
        sessions_before = len(server.initialize_times)

        async def read_that_drops_the_requester() -> Any:
            token = await real_read()
            link._cut_owner(leaver.owner)  # its entry changed during the refresh
            return token

        monkeypatch.setattr(link, "_read_token", read_that_drops_the_requester)
        # The held bearer is refused once; the fresh one would be accepted.
        token.write_text("tok-2")
        server.bearer = "tok-2"
        with pytest.raises(SubscribeRefused):
            await _subscribed(service, session=other, uri=URI3)
        # Nothing was sent again for it upstream, and the shared session went on.
        assert ("resources/subscribe", URI3) not in server.subscriptions
        assert len(server.initialize_times) == sessions_before
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_an_idle_session_keeps_its_remote_subscription(tmp_path, server, monkeypatch):
    service, sink, entries = _two_helper_sessions(tmp_path, server, monkeypatch, ping=0.1)
    await service.start()
    try:
        server.bearer = "tok-1"
        await _subscribed(service)
        live_lookup = service._remote_entry

        async def runtime_gone(session_key: str, name: str) -> Optional[RemoteEntry]:
            raise rh.SessionNotLive(session_key)  # the chat is open, its runtime idled out

        service._remote_entry = runtime_gone
        (link,) = rh._LINKS.values()
        reader = link._tokens
        reader.watch(rh.reader_owner(SESSION, SERVER), lambda: runtime_gone(SESSION, SERVER))
        await reader()
        await reader()
        assert not reader.dropped(rh.reader_owner(SESSION, SERVER))
        assert link._holders  # nothing changed, so nothing is cut

        def pushed() -> bool:
            server.push(URI)
            return bool(sink.of(EVENT_UPDATED, URI))

        await async_wait_until(pushed)
        assert not sink.of(EVENT_PAUSED, URI)
        # A tool switched off while the chat is idle still cuts it: its entry is
        # read again from the identity it was admitted with.
        admitted = await live_lookup(SESSION, SERVER)
        reader.watch(
            rh.reader_owner(SESSION, SERVER), lambda: runtime_gone(SESSION, SERVER), admitted
        )
        entries["tools-off-of"], entries[SESSION] = entries[SESSION], "tools-off"
        await reader()
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, URI))
        assert "tools switched off" in sink.of(EVENT_PAUSED, URI)[0].reason
        service._remote_entry = live_lookup
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_reconnect_never_subscribes_a_uri_released_meanwhile(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=30.0)
    await service.start()
    try:
        await _subscribed(service)
        await _subscribed(service, uri=URI2)
        gate = server.hold_subscribe[URI] = asyncio.Event()
        seen = len(server.subscriptions)
        server.end_session()  # the link starts a new session and restores its refs
        await async_wait_until(lambda: ("resources/subscribe", URI) in server.subscriptions[seen:])
        await service.unsubscribe(SESSION, SERVER, URI2)  # while URI's restore is answered
        gate.set()
        await async_wait_until(lambda: service._holders[(SESSION, SERVER)].is_live)
        assert ("resources/subscribe", URI2) not in server.subscriptions[seen:]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_new_watcher_vouches_with_its_admitted_entry_while_idle(monkeypatch):
    _unwrapped_launcher(monkeypatch)
    url = "https://files.example/mcp"
    entry = rh.classify_entry(_helper_entry(url, "tok-1"))
    reader = rh.ProviderTokenReader(url, sign_in=rh.entry_sign_in(entry))

    async def idle() -> Optional[RemoteEntry]:
        raise rh.SessionNotLive("s2")  # evicted before its first read

    reader.watch("s2\x00srv", idle, entry)
    token = await reader()
    assert token is not None and token.access_token == "tok-1"
    assert not reader.dropped("s2\x00srv")


@pytest.mark.asyncio
async def test_an_admission_on_a_live_reader_vouches_with_its_own_entry(monkeypatch):
    _unwrapped_launcher(monkeypatch)
    url = "https://files.example/mcp"
    entry = rh.classify_entry(_helper_entry(url, "tok-1"))
    sign_in = rh.entry_sign_in(entry)
    answers: dict[str, Optional[RemoteEntry]] = {"a": entry, "b": entry}

    def lookup(name: str) -> Any:
        async def read() -> Optional[RemoteEntry]:
            return answers[name]

        return read

    monkeypatch.setattr(rh, "_READERS", {})
    live = rh.provider_token_reader(url, lookup=lookup("a"), sign_in=sign_in, owner="a\x00srv")
    answers["a"] = None  # alias A was switched off; it was the link's only subscriber
    check = rh.provider_token_reader(
        url, lookup=lookup("b"), sign_in=sign_in, owner="b\x00srv", admission=True, entry=entry
    )
    token = await check()
    assert token is not None and token.access_token == "tok-1"  # B's own entry vouches
    assert live.dropped("a\x00srv") and "b\x00srv" not in live._lookups  # B stays only if it starts


@pytest.mark.asyncio
@pytest.mark.parametrize("live", [True, False])
async def test_a_bearer_another_session_vouches_for_admits_no_refused_session(monkeypatch, live):
    _unwrapped_launcher(monkeypatch)
    url = "https://files.example/mcp"
    entry = rh.classify_entry(_helper_entry(url, "tok-1"))
    sign_in = rh.entry_sign_in(entry)
    denied = replace(entry, tools_denied=True)  # B switched a tool off since its first look

    async def a_entry() -> Optional[RemoteEntry]:
        return entry

    async def b_entry() -> Optional[RemoteEntry]:
        return denied

    monkeypatch.setattr(rh, "_READERS", {})
    monkeypatch.setattr(rh, "_ADMITTED", {})
    if live:  # A holds the live link's reader
        reader = rh.provider_token_reader(url, lookup=a_entry, sign_in=sign_in, owner="a\x00srv")
    else:  # A's admission reader is held, not yet taken over
        reader = rh.provider_token_reader(
            url, lookup=a_entry, sign_in=sign_in, owner="a\x00srv", admission=True
        ).reader
    check = rh.provider_token_reader(
        url, lookup=b_entry, sign_in=sign_in, owner="b\x00srv", admission=True, entry=entry
    )
    with pytest.raises(rh.HolderPaused) as refused:
        await check()
    assert refused.value.code == rh.PAUSED_TOOLS_DENIED
    assert not reader.dropped("a\x00srv")  # A keeps its sign-in
    assert "b\x00srv" not in reader._lookups or not live


@pytest.mark.asyncio
async def test_a_held_admission_reader_keeps_no_admission_lookup_or_new_window(monkeypatch):
    _unwrapped_launcher(monkeypatch)
    url = "https://files.example/mcp"
    entry = rh.classify_entry(_helper_entry(url, "tok-1"))
    sign_in = rh.entry_sign_in(entry)

    async def lookup() -> Optional[RemoteEntry]:
        return entry

    monkeypatch.setattr(rh, "_READERS", {})
    monkeypatch.setattr(rh, "_ADMITTED", {})
    first = rh.provider_token_reader(
        url, lookup=lookup, sign_in=sign_in, owner="a\x00srv", admission=True
    )
    await first()  # admitted, then refused later (e.g. the pin cap): no holder takes it
    (held,) = rh._ADMITTED.values()
    again = rh.provider_token_reader(
        url, lookup=lookup, sign_in=sign_in, owner="b\x00srv", admission=True
    )
    await again()
    assert again.reader is first.reader and not first.reader._lookups
    assert list(rh._ADMITTED.values()) == [held]  # the first window stands, not renewed


@pytest.mark.asyncio
async def test_a_departed_watcher_keeps_no_entry(monkeypatch):
    _unwrapped_launcher(monkeypatch)
    url = "https://files.example/mcp"
    entry = rh.classify_entry(_helper_entry(url, "tok-1"))
    reader = rh.ProviderTokenReader(url, sign_in=rh.entry_sign_in(entry))

    async def live() -> Optional[RemoteEntry]:
        return entry

    for n in range(5):
        reader.watch(f"s{n}", live)
        await reader()
        reader.unwatch(f"s{n}")
    assert not reader._lookups  # each entry went with its watcher
    assert not hasattr(reader, "_last_entry")


@pytest.mark.asyncio
async def test_a_helper_spawn_passes_the_stream_limit(monkeypatch):
    from kiro_crew.mcp_gateway import backend as gateway_backend
    from kiro_crew.mcp_gateway import remote_sign_in

    _unwrapped_launcher(monkeypatch)
    seen: dict[str, Any] = {}

    async def spawn(argv, **kwargs):
        seen.update(kwargs)
        raise OSError("stop here")

    monkeypatch.setattr(gateway_backend, "_spawn_backend_process", spawn)
    with pytest.raises(OSError):
        await remote_sign_in.run_helper("https://files.example/mcp", ("helper",))
    # A Windows command-line spawn requires it.
    assert seen.get("limit") == gateway_backend.READ_BUFFER_LIMIT_BYTES


@pytest.mark.asyncio
async def test_restore_hands_the_verified_entry_to_the_holder():
    from types import SimpleNamespace

    from kiro_crew.mcp_gateway import resource_subscriptions_retire as retire

    url = "https://files.example/mcp"
    entry = rh.classify_entry(_helper_entry(url, "tok-1"))
    assert entry is not None
    entry = replace(entry, agent="worker")
    record = SimpleNamespace(
        session_key=SESSION,
        server=SERVER,
        agent="worker",
        url=url,
        sign_in=rh.entry_sign_in(entry),
        admitted_entry=None,
    )

    async def lookup(_session, _server):
        return entry

    assert (await retire._remote_still_admitted(record, remote_entry=lookup)) is True
    assert record.admitted_entry is entry  # the restored holder vouches with it


@pytest.mark.asyncio
async def test_a_helper_gets_one_deadline_for_output_and_exit(monkeypatch):
    import sys

    from kiro_crew.mcp_gateway import remote_sign_in

    _unwrapped_launcher(monkeypatch)
    monkeypatch.setattr(remote_sign_in, "HELPER_TIMEOUT_SECS", 1.0)  # flake-ok: run takes 2 s
    # Prints a valid answer and closes stdout at 0.6 s, then exits at 1.2 s: past the
    # 1 s deadline, though within 1 s of the EOF.
    script = (
        "import json, os, sys, time; time.sleep(0.6); "
        "print(json.dumps({'Authorization': 'Bearer late'})); sys.stdout.flush(); "
        "os.close(1); time.sleep(0.6)"
    )
    argv = (sys.executable, "-c", script)
    with pytest.raises(remote_sign_in.HelperFailed):  # past the deadline: no bearer
        await remote_sign_in.run_helper("https://files.example/mcp", argv)


@pytest.mark.asyncio
async def test_a_scope_launcher_reaches_the_user_manager_but_the_helper_does_not(monkeypatch):
    import os
    import sys

    from kiro_crew.mcp_gateway import backend as gateway_backend
    from kiro_crew.mcp_gateway import remote_sign_in

    if os.name == "nt":
        pytest.skip("POSIX scope launcher")
    # A stand-in for ``systemd-run --user --scope``: it fails without the user
    # manager's runtime dir, then runs the command it was given.
    scope = (
        "import os, sys; "
        "sys.exit(9) if not os.environ.get('XDG_RUNTIME_DIR') else "
        "os.execvp(sys.argv[1], sys.argv[1:])"
    )

    async def launcher(argv, env, backend_tmp, secret_env_keys=(), *, server="", **_kw):
        return [sys.executable, "-c", scope, *argv], None, False

    monkeypatch.setattr(gateway_backend, "_sandboxed_backend_argv", launcher)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/test")
    helper = (
        "import json, os; "
        "print(json.dumps({'Authorization': 'Bearer ' + "
        "('leaked' if 'XDG_RUNTIME_DIR' in os.environ else 'clean')}))"
    )
    minted = await remote_sign_in.run_helper(
        "https://files.example/mcp", (sys.executable, "-c", helper)
    )
    assert minted is not None and minted.access_token == "clean"


@pytest.mark.asyncio
async def test_an_edition_provider_named_like_a_helper_still_mints(monkeypatch):
    launched = _unwrapped_launcher(monkeypatch)
    url = "https://files.example/mcp"
    from kiro_crew.mcp_gateway import remote_sign_in

    async def mint():
        return remote_sign_in.Minted("edition-tok")

    provider = remote_sign_in.SignInProvider("helper:desktop", mint)
    monkeypatch.setattr(remote_sign_in, "provider_for", lambda u: provider)
    entry = rh.classify_entry(_helper_entry(url, "helper-tok"))
    assert entry is not None
    key = rh.entry_sign_in(entry)
    assert not key.startswith(rh.HELPER_SIGN_IN_PREFIX)
    reader = rh.ProviderTokenReader(url, sign_in=key)

    async def lookup() -> Optional[RemoteEntry]:
        return entry

    reader.watch("s1", lookup)
    token = await reader()
    assert token is not None and token.access_token == "edition-tok"
    assert launched == []  # the entry's helper never ran


@pytest.mark.asyncio
async def test_the_holder_runs_no_helper_on_windows(monkeypatch):
    from kiro_crew import platform_compat
    from kiro_crew.mcp_gateway import remote_sign_in

    launched = _unwrapped_launcher(monkeypatch, windows_ok=True)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert await remote_sign_in.run_helper("https://files.example/mcp", ("helper",)) is None
    assert launched == []


@pytest.mark.asyncio
async def test_a_first_subscribe_refused_twice_at_initialize_is_not_signed_in(
    tmp_path, server, monkeypatch
):
    _Provider(monkeypatch, server.url, ["tok-1", "tok-2"])
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    service._remote_tokens = rh.provider_token_reader
    await service.start()
    try:
        server.bearer = "revoked"  # neither bearer is accepted at initialize
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribed(service)
        assert refused.value.code == REFUSED_NOT_SIGNED_IN  # as on a live subscribe
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_temporary_dns_failure_is_a_retry_not_an_unsupported_transport(
    tmp_path, monkeypatch
):
    import socket

    from kiro_crew import link_unfurl

    def try_again(_host, _port):
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")

    monkeypatch.setattr(link_unfurl, "_default_resolve", try_again)
    with pytest.raises(rh.AddressLookupUnavailable):
        await rh.vetted_connector("https://files.example/mcp")

    def no_such_host(_host, _port):
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(link_unfurl, "_default_resolve", no_such_host)
    with pytest.raises(link_unfurl.UnfurlRejected):  # still refused: fail closed
        await rh.vetted_connector("https://files.example/mcp")
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": "https://files.example/mcp"})

    async def unavailable(_url: str) -> Any:
        raise rh.AddressLookupUnavailable("files.example")

    service._remote_connector = unavailable
    await service.start()
    try:
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribed(service)
        assert refused.value.code == REFUSED_GATEWAY_UNAVAILABLE
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_helper_that_fails_once_backs_off_instead_of_pausing(tmp_path, monkeypatch):
    import sys

    _unwrapped_launcher(monkeypatch)
    url = "https://files.example/mcp"
    marker = tmp_path / "ran-once"
    # Exits 1 on its first run (no network yet, say), then prints a bearer.
    script = (
        "import json, pathlib, sys; m = pathlib.Path(sys.argv[1]); "
        "sys.exit(m.touch() or 1) if not m.exists() else "
        "print(json.dumps({'Authorization': 'Bearer tok-1'}))"
    )
    entry = rh.classify_entry(
        {"url": url, "headersHelper": [sys.executable, "-c", script, str(marker)]}
    )
    assert entry is not None
    reader = rh.ProviderTokenReader(url, sign_in=rh.entry_sign_in(entry))

    async def lookup() -> Optional[RemoteEntry]:
        return entry

    reader.watch("s1", lookup)
    with pytest.raises(rh.SignInInProgress):  # no bearer, and a back off, not "no sign-in"
        await reader()
    token = await reader()  # the next try mints
    assert token is not None and token.access_token == "tok-1"


@pytest.mark.asyncio
async def test_a_subscribe_whose_runtime_goes_during_admission_still_signs_in(
    tmp_path, server, monkeypatch
):
    service, sink, entries = _two_helper_sessions(tmp_path, server, monkeypatch, ping=30.0)
    live_lookup = service._remote_entry
    calls = {"n": 0}

    async def evicted_after_the_first_read(session_key: str, name: str) -> Any:
        calls["n"] += 1
        if calls["n"] > 1:  # evicted while the address check ran
            raise rh.SessionNotLive(session_key)
        return await live_lookup(session_key, name)

    service._remote_entry = evicted_after_the_first_read
    await service.start()
    try:
        server.bearer = "tok-1"
        answer = await _subscribed(service)  # the entry verified at admission stands
        assert "result" in answer and "Bearer tok-1" in server.auths
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_cut_session_leaves_nothing_on_the_reader(tmp_path, server, monkeypatch):
    service, sink, entries = _two_helper_sessions(tmp_path, server, monkeypatch, ping=30.0)
    other = "dashboard:other"
    await service.start()
    try:
        server.bearer = "tok-1"
        await _subscribed(service)
        await _subscribed(service, session=other, uri=URI2)
        (link,) = rh._LINKS.values()
        reader = link._tokens
        entries[other] = None
        await reader()
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, URI2))
        owner = rh.reader_owner(other, SERVER)
        assert owner not in reader._lookups and not reader.dropped(owner)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_holder_takes_over_an_admission_reader_without_its_owners():
    calls: list[str] = []

    def lookup_for(name: str) -> Any:
        async def lookup() -> Optional[RemoteEntry]:
            calls.append(name)
            return None

        return lookup

    url = "https://files.example/mcp"
    admitted = rh.provider_token_reader(
        url, lookup=lookup_for("refused"), sign_in="k", owner="refused", admission=True
    )
    taken = rh.provider_token_reader(url, lookup=lookup_for("holder"), sign_in="k", owner="holder")
    assert taken is admitted.reader and rh._READERS  # the reader the admission read through
    assert set(taken._lookups) == {"holder"}  # the refused admission's owner is gone
    await taken()
    assert calls == ["holder"]


@pytest.mark.asyncio
async def test_a_provider_lookup_failure_never_falls_back_to_the_helper(
    tmp_path, server, monkeypatch
):
    from kiro_crew.mcp_gateway import remote_sign_in

    launched = _unwrapped_launcher(monkeypatch)

    def broken(_url):
        raise OSError("edition provider store unreadable")

    monkeypatch.setattr(remote_sign_in, "provider_for", broken)
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, _helper_entry(server.url, "tok-1"))
    service._remote_tokens = rh.provider_token_reader
    await service.start()
    try:
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribed(service)
        assert refused.value.code == REFUSED_GATEWAY_UNAVAILABLE
        assert launched == []  # the helper's account was never tried instead
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_helper_whose_checkout_is_gone_does_not_run(tmp_path, monkeypatch):
    from kiro_crew.mcp_gateway import remote_sign_in

    launched = _unwrapped_launcher(monkeypatch)
    entry = _helper_entry("https://files.example/mcp", "tok-1")
    argv = remote_sign_in.helper_argv(entry["headersHelper"])
    assert argv is not None
    gone = str(tmp_path / "removed-worktree")
    assert await remote_sign_in.run_helper("https://files.example/mcp", argv, cwd=gone) is None
    assert launched == []


@pytest.mark.asyncio
async def test_an_unclaimed_admission_reader_expires_on_its_own(monkeypatch):
    monkeypatch.setattr(rh, "ADMISSION_READER_SECS", 0.05)  # flake-ok: only needs to pass
    reader = rh.provider_token_reader("https://files.example/mcp", sign_in="k", admission=True)
    assert rh._ADMITTED
    # No later call sweeps it: its own timer does.
    await async_wait_until(lambda: not rh._ADMITTED)
    assert reader._token is None and not reader._lookups


@pytest.mark.asyncio
async def test_an_admission_timer_expires_its_reader_whatever_the_other_clock_reads(monkeypatch):
    monkeypatch.setattr(rh, "ADMISSION_READER_SECS", 0.05)  # flake-ok: only needs to pass
    reader = rh.provider_token_reader("https://files.example/mcp", sign_in="k", admission=True)
    # A coarser monotonic tick (Windows) can read "not yet" when the loop timer fires.
    ((key, (held, deadline)),) = rh._ADMITTED.items()
    rh._ADMITTED[key] = (held, deadline + 3600.0)
    await async_wait_until(lambda: not rh._ADMITTED)
    assert reader._token is None and not reader._lookups


@pytest.mark.asyncio
async def test_a_refused_subscribe_keeps_no_reader_past_its_window(monkeypatch):
    calls = []

    async def lookup() -> Optional[RemoteEntry]:
        calls.append(1)
        return rh.classify_entry(_helper_entry("https://files.example/mcp", "tok-1"))

    monkeypatch.setattr(rh, "ADMISSION_READER_SECS", 0.0)  # flake-ok: expired at once
    url = "https://files.example/mcp"
    check = rh.provider_token_reader(url, lookup=lookup, sign_in="k", owner="o", admission=True)
    reader = check.reader  # the admission read's own reader
    assert rh._READERS == {}  # an admission reader is not a link's until a holder takes it
    # Nobody took it over: the next call sweeps it, bearer and watchers with it.
    rh.provider_token_reader("https://other.example/mcp", sign_in="k2", admission=True)
    assert all(held[0] is not reader for held in rh._ADMITTED.values())
    assert reader._token is None and not reader._lookups
    monkeypatch.setattr(rh, "ADMISSION_READER_SECS", 60.0)  # flake-ok: never expires here
    for n in range(rh.MAX_ADMISSION_READERS + 5):
        rh.provider_token_reader(f"https://h{n}.example/mcp", sign_in="k", admission=True)
    assert len(rh._ADMITTED) <= rh.MAX_ADMISSION_READERS


@pytest.mark.asyncio
async def test_a_timed_out_pipeline_helper_takes_its_children_with_it(tmp_path, monkeypatch):
    import os

    from kiro_crew.mcp_gateway import remote_sign_in

    if os.name == "nt":
        pytest.skip("POSIX process groups")
    _unwrapped_launcher(monkeypatch)
    pid_file = tmp_path / "child.pid"
    # A shell whose child (the "credential CLI") holds stdout open and outlives it.
    # The pid file is the shell's own argument, so a path with spaces stays one word.
    script = 'sleep 300 & echo $! > "$1"; wait'

    async def deadline_once_the_child_runs(process):
        # The deadline passes only after the child has written its pid, however
        # slowly the shell starts: the timeout path then has a child to take.
        await async_wait_until(lambda: pid_file.exists() and pid_file.read_text().strip())
        raise asyncio.TimeoutError

    monkeypatch.setattr(remote_sign_in, "_read_capped", deadline_once_the_child_runs)
    argv = ("/bin/sh", "-c", script, "kirocrew-helper", str(pid_file))
    with pytest.raises(remote_sign_in.HelperFailed):  # past the deadline: no bearer
        await remote_sign_in.run_helper("https://files.example/mcp", argv)
    child = int(pid_file.read_text().strip())
    await async_wait_until(lambda: not _alive(child))


def _alive(pid: int) -> bool:
    from kiro_crew import platform_compat

    # A zombie no one has reaped yet is gone for this purpose.
    return platform_compat.pid_exists(pid) and platform_compat.pid_is_zombie(pid) is not True


def test_resource_subscribe_cannot_name_a_helper_url_or_command():
    import inspect

    from kiro_crew.mcp_tools.catalog.resources import schemas

    tool = next(t for t in schemas() if t["name"] == "resource_subscribe")
    assert set(tool["inputSchema"]["properties"]) <= {"server", "uri", "instruction", "steer"}
    params = set(inspect.signature(ResourceSubscriptionService.subscribe).parameters)
    # ``bind_for`` is the gateway's own signer of the address and right, made by the
    # subscribe route; no tool argument reaches it, so it names no helper either.
    assert params == {"self", "session_key", "server", "uri", "instruction", "steer", "bind_for"}
    assert "bind_for" not in tool["inputSchema"]["properties"]


def test_a_headers_helper_string_runs_under_sh_and_bad_values_name_none():
    import os

    from kiro_crew.mcp_gateway import remote_sign_in

    expected = None if os.name == "nt" else ("/bin/sh", "-c", "print-token")
    assert remote_sign_in.helper_argv("print-token") == expected
    # An empty positional argument is kept (it is ``$0`` here); an empty program is not.
    argv = ["/bin/sh", "-c", 'exec helper "$1"', "", "account"]
    assert remote_sign_in.helper_argv(argv) == tuple(argv)
    assert remote_sign_in.helper_argv(["", "tok"]) is None
    assert remote_sign_in.helper_argv(["tok", 3]) is None
    assert remote_sign_in.helper_argv([]) is None and remote_sign_in.helper_argv(3) is None

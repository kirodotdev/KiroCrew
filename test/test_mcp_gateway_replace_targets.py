"""One server is added, dropped or gets a new launch in the running daemon.

Without the ``replace-targets`` control frame, any such change stopped the whole
gateway daemon: a call still running on another server after the stop's drain failed.
The frame changes only the named servers' ``KIROCREW_MCP_TARGET_*`` entries and drains
only their backends, and only for the owning gateway, for servers that are what the
frame says they are, and for approved launches.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_gatewayd_more_coverage import (  # noqa: F401 -- fixtures
    _fake_backend,
    _FakeWriter,
    _handle,
    _isolate_module_globals,
    _register_frame,
    _ScriptedReader,
    peer_ok,
)
from test_mcp_gateway_recycle_server import _backend, _key

from kiro_crew.mcp_gateway import gatewayd, launch_approval, rewriter, target_replace
from kiro_crew.mcp_gateway.daemon import control, session_describe
from kiro_crew.mcp_gateway.daemon.identity import _StubConn
from kiro_crew.mcp_gateway.daemon.launch import resolvable_target_stems
from kiro_crew.mcp_gateway.pool import BackendPool
from kiro_crew.mcp_gateway.resource_holder import RESOURCE_HOLDER_FIELD
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_CMD = sys.executable
_PREFIX = "KIROCREW_MCP_TARGET_"


def _spec(*args: str) -> str:
    return " ".join(shlex.quote(p) for p in (_CMD, *args))


def _entries(stem: str, *args: str) -> dict[str, str]:
    """The bare and the args-hashed entry the rewriter writes for one launch."""
    spec = _spec(*args)
    return {
        _PREFIX + stem: spec,
        _PREFIX + stem + "__" + rewriter.hash_command(_CMD, list(args)): spec,
    }


def _folded(env: dict[str, str]) -> dict[str, str]:
    """Env names folded: Windows reads them back upper-cased, the args hash is lower-case."""
    return {k.upper(): v for k, v in env.items()}


def _targets_now() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.startswith(_PREFIX)}


@pytest.fixture
def routed(monkeypatch):
    """A daemon env that routes ``alpha`` and ``beta``; restored after the test."""
    for key in _targets_now():
        monkeypatch.delenv(key)
    before = {**_entries("ALPHA", "-c", "pass"), **_entries("BETA", "-V")}
    for key, value in before.items():
        monkeypatch.setenv(key, value)
    yield before
    for key in _targets_now():
        if key not in before:
            os.environ.pop(key, None)


@pytest.fixture
def approved(monkeypatch):
    """The approval store gatewayd reads: every launch named in ``admit`` is approved."""
    admit: dict[str, list[list[str]]] = {}

    def _load(path=None):
        approvals = launch_approval.LaunchApprovals()
        for stem, launches in admit.items():
            approvals.approved_pairs[stem] = {
                launch_approval.launch_pair(
                    rewriter.hash_command(_CMD, args), launch_approval.env_fingerprint({})
                )
                for args in launches
            }
        return approvals

    monkeypatch.setattr(launch_approval, "load_approvals", _load)
    return admit


@pytest.fixture
def owner(monkeypatch):
    """Who sent the frame: ``""`` is the owning gateway, any text a refusal."""
    state = {"refusal": ""}

    async def _refusal(_writer):
        return 4242, state["refusal"]

    monkeypatch.setattr(control, "_owner_sender_refusal", _refusal)
    return state


def _writer():
    writer = MagicMock()
    writer.drain = AsyncMock()
    return writer


def _reply(writer) -> dict:
    return json.loads(writer.write.call_args.args[0].decode())


async def _pool_with_both() -> tuple[BackendPool, object, object]:
    pool = BackendPool(max_backends=10)
    alpha = _backend(_key("alpha"))
    beta = _backend(_key("beta"))
    for backend in (alpha, beta):
        await pool.add(backend.pool_key, backend)
    return pool, alpha, beta


async def _reaped(pool: BackendPool) -> None:
    """The answer does not wait for the backends it takes down, so a test does."""
    await asyncio.wait_for(asyncio.gather(*pool._shutdown_tasks), FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_a_changed_launch_swaps_only_that_server(routed, approved, owner):
    approved["ALPHA"] = [["-c", "pass; pass"]]
    pool, alpha, beta = await _pool_with_both()
    new = _entries("ALPHA", "-c", "pass; pass")
    writer = _writer()

    frame = {"type": "replace-targets", "servers": ["alpha"], "targets": new}
    assert await control._serve_control_frame(frame, writer, pool) is True

    reply = _reply(writer)
    assert reply["type"] == "targets-replaced"
    assert reply["servers"] == ["alpha"]
    # alpha's old hashed entry is emptied (never removed, so a resolver thread
    # copying the env cannot lose a key under it) and its new launch is in
    # place; beta's entries are exactly what they were.
    stale = {k: "" for k in routed if "ALPHA" in k and k not in new}
    assert stale
    expected = {**new, **stale, **{k: v for k, v in routed.items() if "BETA" in k}}
    assert _folded(_targets_now()) == _folded(expected)
    # Only alpha's backend was retired; beta's keeps serving.
    await _reaped(pool)
    assert alpha.shutdown.await_count == 1
    assert beta.shutdown.await_count == 0
    assert await pool.get(beta.pool_key) is beta


@pytest.mark.asyncio
async def test_a_new_entry_is_not_emptied_under_its_other_spelling(
    routed, approved, owner, monkeypatch
):
    """Windows reads env names back upper-cased while the args hash is lower-case."""
    approved["ALPHA"] = [["-c", "pass; pass"]]
    new = _entries("ALPHA", "-c", "pass; pass")
    hashed = next(k for k in new if "__" in k)
    monkeypatch.setenv(hashed.upper(), _spec("-V"))
    pool, _alpha, _beta = await _pool_with_both()

    frame = {"type": "replace-targets", "servers": ["alpha"], "targets": new}
    await control._serve_control_frame(frame, _writer(), pool)

    assert os.environ[hashed] == new[hashed]
    assert os.environ[hashed.upper()] != ""


@pytest.mark.asyncio
async def test_an_added_server_is_routed_and_no_backend_is_touched(routed, approved, owner):
    approved["GAMMA"] = [["-V"]]
    pool, alpha, beta = await _pool_with_both()
    new = _entries("GAMMA", "-V")
    writer = _writer()

    frame = {
        "type": "replace-targets",
        "servers": ["gamma"],
        "targets": new,
        "added": ["gamma"],
        "keep_alive": ["gamma"],
    }
    await control._serve_control_frame(frame, writer, pool)

    reply = _reply(writer)
    assert (reply["type"], reply["servers"]) == ("targets-replaced", ["gamma"])
    assert _folded(_targets_now()) == _folded({**routed, **new})
    assert resolvable_target_stems() == ["ALPHA", "BETA", "GAMMA"]
    assert pool.keep_alive_servers == {"gamma"}
    await _reaped(pool)
    assert (alpha.shutdown.await_count, beta.shutdown.await_count) == (0, 0)


@pytest.mark.asyncio
async def test_a_dropped_server_is_not_routed_and_can_come_back(routed, approved, owner, ledger):
    approved["ALPHA"] = [["-V"]]
    ledger._record_session_mount({"stub_session_token": "tok-used", "server_name": "alpha"})
    pool, alpha, beta = await _pool_with_both()
    pool.keep_alive_servers = frozenset({"beta"})
    writer = _writer()

    frame = {"type": "replace-targets", "servers": ["alpha"], "targets": {}, "dropped": ["alpha"]}
    await control._serve_control_frame(frame, writer, pool)

    reply = _reply(writer)
    assert reply["type"] == "targets-replaced"
    # The chats that used it are named, so the gateway resets just those.
    assert reply["mounted"] == [ledger._mount_key("tok-used")]
    assert resolvable_target_stems() == ["BETA"]
    await _reaped(pool)
    assert (alpha.shutdown.await_count, beta.shutdown.await_count) == (1, 0)
    # A frame without the list leaves it as it was.
    assert pool.keep_alive_servers == {"beta"}

    # Switched on again: its emptied entries do not count as routed.
    frame = {
        "type": "replace-targets",
        "servers": ["alpha"],
        "targets": _entries("ALPHA", "-V"),
        "added": ["alpha"],
    }
    await control._serve_control_frame(frame, writer, pool)

    assert _reply(writer)["type"] == "targets-replaced"
    assert resolvable_target_stems() == ["ALPHA", "BETA"]


@pytest.mark.asyncio
async def test_a_chat_attached_to_a_dropped_server_keeps_its_backend(routed, approved, owner):
    """A call it runs has the drain's deadline to end."""
    pool, alpha, _beta = await _pool_with_both()
    alpha.refcount = 1
    writer = _writer()

    frame = {"type": "replace-targets", "servers": ["alpha"], "targets": {}, "dropped": ["alpha"]}
    await control._serve_control_frame(frame, writer, pool)

    assert _reply(writer)["type"] == "targets-replaced"
    await _reaped(pool)
    assert alpha.shutdown.await_count == 0
    # A new acquire does not find it.
    assert await pool.get(alpha.pool_key) is None


@pytest.mark.asyncio
async def test_the_answer_does_not_wait_for_a_backend_that_is_slow_to_end(routed, approved, owner):
    """The gateway waits 2 s for it and then restarts the daemon, which cuts every call."""
    pool, alpha, _beta = await _pool_with_both()
    ended = asyncio.Event()
    alpha.shutdown = AsyncMock(side_effect=ended.wait)
    writer = _writer()

    frame = {"type": "replace-targets", "servers": ["alpha"], "targets": {}, "dropped": ["alpha"]}
    await asyncio.wait_for(control._serve_control_frame(frame, writer, pool), FALLBACK_TIMEOUT_SECS)

    assert _reply(writer)["type"] == "targets-replaced"
    # Its reap is tracked, so the daemon's own stop still waits for it.
    (reap,) = pool._shutdown_tasks
    assert not reap.done()
    ended.set()
    await asyncio.wait_for(reap, FALLBACK_TIMEOUT_SECS)
    alpha.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_no_new_call_reaches_a_dropped_server(
    peer_ok, routed, approved, owner, monkeypatch  # noqa: F811
):
    """A chat in the middle of a turn stays attached to the backend, for the call it runs."""
    approved["ALPHA"] = [["-V"]]
    pool = BackendPool(max_backends=10)
    backend = _fake_backend()
    backend.pool_key = _key("alpha")
    sent: list[str] = []

    async def _forward(_stub, msg, **_kw):
        sent.append(msg.get("method") or "reply")

    backend.forward_from_stub = _forward  # type: ignore[method-assign]
    monkeypatch.setattr(gatewayd, "_acquire_backend", AsyncMock(return_value=(backend, True)))

    class _Reader(_ScriptedReader):
        """A dict with ``servers`` is a swap the daemon takes between two frames."""

        async def readuntil(self, sep: bytes = b"\n") -> bytes:
            while self._items and "servers" in self._items[0]:
                swap = {"type": "replace-targets", "targets": {}, **self._items.pop(0)}
                await control._serve_control_frame(swap, _writer(), pool)
            return await super().readuntil(sep)

    def _call(call_id: int | None, method: str) -> dict:
        return {"jsonrpc": "2.0", "method": method, **({"id": call_id} if call_id else {})}

    link = _FakeWriter()
    await _handle(
        _Reader(
            _register_frame(server_name="alpha"),
            _call(1, "initialize"),
            _call(2, "tools/call"),
            {"servers": ["beta"], "dropped": ["beta"]},
            _call(3, "tools/call"),
            {"servers": ["alpha"], "dropped": ["alpha"]},
            _call(4, "tools/call"),
            _call(5, "resources/read"),
            # What follows or ends a call that runs.
            _call(None, "notifications/cancelled"),
            {"jsonrpc": "2.0", "id": 9, "result": {}},
            _call(6, "tasks/result"),
            _call(7, "ping"),
            {"servers": ["alpha"], "added": ["alpha"], "targets": _entries("ALPHA", "-V")},
            _call(8, "tools/call"),
        ),
        link,
        pool,
    )

    assert sent == [
        "initialize",
        "tools/call",
        "tools/call",
        "notifications/cancelled",
        "reply",
        "tasks/result",
        "ping",
        "tools/call",
    ]
    refused = {f["id"]: f["error"]["message"] for f in link.frames() if "error" in f}
    assert set(refused) == {4, 5}
    assert all("'alpha' was switched off" in why for why in refused.values())


@pytest.mark.asyncio
async def test_an_app_finds_no_backend_of_a_dropped_server(routed, approved, owner):
    pool, _alpha, beta = await _pool_with_both()

    async def _spawn():
        return private

    private = _backend(_key("alpha"))
    await pool.acquire_exclusive(private.pool_key, "stub-1", _spawn)
    assert await pool.get_by_digest(private.storage_digest) is private

    frame = {"type": "replace-targets", "servers": ["alpha"], "targets": {}, "dropped": ["alpha"]}
    await control._serve_control_frame(frame, _writer(), pool)

    assert await pool.get_by_digest(private.storage_digest) is None
    assert await pool.get_by_digest(beta.storage_digest) is beta


@pytest.mark.asyncio
async def test_a_subscription_the_gateway_holds_on_a_dropped_server_stops_at_once(
    routed, approved, owner, monkeypatch
):
    """The holder asks for events for as long as it is connected, so it is hung up on; a
    chat's own stub, and a holder of another server, stay."""
    monkeypatch.setattr(session_describe, "_LIVE_CONNS", {})

    def _attached(server: str, *, holder: bool) -> MagicMock:
        conn, link = _StubConn(f"{server}-{holder}", [], "pool", None), MagicMock()
        register = {"server_name": server, RESOURCE_HOLDER_FIELD: holder}
        session_describe.track_live_conn(conn, register, private_backend=False, writer=link)
        return link

    held, chat = _attached("alpha", holder=True), _attached("alpha", holder=False)
    other = _attached("beta", holder=True)
    pool, _alpha, _beta = await _pool_with_both()

    frame = {"type": "replace-targets", "servers": ["alpha"], "targets": _entries("ALPHA", "-V")}
    await control._serve_control_frame(frame, _writer(), pool)
    held.close.assert_not_called()  # A new launch: it moves when its backend ends.

    frame = {"type": "replace-targets", "servers": ["alpha"], "targets": {}, "dropped": ["alpha"]}
    await control._serve_control_frame(frame, _writer(), pool)

    held.close.assert_called_once_with()
    chat.close.assert_not_called()
    other.close.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("servers", "targets", "more", "why"),
    [
        # A server the frame does not call added, and this daemon does not route.
        (["gamma"], _entries("GAMMA", "-V"), {}, "not routed"),
        (["gamma"], {}, {"dropped": ["gamma"]}, "not routed"),
        # Called added, and routed already.
        (["alpha"], _entries("ALPHA", "-V"), {"added": ["alpha"]}, "already routed"),
        # An entry of a server the frame does not name.
        (["alpha"], {**_entries("ALPHA", "-V"), **_entries("BETA", "-c", "1")}, {}, "not a target"),
        # A named server left with no entry, and not called dropped.
        (["alpha", "beta"], _entries("ALPHA", "-V"), {}, "no new target"),
        (["alpha"], _entries("ALPHA", "-V"), {"dropped": ["alpha"]}, "a target for a dropped"),
        # A launch the approval store does not admit.
        (["alpha"], _entries("ALPHA", "-c", "import os"), {}, "not an approved launch"),
        (["gamma"], _entries("GAMMA", "-c", "1"), {"added": ["gamma"]}, "not an approved launch"),
        (["alpha"], {_PREFIX + "ALPHA": 7}, {}, "invalid 'targets'"),
        ([], _entries("ALPHA", "-V"), {}, "invalid 'servers'"),
        (["alpha"], _entries("ALPHA", "-V"), {"added": ["gamma"]}, "that 'servers' does not"),
        (["alpha"], _entries("ALPHA", "-V"), {"added": "alpha"}, "invalid 'added'"),
        (["alpha"], _entries("ALPHA", "-V"), {"keep_alive": [1]}, "invalid 'keep_alive'"),
    ],
)
async def test_a_frame_that_does_not_match_this_daemon_is_refused(
    routed, approved, owner, servers, targets, more, why
):
    approved["ALPHA"] = [["-V"]]
    approved["GAMMA"] = [["-V"]]
    approved["BETA"] = [["-c", "1"]]
    pool, alpha, _beta = await _pool_with_both()
    writer = _writer()

    frame = {"type": "replace-targets", "servers": servers, "targets": targets, **more}
    await control._serve_control_frame(frame, writer, pool)

    reply = _reply(writer)
    assert reply["type"] == "replace-targets-rejected"
    assert why in reply["reason"]
    assert _folded(_targets_now()) == _folded(routed)
    await _reaped(pool)
    assert alpha.shutdown.await_count == 0


@pytest.mark.asyncio
async def test_only_the_owning_gateway_may_swap_a_target(routed, approved, owner):
    approved["ALPHA"] = [["-V"]]
    owner["refusal"] = "pid 4242 is neither owner pid 1 nor its exec successor"
    pool, alpha, _beta = await _pool_with_both()
    writer = _writer()

    frame = {"type": "replace-targets", "servers": ["alpha"], "targets": _entries("ALPHA", "-V")}
    await control._serve_control_frame(frame, writer, pool)

    assert _reply(writer) == {"type": "replace-targets-rejected", "reason": owner["refusal"]}
    assert _folded(_targets_now()) == _folded(routed)
    await _reaped(pool)
    assert alpha.shutdown.await_count == 0


@pytest.fixture
def ledger(monkeypatch):
    """A fresh mount ledger, so the reply names only this test's sessions."""
    from collections import OrderedDict

    from kiro_crew.mcp_gateway.daemon import identity

    monkeypatch.setattr(identity, "_SESSION_MOUNTS", OrderedDict())
    monkeypatch.setattr(identity, "_SESSION_MOUNTS_OVERFLOWED", set())
    monkeypatch.setattr(identity, "_SESSION_MOUNTS_EVICTED", OrderedDict())
    return identity


@pytest.mark.asyncio
async def test_the_reply_names_the_sessions_that_used_the_server(routed, approved, owner, ledger):
    """The gateway resets exactly these chats; a lost or overflowed one is named as unplaced."""
    approved["ALPHA"] = [["-V"]]
    ledger._record_session_mount({"stub_session_token": "tok-used", "server_name": "alpha"})
    ledger._record_session_mount({"stub_session_token": "tok-other", "server_name": "beta"})
    ledger._SESSION_MOUNTS_OVERFLOWED.add(ledger._mount_key("tok-full"))
    pool, _alpha, _beta = await _pool_with_both()
    writer = _writer()

    frame = {"type": "replace-targets", "servers": ["alpha"], "targets": _entries("ALPHA", "-V")}
    await control._serve_control_frame(frame, writer, pool)

    reply = _reply(writer)
    assert reply["mounted"] == [ledger._mount_key("tok-used")]
    assert reply["unplaced"] == [ledger._mount_key("tok-full")]
    assert reply["complete"] is True


@pytest.mark.asyncio
async def test_a_long_server_name_is_matched_as_the_ledger_cut_it(
    routed, approved, owner, ledger, monkeypatch
):
    """The ledger keeps a name cut to its cap; the match cuts it the same way."""
    approved["ALPHA"] = [["-V"]]
    monkeypatch.setattr(ledger, "_MOUNT_NAME_CAP", 3)
    ledger._record_session_mount({"stub_session_token": "tok-used", "server_name": "alpha"})
    pool, _alpha, _beta = await _pool_with_both()
    writer = _writer()

    frame = {"type": "replace-targets", "servers": ["alpha"], "targets": _entries("ALPHA", "-V")}
    await control._serve_control_frame(frame, writer, pool)

    assert _reply(writer)["mounted"] == [ledger._mount_key("tok-used")]


@pytest.mark.asyncio
async def test_a_server_with_a_private_backend_is_left_to_the_restart(routed, approved, owner):
    """A drain leaves a connection-private backend alone, so it would keep the old launch."""
    approved["ALPHA"] = [["-V"]]
    pool, alpha, _beta = await _pool_with_both()
    private = _backend(_key("alpha", "p"))

    async def _spawn():
        return private

    await pool.acquire_exclusive(private.pool_key, "stub-1", _spawn)
    writer = _writer()

    frame = {"type": "replace-targets", "servers": ["alpha"], "targets": _entries("ALPHA", "-V")}
    await control._serve_control_frame(frame, writer, pool)

    reply = _reply(writer)
    assert reply["type"] == "replace-targets-rejected"
    assert "connection-private" in reply["reason"]
    assert _folded(_targets_now()) == _folded(routed)
    await _reaped(pool)
    assert alpha.shutdown.await_count == 0

    # Dropped, it has no launch to be old: its chat is reset, which ends it.
    frame = {"type": "replace-targets", "servers": ["alpha"], "targets": {}, "dropped": ["alpha"]}
    await control._serve_control_frame(frame, writer, pool)

    assert _reply(writer)["type"] == "targets-replaced"
    await _reaped(pool)
    assert private.shutdown.await_count == 0


def test_chats_to_reset_keeps_only_the_chats_it_can_place_as_unused():
    import hashlib

    class _Sessions:
        tokens = {"used": "t1", "other": "t2", "lost": "t3", "claude": ""}

        def session_keys(self):
            return frozenset(self.tokens)

        def get_provider(self, key):
            # The ACP providers keep the token on their client.
            return SimpleNamespace(client=SimpleNamespace(session_identity_token=self.tokens[key]))

    def digest(token):
        return hashlib.sha256(token.encode()).hexdigest()

    reply = {"mounted": [digest("t1")], "unplaced": [digest("t3")], "complete": True}
    assert target_replace.chats_to_reset(_Sessions(), reply) == ["claude", "lost", "used"]
    # A ledger that may have forgotten a session cannot prove any chat unused.
    assert target_replace.chats_to_reset(_Sessions(), {**reply, "complete": False}) == [
        "claude",
        "lost",
        "other",
        "used",
    ]


def test_a_confined_chat_is_reset_since_its_stubs_never_register():
    """A chat confined beyond ``standard`` runs each server itself (``PER_CHAT_ENV``),
    so the mount ledger never names it and it would keep the old launch."""
    from kiro_crew.mcp_gateway.session_confinement import PER_CHAT_ENV

    mark = {PER_CHAT_ENV: "1"}

    class _Sessions:
        def session_keys(self):
            return frozenset({"confined", "confined-runtime", "shared", "shared-runtime"})

        def get_provider(self, key):
            if key.endswith("-runtime"):
                # After a cold start the client is a session handle on a shared
                # runtime, which holds the mark.
                runtime = SimpleNamespace(_extra_env=mark if key.startswith("confined") else {})
                client = SimpleNamespace(session_identity_token=f"tok-{key}", _runtime=runtime)
            else:
                env = mark if key == "confined" else {}
                client = SimpleNamespace(session_identity_token=f"tok-{key}", _extra_env=env)
            return SimpleNamespace(client=client)

    reply = {"mounted": [], "unplaced": [], "complete": True}
    assert target_replace.chats_to_reset(_Sessions(), reply) == ["confined", "confined-runtime"]


def test_only_a_chat_that_applies_an_mcp_change_itself_is_spared_the_reset_for_an_add():
    class _Sessions:
        def session_keys(self):
            return frozenset({"plain", "reinjects", "relaunches", "gone"})

        def get_provider(self, key):
            if key == "gone":
                return None
            return SimpleNamespace(
                mcp_config_wire_reinject=key == "reinjects",
                mcp_config_relaunch_reload=key == "relaunches",
            )

    assert target_replace.chats_without_the_added(_Sessions()) == ["plain"]


def test_a_swap_applies_only_when_nothing_else_moved():
    beta = _entries("BETA", "-V")
    running = {**_entries("ALPHA", "-V"), **beta}
    new_alpha, gamma = _entries("ALPHA", "-c", "1"), _entries("GAMMA", "-V")

    assert target_replace.plan_swap(
        running, {**new_alpha, **beta}, ["alpha"]
    ) == target_replace.TargetSwap(changed=("alpha",), targets=new_alpha)
    assert target_replace.plan_swap(
        running, {**running, **gamma}, ["gamma"]
    ) == target_replace.TargetSwap(added=("gamma",), targets=gamma)
    assert target_replace.plan_swap(running, beta, ["alpha"]) == target_replace.TargetSwap(
        dropped=("alpha",)
    )
    # All three in one pass.
    assert target_replace.plan_swap(
        running, {**new_alpha, **gamma}, ["alpha", "beta", "gamma"]
    ) == target_replace.TargetSwap(
        changed=("alpha",), added=("gamma",), dropped=("beta",), targets={**new_alpha, **gamma}
    )
    # A server that is not named moved too, came, or went.
    assert (
        target_replace.plan_swap(running, {**new_alpha, **_entries("BETA", "-c", "1")}, ["alpha"])
        is None
    )
    assert target_replace.plan_swap(running, {**running, **gamma}, ["alpha"]) is None
    assert target_replace.plan_swap(running, new_alpha, ["alpha"]) is None
    # A named server that no pass resolves needs nothing from the daemon.
    assert target_replace.plan_swap(running, running, ["gamma"]) == target_replace.TargetSwap()


def test_two_names_that_share_an_entry_are_left_to_the_restart():
    """``my-srv`` and ``my_srv`` have one target, so neither can change alone."""
    running, new = _entries("MY_SRV", "-V"), _entries("MY_SRV", "-c", "1")

    assert target_replace.plan_swap(running, new, ["my-srv"], ["beta"]) is not None
    assert target_replace.plan_swap(running, new, ["my-srv"], ["beta", "my_srv"]) is None
    assert target_replace.plan_swap(running, new, ["my-srv", "my_srv"]) is None


def test_a_server_is_not_dropped_by_a_name_another_one_has_too():
    """``acme/new`` is ``acme-new`` to the daemon, which would refuse the calls of both."""
    raw, plain = _entries("ACME/NEW", "-V"), _entries("ACME_NEW", "-c", "1")
    both = ["acme/new", "acme-new"]

    assert target_replace.plan_swap({**raw, **plain}, plain, both) is None
    assert target_replace.plan_swap(raw, plain, both) is None
    assert target_replace.plan_swap({**raw, **plain}, {}, both) == target_replace.TargetSwap(
        dropped=("acme-new", "acme/new")
    )
    assert target_replace.plan_swap(raw, {}, both) == target_replace.TargetSwap(
        dropped=("acme/new",)
    )


def test_a_server_two_agents_declare_differently_is_left_to_the_restart():
    """An old stub falls back to the bare, first-declared entry: another agent's launch."""
    two_launches = {**_entries("ALPHA", "-V"), **_entries("ALPHA", "-c", "1")}
    two_launches[_PREFIX + "ALPHA"] = _spec("-V")
    one = _entries("ALPHA", "-c", "2")

    assert target_replace.plan_swap(two_launches, one, ["alpha"]) is None
    assert target_replace.plan_swap(one, two_launches, ["alpha"]) is None
    # No chat holds an old stub of it when it is new, and none keeps one when it goes.
    assert target_replace.plan_swap({}, two_launches, ["alpha"]) == target_replace.TargetSwap(
        added=("alpha",), targets=two_launches
    )
    assert target_replace.plan_swap(two_launches, {}, ["alpha"]) == target_replace.TargetSwap(
        dropped=("alpha",)
    )


@pytest.mark.asyncio
async def test_the_manager_takes_the_new_map_only_when_the_daemon_did():
    from kiro_crew.mcp_gateway.manager import GatewayManager, GatewaySpec

    old = {**_entries("ALPHA", "-V"), **_entries("BETA", "-V")}
    new = {**_entries("ALPHA", "-c", "1"), **_entries("BETA", "-V")}
    swap = target_replace.plan_swap(old, new, ["alpha"])
    assert swap is not None
    manager = GatewayManager(GatewaySpec(socket_path=Path("/nonexistent.sock"), mcp_target_env=old))
    sent: list[dict] = []

    async def _refused(frame):
        sent.append(frame)
        return {"type": "replace-targets-rejected", "reason": "no"}

    manager._control_roundtrip = _refused  # type: ignore[method-assign]
    assert await target_replace.replace_targets(manager, swap, new, keep_alive=["alpha"]) is None
    assert manager._spec.mcp_target_env == old
    assert manager._spec.keep_alive_servers == ()
    # Only alpha's entries go on the wire.
    assert sent[0]["targets"] == _entries("ALPHA", "-c", "1")

    async def _took(frame):
        return {"type": "targets-replaced", "servers": frame["servers"]}

    manager._control_roundtrip = _took  # type: ignore[method-assign]
    reply = await target_replace.replace_targets(manager, swap, new, keep_alive=["alpha"])
    assert (reply or {}).get("type") == "targets-replaced"
    # A watchdog respawn now bakes the new map and the new list.
    assert manager._spec.mcp_target_env == new
    assert manager._spec.keep_alive_servers == ("alpha",)


@pytest.mark.asyncio
async def test_a_swap_that_changes_no_target_sends_nothing():
    from kiro_crew.mcp_gateway.manager import GatewayManager, GatewaySpec

    env = _entries("ALPHA", "-V")
    manager = GatewayManager(GatewaySpec(socket_path=Path("/nonexistent.sock"), mcp_target_env=env))
    manager._control_roundtrip = AsyncMock()  # type: ignore[method-assign]

    reply = await target_replace.replace_targets(manager, target_replace.TargetSwap(), env)

    assert reply == {"type": "targets-replaced", "servers": [], "complete": True}
    assert manager._control_roundtrip.await_count == 0

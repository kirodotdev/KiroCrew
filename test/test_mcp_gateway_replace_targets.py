"""One routed server's launch change swaps its target in the running daemon.

Before the ``replace-targets`` control frame, a moved launch of any one routed
server stopped the whole gateway daemon and reset every open chat (reported on
Slack: one shared server's change reset chats that never used it). The frame
swaps only the named servers' ``KIROCREW_MCP_TARGET_*`` entries and drains only
their backends, and only for the owning gateway, an already-routed server and an
approved launch.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_mcp_gateway_recycle_server import _backend, _key

from kiro_crew.mcp_gateway import launch_approval, rewriter
from kiro_crew.mcp_gateway.daemon import control
from kiro_crew.mcp_gateway.pool import BackendPool
from kiro_crew.mcp_gateway.target_replace import (
    changed_entries,
    chats_to_reset,
    replace_targets,
)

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
@pytest.mark.parametrize(
    ("servers", "targets", "why"),
    [
        # A server this daemon does not route: the routed set cannot grow.
        (["gamma"], _entries("GAMMA", "-V"), "not routed"),
        # An entry of a server the frame does not name.
        (["alpha"], {**_entries("ALPHA", "-V"), **_entries("BETA", "-c", "1")}, "not a target"),
        # A named server left with no entry: the routed set cannot shrink.
        (["alpha", "beta"], _entries("ALPHA", "-V"), "no new target"),
        # A launch the approval store does not admit.
        (["alpha"], _entries("ALPHA", "-c", "import os"), "not an approved launch"),
        (["alpha"], {_PREFIX + "ALPHA": 7}, "invalid 'targets'"),
        ([], _entries("ALPHA", "-V"), "invalid 'servers'"),
    ],
)
async def test_a_frame_that_would_do_more_than_swap_is_refused(
    routed, approved, owner, servers, targets, why
):
    approved["ALPHA"] = [["-V"]]
    approved["GAMMA"] = [["-V"]]
    approved["BETA"] = [["-c", "1"]]
    pool, alpha, beta = await _pool_with_both()
    writer = _writer()

    frame = {"type": "replace-targets", "servers": servers, "targets": targets}
    await control._serve_control_frame(frame, writer, pool)

    reply = _reply(writer)
    assert reply["type"] == "replace-targets-rejected"
    assert why in reply["reason"]
    assert _folded(_targets_now()) == _folded(routed)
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
    assert alpha.shutdown.await_count == 0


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
    assert chats_to_reset(_Sessions(), reply) == ["claude", "lost", "used"]
    # A ledger that may have forgotten a session cannot prove any chat unused.
    assert chats_to_reset(_Sessions(), {**reply, "complete": False}) == [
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
    assert chats_to_reset(_Sessions(), reply) == ["confined", "confined-runtime"]


def test_a_swap_applies_only_when_nothing_else_moved():
    running = {**_entries("ALPHA", "-V"), **_entries("BETA", "-V")}
    new_alpha = _entries("ALPHA", "-c", "1")

    assert changed_entries(running, {**new_alpha, **_entries("BETA", "-V")}, ["alpha"]) == new_alpha
    # Another server's target moved too.
    assert changed_entries(running, {**new_alpha, **_entries("BETA", "-c", "1")}, ["alpha"]) is None
    # The routed set grew, or alpha's new launch was refused and dropped.
    assert changed_entries(running, {**running, **_entries("GAMMA", "-V")}, ["alpha"]) is None
    assert changed_entries(running, _entries("BETA", "-V"), ["alpha"]) is None


def test_a_server_two_agents_declare_differently_is_left_to_the_restart():
    """An old stub falls back to the bare, first-declared entry: another agent's launch."""
    two_launches = {**_entries("ALPHA", "-V"), **_entries("ALPHA", "-c", "1")}
    two_launches[_PREFIX + "ALPHA"] = _spec("-V")
    one = _entries("ALPHA", "-c", "2")

    assert changed_entries(two_launches, one, ["alpha"]) is None
    assert changed_entries(one, two_launches, ["alpha"]) is None


@pytest.mark.asyncio
async def test_the_manager_takes_the_new_map_only_when_the_daemon_did():
    from kiro_crew.mcp_gateway.manager import GatewayManager, GatewaySpec

    old = {**_entries("ALPHA", "-V"), **_entries("BETA", "-V")}
    new = {**_entries("ALPHA", "-c", "1"), **_entries("BETA", "-V")}
    manager = GatewayManager(GatewaySpec(socket_path=Path("/nonexistent.sock"), mcp_target_env=old))
    sent: list[dict] = []

    async def _refused(frame):
        sent.append(frame)
        return {"type": "replace-targets-rejected", "reason": "no"}

    manager._control_roundtrip = _refused  # type: ignore[method-assign]
    assert await replace_targets(manager, ["alpha"], new) is None
    assert manager._spec.mcp_target_env == old
    # Only alpha's entries go on the wire.
    assert sent[0]["targets"] == _entries("ALPHA", "-c", "1")

    async def _took(frame):
        return {"type": "targets-replaced", "servers": frame["servers"]}

    manager._control_roundtrip = _took  # type: ignore[method-assign]
    assert (await replace_targets(manager, ["alpha"], new) or {}).get("type") == "targets-replaced"
    # A watchdog respawn now bakes the new map.
    assert manager._spec.mcp_target_env == new

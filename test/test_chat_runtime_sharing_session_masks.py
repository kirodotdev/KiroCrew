"""A session with masks shares an engine only inside its own session tree.

An edition may hide directories from a session's process, or hand some back read-only
(``SandboxPolicy.session_masks``). The masks are the process's, resolved once for the
session it was started for, so with the runtime fabric's one pool a chat of another tree
would run under the founder's folders. The placement therefore keys the tree beside the
pool for a masked session, a warm spare included, and a session whose masks cannot be
read keeps an engine of its own. A session the placement refuses keeps main's limits.
"""

from __future__ import annotations

import asyncio
import itertools
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider

import kiro_crew.platform.context as platform_context
import kiro_crew.runtime_ownership as ro
from kiro_crew import limits_off, runtime_spare, session_environment, session_mounts, turn_class
from kiro_crew.acp import launch_fabric
from kiro_crew.acp.chat_runtime_sharing import set_share_tree_placement_reader
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.platform.interfaces import SessionMasks
from kiro_crew.providers import chat_share, chat_share_fabric
from kiro_crew.testing.ids import UNALLOCATABLE_PID

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

A1, A2 = "dashboard:chat-1-1790000001", "dashboard:chat-2-1790000002"
B1, C1 = "dashboard:chat-3-1790000003", "dashboard:chat-4-1790000004"
#: Two chats of tree A; B and C are trees of their own.
_ROOTS = {A1: A1, A2: A1, B1: B1, C1: C1}


class _Runtime:
    acp_backend = ACP_BACKEND_KAS
    work_scratch_dir = None

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.alive = True

    def is_alive(self) -> bool:
        return self.alive

    async def kill(self, *, expected: bool, reason: str) -> None:
        self.alive = False


class _Edition:
    """``masks``: session key -> its answer, or an exception, or a list used up in turn."""

    def __init__(self) -> None:
        self.masks: dict[str, object] = {}

    def session_masks(self, identity):
        answer = self.masks.get(identity.session_key, SessionMasks())
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def edition(monkeypatch):
    policy = _Edition()
    monkeypatch.setattr(
        platform_context, "current_context", lambda: SimpleNamespace(sandbox=policy)
    )
    set_share_tree_placement_reader(lambda key: (_ROOTS[key], True))
    ro._reset_for_tests()
    yield policy
    ro._reset_for_tests()
    set_share_tree_placement_reader(None)


def _hidden(name: str) -> SessionMasks:
    return SessionMasks(hidden_dirs=("/state",), readonly_dirs=(f"/state/{name}",))


def _readonly(name: str) -> SessionMasks:
    return SessionMasks(readonly_dirs=(f"/state/{name}",))


class _Provider(_PlacementProvider):
    def __init__(self, key: str) -> None:
        super().__init__(backend=ACP_BACKEND_KAS)
        self._key = key
        self.owning_app = ""

    def _owning_session_key(self) -> str:
        return self._key


async def _holds(self):
    return (
        self._spec_generation,
        self._raw_era,
        self._sandbox_tier,
        self._forward_ssh,
        self._kas_telemetry,
    )


async def _native_never(*_args) -> bool:
    return False


class _Gateway:
    """Starts chats through the real placement and lease table, on stand-in engines."""

    def __init__(self) -> None:
        self._pids = itertools.count(UNALLOCATABLE_PID + 1)
        self.refused = MagicMock()

    async def _spawn(self) -> _Runtime:
        return _Runtime(next(self._pids))

    async def resolve(self, provider):
        cfg = SimpleNamespace(
            dashboard=SimpleNamespace(feature_previews={}),
            agent=SimpleNamespace(chat_runtime_sharing_max_sessions=64),
        )
        with (
            patch("kiro_crew.config.live.snapshot", return_value=cfg),
            patch.object(chat_share, "kas_chat_sharing_ready", return_value=True),
            patch.object(chat_share, "member_scope_of", return_value=("", "")),
            patch.object(chat_share, "record_refused", self.refused),
            patch.object(chat_share_fabric, "_refuses_native_subagents", _native_never),
        ):
            return await chat_share_fabric.resolve_chat_share(
                provider,
                work_dir="/w",
                agent="kirocrew",
                sandbox_mode="auto",
                extra_env={},
                mcp_gateway_overlay=None,
                mcp_gateway_socket=None,
                configured_model="",
                launch_agent="",
                remote_workspace=False,
            )

    async def start(self, key: str):
        share = await self.resolve(_Provider(key))
        assert share is not None
        with (
            patch.object(chat_share_fabric.ChatSharePlacement, "_read_confirmation", _holds),
            patch.object(chat_share_fabric, "_refuses_native_subagents", _native_never),
            patch("kiro_crew.agent.require_fork_governance"),
        ):
            runtime = await share.place(self._spawn)
        return share, runtime


@pytest.mark.parametrize("masks", [_hidden, _readonly])
def test_two_trees_with_masks_never_share_an_engine(edition, masks):
    edition.masks = {k: masks(k[-1]) for k in _ROOTS}

    async def scenario():
        gateway = _Gateway()
        a1, engine_a = await gateway.start(A1)
        b1, engine_b = await gateway.start(B1)
        assert engine_b is not engine_a and not b1.joined
        a2, again = await gateway.start(A2)
        assert again is engine_a and a2.joined, "a chat of the same tree shares, as on main"
        assert a1.key.trust_scope == b1.key.trust_scope, "the pool itself is still one"

    asyncio.run(scenario())


def test_a_warm_spare_is_taken_only_by_its_own_tree(edition, monkeypatch):
    # Windows keeps no spare for an engine keyed by its folder (test_rf_row_72_*).
    monkeypatch.setattr(runtime_spare, "_holds_folder", lambda _entry: False)
    edition.masks = {k: _hidden(k[-1]) for k in _ROOTS}

    async def scenario():
        gateway = _Gateway()
        a1, spare = await gateway.start(A1)
        assert await ro.table().release(a1.lease, keep_spare=True) is None, "kept warm"
        _, engine_b = await gateway.start(B1)
        assert engine_b is not spare
        a2, taken = await gateway.start(A2)
        assert taken is spare and a2.joined

    asyncio.run(scenario())


def test_a_session_without_masks_keeps_the_one_pool_and_no_masked_engine(edition):
    edition.masks = {A1: _hidden("a")}

    async def scenario():
        gateway = _Gateway()
        _, masked = await gateway.start(A1)
        _, plain = await gateway.start(B1)
        c1, joined = await gateway.start(C1)
        assert plain is not masked
        assert joined is plain and c1.key.mask_tree == ""

    asyncio.run(scenario())


def test_a_session_whose_masks_cannot_be_read_keeps_an_engine_of_its_own(edition):
    edition.masks = {A1: OSError("unreadable")}
    gateway, provider = _Gateway(), _Provider(A1)
    assert asyncio.run(gateway.resolve(provider)) is None
    gateway.refused.assert_called_once_with("session_masks_unreadable", backend=ACP_BACKEND_KAS)

    # The next placement of the same provider reads the facts again.
    edition.masks = {}
    assert asyncio.run(gateway.resolve(provider)) is not None
    runtime = SimpleNamespace()
    chat_share_fabric.carry_refusal(provider, runtime)
    assert runtime._join_refusal == ""


@pytest.mark.parametrize("late", [_hidden("a"), OSError("unreadable")])
def test_masks_that_change_during_a_placement_leave_the_shared_engine(edition, late):
    async def scenario():
        gateway = _Gateway()
        _, pool = await gateway.start(B1)
        edition.masks = {A1: [SessionMasks(), late]}
        share, engine = await gateway.start(A1)
        assert engine is not pool and not share.joined
        c1, joined = await gateway.start(C1)
        assert joined is pool and c1.joined, "the pool lost nothing but that lease"

    asyncio.run(scenario())


def test_the_masks_are_read_off_the_event_loop(edition, monkeypatch):
    on_loop = []

    def session_masks(identity):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_loop.append(False)
        else:
            on_loop.append(True)
        return SessionMasks()

    monkeypatch.setattr(edition, "session_masks", session_masks, raising=False)
    asyncio.run(_Gateway().start(A1))
    assert on_loop and not any(on_loop)


# -- a refused session keeps main's limits ------------------------------------------


@pytest.fixture
def kas_gateway(monkeypatch):
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_backend_refusal", lambda *_a, **_k: "")


def test_a_refused_arrival_takes_no_default_lift(kas_gateway):
    names = limits_off.OFF_BY_DEFAULT | limits_off.START_OFF_BY_DEFAULT
    with limits_off.arriving(ACP_BACKEND_KAS):
        assert all(limits_off.lifted(name) for name in names)
    with limits_off.arriving(ACP_BACKEND_KAS, "session_workspace"):
        assert not any(limits_off.lifted(name) for name in names)
        assert limits_off.gateway_lifted(limits_off.HOST_MEMORY), "the gateway's own answer"


@pytest.mark.parametrize("bound", [False, True])
def test_a_refused_start_s_own_engine_launches_under_main_s_limits(edition, kas_gateway, bound):
    """The placement's refusal reaches the two launch reads (scope ceiling, xdist cap)."""
    if bound:
        workspace = session_mounts.SessionWorkspace(roots=("/r",), workdir="/r/w")
        session_mounts.bind(A1, workspace)
    seen = []

    class _Host:
        async def _to_thread_guarding_sandbox(self, fn, *args):
            return await asyncio.to_thread(fn, *args)

    def read(value):
        seen.append(limits_off.lifted(limits_off.HOST_MEMORY))
        return value

    async def scenario():
        provider, host = _Provider(A1), _Host()
        assert (await _Gateway().resolve(provider) is None) is bound
        chat_share_fabric.carry_refusal(provider, host)
        await launch_fabric.scope_argv(host, ACP_BACKEND_KAS, read, ["kas"])
        await launch_fabric.inject_xdist_auto_cap(host, ACP_BACKEND_KAS, read, {})

    asyncio.run(scenario())
    assert seen == [not bound] * 2


@pytest.mark.parametrize("why", ["session_workspace", "session_environment"])
def test_a_session_a_fact_refuses_is_priced_an_engine_of_its_own(kas_gateway, monkeypatch, why):
    monkeypatch.setattr(
        "kiro_crew.config.live.snapshot",
        lambda: SimpleNamespace(agent=SimpleNamespace(acp_backend=ACP_BACKEND_KAS)),
    )
    assert turn_class.own_scope(A1, ACP_BACKEND_KAS) is False
    if why == "session_workspace":
        monkeypatch.setattr(session_mounts, "confined", lambda key: key == A1)
    else:
        monkeypatch.setattr(
            session_environment, "remote_workspace_for", lambda key: ("env", "/work")
        )
    assert turn_class.own_scope(A1, ACP_BACKEND_KAS) is True

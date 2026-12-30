"""Placement fakes shared by the ``test_chat_runtime_sharing*`` files."""

from __future__ import annotations

import itertools
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from kiro_crew.acp_backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.testing.ids import UNALLOCATABLE_PID


class _PlacementClient:
    backend = ACP_BACKEND_KIRO


class _PlacementProvider:
    """The ``AcpProvider`` fields ``ChatSharePlacement`` reads."""

    def __init__(self, era: str = "acct-A", reader=None, backend: str = ACP_BACKEND_KIRO) -> None:
        self._client = _PlacementClient()
        self._client.backend = backend
        self.memory_mode = "persistent"
        self.member_context = False
        self._shared_scratch = None
        self._harness_pin = ""
        self.pre_spawn_identity = era
        self.spawn_identity_reader = reader

    def _tool_search_settings(self):
        return None

    def _resolve_effort(self):
        return None

    def _owning_session_key(self) -> str:
        return "dashboard:chat-1-1790000000"


def make_placement(era: str = "acct-A", provider=None, **overrides):
    """Main's placement with the runtime fabric off, the fabric's with it on."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew.providers.chat_share_fabric import ChatSharePlacement, _folder_inputs

        # Every placement here shares one pool unless a test says not.
        scope = {"principal": "owner-1"}
    else:
        from kiro_crew.providers.chat_share import ChatSharePlacement

        # Every placement here is a session of one tree unless a test says not.
        scope = {"tree_root": "dashboard:chat-1-1790000000"}
    args = dict(
        work_dir="/home/u/.kirocrew/workspace",
        agent="kirocrew",
        sandbox_mode="auto",
        extra_env={},
        mcp_gateway_overlay=None,
        mcp_gateway_socket=None,
        configured_model="",
        launch_agent="",
        session_key="dashboard:chat-1-1790000000",
        cap=10,
        spec_generation="gen-1",
        sandbox_tier="auto",
        forward_ssh=False,
        **scope,
    )
    args.update(overrides)
    provider = provider or _PlacementProvider(era=era)
    if runtime_fabric_on() and "sealed_paths" not in args:
        # As ``resolve_chat_share`` reads them: the re-check after the acquisition reads the
        # host's own home, which can hold a ``~/.docker``.
        args["sealed_paths"], _ = _folder_inputs(
            args["work_dir"], provider._client.backend, args["sandbox_mode"]
        )
    return ChatSharePlacement(provider, **args)


def confirming(*answers):
    """A ``_read_confirmation`` stand-in answering *answers* in turn, then the last forever.

    An answer of five leaves out codex's sandbox setting, which is then off.
    """
    pending = [(*answer, False) if len(answer) == 5 else answer for answer in answers]

    async def read():
        return pending.pop(0) if len(pending) > 1 else pending[0]

    return read


class StandInEngine:
    """An engine process that only counts as alive or not."""

    acp_backend = ACP_BACKEND_KAS
    work_scratch_dir = None

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.alive = True

    def is_alive(self) -> bool:
        return self.alive

    async def kill(self, *, expected: bool, reason: str) -> None:
        self.alive = False


class SessionPlacementProvider(_PlacementProvider):
    """A KAS start of the session *key*."""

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
        self._codex_external_sandbox,
    )


async def _native_never(*_args) -> bool:
    return False


class PlacementGateway:
    """Starts chats through the real placement and lease table, on stand-in engines."""

    def __init__(self, work_dir: str = "/w") -> None:
        self._pids = itertools.count(UNALLOCATABLE_PID + 1)
        self.refused = MagicMock()
        self.work_dir = work_dir

    async def _spawn(self) -> StandInEngine:
        return StandInEngine(next(self._pids))

    async def resolve(self, provider):
        from kiro_crew.providers import chat_share_fabric

        cfg = SimpleNamespace(
            dashboard=SimpleNamespace(feature_previews={}),
            agent=SimpleNamespace(chat_runtime_sharing_max_sessions=64),
        )
        with (
            patch("kiro_crew.config.live.snapshot", return_value=cfg),
            patch.object(chat_share_fabric, "kas_chat_sharing_ready", return_value=True),
            patch.object(chat_share_fabric, "member_scope_of", return_value=("", "")),
            patch.object(chat_share_fabric, "record_refused", self.refused),
            patch.object(chat_share_fabric, "_refuses_native_subagents", _native_never),
        ):
            return await chat_share_fabric.resolve_chat_share(
                provider,
                work_dir=self.work_dir,
                agent="kirocrew",
                sandbox_mode="auto",
                extra_env={},
                mcp_gateway_overlay=None,
                mcp_gateway_socket=None,
                configured_model="",
                launch_agent="",
                remote_workspace=False,
            )

    async def place(self, share):
        from kiro_crew.providers import chat_share_fabric

        with (
            patch.object(chat_share_fabric.ChatSharePlacement, "_read_confirmation", _holds),
            patch.object(chat_share_fabric, "_refuses_native_subagents", _native_never),
            patch("kiro_crew.agent.require_fork_governance"),
        ):
            return await share.place(self._spawn)

    async def start(self, key: str):
        share = await self.resolve(SessionPlacementProvider(key))
        assert share is not None
        return share, await self.place(share)

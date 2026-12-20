"""Main's own tests for ``test_kas_subagent_sharing.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
)
from kiro_crew.config import KiroCrewConfig
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.subagent import SubagentInfo, SubagentManager

_SID = "sess_5d1c2b3a-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
_CLOSE_CAPS = {"sessionCapabilities": {"close": {}, "delete": {}}}
_PARENT = "dashboard:kas-parent"


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers) -> None:
    """Every manager built here opens tasks.db; close it at teardown, not at GC."""


def _cfg(*, session_sharing: bool = True, sandbox: str = "standard") -> MagicMock:
    cfg = MagicMock()
    cfg.agent.session_sharing = session_sharing
    cfg.agent.sandbox = sandbox
    cfg.agent.role_models = {}
    cfg.agent.role_efforts = {}
    cfg.resolve_session_effort = MagicMock(return_value="")
    return cfg


@pytest.fixture
def cfg():
    """One config for both readers (``kiro_crew.subagent`` and the host check)."""
    value = _cfg()
    with patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=value):
        yield value


def _runtime(
    tmp_path,
    *,
    backend: str = ACP_BACKEND_KAS,
    caps=None,
    engine: str = "0.66.127",
    sandbox_mode: str = "standard",
) -> AcpRuntime:
    runtime = AcpRuntime(work_dir=tmp_path, sandbox_mode=sandbox_mode, acp_backend=backend)
    runtime._process = object()  # type: ignore[assignment]
    runtime._agent_capabilities = dict(_CLOSE_CAPS if caps is None else caps)
    runtime._harness.bundle_engine_version = engine
    return runtime


def _started_provider(runtime: AcpRuntime, *, chat_shared: bool = False) -> AcpProvider:
    """A provider after its start put an ``AcpSessionProvider`` in ``_client``."""
    provider = AcpProvider(acp_backend=runtime.acp_backend)
    handle = AcpSessionHandle(_SID, asyncio.Queue(), runtime)
    provider._client = AcpSessionProvider(  # type: ignore[assignment]
        handle, runtime, shared_runtime=chat_shared
    )
    return provider


class TestProviderEligibility:

    def test_a_kas_parent_on_a_chat_shared_process_is_not_eligible(self, tmp_path, cfg):
        provider = _started_provider(_runtime(tmp_path), chat_shared=True)
        assert provider.is_session_sharing_eligible is False


class _KasParent:
    """A manager whose parent session is a real KAS provider over a real runtime."""

    def __init__(self, tmp_path, **runtime_kwargs) -> None:
        self.runtime = _runtime(tmp_path, **runtime_kwargs)
        self.provider = _started_provider(self.runtime)
        sessions = MagicMock()
        sessions.get_provider = MagicMock(return_value=self.provider)
        sessions.is_session_sharing_eligible = MagicMock(
            side_effect=lambda _key: self.provider.is_session_sharing_eligible
        )
        sessions.aws_profile_split_possible = MagicMock(return_value=False)
        sessions._subagent_runtimes = {}
        self.sessions = sessions
        self.cfg = KiroCrewConfig.load()
        self.manager = SubagentManager(
            sessions=sessions, ctx_builder=MagicMock(), is_yolo=lambda: True
        )

    def info(self, **kwargs) -> SubagentInfo:
        kwargs.setdefault("agent", "kirocrew")
        info = SubagentInfo(
            id=kwargs.pop("id", "child"), task="t", parent_session_key=_PARENT, **kwargs
        )
        self.manager._agents[info.id] = info
        return info

    def shared(self, info: SubagentInfo, child_aws_profile=None) -> bool:
        return self.manager._sharing_plan(
            info, cfg=self.cfg, child_aws_profile=child_aws_profile
        ).shared

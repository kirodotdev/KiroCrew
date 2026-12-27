"""A conversation main keeps on a process of its own never shares an engine.

Main's rule (``acp.chat_runtime_sharing.chat_sharing_ineligible_reason``) refuses a
session ``session_mounts`` binds to a working directory (``session_workspace``): a
shared process was spawned in another folder. With the runtime fabric on, the placement
reads the fabric's copy of that rule (``acp.chat_runtime_sharing_fabric``), which pools
more origins than main's, a Crew API turn among them; so the copy must refuse every
session main's rule keeps on a process of its own, and this file holds it to that by
reading both rules' codes from their source.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider

from kiro_crew import limits_off, session_mounts
from kiro_crew.acp import chat_runtime_sharing as sharing
from kiro_crew.acp import chat_runtime_sharing_fabric as sharing_fabric
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.dashboard.crew_api_responses import session_key_for
from kiro_crew.providers import chat_share, chat_share_fabric

#: The fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: A Crew API turn's session (``crew_api_responses._run`` binds this key), a dashboard
#: chat, a workflow step and a cron run: each shares an engine with the fabric on
#: while it has no working directory of its own.
_POOLED_KEYS = (
    session_key_for("resp-0123456789abcdef", ""),
    "dashboard:chat-1-1790000000",
    "wf-pool:wf_000002:3",
    "cron:nightly-digest",
)
#: Refusals that are the operator's switches or a harness that never shares: a KAS
#: session the placement refuses for any other reason runs on an engine of its own.
_NOT_AN_OWN_ENGINE = frozenset(
    {"sharing_disabled", "harness_switched_off", "backend_not_chat_shareable"}
)


def _returned_codes(function) -> set[str]:
    """Every non-empty string literal *function* returns, read from its source."""
    tree = ast.parse(inspect.getsource(function))
    return {
        node.value.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Return)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        and node.value.value
    }


@pytest.fixture
def bound():
    """``bound(key)``: run *key*'s session in a working directory of its own."""

    def bind(key: str) -> None:
        session_mounts.bind(key, session_mounts.SessionWorkspace(roots=("/r",), workdir="/r/w"))

    return bind


def _reason(key: str) -> str:
    return sharing_fabric.chat_sharing_ineligible_reason(
        session_key=key,
        memory_mode="persistent",
        sharing_enabled=True,
        backend=ACP_BACKEND_KAS,
        member_context=False,
        kas_engine_ready=True,
        member_scope_known=True,
        harness_enabled=True,
    )


def test_every_refusal_main_s_rule_returns_the_fabric_rule_returns_too():
    main_codes = _returned_codes(sharing.chat_sharing_ineligible_reason)
    fabric_codes = _returned_codes(sharing_fabric.chat_sharing_ineligible_reason)
    assert "session_workspace" in main_codes, "the source harvest missed main's newest rule"
    assert main_codes - fabric_codes == set(), "a session main keeps alone would share on"


def test_every_fabric_refusal_on_kas_prices_an_engine_of_its_own():
    """The agent budget prices a KAS session the placement refuses as its own engine
    (``limits_off.OWN_ENGINE_REFUSALS``); a refusal missing there is priced as lean."""
    fabric_codes = _returned_codes(sharing_fabric.chat_sharing_ineligible_reason)
    assert fabric_codes - _NOT_AN_OWN_ENGINE == set(limits_off.OWN_ENGINE_REFUSALS)


@pytest.mark.parametrize("key", _POOLED_KEYS)
def test_a_workspace_bound_session_is_refused_where_it_would_otherwise_share(bound, key):
    assert _reason(key) == ""
    bound(key)
    assert _reason(key) == "session_workspace"
    session_mounts.unbind(key)
    assert _reason(key) == ""


class _Provider(_PlacementProvider):
    def __init__(self, key: str) -> None:
        super().__init__(backend=ACP_BACKEND_KAS)
        self._key = key
        self.owning_app = ""

    def _owning_session_key(self) -> str:
        return self._key


def _resolve(key: str, refused: MagicMock, engine_read: MagicMock):
    """The start's placement through main's entry, which the switch sends to the fabric."""
    cfg = SimpleNamespace(
        dashboard=SimpleNamespace(feature_previews={}),
        agent=SimpleNamespace(chat_runtime_sharing_max_sessions=64),
    )

    async def scenario():
        with (
            patch("kiro_crew.config.live.snapshot", return_value=cfg),
            patch.object(chat_share_fabric, "kas_chat_sharing_ready", engine_read),
            patch.object(chat_share_fabric, "agent_spawns_native_subagents", return_value=False),
            patch.object(chat_share_fabric, "member_scope_of", return_value=("", "")),
            patch.object(chat_share_fabric, "record_refused", refused),
        ):
            return await chat_share.resolve_chat_share(
                _Provider(key),
                work_dir="/w",
                agent="kirocrew-worker",
                sandbox_mode="auto",
                extra_env={},
                mcp_gateway_overlay=None,
                mcp_gateway_socket=None,
                configured_model="",
                launch_agent="",
                remote_workspace=False,
            )

    return asyncio.run(scenario())


@pytest.mark.parametrize("key", _POOLED_KEYS)
def test_a_workspace_bound_session_never_joins_a_shared_engine(bound, key):
    refused, engine_read = MagicMock(), MagicMock(return_value=True)
    assert _resolve(key, refused, engine_read) is not None, "unbound, the start is placed"
    refused.assert_not_called()

    bound(key)
    engine_read.reset_mock()
    assert _resolve(key, refused, engine_read) is None, "bound, it spawns its own process"
    refused.assert_called_once_with("session_workspace", backend=ACP_BACKEND_KAS)
    # Refused by the pass that reads nothing: no engine probe for a start that never shares.
    engine_read.assert_not_called()


def test_a_desktop_agent_chat_keeps_an_engine_of_its_own(monkeypatch):
    """Its KAS process keeps the desktop tools loaded for every session on it."""
    from kiro_crew.computer_use.desktop_agent import identity

    desktop, plain = "dashboard:chat-1-1790000000", "dashboard:chat-2-1790000000"
    monkeypatch.setattr(identity, "is_desktop_chat_key", lambda key: key == desktop)
    refused, engine_read = MagicMock(), MagicMock(return_value=True)
    assert _resolve(plain, refused, engine_read) is not None
    refused.assert_not_called()
    engine_read.reset_mock()
    assert _resolve(desktop, refused, engine_read) is None
    refused.assert_called_once_with("desktop_agent_chat", backend=ACP_BACKEND_KAS)
    engine_read.assert_not_called()

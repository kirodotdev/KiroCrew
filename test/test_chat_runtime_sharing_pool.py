"""Every caller of the gateway shares one pool of agent processes.

The owner, every teammate Shared Crew admits, an app's agent turn, a cron run, a
workflow step, a system caller and an unknown caller all take the one pool principal,
with Shared Crew on or off, so a teammate's chats share engines the way one person's
chats do. A config that still stores ``agent.chat_runtime_sharing_isolate_people``
loads without an error and keeps the key on save as an unknown key, as main does.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider

from kiro_crew.acp import chat_runtime_sharing_fabric as sharing_fabric
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.config import loader as L
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.providers import chat_share, chat_share_fabric
from kiro_crew.shared_crew import preview

#: The head's sharing rules are the runtime fabric's; main's preview answer is
#: pinned by main's own copy of these tests (Guard 3).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: The key an operator may still have stored; nothing reads it.
_REMOVED = "chat_runtime_sharing_isolate_people"

#: One session key per kind of caller: the owner's and a teammate's chats, a conductor's
#: worker, a cron run, an app's agent turn, consolidation, and workflow steps.
_KEYS = [
    "dashboard:chat-1-1790000000",
    "dashboard:chat-2-1790000001",
    "dashboard:chat-3-1790000000",
    "cron:job1",
    "meetings-meetings-note-taker-rf-m1",
    "_consolidate",
    "memory-consolidation:member-rfbot-1:0a1b2c",
    "wf-pool:wf_000002:3",
    "wf:wf_000002:7",
    "wf-unpooled:wf_000002:0",
]


@pytest.fixture(params=[False, True], ids=["one-user", "shared-crew"])
def shared_crew(request, monkeypatch):
    """The Shared Crew release gate, off and on: the pool is the same either way."""
    monkeypatch.delenv(preview.PREVIEW_ENV, raising=False)
    monkeypatch.setattr(preview, "_boot_stored", False)
    if request.param:
        monkeypatch.setenv(preview.PREVIEW_ENV, "1")
    assert preview.preview_enabled() is request.param
    return request.param


def _reason(session_key: str) -> str:
    return sharing_fabric.chat_sharing_ineligible_reason(
        session_key=session_key,
        memory_mode="persistent",
        sharing_enabled=True,
        backend=ACP_BACKEND_KAS,
        member_context=None,
        remote_workspace=False,
        kas_engine_ready=True,
        member_scope_known=True,
        harness_enabled=True,
    )


def test_every_caller_takes_the_one_pool(shared_crew):
    assert {sharing_fabric.share_principal_of(k) for k in _KEYS} == {sharing_fabric.POOL_PRINCIPAL}


def test_no_key_has_no_pool():
    assert sharing_fabric.share_principal_of("") == ""


@pytest.mark.parametrize("session_key", _KEYS)
def test_every_caller_s_origin_shares(shared_crew, session_key):
    assert _reason(session_key) == ""


def test_a_sub_agent_is_never_placed_here(shared_crew):
    """A sub-agent rides its parent's process (session sharing), never this pool."""
    assert _reason("subagent:chat-1-1790000000:abc") == "origin_not_dashboard"


def test_on_kas_the_pool_is_the_whole_trust_scope():
    assert sharing_fabric.trust_scope_for(
        ACP_BACKEND_KAS, sharing_fabric.POOL_PRINCIPAL, ("m", "s")
    ) == (sharing_fabric.POOL_PRINCIPAL, "", "")


class _KeyedProvider(_PlacementProvider):
    def __init__(self, key: str, app: str = "") -> None:
        super().__init__(backend=ACP_BACKEND_KAS)
        self._key = key
        self.owning_app = app

    def _owning_session_key(self) -> str:
        return self._key


def _resolve(provider):
    sharing_cfg = SimpleNamespace(
        dashboard=SimpleNamespace(feature_previews={}),
        agent=SimpleNamespace(chat_runtime_sharing_max_sessions=64),
    )

    async def scenario():
        with (
            patch("kiro_crew.config.live.snapshot", return_value=sharing_cfg),
            patch.object(chat_share, "kas_chat_sharing_ready", return_value=True),
            patch.object(chat_share, "agent_spawns_native_subagents", return_value=False),
            patch.object(chat_share, "member_scope_of", return_value=("", "")),
        ):
            return await chat_share_fabric.resolve_chat_share(
                provider,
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


def test_the_placement_gives_two_people_s_chats_and_an_app_turn_one_key(shared_crew):
    """Nothing a person or an app is enters the key: their starts join one process."""
    owner = _resolve(_KeyedProvider("dashboard:chat-1-1790000000"))
    teammate = _resolve(_KeyedProvider("dashboard:chat-2-1790000001"))
    app = _resolve(_KeyedProvider("meetings-abc", "meetings"))
    assert owner is not None and teammate is not None and app is not None
    assert owner.key.trust_scope == (sharing_fabric.POOL_PRINCIPAL, "", "")
    assert owner.key == teammate.key == app.key


@pytest.fixture
def home(tmp_path, monkeypatch):
    cfgp = tmp_path / "config.json"
    monkeypatch.setattr(L, "config_path", lambda: cfgp)
    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(L, "config_local_path", lambda: tmp_path / "config.local.json")
    return tmp_path


@pytest.mark.parametrize("fabric", ["1", "0"], ids=["on", "off"])
@pytest.mark.parametrize("stored", [True, False])
def test_a_stored_isolate_people_key_loads_and_is_kept_as_an_unknown_key(
    home, monkeypatch, fabric, stored
):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    (home / "config.json").write_text(
        json.dumps({"agent": {_REMOVED: stored, "chat_runtime_sharing_max_sessions": 8}}),
        encoding="utf-8",
    )
    cfg = KiroCrewConfig.load()
    assert not hasattr(cfg.agent, _REMOVED)
    assert cfg.agent.chat_runtime_sharing_max_sessions == 8
    assert cfg.to_dict()["agent"][_REMOVED] is stored
    cfg.save()
    assert json.loads((home / "config.json").read_text())["agent"][_REMOVED] is stored


def test_the_settings_schema_serves_no_isolate_people_field():
    from kiro_crew.config.schema import SCHEMA_REGISTRY

    assert f"agent.{_REMOVED}" not in {entry.path for entry in SCHEMA_REGISTRY}

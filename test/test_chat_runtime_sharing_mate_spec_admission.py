"""Chat runtime sharing: a Bot's sessions on a non-KAS harness find their own spec.

The Bot conductor (``kirocrew-mate-conductor``) and worker (``kirocrew-mate-worker``)
specs are generated into the crewmate folder only (``paths.mate_agents_dir``), and
every by-name reader of a spec finds them there (``paths.spec_dir_for``). The
native-subagent admission (``agent_spawns_native_subagents``) read that folder on
KAS only; on claude, codex, goose and deepseek it looked in the work directory's
agents and the user's agents, found nothing, failed closed, and refused every Bot
session with ``native_subagents`` though the conductor spec excludes the sub-agent
tools. Each such session then founded its own process.

Counted: the answer per spec and the refusals ``resolve_chat_share`` records.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider

from kiro_crew.acp import chat_runtime_sharing as sharing
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
)
from kiro_crew.providers import chat_share, chat_share_fabric
from kiro_crew.providers.chat_share_fabric import resolve_chat_share

#: Chat sharing follows the runtime fabric on this branch (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_NON_KAS = (ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_GOOSE, ACP_BACKEND_DEEPSEEK)
_CONDUCTOR = "kirocrew-mate-conductor"
_WORKER = "kirocrew-mate-worker"
_NO_SUBAGENTS = {"tools": ["fs_read", "execute_bash", "@kirocrew-core"]}
_GRANTS_SUBAGENTS = {"tools": ["fs_read", "subagent"]}


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """A crewmate folder, a user agents folder and a work dir, all under tmp_path."""
    from kiro_crew.config import paths

    mates, user, work = tmp_path / "mates", tmp_path / "user", tmp_path / "work"
    for d in (mates, user, work / ".kiro" / "agents"):
        d.mkdir(parents=True)
    monkeypatch.setattr(paths, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr("kiro_crew.agent.kiro_agents_dir_path", lambda: user)
    return mates, user, work


def _write(folder, name: str, spec: dict) -> None:
    (folder / f"{name}.json").write_text(json.dumps({"name": name, **spec}), encoding="utf-8")


@pytest.mark.parametrize("backend", _NON_KAS)
@pytest.mark.parametrize("agent", [_CONDUCTOR, _WORKER])
def test_a_bot_spec_that_grants_no_subagents_is_admitted(folders, backend, agent):
    mates, _user, work = folders
    _write(mates, agent, _NO_SUBAGENTS)
    assert sharing.agent_spawns_native_subagents(work, agent, backend) is False


@pytest.mark.parametrize("backend", _NON_KAS)
@pytest.mark.parametrize("agent", [_CONDUCTOR, _WORKER])
def test_a_bot_spec_that_grants_subagents_is_still_refused(folders, backend, agent):
    mates, _user, work = folders
    _write(mates, agent, _GRANTS_SUBAGENTS)
    assert sharing.agent_spawns_native_subagents(work, agent, backend) is True


@pytest.mark.parametrize("backend", _NON_KAS)
def test_a_bot_spec_absent_from_the_crewmate_folder_still_fails_closed(folders, backend):
    _mates, user, work = folders
    # A copy in the user folder is not what a spawn of a Bot agent loads.
    _write(user, _WORKER, _NO_SUBAGENTS)
    assert sharing.agent_spawns_native_subagents(work, _WORKER, backend) is True


@pytest.mark.parametrize("backend", _NON_KAS)
def test_an_unreadable_bot_spec_still_fails_closed(folders, backend):
    mates, _user, work = folders
    (mates / f"{_WORKER}.json").write_text('{"name": "kirocrew-mate-worker", "tools": [', "utf-8")
    assert sharing.agent_spawns_native_subagents(work, _WORKER, backend) is True


@pytest.mark.parametrize("backend", _NON_KAS)
def test_a_user_level_agent_is_read_from_the_user_folder_as_before(folders, backend):
    mates, user, work = folders
    _write(user, "my-agent", _NO_SUBAGENTS)
    _write(mates, "my-agent", _GRANTS_SUBAGENTS)
    assert sharing.agent_spawns_native_subagents(work, "my-agent", backend) is False
    _write(user, "my-agent", _GRANTS_SUBAGENTS)
    assert sharing.agent_spawns_native_subagents(work, "my-agent", backend) is True


@pytest.mark.parametrize("backend", _NON_KAS)
def test_the_project_scope_still_comes_first(folders, backend):
    mates, _user, work = folders
    _write(mates, _WORKER, _NO_SUBAGENTS)
    _write(work / ".kiro" / "agents", _WORKER, _GRANTS_SUBAGENTS)
    assert sharing.agent_spawns_native_subagents(work, _WORKER, backend) is True


@pytest.mark.parametrize("backend", _NON_KAS)
def test_an_unregistered_name_still_fails_closed(folders, backend):
    _mates, _user, work = folders
    assert sharing.agent_spawns_native_subagents(work, "../not a name", backend) is True


# -- through resolve_chat_share: one claude Bot tree ------------------------------

_BOT = ("bot-a", "store-a")


class _BotProvider(_PlacementProvider):
    def __init__(self, key: str) -> None:
        super().__init__(backend=ACP_BACKEND_CLAUDE)
        self._key = key
        self.member_context = True

    def _owning_session_key(self) -> str:
        return self._key


def _cfg():
    return SimpleNamespace(
        dashboard=SimpleNamespace(feature_previews={"chat_runtime_sharing": True}),
        agent=SimpleNamespace(
            chat_runtime_sharing_max_sessions=10,
            chat_runtime_sharing_harnesses={ACP_BACKEND_CLAUDE: True},
        ),
    )


def _resolve_tree(work, workers: int) -> tuple[list[object], list[str]]:
    """Resolve the Bot's chat and *workers* worker sessions; the placements and refusals."""
    root = "dashboard:chat-1-1790000000"
    sessions = [(root, _CONDUCTOR)] + [
        (f"dashboard:chat-{n + 2}-1790000000", _WORKER) for n in range(workers)
    ]
    refused: list[str] = []

    async def scenario():
        sharing.set_share_tree_placement_reader(lambda key: (root, True))
        try:
            with (
                patch("kiro_crew.config.live.snapshot", return_value=_cfg()),
                patch.object(chat_share_fabric, "member_scope_of", return_value=_BOT),
                patch.object(chat_share_fabric, "_seeds_auto_permission_mode", return_value=False),
                patch.object(chat_share_fabric, "_self_signed_era", return_value="claude:test"),
                patch.object(
                    chat_share,
                    "record_refused",
                    side_effect=lambda reason, backend=None: refused.append(reason),
                ),
            ):
                return [
                    await resolve_chat_share(
                        _BotProvider(key),
                        work_dir=work,
                        agent=agent,
                        sandbox_mode="auto",
                        extra_env={},
                        mcp_gateway_overlay=None,
                        mcp_gateway_socket=None,
                        configured_model="",
                        launch_agent="",
                        remote_workspace=False,
                    )
                    for key, agent in sessions
                ]
        finally:
            sharing.set_share_tree_placement_reader(None)

    return asyncio.run(scenario()), refused


@pytest.mark.parametrize("workers", [1, 5, 9])
def test_a_claude_bot_tree_is_not_refused_for_native_subagents(folders, workers):
    mates, _user, work = folders
    _write(mates, _CONDUCTOR, _NO_SUBAGENTS)
    _write(mates, _WORKER, _NO_SUBAGENTS)
    placements, refused = _resolve_tree(work, workers)
    assert refused.count("native_subagents") == 0, (
        f"{refused.count('native_subagents')} native_subagents refusals for a Bot "
        f"with {workers} workers whose specs grant no subagents"
    )
    assert len(placements) == workers + 1
    assert all(p is not None for p in placements)
    assert len({p.key for p in placements}) == 1

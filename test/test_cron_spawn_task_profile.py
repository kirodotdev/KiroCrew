"""A cron turn's own task profile decides whether it may spawn.

A cron turn's tool gate judges every call under the job's agent, so a profile
bound to that name (``{"type": "task", "id": "<agent>"}``) decides what the turn
may do. A ``spawn_run`` from the turn reaches the spawn gate with only the
turn's ``cron:`` key. The gate reads the agent the running turn noted
(``cron_turn_agents``) and judges the spawn by the same profile. With no turn
running it reads the ``cron`` surface profile, whatever the job's agent.
"""

from __future__ import annotations

import json
from contextlib import AbstractContextManager
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install
from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions

from kiro_crew.platform import governance_profiles as gp
from kiro_crew.slack import gateway as gw
from kiro_crew.subagent import SubagentManager, _spawning_agents, _vet_spawn_governance

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

_CRON_KEY = "cron:job1"


def _profile(name: str, bind_type: str, bind_id: str, capabilities: dict) -> None:
    assert gp._PROFILES_DIR is not None
    (gp._PROFILES_DIR / f"{name}.json").write_text(
        json.dumps(
            {
                "name": name,
                "bind": {"type": bind_type, "id": bind_id},
                "capabilities": capabilities,
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()


def _notes() -> ModuleType:
    # Imported per call and failed by assertion when absent, so prove.py's reverted
    # tree fails each test that reads a note instead of erroring at collection.
    try:
        from kiro_crew import cron_turn_agents
    except ImportError:
        pytest.fail("kiro_crew.cron_turn_agents is missing")
    return cron_turn_agents


def _turn(agent: object, key: object = _CRON_KEY) -> AbstractContextManager[None]:
    return _notes().cron_turn_agent(key, agent)


def _running(key: str = _CRON_KEY) -> str:
    return _notes().running_cron_agent(key)


def _cron_surface(enabled: bool) -> None:
    _profile("cron", "surface", "cron", {"spawn": {"enabled": enabled}})


def _task(agent: str, spawn: dict) -> None:
    _profile(f"task-{agent}", "task", agent, {"spawn": spawn})


def _vet(target: str = "helper") -> str | None:
    """The spawn gate's verdict for a spawn from the cron key, as admission asks it."""
    verdict = None
    for parent_agent in _spawning_agents((), _CRON_KEY) or ("",):
        verdict = _vet_spawn_governance(
            _CRON_KEY, target, **({"parent_agent": parent_agent} if parent_agent else {})
        )
        if verdict:
            break
    return verdict


async def _spawn_error() -> str:
    manager = SubagentManager(sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder_auto_spawn())
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = manager.spawn("child work", parent_session_key=_CRON_KEY)
        assert info is not None
        task = manager._tasks.get(info.id)
        if task is not None:
            await task
    return info.error


class TestTheNote:
    def test_a_running_cron_turn_names_its_agent_to_the_spawn_gate(self):
        with _turn("daily-job"):
            assert _spawning_agents((), _CRON_KEY) == ("daily-job",)

    def test_a_cron_key_with_no_running_turn_names_no_agent(self):
        assert _spawning_agents((), _CRON_KEY) == ()

    def test_the_note_ends_with_its_turn(self):
        """A later turn on the key, such as a person's on the job's tab, is not judged by it."""
        with _turn("daily-job"):
            pass
        assert _running() == ""
        assert _spawning_agents((), _CRON_KEY) == ()

    def test_the_note_ends_when_its_turn_raises(self):
        with pytest.raises(RuntimeError), _turn("daily-job"):
            raise RuntimeError("stream failed")
        assert _running() == ""

    def test_an_ending_turn_leaves_a_later_turns_note(self):
        first = _turn("daily-job")
        first.__enter__()
        with _turn("weekly-job"):
            first.__exit__(None, None, None)
            assert _running() == "weekly-job"
        assert _running() == ""

    @pytest.mark.parametrize("agent", ["", "  ", None])
    def test_a_turn_with_no_agent_notes_nothing(self, agent):
        with _turn(agent):
            assert _running() == ""

    @pytest.mark.parametrize("key", ["dashboard:tab1", "subagent:run1", "", None])
    def test_only_a_cron_key_is_noted(self, key):
        with _turn("daily-job", key):
            assert _running(key or "") == ""

    def test_a_sub_agent_parent_is_not_read_from_the_note(self):
        with _turn("daily-job"):
            assert _spawning_agents((), "subagent:run1") == ()


class TestTheGateReadsTheCronTurnsTaskProfile:
    def test_an_allowing_task_profile_permits_the_spawn(self):
        _install(None)
        _cron_surface(False)
        _task("daily-job", {"enabled": True})
        with _turn("daily-job"):
            assert _vet() is None

    def test_a_denying_task_profile_refuses_the_spawn(self):
        _install(None)
        _cron_surface(True)
        _task("daily-job", {"enabled": False})
        with _turn("daily-job"):
            assert _vet() is not None

    def test_the_task_profiles_agents_scope_is_applied(self):
        _install(None)
        _cron_surface(False)
        _task(
            "daily-job",
            {"enabled": True, "scopes": {"agents": {"mode": "allow", "allow": ["helper"]}}},
        )
        with _turn("daily-job"):
            assert _vet("helper") is None
            assert _vet("deployer") is not None

    def test_a_task_profile_that_leaves_spawn_unset_admits_it_as_its_other_calls(self):
        """The task profile stands in for the ``cron`` surface one for the whole turn,
        so a spawn it does not govern is judged as the turn's other ungoverned calls
        are: only the policy ceiling binds."""
        _install(None)
        _cron_surface(False)
        _profile("task-daily-job", "task", "daily-job", {"messaging": {"enabled": True}})
        with _turn("daily-job"):
            assert _vet() is None

    @pytest.mark.parametrize("surface_allows", [True, False])
    def test_with_no_running_turn_the_cron_surface_decides(self, surface_allows):
        _install(None)
        _cron_surface(surface_allows)
        _task("daily-job", {"enabled": not surface_allows})
        with _turn("daily-job"):
            pass
        assert (_vet() is None) is surface_allows

    @pytest.mark.parametrize("surface_allows", [True, False])
    def test_an_agent_with_no_task_profile_is_judged_by_the_surface(self, surface_allows):
        _install(None)
        _cron_surface(surface_allows)
        with _turn("unprofiled"):
            assert (_vet() is None) is surface_allows

    def test_the_policy_ceiling_still_binds_an_allowing_task_profile(self):
        _install(
            {
                "version": 1,
                "boot": {"fail_closed": True},
                "capabilities": {"spawn": {"enabled": False}},
            }
        )
        _task("daily-job", {"enabled": True})
        with _turn("daily-job"):
            assert _vet() is not None


class TestASpawnFromACronTurnIsAdmittedOnItsAgent:
    @pytest.mark.asyncio
    async def test_an_allowing_task_profile_admits_it(self):
        _install(None)
        _cron_surface(False)
        _task("daily-job", {"enabled": True})
        with _turn("daily-job"):
            assert await _spawn_error() == ""

    @pytest.mark.asyncio
    async def test_a_denying_task_profile_refuses_it(self):
        _install(None)
        _cron_surface(True)
        _task("daily-job", {"enabled": False})
        with _turn("daily-job"):
            assert "refused by governance" in await _spawn_error()

    @pytest.mark.asyncio
    async def test_with_no_running_turn_the_cron_surface_still_refuses_it(self):
        _install(None)
        _cron_surface(False)
        _task("daily-job", {"enabled": True})
        assert "refused by governance" in await _spawn_error()


class TestTheCronTurnNotesTheAgentItsGateJudges:
    @pytest.mark.asyncio
    async def test_the_turn_notes_its_gate_agent_while_it_streams(self):
        seen: list[str] = []

        async def _stream(*_args, **_kwargs):
            seen.append(_running())
            return "done"

        with patch.object(gw, "stream_and_collect", AsyncMock(side_effect=_stream)):
            text, _ = await gw._cron_stream_with_posttoken_resume(
                MagicMock(),
                "run",
                job_name="daily",
                directive_refusals=[],
                session_key=_CRON_KEY,
                agent="daily-job",
            )
        assert text == "done"
        assert seen == ["daily-job"]
        assert _running() == ""

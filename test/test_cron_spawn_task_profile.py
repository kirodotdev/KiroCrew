"""A cron turn's own task profile decides whether it may spawn (#46743).

A cron turn's tool gate judges every call under the job's agent, so a profile
bound to that name (``{"type": "task", "id": "<agent>"}``) decides what the turn
may do. A ``spawn_run`` from the turn reaches the spawn gate with only the
turn's ``cron:`` key. The gate reads the agent that turn noted
(``cron_turn_agents``) and judges the spawn by the same profile. Without the
note it reads the ``cron`` surface profile, whatever the job's agent.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install
from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions

from kiro_crew.platform import governance_profiles as gp
from kiro_crew.slack import gateway as gw
from kiro_crew.subagent import SubagentManager, _spawning_agents, _vet_spawn_governance

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

_CRON_KEY = "cron:job46743"


def _profile(name: str, bind_type: str, bind_id: str, spawn: dict) -> None:
    assert gp._PROFILES_DIR is not None
    (gp._PROFILES_DIR / f"{name}.json").write_text(
        json.dumps(
            {
                "name": name,
                "bind": {"type": bind_type, "id": bind_id},
                "capabilities": {"spawn": spawn},
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()


def note_cron_turn_agent(session_key: object, agent: object) -> None:
    # Imported per call, so a tree without the module fails each test, not collection.
    from kiro_crew.cron_turn_agents import note_cron_turn_agent as note

    note(session_key, agent)


def cron_turn_agent(session_key: str) -> str:
    from kiro_crew.cron_turn_agents import cron_turn_agent as read

    return read(session_key)


def _cron_surface(enabled: bool) -> None:
    _profile("cron", "surface", "cron", {"enabled": enabled})


def _task(agent: str, spawn: dict) -> None:
    _profile(f"task-{agent}", "task", agent, spawn)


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
    def test_a_cron_turn_names_its_agent_to_the_spawn_gate(self):
        note_cron_turn_agent(_CRON_KEY, "daily-job")
        assert _spawning_agents((), _CRON_KEY) == ("daily-job",)

    def test_a_cron_key_never_noted_names_no_agent(self):
        assert _spawning_agents((), _CRON_KEY) == ()

    def test_a_turn_with_no_agent_takes_the_earlier_note_out(self):
        note_cron_turn_agent(_CRON_KEY, "daily-job")
        note_cron_turn_agent(_CRON_KEY, "")
        assert cron_turn_agent(_CRON_KEY) == ""

    def test_a_later_turn_replaces_the_earlier_note(self):
        note_cron_turn_agent(_CRON_KEY, "daily-job")
        note_cron_turn_agent(_CRON_KEY, "weekly-job")
        assert cron_turn_agent(_CRON_KEY) == "weekly-job"

    @pytest.mark.parametrize("key", ["dashboard:tab1", "subagent:run1", "", None])
    def test_only_a_cron_key_is_noted(self, key):
        note_cron_turn_agent(key, "daily-job")
        assert cron_turn_agent(key or "") == ""

    def test_stateless_fires_keep_only_the_newest_notes(self, monkeypatch):
        """A stateless job's new key per fire cannot grow the table without end."""
        from kiro_crew import cron_turn_agents

        monkeypatch.setattr(cron_turn_agents, "MAX_NOTES", 3)
        for fire in range(5):
            note_cron_turn_agent(f"cron:job46743:{fire}", "daily-job")
        assert list(cron_turn_agents._AGENTS) == [f"cron:job46743:{n}" for n in (2, 3, 4)]
        assert cron_turn_agent("cron:job46743:0") == ""

    def test_a_noted_again_key_is_kept_over_older_ones(self, monkeypatch):
        from kiro_crew import cron_turn_agents

        monkeypatch.setattr(cron_turn_agents, "MAX_NOTES", 2)
        note_cron_turn_agent("cron:a", "daily-job")
        note_cron_turn_agent("cron:b", "daily-job")
        note_cron_turn_agent("cron:a", "daily-job")
        note_cron_turn_agent("cron:c", "daily-job")
        assert cron_turn_agent("cron:a") == "daily-job"
        assert cron_turn_agent("cron:b") == ""

    def test_a_sub_agent_parent_is_not_read_from_the_note(self):
        note_cron_turn_agent(_CRON_KEY, "daily-job")
        assert _spawning_agents((), "subagent:run1") == ()


class TestTheGateReadsTheCronTurnsTaskProfile:
    def test_an_allowing_task_profile_permits_the_spawn(self):
        _install(None)
        _cron_surface(False)
        _task("daily-job", {"enabled": True})
        note_cron_turn_agent(_CRON_KEY, "daily-job")
        assert _vet() is None

    def test_a_denying_task_profile_refuses_the_spawn(self):
        _install(None)
        _cron_surface(True)
        _task("daily-job", {"enabled": False})
        note_cron_turn_agent(_CRON_KEY, "daily-job")
        assert _vet() is not None

    def test_the_task_profiles_agents_scope_is_applied(self):
        _install(None)
        _cron_surface(False)
        _task(
            "daily-job",
            {"enabled": True, "scopes": {"agents": {"mode": "allow", "allow": ["helper"]}}},
        )
        note_cron_turn_agent(_CRON_KEY, "daily-job")
        assert _vet("helper") is None
        assert _vet("deployer") is not None

    @pytest.mark.parametrize("surface_allows", [True, False])
    def test_with_no_note_the_cron_surface_decides(self, surface_allows):
        _install(None)
        _cron_surface(surface_allows)
        _task("daily-job", {"enabled": not surface_allows})
        assert (_vet() is None) is surface_allows

    @pytest.mark.parametrize("surface_allows", [True, False])
    def test_an_agent_with_no_task_profile_is_judged_by_the_surface(self, surface_allows):
        _install(None)
        _cron_surface(surface_allows)
        note_cron_turn_agent(_CRON_KEY, "unprofiled")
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
        note_cron_turn_agent(_CRON_KEY, "daily-job")
        assert _vet() is not None


class TestASpawnFromACronTurnIsAdmittedOnItsAgent:
    @pytest.mark.asyncio
    async def test_an_allowing_task_profile_admits_it(self):
        _install(None)
        _cron_surface(False)
        _task("daily-job", {"enabled": True})
        note_cron_turn_agent(_CRON_KEY, "daily-job")
        assert await _spawn_error() == ""

    @pytest.mark.asyncio
    async def test_a_denying_task_profile_refuses_it(self):
        _install(None)
        _cron_surface(True)
        _task("daily-job", {"enabled": False})
        note_cron_turn_agent(_CRON_KEY, "daily-job")
        assert "refused by governance" in await _spawn_error()

    @pytest.mark.asyncio
    async def test_with_no_note_the_cron_surface_still_refuses_it(self):
        _install(None)
        _cron_surface(False)
        _task("daily-job", {"enabled": True})
        assert "refused by governance" in await _spawn_error()


class TestTheCronTurnNotesTheAgentItsGateJudges:
    @pytest.mark.asyncio
    async def test_the_turn_notes_its_session_key_and_gate_agent(self):
        seen: list[str] = []

        async def _stream(*_args, **_kwargs):
            seen.append(cron_turn_agent(_CRON_KEY))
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

"""``session_create`` places the child where its creator runs.

A worker that a chat on a session environment dispatches (a conductor-mode chat's
workers, a conductor's items) must run in that environment, as a ``spawn_run``
subagent does. Left unbound it started on the gateway machine, with the
gateway's files and shell.

Invariants:

* a remote creator's child runs on its creator's profile in a workspace of its
  own (it is its own owner), so closing the creator never archives it;
* a local creator's child stays local and writes no choice row;
* a choice that cannot be recorded refuses the create (``environment_unavailable``)
  and retracts the child, which is never armed: it would have run locally;
* a remote creator's child on a harness other than KAS is refused at create
  (``environment_needs_kas``), not left to fail at its first start;
* a dry run refuses what the bind would refuse, so a preview never passes a
  create the real call refuses.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from eager_spawn_helpers import (  # noqa: F401 -- autouse fixtures register by import
    _cfg,
    _isolate_armed_registry,
    _pin_prewarm_allowance,
    _prime,
)
from session_control_helpers import (  # noqa: F401 -- autouse fixtures register by import
    _agent_resolves,
    _busy,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew.coder import retention, session_launch
from kiro_crew.coder.client import CoderWorkspace
from kiro_crew.coder.session_launch import SessionEnvironmentChoices
from kiro_crew.config import paths
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.session_control_parts import session_create_environment as sc_env
from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock
from kiro_crew.session_environment import DEVELOPER_FLAG
from kiro_crew.testing.wait import finished


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv(DEVELOPER_FLAG, "1")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(paths, "data_home", lambda: home)
    state = _make_state(tmp_path)
    # No session runs for the newborn until its first turn (the mock answers truthy).
    state.sessions.has_session = MagicMock(return_value=False)
    caller = _slot(state, "chat-1")
    _agent_resolves(monkeypatch, caller.workspace)
    arms: list = []
    monkeypatch.setattr(
        chat_runner, "schedule_eager_spawn", lambda st, slot, **kw: arms.append(slot)
    )
    choices = SessionEnvironmentChoices(home / "coder" / "session-choices.json")
    return state, caller, choices, arms


def _create(state, caller):
    return asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))


def test_a_remote_creators_child_runs_in_its_environment(world):
    state, caller, choices, arms = world
    parent = effective_session_key(caller)
    choices.set(parent, "dev")

    created = _create(state, caller)

    child = state.get_slot(created["target"])
    child_key = effective_session_key(child)
    assert choices.resolve(child_key) == ("dev", child_key)
    assert choices.resolve_choice(child_key)[2] == "coder"
    assert arms == [child]


def test_a_grandchild_lands_on_the_roots_profile_in_its_own_workspace(world):
    state, caller, choices, _arms = world
    root = effective_session_key(caller)
    choices.set(root, "dev")
    child = state.get_slot(_create(state, caller)["target"])
    # Depth 2: the child (a worker that conducts) creates its own worker.
    grandchild = state.get_slot(_create(state, child)["target"])

    child_key, grandchild_key = effective_session_key(child), effective_session_key(grandchild)
    assert choices.resolve(child_key) == ("dev", child_key)
    assert choices.resolve(grandchild_key) == ("dev", grandchild_key)


def test_a_local_creators_child_stays_local_and_writes_nothing(world):
    state, caller, choices, arms = world

    created = _create(state, caller)

    child = state.get_slot(created["target"])
    assert choices.resolve(effective_session_key(child)) is None
    assert not choices.path.exists()
    assert arms == [child]


def test_the_flag_off_writes_nothing_even_for_a_bound_creator(world, monkeypatch):
    state, caller, choices, _arms = world
    choices.set(effective_session_key(caller), "dev")
    before = choices.path.read_text()
    monkeypatch.delenv(DEVELOPER_FLAG)

    _create(state, caller)

    assert choices.path.read_text() == before


def test_an_unreadable_choice_refuses_and_retracts_the_child(world):
    state, caller, choices, arms = world
    choices.set(effective_session_key(caller), "dev")
    slots_before = set(state._slots)
    choices.path.write_text(json.dumps({"version": 99}))

    with pytest.raises(sc.SessionControlError) as refused:
        _create(state, caller)

    assert refused.value.code == "environment_unavailable"
    assert refused.value.status == 503
    assert set(state._slots) == slots_before
    assert arms == []


def _on_backend(monkeypatch, backend: str) -> None:
    """New children start on *backend* (the configured default harness)."""
    real = KiroCrewConfig.load

    def load(*args, **kwargs):
        cfg = real(*args, **kwargs)
        cfg.agent.acp_backend = backend
        return cfg

    monkeypatch.setattr(KiroCrewConfig, "load", load)


def test_a_non_kas_child_of_a_remote_creator_is_refused_not_half_started(world, monkeypatch):
    state, caller, choices, arms = world
    choices.set(effective_session_key(caller), "dev")
    slots_before = set(state._slots)
    rows_before = choices.path.read_text()
    _on_backend(monkeypatch, "claude")

    with pytest.raises(sc.SessionControlError) as refused:
        _create(state, caller)

    assert refused.value.code == "environment_needs_kas"
    assert refused.value.status == 409
    assert "KAS" in str(refused.value)
    assert set(state._slots) == slots_before
    assert choices.path.read_text() == rows_before
    assert arms == []


def test_a_non_kas_child_of_a_local_creator_still_starts_here(world, monkeypatch):
    state, caller, choices, arms = world
    _on_backend(monkeypatch, "claude")

    child = state.get_slot(_create(state, caller)["target"])

    assert choices.resolve(effective_session_key(child)) is None
    assert arms == [child]


def test_a_dry_run_refuses_what_the_bind_would_refuse_and_writes_nothing(world, monkeypatch):
    state, caller, choices, arms = world
    choices.set(effective_session_key(caller), "dev")
    rows_before = choices.path.read_text()
    slots_before = set(state._slots)
    _on_backend(monkeypatch, "claude")

    with pytest.raises(sc.SessionControlError) as refused:
        asyncio.run(sc.create_session(state, caller_session_key=_key(caller), dry_run=True))

    assert refused.value.code == "environment_needs_kas"
    assert set(state._slots) == slots_before
    assert choices.path.read_text() == rows_before


def test_a_dry_run_of_a_kas_child_passes_and_writes_nothing(world):
    state, caller, choices, arms = world
    choices.set(effective_session_key(caller), "dev")
    rows_before = choices.path.read_text()

    preview = asyncio.run(sc.create_session(state, caller_session_key=_key(caller), dry_run=True))

    assert preview == {"dry_run": True}
    assert choices.path.read_text() == rows_before
    assert arms == []


def _birth_fails(state, monkeypatch, then=None):
    def fail(key, metadata):
        if then is not None:
            then()
        raise OSError("birth metadata could not be written")

    monkeypatch.setattr(state.conversation_log, "update_metadata", fail)


def test_a_retracted_child_leaves_no_environment_row(world, monkeypatch):
    state, caller, choices, arms = world
    parent = effective_session_key(caller)
    choices.set(parent, "dev")
    slots_before = set(state._slots)
    _birth_fails(state, monkeypatch)

    with pytest.raises(OSError, match="birth metadata"):
        _create(state, caller)

    assert set(state._slots) == slots_before
    assert set(json.loads(choices.path.read_text())["sessions"]) == {parent}
    assert arms == []


def test_a_row_that_cannot_be_dropped_does_not_mask_the_creates_error(world, monkeypatch):
    state, caller, choices, _arms = world
    choices.set(effective_session_key(caller), "dev")
    slots_before = set(state._slots)
    _birth_fails(state, monkeypatch, then=lambda: choices.path.write_text("{}"))

    with pytest.raises(OSError, match="birth metadata"):
        _create(state, caller)

    assert set(state._slots) == slots_before


def _gated_write(monkeypatch):
    """Hold the placement write until ``release`` is set; ``keys`` gets the child key.

    The write is a task of its own behind ``asyncio.shield``, as a worker thread is
    behind ``asyncio.to_thread``: cancelling its awaiter does not stop it.
    """
    real = sc_env._record_placement
    entered, release, keys = asyncio.Event(), asyncio.Event(), []

    async def gated(choices, child_key, profile, provider):
        keys.append(child_key)
        entered.set()

        async def write():
            await release.wait()
            await real(choices, child_key, profile, provider)

        await asyncio.shield(asyncio.ensure_future(write()))

    monkeypatch.setattr(sc_env, "_record_placement", gated)
    return entered, release, keys


def test_a_cancelled_bind_returns_only_after_its_write_lands(world, monkeypatch):
    """The retraction after a cancel must see the row, so the bind defers the cancel."""
    state, caller, choices, _arms = world
    choices.set(effective_session_key(caller), "dev")
    child = _slot(state, "chat-2")
    entered, release, _keys = _gated_write(monkeypatch)

    async def run() -> bool:
        bind = asyncio.ensure_future(sc_env.bind_child_environment(None, caller, child, "kas"))
        await finished(entered.wait(), "the bind reached its write")
        bind.cancel()
        await asyncio.sleep(0)  # flake-ok: one loop turn delivers the cancel
        returned_early = bind.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await finished(bind, "the cancelled bind")
        return returned_early

    assert asyncio.run(run()) is False
    assert choices.get(effective_session_key(child)) == "dev"


def test_a_first_turn_waits_for_the_bind_and_starts_in_the_environment(world, monkeypatch):
    """A turn's cold start registers under the session switch lock, which the bind
    holds through its write, so the turn reads the placement the bind records."""
    state, caller, choices, _arms = world
    choices.set(effective_session_key(caller), "dev")
    entered, release, keys = _gated_write(monkeypatch)
    seen: list = []

    async def first_turn(key: str) -> None:
        async with slot_switch_session_lock(key):
            seen.append(choices.get(key))

    async def run() -> None:
        create = asyncio.ensure_future(sc.create_session(state, caller_session_key=_key(caller)))
        await finished(entered.wait(), "the bind reached its write")
        turn = asyncio.ensure_future(first_turn(keys[0]))
        await asyncio.sleep(0)  # flake-ok: one loop turn lets the turn take a free lock
        release.set()
        await finished(create, "the create")
        await finished(turn, "the first turn")

    asyncio.run(run())

    assert seen == ["dev"]


def test_a_session_already_started_here_refuses_the_bind(world):
    state, caller, choices, _arms = world
    choices.set(effective_session_key(caller), "dev")
    child = _slot(state, "chat-2")
    state.sessions.has_session = MagicMock(return_value=True)

    with pytest.raises(sc.SessionControlError) as refused:
        asyncio.run(sc_env.bind_child_environment(state, caller, child, "kas"))

    assert (refused.value.code, refused.value.status) == ("environment_started_here", 409)
    assert choices.get(effective_session_key(child)) is None


def test_the_sel_records_where_the_child_was_placed(world, monkeypatch):
    state, caller, choices, _arms = world
    choices.set(effective_session_key(caller), "dev")
    audits: list[dict] = []
    monkeypatch.setattr(sc, "_audit", lambda **kw: audits.append(kw))

    child = state.get_slot(_create(state, caller)["target"])

    [record] = [a for a in audits if a["operation"] == "create_environment"]
    assert record["slot_key"] == child.key
    assert record["outcome"] == "allowed"
    assert record["detail"] == {"environment": "dev"}


def test_a_local_child_writes_no_placement_record(world, monkeypatch):
    state, caller, _choices, _arms = world
    audits: list[dict] = []
    monkeypatch.setattr(sc, "_audit", lambda **kw: audits.append(kw))

    _create(state, caller)

    assert not [a for a in audits if a["operation"] == "create_environment"]


class _FakeCoder:
    """The Coder calls a workspace start and an archive make; each workspace by name."""

    def __init__(self) -> None:
        self.workspaces: dict = {}

    async def current_user(self):
        return "devuser", "u-1"

    async def list_workspaces(self):
        return tuple(self.workspaces.values())

    async def get_workspace(self, name):
        return self.workspaces.get(name)

    async def create_workspace(self, *, name, template, preset, stop_after_minutes):
        ws = CoderWorkspace(f"uuid-{name}", name, "u-1", template, "running", "")
        self.workspaces[name] = ws
        return ws

    async def start_workspace(self, name):
        return self._status(name, "running")

    async def stop_workspace(self, name):
        return self._status(name, "stopped")

    def _status(self, name, status):
        ws = self.workspaces[name]
        self.workspaces[name] = CoderWorkspace(ws.uuid, ws.name, ws.owner, ws.template, status, "")
        return self.workspaces[name]


def test_closing_the_creator_leaves_an_open_childs_workspace_running(world, tmp_path):
    """The archive a closed creator schedules reaches only its own workspace."""
    state, caller, choices, _arms = world
    parent = effective_session_key(caller)
    choices.set(parent, "dev")
    child_key = effective_session_key(state.get_slot(_create(state, caller)["target"]))
    fake = _FakeCoder()
    profile = SimpleNamespace(id="dev", name="Dev", template="micro", workdir="/w")
    envs = session_launch.CoderSessionEnvironments(
        SimpleNamespace(coder_url="https://coder.example.test", profiles=[profile]),
        tmp_path / "coder-home",
        coder_bin="coder",
        client_factory=lambda b, u: fake,
    )

    async def run() -> None:
        # Each session's start prepares the workspace of the owner its row names.
        for key in (parent, child_key):
            _profile, owner = choices.resolve(key)
            await envs.prepare(owner, "dev")
        await retention.archive_session(envs, parent)

    asyncio.run(run())

    _profile, owner = choices.resolve(child_key)
    kept = envs.registry.get_by_session(owner)
    assert kept.deletion_due_at == ""
    assert fake.workspaces[kept.workspace_name].status == "running"
    archived = envs.registry.get_by_session(parent)
    assert archived.deletion_due_at != ""
    assert fake.workspaces[archived.workspace_name].status == "stopped"


@pytest.mark.parametrize("provider", sorted(sc_env.INHERITED_PROVIDERS))
def test_the_child_carries_its_creators_provider(world, provider):
    state, caller, choices, arms = world
    choices.set(effective_session_key(caller), "dev", provider)

    child_key = effective_session_key(state.get_slot(_create(state, caller)["target"]))

    assert choices.resolve_choice(child_key) == ("dev", child_key, provider)


@pytest.mark.parametrize(
    "provider", sorted(session_launch.CHOICE_PROVIDERS - sc_env.INHERITED_PROVIDERS)
)
@pytest.mark.parametrize("backend", ["kas", "claude"])
def test_a_creator_on_another_provider_leaves_the_child_here(world, monkeypatch, provider, backend):
    """A person's own connected computer (and any provider outside the three) is
    picked per chat, never by a dispatcher: the child runs here, as on main."""
    from kiro_crew.connected_computers import flag

    state, caller, choices, arms = world
    monkeypatch.setattr(flag, "preview_on", lambda cfg=None: True)
    parent = effective_session_key(caller)
    choices.set(parent, "dev", provider)
    _on_backend(monkeypatch, backend)

    child = state.get_slot(_create(state, caller)["target"])

    assert choices.resolve(effective_session_key(child)) is None
    assert set(json.loads(choices.path.read_text())["sessions"]) == {parent}
    assert arms == [child]


def test_a_write_that_fails_after_the_preflight_refuses_and_leaves_nothing(world, monkeypatch):
    state, caller, choices, arms = world
    parent = effective_session_key(caller)
    choices.set(parent, "dev")
    slots_before = set(state._slots)

    async def unwritable(choices, child_key, profile, provider):
        raise OSError("disk full")

    monkeypatch.setattr(sc_env, "_record_placement", unwritable)

    with pytest.raises(sc.SessionControlError) as refused:
        _create(state, caller)

    assert (refused.value.code, refused.value.status) == ("environment_unavailable", 503)
    assert set(state._slots) == slots_before
    assert set(json.loads(choices.path.read_text())["sessions"]) == {parent}
    assert arms == []


def test_a_local_shell_opened_before_the_bind_is_closed_once_it_lands(world, monkeypatch):
    """The child is readable before its placement lands, so a tab can open a local
    shell for it first: the bind closes that shell, and only that one."""
    from kiro_crew.dashboard.handlers import terminal

    state, caller, choices, _arms = world
    choices.set(effective_session_key(caller), "dev")
    killed: list[str] = []

    async def kill(sess):
        killed.append(sess.session_id)

    monkeypatch.setattr(terminal, "_kill_session", kill)

    def shell(sid, chat, remote=False):
        return SimpleNamespace(session_id=sid, chat_slot=chat, remote=remote, ws=None)

    real = sc_env._record_placement

    async def open_a_shell_then_write(choices_, child_key, profile, provider):
        child_slot = next(
            slot for slot in state._slots.values() if effective_session_key(slot) == child_key
        )
        state._terminal_sessions["early"] = shell("early", child_slot.key)
        await real(choices_, child_key, profile, provider)

    state._terminal_sessions = {
        "creator": shell("creator", caller.key),
        "remote": shell("remote", "anything", remote=True),
    }
    monkeypatch.setattr(sc_env, "_record_placement", open_a_shell_then_write)

    _create(state, caller)

    assert killed == ["early"]
    assert set(state._terminal_sessions) == {"creator", "remote"}

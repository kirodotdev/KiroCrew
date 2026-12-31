"""A default session environment for new dashboard chats."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from test_unused_start_is_not_resumed import _manager_with, _stored_sid

from kiro_crew import session_environment as se_runtime
from kiro_crew.config import session_environments as se
from kiro_crew.session import FirstTurnState


@pytest.fixture(autouse=True)
def _developer_flag_on(_floor_monkeypatch):
    # Session Environments are reachable only with the developer flag.
    _floor_monkeypatch.setenv("KIROCREW_DEV_MODE", "1")


CODER = {"id": "dev", "name": "Dev", "template": "t", "workdir": "/w"}
OTHER = {"id": "big", "name": "Big", "template": "t2", "workdir": "/w"}


def _section(**extra):
    return {"coder_url": "https://c.example.com", "profiles": [CODER], **extra}


def test_the_validator_checks_the_defaults_shape_not_which_profile_it_names():
    # Membership is judged at write time on the merged section (a save may omit
    # a provider list that holds the default): see the vm-providers tests.
    validated = se.validate_session_environments(_section(default_profile="dev"))
    assert validated["default_profile"] == "dev"
    ok = se.validate_session_environments(
        {**_section(default_profile="big"), "profiles": [CODER, OTHER]}
    )
    assert ok["default_profile"] == "big"
    # "" (and null) mean this machine.
    assert se.validate_session_environments(_section(default_profile=""))["default_profile"] == ""
    assert se.validate_session_environments(_section(default_profile=None))["default_profile"] == ""
    assert (
        se.validate_session_environments(_section(default_profile="gone"))["default_profile"]
        == "gone"
    )
    with pytest.raises(se.SessionEnvironmentsError, match="profile id or empty"):
        se.validate_session_environments(_section(default_profile="--flag"))
    # A hand edit that breaks it loads as this machine rather than failing.
    assert se.load_default_profile({"default_profile": 7}) == ""
    assert se.load_default_profile({}) == ""


SPRITE = {"id": "dev", "name": "Dev", "token_secret": "SPRITES_TOKEN", "workdir": ""}
BOXD = {"id": "dev", "name": "Dev", "snapshot": "", "vcpu": 0, "workdir": ""}


@pytest.mark.parametrize(
    "lists,default,loaded",
    [
        ({"profiles": [CODER]}, "dev", "dev"),
        # A Coder profile is saved even with no URL (the writer counts it too).
        ({"coder_url": "", "profiles": [CODER]}, "dev", "dev"),
        ({"profiles": [], "sprites_profiles": [SPRITE]}, "dev", "dev"),
        ({"profiles": [], "boxd_profiles": [BOXD]}, "dev", "dev"),
        # `kirocrew config set` removed the default's profile, or named an unknown id.
        ({"profiles": [], "sprites_profiles": []}, "dev", ""),
        ({"profiles": [CODER]}, "ghost", ""),
        # A hand-edited entry the loader drops is no profile either.
        ({"profiles": [], "sprites_profiles": [{"id": "dev", "name": "Dev"}]}, "dev", ""),
    ],
)
def test_a_default_loads_only_while_a_saved_profile_holds_it(lists, default, loaded):
    # New chats run on this machine when no profile has the id
    # (``apply_default_environment``), so the loaded config says that.
    assert se.load_default_profile({**_section(default_profile=default), **lists}) == loaded


def test_every_provider_list_has_a_validator_for_the_default_check():
    # Without one, loading any section that names a default would raise KeyError.
    assert set(se._LIST_VALIDATORS) == {key for key, _label in se.PROFILE_LISTS}


@pytest.mark.parametrize(
    "default,extra,loaded",
    [
        ("dev", {}, "dev"),
        # A removed Kiro Cloud profile, which no active list holds either.
        ("cloud", {"kiro_cloud_profiles": [{"id": "cloud", "name": "Cloud"}]}, ""),
    ],
    ids=["saved-profile", "retired-profile"],
)
def test_reading_the_default_adds_no_warning_of_its_own(caplog, default, extra, loaded):
    from kiro_crew.config.sections_session import SessionEnvironmentsConfig

    bad_sprite = [{"id": "dev", "name": "Dev"}]
    section = _section(default_profile=default, sprites_profiles=bad_sprite, **extra)
    with caplog.at_level("WARNING", logger="kiro_crew.config.loader"):
        assert SessionEnvironmentsConfig.from_raw(section).default_profile == loaded
    dropped = [
        r
        for r in caplog.records
        if r.name == "kiro_crew.config.loader" and "dropping that profile" in r.getMessage()
    ]
    assert len(dropped) == 1, [r.getMessage() for r in dropped]


def _slot(messages=0, key="chat-1"):
    return SimpleNamespace(total_messages=messages, messages=[], key=key)


@pytest.fixture
def env(tmp_path, monkeypatch):
    from kiro_crew.config import loader, paths
    from kiro_crew.dashboard.handlers import session_environments as handlers

    monkeypatch.setattr(paths, "data_home", lambda: tmp_path)
    state = {"default": "dev"}

    def load(cls):
        section = SimpleNamespace(
            coder_url="https://c.example.com",
            profiles=[SimpleNamespace(**CODER), SimpleNamespace(**OTHER)],
            default_profile=state["default"],
        )
        return SimpleNamespace(session_environments=section)

    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(load))
    monkeypatch.setattr(handlers, "effective_session_key", lambda slot: f"dashboard:{slot.key}")
    return handlers, state


def test_a_default_bind_retires_the_chats_local_shells(env, monkeypatch):
    """The chat is published before the default binds it, so another tab may have
    opened a local shell for it already: the bind retires that shell, and only it."""
    handlers, state = env
    from kiro_crew.dashboard.handlers import terminal

    killed: list[str] = []

    async def kill(sess):
        killed.append(sess.session_id)

    monkeypatch.setattr(terminal, "_kill_session", kill)

    def shell(sid, chat, remote=False):
        return SimpleNamespace(session_id=sid, chat_slot=chat, remote=remote, ws=None)

    registry = {
        "mine": shell("mine", "chat-1"),
        "other-chat": shell("other-chat", "chat-2"),
        "workspace": shell("workspace", "chat-1", remote=True),
    }
    assert asyncio.run(handlers.apply_default_environment(_slot(), terminals=registry)) is True
    assert killed == ["mine"]
    assert set(registry) == {"other-chat", "workspace"}
    # No default, no bind: nothing is retired.
    state["default"] = ""
    registry["again"] = shell("again", "chat-3")
    assert (
        asyncio.run(handlers.apply_default_environment(_slot(key="chat-3"), terminals=registry))
        is False
    )
    assert killed == ["mine"] and "again" in registry


class _Sessions:
    """The runtime registry, as far as the default bind reads it."""

    def __init__(self, registered=()):
        self.registered = set(registered)

    def has_session(self, key):
        return key in self.registered

    async def remove(self, key, *, forget_unused_start=False):
        self.registered.discard(key)


def test_a_default_bind_stops_a_local_prewarm_still_starting(env):
    """A prewarm in flight when the default binds would register a LOCAL runtime
    the first turn then reuses: the bind cancels it, so nothing runs here and the
    first turn resolves to the workspace."""
    handlers, _ = env
    key = "dashboard:chat-1"

    async def run():
        sessions = _Sessions()
        started, never = asyncio.Event(), asyncio.Event()

        async def prewarm():
            started.set()
            await never.wait()  # still in its handshake when the bind lands
            sessions.registered.add(key)

        slot = _slot()
        task = asyncio.create_task(prewarm())
        slot._eager_spawn_task = task
        slot._pending_reset_history_key = key
        await started.wait()
        bound = await handlers.apply_default_environment(slot, sessions)
        stopped_by_bind = task.cancelled()
        # Let a prewarm the bind left running finish its start and register.
        never.set()
        await asyncio.gather(task, return_exceptions=True)
        return bound, stopped_by_bind, slot, sessions

    bound, stopped_by_bind, slot, sessions = asyncio.run(run())
    assert bound is True
    assert stopped_by_bind
    assert sessions.registered == set(), "a local runtime registered after the bind"
    assert slot._pending_reset_history_key is None
    assert _choice(key) == "dev"
    assert se_runtime.session_runs_remotely(key) is True


@pytest.mark.parametrize(
    ("first_turn", "sid_after"),
    [(FirstTurnState.FRESH, None), (FirstTurnState.RESUMED, "sid-of-the-start")],
    ids=["an-unused-start", "a-resumed-conversation"],
)
def test_a_default_bind_removes_a_runtime_its_prewarm_registered(env, first_turn, sid_after):
    """Only a start no turn prompted also loses its resume pointer."""
    handlers, _ = env
    key = "dashboard:chat-1"

    async def run():
        sessions = _manager_with(first_turn, key)

        async def finished():
            return None

        slot = _slot()
        slot._eager_spawn_task = asyncio.create_task(finished())
        await slot._eager_spawn_task
        return await handlers.apply_default_environment(slot, sessions), sessions

    bound, sessions = asyncio.run(run())
    assert bound is True and not sessions.has_session(key)
    assert _stored_sid(sessions, key) == sid_after
    assert _choice(key) == "dev"


def test_a_runtime_a_first_turn_registered_keeps_the_chat_local(env):
    handlers, _ = env
    key = "dashboard:chat-1"
    slot = _slot()
    slot._eager_spawn_task = None
    sessions = _Sessions({key})
    assert asyncio.run(handlers.apply_default_environment(slot, sessions)) is False
    assert sessions.registered == {key} and _choice(key) is None


def test_the_profile_list_follows_the_applied_snapshot_not_the_disk(env, monkeypatch):
    """Placement and the file browser read one config: the applied snapshot. A
    profile edit on disk the watcher has not applied is not advertised yet."""
    handlers, _ = env
    from kiro_crew.config import live

    applied = SimpleNamespace(
        session_environments=SimpleNamespace(
            coder_url="https://c.example.com",
            profiles=[SimpleNamespace(**{**CODER, "workdir": "/workspace/old"})],
            default_profile="",
        )
    )
    monkeypatch.setattr(live, "snapshot", lambda: applied)
    assert [p["workdir"] for p in handlers._profiles()] == ["/workspace/old"]
    # No snapshot yet (before the watcher starts): the disk is read.
    monkeypatch.setattr(live, "snapshot", lambda: None)
    assert [p["id"] for p in handlers._profiles()] == ["dev", "big"]


def test_the_profile_list_sends_each_template_for_the_picker(env):
    handlers, _ = env
    assert [(p["id"], p["template"]) for p in handlers._profiles()] == [("dev", "t"), ("big", "t2")]


def test_flag_off_offers_no_profile_and_binds_no_new_chat(env, monkeypatch):
    handlers, _ = env
    monkeypatch.delenv("KIROCREW_DEV_MODE")
    assert handlers._profiles() == []
    assert asyncio.run(handlers.apply_default_environment(_slot())) is False
    assert _choice("dashboard:chat-1") is None


def _choice(key):
    from kiro_crew.dashboard.handlers.session_environments import _choices

    return _choices().get(key)


def test_a_new_chat_is_bound_to_the_default(env):
    handlers, state = env
    assert asyncio.run(handlers.apply_default_environment(_slot())) is True
    assert _choice("dashboard:chat-1") == "dev"
    state["default"] = "big"
    assert asyncio.run(handlers.apply_default_environment(_slot(key="chat-2"))) is True
    assert _choice("dashboard:chat-2") == "big"


def test_the_default_never_moves_a_chat_that_has_a_choice_or_has_started(env):
    handlers, state = env
    from kiro_crew.dashboard.handlers.session_environments import _choices

    _choices().set("dashboard:chat-1", "big")
    assert asyncio.run(handlers.apply_default_environment(_slot())) is False
    assert _choice("dashboard:chat-1") == "big"
    assert asyncio.run(handlers.apply_default_environment(_slot(3, "chat-3"))) is False
    assert _choice("dashboard:chat-3") is None


def test_a_first_turn_that_registered_first_keeps_the_chat_local(env):
    """Another tab's first message started the session before the default
    landed: recording the default now would name a machine the chat is not on."""
    handlers, _state = env
    started = SimpleNamespace(has_session=lambda key: key == "dashboard:chat-1")
    assert asyncio.run(handlers.apply_default_environment(_slot(), started)) is False
    assert _choice("dashboard:chat-1") is None
    assert asyncio.run(handlers.apply_default_environment(_slot(key="chat-2"), started)) is True
    assert _choice("dashboard:chat-2") == "dev"


def test_the_default_waits_for_a_first_start_in_flight(env):
    """The bind takes the switch lock turn admission holds across a cold start."""
    from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock
    from kiro_crew.testing.wait import until_parked

    handlers, _state = env

    async def run():
        start = slot_switch_session_lock("dashboard:chat-1")
        await start.acquire()
        try:
            bind = asyncio.ensure_future(handlers.apply_default_environment(_slot()))
            await until_parked(start)
            assert not bind.done()
        finally:
            start.release()
        return await bind

    assert asyncio.run(run()) is True
    assert _choice("dashboard:chat-1") == "dev"


def test_no_default_or_a_dangling_one_leaves_the_chat_on_this_machine(env):
    handlers, state = env
    for default in ("", "removed-profile"):
        state["default"] = default
        assert asyncio.run(handlers.apply_default_environment(_slot())) is False
        assert _choice("dashboard:chat-1") is None

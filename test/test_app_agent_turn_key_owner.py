"""``ctx.turns.run`` resumes only a conversation the session map records as the app's own.

An agent-turn key is ``<app>-<id>`` and an app name may hold ``-``, so ``review-followup-x``
is both app ``review``'s id ``followup-x`` and app ``review-followup``'s id ``x``, and the key
outlives its live session (it resumes across restarts). The session map therefore records the
app each conversation was opened under (``owning_app``, stamped beside the session id), and the
SDK refuses, before any session opens and with one SEL denial row, a key whose entry names
another app. An entry that names none predates the field: only the longest installed app that
covers the key may resume it, and it is stamped that app's first.

A pooled turn (``ctx.turns.pool``) passes the same check, on the same path.

The session map is real (tmp); the session manager around it is a recorder.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from kiro_crew import llm_helpers
from kiro_crew.apps import agent_turn_pool, agent_turn_sdk
from kiro_crew.apps import manager as app_manager
from kiro_crew.apps import spawn_sdk
from kiro_crew.apps.agent_turn_sdk import AgentTurnRefused, AgentTurnSDK
from kiro_crew.session_map import SessionMap
from kiro_crew.session_map_selection import PENDING_OWNER
from kiro_crew.shared_crew import turn_gate

SHORT = "review"
LONG = "review-followup"
#: ``review``'s id ``followup-x`` and ``review-followup``'s id ``x``.
KEY = f"{LONG}-x"
#: Names a hang only; every awaited turn here finishes on its own signal.
_BOUND = 30.0


class _Manager:
    """A session manager over a real :class:`SessionMap`; records each session open."""

    def __init__(self, session_map: SessionMap) -> None:
        self._session_map = session_map
        self.opened: list[tuple[str, str, dict[str, Any]]] = []
        self.agents: dict[str, str] = {}

    async def get_or_create(self, key: str, agent: str | None = None, **kwargs: Any):
        self.opened.append((key, str(agent), dict(kwargs)))
        self.agents[key] = agent or ""
        return object(), True, False

    def get_agent(self, key: str) -> str:
        return self.agents.get(key, "")

    def release(self, key: str) -> None:
        return None

    async def destroy(self, key: str) -> None:
        return None


class _Sel:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_tool_invocation(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture
def smap(tmp_path: Path):
    with patch("kiro_crew.session_map.config_dir", return_value=tmp_path):
        yield SessionMap()


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Install records under a tmp apps folder; returns ``install(name)``."""
    root = tmp_path / "apps"
    root.mkdir()
    # Through the manager facade, which mirrors the name into every owner holding it.
    monkeypatch.setattr(app_manager, "apps_dir", lambda: root)

    def install(name: str) -> None:
        (root / name).mkdir()
        (root / name / app_manager.INSTALLED_META_FILENAME).write_text("{}", encoding="utf-8")

    return install


@pytest.fixture
def denials(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The SDK's SEL denial rows. Every agent passes; turns run as admitted."""
    spy = _Sel()
    monkeypatch.setattr(spawn_sdk, "sel", lambda: spy)
    monkeypatch.setattr(
        agent_turn_sdk, "_spawn_denial", lambda _key, agent, _app: (agent or "a1", None)
    )
    monkeypatch.setattr(agent_turn_sdk, "_not_own_denial", lambda _app, _agent: None)
    monkeypatch.setattr(agent_turn_sdk, "_own_agent_by_session", {})
    # The launch of the registered spec has its own file, test_app_agent_turn_launch.py.
    monkeypatch.setattr(agent_turn_sdk, "_launch_plan", lambda _app, _agent, _backend: (None, ""))
    monkeypatch.setattr(agent_turn_sdk, "_turn_backend", AsyncMock(return_value=None))
    monkeypatch.setattr(agent_turn_sdk, "_claim_refusal", lambda _app, _provider, _copy: None)

    async def _admit(work: Any, **_kwargs: Any) -> Any:
        return await work

    async def _stream(_provider: Any, _message: str, **_kwargs: Any) -> str:
        return "reply"

    monkeypatch.setattr(turn_gate, "run_admitted_or_raise", _admit)
    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    return spy.rows


def _turn(app: str, manager: _Manager) -> str:
    sdk = AgentTurnSDK(app, lambda: manager)
    return asyncio.run(asyncio.wait_for(sdk.run(KEY, "a line", agent="a1"), _BOUND))


def _refused(app: str, manager: _Manager, match: str) -> None:
    with pytest.raises(AgentTurnRefused, match="refused by key ownership") as caught:
        _turn(app, manager)
    assert match in str(caught.value)
    assert manager.opened == []


def _one_denial(rows: list[dict[str, Any]], app: str) -> None:
    assert [(r["tool_name"], r["outcome"], r["metadata"]["app"]) for r in rows] == [
        ("agent_turn", "denied", app)
    ]
    assert repr(KEY) in rows[0]["error"]


def test_the_shorter_app_cannot_resume_the_longer_apps_key(smap, denials):
    smap.set(KEY, "sid-longer")
    assert smap.stamp_app_owner(KEY, LONG) is True
    manager = _Manager(smap)

    _refused(SHORT, manager, "belongs to another app")

    _one_denial(denials, SHORT)
    assert smap.app_owner(KEY) == LONG


def test_the_longer_app_still_resumes_its_own_key(smap, denials):
    smap.set(KEY, "sid-longer")
    smap.stamp_app_owner(KEY, LONG)
    manager = _Manager(smap)

    assert _turn(LONG, manager) == "reply"

    assert [(key, kwargs["owning_app"]) for key, _agent, kwargs in manager.opened] == [(KEY, LONG)]
    assert denials == []


def test_a_planted_entry_under_another_apps_key_is_refused(smap, denials, installed):
    """The shorter app opened the key before the longer one was installed: it stays refused."""
    installed(SHORT)
    installed(LONG)
    smap.set(KEY, "sid-planted")
    smap.stamp_app_owner(KEY, SHORT)
    manager = _Manager(smap)

    _refused(LONG, manager, "belongs to another app")

    _one_denial(denials, LONG)
    assert smap.app_owner(KEY) == SHORT


def test_an_unowned_entry_resolves_only_to_the_longest_covering_app(smap, denials, installed):
    installed(SHORT)
    installed(LONG)
    smap.set(KEY, "sid-legacy")
    assert smap.app_owner(KEY) == ""
    manager = _Manager(smap)

    _refused(SHORT, manager, "longer-named installed app")
    _one_denial(denials, SHORT)
    assert smap.app_owner(KEY) == ""

    assert _turn(LONG, manager) == "reply"
    assert smap.app_owner(KEY) == LONG
    assert len(denials) == 1
    # The claim was on disk before the turn ran: a restart reads it back.
    assert SessionMap().app_owner(KEY) == LONG


def test_a_legacy_claim_that_cannot_be_saved_refuses_and_stays_unclaimed(
    smap, denials, installed, monkeypatch
):
    installed(LONG)
    smap.set(KEY, "sid-legacy")

    def _disk_full(_payload: str, _seq: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(smap, "_write_payload", _disk_full)
    manager = _Manager(smap)

    _refused(LONG, manager, "could not be saved")

    _one_denial(denials, LONG)
    assert smap.app_owner(KEY) == ""


def test_an_unowned_entry_goes_to_the_shorter_app_when_it_is_the_only_one_covering(
    smap, denials, installed
):
    installed(SHORT)
    smap.set(KEY, "sid-legacy")
    manager = _Manager(smap)

    assert _turn(SHORT, manager) == "reply"

    assert smap.app_owner(KEY) == SHORT
    assert denials == []


def test_an_unowned_entry_is_refused_when_an_install_record_cannot_be_read(
    smap, denials, installed, monkeypatch
):
    installed(LONG)
    smap.set(KEY, "sid-legacy")

    def _unreadable(_name: str) -> bool:
        raise PermissionError("apps folder unreadable")

    monkeypatch.setattr(agent_turn_sdk, "_app_installed", _unreadable)
    manager = _Manager(smap)

    _refused(LONG, manager, "could not be read")

    _one_denial(denials, LONG)
    assert smap.app_owner(KEY) == ""


def test_a_map_that_cannot_say_whose_key_it_is_refuses(denials):
    class _NoMap(_Manager):
        def __init__(self) -> None:
            super().__init__(None)  # type: ignore[arg-type]

    manager = _NoMap()

    _refused(LONG, manager, "could not be read")

    _one_denial(denials, LONG)


def test_a_key_with_no_entry_is_a_new_conversation(smap, denials):
    manager = _Manager(smap)

    assert _turn(SHORT, manager) == "reply"

    assert len(manager.opened) == 1 and denials == []


def test_the_owner_is_written_once_and_kept_by_later_writes(smap):
    assert smap.app_owner(KEY) is None
    assert smap.stamp_app_owner(KEY, LONG) is False  # nothing to own yet
    smap.set(KEY, "sid-1")
    assert smap.stamp_app_owner(KEY, LONG) is True
    assert smap.stamp_app_owner(KEY, SHORT) is False
    smap.set(KEY, "sid-2", provider="acp", cwd="/w")
    smap.clear_sid(KEY)

    assert smap.app_owner(KEY) == LONG


@pytest.mark.asyncio
@pytest.mark.parametrize("owning_app", [LONG, ""])
async def test_a_session_start_records_its_app_beside_the_id(monkeypatch, owning_app):
    from test_session import _mock_provider_factory

    from kiro_crew import session
    from kiro_crew.config.loader import KiroCrewConfig

    monkeypatch.setattr(session, "_is_acp_provider", lambda _provider: True)
    inner = _mock_provider_factory()

    def factory(*args: Any, **kwargs: Any) -> Any:
        provider = inner(*args, **kwargs)
        provider.cwd = None
        provider.kas_memory_mode = ""
        provider.client._session_id = "sid-started"
        return provider

    mgr = session.SessionManager(KiroCrewConfig(), provider_factory=factory)
    try:
        kwargs = {"owning_app": owning_app} if owning_app else {}
        await mgr.get_or_create(KEY, agent="a1", **kwargs)
        mgr.release(KEY)
        assert mgr._session_map.app_owner(KEY) == owning_app
    finally:
        await mgr.close_all()


# ── the allocation's own check, and a map that could not be read ───────────


def _manager_with(factory: Any) -> Any:
    from kiro_crew import session
    from kiro_crew.config.loader import KiroCrewConfig

    return session.SessionManager(KiroCrewConfig(), provider_factory=factory)


@pytest.mark.asyncio
async def test_an_allocation_refuses_another_apps_key_before_reading_its_saved_id():
    from test_session import _mock_provider_factory

    from kiro_crew.session_map import AppConversationRefused

    started: list[Any] = []
    inner = _mock_provider_factory()

    def factory(*args: Any, **kwargs: Any) -> Any:
        started.append(kwargs)
        return inner(*args, **kwargs)

    mgr = _manager_with(factory)
    try:
        mgr._session_map.set(KEY, "sid-longer")
        mgr._session_map.stamp_app_owner(KEY, LONG)
        with pytest.raises(AppConversationRefused, match="belongs to another app"):
            await mgr.get_or_create(KEY, agent="a1", owning_app=SHORT)
        assert started == []
        assert (mgr._session_map.mapped_sid(KEY), mgr._session_map.app_owner(KEY)) == (
            "sid-longer",
            LONG,
        )
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_start_that_another_apps_session_raced_records_nothing_over_it():
    """Another app's session took the key while this start ran: registration refuses it."""
    from test_session import _mock_provider_factory

    from kiro_crew.session_map import AppConversationRefused

    inner = _mock_provider_factory()
    holder: dict[str, Any] = {}

    def factory(*args: Any, **kwargs: Any) -> Any:
        # The other app's session registers and records the key during this start.
        smap = holder["mgr"]._session_map
        smap.set(KEY, "sid-shorter")
        smap.stamp_app_owner(KEY, SHORT)
        return inner(*args, **kwargs)

    mgr = _manager_with(factory)
    holder["mgr"] = mgr
    try:
        with patch.object(mgr, "_dispatch_hard_kill") as hard_kill:
            with pytest.raises(AppConversationRefused, match="belongs to another app"):
                await mgr.get_or_create(KEY, agent="a1", owning_app=LONG)
        assert hard_kill.call_count == 1
        assert not mgr.has_session(KEY)
        assert (mgr._session_map.mapped_sid(KEY), mgr._session_map.app_owner(KEY)) == (
            "sid-shorter",
            SHORT,
        )
    finally:
        await mgr.close_all()


def test_the_sdk_refuses_and_audits_an_allocation_that_refused_the_key(smap, denials):
    from kiro_crew.session_map import AppConversationRefused

    class _Refusing(_Manager):
        async def get_or_create(self, key: str, agent: str | None = None, **kwargs: Any):
            raise AppConversationRefused(f"session key {key!r} belongs to another app")

    _refused(LONG, _Refusing(smap), "belongs to another app")

    _one_denial(denials, LONG)


def test_a_map_whose_file_could_not_be_read_refuses(tmp_path, denials):
    import errno

    from kiro_crew import session_map_store

    (tmp_path / "session_map.json").write_text("{}", encoding="utf-8")

    def _eio(*_args: object, **_kwargs: object) -> bytes:
        raise OSError(errno.EIO, "read failed")

    with (
        patch("kiro_crew.session_map.config_dir", return_value=tmp_path),
        patch.object(session_map_store, "read_bytes_with_retry", _eio),
    ):
        unread = SessionMap()
    assert unread.writes_refused() is True
    with pytest.raises(RuntimeError, match="could not be read"):
        unread.app_owner(KEY)

    _refused(LONG, _Manager(unread), "could not be read")

    _one_denial(denials, LONG)


@pytest.mark.asyncio
async def test_a_turn_that_meets_a_claim_still_being_saved_is_refused(
    smap, denials, installed, monkeypatch
):
    """A second call of the same app is not let through on a claim whose write may still fail."""
    import threading

    installed(LONG)
    smap.set(KEY, "sid-legacy")
    smap.flush()  # on disk before the write below is slowed
    loop = asyncio.get_running_loop()
    writing = asyncio.Event()
    release = threading.Event()
    real_write = smap._write_payload

    def _slow_write(payload: str, seq: int) -> None:
        loop.call_soon_threadsafe(writing.set)
        release.wait(_BOUND)
        real_write(payload, seq)

    monkeypatch.setattr(smap, "_write_payload", _slow_write)
    manager = _Manager(smap)
    first = asyncio.create_task(AgentTurnSDK(LONG, lambda: manager).run(KEY, "one", agent="a1"))
    try:
        await asyncio.wait_for(writing.wait(), _BOUND)
        assert smap.app_owner(KEY) == PENDING_OWNER

        with pytest.raises(AgentTurnRefused, match="still being saved"):
            await AgentTurnSDK(LONG, lambda: manager).run(KEY, "two", agent="a1")
        assert manager.opened == []
    finally:
        release.set()
    assert await asyncio.wait_for(first, _BOUND) == "reply"
    assert smap.app_owner(KEY) == LONG
    assert len(manager.opened) == 1
    _one_denial(denials, LONG)


def test_a_pooled_task_on_another_apps_key_is_refused_before_a_session_opens(
    smap, denials, monkeypatch
):
    """A pooled turn passes the same check: the pool's key generator pinned to a key
    whose saved conversation the longer-named app opened is refused, and no session
    opens."""
    task_id = "0" * 32
    monkeypatch.setattr(
        agent_turn_pool, "uuid", SimpleNamespace(uuid4=lambda: SimpleNamespace(hex=task_id))
    )
    pooled = f"{SHORT}-followup-{task_id}"
    smap.set(pooled, "sid-longer")
    assert smap.stamp_app_owner(pooled, LONG) is True
    manager = _Manager(smap)
    pool = AgentTurnSDK(SHORT, lambda: manager).pool()

    with pytest.raises(AgentTurnRefused, match="refused by key ownership") as caught:
        asyncio.run(asyncio.wait_for(pool.run("a line", agent="a1", label="followup"), _BOUND))

    assert "belongs to another app" in str(caught.value)
    assert manager.opened == []
    assert [(r["tool_name"], r["outcome"], r["metadata"]["app"]) for r in denials] == [
        ("agent_turn", "denied", SHORT)
    ]
    assert repr(pooled) in denials[0]["error"]
    assert smap.app_owner(pooled) == LONG

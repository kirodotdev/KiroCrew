"""An unusable ``agent.json`` is named by setup, doctor and the bell.

The specs built from it are kept (``test_spec_rebuild_unreadable_config.py`` pins that);
these pin that the person learns which file it is and what to do.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from kiro_crew import agent, cli_setup, unusable_agent_settings
from kiro_crew.doctor_checks import agents as doctor_agents
from kiro_crew.notifications import agent_overrides_note
from kiro_crew.notifications.bus import NotificationBus

EMPTY = "it is empty: put your settings back, or write {} in it to have none"


@pytest.fixture
def overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(agent, "_mc_config_path", lambda: config)
    monkeypatch.setattr(agent, "_user_overrides_path", lambda: tmp_path / "agent.json")
    return tmp_path / "agent.json"


@pytest.mark.parametrize(
    ("text", "fix"),
    [
        ("", EMPTY),
        (" \n", EMPTY),
        ('// mine\n{"model": "auto"}\n', "fix its JSON (Expecting value: line 1 column 1"),
        ("[]", "its top-level JSON must be an object"),
    ],
    ids=["empty", "blank", "comment", "array"],
)
def test_the_file_and_the_fix_are_named(overrides: Path, capsys, text: str, fix: str) -> None:
    overrides.write_text(text, encoding="utf-8")
    (problem,) = unusable_agent_settings.unusable_settings_files()
    assert str(overrides) in str(problem) and fix in str(problem)

    issues: list[str] = []
    doctor_agents._doctor_unusable_settings(issues)
    out = " ".join(capsys.readouterr().out.split())
    assert "some agents keep their last settings" in out and fix in out
    assert issues == ["a settings file agents are built from cannot be used"]


def test_an_empty_config_json_points_to_its_restore(overrides: Path) -> None:
    (overrides.parent / "config.json").write_text("", encoding="utf-8")
    (problem,) = unusable_agent_settings.unusable_settings_files()
    assert "kirocrew config restore" in str(problem) and "{}" not in str(problem)


@pytest.mark.parametrize("text", [None, "{}", '{"model": "auto"}'], ids=["absent", "{}", "set"])
def test_a_usable_or_absent_file_reports_nothing(overrides: Path, capsys, text) -> None:
    if text is not None:
        overrides.write_text(text, encoding="utf-8")
    issues: list[str] = []
    doctor_agents._doctor_unusable_settings(issues)
    assert issues == [] and capsys.readouterr().out == ""
    assert unusable_agent_settings.unusable_agent_overrides() is None


class _State:
    """What the note reads off the dashboard state."""

    def __init__(self) -> None:
        self._notification_log: list[dict] = []
        self.notification_bus = NotificationBus(sink=self._deliver)
        self.last_notification_persist: asyncio.Future[bool] | None = None
        self.disk_full = False
        self.on_disk: list[dict] = []

    def _deliver(self, note: dict) -> None:
        self._notification_log.append(note)
        self.last_notification_persist = asyncio.ensure_future(self._rewrite_notifications_async())

    async def _rewrite_notifications_async(self) -> bool:
        if self.disk_full:
            return False
        self.on_disk = list(self._notification_log)
        return True

    async def delete_notification(self, ts: str) -> bool:
        self._notification_log[:] = [n for n in self._notification_log if n["ts"] != ts]
        return True


@pytest.mark.asyncio
async def test_the_bell_holds_one_note_until_the_file_is_usable(overrides: Path) -> None:
    state = _State()
    await agent_overrides_note.publish(state)
    assert state._notification_log == []

    overrides.write_text("", encoding="utf-8")
    await agent_overrides_note.publish(state)
    await agent_overrides_note.publish(state)
    (note,) = state._notification_log
    # An agent's publish and dismiss reach any keyed note of the system source.
    assert note["source"] == "system" and "key" not in note
    assert EMPTY in note["body"] and "restart Kiro Crew" in note["body"]

    # Another problem replaces the note.
    overrides.write_text("[]", encoding="utf-8")
    await agent_overrides_note.publish(state)
    (note,) = state._notification_log
    assert "must be an object" in note["body"]

    overrides.write_text("{}", encoding="utf-8")
    await agent_overrides_note.publish(state)
    assert state._notification_log == []


@pytest.mark.asyncio
async def test_a_restart_keeps_the_note_the_bell_already_holds(overrides: Path) -> None:
    before, after = _State(), _State()
    overrides.write_text("", encoding="utf-8")
    await agent_overrides_note.publish(before)
    after._notification_log.extend(before._notification_log)
    await agent_overrides_note.publish(after)
    assert after._notification_log == before._notification_log


@pytest.mark.asyncio
async def test_a_note_that_was_not_stored_is_stored_by_a_later_sync(overrides: Path) -> None:
    state = _State()
    state.disk_full = True
    overrides.write_text("", encoding="utf-8")
    await agent_overrides_note.publish(state)
    await agent_overrides_note.publish(state)
    assert len(state._notification_log) == 1 and state.on_disk == []

    state.disk_full = False
    await agent_overrides_note.publish(state)
    assert state.on_disk == state._notification_log and len(state.on_disk) == 1


@pytest.mark.asyncio
async def test_a_note_the_owner_deleted_does_not_ring_again(overrides: Path) -> None:
    state = _State()
    overrides.write_text("", encoding="utf-8")
    await agent_overrides_note.publish(state)
    state._notification_log.clear()
    await agent_overrides_note.publish(state)
    assert state._notification_log == []

    overrides.unlink()
    await agent_overrides_note.publish(state)
    overrides.write_text("", encoding="utf-8")
    await agent_overrides_note.publish(state)
    assert len(state._notification_log) == 1


@pytest.mark.asyncio
async def test_a_failed_check_does_not_stop_the_config_sync(
    overrides: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail() -> None:
        raise RuntimeError("no")

    monkeypatch.setattr(unusable_agent_settings, "unusable_agent_overrides", _fail)
    await agent_overrides_note.publish(_State())


def test_setup_with_no_spec_to_keep_names_the_file_and_exits_1(
    overrides: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    overrides.write_text("", encoding="utf-8")

    def _install(**_kwargs: object) -> Path:
        agent._load_crew_config(overrides)
        raise AssertionError("unreachable")

    monkeypatch.setattr(agent, "install_agent", _install)
    monkeypatch.setattr(cli_setup, "_ensure_prerequisites", lambda: None)
    monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
    with pytest.raises(SystemExit) as exc:
        cli_setup._setup(agent_only=True)
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "Agent config not installed" in out and str(overrides) in out and EMPTY in out

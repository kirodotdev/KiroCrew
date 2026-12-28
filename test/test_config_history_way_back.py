"""The way back stays true while other processes save, and after a restart.

* a version that a save renames between the list and the read is still found;
* the bell note clears once any process has kept a version after it was raised, also when the
  gateway restarted in between, and the change is written to the log in the end;
* ``config restore`` names no command that the config writer refuses.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timedelta

import pytest
from test_config_history import sealed  # noqa: F401 - a fixture
from test_config_history import SECRET, _doc, _on_disk, _restore, _save, _State, _write_outside

from kiro_crew.config import bots_missing, config_history
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config.live import ConfigWatch
from kiro_crew.config.loader import config_path
from kiro_crew.notifications import config_history_note

ERROR = OSError(28, "No space left on device")


# ── a rename between the list and the read ──


def _rename_after_the_list(monkeypatch, *, damage: bool = False) -> list[int]:
    """The next list is followed at once by another process's save, which renames the newest."""
    real, lists = config_history.copies, []

    def listed() -> list[config_history.Copy]:
        found = real()
        lists.append(len(found))
        if len(lists) == 1:
            if damage:
                found[0].path.write_bytes(found[0].path.read_bytes()[:20])
            config_history._with_duration(found[0], timedelta(seconds=5))
            assert not found[0].path.exists()
        return found

    monkeypatch.setattr(config_history, "copies", listed)
    return lists


def test_a_version_renamed_after_the_list_is_listed(monkeypatch, capsys) -> None:
    _save(_doc(note=1))
    _save(_doc(note=2))
    newest = config_history.copies()[0]
    lists = _rename_after_the_list(monkeypatch)
    _restore()
    said = capsys.readouterr()
    assert newest.digest in said.out and "damaged" not in said.err
    # One look again for the one that moved, whatever the number of versions.
    assert len(lists) == 2


def test_a_version_renamed_after_the_list_is_restored_by_id(monkeypatch) -> None:
    _save(_doc(note=1))
    _save(_doc(note=2))
    wanted = config_history.copies()[0]
    _write_outside(_doc(note=3))
    _rename_after_the_list(monkeypatch)
    _restore(wanted.digest)
    assert _on_disk() == _doc(note=2)


def test_the_dashboard_finds_a_renamed_version_too(monkeypatch) -> None:
    _save(_doc(note=1))
    wanted = config_history.copies()[0]
    _rename_after_the_list(monkeypatch)
    found = bots_missing.kept_version(wanted.digest)
    assert found is not None and found[1]["note"] == 1


def test_a_renamed_version_that_is_damaged_is_still_reported(monkeypatch, capsys) -> None:
    _save(_doc(note=1))
    _save(_doc(note=2))
    damaged = config_history.copies()[0]
    _rename_after_the_list(monkeypatch, damage=True)
    _restore()
    said = capsys.readouterr()
    assert "1 kept version(s)" in said.err and damaged.digest not in said.out


def test_only_the_version_in_effect_is_looked_for_again(monkeypatch) -> None:
    for note in range(4):
        _save(_doc(note=note))
    listed = config_history.copies()
    for copy in listed:
        copy.path.unlink()
    lists = _rename_after_the_list(monkeypatch)
    lists.append(0)
    assert [config_history.read(copy) for copy in listed] == [None] * 4
    assert len(lists) == 2


# ── the bell note after a restart ──


async def _open_note_then_restart(monkeypatch) -> tuple[_State, float]:
    """A gateway whose note was open when it stopped, started again; and when that note rang."""
    _save(_doc(note=1))
    before = _State()
    config_history.note_failure(ERROR)
    await config_history_note.publish(before)
    state = _State()
    state.notes.extend(json.loads(json.dumps(before.notes)))
    for module, name, start in (
        (config_history, "_failure", None),
        (config_history, "_failed_at", 0.0),
        (config_history, "_writes_land", False),
        (config_history, "_newest_at", 0.0),
        (config_history_note, "_raised", False),
        (config_history_note, "_unsaved", False),
    ):
        monkeypatch.setattr(module, name, start, raising=False)
    return state, datetime.fromisoformat(state.notes[0]["ts"]).timestamp()


@pytest.mark.asyncio
@pytest.mark.parametrize("after, cleared", [(5, True), (-5, False)])
async def test_a_version_another_process_kept_clears_the_note(monkeypatch, after, cleared) -> None:
    state, rang = await _open_note_then_restart(monkeypatch)
    # The terminal's save is another process: its copy is there, this one remembers nothing.
    # Its time is set, not left to the clocks.
    os.utime(config_history.copies()[0].path, (rang + after, rang + after))
    ConfigWatch._load_with_doc()
    await config_history_note.publish(state)
    assert bool(state.acked) is cleared
    assert state.notes[0][config_history_note.NOTE_KEY]["resolved"] is cleared
    assert len(state.notes) == 1


@pytest.mark.asyncio
async def test_a_note_with_no_time_waits_for_a_copy_of_this_process(monkeypatch) -> None:
    state, rang = await _open_note_then_restart(monkeypatch)
    state.notes[0]["ts"] = "not a time"
    os.utime(config_history.copies()[0].path, (rang + 5, rang + 5))
    ConfigWatch._load_with_doc()
    await config_history_note.publish(state)
    assert state.acked == []
    _save(_doc(note=2))
    await config_history_note.publish(state)
    assert state.acked == ["not a time"]


class _FullDisk(_State):
    """A log that cannot be written while *full*; *saved* is what a restart would read, and
    *stored* each log a rewrite wrote."""

    full = True

    def __init__(self) -> None:
        super().__init__()
        self.saved: list[dict] = []
        self.stored: list[list[dict]] = []
        self.writes = 0

    def _write(self, rows: list[dict]) -> bool:
        self.writes += 1
        if self.full:
            return False
        self.saved = json.loads(json.dumps(rows))
        self.stored.append(self.saved)
        return True

    async def _rewrite_notifications_async(self) -> bool:  # type: ignore[override]
        return self._write(self.notes)

    async def ack_notification(self, ts: str, *, fields: dict | None = None) -> bool:
        # As the coordinator: the whole log is written with the note read, then memory is.
        changed = {**(fields or {}), "acked": True}
        if not self._write(
            [{**note, **changed} if note["ts"] == ts else note for note in self.notes]
        ):
            return False
        return await super().ack_notification(ts, fields=fields)


@pytest.mark.asyncio
async def test_no_write_holds_the_note_read_but_open() -> None:
    state = _FullDisk()
    state.full = False
    key = config_history_note.NOTE_KEY
    config_history.note_failure(ERROR)
    await config_history_note.publish(state)
    config_history.keep(b'{"note": 1}')
    await config_history_note.publish(state)
    # A gateway that stops after any one write must not find the note read and still open.
    assert [
        [(bool(n.get("acked")), n[key]["resolved"]) for n in rows] for rows in state.stored
    ] == [
        [(False, False)],
        [(True, True)],
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("read", [False, True], ids=["unread", "read by the owner"])
async def test_a_note_that_could_not_be_saved_is_saved_once_there_is_room(read) -> None:
    state = _FullDisk()
    key = config_history_note.NOTE_KEY
    config_history.note_failure(ERROR)
    await config_history_note.publish(state)
    state.full = False
    await config_history_note.publish(state)
    # Without the record a restart would not know that the note is open.
    assert [note[key]["resolved"] for note in state.saved] == [False]

    state.notes[0]["acked"] = read
    config_history.keep(b'{"note": 1}')
    state.full = True
    await config_history_note.publish(state)
    # Not written, so memory is as it was: still open, and the next sync tries again.
    assert (state.notes[0][key]["resolved"], state.notes[0]["acked"]) == (False, read)
    state.full = False
    await config_history_note.publish(state)
    assert [(note[key]["resolved"], note["acked"]) for note in state.saved] == [(True, True)]
    writes = state.writes
    await config_history_note.publish(state)
    assert state.writes == writes and len(state.notes) == 1


# ── no command that the writer refuses ──

_PLAIN = {"deepseek_env": {"DEEPSEEK_API_KEY": SECRET}}
_REFERENCE = {"deepseek_env": {"DEEPSEEK_API_KEY": "secret://DEEPSEEK_API_KEY"}}
_PROVIDER = {
    "id": "kimi",
    "preset": "moonshot",
    "wire": "openai-chat",
    "base_url": "https://api.moonshot.cn/v1",
    "models": ["kimi-k2"],
    "region": "",
}


def _commands(out: str) -> list[str]:
    return re.findall(r"kirocrew config restore ([0-9a-f]{12})", out)


@pytest.mark.parametrize(
    "agent",
    [
        _PLAIN,
        {"strands_env": {"OPENAI_API_KEY": SECRET}},
        {"strands_providers": [{**_PROVIDER, "key": SECRET}]},
    ],
    ids=["deepseek_env", "strands_env", "strands_providers"],
)
def test_an_undo_the_writer_would_refuse_is_no_command(monkeypatch, capsys, caplog, agent) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc(note="good"))
    good = config_history.copies()[0].digest
    _write_outside(_doc(note="with a key", agent=agent))
    replaced = config_history.digest(json.loads(config_path().read_bytes()))
    _restore(good)
    out, err = capsys.readouterr()
    assert _on_disk() == _doc(note="good")
    assert _commands(out) == []
    # The version is named, with its folder and what the writer says to do about the key,
    # and nobody is told to copy the file's text.
    assert f"kept as {replaced}" in out and f"{replaced}.json" in out
    assert str(config_history.history_dir()) in out
    assert "secret://" in out and "Settings > Secrets" in out
    assert "paste" not in out.lower() and "copy all" not in out.lower()
    assert SECRET not in out + err + caplog.text
    # The writer does refuse it: this is no guess.
    with pytest.raises(SystemExit):
        _restore(replaced)
    assert _on_disk() == _doc(note="good")


def test_a_version_kept_twice_is_named_where_it_stays(monkeypatch, capsys) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc(note="good"))
    good = config_history.copies()[0].digest
    _write_outside(_doc(note="with a key", agent=_PLAIN))
    ConfigWatch._load_with_doc()
    _save(_doc(note="other"))
    _write_outside(_doc(note="with a key", agent=_PLAIN))
    replaced = config_history.digest(json.loads(config_path().read_bytes()))
    _restore(good)
    out = capsys.readouterr().out
    twice = [copy for copy in config_history.copies() if copy.digest == replaced]
    assert len(twice) == 2
    # Retention can delete the older one, and a later save renames the newest.
    min(twice, key=lambda copy: copy.since).path.unlink()
    _save(_doc(note="later"))
    folder = config_history.history_dir()
    printed = [p.rstrip(".") for p in re.findall(re.escape(str(folder)) + r"[^\s,]*", out)]
    assert printed and all(os.path.exists(path) for path in printed)
    assert any(path.name.endswith(f"{replaced}.json") for path in folder.iterdir())


def test_a_held_edit_the_writer_would_refuse_is_no_command(monkeypatch, capsys, caplog) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    held = _doc(note="held", agent=_PLAIN)
    config_history.keep(json.dumps(held).encode())
    _save(_doc(note=1))
    _save(_doc(note=2))
    config_path().write_text(json.dumps(held), encoding="utf-8")
    good = next(c for c in config_history.copies() if config_history.read(c)["note"] == 1)
    _restore(good.digest)
    out, err = capsys.readouterr()
    assert "It was not applied" in out and f"kept as {config_history.digest(held)}" in out
    assert _commands(out) == [config_history.digest(_doc(note=2))]
    assert SECRET not in out + err + caplog.text


@pytest.mark.parametrize("agent", [_REFERENCE, _PLAIN], ids=["a reference", "the same old key"])
def test_an_undo_the_writer_takes_is_a_command(monkeypatch, capsys, caplog, agent) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _write_outside(_doc(note=1, agent=agent))
    ConfigWatch._load_with_doc()
    good = config_history.copies()[0].digest
    _write_outside(_doc(note=2, agent=agent))
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        _restore(good)
    # Asking the writer about the undo adds no line of its own.
    assert caplog.text.count("already holds a literal value") == (agent is _PLAIN)
    [undo] = _commands(capsys.readouterr().out)
    _restore(undo)
    assert _on_disk()["note"] == 2

"""What the owner is told about the ways back from a change of ``config.json`` stays true.

* an undo of a put back is offered only when the config writer takes that version;
* a bell note about the settings whose log write failed is written at a later sync;
* a version that a save removed between the list and the read is not called damaged;
* the line about a file set aside asks nobody to copy all of its text;
* a version from before 0.10 can be put back over the same settings from a later release.
"""

from __future__ import annotations

import argparse
import json
import shlex
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_bots_missing import (
    _begin,
    _call,
    _from_outside,
    _sandbox,
    _settings,
    _State,
    _watch,
)

from kiro_crew import cli_config_restore
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.cli_config import _config_cmd
from kiro_crew.config import bots_missing, config_history, config_put_back
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config import owner_marks
from kiro_crew.config.loader import KiroCrewConfig, config_path, update_config_locked
from kiro_crew.dashboard.handlers import config_pending
from kiro_crew.notifications import config_loss_notes

SECRET = "sk-not-a-real-key-0123456789"
_PLAIN = {"deepseek_env": {"DEEPSEEK_API_KEY": SECRET}}


@pytest.fixture(autouse=True)
def quiet_sel():
    with patch("kiro_crew.dashboard.handlers.security._sel") as sel:
        sel.return_value = MagicMock()
        yield sel


def _save(document: dict) -> None:
    update_config_locked(config_path(), mutate=lambda _now: document, allow_bot_loss=True)


def _restore(wanted: str | None = None) -> None:
    _config_cmd(argparse.Namespace(config_action="restore", id=wanted))


# ── the undo of a put back ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "before, after, undo",
    [({}, _PLAIN, False), (_PLAIN, _PLAIN, True), ({}, {}, True)],
    ids=["a new plain key", "the same old key", "no key"],
)
async def test_an_undo_is_offered_only_when_the_writer_takes_it(
    monkeypatch, before, after, undo
) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    state = _State()
    config_path().parent.mkdir(parents=True, exist_ok=True)
    _from_outside(_settings("a", "b", agent=before))
    config_history.keep(config_path().read_bytes())
    bots_missing.started(config_path().read_bytes())
    _from_outside(_settings(agent=after, note="after"))
    _watch()
    card = (await _call(state, "get"))[1]["loss"]
    assert card["can_undo"] is undo
    status, body = await _call(state, "put-back", {"at": card["at"], "over": card["over"]})
    assert (status, body["undo"]) == (200, undo)
    assert set(json.loads(config_path().read_bytes())["agents"]) == {"a", "b"}

    status, body = await _call(state, "undo", {"at": card["at"]})
    assert SECRET not in json.dumps(body)
    if undo:
        assert status == 200 and json.loads(config_path().read_bytes())["note"] == "after"
    else:
        assert (status, body["code"]) == (409, "not_open")


@pytest.mark.asyncio
@pytest.mark.parametrize("times", [1, 3], ids=["once", "at each lookup"])
async def test_the_card_asks_over_a_version_renamed_since_it_was_found(monkeypatch, times) -> None:
    """A save renames the kept version between its lookup and the card's question."""
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    state = _State()
    config_path().parent.mkdir(parents=True, exist_ok=True)
    _from_outside(_settings("a", "b", agent=_PLAIN))
    config_history.keep(config_path().read_bytes())
    bots_missing.started(config_path().read_bytes())
    _from_outside(_settings(agent=_PLAIN, note="after"))
    _watch()
    real, calls = bots_missing.kept_version, []

    def renamed_after(version: str):
        found = real(version)
        calls.append(version)
        if found is not None and len(calls) <= times:
            copy = found[0]
            rename_with_retry(
                copy.path,
                copy.path.with_name(
                    f"{copy.since:%Y%m%dT%H%M%S%fZ}-{4 + len(calls)}us-{version}.json"
                ),
            )
        return found

    monkeypatch.setattr(bots_missing, "kept_version", renamed_after)
    card = (await _call(state, "get"))[1]["loss"]
    assert card["can_undo"] is True
    status, body = await _call(state, "put-back", {"at": card["at"], "over": card["over"]})
    assert (status, body["undo"]) == (200, True)


# ── a bell note whose log write failed ──


class _FullDisk(_State):
    """A log that cannot be written while *full*; *saved* is what a restart would read."""

    full = True

    def __init__(self) -> None:
        super().__init__()
        self.saved: list[dict] = []
        self.stored: list[list[dict]] = []

    def _write(self, rows: list[dict]) -> bool:
        if self.full:
            return False
        self.saved = json.loads(json.dumps(rows))
        self.stored.append(self.saved)
        return True

    async def _rewrite_notifications_async(self) -> bool:  # type: ignore[override]
        return self._write(self._notification_log)

    async def ack_notification(self, ts: str, *, fields: dict | None = None) -> bool:
        # As the coordinator: the whole log is written with the note read, then memory is.
        changed = {**(fields or {}), "acked": True}
        log = self._notification_log
        if not self._write([{**n, **changed} if n["ts"] == ts else n for n in log]):
            return False
        for note in log:
            if note["ts"] == ts:
                note.update(changed)
        return True


def _records(state: _FullDisk) -> list[tuple[str, bool, bool]]:
    key = config_loss_notes.NOTE_KEY
    return [(n[key]["kind"], n[key]["resolved"], bool(n.get("acked"))) for n in state.saved]


async def _synced_with_room(state: _FullDisk) -> None:
    """One sync on the full disk, one with room, and one that then has nothing to write."""
    state.full, state.saved = True, []
    await config_loss_notes.publish(state)
    assert state.saved == []
    state.full = False
    await config_loss_notes.publish(state)
    writes = len(state.stored)
    await config_loss_notes.publish(state)
    assert len(state.stored) == writes


@pytest.mark.asyncio
async def test_a_loss_note_is_written_once_there_is_room() -> None:
    state = _FullDisk()
    _begin("a", "b")
    _from_outside(_settings())
    _watch()
    await _synced_with_room(state)
    assert _records(state) == [("bots", False, False)]

    _from_outside(_settings("a", "b"))
    _watch()
    await _synced_with_room(state)
    assert _records(state) == [("bots", True, True)]


@pytest.mark.asyncio
async def test_a_refused_save_note_is_written_once_there_is_room() -> None:
    state = _FullDisk()
    owner_marks.put(owner_marks.REFUSED_SAVE, "bots")
    await _synced_with_room(state)
    assert _records(state) == [("refused", False, False)]


@pytest.mark.asyncio
async def test_a_sandbox_note_is_written_once_there_is_room(monkeypatch) -> None:
    state = _FullDisk()
    _sandbox(monkeypatch, "off")
    await _synced_with_room(state)
    assert _records(state) == [("sandbox", False, False)]
    _sandbox(monkeypatch, "auto")
    await _synced_with_room(state)
    assert _records(state) == [("sandbox", True, True)]


@pytest.mark.asyncio
async def test_a_sandbox_turned_off_again_is_told_while_the_disk_is_full(monkeypatch) -> None:
    state = _FullDisk()
    for mode in ("off", "auto", "off"):
        _sandbox(monkeypatch, mode)
        await config_loss_notes.publish(state)
    assert len(state._notification_log) == 2
    _sandbox(monkeypatch, "auto")
    state.full = False
    await config_loss_notes.publish(state)
    assert _records(state) == [("sandbox", True, True)] * 2


@pytest.mark.asyncio
async def test_no_stored_log_holds_a_loss_note_resolved_but_unread(monkeypatch) -> None:
    state = _FullDisk()
    state.full = False
    _sandbox(monkeypatch, "off")
    await config_loss_notes.publish(state)
    _sandbox(monkeypatch, "auto")
    # Another note's write, at the moment this one is about to be acknowledged.
    acknowledge = state.ack_notification

    async def beside_another_write(ts: str, **kwargs) -> bool:
        await state._rewrite_notifications_async()
        return await acknowledge(ts, **kwargs)

    monkeypatch.setattr(state, "ack_notification", beside_another_write)
    await config_loss_notes.publish(state)
    key = config_loss_notes.NOTE_KEY
    seen = [(rows[0][key]["resolved"], bool(rows[0].get("acked"))) for rows in state.stored]
    assert (True, False) not in seen and seen[-1] == (True, True)


@pytest.mark.asyncio
async def test_a_held_edit_note_is_written_once_there_is_room() -> None:
    state = _FullDisk()
    pending = [{"leaf": "config.json", "signature": "s1", "changes": []}]
    await config_pending._publish(state, pending)
    assert state.saved == []
    state.full = False
    await config_pending._publish(state, pending)
    assert [note[config_pending.NOTE_KEY]["signature"] for note in state.saved] == ["s1"]
    writes = len(state.stored)
    await config_pending._publish(state, pending)
    assert len(state.stored) == writes


@pytest.mark.asyncio
async def test_a_held_edit_note_whose_write_raises_is_written_again(monkeypatch) -> None:
    state = _FullDisk()
    state.full = False
    pending = [{"leaf": "config.json", "signature": "s1", "changes": []}]
    with monkeypatch.context() as patched:
        patched.setattr(state, "_rewrite_notifications_async", AsyncMock(side_effect=OSError))
        with pytest.raises(OSError):
            await config_pending._publish(state, pending)
    assert state.saved == []
    await config_pending._publish(state, pending)
    assert [note[config_pending.NOTE_KEY]["signature"] for note in state.saved] == ["s1"]


# ── a version removed between the list and the read ──


def _after_the_list(monkeypatch, change) -> None:
    real, lists = config_history.copies, []

    def listed() -> list[config_history.Copy]:
        found = real()
        lists.append(found)
        if len(lists) == 1:
            change(found)
        return found

    monkeypatch.setattr(config_history, "copies", listed)


@pytest.mark.parametrize("which", [0, -1], ids=["the newest", "the oldest"])
def test_a_version_removed_after_the_list_is_not_damaged(monkeypatch, capsys, which) -> None:
    for note in range(3):
        _save(_settings("a", note=note))
    removed = config_history.copies()[which]
    _after_the_list(monkeypatch, lambda found: found[which].path.unlink())
    _restore()
    said = capsys.readouterr()
    assert "damaged" not in said.err and removed.digest not in said.out


def test_a_damaged_version_beside_a_removed_one_is_reported(monkeypatch, capsys) -> None:
    for note in range(3):
        _save(_settings("a", note=note))

    def change(found: list[config_history.Copy]) -> None:
        found[-1].path.unlink()
        found[1].path.write_bytes(b"{")

    _after_the_list(monkeypatch, change)
    _restore()
    assert "1 kept version(s)" in capsys.readouterr().err


# ── the line about a file set aside ──


def test_the_set_aside_line_asks_for_no_copy_of_the_text(tmp_path, caplog) -> None:
    aside = tmp_path / "config.json.replaced"
    aside.write_text(json.dumps(_settings("a", agent=_PLAIN)), encoding="utf-8")
    config_history.SetAside(source=config_path(), kept_at=aside).report()
    assert str(aside) in caplog.text and "`kirocrew config edit`" in caplog.text
    assert "set the settings you want" in caplog.text
    assert "all of its text" not in caplog.text and "paste" not in caplog.text
    assert SECRET not in caplog.text


# ── the same settings from before 0.10 ──


_HELPER = {"kiro_agent": "my-template", "member_id": "id-1"}
_ROWS = {"kirocrew": {}, "helper": _HELPER}


def _written_by(version: str, *, rows: dict = _ROWS, **more: object) -> bytes:
    """A ``config.json`` *version* wrote; ``default_agent=None`` leaves the key out."""
    document = {"agents": rows, "default_agent": "helper", **more}
    if document["default_agent"] is None:
        del document["default_agent"]
    return json.dumps({**document, "meta": {"lastTouchedVersion": version}}).encode()


@pytest.mark.parametrize("by", ["number", "id"])
@pytest.mark.parametrize("kept_again", [False, True], ids=["one copy", "a later copy too"])
def test_a_version_from_before_0_10_brings_its_template(
    monkeypatch, capsys, by, kept_again
) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_history.keep(_written_by("0.9.3"), 1_700_000_000)
    if kept_again:
        config_history.keep(_written_by("0.10.1", note="between"), 1_700_000_100)
        config_history.keep(_written_by("0.10.1"), 1_700_000_200)
    config_path().write_bytes(_written_by("0.10.1"))
    old = config_history.copies()[-1]
    if by == "id":
        _restore(old.digest)
    else:
        number = len(config_history.copies())
        monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
        monkeypatch.setattr("builtins.input", lambda _prompt: str(number))
        _restore()
    assert "already in effect" not in capsys.readouterr().out
    assert json.loads(config_path().read_bytes())["meta"]["lastTouchedVersion"] == "0.9.3"
    assert KiroCrewConfig.load().agent.default_agent == "my-template"
    assert json.loads(config_path().read_bytes())["agent"]["default_agent"] == "my-template"


def test_the_version_in_effect_is_still_said_to_be(monkeypatch, capsys) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_history.keep(_written_by("0.10.0"), 1_700_000_000)
    config_path().write_bytes(_written_by("0.10.1"))
    was = config_path().read_bytes()
    _restore(config_history.copies()[0].digest)
    assert "already in effect" in capsys.readouterr().out
    assert config_path().read_bytes() == was


def _before_0_10_put_back(monkeypatch, capsys, **shape: object) -> tuple[str, str]:
    """A file from before 0.10 put back over the same settings from 0.10.1: its id and output.

    *shape* goes to every :func:`_written_by` call.
    """
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_history.keep(_written_by("0.9.3", **shape), 1_700_000_000)
    config_history.keep(_written_by("0.10.1", note="between", **shape), 1_700_000_100)
    config_history.keep(_written_by("0.10.1", **shape), 1_700_000_200)
    config_path().write_bytes(_written_by("0.10.1", **shape))
    wanted = config_history.copies()[0].digest
    capsys.readouterr()
    _restore(wanted)
    return wanted, capsys.readouterr().out


def _stamp() -> str:
    return json.loads(config_path().read_bytes())["meta"]["lastTouchedVersion"]


def test_a_later_copy_of_the_same_id_ends_the_template_again(monkeypatch, capsys) -> None:
    wanted, _ = _before_0_10_put_back(monkeypatch, capsys)
    assert _stamp() == "0.9.3"
    _restore(wanted)
    said = capsys.readouterr().out
    assert "already in effect" not in said and _stamp() == "0.10.1"
    assert KiroCrewConfig.load().agent.default_agent != "my-template"
    # The way back it offers brings the template again.
    assert "Chats without a Bot no longer use the default Bot's template." in said
    assert _undo(said) == "my-template"
    assert KiroCrewConfig.load().agent.default_agent == "my-template"


def _undo(said: str) -> str:
    """Run the template undo *said* prints; the value it sets."""
    command = "To undo this: kirocrew config set "
    line = next(line for line in said.splitlines() if command in line)
    key, value = shlex.split(line.split(command)[1])
    _config_cmd(argparse.Namespace(config_action="set", key=key, value=value))
    return value


def test_the_list_marks_the_copy_that_is_in_effect(monkeypatch, capsys) -> None:
    _before_0_10_put_back(monkeypatch, capsys)
    _restore()
    marked = [line for line in capsys.readouterr().out.splitlines() if "(in effect now)" in line]
    when = {
        copy.since.astimezone().strftime("%Y-%m-%d %H:%M:%S"): b'"0.9.3"' in copy.path.read_bytes()
        for copy in config_history.copies()
    }
    assert len(marked) == 1
    assert [old for at, old in when.items() if at in marked[0]] == [True]


@pytest.mark.parametrize("loaded", [False, True], ids=["before a load", "after a load"])
def test_the_printed_undo_ends_the_template(monkeypatch, capsys, loaded) -> None:
    _, said = _before_0_10_put_back(monkeypatch, capsys)
    line = "To undo this: kirocrew config set agent.default_agent kirocrew"
    assert "Chats without a Bot use the default Bot's template again." in said and line in said
    if loaded:
        assert KiroCrewConfig.load().agent.default_agent == "my-template"
    assert _undo(said) == "kirocrew"
    assert KiroCrewConfig.load().agent.default_agent == "kirocrew"


@pytest.mark.parametrize(
    "posix, name, printed",
    [
        (True, "my template", "config set agent.default_agent 'my template'"),
        (False, "my template", 'config set agent.default_agent "my template"'),
        (False, "my-template", "config set agent.default_agent my-template"),
        (True, "50%$HOME", "config set agent.default_agent '50%$HOME'"),
        (False, "50%$HOME", 'back to "50%$HOME" with `kirocrew config edit`'),
        (False, "café%", 'back to "café%" with `kirocrew config edit`'),
        (True, "１２", "config set agent.default_agent '\"１２\"'"),
        (True, "a\x1b[2Jb", r'back to "a\u001b[2Jb" with `kirocrew config edit`'),
    ],
)
def test_the_printed_undo_is_quoted_for_the_terminal(
    monkeypatch, capsys, posix, name, printed
) -> None:
    """cmd takes no single quotes, and no quotes keep a ``%`` or ``$`` in both its shells."""
    monkeypatch.setattr(cli_config_restore, "IS_POSIX", posix)
    cli_config_restore._print_template_undo(None, name)
    assert printed in capsys.readouterr().out


@pytest.mark.parametrize("name", ["007", "12", "１２", "1.5", "true", "null", "inf"])
def test_the_printed_undo_takes_a_name_that_config_set_reads_as_a_value(
    monkeypatch, capsys, name
) -> None:
    monkeypatch.setattr(cli_config_restore, "IS_POSIX", True)  # Windows prints no command
    rows = {"helper": {**_HELPER, "kiro_agent": name}}
    wanted, _ = _before_0_10_put_back(monkeypatch, capsys, rows=rows)
    assert KiroCrewConfig.load().agent.default_agent == name
    # The later copy of the same id carries no template, so its undo names this one.
    config_path().write_bytes(_written_by("0.9.3", rows=rows))
    _restore(wanted)
    said = capsys.readouterr().out
    assert KiroCrewConfig.load().agent.default_agent != name
    _undo(said)
    assert KiroCrewConfig.load().agent.default_agent == name


def test_on_windows_such_a_name_is_set_in_the_editor(monkeypatch, capsys) -> None:
    """No quoting of a JSON string arrives whole through both of its shells."""
    monkeypatch.setattr(cli_config_restore, "IS_POSIX", False)
    cli_config_restore._print_template_undo(None, "007")
    said = capsys.readouterr().out
    assert 'set agent.default_agent back to "007" with `kirocrew config edit`.' in said


_OTHER = {"kiro_agent": "other template", "member_id": "id-2"}


@pytest.mark.parametrize("loaded", [False, True], ids=["before a load", "after a load"])
@pytest.mark.parametrize("first", ["helper", "other"])
def test_the_same_bots_in_another_order_can_be_undone(monkeypatch, capsys, first, loaded) -> None:
    """Two files from before 0.10 with one id: the load picks the first Bot of each."""
    rows = {"helper": _HELPER, "other": _OTHER}
    in_order = {first: rows[first], **rows}
    reversed_order = dict(reversed(list(in_order.items())))
    now, then = (row["kiro_agent"] for row in in_order.values())
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_history.keep(
        _written_by("0.9.3", rows=reversed_order, default_agent=None), 1_700_000_000
    )
    config_path().write_bytes(_written_by("0.9.3", rows=in_order, default_agent=None))
    _restore(config_history.copies()[0].digest)
    said = capsys.readouterr().out
    assert "already in effect" not in said
    assert "Chats without a Bot use the default Bot's template again." in said
    if loaded:
        assert KiroCrewConfig.load().agent.default_agent == then
    assert _undo(said) == now
    assert KiroCrewConfig.load().agent.default_agent == now


@pytest.mark.parametrize(
    "shape",
    [
        {"rows": {"helper": _HELPER, "kirocrew": {}}, "default_agent": None},
        {"rows": {"helper": _HELPER, "kirocrew": {}}, "default_agent": "gone"},
        {"rows": {"kirocrew": {}, "default": _HELPER}, "default_agent": None},
        {"rows": {"default": None, "helper": _HELPER}, "default_agent": None},
    ],
    ids=[
        "no default Bot",
        "a default Bot that names no row",
        "a row called default",
        "a row called default that is no object",
    ],
)
def test_a_version_whose_default_bot_the_load_picks_brings_its_template(
    monkeypatch, capsys, shape
) -> None:
    _, said = _before_0_10_put_back(monkeypatch, capsys, **shape)
    assert "already in effect" not in said and _stamp() == "0.9.3"
    assert "Chats without a Bot use the default Bot's template again." in said
    assert KiroCrewConfig.load().agent.default_agent == "my-template"


def test_a_default_bot_the_load_drops_brings_no_template(monkeypatch, capsys) -> None:
    shape = {
        "rows": {"default": {"kiro_agent": "my-template", "member_id": "a/b"}},
        "default_agent": "default",
    }
    _, said = _before_0_10_put_back(monkeypatch, capsys, **shape)
    assert "already in effect" in said and "To undo this" not in said
    assert config_path().read_bytes() == _written_by("0.10.1", **shape)
    config_path().write_bytes(_written_by("0.9.3", **shape))
    assert KiroCrewConfig.load().agent.default_agent != "my-template"


@pytest.mark.parametrize(
    "overlay, again",
    [
        ({"agent": {"default_agent": "pinned"}}, False),
        ({"default_agent": "kirocrew"}, False),
        (None, True),
    ],
    ids=[
        "config.local.json sets the template",
        "config.local.json names another default Bot",
        "no config.local.json",
    ],
)
def test_a_template_carry_is_decided_with_config_local_json(
    monkeypatch, capsys, overlay, again
) -> None:
    from kiro_crew.config.loader_locations import config_local_path

    config_path().parent.mkdir(parents=True, exist_ok=True)
    if overlay is not None:
        config_local_path().write_text(json.dumps(overlay), encoding="utf-8")
    _, said = _before_0_10_put_back(monkeypatch, capsys)
    assert ("already in effect" in said) is not again
    assert ("Chats without a Bot use the default Bot's template again." in said) is again
    assert ("To undo this" in said) is again
    assert (config_path().read_bytes() != _written_by("0.10.1")) is again
    assert (KiroCrewConfig.load().agent.default_agent == "my-template") is again


@pytest.mark.parametrize("held", [0, 2], ids=["free", "held for two reads"])
def test_a_config_local_json_that_windows_holds_is_read_again(monkeypatch, capsys, held) -> None:
    """Only that file gives the default Bot its template; a sharing violation is not "none"."""
    from kiro_crew import atomic_write, platform_compat
    from kiro_crew.config import loader_locations

    config_path().parent.mkdir(parents=True, exist_ok=True)
    local = loader_locations.config_local_path()
    local.write_text(json.dumps({"agents": {"helper": _HELPER}}), encoding="utf-8")
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
    real, left = loader_locations.read_endorsed_config_text, [held]

    def read(path, **kwargs):
        if path == local and left[0]:
            left[0] -= 1
            raise PermissionError(13, "The process cannot access the file")
        return real(path, **kwargs)

    # Through the facade, which patches every holder of the name.
    monkeypatch.setattr("kiro_crew.config.loader.read_endorsed_config_text", read)
    bare = {"rows": {"kirocrew": {}, "helper": {"member_id": "id-1"}}}
    brought = config_put_back.template_brought(json.loads(_written_by("0.9.3", **bare)))
    assert brought == "my-template" and left == [0]


# ── a retired default that only one of two equal versions would lose ──


def _loaded_after_a_restore(monkeypatch, *, restored: bytes, over: bytes) -> KiroCrewConfig:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_history.keep(restored, 1_700_000_000)
    config_path().write_bytes(over)
    _restore(config_history.copies()[-1].digest)
    return KiroCrewConfig.load()


_INDEX_OFF = {"memory": {"index": {"mode": "off"}}}


@pytest.mark.parametrize(
    "restored, over, said",
    [("0.16.0", "0.15.2", False), ("0.15.2", "0.16.0", True)],
    ids=["the newer over the older", "the older over the newer"],
)
def test_the_memory_index_stays_off_after_a_restore(
    monkeypatch, capsys, restored, over, said
) -> None:
    config = _loaded_after_a_restore(
        monkeypatch,
        restored=_written_by(restored, **_INDEX_OFF),
        over=_written_by(over, **_INDEX_OFF),
    )
    assert config.memory.index.mode == "off"
    assert ("already in effect" in capsys.readouterr().out) is said


def test_an_older_file_put_back_for_its_template_keeps_the_index_off(monkeypatch) -> None:
    config = _loaded_after_a_restore(
        monkeypatch,
        restored=_written_by("0.9.3", **_INDEX_OFF),
        over=_written_by("0.16.0", **_INDEX_OFF),
    )
    assert (config.agent.default_agent, config.memory.index.mode) == ("my-template", "off")


def test_the_index_still_comes_on_where_neither_file_holds_a_choice(monkeypatch, capsys) -> None:
    config = _loaded_after_a_restore(
        monkeypatch,
        restored=_written_by("0.15.1", **_INDEX_OFF),
        over=_written_by("0.15.2", **_INDEX_OFF),
    )
    assert "already in effect" in capsys.readouterr().out
    assert config.memory.index.mode == "on"


def test_an_unused_api_key_is_still_put_to_use_after_a_restore(monkeypatch) -> None:
    """A false from a release without the key controls was never the owner's: a decision."""
    config = _loaded_after_a_restore(
        monkeypatch,
        restored=_written_by("0.15.2", agent={"kas_api_key_sign_in": False}),
        over=_written_by("0.15.2", agent={"kas_api_key_sign_in": True}),
    )
    assert config.agent.kas_api_key_sign_in is True


def test_an_ordinary_restore_says_nothing_of_the_template(monkeypatch, capsys) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    for note in range(2):
        _save(_settings("a", note=note))
    capsys.readouterr()
    _restore(config_history.copies()[-1].digest)
    said = capsys.readouterr().out
    assert "template" not in said and "To undo this: kirocrew config restore" in said


@pytest.mark.asyncio
async def test_a_refused_save_is_told_after_a_full_disk_and_a_restart() -> None:
    state = _FullDisk()
    owner_marks.put(owner_marks.REFUSED_SAVE, "bots")
    await config_loss_notes.publish(state)
    assert owner_marks.read(owner_marks.REFUSED_SAVE) is not None
    restarted = _FullDisk()
    restarted.full = False
    await config_loss_notes.publish(restarted)
    assert _records(restarted) == [("refused", False, False)]
    assert owner_marks.read(owner_marks.REFUSED_SAVE) is None


@pytest.mark.asyncio
async def test_a_refused_save_mark_goes_once_the_retry_lands() -> None:
    state = _FullDisk()
    owner_marks.put(owner_marks.REFUSED_SAVE, "bots")
    await config_loss_notes.publish(state)
    await config_loss_notes.publish(state)
    assert owner_marks.read(owner_marks.REFUSED_SAVE) is not None
    state.full = False
    await config_loss_notes.publish(state)
    assert _records(state) == [("refused", False, False)]
    assert owner_marks.read(owner_marks.REFUSED_SAVE) is None


@pytest.mark.asyncio
async def test_the_sandbox_mark_is_left_once_the_retry_lands(monkeypatch) -> None:
    state = _FullDisk()
    _sandbox(monkeypatch, "off")
    await config_loss_notes.publish(state)
    await config_loss_notes.publish(state)
    assert owner_marks.read(owner_marks.SANDBOX_OFF_TOLD) is None
    state.full = False
    await config_loss_notes.publish(state)
    assert _records(state) == [("sandbox", False, False)]
    assert owner_marks.read(owner_marks.SANDBOX_OFF_TOLD) is not None


@pytest.mark.asyncio
async def test_a_stale_sandbox_note_is_closed_while_it_is_off_again(monkeypatch) -> None:
    state = _FullDisk()
    for mode in ("off", "auto", "off"):
        _sandbox(monkeypatch, mode)
        await config_loss_notes.publish(state)
    state.full = False
    await config_loss_notes.publish(state)
    assert _records(state) == [("sandbox", True, True), ("sandbox", False, False)]


def _told() -> bool:
    return owner_marks.read(owner_marks.SANDBOX_OFF_TOLD) is not None


def _drop_fails(monkeypatch, times: int) -> None:
    """The next *times* removals of a mark fail and leave it, as a removal that cannot write."""
    real, left = owner_marks.drop, [times]

    def drop(name: str) -> bool:
        if left[0]:
            left[0] -= 1
            return False
        return real(name)

    monkeypatch.setattr(owner_marks, "drop", drop)


@pytest.mark.asyncio
async def test_a_restart_over_an_older_open_sandbox_note_rings(monkeypatch) -> None:
    state = _FullDisk()
    state.full = False
    _sandbox(monkeypatch, "off")
    await config_loss_notes.publish(state)
    state.full = True
    for mode in ("auto", "off"):
        _sandbox(monkeypatch, mode)
        await config_loss_notes.publish(state)
    assert not _told() and _records(state) == [("sandbox", False, False)]
    restarted = _restarted(state)
    await config_loss_notes.publish(restarted)
    assert _records(restarted) == [("sandbox", True, True), ("sandbox", False, False)]
    assert _told()


@pytest.mark.asyncio
async def test_a_mark_left_from_the_time_before_does_not_stop_the_note(monkeypatch) -> None:
    state = _FullDisk()
    state.full = False
    _sandbox(monkeypatch, "off")
    await config_loss_notes.publish(state)
    _drop_fails(monkeypatch, 1)
    _sandbox(monkeypatch, "auto")
    await config_loss_notes.publish(state)
    assert _told()
    _sandbox(monkeypatch, "off")
    await config_loss_notes.publish(state)
    assert _records(state) == [("sandbox", True, True), ("sandbox", False, False)]
    assert _told()


@pytest.mark.asyncio
async def test_a_left_mark_goes_while_the_new_note_is_not_saved(monkeypatch) -> None:
    state = _FullDisk()
    state.full = False
    _sandbox(monkeypatch, "off")
    await config_loss_notes.publish(state)
    _drop_fails(monkeypatch, 2)
    _sandbox(monkeypatch, "auto")
    await config_loss_notes.publish(state)
    state.full = True
    _sandbox(monkeypatch, "off")
    await config_loss_notes.publish(state)
    assert len(config_loss_notes._open(state, "sandbox")) == 1 and _told()
    await config_loss_notes.publish(state)
    assert not _told()
    state.full = False
    await config_loss_notes.publish(state)
    assert _records(state) == [("sandbox", True, True), ("sandbox", False, False)]
    assert _told()


@pytest.mark.asyncio
async def test_a_log_rewrite_that_raises_is_written_again(monkeypatch) -> None:
    state = _FullDisk()
    state.full = False
    write, calls = state._rewrite_notifications_async, [0]

    async def raising_once() -> bool:
        calls[0] += 1
        if calls[0] == 1:
            raise OSError("disk")
        return await write()

    monkeypatch.setattr(state, "_rewrite_notifications_async", raising_once)
    _sandbox(monkeypatch, "off")
    await config_loss_notes.publish(state)
    assert state.saved == [] and not _told()
    await config_loss_notes.publish(state)
    assert _records(state) == [("sandbox", False, False)] and _told()


# ── the sandbox mark, state by state ──
#
# Each setup leaves a state whose next sync is the one the row is about. "Another note" is a
# refused save whose log write fails, so its note is the one not saved.


def _restarted(state: _FullDisk) -> _FullDisk:
    """A new process over what *state* left in the log, with room to write."""
    restarted = _FullDisk()
    # Older than any note to come, as after a real restart: Windows' clock can stand still here,
    # and a note is known by its stamp.
    restarted._notification_log.extend(
        {**json.loads(json.dumps(note)), "ts": f"2026-01-01T00:00:{second:02}+00:00"}
        for second, note in enumerate(state.saved)
    )
    restarted.full = False
    return restarted


def _sandbox_notes(state: _FullDisk) -> int:
    return len(config_loss_notes._notes(state, "sandbox"))


async def _told_once(monkeypatch, *, room: bool = True) -> _FullDisk:
    state = _FullDisk()
    state.full = not room
    _sandbox(monkeypatch, "off")
    await config_loss_notes.publish(state)
    return state


async def _on_after_off(monkeypatch) -> _FullDisk:
    state = await _told_once(monkeypatch)
    _sandbox(monkeypatch, "auto")
    return state


async def _seen_on_with_a_stale_mark(monkeypatch) -> _FullDisk:
    state = _FullDisk()
    _sandbox(monkeypatch, "auto")
    await config_loss_notes.publish(state)
    owner_marks.put(owner_marks.SANDBOX_OFF_TOLD, "told")
    _sandbox(monkeypatch, "off")
    return state


async def _restart_over_a_saved_note(monkeypatch) -> _FullDisk:
    return _restarted(await _told_once(monkeypatch))


async def _restart_over_an_unsaved_note(monkeypatch) -> _FullDisk:
    return _restarted(await _told_once(monkeypatch, room=False))


async def _unsaved_note_with_a_stale_mark(monkeypatch) -> _FullDisk:
    state = await _told_once(monkeypatch)
    _drop_fails(monkeypatch, 2)
    _sandbox(monkeypatch, "auto")
    await config_loss_notes.publish(state)
    state.full = True
    _sandbox(monkeypatch, "off")
    await config_loss_notes.publish(state)
    assert _told()
    return state


async def _unsaved_note(monkeypatch) -> _FullDisk:
    state = _FullDisk()
    _sandbox(monkeypatch, "off")
    return state


async def _first_sync_with_room(monkeypatch) -> _FullDisk:
    state = _FullDisk()
    state.full = False
    _sandbox(monkeypatch, "off")
    return state


async def _another_note_unsaved(monkeypatch) -> _FullDisk:
    state = await _told_once(monkeypatch)
    assert _told()
    state.full = True
    owner_marks.put(owner_marks.REFUSED_SAVE, "bots")
    return state


async def _another_note_unsaved_and_no_mark(monkeypatch) -> _FullDisk:
    real, left = owner_marks.put, [1]

    def put(name: str, word: str) -> bool:
        if name == owner_marks.SANDBOX_OFF_TOLD and left[0]:
            left[0] -= 1
            return False
        return real(name, word)

    monkeypatch.setattr(owner_marks, "put", put)
    state = await _told_once(monkeypatch)
    assert not _told() and _records(state) == [("sandbox", False, False)]
    state.full = True
    owner_marks.put(owner_marks.REFUSED_SAVE, "bots")
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "setup, marked, rang, rings_after_restart",
    [
        pytest.param(_on_after_off, False, False, None, id="on: the mark goes"),
        pytest.param(
            _seen_on_with_a_stale_mark,
            False,
            True,
            None,
            id="off after this process saw it on, stale mark: it goes and the note rings",
        ),
        pytest.param(
            _restart_over_a_saved_note,
            True,
            False,
            None,
            id="off after a restart, note saved, mark: silent",
        ),
        pytest.param(
            _restart_over_an_unsaved_note,
            True,
            True,
            None,
            id="off after a restart, note not saved, no mark: rings again",
        ),
        pytest.param(
            _unsaved_note_with_a_stale_mark,
            False,
            False,
            None,
            id="off, note not saved, stale mark: it goes",
        ),
        pytest.param(_unsaved_note, False, True, None, id="off, note not saved: no mark yet"),
        pytest.param(
            _first_sync_with_room, True, True, None, id="off, note saved: the mark is written"
        ),
        pytest.param(
            _another_note_unsaved,
            True,
            False,
            False,
            id="off, note saved, another note not saved, mark: it stays",
        ),
        pytest.param(
            _another_note_unsaved_and_no_mark,
            True,
            False,
            False,
            id="off, note saved, another note not saved, no mark: it is written",
        ),
    ],
)
async def test_the_sandbox_mark(monkeypatch, setup, marked, rang, rings_after_restart) -> None:
    state = await setup(monkeypatch)
    before = _sandbox_notes(state)
    await config_loss_notes.publish(state)
    assert _told() is marked
    assert (_sandbox_notes(state) > before) is rang
    if rings_after_restart is not None:
        restarted = _restarted(state)
        before = _sandbox_notes(restarted)
        await config_loss_notes.publish(restarted)
        assert (_sandbox_notes(restarted) > before) is rings_after_restart


# ── the refused-save mark ──


def _refusals(state: _FullDisk) -> int:
    return len(config_loss_notes._notes(state, "refused"))


async def _refusal_saved_then_another_unsaved(monkeypatch) -> _FullDisk:
    """Told and saved; then the sandbox note is not saved, and a second refused save comes."""
    state = _FullDisk()
    state.full = False
    owner_marks.put(owner_marks.REFUSED_SAVE, "bots")
    await config_loss_notes.publish(state)
    state.full = True
    _sandbox(monkeypatch, "off")
    await config_loss_notes.publish(state)
    owner_marks.put(owner_marks.REFUSED_SAVE, "bots")
    await config_loss_notes.publish(state)
    return state


async def _refusal_unsaved(monkeypatch) -> _FullDisk:
    state = _FullDisk()
    owner_marks.put(owner_marks.REFUSED_SAVE, "bots")
    await config_loss_notes.publish(state)
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "setup, marked, rings_after_restart",
    [
        pytest.param(
            _refusal_saved_then_another_unsaved,
            False,
            False,
            id="note saved, another note not saved: the mark goes",
        ),
        pytest.param(_refusal_unsaved, True, True, id="note not saved: the mark stays"),
    ],
)
async def test_the_refused_save_mark(monkeypatch, setup, marked, rings_after_restart) -> None:
    state = await setup(monkeypatch)
    assert (owner_marks.read(owner_marks.REFUSED_SAVE) is not None) is marked
    restarted = _restarted(state)
    before = _refusals(restarted)
    await config_loss_notes.publish(restarted)
    assert (_refusals(restarted) > before) is rings_after_restart

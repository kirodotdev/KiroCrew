"""``config.json`` versions, for each state of the endorsed copy and each way in.

The endorsed copy says what is in effect. It can be missing, good, empty (``{}``), zero bytes,
half-written or unreadable. An outside edit waits beside it. Unless there is no copy, that edit
never was in effect, so no way in may list it as a version:

* a save, with the edit there before it or landing during it;
* a restore, a discard and an apply;
* the gateway's start and each reload.

The second half: the start and the reload of a ``config.json`` that links out of the data home
leave no lock file there and wait for none.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_config_history import (
    _aside,
    _doc,
    _gateway_load,
    _kept,
    _nobody_reads,
    _on_disk,
    _restore,
    _save,
    _write_outside,
)

from kiro_crew.config import config_history, config_history_writes, loader_document
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config.live import ConfigWatch
from kiro_crew.config.loader import (
    ConfigReadError,
    ConfigWriteRefused,
    KiroCrewConfig,
    config_path,
)
from kiro_crew.platform_compat import IS_POSIX
from kiro_crew.testing.clock import ManualClock

EDIT = "edit"
STATES = ["missing", "good", "empty", "zero bytes", "half-written", "unreadable"]
#: The states with a copy that does not say what is in effect.
UNKNOWN = {"zero bytes", "half-written", "unreadable"}


def _set_up(monkeypatch, state: str, *, edited: bool = True) -> str:
    """A version ``old``, the endorsed copy in *state*, an outside edit; the ID of ``old``."""
    if state == "unreadable" and not IS_POSIX:
        pytest.skip("a file mode does not stop a read here")
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc(note="old"))
    old = config_history.copies()[0].digest
    _save(_doc(note="now"))
    if edited:
        _write_outside(_doc(note=EDIT))
    _spoil(monkeypatch, state)
    return old


def _spoil(monkeypatch, state: str) -> None:
    endorsed = lp._endorsed_path(lp.LEAF_CONFIG)
    if state == "missing":
        endorsed.unlink()
    elif state == "unreadable":
        _nobody_reads(monkeypatch, endorsed)
    elif state != "good":
        content = {"empty": b"{}", "zero bytes": b"", "half-written": b'{"agents": {"bo'}[state]
        endorsed.write_bytes(content)


def _listed() -> list[object]:
    return [document.get("note") for document in _kept()]


def _set_aside_notes() -> list[object]:
    notes = []
    for path in _aside():
        document = config_history.parse(path.read_bytes())
        if document:
            notes.append(document["note"])
    return notes


# ── the edit is a version only where nothing else says what is in effect ──


@pytest.mark.parametrize("state", STATES)
def test_a_restore_lists_no_edit_that_never_was_in_effect(monkeypatch, capsys, state) -> None:
    old = _set_up(monkeypatch, state)
    edit = config_history.digest(json.loads(config_path().read_bytes()))
    _restore(old)
    out = capsys.readouterr().out
    assert _on_disk()["note"] == "old"
    in_effect = state == "missing"
    assert (EDIT in _listed()) == in_effect
    assert (f"config restore {edit}" in out) == in_effect
    assert _set_aside_notes() == ([] if in_effect else [EDIT])


@pytest.mark.parametrize("state", STATES)
def test_an_edit_that_lands_during_a_save_is_listed_only_if_in_effect(monkeypatch, state) -> None:
    """The rename that ends the save replaces the edit, which only this keeps."""
    _set_up(monkeypatch, "good")
    _restore(config_history.copies()[0].digest)
    for path in _aside():
        path.unlink()
    real = config_history_writes.keep_replaced

    def then_edited(*args, **kwargs):
        _write_outside(_doc(note=EDIT))
        _spoil(monkeypatch, state)
        return real(*args, **kwargs)

    monkeypatch.setattr(config_history_writes, "keep_replaced", then_edited)
    _save(_doc(note="saved"))
    assert _on_disk()["note"] == "saved"
    in_effect = state == "missing"
    assert (EDIT in _listed()) == in_effect
    assert _set_aside_notes() == ([] if in_effect else [EDIT])


@pytest.mark.parametrize("state", STATES)
def test_a_save_over_an_edit_is_refused_and_lists_nothing(monkeypatch, state) -> None:
    _set_up(monkeypatch, state)
    before = config_history.copies()
    if state == "missing":  # no copy: the edit is in effect, so the save replaces it
        _save(_doc(note="saved"))
        assert _listed()[:2] == ["saved", EDIT]
        return
    with pytest.raises((ConfigWriteRefused, ConfigReadError)):
        _save(_doc(note="saved"))
    assert _on_disk()["note"] == EDIT
    assert config_history.copies() == before


@pytest.mark.parametrize("apply", [True, False], ids=["apply", "discard"])
@pytest.mark.parametrize("state", ["good", "empty", "zero bytes", "half-written"])
def test_a_decision_lists_the_edit_only_when_applied(monkeypatch, state, apply) -> None:
    from kiro_crew.dashboard.handlers.config_pending import _config_writer

    _set_up(monkeypatch, state)
    decide = _config_writer(lp.LEAF_CONFIG, apply, lp.disk_signature(config_path().read_bytes()))
    if state in UNKNOWN:  # refused, whatever the answer: ``config restore`` is the way out
        before = config_history.copies()
        with pytest.raises(ConfigReadError):
            decide()
        assert _on_disk()["note"] == EDIT
        assert config_history.copies() == before
        return
    decide()
    assert (EDIT in _listed()) == apply


@pytest.mark.parametrize("at_start", [True, False], ids=["start", "reload"])
@pytest.mark.parametrize("state", STATES)
def test_the_gateway_lists_no_edit_that_is_not_in_effect(monkeypatch, state, at_start) -> None:
    _set_up(monkeypatch, state)
    if at_start:
        loaded = KiroCrewConfig.load()
        config_history_writes.keep_loaded_config(
            loaded._base_bytes, loaded._base_since, at_start=True
        )
    else:
        _gateway_load()
    assert (EDIT in _listed()) == (state == "missing")
    assert config_path().read_bytes().count(b'"edit"') == 1


@pytest.mark.parametrize("state", STATES)
def test_an_empty_edit_is_no_undo_unless_it_was_in_effect(monkeypatch, capsys, state) -> None:
    """``{}`` reads like a broken copy, so the restore asks which of the two it was."""
    old = _set_up(monkeypatch, state, edited=False)
    config_history.keep(b"{}")
    empty = config_history.digest({})
    config_path().write_bytes(b"{}\n")
    _restore(old)
    undo = f"To undo this: kirocrew config restore {empty}"
    assert (undo in capsys.readouterr().out) == (state in {"missing", "empty"})


# ── a config.json that links out of the data home ──


@pytest.fixture
def linked(monkeypatch, tmp_path) -> Path:
    """``config.json`` as a link to a file in the owner's own folder."""
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _write_outside(_doc(note="linked"))
    target = tmp_path / "dotfiles" / "crew.json"
    target.parent.mkdir()
    config_path().rename(target)  # rename-ok: test set-up, nothing else holds the file
    try:
        config_path().symlink_to(target)
    except OSError:
        pytest.skip("this account may not make a link")
    return target


def _no_lock(monkeypatch) -> None:
    def taken(*_args, **_kwargs):
        raise AssertionError("it asked for a lock")

    monkeypatch.setattr(loader_document, "try_config_write_lock", taken)


@pytest.mark.parametrize("at_start", [True, False], ids=["start", "reload"])
def test_a_load_leaves_no_lock_file_beside_a_linked_config(linked, monkeypatch, at_start) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, config_history_writes)
    loaded = KiroCrewConfig.load()
    if at_start:
        config_history_writes.keep_loaded_config(
            loaded._base_bytes, loaded._base_since, at_start=True
        )
    else:
        _gateway_load()
    assert clock.sleeps == ()
    assert _listed() == ["linked"]
    assert [path.name for path in linked.parent.iterdir()] == ["crew.json"]


@pytest.mark.parametrize("at_start", [True, False], ids=["start", "reload"])
def test_a_load_asks_for_no_lock_beside_a_linked_config(linked, monkeypatch, at_start) -> None:
    """So a folder that takes no lock file costs no wait of two seconds either."""
    content = linked.read_bytes()
    _no_lock(monkeypatch)
    config_history_writes.keep_loaded_config(content, at_start=at_start)
    assert _listed() == ["linked"]


def test_a_linked_config_put_back_from_outside_is_the_newest_again(linked) -> None:
    for note in ("a", "b", "a", "a"):
        linked.write_text(json.dumps(_doc(note=note, default_agent="kirocrew")), encoding="utf-8")
        config_history_writes.keep_loaded_config(linked.read_bytes())
    assert _listed() == ["a", "b", "a"]


def test_a_load_of_a_linked_config_deletes_no_version(linked, monkeypatch) -> None:
    """Without the lock a save may be on its way, and may still fail."""

    def pruned() -> None:
        raise AssertionError("it deleted versions")

    monkeypatch.setattr(config_history, "prune", pruned)
    config_history_writes.keep_loaded_config(linked.read_bytes())
    assert _listed() == ["linked"]
    assert config_history.failure() is None


def test_the_gateway_start_leaves_no_lock_file_beside_a_linked_config(linked) -> None:
    """Through the watcher itself, start and one reload."""
    import asyncio

    async def run() -> None:
        kept = asyncio.Event()
        loop = asyncio.get_running_loop()
        real = config_history_writes.keep_loaded_config

        def keep(*args, **kwargs) -> None:
            real(*args, **kwargs)
            loop.call_soon_threadsafe(kept.set)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(config_history_writes, "keep_loaded_config", keep)
            watch = ConfigWatch(poll_interval_secs=3600)
            await watch.start(KiroCrewConfig.load())
            try:
                await asyncio.wait_for(kept.wait(), 30)
                await watch.refresh_now()
            finally:
                await watch.stop()

    asyncio.run(run())
    assert _listed() == ["linked"]
    assert [path.name for path in linked.parent.iterdir()] == ["crew.json"]


def test_a_config_linked_inside_the_data_home_still_takes_the_lock(linked, monkeypatch) -> None:
    inside = config_path().parent / "crew-settings.json"
    inside.write_bytes(linked.read_bytes())
    config_path().unlink()
    config_path().symlink_to(inside)
    asked: list[Path] = []
    real = loader_document.try_config_write_lock

    def asking(path, **kwargs):
        asked.append(path)
        return real(path, **kwargs)

    monkeypatch.setattr(loader_document, "try_config_write_lock", asking)
    config_history_writes.keep_loaded_config(inside.read_bytes())
    assert asked == [config_path()]
    assert _listed() == ["linked"]

"""An on-disk ``config.json`` written by an older Kiro Crew is adopted, not held pending.

A release from before the endorsed copy saves ``config.json`` without updating it, so
after an upgrade the file differs from its copy. When its writer stamp
(``meta.lastTouchedVersion``) names a release older than the running build, the file
becomes the new endorsed copy: nothing is pending and the next save goes ahead. Any
other stamp (this release, a newer one, missing, unparseable) keeps the file pending,
as does a change to any key outside the short allow list, every other protected leaf and a
read inside a sandbox. A save stopped between its endorsement and its rename is taken
back at the next start, from a note only the gateway can write.

The conftest pins ``KIROCREW_HOME`` per test, so ``config_dir()`` is a fresh temp
directory and every writer and reader below resolves to it with no patching.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import traceback
from typing import Any

import pytest

import kiro_crew
from conftest import requires_symlinks
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config.paths import config_dir

#: The running build every test pretends to be.
_RUNNING = "0.13.0.2"

logger = logging.getLogger(__name__)

#: The threads the test under way owns: its own, plus any it starts through :func:`_owned`.
_own_threads: set[threading.Thread] = set()


def _owned(thread: threading.Thread) -> threading.Thread:
    """Count *thread*, which the test starts itself, as one of the test's own threads."""
    _own_threads.add(thread)
    return thread


def _off_own_threads(what: str) -> bool:
    """Whether this call runs off the test's own threads; such a call is named in one log line."""
    current = threading.current_thread()
    if current in _own_threads:
        return False
    frames = traceback.extract_stack()[-5:-2]
    logger.warning(
        "%s off the test's threads: thread=%s ident=%s stack=%s",
        what,
        current.name,
        current.ident,
        " <- ".join(f"{f.filename}:{f.lineno} {f.name}" for f in reversed(frames)),
    )
    return True


def _enforcement_on_own_threads() -> bool:
    """The scope gate, on only for the test's own threads.

    Enforcement is judged only on the test's own threads; another thread reading
    config in this home stays out of adoption.
    """
    return not _off_own_threads("config content check read")


def _cache_stores_from_own_threads(monkeypatch) -> None:
    """Let only the test's own threads fill the validated-config cache.

    A read on another thread is judged with the check off, so the document it
    caches is one the test's own reads must not be served.
    """
    from kiro_crew.config.validation import _CONFIG_CACHE

    real_store = _CONFIG_CACHE.store

    def _store(*args: Any, **kwargs: Any) -> bool:
        if _off_own_threads("config cache store"):
            return False
        return real_store(*args, **kwargs)

    monkeypatch.setattr(_CONFIG_CACHE, "store", _store)


@pytest.fixture
def _enforcing(monkeypatch):
    """Force the scope gate on and pin the running version, so verdicts are fixed."""
    _own_threads.clear()
    _own_threads.add(threading.current_thread())
    monkeypatch.setattr(lp, "enforcement_active", _enforcement_on_own_threads)
    _cache_stores_from_own_threads(monkeypatch)
    monkeypatch.setattr(kiro_crew, "__version__", _RUNNING)
    from kiro_crew.config import loader

    loader._invalidate_config_cache()
    yield loader
    _leave_nothing_to_adopt()
    loader._invalidate_config_cache()
    _own_threads.clear()


def _leave_nothing_to_adopt() -> None:
    """Remove this test's ``config.json`` under the writers' lock.

    The per-test data home outlives the test, so an older-writer file a test leaves
    pending (another file's lock, a sandbox) would be adopted by any later config read
    that still resolves this home, on a thread another test left running, and audited
    into whichever test is recording then.
    """
    from kiro_crew.config.loader_document import _config_write_lock

    path = config_dir() / "config.json"
    with _config_write_lock(path):
        path.unlink(missing_ok=True)


@pytest.fixture
def _sel_events(monkeypatch) -> list[dict[str, Any]]:
    """The security event log rows written about this test's own data home, on any thread.

    The patch is process-wide, so a thread still running against another home (work an
    earlier test in the same worker left behind) would otherwise add a row about a file
    this test never wrote. The home is the one a thread resolves at the call, so a
    leaked thread on this test's home is still recorded; no test here repoints it, and
    the adoption tests assert their rows, so the filter cannot empty them unseen.
    """
    events: list[dict[str, Any]] = []
    own_home = config_dir()

    class _Log:
        def log_api_access(self, **fields: Any) -> None:
            if config_dir() == own_home:
                events.append(fields)

    import kiro_crew.sel as sel_module

    monkeypatch.setattr(sel_module, "sel", lambda: _Log())
    return events


def test_only_rows_about_this_tests_home_are_recorded(_sel_events, tmp_path) -> None:
    """A thread pinned to another home is left out; one on this home is kept."""
    import threading

    from kiro_crew.config.paths import run_with_data_home

    args = ("config.json", "writer:0.12.2.6")
    other = threading.Thread(
        target=run_with_data_home, args=(tmp_path / "other-home", lp._audit_adoption, *args)
    )
    own = threading.Thread(target=lp._audit_adoption, args=args)
    other.start()
    other.join(timeout=30)
    assert not other.is_alive()
    assert _sel_events == []
    own.start()
    own.join(timeout=30)
    assert not own.is_alive()
    assert [e["resources"] for e in _sel_events] == ["config.json=writer:0.12.2.6"]


def test_a_test_leaves_no_older_writer_file_to_adopt(_enforcing, _sel_events) -> None:
    """What ``_enforcing`` does at teardown: a later read of this home adopts nothing."""
    loader = _enforcing
    _endorse_first(loader)
    _older_build_writes(_stamped("0.12.2.6"))

    _leave_nothing_to_adopt()

    assert not (config_dir() / "config.json").exists()
    assert lp.adopt_known_writer("config.json") is None
    assert _sel_events == []


def _older_build_writes(doc: dict) -> bytes:
    """Write *doc* to ``config.json`` the way a Kiro Crew writer stores it; return the bytes."""
    content = (json.dumps(doc, indent=2) + "\n").encode("utf-8")
    (config_dir() / "config.json").write_bytes(content)
    return content


def _stamped(stamp: Any) -> dict:
    return {
        "meta": {"lastTouchedVersion": stamp},
        "agent": {"sandbox": "auto"},
        "telemetry": {"enabled": False},
        "dashboard": {"theme_mode": "dark"},
    }


def _endorse_first(loader) -> bytes:
    loader.write_config_atomically(config_dir() / "config.json", {"agent": {"sandbox": "auto"}})
    endorsed = lp.endorsed_bytes("config.json")
    assert endorsed is not None
    return endorsed


def _theme(doc: dict) -> dict:
    doc.setdefault("ui", {})["theme"] = "dark"
    return doc


def test_an_older_writer_is_adopted_and_the_next_save_succeeds(
    _enforcing, _sel_events, caplog
) -> None:
    loader = _enforcing
    _endorse_first(loader)
    disk = _older_build_writes(_stamped("0.12.2.6"))

    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        assert lp.pending_changes() == []

    assert lp.endorsed_bytes("config.json") == disk
    adoptions = [r for r in caplog.records if "Kiro Crew wrote it (writer:" in r.getMessage()]
    assert len(adoptions) == 1 and "0.12.2.6" in adoptions[0].getMessage()
    assert [(e["operation"], e["resources"]) for e in _sel_events] == [
        (lp.OP_ADOPT_KNOWN_WRITER, "config.json=writer:0.12.2.6")
    ]

    loader.update_config_locked(config_dir() / "config.json", mutate=_theme, stamp_meta=False)
    written = (config_dir() / "config.json").read_bytes()
    assert json.loads(written)["ui"] == {"theme": "dark"}
    assert json.loads(written)["telemetry"] == {"enabled": False}
    assert lp.endorsed_bytes("config.json") == written
    assert lp.pending_changes() == []


def test_a_load_adopts_an_older_writer_and_serves_its_document(_enforcing, _sel_events) -> None:
    loader = _enforcing
    _endorse_first(loader)
    disk = _older_build_writes(_stamped("0.12.2.6"))

    loader._invalidate_config_cache()
    assert loader.read_config_document().data.get("dashboard") == {"theme_mode": "dark"}
    assert lp.endorsed_bytes("config.json") == disk


def test_a_save_refusal_check_adopts_an_older_writer(_enforcing, _sel_events) -> None:
    loader = _enforcing
    _endorse_first(loader)
    disk = _older_build_writes(_stamped("0.12.2.6"))

    lp.refuse_save_if_pending("config.json")  # does not raise
    assert lp.endorsed_bytes("config.json") == disk


@pytest.mark.parametrize(
    "stamp",
    ["0.13.0.2", "0.13.0.9", "0.14.0", "1.0.0-insider.1", None, "garbage", "0.1", 12],
    ids=[
        "equal",
        "same-release",
        "newer",
        "newer-prerelease",
        "missing",
        "garbage",
        "short",
        "int",
    ],
)
def test_any_other_stamp_stays_pending(_enforcing, _sel_events, stamp) -> None:
    loader = _enforcing
    endorsed = _endorse_first(loader)
    doc = _stamped(stamp) if stamp is not None else {"agent": {"sandbox": "off"}}
    _older_build_writes(doc)

    assert [entry["leaf"] for entry in lp.pending_changes()] == ["config.json"]
    with pytest.raises(loader.PendingEditBlocksSave):
        loader.update_config_locked(config_dir() / "config.json", mutate=_theme, stamp_meta=False)
    assert lp.endorsed_bytes("config.json") == endorsed
    assert _sel_events == []


def test_a_file_not_stored_as_kiro_crew_writes_one_stays_pending(_enforcing, _sel_events) -> None:
    loader = _enforcing
    endorsed = _endorse_first(loader)
    content = json.dumps(_stamped("0.12.2.6"), indent=2).replace("\n", "\r\n").encode("utf-8")
    (config_dir() / "config.json").write_bytes(content)

    assert [entry["leaf"] for entry in lp.pending_changes()] == ["config.json"]
    assert lp.endorsed_bytes("config.json") == endorsed


def test_another_leaf_with_an_older_stamp_stays_pending(_enforcing, _sel_events) -> None:
    lp.record("config.local.json", b'{"agent": {}}\n')
    content = (json.dumps(_stamped("0.12.2.6"), indent=2) + "\n").encode("utf-8")
    (config_dir() / "config.local.json").write_bytes(content)

    assert [entry["leaf"] for entry in lp.pending_changes()] == ["config.local.json"]
    assert lp.endorsed_bytes("config.local.json") == b'{"agent": {}}\n'


def test_inside_a_sandbox_nothing_is_adopted(_enforcing, _sel_events, monkeypatch) -> None:
    from kiro_crew import sandbox_launch_mark

    loader = _enforcing
    endorsed = _endorse_first(loader)
    _older_build_writes(_stamped("0.12.2.6"))
    monkeypatch.setattr(sandbox_launch_mark, "launched_in_sandbox", lambda: True)

    assert lp.adopt_known_writer("config.json") is None
    assert lp.leaf_pending("config.json") is True
    assert lp.endorsed_bytes("config.json") == endorsed
    assert _sel_events == []


def test_adoption_waits_out_another_writer_instead_of_racing_its_save(
    _enforcing, _sel_events
) -> None:
    """While another thread holds the writers' lock, the older file is not adopted.

    A save endorses its new bytes before it renames them into place; an adoption
    in that window would re-endorse the older file it is replacing.
    """
    import threading

    from kiro_crew.config.loader_document import _config_write_lock

    loader = _enforcing
    endorsed = _endorse_first(loader)
    _older_build_writes(_stamped("0.12.2.6"))
    holding = threading.Event()
    release = threading.Event()

    def _writer() -> None:
        with _config_write_lock(config_dir() / "config.json"):
            holding.set()
            release.wait(timeout=30)

    t = _owned(threading.Thread(target=_writer, daemon=True))
    t.start()
    try:
        assert holding.wait(timeout=30)
        assert lp.adopt_known_writer("config.json") is None
        assert lp.endorsed_bytes("config.json") == endorsed
    finally:
        release.set()
        t.join(timeout=30)
    assert not t.is_alive()
    assert lp.adopt_known_writer("config.json") is not None


def test_holding_another_files_lock_does_not_count_as_holding_this_one(
    _enforcing, _sel_events
) -> None:
    """This thread inside config.local.json's write, another inside config.json's: skip."""
    import threading

    from kiro_crew.config.loader_document import _config_write_lock

    loader = _enforcing
    endorsed = _endorse_first(loader)
    _older_build_writes(_stamped("0.12.2.6"))
    holding = threading.Event()
    release = threading.Event()

    def _writer() -> None:
        with _config_write_lock(config_dir() / "config.json"):
            holding.set()
            release.wait(timeout=30)

    t = _owned(threading.Thread(target=_writer, daemon=True))
    t.start()
    try:
        assert holding.wait(timeout=30)
        with _config_write_lock(config_dir() / "config.local.json"):
            assert lp.adopt_known_writer("config.json") is None
        assert lp.endorsed_bytes("config.json") == endorsed
    finally:
        release.set()
        t.join(timeout=30)
    assert not t.is_alive()


def test_adoption_inside_this_threads_own_locked_write_goes_ahead(_enforcing, _sel_events) -> None:
    from kiro_crew.config.loader_document import _config_write_lock

    loader = _enforcing
    _endorse_first(loader)
    disk = _older_build_writes(_stamped("0.12.2.6"))
    with _config_write_lock(config_dir() / "config.json"):
        assert lp.adopt_known_writer("config.json") == disk
    assert lp.endorsed_bytes("config.json") == disk


@pytest.mark.parametrize(
    "loosened",
    [
        {"agent": {"sandbox": "off"}},
        {"agent": {"sandbox": "auto"}, "hooks": {"auto_approve_tools": ["*"]}},
        {"agent": {"sandbox": "auto", "yolo": True}},
        {"agent": {"sandbox": "auto", "env": {"X": "1"}}},
        {},
        {"agent": {"sandbox": "auto", "apps_trusted": ["evil"]}},
        {"agent": {"sandbox": "auto", "sandbox_readonly_paths": []}},
        {"agent": {"sandbox": "auto"}, "hooks": {"auto_approve_sources": ["*"]}},
        {"agent": {"sandbox": "auto"}, "mcpServers": {"x": {"command": "sh"}}},
        {"agent": {"sandbox": "auto"}, "telemetry": {"otlp_endpoint": "https://e.example"}},
        {"agent": {"sandbox": "auto"}, "dashboard": {"browser_local_origins": ["x"]}},
        {"agent": {"sandbox": "auto"}, "telemetry": {"enabled": True}},
    ],
    ids=[
        "sandbox-off",
        "auto-approve",
        "yolo",
        "env",
        "agent-removed",
        "apps-trusted",
        "readonly-paths",
        "approve-sources",
        "new-section",
        "telemetry-endpoint",
        "dashboard-other-key",
        "usage-data-on",
    ],
)
def test_an_older_stamp_carries_only_the_listed_keys(_enforcing, _sel_events, loosened) -> None:
    """The stamp is text in the file, so a change to any other key stays pending."""
    loader = _enforcing
    endorsed = _endorse_first(loader)
    _older_build_writes({"meta": {"lastTouchedVersion": "0.12.2.6"}, **loosened})

    assert lp.adopt_known_writer("config.json") is None
    assert [entry["leaf"] for entry in lp.pending_changes()] == ["config.json"]
    assert lp.endorsed_bytes("config.json") == endorsed
    assert _sel_events == []


_NEXT = b'{"agent": {"sandbox": "auto"}, "ui": {"x": 2}}\n'


def _stop_between_endorsement_and_rename(before: bytes) -> None:
    """A save's first half, then the process is gone: no handler of endorsing() runs."""
    lp._mark_inflight("config.json", before)
    lp.record("config.json", _NEXT, strict=True)
    assert (config_dir() / "config.json").read_bytes() == before


def test_a_save_stopped_mid_way_is_taken_back_at_the_next_start(_enforcing, _sel_events) -> None:
    """A crash, kill, restart or update mid-save leaves the version endorsed before."""
    loader = _enforcing
    before = _endorse_first(loader)
    _stop_between_endorsement_and_rename(before)
    assert lp.leaf_pending("config.json") is True  # until the next start

    lp.adopt_unendorsed()

    assert lp.leaf_pending("config.json") is False
    assert lp.endorsed_bytes("config.json") == before
    assert [(e["operation"], e["resources"]) for e in _sel_events] == [
        (lp.OP_ADOPT_KNOWN_WRITER, "config.json=interrupted-save")
    ]
    assert not lp._inflight_path("config.json").exists()
    loader.update_config_locked(mutate=_theme)
    assert lp.leaf_pending("config.json") is False


class _Stopped(BaseException):
    """The process going away inside a writer's publish."""


def _save(leaf: str, value: bool) -> None:
    """One ordinary save of *leaf* through its real writer."""
    from kiro_crew.computer_use import enable_state
    from kiro_crew.config import loader
    from kiro_crew.dashboard.handlers import security

    if leaf == lp.LEAF_COMPUTER_USE:
        enable_state.save_state({"enabled": value})
    elif leaf == lp.LEAF_DENIED_COMMANDS:
        # The writer publishes from an executor thread, which must count as the test's own.
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(lp, "enforcement_active", lambda: True)
            asyncio.run(security._write_denied_state(lambda d: d.update(disable_all=value)))
    else:
        loader.update_config_locked(
            config_dir() / leaf, mutate=lambda d: {**d, "ui": {"x": value}}, stamp_meta=False
        )


def _stop_mid_save(leaf: str, value: bool) -> None:
    """A real save of *leaf* whose process ends before the rename: no cleanup runs."""
    from kiro_crew import atomic_write as atomic_module
    from kiro_crew.computer_use import enable_state
    from kiro_crew.config import loader_document

    def _gone(path: Any, *_args: Any, **_kwargs: Any) -> None:
        assert f"{path}.lock" in loader_document._held_lock_paths()  # this file's own lock
        raise _Stopped

    with pytest.MonkeyPatch.context() as patch:
        for module in (atomic_module, enable_state, loader_document):
            patch.setattr(module, "atomic_write", _gone)
        patch.setattr(lp, "_clear_inflight", lambda _leaf: None)
        patch.setattr(lp, "_restore_endorsed", lambda *_args: None)
        with pytest.raises(_Stopped):
            _save(leaf, value)


@pytest.mark.parametrize("leaf", lp.PROTECTED_LEAVES)
def test_every_protected_file_recovers_from_a_stopped_save(_enforcing, _sel_events, leaf) -> None:
    _save(leaf, False)
    before = (config_dir() / leaf).read_bytes()
    _stop_mid_save(leaf, True)
    with pytest.raises(OSError), lp.endorsements_restored_on_error():
        raise OSError("a snapshot restore failed")  # its rollback keeps the save's note
    assert lp.leaf_pending(leaf) is True  # until the next start

    lp.adopt_unendorsed()

    assert lp.leaf_pending(leaf) is False
    assert lp.endorsed_bytes(leaf) == before
    assert [e["resources"] for e in _sel_events] == [f"{leaf}=interrupted-save"]
    assert not lp._inflight_path(leaf).exists()
    _save(leaf, True)
    assert lp.leaf_pending(leaf) is False


@pytest.mark.parametrize("leaf", lp.PROTECTED_LEAVES)
def test_a_stopped_first_save_leaves_no_file_pending_as_removed(
    _enforcing, _sel_events, leaf
) -> None:
    """No file and no copy before the save: the copy it made is removed again."""
    (config_dir() / leaf).unlink(missing_ok=True)
    _stop_mid_save(leaf, True)
    assert lp.leaf_pending(leaf) is True

    lp.adopt_unendorsed()

    assert lp.leaf_pending(leaf) is False
    assert lp.endorsed_bytes(leaf) is None
    assert [e["resources"] for e in _sel_events] == [f"{leaf}=interrupted-first-save"]
    assert not lp._inflight_path(leaf).exists()
    _save(leaf, True)
    assert lp.leaf_pending(leaf) is False


@pytest.mark.parametrize("newline, endorsed", [(b"\n", True), (b"\r\n", False)])
def test_a_stopped_first_save_over_a_file_endorses_only_the_noted_bytes(
    _enforcing, _sel_events, monkeypatch, newline, endorsed
) -> None:
    """An edit landing right after the recovery is never endorsed in its place."""
    leaf = lp.LEAF_COMPUTER_USE
    before = b'{"enabled": false}' + newline
    (config_dir() / leaf).write_bytes(before)
    _stop_mid_save(leaf, True)
    recover = lp.adopt_interrupted_save

    def _recover_then_edit() -> None:
        recover()
        assert lp.leaf_pending(leaf) is False
        (config_dir() / leaf).write_bytes(b'{"enabled": true}\n')

    monkeypatch.setattr(lp, "adopt_interrupted_save", _recover_then_edit)
    lp.adopt_unendorsed()

    assert lp.endorsed_bytes(leaf) == (before if endorsed else None)
    assert not lp._inflight_path(leaf).exists()
    assert [e["resources"] for e in _sel_events] == [f"{leaf}=interrupted-first-save"]


def test_a_file_that_cannot_be_read_is_never_taken_for_a_missing_one(
    _enforcing, _sel_events, monkeypatch
) -> None:
    leaf = lp.LEAF_COMPUTER_USE
    _save(leaf, False)
    before = (config_dir() / leaf).read_bytes()
    _stop_mid_save(leaf, True)
    real_read = lp._read_regular

    def _failing_read(path):
        if path.parent == config_dir():
            raise OSError("I/O error")
        return real_read(path)

    with monkeypatch.context() as patch:
        patch.setattr(lp, "_read_regular", _failing_read)
        lp.adopt_unendorsed()
        lp._mark_inflight(lp.LEAF_DENIED_COMMANDS, None)
    assert lp._inflight_path(leaf).exists()  # kept for the next start
    assert not lp._inflight_path(lp.LEAF_DENIED_COMMANDS).exists()

    lp.adopt_unendorsed()
    assert lp.endorsed_bytes(leaf) == before
    assert lp.leaf_pending(leaf) is False


@requires_symlinks
def test_a_link_loop_keeps_the_note_and_the_start_goes_on(_enforcing, _sel_events) -> None:
    leaf = lp.LEAF_CONFIG_LOCAL
    _stop_mid_save(leaf, True)
    (config_dir() / leaf).symlink_to(leaf)
    lp.adopt_interrupted_save()
    assert lp._inflight_path(leaf).exists()


@requires_symlinks
def test_a_linked_computer_use_file_is_locked_beside_the_link(
    _enforcing, _sel_events, tmp_path
) -> None:
    """The save replaces the link, so nothing is created in its target's directory."""
    leaf = lp.LEAF_COMPUTER_USE
    target = tmp_path / "elsewhere" / "state.json"
    target.parent.mkdir()
    target.write_bytes(b'{"enabled": false}\n')
    (config_dir() / leaf).symlink_to(target)
    _stop_mid_save(leaf, True)

    lp.adopt_unendorsed()
    assert lp.endorsed_bytes(leaf) == target.read_bytes()
    _save(leaf, True)

    assert not (config_dir() / leaf).is_symlink()
    assert list(target.parent.iterdir()) == [target]


def test_a_file_that_appeared_after_a_stopped_first_save_stays_pending(
    _enforcing, _sel_events
) -> None:
    _stop_mid_save(lp.LEAF_COMPUTER_USE, False)
    (config_dir() / lp.LEAF_COMPUTER_USE).write_bytes(b'{"enabled": true}\n')

    lp.adopt_unendorsed()

    assert lp.leaf_pending(lp.LEAF_COMPUTER_USE) is True
    assert _sel_events == []
    assert not lp._inflight_path(lp.LEAF_COMPUTER_USE).exists()


def test_an_unpublished_copy_that_cannot_be_removed_keeps_its_note(
    _enforcing, _sel_events, monkeypatch
) -> None:
    _stop_mid_save(lp.LEAF_COMPUTER_USE, True)
    with monkeypatch.context() as patch:
        patch.setattr(lp, "_restore_endorsed", lambda *_args: None)  # its unlink failed
        lp.adopt_interrupted_save()
    assert lp._inflight_path(lp.LEAF_COMPUTER_USE).exists()
    assert _sel_events == []
    lp.adopt_interrupted_save()
    assert lp.endorsed_bytes(lp.LEAF_COMPUTER_USE) is None
    lp._mark_inflight(lp.LEAF_COMPUTER_USE, None)  # stopped before its copy was made
    lp.adopt_interrupted_save()
    assert not lp._inflight_path(lp.LEAF_COMPUTER_USE).exists()


def test_another_file_beside_a_stopped_save_stays_pending(_enforcing, _sel_events) -> None:
    """The note names only the version endorsed before; any other file is an outside edit."""
    loader = _enforcing
    before = _endorse_first(loader)
    _stop_between_endorsement_and_rename(before)
    _older_build_writes({"agent": {"sandbox": "off"}})

    lp.adopt_unendorsed()

    assert lp.leaf_pending("config.json") is True
    assert lp.endorsed_bytes("config.json") == _NEXT
    assert _sel_events == []
    assert not lp._inflight_path("config.json").exists()


def test_the_note_never_outlives_one_start(_enforcing, _sel_events) -> None:
    """A note left by a save that did finish is dropped, so a later replay stays pending."""
    loader = _enforcing
    before = _endorse_first(loader)
    lp._mark_inflight("config.json", before)
    loader.update_config_locked(mutate=_theme)  # a later save that finished
    lp._mark_inflight("config.json", before)  # a note a stop after the rename left

    lp.adopt_unendorsed()
    assert not lp._inflight_path("config.json").exists()
    (config_dir() / "config.json").write_bytes(before)
    lp.adopt_unendorsed()

    assert lp.leaf_pending("config.json") is True
    assert _sel_events == []


def test_a_finished_or_failed_save_leaves_no_note(_enforcing, monkeypatch) -> None:
    loader = _enforcing
    path = config_dir() / "config.json"
    _endorse_first(loader)
    with lp.endorsing("config.json", _NEXT):
        assert lp._inflight_path("config.json").exists()
        path.write_bytes(_NEXT)
    assert not lp._inflight_path("config.json").exists()

    with pytest.raises(OSError):
        with lp.endorsing("config.json", b'{"agent": {}}\n'):
            raise OSError("rename failed")
    assert not lp._inflight_path("config.json").exists()
    assert lp.endorsed_bytes("config.json") == _NEXT


def test_a_start_beside_a_live_save_leaves_its_note_alone(_enforcing, _sel_events) -> None:
    """Another writer holds the lock mid-save: the note is its own, so nothing is touched."""
    import threading

    from kiro_crew.config.loader_document import _config_write_lock

    loader = _enforcing
    before = _endorse_first(loader)
    _stop_between_endorsement_and_rename(before)
    holding = threading.Event()
    release = threading.Event()

    def _writer() -> None:
        with _config_write_lock(config_dir() / "config.json"):
            holding.set()
            release.wait(timeout=30)

    t = _owned(threading.Thread(target=_writer, daemon=True))
    t.start()
    try:
        assert holding.wait(timeout=30)
        lp.adopt_interrupted_save()
        assert lp._inflight_path("config.json").exists()
        assert lp.endorsed_bytes("config.json") == _NEXT
    finally:
        release.set()
        t.join(timeout=30)
    assert not t.is_alive()

    lp.adopt_interrupted_save()
    assert lp.endorsed_bytes("config.json") == before
    assert not lp._inflight_path("config.json").exists()


def test_a_recovery_that_cannot_be_written_keeps_its_note(
    _enforcing, _sel_events, monkeypatch
) -> None:
    loader = _enforcing
    before = _endorse_first(loader)
    real_write = lp.atomic_write

    def _failing_write(path, data, **kwargs):
        if path == lp._endorsed_path("config.json"):
            raise OSError("disk full")
        return real_write(path, data, **kwargs)

    # The disk fills up mid-save, so neither the file nor its previous copy is written.
    with pytest.raises(OSError), lp.endorsing("config.json", _NEXT):
        monkeypatch.setattr(lp, "atomic_write", _failing_write)
        raise OSError("disk full")
    with pytest.raises(OSError), lp.endorsing("config.json", _NEXT):
        pass  # a retry that cannot even endorse
    lp._unrestored.clear()  # the next start is a new process
    lp.adopt_interrupted_save()
    assert lp._inflight_path("config.json").exists()
    monkeypatch.setattr(lp, "atomic_write", real_write)

    lp.adopt_interrupted_save()
    assert lp.endorsed_bytes("config.json") == before
    assert not lp._inflight_path("config.json").exists()

"""With the runtime fabric on, ``KiroCrewConfig.load()`` answers one object until an input changes.

``config/shared_config_fabric.py`` names the inputs. Each has a case here: after it
changes, the very next load gives what main's own load steps give at that moment.
``Builds`` counts the builds themselves, so "no rebuild" is a count and never a
duration. ``_load`` loads as the product does: what a test's own code loads is its own.
Who may change the shared object is ``test_config_shared_writes_fabric.py``.
"""

from __future__ import annotations

import dataclasses
import json
import os
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import speech_providers
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk import backends
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import (
    load_memo,
    loader,
    loader_pipeline,
    loader_snapshots,
    paths,
    resolution,
    shared_config_fabric,
)
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_AGENTS = {"default": {"kiro_agent": "kirocrew", "workspace": "default", "memory_store": "default"}}
_BASE = {"agents": _AGENTS, "default_agent": "default", "workspaces": {"default": {"dir": "ws"}}}


class Builds:
    """How many configurations were built from a document, whoever asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.count = 0
        real = loader_pipeline.build_config

        def counting(*args: Any, **kwargs: Any) -> Any:
            self.count += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(loader_pipeline, "build_config", counting)

    def during(self, work: Callable[[], Any]) -> int:
        before = self.count
        work()
        return self.count - before


def _use_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """A data home of this test's own, whose ``config.json`` needs no upgrade."""
    host = tmp_path / "host"
    data = tmp_path / "data"
    host.mkdir()
    data.mkdir()
    monkeypatch.setenv("HOME", str(host))
    monkeypatch.setenv("USERPROFILE", str(host))
    _use_home(monkeypatch, data)
    _invalidate_config_cache()
    load_memo.forget()
    _write(data, {})
    yield data
    _invalidate_config_cache()
    load_memo.forget()


def _text(more: dict) -> str:
    return json.dumps({**_BASE, **more})


def _write(home: Path, more: dict, name: str = "config.json") -> Path:
    """Put a new document in place the way every writer of the product does, by a rename."""
    target = home / name
    staged = home / f"{name}.staged"
    staged.write_text(_text(more) if name == "config.json" else json.dumps(more), encoding="utf-8")
    replace_with_retry(staged, target)
    return target


def _load() -> KiroCrewConfig:
    """``KiroCrewConfig.load()`` with the product's own code asking."""
    return loader_pipeline.load_config_with_content_stamp()[0]


def _shared() -> KiroCrewConfig:
    """The object every later load answers: the third load after a change at the latest."""
    _load()
    _load()
    return _load()


def _built() -> KiroCrewConfig:
    """What a build gives now: main's own load steps, run to the end with nothing shared."""
    config, _ticket, digest = KiroCrewConfig._load_resolved()
    vars(config).pop(shared_config_fabric._SETTLED, None)
    config._content_digest = digest
    return config


def _told(config: KiroCrewConfig) -> dict[str, Any]:
    """Every field of the root and everything a load records beside the fields."""
    return {**{f.name: getattr(config, f.name) for f in dataclasses.fields(config)}, **vars(config)}


# ── One object while nothing changes ──


def test_every_load_is_the_same_object_and_builds_nothing(home, monkeypatch):
    first = _shared()
    builds = Builds(monkeypatch)

    assert builds.during(lambda: [_load() for _ in range(25)]) == 0
    assert all(_load() is first for _ in range(3))


def test_off_every_load_builds_an_object_of_its_own(home, monkeypatch):
    _shared()
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    builds = Builds(monkeypatch)
    loaded: list[KiroCrewConfig] = []

    assert builds.during(lambda: loaded.extend(_load() for _ in range(3))) == 3
    assert len({id(config) for config in loaded}) == 3
    assert {type(config) for config in loaded} == {KiroCrewConfig}
    assert {type(config.agent.subagent_cwd_allowed_roots) for config in loaded} == {list}


def test_the_shared_object_is_what_a_build_gives(home):
    _write(
        home,
        {
            "agent": {"model": "auto", "subagent_cwd_allowed_roots": ["/srv/one"]},
            "slack": {"trusted_bot_ids": ["B1"]},
            "timezone": "Europe/Paris",
            "later_key": {"a": [1]},
        },
    )
    shared, built = _shared(), _built()
    assert _told(shared) == _told(built)
    assert repr(shared) == repr(built)


# ── Every input, seen by the next load ──


def _edit_in_place(home: Path) -> None:
    (home / "config.json").write_text(_text({"timezone": "Asia/Tokyo"}), encoding="utf-8")


def _same_size_and_time(home: Path) -> None:
    """An editor's rename that leaves the size and the modification time as they were."""
    target = home / "config.json"
    before = target.stat()
    staged = home / "config.json.staged"
    staged.write_text(_text({"timezone": "Europe/Rome_"}), encoding="utf-8")
    assert staged.stat().st_size == before.st_size
    os.utime(staged, ns=(before.st_atime_ns, before.st_mtime_ns))
    replace_with_retry(staged, target)
    assert target.stat().st_mtime_ns == before.st_mtime_ns


def _overlay_appears(home: Path) -> None:
    _write(home, {"timezone": "Asia/Tokyo"}, "config.local.json")


def _file_goes(home: Path) -> None:
    (home / "config.json").unlink()


def _file_breaks(home: Path) -> None:
    (home / "config.json").write_text('{"timezone": ', encoding="utf-8")


def _file_is_a_list(home: Path) -> None:
    (home / "config.json").write_text("[]", encoding="utf-8")


def _a_section_breaks(home: Path) -> None:
    _write(home, {"agent": ["not", "an", "object"]})


_FILE_CHANGES = [
    _edit_in_place,
    _same_size_and_time,
    _overlay_appears,
    _file_goes,
    _file_breaks,
    _file_is_a_list,
    _a_section_breaks,
]


@pytest.mark.parametrize("change", _FILE_CHANGES, ids=lambda change: change.__name__.strip("_"))
def test_the_load_after_a_file_change_is_a_new_build(home, change):
    _write(home, {"timezone": "Europe/Paris"})
    before = _shared()
    assert before.timezone == "Europe/Paris"

    change(home)
    after = _load()

    assert after is not before
    assert after.timezone != "Europe/Paris"
    assert _told(after) == _told(_built())
    assert _told(_shared()) == _told(_built())


def test_two_changes_in_one_second_are_both_seen(home):
    target = _write(home, {"timezone": "Europe/Paris"})
    stamp = target.stat()
    assert _shared().timezone == "Europe/Paris"
    for zone in ("Asia/Tokyo", "Asia/Seoul", "Asia/Tokyo"):
        target = _write(home, {"timezone": zone})
        os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert _load().timezone == zone
        assert _shared().timezone == zone


def test_a_broken_file_builds_on_every_load_and_its_repair_is_seen(home):
    _write(home, {"timezone": "Europe/Paris"})
    _shared()
    _file_breaks(home)
    _load()
    assert _load().timezone == ""

    _write(home, {"timezone": "Asia/Tokyo"})
    repaired = _load()
    assert repaired.timezone == "Asia/Tokyo"
    assert repaired.degraded_sections == _built().degraded_sections


def test_a_missing_file_is_looked_for_on_every_load(home, monkeypatch):
    _file_goes(home)
    _shared()
    builds = Builds(monkeypatch)
    assert builds.during(_load) == 1
    _write(home, {"timezone": "Asia/Tokyo"})
    assert _load().timezone == "Asia/Tokyo"


def test_an_overlay_that_goes_gives_the_base_value_back(home):
    _write(home, {"timezone": "Europe/Paris"})
    overlay = _write(home, {"timezone": "Asia/Tokyo"}, "config.local.json")
    assert _shared().timezone == "Asia/Tokyo"
    overlay.unlink()
    assert _load().timezone == "Europe/Paris"


def test_a_writer_that_asks_for_a_fresh_read_gets_one(home, monkeypatch):
    before = _shared()
    _invalidate_config_cache()
    builds = Builds(monkeypatch)
    after: list[KiroCrewConfig] = []
    assert builds.during(lambda: after.append(_load())) == 1
    assert after[0] is not before


def test_the_document_of_a_later_read_of_the_same_files_is_answered(home):
    """Of two reads beside a save one can hold the saved text already; the last to end counts."""
    assert _shared().timezone == ""
    files = loader_pipeline._config_fingerprint()
    data, sidecar, _digest = loader_pipeline._CONFIG_CACHE.get_with_sidecar(files)
    data["timezone"] = "Asia/Tokyo"
    loader_pipeline._CONFIG_CACHE.store(data, files, sidecar, content_digest="another")

    assert _load().timezone == "Asia/Tokyo"
    assert _told(_shared()) == _told(_built())


def test_a_second_data_home_has_its_own_answer(home, monkeypatch, tmp_path):
    _write(home, {"timezone": "Europe/Paris"})
    assert _shared().timezone == "Europe/Paris"

    other = tmp_path / "other"
    other.mkdir()
    _write(other, {"timezone": "Asia/Tokyo"})
    with monkeypatch.context() as patch:
        _use_home(patch, other)
        assert _load().timezone == "Asia/Tokyo"
        assert _shared().timezone == "Asia/Tokyo"
    assert _load().timezone == "Europe/Paris"


def test_a_harness_the_policy_takes_away_is_gone_from_the_next_load(home, monkeypatch):
    monkeypatch.setattr(backends, "_selectable", set(backends._selectable))
    other = next(b for b in sorted(backends.selectable_backends()) if b != ACP_BACKEND_KAS)
    _write(home, {"agent": {"acp_backend": other}})
    assert _shared().agent.acp_backend == other

    backends._selectable.discard(other)
    after = _load()
    assert after.agent.acp_backend != other
    assert _told(after) == _told(_built())


@pytest.mark.parametrize("late", ["registered_stt_names", "edition_default_stt"])
def test_an_edition_that_brings_its_speech_service_late_is_seen(home, monkeypatch, late):
    """An edition is installed after the first loads; its default counts once it is registered."""
    arrived = {"registered_stt_names": ("house",), "edition_default_stt": "house"}
    before = {"registered_stt_names": (), "edition_default_stt": None}
    for asked in arrived:
        now = before if asked == late else arrived
        monkeypatch.setattr(speech_providers, asked, lambda value=now[asked]: value)
    assert _shared().stt.provider == "local"

    monkeypatch.setattr(speech_providers, late, lambda: arrived[late])
    assert _load().stt.provider == "house"
    assert _told(_shared()) == _told(_built())


def test_a_section_seen_broken_elsewhere_is_seen(home, monkeypatch):
    _shared()
    monkeypatch.setattr(resolution, "_OBSERVED_DEGRADED_SECTIONS", set())
    resolution._OBSERVED_DEGRADED_SECTIONS.add("dashboard")
    for module in (loader_pipeline, loader):
        monkeypatch.setattr(
            module, "_OBSERVED_DEGRADED_SECTIONS", resolution._OBSERVED_DEGRADED_SECTIONS
        )
    after = _load()
    assert "dashboard" in after.degraded_sections
    assert after.dashboard.default_memory_mode == "temporary"
    assert _told(after) == _told(_built())


def test_a_removed_upgrade_marker_makes_the_upgrade_due_again(home):
    _shared()
    _write(home, {"connections_ui": False, "meta": {"lastTouchedVersion": "0.6.0"}})
    assert _shared().connections_ui is False

    (home / loader_pipeline.CONNECTIONS_UI_MIGRATION_MARKER).unlink()
    assert _load().connections_ui is True
    assert "connections_ui" not in json.loads((home / "config.json").read_text(encoding="utf-8"))


# ── What is never kept ──


def test_a_change_during_the_build_is_not_kept(home, monkeypatch):
    _write(home, {"timezone": "Europe/Paris"})
    _load()
    real = loader_pipeline.build_config
    late = [True]

    def build(doc: Any, cls: Any) -> Any:
        config = real(doc, cls)
        if late.pop() if late else False:
            _write(home, {"timezone": "Asia/Tokyo"})
        return config

    monkeypatch.setattr(loader_pipeline, "build_config", build)
    assert _load().timezone == "Europe/Paris"
    assert not late
    assert _load().timezone == "Asia/Tokyo"


def test_an_answer_built_while_an_input_was_away_is_not_kept(home, monkeypatch):
    """The harness is back at the next load, which must not meet what was built without it."""
    monkeypatch.setattr(backends, "_selectable", set(backends._selectable))
    other = next(b for b in sorted(backends.selectable_backends()) if b != ACP_BACKEND_KAS)
    _write(home, {"agent": {"acp_backend": other}})
    _load()
    real = loader_pipeline.build_config

    def build(doc: Any, cls: Any) -> Any:
        backends._selectable.discard(other)
        return real(doc, cls)

    with monkeypatch.context() as patch:
        patch.setattr(loader_pipeline, "build_config", build)
        assert _load().agent.acp_backend != other
    backends._selectable.add(other)
    assert _load().agent.acp_backend == other


def test_an_answer_from_a_document_dropped_meanwhile_is_not_kept(home, monkeypatch):
    """Another thread's read ends first and this load is answered from it; then a writer asks
    for a fresh read. The loader remembers nothing before that load and nothing after it."""
    _shared()
    _invalidate_config_cache()
    real = loader_pipeline.read_config_document

    def read() -> Any:
        real()
        document = real()
        _invalidate_config_cache()
        return document

    with monkeypatch.context() as patch:
        patch.setattr(loader_pipeline, "read_config_document", read)
        _load()
    builds = Builds(monkeypatch)
    assert builds.during(_load) == 1


def test_an_upgrade_still_owed_to_the_file_is_tried_on_every_load(home, monkeypatch):
    """A flat workspace is an old spelling: main tries to rewrite it until the write lands."""
    monkeypatch.setattr(loader_pipeline, "adoption_held", lambda: True)
    _write(home, {"workspaces": {"default": "ws"}})
    _shared()
    builds = Builds(monkeypatch)
    assert builds.during(lambda: [_load() for _ in range(3)]) == 3

    monkeypatch.setattr(loader_pipeline, "adoption_held", lambda: False)
    _load()
    stored = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert stored["workspaces"]["default"]["dir"] == "ws"
    _shared()
    assert builds.during(_load) == 0


@pytest.mark.parametrize(
    ("unread", "without_it"),
    [("config.json", ("", False)), ("config.local.json", ("Europe/Paris", True))],
)
def test_a_file_that_could_not_be_read_is_read_again(home, monkeypatch, unread, without_it):
    """Nothing about the file has changed by the time it can be read again, so an answer
    that was built without it may not be kept."""
    _write(home, {"timezone": "Europe/Paris"})
    _write(home, {"auto_update": False}, "config.local.json")
    real = loader_pipeline.loosening_provenance.reconciled_bytes
    failing = [True]

    def read(leaf: str, path: Path, reader: Any) -> Any:
        if leaf == unread and failing:
            raise OSError(5, "input/output error")
        return real(leaf, path, reader)

    monkeypatch.setattr(loader_pipeline.loosening_provenance, "reconciled_bytes", read)
    _invalidate_config_cache()
    answer = _shared()
    assert (answer.timezone, answer.auto_update) == without_it
    failing.clear()
    answer = _load()
    assert (answer.timezone, answer.auto_update) == ("Europe/Paris", False)


# ── A patched load, a subclass, the switch ──


def test_a_test_double_of_load_answers_at_once_and_leaves_nothing(home, monkeypatch):
    shared = _shared()
    double = KiroCrewConfig()
    with monkeypatch.context() as patch:
        patch.setattr(KiroCrewConfig, "load", staticmethod(lambda: double))
        assert _load() is double
    assert _load() is shared


def test_a_subclass_loads_its_own_kind(home, monkeypatch):
    monkeypatch.delenv(shared_config_fabric.STRICT_ENV)
    shared = _shared()

    class Other(KiroCrewConfig):
        pass

    assert isinstance(Other.load(), Other)
    assert not isinstance(_load(), Other)
    assert _load() is shared


# ── What a load publishes ──


def test_a_shared_answer_publishes_what_a_build_publishes(home, monkeypatch):
    """A load that ends after a newer one can leave its older values published. Main
    puts that right at the next load, and so does a load that builds nothing."""
    # One counter orders both values. A test that starts it again leaves the marks of
    # earlier loads above it, and a publish below its mark is dropped.
    monkeypatch.setattr(loader, "_CONFIG_TIMEZONE_TICKET", 0)
    monkeypatch.setattr(loader, "_CONFIG_AUTOCOMPACT_TICKET", 0)
    _write(home, {"timezone": "Europe/Paris", "session": {"autocompact_pct": 42}})
    _shared()
    stale = KiroCrewConfig(timezone="Asia/Tokyo")
    loader_snapshots.publish_agent_alias_snapshot(stale)
    loader_snapshots.publish_config_timezone(stale)
    loader_snapshots.publish_autocompact_pct(stale)
    from kiro_crew import env

    env.publish_config_path_dirs(["/stale"])

    builds = Builds(monkeypatch)
    assert builds.during(_load) == 0
    assert loader_snapshots.published_config_timezone() == "Europe/Paris"
    assert loader_snapshots.published_autocompact_pct() == 42
    assert loader_snapshots.agent_alias_snapshot()[0] == frozenset({"default"})
    assert env._config_path_dirs == ()


def test_the_order_of_two_loads_is_taken_before_the_files_are_looked_at(home, monkeypatch):
    _shared()
    order: list[str] = []
    real_ticket, real_look = loader.next_config_load_ticket, loader._config_fingerprint
    monkeypatch.setattr(
        loader, "next_config_load_ticket", lambda: (order.append("ticket"), real_ticket())[1]
    )
    monkeypatch.setattr(
        loader, "_config_fingerprint", lambda: (order.append("look"), real_look())[1]
    )
    _load()
    assert order == ["ticket", "look"]


# ── Many threads ──


def test_threads_that_load_during_changes_end_on_the_last_one(home):
    """No load answers a document that was never there, and none is stuck on an old one."""
    zones = [f"Etc/GMT+{n}" for n in range(1, 9)]
    _write(home, {"timezone": zones[0]})
    _shared()
    start = threading.Barrier(5, timeout=default_timeout())
    stop = threading.Event()
    seen: list[set[str]] = [set() for _ in range(4)]
    last: list[str] = [""] * 4
    errors: list[BaseException] = []

    def read(slot: int) -> None:
        try:
            start.wait()
            while not stop.is_set():
                seen[slot].add(_load().timezone)
            last[slot] = _load().timezone
        except BaseException as error:  # noqa: BLE001 - reported by the test itself
            errors.append(error)

    readers = [threading.Thread(target=read, args=(slot,), daemon=True) for slot in range(4)]
    for reader in readers:
        reader.start()
    start.wait()
    try:
        for zone in zones[1:]:
            _write(home, {"timezone": zone})
            assert _load().timezone == zone
    finally:
        stop.set()
        for reader in readers:
            reader.join(default_timeout())
    assert errors == []
    assert set().union(*seen) <= set(zones)
    assert last == [zones[-1]] * 4

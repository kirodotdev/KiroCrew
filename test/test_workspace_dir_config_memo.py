"""``workspace_dir_for`` reads the workspace table from the config memo.

Every member-context build resolves the managed workspace roots, and the root table
calls ``workspace_dir_for`` once per declared workspace, each call rebuilding the
whole settings tree. The table and the default name now come from
``load_memo.memoized``, so a repeat lookup with the config unchanged rebuilds
nothing from ``loader_pipeline.py`` and an edit to the config file reaches the next
lookup. The directory a name resolves to, the fall-through to the base workspace
directory and the log level of that fall-through are unchanged and pinned below.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

import kiro_crew.config.loader as loader_module
from kiro_crew import member_essential_context as mec
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import load_memo, loader_pipeline, paths
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.loader_document import _invalidate_config_cache
from kiro_crew.config.loader_pipeline import default_project_dir, workspace_dir_for

_PIPELINE = str(Path("kiro_crew", "config", "loader_pipeline.py"))
_MEMO = str(Path("kiro_crew", "config", "load_memo.py"))
_LOGGER = "kiro_crew.config.loader"


@pytest.fixture
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    load_memo.forget()
    yield home
    load_memo.forget()


def _write(home: Path, workspaces: dict[str, str], default: str | None = None) -> None:
    """Write the config the way an editor does: stage a file, then rename it over."""
    document: dict = {"workspaces": {name: {"dir": path} for name, path in workspaces.items()}}
    if default is not None:
        document["default_workspace"] = default
    staged = home / "config.json.tmp"
    staged.write_text(json.dumps(document), encoding="utf-8")
    replace_with_retry(staged, home / "config.json")


def _warm(*names: str | None) -> None:
    """Load twice so a normalizing write-back the first read makes is behind us."""
    for _ in range(2):
        for name in names or (None,):
            workspace_dir_for(name)


def _loads_from(monkeypatch: pytest.MonkeyPatch, *files: str) -> list[str]:
    """The calling file of each full config rebuild made by one of *files*.

    The real ``load`` stays bound: the memo answers only for the real loader.
    """
    callers: list[str] = []
    real = KiroCrewConfig._load_resolved.__func__

    def counting(cls):
        frame = sys._getframe(1)
        while frame is not None and frame.f_code.co_name != "load":
            frame = frame.f_back
        caller = frame.f_back.f_code.co_filename if frame and frame.f_back else ""
        if caller.endswith(files):
            callers.append(caller)
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    return callers


def _base(home: Path) -> Path:
    return home / "workspace"


def _fallbacks(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == _LOGGER and "not declared" in r.getMessage()]


def test_repeat_lookups_rebuild_no_config_from_the_pipeline(data_home, monkeypatch):
    _write(data_home, {"alpha": "ws-a", "beta": "ws-b", "gamma": "ws-c"})
    _warm("alpha", "beta", "gamma", "missing")
    callers = _loads_from(monkeypatch, _PIPELINE)
    for _ in range(10):
        for name in ("alpha", "beta", "gamma", "missing", None, ""):
            workspace_dir_for(name)
    assert callers == []


def test_a_burst_of_lookups_after_an_edit_rebuilds_the_config_at_most_twice(data_home, monkeypatch):
    _write(data_home, {"alpha": "ws-a"})
    _warm("alpha")
    _write(data_home, {"alpha": "ws-a", "beta": "ws-b"})
    callers = _loads_from(monkeypatch, _PIPELINE, _MEMO)
    for _ in range(10):
        assert workspace_dir_for("beta") == data_home / "ws-b"
    # One rebuild for the edit, and one more when that first read normalizes the file
    # it read: the rewrite moves the files' fingerprint once.
    assert len(callers) <= 2


def test_one_root_table_makes_no_per_workspace_rebuild_from_the_pipeline(data_home, monkeypatch):
    declared = {f"made-up-{i}": f"ws-{i}" for i in range(5)}
    _write(data_home, declared)
    _warm(*declared)
    mec._managed_root_table()
    callers = _loads_from(monkeypatch, _PIPELINE)
    _roots, workspaces, _resolved = mec._managed_root_table()
    assert callers == []
    assert workspaces == [_base(data_home), *(data_home / path for path in declared.values())]


def test_a_declared_name_resolves_to_its_relative_directory(data_home):
    _write(data_home, {"alpha": "ws-a"})
    assert workspace_dir_for("alpha") == data_home / "ws-a"


def test_a_declared_name_resolves_to_its_absolute_directory(data_home, tmp_path):
    outside = tmp_path / "elsewhere" / "alpha-root"
    _write(data_home, {"alpha": str(outside)})
    assert workspace_dir_for("alpha") == outside


def test_a_declared_name_resolves_to_its_home_relative_directory(data_home, tmp_path, monkeypatch):
    user_home = tmp_path / "user-home"
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("USERPROFILE", str(user_home))
    _write(data_home, {"alpha": "~/alpha-root"})
    assert workspace_dir_for("alpha") == user_home / "alpha-root"


def test_an_unmapped_name_falls_back_to_the_base_directory_and_warns(data_home, tmp_path, caplog):
    default_root = tmp_path / "default-root"
    _write(data_home, {"alpha": str(default_root)}, default="alpha")
    _warm("alpha")
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    caplog.clear()
    assert workspace_dir_for("nowhere") == _base(data_home)
    assert workspace_dir_for("nowhere") != default_root
    records = _fallbacks(caplog)
    assert [r.levelno for r in records] == [logging.WARNING, logging.WARNING]
    assert records[0].args == ("nowhere",)


def test_an_undeclared_default_falls_back_to_the_base_directory_at_debug(
    data_home, tmp_path, caplog
):
    _write(data_home, {"alpha": str(tmp_path / "alpha-root")}, default="ghost")
    _warm()
    assert KiroCrewConfig.load().default_workspace == "ghost"
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    caplog.clear()
    assert workspace_dir_for(None) == _base(data_home)
    assert workspace_dir_for("") == _base(data_home)
    records = _fallbacks(caplog)
    assert [r.levelno for r in records] == [logging.DEBUG, logging.DEBUG]
    assert records[0].args == ("ghost",)


@pytest.mark.parametrize("name", [None, ""])
def test_no_name_resolves_the_configured_default(data_home, name):
    _write(data_home, {"alpha": "ws-a", "beta": "ws-b"}, default="beta")
    assert workspace_dir_for(name) == data_home / "ws-b"


def test_default_project_dir_answers_the_resolved_directory(data_home, tmp_path):
    present = tmp_path / "present-root"
    present.mkdir()
    _write(data_home, {"alpha": str(present), "beta": str(tmp_path / "absent-root")})
    assert default_project_dir("alpha") == str(present.resolve())
    assert default_project_dir("beta") == ""
    assert default_project_dir("nowhere") == ""


def test_a_load_that_raises_resolves_the_base_directory_on_every_call(
    data_home, monkeypatch, caplog
):
    _write(data_home, {"alpha": "ws-a"})
    _warm("alpha")
    real = KiroCrewConfig._load_resolved.__func__
    broken = {"on": True}

    def resolved(cls):
        if broken["on"]:
            raise OSError("config store unreadable")
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(resolved))
    load_memo.forget()
    _invalidate_config_cache()
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    caplog.clear()
    for _ in range(3):
        assert workspace_dir_for("alpha") == _base(data_home)
    failures = [r for r in caplog.records if "could not load config" in r.getMessage()]
    assert [r.levelno for r in failures] == [logging.WARNING] * 3
    broken["on"] = False
    assert workspace_dir_for("alpha") == data_home / "ws-a"


@pytest.mark.parametrize(
    ("edit", "name", "expected"),
    [
        pytest.param(({"alpha": "ws-moved"}, None), "alpha", "ws-moved", id="dir-changed"),
        pytest.param(
            ({"alpha": "ws-a", "beta": "ws-b"}, None), "beta", "ws-b", id="workspace-added"
        ),
        pytest.param(({"beta": "ws-b"}, None), "alpha", "workspace", id="workspace-removed"),
        pytest.param(
            ({"alpha": "ws-a", "beta": "ws-b"}, "beta"), None, "ws-b", id="default-changed"
        ),
    ],
)
def test_an_edited_config_reaches_the_next_lookup(data_home, edit, name, expected):
    _write(data_home, {"alpha": "ws-a"}, default="alpha")
    _warm("alpha", "beta", None)
    assert workspace_dir_for("alpha") == data_home / "ws-a"
    assert workspace_dir_for(None) == data_home / "ws-a"
    workspaces, default = edit
    _write(data_home, workspaces, default=default)
    assert workspace_dir_for(name) == data_home / expected


def test_a_replaced_class_loader_is_asked_on_every_lookup(data_home, monkeypatch):
    _write(data_home, {"alpha": "ws-a"})
    _warm("alpha")
    seen = iter(["ws-first", "ws-second", "ws-third"])

    class _Config:
        default_workspace = "alpha"

        def __init__(self, directory: str) -> None:
            self.workspaces = {"alpha": loader_pipeline.WorkspaceConfig(dir=directory)}

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _Config(next(seen))))
    assert [workspace_dir_for("alpha") for _ in range(3)] == [
        data_home / "ws-first",
        data_home / "ws-second",
        data_home / "ws-third",
    ]


def test_a_rebound_module_name_is_asked_on_every_lookup(data_home, monkeypatch):
    _write(data_home, {"alpha": "ws-a"})
    _warm("alpha")
    seen = iter(["ws-first", "ws-second"])

    class _Stub:
        @classmethod
        def load(cls):
            config = type("_Config", (), {})()
            config.default_workspace = "alpha"
            config.workspaces = {"alpha": loader_pipeline.WorkspaceConfig(dir=next(seen))}
            return config

    monkeypatch.setattr(loader_module, "KiroCrewConfig", _Stub)
    assert loader_pipeline.KiroCrewConfig is _Stub
    assert workspace_dir_for("alpha") == data_home / "ws-first"
    assert workspace_dir_for("alpha") == data_home / "ws-second"


def test_two_loads_never_share_one_workspace_table(data_home):
    _write(data_home, {"alpha": "ws-a"})
    first, second = KiroCrewConfig.load(), KiroCrewConfig.load()
    assert first.workspaces is not second.workspaces
    assert first.workspaces["alpha"] is not second.workspaces["alpha"]

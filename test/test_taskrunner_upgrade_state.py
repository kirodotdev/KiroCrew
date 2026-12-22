"""``taskrunner.enabled``: a new install starts with Task Runner off, an upgraded one keeps it.

The gateway's start stores the switch once in ``config.json`` when the file holds no
bool (``settle_task_runner_default``). The proof of an earlier build is a
``connections_ui`` marker without the field this build adds when it writes one.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

import pytest

from kiro_crew.apps.manager import INSTALLED_META_FILENAME, app_dir
from kiro_crew.config.loader import KiroCrewConfig, config_local_path, config_path
from kiro_crew.config.migration import CONNECTIONS_UI_MIGRATION_MARKER, NEW_HOME_MARKER_FIELD
from kiro_crew.taskrunner_switch import (
    TASK_RUNNER_OFF_MESSAGE,
    settle_task_runner_default,
    task_runner_off,
)

OLD = {"meta": {"lastTouchedVersion": "0.17.3"}, "agent": {"provider": "acp"}}


def _marker():
    return config_path().parent / CONNECTIONS_UI_MIGRATION_MARKER


def _write(data: dict, *, earlier_build: bool) -> None:
    """Write config.json; *earlier_build* leaves the marker an earlier build wrote."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if earlier_build:
        _marker().write_text(json.dumps({"stripped_stale_false": False}), encoding="utf-8")
    path.write_text(json.dumps(data), encoding="utf-8")


def _stored() -> dict[str, Any]:
    return json.loads(config_path().read_text(encoding="utf-8")).get("taskrunner", {})


def _seed_record(*, enabled: bool) -> None:
    root = app_dir("projects")
    root.mkdir(parents=True)
    record = {"name": "projects", "enabled": enabled, "origin": "builtin", "source": "builtin"}
    (root / INSTALLED_META_FILENAME).write_text(json.dumps(record), encoding="utf-8")


def test_a_new_install_starts_with_task_runner_off() -> None:
    # No config.json: the start leaves it to the default document, which holds false.
    settle_task_runner_default()
    assert not config_path().exists()
    KiroCrewConfig().save()
    assert _stored()["enabled"] is False
    assert task_runner_off() == TASK_RUNNER_OFF_MESSAGE


def test_a_new_home_a_cli_command_used_first_still_starts_off() -> None:
    # ``kirocrew config set`` writes one section, and a load then writes the marker.
    _write({"timezone": "UTC"}, earlier_build=False)
    KiroCrewConfig.load()
    assert json.loads(_marker().read_text(encoding="utf-8"))[NEW_HOME_MARKER_FIELD] is True
    assert "taskrunner" not in json.loads(config_path().read_text(encoding="utf-8"))
    settle_task_runner_default()
    assert _stored() == {"enabled": False}
    assert task_runner_off() == TASK_RUNNER_OFF_MESSAGE


def test_a_home_with_no_marker_reads_as_new() -> None:
    _write({"timezone": "UTC"}, earlier_build=False)
    settle_task_runner_default()
    assert _stored() == {"enabled": False}


def test_an_upgraded_install_keeps_task_runner_on() -> None:
    _write(OLD, earlier_build=True)
    settle_task_runner_default()
    assert _stored() == {"enabled": True}
    assert KiroCrewConfig.load().taskrunner.enabled is True
    assert task_runner_off() is None


def test_an_upgraded_install_keeps_the_old_records_off_state() -> None:
    _write(OLD, earlier_build=True)
    _seed_record(enabled=False)
    settle_task_runner_default()
    assert _stored() == {"enabled": False}


@pytest.mark.parametrize("value", [1, "yes", None])
def test_an_upgraded_non_bool_value_was_on_and_stays_on(value: object) -> None:
    # Those builds read anything but a literal false as on.
    _write({**OLD, "taskrunner": {"enabled": value, "max_parallel_steps": 2}}, earlier_build=True)
    settle_task_runner_default()
    assert _stored() == {"enabled": True, "max_parallel_steps": 2}


@pytest.mark.parametrize("earlier_build", [True, False])
@pytest.mark.parametrize("value", [True, False])
def test_a_stored_bool_is_never_touched(value: bool, earlier_build: bool) -> None:
    _write({**OLD, "taskrunner": {"enabled": value}}, earlier_build=earlier_build)
    before = config_path().read_bytes()
    settle_task_runner_default()
    assert config_path().read_bytes() == before


@pytest.mark.parametrize("section", [["x"], [], "", 0, False])
def test_a_malformed_section_is_never_replaced(section: object) -> None:
    _write({**OLD, "taskrunner": section}, earlier_build=True)
    settle_task_runner_default()
    assert json.loads(config_path().read_text(encoding="utf-8"))["taskrunner"] == section


def test_an_oversized_or_unreadable_marker_decides_nothing() -> None:
    _write(OLD, earlier_build=False)
    _marker().write_text(" " * 5000 + "{}", encoding="utf-8")
    settle_task_runner_default()
    assert "taskrunner" not in json.loads(config_path().read_text(encoding="utf-8"))
    _marker().unlink()
    _marker().mkdir()
    settle_task_runner_default()
    assert "taskrunner" not in json.loads(config_path().read_text(encoding="utf-8"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFO")
def test_a_fifo_marker_does_not_block_the_start() -> None:
    _write(OLD, earlier_build=False)
    os.mkfifo(_marker())
    settle_task_runner_default()
    assert "taskrunner" not in json.loads(config_path().read_text(encoding="utf-8"))


def test_a_load_never_writes_the_switch() -> None:
    # Only the gateway's start stores it; a CLI command's load does not.
    _write(OLD, earlier_build=True)
    KiroCrewConfig.load()
    assert "taskrunner" not in json.loads(config_path().read_text(encoding="utf-8"))


@pytest.mark.parametrize("text", ["{not json", "[]"])
def test_an_unreadable_config_never_stops_the_start(text: str) -> None:
    # The settle is best-effort: the load reports the file, the start goes on.
    config_path().parent.mkdir(parents=True, exist_ok=True)
    _marker().write_text("{}", encoding="utf-8")
    config_path().write_text(text, encoding="utf-8")
    settle_task_runner_default()
    assert config_path().read_text(encoding="utf-8") == text


def test_an_upgraded_empty_config_keeps_task_runner_on() -> None:
    _write({}, earlier_build=True)
    settle_task_runner_default()
    assert _stored() == {"enabled": True}


def test_the_settle_keeps_the_version_stamp() -> None:
    # A degraded load may still have migrations pending on the old stamp.
    _write(OLD, earlier_build=True)
    settle_task_runner_default()
    data = json.loads(config_path().read_text(encoding="utf-8"))
    assert data["taskrunner"] == {"enabled": True}
    assert data["meta"] == OLD["meta"]


def test_the_gateway_settles_only_after_the_socket_binds() -> None:
    import inspect

    from kiro_crew import cli_server
    from kiro_crew.slack.gateway_runtime import service_boot

    assert "settle" not in inspect.getsource(cli_server._gateway)
    source = inspect.getsource(service_boot)
    assert source.index("settle_task_runner_default") > source.index('print(f"KIROCREW_READY:')


@pytest.mark.parametrize("value", [None, "yes", 1, "false"])
@pytest.mark.parametrize("base", [True, False])
def test_a_non_bool_overlay_value_leaves_the_base_value(value: object, base: bool) -> None:
    # Only a literal true turns it on; a non-bool in config.local.json is unset.
    _write({"taskrunner": {"enabled": base}}, earlier_build=True)
    config_local_path().write_text(
        json.dumps({"taskrunner": {"enabled": value, "max_parallel_steps": 3}}), encoding="utf-8"
    )
    cfg = KiroCrewConfig.load()
    assert cfg.taskrunner.enabled is base
    assert cfg.taskrunner.max_parallel_steps == 3


@pytest.mark.parametrize("value", [True, False])
def test_a_bool_overlay_value_still_wins(value: bool) -> None:
    _write({"taskrunner": {"enabled": not value}}, earlier_build=True)
    config_local_path().write_text(json.dumps({"taskrunner": {"enabled": value}}), encoding="utf-8")
    assert KiroCrewConfig.load().taskrunner.enabled is value


def test_a_contended_lock_is_retried_off_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import taskrunner_switch
    from kiro_crew.config import loader

    _write(OLD, earlier_build=True)
    real = loader.update_config_locked
    calls: list[bool] = []

    def contended_twice(*args: Any, **kwargs: Any) -> dict:
        calls.append(kwargs.get("wait_for_lock", True))
        if len(calls) <= 2:
            raise OSError("config lock held")
        return real(*args, **kwargs)

    monkeypatch.setattr(loader, "update_config_locked", contended_twice)
    monkeypatch.setattr(taskrunner_switch, "_sleep", lambda _s: None)
    settle_task_runner_default()
    assert _stored() == {"enabled": True}
    # Each try is single-shot, so a holder that never lets go cannot park the worker.
    assert calls == [False, False, False]


def test_a_lock_held_throughout_gives_up_after_a_bounded_number_of_tries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import taskrunner_switch
    from kiro_crew.config import loader

    _write(OLD, earlier_build=True)
    calls: list[int] = []

    def held(*args: Any, **kwargs: Any) -> dict:
        calls.append(1)
        raise OSError("config lock held")

    monkeypatch.setattr(loader, "update_config_locked", held)
    monkeypatch.setattr(taskrunner_switch, "_sleep", lambda _s: None)
    settle_task_runner_default()
    assert "taskrunner" not in json.loads(config_path().read_text(encoding="utf-8"))
    assert 1 < len(calls) <= 20


@pytest.mark.parametrize(("earlier_build", "stored"), [(True, True), (False, False)])
def test_a_null_section_is_settled_like_a_missing_one(earlier_build: bool, stored: bool) -> None:
    # Those builds read ``taskrunner: null`` as every default, Task Runner on.
    _write({**OLD, "taskrunner": None}, earlier_build=earlier_build)
    settle_task_runner_default()
    assert _stored() == {"enabled": stored}

"""The armed update record: what a click on Update leaves for the next start.

A click ARMS the update; nothing installs and nothing restarts now. The record is a
small file in the data home, so it outlives the process, and its status fields are
the contract the dashboard and the edition read.
"""

from __future__ import annotations

import importlib
import json
import logging
import sys

import pytest
from windows_sim import read_sharing_violation, read_text_sharing_violation

from kiro_crew import (
    atomic_write,
    cli_logging,
    platform_compat,
    release_channel,
    update_next_start,
)
from kiro_crew.platform import wheel_engine
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.links import make_dir_link


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path


def test_nothing_is_armed_until_a_click() -> None:
    state = update_next_start.read()

    assert state.armed is False
    fields = update_next_start.status_fields()
    assert fields["update_armed_version"] is None
    assert fields["pending_apply_error"] is None


@pytest.mark.parametrize("blank", ["", "  "])
def test_an_arm_without_a_version_is_refused_and_writes_nothing(_home, blank) -> None:
    with pytest.raises(ValueError):
        update_next_start.arm(blank)

    assert not (_home / update_next_start.STATE_FILE).exists()


def test_status_carries_when_the_update_was_armed(_home) -> None:
    assert update_next_start.status_fields()["update_armed_at"] is None
    armed = update_next_start.arm("9.9.9")

    assert update_next_start.status_fields()["update_armed_at"] == armed.armed_at > 0


def test_a_cancel_naming_a_stamp_disarms_only_that_record(monkeypatch) -> None:
    clock = ManualClock(start=1000.0)
    clock.install(monkeypatch, update_next_start)
    old = update_next_start.arm("9.9.9")
    clock.advance(500.0)
    fresh = update_next_start.arm("9.9.9")

    assert update_next_start.disarm(old.armed_at) is None
    assert update_next_start.read().armed is True
    assert update_next_start.disarm(fresh.armed_at) is True
    assert update_next_start.read().armed is False


def test_a_cancel_with_no_stamp_is_unconditional() -> None:
    update_next_start.arm("9.9.9")

    assert update_next_start.disarm() is True


def test_arming_records_the_version_and_survives_a_new_reader(_home) -> None:
    update_next_start.arm("9.9.9")

    state = update_next_start.read()
    assert state.armed and state.armed_version == "9.9.9"
    on_disk = json.loads((_home / update_next_start.STATE_FILE).read_text())
    assert on_disk["armed_version"] == "9.9.9"
    fields = update_next_start.status_fields()
    assert fields["update_armed_version"] == "9.9.9"


def test_arming_again_stamps_a_new_time_and_clears_the_last_error(monkeypatch) -> None:
    """A user retry after a failed apply must read as new.

    The desktop tells a fresh arm from the stale record of a given-up apply by
    ``armed_at``, so a click on the version already armed has to move it.
    """
    clock = ManualClock(start=1000.0)
    clock.install(monkeypatch, update_next_start)
    first = update_next_start.arm("9.9.9")
    update_next_start.finish(error="boom")
    assert update_next_start.read().pending_apply_error == "boom"
    clock.advance(1000.0)

    again = update_next_start.arm("9.9.9")

    assert (first.armed_at, again.armed_at) == (1000.0, 2000.0)
    assert update_next_start.read().pending_apply_error == ""


def test_disarm_drops_the_arm_and_says_whether_one_existed() -> None:
    assert update_next_start.disarm() is False
    update_next_start.arm("9.9.9")

    assert update_next_start.disarm() is True

    assert update_next_start.read().armed is False
    assert update_next_start.status_fields()["update_armed_version"] is None


def test_a_failed_apply_clears_the_arm_and_keeps_the_error_for_the_dashboard() -> None:
    update_next_start.arm("9.9.9")
    update_next_start.finish(error="x" * 5000)

    state = update_next_start.read()

    assert state.armed is False
    assert 0 < len(state.pending_apply_error) <= 600
    assert update_next_start.status_fields()["pending_apply_error"] == state.pending_apply_error


@pytest.mark.parametrize(
    "garbage", ["", "not json", "[]", '{"armed_at": "soon", "attempts": true, "armed_version": 3}']
)
def test_an_unreadable_record_reads_as_not_armed(_home, garbage) -> None:
    (_home / update_next_start.STATE_FILE).write_text(garbage)

    assert update_next_start.read().armed is False


def test_boot_attempts_are_counted_per_arm() -> None:
    update_next_start.arm("9.9.9")
    update_next_start.note_boot_attempt()
    update_next_start.note_boot_attempt()

    assert update_next_start.read().attempts == 2
    update_next_start.arm("10.0.0")
    assert update_next_start.read().attempts == 0


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)


def _on_disk(home) -> dict:
    return json.loads((home / update_next_start.STATE_FILE).read_text())


def test_a_short_sharing_lock_does_not_disarm_the_boot_counter(_home, windows) -> None:
    update_next_start.arm("9.9.9")
    update_next_start.note_boot_attempt()

    with (
        read_sharing_violation(match=update_next_start.STATE_FILE, times=2) as sim,
        read_text_sharing_violation(match=update_next_start.STATE_FILE, times=2),
    ):
        state = update_next_start.note_boot_attempt()

    assert sim["n"] == 3
    assert (state.armed_version, state.attempts) == ("9.9.9", 2)
    assert (_on_disk(_home)["armed_version"], _on_disk(_home)["attempts"]) == ("9.9.9", 2)


def test_a_lock_past_the_retry_budget_raises_and_leaves_the_record(_home, windows) -> None:
    update_next_start.arm("9.9.9")
    before = _on_disk(_home)

    with read_sharing_violation(match=update_next_start.STATE_FILE, times=1000):
        with pytest.raises(PermissionError):
            update_next_start.note_boot_attempt()
        with pytest.raises(PermissionError):
            update_next_start.disarm()

    assert _on_disk(_home) == before


def test_an_arm_past_the_retry_budget_still_arms_with_its_attempts_reset(_home, windows) -> None:
    update_next_start.arm("9.9.9")
    update_next_start.note_boot_attempt()

    with read_sharing_violation(match=update_next_start.STATE_FILE, times=1000):
        state = update_next_start.arm("9.9.9")

    assert (state.armed_version, state.attempts) == ("9.9.9", 0)
    assert (_on_disk(_home)["armed_version"], _on_disk(_home)["attempts"]) == ("9.9.9", 0)


def test_a_short_sharing_lock_keeps_a_re_arms_attempts(_home, windows) -> None:
    update_next_start.arm("9.9.9")
    update_next_start.note_boot_attempt()

    with (
        read_sharing_violation(match=update_next_start.STATE_FILE, times=2) as sim,
        read_text_sharing_violation(match=update_next_start.STATE_FILE, times=2),
    ):
        state = update_next_start.arm("9.9.9")

    assert sim["n"] == 3
    assert state.attempts == 1
    assert _on_disk(_home)["attempts"] == 1


def test_a_cancel_in_a_short_sharing_lock_still_disarms(_home, windows) -> None:
    update_next_start.arm("9.9.9")

    with read_sharing_violation(match=update_next_start.STATE_FILE, times=2):
        assert update_next_start.disarm() is True

    assert update_next_start.read().armed is False


@pytest.mark.parametrize("garbage", ["not json", b"\xff\xfe"])
def test_an_arm_over_a_damaged_record_still_arms(_home, garbage) -> None:
    path = _home / update_next_start.STATE_FILE
    path.write_bytes(garbage if isinstance(garbage, bytes) else garbage.encode())

    assert update_next_start.arm("9.9.9").attempts == 0
    assert update_next_start.read().armed_version == "9.9.9"


def test_a_git_arm_keeps_its_commit_distance_across_attempts_and_error_clears() -> None:
    update_next_start.arm("9.9.9", behind=4)
    update_next_start.note_boot_attempt()

    assert update_next_start.read().armed_behind == 4
    assert update_next_start.arm("9.9.9").armed_behind == 0


def test_a_failed_apply_remembers_the_version_it_ran_on(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.__version__", "1.2.3")

    update_next_start.finish(error="boom")

    assert update_next_start.read().error_version == "1.2.3"
    update_next_start.finish()
    assert update_next_start.read().error_version == ""


def test_the_unattended_arm_line_names_who_asked_and_the_version_it_leaves(
    monkeypatch, caplog
) -> None:
    monkeypatch.setattr("kiro_crew.__version__", "1.2.3")

    # The gateway log's default gate: ``kiro_crew`` at WARNING drops a plain INFO line.
    caplog.set_level(logging.WARNING, logger="kiro_crew")
    caplog.set_level(logging.INFO)
    update_next_start.arm_if_unarmed("1.3.0", by="overnight")

    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Update armed")]
    assert lines == ["Update armed for the next start: version=1.3.0 from=1.2.3 by=overnight"]


def test_the_arm_line_stays_off_a_short_lived_command_s_terminal(caplog) -> None:
    """``kirocrew update`` arms in its own process; its console filter drops the line."""
    caplog.set_level(logging.WARNING, logger="kiro_crew")
    caplog.set_level(logging.INFO)
    update_next_start.arm("1.3.0")

    records = [r for r in caplog.records if r.getMessage().startswith("Update armed")]
    assert [cli_logging._not_a_terminal_notice(r) for r in records] == [False]


def test_a_managed_venv_answers_the_version_its_stable_link_resolves_to(
    tmp_path, monkeypatch
) -> None:
    """The running gateway's own metadata names the old version; a start runs the promoted tree.

    ``python -m venv`` writes ``bin/python3`` as a link to the base interpreter,
    outside every tree. A directory link stands in for it here, so the layout
    builds on Windows too; nothing runs the interpreter.
    """
    root = tmp_path / "venvs"
    base_interpreter = root / "base" / "python3.12"
    base_interpreter.mkdir(parents=True)
    tree = root / "crew-venv-9.9.9"
    (tree / "bin").mkdir(parents=True)
    (tree / "bin" / "kirocrew").write_text("#!/bin/sh\n", encoding="utf-8")
    make_dir_link(tree / "bin" / "python3", base_interpreter)
    make_dir_link(root / "crew-venv-current", tree)
    monkeypatch.setenv("KIROCREW_VENV", str(root / "crew-venv"))
    # The documented answer on POSIX: the link's resolved tree, plus bin/python3.
    monkeypatch.setattr(wheel_engine, "respawn_executable", lambda: str(tree / "bin" / "python3"))
    monkeypatch.setattr(release_channel, "_metadata_version", lambda name: "9.9.8")

    assert update_next_start.installed_version() == "9.9.9"


def _scratch_site(tmp_path, *dist_names: str):
    """A ``sys.path`` entry holding only *dist_names*' dist-info, each at 9.9.9."""
    site = tmp_path / "site"
    site.mkdir()
    for name in dist_names:
        info = site / f"{name.replace('-', '_')}-9.9.9.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: 9.9.9\n", encoding="utf-8"
        )
    # importlib.metadata caches a path's listing by its spelling and mtime. Under
    # tmp_path_retention_policy = failed a passing case's tmp_path is removed, so the
    # next case gets the same path, and a site made in the same clock tick has the same
    # mtime: drop the stale listing.
    importlib.invalidate_caches()
    return site


@pytest.mark.parametrize(
    ("edition", "dists", "expected"),
    [
        ("lts", ("kirocrew-lts",), "9.9.9"),
        ("lts", ("kirocrew", "kirocrew-lts"), "9.9.9"),
        ("lts", ("kirocrew",), "9.9.9"),
        ("lts", (), None),
        ("oss", ("kirocrew",), "9.9.9"),
        ("oss", (), None),
    ],
)
def test_an_install_outside_a_managed_venv_answers_its_own_distribution_s_version(
    tmp_path, monkeypatch, edition, dists, expected
) -> None:
    """An LTS build installs as ``kirocrew-lts``, and the boot apply reads that to see it move.

    Only the scratch site is on ``sys.path``, so no real install is read.
    """
    monkeypatch.setenv("KIROCREW_VENV", str(tmp_path / "no-managed-venv"))
    monkeypatch.setattr("kiro_crew.edition.EDITION", edition)
    monkeypatch.setattr(sys, "path", [str(_scratch_site(tmp_path, *dists))])

    assert update_next_start.installed_version() == expected


class TestTheArmRecordIsReadOnlyToAgents:
    """The boot-time apply installs on this record alone, so nothing an agent drives may write it."""

    def test_the_leaf_is_sandbox_readonly_and_in_no_other_disposition(self) -> None:
        from kiro_crew import sandbox

        leaf = update_next_start.STATE_FILE
        assert leaf in sandbox._CREW_READONLY_LEAVES
        assert leaf not in sandbox._CREW_HIDDEN_LEAVES
        assert leaf not in sandbox._CREW_SANDBOX_VISIBLE_LEAVES

    def test_the_leaf_is_precreated_so_the_seal_holds_before_any_click(self) -> None:
        from kiro_crew import sandbox_precreate

        assert (
            update_next_start.STATE_FILE in sandbox_precreate._CREW_PRECREATE_READONLY_FILE_LEAVES
        )

    def test_a_file_write_to_it_is_refused_but_a_read_is_not(self, _home) -> None:
        from kiro_crew import security

        path = str(_home / update_next_start.STATE_FILE)

        assert security.is_sensitive_write_path(path) is True
        assert security.is_sensitive_path(path) is False


def test_an_unattended_arm_never_stamps_over_an_arm_that_stands() -> None:
    # The overnight restart's arm: a person's arm of the same version keeps its
    # stamp, so the night's take-back (disarm by its own stamp) cannot drop it.
    mine = update_next_start.arm("1.2.0")
    assert update_next_start.arm_if_unarmed("1.2.0") is None
    assert update_next_start.arm_if_unarmed("1.3.0") is None
    assert update_next_start.read().armed_at == mine.armed_at
    assert update_next_start.read().armed_version == "1.2.0"


def test_an_unattended_arm_arms_when_nothing_is_armed() -> None:
    state = update_next_start.arm_if_unarmed("1.2.0")
    assert state is not None and update_next_start.read().armed_at == state.armed_at
    with pytest.raises(ValueError):
        update_next_start.arm_if_unarmed(" ")

"""``kirocrew update`` stops repeating a helper failure once the desktop app installs its version.

The helper writes ``desktop_update_result.json`` once per hand-off, and the
record stays until the next hand-off, or a headless start still holding the arm,
clears it. A start the desktop app hosts clears only the arm, so after the app's
own updater installs the version the helper failed on, the record outlives the
state it describes. ``kirocrew update`` reads it before the feed check and must
not open with "The last update attempt failed: The update to 0.15.0 did not
install" on 0.15.0 once that arm is gone; while it waits, the failure still shows.

Every Windows-only probe is stood in, as in ``test_desktop_installer_update.py``;
the feed read is the only other stub, and it applies the real newer-than check.
"""

from __future__ import annotations

import asyncio
import json
import types

import pytest

from kiro_crew import update_boot_apply, update_next_start
from kiro_crew.platform import desktop_installer_update as desktop

FAILED = {
    "version": "0.15.0",
    "ok": False,
    "error": "The update to 0.15.0 did not install: process 4312 still runs from the install directory",
    "finished": 1765900000,
}


@pytest.fixture
def cli(monkeypatch, tmp_path):
    from kiro_crew import cli_desktop_update
    from kiro_crew.platform import wheel_apply

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.delenv(update_boot_apply.DESKTOP_HOSTED_ENV, raising=False)
    monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)
    monkeypatch.setattr("kiro_crew.beacon.distribution", lambda: desktop.NSIS_DISTRIBUTION)
    monkeypatch.setattr(desktop, "_on_windows", lambda: True)
    monkeypatch.setattr(desktop, "desktop_app_running", lambda root=None: False)
    monkeypatch.setattr(desktop, "externally_managed", lambda root=None: False)
    monkeypatch.setattr(cli_desktop_update, "_gateway_running", lambda: False)
    monkeypatch.setattr(wheel_apply, "snapshot_memory_before_update", lambda: (0, ""))
    state = types.SimpleNamespace(offered="0.15.0", handoffs=[], feed_reads=0)

    def hand_off(prepared, *, wait_pids, restart):
        state.handoffs.append(prepared.release.version)
        return 777

    async def prepare(running, *, expected_version=None):
        state.feed_reads += 1
        release = desktop.FeedRelease(
            version=state.offered, url="u", sha512="s", size=1, channel="stable"
        )
        desktop.require_newer(release, running)
        return types.SimpleNamespace(release=release, publishers=("Example Publisher",))

    monkeypatch.setattr(desktop, "hand_off", hand_off)
    monkeypatch.setattr(desktop, "prepare", prepare)
    return types.SimpleNamespace(run=cli_desktop_update.update_desktop_install, state=state)


def _write_result(record: dict) -> None:
    path = desktop._result_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # The helper writes it with Set-Content -Encoding UTF8 (a BOM); read_result accepts it.
    path.write_text(json.dumps(record), encoding="utf-8-sig")


def _failure_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if "The last update attempt failed" in line]


def test_after_an_app_hosted_start_on_the_failed_version_update_reports_no_failure(
    cli, monkeypatch, capsys
):
    """The helper fails for 0.15.0, the app installs 0.15.0, then `kirocrew update` twice."""
    update_next_start.arm("0.15.0")
    _write_result(FAILED)
    monkeypatch.setattr("kiro_crew.__version__", "0.15.0")
    monkeypatch.setenv(update_boot_apply.DESKTOP_HOSTED_ENV, "1")
    assert asyncio.run(update_boot_apply.apply_armed_update_at_boot()) is False
    assert update_next_start.read().armed is False
    assert desktop.read_result() == FAILED
    monkeypatch.delenv(update_boot_apply.DESKTOP_HOSTED_ENV)
    cli.run()
    cli.run()
    out = capsys.readouterr().out
    assert out.count("Already on the latest version! (0.15.0)") == 2
    assert cli.state.handoffs == []
    assert _failure_lines(out) == [], out
    assert desktop.read_result() == FAILED


@pytest.mark.parametrize(
    ("running", "record_version", "handoffs"),
    [
        ("0.15.0", "0.15.0", []),
        ("0.15.0", "0.14.3", []),
        ("0.15.0", "0.15.0-rc.9", []),
        # The build reports its PEP 440 form; the record names the feed's SemVer.
        ("0.15.0rc9", "0.15.0-rc.9", ["0.15.0"]),
    ],
)
def test_a_failure_for_a_version_this_install_has_reached_is_not_reported(
    cli, monkeypatch, capsys, running, record_version, handoffs
):
    monkeypatch.setattr("kiro_crew.__version__", running)
    _write_result({**FAILED, "version": record_version})
    cli.run()
    out = capsys.readouterr().out
    assert _failure_lines(out) == [], out
    assert cli.state.handoffs == handoffs


@pytest.mark.parametrize(
    "record_version",
    [
        "0.15.0",
        None,
        "unreadable",
        # Shaped like a version, but past the digits int() converts: no order to read.
        pytest.param("9" * 5000 + ".0.0", id="digits-past-the-int-limit"),
    ],
)
def test_a_failure_for_a_version_not_yet_installed_is_still_reported(
    cli, monkeypatch, capsys, record_version
):
    """The record tells the person 0.15.0 (or an attempt it cannot order) did not install."""
    monkeypatch.setattr("kiro_crew.__version__", "0.14.3")
    record = {**FAILED, "version": record_version}
    if record_version is None:
        del record["version"]
    _write_result(record)
    cli.run()
    out = capsys.readouterr().out
    assert _failure_lines(out) == [f"  ⚠  The last update attempt failed: {FAILED['error']}"]
    assert cli.state.handoffs == ["0.15.0"]


@pytest.mark.parametrize("running", ["0.15.0", "0.14.3"])
def test_an_installer_past_its_bound_is_reported_on_any_version(cli, monkeypatch, capsys, running):
    """It can still be replacing files after the ones 0.15.0 is read from have landed."""
    line = next(x for x in desktop._HELPER_BODY.splitlines() if "seconds; the installer" in x)
    error = line.split('Finish $false "', 1)[1].rsplit('"', 1)[0]
    error = error.replace("$Version", "0.15.0").replace("$InstallSecs", "900")
    monkeypatch.setattr("kiro_crew.__version__", running)
    _write_result({**FAILED, "error": error})
    cli.run()
    out = capsys.readouterr().out
    assert _failure_lines(out) == [f"  ⚠  The last update attempt failed: {error}"]
    assert "the installer is still running" in error


@pytest.mark.parametrize(
    ("armed", "cause", "shown"),
    [
        ("0.15.0", "the installer exited with 2", True),
        ("0.15.0", "the installed version is 0.14.3, not 0.15.0", True),
        # 0.15.0's arm went with an app-hosted start, and 0.15.1 was armed since.
        ("0.15.1", "the installer exited with 2", False),
    ],
)
def test_a_reached_failure_is_reported_only_while_its_own_arm_waits(
    cli, monkeypatch, capsys, armed, cause, shown
):
    """No start has run since this hand-off: the installer can stop after 0.15.0's files land."""
    monkeypatch.setattr("kiro_crew.__version__", "0.15.0")
    update_next_start.arm(armed)
    error = f"The update to 0.15.0 did not install: {cause}"
    _write_result({**FAILED, "error": error})
    cli.run()
    out = capsys.readouterr().out
    expected = [f"  ⚠  The last update attempt failed: {error}"] if shown else []
    assert _failure_lines(out) == expected, out


@pytest.mark.parametrize(
    "body", ["{not json", json.dumps(["a", "list"]), json.dumps({**FAILED, "ok": True})]
)
def test_an_unreadable_or_successful_record_reports_nothing(cli, monkeypatch, capsys, body):
    monkeypatch.setattr("kiro_crew.__version__", "0.14.3")
    path = desktop._result_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    cli.run()
    out = capsys.readouterr().out
    assert _failure_lines(out) == [], out
    assert cli.state.handoffs == ["0.15.0"]


def test_update_beside_a_running_desktop_app_still_defers_without_reading_the_record(
    cli, monkeypatch, capsys
):
    monkeypatch.setattr("kiro_crew.__version__", "0.14.3")
    monkeypatch.setattr(desktop, "desktop_app_running", lambda root=None: True)
    _write_result(FAILED)
    cli.run()
    out = capsys.readouterr().out
    assert "desktop app is running from this install" in out
    assert _failure_lines(out) == [], out
    assert (cli.state.feed_reads, cli.state.handoffs) == (0, [])

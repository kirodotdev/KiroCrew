"""YOLO and chat trust are kept across every gateway exit the user did not choose.

A boot after a restart, a crash, a kill or a host reboot finds no user-stop mark and
restores the signed records; a boot after ``kirocrew stop``, the desktop Quit or
Ctrl+C finds the mark and restores nothing. These tests pin the shared store
(``kept_grants``), the YOLO half (``kept_yolo``) and every writer of the mark. The
chat half is pinned by ``test_chat_trust_restart_notice.py``.

A "new process" here is the module state a fresh image starts with: the boot verdict
and the recorders reset, and a new ``SafetyOverride`` singleton.
"""

from __future__ import annotations

import errno
import json
import os
import signal
import stat
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import requires_symlinks
from kiro_crew import atomic_write, kept_grants, kept_yolo, platform_compat
from kiro_crew import safety_override as so
from kiro_crew.dashboard import token_secret
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data home of its own, its own signing key, and grant publishes run inline."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    monkeypatch.setattr(so, "_breadcrumb_path", lambda: tmp_path / "last_grant.json")
    monkeypatch.setattr(so, "_enqueue_job", lambda job: job())
    monkeypatch.setattr(so, "sel", MagicMock())
    _new_process()
    yield tmp_path
    _new_process()


def _new_process() -> None:
    kept_grants._reset_for_tests()
    kept_yolo._reset_for_tests()
    so.reset_singleton()


def _record_path(home: Path, name: str) -> Path:
    return home / kept_grants.KEPT_GRANTS_LEAF / name


def _boot_and_arm() -> kept_yolo.KeptYolo | None:
    """One boot's YOLO step, after which this process records its own grant."""
    return kept_yolo.restore_at_boot()


def _audits(mock: MagicMock) -> list[tuple[str, str, str]]:
    return [
        (c.kwargs.get("operation", ""), c.kwargs.get("outcome", ""), c.kwargs.get("resources", ""))
        for c in mock.return_value.log_api_access.call_args_list
    ]


class TestTheStore:
    def test_a_record_reads_back_only_as_written(self, home: Path) -> None:
        assert kept_grants.write_record("x.json", "chats", {"a": 1})
        assert kept_grants.read_record("x.json", "chats") == {"a": 1}
        # Another kind cannot be replayed as this one.
        assert kept_grants.read_record("x.json", "yolo") is None
        assert not _record_path(home, "x.json").exists()

    @pytest.mark.parametrize(
        "tamper",
        [
            lambda e: e["body"].update(a=2),
            lambda e: e.update(mac="0" * 64),
            lambda e: e.pop("mac"),
            lambda e: e.update(version=2),
        ],
        ids=["changed_body", "wrong_mac", "unsigned", "wrong_version"],
    )
    def test_a_defective_record_grants_nothing_and_is_removed(self, home: Path, tamper) -> None:
        assert kept_grants.write_record("x.json", "chats", {"a": 1})
        path = _record_path(home, "x.json")
        envelope = json.loads(path.read_text(encoding="utf-8"))
        tamper(envelope)
        path.write_text(json.dumps(envelope), encoding="utf-8")

        audit = MagicMock()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("kiro_crew.sel.sel", audit)
            assert kept_grants.read_record("x.json", "chats") is None
        assert not path.exists()
        [(operation, outcome, _resources)] = _audits(audit)
        assert (operation, outcome) == ("kept_grants:record_rejected", "denied")

    def test_garbage_and_oversized_files_grant_nothing(self, home: Path) -> None:
        kept_grants.write_record("x.json", "chats", {})
        path = _record_path(home, "x.json")
        path.write_text("not json", encoding="utf-8")
        assert kept_grants.read_record("x.json", "chats") is None
        path.write_text("x" * (kept_grants._MAX_RECORD_BYTES + 1), encoding="utf-8")
        assert kept_grants.read_record("x.json", "chats") is None
        assert not path.exists()

    def test_nothing_is_written_without_a_persisted_signing_key(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert kept_grants.write_record("x.json", "chats", {"a": 1})

        def _ephemeral() -> bytes:
            raise RuntimeError("only a temporary key")

        monkeypatch.setattr(token_secret, "get_persisted_secret", _ephemeral)
        assert not kept_grants.write_record("x.json", "chats", {"a": 2})
        # The record it cannot sign is gone, not left for a later boot.
        assert not _record_path(home, "x.json").exists()

    @requires_symlinks
    def test_a_link_at_the_directory_name_is_refused(self, home: Path, tmp_path_factory) -> None:
        elsewhere = tmp_path_factory.mktemp("elsewhere")
        (home / kept_grants.KEPT_GRANTS_LEAF).symlink_to(elsewhere, target_is_directory=True)
        assert not kept_grants.write_record("x.json", "chats", {"a": 1})
        assert not kept_grants.mark_user_stop("cli")
        assert list(elsewhere.iterdir()) == []

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
    def test_a_loose_existing_directory_is_made_owner_only(self, home: Path) -> None:
        directory = home / kept_grants.KEPT_GRANTS_LEAF
        directory.mkdir()
        directory.chmod(0o755)
        assert kept_grants.write_record("x.json", "chats", {"a": 1})
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700

    def test_a_missing_data_home_is_not_recreated(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        gone = tmp_path / "gone"
        assert not kept_grants.write_record("x.json", "chats", {}, home=gone)
        assert not gone.exists()


class TestTheUserStopMark:
    def test_no_mark_keeps(self, home: Path) -> None:
        kept_grants.write_record(kept_grants.CHATS_RECORD, "chats", {"chats": []})
        assert kept_grants.boot_verdict() == kept_grants.VERDICT_KEPT
        assert _record_path(home, kept_grants.CHATS_RECORD).exists()

    def test_a_mark_ends_every_record_once(self, home: Path) -> None:
        kept_grants.write_record(kept_grants.CHATS_RECORD, "chats", {"chats": [1]})
        kept_grants.write_record(kept_grants.YOLO_RECORD, "yolo", {"source": "dashboard"})
        assert kept_grants.mark_user_stop("cli")

        assert kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP
        for name in (kept_grants.CHATS_RECORD, kept_grants.YOLO_RECORD, kept_grants.USER_STOP_FILE):
            assert not _record_path(home, name).exists()
        # Readable for the owners' audits, at this boot only.
        assert kept_grants.cleared_record(kept_grants.YOLO_RECORD) == {"source": "dashboard"}
        # Decided once per process image: the same answer, nothing read again.
        assert kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP
        _new_process()
        assert kept_grants.boot_verdict() == kept_grants.VERDICT_KEPT

    def test_a_guarded_write_lands_only_while_still_current(self, home: Path) -> None:
        # A write sampled before a revocation must not be put in place after it.
        import threading

        lock = threading.Lock()
        published: list[int] = []
        assert (
            kept_grants.commit_then_publish(
                "x.json", "chats", lambda: {"a": 1}, lock=lock, still=lambda: False
            )
            is kept_grants.STALE
        )
        directory = home / kept_grants.KEPT_GRANTS_LEAF
        assert sorted(p.name for p in directory.iterdir()) == []
        assert kept_grants.commit_then_publish(
            "x.json",
            "chats",
            lambda: {"a": 2},
            lock=lock,
            still=lambda: True,
            publish=lambda: published.append(1),
        )
        assert published == [1]
        assert kept_grants.read_record("x.json", "chats") == {"a": 2}
        assert sorted(p.name for p in directory.iterdir()) == ["x.json"]

    def test_the_change_is_published_only_once_the_record_is_durable(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import threading

        order: list[str] = []
        real_sync = kept_grants._sync_dir

        def _sync(directory, **kwargs):
            real_sync(directory, **kwargs)
            order.append(f"sync:{kwargs.get('best_effort')}")

        monkeypatch.setattr(kept_grants, "_sync_dir", _sync)
        assert kept_grants.commit_then_publish(
            "x.json",
            "chats",
            lambda: {"a": 1},
            lock=threading.Lock(),
            still=lambda: True,
            publish=lambda: order.append("publish"),
        )
        assert order == ["sync:False", "publish"]

    @pytest.mark.parametrize("cause", ["no_key", "write", "sync"])
    def test_a_change_that_cannot_be_kept_publishes_nothing(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, cause: str
    ) -> None:
        import threading

        def _refused(*_a, **_k):
            raise OSError("refused")

        if cause == "no_key":
            monkeypatch.setattr(kept_grants, "_mac_key", lambda: None)
        elif cause == "write":
            monkeypatch.setattr(kept_grants, "_synced_tmp", _refused)
        else:
            monkeypatch.setattr(kept_grants, "_sync_dir", _refused)
        published: list[int] = []
        assert (
            kept_grants.commit_then_publish(
                "x.json",
                "chats",
                lambda: {"a": 1},
                lock=threading.Lock(),
                still=lambda: True,
                publish=lambda: published.append(1),
            )
            is False
        )
        assert published == []
        # Nothing is left for a boot to restore either.
        assert not (home / kept_grants.KEPT_GRANTS_LEAF / "x.json").exists()

    def test_a_failed_sync_keeps_the_record_a_later_write_put_in_place(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lock = threading.Lock()
        current = [1]
        real_sync = kept_grants._sync_dir

        def _newer_write_then_refuse(directory, **kwargs) -> None:
            # A newer change renames its own record and syncs it, then this sync fails.
            monkeypatch.setattr(kept_grants, "_sync_dir", real_sync)
            current[0] = 2
            assert kept_grants.commit_then_publish(
                "x.json", "chats", lambda: {"a": 2}, lock=lock, still=lambda: current[0] == 2
            )
            raise OSError("refused")

        monkeypatch.setattr(kept_grants, "_sync_dir", _newer_write_then_refuse)
        assert (
            kept_grants.commit_then_publish(
                "x.json", "chats", lambda: {"a": 1}, lock=lock, still=lambda: current[0] == 1
            )
            is False
        )
        assert kept_grants.read_record("x.json", "chats") == {"a": 2}

    def test_a_best_effort_sync_logs_a_folder_lookup_the_disk_refuses(self) -> None:
        def _eio() -> bool:
            raise OSError(errno.EIO, "I/O error")

        unreadable = SimpleNamespace(is_dir=_eio)
        try:
            kept_grants._sync_dir(unreadable, best_effort=True)
        except OSError as e:
            pytest.fail(f"a best-effort sync raised: {e}")
        with pytest.raises(OSError):
            kept_grants._sync_dir(unreadable, best_effort=False)

    def test_a_repeat_stop_that_stops_nothing_keeps_the_first_stops_mark(self, home: Path) -> None:
        kept_grants.run_user_stop(lambda: None, via="cli")

        def _no_gateway() -> None:
            raise SystemExit(1)

        with pytest.raises(SystemExit):
            kept_grants.run_user_stop(_no_gateway, via="cli")
        assert _record_path(home, kept_grants.USER_STOP_FILE).exists()

    @pytest.mark.parametrize(
        ("rc", "stop_ran", "kept"),
        [
            (0, True, True),
            (0, False, False),  # disabled a stopped unit: no gateway was stopped
            (1, True, True),  # a stop took before another step failed
            (1, False, False),  # disable or every stop refused: still running
            (2, False, False),
            (3, False, False),
        ],
    )
    @pytest.mark.parametrize("earlier", [False, True])
    def test_service_disable_marks_before_stopping_and_keeps_possible_stops(
        self,
        home: Path,
        monkeypatch: pytest.MonkeyPatch,
        rc: int,
        stop_ran: bool,
        kept: bool,
        earlier: bool,
    ) -> None:
        from kiro_crew import cli_server

        mark = _record_path(home, kept_grants.USER_STOP_FILE)
        if earlier:
            assert kept_grants.mark_user_stop("cli")

        def _disable(on_stop) -> tuple[int, bool]:
            assert json.loads(mark.read_text(encoding="utf-8"))["via"] == "service_disable"
            return rc, stop_ran

        disable = MagicMock(side_effect=_disable)
        monkeypatch.setattr(cli_server.service_controller, "disable_service", disable)
        monkeypatch.setattr(cli_server, "sel", MagicMock())
        monkeypatch.setattr(kept_grants, "port_in_this_home", lambda port: True)  # this home's
        monkeypatch.setattr(kept_grants, "port_is_the_service", lambda port: True)
        monkeypatch.setattr(cli_server.service_controller, "is_service_up", lambda: True)
        monkeypatch.setattr(cli_server.service_controller, "unit_home_refusal", lambda home: None)
        assert cli_server._service_cmd(SimpleNamespace(service_action="disable")) == rc
        disable.assert_called_once()
        assert mark.exists() == (earlier or kept)

    @pytest.mark.parametrize("earlier", [False, True])
    @pytest.mark.parametrize("stop_sent", [False, True])
    def test_an_interrupted_service_disable_keeps_its_mark_only_after_a_stop_was_sent(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, earlier: bool, stop_sent: bool
    ) -> None:
        # Ctrl+C at the sudo prompt: nothing was stopped, the gateway runs on.
        # Ctrl+C in the bootout wait or a blocking stop: the stop still lands.
        from kiro_crew import cli_server

        mark = _record_path(home, kept_grants.USER_STOP_FILE)
        if earlier:
            assert kept_grants.mark_user_stop("cli")

        def _disable(on_stop) -> tuple[int, bool]:
            if stop_sent:
                on_stop()
            raise KeyboardInterrupt

        monkeypatch.setattr(cli_server.service_controller, "disable_service", _disable)
        monkeypatch.setattr(cli_server, "sel", MagicMock())
        monkeypatch.setattr(kept_grants, "port_in_this_home", lambda port: True)  # this home's
        monkeypatch.setattr(kept_grants, "port_is_the_service", lambda port: True)
        monkeypatch.setattr(cli_server.service_controller, "is_service_up", lambda: True)
        monkeypatch.setattr(cli_server.service_controller, "unit_home_refusal", lambda home: None)
        with pytest.raises(KeyboardInterrupt):
            cli_server._service_cmd(SimpleNamespace(service_action="disable"))
        assert mark.exists() == (earlier or stop_sent)

    @pytest.mark.parametrize(
        ("active", "proven", "refused"),
        [
            # A running gateway this home cannot prove is its own: sudo (root's
            # home), another KIROCREW_HOME, or a home set in the unit's overrides.
            (True, False, True),
            (True, True, False),  # this home's own gateway
            (False, False, False),  # not up: no listener; the unit's own home is read instead
        ],
    )
    def test_service_disable_refuses_a_running_gateway_of_another_data_home(
        self,
        home: Path,
        monkeypatch: pytest.MonkeyPatch,
        active: bool,
        proven: bool,
        refused: bool,
    ) -> None:
        # The mark would land in a home the stopped gateway never reads.
        from kiro_crew import cli_server

        asked: list[int] = []

        def _proof(port: int) -> bool:
            asked.append(port)
            return proven

        monkeypatch.setattr(cli_server.service_controller, "is_service_up", lambda: active)
        monkeypatch.setattr(cli_server.service_controller, "unit_home_refusal", lambda home: None)
        monkeypatch.setattr(cli_server, "resolve_client_port", lambda port: 5476)
        monkeypatch.setattr(kept_grants, "port_in_this_home", _proof)
        monkeypatch.setattr(kept_grants, "port_is_the_service", lambda port: True)
        disable = MagicMock(return_value=(0, active))
        monkeypatch.setattr(cli_server.service_controller, "disable_service", disable)
        sel = MagicMock()
        monkeypatch.setattr(cli_server, "sel", sel)
        rc = cli_server._service_cmd(SimpleNamespace(service_action="disable"))
        mark = _record_path(home, kept_grants.USER_STOP_FILE)
        if refused:
            assert rc == 1
            assert asked == [5476]
            disable.assert_not_called()
            assert not mark.exists()
            assert _audits(sel)[-1] == ("service_disable", "denied", "rc=1 reason=home_unconfirmed")
        else:
            assert rc == 0
            disable.assert_called_once()
            assert mark.exists() == active

    def test_service_disable_refuses_when_the_service_is_not_this_homes_gateway(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A foreground gateway of this home passes the home proof while the service
        # runs on another data home: the mark would land in the wrong home.
        from kiro_crew import cli_server

        monkeypatch.setattr(cli_server.service_controller, "is_service_up", lambda: True)
        monkeypatch.setattr(cli_server.service_controller, "unit_home_refusal", lambda home: None)
        monkeypatch.setattr(cli_server, "resolve_client_port", lambda port: 5476)
        monkeypatch.setattr(kept_grants, "port_in_this_home", lambda port: True)
        monkeypatch.setattr(kept_grants, "port_is_the_service", lambda port: False)
        disable = MagicMock(return_value=(0, True))
        monkeypatch.setattr(cli_server.service_controller, "disable_service", disable)
        monkeypatch.setattr(cli_server, "sel", MagicMock())
        assert cli_server._service_cmd(SimpleNamespace(service_action="disable")) == 1
        disable.assert_not_called()
        assert not _record_path(home, kept_grants.USER_STOP_FILE).exists()

    @pytest.mark.parametrize("plat", ["SYSTEMD", "LAUNCHD"])
    @pytest.mark.parametrize("holder_pid", [None, 4242])
    @pytest.mark.parametrize("earlier", [False, True])
    def test_service_disable_withdraws_its_mark_when_a_hand_started_gateway_holds_the_lock(
        self,
        home: Path,
        monkeypatch: pytest.MonkeyPatch,
        holder_pid: int | None,
        earlier: bool,
        plat: str,
    ) -> None:
        # The unit sits in ``activating (auto-restart)``: the stop "ran", but a
        # gateway started by hand holds gateway.lock and runs on. It must not
        # read the mark and drop its kept grants at its next restart.
        from kiro_crew import cli_server
        from kiro_crew.gateway_lock import LockHolder
        from kiro_crew.service import controller

        mark = _record_path(home, kept_grants.USER_STOP_FILE)
        if earlier:
            assert kept_grants.mark_user_stop("cli")
        holder = LockHolder(pid=holder_pid, alive=holder_pid is not None, source="flock_owner")
        monkeypatch.setattr(cli_server, "lock_holder", lambda _home: holder)
        monkeypatch.setattr(
            controller, "current_platform", lambda: getattr(controller.Platform, plat)
        )
        monkeypatch.setattr(cli_server.service_controller, "disable_service", lambda cb: (0, True))
        monkeypatch.setattr(cli_server.service_controller, "is_service_up", lambda: False)
        monkeypatch.setattr(cli_server.service_controller, "unit_home_refusal", lambda h: None)
        sel = MagicMock()
        monkeypatch.setattr(cli_server, "sel", sel)
        if holder_pid is None:
            assert cli_server._service_cmd(SimpleNamespace(service_action="disable")) == 0
            assert mark.exists()
            return
        with pytest.raises(SystemExit) as exc:
            cli_server._service_cmd(SimpleNamespace(service_action="disable"))
        assert exc.value.code == 1
        assert mark.exists() == earlier  # a mark from before this call is not ours to remove
        # The unit was disabled and stopped, so the exit still leaves an audit row.
        assert _audits(sel)[-1] == (
            "service_disable",
            "error",
            "rc=0 reason=gateway_outlived_service_stop",
        )

    def test_a_gateway_without_a_dashboard_keeps_and_records_yolo_too(self) -> None:
        # The headless server boot runs the same restore, which arms the recorder.
        import inspect

        from kiro_crew.dashboard.server_runtime import api_entrypoint

        source = inspect.getsource(api_entrypoint.start_api_server)
        # Scheduled, never awaited on the boot path.
        assert "create_task(\n        asyncio.to_thread(kept_yolo.restore_at_boot)" in source
        assert "await asyncio.to_thread(kept_yolo.restore_at_boot)" not in source

    def test_a_stop_that_stopped_nothing_takes_its_mark_back(self, home: Path) -> None:
        def _no_gateway() -> None:
            raise SystemExit(1)

        with pytest.raises(SystemExit):
            kept_grants.run_user_stop(_no_gateway, via="cli")
        assert not _record_path(home, kept_grants.USER_STOP_FILE).exists()

        kept_grants.run_user_stop(lambda: None, via="cli")
        assert _record_path(home, kept_grants.USER_STOP_FILE).exists()


@pytest.fixture
def syncs(home: Path, monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Every sync of the record directory: its thread, and the record and lock then."""
    seen: list[dict] = []
    real = atomic_write.fsync_dir

    def _spy(path, **kwargs) -> None:
        seen.append(
            {
                "dir": Path(path),
                "thread": threading.get_ident(),
                "yolo_record": _record_path(home, kept_grants.YOLO_RECORD).exists(),
                "io_lock_held": kept_yolo._io_lock.locked(),
            }
        )
        real(path, **kwargs)

    monkeypatch.setattr(kept_grants, "fsync_dir", _spy, raising=False)
    return seen


class TestAnEndedGrantSurvivesAPowerLoss:
    """A delete that ends a grant, a guarded write's rename and the user-stop mark are
    synced to disk before they are acknowledged, never on the event loop's thread and
    never under a lock the loop takes."""

    def test_a_guarded_write_syncs_its_rename_after_the_lock(
        self, home: Path, syncs: list[dict]
    ) -> None:
        _boot_and_arm()
        _grant(3600)
        assert syncs
        assert all(s["yolo_record"] and not s["io_lock_held"] for s in syncs)

    @pytest.mark.asyncio
    async def test_settle_syncs_a_yolo_off_on_a_worker_thread_after_the_off(
        self, home: Path, syncs: list[dict]
    ) -> None:
        _boot_and_arm()
        _grant(3600)
        syncs.clear()
        # Slack turns YOLO off on the loop, then awaits ``settle`` before it answers.
        so.safety_override().deactivate("slack")
        assert syncs == [], "the off itself must not wait on the disk"
        assert await kept_grants.settle() is True
        [synced] = syncs
        assert synced["dir"] == home / kept_grants.KEPT_GRANTS_LEAF
        assert synced["thread"] != threading.get_ident()
        assert synced["yolo_record"] is False and synced["io_lock_held"] is False

    def test_the_user_stop_mark_is_synced_file_and_directory(
        self, home: Path, syncs: list[dict], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fsync_flags: list[object] = []
        real_write = kept_grants.atomic_write

        def _write(path, text, **kwargs) -> None:
            fsync_flags.append(kwargs.get("fsync"))
            real_write(path, text, **kwargs)

        monkeypatch.setattr(kept_grants, "atomic_write", _write)
        assert kept_grants.mark_user_stop("cli")
        assert fsync_flags == [True]
        assert [s["dir"] for s in syncs] == [home / kept_grants.KEPT_GRANTS_LEAF]


def _grant(ttl: int | None, source: str = "dashboard") -> None:
    result = so.safety_override().activate(source, ttl=ttl)
    assert result.active


def _one_hour_cap() -> int:
    return 3600


#: A monotonic reading below 50 minutes, so "50 minutes before it" is negative.
_SHORT_UPTIME = 500.123


def _yolo_body(home: Path) -> dict:
    body = kept_grants.read_record(kept_grants.YOLO_RECORD, "yolo")
    assert body is not None
    return body


def test_the_per_test_reset_drops_the_transition_listener(home: Path) -> None:
    from kiro_crew import safety_override_breadcrumb

    _boot_and_arm()
    assert kept_yolo.request_sync in safety_override_breadcrumb._transition_listeners
    kept_yolo._reset_for_tests()
    assert kept_yolo.request_sync not in safety_override_breadcrumb._transition_listeners
    assert kept_yolo._listening is False
    # The next boot registers it again, once.
    _boot_and_arm()
    assert safety_override_breadcrumb._transition_listeners.count(kept_yolo.request_sync) == 1


class TestYoloIsKept:
    def test_a_restart_keeps_a_timed_grant_with_its_original_expiry(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot_and_arm()
        _grant(3600)
        deadline = _yolo_body(home)["expires_at"]

        _new_process()
        # Both clocks pinned for the new process, so the check reads no live time.
        wall, mono = deadline - 1234.0, 5000.0
        clock = SimpleNamespace(time=lambda: wall, monotonic=lambda: mono)
        monkeypatch.setattr(kept_yolo, "time", clock)
        monkeypatch.setattr(platform_compat, "deadline_now", clock.monotonic)
        kept = _boot_and_arm()
        assert kept is not None and kept.source == "dashboard"
        override = so.safety_override()
        assert override.is_active()
        # The same wall-clock deadline: never a fresh TTL.
        assert kept.remaining_secs == 1234
        assert override.remaining_secs() == 1234

    @pytest.mark.asyncio
    async def test_the_boot_note_names_its_dashboard_copy(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Through the facade: importing it binds the names the owner module reads.
        from kiro_crew.dashboard.server import _notify_restart_dropped_grant

        _boot_and_arm()
        _grant(3600)
        deadline = _yolo_body(home)["expires_at"]

        _new_process()
        clock = SimpleNamespace(time=lambda: deadline - 1234.0, monotonic=lambda: 5000.0)
        monkeypatch.setattr(kept_yolo, "time", clock)
        monkeypatch.setattr(platform_compat, "deadline_now", clock.monotonic)
        state = MagicMock()
        await _notify_restart_dropped_grant(state)
        [note] = state.notify.call_args_list
        assert note.args[:2] == ("safety", "Auto-approve was kept after a restart")
        assert note.kwargs["i18n"] == {"id": "auto_approve_kept_timed", "params": {"minutes": 20}}

    @pytest.mark.parametrize(
        ("remaining_secs", "copy"),
        [
            (-1, {"id": "auto_approve_kept_until_stop"}),
            (1234, {"id": "auto_approve_kept_timed", "params": {"minutes": 20}}),
            (30, {"id": "auto_approve_kept_timed", "params": {"minutes": 1}}),
        ],
    )
    def test_the_note_copy_is_the_stored_english(self, remaining_secs: int, copy: dict) -> None:
        kept = kept_yolo.KeptYolo(source="dashboard", remaining_secs=remaining_secs)
        assert kept_yolo.note_copy(kept) == copy
        catalog = Path(__file__).parent.parent / "website/src/i18n/locales/en.manual.json"
        notes = json.loads(catalog.read_text(encoding="utf-8"))["components"]["notifications"]
        copies = notes["systemNote"]
        assert copies["auto_approve_kept_title"] == "Auto-approve was kept after a restart"
        minutes = str(copy.get("params", {}).get("minutes"))
        english = copies[f"{copy['id']}_body"].replace("{{minutes}}", minutes)
        assert english.replace("{{productName}}", "Kiro Crew") == kept_yolo.describe(kept)

    def test_a_crash_keeps_it_too(self, home: Path) -> None:
        # No shutdown step runs on a crash: the record each transition wrote is all
        # the next boot has, and it is enough.
        _boot_and_arm()
        _grant(600)
        _new_process()
        assert _boot_and_arm() is not None
        assert so.safety_override().is_active()

    def test_until_shutdown_lasts_until_the_user_stops(self, home: Path) -> None:
        _boot_and_arm()
        override = so.safety_override()
        override.adhoc_until_shutdown = True
        _grant(None)
        assert _yolo_body(home)["permanent"] is True

        _new_process()
        so.safety_override().adhoc_until_shutdown = True
        kept = _boot_and_arm()
        assert kept is not None and kept.remaining_secs == -1
        assert so.safety_override().is_permanent

    def test_an_expired_grant_does_not_come_back(self, home: Path) -> None:
        _boot_and_arm()
        _grant(600)
        body = _yolo_body(home)
        body["expires_at"] = time.time() - 1
        kept_grants.write_record(kept_grants.YOLO_RECORD, "yolo", body)

        _new_process()
        assert _boot_and_arm() is None
        assert not so.safety_override().is_active()
        # And this process records that nothing is live.
        assert not _record_path(home, kept_grants.YOLO_RECORD).exists()

    def test_a_policy_that_now_denies_yolo_restores_nothing(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot_and_arm()
        _grant(600)
        _new_process()
        monkeypatch.setattr(so, "yolo_policy_permits", lambda: False)
        assert _boot_and_arm() is None
        assert not so.safety_override().has_grant()

    def test_the_cap_counts_from_the_original_activation(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot_and_arm()
        _grant(3600)
        # Both clocks stand still, as they do within one tick of a coarse clock, and
        # the monotonic one reads a short uptime: the restore and the clamp below
        # then see the same instant.
        clock = ManualClock(start=time.time(), monotonic_start=_SHORT_UPTIME)
        clock.install(monkeypatch, kept_yolo)
        monkeypatch.setattr(platform_compat, "deadline_now", clock.monotonic)
        body = _yolo_body(home)
        body["activated_at"] = clock.time() - 50 * 60
        kept_grants.write_record(kept_grants.YOLO_RECORD, "yolo", body)

        _new_process()
        monkeypatch.setattr(so, "yolo_ttl_cap", _one_hour_cap)
        kept = _boot_and_arm()
        assert kept is not None
        assert kept.remaining_secs <= 10 * 60
        # A later clamp still measures from the original activation: a 40-minute cap
        # is ten minutes behind a grant armed 50 minutes ago, and 40 minutes ahead of
        # one counted from the restore. The cap is not the grant's exact age, where
        # float rounding of ``uptime - age + cap`` decides the answer.
        assert so.safety_override().clamp_to_cap(40 * 60) is True

    def test_a_cap_installed_during_the_restore_counts_from_the_original_activation(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The restore read no cap; a 1h cap lands before the commit. The grant is
        # already 5000 s old, so it must not come back for its 2000 s left.
        _boot_and_arm()
        _grant(6 * 3600)
        body = _yolo_body(home)
        body["activated_at"] = time.time() - 5000
        body["expires_at"] = time.time() + 2000
        kept_grants.write_record(kept_grants.YOLO_RECORD, "yolo", body)

        _new_process()
        monkeypatch.setattr(so, "yolo_ttl_cap", lambda: 0)
        monkeypatch.setattr(type(so.safety_override()), "_bounded_cap", lambda self: 3600)
        assert _boot_and_arm() is None
        assert not so.safety_override().is_active()

    def test_a_grant_the_owner_turns_on_during_the_restore_is_not_replaced(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot_and_arm()
        _grant(600)
        _new_process()
        turned_on: list = []
        permits = so.yolo_policy_permits

        def _policy_read_while_owner_turns_on() -> bool:
            # Past the restore's own "a grant is live" check, before its commit.
            if not turned_on:
                turned_on.append(None)
                turned_on[0] = so.safety_override().activate("slack", 7200)
            return permits()

        monkeypatch.setattr(so, "yolo_policy_permits", _policy_read_while_owner_turns_on)
        _boot_and_arm()
        assert turned_on and turned_on[0].active
        override = so.safety_override()
        assert override.is_active() and override._source == "slack"
        # The owner's 2h grant stands, not the restored 10 min one.
        assert override.remaining_secs() > 3600

    def test_a_clock_that_moved_back_restores_nothing(self, home: Path) -> None:
        _boot_and_arm()
        _grant(600)
        body = _yolo_body(home)
        body["activated_at"] = time.time() + 3600
        kept_grants.write_record(kept_grants.YOLO_RECORD, "yolo", body)
        _new_process()
        assert _boot_and_arm() is None
        assert not so.safety_override().is_active()

    def test_an_off_switch_before_the_boot_restore_ran_wins(self, home: Path) -> None:
        # The owner picks Normal once the server accepts requests, before the
        # deferred restore runs: nothing is live yet, and nothing may come back.
        _boot_and_arm()
        _grant(600)
        _new_process()
        so.safety_override().deactivate("dashboard")
        assert _boot_and_arm() is None
        assert not so.safety_override().is_active()

    def test_an_off_switch_before_the_restore_survives_a_crash(self, home: Path) -> None:
        # Normal picked before the boot restored anything, then the process dies:
        # the next boot must not restore the grant the owner turned off.
        _boot_and_arm()
        _grant(600)
        _new_process()
        so.safety_override().deactivate("dashboard")
        _new_process()
        assert _boot_and_arm() is None
        assert not so.safety_override().is_active()

    def test_an_off_switch_during_the_boot_restore_wins(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The owner picks Normal while the restore is still reading the record: no
        # grant exists yet, and the restore must not turn one on after that pick.
        _boot_and_arm()
        _grant(600)
        _new_process()
        real_read = kept_grants.read_record

        def _read_then_owner_picks_normal(name: str, kind: str):
            body = real_read(name, kind)
            so.safety_override().deactivate("dashboard")
            return body

        monkeypatch.setattr(kept_grants, "read_record", _read_then_owner_picks_normal)
        assert _boot_and_arm() is None
        assert not so.safety_override().is_active()

    def test_turning_it_off_removes_the_record_before_any_queued_write_runs(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A crash right after the user turned YOLO off: the queued jobs never run,
        # so the record must already be gone when the change returns.
        _boot_and_arm()
        _grant(600)
        assert _record_path(home, kept_grants.YOLO_RECORD).exists()
        queued: list = []
        monkeypatch.setattr(so, "_enqueue_job", queued.append)
        so.safety_override().deactivate("dashboard")
        assert queued, "the ordered sync is still queued"
        assert not _record_path(home, kept_grants.YOLO_RECORD).exists()

        _new_process()
        assert _boot_and_arm() is None
        assert not so.safety_override().has_grant()

    def test_a_user_stop_ends_it(self, home: Path) -> None:
        _boot_and_arm()
        _grant(600)
        kept_grants.mark_user_stop("cli")

        _new_process()
        assert _boot_and_arm() is None
        assert not so.safety_override().has_grant()
        assert not _record_path(home, kept_grants.YOLO_RECORD).exists()

    def test_a_tampered_record_restores_nothing(self, home: Path) -> None:
        _boot_and_arm()
        _grant(60)
        path = _record_path(home, kept_grants.YOLO_RECORD)
        envelope = json.loads(path.read_text(encoding="utf-8"))
        envelope["body"]["expires_at"] += 86400
        path.write_text(json.dumps(envelope), encoding="utf-8")

        _new_process()
        assert _boot_and_arm() is None
        assert not so.safety_override().has_grant()

    @pytest.mark.parametrize("source", ["config", "cli"])
    def test_a_declared_grant_is_never_recorded(self, home: Path, source: str) -> None:
        _boot_and_arm()
        so.safety_override().activate_declared(source)
        assert not _record_path(home, kept_grants.YOLO_RECORD).exists()

    def test_turning_it_off_removes_the_record(self, home: Path) -> None:
        _boot_and_arm()
        _grant(600)
        so.safety_override().deactivate("dashboard")
        assert not _record_path(home, kept_grants.YOLO_RECORD).exists()

    def test_nothing_is_recorded_before_the_boot_read_the_previous_record(self, home: Path) -> None:
        _grant(600)
        assert not _record_path(home, kept_grants.YOLO_RECORD).exists()


class TestEveryUserStopMarks:
    def test_kirocrew_stop_marks_and_the_pid_pinned_stop_does_not(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import cli, cli_server

        monkeypatch.setattr(cli_server, "_stop", lambda *a, **k: None)
        monkeypatch.setattr("sys.argv", ["kirocrew", "stop", "--port", "1", "--expect-pid", "2"])
        cli.main()
        assert not _record_path(home, kept_grants.USER_STOP_FILE).exists()

        monkeypatch.setattr("sys.argv", ["kirocrew", "stop"])
        cli.main()
        assert _record_path(home, kept_grants.USER_STOP_FILE).exists()

    def test_the_desktop_stop_and_restart_keeps_the_grants(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # "Stop and restart" of an older gateway is a restart, not a user stop.
        from kiro_crew import cli, cli_server, port_resolution

        stopped: list = []
        monkeypatch.setattr(cli_server, "_stop", lambda *a, **k: stopped.append(a))
        monkeypatch.setattr(port_resolution, "_gateway_owns_port", lambda port: True)
        monkeypatch.setattr("sys.argv", ["kirocrew", "stop", "--port", "5476", "--keeps-grants"])
        cli.main()
        assert stopped
        assert not _record_path(home, kept_grants.USER_STOP_FILE).exists()

    def test_a_port_stop_it_cannot_prove_is_this_homes_still_marks_and_says_so(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Unproven ownership (Windows, a stale run/ file, another home) fails toward
        # ending this home's grants, never toward keeping a stopped gateway's.
        from kiro_crew import cli, cli_server, port_resolution

        mark = _record_path(home, kept_grants.USER_STOP_FILE)
        stopped: list = []
        monkeypatch.setattr(cli_server, "_stop", lambda *a, **k: stopped.append(a))
        monkeypatch.setattr(port_resolution, "_gateway_owns_port", lambda port: False)
        monkeypatch.setattr("sys.argv", ["kirocrew", "stop", "--port", "18977"])
        cli.main()
        assert stopped and mark.exists()
        assert "could not confirm the gateway on port 18977" in capsys.readouterr().out

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body, marks", [({"user_stop": True}, True), ({}, False), (None, False)]
    )
    async def test_the_shutdown_route_marks_only_a_user_stop(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, body, marks: bool
    ) -> None:
        import asyncio

        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        from kiro_crew.dashboard.handlers import core

        # The handler imports the event at call time; a private one is never the
        # process's own, so the stop it schedules ends nothing.
        monkeypatch.setattr("kiro_crew.shutdown_event", asyncio.Event())
        monkeypatch.setattr(core, "_sel", MagicMock())
        app = web.Application()
        app["local_secret"] = "s3cret"
        app.router.add_post("/api/shutdown", core.api_shutdown)
        async with TestClient(TestServer(app)) as client:
            kwargs = {"json": body} if body is not None else {}
            resp = await client.post(
                "/api/shutdown", headers={"X-Local-Secret": "s3cret"}, **kwargs
            )
            assert resp.status == 200
        assert _record_path(home, kept_grants.USER_STOP_FILE).exists() is marks

    def test_ctrl_c_marks_and_sigterm_does_not(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """SIGTERM is what a service manager sends at a host reboot, so it keeps."""
        import asyncio
        import functools

        from kiro_crew.slack import gateway as gw

        monkeypatch.setattr(gw, "platform_compat", MagicMock(name="platform_compat"))
        monkeypatch.setattr(gw, "shutdown_event", MagicMock(name="shutdown_event"))

        def _install() -> dict[object, object]:
            handlers: dict[object, object] = {}
            loop = asyncio.get_running_loop()
            monkeypatch.setattr(
                loop,
                "add_signal_handler",
                lambda sig, cb, *args: handlers.__setitem__(sig, functools.partial(cb, *args)),
            )
            gw.GatewayOrchestrator.__new__(
                gw.GatewayOrchestrator
            )._install_shutdown_signal_handlers()
            return handlers

        async def _drive() -> None:
            _install()[signal.SIGTERM]()
            assert not _record_path(home, kept_grants.USER_STOP_FILE).exists()
            gw.shutdown_event.set.reset_mock()
            _install()[signal.SIGINT]()
            # The shutdown starts at once; the mark is written on its own thread.
            assert gw.shutdown_event.set.called
            await async_wait_until(
                lambda: _record_path(home, kept_grants.USER_STOP_FILE).exists(), off_loop=True
            )
            assert _record_path(home, kept_grants.USER_STOP_FILE).exists()

        asyncio.run(_drive())


class TestTheAgentCannotReachIt:
    def test_the_directory_is_masked_precreated_and_unaliasable(self) -> None:
        from kiro_crew import sandbox

        leaf = kept_grants.KEPT_GRANTS_LEAF
        assert leaf in sandbox._CREW_HIDDEN_LEAVES
        assert leaf in sandbox._CREW_PRECREATE_HIDDEN_DIR_LEAVES
        assert leaf in sandbox._CREW_NO_ALIAS_LEAVES
        assert leaf not in sandbox._CREW_READONLY_LEAVES
        assert leaf not in sandbox._CREW_SANDBOX_VISIBLE_LEAVES

    def test_the_file_tools_refuse_it(self, home: Path) -> None:
        from kiro_crew import security

        crew = Path.home() / ".kiro" / "crew" / kept_grants.KEPT_GRANTS_LEAF
        assert security.is_sensitive_path(str(crew / kept_grants.YOLO_RECORD))
        assert security.is_sensitive_path(str(crew / kept_grants.USER_STOP_FILE))


class _Held:
    """A record rename or unlink that fails like a file another process holds open.

    The first *times* tries on the record raise ``PermissionError`` (*code* EACCES,
    which is what ``OSError`` builds for it; another *code* is no hold); kept-grants
    sleeps on this thread are recorded, not slept, with whether *lock* (when given)
    was held then.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        lock: threading.Lock | None = None,
        *,
        times: int,
        winerror: int = 32,
        windows: bool = True,
        code: int = errno.EACCES,
    ) -> None:
        self.events: list[str] = []
        self.slept_locked: list[bool] = []
        me = threading.get_ident()
        real_replace, real_unlink, real_sleep = os.replace, Path.unlink, time.sleep

        def _refuse(what: str) -> None:
            self.events.append(what)
            assert lock is None or lock.locked()
            if self.events.count(what) <= times:
                exc = OSError(code, "held by another process")
                exc.winerror = winerror
                raise exc

        def _replace(src, dst) -> None:
            if Path(dst).name == "x.json":
                _refuse("rename")
            real_replace(src, dst)

        def _unlink(path: Path, missing_ok: bool = False) -> None:
            if path.name in ("x.json", kept_grants.MIGRATION_RECORD):
                _refuse("unlink")
            real_unlink(path, missing_ok=missing_ok)

        def _sleep(seconds: float) -> None:
            if threading.get_ident() != me:
                real_sleep(seconds)
                return
            assert seconds == kept_grants._HELD_PAUSE_S
            self.slept_locked.append(lock is not None and lock.locked())

        class _Time:
            sleep = staticmethod(_sleep)

            def __getattr__(self, name):
                return getattr(time, name)

        monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
        monkeypatch.setattr(os, "replace", _replace)
        monkeypatch.setattr(Path, "unlink", _unlink)
        monkeypatch.setattr(kept_grants, "time", _Time())


class TestARecordAnotherProcessHoldsOpenOnWindows:
    """A scanner or an indexer holding a record for a moment fails the rename or the
    unlink on Windows. The commit tries again, with the lock let go while it waits."""

    def _commit(self, lock, body, still=lambda: True, published=None):
        def _still() -> bool:
            assert lock.locked()
            return still()

        return kept_grants.commit_then_publish(
            "x.json",
            "chats",
            lambda: body,
            lock=lock,
            still=_still,
            publish=None if published is None else lambda: published.append(1),
        )

    @pytest.mark.parametrize("winerror", [32, 5])
    @pytest.mark.parametrize("times", [1, 3, 9])
    def test_a_short_hold_on_the_rename_is_waited_out(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, winerror: int, times: int
    ) -> None:
        lock = threading.Lock()
        assert self._commit(lock, {"a": 1}) is True
        held = _Held(monkeypatch, lock, times=times, winerror=winerror)
        published: list[int] = []
        assert self._commit(lock, {"a": 2}, published=published) is True
        assert published == [1]
        assert kept_grants.read_record("x.json", "chats") == {"a": 2}
        assert held.events == ["rename"] * (times + 1)
        # Never slept with the lock held: a reader of memory does not wait behind it.
        assert held.slept_locked == [False] * times
        directory = home / kept_grants.KEPT_GRANTS_LEAF
        assert sorted(p.name for p in directory.iterdir()) == ["x.json"]

    def test_a_short_hold_on_the_unlink_is_waited_out(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lock = threading.Lock()
        assert self._commit(lock, {"a": 1}) is True
        held = _Held(monkeypatch, lock, times=2)
        assert self._commit(lock, None) is True
        assert not _record_path(home, "x.json").exists()
        assert held.events == ["unlink"] * 3
        assert held.slept_locked == [False, False]

    def test_a_cancelled_yolo_move_does_not_come_back_after_a_short_hold(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import yolo_migration

        yolo_migration._reset_for_tests()
        try:
            assert yolo_migration.mark("test") is True
            held = _Held(monkeypatch, times=1)
            assert yolo_migration.cancel() is True
            assert held.events == ["unlink", "unlink"]
            assert len(held.slept_locked) == 1
            assert not _record_path(home, kept_grants.MIGRATION_RECORD).exists()
            yolo_migration._reset_for_tests()  # a restart reads the record again
            assert yolo_migration.pending() is False
        finally:
            yolo_migration._reset_for_tests()

    def test_a_hold_that_outlasts_the_tries_refuses_the_change(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        lock = threading.Lock()
        assert self._commit(lock, {"a": 1}) is True
        held = _Held(monkeypatch, lock, times=10**6)
        published: list[int] = []
        with caplog.at_level("WARNING", logger="kiro_crew.kept_grants"):
            assert self._commit(lock, {"a": 2, "wider": True}, published=published) is False
        # Fails closed: nothing published, and the record still holds the old grant.
        assert published == []
        assert kept_grants.read_record("x.json", "chats") == {"a": 1}
        assert held.events == ["rename"] * kept_grants._HELD_TRIES
        assert held.slept_locked == [False] * (kept_grants._HELD_TRIES - 1)
        mine = [r.getMessage() for r in caplog.records if r.name == kept_grants.logger.name]
        assert mine == ["kept grants: could not commit x.json"]

    def test_a_change_that_went_stale_during_the_wait_never_lands(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lock = threading.Lock()
        assert self._commit(lock, {"a": 1}) is True
        held = _Held(monkeypatch, lock, times=10**6)
        # Current for the body read and the first try, stale from the second try on.
        answers = iter([True, True])
        published: list[int] = []
        outcome = self._commit(
            lock, {"a": 2}, still=lambda: next(answers, False), published=published
        )
        assert outcome is kept_grants.STALE
        assert published == []
        assert held.events == ["rename"]  # *still* is asked before every try
        assert kept_grants.read_record("x.json", "chats") == {"a": 1}
        directory = home / kept_grants.KEPT_GRANTS_LEAF
        assert sorted(p.name for p in directory.iterdir()) == ["x.json"]

    @pytest.mark.parametrize("case", ["posix", "event_loop", "not_a_hold"])
    def test_one_try_and_no_sleep_where_main_had_one(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, case: str
    ) -> None:
        import asyncio

        lock = threading.Lock()
        assert self._commit(lock, {"a": 1}) is True
        held = _Held(
            monkeypatch,
            lock,
            times=1,
            windows=case != "posix",
            code=errno.EIO if case == "not_a_hold" else errno.EACCES,
        )
        if case == "event_loop":

            async def _on_the_loop() -> bool | None:
                return self._commit(lock, {"a": 2})

            outcome = asyncio.run(_on_the_loop())
        else:
            outcome = self._commit(lock, {"a": 2})
        assert outcome is False
        assert held.events == ["rename"]
        assert held.slept_locked == []
        assert kept_grants.read_record("x.json", "chats") == {"a": 1}

    def test_removing_a_file_that_is_not_there_logs_nothing(
        self,
        home: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level("DEBUG", logger="kiro_crew.kept_grants"):
            kept_grants._remove(_record_path(home, "absent.json"))
            assert kept_grants.remove_record("absent.json") is True
            assert kept_grants.commit_then_publish(
                "absent.json", "chats", lambda: None, lock=threading.Lock(), still=lambda: True
            )
        assert [r for r in caplog.records if r.name == kept_grants.logger.name] == []

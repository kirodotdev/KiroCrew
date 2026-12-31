"""The login-host record follows a lost loopback listener from the moment it dies.

A Windows gateway's listener can die while the process lives on, and its guard
then retries the bind for a while before it gives up. Through those retries the
freed address may already be another process's, so ``localhost`` can reach that
process. The record (``run_marker.write_login_host``) is what clients read to know
the name is shared, so it changes as soon as either listener is lost, a rebind that
binds the address again restores it, and a record that cannot be written is
treated as a failed withdrawal.
"""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.dashboard import server as dashboard_server
from kiro_crew.instances import run_marker

PORT = 7813


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "_config_dir_memo", None, raising=False)
    return tmp_path


class _Guard:
    """Stands in for ListenerGuard and keeps the hooks each arm passed it."""

    armed: dict[str, dict] = {}

    def __init__(self, _runner, site, *_args, **kwargs):
        _Guard.armed[site.which] = kwargs

    def arm(self) -> None:
        pass


def _site(which: str) -> MagicMock:
    site = MagicMock()
    site.which = which
    site._server.sockets = [object()]
    return site


def _armed_gateway(
    monkeypatch: pytest.MonkeyPatch, primary: str, secondary: str
) -> SimpleNamespace:
    """Both guards armed, both sidecars claimed, every withdrawal landing."""
    monkeypatch.setattr(dashboard_server.platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(dashboard_server, "ListenerGuard", _Guard)
    monkeypatch.setattr(dashboard_server, "_withdraw_listener_sidecar", lambda s, which: True)
    monkeypatch.setattr(dashboard_server, "_republish_listener_sidecar", lambda s, which: None)
    _Guard.armed = {}
    state = SimpleNamespace()
    dashboard_server._note_listener_sidecar(state, "primary", PORT, primary, "s")
    dashboard_server._note_listener_sidecar(state, "secondary", PORT, secondary, "s")
    dashboard_server._arm_listener_guard(state, MagicMock(), _site("primary"))
    loop = dashboard_server.SecondaryLoopback(address=secondary, site=_site("secondary"))
    dashboard_server._arm_secondary_listener_guard(state, MagicMock(), loop, PORT)
    return state


@pytest.mark.parametrize(("primary", "secondary"), [("127.0.0.1", "::1"), ("::1", "127.0.0.1")])
@pytest.mark.parametrize("lost", ["primary", "secondary"])
def test_a_lost_listener_records_the_held_literal_at_once(
    home: Path, monkeypatch: pytest.MonkeyPatch, primary: str, secondary: str, lost: str
) -> None:
    _armed_gateway(monkeypatch, primary, secondary)
    held = secondary if lost == "primary" else primary

    assert _Guard.armed[lost]["on_listener_lost"]() is True
    # Before any rebind attempt or give-up: the record already names the held literal.
    assert run_marker.read_login_host(PORT) == held


def test_a_rebind_restores_the_record_from_what_is_still_down(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _armed_gateway(monkeypatch, "127.0.0.1", "::1")
    _Guard.armed["secondary"]["on_listener_lost"]()
    _Guard.armed["primary"]["on_listener_lost"]()
    assert run_marker.read_login_host(PORT) == "127.0.0.1"

    _Guard.armed["primary"]["on_listener_restored"]()
    assert run_marker.read_login_host(PORT) == "127.0.0.1", "the second listener is still down"

    _Guard.armed["secondary"]["on_listener_restored"]()
    assert run_marker.read_login_host(PORT) == ""


def test_a_withdrawal_that_did_not_land_writes_no_record(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The guard ends this listener's life on a False; the give-up path owns that case.
    _armed_gateway(monkeypatch, "127.0.0.1", "::1")
    monkeypatch.setattr(dashboard_server, "_withdraw_listener_sidecar", lambda s, which: False)

    assert _Guard.armed["secondary"]["on_listener_lost"]() is False
    assert run_marker.read_login_host(PORT) == ""


@pytest.mark.parametrize("lost", ["primary", "secondary"])
def test_a_record_that_cannot_be_written_fails_the_loss(
    home: Path, monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    _armed_gateway(monkeypatch, "127.0.0.1", "::1")
    monkeypatch.setattr(
        dashboard_server.run_marker, "write_login_host", lambda port, address: False
    )

    assert _Guard.armed[lost]["on_listener_lost"]() is False


def test_a_give_up_whose_record_cannot_be_written_exits(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secondary = dashboard_server.SecondaryLoopback(address="::1", site=MagicMock())
    state = SimpleNamespace(_listener_guard=MagicMock(), _secondary_listener_guard=None)
    monkeypatch.setattr(dashboard_server, "_withdraw_listener_sidecar", lambda s, which: True)
    monkeypatch.setattr(
        dashboard_server.run_marker, "write_login_host", lambda port, address: False
    )

    dashboard_server._secondary_listener_given_up(state, PORT, secondary, "rebind refused")

    state._listener_guard.request_exit.assert_called_once()


def test_write_login_host_reports_a_failed_write(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run_marker.write_login_host(PORT, "127.0.0.1") is True

    def refuse(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(run_marker, "atomic_write", refuse)
    assert run_marker.write_login_host(PORT, "::1") is False


def _single_family_gateway(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Boot refused ``[::1]``: only the primary is guarded, and boot wrote the record."""
    monkeypatch.setattr(dashboard_server.platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(dashboard_server, "ListenerGuard", _Guard)
    monkeypatch.setattr(dashboard_server, "_withdraw_listener_sidecar", lambda s, which: True)
    monkeypatch.setattr(dashboard_server, "_republish_listener_sidecar", lambda s, which: None)
    _Guard.armed = {}
    state = SimpleNamespace()
    dashboard_server._note_listener_sidecar(state, "primary", PORT, "127.0.0.1", "s")
    dashboard_server._arm_listener_guard(state, MagicMock(), _site("primary"))
    run_marker.write_login_host(PORT, "127.0.0.1")
    return state


def test_a_single_family_gateway_never_names_the_address_it_never_held(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _single_family_gateway(monkeypatch)

    _Guard.armed["primary"]["on_listener_lost"]()
    # Naming ::1 would send links straight to the process that holds it.
    assert run_marker.read_login_host(PORT) == "127.0.0.1"


def test_a_single_family_gateway_keeps_boots_record_after_a_rebind(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _single_family_gateway(monkeypatch)

    _Guard.armed["primary"]["on_listener_lost"]()
    _Guard.armed["primary"]["on_listener_restored"]()
    # The other process still holds ::1, so the warning stays.
    assert run_marker.read_login_host(PORT) == "127.0.0.1"


def test_with_both_listeners_down_the_record_is_left_as_it_was(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _armed_gateway(monkeypatch, "127.0.0.1", "::1")
    _Guard.armed["secondary"]["on_listener_lost"]()
    _Guard.armed["primary"]["on_listener_lost"]()
    # The last record named the literal held until then, never the lost address of the other.
    assert run_marker.read_login_host(PORT) == "127.0.0.1"


@pytest.mark.parametrize("hook", ["on_listener_lost", "on_listener_restored"])
def test_another_guard_cannot_change_the_record_while_one_writes_it(
    home: Path, monkeypatch: pytest.MonkeyPatch, hook: str
) -> None:
    # The two guards run their hooks on separate threads; while one computes and
    # writes the record, the other must wait, or it can erase the newer write.
    state = _armed_gateway(monkeypatch, "127.0.0.1", "::1")
    if hook == "on_listener_restored":
        _Guard.armed["secondary"]["on_listener_lost"]()
    other_got_lock: list[bool] = []
    write = run_marker.write_login_host

    def write_while_another_thread_tries(port: int, address: str) -> bool:
        lock = state._login_host_rlock
        probe = threading.Thread(target=lambda: other_got_lock.append(lock.acquire(blocking=False)))
        probe.start()
        probe.join()
        return write(port, address)

    monkeypatch.setattr(
        dashboard_server.run_marker, "write_login_host", write_while_another_thread_tries
    )

    _Guard.armed["secondary"][hook]()

    assert other_got_lock == [False]


def test_a_given_up_secondary_keeps_the_warning_through_primary_events(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A rebind can bind the secondary and later give up on it; it stays down for good.
    state = _armed_gateway(monkeypatch, "127.0.0.1", "::1")
    _Guard.armed["secondary"]["on_listener_lost"]()
    _Guard.armed["secondary"]["on_listener_restored"]()
    state._listener_guard = MagicMock()
    state._secondary_listener_guard = None
    _Guard.armed["secondary"]["on_give_up"]("rebound but answers nothing")

    _Guard.armed["primary"]["on_listener_lost"]()
    _Guard.armed["primary"]["on_listener_restored"]()

    assert run_marker.read_login_host(PORT) == "127.0.0.1"


def test_a_restore_that_cannot_rewrite_the_record_while_one_is_down_exits(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _armed_gateway(monkeypatch, "127.0.0.1", "::1")
    _Guard.armed["primary"]["on_listener_lost"]()
    _Guard.armed["secondary"]["on_listener_lost"]()
    exits: list[str] = []
    monkeypatch.setattr(
        dashboard_server, "_request_listener_lost_exit", lambda s, reason: exits.append(reason)
    )
    monkeypatch.setattr(
        dashboard_server.run_marker, "write_login_host", lambda port, address: False
    )

    _Guard.armed["primary"]["on_listener_restored"]()

    assert exits, "the record would keep naming the address that is still down"

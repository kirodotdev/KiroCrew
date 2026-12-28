"""ENA allowance counters: ioctl decoding, deltas, and the non-ENA fallbacks."""

from __future__ import annotations

import struct
import sys

import pytest

from kiro_crew.dashboard import ena_limits

_NAMES = [
    "rx_packets",
    "bw_in_allowance_exceeded",
    "bw_out_allowance_exceeded",
    "pps_allowance_exceeded",
    "conntrack_allowance_exceeded",
    "linklocal_allowance_exceeded",
    "conntrack_allowance_available",
]


class _FakeDriver:
    """Answers the three SIOCETHTOOL requests the way the ENA driver does."""

    def __init__(self, values: dict[str, int]) -> None:
        self.values = values
        self.calls = 0

    def __call__(self, _fd: int, request: int, ifreq: bytes) -> bytes:
        assert request == ena_limits._SIOCETHTOOL
        _name, addr = struct.unpack("16sQ", ifreq)
        buf = self._buffers[addr]
        cmd = struct.unpack_from("I", buf)[0]
        self.calls += 1
        if cmd == ena_limits._ETHTOOL_GSSET_INFO:
            struct.pack_into("I", buf, 16, len(_NAMES))
        elif cmd == ena_limits._ETHTOOL_GSTRINGS:
            for i, name in enumerate(_NAMES):
                struct.pack_into("32s", buf, 12 + i * 32, name.encode())
        elif cmd == ena_limits._ETHTOOL_GSTATS:
            for i, name in enumerate(_NAMES):
                struct.pack_into("Q", buf, 8 + i * 8, self.values.get(name, 0))
        else:  # pragma: no cover - a new request would be a bug in the module
            raise AssertionError(cmd)
        return ifreq

    _buffers: dict[int, object] = {}


@pytest.fixture
def driver(monkeypatch: pytest.MonkeyPatch) -> _FakeDriver:
    fake = _FakeDriver(
        {
            "bw_in_allowance_exceeded": 5,
            "pps_allowance_exceeded": 100,
            "conntrack_allowance_available": 9000,
        }
    )
    real = ena_limits._ethtool

    def ethtool(sock, iface, buf):  # type: ignore[no-untyped-def]
        _FakeDriver._buffers[buf.buffer_info()[0]] = buf
        import fcntl

        monkeypatch.setattr(fcntl, "ioctl", fake)
        real(sock, iface, buf)

    monkeypatch.setattr(ena_limits, "_ethtool", ethtool)
    monkeypatch.setattr(ena_limits, "default_route_iface", lambda: "eth0")
    monkeypatch.setattr(ena_limits, "iface_driver", lambda _i: "ena")
    monkeypatch.setattr(sys, "platform", "linux")
    return fake


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_reads_counters_through_the_ioctl(driver: _FakeDriver) -> None:
    stats = ena_limits.read_ena_stats("eth0")
    assert stats["bw_in_allowance_exceeded"] == 5
    assert stats["pps_allowance_exceeded"] == 100
    assert stats["conntrack_allowance_available"] == 9000
    assert driver.calls == 3


class _Clock:
    """A monotonic clock the test advances by hand."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _probe(clock: _Clock) -> ena_limits.EnaLimitsProbe:
    return ena_limits.EnaLimitsProbe(clock=clock, wall=lambda: 1_798_400_000.0)


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_first_sample_is_the_baseline(driver: _FakeDriver) -> None:
    first = _probe(_Clock()).sample()
    assert first is not None
    assert first["iface"] == "eth0"
    # Counters run from boot: the first sample is the baseline, not throttling.
    assert first["pps_delta"] == 0 and first["pps_since_start"] == 0
    assert first["window_s"] == 0.0
    assert first["since_epoch"] == 1_798_400_000.0
    assert first["conntrack_available"] == 9000


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_two_callers_in_one_window_both_see_the_spike(driver: _FakeDriver) -> None:
    clock = _Clock()
    probe = _probe(clock)
    probe.sample()
    clock.t += 2
    driver.values["pps_allowance_exceeded"] = 142
    # The topbar polls first; with a per-call delta the page would then read 0.
    topbar = probe.sample()
    clock.t += 2
    page = probe.sample()
    assert topbar is not None and page is not None
    assert topbar["pps_delta"] == 42
    assert page["pps_delta"] == 42
    assert page["window_s"] == 4.0


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_a_spike_older_than_the_window_leaves_now_but_stays_in_the_total(
    driver: _FakeDriver,
) -> None:
    clock = _Clock()
    probe = _probe(clock)
    probe.sample()
    clock.t += 2
    driver.values["pps_allowance_exceeded"] = 142
    probe.sample()
    for _ in range(7):  # 14 s of quiet samples every 2 s
        clock.t += 2
        out = probe.sample()
    assert out is not None
    assert out["pps_delta"] == 0
    assert out["pps_since_start"] == 42
    assert out["window_s"] == ena_limits.EnaLimitsProbe.WINDOW_S


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_a_sparse_poll_reports_the_span_it_covers(driver: _FakeDriver) -> None:
    clock = _Clock()
    probe = _probe(clock)
    probe.sample()
    clock.t += 60  # only a slow poller in between
    driver.values["pps_allowance_exceeded"] = 107
    out = probe.sample()
    assert out is not None
    assert out["pps_delta"] == 7
    assert out["window_s"] == 60.0


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_counter_reset_never_goes_negative(driver: _FakeDriver) -> None:
    probe = _probe(_Clock())
    probe.sample()
    driver.values["pps_allowance_exceeded"] = 3  # driver reloaded
    out = probe.sample()
    assert out is not None
    assert out["pps_delta"] == 0 and out["pps_since_start"] == 0


def test_non_ena_interface_turns_the_probe_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(ena_limits, "default_route_iface", lambda: "eth0")
    monkeypatch.setattr(ena_limits, "iface_driver", lambda _i: "virtio_net")
    probe = ena_limits.EnaLimitsProbe()
    assert probe.sample() is None
    assert probe._disabled


def test_ioctl_failure_turns_the_probe_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(ena_limits, "default_route_iface", lambda: "eth0")
    monkeypatch.setattr(ena_limits, "iface_driver", lambda _i: "ena")

    def boom(_iface: str) -> dict[str, int]:
        raise OSError("Operation not supported")

    monkeypatch.setattr(ena_limits, "read_ena_stats", boom)
    probe = ena_limits.EnaLimitsProbe()
    assert probe.sample() is None
    assert probe.sample() is None  # stays off, no retry storm


def test_never_probes_off_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")

    def must_not_run() -> str:
        raise AssertionError("route lookup on a non-Linux host")

    monkeypatch.setattr(ena_limits, "default_route_iface", must_not_run)
    assert ena_limits.EnaLimitsProbe().sample() is None


def test_default_route_iface_reads_proc_route(tmp_path) -> None:  # type: ignore[no-untyped-def]
    route = tmp_path / "route"
    route.write_text(
        "Iface\tDestination\tGateway\tFlags\n"
        "docker0\t000011AC\t00000000\t0001\n"
        "ens5\t00000000\t0100000A\t0003\n"
    )
    assert ena_limits.default_route_iface(str(route)) == "ens5"
    assert ena_limits.default_route_iface(str(tmp_path / "missing")) is None

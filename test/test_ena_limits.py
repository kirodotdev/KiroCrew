"""ENA allowance counters: ioctl decoding, deltas, and the non-ENA fallbacks."""

from __future__ import annotations

import ctypes
import errno
import mmap
import os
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
        self.names = list(_NAMES)
        self.calls = 0
        #: Answer this request with a count of 0, as a kernel does when the
        #: driver's statistic count changed since ETHTOOL_GSSET_INFO.
        self.mismatch_on: int | None = None
        #: Fail this request with EFAULT, as a kernel does when its answer
        #: outgrew the payload and ran into the guard page.
        self.fault_on: int | None = None

    def __call__(self, _fd: int, request: int, ifreq: bytes) -> bytes:
        assert request == ena_limits._SIOCETHTOOL
        _name, addr = struct.unpack("16sP", ifreq)
        cmd = struct.unpack("I", ctypes.string_at(addr, 4))[0]
        self.calls += 1
        if cmd == self.fault_on:
            self.fault_on = None
            raise OSError(errno.EFAULT, os.strerror(errno.EFAULT))
        if cmd == self.mismatch_on:
            self.mismatch_on = None
            self._write("I", addr + (8 if cmd == ena_limits._ETHTOOL_GSTRINGS else 4), 0)
            return ifreq
        if cmd == ena_limits._ETHTOOL_GSSET_INFO:
            self._write("I", addr + 16, len(self.names))
        elif cmd == ena_limits._ETHTOOL_GSTRINGS:
            for i, name in enumerate(self.names):
                self._write("32s", addr + 12 + i * 32, name.encode())
        elif cmd == ena_limits._ETHTOOL_GSTATS:
            for i, name in enumerate(self.names):
                self._write("Q", addr + 8 + i * 8, self.values.get(name, 0))
        else:  # pragma: no cover - a new request would be a bug in the module
            raise AssertionError(cmd)
        return ifreq

    @staticmethod
    def _write(fmt: str, addr: int, value: int | bytes) -> None:
        data = struct.pack(fmt, value)
        ctypes.memmove(addr, data, len(data))


@pytest.fixture
def driver(monkeypatch: pytest.MonkeyPatch) -> _FakeDriver:
    import fcntl  # POSIX only; every test using this fixture skips Windows.

    fake = _FakeDriver(
        {
            "bw_in_allowance_exceeded": 5,
            "pps_allowance_exceeded": 100,
            "conntrack_allowance_available": 9000,
        }
    )
    monkeypatch.setattr(fcntl, "ioctl", fake)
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


@pytest.mark.skipif(sys.platform != "linux", reason="reads /dev/zero into a guarded mapping")
@pytest.mark.parametrize("size", [100, mmap.PAGESIZE, mmap.PAGESIZE + 8])
def test_a_kernel_write_past_the_payload_stops_at_the_guard(size: int) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    libc.read.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
    libc.read.restype = ctypes.c_ssize_t
    fd = os.open("/dev/zero", os.O_RDONLY)
    try:
        with ena_limits._guarded_payload(b"\xff" * size) as addr:
            assert ctypes.string_at(addr, size) == b"\xff" * size
            assert libc.read(fd, addr, size + 64) == size
            assert ctypes.string_at(addr, size) == bytes(size)
            assert libc.read(fd, addr + size, 64) == -1
            assert ctypes.get_errno() == errno.EFAULT
    finally:
        os.close(fd)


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
def test_a_driver_reload_keeps_what_was_already_counted(driver: _FakeDriver) -> None:
    clock = _Clock()
    probe = _probe(clock)
    probe.sample()  # pps 100: the baseline
    clock.t += 2
    driver.values["pps_allowance_exceeded"] = 142
    probe.sample()
    clock.t += 2
    driver.values["pps_allowance_exceeded"] = 3  # driver reloaded, then 3 more
    out = probe.sample()
    assert out is not None
    # 42 before the reload plus 3 after it; never back to zero, never negative.
    assert out["pps_since_start"] == 45
    assert out["pps_delta"] == 45
    assert out["since_epoch"] == 1_798_400_000.0


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_a_reload_seen_on_one_counter_restarts_them_all(driver: _FakeDriver) -> None:
    clock = _Clock()
    probe = _probe(clock)
    driver.values["bw_out_allowance_exceeded"] = 7
    probe.sample()  # pps 100, bw_out 7: the baseline
    clock.t += 2
    driver.values["pps_allowance_exceeded"] = 0
    # bw_out restarted too, and has already counted 7 packets again.
    out = probe.sample()
    assert out is not None
    assert out["bw_out_since_start"] == 7 and out["bw_out_delta"] == 7
    assert out["pps_since_start"] == 0 and out["pps_delta"] == 0


def _zero_reading(driver: _FakeDriver) -> dict[str, int]:
    """What the driver answers while its device query fails: every metric zero."""
    saved = dict(driver.values)
    driver.values.clear()
    driver.values["conntrack_allowance_available"] = 0
    return saved


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_an_all_zero_reading_between_good_ones_is_held(driver: _FakeDriver) -> None:
    clock = _Clock()
    probe = _probe(clock)
    probe.sample()  # pps 100: the baseline
    clock.t += 2
    good = _zero_reading(driver)
    held = probe.sample()
    # The section stays, without a gauge the failed query did not really read.
    assert held is not None
    assert held["pps_delta"] == 0 and held["pps_since_start"] == 0
    assert "conntrack_available" not in held
    clock.t += 2
    driver.values.update(good)
    out = probe.sample()
    assert out is not None
    assert out["pps_delta"] == 0 and out["pps_since_start"] == 0
    assert out["bw_in_since_start"] == 0
    assert out["conntrack_available"] == 9000


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_an_all_zero_reading_without_a_gauge_adds_nothing(driver: _FakeDriver) -> None:
    clock = _Clock()
    probe = _probe(clock)
    driver.names.remove("conntrack_allowance_available")
    probe.sample()  # pps 100: the baseline
    clock.t += 2
    good = _zero_reading(driver)
    held = probe.sample()
    assert held is not None and held["pps_since_start"] == 0
    clock.t += 2
    driver.values.update(good)
    out = probe.sample()
    assert out is not None
    assert out["pps_delta"] == 0 and out["pps_since_start"] == 0
    assert out["bw_in_since_start"] == 0


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_a_held_reading_keeps_the_totals_and_the_window(driver: _FakeDriver) -> None:
    clock = _Clock()
    probe = _probe(clock)
    probe.sample()  # pps 100: the baseline
    clock.t += 2
    driver.values["pps_allowance_exceeded"] = 142
    probe.sample()
    good = _zero_reading(driver)
    for _ in range(10):  # 20 s of failed queries
        clock.t += 2
        held = probe.sample()
        assert held is not None and held["pps_since_start"] == 42
    clock.t += 2
    driver.values.update(good)
    driver.values["pps_allowance_exceeded"] = 150
    out = probe.sample()
    assert out is not None
    assert out["pps_since_start"] == 50
    # The 8 may have come at any time since the last counted reading.
    assert out["pps_delta"] == 8 and out["window_s"] == 22.0


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_a_zero_gauge_on_a_never_throttled_host_is_reported(driver: _FakeDriver) -> None:
    clock = _Clock()
    probe = _probe(clock)
    driver.values = {"conntrack_allowance_available": 9000}
    probe.sample()  # every counter 0: the baseline
    clock.t += 2
    driver.values["conntrack_allowance_available"] = 0
    out = probe.sample()
    assert out is not None
    assert out["conntrack_available"] == 0
    assert out["conntrack_since_start"] == 0


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
@pytest.mark.parametrize("before", [100, 3], ids=["climbs-below", "climbs-past"])
def test_a_reload_that_stays_at_zero_counts_its_climb_from_zero(
    driver: _FakeDriver, before: int
) -> None:
    clock = _Clock()
    probe = _probe(clock)
    driver.values = {
        "pps_allowance_exceeded": before,
        "conntrack_allowance_available": 9000,
    }
    probe.sample()
    driver.values["pps_allowance_exceeded"] = 0  # reloaded: the gauge is still good
    for _ in range(3):
        clock.t += 2
        quiet = probe.sample()
        assert quiet is not None
        assert quiet["pps_since_start"] == 0 and quiet["conntrack_available"] == 9000
    clock.t += 2
    driver.values["pps_allowance_exceeded"] = 5
    out = probe.sample()
    assert out is not None
    # Counted from zero even once the counter is past its value before the reload.
    assert out["pps_since_start"] == 5


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_an_all_zero_first_reading_is_not_the_baseline(driver: _FakeDriver) -> None:
    clock = _Clock()
    probe = _probe(clock)
    good = _zero_reading(driver)
    assert probe.sample() is None
    clock.t += 2
    driver.values.update(good)
    first = probe.sample()
    assert first is not None and first["pps_since_start"] == 0
    clock.t += 2
    driver.values["pps_allowance_exceeded"] = 104
    out = probe.sample()
    assert out is not None and out["pps_since_start"] == 4


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_a_counter_newer_than_the_window_reference_reports_its_increase(
    driver: _FakeDriver,
) -> None:
    clock = _Clock()
    probe = _probe(clock)
    driver.names.remove("pps_allowance_exceeded")
    first = probe.sample()
    assert first is not None and "pps_delta" not in first
    clock.t += 2
    driver.names.append("pps_allowance_exceeded")  # reads 100: its baseline
    appeared = probe.sample()
    assert appeared is not None and appeared["pps_delta"] == 0
    clock.t += 2
    driver.values["pps_allowance_exceeded"] = 107
    out = probe.sample()
    assert out is not None
    assert out["window_s"] == 4.0  # the reference predates the counter
    assert out["pps_delta"] == 7 and out["pps_since_start"] == 7


def test_non_ena_interface_turns_the_probe_off_and_retries_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    lookups: list[int] = []

    def route() -> str:
        lookups.append(1)
        return "eth0"

    monkeypatch.setattr(ena_limits, "default_route_iface", route)
    monkeypatch.setattr(ena_limits, "iface_driver", lambda _i: "virtio_net")
    clock = _Clock()
    probe = _probe(clock)
    assert probe.sample() is None
    clock.t += 1
    assert probe.sample() is None  # inside the backoff: no lookup
    assert len(lookups) == 1
    clock.t += ena_limits.EnaLimitsProbe.RETRY_MIN_S
    assert probe.sample() is None
    assert len(lookups) == 2


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_a_route_that_appears_after_boot_is_picked_up(
    driver: _FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    route: list[str | None] = [None]  # no default route yet, as just after boot
    monkeypatch.setattr(ena_limits, "default_route_iface", lambda: route[0])
    clock = _Clock()
    probe = _probe(clock)
    assert probe.sample() is None
    route[0] = "eth0"
    clock.t += ena_limits.EnaLimitsProbe.RETRY_MIN_S
    out = probe.sample()
    assert out is not None and out["iface"] == "eth0"


def test_ioctl_failure_backs_off_then_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(ena_limits, "default_route_iface", lambda: "eth0")
    monkeypatch.setattr(ena_limits, "iface_driver", lambda _i: "ena")
    reads: list[int] = []

    def boom(_iface: str) -> dict[str, int]:
        reads.append(1)
        raise OSError("Too many open files")

    monkeypatch.setattr(ena_limits, "read_ena_stats", boom)
    clock = _Clock()
    probe = _probe(clock)
    assert probe.sample() is None
    assert probe.sample() is None  # no retry storm inside the backoff
    assert len(reads) == 1
    clock.t += ena_limits.EnaLimitsProbe.RETRY_MIN_S
    assert probe.sample() is None
    assert len(reads) == 2
    # The backoff doubles, bounded by RETRY_MAX_S.
    clock.t += ena_limits.EnaLimitsProbe.RETRY_MIN_S
    assert probe.sample() is None
    assert len(reads) == 2
    for _ in range(10):
        clock.t += ena_limits.EnaLimitsProbe.RETRY_MAX_S
        probe.sample()
    assert probe._backoff == ena_limits.EnaLimitsProbe.RETRY_MAX_S


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_a_transient_failure_keeps_the_history(
    driver: _FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _Clock()
    probe = _probe(clock)
    probe.sample()
    clock.t += 2
    driver.values["pps_allowance_exceeded"] = 142
    probe.sample()
    real = ena_limits.read_ena_stats

    def once(_iface: str) -> dict[str, int]:
        raise OSError("Too many open files")

    monkeypatch.setattr(ena_limits, "read_ena_stats", once)
    clock.t += 2
    assert probe.sample() is None
    monkeypatch.setattr(ena_limits, "read_ena_stats", real)
    clock.t += ena_limits.EnaLimitsProbe.RETRY_MIN_S
    out = probe.sample()
    assert out is not None
    assert out["pps_since_start"] == 42
    assert out["since_epoch"] == 1_798_400_000.0


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
def test_a_moved_default_route_starts_a_new_baseline(
    driver: _FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    route = ["eth0"]
    monkeypatch.setattr(ena_limits, "default_route_iface", lambda: route[0])
    clock = _Clock()
    wall = [1_798_400_000.0]
    probe = ena_limits.EnaLimitsProbe(clock=clock, wall=lambda: wall[0])
    probe.sample()
    clock.t += 2
    driver.values["pps_allowance_exceeded"] = 142
    assert probe.sample()["pps_since_start"] == 42  # type: ignore[index]
    route[0] = "eth1"  # the default route moved to another ENI
    wall[0] += 120
    clock.t += ena_limits.EnaLimitsProbe.RECHECK_S
    out = probe.sample()
    assert out is not None
    assert out["iface"] == "eth1"
    assert out["pps_since_start"] == 0 and out["pps_delta"] == 0
    assert out["since_epoch"] == 1_798_400_120.0


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
@pytest.mark.parametrize(
    "request_cmd",
    [ena_limits._ETHTOOL_GSTRINGS, ena_limits._ETHTOOL_GSTATS],
    ids=["names", "values"],
)
def test_a_changed_statistic_count_discards_only_that_reading(
    driver: _FakeDriver, request_cmd: int
) -> None:
    with pytest.raises(ena_limits.StatsChangedError):
        driver.mismatch_on = request_cmd
        ena_limits.read_ena_stats("eth0")
    clock = _Clock()
    probe = _probe(clock)
    probe.sample()
    clock.t += 2
    driver.values["pps_allowance_exceeded"] = 142
    driver.mismatch_on = request_cmd
    assert probe.sample() is None  # not zeros: the reading is unusable
    out = probe.sample()  # the next one is read afresh, with no backoff
    assert out is not None
    assert out["pps_since_start"] == 42


@pytest.mark.skipif(sys.platform == "win32", reason="SIOCETHTOOL is Linux-only")
@pytest.mark.parametrize(
    "request_cmd",
    [ena_limits._ETHTOOL_GSTRINGS, ena_limits._ETHTOOL_GSTATS],
    ids=["names", "values"],
)
def test_an_answer_that_hits_the_guard_discards_only_that_reading(
    driver: _FakeDriver, request_cmd: int
) -> None:
    driver.fault_on = request_cmd
    with pytest.raises(ena_limits.StatsChangedError):
        ena_limits.read_ena_stats("eth0")
    probe = _probe(_Clock())
    driver.fault_on = request_cmd
    assert probe.sample() is None
    assert probe.sample() is not None  # same instant: no backoff


def test_never_probes_off_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")

    def must_not_run() -> str:
        raise AssertionError("route lookup on a non-Linux host")

    monkeypatch.setattr(ena_limits, "default_route_iface", must_not_run)
    assert ena_limits.EnaLimitsProbe().sample() is None


_V4_HEADER = "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n"


def _v4(iface: str, dest: str, flags: str, metric: int, mask: str) -> str:
    return f"{iface}\t{dest}\t0100000A\t{flags}\t0\t0\t{metric}\t{mask}\t0\t0\t0\n"


def _v6(iface: str, dest: str, plen: str, metric: int, flags: str, src_len: str = "00") -> str:
    zero = "0" * 32
    return (
        f"{dest} {plen} {zero} {src_len} {zero} {metric:08x} 00000001 00000000 "
        f"{flags} {iface:>8}\n"
    )


def test_default_route_iface_reads_proc_route(tmp_path) -> None:  # type: ignore[no-untyped-def]
    route = tmp_path / "route"
    route.write_text(
        _V4_HEADER
        + _v4("docker0", "000011AC", "0001", 0, "0000FFFF")
        + _v4("ens6", "00000000", "0003", 513, "00000000")
        + _v4("ens5", "00000000", "0003", 512, "00000000")
    )
    missing = str(tmp_path / "missing")
    # Two ENIs with default routes: the lowest metric wins, not the first row.
    assert ena_limits.default_route_iface(str(route), missing) == "ens5"
    assert ena_limits.default_route_iface(missing, missing) is None


def test_a_split_or_down_route_is_not_the_default(tmp_path) -> None:  # type: ignore[no-untyped-def]
    route = tmp_path / "route"
    route.write_text(
        _V4_HEADER
        # A VPN's 0.0.0.0/1 split route: destination zero, mask not.
        + _v4("tun0", "00000000", "0003", 0, "00000080")
        + _v4("ens9", "00000000", "0002", 0, "00000000")  # not RTF_UP
        + _v4("ens5", "00000000", "0003", 100, "00000000")
    )
    assert ena_limits.default_route_iface(str(route), str(tmp_path / "missing")) == "ens5"


def test_an_ipv6_only_host_uses_the_ipv6_default(tmp_path) -> None:  # type: ignore[no-untyped-def]
    route = tmp_path / "route"
    route.write_text(_V4_HEADER + _v4("ens5", "0000FEA9", "0001", 0, "0000FFFF"))
    route6 = tmp_path / "ipv6_route"
    zero = "0" * 32
    route6.write_text(
        _v6("ens5", "fe800000000000000000000000000000", "40", 256, "00000001")
        + _v6("lo", zero, "00", 0xFFFFFFFF, "00200200")  # the kernel's reject route
        + _v6("ens5", zero, "00", 1024, "00450003")
    )
    assert ena_limits.default_route_iface(str(route), str(route6)) == "ens5"


def test_a_source_specific_ipv6_route_is_not_the_default(tmp_path) -> None:  # type: ignore[no-untyped-def]
    route6 = tmp_path / "ipv6_route"
    zero = "0" * 32
    route6.write_text(
        _v6("ens6", zero, "00", 100, "00450003", src_len="40")
        + _v6("ens5", zero, "00", 1024, "00450003")
    )
    assert ena_limits.default_route_iface(str(tmp_path / "missing"), str(route6)) == "ens5"


def test_an_undecodable_interface_name_does_not_raise(tmp_path) -> None:  # type: ignore[no-untyped-def]
    route = tmp_path / "route"
    route.write_bytes(
        _V4_HEADER.encode()
        + _v4("X", "00000000", "0003", 0, "00000000")
        .replace("X", "\udcff")
        .encode("utf-8", "surrogateescape")
        + _v4("ens5", "00000000", "0003", 100, "00000000").encode()
    )
    # The unreadable name is skipped; the usable default is still found.
    assert ena_limits.default_route_iface(str(route), str(tmp_path / "missing")) == "ens5"
    route.write_bytes(
        _V4_HEADER.encode()
        + _v4("X", "00000000", "0003", 0, "00000000")
        .replace("X", "\udcff")
        .encode("utf-8", "surrogateescape")
    )
    assert ena_limits.default_route_iface(str(route), str(tmp_path / "missing")) is None


def test_a_failing_probe_never_breaks_the_metrics_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import patch

    from kiro_crew.dashboard import handlers_system

    def boom() -> dict[str, object] | None:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(ena_limits, "sample", boom)
    with (
        patch.object(handlers_system, "_get_static_system_info", return_value={}),
        patch.object(handlers_system, "_local_ip", return_value="127.0.0.1"),
        patch.object(handlers_system.subprocess, "check_output", side_effect=OSError("stub")),
    ):
        handlers_system._metrics_cache.clear()
        handlers_system._metrics_cache_ts = 0.0
        handlers_system._proc_scan_cache = {}
        handlers_system._proc_scan_cache_ts = 0.0
        data = handlers_system._collect_system_metrics()
    assert "net_limits" not in data
    assert "proc_mem_mb" in data  # the rest of the response is still there

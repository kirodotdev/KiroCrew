"""EC2 network-limit counters read from the ENA driver, without ``ethtool``.

An EC2 instance has hard per-instance limits on inbound/outbound bandwidth,
packets per second, tracked connections and link-local traffic (instance
metadata service, DNS, NTP). Going over one queues or drops packets silently:
nothing in throughput, logs or the OS says so. The ENA driver counts every such
packet, per limit, in its ethtool statistics.

``ethtool -S`` is not installed on many AMIs, so this module asks the kernel
for the same statistics through the ``SIOCETHTOOL`` ioctl:

1. ``ETHTOOL_GSSET_INFO`` -- how many statistics the driver exports,
2. ``ETHTOOL_GSTRINGS``   -- their names (32-byte, NUL-padded each),
3. ``ETHTOOL_GSTATS``     -- their current ``u64`` values.

``ETHTOOL_GSTATS`` needs no privilege, so the gateway reads it as the owner.
Every sample makes all three requests, so a driver whose statistic count
changes (``ethtool -L`` changing the queue count) is read afresh each time.
Many kernels write the driver's current count of entries whatever count the
request named, so each payload ends at an inaccessible guard page: a count that
grew in between fails the request instead of overwriting the gateway's memory.
Only the interface carrying the default route (IPv4, else IPv6) is read, and
only when its driver is ``ena``. The interface is looked up again every
:data:`EnaLimitsProbe.RECHECK_S` seconds, and a failed lookup or read is
retried with a bounded backoff, so a host without ENA (non-EC2 Linux) costs a
route-table read every few minutes. Off Linux the probe never runs.
"""

from __future__ import annotations

import ctypes
import errno
import logging
import mmap
import os
import socket
import struct
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager

logger = logging.getLogger(__name__)

_SIOCETHTOOL = 0x8946
_ETHTOOL_GSTRINGS = 0x0000001B
_ETHTOOL_GSTATS = 0x0000001D
_ETHTOOL_GSSET_INFO = 0x00000037
_ETH_SS_STATS = 1
_ETH_GSTRING_LEN = 32
_IFNAMSIZ = 16

#: ENA statistic name -> the key ``/api/system`` reports it under.
#: The ``*_exceeded`` ones are monotonically increasing packet counts.
COUNTERS: dict[str, str] = {
    "bw_in_allowance_exceeded": "bw_in",
    "bw_out_allowance_exceeded": "bw_out",
    "pps_allowance_exceeded": "pps",
    "conntrack_allowance_exceeded": "conntrack",
    "linklocal_allowance_exceeded": "linklocal",
}
#: A gauge (connections still available), reported as-is. Older ENA drivers
#: do not export it, so it is optional.
_GAUGE = "conntrack_allowance_available"

#: Most bytes read from a route table.
_ROUTE_READ_MAX = 65536
#: ``rtentry`` flags, as /proc/net/route and /proc/net/ipv6_route print them.
_RTF_UP = 0x0001
_RTF_REJECT = 0x0200


class StatsChangedError(Exception):
    """The driver's statistic count changed between two requests of one read."""


def _read_route_table(path: str) -> list[list[bytes]]:
    """Rows of a /proc route table split on whitespace; empty when unreadable.

    Read as bytes: an interface name is any bytes the kernel accepted, so
    decoding the whole table could fail on a row this module never uses.
    """
    try:
        # Bounded read: a route table is a few kB, so 64 KiB covers any real
        # host and caps a pathological one.
        with open(path, "rb") as f:
            raw = f.read(_ROUTE_READ_MAX)
    except OSError:
        return []
    return [line.split() for line in raw.splitlines()]


def _iface_name(raw: bytes) -> str | None:
    """``raw`` as an interface name, or ``None`` when it is not plain ASCII."""
    try:
        name = raw.decode("ascii")
    except UnicodeDecodeError:
        return None
    return name or None


def _usable(flags: bytes) -> bool:
    try:
        value = int(flags, 16)
    except ValueError:
        return False
    return bool(value & _RTF_UP) and not value & _RTF_REJECT


def _ipv4_default(route_path: str) -> str | None:
    """Interface of the lowest-metric IPv4 ``0.0.0.0/0`` route, or ``None``.

    Columns: Iface Destination Gateway Flags RefCnt Use Metric Mask ...; the
    destination and mask are hex, the metric decimal. Both destination AND mask
    must be zero, so a VPN's ``0.0.0.0/1`` split route does not count.
    """
    best: tuple[int, str] | None = None
    for parts in _read_route_table(route_path)[1:]:  # first row is the header
        if len(parts) < 8 or parts[1] != b"00000000" or parts[7] != b"00000000":
            continue
        if not _usable(parts[3]):
            continue
        name = _iface_name(parts[0])
        try:
            metric = int(parts[6])
        except ValueError:
            continue
        if name is not None and (best is None or metric < best[0]):
            best = (metric, name)
    return best[1] if best else None


def _ipv6_default(route6_path: str) -> str | None:
    """Interface of the lowest-metric IPv6 ``::/0`` route, or ``None``.

    Columns (no header): dest dest_len src src_len next_hop metric refcnt use
    flags iface, all hex. The source prefix length must be zero too: a
    source-specific route carries only traffic from that prefix. The kernel
    keeps reject routes on ``lo`` with the same ``::/0`` shape; those are
    skipped by flag and by name.
    """
    best: tuple[int, str] | None = None
    for parts in _read_route_table(route6_path):
        if len(parts) < 10 or parts[0] != b"0" * 32 or parts[1] != b"00":
            continue
        if parts[3] != b"00":
            continue
        if not _usable(parts[8]) or parts[9] == b"lo":
            continue
        name = _iface_name(parts[9])
        try:
            metric = int(parts[5], 16)
        except ValueError:
            continue
        if name is not None and (best is None or metric < best[0]):
            best = (metric, name)
    return best[1] if best else None


def default_route_iface(
    route_path: str = "/proc/net/route", route6_path: str = "/proc/net/ipv6_route"
) -> str | None:
    """Interface carrying the default route: IPv4 first, else IPv6; or ``None``."""
    return _ipv4_default(route_path) or _ipv6_default(route6_path)


def iface_driver(iface: str, sys_class_net: str = "/sys/class/net") -> str | None:
    """Kernel driver bound to ``iface`` (``ena`` on EC2 Nitro), or ``None``."""
    try:
        return os.path.basename(os.readlink(os.path.join(sys_class_net, iface, "device", "driver")))
    except OSError:
        return None


@contextmanager
def _guarded_payload(payload: bytes) -> Iterator[int]:
    """Address of a writable copy of ``payload`` that ends at a no-access page.

    A kernel write past the payload stops at that page and the request fails
    with ``EFAULT``. The address is valid only inside the ``with`` block.
    """
    page = mmap.PAGESIZE
    data_len = -(-len(payload) // page) * page
    # CDLL(None) is POSIX only, so it is called here and not at import.
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mprotect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    libc.mprotect.restype = ctypes.c_int
    region = mmap.mmap(-1, data_len + page)
    export = ctypes.c_char.from_buffer(region)
    try:
        guard = ctypes.addressof(export) + data_len
        if libc.mprotect(guard, page, 0) != 0:  # 0 is PROT_NONE
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        start = guard - len(payload)
        ctypes.memmove(start, payload, len(payload))
        yield start
    finally:
        del export  # the mapping cannot be closed while this view exists
        region.close()


def _ethtool(sock: socket.socket, iface: str, addr: int) -> None:
    """Run one ``SIOCETHTOOL`` request on the payload at ``addr`` (mutated in place)."""
    import fcntl  # POSIX only; imported here so the module loads on Windows.

    ifreq = struct.pack(f"{_IFNAMSIZ}sP", iface.encode("ascii")[: _IFNAMSIZ - 1], addr)
    fcntl.ioctl(sock.fileno(), _SIOCETHTOOL, ifreq)


def _request(sock: socket.socket, iface: str, payload: bytes) -> bytes:
    """Run one request and return the payload as the kernel left it."""
    with _guarded_payload(payload) as addr:
        _ethtool(sock, iface, addr)
        return ctypes.string_at(addr, len(payload))


def read_ena_stats(iface: str) -> dict[str, int]:
    """All ethtool statistics of ``iface`` as ``{name: value}``.

    Raises ``OSError`` when the interface cannot be read, and
    :class:`StatsChangedError` when the driver's statistic count changed
    between the requests; that reading is unusable but the next is not. The
    kernel then answers a different count, or fails with ``EFAULT`` when the
    larger answer reaches the guard page behind the exactly sized payload.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        # struct ethtool_sset_info { u32 cmd; u32 reserved; u64 sset_mask; u32 data[1]; }
        info = _request(
            sock, iface, struct.pack("IIQI", _ETHTOOL_GSSET_INFO, 0, 1 << _ETH_SS_STATS, 0)
        )
        count = struct.unpack("IIQI", info)[3]
        if count <= 0:
            raise OSError("driver exports no statistics")
        try:
            # struct ethtool_gstrings { u32 cmd; u32 string_set; u32 len; u8 data[]; }
            header = struct.pack("III", _ETHTOOL_GSTRINGS, _ETH_SS_STATS, count)
            strings = _request(sock, iface, header + bytes(count * _ETH_GSTRING_LEN))
            if struct.unpack_from("III", strings)[2] != count:
                raise StatsChangedError("statistic names changed while reading")
            # struct ethtool_stats { u32 cmd; u32 n_stats; u64 data[]; }
            header = struct.pack("II", _ETHTOOL_GSTATS, count)
            stats = _request(sock, iface, header + bytes(count * 8))
            if struct.unpack_from("II", stats)[1] != count:
                raise StatsChangedError("statistic count changed while reading")
        except OSError as exc:
            if exc.errno == errno.EFAULT:
                raise StatsChangedError("statistic count grew while reading") from exc
            raise
    raw = strings[12:]
    names = [
        raw[i * _ETH_GSTRING_LEN : (i + 1) * _ETH_GSTRING_LEN]
        .split(b"\0", 1)[0]
        .decode("ascii", "replace")
        for i in range(count)
    ]
    values = struct.unpack_from(f"{count}Q", stats, 8)
    return dict(zip(names, values))


class EnaLimitsProbe:
    """Samples the ENA allowance counters and reports what changed.

    Per limit, a sample reports the packets throttled over the last
    :data:`WINDOW_S` seconds (``*_delta``) and since the probe's first reading
    on this interface (``*_since_start``). Both come from a running total that
    adds each increase between consecutive readings. A drop in any counter
    means the driver was reloaded, which restarts all of them from zero, so
    every new value is then added whole. The driver's raw totals run from boot,
    so neither figure is a raw value. A reading that looks like a failed device
    query (:meth:`_is_held`) changes neither the total nor the reading the next
    increase is measured from.

    ``*_delta`` is measured against a timestamped history, not against the
    previous call. ``/api/system`` has several pollers (this page, the topbar,
    other tabs), and a per-call delta would let whichever caller came first
    take a spike so the next caller saw zero. Against the history, every caller
    sampling at the same moment gets the same answer. ``window_s`` is the span
    actually covered: shorter than :data:`WINDOW_S` until that much history
    exists, longer when nobody sampled for a while.

    The interface is looked up again every :data:`RECHECK_S` seconds; when the
    default route moves to another ENA interface the totals start again from a
    new first reading. A failed lookup or read turns the probe off for a
    backoff that doubles from :data:`RETRY_MIN_S` to :data:`RETRY_MAX_S`, then
    it tries again; the history is kept across such a gap.
    """

    #: Seconds a ``*_delta`` covers.
    WINDOW_S = 10.0
    #: Seconds between default-route lookups while readings succeed.
    RECHECK_S = 60.0
    #: Backoff bounds after a failed lookup or read.
    RETRY_MIN_S = 30.0
    RETRY_MAX_S = 600.0
    #: Upper bound on kept samples; the dashboard samples at most every 2 s.
    _MAX_HISTORY = 64

    def __init__(
        self, clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time
    ) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._wall = wall
        self._unsupported = sys.platform != "linux"
        self._iface: str | None = None
        self._resolved_at: float | None = None
        self._retry_at = 0.0
        self._backoff = 0.0
        self._last_raw: dict[str, int] = {}
        self._totals: dict[str, int] = {}
        self._since_epoch = 0.0
        self._history: deque[tuple[float, dict[str, int]]] = deque(maxlen=self._MAX_HISTORY)

    def _resolve_iface(self) -> str | None:
        iface = default_route_iface()
        if iface is None or iface_driver(iface) != "ena":
            return None
        return iface

    def _restart_counts(self) -> None:
        self._last_raw = {}
        self._totals = {}
        self._history.clear()

    def _fail(self, now: float, reason: str, level: int = logging.INFO) -> None:
        """Back off after a failed lookup or read; log the first of a streak."""
        if self._backoff == 0.0:
            logger.log(level, "ENA limit counters unavailable, retrying later: %s", reason)
        self._backoff = min(max(self.RETRY_MIN_S, self._backoff * 2), self.RETRY_MAX_S)
        self._retry_at = now + self._backoff
        self._resolved_at = None  # look the interface up again on the retry

    def _reference(self, now: float) -> tuple[float, dict[str, int]]:
        """The newest sample at least WINDOW_S old, else the oldest one kept."""
        ref = self._history[0]
        for entry in self._history:
            if entry[0] <= now - self.WINDOW_S:
                ref = entry
            else:
                break
        while self._history and self._history[0] is not ref:
            self._history.popleft()
        return ref

    def _is_held(self, current: dict[str, int], gauge: int | None) -> bool:
        """Whether an all-zero reading may be a failed query, so must not be counted.

        The driver ignores a failed device query and answers zero for every
        metric, the gauge included. Counting that would read the next good
        reading as a reload and add the driver's whole since-boot count. A
        gauge above zero proves the query worked, so those zeros are a reload.
        Otherwise zeros are held after a positive reading, and as a first
        reading when the gauge is zero too. A first reading without a gauge is
        accepted: it is also what a host that was never throttled answers.
        """
        if gauge or any(current.values()):
            return False
        if self._last_raw:
            return any(self._last_raw.values())
        return gauge == 0

    def _accumulate(self, current: dict[str, int]) -> None:
        # A reload restarts every counter at once, but one that has already
        # climbed back to its old value does not show it by itself.
        reloaded = any(current[k] < prev for k, prev in self._last_raw.items() if k in current)
        for key, value in current.items():
            if key not in self._last_raw:  # first reading of this counter: the baseline
                self._totals.setdefault(key, 0)
            else:
                base = 0 if reloaded else self._last_raw[key]
                self._totals[key] = self._totals.get(key, 0) + value - base
        self._last_raw = dict(current)

    def sample(self) -> dict[str, object] | None:
        """One sample, or ``None`` when the host has no readable ENA counters now."""
        with self._lock:
            if self._unsupported:
                return None
            now = self._clock()
            if now < self._retry_at:
                return None
            if self._resolved_at is None or now - self._resolved_at >= self.RECHECK_S:
                found = self._resolve_iface()
                if found is None:
                    # Kept: the same interface may carry the default route again.
                    self._fail(now, "no default-route interface on the ena driver", logging.DEBUG)
                    return None
                if found != self._iface:
                    self._iface = found
                    self._restart_counts()
                self._resolved_at = now
            iface = self._iface
            if iface is None:  # pragma: no cover - set by the lookup above
                return None
            try:
                stats = read_ena_stats(iface)
            except StatsChangedError:
                return None  # discard this reading only; the next one re-reads
            except (OSError, ValueError, struct.error) as exc:
                self._fail(now, f"{iface}: {exc}")
                return None
            current = {key: int(stats[name]) for name, key in COUNTERS.items() if name in stats}
            if not current:
                self._fail(now, f"{iface}: no allowance counters")
                return None
            gauge = stats.get(_GAUGE)
            held = self._is_held(current, gauge)
            if held and not self._last_raw:
                return None  # nothing counted yet to report
            self._backoff = 0.0
            if not held:
                if not self._last_raw:
                    self._since_epoch = self._wall()
                self._accumulate(current)
                # Held readings stay out of the history, so window_s reaches
                # back to a reading that was counted.
                self._history.append((now, dict(self._totals)))
            ref_ts, ref = self._reference(now)
            out: dict[str, object] = {
                "iface": iface,
                "window_s": round(now - ref_ts, 1),
                "since_epoch": round(self._since_epoch, 3),
            }
            for key, total in self._totals.items():
                if key in current:
                    out[f"{key}_delta"] = total - ref.get(key, 0)
                    out[f"{key}_since_start"] = total
            if gauge is not None and not held:
                out["conntrack_available"] = int(gauge)
            return out


_PROBE = EnaLimitsProbe()


def sample() -> dict[str, object] | None:
    """Process-wide probe sample; see :class:`EnaLimitsProbe`."""
    return _PROBE.sample()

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
Names are resolved once; each later sample is one ioctl. Only the interface
carrying the IPv4 default route is read, and only when its driver is ``ena``.
Any failure turns the probe off for the life of the process, so a host
without ENA (macOS, Windows, laptops, non-EC2 Linux) costs one failed check.
"""

from __future__ import annotations

import array
import logging
import os
import socket
import struct
import sys
import threading
import time
from collections import deque
from collections.abc import Callable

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

#: Most bytes read from the route table.
_ROUTE_READ_MAX = 65536


def default_route_iface(route_path: str = "/proc/net/route") -> str | None:
    """Name of the interface carrying the IPv4 default route, or ``None``."""
    try:
        # Bounded read: a route table is a few kB, so 64 KiB covers any real
        # host and caps a pathological one.
        with open(route_path) as f:
            text = f.read(_ROUTE_READ_MAX)
    except OSError:
        return None
    for line in text.splitlines()[1:]:  # first line is the header
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "00000000":
            return parts[0]
    return None


def iface_driver(iface: str, sys_class_net: str = "/sys/class/net") -> str | None:
    """Kernel driver bound to ``iface`` (``ena`` on EC2 Nitro), or ``None``."""
    try:
        return os.path.basename(os.readlink(os.path.join(sys_class_net, iface, "device", "driver")))
    except OSError:
        return None


def _ethtool(sock: socket.socket, iface: str, buf: array.array) -> None:
    """Run one ``SIOCETHTOOL`` request whose payload is ``buf`` (mutated in place)."""
    import fcntl  # POSIX only; imported here so the module loads on Windows.

    addr, _ = buf.buffer_info()
    ifreq = struct.pack(f"{_IFNAMSIZ}sQ", iface.encode()[: _IFNAMSIZ - 1], addr)
    fcntl.ioctl(sock.fileno(), _SIOCETHTOOL, ifreq)


def read_ena_stats(iface: str) -> dict[str, int]:
    """All ethtool statistics of ``iface`` as ``{name: value}``. Raises ``OSError``."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        # struct ethtool_sset_info { u32 cmd; u32 reserved; u64 sset_mask; u32 data[1]; }
        info = array.array("B", struct.pack("IIQI", _ETHTOOL_GSSET_INFO, 0, 1 << _ETH_SS_STATS, 0))
        _ethtool(sock, iface, info)
        count = struct.unpack_from("IIQI", info)[3]
        if count <= 0:
            raise OSError("driver exports no statistics")
        # struct ethtool_gstrings { u32 cmd; u32 string_set; u32 len; u8 data[]; }
        strings = array.array(
            "B",
            struct.pack("III", _ETHTOOL_GSTRINGS, _ETH_SS_STATS, count)
            + bytes(count * _ETH_GSTRING_LEN),
        )
        _ethtool(sock, iface, strings)
        raw = strings.tobytes()[12:]
        names = [
            raw[i * _ETH_GSTRING_LEN : (i + 1) * _ETH_GSTRING_LEN]
            .split(b"\0", 1)[0]
            .decode("ascii", "replace")
            for i in range(count)
        ]
        # struct ethtool_stats { u32 cmd; u32 n_stats; u64 data[]; }
        stats = array.array("B", struct.pack("II", _ETHTOOL_GSTATS, count) + bytes(count * 8))
        _ethtool(sock, iface, stats)
        values = struct.unpack_from(f"{count}Q", stats, 8)
    return dict(zip(names, values))


class EnaLimitsProbe:
    """Samples the ENA allowance counters and reports what changed.

    Per limit, a sample reports the packets throttled over the last
    :data:`WINDOW_S` seconds (``*_delta``) and since the probe first read the
    counters (``*_since_start``). The driver's raw totals run from boot, so
    neither is the raw value.

    ``*_delta`` is measured against a timestamped history, not against the
    previous call. ``/api/system`` has several pollers (this page, the topbar,
    other tabs), and a per-call delta would let whichever caller came first
    take a spike so the next caller saw zero. Against the history, every caller
    sampling at the same moment gets the same answer. ``window_s`` is the span
    actually covered: shorter than :data:`WINDOW_S` until that much history
    exists, longer when nobody sampled for a while.
    """

    #: Seconds a ``*_delta`` covers.
    WINDOW_S = 10.0
    #: Upper bound on kept samples; the dashboard samples at most every 2 s.
    _MAX_HISTORY = 64

    def __init__(
        self, clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time
    ) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._wall = wall
        self._disabled = sys.platform != "linux"
        self._iface: str | None = None
        self._baseline: dict[str, int] = {}
        self._since_epoch = 0.0
        self._history: deque[tuple[float, dict[str, int]]] = deque(maxlen=self._MAX_HISTORY)

    def _resolve_iface(self) -> str | None:
        iface = default_route_iface()
        if iface is None or iface_driver(iface) != "ena":
            return None
        return iface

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

    def sample(self) -> dict[str, object] | None:
        """One sample, or ``None`` when the host has no readable ENA counters."""
        with self._lock:
            if self._disabled:
                return None
            if self._iface is None:
                self._iface = self._resolve_iface()
                if self._iface is None:
                    self._disabled = True
                    return None
            try:
                stats = read_ena_stats(self._iface)
            except (OSError, ValueError, struct.error) as exc:
                logger.info("ENA limit counters unavailable on %s, probe off: %s", self._iface, exc)
                self._disabled = True
                return None
            current = {key: int(stats[name]) for name, key in COUNTERS.items() if name in stats}
            if not current:
                self._disabled = True
                return None
            now = self._clock()
            if not self._baseline:
                self._baseline = dict(current)
                self._since_epoch = self._wall()
            self._history.append((now, current))
            ref_ts, ref = self._reference(now)
            out: dict[str, object] = {
                "iface": self._iface,
                "window_s": round(now - ref_ts, 1),
                "since_epoch": round(self._since_epoch, 3),
            }
            for key, value in current.items():
                # A driver reload resets the counters; never report a negative.
                out[f"{key}_delta"] = max(0, value - ref.get(key, value))
                out[f"{key}_since_start"] = max(0, value - self._baseline.get(key, value))
            if _GAUGE in stats:
                out["conntrack_available"] = int(stats[_GAUGE])
            return out


_PROBE = EnaLimitsProbe()


def sample() -> dict[str, object] | None:
    """Process-wide probe sample; see :class:`EnaLimitsProbe`."""
    return _PROBE.sample()

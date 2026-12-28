"""The IANA time zone of the machine this process runs on, kept current while it runs.

A cron job, or the config default, whose zone is ``local`` follows the host: a
laptop that travels switches its system zone, and the job's wall clock follows it.

Reading the zone is filesystem I/O on POSIX and a registry read on Windows, so it
never runs on the gateway's event loop. :func:`refresh_host_timezone` does the read
and publishes the result; :func:`published_host_timezone` returns what was
published. The gateway refreshes from the cron timer's worker-thread scan, which
runs at least every ``_TIMER_POLL_SECS``. A process with no event loop on the
calling thread (the CLI, and the ``mcp-cron`` stdio server, whose tool calls run
on a worker thread) refreshes on read once the published value is older than
:data:`HOST_ZONE_TTL_SECS`.

``TZ`` in the process environment wins over the system setting, as it does for
every other program: a gateway started with ``TZ=UTC`` stays on UTC. A ``TZ`` that
names a zone file (``TZ=:/usr/share/zoneinfo/Asia/Tokyo``) is the zone named after the last
``zoneinfo/`` in the path the file resolves to, if that zone's first file on ``zoneinfo.TZPATH``
holds the same zone data, and one naming ``/etc/localtime`` is the system setting. Any other
``TZ`` that does not load as an IANA zone (a POSIX rule such as ``CET-1CEST``) is skipped:
the system setting is read as if ``TZ`` were unset, with a warning when it names a zone.
"""

from __future__ import annotations

import asyncio
import logging
import os
import stat
import struct
import threading
import time
import zoneinfo
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

from kiro_crew import platform_compat
from kiro_crew.bounded_read import bounded_read_regular_file

logger = logging.getLogger("kiro_crew.host_timezone")

#: The zone value that follows the host. No IANA key spells it, so it can never
#: be mistaken for one (``localtime`` can: some Linux tzdata ships that file).
LOCAL_TIMEZONE = "local"

#: How old a published host zone may be before a loop-less reader re-reads it.
HOST_ZONE_TTL_SECS = 30.0

#: Zone changes remembered, oldest dropped first. A trip is a handful of changes.
_HISTORY_MAX = 32


class _ZoneSince(NamedTuple):
    """A host zone and the wall-clock epoch it was first seen."""

    since: float
    zone: str


@dataclass(frozen=True)
class _HostZone:
    zone: str
    checked_at: float
    # Oldest first.
    history: tuple[_ZoneSince, ...]


_STATE: _HostZone | None = None
_STATE_LOCK = threading.Lock()
# Held across a whole read-and-publish, so two refreshes never publish out of order.
_REFRESH_LOCK = threading.Lock()

_LOCALTIME = Path("/etc/localtime")
# Debian and Ubuntu name the zone here too: for a copied /etc/localtime (container images, a bind
# mount) or a link that names no zoneinfo/ path, when that zone's file holds the same zone data or
# the walk names no zone for it.
_ETC_TIMEZONE = Path("/etc/timezone")
#: The largest zone file or zone1970.tab read, in bytes; no real one nears it.
_ZONE_FILE_MAX = 64 * 1024
# shortcut: past this many entries the walk for a copied /etc/localtime names nothing (a
# zoneinfo tree holds about 600 without posix/ and right/); a zoneinfo.TZPATH root above that
# tree (PYTHONTZPATH=/usr/share:/usr/share/zoneinfo) walks far more. Raise it if a tree nears it.
_WALK_MAX_ENTRIES = 5000
#: tzdata's geographic areas: a name below one (Asia/Tokyo) comes before a legacy alias (Japan).
_AREAS = frozenset(
    "Africa America Antarctica Arctic Asia Atlantic Australia Europe Indian Pacific".split()
)
# ((/etc/localtime's bytes, *each root's stamp), the zone the walk named), kept across ticks.
_LOCALTIME_ZONE: list[tuple[tuple[object, ...], str] | None] = [None]
# The last (/etc/timezone zone, zone used instead) warned about.
_STALE_ETC_TIMEZONE_WARNED = [("", "")]
_UNDETECTED_WARNED = [False]
# The last unloadable TZ value warned about, so an unchanged TZ is not warned about again.
_UNLOADABLE_TZ_WARNED = [""]
# The last reason the Windows zone could not be read, so an unchanged one is not warned about again.
_SYSTEM_ZONE_WARNED = [""]
# A zone every refresh publishes instead of reading the host; None reads the host.
_FROZEN: list[str | None] = [None]
# Whether a refresh an event-loop reader started is still running on a worker thread.
_REFRESH_PENDING = [False]


def is_local_timezone(tz_name: str) -> bool:
    """Whether *tz_name* is the ``local`` zone, in any letter case."""
    return tz_name.strip().lower() == LOCAL_TIMEZONE


def detect_host_timezone() -> str:
    """Return the system IANA tz name, or empty string if it can't be detected.

    ``TZ`` and ``/etc/localtime`` are POSIX-only. On Windows the zone lives in
    the registry as a Windows zone id ("Pacific Standard Time") that needs a
    Windows->IANA mapping, so without a Windows branch this returned "" there and
    the whole product silently fell back to UTC — cron schedules and the agent's
    "today" were off by the local offset. ``tzlocal`` (a Windows-marked dep whose
    only requirement, ``tzdata``, we already ship) resolves it via the CLDR
    windowsZones table; it is imported lazily so a source checkout without it
    degrades to the old skip-and-ask flow rather than crashing. It caches the
    zone it read, so it is reloaded first: a running gateway must see the zone
    the laptop switched to.
    """
    raw_tz = os.environ.get("TZ", "")
    # The C library strips one leading colon, so "::/path" names no file to it.
    tz_env = raw_tz[1:] if raw_tz.startswith(":") else raw_tz
    if not tz_env:
        return _detect_system_zone()
    if not tz_env.startswith("/"):
        named = tz_env if _loadable(tz_env) else ""
        why = "is not an IANA time zone name"
    elif platform_compat.IS_WINDOWS or os.path.realpath(tz_env) == os.path.realpath(_LOCALTIME):
        # The Windows C runtime reads no zone file, and TZ=:/etc/localtime is the system zone.
        return _detect_system_zone()
    else:
        named = _zone_of_tz_file(tz_env)
        why = "names no zone file whose path gives an IANA time zone installed with its bytes"
    if named:
        return named
    # A POSIX rule such as CET-1CEST: skipped like an empty TZ, so the system zone still counts.
    system = _detect_system_zone()
    if system and _UNLOADABLE_TZ_WARNED[0] != raw_tz:
        _UNLOADABLE_TZ_WARNED[0] = raw_tz
        logger.warning("TZ=%r %s; using the system time zone %s instead", raw_tz, why, system)
    return system


def _zone_of_tz_file(path: str) -> str:
    """The zone named after the last ``zoneinfo/`` in the path *path* resolves to, or ``""``."""
    target = os.path.realpath(path)
    name = target.rsplit("zoneinfo/", 1)[1] if "zoneinfo/" in target else ""
    # The C library reads the bytes, so the name counts only if that zone's file holds them.
    return name if _holds(name, _zone_file_bytes(target)) and _loadable(name) else ""


def _detect_system_zone() -> str:
    """The zone the system itself is set to, ignoring ``TZ``, or ``""``.

    A linked ``/etc/localtime`` names it by the ``zoneinfo/`` path it links to. A copied one, or
    a link to a file outside any ``zoneinfo/`` folder, is named by ``/etc/timezone`` if that zone's
    file holds the same zone data, else by the zone file that does, else by ``/etc/timezone`` as
    written, with one warning.
    """
    try:
        if _LOCALTIME.is_symlink():
            target = str(_LOCALTIME.resolve())
            if "zoneinfo/" in target:
                return target.split("zoneinfo/", 1)[1]
    except Exception:
        pass
    if not platform_compat.IS_WINDOWS:
        try:
            named = _zone_file_bytes(_ETC_TIMEZONE).decode("utf-8").strip()
        except Exception:
            named = ""
        named = _zone_of_copy(named)
        if named:
            return named
    if platform_compat.IS_WINDOWS:
        try:
            # tzlocal ships no type stubs; it is a Windows-only lazy import, so
            # ignore the missing-stub error rather than add a types-* dep.
            import tzlocal  # type: ignore[import-untyped]

            reload = getattr(tzlocal, "reload_localzone", None)
            if reload is not None:
                reload()
            name = tzlocal.get_localzone_name()
            if name:
                _SYSTEM_ZONE_WARNED[0] = ""
                return str(name)
        except ImportError:
            # No tzlocal: fall through to the ask-or-skip path rather than crash setup.
            pass
        except Exception as exc:
            # An unmappable zone, such as a half-hour zone with daylight saving
            # adjustment turned off: say why, once per reason, then fall through.
            # A KeyError subclass (ZoneInfoNotFoundError) quotes its str(); use the text.
            reason = str(exc.args[0]) if exc.args else repr(exc)
            if _SYSTEM_ZONE_WARNED[0] != reason:
                _SYSTEM_ZONE_WARNED[0] = reason
                if "disabling DST" in reason:
                    logger.warning(
                        'Could not read the Windows time zone (%s: %s). Turn on "Adjust for '
                        'daylight saving time automatically" in Windows Settings > Time & '
                        "language; until then a schedule that follows this computer keeps "
                        "the last zone detected, or UTC when there is none",
                        type(exc).__name__,
                        reason,
                    )
                else:
                    logger.warning(
                        "Could not read the Windows time zone (%s: %s)", type(exc).__name__, reason
                    )
    return ""


def _zone_file_bytes(path: str | Path, size: int | None = None) -> bytes:
    """The regular file *path*'s bytes if *size* long (64 KiB at most if no size), else ``b""``."""
    try:
        info = os.stat(path)
        fits = info.st_size <= _ZONE_FILE_MAX if size is None else info.st_size == size
        if not (stat.S_ISREG(info.st_mode) and fits):
            return b""
        # Opened non-blocking and refused unless still a regular file, so a FIFO or a device
        # swapped in after the stat never blocks. One byte past the size checked, itself 64 KiB
        # at most: a file that grew is refused.
        data = bounded_read_regular_file(os.fspath(path), info.st_size + 1)
    except (OSError, ValueError):  # ValueError: a NUL byte in the path
        return b""
    return data if len(data) == info.st_size else b""


def _holds(name: str, data: bytes) -> bool:
    """Whether the file ``ZoneInfo(name)`` reads, its first on ``zoneinfo.TZPATH``, holds *data*'s
    zone data (:func:`_zone_data`)."""
    # A file without the TZif magic is no zone to the C library, which then runs on UTC.
    roots = zoneinfo.TZPATH if name and data.startswith(b"TZif") else ()
    first = next((p for p in (os.path.join(r, name) for r in roots) if os.path.isfile(p)), "")
    return bool(first) and _zone_data(_zone_file_bytes(first)) == _zone_data(data)


def _zone_data(data: bytes) -> bytes:
    """What a 64-bit C library reads of TZif *data*: its v2+ block and footer, else all of it.

    ``zic`` writes the 32-bit v1 block full (fat) or empty (slim), so two files of one zone can
    differ there alone.
    """
    # shortcut: a fat file also lists transitions to 2037 its slim twin leaves to the footer, so
    # those two of a zone with daylight saving still differ; compare decoded offsets at sample
    # instants (ZoneInfo.from_file) if a host shows that.
    if len(data) < 44 or data[4:5] < b"2":
        return data
    isut, isstd, leap, times, types, chars = struct.unpack(">6L", data[20:44])
    body = data[44 + times * 5 + types * 6 + chars + leap * 8 + isstd + isut :]
    return body if body.startswith(b"TZif") else data


def _zone_of_copy(named: str) -> str:
    """The zone of ``/etc/localtime`` as a copy or an off-tree link, the file the C library reads.

    *named*, ``/etc/timezone``'s zone, if its file holds the same zone data, else the zone the walk
    names for it, with one warning when *named* is another, else *named*, with one warning
    when ``/etc/localtime`` is a zone file at all.
    """
    data = _zone_file_bytes(_LOCALTIME)
    if _holds(named, data) and _loadable(named, fresh=True):
        return named
    found = _zone_like_localtime(data)
    # Only a zone file the C library reads can disagree; with none it runs on UTC whatever is named.
    if named and data.startswith(b"TZif") and _STALE_ETC_TIMEZONE_WARNED[0] != (named, found):
        _STALE_ETC_TIMEZONE_WARNED[0] = (named, found)
        if found:
            logger.warning(
                "%s names %r, but %s is a copy of %s; using it",
                _ETC_TIMEZONE,
                named,
                _LOCALTIME,
                found,
            )
        else:
            logger.warning(
                "%s names %r, but that zone's file does not hold the zone data of %s; using it",
                _ETC_TIMEZONE,
                named,
                _LOCALTIME,
            )
    return found or named


def _zone_like_localtime(data: bytes) -> str:
    """The zone the walk names for *data*, cached on the bytes and each ``zoneinfo.TZPATH`` root.

    A refresh runs on every timer tick, so the walk runs again only when the bytes change, a root
    is added, removed or changes its own entries (tzdata installed, a tree mounted), or the zone
    named stops holding the bytes (a tzdata update rewrites its files).
    """
    key = (data, *map(_stamp, zoneinfo.TZPATH))
    cached = _LOCALTIME_ZONE[0]
    if cached is None or cached[0] != key or (cached[1] and not _holds(cached[1], data)):
        cached = (key, _zone_holding(data))
        _LOCALTIME_ZONE[0] = cached
    return cached[1]


def _stamp(root: str) -> tuple[str, int, int]:
    """A ``zoneinfo.TZPATH`` root with its inode and modification time, zeros when it is missing."""
    try:
        info = os.stat(root)
    except (OSError, ValueError):
        return (root, 0, 0)
    return (root, info.st_ino, info.st_mtime_ns)


def _zone_holding(data: bytes) -> str:
    """The zone whose first file on ``zoneinfo.TZPATH`` holds *data*, or ``""``.

    Of several, a zone ``zone1970.tab`` lists, then ``UTC`` (else ``Etc/UTC``), then an Area/City
    name before a legacy alias, then the shortest, then by name. Without a ``zone1970.tab`` to
    read, several name none unless one is UTC's: a tree that installs aliases as hard links or
    copies marks no name as the zone (``Europe/Oslo`` holds ``Europe/Berlin``'s bytes).
    """
    found = _names_holding(data) if data.startswith(b"TZif") else set()
    if found is None:
        return ""
    # posixrules holds the default DST rules, and localtime (Debian's link back to
    # /etc/localtime) the system zone: neither is a name.
    names = [
        name
        for name in found - {"posixrules", "localtime"}
        if _holds(name, data) and _loadable(name, fresh=True)
    ]
    if len(names) < 2:
        return names[0] if names else ""
    table = _zone_table()
    utc = ("UTC", "Etc/UTC")
    if table is None:
        return next((n for n in utc if n in names), "")
    return min(
        names,
        key=lambda n: (n not in table, n not in utc, n.partition("/")[0] not in _AREAS, len(n), n),
    )


def _names_holding(data: bytes) -> set[str] | None:
    """The names below the ``zoneinfo.TZPATH`` roots whose files hold *data*, or None past the cap.

    Below a root the walk follows no link to a folder, which could lead to a tree of any size, so a
    zone reachable only through one is no name here. It counts each entry as it is listed, so one
    huge folder stops it at the cap too.
    """
    names: set[str] = set()
    entries = 0
    wanted = _zone_data(data)
    for root in zoneinfo.TZPATH:
        folders = [""]
        while folders:
            rel = folders.pop()
            try:
                with os.scandir(os.path.join(root, rel)) as listing:
                    for entry in listing:
                        entries += 1
                        if entries > _WALK_MAX_ENTRIES:
                            return None
                        name = f"{rel}/{entry.name}" if rel else entry.name
                        if not entry.is_dir(follow_symlinks=False):
                            if _zone_data(_zone_file_bytes(entry.path)) == wanted:
                                names.add(name)
                        # Leap-second and POSIX-rule variants, which available_timezones() skips
                        # too, and a zoneinfo tree nested in a root: no zone key has such a part.
                        elif entry.name not in ("posix", "right", "zoneinfo"):
                            folders.append(name)
            except (OSError, ValueError):  # a folder that vanished or cannot be listed: skipped
                continue
    return names


def _zone_table() -> frozenset[str] | None:
    """The zones the ``zone1970.tab`` tables under the ``zoneinfo.TZPATH`` roots list, or None.

    tzdata's table of each place's own zone, never an alias: its rows are country codes,
    coordinates, the zone, then an optional comment. None when no root has one listing a zone.
    """
    zones = set()
    for root in zoneinfo.TZPATH:
        text = _zone_file_bytes(os.path.join(root, "zone1970.tab")).decode("utf-8", "replace")
        for line in text.splitlines():
            columns = line.split("\t")
            if not line.startswith("#") and len(columns) >= 3 and columns[2]:
                zones.add(columns[2])
    return frozenset(zones) or None


def _loadable(name: str, *, fresh: bool = False) -> bool:
    """Whether *name* loads as a zone; *fresh* reads its file now, not ``ZoneInfo``'s cache."""
    # shortcut: ZoneInfo opens the file blocking, so a FIFO swapped in after the bounded read
    # stalls this load; loading the bytes already read would close it, worth it once a zoneinfo
    # tree is writable by anyone but root.
    try:
        (ZoneInfo.no_cache if fresh else ZoneInfo)(name)
    except Exception:
        return False
    return True


def publish_host_timezone(zone: str, *, at: float | None = None) -> None:
    """Publish *zone* as the host zone, seen at wall-clock epoch *at* (now by default).

    An empty *zone* keeps the last zone that was detected, so a failed read does
    not move every host-following job onto UTC. A zone different from the last
    one is added to the history :func:`host_timezone_at` reads.
    """
    global _STATE
    seen_at = time.time() if at is None else at
    with _STATE_LOCK:
        prev = _STATE
        history = prev.history if prev is not None else ()
        kept = zone or (prev.zone if prev is not None else "")
        if kept and (not history or history[-1].zone != kept):
            if history:
                logger.info("Host time zone changed: %s -> %s", history[-1].zone, kept)
            history = (*history, _ZoneSince(seen_at, kept))[-_HISTORY_MAX:]
        _STATE = _HostZone(zone=kept, checked_at=time.monotonic(), history=history)


def refresh_host_timezone() -> str:
    """Re-read the host zone and publish it. Blocking I/O: never call it on the event loop.

    A refresh already in progress on another thread makes this one return the
    published zone instead of reading: two reads finishing in the wrong order
    would publish the older zone last.
    """
    if not _REFRESH_LOCK.acquire(blocking=False):
        state = _STATE
        return state.zone if state is not None else ""
    try:
        return _read_and_publish()
    finally:
        _REFRESH_LOCK.release()


def _read_and_publish() -> str:
    frozen = _FROZEN[0]
    detected = frozen if frozen is not None else detect_host_timezone()
    # No zone at all is normal on a server or a container; a name that will not load is not.
    unloadable = bool(detected) and not _loadable(detected)
    if unloadable:
        detected = ""
    if not detected and frozen is None and not _UNDETECTED_WARNED[0]:
        _UNDETECTED_WARNED[0] = True
        logger.log(
            logging.WARNING if unloadable else logging.INFO,
            "Could not detect this computer's time zone; a schedule that follows it "
            "keeps the last zone detected, or UTC when there is none",
        )
    publish_host_timezone(detected)
    state = _STATE
    return state.zone if state is not None else ""


def _refresh_in_background(loop: asyncio.AbstractEventLoop) -> None:
    """Start a refresh on a worker thread and return without waiting for it."""
    if _REFRESH_PENDING[0]:
        return
    _REFRESH_PENDING[0] = True

    def _run() -> None:
        try:
            refresh_host_timezone()
        except Exception:
            logger.warning("Host time zone refresh failed", exc_info=True)
        finally:
            _REFRESH_PENDING[0] = False

    loop.run_in_executor(None, _run)


def published_host_timezone() -> str:
    """The host's IANA zone, or ``""`` when it has never been detected.

    Never reads the filesystem on an event loop. A published value older than
    :data:`HOST_ZONE_TTL_SECS` (or none at all) is refreshed: in place off the
    loop, and on a worker thread when the reader is on the loop, which then gets
    the value published so far. So every process keeps the zone current on its
    own, a gateway whose cron scheduler is not running included.
    """
    state = _STATE
    stale = state is None or time.monotonic() - state.checked_at >= HOST_ZONE_TTL_SECS
    if stale:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return refresh_host_timezone()
        _refresh_in_background(loop)
    return state.zone if state is not None else ""


def _read_now() -> str:
    """Read and publish the host zone now. Blocking.

    Waits for a refresh already in progress rather than skipping it, then reads
    again, so the answer is the zone as it is now, never one published earlier.
    """
    with _REFRESH_LOCK:
        return _read_and_publish()


async def ensure_host_timezone() -> str:
    """The host zone as it is now, read on a worker thread.

    For an on-loop caller about to turn a ``local`` wall clock into a stored instant:
    there :func:`published_host_timezone` answers what was published, ``""`` before
    the first read and possibly a zone the host has since left, and an instant
    resolved in either is wrong for good. A fresh read is cheap and such a caller
    is rare, so it never trusts the snapshot.
    """
    return await asyncio.to_thread(_read_now)


def ensure_host_timezone_off_loop() -> None:
    """:func:`ensure_host_timezone` for a caller that may be off the event loop.

    Off the loop (a tool call on a worker thread, the CLI) the zone is read and
    published now, after any refresh already in progress, which
    :func:`published_host_timezone` would answer around instead. On the loop it
    does nothing: a read there would block the loop, and such a caller awaits
    :func:`ensure_host_timezone` first.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        _read_now()


def host_timezone_at(ts: float) -> str:
    """The host zone in effect at wall-clock epoch *ts*, or ``""`` when unknown.

    Unknown means this process had not yet seen a zone then: the history starts
    at the first detection, so it does not survive a restart.
    """
    state = _STATE
    found = ""
    for since, zone in state.history if state is not None else ():
        if since > ts:
            break
        found = zone
    return found


def host_timezones_between(start: float, end: float) -> frozenset[str]:
    """Every host zone in effect at some instant from *start* to *end*, or none when unknown."""
    state = _STATE
    found: set[str] = set()
    at_start = ""
    for since, zone in state.history if state is not None else ():
        if since <= start:
            at_start = zone
        elif since <= end:
            found.add(zone)
    if at_start:
        found.add(at_start)
    return frozenset(found)


def reset_host_timezone() -> None:
    """Forget the published zone and its history. For tests."""
    global _STATE
    with _STATE_LOCK:
        _STATE = None
    _LOCALTIME_ZONE[0] = None
    _STALE_ETC_TIMEZONE_WARNED[0] = ("", "")
    _UNDETECTED_WARNED[0] = False
    _UNLOADABLE_TZ_WARNED[0] = ""
    _SYSTEM_ZONE_WARNED[0] = ""
    _REFRESH_PENDING[0] = False


def freeze_host_timezone(zone: str | None) -> None:
    """Make every refresh publish *zone* instead of reading the host; ``None`` reads it again.

    For tests: a test must not see the zone of the machine it happens to run on.
    ``""`` is "never detected", which resolves the way an unset zone did before
    ``local`` existed (UTC). A zone published directly still stands, since an
    empty refresh keeps the last zone.
    """
    _FROZEN[0] = zone

"""A ``TZ`` that names a zone file, the file the C library reads, gives that file's zone; one
naming ``/etc/localtime``, or no zone, gives the system zone, where a copied ``/etc/localtime`` is
the zone whose file holds its bytes. Trees under ``tmp_path`` stand in for ``zoneinfo.TZPATH``:
real zone names, which ``ZoneInfo`` loads from the system."""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import stat
import struct
import sys
import time
import types
import zoneinfo
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import kiro_crew.cron as cron
from kiro_crew import host_timezone, platform_compat
from kiro_crew.cron import CronJob, CronSchedule

#: Windows reads its zone from the registry, and a file symlink there needs a privilege.
posix_only = pytest.mark.skipif(not platform_compat.IS_POSIX, reason="TZ paths, symlinks, FIFOs")

_LOGGER = "kiro_crew.host_timezone"
_NO_NAME = "names no zone file whose path gives an IANA time zone installed with its bytes"


def _zone(text: str) -> bytes:
    """Synthetic zone file contents, all of one size, so only the bytes tell two apart."""
    return f"TZif2 synthetic {text}".encode().ljust(48, b".")


_TOKYO = _zone("Asia/Tokyo")
_UTC = _zone("Etc/UTC")
_BERLIN = _zone("Europe/Berlin")
_SALTA = _zone("America/Argentina/Salta")
# tzdata's table of each place's own zone. A comment and a malformed line name Oslo too.
_ZONE1970_TAB = (
    "#NO\t+5955+01045\tEurope/Oslo\n"
    "Europe/Oslo\n"
    "JP\t+353916+1394441\tAsia/Tokyo\n"
    "DE,DK,NO,SE,SJ\t+5230+01322\tEurope/Berlin\tmost of Germany\n"
    "FR,MC\t+4852+00220\tEurope/Paris\n"
    "AR\t-2447-06525\tAmerica/Argentina/Salta\tSalta (SA, LP, NQ, RN)\n"
).encode()
_ZONES = {
    "Asia/Tokyo": _TOKYO,
    "Japan": _TOKYO,
    "Etc/UTC": _UTC,
    "Etc/UCT": _UTC,
    "UTC": _UTC,
    "Europe/Paris": _zone("Europe/Paris"),
    # Byte copies, as a tree that installs aliases as hard links holds them.
    "Europe/Berlin": _BERLIN,
    "Europe/Oslo": _BERLIN,
    "America/Argentina/Salta": _SALTA,
    "posixrules": _SALTA,  # the default DST rules, which name no zone
    "Not/A_Zone": _zone("Not/A_Zone"),  # zone bytes under a name ZoneInfo cannot load
    "zone1970.tab": _ZONE1970_TAB,
}


@pytest.fixture
def zone_tree(tmp_path, monkeypatch):
    """The only zoneinfo directory on ``zoneinfo.TZPATH``, on a system with no zone set."""
    root = tmp_path / "share" / "zoneinfo"
    for name, data in _ZONES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    etc = tmp_path / "etc"
    etc.mkdir()
    if platform_compat.IS_POSIX:  # Debian's link back to the system zone, which names none
        (root / "localtime").symlink_to(etc / "localtime")
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(zoneinfo, "TZPATH", (str(root),))
    monkeypatch.setattr(host_timezone, "_LOCALTIME", etc / "localtime")
    monkeypatch.setattr(host_timezone, "_ETC_TIMEZONE", etc / "timezone")
    return root


def _unheld(named: str) -> str:
    etc_timezone, localtime = host_timezone._ETC_TIMEZONE, host_timezone._LOCALTIME
    why = "but that zone's file does not hold the zone data of"
    return f"{etc_timezone} names {named!r}, {why} {localtime}; using it"


def _tzif(v1_transitions: int) -> bytes:
    """A TZif v2 file of one zone at +09:00 (JST): ``zic``'s fat layout fills the 32-bit v1 block,
    its slim one (no transitions) leaves it empty; the v2 block and footer are the same."""

    def block(times: int, width: int) -> bytes:
        header = b"TZif2" + bytes(15) + struct.pack(">6L", 0, 0, 0, times, 1, 4)
        ttinfo = struct.pack(">lBB", 32400, 0, 0)
        return header + bytes(times * width) + bytes(times) + ttinfo + b"JST\0"

    return block(v1_transitions, 4) + block(1, 8) + b"\nJST-9\n"


_FAT_TOKYO, _SLIM_TOKYO = _tzif(1), _tzif(0)


def _warnings(caplog) -> list[str]:
    return [m for n, lvl, m in caplog.record_tuples if n == _LOGGER and lvl >= logging.WARNING]


@posix_only
@pytest.mark.parametrize("form", ["path", "colon", "link-to-link", "nested"])
def test_a_tz_naming_a_zone_file_is_that_zone(
    form, zone_tree, tmp_path, monkeypatch, caplog
) -> None:
    """A link to a link counts by its end; ``nested`` has another ``zoneinfo`` above."""
    path = zone_tree / "Asia" / "Tokyo"
    if form == "link-to-link":
        (tmp_path / "far").symlink_to(path)
        path = tmp_path / "near"
        path.symlink_to(tmp_path / "far")
    elif form == "nested":
        path = tmp_path / "zoneinfo" / "mirror" / "zoneinfo" / "Asia" / "Tokyo"
        path.parent.mkdir(parents=True)
        path.write_bytes(_TOKYO)
    monkeypatch.setenv("TZ", f"{':' if form == 'colon' else ''}{path}")
    monkeypatch.setattr(cron, "published_config_timezone", lambda: "")
    host_timezone.freeze_host_timezone(None)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        assert host_timezone.detect_host_timezone() == "Asia/Tokyo"
        assert host_timezone.refresh_host_timezone() == "Asia/Tokyo"
    assert cron.get_local_tz()[0] == "Asia/Tokyo"
    assert _warnings(caplog) == []


@posix_only
@pytest.mark.parametrize("kind", ["link", "copy", "no-tz"])
def test_a_tz_naming_etc_localtime_is_the_system_zone(
    kind, zone_tree, tmp_path, monkeypatch, caplog
) -> None:
    """``TZ=:/etc/localtime`` names the system zone; ``no-tz`` reads a link to a link, no TZ."""
    if kind == "link":
        host_timezone._LOCALTIME.symlink_to(zone_tree / "Asia" / "Tokyo")
    elif kind == "copy":
        host_timezone._LOCALTIME.write_bytes(_TOKYO)
    else:
        (tmp_path / "far").symlink_to(zone_tree / "Asia" / "Tokyo")
        host_timezone._LOCALTIME.symlink_to(tmp_path / "far")
    if kind != "no-tz":
        monkeypatch.setenv("TZ", f":{host_timezone._LOCALTIME}")
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        assert host_timezone.detect_host_timezone() == "Asia/Tokyo"
    assert _warnings(caplog) == []


@posix_only
@pytest.mark.parametrize(
    "case", ["outside", "missing", "no-zone", "no-tzif", "misnamed", "colons", "shadowed"]
)
def test_a_tz_naming_no_zone_file_falls_back_with_one_warning(
    case, zone_tree, tmp_path, monkeypatch, caplog
) -> None:
    """Such a ``TZ`` is skipped as an unloadable one, with a warning saying why. A file holding
    another zone's bytes is not the zone its path names; the C library strips one colon only."""
    paths = {
        "outside": (tmp_path / "copies" / "Tokyo", _TOKYO),
        "missing": (zone_tree / "Europe" / "Madrid", b""),
        "no-zone": (zone_tree / "Not" / "A_Zone", _TOKYO),
        "no-tzif": (zone_tree / "Europe" / "Rome", b"not a zone file"),
        "misnamed": (tmp_path / "mirror" / "zoneinfo" / "Asia" / "Tokyo", _UTC),
        "colons": (zone_tree / "Asia" / "Tokyo", b""),
        "shadowed": (tmp_path / "first" / "Asia" / "Tokyo", _UTC),
    }
    path, data = paths[case]
    if data:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    if case == "shadowed":  # _holds reads the first root's Asia/Tokyo, as ZoneInfo would: UTC
        monkeypatch.setattr(zoneinfo, "TZPATH", (str(tmp_path / "first"), str(zone_tree)))
        path = zone_tree / "Asia" / "Tokyo"
    tz = f"::{path}" if case == "colons" else str(path)
    why = "is not an IANA time zone name" if case == "colons" else _NO_NAME
    host_timezone._ETC_TIMEZONE.write_text("Europe/Paris\n", encoding="utf-8")
    monkeypatch.setenv("TZ", tz)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        assert host_timezone.detect_host_timezone() == "Europe/Paris"
        assert host_timezone.detect_host_timezone() == "Europe/Paris"
    assert _warnings(caplog) == [
        f"TZ={tz!r} {why}; using the system time zone Europe/Paris instead"
    ]


@pytest.mark.parametrize("tz", ["", "/usr/share/zoneinfo/Asia/Tokyo"])
def test_windows_reads_its_own_zone_whatever_a_zone_file_holds(
    tz, zone_tree, monkeypatch, caplog
) -> None:
    """The Windows C runtime reads no zone file, whatever ``TZ`` or ``/etc/localtime`` holds."""
    fake = types.SimpleNamespace(get_localzone_name=lambda: "America/New_York")
    host_timezone._LOCALTIME.write_bytes(_TOKYO)
    monkeypatch.setenv("TZ", tz)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setitem(sys.modules, "tzlocal", fake)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        assert host_timezone.detect_host_timezone() == "America/New_York"
    assert _warnings(caplog) == []


@pytest.mark.parametrize(
    ("copy", "named", "zone"),
    [
        ("Asia/Tokyo", "", "Asia/Tokyo"),
        ("Asia/Tokyo", "Etc/UTC", "Asia/Tokyo"),  # a stale /etc/timezone gives way
        ("Asia/Tokyo", "Asia//Tokyo", "Asia/Tokyo"),  # a key ZoneInfo refuses
        ("Asia/Tokyo", "Japan", "Japan"),  # a zone whose file holds the bytes is as written
        ("Europe/Berlin", "", "Europe/Berlin"),  # zone1970.tab's, not the shorter Europe/Oslo
        ("Europe/Berlin", "Europe/Oslo", "Europe/Oslo"),
        ("Etc/UTC", "", "UTC"),
        ("Etc/UTC", "Etc/UCT", "Etc/UCT"),
        ("America/Argentina/Salta", "", "America/Argentina/Salta"),
    ],
)
def test_a_copied_localtime_is_the_zone_whose_file_holds_its_bytes(
    copy, named, zone, zone_tree, monkeypatch, caplog
) -> None:
    host_timezone._LOCALTIME.write_bytes(_ZONES[copy])
    host_timezone._ETC_TIMEZONE.write_text(f"{named}\n", encoding="utf-8")
    monkeypatch.setattr(cron, "published_config_timezone", lambda: "")
    host_timezone.freeze_host_timezone(None)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        assert host_timezone.detect_host_timezone() == zone
        assert host_timezone.refresh_host_timezone() == zone
    assert cron.get_local_tz()[0] == zone
    etc_timezone, localtime = host_timezone._ETC_TIMEZONE, host_timezone._LOCALTIME
    stale = f"{etc_timezone} names {named!r}, but {localtime} is a copy of {zone}; using it"
    assert _warnings(caplog) == ([stale] if named not in ("", zone) else [])


def test_a_local_nine_oclock_job_runs_at_nine_with_a_copied_tokyo_localtime(
    zone_tree, monkeypatch
) -> None:
    """The reporter's case: ``/etc/localtime`` a copy of Tokyo's file, no ``/etc/timezone``."""
    host_timezone._LOCALTIME.write_bytes(_TOKYO)
    monkeypatch.setattr(cron, "published_config_timezone", lambda: "")
    host_timezone.freeze_host_timezone(None)
    host_timezone.refresh_host_timezone()
    schedule = CronSchedule(kind="cron", cron_expr="0 9 * * *")
    job = CronJob(id="nine", name="morning", message="m", schedule=schedule, timezone="local")
    runs = datetime.fromtimestamp(
        cron.compute_next_run_ts(job, now=time.time()), ZoneInfo("Asia/Tokyo")
    )
    assert (runs.hour, runs.minute) == (9, 0)


@pytest.mark.parametrize(
    "table", ["missing", "folder", "oversize", "no-rows", pytest.param("fifo", marks=posix_only)]
)
def test_without_zone1970_tab_a_zone_shared_by_several_names_is_none(
    table, zone_tree, caplog
) -> None:
    """Hard-linked aliases leave no other mark of the zone, so ``/etc/timezone`` stands. One name
    is still named, and ``UTC`` among several."""
    tab = zone_tree / "zone1970.tab"
    tab.unlink()
    if table == "folder":
        tab.mkdir()
    elif table == "oversize":
        tab.write_bytes(_ZONE1970_TAB + b"#" * 64 * 1024)
    elif table == "no-rows":
        tab.write_bytes(b"# a comment\nEurope/Berlin\n")
    elif table == "fifo":
        os.mkfifo(tab)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        for data, named, zone in [
            (_BERLIN, "", ""),
            (_BERLIN, "Europe/Paris", "Europe/Paris"),
            (_SALTA, "", "America/Argentina/Salta"),
            (_UTC, "", "UTC"),
        ]:
            host_timezone._LOCALTIME.write_bytes(data)
            host_timezone._ETC_TIMEZONE.write_text(named, encoding="utf-8")
            assert host_timezone.detect_host_timezone() == zone
    assert _warnings(caplog) == [_unheld("Europe/Paris")]


@pytest.mark.parametrize("checked", [len(_ZONE1970_TAB), 64 * 1024])
def test_a_zone1970_tab_that_grows_after_its_size_is_read_is_not_taken(
    checked, zone_tree, monkeypatch
) -> None:
    """Its read stops one byte past the size checked, at the 64 KiB bound too, so the table counts
    as missing."""
    tab = zone_tree / "zone1970.tab"
    tab.write_bytes(_ZONE1970_TAB.ljust(checked, b"#") + b"#" * 1024 * 1024)
    reads: dict[str, tuple[int, int]] = {}
    read = host_timezone.bounded_read_regular_file

    def _read(path: str, limit: int) -> bytes:
        data = read(path, limit)
        reads[path] = (limit, len(data))
        return data

    def _stat(path, *args, **kwargs):
        info = os.stat(path, *args, **kwargs)
        size = checked if os.fspath(path) == str(tab) else info.st_size
        return os.stat_result((*info[:6], size, *info[7:10]))

    monkeypatch.setattr(host_timezone, "os", types.SimpleNamespace(**{**vars(os), "stat": _stat}))
    monkeypatch.setattr(host_timezone, "bounded_read_regular_file", _read)
    host_timezone._LOCALTIME.write_bytes(_BERLIN)
    assert host_timezone.detect_host_timezone() == ""
    assert reads[str(tab)] == (checked + 1, checked + 1)


@posix_only
def test_a_fifo_swapped_in_after_the_stat_is_refused_unread(zone_tree, monkeypatch) -> None:
    """The stat says a regular file of the size wanted; the open, non-blocking, finds a FIFO."""
    os.mkfifo(host_timezone._LOCALTIME)

    def _stat(path, *args, **kwargs):
        info = os.stat(path, *args, **kwargs)
        if os.fspath(path) != str(host_timezone._LOCALTIME):
            return info
        return os.stat_result((stat.S_IFREG | 0o644, *info[1:6], len(_TOKYO), *info[7:10]))

    monkeypatch.setattr(host_timezone, "os", types.SimpleNamespace(**{**vars(os), "stat": _stat}))
    assert host_timezone._zone_file_bytes(host_timezone._LOCALTIME, len(_TOKYO)) == b""


def test_a_walk_past_the_entry_cap_names_nothing(zone_tree, tmp_path, monkeypatch) -> None:
    """Past the cap the walk names no zone, not even one an earlier root holds."""
    entries = sum(len(dirs) + len(files) for _, dirs, files in os.walk(zone_tree))
    monkeypatch.setattr(host_timezone, "_WALK_MAX_ENTRIES", entries)
    host_timezone._LOCALTIME.write_bytes(_TOKYO)
    assert host_timezone.detect_host_timezone() == "Asia/Tokyo"
    monkeypatch.setattr(zoneinfo, "TZPATH", (str(zone_tree), str(tmp_path / "etc")))
    assert host_timezone.detect_host_timezone() == ""
    host_timezone._ETC_TIMEZONE.write_text("Europe/Paris\n", encoding="utf-8")
    assert host_timezone.detect_host_timezone() == "Europe/Paris"


def test_the_walk_counts_each_entry_as_its_folder_lists_it(zone_tree, monkeypatch) -> None:
    """So it stops inside a folder at the cap, never listing a huge folder whole first."""
    listed: list[str] = []

    @contextlib.contextmanager
    def _scandir(path):
        with os.scandir(path) as listing:
            yield (listed.append(entry.name) or entry for entry in listing)

    monkeypatch.setattr(
        host_timezone, "os", types.SimpleNamespace(**{**vars(os), "scandir": _scandir})
    )
    monkeypatch.setattr(host_timezone, "_WALK_MAX_ENTRIES", 3)
    assert host_timezone._names_holding(_TOKYO) is None
    assert len(listed) == 4


def test_no_name_below_a_root_has_a_zoneinfo_posix_or_right_part(zone_tree, monkeypatch) -> None:
    """A root above a zoneinfo tree would name ``zoneinfo/Asia/Tokyo``, a key that loads only
    because that root is on ``zoneinfo.TZPATH``."""
    for variant in ("posix", "right"):
        (zone_tree / "Asia" / variant).mkdir()
        (zone_tree / "Asia" / variant / "Tokyo").write_bytes(_TOKYO)
    assert host_timezone._names_holding(_TOKYO) == {"Asia/Tokyo", "Japan"}
    monkeypatch.setattr(zoneinfo, "TZPATH", (str(zone_tree.parent),))
    assert host_timezone._names_holding(_TOKYO) == set()


@pytest.mark.parametrize("table", [True, False])
def test_a_utc_copy_with_no_utc_file_is_etc_utc(table, zone_tree) -> None:
    """``Etc/UTC`` before ``Etc/UCT``, its alias, which sorts first."""
    (zone_tree / "UTC").unlink()
    if not table:
        (zone_tree / "zone1970.tab").unlink()
    host_timezone._LOCALTIME.write_bytes(_UTC)
    assert host_timezone.detect_host_timezone() == "Etc/UTC"


@pytest.mark.parametrize("kind", ["oversize", pytest.param("fifo", marks=posix_only)])
def test_an_etc_timezone_that_is_no_small_regular_file_is_not_read(kind, zone_tree, caplog) -> None:
    """It is read as a zone file is, so a FIFO there is skipped, not opened."""
    if kind == "fifo":
        os.mkfifo(host_timezone._ETC_TIMEZONE)
    else:
        host_timezone._ETC_TIMEZONE.write_text("Europe/Paris" + "\n" * 64 * 1024, encoding="utf-8")
    host_timezone._LOCALTIME.write_bytes(_TOKYO)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        assert host_timezone.detect_host_timezone() == "Asia/Tokyo"
    assert _warnings(caplog) == []


@posix_only
def test_an_etc_timezone_zone_behind_a_folder_link_is_taken_as_written(zone_tree, tmp_path) -> None:
    """The walk follows no folder link, but the zone ``/etc/timezone`` names is read by name."""
    (zone_tree / "Asia").rename(tmp_path / "asia")
    (zone_tree / "Asia").symlink_to(tmp_path / "asia", target_is_directory=True)
    host_timezone._LOCALTIME.write_bytes(_TOKYO)
    host_timezone._ETC_TIMEZONE.write_text("Asia/Tokyo\n", encoding="utf-8")
    assert host_timezone.detect_host_timezone() == "Asia/Tokyo"
    host_timezone._ETC_TIMEZONE.unlink()
    assert host_timezone.detect_host_timezone() == "Japan"


def test_a_zone_counts_by_the_first_file_zoneinfo_reads(zone_tree, tmp_path, monkeypatch) -> None:
    shadow = tmp_path / "first" / "Asia" / "Tokyo"
    shadow.parent.mkdir(parents=True)
    shadow.write_bytes(_zone("elsewhere"))
    monkeypatch.setattr(zoneinfo, "TZPATH", (str(tmp_path / "first"), str(zone_tree)))
    host_timezone._LOCALTIME.write_bytes(_TOKYO)
    assert host_timezone.detect_host_timezone() == "Japan"


@pytest.mark.parametrize(
    "localtime",
    ["no-zone", "unloadable", "no-tzif", "missing", pytest.param("fifo", marks=posix_only)],
)
def test_a_localtime_no_zone_holds_leaves_etc_timezone_as_written(
    localtime, zone_tree, caplog
) -> None:
    """``unloadable`` holds zone bytes only a name ``ZoneInfo`` refuses holds; a FIFO is never
    opened."""
    if localtime == "fifo":
        os.mkfifo(host_timezone._LOCALTIME)
    elif localtime != "missing":
        data = {"no-zone": _zone("nowhere"), "no-tzif": b"not a zone file"}
        host_timezone._LOCALTIME.write_bytes(data.get(localtime, _ZONES["Not/A_Zone"]))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        assert host_timezone.detect_host_timezone() == ""
        host_timezone._ETC_TIMEZONE.write_text("Europe/Paris\n", encoding="utf-8")
        assert host_timezone.detect_host_timezone() == "Europe/Paris"
        assert host_timezone.detect_host_timezone() == "Europe/Paris"
    # Only a zone file can disagree: with none the C library runs on UTC whatever is named.
    zone_file = localtime in ("no-zone", "unloadable")
    assert _warnings(caplog) == ([_unheld("Europe/Paris")] if zone_file else [])


def test_the_walk_runs_again_only_when_the_copy_or_its_zone_file_changes(
    zone_tree, monkeypatch
) -> None:
    """A refresh runs on every timer tick; the copy's bytes, not its mtime, are the key."""
    walks: list[bytes] = []
    walk = host_timezone._names_holding
    monkeypatch.setattr(
        host_timezone, "_names_holding", lambda data: walks.append(data) or walk(data)
    )
    host_timezone._LOCALTIME.write_bytes(_TOKYO)
    assert [host_timezone.detect_host_timezone() for _ in "ab"] == ["Asia/Tokyo"] * 2
    host_timezone._LOCALTIME.write_bytes(_TOKYO)  # the same bytes, a new mtime
    os.utime(host_timezone._LOCALTIME, ns=(1, 1))
    assert host_timezone.detect_host_timezone() == "Asia/Tokyo"
    assert walks == [_TOKYO]
    host_timezone._LOCALTIME.write_bytes(_SALTA)
    assert host_timezone.detect_host_timezone() == "America/Argentina/Salta"
    (zone_tree / "America" / "Argentina" / "Salta").write_bytes(_zone("Salta, rewritten"))
    assert [host_timezone.detect_host_timezone() for _ in "ab"] == ["", ""]
    assert walks == [_TOKYO, _SALTA, _SALTA]


def test_a_zone_tree_installed_after_a_miss_is_walked(zone_tree, tmp_path, monkeypatch) -> None:
    """Each root's inode and mtime are in the cache key, so a tree that appears is read."""
    later = tmp_path / "later"
    monkeypatch.setattr(zoneinfo, "TZPATH", (str(later),))
    host_timezone._LOCALTIME.write_bytes(_TOKYO)
    assert host_timezone.detect_host_timezone() == ""
    shutil.copytree(zone_tree, later, symlinks=True)
    assert host_timezone.detect_host_timezone() == "Asia/Tokyo"


@pytest.mark.parametrize("named", ["", "Asia/Tokyo", "Europe/Paris"])
def test_a_slim_copy_of_a_fat_zone_file_is_that_zone(named, zone_tree, caplog) -> None:
    """Fat and slim files of one zone differ only in the v1 block a 64-bit C library skips."""
    for name in ("Asia/Tokyo", "Japan"):
        (zone_tree / name).write_bytes(_FAT_TOKYO)
    host_timezone._LOCALTIME.write_bytes(_SLIM_TOKYO)
    host_timezone._ETC_TIMEZONE.write_text(f"{named}\n", encoding="utf-8")
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        assert host_timezone.detect_host_timezone() == "Asia/Tokyo"
    etc_timezone, localtime = host_timezone._ETC_TIMEZONE, host_timezone._LOCALTIME
    stale = f"{etc_timezone} names {named!r}, but {localtime} is a copy of Asia/Tokyo; using it"
    assert _warnings(caplog) == ([stale] if named == "Europe/Paris" else [])


@posix_only
@pytest.mark.parametrize("named", ["", "Europe/Paris"])
def test_a_link_to_a_zone_file_outside_zoneinfo_is_that_zone(
    named, zone_tree, tmp_path, caplog
) -> None:
    """``/etc/localtime`` -> ``/opt/tz/Tokyo``: its path names no zone, so its data does."""
    target = tmp_path / "opt" / "tz" / "Tokyo"
    target.parent.mkdir(parents=True)
    target.write_bytes(_TOKYO)
    host_timezone._LOCALTIME.symlink_to(target)
    host_timezone._ETC_TIMEZONE.write_text(f"{named}\n", encoding="utf-8")
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        assert host_timezone.detect_host_timezone() == "Asia/Tokyo"
    etc_timezone, localtime = host_timezone._ETC_TIMEZONE, host_timezone._LOCALTIME
    stale = f"{etc_timezone} names {named!r}, but {localtime} is a copy of Asia/Tokyo; using it"
    assert _warnings(caplog) == ([stale] if named else [])


def test_the_zone_data_of_a_v1_or_malformed_file_is_all_of_it() -> None:
    assert host_timezone._zone_data(_FAT_TOKYO) == host_timezone._zone_data(_SLIM_TOKYO)
    assert _FAT_TOKYO != _SLIM_TOKYO
    v1 = b"TZif" + bytes(40)
    assert host_timezone._zone_data(v1) == v1
    assert host_timezone._zone_data(_TOKYO) == _TOKYO

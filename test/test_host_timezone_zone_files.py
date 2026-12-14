"""A ``TZ`` that names a zone file, the file the C library reads, gives that file's zone; one
naming ``/etc/localtime``, or no zone, gives the system zone. Trees under ``tmp_path`` stand in
for ``zoneinfo.TZPATH``: real zone names, which ``ZoneInfo`` loads from the system."""

from __future__ import annotations

import logging
import sys
import types
import zoneinfo

import pytest

import kiro_crew.cron as cron
from kiro_crew import host_timezone, platform_compat

#: Windows reads its zone from the registry, and a file symlink there needs a privilege.
posix_only = pytest.mark.skipif(not platform_compat.IS_POSIX, reason="TZ paths and symlinks")

_LOGGER = "kiro_crew.host_timezone"
_NO_NAME = "names no zone file whose path gives an IANA time zone installed with its bytes"


def _zone(text: str) -> bytes:
    """Synthetic zone file contents, all of one size, so only the bytes tell two apart."""
    return f"TZif2 synthetic {text}".encode().ljust(48, b".")


_TOKYO = _zone("Asia/Tokyo")
_UTC = _zone("Etc/UTC")
_ZONES = {
    "Asia/Tokyo": _TOKYO,
    "Japan": _TOKYO,
    "Etc/UTC": _UTC,
    "Etc/UCT": _UTC,
    "UTC": _UTC,
    "Europe/Paris": _zone("Europe/Paris"),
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
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(zoneinfo, "TZPATH", (str(root),))
    monkeypatch.setattr(host_timezone, "_LOCALTIME", etc / "localtime")
    monkeypatch.setattr(host_timezone, "_ETC_TIMEZONE", etc / "timezone")
    return root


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
@pytest.mark.parametrize("kind", ["link", "no-tz"])
def test_a_tz_naming_etc_localtime_is_the_system_zone(
    kind, zone_tree, tmp_path, monkeypatch, caplog
) -> None:
    """``TZ=:/etc/localtime`` names the system zone; ``no-tz`` reads a link to a link, no TZ."""
    if kind == "link":
        host_timezone._LOCALTIME.symlink_to(zone_tree / "Asia" / "Tokyo")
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
        "missing": (zone_tree / "Europe" / "Berlin", b""),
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

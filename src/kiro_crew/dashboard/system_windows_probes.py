"""Windows sources for the System page's process count, network counters and architecture.

Windows has neither ``ps`` nor ``/proc``, so the probes in ``handlers_system``
read these instead, all without spawning a process:

- process command lines from a Toolhelp snapshot of the pids plus
  ``ntdll!NtQueryInformationProcess(ProcessCommandLineInformation)`` per pid
  (the shared reader in ``kiro_crew.windows_command_line``), which reads a busy
  host's table in well under a second;
- interface byte counters from ``iphlpapi!GetIfTable2``, which reports 64-bit
  ``InOctets`` / ``OutOctets`` per interface, cheap enough for the page's live
  network graph;
- the host's own architecture from ``kernel32!IsWow64Process2``, which names it
  even to an x64 process that Windows on ARM64 emulates. The diagnostics
  bundle's ``machine:`` line reads it too, through ``windows_machine_label``.

Each reader answers ``None`` when its source cannot be read, so a caller can tell
"could not measure" apart from a real zero.
"""

from __future__ import annotations

import ctypes
import logging
from typing import Sequence

from kiro_crew import platform_compat, windows_command_line

logger = logging.getLogger(__name__)


def windows_process_command_lines(signatures: Sequence[str]) -> list[tuple[int, str]] | None:
    """Return ``(pid, command line)`` for every process whose command line holds a signature.

    Reads the process table in this process: one Toolhelp snapshot for the pids, then
    each process's command line through ``NtQueryInformationProcess``, matched
    case-insensitively. A process this user cannot open, or one that exits during the
    walk, is skipped. Answers ``None`` when the process table itself cannot be read.
    """
    if not signatures:
        return []
    try:
        reader = windows_command_line.command_line_reader()
        pids = sorted(platform_compat._windows_process_parent_map()) if reader else []
    except OSError as exc:
        logger.debug("Windows process table unreadable: %s", exc)
        return None
    if reader is None:
        return None
    wanted = [sig.lower() for sig in signatures]
    rows: list[tuple[int, str]] = []
    for pid in pids:
        cmd = reader(pid)
        if cmd is not None and any(sig in cmd.lower() for sig in wanted):
            rows.append((pid, cmd))
    return rows


# ``MIB_IF_ROW2`` from netioapi.h, laid out field by field so ctypes computes the
# same offsets as the Windows SDK (1352 bytes on x64). WCHAR arrays are spelled as
# ``c_uint16`` so the layout is the same on every host the tests run on.
_IF_MAX_STRING_SIZE = 256
_IF_MAX_PHYS_ADDRESS_LENGTH = 32
_IF_TYPE_SOFTWARE_LOOPBACK = 24
# A tunnel interface (Teredo, IP-HTTPS, 6to4) carries bytes that also cross the
# adapter beneath it.
_IF_TYPE_TUNNEL = 131
# Bit 1 of ``InterfaceAndOperStatusFlags``: an NDIS filter interface, which
# repeats the counters of the adapter it is stacked on.
_IF_FLAG_FILTER_INTERFACE = 0x02


class _Guid(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_uint8 * 8),
    ]


class _MibIfRow2(ctypes.Structure):
    _fields_ = [
        ("InterfaceLuid", ctypes.c_uint64),
        ("InterfaceIndex", ctypes.c_uint32),
        ("InterfaceGuid", _Guid),
        ("Alias", ctypes.c_uint16 * (_IF_MAX_STRING_SIZE + 1)),
        ("Description", ctypes.c_uint16 * (_IF_MAX_STRING_SIZE + 1)),
        ("PhysicalAddressLength", ctypes.c_uint32),
        ("PhysicalAddress", ctypes.c_uint8 * _IF_MAX_PHYS_ADDRESS_LENGTH),
        ("PermanentPhysicalAddress", ctypes.c_uint8 * _IF_MAX_PHYS_ADDRESS_LENGTH),
        ("Mtu", ctypes.c_uint32),
        ("Type", ctypes.c_uint32),
        ("TunnelType", ctypes.c_int32),
        ("MediaType", ctypes.c_int32),
        ("PhysicalMediumType", ctypes.c_int32),
        ("AccessType", ctypes.c_int32),
        ("DirectionType", ctypes.c_int32),
        ("InterfaceAndOperStatusFlags", ctypes.c_uint8),
        ("OperStatus", ctypes.c_int32),
        ("AdminStatus", ctypes.c_int32),
        ("MediaConnectState", ctypes.c_int32),
        ("NetworkGuid", _Guid),
        ("ConnectionType", ctypes.c_int32),
        ("TransmitLinkSpeed", ctypes.c_uint64),
        ("ReceiveLinkSpeed", ctypes.c_uint64),
        ("InOctets", ctypes.c_uint64),
        ("InUcastPkts", ctypes.c_uint64),
        ("InNUcastPkts", ctypes.c_uint64),
        ("InDiscards", ctypes.c_uint64),
        ("InErrors", ctypes.c_uint64),
        ("InUnknownProtos", ctypes.c_uint64),
        ("InUcastOctets", ctypes.c_uint64),
        ("InMulticastOctets", ctypes.c_uint64),
        ("InBroadcastOctets", ctypes.c_uint64),
        ("OutOctets", ctypes.c_uint64),
        ("OutUcastPkts", ctypes.c_uint64),
        ("OutNUcastPkts", ctypes.c_uint64),
        ("OutDiscards", ctypes.c_uint64),
        ("OutErrors", ctypes.c_uint64),
        ("OutUcastOctets", ctypes.c_uint64),
        ("OutMulticastOctets", ctypes.c_uint64),
        ("OutBroadcastOctets", ctypes.c_uint64),
        ("OutQLen", ctypes.c_uint64),
    ]


class _MibIfTable2Header(ctypes.Structure):
    """The fixed head of ``MIB_IF_TABLE2``; the rows start at the next 8-byte boundary."""

    _fields_ = [("NumEntries", ctypes.c_uint32), ("_pad", ctypes.c_uint32)]


def _sum_interface_octets(rows: Sequence[_MibIfRow2]) -> tuple[int, int]:
    """Total received and sent bytes, skipping loopback, tunnel and NDIS filter rows."""
    rx_total = 0
    tx_total = 0
    for row in rows:
        if row.Type in (_IF_TYPE_SOFTWARE_LOOPBACK, _IF_TYPE_TUNNEL):
            continue
        if row.InterfaceAndOperStatusFlags & _IF_FLAG_FILTER_INTERFACE:
            continue
        rx_total += int(row.InOctets)
        tx_total += int(row.OutOctets)
    return rx_total, tx_total


def windows_network_octets() -> tuple[int, int] | None:
    """Return the host's total ``(received, sent)`` bytes, or ``None`` when unreadable."""
    try:
        iphlpapi = ctypes.WinDLL("iphlpapi")  # type: ignore[attr-defined]
        get_table = iphlpapi.GetIfTable2
        free_table = iphlpapi.FreeMibTable
    except (AttributeError, OSError) as exc:
        logger.debug("GetIfTable2 unavailable: %s", exc)
        return None
    get_table.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    get_table.restype = ctypes.c_uint32
    free_table.argtypes = [ctypes.c_void_p]
    free_table.restype = None
    table = ctypes.c_void_p()
    status = get_table(ctypes.byref(table))
    if status != 0 or not table.value:
        logger.debug("GetIfTable2 returned status %s", status)
        return None
    try:
        header = _MibIfTable2Header.from_address(table.value)
        rows = (_MibIfRow2 * header.NumEntries).from_address(
            table.value + ctypes.sizeof(_MibIfTable2Header)
        )
        return _sum_interface_octets(list(rows))
    finally:
        free_table(table)


#: ``IMAGE_FILE_MACHINE_*`` values ``IsWow64Process2`` answers for the host, spelled
#: as ``platform.machine()`` spells an architecture on Windows (the names
#: ``PROCESSOR_ARCHITECTURE`` takes).
_IMAGE_FILE_MACHINE_NAMES = {
    0x014C: "x86",
    0x01C4: "ARM",
    0x8664: "AMD64",
    0xAA64: "ARM64",
}


def windows_host_machine() -> str | None:
    """The host's native architecture, spelled as ``platform.machine()`` spells it.

    Read from the native machine ``kernel32!IsWow64Process2`` answers for this
    process. The ``PROCESSOR_*`` variables cannot tell it: an x64 process that
    Windows on ARM64 emulates reads ``PROCESSOR_ARCHITECTURE=AMD64`` and gets no
    ``PROCESSOR_ARCHITEW6432``, which only a WOW64 (32-bit) process is given, so
    ``platform.machine()`` names the process, not the host. Answers ``None`` off
    Windows, on a Windows without the call (before Windows 10 1709), when the
    call fails, or for a machine value not in the table.
    """
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        is_wow64_process2 = kernel32.IsWow64Process2
        current_process = kernel32.GetCurrentProcess
    except (AttributeError, OSError) as exc:
        logger.debug("IsWow64Process2 unavailable: %s", exc)
        return None
    current_process.argtypes = []
    current_process.restype = ctypes.c_void_p
    is_wow64_process2.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint16),
        ctypes.POINTER(ctypes.c_uint16),
    ]
    is_wow64_process2.restype = ctypes.c_int
    process_machine = ctypes.c_uint16(0)
    native_machine = ctypes.c_uint16(0)
    if not is_wow64_process2(
        current_process(), ctypes.byref(process_machine), ctypes.byref(native_machine)
    ):
        error = ctypes.get_last_error()  # type: ignore[attr-defined]
        logger.debug("IsWow64Process2 failed: error %s", error)
        return None
    return _IMAGE_FILE_MACHINE_NAMES.get(native_machine.value)


def machine_label(process_machine: str, host_machine: str | None) -> str:
    """*process_machine*, with the host's architecture when the two differ.

    ``AMD64 (emulated on ARM64)`` for an x64 process on Windows on ARM64. The
    process architecture alone when the host is the same or could not be read,
    and the host's alone when the process architecture is empty.
    """
    if not host_machine or host_machine.casefold() == process_machine.casefold():
        return process_machine
    if not process_machine:
        return host_machine
    return f"{process_machine} (emulated on {host_machine})"


def windows_machine_label(process_machine: str) -> str:
    """*process_machine* labelled with this Windows host's architecture (``machine_label``).

    One helper for the System page's ``arch`` and the diagnostics bundle's
    ``machine:`` line, so the two name an emulated host the same way.
    """
    return machine_label(process_machine, windows_host_machine())

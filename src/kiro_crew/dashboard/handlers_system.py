"""System metrics and status handlers — CPU, memory, network, disk monitoring."""

from __future__ import annotations

import asyncio
import contextlib
import getpass
import hashlib
import hmac
import logging
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from aiohttp import web

import kiro_crew
from kiro_crew import platform_compat
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.paths import config_dir, data_home, peek_data_home
from kiro_crew.dashboard import dev_switches_at_start, entry_gate, system_windows_probes
from kiro_crew.dashboard.state import (
    DashboardState,
)
from kiro_crew.dashboard.status_counts import cached_status_snapshot, yolo_grant_fields
from kiro_crew.embeddings import (
    _load_llama_class,
    _platform_libs_dirname,
    get_shared_embedder,
    model_file_present,
    ollama_backend_selected,
)
from kiro_crew.executors import system_metrics_executor
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.owner_only_files import publish_staged_once, restrict_file_to_owner_soft
from kiro_crew.platform import current_context
from kiro_crew.safety_override import (
    cached_disabled_approval_modes,
    safety_override,
    until_shutdown_permitted,
)
from kiro_crew.stats import Stats

logger = logging.getLogger(__name__)


def _resolve_tool(name: str, fallback: str) -> str:
    """The absolute path to run the system command *name* with.

    Looked up in the fixed system directories only, never on ``PATH``: the
    gateway's ``PATH`` can lead with a directory the agent can write
    (``~/.local/bin``), and these commands run in the gateway, outside the
    sandbox, on every metrics poll. The command's known location stands in when
    no system directory has it, so a missing tool fails the same way it did.
    """
    return platform_compat.trusted_system_bin_quiet(name) or fallback


# Absolute paths for the system commands the metrics read, resolved once at import.
_SYSCTL = _resolve_tool("sysctl", "/usr/sbin/sysctl")
_NETSTAT = _resolve_tool("netstat", "/usr/sbin/netstat")
_PS = _resolve_tool("ps", "/bin/ps")
# No fixed fallback: with no system ``pgrep`` the darwin child count reads 0.
_PGREP = platform_compat.trusted_system_bin_quiet("pgrep")

# Server-side network speed tracking (survives page refresh)
_prev_net: dict[str, float] = {"rx": 0.0, "tx": 0.0, "ts": 0.0}
_net_speed: dict[str, float] = {"rx_kbs": 0.0, "tx_kbs": 0.0}

# Server-side process CPU % tracking (delta of cpu_time / wall_time)
_prev_cpu: dict[str, float] = {"total": 0.0, "ts": 0.0}
_proc_cpu_pct: float = 0.0

# Server-side system CPU % tracking (/proc/stat busy/total jiffy delta)
_prev_sys_cpu: dict[str, float] = {"busy": 0.0, "total": 0.0}
_sys_cpu_pct: float = 0.0

# Last-known Windows system CPU % (GetSystemTimes delta returns None on the
# first sample; reuse the previous value so the header doesn't flash to 0).
_last_win_cpu_pct: float = 0.0

#: Whether this process has already WARNED that the live system-wide memory
#: probe in :func:`_collect_system_metrics` came up empty.
_live_mem_probe_reported: bool = False


def _live_mem_probe_unavailable(reason: str, *, exc_info: bool = False) -> None:
    """Say that the live system-wide memory probe produced no figures.

    One WARNING per process, DEBUG after that: the probe re-runs every time
    the :data:`_METRICS_CACHE_TTL` window lapses while a dashboard polls
    ``/api/system``, so a host whose ``/proc/meminfo`` stays unreadable would
    otherwise warn on every collection. Every failure still leaves one record,
    so the gap stays diagnosable from the product's own logs. The static probe
    in :func:`_get_static_system_info` is a separate path with its own policy.
    """
    global _live_mem_probe_reported
    level = logging.DEBUG if _live_mem_probe_reported else logging.WARNING
    _live_mem_probe_reported = True
    # Phrased as what the LIVE probe did not publish: the payload may still
    # carry a mem_total_gb the static probe read once at startup.
    logger.log(
        level,
        "%s; the live probe published no mem_total_gb/mem_used_gb/mem_free_gb",
        reason,
        exc_info=exc_info or None,
    )


# Cached static system info (computed once)
_STATIC_SYSTEM_INFO: dict[str, object] | None = None


def _system_cpu_pct_from_proc_stat() -> float | None:
    """System CPU % from the /proc/stat busy/total jiffy delta since the last
    call; iowait and steal count as busy. Returns None on non-Linux or the
    first (pre-delta) sample so the caller can fall back to ps."""
    try:
        with open("/proc/stat") as f:
            fields = f.readline().split()
        if len(fields) < 5 or fields[0] != "cpu":
            return None
        # First 8 cols only (user..steal); guest/guest_nice are already
        # folded into user/nice, so summing them would double-count.
        vals = [float(x) for x in fields[1:9]]
    except (OSError, ValueError):
        return None
    total = sum(vals)
    busy = total - vals[3]  # vals[3] is idle; iowait/steal stay in busy
    global _sys_cpu_pct
    prev_total, prev_busy = _prev_sys_cpu["total"], _prev_sys_cpu["busy"]
    _prev_sys_cpu["total"], _prev_sys_cpu["busy"] = total, busy
    if prev_total <= 0:
        return None  # first sample, no delta yet
    dtotal = total - prev_total
    if dtotal <= 0:
        return _sys_cpu_pct  # counters didn't advance; reuse last value
    _sys_cpu_pct = min(100.0, max(0.0, round((busy - prev_busy) / dtotal * 100, 1)))
    return _sys_cpu_pct


# Eager fallback salt — trivial cost (32 bytes), eliminates race under run_in_executor
_IN_MEMORY_SALT: bytes = secrets.token_bytes(32)


def _get_telemetry_salt() -> bytes:
    """Return a per-install random salt, generating one on first run."""
    try:
        salt_file = config_dir() / "telemetry_salt"
        if salt_file.exists():
            data = salt_file.read_bytes()
            if len(data) == 32:
                return data
            # corrupted/truncated — remove before regenerating
            salt_file.unlink(missing_ok=True)
        salt_file.parent.mkdir(parents=True, exist_ok=True)
        salt = secrets.token_bytes(32)
        tmp_fd, tmp_path = tempfile.mkstemp(dir=str(salt_file.parent))
        try:
            os.write(tmp_fd, salt)
            os.close(tmp_fd)
            tmp_fd = -1
            restrict_file_to_owner_soft(tmp_path)  # the hard link shares the DACL
            if publish_staged_once(tmp_path, salt_file):
                return salt
            data = salt_file.read_bytes()
            if len(data) == 32:
                return data
            raise OSError("incomplete salt file")
        finally:
            if tmp_fd >= 0:
                with contextlib.suppress(OSError):
                    os.close(tmp_fd)
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)
    except (RuntimeError, KeyError, OSError):
        return _IN_MEMORY_SALT


def _yolo_duration_fields() -> tuple[str, bool, list[str]]:
    """``(configured_duration, until_shutdown_permitted, disabled_approval_modes)``.

    The first two touch the filesystem — the config read, and the ``yolo_duration``
    governance resolution (``iterdir``/``stat`` over the profiles dir) — so this runs
    in a worker thread, never on the event loop. ``/api/status`` is polled
    continuously; doing this inline stalls the whole gateway on a slow home. The
    disabled-modes list does NOT touch the filesystem (it reads the verdict pushed at
    ceiling install) and only rides along here because it belongs in the same frame.
    """
    try:
        label = str(KiroCrewConfig.load().agent.yolo_duration)
    except Exception:
        logger.debug("could not read agent.yolo_duration for status", exc_info=True)
        label = "6h"
    try:
        permitted = bool(until_shutdown_permitted())
    except Exception:
        logger.debug("could not resolve until_shutdown permission", exc_info=True)
        permitted = True
    # ONE shared reader with ``status_snapshot`` AND with the per-tool-call
    # enforcement predicate, so the HTTP, SSE and WS status frames cannot report a
    # list the enforcement path disagrees with.
    disabled_modes = cached_disabled_approval_modes()
    return label, permitted, disabled_modes


def _gateway_memory_fields() -> tuple[int, int]:
    """``(gateway_rss_mb, watchdog_rss_max_mb)`` for the status payload.

    The live resident set of THIS process (``platform_compat.proc_rss_bytes``,
    the same reading ``/api/system`` reports as ``proc_mem_mb``) and the
    configured per-session tree ceiling (``session.watchdog_rss_max_mb``; ``0``
    when disabled). Both reads can touch the filesystem, so this runs in a
    worker thread. Each degrades independently to ``0`` — an unreadable RSS
    must not hide the ceiling, nor the reverse.
    """
    try:
        rss_mb = int(platform_compat.proc_rss_bytes() // (1024 * 1024))
    except Exception:
        logger.debug("could not read gateway RSS for status", exc_info=True)
        rss_mb = 0
    try:
        ceiling = int(KiroCrewConfig.load().session.watchdog_rss_max_mb)
    except Exception:
        logger.debug("could not read session.watchdog_rss_max_mb for status", exc_info=True)
        ceiling = 0
    return rss_mb, max(0, ceiling)


def _slack_v2_at_start() -> bool:
    from kiro_crew.channel_host.boot import preview_at_start

    return preview_at_start()


def _wecom_v2_at_start() -> bool:
    from kiro_crew.channel_host import boot

    return "wecom_v2" in boot.started_previews


def _mcp_events_at_start() -> bool:
    from kiro_crew.channel_host.auto_boot import preview_at_start

    return preview_at_start()


def _bot_messaging_at_start() -> bool:
    """The bot_messaging switch as this gateway read it at start, policy aside."""
    from kiro_crew.channel_host import bot_messaging_boot

    return bot_messaging_boot.started_with_preview


def _slack_v2_configured() -> bool:
    """Whether ``channel_servers.servers`` names at least one server (a config read)."""
    try:
        return bool(KiroCrewConfig.load().channel_servers.servers)
    except Exception:
        logger.debug("could not read channel_servers.servers for status", exc_info=True)
        return False


async def api_status(request: web.Request) -> web.Response:
    state: DashboardState = request.app["state"]
    uptime = time.time() - state.start_time

    # Route the lesson/cron counts through the ONE gateway-wide cache all three
    # status emitters share, so the counts never compute inline on the event
    # loop (JSONL + sqlite COUNT under the vector store lock, and a crons.json
    # parse) — the freeze class no-blocking-call-on-event-loop guards against.
    data = await cached_status_snapshot(state)
    # Off-loop until it is cached: the first read starts two ``sysctl`` children on macOS.
    static_info = _STATIC_SYSTEM_INFO
    if static_info is None:
        static_info = await asyncio.to_thread(_get_static_system_info)
    if state._owner_hash is not None:
        owner_hash = state._owner_hash
    else:
        loop = asyncio.get_running_loop()
        try:
            owner_hash = await loop.run_in_executor(None, _get_owner_hash, state)
        except Exception:
            owner_hash = "unknown"
    # Off-loop: the duration values hit the filesystem (see _yolo_duration_fields).
    yolo_duration, until_shutdown_ok, disabled_approval_modes = await asyncio.to_thread(
        _yolo_duration_fields
    )
    # Off-loop for the same reason: the RSS read is procfs I/O on Linux and the
    # ceiling is a config read.
    gateway_rss_mb, watchdog_rss_max_mb = await asyncio.to_thread(_gateway_memory_fields)
    slack_v2_configured = await asyncio.to_thread(_slack_v2_configured)
    # Off-loop: a few stat calls under the data home. The Settings page and the
    # New Bot dialog read it to say when another account owns the files.
    from kiro_crew.data_home_owner import check_data_home

    data_home_access = (await asyncio.to_thread(check_data_home, data_home())).to_json()
    map_writes_refused = bool(state.sessions._session_map.writes_refused())
    data.update(
        {
            "uptime_secs": int(uptime),
            "messages_received": data["messages"],
            "cron": state.crons.status(),
            "stats": Stats().snapshot(),
            "stats_summary": Stats().summary(),
            "update_progress": state._update_progress,
            "version": kiro_crew.__version__,
            "platform": sys.platform,
            # The gateway's own live resident set and the per-session tree
            # ceiling the cleanup watchdog recycles at (0 = disabled), so
            # `kirocrew status` can show what is bounding memory without the
            # operator opening the System page.
            "gateway_rss_mb": gateway_rss_mb,
            "watchdog_rss_max_mb": watchdog_rss_max_mb,
            "data_home_access": data_home_access,
            # The slack_v2 switch as this gateway read it at start (off while
            # mcp_events, which it requires, was off).
            "slack_v2_at_start": _slack_v2_at_start(),
            # The wecom_v2 switch as this gateway read it at start.
            "wecom_v2_at_start": _wecom_v2_at_start(),
            # The mcp_events switch as this gateway read it at start.
            "mcp_events_at_start": _mcp_events_at_start(),
            # Whether this gateway runs bot messaging, which it starts at start only.
            "bot_messaging_at_start": _bot_messaging_at_start(),
            # The Developer page's start-only config switches as this gateway read
            # them at start (``dev_switches_at_start``); null before boot read them.
            "dev_switches_at_start": dev_switches_at_start.at_start(),
            # Whether those switches have a chat wake inbox on this running gateway.
            "dev_switches_wake_inbox": dev_switches_at_start.wake_inbox_set(),
            # The one row that needs a chat inbox on this computer (webhook messages).
            "dev_switches_local_wake_inbox": dev_switches_at_start.local_wake_inbox_set(),
            # Whether config names a Slack v2 server: until it does, a restart starts none.
            "slack_v2_configured": slack_v2_configured,
            # Why the entry port was closed while the gateway runs; "" when it was not.
            "entry_port_closed": entry_gate.closed_reason(request.app),
            # Why session-map writes fail after an unreadable startup read, and the fix.
            "session_map_writes_refused": map_writes_refused,
            "session_map_remedy": (
                "session_map.json could not be read at startup, so its chat and channel"
                " bindings are not loaded and no change to the map is saved; restart the"
                " gateway once the file is readable"
                if map_writes_refused
                else ""
            ),
            **yolo_grant_fields(),
            # The configured ad-hoc duration, and whether policy allows the
            # no-timed-expiry option — the Settings card lock-badges it when not.
            "yolo_duration": yolo_duration,
            "yolo_until_shutdown_permitted": until_shutdown_ok,
            # Auto-approve modes forbidden by the ``approval_modes`` policy
            # scope (subset of trust_reads/trust/yolo); the chat-footer approval
            # picker hides each listed mode. Empty = all modes selectable.
            "disabled_approval_modes": disabled_approval_modes,
            "owner_id_hash": owner_hash,
            "os_type": static_info.get("os", ""),
            "arch": static_info.get("arch", ""),
            "cpu_count": static_info.get("cpu_count", 0),
            # ``None`` (JSON ``null``) when the static probe could not measure
            # the host's memory — the same "unknown, never a fake 0" signal
            # ``cron_jobs``/``lessons`` use — so a reader can tell a failed
            # probe apart from a host that genuinely reports 0 GB.
            "mem_total_gb": static_info.get("mem_total_gb"),
        }
    )
    # Frontend RUM config blob (PlatformContext telemetry).  The Default
    # TelemetryProvider returns None (RUM off), so the standalone status payload
    # is byte-for-byte unchanged and the SPA's RUM shim stays a no-op.  The
    # Amazon companion returns the Cognito/RUM config its frontend host consumes;
    # only then is a ``rum`` key added.  Best-effort — a telemetry-lookup failure
    # never breaks the status endpoint.
    try:
        rum_config = current_context().telemetry.frontend_rum_config()
        if rum_config is not None:
            data["rum"] = rum_config
    except Exception:
        logger.debug("frontend_rum_config lookup failed; RUM omitted", exc_info=True)
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():  # as frozen at start, not the saved switch; off sends no key
        data["runtime_fabric_at_start"] = True
    return web.json_response(data)


def _get_static_system_info() -> dict[str, object]:
    global _STATIC_SYSTEM_INFO
    if _STATIC_SYSTEM_INFO is not None:
        return _STATIC_SYSTEM_INFO

    arch = platform.machine()
    if sys.platform == "darwin":
        try:
            real_arch = (
                subprocess.check_output([_SYSCTL, "-n", "hw.optional.arm64"], timeout=2)
                .decode()
                .strip()
            )
            if real_arch == "1":
                arch = "arm64 (Apple Silicon)"
        except Exception:
            # Not Apple Silicon, or no answer: keep the arch as reported.
            pass
    elif sys.platform == "win32":
        # platform.machine() names the process on Windows (kiro_crew turns its
        # WMI source off), so an x64 build on Windows on ARM64 reads AMD64; name
        # the host beside it, as the diagnostics bundle's machine: line does.
        arch = system_windows_probes.windows_machine_label(arch)

    info: dict[str, object] = {
        "hostname": platform.node(),
        "os": f"{platform.system()} {platform.release()}",
        "python": sys.version.split()[0],
        "arch": arch,
        "pid": os.getpid(),
        "cpu_count": os.cpu_count() or 0,
        "cwd": os.getcwd(),
    }

    # Total memory (static) — cross-platform. A probe that comes up empty leaves
    # ``mem_total_gb`` OUT of the dict (readers use ``.get`` and ``/api/status``
    # projects the gap as ``null``) and says so once: this dict is cached for
    # the life of the process, so a silent miss here would otherwise be served
    # as an unexplained "unknown" until restart.
    if sys.platform == "darwin":
        try:
            out = subprocess.check_output([_SYSCTL, "-n", "hw.memsize"], timeout=2).decode().strip()
            info["mem_total_gb"] = round(int(out) / (1024**3), 1)
        except Exception:
            logger.warning(
                "could not read sysctl hw.memsize; mem_total_gb unavailable", exc_info=True
            )
    elif sys.platform == "linux":
        try:
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        total_bytes = int(line.split()[1]) * 1024
                        from kiro_crew.dashboard import session_transfer

                        limit, _headroom = session_transfer._cgroup_memory_bounds(
                            measured_only=True, agents=True
                        )
                        if limit is not None:
                            total_bytes = min(total_bytes, limit)
                        info["mem_total_gb"] = round(total_bytes / (1024**3), 1)
                        break
                else:
                    logger.warning("/proc/meminfo has no MemTotal line; mem_total_gb unavailable")
        except Exception:
            logger.warning("could not read /proc/meminfo; mem_total_gb unavailable", exc_info=True)
    elif sys.platform == "win32":
        mem = platform_compat.system_memory()
        if mem:
            info["mem_total_gb"] = round(mem[0] / (1024**3), 1)
        else:
            # system_memory() folds every failure into None, so there is no
            # exception to attach here.
            logger.warning("GlobalMemoryStatusEx returned nothing; mem_total_gb unavailable")

    _STATIC_SYSTEM_INFO = info
    return info


def _get_owner_hash(state: DashboardState) -> str:
    """Return a cached HMAC-SHA256 hash of the owner identity. Stored on state to avoid stale globals."""
    cached = getattr(state, "_owner_hash", None)
    if cached is not None:
        return cached
    try:
        raw_owner = state.owner_id or f"{platform.node()}:{getpass.getuser()}"
    except (OSError, KeyError):
        raw_owner = f"{platform.node()}:unknown"
    h = hmac.new(_get_telemetry_salt(), raw_owner.encode(), hashlib.sha256).hexdigest()
    state._owner_hash = h
    return h


def _macos_memory_gb(total_bytes: int, available_gb: float) -> tuple[float, float]:
    """Return ``(used_gb, free_gb)`` with free as the spawn floor's available figure.

    *available_gb* is ``subagent._macos_available_memory_gb()``, the Mach
    reading the spawn floor and ``resource_status`` throttle on and the one
    ``memory_pressure`` prints as its free percentage. Reading that one probe
    keeps the header's MEM gauge and the scheduler on a single number. Used is
    the rest of physical memory.
    """
    # Never exceed physical memory (the probe's page size is not sysctl's total).
    available_bytes = max(0, min(int(available_gb * (1024**3)), total_bytes))
    used_bytes = total_bytes - available_bytes

    used_gb = round(used_bytes / (1024**3), 1)
    free_gb = round((total_bytes - used_bytes) / (1024**3), 1)
    return used_gb, free_gb


#: Process-scan results, cached independently of the rest of the payload.
_proc_scan_cache: dict[str, object] = {}
_proc_scan_cache_ts: float = 0.0

#: How long a process COUNT may be reused.
#:
#: Deliberately much longer than :data:`_METRICS_CACHE_TTL`, because the two
#: answer different questions. CPU / memory / network are a live graph and are
#: meaningless stale; "how many MCP processes exist" is a slow-moving fact that
#: nobody reads at 2s resolution — and on any host without ``/proc`` it costs a
#: whole-machine ``ps`` walk to obtain, which grows with the process count the
#: shared MCP gateway multiplies. Tying it to the graph's refresh rate is what
#: made every poll pay for it.
_PROC_SCAN_CACHE_TTL = 15.0


def _scan_mcp_processes() -> dict[str, object]:
    """Count MCP-ecosystem processes by command-line signature.

    A single process may match multiple signatures (e.g. a sandboxed kiro-cli
    matches both "kirocrew_sandbox" and "kiro-cli"); per-category counts can
    overlap, while ``mcp_total`` dedups by PID. kiro-cli is an optional backend;
    the signature is harmless when it is not installed.

    Sandbox counting platform differences:
      Linux:  The namespace launcher (python3 ~/.kiro/crew/run/kirocrew_sandbox_*.py ...)
              forks — the parent stays alive with "kirocrew_sandbox" in its
              /proc/cmdline, so sandbox count is accurate.
      macOS:  sandbox-exec execs the target command, replacing the process
              image. The final cmdline becomes "kiro-cli ..." and the
              "kirocrew_sandbox" string (only in the -f path arg) is lost.
              Sandbox count will be 0 even when sandboxes are running.
      Windows: process command lines read in this process, a Toolhelp snapshot
              plus NtQueryInformationProcess (``system_windows_probes``), since
              there is no ``ps`` or ``/proc``.
    """
    try:
        _my = os.getpid()
        _counts: dict[str, int] = {"sandbox": 0, "kiro_cli": 0}
        _seen: set[str] = set()
        if sys.platform == "linux":
            for d in os.listdir("/proc"):
                if not d.isdigit() or int(d) == _my:
                    continue
                try:
                    cmd = Path(f"/proc/{d}/cmdline").read_bytes()
                    matched = False
                    if b"kirocrew_sandbox" in cmd:
                        _counts["sandbox"] += 1
                        matched = True
                    if b"kiro-cli" in cmd:
                        _counts["kiro_cli"] += 1
                        matched = True
                    if matched:
                        _seen.add(d)
                except OSError:
                    pass
        elif sys.platform == "win32":
            _win_sigs = {"kirocrew_sandbox": "sandbox", "kiro-cli": "kiro_cli"}
            rows = system_windows_probes.windows_process_command_lines(tuple(_win_sigs))
            for pid, cmd in rows or ():
                if pid == _my:
                    continue
                matched = False
                # The reader matches case-insensitively, so this check does too.
                folded = cmd.lower()
                for sig, key in _win_sigs.items():
                    if sig in folded:
                        _counts[key] += 1
                        matched = True
                if matched:
                    _seen.add(str(pid))
        else:
            _sigs = {
                "kirocrew_sandbox": "sandbox",
                "kiro-cli": "kiro_cli",
            }
            try:
                out = subprocess.check_output(
                    [_PS, "-eo", "pid,command"],
                    timeout=5,
                    text=True,
                    encoding="utf-8",
                )
                for line in out.splitlines():
                    parts = line.split(None, 1)
                    if len(parts) < 2:
                        continue
                    pid_s, cmd = parts
                    if pid_s.strip() == str(_my):
                        continue
                    matched = False
                    for sig, key in _sigs.items():
                        if sig in cmd:
                            _counts[key] += 1
                            matched = True
                    if matched:
                        _seen.add(pid_s.strip())
            except Exception:
                # A host where ``ps`` fails reports zero processes rather than an error.
                pass
        return {"mcp_processes": _counts, "mcp_total": len(_seen)}
    except Exception:
        return {"mcp_processes": {"sandbox": 0, "kiro_cli": 0}, "mcp_total": 0}


def _apply_mcp_process_counts(data: dict[str, object]) -> None:
    """Merge the (separately cached) process counts into a metrics payload.

    Cached rather than recomputed so the expensive scan runs on its own slow
    cadence while the live numbers around it stay at the graph's refresh rate.
    Called from the sampling thread, and the write is a single rebind of two
    module globals, so no lock is needed: a racing pair of samplers publishes
    one consistent snapshot or the other, never a mixture.
    """
    global _proc_scan_cache, _proc_scan_cache_ts
    now = time.monotonic()
    if not _proc_scan_cache or now - _proc_scan_cache_ts >= _PROC_SCAN_CACHE_TTL:
        _proc_scan_cache = _scan_mcp_processes()
        _proc_scan_cache_ts = now
    data.update(_proc_scan_cache)


def _local_ip() -> str:
    """The address the kernel would source an outbound packet from, best-effort.

    A UDP socket ``connect`` sends nothing (no handshake for a datagram socket),
    it only selects a route, so ``getsockname`` yields the interface address
    without a packet leaving the host; ``8.8.8.8`` is just a public address any
    default route covers. Falls back to loopback when there is no route or no
    network stack (an offline runner, a sandbox). The one place system-info
    rendering reaches for the network, kept as its own seam so a test can pin
    the answer instead of stubbing ``socket.socket`` -- replacing that CLASS
    breaks ``isinstance`` checks inside asyncio's proactor loop on Windows.
    """
    try:
        # Context manager guarantees the socket fd is closed on every path,
        # including when connect()/getsockname() raise (CWE-772 fd leak).
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return str(s.getsockname()[0])
    except Exception:
        return "127.0.0.1"


def _disk_roots() -> list[str]:
    """Paths whose filesystems the disk reading covers: ``/`` and the data home.

    The data home is read without creating it, then walked up to its nearest
    existing ancestor, the filesystem a later write there would land on. A host
    whose home sits on its own mount is then measured too, not only the root.
    """
    roots = ["/"]
    try:
        home = peek_data_home()
        while not home.exists() and home.parent != home:
            home = home.parent
        roots.append(str(home))
    except Exception:
        # An unresolvable data home leaves the root filesystem as the only reading.
        pass
    return roots


def _fullest_disk() -> tuple[int, int] | None:
    """``(total, free)`` bytes of the fullest filesystem among :func:`_disk_roots`.

    Each filesystem is read once, so two paths on one device count once. Free
    space keeps the macOS purgeable-space clamp. ``None`` when none is readable
    and sized.
    """
    fullest: tuple[int, int] | None = None
    seen: set[int] = set()
    for root in _disk_roots():
        try:
            dev = os.stat(root).st_dev
            if dev in seen:
                continue
            seen.add(dev)
            total, _used, free = shutil.disk_usage(root)
        except OSError:
            continue
        if total <= 0:
            continue  # a filesystem with no size has no fullness to compare
        free = min(total, max(free, platform_compat.macos_volume_available_bytes(root) or 0))
        # Fuller means a smaller free/total; compared cross-multiplied, without division.
        if fullest is None or free * fullest[0] < fullest[1] * total:
            fullest = (total, free)
    return fullest


def _collect_system_metrics() -> dict[str, object]:
    """Collect system metrics synchronously (runs in thread pool).

    All subprocess calls and blocking I/O are isolated here so the
    asyncio event loop stays responsive.
    """
    data: dict[str, object] = dict(_get_static_system_info())

    # Process memory. `proc_mem_mb` is the LIVE resident set (falls when memory
    # is released); `proc_mem_peak_mb` is the high-water mark since start, kept
    # as a separate reading so a transient spike stays diagnosable without the
    # live figure inheriting it.
    try:
        data["proc_mem_mb"] = round(platform_compat.proc_rss_bytes() / (1024 * 1024), 1)
    except Exception:
        data["proc_mem_mb"] = 0
    try:
        data["proc_mem_peak_mb"] = round(platform_compat.proc_peak_rss_bytes() / (1024 * 1024), 1)
    except Exception:
        data["proc_mem_peak_mb"] = 0

    # System-wide memory — cross-platform
    try:
        if sys.platform == "darwin":
            out = subprocess.check_output([_SYSCTL, "-n", "hw.memsize"], timeout=2).decode().strip()
            total_bytes = int(out)
            from kiro_crew import subagent

            available_gb = subagent._macos_available_memory_gb()
            # Published only once BOTH reads succeeded: a sysctl that answers
            # and an available probe that then fails must not leave a live
            # total beside a log line saying the live figures are unavailable.
            if available_gb > 0:
                mem_used, mem_free = _macos_memory_gb(total_bytes, available_gb)
                data["mem_total_gb"] = round(total_bytes / (1024**3), 1)
                data["mem_used_gb"] = mem_used
                data["mem_free_gb"] = mem_free
            else:
                _live_mem_probe_unavailable("the Mach available-memory probe returned nothing")
        elif sys.platform == "win32":
            mem = platform_compat.system_memory()
            if mem:
                total_bytes, avail_bytes = mem
                mem_total = round(total_bytes / (1024**3), 1)
                mem_free = round(avail_bytes / (1024**3), 1)
                data["mem_total_gb"] = mem_total
                data["mem_free_gb"] = mem_free
                data["mem_used_gb"] = round(mem_total - mem_free, 1)
            else:
                # system_memory() folds every failure into None, so there is
                # no exception to attach here.
                _live_mem_probe_unavailable("GlobalMemoryStatusEx returned nothing")
        else:
            with open("/proc/meminfo") as f:
                meminfo: dict[str, int] = {}
                for line in f:
                    parts = line.split()
                    meminfo[parts[0].rstrip(":")] = int(parts[1])
                # Prefer the kernel's own MemAvailable (Linux 3.14+): it already
                # accounts for reclaimable page cache AND reclaimable slab
                # (SReclaimable), so "used" matches `free`'s accounting. The old
                # MemFree+Buffers+Cached estimate omitted SReclaimable and could
                # over-report "used" by the whole slab cache (tens of GB on hosts
                # with large dentry/inode caches). Fall back to the estimate
                # (now including SReclaimable) on kernels without MemAvailable.
                if "MemAvailable" in meminfo:
                    free_kb = meminfo["MemAvailable"]
                else:
                    free_kb = (
                        meminfo.get("MemFree", 0)
                        + meminfo.get("Buffers", 0)
                        + meminfo.get("Cached", 0)
                        + meminfo.get("SReclaimable", 0)
                    )
                # A /proc/meminfo with no MemTotal line is a probe that read
                # nothing usable, not a 0 GB host, and a total defaulted to 0
                # makes mem_used_gb = 0 - MemAvailable, a negative figure.
                # Leave the three keys out instead (every reader already
                # tolerates the absent shape) and say so.
                total_kb = meminfo.get("MemTotal", 0)
                if total_kb > 0:
                    total_bytes, free_bytes = total_kb * 1024, free_kb * 1024
                    from kiro_crew.dashboard import session_transfer

                    limit, headroom = session_transfer._cgroup_memory_bounds(
                        measured_only=True, agents=True
                    )
                    if limit is not None:
                        total_bytes = min(total_bytes, limit)
                        if headroom is not None:
                            free_bytes = min(free_bytes, headroom)
                        free_bytes = min(free_bytes, total_bytes)
                    mem_total = round(total_bytes / (1024**3), 1)
                    mem_free = round(free_bytes / (1024**3), 1)
                    data["mem_total_gb"] = mem_total
                    data["mem_free_gb"] = mem_free
                    data["mem_used_gb"] = round(mem_total - mem_free, 1)
                else:
                    _live_mem_probe_unavailable("/proc/meminfo has no usable MemTotal line")
    except Exception:
        _live_mem_probe_unavailable("system-wide memory probe failed", exc_info=True)

    # CPU usage
    cores = os.cpu_count() or 1
    try:
        load1, load5, load15 = os.getloadavg()
        data["load_1m"] = round(load1, 2)
        data["load_5m"] = round(load5, 2)
        data["load_15m"] = round(load15, 2)
    except Exception:
        # No load average on this OS (Windows): the fields are left out.
        pass
    # Prefer the /proc/stat interval delta (no subprocess, counts iowait+steal);
    # fall back to the ps lifetime-average on non-Linux or the first sample.
    # Windows has no /proc or ps — use the GetSystemTimes delta via ctypes.
    if sys.platform == "win32":
        global _last_win_cpu_pct
        win_cpu = platform_compat.system_cpu_percent()
        if win_cpu is not None:
            _last_win_cpu_pct = win_cpu
        cpu_pct = _last_win_cpu_pct
    else:
        cpu_pct = _system_cpu_pct_from_proc_stat()
        if cpu_pct is None:
            try:
                ps_cpu = subprocess.check_output(
                    [_PS, "-A", "-o", "%cpu"], timeout=2, stderr=subprocess.DEVNULL
                ).decode()
                total_cpu = sum(float(x) for x in ps_cpu.strip().splitlines()[1:] if x.strip())
                cpu_pct = min(100.0, round(total_cpu / cores, 1))
            except Exception:
                cpu_pct = 0
    data["cpu_pct"] = cpu_pct

    data["ip"] = _local_ip()

    # Network bytes + speed — cross-platform
    try:
        rx_total = 0
        tx_total = 0
        if sys.platform == "darwin":
            out = subprocess.check_output([_NETSTAT, "-ib"], timeout=2).decode()
            for line in out.splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 10 and parts[2] != "<Link#0>":
                    try:
                        rx_total += int(parts[6])
                        tx_total += int(parts[9])
                    except (ValueError, IndexError):
                        pass
        elif sys.platform == "win32":
            octets = system_windows_probes.windows_network_octets()
            if octets is None:
                raise OSError("interface counters unavailable")
            rx_total, tx_total = octets
        else:
            with open("/proc/net/dev") as f:
                for line in f:
                    if ":" in line:
                        parts = line.split(":")[1].split()
                        rx_total += int(parts[0])
                        tx_total += int(parts[8])
        rx_mb = round(rx_total / (1024**2), 1)
        tx_mb = round(tx_total / (1024**2), 1)
        data["net_rx_mb"] = rx_mb
        data["net_tx_mb"] = tx_mb

        now = time.monotonic()
        if _prev_net["ts"] > 0:
            dt = now - _prev_net["ts"]
            if dt > 0.1:
                # Raw byte counts, not the rounded MB totals: a 0.1 MB step
                # would hide any rate below 0.1 MB per poll interval.
                _net_speed["rx_kbs"] = round((rx_total - _prev_net["rx"]) / 1024 / dt, 1)
                _net_speed["tx_kbs"] = round((tx_total - _prev_net["tx"]) / 1024 / dt, 1)
        _prev_net["rx"] = rx_total
        _prev_net["tx"] = tx_total
        _prev_net["ts"] = now
        data["net_rx_kbs"] = max(0, _net_speed["rx_kbs"])
        data["net_tx_kbs"] = max(0, _net_speed["tx_kbs"])
    except Exception:
        # No readable interface counters: the network fields are left out.
        pass

    # Disk — cross-platform (shutil.disk_usage works on all platforms). Reports the
    # fullest of "/" and the filesystem holding the data home.
    try:
        fullest = _fullest_disk()
        if fullest is not None:
            data["disk_total_gb"] = round(fullest[0] / (1024**3), 1)
            data["disk_free_gb"] = round(fullest[1] / (1024**3), 1)
    except Exception:
        # A failed disk read leaves its fields out; the other metrics still report.
        pass

    # Process monitoring
    try:
        data["thread_count"] = threading.active_count()
    except Exception:
        data["thread_count"] = 0
    try:
        cpu_total = platform_compat.proc_cpu_seconds()
        now_mono = time.monotonic()
        global _proc_cpu_pct
        if _prev_cpu["ts"] > 0:
            dt = now_mono - _prev_cpu["ts"]
            if dt > 0.1:
                cpu_delta = cpu_total - _prev_cpu["total"]
                _proc_cpu_pct = min(100.0, round(cpu_delta / dt * 100, 1))
        _prev_cpu["total"] = cpu_total
        _prev_cpu["ts"] = now_mono
        data["proc_cpu_pct"] = _proc_cpu_pct
    except Exception:
        data["proc_cpu_pct"] = 0
    try:
        my_pid = os.getpid()
        if sys.platform == "darwin":
            ps_out = (
                subprocess.check_output(
                    [_PGREP, "-P", str(my_pid)], timeout=2, stderr=subprocess.DEVNULL
                ).decode()
                if _PGREP
                else ""
            )
            child_pids = [p.strip() for p in ps_out.splitlines() if p.strip()]
        else:
            task_dir = Path(f"/proc/{my_pid}/task")
            child_pids = [d.name for d in task_dir.iterdir()] if task_dir.exists() else []
        data["child_processes"] = len(child_pids)
    except Exception:
        data["child_processes"] = 0

    _apply_mcp_process_counts(data)

    # Host battery: left out with no system battery or no readable power
    # source, so a desktop's or a server's frame gains nothing. Imported here:
    # test_perf_boot_path pins the battery reader off the gateway's boot.
    from kiro_crew.platform_compat_battery import battery_percent

    source = platform_compat.power_source()
    percent = battery_percent() if source != platform_compat.POWER_UNKNOWN else None
    if percent is not None:
        data["battery_pct"] = percent
        data["on_battery"] = source == platform_compat.POWER_BATTERY

    # In-process embedder monitoring — the model runs inside the gateway process
    # now (no external server), so report functional availability instead of a
    # separate PID. Field names ollama_running/ollama_remote are kept for
    # frontend compatibility. "Running" = embeddings are usable: the model file
    # is present (it lazy-loads into memory on first embed) or already loaded,
    # and the vendored llama.cpp import has not failed on a platform that ships
    # it. That failure is cached for the life of the process, so the model never
    # loads; the check is api_memory_embedding_status's, so both surfaces agree.
    try:
        embedder = get_shared_embedder()
        if ollama_backend_selected():
            # An Ollama server makes the vectors; the vendored runtime and the
            # GGUF file are not in use, so only the server probe counts.
            runtime_failed, usable = False, embedder.is_ready()
        else:
            runtime_failed = _load_llama_class() is None and _platform_libs_dirname() is not None
            usable = model_file_present() or embedder.is_ready()
        data["ollama_running"] = usable and not runtime_failed
        data["ollama_remote"] = False
        data["embedding_model_loaded"] = embedder.is_ready()
    except Exception:
        data["ollama_running"] = False

    # Resource posture — advisory probe from the same cgroup-aware memory reader
    # that drives the spawn memory floor and the injected [RESOURCES] line.
    # ``subagent_cap`` is the count ceiling in force (an explicit
    # ``max_subagents`` pin, or the ``subagent_auto_max`` auto ceiling); memory
    # bounds starts beneath it.
    try:
        from kiro_crew.resource_status import probe as _resource_probe
        from kiro_crew.resource_status_memory_pill import memory_pill
        from kiro_crew.subagent import resolve_max_subagents

        status = _resource_probe()
        data["resource_posture"] = status.posture
        data["resource_available_gb"] = round(status.available_gb, 2)
        data["resource_pressure_gb"] = status.pressure_gb
        data["resource_critical_gb"] = status.critical_gb
        data["memory_pill"] = memory_pill(status)
        try:
            cfg = KiroCrewConfig.load()
            data["subagent_cap"] = resolve_max_subagents(cfg)
        except Exception:
            data["subagent_cap"] = 3
    except Exception:
        data["resource_posture"] = "unknown"
        data["resource_available_gb"] = -1.0
        data["resource_pressure_gb"] = 4.0
        data["resource_critical_gb"] = 2.0
        data["memory_pill"] = None
        data["subagent_cap"] = 3

    return data


# Cached system metrics (avoid subprocess spawning on every poll)
_metrics_cache: dict[str, object] = {}
_metrics_cache_ts: float = 0.0
_METRICS_CACHE_TTL = 2.0  # seconds

#: Guards a single in-flight collection. The TTL alone does NOT bound the work:
#: it is only stamped AFTER a collection returns, so while one is still running
#: every further poll saw a stale cache and launched its own. On a host where a
#: collection is cheap (Linux: pure ``/proc`` reads) that never showed; on a host
#: where it spawns several subprocesses the duplicate collections stack up,
#: because the dashboard polls this endpoint at exactly the TTL. Coalescing makes
#: concurrent pollers await the SAME collection, so N tabs and a slow host cost
#: one collection, not N.
_metrics_lock = LoopBoundLock()


async def api_system(request: web.Request) -> web.Response:
    """System information endpoint with live CPU, memory, network metrics.

    Caches results briefly and coalesces concurrent collections, so several
    dashboard tabs polling at once cost one collection rather than one each.
    """
    global _metrics_cache, _metrics_cache_ts
    now = time.monotonic()
    if now - _metrics_cache_ts < _METRICS_CACHE_TTL and _metrics_cache:
        return web.json_response(_metrics_cache)
    async with _metrics_lock:
        # Re-check under the lock: whoever held it may have just refreshed, and
        # this waiter wants that result rather than a second collection of its own.
        now = time.monotonic()
        if now - _metrics_cache_ts < _METRICS_CACHE_TTL and _metrics_cache:
            return web.json_response(_metrics_cache)
        loop = asyncio.get_running_loop()
        data = await loop.run_in_executor(system_metrics_executor(), _collect_system_metrics)
        _metrics_cache = data
        _metrics_cache_ts = time.monotonic()
    return web.json_response(data)


def _reconciler(request: web.Request) -> Any:
    sessions = getattr(request.app["state"], "sessions", None)
    return sessions.runtime_reconciler() if sessions is not None else None


def _leaked_runtime_running(pid: int) -> bool:
    """Whether *pid* still runs, by a read-only probe that sends no signal.

    An exited pid and a zombie (exited, not yet reaped) read False; an unknown
    answer reads True, so a runtime is left out only once it is known gone.
    shortcut: a pid reused since the reading reads as running until the next tick's
    reading; compare the start identity once the reading records one.
    """
    if platform_compat.pid_liveness(pid) == platform_compat.PID_DEAD:
        return False
    return platform_compat.pid_is_zombie(pid) is not True


def _running_leaked(leaked: tuple[tuple[int, int], ...]) -> list[tuple[int, int]]:
    return [(pid, rss) for pid, rss in leaked if _leaked_runtime_running(pid)]


async def api_leaked_runtimes(request: web.Request) -> web.Response:
    """Leaked agent runtimes from the reconciler's last reading: count and total RSS.

    The reading is the cleanup tick's, minutes apart, so the route leaves out each
    runtime that has stopped: one a Reclaim ended is gone from every client's
    next read, not listed until the next tick.
    """
    reconciler = _reconciler(request)
    reading = reconciler.last_reading if reconciler is not None else None
    from kiro_crew.runtime_reconcile import RECLAIM_PLATFORM

    # Off Linux the report cannot look at all, which must not read as "none leaked".
    if reading is None or not reading.supported or not RECLAIM_PLATFORM:
        return web.json_response({"supported": False, "count": 0, "rss_bytes": 0, "runtimes": []})
    running = await asyncio.to_thread(_running_leaked, reading.leaked)
    return web.json_response(
        {
            "supported": True,
            "count": len(running),
            "rss_bytes": sum(rss for _pid, rss in running),
            "runtimes": [{"pid": pid, "rss_bytes": rss} for pid, rss in running],
        }
    )


async def api_leaked_runtimes_reclaim(request: web.Request) -> web.Response:
    """Owner-only, confirm-required: end the leaked runtimes once through the gated kill path."""
    # Imported late: ``handlers`` imports this module.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "leaked_runtimes.reclaim")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict) or body.get("confirm") is not True:
        return web.json_response(
            {"error": "confirm required", "code": "confirm_required"}, status=400
        )
    reconciler = _reconciler(request)
    if reconciler is None:
        return web.json_response(
            {"error": "no reconcile pass has run yet", "code": "not_ready"}, status=409
        )
    result = await asyncio.to_thread(reconciler.reclaim_untracked)
    if not result.supported:
        return web.json_response({"error": result.reason, "code": "unsupported"}, status=409)
    return web.json_response(
        {
            "killed": list(result.killed),
            "refused": [{"pid": pid, "reason": why} for pid, why in result.refused],
        }
    )


async def api_sso_ttl(request: web.Request) -> web.Response:
    """SSO credential TTL — SSH cert primary, cookie fallback."""
    # Identity status via the active PlatformContext.  The Default adapter
    # delegates to ``sso_status.sso_status()`` — the real SSO SSH-cert probe,
    # which spawns up to 4 subprocesses (5s timeout each) — while the Amazon
    # companion returns the real SSO TTL.  ``IdentityProvider.status()`` is
    # SYNCHRONOUS and BLOCKING in both editions, so it must be offloaded to a
    # thread-pool executor to avoid stalling the aiohttp event loop (matches the
    # legacy ``sso_status_async()`` which wrapped sso_status() this way).
    loop = asyncio.get_running_loop()
    data = await loop.run_in_executor(None, current_context().identity.status)
    return web.json_response(data)


async def api_compliance_yolo_status(request: web.Request) -> web.Response:
    """GET /api/admin/compliance/yolo-status — safety override governance status."""
    status = safety_override().status()
    return web.json_response(asdict(status))


def _channel_members() -> tuple[str, ...]:
    """Canonical ``channel_type`` ids for the messaging channels, derived from
    the builtin channel registry — the single source of truth — so this list
    can never drift from the channels themselves. Imported here (off the event
    loop, inside the executor worker) so the channel modules' own imports don't
    run on the aiohttp loop; the roster is cached after the first call.
    """
    from kiro_crew.channels import builtin_channel_descriptors
    from kiro_crew.messaging.registry import governed_members

    return governed_members(builtin_channel_descriptors())


def _collect_channel_governance() -> dict[str, object]:
    """Resolve the effective ``channels`` policy decision for every transport.

    Returns ``{channel_type: true|false|null}`` — ``true`` permitted, ``false``
    denied by policy, ``null`` when governance evaluation transiently FAILED (the
    UI renders ``null`` as "policy status unavailable", never "Off by admin").

    Runs in a thread-pool executor (``governance_permits`` may read profile
    files from disk via the ProfileStore). ``session_key=HOST_SESSION_KEY``
    binds the host surface, matching the messaging chokepoint
    (``mcp_core._vet_channel_governance``) and the app-activation gate.

    Byte-identical default: with NO policy governing ``channels`` (the standard
    OSS build), ``governance_permits`` returns ``permitted=True`` for every
    member, so this returns all-true and the Settings UI is unchanged.
    """
    from kiro_crew.platform.governance_profiles import (
        GOVERNANCE_ERROR_REASON,
        HOST_SESSION_KEY,
        governance_permits_each,
    )

    # One call for every channel: the profiles folder is read once per page read.
    decisions = governance_permits_each(
        "channels", _channel_members(), session_key=HOST_SESSION_KEY, fail_closed=True
    )
    result: dict[str, object] = {}
    for member, decision in decisions.items():
        # fail_closed=True so a genuine governance-evaluation ERROR denies (agrees
        # with the connect-time startup gate). But for the read-only DISPLAY we
        # must distinguish a real POLICY deny (``false`` → "Off by admin") from a
        # transient EVALUATION error (which fail-closed also renders as a denying
        # Decision): mislabeling a transient failure as an explicit admin denial is
        # misleading. ``governance_permits`` marks an eval-error degrade with
        # ``rule == "default"`` AND a ``GOVERNANCE_ERROR_REASON`` reason (a real deny
        # carries a governing rule/layer), so we surface those as ``null`` → the UI
        # shows "policy status unavailable", not "Off by admin". Matching the shared
        # constant (not a hand-copied string) keeps this in lockstep with the reason
        # the evaluator emits. Byte-identical on the no-policy default build: every
        # member is a permitting Decision → ``true``.
        permitted = bool(getattr(decision, "permitted", False))
        reason = str(getattr(decision, "reason", "") or "")
        if not permitted and GOVERNANCE_ERROR_REASON in reason:
            result[member] = None  # transient eval failure → "unavailable", not a deny
        else:
            result[member] = permitted
    return result


async def api_governance_channels(request: web.Request) -> web.Response:
    """GET /api/governance/channels — effective per-channel policy decision.

    Returns a ``{channel_type: true|false|null}`` map (``true`` permitted,
    ``false`` denied by the ``channels`` governance policy, ``null`` governance
    evaluation transiently failed → "unavailable"). The Settings UI greys out and
    disables a policy-denied channel tab ("Off by admin") rather than hiding it.
    Read-only; behind the same dashboard token auth as the sibling GETs.

    Offloaded to the dedicated ``governance_executor`` (``mc-gov``), NOT the shared
    default executor: this walks the ProfileStore (filesystem) and is browser-
    triggerable, so several concurrent requests on a slow profile FS would
    otherwise pin the default-pool workers the event loop shares for DNS.
    """
    from kiro_crew.executors import governance_executor

    loop = asyncio.get_running_loop()
    data = await loop.run_in_executor(governance_executor(), _collect_channel_governance)
    return web.json_response(data)

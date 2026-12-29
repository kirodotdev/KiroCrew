"""KiroCrew — open-source personal AI agent."""

from __future__ import annotations

import os

# A relayed MCP server that re-ran itself to wait light for its first request waits
# here, before this package imports anything (kiro_crew.mcp_light_wait). One lookup
# for every other process.
if os.environ.get("KIROCREW_MCP_LIGHT_WAIT"):
    from kiro_crew.mcp_light_wait import run_from_package as _wait_light

    _wait_light()

# The Windows desktop build keeps most of this package in an archive beside this file
# (kiro_crew.packed_modules). Its .pth file has told the interpreter so already; one that
# only has this folder on its path hears it here, before the next import. The wait above
# needs one module, which stays a file.
if os.path.isfile(os.path.join(os.path.dirname(__file__ or ""), "_packed_modules.idx")):
    import sys as _sys

    # One module under both names: what the .pth file installed is what this package asks.
    if "_kirocrew_packed" in _sys.modules:
        _sys.modules["kiro_crew.packed_modules"] = _sys.modules["_kirocrew_packed"]
    from kiro_crew import packed_modules as _packed_modules

    _packed_modules.install(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# A stdio MCP server its gateway lists for answers its first two requests here on
# Linux, before the platform facade loads (kiro_crew.mcp_relay_first). Only
# a process whose environment carries a session token looks further.
if os.environ.get("KIROCREW_STUB_SESSION_TOKEN"):
    from kiro_crew.mcp_relay_first import run as _relay_first

    _relay_first()

# A stdio MCP server that never speaks TLS starts without OpenSSL, before anything
# imports ssl (kiro_crew.mcp_no_openssl). Every other process imports nothing here.
import sys as _sys  # noqa: E402

_argv: list[str] = getattr(_sys, "argv", [])
if len(_argv) == 2 and _argv[1].startswith("mcp-"):
    from kiro_crew.mcp_no_openssl import keep_openssl_out as _keep_openssl_out

    _keep_openssl_out()
    # No code here uses libyaml (no C loader or dumper), but PyYAML's package
    # import loads it when present; a helper server then maps it for nothing
    # (about 0.2 MB each). Absent, PyYAML keeps its pure-Python classes.
    _sys.modules.setdefault("yaml._yaml", None)  # type: ignore[arg-type]
elif (
    _sys.platform == "win32"
    and _argv[1:2] == ["gateway"]
    and "--multiprocessing-fork" not in _sys.orig_argv
):
    # A gateway start waits for some 200 files one after another, the first one below. A
    # few threads read them from here on (kiro_crew.boot_prefetch). A child process that
    # ``multiprocessing`` starts for the gateway is given the gateway's own arguments.
    from kiro_crew.boot_prefetch import start as _start_prefetch

    _start_prefetch()
del _argv

# asyncio is not imported here, nor logging: a gateway start opens its boot image after
# this package and before either, so it reads both from there (kiro_crew.boot_image).
import re  # noqa: E402

TYPE_CHECKING = False  # ``typing`` is one of the files a start would wait for
if TYPE_CHECKING:
    import asyncio

__version__ = "0.18.0-rc.2"

# A distribution that repackages one core release as several builds of its own
# (an enterprise bundle vending ``0.6.0.10``, ``0.6.0.11``, ... of the same
# ``0.6.0``) names the build it shipped in a ``BUILD_VERSION`` file placed
# BESIDE this module at packaging time. The value replaces ``__version__`` for
# every reader -- the About page's version chip, ``/api/status``,
# ``/api/health``, ``kirocrew --version``, the diagnostics report, the
# governance minimum-version floor -- because all of them import this
# attribute, several as an import-time copy that nothing later can reach.
# Resolved at import for exactly that reason: it is the only point that
# precedes every copy. (The anonymous usage beacon is NOT a reader in this
# sense: ``beacon.release`` deliberately clamps to major.minor.patch, so a
# stamped build sends the same value as its base. The About page's changelog
# folds the stamp back onto its release -- ``changelog.running_release``.)
#
# A FILE IN THE PACKAGE, not an environment variable, on purpose. The version
# feeds the governance minimum-version floor (``update_required``), which is an
# enterprise ceiling the local operator must not be able to weaken; an env var
# is theirs to set, so ``KIROCREW_BUILD_VERSION=0.6.0.999`` would have waved a
# forbidden build past the floor. The file sits in the same site-packages tree
# as this code and carries exactly its trust: whoever can write it can write
# ``__init__.py`` too, so it adds no bypass the bytes did not already have. It
# is also the same model the release lanes use when they rewrite the literal
# above for a nightly or insider build -- the stamp lives in the bytes and is
# what a shadow-venv probe or a fresh interpreter naturally reports.
#
# Fail-closed on shape: only the core base itself, or the base followed by ONE
# dotted numeric segment, is honoured, and only over a bare numeric base.
# Anything else (a different base, a prerelease stamp, a non-numeric or second
# segment, a suffix over an ``rc`` base) is a build this core is not, and
# stamping it would make the process CLAIM bytes it does not run; it is ignored
# with one warning and the core base stays. The accepted shape parses as a PEP
# 440 release everywhere the version is compared (the update check's
# ``_is_newer``, ``base_version``, ``release_channel.channel``), so a stamped
# build orders and classifies exactly as its base would.
_BUILD_VERSION_FILENAME = "BUILD_VERSION"
_BUILD_VERSION_MAX_CHARS = 64  # a real stamp is ~10 chars; anything larger is not one
_BARE_RELEASE = re.compile(r"[0-9]+(?:\.[0-9]+)*")
_BUILD_VERSION_SUFFIX = re.compile(r"\.[0-9]+")


def _build_version_override(base: str, candidate: "str | None") -> "str | None":
    """Return *candidate* when it names a build OF *base*, else ``None``.

    Pure so it can be tested without a file. Accepts ``base`` itself and
    ``base`` + exactly one ``.N`` ASCII-numeric segment, over a bare numeric
    ``base`` only (a prerelease or nightly base takes no suffix: the composed
    string would not parse as a release); surrounding whitespace is stripped.
    Everything else is refused. Private: the contract is the FILE (its name
    and this shape), not a Python API -- a distribution writes the file at
    packaging time and imports nothing.
    """
    if not candidate or not base:
        return None
    value = candidate.strip()
    if value == base:
        return value
    if not _BARE_RELEASE.fullmatch(base) or not value.startswith(base):
        return None
    return value if _BUILD_VERSION_SUFFIX.fullmatch(value[len(base) :]) else None


def _apply_build_version_file(base: str, package_dir: "str | None") -> str:
    if not package_dir:
        return base
    path = os.path.join(package_dir, _BUILD_VERSION_FILENAME)
    try:
        with open(path, encoding="utf-8") as handle:
            # One byte past the cap, so an oversized file is detected rather
            # than silently truncated into a value that happens to parse.
            raw = handle.read(_BUILD_VERSION_MAX_CHARS + 1)
    except (OSError, ValueError):
        # Absent is the normal case: the file exists only in a distribution
        # that stamps one. Unreadable or undecodable is treated the same --
        # the base is the honest answer when the stamp cannot be read.
        return base
    if not raw.strip():
        return base
    override = _build_version_override(base, raw) if len(raw) <= _BUILD_VERSION_MAX_CHARS else None
    if override is None:
        import logging

        logging.getLogger(__name__).warning(
            "%s %r does not name a build of kiro_crew %s "
            "(expected the base or base.N); ignoring it",
            _BUILD_VERSION_FILENAME,
            raw.strip()[:_BUILD_VERSION_MAX_CHARS],
            base,
        )
        return base
    return override


__version__ = _apply_build_version_file(__version__, os.path.dirname(__file__ or ""))

# Keep every Kiro Crew process on Windows away from WMI. CPython 3.11+
# asks WMI (``platform._wmi_query``) for machine(), uname().processor and the
# OS version. The query runs on a helper thread with a short timeout; when WMI
# is slow -- a dozen MCP servers asking at once on gateway start -- the stdlib
# gives up and ABANDONS that thread, which then spins inside wbemprox.dll for
# the life of the process (python/cpython#125315). Every stdlib call site
# already catches OSError and falls back to a non-WMI source (the PROCESSOR_*
# env vars, sys.getwindowsversion), so raising it is the whole fix. Installed
# here, before any submodule can call platform.machine() at import time.
#
# One query is answered instead: the OS version ``platform.uname()`` asks for. Its
# fallback starts ``cmd /c ver``, a child process on the first ``platform.system()``. The
# values given are the ones that fallback ends with.
_WIN32_VER_QUERY = (
    "OS",
    "Version",
    "ProductType",
    "BuildType",
    "ServicePackMajorVersion",
    "ServicePackMinorVersion",
)


def _wmi_query_disabled(table: str, *keys: str) -> "list[str]":
    if (table, *keys) == _WIN32_VER_QUERY:
        return _os_version_row()
    raise OSError("WMI disabled by kiro_crew")


def _os_version_row() -> "list[str]":
    """The OS row ``platform._win32_ver`` reads, from ``sys.getwindowsversion()`` and the
    registry's ``CurrentType``, as its own fallback reads them.

    The build is the first three fields', which ``ver`` prints too. ``platform_version`` is
    ``kernel32.dll``'s own number, and an update by enablement package leaves that behind:
    Windows 10 22H2 is build 19045 with a 19041 ``kernel32.dll``."""
    import sys

    winver = sys.getwindowsversion()  # type: ignore[attr-defined]
    major, minor, build = winver[:3]
    ptype = ""
    try:
        import winreg

        key = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
        with winreg.OpenKeyEx(winreg.HKEY_LOCAL_MACHINE, key) as handle:  # type: ignore[attr-defined]
            ptype = winreg.QueryValueEx(handle, "CurrentType")[0]  # type: ignore[attr-defined]
    except (ImportError, OSError):
        pass
    return [
        f"{major}.{minor}.{build}",
        str(getattr(winver, "product_type", 1)),
        ptype,
        str(winver.service_pack_major),
        "0",
    ]


def _install_wmi_free_platform() -> bool:
    """Replace ``platform._wmi_query`` on Windows; return whether it did."""
    import sys

    if sys.platform != "win32":
        return False
    import platform

    if not hasattr(platform, "_wmi_query"):
        return False
    setattr(platform, "_wmi_query", _wmi_query_disabled)
    return True


_install_wmi_free_platform()

# What ``kirocrew --version`` appends when the code runs from a source checkout.
# There the literal above is whatever the tree says -- often the NEXT version,
# bumped ahead of its release -- and no ``BUILD_VERSION`` stamp or release lane
# has rewritten it, so the bare number names a build that may not exist. The
# bug-report form asks for this output verbatim, so the provenance has to travel
# with the number. ASCII only: ``_bootstrap`` prints it before the console is
# switched to UTF-8.
SOURCE_CHECKOUT_NOTE = "(source checkout, not a release build)"


def _runs_from_source_checkout(package_dir: str) -> bool:
    """Whether *package_dir* is ``<repo>/src/kiro_crew`` with no build stamp.

    Same layout test as ``_bootstrap._source_checkout_root``: an editable or
    ``PYTHONPATH=src`` run resolves the package inside the repository, which
    carries ``setup.cfg`` two levels up; a wheel, the desktop bundle and the
    Docker image resolve it inside ``site-packages``, which does not. A
    ``BUILD_VERSION`` file means a packager stamped the build, so the version is
    one it vouches for even when the tree happens to look like a checkout.
    """
    if not package_dir:
        return False
    if os.path.exists(os.path.join(package_dir, _BUILD_VERSION_FILENAME)):
        return False
    root = os.path.dirname(os.path.dirname(os.path.abspath(package_dir)))
    return os.path.isfile(os.path.join(root, "setup.cfg")) and os.path.isdir(
        os.path.join(root, "src", "kiro_crew")
    )


def version_line(package_dir: "str | None" = None) -> str:
    """The ``kirocrew --version`` output, shared by every entry that prints it."""
    if package_dir is None:
        package_dir = os.path.dirname(__file__ or "")
    if _runs_from_source_checkout(package_dir):
        return f"kirocrew {__version__} {SOURCE_CHECKOUT_NOTE}"
    return f"kirocrew {__version__}"


class _LazyShutdownEvent:
    """Proxy for ``asyncio.Event`` that defers construction until first use.

    On Python 3.9, ``asyncio.Event()`` captures the *current* event loop at
    construction time.  Creating it at module-import time binds it to
    whatever loop ``get_event_loop()`` implicitly returns (typically a
    throwaway loop created during import), which is NOT the loop that
    ``asyncio.run()`` later spins up for the gateway.  Awaiting such an
    Event from the gateway loop raises::

        RuntimeError: Task ... got Future ... attached to a different loop

    Python 3.10+ made ``asyncio.Event`` loop-less, but we still target 3.9.

    This proxy constructs the underlying Event lazily, **inside the running
    loop**, on first method access.  The real Event therefore binds to the
    correct loop.  The proxy also rebinds transparently if the running
    loop changes (tests, repeated ``asyncio.run()`` cycles).

    Why ``get_running_loop()`` and not ``get_event_loop()``:
        On Python 3.9 in the main thread, ``get_event_loop()`` never raises
        ``RuntimeError`` when no loop is running — it silently creates (or
        returns) a default loop.  Using it here would reintroduce the
        original cross-loop bug whenever the first access happens outside
        a running loop.  ``get_running_loop()`` raises cleanly when no
        loop is running, which is what we want so we can fall back to
        pending state without accidentally binding to a stray loop.

    A flag holds the state beside the Event. ``set`` and ``clear`` keep it, so a
    call made with no running loop is applied to the Event once one exists, and
    ``is_set`` answers from it alone: any thread, and any other loop, may ask.
    """

    __slots__ = ("_event", "_loop", "_pending_set")

    def __init__(self) -> None:
        self._event: "asyncio.Event | None" = None
        self._loop: "asyncio.AbstractEventLoop | None" = None
        # Whether the event is set, whichever loop (or none) the last ``set`` or
        # ``clear`` ran on.
        self._pending_set: bool = False

    def _get_or_none(self) -> "asyncio.Event | None":
        """Return the Event bound to the current running loop, or None.

        Creates / rebinds the Event if needed.  Returns ``None`` when
        there is no running loop (caller must handle the pending state).
        """
        import asyncio

        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            return None

        if self._event is None or self._loop is not current_loop:
            new_event = asyncio.Event()
            if self._pending_set:
                new_event.set()
            self._event = new_event
            self._loop = current_loop
        return self._event

    def _get(self) -> asyncio.Event:
        """Return the Event, requiring a running loop."""
        event = self._get_or_none()
        if event is None:
            raise RuntimeError(
                "shutdown_event accessed without a running event loop; "
                "call from within an async context."
            )
        return event

    # ── asyncio.Event API ────────────────────────────────────────────
    def is_set(self) -> bool:
        # The flag alone, which ``set`` and ``clear`` keep. A read must not bind the
        # Event: asked on a loop of another thread (a session a worker starts), it
        # would take the Event from the loop whose ``wait`` is parked on it, and no
        # later ``set`` would end that wait.
        return self._pending_set

    def set(self) -> None:
        self._pending_set = True
        event = self._get_or_none()
        if event is not None:
            event.set()

    def clear(self) -> None:
        self._pending_set = False
        event = self._get_or_none()
        if event is not None:
            event.clear()

    async def wait(self) -> bool:
        # Always runs from inside a coroutine, so a running loop exists.
        return await self._get().wait()

    def __repr__(self) -> str:
        state = self.is_set()
        return f"<_LazyShutdownEvent set={state}>"


# Process-wide shutdown signal.  Any background loop should use
# ``await shutdown_event.wait()`` (with a timeout) instead of plain
# ``asyncio.sleep()`` so it wakes instantly on Ctrl-C.
# ``importlib.reload(kiro_crew)`` (the auto-update) re-runs this body in the same
# namespace; keep the bound event so every holder shares one signal.
if "shutdown_event" not in globals():
    shutdown_event: _LazyShutdownEvent = _LazyShutdownEvent()

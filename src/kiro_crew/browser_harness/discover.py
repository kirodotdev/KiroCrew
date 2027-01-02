"""Which browser the agent drives on this host.

The order is fixed and the reasons are the person's: their own Chrome carries their
logins and is the one they can watch and take over; Edge is the same browser under
another name on a Windows machine without a usable Chrome, unless Edge's own
``RemoteDebuggingAllowed`` policy is off (a hand pick of ``edge`` pins it on any
desktop); Kiro's own Chromium, headless, is for a host
with no display, a gateway reached from another machine, or a Chrome whose
``RemoteDebuggingAllowed`` policy is off. A snap-packaged Chromium is skipped because
snap confinement breaks the debugging port. A gateway inside WSL is a Linux host: it
looks for a Linux Chrome only and never drives the Windows Chrome or Edge, so when it
falls back to Kiro's Chromium the choice carries a reason that says so.

Every probe is a ``stat``, a directory listing or a policy-file read, never a launch of
a browser. On Linux, a gateway whose environment names no display also asks the user's
systemd manager for the desktop session (:mod:`.desktop_session`).
A probe that cannot run answers "not found" rather than raising: the caller is a
status line, and a wrong guess there costs one Settings click while an exception
costs the page.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import sys
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from kiro_crew.browser_harness import desktop_session

BrowserKind = Literal["user_chrome", "edge", "kiro_chromium"]

#: ``browser.choice`` values (the Settings contract). ``auto`` is the order above.
CHOICE_AUTO = "auto"
CHOICE_USER_CHROME = "user_chrome"
CHOICE_EDGE = "edge"
CHOICE_KIRO_CHROMIUM = "kiro_chromium"
CHOICE_HEADLESS = "headless"
CHOICES: tuple[str, ...] = (
    CHOICE_AUTO,
    CHOICE_USER_CHROME,
    CHOICE_EDGE,
    CHOICE_KIRO_CHROMIUM,
    CHOICE_HEADLESS,
)

#: Each of the person's browsers the supervisor attaches to, by the choice's ``kind``:
#: its name, and its page with the debugging switch.
USER_BROWSER_PAGES: dict[str, tuple[str, str]] = {
    "user_chrome": ("Chrome", "chrome://inspect/#remote-debugging"),
    "edge": ("Edge", "edge://inspect/#remote-debugging"),
}

#: Each browser's user-data directory per platform key, relative to the platform's
#: base directories (:func:`_profile_roots`). The debugging port file lives in one
#: that exists; the supervisor finds which by its live port.
_CHROME_PROFILES: Mapping[str, str] = {
    "darwin": "Library/Application Support/Google/Chrome",
    "linux": "google-chrome",
    "win32": "Google/Chrome/User Data",
}
_CHROMIUM_PROFILES: Mapping[str, str] = {"linux": "chromium"}
_EDGE_PROFILES: Mapping[str, str] = {
    "darwin": "Library/Application Support/Microsoft Edge",
    "linux": "microsoft-edge",
    "win32": "Microsoft/Edge/User Data",
}

#: The variables that move a Chromium browser's config directory on Linux, in the
#: order the browser reads them (Chromium's own "User Data Directory" doc).
_LINUX_CONFIG_ENVS: tuple[str, ...] = ("CHROME_CONFIG_HOME", "XDG_CONFIG_HOME")

#: Where a branded Chrome binary is looked for when ``PATH`` does not name one.
_CHROME_MAC_APP = "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
_EDGE_MAC_APP = "Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
_CHROME_LINUX_BINS: tuple[str, ...] = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
)
#: Under :data:`_SYSTEM_ROOT`, so a test can point the lookups at a fake root.
_CHROME_LINUX_PATHS: tuple[Path, ...] = (Path("opt", "google", "chrome", "chrome"),)
_EDGE_LINUX_BINS: tuple[str, ...] = ("microsoft-edge", "microsoft-edge-stable")
_CHROME_WIN_TAIL = Path("Google") / "Chrome" / "Application" / "chrome.exe"
_EDGE_WIN_TAIL = Path("Microsoft") / "Edge" / "Application" / "msedge.exe"
_WIN_INSTALL_ROOTS: tuple[str, ...] = ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")
#: Where an installer tells Windows the full path of its program, in any folder.
_WIN_APP_PATHS_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"

#: Where system-wide installs are looked for. A module seam so a test can point it at
#: a temporary tree instead of reading whatever the test host has installed.
_SYSTEM_ROOT = Path("/")

#: Snap's binary prefix: a Chromium resolved from here is skipped.
_SNAP_PREFIX = "/snap/"

#: Chrome's enterprise policy that turns the debugging port off.
_POLICY_KEY = "RemoteDebuggingAllowed"
_LINUX_POLICY_DIRS: tuple[Path, ...] = (
    Path("etc", "opt", "chrome", "policies", "managed"),
    Path("etc", "chromium", "policies", "managed"),
)
_MAC_MANAGED_PLIST = "/Library/Managed Preferences/com.google.Chrome.plist"
_WIN_POLICY_KEY = r"SOFTWARE\Policies\Google\Chrome"
#: Edge reads the same policy under its own key; it rules out Edge, never Chrome.
_WIN_EDGE_POLICY_KEY = r"SOFTWARE\Policies\Microsoft\Edge"

#: The reason a WSL gateway gives when it falls back to Kiro's Chromium: the Windows
#: browsers under ``/mnt/c`` are another host's programs and are never driven from here.
WSL_REASON = (
    "This gateway runs inside WSL, which uses a Linux Chrome only: "
    "the Windows Chrome and Edge are not used."
)
#: What a hand-picked Edge that is not installed adds inside WSL: the pick attaches to
#: a Linux Edge, and the Windows Edge under ``/mnt/c`` is another host's program.
WSL_EDGE_REASON = (
    "This gateway runs inside WSL, which uses a Linux Edge only: the Windows Edge is not used."
)


@dataclass(frozen=True)
class BrowserChoice:
    """The browser the supervisor will connect to or launch."""

    kind: BrowserKind
    executable: Path | None
    headless: bool
    user_data_dir: Path | None
    #: Other existing directories it may use instead, checked after ``user_data_dir``.
    more_data_dirs: tuple[Path, ...] = ()
    #: Why the order fell back to Kiro's Chromium when that is not obvious from the
    #: host, or why a pinned browser cannot start, in words the status shows as is;
    #: ``None`` when there is nothing to say.
    reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind, "headless": self.headless}
        if self.reason:
            out["reason"] = self.reason
        return out


@dataclass(frozen=True)
class HostFacts:
    """What the order needs to know about this host; probed once, injectable in tests."""

    chrome: Path | None = None
    chrome_profile: Path | None = None
    chrome_more_profiles: tuple[Path, ...] = ()
    edge: Path | None = None
    edge_profile: Path | None = None
    has_display: bool = True
    policy_off: bool = False
    edge_policy_off: bool = False
    chrome_is_snap: bool = False
    wsl: bool = False
    #: Other existing Edge directories, checked after ``edge_profile`` by a hand pick.
    edge_more_profiles: tuple[Path, ...] = ()


def platform_key(system: str | None = None) -> str:
    """``darwin`` / ``linux`` / ``win32`` for *system* (``sys.platform`` by default)."""
    system = system or sys.platform
    if system.startswith("linux"):
        return "linux"
    return system


def probe_host(
    platform: str | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> HostFacts:
    """Read the host facts the order needs. Never raises."""
    key = platform_key(platform)
    home = home if home is not None else Path.home()
    env = env if env is not None else os.environ
    chrome = _find_chrome(key, home, env)
    # The other product's directory is never read: its running browser is not this one.
    is_chromium = key == "linux" and chrome is not None and _is_chromium(chrome)
    table = _CHROMIUM_PROFILES if is_chromium else _CHROME_PROFILES
    chrome_dirs = _existing(_profile_roots(table, key, home, env))
    edge_dirs = _existing(_profile_roots(_EDGE_PROFILES, key, home, env))
    return HostFacts(
        chrome=chrome,
        chrome_profile=next(iter(chrome_dirs), None),
        chrome_more_profiles=tuple(chrome_dirs[1:]),
        edge=_find_edge(key, home, env),
        edge_profile=next(iter(edge_dirs), None),
        edge_more_profiles=tuple(edge_dirs[1:]),
        has_display=_has_display(key, env),
        policy_off=_policy_off(key),
        edge_policy_off=_edge_policy_off(key),
        chrome_is_snap=chrome is not None and str(chrome).startswith(_SNAP_PREFIX),
        wsl=key == "linux" and _is_wsl(),
    )


def configured_choice(cfg: Mapping[str, Any] | None) -> str:
    """``browser.choice`` from the ``browser`` section; absent or unknown is ``auto``."""
    choice = str((cfg or {}).get("choice") or CHOICE_AUTO)
    return choice if choice in CHOICES else CHOICE_AUTO


def choose_browser(
    cfg: Mapping[str, Any] | None,
    platform: str | None = None,
    *,
    facts: HostFacts | None = None,
    kiro_chromium: Path | None = None,
    kiro_profile: Path | None = None,
    refused: Collection[BrowserKind] = frozenset(),
) -> BrowserChoice:
    """Pick the browser for this host.

    *cfg* is the ``browser`` config section (only ``choice`` is read; absent means
    ``auto``). *kiro_chromium* and *kiro_profile* are the fallback's executable and
    user-data directory, passed in so this module never knows the data home.
    *refused* names the person's browsers a start found not accepting debugging
    connections; under ``auto`` the order skips them, and skips an Edge whose own policy
    is off the same way; a hand pick ignores *refused*. On a display host whose Chrome
    policy allows debugging, when a refused browser is still here and nothing is left,
    Kiro's Chromium gets a window. A hand pick of ``edge`` is always Edge; one that
    cannot attach carries the ``reason``.
    """
    key = platform_key(platform)
    facts = facts if facts is not None else probe_host(platform)
    choice = configured_choice(cfg)
    kiro_headless = BrowserChoice("kiro_chromium", kiro_chromium, True, kiro_profile)
    if choice == CHOICE_HEADLESS:
        return kiro_headless
    if choice == CHOICE_KIRO_CHROMIUM:
        return BrowserChoice("kiro_chromium", kiro_chromium, not facts.has_display, kiro_profile)
    if choice == CHOICE_EDGE:
        # A pinned Edge never falls back: the start says why it cannot attach.
        return BrowserChoice(
            "edge",
            facts.edge,
            False,
            facts.edge_profile,
            facts.edge_more_profiles,
            reason=_edge_pin_refusal(facts),
        )
    has_chrome = facts.chrome is not None and not facts.chrome_is_snap
    # A WSL gateway that found no Linux browser says so, with or without a display and
    # under a Linux Chrome policy: a Windows Chrome or Edge may be installed, and the
    # person would otherwise expect it.
    wsl_fallback = (
        dataclasses.replace(kiro_headless, reason=WSL_REASON)
        if facts.wsl and not has_chrome
        else kiro_headless
    )
    if not facts.has_display or facts.policy_off:
        return wsl_fallback
    if choice != CHOICE_AUTO:
        refused = frozenset()
    if has_chrome and "user_chrome" not in refused:
        return BrowserChoice(
            "user_chrome", facts.chrome, False, facts.chrome_profile, facts.chrome_more_profiles
        )
    if choice == CHOICE_USER_CHROME:
        # Asked for Chrome, none found: the fallback is the only thing that works.
        return wsl_fallback
    has_edge = key == "win32" and facts.edge is not None
    if has_edge and "edge" not in refused and not facts.edge_policy_off:
        return BrowserChoice("edge", facts.edge, False, facts.edge_profile)
    if has_chrome or has_edge:
        # The person's browser is here but refused: they are at a display, so a window.
        return BrowserChoice("kiro_chromium", kiro_chromium, False, kiro_profile)
    return wsl_fallback


def pre_attach_refusal(choice: BrowserChoice) -> str | None:
    """Why the person's browser cannot be attached, known before its port is read.

    The choice's own ``reason`` (an Edge that is missing, or whose policy is off)
    comes first; then a browser found without a profile directory, which has no
    port file to read.
    """
    if choice.reason:
        return choice.reason
    if choice.user_data_dir is None:
        name = USER_BROWSER_PAGES[choice.kind][0]
        return f"{name} has no profile directory on this machine"
    return None


def _edge_pin_refusal(facts: HostFacts) -> str | None:
    """Why a hand-picked Edge cannot attach on this host, or ``None``."""
    if facts.edge is None:
        missing = "Edge is not installed on this machine"
        return f"{missing}. {WSL_EDGE_REASON}" if facts.wsl else missing
    if facts.edge_policy_off:
        return f"Edge's {_POLICY_KEY} policy is off on this machine. Choose another browser."
    return None


# ── probes ──


def _profile_roots(
    table: Mapping[str, str], key: str, home: Path, env: Mapping[str, str]
) -> list[Path]:
    """Where the browser of *table* may keep its user-data directory, likeliest first.

    On Linux ``~/.config`` stays last even when a variable is set: a browser started
    from the desktop does not see what only the gateway's shell exported.
    """
    rel = table.get(key)
    if rel is None:
        return []
    if key == "win32":
        local = env.get("LOCALAPPDATA", "").strip()
        bases = [Path(local) if local else home / "AppData" / "Local"]
    elif key == "linux":
        moved = [env.get(name, "") for name in _LINUX_CONFIG_ENVS]
        bases = [*(Path(value) for value in moved if os.path.isabs(value)), home / ".config"]
    else:
        bases = [home]
    return [base / rel for base in bases]


def _existing(paths: list[Path]) -> list[Path]:
    """The directories among *paths*, in order, each once."""
    found: list[Path] = []
    for path in dict.fromkeys(paths):
        try:
            if path.is_dir():
                found.append(path)
        except OSError:
            continue
    return found


def _find_chrome(key: str, home: Path, env: Mapping[str, str]) -> Path | None:
    if key == "darwin":
        return _first_file([_SYSTEM_ROOT / _CHROME_MAC_APP, home / _CHROME_MAC_APP])
    if key == "win32":
        return _find_on_windows(_CHROME_WIN_TAIL, env)
    if key == "linux":
        for name in _CHROME_LINUX_BINS:
            found = shutil.which(name)
            if found:
                return Path(found)
        return _first_file([_SYSTEM_ROOT / p for p in _CHROME_LINUX_PATHS])
    return None


def _is_chromium(chrome: Path) -> bool:
    """Whether the Linux binary *chrome* is Chromium rather than Google Chrome.

    ``google-chrome`` may be a link to Chromium, and both products' programs may be called
    plain ``chrome``. So the name nearest the program that tells the product decides: the
    program's own, its folder's, then each link's on the way back to *chrome*.
    """
    links = [str(chrome)]
    for _ in range(40):  # the kernel's own limit on a chain of links
        try:
            links.append(os.path.join(os.path.dirname(links[-1]), os.readlink(links[-1])))
        except OSError:
            break
    real = Path(os.path.realpath(chrome))
    in_google = real.parts[-3:-1] == ("google", "chrome")
    folder = "google-chrome" if in_google else real.parent.name
    for name in (real.name, folder, *(os.path.basename(link) for link in reversed(links))):
        if "chromium" in name:
            return True
        if name.startswith("google-chrome"):
            return False
    return False


def _find_edge(key: str, home: Path, env: Mapping[str, str]) -> Path | None:
    if key == "darwin":
        return _first_file([_SYSTEM_ROOT / _EDGE_MAC_APP, home / _EDGE_MAC_APP])
    if key == "win32":
        return _find_on_windows(_EDGE_WIN_TAIL, env)
    if key == "linux":
        for name in _EDGE_LINUX_BINS:
            found = shutil.which(name)
            if found:
                return Path(found)
    return None


def windows_programs(kind: BrowserKind) -> Iterator[Path]:
    """Every file on this Windows host that discovery takes for the person's browser *kind*: it
    uses the first, and a copy in another place of an install uses the same profile.
    A folder of ``PATH`` counts only where discovery itself finds the browser there, since a
    program of that name in a later folder need not be the browser; and it is not looked at
    before, since it can be on a server that takes long to answer."""
    tail = _CHROME_WIN_TAIL if kind == "user_chrome" else _EDGE_WIN_TAIL
    installed = False
    for path in _windows_places(tail, {**os.environ, "PATH": ""}):
        if _first_file([path]):
            installed = True
            yield path
    first = None if installed else _find_on_windows(tail, os.environ)
    if first:
        yield first


def _find_on_windows(tail: Path, env: Mapping[str, str]) -> Path | None:
    return _first_file(_windows_places(tail, env))


def _windows_places(tail: Path, env: Mapping[str, str]) -> list[Path]:
    """The browser whose usual place is *tail*: there, where Windows has its program
    registered, or on ``PATH``.

    Not ``shutil.which``: on Windows it looks in the working directory first. A path that
    names no drive depends on that directory too, so only a full one counts.
    """
    # A folder in quotes may hold the separator.
    folders = re.findall(rf'(?:"[^"]*"|[^"{os.pathsep}])+', env.get("PATH", ""))
    found = [
        *_windows_candidates(tail, env),
        *map(Path, _app_paths(tail.name)),
        *(Path(folder.replace('"', "").strip()) / tail.name for folder in folders),
    ]
    return [path for path in found if path.is_absolute()]


def _app_paths(program: str) -> list[str]:
    """What the ``App Paths`` registry key names for *program*, the machine's entry first."""
    try:
        import winreg
    except ImportError:
        return []
    reg: Any = winreg  # as in ``_windows_policy_off``
    out: list[str] = []
    for hive in (reg.HKEY_LOCAL_MACHINE, reg.HKEY_CURRENT_USER):
        try:
            with reg.OpenKey(hive, rf"{_WIN_APP_PATHS_KEY}\{program}") as handle:
                value, kind = reg.QueryValueEx(handle, "")
                if kind == reg.REG_EXPAND_SZ:
                    value = reg.ExpandEnvironmentStrings(value)
        except OSError:
            continue
        if isinstance(value, str):
            out.append(value.strip().strip('"'))
    return out


def _windows_candidates(tail: Path, env: Mapping[str, str]) -> list[Path]:
    out: list[Path] = []
    for root_var in _WIN_INSTALL_ROOTS:
        root = env.get(root_var, "").strip()
        if root:
            out.append(Path(root) / tail)
    return out


def _first_file(paths: list[Path]) -> Path | None:
    for path in paths:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def _has_display(key: str, env: Mapping[str, str]) -> bool:
    if key != "linux":
        return True
    return desktop_session.names_display(desktop_session.with_session(env))


def _is_wsl() -> bool:
    try:
        from kiro_crew.sandbox_probe import is_wsl

        return is_wsl()
    except Exception:  # noqa: BLE001 - a probe that cannot run answers "not WSL"
        return False


def _policy_off(key: str) -> bool:
    """Whether Chrome's ``RemoteDebuggingAllowed`` policy is set to false here."""
    try:
        if key == "linux":
            return _linux_policy_off()
        if key == "darwin":
            return _mac_policy_off()
        if key == "win32":
            return _windows_policy_off(_WIN_POLICY_KEY)
    except Exception:  # noqa: BLE001 - a policy read that fails is "not off"
        return False
    return False


def _edge_policy_off(key: str) -> bool:
    """Whether Edge's own ``RemoteDebuggingAllowed`` policy is set to false (Windows only)."""
    if key != "win32":
        return False
    try:
        return _windows_policy_off(_WIN_EDGE_POLICY_KEY)
    except Exception:  # noqa: BLE001 - a policy read that fails is "not off"
        return False


def _linux_policy_off() -> bool:
    for policy_dir in _LINUX_POLICY_DIRS:
        root = _SYSTEM_ROOT / policy_dir
        if not root.is_dir():
            continue
        for path in sorted(root.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and data.get(_POLICY_KEY) is False:
                return True
    return False


def _mac_policy_off() -> bool:
    import plistlib

    path = Path(_MAC_MANAGED_PLIST)
    if not path.is_file():
        return False
    with path.open("rb") as fh:
        data = plistlib.load(fh)
    return isinstance(data, dict) and data.get(_POLICY_KEY) is False


def _windows_policy_off(policy_key: str) -> bool:
    # Typed ``Any``: mypy runs with ``--platform linux``, where ``winreg``'s attributes
    # are genuinely absent (the same shape ``computer_use.launch_windows._winreg`` uses).
    import winreg

    reg: Any = winreg
    for hive in (reg.HKEY_LOCAL_MACHINE, reg.HKEY_CURRENT_USER):
        try:
            with reg.OpenKey(hive, policy_key) as handle:
                value, _kind = reg.QueryValueEx(handle, _POLICY_KEY)
        except OSError:
            continue
        if value == 0:
            return True
    return False

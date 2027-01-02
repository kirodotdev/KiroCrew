"""The browser order (``browser_harness/discover.py``) per platform, on injected facts."""

from __future__ import annotations

import contextlib
import os
import sys
import types
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.browser_harness import discover
from kiro_crew.browser_harness.discover import BrowserChoice, HostFacts, choose_browser
from kiro_crew.testing.links import make_dir_link


@pytest.fixture(autouse=True)
def _display_sockets_exist(_floor_monkeypatch) -> None:
    """The fake display names here stand for live displays; their sockets are tested apart."""
    for name in ("_x11_display_is_live", "_wayland_display_is_live"):
        _floor_monkeypatch.setattr(platform_compat, name, lambda *_: True)


_CHROME = Path("/apps/chrome")
_EDGE = Path("/apps/msedge.exe")
_KIRO = Path("/home/x/.kiro/crew/browser-harness/chromium/v/chrome")
_PROFILE = Path("/home/x/.kiro/crew/browser-profile")


def _choose(cfg: dict | None, platform: str, facts: HostFacts) -> BrowserChoice:
    return choose_browser(cfg, platform, facts=facts, kiro_chromium=_KIRO, kiro_profile=_PROFILE)


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_the_users_chrome_comes_first_on_every_desktop(platform: str) -> None:
    facts = HostFacts(chrome=_CHROME, chrome_profile=Path("/p/chrome"), edge=_EDGE)
    choice = _choose(None, platform, facts)
    assert choice.kind == "user_chrome"
    assert choice.executable == _CHROME
    assert choice.headless is False
    assert choice.user_data_dir == Path("/p/chrome")


def test_edge_is_second_on_windows_only() -> None:
    facts = HostFacts(chrome=None, edge=_EDGE, edge_profile=Path("/p/edge"))
    assert _choose(None, "win32", facts).kind == "edge"
    assert _choose(None, "darwin", facts).kind == "kiro_chromium"
    assert _choose(None, "linux", facts).kind == "kiro_chromium"


def test_no_display_means_kiro_chromium_headless_even_with_chrome_installed() -> None:
    facts = HostFacts(chrome=_CHROME, has_display=False)
    choice = _choose(None, "linux", facts)
    assert choice == BrowserChoice("kiro_chromium", _KIRO, True, _PROFILE)


def test_a_policy_that_turns_debugging_off_skips_the_users_chrome() -> None:
    facts = HostFacts(chrome=_CHROME, policy_off=True)
    assert _choose(None, "darwin", facts).kind == "kiro_chromium"


def test_a_snap_chromium_is_skipped() -> None:
    facts = HostFacts(chrome=Path("/snap/bin/chromium"), chrome_is_snap=True)
    assert _choose(None, "linux", facts).kind == "kiro_chromium"


def test_the_explicit_choices_win_over_the_order() -> None:
    facts = HostFacts(chrome=_CHROME, edge=_EDGE, has_display=True)
    assert _choose({"choice": "headless"}, "darwin", facts).headless is True
    kiro = _choose({"choice": "kiro_chromium"}, "darwin", facts)
    assert kiro.kind == "kiro_chromium" and kiro.headless is False
    assert _choose({"choice": "user_chrome"}, "darwin", facts).kind == "user_chrome"
    # Asked for Chrome on a host without one: the fallback, not an error.
    assert _choose({"choice": "user_chrome"}, "darwin", HostFacts()).kind == "kiro_chromium"


def test_an_unknown_choice_reads_as_auto() -> None:
    facts = HostFacts(chrome=_CHROME)
    assert _choose({"choice": "firefox"}, "darwin", facts).kind == "user_chrome"


def test_probe_host_never_raises_on_an_empty_home(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(discover, "_SYSTEM_ROOT", tmp_path / "root")
    monkeypatch.setenv("PATH", str(tmp_path))
    facts = discover.probe_host("linux", home=tmp_path, env={"PATH": str(tmp_path)})
    assert facts.chrome is None
    assert facts.has_display is False


def test_probe_host_finds_chrome_and_its_profile_on_macos(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(discover, "_SYSTEM_ROOT", tmp_path / "root")
    app = tmp_path / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    app.parent.mkdir(parents=True)
    app.write_text("", encoding="utf-8")
    profile = tmp_path / "Library/Application Support/Google/Chrome"
    profile.mkdir(parents=True)
    facts = discover.probe_host("darwin", home=tmp_path, env={})
    assert facts.chrome == app
    assert facts.chrome_profile == profile
    assert facts.has_display is True


def test_probe_host_reads_the_windows_install_roots(tmp_path: Path) -> None:
    exe = tmp_path / "pf/Google/Chrome/Application/chrome.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("", encoding="utf-8")
    env = {"PROGRAMFILES": str(tmp_path / "pf"), "LOCALAPPDATA": str(tmp_path / "local")}
    (tmp_path / "local/Google/Chrome/User Data").mkdir(parents=True)
    facts = discover.probe_host("win32", home=tmp_path, env=env)
    assert facts.chrome == exe
    assert facts.chrome_profile == tmp_path / "local/Google/Chrome/User Data"


@pytest.mark.parametrize(
    ("binary", "env", "dirs", "expected"),
    [
        ("google-chrome", {}, ["home/.config/google-chrome"], "home/.config/google-chrome"),
        (
            "google-chrome",
            {"XDG_CONFIG_HOME": "xdg"},
            ["home/.config/google-chrome", "xdg/google-chrome"],
            "xdg/google-chrome",
        ),
        (
            "google-chrome-stable",
            {"CHROME_CONFIG_HOME": "cch", "XDG_CONFIG_HOME": "xdg"},
            ["xdg/google-chrome", "cch/google-chrome"],
            "cch/google-chrome",
        ),
        (
            "google-chrome",
            {"XDG_CONFIG_HOME": "xdg"},
            ["home/.config/google-chrome"],
            "home/.config/google-chrome",
        ),
        (
            "chromium",
            {},
            ["home/.config/google-chrome", "home/.config/chromium"],
            "home/.config/chromium",
        ),
        (
            "chromium-browser",
            {"XDG_CONFIG_HOME": "xdg"},
            ["xdg/google-chrome", "xdg/chromium"],
            "xdg/chromium",
        ),
        ("chromium", {}, ["home/.config/google-chrome"], None),
        ("google-chrome", {}, ["home/.config/chromium"], None),
        (
            "google-chrome",
            {},
            ["home/.config/google-chrome", "home/.config/chromium"],
            "home/.config/google-chrome",
        ),
    ],
    ids=[
        "default",
        "xdg",
        "chrome-config-home-first",
        "variable-only-in-the-gateway",
        "chromium-beside-leftover-chrome",
        "chromium-under-xdg",
        "chromium-never-takes-chromes",
        "chrome-never-takes-chromiums",
        "chrome-beside-chromium",
    ],
)
def test_linux_reads_the_profile_the_found_browser_uses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    binary: str,
    env: dict[str, str],
    dirs: list[str],
    expected: str | None,
) -> None:
    exe = tmp_path / "bin" / binary
    monkeypatch.setattr(discover, "_SYSTEM_ROOT", tmp_path / "root")
    monkeypatch.setattr(discover.shutil, "which", lambda n: str(exe) if n == binary else None)
    for rel in dirs:
        (tmp_path / rel).mkdir(parents=True)
    facts = discover.probe_host(
        "linux",
        home=tmp_path / "home",
        env={"DISPLAY": ":0", **{name: str(tmp_path / rel) for name, rel in env.items()}},
    )
    assert facts.chrome == exe
    assert facts.chrome_profile == (tmp_path / expected if expected else None)
    choice = _choose(None, "linux", facts)
    assert (choice.user_data_dir, choice.more_data_dirs) == (
        facts.chrome_profile,
        facts.chrome_more_profiles,
    )
    # No directory of the other product, whichever ones exist.
    product = "chromium" if binary.startswith("chromium") else "google-chrome"
    assert {p.name for p in choice.more_data_dirs} <= {product}


@pytest.mark.parametrize(
    ("name", "target", "product"),
    [
        ("google-chrome", "chromium", "chromium"),
        ("chromium", "google-chrome", "google-chrome"),
        ("chromium", "chrome", "chromium"),
        ("google-chrome", "chrome", "google-chrome"),
        ("google-chrome", "chromium/chrome", "chromium"),
        ("google-chrome", "ungoogled-chromium", "chromium"),
        ("chromium", "google/chrome/chrome", "google-chrome"),
    ],
)
def test_a_link_reads_the_profile_of_the_browser_it_points_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, target: str, product: str
) -> None:
    """Only the names count, so directories stand for the programs: every host can link them."""
    (tmp_path / "opt" / target).mkdir(parents=True)
    link = tmp_path / name
    make_dir_link(link, tmp_path / "opt" / target)
    monkeypatch.setattr(discover, "_SYSTEM_ROOT", tmp_path / "root")
    monkeypatch.setattr(discover.shutil, "which", lambda _name: str(link))
    for rel in ("google-chrome", "chromium"):
        (tmp_path / "home/.config" / rel).mkdir(parents=True)
    facts = discover.probe_host("linux", home=tmp_path / "home", env={})
    assert facts.chrome_profile == tmp_path / "home/.config" / product
    assert facts.chrome_more_profiles == ()


def test_a_link_through_chromium_to_a_plain_name_is_chromium(tmp_path: Path) -> None:
    program = tmp_path / "chrome-linux" / "chrome"
    program.mkdir(parents=True)
    make_dir_link(tmp_path / "chromium", program)
    make_dir_link(tmp_path / "google-chrome", tmp_path / "chromium")
    assert discover._is_chromium(tmp_path / "google-chrome") is True


@pytest.mark.parametrize("value", ["", "relative/config"])
def test_linux_ignores_a_config_variable_that_is_not_an_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(discover, "_SYSTEM_ROOT", tmp_path / "root")
    (tmp_path / "relative/config/google-chrome").mkdir(parents=True)
    profile = tmp_path / "home/.config/google-chrome"
    profile.mkdir(parents=True)
    monkeypatch.setattr(discover.shutil, "which", lambda _name: None)
    env = {"CHROME_CONFIG_HOME": value, "XDG_CONFIG_HOME": value}
    assert discover.probe_host("linux", home=tmp_path / "home", env=env).chrome_profile == profile


def test_the_choice_values_match_the_settings_contract() -> None:
    assert discover.CHOICES == (  # flake-ok: browser.choice settings contract
        "auto",
        "user_chrome",
        "edge",
        "kiro_chromium",
        "headless",
    )


def test_a_refused_chrome_moves_auto_to_edge_on_windows_only() -> None:
    facts = HostFacts(chrome=_CHROME, chrome_profile=Path("/p/chrome"), edge=_EDGE)
    refused: frozenset[discover.BrowserKind] = frozenset({"user_chrome"})
    win = choose_browser(None, "win32", facts=facts, kiro_chromium=_KIRO, refused=refused)
    assert win.kind == "edge" and win.executable == _EDGE
    for platform in ("darwin", "linux"):
        other = choose_browser(None, platform, facts=facts, kiro_chromium=_KIRO, refused=refused)
        assert (other.kind, other.headless) == ("kiro_chromium", False)
    both = choose_browser(
        None, "win32", facts=facts, kiro_chromium=_KIRO, refused=frozenset({"user_chrome", "edge"})
    )
    assert (both.kind, both.headless) == ("kiro_chromium", False)


def test_a_refusal_never_moves_a_hand_pick() -> None:
    facts = HostFacts(chrome=_CHROME, chrome_profile=Path("/p/chrome"), edge=_EDGE)
    picked = choose_browser(
        {"choice": "user_chrome"}, "win32", facts=facts, refused=frozenset({"user_chrome"})
    )
    assert picked.kind == "user_chrome"


@pytest.mark.parametrize(
    "facts",
    [HostFacts(), HostFacts(chrome=Path("/snap/bin/chromium"), chrome_is_snap=True)],
    ids=["chrome-gone", "snap-chrome"],
)
def test_a_refusal_for_a_browser_no_longer_found_keeps_the_headless_default(
    facts: HostFacts,
) -> None:
    picked = choose_browser(None, "linux", facts=facts, refused=frozenset({"user_chrome"}))
    assert (picked.kind, picked.headless) == ("kiro_chromium", True)


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
@pytest.mark.parametrize(
    "diverts",
    [{}, {"has_display": False}, {"policy_off": True}, {"chrome": None}, {"wsl": True}],
    ids=["chrome-found", "no-display", "chrome-policy-off", "no-chrome", "wsl"],
)
def test_a_pinned_edge_is_edge_on_every_desktop(platform: str, diverts: dict) -> None:
    """Nothing about Chrome or the display moves the pin, and neither does a refusal."""
    found = {"chrome": _CHROME, "edge": _EDGE, "edge_profile": Path("/p/edge")}
    picked = choose_browser(
        {"choice": "edge"},
        platform,
        facts=HostFacts(**{**found, **diverts}),
        kiro_chromium=_KIRO,
        kiro_profile=_PROFILE,
        refused=frozenset({"edge"}),
    )
    assert picked == BrowserChoice("edge", _EDGE, False, Path("/p/edge"), reason=None)


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_a_pinned_edge_that_is_not_installed_stays_edge_and_says_so(platform: str) -> None:
    picked = _choose({"choice": "edge"}, platform, HostFacts(chrome=_CHROME))
    assert (picked.kind, picked.executable) == ("edge", None)
    assert picked.as_dict() == {
        "kind": "edge",
        "headless": False,
        "reason": "Edge is not installed on this machine",
    }


def test_a_pinned_edge_missing_under_wsl_also_says_the_windows_edge_is_not_used() -> None:
    picked = _choose({"choice": "edge"}, "linux", HostFacts(wsl=True))
    assert picked.kind == "edge"
    assert picked.reason == (
        "Edge is not installed on this machine. This gateway runs inside WSL, "
        "which uses a Linux Edge only: the Windows Edge is not used."
    )


def test_a_pinned_edge_whose_own_policy_is_off_stays_edge_and_names_the_policy() -> None:
    facts = HostFacts(
        chrome=_CHROME, edge=_EDGE, edge_profile=Path("/p/edge"), edge_policy_off=True
    )
    picked = _choose({"choice": "edge"}, "win32", facts)
    assert (picked.kind, picked.executable) == ("edge", _EDGE)
    assert picked.reason == (
        "Edge's RemoteDebuggingAllowed policy is off on this machine. Choose another browser."
    )


def test_a_pinned_edge_on_linux_keeps_every_edge_profile_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An Edge started from the desktop keeps its port under ``~/.config`` even when the
    gateway's shell moved the config directory, as for Chrome."""
    monkeypatch.setattr(discover, "_SYSTEM_ROOT", tmp_path / "root")
    edge = tmp_path / "bin/microsoft-edge"
    monkeypatch.setattr(
        discover.shutil, "which", lambda n: str(edge) if n == "microsoft-edge" else None
    )
    moved, plain = tmp_path / "xdg/microsoft-edge", tmp_path / "home/.config/microsoft-edge"
    moved.mkdir(parents=True)
    plain.mkdir(parents=True)
    facts = discover.probe_host(
        "linux", home=tmp_path / "home", env={"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    )
    picked = _choose({"choice": "edge"}, "linux", facts)
    assert (picked.executable, picked.reason) == (edge, None)
    assert (picked.user_data_dir, picked.more_data_dirs) == (moved, (plain,))


@pytest.mark.parametrize(
    ("facts", "reason"),
    [
        # No Edge: there is nothing for the policy to stop, so the missing Edge is named.
        (HostFacts(edge_policy_off=True), "Edge is not installed on this machine"),
        # A profile directory left behind is not an installed Edge.
        (HostFacts(edge_profile=Path("/p/edge")), "Edge is not installed on this machine"),
        # An Edge that never ran has no profile yet: the start says so, not the pick.
        (HostFacts(edge=_EDGE), None),
    ],
    ids=["missing-and-policy-off", "profile-without-edge", "edge-without-profile"],
)
def test_a_pinned_edge_is_missing_by_its_executable_and_before_its_policy(
    facts: HostFacts, reason: str | None
) -> None:
    picked = _choose({"choice": "edge"}, "darwin", facts)
    assert (picked.kind, picked.reason) == ("edge", reason)


_EDGE_POLICY = r"SOFTWARE\Policies\Microsoft\Edge"


def _fake_winreg(policies: dict[tuple[str, str], object]) -> types.ModuleType:
    """A ``winreg`` holding only *policies*: (hive, key) to the one value read there, or
    to that value and its type."""
    mod = types.ModuleType("winreg")
    mod.HKEY_LOCAL_MACHINE = "HKLM"  # type: ignore[attr-defined]
    mod.HKEY_CURRENT_USER = "HKCU"  # type: ignore[attr-defined]
    mod.REG_EXPAND_SZ = 2  # type: ignore[attr-defined]

    def open_key(hive: str, key: str) -> contextlib.nullcontext[tuple[str, str]]:
        if (hive, key) not in policies:
            raise FileNotFoundError(key)
        return contextlib.nullcontext((hive, key))

    def query(handle: tuple[str, str], _name: str) -> tuple[object, int]:
        value = policies[handle]
        if isinstance(value, OSError):
            raise value
        return value if isinstance(value, tuple) else (value, 4)

    mod.OpenKey = open_key  # type: ignore[attr-defined]
    mod.QueryValueEx = query  # type: ignore[attr-defined]
    return mod


_APP_PATHS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
_WIN_BROWSERS = {"chrome": "Google/Chrome", "edge": "Microsoft/Edge"}
_WIN_PROGRAMS = {"chrome": "chrome.exe", "edge": "msedge.exe"}


def _program(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ")
    return path


@pytest.mark.parametrize("browser", ["chrome", "edge"])
def test_windows_looks_in_the_roots_then_the_registry_then_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, browser: str
) -> None:
    """Each place is taken away in turn, and the next one is found."""
    program = _WIN_PROGRAMS[browser]
    root = _program(tmp_path / "pf" / _WIN_BROWSERS[browser] / "Application" / program)
    machine = _program(tmp_path / "for all" / program)
    person = _program(tmp_path / "for one" / program)
    on_path = _program(tmp_path / "on path" / program)
    key = rf"{_APP_PATHS}\{program}"
    registry: dict[tuple[str, str], object] = {
        ("HKLM", key): f'"{machine}"',  # some installers quote it
        ("HKCU", key): str(person),
    }
    monkeypatch.setitem(sys.modules, "winreg", _fake_winreg(registry))
    env = {
        "PROGRAMFILES": str(tmp_path / "pf"),
        "PATH": os.pathsep.join((str(tmp_path / "nothing here"), f'"{on_path.parent}"')),
    }

    def found() -> tuple[Path | None, str]:
        facts = discover.probe_host("win32", home=tmp_path, env=env)
        other = facts.edge if browser == "chrome" else facts.chrome
        assert other is None
        picked = choose_browser(None, "win32", facts=facts, kiro_chromium=_KIRO)
        return getattr(facts, browser), picked.kind

    kind = "user_chrome" if browser == "chrome" else "edge"
    for place in (root, machine, person, on_path):
        assert found() == (place, kind)
        place.unlink()
    assert found() == (None, "kiro_chromium")


@pytest.mark.parametrize(("kind", "found"), [(1, "%HERE%"), (2, "opened")])
def test_windows_opens_a_variable_only_in_a_registry_value_of_that_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: int, found: str
) -> None:
    for folder in ("%HERE%", "opened"):
        _program(tmp_path / folder / "chrome.exe")
    value = str(tmp_path / "%HERE%" / "chrome.exe")
    reg = _fake_winreg({("HKCU", rf"{_APP_PATHS}\chrome.exe"): (value, kind)})
    reg.ExpandEnvironmentStrings = (  # type: ignore[attr-defined]
        lambda text: text.replace("%HERE%", "opened")
    )
    monkeypatch.setitem(sys.modules, "winreg", reg)
    facts = discover.probe_host("win32", home=tmp_path, env={})
    assert facts.chrome == tmp_path / found / "chrome.exe"


def test_a_quoted_folder_on_the_windows_path_may_hold_the_separator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "winreg", _fake_winreg({}))
    chrome = _program(tmp_path / f"a{os.pathsep}b" / "chrome.exe")
    edge = _program(tmp_path / "c" / "msedge.exe")
    path = f'"{chrome.parent}"{os.pathsep}{edge.parent}'
    facts = discover.probe_host("win32", home=tmp_path, env={"PATH": path})
    assert (facts.chrome, facts.edge) == (chrome, edge)


@pytest.mark.parametrize(
    "value",
    ["", "chrome.exe", r"bin\chrome.exe", r"\bin\chrome.exe", 7, None, b"chrome.exe"]
    + [PermissionError("denied")],
)
def test_windows_passes_over_a_registry_value_that_names_no_full_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: object
) -> None:
    """A bare name would be looked up in the folder the gateway was started in."""
    _program(tmp_path / "chrome.exe")
    monkeypatch.chdir(tmp_path)
    registry = {("HKLM", rf"{_APP_PATHS}\chrome.exe"): value}
    monkeypatch.setitem(sys.modules, "winreg", _fake_winreg(registry))
    asked: list[Path] = []
    monkeypatch.setattr(discover, "_first_file", asked.extend)
    for path in ("", ".", os.pathsep, r"\bin" if os.name == "nt" else "bin"):
        discover.probe_host("win32", home=tmp_path, env={"PATH": path, "PROGRAMFILES": "pf"})
    assert asked == []


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_the_registry_is_read_on_windows_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    exe = _program(tmp_path / "chrome.exe")
    registry: dict[tuple[str, str], object] = {("HKLM", rf"{_APP_PATHS}\chrome.exe"): str(exe)}
    monkeypatch.setitem(sys.modules, "winreg", _fake_winreg(registry))
    monkeypatch.setattr(discover, "_SYSTEM_ROOT", tmp_path / "root")
    monkeypatch.setattr(discover.shutil, "which", lambda _name: None)
    env = {"PATH": str(tmp_path)}
    facts = discover.probe_host(platform, home=tmp_path, env=env)
    assert (facts.chrome, facts.edge) == (None, None)


@pytest.mark.parametrize(
    ("policies", "with_chrome", "kind"),
    [
        ({("HKLM", _EDGE_POLICY): 0}, False, "kiro_chromium"),
        ({("HKCU", _EDGE_POLICY): 0}, False, "kiro_chromium"),
        ({("HKLM", _EDGE_POLICY): 0}, True, "user_chrome"),
        ({("HKLM", _EDGE_POLICY): PermissionError("denied")}, False, "edge"),
    ],
    ids=["machine-policy", "user-policy", "chrome-still-first", "unreadable-policy"],
)
def test_edges_own_policy_off_skips_edge_on_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    policies: dict[tuple[str, str], object],
    with_chrome: bool,
    kind: str,
) -> None:
    installs = ["Microsoft/Edge/Application/msedge.exe"]
    if with_chrome:
        installs.append("Google/Chrome/Application/chrome.exe")
    for rel in installs:
        exe = tmp_path / "pf" / rel
        exe.parent.mkdir(parents=True)
        exe.write_text("", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "winreg", _fake_winreg(policies))
    facts = discover.probe_host("win32", home=tmp_path, env={"PROGRAMFILES": str(tmp_path / "pf")})
    assert facts.policy_off is False
    picked = choose_browser(None, "win32", facts=facts, kiro_chromium=_KIRO)
    assert (picked.kind, picked.headless) == (kind, False)


@pytest.mark.parametrize("kind", ["user_chrome", "edge"])
def test_a_program_on_path_counts_only_where_the_browser_was_found_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    tail = discover._CHROME_WIN_TAIL if kind == "user_chrome" else discover._EDGE_WIN_TAIL
    folders = [tmp_path / "a", tmp_path / "b"]
    monkeypatch.setattr(discover, "_app_paths", lambda program: [])
    for root in discover._WIN_INSTALL_ROOTS:
        monkeypatch.setenv(root, str(tmp_path / root))
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, folders)))
    on_path = [_program(folder / tail.name) for folder in folders]
    assert list(discover.windows_programs(kind)) == on_path[:1]
    installed = [_program(tmp_path / root / tail) for root in discover._WIN_INSTALL_ROOTS]
    assert list(discover.windows_programs(kind)) == installed

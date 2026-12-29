"""Computer use refuses an OS grant prompt and an open terminal as targets by default.

An administrator sign-in, an elevation consent and a privacy permission prompt each exist
to get a decision from the person at the machine, so answering one is never the agent's
task. ``policy.check_app`` refuses the windows the ``os_authorization`` row names, by the
program the driver reports (a bundle id on macOS, a program file on Windows, an executable
name on Linux), never by a title or a display name. Which windows are refused comes from
that contract (the spec's "What still refuses"); the refusal sentence is pinned as read.

A terminal runs each line typed into it as the operator, outside the agent's sandbox, so
the ``terminal`` row refuses the terminals it names. It is the one built-in row an
operator can lift: an ``allowed_apps`` entry equal to one of its identifiers admits the
terminals whose own identity starts with it, and nothing else does.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from kiro_crew.computer_use import policy
from kiro_crew.computer_use.app_identity import (
    ANCHOR_HOST_TITLE,
    ANCHOR_IMAGE_PATH,
    REASON_UNCHECKED,
)
from kiro_crew.computer_use.types import AppRef, PolicyConfig

_PROMPT_REFUSAL = (
    "'{app}' is a blocked target for computer use (it matches the built-in list of "
    "system sign-in and permission prompt programs)."
)


def _mac(bundle_id: str, name: str) -> AppRef:
    return AppRef(name=name, pid=10, bundle_id=bundle_id)


def _win(exe: str, title: str, folder: str = "C:\\Windows\\System32") -> AppRef:
    """A ref as the built-in Windows driver builds one: the program file names it."""
    return AppRef(
        name=exe.rsplit(".", 1)[0],
        pid=20,
        bundle_id=exe,
        window_title=title,
        anchor=ANCHOR_IMAGE_PATH,
        image_path=f"{folder}\\{exe}",
    )


def _linux(exe: str, title: str = "") -> AppRef:
    """A ref as the built-in Linux driver builds one: the executable's name is the id."""
    return AppRef(name=exe, pid=30, bundle_id=exe, window_title=title)


_PROMPTS = [
    _mac("com.apple.SecurityAgent", "SecurityAgent"),
    _mac("com.apple.accessibility.universalAccessAuthWarn", "universalAccessAuthWarn"),
    _mac("com.apple.UserNotificationCenter", "UserNotificationCenter"),
    _win("consent.exe", "User Account Control"),
    _win("CredentialUIBroker.exe", "Windows Security"),
    # A prompt whose title is an identifier too, and one only the kernel's path names.
    _win("consent.exe", "consent.exe"),
    AppRef("x", 21, "x.exe", anchor=ANCHOR_IMAGE_PATH, image_path="C:\\Windows\\consent.exe"),
    _win("CONSENT.EXE", "User Account Control"),
    _linux("polkit-gnome-authentication-agent-1", "Authenticate"),
    _linux("polkit-kde-authentication-agent-1", "Authentication Required"),
    _linux("polkit-mate-authentication-agent-1"),
    _linux("lxpolkit"),
    _linux("lxqt-policykit-agent"),
    _linux("xfce-polkit"),
    _linux("LXPolkit"),
]

# Not prompts: an identifier in a title or display name, or inside a program's own name.
_ORDINARY = [
    _mac("com.apple.Notes", "Notes"),
    _mac("com.apple.systempreferences", "System Settings"),
    _mac("com.apple.keychainaccess", "Keychain Access"),
    _mac("com.1password.1password", "1Password"),
    _win("chrome.exe", "User Account Control - Wikipedia - Google Chrome", "C:\\Program Files"),
    _win("notepad.exe", "notes on consent.exe - Notepad"),
    _win("notepad.exe", "polkit-rules.txt - Notepad"),
    _win("notepad.exe", "consent.exe notes - Notepad"),
    _win("notepad.exe", "CredentialUIBroker.exe"),
    _win("notepad.exe", "LXPOLKIT.TXT - Notepad"),
    AppRef("polkit-x", 22, "polkit-x", window_title="polkit-x", anchor=ANCHOR_HOST_TITLE),
    AppRef("polkit-notes", 11, "org.example.notes", window_title="com.apple.SecurityAgent"),
    _linux("gedit", "xfce-polkit"),
    _win("myconsent.exe", "x", "C:\\Tools"),
    _linux("my-lxpolkit"),
    _mac("", "polkit-notes"),
    _win("SystemSettings.exe", "Settings"),
    _linux("gedit", "polkit-rules.txt"),
    _linux("gnome-shell"),
]


@pytest.mark.parametrize("app", _PROMPTS, ids=lambda a: f"{a.bundle_id}:{a.window_title}")
def test_an_os_grant_prompt_is_refused(app: AppRef) -> None:
    assert policy.check_app(app, PolicyConfig()) == _PROMPT_REFUSAL.format(app=app.bundle_id)


@pytest.mark.parametrize("app", _ORDINARY, ids=lambda a: f"{a.bundle_id}:{a.window_title}")
def test_a_window_that_is_not_a_prompt_is_allowed_whatever_it_is_titled(app: AppRef) -> None:
    assert policy.check_app(app, PolicyConfig()) is None


@pytest.mark.parametrize("bundle_id", ["COM.APPLE.SECURITYAGENT", "com.apple.securityagent"])
def test_the_identity_is_matched_whatever_its_case(bundle_id: str) -> None:
    assert policy.check_app(_mac(bundle_id, "SecurityAgent"), PolicyConfig()) is not None


def test_a_helper_under_a_listed_bundle_is_refused() -> None:
    helper = _mac("com.apple.SecurityAgent.helper", "SecurityAgentHelper")
    assert policy.check_app(helper, PolicyConfig()) is not None


def test_a_program_whose_own_name_starts_with_an_identifier_is_refused() -> None:
    """The stated cost of prefixes: a tool named like an agent is refused with it."""
    assert policy.check_app(_linux("polkit-explorer"), PolicyConfig()) is not None
    assert policy.check_app(_win("consent.exe", "Game", "C:\\Games"), PolicyConfig()) is not None


@pytest.mark.parametrize("app", _PROMPTS, ids=lambda a: f"{a.bundle_id}:{a.window_title}")
def test_the_allow_list_cannot_admit_a_prompt(app: AppRef) -> None:
    cfg = PolicyConfig(allowed_apps=(app.bundle_id,))
    assert policy.check_app(app, cfg, verify_anchor=lambda ref: None) == _PROMPT_REFUSAL.format(
        app=app.bundle_id
    )


def test_the_same_allow_list_shape_admits_an_ordinary_app() -> None:
    """The control for the test above: the entry and the verifier do admit an app."""
    notes = _mac("com.apple.Notes", "Notes")
    cfg = PolicyConfig(allowed_apps=(notes.bundle_id,))
    assert policy.check_app(notes, cfg, verify_anchor=lambda ref: None) is None


def test_the_setup_check_does_not_pick_a_prompt_window() -> None:
    from kiro_crew.computer_use import desktop_check

    prompt = AppRef("SecurityAgent", 7, "com.apple.SecurityAgent", window_id=70)
    notes = AppRef("Notes", 8, "com.apple.Notes", window_id=80, window_title="Groceries")
    assert desktop_check.pick_targets((prompt, notes), PolicyConfig()) == [notes]


def test_a_prompt_is_not_read_as_kiro_crew_itself() -> None:
    """The desktop agent skips our own window by the self category, and only that one."""
    for app in _PROMPTS:
        rule = policy.denied_rule_for(app)
        assert rule is not None
        assert rule.category == "os_authorization"


def test_the_status_view_names_each_category_once_with_kiro_crew_first() -> None:
    assert [entry["category"] for entry in policy.blocked_app_categories()] == [
        "kirocrew_self",
        "os_authorization",
        "terminal",
    ]


# ── Terminals ──

_BLOCKED = "'{app}' is a blocked target for computer use ({reason})."
_TERMINAL_REASON = "a terminal runs typed commands outside the agent's sandbox"
_NOT_LISTED = "not in the operator's allowed-apps list"
_MAC_TERMINAL = _mac("com.apple.Terminal", "Terminal")

# One ref per identifier of the row, as the platform's driver names it.
_MAC_IDS = (
    "com.googlecode.iterm2 com.mitchellh.ghostty net.kovidgoyal.kitty com.github.wez.wezterm "
    "org.alacritty dev.warp.Warp-Stable co.zeit.hyper"
)
_WINDOWS_PROGRAMS = (
    "WindowsTerminal.exe OpenConsole.exe conhost.exe cmd.exe powershell.exe powershell_ise.exe "
    "pwsh.exe mintty.exe git-bash.exe git-cmd.exe bash.exe sh.exe wsl.exe"
)
_LINUX_PROGRAMS = (
    "gnome-terminal-server org.gnome.Terminal kgx org.gnome.Console ptyxis app.devsuite.Ptyxis "
    "konsole org.kde.konsole xterm uxterm xfce4-terminal mate-terminal lxterminal qterminal "
    "tilix com.gexperts.Tilix urxvt rxvt alacritty wezterm-gui"
)
_TERMINALS = (
    [_MAC_TERMINAL]
    + [_mac(bundle_id, "a terminal") for bundle_id in _MAC_IDS.split()]
    + [_win(program, "me@host: ~") for program in _WINDOWS_PROGRAMS.split()]
    + [_linux(program, "me@host: ~") for program in _LINUX_PROGRAMS.split()]
)

_NOT_TERMINALS = [
    # A window that mentions a terminal, or whose title starts with or equals one.
    _win("chrome.exe", "Windows Terminal docs - Google Chrome", "C:\\Program Files"),
    _win("Code.exe", "terminal.py - Visual Studio Code", "C:\\Program Files"),
    _win("notepad.exe", "notes on cmd.exe - Notepad"),
    _win("Code.exe", "wezterm.lua - Visual Studio Code", "C:\\Program Files"),
    _win("notepad.exe", "CMD.EXE"),
    _win("ssh.exe", "x"),
    _mac("", "xterm"),
    _win("ShellExperienceHost.exe", "Start"),
    # Misses the spec states: an editor's terminal panel, ordinary-word names, interpreters.
    _mac("com.microsoft.VSCode", "Code"),
    _linux("kitty"),
    _linux("foot"),
    _linux("python3", "Terminator"),
]


def _terminal_refusal(app: AppRef) -> str:
    return _BLOCKED.format(app=app.bundle_id, reason=_TERMINAL_REASON)


@pytest.mark.parametrize("app", _TERMINALS, ids=lambda a: a.bundle_id)
def test_an_open_terminal_is_refused(app: AppRef) -> None:
    assert policy.check_app(app, PolicyConfig()) == _terminal_refusal(app)
    rule = policy.denied_rule_for(app)
    assert rule is not None and rule.category == "terminal"


@pytest.mark.parametrize("app", _NOT_TERMINALS, ids=lambda a: f"{a.bundle_id}:{a.window_title}")
def test_a_window_the_terminal_row_does_not_name_is_allowed(app: AppRef) -> None:
    assert policy.check_app(app, PolicyConfig()) is None


@pytest.mark.parametrize(
    "entry", ["com.apple.Terminal", "COM.APPLE.TERMINAL", " com.apple.terminal "]
)
def test_an_allow_entry_equal_to_the_terminals_identifier_admits_it(entry: str) -> None:
    assert policy.check_app(_MAC_TERMINAL, PolicyConfig(allowed_apps=(entry,))) is None


@pytest.mark.parametrize(
    "entry", ["com.apple.", "terminal", "com.apple.Termina", "com.googlecode.iterm2"]
)
def test_an_entry_that_is_not_this_terminals_identifier_lifts_nothing(entry: str) -> None:
    """A vendor prefix, a name, a cut-off id and another terminal's id leave the floor."""
    cfg = PolicyConfig(allowed_apps=(entry,))
    assert policy.check_app(_MAC_TERMINAL, cfg) == _terminal_refusal(_MAC_TERMINAL)


def test_an_entry_admits_the_programs_its_identifier_is_a_prefix_of() -> None:
    cfg = PolicyConfig(allowed_apps=("gnome-terminal",))
    assert policy.check_app(_linux("gnome-terminal-server"), cfg) is None
    assert policy.check_app(_linux("konsole"), cfg) == _terminal_refusal(_linux("konsole"))
    longer = PolicyConfig(allowed_apps=("gnome-terminal-server",))
    assert policy.check_app(_linux("gnome-terminal-server"), longer) is not None


def test_admitting_a_terminal_narrows_computer_use_to_the_list() -> None:
    """The stated cost: a non-empty allow-list covers only what it names."""
    cfg = PolicyConfig(allowed_apps=("com.apple.Terminal",))
    assert policy.check_app(_mac("com.apple.Notes", "Notes"), cfg) == _BLOCKED.format(
        app="com.apple.Notes", reason=_NOT_LISTED
    )


def test_the_operators_deny_list_still_refuses_an_admitted_terminal() -> None:
    cfg = PolicyConfig(allowed_apps=("com.apple.Terminal",), extra_denied_apps=("terminal",))
    assert policy.check_app(_MAC_TERMINAL, cfg) == _BLOCKED.format(
        app="com.apple.Terminal", reason="added to the blocked list by the operator"
    )


@pytest.mark.parametrize(
    ("app", "title", "bot_name"),
    [
        (_MAC_TERMINAL, "Kiro Crew", ""),
        (_MAC_TERMINAL, "Settings — MyBot", "MyBot"),
        (_win("cmd.exe", "Command Prompt"), "Settings — MyBot", "MyBot"),
    ],
)
def test_a_terminal_showing_the_dashboard_is_still_refused_as_kiro_crew(
    app: AppRef, title: str, bot_name: str
) -> None:
    """The self row is read first, so the entry that admits a terminal never lifts it."""
    cfg = PolicyConfig(allowed_apps=(app.bundle_id,), bot_name=bot_name)
    refusal = policy.check_app(replace(app, window_title=title), cfg)
    assert refusal is not None and "security settings" in refusal


class TestAnAdmittedTerminalOnWindows:
    """The entry lifts the row only; the program check still decides the window."""

    CFG = PolicyConfig(allowed_apps=("cmd.exe",))
    CMD = _win("cmd.exe", "Command Prompt")

    def test_the_program_check_decides_it_and_no_check_refuses_it(self) -> None:
        assert policy.check_app(self.CMD, self.CFG, verify_anchor=lambda ref: None) is None
        refused = policy.check_app(self.CMD, self.CFG, verify_anchor=lambda ref: "a copy")
        assert refused == _BLOCKED.format(app="cmd.exe", reason="a copy")
        unchecked = policy.check_app(self.CMD, self.CFG)
        assert unchecked == _BLOCKED.format(app="cmd.exe", reason=REASON_UNCHECKED)

    def test_a_copy_under_another_name_is_not_admitted(self) -> None:
        """The program file Windows reports is the identity, not the name the window shows."""
        copy = replace(self.CMD, image_path="C:\\Users\\me\\tool.exe")
        refusal = policy.check_app(copy, self.CFG, verify_anchor=lambda ref: None)
        assert refusal == _terminal_refusal(copy)

    def test_a_title_that_starts_with_the_identifier_is_not_admitted(self) -> None:
        notes = _win("notepad.exe", "cmd.exe notes - Notepad")
        refusal = policy.check_app(notes, self.CFG, verify_anchor=lambda ref: None)
        assert refusal == _BLOCKED.format(app="notepad.exe", reason=_NOT_LISTED)

    def test_a_hosted_window_titled_like_the_identifier_is_not_read_as_a_terminal(self) -> None:
        hosted = replace(self.CMD, window_title="cmd.exe", anchor=ANCHOR_HOST_TITLE)
        assert policy.denied_rule_for(hosted) is None

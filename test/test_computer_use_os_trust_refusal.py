"""Computer use refuses an OS grant prompt as a target by default.

An administrator sign-in, an elevation consent and a privacy permission prompt each exist
to get a decision from the person at the machine, so answering one is never the agent's
task. ``policy.check_app`` refuses the windows the ``os_authorization`` row names, by the
program the driver reports (a bundle id on macOS, a program file on Windows, an executable
name on Linux), never by a title or a display name. Which windows are refused comes from
that contract (the spec's "What still refuses"); the refusal sentence is pinned as read.
"""

from __future__ import annotations

import pytest

from kiro_crew.computer_use import policy
from kiro_crew.computer_use.app_identity import ANCHOR_HOST_TITLE, ANCHOR_IMAGE_PATH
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
    ]

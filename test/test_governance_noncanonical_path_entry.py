"""A path entry with a trailing or repeated separator or a dot segment.

The matcher normalizes the item and matches the pattern as written, so such an entry
meets nothing as written. A deny is also matched as its canonical reading, so it
refuses what it names; an allow keeps its pattern, which refuses. Both log a warning
at load.
"""

from __future__ import annotations

import logging
import ntpath
import os

import pytest
from governance_policy_helpers import _policy_body

from kiro_crew.platform import governance
from kiro_crew.platform.governance import ScopedRuleset, parse_policy, resolve
from kiro_crew.platform.governance_parts import matching
from kiro_crew.security import paths_resolver

_LOGGER = "kiro_crew.platform.governance"
_ITEMS = ("/home/u/secret/key", "/home/u/secret/a/b")


@pytest.fixture(autouse=True)
def _home(_floor_monkeypatch, request):
    if os.name == "nt" and "windows" not in request.fixturenames:
        pytest.skip("these cases name POSIX paths; the windows cases cover a Windows host")
    _floor_monkeypatch.setenv("HOME", "/home/u")
    _floor_monkeypatch.setenv("SECRET_DIR", "/home/u/secret")


def _load(entry: str, mode: str = "deny") -> ScopedRuleset:
    return ScopedRuleset.from_dict({"mode": mode, mode: [entry]}, matcher="path", scope="t")


def _shape_warnings(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == _LOGGER and "matcher=path" in r.getMessage() and " has a " in r.getMessage()
    ]


NON_CANONICAL = [
    "~/secret/",
    "~/secret//**",
    "~//secret/**",
    "~/./secret/**",
    "~/x/../secret/**",
    "~/secret/**/",
    "$SECRET_DIR/",
    "$SECRET_DIR/./**",
    "${HOME}/x/../secret/**",
]


# -- the repro: each non-canonical deny refuses what it names ---------------


@pytest.mark.parametrize("entry", NON_CANONICAL)
def test_a_non_canonical_deny_refuses_what_it_names(entry, caplog):
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    ruleset = _load(entry)
    for item in _ITEMS:
        assert not ruleset.permits(item).permitted, (entry, item)
    assert ruleset.permits("/home/u/other/key").permitted
    assert ruleset.permits("/home/u/secretx/key").permitted
    warnings = _shape_warnings(caplog)
    assert len(warnings) == 1
    assert "canonical form" in warnings[0]


def test_a_trailing_separator_deny_also_refuses_the_folder_itself():
    assert not _load("~/secret/").permits("/home/u/secret").permitted


def test_the_canonical_control_is_unchanged_and_silent(caplog):
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    ruleset = _load("~/secret/**")
    assert all(not ruleset.permits(i).permitted for i in _ITEMS)
    assert ruleset.permits("/home/u/secret").permitted
    assert _shape_warnings(caplog) == []


def test_a_dot_segment_after_a_glob_is_kept_and_warned_as_dead(caplog):
    # Collapsing ``**/..`` would drop the glob, so the entry stays as written.
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    ruleset = _load("/home/u/a/**/../secret/**")
    assert ruleset.permits("/home/u/a/secret/key").permitted
    warnings = _shape_warnings(caplog)
    assert len(warnings) == 1
    assert "meets no path as written" in warnings[0] and "permits" in warnings[0]


def test_a_root_dot_dot_stays_at_the_root():
    assert not _load("/../home/u/secret/**").permits("/home/u/secret/key").permitted


# -- allow mode: not widened, but warned about ------------------------------


@pytest.mark.parametrize("entry", ["~/ws/", "~/ws//**", "~/./ws/**", "~/x/../ws/**"])
def test_a_non_canonical_allow_refuses_and_warns(entry, caplog):
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    ruleset = _load(entry, mode="allow")
    assert not ruleset.permits("/home/u/ws/f").permitted
    warnings = _shape_warnings(caplog)
    assert len(warnings) == 1
    assert "meets no path as written" in warnings[0] and "refuses" in warnings[0]


def test_an_allow_dot_dot_traversal_still_cannot_widen():
    assert not _load("~/ws/**", mode="allow").permits("/home/u/ws/../.bashrc").permitted


# -- every path scope loads through the same check --------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"filesystem": {"read": {"mode": "deny", "deny": ["~/secret/"]}}},
        {"filesystem": {"write": {"mode": "deny", "deny": ["~/./secret/**"]}}},
    ],
)
def test_a_policy_filesystem_deny_refuses(body):
    ceiling = parse_policy(_policy_body(**body))
    scope = "filesystem.read" if "read" in body["filesystem"] else "filesystem.write"
    assert not resolve(ceiling, None, scope, "/home/u/secret/key").permitted
    assert resolve(ceiling, None, scope, "/home/u/other").permitted


@pytest.mark.parametrize("scope", ["folders.read", "folders.write"])
def test_a_folders_deny_refuses(scope):
    from kiro_crew.platform.governance_parts.catalog import SCOPE_CATALOG
    from kiro_crew.platform.governance_parts.parsing import _parse_control

    ruleset = _parse_control(
        scope, SCOPE_CATALOG[scope], {"mode": "deny", "deny": ["~/secret//"]}, is_policy=True
    )
    assert not ruleset.permits("/home/u/secret/key").permitted


# -- a Windows gateway ------------------------------------------------------


class _OsWithPath:
    def __init__(self, flavour) -> None:
        self.path = flavour

    def __getattr__(self, name: str) -> object:
        return getattr(os, name)


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(governance, "os", _OsWithPath(ntpath))
    monkeypatch.setattr(paths_resolver, "_ON_WINDOWS", True)
    monkeypatch.setattr(governance, "_WINDOWS_PATHS", True)


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize(
    "entry",
    [
        r"C:\data\secret" "\\",
        r"C:\data\\secret\**",
        r"C:\data\.\secret\**",
        "C:/data/x/../secret/**",
    ],
)
def test_a_windows_non_canonical_deny_refuses(entry, caplog):
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    ruleset = _load(entry)
    assert not ruleset.permits(r"C:\data\secret\k").permitted
    assert ruleset.permits(r"C:\data\other\k").permitted
    assert len(_shape_warnings(caplog)) == 1


@pytest.mark.usefixtures("windows")
def test_a_windows_share_root_is_not_read_as_a_repeated_separator(caplog):
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    _load(r"\\srv\share\secret\**")
    assert _shape_warnings(caplog) == []


@pytest.mark.usefixtures("windows")
def test_a_windows_drive_dot_dot_stays_on_the_drive():
    assert not _load(r"C:\..\data\secret\**").permits(r"C:\data\secret\k").permitted


@pytest.mark.usefixtures("windows")
def test_a_windows_share_dot_dot_stays_in_the_share():
    ruleset = _load(r"\\srv\share\..\secret\**")
    assert not ruleset.permits(r"\\srv\share\secret\key").permitted


@pytest.mark.usefixtures("windows")
def test_a_windows_drive_root_dot_dot_reads_as_the_drive_root():
    assert matching._deny_readings(r"C:\..") == ["C:/"]


@pytest.mark.usefixtures("windows")
def test_a_windows_bracket_class_is_not_cut_at_its_backslash():
    # ``[\-z]`` covers ``\`` to ``z``, not the digits; ``[/-z]`` would add them.
    ruleset = _load(r"C:\work\.\[\-z]*\**")
    assert not ruleset.permits(r"C:\work\private\key").permitted
    assert ruleset.permits(r"C:\work\0private\key").permitted


@pytest.mark.usefixtures("windows")
def test_a_guest_path_deny_reads_posix_separators_on_a_windows_gateway():
    from kiro_crew.platform.guest_paths import GuestPath

    assert not _load("//workspace/secret//**").permits(GuestPath("/workspace/secret/k")).permitted
    ruleset = _load("/workspace/./foo\\bar/**")
    assert not ruleset.permits(GuestPath("/workspace/foo\\bar/key")).permitted
    assert ruleset.permits(GuestPath("/workspace/foo/bar/key")).permitted


@pytest.mark.parametrize("entry", ["./", "secret/", "x/../secret/**", "secret*/", "[ab]c/d/"])
def test_a_relative_deny_gains_no_reading(entry, caplog):
    # An item is always absolute, so a relative entry stays dead and is warned about.
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    ruleset = _load(entry)
    assert ruleset.permits("/etc/passwd").permitted
    assert ruleset.permits("/home/u/secret/key").permitted
    warnings = _shape_warnings(caplog)
    assert len(warnings) == 1 and "meets no path as written" in warnings[0]


def test_an_unclosed_bracket_is_a_literal_segment_a_dot_dot_removes():
    ruleset = _load("/home/u/a[x/../secret/**")
    assert not ruleset.permits("/home/u/secret/key").permitted


def test_a_dot_dot_after_a_bracket_class_is_kept():
    ruleset = _load("/home/u/a[xy]/../secret/**")
    assert ruleset.permits("/home/u/secret/key").permitted


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("mode", ["deny", "allow"])
def test_a_windows_drive_root_is_canonical(mode, caplog):
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    ruleset = _load("C:\\", mode=mode)
    assert _shape_warnings(caplog) == []
    assert matching._deny_readings("C:\\") == []
    if mode == "deny":
        assert ruleset.permits(r"C:\data\k").permitted


@pytest.mark.usefixtures("windows")
def test_a_windows_share_root_with_its_separator_is_canonical(caplog):
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    _load("\\\\srv\\share\\")
    assert _shape_warnings(caplog) == []


@pytest.mark.usefixtures("windows")
def test_a_windows_device_prefix_gains_no_reading(caplog):
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    _load(r"\\.\C:\secret\**")
    assert matching._deny_readings(r"\\.\C:\secret\**") == []
    warnings = _shape_warnings(caplog)
    assert len(warnings) == 1 and "meets no path as written" in warnings[0]


def test_a_relative_deny_that_starts_with_a_glob_gains_a_reading():
    ruleset = _load("**/private//**")
    assert not ruleset.permits("/work/private/report").permitted
    assert ruleset.permits("/work/public/report").permitted


def test_a_named_user_home_is_not_looked_up_at_load(monkeypatch, caplog):
    import pwd

    def _refuse(*_args):
        raise AssertionError("account lookup at load")

    monkeypatch.setattr(pwd, "getpwnam", _refuse)
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    _load("~alice/work//**")
    assert _shape_warnings(caplog) == []


@pytest.mark.usefixtures("windows")
def test_a_literal_tilde_in_a_windows_short_name_does_not_keep_a_dot_dot():
    ruleset = _load("C:/PROGRA~1/../private/**")
    assert not ruleset.permits(r"C:\private\report").permitted


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("entry", ["//files//team/", "//files/team/child/.."])
def test_a_windows_share_root_reading_is_the_root_only(entry):
    ruleset = _load(entry)
    assert not ruleset.permits("\\\\files\\team\\").permitted
    assert ruleset.permits(r"\\files\team\report.txt").permitted


@pytest.mark.usefixtures("windows")
def test_a_windows_doubled_drive_root_reads_as_the_root_only():
    assert matching._deny_readings("C:\\\\") == ["C:/"]


@pytest.mark.usefixtures("windows")
def test_a_windows_home_deny_without_home_is_read_as_userprofile_at_load(
    _floor_monkeypatch, caplog
):
    from kiro_crew import platform_compat

    _floor_monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _floor_monkeypatch.delenv("HOME", raising=False)
    _floor_monkeypatch.setenv("USERPROFILE", r"C:\Users\u")
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    ruleset = _load("$HOME/secret/")
    assert not ruleset.permits(r"C:\Users\u\secret\key").permitted
    warnings = _shape_warnings(caplog)
    assert len(warnings) == 1 and "canonical form" in warnings[0]


@pytest.mark.usefixtures("windows")
def test_a_windows_drive_class_is_a_root():
    ruleset = _load("[CD]:/private//**")
    assert not ruleset.permits(r"C:\private\report").permitted
    assert ruleset.permits(r"C:\public\report").permitted


def test_a_variable_naming_a_user_home_is_not_looked_up_at_load(_floor_monkeypatch, caplog):
    import pwd

    def _refuse(*_args):
        raise AssertionError("account lookup at load")

    _floor_monkeypatch.setattr(pwd, "getpwnam", _refuse)
    _floor_monkeypatch.setenv("OTHER_HOME", "~alice")
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    _load("$OTHER_HOME/work//**")
    assert _shape_warnings(caplog) == []

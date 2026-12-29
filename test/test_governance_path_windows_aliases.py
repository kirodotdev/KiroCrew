"""A governance ``path`` rule meets a Windows namespace alias as its plain spelling.

On Windows ``\\\\?\\C:\\x``, ``\\\\.\\C:\\x``, ``//?/C:/x`` and ``\\??\\C:\\x`` open the
same file as ``C:\\x``, and so does ``C:\\x::$DATA``. The sensitive-path keystone folds
those spellings (``security.paths_resolver._fold_windows_alias``); the governance
matcher's ``_norm_item`` folds them with the same function, so a policy deny naming
``C:\\x`` is not dodged by a prefix the OS strips. Off Windows the same characters
are ordinary file-name bytes and nothing is folded.

The Windows half runs on every host by reading paths as a Windows gateway does, the
way ``test_sensitive_path_windows_aliases`` drives the keystone: the matcher's ``os``
is swapped (through the ``governance`` facade, which every owner's ``os`` follows) for
one whose ``path`` is ``ntpath``, and ``_ON_WINDOWS`` is set.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import sys

import pytest
from governance_policy_helpers import _policy_body

from kiro_crew import platform_compat
from kiro_crew.platform import governance
from kiro_crew.platform.governance import ScopedRuleset, parse_policy, resolve
from kiro_crew.platform.governance_parts import matching
from kiro_crew.security import paths_resolver

SECRET = r"C:\data\secret\k"
PREFIXES = ("\\\\?\\", "\\\\.\\", "\\??\\")


def _aliases(path: str) -> list[str]:
    return [prefix + path for prefix in PREFIXES] + ["//?/" + path.replace("\\", "/")]


class _OsWithPath:
    """Governance's private view of ``os``, with one ``path`` flavour swapped in."""

    def __init__(self, flavour) -> None:
        self.path = flavour

    def __getattr__(self, name: str) -> object:
        return getattr(os, name)


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(governance, "os", _OsWithPath(ntpath))
    monkeypatch.setattr(paths_resolver, "_ON_WINDOWS", True)


@pytest.mark.usefixtures("windows")
class TestOnWindows:
    @pytest.mark.parametrize("item", _aliases(SECRET))
    def test_a_namespace_alias_meets_the_deny_its_plain_spelling_meets(self, item):
        assert matching._match_path(SECRET, r"C:\data\secret\*")
        assert matching._match_path(item, r"C:\data\secret\*")
        assert matching._match_path(item, SECRET)

    def test_the_default_stream_meets_a_rule_naming_the_file(self):
        assert matching._match_path(SECRET + "::$DATA", SECRET)
        assert matching._match_path(SECRET + "::$data", SECRET)

    @pytest.mark.parametrize("item", _aliases(r"C:\ws\..\secret.txt"))
    def test_a_traversal_behind_an_alias_still_cannot_satisfy_an_allow_prefix(self, item):
        assert not matching._match_path(item, r"C:\ws\**")
        assert matching._match_path(item, r"C:\secret.txt")

    @pytest.mark.parametrize(
        "item",
        [
            r"\\?\UNC\srv\share\data\secret\k",  # a share, not the local drive
            r"\\?\Volume{0f5b1c2e-0000-0000-0000-000000000000}\data\secret\k",
            SECRET + ":alt",  # a named stream is another stream
        ],
    )
    def test_other_namespaces_and_named_streams_stay_as_written(self, item):
        assert not matching._match_path(item, SECRET)

    @pytest.mark.parametrize(
        "item",
        [
            r"\\localhost\C$\data\secret\k",
            r"\\127.0.0.1\c$\data\secret\k",
            r"\\?\UNC\localhost\C$\data\secret\k",
            r"\??\UNC\localhost\C$\data\secret\k",
        ],
    )
    def test_a_loopback_admin_share_meets_the_deny_its_plain_spelling_meets(self, item):
        assert matching._match_path(item, r"C:\data\secret\*")
        assert matching._match_path(item, SECRET)

    def test_a_drive_share_on_another_host_stays_as_written(self, monkeypatch):
        monkeypatch.setattr(  # raising=False: the name is new, and prove.py runs this on the base
            paths_resolver, "_own_share_hosts", lambda: frozenset({"MYHOST"}), raising=False
        )
        assert not matching._match_path(r"\\fileserver\C$\data\secret\k", SECRET)

    def test_a_policy_deny_refuses_every_alias(self):
        ceiling = parse_policy(
            _policy_body(filesystem={"read": {"mode": "deny", "deny": [r"C:\data\secret\**"]}})
        )
        for item in [SECRET, *_aliases(SECRET), SECRET + "::$DATA"]:
            assert not resolve(ceiling, None, "filesystem.read", item).permitted, item
        assert resolve(ceiling, None, "filesystem.read", r"C:\data\public\k").permitted

    def test_a_deny_written_as_a_loopback_share_still_refuses_that_spelling(self):
        share = r"\\localhost\C$\data\private"
        ceiling = parse_policy(
            _policy_body(filesystem={"read": {"mode": "deny", "deny": [share + r"\**"]}})
        )
        assert not resolve(ceiling, None, "filesystem.read", share + r"\report.txt").permitted
        assert matching._match_path(share + r"\report.txt", share + r"\**")
        assert resolve(ceiling, None, "filesystem.read", r"C:\data\public\k").permitted

    def test_an_allow_written_as_a_loopback_share_admits_only_that_spelling(self):
        ceiling = parse_policy(
            _policy_body(
                filesystem={"write": {"mode": "allow", "allow": [r"\\localhost\C$\ws\**"]}}
            )
        )
        assert resolve(ceiling, None, "filesystem.write", r"\\localhost\C$\ws\a.txt").permitted
        assert not resolve(ceiling, None, "filesystem.write", r"C:\ws\a.txt").permitted
        assert not resolve(ceiling, None, "filesystem.write", r"C:\elsewhere\a.txt").permitted

    @pytest.mark.parametrize(
        "item",
        [
            r"\\localhost\C$\work\x\f",
            r"\\127.0.0.1\C$\work\x\f",
            r"\\?\UNC\localhost\C$\work\x\f",
            r"\??\UNC\localhost\C$\work\x\f",
            r"\\localhost\C$\x\..\work\f",
            r"\\;LanmanRedirector\localhost\C$\work\x\f",
            r"\\?\UNC\;LanmanRedirector\127.0.0.1\C$\work\x\f",
            r"\\[::1]\C$\work\x\f",
            r"\\0:0:0:0:0:0:0:1\C$\work\x\f",
            r"\\--1.ipv6-literal.net\C$\work\x\f",
            r"\\0-0-0-0-0-0-0-1.ipv6-literal.net\C$\work\x\f",
            r"\\127.000.000.001\C$\work\x\f",
            r"\\;LanmanRedirector\localhost\C$\..\C$\work\x\f",
        ],
    )
    def test_a_drive_allow_admits_no_loopback_share_spelling(self, item):
        # An allow admits, so it meets the item as written, as before the fold; a deny
        # naming the same folder refuses the share as the drive path it opens.
        rules = {"allow": {"mode": "allow", "allow": [r"C:\work\**"]}}
        rules["deny"] = {"mode": "deny", "deny": [r"C:\work\**"]}
        allow, deny = (parse_policy(_policy_body(filesystem={"write": r})) for r in rules.values())
        assert not resolve(allow, None, "filesystem.write", item).permitted
        assert not resolve(deny, None, "filesystem.write", item).permitted
        assert resolve(allow, None, "filesystem.write", r"C:\work\x\f").permitted

    @pytest.mark.parametrize(
        "item",
        [
            r"\\MYHOST\C$\work\x\f",
            r"\\myhost\c$\work\x\f",
            r"\\10.1.2.3\C$\work\x\f",
            r"\\?\UNC\MyHost\C$\work\x\f",
        ],
    )
    def test_an_own_name_share_meets_a_drive_deny_and_no_drive_allow(self, item, monkeypatch):
        # This machine's own names open its drives as localhost does: only the deny folds.
        hosts = frozenset({"MYHOST", "myhost", "10.1.2.3"})
        monkeypatch.setattr(  # raising=False: the name is new, and prove.py runs this on the base
            paths_resolver, "_own_share_hosts", lambda: hosts, raising=False
        )
        rules = {"allow": {"mode": "allow", "allow": [r"C:\work\**"]}}
        rules["deny"] = {"mode": "deny", "deny": [r"C:\work\**"]}
        allow, deny = (parse_policy(_policy_body(filesystem={"write": r})) for r in rules.values())
        assert not resolve(allow, None, "filesystem.write", item).permitted
        assert not resolve(deny, None, "filesystem.write", item).permitted
        assert resolve(allow, None, "filesystem.write", r"C:\work\x\f").permitted
        monkeypatch.setattr(paths_resolver, "_own_share_hosts", frozenset, raising=False)
        assert not matching._match_path(item, r"C:\work\**")

    @pytest.mark.parametrize("deny", [r"\\*\C$\private\**", r"\\localhost\[CD]$\private\**"])
    def test_a_share_deny_the_fold_cannot_rewrite_still_refuses(self, deny):
        ceiling = parse_policy(_policy_body(filesystem={"read": {"mode": "deny", "deny": [deny]}}))
        item = r"\\localhost\C$\private\report.txt"
        assert not resolve(ceiling, None, "filesystem.read", item).permitted
        assert resolve(ceiling, None, "filesystem.read", r"\\localhost\C$\public\k").permitted

    @pytest.mark.parametrize(
        "deny", [r"\\?\UNC\localhost\C$\private\**", r"//?/UNC/localhost/C$/private/**"]
    )
    def test_a_device_share_deny_still_meets_what_its_glob_met(self, deny, monkeypatch):
        # ``?`` is a glob character, so the rule as written also meets a share on a
        # one-letter host that no fold rewrites.
        monkeypatch.setattr(governance, "_WINDOWS_PATHS", True)
        ceiling = parse_policy(_policy_body(filesystem={"read": {"mode": "deny", "deny": [deny]}}))
        item = r"\\x\UNC\localhost\C$\private\report.txt"
        assert not resolve(ceiling, None, "filesystem.read", item).permitted
        assert resolve(ceiling, None, "filesystem.read", r"C:\public\k").permitted

    @pytest.mark.parametrize("prefix", ["\\\\.\\UNC\\", "\\\\?\\UNC\\", "\\??\\UNC\\"])
    def test_a_traversal_above_a_device_share_does_not_meet_a_drive_allow(self, prefix):
        # A device form is rooted above the share: Win32 takes ``\\.\`` to another host and
        # hands a verbatim form's ``..`` on unapplied, so neither opens ``C:\work\x\f``.
        ceiling = parse_policy(
            _policy_body(filesystem={"write": {"mode": "allow", "allow": [r"C:\work\**"]}})
        )
        item = prefix + r"localhost\C$\..\..\work\x\f"
        assert paths_resolver._fold_loopback_admin_share(item) == item
        assert not resolve(ceiling, None, "filesystem.write", item).permitted
        # A plain share clamps ``..`` at its root, as ``C:\..`` does: it still folds.
        assert paths_resolver._fold_loopback_admin_share(r"\\localhost\C$\x\..\work\f") == (
            r"C:\x\..\work\f"
        )

    @pytest.mark.parametrize("prefix", ["\\\\.\\UNC\\", "\\\\?\\UNC\\", "\\??\\UNC\\"])
    def test_a_traversal_inside_a_device_share_still_meets_the_drive_deny(
        self, prefix, monkeypatch
    ):
        # ``..`` that only removes a name inside the share opens the same drive file
        # as the path without it, so the deny that refuses that path refuses this one.
        monkeypatch.setattr(governance, "_WINDOWS_PATHS", True)
        ceiling = parse_policy(
            _policy_body(filesystem={"read": {"mode": "deny", "deny": [r"C:\secret\**"]}})
        )
        for item in (
            prefix + r"localhost\C$\secret\k",
            prefix + r"localhost\C$\x\..\secret\k",
            prefix + r"localhost\C$\x\y\..\..\secret\k",
        ):
            assert not resolve(ceiling, None, "filesystem.read", item).permitted, item
        assert (
            paths_resolver._fold_loopback_admin_share(prefix + r"localhost\C$\x\..\secret\k")
            == r"C:\secret\k"
        )
        assert resolve(
            ceiling, None, "filesystem.read", prefix + r"localhost\C$\x\..\public\k"
        ).permitted

    @pytest.mark.parametrize(
        "item",
        [
            r"\\.\UNC\localhost\C$\..\C$\data\secret\k",
            "//./UNC/localhost/C$/../C$/data/secret/k",
            r"\\.\UNC\fileserver\..\127.0.0.1\C$\data\secret\k",
            r"\\.\UNC\..\UNC\localhost\C$\data\secret\k",
            r"\\.\C:\..\UNC\localhost\C$\data\secret\k",
            r"\\.\UNC\localhost\.\C$\data\secret\k",
            "//?/UNC/localhost/C$/../C$/data/secret/k",
            r"\\.\UNC\localhost.\C$\data\secret\k",
            r"\\.\UNC\localhost\C$\..\C$.\data\secret\k",
        ],
    )
    def test_a_device_climb_win32_brings_back_onto_the_share_meets_the_drive_deny(
        self, item, monkeypatch
    ):
        # Win32 normalizes a device path other than an exact ``\\?\`` one below its
        # four-character prefix, so each of these opens ``C:\data\secret\k``.
        monkeypatch.setattr(governance, "_WINDOWS_PATHS", True)
        deny = parse_policy(
            _policy_body(filesystem={"read": {"mode": "deny", "deny": [r"C:\data\secret\**"]}})
        )
        assert not resolve(deny, None, "filesystem.read", item).permitted
        allow = parse_policy(
            _policy_body(filesystem={"read": {"mode": "allow", "allow": [r"C:\data\secret\**"]}})
        )
        assert not resolve(allow, None, "filesystem.read", item).permitted
        assert paths_resolver._fold_loopback_admin_share(item) == SECRET
        # Win32 opens a verbatim form as written, so its climb is not the drive path.
        verbatim = r"\\?\UNC\localhost\C$\..\C$\data\secret\k"
        assert paths_resolver._fold_loopback_admin_share(verbatim) == verbatim
        assert paths_resolver._fold_loopback_admin_share(r"\\.\UNC\localhost\C$\..\D$\x") == "D:\\x"

    @pytest.mark.parametrize(
        "item",
        [r"\\.\UNC\..\localhost\C$\data\secret\k", r"\\.\UNC\x\..\..\localhost\C$\data\secret\k"],
    )
    def test_a_device_climb_win32_reads_as_another_device_is_not_folded(self, item):
        # Win32 opens ``\\.\localhost\C$\...`` here, a device and not the share.
        assert paths_resolver._fold_loopback_admin_share(item) == item

    def test_a_share_allow_the_fold_cannot_rewrite_still_admits(self):
        allow = [r"\\*\C$\ws\**"]
        assert matching._path_allowed(r"\\localhost\C$\ws\a.txt", allow)
        assert not matching._path_allowed(r"\\localhost\C$\ws\..\secret.txt", allow)

    def test_a_traversal_behind_a_loopback_share_cannot_satisfy_its_allow(self):
        allow = [r"\\localhost\C$\ws\**"]
        assert not matching._path_allowed(r"\\localhost\C$\ws\..\secret.txt", allow)
        assert not matching._path_allowed(r"\\fileserver\C$\ws\a.txt", allow)


class _NtPathAt:
    """``ntpath`` with ``abspath`` anchored at a fixed Windows CWD."""

    def __init__(self, cwd: str) -> None:
        self.cwd = cwd

    def abspath(self, path: str) -> str:
        return ntpath.normpath(ntpath.join(self.cwd, path))

    def __getattr__(self, name: str) -> object:
        return getattr(ntpath, name)


@pytest.mark.parametrize(
    "item",
    [
        r"\??\UNC\localhost\C$\data\secret\k",
        r"\\?\UNC\localhost\C$\data\secret\k",
        r"\\localhost\C$\data\secret\k",
    ],
)
def test_a_share_item_folds_before_win32_abspath_reroots_it(item, _floor_monkeypatch):
    # Win32 ``abspath`` (GetFullPathNameW) reads a leading ``\??\`` as root-relative
    # and returns ``C:\??\UNC\...``; ``ntpath.join`` onto a ``C:`` CWD does the same.
    _floor_monkeypatch.setattr(governance, "os", _OsWithPath(_NtPathAt(r"C:\work")))
    _floor_monkeypatch.setattr(paths_resolver, "_ON_WINDOWS", True)
    ceiling = parse_policy(
        _policy_body(filesystem={"read": {"mode": "deny", "deny": [r"C:\data\secret\**"]}})
    )
    assert not resolve(ceiling, None, "filesystem.read", item).permitted
    assert resolve(ceiling, None, "filesystem.read", r"C:\data\public\k").permitted


#: A relative and a root-relative read of ``C:\work\private\report.txt``.
RELATIVE_PRIVATE = [r"private\report.txt", r"\work\private\report.txt"]


class TestUnderALoopbackShareCwd:
    """A gateway whose CWD is ``\\\\localhost\\C$\\work``: a relative item only
    becomes a share path once it is anchored, and meets a rule as its absolute
    spelling does."""

    @pytest.fixture(autouse=True)
    def _share_cwd(self, _floor_monkeypatch):
        share_os = _OsWithPath(_NtPathAt(r"\\localhost\C$\work"))
        _floor_monkeypatch.setattr(governance, "os", share_os)
        _floor_monkeypatch.setattr(paths_resolver, "_ON_WINDOWS", True)

    @pytest.mark.parametrize(
        "deny",
        [r"\\localhost\C$\work\private\**", r"C:\work\private\**", r"\\*\C$\work\private\**"],
    )
    @pytest.mark.parametrize("item", RELATIVE_PRIVATE)
    def test_a_relative_read_still_meets_the_deny(self, deny, item):
        ceiling = parse_policy(_policy_body(filesystem={"read": {"mode": "deny", "deny": [deny]}}))
        assert not resolve(ceiling, None, "filesystem.read", item).permitted
        assert resolve(ceiling, None, "filesystem.read", r"public\a.txt").permitted

    @pytest.mark.parametrize(
        ("allow", "admits"),
        [(r"\\localhost\C$\work\**", True), (r"\\*\C$\work\**", True), (r"C:\work\**", False)],
    )
    @pytest.mark.parametrize("item", RELATIVE_PRIVATE)
    def test_a_relative_write_meets_an_allow_naming_the_share(self, allow, admits, item):
        ceiling = parse_policy(
            _policy_body(filesystem={"write": {"mode": "allow", "allow": [allow]}})
        )
        assert resolve(ceiling, None, "filesystem.write", item).permitted is admits
        assert not resolve(ceiling, None, "filesystem.write", r"..\elsewhere\a.txt").permitted


def test_off_windows_a_prefix_is_part_of_the_file_name(monkeypatch):
    monkeypatch.setattr(governance, "os", _OsWithPath(posixpath))
    monkeypatch.setattr(paths_resolver, "_ON_WINDOWS", False)
    item = "\\\\?\\" + SECRET
    assert matching._norm_item(item).endswith(item)
    assert not matching._match_path(item, SECRET)


# The tool expands ``$VAR`` and ``~`` only, so it writes ``C:\ws\%DECOY%\..\k`` as
# ``C:\ws\k``; this host's ``ntpath.expandvars`` reads it as ``C:\ws\a\k``.
DECOY_ITEM = r"C:\ws\%KC_DECOY%\..\k"


@pytest.mark.usefixtures("windows")
class TestPercentVariableKeptLiteralByTheTool:
    @pytest.fixture(autouse=True)
    def _decoy(self, _floor_monkeypatch):
        _floor_monkeypatch.setenv("KC_DECOY", r"a\b")

    def test_a_deny_meets_the_file_the_tool_writes(self):
        assert matching._match_denied_path(DECOY_ITEM, r"C:\ws\k")

    def test_a_deny_still_meets_the_expanded_reading(self):
        assert matching._match_denied_path(DECOY_ITEM, r"C:\ws\a\k")

    def test_an_allow_must_cover_both_readings(self):
        assert not matching._path_allowed(DECOY_ITEM, [r"C:\ws\a\**"])
        assert not matching._path_allowed(DECOY_ITEM, [r"C:\ws\k"])
        assert matching._path_allowed(DECOY_ITEM, [r"C:\ws\**"])

    def test_separate_allow_entries_may_cover_each_reading(self):
        assert matching._path_allowed(DECOY_ITEM, [r"C:\ws\k", r"C:\ws\a\k"])
        ceiling = parse_policy(
            _policy_body(
                filesystem={"write": {"mode": "allow", "allow": [r"C:\ws\k", r"C:\ws\a\k"]}}
            )
        )
        assert resolve(ceiling, None, "filesystem.write", DECOY_ITEM).permitted
        ceiling = parse_policy(
            _policy_body(filesystem={"write": {"mode": "allow", "allow": [r"C:\ws\a\**"]}})
        )
        assert not resolve(ceiling, None, "filesystem.write", DECOY_ITEM).permitted

    def test_the_plain_matcher_still_meets_the_host_reading(self):
        # Policy translation tests deny entries with the plain matcher, so it must
        # meet every pattern it met before (either spelling, never both).
        assert matching._MATCHERS["path"](DECOY_ITEM, r"C:\ws\a\**")
        assert matching._MATCHERS["path"](DECOY_ITEM, r"C:\ws\k")

    def test_a_policy_deny_refuses_the_spelling(self):
        ceiling = parse_policy(
            _policy_body(filesystem={"write": {"mode": "deny", "deny": [r"C:\ws\k"]}})
        )
        assert not resolve(ceiling, None, "filesystem.write", DECOY_ITEM).permitted


@pytest.mark.usefixtures("windows")
def test_an_intersection_drops_a_percent_entry_one_set_covers_on_one_reading_only(
    _floor_monkeypatch,
):
    # The tool writes ``C:\ws\k``; this host reads ``C:\ws\a\k``. A set whose glob
    # covers only the host reading must not keep the entry in the intersection.
    from kiro_crew.platform import enterprise_policy_translate as translate

    _floor_monkeypatch.setenv("KC_DECOY", r"a\b")
    row = translate.Managed(("filesystem", "write"), matcher="path")
    sets = [[DECOY_ITEM], [r"C:\ws\a\**"]]
    assert translate._intersect(sets, "filesystem.write", row) == []
    sets = [[DECOY_ITEM], [r"C:\ws\**"]]
    assert translate._intersect(sets, "filesystem.write", row) == [DECOY_ITEM]


def test_a_delete_whose_tool_reading_is_relative_is_unanchored(_floor_monkeypatch):
    # The host expands ``%USERPROFILE%\..\secret`` to ``C:\Users\secret``; the tool
    # keeps it literal and deletes ``<session cwd>\secret`` (``C:\ws\secret``), a file
    # no gate judged. The delete's target must be unanchored, so the gates refuse it.
    from kiro_crew.platform import tool_paths

    _floor_monkeypatch.setenv("USERPROFILE", r"C:\Users\u")
    original = tool_paths._is_anchored
    _floor_monkeypatch.setattr(
        tool_paths,
        "_is_anchored",
        lambda path, *, require_drive=False: original(
            path, require_drive=require_drive, pathmod=ntpath
        ),
    )
    spelled = tool_paths.edit_target_candidates(
        {"targetFile": "%USERPROFILE%\\..\\secret"}, tool_kind="delete"
    )
    assert spelled.unanchored and list(spelled) == []
    plain = tool_paths.edit_target_candidates({"targetFile": r"C:\ws\secret"}, tool_kind="delete")
    assert not plain.unanchored and list(plain) == [r"C:\ws\secret"]


PROFILE = r"C:\Users\u"


@pytest.mark.usefixtures("windows")
class TestHomeDenyWithNoHomeVariable:
    """A Windows gateway may have no ``HOME``; a deny's ``$HOME`` then names ``USERPROFILE``."""

    @pytest.fixture(autouse=True)
    def _no_home(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(governance, "_WINDOWS_PATHS", True)
        _floor_monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        _floor_monkeypatch.delenv("HOME", raising=False)
        _floor_monkeypatch.setenv("USERPROFILE", PROFILE)

    @pytest.mark.parametrize("pattern", ["$HOME/.ssh/**", "${HOME}/.ssh/**"])
    def test_a_deny_spelled_with_home_refuses_the_file_it_names(self, pattern):
        rules = ScopedRuleset.from_dict({"mode": "deny", "deny": [pattern]}, matcher="path")
        assert not rules.permits(PROFILE + r"\.ssh\id_probe").permitted
        assert rules.permits(PROFILE + r"\notes\x").permitted

    def test_a_set_home_wins_and_other_spellings_read_as_written(self, _floor_monkeypatch):
        _floor_monkeypatch.delenv("USER", raising=False)
        _floor_monkeypatch.setenv("USERNAME", "u")
        assert not matching._match_denied_path(PROFILE + r"\k", r"C:\Users\$USER\k")
        assert not matching._path_allowed(PROFILE + r"\ws\x", ["$HOME/ws/**"])
        # Only a leading name is respelled: a later ``$HOME`` and a ``$$`` escape still
        # name the folder they are written as.
        assert matching._match_denied_path(r"C:\d\$HOME\k", r"C:\d\$HOME\k")
        assert matching._match_denied_path(r"C:\d\$$USERNAME\k", r"C:\d\$$USERNAME\k")
        _floor_monkeypatch.setenv("HOME", "")
        assert not matching._match_denied_path(PROFILE + r"\.ssh\k", "$HOME/.ssh/**")
        _floor_monkeypatch.setenv("HOME", r"D:\home")
        assert matching._match_denied_path(r"D:\home\.ssh\k", "$HOME/.ssh/**")
        assert not matching._match_denied_path(PROFILE + r"\.ssh\k", "$HOME/.ssh/**")


#: Files under ``%SystemRoot%`` spelled through this machine's ``ADMIN$`` share.
SYSTEM_FILE = r"C:\Windows\System32\drivers\etc\hosts"
ADMIN_SHARE_ITEMS = [
    r"\\localhost\ADMIN$\System32\drivers\etc\hosts",
    r"\\127.0.0.1\admin$\System32\drivers\etc\hosts",
    r"\\?\UNC\localhost\ADMIN$\System32\drivers\etc\hosts",
    r"\??\UNC\localhost\ADMIN$\System32\drivers\etc\hosts",
    r"\\;LanmanRedirector\localhost\ADMIN$\System32\drivers\etc\hosts",
    "//localhost/ADMIN$/System32/drivers/etc/hosts",
]


class TestAdminShareOnWindows:
    """``\\\\<this machine>\\ADMIN$`` opens ``%SystemRoot%``, so a deny naming a file
    under ``C:\\Windows`` meets that spelling too. Only the deny side gains a match."""

    @pytest.fixture(autouse=True)
    def _windows_root(self, windows, _floor_monkeypatch):
        # The folder ``ADMIN$`` serves, pinned: a real Windows host reads its own instead.
        _floor_monkeypatch.setattr(
            paths_resolver, "_system_root", lambda: r"C:\Windows", raising=False
        )
        # A fixed set of this machine's own names, so ``fileserver`` is never one of them.
        _floor_monkeypatch.setattr(
            paths_resolver, "_own_share_hosts", lambda: frozenset({"MYHOST"}), raising=False
        )

    @pytest.mark.parametrize("item", ADMIN_SHARE_ITEMS)
    def test_an_admin_share_folds_to_the_system_root(self, item):
        # The fold keeps the separators the path was written with, as a drive share's does.
        assert ntpath.normpath(paths_resolver._fold_loopback_admin_share(item)) == SYSTEM_FILE
        assert matching._match_path(item, r"C:\Windows\**")

    @pytest.mark.parametrize("item", ADMIN_SHARE_ITEMS)
    def test_a_policy_deny_on_the_system_root_refuses_it(self, item):
        ceiling = parse_policy(
            _policy_body(filesystem={"read": {"mode": "deny", "deny": [r"C:\Windows\**"]}})
        )
        assert not resolve(ceiling, None, "filesystem.read", item).permitted
        assert resolve(ceiling, None, "filesystem.read", r"C:\data\public\k").permitted

    @pytest.mark.parametrize(
        "item",
        [
            r"\\localhost\ADMIN$\..\System32\drivers\etc\hosts",
            r"\\localhost\ADMIN$\System32\..\..\System32\.\drivers\etc\hosts",
        ],
    )
    def test_a_dot_dot_stops_at_the_share_root(self, item):
        # Win32 keeps a ``..`` inside the share, so it never climbs above ``C:\Windows``.
        assert paths_resolver._fold_loopback_admin_share(item) == SYSTEM_FILE
        assert matching._match_path(item, SYSTEM_FILE)
        assert not matching._match_path(item, r"C:\System32\**")

    def test_the_bare_share_is_the_system_root(self):
        assert paths_resolver._fold_loopback_admin_share(r"\\localhost\ADMIN$") == r"C:\Windows"
        assert paths_resolver._fold_loopback_admin_share("\\\\localhost\\ADMIN$\\") == (
            "C:\\Windows\\"
        )

    @pytest.mark.parametrize(
        "item",
        [
            r"\\fileserver\ADMIN$\System32\drivers\etc\hosts",  # another host
            r"\\localhost\ADMINS$\System32\drivers\etc\hosts",  # another share
            r"\\localhost\ADMIN\System32\drivers\etc\hosts",
            r"\\?\UNC\localhost\ADMIN$\..\x",  # a verbatim .. past the share root
        ],
    )
    def test_other_shares_stay_as_written(self, item):
        assert paths_resolver._fold_loopback_admin_share(item) == item

    @pytest.mark.parametrize("root", ["", "C:", "C:\\", "Windows", r"\\srv\share\Windows"])
    def test_an_unreadable_system_root_leaves_the_share_as_written(self, monkeypatch, root):
        monkeypatch.setattr(paths_resolver, "_system_root", lambda: root, raising=False)
        item = ADMIN_SHARE_ITEMS[0]
        assert paths_resolver._fold_loopback_admin_share(item) == item
        assert paths_resolver._fold_loopback_admin_share(r"\\localhost\C$\x") == r"C:\x"


def test_off_windows_an_admin_share_is_not_folded(monkeypatch):
    monkeypatch.setattr(governance, "os", _OsWithPath(posixpath))
    monkeypatch.setattr(paths_resolver, "_ON_WINDOWS", False)
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    for item in ADMIN_SHARE_ITEMS:
        assert paths_resolver._fold_loopback_admin_share(item) == item
        assert not matching._match_path(item, SYSTEM_FILE)


@pytest.mark.skipif(sys.platform != "win32", reason="reads this host's own Windows folder")
def test_on_a_windows_host_the_share_folds_to_its_own_system_root(monkeypatch):
    import ctypes

    buf = ctypes.create_unicode_buffer(261)
    assert ctypes.WinDLL("kernel32").GetSystemWindowsDirectoryW(buf, 261)  # type: ignore[attr-defined]
    root = buf.value.rstrip("\\")
    # An inherited ``SystemRoot`` cannot move the folder ``ADMIN$`` is judged as.
    monkeypatch.setenv("SystemRoot", r"D:\Decoy")
    folded = paths_resolver._fold_loopback_admin_share(r"\\localhost\ADMIN$\System32")
    assert folded.lower() == (root + r"\System32").lower()


@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX host arm")
def test_on_a_posix_host_the_share_is_a_file_name():
    item = "//localhost/ADMIN$/System32"
    assert paths_resolver._fold_loopback_admin_share(item) == item

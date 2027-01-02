"""On Windows the interactive read-only tier asks before a read of an unfamiliar share.

Opening ``\\\\host\\share\\...`` makes Windows sign in to that host, so a read naming a
network share stops being auto-approved by the read-only tier on the interactive
path and gets the approval card instead, never a refusal: kiro-cli's file reader
and search proofs, the kind allow-list and its kind-absent title twin, and the
shell read verbs. A share under the gateway's own folders, a WSL distro, a home
folder that is itself a share, the session's own folder and a share a drive letter
is mapped to keep the auto-approval. Unattended paths with nobody to ask keep their
verdict, and every other platform is unchanged.

The gate reads paths the Windows way on any host: ``hooks.os`` is a Windows stand-in
(``ntpath``), the mapped-drive table is a fake, and the sensitive-path keystone's
resolver is lexical, so no test opens, resolves or names a reachable host.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import ntpath
import os
import posixpath
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_messaging_driver import _RecordingRenderer
from test_messaging_driver import _run as _run_channel_turn
from test_messaging_driver import _ScriptedProvider
from test_tool_call_classification_kas import _kas_builtin_flow
from test_tool_permission import RecordingWire, Scripted
from test_tool_permission import _event as _permission_event
from test_tool_permission import _policy

from kiro_crew import hooks, platform_compat, security
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.kas_permissions import allowed_command_pattern
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.hooks import (
    TOOL_ALLOW,
    TOOL_AUTO_APPROVE,
    TOOL_DENY,
    HookManager,
    HooksConfig,
    hook_gate_kwargs,
)
from kiro_crew.messaging import APPROVAL_AUTO, APPROVAL_INTERACTIVE
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.providers.acp_turns import _to_llm_event
from kiro_crew.security import paths_resolver
from kiro_crew.tool_permission import Ask, settle

_HOST = "host.invalid"
#: One share file in each spelling Windows opens as that share.
_SPELLINGS = {
    "unc": "\\\\host.invalid\\share\\probe.txt",
    "forward": "//host.invalid/share/probe.txt",
    "extended": "\\\\?\\UNC\\host.invalid\\share\\probe.txt",
    "nt": "\\??\\UNC\\host.invalid\\share\\probe.txt",
}
_ROOTS = {name: path.rsplit(path[-10], 1)[0] for name, path in _SPELLINGS.items()}
_LOCAL = "C:\\data\\probe.txt"


# The share test, the marker and the drive table are read through ``hooks`` when a test
# runs, and patched with ``raising=False``: prove.py runs these tests against the base's
# module too, where a read of a share is judged without them.
def share_read_needs_card(path: str, **kwargs) -> bool:
    return hooks.share_read_needs_card(path, **kwargs)


def reads_unfamiliar_share(command, raw_params=None, **kwargs) -> bool:
    return hooks.reads_unfamiliar_share(command, raw_params, **kwargs)


class _NtOs:
    name, sep, altsep, path = "nt", "\\", "/", ntpath

    def __getattr__(self, attr):
        return getattr(os, attr)


class _NtPath:
    """``ntpath`` whose ``~`` is :attr:`home`: no test reads or changes the host's profile."""

    home = "C:\\Users\\tester"

    def expanduser(self, path: str) -> str:
        return self.home if path == "~" else ntpath.expanduser(path)

    def __getattr__(self, attr):
        return getattr(ntpath, attr)


class _PosixOs:
    name, sep, altsep, path = "posix", "/", None, posixpath

    def __getattr__(self, attr):
        return getattr(os, attr)


@pytest.fixture
def windows(monkeypatch) -> SimpleNamespace:
    """The gate reads paths as a Windows gateway does; nothing is resolved for real."""
    resolved: list[str] = []

    def _lexical(expanded: str) -> set[str]:
        resolved.append(expanded)
        return {expanded}

    drives: dict[str, str] = {}
    profile = _NtPath()
    nt_os = _NtOs()
    nt_os.path = profile
    monkeypatch.setattr(hooks, "os", nt_os)
    monkeypatch.setattr(paths_resolver, "_ON_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(security, "_resolved_spellings", _lexical)
    monkeypatch.setattr(hooks, "_mapped_drives", lambda: dict(drives), raising=False)
    # kiro-cli's proofs read a root with ``os.path`` bound when they were defined.
    monkeypatch.setattr(
        hooks,
        "_search_root_anchored",
        functools.partial(hooks._search_root_anchored, pathmod=ntpath),
    )
    return SimpleNamespace(drives=drives, resolved=resolved, profile=profile)


def _gate(title: str, *, config: HooksConfig | None = None, attended: bool = True, **kwargs):
    """The gate's verdict, asked by a surface with a person to answer (``attended``)."""
    marker = getattr(hooks, "approver_present", None)
    with marker(attended) if marker else contextlib.nullcontext():
        return HookManager(config or HooksConfig()).on_tool_call(title, **kwargs)


def _fs_read(path: str, **extra):
    return _gate(
        "Reading probe.txt:1-3",
        tool_kind="",
        raw_params={"operations": [{"mode": "Line", "path": path, "start_line": 1, "end_line": 3}]},
        mcp_tool_name="read",
        mcp_identity_trusted=True,
        **extra,
    )


def _grep(path: str, **extra):
    return _gate(
        "Searching for probe",
        tool_kind="search",
        raw_params={"pattern": "probe", "path": path},
        mcp_tool_name="grep",
        mcp_identity_trusted=True,
        **extra,
    )


def _kind_read(path: str, **extra):
    return _gate("Read probe.txt", tool_kind="read", raw_params={"file_path": path}, **extra)


def _title_read(path: str, **extra):
    return _gate("read_file", tool_kind="", raw_params={"path": path}, **extra)


def _shell(path: str, *, verb: str = "type", **extra):
    command = f"{verb} {path}"
    return _gate(command, tool_kind="execute", command=command, is_shell=True, **extra)


_FILE_READS = {"fs_read": _fs_read, "kind_read": _kind_read, "title_read": _title_read}
_READS = {**_FILE_READS, "shell_type": _shell}


def _read(name: str, spelling: str, **extra):
    """The read *name* of the share file in *spelling* (grep is rooted at the share)."""
    if name == "grep":
        return _grep(_ROOTS[spelling], **extra)
    return _READS[name](_SPELLINGS[spelling], **extra)


def _approved_read_only(result) -> bool:
    return result.action == TOOL_AUTO_APPROVE and result.read_only is True


def _as_on_main(monkeypatch, judge):
    """*judge()* with the share test off: the verdict this gate gave before it."""
    with monkeypatch.context() as patch:
        patch.setattr(hooks, "reads_unfamiliar_share", lambda *a, **k: False, raising=False)
        return judge()


_ALL_READS = (*_READS, "grep")


class TestAShareReadAsks:
    @pytest.mark.parametrize("spelling", _SPELLINGS)
    @pytest.mark.parametrize("read", _ALL_READS)
    def test_each_read_path_asks_for_a_share_in_each_spelling(self, windows, read, spelling):
        result = _read(read, spelling)

        assert result.action == TOOL_ALLOW, result
        assert not result.read_only

    @pytest.mark.parametrize("verb", ["type", "Get-Content", "gc -LiteralPath", "findstr probe"])
    def test_each_windows_read_verb_asks(self, windows, verb):
        assert _shell(_SPELLINGS["unc"], verb=verb).action == TOOL_ALLOW

    @pytest.mark.parametrize("verb", ["type", "Get-Content"])
    def test_a_quoted_path_with_a_space_is_judged_whole(self, windows, verb):
        assert _shell('"\\\\host.invalid\\ share\\a.txt"', verb=verb).action == TOOL_ALLOW
        assert _approved_read_only(_shell('"C:\\data files\\notes.txt"', verb=verb))

    @pytest.mark.parametrize(
        ("verb", "path"),
        [
            ("Get-Content", "\u201c\\\\host.invalid\\share\\a.txt\u201d"),
            ("Get-Content", "\u2013LiteralPath:\\\\host.invalid\\share\\a.txt"),
            ("type", "^\\\\host.invalid\\share\\a.txt"),
            ("findstr x", "\\\\host.invalid\\\u00a0share\\a.txt"),
            ("findstr y", '^"^\\\\host.invalid\\share\\a.txt^"'),
            ("cat", "//host.invalid/\\ share/a.txt"),
            ("grep", "-f//host.invalid/share/p.txt notes.txt"),
        ],
    )
    def test_a_share_in_another_shell_spelling_asks(self, windows, verb, path):
        assert _shell(path, verb=verb).action == TOOL_ALLOW
        assert _approved_read_only(_shell("\u201cC:\\data files\\notes.txt\u201d", verb=verb))

    @pytest.mark.parametrize("read", _ALL_READS)
    def test_the_same_read_of_a_local_file_is_still_approved(self, windows, monkeypatch, read):
        def _no_table():
            raise AssertionError("the drive table was read for a path naming no share")

        # The drive table is read only for a candidate shaped like a share.
        monkeypatch.setattr(hooks, "_mapped_drives", _no_table, raising=False)
        result = _grep("C:\\data") if read == "grep" else _READS[read](_LOCAL)

        assert _approved_read_only(result), result
        assert _approved_read_only(_READS[read]("\\\\?\\" + _LOCAL) if read != "grep" else result)

    @pytest.mark.parametrize(
        ("read", "spelling"),
        # A real Windows host's keystone refuses the ``\\??\\`` spelling of a target path.
        [(r, s) for r in _ALL_READS for s in _SPELLINGS if s != "nt" or r == "shell_type"],
    )
    def test_main_approved_each_of_these_reads(self, windows, monkeypatch, read, spelling):
        assert _approved_read_only(_as_on_main(monkeypatch, lambda: _read(read, spelling)))


class TestThePlacesThatKeepTheApproval:
    @pytest.mark.parametrize("read", _ALL_READS)
    def test_the_sessions_own_folder_on_a_share(self, windows, read):
        result = _read(read, "unc", session_cwd="\\\\host.invalid\\share")

        assert _approved_read_only(result), result

    @pytest.mark.parametrize("read", _ALL_READS)
    def test_a_share_a_drive_letter_is_mapped_to(self, windows, read):
        windows.drives["Z:"] = "\\\\HOST.invalid\\Share\\team"

        assert _approved_read_only(_read(read, "forward")), read

    @pytest.mark.parametrize("read", _ALL_READS)
    def test_a_home_folder_that_is_itself_a_share(self, windows, read):
        windows.profile.home = "\\\\host.invalid\\share"

        assert _approved_read_only(_read(read, "extended")), read

    def test_a_folder_under_the_gateways_own_places(self, windows, monkeypatch):
        allowed = []
        monkeypatch.setattr(hooks, "unc_probe_allowed", lambda raw: allowed.append(raw) or True)

        assert _approved_read_only(_fs_read(_SPELLINGS["unc"]))
        assert allowed == [_SPELLINGS["unc"]]

    @pytest.mark.parametrize("host", ["wsl.localhost", "WSL$"])
    def test_a_wsl_distros_files(self, windows, host):
        path = f"\\\\{host}\\Ubuntu\\home\\u\\notes.txt"

        assert _approved_read_only(_kind_read(path))
        assert _approved_read_only(_shell(path))


@pytest.mark.parametrize(
    ("path", "kwargs", "asks"),
    [
        (
            "\\\\host.invalid\\share\\proj\\a.txt",
            {"project_dir": "\\\\host.invalid\\share\\proj"},
            False,
        ),
        ("\\\\host.invalid\\share\\proj", {"project_dir": "//host.invalid/share/proj/"}, False),
        (
            "\\??\\UNC\\host.invalid\\share\\proj\\a",
            {"project_dir": "\\\\host.invalid\\share\\proj"},
            False,
        ),
        (
            "\\\\host.invalid\\share\\projx\\a",
            {"project_dir": "\\\\host.invalid\\share\\proj"},
            True,
        ),
        (
            "\\\\host.invalid\\share\\proj\\..\\b",
            {"project_dir": "\\\\host.invalid\\share\\proj"},
            True,
        ),
        ("\\\\host.invalid\\share\\a", {"project_dir": "C:\\work"}, True),
        ("\\\\wsl$\\..\\host.invalid\\share", {}, True),
        ("\\\\.\\UNC\\host.invalid\\share\\a", {}, True),
        ("\\\\?\\GLOBALROOT\\Device\\Mup\\host.invalid\\share\\a", {}, True),
        # The object namespace's links to a share, followed by name.
        ("\\\\?\\Global\\UNC\\host.invalid\\share\\a", {}, True),
        ("\\\\.\\Global\\Global\\UNC\\host.invalid\\share\\a", {}, True),
        ("\\??\\GLOBAL\\UNC\\host.invalid\\share\\a", {}, True),
        ("\\\\?\\GLOBALROOT\\GLOBAL??\\UNC\\host.invalid\\share\\a", {}, True),
        ("\\\\.\\GLOBALROOT\\??\\UNC\\host.invalid\\share\\a", {}, True),
        ("\\\\?\\GLOBALROOT\\DosDevices\\UNC\\host.invalid\\share\\a", {}, True),
        (
            "\\\\?\\GLOBALROOT\\Device\\LanmanRedirector\\;Z:000003e7\\host.invalid\\share\\a",
            {},
            True,
        ),
        ("\\\\?\\GLOBALROOT\\Device\\Mup\\;LanmanRedirector\\host.invalid\\share\\a", {}, True),
        ("\\\\?\\GLOBALROOT\\Device\\WebDavRedirector\\host.invalid\\share\\a", {}, True),
        # Windows rewrites a namespace path's empty, dot and dot-ended parts before it
        # opens a ``\\.\`` path, and reads a UNC path's run of separators as one.
        ("\\\\.\\pipe\\..\\UNC\\host.invalid\\share\\a", {}, True),
        ("//./pipe/../UNC/host.invalid/share/a", {}, True),
        ("\\\\.\\.\\UNC\\host.invalid\\share\\a", {}, True),
        ("\\\\.\\\\UNC\\host.invalid\\share\\a", {}, True),
        ("\\\\.\\UNC.\\host.invalid\\share\\a", {}, True),
        ("\\\\.\\UNC\\\\host.invalid\\share\\a", {}, True),
        ("\\\\.\\GLOBALROOT\\Device\\HarddiskVolume1\\..\\Mup\\host.invalid\\share", {}, True),
        ("\\\\host.invalid\\\\share\\a", {}, True),
        ("\\\\\\host.invalid\\share\\a", {}, True),
        # Anything else under the namespace's root no string can place: it asks too.
        ("\\\\?\\GLOBALROOT\\Sessions\\0\\DosDevices\\00000000-000003e7\\Z:\\a", {}, True),
        ("\\\\?\\GLOBALROOT\\Device\\RdpDr\\;:1\\tsclient\\C\\a", {}, True),
        # A device or volume namespace names this machine, not a share.
        ("\\\\?\\GLOBALROOT\\Device\\HarddiskVolume1\\data\\a.txt", {}, False),
        ("\\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopy2\\a.txt", {}, False),
        ("\\\\?\\GLOBALROOT\\GLOBAL??\\C:\\data\\a.txt", {}, False),
        ("\\\\?\\GLOBALROOT\\SystemRoot\\win.ini", {}, False),
        ("\\\\?\\Global\\C:\\data\\a.txt", {}, False),
        ("\\\\.\\Global\\C:\\data\\a.txt", {}, False),
        # No host or no share: nothing to sign in to.
        ("//", {}, False),
        ("\\\\", {}, False),
        ("\\\\host.invalid", {}, False),
        ("\\\\host.invalid\\", {}, False),
        ("\\\\?\\UNC\\host.invalid", {}, False),
        ("\\\\?\\Volume{0e5c1a4b-0000-0000-0000-100000000000}\\a.txt", {}, False),
        ("\\\\.\\pipe\\probe", {}, False),
        ("\\\\.\\C:\\data\\a.txt", {}, False),
        ("\\??\\C:\\data\\a.txt", {}, False),
        ("C:\\data\\a.txt", {}, False),
        ("\\\\?\\C:\\data\\a.txt", {}, False),
        ("data\\a.txt", {}, False),
    ],
)
def test_which_paths_ask(windows, path, kwargs, asks):
    assert share_read_needs_card(path, **kwargs) is asks


@pytest.mark.parametrize(
    ("command", "asks"),
    [
        ("Get-Content -Path \\\\host.invalid\\share\\a", True),
        ("Get-Content -LiteralPath:'\\\\host.invalid\\share\\a'", True),
        ('type "//host.invalid/share/a"', True),
        ("gc FileSystem::\\\\host.invalid\\share\\a", True),
        ("gc Microsoft.PowerShell.Core\\FileSystem::\\\\host.invalid\\share\\a", True),
        ("findstr /g:\\\\host.invalid\\share\\list.txt notes.txt", True),
        ("type notes.txt,\\\\host.invalid\\share\\a", True),
        ("dir | findstr x < \\\\host.invalid\\share\\a", True),
        ("grep --file=//host.invalid/share/a notes.txt", True),
        # Quotes are dropped, so the pieces a shell joins are judged joined.
        ('cat /"/host.invalid/share/a"', True),
        ("type \\\\.\\pipe\\..\\UNC\\host.invalid\\share\\a", True),
        ("Get-Content '\\'\\host.invalid\\share\\a", True),
        # A quoted span is also one word, its spaces kept, as the shell passes it.
        ('Get-Content "\\\\host.invalid\\ share\\a"', True),
        ("Get-Content -LiteralPath:'\\\\host.invalid\\ share\\a'", True),
        ('type "\\\\host.invalid\\my share\\a"', True),
        ('findstr x "\\\\host.invalid\\ share\\a', True),
        # PowerShell's typographic quotes and dashes, cmd.exe's ``^`` and a no-break space
        # that bash and a native program's argv keep inside the word.
        ("Get-Content \u201c\\\\host.invalid\\share\\a\u201d", True),
        ("Get-Content \u2018\\\\host.invalid\\ share\\a\u2019", True),
        ("Get-Content \u201e\\\\host.invalid\\ share\\a\u201c", True),
        ("Get-Content \u2013LiteralPath:\\\\host.invalid\\share\\a", True),
        ("Get-Content \u2014Path:\\\\host.invalid\\share\\a", True),
        ("type ^\\\\host.invalid\\share\\a", True),
        ("findstr x \\\\host.invalid\\\u00a0share\\a", True),
        ("cat //host.invalid/\u00a0share/a", True),
        # cmd.exe's ``^"`` is a quote it passes on, not one it reads; bash's ``\``
        # escape, ``$'...'`` and ``$"..."``; a CR bash keeps in a word and cmd.exe deletes.
        ('findstr y ^"^\\\\host.invalid\\share\\a^"', True),
        ("cat //host.invalid/\\ share/a", True),
        ("cat $'//host.invalid/share/a'", True),
        ('cat $"//host.invalid/share/a"', True),
        ("cat //host.invalid/\rshare/a", True),
        ("type \\\\host.invalid\\\rshare\\a", True),
        # A short option's value glued to it.
        ("grep -f//host.invalid/share/p notes.txt", True),
        ("grep -f\\\\host.invalid\\share\\p x", True),
        ("grep -n -e foo notes.txt", False),
        ("cat -A //host.invalid", False),
        ('type "C:\\data files\\notes.txt"', False),
        ("Get-Content 'C:\\my docs\\a b.txt'", False),
        ("Get-Content \u201cC:\\my docs\\a b.txt\u201d", False),
        ("type ^C:\\data\\a.txt", False),
        # cmd.exe keeps a ``^`` inside a ``"`` span: a relative path.
        ('type "^\\\\host.invalid\\share\\a"', False),
        # A search for comment markers or a regex escape names no host.
        ('grep -rn "// TODO" src', False),
        ('findstr /n "//" app.js', False),
        ("cmd /c://", False),
        ('grep -E "\\\\s+$" notes.txt', False),
        ("type C:\\data\\notes.txt", False),
        ("findstr TODO src\\app.py", False),
        # A variable that names a share is not followed: the documented residual.
        ("Get-Content $env:SHARE\\a", False),
    ],
)
def test_which_command_words_name_a_share(windows, command, asks):
    assert reads_unfamiliar_share(command) is asks


def test_a_quoted_share_with_a_space_is_one_word(windows):
    """Only the whole quoted word names ``my share``; its first piece is the project's."""
    command = 'type "\\\\host.invalid\\my share\\a"'
    assert reads_unfamiliar_share(command, project_dir="\\\\host.invalid\\my") is True


def test_a_truncated_target_scan_is_judged_by_what_it_found(windows, monkeypatch):
    from kiro_crew.platform import tool_paths

    monkeypatch.setattr(tool_paths, "_TARGET_PATH_MAX_PATHS", 1)
    share = {"operations": [{"path": _SPELLINGS["unc"]}, {"path": _LOCAL}]}
    local = {"operations": [{"path": _LOCAL}, {"path": _SPELLINGS["unc"]}]}

    assert reads_unfamiliar_share(None, share)
    assert not reads_unfamiliar_share(None, local)


def test_the_test_never_touches_the_candidate(windows, monkeypatch):
    """Lexical only: no stat, resolve, open or listing of the path being judged."""

    def _refuse(*_a, **_k):
        raise AssertionError("the share test touched the filesystem")

    probes = SimpleNamespace(
        realpath=_refuse,
        exists=_refuse,
        lexists=_refuse,
        isdir=_refuse,
        isfile=_refuse,
        islink=_refuse,
        getsize=_refuse,
        samefile=_refuse,
    )

    class _SealedPath:
        def __getattr__(self, attr):
            return getattr(probes, attr, None) or getattr(windows.profile, attr)

    class _SealedOs(_NtOs):
        path = _SealedPath()
        stat = lstat = open = scandir = listdir = readlink = staticmethod(_refuse)

    monkeypatch.setattr(hooks, "os", _SealedOs())
    monkeypatch.setattr("builtins.open", _refuse)
    windows.profile.home = "\\\\host.invalid\\home\\u"
    windows.drives["Y:"] = "\\\\fs.invalid\\team"
    for path in (*_SPELLINGS.values(), "\\\\wsl$\\Ubuntu\\x", "\\\\fs.invalid\\team\\x", _LOCAL):
        share_read_needs_card(path, project_dir="\\\\host.invalid\\proj")
    assert reads_unfamiliar_share("type " + _SPELLINGS["unc"])
    assert reads_unfamiliar_share(None, {"path": _SPELLINGS["nt"]})


class TestUnattendedPathsKeepTheirVerdict:
    @pytest.mark.parametrize(
        ("read", "spelling"),
        [(r, s) for r in _ALL_READS for s in _SPELLINGS if s != "nt" or r == "shell_type"],
    )
    def test_a_surface_with_nobody_to_ask(self, windows, monkeypatch, read, spelling):
        """Without ``approver_present`` a withheld approval is a refusal: as before."""
        result = _read(read, spelling, attended=False)
        before = _as_on_main(monkeypatch, lambda: _read(read, spelling, attended=False))

        assert (result.action, result.read_only) == (before.action, before.read_only)
        assert _approved_read_only(result), result

    @pytest.mark.parametrize("read", _ALL_READS)
    def test_a_classifier_only_session(self, windows, monkeypatch, read):
        result = _read(read, "unc", classifier_only=True)
        before = _as_on_main(monkeypatch, lambda: _read(read, "unc", classifier_only=True))

        assert (result.action, result.read_only) == (before.action, before.read_only)

    def test_a_session_whose_approver_judges_every_read(self, windows, monkeypatch):
        config = HooksConfig(defer_reads_to_approver=True)

        def judge():
            return _shell(_SPELLINGS["unc"], config=config)

        result, before = judge(), _as_on_main(monkeypatch, judge)
        assert (result.action, result.read_only) == (before.action, before.read_only)

    @pytest.mark.parametrize(
        "spec",
        [
            {"spec_shell_allowlist": (), "spec_shell_readonly": True},
            {"spec_unjudged_denies": ("type \\S+",)},
        ],
    )
    def test_the_spec_rows_that_pass_a_read_only_command(self, windows, monkeypatch, spec):
        result = _shell(_SPELLINGS["unc"], **spec)
        before = _as_on_main(monkeypatch, lambda: _shell(_SPELLINGS["unc"], **spec))

        assert TOOL_DENY not in (result.action, before.action)
        assert _approved_read_only(before) and result.action == TOOL_ALLOW


@pytest.fixture
def no_profiles(tmp_path, _floor_monkeypatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    _floor_monkeypatch.setattr(gp, "_PROFILES_DIR", profiles)
    gp.reset_store()
    yield
    gp.reset_store()
    ctx_mod.reset_context()


@pytest.mark.parametrize(
    ("command", "attended", "mapped", "home", "granted"),
    [
        ("make build > //host.invalid/share/o.txt", True, False, False, False),
        ("make build < //host.invalid/share/o.txt", True, False, False, False),
        ("make build > //host.invalid/share/o.txt", False, False, False, True),
        ("make build > //host.invalid/share/o.txt", True, True, False, True),
        # The target is one path: its comma does not split it out of the home folder.
        ("make build > //host.invalid/roaming/Smith,John/o.txt", True, False, True, True),
        # Judged after its ``::`` too: PowerShell opens the share a ``FileSystem::`` path names.
        ("make build > FileSystem:://host.invalid/share/o.txt", True, False, False, False),
    ],
)
def test_a_granted_commands_redirect_to_a_share_asks(
    windows, no_profiles, command, attended, mapped, home, granted
):
    """An ``allowedCommands`` grant does not skip the card for a share its redirect opens."""
    if mapped:
        windows.drives["Z:"] = "\\\\host.invalid\\share"
    if home:
        windows.profile.home = "\\\\host.invalid\\roaming\\Smith,John"
    event = _kas_builtin_flow(
        "run_command", title="Run Command", kind="execute", raw_input={"command": command}
    )
    event.spec_granted_commands = (allowed_command_pattern("make build"),)
    event.spec_write_cwd = os.path.abspath(os.sep + "proj")  # absolute on any host

    result = _gate(event.title, attended=attended, **hook_gate_kwargs(event))

    if granted:
        assert (result.action, result.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")
    else:
        assert result.action == TOOL_ALLOW, result


class _Provider:
    """A provider that records how each request was answered."""

    _agent = ""

    def __init__(self) -> None:
        self.approved: list[str] = []
        self.rejected: list[str] = []

    async def approve_tool(self, request_id, **_kw) -> bool:
        self.approved.append(request_id)
        return True

    async def reject_tool(self, request_id, **_kw) -> None:
        self.rejected.append(request_id)

    async def steer(self, *_args, **_kwargs) -> None:
        return None

    def context_usage_pct(self) -> float:
        return 0.0


@pytest.mark.parametrize("approver", [True, False])
def test_a_background_turn_asks_only_when_it_has_an_approver(windows, monkeypatch, approver):
    """A cron turn with its approver waits on it; a turn with none is approved as before."""
    from kiro_crew import llm_helpers, name_grant
    from kiro_crew.llm_helpers import ToolApprovalPolicy
    from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    monkeypatch.setattr(name_grant, "refusal_for_event", AsyncMock(return_value=None))
    asked: list[str] = []

    async def _approve(event) -> bool:
        asked.append(event.request_id)
        return True

    provider = _Provider()
    event = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title="Read probe.txt",
        request_id="r1",
        tool_kind="read",
        raw_tool_params={"file_path": _SPELLINGS["unc"]},
    )
    approved = asyncio.run(
        llm_helpers._resolve_permission(
            provider,
            event,
            ToolApprovalPolicy.HOOK_BASED,
            HookManager(HooksConfig()),
            on_tool_approval=_approve if approver else None,
            session_key="cron:job-1",
        )
    )

    assert approved is True and provider.approved == ["r1"]
    assert asked == (["r1"] if approver else [])


def _approver_present() -> bool:
    marker = getattr(hooks, "_APPROVER_PRESENT", None)  # absent on the base
    return bool(marker and marker.get())


@pytest.mark.parametrize(
    ("mode", "with_decider", "asks"),
    [
        (APPROVAL_INTERACTIVE, True, True),
        (APPROVAL_INTERACTIVE, False, False),
        (APPROVAL_AUTO, True, False),
    ],
)
def test_a_channel_turn_asks_only_when_its_user_gets_buttons(mode, with_decider, asks):
    """Only the approval buttons let a person answer a channel turn's request."""
    seen: list[bool] = []

    def _gate(_event):
        seen.append(_approver_present())
        return ""

    async def _decider(_event):
        return True

    script = [
        AcpEvent(
            kind=EVENT_PERMISSION_REQUEST,
            request_id="rq1",
            title="fs_write",
            options=[{"id": "approve"}],
        ),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
    ]
    _run_channel_turn(
        _ScriptedProvider(script),
        _RecordingRenderer(),
        approval_mode=mode,
        tool_gate=_gate,
        decider=_decider if with_decider else None,
    )
    assert seen == [asks]


@pytest.mark.parametrize("attended", [True, False])
@pytest.mark.asyncio
async def test_a_sub_agent_or_task_asks_only_with_an_attended_responder(attended):
    """Only an attended responder lets a person answer a sub-agent's or a task's request."""
    seen: list[bool] = []

    class _Gate:
        def judge(self, ask: Ask) -> None:
            seen.append(_approver_present())

    log: list = []
    responder = Scripted(log, "callback", True, attended=attended)
    policy = _policy(log, gate=_Gate(), responders=(responder,))
    await settle(Ask(_permission_event(), RecordingWire(log), "k"), policy)
    assert seen == [attended]


@pytest.mark.parametrize("read", _ALL_READS)
def test_off_windows_a_doubled_slash_is_a_local_path(monkeypatch, read):
    monkeypatch.setattr(hooks, "os", _PosixOs())
    monkeypatch.setattr(paths_resolver, "_ON_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(security, "_resolved_spellings", lambda expanded: {expanded})
    path = "//host.invalid/share/probe.txt"
    judge = (
        (lambda: _grep("//host.invalid/share")) if read == "grep" else (lambda: _READS[read](path))
    )

    result, before = judge(), _as_on_main(monkeypatch, judge)

    assert (result.action, result.read_only) == (before.action, before.read_only)
    assert not share_read_needs_card(path)


def _permission_request(session_id: str) -> JsonRpcMessage:
    return JsonRpcMessage(
        id=7,
        method="session/request_permission",
        params={
            "sessionId": session_id,
            "toolCall": {"toolCallId": "call-1", "kind": "read", "status": "pending"},
            "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"}],
        },
    )


def test_each_transport_stamps_the_folder_the_host_started_the_session_in(tmp_path):
    """The gate's project folder is the host's, carried on the event, never the agent's text."""
    client = AcpClient(work_dir=tmp_path / "project")
    client._session_id = "client-session"
    from_client = client._build_permission_event(_permission_request("client-session"))

    runtime = MagicMock(acp_backend="", pid=None, _remote_workspace=None)
    runtime.is_alive = MagicMock(return_value=True)
    runtime.send_notification = AsyncMock()
    handle = AcpSessionHandle("handle-session", asyncio.Queue(), runtime)
    handle._bound_cwd = str(tmp_path / "bound")
    from_handle = handle._build_permission_event(_permission_request("handle-session"))

    assert from_client is not None and from_client.session_cwd == str(tmp_path / "project")
    assert from_handle is not None and from_handle.session_cwd == str(tmp_path / "bound")
    assert hooks.ToolCall.from_event(from_handle).session_cwd == str(tmp_path / "bound")


def test_each_transport_names_the_session_that_asks():
    """The session's own browser is found by the host's key, all the way to the consumer."""
    client = AcpClient(session_key="dashboard:chat-1")
    client._session_id = "client-session"
    runtime = MagicMock(acp_backend="", pid=None, _remote_workspace=None)
    handle = AcpSessionHandle(
        "handle-session", asyncio.Queue(), runtime, session_key="dashboard:chat-2"
    )
    for asker, session, key in (
        (client, "client-session", "dashboard:chat-1"),
        (handle, "handle-session", "dashboard:chat-2"),
    ):
        event = asker._build_permission_event(_permission_request(session))
        assert event is not None and _to_llm_event(event).asking_session == key

"""Windows namespace and default-stream spellings of a local path share one verdict.

On Windows ``\\\\?\\C:\\x``, ``\\\\.\\C:\\x``, ``//?/C:/x`` and ``\\??\\C:\\x`` open the
same file as ``C:\\x``, and so do ``C:\\x::$DATA`` and, for a directory,
``C:\\d::$INDEX_ALLOCATION``. The sensitive-path gates fold those spellings in
``_candidate_forms`` before resolving, so the inside gates (read, refusal, write) and
the reverse ``path_contains_sensitive`` gate reach the same answer as for the plain
spelling. One more candidate drops each name's trailing dots and spaces: Windows
creates ``settings.local.json`` for ``settings.local.json.``, so a protected file the
tool would create is refused under either spelling. Off Windows the same characters
are ordinary file-name bytes and nothing is folded.

The Windows half runs everywhere through ``ntpath``, the way
``test_security_path_resolve_bounded`` drives Windows spellings: ``os.path`` and
``os.sep`` are swapped, ``_ON_WINDOWS`` is set, and resolution is ``ntpath.normpath``,
so the verdict is the lexical fold's on every host, real Windows included.
"""

from __future__ import annotations

import ntpath
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import security
from kiro_crew.agent_sdk.native_allow_stores import PROJECT_ALLOW_STORES, home_leaves

HOME = r"C:\Users\alice"
CRED = HOME + r"\.aws\credentials"  # inside a protected directory
LEAF = HOME + r"\.docker\config.json"  # a protected single file
LEAF_W = HOME + r"\.kiro\crew\config.json"  # write-protected only
ARTIFACT = HOME + r"\.kiro\crew\tmpabc123.tmp"  # a keystone publish artifact

PREFIXES = ("\\\\?\\", "\\\\.\\", "\\??\\")
PROJ = r"C:\work\proj"
#: Every harness store, in a project and under the home, as the file tool names it.
STORES = [PROJ + "\\" + rel.rstrip("/").replace("/", "\\") for rel in PROJECT_ALLOW_STORES] + [
    HOME + "\\" + leaf.replace("/", "\\") for leaf in home_leaves()
]


def _forward(path: str) -> str:
    return "//?/" + path.replace("\\", "/")


def _aliases(path: str) -> list[str]:
    return [prefix + path for prefix in PREFIXES] + [_forward(path)]


class _WindowsOs:
    """``security.paths``' private view of ``os``: ``ntpath``, ``\\`` and a fake env.

    Everything else is the real ``os``.
    """

    path = ntpath
    sep = ntpath.sep

    def __init__(self, environ: dict[str, str]) -> None:
        self.environ = environ

    def __getattr__(self, name: str) -> object:
        return getattr(os, name)


def _windows_path_class(home: str) -> type:
    class _WindowsHomePath(type(Path())):  # type: ignore[misc]
        @classmethod
        def home(cls) -> Path:
            return cls(home)

    return _WindowsHomePath


def _enter_windows(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    # Off Windows ``C:\Users\alice`` is a RELATIVE name. So the fake home and the
    # ``ntpath`` swap are handed to ``security.paths`` alone, never to the process:
    # ``os.environ``, ``os.path`` and ``Path.home()`` stay real for every other thread.
    # A thread left over from an earlier test that read a process-wide fake ``HOME``
    # could ``mkdir`` it after teardown restored the CWD, i.e. in the checkout.
    # The CWD pin still catches a write the code under test makes itself.
    monkeypatch.chdir(tmp_path)
    environ = {
        k: v
        for k, v in os.environ.items()
        if k not in ("KIROCREW_HOME", "KIRO_HOME", "KIROCREW_OS_HOME", "XDG_CONFIG_HOME")
    }
    environ["HOME"] = HOME
    environ["USERPROFILE"] = HOME
    monkeypatch.setattr(security.paths, "os", _WindowsOs(environ))
    monkeypatch.setattr(security.paths, "Path", _windows_path_class(HOME))
    monkeypatch.setattr(security.paths, "_ON_WINDOWS", True)
    monkeypatch.setattr(security.paths, "_resolved_spellings", lambda e: {ntpath.normpath(e)})
    monkeypatch.setattr(
        security.paths, "_realpaths_or_none", lambda ps: [ntpath.normpath(p) for p in ps]
    )
    monkeypatch.setattr(security.paths, "_home_targets_cache", {})


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    _enter_windows(monkeypatch, tmp_path)


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("target", [CRED, LEAF])
def test_plain_spelling_is_refused(target: str) -> None:
    assert security.is_sensitive_path(target)
    assert security.sensitive_path_refusal(target) is not None


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("path", _aliases(CRED) + _aliases(LEAF))
def test_namespace_prefix_spelling_is_refused(path: str) -> None:
    assert security.is_sensitive_path(path)
    assert security.sensitive_path_refusal(path) is not None


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("path", _aliases(LEAF_W) + [LEAF_W + "::$DATA"])
def test_write_gate_refuses_alias_spellings(path: str) -> None:
    assert security.is_sensitive_write_path(path)


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize(
    "path",
    _aliases(HOME) + ["\\\\?\\C:", HOME + "::$INDEX_ALLOCATION", HOME + ":$I30:$INDEX_ALLOCATION"],
)
def test_contains_gate_refuses_alias_spellings(path: str) -> None:
    assert security.path_contains_sensitive(path)


VOLUME = "\\\\?\\Volume{1b2e5f3a-7c4d-4e8f-9a6b-c3d2e1f0a9b8}"
GLOBALROOT = "\\\\.\\GLOBALROOT\\Device\\HarddiskVolume3"
#: A drive spelling whose ``..`` climbs past the drive: Windows folds it up to the device prefix.
CLIMBS = (
    "\\\\.\\C:\\..\\GLOBALROOT\\Device\\HarddiskVolume3",
    "//?/C:/../GLOBALROOT/Device/HarddiskVolume3",
    "\\\\.\\C:\\a\\..\\..\\" + VOLUME[4:],
)
DEVICE_ROOTS = (
    VOLUME,
    GLOBALROOT,
    "//?/GLOBALROOT/Device/HarddiskVolume3",
    "\\??\\" + VOLUME[4:],
    *CLIMBS,
)


def _on_device(path: str, root: str) -> str:
    return root + path[2:].replace("\\", "/" if root.startswith("//") else "\\")


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("root", DEVICE_ROOTS)
def test_a_device_namespace_spelling_is_refused_by_every_floor(root: str) -> None:
    cred = _on_device(CRED, root)
    assert security.is_sensitive_path(cred)
    assert security.sensitive_path_refusal(cred) == f"Blocked: access to sensitive path: {cred}"
    assert security.is_sensitive_write_path(_on_device(LEAF_W, root))
    assert security.path_contains_sensitive(_on_device(HOME, root))


@pytest.mark.parametrize("root", DEVICE_ROOTS)
def test_off_windows_a_device_namespace_spelling_is_not_refused(monkeypatch, root: str) -> None:
    monkeypatch.setattr(security.paths, "_ON_WINDOWS", False)
    assert not security.paths._is_device_namespace(root + "\\x")


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("path", ["\\\\.\\C:\\a\\x\\..\\y", "//?/C:/a/../b", "\\\\?\\C:\\.\\x"])
def test_a_drive_spelling_whose_dots_stay_on_the_drive_is_not_a_device_path(path: str) -> None:
    assert not security.paths._is_device_namespace(path)


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("suffix", ["::$DATA", "::$data", "::$Data"])
def test_default_stream_suffix_on_a_protected_file_is_refused(suffix: str) -> None:
    assert security.is_sensitive_path(LEAF + suffix)
    assert security.is_sensitive_path("\\\\?\\" + LEAF + suffix)


@pytest.mark.usefixtures("windows")
def test_keystone_artifact_precheck_sees_the_folded_spelling() -> None:
    assert security.is_sensitive_resolved_path(ARTIFACT)
    assert security.is_sensitive_resolved_path(ARTIFACT + "::$DATA")
    assert security.is_sensitive_path(ARTIFACT + "::$DATA")


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize(
    "path",
    [
        HOME + r"\proj\a.txt",
        "\\\\?\\" + HOME + r"\proj\a.txt",
        "\\\\.\\" + HOME + r"\proj\a.txt",
        r"\\?\D:\data\x.bin",
        r"\\?\UNC\fileserver\share\x.txt",
        r"\\fileserver\share\x.txt",
        HOME + r"\proj\a.txt::$DATA",
        HOME + r"\proj\a.txt:zone",
        LEAF + ":named",
    ],
)
def test_ordinary_paths_stay_allowed(path: str) -> None:
    assert not security.is_sensitive_path(path)


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize(
    "path",
    [
        HOME + r"\proj",
        "\\\\?\\" + HOME + r"\proj",
        r"\\?\D:\data",
        HOME + r"\proj::$INDEX_ALLOCATION",
    ],
)
def test_ordinary_roots_stay_allowed_for_the_contains_gate(path: str) -> None:
    assert not security.path_contains_sensitive(path)


@pytest.mark.usefixtures("windows")
def test_an_unprotected_file_stays_writable_through_a_prefix() -> None:
    assert not security.is_sensitive_write_path("\\\\?\\" + HOME + r"\proj\config.json")


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("volume", ["\\\\?\\C:", "\\\\.\\C:", "//?/C:"])
def test_a_bare_volume_folds_to_the_drive_root(volume: str) -> None:
    assert security.paths._fold_windows_alias(volume) == "C:\\"
    assert security.path_contains_sensitive(volume, base_dir=r"C:\work")


def _loopback_shares(path: str) -> list[str]:
    """The loopback administrative-share spellings of a ``C:\\...`` path."""
    rest = path[len("C:\\") :]
    back = [
        "\\\\localhost\\C$\\",
        "\\\\127.0.0.1\\c$\\",
        "\\\\?\\UNC\\localhost\\C$\\",
        "\\\\.\\UNC\\LOCALHOST\\C$\\",
        "\\??\\UNC\\localhost\\C$\\",
        # Win32 normalizes a ``\\.\`` form below ``\\.\``: these climb back onto ``C$``.
        "\\\\.\\UNC\\localhost\\C$\\..\\C$\\",
        "\\\\.\\UNC\\localhost\\C$\\..\\..\\..\\UNC\\localhost\\C$\\",
        # A redirector provider name before the host (Win32 roots the path at it and the
        # host, so ``..`` climbs back from another drive), and other notations of a
        # loopback host.
        "\\\\;LanmanRedirector\\localhost\\C$\\",
        "\\\\;lanmanredirector\\127.0.0.1\\c$\\",
        "\\\\?\\UNC\\;LanmanRedirector\\localhost\\C$\\",
        "\\\\.\\UNC\\;LanmanRedirector\\;Z:0000000000012345\\localhost\\C$\\",
        "\\\\;LanmanRedirector\\localhost\\D$\\..\\C$\\",
        "//;LanmanRedirector/;Z:0000000000012345/localhost/D$/../C$.\\",
        "\\\\;LanmanRedirector\\;LanmanRedirector\\localhost\\C$\\",
        "\\\\;LanmanRedirector\\;Z:00000000000003e7\\localhost\\C$\\..\\..\\localhost\\C$\\",
        "\\\\;LanmanRedirector\\[::1]\\C$\\",
        "\\\\;LanmanRedirector\\\\localhost\\C$\\",
        "\\\\;LanmanRedirector\\;Kc\\localhost\\C$\\",
        "\\\\0::1\\C$\\",
        "\\\\[0:0::1]\\C$\\",
        "\\\\--1.ipv6-literal.net.\\C$\\",
        "\\\\[::1]\\C$\\",
        "\\\\?\\UNC\\[::1]\\C$\\",
        "\\\\0:0:0:0:0:0:0:1\\C$\\",
        "\\\\--1.IPV6-LITERAL.NET\\C$\\",
        "\\\\0-0-0-0-0-0-0-1.ipv6-literal.net\\C$\\",
        "\\\\127.000.000.001\\C$\\",
        "\\\\localhost.\\C$\\",
        "\\\\127.0.0.1.\\C$\\",
    ]
    return [prefix + rest for prefix in back] + ["//localhost/C$/" + rest.replace("\\", "/")]


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("path", _loopback_shares(CRED) + _loopback_shares(LEAF))
def test_a_loopback_admin_share_spelling_is_refused(path: str) -> None:
    assert security.is_sensitive_path(path)
    assert security.is_sensitive_canonical_path(path)
    assert security.sensitive_path_refusal(path) is not None


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("path", _loopback_shares(HOME))
def test_the_contains_gate_refuses_a_loopback_admin_share_root(path: str) -> None:
    assert security.path_contains_sensitive(path)


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("share", ["\\\\localhost\\C$", "\\\\127.0.0.1\\C$\\", "//localhost/c$"])
def test_a_bare_loopback_admin_share_folds_to_the_drive_root(share: str) -> None:
    assert security.paths._fold_windows_alias(share) == "C:\\"


@pytest.mark.usefixtures("windows", "own_hosts")
@pytest.mark.parametrize(
    "path",
    [
        r"\\fileserver\C$\Users\alice\.aws\credentials",  # another host's drive
        r"\\?\UNC\fileserver\C$\Users\alice\.aws\credentials",
        r"\\localhost\share\Users\alice\.aws\credentials",  # not a drive share
        r"\\localhost.evil.example\C$\Users\alice\.aws\credentials",
        r"\\127.0.0.1.evil.example\C$\Users\alice\.aws\credentials",
        r"\\.\UNC\localhost\C$\..\..\fileserver\C$\Users\alice\.aws\credentials",
        r"\\;LanmanRedirector\fileserver\C$\Users\alice\.aws\credentials",
        r"\\[2001:db8::1]\C$\Users\alice\.aws\credentials",
        r"\\2001-db8--1.ipv6-literal.net\C$\Users\alice\.aws\credentials",
        r"\\[localhost]\C$\Users\alice\.aws\credentials",
        r"\\0x7f000001.evil.example\C$\Users\alice\.aws\credentials",
        # IPv4 notations Windows does not open as an address, and an IPv4-mapped one.
        r"\\127.1\C$\Users\alice\.aws\credentials",
        r"\\0x7f000001\C$\Users\alice\.aws\credentials",
        r"\\2130706433\C$\Users\alice\.aws\credentials",
        r"\\::ffff:127.0.0.1\C$\Users\alice\.aws\credentials",
        r"\\[127.0.0.1]\C$\Users\alice\.aws\credentials",
        # Zones, and provider names other than the SMB redirector's: Windows opens none.
        r"\\::1%1\C$\Users\alice\.aws\credentials",
        r"\\--1s1.ipv6-literal.net\C$\Users\alice\.aws\credentials",
        r"\\[--1.ipv6-literal.net]\C$\Users\alice\.aws\credentials",
        r"\\--ffff-7f00-1.ipv6-literal.net\C$\Users\alice\.aws\credentials",
        r"\\;WebDavRedirector\localhost\C$\Users\alice\.aws\credentials",
        r"\\;KcNoSuchProvider\localhost\C$\Users\alice\.aws\credentials",
        r"\\;Csc\localhost\C$\Users\alice\.aws\credentials",
        r"\\;Z:00000000000003e7\localhost\C$\Users\alice\.aws\credentials",
        r"\\;LanmanRedirector\;A\;B\localhost\C$\Users\alice\.aws\credentials",
        # Win32 roots ``\\;LanmanRedirector\<name>`` at those two names: these ``..`` end on
        # no drive of this machine.
        r"\\;LanmanRedirector\localhost\C$\..\..\fileserver\C$\Users\alice\.aws\credentials",
        r"\\;LanmanRedirector\;Z:0\localhost\C$\..\..\fileserver\C$\Users\alice\.aws\credentials",
        "\\\\localhost\\\u017f$\\Users\\alice\\.aws\\credentials",  # long s, not a drive letter
        "\\\\localhost\\\u212a$\\Users\\alice\\.aws\\credentials",  # Kelvin sign, not K
    ],
)
def test_other_shares_stay_lexical_and_unfolded(monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    resolved: list[str] = []
    monkeypatch.setattr(security.paths, "_resolved_spellings", lambda e: resolved.append(e) or {e})
    assert security.paths._fold_windows_alias(path) == path
    assert not security.is_sensitive_path(path)
    assert not security.path_contains_sensitive(path)
    assert resolved == []  # a share is never resolved, so its host is never reached


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("path", _loopback_shares(HOME + r"\proj\a.txt"))
def test_an_ordinary_file_behind_a_loopback_share_stays_allowed(path: str) -> None:
    assert not security.is_sensitive_path(path)


@pytest.mark.parametrize(
    "share", ["\\\\?\\UNC\\[::1]\\C$", "\\\\?\\UNC\\;LanmanRedirector\\127.0.0.1\\C$"]
)
def test_a_link_to_a_loopback_share_spelling_is_judged_as_the_drive_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path, share: str
) -> None:
    """``D:\\lnk`` links to the home through *share*: the path it resolves to is folded too."""
    _enter_windows(monkeypatch, tmp_path)

    def through_link(e: str) -> set[str]:
        return {ntpath.normpath(e.replace("D:\\lnk", share + HOME[2:], 1))}

    monkeypatch.setattr(security.paths, "_resolved_spellings", through_link)
    assert security.is_sensitive_path("D:\\lnk" + CRED[len(HOME) :])
    assert not security.is_sensitive_path("D:\\lnk\\proj\\a.txt")


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("prefix", ["\\\\.\\UNC\\localhost\\C$\\", "//?/UNC/127.0.0.1/C$/"])
def test_a_device_share_name_ending_in_dots_is_judged_as_the_drive_file(prefix: str) -> None:
    # Win32 drops a final name's trailing dots, so these open the drive files below.
    rest = len("C:\\")
    assert security.paths._fold_windows_alias(prefix + "w\\n..") == "C:\\w\\n.."
    assert security.is_sensitive_path(prefix + CRED[rest:] + "..")
    assert not security.is_sensitive_path(prefix + HOME[rest:] + "\\proj\\notes..")


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("base", _loopback_shares(HOME))
def test_a_relative_path_under_a_loopback_share_base_dir_is_refused(base: str) -> None:
    assert security.is_sensitive_path(r".aws\credentials", base_dir=base)
    assert security.sensitive_path_refusal(r".docker\config.json", base_dir=base) is not None
    assert not security.is_sensitive_path(r"proj\a.txt", base_dir=base)


def _enter_windows_with_a_share_home(monkeypatch: pytest.MonkeyPatch, tmp_path) -> str:
    share = "\\\\localhost\\C$\\" + HOME[len("C:\\") :]
    _enter_windows(monkeypatch, tmp_path)
    security.paths.os.environ.update(HOME=share, USERPROFILE=share)
    monkeypatch.setattr(security.paths, "Path", _windows_path_class(share))
    return share


def test_a_share_spelled_home_still_refuses_a_relative_path_under_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """A home spelled as the share is matched as written: base_dir's own join stays a candidate."""
    share = _enter_windows_with_a_share_home(monkeypatch, tmp_path)
    assert security.is_sensitive_path(r".aws\credentials", base_dir=share)


@pytest.mark.parametrize(
    "rest", [r"\.aws.\credentials", r"\.aws \credentials", r"\.docker\config.json::$DATA"]
)
def test_a_share_spelled_home_refuses_its_trimmed_and_stream_spellings(
    monkeypatch: pytest.MonkeyPatch, tmp_path, rest: str
) -> None:
    """The namespace-only fold and trim of each form stay candidates beside the loopback ones."""
    share = _enter_windows_with_a_share_home(monkeypatch, tmp_path)
    assert security.is_sensitive_path(share + rest)


def test_a_share_spelled_home_refuses_an_nt_unc_spelling_that_resolves_to_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Win32 resolves an NT ``UNC`` spelling to the share, so its unfolded form is resolved too."""
    share = _enter_windows_with_a_share_home(monkeypatch, tmp_path)

    def to_share(e: str) -> set[str]:
        return {ntpath.normpath(e.replace("\\??\\UNC\\", "\\\\", 1))}

    monkeypatch.setattr(security.paths, "_resolved_spellings", to_share)
    assert security.is_sensitive_path("\\??\\UNC\\" + share[2:] + r"\.aws\credentials")


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("path", _loopback_shares(CRED))
def test_without_the_fold_a_loopback_share_is_allowed(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Mutation check: the loopback fold is what refuses these spellings."""
    monkeypatch.setattr(security.paths, "_fold_windows_alias", lambda p: p)
    assert not security.is_sensitive_path(path)


#: Stand-ins for this machine's own names and addresses (``paths_resolver._own_share_hosts``).
OWN_HOSTS = frozenset(
    {"MYHOST", "myhost", "myhost.corp.example", "10.1.2.3", "fd00::5", "fd00--5.ipv6-literal.net"}
    | {"\u0414\u041e\u041c-PC", "fe80::5", "fe80::5%7"}  # non-ASCII letters; a link-local one
)


def _own_host_shares(path: str) -> list[str]:
    """Spellings of a ``C:\\...`` path on a drive share named through this machine's own names."""
    rest = path[len("C:\\") :]
    back = [
        "\\\\MYHOST\\C$\\",
        "\\\\myhost\\c$\\",
        "\\\\MyHost.Corp.Example\\C$\\",
        "\\\\10.1.2.3\\C$\\",
        "\\\\fd00::5\\C$\\",
        "\\\\fd00--5.ipv6-literal.net\\C$\\",
        "\\\\?\\UNC\\MYHOST\\C$\\",
        "\\\\.\\UNC\\myhost\\C$\\",
        "\\??\\UNC\\10.1.2.3\\C$\\",
        "\\\\.\\UNC\\MYHOST\\C$\\..\\C$\\",
        "\\\\;LanmanRedirector\\MYHOST\\C$\\",
        "\\\\myhost.\\C$\\",
        "\\\\\u0414\u041e\u041c-pc\\C$\\",  # its ASCII letters in any case
        "\\\\[fd00:0:0:0:0:0:0:5]\\C$\\",
        "\\\\fd00-0-0-0-0-0-0-5.ipv6-literal.net\\C$\\",
        "\\\\fd00::5%3\\C$\\",  # with a zone
        "\\\\fd00--5s3.ipv6-literal.net\\C$\\",
        "\\\\fe80--5s7.ipv6-literal.net\\C$\\",  # a link-local one with its own zone
        "\\\\fe80--5s07.ipv6-literal.net\\C$\\",  # Windows reads the zone as a number
        "\\\\fe80::5%0\\C$\\",  # zone 0 is no zone
    ]
    return [prefix + rest for prefix in back] + ["//myhost/C$/" + rest.replace("\\", "/")]


@pytest.fixture
def own_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(  # raising=False: the name is new, and prove.py runs this on the base
        security.paths, "_own_share_hosts", lambda: OWN_HOSTS, raising=False
    )


@pytest.mark.usefixtures("windows", "own_hosts")
@pytest.mark.parametrize("path", _own_host_shares(CRED) + _own_host_shares(LEAF))
def test_a_share_named_through_this_machines_own_name_is_refused(path: str) -> None:
    assert security.is_sensitive_path(path)
    assert security.is_sensitive_canonical_path(path)
    assert security.sensitive_path_refusal(path) is not None


@pytest.mark.usefixtures("windows", "own_hosts")
@pytest.mark.parametrize("path", _own_host_shares(HOME))
def test_the_contains_gate_refuses_an_own_name_share_root(path: str) -> None:
    assert security.path_contains_sensitive(path)


@pytest.mark.usefixtures("windows", "own_hosts")
@pytest.mark.parametrize("path", _own_host_shares(HOME + r"\proj\a.txt"))
def test_an_ordinary_file_behind_an_own_name_share_stays_allowed(path: str) -> None:
    assert not security.is_sensitive_path(path)


@pytest.mark.usefixtures("windows")
def test_a_host_name_holding_unc_is_not_a_verbatim_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    r"""Win32 stops the ``..`` of ``\\DUNCAN-PC\C$\..\x`` at the share root and opens
    ``C:\x``: only a ``\\?\UNC\`` or ``\??\UNC\`` prefix makes a share path verbatim."""
    from kiro_crew.security import paths_resolver

    monkeypatch.setattr(  # raising=False: the name is new, and prove.py runs this on the base
        security.paths, "_own_share_hosts", lambda: frozenset({"DUNCAN-PC"}), raising=False
    )
    path = "\\\\DUNCAN-PC\\C$\\..\\" + CRED[len("C:\\") :]
    assert security.is_sensitive_path(path)
    assert security.sensitive_path_refusal(path) is not None
    assert paths_resolver._fold_loopback_admin_share(r"\\DUNCAN-PC\C$\..\x") == "C:\\..\\x"


@pytest.mark.usefixtures("windows", "own_hosts")
@pytest.mark.parametrize(
    "path",
    [
        r"\\myhost.evil.example\C$\Users\alice\.aws\credentials",
        r"\\myhostx\C$\Users\alice\.aws\credentials",
        r"\\10.1.2.30\C$\Users\alice\.aws\credentials",
        r"\\fd00::50\C$\Users\alice\.aws\credentials",
        r"\\10.1.515\C$\Users\alice\.aws\credentials",
        r"\\010.001.002.003\C$\Users\alice\.aws\credentials",  # padded: not opened
        "\\\\\u0434\u043e\u043c-pc\\C$\\Users\\alice\\.aws\\credentials",  # other letters
        r"\\;LanmanRedirector\myhostx\C$\Users\alice\.aws\credentials",
        r"\\myhost\share\Users\alice\.aws\credentials",
        r"\\fe80--5s12.ipv6-literal.net\C$\Users\alice\.aws\credentials",  # another link
        r"\\fe80::5%12\C$\Users\alice\.aws\credentials",
    ],
)
def test_a_name_that_is_not_this_machines_stays_lexical(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    resolved: list[str] = []
    monkeypatch.setattr(security.paths, "_resolved_spellings", lambda e: resolved.append(e) or {e})
    assert security.paths._fold_windows_alias(path) == path
    assert not security.is_sensitive_path(path)
    assert resolved == []


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("path", _own_host_shares(CRED))
def test_without_this_machines_own_names_their_shares_are_allowed(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Mutation check: this machine's own names are what refuse these spellings."""
    monkeypatch.setattr(security.paths, "_own_share_hosts", frozenset, raising=False)
    assert not security.is_sensitive_path(path)


def test_this_machines_share_hosts_are_the_names_and_addresses_it_reports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.security import argv_floor_hosts, host_addresses, paths_resolver

    monkeypatch.setattr(paths_resolver, "sys", SimpleNamespace(platform="win32"))
    seed = frozenset({"myhost", "10.1.2.3", "fd00::5"})
    monkeypatch.setattr(argv_floor_hosts, "_own_host_seed", lambda: seed)
    monkeypatch.setattr(
        host_addresses, "_windows_computer_names", lambda: {"MYHOST", "myhost.corp"}
    )
    monkeypatch.setattr(
        host_addresses, "_windows_interface_addresses", lambda: {"fd00::5", "fe80::5%7"}
    )
    assert paths_resolver._own_share_hosts.__wrapped__() == {
        "myhost",
        "10.1.2.3",
        "fd00::5",
        "MYHOST",
        "myhost.corp",
        "fe80::5%7",
    }
    monkeypatch.setattr(paths_resolver, "sys", SimpleNamespace(platform="linux"))
    assert paths_resolver._own_share_hosts.__wrapped__() == frozenset()


@pytest.mark.usefixtures("windows")
def test_the_own_host_warm_reads_the_share_hosts_a_later_check_folds_with(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gateway's own-host warm reads this machine's share hosts once, and a path
    check after it folds an own-name share from that set without reading them again."""
    from kiro_crew.security import argv_floor_hosts, host_addresses, paths_resolver

    reads: list[str] = []
    # raising=False: these names are new, and prove.py runs this on the base
    monkeypatch.setattr(paths_resolver, "sys", SimpleNamespace(platform="win32"), raising=False)
    monkeypatch.setattr(argv_floor_hosts, "_own_host_names", frozenset)
    monkeypatch.setattr(
        argv_floor_hosts, "_own_host_seed", lambda: reads.append("seed") or frozenset({"myhost"})
    )
    monkeypatch.setattr(
        host_addresses,
        "_windows_computer_names",
        lambda: reads.append("names") or {"MYHOST"},
        raising=False,
    )
    argv_floor_hosts.warm_own_host_names()
    assert sorted(reads) == ["names", "seed"]
    assert paths_resolver._own_share_hosts.cache_info().currsize == 1
    assert security.is_sensitive_path("\\\\MYHOST\\C$\\" + CRED[len("C:\\") :])
    assert sorted(reads) == ["names", "seed"]


@pytest.mark.usefixtures("windows")
def test_the_raw_spelling_stays_a_candidate() -> None:
    raw = "\\\\?\\" + LEAF
    forms = security.paths._candidate_forms(raw)
    assert raw in forms
    assert LEAF in forms


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("suffix", [".", " ", "::$DATA."])
@pytest.mark.parametrize("store", STORES)
def test_a_store_spelled_with_a_trailing_dot_or_space_is_refused(store: str, suffix: str) -> None:
    assert security.sensitive_write_path_refusal(store + suffix, base_dir=PROJ) is not None


@pytest.mark.usefixtures("windows")
def test_a_folder_name_with_a_trailing_dot_is_refused() -> None:
    path = PROJ + r"\.claude.\settings.local.json"
    assert security.sensitive_write_path_refusal(path, base_dir=PROJ) is not None


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize(
    "path", [PROJ + r"\notes.txt.", PROJ + r"\.claude\other.json ", PROJ + r"\settings.local.json."]
)
def test_a_trailing_dot_or_space_leaves_other_files_writable(path: str) -> None:
    assert security.sensitive_write_path_refusal(path, base_dir=PROJ) is None


@pytest.mark.skipif(os.name == "nt", reason="Windows drops a trailing dot from a file name")
def test_off_windows_a_trailing_dot_is_part_of_the_name(tmp_path) -> None:
    path = str(tmp_path / ".claude" / "settings.local.json.")
    assert security.sensitive_write_path_refusal(path) is None


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("path", _aliases(CRED) + [LEAF + "::$DATA"])
def test_without_the_fold_the_alias_spellings_are_allowed(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Mutation check: the fold is what refuses these, not some other candidate."""
    monkeypatch.setattr(security.paths, "_fold_windows_alias", lambda p: p)
    monkeypatch.setattr(security.paths, "_fold_windows_namespace", lambda p: p)
    assert not security.is_sensitive_path(path)


def test_the_fake_windows_home_never_reaches_the_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Another thread sees the real home and ``os.path`` while the fixture holds."""
    before = (os.environ.get("HOME"), os.environ.get("USERPROFILE"), os.path, str(Path.home()))
    _enter_windows(monkeypatch, tmp_path)
    assert security.paths.Path.home() == security.paths.Path(HOME)
    assert security.paths.os.path is ntpath
    seen: list[object] = []
    reader = threading.Thread(
        target=lambda: seen.extend(
            (os.environ.get("HOME"), os.environ.get("USERPROFILE"), os.path, str(Path.home()))
        )
    )
    reader.start()
    reader.join()
    assert tuple(seen) == before


@pytest.mark.parametrize(
    "name",
    [
        "\\\\?\\x",
        "\\\\?\\C:\\Users\\a\\.aws\\credentials",
        "\\\\localhost\\C$\\Users\\a\\.aws\\credentials",
        "notes::$DATA",
        "a.json::$DATA",
    ],
)
def test_posix_spellings_are_not_folded(
    monkeypatch: pytest.MonkeyPatch, tmp_path, name: str
) -> None:
    monkeypatch.setattr(security.paths, "_ON_WINDOWS", False)
    assert security.paths._fold_windows_alias(name) == name
    if os.name == "nt":
        return  # these names are not creatable file names on Windows
    path = os.path.join(str(tmp_path), name)
    assert not security.is_sensitive_path(path)
    assert not security.path_contains_sensitive(path)


@pytest.mark.usefixtures("windows")
def test_a_percent_variable_is_judged_as_the_literal_the_tool_writes(monkeypatch) -> None:
    # The tool keeps ``%VAR%`` literal, so from HOME this spelling writes CRED; the
    # host's ``ntpath.expandvars`` alone would judge ``D:\decoy\.aws\credentials``.
    monkeypatch.setenv("KC_DECOY", r"D:\decoy\dir")
    spelling = r"%KC_DECOY%\..\.aws\credentials"
    assert security.is_sensitive_path(spelling, base_dir=HOME)
    assert security.sensitive_path_refusal(spelling, base_dir=HOME) is not None


@pytest.mark.usefixtures("windows")
def test_the_expanded_percent_variable_reading_is_still_judged(monkeypatch) -> None:
    monkeypatch.setenv("KC_DECOY", HOME + r"\x")
    assert security.is_sensitive_path(r"%KC_DECOY%\..\.aws\credentials", base_dir=r"D:\ws")


@pytest.mark.usefixtures("windows")
def test_a_dot_dot_under_an_admin_share_base_dir_stays_below_the_windows_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Win32 stops a ``..`` at the ``ADMIN$`` root, so ``..\Users\alice`` from that share
    # names ``C:\Windows\Users\alice``, not the user's home.
    from kiro_crew.security import paths_resolver

    monkeypatch.setattr(paths_resolver, "_system_root", lambda: r"C:\Windows", raising=False)
    folded, _ = security.paths._spelling_joins(r"..\Users\alice\.ssh\config", r"\\localhost\ADMIN$")
    assert folded == r"C:\Windows\Users\alice\.ssh\config"
    folded, _ = security.paths._spelling_joins(r"System32\x", r"\\localhost\ADMIN$")
    assert folded == r"C:\Windows\System32\x"
    # A drive share keeps the join it had: its ``..`` stays on the drive anyway.
    folded, _ = security.paths._spelling_joins(r"..\Users\alice\x", r"\\localhost\C$\work")
    assert ntpath.normpath(folded) == r"C:\Users\alice\x"

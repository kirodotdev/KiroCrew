"""A named-stream spelling of a protected file gets the protected file's verdict.

On Windows ``C:\\d\\f:s`` (and ``C:\\d\\f:s:$DATA``) opens a stream of ``C:\\d\\f`` and
creates ``f`` when it is absent, so the read and write gates refuse it whenever they
refuse ``f``. A stream of an ordinary file stays allowed, the default-stream spelling
``::$DATA`` keeps its verdict, a drive ``C:`` is never read as a stream, and off Windows
``:`` is an ordinary name byte.

The Windows half runs on every host through ``ntpath``, as
``test_sensitive_path_windows_aliases`` does it.
"""

from __future__ import annotations

import ntpath
import os
from pathlib import Path

import pytest

from kiro_crew import security

HOME = r"C:\Users\alice"
PROJ = r"C:\work\proj"
LEAF = HOME + r"\.docker\config.json"  # a read+write protected file
LEAF_W = HOME + r"\.kiro\crew\config.json"  # write-protected only
HOME_MCP = HOME + r"\.kiro\settings\mcp.json"  # kiro-cli's global MCP registry


class _WindowsOs:
    """``security.paths``' private view of ``os``: ``ntpath``, ``\\`` and a fake env."""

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


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    # The fake home and the ``ntpath`` swap go to ``security.paths`` alone, never to
    # the process, so no other thread sees a relative ``C:\Users\alice`` as its home.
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


# ── the stream spelling of a protected file is refused ──


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("suffix", [":evil", ":evil:$DATA", ":Evil:$data"])
def test_home_mcp_registry_stream_is_write_refused(suffix: str) -> None:
    rel = r".kiro\settings\mcp.json" + suffix
    assert security.sensitive_write_path_refusal(rel, base_dir=HOME) is not None
    assert security.is_sensitive_write_path(HOME_MCP + suffix)


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("suffix", ["", ":evil", ":evil:$DATA"])
def test_project_mcp_file_stream_is_write_refused(suffix: str) -> None:
    rel = r".kiro\settings\mcp.json" + suffix
    assert security.sensitive_write_path_refusal(rel, base_dir=PROJ) is not None


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("suffix", [":evil", ":evil:$DATA"])
def test_write_protected_leaf_stream_is_write_refused(suffix: str) -> None:
    assert security.sensitive_write_path_refusal(LEAF_W + suffix) is not None
    assert security.is_sensitive_write_path(LEAF_W + suffix)


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("suffix", [":evil", ":evil:$DATA"])
def test_protected_leaf_stream_is_read_and_write_refused(suffix: str) -> None:
    assert security.sensitive_path_refusal(LEAF + suffix) is not None
    assert security.is_sensitive_path(LEAF + suffix)
    assert security.is_sensitive_write_path(LEAF + suffix)


# ── normal use keeps its verdict ──


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize(
    "path",
    [
        PROJ + r"\notes.txt",
        PROJ + r"\report.txt:Zone.Identifier",
        PROJ + r"\report.txt:Zone.Identifier:$DATA",
        PROJ + r"\notes.txt::$DATA",
        "notes.txt",
        "report.txt:Zone.Identifier",
        "C:notes.txt",
        r"\\?\C:\work\proj\notes.txt",
    ],
)
def test_ordinary_file_and_its_streams_stay_allowed(path: str) -> None:
    assert security.sensitive_write_path_refusal(path, base_dir=PROJ) is None
    assert security.sensitive_path_refusal(path, base_dir=PROJ) is None


@pytest.mark.usefixtures("windows")
def test_default_stream_spelling_keeps_its_verdict() -> None:
    assert security.is_sensitive_write_path(LEAF_W + "::$DATA")
    assert security.is_sensitive_path(LEAF + "::$DATA")
    assert security.sensitive_write_path_refusal(PROJ + r"\a.txt::$DATA") is None


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize("path", [LEAF_W, "\\\\?\\" + LEAF_W, "//?/" + LEAF_W.replace("\\", "/")])
def test_drive_is_not_read_as_a_stream(path: str) -> None:
    # The ``C:`` after a drive or namespace prefix is the drive, not a stream: a protected
    # file stays refused and an ordinary one stays allowed under every drive spelling.
    assert security.is_sensitive_write_path(path)
    ordinary = path.replace(r".kiro\crew\config.json", "notes.txt").replace(
        ".kiro/crew/config.json", "notes.txt"
    )
    assert ordinary != path
    assert security.sensitive_write_path_refusal(ordinary) is None


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize(
    "path",
    [
        LEAF_W + ":s",
        "\\\\?\\" + LEAF_W + ":s",
        "//?/" + LEAF_W.replace("\\", "/") + ":s:$DATA",
    ],
)
def test_stream_under_a_drive_prefix_is_refused(path: str) -> None:
    assert security.is_sensitive_write_path(path)


def test_colon_is_an_ordinary_name_byte_off_windows(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(security.paths, "_ON_WINDOWS", False)
    path = str(tmp_path / "a:b.txt")
    assert security.sensitive_write_path_refusal(path) is None
    assert security.sensitive_path_refusal(path) is None

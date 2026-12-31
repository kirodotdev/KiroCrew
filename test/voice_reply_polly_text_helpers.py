"""Stand-ins and fixtures shared by the ``test_voice_reply_polly_text*.py`` modules.

``_folders_above_the_run_s_own_temp_roots`` is autouse, so each of those modules
imports it by name. The other names make a POSIX host for the module under test,
give it a temp folder, break a step of the text file's making, or record what it
writes and closes.
"""

from __future__ import annotations

import builtins
import os
import stat
import tempfile
import types

import pytest

from kiro_crew import voice_reply_polly_text

_MOD = "kiro_crew.voice_reply_polly_text"
_SSML = '<speak><prosody rate="100%">He said "ready &amp; waiting | 50% ^ up.</prosody></speak>'


def _read_file_arg(args: list[str]) -> str:
    assert args[0] == "--text" and args[1].startswith("file://")
    with open(args[1][len("file://") :], encoding="utf-8") as f:
        return f.read()


def _break(m, site: str, fault: type[BaseException]) -> None:
    """Make the text file's ``mkstemp`` or its ``open`` raise ``fault``."""
    real_mkstemp = tempfile.mkstemp

    def refuse(*a, **k):
        if site == "mkstemp" and k.get("suffix") != ".ssml":
            return real_mkstemp(*a, **k)
        raise fault(28, "injected") if fault is OSError else fault.__new__(fault)

    if site == "mkstemp":
        m.setattr(voice_reply_polly_text.tempfile, "mkstemp", refuse)
    else:
        m.setattr(voice_reply_polly_text, "open", refuse, raising=False)


# Every builtin exception class that is not an OSError (groups need members, so not them).
_NOT_OS_ERRORS = sorted(
    (
        c
        for c in vars(builtins).values()
        if isinstance(c, type)
        and issubclass(c, BaseException)
        and not issubclass(c, (OSError, BaseExceptionGroup))
    ),
    key=lambda c: c.__name__,
)


def _utf8_fsencode(text: str) -> bytes:
    return text.encode("utf-8", "surrogateescape")


def _temp_dir(m, real, name: str = "/clean") -> None:
    """Make the text file in ``real``; the module reads the temp folder's name as ``name``.

    A ``$`` or ``%`` in that name is the module's cue to keep the argv, and a pytest
    base path may hold either. Only the module's own ``tempfile`` name is replaced.
    """
    real_mkstemp = tempfile.mkstemp
    stand_in = types.SimpleNamespace(
        gettempdir=lambda: name,
        mkstemp=lambda suffix="": real_mkstemp(suffix=suffix, dir=str(real)),
    )
    m.setattr(voice_reply_polly_text, "tempfile", stand_in)


def _posix(monkeypatch, spec: str = "LANG=en_US.UTF-8") -> None:
    """A POSIX host whose child sees exactly ``spec`` of the locale variables.

    Its own filesystem encoding is UTF-8, whatever the pytest worker's is.
    """
    monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", False)
    monkeypatch.setattr(os, "fsencode", _utf8_fsencode)
    for name in ("LC_ALL", "LC_CTYPE", "LANG", "AWS_CLI_FILE_ENCODING"):
        monkeypatch.delenv(name, raising=False)
    for pair in filter(None, spec.split(" ")):
        name, value = pair.split("=")
        # The value's UTF-8 bytes, as this worker's own encoding reads an environment.
        monkeypatch.setenv(name, os.fsdecode(value.encode("utf-8")))


def _folder(tmp_path, mode: int):
    """A folder under ``tmp_path`` with exactly ``mode``; the owner keeps ``rwx``."""
    folder = tmp_path / "shared"
    folder.mkdir()
    os.chmod(folder, mode)
    return folder


def _read_as(found: os.stat_result, *, uid: int | None = None, mode: int | None = None):
    """``found`` with another owner or other mode bits; every other field is kept."""
    fields = list(found[:10])
    if uid is not None:
        fields[4] = uid
    if mode is not None:
        fields[0] = stat.S_IFMT(found.st_mode) | mode
    return os.stat_result(fields)


@pytest.fixture(autouse=True)
def _folders_above_the_run_s_own_temp_roots(_floor_monkeypatch, tmp_path_factory):
    """Stand-in: ``os.lstat`` of a folder above the run's temp roots answers uid 0, mode 0755.

    The module reads every folder of the text file's name up to the root. A test
    is to read the folders the run made, not the host's above them: there the
    owner and the mode differ from host to host (a sticky ``/tmp``, a root that a
    user namespace shows under the overflow uid, a ``TMPDIR`` of mode 0777).

    Set through the floor's own ``MonkeyPatch``, not the test's: a test that
    calls ``monkeypatch.undo()`` keeps this stand-in.
    """
    above: set[str] = set()
    for root in (str(tmp_path_factory.getbasetemp()), tempfile.gettempdir()):
        folder = os.path.realpath(root)
        while os.path.dirname(folder) != folder:
            folder = os.path.dirname(folder)
            above.add(folder)
    real_lstat = os.lstat

    def stand_in(asked, *a, **k):
        found = real_lstat(asked, *a, **k)
        if isinstance(asked, str) and asked in above:
            return _read_as(found, uid=0, mode=0o755)
        return found

    _floor_monkeypatch.setattr(os, "lstat", stand_in)


def _watched(m):
    """Record what is written through the descriptor, and each ``os.close``."""
    real_write, real_close = voice_reply_polly_text._write_and_close, os.close
    written: list[tuple[int, bytes]] = []
    closed: list[int] = []

    def writing(fd, data):
        written.append((fd, data))
        return real_write(fd, data)

    def closing(fd):
        closed.append(fd)
        return real_close(fd)

    m.setattr(voice_reply_polly_text, "_write_and_close", writing)
    m.setattr(os, "close", closing)
    return written, closed

"""The chat servers' dataclass and pattern compiles, answered from the opt-2 cache.

:mod:`kiro_crew.helper_codegen` records what the servers' module bodies compile and
answers it at their next boot. A wrong answer would run other code than the text asked
for, so the tests pin that an answer is the compile of that very text, under the same
interpreter and flags, and that anything else falls through to Python's own compile.
"""

from __future__ import annotations

import dataclasses
import os
import re
import subprocess
import sys
import textwrap
import types
from pathlib import Path

import pytest

from kiro_crew import helper_codegen, helper_codegen_record
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.skipif(helper_codegen.blake2b is None, reason="needs _blake2")
#: The reader's own platforms: it reads with ``os.pread``, which Windows lacks.
_NEEDS_PREAD = pytest.mark.skipif(not hasattr(os, "pread"), reason="the reader needs os.pread")

_MODULE = """
from __future__ import annotations

import dataclasses
import re


@dataclasses.dataclass(frozen=True)
class Point:
    x: int
    y: int = 2
    tags: list[str] = dataclasses.field(default_factory=list)


PATTERN = re.compile(r"(?P<word>[a-z]+)-(\\d{3})", re.I)
"""


def _write_module(folder: Path, name: str = "codegen_sample") -> str:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.py").write_text(_MODULE, encoding="utf-8")
    return name


def _recorded_file(tmp_path: Path, monkeypatch) -> tuple[Path, dict[bytes, bytes]]:
    name = _write_module(tmp_path / "mods")
    monkeypatch.syspath_prepend(str(tmp_path / "mods"))
    monkeypatch.delitem(sys.modules, name, raising=False)
    re.purge()  # the sample's pattern must be compiled, not found in re's cache
    values, failed = helper_codegen_record._record([name])
    assert failed == []
    tmp_path.chmod(0o755)  # whatever the umask: a directory others may write is refused
    path = tmp_path / helper_codegen.FILE_NAME
    path.write_bytes(helper_codegen_record.build(values))
    path.chmod(0o644)
    return path, values


def _open(path: Path, request) -> helper_codegen._Reader:
    reader = helper_codegen._Reader.open(str(path))
    assert reader is not None
    request.addfinalizer(reader.close)
    return reader


def test_recording_leaves_dataclasses_and_re_as_python_ships_them(tmp_path, monkeypatch):
    _recorded_file(tmp_path, monkeypatch)
    assert "exec" not in vars(dataclasses)
    assert type(re._cache) is dict


@_NEEDS_PREAD
def test_an_answer_is_the_compile_of_that_text(tmp_path, monkeypatch, request):
    path, values = _recorded_file(tmp_path, monkeypatch)
    reader = _open(path, request)
    for key, blob in values.items():
        assert reader.value(key) == helper_codegen.marshal.loads(blob)
    assert reader.value(b"\0" * 16) is None
    # Every stored method shares one file name string, as compiled ones share theirs.
    codes = [reader.value(key) for key in values]
    names = {id(code.co_filename) for code in codes if isinstance(code, types.CodeType)}
    assert len(names) == 1 and codes[0].co_filename == "<string>"

    answers = helper_codegen._Answers(reader)
    monkeypatch.setattr(dataclasses, "exec", answers.exec_, raising=False)

    @dataclasses.dataclass(frozen=True)
    class Point:  # the sample's class, made again: every method is in the file
        x: int
        y: int = 2
        tags: list[str] = dataclasses.field(default_factory=list)

    # Python 3.13 and later make some classes' methods with one exec, so count none.
    assert answers.misses == 0 and answers.hits > 0
    assert Point(1) == Point(1, 2, []) and Point(1) != Point(3)
    assert (
        repr(Point(1))
        == "test_an_answer_is_the_compile_of_that_text.<locals>.Point(x=1, y=2, tags=[])"
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        Point(1).x = 5  # type: ignore[misc]
    # Compiled without this file's ``from __future__ import annotations``: real objects.
    assert Point.__init__.__annotations__["return"] is None

    hits = answers.hits
    pattern = answers.pattern(str, r"(?P<word>[a-z]+)-(\d{3})", re.I.value)
    assert answers.hits == hits + 1
    assert pattern.pattern == r"(?P<word>[a-z]+)-(\d{3})" and pattern.flags & re.I
    assert pattern.match("Abc-123").groupdict() == {"word": "Abc"}
    assert answers.pattern(str, "not-recorded", 0) is None


@_NEEDS_PREAD
def test_a_text_the_file_lacks_compiles_as_before(tmp_path, monkeypatch, request):
    path, _values = _recorded_file(tmp_path, monkeypatch)
    answers = helper_codegen._Answers(_open(path, request))
    monkeypatch.setattr(dataclasses, "exec", answers.exec_, raising=False)

    @dataclasses.dataclass
    class Other:
        name: str

    assert answers.misses >= 1
    assert Other("a") == Other("a") and Other("a").name == "a"


@_NEEDS_PREAD
def test_a_recorded_file_opens_and_closes_once(tmp_path, monkeypatch):
    path, _values = _recorded_file(tmp_path, monkeypatch)
    reader = helper_codegen._Reader.open(str(path))
    assert reader is not None
    reader.close()
    reader.close()  # a second close does nothing


@_NEEDS_PREAD
@pytest.mark.parametrize(
    "spoil",
    ["magic", "short", "identity", "group-writable", "group-writable-directory"],
)
def test_a_file_that_is_not_for_this_process_is_no_cache(tmp_path, monkeypatch, request, spoil):
    path, _values = _recorded_file(tmp_path, monkeypatch)
    data = path.read_bytes()
    if spoil == "magic":
        path.write_bytes(b"X" + data[1:])
    elif spoil == "short":
        path.write_bytes(data[: len(helper_codegen.MAGIC) + 40])
    elif spoil == "identity":
        monkeypatch.setattr(helper_codegen, "identity", lambda: ("another python",))
    elif spoil == "group-writable":  # someone but its owner may have written it
        path.chmod(0o664)
    else:  # someone but its owner may have swapped it for another file
        tmp_path.chmod(0o775)
        request.addfinalizer(lambda: tmp_path.chmod(0o755))
    assert helper_codegen._Reader.open(str(path)) is None


@_NEEDS_PREAD
@pytest.mark.parametrize("spoil", ["identity-bit-flip", "huge-identity-length", "huge-count"])
def test_a_damaged_header_is_a_whole_miss_that_reads_and_loads_nothing_big(
    tmp_path, monkeypatch, spoil
):
    path, _values = _recorded_file(tmp_path, monkeypatch)
    data = bytearray(path.read_bytes())
    at = len(helper_codegen.MAGIC)
    if spoil == "identity-bit-flip":  # the re-test's flip: one bit of the identity's first byte
        data[at + 8] ^= 0x01
    elif spoil == "huge-identity-length":
        data[at + 4 : at + 8] = (0xFFFFFFFF).to_bytes(4, "little")
    else:
        data[at : at + 4] = (0xFFFFFFFF).to_bytes(4, "little")
    path.write_bytes(bytes(data))
    real_pread = os.pread
    asked: list[int] = []

    def pread(fd: int, length: int, offset: int) -> bytes:
        asked.append(length)
        return real_pread(fd, length, offset)

    loaded: list[bytes] = []
    monkeypatch.setattr(helper_codegen.os, "pread", pread)
    monkeypatch.setattr(helper_codegen.marshal, "loads", loaded.append)
    assert helper_codegen._Reader.open(str(path)) is None
    assert loaded == [], "header bytes reached marshal.loads"
    assert max(asked) <= len(data), "a length from the file was read before it was checked"


@_NEEDS_PREAD
def test_an_index_length_past_the_file_is_a_miss_that_reads_nothing(tmp_path, monkeypatch, request):
    path, _values = _recorded_file(tmp_path, monkeypatch)
    key, _offset, _length = _rows(_open(path, request))[0]
    data = bytearray(path.read_bytes())
    row = len(helper_codegen.MAGIC) + 8 + len(helper_codegen.identity_bytes())
    data[row + 20 : row + 24] = (0xFFFFFFFF).to_bytes(4, "little")  # first row's length
    path.write_bytes(bytes(data))
    reader = _open(path, request)
    real_pread = os.pread
    asked: list[int] = []

    def pread(fd: int, length: int, offset: int) -> bytes:
        asked.append(length)
        return real_pread(fd, length, offset)

    monkeypatch.setattr(helper_codegen.os, "pread", pread)
    assert reader.value(key) is None
    assert asked == []


#: A marshal string whose length field says 2 GB: unmarshalled, it asks for that much memory.
_HUGE_LENGTH = bytes.fromhex("73ffffff7f")


def _rows(reader: helper_codegen._Reader) -> list[tuple[bytes, int, int]]:
    """``(key, file offset, length)`` of each stored value."""
    out = []
    for i in range(reader._count):
        row = reader._index[i * helper_codegen._ROW : (i + 1) * helper_codegen._ROW]
        offset = int.from_bytes(row[16:20], "little") + reader._base
        out.append((row[:16], offset, int.from_bytes(row[20:24], "little")))
    return out


@_NEEDS_PREAD
@pytest.mark.parametrize("spoil", ["overwritten", "truncated"])
def test_a_damaged_value_is_a_miss_and_never_unmarshalled(tmp_path, monkeypatch, request, spoil):
    path, values = _recorded_file(tmp_path, monkeypatch)
    key, offset, length = _rows(_open(path, request))[0]
    data = bytearray(path.read_bytes())
    if spoil == "overwritten":  # the index is intact; the value's bytes are not
        data[offset : offset + len(_HUGE_LENGTH)] = _HUGE_LENGTH
    else:
        del data[offset + length // 2 :]
    path.write_bytes(bytes(data))
    reader = _open(path, request)

    loaded: list[bytes] = []  # the reader swallows any error, so record, never raise
    monkeypatch.setattr(helper_codegen.marshal, "loads", loaded.append)
    assert reader.value(key) is None
    assert loaded == [], "a damaged value reached marshal.loads"


@_NEEDS_PREAD
@pytest.mark.parametrize("failure", ["huge-length", "memory-error"])
def test_a_value_marshal_cannot_load_is_a_miss_that_compiles(
    tmp_path, monkeypatch, request, failure
):
    # Even a value whose digest matches (written that way) must not end the boot: what
    # marshal raises on it, MemoryError included, is a miss that compiles as before.
    path, values = _recorded_file(tmp_path, monkeypatch)
    path.write_bytes(helper_codegen_record.build(dict.fromkeys(values, _HUGE_LENGTH)))
    path.chmod(0o644)
    reader = _open(path, request)
    if failure == "memory-error":  # as a length field deep inside a code object does

        def out_of_memory(_data: bytes) -> object:
            raise MemoryError

        monkeypatch.setattr(helper_codegen.marshal, "loads", out_of_memory)
    assert all(reader.value(key) is None for key in values)
    answers = helper_codegen._Answers(reader)
    monkeypatch.setattr(dataclasses, "exec", answers.exec_, raising=False)

    @dataclasses.dataclass(frozen=True)
    class Point:
        x: int
        y: int = 2
        tags: list[str] = dataclasses.field(default_factory=list)

    assert answers.hits == 0 and answers.misses > 0
    assert Point(1) == Point(1, 2, [])
    assert answers.pattern(str, r"(?P<word>[a-z]+)-(\d{3})", re.I.value) is None


def test_the_recorder_records_every_server_into_an_owner_only_file(tmp_path, monkeypatch, capsys):
    from kiro_crew.mcp_entry import SLIM_SERVERS

    asked: list[list[str]] = []

    def record(modules: list[str]) -> tuple[dict[bytes, bytes], list[str]]:
        asked.append(modules)
        return {b"k" * 16: b"v"}, ["kiro_crew.gone: ImportError"]

    monkeypatch.setattr(helper_codegen_record, "_record", record)
    monkeypatch.setattr(helper_codegen_record.os, "nice", lambda _n: 0, raising=False)
    out = tmp_path / helper_codegen.FILE_NAME
    old_umask = os.umask(0o002)  # a loose umask must not reach the file's mode
    try:
        assert helper_codegen_record.main([str(out)]) == 0
    finally:
        os.umask(old_umask)
    assert asked == [[*helper_codegen_record.BOOT_MODULES, *(m for m, _f in SLIM_SERVERS.values())]]
    assert out.read_bytes() == helper_codegen_record.build({b"k" * 16: b"v"})
    if os.name == "posix":  # Windows has no group or other mode bits
        assert out.stat().st_mode & 0o777 == 0o644
    err = capsys.readouterr().err
    assert "not recorded kiro_crew.gone: ImportError" in err and "1 entries" in err
    assert helper_codegen_record.main([]) == 2


def test_install_needs_the_opt2_launch(monkeypatch):
    monkeypatch.setattr(sys, "pycache_prefix", None)
    assert helper_codegen.install() is None
    assert "exec" not in vars(dataclasses)


def test_every_recorded_boot_module_exists():
    import importlib.util

    for name in helper_codegen_record.BOOT_MODULES:
        assert importlib.util.find_spec(name) is not None, name


@_NEEDS_PREAD
@pytest.mark.skipif(os.name != "posix", reason="the opt-2 launch flags, as the servers run")
def test_a_server_process_answers_from_the_file_its_fill_recorded(tmp_path):
    name = _write_module(tmp_path / "mods")
    cache = tmp_path / "cache"
    cache.mkdir()
    cache.chmod(0o755)  # whatever the umask: a directory others may write is refused
    flags = ["-s", "-OO", "-X", "no_debug_ranges", "-X", f"pycache_prefix={cache}", "-P"]
    src = str(Path(helper_codegen.__file__).resolve().parents[1])
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(tmp_path / "mods"), src])}
    # The recorder's own steps over this one module, under the servers' flags.
    record = textwrap.dedent(f"""
        import os, sys
        from kiro_crew import helper_codegen_record
        values, failed = helper_codegen_record._record([{name!r}])
        if failed:  # no assert statements: -OO drops them
            sys.exit(f"not recorded: {{failed}}")
        out = {str(cache / helper_codegen.FILE_NAME)!r}
        with open(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644), "wb") as stream:
            stream.write(helper_codegen_record.build(values))
        """)
    run = subprocess.run(
        [sys.executable, *flags, "-c", record],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert run.returncode == 0, run.stderr
    probe = textwrap.dedent(f"""
        import sys
        from kiro_crew import helper_codegen
        answers = helper_codegen.install()
        if answers is None:  # no assert statements: -OO drops them
            sys.exit("not installed")
        import {name} as m
        if m.Point(1) != m.Point(1, 2, []) or m.Point.__init__.__annotations__["return"] is not None:
            sys.exit("the dataclass differs")
        if m.PATTERN.match("Abc-123")["word"] != "Abc":
            sys.exit("the pattern differs")
        print(answers.hits, answers.misses)
        """)
    run = subprocess.run(
        [sys.executable, *flags, "-c", probe],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert run.returncode == 0, run.stderr
    hits, misses = map(int, run.stdout.split())
    assert hits >= 2 and misses == 0

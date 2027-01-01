"""``kiro_crew.boot_prefetch``: a Windows start reads its listed files early, and the list
can name only this install's own files."""

from __future__ import annotations

import ctypes
import io
import json
import os
import subprocess
import sys
import threading
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import boot_image, boot_image_refresh, boot_prefetch
from kiro_crew.testing.wait import default_timeout


@pytest.fixture
def listed(tmp_path, monkeypatch) -> Path:
    parent = tmp_path / "site"
    (parent / "kiro_crew" / "__pycache__").mkdir(parents=True)
    monkeypatch.setattr(boot_prefetch, "_PACKAGE_PARENT", str(parent))
    monkeypatch.setattr(boot_prefetch, "started", False)
    return parent


def _write(parent: Path, lines: list[str]) -> None:
    Path(boot_prefetch.list_path()).write_text("".join(f"{x}\n" for x in lines), encoding="utf-8")


def test_only_a_relative_line_inside_the_install_names_a_file(listed) -> None:
    lines = ["kiro_crew/a.py", "/etc/passwd", "\\\\host\\share\\x", "C:/x", "", "../../y"]
    _write(listed, lines + ["kiro_crew/../kiro_crew/b.py"])
    assert boot_prefetch._listed() == [
        os.path.normpath(os.path.join(str(listed), "kiro_crew/a.py")),
        os.path.normpath(os.path.join(str(listed), "kiro_crew/b.py")),
    ]


def test_a_missing_or_damaged_list_reads_nothing(listed) -> None:
    assert boot_prefetch._listed() == []
    Path(boot_prefetch.list_path()).write_bytes(b"\xff\xfe\x00bad")
    assert boot_prefetch._listed() == []


def test_the_list_is_read_on_threads_and_missing_files_cost_nothing(listed, monkeypatch) -> None:
    (listed / "kiro_crew" / "a.bin").write_bytes(b"x" * 10)
    _write(listed, ["kiro_crew/a.bin", "kiro_crew/missing.bin"] * 3)
    monkeypatch.setattr(boot_prefetch.sys, "platform", "win32")
    opened: list[str] = []
    done = threading.Event()
    real = open

    def watched(path, *args, **kwargs):
        if str(path).startswith(str(listed)):
            opened.append(str(path))
        if sum(p.endswith(".bin") for p in opened) == 6:
            done.set()
        return real(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", watched)
    boot_prefetch.start()
    assert done.wait(default_timeout())
    assert boot_prefetch.started is True
    assert sorted({p for p in opened if p.endswith(".bin")}) == sorted(
        {os.path.normpath(str(listed / "kiro_crew" / n)) for n in ("a.bin", "missing.bin")}
    )


def test_an_unpacked_update_has_its_list_read_to_the_end(listed) -> None:
    """The installer runs this and then ends: what was not read by then is not read."""
    big = listed / "kiro_crew" / "a.bin"
    big.write_bytes(b"x" * (2 * boot_prefetch._CHUNK + 1))
    _write(listed, ["kiro_crew/missing.bin", "kiro_crew/a.bin"])
    read: list[int] = []

    class Counting(io.FileIO):
        def readinto(self, buffer):  # type: ignore[no-untyped-def]
            read.append(super().readinto(buffer) or 0)
            return read[-1]

    with pytest.MonkeyPatch.context() as patch:
        real = open
        patch.setattr(
            "builtins.open",
            lambda path, mode="r", *args, **kwargs: (
                Counting(path) if str(path) == str(big) else real(path, mode, *args, **kwargs)
            ),
        )
        assert boot_prefetch.read_all() is None
    assert sum(read) == big.stat().st_size and read[-1] == 0
    assert boot_prefetch.started is False, "no thread is left behind"


def test_an_unpacked_update_has_its_module_archives_scanned(listed, monkeypatch) -> None:
    """The first open of one waits for its scan. Reading it whole would cost more than that."""
    archives = [str(listed / "one.zip"), str(listed / "missing.zip"), str(listed / "two.zip")]
    for archive in archives[::2]:
        Path(archive).write_bytes(b"x" * 100)
    monkeypatch.setattr("kiro_crew.packed_modules.archive_paths", lambda _packages: archives)
    read: list[tuple[str, int]] = []

    class Counting(io.FileIO):
        def read(self, size=-1):  # type: ignore[no-untyped-def]
            read.append((str(self.name), size))
            return super().read(size)

    real = open
    monkeypatch.setattr(
        "builtins.open",
        lambda path, mode="r", *args, **kwargs: (
            Counting(path) if str(path) in archives else real(path, mode, *args, **kwargs)
        ),
    )
    boot_prefetch.read_all()
    assert read == [(archives[0], 1), (archives[2], 1)]


def test_the_installer_runs_the_reader_by_its_name() -> None:
    switch = Path(__file__).resolve().parents[1] / "website/electron/build/installer-switch.nsh"
    call = '-I -B -c "from kiro_crew.boot_prefetch import read_all; read_all()"'
    assert call in switch.read_text(encoding="utf-8")


def test_no_list_and_no_thread_cost_a_start_nothing(listed, monkeypatch) -> None:
    monkeypatch.setattr(boot_prefetch.sys, "platform", "win32")
    asked: list[object] = []

    def refuses(run, args) -> None:
        asked.append(run)
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(boot_prefetch, "_thread", SimpleNamespace(start_new_thread=refuses))
    boot_prefetch.start()
    assert asked == [] and boot_prefetch.started is False
    _write(listed, ["kiro_crew/a.bin"])
    boot_prefetch.start()
    assert asked == [boot_prefetch._read] and boot_prefetch.started is True


class _Kernel32:
    """The two calls that say which files a Windows process has mapped, on any host."""

    def __init__(self, names: dict[int, str], *, answers: bool = True) -> None:
        def enumerate_modules(_process, modules, _size, needed) -> int:
            for place, module in enumerate(names):
                modules[place] = module
            needed._obj.value = len(names) * ctypes.sizeof(wintypes.HMODULE)
            return int(answers)

        def file_name(module, buffer, _size) -> int:
            buffer.value = names[module]
            return len(names[module])

        self.K32EnumProcessModules, self.GetModuleFileNameW = enumerate_modules, file_name


def _loads(monkeypatch, names: dict[int, str], **kwargs: bool) -> None:
    kernel32 = _Kernel32(names, **kwargs)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: kernel32, raising=False)


def test_the_libraries_of_a_windows_start_are_listed_as_they_were_loaded(
    listed, monkeypatch
) -> None:
    _loads(monkeypatch, {16: "C:\\py\\python.exe", 32: "", 48: "C:\\py\\DLLs\\_ssl.pyd"})
    monkeypatch.setattr(boot_prefetch.sys, "platform", "win32")
    reads = boot_prefetch.start_reads("img", [], ["opened"])
    assert reads == ["img", "C:\\py\\python.exe", "C:\\py\\DLLs\\_ssl.pyd", "opened"]
    _loads(monkeypatch, {16: "C:\\py\\python.exe"}, answers=False)
    assert boot_prefetch._process_libraries() == []


def test_only_windows_reads_ahead(listed, monkeypatch) -> None:
    _write(listed, ["kiro_crew/a.bin"])
    monkeypatch.setattr(boot_prefetch.sys, "platform", "linux")
    boot_prefetch.start()
    assert boot_prefetch.started is False


def test_switching_the_image_off_switches_this_off(listed, monkeypatch) -> None:
    _write(listed, ["kiro_crew/a.bin"])
    monkeypatch.setattr(boot_prefetch.sys, "platform", "win32")
    monkeypatch.setenv("KIROCREW_BOOT_IMAGE", "0")
    boot_prefetch.start()
    assert boot_prefetch.started is False


def test_the_written_list_keeps_this_install_and_drops_the_rest(
    listed, tmp_path, monkeypatch
) -> None:
    inside = listed / "kiro_crew" / "x.py"
    prefix = tmp_path / "python"
    monkeypatch.setattr(boot_prefetch.sys, "prefix", str(prefix))
    outside = tmp_path / "elsewhere" / "y.dll"
    paths = [inside, prefix / "python.exe", outside]
    for path in paths:
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"x")
    probed = listed / "kiro_crew" / "entry_points.txt"  # looked for and not there
    count = boot_prefetch.write_list([str(path) for path in (*paths, probed)])
    lines = Path(boot_prefetch.list_path()).read_text(encoding="utf-8").splitlines()
    assert lines == ["kiro_crew/x.py", "../python/python.exe"]
    assert count == 2 and boot_prefetch._listed() == [str(inside), str(prefix / "python.exe")]


def test_the_next_starts_reads_put_the_image_after_the_first_modules(listed, monkeypatch) -> None:
    folder = listed / "kiro_crew" / "__pycache__"
    image, cached = str(folder / "img"), folder / "first.pyc"
    cached.write_bytes(b"x")
    first = SimpleNamespace(__spec__=SimpleNamespace(cached=str(cached)))
    monkeypatch.setitem(sys.modules, "first_module_of_a_start", first)
    monkeypatch.setattr(boot_prefetch, "_process_libraries", lambda: [])
    names = ["first_module_of_a_start", "a_module_nobody_imported"]
    reads = boot_prefetch.start_reads(image, names, [image, "extra"])
    assert reads == [str(cached), image, "extra"]


#: Imports the package anew as each kind of process argv[1] lists, and prints how often each
#: of them began to read ahead.
_IMPORTS = """\
import asyncio, json, sys, types
starts = []
for platform, *argv in json.loads(sys.argv[1]):
    for name in [n for n in sys.modules if n.partition(".")[0] == "kiro_crew"]:
        del sys.modules[name]
    stand_in = types.ModuleType("kiro_crew.boot_prefetch")
    stand_in.calls = []
    stand_in.start = lambda: stand_in.calls.append(1)
    sys.modules["kiro_crew.boot_prefetch"] = stand_in
    sys.platform, sys.argv, sys.orig_argv = platform, ["x", *argv], [sys.executable, *argv]
    import kiro_crew
    starts.append(len(stand_in.calls))
print(json.dumps(starts))
"""


def test_importing_the_package_as_a_windows_gateway_starts_the_reads(tmp_path) -> None:
    starts = {
        ("win32", "gateway", "--headless"): 1,
        # The last argument of each child ``multiprocessing`` starts on Windows.
        ("win32", "gateway", "--multiprocessing-fork"): 0,
        ("win32", "mcp-core"): 0,
        ("win32", "doctor"): 0,
        ("linux", "gateway"): 0,
    }
    done = subprocess.run(
        [sys.executable, "-c", _IMPORTS, json.dumps(list(starts))],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=tmp_path,
        timeout=default_timeout(),
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert dict(zip(starts, json.loads(done.stdout), strict=True)) == starts


@pytest.mark.parametrize("prefetching", [True, False])
def test_the_image_is_read_ahead_by_one_of_the_two(tmp_path, monkeypatch, prefetching) -> None:
    image = tmp_path / "img"
    image.write_bytes(b"x")
    monkeypatch.setattr(boot_prefetch, "started", prefetching)
    began: list[str] = []

    class _Thread(threading.Thread):
        def start(self) -> None:
            began.append(self.name)

    monkeypatch.setattr(boot_image, "threading", SimpleNamespace(Thread=_Thread))
    file = boot_image._MappedImageFile(str(image))  # the Windows arm, on any host
    file.read_ahead()
    file.close()
    assert len(began) == (0 if prefetching else 1)


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_a_new_image_of_a_windows_install_gets_its_list(listed, monkeypatch, platform) -> None:
    target = listed / "kiro_crew" / "__pycache__" / "img"
    target.write_bytes(b"x")
    monkeypatch.setattr(boot_image, "refresh_request", lambda: {"modules": []})
    monkeypatch.setattr(boot_image, "writable_path", lambda: str(target))
    monkeypatch.setattr(boot_image, "modules_before_the_image", lambda: [])
    monkeypatch.setattr(boot_image_refresh, "_build", lambda request, path, own_group: None)
    monkeypatch.setattr(boot_prefetch, "_process_libraries", lambda: [])
    with monkeypatch.context() as there:
        there.setattr(boot_image_refresh.sys, "platform", platform)
        boot_image_refresh.refresh()
    written = target.with_name(f"gateway-boot.{sys.implementation.cache_tag}.reads")
    assert written.exists() is (platform == "win32")
    if written.exists():
        assert written.read_text(encoding="utf-8") == "kiro_crew/__pycache__/img\n"

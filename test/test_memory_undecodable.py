"""Which markdown memory files are not valid UTF-8, for the Memory page to name.

Every test builds its own memory folder under ``tmp_path`` and passes it as the
root, so nothing reads the data home.
"""

from __future__ import annotations

import codecs
import errno
import os
import time
from pathlib import Path

import pytest

import kiro_crew.memory_undecodable as probe
from conftest import requires_symlinks
from kiro_crew.memory_files import LocalMemoryFiles
from kiro_crew.memory_startup import MemoryStartupUnavailable
from kiro_crew.memory_undecodable import (
    MAX_UNDECODABLE_NAMES,
    MAX_VERDICT_AGE_SECS,
    UndecodableMemoryFiles,
    undecodable_memory_files,
)
from kiro_crew.platform.interfaces import MemoryRoots
from kiro_crew.platform_compat import IS_WINDOWS
from kiro_crew.testing.clock import ManualClock

_BAD = b"# User Preferences\n\n- caf\xff\n"
_NONE = UndecodableMemoryFiles([], 0)
#: A whole second, as a file system with a one-second tick (HFS+) stamps every write.
_TICK_NS = 1_800_000_000 * 10**9


def _names(root: Path) -> list[str]:
    """The names, for a folder whose damaged files all fit under the cap."""
    found = undecodable_memory_files(root)
    assert found.more == 0, found
    return found.names


def _memory(tmp_path: Path) -> Path:
    root = tmp_path / "memory"
    (root / "history").mkdir(parents=True)
    return root


class TestUndecodableMemoryFiles:
    def test_a_missing_folder_names_nothing(self, tmp_path: Path) -> None:
        assert undecodable_memory_files(tmp_path / "absent") == _NONE

    def test_clean_files_name_nothing(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "preferences.md").write_text("# User Preferences\n\n- café\n", encoding="utf-8")
        (root / "projects.md").write_text("# Active Projects\n", encoding="utf-8")
        (root / "history" / "2026-01-01.md").write_text("# 2026-01-01\n", encoding="utf-8")
        assert undecodable_memory_files(root) == _NONE

    def test_one_bad_byte_names_the_file(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(_BAD)
        (root / "projects.md").write_text("# Active Projects\n", encoding="utf-8")
        assert _names(root) == ["preferences.md"]

    def test_a_utf8_byte_order_mark_is_utf8_text(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(codecs.BOM_UTF8 + b"- zzqqx mode\r\n")
        assert undecodable_memory_files(root) == _NONE

    def test_a_utf16_save_is_named(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "projects.md").write_bytes("- zzqqx project\r\n".encode("utf-16"))
        assert _names(root) == ["projects.md"]

    def test_documents_come_first_then_history_days_in_name_order(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "history" / "2026-02-01.md").write_bytes(_BAD)
        (root / "history" / "2026-01-01.md").write_bytes(_BAD)
        (root / "history" / "2026-01-15.md").write_text("# 2026-01-15\n", encoding="utf-8")
        (root / "projects.md").write_bytes(_BAD)
        (root / "preferences.md").write_bytes(_BAD)
        assert _names(root) == [
            "preferences.md",
            "projects.md",
            "history/2026-01-01.md",
            "history/2026-02-01.md",
        ]

    def test_only_markdown_history_files_are_read(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "history" / "notes.txt").write_bytes(_BAD)
        assert undecodable_memory_files(root) == _NONE

    def test_the_names_are_capped_and_the_rest_counted(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(_BAD)
        for day in range(1, MAX_UNDECODABLE_NAMES + 5):
            (root / "history" / f"2026-01-{day:02d}.md").write_bytes(_BAD)
        (root / "history" / "2026-01-28.md").write_text("# 2026-01-28\n", encoding="utf-8")
        found = undecodable_memory_files(root)
        assert len(found.names) == MAX_UNDECODABLE_NAMES
        assert found.names[0] == "preferences.md"
        assert found.names[1] == "history/2026-01-01.md"
        assert found.names[-1] == f"history/2026-01-{MAX_UNDECODABLE_NAMES - 1:02d}.md"
        # 1 document and MAX + 4 days are damaged: MAX are named and 5 counted.
        assert found.more == 5

    def test_one_file_past_the_cap_is_counted(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        for day in range(1, MAX_UNDECODABLE_NAMES + 2):
            (root / "history" / f"2026-01-{day:02d}.md").write_bytes(_BAD)
        found = undecodable_memory_files(root)
        assert len(found.names) == MAX_UNDECODABLE_NAMES
        assert found.more == 1

    @requires_symlinks
    def test_a_linked_file_is_not_read(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        outside = tmp_path / "outside.md"
        outside.write_bytes(_BAD)
        os.symlink(outside, root / "preferences.md")
        assert undecodable_memory_files(root) == _NONE

    @requires_symlinks
    def test_a_link_to_a_damaged_file_inside_the_folder_is_not_named(self, tmp_path: Path) -> None:
        """The store refuses a linked leaf even when its target sits inside the
        memory folder, so re-saving the target would not bring it back."""
        root = _memory(tmp_path)
        (root / "damaged.md").write_bytes(_BAD)
        os.symlink(root / "damaged.md", root / "preferences.md")
        os.symlink(root / "damaged.md", root / "history" / "2026-01-02.md")
        assert undecodable_memory_files(root) == _NONE
        roots = MemoryRoots(workspace=tmp_path, memory_dir=root, history_dir=root / "history")
        with pytest.raises(OSError):
            LocalMemoryFiles(roots).read_text(root / "preferences.md")

    @requires_symlinks
    def test_a_linked_history_folder_is_not_read(self, tmp_path: Path) -> None:
        root = tmp_path / "memory"
        root.mkdir()
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "2026-01-01.md").write_bytes(_BAD)
        os.symlink(elsewhere, root / "history", target_is_directory=True)
        assert undecodable_memory_files(root) == _NONE

    @requires_symlinks
    def test_a_linked_history_folder_hides_the_documents_too(self, tmp_path: Path) -> None:
        """The store's root gate refuses every read when ``history/`` is a link,
        ``projects.md`` included, so re-saving it would not bring it back."""
        root = tmp_path / "memory"
        root.mkdir()
        (root / "projects.md").write_bytes(_BAD)
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        os.symlink(elsewhere, root / "history", target_is_directory=True)
        assert undecodable_memory_files(root) == _NONE

    @requires_symlinks
    def test_a_linked_memory_folder_is_not_read(self, tmp_path: Path) -> None:
        real = _memory(tmp_path)
        (real / "preferences.md").write_bytes(_BAD)
        linked = tmp_path / "linked-memory"
        os.symlink(real, linked, target_is_directory=True)
        assert undecodable_memory_files(linked) == _NONE

    def test_a_folder_the_root_gate_refuses_is_not_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(_BAD)
        monkeypatch.setattr(LocalMemoryFiles, "_read_root_guard", lambda self: False)
        assert undecodable_memory_files(root) == _NONE

    def test_a_root_gate_that_raises_names_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def unavailable(self: LocalMemoryFiles) -> bool:
            raise MemoryStartupUnavailable("memory is being restored")

        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(_BAD)
        monkeypatch.setattr(LocalMemoryFiles, "_read_root_guard", unavailable)
        assert undecodable_memory_files(root) == _NONE


def _count_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record each path the probe reads through the guarded reader."""
    reads: list[str] = []
    real = probe.safe_read_file_bytes_nolink

    def counting(raw: str, *args: object, **kwargs: object) -> bytes | None:
        reads.append(Path(raw).name)
        return real(raw, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(probe, "safe_read_file_bytes_nolink", counting)
    return reads


@pytest.fixture
def keeps_verdicts(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    """Keep verdicts whatever the platform, so the keeping itself is tested
    everywhere; on Windows the probe keeps none (``_KEEPS_VERDICTS``).

    The probe's clock stands a minute past the real one, so a file the test has
    just written is settled (``_SETTLE_NS``); the test moves it to age a verdict.
    """
    monkeypatch.setattr(probe, "_KEEPS_VERDICTS", True)
    clock = ManualClock(start=time.time() + 60)
    clock.install(monkeypatch, probe)
    return clock


def _one_tick_signature(st: os.stat_result) -> tuple[int, ...]:
    """The signature on a one-second-tick volume where every write lands in one tick."""
    return (st.st_dev, st.st_ino, st.st_size, _TICK_NS, _TICK_NS, st.st_nlink)


@pytest.mark.usefixtures("keeps_verdicts")
class TestTheVerdictsAreKept:
    """The open Memory page asks for the stats every 30 seconds, so an unchanged
    file is not read again."""

    def test_an_unchanged_folder_is_not_read_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(_BAD)
        (root / "projects.md").write_text("# Active Projects\n", encoding="utf-8")
        (root / "history" / "2026-01-01.md").write_bytes(_BAD)
        reads = _count_reads(monkeypatch)
        first = undecodable_memory_files(root)
        assert sorted(reads) == ["2026-01-01.md", "preferences.md", "projects.md"]
        reads.clear()
        assert undecodable_memory_files(root) == first
        assert reads == []

    def test_a_resaved_file_is_read_again_and_leaves_the_list(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(_BAD)
        (root / "history" / "2026-01-01.md").write_bytes(_BAD)
        assert _names(root) == ["preferences.md", "history/2026-01-01.md"]
        reads = _count_reads(monkeypatch)
        (root / "preferences.md").write_text(
            "# User Preferences\n\n- caf\u00e9 au lait\n", encoding="utf-8"
        )
        assert _names(root) == ["history/2026-01-01.md"]
        assert reads == ["preferences.md"]

    def test_a_file_damaged_after_a_clean_scan_is_named(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "projects.md").write_text("# Active Projects\n", encoding="utf-8")
        assert undecodable_memory_files(root) == _NONE
        (root / "projects.md").write_bytes(_BAD)
        assert _names(root) == ["projects.md"]

    def test_a_same_length_rewrite_with_the_old_mtime_is_read_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An in-place repair that keeps the length and restores the modification
        time still moves the inode change time, so the kept verdict is not reused.

        The test sets the change time at the signature seam: a file system with a
        coarse tick can stamp the damage and the repair with the same one."""
        root = _memory(tmp_path)
        day = root / "history" / "2026-01-01.md"
        day.write_bytes(_BAD)
        before = os.stat(day)
        real_signature = probe._signature
        change_ns = [before.st_ctime_ns]

        def signature(st: os.stat_result) -> tuple[int, ...]:
            """The probe's own signature, of the stat with the change time set here."""
            stamped = os.stat_result(
                tuple(st), {"st_mtime_ns": st.st_mtime_ns, "st_ctime_ns": change_ns[0]}
            )
            return real_signature(stamped)

        monkeypatch.setattr(probe, "_signature", signature)
        assert _names(root) == ["history/2026-01-01.md"]
        assert list(probe._verdict_cache) == [(str(root), str(day))]
        repaired = _BAD.replace(b"\xff", b"e")
        assert len(repaired) == len(_BAD)
        day.write_bytes(repaired)
        os.utime(day, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert os.stat(day).st_mtime_ns == before.st_mtime_ns
        change_ns[0] += 10**9
        reads = _count_reads(monkeypatch)
        assert undecodable_memory_files(root) == _NONE
        assert reads == ["2026-01-01.md"]

    def test_a_removed_file_is_forgotten(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        day = root / "history" / "2026-01-01.md"
        day.write_bytes(_BAD)
        assert _names(root) == ["history/2026-01-01.md"]
        day.unlink()
        assert undecodable_memory_files(root) == _NONE
        assert not any(path == str(day) for _root, path in probe._verdict_cache)

    def test_a_kept_verdict_is_read_again_once_it_is_old(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keeps_verdicts: ManualClock
    ) -> None:
        """A write the signature misses (a share whose clock runs behind) leaves a
        stale notice for at most MAX_VERDICT_AGE_SECS: the verdict is then read again."""
        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(_BAD)
        assert _names(root) == ["preferences.md"]
        reads = _count_reads(monkeypatch)
        keeps_verdicts.advance(MAX_VERDICT_AGE_SECS - 1)
        assert _names(root) == ["preferences.md"]
        assert reads == []
        keeps_verdicts.advance(1)
        assert _names(root) == ["preferences.md"]
        assert reads == ["preferences.md"]
        # The fresh read is kept again, for another full age.
        reads.clear()
        keeps_verdicts.advance(MAX_VERDICT_AGE_SECS - 1)
        assert _names(root) == ["preferences.md"]
        assert reads == []


class TestAChangeInTheReadsTickKeepsNoVerdict:
    """HFS+ stamps whole seconds and FAT 2 s, so a write in the same tick as a read
    leaves the signature as it was. The probe keeps no verdict for a file changed
    within ``_SETTLE_NS`` of its read."""

    def test_a_same_length_repair_in_the_reads_tick_is_read_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(probe, "_KEEPS_VERDICTS", True)
        monkeypatch.setattr(probe, "_signature", _one_tick_signature)
        ManualClock(start=_TICK_NS / 1e9 + 0.5).install(monkeypatch, probe)
        root = _memory(tmp_path)
        day = root / "history" / "2026-01-01.md"
        day.write_bytes(_BAD)
        assert _names(root) == ["history/2026-01-01.md"]
        assert probe._verdict_cache == {}
        day.write_bytes(_BAD.replace(b"\xff", b"e"))
        assert undecodable_memory_files(root) == _NONE

    def test_a_file_settled_for_the_whole_window_keeps_its_verdict(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(probe, "_KEEPS_VERDICTS", True)
        monkeypatch.setattr(probe, "_signature", _one_tick_signature)
        # An int start converts to nanoseconds exactly: the read lands on the edge.
        ManualClock(start=(_TICK_NS + probe._SETTLE_NS) // 10**9).install(monkeypatch, probe)
        root = _memory(tmp_path)
        (root / "projects.md").write_bytes(_BAD)
        assert _names(root) == ["projects.md"]
        reads = _count_reads(monkeypatch)
        assert _names(root) == ["projects.md"]
        assert reads == []


class TestAnIOErrorNeverFailsTheProbe:
    def test_a_history_folder_that_cannot_be_listed_keeps_the_documents(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(_BAD)
        (root / "history" / "2026-01-01.md").write_bytes(_BAD)
        real_scandir = os.scandir

        def failing_scandir(path="."):  # type: ignore[no-untyped-def]
            if not isinstance(path, int) and Path(path) == root / "history":
                raise OSError(errno.EIO, "Input/output error", str(path))
            return real_scandir(path)

        monkeypatch.setattr(probe.os, "scandir", failing_scandir)
        assert undecodable_memory_files(root) == UndecodableMemoryFiles(["preferences.md"], 0)

    def test_a_memory_folder_that_cannot_be_inspected_names_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(_BAD)
        real_is_dir = Path.is_dir

        def failing_is_dir(self: Path, *args: object, **kwargs: object) -> bool:
            if self == root:
                raise OSError(errno.EIO, "Input/output error", str(self))
            return real_is_dir(self, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(Path, "is_dir", failing_is_dir)
        assert undecodable_memory_files(root) == _NONE


class TestAFailedReadKeepsNoVerdict:
    def test_a_file_whose_read_failed_is_read_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A read that fails after the file's ``lstat`` succeeded says nothing about its
        bytes, so the next scan reads it again rather than calling it valid."""
        root = _memory(tmp_path)
        (root / "history" / "2026-01-01.md").write_bytes(_BAD)
        real = probe.safe_read_file_bytes_nolink
        failing = [True]

        def flaky(raw: str, *args: object, **kwargs: object) -> bytes | None:
            if failing[0]:
                raise OSError(errno.EIO, "Input/output error", raw)
            return real(raw, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(probe, "safe_read_file_bytes_nolink", flaky)
        assert undecodable_memory_files(root) == _NONE
        assert probe._verdict_cache == {}
        failing[0] = False
        assert _names(root) == ["history/2026-01-01.md"]

    def test_a_file_the_reader_refuses_is_read_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _memory(tmp_path)
        (root / "projects.md").write_bytes(_BAD)
        real = probe.safe_read_file_bytes_nolink
        refusing = [True]

        def refuse_once(raw: str, *args: object, **kwargs: object) -> bytes | None:
            if refusing[0]:
                return None
            return real(raw, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(probe, "safe_read_file_bytes_nolink", refuse_once)
        assert undecodable_memory_files(root) == _NONE
        refusing[0] = False
        assert _names(root) == ["projects.md"]


@pytest.mark.usefixtures("keeps_verdicts")
class TestTheScanIsBounded:
    def test_the_kept_verdicts_are_capped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(probe, "MAX_KEPT_VERDICTS", 3)
        root = _memory(tmp_path)
        (root / "preferences.md").write_text("# User Preferences\n", encoding="utf-8")
        for day in range(1, 8):
            (root / "history" / f"2026-01-{day:02d}.md").write_bytes(_BAD)
        first = undecodable_memory_files(root)
        assert len(probe._verdict_cache) == 3
        assert first == UndecodableMemoryFiles(
            [f"history/2026-01-{day:02d}.md" for day in range(1, 8)], 0
        )
        # The files past the cap are read again and still named.
        assert undecodable_memory_files(root) == first
        assert len(probe._verdict_cache) == 3

    def test_the_history_folder_is_not_listed_whole(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The folder is read as a stream of entries; the scan never builds the whole
        listing, so a large archive costs no more memory than the names it keeps."""
        root = _memory(tmp_path)
        for day in range(1, MAX_UNDECODABLE_NAMES + 6):
            (root / "history" / f"2026-01-{day:02d}.md").write_bytes(_BAD)

        def no_listing(self: Path, *args: object, **kwargs: object) -> None:
            raise AssertionError(f"listed whole: {self}")

        monkeypatch.setattr(Path, "glob", no_listing)
        monkeypatch.setattr(Path, "iterdir", no_listing)
        found = undecodable_memory_files(root)
        assert found.names == [
            f"history/2026-01-{day:02d}.md" for day in range(1, MAX_UNDECODABLE_NAMES + 1)
        ]
        assert found.more == 5


class TestNoVerdictIsKeptWithoutAChangeTime:
    def test_every_scan_reads_every_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Where ``st_ctime`` is not the change time (Windows), an edit can keep the
        whole signature, so no verdict is kept and each scan reads each file."""
        monkeypatch.setattr(probe, "_KEEPS_VERDICTS", False)
        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(_BAD)
        (root / "history" / "2026-01-01.md").write_text("# 2026-01-01\n", encoding="utf-8")
        reads = _count_reads(monkeypatch)
        assert _names(root) == ["preferences.md"]
        assert probe._verdict_cache == {}
        reads.clear()
        assert _names(root) == ["preferences.md"]
        assert sorted(reads) == ["2026-01-01.md", "preferences.md"]
        assert probe._verdict_cache == {}

    def test_the_flag_follows_the_platform(self) -> None:
        assert probe._KEEPS_VERDICTS is (not IS_WINDOWS)

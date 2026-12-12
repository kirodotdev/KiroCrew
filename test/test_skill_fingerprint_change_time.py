"""The skill rows' stat fingerprint moves on a Windows in-place rewrite.

On Windows ``st_ctime_ns`` is the creation time, so a ``SKILL.md`` rewritten in place
at the same size with its modified time put back moved no field of
``dev:ino:ctime_ns:mtime_ns:size``, and the saved row kept the old name, description
and body across a restart. The third field there is the NTFS change time
(``platform_change_time``), which these tests stand in for where the host is not
Windows.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import platform_change_time as pct
from kiro_crew import skill_search_index as ssi
from kiro_crew.skill_runtime import catalog
from kiro_crew.skills import SkillsLoader

pytestmark = pytest.mark.xdist_group("skill_search_index")

_UNIX_SECONDS = 1_800_000_000
_FILETIME = (_UNIX_SECONDS + 11_644_473_600) * 10_000_000


def _info(ctime_ns: int) -> os.stat_result:
    """Inode 7, device 3, size 12, ``st_mtime_ns`` 5 and the given ``st_ctime_ns``."""
    fields = (stat.S_IFREG | 0o600, 7, 3, 1, 0, 0, 12, 0, 0, 0, 0.0, 0.0, 0.0, 0, 5, ctime_ns)
    return os.stat_result(fields)


def _kernel32(created: list[tuple], closed: list[int], *, handle: int = 42, change: int):
    def create_file(*args):
        created.append(args)
        return handle

    def get_info(h, info_class, ref, size):
        assert (h, info_class) == (handle, 0)
        ref._obj.ChangeTime = change
        return True

    return type(
        "K",
        (),
        {
            "CreateFileW": staticmethod(create_file),
            "GetFileInformationByHandleEx": staticmethod(get_info),
            "CloseHandle": staticmethod(lambda h: closed.append(h)),
        },
    )()


class TestPlatformChangeTime:
    def test_the_change_time_is_read_from_file_basic_info_in_unix_nanoseconds(
        self, monkeypatch
    ) -> None:
        import ctypes

        created: list[tuple] = []
        closed: list[int] = []
        fake = _kernel32(created, closed, change=_FILETIME)
        monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: fake, raising=False)

        assert pct.win_change_time_ns("C:/s/SKILL.md") == _UNIX_SECONDS * 1_000_000_000
        assert pct.win_change_time_ns("C:/s/SKILL.md", follow_links=True) is not None
        # Attribute-only access, every share mode; a link is opened as itself
        # unless the caller follows links as ``stat`` does.
        assert [(a[1], a[2], a[5]) for a in created] == [
            (0x0080, 0x0007, 0x02000000 | 0x00200000),
            (0x0080, 0x0007, 0x02000000),
        ]
        assert closed == [42, 42]

    def test_an_unset_change_time_reads_as_unknown(self, monkeypatch) -> None:
        import ctypes

        fake = _kernel32([], [], change=0)
        monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: fake, raising=False)

        assert pct.win_change_time_ns("C:/s/SKILL.md") is None

    @pytest.mark.skipif(sys.platform == "win32", reason="kernel32 exists there")
    def test_off_windows_there_is_no_ntfs_change_time(self, tmp_path: Path) -> None:
        assert pct.win_change_time_ns(tmp_path) is None

    def test_off_windows_the_change_time_is_st_ctime_ns(self, monkeypatch) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(pct, "win_change_time_ns", lambda *a, **k: pytest.fail("read"))

        assert pct.change_time_ns(_info(99), "/s/SKILL.md") == 99

    def test_on_windows_the_change_time_is_the_ntfs_one_through_links(self, monkeypatch) -> None:
        asked: list[tuple] = []
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(
            pct, "win_change_time_ns", lambda p, **k: asked.append((p, k)) or 12_345
        )

        assert pct.change_time_ns(_info(99), "C:/s/SKILL.md") == 12_345
        assert asked == [("C:/s/SKILL.md", {"follow_links": True})]

    def test_on_windows_a_failed_read_keeps_st_ctime_ns(self, monkeypatch) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(pct, "win_change_time_ns", lambda p, **k: None)

        assert pct.change_time_ns(_info(99), "C:/s/SKILL.md") == 99


class TestStatFingerprint:
    def test_the_spelling_is_dev_ino_ctime_mtime_size(self, monkeypatch) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        assert ssi.stat_fingerprint(_info(9), "/s/SKILL.md") == "3:7:9:5:12"

    def test_on_windows_a_moved_change_time_moves_the_fingerprint(self, monkeypatch) -> None:
        # Same device, inode, creation time, modified time and size: only the
        # NTFS change time tells the rewrite apart.
        change = {"ns": 100}
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(pct, "win_change_time_ns", lambda p, **k: change["ns"])
        info = _info(1)
        before = ssi.stat_fingerprint(info, "C:/s/SKILL.md")
        change["ns"] = 200

        assert before == "3:7:100:5:12"
        assert ssi.stat_fingerprint(info, "C:/s/SKILL.md") == "3:7:200:5:12"


def _windows_like_change_time(monkeypatch) -> dict[str, int]:
    """Key the third field on a stand-in NTFS change time the test moves itself.

    POSIX moves ``st_ctime_ns`` on every write, so without this the rewrite below
    would be caught here by a field Windows does not move.
    """
    changed: dict[str, int] = {}
    monkeypatch.setattr(ssi, "change_time_ns", lambda info, path: changed.get(str(path), 1))
    return changed


def _rewrite_in_place(path: Path, text: str) -> None:
    before = path.stat()
    with open(path, "r+", encoding="utf-8") as handle:
        handle.write(text)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )


def _skill_text(description: str, body: str) -> str:
    return f"---\nname: repair\ndescription: {description}\n---\n# H\n{body}\n"


class TestInPlaceRewrite:
    def test_a_restarted_loader_lists_and_searches_the_rewritten_skill(
        self, tmp_path: Path, monkeypatch, opened
    ) -> None:
        changed = _windows_like_change_time(monkeypatch)
        path = tmp_path / "skills" / "repair" / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(_skill_text("deployment", "zirconium"), encoding="utf-8")

        def loader() -> SkillsLoader:
            return opened(SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False))

        first = loader()
        assert [s["description"] for s in first.list_skills()] == ["deployment"]
        assert first.search_skills("zirconium")[0]["key"] == "repair"

        _rewrite_in_place(path, _skill_text("migrations", "germanium"))
        # The stand-in is the only field that moves: unmoved, the saved row stands,
        # which is what every Windows listing served before.
        assert [s["description"] for s in loader().list_skills()] == ["deployment"]
        changed[str(path)] = 2

        second = loader()
        assert [s["description"] for s in second.list_skills()] == ["migrations"]
        assert second.search_skills("zirconium") == []
        assert second.search_skills("germanium")[0]["key"] == "repair"

    def test_the_walk_and_the_gate_prime_key_on_the_same_fingerprint(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        changed = _windows_like_change_time(monkeypatch)
        path = tmp_path / "SKILL.md"
        path.write_text("x", encoding="utf-8")
        changed[str(path)] = 7
        st = path.stat()

        walked = catalog._catalog_fingerprints_for([("k", path, None)])
        assert walked == {str(path): f"{st.st_dev}:{st.st_ino}:7:{st.st_mtime_ns}:{st.st_size}"}

        def primed() -> dict:
            saved = {str(path): (walked[str(path)], {"_catalog_key": "k", "name": "old"})}
            loader = SimpleNamespace(
                _search_index=SimpleNamespace(metadata_snapshot=lambda: saved),
                _fm_cache={},
                _walk_vetted=set(),
            )
            catalog._prime_gate_frontmatter(loader, [("k", path, None)])
            return loader._fm_cache

        assert primed()[str(path)][1]["name"] == "old"
        changed[str(path)] = 8
        assert primed() == {}

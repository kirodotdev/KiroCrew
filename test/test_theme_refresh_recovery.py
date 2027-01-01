"""Recover a theme promotion a crash or a failed step cut short, and the routes
around it.

Covers the promotion journal (``.sources/<slug>.json.swap``: the backup name and the
old pack directory's identity) and the recovery that reads it at every step a
process can stop after, an inconclusive check, a Delete that cannot remove the
record, the refresh route's admission off the event loop, a pack with a name that
is not UTF-8, and a refresh renamed onto an editor theme's slug. The shared
helpers and fixtures are ``test_theme_refresh``'s; ``KIROCREW_HOME`` points at
``tmp_path``.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from test_theme_refresh import (
    _OWNER,
    _accent,
    _call,
    _install,
    _installed_row,
    _pack,
    _prior_file,
    _record,
    _record_file,
    _refresh,
    allow_install,
    themes_dir,
)
from theme_install_helpers import _VALID_VARS, _write

from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.dashboard import theme_sources
from kiro_crew.dashboard.handlers import themes as th
from kiro_crew.testing.links import make_dir_link

# The fixtures this module shares with test_theme_refresh, found by pytest by name.
__all__ = ["allow_install", "themes_dir"]

# ── A crash in the middle of a promotion ───────────────────────────────────


class _Crash(BaseException):
    """The process stops here: nothing after it runs. From the crash on, every
    clean-up the product would run on the way out (restoring or removing the
    set-aside record, removing the journal, recovery) is a no-op."""


def _journal_file(themes_dir: Path, slug: str = "lcars") -> Path:
    return themes_dir / ".sources" / f"{slug}.json.swap"


def _ident(path: Path) -> list[int]:
    info = os.stat(path, follow_symlinks=False)
    return [info.st_dev, info.st_ino]


def _backups(themes_dir: Path, slug: str = "lcars") -> list[str]:
    return sorted(p.name for p in themes_dir.iterdir() if p.name.startswith(f".{slug}.old-"))


#: Every step of a promotion a process can stop after (or, for ``journal-before``
#: and ``rmtree-old``, at), in order, and what recovery must make of it: the
#: record of folder ``a`` put back onto the original directory, the record of
#: folder ``b`` kept, or no record at all (never ``a``'s record on ``b``'s pack).
_CRASH_POINTS = {
    "journal-before": "a",
    "journal-after": "a",
    "stash-after": "a",
    "rename1-after": "a",
    "rename2-after": None,
    "discard-after": None,
    "rmtree-old": None,
    "record-after": "b",
    "backstop-after": "b",
    "journal-removed-after": "b",
    "rollback-after": "a",
}


def _crash_at(
    themes_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    point: str,
    *,
    b_accent: str = "#bbbbbb",
    discards_fail: bool = False,
) -> bytes:
    """Install from folder ``a`` (recorded), then stop the install from folder ``b`` at
    *point*. Returns ``a``'s record bytes. ``b_accent="#aaaaaa"`` gives ``b`` exactly
    ``a``'s bytes. ``rollback-after`` refuses the swap and stops right after the old
    pack is renamed back. *discards_fail* makes both removals of the set-aside
    record do nothing, as when they fail."""
    a = _pack(tmp_path / "a", accent="#aaaaaa")
    assert th._do_install("local", {"path": str(a)})[2] == 200
    before = _record_file(themes_dir).read_bytes()
    b = _pack(tmp_path / "b", accent=b_accent)
    dest = themes_dir / "lcars"
    crashed = [False]
    discards = [0]
    real = {
        name: getattr(theme_sources, name)
        for name in (
            "write_swap_journal",
            "stash_record_before_swap",
            "discard_stashed_record",
            "write_record",
            "remove_swap_journal",
            "settle_stashed_record",
        )
    }
    real_recover = th._recover_stashed_record_locked
    real_replace, real_rename, real_rmtree = (
        th.replace_with_retry,
        th.rename_with_retry,
        shutil.rmtree,
    )

    def _crash() -> None:
        crashed[0] = True
        raise _Crash

    def _after(name: str, label: str):  # noqa: ANN202
        def _wrapped(*args: Any, **kw: Any) -> Any:
            if crashed[0] and name in (
                "discard_stashed_record",
                "remove_swap_journal",
                "settle_stashed_record",
            ):
                return None
            if point == "journal-before" and name == "write_swap_journal":
                _crash()
            if name == "discard_stashed_record":
                discards[0] += 1
                if discards_fail:
                    return None
            out = real[name](*args, **kw)
            if point == label:
                _crash()
            return out

        return _wrapped

    def _replace(src: Any, dst: Any, **kw: Any) -> None:
        real_replace(src, dst, **kw)
        if point == "rename1-after" and Path(src) == dest:
            _crash()
        if point == "rename2-after" and Path(src).name.startswith(".install-staging-"):
            _crash()

    def _rename(src: Any, dst: Any, **kw: Any) -> None:
        real_rename(src, dst, **kw)
        if (
            point == "rollback-after"
            and Path(src).name.startswith(".lcars.old-")
            and not crashed[0]
        ):
            _crash()

    def _rmtree(path: Any, *args: Any, **kw: Any) -> None:
        if point == "rmtree-old" and Path(path).name.startswith(".lcars.old-"):
            _crash()
        real_rmtree(path, *args, **kw)

    def _recover(slug: str) -> str:
        return "none" if crashed[0] else real_recover(slug)

    with monkeypatch.context() as m:
        m.setattr(
            theme_sources, "write_swap_journal", _after("write_swap_journal", "journal-after")
        )
        m.setattr(
            theme_sources,
            "stash_record_before_swap",
            _after("stash_record_before_swap", "stash-after"),
        )
        discard = _after("discard_stashed_record", "")

        def _discard(slug: str) -> None:
            discard(slug)
            if not crashed[0] and point == "discard-after" and discards[0] == 1:
                _crash()
            if not crashed[0] and point == "backstop-after" and discards[0] == 2:
                _crash()

        m.setattr(theme_sources, "discard_stashed_record", _discard)
        m.setattr(theme_sources, "write_record", _after("write_record", "record-after"))
        m.setattr(
            theme_sources,
            "remove_swap_journal",
            _after("remove_swap_journal", "journal-removed-after"),
        )
        m.setattr(theme_sources, "settle_stashed_record", _after("settle_stashed_record", ""))
        m.setattr(th, "_recover_stashed_record_locked", _recover)
        m.setattr(th, "replace_with_retry", _replace)
        m.setattr(th, "rename_with_retry", _rename)
        m.setattr(shutil, "rmtree", _rmtree)
        if point == "rollback-after":
            m.setattr(th, "_tree_contains_directory", lambda root, st: True)
        with pytest.raises(_Crash):
            th._do_install("local", {"path": str(b)})
    assert crashed[0], point
    return before


class TestCrashMidPromotion:
    """A promotion writes a journal (the backup name and the old pack directory's
    identity) and sets the old record aside, both on disk, before it swaps
    directories. Whatever step a process stops after, the next list, read, refresh
    or install puts the old record back only onto that very directory (renaming it
    back from the backup first when the slug is empty), never onto another one,
    however alike its bytes, and leaves no set-aside record, journal or backup."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("entry", ["list", "read"])
    @pytest.mark.parametrize("b_accent", ["#bbbbbb", "#aaaaaa"])
    @pytest.mark.parametrize("point", sorted(_CRASH_POINTS))
    async def test_every_crash_point_recovers_to_a_true_record(
        self,
        themes_dir: Path,
        allow_install: None,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        point: str,
        b_accent: str,
        entry: str,
    ) -> None:
        before = _crash_at(themes_dir, tmp_path, monkeypatch, point, b_accent=b_accent)
        if entry == "list":
            status, body = await _call("GET", "/api/themes", user=_OWNER)
            assert status == 200
            row = _installed_row(body["themes"])
            refreshable = row["refreshable"]
        else:
            refreshable = th._read_record_recovering("lcars") is not None
        expected = _CRASH_POINTS[point]
        assert (themes_dir / "lcars").is_dir(), point
        if expected == "a":
            assert refreshable is True
            assert _record_file(themes_dir).read_bytes() == before
            assert _accent(themes_dir) == "#aaaaaa"
        elif expected == "b":
            assert refreshable is True
            assert _record(themes_dir)["path"] == str((tmp_path / "b").resolve())
            assert _accent(themes_dir) == b_accent
        else:
            # B's pack is at the slug, with no record: never A's, even when B holds
            # A's exact bytes from another folder.
            assert refreshable is False
            assert not _record_file(themes_dir).exists()
            assert _accent(themes_dir) == b_accent
        assert not _prior_file(themes_dir).exists()
        assert not _journal_file(themes_dir).exists()
        assert _backups(themes_dir) == []

    @pytest.mark.asyncio
    async def test_a_crash_between_the_renames_puts_the_pack_back_for_refresh(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Stopped after the old pack was moved to its backup and before the new one
        landed: nothing is at the slug, and the list skips dot-named directories.
        Refresh recovers first, so it finds the pack again rather than answering 404."""
        before = _crash_at(themes_dir, tmp_path, monkeypatch, "rename1-after")
        assert not (themes_dir / "lcars").exists() and len(_backups(themes_dir)) == 1
        _pack(tmp_path / "a", accent="#cccccc")
        status, out = await _refresh()
        assert status == 200 and out["refresh"]["changed"] is True, out
        assert _accent(themes_dir) == "#cccccc"
        assert _record(themes_dir)["path"] == json.loads(before)["path"]
        assert _backups(themes_dir) == [] and not _journal_file(themes_dir).exists()

    def test_the_backup_comes_back_with_the_identity_it_left_with(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename1-after")
        (backup,) = _backups(themes_dir)
        journal = json.loads(_journal_file(themes_dir).read_text("utf-8"))
        assert journal["backup"] == backup
        assert journal["identity"][:2] == _ident(themes_dir / backup)
        assert th._read_record_recovering("lcars") is not None
        assert _ident(themes_dir / "lcars") == journal["identity"][:2]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("how", ["copied", "linked"])
    async def test_the_record_never_goes_onto_another_directory(
        self,
        themes_dir: Path,
        allow_install: None,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        how: str,
    ) -> None:
        """Stopped before the swap, then the directory at the slug is replaced by one
        with the same bytes (a copy), or by a link to the original: neither is the
        journal's directory, so the record is removed, not restored. The copy is made
        while the original still exists and then renamed into place, as a promotion
        makes its stage, so it cannot reuse the original's inode (a reused one is
        its own case, below)."""
        _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        pack = themes_dir / "lcars"
        moved = tmp_path / "moved-pack"
        if how == "copied":
            copy = themes_dir / ".lcars-copy"
            shutil.copytree(pack, copy)
            shutil.copytree(pack, moved)
            shutil.rmtree(pack)
            rename_with_retry(copy, pack)
        else:
            shutil.copytree(pack, moved)
            shutil.rmtree(pack)
            make_dir_link(pack, moved)
        assert th._read_record_recovering("lcars") is None
        assert not _record_file(themes_dir).exists() and not _prior_file(themes_dir).exists()
        assert not _journal_file(themes_dir).exists()

    def test_a_reused_inode_number_is_not_the_original_directory(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A directory made after the original was deleted can get its freed inode
        number. Where the filesystem keeps a creation time, the journal holds it too,
        and a directory with the same device and inode but another creation time is
        another directory: the record is removed, not restored."""
        probe = tmp_path / "birth-probe"
        probe.mkdir()
        if th.birth_time(os.stat(probe, follow_symlinks=False), path=str(probe)) is None:
            pytest.skip("this filesystem keeps no directory creation time")
        _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        real_birth = th.birth_time
        monkeypatch.setattr(
            th, "birth_time", lambda info, **kw: (real_birth(info, **kw) or 0.0) + 1.0
        )
        assert th._read_record_recovering("lcars") is None
        assert not _record_file(themes_dir).exists() and not _prior_file(themes_dir).exists()

    def test_an_edit_inside_the_original_directory_keeps_its_record(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The record names where the directory came from; a file edited inside that
        very directory does not change it, and recovery reads no pack file."""
        before = _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        _pack(themes_dir / "lcars", accent="#eeeeee")
        assert th._read_record_recovering("lcars") is not None
        assert _record_file(themes_dir).read_bytes() == before

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
    def test_an_unreadable_pack_file_does_not_cost_the_record(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Recovery proves the directory by its identity and reads no file in it, so a
        pack file that cannot be read just then changes nothing."""
        if os.geteuid() == 0:
            pytest.skip("root reads a file whatever its mode")
        before = _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        variables = themes_dir / "lcars" / "variables.json"
        os.chmod(variables, 0)
        try:
            assert th._read_record_recovering("lcars") is not None
        finally:
            os.chmod(variables, stat.S_IRUSR | stat.S_IWUSR)
        assert _record_file(themes_dir).read_bytes() == before

    @pytest.mark.parametrize("what", ["pack-dir", "journal", "set-aside-record", "backup"])
    def test_an_inconclusive_check_keeps_every_file_for_a_later_read(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str
    ) -> None:
        """A check that fails for a reason other than absence proves nothing: the
        set-aside record and the journal stay, and a later read finishes the job."""
        point = "rename1-after" if what == "backup" else "stash-after"
        before = _crash_at(themes_dir, tmp_path, monkeypatch, point)
        prior, journal = (
            _prior_file(themes_dir).read_bytes(),
            _journal_file(themes_dir).read_bytes(),
        )
        with monkeypatch.context() as m:
            if what in ("pack-dir", "backup"):
                real_identity = th._dir_identity
                target = "lcars" if what == "pack-dir" else ".lcars.old-"

                def _identity(path: Path) -> tuple[str, list[int] | None]:
                    return ("error", None) if path.name.startswith(target) else real_identity(path)

                m.setattr(th, "_dir_identity", _identity)
            else:
                real_read = theme_sources._read_leaf_checked
                real_state = theme_sources._entry_state
                suffix = ".json.swap" if what == "journal" else ".json.prior"

                def _read(fd: int, name: str) -> tuple[str, bytes | None]:
                    return ("error", None) if name.endswith(suffix) else real_read(fd, name)

                def _state(fd: int, name: str) -> str:
                    return "error" if name.endswith(suffix) else real_state(fd, name)

                m.setattr(theme_sources, "_read_leaf_checked", _read)
                m.setattr(theme_sources, "_entry_state", _state)
            assert th._read_record_recovering("lcars") is None
            assert _prior_file(themes_dir).read_bytes() == prior
            assert _journal_file(themes_dir).read_bytes() == journal
            # An install meanwhile is refused rather than overwriting them.
            c = _pack(tmp_path / "c", accent="#dddddd")
            _, err, status = th._do_install("local", {"path": str(c)})
            assert status == 503 and err == th._THEME_SOURCE_RECORD_STUCK
        assert th._read_record_recovering("lcars") is not None
        assert _record_file(themes_dir).read_bytes() == before
        assert not _prior_file(themes_dir).exists() and not _journal_file(themes_dir).exists()

    def test_a_read_while_a_promotion_holds_the_lock_leaves_the_files_to_it(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The list and refresh read without the per-slug lock. Files seen while a
        promotion holds the lock are that promotion's own, so the read answers from
        the live record without waiting and without touching them."""
        before = _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        with th._theme_install_lock("lcars"):
            assert th._read_record_recovering("lcars") is None
            assert _prior_file(themes_dir).read_bytes() == before
            assert _journal_file(themes_dir).exists()
        assert th._read_record_recovering("lcars") is not None
        assert _record_file(themes_dir).read_bytes() == before

    @pytest.mark.parametrize("point", ["stash-after", "rename1-after"])
    def test_with_no_directory_identity_the_pack_stays_unrecorded(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: str
    ) -> None:
        """A filesystem that reports no identity (``st_ino == 0``) leaves the journal
        with none: nothing proves the directory, so the record is removed (never put on
        a pack it might not describe), while the backup still comes back by its name."""
        real_identity = th._dir_identity

        def _no_ino(path: Path) -> tuple[str, list[int] | None]:
            state, _ = real_identity(path)
            return state, None

        monkeypatch.setattr(th, "_dir_identity", _no_ino)
        _crash_at(themes_dir, tmp_path, monkeypatch, point)
        assert json.loads(_journal_file(themes_dir).read_text("utf-8"))["identity"] is None
        assert th._read_record_recovering("lcars") is None
        assert (themes_dir / "lcars").is_dir() and _accent(themes_dir) == "#aaaaaa"
        assert not _record_file(themes_dir).exists() and not _prior_file(themes_dir).exists()
        assert not _journal_file(themes_dir).exists() and _backups(themes_dir) == []

    @pytest.mark.parametrize(
        "journal",
        [
            "not json",
            json.dumps({"schema": 1, "slug": "lcars", "backup": "lcars-other", "identity": None}),
            json.dumps({"schema": 1, "slug": "lcars", "backup": "../elsewhere", "identity": None}),
            json.dumps(
                {
                    "schema": 1,
                    "slug": "lcars",
                    "backup": ".other.old-0123456789ab",
                    "identity": None,
                }
            ),
            json.dumps(
                {"schema": 1, "slug": "lcars", "backup": ".lcars.old-XYZ", "identity": None}
            ),
            json.dumps(
                {
                    "schema": 2,
                    "slug": "lcars",
                    "backup": ".lcars.old-0123456789ab",
                    "identity": None,
                }
            ),
            json.dumps(
                {"schema": 1, "slug": "lcars", "backup": ".lcars.old-0123456789ab", "identity": [1]}
            ),
            "link",
        ],
    )
    def test_a_journal_this_code_did_not_write_moves_no_directory(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, journal: str
    ) -> None:
        """Recovery renames and removes only a backup a well-formed journal names, and
        only by the swap's own ``.<slug>.old-<12 hex>`` name. Any other journal proves
        nothing: no directory moves, the record is removed, so is the journal."""
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename1-after")
        (backup,) = _backups(themes_dir)
        decoy = themes_dir / "lcars-other"
        decoy.mkdir()
        if journal == "link":
            target = tmp_path / "journal-target.json"
            target.write_bytes(_journal_file(themes_dir).read_bytes())
            _journal_file(themes_dir).unlink()
            try:
                os.symlink(target, _journal_file(themes_dir))
            except (OSError, NotImplementedError):
                pytest.skip("symlinks are not available here")
        else:
            _journal_file(themes_dir).write_text(journal, encoding="utf-8")
        assert th._read_record_recovering("lcars") is None
        assert not (themes_dir / "lcars").exists() and _backups(themes_dir) == [backup]
        assert decoy.is_dir() and not (tmp_path / "elsewhere").exists()
        assert not _prior_file(themes_dir).exists()
        assert not os.path.lexists(_journal_file(themes_dir))

    def test_a_set_aside_record_with_no_journal_is_not_restored(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every promotion that sets a record aside over an existing pack writes the
        journal first, so a set-aside record without one proves no directory."""
        _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        _journal_file(themes_dir).unlink()
        assert th._read_record_recovering("lcars") is None
        assert not _record_file(themes_dir).exists() and not _prior_file(themes_dir).exists()

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
    def test_the_journal_is_owner_only_and_never_read_as_a_record(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        journal = _journal_file(themes_dir)
        assert stat.S_IMODE(journal.stat().st_mode) == 0o600
        body = json.loads(journal.read_text("utf-8"))
        assert sorted(body) == ["backup", "identity", "schema", "slug"]
        assert body["identity"][:2] == _ident(themes_dir / "lcars")
        assert sorted(p.name for p in (themes_dir / ".sources").iterdir()) == [
            "lcars.json.prior",
            "lcars.json.swap",
        ]
        assert theme_sources.read_record("lcars") is None

    def test_a_windows_journal_is_written_owner_only(
        self, themes_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[dict[str, Any]] = []

        def _atomic_write(path: Path, content: str | bytes, **kw: Any) -> None:
            calls.append({"name": Path(path).name, **kw})
            Path(path).write_bytes(content if isinstance(content, bytes) else content.encode())

        monkeypatch.setattr(theme_sources, "IS_POSIX", False)
        monkeypatch.setattr(theme_sources, "atomic_write", _atomic_write)
        assert theme_sources.write_swap_journal("lcars", ".lcars.old-0123456789ab", [1, 2]) is True
        assert calls == [{"name": "lcars.json.swap", "restrict_to_owner": True}]

    @pytest.mark.asyncio
    async def test_the_list_runs_no_recovery_when_nothing_is_left_over(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await _install({"type": "local", "path": str(_pack(tmp_path / "a"))})
        shutil.copytree(_pack(tmp_path / "b", slug="other"), themes_dir / "other")  # unrecorded

        def _no_recovery(slug: str) -> str:
            raise AssertionError(f"the list ran recovery for {slug}")

        monkeypatch.setattr(th, "_recover_stashed_record_locked", _no_recovery)
        status, body = await _call("GET", "/api/themes", user=_OWNER)
        assert status == 200
        assert _installed_row(body["themes"])["refreshable"] is True
        assert _installed_row(body["themes"], "other")["refreshable"] is False

    @pytest.mark.asyncio
    async def test_the_live_record_wins_over_a_leftover(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "record-after", discards_fail=True)
        new = _record_file(themes_dir).read_bytes()
        assert _prior_file(themes_dir).exists() and _journal_file(themes_dir).exists()
        status, body = await _call("GET", "/api/themes", user=_OWNER)
        assert status == 200 and _installed_row(body["themes"])["refreshable"] is True
        assert _record_file(themes_dir).read_bytes() == new
        assert not _prior_file(themes_dir).exists() and not _journal_file(themes_dir).exists()

    @pytest.mark.asyncio
    async def test_delete_removes_the_leftovers_too(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "record-after", discards_fail=True)
        status, _ = await _call("DELETE", "/api/themes/lcars")
        assert status == 200 and not (themes_dir / "lcars").exists()
        assert sorted(p.name for p in (themes_dir / ".sources").iterdir()) == []

    def test_a_stale_leftover_is_replaced_not_kept_beside_the_new_one(
        self, themes_dir: Path
    ) -> None:
        """Called directly (the install resolves leftovers first), setting a record
        aside over an older set-aside file replaces it: one per slug, never two."""
        d = themes_dir / ".sources"
        d.mkdir()
        (d / "lcars.json.prior").write_text("stale", encoding="utf-8")
        (d / "lcars.json").write_text("live", encoding="utf-8")
        assert theme_sources.stash_record_before_swap("lcars") is True
        assert sorted(p.name for p in d.iterdir()) == ["lcars.json.prior"]
        assert (d / "lcars.json.prior").read_text("utf-8") == "live"

    @pytest.mark.parametrize("failure", ["unlink-refused", "raises"])
    def test_a_failed_early_removal_never_leaves_the_old_record_on_the_new_pack(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
    ) -> None:
        """The removal right after landing fails once. Refused by the OS, it logs and
        the install goes on: the new record is written and the backstop removes the
        set-aside file. Raising something else, it leaves the landed flag set, and the
        promotion's handler finds a directory that is not the journal's, so the file
        goes and the new pack stays unrecorded."""

        class _Injected(BaseException):
            pass

        a = _pack(tmp_path / "a", accent="#aaaaaa")
        assert th._do_install("local", {"path": str(a)})[2] == 200
        b = _pack(tmp_path / "b", accent="#bbbbbb")
        calls = [0]
        real_unlink_at, real_discard = (
            theme_sources._unlink_at,
            theme_sources.discard_stashed_record,
        )

        def _unlink_at(fd: int, name: str) -> None:
            # Refuse the first removal once B is at the slug: the early one. (The
            # stash's own clean-up of a stale file runs while A is still there.)
            if name.endswith(".json.prior") and _accent(themes_dir) == "#bbbbbb":
                calls[0] += 1
                if calls[0] == 1:
                    raise PermissionError(13, "Permission denied")
            real_unlink_at(fd, name)

        def _discard(slug: str) -> None:
            calls[0] += 1
            if calls[0] == 1:
                raise _Injected("the early removal failed")
            real_discard(slug)

        with monkeypatch.context() as m:
            if failure == "unlink-refused":
                m.setattr(theme_sources, "_unlink_at", _unlink_at)
                assert th._do_install("local", {"path": str(b)})[2] == 200
                assert _record(themes_dir)["path"] == str(b.resolve())
                assert calls[0] >= 2  # the early removal, then the backstop
            else:
                m.setattr(theme_sources, "discard_stashed_record", _discard)
                with pytest.raises(_Injected):
                    th._do_install("local", {"path": str(b)})
                assert not _record_file(themes_dir).exists()
        assert _accent(themes_dir) == "#bbbbbb" and not _prior_file(themes_dir).exists()
        assert not _journal_file(themes_dir).exists()
        recovered = th._read_record_recovering("lcars")
        if failure == "unlink-refused":
            assert recovered is not None and recovered["path"] == str(b.resolve())
        else:
            assert recovered is None


class TestRecoveryOnUnreliableReads:
    """An identity or journal read that fails is inconclusive and moves nothing; a
    directory identity that changes across a rename still keeps a failed install's
    record and keeps a cut-short promotion's pack listed."""

    @staticmethod
    def _birth_time_available(tmp_path: Path) -> bool:
        probe = tmp_path / "birth-probe"
        probe.mkdir()
        return th.birth_time(os.stat(probe, follow_symlinks=False), path=str(probe)) is not None

    @pytest.mark.parametrize("point", ["stash-after", "rename1-after"])
    def test_a_failed_creation_time_read_keeps_everything(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: str
    ) -> None:
        """The journal holds a creation time, and reading it now fails (``statx``
        refused): that proves neither the same directory nor another. Nothing is
        removed, a pack in its backup is still put back at the slug, and a later
        read restores the record."""
        if not self._birth_time_available(tmp_path):
            pytest.skip("this filesystem keeps no directory creation time")
        before = _crash_at(themes_dir, tmp_path, monkeypatch, point)
        with monkeypatch.context() as m:
            m.setattr(th, "birth_time", lambda info, **kw: None)
            assert th._read_record_recovering("lcars") is None
        assert (themes_dir / "lcars").is_dir() and _backups(themes_dir) == []
        assert _prior_file(themes_dir).read_bytes() == before
        assert _journal_file(themes_dir).exists()
        assert th._read_record_recovering("lcars") is not None
        assert _record_file(themes_dir).read_bytes() == before
        assert not _prior_file(themes_dir).exists() and not _journal_file(themes_dir).exists()

    def test_a_windows_journal_read_error_keeps_everything(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The Windows reader answers None for a read that failed (a sharing
        violation) as for an entry it refuses. A regular journal it could not read
        is inconclusive, not a journal this code did not write."""
        before = _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        real_read = theme_sources.safe_read_file_bytes_nolink

        def _sharing_violation(raw: str, *a: Any, **k: Any) -> bytes | None:
            return None if raw.endswith(".json.swap") else real_read(raw, *a, **k)

        with monkeypatch.context() as m:
            m.setattr(theme_sources, "IS_POSIX", False)
            m.setattr(theme_sources, "safe_read_file_bytes_nolink", _sharing_violation)
            assert theme_sources.read_swap_journal("lcars") == ("unreadable", None)
            assert th._read_record_recovering("lcars") is None
        assert _prior_file(themes_dir).read_bytes() == before
        assert _journal_file(themes_dir).exists()
        assert th._read_record_recovering("lcars") is not None
        assert _record_file(themes_dir).read_bytes() == before

    def test_a_windows_journal_that_is_a_link_is_unproven(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        journal = _journal_file(themes_dir)
        target = tmp_path / "journal-target.json"
        target.write_bytes(journal.read_bytes())
        journal.unlink()
        try:
            os.symlink(target, journal)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks are not available here")
        with monkeypatch.context() as m:
            m.setattr(theme_sources, "IS_POSIX", False)
            assert theme_sources.read_swap_journal("lcars") == ("unproven", None)

    @staticmethod
    def _shifting_identity(monkeypatch: pytest.MonkeyPatch, themes_dir: Path) -> None:
        """Report a directory id that changes on every directory rename under the
        themes directory, as a filesystem that derives it from the entry does."""
        epoch = [0]
        real_identity = th._dir_identity
        real_replace, real_rename = th.replace_with_retry, th.rename_with_retry

        def _identity(path: Path) -> tuple[str, list[int] | None]:
            state, ident = real_identity(path)
            if ident is None:
                return state, None
            return state, [ident[0], ident[1] + 1_000_000 * epoch[0]]

        def _bump(self: Path) -> None:
            if self.parent == themes_dir and self.is_dir():
                epoch[0] += 1

        def _replace(src: Any, dst: Any, **kw: Any) -> None:
            _bump(Path(src))
            real_replace(src, dst, **kw)

        def _rename(src: Any, dst: Any, **kw: Any) -> None:
            _bump(Path(src))
            real_rename(src, dst, **kw)

        monkeypatch.setattr(th, "_dir_identity", _identity)
        monkeypatch.setattr(th, "replace_with_retry", _replace)
        monkeypatch.setattr(th, "rename_with_retry", _rename)

    @pytest.mark.parametrize("failure", ["swap-refused", "landing-rename-raises"])
    def test_unstable_identity_failed_swap(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
    ) -> None:
        """The swap fails before the new pack lands and the old pack is renamed back:
        it is the old pack whatever id the filesystem now reports, so it keeps its
        record."""
        self._shifting_identity(monkeypatch, themes_dir)
        a = _pack(tmp_path / "a", accent="#aaaaaa")
        assert th._do_install("local", {"path": str(a)})[2] == 200
        before = _record_file(themes_dir).read_bytes()
        b = _pack(tmp_path / "b", accent="#bbbbbb")
        with monkeypatch.context() as m:
            if failure == "swap-refused":
                m.setattr(th, "_tree_contains_directory", lambda root, st: True)
                _, err, status = th._do_install("local", {"path": str(b)})
                assert status == 400 and "moved into the install destination" in (err or "")
            else:
                shifted = th.replace_with_retry

                def _refuse_landing(src: Any, dst: Any, **kw: Any) -> None:
                    if Path(src).name.startswith(".install-staging-"):
                        raise PermissionError(13, "The process cannot access the file")
                    shifted(src, dst, **kw)

                m.setattr(th, "replace_with_retry", _refuse_landing)
                with pytest.raises(PermissionError):
                    th._do_install("local", {"path": str(b)})
        assert _accent(themes_dir) == "#aaaaaa"
        assert _record_file(themes_dir).read_bytes() == before
        assert not _prior_file(themes_dir).exists() and not _journal_file(themes_dir).exists()
        assert _backups(themes_dir) == []

    @pytest.mark.asyncio
    async def test_unstable_identity_rename1_crash(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Stopped between the renames on such a filesystem: the backup is put back by
        the journal's own name, so the pack is listed again; an id that changed on the
        rename does not prove it is the original, so it stays unrecorded rather than
        risk a wrong record."""
        self._shifting_identity(monkeypatch, themes_dir)
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename1-after")
        assert not (themes_dir / "lcars").exists() and len(_backups(themes_dir)) == 1
        status, body = await _call("GET", "/api/themes", user=_OWNER)
        assert status == 200
        assert _installed_row(body["themes"])["refreshable"] is False
        assert _accent(themes_dir) == "#aaaaaa" and _backups(themes_dir) == []
        assert not _prior_file(themes_dir).exists() and not _journal_file(themes_dir).exists()

    @staticmethod
    def _journal_without_birth_time(monkeypatch: pytest.MonkeyPatch) -> None:
        """Write the next journal as a failed creation-time read leaves it: device and
        inode only."""
        real_write = theme_sources.write_swap_journal

        def _write(slug: str, backup: str, identity: list[int] | None) -> bool:
            return real_write(slug, backup, identity[:2] if identity else identity)

        monkeypatch.setattr(theme_sources, "write_swap_journal", _write)

    def test_journal_written_without_birth_time_then_failed_swap(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A journal holding device and inode only is compared by them alone, so the
        slug resolves: the failed install keeps the old record, leaves no journal, and
        the next install answers 200, not 503."""
        if not self._birth_time_available(tmp_path):
            pytest.skip("this filesystem keeps no directory creation time")
        a = _pack(tmp_path / "a", accent="#aaaaaa")
        assert th._do_install("local", {"path": str(a)})[2] == 200
        before = _record_file(themes_dir).read_bytes()
        with monkeypatch.context() as m:
            self._journal_without_birth_time(m)
            m.setattr(th, "_tree_contains_directory", lambda root, st: True)
            _, err, status = th._do_install(
                "local", {"path": str(_pack(tmp_path / "b", accent="#bbbbbb"))}
            )
            assert status == 400 and "moved into the install destination" in (err or "")
        assert _record_file(themes_dir).read_bytes() == before
        assert not _journal_file(themes_dir).exists() and not _prior_file(themes_dir).exists()
        c = _pack(tmp_path / "c", accent="#cccccc")
        assert th._do_install("local", {"path": str(c)})[2] == 200
        assert _record(themes_dir)["path"] == str(c.resolve())

    def test_journal_without_birth_time_crash_then_reads(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Stopped after the stash with such a journal: the next read restores the
        record onto the same directory, and the next install answers 200."""
        if not self._birth_time_available(tmp_path):
            pytest.skip("this filesystem keeps no directory creation time")
        with monkeypatch.context() as m:
            self._journal_without_birth_time(m)
            before = _crash_at(themes_dir, tmp_path, m, "stash-after")
        assert len(json.loads(_journal_file(themes_dir).read_text("utf-8"))["identity"]) == 2
        assert th._read_record_recovering("lcars") is not None
        assert _record_file(themes_dir).read_bytes() == before
        assert not _journal_file(themes_dir).exists() and not _prior_file(themes_dir).exists()
        c = _pack(tmp_path / "c", accent="#cccccc")
        assert th._do_install("local", {"path": str(c)})[2] == 200

    @pytest.mark.parametrize("point", ["rename2-after", "rmtree-old"])
    def test_a_backup_whose_creation_time_cannot_be_read_waits_for_proof(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: str
    ) -> None:
        """A crash after landing, and the backup's creation time cannot be read now, so
        nothing proves it is the displaced old pack rather than a directory that reused
        its inode. It stays with the journal, and once the read works it goes, as the
        swap would have removed it."""
        if not self._birth_time_available(tmp_path):
            pytest.skip("this filesystem keeps no directory creation time")
        _crash_at(themes_dir, tmp_path, monkeypatch, point)
        assert len(_backups(themes_dir)) == 1
        real_birth = th.birth_time

        def _birth(info: os.stat_result, *, path: str | None = None, **kw: Any) -> float | None:
            return (
                None
                if path and Path(path).name.startswith(".lcars.old-")
                else real_birth(info, path=path, **kw)
            )

        with monkeypatch.context() as m:
            m.setattr(th, "birth_time", _birth)
            assert th._recover_stashed_record_locked("lcars") == "inconclusive"
        assert _accent(themes_dir) == "#bbbbbb" and len(_backups(themes_dir)) == 1
        assert _journal_file(themes_dir).exists()
        assert th._read_record_recovering("lcars") is None
        assert _accent(themes_dir) == "#bbbbbb" and _backups(themes_dir) == []
        assert not _journal_file(themes_dir).exists() and not _prior_file(themes_dir).exists()

    @pytest.mark.asyncio
    async def test_delete_after_a_stop_between_the_renames_leaves_nothing(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Delete resolves the leftovers first, so the old pack in its backup is put
        back and deleted with the rest, not left where nothing lists it."""
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename1-after")
        assert len(_backups(themes_dir)) == 1
        status, _ = await _call("DELETE", "/api/themes/lcars")
        assert status == 200
        assert not (themes_dir / "lcars").exists() and _backups(themes_dir) == []
        assert sorted(p.name for p in (themes_dir / ".sources").iterdir()) == []

    def test_a_file_at_the_slug_leaves_the_backup_alone(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Something other than a directory at the slug while the old pack is in its
        backup: nothing proves what happened, so nothing moves or goes."""
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename1-after")
        (backup,) = _backups(themes_dir)
        (themes_dir / "lcars").write_text("not a pack", encoding="utf-8")
        assert th._read_record_recovering("lcars") is None
        assert _backups(themes_dir) == [backup]
        assert _prior_file(themes_dir).exists() and _journal_file(themes_dir).exists()

    def test_a_windows_name_with_any_unpaired_surrogate_digests(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A Windows name may hold an unpaired surrogate outside the escape range
        POSIX uses; the digest encodes it rather than failing the install."""
        with monkeypatch.context() as m:
            m.setattr(theme_sources, "IS_WINDOWS", True)
            assert theme_sources._name_bytes("a\ud800b") == b"a\xed\xa0\x80b"
        m2 = b"caf\xe9".decode("utf-8", "surrogateescape")
        with monkeypatch.context() as m:
            m.setattr(theme_sources, "IS_WINDOWS", False)
            assert theme_sources._name_bytes(m2) == b"caf\xe9"


class TestDeleteReportsAKeptRecord:
    """Delete removes the pack and its source record in one critical section. When
    the record cannot be removed it says so (``theme_delete_incomplete``), and a
    retried Delete clears it even though the pack is already gone."""

    @pytest.mark.asyncio
    async def test_a_record_that_will_not_go_is_reported_and_a_retry_clears_it(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await _install({"type": "local", "path": str(_pack(tmp_path / "a"))})
        real_unlink_at = theme_sources._unlink_at

        def _refuse(fd: int, name: str) -> None:
            if name == "lcars.json":
                raise PermissionError(13, "Permission denied")
            real_unlink_at(fd, name)

        with monkeypatch.context() as m:
            m.setattr(theme_sources, "_unlink_at", _refuse)
            status, out = await _call("DELETE", "/api/themes/lcars")
        assert status == 500 and out["code"] == "theme_delete_incomplete", out
        assert "source record" in out["error"] and str(themes_dir) not in out["error"]
        assert not (themes_dir / "lcars").exists() and _record_file(themes_dir).is_file()
        status, out = await _call("DELETE", "/api/themes/lcars")
        assert status == 200, out
        assert not _record_file(themes_dir).exists()
        status, out = await _call("DELETE", "/api/themes/lcars")
        assert status == 404

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
    @pytest.mark.asyncio
    async def test_a_read_only_records_directory_is_reported(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        if os.geteuid() == 0:
            pytest.skip("root unlinks whatever the directory's mode")
        await _install({"type": "local", "path": str(_pack(tmp_path / "a"))})
        d = themes_dir / ".sources"
        os.chmod(d, stat.S_IRUSR | stat.S_IXUSR)
        try:
            status, out = await _call("DELETE", "/api/themes/lcars")
            assert status == 500 and out["code"] == "theme_delete_incomplete", out
            assert _record_file(themes_dir).is_file()
        finally:
            os.chmod(d, stat.S_IRWXU)
        status, _ = await _call("DELETE", "/api/themes/lcars")
        assert status == 200 and not _record_file(themes_dir).exists()

    @pytest.mark.asyncio
    async def test_a_retry_takes_the_slug_lock(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await _install({"type": "local", "path": str(_pack(tmp_path / "a"))})
        shutil.rmtree(themes_dir / "lcars")
        held: list[bool] = []
        real_remove = theme_sources.remove_record

        def _remove(slug: str) -> bool:
            held.append(th._theme_install_lock(slug).locked())
            return real_remove(slug)

        monkeypatch.setattr(theme_sources, "remove_record", _remove)
        status, _ = await _call("DELETE", "/api/themes/lcars")
        assert status == 200 and held == [True] and not _record_file(themes_dir).exists()


class TestRefreshAdmissionOffTheLoop:
    @pytest.mark.asyncio
    async def test_admission_runs_in_the_executor_before_the_refresh(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Admission reads the governance profile store, which can be on a network
        data home, so it must not run on the event loop's thread."""
        import threading

        await _install({"type": "local", "path": str(_pack(tmp_path / "a"))})
        seen: list[tuple[str, str]] = []
        real_admission = th._theme_install_admission

        def _admission(tool_name: str = "api_themes_install") -> Any:
            seen.append((tool_name, threading.current_thread().name))
            return real_admission(tool_name)

        monkeypatch.setattr(th, "_theme_install_admission", _admission)
        loop_thread = threading.current_thread().name
        status, out = await _refresh()
        assert status == 200, out
        assert seen and seen[0][0] == "api_themes_refresh"
        assert seen[0][1] != loop_thread


class TestDigestOfNonUtf8Names:
    @pytest.mark.skipif(
        sys.platform in ("win32", "darwin"),
        reason="NTFS and APFS hold names as Unicode, so a name that is not UTF-8 cannot exist",
    )
    @pytest.mark.asyncio
    async def test_a_pack_with_a_name_that_is_not_utf8_installs_and_refreshes(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        from theme_install_helpers import _make_tiered

        src = _make_tiered(
            tmp_path,
            level=1,
            slug="lcars",
            extra={"styles/fonts/display.woff2": b"wOF2" + b"\x00" * 32},
        )
        raw = os.path.join(os.fsencode(src), b"styles", b"fonts", b"caf\xe9.woff2")
        try:
            with open(raw, "wb") as fh:
                fh.write(b"wOF2" + b"\x00" * 32)
        except OSError as exc:
            pytest.skip(f"this filesystem refuses a name that is not UTF-8: {exc}")
        digest = theme_sources.snapshot_digest(src)
        # The name is hashed as the bytes the filesystem holds.
        assert len(digest) == 64
        body = await _install({"type": "local", "path": str(src)})
        assert body["slug"] == "lcars"
        assert _record(themes_dir)["content_sha256"] == digest
        status, out = await _refresh()
        assert status == 200 and out["refresh"]["changed"] is False, out


class TestRefreshRenameOntoAnEditorTheme:
    @pytest.mark.asyncio
    async def test_a_rename_onto_an_editor_themes_slug_says_the_slug_changed(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        src = _pack(tmp_path / "pack", accent="#111111")
        await _install({"type": "local", "path": str(src)})
        editor = themes_dir / "renamed.json"
        editor.write_text(json.dumps({"slug": "renamed", "name": "Mine"}), encoding="utf-8")
        before = editor.read_bytes()
        _pack(src, slug="renamed", name="Renamed", accent="#222222")
        status, out = await _refresh()
        assert status == 409 and out["code"] == "theme_refresh_slug_changed", out
        assert editor.read_bytes() == before
        assert _accent(themes_dir) == "#111111" and _record(themes_dir)["path"] == str(
            src.resolve()
        )


# ── The backup recovery removes, and every writer settling first ──────────


def _swap_in_another_backup(themes_dir: Path, backup: str) -> Path:
    """Put a different directory where the swap's backup is, under its name, as a
    restored snapshot would. It is made before the original goes, so it cannot
    reuse the original's inode number."""
    other = themes_dir / ".restored-copy"
    other.mkdir()
    (other / "keep.txt").write_text("restored", encoding="utf-8")
    shutil.rmtree(themes_dir / backup)
    rename_with_retry(other, themes_dir / backup)
    return themes_dir / backup / "keep.txt"


class TestTheBackupRecoveryRemoves:
    def test_a_backup_with_another_identity_is_left_alone(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Once a promotion has landed, recovery removes the backup only while it is
        the directory the journal identified: another directory under that name is
        not the swap's to delete."""
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename2-after")
        (backup,) = _backups(themes_dir)
        kept = _swap_in_another_backup(themes_dir, backup)
        assert th._read_record_recovering("lcars") is None
        assert kept.read_text(encoding="utf-8") == "restored"
        assert not _journal_file(themes_dir).exists()

    def test_a_backup_that_will_not_go_keeps_the_journal(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A removal of the displaced old pack that fails (a file another program
        holds open) leaves recovery inconclusive with its journal, so a later
        attempt finishes it."""
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename2-after")
        (backup,) = _backups(themes_dir)
        real = th.rmtree_force
        with monkeypatch.context() as m:
            m.setattr(
                th,
                "rmtree_force",
                lambda path, **kw: False if Path(path).name == backup else real(path, **kw),
            )
            assert th._recover_stashed_record_locked("lcars") == "inconclusive"
        assert _backups(themes_dir) == [backup] and _journal_file(themes_dir).exists()
        assert th._recover_stashed_record_locked("lcars") != "inconclusive"
        assert _backups(themes_dir) == [] and not _journal_file(themes_dir).exists()


def _legacy_pack(root: Path, name: str) -> Path:
    """A pack whose name filters to nothing: an old install of it sits at ``custom``."""
    root.mkdir(parents=True, exist_ok=True)
    _write(root / "theme.json", {"name": name, "emoji": "x", "level": 0, "formatVersion": 1})
    _write(root / "variables.json", _VALID_VARS)
    return root


def _cut_between_renames(themes_dir: Path, slug: str) -> str:
    """Leave *slug* as a promotion stopped between its renames leaves it: journaled,
    with its pack in the backup and nothing at the slug."""
    backup = theme_sources.backup_name(slug, "0123456789ab")
    assert theme_sources.write_swap_journal(slug, backup, th._dir_identity(themes_dir / slug)[1])
    rename_with_retry(themes_dir / slug, themes_dir / backup)
    return backup


class TestEveryWriterSettlesACutShortPromotion:
    """A promotion stopped between its renames leaves the slug empty with the pack in
    its backup. A writer that took the slug for free would claim it, and the next
    recovery would put the pack back beside what it wrote; so each writer settles
    that under the slug's lock first, and refuses while it cannot."""

    @pytest.mark.asyncio
    async def test_an_editor_create_sees_the_pack_recovery_puts_back(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename1-after")
        assert not (themes_dir / "lcars").exists()
        status, out = await _call(
            "POST", "/api/themes", body={"name": "LCARS", "emoji": "x", **_VALID_VARS}
        )
        assert status == 409, out
        assert not (themes_dir / "lcars.json").exists()
        assert (themes_dir / "lcars").is_dir() and _backups(themes_dir) == []

    @pytest.mark.asyncio
    async def test_an_editor_create_keeps_off_a_slug_recovery_cannot_settle(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename1-after")
        monkeypatch.setattr(th, "_recover_stashed_record_locked", lambda slug: "inconclusive")
        status, out = await _call(
            "POST", "/api/themes", body={"name": "LCARS", "emoji": "x", **_VALID_VARS}
        )
        assert status == 503 and out["code"] == "theme_source_record_stuck", out
        assert not (themes_dir / "lcars.json").exists()

    @pytest.mark.asyncio
    async def test_delete_removes_nothing_while_recovery_cannot_settle(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename2-after")
        monkeypatch.setattr(th, "_recover_stashed_record_locked", lambda slug: "inconclusive")
        status, out = await _call("DELETE", "/api/themes/lcars")
        assert status == 503 and out["code"] == "theme_source_record_stuck", out
        assert (themes_dir / "lcars").is_dir() and _journal_file(themes_dir).exists()

    def test_a_legacy_pack_reinstall_lands_on_its_own_slug(
        self, themes_dir: Path, tmp_path: Path
    ) -> None:
        """The legacy identity check reads ``custom/`` after recovery has put the pack
        back, so the reinstall updates it instead of forking a hashed twin."""
        _legacy_pack(themes_dir / "custom", "\u4e3b\u9898")
        _cut_between_renames(themes_dir, "custom")
        src = _legacy_pack(tmp_path / "src", "\u4e3b\u9898")
        theme, err, status = th._do_install("local", {"path": str(src)})
        assert (status, err) == (200, None) and theme is not None and theme["slug"] == "custom"
        assert sorted(p.name for p in themes_dir.iterdir() if p.name.startswith("custom")) == [
            "custom"
        ]
        assert _backups(themes_dir, "custom") == []

    def test_a_legacy_pack_reinstall_refuses_while_recovery_cannot_settle(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _legacy_pack(themes_dir / "custom", "\u4e3b\u9898")
        backup = _cut_between_renames(themes_dir, "custom")
        real = th._recover_stashed_record_locked
        monkeypatch.setattr(
            th,
            "_recover_stashed_record_locked",
            lambda slug: "inconclusive" if slug == "custom" else real(slug),
        )
        src = _legacy_pack(tmp_path / "src", "\u4e3b\u9898")
        theme, err, status = th._do_install("local", {"path": str(src)})
        assert theme is None and status == 503, err
        assert sorted(p.name for p in themes_dir.iterdir() if p.name.startswith("custom")) == []
        assert (themes_dir / backup).is_dir()


@pytest.fixture
def sources_closed() -> Iterator[pytest.MonkeyPatch]:
    """Call ``.setattr`` on it to stop ``.sources/`` opening; ``.undo()`` opens it
    again, and teardown always does."""
    patch = pytest.MonkeyPatch()
    try:
        yield patch
    finally:
        patch.undo()


def _close_sources(patch: pytest.MonkeyPatch) -> None:
    """The real ``.sources/`` stays where it is but will not open (``EMFILE``, a mode
    this account cannot open), so nothing in it can be read just now."""
    patch.setattr(theme_sources, "_pin_sources_dir", lambda *, create: None)


class TestAWriterRefusesWhileTheRecordsDirectoryWillNotOpen:
    """A promotion stopped between its renames leaves the slug empty and a journal in
    ``.sources/``. While ``.sources/`` will not open nothing proves the slug free, so
    a writer answers 503 and leaves it alone; once it opens, recovery puts the pack
    back."""

    def _assert_recovers_later(self, themes_dir: Path, closed: pytest.MonkeyPatch) -> None:
        assert not (themes_dir / "lcars").exists() and len(_backups(themes_dir)) == 1
        closed.undo()
        assert th._read_record_recovering("lcars") is not None
        assert _accent(themes_dir) == "#aaaaaa" and _backups(themes_dir) == []

    @pytest.mark.asyncio
    async def test_an_editor_create_answers_503(
        self,
        themes_dir: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        sources_closed: pytest.MonkeyPatch,
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename1-after")
        _close_sources(sources_closed)
        status, out = await _call(
            "POST", "/api/themes", body={"name": "LCARS", "emoji": "x", **_VALID_VARS}
        )
        assert status == 503 and out["code"] == "theme_source_record_stuck", out
        assert not (themes_dir / "lcars.json").exists()
        self._assert_recovers_later(themes_dir, sources_closed)

    def test_an_install_answers_503(
        self,
        themes_dir: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        sources_closed: pytest.MonkeyPatch,
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename1-after")
        _close_sources(sources_closed)
        c = _pack(tmp_path / "c", accent="#cccccc")
        theme, err, status = th._do_install("local", {"path": str(c)})
        assert theme is None and status == 503 and err == th._THEME_SOURCE_RECORD_STUCK
        self._assert_recovers_later(themes_dir, sources_closed)

    @pytest.mark.asyncio
    async def test_a_delete_answers_503(
        self,
        themes_dir: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        sources_closed: pytest.MonkeyPatch,
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename1-after")
        _close_sources(sources_closed)
        status, out = await _call("DELETE", "/api/themes/lcars")
        assert status == 503 and out["code"] == "theme_source_record_stuck", out
        self._assert_recovers_later(themes_dir, sources_closed)

    def test_a_legacy_pack_reinstall_answers_503(
        self,
        themes_dir: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        sources_closed: pytest.MonkeyPatch,
    ) -> None:
        _legacy_pack(themes_dir / "custom", "\u4e3b\u9898")
        backup = _cut_between_renames(themes_dir, "custom")
        _close_sources(sources_closed)
        src = _legacy_pack(tmp_path / "src", "\u4e3b\u9898")
        theme, err, status = th._do_install("local", {"path": str(src)})
        assert theme is None and status == 503 and err == th._THEME_SOURCE_RECORD_STUCK
        assert sorted(p.name for p in themes_dir.iterdir() if p.name.startswith("custom")) == []
        assert (themes_dir / backup).is_dir()

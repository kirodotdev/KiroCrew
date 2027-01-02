"""The AutoNudge store's first-start seed is written whole or not at all.

The first locked read creates ``autonudge.json`` when it is absent. A seed the disk
cannot hold must leave no store, so the next start seeds it again, and a seed whose move
finds a store another start made first keeps that store. A symlink to a missing file stays
a symlink and is seeded where it points, where the open follows it.
"""

from __future__ import annotations

import builtins
import contextlib
import errno
import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import short_write_fakes
from path_identity import same_path

from conftest import requires_symlinks
from kiro_crew import owner_only_files, platform_compat
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service import store as store_module
from kiro_crew.config.paths import config_dir
from kiro_crew.sqlite_quarantine import move_without_overwrite

EMPTY_STORE = {"version": 1, "loops": []}


plain_or_linked = pytest.mark.parametrize(
    "linked", [False, pytest.param(True, marks=requires_symlinks)], ids=["plain", "linked"]
)


@plain_or_linked
@pytest.mark.parametrize(
    ("fill_the_disk", "kept"),
    [
        (short_write_fakes.install_open, 0.0),
        (short_write_fakes.install_open, 0.5),
        (short_write_fakes.install_late, 0.5),
    ],
    ids=["nothing-written", "half-written", "full-at-the-sync"],
)
def test_a_first_start_the_disk_cuts_short_leaves_no_store_and_the_next_start_seeds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fill_the_disk, kept: float, linked: bool
) -> None:
    home, elsewhere = tmp_path / "home", tmp_path / "elsewhere"
    home.mkdir()
    elsewhere.mkdir()
    store = home / "autonudge.json"
    if linked:
        store.symlink_to(elsewhere / "nudges.json")
    before = sorted(tmp_path.rglob("*"))

    with monkeypatch.context() as patched:
        fill_the_disk(patched, elsewhere if linked else home, kept=kept)
        with pytest.raises(OSError) as raised:
            AutoNudgeService(base_dir=home)._load()
    assert raised.value.errno == errno.ENOSPC
    assert sorted(tmp_path.rglob("*")) == before

    AutoNudgeService(base_dir=home)._load()
    assert json.loads(store.read_text(encoding="utf-8")) == EMPTY_STORE
    assert store.is_symlink() == linked


@plain_or_linked
def test_a_seed_keeps_the_store_another_start_made_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linked: bool
) -> None:
    store = tmp_path / "autonudge.json"
    if linked:
        store.symlink_to(tmp_path / "nudges.json")
    theirs = json.dumps({"version": 1, "loops": [{"id": "made-by-the-other-start"}]})
    real_exists = Path.exists

    def exists(self: Path, **kwargs: bool) -> bool:
        found = real_exists(self, **kwargs)
        if self == store and not found:
            # The other start makes its store right after this one has found none.
            store.write_text(theirs, encoding="utf-8")
        return found

    monkeypatch.setattr(Path, "exists", exists)
    with store_module._locked_file(store, "r") as fh:
        assert fh.read() == theirs
    assert store.is_symlink() == linked and store.read_text(encoding="utf-8") == theirs
    assert len(list(tmp_path.iterdir())) == 1 + linked


def test_a_first_start_makes_no_file_with_a_longer_name_than_the_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder close to Windows' limit for a path has room for the store and no more."""
    real_open = io.open
    made: list[str] = []

    def note_then_open(file, mode="r", *args, **kwargs):
        if ("w" in mode or "x" in mode) and isinstance(file, Path) and file.parent == tmp_path:
            made.append(file.name)
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", note_then_open)
    monkeypatch.setattr(io, "open", note_then_open)
    AutoNudgeService(base_dir=tmp_path)._load()
    assert made and max(map(len, made)) <= len("autonudge.json")


def test_a_first_start_keeps_a_file_that_has_the_name_of_its_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("token_hex", "token_urlsafe"):
        monkeypatch.setattr(store_module.secrets, name, lambda _size: "the-same")
    theirs = tmp_path / ".the-same.tmp"
    theirs.write_text("kept", encoding="utf-8")

    try:
        AutoNudgeService(base_dir=tmp_path)._load()
    except FileExistsError:
        pass  # this start ends, and the next one makes another name
    assert theirs.read_text(encoding="utf-8") == "kept"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows moves a file by rename")
def test_the_move_into_place_moves_a_link_at_its_source_as_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other, source, moved = tmp_path / "other", tmp_path / "source", tmp_path / "moved"
    other.write_text("kept", encoding="utf-8")
    source.symlink_to(other)
    real_link = os.link

    def link_as_on_macos(src, dst, *, follow_symlinks=True):
        real_link(os.path.realpath(src) if follow_symlinks else src, dst, follow_symlinks=False)

    monkeypatch.setattr(os, "link", link_as_on_macos)
    move_without_overwrite(source, moved)
    assert moved.is_symlink() and not source.is_symlink()
    assert other.stat().st_nlink == 1


@requires_symlinks
def test_a_first_start_makes_one_store_when_its_link_turns_to_another_missing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = tmp_path / "autonudge.json"
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    link.symlink_to(first)
    real_open = io.open

    def turn_then_open(file, mode="r", *args, **kwargs):
        if (
            ("w" in mode or "x" in mode)
            and isinstance(file, Path)
            and same_path(file.parent, tmp_path)
        ):
            link.unlink()
            link.symlink_to(second)
        return real_open(file, mode, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(builtins, "open", turn_then_open)
        patched.setattr(io, "open", turn_then_open)
        # The link names another file by the time this start opens it.
        with contextlib.suppress(FileNotFoundError):
            AutoNudgeService(base_dir=tmp_path)._load()
    assert first.exists() != second.exists()

    AutoNudgeService(base_dir=tmp_path)._load()
    assert json.loads(second.read_text(encoding="utf-8")) == EMPTY_STORE


@requires_symlinks
@pytest.mark.parametrize("appears", ["before-the-start", "before-the-first-write"])
@pytest.mark.parametrize("where", ["data-home-as-on-windows", "another-folder"])
def test_a_first_start_seeds_through_a_link_that_names_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str, appears: str
) -> None:
    home = tmp_path
    if where == "data-home-as-on-windows":
        home = config_dir()
        # Windows has no O_NOFOLLOW, so the open in the data home follows a link there.
        monkeypatch.setattr(owner_only_files, "_O_NOFOLLOW", 0)
        monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    link, target = home / "autonudge.json", tmp_path / "elsewhere.json"
    real_open = io.open

    def link_then_open(file, mode="r", *args, **kwargs):
        if (
            ("w" in mode or "x" in mode)
            and isinstance(file, Path)
            and file.parent == home
            and not link.is_symlink()
        ):
            link.symlink_to(target)
        return real_open(file, mode, *args, **kwargs)

    if appears == "before-the-start":
        link.symlink_to(target)
    else:
        # The start has found no store by the time it writes its first file here.
        monkeypatch.setattr(builtins, "open", link_then_open)
        monkeypatch.setattr(io, "open", link_then_open)

    AutoNudgeService(base_dir=home)._load()
    assert link.is_symlink()
    assert json.loads(target.read_text(encoding="utf-8")) == EMPTY_STORE
    assert list(home.glob("*.tmp")) == []


@requires_symlinks
@pytest.mark.parametrize("becomes", ["loop", "another-store", "nothing"])
def test_a_link_that_changes_while_a_start_follows_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, becomes: str
) -> None:
    link = tmp_path / "autonudge.json"
    link.symlink_to(tmp_path / "missing.json")
    theirs = {"version": 1, "loops": [{"id": "made-by-another-start"}]}
    real_open = io.open
    turned: list[Path] = []

    def then_turn(real):
        def open_then_turn(file, *args, **kwargs):
            try:
                return real(file, *args, **kwargs)
            finally:
                if file in (link, str(link)) and not turned:
                    turned.append(link)
                    link.unlink()
                    if becomes == "loop":
                        link.symlink_to(link.name)
                    elif becomes == "another-store":
                        with real_open(link, "w", encoding="utf-8") as handle:
                            json.dump(theirs, handle)

        return open_then_turn

    monkeypatch.setattr(builtins, "open", then_turn(real_open))
    monkeypatch.setattr(io, "open", then_turn(real_open))
    # Windows is asked where the link leads with this one.
    monkeypatch.setattr(os, "open", then_turn(os.open))
    if becomes == "loop":
        with pytest.raises(OSError):
            AutoNudgeService(base_dir=tmp_path)._load()
        assert link.is_symlink()
    else:
        AutoNudgeService(base_dir=tmp_path)._load()
        expected = theirs if becomes == "another-store" else EMPTY_STORE
        assert json.loads(link.read_text(encoding="utf-8")) == expected
    assert turned == [link]


@requires_symlinks
@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="the open follows a link here")
def test_a_link_in_the_data_home_is_not_followed_when_it_is_away_for_one_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link, target = config_dir() / "autonudge.json", tmp_path / "elsewhere.json"
    link.symlink_to(target)
    real_open = io.open

    def open_without_the_link(file, *args, **kwargs):
        if file not in (link, str(link)) or not link.is_symlink():
            return real_open(file, *args, **kwargs)
        link.unlink()
        try:
            return real_open(file, *args, **kwargs)
        finally:
            if not link.exists():
                link.symlink_to(target)

    monkeypatch.setattr(builtins, "open", open_without_the_link)
    monkeypatch.setattr(io, "open", open_without_the_link)
    try:
        AutoNudgeService()._load()
    except OSError:
        pass  # refused; without the link, a store is made at the name itself
    assert not target.exists()


on_windows = pytest.mark.skipif(
    sys.platform != "win32", reason="only Windows has junctions and drops a link's last slash"
)
ways = pytest.mark.parametrize("way", ["relative", "full-path", "from-the-folder"])
folders = pytest.mark.parametrize(
    "folder", ["plain", "linked", pytest.param("junction", marks=on_windows)]
)


def _folder_behind(name: Path, elsewhere: Path, folder: str) -> None:
    """Make ``name`` a folder, or a link or a junction to ``elsewhere``."""
    if folder == "plain":
        name.mkdir()
        return
    elsewhere.mkdir(parents=True)
    if folder == "linked":
        name.symlink_to(elsewhere, target_is_directory=True)
    else:
        import _winapi

        _winapi.CreateJunction(str(elsewhere), str(name))


def _store_behind_a_link_that_goes_up(tmp_path: Path, way: str, folder: str) -> Path:
    """The last link names ``..`` and is in a folder that can be a link or a junction itself."""
    links = tmp_path / "links"
    _folder_behind(links, tmp_path / "deep" / "links", folder)
    last = links / "autonudge.json"
    last.symlink_to(Path("..", "store.json"))
    if way == "from-the-folder":
        return last
    first = tmp_path / "autonudge.json"
    first.symlink_to(last if way == "full-path" else Path("links", "autonudge.json"))
    return first


@requires_symlinks
@ways
@folders
def test_a_first_start_seeds_where_the_system_follows_a_link_that_goes_up(
    tmp_path: Path, way: str, folder: str
) -> None:
    store = _store_behind_a_link_that_goes_up(tmp_path, way, folder)

    AutoNudgeService(base_dir=store.parent)._load()
    assert store.is_symlink()
    assert json.loads(store.read_text(encoding="utf-8")) == EMPTY_STORE
    assert len(list(tmp_path.rglob("store.json"))) == 1


@requires_symlinks
@on_windows
@pytest.mark.parametrize("folder", ["linked", "junction"])
def test_a_first_start_seeds_where_windows_drops_the_last_slash_of_a_link(
    tmp_path: Path, folder: str
) -> None:
    """The link names a folder. After a junction or a full path Windows makes a file there."""
    store = tmp_path / "autonudge.json"
    _folder_behind(tmp_path / "links", tmp_path / "deep", folder)
    store.symlink_to(os.path.join("links", "nudges", ""))

    AutoNudgeService(base_dir=tmp_path)._load()
    assert store.is_symlink()
    assert json.loads(store.read_text(encoding="utf-8")) == EMPTY_STORE
    assert os.listdir(tmp_path / "deep") == ["nudges"]


@pytest.mark.parametrize(
    ("named", "usable"),
    [
        (r"C:\deep\nudges.json", r"\\?\C:\deep\nudges.json"),
        (r"\\host\share\nudges.json", r"\\?\UNC\host\share\nudges.json"),
        (r"\\?\C:\deep\nudges.json", r"\\?\C:\deep\nudges.json"),
    ],
    ids=["on-a-drive", "on-a-share", "without-the-limit-already"],
)
def test_the_place_windows_names_has_no_limit_of_260_characters(
    monkeypatch: pytest.MonkeyPatch, named: str, usable: str
) -> None:
    windows = SimpleNamespace(
        O_RDWR=0,
        O_CREAT=0,
        O_EXCL=0,
        open=lambda *_args: 0,
        close=lambda _fd: None,
        path=SimpleNamespace(realpath=lambda _path: named),
    )
    monkeypatch.setattr(store_module, "os", windows)
    assert store_module._where_windows_makes_it("autonudge.json") == usable


@requires_symlinks
def test_a_start_that_meets_the_file_another_one_asks_windows_with_looks_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """That file is empty and there for a moment: this start finds it, and opens none."""
    store, place = tmp_path / "autonudge.json", tmp_path / "nudges.json"
    store.symlink_to(place)
    real_exists = Path.exists
    met: list[bool] = []

    def exists(self: Path, **kwargs: bool) -> bool:
        if self != store or met:
            return real_exists(self, **kwargs)
        place.touch()
        met.append(real_exists(self, **kwargs))
        place.unlink()
        return met[0]

    monkeypatch.setattr(Path, "exists", exists)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    if sys.platform != "win32":
        monkeypatch.setattr(store_module, "_where_windows_makes_it", lambda _path: str(place))
    AutoNudgeService(base_dir=tmp_path)._load()
    assert met == [True]
    assert store.is_symlink()
    assert json.loads(store.read_text(encoding="utf-8")) == EMPTY_STORE


@requires_symlinks
@pytest.mark.parametrize("name", ["nudges.", "nudges "], ids=["a-dot", "a-space"])
def test_a_first_start_seeds_through_a_link_to_a_name_that_ends_in(
    tmp_path: Path, name: str
) -> None:
    home, away = tmp_path / "home", tmp_path / "away"
    home.mkdir()
    away.mkdir()
    store = home / "autonudge.json"
    store.symlink_to(Path("..", "away", name))

    AutoNudgeService(base_dir=home)._load()
    assert json.loads(store.read_text(encoding="utf-8")) == EMPTY_STORE
    assert os.listdir(away) == [name]


@requires_symlinks
@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="the open follows a link here")
def test_a_link_in_the_data_home_that_names_no_file_is_refused_and_makes_none(
    tmp_path: Path,
) -> None:
    link, target = config_dir() / "autonudge.json", tmp_path / "elsewhere.json"
    link.symlink_to(target)

    with pytest.raises(OSError) as raised:
        AutoNudgeService()._load()
    assert raised.value.errno == errno.ELOOP
    assert link.is_symlink() and not target.exists()
    assert list(link.parent.glob("*.tmp")) == []


posix_paths = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows takes the dots in a link off by name"
)


@requires_symlinks
@pytest.mark.parametrize(
    "target",
    [
        str(Path("volume", "nudges.json")),
        pytest.param("volume/../nudges.json", marks=posix_paths),
        os.path.join("volume", ""),
        pytest.param("volume/.", marks=posix_paths),
    ],
    ids=["inside-it", "through-it-and-back", "the-folder", "the-folder-and-a-dot"],
)
def test_a_link_through_a_folder_that_is_missing_is_kept_and_makes_no_file(
    tmp_path: Path, target: str
) -> None:
    """As when the volume that holds the store is not mounted yet."""
    store = tmp_path / "autonudge.json"
    store.symlink_to(target)

    # Windows refuses the name of the folder as one that is not valid.
    refused = OSError if sys.platform == "win32" else (FileNotFoundError, IsADirectoryError)
    with pytest.raises(refused):
        AutoNudgeService(base_dir=tmp_path)._load()
    assert [p.name for p in tmp_path.iterdir()] == ["autonudge.json"] and store.is_symlink()

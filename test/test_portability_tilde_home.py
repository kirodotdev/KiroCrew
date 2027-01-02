"""Settings export and import under a ``KIROCREW_HOME`` that starts with ``~`` or is empty.

They use the home ``config_dir()`` resolved: for an empty value, and for a leading ``~``
whose expansion is that home by its spelling alone. ``_mc_dir`` tests and resolves nothing,
so such a home is handled as its absolute spelling is. Every other value is used as typed.
"""

from __future__ import annotations

import builtins
import io
import json
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path

import pytest

from conftest import make_dir_link
from kiro_crew import pinned_fs, portability
from kiro_crew.config.paths import config_dir
from kiro_crew.platform_compat import unlink_link_or_junction
from kiro_crew.portability import apply_import_zip, create_export_zip


def _seed(crew: Path, note: str) -> Path:
    """A data home holding one workspace file named after *note*."""
    (crew / "workspace").mkdir(parents=True)
    (crew / "workspace" / f"{note}.md").write_text(f"{note}\n", encoding="utf-8")
    (crew / "config.json").write_text("{}", encoding="utf-8")
    return crew


def _members(zip_bytes: bytes) -> set[str]:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        return {name.split("/", 1)[1] for name in zf.namelist()}


def _tree(root: Path) -> dict[str, bytes | None]:
    """Every entry under *root*: a file's bytes, ``None`` for a folder."""
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(root.rglob("*"))
    }


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """A user home holding real and linked data homes; the process works outside it."""
    # crewhome (real, with x), linkhome -> ../real-home (with x/y), l2 -> linkhome, d,
    # plink -> ../deep (which holds the real home crew), sl -> ../deep/x.
    home = tmp_path / "home"
    (_seed(home / "crewhome", "mine") / "x").mkdir()
    (_seed(tmp_path / "real-home", "linked") / "x" / "y").mkdir(parents=True)
    (_seed(tmp_path / "deep" / "crew", "deep").parent / "x").mkdir()
    (home / "d").mkdir()
    make_dir_link(home / "linkhome", tmp_path / "real-home")
    make_dir_link(home / "l2", home / "linkhome")
    make_dir_link(home / "plink", tmp_path / "deep")
    make_dir_link(home / "sl", tmp_path / "deep" / "x")
    (tmp_path / "cwd").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(tmp_path / "cwd")
    return home


@pytest.fixture
def backup(tmp_path, monkeypatch) -> Path:
    """An export of another home: ``workspace/from-backup.md`` and one chat."""
    source = _seed(tmp_path / "source", "from-backup")
    (source / "sessions").mkdir()
    header = json.dumps({"_type": "metadata", "title": "chat", "memory_mode": "persistent"})
    row = json.dumps({"role": "user", "content": "hello", "ts": "2026-01-01T00:00:00"})
    (source / "sessions" / "dashboard_kept.jsonl").write_text(f"{header}\n{row}\n")
    monkeypatch.setenv("KIROCREW_HOME", str(source))
    zip_bytes, _manifest = create_export_zip(include_sessions=True)
    path = tmp_path / "backup.zip"
    path.write_bytes(zip_bytes)
    return path


@pytest.mark.parametrize("stray", [False, True])
def test_a_tilde_home_exports_its_files_and_takes_the_import(home, backup, monkeypatch, stray):
    """Also with a ``<cwd>/~/crewhome`` an earlier export or import left there: it is not
    read and stays byte for byte. An old-location cron store is moved in the real home."""
    monkeypatch.chdir(home)
    crew = home / "crewhome"
    (crew / "crons.json").write_text('{"jobs": []}', encoding="utf-8")
    if stray:
        _seed(home / "~" / "crewhome", "stray")
    before = _tree(home / "~")
    monkeypatch.setenv("KIROCREW_HOME", "~/crewhome")

    zip_bytes, manifest = create_export_zip()
    moved = (crew / "cron-store" / "crons.json").is_file() and not (crew / "crons.json").exists()
    apply_import_zip(backup, mode="merge")
    apply_import_zip(backup, mode="replace")

    assert "workspace/mine.md" in _members(zip_bytes) and moved
    assert manifest["contents"]["workspace_files"] == 1
    assert (crew / "workspace" / "from-backup.md").is_file()
    assert _tree(home / "~") == before, "a ~ folder in the working directory was made or changed"


@pytest.mark.parametrize(("raw", "folder"), [("~", "home"), ("~/crewhome/", "home/crewhome")])
def test_a_tilde_value_spelled_as_the_resolved_home_is_that_home(home, monkeypatch, raw, folder):
    monkeypatch.setenv("KIROCREW_HOME", raw)

    assert portability._mc_dir() == config_dir() == (home.parent / folder).resolve()


def test_an_empty_value_is_the_default_home(home, tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", "")
    _seed(config_dir(), "default")

    zip_bytes, _manifest = create_export_zip()

    assert "workspace/default.md" in _members(zip_bytes)
    assert list((tmp_path / "cwd").iterdir()) == [], "the working directory was used as the home"


#: ``os`` calls that take a path first. A link planted between two of them is one seam.
_BY_NAME = "stat lstat open mkdir rmdir scandir listdir rename replace unlink chmod utime".split()


def _merge_with_a_link_planted(home, backup, monkeypatch, raw: str, seam: int):
    """One Merge under *raw* (``~/<name>`` by either spelling). Before its *seam*-th by-name
    use of that name the folder is moved aside and a link to another home takes its place
    (0: before the call, -1: never). Returns the uses, the outcome and every file left."""
    name = Path(raw).name
    crew, aside, other = (home / f"{name}{end}" for end in ("", "-aside", "-other"))
    _seed(crew, "mine"), _seed(other, "other")
    monkeypatch.setenv("KIROCREW_HOME", raw)
    config_dir()  # resolved while the name is still the real folder, as at a process start
    uses = 0

    def plant() -> None:
        shutil.move(str(crew), str(aside))
        make_dir_link(crew, other)

    def spy(real):
        def call(path, *args, **kwargs):
            nonlocal uses
            by_name = isinstance(path, (str, Path)) and kwargs.get("dir_fd") is None
            if by_name and Path(path).is_relative_to(crew):
                uses += 1
                if uses == seam:
                    plant()
            return real(path, *args, **kwargs)

        return call

    if seam == 0:
        plant()
    with monkeypatch.context() as patch:
        for fn in _BY_NAME:
            real = getattr(os, fn)
            patch.setattr(os, fn, spy(real))
            for group in ("supports_dir_fd", "supports_fd", "supports_follow_symlinks"):
                if real in getattr(os, group):  # keeps descriptor pinning switched on
                    patch.setattr(os, group, getattr(os, group) | {getattr(os, fn)})
        patch.setattr(builtins, "open", spy(open))
        patch.setattr(io, "open", builtins.open)
        try:
            outcome = repr(sorted(apply_import_zip(backup, mode="merge").items()))
        except Exception as exc:  # noqa: BLE001 -- the kind and text ARE the outcome
            outcome = f"{type(exc).__name__}: {exc}"
    roots = (aside if aside.exists() else crew, other)
    left = [
        f"{r.name[len(name):]}/{p.relative_to(r).as_posix()}" for r in roots for p in r.rglob("*")
    ]
    text = "\n".join([outcome.replace(name, "<name>"), *sorted(left)])
    return uses, re.sub(r"tmp\w{8}|\d+us|\d{6,}", "#", text)


def test_a_link_planted_mid_import_acts_as_for_the_absolute_home(home, backup, monkeypatch):
    """``~/x`` and ``<home>/x`` take the same by-name steps, and a link put between any two
    gives the same result under both. Not claimed: that it is the result of a link in place."""
    if not pinned_fs.supports_pinned_walk():
        pytest.skip("the refusals only arise where descriptor pinning is available")

    def merge(spelling: str, seam: int):
        name = f"{spelling}{seam + 1:03d}"  # a new value each time, so it is resolved anew
        raw = f"~/{name}" if spelling == "tilde" else str(home / name)
        return _merge_with_a_link_planted(home, backup, monkeypatch, raw, seam)

    merge("warm", -1)  # the first import of a process does one-time work
    uses, clean = merge("tilde", -1)

    assert uses > 50, "the ~ home was not reached by name at all"
    assert merge("plain", -1) == (uses, clean), "~ adds or drops a by-name step"
    assert "('staging', 'mixed')" in clean, "the spies switched descriptor pinning off"
    ours = [merge("tilde", seam)[1] for seam in range(uses + 1)]
    theirs = [merge("plain", seam)[1] for seam in range(uses + 1)]
    assert ours[1] == ours[0], "planted before the first use differs from the link in place"
    assert [seam for seam in range(uses + 1) if ours[seam] != theirs[seam]] == []


@pytest.mark.parametrize("raw", ["{H}/linkhome", "linkhome", "{H}/crewhome", "~/crewhome"])
def test_an_import_into_a_linked_home_gets_the_link_refusals(home, backup, monkeypatch, raw):
    """No chats on a Merge, no Replace. Also for a link put at the name AFTER the home was
    resolved: ``~`` named the real folder then, and is judged from there on as the
    absolute spelling is."""
    if not pinned_fs.supports_pinned_walk():
        pytest.skip("the refusals only arise where descriptor pinning is available")
    monkeypatch.chdir(home)
    monkeypatch.setenv("KIROCREW_HOME", raw.replace("{H}", str(home)))
    if raw.endswith("crewhome"):
        config_dir()
        shutil.move(str(home / "crewhome"), str(home.parent / "moved"))
        make_dir_link(home / "crewhome", home.parent / "real-home")
    real = home.parent / "real-home"

    merged = apply_import_zip(backup, mode="merge")
    with pytest.raises(pinned_fs.PinnedPathRefusal, match=Path(raw).name):
        apply_import_zip(backup, mode="replace")

    assert merged["sessions_failed"] == 1 and "sessions" in merged["refused_merges"]
    assert not (real / "sessions" / "dashboard_kept.jsonl").exists()
    assert (real / "workspace" / "linked.md").is_file(), "the refused replace moved a file"


# Used exactly as typed: the value is itself a link; it sits behind a linked parent; a ".." part; no leading "~".
AS_TYPED = (
    "{H}/linkhome ~/linkhome ~/linkhome/ ~/linkhome/. ~//linkhome ~/./linkhome ~/l2 linkhome "
    "~/plink/crew ~/linkhome/x ~/linkhome/x/.. ~/linkhome/x/y/../.. ~/l2/x/.. ~/d/../linkhome "
    "~/d/../crewhome ~/crewhome/x/.. ~/sl/../crew {H}/sl/../crew {H}/crewhome crewhome . ./~/x"
).split()


@pytest.mark.parametrize("raw", AS_TYPED + ["/usr"] * (sys.platform != "win32"))  # a system folder
def test_any_other_value_is_used_as_typed(home, monkeypatch, raw):
    monkeypatch.chdir(home)
    raw = raw.replace("{H}", str(home))
    monkeypatch.setenv("KIROCREW_HOME", raw)

    assert portability._mc_dir() == Path(raw)


@pytest.mark.skipif(sys.platform != "win32", reason="two spellings of one folder, apart in case")
def test_a_tilde_home_spelled_in_another_case_is_used_as_typed(home, monkeypatch):
    """There ``~/crew`` can be a link to its sibling ``Crew``, and ``Path`` calls the two equal."""
    monkeypatch.setenv("USERPROFILE", str(home.parent / "HOME"))  # the folder is "home"
    monkeypatch.setenv("KIROCREW_HOME", "~/crewhome")

    assert str(portability._mc_dir()) == str(Path("~/crewhome"))


@pytest.mark.parametrize("raw", ["~", "~/x"])
def test_a_tilde_is_used_as_typed_when_the_user_home_is_a_link(home, monkeypatch, raw):
    monkeypatch.setenv("HOME", str(home / "linkhome"))
    monkeypatch.setenv("USERPROFILE", str(home / "linkhome"))
    monkeypatch.setenv("KIROCREW_HOME", raw)

    assert portability._mc_dir() == Path(raw)


CHANGES = [
    ("~/linkhome", "the link points elsewhere"),
    ("~/linkhome", "the link becomes a real folder"),
    ("~/plink/crew", "the linked parent points elsewhere"),
    ("~/crewhome", "the user home changes"),
]


@pytest.mark.parametrize(("raw", "change"), CHANGES)
def test_a_change_after_the_home_is_resolved_keeps_the_typed_value(home, monkeypatch, raw, change):
    monkeypatch.setenv("KIROCREW_HOME", raw)
    config_dir()

    if change == "the user home changes":
        monkeypatch.setenv("HOME", str(home.parent))
        monkeypatch.setenv("USERPROFILE", str(home.parent))
    else:
        link = home / raw.split("/")[1]
        unlink_link_or_junction(link)
        if change == "the link becomes a real folder":
            _seed(link, "new")
        else:
            make_dir_link(link, home.parent / ("real-home" if "parent" in change else "deep/crew"))

    assert portability._mc_dir() == Path(raw)


@pytest.mark.parametrize("raw", ["~/linkhome", "~/linkhome/x/..", "~/d/../linkhome"])
@pytest.mark.parametrize("mode", ["merge", "replace"])
def test_a_tilde_spelling_of_a_link_does_not_reach_its_target(home, backup, monkeypatch, raw, mode):
    real = (home / "linkhome").resolve()
    before = _tree(real)
    monkeypatch.setenv("KIROCREW_HOME", raw)

    with pytest.raises(OSError):
        apply_import_zip(backup, mode=mode)

    assert _tree(real) == before

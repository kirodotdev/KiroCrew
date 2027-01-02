"""``gateway --seed --seed-replace`` against a home a gateway may hold.

The tests hold a real :class:`GatewayLock`; it refuses a second acquire as another process would.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from conftest import make_dir_link, requires_symlinks
from kiro_crew import platform_compat
from kiro_crew import seed as seed_mod
from kiro_crew.gateway_lock import LOCK_FILENAME, GatewayLock, GatewayLockError
from kiro_crew.gateway_system_guard import GUARD_FILENAME
from kiro_crew.testing.ids import UNALLOCATABLE_PID

_NO_ANCHOR = pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="no home anchor on Windows")
_HELD = pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="Windows cannot rename a held home")


def _live_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "sessions").mkdir(parents=True)
    (home / "sessions" / "chat.jsonl").write_text("live transcript\n", encoding="utf-8")
    return home


def test_seed_replace_refuses_a_home_a_gateway_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _live_home(tmp_path)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    inode = home.stat().st_ino
    with GatewayLock(home):
        with pytest.raises(seed_mod.SeedError) as excinfo:
            seed_mod.seed("empty", replace=True)
        with pytest.raises(GatewayLockError) as plain:  # a plain second gateway start
            GatewayLock(home).acquire()

    refusal = excinfo.value
    assert refusal.code == seed_mod.EXIT_GUARDRAIL
    assert refusal.guardrail == seed_mod.SeedError.GUARDRAIL_GATEWAY_LOCK
    cause = refusal.__cause__
    assert isinstance(cause, GatewayLockError)
    assert str(cause) in str(refusal)
    assert cause.holder_pid == plain.value.holder_pid
    assert (home / "sessions" / "chat.jsonl").read_text(encoding="utf-8") == "live transcript\n"
    assert not (home / seed_mod.FIXTURE_MANIFEST).exists()
    assert home.stat().st_ino == inode


def test_seed_cmd_prints_the_lock_refusal_and_audits_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = _live_home(tmp_path)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    args = type("Args", (), {"seed": "empty", "seed_replace": True})()
    with GatewayLock(home), patch.object(seed_mod, "sel") as mock_sel:
        rc = seed_mod.seed_cmd(args)

    assert rc == seed_mod.EXIT_GUARDRAIL
    err = capsys.readouterr().err
    assert err.startswith("seed: error: nothing was deleted or copied:")
    assert str(home) in err
    kw = mock_sel().log_api_access.call_args.kwargs
    assert kw["outcome"] == "denied"
    assert "guardrail=gateway_lock" in kw["resources"]


@pytest.mark.parametrize("existing", [True, False], ids=["live-home", "absent-home"])
def test_a_gateway_starting_while_the_fixture_is_copied_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    home = _live_home(tmp_path) if existing else tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    real_copytree = seed_mod.shutil.copytree
    copies = []

    def _copy_while_a_gateway_starts(*args, **kwargs):
        copies.append(args)
        with pytest.raises(GatewayLockError):
            GatewayLock(home).acquire().release()
        return real_copytree(*args, **kwargs)

    monkeypatch.setattr(seed_mod.shutil, "copytree", _copy_while_a_gateway_starts)
    seed_mod.seed("empty", replace=True)

    assert len(copies) == 1
    assert (home / seed_mod.FIXTURE_MANIFEST).is_file()
    assert not (home / "sessions").exists()
    assert not (home / LOCK_FILENAME).exists()  # the lock file this seed made is gone again
    GatewayLock(home).acquire().release()


@pytest.mark.parametrize("kind", ["directory", pytest.param("symlink", marks=requires_symlinks)])
def test_seed_replace_refuses_when_the_lock_path_is_not_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    home = _live_home(tmp_path)
    lock = home / LOCK_FILENAME
    if kind == "directory":
        lock.mkdir()
    else:
        lock.symlink_to(home / "sessions" / "chat.jsonl")
    monkeypatch.setenv("KIROCREW_HOME", str(home))

    with pytest.raises(seed_mod.SeedError) as excinfo:
        seed_mod.seed("empty", replace=True)

    assert excinfo.value.guardrail == seed_mod.SeedError.GUARDRAIL_GATEWAY_LOCK
    assert (home / "sessions" / "chat.jsonl").read_text(encoding="utf-8") == "live transcript\n"
    assert lock.is_dir() if kind == "directory" else lock.is_symlink()


def test_seed_replace_wipes_a_home_whose_lock_only_records_a_dead_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _live_home(tmp_path)
    (home / LOCK_FILENAME).write_text(f"{UNALLOCATABLE_PID}\n", encoding="utf-8")
    (home / "notes").mkdir()
    (home / "notes" / "old.md").write_text("stale\n", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(home))

    seed_mod.seed("empty", replace=True)

    fixture = {p.name for p in (seed_mod._fixtures_root() / "empty").iterdir()}
    assert {p.name for p in home.iterdir()} - {LOCK_FILENAME, GUARD_FILENAME} == fixture
    GatewayLock(home).acquire().release()


def test_seed_without_replace_keeps_its_non_empty_refusal_on_a_held_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _live_home(tmp_path)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    with GatewayLock(home), pytest.raises(seed_mod.SeedError) as excinfo:
        seed_mod.seed("empty")

    assert excinfo.value.guardrail == seed_mod.SeedError.GUARDRAIL_NON_EMPTY
    assert "--seed-replace" in str(excinfo.value)
    assert (home / "sessions" / "chat.jsonl").is_file()


def test_seed_without_replace_keeps_a_file_that_arrives_before_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    acquire = GatewayLock.acquire

    def _a_file_arrives_first(self: GatewayLock) -> GatewayLock:
        # Another process writes into the home after seed() found it empty.
        (home / "late.txt").write_text("kept\n", encoding="utf-8")
        return acquire(self)

    monkeypatch.setattr(GatewayLock, "acquire", _a_file_arrives_first)
    with pytest.raises(seed_mod.SeedError) as excinfo:
        seed_mod.seed("empty")

    assert excinfo.value.guardrail == seed_mod.SeedError.GUARDRAIL_NON_EMPTY
    assert (home / "late.txt").read_text(encoding="utf-8") == "kept\n"
    assert not (home / seed_mod.FIXTURE_MANIFEST).exists()
    assert not (home / LOCK_FILENAME).exists()


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("_seed_holding_gateway_lock", id="before-the-lock"),
        pytest.param("_refuse_a_moved_home", id="during-the-lock", marks=_HELD),
        pytest.param("_remove_entry", id="during-the-wipe", marks=_HELD),
    ],
)
def test_seed_replace_refuses_a_home_replaced_by_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    home = _live_home(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "data").mkdir(parents=True)
    (elsewhere / "data" / "keep.txt").write_text("kept\n", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    run = getattr(seed_mod, name)

    def _swapped(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        # Once, the checked home is replaced by a link to another directory.
        monkeypatch.setattr(seed_mod, name, run)
        home.rename(tmp_path / "home-before")
        make_dir_link(home, elsewhere)
        return run(*args, **kwargs)

    monkeypatch.setattr(seed_mod, name, _swapped)
    with pytest.raises(seed_mod.SeedError) as excinfo:
        seed_mod.seed("empty", replace=True)

    assert excinfo.value.guardrail == seed_mod.SeedError.GUARDRAIL_SYMLINK_REPLACE
    assert (elsewhere / "data" / "keep.txt").read_text(encoding="utf-8") == "kept\n"
    assert sorted(path.name for path in elsewhere.iterdir()) == ["data"]
    # The wipe goes on in the directory the seed opened, never through the link.
    assert (tmp_path / "home-before" / "sessions").exists() == (name != "_remove_entry")
    assert not (tmp_path / "home-before" / LOCK_FILENAME).exists()


@_NO_ANCHOR
@pytest.mark.parametrize("replace", [True, False], ids=["seed-replace", "seed"])
def test_an_empty_home_a_gateway_still_holds_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replace: bool
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    with GatewayLock(home):
        # Deleting the lock file releases nothing: the gateway still holds the directory.
        (home / LOCK_FILENAME).unlink()
        inode = home.stat().st_ino
        with pytest.raises(seed_mod.SeedError) as excinfo:
            seed_mod.seed("empty", replace=replace)
        with pytest.raises(GatewayLockError):
            GatewayLock(home).acquire()

    assert excinfo.value.guardrail == seed_mod.SeedError.GUARDRAIL_GATEWAY_LOCK
    assert home.stat().st_ino == inode
    assert not (home / seed_mod.FIXTURE_MANIFEST).exists()


@pytest.mark.parametrize(
    "lock_file_kept",
    [True, pytest.param(False, marks=_NO_ANCHOR)],
    ids=["lock-file", "anchor-only"],
)
def test_seed_replace_keeps_a_held_home_inside_the_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lock_file_kept: bool
) -> None:
    home = _live_home(tmp_path)
    inner = home / "pods" / "demo"
    inner.mkdir(parents=True)
    (inner / "state.db").write_text("live\n", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    with GatewayLock(inner):
        if not lock_file_kept:
            (inner / LOCK_FILENAME).unlink()
        with pytest.raises(seed_mod.SeedError) as excinfo:
            seed_mod.seed("empty", replace=True)

    assert excinfo.value.guardrail == seed_mod.SeedError.GUARDRAIL_GATEWAY_LOCK
    assert str(inner) in str(excinfo.value)
    assert (inner / "state.db").read_text(encoding="utf-8") == "live\n"
    assert (home / "sessions" / "chat.jsonl").is_file()
    assert not (home / LOCK_FILENAME).exists()

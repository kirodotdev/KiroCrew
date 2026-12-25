from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

import pytest

from conftest import requires_symlinks
from kiro_crew import atomic_write, platform_compat
from kiro_crew.acp import client_seed_ownership, kas_bundle
from kiro_crew.apps.registry_pipeline import recovery

_HOLDS = 2


def _sharing_violation(name: object) -> PermissionError:
    exc = PermissionError(13, "The process cannot access the file", str(name))
    setattr(exc, "winerror", 32)
    return exc


def _held(real: Callable[..., object], matches: Callable[..., bool]) -> tuple[Callable, list]:
    faults: list[object] = []

    def call(*args: object, **kwargs: object) -> object:
        if matches(*args, **kwargs) and len(faults) < _HOLDS:
            faults.append(args[0])
            raise _sharing_violation(args[0])
        return real(*args, **kwargs)

    return call, faults


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
    return monkeypatch


def test_the_checkout_move_aside_waits_out_a_held_file(
    tmp_path: Path, windows: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "app"
    dest.mkdir()
    (dest / "app.json").write_text("{}", encoding="utf-8")
    aside = tmp_path / ".stale-app"
    rename, faults = _held(os.rename, lambda src, *a, **k: Path(src) == dest)
    windows.setattr(os, "rename", rename)

    recovery._rename_and_refresh_mtime(dest, aside)

    assert len(faults) == _HOLDS
    assert not dest.exists()
    assert (aside / "app.json").read_text(encoding="utf-8") == "{}"


def test_the_claude_settings_restore_waits_out_a_held_aside(
    tmp_path: Path, windows: pytest.MonkeyPatch
) -> None:
    parent = tmp_path / ".claude"
    parent.mkdir()
    path = parent / "settings.local.json"
    aside = parent / "settings.local.json.0123456789abcdef.crew-gc"
    aside.write_bytes(b"{}")
    pin_target = parent / "pin-target"
    pin_target.touch()
    pins: list[int] = []

    def pin_directory(_parent: Path) -> int:
        pins.append(os.open(pin_target, os.O_RDONLY))
        return pins[-1]

    windows.setattr(platform_compat, "pin_directory", pin_directory)
    rename, faults = _held(os.rename, lambda src, *a, **k: Path(src) == aside)
    windows.setattr(os, "rename", rename)

    assert client_seed_ownership._rename_aside_noreplace(aside, path) is True

    assert len(faults) == _HOLDS
    assert len(pins) == 1
    assert path.read_bytes() == b"{}"
    assert not aside.exists()


def test_the_claude_settings_restore_never_retries_an_occupied_path(
    tmp_path: Path, windows: pytest.MonkeyPatch
) -> None:
    parent = tmp_path / ".claude"
    parent.mkdir()
    path = parent / "settings.local.json"
    aside = parent / "settings.local.json.0123456789abcdef.crew-gc"
    aside.write_bytes(b"aside")
    path.write_bytes(b"occupant")
    pin_target = parent / "pin-target"
    pin_target.touch()
    windows.setattr(platform_compat, "pin_directory", lambda _p: os.open(pin_target, os.O_RDONLY))
    calls: list[object] = []

    def occupied(src: object, dst: object) -> None:
        calls.append(src)
        raise FileExistsError(dst)

    windows.setattr(os, "rename", occupied)

    with pytest.raises(FileExistsError):
        client_seed_ownership._rename_aside_noreplace(aside, path)

    assert len(calls) == 1
    assert path.read_bytes() == b"occupant"


def test_the_kas_install_record_waits_out_a_held_temp_file(
    tmp_path: Path, windows: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "install.json"
    replace, faults = _held(os.replace, lambda src, dst, *a, **k: Path(dst) == path)
    windows.setattr(os, "replace", replace)

    kas_bundle._write_json(path, {"version": "1"})

    assert len(faults) == _HOLDS
    assert path.read_text(encoding="utf-8") == '{\n  "version": "1"\n}\n'
    assert not path.with_name("install.json.tmp").exists()


def test_rewrite_in_place_waits_out_a_held_record(
    tmp_path: Path, windows: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "consent.json"
    path.write_bytes(b'{"old": true}\n')
    opened, faults = _held(
        os.open, lambda p, flags, *a, **k: Path(p) == path and not flags & os.O_CREAT
    )
    windows.setattr(os, "open", opened)

    atomic_write.rewrite_in_place(path, b'{"new": true}\n')

    assert len(faults) == _HOLDS
    assert path.read_bytes() == b'{"new": true}\n'


@requires_symlinks
def test_rewrite_in_place_still_refuses_a_link(tmp_path: Path, windows: pytest.MonkeyPatch) -> None:
    target = tmp_path / "elsewhere.json"
    target.write_bytes(b"{}\n")
    path = tmp_path / "consent.json"
    path.symlink_to(target)

    with pytest.raises(OSError, match="it is a link"):
        atomic_write.rewrite_in_place(path, "{}\n")

    assert target.read_bytes() == b"{}\n"


@requires_symlinks
def test_rewrite_in_place_checks_for_a_link_again_on_each_attempt(
    tmp_path: Path, windows: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "elsewhere.json"
    target.write_bytes(b"{}\n")
    path = tmp_path / "consent.json"
    path.write_bytes(b"{}\n")
    real_open = os.open
    swaps: list[object] = []

    def swap_then_hold(p: str | Path, flags: int, *args: int, **kwargs: int) -> int:
        if Path(p) == path and not flags & os.O_CREAT and not swaps:
            swaps.append(p)
            path.unlink()
            path.symlink_to(target)
            raise _sharing_violation(p)
        return real_open(p, flags, *args, **kwargs)

    windows.setattr(os, "open", swap_then_hold)

    with pytest.raises(OSError, match="it is a link"):
        atomic_write.rewrite_in_place(path, '{"new": true}\n')

    assert len(swaps) == 1
    assert target.read_bytes() == b"{}\n"


@requires_symlinks
def test_rewrite_in_place_checks_an_owner_only_parent_again_on_each_attempt(
    tmp_path: Path, windows: pytest.MonkeyPatch
) -> None:
    mates = tmp_path / "mates"
    mates.mkdir()
    path = mates / "consent.json"
    path.write_bytes(b"{}\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "consent.json").write_bytes(b"{}\n")
    real_open = os.open
    swaps: list[object] = []

    def swap_then_hold(p: str | Path, flags: int, *args: int, **kwargs: int) -> int:
        if Path(p) == path and not flags & os.O_CREAT and not swaps:
            swaps.append(p)
            mates.rename(tmp_path / "mates-aside")
            mates.symlink_to(elsewhere, target_is_directory=True)
            raise _sharing_violation(p)
        return real_open(p, flags, *args, **kwargs)

    windows.setattr(os, "open", swap_then_hold)

    with pytest.raises(OSError, match="symlink or junction"):
        atomic_write.rewrite_in_place(path, '{"new": true}\n', restrict_to_owner=True)

    assert len(swaps) == 1
    assert (elsewhere / "consent.json").read_bytes() == b"{}\n"

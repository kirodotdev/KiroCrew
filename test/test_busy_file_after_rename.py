"""A file another process holds open is busy, not refused.

On Windows a rename onto a file that another handle has open fails, and a handle
that shares nothing fails the open itself. Two writers treat that as a busy file:

* the descriptor-pinned replace (``hooks.verified_replace_file_nolink``) answers
  ``"busy"``, which is not the ``"refused"`` kept for a hardlink, a scope escape or
  an ACL it cannot carry (the prompt route's 503 is pinned in
  ``test_prompts_authoring.py``);
* the fleet probe's stdlib-only ``_atomic_write`` retries the rename.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path

import pytest
from windows_sim import open_sharing_violation

from kiro_crew import atomic_write, platform_compat
from kiro_crew.hooks import verified_replace_file_nolink

# ── the descriptor-pinned replace ──


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _denied(winerror: int) -> PermissionError:
    exc = PermissionError(13, "Access is denied")
    exc.winerror = winerror  # set by CPython on Windows only
    return exc


@pytest.fixture
def by_name_rename(_floor_monkeypatch, monkeypatch):
    """The by-name rename branch Windows always takes, with that rename denied.

    Set ``winerror[0]`` to the Windows error code the final rename fails with.
    """
    _floor_monkeypatch.setattr(os, "supports_dir_fd", set())
    real_replace = os.replace
    winerror = [32]

    def refuse_final_rename(src, dst, *args, **kwargs):
        # Only the staged sibling onto the target: the staging is untouched.
        if Path(dst).name == "p.md" and Path(src).name != "p.md":
            raise _denied(winerror[0])
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", refuse_final_rename)
    return winerror


@pytest.mark.parametrize("winerror", [32, 33], ids=["sharing", "lock"])
def test_a_held_file_on_windows_is_busy_and_untouched(
    tmp_path, monkeypatch, by_name_rename, winerror
):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    by_name_rename[0] = winerror
    target = tmp_path / "p.md"
    target.write_text("BEFORE", encoding="utf-8")

    outcome = verified_replace_file_nolink(
        str(target), "AFTER", _sha("BEFORE"), max_bytes=1_000_000
    )

    assert outcome == "busy"
    assert target.read_text(encoding="utf-8") == "BEFORE"
    # The staged sibling is cleaned up like any other failed replace.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["p.md"]


def test_any_other_windows_denial_stays_refused(tmp_path, monkeypatch, by_name_rename):
    """A directory ACL that denies the rename is persistent: retrying cannot help."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    by_name_rename[0] = 5  # ERROR_ACCESS_DENIED
    target = tmp_path / "p.md"
    target.write_text("BEFORE", encoding="utf-8")

    outcome = verified_replace_file_nolink(
        str(target), "AFTER", _sha("BEFORE"), max_bytes=1_000_000
    )

    assert outcome == "refused"


def test_an_access_denied_rename_onto_a_held_file_is_busy(tmp_path, monkeypatch, by_name_rename):
    """A held destination fails the replace with WinError 5; the probe confirms the holder."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "file_held_open_elsewhere", lambda path: True)
    by_name_rename[0] = 5  # ERROR_ACCESS_DENIED
    target = tmp_path / "p.md"
    target.write_text("BEFORE", encoding="utf-8")

    outcome = verified_replace_file_nolink(
        str(target), "AFTER", _sha("BEFORE"), max_bytes=1_000_000
    )

    assert outcome == "busy"
    assert target.read_text(encoding="utf-8") == "BEFORE"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["p.md"]


@pytest.mark.parametrize(
    "held, expected", [(True, "busy"), (False, "refused")], ids=["held", "not-held"]
)
def test_a_first_open_a_holder_denies_is_busy_and_untouched(tmp_path, monkeypatch, held, expected):
    """The open fails before any check, with no winerror; only the probe's holder makes it busy."""
    monkeypatch.setattr(platform_compat, "file_held_open_elsewhere", lambda path: held)
    target = tmp_path / "p.md"
    target.write_text("BEFORE", encoding="utf-8")

    with open_sharing_violation(match="p.md", create_only=False):
        outcome = verified_replace_file_nolink(
            str(target), "AFTER", _sha("BEFORE"), max_bytes=1_000_000
        )

    assert outcome == expected
    assert target.read_text(encoding="utf-8") == "BEFORE"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["p.md"]


@pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="share modes are Windows-only")
@pytest.mark.parametrize("holder", ["open_rb", "shared_read", "no_sharing"])
def test_a_file_another_handle_holds_on_windows_is_busy(tmp_path, monkeypatch, holder):
    """A real handle on the destination reads as busy, whether it fails the open or the rename."""
    monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
    target = tmp_path / "p.md"
    target.write_text("BEFORE", encoding="utf-8")
    if holder == "open_rb":
        held = open(target, "rb")  # noqa: SIM115 - closed in the finally below
        release = held.close
    elif holder == "shared_read":
        fd = platform_compat.open_file_for_shared_read(target)

        def release() -> None:
            os.close(fd)

    else:
        import _winapi

        handle = _winapi.CreateFile(
            str(target),
            _winapi.GENERIC_READ,
            0,
            _winapi.NULL,
            _winapi.OPEN_EXISTING,
            0,
            _winapi.NULL,
        )

        def release() -> None:
            _winapi.CloseHandle(handle)

    try:
        assert platform_compat.file_held_open_elsewhere(target) is True
        # Only the holder that shares nothing refuses a read.
        refused = platform_compat.file_held_open_elsewhere(target, refuses_reads=True)
        assert refused is (holder == "no_sharing")
        outcome = verified_replace_file_nolink(
            str(target), "AFTER", _sha("BEFORE"), max_bytes=1_000_000, within_root=str(tmp_path)
        )
    finally:
        release()

    assert outcome == "busy"
    assert target.read_text(encoding="utf-8") == "BEFORE"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["p.md"]


def test_a_file_nothing_holds_is_not_held_open_elsewhere(tmp_path):
    """Only a sharing violation reads as held; an idle or missing file never does."""
    target = tmp_path / "p.md"
    target.write_text("BEFORE", encoding="utf-8")

    assert platform_compat.file_held_open_elsewhere(target) is False
    assert platform_compat.file_held_open_elsewhere(tmp_path / "missing.md") is False


def test_the_same_error_on_posix_stays_refused(tmp_path, monkeypatch, by_name_rename):
    """On POSIX an open handle never blocks a rename, so the error is genuine."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    target = tmp_path / "p.md"
    target.write_text("BEFORE", encoding="utf-8")

    outcome = verified_replace_file_nolink(
        str(target), "AFTER", _sha("BEFORE"), max_bytes=1_000_000
    )

    assert outcome == "refused"


# ── the fleet probe's stdlib-only writer ──


def _load_fleet_probe_sessions():
    path = (
        Path(__file__).resolve().parent.parent
        / "src/kiro_crew/builtin_skills/pipeline-conductor/scripts/fleet_probe_sessions.py"
    )
    spec = importlib.util.spec_from_file_location("_fleet_probe_sessions_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_fleet_probe_writer_retries_a_held_file_on_windows(tmp_path, monkeypatch):
    mod = _load_fleet_probe_sessions()
    target = tmp_path / "state.json"
    target.write_text("old", encoding="utf-8")
    real_replace = os.replace
    refusals = [2]

    def held_twice(src, dst, *args, **kwargs):
        if refusals[0]:
            refusals[0] -= 1
            raise PermissionError(32, "The process cannot access the file")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(mod.os, "replace", held_twice)
    monkeypatch.setattr(mod, "_ON_WINDOWS", True, raising=False)
    # The module's own pause, not the shared ``time.sleep`` every thread uses.
    monkeypatch.setattr(mod, "_REPLACE_BACKOFF_SECONDS", 0, raising=False)

    try:
        mod._atomic_write(target, "new")
    except PermissionError as exc:
        pytest.fail(f"the writer let a held file raise: {exc}")

    assert target.read_text(encoding="utf-8") == "new"
    assert refusals == [0]


def test_the_fleet_probe_retry_window_matches_the_shared_helper():
    mod = _load_fleet_probe_sessions()

    assert mod._REPLACE_ATTEMPTS == atomic_write._REPLACE_MAX_ATTEMPTS
    assert mod._REPLACE_BACKOFF_SECONDS == atomic_write._REPLACE_BACKOFF_SECONDS

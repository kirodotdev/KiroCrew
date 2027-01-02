"""Workflow run files are owner-only on Windows too.

``WorkflowRunStore.save`` locks the temp file down while it is still empty, so
the published run record is never readable by other local users. Off the event
loop the Windows DACL applies on any volume; on the loop a non-local volume is
skipped (an SMB round-trip there would stall the gateway), matching the rule
``config.loader_document`` applies to ``config.json``.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import sys
import threading
from pathlib import Path

import pytest

from kiro_crew.workflows import store as store_mod
from kiro_crew.workflows.store import WorkflowRunStore


@pytest.fixture
def lockdowns(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, int]]:
    """Act as Windows and record each lockdown with the file's size at that moment."""
    calls: list[tuple[Path, int]] = []
    test_thread = threading.get_ident()

    def _record(path) -> None:
        # This thread only: the SEL writer thread re-locks its non-empty log per append.
        if threading.get_ident() == test_thread:
            p = Path(path)
            calls.append((p, p.stat().st_size))

    monkeypatch.setattr(store_mod.platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(store_mod.platform_compat, "restrict_to_owner", _record)
    return calls


def _saved(store: WorkflowRunStore, run_id: str) -> dict:
    return json.loads((store.runs_dir / f"{run_id}.json").read_text("utf-8"))


def test_a_temp_swapped_after_the_lockdown_does_not_receive_the_record(
    monkeypatch, tmp_path
) -> None:
    """A file put at the temp's name after the DACL step is not written through."""
    monkeypatch.setattr(store_mod.platform_compat, "IS_POSIX", False)
    moved: list[Path] = []
    refused: list[OSError] = []
    real_restrict = store_mod.platform_compat.restrict_to_owner
    test_thread = threading.get_ident()

    def _swap_after_lockdown(path) -> None:
        # Another writer in the runs folder replaces the locked temp with its own file.
        # Only this test's own save is swapped; any other caller (the SEL writer thread
        # locking its log) gets the real lockdown.
        p = Path(path)
        if threading.get_ident() != test_thread or p.parent != store.runs_dir:
            real_restrict(path)
            return
        aside = p.with_name("locked-original.tmp-aside")
        try:
            os.replace(p, aside)  # rename-ok: the test swap
        except PermissionError as exc:
            # Windows refuses to rename a file the store still holds open.
            refused.append(exc)
            return
        p.write_text("REPLACEMENT", encoding="utf-8")
        moved.append(aside)

    monkeypatch.setattr(store_mod.platform_compat, "restrict_to_owner", _swap_after_lockdown)
    store = WorkflowRunStore(base_dir=tmp_path)

    store.save("wf_000110", {"run_id": "wf_000110", "status": "SECRET-RECORD"})

    published = (store.runs_dir / "wf_000110.json").read_text(encoding="utf-8")
    if sys.platform == "win32":
        # The swap cannot happen at all; the original record lands intact.
        assert refused and not moved
        assert json.loads(published)["status"] == "SECRET-RECORD"
    else:
        assert "SECRET-RECORD" not in published
        assert published == "REPLACEMENT"
        assert "SECRET-RECORD" in moved[0].read_text(encoding="utf-8")


def test_off_loop_save_locks_down_the_empty_temp_on_any_volume(
    lockdowns, monkeypatch, tmp_path
) -> None:
    def _no_volume_check(_path) -> bool:
        raise AssertionError("off the loop the volume must not decide")

    monkeypatch.setattr(store_mod.windows_acl, "volume_is_local", _no_volume_check)
    store = WorkflowRunStore(base_dir=tmp_path)

    store.save("wf_000101", {"run_id": "wf_000101", "status": "done"})

    # The empty temp beside the run file, under a random name.
    assert [(p.parent, size) for p, size in lockdowns] == [(store.runs_dir, 0)]
    assert lockdowns[0][0].name.endswith(".tmp")
    assert _saved(store, "wf_000101")["status"] == "done"


def test_on_loop_save_locks_down_a_local_volume(lockdowns, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(store_mod, "on_event_loop", lambda: True)
    monkeypatch.setattr(store_mod.windows_acl, "volume_is_local", lambda _p: True)
    store = WorkflowRunStore(base_dir=tmp_path)

    store.save("wf_000102", {"run_id": "wf_000102"})

    # The empty temp beside the run file, under a random name.
    assert [(p.parent, size) for p, size in lockdowns] == [(store.runs_dir, 0)]
    assert lockdowns[0][0].name.endswith(".tmp")


@pytest.mark.parametrize("volume", ["remote", "unknown"])
def test_on_loop_save_skips_a_non_local_volume_and_warns_once(
    lockdowns, monkeypatch, tmp_path, caplog, volume
) -> None:
    def _volume_is_local(_path) -> bool:
        if volume == "unknown":
            raise OSError("descriptor API unavailable")
        return False

    monkeypatch.setattr(store_mod, "on_event_loop", lambda: True)
    monkeypatch.setattr(store_mod.windows_acl, "volume_is_local", _volume_is_local)
    store = WorkflowRunStore(base_dir=tmp_path)

    with caplog.at_level(logging.WARNING, logger=store_mod.logger.name):
        store.save("wf_000103", {"run_id": "wf_000103"})
        store.save("wf_000104", {"run_id": "wf_000104"})

    assert lockdowns == []
    assert _saved(store, "wf_000104")["run_id"] == "wf_000104"
    skipped = [r for r in caplog.records if "owner-only DACL was skipped" in r.getMessage()]
    assert len(skipped) == 1


def test_a_failed_lockdown_still_persists_the_run(monkeypatch, tmp_path) -> None:
    def _refuse(_path) -> None:
        raise OSError("DACL write failed")

    monkeypatch.setattr(store_mod.platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(store_mod.platform_compat, "restrict_to_owner", _refuse)
    store = WorkflowRunStore(base_dir=tmp_path)

    store.save("wf_000105", {"run_id": "wf_000105"})

    assert _saved(store, "wf_000105")["run_id"] == "wf_000105"
    assert not (store.runs_dir / "wf_000105.json.tmp").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
def test_posix_run_file_lands_owner_only(tmp_path) -> None:
    store = WorkflowRunStore(base_dir=tmp_path)

    store.save("wf_000106", {"run_id": "wf_000106"})

    mode = stat.S_IMODE(os.stat(store.runs_dir / "wf_000106.json").st_mode)
    assert mode == 0o600

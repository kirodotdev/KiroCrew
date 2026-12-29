"""The app manager's escalation cleanup: symlink guard and the pinned-fd deletion.

``manager.register_builtin_apps`` removes an escalated built-in app directory only
when it is empty of data, never follows a symlinked app directory or meta file, and
pins its validation to the deletion through a directory fd, failing closed where the
platform has none.
"""

from __future__ import annotations

import json
import os


# --- escalation cleanup symlink guard (Codex R19) ---
def test_escalation_cleanup_skips_symlinked_app_dir(tmp_path, monkeypatch):
    """A symlinked escalated app dir must never be followed/deleted — the
    link target lives outside the apps tree (Codex R19 #2)."""
    import kiro_crew.apps.manager as mgr

    apps_root = tmp_path / "apps"
    apps_root.mkdir()
    # Real directory elsewhere that a malicious/legacy symlink points at
    outside = tmp_path / "outside-target"
    outside.mkdir()
    (outside / "installed.json").write_text(json.dumps({"origin": "builtin"}))
    (outside / "data").mkdir()
    (outside / "data" / "keep.txt").write_text("user data")
    (outside / "state.json").write_text("{}")

    (apps_root / "knowledge").symlink_to(outside)

    monkeypatch.setattr(mgr, "apps_dir", lambda: apps_root)
    monkeypatch.setattr(mgr, "app_dir", lambda name: apps_root / name)

    mgr.register_builtin_apps()

    # The symlink target must be fully intact — nothing followed or deleted.
    assert (outside / "state.json").exists()
    assert (outside / "data" / "keep.txt").exists()
    assert (apps_root / "knowledge").is_symlink()


def test_escalation_cleanup_skips_symlinked_meta_file(tmp_path, monkeypatch):
    """A symlinked installed.json must never be read (Codex R23 #1)."""
    import kiro_crew.apps.manager as mgr

    apps_root = tmp_path / "apps"
    apps_root.mkdir()
    esc = apps_root / "knowledge"
    esc.mkdir()
    # Sensitive file outside the app dir that a malicious symlink targets
    secret = tmp_path / "credentials.json"
    secret.write_text(json.dumps({"origin": "builtin", "token": "s3cr3t"}))
    (esc / "installed.json").symlink_to(secret)
    (esc / "state.json").write_text("{}")

    monkeypatch.setattr(mgr, "apps_dir", lambda: apps_root)
    monkeypatch.setattr(mgr, "app_dir", lambda name: apps_root / name)

    mgr.register_builtin_apps()

    # meta must be treated as None -> keep branch -> nothing deleted
    assert (esc / "state.json").exists()
    assert (esc / "installed.json").is_symlink()
    assert secret.exists()


def test_escalation_cleanup_keeps_dir_when_data_present(tmp_path, monkeypatch):
    """Non-empty data/ -> whole dir kept, no partial deletion (R29 #2)."""
    import kiro_crew.apps.manager as mgr

    apps_root = tmp_path / "apps"
    apps_root.mkdir()
    esc = apps_root / "knowledge"
    esc.mkdir()
    (esc / "installed.json").write_text(json.dumps({"origin": "builtin"}))
    (esc / "data").mkdir()
    (esc / "data" / "keep.txt").write_text("user data")
    (esc / "state.json").write_text("{}")

    monkeypatch.setattr(mgr, "apps_dir", lambda: apps_root)
    monkeypatch.setattr(mgr, "app_dir", lambda name: apps_root / name)

    mgr.register_builtin_apps()

    assert (esc / "state.json").exists()  # nothing partially deleted
    assert (esc / "data" / "keep.txt").exists()


def test_escalation_cleanup_removes_empty_builtin_via_pinned_fd(tmp_path, monkeypatch):
    """No data/ -> dir removed through the pinned descriptor (R29 #2)."""
    import kiro_crew.apps.manager as mgr

    apps_root = tmp_path / "apps"
    apps_root.mkdir()
    esc = apps_root / "knowledge"
    esc.mkdir()
    (esc / "installed.json").write_text(json.dumps({"origin": "builtin"}))
    (esc / "state.json").write_text("{}")

    monkeypatch.setattr(mgr, "apps_dir", lambda: apps_root)
    monkeypatch.setattr(mgr, "app_dir", lambda name: apps_root / name)

    mgr.register_builtin_apps()

    if (
        os.open in os.supports_dir_fd
        and os.unlink in os.supports_dir_fd
        and os.rmdir in os.supports_dir_fd
        and hasattr(os, "O_DIRECTORY")
    ):
        assert not esc.exists()  # dir_fd deletion supported
    else:  # no race-free primitive -> fail closed -> kept
        assert esc.exists()


# --- Codex R36: escalation cleanup pins BEFORE validating ---
def test_escalation_cleanup_fails_closed_without_dirfd(tmp_path, monkeypatch):
    """Platforms without dir_fd primitives cannot pin validation to the
    deletion, so cleanup must be skipped entirely (fail closed)."""
    import kiro_crew.apps.manager as mgr

    apps_root = tmp_path / "apps"
    apps_root.mkdir()
    esc = apps_root / "knowledge"
    esc.mkdir()
    (esc / "installed.json").write_text(json.dumps({"origin": "builtin"}))

    monkeypatch.setattr(mgr, "apps_dir", lambda: apps_root)
    monkeypatch.setattr(mgr, "app_dir", lambda name: apps_root / name)
    monkeypatch.setattr(mgr, "_dirfd_ops_supported", lambda: False)

    mgr.register_builtin_apps()

    assert esc.is_dir()  # kept — no safe primitives to delete with
    assert (esc / "installed.json").exists()


def test_escalation_cleanup_swapped_entry_survives(tmp_path, monkeypatch):
    """A directory swapped in at the same name AFTER the descriptor pin must
    not be rmdir'd: the final unlink verifies the entry still refers to the
    pinned inode."""
    import os as _os

    import kiro_crew.apps.manager as mgr

    apps_root = tmp_path / "apps"
    apps_root.mkdir()
    esc = apps_root / "knowledge"
    esc.mkdir()
    (esc / "installed.json").write_text(json.dumps({"origin": "builtin"}))

    monkeypatch.setattr(mgr, "apps_dir", lambda: apps_root)
    monkeypatch.setattr(mgr, "app_dir", lambda name: apps_root / name)

    real_rmtree = mgr._rmtree_dirfd

    def racing_rmtree(fd):
        # Simulate the race: the validated dir is renamed away and an
        # attacker drops a NEW (empty) dir at the same name, right after
        # the pin but before the final unlink-by-name.
        real_rmtree(fd)
        _os.rename(str(esc), str(tmp_path / "moved-away"))
        (apps_root / "knowledge").mkdir()

    monkeypatch.setattr(mgr, "_rmtree_dirfd", racing_rmtree)

    mgr.register_builtin_apps()

    # The swapped-in directory is NOT the validated inode — it must survive.
    assert (apps_root / "knowledge").is_dir()

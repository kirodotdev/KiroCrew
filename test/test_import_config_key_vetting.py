"""An import skips a config.json whose roster keys or workspace folders could escape.

The archive's ``config.json`` is vetted before either import mode applies it. A roster key
or ``member_id`` that is not exactly one path component, or a workspace folder outside this
install's workspace root, skips the whole document; the rest of the import continues.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import portability


@pytest.fixture(autouse=True)
def _roots(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "ws-root"))


def _stage(tmp_path: Path, config: dict) -> Path:
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "config.json").write_text(json.dumps(config), encoding="utf-8")
    return snap


def _vet(snap: Path):
    summary: dict = {"items": []}
    vetted = portability._vet_archive_settings(snap, summary)
    return vetted, summary


@pytest.mark.parametrize("key", ["../x", "a/b", "..", ".", "a\\b", "a\nb"])
def test_a_roster_key_that_is_not_one_path_component_skips_the_config(tmp_path, key):
    snap = _stage(tmp_path, {"agents": {key: {"member_id": "ok"}}})
    vetted, summary = _vet(snap)
    assert "config.json" not in vetted
    assert not (snap / "config.json").exists()
    assert summary.get("refused_merges") == ["config"], summary
    assert any(i.startswith("config (skipped: ") and "agent name" in i for i in summary["items"])


@pytest.mark.parametrize("member_id", ["../x", "a/b", "..", "a\nb"])
def test_a_member_id_that_is_not_one_path_component_skips_the_config(tmp_path, member_id):
    snap = _stage(tmp_path, {"agents": {"ok": {"member_id": member_id}}})
    vetted, summary = _vet(snap)
    assert "config.json" not in vetted
    assert any("member_id" in i for i in summary["items"]), summary


def test_a_key_with_dots_spaces_or_cjk_is_kept(tmp_path):
    cfg = {"agents": {"my.pkg": {"member_id": "m.1"}, "my crew": {}, "小明": {}}}
    snap = _stage(tmp_path, cfg)
    vetted, summary = _vet(snap)
    assert vetted["config.json"] == cfg
    assert (snap / "config.json").exists()
    assert not summary.get("refused_merges")


@pytest.mark.parametrize(
    "workspace_dir",
    [
        "../../outside",
        "..\\outside",
        "../a\x00b",
        "~\x00/../x",
        r"C:..\x",
        "D:x",
        pytest.param(
            "~nosuchuser_zz/x",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="Windows expands ~name, so the runtime does not fail on it",
            ),
        ),
        pytest.param(
            "./~nosuchuser_zz/x",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="Windows expands ~name, so the runtime does not fail on it",
            ),
        ),
        pytest.param(
            "\\\\/../../x",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="Windows reads a leading double backslash as a UNC root, not judged",
            ),
        ),
        ".. /x",
        pytest.param(
            "C:/x/../../../etc",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="Windows reads C:/ as an absolute path, which is not judged",
            ),
        ),
        pytest.param(
            r"\x/../../../../../../etc",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="Windows reads a leading backslash as an absolute path, which is not judged",
            ),
        ),
        pytest.param(
            r"workspace/a\b/../../..",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="Windows reads both spellings as the same path, which stays inside",
            ),
        ),
        pytest.param(
            r"a\b/../../x",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="Windows reads both spellings as the same path, which stays inside",
            ),
        ),
    ],
)
def test_a_workspace_folder_outside_the_roots_skips_the_config(tmp_path, workspace_dir):
    snap = _stage(tmp_path, {"workspaces": {"evil": {"dir": workspace_dir}}})
    vetted, summary = _vet(snap)
    assert "config.json" not in vetted
    text = " ".join(summary["items"])
    assert "evil" in text and "workspace" in text, summary
    assert workspace_dir not in text


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows collapses .. before following a link, so there is no escape to refuse",
)
def test_a_workspace_folder_that_escapes_through_a_symlink_skips_the_config(tmp_path):
    workspace = tmp_path / "home" / "workspace"
    workspace.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (workspace / "link").symlink_to(outside, target_is_directory=True)

    snap = _stage(tmp_path, {"workspaces": {"evil": {"dir": "workspace/link/../target"}}})
    vetted, summary = _vet(snap)
    assert "config.json" not in vetted
    text = " ".join(summary["items"])
    assert "evil" in text and "workspace" in text, summary


def test_a_workspace_folder_under_the_workspace_root_or_relative_is_kept(tmp_path):
    cfg = {
        "workspaces": {
            "rel": {"dir": "workspace"},
            "plain": "workspace-two",
            "dotdot": {"dir": "workspace/a/../b"},
            "dotdot-trailing": {"dir": "workspace/a/../b/"},
            "backslash": {"dir": r"workspace/a\b"},
            "inside": {"dir": str(tmp_path / "ws-root" / "proj")},
        }
    }
    snap = _stage(tmp_path, cfg)
    vetted, _ = _vet(snap)
    assert vetted["config.json"] == cfg


def test_a_relative_workspace_folder_that_is_the_data_home_is_refused(tmp_path):
    # A relative folder that resolves to the data home itself is refused.
    snap = _stage(tmp_path, {"workspaces": {"dotdot-root": {"dir": "workspace/.."}}})
    vetted, summary = _vet(snap)
    assert "config.json" not in vetted
    assert summary.get("refused_merges") == ["config"], summary


@pytest.mark.parametrize(
    "workspace_dir",
    [
        "/home/alice/code/proj",
        "/var/elsewhere/x",
        "/etc",
        "/x/../../etc",
        r"C:\x\..\..\y",
        r"\\host\share\..\y",
    ],
)
def test_an_absolute_workspace_folder_keeps_the_whole_config(tmp_path, monkeypatch, workspace_dir):
    """An absolute folder is a supported placement; it must not drop agents and settings."""
    import os

    real_realpath = os.path.realpath

    def lexical_for_unc(path, *args, **kwargs):
        # On Windows realpath of "\\host\share\..." opens an SMB connection to "host", and
        # its answer (WinError 53, 64, 67, or a slow timeout) depends on the runner's network.
        spelled = os.fspath(path)
        if os.path.splitdrive(spelled)[0][:2] in ("\\\\", "//"):
            return os.path.normpath(spelled)
        return real_realpath(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", lexical_for_unc)
    cfg = {"agents": {"keep": {}}, "workspaces": {"proj": {"dir": workspace_dir}}}
    snap = _stage(tmp_path, cfg)
    vetted, summary = _vet(snap)
    assert vetted["config.json"] == cfg
    assert not summary.get("refused_merges")


def test_an_absolute_folder_the_os_cannot_resolve_keeps_the_whole_config(tmp_path, monkeypatch):
    """Resolving a folder on an unreachable share raises (WinError 64 on Windows).

    The data-home check must not let that escape: the import keeps the config, and the
    runtime resolves the folder again at use, where an unjudgeable one is not used.
    """
    real_realpath = os.path.realpath

    def _realpath(path, *args, **kwargs):
        if "unreachable-share" in str(path):
            raise OSError(64, "The specified network name is no longer available")
        return real_realpath(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", _realpath)
    cfg = {"agents": {"keep": {}}, "workspaces": {"proj": {"dir": "/unreachable-share/y"}}}
    snap = _stage(tmp_path, cfg)
    vetted, summary = _vet(snap)
    assert vetted["config.json"] == cfg
    assert not summary.get("refused_merges")


def test_a_windows_share_the_install_does_not_trust_is_never_resolved(monkeypatch):
    """On Windows, resolving a UNC folder opens SMB to the host the archive names.

    Only the vetting module's ``os`` says ``nt``: the global ``os.name`` would make pathlib
    build Windows paths on a POSIX host. The spy answers a UNC resolve with the path itself,
    so a red Windows run makes no network call either.
    """
    from kiro_crew import archive_config_vetting
    from kiro_crew.config.paths import config_dir
    from kiro_crew.hooks import is_unc_shape

    real_realpath = os.path.realpath
    unc_resolved: list[str] = []

    def spy(path, *args, **kwargs):
        spelled = os.fspath(path)
        if is_unc_shape(spelled):
            unc_resolved.append(spelled)
            return os.path.normpath(spelled)
        return real_realpath(path, *args, **kwargs)

    view = SimpleNamespace(**{**vars(os.path), "realpath": spy})
    monkeypatch.setattr(
        archive_config_vetting, "os", SimpleNamespace(**{**vars(os), "name": "nt", "path": view})
    )
    refusal = archive_config_vetting.config_document_refusal

    assert refusal({"workspaces": {"proj": {"dir": "//evil-host/share/ws"}}}) is None
    assert unc_resolved == []
    if os.name == "nt":  # the device spelling of a drive path is a local folder
        why = refusal({"workspaces": {"home": {"dir": "\\\\.\\" + real_realpath(config_dir())}}})
        assert why is not None and "data home itself" in why

    # The healthy side: a data home whose real path is on a share (a roaming profile)
    # still resolves "." and refuses it; trusted as the data home, its absolute share
    # spelling is resolved and refused too.
    share_home = Path("//nas/sync/crew")
    monkeypatch.setattr("kiro_crew.config.paths.config_dir", lambda: share_home)
    why = refusal({"workspaces": {"home": {"dir": "."}}})
    assert why is not None and "data home itself" in why
    # Another spelling on the data home's own share is resolved ("crew." is the data home
    # to Windows); the same folder on another host still is not.
    refusal(
        {"workspaces": {"home": {"dir": "//nas/sync/crew."}, "w": {"dir": "//evil/sync/crew."}}}
    )
    assert "//nas/sync/crew." in unc_resolved
    assert not [p for p in unc_resolved if "evil" in p]
    monkeypatch.setattr("kiro_crew.config.paths.peek_data_home", lambda: share_home)
    why = refusal({"workspaces": {"home": {"dir": "//nas/sync/crew"}}})
    assert why is not None and "data home itself" in why


@pytest.mark.parametrize("workspace_dir", ["../../outside", "..\\outside"])
def test_the_overlay_config_local_json_is_held_to_the_same_workspace_rule(tmp_path, workspace_dir):
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "config.local.json").write_text(
        json.dumps({"workspaces": {"evil": {"dir": workspace_dir}}}), encoding="utf-8"
    )
    vetted, summary = _vet(snap)
    assert "config.local.json" not in vetted
    assert not (snap / "config.local.json").exists()
    assert summary.get("refused_merges") == ["config.local"], summary


@pytest.mark.parametrize(
    "workspace_dir",
    ["/x/../../etc", r"\x\..\..\y", r"C:\x\..\..\y", r"\\host\share\..\y"],
)
def test_a_rooted_or_drive_folder_is_kept_on_every_platform(workspace_dir):
    """Kept where Windows or the OS reads it as absolute; on POSIX the backslash forms are one
    name inside the data home."""
    from kiro_crew import archive_config_vetting

    # Only the vetting module's own ``os`` reads every path as relative: patched on
    # ``os.path`` itself, a data-home resolve on any other thread would create the home
    # under the working directory, the checkout.
    relative = SimpleNamespace(**{**vars(os.path), "isabs": lambda p: False})
    with pytest.MonkeyPatch.context() as scoped:
        scoped.setattr(
            archive_config_vetting, "os", SimpleNamespace(**{**vars(os), "path": relative})
        )
        outside = archive_config_vetting._dir_outside_roots(workspace_dir, ["/w", "/data/Crew"])
    assert outside is False


def test_workspace_containment_compares_case_the_way_the_platform_does():
    """On a case-insensitive platform a differently cased spelling of a root is inside it."""
    import os

    from kiro_crew.archive_config_vetting import _dir_outside_roots

    roots = ["/w", "/data/Crew"]
    case_sensitive = os.path.normcase("A") == "A"  # False on Windows, where it lowercases
    assert _dir_outside_roots("../CREW/x", roots) is case_sensitive
    with pytest.MonkeyPatch.context() as scoped:
        scoped.setattr(os.path, "normcase", lambda p: p.lower())
        outside = _dir_outside_roots("../CREW/x", roots)
    assert outside is False

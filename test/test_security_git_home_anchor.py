"""The folder Git for Windows takes as home is a root of the credential floor and mask.

``Path.home()`` reads ``USERPROFILE`` on Windows, while Git for Windows reads
``HOME`` first. These tests stand
``Path.home()`` on one folder (the profile) and Git's home on another, then ask the
read gate and the sandbox mask about Git's copy of the credential files.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from kiro_crew import security
from kiro_crew.security import paths, paths_resolver
from kiro_crew.security.paths_resolver import PathResolutionStalled, StallCause, StallStage
from kiro_crew.testing.links import make_dir_link

_LEAVES = (".git-credentials", ".ssh/id_ed25519", ".netrc")


@pytest.fixture
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    profile = tmp_path / "up"
    git_home = tmp_path / "githome"
    for root in (profile, git_home):
        (root / ".ssh").mkdir(parents=True)
        for leaf in _LEAVES:
            (root / leaf).write_text("dummy", encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: profile))
    monkeypatch.setattr(paths_resolver, "_ON_WINDOWS", True)
    for name in ("HOME", "HOMEDRIVE", "HOMEPATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    security._home_targets_cache.clear()
    yield profile, git_home
    security._home_targets_cache.clear()


def _covered(root: Path) -> list[bool]:
    """Per leaf: the read gate refuses it AND the mask lists it or a parent folder."""
    masked = set(paths.sandbox_credential_targets())
    out = []
    for leaf in _LEAVES:
        path = root.joinpath(*leaf.split("/"))
        in_mask = any(str(p) in masked for p in (path, *path.parents))
        out.append(security.is_sensitive_path(str(path)) and in_mask)
    return out


def _set_homedrive(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """Split *folder* the way Windows does (``H:`` plus ``\\home``), on any OS."""
    monkeypatch.setenv("HOMEDRIVE", str(folder.parent))
    monkeypatch.setenv("HOMEPATH", os.sep + folder.name)


def test_home_is_a_root(homes, monkeypatch) -> None:
    profile, git_home = homes
    monkeypatch.setenv("HOME", str(git_home))
    assert _covered(git_home) == [True, True, True]
    assert _covered(profile) == [True, True, True]


def test_a_linked_home_is_covered_under_both_spellings(homes, monkeypatch, tmp_path) -> None:
    """The mask denies the paths it is handed, so it needs the link's spelling too."""
    _profile, git_home = homes
    link = tmp_path / "githome-link"
    make_dir_link(link, git_home)
    monkeypatch.setenv("HOME", str(link))
    assert _covered(link) == [True, True, True]
    assert _covered(git_home) == [True, True, True]


def test_a_linked_leaf_under_git_home_is_refused_at_its_real_path(
    homes, monkeypatch, tmp_path
) -> None:
    """A dotfile-managed ``.ssh`` link under Git's home: the key's real path is refused."""
    _profile, git_home = homes
    store = tmp_path / "dotfiles-ssh"
    store.mkdir()
    (store / "id_ed25519").write_text("dummy", encoding="utf-8")
    (git_home / ".ssh" / "id_ed25519").unlink()
    (git_home / ".ssh").rmdir()
    make_dir_link(git_home / ".ssh", store)
    monkeypatch.setenv("HOME", str(git_home))
    assert security.is_sensitive_path(str(store / "id_ed25519"))


def test_a_git_home_that_stalls_refuses_rather_than_drop_a_linked_leaf(
    homes, monkeypatch, tmp_path
) -> None:
    """A stalled Git home fails closed: its ``.ssh`` link's real target stays refused.

    The gate compares only against roots resolved fresh, so it refuses while Git's
    home cannot be resolved, as for every other home root.
    """
    profile, git_home = homes
    store = tmp_path / "dotfiles-ssh"
    store.mkdir()
    (store / "id_ed25519").write_text("dummy", encoding="utf-8")
    (git_home / ".ssh" / "id_ed25519").unlink()
    (git_home / ".ssh").rmdir()
    make_dir_link(git_home / ".ssh", store)
    monkeypatch.setenv("HOME", str(git_home))
    real = paths._realpaths_or_none
    asked: list[str] = []

    def stall_on_git_home(batch: list[str]) -> list[str | None]:
        if batch[0] == str(git_home):
            asked.append(batch[0])
            raise PathResolutionStalled(batch[0], str(git_home), cause=StallCause.FILESYSTEM_STALL)
        return real(batch)

    monkeypatch.setattr(paths, "_realpaths_or_none", stall_on_git_home)
    assert security.is_sensitive_path(str(store / "id_ed25519"))
    assert security.is_sensitive_path(str(profile / ".netrc"))
    assert asked


def test_a_git_home_stall_is_reported_as_a_root_stall(homes, monkeypatch) -> None:
    """The audit row names the root that wedged: stage ROOTS, its cause, its prefix."""
    _profile, git_home = homes
    monkeypatch.setenv("HOME", str(git_home))
    real = paths._realpaths_or_none

    def stall_on_git_home(batch: list[str]) -> list[str | None]:
        if batch[0] == str(git_home):
            raise PathResolutionStalled(batch[0], str(git_home), cause=StallCause.FILESYSTEM_STALL)
        return real(batch)

    monkeypatch.setattr(paths, "_realpaths_or_none", stall_on_git_home)
    with pytest.raises(PathResolutionStalled) as info:
        paths._resolved_root_key()
    assert info.value.stage == StallStage.ROOTS
    assert info.value.cause == StallCause.FILESYSTEM_STALL
    assert info.value.prefix == paths._stall_prefix(str(git_home))


def test_only_gits_own_files_are_guarded_under_git_home(homes, monkeypatch) -> None:
    """Other floor rows under Git's home, such as a Docker config, stay readable."""
    _profile, git_home = homes
    docker = git_home / ".docker" / "config.json"
    docker.parent.mkdir()
    docker.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("HOME", str(git_home))
    assert not security.is_sensitive_path(str(docker))
    masked = set(paths.sandbox_credential_targets())
    assert not any(str(p) in masked for p in (docker, docker.parent))
    assert _covered(git_home) == [True, True, True]


def test_the_target_build_never_touches_git_home(homes, monkeypatch) -> None:
    """Git's leaves resolve in Git's home's own call, so a hang there never charges $HOME."""
    profile, git_home = homes
    monkeypatch.setenv("HOME", str(git_home))
    real = paths._realpaths_or_none
    batches: list[list[str]] = []

    def recording(batch: list[str]) -> list[str | None]:
        batches.append(list(batch))
        return real(batch)

    monkeypatch.setattr(paths, "_realpaths_or_none", recording)
    assert security.is_sensitive_path(str(git_home / ".netrc"))
    assert not security.is_sensitive_path(str(profile / "notes.txt"))
    for batch in batches:
        if batch[0] != str(git_home):
            assert not any(p.startswith(str(git_home)) for p in batch), batch


def test_a_relative_home_adds_no_root(homes, monkeypatch) -> None:
    profile, _git_home = homes
    monkeypatch.setenv("HOME", "githome")
    assert paths_resolver._git_home_root(str(profile)) is None


def test_homedrive_homepath_naming_a_missing_folder_adds_no_root(
    homes, monkeypatch, tmp_path
) -> None:
    """Git uses this pair only for an existing folder, so it never becomes a root.

    A disconnected home share must not be probed on every gate decision.
    """
    profile, _git_home = homes
    _set_homedrive(monkeypatch, tmp_path / "disconnected-share")
    assert paths._resolve_root_anchors(str(profile)).git_home == ()
    assert not security.is_sensitive_path(str(profile / "notes.txt"))


def test_home_wins_over_homedrive_homepath(homes, monkeypatch, tmp_path) -> None:
    _profile, git_home = homes
    monkeypatch.setenv("HOME", str(git_home))
    _set_homedrive(monkeypatch, tmp_path / "elsewhere")
    assert paths_resolver._git_home_root(str(Path.home())) == str(git_home)


def test_the_profile_folder_adds_no_root(homes, monkeypatch) -> None:
    profile, _git_home = homes
    monkeypatch.setenv("HOME", str(profile) + os.sep)
    assert paths_resolver._git_home_root(str(profile)) is None
    assert paths._resolve_root_anchors(str(profile)).git_home == ()


def test_a_value_naming_a_file_adds_no_mask_target(homes, monkeypatch) -> None:
    """A ``HOME`` that names a file is no folder Git can keep credentials in."""
    _profile, git_home = homes
    monkeypatch.setenv("HOME", str(git_home / ".netrc"))
    assert not any(t.startswith(str(git_home)) for t in paths.sandbox_credential_targets())


def test_a_git_home_created_after_launch_is_already_in_the_mask_plan(homes, monkeypatch) -> None:
    """A folder missing at launch stays planned, so the keeper labels it when Git makes it."""
    _profile, git_home = homes
    later = git_home.parent / "later-home"
    monkeypatch.setenv("HOME", str(later))
    planned = set(paths.sandbox_credential_targets())
    for leaf in _LEAVES:
        path = later.joinpath(*leaf.split("/"))
        assert any(str(p) in planned for p in (path, *path.parents)), leaf


def test_unset_keeps_the_roots_and_targets_unchanged(homes) -> None:
    profile, git_home = homes
    roots = paths._resolve_root_anchors(str(profile))
    assert roots.git_home == ()
    assert _covered(git_home) == [False, False, False]


def test_not_windows_adds_no_root(homes, monkeypatch) -> None:
    _profile, git_home = homes
    monkeypatch.setattr(paths_resolver, "_ON_WINDOWS", False)
    monkeypatch.setenv("HOME", str(git_home))
    assert paths_resolver._git_home_root(str(Path.home())) is None


def test_session_rules_name_where_a_linked_git_leaf_leads(homes, monkeypatch, tmp_path) -> None:
    """A dotfile-managed ``.ssh`` link under Git's home: the rule set names its target too."""
    _profile, git_home = homes
    store = tmp_path / "dotfiles-ssh"
    store.mkdir()
    (git_home / ".ssh" / "id_ed25519").unlink()
    (git_home / ".ssh").rmdir()
    make_dir_link(git_home / ".ssh", store)
    monkeypatch.setenv("HOME", str(git_home))
    targets = {os.path.normcase(t) for t in paths.credential_rule_targets()}
    assert os.path.normcase(os.path.realpath(store)) in targets


def test_a_git_home_that_stalls_keeps_every_other_session_rule(homes, monkeypatch) -> None:
    """A Git home on a share that does not answer costs only its own resolution."""
    profile, git_home = homes
    monkeypatch.setenv("HOME", str(git_home))
    from kiro_crew.security import paths_targets

    def stall(_roots):
        raise PathResolutionStalled(str(git_home), str(git_home), cause=StallCause.FILESYSTEM_STALL)

    monkeypatch.setattr(paths_targets, "_git_home_anchored", stall)
    complete: list[bool] = []
    targets = set(paths.credential_rule_targets(complete=complete))
    assert str(profile / ".netrc") in targets
    assert str(git_home / ".netrc") in targets
    # Reported partial: a link under Git's home may lead where no target names.
    assert complete == [False]


def test_a_stalled_git_home_refuses_the_read_only_deny_list(homes, monkeypatch) -> None:
    """A Side Chat's read-only spec is not built on a partial list."""
    _profile, git_home = homes
    monkeypatch.setenv("HOME", str(git_home))
    from kiro_crew.dashboard import side_readonly_spec
    from kiro_crew.security import paths_targets

    def stall(_roots):
        raise PathResolutionStalled(str(git_home), str(git_home), cause=StallCause.FILESYSTEM_STALL)

    monkeypatch.setattr(paths_targets, "_git_home_anchored", stall)
    with pytest.raises(RuntimeError):
        side_readonly_spec.credential_denied_paths()


def test_the_rule_build_never_stats_git_home_after_its_lookup(homes, monkeypatch) -> None:
    """The file test rides the bounded lookup, so assembling the rules reads no folder."""
    _profile, git_home = homes
    monkeypatch.setenv("HOME", str(git_home))
    roots = paths._resolve_root_anchors(str(Path.home()), profiles=False)
    assert roots.git_home_is_file is False
    real_isdir = os.path.isdir

    def no_git_stat(path):  # type: ignore[no-untyped-def]
        assert not os.fspath(path).startswith(str(git_home)), path
        return real_isdir(path)

    monkeypatch.setattr(os.path, "isdir", no_git_stat)
    monkeypatch.setattr(os.path, "lexists", lambda p: (_ for _ in ()).throw(AssertionError(p)))
    assert paths._anchored_home_targets((), paths._SENSITIVE_HOME_DIRS, roots=roots)


def test_write_only_rules_never_resolve_git_home(homes, monkeypatch) -> None:
    """No write row is anchored under Git's home, so its folder is never waited on."""
    _profile, git_home = homes
    monkeypatch.setenv("HOME", str(git_home))
    from kiro_crew.security import paths_targets

    monkeypatch.setattr(
        paths_targets, "_git_home_anchored", Mock(side_effect=AssertionError("resolved"))
    )
    assert paths.write_protected_home_targets()
    assert paths.write_protected_home_target_split(())[0]


def test_git_homes_known_hosts_is_re_exposed_under_its_masked_ssh(homes, monkeypatch) -> None:
    """Git verifies a remote against the ``known_hosts`` in its own ``.ssh``; keys stay hidden."""
    from kiro_crew.acp_backends import ACP_BACKEND_DEEPSEEK
    from kiro_crew.agent_sdk import tool_gate

    profile, git_home = homes
    monkeypatch.setenv("HOME", str(git_home))
    monkeypatch.setattr(os.path, "expanduser", lambda p: str(profile) if p == "~" else p)
    hidden = (str(profile / ".ssh"), str(git_home / ".ssh"))
    assert tool_gate.adapter_expose_files(ACP_BACKEND_DEEPSEEK, hidden[:1]) == (
        str(profile / ".ssh" / "known_hosts"),
    )
    exposed = tool_gate.adapter_expose_files(ACP_BACKEND_DEEPSEEK, hidden)
    assert str(git_home / ".ssh" / "known_hosts") in exposed
    assert str(profile / ".ssh" / "known_hosts") in exposed
    assert not any(e.endswith("id_ed25519") for e in exposed)


def test_git_homes_file_test_is_asked_of_the_resolver_child(homes, monkeypatch) -> None:
    """The bounded gate path never stats Git's home on the calling thread."""
    _profile, git_home = homes
    monkeypatch.setenv("HOME", str(git_home))
    from kiro_crew.security import paths_targets

    asked: list[list[str]] = []
    real = paths._non_folders
    monkeypatch.setattr(paths, "_non_folders", lambda p: asked.append(p) or real(p))
    monkeypatch.setattr(
        os.path, "lexists", lambda p: (_ for _ in ()).throw(AssertionError("stat on caller"))
    )
    roots = paths_targets._git_home_anchored(
        paths._resolve_root_anchors(str(Path.home()), profiles=False, git=False)
    )
    assert asked == [[str(git_home)]]
    assert roots.git_home_is_file is False

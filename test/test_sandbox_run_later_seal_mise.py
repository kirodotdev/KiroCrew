"""The run-later seal covers mise's config and state folders.

The gateway runs ``mise env`` at every start and takes the variables mise's global
config sets, and mise reads every config its trust list (in the state folder)
names. A sandboxed command that could write either folder would set the gateway's
environment at its next start, so both are sealed read-only like the user units.
"""

from __future__ import annotations

import os

from kiro_crew import sandbox_run_later


def _targets(home, env):
    return sandbox_run_later.run_later_targets(str(home), namespace=True, env=env)


def test_mise_config_and_state_folders_are_sealed(tmp_path):
    targets = _targets(tmp_path, {})
    assert os.path.join(str(tmp_path), ".config", "mise") in targets
    assert os.path.join(str(tmp_path), ".local", "state", "mise") in targets


def test_mise_folders_follow_absolute_xdg_homes(tmp_path):
    config = tmp_path / "xdg-config"
    state = tmp_path / "xdg-state"
    env = {"XDG_CONFIG_HOME": str(config), "XDG_STATE_HOME": str(state)}
    targets = _targets(tmp_path / "home", env)
    assert os.path.join(str(config), "mise") in targets
    assert os.path.join(str(state), "mise") in targets


def test_absent_mise_folders_are_created_for_the_seal(tmp_path):
    created = sandbox_run_later.materialize_run_later_dirs(str(tmp_path), {})
    for rel in (".config/mise", ".local/state/mise"):
        path = os.path.join(str(tmp_path), *rel.split("/"))
        assert path in created
        assert os.path.isdir(path)


def test_a_moved_mise_folder_inside_the_home_is_sealed_and_created(tmp_path):
    """The gateway's mise reads ``MISE_CONFIG_DIR`` / ``MISE_STATE_DIR`` when set."""
    config = tmp_path / "dots" / "mise-config"
    state = tmp_path / "dots" / "mise-state"
    env = {"MISE_CONFIG_DIR": str(config), "MISE_STATE_DIR": str(state)}
    targets = _targets(tmp_path, env)
    assert str(config) in targets and str(state) in targets
    created = sandbox_run_later.materialize_run_later_dirs(str(tmp_path), env)
    assert str(config) in created and str(state) in created


def test_a_mise_folder_under_a_moved_xdg_home_is_created(tmp_path):
    """No mise override: mise falls back to ``$XDG_*_HOME/mise``, so that is made."""
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
        "XDG_STATE_HOME": str(tmp_path / "st"),
    }
    created = sandbox_run_later.materialize_run_later_dirs(str(tmp_path), env)
    assert str(tmp_path / "cfg" / "mise") in created
    assert str(tmp_path / "st" / "mise") in created


def test_a_mise_folder_outside_the_home_is_not_sealed(tmp_path):
    outside = tmp_path / "elsewhere" / "mise"
    targets = _targets(tmp_path / "home", {"MISE_CONFIG_DIR": str(outside)})
    assert str(outside) not in targets


def test_the_trust_list_links_are_not_walked(tmp_path):
    """mise's trust list links to each trusted folder, the home included; the seal
    must hold the links, not walk them and seal every folder they reach."""
    trusted = tmp_path / ".local" / "state" / "mise" / "trusted-configs"
    trusted.mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    (trusted / "home-abc").symlink_to(tmp_path)
    (trusted / "project-def").symlink_to(project)
    folders, linked, links = sandbox_run_later.run_later_link_folders(
        str(tmp_path), namespace=True, env={}
    )
    assert str(project) not in linked and str(tmp_path) not in linked
    assert not any(str(trusted) in link for link in links)
    assert not any(folder.startswith(str(trusted)) for folder in folders)
    # The state folder itself is still sealed.
    assert str(tmp_path / ".local" / "state" / "mise") in _targets(tmp_path, {})


def test_a_desktop_search_dir_gets_no_mise_seal(tmp_path):
    """mise never reads ``$XDG_CONFIG_DIRS/mise``, so a folder there stays writable."""
    search = tmp_path / "desktop-config"
    targets = _targets(tmp_path, {"XDG_CONFIG_DIRS": str(search)})
    assert os.path.join(str(search), "systemd") in targets
    assert os.path.join(str(search), "mise") not in targets


def test_the_seatbelt_backend_gets_no_mise_folder(tmp_path):
    """macOS: no run-later folder at all, mise's included (a stated limit)."""
    targets = sandbox_run_later.run_later_targets(str(tmp_path), namespace=False, env={})
    assert not any("mise" in target for target in targets)

"""What a refused Session Manager plugin's message lists, and which steps it gives.

The ownership check stops at the first file or folder it refuses. These pin that
the refusal carries every refused component, that the install tree's ownership
command is offered only when it alone clears the refusal, and which step each
kind of refused component gets.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path

import pytest
from provider_ownership_helpers import owned_by_another_account

from kiro_crew import github_runner
from kiro_crew.cloud import ssm
from kiro_crew.cloud.refused_components import RefusedComponent, refused_components
from kiro_crew.deploy import engine

_POSIX_OWNERSHIP = pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
_POSIX_PATHS = pytest.mark.skipif(os.name == "nt", reason="the steps are read from POSIX paths")


def _aws_package_tree(monkeypatch, tmp_path) -> tuple[Path, Path]:
    """AWS's package layout under *tmp_path*, as the tree the remedy targets."""
    prefix = tmp_path / "sessionmanagerplugin"
    (prefix / "bin").mkdir(parents=True)
    binary = prefix / "bin" / "session-manager-plugin"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_PREFIX", str(prefix))
    monkeypatch.setattr(ssm.platform, "system", lambda: "Darwin")
    # The relaxed policy, whatever KIROCREW_PROVIDER_BIN_STRICT says on this host.
    monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: False)
    monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
    return prefix, binary


def _linked_from(monkeypatch, tmp_path, binary: Path, name: str) -> Path:
    """A folder holding a link to *binary*, as the only folder the resolver looks in."""
    link_dir = tmp_path / name
    link_dir.mkdir()
    (link_dir / "session-manager-plugin").symlink_to(binary)
    empty_bin = tmp_path / "emptybin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(link_dir),))
    monkeypatch.setattr(engine, "_REFUSED_AWS_BIN_DIRS", set())
    return link_dir


@_POSIX_OWNERSHIP
def test_a_refusal_lists_every_refused_file_and_folder(monkeypatch, tmp_path):
    """The check stops at the first refused component; the refusal carries them
    all, each with the check's own reason, so no fix leaves one behind."""
    prefix, binary = _aws_package_tree(monkeypatch, tmp_path)
    _linked_from(monkeypatch, tmp_path, binary, "usr-local-bin")
    uid = owned_by_another_account(monkeypatch, prefix)

    refusal = ssm.session_manager_plugin_refusal()

    assert refusal is not None
    real = Path(os.path.realpath(binary))
    assert {(c.path, c.is_file) for c in refusal.components} == {
        (str(real), True),
        (str(real.parent), False),
        (str(real.parent.parent), False),
    }
    assert {ssm._classify_refusal(c.reason) for c in refusal.components} == {("other_owner", uid)}


@_POSIX_OWNERSHIP
def test_no_chown_remedy_when_a_folder_outside_the_tree_is_refused_too(monkeypatch, tmp_path):
    """Making the tree root-owned leaves the folder that holds the link refused,
    so the command alone would not let the plugin run."""
    prefix, binary = _aws_package_tree(monkeypatch, tmp_path)
    link_dir = _linked_from(monkeypatch, tmp_path, binary, "brew")
    uid = owned_by_another_account(monkeypatch, prefix)
    owned_by_another_account(monkeypatch, link_dir, uid=501)

    reason = f"executable is owned by another user (uid {uid})"
    assert ssm._plugin_ownership_remedy(str(link_dir / "session-manager-plugin"), reason) == ""


@_POSIX_OWNERSHIP
def test_no_chown_remedy_when_the_file_is_also_writable_by_every_account(monkeypatch, tmp_path):
    """The check reads the owner first and stops, so a file another account owns
    hides its own write bit. A new owner alone would leave it refused."""
    prefix, binary = _aws_package_tree(monkeypatch, tmp_path)
    binary.chmod(0o757)
    uid = owned_by_another_account(monkeypatch, prefix)

    refused = refused_components(str(binary))

    assert [c.reason for c in refused if c.is_file] == [
        f"executable is owned by another user (uid {uid})",
        "executable is world-writable",
    ]
    reason = f"executable is owned by another user (uid {uid})"
    assert ssm._plugin_ownership_remedy(str(binary), reason) == ""


@_POSIX_OWNERSHIP
def test_a_refused_folder_inside_a_trusted_tree_is_named_itself(monkeypatch, tmp_path):
    """With the tree's own folder trusted, the message names the folder that is
    refused, not the tree."""
    prefix, binary = _aws_package_tree(monkeypatch, tmp_path)
    uid = owned_by_another_account(monkeypatch, prefix / "bin")
    refusal = ssm.PluginRefusal(
        path=str(binary),
        reason=f"executable is owned by another user (uid {uid})",
        remedy_command="",
        code="other_owner",
        components=refused_components(str(binary)),
    )

    lines = ssm.plugin_refusal_lines(refusal)

    assert lines is not None
    why, _steps = lines
    refused_folder = os.path.realpath(prefix / "bin")
    assert refused_folder in why
    elsewhere = why.replace(refused_folder, "")
    assert str(prefix) not in elsewhere and os.path.realpath(prefix) not in elsewhere


@_POSIX_OWNERSHIP
def test_the_steps_cover_a_folder_outside_the_tree_and_the_tree(monkeypatch, tmp_path):
    """One step per kind of change: the outside folder, then the tree's command."""
    prefix, binary = _aws_package_tree(monkeypatch, tmp_path)
    link_dir = _linked_from(monkeypatch, tmp_path, binary, "usr-local-bin")
    monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_LINK_DIR", str(link_dir))
    owned_by_another_account(monkeypatch, prefix)
    owned_by_another_account(monkeypatch, link_dir, uid=501)

    refusal = ssm.session_manager_plugin_refusal()

    assert refusal is not None and refusal.remedy_command == ""
    lines = ssm.plugin_refusal_lines(refusal)
    assert lines is not None
    why, steps = lines
    assert os.path.realpath(link_dir) in why
    assert len(steps) == 2
    assert os.path.realpath(link_dir) in steps[0]
    assert f"sudo chown -R root:wheel {prefix}" in steps[1]
    # No fix command is offered, and a reinstall still rewrites the same refused tree.
    assert ssm.reinstall_cannot_clear_refusal() is True


@_POSIX_PATHS
def test_a_folder_off_the_way_to_aws_copy_is_left_to_its_owner():
    """A second account's Homebrew stays that account's: the one step is a copy
    from AWS, which the resolver finds in a later folder."""
    refusal = ssm.PluginRefusal(
        path="/opt/homebrew/bin/session-manager-plugin",
        reason="executable parent is owned by another user (uid 501)",
        remedy_command="",
        code="other_owner",
        components=(
            RefusedComponent(
                "/opt/homebrew/bin", "executable parent is owned by another user (uid 501)", False
            ),
        ),
    )

    lines = ssm.plugin_refusal_lines(refusal)

    assert lines is not None
    why, steps = lines
    assert "/opt/homebrew/bin" in why
    assert len(steps) == 1
    assert ssm._SESSION_MANAGER_PLUGIN_DOC_URL in steps[0]
    assert "/opt/homebrew/bin" not in steps[0]


@_POSIX_PATHS
def test_a_world_writable_folder_gets_the_command_that_removes_the_write():
    refusal = ssm.PluginRefusal(
        path="/usr/local/bin/session-manager-plugin",
        reason="executable parent is world-writable",
        remedy_command="",
        code="world_writable",
        components=(
            RefusedComponent("/usr/local/bin", "executable parent is world-writable", False),
        ),
    )

    lines = ssm.plugin_refusal_lines(refusal)

    assert lines is not None
    assert any("chmod o-w /usr/local/bin" in step for step in lines[1])


@_POSIX_PATHS
def test_a_path_in_the_chmod_command_is_quoted_for_a_shell(monkeypatch):
    """The command is copied into a shell, and the path is a name read from the disk."""
    monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_PREFIX", "/usr/local/sessionmanagerplugin")
    folder = "/usr/local/sessionmanagerplugin/a b;c"
    refusal = ssm.PluginRefusal(
        path=f"{folder}/session-manager-plugin",
        reason="executable parent is world-writable",
        remedy_command="",
        code="world_writable",
        components=(RefusedComponent(folder, "executable parent is world-writable", False),),
    )

    lines = ssm.plugin_refusal_lines(refusal)

    assert lines is not None
    assert any(f"chmod o-w {shlex.quote(folder)}`" in step for step in lines[1])


@pytest.mark.parametrize(
    "components",
    [
        (),
        (RefusedComponent("/p", "executable hierarchy is not accessible", True),),
    ],
)
def test_a_refusal_with_no_coded_component_keeps_the_reason_as_written(monkeypatch, components):
    """A root gateway, the strict policy and an unreadable path list no component
    the steps can name, so the message stays the check's own reason."""
    refusal = ssm.PluginRefusal(
        path="/p", reason="the check's words", remedy_command="", components=components
    )
    monkeypatch.setattr(ssm, "session_manager_plugin_refusal", lambda: refusal)

    assert ssm.plugin_refusal_lines(refusal) is None
    assert "the check's words" in ssm.session_manager_plugin_unavailable_message()

"""Two refused Session Manager plugin copies, and AWS's refused link (cloud/ssm.py)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew.cloud import ssm

#: Why the check refuses each copy in :func:`_two_refused_copies`.
_HOMEBREW_REASON = "executable is owned by another user (uid 1501)"
_AWS_COPY_REASON = "executable parent is owned by another user (uid 1501)"


def _two_refused_copies(monkeypatch, tmp_path) -> tuple[Path, Path]:
    """A refused copy in an earlier install dir (a second account's Homebrew) and
    AWS's link into its install tree in a later one, refused for a folder above
    it, which has no fix command: ``(homebrew copy, AWS link)``."""
    from kiro_crew import github_runner
    from kiro_crew.deploy import engine

    prefix = tmp_path / "sessionmanagerplugin"
    (prefix / "bin").mkdir(parents=True)
    binary = prefix / "bin" / "session-manager-plugin"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    local_bin = tmp_path / "local-bin"
    local_bin.mkdir()
    aws_link = local_bin / "session-manager-plugin"
    aws_link.symlink_to(binary)
    brew_bin = tmp_path / "brew-bin"
    brew_bin.mkdir()
    homebrew = brew_bin / "session-manager-plugin"
    homebrew.write_text("#!/bin/sh\n")
    homebrew.chmod(0o755)
    empty_bin = tmp_path / "emptybin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(brew_bin), str(local_bin)))
    monkeypatch.setattr(engine, "_REFUSED_AWS_BIN_DIRS", set())
    monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_PREFIX", str(prefix))
    # Not raising: the test must fail by its assertion on a tree that lacks the name.
    monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_LINK", str(aws_link), raising=False)
    reasons = {str(homebrew): _HOMEBREW_REASON, str(aws_link): _AWS_COPY_REASON}

    def _refuse(candidate):
        raise ValueError(reasons[candidate])

    monkeypatch.setattr(github_runner, "validate_provider_executable", _refuse)
    return homebrew, aws_link


class TestRefusedCopies:
    @pytest.mark.skipif(os.name == "nt", reason="POSIX install dirs")
    def test_with_two_refused_copies_aws_s_copy_is_reported_and_the_other_named(
        self, monkeypatch, tmp_path
    ):
        """AWS's link is the one an install writes again and the steps repair; the
        Homebrew copy before it is named too."""
        homebrew, aws_link = _two_refused_copies(monkeypatch, tmp_path)

        refusal = ssm.session_manager_plugin_refusal()
        assert refusal is not None
        assert (refusal.path, refusal.reason) == (str(aws_link), _AWS_COPY_REASON)
        assert refusal.other_copies == ((str(homebrew), _HOMEBREW_REASON),)
        assert (
            f"The check also refuses: {homebrew}: {_HOMEBREW_REASON}."
            in ssm.session_manager_plugin_unavailable_message()
        )

    @pytest.mark.skipif(os.name == "nt", reason="POSIX install dirs")
    @pytest.mark.parametrize("alone", [False, True], ids=["two-copies", "aws-link-alone"])
    def test_no_install_lands_behind_aws_s_refused_link(self, monkeypatch, tmp_path, alone):
        """An install puts AWS's link back in the same refused folder, with or without
        another refused copy before it."""
        homebrew, _aws_link = _two_refused_copies(monkeypatch, tmp_path)
        if alone:
            homebrew.unlink()

        def _no_install(*_a, **_k):
            raise AssertionError("an install over AWS's refused link cannot clear it")

        monkeypatch.setattr(ssm, "_session_manager_plugin_install_plan", _no_install)

        assert ssm.reinstall_cannot_clear_refusal() is True
        assert ssm.install_session_manager_plugin().ok is False

    @pytest.mark.skipif(os.name == "nt", reason="POSIX install dirs")
    def test_a_refused_link_into_aws_s_tree_from_another_dir_still_installs(
        self, monkeypatch, tmp_path
    ):
        """A Homebrew cask's link into AWS's tree is not the link an install writes."""
        homebrew, aws_link = _two_refused_copies(monkeypatch, tmp_path)
        homebrew.unlink()
        homebrew.symlink_to(aws_link.resolve())
        aws_link.unlink()
        planned: list = []

        def _plan(tmpdir):
            planned.append(tmpdir)
            return None

        monkeypatch.setattr(ssm, "_session_manager_plugin_install_plan", _plan)

        assert ssm.reinstall_cannot_clear_refusal() is False
        ssm.install_session_manager_plugin()
        assert planned

    @pytest.mark.skipif(os.name == "nt", reason="POSIX install dirs")
    def test_after_an_install_left_aws_s_link_refused_no_install_is_offered_again(
        self, monkeypatch, tmp_path
    ):
        """No second install command: the same install would not clear the link."""
        _homebrew, link = _two_refused_copies(monkeypatch, tmp_path)
        refusal = ssm.PluginRefusal(path=str(link), reason=_AWS_COPY_REASON, remedy_command="")
        monkeypatch.setattr(ssm, "session_manager_plugin_refusal", lambda: refusal)
        monkeypatch.setattr(ssm, "session_manager_plugin_install_command", lambda: "brew install x")

        assert ssm.session_manager_plugin_next_step("kirocrew cloud connect") == [
            "Clear the plugin's refusal, then rerun `kirocrew cloud connect`."
        ]

"""A workspace ``cli.json`` comes back the way it was in everything but its content.

``workspace_cli_publish.publish`` is the replacement the overlay writers and native
skill projection use. It leaves a file saved after the read, one whose owner or group
it would lose, and one the credential gate refuses as it is.
"""

from __future__ import annotations

import errno
import json
import os
import stat
from pathlib import Path

import native_skill_projection_helpers
import pytest

from conftest import requires_symlinks
from kiro_crew import workspace_cli_publish as publish_mod
from kiro_crew.acp import skill_projection as projection
from kiro_crew.atomic_write import atomic_write, replace_with_retry
from kiro_crew.providers import acp_cli_overlay
from kiro_crew.providers.acp_cli_overlay import (
    _clear_cli_overlay_effort,
    _OverlayUnmergeable,
    _read_cli_overlay,
    _write_cli_overlay,
    _write_tool_search_overlay,
)

# The shared projection fixtures, bound here by name so pytest registers them.
_no_eager_prune = native_skill_projection_helpers._no_eager_prune
_end_projections_before_tmp_path_goes = (
    native_skill_projection_helpers._end_projections_before_tmp_path_goes
)
native_tree = native_skill_projection_helpers.native_tree

MODEL = "test-model"

#: The overlay's two writers, each called with the work dir.
WRITERS = {
    "tool-search": lambda work_dir: _write_tool_search_overlay(work_dir, True),
    "effort": lambda work_dir: _write_cli_overlay(work_dir, MODEL, "max"),
}


def _cli_json(work_dir: Path, text: str | None = None) -> Path:
    path = work_dir / ".kiro" / "settings" / "cli.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if text is not None:
        path.write_text(text, encoding="utf-8")
    return path


class TestASaveAfterTheReadIsNotOverwritten:
    def test_the_publisher_refuses_a_file_saved_after_its_snapshot(self, tmp_path):
        path = _cli_json(tmp_path, '{"a": 1}')
        expected = publish_mod.snapshot(path)
        path.write_text('{"a": 2, "saved": "by the editor"}', encoding="utf-8")

        with pytest.raises(publish_mod.CliJsonChanged):
            publish_mod.publish(path, '{"x": 1}', expected=expected)
        assert path.read_text(encoding="utf-8") == '{"a": 2, "saved": "by the editor"}'

    def test_the_publisher_refuses_a_file_created_after_it_was_read_as_absent(self, tmp_path):
        path = _cli_json(tmp_path)
        assert publish_mod.snapshot(path) is None
        path.write_text('{"mine": true}', encoding="utf-8")

        with pytest.raises(publish_mod.CliJsonChanged):
            publish_mod.publish(path, '{"x": 1}', expected=None)
        assert path.read_text(encoding="utf-8") == '{"mine": true}'

    def test_the_publisher_does_not_recreate_a_file_removed_after_the_read(self, tmp_path):
        path = _cli_json(tmp_path, '{"a": 1}')
        expected = publish_mod.snapshot(path)
        path.unlink()

        with pytest.raises(publish_mod.CliJsonChanged):
            publish_mod.publish(path, '{"x": 1}', expected=expected)
        assert not path.exists()

    @pytest.mark.parametrize("write", list(WRITERS.values()), ids=list(WRITERS))
    def test_a_writer_leaves_a_save_it_did_not_see(self, tmp_path, monkeypatch, write):
        """One snapshot, one read, one publish: the save stays, and the write does not land."""
        path = _cli_json(tmp_path, json.dumps({"keep": "me"}))
        saved = json.dumps({"keep": "me", "saved": "by the editor"})
        real = acp_cli_overlay._load_for_merge
        reads: list[int] = []

        def read_then_editor_saves(cli_json):
            document = real(cli_json)
            cli_json.write_text(saved, encoding="utf-8")
            reads.append(1)
            return document

        monkeypatch.setattr(acp_cli_overlay, "_load_for_merge", read_then_editor_saves)
        with pytest.raises(publish_mod.CliJsonChanged):
            write(tmp_path)

        assert reads == [1]
        assert path.read_text(encoding="utf-8") == saved

    def test_a_clear_over_a_save_it_did_not_see_answers_false(self, tmp_path):
        """The level may still be on disk, so the clear does not report it gone."""
        _write_cli_overlay(tmp_path, MODEL, "max")
        path = _cli_json(tmp_path)
        real = acp_cli_overlay._load_cli_json

        def read_then_editor_saves(cli_json):
            document = real(cli_json)
            cli_json.write_text(json.dumps(dict(document, saved="by the editor")), "utf-8")
            return document

        # Scoped, so the reads below see the real reader and the autouse patches stay.
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(acp_cli_overlay, "_load_cli_json", read_then_editor_saves)
            assert _clear_cli_overlay_effort(tmp_path, MODEL) is False

        assert json.loads(path.read_text(encoding="utf-8"))["saved"] == "by the editor"
        assert _read_cli_overlay(tmp_path) == {MODEL: "max"}


def _saving_during_staging(save):
    """An ``atomic_write`` whose staged-file callback first lets an editor *save*."""

    def write(target, text, **kwargs):
        check = kwargs["on_staged"]

        def staged(fd):
            save()
            check(fd)

        return atomic_write(target, text, **dict(kwargs, on_staged=staged))

    return write


class TestASaveWhileTheReplacementIsStagedIsNotOverwritten:
    """The last look at the file is taken once the replacement is staged, before the rename."""

    def _replace_save(self, path: Path, text: str) -> None:
        sibling = path.with_name("editor-save.tmp")
        sibling.write_text(text, encoding="utf-8")
        replace_with_retry(sibling, path)

    @pytest.mark.parametrize("how", ["in-place", "replace"])
    def test_a_save_of_the_read_file_is_kept(self, tmp_path, how):
        path = _cli_json(tmp_path, '{"a": 1}')
        expected = publish_mod.snapshot(path)
        saved = '{"a": 1, "saved": "by the editor"}'

        def save():
            if how == "in-place":
                path.write_text(saved, encoding="utf-8")
            else:
                self._replace_save(path, saved)

        with pytest.raises(publish_mod.CliJsonChanged):
            publish_mod.publish(
                path, '{"x": 1}', expected=expected, write=_saving_during_staging(save)
            )
        assert path.read_text(encoding="utf-8") == saved
        assert [p.name for p in path.parent.iterdir()] == ["cli.json"]

    def test_a_file_created_where_none_was_is_kept(self, tmp_path):
        path = _cli_json(tmp_path)
        assert publish_mod.snapshot(path) is None

        def save():
            path.write_text('{"mine": true}', encoding="utf-8")

        with pytest.raises(publish_mod.CliJsonChanged):
            publish_mod.publish(path, '{"x": 1}', expected=None, write=_saving_during_staging(save))
        assert path.read_text(encoding="utf-8") == '{"mine": true}'

    def test_an_unchanged_file_is_still_replaced(self, tmp_path):
        path = _cli_json(tmp_path, '{"a": 1}')
        expected = publish_mod.snapshot(path)
        publish_mod.publish(
            path, '{"x": 1}', expected=expected, write=_saving_during_staging(lambda: None)
        )
        assert path.read_text(encoding="utf-8") == '{"x": 1}'


@pytest.mark.skipif(os.name == "nt", reason="the POSIX home layout")
class TestAFileTheCredentialGateRefusesIsNeitherReadNorReplaced:
    """A ``cli.json`` that resolves into ``~/.aws`` is never read, as projection's read is not."""

    #: JSON that names a level, so a read that happened would show in the overlay.
    SECRET = json.dumps({"chat.modelDefaults": {MODEL: {"reasoning": {"effort": "high"}}}})

    @pytest.fixture
    def aws(self, tmp_path, monkeypatch) -> Path:
        home = tmp_path / "home"
        (home / ".aws").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(home))
        (home / ".aws" / "credentials").write_text(self.SECRET, encoding="utf-8")
        (home / ".aws" / "cli.json").write_text(self.SECRET, encoding="utf-8")
        return home / ".aws"

    def test_a_link_to_a_credential_file(self, tmp_path, aws):
        project = tmp_path / "project"
        path = _cli_json(project)
        path.symlink_to(aws / "credentials")

        with pytest.raises(publish_mod.CliJsonRefused):
            publish_mod.read_settings(path, 1024)
        for write in WRITERS.values():
            with pytest.raises(_OverlayUnmergeable):
                write(project)
        assert _read_cli_overlay(project) == {}
        assert _clear_cli_overlay_effort(project, MODEL) is False
        assert (aws / "credentials").read_text(encoding="utf-8") == self.SECRET

    def test_a_settings_folder_linked_into_the_credential_folder(self, tmp_path, aws):
        project = tmp_path / "project"
        (project / ".kiro").mkdir(parents=True)
        (project / ".kiro" / "settings").symlink_to(aws, target_is_directory=True)
        path = project / ".kiro" / "settings" / "cli.json"

        expected = publish_mod.snapshot(path)
        assert expected is not None and expected[5] == ""
        with pytest.raises(publish_mod.CliJsonRefused):
            publish_mod.publish(path, '{"x": 1}', expected=expected)
        assert (aws / "cli.json").read_text(encoding="utf-8") == self.SECRET


def test_a_file_with_a_reparse_tag_that_names_no_other_file_is_read(tmp_path, monkeypatch):
    """A OneDrive placeholder or deduplicated ``cli.json`` on Windows reads as the file it is."""
    real = publish_mod.platform_compat.open_file_no_reparse

    def windows_cloud_file(path, **kwargs):
        # What Windows answers for a cloud-tagged file unless only links are refused.
        if not kwargs.get("links_only"):
            raise OSError(errno.ELOOP, "a reparse point", path)
        return real(path, **kwargs)

    monkeypatch.setattr(publish_mod.platform_compat, "open_file_no_reparse", windows_cloud_file)
    _cli_json(tmp_path, json.dumps({"keep": "me"}))

    _write_cli_overlay(tmp_path, MODEL, "max")
    assert _read_cli_overlay(tmp_path) == {MODEL: "max"}
    assert _clear_cli_overlay_effort(tmp_path, MODEL) is True


class TestAMergeThatChangesNothingWritesNothing:
    @pytest.mark.parametrize("write", list(WRITERS.values()), ids=list(WRITERS))
    def test_a_file_that_holds_the_values_is_left_byte_for_byte(self, tmp_path, write):
        """A tracked ``cli.json`` with a final newline stays clean in ``git status``."""
        write(tmp_path)
        path = _cli_json(tmp_path)
        path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        before = path.read_bytes()
        inode = path.stat().st_ino

        write(tmp_path)

        assert path.read_bytes() == before
        assert path.stat().st_ino == inode

    def test_a_value_of_another_type_is_still_written(self, tmp_path):
        """``1`` is not ``true`` to kiro-cli, so a merge that sets ``True`` over it writes."""
        path = _cli_json(tmp_path, json.dumps({"toolSearch.enabled": 1}))
        _write_tool_search_overlay(tmp_path, True)
        assert json.loads(path.read_text(encoding="utf-8"))["toolSearch.enabled"] is True


@pytest.mark.skipif(os.name == "nt", reason="POSIX owners and groups")
class TestTheOwnerAndGroupAreKept:
    def test_a_file_in_another_of_this_users_groups(self, tmp_path):
        """Left as it is in a plain folder; replaced with its group kept in a setgid one."""
        path = _cli_json(tmp_path, json.dumps({"keep": "me"}))
        group = None
        for other in sorted({g for g in os.getgroups() if g != os.getegid()}):
            try:
                # A group unmapped in this user namespace (the overflow id) refuses.
                os.chown(path, -1, other)
            except OSError:
                continue
            group = other
            break
        if group is None:
            pytest.skip("this user can set no group but its own here")
        before = path.read_bytes()

        folder = path.parent
        if folder.stat().st_gid != group:
            with pytest.raises(_OverlayUnmergeable):
                _write_tool_search_overlay(tmp_path, True)
            assert path.read_bytes() == before

        os.chown(folder, -1, group)
        folder.chmod(folder.stat().st_mode | stat.S_ISGID)
        _write_tool_search_overlay(tmp_path, True)
        assert path.stat().st_gid == group
        assert json.loads(path.read_text(encoding="utf-8"))["keep"] == "me"

    def test_a_staged_replacement_with_another_group_is_undone(self, tmp_path):
        """The check on the staged file, made before the rename."""
        path = _cli_json(tmp_path, "{}")
        held = os.stat(path)
        other = os.stat_result((*held[:5], held.st_gid + 1, *held[6:10]))
        fd = os.open(path, os.O_RDONLY)
        try:
            with pytest.raises(publish_mod.CliJsonNotReplaceable):
                publish_mod._check_staged_ownership(path, other, fd)
            publish_mod._check_staged_ownership(path, held, fd)
        finally:
            os.close(fd)


@requires_symlinks
def test_projection_leaves_a_linked_cli_json_and_uses_the_authored_agents(native_tree):
    _home, agents, project = native_tree
    (agents / "custom.json").write_text('{"name":"custom"}', encoding="utf-8")
    target = project.parent / "dotfiles-cli.json"
    target.write_text('{"keep": "me"}', encoding="utf-8")
    path = _cli_json(project)
    path.symlink_to(target)

    assert projection.prepare_native_skill_projection(project) is None
    assert path.is_symlink()
    assert target.read_text(encoding="utf-8") == '{"keep": "me"}'


def test_projection_does_not_overwrite_a_save_made_after_its_read(native_tree, monkeypatch):
    _home, agents, project = native_tree
    (agents / "custom.json").write_text('{"name":"custom"}', encoding="utf-8")
    path = _cli_json(project, '{"keep": "me"}')
    real = projection._settings

    def read_then_editor_saves(settings_path, **kwargs):
        document = real(settings_path, **kwargs)
        if settings_path == path:
            path.write_text('{"keep": "me", "saved": "by the editor"}', encoding="utf-8")
        return document

    monkeypatch.setattr(projection, "_settings", read_then_editor_saves)
    assert projection.prepare_native_skill_projection(project) is None
    assert path.read_text(encoding="utf-8") == '{"keep": "me", "saved": "by the editor"}'

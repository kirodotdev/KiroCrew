"""The one reader both skill installers use for an installed copy's opt-out.

``skills_builtin_sync._dest_opted_out_of_injection`` answers whether the user turned
the Context-budget switch off (``inject_on_trigger: false``) on an installed copy,
for the builtin sync and for the deploy layer's startup installer alike. It reads
``SKILL.md`` itself and nothing that file links to, and decodes it as the skills
loader does.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew import skills_builtin_sync as sync_mod
from kiro_crew.skills_builtin_sync import _dest_opted_out_of_injection

_OPTED_OUT = "---\nname: s\ndescription: d\ninject_on_trigger: false\n---\nbody\n"
_DEFAULT = "---\nname: s\ndescription: d\n---\nbody\n"


@pytest.fixture()
def copy_dir(tmp_path: Path) -> Path:
    path = tmp_path / "skills" / "s"
    path.mkdir(parents=True)
    return path


def test_an_opted_out_copy_reads_as_off(copy_dir: Path) -> None:
    (copy_dir / "SKILL.md").write_bytes(_OPTED_OUT.encode("utf-8"))

    assert _dest_opted_out_of_injection(copy_dir) is True


def test_a_default_copy_reads_as_on(copy_dir: Path) -> None:
    (copy_dir / "SKILL.md").write_bytes(_DEFAULT.encode("utf-8"))

    assert _dest_opted_out_of_injection(copy_dir) is False


def test_a_copy_with_no_skill_md_reads_as_on(copy_dir: Path) -> None:
    assert _dest_opted_out_of_injection(copy_dir) is False


@pytest.mark.parametrize(
    "raw",
    [
        b"\xef\xbb\xbf" + _OPTED_OUT.encode("utf-8"),
        _OPTED_OUT.replace("\n", "\r\n").encode("utf-8"),
        b"\xef\xbb\xbf" + _OPTED_OUT.replace("\n", "\r\n").encode("utf-8"),
    ],
    ids=["bom", "crlf", "bom-crlf"],
)
def test_the_file_is_decoded_as_the_loader_decodes_it(copy_dir: Path, raw: bytes) -> None:
    (copy_dir / "SKILL.md").write_bytes(raw)

    assert _dest_opted_out_of_injection(copy_dir) is True


@requires_symlinks
def test_a_link_to_a_draft_beside_it_is_not_followed(copy_dir: Path) -> None:
    (copy_dir / "draft.md").write_bytes(_OPTED_OUT.encode("utf-8"))
    (copy_dir / "SKILL.md").symlink_to("draft.md")

    assert _dest_opted_out_of_injection(copy_dir) is False


@requires_symlinks
def test_a_link_out_of_the_copy_is_not_followed(copy_dir: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_bytes(_OPTED_OUT.encode("utf-8"))
    (copy_dir / "SKILL.md").symlink_to(outside)

    assert _dest_opted_out_of_injection(copy_dir) is False


def test_a_skill_md_that_is_a_directory_reads_as_on(copy_dir: Path) -> None:
    (copy_dir / "SKILL.md").mkdir()

    assert _dest_opted_out_of_injection(copy_dir) is False


def test_a_case_variant_of_the_path_reads_the_same(copy_dir: Path, tmp_path: Path) -> None:
    (copy_dir / "SKILL.md").write_bytes(_OPTED_OUT.encode("utf-8"))
    variant = tmp_path / "SKILLS" / "S"
    if not variant.is_dir():
        pytest.skip("this volume tells letter case apart")

    # The reader compares inodes, so the spelling of the path does not matter.
    assert _dest_opted_out_of_injection(variant) is True


def test_the_read_is_pinned_to_the_inode_the_name_held(
    copy_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (copy_dir / "SKILL.md").write_bytes(_OPTED_OUT.encode("utf-8"))
    (copy_dir / "draft.md").write_bytes(_OPTED_OUT.encode("utf-8"))
    real_read = sync_mod.safe_read_file_bytes_with_identity

    def swap_the_name_then_read(raw, allowed, **kwargs):
        # The name is checked; another file takes it before the read opens it.
        os.replace(copy_dir / "draft.md", copy_dir / "SKILL.md")
        return real_read(raw, allowed, **kwargs)

    monkeypatch.setattr(sync_mod, "safe_read_file_bytes_with_identity", swap_the_name_then_read)

    # Both files opt out, so only the inode check can answer False here.
    assert _dest_opted_out_of_injection(copy_dir) is False


def test_a_hardlinked_skill_md_is_refused(copy_dir: Path, tmp_path: Path) -> None:
    other = tmp_path / "other.md"
    other.write_bytes(_OPTED_OUT.encode("utf-8"))
    try:
        os.link(other, copy_dir / "SKILL.md")
    except OSError:
        pytest.skip("this filesystem cannot create a hardlink")

    assert _dest_opted_out_of_injection(copy_dir) is False

"""A shipped skill the user deletes stays deleted across gateway starts.

The builtin sync reinstalls every packaged skill whose directory is missing.
``SkillsLoader.delete_skill`` records a deleted shipped skill in
``.uninstalled-builtins.json`` and both startup installers skip recorded names.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import skills as skills_mod
from kiro_crew import skills_uninstalled
from kiro_crew.skills import SkillsLoader, _ensure_builtin_skills


def _make_skill(root: Path, name: str, body: str) -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {body}\n---\n{body}\n", encoding="utf-8"
    )
    return skill_dir


@pytest.fixture()
def builtin_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake packaged-builtin root, also answering as the packaged-name set."""
    root = tmp_path / "packaged-builtins"
    root.mkdir()
    _make_skill(root, "shipped-a", "shipped A")
    _make_skill(root, "shipped-b", "shipped B")
    monkeypatch.setattr(skills_mod, "_BUILTIN_SKILLS_DIR", root)
    monkeypatch.setattr(skills_mod, "_project_skills_dir", lambda: None)
    monkeypatch.setattr(
        skills_mod, "_packaged_skill_names", lambda: frozenset({"shipped-a", "shipped-b"})
    )
    return root


@pytest.fixture()
def base(tmp_path: Path) -> Path:
    dest = tmp_path / "skills"
    dest.mkdir()
    return dest


def _loader(base: Path) -> SkillsLoader:
    """A loader over *base* after one explicit sync, as a gateway start leaves it."""
    _ensure_builtin_skills(base)
    return SkillsLoader(skills_path=base, install_builtins=False)


def test_a_deleted_shipped_skill_is_not_reinstalled_by_the_next_sync(
    builtin_root: Path, base: Path
) -> None:
    loader = _loader(base)
    assert loader.delete_skill("shipped-a")

    _ensure_builtin_skills(base)

    assert not (base / "shipped-a").exists()
    assert (base / "shipped-b" / "SKILL.md").is_file()


def test_deleting_a_user_skill_leaves_no_record(builtin_root: Path, base: Path) -> None:
    loader = _loader(base)
    _make_skill(base, "mine", "my own")

    assert loader.delete_skill("mine")

    assert not (base / skills_uninstalled.UNINSTALLED_RECORD).exists()


def test_a_failed_delete_records_nothing(
    builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loader = _loader(base)
    monkeypatch.setattr(skills_mod, "rmtree_force", lambda *_a, **_k: False)

    with pytest.raises(OSError):
        loader.delete_skill("shipped-a")

    assert skills_uninstalled.read_uninstalled(base) == frozenset()


@pytest.mark.parametrize(
    "content", [b"not json", b'{"a": 1}', b'[1, "", null]', '["shipped-a"]'.encode("utf-16")]
)
def test_a_damaged_record_fails_open_to_the_shipped_default(
    builtin_root: Path, base: Path, content: bytes
) -> None:
    (base / skills_uninstalled.UNINSTALLED_RECORD).write_bytes(content)

    _ensure_builtin_skills(base)

    assert (base / "shipped-a" / "SKILL.md").is_file()
    assert (base / "shipped-b" / "SKILL.md").is_file()


def test_the_record_is_not_discovered_as_a_skill(builtin_root: Path, base: Path) -> None:
    loader = _loader(base)
    loader.delete_skill("shipped-a")

    names = {s["name"] for s in loader.list_skills()}

    assert "shipped-a" not in names
    assert not any(n.startswith(".uninstalled") for n in names)


def test_deploy_skill_install_honors_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import deploy

    src = tmp_path / "deploy-src"
    _make_skill(src, "deploy-x", "deploy X")
    _make_skill(src, "deploy-y", "deploy Y")
    home = tmp_path / "home"
    (home / "skills").mkdir(parents=True)
    monkeypatch.setattr(deploy, "_SKILLS_DIR", src)
    monkeypatch.setattr(deploy, "config_dir", lambda: home)
    skills_uninstalled.mark_uninstalled(home / "skills", "deploy-x")

    deploy._register_core_skills()

    assert not (home / "skills" / "deploy-x").exists()
    assert (home / "skills" / "deploy-y" / "SKILL.md").is_file()

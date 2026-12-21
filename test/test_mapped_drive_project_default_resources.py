"""A mapped-drive project's default-resources setting is read in the drive letter's spelling.

On Windows a project picked on a mapped network drive is stored as the share the
drive is linked to, and the file gate refuses that spelling. Whether a chat that is
not a crew member's counts the project's steering as loaded by kiro-cli, the note
Kiro Agent (KAS) shows about the setting, and the default skill trees a project
agent's session lists all read the project's ``.kiro/settings/cli.json`` through one
reader, which hands the gate that file in the drive letter's spelling. A share no
drive letter is linked to is read as sent, so it is refused and the setting stays
absent, as before. The settings read the projection writer makes before it writes
that file is not that reader: it still refuses the share spelling.

Modelled on POSIX with real folders: ``share`` stands for the share, ``drive`` is a
directory link to it (a junction on Windows), so the drive spelling resolves to the
share spelling as a mapped drive does on Windows. The chat folder module sees a
Windows ``os`` stand-in and a drive table naming that link, and the settings read is
a stand-in that refuses a share spelling and reads any other path.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew.acp.skill_projection as projection
import kiro_crew.dashboard.chat_folders as cf
from kiro_crew import agent_discovery, context
from kiro_crew.acp import kas_skill_scope, kas_steering
from kiro_crew.agent_sdk.provider_identity import PROVIDER_ACP
from kiro_crew.testing.links import make_dir_link


@pytest.fixture
def drive(monkeypatch, tmp_path) -> SimpleNamespace:
    """``drive`` is linked to ``share``; ``other`` is a share no drive is linked to.

    The project on each share turns kiro-cli's default resources off.
    """
    root = tmp_path.resolve()
    share, other, linked, home = root / "share", root / "other", root / "drive", root / "kiro"
    (home / "skills").mkdir(parents=True)
    for top in (share, other):
        (top / "proj" / ".kiro" / "settings").mkdir(parents=True)
        opt_out = '{"chat.disableInheritingDefaultResources": true}'
        (top / "proj" / ".kiro" / "settings" / "cli.json").write_text(opt_out, encoding="utf-8")
    make_dir_link(linked, share)
    shares = (str(share), str(other))

    def is_share(raw: str) -> bool:
        return any(raw == top or raw.startswith(top + os.sep) for top in shares)

    def spelled(raw: str) -> str | None:
        top = str(share)
        return str(linked) + raw[len(top) :] if raw == top or raw.startswith(top + os.sep) else None

    def read(raw: str) -> bytes | None:
        return None if is_share(raw) else Path(os.path.realpath(raw)).read_bytes()

    monkeypatch.setattr(cf, "os", SimpleNamespace(name="nt", path=os.path))
    monkeypatch.setattr(cf, "is_unc_shape", is_share)
    monkeypatch.setattr(cf, "unc_probe_allowed", lambda raw: False)
    monkeypatch.setattr(cf, "_drive_spelling", spelled)
    monkeypatch.setattr(projection, "safe_read_file_bytes", read)
    monkeypatch.setattr(projection, "_settings_read_sleep", lambda _pause: None)
    monkeypatch.setattr(projection, "kiro_home", lambda: home)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: root / "elsewhere"))
    return SimpleNamespace(project=str(share / "proj"), unmapped=str(other / "proj"), home=home)


def test_a_non_member_chat_reads_the_projects_steering_setting(drive):
    def delivered(project: str) -> bool:
        return context._project_steering_delivered(PROVIDER_ACP, False, project, agent="custom")

    assert delivered(drive.project) is False
    assert delivered(drive.unmapped) is True


def test_the_kas_note_reads_the_projects_setting(drive):
    shown = Path(drive.project) / ".kiro" / "settings" / "cli.json"

    assert f" is on in {shown}, " in kas_steering.inheritance_off_notice(drive.project)
    assert kas_steering.inheritance_off_notice(drive.unmapped) == ""


def test_a_project_agents_default_skill_trees_follow_the_projects_setting(drive):
    def trees(project: str) -> list[str]:
        return agent_discovery.inherited_skill_globs(project, kiro_home_dir=drive.home)

    def kas_default(project: str) -> bool:
        return kas_skill_scope._inherits_default_trees("custom", {"tools": ["read"]}, [], project)

    assert trees(drive.project) == []
    assert kas_default(drive.project) is False
    assert trees(drive.unmapped) == [str(drive.home / "skills" / "*" / "SKILL.md")]
    assert kas_default(drive.unmapped) is True


def test_the_read_before_a_settings_write_still_refuses_the_share_spelling(drive):
    with pytest.raises(ValueError, match="Cannot read Kiro settings"):
        projection._settings(Path(drive.project) / ".kiro" / "settings" / "cli.json")

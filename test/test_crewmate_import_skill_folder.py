"""The folder of a carried skill is made through the helper that also names the user.

On Windows a bare ``mkdir(mode=0o700)`` gives a list with no entry for the user, so a
skill folder an elevated gateway wrote was closed to the user's normal programs.
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from pathlib import Path

from kiro_crew import crewmate_stage, platform_compat
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.config.sections_session import WorkspaceConfig
from kiro_crew.dashboard.handlers import crewmate_import_files as files_route

_ENTRIES = {
    "crewmate.json": json.dumps(
        {
            "format": "kirocrew.crewmate",
            "formatVersion": 1,
            "name": "Release Captain",
            "description": "Watches release branches.",
            "sender": {"label": "Ana"},
            "skills": [{"name": "notes", "source": "bundled"}],
        }
    ),
    "agent.json": "{}",
    "rules.json": json.dumps({"rules": "Never push to main."}),
    "goals.json": json.dumps({"longTerm": "Ship clean releases"}),
    "crons.json": json.dumps(
        [{"name": "weekly", "message": "Check the release branch", "cron_expr": "0 9 * * 1"}]
    ),
    "skills/notes/SKILL.md": "# notes\nKeep release notes short.",
}


def _bundle() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in _ENTRIES.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_a_carried_skill_folder_is_made_naming_the_user(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    cfg = KiroCrewConfig.load()
    cfg.workspaces["ws"] = WorkspaceConfig(dir=str(workspace))
    agent = KiroCrewAgentConfig(workspace="ws")
    # Only the Bot lookup is stood in; the skills root, the folder and the files are the route's.
    monkeypatch.setattr(files_route, "_member", lambda slug, member: (member, agent, cfg))
    made: list[Path] = []

    def record(path):
        made.append(Path(path))
        os.mkdir(path, 0o700)

    monkeypatch.setattr(platform_compat, "mkdir_with_user_entry", record, raising=False)
    files_route._write_files("m1", "mate", crewmate_stage.stage(_bundle()))

    skill = workspace / ".kiro" / "skills" / "notes"
    assert made == [skill]
    assert (skill / "SKILL.md").read_text(encoding="utf-8") == _ENTRIES["skills/notes/SKILL.md"]

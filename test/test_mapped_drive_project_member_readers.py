"""The member and project-file readers judge a mapped drive's share spelling as that drive's path.

On Windows a project picked on a mapped network drive is stored as the share the
drive is linked to, and the file gate refuses that spelling. The project context a
crew member's chat receives (with whether the project keeps kiro-cli's default
resources), a project agent's prompt file, the project hook review and the ``@``
imports of the project's Claude Code memory files each hand such a path to their
gate in the drive letter's spelling. A share no drive letter is linked to is judged
as sent, so it is refused as before.

Modelled on POSIX with real folders: ``share`` stands for the share, ``drive`` is a
directory link to it (a junction on Windows), so the drive spelling resolves to the
share spelling as a mapped drive does on Windows. The chat folder module sees a
Windows ``os`` stand-in and a drive table naming that link, and each gate is a
stand-in that refuses a share spelling and answers any other path with its real path.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew.acp.skill_projection as projection
import kiro_crew.dashboard.chat_folders as cf
from kiro_crew import context, hooks, member_essential_context, project_hooks_consent, steering_plan
from kiro_crew.context_assembly import agent_spec
from kiro_crew.testing.links import make_dir_link


@pytest.fixture
def drive(monkeypatch, tmp_path) -> SimpleNamespace:
    """``drive`` is linked to ``share``; ``other`` is a share no drive is linked to."""
    root = tmp_path.resolve()
    share, other, linked = root / "share", root / "other", root / "drive"
    for top in (share, other):
        (top / "proj").mkdir(parents=True)
    make_dir_link(linked, share)
    shares = (str(share), str(other))

    def is_share(raw: str) -> bool:
        return any(raw == top or raw.startswith(top + os.sep) for top in shares)

    def spelled(raw: str) -> str | None:
        top = str(share)
        return str(linked) + raw[len(top) :] if raw == top or raw.startswith(top + os.sep) else None

    monkeypatch.setattr(cf, "os", SimpleNamespace(name="nt", path=os.path))
    monkeypatch.setattr(cf, "is_unc_shape", is_share)
    monkeypatch.setattr(cf, "unc_probe_allowed", lambda raw: False)
    monkeypatch.setattr(cf, "_drive_spelling", spelled)
    seen: list[str] = []

    def gate(raw: str, *args, **kw) -> str | None:
        seen.append(str(raw))
        return None if is_share(str(raw)) else os.path.realpath(raw)

    def read(raw: str, within_root: str | None = None, *args, **kw) -> bytes | None:
        real = gate(raw)
        if real is None or (within_root and not Path(real).is_relative_to(within_root)):
            return None
        return Path(real).read_bytes()

    return SimpleNamespace(
        project=share / "proj",
        unmapped=other / "proj",
        drive=linked / "proj",
        seen=seen,
        gate=gate,
        read=read,
        prefix=lambda raw, size, *a, **kw: None if (data := read(raw)) is None else data[:size],
    )


def test_a_crew_members_project_context_is_read_in_the_drives_spelling(drive, monkeypatch):
    monkeypatch.setattr(member_essential_context, "validate_file_path", drive.gate)
    monkeypatch.setattr(member_essential_context, "safe_read_file_bytes_nolink", drive.read)
    for project in (drive.project, drive.unmapped):
        (project / ".kiro" / "steering").mkdir(parents=True)
        (project / "AGENTS.md").write_text("# Guide\n", encoding="utf-8")
        steer = project / ".kiro" / "steering" / "a.md"
        steer.write_text("---\ninclusion: always\n---\n# Rules\n", encoding="utf-8")

    got = member_essential_context.workspace_native_documents(str(drive.project))

    assert sorted(got) == [
        str(drive.project / ".kiro/steering/a.md"),
        str(drive.project / "AGENTS.md"),
    ]
    assert str(drive.drive / "AGENTS.md") in drive.seen
    assert member_essential_context.workspace_native_documents(str(drive.unmapped)) == {}
    assert drive.seen[-1] == str(drive.unmapped)


def test_a_projects_default_resources_setting_is_read_in_the_drives_spelling(drive, monkeypatch):
    monkeypatch.setattr(member_essential_context, "validate_file_path", drive.gate)
    monkeypatch.setattr(projection, "safe_read_file_bytes", drive.read)
    monkeypatch.setattr(projection, "_settings_read_sleep", lambda _pause: None)
    monkeypatch.setenv("KIRO_HOME", str(drive.unmapped.parent / "kiro"))
    for project in (drive.project, drive.unmapped):
        (project / ".kiro" / "settings").mkdir(parents=True)
        opt_out = '{"chat.disableInheritingDefaultResources": true}'
        (project / ".kiro" / "settings" / "cli.json").write_text(opt_out, encoding="utf-8")

    def inherits(project: Path) -> bool | str:
        try:
            return member_essential_context.member_inherits_default_resources(str(project))
        except member_essential_context.MemberEssentialContextError:
            return "refused"

    assert inherits(drive.project) is False
    assert str(drive.drive / ".kiro" / "settings" / "cli.json") in drive.seen
    assert inherits(drive.unmapped) == "refused"


def test_a_declared_resource_linked_inside_the_project_is_measured_in_the_drives_spelling(
    drive, monkeypatch
):
    monkeypatch.setattr(member_essential_context, "validate_file_path", drive.gate)
    definition = {"resources": ["file://docs/*.md"]}
    for project in (drive.project, drive.unmapped):
        (project / "docs").mkdir()
        (project / "real.md").write_text("# Real\n", encoding="utf-8")
        (project / "docs" / "b.md").symlink_to(project / "real.md")

    assert member_essential_context._declared_files_fit(definition, str(drive.project))
    got = member_essential_context.projected_launch_paths(definition, str(drive.project))

    assert got == [str(drive.project / "real.md")]
    assert str(drive.drive / "docs" / "b.md") in drive.seen
    assert not member_essential_context._declared_files_fit(definition, str(drive.unmapped))


def test_a_project_agents_prompt_file_is_read_in_the_drives_spelling(drive, monkeypatch):
    monkeypatch.setattr(member_essential_context, "validate_file_path", drive.gate)
    monkeypatch.setattr(context, "safe_read_file_bytes_nolink", drive.read)
    for project in (drive.project, drive.unmapped):
        agents = project / ".kiro" / "agents"
        agents.mkdir(parents=True)
        (agents / "p.md").write_text("You review code.\n", encoding="utf-8")
        spec = {"name": "a", "prompt": "file://p.md"}
        (agents / "a.json").write_text(json.dumps(spec), encoding="utf-8")

    def prompt(project: Path) -> tuple[str, list[Path]]:
        unread: list[Path] = []
        spec = project / ".kiro" / "agents" / "a.json"
        text = agent_spec._read_agent_prompt_file(
            "a", "p.md", spec, str(project), unread_out=unread
        )
        return text, unread

    assert prompt(drive.project) == ("You review code.\n", [])
    assert str(drive.drive / ".kiro" / "agents" / "p.md") in drive.seen
    assert prompt(drive.unmapped) == ("", [Path("p.md")])
    assert agent_spec._load_agent_prompt("a", str(drive.project)) == "You review code.\n"
    assert agent_spec._load_agent_prompt("a", str(drive.unmapped)) == ""


def test_a_project_hook_file_is_reviewed_in_the_drives_spelling(drive, monkeypatch):
    monkeypatch.setattr(hooks, "safe_read_file_bytes_nolink", drive.read)
    for project in (drive.project, drive.unmapped):
        (project / ".kiro" / "hooks").mkdir(parents=True)
        (project / ".kiro" / "hooks" / "h.json").write_text('{"hooks": []}', encoding="utf-8")

    scanned = project_hooks_consent._scan_hook_files(str(drive.project))

    assert scanned == [(project_hooks_consent.HOOK_FILE_PREFIX + "h.json", "", {"hooks": []})]
    assert drive.seen == [str(drive.drive / ".kiro" / "hooks" / "h.json")]
    assert project_hooks_consent._INCOMPLETE in project_hooks_consent._scan_hook_files(
        str(drive.unmapped)
    )


def test_a_claude_memory_import_is_followed_in_the_drives_spelling(drive, monkeypatch):
    monkeypatch.setattr(steering_plan, "validate_file_path", drive.gate)
    monkeypatch.setattr(steering_plan, "safe_read_prefix", drive.prefix)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(drive.unmapped.parent / "config"))
    for project in (drive.project, drive.unmapped):
        (project / "AGENTS.md").write_text("# Guide\n", encoding="utf-8")
        (project / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")

    assert steering_plan.claude_memory_imports_agents_md(str(drive.project))
    assert drive.project / "AGENTS.md" in steering_plan._claude_memory_targets(str(drive.project))
    assert str(drive.drive / "CLAUDE.md") in drive.seen
    assert str(drive.drive / "AGENTS.md") in drive.seen
    assert not steering_plan.claude_memory_imports_agents_md(str(drive.unmapped))
    assert drive.unmapped / "AGENTS.md" not in steering_plan._claude_memory_targets(
        str(drive.unmapped)
    )

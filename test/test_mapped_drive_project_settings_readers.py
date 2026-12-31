"""More readers of a stored project judge a mapped drive's share spelling as that drive's path.

On Windows a project picked on a mapped network drive is stored as the share the
drive is linked to, and the file gate refuses that spelling. The project's steering
documents, a project prompt opened by name with no folder scope, the project's MCP
settings and the project's skill files each hand such a path to their gate in the
drive letter's spelling. A share no drive letter is linked to is judged as sent, so
it is refused as before.

Modelled on POSIX as in ``test_mapped_drive_project_readers.py``: the chat folder
module sees a Windows ``os`` stand-in and a fixed drive table, and each gate is a
recording stand-in that refuses a share spelling, so no test opens a share.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import ntpath
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from prompts_helpers import _isolate_home  # noqa: F401
from prompts_helpers import mock_sel_fixture  # noqa: F401
from prompts_helpers import _api_request

import kiro_crew.dashboard.chat_folders as cf
from kiro_crew import hooks, jsonl_util, skill_trust
from kiro_crew.acp import kas_skill_scope, session_mcp
from kiro_crew.agent_sdk import project_mcp_holds
from kiro_crew.dashboard.handlers import prompts, steering

_LINKED = {"Z:": "\\\\fs\\team"}
_PROJECT = "\\\\fs\\team\\proj"
_UNMAPPED = "\\\\fs\\other\\proj"


@pytest.fixture
def mapped(monkeypatch) -> None:
    """Drive ``Z:`` is linked to ``\\\\fs\\team``; the gate trusts no share."""
    monkeypatch.setattr(cf, "os", SimpleNamespace(name="nt", path=os.path))
    monkeypatch.setattr(cf, "unc_probe_allowed", lambda raw: False)
    monkeypatch.setattr(cf, "_mapped_drives", lambda: dict(_LINKED))


def _gate(seen: list[str], answer):
    """A gate stand-in: records each path it is asked, refuses a share spelling."""

    def gate(raw: str, *args, **kw):
        seen.append(raw)
        return None if raw.startswith("\\\\") else answer

    return gate


def test_a_steering_document_is_described_and_opened_in_the_drives_spelling(
    mapped, monkeypatch, tmp_path
):
    opened: list[str] = []
    monkeypatch.setattr(steering, "safe_read_file_bytes_nolink", _gate(opened, b"# Team rules\n"))
    root = _PROJECT + "\\.kiro\\steering"
    assert steering._head_meta(Path(root + "\\a.md"), Path(root))["description"] == "Team rules"

    on_disk = tmp_path / "a.md"
    on_disk.write_text("# Team rules\n", encoding="utf-8")

    class Stored(type(Path())):
        """A stored project's steering file, spelled as its share."""

        def lstat(self) -> os.stat_result:
            return on_disk.lstat()

    def read(project: str) -> tuple[str, str | None]:
        # The root too, so its leaf-link check stats the file on disk, never a share.
        root = Stored(project + "\\.kiro\\steering")
        target = Stored(project + "\\.kiro\\steering\\a.md")
        monkeypatch.setattr(steering, "steering_roots", lambda *a: [("workspace", root)])
        monkeypatch.setattr(steering, "resolve_steering_file", lambda *a, **kw: target)
        content, _, error, _ = steering._resolve_and_read_blocking("workspace/a.md", Path(project))
        return content, error

    assert read(_PROJECT) == ("# Team rules\n", None)
    assert read(_UNMAPPED) == ("", "readfailed")
    drive_file = "Z:\\proj\\.kiro\\steering\\a.md"
    assert opened == [drive_file, drive_file, _UNMAPPED + "\\.kiro\\steering\\a.md"]


def test_a_project_prompt_opened_by_name_is_read_in_the_drives_spelling(
    mapped, mock_sel, monkeypatch, tmp_path
):
    project = tmp_path / "proj"
    (project / ".kiro" / "prompts").mkdir(parents=True)
    screened: list[str] = []
    opened: list[str] = []
    monkeypatch.setattr(prompts, "safe_read_file_bytes_nolink", _gate(opened, b"# Steps\n"))

    def open_by_name(stored: str) -> int:
        share_file = stored + "\\.kiro\\prompts\\p.md"
        entry = {
            "name": "p",
            "fullName": "p",
            "description": "",
            "path": share_file,
            "package": "",
            "source": "local",
        }
        monkeypatch.setattr(prompts, "_find_prompt", lambda name, project_dir=None: entry)
        # The gate answers a drive spelling with its realpath: the share spelling again.
        monkeypatch.setattr(hooks, "validate_file_path", _gate(screened, share_file))
        return asyncio.run(prompts.api_prompt_detail(_api_request("p", project=project))).status

    assert open_by_name(_PROJECT) == 200
    assert open_by_name(_UNMAPPED) == 403
    assert screened == ["Z:\\proj\\.kiro\\prompts\\p.md", _UNMAPPED + "\\.kiro\\prompts\\p.md"]
    assert opened == ["Z:\\proj\\.kiro\\prompts\\p.md"]


def test_a_mapped_drive_projects_mcp_settings_are_read_in_the_drives_spelling(
    mapped, monkeypatch, tmp_path
):
    global_file = tmp_path / "mcp.json"
    global_file.write_text("{}", encoding="utf-8")
    touched: list[str] = []

    def identity(raw: str, *, hold=None) -> tuple[int, int, int, int]:
        touched.append(raw)
        if raw.startswith("\\\\"):
            raise PermissionError("Blocked: file path was refused")
        return (1, 2, 0, 3)

    monkeypatch.setattr(session_mcp._agent_mod, "_kiro_mcp_json", lambda: global_file)
    monkeypatch.setattr(session_mcp, "_sleep", lambda secs: None)
    monkeypatch.setattr(hooks, "safe_file_identity", identity)
    monkeypatch.setattr(hooks, "validate_file_path", _gate(touched, "screened"))
    monkeypatch.setattr(
        type(Path()), "lstat", lambda self: touched.append(str(self)) or global_file.stat()
    )
    monkeypatch.setattr(hooks, "safe_read_file_bytes", _gate(touched, b'{"mcpServers": {}}'))

    def sources(project: str) -> list[str] | str:
        """The labels of the settings sources a session start reads, else the refused one."""
        touched.clear()
        try:
            return [src.label for src in session_mcp.native_settings_sources(project)]
        except session_mcp.NativeSettingsUnreadable as exc:
            return exc.label

    def project_paths() -> set[str]:
        return {raw for raw in touched if raw != str(global_file)}

    assert sources(_PROJECT) == [
        session_mcp.NATIVE_SOURCE_GLOBAL,
        session_mcp.NATIVE_SOURCE_PROJECT,
    ]
    # The identity samples, the screen, the existence probe and the read.
    assert project_paths() == {"Z:\\proj\\.kiro\\settings\\mcp.json"}
    assert sources(_UNMAPPED) == session_mcp.NATIVE_SOURCE_PROJECT
    assert project_paths() == {str(Path(_UNMAPPED) / ".kiro" / "settings" / "mcp.json")}


def test_the_names_of_a_mapped_drive_projects_mcp_servers_are_read_in_the_drives_spelling(
    mapped, monkeypatch
):
    screened: list[str] = []

    class Stored(type(Path())):
        """A stored project's MCP file, spelled as its share."""

        def is_symlink(self) -> bool:
            return False

    def entries(project: str) -> dict | None:
        share_file = project + "\\.kiro\\settings\\mcp.json"
        # The gate answers a drive spelling with its realpath: the share spelling again.
        monkeypatch.setattr(hooks, "validate_file_path", _gate(screened, share_file))
        return project_mcp_holds.read_server_entries(project, Stored(share_file), ValueError())

    body = b'{"mcpServers": {"s": {"command": "x"}}}'
    monkeypatch.setattr(hooks, "_opened_file_matches_validated_path", lambda fd, path: True)
    monkeypatch.setattr(
        jsonl_util,
        "open_regular_nofollow",
        lambda path, **kw: contextlib.nullcontext(io.BytesIO(body)),
    )
    # The folder is already resolved, and the path module is the Windows one on every host.
    monkeypatch.setattr(
        project_mcp_holds,
        "os",
        SimpleNamespace(path=SimpleNamespace(realpath=lambda p: p, commonpath=ntpath.commonpath)),
    )

    assert entries(_PROJECT) == {"mcpServers": {"s": {"command": "x"}}}
    assert entries(_UNMAPPED) is None
    assert screened == [
        "Z:\\proj\\.kiro\\settings\\mcp.json",
        _UNMAPPED + "\\.kiro\\settings\\mcp.json",
    ]


def test_a_mapped_drive_projects_skill_files_are_read_in_the_drives_spelling(
    mapped, monkeypatch, tmp_path
):
    skill = _PROJECT + "\\.kiro\\skills\\x\\SKILL.md"
    head = b"---\nname: x\ndescription: Does x.\n---\nBody\n"
    on_disk = tmp_path / "SKILL.md"
    on_disk.write_bytes(head)
    read: list[str] = []
    monkeypatch.setattr(hooks, "safe_read_prefix", _gate(read, head))
    monkeypatch.setattr(hooks, "safe_read_file_bytes_nolink", _gate(read, head))

    class Stored(type(Path())):
        """A stored project's skill file, spelled as its share."""

        def stat(self) -> os.stat_result:
            return on_disk.stat()

    # A project agent's ``skill://`` file: its name, and the copy KAS may be given.
    assert kas_skill_scope._skill_name(Stored(skill)) == "x"
    assert kas_skill_scope._skill_name(Stored(_UNMAPPED + "\\.kiro\\skills\\x\\SKILL.md")) is None
    kept = kas_skill_scope._kept_skill_read(Stored(skill))
    assert kept is not None and kept[1] == head.decode()

    # The workspace census, as Windows lists the tree.
    def listed(root: Path):
        yield "x", Path(skill)

    monkeypatch.setattr(skill_trust, "project_skill_traversal_supported", lambda: False)
    monkeypatch.setattr(kas_skill_scope, "_pinned_workspace_skill_files", listed)
    resolved = SimpleNamespace(isabs=lambda p: True, realpath=lambda p: p, isdir=lambda p: True)
    monkeypatch.setattr(kas_skill_scope, "os", SimpleNamespace(fspath=os.fspath, path=resolved))
    assert kas_skill_scope._census(_PROJECT) == {"x"}

    drive_file = "Z:\\proj\\.kiro\\skills\\x\\SKILL.md"
    assert read == [drive_file, _UNMAPPED + "\\.kiro\\skills\\x\\SKILL.md", drive_file, drive_file]

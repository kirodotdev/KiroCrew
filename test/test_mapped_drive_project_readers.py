"""The readers of a stored project judge a mapped drive's share spelling as that drive's path.

On Windows a project picked on a mapped network drive is stored as the share the
drive is linked to (its realpath), and the file gate refuses that spelling. The
agent list, the project's prompt files and a chat's file-change cards each hand
such a path to the gate in the drive letter's spelling, which names the same file
over the connection that letter holds. A share no drive letter is linked to is
judged as sent, so it is refused as before.

Modelled on POSIX: the chat folder modules see a Windows ``os`` stand-in and a fixed
drive table, and each gate is a recording stand-in, so no test opens a share.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import kiro_crew.agent_discovery as ad_mod
import kiro_crew.dashboard.chat_folders as cf
from kiro_crew import hooks
from kiro_crew.agent_discovery import (
    SensitiveAgentSpecPathError,
    _read_agent_spec,
    read_agent_spec_strict,
)
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.handlers import agent_catalog, prompts

_LINKED = {"Z:": "\\\\fs\\team"}
_PROJECT = "\\\\fs\\team\\proj"
_UNMAPPED = "\\\\fs\\other\\proj"


@pytest.fixture
def mapped(monkeypatch) -> None:
    """Drive ``Z:`` is linked to ``\\\\fs\\team``; the gate trusts no share."""
    monkeypatch.setattr(cf, "os", SimpleNamespace(name="nt", path=os.path))
    monkeypatch.setattr(cf, "unc_probe_allowed", lambda raw: False)
    monkeypatch.setattr(cf, "_mapped_drives", lambda: dict(_LINKED))


def test_the_folder_settings_agent_list_screens_the_drives_spelling(mapped, monkeypatch):
    screened: list[str] = []
    monkeypatch.setattr(hooks, "validate_file_path", lambda raw: screened.append(raw))
    monkeypatch.setattr(agent_catalog, "sel", MagicMock())
    agent_catalog._named_project_scope(_PROJECT)
    agent_catalog._named_project_scope(_UNMAPPED)
    assert screened == ["Z:\\proj", _UNMAPPED]


def test_the_agent_readers_read_the_specs_of_a_mapped_drive_project(mapped, monkeypatch, tmp_path):
    def strict(path: Path) -> dict | None:
        try:
            return read_agent_spec_strict(path, operation="op", source="src")
        except SensitiveAgentSpecPathError:
            return None

    monkeypatch.setattr(ad_mod, "_WINDOWS", True)
    monkeypatch.setattr(ad_mod, "unc_probe_allowed", lambda raw: False)
    monkeypatch.setattr(ad_mod, "_fence_refuses", lambda real: False)
    monkeypatch.setattr(ad_mod, "_read_spec_bytes", lambda real, **kw: b'{"name": "a"}')
    audited: list[dict[str, str]] = []
    monkeypatch.setattr(ad_mod, "_audit_denied", lambda **kw: audited.append(kw))
    spec = tmp_path / "a.json"
    spec.write_text("{}", encoding="utf-8")

    def resolving_to(share: str) -> Path:
        class Resolved(type(Path())):
            """The drive spelling of a spec, which resolves to its share."""

            def resolve(self, strict: bool = False) -> Path:
                return Path(share + "\\.kiro\\agents\\a.json")

        return Resolved(spec)

    class ProbingPath(type(Path())):
        """A share spelling no drive letter is linked to."""

        def resolve(self, strict: bool = False) -> Path:
            pytest.fail("resolve ran on a share spelling")

    assert _read_agent_spec(resolving_to(_PROJECT), operation="op", source="src") == {"name": "a"}
    assert strict(resolving_to(_PROJECT)) == {"name": "a"}
    assert _read_agent_spec(resolving_to(_UNMAPPED), operation="op", source="src") is None
    assert (
        _read_agent_spec(ProbingPath(_UNMAPPED + "\\a.json"), operation="op", source="src") is None
    )
    assert [row["error"] for row in audited] == ["untrusted UNC path rejected"] * 2

    # The spelling a stored project lists its specs in is read through the drive letter.
    links: list[str] = []
    monkeypatch.setattr(hooks, "_screen_windows_links", lambda raw: links.append(raw) or str(spec))
    share_spec = ProbingPath(_PROJECT + "\\.kiro\\agents\\a.json")
    assert _read_agent_spec(share_spec, operation="op", source="src") == {"name": "a"}
    assert links == ["Z:\\proj\\.kiro\\agents\\a.json"]


def test_a_project_prompt_on_a_mapped_drive_is_read_in_the_drives_spelling(mapped, monkeypatch):
    opened: list[str] = []

    def nolink(raw: str, **kw) -> bytes:
        opened.append(raw)
        return b"# Steps\n\nDo it."

    monkeypatch.setattr(prompts, "safe_read_file_bytes_nolink", nolink)
    root = Path(_PROJECT + "\\.kiro\\prompts")
    assert prompts._gated_sop_description(Path(_PROJECT + "\\.kiro\\prompts\\p.md"), root)
    assert opened == ["Z:\\proj\\.kiro\\prompts\\p.md"]

    share_file = _PROJECT + "\\.kiro\\prompts\\p.md"
    entry: list[str] = []
    read: list[str] = []
    monkeypatch.setattr(
        chat_runner,
        "_find_prompt",
        lambda name, project: {"path": share_file, "fullName": "p", "source": "project"},
    )
    monkeypatch.setattr(chat_runner, "is_sensitive_path", lambda raw: False)
    # The gate answers a drive spelling with its realpath: the share spelling again.
    monkeypatch.setattr(
        chat_runner, "validate_file_path", lambda raw: entry.append(raw) or share_file
    )
    # The read's own gate: recorded, then refused, so nothing is opened.
    monkeypatch.setattr(hooks, "validate_file_path", lambda raw, **kw: read.append(raw))
    chat_runner._resolve_prompt_mention("@p", Path(_PROJECT))

    assert entry == read == ["Z:\\proj\\.kiro\\prompts\\p.md"]


def test_a_file_change_card_asks_each_gate_in_the_drives_spelling(mapped, monkeypatch):
    share_file = _PROJECT + "\\src\\app.py"
    drive_file = "Z:\\proj\\src\\app.py"
    other_file = _UNMAPPED + "\\src\\app.py"
    entry: list[str] = []
    read: list[str] = []
    monkeypatch.setattr(
        chat_runner,
        "validate_file_path",
        lambda raw: entry.append(raw) or (share_file if raw == drive_file else None),
    )
    monkeypatch.setattr(hooks, "validate_file_path", lambda raw, **kw: read.append(raw))

    assert chat_runner._safe_read_snapshot(share_file) is None
    assert chat_runner._safe_read_snapshot(other_file) is None
    target = chat_runner._snapshot_write_target({"command": "create", "path": share_file}, "")
    refused = chat_runner._snapshot_write_target({"command": "create", "path": other_file}, "")

    assert entry == [drive_file, other_file, drive_file, other_file]
    assert read == [drive_file]
    assert target is not None and (target["path"], target["canonical_path"]) == (share_file,) * 2
    assert refused is None

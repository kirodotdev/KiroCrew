"""A Windows local-namespace drive path gets the same Claude ``//`` rule as its plain drive.

``\\\\?\\C:\\Users\\x\\a`` names the folder ``C:\\Users\\x\\a``; Claude Code matches that
folder as ``//c/Users/x/a``, so the rule built from either spelling must read that way.
Plain drives, POSIX paths, shares and the name-based project rules keep their spelling.
"""

from __future__ import annotations

import pytest

from kiro_crew import project_mcp_files
from kiro_crew.acp import client as acp_client
from kiro_crew.acp import client_claude_file_asks
from kiro_crew.acp.client_claude_file_asks import _claude_root_pattern
from kiro_crew.agent_sdk import native_allow_stores


@pytest.mark.parametrize(
    "root",
    [
        "\\\\?\\C:\\Users\\x\\a",
        "//?/C:/Users/x/a",
        "\\\\?\\c:\\Users\\x\\a",
    ],
)
def test_a_verbatim_drive_root_is_written_as_its_plain_drive(root):
    assert _claude_root_pattern(root, windows=True) == "//c/Users/x/a"


@pytest.mark.parametrize("root", ["C:\\Users\\x\\a", "C:/Users/x/a", "c:\\Users\\x\\a"])
def test_a_plain_drive_root_is_unchanged(root):
    assert _claude_root_pattern(root, windows=True) == "//c/Users/x/a"


@pytest.mark.parametrize(
    ("root", "pattern"),
    [
        ("/home/u/.aws", "//home/u/.aws"),
        ("/home/[u]/a*b", "//home/\\[u\\]/a\\*b"),
        ("//?/C:/x", "///\\?/C:/x"),
    ],
)
def test_a_posix_root_is_unchanged(root, pattern):
    assert _claude_root_pattern(root, windows=False) == pattern


@pytest.mark.parametrize(
    ("root", "pattern"),
    [
        ("\\\\server\\share\\x", "///server/share/x"),
        ("\\\\?\\UNC\\server\\share\\x", "///\\?/UNC/server/share/x"),
    ],
)
def test_a_share_root_keeps_its_spelling(root, pattern):
    assert _claude_root_pattern(root, windows=True) == pattern


def test_the_name_based_project_rules_are_unchanged(monkeypatch):
    monkeypatch.setattr(acp_client, "write_protected_home_targets", lambda: ())
    expected = []
    for name in (*native_allow_stores.PROJECT_ALLOW_STORES, *project_mcp_files.PROJECT_MCP_FILES):
        rel = name.replace("\\", "/")
        expected.append(f"Edit(//**/{rel}**)" if rel.endswith("/") else f"Edit(//**/{rel})")
    rules = client_claude_file_asks._claude_write_ask_rules()
    assert rules == tuple(dict.fromkeys(expected))
    assert rules

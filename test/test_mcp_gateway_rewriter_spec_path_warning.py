"""The absolute-command warning quotes the spec file it names.

A spec file name can hold a newline on POSIX. Formatted bare, it split the
warning across log lines.
"""

from __future__ import annotations

import logging
from pathlib import Path

from kiro_crew.mcp_gateway import rewriter


def test_a_spec_path_with_a_newline_stays_on_one_warning_line(tmp_path: Path, caplog) -> None:
    """The spec file is quoted, so a newline in its name cannot split the warning."""
    command = tmp_path / "removed-install" / "python3.12"
    spec = {"name": "worker", "tools": ["*"], "mcpServers": {"ghost": {"command": str(command)}}}
    spec_path = tmp_path / "agents" / "wor\nker.json"
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.rewriter"):
        rewriter._rewrite_single_spec(
            spec,
            stubs_dir=tmp_path / "stubs",
            socket_path=tmp_path / "gw.sock",
            work_dir=tmp_path / "wd",
            sandbox_mode="auto",
            approval_mode="interactive",
            stub_servers=frozenset({"ghost"}),
            spec_path=spec_path,
        )
    msgs = [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.mcp_gateway.rewriter" and repr(str(command)) in r.getMessage()
    ]
    assert len(msgs) == 1, msgs
    assert "\n" not in msgs[0] and repr(str(spec_path)) in msgs[0]

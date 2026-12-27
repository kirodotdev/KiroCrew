"""An agent host spawn writes one ``agent spawn env:`` line: counts and a fixed watch list.

The line is what shows a lost ``SystemRoot`` or proxy variable without rebuilding the
spawn, so it must be written once, before the process is created, and must carry no
value and no name outside the watch list.
"""

from __future__ import annotations

import logging
import os

from test_acp_launch_goldens import (
    _FakeHost,
    _launch_env,
    _launch_tools,
    _Recording,
    _request,
    _run_launch,
    _Scratch,
)

from kiro_crew.acp.spawn_env_record import spawn_env_summary

_LOGGER = "kiro_crew.acp.client"


class _CallOrder(logging.Handler):
    def __init__(self, rec: _Recording) -> None:
        super().__init__(logging.DEBUG)
        self._rec = rec

    def emit(self, record: logging.LogRecord) -> None:
        if record.getMessage().startswith("agent spawn env:"):
            self._rec.calls.append("agent spawn env")


def _spawn_lines(monkeypatch, tmp_path, caplog, **env: str):
    _launch_env(monkeypatch, **env)
    rec = _Recording()
    tools = _launch_tools(rec, scratch=_Scratch(tmp_path / "scratch"))
    # Windows hands os.environ over with upper-case names, so fold as the real host does.
    tools.platform_compat.IS_POSIX = os.name != "nt"
    host = _FakeHost(tmp_path)
    order = _CallOrder(rec)
    logger = logging.getLogger(_LOGGER)
    logger.addHandler(order)
    try:
        with caplog.at_level(logging.DEBUG, logger=_LOGGER):
            _run_launch(host, _request(), tools)
    finally:
        logger.removeHandler(order)
    lines = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("agent spawn env:")
    ]
    return lines, rec, host


def test_one_line_before_the_process_is_created_with_counts_and_no_values(
    monkeypatch, tmp_path, caplog
) -> None:
    lines, rec, host = _spawn_lines(
        monkeypatch,
        tmp_path,
        caplog,
        SystemRoot="C:\\Windows",
        AWS_PROFILE="profile-value-7",
        SECRET_TOKEN="token-value-9",
        OWNER_ONLY_NAME="owner-value-3",
    )

    assert len(lines) == 1
    line = lines[0]
    assert rec.calls.index("agent spawn env") < rec.calls.index("create_subprocess_limited")
    child_env = rec.factory_kwargs["env"]
    assert host._child_env_names == frozenset(child_env)
    assert f" launcher_input_names={len(child_env)} " in line
    path_entries = len([entry for entry in child_env["PATH"].split(os.pathsep) if entry])
    assert f" launcher_input_path_entries={path_entries} " in line
    # The fake scrub removes SECRET_TOKEN: counted, never named.
    assert "scrubbed=1 " in line
    assert "from_agent_env=0 from_extra_env=1 " in line
    assert "SystemRoot:set" in line
    assert "AWS_PROFILE:set" in line
    assert "HTTPS_PROXY:absent" in line
    for leaked in ("SECRET_TOKEN", "OWNER_ONLY_NAME", "EXTRA", "value", "C:\\Windows"):
        assert leaked not in line


def test_a_removed_system_root_reads_absent(monkeypatch, tmp_path, caplog) -> None:
    monkeypatch.delenv("SystemRoot", raising=False)
    monkeypatch.delenv("SYSTEMROOT", raising=False)

    lines, _rec, _host = _spawn_lines(monkeypatch, tmp_path, caplog)

    assert len(lines) == 1
    assert "SystemRoot:absent" in lines[0]


def test_names_match_without_case_only_when_folding() -> None:
    env = {"SYSTEMROOT": "x", "Path": os.pathsep.join(["a", "", "b"]), "http_proxy": "y"}

    folded = spawn_env_summary(env, scrubbed=2, from_agent_env=1, from_extra_env=0, fold_case=True)
    exact = spawn_env_summary(env, scrubbed=2, from_agent_env=1, from_extra_env=0, fold_case=False)

    assert "SystemRoot:set" in folded and "HTTP_PROXY:set" in folded
    assert "path_entries=2 " in folded
    assert "SystemRoot:absent" in exact
    # Clients read a lower-case proxy name on every OS, so it counts without folding too.
    assert "HTTP_PROXY:set" in exact and "HTTPS_PROXY:absent" in exact
    assert "path_entries=0 " in exact
    assert folded.startswith("launcher_input_names=3 scrubbed=2 from_agent_env=1 from_extra_env=0 ")

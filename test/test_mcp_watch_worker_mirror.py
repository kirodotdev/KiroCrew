"""One changed app launch in ``kirocrew.json`` is applied once, the worker's copy included.

An app registration writes ``kirocrew.json`` alone. ``kirocrew-worker.json`` copies its
servers, so with the copy left old until the first worker spawn, the declaration watch
applied the change twice and reset every open chat twice.
"""

from __future__ import annotations

import json
import sys

import pytest
from mcp_launch_approval_helpers import toggle_home_fixture  # noqa: F401 -- used by name
from test_mcp_auto_share import _run_watch, _StopWatch, _watch_orch

from kiro_crew import agent
from kiro_crew.mcp_gateway import auto_share

#: Tests the pass itself, so the suite-wide stub of it steps aside
#: (``conftest_resets_mcp._no_mcp_auto_share``).
AUTO_SHARE = True

_CMD = sys.executable


def _write(agents, name: str, args: list[str]) -> None:
    """*name*'s spec, sharing one server started with *args*."""
    servers = {"srv": {"command": _CMD, "args": args}}
    (agents / f"{name}.json").write_text(
        json.dumps({"name": name, "tools": ["*"], "mcpServers": servers}), encoding="utf-8"
    )


@pytest.fixture
def mirror(tmp_path, toggle_home, monkeypatch):
    """A default spec and its worker copy; the copy's check and re-derive read the files."""
    for name in ("kirocrew", "kirocrew-worker"):
        _write(toggle_home, name, ["-V"])
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": {"srv": True}}}), encoding="utf-8"
    )

    def _servers(name):
        return json.loads((toggle_home / f"{name}.json").read_text(encoding="utf-8"))["mcpServers"]

    def _current(name):
        return _servers(name) == _servers("kirocrew")

    reasons: list[str] = []

    def _rederive(reason):
        reasons.append(reason)
        _write(toggle_home, "kirocrew-worker", _servers("kirocrew")["srv"]["args"])
        return True

    monkeypatch.setattr(agent, "_derived_spec_matches_default", _current)
    monkeypatch.setattr(agent, "rederive_worker_agent", _rederive)
    return toggle_home, reasons


def test_an_app_launch_change_restarts_the_broker_once(mirror):
    agents, reasons = mirror
    applied: list[bool] = []
    orch = _watch_orch(applied)
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 2:
            _write(agents, "kirocrew", ["-c", "pass"])
        elif polls["n"] == 5:
            # The first worker spawn, with the check it runs.
            if not agent._derived_spec_matches_default("kirocrew-worker"):
                agent.rederive_worker_agent("the spawn gate")
        elif polls["n"] == 8:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert orch.replaced == [["srv"]], "one change was applied more than once"
    assert applied.count(True) == 1
    assert reasons == ["a spec change"], "the worker's copy was still old at its spawn"


def test_a_default_spec_that_cannot_be_checked_leaves_the_copy_alone(mirror, monkeypatch):
    _agents, reasons = mirror

    def _unreadable(_name):
        raise agent.DerivedSpecStale("kirocrew.json cannot be read")

    monkeypatch.setattr(agent, "_derived_spec_matches_default", _unreadable)
    assert auto_share.refresh_worker_mirror("a test") is False
    assert reasons == []

"""Offline regressions for agent retirement, private children and gate evidence."""
from __future__ import annotations

import io
import json
import runpy
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.runtime.agent_runtime import AgentResult, AgentSpec
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.paths import use_app_home

CORE = Path(__file__).resolve().parents[1]


class TestAuditBoundaries(unittest.TestCase):
    def test_restore_waits_for_an_independent_child_to_finish(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        home = Path(directory)
        self.enterContext(use_app_home(home))
        server = AcpServer(stdout=io.StringIO())
        self.addCleanup(server._executor.shutdown)
        session = Session("regular-session", directory, "kiro-byo/echo")
        self.assertTrue(server._persist_session(session))
        server._put_session(session)
        _, (task,) = session.agent_registry.begin_plan(session.session_id, (
            AgentSpec(role="worker", objective="read the fixture", tool_policy="read_only"),
        ))
        started = threading.Event()
        release = threading.Event()

        def child():
            started.set()
            if not release.wait(3):
                raise AssertionError("test failed to release the child")
            return AgentResult(status="completed")

        with ThreadPoolExecutor(max_workers=1) as pool, \
             patch.object(server, "_resume_agent_task_once", side_effect=lambda *_a, **_k: child()):
            future = pool.submit(server._resume_agent_task, session, task.task_id)
            try:
                self.assertTrue(started.wait(3))
                server.handle({"id": 7, "method": "session/load",
                               "params": {"sessionId": session.session_id, "cwd": directory}})
                response = json.loads(server.stdout.getvalue().splitlines()[-1])
                self.assertIn("error", response)
                self.assertIs(server.sessions[session.session_id], session)
            finally:
                release.set()
            self.assertEqual(future.result(timeout=3).status, "completed")
        if getattr(session, "_kiro_agent_runtime", None) is not None:
            server._shutdown_agent_runtime(session)

    def test_private_child_does_not_open_unnegotiated_external_acp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(use_app_home(directory))
        server = AcpServer(stdout=io.StringIO())
        self.addCleanup(server._executor.shutdown)
        session = Session("private", directory, "kiro-byo/echo",
                          host_options=CrewSessionOptions(memory_mode="incognito", crew_managed=True))
        _, (task,) = session.agent_registry.begin_plan(session.session_id, (
            AgentSpec(role="worker", objective="read fixture", tool_policy="read_only",
                      backend="acp", backend_id="test-only"),
        ))
        self.addCleanup(server._shutdown_agent_runtime, session)
        catalog = Mock()
        catalog.get.return_value.agent_id = "test-only"
        server.acp_agent_catalog = catalog
        with patch("kiro_byo.runtime.subagent_execution.run_acp_agent_task",
                   return_value=AgentResult(status="completed")) as launch:
            result = server._resume_agent_task(session, task.task_id)
        launch.assert_not_called()
        self.assertEqual(result.status, "failed")

    def test_timeout_keeps_partial_output_and_fails_offline_gate(self):
        gate = runpy.run_path(str(CORE / "scripts/verify_all.py"))
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        paths = [directory / f"{plugin}.zip" for plugin in ("Tiga", "Dyna", "Gaia")]
        for path in paths:
            path.touch()
        good = subprocess.CompletedProcess([], 0, stdout="ordinary output")
        timeout = subprocess.TimeoutExpired("pytest", 2, output=b"some tests had completed")
        with patch.object(subprocess, "run", side_effect=[timeout, good, good, good]):
            approved, output = gate["verify"](
                tiga=paths[0], dyna=paths[1], gaia=paths[2], report_dir=directory / "results",
            )
        self.assertFalse(approved)
        row = output["steps"]["pytest_core_gaia"]
        self.assertEqual(row["status"], "超时")
        self.assertIn("some tests had completed", (directory / "results" / row["raw_output"]).read_text())


if __name__ == "__main__":
    unittest.main()

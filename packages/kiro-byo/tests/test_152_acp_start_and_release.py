"""Import and release regressions with standard-library-only checks."""
from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]


class TestAcpStartAndRelease(unittest.TestCase):
    def test_initialize_does_not_load_optional_runtime_modules(self):
        script = """
import io, json, sys
from kiro_byo.acp.acp_server import AcpServer
wire = io.StringIO()
server = AcpServer(stdout=wire)
server.handle({"id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
print(json.dumps([json.loads(wire.getvalue()), sorted(sys.modules)]))
"""
        with tempfile.TemporaryDirectory() as directory:
            process = subprocess.run(
                [sys.executable, "-c", script], cwd=CORE, check=True, timeout=10,
                env={**os.environ, "PYTHONPATH": str(CORE / "src"), "KIRO_BYO_HOME": directory},
                capture_output=True, text=True,
            )
        frame, imported = json.loads(process.stdout)
        self.assertEqual(frame["result"]["protocolVersion"], 1)
        self.assertFalse({"kiro_byo.runtime.mcp_client", "kiro_byo.native_tools", "kiro_byo.cardinal.mode_router",
                          "kiro_byo.metadata_refresh"}.intersection(imported))

    def test_session_tool_discovery_does_not_load_the_model_ranker(self):
        script = """
import io, json, os, sys
from kiro_byo.acp.acp_server import AcpServer
wire = io.StringIO()
server = AcpServer(stdout=wire)
server.handle({"id": 1, "method": "session/new", "params": {"cwd": os.environ["KIRO_BYO_HOME"]}})
result = json.loads(wire.getvalue())["result"]
assert server.sessions[result["sessionId"]].native.specs()
assert "kiro_byo.specialist_router" in sys.modules
assert "kiro_byo.cardinal.mode_router" not in sys.modules
"""
        with tempfile.TemporaryDirectory() as directory:
            process = subprocess.run(
                [sys.executable, "-c", script], cwd=CORE, check=False, timeout=10,
                env={**os.environ, "PYTHONPATH": str(CORE / "src"), "KIRO_BYO_HOME": directory},
                capture_output=True, text=True,
            )
        self.assertEqual(process.returncode, 0, process.stderr)

    def test_release_excludes_source_only_rc_material_and_keeps_runtime(self):
        script = runpy.run_path(str(CORE / "scripts/build_release.py"))
        source = script["all_files"]()
        release = script["app_files"](source)
        names = {item.as_posix() for item in release}
        self.assertIn("docs/INSTALLATION.md", names)
        self.assertIn("src/kiro_byo/host/model_labels.py", names)
        self.assertIn("ui/styles.mjs", names)
        self.assertTrue(any(name.startswith("integration/") for name in names))
        self.assertIn(Path("docs/ENGINEERING_CONTRACTS.md"), source)
        self.assertFalse(any(name.startswith("docs/RC") for name in names))
        self.assertFalse(any(name.endswith(("_060.md", "_062.md", "_064.md")) for name in names))
        self.assertEqual(script["digest"](source), script["digest"](release))


if __name__ == "__main__":
    unittest.main()

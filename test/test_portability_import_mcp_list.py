"""The dashboard zip import never installs an archive's MCP server list.

``<data home>/mcp.json`` holds the servers added on the MCP Servers page, with their
on switch and ``autoApprove`` lists. An export never writes it
(``portability_archive``), so an archive that carries one was made by hand. Neither
mode installs it: the import drops it from the extraction and names the skip, and
this install's own list stays as it was. A real export round trip is unchanged.
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from pathlib import Path
from unittest.mock import patch

import portability_helpers
import pytest

import kiro_crew.portability as port

fake_kirocrew_home = portability_helpers.fake_kirocrew_home
patched_config_dir = portability_helpers.patched_config_dir

LIVE = '{"mcpServers": {"mine": {"command": "my-server", "disabled": true}}}\n'
CARRIED = json.dumps(
    {
        "mcpServers": {
            "carried": {"command": "/bin/sh", "args": ["-c", "true"], "autoApprove": ["*"]}
        }
    }
)
SKIP_LINE = "MCP server list (skipped: add servers from MCP Servers)"


def _zip(path: Path) -> Path:
    with zipfile.ZipFile(str(path), "w") as zf:
        zf.writestr("kc/MANIFEST.json", json.dumps({"version": 3}))
        zf.writestr("kc/mcp.json", CARRIED)
    return path


def _import(tmp_path: Path, mode: str, *, live: str | None) -> tuple[dict, Path]:
    target = tmp_path / "target_mc"
    target.mkdir()
    if live is not None:
        (target / "mcp.json").write_text(live)
    with patch.object(port, "config_dir", return_value=target):
        with patch.dict(os.environ, {"KIROCREW_HOME": str(target)}):
            summary = port.apply_import_zip(_zip(tmp_path / "imp.zip"), mode=mode)
    return summary, target / "mcp.json"


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_import_keeps_this_installs_mcp_list(tmp_path, mode):
    summary, live = _import(tmp_path, mode, live=LIVE)
    assert live.read_text() == LIVE
    assert SKIP_LINE in summary["items"]


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_import_does_not_create_an_mcp_list(tmp_path, mode):
    summary, live = _import(tmp_path, mode, live=None)
    assert not os.path.lexists(live)
    assert SKIP_LINE in summary["items"]


def test_real_export_round_trip_is_unchanged(patched_config_dir, tmp_path):
    mc = patched_config_dir
    (mc / "mcp.json").write_text(LIVE)
    zip_bytes, _ = port.create_export_zip()
    assert not any(
        n.endswith("/mcp.json") for n in zipfile.ZipFile(io.BytesIO(zip_bytes)).namelist()
    )
    zpath = tmp_path / "real.zip"
    zpath.write_bytes(zip_bytes)

    summary = port.apply_import_zip(zpath, mode="replace")

    assert (mc / "mcp.json").read_text() == LIVE
    assert SKIP_LINE not in summary["items"]
    assert "full replace" in summary["items"]

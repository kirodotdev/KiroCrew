"""Main's own tests for ``test_mcp_stub_migration.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

import json
import unittest.mock
from pathlib import Path

from kiro_crew.config.loader import KiroCrewConfig


def _load_from_dict(data: object, tmp_path: Path) -> KiroCrewConfig:
    """Write *data* into the test's own tmp_path and load via KiroCrewConfig.load().

    The file stays under ``tmp_path`` rather than the shared system temp dir, so
    concurrent workers cannot see each other's config.
    """
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(data), encoding="utf-8")
    with unittest.mock.patch(
        "kiro_crew.config.loader.config_path",
        return_value=cfg,
    ):
        return KiroCrewConfig.load()


class TestThroughTheLoader:
    """The resolver wired into ``KiroCrewConfig.load``, which is what ships."""

    def test_a_legacy_config_arrives_as_stub_servers(self, tmp_path) -> None:
        cfg = _load_from_dict(
            {"mcp_gateway": {"enabled": True, "poolable_servers": ["legacy-mcp"]}},
            tmp_path,
        )
        assert cfg.mcp_gateway.stub_servers == ["legacy-mcp"]

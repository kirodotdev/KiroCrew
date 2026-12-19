"""Main's own tests for ``test_mcp_stub_overrides.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

import json
import unittest.mock
from pathlib import Path

from kiro_crew.config.loader import (
    KiroCrewConfig,
)


def _load_from_dict(data: object, tmp_path: Path) -> KiroCrewConfig:
    """Write *data* into the test's own tmp_path and load through the real loader.

    Kept under ``tmp_path`` rather than the shared temp dir so concurrent workers
    cannot see each other's config.
    """
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(data), encoding="utf-8")
    with unittest.mock.patch(
        "kiro_crew.config.loader.config_path",
        return_value=cfg,
    ):
        return KiroCrewConfig.load()


class TestThroughTheLoader:

    def test_the_effective_set_and_the_decisions_both_arrive(self, tmp_path: Path) -> None:
        """``stub_servers`` on the dataclass is the EFFECTIVE set, and the map is
        carried alongside it -- a writer needs to tell a decision from a roster
        entry to know whether a new click is a deviation."""
        cfg = _load_from_dict(
            {
                "mcp_gateway": {
                    "stub_servers": ["a-mcp", "b-mcp"],
                    "stub_overrides": {"b-mcp": False, "z-mcp": True},
                }
            },
            tmp_path,
        )
        assert cfg.mcp_gateway.stub_servers == ["a-mcp", "z-mcp"]
        assert cfg.mcp_gateway.stub_overrides == {"b-mcp": False, "z-mcp": True}

    def test_a_legacy_config_gains_no_overrides_of_its_own(self, tmp_path: Path) -> None:
        cfg = _load_from_dict(
            {"mcp_gateway": {"enabled": True, "poolable_servers": ["legacy-mcp"]}},
            tmp_path,
        )
        assert cfg.mcp_gateway.stub_servers == ["legacy-mcp"]
        assert cfg.mcp_gateway.stub_overrides == {}

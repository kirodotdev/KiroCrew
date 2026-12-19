"""Main's own tests for ``test_resource_limits_schema.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import json
import tempfile
import unittest.mock
from pathlib import Path

import pytest

from kiro_crew.config.loader import (
    _WARNED_RESOURCE_LIMIT_KEYS,
    KiroCrewConfig,
)

# Every key the block carries. A key missing here is a key the loader would drop
# on the next save, since an unrecognised key inside a KNOWN section is not
# round-tripped -- which is why this list is asserted against the dataclass.
_ALL_KEYS = (
    "max_open_files",
    "max_processes",
    "max_user_processes",
    "max_memory_mb",
    "max_address_space_mb",
    "max_cpu_seconds",
    "cpu_weight",
    "max_cpu_percent",
    "max_total_memory_mb",
    "max_total_processes",
    "scope_memory_high_pct",
    "slice_reclaim_trigger_pct",
    "xdist_auto_cap",
)


@pytest.fixture(autouse=True)
def _reset_warn_once():
    """The refusal log is once-per-key-per-process, so tests must not inherit it."""
    _WARNED_RESOURCE_LIMIT_KEYS.clear()
    yield
    _WARNED_RESOURCE_LIMIT_KEYS.clear()


def _load_from_dict(data: object) -> KiroCrewConfig:
    """Write *data* to a temp config file and load it through the real loader."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(data, f)
        tmp = Path(f.name)
    try:
        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            return KiroCrewConfig.load()
    finally:
        tmp.unlink(missing_ok=True)


class TestSchemaShape:

    def test_the_section_round_trips_through_load_and_to_dict(self):
        cfg = _load_from_dict({"resource_limits": {"max_memory_mb": 4096, "cpu_weight": 80}})
        assert cfg.resource_limits.max_memory_mb == 4096
        assert cfg.resource_limits.cpu_weight == 80
        emitted = cfg.to_dict()["resource_limits"]
        assert emitted["max_memory_mb"] == 4096
        assert emitted["cpu_weight"] == 80
        # Every key is emitted, so a later reader sees the whole domain.
        assert set(emitted) == set(_ALL_KEYS)

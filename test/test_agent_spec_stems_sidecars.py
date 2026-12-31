"""``agent_discovery.agent_spec_stems`` lists no macOS AppleDouble sidecar.

A macOS archive (``tar``, ``ditto``, a copy onto exFAT or SMB) leaves a
``._<name>`` sidecar beside every file it carries. The sidecar opens with the
AppleDouble magic, so no spec reader loads it and kiro-cli offers no agent for
it. The Slack listings (``!agents`` and the ``/agent`` selector) read
``agent_spec_stems``, so a sidecar listed there is an agent nobody can run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import agent_discovery

# The AppleDouble header (RFC 1740): magic, version, filler.
_APPLE_DOUBLE = b"\x00\x05\x16\x07\x00\x02\x00\x00" + b"\x00" * 16


def _plant(agents_dir: Path, count: int, suffix: str) -> list[str]:
    names = [f"agent{i:03d}" for i in range(count)]
    for name in names:
        if suffix == ".json":
            (agents_dir / f"{name}.json").write_text(json.dumps({"name": name}), encoding="utf-8")
        else:
            (agents_dir / f"{name}.md").write_text(
                f"---\nname: {name}\n---\nYou are {name}.\n", encoding="utf-8"
            )
        (agents_dir / f"._{name}{suffix}").write_bytes(_APPLE_DOUBLE)
    return names


@pytest.mark.parametrize("count", [20, 100, 300])
@pytest.mark.parametrize("suffix", [".json", ".md"])
def test_sidecars_are_not_listed_as_agents(tmp_path: Path, count: int, suffix: str) -> None:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    names = _plant(agents_dir, count, suffix)

    stems = agent_discovery.agent_spec_stems(agents_dir, operation="t", source="unknown")

    assert [s for s in stems if s.startswith("._")] == []
    assert stems == sorted(names)


def test_the_listing_keeps_what_is_not_a_sidecar(tmp_path: Path) -> None:
    """An unparseable ``*.json`` still takes its name, and so does a ``._`` file
    whose bytes are not AppleDouble: the name prefix alone proves nothing. A
    plain markdown document is still left out."""
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    (agents_dir / "broken.json").write_text("{not json", encoding="utf-8")
    (agents_dir / "._real.json").write_text(json.dumps({"name": "real"}), encoding="utf-8")
    (agents_dir / "README.md").write_text("# Agents\n\nNotes.\n", encoding="utf-8")

    stems = agent_discovery.agent_spec_stems(agents_dir, operation="t", source="unknown")

    assert stems == ["._real", "broken"]


def test_declared_name_readers_skip_a_sidecar(tmp_path: Path) -> None:
    """The readers that resolve a declared name read through ``_read_agent_spec``,
    which refuses a ``._`` file, so a sidecar is no claimant for any name."""
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    (agents_dir / "reviewer.json").write_text(json.dumps({"name": "reviewer"}), encoding="utf-8")
    (agents_dir / "._reviewer.json").write_bytes(_APPLE_DOUBLE)

    declared = [
        name
        for name, _spec in agent_discovery.iter_declared_specs(
            agents_dir, operation="t", source="unknown"
        )
    ]
    found = agent_discovery.spec_by_declared_name(
        agents_dir, "reviewer", operation="t", source="unknown"
    )

    assert declared == ["reviewer"]
    assert found is not None and found["name"] == "reviewer"

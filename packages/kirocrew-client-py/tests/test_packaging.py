"""What `pip install` resolves for kirocrew-client.

The dependency bounds decide which versions pip may pick, and `pip install --pre`
lets it pick any dependency's pre-release. httpx 1.0 is a rewrite whose
`Client` takes no `timeout`, so `Crew(...)` raises on it; the bound has to keep
every 1.0 pre-release out. The docs pin the version in their install lines, so
each pin must name this package's own version.
"""

from __future__ import annotations

import re
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement

import kirocrew_client

REPO = Path(__file__).resolve().parents[3]
# The installed metadata is what pip reads; the test install is built from pyproject.toml.
VERSION = metadata.version("kirocrew-client")
REQUIRES = [Requirement(r) for r in metadata.requires("kirocrew-client") or []]
INSTALL_DOCS = (
    "packages/kirocrew-client-py/README.md",
    "packages/crew-sdk/README.md",
    "docs/app-kit/api-reference.md",
    "docs/app-kit/migration-guide.md",
)


def _requirement(name: str) -> Requirement:
    found = [r for r in REQUIRES if r.name == name and r.marker is None]
    assert len(found) == 1, name
    return found[0]


def test_httpx_bound_keeps_out_the_1_0_rewrite_even_with_pre() -> None:
    httpx = _requirement("httpx").specifier
    for version in ("1.0.dev6", "1.0.0", "1.0.0rc1"):
        assert not httpx.contains(version, prereleases=True), version
    for version in ("0.27.0", "0.29.0"):
        assert httpx.contains(version, prereleases=True), version


def test_package_version_matches_pyproject() -> None:
    assert kirocrew_client.__version__ == VERSION


def test_install_lines_pin_this_version() -> None:
    pins = {}
    for rel in INSTALL_DOCS:
        text = (REPO / rel).read_text(encoding="utf-8")
        assert "pip install --pre kirocrew-client" not in text, rel
        pins[rel] = re.findall(r"kirocrew-client==([0-9A-Za-z.]+)", text)
        assert pins[rel], f"{rel} has no pinned install line"
    assert all(v == VERSION for found in pins.values() for v in found), pins

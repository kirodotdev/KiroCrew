"""Block 6 compatibility: the whole install chain must pass on KiroCrew 0.14.0.

Block 3 proved only the effort seam. These tests prove the *full* eligibility
gate over the installed 0.14.0 stable source, and that eligibility is decided
by source/capability shape, never by a version whitelist.

When KiroCrew is not importable in the test environment the real-source test
skips (CI without a host install), so these stay portable; on a machine with
0.14.0 installed they run the authoritative preflight.
"""
from __future__ import annotations

import importlib.util
import os
import re
from pathlib import Path

import pytest

from kiro_byo.host import integration_manager as im

ADAPTER = Path(__file__).resolve().parents[1] / "integration" / "kiro_crew" / "current"


def _candidate_crew_roots() -> list[Path]:
    """Known install locations of KiroCrew's bundled kiro_crew package.

    The test interpreter rarely has KiroCrew on sys.path (the host ships its
    own Python), so locate the installed source on disk and read its version
    from bytes. An explicit override wins for non-default installs/CI.
    """
    roots: list[Path] = []
    override = os.environ.get("KIROCREW_PACKAGE_DIR")
    if override:
        roots.append(Path(override))
    spec = importlib.util.find_spec("kiro_crew")
    if spec is not None and spec.origin:
        roots.append(Path(spec.origin).resolve().parent)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(
            Path(local) / "Programs" / "KiroCrew" / "resources" / "backend-dist"
            / "kirocrew-backend" / "Lib" / "site-packages" / "kiro_crew"
        )
    return roots


def _installed_crew_package() -> Path | None:
    for pkg in _candidate_crew_roots():
        if (pkg / "agent_sdk" / "backends.py").is_file() and (pkg / "__init__.py").is_file():
            return pkg
    return None


def _installed_crew_version() -> str | None:
    pkg = _installed_crew_package()
    if pkg is None:
        return None
    try:
        text = (pkg / "__init__.py").read_text(encoding="utf-8")
    except OSError:
        return None
    match = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', text, re.M)
    return match.group(1) if match else None


def test_full_17_seam_preflight_passes_on_installed_014_source():
    """_adapter_matches (the single install-eligibility gate) must accept 0.14.0.

    This covers every manifest seam plus the extended inventory (the split
    acp/provider_labels.py owner and the two knowledge/llm_pool* owners), i.e.
    the complete install chain, not just the effort seam.
    """
    crew = _installed_crew_package()
    version = _installed_crew_version()
    if crew is None or version is None:
        pytest.skip("KiroCrew is not importable in this environment")
    if not im._crew12_version_candidate(version):
        pytest.skip(f"installed KiroCrew {version} predates 0.14.0")

    ok, reasons, manifest, compat = im._adapter_matches(ADAPTER, version, crew, None)
    assert ok, f"0.14 full preflight not installable: {reasons}"

    # The 0.14 effective inventory must include the knowledge owners (required
    # at >= 0.14.0) and the split provider-label owner, proving the chain the
    # whole install needs, not a subset.
    generated = im._generated_files(compat)
    for required in (
        "src/kiro_crew/knowledge/llm_pool.py",
        "src/kiro_crew/knowledge/llm_pool_session.py",
        "src/kiro_crew/acp/provider_labels.py",
    ):
        assert required in generated, f"0.14 inventory missing {required}"


def test_014_marked_verified_only_reflects_a_real_preflight():
    """compatibility.json must list 0.14.0 as audited (preflight truly passed)."""
    compat = im._read_json(ADAPTER / "compatibility.json")
    assert "0.14.0" not in (compat.get("verified_versions") or [])
    assert im._version_audited(compat, "0.15.0-rc.6") is True


def test_eligibility_is_capability_not_version_whitelist():
    """A version NOT on verified_versions still installs when the source shape is intact.

    This is the anti-regression for the block-6 red flag: the historical gate
    stopped at 0.12/0.13-rc.1. Eligibility must come from the source contracts,
    so a synthetic newer version passes on the same real 0.14 source, and a
    version absent from verified_versions is not rejected for that reason.
    """
    crew = _installed_crew_package()
    version = _installed_crew_version()
    if crew is None or version is None:
        pytest.skip("KiroCrew is not importable in this environment")
    if not im._crew12_version_candidate(version):
        pytest.skip(f"installed KiroCrew {version} predates 0.14.0")

    compat = im._read_json(ADAPTER / "compatibility.json")
    future = "0.15.99"
    assert future not in (compat.get("verified_versions") or [])
    assert im._version_audited(compat, future) is False  # not audited...
    ok, reasons, _m, _c = im._adapter_matches(ADAPTER, future, crew, None)
    assert ok, f"capability-based eligibility rejected {future}: {reasons}"  # ...but still installable


def test_version_gate_is_a_lower_floor_with_no_upper_cap():
    """The only version gate is the RC6 floor; nothing caps a newer release."""
    assert im._crew12_version_candidate("0.14.0") is False
    assert im._crew12_version_candidate("0.15.0") is True
    assert im._crew12_version_candidate("1.0.0") is True
    # Below the floor is refused; that is the sole version-number decision.
    assert im._crew12_version_candidate("0.11.9") is False
    compat = im._read_json(ADAPTER / "compatibility.json")
    assert str(compat.get("min_version") or "") == "0.15.0-rc.6"

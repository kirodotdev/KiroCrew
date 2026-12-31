"""Start a test's own KAS stub as Kiro Crew's engine.

Every KAS spawn runs Kiro Crew's own engine, which the harness finds through
``acp.kas_bundle.installed_bundle`` and launches as
``<node> --experimental-wasm-modules <acp-server.js> --transport=stdio ...``.
:func:`run_stub_as_kas_engine` answers that lookup with an engine whose Node is
the test's launcher, so the spawn runs the stub (which ignores the engine's
arguments) and downloads nothing. The background compile-cache prewarm, which
would start the launcher a second time, is turned off.
"""

from __future__ import annotations

from pathlib import Path

import pytest


def run_stub_as_kas_engine(monkeypatch: pytest.MonkeyPatch, launcher: Path, root: Path) -> None:
    """Make every KAS spawn in this test run *launcher*; *root* holds the placeholder server."""
    from kiro_crew.acp import kas_bundle
    from kiro_crew.agent_sdk.kas_bundle import pinned_version

    root.mkdir(parents=True, exist_ok=True)
    server = root / "acp-server.js"
    server.write_text("// stub KAS engine\n", encoding="utf-8")
    installed = kas_bundle.InstalledKasBundle(
        version=pinned_version(),
        node_version="",
        root=root,
        node_bin=launcher,
        acp_server=server,
    )
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda *a, **k: installed)
    monkeypatch.setattr(
        "kiro_crew.acp.harness.kas.ensure_engine_bundle_cache", lambda *a, **k: None
    )

"""A pod is pointed at the host's KAS engines it can reuse (``pod.runtime``)."""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.pod import runtime as rt

# The host's KAS engines


def test_a_pod_is_pointed_at_the_host_engines_it_can_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Saves the pod a download; an existing root and a missing one are left alone."""
    from kiro_crew.acp import kas_bundle
    from kiro_crew.constants import BUNDLED_KAS_DIR_ENV

    root = tmp_path / "engines" / "kas"
    monkeypatch.setattr(kas_bundle, "kas_engines_root", lambda home=None: root)

    env: dict[str, str] = {}
    rt._share_host_kas_engines(env)
    assert env == {}

    root.mkdir(parents=True)
    rt._share_host_kas_engines(env)
    assert env == {BUNDLED_KAS_DIR_ENV: str(root)}

    staged = {BUNDLED_KAS_DIR_ENV: "/app/kas"}
    rt._share_host_kas_engines(staged)
    assert staged == {BUNDLED_KAS_DIR_ENV: "/app/kas"}

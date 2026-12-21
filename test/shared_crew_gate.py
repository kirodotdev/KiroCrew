"""The Shared Crew release gate, off and on, for tests that pin the one sharing pool.

A test module imports :func:`shared_crew` and names it as a parameter: each test runs
once on a gateway one person drives and once with Shared Crew letting teammates in.
The fabric's pool is the same either way (``share_principal_of``).
"""

from __future__ import annotations

import pytest

from kiro_crew.shared_crew import preview


@pytest.fixture(params=[False, True], ids=["one-user", "shared-crew"])
def shared_crew(request, monkeypatch):
    monkeypatch.delenv(preview.PREVIEW_ENV, raising=False)
    monkeypatch.setattr(preview, "_boot_stored", False)
    if request.param:
        monkeypatch.setenv(preview.PREVIEW_ENV, "1")
    assert preview.preview_enabled() is request.param
    return request.param

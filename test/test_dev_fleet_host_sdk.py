"""The backend SDK's node search takes the ``refresh`` keyword (``apps.backend_sdk``)."""

# guard-tier: not a member -- it reads the SDK function's signature, never a source file

from __future__ import annotations

import inspect


def test_the_node_search_takes_the_refresh_keyword():
    """``refresh=`` (level 72) is the keyword the toolchain's invalidation passes. The
    SDK's own table leaves it out, as it does ``git``, so it is stated here."""
    from kiro_crew.apps import backend_sdk

    param = inspect.signature(backend_sdk.node_bin_dirs).parameters["refresh"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert "refresh" not in backend_sdk._KEYWORD_LEVELS

"""The request-id cap and merge live in ``acp/types_request_ids.py``; ``acp/types.py`` stays their import path."""

from __future__ import annotations

import pytest

from kiro_crew.acp import types, types_request_ids


@pytest.mark.parametrize("name", ("MAX_TURN_REQUEST_IDS", "merge_request_ids"))
def test_types_re_exports_the_same_object(name: str) -> None:
    assert getattr(types, name) is getattr(types_request_ids, name)

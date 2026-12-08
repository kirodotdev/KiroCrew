"""The computer server binds the gateway helpers from their owners.

A test that patches one of these names on its owner reaches the computer server, the way
it reaches every other small server; ``kiro_crew.mcp_core`` only re-exports them.
"""

from __future__ import annotations

import pytest

from kiro_crew import mcp_computer
from kiro_crew.mcp_core_parts import gateway, identity

GATEWAY_NAMES = (
    "_http_error_body",
    "_internal_secret",
    "_replay_target",
    "_resolve_api_target",
    "_session_key_header_error",
    "_session_token_header",
)


@pytest.mark.parametrize("name", GATEWAY_NAMES)
def test_gateway_helper_is_the_owners_object(name: str) -> None:
    assert getattr(mcp_computer, name) is getattr(gateway, name)


def test_session_key_check_is_the_identity_owners_object() -> None:
    assert mcp_computer.require_strict_session_key is identity.require_strict_session_key

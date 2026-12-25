"""An artifact write whose gateway reply was lost says the outcome is unknown.

``mcp_core._post`` sets ``transport_error`` when the request may have reached the
gateway before the client stopped waiting. A retried ``artifact_save`` then makes a
second artifact, and a retried comment posts twice, so the reply names what to check.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from kiro_crew.mcp_tools import artifacts

_LOST = {"error": "timed out", "transport_error": True}
_REFUSED = {"error": "slug is taken"}

_CALLS = {
    "artifact_save": ({"name": "Notes", "content": "body"}, "artifact_list"),
    "artifact_post_comment": ({"slug": "notes", "text": "hello"}, "artifact_get_comments"),
    "artifact_folder_create": ({"name": "Plans"}, "artifact_folder_list"),
}


def _call(tool: str, reply: dict) -> str:
    args = _CALLS[tool][0]
    with (
        patch.object(artifacts.mcp_core, "_post", return_value=reply),
        patch.object(artifacts.mcp_core, "_get", return_value={}),
        patch.object(artifacts.mcp_core, "_resolve_session_key", return_value=""),
    ):
        return artifacts.HANDLERS[tool](tool, dict(args))


@pytest.mark.parametrize("tool", sorted(_CALLS))
def test_a_lost_reply_says_the_outcome_is_unknown(tool):
    text = _call(tool, _LOST)
    assert text.startswith("Error: timed out.")
    assert "outcome is unknown" in text
    assert _CALLS[tool][1] in text
    assert "before retrying" in text


@pytest.mark.parametrize("tool", sorted(_CALLS))
def test_a_refusal_without_transport_error_reads_as_before(tool):
    assert _call(tool, _REFUSED) == "Error: slug is taken"

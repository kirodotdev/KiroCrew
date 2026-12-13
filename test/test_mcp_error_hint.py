"""The hint key for the last error an MCP server's probe saved."""

import pytest

from kiro_crew.mcp_error_hint import hint_for


@pytest.mark.parametrize(
    ("status", "error", "hint"),
    [
        ("error", "command not found: npx", "command_not_found"),
        (
            "error",
            "command not found: uvx — not in any of the 12 directories searched "
            "(see the gateway log for the list)",
            "command_not_found",
        ),
        ("error", "HTTP 401", "auth_rejected"),
        ("error", "HTTP 403", "auth_rejected"),
        ("error", "tools/list: HTTP 401", "auth_rejected"),
        (
            "error",
            "no response\nstderr: Missing required environment variable: API_KEY",
            "env_missing",
        ),
        ("error", "Error: the GITHUB_TOKEN environment variable is required", "env_missing"),
        ("error", "no response\nstderr: SLACK_BOT_TOKEN is not set", "env_missing"),
        ("timeout", "timeout", "timeout"),
        ("error", "timeout", "timeout"),
        ("error", "tools/list: timeout", "timeout"),
    ],
)
def test_each_known_shape_maps_to_its_hint(status, error, hint):
    assert hint_for(status, error) == hint


@pytest.mark.parametrize(
    "error",
    [
        "",
        "boom",
        "HTTP 500",
        "HTTP 4010",
        "tools/list: malformed response (no tools list)",
        "failed to set environment variable",
        "TLS required",
        "URL is required",
        "the server is required to answer",
    ],
)
def test_an_error_with_no_known_shape_gets_no_hint(error):
    assert hint_for("error", error) == ""

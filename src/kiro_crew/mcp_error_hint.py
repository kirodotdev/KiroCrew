"""A short fix hint for the last error an MCP server's probe saved.

``mcp_quarantine`` keeps each failing server's last probe error; this maps the
few shapes a person can act on to a hint KEY. The dashboard turns the key into a
catalog string in the person's language, so no English sentence lives here. An
error that matches none of the shapes gets no hint, never a guess.
"""

from __future__ import annotations

import re

# A server that names the environment variable it needs and does not have:
# "Missing required environment variable: FOO", "FOO environment variable is
# required", "FOO_KEY is not set". The name is upper-case with an underscore, so
# prose such as "TLS required" or "URL is required" does not match.
_ENV_MISSING = re.compile(
    r"(?:missing|required)\b[^\n]{0,40}\benvironment variable"
    r"|\benvironment variable\b[^\n]{0,60}\b(?:required|missing|not set|must be set)\b"
    r"|(?-i:\b[A-Z][A-Z0-9]*_[A-Z0-9_]*\b)\s+(?:is\s+|are\s+)?(?:required|missing|not set|must be set)\b",
    re.IGNORECASE,
)
_AUTH_REJECTED = re.compile(r"\bHTTP (?:401|403)\b")
_TIMEOUT = re.compile(r"^(?:tools/list: )?timeout\b")


def hint_for(status: str, error: str) -> str:
    """The hint key for one saved failure, or ``""`` when no known shape matches."""
    text = (error or "").strip()
    if text.startswith("command not found:"):
        return "command_not_found"
    if _AUTH_REJECTED.search(text):
        return "auth_rejected"
    if _ENV_MISSING.search(text):
        return "env_missing"
    if status == "timeout" or _TIMEOUT.match(text):
        return "timeout"
    return ""

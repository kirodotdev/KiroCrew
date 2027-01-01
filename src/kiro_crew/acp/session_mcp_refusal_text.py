"""Bound and sanitize user-authored values in native MCP mount refusals."""

from typing import Any

from kiro_crew.acp.mcp_session_report import sanitize_sink_text

# How many disabled tools a refusal names before it counts the rest: the
# message reaches a log line and an error dialog, and the list is user-authored.
_NATIVE_NAMED_TOOLS = 8

# How many characters of ONE user-authored value a refusal repeats -- a tool
# name, a key, a transport, the ``repr`` of a value that is not what it should
# be. The count bound above bounds how many names a message carries; this
# bounds each of them, and the two together bound the message, which the
# projection RETAINS per agent (``NativeSkillProjection.errors``) for the life
# of the runtime while the file it came from is read up to the reader's 50 MB
# ceiling. Tool names are identifiers of a few dozen characters; a value this
# long is not one, and the message says so by cutting it.
_NATIVE_NAMED_CHARS = 64

# How many characters of ONE value the cleaner READS before the message repeats
# its bounded head. The value comes out of a settings file -- the project's is
# checked out with the repository -- and the message reaches the gateway's log,
# so it goes through the package's one sink cleaner
# (:func:`~kiro_crew.acp.mcp_session_report.sanitize_sink_text`: redact, drop
# control characters, THEN cut), never raw: a newline or an escape sequence in
# a tool name would otherwise write its own log line. The cleaner runs over
# this window whole, so nothing the message repeats was cut before it was
# redacted; and the window, not the file, is what a value costs, because the
# redactors are regular expressions whose time grows faster than the text on
# some shapes (measured: 100,000 digits, 10.8 s) and the reader admits 50 MB.
_NATIVE_NAMED_WINDOW = 16 * _NATIVE_NAMED_CHARS


def _named(value: Any) -> str:
    """*value* as a message repeats it: at most :data:`_NATIVE_NAMED_CHARS` characters.

    Every user-authored field a refusal interpolates goes through here, so the
    bound is one bound and a field added later cannot miss it by being spelled
    differently. The text is cleaned before it is cut -- the first
    :data:`_NATIVE_NAMED_WINDOW` characters go through the sink cleaner whole, so
    a credential is redacted before a cut could split it and a control character
    never reaches the message -- and a cut value ends in ``...`` inside the bound,
    never past it. A value the window did not hold whole is a cut value too.
    """
    text = value if isinstance(value, str) else repr(value)
    window = text[:_NATIVE_NAMED_WINDOW]
    clean = sanitize_sink_text(window, len(window))
    if len(text) <= _NATIVE_NAMED_WINDOW and len(clean) <= _NATIVE_NAMED_CHARS:
        return clean
    return clean[: _NATIVE_NAMED_CHARS - 3] + "..."


def _named_some(values: list[Any]) -> str:
    """The first :data:`_NATIVE_NAMED_TOOLS` of *values*, each bounded, then a count."""
    named = ", ".join(_named(value) for value in values[:_NATIVE_NAMED_TOOLS])
    if len(values) > _NATIVE_NAMED_TOOLS:
        named += f" and {len(values) - _NATIVE_NAMED_TOOLS} more"
    return named


def _named_tools(value: Any) -> str:
    """Render a ``disabledTools`` value for a message, bounded and typed."""
    if not isinstance(value, list) or not all(isinstance(tool, str) for tool in value):
        return f"is {_named(repr(value))}, not a list of tool names"
    return f"lists {_named_some(value)}"

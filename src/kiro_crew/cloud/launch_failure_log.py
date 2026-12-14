"""The end of what a launch printed before its machine was removed.

A provisioner whose launch did not start often removes the machine at once, so
the person who launched it would otherwise have only one cut-down error line.
An exception that ``LaunchEngine.provision`` raises may carry ``failure_log``
(str): the machine's last output. ``run_launch`` keeps it on the job through
:func:`failure_log_text`, and the launch card shows it behind Show log.

The text is shown to the owner and stored in the job file, so it is cut to
:data:`FAILURE_LOG_LINES` lines of at most :data:`FAILURE_LOG_LINE_CHARS`
characters, and scrubbed first: credentials through the product's own egress
redaction (tokens, signed URLs, a password in a URL), and the user name in a
home directory path, which becomes ``~``.
"""

from __future__ import annotations

import re

from kiro_crew.platform.context import (
    LOG_WITHHELD_PLACEHOLDER,
    PlatformCompositionError,
    redact_via_context,
)

#: At most this many lines are kept, the last ones.
FAILURE_LOG_LINES = 60
#: A longer line is cut and marked; the marker counts toward the length.
FAILURE_LOG_LINE_CHARS = 400
_TRUNCATED = " [truncated]"

# A home directory with its user name: /home/<name>, /local/home/<name>,
# /Users/<name> and C:\Users\<name> (or C:/Users/<name>). The name goes; the rest
# of the path stays.
_HOME_RE = re.compile(
    r"(?<![\w/\\.-])(?:(?:/local)?/home|/Users)/[^/\s:'\"]+"
    # A Windows user name may hold spaces, so it runs to the next separator.
    r"|(?<![\w\\/])[A-Za-z]:[\\/]Users[\\/][^\\/\n:'\"]+"
)


def scrub_home(text: str) -> str:
    """*text* with the user name in every home directory path replaced by ``~``."""
    return _HOME_RE.sub("~", text)


def failure_log_text(raw: object) -> str:
    """*raw*, scrubbed and cut for the launch card; ``""`` for anything that is not text."""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    try:
        text = redact_via_context(raw)
    except PlatformCompositionError:
        return LOG_WITHHELD_PLACEHOLDER
    lines = [ln.rstrip() for ln in scrub_home(text).splitlines() if ln.strip()]
    return "\n".join(_cut(ln) for ln in lines[-FAILURE_LOG_LINES:])


def _cut(line: str) -> str:
    """*line*, at most :data:`FAILURE_LOG_LINE_CHARS` long, its marker included."""
    if len(line) <= FAILURE_LOG_LINE_CHARS:
        return line
    return line[: FAILURE_LOG_LINE_CHARS - len(_TRUNCATED)] + _TRUNCATED

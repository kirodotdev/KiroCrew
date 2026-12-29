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


#: The mark :func:`clip_words` ends a cut text with.
CLIP_MARK = " …"


def clip_words(text: str, limit: int) -> str:
    """*text*, at most *limit* characters, cut at a word boundary and marked.

    The one cutter for a launch's one-line error and step text: a cut never ends inside
    a word, and a cut text ends with :data:`CLIP_MARK` so a reader knows there is more.
    The whole text is kept where the card's Details reads it (``LaunchJob.error_detail``).
    """
    if len(text) <= limit:
        return text
    room = max(limit - len(CLIP_MARK), 0)
    head = text[:room]
    space = head.rfind(" ")
    if space > room // 2:
        head = head[:space]
    return head.rstrip(" ,;:([{") + CLIP_MARK


#: An AWS account id: twelve digits standing alone, an ARN's account field included.
_ACCOUNT_ID_RE = re.compile(r"(?<!\d)\d{12}(?!\d)")
#: Where AWS text names who signed in: an assumed-role ARN's session name, an IAM user's
#: or a federated user's name (with any path), and the ``<role id>:<session>`` form of a
#: role session's user id. Each keeps its kind and loses the name.
#: A session name runs over every character IAM allows in it (``,`` included), and a user
#: ARN's whole resource is masked up to the next space, since an IAM path may hold any
#: printable character, quotes included.
_IAM_NAME = r"[\w+=,.@-]+"
_PRINCIPAL_NAME_RES = (
    (re.compile(r"(:assumed-role/[^/\s\"']+/)" + _IAM_NAME), r"\1<session>"),
    (re.compile(r"(:(?:federated-)?user/)\S+"), r"\1<user>"),
    (re.compile(r"(?<![A-Za-z0-9])(AROA[A-Z0-9]{12,}:)" + _IAM_NAME), r"\1<session>"),
)
#: The shape of an AWS secret access key: forty base64 characters standing alone.
_SECRET_KEY_RE = re.compile(r"(?<![A-Za-z0-9/+=])[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+=])")


def masked_for_app(text: str) -> str:
    """AWS's *text* with the owner's account id, who signed in, and a key shape masked.

    For text an app reads about its own host (``hosts_sdk``), after the credential pass:
    the owner sees AWS's own words in full, while an app learns which call failed and
    why, never which account it ran in or who signed in (:data:`_PRINCIPAL_NAME_RES`).
    """
    for pattern, kept in _PRINCIPAL_NAME_RES:
        text = pattern.sub(kept, text)
    text = _SECRET_KEY_RE.sub("<secret>", text)
    return _ACCOUNT_ID_RE.sub("<account>", text)


def kept_text(raw: str) -> str:
    """*raw*, whole, as a job record keeps it: credentials redacted, home paths scrubbed."""
    try:
        text = redact_via_context(raw)
    except PlatformCompositionError:
        return LOG_WITHHELD_PLACEHOLDER
    return scrub_home(text.strip())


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

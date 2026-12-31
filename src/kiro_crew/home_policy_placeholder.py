"""The file that stands for "no security policy" in the data home.

``security_policy.json`` is read-only to a sandboxed process, and on Linux a mount
needs a file to land on, so the launcher creates an absent one in advance with
:data:`PLACEHOLDER` (``sandbox_precreate``). Every reader takes exactly these bytes as
no file (:func:`is_placeholder`): the host stays ungoverned. Any other content is the
operator's policy, one byte more included.

The document is also a valid policy that names no scope, so a build that does not know
the placeholder reads it and starts.

Standard library only: ``mcp_no_openssl`` reads this before the package imports anything.
"""

import os
import stat

PLACEHOLDER = b"""{
  "version": 1,
  "description": "No security policy is set. Kiro Crew made this file; replace it to set one.",
  "boot": {
    "require_sandbox": false,
    "fail_closed": false
  }
}
"""

# O_NONBLOCK: a named pipe at the path answers no instead of holding the reader.
_OPEN_FLAGS = os.O_RDONLY
for _flag in ("O_NOFOLLOW", "O_CLOEXEC", "O_NONBLOCK", "O_BINARY"):
    _OPEN_FLAGS |= getattr(os, _flag, 0)
del _flag


def holds_exactly(path: "str | os.PathLike[str]", content: bytes) -> bool:
    """Whether *path* is a regular file with exactly *content*. Never raises.

    Type, size and bytes are read from one open descriptor, so the answer is about one
    file. A link, a missing or an unreadable file answers ``False``.
    """
    try:
        fd = os.open(path, _OPEN_FLAGS)
    except (OSError, ValueError):
        return False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size != len(content):
            return False
        found = b""
        # One byte past the end, so a file that grew since the fstat is not a match.
        while len(found) <= len(content):
            chunk = os.read(fd, len(content) + 1 - len(found))
            if not chunk:
                break
            found += chunk
        return found == content
    except OSError:
        return False
    finally:
        os.close(fd)


def is_placeholder(path: "str | os.PathLike[str]") -> bool:
    """Whether the policy file at *path* is the placeholder, which means no file."""
    return holds_exactly(path, PLACEHOLDER)

"""Refuse a hook or command-cron script saved with a byte-order mark or CRLF.

On POSIX a script hook and a command cron run their command as ``/bin/sh -c``.
When that command starts a script whose first bytes are a UTF-8 byte-order mark,
the kernel does not see the ``#!`` line and ``/bin/sh`` runs the file itself: a bash
guard runs under ``dash``, its bash-only test fails, and it exits 0, which a
PreToolUse hook reads as a pass. A CR at the end of the first line breaks the
shebang with an error that does not name line endings. Both come from Windows
editors, so the run is refused before the spawn with a message that names the
cause.

Only the command's first word is checked, and only when it is a path (it holds a
``/``) to a regular file. A script run through an interpreter (``bash guard.sh``),
after another command (``cd x && ./guard.sh``) or through a variable
(``$HOME/guard.sh``; only ``~`` is expanded) is not checked.
"""

from __future__ import annotations

import os
import shlex
import stat

UTF8_BOM = b"\xef\xbb\xbf"
HEAD_BYTES = 4096
# How far a first line with no line feed is read; past it the file is not checked.
FIRST_LINE_CAP = 1024 * 1024


def _first_word(command: str) -> str | None:
    """The command's first shell word, without lexing the rest of the line."""
    # punctuation_chars splits `;`, `&&`, `|` and redirections off a word, so
    # `./guard.sh; next` still names `./guard.sh`.
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""  # as shlex.split: a `#` inside a word is not a comment
    try:
        return lexer.get_token()
    except ValueError:
        return None


def line_ending_refusal(command: str, cwd: str | None = None) -> str | None:
    """Why the script ``command`` starts must not run as written, or ``None``.

    ``cwd`` is the directory a relative path is resolved against (the one the
    command runs in); ``None`` uses the gateway's own.
    """
    word = _first_word(command)
    # A bare name is looked up on PATH by the shell, not read from here.
    if not word or "/" not in word:
        return None
    path = os.path.expanduser(word)
    if not os.path.isabs(path):
        try:
            path = os.path.join(cwd or os.getcwd(), path)
        except OSError:  # the gateway's own working directory is gone
            return None
    try:
        # O_NONBLOCK so a FIFO named by the command cannot hold the open.
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        # Read in the gateway, outside the child's sandbox: never a credential file.
        # Judged on the file the descriptor holds, so a symlink swapped after the
        # open cannot point the check at one file and the read at another.
        from kiro_crew.pinned_fs import fd_real_path
        from kiro_crew.security import is_sensitive_path

        opened = fd_real_path(fd)
        if opened is None or is_sensitive_path(opened):
            return None
        head = b""
        # Until the first line feed, so a long first line is checked in full.
        while len(head) < FIRST_LINE_CAP and b"\n" not in head:
            chunk = os.read(fd, HEAD_BYTES)
            if not chunk:
                break
            head += chunk
    except OSError:
        return None
    finally:
        os.close(fd)
    if head.startswith(UTF8_BOM):
        cause = "starts with a UTF-8 byte-order mark (BOM)"
    # A NUL byte on the first line marks a binary header, which can end in a CR.
    elif (
        b"\n" in head and (first := head.split(b"\n", 1)[0]).endswith(b"\r") and b"\0" not in first
    ):
        cause = "has Windows (CRLF) line endings"
    else:
        return None
    return (
        f"Not run: the script {cause}, so /bin/sh would not run it as written. "
        f"Convert it to LF line endings with no BOM (for example with dos2unix): {word}"
    )

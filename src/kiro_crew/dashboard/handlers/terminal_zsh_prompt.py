"""How the dock terminal's own zsh is made to say where each command starts and ends.

zsh takes no code from its environment, so it is started with ``ZDOTDIR`` set to a folder of
ours, ``zsh_start``, whose one file puts the user's ``ZDOTDIR`` back, installs two hooks and
reads the user's own ``.zshenv``. What the hooks say is read by
:mod:`kiro_crew.dashboard.handlers.terminal_bash_prompt`, which Bash and zsh share. This
module holds what only zsh has: a start mark, a count of lines in the end mark, and output
taken from between the two.

An owner of :mod:`kiro_crew.dashboard.handlers.terminal`: callers and tests import and
patch these names through that facade.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.dashboard.handlers.terminal_session import PASTE_OFF

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.terminal_session import _TerminalSession

#: Holds ``.zshenv`` and nothing else; zsh writes nothing there.
_ZSH_START_DIR = Path(__file__).parent / "zsh_start"

#: Our start mark (no status, no count) or end mark: (status, id).
_ZSH_MARK = re.compile(rb"\x1b\]133;(?:C|D;(\d{1,3}));aid=([0-9a-f]{32})\x07")

#: ``PROMPT_SP``: before any hook, zsh writes a ``%`` in standout (``#`` for root), fills the
#: line up and goes back to its start, so an output with no newline at its end stays.
_PROMPT_SP = re.compile(
    rb"(?:\x1b\[[\d;]*m|\x1b\(B|\x0f)+[%#](?:\x1b\[[\d;]*m|\x1b\(B|\x0f)+ +\r *\r"
)

#: A terminal device in a command's text. For ``>log >/dev/tty`` zsh copies the output with a
#: helper that it does not wait for, so the last of it can come after the end mark.
_ZSH_TERMINAL = re.compile(rb"/dev/(?:tty|pts|std|fd)|/proc/")


def is_zsh(shell: str) -> bool:
    return os.path.basename(shell) == "zsh"


def _zsh_start_env(shell: str, token: str, env: Mapping[str, str]) -> dict[str, str]:
    """What to add to *env* so that zsh reads our start file first. It reads files, so it is
    not for the event loop. Nothing when our file cannot be read, since zsh would then find
    none of the user's files either, or when :func:`_moves_zdotdir` says so.

    The user's own ``ZDOTDIR`` travels with *token*, as unset is not the same as empty. The
    start file takes both out of the environment before it reads any file of the user's.
    """
    if not os.access(_ZSH_START_DIR / ".zshenv", os.R_OK) or _moves_zdotdir(shell):
        return {}
    own = env.get("ZDOTDIR")
    return {
        "ZDOTDIR": str(_ZSH_START_DIR),
        "_KIROCREW_ZSH": f"{token}:0" if own is None else f"{token}:1:{own}",
    }


def _moves_zdotdir(shell: str) -> bool:
    """Whether the system start file that *shell* reads before ours may choose the user's
    folder, which it may do only when ``ZDOTDIR`` is not set: it names that, reads another
    file or none (``unsetopt rcs``), or is compiled. True when it cannot be told.

    Which file that is was fixed when *shell* was built, and is a plain text in the program.
    """
    try:
        found = re.findall(rb"(?<![^\0])/[^\0]*zshenv(?=\0)", Path(shell).read_bytes())
        for path in {Path(os.fsdecode(name)) for name in found}:
            if path.with_name(path.name + ".zwc").exists():
                return True
            if path.exists():
                text = re.sub(rb"(?m)^\s*#.*$", b"", path.read_bytes())
                if re.search(rb"ZDOTDIR|(?i:rcs)|\b(?:source|eval|set)\b|(?<!\S)\.\s", text):
                    return True
    except OSError:
        return True
    return not found


def _zsh_output(sess: _TerminalSession, at: int, said: bytes) -> bytes | None:
    """The run's output up to its end mark at offset *at*: what each command printed, one
    after the other, without prompts, the lines as typed or what a prompt hook printed. None
    when that cannot be told: the mark then counts for nothing.

    *said* is not in the scrollback yet. A blank line or one zsh refuses has no start mark;
    its error is all there is behind the editor's own "off" mark, so without paste marks no
    mark counts. ``run_cut`` says that some output was let go.
    """
    limit = 50 * 1024  # as much as the scrollback holds
    last, _, kept = sess.run_end or (sess.run_output_from or 0, None, b"")
    start, sess.run_said_from = sess.run_said_from, None
    held = bytes(sess.scrollback + said)
    size = at - (last if start is None else start)
    text = held[-size:] if size > 0 else b""
    fills = list(_PROMPT_SP.finditer(text))
    if not fills or not sess.run_output_accepted:
        return None
    text = text[: fills[-1].start()]
    if start is None:
        off = text.rfind(PASTE_OFF)
        if off < 0:
            return None
        text = re.sub(rb"\A\r*\n", b"", text[off + len(PASTE_OFF) :])
    if kept and text and not kept.endswith(b"\n"):
        kept += b"\r\n"
    sess.run_cut = sess.run_cut or size > len(held) or len(kept) + len(text) > limit
    return (kept + text)[-limit:]

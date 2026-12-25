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

#: Our start mark (no status, no count) or end mark: (status, id, lines).
_ZSH_MARK = re.compile(
    rb"\x1b\]133;(?:C;aid=(?=[0-9a-f]{32}\x07)|D;(\d{1,3});aid=(?=[0-9a-f]{32};n=))"
    rb"([0-9a-f]{32})(?:;n=(\d{1,7}))?\x07"
)

#: ``PROMPT_SP``: before any hook, zsh fills the line up and goes back to its start, so an
#: output with no newline at its end stays. A mark in standout goes first, by default ``%``
#: (``#`` for root).
_PROMPT_SP = re.compile(
    rb"(?:\x1b\[[\d;]*m|\x1b\(B|\x0f)+[%#](?:\x1b\[[\d;]*m|\x1b\(B|\x0f)+ *\r ?\r"
)

#: The output kept of one run, as much as the scrollback holds.
_KEPT_MAX = 50 * 1024


def is_zsh(shell: str) -> bool:
    return os.path.basename(shell) == "zsh"


def _zsh_start_env(token: str, env: Mapping[str, str]) -> dict[str, str]:
    """What to add to *env* so that zsh reads our start file first, or nothing when the
    file cannot be read: zsh would then find none of the user's files either.

    The user's own ``ZDOTDIR`` travels with *token*, as unset is not the same as empty. The
    start file takes both out of the environment before it reads any file of the user's.
    """
    if not os.access(_ZSH_START_DIR / ".zshenv", os.R_OK):
        return {}
    own = env.get("ZDOTDIR")
    return {
        "ZDOTDIR": str(_ZSH_START_DIR),
        "_KIROCREW_ZSH": f"{token}:0" if own is None else f"{token}:1:{own}",
    }


def _zsh_output(sess: _TerminalSession, at: int, said: bytes) -> bytes:
    """The run's output up to its end mark at offset *at*: what each command printed, one
    after the other, without prompts, the lines as typed or what a prompt hook printed.

    *said* is not in the scrollback yet. A line zsh refuses has no start mark; its error is
    all there is behind the editor's own "off" mark. ``run_cut`` says that some was let go.
    """
    last, _, kept = sess.run_end or (sess.run_output_from or 0, None, b"")
    start, sess.run_said_from = sess.run_said_from, None
    held = bytes(sess.scrollback + said)
    size = at - (last if start is None else start)
    text = held[-size:] if size > 0 else b""
    if start is None:
        off = text.rfind(PASTE_OFF)
        text = re.sub(rb"\A\r*\n", b"", text[off + len(PASTE_OFF) :]) if off >= 0 else text
    ends = list(_PROMPT_SP.finditer(text))
    # With ``PROMPT_EOL_MARK`` set to nothing only the fill is there.
    text = text[: ends[-1].start()] if ends else re.sub(rb" *\r ?\r\Z", b"", text)
    if kept and text and not kept.endswith(b"\n"):
        kept += b"\r\n"
    sess.run_cut = sess.run_cut or size > len(held) or len(kept) + len(text) > _KEPT_MAX
    return (kept + text)[-_KEPT_MAX:]

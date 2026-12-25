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

#: The files zsh reads before ours. One that names ``ZDOTDIR`` may choose the user's folder
#: by whether it is set, so ours must not be there then.
_SYSTEM_ZSHENV = (Path("/etc/zshenv"), Path("/etc/zsh/zshenv"))

#: Our start mark (no status, no count) or end mark: (status, id, lines, end-of-line bytes).
_ZSH_MARK = re.compile(
    rb"\x1b\]133;(?:C;aid=(?=[0-9a-f]{32}\x07)|D;(\d{1,3});aid=(?=[0-9a-f]{32};n=))"
    rb"([0-9a-f]{32})(?:;n=(\d{1,7});e=(\d{0,3}))?\x07"
)

#: ``PROMPT_SP``: before any hook, zsh writes ``PROMPT_EOL_MARK``, fills the line up and goes
#: back to its start, so an output with no newline at its end stays.
_PROMPT_SP = re.compile(rb" +\r *\r")

#: The output kept of one run, as much as the scrollback holds.
_KEPT_MAX = 50 * 1024


def is_zsh(shell: str) -> bool:
    return os.path.basename(shell) == "zsh"


def _zsh_start_env(token: str, env: Mapping[str, str]) -> dict[str, str]:
    """What to add to *env* so that zsh reads our start file first. Nothing when that file
    cannot be read, since zsh would then find none of the user's files either, or when the
    system's own start file deals with ``ZDOTDIR``.

    The user's own ``ZDOTDIR`` travels with *token*, as unset is not the same as empty. The
    start file takes both out of the environment before it reads any file of the user's.
    """
    if not os.access(_ZSH_START_DIR / ".zshenv", os.R_OK):
        return {}
    for path in _SYSTEM_ZSHENV:
        try:
            if b"ZDOTDIR" in path.read_bytes():
                return {}
        except OSError:
            pass  # not there, or not for us to read: zsh cannot read it either
    own = env.get("ZDOTDIR")
    return {
        "ZDOTDIR": str(_ZSH_START_DIR),
        "_KIROCREW_ZSH": f"{token}:0" if own is None else f"{token}:1:{own}",
    }


def _zsh_copies(data: bytes) -> bool:
    """Whether a command in *data* sends one output to two places (``>log >&1``). zsh copies
    it with a helper that it does not wait for, so the last of it can come after the prompt."""
    for command in re.split(rb"[;\r\n]|&&|(?<!>)\|", data):
        # The number before ``>``, if it is a word of its own: which output is sent.
        sent = re.findall(rb"(?<![>=-])(?:(?<![^\s;|&(){}])(\d))?>", command)
        if len(sent) != len({number or b"1" for number in sent}):
            return True
    return False


def _zsh_output(sess: _TerminalSession, at: int, said: bytes, eol: int | None) -> bytes:
    """The run's output up to its end mark at offset *at*: what each command printed, one
    after the other, without prompts, the lines as typed or what a prompt hook printed.

    *said* is not in the scrollback yet. *eol*: how long zsh's end-of-line mark before the
    fill is, None when it writes neither. A blank line or one zsh refuses has no start mark;
    its error is all there is behind the editor's own "off" mark. Without that mark too
    nothing tells where the error starts, so ``run_exact`` goes and the run's output is read
    as any other shell's. ``run_cut`` says that some was let go.
    """
    last, _, kept = sess.run_end or (sess.run_output_from or 0, None, b"")
    start, sess.run_said_from = sess.run_said_from, None
    held = bytes(sess.scrollback + said)
    size = at - (last if start is None else start)
    text = held[-size:] if size > 0 else b""
    if start is None:
        off = text.rfind(PASTE_OFF)
        sess.run_exact = sess.run_exact and off >= 0
        text = re.sub(rb"\A\r*\n", b"", text[off + len(PASTE_OFF) :])
    if not sess.run_exact:
        return held
    fills = [] if eol is None else list(_PROMPT_SP.finditer(text))
    if fills:
        text = text[: max(0, fills[-1].start() - (eol or 0))]
    if kept and text and not kept.endswith(b"\n"):
        kept += b"\r\n"
    sess.run_cut = sess.run_cut or size > len(held) or len(kept) + len(text) > _KEPT_MAX
    return (kept + text)[-_KEPT_MAX:]

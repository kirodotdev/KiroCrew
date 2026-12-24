"""What the dock terminal's own Bash says at its prompt: that it is ready, and that a
command has ended.

A login Bash runs an inherited ``PROMPT_COMMAND`` after its profile files and before
every prompt. :func:`_bash_ready_env` builds that environment. The first run prints the
readiness marker; every later one prints an end mark, OSC 133 ``D`` with the last
command's exit status and an id only this tab's shell knows. :func:`_take_end_marks`
takes those marks out of the output as it is read, so the id reaches no client, no
scrollback and no chat, and :func:`_note_end_mark` keeps what a run needs of them.

An owner of :mod:`kiro_crew.dashboard.handlers.terminal`: callers and tests import and
patch these names through that facade.
"""

from __future__ import annotations

import os
import re
import signal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.terminal_session import _TerminalSession

#: Holds the code the prompt line runs: the setup at first, then the end mark's function.
_PROMPT_CODE_VAR = "_KIROCREW_PROMPT"
#: Our line in ``PROMPT_COMMAND``. It stays there. A nested shell that inherits it finds
#: the variable unset and does nothing. The redirection keeps it silent under ``set -x``.
_PROMPT_LINE = f'{{ builtin eval "${{{_PROMPT_CODE_VAR}-}}"; }} 2>/dev/null'

#: Bash 3.2 (macOS) must parse this. ``%(line)s`` holds no single quote.
_PROMPT_SETUP = r"""_kirocrew_end() {
builtin local s="$?" j b= r
r=$s
if [[ "${PROMPT_COMMAND-}" != '%(line)s'* ]]; then r=${STARSHIP_CMD_STATUS-${__bp_last_ret_value-}}; fi
case $- in *u*) j=$(builtin set +u; builtin printf %%s "$!");; *) j=$!;; esac
if [[ "$j" != "$_kirocrew_job" ]]; then
_kirocrew_job=$j
if builtin kill -0 "$j" || [[ -n "$(builtin jobs -rp)" ]]; then b=';bg'; fi
fi
builtin printf '\033]133;D;%%s;aid=%(aid)s%%s\007' "$r" "$b"
if [[ $- == *e* || "${PROMPT_COMMAND-}" == '%(line)s' ]]; then builtin return 0; fi
builtin return "$s"
}
case $- in *u*) _kirocrew_job=$(builtin set +u; builtin printf %%s "$!");; *) _kirocrew_job=$!;; esac
%(var)s=_kirocrew_end
builtin export -n %(var)s _kirocrew_job
builtin export -fn _kirocrew_end
if [[ "${PROMPT_COMMAND-}" == '%(line)s' && -z "${PROMPT_COMMAND[1]+x}" ]]; then
builtin export -n PROMPT_COMMAND
fi
builtin printf '\033]697;KiroCrewReady;%(token)s\007'"""


def _bash_ready_env(token: str, end_id: str) -> dict[str, str]:
    """Environment that makes a real login Bash report readiness, then each command's end.

    Bash reads an ``--init-file`` only when it is *not* a login shell, so this cannot
    ride an injected rc file without giving up ``-l``, and that breaks the profile
    chain: ``shopt -q login_shell`` is then false, so every profile stanza guarded on
    login-ness silently no-ops and the user's environment never loads.

    A profile that APPENDS to ``PROMPT_COMMAND`` keeps our line in front, as text or as
    element zero of an array (Bash 5.1+; systemd's ``/etc/profile.d`` does it on every
    login shell). What follows it in the same text still sees the command's ``$?``, but
    not its ``PIPESTATUS``. A tool that runs our line after its own code (starship,
    bash-preexec) can have changed ``$?`` by then, so the mark carries the status that
    tool kept, or none. A profile that ASSIGNS it drops our line, and the readiness
    marker with it: that session's barrier never opens and the client's bounded timeout
    reports the failure without writing. That is deliberate. Releasing on inferred
    progress instead risks handing a queued command to a profile that still reads input.
    When it is assigned later, the marks stop and ``terminal_run_output`` falls back to
    what the terminal shows.

    One case is NOT fail-closed: a profile that installs its own hook only when the
    variable looks unset (``[ -z "$PROMPT_COMMAND" ]``, as the RHEL-family
    ``/etc/bashrc`` does for its terminal title) sees our line and skips its own. Every
    carrier a login shell inherits is visible to the profile chain, and those that are
    not (``BASH_ENV``, ``ENV``, ``INPUTRC``) do not run after it.

    A ``PROMPT_COMMAND`` exported into the gateway's own environment is kept verbatim
    after ours: ``history -a`` there is what keeps concurrent shells from overwriting
    each other's history. The variable stays exported for it, and for a profile's
    addition; our line in it holds no id.

    The setup unexports the id before the first prompt, after ``set -a`` could have
    exported it, so no program the user runs inherits it. Bash itself restores ``$?``,
    ``$_`` and ``PIPESTATUS`` for the prompt.
    """
    inherited = os.environ.get("PROMPT_COMMAND") or ""
    return {
        _PROMPT_CODE_VAR: _PROMPT_SETUP
        % {"aid": end_id, "token": token, "line": _PROMPT_LINE, "var": _PROMPT_CODE_VAR},
        # Blankness is tested on a stripped copy, but the value carried is the raw one:
        # trailing whitespace can be escaped, and stripping it changes the command.
        "PROMPT_COMMAND": f"{_PROMPT_LINE}\n{inherited}" if inherited.strip() else _PROMPT_LINE,
    }


_END_MARK_HEAD = b"\x1b]133;D;"
#: Longer than any end mark, so a held tail that is none is let go.
_END_MARK_MAX = 80


def _take_end_marks(
    sess: _TerminalSession, data: bytes
) -> tuple[bytes, list[tuple[int, int | None, bool]]]:
    """*data* without this tab's end marks, and each one's (offset in it, exit status if
    known, whether a job was left in the background).

    A mark split over two reads is held back until the rest arrives, so the client may
    get the start of an escape sequence one read later.
    """
    if not sess.end_mark_id:
        return data, []
    data, sess.end_mark_held = sess.end_mark_held + data, b""
    out, marks = bytearray(), []
    at = 0
    pattern = rb"\x1b\]133;D;(\d{0,3});aid=" + sess.end_mark_id.encode("ascii") + rb"(;bg)?\x07"
    for mark in re.finditer(pattern, data):
        out += data[at : mark.start()]
        at = mark.end()
        marks.append((len(out), int(mark[1]) if mark[1] else None, mark[2] is not None))
    rest = data[at:]
    esc = rest.rfind(b"\x1b")
    tail = rest[esc:] if esc >= 0 else b""
    head = _END_MARK_HEAD[: len(tail)]
    if tail and tail.startswith(head) and b"\x07" not in tail and len(tail) < _END_MARK_MAX:
        sess.end_mark_held = tail
        rest = rest[:esc]
    return bytes(out + rest), marks


def _note_end_mark(sess: _TerminalSession, at: int, status: int | None, background: bool) -> None:
    """Keep the end mark at output offset *at* for the tab's run.

    Bash writes one mark for each complete command, a blank or comment line included,
    so a run of N lines never writes more than N; a later one is another command's.
    """
    sess.run_took_line = False
    if sess.run_marks >= sess.run_lines:
        return
    if sess.run_suspended and status in (None, 128 + signal.SIGTSTP):
        # Ctrl-Z: the command is suspended, and no later mark is surely its own.
        sess.run_end, sess.run_lines = None, 0
        return
    sess.run_marks += 1
    sess.run_end = (at, status)
    sess.run_background = sess.run_background or background


def run_marked_end(sess: _TerminalSession, *, quiet: bool) -> bool:
    """Whether the tab's own end marks say that the run is over.

    One mark for each line sent: every line is done. Fewer, as for a loop over several
    lines: only once the line editor reads a new line after the last mark, has taken
    none since, and the output is *quiet* (its paste marks say so, Bash 5.1+).
    """
    if sess.run_end is None:
        return False
    if sess.run_marks >= sess.run_lines:
        return True
    return quiet and sess.run_editor_reading and not sess.run_took_line

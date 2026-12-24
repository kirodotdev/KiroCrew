"""What the dock terminal's own Bash says at its prompt: that it is ready, and that a
command has ended.

A login Bash runs an inherited ``PROMPT_COMMAND`` after its profile files and before
every prompt. :func:`_bash_ready_env` builds that environment. The first run makes an id
only this shell knows, says it once, and prints the readiness marker; every later one
prints an end mark, OSC 133 ``D`` with the last command's exit status and that id.
:func:`_take_end_marks` takes all of it but the readiness marker out of the output as it
is read, so the id reaches no client, no scrollback and no chat, and
:func:`_note_end_mark` keeps what a run needs of the marks.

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
_PROMPT_HEAD = f'{{ builtin eval "${{{_PROMPT_CODE_VAR}-'
_PROMPT_TAIL = '}"; } 2>/dev/null'
#: Our line in ``PROMPT_COMMAND``. It stays there. A nested shell that inherits it finds
#: the variable unset and does nothing. The redirection keeps it silent under ``set -x``.
_PROMPT_LINE = _PROMPT_HEAD + _PROMPT_TAIL
#: The same in front of an inherited command: in a nested shell it hands ``$?`` on. Not
#: under ``set -e``, where a failing command at the prompt would end that shell.
_PROMPT_LINE_BEFORE = _PROMPT_HEAD + r"case \$- in *e*) ;; *) (exit \$?);; esac" + _PROMPT_TAIL

#: Bash 3.2 (macOS) must parse this. ``%(line)s`` and ``%(head)s`` hold no single quote.
#: The marks go to the terminal itself: ``exec >file`` may have moved the shell's output.
_PROMPT_SETUP = r"""_kirocrew_end() {
builtin local s="$1" r="$1" j b=
if [[ "${PROMPT_COMMAND-}" != '%(head)s'* ]]; then r=${STARSHIP_CMD_STATUS-${__bp_last_ret_value-}}; fi
case $- in *u*) j=$(builtin set +u; builtin printf %%s "$!");; *) j=$!;; esac
if [[ "$j" != "$_kirocrew_job" ]]; then
if builtin kill -0 "$j" || [[ -n "$(builtin jobs -rp)" ]]; then b=';bg'; fi
fi
builtin printf '\033]133;D;%%s;aid=%%s%%s\007' "$r" "$_kirocrew_id" "$b" >/dev/tty
if [[ -n "$2" || $- == *e* || "${PROMPT_COMMAND-}" == '%(line)s' ]]; then builtin return 0; fi
builtin return "$s"
}
case $- in *u*) _kirocrew_job=$(builtin set +u; builtin printf %%s "$!");; *) _kirocrew_job=$!;; esac
_kirocrew_id=$(builtin command od -An -v -N16 -tx1 /dev/urandom)
_kirocrew_id=${_kirocrew_id//[!0-9a-f]/}
%(var)s='case $? in 0) _kirocrew_end 0 "";; *) _kirocrew_end "$?" "$(builtin trap -p ERR)";; esac'
if [[ ${#_kirocrew_id} != 32 ]]; then builtin unset %(var)s; fi
builtin export -n %(var)s _kirocrew_job _kirocrew_id
builtin export -fn _kirocrew_end
if [[ "${PROMPT_COMMAND-}" == '%(line)s' && -z "${PROMPT_COMMAND[1]+x}" ]]; then
builtin export -n PROMPT_COMMAND
fi
builtin printf '\033]697;KiroCrewEnd;%(token)s;%%s\007' "$_kirocrew_id" >/dev/tty
builtin printf '\033]697;KiroCrewReady;%(token)s\007'"""


def _bash_ready_env(token: str) -> dict[str, str]:
    """Environment that makes a real login Bash report readiness, then each command's end.

    Bash reads an ``--init-file`` only when it is *not* a login shell, so this cannot
    ride an injected rc file without giving up ``-l``, and that breaks the profile
    chain: ``shopt -q login_shell`` is then false, so every profile stanza guarded on
    login-ness silently no-ops and the user's environment never loads.

    A profile that APPENDS to ``PROMPT_COMMAND`` keeps our line in front, as text or as
    element zero of an array (Bash 5.1+; systemd's ``/etc/profile.d`` does it on every
    login shell). What follows it in the same text still sees the command's ``$?``, but
    not its ``PIPESTATUS``; with an ``ERR`` trap set it sees 0, since handing on a failure
    would fire that trap. A tool that runs our line after its own code (starship,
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

    The shell makes the id itself, so it is in no environment, not even ``/proc``'s; the
    setup unexports what ``set -a`` could have exported. Without ``od`` or a controlling
    terminal there are no marks. Bash itself restores ``$?``, ``$_`` and ``PIPESTATUS``
    for the prompt.
    """
    inherited = os.environ.get("PROMPT_COMMAND") or ""
    return {
        _PROMPT_CODE_VAR: _PROMPT_SETUP
        % {"token": token, "line": _PROMPT_LINE, "head": _PROMPT_HEAD, "var": _PROMPT_CODE_VAR},
        # Blankness is tested on a stripped copy, but the value carried is the raw one:
        # trailing whitespace can be escaped, and stripping it changes the command.
        "PROMPT_COMMAND": (
            f"{_PROMPT_LINE_BEFORE}\n{inherited}" if inherited.strip() else _PROMPT_LINE
        ),
    }


#: Longer than anything taken out, so a held tail that is none of it is let go.
_END_MARK_MAX = 100


def _take_end_marks(
    sess: _TerminalSession, data: bytes
) -> tuple[bytes, list[tuple[int, int | None, bool]]]:
    """*data* without this tab's end marks, and each one's (offset in it, exit status if
    known, whether a job still runs in the background).

    The shell says its id once, before it is ready, and that is taken out too. What is
    split over two reads is held back until the rest arrives, so the client may get the
    start of an escape sequence one read later (:func:`_give_back_held` at the end).
    """
    if not sess.end_mark_token:
        return data, []
    data, sess.end_mark_held = sess.end_mark_held + data, b""
    if not sess.shell_ready:
        # Not after it: the readiness marker, which stays in the output, has the token.
        head = b"\x1b]697;KiroCrewEnd;" + sess.end_mark_token.encode("ascii") + b";"
        for said in re.finditer(re.escape(head) + rb"([0-9a-f]{32})\x07", data):
            sess.end_mark_id = said[1].decode("ascii")
            data = data.replace(said[0], b"")
        return _hold_back(sess, data, head), []
    if not sess.end_mark_id:
        return data, []
    out, marks = bytearray(), []
    at = 0
    pattern = rb"\x1b\]133;D;(\d{0,3});aid=" + sess.end_mark_id.encode("ascii") + rb"(;bg)?\x07"
    for mark in re.finditer(pattern, data):
        out += data[at : mark.start()]
        at = mark.end()
        marks.append((len(out), int(mark[1]) if mark[1] else None, mark[2] is not None))
    return bytes(out + _hold_back(sess, data[at:], b"\x1b]133;D;")), marks


def _hold_back(sess: _TerminalSession, data: bytes, head: bytes) -> bytes:
    """*data* without an unfinished sequence that begins as *head*, kept for the next read."""
    esc = data.rfind(b"\x1b")
    tail = data[esc:] if esc >= 0 else b""
    begins = tail.startswith(head[: len(tail)])
    if not tail or not begins or b"\x07" in tail or len(tail) >= _END_MARK_MAX:
        return data
    sess.end_mark_held = tail
    return data[:esc]


def _give_back_held(sess: _TerminalSession) -> bytes:
    """What was held back, once the shell writes no more: it was no mark."""
    held, sess.end_mark_held, sess.end_mark_token = sess.end_mark_held, b"", ""
    return held


def _note_end_mark(sess: _TerminalSession, at: int, status: int | None, background: bool) -> None:
    """Keep the end mark at output offset *at* for the tab's run.

    Bash writes one mark for each complete command, a blank or comment line included,
    so a run of N lines never writes more than N; a later one is another command's.
    *background* is the state now, so a ``wait`` on a later line clears it.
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
    sess.run_background = background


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


def _settle_run_end(sess: _TerminalSession) -> None:
    """The user types while the shell reads a line: marks from here on are for that.

    A run whose marks so far do not say that it is over is then never ended by one, so a
    later command cannot stand in for it.
    """
    if sess.run_marks and sess.run_marks < sess.run_lines:
        if run_marked_end(sess, quiet=True):
            sess.run_lines = sess.run_marks
        else:
            sess.run_end, sess.run_lines = None, 0

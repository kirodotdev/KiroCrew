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
from typing import TYPE_CHECKING

from kiro_crew.dashboard.handlers.terminal_session import run_editor_open

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.terminal_session import _TerminalSession

#: Holds the code the prompt line runs: the setup at first, then the end mark's function.
_PROMPT_CODE_VAR = "_KIROCREW_PROMPT"
#: Our line in ``PROMPT_COMMAND``. It stays there. A nested shell that inherits it finds
#: the variable unset and only hands ``$?`` on. The redirection keeps it silent under
#: ``set -x``. Before ``&&``, inside the ``eval`` and after it, a status that is not 0
#: fires no ``ERR`` trap and ends no ``set -e`` shell, and it is still what the line
#: leaves for whatever follows it.
_PROMPT_LINE = (
    f'{{ builtin eval "${{{_PROMPT_CODE_VAR}-(exit \\$?)}} && builtin :" && builtin :; }}'
    " 2>/dev/null"
)

#: Bash 3.2 (macOS) must parse this. ``%(line)s`` holds no single quote. The marks go to
#: the terminal itself: ``exec >file`` may have moved the shell's output. No mark is
#: written where the user would notice how: a ``RETURN`` trap that functions inherit
#: (``set -T``), and a trace sent to a file of its own (``BASH_XTRACEFD``).
_PROMPT_SETUP = r"""_kirocrew_end() {
builtin local _kirocrew_s="$1" _kirocrew_r="$1" _kirocrew_j _kirocrew_b= || builtin return "$1"
if [[ "${PROMPT_COMMAND-}" != '%(line)s'* ]]; then
_kirocrew_r=${STARSHIP_CMD_STATUS-${__bp_last_ret_value-}}
fi
case $- in *u*) builtin set +u; _kirocrew_j=$!; builtin set -u;; *) _kirocrew_j=$!;; esac
if [[ "$_kirocrew_j" != "$_kirocrew_job" ]]; then
_kirocrew_b=$(builtin jobs -rp)
_kirocrew_b=${_kirocrew_b##*$'\n'}
case $'\n'"$_kirocrew_jobs"$'\n' in *$'\n'"$_kirocrew_b"$'\n'*) _kirocrew_b=;; esac
_kirocrew_b=${_kirocrew_b:+;bg=$_kirocrew_b}
fi
builtin printf '\033]133;D;%%s;aid=%%s%%s\007' "$_kirocrew_r" "$_kirocrew_id" "$_kirocrew_b" >/dev/tty
builtin return "$_kirocrew_s"
}
case $- in *u*) builtin set +u; _kirocrew_job=$!; builtin set -u;; *) _kirocrew_job=$!;; esac
_kirocrew_jobs=$(builtin jobs -rp)
%(var)s='(exit "$?")'
if [[ -z "${BASH_XTRACEFD-}" ]] &&
_kirocrew_id=$(builtin command od -An -v -N16 -tx1 /dev/urandom) &&
_kirocrew_id=${_kirocrew_id//[!0-9a-f]/} && [[ ${#_kirocrew_id} == 32 ]] &&
builtin printf '\033]697;KiroCrewEnd;%(token)s;%%s\007' "$_kirocrew_id" >/dev/tty
then %(var)s='case $-${BASH_XTRACEFD+F} in *T*|*x*F) (exit "$?") && builtin :;; *) _kirocrew_end "$?" && builtin :;; esac'
fi
builtin export -n %(var)s _kirocrew_job _kirocrew_jobs _kirocrew_id
builtin export -fn _kirocrew_end
if [[ "${PROMPT_COMMAND-}" == '%(line)s' && -z "${PROMPT_COMMAND[1]+x}" ]]; then
builtin export -n PROMPT_COMMAND
fi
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

    The shell makes the id itself, so it is in no environment, not even ``/proc``'s; the
    setup unexports what ``set -a`` could have exported. Without ``od`` or a controlling
    terminal there are no marks. Bash itself restores ``$?``, ``$_`` and ``PIPESTATUS``
    for the prompt.
    """
    # A gateway started from a dock tab inherits our line; twice, it would mark twice.
    inherited = re.sub(
        re.escape(_PROMPT_LINE) + r"[ \t]*;?\n?", "", os.environ.get("PROMPT_COMMAND") or ""
    )
    return {
        _PROMPT_CODE_VAR: _PROMPT_SETUP
        % {"token": token, "line": _PROMPT_LINE, "var": _PROMPT_CODE_VAR},
        # Blankness is tested on a stripped copy, but the value carried is the raw one:
        # trailing whitespace can be escaped, and stripping it changes the command.
        "PROMPT_COMMAND": f"{_PROMPT_LINE}\n{inherited}" if inherited.strip() else _PROMPT_LINE,
    }


#: Longer than anything taken out, so a held tail that is none of it is let go.
_END_MARK_MAX = 100


def _take_end_marks(
    sess: _TerminalSession, data: bytes
) -> tuple[bytes, list[tuple[int, int | None, int]]]:
    """*data* without this tab's end marks, and each one's (offset in it, exit status if
    known, the newest job that still runs in the background or 0).

    The shell says its id once, just before it is ready, and that is taken out too. What is
    split over two reads is held back until the rest arrives, so the client may get the
    start of an escape sequence one read later (:func:`_give_back_held` at the end).
    """
    if not sess.end_mark_token:
        return data, []
    data, sess.end_mark_held = sess.end_mark_held + data, b""
    said_head = b"\x1b]697;KiroCrewEnd;" + sess.end_mark_token.encode("ascii") + b";"
    # Where readiness begins in *data*; before it when its start came in an earlier read.
    marker, probe = sess.ready_marker, bytes(sess.ready_probe)
    found = (probe + data).find(marker) if marker else -1
    for said in re.finditer(re.escape(said_head) + rb"([0-9a-f]{32})\x07", data):
        data = data.replace(said[0], b"")
        if sess.shell_ready or 0 <= found < len(probe) + said.start():
            # The shell says it once, just before it is ready. A second word, or one that
            # comes later, is another's: no mark can be trusted, so none is.
            sess.end_mark_id, sess.run_end, sess.run_lines = "", None, 0
        else:
            sess.end_mark_id = said[1].decode("ascii")
    out, marks = bytearray(), []
    at = 0
    # One whose id is not trusted is taken out too, and counts for nothing.
    for mark in re.finditer(
        rb"\x1b\]133;D;(\d{0,3});aid=([0-9a-f]{32})(?:;bg=(\d{1,10}))?\x07", data
    ):
        out += data[at : mark.start()]
        at = mark.end()
        if mark[2].decode("ascii") == sess.end_mark_id:
            marks.append((len(out), int(mark[1]) if mark[1] else None, int(mark[3] or 0)))
    return bytes(out + _hold_back(sess, data[at:], b"\x1b]133;D;", said_head)), marks


def _hold_back(sess: _TerminalSession, data: bytes, *heads: bytes) -> bytes:
    """*data* without an unfinished sequence that begins as one of *heads*, kept for the
    next read."""
    esc = data.rfind(b"\x1b")
    tail = data[esc:] if esc >= 0 else b""
    begins = any(tail.startswith(head[: len(tail)]) for head in heads)
    if not tail or not begins or b"\x07" in tail or len(tail) >= _END_MARK_MAX:
        return data
    sess.end_mark_held = tail
    return data[:esc]


def _give_back_held(sess: _TerminalSession) -> bytes:
    """What was held back, once the shell writes no more: it was no mark."""
    held, sess.end_mark_held, sess.end_mark_token = sess.end_mark_held, b"", ""
    return held


def _note_end_mark(sess: _TerminalSession, at: int, status: int | None, job: int) -> None:
    """Keep the end mark at output offset *at* for the tab's run.

    Bash writes one mark for each complete command, a blank or comment line included,
    so a run of N lines never writes more than N; a later one is another command's.
    *job* is the state now, so a ``wait`` on a later line clears it.
    """
    sess.run_took_line = False
    if sess.run_marks >= sess.run_lines:
        return
    if sess.run_suspended:
        # Ctrl-Z may have left the command suspended, whatever the line's status is
        # (`x; echo` goes on to the echo), and no later mark is surely its own.
        sess.run_end, sess.run_lines = None, 0
        return
    sess.run_marks += 1
    sess.run_end = (at, status)
    printed = sess.scrollback[-max(at - (sess.run_output_from or 0), 1) :]
    sess.run_end_held = bytes(printed) if at > (sess.run_output_from or 0) else b""
    # Bash says "[1] 4321" as it starts a job. One the run did not say was started by a
    # prompt hook. What the scrollback let go may have said it.
    let_go = len(sess.run_end_held) < at - (sess.run_output_from or 0)
    said = re.search(rb"\[\d+\] %d\b" % job, sess.run_end_held) if job else None
    sess.run_background = bool(job) and (let_go or said is not None)


def run_marked_end(sess: _TerminalSession, *, quiet: bool) -> bool:
    """Whether the tab's own end marks say that the run is over.

    One mark for each line sent: every line is done. Fewer, as for a loop over several
    lines: only once the line editor reads a new line after the last mark and has taken
    none since (its paste marks say so, Bash 5.1+). Either way once the output is
    *quiet*: what goes through a reader (``x > >(tee log)``) comes after the mark. A job
    left behind may never be quiet, and typing ends what is read, so neither waits.
    """
    if sess.run_end is None:
        return False
    if sess.run_marks >= sess.run_lines:
        return quiet or sess.run_background or sess.run_output_next is not None
    return quiet and sess.run_editor_reading and not sess.run_took_line


def _settle_run_end(sess: _TerminalSession, data: bytes) -> None:
    """The user types *data* into the tab: may later marks still be the run's?

    Typed while a command runs, it is that command's answer or a line for later, so the
    next mark is still the run's. That says nothing of the last of several lines. Typed
    while the shell's line editor reads, it is most likely a command of its own: Bash can
    be back there with no mark (``!x``: event not found). A run that is not over by then
    is never ended by a mark, so no later command stands in for it.
    """
    if sess.run_marks >= sess.run_lines:
        return
    reading = run_editor_open(sess)
    if reading and run_marked_end(sess, quiet=True):
        sess.run_lines = sess.run_marks
    elif reading or (sess.run_lines > 1 and (b"\r" in data or b"\n" in data)):
        sess.run_end, sess.run_lines = None, 0

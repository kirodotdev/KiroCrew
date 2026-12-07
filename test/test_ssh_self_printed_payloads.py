"""A script that ``echo`` only prints to the terminal is not read as one that runs.

The descent reads every ``bash -c`` script on a line, folded, so a verb split over a
``\\``-newline inside it is found. A script that is an argument of ``echo`` runs nowhere when
the line gives its output no way to a shell: no substitution, pipe, redirect, group or
compound command anywhere on it, and no other command that can change what ``echo`` is.
Then the line reads as it does on main, with or without other plain commands beside the
``echo``. Any line that is less certain keeps the descent and is refused. ``printf`` is
never skipped this way: ``printf -v`` assigns a variable (``PS4``, which ``set -x`` then
runs), so a line with a ``printf`` beside other commands is read whole.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

_RULE = "sandbox-escape-ssh-self"
_L = "local" + "host"
#: A script whose second line is an ssh glob split by a line continuation.
_S = "'true\ns?\\\nh %s id'" % _L
_P = "bash -c " + _S

# The print reaches only the terminal: allowed, the verdict main gives.
_ALLOWED = {
    "after_true": "true; echo %s" % _P,
    "after_cd": "cd /tmp; echo %s" % _P,
    "after_ls": "ls; echo %s" % _P,
    "after_pwd_and": "pwd && echo %s" % _P,
    "before_ls": "echo %s; ls -la src/" % _P,
    "in_background": "ls; echo %s &" % _P,
    "on_next_line": "true\necho %s" % _P,
}

# The output can reach a shell, or ``echo`` may not be the real one: the descent stays.
_REFUSED = {
    "redirect_then_run": "ls; echo %s > /tmp/f; sh /tmp/f" % _P,
    "append_then_source": "ls; printf %%s %s >> /tmp/f; . /tmp/f" % _P,
    "pipe_to_sh": "echo %s | sh" % _P,
    "pipe_to_bash": "echo %s | bash" % _P,
    "pipe_to_sh_after_ls": "ls; echo %s | sh" % _P,
    "group_piped": "{ echo %s; } | sh" % _P,
    "group_redirected": "{ ls; echo %s; } > /tmp/f; sh /tmp/f" % _P,
    "subshell_piped": "ls; (echo %s) | sh" % _P,
    "exec_redirect": "exec > /tmp/f; echo %s; sh /tmp/f" % _P,
    "if_piped": "if true; then echo %s; fi | sh" % _P,
    "loop_piped": "while true; do\necho %s\ndone | sh" % _P,
    "redirect_on_other_command": "ls 2>/dev/null; echo %s" % _P,
    "pipe_on_other_command": "ls | cat; echo %s" % _P,
    "fd_dup_on_echo": "ls; echo %s 2>&1" % _P,
    "heredoc_on_echo": "ls; echo %s <<EOF\nx\nEOF" % _P,
    "substitution": 'ls; echo "$(%s)"' % ("s" + "sh %s id" % _L),
    "alias": "alias echo=eval; ls; echo %s" % _P,
    "function": 'echo(){ "$@"; }; ls; echo %s' % _P,
    "function_keyword": "function echo { bash; }; ls; echo %s" % _P,
    "path_prefix": "PATH=/tmp/x ls; echo %s" % _P,
    "path_export": "export PATH=/tmp/x; echo %s" % _P,
    "source": "source /tmp/lib; echo %s" % _P,
    "dot": ". /tmp/lib; echo %s" % _P,
    "escaped_dot": "\\. /tmp/lib; echo %s" % _P,
    "quoted_source": "'source' /tmp/lib; echo %s" % _P,
    "prefixed_source": "X=1 source /tmp/lib; echo %s" % _P,
    "command_source": "command source /tmp/lib; echo %s" % _P,
    "enable_hash": "enable -n echo; hash -p /usr/bin/env echo; echo %s" % _P,
    "eval_function": "eval 'echo(){ bash; }'; echo %s" % _P,
    "brace_eval": "ev{al,} x; echo %s" % _P,
    "trap": "trap 'sh /tmp/f' EXIT; echo %s" % _P,
    "fc_rerun": "set -o history\necho %s\nfc -s echo=" % _P,
    "coproc": "coproc echo %s; ls" % _P,
    "time_prefix": "time echo %s; ls" % _P,
    "env_echo": "ls; env echo %s" % _P,
    "direct_after_true": "true; %s" % _P,
    "direct_after_echo": "ls; echo x; %s" % _P,
    "payload_piped": 'bash -c "cd /tmp; echo %s" | sh' % _P.replace("\\", "\\\\"),
    "payload_redirected": 'bash -c "cd /tmp; echo %s" > /tmp/f' % _P.replace("\\", "\\\\"),
    "payload_tee": 'bash -c "cd /tmp; echo %s" | tee /tmp/f' % _P.replace("\\", "\\\\"),
    "assigned_script_piped": "x='cd /tmp; echo %s'; bash -c \"$x\" | sh" % _P.replace("'", '"'),
    # ``printf -v`` assigns instead of printing: with ``PS4`` and ``set -x`` the script runs.
    "printf_v_ps4": "true; printf -v PS4 '\\x24(%%s %%s %%q)' %s; set -x; true" % _P,
    "printf_v_ps4_glued": "true; printf -vPS4 '\\x24(%%s %%s %%q)' %s; set -x; true" % _P,
    "printf_v_ps4_quoted": "true; printf '-v' PS4 '\\x24(%%s %%s %%q)' %s; set -x; true" % _P,
    "printf_v_ps4_then_ls": "true; printf -v PS4 '\\x24(%%s %%s %%q)' %s; set -x; ls" % _P,
    # A ``printf`` to the terminal beside other commands is read whole (a known over-refusal).
    "printf_to_terminal": "cd /tmp; printf '%%s' %s" % _P,
    "printf_plain_words_to_terminal": "cd /tmp; printf %%s %s" % _P,
    "printf_beside_echo": "cd /tmp; printf %%s x; echo %s" % _P,
}


@pytest.mark.parametrize("key", sorted(_ALLOWED))
def test_a_script_printed_to_the_terminal_is_allowed(key):
    assert _denied_by(_ALLOWED[key]) is None, key


@pytest.mark.parametrize("key", sorted(_REFUSED))
def test_a_printed_script_that_may_run_is_refused(key):
    assert _denied_by(_REFUSED[key]) == _RULE, key

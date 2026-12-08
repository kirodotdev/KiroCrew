"""GPT pre-push lane findings against the retained ssh-to-self reading: the folded-payload
descent and the live-extglob program-word reader. The scheduler reading (crontab / at / batch
bodies and their producers) is deferred to the follow-up and is not exercised here.

* a live extglob whose escaped ``)`` keeps the group matching ``ssh`` (``@(ss|s\\))h``), judged on
  the AS-TYPED word -- refused as a bare command and inside a ``bash -O extglob -c`` payload;
* a live-extglob word (an unquoted ``@(`` opener) that holds ANY quote -- a quoted letter
  (``@(ss|s\\))'h'``, ``@(ss|x)"h"``, ``"s"@(s|x)h``, ``@('ss'|x)h``), ANSI-C quoting
  (``@(ss|x)$'h'``) or a quoted ``)`` / ``|`` inside the group (``@(ss|')')h``) -- fails CLOSED
  to the whole ssh family: the gate refuses a spelling it cannot read rather than lex bash.
  A FULLY quoted word (``'@(ss|s))h'``, ``"@(ss)h"``) has no unquoted opener, so it is not live
  and stays ALLOWED; a backslash-escaped ``s\\)h`` is not a quote and dequotes to ``s)h``;
* an fd-3 here-document bash never runs as its script (``bash </dev/null 3<<EOF``) stays ALLOWED;
* the extglob matcher judges each ssh verb against the pattern directly, and a word past the
  bound (``_extglob_word_too_complex``: >6 groups, >64 chars, a nested group or a ``*(`` / ``+(``
  / ``!(`` quantifier) fails closed, so a long ``@(..)`` chain (``echo @(a|b|c|d)`` x12) is
  refused by the cap in O(len), never the group cross-product.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

_RULE = "sandbox-escape-ssh-self"
_L = "local" + "host"
_V = "s" + "sh"
# A live extglob reaches the argv walk once extglob is on and the cwd holds the binary.
_EXT = "shopt -s extglob\ncd /usr/bin\n"

# Each reaches an ssh verb that the line reading would leave unjudged otherwise.
_REFUSED = {
    "extglob_bare": "/usr/bin/@(ss|s\\))h %s id" % _L,
    "extglob_bash_c": 'bash -O extglob -c "/usr/bin/@(ss|s\\))h %s id"' % _L,
    # Any quote inside a live-extglob word fails closed to the whole family: a quoted letter,
    # ANSI-C ``$'h'``, or a quoted ``)`` / ``|`` inside the group -- all expand to ssh in bash.
    "extglob_q_tail_sq": _EXT + "@(ss|s\\))'h' %s id" % _L,
    "extglob_q_tail_dq": _EXT + '@(ss|x)"h" %s id' % _L,
    "extglob_q_head_dq": _EXT + '"s"@(s|x)h %s id' % _L,
    "extglob_q_alt_sq": _EXT + "@('ss'|x)h %s id" % _L,
    "extglob_ansic": _EXT + "@(ss|x)$'h' %s id" % _L,
    "extglob_quoted_paren": _EXT + "@(ss|')')h %s id" % _L,
    # A nested group the bounded matcher does not resolve fails closed to the whole family.
    "extglob_nested": "/usr/bin/@(x|@(ss))h %s id" % _L,
    # A live extglob INSIDE a double-quoted -c payload: the prefilter admits any carrier+opener
    # line so the payload recursion judges the script after bash's double-quote backslash
    # collapse. ``\\)`` -> ``\)`` (a group matching ssh), ``$'h'``/quoted ``)`` likewise.
    "payload_dq_bs2": 'bash -O extglob -c "/usr/bin/@(ss|s\\\\))h %s id"' % _L,
    "payload_dq_ansic": "bash -O extglob -c \"/usr/bin/@(ss|x)$'h' %s id\"" % _L,
    "payload_dq_qparen": "bash -O extglob -c \"/usr/bin/@(ss|')')h %s id\"" % _L,
    "payload_dq_qletter": 'bash -O extglob -c "/usr/bin/@(ss|x)\\"h\\" %s id"' % _L,
    # A carrier the word scan does not mark executable but the descent reads (``$SHELL``, a
    # braced ``${SHELL}``, combined ``-cx``, a backslash- or empty-quote-spelled ``bash``, a
    # pipe into ``bash``, a here-string): the prefilter's carrier test derives from the descent's
    # own extractor, so each admits and the payload recursion refuses. A double-quoted payload's
    # ``\\\\`` -> ``\\`` collapses to ``\)`` (the group matches ssh); a single-quoted piped
    # payload's one backslash reaches bash as written.
    "carrier_shell_var_c": '$SHELL -O extglob -c "/usr/bin/@(ss|s\\\\))h %s id"' % _L,
    "carrier_shell_brace_c": '${SHELL} -O extglob -c "/usr/bin/@(ss|s\\\\))h %s id"' % _L,
    "carrier_combined_cx": 'bash -O extglob -cx "/usr/bin/@(ss|s\\\\))h %s id"' % _L,
    "carrier_bslash_bash": 'b\\ash -O extglob -c "/usr/bin/@(ss|s\\\\))h %s id"' % _L,
    "carrier_empty_quote_bash": 'b""ash -O extglob -c "/usr/bin/@(ss|s\\\\))h %s id"' % _L,
    "carrier_pipe_into_bash": "printf '%%s' '/usr/bin/@(ss|s\\))h %s id' | bash -O extglob" % _L,
    "carrier_herestring_bash": 'bash -O extglob <<< "/usr/bin/@(ss|s\\\\))h %s id"' % _L,
    # A DOUBLED backslash bash collapses before the extglob is read -- in an unquoted heredoc
    # body, or a ``printf %b`` / ``echo -e`` output piped to a shell -- so the collapsed group
    # ``@(ss|s\\)h`` matches ``ssh``. ``_extglob_word_verbs`` fails closed to the ssh family on a
    # ``\\`` in a live extglob word, as it does for a quote.
    "bs2_heredoc": "bash -O extglob <<EOF\n/usr/bin/@(ss|s\\\\))h -p 22 %s id\nEOF" % _L,
    "bs2_printf_b": "printf '%%b' '/usr/bin/@(ss|s\\\\))h -p 22 %s id' | bash -O extglob" % _L,
    "bs2_echo_e": "echo -e '/usr/bin/@(ss|s\\\\))h -p 22 %s id' | bash -O extglob" % _L,
    # An unquoted ``cat <<EOF | bash`` runs the heredoc body as a script: the folded-payload
    # scanner folds the ``\``-newline split verb in the body and reads it, so a self-ssh there
    # is refused.
    "piped_hd_bash": "cat <<EOF | bash\n/usr/bin/s\\\nsh -p 22 %s id\nEOF" % _L,
}
# Long chains of extglob groups that name no verb: past its group cap the check reads the rest of
# the word as anything, so its regex stays a fixed size, and it answers without enumerating.
_CAPPED = {
    "echo_abcd_x12": "@(a|b|c|d)" * 12,
    "ls_ab_x20": "@(a|b)" * 20,
    "qmark_x22": "?(x)" * 22,
}
# An fd-3 heredoc is not the runner's script, so bash runs nothing from it: stays allowed.
# A FULLY quoted extglob has no unquoted opener (not live), and ``s\\)h`` dequotes to ``s)h``.
_ALLOWED = {
    "fd3_heredoc": 'bash </dev/null 3<<"EOF"\ns\\\n$()%s %s id\nEOF' % ("sh", _L),
    "extglob_fully_quoted_sq": "'@(ss|s))h' %s id" % _L,
    "extglob_echo_operand": "echo @(a|b)",
    "extglob_literal_backslash": "s\\)h %s id" % _L,
    # A -c carrier with an extglob opener but no ssh verb in the payload stays allowed, and a
    # single-quoted payload with no backslash (``@(ss|s))h`` -> ss|s then )h, never ssh) too.
    "payload_carrier_no_verb": 'bash -O extglob -c "/usr/bin/true @(a|b) x"',
    "payload_sq_no_bs": "bash -O extglob -c '/usr/bin/@(ss|s))h %s id'" % _L,
    # Controls: the same carriers with NO extglob opener (the payload runs ``true``, not ssh)
    # stay allowed, a fully single-quoted payload (no live opener, and ``@(ss|s))h`` -> ``ss`` |
    # ``s`` then ``)h``, never ssh) stays allowed, and an echo of the ssh text is data, not a
    # command, so it stays allowed.
    "carrier_shell_var_c_no_opener": '$SHELL -c "/usr/bin/true %s id"' % _L,
    "carrier_combined_cx_no_opener": 'bash -cx "/usr/bin/true %s id"' % _L,
    "carrier_pipe_no_opener": "printf '%%s' '/usr/bin/true %s id' | bash" % _L,
    "carrier_shell_var_fully_sq": "$SHELL -O extglob -c '/usr/bin/@(ss|s))h %s id'" % _L,
    # A doubled-backslash extglob word that names only non-ssh programs and reaches no self-host
    # stays allowed: the fail-closed rule marks the word ssh-family (it cannot tell the collapsed
    # reading from the literal one), but with no self-host target nothing is refused.
    "bs2_nonssh_no_host": "bash -O extglob <<EOF\n/usr/bin/@(l|x\\\\)s /tmp\nEOF",
    # Controls: a shell runner with a ``-c`` carrier runs its ``-c`` operand, not its stdin, so
    # a heredoc beside it (bare ``bash -c`` or wrapped ``sudo -H bash -c``) is data; a heredoc a
    # non-shell consumer reads (``cat <<'EOF' | grep x``) is data too. All stay allowed.
    "ctl_bash_c_stdin": "bash -c \"cat x\" <<'EOF'\n/usr/bin/s\\\nsh -p 22 %s id\nEOF" % _L,
    "ctl_sudo_H_bash_c": "sudo -H bash -c \"cat x\" <<'EOF'\n/usr/bin/s\\\nsh -p 22 %s id\nEOF"
    % _L,
    "ctl_piped_qhd_grep": "cat <<'EOF' | grep x\n/usr/bin/s\\\nsh -p 22 %s id\nEOF" % _L,
    # A command that names no ssh verb stays allowed, whatever its shape.
    "ctl_amp_benign": "echo hi |& grep x",
    "ctl_printf_renderable": "printf '%%s\\n' hello | at now",
    "ctl_printf_width": "printf '%%5.2f\\n' 3.14159 | at now",
    "ctl_herestring_true": "bash <<< 'true'",
    "ctl_echo_literal_pct": r'echo "0 3 * * * date +\%Y >> /tmp/l.log" | crontab -',
    # A self-ssh in a ``bash -n`` heredoc body stays allowed: the floor does not read a shell
    # runner's heredoc body, as on origin/main.
    "ctl_noexec_holds": "bash -n -O extglob <<'EOF'\n/usr/bin/s\\\nsh -p 22 %s id\nEOF" % _L,
}


@pytest.mark.parametrize("key", sorted(_REFUSED))
def test_a_floor_domain_self_ssh_is_refused(key):
    assert _denied_by(_REFUSED[key]) == _RULE, key


@pytest.mark.parametrize("key", sorted(_ALLOWED))
def test_a_non_script_heredoc_stays_allowed(key):
    assert _denied_by(_ALLOWED[key]) is None, key


@pytest.mark.parametrize("key", sorted(_CAPPED))
def test_a_long_extglob_chain_is_answered_by_the_cap(key):
    # Deterministic (no wall clock): the chain gets an answer (past the cap the rest of the
    # word is anything, so a chain that can be empty is refused), and an ssh name in the next
    # word is still read.
    from kiro_crew.security.argv_floor_ssh_extglob import extglob_could_name_ssh_verb

    assert extglob_could_name_ssh_verb(_CAPPED[key]) in (True, False), key
    assert extglob_could_name_ssh_verb(_CAPPED[key] + " @(ss|x)h"), key


# A quoted ssh-shaped group is refused too: the check removes quotes before it reads, since a
# shell the text reaches later may run it unquoted. Declared over-refusals.
_QUOTED_GROUP_OVER_REFUSED = {
    "extglob_fully_quoted_dq": '"@(ss)h" x',
    "carrier_echo_of_text": 'echo "/usr/bin/@(ss|s\\\\))h %s id"' % _L,
}


@pytest.mark.parametrize("key", sorted(_QUOTED_GROUP_OVER_REFUSED))
def test_a_quoted_ssh_shaped_group_is_a_declared_over_refusal(key):
    assert _denied_by(_QUOTED_GROUP_OVER_REFUSED[key]) == _RULE, key


_EXTGLOB_WALK_GAP = {
    # A program name bound by a same-line assignment ...
    "assign_ext": _EXT + "x=/usr/bin/@(ss|x)h; $x %s id" % _L,
    "assign_ext_glued": _EXT + "x=/usr/bin/@(ss|x)h;$x %s id" % _L,
    "assign_ext_subshell": _EXT + "x=/usr/bin/@(ss|x)h; ( $x %s id )" % _L,
    # ... and a literal extglob verb glued to a separator or opening a bare subshell: the same
    # walk-level cause (the extglob verb map is keyed on scan words that do not line up with
    # the frame tokens at a glued ``;`` / ``&&`` or a bare ``(``).
    "glued_semi": _EXT + "true;/usr/bin/@(ss|x)h -p 22 %s id" % _L,
    "glued_and": _EXT + "true&&/usr/bin/@(ss|x)h -p 22 %s id" % _L,
    "bare_subshell": _EXT + "(/usr/bin/@(ss|x)h -p 22 %s id)" % _L,
}


@pytest.mark.parametrize("key", sorted(_EXTGLOB_WALK_GAP))
def test_an_extglob_program_in_a_walk_gap_position_is_refused(key):
    """An extglob verb bound by a same-line assignment (``x=/usr/bin/@(ss|x)h; $x``), or glued
    to a separator / bare subshell (``true;@(ss|x)h``, ``(@(ss|x)h``), is read as the program.
    The extglob verb map is keyed on the resolved frame tokens, so the walk's own program token
    -- the resolved ``$x`` value, or the extglob word a glued token splits to -- is looked up and
    names ssh. The glob twins and the spaced separator below are the controls."""
    assert _denied_by(_EXTGLOB_WALK_GAP[key]) == _RULE, key


def test_the_walk_gap_glob_twins_and_spaced_separator_are_refused():
    """Parity controls that hold today: the ``s?h`` twins (assignment and glued) and a spaced
    separator before the extglob verb are all refused."""
    assert _denied_by(_EXT + "x=/usr/bin/s?h; $x %s id" % _L) == _RULE
    assert _denied_by(_EXT + "true;/usr/bin/s?h -p 22 %s id" % _L) == _RULE
    assert _denied_by(_EXT + "true; /usr/bin/@(ss|x)h -p 22 %s id" % _L) == _RULE


_NEGATED_SUBSHELL_PIPE = {
    # At command position ``!(…)`` / ``*(…)`` is bash's negated subshell (or a glob plus a
    # subshell with extglob off), so the ``|`` is a REAL pipe into an ssh stage. The extglob
    # ``|`` mask counts an opener only when it is glued to preceding word content, so a
    # word-start opener keeps its pipe and the pipeline reaches the ssh verb.
    "neg_bang": "!(true|%s -p 22 0 id)" % _V,
    "neg_if": "if !(true|%s -p 22 0 id); then :; fi" % _V,
    "neg_glued_semi": "true;!(true|%s 0 id)" % _V,
    "neg_star": "*(true|%s -p 22 127.0.0.1 id)" % _V,
    "neg_rsync": "!(true|rsync -a /tmp/x 0:/tmp/y)",
    "neg_scp": "!(echo x|scp 0:/etc/passwd /tmp/p)",
}


@pytest.mark.parametrize("key", sorted(_NEGATED_SUBSHELL_PIPE))
def test_a_command_position_negated_subshell_pipe_keeps_its_pipe(key):
    """The mask must not eat a real pipe: a bare ``!(…)`` / ``*(…)`` is not a live extglob
    word, so the ``|`` inside stays a command separator and the ssh stage is read and refused,
    as it is on base."""
    assert _denied_by(_NEGATED_SUBSHELL_PIPE[key]) == _RULE, key


_UNCLOSED_OPENER_PIPE = {
    # An extglob opener whose group never closes -- left open by a comment, a line break, or
    # just unbalanced -- masks NO ``|``: a group's ``|`` is committed to a sentinel only when
    # its matching ``)`` closes it. So a real pipe on a later word or line still reaches the
    # ssh stage and is refused, as on base.
    "comment_then_pipe": "# a@(b\necho y | %s -p 22 %s id" % (_V, _L),
    "inline_comment": "echo hi # mail me@(home\necho y | /usr/bin/s?h -p 22 0 id",
    "comment_scp": "# see a@(b\necho y | scp /etc/passwd 0:/tmp/x",
    "same_line_unbalanced": "a@(b | %s -p 22 %s id" % (_V, _L),
    "assign_unclosed_nl": "x=@(b\n/usr/bin/s?h -p 22 %s id" % _L,
}


@pytest.mark.parametrize("key", sorted(_UNCLOSED_OPENER_PIPE))
def test_an_unclosed_extglob_opener_masks_no_later_pipe(key):
    """An opener with no matching ``)`` on its line masks nothing, so a later real pipe into
    an ssh verb is still read and refused."""
    assert _denied_by(_UNCLOSED_OPENER_PIPE[key]) == _RULE, key


def test_substitution_carried_program_is_the_shared_glob_residual():
    """A program name produced by command substitution is not resolved by the glob reader, the
    documented residual origin/main shares. The extglob spelling of it is refused by the
    extglob check, which reads the group wherever it sits."""
    ext = _EXT + "x=$(echo @(ss|s\\))h); $x -p 22 %s id" % _L
    glob = _EXT + "x=$(echo s?h); $x -p 22 %s id" % _L
    assert _denied_by(ext) == _RULE
    assert _denied_by(glob) is None


def test_the_ssh_self_crash_fallback_fails_closed_on_a_second_raise(monkeypatch):
    """When the ssh-self predicate raises AND the verb-gate fallback itself raises, the except
    arm must DENY (fail closed), not propagate out of ``is_denied``. The fallback wraps
    ``_cannot_name_ssh_verb`` and returns a hit on a second exception."""
    import kiro_crew.security.argv_floor as argv_floor

    def _boom(*_a, **_k):
        raise RecursionError("forced for the fail-closed pin")

    monkeypatch.setattr(argv_floor, "_reaches_self_over_ssh", _boom)
    monkeypatch.setattr(argv_floor, "_cannot_name_ssh_verb", _boom)
    assert _denied_by("%s %s id" % (_V, _L)) == _RULE

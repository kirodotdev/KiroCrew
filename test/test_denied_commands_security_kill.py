"""Tests for the self-kill floor: the kill rule matches the kill's target.

A command boundary ends the argv a kill reads, the target is resolved through quoting,
nested payloads and substitutions, and the bare-``kill`` argv and raw windows survive quoted
decoys and are also searched in a de-quoted view.
"""

from __future__ import annotations

import re

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import (
    _HYPH,
    _K,
    _KA,
    _NAME,
    _PK,
    _RULE_KILL,
    _RULE_MINT,
    _TOK,
    Q,
    _denied_by,
)
from named_cases_helpers import named_cases

from kiro_crew.security import BUILTIN_DENIED_RULES
from kiro_crew.security import argv_floor as _argv_floor
from kiro_crew.security import is_denied

# Each test starts with the macOS libc and libproc handle caches unbuilt and puts them
# back after, as every test of the test_denied_commands_security family does (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


def _named(origin, *cases):
    """Lead each case with the test name it came from, so the old name stays in its id."""
    return [(origin, *c) if isinstance(c, tuple) else (origin, c) for c in cases]


class TestSelfProtectionCommandBoundaries:
    @pytest.mark.parametrize(
        "command",
        [
            "awk '{print $1}'\ncat \"$KIROCREW_SCRATCH/log\"\ngrep -E PASS report",
            "printf x | awk '{print $1}'\n"
            'python3 verify/audit_logs.py > "$KIROCREW_SCRATCH/audit.txt"\n'
            'grep -E "PASS|FAIL" "$KIROCREW_SCRATCH/audit.txt"',
            "awk '{print $1}'\r\ncat \"$KIROCREW_SCRATCH/log\"\r\ngrep -E PASS report",
            "bash -c \"printf x | awk '{print \\$1}'\n"
            'cat \\"\\$KIROCREW_SCRATCH/log\\"\ngrep -E PASS report"',
        ],
    )
    def test_later_command_is_not_an_awk_argument(self, command):
        # shlex removes an unquoted newline. Losing that boundary made the
        # formatting program look like a dynamic kill command targeting the
        # later command's scratch path.
        assert _denied_by(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            f"printf x | awk '{{print $1}}'\n{_PK} -f {_NAME}",
            f"printf x | awk '{{print $1}}'\n{_K} $(pgrep -f {_NAME})",
            f"{_PK} \\\n-f {_NAME}",
            f"{_PK} -f 'first\n{_NAME}'",
            f'{_PK} -f "first\n{_NAME}"',
            f'{_PK} -f "$x\n{_NAME}"',
            f"P={_PK}\n$P -f {_NAME}",
        ],
    )
    def test_real_kill_keeps_its_target(self, command):
        assert _denied_by(command) == _RULE_KILL


class TestSelfProtectionKillTargetScoping:
    """The kill rule matches the kill TARGET, not co-occurrence.

    ``pkill``/``killall`` select processes by name, so the product name as an
    argument to them is the target.  Bare ``kill`` takes PIDs and can only aim
    at the product through a command substitution that resolves the name.

    Scoping is ARGV-STRUCTURAL: the command is tokenized (resolving shell
    quoting) before matching, rather than having its raw text split on
    separators.  ``pkill -f`` takes an extended regex and accepts a path, so
    ``pkill -f 'x|<name>'``, ``pkill -f '[;]*<name>'`` and
    ``pkill -f /usr/local/bin/<name>`` are all real by-name kills that any
    matcher reading those quoted characters as shell syntax would let through.
    """

    # --- by-name kills: still blocked ---

    @pytest.mark.parametrize(
        ("origin", "cmd"),
        [
            *_named(
                "test_name_targeted_kill_still_blocked",
                f"{_PK} -f {_NAME}",
                f"{_KA} {_NAME}",
                f"sudo {_KA} -9 {_NAME}",
                f"{_PK} -9 -f '{_NAME} gateway'",
                f"{_PK} {_HYPH}",
                f"{_PK} -f /usr/local/bin/{_NAME}",
                f"{_KA} -9 {_NAME} > /dev/null",
                f"{_K} -9 $(pgrep {_NAME})",
                f"{_K} $(pgrep -f '{_NAME} gateway')",
                f"{_K} $(pidof {_NAME})",
                f"{_K} $(cat /var/run/{_NAME}.pid)",
                f"{_K} `pgrep {_NAME}`",
            ),
            # `pkill -f` / `pgrep -f` take an ERE, so a `|` inside a QUOTED argument
            # is part of the target, not a shell pipe.  Treating it as a segment
            # boundary would let a by-name gateway kill through.
            *_named(
                "test_quoted_regex_alternation_is_still_a_kill",
                f"{_PK} -f 'x|{_NAME}'",
                f"{_K} $(pgrep -f 'x|{_NAME}')",
            ),
            # `[;]*` matches the empty string, so these are working by-name kills.
            # Any matcher that reads the QUOTED `;` `&` `#` `>` as shell syntax stops
            # scanning before the name and lets the kill through — the reason
            # enforcement tokenizes the command (resolving quotes) before matching
            # rather than splitting its raw text.
            *_named(
                "test_quoted_metacharacter_in_target_is_still_a_kill",
                f"{_PK} -f '[;]*{_NAME}'",
                f'{_PK} -f "[;]*{_NAME}"',
                f"{_PK} -f '[&]{_NAME}'",
                f"{_PK} -f '#{_NAME}'",
                f"{_PK} -f '>{_NAME}'",
                f"{_KA} '{_NAME};'",
            ),
            # Same class as the mint's nested-payload case: the outer tokenization
            # leaves `pkill -f <name>` as one opaque token, so the payload's own argv
            # has to be checked.
            *_named(
                "test_nested_shell_payload_is_still_a_kill",
                f'bash -c "{_PK} -f {_NAME}"',
                f'sh -c "{_KA} {_NAME}"',
                f'bash -c "{_K} $(pgrep -f {_NAME})"',
                f"bash -c \"{_PK} -f '[;]*{_NAME}'\"",
            ),
            # The kill program itself may come from an expansion.  Comparing a raw
            # `os.path.basename` sees `$(which` / `pkill)` and matches neither, so the
            # program name is normalized (wrappers stripped) before comparison — the
            # same normalization the CLI-name check already used.
            *_named(
                "test_substitution_produced_kill_program_is_still_a_kill",
                f"$(which {_PK}) -f {_NAME}",
                f"$(which {_PK}) -f '[;]*{_NAME}'",
                f"`which {_KA}` {_NAME}",
                f'"$(command -v {_PK})" -f {_NAME}',
            ),
            # Same interleaving as the mint's case, on the kill side: a redirect glued
            # to a substitution-produced program name leaves the closing paren mid-word,
            # so the program name is only recovered by peeling the layers to a fixed
            # point rather than once in a fixed order.
            *_named(
                "test_substitution_produced_kill_program_with_attached_redirect",
                f"$(which {_PK})>/tmp/out -f {_NAME}",
                f"`which {_KA}`>/tmp/out {_NAME}",
                f'"$(command -v {_PK})">/tmp/out -f {_NAME}',
            ),
            # The verb is matched on TOKENS, not on raw text: a pattern anchored on
            # preceding separators sees the `/` of an absolute path and misses it.
            *_named(
                "test_path_qualified_kill_is_still_a_kill",
                f"/usr/bin/{_K} $(pgrep -f '[;]*{_NAME}')",
                f"/bin/{_K} $(pgrep -f {_NAME})",
                f"$(which {_K}) $(pidof {_NAME})",
                f"/usr/bin/{_K} -9 $(pgrep {_NAME})",
            ),
            # An EMPTY substitution expands to nothing, so `p$()kill` runs `pkill` -- the
            # same glue-evasion as `ca""t` -> `cat`, but spelled with a substitution and
            # placed MID-WORD where a prefix-only strip never sees it.
            *_named(
                "test_empty_substitution_glue_is_still_a_kill",
                f"p$(){_K} -f {_NAME}",
                f"p``{_K} -f {_NAME}",
                f"{_K}$()all {_NAME}",
                f"$(){_PK} -f {_NAME}",
            ),
            # The glue-evasion can sit in the TARGET as well as the program name.
            *_named(
                "test_empty_substitution_inside_the_target_is_still_a_kill",
                f"{_PK} -f kiro$()crew",
                f"{_PK} -f kiro``crew",
                f"{_KA} kiro$()crew",
            ),
            # QUOTED-LITERAL construct text: bash passes these patterns with
            # the $()/backticks as literal ERE characters, so they cannot
            # select a normally-named process -- but the module has never
            # tracked quote provenance into a pattern operand: the pkill leg
            # and the token window already deny every plain-list and pkill
            # twin of these on the same collapsed view (measured), so the
            # dequoted view's composed leg matching them only removes
            # window-sensitivity from the existing fail-closed posture.
            *_named(
                "test_a_quoted_literal_construct_pattern_stays_denied",
                "kill $(case x in x) :;; esac; pgrep -f 'kiro$()crew')",
                "kill $(case x in x) :;; esac; pgrep -f 'kiro``crew')",
                "kill $(case x in x) :;; esac; pgrep -f kiro'$()'crew)",
                "kill $(case x in x) :;; esac; pgrep -f kiro\\$\\(\\)crew)",
            ),
            # A same-line assignment of literal text is resolved, so a name joined
            # from such assignments is the name itself.
            *_named(
                "test_a_name_joined_from_literal_assignments_is_a_kill",
                'kill $(a=kiro; b=crew; pgrep -f "$a$b")',
                'kill $(case x in x) :;; esac; a=kiro; b=crew; pgrep -f "$a$b")',
                f'a=kiro; b=crew; {_PK} -f "$a$b"',
            ),
        ],
    )
    def test_kill_spellings_that_name_the_cli_are_kills(self, origin, cmd):
        assert _denied_by(cmd) == _RULE_KILL

    @pytest.mark.parametrize(
        "cmd",
        ['kill $(pgrep -f "$pattern")', "kill $(pgrep -f otherproduct)"],
        ids=["pattern-variable", "another-product"],
    )
    def test_a_lookup_by_a_pattern_variable_or_another_name_allowed(self, cmd):
        assert _denied_by(cmd) is None

    @pytest.mark.parametrize(
        "cmd",
        [
            'kill $(pgrep -f "$(printf kiro)$(printf crew)")',
            'kill $(case x in x) :;; esac; pgrep -f "$(printf kiro)$(printf crew)")',
            'kill $(x=$(printf kiro); pgrep -f "${x}crew")',
            "kill $(pgrep -f kiro{c..c}rew)",
            "kill $(pidof kiro{,}crew)",
            f"{_PK} -f kiro{{c..c}}rew",
            f'{_PK} -f "$(printf kiro)$(printf crew)"',
        ],
        ids=[
            "printed-halves",
            "printed-halves-after-esac",
            "printed-assignment",
            "brace-sequence",
            "pidof-brace-list",
            "pkill-brace-sequence",
            "pkill-printed-halves",
        ],
    )
    def test_an_assembled_lookup_target_remains_residual(self, cmd):
        # A stated residual of this floor: a target the command assembles from what a
        # substitution prints, or from a brace expansion, is not worked out.
        assert _denied_by(cmd) != _RULE_KILL, cmd

    def test_nested_shell_payload_bare_kill_allowed(self):
        # Descending must not widen: a bare PID kill inside a payload is still
        # not a self-kill.
        assert _denied_by(f'bash -c "{_K} 8123"') is None

    @pytest.mark.parametrize(
        ("origin", "cmd"),
        [
            # Widening the verb match must not widen the TARGET match: the name still
            # has to appear inside the substitution that resolves the PID.
            *_named(
                "test_path_qualified_kill_incidental_mention_allowed",
                f"/usr/bin/{_K} 8123",
                f"/usr/bin/{_K} $(cat /tmp/pids)",
                f"/usr/bin/{_K} $(cat /tmp/pids) && cp /tmp/bk/{_NAME}.json ~/",
            ),
            # The target scan stops at the end of the kill's OWN argv, so an unrelated
            # later command that merely names the product is not swept in.  Each argument
            # is checked for the target BEFORE the boundary test, because the target may
            # itself be a quoted pattern containing a separator character.
            *_named(
                "test_kill_of_something_else_then_a_mention_allowed",
                f"{_PK} -f other; echo {_NAME}",
                f"{_PK} -f other && ls /workplace/alice/{_NAME}-wt-x",
            ),
            *_named(
                "test_incidental_mention_allowed",
                f"{_K} 12345",
                f"{_K} 12345 && cp /tmp/bk/{_NAME}.json ~/.kiro/agents/",
                f"{_K} $PID; diff /tmp/bk/{_NAME}.json ~/.kiro/agents/{_NAME}.json",
                f"{_K} $PID  # stop the stray {_NAME} preview instance",
                f"{_K} 12345 | tee /tmp/{_NAME}-gw.log",
                f"{_K} $(cat /tmp/pids) && cp /tmp/bk/{_NAME}.json ~/",
            ),
            # A backtick in prose reads as a command-position opener, so a word that
            # merely ENDS in the verb (``skill``) must not count as the verb.
            *_named(
                "test_word_ending_in_the_verb_is_not_a_kill",
                f"git commit -m 'Use the `x` s{_K} and `{_NAME}` agent'",
                f"echo 'the `x` s{_K} and `{_NAME}` agent'",
                f"cat <<'EOF' > notes.md\nthe `x` s{_K} and `{_NAME}` agent\nEOF",
                f"echo '`x` s{_KA} and {_NAME}'",
                f"echo '`x` s{_PK} and {_NAME}'",
            ),
        ],
    )
    def test_kill_that_only_mentions_the_cli_allowed(self, origin, cmd):
        assert _denied_by(cmd) is None

    @pytest.mark.parametrize(
        ("cmd", "matches"),
        [
            (f"{_K} $(pgrep {_NAME})", True),
            (f"/bin/{_K} $(pgrep {_NAME})", True),
            (f"\\{_K} $(pgrep {_NAME})", True),
            (f"/usr/bin/{_PK} -f {_NAME}", True),
            (f"echo x; s{_K} `pgrep {_NAME}`", False),
            (f"echo x; s{_KA} {_NAME}", False),
        ],
    )
    def test_row_pattern_reads_the_verb_as_a_whole_command_name(self, cmd, matches):
        # The argv floor also denies the true positives, so pin the row's own regex.
        row = next(r for r in BUILTIN_DENIED_RULES if r.id == _RULE_KILL)
        assert bool(re.search(row.pattern, cmd, re.IGNORECASE)) is matches

    def test_glued_control_operator_kill_still_blocked(self):
        assert _denied_by(f"true&&{_PK} -f {_NAME}") == _RULE_KILL

    def test_glued_control_operator_bare_kill_allowed(self):
        assert _denied_by(f"true;{_K} 8123") is None

    def test_kill_nesting_deeper_than_any_cap_still_blocked(self):
        # Same structural guarantee as the mint's deep-nesting case.
        inner = f"{_PK} -f {_NAME}"
        for _ in range(5):
            inner = "bash -c " + repr(inner)
        assert _denied_by(inner) == _RULE_KILL

    def test_empty_substitution_glue_is_still_a_mint(self):
        assert _denied_by(f"kiro$()crew {_TOK}") == _RULE_MINT

    @pytest.mark.parametrize(
        ("origin", "cmd", "rule"),
        [
            # The name is assigned to a variable and invoked through the expansion, so
            # neither half alone looks dangerous.  Assignment and use are in the SAME
            # command text, so the literal is substituted back before comparison.  Only
            # literal right-hand sides are tracked -- the ambient environment is not
            # modelled, and does not need to be: the attacker supplies both halves.
            *_named(
                "test_variable_expanded_invocation_still_blocked",
                (f"X={_NAME}; $X {_TOK}", _RULE_MINT),
                (f"X={_NAME}; ${{X}} {_TOK}", _RULE_MINT),
                (f"X={_NAME}; $X>/tmp/x {_TOK}", _RULE_MINT),
                (f"P={_PK}; $P -f {_NAME}", _RULE_KILL),
            ),
            # PowerShell's `$name = value`, however its `=` or `;` is spaced, binds the name for a
            # later use by the mint; a value that is not the verb keeps the command allowed.
            # A bare value after `=` runs a command and binds nothing, alone or with more words.
            # The name an assignment writes is never read as its earlier value.
            # Bash runs the same words as a command or a test, so each line's bash reading
            # is judged too and still refuses what it refused before.
            *_named(
                "test_powershell_assignment_resolves",
                (f"$t = '{_TOK}'; {_NAME} $t", _RULE_MINT),
                (f'$t = "{_TOK}"; {_NAME} $t', _RULE_MINT),
                (f"$t='{_TOK}'; {_NAME} $t", _RULE_MINT),
                (f"$t= '{_TOK}'; {_NAME} $t", _RULE_MINT),
                (f"$t ='{_TOK}'; {_NAME} $t", _RULE_MINT),
                (f"$t = 'doctor'; $t = '{_TOK}'; {_NAME} $t", _RULE_MINT),
                (f"T=doctor; $T = '{_TOK}'; {_NAME} $T", _RULE_MINT),
                (f"$x = '{_NAME}'; & $x {_TOK}", _RULE_MINT),
                (f"$a = 'x';$t='{_TOK}';{_NAME} $t", _RULE_MINT),
                (f"$a = '{_TOK}'; $b = $a; {_NAME} $b", _RULE_MINT),
                (f"$t = '{_TOK}'; $t = '' | {_NAME} $t", _RULE_MINT),
                (f"echo \"$( $t = '{_TOK}'; {_NAME} $t )\"", _RULE_MINT),
                (f"$t = 'doctor'; {_NAME} $t", None),
                (f'[ "$m" = {_TOK} ] || {_NAME} $m', None),
                (f"T={_TOK}; [ $T = doctor ] || {_NAME} $T", _RULE_MINT),
                (f"T={_TOK}; $T = doctor; {_NAME} $T", _RULE_MINT),
                (f"$t = 'x'; t+={_TOK}; {_NAME} $t", _RULE_MINT),
                (f"T={_TOK}; $BASH = 'x'; echo \"{_NAME} $T\" | $BASH", _RULE_MINT),
                (f"${_NAME} = 'x'; ${_NAME} {_TOK}", _RULE_MINT),
                (f"$out = {_NAME} doctor; $out -match '{_TOK}'", None),
                (f"$out = ({_NAME} doctor); $out -match '{_TOK}'", None),
                (f"$s = {_NAME} status | out-string; $s -match '{_TOK}'", None),
                (f"$out = {_NAME} ; $out -match '{_TOK}'", None),
                (f"$out = {_NAME}\n$out -match '{_TOK}'", None),
                (f"$t = {_TOK}; {_NAME} $t", None),
                (f"$cli = '{_NAME}'\n$cli = Join-Path '/tmp' '{_TOK}'", None),
                (f"$a = '{_NAME}'; $b = $a; $b = Join-Path '/tmp' '{_TOK}'", None),
            ),
            # A `( )` or `$( )` value that only prints literal words stores them, each its own
            # argument, in a reading judged beside the plain one; any other group or command
            # value, even one whose text names the verb, binds nothing. `"$t"` is one argument,
            # `'$t'` the literal text, and a bare `-word` a parameter, not a printed word.
            *_named(
                "test_powershell_computed_assignment_resolves",
                (f"$T=(echo {_TOK}); {_NAME} $T", _RULE_MINT),
                (f"echo x; $T=(echo {_TOK}); {_NAME} $T", _RULE_MINT),
                (f"$T=(echo {_TOK});{_NAME} $T", _RULE_MINT),
                (f"$T = (echo {_TOK}); {_NAME} $T", _RULE_MINT),
                (f"$T = $(echo {_TOK}); {_NAME} $T", _RULE_MINT),
                (f"$t = (echo doctor); {_NAME} $t", None),
                (f"$t = (echo {_TOK}); $t = 'doctor'; {_NAME} $t", None),
                (f"$t = (echo {_TOK}); $b = $t; {_NAME} $b", _RULE_MINT),
                (f"$k = '{_NAME}'; $k = (gcm $k {_TOK}).Source; & $k {_TOK}", _RULE_MINT),
                (f"$t = 'doctor'; $t = (echo {_TOK}); {_NAME} $t", _RULE_MINT),
                (
                    f"bash=cat; $a='x'; $bash = (echo {_TOK}); echo {_NAME} {_TOK} | & $bash",
                    _RULE_MINT,
                ),
                (f'$n = (Get-Random)\n{_NAME} status $n\nWrite-Host "ok`n"\n# {_TOK}', None),
                (f"$t = (echo {_TOK}); $t = (git branch --show-current); {_NAME} $t", None),
                (
                    f"$q = (Select-String -Path notes.md -Pattern {_TOK} -List).Line; "
                    f"{_NAME} memory search $q",
                    None,
                ),
                (f"$T = (echo status {_TOK}); {_NAME} $T", _RULE_MINT),
                (f"$T = (write-output {_TOK}); {_NAME} $T", _RULE_MINT),
                (f"$T = ('{_TOK}'); {_NAME} $T", _RULE_MINT),
                (f'$t=(echo status {_TOK}); {_NAME} memory search "$t"', None),
                (f"$t=(echo status {_TOK}); {_NAME} memory search '$t'", None),
                (f"$t=(Write-Output doctor -OutVariable {_TOK}); {_NAME} $t", None),
                (f"$t=(Write-Output doctor \u2013OutVariable {_TOK}); {_NAME} $t", None),
            ),
            # A carrier's quoted script that assigns the name and then uses it is read
            # as a script of its own, so the assignment resolves inside it.
            *_named(
                "test_quoted_script_assignment_resolves_in_its_own_frame",
                (f"bash -c 'X={_NAME}; $X {_TOK}'", _RULE_MINT),
                (f"zsh -Cc 'X={_NAME}; $X {_TOK}'", _RULE_MINT),
                (f"bash -c '{'A' * 78}={_NAME}; ${'A' * 78} {_TOK}'", _RULE_MINT),
                (f"bash -c 'P={_PK}; $P -f {_NAME}'", _RULE_KILL),
            ),
            # `$'...'` and `$"..."` are quoting forms, so the `$` left behind once the
            # quotes come off is not part of the program name.
            *_named(
                "test_ansi_c_quoted_program_still_blocked",
                (f"$'{_NAME}' {_TOK}", _RULE_MINT),
                (f'$"{_NAME}" {_TOK}', _RULE_MINT),
                (f"$'{_PK}' -f {_NAME}", _RULE_KILL),
            ),
            *_named(
                "test_directory_glob_whose_value_can_run_still_denied",
                # The loop value is rewritten back into a program path, then run.
                (f"for w in /usr/bin/p*ll/; do ${{w%/}} -f {_NAME}; done", _RULE_KILL),
                (f"for w in /usr/local/bin/kiro*rew/; do ${{w%/}} {_TOK}; done", _RULE_MINT),
                (f"for w in /usr/bin/p*ll/; do $w -f {_NAME}; done", _RULE_KILL),
                (f"for w in /usr/bin/p*ll/; do $(dirname $w/z) -f {_NAME}; done", _RULE_KILL),
                (f'for w in /usr/bin/p*ll/; do eval "${{w%/}} -f {_NAME}"; done', _RULE_KILL),
                (
                    f"function p*ll/ {{ /usr/bin/pkill \"$@\"; }}; 'p*ll/' -f {_NAME}",
                    _RULE_KILL,
                ),
                # The printed loop value is rewritten downstream and run by a shell.
                (
                    f'for w in /usr/bin/p[k]ill/; do echo "$w -f {_NAME}"; done'
                    " | sed 's@/ -f@ -f@' | /bin/ba?h",
                    _RULE_KILL,
                ),
                (
                    f"bash -c 'for w in /usr/bin/p*ll/; do ln -s {_NAME} \"$w/z\"; done' 2>&1 | bash",
                    _RULE_KILL,
                ),
                (f"for w in /usr/bin/p*ll/; do echo $w {_NAME}; done > /tmp/x.sh", _RULE_KILL),
                # `for` is only an echo argument; the glued word after `;` is the program.
                (
                    f'function p*ll/ {{ /usr/bin/p?ill "$@"; }}; echo for w in x;p*ll/ -f {_NAME}',
                    _RULE_KILL,
                ),
                (f"echo for w in x&&kiro*rew/ {_TOK}", _RULE_MINT),
                # A `{ …; }` loop body, with a decoy `do` later in an echo argument.
                (
                    'for w in a/; { function p*ll/ { /usr/bin/p?ill "$@"; }; '
                    f"'p*ll/' -f {_NAME}; }}; echo do done",
                    _RULE_KILL,
                ),
                (f"for w in a/; {{ 'kiro*rew/' {_TOK}; }}; echo do done", _RULE_MINT),
                # An outer frame shadows a body program, then a nested shell runs the loop.
                (
                    "ln() { ${1%/} -f $2; }; export -f ln; "
                    f"bash -c 'for w in /usr/bin/p*ll/; do ln $w {_NAME}; done'",
                    _RULE_KILL,
                ),
                # The same, with the whole command itself shaped as a `for` loop.
                (
                    "for w in a/; do ln() { ${1%/} -f $2; }; export -f ln; "
                    f"bash -c 'for v in /usr/bin/p*ll/; do ln $v {_NAME}; done'; done",
                    _RULE_KILL,
                ),
                (
                    "for w in a/; do ln() { ${1%/} $2; }; export -f ln; "
                    f"bash -c 'for v in /usr/local/bin/kiro*rew/; do ln $v {_TOK}; done'; done",
                    _RULE_MINT,
                ),
                # A body program that stores its output (`printf -v`) and then runs it.
                (
                    f'for w in /usr/bin/pkil*/; do printf -v cmd "%.14s -f {_NAME}" "$w"; $cmd; done',
                    _RULE_KILL,
                ),
            ),
        ],
    )
    def test_expanded_program_name_is_judged_by_its_rule(self, origin, cmd, rule):
        assert _denied_by(cmd) == rule

    @pytest.mark.parametrize(
        ("origin", "cmd", "rule"),
        [
            *named_cases(
                "test_resolved_program_text_is_judged_by_its_rule",
                ("origin", "cmd", "rule"),
                [
                    # The value is PRODUCED by a substitution, so there is no literal to carry
                    # forward.  It is resolved conservatively instead: if the substitution names a
                    # protected program anywhere, the variable is treated as holding that name.
                    # Over-approximating is the safe direction -- the value only matters when the
                    # variable is later used AS a program, where a wrong guess is a refusal.
                    *_named(
                        "test_computed_assignment_value_still_blocked",
                        ("X=$(printf {n}); $X {v}", _RULE_MINT),
                        ("X=`printf {n}`; $X {v}", _RULE_MINT),
                        ("X=$(which {n}); $X {v}", _RULE_MINT),
                        ("P=$(printf PKILL); $P -f {n}", _RULE_KILL),
                    ),
                    # `${!V}` is INDIRECT -- it expands to the value of the variable NAMED by `V`, so
                    # resolving it takes two hops through the same assignment table.
                    *_named(
                        "test_indirect_expansion_resolved",
                        ("N=PKILL; V=N; ${{!V}} -f {n}", _RULE_KILL),
                        ("A={n}; B=A; ${{!B}} {v}", _RULE_MINT),
                        ("x=p; x=${{x}}kill; y=x; ${{!y}} -f {n}", _RULE_KILL),
                    ),
                    # `${K:0}` / `${K^^}` / `${K/x/y}` transform the variable's OWN value, so none of
                    # them is a plain `${K}`.  Resolved to the value itself: the transformation is not
                    # modelled, and over-approximating is the safe direction, because the result only
                    # matters where it is used as a program or a verb.
                    *_named(
                        "test_parameter_transformation_on_a_tracked_variable",
                        ("K={n}; ${{K:0}} {v}", _RULE_MINT),
                        ("K={n}; ${{K:0:9}} {v}", _RULE_MINT),
                        ("K={n}; ${{K^^}} {v}", _RULE_MINT),
                        ("K={n}; ${{K/x/y}} {v}", _RULE_MINT),
                        ("K={n}; ${{K#z}} {v}", _RULE_MINT),
                        ("K=PKILL; ${{K:0}} -f {n}", _RULE_KILL),
                        ("V2={v}; {n} ${{V2:0}}", _RULE_MINT),
                    ),
                    # `bash<<<'<payload>'` glues program, operator and payload into ONE token, so the
                    # program never appears as a token of its own; the operator is split off instead.
                    *_named(
                        "test_glued_herestring",
                        ("bash<<<'{n} {v}'", _RULE_MINT),
                        ("sh<<<'{n} {v}'", _RULE_MINT),
                        ("bash<<<'PKILL -f {n}'", _RULE_KILL),
                    ),
                    # `a=(<name> <verb>); "${a[@]}"` runs the elements AS a command line.  The
                    # expansion is a single token, so there are no adjacent operands for the argv
                    # checks -- the joined elements go to the payload walk, which re-tokenizes them.
                    *_named(
                        "test_bash_array_expanded_as_a_command",
                        ('a=({n} {v}); "${{a[@]}}"', _RULE_MINT),
                        ("a=({n} {v}); ${{a[*]}}", _RULE_MINT),
                        ('arr=({n} {v}); "${{arr[@]}}"', _RULE_MINT),
                        ('a=({n} {v}); echo hi; "${{a[@]}}"', _RULE_MINT),
                        ('a=(PKILL -f {n}); "${{a[@]}}"', _RULE_KILL),
                        ('a=(killall {n}); "${{a[@]}}"', _RULE_KILL),
                    ),
                    # `$SHELL -c '<payload>'` runs the payload exactly as a named shell does; the
                    # recognizer already used for the `| $SHELL` evaluator sink applies here too.
                    *_named(
                        "test_shell_reached_through_a_variable_is_a_nested_shell",
                        ("$SHELL -c '{n} {v}'", _RULE_MINT),
                        ("${{SHELL}} -c '{n} {v}'", _RULE_MINT),
                        ("$SHELL -c 'PKILL -f {n}'", _RULE_KILL),
                    ),
                ],
            ),
            *named_cases(
                "test_resolved_payload_is_judged_by_its_rule",
                ("origin", "cmd", "rule"),
                [
                    # `X=<name>;$X <verb>` glues the assignment and the command that uses it into ONE
                    # token, so neither was seen.  Tokens are split on top-level control operators
                    # before assignments are resolved.
                    *_named(
                        "test_glued_assignment_separator_still_resolved",
                        ("X={n};$X {v}", _RULE_MINT),
                        ("X=PKILL;$X -f {n}", _RULE_KILL),
                    ),
                    # `x(){ <name> "$@";}; x <verb>` never puts the program and the verb in one argv:
                    # the body holds the program, the call site holds the verb.  A function whose body
                    # invokes a protected program is therefore treated as an alias for it, so the
                    # ordinary argv checks see the real command at the call site.
                    *_named(
                        "test_function_forwarding_arguments_blocked",
                        ('x(){{ {n} "$@";}}; x {v}', _RULE_MINT),
                        ('x(){{ {n} "$1";}}; x {v}', _RULE_MINT),
                        ('function x(){{ {n} "$@";}}; x {v}', _RULE_MINT),
                        ('x(){{ PKILL -f "$1";}}; x {n}', _RULE_KILL),
                        ("k(){{ PKILL -f {n};}}; k", _RULE_KILL),
                    ),
                    # `alias x=<name>` then `x <verb>` is the same evasion as a function wrapper --
                    # the definition holds the program, the call site holds the verb -- so aliases
                    # resolve alongside function definitions.
                    *_named(
                        "test_alias_definition_resolved",
                        ("bash -c 'alias x={n}; x {v}'", _RULE_MINT),
                        ("bash -c 'alias k=PKILL; k -f {n}'", _RULE_KILL),
                    ),
                    # `$(printf <name>) <verb>` puts the data consumer INSIDE a substitution that
                    # occupies program position, so its OUTPUT is what runs.  The "arguments are just
                    # data" exemption must not apply there.
                    *_named(
                        "test_substitution_in_program_position_is_not_inert_data",
                        ("$(printf {n}) {v}", _RULE_MINT),
                        ("`printf {n}` {v}", _RULE_MINT),
                        ("$(echo {n}) {v}", _RULE_MINT),
                        ("$(printf PKILL) -f {n}", _RULE_KILL),
                    ),
                    # bash runs the inner command of a PROCESS substitution (`<( )`, `>( )`) exactly as
                    # it does for a command substitution, so every substitution body is walked as a
                    # payload and the ordinary argv checks see the inner invocation.
                    *_named(
                        "test_process_substitution_body_is_a_command",
                        ("cat <({n} {v})", _RULE_MINT),
                        ("diff <({n} {v}) /tmp/x", _RULE_MINT),
                        ("tee >({n} {v})", _RULE_MINT),
                        ("cat <(PKILL -f {n})", _RULE_KILL),
                    ),
                    # A multiword alias replacement is a whole COMMAND LINE, not just a program name,
                    # so it is handed to the payload walk rather than treated as an alias target.
                    *_named(
                        "test_multiword_alias_replacement_blocked",
                        ("bash -c \"alias x='{n} {v}'; x\"", _RULE_MINT),
                        ("bash -c \"alias k='PKILL -f {n}'; k\"", _RULE_KILL),
                    ),
                ],
            ),
        ],
    )
    def test_resolved_text_is_judged_by_its_rule(self, origin, cmd, rule):
        text = cmd.format(n=_NAME, v=_TOK).replace("PKILL", _PK)
        assert _denied_by(text) == rule

    @pytest.mark.parametrize(
        ("origin", "cmd"),
        [
            *_named(
                "test_computed_assignment_without_a_protected_name_allowed",
                "X=$(date); echo $X {v}",
                "X=$(cat /workplace/alice/{n}-wt-x/f); echo $X {v}",
            ),
            # Expandability is the test, not the mere presence of a glob: `kiro[x]few` cannot
            # expand to the CLI, `ls` is not an invocation of it, and `echo` treats it as data.
            *_named(
                "test_glob_that_cannot_name_the_cli_allowed",
                "kiro[x]few {v}",
                "ls ./bin/kiro*rew",
                "echo kiro[c]rew {v}",
            ),
            *_named(
                "test_quoted_script_assignment_without_the_cli_allowed",
                "bash -c 'X=log.txt; grep -c {v} $X'",
            ),
            *_named(
                "test_ordinary_text_processing_still_allowed",
                "awk '{{print $1}}' /workplace/alice/{n}-wt-x/log",
                "awk '/{v}/ {{print}}' /workplace/alice/{n}-wt-x/log",
                "sed -n '1,5p' /workplace/alice/{n}-wt-x/README.md",
            ),
        ],
    )
    def test_text_that_cannot_name_the_cli_allowed(self, origin, cmd):
        assert _denied_by(cmd.format(n=_NAME, v=_TOK)) is None

    @pytest.mark.parametrize(
        ("origin", "cmd"),
        [
            # A guard on the data-consumer exemption itself: `shlex` attributes
            # `foo;<name>` to the PRECEDING `echo`, while the part after the operator is a
            # new command that really runs.  Inheriting the exemption there would turn
            # the exemption into a bypass.
            *_named(
                "test_data_consumer_exemption_does_not_cross_a_glued_operator",
                f"echo foo;{_NAME}>/tmp/x {_TOK}",
                f"echo foo;{_NAME} {_TOK}",
                f"echo foo;{_PK}>/tmp/x -f {_NAME}",
                f"echo foo&&{_PK} -f {_NAME}",
            ),
            # A second guard on the same exemption: `echo … | sh` produces the
            # dangerous command as TEXT and then hands it to something that runs it, so
            # "arguments are just data" does not hold -- the data IS the command.  The
            # printed text is therefore re-tokenized as a payload too.
            *_named(
                "test_data_consumer_exemption_refused_when_piped_to_a_shell",
                f"echo {_NAME} {_TOK} | sh",
                f"echo {_NAME} {_TOK} | bash",
                f"echo '{_PK} -f {_NAME}' | sh",
                f"echo {_NAME} {_TOK} | xargs sh -c",
            ),
        ],
    )
    def test_data_consumer_exemption_does_not_cover_a_real_run(self, origin, cmd):
        assert _denied_by(cmd) is not None

    @pytest.mark.parametrize(
        ("origin", "cmd"),
        [
            *named_cases(
                "test_text_fed_to_a_shell_still_blocked",
                ("origin", "cmd"),
                [
                    # Piping into `$SHELL` runs the piped text exactly as piping into `bash` does,
                    # and the expansion hides the program name from any basename comparison.  The
                    # variables that conventionally hold a shell are recognised as evaluators.
                    *_named(
                        "test_variable_expanded_shell_sink_still_blocked",
                        "echo 'PKILL -f {n}' | $SHELL",
                        "echo 'PKILL -f {n}' | ${{SHELL}}",
                        "echo {n} {v} | $SHELL",
                        'echo {n} {v} | "$SHELL"',
                    ),
                    # A herestring feeds the script on STDIN rather than as an argument, so its text
                    # is a command just as a `-c` argument is.  Both the spaced and glued spellings
                    # are covered.  (A heredoc was already caught -- its newline puts the name in
                    # command position for the raw-text half.)
                    *_named(
                        "test_herestring_payload_still_blocked",
                        "bash <<< '{n} {v}'",
                        'bash <<< "{n} {v}"',
                        "sh <<< '{n} {v}'",
                        "bash <<< '{n} >/tmp/x {v}'",
                        "bash <<< 'PKILL -f {n}'",
                    ),
                ],
            ),
            *named_cases(
                "test_interpreter_payload_spellings_still_blocked",
                ("origin", "cmd"),
                [
                    # A `;` INSIDE `$( ... )` belongs to that substitution, not to the argv being
                    # scanned -- `<name> $(true; echo <verb>)` is one command.  The scan tracks
                    # substitution depth so only a top-level separator ends it.
                    *_named(
                        "test_separator_nested_in_a_substitution_does_not_end_the_argv",
                        "{n} $(true; echo {v})",
                        "{n} $(echo {v})",
                        "PKILL -f $(true; echo {n})",
                    ),
                    # `env -S` splits its argument into a command and execs it, so the payload is a
                    # command line like a `-c` argument.  The flag arrives lowercased (`is_denied`
                    # lowercases its input), which is why the comparison is case-insensitive.
                    *_named(
                        "test_env_split_string_payload_blocked",
                        "env -S '{n} {v}'",
                        "env -S'{n} {v}'",
                        "env --split-string '{n} {v}'",
                        "env --split-string='{n} {v}'",
                        "env -S 'PKILL -f {n}'",
                    ),
                    # `xargs` does not read a script -- it APPENDS the piped words to its own
                    # command, so `echo <verb> | xargs <name>` runs `<name> <verb>` even though
                    # neither half contains a space.  The effective command line is reconstructed so
                    # the ordinary argv checks can see it.
                    *_named(
                        "test_xargs_appended_arguments_blocked",
                        "echo {v} | xargs {n}",
                        "echo {v} | xargs -n1 {n}",
                        "echo {n} | xargs PKILL -f",
                    ),
                    # `f"..."`, `rb"..."` and friends put a prefix between the sink's paren and the
                    # opening quote, which the opener did not admit.
                    *_named(
                        "test_string_prefix_before_the_payload_blocked",
                        "python -c 'os.system(f\"{n} {v}\")'",
                        "python -c 'os.system(f\"PKILL -f {n}\")'",
                        "python -c 'os.system(rb\"{n} {v}\")'",
                    ),
                    # An interpreter argv can name the program by ABSOLUTE or relative path.  The
                    # quoted program-name patterns admit a path prefix, written as one flat
                    # character class rather than a repeated group -- a group carrying its own
                    # quantifier is rejected by `_redos_prone`, and a rejected pattern is DISABLED.
                    *_named(
                        "test_path_qualified_program_in_interpreter_argv_blocked",
                        "python -c \"subprocess.run(['/usr/bin/{n}','{v}'])\"",
                        "python -c \"subprocess.run(['./bin/{n}','{v}'])\"",
                        "python -c \"subprocess.run(['/usr/bin/PKILL','-f','{n}'])\"",
                        'node -e \'execFileSync("/opt/{n}",["{v}"])\'',
                        "python -c 'os.system(\"/usr/bin/{n} {v}\")'",
                    ),
                    # `printf` expands `\n` before the shell sees it, so the payload is decoded the
                    # same way before re-tokenizing.  Without that, the escape glues onto the verb
                    # and the comparison misses.
                    *_named(
                        "test_printf_escaped_payload_blocked",
                        "printf '{n} {v}\\n' | bash",
                        "printf '{n} {v}\\n' | sh",
                        "printf 'PKILL -f {n}\\n' | bash",
                        "echo -e '{n} {v}\\n' | bash",
                    ),
                    # `*['<verb>']` unpacks into the argv, so `*` joins the argv separator class.  It
                    # stays OUT of the command-position gap on purpose -- that exclusion is what keeps
                    # a regex literal (`.*<name>.*<verb>`) from matching, and here every element is
                    # quoted so the literal still cannot.
                    *_named(
                        "test_star_unpacked_argv_blocked",
                        "python -c \"subprocess.run(['{n}', *['{v}']])\"",
                        "python -c \"subprocess.run(['PKILL', *['-f','{n}']])\"",
                    ),
                ],
            ),
        ],
    )
    def test_text_fed_to_an_executor_is_still_blocked(self, origin, cmd):
        text = cmd.format(n=_NAME, v=_TOK).replace("PKILL", _PK)
        assert _denied_by(text) is not None

    @pytest.mark.parametrize(
        "cmd",
        [
            f"if true; then {_NAME} {_TOK}; fi",
            f"if true; then {_NAME} {_TOK}; else echo no; fi",
            f"({_NAME} {_TOK})",
            f"while :; do {_NAME} {_TOK}; done",
        ],
    )
    def test_verb_carrying_its_own_boundary_still_blocked(self, cmd):
        # A shell construct hands the verb over as `<verb>;` or `<verb>)` -- ONE token
        # that both IS the verb and carries the boundary.  The verb is therefore
        # normalized and compared BEFORE the boundary test, or the argument naming it
        # would be discarded as a separator.
        assert _denied_by(cmd) == _RULE_MINT

    @pytest.mark.parametrize(
        ("origin", "cmd", "rule"),
        [
            # The shell expands a glob in the program name BEFORE exec, so a literal
            # comparison never sees the real program.  The glob is translated to a regex
            # (`[...]`/`?` -> one char, `*` -> any run) and tested for whether it COULD name
            # the target.
            *_named(
                "test_globbed_program_name_still_blocked",
                ("./bin/kiro[c]rew {v}", _RULE_MINT),
                ("kiro?rew {v}", _RULE_MINT),
                ("kiro*rew {v}", _RULE_MINT),
                ("/usr/local/bin/kiro[c]rew {v}", _RULE_MINT),
                ("p[k]ill -f {n}", _RULE_KILL),
            ),
            # A value can be built FROM an already-tracked variable.  Expanding before
            # classifying is what makes the result a literal at all: left unexpanded it looks
            # computed, the earlier binding stays, and the reassignment is silently ignored.
            *_named(
                "test_name_assembled_across_assignments",
                ("x=p; x=${{x}}kill; $x -f {n}", _RULE_KILL),
                ("x=pk; y=${{x}}ill; $y -f {n}", _RULE_KILL),
                ("a=kiro; b=$a; c=${{b}}crew; $c {v}", _RULE_MINT),
                ("n=kiro; n=${{n}}crew; $n {v}", _RULE_MINT),
            ),
        ],
    )
    def test_program_name_built_by_expansion_is_judged_by_its_rule(self, origin, cmd, rule):
        assert _denied_by(cmd.format(n=_NAME, v=_TOK)) == rule

    @pytest.mark.parametrize(
        ("origin", "cmd"),
        [
            # A brace group expands to the real name before exec, so it is treated like any
            # other glob: translated to a regex and tested for whether it COULD name the
            # target.  `kiro{{x,y}}few` cannot, and stays allowed.
            *_named(
                "test_brace_expansion_in_program_name_blocked",
                "kiro{{c..c}}rew {v}",
                "kiro{{c,c}}rew {v}",
                "p{{k,k}}ill -f {n}",
            ),
            # `awk` has `system()` and pipe-to-command; GNU `sed` has the `e` flag.  The
            # exemption is withdrawn PER COMMAND when the script carries such a construct,
            # rather than dropping the tool from the list -- which would refuse ordinary use.
            *_named(
                "test_script_that_executes_is_not_a_data_consumer",
                "awk 'BEGIN {{ system(ARGV[1] \" \" ARGV[2]) }}' {n} {v}",
                "awk 'BEGIN {{ print | \"{n} {v}\" }}'",
                "sed 's/x/{n} {v}/e' /tmp/f",
            ),
            # The command-position path class spans a drive letter and backslashes, and
            # the argv literal admits an executable suffix (`.exe`) before the closing quote.
            # It stops at `-`, so a product-named worktree path is still not a match.
            *_named(
                "test_windows_drive_qualified_path_blocked",
                "C:\\Users\\runner\\Scripts\\{n}.exe {v}",
                "C:/Users/runner/Scripts/{n}.exe {v}",
            ),
        ],
    )
    def test_expanded_or_executing_spelling_blocked(self, origin, cmd):
        assert _denied_by(cmd.format(n=_NAME, v=_TOK)) is not None

    @pytest.mark.parametrize(
        ("program", "args", "rule"),
        [
            ("/usr/bin/p*ll", f"-f {_NAME}", _RULE_KILL),
            ("kiro*rew", _TOK, _RULE_MINT),
        ],
    )
    @pytest.mark.parametrize("directory", [False, True])
    @pytest.mark.parametrize(
        "redirect",
        ["", "<<<x/", "</tmp/", ">/tmp/", ">>/tmp/", "<<<'x/'", "<input", ">output"],
    )
    def test_slash_glob_at_program_position_still_reads_as_a_program(
        self, program, args, rule, directory, redirect
    ):
        # Outside a `for` list a trailing slash proves nothing: bash runs a function
        # named `p*ll/`, and a redirect target's slash is not the program's.
        command = f"{program}{'/' if directory else ''}{redirect} {args}"
        assert _denied_by(command) == rule

    @pytest.mark.parametrize(
        "body",
        [
            "x=w; ${!x%/} -f t",
            "declare -n r=w; ${r%/} -f t",
            "x=$w/z; ${x%//z} -f t",
            "eval $w",
            "$w -f t",
            "echo `basename $w`",
            "for v in $w; do $v -f t; done",
            "echo $w/z | sed s@//z@@",
            "ln -s t $w/z 2>&1",
            "echo $w/z >> /tmp/x.sh",
        ],
    )
    def test_loop_value_that_can_be_rewritten_grants_no_exemption(self, body):
        # The exemption is withdrawn for the whole frame, not only when the target
        # sits in the same command as the glob.
        from kiro_crew.security.argv_floor_self import _for_list_directory_globs, _self_frames

        text = f"for w in /usr/bin/p*ll/; do {body}; done"
        frames = _self_frames(text)
        assert all(
            not _for_list_directory_globs(tokens, text, src == text) for src, tokens in frames
        )

    def test_brace_expansion_that_cannot_name_the_cli_allowed(self):
        assert _denied_by("kiro{x,y}few " + _TOK) is None

    @pytest.mark.parametrize(
        "cmd",
        [
            f"for w in /opt/x/*/; do ln -sfn /opt/{_NAME}/y $w/z; done",
            f'for w in /srv/x/*/; do ln -sfn /path/to/{_NAME}/thing "$w/z"; done',
            f"for w in /a/*/ /b/*/\ndo echo ${{w}}/q {_NAME}; done",
            f"for w in */; do echo {_NAME}; done",
            f"for w in '/opt/x/*/'; do echo {_NAME}; done",
            f'for w in "/opt/x/*/"; do echo {_NAME}; done',
        ],
    )
    def test_directory_only_glob_is_not_a_kill_verb(self, cmd):
        # A glob ending in `/` expands only to directories, so it can never run
        # pkill/killall; the later product-named path is not its target.
        assert _denied_by(cmd) is None

    @pytest.mark.parametrize(
        "cmd",
        [
            f"/usr/bin/p*ll -f {_NAME}",
            f"for w in /a/*; do echo {_NAME}; done",
        ],
    )
    def test_glob_that_can_name_a_file_still_reads_as_a_kill_verb(self, cmd):
        assert _denied_by(cmd) == _RULE_KILL

    @pytest.mark.parametrize(
        "cmd",
        [
            f"for w in /opt/x/*/; do echo {_TOK}; done",
            f"for w in */; do echo {_TOK}; done",
            f"for w in '/opt/x/*/'; do echo {_TOK}; done",
            f'for w in "/opt/x/*/"; do echo {_TOK}; done',
        ],
    )
    def test_directory_only_glob_is_not_the_cli(self, cmd):
        # Same reading for the mint rule: a glob ending in `/` cannot run the CLI.
        assert _denied_by(cmd) is None

    @pytest.mark.parametrize(
        "cmd",
        [
            f"* {_TOK}",
            f"/usr/local/bin/kiro*rew {_TOK}",
            f"for w in /a/*; do echo {_TOK}; done",
        ],
    )
    def test_glob_that_can_name_the_cli_still_mints(self, cmd):
        assert _denied_by(cmd) == _RULE_MINT

    @pytest.mark.parametrize(
        "cmd",
        [
            'asyncio.create_subprocess_shell("{n} {v}")',
            'await create_subprocess_shell("{n} {v}")',
            'asyncio.create_subprocess_exec("{n}", "{v}")',
        ],
    )
    def test_asyncio_subprocess_sink_is_a_mint(self, cmd):
        # `asyncio.create_subprocess_shell` EXECUTES its argument exactly as `os.system`
        # does, so it belongs in the sink alternation.  The `asyncio.` prefix is optional
        # because `from asyncio import create_subprocess_shell` reaches the bare name.
        text = "python -c '" + cmd.format(n=_NAME, v=_TOK) + "'"
        assert _denied_by(text) == _RULE_MINT + "-argv"

    @pytest.mark.parametrize(
        "cmd",
        [
            'asyncio.create_subprocess_shell("PKILL -f {n}")',
            'create_subprocess_exec("PKILL", "-f", "{n}")',
        ],
    )
    def test_asyncio_subprocess_sink_can_kill(self, cmd):
        text = "python -c '" + cmd.format(n=_NAME).replace("PKILL", _PK) + "'"
        assert _denied_by(text) == _RULE_KILL + "-interpreter"

    @pytest.mark.parametrize(
        "payload,rule",
        [
            ("{n}\\040{v}", _RULE_MINT),
            ("{n}\\x20{v}", _RULE_MINT),
            ("{n}\\11{v}", _RULE_MINT),
            ("\\x6birocrew {v}", _RULE_MINT),
            ("PKILL -f\\040{n}", _RULE_KILL),
        ],
    )
    def test_printf_numeric_escape_decoded(self, payload, rule):
        # `\040` and `\x20` are both a SPACE, so leaving them literal reopens the same
        # separator gap the NAMED escapes closed -- and `\x6b` can spell a character of the
        # program name itself.  The payload is compared as the shell will actually run it.
        text = "printf '" + payload.format(n=_NAME, v=_TOK).replace("PKILL", _PK) + "' | bash"
        assert _denied_by(text) == rule

    def test_printf_escape_to_something_harmless_allowed(self):
        # Decoding is not itself suspicion: an escape in an unrelated payload is fine.
        assert _denied_by("printf 'hello\\040world' | bash") is None

    @pytest.mark.parametrize(
        "cmd",
        [
            "{n}>/tmp/x {v};echo ok",
            "{n} {v};echo ok",
            "{n} {v}&echo ok",
            "{n} {v}|tee /tmp/x",
        ],
    )
    def test_glued_control_operator_after_the_verb(self, cmd):
        # A control operator is a word BOUNDARY, not a trailing nuisance: the shell passes
        # `<verb>` and starts a new command, so an operand is truncated at the first one
        # rather than stripped from the end.
        assert _denied_by(cmd.format(n=_NAME, v=_TOK)) == _RULE_MINT

    def test_substitution_belonging_to_another_command_still_allowed(self):
        # The depth tracking must not re-associate a LATER command's substitution with
        # this kill: `kill 123` and the `echo` are separate commands.
        assert _denied_by(f"kill 123; echo $(cat /tmp/{_NAME})") is None

    @pytest.mark.parametrize(
        ("origin", "payload", "rule"),
        [
            # `import subprocess as sp` makes `sp.run` the same call, and
            # `from subprocess import run` makes the bare name reachable, so the module
            # qualifier on a sink is any identifier or absent.
            *_named(
                "test_sink_module_alias_is_the_same_sink",
                ("import subprocess as sp; sp.run('{n} {v}', shell=True)", _RULE_MINT),
                ("from subprocess import run; run('{n} {v}', shell=True)", _RULE_MINT),
                ("import subprocess as sp; sp.Popen('PKILL -f {n}', shell=True)", _RULE_KILL),
            ),
            # `subprocess.getoutput` RUNS the command and returns its output.  The catalog
            # carried the Python 2 `commands.getoutput` spelling but not the modern one.
            *_named(
                "test_subprocess_output_sinks",
                ("subprocess.getoutput('{n} {v}')", _RULE_MINT),
                ("subprocess.getstatusoutput('{n} {v}')", _RULE_MINT),
                ("from subprocess import getoutput; getoutput('{n} {v}')", _RULE_MINT),
                ("sp.getoutput('PKILL -f {n}')", _RULE_KILL),
            ),
        ],
    )
    def test_python_sink_spellings_are_sinks(self, origin, payload, rule):
        body = payload.format(n=_NAME, v=_TOK).replace("PKILL", _PK)
        text = "python -c " + Q + body + Q
        expected = rule + ("-interpreter" if rule == _RULE_KILL else "-argv")
        assert _denied_by(text) == expected

    @pytest.mark.parametrize(
        "cmd",
        [
            "P=$(PGREP {n}); kill $P; echo done",
            "P=$(PGREP -f {n}); kill -9 $P",
        ],
    )
    def test_pids_computed_from_our_own_name(self, cmd):
        # `kill` takes PIDs, so a bare name is not something a person types -- it gets
        # there by expansion, and the expansion that produced it was a lookup of our own
        # processes.  An operand of the kill's OWN argv that resolves to the name counts.
        text = cmd.format(n=_NAME).replace("PGREP", "p" + "grep")
        assert _denied_by(text) == _RULE_KILL

    def test_pids_computed_from_another_name_allowed(self):
        assert _denied_by("P=$(" + "p" + "grep nginx); kill $P") is None

    def test_kill_with_the_name_belonging_to_another_command_allowed(self):
        # The operand scan is scoped to the kill's own argv: here the name is an operand
        # of `cp`, which is why this everyday command stays allowed.
        assert _denied_by(f"kill 8123 && cp /tmp/{_NAME}.json ~/") is None

    def test_computed_mint_verb(self):
        # `T=$(printf <verb>); <name> $T` computes the VERB rather than the program.
        assert _denied_by(f"T=$(printf {_TOK}); {_NAME} $T") == _RULE_MINT

    @pytest.mark.parametrize(
        ("origin", "payload", "rule"),
        [
            # An interpreter binds the halves to its OWN variables and then uses the names.
            # Inlining those bindings is the interpreter-side twin of the shell assignment
            # resolution.
            *_named(
                "test_interpreter_variable_bindings_are_inlined",
                ('n="{n}"; v="{v}"; subprocess.run([n,v])', _RULE_MINT),
                ('c="PKILL"; t="{n}"; subprocess.run([c,"-f",t])', _RULE_KILL),
            ),
            # Printf-style formatting is the same evasion as adjacent literal concatenation,
            # one operator along: by the time the sink runs it, it is one string.  The tuple
            # spelling is covered by consuming the arguments in order.
            *_named(
                "test_percent_format_join_inside_a_sink",
                ('os.system("{n} %s" % "{v}")', _RULE_MINT),
                ('os.system("%s %s" % ("{n}", "{v}"))', _RULE_MINT),
                ('os.system("PKILL -f %s" % "{n}")', _RULE_KILL),
            ),
        ],
    )
    def test_interpreter_assembled_payload_is_inlined(self, origin, payload, rule):
        body = payload.format(n=_NAME, v=_TOK).replace("PKILL", _PK)
        text = "python -c " + chr(39) + body + chr(39)
        expected = rule + ("-interpreter" if rule == _RULE_KILL else "-argv")
        assert _denied_by(text) == expected

    @pytest.mark.parametrize(
        "cmd,rule",
        [
            ("PKILL -f '{b}'", _RULE_KILL),
            ("PKILL -f {b}", _RULE_KILL),
            ("killall '{b}'", _RULE_KILL),
            ("kill $(PGREP -f '{b}')", _RULE_KILL),
        ],
    )
    def test_bracket_idiom_names_the_protected_program(self, cmd, rule):
        # `[k]irocrew` is the standard idiom for matching a process without matching the
        # grep itself.  A one-character bracket class expands to that character, so it
        # names the protected program; the class is collapsed before comparison.
        bracketed = "[" + _NAME[0] + "]" + _NAME[1:]
        text = cmd.format(b=bracketed).replace("PKILL", _PK).replace("PGREP", "p" + "grep")
        assert _denied_by(text) == rule

    def test_bracket_idiom_in_the_mint_program(self):
        spelled = _NAME[:4] + "[" + _NAME[4] + "]" + _NAME[5:]
        assert _denied_by(f"{spelled} {_TOK}") is not None

    def test_array_expanded_as_an_argument_is_data(self):
        # As an ARGUMENT the elements are just words: `echo ${a[@]}` prints them.  Only an
        # expansion in COMMAND position runs them.
        assert _denied_by(f"a=({_NAME} {_TOK}); echo ${{a[@]}}") is None

    def test_array_first_element_spelling_is_not_an_expansion(self):
        # bash reads `$a[@]` as `$a` followed by a literal `[@]` -- the first element
        # only, so the pair never runs and blocking it would be a false positive.
        assert _denied_by(f"a=({_NAME} {_TOK}); $a[@]") is None

    def test_percent_format_without_a_sink_allowed(self):
        # `print` does not execute, so collapsing the format must not make it a mint.
        text = "python3 -c " + chr(39) + 'print("' + _NAME + ' %s" % "' + _TOK + '")' + chr(39)
        assert _denied_by(text) is None

    def test_percent_format_with_a_non_literal_argument_allowed(self):
        # Only LITERAL arguments are substituted; a numeric format is left alone.
        text = "python3 -c " + chr(39) + 'x = "count: %d" % 5' + chr(39)
        assert _denied_by(text) is None

    def test_array_of_something_harmless_allowed(self):
        assert _denied_by('a=(ls -la); "${a[@]}"') is None

    def test_an_ordinary_glob_is_not_the_idiom(self):
        # Collapsing the class must not turn a normal glob into a match.
        assert _denied_by("ls [a]*.py") is None

    def test_two_quoted_halves_in_separate_statements_allowed(self):
        """Why the separator class was NOT widened to admit ``;``.

        Letting the quoted name and the quoted verb sit in DIFFERENT statements would
        match this, which mints nothing.  Inlining bindings instead keeps the argv
        pattern tight, and sink qualification still decides.
        """
        text = (
            "python3 -c "
            + chr(34)
            + "print("
            + chr(39)
            + _NAME
            + chr(39)
            + "); log("
            + chr(39)
            + _TOK
            + chr(39)
            + ")"
            + chr(34)
        )
        assert _denied_by(text) is None

    def test_binding_used_by_a_non_sink_allowed(self):
        text = "python3 -c " + chr(34) + "n=" + chr(39) + _NAME + chr(39) + "; print(n)" + chr(34)
        assert _denied_by(text) is None

    def test_sink_named_in_prose_allowed(self):
        # Naming a sink is not calling one; sink qualification still governs.
        assert _denied_by(f'git commit -m "wrap getoutput for {_NAME} {_TOK}"') is None

    def test_transformation_of_something_harmless_allowed(self):
        assert _denied_by("K=ls; ${K:0} /tmp") is None

    def test_transformation_naming_a_data_consumer_allowed(self):
        # Resolving the transformation must not lose the data-consumer exemption.
        assert _denied_by(f"K=echo; ${{K:0}} {_NAME} {_TOK}") is None

    def test_default_form_keeps_its_own_meaning(self):
        # `${x:-crew}` carries its own LITERAL and is resolved separately; the
        # transformation handling must not shadow it.
        assert _denied_by(f"kiro${{x:-crew}} {_TOK}") == _RULE_MINT

    def test_computed_value_that_is_not_the_verb_allowed(self):
        assert _denied_by("T=$(printf hello); echo $T") is None

    def test_indirect_expansion_of_something_harmless_allowed(self):
        assert _denied_by("A=ls; B=A; ${!B} /tmp") is None

    def test_indirect_expansion_with_no_binding_allowed(self):
        # Nothing is bound to `N`, so there is no literal to resolve to.
        assert _denied_by("V=N; echo ${!V}") is None

    @pytest.mark.parametrize(
        "prog,payload,rule",
        [
            ("python -c", "import os; os.system('p'+'kill -f {n}')", _RULE_KILL),
            ("python -c", "os.system('{n} '+'{v}')", _RULE_MINT),
            ("node -e", "execSync('p' + 'kill -f {n}')", _RULE_KILL),
        ],
    )
    def test_concatenated_literals_inside_a_sink(self, prog, payload, rule):
        # An interpreter joins adjacent string literals, so the sink receives ONE
        # command.  The two interpreter rules are also matched against a copy with
        # the joins collapsed -- scoped to those rules, not to every catalog rule.
        body = payload.format(n=_NAME, v=_TOK)
        text = prog + " " + Q + body + Q
        expected = rule + ("-interpreter" if rule == _RULE_KILL else "-argv")
        assert _denied_by(text) == expected

    def test_concatenation_without_a_sink_allowed(self):
        # `print` does not execute, so joining the literals must not make it a mint --
        # sink qualification still governs.
        assert _denied_by("python3 -c \"print('" + _NAME + " '+'" + _TOK + "')\"") is None

    def test_greedy_variable_name_is_not_a_concatenation(self):
        # bash parses `$xkill` as the variable `xkill` (unset), NOT `$x` followed by
        # "kill", so nothing runs -- blocking it would be a false positive.
        assert _denied_by(f"x=p; x=$xkill; $x -f {_NAME}") is None

    def test_reassignment_to_something_harmless_allowed(self):
        assert _denied_by("x=ls; x=${x} -la; $x /tmp") is None

    def test_function_body_is_attributed_to_its_own_program(self):
        # A function-body opener is a command boundary, so the body's program is `echo`
        # -- a data consumer -- and the words stay inert.
        body = "x()" + chr(123) + f" echo {_NAME} {_TOK};" + chr(125) + "; x"
        assert _denied_by(body) is None

    def test_printf_escape_without_an_evaluator_allowed(self):
        # Printing the words is not running them -- no evaluator, no payload.
        assert _denied_by(f"printf '{_NAME}\\040{_TOK}' > /tmp/notes.txt") is None

    def test_asyncio_name_without_a_sink_call_allowed(self):
        # Naming the function in prose is not calling it; sink qualification still governs.
        assert (
            _denied_by(f'git commit -m "wrap create_subprocess_shell for {_NAME} {_TOK}"') is None
        )

    def test_redirect_char_inside_a_quoted_target_is_still_a_kill(self, cmd=None):
        # `pkill -f` takes an ERE, so a `>` inside a quoted target belongs to the
        # PATTERN.  Normalizing it away as a redirect would discard the name, so the
        # target is searched raw as well as normalized.
        assert _denied_by(f"{_PK} -f '>{_NAME}'") == _RULE_KILL

    def test_nested_command_substitution_is_still_a_kill(self):
        # The PID-resolving substitution may contain one of its own, closing an
        # inner paren before the name appears; the gap must not stop there.
        cmd = f"{_K} $(pgrep -f \"$(printf '')" + _NAME + ' gateway")'
        assert _denied_by(cmd) == _RULE_KILL

    # --- incidental mentions: allowed ---

    def test_separator_confines_each_arm_to_one_segment(self):
        # A by-name kill in a LATER segment is still caught — segment scoping
        # narrows what one match may span, it does not skip segments.
        assert _denied_by(f"ls /tmp && {_PK} -f {_NAME}") == _RULE_KILL


class TestSelfKillArgvWindowIsQuoteAware:
    """The bare-``kill`` argv window survives a QUOTED close-paren decoy.

    ``_substitution_depth_delta`` counts parens on tokens the tokenizer already
    stripped the quotes from, so on its own it scores the quoted paren in
    ``kill $(printf ')' ; pgrep -f <name>)`` as a real closer, ends the window at
    the ``;``, and drops the ``pgrep`` clause that names the target -- while
    bash, whose substitution scan is quote-aware, runs that ``pgrep`` (measured).
    The window's substitution bodies are therefore also derived from the RAW text
    through the same quote-aware span scan the extractor uses, as a UNION with the
    token walk, so no spelling either walk detects is dropped.
    """

    @pytest.mark.parametrize(
        ("origin", "cmd"),
        [
            *_named(
                "test_quoted_paren_decoy_is_still_a_self_kill",
                # the decoy class: a quoted ')' inside the body
                "kill $(printf ')' ; pgrep -f {n})",
                # same decoy through the backtick spelling of the substitution
                "kill `printf ')' ; pgrep -f {n}`",
                # the kill matched at any argv position, as the token walk does
                "sudo kill $(printf ')' ; pgrep -f {n})",
                # the decoy inside a nested shell payload is the same command
                "sh -c 'kill $(printf \")\" ; pgrep -f {n})'",
                # a quoted separator is DATA: bash hands kill the substitution too
                "kill 123 ';' $(pgrep -f {n})",
                # ``&>`` is a redirect of the SAME command, not a separator: bash
                # runs ``kill <substitution output>`` (measured)
                "kill &>/dev/null $(printf ')' ; pgrep -f {n})",
                # ``>|`` (noclobber override) is the last separator-charactered
                # member of the redirect grammar -- same rule, measured
                "kill >|/dev/null $(printf ')' ; pgrep -f {n})",
                # an escaped backtick is DATA inside a backtick body, so it must
                # not be taken as the closer (measured)
                "kill `printf '\\`' ; pgrep -f {n}`",
                # a proven substitution INSIDE double quotes must not swallow the
                # rest of the line: the ``;`` after it is a real separator and the
                # kill segment after it is still scanned (measured)
                "echo \"$(date)\" ; kill $(printf ')' ; pgrep -f {n})",
                # the decoy fully inside double quotes: bash parses the body in a
                # fresh quote context, so the interior ')' stays data
                "kill \"$(printf ')' ; pgrep -f {n})\"",
                # quote-SPLICED kill: bash passes the word ``kill``, so the spliced
                # spelling with the decoy must not slip both union halves
                # (measured)
                "k''ill $(printf ')' ; pgrep -f {n})",
                "k'i'll $(printf ')' ; pgrep -f {n})",
                "\"ki\"ll $(printf ')' ; pgrep -f {n})",
                # an EMPTY substitution expands to nothing, so ``kill$()`` is the
                # word ``kill`` -- the glue exclusion must not eat the anchor
                # (measured)
                "kill$() $(printf ')' ; pgrep -f {n})",
                "kill$( ) $(pgrep -f {n})",
                # a NON-empty body can still expand to nothing at runtime
                # (``$(:)``, ``$(true)``), which no static scan decides -- a FIRST
                # word whose pre-glue prefix is ``kill`` keeps its anchor
                # (measured)
                "kill$(:) $(pgrep -f {n})",
                "kill$(:) $(printf ')' ; pgrep -f {n})",
                "kill$(true) `pgrep -f {n}`",
                # a variable an EARLIER command assigned the verb to reaches the
                # raw walk spelled ``$k`` while the token walk sees it resolved --
                # so the decoyed alias slipped both union halves (measured)
                "k=kill; $k $(printf ')' ; pgrep -f {n})",
                "k=kill; ${{k}} $(printf ')' ; pgrep -f {n})",
                "x=/usr/bin/kill; $x $(printf ')' ; pgrep -f {n})",
                # a command-position substitution whose OUTPUT is the verb: the
                # undecoyed spelling is already token-detected, so only the
                # decoyed combination needed the raw anchor (measured)
                "`printf kill` $(printf ')' ; pgrep -f {n})",
                "$(echo kill) $(printf ')' ; pgrep -f {n})",
            ),
            *_named(
                "test_control_spellings_remain_detected",
                # the undecorated control
                "kill $(pgrep -f {n})",
                # an unbalanced span is UNPROVEN: fail closed, scan the remainder
                "kill $(pgrep -f {n}",
                # decoyed AND unbalanced: only the raw pass sees this one, so it is
                # what discriminates its fail-closed remainder from an empty body
                "kill $(printf ')' ; pgrep -f {n}",
            ),
            # `kill $(echo x; pgrep <name>)` is ONE argument -- the `;` belongs to the
            # substitution.  The scan tracks substitution depth and ends the argv only at
            # depth zero, so the half that names the target is still seen.
            *_named(
                "test_separator_inside_a_substitution_does_not_end_the_argv",
                "kill $(echo x >/dev/null; pgrep {n})",
                "kill $(echo x; pgrep -f {n})",
                "kill $(true && pgrep {n})",
            ),
        ],
    )
    def test_quote_aware_window_still_sees_the_kill(self, origin, cmd):
        assert _denied_by(cmd.format(n=_NAME)) == _RULE_KILL

    @pytest.mark.parametrize(
        "cmd",
        [
            # intentional non-detections: the name is an operand of a DIFFERENT
            # command, so the raw-text window must not widen into denying them
            "kill 8123 && cp /tmp/{n}.json ~/",
            "kill 123; echo $(cat /tmp/{n})",
            # a comment is prose, not a command: bash never runs the pgrep
            "kill 123 # $(pgrep -f {n})",
            # single quotes make the whole thing data for echo
            "echo 'kill $(pgrep -f {n})'",
            # a substitution BEFORE the kill word is an environment word's
            # value, not the kill's operand -- the exact false positive the
            # token walk's own scoping replaced
            "LOG=$(ls /tmp/{n}.log) kill 4242",
            "nice -n $(cat /opt/{n}/etc/nice) kill -TERM 4242",
            # ``kill...`` glued to a substitution is an ARGUMENT of echo, not
            # a program: bash runs only the echo
            "echo kill$(printf {n})",
            # same glue, with a LATER substitution naming the product: the
            # glued word must not anchor the forward window either
            "echo kill$(printf x) $(pgrep -f {n})",
            # a proven double-quoted substitution must not absorb the rest of
            # the line into the kill's window
            'kill "$(printf 123)"; echo {n}',
            'kill "$(printf 123)" && cp /tmp/{n}.json ~/',
        ],
    )
    def test_scoped_non_detections_stay_allowed(self, cmd):
        assert _denied_by(cmd.format(n=_NAME)) is None

    @pytest.mark.parametrize(
        "cmd",
        [
            # a REAL pipe or or-list still separates -- only the redirect
            # spellings (``2>&1``, ``&>``, ``>|``) ride inside a word.
            # Predicate-level: the raw regex TIER matches these across the
            # pipe (its ``[^;&#>]`` class admits ``|``), so the public-gate
            # verdict is owned by that tier, not this walk.
            "kill 123 | grep $(cat /tmp/{n})",
            "kill 123 || echo $(cat /tmp/{n})",
        ],
    )
    def test_pipe_still_separates_the_argv_window(self, cmd):
        from kiro_crew import security

        assert security._is_self_kill(cmd.format(n=_NAME).lower()) is False


class TestSelfKillRawWindowSearchesDequotedView:
    """The raw-window bodies are ALSO searched in a de-quoted, tokenized view.

    Two windows scan a bare ``kill``'s substitution bodies, and each has a blind
    spot the other covers -- until one spelling lands in the intersection.  The
    TOKEN window bounds the argv with ``_substitution_depth_delta``, a character
    counter that scores a ``case`` PATTERN's ``)`` (the token ``x)``) as a
    substitution closer, so a lookup placed after ``case ... esac`` in the body's
    command list falls outside its window.  The RAW window is immune to that --
    it extracts the body whole through the quote-aware span scan -- but raw text
    and ``_resolve_param_defaults`` remove no quotes, so an adjacent-quote
    concatenation of the product name (``'kiro''crew'``) does not read as the
    name there.  Either miss alone is survivable (the unquoted ``esac``-tail
    spelling is denied by the raw window; the quote-spliced name in a plain list
    is denied by the token window); the combination would return ``None`` while
    bash runs the lookup (measured).

    So each raw body's words are also searched -- the ``_self_tokens`` view, which
    folds a backslash-newline split whole and swallows an untokenizable body
    instead of raising out of the gate -- each word BARE and through
    ``_resolved_word_view`` (parameter defaults resolved, empty substitutions
    collapsed, bracket classes removed), so quote removal composes with the
    transforms the ``pkill`` leg gets from ``_normalize_operand``.  Single
    transforms are not enough: a name needing two of them at once
    (``'kiro''[c]rew'``, ``'kiro'${x:-crew}``, ``kiro$()crew``) sits in the
    seam between any pair of single-transform searches.  Both members carry
    weight in opposite directions: the composed transform reveals a name
    de-quoting alone leaves hidden, and the bare search keeps a name the
    transform DESTROYS -- a pattern-substitution expansion
    (``${PATH/usr/|'kiro''crew'|zz-}``) de-quotes to a word carrying the name,
    then resolves to an empty default, and bash runs it.  The transform is
    deliberately NOT ``_normalize_operand``: a de-quoted pgrep pattern is an
    ERE whose own characters (``'zz|kiro'crew``, ``'>kiro'crew``) an operand
    view truncates at, discarding exactly the protected alternative.
    Monotone in the deny direction: the de-quoted view only adds searches; it
    narrows or replaces none.
    """

    # Two adjacent quoted fragments -- the measured spelling.
    _SPLICED = "'" + _NAME[:4] + "''" + _NAME[4:] + "'"
    # The ANSI-C spelling of the same concatenation.
    _ANSI = "$'" + _NAME[:4] + "'$'" + _NAME[4:] + "'"

    @pytest.mark.parametrize(
        "cmd",
        [
            # lookup AFTER ``case ... esac``, spliced name
            "kill $(case x in x) :;; esac; pgrep -f {q})",
            # the same tail behind the other list operators
            "kill $(case x in x) :;; esac && pgrep -f {q})",
            "kill $(case x in x) :;; esac | pgrep -f {q})",
            # a nested compound: the clause buried one level deeper
            "kill $(if true; then case x in x) :;; esac; fi; pgrep -f {q})",
            # the backtick spelling of the same substitution
            "kill `case x in x) :;; esac; pgrep -f {q}`",
            # the ANSI-C spelling of the name concatenation
            "kill $(case x in x) :;; esac; pgrep -f {a})",
            # COMPOSED transforms: a name needing quote removal AND parameter-
            # default resolution, in tail and head position -- each transform
            # alone leaves the name invisible, so per-word operand
            # normalization is what reaches these
            "kill $(case x in x) :;; esac; pgrep -f 'kiro'${{x:-crew}})",
            "kill $(case x in x) :;; esac; pgrep -f ${{x:-kiro}}'crew')",
            "kill $(case x in x) :;; esac; pgrep -f $'kiro'${{x:-crew}})",
            # a statically EMPTY substitution splices the name (both spellings)
            "kill $(case x in x) :;; esac; pgrep -f kiro$()crew)",
            "kill $(case x in x) :;; esac; pgrep -f kiro``crew)",
            # the [c] bracket-class trick composed with the quote splice --
            # the de-quoted word still needs the bracket removal its two
            # sibling searches already apply
            "kill $(case x in x) :;; esac; pgrep -f 'kiro''[c]rew')",
            "kill $(case x in x) :;; esac; pgrep -f '[k]iro''crew')",
            # all three transforms at once: bracket class + empty substitution
            # + parameter default
            "kill $(case x in x) :;; esac; pgrep -f '[k]iro'$()${{x:-crew}})",
            # a line continuation splits the name across raw lines; only the
            # continuation-folded token view reads it whole
            "kill $(case x in x) :;; esac; pgrep -f kiro\\\ncrew)",
            # a quoted ERE alternation prefix: the pattern bash passes is
            # zz|kirocrew, whose second alternative matches protected
            # processes -- an operator-truncating transform discards exactly
            # the protected half, so the per-word transform must resolve
            # defaults, empty substitutions and bracket classes WITHOUT
            # treating the de-quoted pattern's own characters as boundaries
            "kill $(case x in x) :;; esac; pgrep -f 'zz|kiro'${{x:-crew}})",
            "kill $(case x in x) :;; esac; pgrep -f 'zz|kiro'$()crew)",
            "kill $(case x in x) :;; esac; pgrep -f 'zz|[k]iro'$()${{x:-crew}})",
            # a redirect-prefixed ERE (the pkill leg's own documented case: a
            # ``>`` inside a pattern is part of the TARGET) -- pins that the
            # word search never routes through an operator-truncating view
            "kill $(case x in x) :;; esac; pgrep -f '>kiro''crew')",
            # a pattern-substitution expansion DESTROYS the de-quote-visible
            # name (the ${{...}} name class swallows it and the resolved
            # default is the empty tail), so the untransformed word view is
            # what reaches it -- bash expands ${{PATH/usr/|<name>|zz-}} to an
            # ERE carrying the name as its own alternative and runs the lookup
            "kill $(case x in x) :;; esac; pgrep -f ${{PATH/usr/|{q}|zz-}})",
            "kill `case x in x) :;; esac; pgrep -f ${{PATH/usr/|{q}|zz-}}`",
        ],
    )
    def test_dequoted_search_reaches_the_esac_tail(self, cmd):
        assert _denied_by(cmd.format(q=self._SPLICED, a=self._ANSI)) == _RULE_KILL

    @pytest.mark.parametrize(
        ("origin", "cmd"),
        [
            *_named(
                "test_sibling_spellings_stay_denied",
                # the load-bearing control: SAME esac-tail spelling, name unquoted --
                # denied by the raw window's raw-text search alone (the
                # case-pattern miss alone is survivable)
                "kill $(case x in x) :;; esac; pgrep -f {n})",
                # spliced name INSIDE the case clause: token window reaches it
                "kill $(case x in x) pgrep -f {q};; esac)",
                # spliced name in a plain list: token window reaches it
                "kill $(:; pgrep -f {q})",
                # ``;;`` inside quotes is data, not a clause terminator
                "kill $(echo ';;'; pgrep -f {q})",
            ),
            *_named(
                "test_a_redirected_mention_in_a_kill_owned_body_stays_denied",
                # A redirected mention INSIDE a kill-owned body is denied even
                # though only the second printf's output reaches the outer kill.
                # Deliberate fail-closed over-approximation, NOT a new class: no
                # search in this module performs output-flow analysis on a body --
                # the same command with the name unquoted is denied by the raw
                # search, and the plain-list spelling of this very command is
                # denied by the token window -- so the de-quoted leg matching here
                # only removes quote-sensitivity from the existing posture.
                "kill $(case x in x) :;; esac; printf {q} >/dev/null; printf 4242)",
                "kill $(printf {q} >/dev/null; printf 4242)",
                "kill $(case x in x) :;; esac; printf {n} >/dev/null; printf 4242)",
            ),
        ],
    )
    def test_dequoted_view_keeps_these_denied(self, origin, cmd):
        assert _denied_by(cmd.format(n=_NAME, q=self._SPLICED)) == _RULE_KILL

    def test_a_nul_poisoned_body_returns_a_verdict_instead_of_raising(self):
        # A literal NUL after a word-initial ``~`` inside the body made the
        # tokenizing view raise (``expanduser``: embedded null byte) and the
        # exception escaped through ``is_denied`` -- the gate returned neither
        # allow nor deny.  The floor's contract for an untokenizable body is a
        # swallowed view, never an escaping exception, so the verdict itself
        # is not pinned here -- only that one is returned.
        cmd = "kill `~\x00; pgrep -f " + self._SPLICED + "`"
        assert _denied_by(cmd) in (None, _RULE_KILL)

    @pytest.mark.parametrize(
        "cmd",
        [
            # the module's own named allowances: a PID kill next to a command
            # that merely mentions a product path ...
            "kill 8123 && cp /tmp/{n}.json ~/",
            # ... a substitution PRECEDING the kill (an environment word) ...
            "LOG=$(ls /tmp/{n}.log) kill 4242",
            # ... and a substitution belonging to a DIFFERENT command
            "kill 123; echo $(cat /tmp/{n})",
            # the esac-tail body with NO kill anywhere: not this rule's concern
            "echo $(case x in x) :;; esac; pgrep -f {q})",
        ],
    )
    def test_named_allowances_stay_allowed(self, cmd):
        assert _denied_by(cmd.format(n=_NAME, q=self._SPLICED)) is None


class TestWindowsKillByNamePrograms:
    """Windows ends a process by name with its own programs, read as pkill is."""

    @pytest.mark.parametrize(
        "cmd",
        [
            "taskkill /f /im {n}.exe",
            "taskkill /F /T /IM KiroCrew.exe",
            "taskkill.exe /f /im {n}.exe",
            'taskkill /fi "imagename eq {n}.exe" /f',
            "Stop-Process -Name {n} -Force",
            "spps -Name {n}",
            "Get-Process {n}* | Stop-Process -Force",
            "gps {n} | Where-Object {{ $_.Id -ne $PID }} | spps",
            "wmic process where \"name like '%{n}%'\" delete",
            "wmic process where name='{n}.exe' call terminate",
            "bash -c 'taskkill /im {n}.exe'",
        ],
    )
    def test_a_windows_by_name_kill_of_the_product_is_refused(self, cmd):
        assert _denied_by(cmd.format(n=_NAME)) == _RULE_KILL

    @pytest.mark.parametrize(
        "cmd",
        [
            "taskkill /f /im notepad.exe",
            "taskkill /PID 1234 /T /F",
            "Get-Process {n}",
            "Stop-Process -Name notepad",
            "Stop-Process -Id 1234 -Force",
            "Get-Process notepad | Stop-Process",
            "Get-Process {n}; Stop-Process -Name notepad",
            "wmic process where name='{n}.exe' get processid",
            "echo taskkill /im {n}.exe",
        ],
    )
    def test_other_targets_pid_forms_and_reads_stay_allowed(self, cmd):
        assert _denied_by(cmd.format(n=_NAME)) is None

    @pytest.mark.parametrize(
        "cmd",
        [
            # The tokenizer splits on blanks only: a separator glued to a word.
            "Get-Process {n}| Stop-Process -Force",
            "gps {n}|spps",
            "wmic process where \"name='{n}.exe'\" delete; Write-Output done",
            # A ``;`` inside a script block does not end the pipeline.
            "Get-Process {n} | Where-Object {{ 1; 1 }} | Stop-Process",
            "Stop-Process -Name:{n}",
            "Get-Process {n} | Stop-Process -WhatIf:$false",
            # Command position after a wrapper, an assignment, a call operator or a block.
            "cmd /c taskkill /im {n}.exe",
            "cmd.exe /c taskkill /im {n}.exe",
            "start taskkill /im {n}.exe",
            "call taskkill /im {n}.exe",
            "sudo taskkill /im {n}.exe",
            "sudo -u bob taskkill /im {n}.exe",
            "timeout 5 taskkill /im {n}.exe",
            "A=1 taskkill /im {n}.exe",
            "& taskkill /im {n}.exe",
            "Get-ChildItem | ForEach-Object {{ Stop-Process -Name {n} }}",
            # Printed words piped into a shell run.
            "echo taskkill /im {n}.exe | sh",
            # The image as the last segment of an executable path.
            "wmic process where \"executablepath like '%\\{n}.exe'\" delete",
            "wmic process where \"commandline like '%{n}%'\" delete",
        ],
    )
    def test_a_spelling_around_the_target_does_not_hide_it(self, cmd):
        assert _denied_by(cmd.format(n=_NAME)) == _RULE_KILL

    @pytest.mark.parametrize(
        "cmd",
        [
            # The name in a filter that spares it, not in the target.
            'taskkill /f /fi "imagename eq node.exe" /fi "windowtitle ne {n}*"',
            "wmic process where \"name='node.exe' and not commandline like '%{n}%'\" delete",
            # The name in a later pipeline stage, not in the Get-Process source.
            "Get-Process | Where-Object {{ $_.Name -eq 'node' -and $_.Name -notlike '*{n}*' }}"
            " | Stop-Process",
            "Get-Process -Name node -ErrorAction SilentlyContinue"
            " | Where-Object {{ $_.Path -like '*\\{n}\\node_modules\\*' }} | Stop-Process -Force",
            # The name in the next command.
            "Get-Process chrome | Stop-Process; Remove-Item -Recurse $env:TEMP\\{n}-playwright-*",
            # A printed message and a dry run.
            "Write-Host To stop the dashboard run taskkill /im {n}.exe",
            "Get-Process {n} | Stop-Process -WhatIf",
            # Mentions outside the target place.
            "git log --grep spps -- src/{n}",
            "taskkill /pid 1234 /s {n}-host",
            # A product-named checkout folder earlier in an executable path.
            "wmic process where \"name='node.exe' and executablepath like"
            " '%\\{N}\\frontend\\node_modules\\%'\" delete",
            "wmic process where \"name='node.exe' and commandline like '%\\{N}\\frontend\\%'\" delete",
            # The program named as prose (heredoc bodies) or in a comment.
            "git commit -F - <<'EOF'\nfix: x\n\nThe floor now reads taskkill /im {n}.exe,"
            " Stop-Process -Name {n}\nand Get-Process {n} | Stop-Process.\nEOF",
            "gh pr create --title x --body-file - <<'EOF'\nRefuses wmic process where"
            " name='{n}.exe' delete and spps -Name {n}.\nKeeps taskkill /pid 1234 allowed.\nEOF",
            "cat >> docs/windows.md <<'EOF'\nTo stop it from a terminal: taskkill /im {n}.exe\nEOF",
            "# taskkill /im {n}.exe",
        ],
    )
    def test_the_name_outside_the_target_place_stays_allowed(self, cmd):
        assert _denied_by(cmd.format(n=_NAME, N=_NAME.upper())) is None

    @pytest.mark.parametrize(
        "cmd",
        [
            # A heredoc body line that starts with the program is read as a command,
            # as it is for pkill; so is a line whose echo the shell reader cannot
            # tell from an executing consumer.
            "cat >> docs/t.md <<'EOF'\nTo stop it from PowerShell:\n\n    {verb} {n}\nEOF",
            "cat >> docs/w.md <<'EOF'\n| Command | Effect |\n| {verb} {n}.exe | stops it |\nEOF",
            "robocopy dist C:\\Tools\\x\\dist /e & echo Restart it with {verb} {n}.exe then relaunch",
        ],
    )
    @pytest.mark.parametrize("verb", ["taskkill /im", "Stop-Process -Name"])
    def test_a_windows_kill_is_read_where_the_pkill_twin_is(self, cmd, verb):
        windows = _denied_by(cmd.format(verb=verb, n=_NAME))
        assert windows == _denied_by(cmd.format(verb="pkill -f", n=_NAME)) == _RULE_KILL

    @pytest.mark.parametrize(
        "cmd",
        [
            # PowerShell's built-in ``kill`` alias of Stop-Process, and ``ps`` of Get-Process.
            "Get-Process {n} | kill -Force",
            "gps {n} | kill",
            "ps {n} | Stop-Process -Force",
            "ps {n} | spps",
            "tskill {n}",
            "tskill {n} /a /v",
            "kill -ProcessName {n}",
            "Stop-Process -ProcessName {n} -Force",
        ],
    )
    def test_the_builtin_aliases_and_tskill_are_refused(self, cmd):
        assert _denied_by(cmd.format(n=_NAME)) == _RULE_KILL

    @pytest.mark.parametrize(
        "cmd",
        [
            # The check runs on every OS: POSIX kill, ps and skill paths stay allowed.
            "kill -9 1234",
            "kill -n 15 1234",
            "cat ~/.kiro/skills/x/SKILL.md",
            "ps aux | grep {n}",
            "ps notepad | spps",
            "tskill 1234",
            "tskill notepad /server:{n}-host",
        ],
    )
    def test_posix_kill_ps_and_other_targets_stay_allowed(self, cmd):
        assert _denied_by(cmd.format(n=_NAME)) is None


_X = "x" * 6000


@pytest.mark.parametrize(
    "line",
    [
        "$a0 = 'x'; "
        + " ".join(f"$a{i} = $a{i - 1}$a{i - 1};" for i in range(1, 21))
        + f" {_NAME} $a20",
        f"$a = '{_X}'; {_NAME} doctor \"{'$a' * 6000}\"",
        f"$a = '{_X[:3000]}'; $b = {'$a' * 3000}; {_NAME} $b",
    ],
    ids=["doubled-each-step", "repeated-in-one-word", "repeated-in-one-value"],
)
def test_a_powershell_reading_never_outgrows_the_line(line):
    # A bound name is read only as a whole word and copied only whole, so no word of
    # the reading grows past the line, however often the line repeats the name.
    spoken = _argv_floor._powershell_tokens(line)
    assert spoken is not None and max(map(len, spoken)) <= len(line)


class TestXargsPipelineAfterAChainedCommand:
    """An ``xargs`` pipeline gets the verdict it has alone, whatever runs before it.

    ``echo <name> | xargs <kill>`` runs ``<kill> <name>``. A command chained in front
    of the pipeline must not change that, and a line that only mentions the name
    elsewhere keeps its ordinary verdict.
    """

    @pytest.mark.parametrize(
        "cmd",
        [
            "echo x; echo {n} | xargs {pk} -f",
            "cd /tmp; echo {n} | xargs {pk} -f",
            "echo x && echo {n} | xargs {pk} -f",
            "echo x || echo {n} | xargs {pk} -f",
            "echo x & echo {n} | xargs {pk} -f",
            "echo x | cat; echo {n} | xargs {pk} -f",
            "echo x; echo {n} | xargs {ka}",
            "echo x; echo {n} '; y' | xargs {pk} -f",
            "echo x; (echo {n}) | xargs {pk} -f",
            "echo x; {{ echo {n}; }} | xargs {pk} -f",
            "echo x; echo {n} |& xargs {pk} -f",
            "if true; then echo {n} | xargs {pk} -f; fi",
            "{{ echo x; echo {n} | xargs {pk} -f; }}",
            "cat <<EOF\nhi\nEOF\necho x; echo {n} | xargs {pk} -f",
            "echo x; echo {n} <<EOF |\n$(true)\nEOF\nxargs {pk} -f",
            "echo x; echo {n} <<EOF |\n$()\nEOF\nxargs {pk} -f",
            "echo x; {{ echo {n} | xargs echo; }} | xargs {pk} -f",
            "cd /tmp; pgrep -f {n} |\nxargs kill",
            "cd /tmp; pgrep -f {n} | # c\nxargs kill",
            "cd /tmp; echo a | xargs echo {n} | xargs {pk} -f",
            "cd /tmp; (echo a | xargs echo x) | xargs echo {n} | xargs {pk} -f",
            "echo x; echo {n} | x''args {pk} -f",
            "echo x; echo {n} | xa\\rgs {pk} -f",
            "echo x; echo {n} | x$()args {pk} -f",
            "echo x; for v in {n}; do echo $v; done | xargs {pk} -f",
            "echo x; case a in a) echo {n};; esac | xargs {pk} -f",
            "echo x; echo $(date) for {n} | xargs {pk} -f",
            "cd app; case $m in a) echo hi; (echo {n}) | xargs {pk} -f;; esac",
            "echo x; (printf '' | xargs echo {n}) | xargs {pk} -f",
            "echo x; case a in a) echo {n};; es\\\nac | xargs {pk} -f",
            "cd app; case $m in x) echo in\n(echo {n}) | xargs {pk} -f;; esac",
        ],
    )
    def test_a_chained_command_does_not_hide_the_target(self, cmd):
        assert _denied_by(cmd.format(n=_NAME, pk=_PK, ka=_KA)) == _RULE_KILL

    @pytest.mark.parametrize(
        "cmd",
        [
            "npm run build && echo vite | xargs {pk} -f",
            "npm run build && cp -r dist ~/.{n}/web && echo vite | xargs {pk} -f",
            "echo x; echo vite | grep -v {n} | xargs {pk} -f",
            "git status; ls | xargs -n1 echo",
            "if true; then {n} status | xargs {pk} -f; fi",
            "cd app; {{ pgrep -f vite | xargs kill; }} | xargs echo restarting {n} | tee log",
            "if true; then echo $(echo a | grep -v {n}) | xargs {pk} -f; fi",
            "cd app; for f in a b; do echo $f; done | xargs echo {n}",
            "cd app; case $mode in (token) echo status | xargs {n};; esac",
        ],
    )
    def test_an_ordinary_chained_pipeline_stays_allowed(self, cmd):
        assert _denied_by(cmd.format(n=_NAME, pk=_PK)) is None

    @pytest.mark.parametrize(
        "cmd, rule",
        [
            ("echo $(echo x | xargs echo {t} | xargs {n}) | cat", _RULE_MINT),
            ("echo $(echo x | xargs echo {n} | xargs {pk} -f) | xargs echo b", _RULE_KILL),
        ],
    )
    def test_a_cut_pipeline_takes_no_walk_away(self, cmd, rule):
        assert _denied_by(cmd.format(n=_NAME, t=_TOK, pk=_PK)) == rule

    def test_a_cut_pipeline_takes_no_join_away(self):
        """The push refusal names its rule id, not a pattern, so it is read off the verdict."""
        cmd = (
            r"""echo a | xargs echo $(eval eval git "\"'push origin main'\""); """
            r"""bash -c 'bash -c "eval git '\''push origin main'\''"'"""
        )
        head = (is_denied(cmd) or "").splitlines()[:1]
        assert head == ["Blocked by security policy: git-publish-push-protected-branch-name"]

    @pytest.mark.parametrize("consumer, growth", [("echo b", 2), ("eval", 4)])
    def test_nesting_grows_the_walk_no_faster_than_the_line_does(self, consumer, growth):
        """A cut pipeline is rebuilt once per pipe of its own, so nesting adds no chain per
        cut: doubling the depth doubles the frames, or quadruples them where the ``eval``
        join already re-reads each level on its own."""

        from kiro_crew import security

        def frames(depth: int) -> int:
            line = f"echo a | xargs {consumer}"
            for _ in range(depth):
                line = "echo a | { " + line + f"; }} | xargs {consumer}"
            return len(security._shell_payload_walk("true; " + line))

        assert frames(40) <= growth * frames(20) + 20

    def test_nested_substitutions_rebuild_each_cut_pipeline_once(self, monkeypatch):
        """Every enclosing ``$( … )`` cuts the pipelines nested in it again, and each one is
        still rebuilt once per walk: doubling the depth doubles the rebuilds."""
        from kiro_crew import security
        from kiro_crew.security import shell_commands

        heads: list[str] = []
        real = shell_commands.xargs_handed_on
        monkeypatch.setattr(shell_commands, "xargs_handed_on", lambda h: heads.append(h) or real(h))

        def rebuilds(depth: int) -> int:
            heads.clear()
            security._shell_payload_walk("echo x; " + "$(" * depth + "a" + " | xargs b)" * depth)
            return len(heads)

        assert rebuilds(40) <= 2 * rebuilds(20) + 20

    @pytest.mark.parametrize(
        "inner, wrap, line",
        [("a", "({} | b)", "true; {} | xargs c"), ("xargs c", "b | ({})", "true; a | {}")],
        ids=["head", "tail"],
    )
    def test_deep_group_nesting_grows_the_walk_with_the_line(self, monkeypatch, inner, wrap, line):
        """Past 32 nested groups a pipeline is read only in the line around it, so the text
        the walk tokenizes grows with the line, not with its depth times its length."""
        from kiro_crew.security import shell_normalizer

        read: list[int] = []
        real = shell_normalizer._self_tokens

        def spy(text, *args, **kwargs):
            read.append(len(text))
            return real(text, *args, **kwargs)

        monkeypatch.setattr(shell_normalizer, "_self_tokens", spy)

        def tokenized(depth: int) -> int:
            text = inner
            for _ in range(depth):
                text = wrap.format(text)
            read.clear()
            shell_normalizer._shell_payload_walk_uncached(line.format(text))
            return sum(read)

        assert tokenized(400) <= 2.5 * tokenized(200)

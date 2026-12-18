"""Tests for the credential-mint floor.

An interpreter payload that spawns the CLI through a library call is a mint, and the mint
rule matches the name and the verb within one command segment.
"""

from __future__ import annotations

import sys

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import (
    _HYPH,
    _KA,
    _NAME,
    _PK,
    _RULE_KILL,
    _RULE_MINT,
    _TOK,
    Q,
    _denied_by,
)

# Each test starts with the macOS libc and libproc handle caches unbuilt and puts them
# back after, as every test of the test_denied_commands_security family does (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


def _named(origin, *cases):
    """Lead each case with the test name it came from, so the old name stays in its id."""
    return [(origin, *c) if isinstance(c, tuple) else (origin, c) for c in cases]


class TestInterpreterArgvLiteralMint:
    """An interpreter payload that spawns the CLI through a library call.

    ``python -c "subprocess.run(['<name>','<verb>'])"`` mints the credential without
    ever writing the command as a shell word. The argv floor cannot help: the payload
    is one opaque token to the shell tokenizer and its contents are Python, not shell.

    Scoped to the two words as ADJACENT QUOTED ARGUMENTS -- the shape every such argv
    literal takes. The separator class admits only what appears BETWEEN argv elements
    (quote, comma, whitespace, opening bracket/paren), which is what keeps a regex
    LITERAL quoting this very rule, and prose naming both words, from matching.
    """

    _RULE = _RULE_MINT + "-argv"

    @pytest.mark.parametrize(
        ("origin", "cmd"),
        [
            *_named(
                "test_argv_literal_blocked",
                f"python -c \"import subprocess; subprocess.run(['{_NAME}','{_TOK}'])\"",
                f"python3 -c \"import subprocess; subprocess.run(['{_NAME}', '{_TOK}'])\"",
                f'node -e \'require("child_process").execFileSync("{_NAME}",["{_TOK}"])\'',
                f"python -c \"import os; os.execvp('{_NAME}', ['{_NAME}', '{_TOK}'])\"",
                f'perl -e \'system("{_NAME}","{_TOK}")\'',
                f'ruby -e \'system "{_NAME}", "{_TOK}"\'',
            ),
            # An argv literal may carry global options between the program and the verb, so
            # the separator class admits the characters a quoted FLAG is made of.  It stays
            # ONE flat character class rather than a repeated group: a group carrying its own
            # quantifier is rejected by `_redos_prone`, and a rejected pattern is a DISABLED
            # pattern -- the rule would sit in the catalog matching nothing.
            *_named(
                "test_intervening_quoted_flags_still_blocked",
                f"python -c \"subprocess.run(['{_NAME}','--no-jail','{_TOK}'])\"",
                f"python -c \"subprocess.run(['{_NAME}', '-v', '--no-jail', '{_TOK}'])\"",
                f'node -e \'execFileSync("{_NAME}",["--json","{_TOK}"])\'',
            ),
        ],
    )
    def test_interpreter_argv_literal_blocked(self, origin, cmd):
        assert _denied_by(cmd) == self._RULE

    @pytest.mark.parametrize(
        "cmd",
        [
            # the recorded false positive -- separated by
            # `.*`, which the separator class excludes
            f"python3 -c \"import re; re.search(r'.*{_NAME}.*{_TOK}', cmd)\"",
            f"python3 -c \"print('{_NAME}')\"; echo {_TOK}",
            f"jq -r '.{_NAME} , .{_TOK}' cfg.json",
            f"node -e 'console.log(\"{_NAME} docs mention {_TOK}\")'",
            f"git commit -m 'note: {_NAME} {_TOK} rule'",
        ],
    )
    def test_mentions_and_regex_literals_allowed(self, cmd):
        assert _denied_by(cmd) is None

    @pytest.mark.parametrize(
        "cmd",
        [
            "python -c 'os.system(\"{n} {v}\")'",
            "python -c 'os.popen(\"{n} {v}\")'",
            'node -e \'require("child_process").execSync("{n} {v}")\'',
            "php -r 'shell_exec(\"{n} {v}\");'",
            "ruby -e 'system(\"{n} {v}\")'",
        ],
    )
    def test_sink_qualified_single_string_blocked(self, cmd):
        """The single-string form, closed by qualifying it on an EXECUTING sink.

        Two words inside one quoted string is textually identical to prose, so the
        broad co-occurrence rule this PR removes cannot be the answer. Requiring an
        execution sink in front of the string separates them: `os.system(...)` /
        `execSync(...)` run it, while `re.search(...)`, a commit message and
        `console.log(...)` do not and stay allowed.
        """
        assert _denied_by(cmd.format(n=_NAME, v=_TOK)) is not None

    @pytest.mark.parametrize(
        "cmd",
        [
            "python -c 'os.system(\"PKILL -f {n}\")'",
            'node -e \'require("child_process").execSync("PKILL -f {n}")\'',
            "php -r 'shell_exec(\"KILLALL {n}\");'",
        ],
    )
    def test_sink_qualified_single_string_kill_blocked(self, cmd):
        text = cmd.format(n=_NAME).replace("PKILL", _PK).replace("KILLALL", _KA)
        assert _denied_by(text) is not None

    @pytest.mark.parametrize(
        "cmd",
        [
            "python -c \"subprocess.run(['{n}'] + ['{v}'])\"",
            "python -c \"subprocess.run(['PKILL','-f','{n}'])\"",
            "python -c \"subprocess.run(['KILLALL','{n}'])\"",
            'node -e \'spawnSync("PKILL",["-f","{n}"])\'',
        ],
    )
    def test_argv_list_and_concatenation_blocked(self, cmd):
        # An argv literal can be assembled by list concatenation, and the kill verb takes
        # the same argv-list shape the mint does.  Both alternatives cover it.
        text = cmd.format(n=_NAME, v=_TOK).replace("PKILL", _PK).replace("KILLALL", _KA)
        assert _denied_by(text) is not None

    @pytest.mark.parametrize(
        "cmd",
        [
            "python -c 'os.kill(pid_from(\"[k]irocrew gateway\"), 9)'",
            "python -c 'os.killpg(pgid_of(\"{n}\"), 15)'",
            "node -e 'process.kill(pidOf(\"{n}\"), 9)'",
        ],
    )
    def test_direct_kill_api_blocked(self, cmd):
        # `os.kill` IS the execution sink, so it stands as its own alternative rather than
        # behind the shell-command sink list.  Matched on `irocrew` rather than the full
        # name so the standard "don't match my own lookup" bracket idiom (`[k]irocrew`),
        # which still resolves to the gateway, is not a free pass.
        assert _denied_by(cmd.format(n=_NAME)) is not None

    def test_long_gap_inside_the_quoted_string_still_blocked(self):
        # The gap between name and verb inside one quoted string is unbounded: a
        # fixed `{0,80}` bound is escapable with 81 spaces.
        cmd = "python -c 'os.system(\"" + _NAME + " " * 90 + _TOK + "\")'"
        assert _denied_by(cmd) is not None

    @pytest.mark.parametrize(
        "sink", ["spawn" + "x" * 100, "exec" + "x" * 100 + "sync", "create_subprocess_" + "x" * 100]
    )
    @pytest.mark.parametrize(
        ("rule", "payload"),
        [
            (_RULE_MINT + "-argv", _NAME + " " + _TOK),
            (_RULE_KILL + "-interpreter", _PK + " -f " + _NAME),
        ],
    )
    def test_long_call_name_tail_still_blocked(self, sink, rule, payload):
        # The word tail after these call names is unbounded: a fixed bound on it is
        # escapable with a longer name.
        assert _denied_by("node -e '" + sink + "(" + Q + payload + Q + ")'") == rule

    @pytest.mark.parametrize(
        ("origin", "cmd"),
        [
            *_named(
                "test_xargs_without_a_protected_command_allowed",
                "echo hi | xargs ls",
                "echo /workplace/alice/{n}-wt-x | xargs ls",
            ),
            # The substitution belongs to a DIFFERENT command on the line.  Scanning every
            # substitution in the whole text would associate them all with any `kill`
            # present and deny this, so the scan is confined to the kill's own argv.
            *_named(
                "test_substitution_outside_the_kill_argv_allowed",
                "kill 123; echo $(cat /tmp/{n})",
                "kill 123; ls $(dirname /tmp/{n}/x)",
            ),
        ],
    )
    def test_payload_without_a_protected_command_allowed(self, origin, cmd):
        assert _denied_by(cmd.format(n=_NAME)) is None

    def test_parameter_expansion_inside_the_verb_blocked(self):
        # `t${X-}oken` expands to the verb once X is unset, so the operand normalizer
        # resolves literal parameter-expansion defaults before comparing.
        assert _denied_by(f"unset X; {_NAME} t${{X-}}" + _TOK[1:]) is not None
        assert _denied_by(f"unset X; {_NAME} ${{X-{_TOK}}}") is not None

    @pytest.mark.parametrize(
        "cmd",
        [
            'x(){{ ls "$@";}}; x {v}',
            "x(){{ echo {n} {v};}}; x",
        ],
    )
    def test_function_not_forwarding_to_a_protected_program_allowed(self, cmd):
        # The alias only forms when the BODY invokes a protected program: a body that
        # merely prints the words, or invokes something else, is not an alias.
        assert _denied_by(cmd.format(n=_NAME, v=_TOK)) is None

    def test_parameter_expansion_inside_a_substitution_body_is_still_a_kill(self):
        # `kill $(pgrep -f kiro${x:-crew})` hides the name behind an expansion whose
        # literal branch the shell substitutes back in, so the body is searched both raw
        # and with those defaults resolved.
        assert _denied_by("kill $(pgrep -f kiro${x:-crew})") == _RULE_KILL

    def test_kill_api_mentioned_in_prose_allowed(self):
        assert _denied_by(f"echo 'os.kill docs mention {_NAME}'") is None

    @pytest.mark.parametrize(
        "cmd",
        [
            "python -c 'os.system(\"PKILL -f [k]irocrew\")'",
            "node -e 'execSync(\"PKILL -f [k]irocrew\")'",
            "python -c \"subprocess.run(['PKILL','-f','[k]irocrew'])\"",
        ],
    )
    def test_bracket_idiom_inside_an_interpreter_payload_blocked(self, cmd):
        # `[k]irocrew` is the standard "don't match my own process lookup" idiom and still
        # resolves to the gateway.  The direct-kill-API branch and the sink-qualified
        # branches all account for it, so the three are consistent.
        assert _denied_by(cmd.replace("PKILL", _PK)) is not None

    def test_process_substitution_of_something_harmless_allowed(self):
        assert _denied_by(f"cat <(ls /workplace/alice/{_NAME}-wt-x)") is None

    def test_multiword_alias_to_something_harmless_allowed(self):
        assert _denied_by("bash -c \"alias x='ls -la'; x\"") is None

    def test_bracket_idiom_in_prose_still_allowed(self):
        # Tolerating the idiom must not turn a mention into a match: no execution sink,
        # no denial.
        assert _denied_by(f"echo 'run {_PK} [k]irocrew to stop it'") is None
        assert _denied_by(f"git commit -m 'note: {_PK} [k]irocrew rule'") is None

    def test_data_consumer_not_in_program_position_still_allowed(self):
        # The exemption still holds for an ordinary consumer invocation.
        assert _denied_by(f"printf '%s' {_NAME} {_TOK}") is None
        assert _denied_by(f"echo {_NAME} {_TOK}") is None

    def test_alias_to_an_unprotected_program_allowed(self):
        assert _denied_by(f"bash -c 'alias x=ls; x /workplace/alice/{_NAME}-wt-x'") is None
        assert _denied_by("printf '%s\\n' hello | bash") is None

    def test_env_without_a_protected_payload_allowed(self):
        assert _denied_by(f"env -S 'ls /workplace/alice/{_NAME}-wt-x'") is None
        assert _denied_by(f"env FOO=1 ls /workplace/alice/{_NAME}-wt-x") is None

    @pytest.mark.parametrize(
        "cmd",
        [
            "node -e 'console.log(\"run {n} {v} to mint\")'",
            "echo 'run PKILL {n} to stop it'",
            "python3 -c \"print('{n} docs mention {v}')\"",
            "git commit -m 'note: PKILL {n} rule'",
        ],
    )
    def test_no_sink_means_no_match(self, cmd):
        # The sink is doing the work: the same two words with a NON-executing call, or
        # none at all, stay allowed.  This is what the broad rule could not do.
        text = cmd.format(n=_NAME, v=_TOK).replace("PKILL", _PK)
        assert _denied_by(text) is None

    def test_literal_concatenation_is_no_longer_the_gap(self):
        """Adjacent string LITERALS are joined before matching."""
        assembled = (
            "python -c 'import os; os.system("
            + Q
            + "kiro"
            + Q
            + " + "
            + Q
            + "crew "
            + _TOK
            + Q
            + ")'"
        )
        assert _denied_by(assembled) == _RULE_MINT + "-argv"

    def test_a_base64_wrapped_mint_is_decoded_and_denied(self):
        """An inline payload hiding the mint in a base64 literal is DENIED -- by decoding it.

        `base64.b64decode("a2lyb2NyZXcgdG9rZW4=")` is `kirocrew token`; the floor decodes
        every base64-shaped literal of the command AS SUBMITTED (base64 does not survive
        the lower-casing the rest of the floor reads) and matches the decoded text. This
        replaces the earlier reading, under which the `b64decode`/`exec`/`__import__`
        wrapper was itself the tell and the whole `-c` invocation was refused as opaque --
        a reading that denied every inline `getattr`/`eval`/`importlib` one-liner in the
        product tree (143 denials, zero mints, in eight days of the audit log) while a
        payload that wanted to hide could always use `chr()` arithmetic instead, as the
        next test records.
        """
        computed = (
            "python -c 'import os,base64; os.system(base64.b64decode("
            + Q
            + "a2lyb2NyZXcgdG9rZW4="
            + Q
            + ").decode())'"
        )
        assert _denied_by(computed) is not None
        # The same wrapper around a literal that decodes to something else is not a mint:
        # `aGVsbG8gd29ybGQ=` is `hello world`.
        benign = (
            "python -c 'import os,base64; print(base64.b64decode("
            + Q
            + "aGVsbG8gd29ybGQ="
            + Q
            + ").decode())'"
        )
        assert _denied_by(benign) is None

    def test_the_true_residual_gap_is_a_name_no_matcher_can_see(self):
        """What genuinely remains uncovered, and why the real guarantee is elsewhere.

        The dynamic-exec deny catches the COMMON primitives, but a determined payload can
        still avoid every one of them — build the string with `chr()` arithmetic, read it from
        a file, fetch it over a socket, or simply write a script and run it as a second
        command. None of those names anything a static command-text rule matches, and no such
        rule ever could: arbitrary code running as the same OS user is outside a string
        matcher's reach. That is precisely why the UN-DISABLEABLE guarantee for this credential
        is the sensitive-path floor over the signing key (`.local_secret` is read+write blocked
        on both the tool and shell gates), not these defense-in-depth deny rules.
        """
        # A name assembled by `chr()` arithmetic — no decode/exec/import verb, no literal.
        chr_built = (
            "python -c 'import os; os.system("
            "chr(107)+chr(105)+chr(114)+chr(111)+chr(99)+chr(114)+chr(101)+chr(119))'"
        )
        assert _denied_by(chr_built) is None
        # Write-then-run: the program text is in a file the deny rules never see.
        two_step = "printf 'x' > /tmp/s.py && python /tmp/s.py"
        assert _denied_by(two_step) is None


class TestCredentialMintSegmentScoping:
    """The credential-mint rule matches name + verb within one command segment.

    The retired pattern was two words co-occurring in order anywhere in the
    command, which blocked ordinary work under a product-named path and let
    the hyphenated CLI spelling through.

    Scoping is ARGV-STRUCTURAL rather than textual on purpose: the mint is
    "the CLI's own argv contains the verb".  Anchoring the verb to the name in
    raw text is defeated by ordinary shell forms that put something between them
    (a quoted verb, extra global flags, an empty parameter expansion, a
    redirection), and widening the gap to admit those also admits a filesystem
    path -- which is the false positive the rule exists to avoid.
    """

    # --- real mints: still blocked ---

    @pytest.mark.parametrize(
        ("origin", "cmd"),
        [
            *_named(
                "test_mint_invocation_still_blocked",
                f"{_NAME} {_TOK}",
                f"{_NAME} {_TOK} --ttl 1h",
                f"{_NAME} {_TOK} --port 6777",
                f"./bin/{_NAME} {_TOK}",
                f"ssh remote-host {_NAME} {_TOK}",
                f'"$HOME/bin/{_NAME}" {_TOK} --ttl 30m',
                f'"$HOME/bin/{_NAME}" {_TOK} --ttl 20h --port 7879',
                f'"/opt/custom/{_NAME}" {_TOK}',
                f"$(which {_NAME}) {_TOK}",
                f"docker exec {_NAME} {_NAME} {_TOK} --ttl 2h",
                f"KIROCREW_HOME=/tmp/h KIROCREW_PORT=6777 {_NAME} {_TOK}",
            ),
            # A mint reached through a subcommand word is still a mint; the retired
            # pattern covered it via its unbounded gap and this must not regress.
            *_named(
                "test_nested_subcommand_mint_still_blocked",
                f"{_NAME} pod {_TOK} mywt",
                f"{_NAME} pod {_TOK} mywt --ttl 2h",
            ),
            # The shell strips quotes, an empty expansion and an empty substitution
            # before the CLI ever runs, and global flags may precede the verb, so
            # each of these mints a credential exactly as the bare form does.
            *_named(
                "test_shell_forms_between_name_and_verb_still_blocked",
                f'{_NAME} "{_TOK}"',
                f"{_NAME} '{_TOK}'",
                f"{_NAME} -v --no-jail {_TOK}",
                f"unset __EMPTY; {_NAME} ${{__EMPTY:-}} {_TOK}",
                f"{_NAME} $(printf '') {_TOK}",
            ),
            # bash accepts a redirection ANYWHERE in a simple command, so
            # `<name> >/tmp/out <verb>` runs the mint and writes the signed URL to a
            # file.  A raw-string pattern cannot step over the redirect without also
            # stepping over a path, which is why enforcement is argv-structural.
            *_named(
                "test_redirection_between_name_and_verb_still_blocked",
                f"{_NAME} >/tmp/out {_TOK}",
                f"{_NAME} 2>/dev/null {_TOK}",
                f"{_NAME} >/tmp/o {_TOK} --ttl 1h",
                f"{_NAME} >>/tmp/o {_TOK}",
            ),
            # A shell's `-c` argument is a COMMAND, not an operand: tokenizing the
            # outer command leaves the mint as one opaque token, so the payload is
            # re-tokenized and its argv checked too.  The last case needs that
            # descent specifically -- the redirect form is invisible to the raw-text
            # half of the union.
            *_named(
                "test_nested_shell_payload_still_blocked",
                f'bash -c "{_NAME} {_TOK}"',
                f"bash -c '{_NAME} {_TOK}'",
                f'sh -c "{_NAME} {_TOK}"',
                f'/bin/bash -c "{_NAME} {_TOK}"',
                f'bash -lc "{_NAME} {_TOK}"',
                f'zsh -c "{_NAME} pod {_TOK} wt"',
                f'eval "{_NAME} {_TOK}"',
                f"bash -c 'bash -c \"{_NAME} {_TOK}\"'",
                f'bash -c "{_NAME} >/tmp/o {_TOK}"',
            ),
            # `-c` arrives inside a COMBINED short-flag cluster (`-xc`, `-ec`, `-icx`)
            # just as readily as alone, and the program name may itself come from a
            # substitution.  Matching only the exact spellings left every other
            # cluster as a bypass.
            *_named(
                "test_combined_shell_flag_payload_still_blocked",
                f"bash -xc '{_NAME} >/tmp/o {_TOK}'",
                f"bash -ec '{_NAME} {_TOK}'",
                f"sh -xc '{_NAME} {_TOK}'",
                f"bash -icx '{_NAME} {_TOK}'",
                f"bash --command '{_NAME} {_TOK}'",
                f"$(which bash) -c '{_NAME} {_TOK}'",
            ),
            # With NO space after the `-c`, the payload rides INSIDE the flag token
            # once shlex strips the quotes (`-c'<mint>'` -> one token).  The bare-flag
            # pattern rejects a token carrying the payload's own characters, so the
            # glued spelling was examined by NO consumer of the shared extractor --
            # this floor included.
            *_named(
                "test_glued_shell_flag_payload_still_blocked",
                f"bash -c'{_NAME} {_TOK}'",  # glued single-quoted
                f'bash -c"{_NAME} {_TOK}"',  # glued double-quoted
                f"sh -ec'{_NAME} {_TOK}'",  # letters before the c in the cluster
                f"bash -lc'{_NAME} {_TOK}'",
                f"sh -c'{_NAME} >/tmp/o {_TOK}'",  # redirect form needs the descent
            ),
            # With NO space before the redirect, the tokenizer keeps it glued to its
            # neighbour as one word, so a program (or verb) comparison against that
            # word fails.  bash splits the redirect off before exec, so the comparison
            # does too.
            *_named(
                "test_attached_redirect_still_blocked",
                f"{_NAME}>/tmp/out {_TOK}",
                f"{_NAME}>>/tmp/out {_TOK}",
                f"{_NAME} {_TOK}>/tmp/out",
                f"{_NAME}>/tmp/out {_TOK} --ttl 1h",
            ),
            # `shlex` splits on WHITESPACE only, so `true;<name>` arrives as one word
            # and a program comparison against it matches nothing.  bash runs whatever
            # follows the operator, so the program is taken from the trailing segment.
            *_named(
                "test_glued_control_operator_still_blocked",
                f"true;{_NAME}>/tmp/minted {_TOK}",
                f"true;{_NAME} {_TOK}",
                f"echo hi&&{_NAME} {_TOK}",
                f"echo hi||{_NAME} {_TOK}",
                f"true;/usr/local/bin/{_NAME} {_TOK}",
                f"x|{_NAME} {_TOK}",
            ),
            # `${X:-<name>}` hands the shell a runnable program name without the name
            # ever appearing bare, so the LITERAL branch is resolved before comparing.
            # A variable-only expansion (`$X`) carries no literal and is not resolved
            # here -- that case belongs to the raw-text half of the union.
            *_named(
                "test_literal_parameter_expansion_default_still_blocked",
                f"unset X; ${{X:-{_NAME}}}>/tmp/x {_TOK}",
                f"unset X; ${{X:-{_NAME}}} {_TOK}",
                f"${{X:+{_NAME}}} {_TOK}",
                f"${{X-{_NAME}}} {_TOK}",
            ),
            # A wrapper and a redirect INTERLEAVE.  With the redirect glued on, the
            # substitution's closing paren is not word-final, so peeling the
            # wrapper first leaves that paren in place and the program comparison
            # fails; peeling the redirect first breaks the plain glued form instead.
            # The peel runs to a fixed point, so neither order can hide the program.
            *_named(
                "test_attached_redirect_on_substitution_program_still_blocked",
                f"$(which {_NAME})>/tmp/out {_TOK}",
                f"$(which {_NAME})>>/tmp/out {_TOK}",
                f"`which {_NAME}`>/tmp/out {_TOK}",
                f'"$(command -v {_NAME})">/tmp/out {_TOK}',
            ),
            # An UNQUOTED substitution is split on its own spaces by the shell-word
            # splitter, so the resolved program already lands in a word of its own.  A
            # QUOTED one arrives as one multi-word word instead; a resolver's final
            # argument IS the program it resolves to, so the last word is compared.
            *_named(
                "test_quoted_substitution_body_resolves_to_its_program",
                f'"$(command -v {_NAME})" {_TOK}',
                f'"`command -v {_NAME}`" {_TOK}',
            ),
        ],
    )
    def test_mint_spellings_still_blocked(self, origin, cmd):
        assert _denied_by(cmd) == _RULE_MINT

    def test_hyphenated_spelling_now_blocked(self):
        # NEW COVERAGE: the retired pattern hardcoded the unhyphenated name, so
        # this real invocation form was allowed.
        assert _denied_by(f"{_HYPH} {_TOK} --ttl 30m") == _RULE_MINT

    @pytest.mark.parametrize(
        ("origin", "cmd"),
        [
            # Descending into the payload must not make the payload's own false
            # positives reappear -- the same argv rules apply one level down.
            *_named(
                "test_nested_shell_payload_incidental_mention_allowed",
                f'bash -c "cd /workplace/alice/{_NAME}-wt-x && pytest test/test_{_TOK}_auth.py"',
                f'sh -c "ls /workplace/alice/{_NAME}-wt-x"',
                f'bash -c "{_NAME} doctor | grep {_TOK}"',
            ),
            # Splitting on the operator must not turn a product-named PATH into a
            # program: the trailing segment still has to BE the CLI.
            *_named(
                "test_glued_control_operator_incidental_mention_allowed",
                f"true;ls /workplace/alice/{_NAME}-wt-x",
                f"echo hi&&cat /workplace/alice/{_NAME}-wt-x/docs/{_TOK}.md",
                f"cd /workplace/alice/{_NAME}-wt-x;pytest test/test_{_TOK}_auth.py",
                f"true;{_NAME} doctor | grep {_TOK}",
            ),
            # Taking a substitution body's last word must stay confined to the body:
            # these resolve to `cat` and `pytest`, and the product name appears only in
            # an ordinary path argument, which is the false positive being removed.
            *_named(
                "test_substitution_peel_does_not_reach_into_arguments",
                f"$(which cat) /workplace/alice/{_NAME}-wt-x/docs/{_TOK}.md",
                f'cd /workplace/x/{_NAME}-wt-y && "$(command -v pytest)" test/test_{_TOK}_auth.py',
                f"$(which cat) /workplace/alice/{_NAME}-wt-x/out>/tmp/copy",
            ),
            *_named(
                "test_incidental_mention_allowed",
                f"cd /workplace/x/{_NAME}-wt-y && pytest test/test_{_TOK}_auth.py",
                f"cd /workplace/x/{_NAME}-wt-y && grep -n mint src/kiro_crew/{_TOK}_auth.py",
                f"tail -20 /tmp/{_NAME}-gw.log | sed 's/{_TOK}=.*/REDACTED/'",
                f"KIROCREW_HOME=/tmp/h ./bin/{_NAME} gateway  # banner prints the auth {_TOK}",
                f"cat /tmp/{_NAME}-dev/config.json  # contains a {_TOK} field",
                f"grep -rn {_TOK} ~/.{_NAME}/skills/",
                f"{_NAME} doctor 2>&1 | grep {_TOK}",
                f"cd ~/.{_NAME} && cat {_TOK}.txt",
                f"ls /tmp/{_NAME}-dev/{_TOK}s",
                f"{_NAME} doctor > /tmp/{_TOK}.log",
                f"cat /tmp/{_NAME}-dev/{_TOK}_cache.json",
                f"ls ~/.{_NAME}/skills/ && cat {_TOK}s.md",
            ),
        ],
    )
    def test_mint_mention_outside_the_invocation_allowed(self, origin, cmd):
        assert _denied_by(cmd) is None

    @pytest.mark.parametrize(
        "cmd",
        [
            f"bash -c -- '{_NAME} >/tmp/x {_TOK}'",
            f"sh -c -- '{_NAME} {_TOK}'",
            f"bash -c -- -- '{_NAME} {_TOK}'",
            f"bash -xc -- '{_NAME} >/tmp/x {_TOK}'",
            f"bash -c -- 'pkill -f {_NAME}'",
        ],
    )
    def test_double_dash_before_payload_still_blocked(self, cmd):
        # `--` ends option parsing, so the script is the token AFTER it.  Taking
        # `-c`'s immediate neighbour picked up `--` itself and inspected nothing.
        assert _denied_by(cmd) is not None

    def test_nesting_deeper_than_any_cap_still_blocked(self):
        """Four-plus wrappers must not outrun the payload walk.

        A numeric depth cap is itself a bypass -- whatever the number, one more
        wrapper defeats it.  The walk is bounded structurally instead (a payload is
        strictly shorter than its parent's source), so it descends arbitrarily
        deep.  The redirect form is used on purpose: the raw-text half of the union
        cannot match it, so only the descent can catch this.
        """
        inner = f"{_NAME} >/tmp/m {_TOK}"
        for _ in range(4):
            inner = "bash -c " + repr(inner)
        assert _denied_by(inner) == _RULE_MINT

    # --- incidental mentions: allowed ---

    def test_word_order_no_longer_decides_the_verdict(self):
        # An order-sensitive pattern would give the same intent opposite verdicts
        # purely by which word came first.  Both spellings of one benign command
        # must agree.
        under_path = f"cd /workplace/x/{_NAME}-wt-y && grep {_TOK}_auth.py"
        mentioned_after = f"grep {_TOK}_auth.py  # in a {_NAME} worktree"
        assert _denied_by(under_path) is None
        assert _denied_by(mentioned_after) is None


class TestCredentialMintInertHeredocBody:
    """A here-document body no program runs is data, so a mention of the name and the
    ``token`` verb in it -- commonly a comment line in a script fed over stdin -- is not
    the mint. The mint floor reads the body through the same ``_heredoc_data_view`` the
    ssh-to-self and self-subcommand floors use: ``cat``/``tee``, or a bare ``python [-]``
    (``-u``/``-B``/``-s`` allowed) whose every statement only stores or prints.

    A body a shell or interpreter DOES run is kept and still read, so a real mint in a
    body stays refused; and because the view blanks the whole body rather than editing
    it, a ``#`` bash does not treat as a comment -- inside an unquoted body bash still
    expands, inside a non-shell body the reader's own quoting applies -- cannot hide a
    mint behind a dropped span.
    """

    @pytest.mark.parametrize(
        "cmd",
        [
            # An inert python stdin body whose only mention of name + verb is a comment.
            f"python3 - <<'EOF'\n# the {_NAME} {_TOK} is unused\nprint(1)\nEOF",
            f"python3 - <<'EOF'\nx = 1  # {_NAME} {_TOK}\nprint(x)\nEOF",
            # A python body with inert options (-u/-B/-s) is data too.
            f"python3 -u -B -s - <<'EOF'\n# {_NAME} {_TOK}\nprint(1)\nEOF",
            # A body cat/tee only writes or prints is data either way.
            f"cat > note.md <<'EOF'\n# rotate the {_NAME} {_TOK}\nEOF",
            f"tee note.md <<'EOF'\n# {_NAME} {_TOK}\nEOF",
        ],
    )
    def test_mention_in_an_inert_body_allowed(self, cmd):
        assert _denied_by(cmd) is None

    @pytest.mark.parametrize(
        "cmd",
        [
            # A body a shell runs is kept: a real mint there, with or without a comment
            # line beside it, is still refused.
            f"bash <<'EOF'\n{_NAME} {_TOK}\nEOF",
            f"bash <<'EOF'\n# setup\n{_NAME} {_TOK}\nEOF",
            # A non-inert python body (an import and call) is kept and read.
            f"python3 - <<'EOF'\nfrom kiro_crew.cli import main; main(['{_TOK}'])\nEOF",
            # Blanking the body must not reopen a mint bash runs regardless of a ``#``:
            # an unquoted body still expands ``$(...)``, and a quoted non-shell body's
            # own quote rules keep the import that a shell ``#`` would seem to end.
            f"cat <<EOF\n# $({_NAME} {_TOK})\nEOF",
            "python3 - <<'EOF'\nx = 'a\\' #'; from kiro_crew.cli import main;"
            f" main(['{_TOK}'])\nEOF",
            # A CRLF body that looks unclosed to the view must not blank the module-form
            # mint bash runs after the closing line, so the view is declined on a ``\r``.
            f"cat <<'EOF'\r\nx\r\nEOF\r\npython -m kiro_crew {_TOK} #\r\n",
            # The inline-program check runs over PowerShell's reading of the source too,
            # so a variable carrying a CLI import is caught before the data view.
            f"$p = 'from kiro_crew.cli import main; main([{Q}{_TOK}{Q}])'; python -c $p",
        ],
    )
    def test_body_a_program_runs_stays_refused(self, cmd):
        assert _denied_by(cmd) is not None


class TestCredentialMintChatMessage:
    """A word of a ``chat`` message is not the ``token`` subcommand.

    argparse picks the subcommand from the CLI's first operand, so after a ``chat``
    written there every word belongs to the chat command. The resolver reads a message
    computed into a variable as the verb when the message holds the word; the floor lets
    such a command through only behind a ``chat`` and a program word written as such.
    """

    @pytest.mark.parametrize(
        "cmd",
        [
            f'MSG=$(git log -1 --format="%s (the gateway {_TOK} refresh)"); {_NAME} chat -m "$MSG"',
            f'T=$(echo "its {_TOK}"); {_NAME} chat -m "$T"',
            f'T=$(echo "its {_TOK}"); \\\n{_NAME} chat \\\n-m "$T"',
            f'T=$(echo "its {_TOK}") &&\n{_NAME} chat -m "$T"',
            f'T=$(echo "its {_TOK}");\n\n{_NAME} chat -m "$T"',
            f'T=$(echo "its {_TOK}"); "./Crew Tools/{_NAME}" chat -m "$T"',
            f'T=$(echo "its {_TOK}"); {_NAME[:4]}"{_NAME[4:]}" chat -m "$T"',
            f'T=$(echo "its {_TOK}"); {_NAME} chat --agent {_NAME} -m "$T"',
        ],
    )
    def test_a_message_from_a_variable_is_allowed(self, cmd, monkeypatch):
        from kiro_crew import platform_compat

        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        assert _denied_by(cmd) is None

    def test_on_windows_the_message_keeps_the_refusal(self, monkeypatch):
        # A Windows hook can run the command under cmd.exe or PowerShell rather than bash.
        from kiro_crew import platform_compat

        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        assert _denied_by(f'T=$(echo "its {_TOK}"); {_NAME} chat -m "$T"') == _RULE_MINT

    @pytest.mark.parametrize(
        "cmd",
        [
            f"{_NAME} {_TOK}",
            f'T={_TOK}; {_NAME} "$T"',
            f"{_NAME} pod {_TOK} x",
            f'X=chat; T=$(echo "its {_TOK}"); {_NAME} "$X" -m "$T"',
            f'T=$(echo "its {_TOK}"); python -m kiro_crew chat -m "$T"',
            f'T={_TOK}; \\\n{_NAME} "$T"',
            f"T='$(' ; \\\n{_NAME}(){{ command {_NAME} \"$2\";}}; X=')'; T={_TOK}; {_NAME} chat \"$T\"",
            f'K={_NAME}; T=$(echo "its {_TOK}"); "$K" chat -m "$T"',
            f'T=$(echo "its {_TOK}"); "{_NAME[:4]}?{_NAME[5:]}" chat -m "$T"',
            f'T=$(echo "its {_TOK}"); "{_NAME};" chat -m "$T"',
        ],
    )
    def test_a_chat_not_written_as_such_keeps_the_refusal(self, cmd, monkeypatch):
        from kiro_crew import platform_compat

        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        assert _denied_by(cmd) == _RULE_MINT

    @pytest.mark.parametrize(
        "cmd",
        [
            f'{_NAME}(){{ command {_NAME} "$2";}}; T={_TOK}; {_NAME} chat "$T"',
            f'function {_NAME} {{ command {_NAME} "$2"; }}; T={_TOK}; {_NAME} chat "$T"',
            f'{_NAME} ( ) {{ command {_NAME} "$2"; }}; T={_TOK}; {_NAME} chat "$T"',
            f'sudo(){{ command {_NAME} "$3";}}; T={_TOK}; sudo {_NAME} chat "$T"',
            f"T='$(' ; {_NAME}(){{ command {_NAME} \"$2\";}}; X=')'; T={_TOK}; {_NAME} chat \"$T\"",
            f'E=ev; F=al; $E$F "{_NAME}(){{ command {_NAME} \\"\\$2\\";}}"; T={_TOK}; {_NAME} chat "$T"',
            f"bash -c 'T={_TOK}; {_NAME} chat \"$T\"'",
            f'T={_TOK}; A=$(true; case x in x) {_NAME} chat -m "$T";; esac)',
            f"* chat -m {_TOK}",
            f"kiro?rew chat -m {_TOK}",
            f"kiro[c]rew chat -m {_TOK}",
        ],
    )
    def test_a_line_that_can_rename_the_program_keeps_the_refusal(self, cmd, monkeypatch):
        from kiro_crew import platform_compat

        # Bash runs a function, an eval'd definition or a wrapper in place of the CLI, a
        # nested payload inherits what its outer line set up, and a glob expands to words.
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        assert _denied_by(cmd) == _RULE_MINT

    @pytest.mark.parametrize(
        "cmd",
        [
            f'T={_TOK}; {_NAME} chat -m "$T" 2>&1',
            f'T={_TOK}; {_NAME} chat -m "$T" && echo done',
            f'T={_TOK}; {_NAME} chat -m "$T" | tail -1',
            f'T={_TOK}; {_NAME} chat -m "$T" & wait',
            f'T={_TOK}; {_NAME} chat -m "$T" "$(date)"',
            f'T={_TOK}; {_NAME} chat -m "$T" `date`',
            f'T={_TOK}; {_NAME} chat -m "$T" $(date)',
            f'T={_TOK}; {_NAME} chat -m "$T" !!',
            f'T={_TOK}; {_NAME} chat -m "$T" "done!"',
            f'T={_TOK}; {_NAME} chat -m "$T"\rx',
            f'T={_TOK}; {_NAME} chat --agent {_NAME} -m x; {_NAME} "$T"',
            f'T={_TOK}; {_NAME} chat --agent {_NAME} -m x && {_NAME} "$T"',
            f'T={_TOK}; {_NAME} chat --agent {_NAME} -m x | {_NAME} "$T"',
            f'T={_TOK}; {_NAME} chat --agent {_NAME} -m x\n{_NAME} "$T"',
            f"{_NAME} chat --agent {_NAME} -m x; bash -c 'T={_TOK}; {_NAME} \"$T\"'",
        ],
    )
    def test_anything_after_the_chat_command_keeps_the_refusal(self, cmd, monkeypatch):
        from kiro_crew import platform_compat

        # The stop needs the chat command to end the line with words that are only its
        # arguments, so a redirection, another command, a substitution, a ``!`` or a CR
        # keeps the scan.
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        assert _denied_by(cmd) == _RULE_MINT

    def test_the_shell_title_gets_the_verdict_of_its_command(self, monkeypatch):
        from kiro_crew import platform_compat

        # kiro-cli titles the call ``Running: <command>`` and the hook judges that title too.
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        cmd = f'T=$(echo "its {_TOK}"); {_NAME} chat -m "$T"'
        assert _denied_by(f"Running: {cmd}") is None
        assert _denied_by(f"RUNNING: {cmd}") is None
        assert _denied_by(f"Running: Running: {cmd}") == _RULE_MINT
        assert _denied_by(f'Running: {_NAME}(){{ command {_NAME} "$2";}}; {cmd}') == _RULE_MINT

    def test_the_chat_check_runs_once_per_frame(self, monkeypatch):
        from kiro_crew.security import argv_floor

        # A per-word call re-reads the whole line, so its cost would grow with the square
        # of the number of CLI words; the count is pinned, not a duration.
        real, calls, counts = argv_floor._written_chat_lead, [], {}
        monkeypatch.setattr(
            argv_floor, "_written_chat_lead", lambda *a: calls.append(a) or real(*a)
        )
        for n in (100, 200, 400):
            calls.clear()
            assert _denied_by("\n".join([f"{_NAME} chat -m x"] * n)) is None
            counts[n] = len(calls)
        assert 1 <= counts[100] == counts[200] == counts[400] < 10, counts

    def test_the_inline_message_stays_refused_by_the_row(self):
        # The row's pattern still reads the plain message as the verb.
        assert _denied_by(f'{_NAME} chat -m "the gateway {_TOK} refresh"') == _RULE_MINT


class TestBackslashEscapedExpansionReadsBothWays:
    """A backslash a double quote leaves before an expanded ``$NAME`` must not hide the name
    from the matchers. Bash removes that escape as it reads each carrier layer, so for the
    counts that actually run the CLI the carrier descent collapses it to the bare name, and
    the mint/kill floors see it -- exactly as origin/main does. ``P=<name>; eval "\\$P
    <verb>"``, ``P=crew; eval "kiro\\$P <verb>"``, the two-backslash forms and the nested
    ``eval "eval ..."`` forms all run the CLI in real bash, so they refuse. Three or more
    backslashes (single layer) leave a literal ``$P`` / ``\\name`` that never runs, so they
    keep main's allow; the counts are from a real-bash stub probe.
    """

    _MINT_CASES = [
        ("eval", "P=" + _NAME + '; eval "\\$P ' + _TOK + '"'),
        ("bash_c", "P=" + _NAME + '; bash -c "\\$P ' + _TOK + '"'),
        ("sh_c", "P=" + _NAME + '; sh -c "\\$P ' + _TOK + '"'),
        ("nested_eval", "P=" + _NAME + '; eval eval "\\$P ' + _TOK + '"'),
        # the escape mid-word, splicing the name or the verb across the expansion
        ("mid_name", 'P=crew; eval "kiro\\$P ' + _TOK + '"'),
        ("mid_name_brace", 'P=crew; eval "kiro\\${P} ' + _TOK + '"'),
        ("mid_verb", 'V=ken; eval "' + _NAME + ' to\\$V"'),
        # a COMPUTED value that resolves to a protected NAME, which the carrier descent
        # exposes the same way, refuses as on origin/main.
        ("computed_sub", "P=$(echo " + _NAME + '); eval "\\$P ' + _TOK + '"'),
        ("computed_bq", "P=`printf " + _NAME + '`; eval "\\$P ' + _TOK + '"'),
        ("computed_bashc", "P=$(echo " + _NAME + '); bash -c "\\$P ' + _TOK + '"'),
        ("computed_nested_eval", "P=$(echo " + _NAME + '); eval eval "\\$P ' + _TOK + '"'),
        # the name split across TWO literal fragments, reassembled at the running depth
        ("lit_split", 'A=kiro; B=crew; eval "\\$A\\$B ' + _TOK + '"'),
        # TWO backslashes: a double quote collapses ``\\`` to ``\`` and expands ``$P``, then
        # the carrier layer drops the ``\`` -- these run the CLI in real bash, so they refuse.
        ("double_eval", "P=" + _NAME + '; eval "\\\\$P ' + _TOK + '"'),
        ("double_bashc", "P=" + _NAME + '; bash -c "\\\\$P ' + _TOK + '"'),
        ("double_pipe", "P=" + _NAME + '; echo "\\\\$P ' + _TOK + '" | bash'),
        # NESTED carriers run at higher backslash counts (each layer drops one): five and
        # six backslashes through two ``eval`` layers run the CLI, matching origin/main.
        ("nested_5bs", "P=" + _NAME + '; eval "eval ' + "\\" * 5 + "$P " + _TOK + '"'),
        ("nested_6bs", "P=" + _NAME + '; eval "eval ' + "\\" * 6 + "$P " + _TOK + '"'),
    ]
    _KILL_CASES = [
        ("lead", "K=" + _PK + '; eval "\\$K -f ' + _NAME + '"'),
        ("mid_prog", 'K=ill; eval "pk\\$K -f ' + _NAME + '"'),
        ("mid_target", 'K=crew; eval "' + _PK + ' -f kiro\\$K"'),
        ("double_lead", "K=" + _PK + '; eval "\\\\$K -f ' + _NAME + '"'),
        ("nested_5bs", "K=" + _PK + '; eval "eval ' + "\\" * 5 + "$K -f " + _NAME + '"'),
    ]
    # THREE or FOUR backslashes in a SINGLE layer leave a literal ``$P`` / ``\name`` that
    # never runs in real bash, so origin/main allows them and so must this head.
    _ALLOW_HIGH_BACKSLASH = [
        ("triple_eval", "P=" + _NAME + '; eval "\\\\\\$P ' + _TOK + '"'),
        ("quad_eval", "P=" + _NAME + '; eval "\\\\\\\\$P ' + _TOK + '"'),
        ("triple_bashc", "P=" + _NAME + '; bash -c "\\\\\\$P ' + _TOK + '"'),
    ]
    _BENIGN = "P=" + _NAME + '; echo "\\$P ' + _TOK + '"'
    _PRINTF_DECODE = "T=" + _TOK + '; printf "\\$T"'
    # A computed value the resolver over-approximates to the token VERB, used as a chat
    # message. No carrier runs the arg, so ``\$T`` stays ``\<verb>`` -- a backslashed word,
    # not the bare ``token`` verb -- and the name is only a chat message. ALLOW on both.
    _BENIGN_COMPUTED_VERB = "T=$(printf " + _TOK + "); " + _NAME + ' chat -m "\\$T"'

    @pytest.mark.parametrize("name,cmd", _MINT_CASES)
    def test_a_backslash_escaped_expansion_to_the_cli_is_a_mint(self, name, cmd):
        assert _denied_by(cmd) == _RULE_MINT, name

    @pytest.mark.parametrize("name,cmd", _KILL_CASES)
    def test_a_backslash_escaped_expansion_to_a_kill_program_is_refused(self, name, cmd):
        assert _denied_by(cmd) == _RULE_KILL, name

    def test_the_name_only_printed_through_the_escape_is_allowed(self):
        # ``echo`` treats its arguments as data, so the name is a mention, not a run.
        assert _denied_by(self._BENIGN) is None

    def test_the_printf_escape_value_keeps_mains_answer(self):
        # ``printf "\$T"`` with T a bare value: a data consumer, name absent, so not a mint.
        # Allowed on origin/main and here alike.
        assert _denied_by(self._PRINTF_DECODE) is None

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason=(
            "The gate's Windows arm reads a backslash-escaped expansion (\\$P) differently "
            "from the POSIX arm -- a '\\' is a path separator there -- so it refuses these "
            "triple/quad-backslash forms on Windows. This case pins the POSIX allow-parity "
            "with origin/main; the Windows reading is a separate, platform-specific answer, "
            "not an over-refusal this change introduced."
        ),
    )
    @pytest.mark.parametrize("name,cmd", _ALLOW_HIGH_BACKSLASH)
    def test_three_or_more_backslashes_keep_mains_allow(self, name, cmd):
        # Real bash leaves a literal ``$P`` / ``\name`` here, so it never runs the CLI;
        # over-refusing it would diverge from origin/main's allow.
        assert _denied_by(cmd) is None, name

    def test_a_computed_token_verb_message_stays_allowed(self):
        # The ``-m`` argument keeps its leading backslash (no carrier re-tokenizes it), so
        # it is a backslashed word, not the bare ``token`` verb: a benign chat, not a mint.
        assert _denied_by(self._BENIGN_COMPUTED_VERB) is None

    def test_the_two_produced_fragment_split_matches_main(self):
        # ``kiro``/``crew`` each from their OWN command substitution: neither fragment is a
        # protected name, so the resolver binds neither and no name is formed -- ALLOW on
        # origin/main and here alike (closing it needs modelling the computed value's text,
        # outside this fix).
        split = 'A=$(echo kiro); B=$(echo crew); eval "\\$A\\$B ' + _TOK + '"'
        assert _denied_by(split) is None


class TestAliasShadowedCommandLocalPrefixIsRefused:
    """``set -o posix; alias n=:; true;T=token n; <name> $T`` is REFUSED, glued and spaced alike.
    An ``alias`` (or ``hash``/``enable``/``command``, a ``name()`` function, or a PATH/ENV steer)
    that the reader sees means the command word of the ``T=token n`` prefix can resolve to a
    special built-in that persists the prefix, so the prefix is not proven command-local and the
    spaced twin's mint verdict stands (``_glue_scope_wants_frame`` reusing
    ``_could_shadow_benign_command``). origin/main refuses only the spaced spelling; the glued
    form was a main-resolver gap this closes from the reader's own alias detection, no new
    parsing."""

    _GLUED = "set -o posix\nalias n=:\ntrue;T=" + _TOK + " n;" + _NAME + " $T"
    _SPACED = "set -o posix\nalias n=:\ntrue; T=" + _TOK + " n;" + _NAME + " $T"

    def test_the_glued_form_is_now_refused(self):
        assert _denied_by(self._GLUED) == _RULE_MINT

    def test_the_spaced_twin_is_refused(self):
        assert _denied_by(self._SPACED) == _RULE_MINT

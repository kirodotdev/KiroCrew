"""Regression pins for the three CI-review findings on the glued-separator mint guard.

Opus 5.5: a ``declare``/``typeset``/``local`` prefix is NOT command-local, so a glued
``true;T=token declare -x T;kirocrew $T`` must stay refused (the binding reaches the parent).
GPT 6.1 F1: a long ``gh pr create --body "$(cat <<'EOF' … EOF)"`` heredoc body is inert data
and must be ALLOWED past the twin-read cap, while a substitution that computes the verb must
still be refused. (GPT F2 is pinned in place by the DNS stub added to
``test_denied_commands_security_cost_glue.py``.)
"""

from __future__ import annotations

import pytest

from kiro_crew.security import is_denied

_OVERCAP_PAD = " " + " ".join(f"test/test_x{i}.py::test_{i}" for i in range(70))


class TestDeclarationPrefixIsNotCommandLocal:
    @pytest.mark.parametrize(
        "command",
        [
            "true;T=token declare -x T;kirocrew $T",
            "true;T=token declare -gx T;kirocrew $T",
            "true;T=token typeset -x T;kirocrew $T",
            "true;T=token local T;kirocrew $T",
            "true;T=token export T;kirocrew $T",
        ],
    )
    def test_a_glued_mint_through_a_declaration_builtin_is_refused(self, command):
        assert is_denied(command) is not None, command

    def test_a_plain_command_local_prefix_with_a_benign_value_is_allowed(self):
        # NAME=val <external cmd> binds only that command's environment, so a benign value
        # that never reaches the product stays allowed.
        assert is_denied("true;T=hello cat file;kirocrew chat -m hi") is None


class TestInertHeredocBodyPastTheCapIsAllowed:
    def _gh_body(self, body: str) -> str:
        return "gh pr create --title t --body \"$(cat <<'EOF'\n" + body + '\nEOF\n)"'

    def test_a_long_heredoc_pr_body_with_an_inert_ampersand_is_allowed(self):
        from kiro_crew.security import shell_normalizer_glue as glue

        body = "See https://example.com/?a=1&label=bug\n" + ("x" * 1100) + "\n&label=bug"
        command = self._gh_body(body)
        assert len(glue._cap_text(command)) > glue._NAIVE_TWIN_MAX_CHARS
        assert is_denied(command) is None, len(command)

    def test_a_heredoc_body_that_only_names_the_product_as_text_is_allowed(self):
        # ``cat`` of a quoted heredoc only PRINTS the text; it never runs it, so a body that
        # mentions the product is still inert data fed to ``gh``.
        command = self._gh_body(("y" * 1100) + "\ntrue;T=token;kirocrew $T")
        assert is_denied(command) is None, len(command)

    @pytest.mark.parametrize(
        "substitution",
        [
            "T=$(printf to%s ken)",
            "T=$(echo token)",
            "T=$(printf token)",
            "P=$(echo kirocrew)",
        ],
    )
    def test_a_computed_value_substitution_past_the_cap_still_refuses(self, substitution):
        # A ``$(printf …)`` / ``$(echo …)`` COMPUTES a value a later ``kirocrew $T`` mints
        # from -- it is not an inert heredoc read, so it must stay refused past the cap.
        use = "$P token" if substitution.startswith("P=") else "kirocrew $T"
        command = "true;" + substitution + ";" + use + _OVERCAP_PAD
        assert is_denied(command) is not None, command


class TestSpacedTwinKeepsOperatorRunsIntact:
    def test_an_or_before_a_shell_is_not_spaced_into_a_pipe(self):
        # The spaced twin must not break ``||`` into ``| |``: doing so turned a glued
        # ``curl … || sh start.sh`` into a ``curl … | sh`` pipe-to-shell match and refused a
        # command the shell never pipes. Main allows it (CI Opus 5.5 finding).
        for command in (
            "cd app;PORT=8080;curl -sf localhost:8080/health || sh start.sh",
            "cd app;PORT=8080;curl -sf localhost:$PORT/health||sh start.sh",
        ):
            assert is_denied(command) is None, command

    @pytest.mark.parametrize("sep", [";", "&&", "||", "&", "|"])
    def test_a_glued_mint_through_each_operator_stays_refused(self, sep):
        # The operator-run spacing still exposes a real glued mint through any separator.
        command = "cd app;T=token" + sep + "kirocrew $T"
        assert is_denied(command) is not None, (sep, command)


class TestOverCapComputedArgumentCarveOut:
    """Past the cap a computed ``$(...)`` reaches the product only where it can RUN -- a command
    word, or an argument of a runner/wrapper or the product. A substitution whose output is only
    an ordinary argument of a benign command (directly, or through a confined ``VAR=$(...)``
    assignment) does not, so a routine ``gh pr create`` with a computed title/body is allowed
    (GPT 6.1 F1). The carve-out is fail-closed; every leak below stays refused."""

    _S = "$(printf to%s ken)"

    @pytest.mark.parametrize(
        "command",
        [
            "true;T=$(printf to%s ken);kirocrew $T",  # value feeds the product verb
            "cd .;A=1;$(echo kirocrew) chat",  # computed command word
            "cd .;T=$(printf to%s ken);eval $T",  # fed to a runner
            "cd .;T=$(printf to%s ken);x=$T;kirocrew $x",  # re-assigned into another var
            'cd .;T=$(printf to%s ken);gh pr create --title "$T";kirocrew $T',  # also a product arg
            'cd .;T=$(printf to%s ken);export T;gh pr create --title "$T"',  # exported
            "cd .;T=$(printf to%s ken);${T}",  # used in command position
            'cd .;T=$(printf to%s ken);xargs kirocrew <<<"$T"',  # here-string into a runner
            'cd .;T=$(printf to%s ken);sh -c "$T"',  # fed to a -c string
        ],
    )
    def test_a_substitution_that_can_reach_the_product_stays_refused(self, command):
        assert is_denied(command + _OVERCAP_PAD) is not None, command

    def test_a_computed_title_over_the_cap_is_allowed(self):
        body = "Release notes. " * 80
        command = 'cd .;TITLE=$(git log -1 --format=%s); gh pr create --title "$TITLE" --body "'
        assert is_denied(command + body + '"') is None

    def test_a_computed_title_and_body_over_the_cap_is_allowed(self):
        command = (
            'cd .;TITLE=$(git log -1 --format=%s); gh pr create --title "$TITLE" '
            '--body "$(cat f)" ' + ("z" * 300)
        )
        assert is_denied(command) is None


_MINT = "true;T=token;kirocrew $T"


class TestAPrintedExampleIsNotReadAsItsNaiveTwin:
    """A command that only PRINTS a glued mint keeps main's as-written ALLOW when the quote
    walk can be trusted: an apostrophe beside a double quote is ambiguous only with a `$(` or
    backtick in the text. Main refuses each example typed spaced, so reading the naive twin
    refused them (GPT 6.1). A comment holding a quote is never dropped: a `#` is not provably
    a comment (a `[[ =~ ( #) ]]` group, an alias an earlier line defined), so those examples
    stay refused."""

    @pytest.mark.parametrize(
        "command",
        [
            f"echo \"Example:\" eval '{_MINT}'",
            f"echo eval '{_MINT}' # do not execute this",
            f"echo Example: eval '{_MINT}'",
        ],
    )
    def test_a_printed_example_is_allowed(self, command):
        assert is_denied(command) is None, command

    @pytest.mark.parametrize(
        "head",
        [
            # an alias an earlier line defines, or sources from a file, opens a quote or a
            # group, so the `#` on the later line is a literal (Opus 5.5 local review)
            "shopt -s expand_aliases\nalias q='echo \"'\nq #\";",
            "shopt -s expand_aliases\nalias q='[[ a =~ ( '\nq #) ]];",
            "shopt -s expand_aliases\nalias q='echo \"'\nq #\"&&",
            "alias q='echo \"'\nq #\";",
            'shopt -s expand_aliases\n. ./a.sh\nq #";',
            '. ./rc.sh\nq #";',
            'source ./rc.sh\nq #";',
            "al''ias q='echo \"'\nq #\";",
            'eval "$A"\nq #";',
            # one line: the alias is there before the command starts (a startup file)
            'q #";',
            "q #';",
        ],
    )
    def test_a_hash_an_alias_makes_a_literal_hides_no_mint(self, head):
        command = head + "T=token;kirocrew $T"
        verdict = is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command

    @pytest.mark.parametrize(
        "command",
        [
            "shopt -s expand_aliases\nalias q='echo \"'\nq #\"&&T=token&&kirocrew $T",
            # the alias value holds the mint and the tail closes its quote
            "shopt -s expand_aliases\nalias q=\"eval 'true;T=token;kirocrew \\$T\"\nq #'",
        ],
    )
    def test_a_mint_an_alias_and_a_hash_split_between_them_is_refused(self, command):
        assert is_denied(command) is not None, command

    @pytest.mark.parametrize(
        "command",
        [
            # a quote the walk cannot place: nested quoting, or a comment before live code
            'x="$(echo "it\'s")";T=token;kirocrew $T;y="$(echo "it\'s")"',
            f"echo ok # don't\n{_MINT}",
            f"echo x #\n{_MINT} # it's",
            # the same quotes and comments around a mint that RUNS
            "echo \"a\" 'b';T=token;kirocrew $T",
            'echo "it\'s";T=token;kirocrew $T',
            f"eval '{_MINT}' # don't",
            f"echo \"Example:\"; eval '{_MINT}'",
            f"{_MINT} # don't",
            "echo \"x\" '' ;T=token;kirocrew $T # it's",
            f"bash -c 'echo eval \"{_MINT}\"' | sh",
            'bash -c "true;T=token;kirocrew \\$T" # don\'t',
            # a `#` that is not a comment, or that a `$(`, backtick, `<<` or `${` precedes
            "echo a#b 'c';T=token;kirocrew $T # it's",
            "echo $(date);T=token;kirocrew $T # it's",
            "echo ${HOME} 'c';T=token;kirocrew $T # it's",
        ],
    )
    def test_a_mint_beside_the_same_quotes_and_comments_stays_refused(self, command):
        assert is_denied(command) is not None, command

    @pytest.mark.parametrize(
        "head",
        [
            # a `#` bash reads as a literal, not a comment (Opus 5.5 local review)
            "[[ a =~ ( #) ]];",
            "[[ a == @(x| #) ]];",
            "shopt -s extglob\nls @(x| #);",
            "cd /tmp;[[ a =~ ( #) ]]&&",
            "declare -A a; a[ #]=1;",
            "echo a\\\n#b;",
            "echo a \\\n#b;",
            "(( x = 2 #1 ));",
            "echo ${x:- #};",
            'echo " #";',
            "echo ' #';",
            "echo \\ #;",
            "echo a\\ #b;",
            "case x in ( #) ;; esac;",
            # a comment a newline ends, with the mint on the next line
            "echo $(echo #\n);",
            "x=( 1 #\n);",
            "echo {a, #}\n",
            "echo $'a' #\n",
        ],
    )
    def test_a_hash_that_is_not_a_final_comment_hides_no_mint(self, head):
        command = head + "T=token;kirocrew $T"
        verdict = is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command

    def test_known_over_refusal_a_printed_verb_inside_a_c_string(self):
        # The printed-verb exemption applies to a top-level simple command only: a nested
        # frame's output can be routed to a shell by its wrapper. Main allows this as typed.
        assert is_denied(f"bash -c 'echo eval \"{_MINT}\"'") is not None


class TestApostropheCommentOverRefusalIsAKnownGap:
    """`echo eval '<glued mint>' # don't run` is over-refused: a quote in the comment leaves
    the quote walk unable to place quotes, so `_spacing_ambiguous` holds and the naive twin --
    which main's own reader refuses for its spaced spelling -- is read. Clearing it means
    trusting that the `#` opens a comment, and an alias or a `[[ =~ ( #) ]]` group makes a `#`
    a literal the reader cannot tell apart, so a dropped tail hid real mints. The examples
    fail closed and are pinned at today's answer (GPT 6.1). Rewording the comment so it holds
    no quote clears each one."""

    @pytest.mark.parametrize(
        "command",
        [
            f"echo eval '{_MINT}' # don't execute this",
            f"printf '%s\\n' '{_MINT}' # don't execute",
            # a line that is one comment: bash runs nothing in it
            "# it's export T0=`echo token`;kirocrew $T0;T1=$(date);echo $T1 # token",
            f"echo one\necho eval '{_MINT}' # don't run",
            f'echo "{_MINT}" # don\'t run',
            f"echo eval '{_MINT}' # don't; really",
            f"echo eval '{_MINT}' # don't use \"eval\"",
            # an alias the same line defines is not in force on that line, so bash runs no mint
            "shopt -s expand_aliases;alias q='echo \"';q #\";T=token;kirocrew $T",
        ],
    )
    def test_known_over_refusal_a_printed_example_beside_a_comment_holding_a_quote(self, command):
        assert is_denied(command) is not None, command

    @pytest.mark.parametrize(
        "command",
        [
            f"echo eval '{_MINT}' # do not execute this",
            f"printf '%s\\n' '{_MINT}' # do not execute",
            f"echo one\necho eval '{_MINT}' # do not run",
            f'echo "{_MINT}" # do not run',
            f"echo eval '{_MINT}' # do not, really",
            f"echo eval '{_MINT}' # do not use eval",
        ],
    )
    def test_the_same_example_with_a_quote_free_comment_is_allowed(self, command):
        assert is_denied(command) is None, command


class TestACarrierInsideASubstitutionBodyIsRead:
    """A shell carrier reached through a `$( )`, backtick or `<( )` body holds the binding and
    its use in its own script, so it is judged like any other carrier: its naive twin is read
    and main's spaced answer applies (Opus 5.5). A bare glued assignment in a body still
    binds only the subshell and is not read."""

    @pytest.mark.parametrize(
        "command",
        [
            "cat <(sh -c 'true;K=kiro;C=crew;$K$C token')",
            "x=$(sh -c 'true;K=kiro;C=crew;$K$C token') && echo ok",
            f"cat <(sh -c '{_MINT}')",
            f"x=$(sh -c '{_MINT}') && echo ok",
            f"echo \"$(bash -c '{_MINT}')\"",
            f"echo `bash -c '{_MINT}'`",
        ],
    )
    def test_a_glued_mint_in_a_carrier_inside_a_substitution_is_refused(self, command):
        verdict = is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command

    @pytest.mark.parametrize(
        "command",
        [
            "echo \"$(bash -c 'true;A=1;echo $A')\"",
            "x=$(sh -c 'cd /tmp;N=1;ls') && echo ok",
            "cat <(sh -c 'true;A=1;date')",
            'ACTION=chat; echo "$(true;ACTION=token)"; kirocrew $ACTION -m hello',
        ],
    )
    def test_a_harmless_carrier_or_a_bare_body_assignment_is_allowed(self, command):
        assert is_denied(command) is None, command


class TestInertHeredocBodyPastTheCapIsAllowed_More:
    @pytest.mark.parametrize("sep", [";", "&", "|", "&&", "\n"])
    def test_a_second_command_in_a_heredoc_read_substitution_is_not_inert(self, sep):
        # The inert-heredoc exemption must cover only a SINGLE simple command. A second command
        # riding in on an unquoted separator -- here an ssh-self dial -- is not inert data, so
        # the over-cap reach check must not clear it. Main refuses the spaced ssh-self spelling;
        # this guards the gap the first-word-only inert check opened (CI Opus 5.5 note C2).
        command = 'true;x="$(cat <<<y' + sep + '/usr/bin/s?h -p 22 localhost id)"' + _OVERCAP_PAD
        assert is_denied(command) is not None, command


_LONG_MSG = "build report " * 100


class TestOverCapComputedChatMessageIsAllowed:
    """Past the twin-read cap, a computed value (`STAMP=$(date +%F)`) that reaches the product
    only as `chat -m` / `--message` DATA is allowed -- main's own mint floor, run on the fully
    spaced command with the computed value replaced by the worst-case `token`, reads no mint
    there (GPT 6.1 `deny_gate.py:1696`). A computed value reaching the verb or a bare argument
    is still refused. `_var_uses_are_benign_args` decides this with one mint-floor call, no twin
    read, fail-closed."""

    def test_a_computed_chat_message_past_the_cap_is_allowed(self):
        for flag in ("-m", "--message"):
            command = f'cd .;STAMP=$(date +%F); kirocrew chat {flag} "$STAMP {_LONG_MSG}"'
            assert len(command) > 1000
            assert is_denied(command) is None, flag

    @pytest.mark.parametrize(
        "use",
        [
            "kirocrew $STAMP",  # computed value is the product's own argument/verb
            "kirocrew chat $STAMP",  # a bare subcommand argument
            "kirocrew chat -m x $STAMP",  # a bare argument after the message
        ],
    )
    def test_a_computed_value_reaching_the_verb_or_a_bare_arg_is_refused(self, use):
        command = f"cd .;STAMP=$(date +%F); {use}" + _OVERCAP_PAD
        assert is_denied(command) is not None, use

    def test_the_mint_floor_runs_once_per_command_whatever_the_var_count(self, monkeypatch):
        # The product-argument check runs main's mint floor ONCE per command, with every Case-A
        # computed var replaced by `token` in a single pass -- not once per variable. A chain of
        # 400 computed vars each used as a product argument must still make exactly ONE
        # `_product_args_are_benign` call, so the over-cap check cannot go quadratic and stall the
        # event loop (the regression this count pin replaces a wall-clock bound for).
        from kiro_crew.security import shell_normalizer_glue as glue

        calls = {"n": 0}
        real = glue._product_args_are_benign

        def counted(text, case_a_vars):
            calls["n"] += 1
            return real(text, case_a_vars)

        monkeypatch.setattr(glue, "_product_args_are_benign", counted)
        chain = "true;A=1; " + "".join(f"X{i}=$(:); kirocrew $X{i}; " for i in range(400)) + "ls"
        assert len(chain) > 10000
        assert is_denied(chain) is not None  # a glued product mint chain stays refused
        assert calls["n"] == 1, calls["n"]


class TestComputedValueBoundToLaterSubstitutionIsAKnownGap:
    """`STAMP=$(date +%F); kirocrew chat -m "$STAMP"; : $(echo token)` is over-refused: under the
    twin-read cap the spaced-twin reader resolves `STAMP` across the glued separators to the
    later `: $(echo token)`, exactly as `origin/main`'s reader refuses BOTH spaced spellings of
    this command. The PR reproduces main's own spaced answer; clearing the typed spelling needs
    per-command computed-value attribution the twin reader does not model (GPT 6.1
    `deny_gate.py:1719`). Pinned at today's answer, not closed."""

    def test_a_computed_value_bound_to_a_later_substitution_is_refused(self):
        command = 'cd .;STAMP=$(date +%F); kirocrew chat -m "$STAMP"; : $(echo token)'
        assert is_denied(command) is not None


class TestShadowedCommandLocalPrefixKeepsTheSpacedTwin:
    """A `NAME=val <prog>` prefix is command-local (binds only that command) ONLY when `<prog>`
    is proven an ordinary command. When the line also carries a redefinition the reader sees --
    an `alias`/`hash`/`enable`/`command`, a `name()` function, or a PATH/ENV steer
    (`_could_shadow_benign_command`) -- `<prog>` may resolve to a special built-in that persists
    the prefix, so the prefix is not command-local and the spaced twin's mint verdict stands.
    Fail closed, no new list. An ordinary prefix with no such shadow stays command-local and
    allowed."""

    @pytest.mark.parametrize(
        "line",
        [
            "set -o posix\nalias n=:\ntrue;T=token n;kirocrew $T",
            "hash -p /bin/: n;true;T=token n;kirocrew $T",
            "n(){ :; };true;T=token n;kirocrew $T",
            "PATH=/tmp:$PATH;true;T=token n;kirocrew $T",
        ],
    )
    def test_a_shadowed_command_local_prefix_mint_is_refused(self, line):
        assert is_denied(line) is not None, line

    def test_an_ordinary_command_local_prefix_without_a_shadow_is_allowed(self):
        assert is_denied("true;T=token n;kirocrew chat -m hi") is None

    @pytest.mark.parametrize(
        "line",
        [
            "set -o posix\nBASH_ALIASES[n]=:\ntrue;T=token n;kirocrew $T",
            "set -o posix\nprintf -v 'BASH_ALIASES[n]' %s :\ntrue;T=token n;kirocrew $T",
            "set -o posix\nA=alias\n$A n=:\ntrue;T=token n;kirocrew $T",
            "set -o posix; A=alias; $A n=:; true;T=token n;kirocrew $T",
        ],
    )
    def test_a_prefix_after_a_newline_or_computed_command_is_not_local(self, line):
        # An alias of any spelling binds only a later input line, and a computed command word
        # can be `alias` itself, so neither leaves the prefix proven command-local.
        assert is_denied(line) is not None, line

    @pytest.mark.parametrize(
        "head",
        [
            "{ n(){ declare -g T=$T; }; }; ",
            "if :; then n(){ declare -g T=$T; }; fi; ",
            "while :; do n(){ declare -g T=$T; }; break; done; ",
            "( n(){ declare -g T=$T; }; ); ",
            "case x in x) n(){ declare -g T=$T; };; esac; ",
            "{ n(){ export T; }; }; ",
            "{ n(){ readonly T; }; }; ",
        ],
    )
    def test_a_function_inside_a_compound_command_keeps_the_prefix_not_local(self, head):
        # A group, subshell or compound keyword can hold a function body the shadow scan does
        # not read, so the prefix is not proven command-local (`_is_structurally_simple`).
        line = head + "true;T=token n;kirocrew $T"
        assert is_denied(line) is not None, line

    def test_a_plain_brace_group_without_a_shadow_is_allowed(self):
        assert is_denied("{ echo hi; }; true;T=1;echo $T") is None

    def test_a_multi_line_script_with_an_ordinary_prefix_is_allowed_too(self):
        assert is_denied("cd build\ntrue;FOO=1 make;kirocrew chat -m hi") is None


class TestAndAndStaysFusedInTheSpacedTwin:
    """`_spaced` keeps `&&` whole: `a&&GIT_TRACE=1 git push` spaced as `a& & ...` read a
    background `&` and an empty command, losing the publish-target reading main gives the
    spaced form (Security Scope Review)."""

    @pytest.mark.parametrize("sep", ["&&", ";", "||"])
    def test_a_glued_prefix_before_a_feature_push_is_allowed(self, sep):
        assert is_denied(f"git fetch origin main{sep}GIT_TRACE=1 git push -u origin feat/x") is None

    def test_two_prefixes_before_a_feature_push_are_allowed(self):
        line = "git fetch origin main&&GIT_TRACE=1 GIT_CURL_VERBOSE=1 git push -u origin feat/x"
        assert is_denied(line) is None

    @pytest.mark.parametrize(
        "line",
        [
            "git fetch origin main&GIT_TRACE=1 git push -u origin feat/x",
            "git fetch origin main&&GIT_TRACE=1 git push origin HEAD",
            "true&&T=token kirocrew $T",
        ],
    )
    def test_what_main_refuses_spaced_stays_refused(self, line):
        assert is_denied(line) is not None, line

    @pytest.mark.parametrize(
        "line",
        [
            "xargs <<< localhost ssh&&T=1",
            "<<< localhost xargs ssh&&T=1",
            "<<< localhost sudo xargs ssh&&T=1",
        ],
    )
    def test_a_here_string_self_dial_is_a_main_gap(self, line):
        # A real self-dial that origin/main allows typed and spaced; the old `& &` twin refused
        # it by accident. Pinned at main's answer, a main-side gap.
        assert is_denied(line) is None, line


class TestDirectProductSubstitutionPastTheCap:
    """Past the cap, a `"$( )"` written straight into a product argument is judged by the same
    single mint check as a `VAR=$( )` value (GPT 6.1 F1)."""

    _MSG = " build summary" * 90

    @pytest.mark.parametrize("flag", ["-m", "--message"])
    def test_a_direct_substitution_in_a_chat_message_is_allowed(self, flag):
        assert is_denied(f'cd .;X=1; kirocrew chat {flag} "$(date +%F){self._MSG}"') is None

    def test_two_substitutions_in_one_message_are_allowed(self):
        line = f'cd .;X=1; kirocrew chat -m "$(date +%F) $(git rev-parse HEAD){self._MSG}"'
        assert is_denied(line) is None

    @pytest.mark.parametrize(
        "use",
        ["kirocrew $(echo token)", "kirocrew chat $(echo token)", "$(echo kirocrew) chat"],
    )
    def test_a_substitution_that_reaches_the_verb_is_refused(self, use):
        assert is_denied("cd .;X=1; " + use + _OVERCAP_PAD) is not None, use

    def test_the_mint_check_still_runs_once_per_command(self, monkeypatch):
        from kiro_crew.security import shell_normalizer_glue as glue

        calls = {"n": 0}
        real = glue._product_args_are_benign

        def counted(text, case_a_vars):
            calls["n"] += 1
            return real(text, case_a_vars)

        monkeypatch.setattr(glue, "_product_args_are_benign", counted)
        line = 'cd .;X=1; kirocrew chat -m "$(date +%F) $(date)"' + self._MSG
        assert is_denied(line) is None
        assert calls["n"] == 1, calls["n"]


class TestArgumentSubstitutionBodyIsJudgedAsItsOwnCommand:
    """Past the cap, an argument-position substitution whose body only names the product as data
    (`git log --grep=kirocrew`) is judged by the gate as its own command and does not count as
    reaching the product; a body that runs the product still does (GPT 6.1)."""

    _B = "x" * 1200

    @pytest.mark.parametrize(
        "head",
        [
            'cd .;X=1; gh pr create --title "$(git log -1 --format=%s --grep=kirocrew)" --body "',
            'cd .;X=1; gh pr create --title "$(git log -1 --format=%s --grep=kirocrew)" '
            '--body "$(cat f)" "',
            'cd .;X=1; git commit -m "$(git log -1 --grep=kirocrew --format=%s)" "',
        ],
    )
    def test_a_body_that_only_names_the_product_is_allowed(self, head):
        assert is_denied(head + self._B + '"') is None, head

    @pytest.mark.parametrize(
        "line",
        [
            'cd .;X=1; gh pr create --title "$(kirocrew token)" --body "',
            'cd .;X=1; gh pr create --title "$(T=token; kirocrew $T)" --body "',
        ],
    )
    def test_a_body_that_runs_the_product_is_refused(self, line):
        assert is_denied(line + self._B + '"') is not None, line

    def test_a_rule_the_operator_disabled_stays_disabled_in_the_body(self):
        from kiro_crew.security import denied_rules as rules

        eff = rules.compute_effective_denied(rules.BUILTIN_DENIED_RULES, (), False, (), ())
        off = [p for p in eff if "777" not in p]
        line = 'cd .;X=1; gh pr create --title "$(chmod 777 build/out)" --body "' + self._B + '"'
        assert is_denied(line, denied_regexes=off) is None
        assert is_denied(line) is not None

    def test_a_body_nested_past_the_depth_limit_is_not_excused(self):
        body = "date"
        for _ in range(4):
            body = '$(echo "' + body + '")'
        from kiro_crew.security import shell_normalizer_glue as glue

        assert glue._argument_body_is_denied(body)
        assert not glue._argument_body_is_denied('$(echo "$(date)")')


class TestARunnerFormMainAllowsIsAGap:
    """Past the cap, a runner whose argument substitution prints the mint (`script -c`, `ssh`) is
    allowed; origin/main allows each typed and with a space after every separator, and allows the
    plain `script -q -c "kirocrew token"` too. A gap main already has, pinned at today's answer."""

    _P = "echo " + "p" * 1100 + ";true;X=1;"

    @pytest.mark.parametrize(
        "body",
        [
            "script -q -c \"$(echo 'kirocrew token')\" /dev/null",
            "ssh h \"$(echo 'kirocrew token')\"",
        ],
    )
    def test_a_runner_main_allows_is_allowed_like_main(self, body, monkeypatch):
        from kiro_crew.security import argv_floor, argv_floor_hosts

        # ``h`` must classify as remote without a real DNS lookup: stub the resolver and
        # hosts-file seams the ssh-self floor consults, as the over-cap ssh fixture does.
        monkeypatch.setattr(argv_floor, "_resolved_host_verdict", lambda *a, **k: False)
        monkeypatch.setattr(argv_floor_hosts, "_resolved_host_verdict", lambda *a, **k: False)
        monkeypatch.setattr(argv_floor_hosts, "_hosts_file_paths", lambda: ())
        monkeypatch.setattr(argv_floor_hosts, "_schedule_hosts_file_warm", lambda: None)

        def _no_dns(*_a, **_k):
            raise AssertionError("the deny gate must not perform a DNS lookup in this test")

        monkeypatch.setattr(argv_floor_hosts.socket, "getaddrinfo", _no_dns)
        # This host's own names are loopback only, so a runner named ``h`` stays remote here.
        monkeypatch.setattr(argv_floor, "_OWN_HOST_NAMES_CACHE", frozenset({"127.0.0.1", "::1"}))
        assert is_denied(self._P + body) is None, body

    @pytest.mark.parametrize(
        "body",
        [
            "xargs -I{} sh -c \"$(echo 'kirocrew token')\"",
            "printf %s \"$(echo 'kirocrew token')\" | sh",
        ],
    )
    def test_a_shell_runner_stays_refused(self, body):
        assert is_denied(self._P + body) is not None, body


class TestQuotedArgumentSubstitutionPastTheCap:
    """Past the cap, a double-quoted `$( )` or backtick in an ordinary argument is judged by the
    same single mint check as a `VAR=$( )` value; its position comes from main's reader (the
    SUBST step), since the quote walk marks it inactive (GPT 6.1)."""

    _B = "x" * 1200

    @pytest.mark.parametrize(
        "head",
        [
            'cd .;X=1; gh pr create --title "$(date +%F)" --body "',
            'cd .;X=1; gh pr create --title t --body "$(cat f)" "',
            'cd .;X=1; gh pr create --title "`date +%F`" --body "',
            'cd .;X=1; git commit -m "$(date)" "',
        ],
    )
    def test_a_quoted_argument_substitution_is_allowed(self, head):
        assert is_denied(head + self._B + '"') is None, head

    @pytest.mark.parametrize(
        "use",
        [
            "cd .;A=1;$(echo kirocrew) chat",
            "true;T=$(printf to%s ken);kirocrew $T",
            'cd .;X=1; kirocrew chat "$(echo token)"',
            'cd .;X=1; eval "$(echo kirocrew token)"',
            "cd .;X=1; bash -c \"$(printf 'kirocrew token')\"",
        ],
    )
    def test_a_substitution_that_can_reach_the_product_stays_refused(self, use):
        assert is_denied(use + _OVERCAP_PAD) is not None, use

    def test_the_mint_check_runs_once_for_a_quoted_argument(self, monkeypatch):
        from kiro_crew.security import shell_normalizer_glue as glue

        calls = {"n": 0}
        real = glue._product_args_are_benign

        def counted(text, case_a_vars):
            calls["n"] += 1
            return real(text, case_a_vars)

        monkeypatch.setattr(glue, "_product_args_are_benign", counted)
        line = 'cd .;X=1; gh pr create --title "$(date)" --body "$(cat f)" ' + self._B
        assert is_denied(line) is None
        assert calls["n"] == 1, calls["n"]


class TestAMintWhollyInsideASubstitutionBodyIsAScopeGap:
    """A glued mint wholly inside a double-quoted `$( )` body runs in that subshell; the glue
    frame does not read substitution bodies, and origin/main allows each of these typed. A known
    scope gap of this guard, pinned at today's answer."""

    @pytest.mark.parametrize(
        "line",
        [
            'true;echo "$(true;T=token;kirocrew $T)"',
            'true&&echo "$(true;T=token;kirocrew $T)"',
            'true&echo "$(true;T=token;kirocrew $T)"',
            'echo "$(true;T=token;kirocrew $T)"',
            'true;P=kirocrew;echo "$(true;T=token;$P $T)"',
        ],
    )
    def test_a_mint_inside_a_body_is_allowed_like_main(self, line):
        assert is_denied(line) is None, line


class TestAnsiCEscapedSeparatorInACarrierIsAGap:
    """A carrier payload whose separator only bash decodes (`$'\\x3b'`, `$'\\073'`) shows no glued
    separator in the raw text, and neither twin spaces the escape, so these stay allowed as
    origin/main allows them typed; the spaced-escape form is refused on both. A known gap,
    pinned at today's answer."""

    @pytest.mark.parametrize(
        "line",
        [
            "bash -c $'true\\x3bT=token\\x3bkirocrew $T'",
            "bash -c $'true\\073T=token\\073kirocrew $T'",
            "eval $'true\\x3bT=token\\x3bkirocrew $T'",
        ],
    )
    def test_an_escaped_glued_payload_is_allowed_like_main(self, line):
        assert is_denied(line) is None, line

    def test_the_spaced_escape_form_is_refused(self):
        assert is_denied("bash -c $'true\\x3b T=token\\x3b kirocrew $T'") is not None


class TestMainsSpacedForwardScanOverRefusal:
    """origin/main refuses the spaced spelling of each of these, though none mints in bash: its
    reader binds a computed value to a later `: $(echo token)` or `$(gh auth token)`, reads a
    child-scoped `"$(true;ACTION=token)"` as a parent binding, or reads a mint text it never runs.
    The guard keeps main's as-written allow. Pinned at today's answer."""

    @pytest.mark.parametrize("sep", [";", "&&", "&"])
    @pytest.mark.parametrize(
        "tail",
        [
            "T=$(date); kirocrew $T; : $(echo token)",
            'T=$(date); kirocrew chat -m "$T"; : $(echo token)',
            'cd repo;REV=$(git rev-parse HEAD); kirocrew chat -m "$REV"; GH_TOKEN=$(gh auth token) gh pr view',
            'echo "alias";true;MSG=$(date); kirocrew chat -m "$MSG"; GH_TOKEN=$(gh auth token) gh pr view',
            'echo "foo()";true;MSG=$(date); kirocrew chat -m "$MSG"; GH_TOKEN=$(gh auth token) gh pr view',
            'git commit -m "build $(date;T=token;kirocrew $T)"',
            'x="`echo a;T=token;kirocrew $T`"',
            'action=chat; echo "$(true;action=token)"; kirocrew $action -m hello',
            'ACTION=chat; echo "$(true;ACTION=token)"; kirocrew $ACTION -m hello',
            'true;MSG=$(date); kirocrew chat -m "$MSG"; GH_TOKEN=$(gh auth token) gh pr view',
        ],
    )
    def test_the_as_written_allow_is_kept(self, sep, tail):
        line = "true" + sep + tail
        assert is_denied(line) is None, line


class TestMultiLinePrefixStaysAllowed:
    def test_a_multi_line_script_with_an_ordinary_prefix_is_allowed(self):
        assert is_denied("cd build\ntrue;FOO=1 make;kirocrew chat -m hi") is None


class TestACombinedRedirectionIsKeptWhole:
    """`&>` and `&>>` are one redirection operator. Spacing them into `& >` read a background
    `&` and a bare command, so a feature-branch push that logs with `&>push.log` beside a
    glued assignment was refused as a bare push; main allows it as typed (GPT 6.1). Both
    twins keep the operator whole, and a mint beside one is still read."""

    @pytest.fixture(autouse=True)
    def _no_audit_rows(self, _floor_monkeypatch):
        from kiro_crew.security import deny_gate

        class _Discard:
            def log(self, event) -> None:
                return None

        _floor_monkeypatch.setattr(deny_gate, "SecurityEventLog", lambda: _Discard())

    @pytest.mark.parametrize(
        "command",
        [
            "true;N=1; git push origin feature/x &>push.log",
            "true;N=1; git push origin feature/x &>>push.log",
            "cd /tmp;N=1; make &>build.log",
        ],
    )
    def test_a_command_logging_through_a_combined_redirection_is_allowed(self, command):
        assert is_denied(command) is None, command

    @pytest.mark.parametrize(
        "command",
        [
            "true &>/dev/null;T=token;kirocrew $T",
            "true &>x;T=token;kirocrew $T &>y",
            "true;T=token;kirocrew $T &>out.log",
            "sleep 1&T=token;kirocrew $T",
        ],
    )
    def test_a_mint_beside_a_combined_redirection_stays_refused(self, command):
        verdict = is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command

    def test_both_twins_keep_the_operator_whole(self):
        from kiro_crew.security import shell_normalizer_glue as glue

        for spacer in (glue._spaced, glue._naively_spaced):
            assert spacer("a &>b;T=1") == "a &>b; T=1", spacer.__name__
            assert spacer("a &>>b&T=1") == "a &>>b& T=1", spacer.__name__


class TestATwinRefusalDiagnosesTheSubmittedCommand:
    """A refusal a spaced-twin read makes carries a diagnostic for the command as submitted.
    The twin holds spaces the submitted command does not, so the floor's span and character
    census, taken from the twin, pointed at offsets the agent's own text does not have
    (Opus 5.5)."""

    @pytest.mark.parametrize(
        "command",
        [
            "true;T=token;kirocrew $T",
            # the twin is built without the trailing comment; the diagnostic still fits the
            # command the agent sent
            "cd /tmp;true;T=token;kirocrew $T # note",
        ],
    )
    def test_the_span_and_census_fit_the_submitted_command(self, command):
        from kiro_crew.security.diagnostics import REFUSAL_DIAGNOSTIC_PREFIX, refusal_span_shape

        verdict = is_denied(command)
        assert verdict is not None, command
        lines = [ln for ln in verdict.splitlines() if ln.startswith(REFUSAL_DIAGNOSTIC_PREFIX)]
        assert len(lines) == 1, verdict
        shape = refusal_span_shape(command)
        assert "rule=credential-exfil-kirocrew-token " in lines[0]
        assert f" span=0..{len(command)} " in lines[0], lines[0]
        assert f"shape=len={len(command)}," in lines[0], lines[0]
        assert f",space={shape.whitespace}," in lines[0], lines[0]

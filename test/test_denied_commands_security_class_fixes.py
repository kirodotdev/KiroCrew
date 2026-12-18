"""Pins for two kinds of harmless command the glued-separator guard must not refuse (GPT 6.1 on
``6ba060800c``), and the Windows scope row.

* A quoted-delimiter here-document that a bare ``cat`` or ``tee`` writes to a plain file is
  data: its literal ``;x=1`` tokens are no assignment work. Text fed to a shell, to a pipe, to a
  device or to a later ``bash file`` is still read.
* ``;;`` ends a ``case`` arm and what follows is the next pattern, never an assignment.
"""

from __future__ import annotations

import pytest

from kiro_crew.security import is_denied

P = "kiro" + "crew"
M = "T=token;" + P + " $T"
JS = "$(document).ready(function(){;x=1;});"
A18 = ";".join(f"A{i}={i}" for i in range(1, 19))
PAD = "y" * 1000


def _js(n: int) -> str:
    return "\n".join(JS for _ in range(n))


class TestAFileHeredocBodyIsData:
    @pytest.mark.parametrize(
        "command",
        [
            "mkdir -p d && cat > d/app.js <<'EOF'\n" + _js(35) + "\nEOF",
            "mkdir -p d; cat > d/app.js <<'EOF'\n" + _js(35) + "\nEOF",
            "cat <<'EOF' > d/app.js\n" + _js(35) + "\nEOF",
            "cat >> d/app.js <<'EOF'\n" + _js(35) + "\nEOF",
            'mkdir -p d && cat > d/app.js <<"EOF"\n' + _js(35) + "\nEOF",
            "mkdir -p d && cat > d/app.js <<-'EOF'\n" + _js(35) + "\nEOF",
            "mkdir -p d && tee d/app.js >/dev/null <<'EOF'\n" + _js(35) + "\nEOF",
            "mkdir -p d && cat > d/app.js <<'EOF'\n" + _js(500) + "\nEOF",
        ],
    )
    def test_a_file_write_is_allowed(self, command):
        assert is_denied(command) is None, command[:80]

    @pytest.mark.parametrize(
        "command",
        [
            # the body is run afterwards, or fed to a shell, a pipe or a device
            "mkdir -p d && cat > d/x.sh <<'EOF'\n"
            + A18
            + ";true;"
            + M
            + " $(date) "
            + PAD
            + "\nEOF\nbash d/x.sh",
            "mkdir -p d && cat > d/x.sh <<'EOF'\n"
            + A18
            + ";true;"
            + M
            + " $(date) "
            + PAD
            + "\nEOF\n. d/x.sh",
            "cd /tmp && cat <<'EOF' | sh\n" + A18 + ";true;" + M + " $(date) " + PAD + "\nEOF",
            "cd /tmp && tee x.sh <<'EOF' | sh\n" + A18 + ";true;" + M + " $(date) " + PAD + "\nEOF",
            "cd /tmp && bash <<'EOF'\n" + A18 + ";true;" + M + " $(date) " + PAD + "\nEOF",
            "bash -c \"$(cat > /dev/stdout <<'EOF'\n"
            + A18
            + ";true;"
            + M
            + " $(date) "
            + PAD
            + '\nEOF\n)"',
            "mkdir -p d && cat > d/app.js <<'EOF'\n" + _js(35) + "\nEOF\ntrue;" + M,
            "mkdir -p d && cat > d/app.js <<'EOF'\n"
            + _js(35)
            + "\nEOF\nbash <<'EOF'\ntrue;"
            + M
            + "\nEOF",
            "mkdir -p d && cat > d/app.js <<'E'OF\n" + _js(35) + "\nEOF\ntrue;" + M + "\n",
        ],
    )
    def test_a_body_that_reaches_a_shell_is_still_refused(self, command):
        assert is_denied(command) is not None, command[:80]


class TestACaseArmSeparatorIsNotAnAssignment:
    def test_a_token_shaped_case_pattern_after_a_double_semicolon_is_allowed(self):
        command = "ACTION=chat; case x in y) :;;ACTION=token) :;; esac; " + P + " $ACTION -m hello"
        assert is_denied(command) is None

    @pytest.mark.parametrize("op", [";&", ";;&", ";|"])
    def test_the_other_arm_terminators_are_kept_whole_too(self, op):
        command = f"ACTION=chat; case x in x) : {op}ACTION=token) : ;; esac; {P} $ACTION"
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            "case x in x) true;ACTION=token;; esac; " + P + " $ACTION",
            "case x in y) :;;x) true;ACTION=token;; esac; " + P + " $ACTION",
            "case x in y) :;;x) true;" + M + ";; esac",
            "case x in y) :;; esac;" + M,
            # the last pipeline stage runs in the current shell under zsh
            "ACTION=chat; true|ACTION=token; " + P + " $ACTION",
        ],
    )
    def test_a_case_or_pipeline_that_does_assign_is_still_refused(self, command):
        assert is_denied(command) is not None, command


class TestAPushTargetFromAGluedVariableIsRefusedInEverySpelling:
    # Main refuses the three twins and allows only the glued ``git.exe`` row; this change
    # closes that one (Security Scope Review on 6ba060800c reports it as a regression).
    @pytest.mark.parametrize(
        "command",
        [
            "git.exe fetch origin;BRANCH=feat/example;git.exe push -u origin $BRANCH",
            "git.exe fetch origin; BRANCH=feat/example; git.exe push -u origin $BRANCH",
            "git fetch origin;BRANCH=feat/example;git push -u origin $BRANCH",
            "git fetch origin; BRANCH=feat/example; git push -u origin $BRANCH",
        ],
    )
    def test_refused(self, command):
        assert is_denied(command) is not None


_TEST_PATHS = " ".join(f"test/test_x{i}.py::test_{i}" for i in range(70))


class TestAFixedValueSubstitutionPastTheCapStaysRefused:
    # KNOWN OVER-REFUSAL. Past the cap a glued separator before an assignment, with any
    # live substitution, is refused. A fixed-value body (pwd, date) looks inert, but its output
    # can spell the verb through the environment (``TZ``, the working directory), so a
    # measured exemption let a mint through and was dropped.
    @pytest.mark.parametrize(
        "command",
        [
            "cd /x&&PYTHONPATH=$(pwd)/src pytest " + _TEST_PATHS,
            "mkdir -p out&&TS=$(date +%s) ./build.sh " + _TEST_PATHS,
            "mkdir -p out&&TS=`date +%s` ./build.sh " + _TEST_PATHS,
        ],
    )
    def test_known_over_refusal(self, command):
        assert len(command) > 1000
        assert is_denied(command) is not None


class TestAnEscapedSeparatorBeforeATerminatorLookalikeStaysRead:
    @pytest.mark.parametrize(
        "command",
        [
            "echo " + _TEST_PATHS + f" \\;;T=token;{P} $T",
            "echo " + _TEST_PATHS + f" \\;&T=token&&{P} $T",
        ],
    )
    def test_a_glued_mint_after_an_escaped_semicolon_is_refused_past_the_cap(self, command):
        assert is_denied(command) is not None


class TestAComputedValueInAFileBodyStillCountsWherePrefixed:
    # A file here-document body leaves the work count, but each assignment whose value holds a
    # substitution anywhere still counts, so a body of prefixed computed values is refused fast
    # rather than read value by value past the loop-stall watchdog.
    @pytest.mark.parametrize(
        "body",
        [
            "\n".join(f"X{i}=x$(echo x);Y{i}=1" for i in range(400)),
            "\n".join(";a=b$(date);b=1;c=2" for _ in range(1200)),
            "\n".join(';a="x y $(date)";b=1;c=2' for _ in range(1200)),
            "\n".join(";a=b\\ c$(date);b=1;c=2" for _ in range(1200)),
            "\n".join(";a=b\\\n$(date);b=1;c=2" for _ in range(1200)),
            "\n".join(";a=b\x0c$(date);b=1;c=2" for _ in range(1200)),
        ],
        ids=["prefixed", "glued-prefixed", "quoted", "escaped-space", "continued", "form-feed"],
    )
    def test_refused(self, body):
        assert is_denied("mkdir -p d && cat > d/x.sh <<'EOF'\n" + body + "\nEOF\necho done")


def test_a_double_backslash_leaves_the_case_terminator_active():
    # ``\\;;`` is a literal backslash, then ``;;``: the next pattern is not an assignment.
    command = (
        "cat <<'E'\nhi\nE\nACTION=chat; case x in x) printf x\\\\;;ACTION=token) :;; esac; "
        + P
        + " $ACTION -m hello"
    )
    assert is_denied(command) is None


def test_a_file_body_of_line_start_computed_values_keeps_the_unadjusted_answer():
    # Seventeen ``X=$(...)`` lines are not glued assignments: the unadjusted count leaves this
    # under the bound, so the body adjustment must not push it over (Opus 5.5).
    body = "\n".join(f'META_{i}=$(printf "%s" v{i})' for i in range(17))
    command = (
        "mkdir -p scripts && cat > scripts/meta.sh <<'EOF'\n"
        + body
        + '\ncd "$(dirname "$0")/..";OUT=dist/meta.env\n'
        + "y" * 520
        + "\nEOF"
    )
    assert len(command) > 1000
    assert is_denied(command) is None


class TestEachReadHasItsOwnSubstitutionBudget:
    # The spaced-twin read is charged from zero, not on top of the as-written read, so a short
    # glued command is not refused for a budget neither read exceeds (Opus 5.5). One read
    # alone past the budget is refused as before.
    _V = "v" * 150

    @pytest.mark.parametrize("uses", [40, 60])
    def test_a_glued_command_within_the_budget_per_read_is_allowed(self, uses):
        assert is_denied(f"A={self._V}; true;X=1; echo " + " ".join(["$A"] * uses)) is None

    @pytest.mark.parametrize("spelling", ["true;X=1;", "true; X=1;", ""])
    def test_one_read_past_the_budget_is_still_refused(self, spelling):
        assert is_denied(f"A={self._V}; {spelling} echo " + " ".join(["$A"] * 200)) is not None


_WORDS = " ".join(f"word{i}" for i in range(160))


class TestAVariableCommandWordPastTheCapIsNotADataConsumer:
    # Past the cap ``$cat`` resolves to ``cat``, a data consumer, though a glued assignment
    # bound it to anything (KiroCrewCaptain review on 40da487124, item 1).
    @pytest.mark.parametrize(
        "use",
        [
            "$cat $echo",
            "${cat} ${echo}",
            '"$cat" "$echo"',
            "($cat $echo)",
            '("$cat" $echo)',
            "${cat:+$cat} token",
            "command $cat $echo",
            "( $cat $echo )",
            ">/dev/null $cat $echo",
            "''$cat $echo",
            "nohup $cat $echo",
            "\\\n$cat $echo",
            "echo $'\\'';$cat $echo",
            "# =(\n$cat $echo",
            "# it's\n$cat $echo # '",
        ],
    )
    @pytest.mark.parametrize("sep", [";", "&&"])
    @pytest.mark.parametrize("lead", ["echo", "cat README.md"])
    def test_refused(self, lead, sep, use):
        command = f"{lead} {_WORDS}{sep}cat={P}{sep}echo=token{sep}{use}"
        assert len(command) > 1000
        assert is_denied(command) is not None

    @pytest.mark.parametrize("arg", ["'$echo'", "\\$echo", "$cat"])
    def test_an_argument_naming_a_program_is_not_a_command_word(self, arg):
        command = f"echo {_WORDS};X=1; echo {arg}"
        assert len(command) > 1000
        assert is_denied(command) is None

    @pytest.mark.parametrize("tail", ['cat "$HOME/f" $X', 'cd "$PWD"; ls $X', 'echo "$1" "$X"'])
    def test_a_dollar_only_in_arguments_stays_allowed(self, tail):
        command = f"echo {_WORDS};X=1; {tail}"
        assert len(command) > 1000
        assert is_denied(command) is None

    @pytest.mark.parametrize("tail", ['echo "$echo"', "arr=( $cat )"])
    def test_known_over_refusal_an_expanding_argument_named_like_a_program(self, tail):
        # KNOWN OVER-REFUSAL: past the cap, an expanding argument whose name is also a program
        # on the line reads as a computed command word; the spaced spelling is allowed.
        assert is_denied(f"cat README.md; echo {_WORDS};X=1; {tail}") is not None
        assert is_denied(f"cat README.md; echo {_WORDS}; X=1; {tail}") is None

    @pytest.mark.parametrize("tail", ["X=1 # costs $5\ncat README.md", "X=1; echo $'a\\tb'"])
    def test_a_comment_or_ansi_c_argument_alone_stays_allowed(self, tail):
        command = f"echo {_WORDS};{tail}"
        assert len(command) > 1000
        assert is_denied(command) is None

    @pytest.mark.parametrize("array", ["arr=($cat $x)"])
    def test_an_array_element_is_not_a_command_word(self, array):
        command = f"cat README.md; echo {_WORDS};X=1; {array}"
        assert len(command) > 1000
        assert is_denied(command) is None

    def test_a_prefix_assignment_before_the_variable_word_is_still_refused(self):
        assert is_denied(f"echo {_WORDS};cat={P};echo=token;V=1 $cat $echo") is not None


class TestAHashTheShellDoesNotReadAsACommentPastTheCap:
    # A ``#`` after an escaped blank or inside ``${ ... }`` opens no comment, so the glued mint
    # after it runs (local Opus 5.5 review). Past the cap that reading fails closed.
    _PAD = "cat " + " ".join(f"f{i}" for i in range(260))

    @pytest.mark.parametrize("lead", ["cat a\\ #", "cat ${x:- #}"])
    def test_refused(self, lead):
        command = f"{self._PAD};{lead};T=token;{P} $T"
        assert len(command) > 1000
        assert is_denied(command) is not None

    @pytest.mark.parametrize("tail", ["X=1 # it's fine\ncat README.md", "X=1 #note"])
    def test_a_real_comment_stays_allowed(self, tail):
        assert is_denied(f"{self._PAD};{tail}") is None


class TestAnExpansionPastTheCapIsReadByTheMintFloor:
    # Past the cap any ``$`` leaves the trivially-simple fast path, so no comment, continuation
    # or quoting spelling hides a computed program word (local review lanes).
    _PAD = "cat " + " ".join(f"f{i}" for i in range(260))

    @pytest.mark.parametrize(
        "tail",
        [
            "cat $[1 #]&T=token;{P} $T",
            "cat x;T=token;cat={P};cat y \\\n#=(\n$cat $T",
        ],
    )
    def test_refused(self, tail):
        command = f"{self._PAD};" + tail.format(P=P)
        assert len(command) > 1000
        assert is_denied(command) is not None

    def test_known_over_refusal_a_variable_bound_to_a_data_program(self):
        # KNOWN OVER-REFUSAL: a command word computed from a variable is refused past the
        # cap even when the line binds it to a data program; the split spelling is allowed.
        assert is_denied(f"{self._PAD};X=1;echo=echo;command $echo ok") is not None
        assert is_denied(f"{self._PAD}; X=1; echo=echo; command $echo ok") is None


class TestASeparatorInsideABracedExpansionIsNotSpaced:
    # ``;``, ``&`` and ``|`` inside an unquoted ``${ ... }`` are pattern text, not separators;
    # spacing them changed what the pattern strips, so the spaced reading lost the verb
    # (local Opus 5.5 review).
    _PAD = "cat " + " ".join(f"f{i}" for i in range(260)) + ";"

    @pytest.mark.parametrize("pattern", ["${T%;*}", "${T%|}", "${T%&}", "${T%%;*}", "${T//[;]/}"])
    @pytest.mark.parametrize("past_cap", [False, True])
    def test_refused(self, pattern, past_cap):
        command = (self._PAD if past_cap else "") + f"true;T=token;{P} {pattern}"
        assert (len(command) > 1000) is past_cap
        assert is_denied(command) is not None

    @pytest.mark.parametrize(
        "lead", ["echo $${", "echo ${a:-{}", "cat <<'E'\n${\nE\ntrue"], ids=["pid", "bare", "doc"]
    )
    def test_a_brace_the_shell_does_not_open_hides_no_separator(self, lead):
        assert is_denied(f"{lead};true;T=token;{P} $T;: }}") is not None

    # A ``${`` before a glued separator means the twins cannot stand for the spaced spelling, so
    # the glued command is refused, wherever the ``${...}`` might end (local Opus 5.5 review and
    # the design review on it).
    _LEADS = {
        "none": "",
        "pid": "echo $${",
        "bare": "echo ${a:-{}",
        "quoted-doc": "cat <<'E'\n${\nE\n",
        "doc": "cat <<E\n\\${\nE\n",
        "single-quoted": "echo '${'",
        "comment": "# ${\n",
        "escaped": "echo \\${",
        "split-pid": "echo $$\\\n{",
    }
    _VERBS = ["${T%;*}", "${T%|}", "${T%;U=*}", "${T#;U=x;}", "$\\\n{T%;*}"]

    @pytest.mark.parametrize("lead", list(_LEADS), ids=list(_LEADS))
    @pytest.mark.parametrize("verb", _VERBS, ids=["semi", "pipe", "assign", "prefix", "split"])
    @pytest.mark.parametrize("after", [False, True], ids=["lead-first", "assignment-first"])
    @pytest.mark.parametrize("past_cap", [False, True], ids=["short", "past-cap"])
    def test_a_pattern_verb_behind_any_lead_is_refused(self, lead, verb, after, past_cap):
        text = self._LEADS[lead]
        glue = "" if not text or text.endswith("\n") else ";"
        if after:
            body = f"true;T=token;{text}{glue}{P} {verb};: }}"
        else:
            body = f"{text}{glue}true;T=token;{P} {verb};: }}"
        command = (self._PAD if past_cap else "") + body
        assert is_denied(command) is not None

    # Characters Python counts as blanks but bash does not: the twins space a separator glued
    # to one, so the expansion-order test must count it as glued too (local Opus 5.5 review).
    _NOT_BASH_BLANKS = [c for c in map(chr, range(0x110000)) if c.isspace() and c not in " \t"]

    @pytest.mark.parametrize("blank", _NOT_BASH_BLANKS, ids=lambda c: f"U+{ord(c):04X}")
    @pytest.mark.parametrize("sep", [";", "&&"])
    @pytest.mark.parametrize("past_cap", [False, True], ids=["short", "past-cap"])
    def test_a_separator_before_a_non_bash_blank_counts_as_glued(self, blank, sep, past_cap):
        command = (self._PAD if past_cap else "") + f"true{sep}T=token{sep}{P} ${{T%;{blank}*}}"
        assert is_denied(command) is not None

    def test_a_double_continuation_opener_is_refused(self):
        assert is_denied(f"true;T=token;{P} $\\\n\\\n{{T%;*}}") is not None

    def test_a_pattern_verb_after_a_substituted_value_is_refused(self):
        # Spacing only before an assignment is not enough: this row keeps a separator glued to
        # the product word, which main misreads beside the apostrophe and ``$(...)`` value.
        command = f'true;echo "don\'t";T0=$(echo t${{E}}oken);{P} ${{T0%;*}};: $(echo token)'
        assert is_denied(command) is not None

    @pytest.mark.parametrize(
        "command",
        ["true;X=a;echo ${HOME%/*}", "true;X=a;ls ${PWD##*/}", "true;X=a;b;echo ${HOME%/*}"],
    )
    def test_an_expansion_after_every_glued_separator_stays_allowed(self, command):
        assert is_denied(command) is None

    _READERS = [
        "echo ${X:-;}",
        "printf %s ${X//;/,}",
        "echo ${X%|*}",
        "cat ${F:-a;b}",
        "echo ${X/&/and}",
    ]

    @pytest.mark.parametrize("reader", _READERS)
    @pytest.mark.parametrize("sep", [";", "&&"])
    @pytest.mark.parametrize("past_cap", [False, True], ids=["short", "past-cap"])
    def test_known_over_refusal_a_separator_inside_a_reader_expansion(self, reader, sep, past_cap):
        # KNOWN OVER-REFUSAL (20 rows here): a harmless glued command with an unquoted
        # separator inside a ``${...}`` is refused. Workaround: put a space after each separator.
        lead = self._PAD if past_cap else ""
        assert is_denied(f"{lead}true{sep}X=a;b{sep}{reader}") is not None
        assert is_denied(f"{lead}true{sep} X=a; b{sep} {reader}") is None

    @pytest.mark.parametrize(
        "command",
        [
            'true;X=a;echo "${X%;*}"',
            "true;X=1; printf '%s\\n' '${value:-a;b}'",
            'true;X=1; printf %s "${value:-a;b}"',
            'export LD_LIBRARY_PATH="${CMAKE_PREFIX_PATH//;/:}";CTEST_OUTPUT_ON_FAILURE=1 ctest',
        ],
    )
    def test_a_quoted_separator_inside_an_expansion_is_allowed(self, command):
        # The quote-aware spaced twin leaves a quoted separator as written, so when the naive
        # twin is not read it changes nothing (GPT 6.1 and Security scope adjudication on
        # ca18b75e87).
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            'cd "${REPO_DIR}"&&GOFLAGS=-mod=mod go build ./...',
            'test -d "${HOME}/.venv"&&VIRTUAL_ENV="${HOME}/.venv" python3 -m pytest -q',
            '[ -n "${CI}" ]&&PYTEST_ADDOPTS=-q python3 -m pytest',
        ],
    )
    def test_an_ordinary_and_glued_after_an_expansion_is_allowed(self, command):
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "floor_id,inner",
        [
            ("self-protection-kill", f"pkill -f {P}"),
            ("sandbox-escape-ssh-self", "ssh localhost id"),
        ],
    )
    def test_the_expansion_order_check_reads_the_operators_floor_set(self, floor_id, inner):
        # An operator who disabled a self-protection floor keeps that answer: the reach check
        # behind the expansion-order refusal reads the effective floor set (GPT 6.1 on
        # ca18b75e87).
        from kiro_crew.security import denied_rules

        floor = denied_rules._SELF_PROTECTION_FLOOR_BY_ID[floor_id]
        regexes = [
            r
            for r in denied_rules.compute_effective_denied(
                denied_rules.BUILTIN_DENIED_RULES, (), False, (), ()
            )
            if r != floor
        ]
        command = 'echo "${value}";X=1; echo "$(' + inner + ')"'
        spaced = 'echo "${value}"; X=1; echo "$(' + inner + ')"'
        assert is_denied(spaced, denied_regexes=regexes) is None
        assert is_denied(command, denied_regexes=regexes) is None

    @pytest.mark.parametrize(
        "glued,spaced",
        [
            ("true;D=${HOME}/a;cd $D;ls", "true; D=${HOME}/a; cd $D; ls"),
            ("true;A=${1:-x};B=${2:-y};echo $A $B", "true; A=${1:-x}; B=${2:-y}; echo $A $B"),
        ],
    )
    def test_a_glued_separator_after_a_closed_expansion_is_allowed(self, glued, spaced):
        # The separator sits outside every ``${...}``, so the twins space it as the shell
        # reads it (Captain review on 76ab216b67, item 1).
        assert is_denied(glued) is None
        assert is_denied(spaced) is None

    @pytest.mark.parametrize(
        "command",
        [
            'cd "${REPO_ROOT}";GIT_PAGER=cat git log --oneline -5',
            'VERSION="${GITHUB_REF#refs/tags/}";TAG="v$VERSION";git tag --list "$TAG"',
            'curl -sS "${BASE_URL}/api/runs?limit=5&offset=0" # don\'t page further',
            'cat > run.sh <<\'EOF\'\nROOT="${ROOT:-.}";LOG="$ROOT/log"\necho "$LOG"\nEOF',
        ],
    )
    def test_an_ordinary_command_with_a_closed_expansion_is_allowed(self, command):
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "text,inside",
        [
            ("echo ${X%;*}", True),  # a separator inside the pattern
            ("echo ${X:-;b=1}", True),  # no close: an unproven close counts as inside
            ("echo ${X%\\};b=1", True),  # an escaped close does not end the span
            ("echo ${X%'}'};b=1", False),  # a single-quoted close is data, the later one closes
            ("echo ${X:-${Y};b=1}", True),  # a nested opener needs its own close
            ("echo $${;a;b}", True),  # a ``${`` bash does not open still counts
            ("echo $\\\n{X%;*}", True),  # an opener split by a line continuation
            ("echo ${X};b=1", False),
            ('echo "${X}";b=1', False),
        ],
    )
    def test_the_expansion_order_test_fires_only_inside_an_expansion_span(self, text, inside):
        from kiro_crew.security import shell_normalizer_glue  # a module this change adds

        assert shell_normalizer_glue._separator_in_expansion_span(text) is inside

    @pytest.mark.parametrize(
        "glued,spaced",
        [
            (
                'set -euo pipefail;ROOT="${ROOT:-$(pwd)}";cd "$ROOT"',
                'set -euo pipefail; ROOT="${ROOT:-$(pwd)}"; cd "$ROOT"',
            ),
        ],
    )
    def test_known_over_refusal_an_expansion_where_the_product_could_be_reached(
        self, glued, spaced
    ):
        # KNOWN OVER-REFUSAL: outside every ``${...}`` span the check still fires when an
        # expansion is not a plain ``${NAME}`` (here a default) and the reach check finds a live
        # substitution. Workaround: put a space after each separator.
        assert is_denied(glued) is not None
        assert is_denied(spaced) is None

    def test_a_plain_name_expansion_keeps_the_twins_answer(self):
        # Only plain ``${NAME}`` expansions, a closed quote walk and no ambiguous quoting: the
        # spaced twin is the spelling bash runs, so the reach check is skipped.
        glued = "bash -c 'cd \"${REPO_ROOT}\";GIT_PAGER=cat git log --oneline -5'"
        assert is_denied(glued) is None
        assert is_denied(glued.replace('";', '"; ')) is None

    @pytest.mark.parametrize(
        "command",
        [
            'OUT="${TMPDIR:-/tmp}/kc-out";LOG="$OUT/run.log";mkdir -p "$OUT"',
            'curl -sS -H "Authorization: Bearer $(gh auth token)" '
            '"https://api.github.com/repos/${GH_REPO}/actions/runs?branch=main&per_page=5"'
            " | jq '.workflow_runs[].status'",
        ],
    )
    def test_an_ordinary_command_the_product_cannot_reach_is_allowed(self, command):
        # The other Security scope adjudication rows: a closed ``${...}`` and no way to the
        # product, so the twins' answer stands.
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "default", ["${a:-{}", "${a:-}}", "${a:-${b:-{}}", "${a:=}}", '"${a:-{}"']
    )
    @pytest.mark.parametrize("tail", ["", ";: }", " #}"])
    @pytest.mark.parametrize("past_cap", [False, True], ids=["short", "past-cap"])
    def test_a_bare_brace_in_a_default_does_not_prove_the_close(self, default, tail, past_cap):
        # A bare brace inside the span means the close is unproven, so the separators after it
        # count as inside the span and the glued mint is refused. Main allows this spelling
        # even spaced, which is why the twins cannot answer it (Captain review on 76ab216b67).
        lead = self._PAD if past_cap else ""
        assert is_denied(f"{lead}true&&T=token&&echo {default}&&{P} $T{tail}") is not None

    @pytest.mark.parametrize("pattern", ["${T%\\;}", "${T//\\;/}", "${T%\\&}", "${T%\\|}"])
    @pytest.mark.parametrize("sep", [";", "&&"])
    @pytest.mark.parametrize("past_cap", [False, True], ids=["short", "past-cap"])
    def test_an_escaped_separator_in_a_pattern_is_refused(self, pattern, sep, past_cap):
        # The naive twin spaces a backslash-escaped separator too, which breaks the pattern, so
        # it counts inside the span wherever the naive twin is read (Opus 5.5 on 2cee73138c).
        lead = self._PAD if past_cap else ""
        assert is_denied(f"{lead}true{sep}T=token{sep}{P} {pattern}") is not None

    @pytest.mark.parametrize("word", ["${a}", '"${a}"', "${a}x", "'${a}'", "${a:-${b}}"])
    @pytest.mark.parametrize("past_cap", [False, True], ids=["short", "past-cap"])
    def test_an_and_glued_to_a_word_after_an_expansion_is_refused(self, word, past_cap):
        # Main reads a ``&&`` glued to the word before it as part of that word, so the spaced
        # twin with a space on both sides of ``&&`` is read too, and it refuses the mint.
        lead = self._PAD if past_cap else ""
        assert is_denied(f"{lead}true&&T=token&&echo {word}&&{P} $T") is not None
        assert is_denied(f"{lead}A={word} && B=1 && ls") is None

    @pytest.mark.parametrize("word", ["${a}", '"${a}"', "${a}x", "'${a}'", "${a:-${b}}"])
    def test_a_harmless_and_glued_to_a_word_after_an_expansion_is_allowed(self, word):
        # Under the cap the both-sides spelling is read, so a harmless command keeps its
        # answer (Security scope adjudication on ca18b75e87). Past the cap it fails closed.
        assert is_denied(f"A={word}&&B=1&&ls") is None
        assert is_denied(f"{self._PAD}A={word}&&B=1&&ls") is not None


class TestACarrierBoundByAGluedAssignmentReadsItsPayload:
    # The spaced twin binds ``S`` and exposes ``$S -c``, but its glued payload stays glued, so
    # the naive twin is read as well (KiroCrewCaptain review on 40da487124, item 2).
    @pytest.mark.parametrize(
        "carrier", ["S=bash; $S -c", "S=sh; $S -c", "S=bash; $S -lc", "S=eval; $S"]
    )
    @pytest.mark.parametrize("sep", [";", "&&"])
    def test_refused(self, carrier, sep):
        command = f"true{sep}{carrier} 'true;T=token;{P} $T'"
        assert is_denied(command) is not None

    def test_a_harmless_payload_stays_allowed(self):
        assert is_denied("true;S=bash; $S -c 'echo hi'") is None

    def test_known_over_refusal_a_printed_example_in_the_payload(self):
        # KNOWN OVER-REFUSAL, parity with the written-out ``bash -c`` spelling, which is
        # refused too: a printed glued example inside a ``-c`` payload is read quote-blind.
        printed = f"'echo eval \"true;T=token;{P} $T\"'"
        assert is_denied("true; bash -c " + printed) is not None
        assert is_denied("true;S=bash; $S -c " + printed) is not None

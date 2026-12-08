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

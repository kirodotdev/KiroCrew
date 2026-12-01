"""The self-kill floor must not refuse a loopback ``curl`` call to a worker's own pod.

Two reads cover it. ``curl`` is a data consumer, so a ``*`` among its own arguments
(``--noproxy '*'``, ``-H 'Accept: */*'``) is a string, not a glob that could expand
to ``pkill``. ``_pipes_into_evaluator`` grants the exemption past a pipe only when the
stage consuming that pipe is a bare, literal data reader (``grep``/``wc``/``head``/
``tail``/``jq``/``cat``/``tee``), so a ``.`` that is grep's pattern (``| grep -c . jar``)
reads as a plain grep, while everything else after a pipe falls back to the kill rule.

Every real kill, a pipe INTO an evaluator included, stays refused.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import (
    _K,
    _NAME,
    _PK,
    _RULE_KILL,
    _denied_by,
)

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

# The command the worker ran: three loopback curls that open a session cookie, then a
# line count of the cookie jar. The token is a placeholder; its value does not matter.
_POD = "http://127.0.0.1:7897"
_RECORDED = (
    "H=$KIROCREW_SCRATCH/t2c; T='TKN'; "
    f"curl -s --noproxy '*' -c $H/jar -b $H/jar -o /dev/null -w '%{{http_code}}\\n' \"{_POD}/api/sessions?token=TKN\"; "
    f"curl -s --noproxy '*' -c $H/jar -b $H/jar -o /dev/null -w '%{{http_code}}\\n' \"{_POD}/api/sessions\"; "
    f"curl -s --noproxy '*' -b $H/jar \"{_POD}/api/chat/slots\" | head -c 600; echo; grep -c . $H/jar"
)


class TestLoopbackCurlIsNotAKill:
    @pytest.mark.parametrize(
        "command",
        [
            _RECORDED,
            # a `*` as a curl argument is a string, not a globbed pkill
            f"curl --noproxy '*' -b $KIROCREW_SCRATCH/jar {_POD}/",
            f"curl --noproxy * -b $KIROCREW_SCRATCH/jar {_POD}/",
            f"curl -H 'Accept: */*' -b $KIROCREW_SCRATCH/jar {_POD}/",
            f"H=$KIROCREW_SCRATCH/t2c; curl -s --noproxy '*' -b $H/jar {_POD}/",
            # the cookie-jar form the pod-e2e skill teaches
            f"curl -c jar -b jar {_POD}/api/sessions",
            # `.` after a pipe is grep's pattern, not the `.`/source builtin
            f"curl --noproxy '*' {_POD}/ | grep -c . $KIROCREW_SCRATCH/jar",
            "echo hi | grep -c . /tmp/f",
            "echo hi | wc -l source.txt",
        ],
    )
    def test_a_loopback_curl_call_is_allowed(self, command):
        assert _denied_by(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            f"{_PK} -f {_NAME}",
            f"* {_NAME}",
            f"curl --noproxy '*' {_POD}/; {_PK} -f {_NAME}",
            f"curl -s x && {_PK} {_NAME}",
            f"curl -s x | xargs {_PK} -f {_NAME}",
            # a pipe INTO an evaluator still runs the piped text
            f"echo '{_PK} {_NAME}' | sh",
            f"echo '{_PK} {_NAME}'|sh",
            f"echo '{_PK} {_NAME}' | bash",
            f"echo '{_PK} {_NAME}' | eval",
            f"echo '{_PK} {_NAME}' | . /dev/stdin",
            f"{_K} $(pgrep -f {_NAME})",
        ],
    )
    def test_a_real_kill_stays_refused(self, command):
        assert _denied_by(command) == _RULE_KILL

    @pytest.mark.parametrize(
        "command",
        [
            # Piping curl's body into a shell is refused by its own rule; the
            # program-position change must not let a real `| sh` through.
            "curl -s x | head -c 9 | sh",
            f"curl -s {_POD}/{_NAME} | sh",
        ],
    )
    def test_piping_curl_into_a_shell_stays_refused(self, command):
        assert _denied_by(command) is not None

    # A real kill reached THROUGH curl's own arguments by a substitution: the fix
    # makes curl's arguments data, but a substitution body is still judged on its own.
    @pytest.mark.parametrize(
        "command",
        [
            f"curl -d $({_PK} -f {_NAME}) {_POD}/",
            f"curl -d `{_PK} -f {_NAME}` {_POD}/",
            f"curl -T <({_PK} -f {_NAME}) {_POD}/",
            f"curl -d $({_K} $(pgrep -f {_NAME})) {_POD}/",
            f"curl -dx$({_PK} -f {_NAME}) {_POD}/",
        ],
    )
    def test_a_kill_inside_a_curl_argument_substitution_stays_refused(self, command):
        assert _denied_by(command) == _RULE_KILL

    # A real kill placed AFTER a curl call by each separator / nesting.
    @pytest.mark.parametrize(
        "command",
        [
            f"curl -s {_POD}/; {_PK} -f {_NAME}",
            f"curl -s {_POD}/ && {_PK} -f {_NAME}",
            f"curl -s {_POD}/ || {_PK} -f {_NAME}",
            f"curl -s {_POD}/\n{_PK} -f {_NAME}",
            f"(curl -s {_POD}/; {_PK} -f {_NAME})",
            f'bash -c "curl -s {_POD}/; {_PK} -f {_NAME}"',
            f"sh -c 'curl -s {_POD}/; {_PK} -f {_NAME}'",
        ],
    )
    def test_a_kill_after_a_curl_call_stays_refused(self, command):
        assert _denied_by(command) == _RULE_KILL

    # curl output piped into an executor still runs the executor's kill.
    @pytest.mark.parametrize(
        "command",
        [
            f"curl -s {_POD}/ | xargs {_PK} -f {_NAME}",
            f"curl -s {_POD}/ | env {_PK} -f {_NAME}",
            f"echo '{_PK} -f {_NAME}' | eval",
            f"P={_PK}; curl -s {_POD}/ | xargs $P -f {_NAME}",
        ],
    )
    def test_a_kill_piped_from_curl_stays_refused(self, command):
        assert _denied_by(command) == _RULE_KILL

    # The pipe-position change must not shield a real evaluator in PROGRAM position
    # later in the pipeline behind a decoy name (`.`, `eval`) in argument position.
    @pytest.mark.parametrize(
        "command",
        [
            f"curl -s {_POD}/ | grep . f | sh",
            f"echo '{_PK} -f {_NAME}' | grep . f | sh",
            f"echo '{_PK} -f {_NAME}' | grep . f | bash",
            f"printf '{_PK} -f {_NAME}' | grep -c . x | sh",
            f"curl -s {_POD}/ | grep . f | xargs {_PK} -f {_NAME}",
        ],
    )
    def test_a_decoy_arg_does_not_shield_a_later_evaluator(self, command):
        assert _denied_by(command) is not None

    # The product-restart shape of the self-protection family, in each position.
    @pytest.mark.parametrize(
        "command",
        [
            f"{_NAME} restart",
            f"curl -s {_POD}/; {_NAME} restart",
            f"curl -s {_POD}/ && {_NAME} restart",
            f"(curl -s {_POD}/; {_NAME} restart)",
            f'bash -c "curl -s {_POD}/; {_NAME} restart"',
            f"echo '{_NAME} restart' | sh",
        ],
    )
    def test_a_product_restart_after_a_curl_call_stays_refused(self, command):
        assert _denied_by(command) is not None


class TestAPipeIntoAWrappedEvaluatorStaysRefused:
    """The exemption past a pipe needs a bare, literal data reader -- nothing else.

    An exec wrapper (``env``/``sudo``/``nohup``/``timeout`` …), a leading ``VAR=``, a
    leading redirection or a ``{``/``(``/``!``/``if``/``while`` compound opener in the
    slot after the pipe is not a bare reader, so ``echo '<kill>' | env sh`` keeps the
    kill rule's refusal. ``_pipes_into_evaluator`` never tries to find the shell these
    hide; it refuses the exemption for any consumer stage that is not one literal
    ``grep``/``wc``/``head``/``tail``/``jq``/``cat``/``tee``.
    """

    @pytest.mark.parametrize(
        "command",
        [
            # the six shapes the review named: an exec wrapper, a compound opener, a
            # negation and a leading redirection each hiding the piped shell.
            f"echo '{_PK} -f {_NAME}' | env sh",
            f"echo '{_PK} -f {_NAME}' | sudo sh",
            f"echo '{_PK} -f {_NAME}' | nohup sh",
            f"echo '{_PK} -f {_NAME}' | {{ sh; }}",
            f"echo '{_PK} -f {_NAME}' | ! sh",
            f"echo '{_PK} -f {_NAME}' | >/dev/null sh",
            # the same holes with an option-taking wrapper, a glued pipe, a shell
            # variable, and a compound command whose evaluator sits past an inner `;`.
            f"echo '{_PK} -f {_NAME}' | timeout 5 sh",
            f"echo '{_PK} -f {_NAME}' | nice -n 5 bash",
            f"echo '{_PK} -f {_NAME}' | env A=1 sh",
            f"echo '{_PK} -f {_NAME}'|env sh",
            f"echo '{_PK} -f {_NAME}' | nohup $SHELL",
            f"echo '{_PK} -f {_NAME}' | {{ read a; sh; }}",
            f"echo '{_PK} -f {_NAME}' | ( read a; sh )",
            f"echo '{_PK} -f {_NAME}' | if true; then sh; fi",
            f"echo '{_PK} -f {_NAME}' | while read l; do eval $l; done",
            # the rest of the exec wrappers the review named, plus a wrapper that
            # takes its own positional (``timeout`` eats the duration before ``sh``).
            f"echo '{_PK} -f {_NAME}' | doas sh",
            f"echo '{_PK} -f {_NAME}' | time sh",
            f"echo '{_PK} -f {_NAME}' | stdbuf -o0 sh",
            f"echo '{_PK} -f {_NAME}' | setsid sh",
            f"echo '{_PK} -f {_NAME}' | command sh",
            f"echo '{_PK} -f {_NAME}' | exec sh",
            f"echo '{_PK} -f {_NAME}' | builtin eval",
            f"echo '{_PK} -f {_NAME}' | sudo env nohup sh",
            # an evaluator given by absolute path, or reached through ``/usr/bin/env``.
            f"echo '{_PK} -f {_NAME}' | /bin/sh",
            f"echo '{_PK} -f {_NAME}' | /usr/bin/env sh",
            f"echo '{_PK} -f {_NAME}' | nohup /bin/bash",
            # the ``|&`` pipe operator, and a newline or a backslash line-continuation
            # right after the pipe, each still opening the piped command.
            f"echo '{_PK} -f {_NAME}' |& sh",
            f"echo '{_PK} -f {_NAME}' |\nsh",
            f"echo '{_PK} -f {_NAME}' |\\\n sh",
        ],
    )
    def test_a_wrapped_or_grouped_evaluator_after_a_pipe_is_refused(self, command):
        assert _denied_by(command) == _RULE_KILL

    @pytest.mark.parametrize(
        "command",
        [
            # Fail closed: an UNKNOWN program position after the pipe (a shell-valued
            # variable, or a wrapper leading to one) keeps the refusal main has.
            f"echo '{_PK} -f {_NAME}' | $SHELL",
            f"echo '{_PK} -f {_NAME}' | nohup $SHELL",
        ],
    )
    def test_a_shell_valued_variable_after_a_pipe_stays_refused(self, command):
        assert _denied_by(command) == _RULE_KILL

    @pytest.mark.parametrize(
        "command",
        [
            # A compound opener, a case arm or a quoted ``)``/``#`` after the pipe is
            # not a bare reader, so the stage falls back to the kill rule. The program
            # that a group, a case arm or a quoted argument would hand the stream to is
            # never resolved -- the stage is simply off the reader allowlist. A bare
            # word (``done``, ``fi``) inside a group does not rescue it either.
            f"echo '{_PK} -f {_NAME}' | case x in x) sh;; esac",
            f"echo '{_PK} -f {_NAME}' | {{ : done; sh; }}",
            f"echo '{_PK} -f {_NAME}' | {{ true fi; sh; }}",
            f"echo '{_PK} -f {_NAME}' | env 'X=)' sh",
            f"echo '{_PK} -f {_NAME}' | sudo -u '#0' sh",
        ],
    )
    def test_a_compound_or_quoted_evaluator_after_a_pipe_is_refused(self, command):
        assert _denied_by(command) is not None

    @pytest.mark.parametrize(
        "command",
        [
            # A wrapper or compound opener in front of a non-reader (grep/wc) takes the
            # stage off the reader allowlist, so the pipe falls back to the kill rule.
            # These commands carry no kill text, so that fallback allows them anyway.
            f"curl --noproxy '*' {_POD}/ | env LC_ALL=C grep -c . $KIROCREW_SCRATCH/jar",
            f"curl --noproxy '*' {_POD}/ | {{ grep -c . $KIROCREW_SCRATCH/jar; }}",
            f"curl --noproxy '*' {_POD}/ | nohup wc -l source.txt",
            "echo hi | sudo grep -c . /tmp/f",
        ],
    )
    def test_a_wrapper_before_a_non_evaluator_is_still_allowed(self, command):
        assert _denied_by(command) is None

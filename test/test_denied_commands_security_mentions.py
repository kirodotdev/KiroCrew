"""Tests that naming a program is not running it.

The product name or a kill verb in a data command's argv is a mention; an executor
wrapper still gets the refusal. The permission-verb rows are covered by
``test_argv_rules.py``, since they are matched on argv rather than as text.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _KA, _NAME, _PK, _TOK, _denied_by

# Each test starts with the macOS libc and libproc handle caches unbuilt and puts them
# back after, as every test of the test_denied_commands_security family does (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


def _named(origin, *cases):
    """Lead each case with the test name it came from, so the old name stays in its id."""
    return [(origin, *c) if isinstance(c, tuple) else (origin, c) for c in cases]


class TestNameAsDataIsNotAnInvocation:
    """The product name in a DATA command's argv is a mention, not an invocation.

    ``echo <name> <verb>`` prints two words. Both halves of the union were
    position-blind about this: the regex matched the two words co-occurring, and the
    argv predicate treated the name as a program wherever it appeared in an argv.

    The classification is a DENYLIST of data consumers rather than an ALLOWLIST of
    executors, on purpose. Many commands hand their remaining argv to an executor
    (``ssh``, ``docker exec``, ``sudo``, ``env``, ``nohup``, ``timeout``,
    ``runuser``, ``chroot``, ``pkexec``, ``xargs``), so enumerating THOSE would make
    a forgotten entry a silent bypass; enumerating data consumers makes a forgotten
    entry a false positive instead — visible and safe.
    """

    @pytest.mark.parametrize(
        ("origin", "cmd"),
        [
            *_named(
                "test_name_and_verb_as_data_allowed",
                f"echo {_NAME} {_TOK}",
                f"echo 'the {_NAME} {_TOK} command mints a credential'",
                f"printf '%s' {_NAME} {_TOK}",
                f"cat notes.md | grep {_NAME} {_TOK}",
                f"git commit -m 'note: {_NAME} {_TOK} rule'",
            ),
            *_named(
                "test_kill_verb_as_data_allowed",
                f"echo {_PK} {_NAME}",
                f"echo 'run {_PK} {_NAME} to stop it'",
            ),
        ],
    )
    def test_names_as_data_allowed(self, origin, cmd):
        assert _denied_by(cmd) is None

    @pytest.mark.parametrize(
        "cmd",
        [
            f"ssh remote-host {_NAME} {_TOK}",
            f"docker exec c {_NAME} {_TOK}",
            f"sudo {_KA} {_NAME}",
            f"KIROCREW_HOME=/tmp/h {_NAME} {_TOK}",
            f"env FOO=1 {_NAME} {_TOK}",
            f"nohup {_NAME} {_TOK}",
            f"timeout 5 {_NAME} {_TOK}",
        ],
    )
    def test_executor_wrappers_still_blocked(self, cmd):
        # These pass their remaining argv to something that runs it, so the name IS
        # reachable as a program.  An executor allowlist would have to name every
        # one of them; the denylist shape means an unrecognised program defaults to
        # "this could execute the name".
        assert _denied_by(cmd) is not None

    # A nested-shell verb (eval/source/.) sitting as a data consumer's argument is printed
    # text, not a command: ``echo eval '<script>'`` runs echo and prints the words. The
    # payload walk treats such a verb as a carrier only when the consumer's output reaches a
    # shell; here it goes to stdout, so the command is allowed (as on main).
    _MINT = f"true;T={_TOK};{_NAME} $T"

    @pytest.mark.parametrize(
        "cmd",
        [
            f"echo eval '{_MINT}'",
            f"printf 'eval %s' '{_MINT}'",
        ],
    )
    def test_a_printed_nested_shell_verb_is_data_allowed(self, cmd):
        assert _denied_by(cmd) is None

    @pytest.mark.parametrize(
        "cmd",
        [
            # The consumer's output IS read by a shell, so the exemption is withdrawn and the
            # printed script is judged: a pipe into an evaluator, or a command substitution in
            # an evaluator's argument / program position.
            f"echo eval '{_MINT}' | bash",
            f"echo eval '{_MINT}' | sh -s",
            f"eval \"$(echo '{_MINT}')\"",
            f"bash -c \"$(printf '%s' '{_MINT}')\"",
            # Any redirect / process substitution / pipe / exec / grouping / function on the
            # WHOLE line turns the exemption off (stdout can be routed to a shell from
            # anywhere), so the printed verb is judged and the mint is refused.
            f"echo eval '{_MINT}' > /tmp/f; bash /tmp/f",
            f"echo eval '{_MINT}' > /tmp/f && . /tmp/f",
            f"echo eval '{_MINT}' | at now",
            f"echo eval '{_MINT}' > >(bash)",
            f"exec > >(bash); echo eval '{_MINT}'",
            f"exec >/tmp/f; echo eval '{_MINT}'; bash /tmp/f",
            f"{{ echo eval '{_MINT}'; }} > /tmp/f; . /tmp/f",
            f"(echo eval '{_MINT}') | bash",
            f"f(){{ echo eval '{_MINT}'; }}; f | sh",
            f"x=$(echo eval '{_MINT}'); $x",
        ],
    )
    def test_a_printed_verb_feeding_a_shell_is_still_blocked(self, cmd):
        assert _denied_by(cmd) is not None

    @pytest.mark.parametrize(
        "cmd",
        [
            # The printed `echo eval '<mint>'` and a second, EXECUTED `eval '<mint>'` carry the
            # SAME string. The exemption must drop the printed one by its verb index, not by
            # payload text, or it removes the executed one too and the mint runs.
            f"echo eval '{_MINT}' && eval '{_MINT}'",
            f"echo eval '{_MINT}' & eval '{_MINT}'",
            f"echo eval '{_MINT}'\neval '{_MINT}'",
            f"printf 'eval %s' '{_MINT}'; eval '{_MINT}'",
        ],
    )
    def test_a_printed_verb_beside_an_identical_executed_verb_is_blocked(self, cmd):
        assert _denied_by(cmd) is not None

    @pytest.mark.parametrize(
        "cmd",
        [
            f"bash -c 'echo eval \"{_MINT}\"'",
            f"sh -c 'echo eval \"{_MINT}\"'",
        ],
    )
    def test_a_printed_verb_inside_a_c_string_is_a_known_over_refusal(self, cmd):
        # KNOWN OVER-REFUSAL (declared in the PR not-covered list): the data-consumer exemption
        # for a printed nested-shell verb applies only to a TOP-LEVEL simple command, never one
        # carried inside a ``-c`` string (or ``$( )`` / backtick / ``eval``). ``bash -c 'echo
        # eval "<script>"'`` only prints the script and mints nothing, so this is a refusal on
        # the safe side; the 15f4aa96 head refused it too. Narrowing the exemption to reach it
        # safely is deferred (it must keep refusing when the -c output is itself piped or
        # redirected to a shell), so it stays refused here.
        assert _denied_by(cmd) is not None

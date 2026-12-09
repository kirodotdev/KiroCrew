"""Tests that the interpreter deny rows stay linear on a word of repeated call names."""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _RULE_KILL, _RULE_MINT, _rule_pattern

from conftest import assert_rejected_without_backtracking
from kiro_crew.security import is_denied

# Each test starts with the macOS libc and libproc handle caches unbuilt and puts them
# back after, as every test of the test_denied_commands_security family does (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


class TestInterpreterRowsRepeatedCallName:
    @pytest.mark.parametrize("name", ["spawn", "exec", "create_subprocess_"])
    @pytest.mark.parametrize("rule_id", [_RULE_KILL + "-interpreter", _RULE_MINT + "-argv"])
    def test_interpreter_rules_stay_linear_on_a_word_of_repeated_call_names(self, rule_id, name):
        # Each copy of a call name with an open tail starts a match; the tail must
        # stop at the next copy rather than read the rest of the word every time.
        from kiro_crew.security import _deny_matcher

        matcher = _deny_matcher(_rule_pattern(rule_id))

        def reject(text: str) -> None:
            assert not matcher.match(text)

        assert_rejected_without_backtracking(reject, lambda n: "echo " + name * n)

    @pytest.mark.parametrize(
        "command",
        [
            "node -e 'spawnspawnsync(\"pkill -f kirocrew\")'",
            "node -e 'execexecfilesync(\"pkill -f kirocrew\")'",
            "python -c 'create_subprocess_create_subprocess_shell(\"pkill kirocrew\")'",
            'node -e \'spawnspawn(["kirocrew","token"])\'',
            "node -e 'execspawnexecsync(\"kirocrew token\")'",
        ],
    )
    def test_a_repeated_call_name_still_reaches_its_row(self, command):
        assert is_denied(command)

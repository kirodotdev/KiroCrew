"""A same-line variable's value is charged to the gate call's budget before it is put in.

Both assignment resolvers charge every substitution to one budget per ``is_denied`` call,
each distinct input once. Past it a use stays as written and the gate refuses the command
with its own note, whatever rules are on; under it every answer is unchanged. Counts,
never a clock.
"""

from __future__ import annotations

import pytest

from kiro_crew.security import (
    argv_floor_ssh_assign,
    call_views,
    deny_gate,
    deny_waiver,
    is_denied,
    shell_normalizer,
)
from kiro_crew.security.paths import MAX_SCANNABLE_COMMAND_CHARS

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_REFUSAL = "variable substitutions adding more than 20480 characters"
_NOTE = "write the value out or split the command"
_BUDGET = 20 * 1024  # call_views.SUBSTITUTION_BUDGET_CHARS, spelled out so the base collects
_VALUE = "a" * 1000


def _issue_command(length: int, uses: int) -> str:
    """The issue's shape: a long quoted value assigned once, then used many times."""
    return f'A="{"a" * length}"; git status ' + " ".join(["${A}"] * uses)


def _in_one_call(read):  # type: ignore[no-untyped-def]
    """``read()`` inside one gate call's scope, and whether it spent the call's budget."""
    return call_views.sharing_views(lambda: (read(), call_views.substitution_budget_spent()))()


def _line(text: str) -> str:
    return argv_floor_ssh_assign._resolve_line_assignments(text)


def _line_text(length: int, uses: int, extra: str = "") -> str:
    return f"a={'x' * length}{extra}; echo " + " ".join(["$a"] * uses)


class TestTheGateRefusesPastTheBudget:
    def test_the_budget_is_the_command_ceiling(self):
        assert call_views.SUBSTITUTION_BUDGET_CHARS == MAX_SCANNABLE_COMMAND_CHARS

    def test_a_value_used_past_the_budget_is_refused_with_its_own_note(self):
        verdict = is_denied(_issue_command(500, 125))
        assert verdict is not None and _REFUSAL in verdict and _NOTE in verdict

    def test_the_refusal_needs_no_rule_on(self):
        verdict = is_denied(_issue_command(500, 125), denied_regexes=[])
        assert verdict is not None and _REFUSAL in verdict

    def test_no_session_override_waives_it(self):
        command = _issue_command(500, 125)
        key = deny_waiver.deny_reason_key(is_denied(command) or "")
        assert key == _REFUSAL and deny_waiver.deny_key_is_self_guard(key)
        assert deny_waiver.deny_reason_key(is_denied(command, waived=frozenset({key})) or "") == key

    def test_the_refusal_audits_the_command_as_submitted(self, monkeypatch):
        seen: "list[tuple[str, str]]" = []
        monkeypatch.setattr(
            deny_gate, "_emit_deny_event", lambda _, pattern, seg, **__: seen.append((pattern, seg))
        )
        command = _issue_command(500, 125)
        assert is_denied(command) is not None
        assert seen == [(_REFUSAL, command)]

    def test_under_the_budget_a_command_keeps_its_answer(self):
        assert is_denied(_issue_command(100, 20)) is None
        verdict = is_denied("a=s; " + "${a}sh localhost " + " ".join(["${a}"] * 20))
        assert verdict is not None and _REFUSAL not in verdict


class TestTheLineResolverStopsAtTheBudget:
    def test_up_to_the_budget_every_use_is_put_in(self):
        # Ten uses of a 2,050-character value add 2,048 characters each: the budget exactly.
        out, spent = _in_one_call(lambda: _line(_line_text(2050, 10)))
        assert "$a" not in out and not spent

    def test_one_character_past_it_the_use_stays_as_written(self):
        text = _line_text(2050, 10) + "; b=xyz; echo $b"
        out, spent = _in_one_call(lambda: _line(text))
        assert spent and out.endswith("echo $b")

    def test_a_text_read_again_is_counted_once(self):
        text = _line_text(1500, 10)  # about 15,000 characters added
        (first, second), spent = _in_one_call(lambda: (_line(text), _line(text)))
        assert first == second and "$a" not in first and not spent
        _, spent = _in_one_call(lambda: (_line(text), _line(text.replace("echo", "ls"))))
        assert spent

    def test_the_typed_reading_puts_in_only_an_empty_value(self):
        # 13 uses of 1,500 characters fit the budget once, in the lowered reading. The
        # git/tar floor's typed reading puts in no value but an empty one, so it leaves
        # these uses as typed and adds nothing to the budget.
        text = "S=" + "a" * 1500 + "; ECHO " + " ".join(["$S"] * 13)
        lowered = text.lower()
        typed, spent = _in_one_call(
            lambda: (
                _line(lowered),
                argv_floor_ssh_assign._resolve_line_assignments(lowered, None, text),
            )[1]
        )
        assert typed == text and not spent

    # An empty value is put in at a use spelt as the one assignment of its name; a
    # second assignment of the name, in any case, or another spelling of the use reads
    # the typed line on its own, ``$S`` as written, as on main.
    @pytest.mark.parametrize(
        ("text", "typed"),
        [
            ('S=""; ECHO $S ${S}', 'S=""; ECHO  '),
            ('S=""; ECHO $S; (S="")', 'S=""; ECHO $S; (S="")'),
            ("S=; s=; ECHO $S", "S=; s=; ECHO $S"),
            ("S=''; ECHO $s", "S=''; ECHO $s"),
        ],
    )
    def test_an_empty_value_is_put_in_only_where_the_name_is_assigned_once(self, text, typed):
        assert argv_floor_ssh_assign._resolve_line_assignments(text.lower(), None, text) == typed

    # ``$(ECHO b)`` is spliced only lowered, and a capital sigma lowers by what follows
    # it, which the collapsed ``$()`` changes: the lowered reading is not the typed one's
    # input, so the typed line is read on its own, ``$S`` as written, as on main, even
    # where its value is the empty one the typed reading would otherwise put in.
    @pytest.mark.parametrize("value", ["", "a" * 1500])
    @pytest.mark.parametrize("middle", ["$(ECHO b)", "A\u03a3$()B"])
    def test_a_typed_line_that_splices_apart_is_read_on_its_own(self, middle, value):
        from kiro_crew.security import argv_floor_ssh

        text = "S=" + value + "; echo " + middle + " " + " ".join(["$S"] * 14)
        typed, spent = _in_one_call(
            lambda: argv_floor_ssh._ssh_floor_unmasked_text(text, typed=True)
        )
        assert typed == text.replace("$()", "") and not spent

    def test_a_typed_reading_that_does_not_pair_is_the_line_on_its_own(self):
        # ``s`` is assigned twice, to ``B`` as typed: the typed reading is the
        # line's own, 1,500 characters at each of 14 uses, charged as on main.
        text = "s=" + "a" * 1500 + "; s=B; echo " + " ".join(["$s"] * 14)
        typed, spent = _in_one_call(
            lambda: argv_floor_ssh_assign._resolve_line_assignments(text.lower(), None, text)
        )
        assert typed == _in_one_call(lambda: _line(text))[0]
        assert spent


#: One token list per place the token-level resolver puts a value in, each past the budget.
_TOKEN_SITES = {
    "use": ["A=" + _VALUE, ";", "echo", *["$A"] * 30],
    "braced use": ["A=" + _VALUE, ";", "echo", *["${A}"] * 30],
    "transform": ["A=" + _VALUE, ";", "echo", *["${A^^}"] * 30],
    "indirect use": ["A=" + _VALUE, "B=A", ";", "echo", *["${!B}"] * 30],
    "assignment value": ["A=" + _VALUE, *(f"X{i}=${{A}}" for i in range(30)), ";", "echo", "$X29"],
    "append": ["A=" + _VALUE, *["X+=$A"] * 30, ";", "echo", "$X"],
}


class TestTheTokenResolverStopsAtTheBudget:
    @pytest.mark.parametrize("tokens", list(_TOKEN_SITES.values()), ids=list(_TOKEN_SITES))
    def test_each_place_a_value_is_put_in_is_charged(self, tokens):
        out, spent = _in_one_call(lambda: shell_normalizer._resolve_local_assignments(tokens))
        assert spent
        assert sum(map(len, out)) <= sum(map(len, tokens)) + _BUDGET + len(_VALUE)

    def test_an_assignments_value_is_charged_before_it_is_built(self):
        tokens = ["A=" + "a" * 64, *["A=$A$A"] * 16, ";", "echo", "$A"]
        out, spent = _in_one_call(lambda: shell_normalizer._resolve_local_assignments(tokens))
        assert spent
        assert sum(map(len, out)) <= sum(map(len, tokens)) + _BUDGET

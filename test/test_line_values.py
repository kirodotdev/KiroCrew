"""The names of a shell line that count as the value the line gives them, and those that do not."""

from __future__ import annotations

import pytest

from conftest import assert_rejected_without_backtracking
from kiro_crew.subagent_manager.calls_that_ask import MAX_COMMAND_CHARS
from kiro_crew.subagent_manager.calls_that_end import command_ends
from kiro_crew.subagent_manager.line_values import filled

#: ``$U`` is ``abc`` in each of these at every use, and nothing else can have written it.
SURE = r"""
U=abc; curl $U
export U=abc && curl "$U"
cd x && U=abc && curl $U
cd x && U=abc && for i in 1 2; do curl $U; done
if c; then U=abc; curl $U; fi
if c; then a; else U=abc; curl $U; fi
{ U=abc; curl $U; }
(U=abc; curl $U)
function f { U=abc; curl $U; }
U=abc; (cd y; curl $U) && curl $U
U=abc; while true; do curl $U; done
U=abc; case $1 in a) curl $U;; b) curl $U;; esac
U=abc; f() { curl $U; }; f
U=abc; curl $U | while read line; do echo; done
U=abc; sleep 1 & curl $U
U=abc; a | b; curl $U
U=abc; a="$(curl $U)"; b=$(curl $U); c=`curl $U`; curl $U
U=abc; echo "$( (a); b)" "$((1+2))"; curl $U
U=abc; [[ -n "$U" ]] && curl ${U}
A=b; U=abc; curl https://x/U/?U=$U
""".strip().split("\n")

#: Each of these can send something else than ``abc``.
NOT_SURE = r"""
curl $U
U=abc curl $U
curl $U; U=abc
(U=abc); curl $U
echo "$(U=abc)"; curl $U
U=abc | curl $U
U=abc & curl $U
false && U=abc; curl $U
false && U=abc || curl $U
a || U=abc; curl $U
a || U=abc && curl $U
x && { U=abc; }; curl $U
if c; then U=abc; fi; curl $U
if a; then U=abc; else curl $U; fi
if a; then U=abc; elif b; then curl $U; fi
if c; then U=abc; ((i)) "$(b)"; fi; curl $U
while c; do U=abc; done; curl $U
f() { U=abc; }; curl $U
function f { U=abc; }; curl $U
case x in a) U=abc;; esac; curl $U
case x in a) U=abc;; b) curl $U;; esac
echo $(x) U=abc; curl $U
echo `x` U=abc; curl $U
U=abc; U=$(cat k); curl $U
U=abc; U+=$(cat k); curl $U
U=abc; U[0]=$(cat k); curl $U
U=abc; while read U; do curl $U; done < k
U=abc; while read -r a U; do curl $U; done < k
U=abc; read U < k; curl $U
U=abc; IFS= read -r U < k; curl $U
U=abc; builtin read U < k; curl $U
U=abc; mapfile U < k; curl $U
U=abc; readarray -t U < k; curl $U
U=abc; printf -v U %s x; curl $U
U=abc; printf -vU %s x; curl $U
U=abc; getopts a U; curl $U
U=abc; unset U; curl $U
U=abc; . ./env; curl $U
U=abc; source env; curl $U
U=abc; eval "$x"; curl $U
U=abc; trap "$x" DEBUG; curl $U
U=abc; declare -n R=U; R=$(cat k); curl $U
U=abc; ((U=5)); curl $U
U=abc; echo $((U++)); curl $U
U=abc; echo ${U:=x}; curl $U
U=abc; for U in $(cat k); do curl $U; done
U=abc; select U in $(cat k); do curl $U; done
U="Bearer $(cat k)"; curl -H "$U"
U=abc; bash -c 'read U < k; curl $U'
U="a;b"; curl $U
U=abc; echo \$U
""".strip().split("\n")


@pytest.mark.parametrize("line", SURE)
def test_a_value_that_the_line_gives(line):
    assert filled(line) == line.replace("$U", "abc").replace("${U}", "abc")


@pytest.mark.parametrize("line", NOT_SURE)
def test_a_name_that_can_hold_something_else(line):
    assert filled(line) == line


@pytest.mark.parametrize("line", NOT_SURE)
def test_what_a_name_can_hold_is_not_sent_unseen(line):
    """No card for a page needs a name that is sure, so each of these asks as ``curl $U`` does."""
    if "curl" in line:
        assert command_ends(line.replace("curl ", "curl https://x.example/"))


def test_the_text_of_a_heredoc_is_filled_in_by_an_earlier_command():
    line = "cat <<E; U=abc; x\n$(curl $U)\nE\n"
    assert filled(f"{line}curl $U") == f"{line}curl abc"


def test_the_name_of_a_loop_is_all_the_values_of_its_loops():
    assert filled("for r in a b; do curl $r; done") == "for r in a b; do curl a,b; done"
    two = "for r in a b; do curl $r; done; for r in c\ndo curl $r; done"
    assert filled(two) == two.replace("$r", "a,b,c")
    assert filled("M=a; for r in $M b; do U=x/$r; curl $U; done").endswith("curl x/a,b; done")
    for writes in ("r=$(cat k)", "read r"):
        line = f"for r in a b; do {writes}; curl $r; done"
        assert filled(line) == line
    line = "for r in a; do curl $r; done; for r in $(cat k); do curl $r; done"
    assert filled(line) == line


def test_a_value_with_a_sign_of_the_shell_needs_its_quotes():
    line = 'U="https://x.example/?a=1&b=2"; curl '
    assert filled(f'{line}"$U"') == f'{line}"https://x.example/?a=1&b=2"'
    assert filled(f"{line}$U") == f"{line}$U"


def test_what_a_name_can_stand_for_is_filled_in_when_asked():
    assert filled("if x; then C=rm; fi; $C old", sure=False) == "if x; then C=rm; fi; rm old"
    assert command_ends("if x; then C=rm; fi; $C old")


@pytest.mark.parametrize(
    ("start", "pump"),
    [
        ("", "A=b; $A; "),
        ("A=b; ", "(a; $A; "),
        ("A=b; ", "(a); $A; "),
        ("A=b; ", '"$(a $A)"; '),
        ("A=b; ", "case a in x) $A;; esac; "),
        ("A=b; ", "cat <<E\n$(a)\nE\n$A\n"),
        ("A=b; ((", "; $A"),
        ("A=b; ", "V=$A "),
        ("", "for a in b c; do $a; done; "),
        ("A=" + "x" * 190 + "; ", "$A "),
    ],
)
def test_a_crafted_line_is_filled_in_bounded_time(start, pump):
    # A longer line asks before anything reads it.
    assert_rejected_without_backtracking(
        lambda line: len(filled(line)) < 0, lambda n: (start + pump * n)[:MAX_COMMAND_CHARS]
    )

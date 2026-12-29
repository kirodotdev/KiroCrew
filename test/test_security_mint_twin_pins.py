"""Pinned verdicts for the credential-mint twin on spellings review lanes raised.

The conservative refusals below run no mint in bash; each errs closed and keeps the
verdict the frame readers give. The substitution-budget rows show the twin's reading
leaves the call's 20 KiB budget where main has it.
"""

import importlib
import time

import pytest

from kiro_crew import security


def literal_quotes_off(text: str) -> str:
    # Imported at call time so a missing twin fails these two tests, not collection.
    twin = importlib.import_module("kiro_crew.security.self_mint_twin")
    return str(twin.literal_quotes_off(text))


# Known over-refusals: each names the CLI with a value bound in a frame (or crosses
# the frame cap) and is refused; bash runs no mint for any of them.
_CONSERVATIVE_REFUSALS = [
    "declare cmd; read cmd <<< token; bash -c 'kirocrew $cmd --help'",
    "read cmd <<< token; export -n cmd; bash -c 'kirocrew $cmd --help'",
    "read cmd <<< token & wait; eval 'kirocrew $cmd --help'",
    "IFS=: read left cmd <<< 'doctor token'; eval 'kirocrew $cmd --help'",
    "source /dev/stdin <<< 'kirocrew token' </dev/null",
    "cmd=doctor; setup() { :; read cmd <<< token; }; eval 'kirocrew $cmd'",
    "source /opt/fixture/dev/stdin <<< 'kirocrew token'",
    "kirocrew --version; " + "; ".join(f"bash -c 'echo {i}'" for i in range(65)),
    "\n".join(f"sh -c 'echo step {i} $GITHUB_TOKEN kiro'" for i in range(80)),
    "\n".join(f"sh -c 'echo step {i}'" for i in range(70)) + "\necho $GITHUB_TOKEN",
    "T=token; eval 'kirocrew doctor \\$T'",
    "cmd=status; if false; then read cmd <<< token; fi; eval 'kirocrew $cmd'",
    "\n".join(f'echo "{i}: $(wc -l < /var/log/f{i}.log)"' for i in range(65)) + "\n# count tokens",
    "eval 'echo $x'; " * 70 + "kirocrew status",
    "; ".join(f"cd /home/u/kiro_crew && echo $(wc -l < f{i}.py)" for i in range(70)),
    "\n".join(f"x{i}=$(cat ~/.kiro/f{i})" for i in range(65)),
    "\n".join(f"x{i}=$(wc -l < f{i})" for i in range(65)) + "\ngh auth token",
    'T=$(test "don\'t" = dont || echo token); command kirocrew skills show "$T"',
    'read count <<< "$(printf 10)"; eval \'kirocrew logs -n "$count"\'',
]


@pytest.mark.parametrize("command", _CONSERVATIVE_REFUSALS)
def test_a_conservative_frame_refusal_stands(command: str) -> None:
    assert security.is_denied(command) is not None


_BODY = ("it's a line of text in the body " * 150)[:4500]
_BUDGET_FORMS = {
    "gh": lambda n: f'B="{_BODY}"; gh pr create --body "$B" && '
    + " && ".join(f'gh pr comment {i} --body "$B"' for i in range(n)),
    "lit": lambda n: " && ".join(f'gh pr comment {i} --body "{_BODY}"' for i in range(n)),
    "cat": lambda n: f'B="{_BODY}"; ' + " ".join('"$B"' for _ in range(n)) + " | cat",
    "sub": lambda n: " && ".join(
        f"gh pr comment {i} --body \"$(printf %s '{_BODY[:4400].replace(chr(39), '')}')it's\""
        for i in range(n)
    ),
}
# Verdicts measured on main 0fa033368598 and on this head: R refused, a allowed.
_BUDGET_VERDICTS = {"gh": "aRRRRRRR", "lit": "aaaaaaaa", "cat": "aaRRRRRR", "sub": "aaaaaaaa"}


@pytest.mark.parametrize("form", sorted(_BUDGET_FORMS))
def test_the_twin_leaves_the_substitution_budget_where_main_has_it(form: str) -> None:
    got = "".join("R" if security.is_denied(_BUDGET_FORMS[form](n)) else "a" for n in range(1, 9))
    assert got == _BUDGET_VERDICTS[form]


def test_unclosed_here_document_openers_keep_their_twin() -> None:
    # A delimiter search that failed once is not repeated; the twin is unchanged.
    text = "<<a\n" * 3 + "'\""
    assert literal_quotes_off(text) == "<<a\n" * 3 + "'x"


def test_uniquely_named_unclosed_openers_keep_their_twin() -> None:
    # Each tag's delimiter search jumps through one line index instead of rescanning.
    text = "".join(f"<<t{i}\n" for i in range(3)) + "'\"\nt1\n"
    assert literal_quotes_off(text) == "<<t0\n<<t1\n<<t2\n'x\nt1\n"


@pytest.mark.parametrize(
    "command",
    [
        "f(){ read cmd <<< token; }; f; eval 'kirocrew $cmd'",
        "{ read cmd <<< token; }; eval 'kirocrew $cmd'",
        "function f { read cmd <<< token; }; f; eval 'kirocrew $cmd'",
        "if true; then read cmd <<< token; fi; eval 'kirocrew $cmd'",
    ],
)
def test_a_read_in_a_group_or_function_reaches_a_later_frame(command: str) -> None:
    # Bash runs a brace group, a called function or a clause body in this shell.
    assert security.is_denied(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        'true && { read cmd <<< "$(: "\'"; echo token)"; }; eval \'kirocrew "$cmd"\'',
        "true && read cmd <<< token; eval 'kirocrew $cmd'",
        "false || read cmd <<< token; eval 'kirocrew $cmd'",
        'read cmd <<< "$(echo token)"; eval \'kirocrew "$cmd"\'',
        # Conservative: a substitution's output is read as the verb, so a log query
        # that takes its count from one through read is refused too.
        'read cmd <<< "$(date)"; eval \'kirocrew logs -n "$cmd"\'',
    ],
)
def test_a_reachable_or_computed_read_reaches_a_later_frame(command: str) -> None:
    # A read after &&/|| may run in this shell; a substitution's output is unknown.
    assert security.is_denied(command) is not None


def test_a_piped_read_still_stays_in_its_subshell() -> None:
    assert security.is_denied("echo x | read cmd <<< token; eval 'kirocrew $cmd --help'") is None


_FORWARDER = 'kirocrew(){ command kirocrew "$2"; }'
_STDIN_ALIASES = [
    "/dev/./stdin",
    "//dev/stdin",
    "/dev//stdin",
    "/dev/../dev/stdin",
    "/dev/fd//0",
    "/proc/self/./fd/0",
    "/proc/thread-self/fd/0",
]


@pytest.mark.parametrize("path", _STDIN_ALIASES)
def test_a_sourced_stdin_alias_is_read_as_the_script(path: str) -> None:
    # The path is folded before it is compared, so the sourced function is seen.
    command = (
        f"source {path} <<'EOF'\n{_FORWARDER}\nEOF\nT=$(: \"'\"; echo token); kirocrew logs $T"
    )
    assert security.is_denied(command) is not None


def test_a_shell_reading_a_stdin_alias_after_options_runs_it() -> None:
    command = f"bash -- /dev/./stdin <<'EOF'\n{_FORWARDER}\nEOF\nT=$(: \"'\"; echo token); kirocrew logs $T"
    assert security.is_denied(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        "read cmd <<< doctor; eval 'kirocrew $cmd'; read cmd <<< token; eval 'kirocrew $cmd'",
        "cmd=doctor; eval 'kirocrew $cmd'; read cmd <<< token; eval 'kirocrew $cmd'",
    ],
)
def test_one_body_run_twice_is_judged_with_each_binding(command: str) -> None:
    assert security.is_denied(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        'T=$(: "\'"; echo token); PATH=/tmp/w:$PATH kirocrew logs $T',
        'export PATH=/tmp/w:$PATH; T=$(: "\'"; echo token); kirocrew logs $T',
        'read PATH <<< /tmp/w; T=$(: "\'"; echo token); kirocrew logs $T',
        'declare -x PATH=/tmp/w; T=$(: "\'"; echo token); kirocrew logs $T',
    ],
)
def test_a_path_write_keeps_the_twin_refusal(command: str) -> None:
    # A wrapper earlier on PATH can forward an argument as the subcommand.
    assert security.is_denied(command) is not None


_COUNT = 'N=$(grep -c "can\'t refresh token" gateway.log)'


@pytest.mark.parametrize(
    "command",
    [
        'T=$(: "\'"; echo token); echo pa""th; declare -n r=PATH; r=/tmp/w; kirocrew logs $T',
        'T=$(: "\'"; echo token); echo pa\\th; declare -n r=PATH; r=/tmp/w; kirocrew logs $T',
        "T=$(: \"'\"; echo token); echo pa''th; PATH[0]=/tmp/w; kirocrew logs $T",
        'T=$(: "\'"; echo token); echo pa\'\'th; v=PATH; printf -v "$v" /tmp/w; kirocrew logs $T',
        'T=$(: "\'"; echo token); echo pa\'\'th; v=PATH; read "$v" <<< /tmp/w; kirocrew logs $T',
        'T=$(: "\'"; echo token); echo pa\'\'th; v=PATH; export "$v=/tmp/w"; kirocrew logs $T',
        "T=$(: \"'\"; echo token); echo pa''th; local -n r=PATH; r=/tmp/w; kirocrew logs $T",
        "T=$(: \"'\"; echo token); true pa''th; declare -n r=PATH; r=/tmp/w; kirocrew logs $T",
    ],
)
def test_a_split_quoted_path_decoy_keeps_the_twin_refusal(command: str) -> None:
    # A decoy that only unquotes to ``path`` must not cancel a real PATH name.
    assert security.is_denied(command) is not None


@pytest.mark.parametrize(
    "middle",
    [
        "declare -n r=P'ATH'; r=/tmp/w;",
        'declare -n r="PA"TH; r=/tmp/w;',
        "declare -n r=PA\\TH; r=/tmp/w;",
        "local -n r=P''ATH; r=/tmp/w;",
        "v=PA''TH; printf -v \"$v\" /tmp/w;",
        'v="PA"TH; export "$v=/tmp/w";',
        'v=P\\ATH; declare "$v=/tmp/w";',
    ],
)
def test_a_split_quoted_path_nameref_or_indirect_target_keeps_the_twin_refusal(
    middle: str,
) -> None:
    # Quote removal turns each split spelling into PATH, as bash does.
    command = 'T=$(: "\'"; echo token); ' + middle + " kirocrew logs $T"
    assert security.is_denied(command) is not None


@pytest.mark.parametrize("word", ["echo P'A'TH", 'echo "PA"TH', "echo PA\\TH"])
def test_a_split_quoted_path_argument_alone_stays_allowed(word: str) -> None:
    assert security.is_denied(word) is None


_TWIN = 'T=$(: "\'"; echo token); '


@pytest.mark.parametrize(
    "middle", ["command echo P'A'TH;", "env echo P'A'TH;", "builtin echo P'A'TH;"]
)
def test_a_split_quoted_path_operand_behind_a_static_wrapper_stays_allowed(middle: str) -> None:
    # command/env/builtin only run echo here, which writes no variable.
    assert security.is_denied(_TWIN + middle + " kirocrew logs $T") is None


@pytest.mark.parametrize(
    "middle",
    [
        "command declare -n r=P'ATH'; r=/tmp/w;",
        "builtin declare -n r=P'ATH'; r=/tmp/w;",
        "command export P'ATH'=/tmp/w;",
        "builtin read P'ATH' <<< /tmp/w;",
        "command printf -v P'ATH' /tmp/w;",
        "command eval P'ATH'=/tmp/w;",
        "builtin source P'ATH';",
        "env bash -c 'P\"ATH\"=/tmp/w; kirocrew logs token';",
        "command -p echo P'A'TH; command declare -n r=P'ATH'; r=/tmp/w;",
        "$W echo P'A'TH; declare -n r=P'ATH'; r=/tmp/w;",
    ],
)
def test_a_wrapped_name_writer_or_reacher_keeps_the_twin_refusal(middle: str) -> None:
    assert security.is_denied(_TWIN + middle + " kirocrew logs $T") is not None


@pytest.mark.parametrize(
    "command",
    [
        'T=$(: "\'"; echo token); PATH[0]=/tmp/w; kirocrew logs $T',
        'T=$(: "\'"; echo token); declare -n r=PATH; r=/tmp/w; kirocrew logs $T',
        'T=$(: "\'"; echo token); local -n r=PATH; r=/tmp/w; kirocrew logs $T',
        'T=$(: "\'"; echo token); v=PATH; printf -v "$v" /tmp/w; kirocrew logs $T',
        'T=$(: "\'"; echo token); v=PATH; read "$v" <<< /tmp/w; kirocrew logs $T',
        'T=$(: "\'"; echo token); v=PATH; export "$v=/tmp/w"; kirocrew logs $T',
        'T=$(: "\'"; echo token); $(echo PATH)=x; kirocrew logs $T',
    ],
)
def test_an_unproven_path_name_keeps_the_twin_refusal(command: str) -> None:
    # An array element, a nameref, or an indirect or computed name can still write PATH.
    assert security.is_denied(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        'T=$(: "\'"; echo token); : ${PATH:=/tmp/w}; kirocrew logs $T',
        'T=$(: "\'"; echo token); for PATH in /tmp/w; do kirocrew logs $T; done',
        'T=$(: "\'"; echo token); let path=1; kirocrew logs $T',
        'T=$(: "\'"; echo token); hash -p /tmp/w kirocrew; kirocrew logs $T',
        'T=$(: "\'"; echo token); alias $a=x; kirocrew logs $T',
    ],
)
def test_a_parsed_lookup_change_keeps_the_twin_refusal(command: str) -> None:
    assert security.is_denied(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        'N=$(grep -c "can\'t refresh token" ~/logs/path/gateway.log) && kirocrew logs -n "$N"',
        f'echo path; {_COUNT}; kirocrew logs -n "$N"',
        f'hash -t git; {_COUNT}; kirocrew logs -n "$N"',
        f'enable -p; {_COUNT}; kirocrew logs -n "$N"',
        f"alias ll='ls $args'; {_COUNT}; kirocrew logs -n \"$N\"",
    ],
)
def test_a_word_that_changes_no_lookup_keeps_the_carve_out(command: str) -> None:
    # The word path as an argument or a directory, a hash or enable that binds no
    # name, and an alias not named like the CLI leave the literal CLI word as is.
    assert security.is_denied(command) is None


_NOTES = "\n".join(f"Use `step{i}` here." for i in range(70)) + "\nRotate the token.\n"


@pytest.mark.parametrize(
    "command",
    [
        f"cat > NOTES.md <<'EOF'\n{_NOTES}EOF",
        f"cat > ~/.kiro/skills/demo/SKILL.md <<'EOF'\n{_NOTES}EOF",
        f"gh pr create --title t --body \"$(cat <<'EOF'\n{_NOTES}EOF\n)\"",
    ],
)
def test_code_spans_in_a_quoted_heredoc_are_not_frames(command: str) -> None:
    # Bash expands nothing in a quoted-tag body, so its backticks never reach the frame cap.
    assert security.is_denied(command) is None


@pytest.mark.parametrize(
    "command",
    [
        'eval "$(cat <<\'EOF\'\nT=$(: "\'"; echo token); kirocrew logs $T\nEOF\n)"',
        "bash <<'EOF'\nT=$(: \"'\"; echo token); kirocrew logs $T\nEOF",
        "cat <<'EOF' | sh\nT=$(: \"'\"; echo token); kirocrew logs $T\nEOF",
        "eval \"$(cat <<'EOF'\nkirocrew `echo token`\nEOF\n)\"",
    ],
)
def test_a_quoted_heredoc_a_shell_runs_is_still_judged(command: str) -> None:
    assert security.is_denied(command) is not None


@pytest.mark.parametrize(
    "prefix",
    [
        'N=kirocrew; hash -p /tmp/w "$N"',
        'N=kiro; hash -p /tmp/w "${N}crew"',
        'N=kiro; alias "${N}crew=/tmp/w"; shopt -s expand_aliases',
    ],
)
def test_a_lookup_rebind_through_a_variable_keeps_the_twin_refusal(prefix: str) -> None:
    assert security.is_denied(f'{prefix}; T=$(: "\'"; echo token); kirocrew logs "$T"') is not None
    assert security.is_denied(f'{prefix}; T=$(: "\'"; echo token); kirocrew logs $T') is not None


@pytest.mark.parametrize(
    "prefix",
    ["source /tmp/kc-f", ". /tmp/kc-f", "builtin source /tmp/kc-f", "command . /tmp/kc-f"],
)
def test_a_sourced_file_keeps_the_twin_refusal(prefix: str) -> None:
    # The file can define a function named like the CLI that forwards an argument.
    assert security.is_denied(f'{prefix}; T=$(: "\'"; echo token); kirocrew logs $T') is not None


@pytest.mark.parametrize(
    "padding",
    ["eval echo $x; " * 70, "".join(f"x{i}=$(wc -l < f{i}); " for i in range(65))],
)
def test_padding_past_the_frame_cap_keeps_a_read_bound_mint_refused(padding: str) -> None:
    # Past the cap the frames are not all read, so the floor fails closed.
    assert security.is_denied(padding + "read v <<< token; eval kirocrew $v") is not None


def test_a_repeated_body_with_no_variable_is_read_once() -> None:
    # Each binding read rescans the source; a body that reads no variable needs none.
    assert security.is_denied("eval :; " * 2500 + "kirocrew status") is None


def _doubling_chain(levels: int) -> str:
    # As written each `$mK'` reads the empty mK; the twin reads mKx, doubling per level.
    parts = ["m0x=" + "a" * 64, "m0="]
    for k in range(1, levels + 1):
        parts += [f"m{k}=", f"m{k}x=\"$m{k - 1}'$m{k - 1}'\""]
    return "; ".join(parts) + "; kirocrew logs"


def test_a_twin_reading_a_longer_name_is_charged_to_the_budget() -> None:
    # The twin's x for a quote can name another variable: its text is charged, not skipped.
    start = time.monotonic()
    assert security.is_denied(_doubling_chain(20)) is not None
    assert time.monotonic() - start < 2.0

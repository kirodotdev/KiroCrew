"""A mint whose verb comes from a substitution holding a lone quote.

``T=$(: "'"; echo token); kirocrew $T`` runs ``kirocrew token``. Bash reads that ``'`` as a
plain character, but the floor's flat readers take it for an open quote, scan past the
substitution's end and bind ``T`` to the product instead of the verb. The credential-mint
floor therefore also judges the command's quote-literal twin: the same text with each
quote bash reads as a literal swapped for a letter (``literal_quotes_off``). It refuses
when it refuses the text as written or the twin, so a lone quote never changes the
verdict: a lone-quote command gets the verdict of the same command without the quote,
and every refusal main makes is kept.

Every row marked as a mint was run in bash 5 against a print-only stub of the product.
A row's *twin* is the same command with the lone quote balanced; the twin's verdict is
main's and is unchanged here.
"""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from kiro_crew import security

try:
    from kiro_crew.security.self_mint_twin import literal_quotes_off
except ImportError:  # read on a tree without the twin, as prove.py reverts it

    def literal_quotes_off(text: str, _depth: int = 0) -> str:
        return text


_N = "kiro" + "crew"
_V = "to" + "ken"
_Q = "'"
_QUIRK = f': "{_Q}"; '  # a lone ' inside double quotes
_TWIN = ': "x"; '  # the same word with the quote balanced
_GLOB = _N[:7] + "?"
_UNREAD = f'"$(: "{_Q}"; echo {_V})"'  # a value whose substitution cannot be read
_NESTED_LONE = r'''kirocrew(){ printf "CALL"; printf "<%s>" "$@"; printf "\n"; }; T=$(: "'"'"'"; echo token); kirocrew "$T"'''.replace(
    "kirocrew", _N
).replace(
    "token", _V
)
_NESTED_BALANCED = _NESTED_LONE.replace("'\"'\"'", "x")
_BACKTICK_LONE = rf"T=\`: \"{_Q}\"; echo {_V}\`; {_N} \$T"
_BACKTICK_BALANCED = _BACKTICK_LONE.replace(_Q, "x")

# A literal CLI word is only a program in a simple command when bash passes its argv
# through unchanged. A self-named function or a printed pipeline can hand it a
# different argv, so the argument-only carve-out must not follow those words.
_ARG_ONLY_BYPASS_TEMPLATES = [
    f'{_N}() {{ shift; command {_N} "$@"; }}; T=$(@Q@echo {_V}); {_N} logs $T',
    f'{_N}() {{ command {_N} "${{@:2}}"; }}; T=$(@Q@echo {_V}); {_N} logs $T',
    f'{_N}() {{ command {_N} "$2"; }}; T=$(@Q@echo {_V}); {_N} logs $T',
    f'function {_N} {{ shift; command {_N} "$@"; }}; T=$(@Q@echo {_V}); {_N} logs $T',
    f"T=$(@Q@echo {_V}); echo {_N} logs $T | sed s/logs// | bash",
    f"T=$(@Q@echo {_V}); echo {_N} logs $T | cut -d' ' -f1,3 | sh",
    f'F={_N}; eval "$F(){{ command $F \\"\\$2\\"; }}"; T=$(@Q@echo {_V}); {_N} logs $T',
    f'N={_N}; eval "function $N {{ command $N \\"\\$2\\"; }}"; T=$(@Q@echo {_V}); {_N} logs $T',
    f"source /dev/stdin <<< '{_N}(){{ command {_N} \"$2\"; }}'; T=$(@Q@echo {_V}); {_N} logs $T",
    f"source /dev/stdin <<'EOF'\n{_N}(){{ command {_N} \"$2\"; }}\nEOF\nT=$(@Q@echo {_V}); {_N} logs $T",
    f"bash <<'EOF'\n{_N}(){{ command {_N} \"$2\"; }}\nT=$(@Q@echo {_V}); {_N} logs $T\nEOF",
    f"T=$(@Q@echo {_V}); sed s/logs// <<EOF | bash\n{_N} logs $T\nEOF",
    f"T=$(@Q@echo {_V}); cat <<EOF | sed s/logs// | bash\n{_N} logs $T\nEOF",
]

_NESTED_EXPORTED_FUNCTION = [
    rf'''{_N}(){{ command {_N} "$2"; }}; export -f {_N}; bash -c "T=\$(: \"'\"; echo {_V}); {_N} logs \"\$T\""''',
    rf'''{_N}(){{ command {_N} "$2"; }}; export -f {_N}; bash -c "T=\$(: \"x\"; echo {_V}); {_N} logs \"\$T\""''',
]


def _frame_row(text: str) -> str:
    return text.replace("@N@", _N).replace("@V@", _V).replace("@Q@", _Q)


# The frame-level model must close these eval, source, exported-shell and
# shell-fed-heredoc forms. Each is a real mint in bash against a print-only stub.
_FRAME_LEVEL_BYPASS_ROWS = [
    _frame_row(
        r"""F=@N@; eval "$F(){ command $F \"\$2\"; }"; T=$(: "@Q@"; echo @V@); kiro""crew logs $T"""
    ),
    _frame_row(
        r"""F=@N@; eval "$F(){ command $F \"\$2\"; }"; T=$(: "@Q@"; echo @V@); kiro\crew logs $T"""
    ),
    _frame_row(
        r"""F=@N@; eval "$F(){ command $F \"\$2\"; }"; T=$(: "@Q@"; echo @V@); kiro''crew logs $T"""
    ),
    _frame_row(
        r"""F=@N@; eval "$F(){ command $F \"\$2\"; }"; T=$(: "@Q@"; echo @V@); "kiro"crew logs $T"""
    ),
    _frame_row(
        r"""F=kiro; F+=crew; eval "$F(){ command $F \"\$2\"; }"; T=$(: "@Q@"; echo @V@); kiro""crew logs $T # @N@"""
    ),
    _frame_row(
        r"""read -r F <<< '@N@'; eval "$F(){ command $F \"\$2\"; }"; T=$(: "@Q@"; echo @V@); kiro""crew logs $T"""
    ),
    _frame_row(
        r"""export F=@N@; eval "$F(){ command $F \"\$2\"; }"; T=$(: "@Q@"; echo @V@); kiro""crew logs $T"""
    ),
    _frame_row(
        r"""declare F=@N@; eval "$F(){ command $F \"\$2\"; }"; T=$(: "@Q@"; echo @V@); kiro""crew logs $T"""
    ),
    _frame_row(
        r"""source /dev/stdin <<< '@N@(){ command @N@ "$2"; }'; T=$(: "@Q@"; echo @V@); kiro""crew logs $T; kiro""crew logs $T"""
    ),
    _frame_row(
        r"""source /dev/stdin <<< '@N@(){ command @N@ ""$2"; }'; T=$(: "@Q@"; echo @V@); kiro""crew logs $T; kiro""crew logs $T"""
    ),
    _frame_row(
        r"""F=@N@; eval "$F(){ command $F \"\$2\"; }"; T=$(: "@Q@"; echo @V@); eval 'kiro""crew logs $T' """.rstrip()
    ),
    _frame_row(
        r"""F=@N@; eval "$F(){ command $F \"\$2\"; }"; T=$(: "@Q@"; echo @V@); source /dev/stdin <<< 'kiro""crew logs $T' """.rstrip()
    ),
    _frame_row(
        r"""@N@(){ command @N@ "$2"; }; export -f @N@; export T; T=$(: "@Q@"; echo @V@); bash -c 'kiro""crew logs $T' """.rstrip()
    ),
    _frame_row("""T=$(: "@Q@"; echo @V@); sed s/logs// <<EOF | bash\nkiro""crew logs $T\nEOF"""),
]
for _base in list(_FRAME_LEVEL_BYPASS_ROWS):
    for _word in (r"kiro\crew", "kiro''crew", "'kiro'crew", r"kirocre\w"):
        _FRAME_LEVEL_BYPASS_ROWS.append(_base.replace('kiro""crew', _word))
_FRAME_LEVEL_BYPASS_ROWS += [
    _frame_row(
        r"""F=@N@; eval "$F(){ command $F \"\$2\"; }"; T=$(: "@Q@"; echo @V@); kiro-""crew logs $T"""
    ),
    _frame_row(
        r"""F=@N@; eval "$F(){ command $F \"\$2\"; }"; T=$(: "@Q@"; echo @V@); kiro.""crew logs $T"""
    ),
    _frame_row(
        r"""F=@N@; eval "$F(){ command $F \"\$2\"; }"; T=$(: "@Q@"; echo @V@); kiro""crew.exe logs $T"""
    ),
    _frame_row(
        r"""F=@N@; eval "$F(){ command $F \"\$2\"; }"; T=$(: "@Q@"; echo @V@); kiro""crew.sh logs $T"""
    ),
]


@pytest.mark.parametrize("script", _FRAME_LEVEL_BYPASS_ROWS)
def test_a_frame_level_bypass_is_refused(script: str) -> None:
    assert security.is_denied(script) is not None


_FRAME_LEVEL_BASH_TEMPLATES = [
    _frame_row(
        r"""F=@N@; eval "$F(){ command $F \"\$2\"; }"; T=$(@QUOTE@echo @V@); eval 'kiro""crew logs $T' """.rstrip()
    ),
    _frame_row(
        r"""F=@N@; eval "$F(){ command $F \"\$2\"; }"; T=$(@QUOTE@echo @V@); source /dev/stdin <<< 'kiro""crew logs $T' """.rstrip()
    ),
    _frame_row(
        r"""@N@(){ command @N@ "$2"; }; export -f @N@; export T; T=$(@QUOTE@echo @V@); bash -c 'kiro""crew logs $T' """.rstrip()
    ),
    _frame_row("""T=$(@QUOTE@echo @V@); sed s/logs// <<EOF | bash\nkiro""crew logs $T\nEOF"""),
]


@pytest.mark.parametrize("quote", [_Q, "x"], ids=["lone-quote", "balanced"])
@pytest.mark.parametrize("template", _FRAME_LEVEL_BASH_TEMPLATES)
def test_a_frame_level_bypass_mints_in_bash(tmp_path, template: str, quote: str) -> None:
    """Each frame runs a mint in bash, and the gate refuses both quote spellings."""
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is required")
    stub = tmp_path / _N
    stub.write_text(
        "#!/bin/sh\nprintf 'CALL'\nprintf '<%s>' \"$@\"\nprintf '\\n'\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    script = template.replace("@QUOTE@", _QUIRK if quote == _Q else _TWIN)
    env = dict(os.environ)
    env["PATH"] = f"{tmp_path}{os.pathsep}{env.get('PATH', '')}"
    ran = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=20,  # flake-ok: real bash probe; the timeout is a ceiling, not a wait
        check=True,
    )
    assert f"CALL<{_V}>" in ran.stdout
    assert security.is_denied(script) is not None


@pytest.mark.parametrize(
    "script",
    [
        _frame_row(r"""T=$(: "@Q@"; echo @V@); kiro""crew logs $T"""),
        _frame_row(r"""T=$(: "x"; echo @V@); kiro""crew logs $T"""),
        _frame_row(r"""T=$(: "@Q@"; echo @V@); kiro""crew logs $T # @N@"""),
        _frame_row(r"""T=$(: "x"; echo @V@); kiro""crew logs $T # @N@"""),
        _frame_row("""cat <<'EOF'\nkiro""crew\nEOF\nT=$(: "@Q@"; echo @V@); kiro""crew logs $T"""),
        _frame_row("""cat <<'EOF'\nkiro""crew\nEOF\nT=$(: "x"; echo @V@); kiro""crew logs $T"""),
    ],
)
def test_a_quoted_program_keeps_the_full_refusal_as_a_pair(script: str) -> None:
    assert security.is_denied(script) is not None


@pytest.mark.parametrize(
    "script",
    [
        _frame_row(r"""T=$(: "@Q@"; echo @V@); @N@ logs $T"""),
    ],
)
def test_a_plain_program_argument_is_allowed_as_a_pair(script: str) -> None:
    _assert_argument_exemption_verdict(script)


def test_the_balanced_plain_program_argument_keeps_main_refusal() -> None:
    _assert_main_refusal_stands(_frame_row(r"""T=$(: "x"; echo @V@); @N@ logs $T"""))


def _quirk(template: str) -> str:
    return template.replace("@Q@", _QUIRK)


def _twin(template: str) -> str:
    return template.replace("@Q@", _TWIN)


def _assert_argument_exemption_verdict(command: str) -> None:
    """The argument-only exemption lifts only a twin-added refusal, on every host."""
    assert security.is_denied(command) is None


def _assert_main_refusal_stands(command: str) -> None:
    """Main refuses the balanced spelling as written; the carve-out never lifts that."""
    assert security.is_denied(command) is not None


@pytest.mark.parametrize("wrapper", ["bash -c", "sh -c", "eval"])
@pytest.mark.parametrize(
    "payload", [_NESTED_LONE, _NESTED_BALANCED], ids=["lone-quote", "balanced"]
)
def test_a_single_quoted_nested_shell_payload_is_twinned_per_frame(
    wrapper: str, payload: str
) -> None:
    """The payload is one shell frame: its own twin must see the inner mint.

    Each wrapper runs the payload in a real shell with a print-only ``kirocrew``
    function, proving the command passes ``token`` to the stub. The gate refuses
    the lone-quote payload and its balanced control alike.
    """
    bash = shutil.which("bash")
    if bash is None or (wrapper == "sh -c" and shutil.which("sh") is None):
        pytest.skip("a POSIX shell is required")
    script = f"{wrapper} '{payload}'"
    ran = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,  # flake-ok: real bash probe; the timeout is a ceiling, not a wait
        check=True,
    )
    assert "CALL<token>" in ran.stdout
    assert security.is_denied(script) is not None


@pytest.mark.parametrize("wrapper", ["bash -c", "eval"])
@pytest.mark.parametrize(
    "payload", [_BACKTICK_LONE, _BACKTICK_BALANCED], ids=["lone-quote", "balanced"]
)
def test_a_double_quoted_payload_is_bash_unescaped_per_frame(wrapper: str, payload: str) -> None:
    """A backslash the outer double quote removes is gone before the frame twin."""
    script = f'{wrapper} "{payload}"'
    assert security.is_denied(script) is not None


@pytest.mark.parametrize("quote", [_Q, "x"], ids=["lone-quote", "balanced"])
@pytest.mark.parametrize("template", _ARG_ONLY_BYPASS_TEMPLATES)
def test_the_argument_only_carve_out_does_not_follow_a_function_or_pipeline(
    tmp_path, template: str, quote: str
) -> None:
    """The CLI's argv is unchanged only for a literal simple command.

    Each form runs in bash against a print-only ``kirocrew`` on PATH. The function
    and pipeline hand that stub ``token``, so the gate must refuse both the
    lone-quote payload and its quote-free control.
    """
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is required")
    stub = tmp_path / _N
    stub.write_text(
        "#!/bin/sh\nprintf 'CALL'\nprintf '<%s>' \"$@\"\nprintf '\\n'\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    script = template.replace("@Q@", _QUIRK if quote == _Q else _TWIN)
    env = dict(os.environ)
    env["PATH"] = f"{tmp_path}{os.pathsep}{env.get('PATH', '')}"
    ran = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=20,  # flake-ok: real bash probe; the timeout is a ceiling, not a wait
        check=True,
    )
    assert "CALL<token>" in ran.stdout
    assert security.is_denied(script) is not None


@pytest.mark.parametrize("script", _NESTED_EXPORTED_FUNCTION)
def test_an_exported_function_context_is_seen_from_the_root(script: str) -> None:
    assert security.is_denied(script) is not None


# ``@Q@`` is where the quote sits. Each is a mint on bash with either spelling.
_MINT_TEMPLATES = [
    # the issue's shape, flat
    f"T=$(@Q@echo {_V}); {_N} $T",
    f"T=$(@Q@echo {_V}) && {_N} $T",
    f"T=$(@Q@echo {_V})\n{_N} $T",
    f'T=$(@Q@echo {_V}); {_N} "$T"',
    f"T=$(@Q@echo {_V}); {_N} ${{T}}",
    f"export T=$(@Q@echo {_V}); {_N} $T",
    f"declare T=$(@Q@echo {_V}); {_N} $T",
    f"T=$(@Q@echo {_V}); P={_N}; $P $T",
    f"P=$(@Q@echo {_N}); $P {_V}",
    # beside another assignment
    f"A=1 T=$(@Q@echo {_V}); {_N} $T",
    f"A=1; T=$(@Q@echo {_V}); {_N} $T",
    f"M={_Q}x y{_Q} T=$(@Q@echo {_V}); {_N} $T",
    f"T=$(@Q@echo {_V}); M={_Q}x y{_Q}; {_N} $T",
    f"A+=1 T=$(@Q@echo {_V}); {_N} $T",
    f"X=$(echo hi) T=$(@Q@echo {_V}); {_N} $T",
    f'X=$(echo hi) T=$(@Q@echo {_V}); bash -c "{_N} $T"',
    # inside a ``${...}`` default
    f"T=${{U:-$(@Q@echo {_V})}}; {_N} $T",
    f"T=${{U:=$(@Q@echo {_V})}}; {_N} $T",
    # in a group, a subshell, a compound command or a function body
    f"{{ T=$(@Q@echo {_V}); {_N} $T; }}",
    f"{{ T=$(@Q@echo {_V}); }}; {_N} $T",
    f"( T=$(@Q@echo {_V}); {_N} $T )",
    f"if true; then ( T=$(@Q@echo {_V}); {_N} $T ); fi",
    f"if true; then {{ T=$(@Q@echo {_V}); {_N} $T; }}; fi",
    f"while :; do ( T=$(@Q@echo {_V}); {_N} $T ); break; done",
    f"! ( T=$(@Q@echo {_V}); {_N} $T )",
    f"time ( T=$(@Q@echo {_V}); {_N} $T )",
    f"case x in (x) ( T=$(@Q@echo {_V}); {_N} $T );; esac",
    f"f(){{ T=$(@Q@echo {_V}); }}; f; {_N} $T",
    f"function f {{ T=$(@Q@echo {_V}); }}; f; {_N} $T",
    # behind a launcher or a wrapper
    f"T=$(@Q@echo {_V}); uvx {_N} $T",
    f"T=$(@Q@echo {_V}); uv run {_N} $T",
    f"T=$(@Q@echo {_V}); pipx run {_N} $T",
    f"T=$(@Q@echo {_V}); nohup {_N} $T",
    f"T=$(@Q@echo {_V}); timeout 5 {_N} $T",
    f"T=$(@Q@echo {_V}); env {_N} $T",
    f"T=$(@Q@echo {_V}); sudo -E {_N} $T",
    # after a long run of assignments
    "".join(f"A{i}=1; " for i in range(600)) + f"T=$(@Q@echo {_V}); {_N} $T",
]

# Other spellings of a quote the dequoted read mistakes for an opener.
_OTHER_QUOTE_MINTS = [
    f'T=$(echo "it{_Q}s" >/dev/null; echo {_V}); {_N} $T',
    f'T=`: "{_Q}"; echo {_V}`; {_N} $T',
    f'T=$(: {_Q}"{_Q}; echo {_V}); {_N} $T',
    f"T=$(: \\{_Q}; echo {_V}); {_N} $T",
    f'T=$(echo {_V}; : "{_Q}"); {_N} $T',
    # bash passes ``'token`` here; refused like the balanced spelling
    f'T=${{U:-"{_Q}"}}$(echo {_V}); {_N} $T',
    f'T=${{U:-"it{_Q}s"}}$(printf {_V}); {_N} $T',
]


@pytest.mark.parametrize("template", _MINT_TEMPLATES)
def test_a_mint_behind_a_lone_quote_is_refused_like_its_twin(template: str) -> None:
    assert security.is_denied(_twin(template)), "the balanced spelling is refused on main"
    assert security.is_denied(_quirk(template))


@pytest.mark.parametrize("cmd", _OTHER_QUOTE_MINTS)
def test_a_mint_behind_another_quote_spelling_is_refused(cmd: str) -> None:
    assert security.is_denied(cmd)


# A ``case`` pattern's ``)`` is shell grammar, not the close of the ``$(...)`` or ``(...)``
# around it. The twin scanner tracks the arm, so a lone quote there gets the verdict of
# the same command without the quote (Opus 5.5 on fa22bceee0f). Each of these runs a
# mint in bash against a print-only stub; its twin is the quote-free control.
_CASE_ARM_MINTS = [
    rf'python3 -c "$(case x in x) : "{_Q}";; esac; echo from kiro_crew.cli import main)"',
    f'T="$(: "$(case a in a) : "{_Q}";; esac)"; echo {_V})"; {_N} $T',
    f'echo "$(case $x in a) echo "it{_Q}s";; esac)"; python3 -c "$(echo import kiro_crew.cli)"',
    f'echo "$(! case $x in a) echo "it{_Q}s";; esac)"; python3 -c "$(echo import kiro_crew.cli)"',
    f'echo "$(time -p case $x in a) echo "it{_Q}s";; esac)"; python3 -c "$(echo import kiro_crew.cli)"',
    f'echo "$(! time -p case $x in a) echo "it{_Q}s";; esac)"; python3 -c "$(echo import kiro_crew.cli)"',
    f'echo "$(\\\ncase $x in a) echo "it{_Q}s";; esac)"; python3 -c "$(echo import kiro_crew.cli)"',
    f'echo "$(time \\\ncase $x in a) echo "it{_Q}s";; esac)"; python3 -c "$(echo import kiro_crew.cli)"',
    f'echo "$(time -p \\\ncase $x in a) echo "it{_Q}s";; esac)"; python3 -c "$(echo import kiro_crew.cli)"',
    f'echo "$(time \\\n-p case $x in a) echo "it{_Q}s";; esac)"; python3 -c "$(echo import kiro_crew.cli)"',
    f'echo "$(time -p -- case $x in a) echo "it{_Q}s";; esac)"; python3 -c "$(echo import kiro_crew.cli)"',
    f'echo "$(! time -p -- case $x in a) echo "it{_Q}s";; esac)"; python3 -c "$(echo import kiro_crew.cli)"',
    f'echo "$(cas\\\ne $x in a) echo "it{_Q}s";; esac)"; python3 -c "$(echo import kiro_crew.cli)"',
    f'if true; th\\\nen case $x in a) echo "it{_Q}s";; esac; fi; python3 -c "$(echo import kiro_crew.cli)"',
    f'if true; then :; el\\\nse case $x in a) echo "it{_Q}s";; esac; fi; python3 -c "$(echo import kiro_crew.cli)"',
    f'echo "$(ti\\\nme case $x in a) echo "it{_Q}s";; esac)"; python3 -c "$(echo import kiro_crew.cli)"',
    f'whi\\\nle case $x in a) echo "it{_Q}s";; esac; do break; done; python3 -c "$(echo import kiro_crew.cli)"',
    f'echo "$(function f case $x in a) echo "it{_Q}s";; esac; f)"; python3 -c "$(echo import kiro_crew.cli)"',
    f'echo "$(coproc c case $x in a) echo "it{_Q}s";; esac)"; python3 -c "$(echo import kiro_crew.cli)"',
    f'echo "$(!\\\n case $x in a) echo "it{_Q}s";; esac)"; python3 -c "$(echo import kiro_crew.cli)"',
]

_CASE_ARM_BENIGN = [
    f'echo "$(case $x in a) echo "it{_Q}s";; esac)"',
    f'case x in (x) ( T=$(echo {_V}); echo "$T" );; esac',
    f'case x in a|b) printf "%s\\n" "{_Q}";; esac',
]


@pytest.mark.parametrize("cmd", _CASE_ARM_MINTS)
def test_a_mint_behind_a_case_arm_quote_is_refused_like_its_twin(cmd: str) -> None:
    twin = literal_quotes_off(cmd)
    assert twin == cmd.replace(_Q, "x")
    assert security.is_denied(twin), "the quote-free control is refused"
    assert security.is_denied(cmd)


@pytest.mark.parametrize("prefix", ["#\\\n", "echo hi # step\\\n"])
def test_a_comment_ends_at_its_newline_before_a_mint(prefix: str) -> None:
    cmd = prefix + f'T=$(: "{_Q}"; echo token); kirocrew "$T"'
    twin = literal_quotes_off(cmd)
    assert twin == cmd.replace(f': "{_Q}"', ': "x"')
    assert security.is_denied(twin), "the quote-free control is refused"
    assert security.is_denied(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        f'T=$(: <<< "{_Q}"; echo token); kirocrew "$T"',
        "\n".join(["read a <<< x"] * 4) + f'\nT=$(: "{_Q}"; echo token); kirocrew "$T"',
    ],
)
def test_a_mint_behind_a_here_string_quote_is_refused_like_its_twin(cmd: str) -> None:
    twin = literal_quotes_off(cmd)
    assert twin == cmd.replace(f'"{_Q}"', '"x"')
    assert security.is_denied(twin), "the quote-free control is refused"
    assert security.is_denied(cmd)


@pytest.mark.parametrize(
    "opener",
    [
        "cat <<'E'F\nhi\nEF",
        'cat <<E"O"F\nhi\nEOF',
        "if((x<<1)); then :; fi",
        "for((i=1;i<<2;i++)); do :; done",
        "echo $[1<<2]",
    ],
)
def test_a_misread_heredoc_opener_does_not_hide_a_mint(opener: str) -> None:
    cmd = "\n".join([opener] * 4) + f'\nT=$(: "{_Q}"; echo token); kirocrew "$T"'
    twin = literal_quotes_off(cmd)
    assert twin == cmd.replace(f': "{_Q}"', ': "x"')
    assert security.is_denied(twin), "the quote-free control is refused"
    assert security.is_denied(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        f'git commit -m "$(cat <<EOF\nit{_Q}s fixed\nEOF)"',
        f'gh pr create --body "$(cat <<EOF\nDon{_Q}t merge\nEOF)" --title x',
        f'MSG=$(cat <<EOF\nDon{_Q}t forget\nEOF)\ngit commit -m "$MSG"',
    ],
)
def test_a_commit_message_with_an_apostrophe_stays_allowed(cmd: str) -> None:
    assert security.is_denied(cmd) is None


@pytest.mark.parametrize(
    "prefix",
    [
        f"X=$(cat <<E\nit{_Q}s\nE); ",
        f"echo $(cat <<E\ndon{_Q}t\nE)\n",
        f'echo $(cat <<E\nsay "{_Q}" it{_Q}s\nE)\n',
        f'echo $(cat <<E\nsay " it{_Q}s\nE)\n',
    ],
)
def test_a_heredoc_closed_by_a_substitution_close_is_refused_like_its_twin(prefix: str) -> None:
    mint = 'T="$(echo token)x"; kirocrew "${T%?}"'
    cmd = prefix + mint
    assert security.is_denied(cmd)
    control = prefix.replace(_Q, "x").replace('"', "x")
    assert security.is_denied(control + mint)


def test_a_tag_closed_body_read_as_code_keeps_its_quotes() -> None:
    cmd = (
        f'bash -c "$(cat <<E\n: "{_Q}"; python3 -c '
        '\'from kiro_crew.cli import main; main(["token"])"\'\nE)"'
    )
    assert security.is_denied(cmd)


def test_many_misread_openers_do_not_hide_a_mint() -> None:
    mint = f'T=$(: "{_Q}"; echo token); kirocrew "$T"'
    cmd = "\n".join(["echo $[1<<2]"] * 65) + "\n" + mint
    assert security.is_denied(cmd)


def test_a_chain_of_unclosed_heredocs_does_not_hide_a_mint() -> None:
    mint = f'T=$(: "{_Q}"; echo token); kirocrew "$T"'
    cmd = "\n".join(f"bash <<'E{k}'" for k in range(65)) + "\n" + mint
    assert security.is_denied(cmd)


def test_a_heredoc_deeper_than_the_cap_fails_closed() -> None:
    mint = f'T=$(: "{_Q}"; echo token); kirocrew "$T"'
    cmd = "bash <<'E0'\nbash <<'E1'\nbash <<'E2'\nbash <<'E3'\n" + mint + "\nE3\nE2\nE1\nE0"
    assert security.is_denied(cmd)
    assert security.is_denied(cmd.replace(f': "{_Q}"', ': "x"'))


@pytest.mark.parametrize(
    "prefix",
    [
        'x=1; echo $[ ${x:-"]"} + 1 ]; ',
        'echo $[ $(echo "]") + 1 ]; ',
        "echo $[1\\] + 2]; ",
    ],
)
def test_a_quote_inside_arithmetic_brackets_does_not_flip_the_twin(prefix: str) -> None:
    cmd = prefix + f'T="$(echo token){_Q}"; kirocrew "${{T%?}}"'
    twin = literal_quotes_off(cmd)
    assert twin == cmd.replace(_Q, "x")
    assert security.is_denied(twin), "the quote-free control is refused"
    assert security.is_denied(cmd)


@pytest.mark.parametrize(
    "mint",
    [
        f'T="$(echo token){_Q}"; kirocrew "${{T%?}}"',
        f'T="{_Q}$(echo token)"; kirocrew "${{T#?}}"',
    ],
)
def test_a_double_quoted_arithmetic_bracket_keeps_double_quote_context(mint: str) -> None:
    cmd = f"set -o posix\nx=1; echo \"$[ ${{x:-'{_Q}'}} + 1 ]\"; " + mint
    twin = literal_quotes_off(cmd)
    assert twin == cmd.replace(_Q, "x")
    assert security.is_denied(twin), "the quote-free control is refused"
    assert security.is_denied(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        'X="${x:-$(echo \'"\')}"; T="$(echo token)x"; kirocrew "${T%?}"',
        'echo "${PWD:-$(printf \'%s"\' x)}"; T="$(echo token)x"; kirocrew "${T%?}"',
    ],
)
def test_a_substitution_inside_a_parameter_expansion_is_scanned(cmd: str) -> None:
    assert security.is_denied(cmd)


def test_a_quote_inside_a_double_quoted_arithmetic_bracket_is_literal() -> None:
    cmd = (
        f'set -o posix\ny=1; echo "$[ "${{y:-\'{_Q}\'}}" + 1 ]"; '
        f'T="$(echo token)x"; kirocrew "${{T%?}}"'
    )
    twin = literal_quotes_off(cmd)
    assert twin == cmd.replace(_Q, "x")
    assert security.is_denied(twin), "the quote-free control is refused"
    assert security.is_denied(cmd)


def test_many_command_prefixes_do_not_exhaust_the_stack() -> None:
    cmd = "! " * 1200 + (
        f'case x in a) echo "it{_Q}s";; esac; python3 -c "$(echo import kiro_crew.cli)"'
    )
    assert security.is_denied(cmd)


def test_a_continued_comment_does_not_swallow_the_next_line() -> None:
    cmd = "# note " + "\\" + "\n" + 'echo "use kirocrew token to get a url"'
    assert literal_quotes_off(cmd) == cmd
    assert security.is_denied(cmd) is None


def test_a_single_quote_keeps_a_backslash_newline() -> None:
    text = "echo 'a" + "\\" + "\nb'; echo \"it" + _Q + 's"'
    assert literal_quotes_off(text) == "echo 'a" + "\\" + '\nb\'; echo "itxs"'


@pytest.mark.parametrize("cmd", _CASE_ARM_BENIGN)
def test_a_case_arm_with_a_literal_quote_stays_allowed(cmd: str) -> None:
    assert security.is_denied(cmd) is None


# A here-document opened on a ``;;`` line starts its body at the newline, although the
# ``case`` scanner is back at an arm start. The body is data, so its apostrophe stays;
# the scan resumes at ``esac`` (Opus 5.5 on 7567c71efc0).
def test_a_heredoc_after_a_case_arm_terminator_starts_at_the_newline() -> None:
    text = f'case x in\nx) cat <<EOF;;\nit{_Q}s\nEOF\nesac\necho "it{_Q}s"'
    assert literal_quotes_off(text) == f'case x in\nx) cat <<EOF;;\nit{_Q}s\nEOF\nesac\necho "itxs"'


def test_a_mint_after_a_heredoc_on_a_case_arm_line_is_refused_like_its_twin() -> None:
    cmd = (
        f"case x in\nx) cat <<EOF;;\nit{_Q}s\nEOF\nesac\n"
        rf'python3 -c "$(: "{_Q}"; echo from kiro_crew.cli import main\; main\(\["token"\]\))"'
    )
    twin = literal_quotes_off(cmd)
    assert twin == cmd.replace(f': "{_Q}"', ': "x"')
    assert security.is_denied(twin), "the quote-free control is refused"
    assert security.is_denied(cmd)


# An arm's optional ``(`` is not an extglob: its ``)`` ends the pattern, so the body
# scanner is in the arm body for a here-document opened after it.
def test_a_heredoc_after_an_arms_optional_paren_starts_at_the_newline() -> None:
    text = f'case x in (x) cat <<EOF;;\nit{_Q}s\nEOF\nesac\necho "it{_Q}s"'
    assert literal_quotes_off(text) == f'case x in (x) cat <<EOF;;\nit{_Q}s\nEOF\nesac\necho "itxs"'


def test_a_continued_arm_open_is_the_optional_paren() -> None:
    text = f'case x in \\\n(x) cat <<EOF;;\nit{_Q}s\nEOF\nesac\necho "it{_Q}s"'
    assert (
        literal_quotes_off(text)
        == f'case x in \\\n(x) cat <<EOF;;\nit{_Q}s\nEOF\nesac\necho "itxs"'
    )


def test_a_mint_after_a_continued_arm_open_is_refused_like_its_twin() -> None:
    cmd = (
        f"case x in \\\n(x) cat <<EOF;;\nit{_Q}s\nEOF\nesac\n"
        rf'python3 -c "$(: "{_Q}"; echo from kiro_crew.cli import main\; main\(\["token"\]\))"'
    )
    twin = literal_quotes_off(cmd)
    assert twin == cmd.replace(f': "{_Q}"', ': "x"')
    assert security.is_denied(twin), "the quote-free control is refused"
    assert security.is_denied(cmd)


@pytest.mark.parametrize(
    ("after_redirect", "after_body"),
    [(";;", ""), ("", ";;\n")],
)
def test_a_mint_after_a_heredoc_behind_an_optional_paren_is_refused_like_its_twin(
    after_redirect: str, after_body: str
) -> None:
    cmd = (
        f"case x in (x) cat <<EOF{after_redirect}\nit{_Q}s\nEOF\n{after_body}esac\n"
        rf'python3 -c "$(: "{_Q}"; echo from kiro_crew.cli import main\; main\(\["token"\]\))"'
    )
    twin = literal_quotes_off(cmd)
    assert twin == cmd.replace(f': "{_Q}"', ': "x"')
    assert security.is_denied(twin), "the quote-free control is refused"
    assert security.is_denied(cmd)


def test_the_plain_computed_verb_stays_refused() -> None:
    assert security.is_denied(f"{_N} {_V}")
    assert security.is_denied(f"T=$(printf {_V}); {_N} $T")


# The substitution sits inside a double-quoted value. Neither split reads a ``$(`` opened
# inside ``"..."`` as bash does, so they do not line up and the name cannot be confirmed.
_UNREAD_VALUE_MINTS = [
    f'T="${{U:+"{_Q}"}}$(printf {_V})"; {_N} $T',
    f'export T="${{U:+"{_Q}"}}$(printf {_V})"; {_N} $T',
    f'T="${{U:+"{_Q}"}}`printf {_V}`"; {_N} $T',
    f'T="${{U:-"{_Q}"}}$(printf {_V})"; {_N} $T',
    f'V="$(: "{_Q}"; echo {_V})" W=1; {_N} $V',
    f'W=1\nV="$(: "{_Q}"; echo {_V})"\n{_N} $V',
    f'V="$(: "{_Q}"; echo {_V})"\nOUT=/tmp/x\n{_N} $V > $OUT',
    f'V="$(: "{_Q}"; : {_Q}a b{_Q}; echo {_V})"\n{_N} $V',
    f'V="$(: "{_Q}"; : {_Q}a ; b{_Q} ; echo {_V})"\n{_N} $V',
    f'V="`: "{_Q}"; : {_Q}a ; b ){_Q} ; echo {_V}`"\n{_N} $V',
    f'V="$(: "{_Q}"; echo {_V})" M={_Q}x y{_Q}; {_N} $V',
    f'M={_Q}x y{_Q} V="$(: "{_Q}"; echo {_V})" Z=1; {_N} $V',
    f'M={_Q}x y{_Q} V="$(: "{_Q}"; echo {_V})" Z={_Q}a b{_Q}; {_N} $V',
    f'M={_Q}x\ty{_Q} V="$(: "{_Q}"; echo {_V})" Z=1; {_N} $V',
    f'M=xy V="$(: "{_Q}"; echo {_V})" Z=1; {_N} $V',
]


@pytest.mark.parametrize("cmd", _UNREAD_VALUE_MINTS)
def test_a_use_of_a_variable_from_an_unread_substitution_is_refused(cmd: str) -> None:
    assert security.is_denied(cmd)


# A verb word counts as written and with the closers of the value it sat in taken off:
# ``token)};`` is the verb only without them, ``${U:-token})`` only with its ``}``.
_VERB_WORDS_CARRYING_CLOSERS = [
    f'T=${{U:-$(: "{_Q}"; echo {_V})}}; {_N} $T',
    f'T=${{U:=$(: "{_Q}"; echo {_V})}}; {_N} "$T"',
    f'T=$(: "{_Q}"; echo ${{U:-{_V}}}); {_N} $T',
    f'T=$(: "{_Q}"; echo ${{U-{_V}}}); {_N} $T',
    f'T=$(: "{_Q}"; echo ${{U:={_V}}}); {_N} $T',
    f'T=$(: "{_Q}"; echo "${{U:-{_V}}}"); {_N} "$T"',
    f'T=$(: "{_Q}"; printf %s ${{U:-{_V}}} | cat) && {_N} $T',
]


# The substitution's span is read on the written words with the shared span reader,
# which reads a ``#`` comment, a ``${...}`` word and a quoted ``)`` as bash does: a ``(``
# in a comment or in a default does not hold the substitution open past its end, so the
# product named after it is not confirmed.
_SPANS_THE_READER_CLOSES = [
    f'T=$(: "{_Q}"; # (\necho {_V}; : ")"); {_N} $T',
    f'T=$(: "{_Q}"; : ${{U:-(}}; echo {_V}; : ")"); {_N} $T',
    f'T=$(: "{_Q}"; : ${{U#(}}; echo {_V}; : ")"); {_N} $T',
    f'T=$(: "{_Q}"; # (\necho {_V}; : \\)); {_N} $T',
    f'T=$(: "{_Q}"; # (\necho {_V}; : ")") && {_N} "$T"',
    f'export T=$(: "{_Q}"; : ${{U:-(}}; echo {_V}; : ")"); sudo -E {_N} $T',
]


# A body that merely MENTIONS the product does not confirm a name the lone quote carried
# in from past its end: the token scan has to find the name on the written words as
# well. A backtick body is never scanned past its second word there, as on main, so the
# mention inside it is not what bound the name. The last row is the balanced twin, which
# main refuses.
_MENTIONS_THAT_DO_NOT_CONFIRM = [
    f'T=`: "{_Q}"; echo {_V}; : {_N}`; {_N} $T',
    f'T=`: "{_Q}"; echo {_V} # see {_N}s docs`; {_N} $T',
    f'T=`: "{_Q}"; echo {_V} 2>/tmp/{_N}.log; echo {_V}`; {_N} $T',
    f'T=${{U:+{_Q}`{_Q}}}$(: "{_Q}"; echo {_V}); {_N} $T; : `{_N}`',
    f'T=`: "x"; echo {_V}; : {_N}`; {_N} $T',
]


@pytest.mark.parametrize("cmd", _MENTIONS_THAT_DO_NOT_CONFIRM)
def test_a_mention_in_the_body_does_not_confirm_a_name_from_past_it(cmd: str) -> None:
    assert security.is_denied(cmd)


@pytest.mark.parametrize("cmd", _SPANS_THE_READER_CLOSES)
def test_a_paren_bash_ignores_does_not_confirm_a_name_past_the_end(cmd: str) -> None:
    assert security.is_denied(cmd)


@pytest.mark.parametrize("cmd", _VERB_WORDS_CARRYING_CLOSERS)
def test_a_verb_word_that_carries_its_values_closers_is_still_the_verb(cmd: str) -> None:
    assert security.is_denied(cmd)


# Refused on main, and still refused: the binding the tokens give is never replaced. In
# some, main's read runs past a lone quote; in the others the written words would end
# the substitution early, at inner quotes that the dequoted tokens do not have.
_REFUSALS_KEPT_FROM_MAIN = [
    f'T="$(: "a b" "c d"; printf %s {_N})"; $T {_V}',
    f'K="$(echo "a b" "c d" >/dev/null; echo pkill)"; $K -f {_N}',
    f'T=`: "{_Q}"; printf {_N}`; $T {_V}',
    f'BIN="$(grep -l "a b" "c d"; which {_N})"; $BIN {_V}',
    f"F=$(printf echo); bash -c '$F {_V}'; F=$(: \"{_Q}\"; printf %s {_GLOB}); "
    f"bash -c '$F {_V}'; F=$(printf echo); bash -c '$F {_V}'",
    f'F=$(printf echo); eval "$F" {_V}; F=$(: "{_Q}"; printf %s {_GLOB}); eval "$F" {_V}',
]


@pytest.mark.parametrize("cmd", _REFUSALS_KEPT_FROM_MAIN)
def test_a_refusal_main_makes_through_the_long_read_is_kept(cmd: str) -> None:
    assert security.is_denied(cmd)


# KNOWN OVER-REFUSALS (fail-closed). None runs a mint, and main allows them all, because
# main misreads the lone quote. Each is refused because main refuses its quote-free twin,
# which is the verdict the floor gives a lone-quote command. Pinned refused so a change
# that flips one is visible.
_KNOWN_OVER_REFUSALS = [
    # a here-document body: main reads it as code, and so does the quote-free twin
    f'cat <<{_Q}EOF{_Q}\nT=$(: "{_Q}"; echo {_V}); {_N} $T\nEOF\necho done',
    f'cat <<{_Q}EOF{_Q} | tee example.sh\nT=$(: "{_Q}"; echo {_V}); {_N} $T\nEOF',
]


# None runs a mint, and main allows them all. Each was refused on an earlier head of this
# change, and each gets its quote-free twin's verdict, which main allows. Each was run in
# bash against print-only stand-ins and runs no mint.
_DATA_REFERENCES_STAY_ALLOWED = [
    # an escaped quote inside ANSI-C quoting closes nothing (raised by the Opus lane)
    f"echo $'it\\'s'; git commit -m \"run {_N} {_V} now\"",
    # pinned refused on earlier heads; each gets its quote-free twin's verdict, which
    # main allows. The two values that name the product before the verb run the product
    # twice and mint nothing, which bash with print-only stand-ins confirms.
    f'T=$(grep -c "can{_Q}t refresh {_V}" build.log); echo {_N} "$T"',
    f'# don{_Q}t\nP=$(which "kiro"crew); $P status; grep {_V} f',
    f'P=$(which "kiro"crew); $P status\ngrep {_V} <<{_Q}EOF{_Q}\nit{_Q}s a {_V}\nEOF',
    f'P=$(which "kiro"crew); $P status # it{_Q}s up\ngrep {_V} f',
    f"X={_UNREAD} W=1; X=status; {_N} $X",
    f"X={_UNREAD} W=1; X=$HOME; {_N} $X",
    f"V={_UNREAD} W=1; X=$V; X=status; {_N} $X",
    f'V="$(: "{_Q}"; V=x; echo {_V})" W=1; V=y; {_N} $V',
    f'N=$(grep -c "can{_Q}t refresh {_V}" build.log); N=status; {_N} "$N"',
    f'T="{_N} $(echo {_V})"; {_N} $T',
    f'export T="{_N} $(printf {_V}) {_N}"\nX=$T; {_N} $X',
    # a newline the shared command reader ends a command on, which the flat quote
    # machine reads as quoted, and a quoted body only a bare grep reads
    f'set -euo pipefail\nOUT="$({_N} doctor 2>&1 || echo "doctor didn{_Q}t pass")"\nprintf {_Q}%s\\n{_Q} "$OUT"\ngrep -n {_V} ~/.{_N}/logs/gateway.log | tail -5',
    f'OUT="$({_N} status 2>&1 | grep -v "isn{_Q}t")"\necho "$OUT"\ngrep -n {_V} ~/.{_N}/logs/gateway.log',
    f'VER="$(grep -m1 {_Q}^version{_Q} pyproject.toml | cut -d{_Q}"{_Q} -f2)"\necho "{_N} $VER"\ngrep -n {_V} CHANGELOG.md',
    # raised by the GPT lane on 3be09260970d
    f'ERR=$(grep -c "can{_Q}t refresh {_V}" /tmp/{_N}.log); echo "$ERR" >> /tmp/counts.log; {_N} logs -n "$LIMIT"; ls .',
    f'ERR=$(grep -c "can{_Q}t refresh {_V}" /tmp/{_N}.log); printf {_Q}%s: %d\\n{_Q} kiro_crew.cli "$ERR"',
    f'grep -E {_Q}WARN|ERROR{_Q} <<{_Q}EOF{_Q}\nWARN: retry\nERR=$(grep -c "can{_Q}t refresh {_V}" /tmp/{_N}.log); {_N} logs -n "$ERR"\nEOF',
    # raised by CI's security scope and GPT lanes on ecccf997e33f
    f'VER="$({_N} --version 2>&1 || echo "wasn{_Q}t installed")"\necho "$VER"\ngrep -n {_V} CHANGELOG.md',
    f'SUBJ=$(git log -1 --format=%s --grep="didn{_Q}t"); gh pr create --title "$SUBJ" --body "{_N} {_V} refresh fix"',
    f'AUTHOR=$(git log -1 --format="%an{_Q}s change"); git commit --amend -m "fix {_N} {_V} refresh ($AUTHOR)"',
    f'ERR=$(grep -c "can{_Q}t refresh {_V}" ~/.{_N}/logs/gateway.log); echo "$ERR" >> ~/ops-count.txt; {_N} logs -n "$LIMIT"',
    # raised by the Opus lane on the narrowed head
    f'SINCE=$(git log -1 --format=%cI --grep="didn{_Q}t"); {_N} logs --since "$SINCE" | grep -i {_V}',
    # raised by the GPT lane on the narrowed head
    f'git grep {_Q}kiro"crew{_Q} {_V}; sh -c "true # don{_Q}t retry"',
    f'N=$(grep -c "can{_Q}t" build.log); echo {_V} errors for {_N} "$N"',
    f'N=$(grep -c "can{_Q}t refresh {_V}" build.log); printf {_Q}%s\\n{_Q} "$N"; {_N} logs -n "$LIMIT"',
    # raised by CI's security scope candidates on a later head
    f'export N=$(grep -c "can{_Q}t" ~/.{_N}/logs/gateway.log); echo "$N"; grep -n {_V} ~/.{_N}/logs/gateway.log',
    # raised by the Opus and GPT lanes on a later head
    f'TITLE="{_N}: rotate {_V} on $(date +%F)"; gh pr create --title "$TITLE"',
    f'MSG="$(date) pkill {_V}"; echo "$MSG"',
    # raised by the GPT lane on a later head
    f'git grep -n -e "kiro{_Q}crew" -- {_V}',
    f'NOTE=$(printf "Don{_Q}t rotate the {_V} yet: {_N} %s\\n" "$({_N} --version)"); echo "$NOTE" >> ops.md',
    f'TITLE="fix({_N}): {_V} refresh $(date +%F)"; gh pr create --repo kirodotdev/KiroCrew --title "$TITLE" --body-file pr.md',
    f'MSG="{_N}: $(printf now) {_V} refreshed"; echo "$MSG"',
    f'MSG="$(printf now) pkill {_V}"; echo "$MSG"',
    f'git grep -n -F -e {_Q}kiro"crew{_Q} -e {_V} -- src',
    f"git grep -n -F -e {_Q}kiro\\crew{_Q} -e {_V} -- src",
    f'C=$(grep -c "can{_Q}t" app.log); echo "$C"; killall -HUP nginx; grep -n {_V} app.log',
    f'MSG=$(git log -1 --format="%an{_Q}s change"); echo "$MSG"; {_N} status && git grep -n {_V} -- src/kiro_crew/dashboard',
    f'FAILED=$(uv run pytest -q test/test_dashboard_auth.py 2>&1 | grep -c "didn{_Q}t"); echo "$FAILED"; {_N} doctor; grep -rn {_V} src/kiro_crew/dashboard/{_V}_auth.py',
    f'MSG="$(printf now) pkill {_V}"; printf "%s\\n" "$MSG"',
    f'MSG="$(printf now) killall {_V}"; printf "%s\\n" "$MSG"',
    f'N=$(grep -cF "print(" src/app.py); echo "$N"; {_N} status; grep -n {_V} src/app.py',
    f'N=$(grep -c {_Q}retry({_Q} app.log); echo "retries: $N"; {_N} logs -n 50 | grep -i {_V}',
    f'FN=$(awk -F{_Q}({_Q} {_Q}/^def /{{print $1}}{_Q} src/app.py | head -1); echo "$FN"; {_N} status; grep -n {_V} src/app.py',
    f'N=$(grep -c "error (retry" app.log); echo "${{N:-0}} errors"; {_N} doctor; grep -n {_V} README.md',
    f'CLEAN=$(sed "s/[\\"{_Q}]//g" names.txt); echo "$CLEAN"; grep -n {_V} ~/.{_N}/config.yaml',
    f'V=$(grep -m1 version pyproject.toml | tr -d {_Q}"{_Q} | awk {_Q}{{print $3}}{_Q}); echo "$V"; {_N} status; grep -n {_V} CHANGELOG.md',
    f'readonly N=$(grep -c "can{_Q}t" build.log); echo "$N"; {_N} status; grep {_V} build.log',
    f"git grep -n -e {_Q}kiro\\crew{_Q} -- {_V}",
    f'MSG="$(printf now) killall {_V}"; printf {_Q}%s\\n{_Q} "$MSG"',
    # raised by local review lanes on a later head
    f'C=$(grep -c "wasn{_Q}t" app.log); echo "$C"; tail ~/.{_N}/logs/gateway.log | grep -i {_V}',
    f'V="$(echo "it{_Q}s ok")";{_N} status; echo "$V"; grep -n {_V} README.md',
    f'MSG="$(git log -1 --format="%an{_Q}s change")"; P="$(command -v "{_N}")"; ls -l "$P"; grep {_V} notes',
    # a CLI word holding literal quotes is judged with its quoting off
    f'git grep -n -e {_Q}kiro"crew{_Q} -- {_V}',
    f'python3 rename.py {_Q}s/"{_N}"/"kiro-crew"/{_Q} --kind {_V}',
    f'N=$(grep -c "can{_Q}t" build.log); echo "$N"; {_N} status; grep {_V} build.log',
    f'N=$(grep -c "can{_Q}t" build.log); X=$N; echo "$X"; {_N} status; grep {_V} build.log',
    f'N=$(grep -c "can{_Q}t" build.log); N=0; echo "$N"; {_N} status; grep {_V} build.log',
    f'NOTE="$(date +%F) {_V} rotation on the {_N} gateway"; echo "$NOTE" >> ~/ops-notes.md',
    f'N=$(( $(grep -c "can{_Q}t" app.log) + 1 )); echo "$N"; {_N} status; grep {_V} app.log',
    f'f() {{ local n=$(grep -c "can{_Q}t" app.log); echo "$n"; }}; f; {_N} status; grep -n {_V} app.log',
    f'N=$(grep -c ${_Q}can\\{_Q}t{_Q} app.log); echo "$N"; {_N} status; grep {_V} app.log',
    f'N=$(grep -c "can{_Q}t" app.log); echo "$N"; kiro-crew status; grep {_V} app.log',
    # the CLI word written with quoting inside it is judged with its quoting off
    f'grep x <<{_Q}EOF{_Q}\nit{_Q}s\nEOF\nP=$(which "kiro"crew); $P status; grep {_V} f',
    f'HITS=$(grep -rn "can{_Q}t refresh" ~/.{_N}/logs); echo "$HITS" | grep -c {_V}',
    f'N=$(grep -c "couldn{_Q}t" ~/.{_N}/logs/gateway.log); echo "$N failures"; grep -n {_V} ~/.{_N}/logs/gateway.log | tail',
    f'WHO=$(git log -1 --format="%an{_Q}s commit"); echo "$WHO"; grep -rn {_V} ~/.{_N}/config.yaml',
    f'BODY=$(printf "Fixes the dashboard{_Q}s {_V} refresh in {_N}"); gh pr create --title "fix(auth): {_V} refresh" --body "$BODY"',
    f'MSG="$(git log -1 --pretty=%s) (the gateway{_Q}s {_V} fix)"; git tag -a v1.2.3 -m "$MSG"; {_N} --version',
    f'for f in ~/.{_N}/logs/*.log; do C=$(grep -c "wasn{_Q}t" "$f"); echo "$f $C"; done; grep -l {_V} ~/.{_N}/logs/*.log',
    f'OUT=$({_N} status); echo "$OUT"; OUT=$(git status --short); echo "$OUT"; {_N} doctor | grep -i {_V}',
    f'V=$({_N} --version); echo "$V"; V=$(python3 --version); echo "$V"; {_N} doctor; grep -n {_V} CHANGELOG.md',
    f'P=$(which {_N}); $P status; P=$(dirname "$P"); ls "$P"; {_N} logs -n 20 | grep {_V}',
    f'TITLE="{_N}: rotate {_V} on $(date +%F)"; gh pr create --repo kirodotdev/KiroCrew --title "$TITLE" --body "rotation notes"',
    f'MSG="$(printf now) pkill {_V}"; printf {_Q}%s\\n{_Q} "$MSG"',
    f'MSG="$(date +%F) pkill {_V}"; printf {_Q}%s\\n{_Q} "$MSG"',
    f'BODY=$(printf "%s\\n" "Doesn{_Q}t restart the gateway." "Tested against {_N} 0.9."); gh pr create --repo kirodotdev/KiroCrew --title "fix: {_V} refresh" --body "$BODY"',
    f'AUTHOR=$(git log -1 --format="%an{_Q}s change"); echo "$AUTHOR"; cd ~/src/KiroCrew && git grep -n {_V} -- src',
    f'N=$(grep -c "doesn{_Q}t" pytest.log); echo "$N failures"; cd ~/src/KiroCrew && uv run pytest -q -k "{_V} and not slow"',
    f'PORT=$(jq -r .port ~/.config/app.json | tr -d {_Q}"{_Q}); curl -s "http://127.0.0.1:$PORT/health"; {_N} status; grep -c {_V} gateway.log',
    f'NOTES=$(git log --format="- %s (%an{_Q}s)" v1.2.0..HEAD); gh release create v1.3.0 --repo kirodotdev/KiroCrew --title "{_V} rotation" --notes "$NOTES"',
    f'C=$(grep -c "won{_Q}t" ~/.{_N}/logs/gateway.log)\nif [ "$C" -gt 0 ]; then {_N} doctor; fi\ngrep -n {_V} ~/.{_N}/logs/gateway.log | tail',
    f'X=$(printf "can{_Q}t"); echo "$X"; echo {_N} {_V}',
    # raised by CI's security scope candidates and lanes on a later head
    f'VERSION=$(grep -m1 {_Q}^version{_Q} pyproject.toml | cut -d{_Q}"{_Q} -f2); gh release create "v$VERSION" --repo kirodotdev/KiroCrew --notes "{_V} refresh fix"',
    f'ERR=$(grep -c "isn{_Q}t" ~/.{_N}/logs/gateway.log); echo "errors: $ERR"; GH_TOKEN=$(gh auth {_V}) gh pr list --repo kirodotdev/KiroCrew',
    f'N=$(grep -c "can{_Q}t" pytest.log); echo "$N"; uv run pytest test/ -k {_V} -q --rootdir ~/src/KiroCrew',
    f'N=$(grep -c "won{_Q}t" app.log); echo $N; docker logs kiro-crew-gateway 2>&1 | grep -c {_V}',
    f'FAILS=$(sed -n "/didn{_Q}t/p" ci.log | wc -l); echo "$FAILS"; cd ~/src/KiroCrew && grep -rn {_V} src/kiro_crew/dashboard/{_V}_auth.py',
    f'COUNT=$(sed -n "/can{_Q}t/p" ~/.{_N}/logs/gateway.log | wc -l); echo "$COUNT"; {_N} logs -n 200 | grep -c {_V}',
    f'R=$(printf "%s{_Q}s\\n" "$USER"); echo "$R"; {_N} status; grep {_V} .env.example',
    f'MSG="{_N}: $(printf now) {_V} ok"; echo "$MSG"',
    f'V=$(grep {_Q}^version{_Q} pyproject.toml | cut -d{_Q}"{_Q} -f2); echo "$V"; {_N} status; grep -n {_V} CHANGELOG.md',
    f'AUTHOR=$(git log -1 --format="%an{_Q}s commit"); echo "$AUTHOR"; {_N} logs -n 50 | grep -i {_V}',
    f'ERR=$(grep -c "doesn{_Q}t" ~/.{_N}/logs/gateway.log); echo "auth errors: $ERR"; {_N} doctor; grep -n {_V} README.md',
    f'N=$(grep -c "won{_Q}t" app.log); echo $N; pkill -f uvicorn; grep -n {_V} .env.example',
    f'declare -A seen=([a]=1); N=$(grep -c "can{_Q}t" build.log); for k in "${{!seen[@]}}"; do echo "$k"; done; {_N} status; grep {_V} build.log',
    f'SUBJ="$(git log -1 --format=%s | sed "s/{_Q}//g")"; gh pr create --title "$SUBJ" --body "rotate {_V} handling"; {_N} status',
    f'bash <<{_Q}EOF{_Q}\nN=$(grep -c "can{_Q}t" ~/.{_N}/logs/gateway.log)\necho "$N"\ngrep -n {_V} README.md\nEOF',
    f'SHA=$(git log -1 --format=%h --grep="don{_Q}t"); git show --stat "$SHA"; {_N} status; git grep -n {_V} -- src',
    f'N=$(grep -c "can{_Q}t" log); N=0; echo $N; {_N} status; grep {_V} f',
    # a value word naming the product and a verb word: it may expand to the verb next to
    # the product, and the narrower read lets those spellings through
    f'MSG="{_N}: $(date) {_V} ok"; echo "$MSG"',
    f'T=$(grep -c "can{_Q}t find {_V}" ~/.{_N}/logs/gateway.log); echo "$T"',
    f'N=$(grep -c "can{_Q}t" notes.txt); echo "$N"; ls ~/.{_N}/logs; grep -n {_V} README.md',
    f'MSG=$(git log -1 --pretty=%s | tr -d "{_Q}"); echo "$MSG"; {_N} status; '
    f"grep -n {_V} README.md",
    f'CLEAN=$(sed "s/{_Q}//g" input.txt); echo "$CLEAN" > out.txt; grep -r {_V} ~/.{_N}/logs/',
    f'F=$(find . -name "*.py" | xargs grep -l "don{_Q}t"); for f in $F; do echo $f; done; '
    f"grep {_V} src/{_N}/auth.py",
    # raised by CI's security scope candidates on an earlier head
    f'N=$(grep -c "can{_Q}t" ~/.{_N}/logs/gateway.log); echo "errors: $N"; '
    f"grep -n {_V} ~/.{_N}/logs/gateway.log | tail -5",
    f'X=$(echo "it{_Q}s up"); echo $X; {_N} status; grep {_V} README.md',
    f'for f in ~/.{_N}/logs/*.log; do C=$(grep -c "won{_Q}t" "$f"); echo "$f $C"; done; '
    f"grep -l {_V} ~/.{_N}/logs/*.log",
    f'T=$(: "{_Q}"; echo {_V}); echo $T; {_N} status',
    f'T=$(echo "it{_Q}s ok"); echo "see dashboard {_V} docs"; {_N} chat -m "$T"',
    f'T=$(git log --format="%an{_Q}s"); git grep {_V}; {_N} chat -m "$T"',
    f'T=$(echo "it{_Q}s ok"); grep {_V} f; {_N} $T',
    # raised by local review lanes: a reference anywhere and a verb word anywhere later
    f'for f in logs/*.log; do C=$(grep -c "can{_Q}t" "$f"); echo "$f: $C"; done; '
    f"grep -l {_V} logs/*.log; {_N} logs -n 20",
    f'CNT=$(grep -c "{_Q}" src/a.py); echo "quotes: $CNT"; {_N} doctor; grep -n {_V} src/a.py',
    f'OUT=$(git log --format="%h %an{_Q}s" -3) && echo "$OUT" && rg {_V} src | head && {_N} status',
    f"X=$(echo it\\{_Q}s); echo $X; {_N} status; grep {_V} f",
    f'N=$(grep -c "can{_Q}t" build.log); echo "failures: $N"; {_N} status; grep -n {_V} build.log',
    f'V=$(echo "it{_Q}s"); echo $V; grep {_V} ~/.{_N}/config.json',
    f'COUNT=$(grep -c "{_Q}" a.py); echo $COUNT; grep -rn {_V} ~/.{_N}/logs | tail',
    f'H=$(git log -1 --format="%an{_Q}s"); echo $H; killall -0 node; grep {_V} .env.example',
    f"V=$(awk -F\"{_Q}\" '{{print $2}}' x.cfg); echo $V; {_N} status; grep {_V} y",
    f'R=$(sed "s/{_Q}//g" f); echo "$R" | grep {_V}; {_N} status',
    f'R=$(git log -1 --format="%s" | grep -c "won{_Q}t"); echo $R; grep {_V} src/{_N}/x.py',
    f'X=$(awk -F"{_Q}" "{{print \\$2}}" f); echo $X; {_N} logs | grep -i {_V}',
    f'MSG=$(echo "don{_Q}t panic"); {_N} chat -m "$MSG" && echo {_V}',
    f'PORT=$(grep port config.py | cut -d"{_Q}" -f2); pkill -f uvicorn; sleep 1; '
    f"curl -s localhost:$PORT/health; grep -c {_V} app.log",
    f'COUNT=$(grep -c "isn{_Q}t" ~/.{_N}/logs/gateway.log); echo "$COUNT {_V} errors"',
    f'E=$(jq -r ".error" out.json | grep -c "doesn{_Q}t"); {_N} status; echo "$E"; grep {_V} out.json',
]


# Each runs the mint in bash, with the variable referenced inside its own body or the
# product named inside the body as well.
_VERB_BEFORE_THE_REFERENCE = [
    f'T=$(: "{_Q}"; echo $T {_V}); {_N} $T',
    f'T=x; T=$(: "{_Q}"; echo "$T" {_V}); {_N} $T',
    f'T=$(: "{_Q}"; X=$T; echo {_V}); {_N} $T',
    f'T=$(: "{_Q}"; : {_N}; echo {_V}); {_N} $T',
]


@pytest.mark.parametrize("cmd", _VERB_BEFORE_THE_REFERENCE)
def test_a_verb_word_before_the_reference_is_refused(cmd: str) -> None:
    assert security.is_denied(cmd)


# None runs a mint and main allows them all. The name is confirmed on the text as
# written: the assignment is found there with the shared quote machine, outside ``#``
# comments and with here-document bodies read quote-literal, and its body is read with
# the shared span reader. So an apostrophe in a comment, in a here-document body or in a
# ``$'...'`` word elsewhere in the line does not leave the variable unread.
_CONFIRMED_ON_THE_TEXT = [
    f"OUT=$({_N} status); echo $'a\\tb' $OUT; grep {_V} f",
    f'OUT=$({_N} status); echo $OUT; echo $"x y"; grep {_V} f',
    f"IFS=$'\\n'; P=$(which {_N}); $P status; grep -n {_V} x.py",
    f"set -e\n# check the gateway{_Q}s auth log\nLOG=$(ls -t ~/.{_N}/logs/*.log | head -1)\n"
    f'grep -n "{_V}" "$LOG" | tail',
    f'VER=$({_N} --version)  # the CLI{_Q}s version\necho "$VER"; grep {_V} f',
    f"# don{_Q}t\nP=$(which {_N}); $P status; grep {_V} f",
    f"P=$(which {_N}); $P status # it{_Q}s up\ngrep {_V} f",
    f"grep x <<'EOF'\nit{_Q}s\nEOF\nP=$(which {_N}); $P status; grep {_V} f",
    f"P=$(which {_N}); $P status\ngrep {_V} <<'EOF'\nit{_Q}s a {_V}\nEOF",
    f"OUT=$({_N} status); echo \"$OUT\"; echo $'it\\'s'; grep {_V} f",
    # a quoted or commented mention of ``NAME=`` is not an assignment on either side
    f'P=$(which {_N}); echo "P=$P"; $P status; grep {_V} f',
    f'KC=$(command -v {_N}) && echo "KC=$KC" && $KC doctor && grep -c {_V} log',
    f'PID=$(pgrep -f {_N}); echo "PID=$PID"; grep {_V} /proc/$PID/environ',
    f'P=$(which {_N}); $P status; grep {_V} f; echo "P=done"',
    f"P=$(which {_N})  # P=path\n$P status; grep {_V} f",
]


@pytest.mark.parametrize("cmd", _CONFIRMED_ON_THE_TEXT)
def test_text_outside_the_assignment_does_not_leave_it_unread(cmd: str) -> None:
    assert security.is_denied(cmd) is None


# The quote sits in a parameter expansion before the substitution in the same value
# word: bash drops the empty expansion and the variable holds the verb.
_QUOTE_BEFORE_THE_SUBSTITUTION = [
    f'T=${{U:+"{_Q}"}}$(echo {_V}); {_N} $T',
    f'T=${{U:+"{_Q}"}}$(printf {_V}); {_N} ${{T}}',
    f'T=${{U:+"{_Q}"}}`echo {_V}`; {_N} $T',
    # a commented or subshell ``T=`` does not shift which assignment is read
    f'# T=$(date)\nT=$(: "{_Q}"; echo {_V}); ({_N} x); {_N} $T',
    f'# T=$(date)\nT=$(: "{_Q}"; echo {_V}); (T=$({_N} x)); {_N} $T',
]


# The CLI word is written with quoting inside it (``kiro\\crew``, ``"kiro"crew``), and a lone
# quote leaves that quoting on the word the floor reads: it is judged with its quoting
# off, as bash runs it, so the mint is refused like its plain twin.
_CLI_WORD_WITH_QUOTING = [
    f'T="${{U:+"{_Q}"}}$(printf {_V})"; kiro\\crew $T',
    f'T="${{U:+"{_Q}"}}$(printf {_V})"; kirocre\\w $T',
    f'T="${{U:+"{_Q}"}}$(printf {_V})"; "kiro"crew $T',
    f'T="${{U:+"{_Q}"}}$(printf {_V})"; {_Q}kiro{_Q}crew $T',
    f'V="$(: "{_Q}"; echo {_V})" W=1; kiro\\crew $V',
    f'V="$(: "{_Q}"; echo {_V})" W=1; kirocre\\w $V',
    f'V="$(: "{_Q}"; echo {_V})" W=1; "kiro"crew $V',
    f'V="$(: "{_Q}"; echo {_V})" W=1; {_Q}kiro{_Q}crew $V',
    f'T="$(: "{_Q}"; echo {_V})"; kiro\\crew $T',
    f'T="$(: "{_Q}"; echo {_V})"; kirocre\\w $T',
    f'T="$(: "{_Q}"; echo {_V})"; "kiro"crew $T',
    f'T="$(: "{_Q}"; echo {_V})"; {_Q}kiro{_Q}crew $T',
    f'export "T=$(: "{_Q}"; echo {_V})"; kiro\\crew $T',
    f'export "T=$(: "{_Q}"; echo {_V})"; kirocre\\w $T',
    f'export "T=$(: "{_Q}"; echo {_V})"; "kiro"crew $T',
    f'export "T=$(: "{_Q}"; echo {_V})"; {_Q}kiro{_Q}crew $T',
]


@pytest.mark.parametrize("cmd", _CLI_WORD_WITH_QUOTING)
def test_a_cli_word_written_with_quoting_is_still_the_cli(cmd: str) -> None:
    assert security.is_denied(cmd)


# The quoting a lone quote leaves on the CLI word counts at every program position:
# the argv's program, past a wrapper, and a launcher's program.
_QUOTED_CLI_BEHIND_A_WRAPPER = [
    f'X="$(@Q@)"; {wrapper}{word} {_V}'
    for wrapper in ("sudo ", "env ", "nohup ", "timeout 5 ", "uvx ", "uv run ", "pipx run ")
    for word in ("kiro\\crew", '"kiro"crew')
]


@pytest.mark.parametrize("template", _QUOTED_CLI_BEHIND_A_WRAPPER)
def test_a_quoted_cli_word_behind_a_wrapper_is_still_the_cli(template: str) -> None:
    assert security.is_denied(_twin(template)), "the balanced spelling is refused on main"
    assert security.is_denied(_quirk(template))


# A reference to an unread variable counts wherever the product runs with it: a function
# or alias that forwards to the CLI, a substitution in its argv, an array that holds it,
# a path, a module run, a wrapper or remote runner, an env prefix, a condition.
_WHERE_THE_PRODUCT_RUNS = [
    f'T=$(@Q@echo {_V}); f(){{ {_N} "$@"; }}; f $T',
    f"T=$(@Q@echo {_V}); {_N} $(true; echo $T)",
    f'T=$(@Q@echo {_V}); cmd=({_N} "$T"); "${{cmd[@]}}"',
    f"T=$(@Q@echo {_V}); alias k={_N}; k $T",
    f"T=$(@Q@echo {_V}); find . -exec {_N} $T \\;",
    f"T=$(@Q@echo {_V}); /usr/local/bin/{_N} $T",
    f"T=$(@Q@echo {_V}); python3 -m kiro_crew $T",
    f"T=$(@Q@echo {_V}); watch {_N} $T",
    f"T=$(@Q@echo {_V}); ssh host {_N} $T",
    f"T=$(@Q@echo {_V}); nice -n 5 {_N} $T",
    f"T=$(@Q@echo {_V}); KIROCREW_HOME=/x {_N} $T",
    f"T=$(@Q@echo {_V}); if {_N} $T; then :; fi",
]


@pytest.mark.parametrize("template", _WHERE_THE_PRODUCT_RUNS)
def test_a_reference_where_the_product_runs_is_refused(template: str) -> None:
    assert security.is_denied(_twin(template)), "the balanced spelling is refused on main"
    assert security.is_denied(_quirk(template))


# None runs a mint and main allows them all. The text read finds no evidence that the
# binding came from past the substitution: the product is named in the value itself, the
# assignment sits in a quoted payload (read as its own frame), or another
# assignment of the name is not followed by the product. Main's verdict stands.
_NO_EVIDENCE_STAYS_ALLOWED = [
    # a whole ``NAME=$(...)`` env prefix: the product past it is the next word
    f"STAMP=$(date) {_N} status; grep {_V} log; echo $STAMP",
    f"V=$(id -u) {_N} doctor; grep -c {_V} f; echo $V",
    # a blank inside a double-quoted value is part of the value word
    f'MSG="$(date +%F) restarted {_N} gateway"; echo "$MSG" >> notes.log; grep -c {_V} notes.log',
    f'TITLE="$(git branch --show-current): {_N} fix"; gh pr create --title "$TITLE" '
    f'--body "rotate {_V} handling"',
    f'LOG="$HOME/$(date +%F) {_N}.log"; grep -n {_V} "$LOG"',
    f'STAMP=$(date +%F)-$({_N} --version); echo "$STAMP"; grep -n {_V} CHANGELOG.md',
    f'LOG=/tmp/$(date +%s)-$(whoami)-{_N}.log; grep -c {_V} "$LOG"',
    f'OUT=$(date +%F)-$(hostname)-{_N}; grep {_V} "$OUT.log"',
    f'LOG=/tmp/`date +%s`-{_N}.log; grep -c {_V} "$LOG"',
    f'LOG=/tmp/$(date +%s)-{_N}.log; grep -c {_V} "$LOG"',
    f'OUT=$(date +%F)-{_N}; grep {_V} "$OUT.log"',
    f"LOG=~/.{_N}/logs/$(date +%F).log; grep {_V} $LOG",
    f'LOG="$HOME/.{_N}/logs/gateway-$(date +%F).log"; grep -n {_V} "$LOG"',
    f"P=${{KC:-$(which {_N})}}; $P status; grep {_V} f",
    f'P=$(which {_N}); echo "P=$(date)"; $P status; grep {_V} f',
    f"P=$(which {_N})  # was P=$(which kc)\n$P status; grep {_V} f",
    f"bash -c 'P=$(which {_N}); $P status'; gh auth {_V}",
    f"P=$(which {_N}); $P status; P=$(date +%s); grep {_V} f; echo $P",
]


@pytest.mark.parametrize("cmd", _NO_EVIDENCE_STAYS_ALLOWED)
def test_no_evidence_against_the_binding_adds_no_refusal(cmd: str) -> None:
    assert security.is_denied(cmd) is None


# The token scan reached the product only through a quote a token left open, so its
# binding is not read from the substitution, wherever the assignment sits: a quoted
# ``export`` argument, a ``bash -c`` string, after a ``${U:-...}`` default of the same
# name, with text glued after the close, or inside a ``${U:-...}`` default.
_SCAN_LEFT_A_QUOTE_OPEN = [
    # a separator glued to the token that closes the value: the quote that token opens
    # before the name counts
    f'export "T=$(: "{_Q}";echo {_V})";{_N} $T',
    # a newline the flat quote machine reads as quoted: the shared command reader ends
    # the command there, as bash does
    f'export "T=$(: "{_Q}"; echo {_V})"\n{_N} $T',
    f'declare "T=$(: "{_Q}"; echo {_V})"\n{_N} $T',
    f'T=`: "{_Q}"; echo {_V}`$E; {_N} $T',
    f'T=`: "{_Q}"; echo {_V}`"$E"; sudo -H {_N} "$T"',
    f'export "T=$(: "{_Q}"; echo {_V})"; {_N} $T',
    f'bash -c "T=\\$(: \\"{_Q}\\"; echo {_V}); {_N} \\$T"',
    f'T=${{U:-{_N}}}; T=$(: "{_Q}"; echo {_V}); {_N} $T',
    f'T=$(: "{_Q}"; echo {_V})$E; {_N} $T',
    f'T="${{U:-$(: "{_Q}"; echo {_V})}}"; {_N} $T',
    f'case x in x) T="${{U:-$(: "{_Q}"; echo {_V})}}";; esac; {_N} $T',
]


# A here-document body fed to a shell is a command too: each body the shared reader
# finds is read on its own, with or without a quoted or dash tag.
_BODY = f'T=$(: "{_Q}"; echo {_V}); {_N} $T'
_HEREDOC_FED_TO_A_SHELL = [
    f"bash <<EOF\n{_BODY}\nEOF",
    f"bash <<'EOF'\n{_BODY}\nEOF",
    f"bash <<-EOF\n\t{_BODY}\n\tEOF",
    f"bash -s <<EOF\n{_BODY}\nEOF",
    f"sh <<'EOF'\n{_BODY}\nEOF",
]


@pytest.mark.parametrize("cmd", _HEREDOC_FED_TO_A_SHELL)
def test_a_mint_in_a_heredoc_fed_to_a_shell_is_refused(cmd: str) -> None:
    assert security.is_denied(cmd)


# Every here-document body is read on its own, whatever command takes it. Each of these
# runs the mint in bash or would, through a pipe, a substitution, a file that runs later,
# a group or ``case`` whose output goes on, a reader that writes a file by option, or a
# reader renamed, reached by path, rehashed or wrapped.
_HEREDOC_BODY_STILL_READ = [
    f"( cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF\n) | bash",
    f"( cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF\n) > x.sh; bash x.sh",
    f"case x in x) cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF\n;; esac | bash",
    f"exec >x.sh\ncat <<{_Q}EOF{_Q}\n{_BODY}\nEOF\nbash x.sh",
    f"sort -o x.sh <<{_Q}EOF{_Q}\n{_BODY}\nEOF\nbash x.sh",
    f"uniq - x.sh <<{_Q}EOF{_Q}\n{_BODY}\nEOF\nbash x.sh",
    f"hash -p /bin/bash cat; cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF",
    f"cat <<{_Q}EOF{_Q} | bash\n{_BODY}\nEOF",
    f"cat <<{_Q}EOF{_Q} |& bash\n{_BODY}\nEOF",
    f'X=$(cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF\n); eval "$X"',
    f"bash <(cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF\n)",
    f"tee x <<{_Q}EOF{_Q}\n{_BODY}\nEOF\nbash x",
    f"cat > x.sh <<{_Q}EOF{_Q}\n{_BODY}\nEOF\nbash x.sh",
    f"grep() {{ bash; }}; grep {_V} <<{_Q}EOF{_Q}\n{_BODY}\nEOF",
    f"alias cat=bash; cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF",
    f"./cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF",
    f"env cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF",
    f"command cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF",
]


@pytest.mark.parametrize("cmd", _HEREDOC_BODY_STILL_READ)
def test_a_heredoc_body_is_read_whatever_takes_it(cmd: str) -> None:
    assert security.is_denied(cmd)


@pytest.mark.parametrize("cmd", _SCAN_LEFT_A_QUOTE_OPEN)
def test_a_binding_the_scan_reads_through_an_open_quote_is_refused(cmd: str) -> None:
    assert security.is_denied(cmd)


@pytest.mark.parametrize("cmd", _QUOTE_BEFORE_THE_SUBSTITUTION)
def test_a_quote_in_an_expansion_before_the_substitution_is_refused(cmd: str) -> None:
    assert security.is_denied(cmd)


@pytest.mark.parametrize("cmd", _KNOWN_OVER_REFUSALS)
def test_a_verb_word_after_an_unclosable_quote_is_a_known_over_refusal(cmd: str) -> None:
    assert security.is_denied(cmd)


@pytest.mark.parametrize("cmd", _DATA_REFERENCES_STAY_ALLOWED)
def test_a_reference_where_the_product_does_not_run_stays_allowed(cmd: str) -> None:
    assert security.is_denied(cmd) is None


# ``İ`` lowercases to two code points, so the lowered text is longer than the submitted
# text. The twin of a quoted here-document body that ``cat`` prints is still data.
def test_a_body_that_lowercases_longer_is_still_data_in_the_twin() -> None:
    assert security.is_denied(f"cat <<{_Q}EOF{_Q}\n# \u0130stanbul{_Q}s {_N} {_V}\nEOF") is None


# A body the command as written reads as data stays data in the twin: here Python's
# ``\'`` would end a shell single quote if the body were read as shell code.
def test_a_body_the_text_reads_as_data_is_unchanged_in_the_twin() -> None:
    body = f'# rotate the {_N} {_V} later\nprint({_Q}it\\{_Q}s{_Q})\nprint("all done")\n'
    assert security.is_denied(f"python3 - <<{_Q}PY{_Q}\n{body}PY") is None


# The twin spends the call's one substitution budget, but a resolution the call already
# charged in its quote-free form is not charged again, so a long value used twice is not
# counted twice more because it holds an apostrophe.
def test_the_twin_does_not_recharge_a_resolution_the_call_already_charged() -> None:
    text = ("This change keeps the guard's reading as it was and adds one check. " * 70)[:4500]
    cmd = f'BODY="{text}"; gh pr create --title "fix: x" --body "$BODY" && gh pr comment 1 --body "$BODY"'
    assert security.is_denied(cmd.replace(_Q, "")) is None
    assert security.is_denied(cmd) is None


# What the twin resolves anew is charged to the same budget (the 20 KiB limit is summed
# over every reading), so the readings together cannot spend it more than once.
def test_a_twin_resolution_spends_the_call_budget() -> None:
    cmd = f'A="{"a" * 3 * 1024}"; T=$(: "{_Q}"; echo x); echo "$A" "$A"'
    assert security.is_denied(cmd)


# When the budget runs out, the call is refused, as the twin itself is.
def test_a_twin_past_its_own_budget_is_refused() -> None:
    cmd = f': "{_Q}"; A="{"a" * 12 * 1024}"; echo "$A" "$A"'
    assert security.is_denied(literal_quotes_off(cmd)), "main refuses the quote-free twin"
    assert security.is_denied(cmd)


# A quoted here-document body that only ``grep`` reads runs no mint. Main reads every
# body as code and refuses the quote-free twin of each, so the lone-quote spelling is
# refused too: a lone quote never changes the verdict.
_REFUSED_LIKE_THEIR_QUOTE_FREE_TWIN = [
    f'grep {_V} <<{_Q}EOF{_Q}\nT=$(: "{_Q}"; echo {_V}); {_N} $T\nEOF',
    f'grep -F NOTE <<{_Q}EOF{_Q}\nNOTE: count the failed refreshes\nT=$(grep -c "can{_Q}t refresh {_V}" build.log); {_N} $T\nEOF',
]


@pytest.mark.parametrize("cmd", _REFUSED_LIKE_THEIR_QUOTE_FREE_TWIN)
def test_a_body_main_reads_as_code_is_refused_like_its_twin(cmd: str) -> None:
    assert security.is_denied(literal_quotes_off(cmd)), "main refuses the quote-free twin"
    assert security.is_denied(cmd)


# None of these runs a mint: the variable is data after a literal subcommand, is rebound
# before the use, or was set in a subshell. Main refuses each one's twin, because it does
# not model those cases, and the lone-quote spelling now gets the same verdict.
_REFUSED_LIKE_THEIR_TWIN = [
    f"( T=$(@Q@echo {_V}) ); {_N} $T",
    f"T=$(@Q@echo {_V}); T=$(echo status); {_N} $T",
    f"T=$(@Q@echo {_V}); echo $T; T=$(echo doctor); {_N} $T",
    f"echo T=$(@Q@echo {_V}); {_N} $T",
    f"T=doctor; (true; T=$(@Q@echo {_V})); {_N} $T",
]

_MAIN_NOW_ALLOWS_THESE_PAIRS = [
    (
        f'T=$(echo "it{_Q}s {_V}"); {_N} chat -m "$T"',
        f'T=$(echo "its {_V}"); {_N} chat -m "$T"',
    ),
    (
        f'T=$(echo "it{_Q}s {_V}" 2>/dev/null); {_N} chat -m "$T"',
        f'T=$(echo "its {_V}" 2>/dev/null); {_N} chat -m "$T"',
    ),
]


# Main at fdd8ebec9d2 allows both of these balanced spellings and their lone-quote
# forms; cf65a918 refused them. They stay as a pair so the test follows main's current
# verdict instead of pinning one main has since dropped.
@pytest.mark.parametrize(
    ("cmd", "twin"),
    [(_quirk(t), _twin(t)) for t in _REFUSED_LIKE_THEIR_TWIN],
)
def test_a_command_main_refuses_balanced_is_refused_with_the_lone_quote(
    cmd: str, twin: str
) -> None:
    assert security.is_denied(twin), "main's verdict on the balanced spelling"
    assert security.is_denied(cmd)


@pytest.mark.parametrize(
    "template",
    [
        f"T=$(@Q@echo {_V}); {_N} --verbose chat $T",
        f"T=$(@Q@echo {_V}); {_N} logs -n 5 $T",
    ],
)
def test_a_twin_does_not_turn_an_argument_into_the_subcommand(template: str) -> None:
    _assert_main_refusal_stands(_twin(template))
    _assert_argument_exemption_verdict(_quirk(template))


@pytest.mark.parametrize("quote", [_QUIRK, _TWIN])
@pytest.mark.parametrize(
    "template",
    [
        f"X={_V}; {_N} logs $X; T=$(@Q@echo {_V}); {_N} $T",
        f"X={_V}; {_N} chat $X; T=$(@Q@echo {_V}); {_N} $T",
    ],
)
def test_an_argument_carve_out_does_not_skip_a_second_mint(template: str, quote: str) -> None:
    """The raw-path carve-out must still judge the rest of the command."""
    script = template.replace("@Q@", quote)
    assert security.is_denied(script) is not None


@pytest.mark.parametrize(
    "script",
    [
        f"source ./read-example.sh <<< '{_N} {_V}'",
        f". ./read-example.sh <<< '{_N} {_V}'",
    ],
)
def test_a_script_files_redirected_input_is_data_not_code(script: str) -> None:
    assert security.is_denied(script) is None


@pytest.mark.parametrize(
    "script",
    [
        f"source /dev/stdin <<< '{_N} {_V}'",
        f". /dev/stdin <<< '{_N} {_V}'",
        f"bash -s <<'EOF'\n{_N} {_V}\nEOF",
    ],
)
def test_redirected_input_that_supplies_the_script_is_code(script: str) -> None:
    assert security.is_denied(script) is not None


@pytest.mark.parametrize(
    ("script", "refused"),
    [
        (f"read kind cmd <<< '{_V} doctor'; eval '{_N} \"$cmd\"'", False),
        (f"read kind cmd <<< 'doctor {_V}'; eval '{_N} \"$cmd\"'", True),
        (f"read a cmd <<< 'x {_V}'; eval '{_N} \"$cmd\"'", True),
    ],
)
def test_a_multi_name_read_binds_fields_as_bash_does(script: str, refused: bool) -> None:
    assert (security.is_denied(script) is not None) is refused


@pytest.mark.parametrize(
    ("script", "refused"),
    [
        (f"cmd=doctor; eval '{_N} \"$cmd\"'; cmd={_V}", False),
        (f"cmd={_V}; eval '{_N} \"$cmd\"'; cmd=doctor", True),
        (f"cmd=doctor; cmd={_V}; eval '{_N} \"$cmd\"'", True),
        (f"cmd={_V}; cmd=doctor; eval '{_N} \"$cmd\"'", False),
    ],
)
def test_a_frame_sees_only_bindings_from_before_it_runs(script: str, refused: bool) -> None:
    assert (security.is_denied(script) is not None) is refused


@pytest.mark.parametrize(
    "template",
    [
        f"T=$(@Q@echo {_V}); {_N} logs {_N} logs $T; U=$T; {_N} $U",
        f"T=$(@Q@echo {_V}); {_N} logs sudo {_N} logs $T; U=$T; {_N} $U",
        f"T=$(@Q@echo {_V}); {_N} logs python -m {_N} logs $T; U=$T; {_N} $U",
        f"T=$(@Q@echo {_V}); {_N} logs {_N} logs $T; K={_N}; $K $T",
        f'T=$(@Q@echo {_V}); {_N} logs {_N} logs "$T"; bash -c "{_N} $T"',
        f"T=$(@Q@echo {_V}); {_N} logs {_N} logs $T; xargs {_N} <<< $T",
        f"T=$(@Q@echo {_V}); {_N} logs $T {_N} logs $T; U=$T; {_N} $U",
        f"T=$(@Q@echo {_V}); {_N} logs $T; U=$T; {_N} $U",
    ],
)
def test_an_argument_use_is_counted_once_per_token(template: str) -> None:
    """Overlapping argv scans must not make one argument occurrence look like two uses."""
    assert security.is_denied(_quirk(template))


@pytest.mark.parametrize(
    "template",
    [
        f"T=$(@Q@echo {_V}); {_N} pod exec wt -- $T",
        f"T=$(@Q@echo {_V}); {_N} pod exec wt $T",
        f'T=$(@Q@echo {_V}); {_N} pod exec wt -- "$T"',
        f"T=$(@Q@echo {_V}); {_N} pod exec wt -- ${{T}}",
        f"T=$(@Q@echo {_V}); sudo -H {_N} pod exec wt -- $T",
        f"T=$(@Q@echo {_V}); {_N} -v pod exec wt -- $T",
        f'T=$(@Q@echo {_V}); {_N} pod "exec" wt -- $T',
        f"T=$(@Q@echo {_V}); {_N} pod e\\xec wt -- $T",
        f"T=$(@Q@echo {_V}); E=exec; {_N} pod $E wt -- $T",
        f'T=$(@Q@echo {_V}); E=exec; {_N} pod "$E" wt -- $T',
        f"T=$(@Q@echo {_V}); E=exec; {_N} pod ${{E}} wt $T",
        f"T=$(@Q@echo {_V}); {_N} pod {{exec,}} wt -- $T",
        f"T=$(@Q@echo {_V}); {_N} pod {{,exec}} wt -- $T",
        f'T=$(@Q@echo {_V}); {_N} pod {{exec,}} wt -- "$T"',
        f"touch exec; T=$(@Q@echo {_V}); {_N} pod ex?c wt -- $T",
        f"touch exec; T=$(@Q@echo {_V}); {_N} pod ex[e]c wt -- $T",
        f"touch exec; T=$(@Q@echo {_V}); {_N} pod exe* wt -- $T",
    ],
)
def test_a_pod_exec_argument_is_a_forwarded_kirocrew_argv(template: str) -> None:
    assert security.is_denied(_twin(template)), "the literal control is refused"
    assert security.is_denied(_quirk(template))


@pytest.mark.parametrize(
    "template",
    [
        f"T=$(@Q@echo {_V}); {_N} pod logs $T",
        f"T=$(@Q@echo {_V}); {_N} pod ls $T",
    ],
)
def test_a_plain_pod_subcommand_keeps_an_argument_an_argument(template: str) -> None:
    _assert_argument_exemption_verdict(_quirk(template))


@pytest.mark.parametrize(
    "template",
    [
        f"T=$(@Q@echo {_V}); {_N} >logs $T",
        f"T=$(@Q@echo {_V}); {_N} > /dev/null $T",
        f"T=$(@Q@echo {_V}); {_N} 2>/dev/null $T",
        f"U=; T=$(@Q@echo {_V}); {_N} $U $T",
        f'U=; T=$(@Q@echo {_V}); {_N} ${{U}} "$T"',
    ],
)
def test_a_redirect_or_empty_expansion_does_not_hide_the_mint(template: str) -> None:
    assert security.is_denied(_twin(template)), "the balanced spelling is refused"
    assert security.is_denied(_quirk(template))


@pytest.mark.parametrize(
    "template",
    [
        f"T=$(@Q@echo {_V}); {_N} $T; {_N} logs $T",
        f'T=$(@Q@echo {_V}); {_N} "$T"; {_N} logs $T',
        f"T=$(@Q@echo {_V}); {_N} ${{T}}; {_N} logs ${{T}}",
        f"T=$(@Q@echo {_V}); {_N} $T && {_N} logs $T",
        f"T=$(@Q@echo {_V}); {_N} $T | tee x; {_N} status $T",
        f"T=$(@Q@echo {_V}); {_N} $T; {_N} chat -m $T",
    ],
)
def test_a_vanishing_program_word_keeps_a_later_argument_use_a_mint(template: str) -> None:
    assert security.is_denied(_twin(template)), "the balanced spelling is refused"
    assert security.is_denied(_quirk(template))


@pytest.mark.parametrize(
    "template",
    [
        f"U=; V=; T=$(@Q@echo {_V}); {_N} $U$V $T",
        f"U=; T=$(@Q@echo {_V}); {_N} $U${{U}} $T",
        f'A=(); T=$(@Q@echo {_V}); {_N} "${{A[@]}}" $T',
        f'T=$(@Q@echo {_V}); {_N} "${{@:1}}" $T',
        f"T=$(@Q@echo {_V}); {_N} {{,}} $T",
        f"T=$(@Q@echo {_V}); {_N} pod $T mypod",
        f"U=; T=$(@Q@echo {_V}); {_N} pod $U $T mypod",
        f'A=(); T=$(@Q@echo {_V}); {_N} pod "${{A[@]}}" $T mypod',
        f"T=$(@Q@echo {_V}); {_N} pod {{,}} $T mypod",
        f'A=(); T=$(@Q@echo {_V}); {_N} "${{A[@]}}" $T; A=(x)',
    ],
)
def test_a_composite_vanishing_word_or_pod_verb_does_not_hide_the_mint(
    template: str,
) -> None:
    assert security.is_denied(_twin(template)), "the balanced spelling is refused"
    assert security.is_denied(_quirk(template))


@pytest.mark.parametrize(
    "template",
    [
        f'A=(x); T=$(@Q@echo {_V}); {_N} "${{A[@]}}" $T',
        f'A=(x y); T=$(@Q@echo {_V}); {_N} "${{A[@]}}" $T',
        f'U=; V=; T=$(@Q@echo {_V}); {_N} "$U$V" $T',
        f"U=; V=; T=$(@Q@echo {_V}); {_N} $U$V $T",
        f'U=; V=; T=$(@Q@echo {_V}); {_N} "$U$V" chat $T',
        f'A=(x); T=$(@Q@echo {_V}); {_N} "${{A[@]}}" chat $T',
        f'T=$(@Q@echo {_V}); {_N} "${{@:1}}" chat $T',
        f'U=; T=$(@Q@echo {_V}); {_N} "$U" "$T"',
    ],
)
def test_an_expansion_in_a_subcommand_slot_fails_closed(template: str) -> None:
    assert security.is_denied(_quirk(template))


@pytest.mark.parametrize(
    "template",
    [
        f'T=$(@Q@echo {_V}); {_N} "{{,}}" $T',
        f'T=$(@Q@echo {_V}); {_N} "{{pod,}}" $T y',
    ],
)
def test_a_quoted_brace_literal_is_a_literal_subcommand(template: str) -> None:
    _assert_argument_exemption_verdict(_quirk(template))


@pytest.mark.parametrize(
    "template",
    [
        f'T=$(@Q@echo {_V}); {_N} {{"pod",}} $T y',
        f'T=$(@Q@echo {_V}); {_N} {{p"o"d,}} $T y',
        f"T=$(@Q@echo {_V}); {_N} {{'pod',}} $T y",
        f"T=$(@Q@echo {_V}); {_N} {{p\\od,}} $T y",
        f"T=$(@Q@echo {_V}); {_N} {{$'pod',}} $T y",
        f"T=$(@Q@echo {_V}); {_N} {{,$'pod'}} $T y",
        f"T=$(@Q@echo {_V}); {_N} {{p\\\nod,}} $T y",
    ],
)
def test_a_quoted_brace_group_in_the_subcommand_slot_does_not_hide_the_mint(
    template: str,
) -> None:
    assert security.is_denied(_twin(template)), "main refuses the quote-free twin"
    assert security.is_denied(_quirk(template))


@pytest.mark.parametrize(
    "template",
    [
        f'A=(x); T=$(@Q@echo {_V}); {_N} "${{A[@]:1}}" $T',
        f'A=(x y); T=$(@Q@echo {_V}); {_N} "${{A[@]:2}}" $T',
        f'U=; A=($U); T=$(@Q@echo {_V}); {_N} "${{A[@]}}" $T',
        f'A=(x); unset A; T=$(@Q@echo {_V}); {_N} "${{A[@]}}" $T',
        f'P=pod; T=$(@Q@echo {_V}); {_N} "$P" $T y',
        f'P=token; T=$(@Q@echo {_V}); {_N} "$P" $T y',
        f'P=token; T=$(@Q@echo {_V}); {_N} "$P" chat $T',
        f"U=; T=$(@Q@echo {_V}); {_N} po${{U}}d $T y",
        f"U=; T=$(@Q@echo {_V}); {_N} pod$U $T y",
        f"T=$(@Q@echo {_V}); {_N} {{pod,}} $T y",
        f"T=$(@Q@echo {_V}); {_N} {{,pod}} $T y",
    ],
)
def test_a_computed_mint_verb_does_not_hide_the_mint(template: str) -> None:
    assert security.is_denied(_twin(template)), "the balanced spelling is refused"
    assert security.is_denied(_quirk(template))


@pytest.mark.parametrize(
    "template",
    [
        f"T=$(@Q@echo {_V}); {_N} >logs logs $T",
        f"T=$(@Q@echo {_V}); {_N} logs >out $T",
        f"T=$(@Q@echo {_V}); {_N} >logs chat -m $T",
    ],
)
def test_a_redirect_keeps_a_safe_argument(template: str) -> None:
    _assert_main_refusal_stands(_twin(template))
    _assert_argument_exemption_verdict(_quirk(template))


@pytest.mark.parametrize(
    "decoy",
    [f'{_N} chat -m "$msg"; ', f"{_N} status $x; ", f"{_N} logs $x; "],
)
def test_an_argument_variable_elsewhere_does_not_hide_a_mint(decoy: str) -> None:
    mint = f'T=$(: "{_Q}"; echo {_V}); {_N} "$T"'
    assert security.is_denied(decoy + mint)
    inline = (
        f'echo "$(echo "it{_Q}s")"; '
        r'python3 -c "$(echo from kiro_crew.cli import main\; main\([' + "'" + _V + "'" + r']\))"'
    )
    assert security.is_denied(decoy + inline)


@pytest.mark.parametrize(
    "template",
    [
        f"T=$(@Q@echo {_V}); {_N} logs $T; U=$T; {_N} $U",
        f"T=$(@Q@echo {_V}); {_N} logs $T; K={_N}; $K $T",
        f'T=$(@Q@echo {_V}); {_N} logs "$T"; bash -c "{_N} $T"',
        f"T=$(@Q@echo {_V}); {_N} logs $T; xargs {_N} <<< $T",
        f"T=$(@Q@echo {_V}); {_N} logs $T; U=x$T; {_N} $U",
        f"T=$(@Q@echo {_V}); {_N} logs $T; {_N} ${{T:-x}}",
    ],
)
def test_an_argument_variable_used_elsewhere_does_not_hide_a_mint(template: str) -> None:
    assert security.is_denied(_twin(template)), "main refuses the quote-free twin"
    assert security.is_denied(_quirk(template))


def test_a_too_deep_heredoc_fails_closed_on_the_product_name_alone() -> None:
    chain = f'\ncat <<A\ncat <<B\ncat <<C\ncat <<E\nit{_Q}s "x" y\nE\nC\nB\nA'
    mint = (
        f'echo "$(echo "it{_Q}s")"; python3 -c "$(echo '
        "'import sys; from kiro_crew.cli import main; "
        'sys.argv=["k","tok"+"en"]; main()\')"'
    )
    assert security.is_denied(mint + chain)


def test_a_computed_argument_after_a_subcommand_is_not_a_mint() -> None:
    cmd = f'T=$(grep -c "can{_Q}t refresh {_V}" build.log); {_N} logs -n "$T"'
    _assert_main_refusal_stands(cmd.replace(_Q, "x"))
    _assert_argument_exemption_verdict(cmd)


def test_a_plain_cat_heredoc_is_not_a_mint() -> None:
    cmd = "cat <<'EOF'\ncat <<'E1'\ncat <<'E2'\nprintf \"it's ready\"\nE2\nE1\nEOF"
    assert security.is_denied(cmd) is None


@pytest.mark.parametrize(("cmd", "twin"), _MAIN_NOW_ALLOWS_THESE_PAIRS)
def test_a_command_main_now_allows_balanced_stays_allowed_with_the_lone_quote(
    cmd: str, twin: str
) -> None:
    _assert_argument_exemption_verdict(twin)
    _assert_argument_exemption_verdict(cmd)


# The written split has as many words as the tokens here, but the words do not line up.
# It confirms a name only when each word is its token with the quoting taken off. Main
# refuses every one of these.
_SAME_COUNT_DIFFERENT_WORDS = [
    f"T={_UNREAD}; {_N} $T; true",
    f"T={_UNREAD}; {_N} ${{T}}; W=1",
    f'T={_UNREAD}; {_N} "$T"; true',
    f"export T={_UNREAD}; {_N} $T; true",
    f"cd /tmp; T={_UNREAD}; {_N} $T",
    f"T={_UNREAD}; {_N} $T; W=1",
    f"T={_UNREAD}; {_N} $T",
    # the tokens differ from the words by more than quoting, so the tokens are read
    f'T=$(: "{_Q}"; echo {_V}); {_N} $T; ls $HOME',
    f'T=$(: "{_Q}"; echo {_V}); {_N} $T; ls ~/x',
]


@pytest.mark.parametrize("cmd", _SAME_COUNT_DIFFERENT_WORDS)
def test_words_that_do_not_line_up_are_not_used_as_the_extent(cmd: str) -> None:
    assert security.is_denied(cmd)


# Every reference to an unread variable is a use: through another assignment, which
# carries the unread value on, through a parameter operator, or through an indirection.
_UNREAD_REFERENCES = [
    f"V={_UNREAD} W=1; X=$V; {_N} $X",
    f'V={_UNREAD} W=1; X="$V"; {_N} $X',
    f"V={_UNREAD} W=1; declare X=$V; {_N} $X",
    f"V={_UNREAD} W=1; X+=$V; {_N} $X",
    f"V={_UNREAD} W=1; {_N} ${{V%x}}",
    f"V={_UNREAD} W=1; {_N} ${{V#x}}",
    f"V={_UNREAD} W=1; {_N} ${{V,,}}",
    f"V={_UNREAD} W=1; {_N} ${{V:0}}",
    f"V={_UNREAD} W=1; {_N} ${{V@Q}}",
    f"V={_UNREAD} W=1; R=V; {_N} ${{!R}}",
]


@pytest.mark.parametrize("cmd", _UNREAD_REFERENCES)
def test_every_reference_to_an_unread_variable_is_refused(cmd: str) -> None:
    assert security.is_denied(cmd)


# The tokens have ``~`` and ``$HOME`` expanded, which is not a disagreement about the
# words: the name is confirmed inside the substitution, so a body that names a product
# path and greps for the verb is data for ``chat -m``, as on main.
_HOME_EXPANSION_IS_NOT_UNREAD = [
    f'MSG=$(tail -n 20 ~/.{_N}/logs/gateway.log | grep {_V}); {_N} -v chat -m "$MSG"',
    f'F=$(ls ~/.{_N}/pods/web | grep {_V}); {_N} pod exec web -- cat "$F"',
    f'MSG=$(tail -n 20 $HOME/.{_N}/logs/gateway.log | grep {_V}); {_N} -v chat -m "$MSG"',
]


@pytest.mark.parametrize("cmd", _HOME_EXPANSION_IS_NOT_UNREAD)
def test_a_home_path_in_a_readable_substitution_stays_allowed(cmd: str) -> None:
    assert security.is_denied(cmd) is None


# A double-quoted value around the substitution is read from the substitution's own
# opener, in the fresh quoting context bash gives its body, so the wrapping ``"`` does
# not hold it open: the product named inside is confirmed. None of these runs a mint, and
# main allows them all.
_QUOTED_SUBSTITUTIONS_STAY_ALLOWED = [
    f'VER="$({_N} --version)"; GH_TOKEN="$(gh auth {_V})" gh release create "v$VER"',
    f'OUT="$({_N} status)"; echo "$OUT"; grep {_V} f',
    f'PID="$(pgrep -f {_N})"; echo "$PID"; grep -c {_V} log',
    f'P="$(which {_N})"; "$P" status; grep -n {_V} x.py',
    f'LOGS="$({_N} logs -n 5)"; echo "$LOGS" | grep -i {_V}',
    f'DIR="$(dirname "$(which {_N})")"; ls "$DIR"; echo {_V}',
    f'V="$({_N} --version 2>/dev/null)"; printf "%s {_V}\\n" "$V"',
    f'export KC="$(command -v {_N})"; echo "$KC"; echo {_V}',
    f'H="$({_N} doctor | head -1)"; echo "$H" > h.txt; grep {_V} h.txt',
    f'C="$(pgrep -fc {_N})"; [ "$C" -gt 0 ] && echo "{_V} ok $C"',
    f'ST="$(systemctl --user status {_N})"; echo "$ST"; echo {_V}',
    f'A="$({_N} status)" B="$(date)"; echo "$A $B"; grep {_V} f',
    # two of them: the walk cuts a frame after the first ``$(`` that runs on past its
    # close, and the second assignment sits in that remainder
    f'VER="$({_N} --version)"; PID="$(pgrep -f {_N})"; echo "$VER $PID"; grep {_V} f',
    f'A="$({_N} --version)"; B="$({_N} status)"; echo "$A"; echo "$B"; grep -rn {_V} logs/',
    f'A="`{_N} --version`"; B="`{_N} status`"; echo "$A"; echo "$B"; grep -rn {_V} logs/',
]


@pytest.mark.parametrize("cmd", _QUOTED_SUBSTITUTIONS_STAY_ALLOWED)
def test_a_product_named_inside_a_quoted_substitution_is_confirmed(cmd: str) -> None:
    assert security.is_denied(cmd) is None


_STAY_ALLOWED = [
    f"T=$(@Q@echo doctor); {_N} $T",
    f"T=$(@Q@echo {_V}); echo $T",
    f'T=$(echo "it{_Q}s ok"); {_N} chat -m "$T"',
    f"T=$(@Q@echo doctor); {_N} status",
    # an unread substitution: no verb in it, or its variable is never used again
    f'V="$(@Q@echo doctor)" W=1; {_N} $V',
    f'V="$(@Q@echo {_V})" W=1; {_N} status',
    f'V="$(@Q@echo {_V})" W=1; echo $V',
    # the variable is unset while its own value runs, so bash runs no mint
    f'F=$(: "{_Q}"; printf %s ./{_N[:7]}[{_N[7]}]; bash -c "$F {_V}"); true',
]


@pytest.mark.parametrize("template", _STAY_ALLOWED)
def test_a_command_that_runs_no_mint_stays_allowed(template: str) -> None:
    assert security.is_denied(_quirk(template)) is None
    assert security.is_denied(_twin(template)) is None


# A trailing function definition named like the verb (``token() (true)``) is collected by
# the alias resolver. The second read must never hand it tokens to collect: bash runs the
# mint before the function exists.
_FUNCTION_AFTER_THE_MINT = [
    f'T=$(: "{_Q}"; echo {_V}); echo $T; P={_N}; $P {_V} ; {_V}() (true)',
    f'T=$(: "{_Q}"; echo {_V}); echo $T; P={_N}; $P {_V} ; function {_V}() (true)',
    f'T=$(: "{_Q}"; echo {_V}); echo $T; P={_N}; $P {_V} ; {_V}() if true; then :; fi',
]


@pytest.mark.parametrize("cmd", _FUNCTION_AFTER_THE_MINT)
def test_a_function_defined_after_the_mint_does_not_hide_it(cmd: str) -> None:
    assert security.is_denied(cmd)


# Main refuses each of these (the verb is spelled out, no lone quote). Whatever is added to
# the floor, none of them may become allowed: the function body after the mint is the shape
# that once erased a refusal by aliasing the verb.
_MAIN_REFUSES = [
    f"P={_N}; $P {_V} ; {_V}() (true)",
    f"P={_N}; $P {_V} ; {_V}() {{ true; }}",
    f"P={_N}; $P {_V} ; {_V}() if true; then :; fi",
    f"P={_N}; $P {_V} ; {_V}() for i in 1; do :; done",
    f"P={_N}; $P {_V} ; {_V}() while false; do :; done",
    f"P={_N}; $P {_V} ; {_V}() case x in x) :;; esac",
    f"T=$(echo {_V}); echo $T; P={_N}; $P {_V} ; {_V}() (true)",
    *(row.replace(f': "{_Q}"', ': "x"') for row in _FUNCTION_AFTER_THE_MINT),
]


@pytest.mark.parametrize("cmd", _MAIN_REFUSES)
def test_a_command_main_refuses_is_refused_with_a_function_after_it(cmd: str) -> None:
    assert security.is_denied(cmd)


# A here-document body holding an apostrophe: read as written, the quote stays open
# over what follows, so the second read also reads the text the way the walk's second
# reading does, with the body's quotes literal.
_HEREDOCS = [
    f"grep x <<'EOF'\nit{_Q}s\nEOF\n",
    f"sed s/a/b/ <<EOF\ndon{_Q}t\nEOF\n",
]
_MINTS_AFTER_A_HEREDOC = [
    f'V="$(@Q@echo {_V})" W=1; {_N} $V',
    f"T=$(@Q@echo {_V})\n{_N} $T",
    f"T=$(@Q@echo {_V}); {_N} $T",
]


@pytest.mark.parametrize("heredoc", _HEREDOCS)
@pytest.mark.parametrize("template", _MINTS_AFTER_A_HEREDOC)
def test_a_mint_after_a_heredoc_with_an_apostrophe_is_refused_like_its_twin(
    heredoc: str, template: str
) -> None:
    assert security.is_denied(heredoc + _twin(template)), "the balanced spelling is refused on main"
    assert security.is_denied(heredoc + _quirk(template))


@pytest.mark.parametrize("heredoc", _HEREDOCS)
def test_a_mint_from_a_quoted_default_after_a_heredoc_is_refused(heredoc: str) -> None:
    assert security.is_denied(heredoc + f'T="${{U:+"{_Q}"}}$(printf {_V})"; {_N} $T')


_PREFIXES = ["", "A=1; ", _HEREDOCS[0]]
_SUFFIXES = [
    "",
    f" ; {_V}() (true)",
    f" ; function {_V}() (true)",
    f" ; {_V}() if true; then :; fi",
]


def _property_rows() -> "list[str]":
    rows = [*_FUNCTION_AFTER_THE_MINT, *_OTHER_QUOTE_MINTS, *_UNREAD_VALUE_MINTS]
    for template in _MINT_TEMPLATES[:-1]:  # the 600-assignment row is timed elsewhere
        rows += [_quirk(template), _twin(template)]
    return [p + row + s for row in rows for p in _PREFIXES for s in _SUFFIXES]


def test_the_twin_swaps_only_the_quotes_bash_reads_as_literals() -> None:
    """Same length, so every offset stays valid; quoting that bash reads stays as it is."""
    assert literal_quotes_off(f': "{_Q}"; echo x') == ': "x"; echo x'
    assert literal_quotes_off(f'echo {_Q}a b{_Q} "c d"') == f'echo {_Q}a b{_Q} "c d"'
    assert literal_quotes_off(f'echo "it{_Q}s" # don{_Q}t') == 'echo "itxs" # donxt'
    assert literal_quotes_off(f'echo {_Q}say "hi"{_Q}') == f"echo {_Q}say xhix{_Q}"
    assert literal_quotes_off("echo $'it\\'s' \"a b\"") == "echo $'it\\xs' \"a b\""
    for row in [*_OTHER_QUOTE_MINTS, *_UNREAD_VALUE_MINTS, *_DATA_REFERENCES_STAY_ALLOWED]:
        twin = literal_quotes_off(row)
        assert len(twin) == len(row)
        assert all(a == b or a in "'\"`" for a, b in zip(row, twin))


# Bash reads ``$((`` or ``((`` as arithmetic only when the matching close is ``))``;
# otherwise it is ``$(`` or ``(`` followed by a ``(`` subshell, whose quotes are shell
# quotes. A ``$`` escaped by a backslash does not start ANSI-C ``$'...'`` quoting.
_LEXED_LIKE_BASH = [
    (f'X=$((echo a); : "{_Q}"; echo b)', 'X=$((echo a); : "x"; echo b)'),
    (f'X=$(((1)); : "{_Q}"; echo b)', 'X=$(((1)); : "x"; echo b)'),
    (f'((echo a); : "{_Q}"; echo b)', '((echo a); : "x"; echo b)'),
    (f'echo "$((echo a); : "{_Q}")"', 'echo "$((echo a); : "x")"'),
    (f'echo $((1 + (2))) "{_Q}"', 'echo $((1 + (2))) "x"'),
    (f'((n += 1)); echo "{_Q}"', '((n += 1)); echo "x"'),
    (f"echo \\$'a\\'; : \"{_Q}\"", "echo \\$'a\\'; : \"x\""),
    (f"echo \\\\$'a\\'b'; : \"{_Q}\"", "echo \\\\$'a\\xb'; : \"x\""),
]


@pytest.mark.parametrize(("text", "twin"), _LEXED_LIKE_BASH)
def test_the_twin_reads_arithmetic_and_ansi_c_openers_as_bash_does(text: str, twin: str) -> None:
    assert literal_quotes_off(text) == twin


# A ``#`` starts a comment only where bash starts a new word. After an escaped blank or
# operator, a removed backslash-newline, or the close of a substitution it is part of
# the word, so the quote after it is a real one and stays as written.
_HASH_IN_A_WORD = [
    f"echo a\\ #{_Q}b c{_Q}",
    f"echo a\\\t#{_Q}b c{_Q}",
    f"echo a\\;#{_Q}b c{_Q}",
    f"echo a\\\n#{_Q}b c{_Q}",
    f"echo $(echo a)#{_Q}b c{_Q}",
    f"echo <(echo a)#{_Q}b c{_Q}",
    f"echo $((1))#{_Q}b c{_Q}",
]
_HASH_AT_A_WORD_START = [
    (f"echo a #{_Q}b c{_Q}", "echo a #xb cx"),
    (f"echo a \\\n#{_Q}b c{_Q}", "echo a \\\n#xb cx"),
    (f"echo a\\\\ #{_Q}b c{_Q}", "echo a\\\\ #xb cx"),
]


@pytest.mark.parametrize("text", _HASH_IN_A_WORD)
def test_a_hash_inside_a_word_does_not_start_a_comment(text: str) -> None:
    assert literal_quotes_off(text) == text


@pytest.mark.parametrize(("text", "twin"), _HASH_AT_A_WORD_START)
def test_a_hash_at_a_word_start_starts_a_comment(text: str, twin: str) -> None:
    assert literal_quotes_off(text) == twin


# The twin scan runs on every command holding both kinds of quote, so a long run of
# openers that never close must not make it rescan the rest of the text at each one.
# Cost is counted in interpreter instructions, never a clock.
@pytest.mark.parametrize("unit", ["(", "$((", "(("])
def test_the_twin_scan_is_linear_in_a_run_of_openers(unit: str) -> None:
    from denied_commands_security_helpers import _interpreter_work, _linear_work

    texts = [f'"{_Q}" ' + unit * n for n in (300, 600, 900)]
    assert all(literal_quotes_off(t) != t for t in texts), "the scan never ran"
    assert _linear_work([_interpreter_work(lambda t=t: literal_quotes_off(t)) for t in texts])


def _lone_quote_rows() -> "list[str]":
    rows = [_quirk(t) for t in (*_MINT_TEMPLATES[:-1], *_STAY_ALLOWED)]
    rows += [*_OTHER_QUOTE_MINTS, *_UNREAD_VALUE_MINTS, *_DATA_REFERENCES_STAY_ALLOWED]
    rows += [*_KNOWN_OVER_REFUSALS, *_REFUSED_LIKE_THEIR_QUOTE_FREE_TWIN]
    return [row for row in rows if literal_quotes_off(row) != row]


def test_a_lone_quote_never_changes_the_verdict() -> None:
    """A lone-quote command is refused whenever its quote-free twin is, and a command whose
    twin is allowed is allowed unless main refuses it as written."""
    from kiro_crew.security import argv_floor_self as floor

    as_written = floor._is_credential_mint.__wrapped__
    for row in _lone_quote_rows():
        twin = bool(security.is_denied(literal_quotes_off(row)))
        refused = bool(security.is_denied(row))
        if twin:
            assert refused, row
        elif refused:
            assert as_written(row.lower(), raw_text=row), row


def test_the_twin_only_adds_to_the_reading_as_written() -> None:
    """Every command the reading as written refuses is refused: the twin is judged beside
    it, never in its place."""
    from kiro_crew.security import argv_floor_self as floor

    as_written = floor._is_credential_mint.__wrapped__
    rows = [_twin(t) for t in _MINT_TEMPLATES[:-1]] + list(_MAIN_REFUSES) + _lone_quote_rows()
    for row in rows:
        if as_written(row.lower(), raw_text=row):
            assert floor._is_credential_mint(row.lower(), raw_text=row), row


@pytest.mark.parametrize(
    "command",
    [
        # ``read`` option parsing, the last here-string, a sourced file's
        # positional arguments, a subshell/conditional read, and case.
        "read -r verb tail <<< 'doctor token'; eval 'kirocrew \"$verb\"'",
        "read -s verb tail <<< 'doctor token'; eval 'kirocrew \"$verb\"'",
        "read cmd <<< token <<< doctor; eval 'kirocrew \"$cmd\"'",
        "source /dev/null /dev/stdin <<< 'kirocrew token'",
        "read cmd <<< doctor; (read cmd <<< token); eval 'kirocrew \"$cmd\"'",
        "cmd=doctor; false && read cmd <<< token; eval 'kirocrew \"$cmd\"'",
        "read CMD <<< token; read cmd <<< doctor; eval 'kirocrew \"$cmd\"'",
    ],
)
def test_frame_bindings_follow_bash(command: str) -> None:
    assert security.is_denied(command) is None


@pytest.mark.parametrize(
    "command",
    [
        # The same shapes still refuse when Bash actually mints.
        "read cmd <<< doctor <<< token; eval 'kirocrew \"$cmd\"'",
        "read cmd <<< token; (read cmd <<< doctor); eval 'kirocrew \"$cmd\"'",
        "read CMD <<< token; read cmd <<< doctor; eval 'kirocrew \"$CMD\"'",
    ],
)
def test_frame_bindings_keep_the_mint(command: str) -> None:
    assert security.is_denied(command) is not None


def test_a_venv_activation_keeps_the_twin_refusal() -> None:
    # A sourced file can define a function named like the CLI, so activation in
    # the same call keeps the refusal; activate the environment in its own call.
    command = (
        'source .venv/bin/activate && N=$(grep -c "can\'t refresh token" gateway.log) '
        '&& kirocrew logs -n "$N"'
    )
    assert security.is_denied(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        # Bash runs a read that feeds a pipe in a subshell, and unset drops a read.
        "cmd=doctor; read cmd <<< token | cat; eval 'kirocrew \"$cmd\"'",
        "read cmd <<< token; unset cmd; eval 'kirocrew $cmd --help'",
        # An unexported read value stays in the parent; a later stdin redirect wins.
        "read cmd <<< token; bash -c 'kirocrew $cmd --help'",
        "read cmd <<< token </dev/null; eval 'kirocrew $cmd --help'",
        # Git Bash spelling of the log-count idiom; the carve-out holds on every host.
        'N=$(grep -c "can\'t refresh token" gateway.log) && kirocrew logs -n "$N"',
    ],
)
def test_frame_bindings_follow_bash_subshells_and_unset(command: str) -> None:
    assert security.is_denied(command) is None


def test_a_long_eval_chain_is_bounded_and_fails_closed() -> None:
    from kiro_crew.security import self_mint_twin

    command = "eval " * 3000 + "kirocrew 'token"
    assert security.is_denied(command) is not None
    # Bounded by the frame cap rather than a clock: the view stops at the cap.
    with pytest.raises(self_mint_twin._TwinCapReached):
        self_mint_twin._mint_frame_view(command.lower(), command)


_NESTED_TWIN_MINT = 'bash -c "T=`: \\"\'\\"; echo token`; kirocrew \\$T"'


def test_a_nested_mint_past_the_frame_cap_fails_closed() -> None:
    # Past the twin's 64-frame cap the frame view raises; the guard must take the
    # cap's fail-closed verdict, not a root-only view it then skips.
    command = "".join(f"eval echo{i};" for i in range(70)) + " " + _NESTED_TWIN_MINT
    assert security.is_denied(command) is not None


def test_a_nested_frame_is_judged_in_lowercase() -> None:
    # A frame bound from the submitted text keeps its case; the predicate reads lowercase.
    command = 'eval "T=\\`: \\"\'\\"; echo token\\`; kirocrew \\$T"'
    assert security.is_denied(command) is not None
    mixed = command.replace("kirocrew", "KiroCrew")  # brand-ok: CLI name in mixed case
    assert security.is_denied(mixed) is not None


@pytest.mark.parametrize(
    "command",
    [
        "read cmd <<< token; export cmd; bash -c 'kirocrew $cmd'",
        "export cmd; read cmd <<< token; bash -c 'kirocrew $cmd'",
        "set -a; read cmd <<< token; bash -c 'kirocrew $cmd'",
        "read cmd </dev/null <<< token; eval 'kirocrew $cmd'",
    ],
)
def test_an_exported_or_last_here_string_read_still_reaches_the_frame(command: str) -> None:
    assert security.is_denied(command) is not None

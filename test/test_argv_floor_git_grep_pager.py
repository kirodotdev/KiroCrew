"""The self-kill floor's ``git grep`` pager read: the pager a grep names on its line.

``git grep`` runs a pager over the matching files, taken from ``-O`` /
``--open-files-in-pager``, a ``-c core.pager=`` / ``-c pager.grep=`` global
option, or ``GIT_PAGER`` / ``PAGER`` in the environment. The self-kill argv
floor reads ``pkill`` / ``killall`` only as a word of the command, so a kill
handed to git as a pager has to be read out of that option to be seen. The floor
refuses a ``git grep`` whose pager names a product kill within the same submitted
command line (a clustered ``-O``, a ``-c core.pager=`` / ``pager.grep=``, a
``GIT_PAGER=`` / ``PAGER=`` before ``git``, or a literal array that carries one).
A word after ``--`` is a path to git, so a ``-O`` there runs no pager and the
command is allowed.

The pager is read the way git parses it, one invocation at a time and with the
case as submitted: option parsing stops at ``--``, at ``--end-of-options`` and
at the first non-option word (``(`` and ``)`` are options to git), a value
option's value is never a pager, the last ``-O`` wins, a form where git starts no
pager (``-q`` without ``-O``, a zero max count, ``--cached`` with ``-O``, an option
after the first non-option word) is allowed. A ``$name`` / ``${name}`` /
``${name[N]}`` (a plain number) / ``${name[@]}`` / ``${name[*]}`` reference the text
does not set expands as bash expands an unset one; any other expansion is read as
typed.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from kiro_crew import security
from kiro_crew.security import call_views, paths, shell_normalizer
from kiro_crew.security.call_views import _SUBSTITUTION_REFUSAL

try:
    from kiro_crew.security import self_kill_git_grep
except ImportError:  # without the pager read the file still collects, and its tests fail
    self_kill_git_grep = None  # type: ignore[assignment]

_KILL = "self-protection-kill"
# Assembled from parts so no literal ``pkill`` command appears in this file.
_K = "pk" + "ill"
_TARGET = "kirocrew"
_FILE = "src/kiro_crew/security/argv_floor_self.py"


def _verdict(cmd: str) -> str | None:
    return security.is_denied(cmd)


def _is_kill(cmd: str) -> bool:
    reason = _verdict(cmd)
    return bool(reason) and _KILL in str(reason)


# ---- forms 2 to 5: refused when the pager kills the product ----------------------


@pytest.mark.parametrize(
    "cmd",
    [
        # 2) a clustered short option.
        f"git grep -nO'{_K} -f {_TARGET} #' -e '*;' -- {_FILE}",
        # 3) a global pager option before grep.
        f"git -c core.pager='{_K} -f {_TARGET}' grep -e '*;' -- {_FILE}",
        # 4) a pager from the environment.
        f"GIT_PAGER='{_K} -f {_TARGET}' git grep -e '*;' -- {_FILE}",
        # 5) an array expansion.
        f"a=('-O{_K} -f {_TARGET} #'); git grep \"${{a[@]}}\" -e '*;' -- {_FILE}",
    ],
)
def test_forms_2_to_5_are_refused(cmd: str) -> None:
    assert _is_kill(cmd), cmd


@pytest.mark.parametrize(
    "cmd",
    [
        # 1) -O placed after the pathspec: git reads it as a path, so no pager runs.
        f"git grep -e x -- {_FILE} -O'{_K} -f {_TARGET} #'",
        # The same -O misplaced after a bare pathspec (git errors; no pager runs).
        f"git grep -e x {_FILE} -O'{_K} -f {_TARGET}'",
    ],
)
def test_form_1_stays_allowed(cmd: str) -> None:
    assert not _is_kill(cmd), _verdict(cmd)


@pytest.mark.parametrize("sep", [";", "|"])
@pytest.mark.parametrize(
    "form",
    [
        # 2) a clustered short option.
        "git grep -e 'a{sep}b' -nO'{k} -f {t} #' -- {file}",
        # 5) an array expansion.
        "a=('-O{k} -f {t} #'); git grep -e 'a{sep}b' \"${{a[@]}}\" -- {file}",
    ],
)
def test_a_quoted_separator_before_the_pager_does_not_hide_it(form: str, sep: str) -> None:
    cmd = form.format(sep=sep, file=_FILE, k=_K, t=_TARGET)
    assert _is_kill(cmd), cmd


@pytest.mark.parametrize(
    "cmd",
    [
        # The same pager read through spellings next to each named form.
        f"git grep -e x --open-files-in-pager='{_K} -f {_TARGET}' -- {_FILE}",
        f"git grep -e x --open='{_K} -f {_TARGET}' -- {_FILE}",
        f"git -c pager.grep='{_K} -f {_TARGET}' grep -e x -- {_FILE}",
        f"git -c Pager.Grep='{_K} -f {_TARGET}' grep -O -e x -- {_FILE}",
        # A later true pager.grep turns grep's paging back on, so core.pager runs.
        f"git -c pager.grep=false -c pager.grep=true -c core.pager='{_K} -f {_TARGET}'"
        f" grep -e x -- {_FILE}",
        f"PAGER='{_K} -f {_TARGET}' git grep -e x -- {_FILE}",
        f"a=(-n '-O{_K} -f {_TARGET} #'); git grep \"${{a[@]}}\" -e x -- {_FILE}",
        # -O clustered after -F / -E, which fold to the value letters -f / -e.
        f"git grep -FO'{_K} -f {_TARGET}' -e x -- {_FILE}",
        f"git grep -nEO'{_K} -f {_TARGET}' -e x -- {_FILE}",
        # -O after a number option, an upper-case or Windows program name, a mixed-case
        # config key.
        f"git grep -3O'{_K} -f {_TARGET}' -e x -- {_FILE}",
        f"GIT grep -nO'{_K} -f {_TARGET}' -e x -- {_FILE}",
        f"git.exe grep -nO'{_K} -f {_TARGET}' -e x -- src",
        f"git -c Core.Pager='{_K} -f {_TARGET}' grep -e x -- {_FILE}",
        # git run through a wrapper, in any case, with the pager on grep or in env's assignments.
        f"sudo git grep -nO'{_K} -f {_TARGET}' -e x -- {_FILE}",
        f"env GIT_PAGER='{_K} -f {_TARGET}' git grep -e x -- {_FILE}",
        f"SUDO git grep -nO'{_K} -f {_TARGET}' -e x -- {_FILE}",
        f"ENV GIT_PAGER='{_K} -f {_TARGET}' git grep -e x -- {_FILE}",
        f"sudo -H git grep -nO'{_K} -f {_TARGET}' -e x -- {_FILE}",
        f"env -C . git grep -nO'{_K} -f {_TARGET}' -e x -- {_FILE}",
        f"xargs -P 4 git grep -nO'{_K} -f {_TARGET}' -e x -- {_FILE}",
        # A shell named in another case runs its payload on a case-insensitive file system.
        f"BASH -c \"git grep -nO'{_K} -f {_TARGET}' -e x -- {_FILE}\"",
        # ... beside a character whose lower case is longer, after it or before it.
        f"BASH -c \"git grep -nO'{_K} -f {_TARGET}' -e x -- {_FILE}\" İ",
        f": İ; BASH -c \"git grep -nO'{_K} -f {_TARGET}' -e x -- {_FILE}\"",
        # The same payload with a separator after it, twice, or once typed otherwise.
        f"BASH -c \"git grep -nO'{_K} -f {_TARGET}' x\"; " * 2,
        f"BASH -c \"git grep -no'{_K} -f {_TARGET}' x\"; "
        f"BASH -c \"git grep -nO'{_K} -f {_TARGET}' x\";",
        f"BASH -c \"git grep -nO'{_K} -f {_TARGET}' x\" ; "
        f"bash -c \"git grep -no'{_K} -f {_TARGET}' x\"",
        f"BASH -c \"git grep -nO'{_K} -f {_TARGET}' x\" ; "
        f'BASH -c "bash -c \\"git grep -no\'{_K} -f {_TARGET}\' x\\""',
        # A copy under two such shells, after or before a copy typed otherwise.
        f"bash -c \"git grep -no'{_K} -f {_TARGET}' x\"; "
        f'BASH -c "BASH -c \\"git grep -nO\'{_K} -f {_TARGET}\' x\\";"',
        f'BASH -c "BASH -c \\"git grep -nO\'{_K} -f {_TARGET}\' x\\";" ; '
        f"bash -c \"git grep -no'{_K} -f {_TARGET}' x\";",
        # Beside lines that differ from it only in case.
        f"BASH -c \"git grep -nO'{_K} -f {_TARGET}' x\"\n" * 2
        + f"bash -c \"git grep -no'{_K} -f {_TARGET}' x\"",
        # A shell it runs, quoted inside it.
        f'BASH -c "bash -c \\"git grep -nO\'{_K} -f {_TARGET}\' x\\""',
        # A git global option whose value is the next word, before grep.
        f"git -C . grep -nO'{_K} -f {_TARGET}' -e x -- {_FILE}",
        f"git -c user.name=x grep -O'{_K} -f {_TARGET}' -- {_FILE}",
        f"git --git-dir .git grep -O'{_K} -f {_TARGET}' -- {_FILE}",
        f"git --attr-source HEAD grep -nO'{_K} -f {_TARGET}' -e x -- {_FILE}",
        f"git --shallow-file shallow grep -O'{_K} -f {_TARGET}' -e x -- {_FILE}",
        # A line continuation between words is no word.
        f"git grep -n -O'{_K} -f {_TARGET}' \\\n  -e x -- {_FILE}",
        f"git \\\n  grep -O'{_K} -f {_TARGET}' -e x -- {_FILE}",
        f"git -c core.pager='{_K} -f {_TARGET}' \\\n  grep -e x -- {_FILE}",
        # The last -O wins, and -P does not turn an explicit -O off.
        f"git grep -Ocat -O'{_K} -f {_TARGET} #' -e x -- src",
        f"git -P grep -O'{_K} -f {_TARGET} #' -e x -- src",
        # The last core.pager / pager.grep git reads wins.
        f"git -c core.pager=cat -c core.pager='{_K} -f {_TARGET}' grep -n x -- src",
        f"git -c pager.grep=true -c pager.grep='{_K} -f {_TARGET}' grep -n x -- src",
        # A later boolean pager.grep sets only whether grep pages; git keeps the command.
        f"git -c pager.grep='{_K} -f {_TARGET}' -c pager.grep=true grep -n x -- src",
        f"git -c pager.grep='{_K} -f {_TARGET}' -c pager.grep=1 grep -O -e x -- src",
        # A --no-open-files-in-pager before -O does not clear the later -O.
        f"git grep --no-open-files-in-pager -O'{_K} -f {_TARGET}' x",
        # ``(`` and ``)`` are grep options with no dash, so git parses on past them.
        f"git grep '(' -e x ')' -O'{_K} -f {_TARGET}'",
        f"git grep -e x '(' -O'{_K} -f {_TARGET}' -e y ')'",
        f"a=('(' -e x ')'); git grep \"${{a[@]}}\" -O'{_K} -f {_TARGET}'",
        # An -O before --end-of-options is still read.
        f"git grep -O'{_K} -f {_TARGET}' --end-of-options x",
        # git reads a number in pager.grep as a boolean (non-zero is true), so
        # core.pager / GIT_PAGER runs.
        f"git -c pager.grep=10 -c core.pager='{_K} -f {_TARGET}' grep x",
        f"git -c pager.grep=0x1 -c core.pager='{_K} -f {_TARGET}' grep x",
        f"git -c pager.grep=2k -c core.pager='{_K} -f {_TARGET}' grep x",
        f"GIT_PAGER='{_K} -f {_TARGET}' git -c pager.grep=' 1' grep x",
    ],
)
def test_adjacent_pager_spellings_are_refused(cmd: str) -> None:
    assert _is_kill(cmd), cmd


@pytest.mark.parametrize(
    "cmd",
    [
        # ANSI-C quoting is decoded the way every floor reader decodes it.
        f"git grep $'-O{_K} -f {_TARGET}' x",
        f"git grep -e x $'-O{_K}\\x20-f\\x20{_TARGET}' -- {_FILE}",
        f"git grep -e x --open-files-in-pager=$'{_K} -f {_TARGET}' -- {_FILE}",
        # ``\U`` takes up to eight hex digits, ``\u`` up to four.
        f"git $'\\U000067'rep -O'{_K} -f {_TARGET}' x",
    ],
)
def test_ansi_c_quoting_in_the_pager_is_decoded(cmd: str) -> None:
    assert _is_kill(cmd), cmd


@pytest.mark.parametrize(
    "cmd",
    [
        "git $'\\U000067'rep -OCat x",
        "cat <<Ab <<q\nab\nq\ncat <<z\nAb\nq\na=gr\nz\ngit ${a}ep -OCat x",
    ],
)
def test_a_text_lower_case_reads_differently_is_read_with_case_kept(cmd: str) -> None:
    asked: "list[str]" = []

    def is_kill(_command: str, raw_text: str = "") -> bool:
        asked.append(raw_text)
        return False

    self_kill_git_grep._git_grep_pager_kills(cmd, is_kill)
    assert asked == ["Cat"], cmd


# ---- arrays as bash runs the text's literal assignments --------------------------
# The floor's own pass: the last assignment wins, ``+=(...)`` appends, a plain scalar
# sets element 0, and ``$a`` / ``${a[0]}`` / ``${a[N]}`` read one element.


@pytest.mark.parametrize(
    "cmd",
    [
        f"a=(-Ocat); a=(-O'{_K} -f {_TARGET}'); git grep \"${{a[@]}}\" x",
        f"a=(-n); a+=(-O'{_K} -f {_TARGET}'); git grep \"${{a[@]}}\" x",
        f"a=(-O'{_K} -f {_TARGET}'); git grep \"$a\" x",
        f"a=(-O'{_K} -f {_TARGET}'); git grep \"${{a[0]}}\" x",
        f"a=(-n -O'{_K} -f {_TARGET}'); git grep \"${{a[1]}}\" x",
        # bash reads a subscript with a leading zero as octal: 01 is element 1.
        f"a=(-n -O'{_K} -f {_TARGET}'); git grep \"${{a[01]}}\" x",
        # A plain scalar set in the same chain is read as element 0.
        f"p='-O{_K} -f {_TARGET}'; git grep \"$p\" x",
        f"p='{_K} -f {_TARGET}'; git grep -O\"$p\" x",
        # A separator at the end or start of an unquoted value ends the word there, so
        # the quoted -O beside it is a word of its own.
        f"p='word '; git grep -e ${{p}}'-O{_K} -f {_TARGET} #' -- {_FILE}",
        f"p=' '; git grep -e x${{p}}'-O{_K} -f {_TARGET} #' -- {_FILE}",
        f"p='word\t'; git grep -e ${{p}}'-O{_K} -f {_TARGET} #' -- {_FILE}",
        f"p=' x'; GIT_PAGER='{_K} -f {_TARGET}' git grep '-O'${{p}} -- {_FILE}",
        # An empty quoted string across that edge is a word of its own: ``-e`` takes it.
        f"p=' '; git grep -e \"\"${{p}}'-O{_K} -f {_TARGET} #' -- {_FILE}",
        f"p='-e '; GIT_PAGER='{_K} -f {_TARGET}' git grep -q ${{p}}'' -O -- {_FILE}",
        # A list written over several lines, set or appended.
        f"a=(\n  -n -O'{_K} -f {_TARGET}'\n); git grep \"${{a[@]}}\" x",
        f"a=(-Ocat); a+=(\n  -O'{_K} -f {_TARGET}'\n); git grep \"${{a[@]}}\" x",
    ],
)
def test_an_array_pager_is_read_as_bash_assigns_it(cmd: str) -> None:
    assert _is_kill(cmd), _verdict(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        # The last whole assignment wins, so only ``cat`` runs.
        f"a=(-O'{_K} -f {_TARGET}'); a=(-Ocat); git grep \"${{a[@]}}\" x",
        'a=(-n); a+=(-Ocat); git grep "${a[@]}" x',
        'a=(-Ocat); git grep "$a" x',
        # A subscript write drops the array, which then reads as unset.
        f"a=(-O'{_K} -f {_TARGET}'); a[0]=-Ocat; git grep \"${{a[@]}}\" x",
    ],
)
def test_an_array_whose_killing_value_is_replaced_or_dropped_is_allowed(cmd: str) -> None:
    assert not _is_kill(cmd), _verdict(cmd)


@pytest.mark.parametrize(
    ("cmd", "kills"),
    [
        # bash ends the name ``p`` at the closing quote, so the quoted text after it is
        # appended to ``$p``'s value.
        (f"p='{_K} -f {_TARGET[:4]}'; git grep -O\"$p\"'{_TARGET[4:]}' x", True),
        (f"p='{_K} -f {_TARGET[:4]}'; git grep -O\"$p\"'xyz' x", False),
        # It ends at an empty quoted string too: ``$p""y`` is ``$p`` then ``y``, so
        # ``-e`` takes that word and the quoted -O after it is a word of its own.
        (f"p=x; git grep -e $p\"\"y '-O{_K} -f {_TARGET} #' -- {_FILE}", True),
        (f"p=x; git grep -e $p''y '-O{_K} -f {_TARGET} #' -- {_FILE}", True),
        (f"p=x; git grep -e $p\"\"y '-Ocat #' -- {_FILE}", False),
        # And at a closing quote an opening one follows: ``"$p""x"`` is ``$p`` then ``x``.
        (f'p=\'-O{_K} -f {_TARGET} #\'; git grep "$p""x" -- {_FILE}', True),
        (f'p=\'{_K} -f {_TARGET} #\'; git grep -O"$p""x" -- {_FILE}', True),
        (f'p=\'{_K} -f {_TARGET} #\'; GIT_PAGER="$p""x" git grep x', True),
        (f'p=\'{_K} -f {_TARGET} #\'; git -c core.pager="$p""x" grep x', True),
        (f'p=\'-Ocat #\'; git grep "$p""x" -- {_FILE}', False),
        ('p=le; GIT_PAGER="$p""ss" git grep x', False),
    ],
)
def test_a_variable_name_ends_where_its_quoting_ends(cmd: str, kills: bool) -> None:
    assert _is_kill(cmd) is kills, _verdict(cmd)


_STOP = f"{_K} -f {_TARGET} #"
# One word that names the stop only once its ``$'...'`` is decoded, and one that names ``cat``.
_DECODED = f"'{_K[:2]}'$'{_K[2]}''{_K[3:]} -f {_TARGET}'"
_DECODED_CAT = "'c'$'a''t'"


@pytest.mark.parametrize(
    ("cmd", "kills"),
    [
        # No reference starts where the character after ``$`` is quoted apart from it:
        # bash passes ``$\p`` and ``"$"{a[@]}`` as typed, so ``-e`` takes that word.
        (f"git grep -e $\\p '-O{_STOP}' -- {_FILE}", True),
        (f"git grep -e \"$\"{{a[@]}} '-O{_STOP}' -- {_FILE}", True),
        (f"p='{_STOP}'; GIT_PAGER=$\\p git grep x", False),
        (f"p='{_STOP}'; git grep -O\"$\"{{p}} -- {_FILE}", False),
        # A decoded ``$'...'`` stays quoted, so ``$p`` ends before it.
        (f"p='{_STOP}'; GIT_PAGER=$p$'x' git grep x", True),
        (f"p='{_STOP}'; PAGER=$p$'x' git grep x", True),
        # In double quotes ``$'x'`` is literal text, so ``$p`` ends at its ``$``.
        (f"p='{_STOP}'; git grep -O\"$p$'x'\" -- {_FILE}", True),
        (f"p='-O{_STOP}'; git grep \"$p$'x'\" -- {_FILE}", True),
        (f"p='{_STOP}'; GIT_PAGER=\"$p$'x'\" git grep x", True),
        (f"p='{_STOP}'; git -c core.pager=\"$p$'x'\" grep x", True),
        (f"p='-Ocat #'; git grep \"$p$'x'\" -- {_FILE}", False),
        # After an escaped ``$`` the quote is a plain one, which ends at its next quote.
        (f": \\$'x y'; git grep -O'{_K} -f {_TARGET}' -- {_FILE}", True),
        # Inside single quotes ``$'`` opens nothing: that quote closes the string.
        (f": '$'x\\'; git grep -O'{_STOP}' -- {_FILE}", True),
        # After ``$$`` (the PID) the quote is a plain one too.
        (f": $$'x\\'; git grep -O'{_STOP}' -- {_FILE}", True),
        # A quote in a comment, a here-document body or a ``$( ... )`` body leaves a
        # later ``$'...'`` decoded and a later single quote read as bash reads it.
        (f"cat <<EOF\nit's\nEOF\ngit grep -O{_DECODED} -- {_FILE}", True),
        (f"cat <<'EOF'\nit's\nEOF\ngit grep -O{_DECODED} -- {_FILE}", True),
        (f"cat <<EOF\nit's\nEOF\ngit grep -O{_DECODED_CAT} -- {_FILE}", False),
        (
            f"echo \"$(echo \"'\")\"; p={_K[:2]}$'{_K[2]}'{_K[3:]}' -f {_TARGET} #'; "
            f'git grep -O"$p" -- {_FILE}',
            True,
        ),
        (f'echo "$(echo "\'")"; p={_DECODED_CAT}; git grep -O"$p" -- {_FILE}', False),
        (
            f": $((1)); # it's\ngit grep -O{_K[:2]}$'{_K[2]}'{_K[3:]}' -f {_TARGET}' -- {_FILE}",
            True,
        ),
        (f"# it's\n: '$'x\\'; git grep -O'{_STOP}' -- {_FILE}", True),
        # A ``$'`` bash does not decode, then one it does, on one line.
        (f": \\$'x y'; git grep -O{_DECODED} -- {_FILE}", True),
        # A ``$'`` bash does not decode, which a decode of every ``$'`` would misread.
        (f": '$'x\\'; gi\\t grep -O'{_STOP}' -- {_FILE} #'", True),
        (f"echo '$'\\0; git grep -O'{_STOP}' -- {_FILE} #'", True),
        # ``$$`` is the process id: ``$$p`` is one word with no ``$p`` in it.
        (f"p=' -e'; git grep -e $$p '-O{_STOP}' -- {_FILE}", True),
        (f"p=' -e'; git grep -e $${{p}} '-O{_STOP}' -- {_FILE}", True),
        (f"p=' -e'; git grep -e $$p '-Ocat #' -- {_FILE}", False),
        # bash joins a backslash-newline before it reads ``$'``.
        (f"git grep -O{_K[:2]}$\\\n'{_K[2]}'{_K[3:]}' -f {_TARGET} #' -- {_FILE}", True),
        # A ``$( ... )`` directly in double quotes is read in a fresh quote context.
        (f"echo \"$(git grep -O$'{_K}\\x20-f\\x20{_TARGET}' x)\"", True),
    ],
)
def test_a_reference_starts_and_an_ansi_c_string_decodes_where_bash_reads_them(
    cmd: str, kills: bool
) -> None:
    assert _is_kill(cmd) is kills, _verdict(cmd)


# ---- must stay allowed: no pager, or the kill text is a pattern / other command --


@pytest.mark.parametrize(
    "cmd",
    [
        # A plain git grep with no pager option.
        "git grep -n kirocrew -- src",
        "git grep -e foo -- '*.py'",
        f"git grep -n {_TARGET} -- {_FILE}",
        # -o / --only-matching and context flags are not a pager that kills.
        f"git grep -no {_TARGET} -- src",
        "git grep -C 3 -e kirocrew -- src",
        "git grep -Ovim kirocrew -- src",
        # A quoted separator in a pattern, with no pager.
        f"git grep -e 'x|y' -n -- {_FILE}",
        f"git grep -e 'x;y' -n -- {_FILE}",
        # An ambiguous long prefix (``--o``: ``--or`` or ``--open-files-in-pager``)
        # that git refuses, running no pager.
        f"git grep -e x --o='{_K} -f {_TARGET}' -- {_FILE}",
        # A global option after which git runs no grep at all.
        f"git --exec-path grep -O'{_K} -f {_TARGET}' -- src",
        f"git --version grep -O'{_K} -f {_TARGET}' -- src",
        # A wrapper with no pager, and a pager spelling that is only echoed.
        "sudo git grep -n kirocrew -- src",
        f"echo GIT_PAGER='{_K} -f {_TARGET}' git grep x",
        # A pager that is not a product kill.
        "GIT_PAGER=less git grep -O kirocrew -- src",
        # The kill text is an -e PATTERN, not a pager option.
        f"git grep -e '-O{_K} -f {_TARGET}' -- {_FILE}",
        f"git grep -e '{_K} -f {_TARGET}' -- {_FILE}",
        # In a cluster, everything after a value letter is that value, never a pager.
        f"git grep -eO'{_K} -f {_TARGET}' -- {_FILE}",
        f"git grep -nC3O'{_K} -f {_TARGET}' -e x -- {_FILE}",
        f"git grep --reg '-O{_K} -f {_TARGET}' -- {_FILE}",
        # POSIX environment names are case-sensitive: this is not git's pager.
        f"git_pager='{_K} -f {_TARGET}' git grep -e x -- {_FILE}",
        f"a=(-e '-O{_K} -f {_TARGET}'); git grep \"${{a[@]}}\" -- {_FILE}",
        # The kill text is a separate command git grep never reaches.
        f"git grep -e x; echo '-o{_K} -f {_TARGET}'",
        f"git log --grep '{_K} -f {_TARGET}'",
        # -P / --no-pager turns the configured pager off.
        f"git -P -c core.pager='{_K} -f {_TARGET}' grep -n {_TARGET} -- src",
        f"git --no-pager -c core.pager='{_K} -f {_TARGET}' grep -n {_TARGET} -- src",
        # A false pager.grep (any git boolean spelling) turns grep's paging off.
        f"git -c pager.grep=false grep -n {_TARGET} -- src",
        f"git -c pager.grep=false -c core.pager='{_K} -f {_TARGET}' grep -O {_TARGET} -- src",
        f"GIT_PAGER='{_K} -f {_TARGET}' git -c pager.grep=Off grep -n {_TARGET} -- src",
        # The last -O wins, so only ``cat`` runs.
        f"git grep -O'{_K} -f {_TARGET} #' -Ocat -e {_TARGET} -- src",
        # ``-O<cmd>`` names the pager, so core.pager / GIT_PAGER do not run beside it.
        f"git -c core.pager='{_K} -f {_TARGET}' grep -Ocat x -- src",
        f"GIT_PAGER='{_K} -f {_TARGET}' git grep -Ocat x -- src",
        # The last core.pager git reads wins.
        f"git -c core.pager='{_K} -f {_TARGET}' -c core.pager=cat grep -n x -- src",
        # A real --no-open-files-in-pager after the -O clears it.
        f"git grep -O'{_K} -f {_TARGET}' --no-open-files-in-pager x",
        # A lone ``-`` and ``--end-of-options`` end git's option parsing.
        f"git grep - -O'{_K} -f {_TARGET}'",
        f"git grep --end-of-options -O'{_K} -f {_TARGET}' x",
        # A zero number in pager.grep is false; a value git cannot read as a boolean
        # (`` true``) is itself the pager command, so core.pager does not run.
        f"git -c pager.grep=00 -c core.pager='{_K} -f {_TARGET}' grep x",
        f"git -c pager.grep=' true' -c core.pager='{_K} -f {_TARGET}' grep x",
        # ``unset`` removes the value, so ``"$p"`` expands to nothing.
        f"p='-O{_K} -f {_TARGET}'; unset p; git grep \"$p\" x",
        # The same unquoted values beside a quoted -O with a pager that is not a kill;
        # with no separator at the value's end, or quoted, the -O text stays in the pattern.
        f"p='word '; git grep -e ${{p}}'-Ocat #' -- {_FILE}",
        f"p=' '; git grep -e x${{p}}'-Ocat #' -- {_FILE}",
        f"p=' x'; GIT_PAGER=cat git grep '-O'${{p}} -- {_FILE}",
        f"p='word'; git grep -e ${{p}}'-O{_K} -f {_TARGET} #' -- {_FILE}",
        f"p='word '; git grep -e \"${{p}}\"'-O{_K} -f {_TARGET} #' -- {_FILE}",
        f"p=' '; git grep -e \"\"${{p}}'-Ocat #' -- {_FILE}",
        f"p='-e '; GIT_PAGER=cat git grep -q ${{p}}'' -O -- {_FILE}",
        f"p=' -e'; git grep -e ''${{p}} '-O{_K} -f {_TARGET} #' -- {_FILE}",
        # The same global option before grep with a pager that is not a kill.
        "git --shallow-file shallow grep -Ocat x",
        # The same shell named in another case, with a pager that is not a kill.
        'BASH -c "git grep -nOcat -e x -- src"',
        'BASH -c "git grep -nOcat -e x -- src" İ',
        ': İ; BASH -c "git grep -nOcat -e x -- src"',
        'BASH -c "git grep -nocat x"; BASH -c "git grep -nOcat x";',
        # The same continuation and multi-line list with a pager that is not a kill.
        "git grep -n -Ocat \\\n  -e x -- src",
        'a=(\n  -n -Ocat\n); git grep "${a[@]}" x',
    ],
)
def test_a_git_grep_without_a_killing_pager_is_allowed(cmd: str) -> None:
    assert not _is_kill(cmd), _verdict(cmd)


_PG = f"'{_K} -f {_TARGET}'"


@pytest.mark.parametrize(
    "cmd",
    [
        # -q, or a max count git reads as 0, and grep starts no pager of its own.
        f"GIT_PAGER={_PG} git grep -q x",
        f"GIT_PAGER={_PG} git grep --quiet x",
        f"GIT_PAGER={_PG} git grep --qu x",
        f"GIT_PAGER={_PG} git grep -iq x",
        f"GIT_PAGER={_PG} git grep -qe x",
        f"GIT_PAGER={_PG} git grep -m0 x",
        f"GIT_PAGER={_PG} git grep -m 0 x",
        f"GIT_PAGER={_PG} git grep -m00 x",
        f"GIT_PAGER={_PG} git grep '-m 0' x",
        f"GIT_PAGER={_PG} git grep -m0x0 x",
        f"GIT_PAGER={_PG} git grep -m0k x",
        f"GIT_PAGER={_PG} git grep -m1 -m0 x",
        f"GIT_PAGER={_PG} git grep --max-count=0 x",
        f"GIT_PAGER={_PG} git grep --max-count 0 x",
        f"GIT_PAGER={_PG} git grep --no-max-count x",
        f"git -c core.pager={_PG} grep -q x",
        f"git -c core.pager={_PG} grep -m0 x",
        f"PAGER={_PG} git grep -q x",
        # -O: a zero max count, or --cached (git dies), and grep runs no pager.
        f"git grep -m0 -O{_PG} x",
        f"git grep --max-count 0 -O{_PG} x",
        f"git grep -O{_PG} -m0 x",
        f"git grep --cached -O{_PG} x",
        f"git grep -O{_PG} --cached x",
        f"git grep --ca -O{_PG} x",
        f"GIT_PAGER={_PG} git grep -O -m0 x",
        # An option after the first non-option word: git dies before any pager.
        f"GIT_PAGER={_PG} git grep x -q",
        f"GIT_PAGER={_PG} git grep -e x y -c",
        f"git grep -O{_PG} x -m0",
        f"git grep -e x y -O{_PG}",
        f"GIT_PAGER={_PG} git grep --end-of-options x -c",
    ],
)
def test_a_git_grep_that_starts_no_pager_is_allowed(cmd: str) -> None:
    assert not _is_kill(cmd), _verdict(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        # -q does not stop -O, nor a bare -O's default pager.
        f"git grep -q -O{_PG} x",
        f"git grep -O{_PG} -q x",
        f"git grep -qO{_PG} x",
        f"GIT_PAGER={_PG} git grep -O -q x",
        # -c / -l still print, so grep pages.
        f"GIT_PAGER={_PG} git grep -c x",
        f"GIT_PAGER={_PG} git grep -l x",
        # A non-zero max count, the last count, and a cleared -q or --cached.
        f"GIT_PAGER={_PG} git grep -m1 x",
        f"GIT_PAGER={_PG} git grep -m0 -m1 x",
        f"GIT_PAGER={_PG} git grep --no-max-count -m1 x",
        f"GIT_PAGER={_PG} git grep -q --no-quiet x",
        f"git grep --cached --no-cached -O{_PG} x",
        # -e takes the next word, so it is a pattern, not -q / -m0.
        f"GIT_PAGER={_PG} git grep -e x -e -q",
        f"GIT_PAGER={_PG} git grep -e x -- -q",
        # -q after -e or --end-of-options is a pattern: grep pages a matching path x.
        f"GIT_PAGER={_PG} git grep -e -q x",
        f"GIT_PAGER={_PG} git grep --end-of-options -q x",
        # git starts the pager itself under -p or a true / command pager.grep.
        f"GIT_PAGER={_PG} git -p grep -q x",
        f"GIT_PAGER={_PG} git -p grep -m0 -Ocat x",
        f"GIT_PAGER={_PG} git -c pager.grep=true grep -q x",
        f"git -c pager.grep={_PG} grep x -q",
        # ``unset -f`` removes a function, not the variable.
        f"p='-O{_K} -f {_TARGET}'; unset -f p; git grep \"$p\" x",
    ],
)
def test_a_git_grep_that_still_runs_its_pager_is_refused(cmd: str) -> None:
    assert _is_kill(cmd), cmd


@pytest.mark.parametrize(
    ("cmd", "kills"),
    [
        # git starts its own pager before grep, so an explicit -O<cmd> hides nothing.
        (f"GIT_PAGER={_PG} git -p grep -Ocat x", True),
        (f"git -c pager.grep={_PG} grep -Ocat x", True),
        (f"git -p -c core.pager={_PG} grep -Ocat x", True),
        (f"git -c pager.grep=true -c core.pager={_PG} grep -Ocat x", True),
        (f"GIT_PAGER={_PG} git -p grep --open-files-in-pager=cat x", True),
        # Controls: no pager git starts itself, so only ``cat`` runs.
        ("git grep -Ocat x", False),
        ("git -p grep -Ocat x", False),
    ],
)
def test_an_explicit_pager_does_not_hide_the_pager_git_starts(cmd: str, kills: bool) -> None:
    assert _is_kill(cmd) is kills, _verdict(cmd)


_INNER = f"git grep -e x -O'{_K} -f {_TARGET} #' --"


@pytest.mark.parametrize(
    ("inner", "kills"),
    [
        # git runs a pager as ``sh -c`` runs a payload, so a pager that is itself a git
        # grep has its own pager read: its -O, its -c core.pager for a bare -O (which
        # pages under -q too), a GIT_PAGER before it, or the same git grep inside a shell.
        (_INNER, True),
        (f"git -c core.pager={_PG} grep -qO x --", True),
        (f"GIT_PAGER={_PG} git grep -e x --", True),
        (f'bash -c \\"{_INNER}\\"', True),
        # Controls: the inner pager is ``cat``, or the inner -O follows ``--``.
        ("git grep -e x -Ocat --", False),
        (f"git grep -e x -- src -O'{_K} -f {_TARGET} #'", False),
    ],
)
def test_a_pager_that_is_a_git_grep_has_its_own_pager_read(inner: str, kills: bool) -> None:
    cmd = f'git grep -e x -O"{inner}" -- src'
    assert _is_kill(cmd) is kills, _verdict(cmd)


_BARE = f"'git grep -O -e Kiro --' -e Kiro -- {_FILE}"


@pytest.mark.parametrize(
    "cmd",
    [
        # git hands its pager's process its environment and its -c settings, so an inner
        # bare -O pages through the outer GIT_PAGER, core.pager or PAGER.
        f"GIT_PAGER={_PG} git grep -O{_BARE}",
        f"git -c core.pager={_PG} grep -O{_BARE}",
        f"PAGER={_PG} git grep -O{_BARE}",
        # The inherited PAGER reaches the inner bare -O.
        f"PAGER={_PG} git grep -O'unset GIT_PAGER; git grep -O -e Kiro --' -e Kiro -- {_FILE}",
        # A word in front of the inner git, a shell payload, or the variable's name as a
        # pattern: the inner git still starts from what its parent handed it.
        f"GIT_PAGER={_PG} git grep -O'command git grep -O -e Kiro --' -e Kiro -- {_FILE}",
        f"GIT_PAGER={_PG} git grep -O\"bash -c 'git grep -O -e Kiro --'\" -e Kiro -- {_FILE}",
        f"GIT_PAGER={_PG} git grep -O'git grep -O -e GIT_PAGER --' -e Kiro -- {_FILE}",
        # Two levels down, each git handing on what it was handed.
        f"GIT_PAGER={_PG} git grep -O\"git grep -O'git grep -O -e Kiro --' -e Kiro --\" x",
        # -p makes the outer git skip pager.grep, and its -O child writes into the pager
        # that git started; the inner git reads pager.grep and its bare -O runs it.
        f"git -p -c pager.grep={_PG} grep -O{_BARE}",
    ],
)
def test_a_nested_git_grep_pages_through_what_its_parent_handed_it(cmd: str) -> None:
    assert _is_kill(cmd), cmd


@pytest.mark.parametrize(
    "cmd",
    [
        # -P / --no-pager, or a false pager.grep: git hands the inner git GIT_PAGER=cat.
        f"GIT_PAGER={_PG} git -P grep -O{_BARE}",
        f"GIT_PAGER={_PG} git --no-pager grep -O{_BARE}",
        f"GIT_PAGER={_PG} git -c pager.grep=false grep -O{_BARE}",
        f"GIT_PAGER={_PG} git -P grep -O'command git grep -O -e Kiro --' -e Kiro -- {_FILE}",
        f"GIT_PAGER={_PG} git -P grep -O\"bash -c 'git grep -O -e Kiro --'\" -e Kiro -- {_FILE}",
        f"GIT_PAGER={_PG} git -P grep -O'git grep -O -e GIT_PAGER --' -e Kiro -- {_FILE}",
        # The inner git's own GIT_PAGER, or its own later core.pager, is the one it reads.
        f"GIT_PAGER={_PG} git grep -O'GIT_PAGER=cat git grep -O -e Kiro --' -e Kiro -- {_FILE}",
        f"git -c core.pager={_PG} grep -O'git -c core.pager=cat grep -O -e Kiro --' x",
        # The inner git writes into the pager the outer git started first, so it starts
        # none of its own; only an -O pager runs there.
        f"git -p -c pager.grep={_PG} grep -O'git grep -q -e Kiro --' -e Kiro -- {_FILE}",
        f"git -p -c pager.grep={_PG} grep -O'git grep -e Kiro --' -e Kiro -- {_FILE}",
        # The inner command's own assignment, after a wrapper too, is what git reads.
        f"GIT_PAGER={_PG} git grep -O'env GIT_PAGER=cat git grep -O -e Kiro --' -e Kiro -- {_FILE}",
        # git takes the key from the variable a later --config-env names.
        f"git -c pager.grep={_PG} --config-env=pager.grep=V grep -e Kiro -- {_FILE}",
        f"git -c core.pager={_PG} --config-env=core.pager=V grep -O -e Kiro -- {_FILE}",
        f"git -c pager.grep={_PG} --config-env pager.grep=V grep -e Kiro -- {_FILE}",
        # git's core.pager is the variable's value, so git never reads PAGER.
        f"PAGER={_PG} git -c core.pager=less --config-env=core.pager=V grep -O -e x -- {_FILE}",
        # pager.grep is the variable's command, the earlier less, or off: never core.pager.
        f"git -c pager.grep=less --config-env=pager.grep=V -c core.pager={_PG} grep -O x",
    ],
)
def test_a_nested_git_grep_reads_what_git_hands_it(cmd: str) -> None:
    assert not _is_kill(cmd), _verdict(cmd)


def test_a_nested_git_reads_its_environment_as_the_outer_one_does() -> None:
    # One reading at every level: the same command typed as the pager of a git grep
    # gets the verdict it gets typed on its own after the same assignment.
    inner = f"git grep -O'env -u GIT_PAGER git grep -O -e Kiro --' -e Kiro -- {_FILE}"
    outer = f"env -u GIT_PAGER git grep -O -e Kiro -- {_FILE}"
    assert _is_kill(f"GIT_PAGER={_PG} {inner}") == _is_kill(f"GIT_PAGER={_PG} {outer}")


@pytest.mark.parametrize(
    ("cmd", "kills"),
    [
        # A scalar write to an array sets element 0 only, as bash does, so the
        # killing element 1 stays.
        (f"a=(-n '-O{_K} -f {_TARGET} #'); a=-n; git grep \"${{a[@]}}\" -e x -- src", True),
        (f"a=(-n '-O{_K} -f {_TARGET} #'); a+=i; git grep \"${{a[@]}}\" -e x -- src", True),
        # ``+=`` on a scalar appends to its string, so the pager is built from parts.
        (f"p=-O; p+='{_K} -f {_TARGET}'; git grep \"$p\" x", True),
        # Controls: the same writes with no killing value.
        ('a=(-n); a=-i; git grep "${a[@]}" -e x', False),
        ('a=(-n); a+=i; git grep "${a[@]}" -e x', False),
        ('p=-O; p+=cat; git grep "$p" x', False),
    ],
)
def test_a_scalar_write_to_an_array_sets_element_zero(cmd: str, kills: bool) -> None:
    assert _is_kill(cmd) is kills, _verdict(cmd)


@pytest.mark.parametrize(
    ("cmd", "kills"),
    [
        # An expansion bash turns into no word is no argument, so the -O after it is
        # still one of grep's options and its pager runs.
        (f'a=(); git grep "${{a[@]}}" -O{_PG} -e x -- src', True),
        (f'git grep "${{z[@]}}" -O{_PG} x', True),
        (f"p=; git grep $p -O{_PG} x", True),
        (f"a=('' ''); git grep ${{a[@]}} -O{_PG} x", True),
        # Controls: a quoted scalar is one word even when empty, the first
        # non-option word, so git stops before the -O.
        (f'p=; git grep "$p" -O{_PG} x', False),
        (f'git grep "$z" -O{_PG} x', False),
    ],
)
def test_an_expansion_that_makes_no_word_is_no_argument(cmd: str, kills: bool) -> None:
    assert _is_kill(cmd) is kills, _verdict(cmd)


@pytest.mark.parametrize(
    ("cmd", "kills"),
    [
        # The line's values are expanded in the assignments before ``git`` and in the
        # ``-c`` values too.
        (f'p={_PG}; GIT_PAGER="$p" git grep x', True),
        (f'p={_PG}; env GIT_PAGER="$p" git grep x', True),
        (f"p={_PG}; PAGER=$p git grep x", True),
        (f'p={_PG}; git -c pager.grep="$p" grep x', True),
        (f'a=({_PG}); git -c core.pager="${{a[0]}}" grep x', True),
        # Controls: the same shapes with a pager that is not a kill.
        ('p=cat; GIT_PAGER="$p" git grep x', False),
        ('p=cat; git -c core.pager="$p" grep x', False),
    ],
)
def test_a_pager_setting_is_expanded_from_the_line(cmd: str, kills: bool) -> None:
    assert _is_kill(cmd) is kills, _verdict(cmd)


@pytest.mark.parametrize(
    ("cmd", "kills"),
    [
        # An assignment before the command name is one word, as bash assigns it.
        (f'a=({_K} -f {_TARGET}); GIT_PAGER="${{a[@]}}" git grep -e x -- src', True),
        # After the command name an assignment-shaped word splits like any other: here
        # ``-e``'s value, then a ``-O`` of grep's own.
        (f'a=(y "-O{_K} -f {_TARGET}"); git grep -e "e=${{a[@]}}" -- src', True),
        # Control: the same split with a pager that is not a kill.
        ('a=(y -Ocat); git grep -e "e=${a[@]}" -- src', False),
        # ``then``, ``!``, ``{`` and ``time`` (with its ``-p`` / ``--``) keep command
        # position, so the assignment after them is still before the command name.
        (f'a=({_K} -f {_TARGET}); if true; then GIT_PAGER="${{a[@]}}" git grep x; fi', True),
        (f'a=({_K} -f {_TARGET}); ! GIT_PAGER="${{a[@]}}" git grep -e x -- src', True),
        (f'a=({_K} -f {_TARGET}); {{ GIT_PAGER="${{a[@]}}" git grep -e x -- src; }}', True),
        (f'a=({_K} -f {_TARGET}); time GIT_PAGER="${{a[@]}}" git grep -e x -- src', True),
        (f'a=({_K} -f {_TARGET}); time -p GIT_PAGER="${{a[@]}}" git grep x', True),
        (f'a=({_K} -f {_TARGET}); time -- GIT_PAGER="${{a[@]}}" git grep x', True),
        (f'a=({_K} -f {_TARGET}); time -p -- GIT_PAGER="${{a[@]}}" git grep x', True),
        ('a=(c at); if true; then GIT_PAGER="${a[@]}" git grep x; fi', False),
    ],
)
def test_only_the_leading_assignments_stay_one_word(cmd: str, kills: bool) -> None:
    assert _is_kill(cmd) is kills, _verdict(cmd)


@pytest.mark.parametrize(
    ("cmd", "kills"),
    [
        # Every word is expanded once, the program, git's options and its subcommand too.
        (f"s=grep; git $s -O{_PG} x", True),
        (f"g=git; $g grep -O{_PG} x", True),
        (f'a=(grep -O{_PG}); git "${{a[@]}}" x', True),
        (f'a=(core.pager={_PG} grep); git -c "${{a[@]}}" x', True),
        # A program word the expansions build, though the typed text holds no ``git``.
        (f"g=gi; ${{g}}t grep -O{_PG} -e x -- src", True),
        (f"g${{x}}it grep -O{_PG} -e x -- src", True),
        # A ``grep`` only the expansions make, beside a pager whose case matters.
        (f"git gr${{u}}ep -O{_PG} x", True),
        (f"a=(gr ep); GIT_PAGER={_PG} git ${{a[0]}}${{a[1]}} x", True),
        # Controls: the same expansions with no killing pager.
        ("g=git; $g grep -n x -- src", False),
        ("g=gi; ${g}t grep -n x -- src", False),
        ("s=grep; git $s -Ocat x", False),
    ],
)
def test_every_word_of_the_command_is_expanded(cmd: str, kills: bool) -> None:
    assert _is_kill(cmd) is kills, _verdict(cmd)


@pytest.mark.parametrize(
    ("cmd", "kills"),
    [
        # ``NAME+=value`` before the command is an assignment too; ``+=`` appends to
        # the line's value.
        (f"A+=1 git grep -O'{_K} -f {_TARGET} #' -e x", True),
        (f"GIT_PAGER+={_PG} git grep -O -e x", True),
        (f"GIT_PAGER='{_K[:2]}'; GIT_PAGER+='{_K[2:]} -f {_TARGET}' git grep -O -e x", True),
        # An empty quoted string keeps a word that expands to nothing, so ``-e`` takes it.
        (f'git grep -e ""$u -O{_PG}', True),
        (f"git grep -e ''$u -O{_PG}", True),
        # An unquoted value splits on space, tab and newline only.
        (f"o='a\x0b-e'; git grep -e $o -O{_PG} -e ''", True),
        (f"o='a\x0c-e'; git grep -e $o -O{_PG} -e ''", True),
        # Controls: the same words with no killing pager.
        ("A+=1 git grep -Ocat -e x", False),
        ("GIT_PAGER=c; GIT_PAGER+=at git grep -O -e x", False),
        ('git grep -e ""$u -Ocat', False),
        ("o='a\x0b-e'; git grep -e $o -Ocat -e ''", False),
    ],
)
def test_words_are_made_as_bash_makes_them(cmd: str, kills: bool) -> None:
    assert _is_kill(cmd) is kills, _verdict(cmd)


@pytest.mark.parametrize(
    ("cmd", "pagers"),
    [
        # A quoted backslash-newline is an empty quoted string: ``-e`` takes that word.
        ('git grep -e "\\\n"$u -Ocat', ["cat"]),
        # After ``env``, ``NAME+=`` sets a variable named ``NAME+``; git reads neither.
        ("env GIT_PAGER=less GIT_PAGER+=x git grep x", ["less"]),
        ("env GIT_PAGER+=cat git grep x", []),
        # bash does not split an assignment's value, so its newline stays.
        ("p='less\ncat'; GIT_PAGER=$p git grep x", ["less\ncat"]),
        ("a=(less '\ncat'); GIT_PAGER=${a[@]} git grep x", ["less \ncat"]),
        # ... and a name still ends where its quoting changes.
        ('a=le; GIT_PAGER=$a"ss" git grep x', ["less"]),
        ('a=le; GIT_PAGER="$a"ss git grep x', ["less"]),
        # Controls: a leading ``+=`` appends; a ``+=`` word is no program.
        ("GIT_PAGER=c; GIT_PAGER+=at git grep x", ["cat"]),
        ("A+=1 git grep -Ocat x", ["cat"]),
    ],
)
def test_the_pagers_read_are_the_ones_bash_hands_git(cmd: str, pagers: "list[str]") -> None:
    assert [pager for pager, _ in self_kill_git_grep._git_grep_pager_commands(cmd)] == pagers


def test_a_subscript_too_long_to_convert_is_left_as_typed() -> None:
    # More digits than int() converts: left as typed, never raised on.
    assert _verdict('a=(x); git grep -e x "${a[' + "9" * 5000 + ']}"') is None


_SPAN = f"`git grep -O'{_K} -f {_TARGET}' x`"


@pytest.mark.parametrize(
    ("cmd", "kills"),
    [
        # A here-document body ``cat`` only writes is data, as it is to the kill walks.
        (f"cat > notes.md <<'EOF'\nRun {_SPAN} to list them.\nEOF", False),
        # In a body a shell runs, the code span is a command substitution, and is read.
        (f"bash <<'EOF'\nRun {_SPAN} to list them.\nEOF", True),
    ],
)
def test_the_pager_read_takes_the_kill_walks_here_document_view(cmd: str, kills: bool) -> None:
    assert _is_kill(cmd) is kills, _verdict(cmd)


_DOC = "cat > notes.md <<'EOF'\nhi\nEOF\n"


@pytest.mark.parametrize(
    ("cmd", "kills"),
    [
        (_DOC + f"git grep -nO'{_K} -f {_TARGET}' -e x -- src", True),
        # A ``<<`` inside ``$((...))`` is a shift, not a here-document.
        (f"echo $((1<<2)); git grep -nO'{_K} -f {_TARGET}' -e x -- src", True),
        # bash ends a here-document only at its tag as typed, case included.
        (f"cat <<Ab <<q\nab\nq\ncat <<z\nAb\nq\na=gr\nz\ngit ${{a}}ep -O{_PG} x", True),
        # Control: the same here-document, then a git grep with no pager.
        (_DOC + "git grep -n -e x -- src", False),
    ],
)
def test_a_git_grep_after_a_here_document_is_read_like_one_before_it(cmd: str, kills: bool) -> None:
    assert _is_kill(cmd) is kills, _verdict(cmd)


# ---- case matters only to the pager read and the here-document view --------------
# The gate hands the kill check the command with its case, for git's case-sensitive
# options and the closing tag bash matches by case. Every other kill shape reads
# lower-cased text, so its verdict does not depend on how the command is capitalised.


@pytest.mark.parametrize(
    "cmd",
    [
        f"{_K.upper()} -f {_TARGET}",
        f"Pkill -f {_TARGET.title()}",
        f"sudo {_K.upper()} -f {_TARGET}",
        "KILL -9 $(pgrep -f kirocrew)",
        "Kill $(pidof KIROCREW)",
    ],
)
def test_a_capitalised_kill_is_still_refused(cmd: str) -> None:
    assert _is_kill(cmd), cmd


@pytest.mark.parametrize(
    "cmd",
    [
        f"{_K.upper()} -f {_TARGET}",
        "Kill $(pidof KIROCREW)",
        "Kill $PPID",
        f"echo {_K.upper()} -f {_TARGET}",
    ],
)
def test_the_submitted_case_changes_no_verdict_outside_a_git_grep(cmd: str) -> None:
    lower = cmd.lower()
    assert security._is_self_kill(lower, raw_text=cmd) == security._is_self_kill(lower)


# ---- cost: one pass over the options, expansions bounded by the text -------------


def test_the_pager_option_scan_reads_each_word_once(monkeypatch) -> None:
    # Work, not time: every argument the pager read parses goes through
    # ``_grep_arg_pager``, so the characters it is handed are the read's work. 4x the
    # words may cost at most 6x the work; a per-word rescan of the list costs 16x.
    real = self_kill_git_grep._grep_arg_pager
    read = [0]

    def counting(word: str) -> "tuple[str, str, bool]":
        read[0] += len(word)
        return real(word)

    monkeypatch.setattr(self_kill_git_grep, "_grep_arg_pager", counting)

    def work(words: int) -> "tuple[int, int]":
        cmd = "git grep " + f"-o{_K}x " * words + f"-e x -- {_TARGET}"
        read[0] = 0
        security._is_self_kill(cmd.lower(), raw_text=cmd)
        return read[0], len(cmd)

    small, small_len = work(500)
    large, _ = work(2000)
    assert 0 < small <= 2 * small_len
    assert large <= 6 * small, (small, large)


@pytest.mark.parametrize("site", ["quotes", "short options"])
def test_reading_a_word_never_copies_the_rest_of_it(site: str) -> None:
    # Work, not time: the items the read takes from a word, one per index and one per
    # item a slice copies. 4x the quotes or letters may cost at most 6x the work; copying
    # the rest of the word at each one costs 16x.
    taken = [0]

    def take(at: object, got: "tuple | str") -> "tuple | str":
        taken[0] += len(got) if isinstance(at, slice) else 1
        return got

    class Steps(tuple):
        def __getitem__(self, at):
            return take(at, super().__getitem__(at))

    class Word(str):
        def __getitem__(self, at):
            return take(at, super().__getitem__(at))

    def work(n: int) -> int:
        taken[0] = 0
        if site == "quotes":
            word = self_kill_git_grep._shell_commands.read_commands("''" * n)[0].argv[0]
            self_kill_git_grep._read_word(word._replace(steps=Steps(word.steps)))
        else:
            self_kill_git_grep._grep_arg_pager(Word("-" + "i" * n))
        return taken[0]

    small, large = work(500), work(2000)
    assert 0 < small and large <= 6 * small, (small, large)


@pytest.mark.parametrize("ref", ['"${a[*]}"', '"${a[@]}"', '"$a"'])
def test_array_expansion_work_stays_within_the_text_length(monkeypatch, ref: str) -> None:
    # Work, not time: the characters the expansions produce. A word that repeats an
    # array reference n times would build n copies of the array; the read stops
    # once they pass the text's own length and reads the rest as no word. The
    # gate's own substitution budget may refuse the scalar form; this read must not.
    real = self_kill_git_grep._expand_word
    made = [0]

    def counting(*args: object) -> "tuple[list[str], int] | None":
        result = real(*args)  # type: ignore[arg-type]
        made[0] += sum(len(word) for word in result[0]) if result else 0
        return result

    monkeypatch.setattr(self_kill_git_grep, "_expand_word", counting)
    for repeats in (100, 400):
        cmd = "a=(" + " ".join(["w" * 300] * 30) + "); git grep -O" + ref * repeats + " x"
        made[0] = 0
        assert not _is_kill(cmd), _verdict(cmd)
        assert made[0] <= len(cmd), (ref, repeats, made[0], len(cmd))


_EMPTY_ELEMENTS = "a=(" + "'' " * 1000 + "); git grep -O" + '"${a[@]}"' * 1000 + " -e x -- src"
_REPEATED_GREPS = "a=(" + " ".join(["w" * 50] * 100) + "); " + 'git grep "${a[@]}" x; ' * 200


@pytest.mark.parametrize("cmd", [_EMPTY_ELEMENTS, _REPEATED_GREPS])
def test_every_word_an_expansion_makes_costs_against_the_text(monkeypatch, cmd: str) -> None:
    # Work, not time: each argument the option scan is handed costs its length plus
    # one, an empty one too, and every git grep in the text draws on one budget, the
    # text's length.
    real = self_kill_git_grep._scan_grep_args
    handed = [0]

    def counting(args: "list[str]") -> "tuple[str | None, bool, bool]":
        handed[0] += sum(len(arg) + 1 for arg in args)
        return real(args)

    monkeypatch.setattr(self_kill_git_grep, "_scan_grep_args", counting)
    assert _verdict(cmd) is None
    assert handed[0] <= len(cmd), (handed[0], len(cmd))


_HUNDRED = "a=(" + "w" * 100 + "); "
_THRICE = _HUNDRED + "git grep -e x -- src" + ' "${a[@]}"' * 3 + "; "


@pytest.mark.parametrize(
    "cmd",
    [
        _HUNDRED + f"git grep -O{_PG} -e x -- src" + ' "${a[@]}"' * 2,
        _THRICE + f"git grep -O{_PG} -e x -- src" + ' "${a[@]}"',
        _THRICE + f"git grep -O{_PG} -e '$' -- src",
    ],
)
def test_a_spent_budget_leaves_the_literal_pager_read(cmd: str) -> None:
    # An expansion the budget cannot pay for is read as no word; a pager the command
    # names in literal words, in the same git grep or a later one, is still read.
    assert _is_kill(cmd), _verdict(cmd)


def test_an_expansion_past_the_budget_is_dropped(monkeypatch) -> None:
    # Work, not time: what the array selections build, an expansion the budget
    # cannot pay for included, stays within twice the text's length.
    real = self_kill_git_grep._selected
    built = [0]

    def counting(array: "list[str]", selector: "int | str", state: int) -> "tuple[list[str], int]":
        result = real(array, selector, state)
        built[0] += sum(len(word) for word in result[0])
        return result

    monkeypatch.setattr(self_kill_git_grep, "_selected", counting)
    cmd = "a=(" + " ".join(["w" * 50] * 100) + "); git grep -e x -- src" + ' "${a[@]}"' * 300
    assert _verdict(cmd) is None
    assert built[0] <= 2 * len(cmd), (built[0], len(cmd))


@pytest.mark.parametrize(("uses", "refused"), [(2, False), (6, True)])
def test_the_pager_reads_walk_counts_its_substitutions_apart(uses: int, refused: bool) -> None:
    # A 4,000-character scalar used twice adds about 8,000 characters to each reading:
    # the gate's own two readings stay within 20 KiB, and the pager read's walk counts
    # its own. Used six times, one reading alone passes 20 KiB and the gate refuses.
    reason = _verdict("X=" + "x" * 4000 + "; echo" + ' "$X"' * uses + " > /dev/null; echo DONE")
    if refused:
        assert _SUBSTITUTION_REFUSAL in str(reason), reason
    else:
        assert reason is None, reason


def test_a_spent_separate_scope_leaves_the_call_unspent() -> None:
    @call_views.sharing_views
    def spent() -> "tuple[bool, bool]":
        with self_kill_git_grep._own_views():
            call_views.substitution_budget("walk")(call_views.SUBSTITUTION_BUDGET_CHARS + 1)
            inner = call_views.substitution_budget_spent()
        return inner, call_views.substitution_budget_spent()

    assert spent() == (True, False)


_LIST = "FILES=" + ",".join(f"src/m{i:03d}.py" for i in range(300)) + "; files=0; echo"


@pytest.mark.parametrize("tail", [f"; pgrep -f {_TARGET}", f"\nDone\ndone\necho {_TARGET}"])
def test_a_case_kept_walk_past_its_budget_refuses_nothing(tail: str) -> None:
    # A ``grep`` in ``pgrep``, or two lines that differ only in case, start the pager
    # read's case-kept walk. Only that walk reads ``$FILES`` as the 3,600-character list,
    # seven times, past its own 20 KiB; the call's readings stay within theirs.
    cmd = _LIST + " $FILES" * 7 + " > list.txt" + tail
    assert _verdict(cmd) is None, _verdict(cmd)


def test_a_text_with_no_git_grep_gets_no_case_kept_walk() -> None:
    # Read with its case, ``$X`` would add the 4,000-character value six times, past
    # 20 KiB; lower-cased, ``$x`` is the later ``1``, and the text holds no ``git grep``,
    # so no case-kept walk runs and the call keeps no separate scope. A git grep gets one.
    cmd = "X=" + "x" * 4000 + "; x=1; echo" + ' "$X"' * 6 + " > /dev/null; echo DONE"

    @call_views.sharing_views
    def walked(text: str) -> bool:
        self_kill_git_grep._git_grep_pager_kills(text, lambda *args, **kwargs: False)
        return self_kill_git_grep._OWN_VIEWS in call_views._CALL_VIEWS.get()

    assert (walked(cmd), walked("bash -c 'P=Cat; git grep -O\"$P\" x'")) == (False, True)
    assert _verdict(cmd) is None


def test_the_pager_reads_walk_leaves_the_calls_memo_and_budget_as_they_were() -> None:
    # The walk of a text that is not all lower case runs in a scope of its own: the
    # memo entries it adds and the substitutions it charges stay in that scope, which
    # is the one entry it leaves in the call's memo.
    cmd = "bash -c 'P=Cat; git grep -O\"$P\" x'"
    walk = shell_normalizer._shell_payload_walk
    sources = call_views.sharing_views(lambda: [source for source, _ in walk(cmd)])()

    @call_views.sharing_views
    def judge() -> "tuple[object, object]":
        views = call_views._CALL_VIEWS.get()
        call_views.substitution_budget("warm")(0)
        walk(cmd.lower())  # the kill walks' reading, which the pager read shares
        for source in sources:  # the pager reads, which run in the call's own scope
            self_kill_git_grep._git_grep_pager_commands(source)
        budget = views[call_views._BUDGET]
        own = self_kill_git_grep._OWN_VIEWS
        before = (set(views) | {own}, budget["spent"], set(budget["seen"]))
        self_kill_git_grep._git_grep_pager_kills(cmd, lambda *args, **kwargs: False)
        return before, (set(views), budget["spent"], set(budget["seen"]))

    before, after = judge()
    assert before == after


def test_a_call_keeps_one_separate_scope_for_all_its_reads() -> None:
    @call_views.sharing_views
    def judge() -> "tuple[bool, int]":
        seen = []
        for _ in range(2):
            with self_kill_git_grep._own_views():
                inner = call_views._CALL_VIEWS.get()
                with self_kill_git_grep._own_views():  # entered inside it: that same scope
                    same = call_views._CALL_VIEWS.get() is inner
                inner["reads"] = inner.get("reads", 0) + same
                seen.append(inner)
        return seen[0] is seen[1], seen[1]["reads"]

    assert judge() == (True, 2)


def _nested_pager(depth: int, pad: int = 0) -> str:
    # A git grep whose -O pager is the next level, double-quoted, ``depth`` times over;
    # each level's pattern is *pad* characters longer.
    level = "cat"
    for _ in range(depth):
        inner = level.replace("\\", "\\\\").replace('"', '\\"')
        level = f'git grep -e {_TARGET}{"w" * pad} -O"{inner}" x'
    return level


def test_each_nested_pager_is_asked_about_once_within_one_budget(monkeypatch) -> None:
    # Work, not time: the pager read asks its kill check about each pager once, the
    # pagers its pagers name included, and the reads of those pagers' texts share one
    # budget of characters. Past it the read lists no more pagers and refuses nothing.
    real = self_kill_git_grep._git_grep_pager_kills
    asked, taken = [0], [0]

    def counting(submitted: str, is_kill: "Callable[..., bool]") -> bool:
        check = self_kill_git_grep._IN_PAGER_CHECK.get()
        if check is not None:  # the kill check reading a pager: count what it takes
            left = check[2][0]
            answer = real(submitted, is_kill)
            taken[0] += left - check[2][0]
            return answer

        def counted(*args: object, **kwargs: object) -> bool:
            asked[0] += 1
            return is_kill(*args, **kwargs)

        return real(submitted, counted)

    monkeypatch.setattr(self_kill_git_grep, "_git_grep_pager_kills", counting)

    def asks(cmd: str) -> int:
        asked[0] = taken[0] = 0
        security._self_kill_span(cmd.lower(), raw_text=cmd)
        return asked[0]

    assert [asks(_nested_pager(depth)) for depth in (1, 2, 6)] == [1, 2, 6]
    budget = call_views.SUBSTITUTION_BUDGET_CHARS
    deep = _nested_pager(8, pad=1000)
    assert sum(len(_nested_pager(depth, pad=1000)) for depth in range(8)) > budget
    assert len(deep) < paths.MAX_SCANNABLE_COMMAND_CHARS
    assert asks(deep) < 8
    assert 0 < taken[0] <= budget
    # The innermost pager is ``cat``: allowed, as on main.
    assert _verdict(deep) is None


_LONG = "x=" + "a" * 7000 + "; less $x "


@pytest.mark.parametrize("depth", [1, 2])
@pytest.mark.parametrize(
    ("tail", "kills"), [(f"{_TARGET}.log", False), (f"; {_K} -f {_TARGET}", True)]
)
def test_the_kill_checks_reads_of_a_pager_charge_the_separate_scope(
    depth: int, tail: str, kills: bool
) -> None:
    # The kill check reads each pager in the call's separate scope, so what the pager's
    # own 7,000-character value adds there is charged to that scope's budget, never the
    # call's: the pager that reads a log is allowed, as on main, and the one that names
    # a kill is refused for it.
    cmd = f"git grep -e y -O'{_LONG}{tail}' x"
    for _ in range(depth - 1):
        cmd = 'git grep -e y -O"' + cmd.replace("$", "\\$") + '" x'
    assert _is_kill(cmd) is kills, _verdict(cmd)
    assert kills or _verdict(cmd) is None, _verdict(cmd)

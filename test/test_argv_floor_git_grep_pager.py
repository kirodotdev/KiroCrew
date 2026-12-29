"""The self-protection kill floor reads the pager a ``git grep`` opens.

``git grep`` runs a pager over its matches: ``-O`` / ``--open-files-in-pager``, a
``-c core.pager=`` / ``-c pager.grep=`` global option, or ``GIT_PAGER`` / ``PAGER`` in
its environment. The kill floor reads those pagers with the git/tar floor's own
extractor, ``argv_floor_git_grammar._git_grep_pagers``, and refuses a ``git grep``
whose pager kills the product. What the read leaves out is a stated limit
(``docs/system-specs/modules/security.md``) and is allowed as it is on main.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from denied_commands_security_helpers import _interpreter_work, _linear_work

from kiro_crew import platform_compat, security
from kiro_crew.security import (
    argv_floor_self,
    call_views,
    paths,
    shell_commands,
    shell_normalizer_redirects,
)
from kiro_crew.security.argv_floor_git_grammar import _git_grep_pagers, _git_verb_at
from kiro_crew.security.denied_rules import _SELF_PROTECTION_FLOOR_BY_ID
from kiro_crew.security.deny_waiver import deny_reason_key

# Assembled from parts so no literal kill command appears in this file.
_K = "pk" + "ill"
_TARGET = "kiro" + "crew"
_FILE = "src/kiro_crew/x.py"
_CMD = f"{_K} -f {_TARGET}"


def _pager() -> Any:
    # Imported when a test runs, so the tables above still run where the module is absent.
    return importlib.import_module("kiro_crew.security.self_kill_git_pager")


def _reason(cmd: str) -> str:
    return security.is_denied(cmd) or ""


_KILL_ID = "self-protection-" + "kill"


def _is_kill(cmd: str) -> bool:
    return _KILL_ID in _reason(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        # The issue's forms 2 to 5.
        f"git grep -nO'{_CMD} #' -e '*;' -- {_FILE}",
        f"git -c core.pager='{_CMD}' grep -e '*;' -- {_FILE}",
        f"GIT_PAGER='{_CMD}' git grep -e '*;' -- {_FILE}",
        f"a=('-O{_CMD} #'); git grep \"${{a[@]}}\" -e '*;' -- {_FILE}",
        # The other pager sources and spellings.
        f"PAGER='{_CMD}' git grep -e x -- {_FILE}",
        f"git -c pager.grep='{_CMD}' grep -e x -- {_FILE}",
        f"git -c Core.Pager='{_CMD}' grep -e x -- {_FILE}",
        f"git grep -e x --open-files-in-pager='{_CMD}' -- {_FILE}",
        f"a=(-n '-O{_CMD} #'); git grep \"${{a[@]}}\" -e x -- {_FILE}",
        # Wrappers and nested shells.
        f"sudo -H git grep -nO'{_CMD}' -e x -- {_FILE}",
        f"sudo -u git git grep -nO'{_CMD}' -e x -- {_FILE}",
        f"env -C . git grep -nO'{_CMD}' -e x -- {_FILE}",
        f"env GIT_PAGER='{_CMD}' git grep -e x -- {_FILE}",
        f"xargs -P 4 git grep -nO'{_CMD}' -e x -- {_FILE}",
        f"bash -c \"git grep -nO'{_CMD}' -e x -- {_FILE}\"",
        f"( git grep -nO'{_CMD}' -e x -- {_FILE} )",
        f"f(){{ git grep -nO'{_CMD}' -e x -- {_FILE}; }}",
        # Program names in another case or with the Windows suffix.
        f"GIT grep -nO'{_CMD}' -e x -- {_FILE}",
        f"git.exe grep -nO'{_CMD}' -e x -- src",
        # A separator glued to a word ends its command, a ``&&`` too, so a later
        # ``git grep`` is read, and one glued after an array use is its own word.
        f"git grep -e x -- {_FILE}; git grep -nO'{_CMD} #' -e y -- {_FILE}",
        f"git grep -e x -- {_FILE};git grep -nO'{_CMD} #' x",
        f"git grep -e x -- {_FILE}; GIT_PAGER='{_CMD}' git grep -e y -- {_FILE}",
        f"git grep -e x -- {_FILE};GIT_PAGER='{_CMD}' git grep -e y -- {_FILE}",
        f"cat >f;git grep -nO'{_CMD} #' x",
        f"cat 2>/dev/null;git grep -nO'{_CMD} #' x",
        f"a=('-O{_CMD} #'); git grep \"${{a[@]}}\"; echo",
        f"a=('-O{_CMD} #'); git grep -e x \"${{a[@]}}\"|cat",
        f"a=('-O{_CMD} #'); git grep -e x \"${{a[@]}}\"&&echo",
        f"a=('-O{_CMD} #'); cat >f;git grep \"${{a[@]}}\" x",
        f"cd src&&git grep -nO'{_CMD}' -e x -- {_FILE}",
        f"cd src&& sudo git grep -nO'{_CMD}' -e x -- {_FILE}",
        f'a=(-n); b=(\'-O{_CMD} #\'); git grep "${{a[@]}}"&& git grep "${{b[@]}}" x',
        f'a=(-n); b=(\'-O{_CMD} #\'); git grep "${{a[@]}}"&&true&& git grep "${{b[@]}}" x',
        # A here-document body is blanked, not the commands around it.
        f"cat <<'EOF' > f\nx\nEOF\ngit grep -nO'{_CMD} #' x",
        f"git grep -nO'{_CMD} #' -f - x <<'EOF'\npattern\nEOF",
        f"git commit -F - <<'EOF'\nfix\nEOF\ngit grep -nO'{_CMD} #' x",
    ],
)
def test_a_git_grep_whose_pager_kills_the_product_is_refused(
    cmd: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The floor reads the command as bash runs it. A Windows gate first judges PowerShell's
    # script-block reading (``"${a[@]}"`` becomes ``"${a[@] }"``, which the floor does not
    # expand) and answers with that reading's refusal: the same kill row, as its pattern.
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert _is_kill(cmd), _reason(cmd)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert deny_reason_key(_reason(cmd)) == _SELF_PROTECTION_FLOOR_BY_ID[_KILL_ID], _reason(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        # Form 1: git parses grep with KEEP_DASHDASH | STOP_AT_NON_OPTION, so a word
        # after ``--`` is a pathspec and no pager runs.
        f"git grep -e x -- {_FILE} -O'{_CMD} #'",
        f"git grep -n {_K} -- {_FILE}",
        f"git grep -e '{_CMD}' -- src",
        # An ``-e`` / ``-f`` value is a pattern or a file, however it opens.
        f'git grep -n -e "--upload-pack=\'{_CMD}" -- test',
        f'git grep -n -F -e "--exec={_CMD}" -- docs',
        f"git grep -e '-O{_CMD}' -- src",
        f"git grep -nf '--open-files-in-pager={_CMD}' -- src",
        f"git grep -e'go {_CMD}' -- src",
        f'git grep -nF -- "--upload-pack=\'{_CMD}" test',
        f'git grep -Fn -- "--upload-pack=\'{_CMD}" test',
        f"git grep -Ei -- '-o {_CMD}' src",
        f"git grep -e'TODO' -- src '--x={_CMD}'",
        f"git grep -n -e '-type f' -- src '--x={_CMD}'",
        # A separator glued to a word ends the read, a quoted one in a pattern too: what
        # follows is the next command, and a pager after it is a stated limit.
        f"git grep -n -e '{_CMD}'; git log --oneline --grep='{_CMD}'",
        f"git grep -nF '{_CMD}'; git log --oneline --grep='{_CMD}'",
        f"git grep -n -e TODO; gh pr comment 1 --body='{_CMD} is refused now'",
        f"git grep -ne TODO&&gh pr comment 1 --body='{_CMD} is refused now'",
        f"git grep -e 'a;b' -nO'{_CMD} #' -- {_FILE}",
        f"git grep -ie'no {_CMD}' -- src",
        f'git grep -nFe "--upload-pack=\'{_CMD}" -- test',
        f"git grep -n -Ee '-o {_CMD}' -- src",
        f'git grep -oe "--upload-pack=\'{_CMD}" -- test',
        f"git grep -nO'less' -e x -- {_FILE}",
        f"git -c core.pager=less grep -e x -- {_FILE}",
        f"GIT_PAGER=cat git grep -e x -- {_FILE}",
        f"PAGER='less -R' git grep -e x -- {_FILE}",
        # A ``git`` behind another word is that word's argument, as on main: a data
        # consumer's, an unknown program's, the hook's ``Running:`` title's and a wrapper
        # option's value (``sudo -u git grep`` runs ``grep``), an array literal's
        # element, and a word after an empty word, a ``{``, a comment or a quoted ``&``.
        f"echo git grep -nO'{_CMD}'",
        f"foo git grep -nO'{_CMD}' -e x -- {_FILE}",
        f"Running: echo git grep -nO'{_CMD}'",
        f"sudo -u git grep -nO'{_CMD}' -e x -- {_FILE}",
        f"a=(x git grep '-O{_CMD}')",
        f"echo \"\" git grep -nO'{_CMD}'",
        f"echo {{ git grep -nO'{_CMD}'",
        f"echo x # git grep -nO'{_CMD}'",
        f"echo 'a&b' git grep -nO'{_CMD}'",
        f"git log --grep '{_CMD}'",
        f"cat <<'EOF' > notes.md\ngit grep -nO'{_CMD} #' -e x -- {_FILE}\nEOF",
        # Stated limits, allowed as on main: an assignment in an earlier command, an
        # explicit index, and a ``--config-env`` (its value names a variable).
        f"export GIT_PAGER='{_CMD}'; git grep -e x -- {_FILE}",
        f"a=('-O{_CMD} #'); git grep \"${{a[0]}}\" -e x -- {_FILE}",
        f"git --config-env=core.pager=P grep -e x -- {_FILE}",
        f"GIT_PAGER='{_CMD}'; git grep -e x -- {_FILE}",
        # A lone ``&`` glued to a word stays in it, as the kill check's Windows reader
        # leaves it (``2>&1`` is a redirection).
        f"make x&git grep -nO'{_CMD}' -e x -- {_FILE}",
        # A command boundary still separates a git grep from the next command's words,
        # a separator glued to a word too.
        f"git grep -e x -- {_FILE}; echo -O'{_CMD}'",
        f"git grep -n x src; gh pr comment 1 --body=\"git grep -nO'{_CMD}' x\"",
        f"ls; git grep -n x -- {_FILE}",
        f"git; grep -nO'{_CMD}' x",
        # A here-document body is not read, whatever its command, its tag or what stands
        # beside it.
        f"git commit -F - <<'EOF'\nfix: x\n\n    git grep -nO'{_CMD} #' -e x -- {_FILE}\nEOF",
        f"gh issue comment 1 --body-file - <<'EOF'\nGIT_PAGER='{_CMD}' git grep -e x\nEOF",
        f"bash <<'EOF'\ngit -c core.pager='{_CMD}' grep -e x -- {_FILE}\nEOF",
        f"git commit -F - <<EOF\nmsg\neof\ngit grep -nO'{_CMD} #' x\nEOF",
        f"gh pr create --title \"fix(security): read the git grep pager\" --body-file - <<'EOF'\n"
        f"Refuses, as the {_TARGET} kill floor:\n\n    GIT_PAGER='{_CMD}' git grep -e x -- src\nEOF",
        f"gh pr create --title 'fix: a | b' --body-file - <<'EOF'\nGIT_PAGER='{_CMD}' git grep x\nEOF",
        f"gh pr create --title \"a | b\" --body \"$(cat <<'EOF'\nGIT_PAGER='{_CMD}' git grep x\nEOF\n)\"",
        f"git commit -F - <<'EOF' 2>&1 | tail -3\nfix: x\n\n    git -c core.pager='{_CMD}' grep -e x\nEOF",
        f"cat >> notes.md <<'EOF' && git diff --stat | tail -5\nGIT_PAGER='{_CMD}' git grep x\nEOF",
        f"git commit -F - <<EOF\nfix: read the git grep pager under $KIROCREW_HOME\n\n"
        f"    git -c core.pager='{_CMD}' grep -e x\nEOF",
        f"cat > notes.md <<'EOF'\nGIT_PAGER='{_CMD}' git grep x\nEOF\n"
        f"[ -f notes.md ] && git grep -n _git_grep_pagers -- src",
    ],
)
def test_a_git_grep_with_no_killing_pager_is_allowed(cmd: str) -> None:
    assert _reason(cmd) == ""


# git grep's options that take a value, each with its value attached, attached and ending
# in ``e`` / ``f`` / ``O``, detached, and detached but spelled as an option, then the no-value
# letters git spells in the other case. The option word after each is one git reads, so
# a pager it names runs (``_PAGER_AFTER``); after the words in ``_PAGER_IS_THE_VALUE`` it is
# that option's pattern, file or number instead. Both tables were run through git's own
# parser with a pager that writes a marker file. ``-A`` / ``-C`` read as ``-a`` / ``-c``,
# so a pager word detached after them is read (git rejects it there as no number).
_VALUE_LONGS = ("--after-context", "--before-context", "--context", "--max-count", "--max-depth")
_PAGER_AFTER = [
    *(f"-{letter}{value}" for letter in "ef" for value in ("x", "xe", "xf", "xO")),
    *(f"-{letter} {value}" for letter in "ef" for value in ("x", "-e", "-f", "-O", "--")),
    *(f"-{letter}1" for letter in "ABCm"),
    *(f"-{letter} {value}" for letter in "ABCm" for value in ("1", "-1")),
    *(f"{option} 1" for option in (*_VALUE_LONGS, "--threads")),
    *(f"{option}=1" for option in _VALUE_LONGS),
    "--max-depth -1",
    *("-E", "-F", "-iF", "-Ei", "-o", "-c", "-a", "-nFe x", "-A1m", "-a1m 1"),
]
_PAGER_IS_THE_VALUE = [
    *("-e", "-f", "-ie", "-Fe", "-oe", "-nf", "-Ee", "-ce", "-af"),
    *(f"-{letter}" for letter in "Bm"),
    *(f"{option}" for option in (*_VALUE_LONGS, "--threads")),
]


@pytest.mark.parametrize("options", _PAGER_AFTER)
def test_the_option_after_an_options_value_is_read(options: str) -> None:
    assert _is_kill(f"git grep {options} -O'{_CMD}' -e x -- {_FILE}"), options
    assert _reason(f"git grep {options} -Oless -e x -- {_FILE}") == ""


@pytest.mark.parametrize("options", _PAGER_IS_THE_VALUE)
def test_an_options_value_is_never_read_as_an_option(options: str) -> None:
    assert _reason(f"git grep {options} -O'{_CMD}' -e x -- {_FILE}") == ""


def test_a_command_read_without_its_case_reads_e_and_f_as_taking_a_value() -> None:
    # With no command as written, ``-F`` / ``-E`` read as ``-f`` / ``-e`` and ``-o`` may be ``-O``.
    assert not argv_floor_self._is_self_kill(f"git grep -f -o'{_CMD}' -e x -- {_FILE}")
    assert argv_floor_self._is_self_kill(f"git grep -ex -o'{_CMD}' -- {_FILE}")
    assert security.is_denied(f"git grep -F -O'{_CMD}' -e x -- {_FILE}")


@pytest.mark.parametrize(
    "cmd",
    [
        f"git -c alias.g=grep g -O'{_CMD}' -e x -- {_FILE}",
        f"git -c alias.x='grep -O\"{_CMD}\" -e x' x",
        f"git -c alias.x='!git grep -O\"{_CMD}\" -e x' x",
        f"git -c alias.g='!git' g grep -O'{_CMD}' -e x",
        f"x=-o; git grep ${{x^^}}'{_CMD}' -e x -- {_FILE}",
        f"x=o; git grep -n${{x^^}}'{_CMD}' -e x -- {_FILE}",
    ],
)
def test_a_lower_case_o_is_read_as_a_possible_pager_option(cmd: str) -> None:
    # A command git runs from an alias reaches the read lower-cased, and the read shows the
    # value a case-changing expansion upper-cases as written: either ``-o`` can be ``-O``.
    assert _is_kill(cmd)


def test_the_extractor_reads_each_pager_source() -> None:
    tokens = ["-no" + _CMD, "--open=less", "-e", "x", "--", "-ovim"]
    overrides = [
        ("-c", "core.pager=" + _CMD),
        ("-c", "pager.grep=more"),
        ("-c", "core.editor=vi"),
        ("--config-env", "core.pager=p"),
    ]
    env = {"git_pager": ["cat"], "pager": ["less -r"], "editor": ["vi"]}
    assert list(_git_grep_pagers("grep", tokens, overrides, env)) == [
        _CMD,
        "less",
        _CMD,
        "more",
        "cat",
        "less -r",
    ]
    assert list(_git_grep_pagers("log", tokens, overrides, env)) == []


def test_the_git_tar_floor_call_reads_only_the_options() -> None:
    # The git/tar floor reads env and every -c value itself and calls with the defaults.
    tokens = ["-io" + _CMD, "--max-depth=2", "-e", "x", "--", "-ovim"]
    assert list(_git_grep_pagers("grep", tokens)) == [_CMD, "2"]


def test_the_verb_is_read_from_a_start() -> None:
    words = ["sudo", "git", "-c", "core.pager=x", "grep", "-e", "x"]
    assert _git_verb_at(words, start=2) == (4, "grep", [("-c", "core.pager=x")])
    assert _git_verb_at(words[2:]) == (2, "grep", [("-c", "core.pager=x")])


def test_array_assignments_join_the_elements_array_elements_keeps() -> None:
    tokens = ["a=(-n", "-o" + _K + ")", ";", "a=(other)", "b=(x", "y)"]
    assert shell_normalizer_redirects._array_elements(tokens) == {
        "a": ["-n", "-o" + _K],
        "b": ["x", "y"],
    }
    assert shell_normalizer_redirects._array_assignments(tokens) == {"a": "-n -o" + _K, "b": "x y"}


# ---- cost -----------------------------------------------------------------------


def _frame_work(words: "list[str]") -> int:
    return _interpreter_work(lambda: list(_pager()._frame_grep_pagers(words)))


@pytest.mark.parametrize(
    "build",
    [
        # Many commands: each is read to its own end, never to the frame's.
        lambda n: ["git", "grep", "-e", "x", "--", "f", ";"] * n,
        # Many uses of one array, each expanded once.
        lambda n: ["a=(-n", "-i)", ";", "git", "grep"] + ["${a[@]}"] * n,
        # A long run of flag letters before the pager.
        lambda n: ["git", "grep", "-" + "n" * n + "o" + _K],
        # Many git words in one command (``sudo -u git git ...``), and many ``git grep``
        # words in one, read once from the first.
        lambda n: ["git"] * n + ["grep", "-e", "x"],
        lambda n: ["git", "grep"] * n,
        # Many ``git`` words a wrapper's options take: the run position is read once.
        lambda n: ["a=(-n", "-i)", ";", "sudo"] + ["-u", "git"] * n + ["grep", "${a[@]}"],
        # Commands a glued separator ends, each read once: a later ``git grep`` an
        # earlier read passed, and a ``git`` word an earlier verb search passed.
        lambda n: ["git", "grep", "x;"] * n,
        lambda n: ["x;git", "grep", "x"] * n,
        lambda n: ["git"] + ["-c", "a;git"] * n + ["grep"],
        lambda n: ["a=(-n", "-i)", ";", "git", "grep"] + ["${a[@]};"] * n,
    ],
)
def test_the_frame_read_is_linear(build: "Callable[[int], list[str]]") -> None:
    # A first read fills the caches the reader's helpers keep, which no later one pays.
    _frame_work(build(1))
    assert _linear_work([_frame_work(build(n)) for n in (400, 800, 1200)])


class _WalkedWords(list[str]):
    # Iterated in Python, so an iterator walked from index zero is counted per word.
    def __iter__(self) -> "Iterator[str]":
        for word in list.__iter__(self):
            yield word


@pytest.mark.parametrize(
    "build",
    [
        lambda n: ["git", "grep", "-e", "x", ";"] * n,
        lambda n: ["git", "grep", "x;"] * n,
        lambda n: ["a=(-n", "-i)", ";"] + ["git", "grep", "${a[@]}", ";"] * n,
    ],
)
def test_each_command_is_read_from_its_own_start(build: "Callable[[int], list[str]]") -> None:
    def work(n: int) -> int:
        return _frame_work(_WalkedWords(build(n)))

    work(1)
    assert _linear_work([work(n) for n in (400, 800, 1200)])


_HUGE = 50_000


@pytest.mark.parametrize(
    "cmd",
    [
        "git grep -" + "o" * _HUGE + f"'{_CMD}' -- {_FILE}",
        "git grep -" + "no" * _HUGE + f"'{_CMD}' -- {_FILE}",
    ],
    ids=["clustered-o", "clustered-no"],
)
def test_an_absurd_pager_read_ends_with_a_verdict(cmd: str) -> None:
    # Every pager and every expansion is charged to the gate call's substitution budget,
    # so a read past it stops and the gate refuses on the spent budget (an absurd array
    # read: ``test_a_read_past_the_budget_stops_and_the_gate_refuses_on_it``).
    assert _reason(cmd)


def test_a_read_past_the_budget_stops_and_the_gate_refuses_on_it() -> None:
    elements = " ".join(["-n"] * 500)
    cmd = f"a=({elements} '-O{_CMD} #'); git grep -e x -- {_TARGET}" + ' "${a[@]}"' * 50
    # Inside the scan ceiling, so the budget, not the size refusal, is what answers.
    assert len(cmd) <= paths.MAX_SCANNABLE_COMMAND_CHARS

    def read() -> "tuple[bool, bool]":
        return _pager().git_grep_pager_kills(cmd.lower()), call_views.substitution_budget_spent()

    assert call_views.sharing_views(read)() == (False, True)
    assert call_views._SUBSTITUTION_REFUSAL in _reason(cmd)


_PATHS = " ".join(f"src/kiro_crew/security/module_{i:02d}.py" for i in range(30))


_OPTIONS = " ".join(["--max-depth=1"] * 80)


@pytest.mark.parametrize("uses, refused", [(5, False), (10, False), (25, True)])
def test_a_frames_array_uses_are_charged_once_as_its_variable_uses_are(
    uses: int, refused: bool
) -> None:
    # The kill floor reads one command in more than one frame. A frame's array uses are
    # charged together, once per frame, so ``"${opts[@]}"`` costs what ``$p`` holding
    # the same words costs: allowed at the same count, refused on the budget at the same.
    array = f"opts=({_OPTIONS}); " + "; ".join(
        f'git grep -n pattern{i} "${{opts[@]}}"' for i in range(uses)
    )
    scalar = f"p='{_OPTIONS}'; " + "; ".join(f"git grep -n pattern{i} $p" for i in range(uses))
    assert max(len(array), len(scalar)) <= paths.MAX_SCANNABLE_COMMAND_CHARS
    verdict = security.is_denied(array)
    assert verdict == security.is_denied(scalar)
    assert bool(verdict) is refused
    assert not refused or call_views._SUBSTITUTION_REFUSAL in (verdict or "")


def test_an_array_use_behind_another_word_is_not_charged() -> None:
    # A ``git`` behind ``echo`` is its argument, so its array uses are not read and the
    # line stays allowed, as on main.
    array = f"opts=({_OPTIONS}); " + "; ".join(
        f'echo git grep -n pattern{i} "${{opts[@]}}"' for i in range(25)
    )
    assert _reason(array) == ""


@pytest.mark.parametrize("lead", ["", "-n ", "-- "])
def test_a_use_is_charged_only_for_the_elements_it_is_read_as(lead: str) -> None:
    # Each element that can steer git is read, and a run of operands reads as its first:
    # 25 uses of a file-name array, with or without one option, stay allowed, as on main.
    array = f"files=({lead}{_PATHS}); " + "; ".join(
        f'git grep -n pattern{i} "${{files[@]}}"' for i in range(25)
    )
    assert _reason(array) == ""
    assert list(_pager()._frame_grep_pagers(["a=(x", "y)", ";", "git", "grep", "${a[@]}"])) == []


def _bodies_work(n: int) -> int:
    text = "".join(f"git commit -F - <<'EOF'\nmsg {i}\nEOF\n" for i in range(n)) + "git grep x"
    return _interpreter_work(lambda: _pager()._without_bodies(text))


def test_the_body_view_is_linear() -> None:
    assert _linear_work([_bodies_work(n) for n in (100, 200, 300)])


def test_the_body_view_copies_the_text_once(monkeypatch: pytest.MonkeyPatch) -> None:
    # Counts the characters each slice or concatenation of the text builds; the reader
    # gets a plain copy, so only the view's own copies are counted.
    real = shell_commands.read_commands
    monkeypatch.setattr(_pager(), "read_commands", lambda t, *a, **k: real(str(t), *a, **k))

    def copied(n: int) -> int:
        count = 0

        class Counted(str):
            def __getitem__(self, key: Any) -> str:
                return counted(str.__getitem__(self, key))

            def __add__(self, other: str) -> str:
                return counted(str.__add__(self, other))

            def __radd__(self, other: str) -> str:
                return counted(str.__add__(other, self))

        def counted(piece: str) -> str:
            nonlocal count
            count += len(piece)
            return Counted(piece)

        text = "".join(f"git commit -F - <<'EOF'\nMsg {i}\nEOF\n" for i in range(n)) + "git grep x"
        view = _pager()._without_bodies(Counted(text))
        assert view == _pager()._without_bodies(text)
        return count

    assert _linear_work([copied(n) for n in (100, 200, 300)])


def test_the_kill_predicate_itself_reads_the_pager() -> None:
    assert argv_floor_self._is_self_kill(f"git grep -no'{_CMD}' -e x -- {_FILE}")
    assert not argv_floor_self._is_self_kill(f"git grep -e x -- {_FILE} -o'{_CMD}'")

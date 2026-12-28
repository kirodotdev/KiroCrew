"""The shared quote-aware command reader (``security/shell_commands.py``).

Two halves: what the reader yields per command (words with quote state and raw
offsets, redirections including leading ones, the live separator), and parity --
the ``rm`` floor and the ``-d @`` carve-out moved onto the reader give the same
answer as the readings they replaced, kept below as the oracle.
"""

from __future__ import annotations

import random
import re

import pytest

from kiro_crew.security import deny_gate_nesting, exfil_bash, rm_floor
from kiro_crew.security import shell_normalizer as _shell
from kiro_crew.security import shell_normalizer_walk as _walk
from kiro_crew.security.deny_gate import is_denied
from kiro_crew.security.shell_commands import SUBST, pipelines, read_commands


def _shape(text: str) -> "list[tuple[str, list[str], list[tuple[str, str | None]]]]":
    """(separator, argv raws, (redirect raw, target raw)) per command."""
    return [
        (
            cmd.separator,
            [word.raw for word in cmd.argv],
            [(op.raw, target.raw if target else None) for op, target in cmd.redirects],
        )
        for cmd in read_commands(text)
    ]


class TestReader:
    def test_a_quoted_separator_or_redirect_stays_one_word(self):
        assert _shape("echo ';' '>' \"a|b\" x\\;y") == [
            ("", ["echo", "';'", "'>'", '"a|b"', "x\\;y"], []),
        ]

    @pytest.mark.parametrize("separator", ["&&", "||", ";", "|"])
    def test_a_continuation_after_a_separator_is_not_the_next_program(self, separator):
        # bash joins ``cd repo && \``-newline ``cat x`` into ``cd repo && cat x``
        for text in (f"cd repo {separator} \\\n  cat x", f"cd repo {separator}\\\n\\\ncat x"):
            commands = read_commands(text, heredocs=True)
            assert [word.raw for word in commands[-1].argv] == ["cat", "x"], repr(text)

    def test_a_quoted_semicolon_redirect_target_is_the_target_not_a_cut(self):
        assert _shape("bash -c 2> ';' 'wipe'") == [
            ("", ["bash", "-c", "'wipe'"], [("2>", "';'")]),
        ]

    @pytest.mark.parametrize(
        ("text", "separator"),
        [("a&&b", "&&"), ("a&b", "&"), ("a||b", "||"), ("a|b", "|"), ("a;b", ";"), ("a\nb", "\n")],
    )
    def test_a_glued_control_operator_ends_the_command(self, text, separator):
        assert _shape(text) == [(separator, ["a"], []), ("", ["b"], [])]

    def test_a_leading_redirect_is_kept_and_its_target_is_not_argv(self):
        assert _shape("2>/dev/null gh api x") == [("", ["gh", "api", "x"], [("2>/dev/null", None)])]
        assert _shape("2> err {fd}>out gh api") == [
            ("", ["gh", "api"], [("2>", "err"), ("{fd}>out", None)]),
        ]

    def test_an_fd_dup_is_part_of_the_redirect_not_a_background_cut(self):
        assert _shape("cmd 2>&1 >> log") == [("", ["cmd"], [("2>&1", None), (">>", "log")])]

    def test_a_digit_glued_to_a_path_is_not_an_fd_prefix(self):
        assert _shape("cat /tmp/2>x") == [("", ["cat", "/tmp/2"], [(">x", None)])]

    def test_a_heredoc_stops_the_read(self):
        commands = read_commands("cat <<EOF\nbody; more\nEOF")
        assert [c.separator for c in commands] == ["<<"]

    @pytest.mark.parametrize("text", ["x=$((1<<2))\nnext", "((1<<2))\nnext"])
    def test_a_shift_in_arithmetic_opens_no_heredoc(self, text):
        commands = read_commands(text, heredocs=True)
        assert [c.heredocs for c in commands] == [()] * len(commands)
        assert [w.raw for w in commands[-1].argv] == ["next"]

    def test_a_heredoc_after_a_shift_is_still_read(self):
        commands = read_commands("((1<<2))\ncat <<'EOF'\nbody\nEOF\nnext", heredocs=True)
        docs = [(c.argv[0].raw, [d.body for d in c.heredocs]) for c in commands if c.heredocs]
        assert docs == [("cat", ["body\n"])]
        assert [w.raw for w in commands[-1].argv] == ["next"]

    def test_an_unclosed_arithmetic_keeps_its_heredoc(self):
        (doc,) = [d for c in read_commands("x=$((1<<2\nbody", heredocs=True) for d in c.heredocs]
        assert doc.body == "body"

    def test_a_dollar_arithmetic_that_is_a_subshell_keeps_its_heredoc(self):
        text = "n=$((cat <<'EOF'\nbody\nEOF\n) | wc -l)"
        docs = [
            (c.argv[0].raw, d.body) for c in read_commands(text, heredocs=True) for d in c.heredocs
        ]
        assert docs == [("cat", "body\n")]

    def test_the_default_read_still_stops_at_a_shift(self):
        assert _shape("x=$((1<<2))\nnext") == [("(", ["x=$"], []), ("(", [], []), ("<<", ["1"], [])]
        assert _shape("((1<<2))\nnext") == [("(", [], []), ("(", [], []), ("<<", ["1"], [])]

    def test_a_comment_is_skipped_to_its_newline(self):
        assert _shape("a # b; c\nd") == [("\n", ["a"], []), ("", ["d"], [])]

    def test_a_double_quoted_substitution_is_read_first_and_left_as_one_step(self):
        commands = read_commands('echo "x$(inner a;b)y" z')
        assert [[w.raw for w in c.argv] for c in commands] == [
            ["inner", "a"],
            ["b"],
            ["echo", f'"x{SUBST}y"', "z"],
        ]

    @pytest.mark.parametrize("body", ["it's done", 'say "hi', "open ( paren"])
    def test_a_quoted_substitution_ends_past_its_heredoc_body(self, body):
        # A heredoc body is data: its quote or open paren does not hide bash's ``)``. A
        # nested read lists main's reading after it too, so look for the span in each.
        text = f"git commit -m \"$(cat <<'EOF'\n{body}\nEOF\n)\" && gh pr create --fill"
        for nested in (False, True):
            commands = read_commands(text, nested=nested)
            spans = [
                text[s.start : s.end] for cmd in commands for s in cmd.steps if s.text == SUBST
            ]
            assert f"$(cat <<'EOF'\n{body}\nEOF\n)" in spans
            assert ["gh", "pr", "create", "--fill"] in [[w.raw for w in c.argv] for c in commands]

    @pytest.mark.parametrize(
        "text",
        [
            "echo \"$(cat <<'EOF'\nfix it\nEOF)\" && gh pr merge 5",
            'x="$(echo $((1 <<\n2)))" && gh pr merge 5',
            "git commit -m \"$(cat <<'EOF'\nmsg\nEOF)\" && gh pr merge 5 && "
            "gh pr comment 5 --body \"$(cat <<'EOF'\nthanks\nEOF\n)\"",
            'x="$(echo $((1 <<\n(2\n\n))) "\'")"; gh pr merge 5',
        ],
    )
    def test_a_close_past_heredocs_reads_every_command_the_paren_walk_reads(self, text):
        # A body that never ends, a shift held in arithmetic, a tag line glued to the ``)``:
        # whatever the heredoc reading makes of them, no command main reads is lost.
        for heredocs in (False, True):
            argvs = [[w.raw for w in cmd.argv] for cmd in read_commands(text, heredocs=heredocs)]
            assert ["gh", "pr", "merge", "5"] in argvs

    def test_a_close_past_heredocs_keeps_the_words_of_a_command_the_paren_walk_reads(self):
        # The new close cuts the inner ``$(`` at the quoted ``)``; main's whole command stays.
        text = 'echo "$(cat <<\'EOF\'\nit\'s\nEOF\necho "$(gh pr merge ")" 5)")"'
        argvs = [[w.raw for w in cmd.argv] for cmd in read_commands(text, heredocs=True)]
        assert ["gh", "pr", "merge", '")"', "5"] in argvs

    def test_a_close_past_heredocs_keeps_the_pipes_the_paren_walk_reads(self):
        # The new close cuts the inner ``$(`` at the quoted ``)``; main's ``echo … | sh`` stays.
        text = 'git commit -m "$(cat <<\'EOF\'\nit\'s done\nEOF\necho "$(echo "ls\n)" | sh)")"'
        piped = [
            [[w.raw for w in c.argv] for c in p]
            for p in pipelines(read_commands(text, heredocs=True))
        ]
        assert [["echo", '"ls\n)"'], ["sh"]] in piped

    def test_a_close_past_heredocs_keeps_the_heredoc_bodies_the_paren_walk_reads(self):
        # The second ``$(`` keeps the paren walk's early close at ``a)``; main's whole body stays.
        text = (
            "git commit -m \"$(cat <<'EOF'\nit's done\nEOF\n)\" && gh pr comment 5 --body "
            '"$(cat <<\'EOF\'\nfix a) and say "hi\nEOF\n)"; ls ~'
        )
        bodies = [doc.body for cmd in read_commands(text, heredocs=True) for doc in cmd.heredocs]
        assert 'fix a) and say "hi\n' in bodies

    def test_a_home_subpath_read_twice_is_still_a_subpath(self):
        # The line lists main's reading beside its own, so ``$HOME`` is read twice; the
        # rm floor's home view swaps it once, and ``$HOME/tmp`` stays a subpath.
        text = (
            "git commit -m \"$(cat <<'EOF'\nFix it; it's done\nEOF\n)\" && "
            'bash -c "rm -rf $HOME/tmp"'
        )
        assert rm_floor._rm_wipe_targets_nested(text) == set()
        assert is_denied(text) is None

    @pytest.mark.parametrize(
        "unit",
        ['echo "$(cat <<E\n(\nE\n)" ', 'echo "$(cat <<E\nx\nE\n', 'echo "$(x <<E\n'],
        ids=["paren-in-body", "nested", "nested-unclosed"],
    )
    def test_a_line_of_heredoc_substitutions_reads_in_linear_steps(self, monkeypatch, unit):
        # Counted, not timed: every paren walk, the re-read's included, steps through the
        # quote machine in its own module, so its steps grow with the line, not with
        # substitutions times the line. The patch lands only where the walk reads it.
        real = _walk._iter_shell_chars

        def steps(n):
            count = [0]

            def counting(*args, **kwargs):
                for step in real(*args, **kwargs):
                    count[0] += 1
                    yield step

            with monkeypatch.context() as mp:
                mp.setattr(_walk, "_iter_shell_chars", counting)
                read_commands(unit * n)
            return count[0]

        assert steps(400) < 2.5 * steps(200)

    def test_offsets_and_quote_state_index_the_raw_text(self):
        text = "  ls 'a b'\\ c"
        (cmd,) = read_commands(text)
        word = cmd.words[1]
        assert text[word.start : word.end] == word.raw == "'a b'\\ c"
        # ' a <sp> b ' then the escape pair "\ " then c: the opening quote and the
        # bare c are live syntax, everything between them is quoted or escaped
        assert word.quoted == (False, True, True, True, True, True, False)


# -- Parity oracles: the readings the reader replaced, unchanged ------------------

_ORACLE_CUT_CHARS = frozenset(";&|\n`()")


def _oracle_segments(command: str, track: bool = True) -> "list[str]":
    out: list[str] = []
    seg: list[str] = []
    in_redirect = False
    expansion: list[str] = []
    pos, state = 0, 0
    while pos < len(command):
        text, resume, resume_state = command[pos:], len(command), 0
        dollars = 0
        for step in _shell._iter_shell_chars(text, state):
            dollars = dollars + 1 if step.active and step.char == "$" else 0
            live_syntax = step.active and not expansion
            if live_syntax and text.startswith("<<", step.offset):
                break
            if live_syntax and step.char == "#" and _shell._opens_comment(text, step.offset):
                newline = text.find("\n", step.offset)
                resume = len(command) if newline < 0 else pos + newline
                break
            if step.state == 2 and text.startswith("$(", step.offset):
                body = text[step.offset + 2 :]
                close, proven = _shell._matching_close_paren(body, 0)
                out.extend(_oracle_segments(body[: close - 1 if proven else close], track))
                seg.append(SUBST)
                in_redirect = False
                resume, resume_state = pos + step.offset + 2 + close, 2
                break
            if step.state == 2 and step.char == "`" and len(step.text) == 1:
                closer = _shell._backtick_closer(text, step.offset + 1)
                closed = closer != -1
                end = closer + 1 if closed else len(text)
                out.extend(_oracle_segments(text[step.offset + 1 : end - closed], track))
                seg.append(SUBST)
                in_redirect = False
                resume, resume_state = pos + end, 2
                break
            if track and dollars % 2 and text.startswith(("${", "$["), step.offset):
                expansion.append("}" if text[step.offset + 1] == "{" else "]")
            elif step.active and expansion and step.char == expansion[-1]:
                expansion.pop()
            if step.active and in_redirect and step.char == "&":
                seg.append(step.text)
            elif step.active and step.char in _ORACLE_CUT_CHARS:
                out.append("".join(seg))
                seg = []
                in_redirect = False
            elif step.active and step.char in "<>":
                if in_redirect:
                    seg.append(step.text)
                else:
                    seg.append(" " + rm_floor._pull_trailing_fd_prefix(seg) + step.text)
                    in_redirect = True
            elif step.char in "$~" and (
                len(step.text) == 2 or step.state == 1 or (step.char == "~" and step.state)
            ):
                seg.append("\0")
                in_redirect = False
            else:
                seg.append(step.text)
                in_redirect = False
        pos, state = resume, resume_state
    return [*out, "".join(seg)]


def _oracle_carveout(command: str) -> bool:
    if not exfil_bash._exception_eligible(command):
        return False
    words = re.split(r"[ \t]+", command.strip(" \t"))
    return (
        words[0] in exfil_bash._CARVEOUT_VERBS
        or words[0].lower() == exfil_bash._POWERSHELL_SEARCH_VERB
    )


_WIPE = "rm -" + "rf "  # kept split so this file's text is not itself a wipe command
_HAND_CORPUS = [
    _WIPE + "/",
    _WIPE + "~",
    "echo hi&&" + _WIPE + "~",
    "echo hi&" + _WIPE + "~",
    "a||" + _WIPE + "/",
    "2>/dev/null " + _WIPE + "/",
    "{fd}>x " + _WIPE + "~",
    "/tmp/2>x " + _WIPE + "~",
    _WIPE + "/ 2>&1",
    _WIPE + "~ &>/dev/null",
    _WIPE + "~>|x",
    "echo ';' " + _WIPE + "/",
    "echo '>' x; " + _WIPE + "~",
    'echo "$(' + _WIPE + '~)"',
    'echo "`' + _WIPE + '/`"',
    "cat <<EOF\n" + _WIPE + "/\nEOF",
    "# " + _WIPE + "/\n" + _WIPE + "~",
    "${x:-#} " + _WIPE + "/",
    "$${ " + _WIPE + "~",
    "time -p " + _WIPE + "/",
    "then " + _WIPE + "~",
    "x=1 " + _WIPE + '"$HOME"',
    _WIPE + "\\~",
    _WIPE + "'~'",
    _WIPE + "$'~'",
    "(" + _WIPE + "/)",
    "`" + _WIPE + "~`",
    "${x}" + _WIPE + "~",
    "echo $'a\\'b' ; " + _WIPE + "/",
    "a &&& " + _WIPE + "/",
    "a && && " + _WIPE + "~",
    "bash -c 2> ';' '" + _WIPE + "/'",
    "bash -c 2>/dev/null 'make lint' && git commit -m 'docs: never git push --force to main'",
    "date -" + "d @123",
    "grep -" + "d @x f",
    "'date' -" + "d @1",
    "date\\ x -" + "d @1",
    "  \tdate -" + "d @1",
    "#date -" + "d @1",
    "da\\te -" + "d @1",
    'date"" -' + "d @1",
    "date\u00a0x -" + "d @1",
    "Select-String -Pattern '-" + "d @' a.txt",
    "SELECT-STRING -" + "d @x",
    "'Select-String' -" + "d @x",
    "Select-String\u00a0x -" + "d @x",
    "sls -" + "d @x",
    "",
    "   ",
    "date",
]
_ALPHABET = [
    *" \t;&|\n`()<>'\"\\$~#{}[]-rmf/2EOF",
    "rm",
    " -rf ",
    "~",
    "/",
    "$(",
    "${",
    "<<",
    "date",
]


def _random_corpus(count: int) -> "list[str]":
    rng = random.Random(19473)  # flake-ok: seeded, so the corpus is the same every run
    return ["".join(rng.choice(_ALPHABET) for _ in range(rng.randint(1, 18))) for _ in range(count)]


def _outcome(fn, *args):
    try:
        return fn(*args)
    except Exception as exc:  # the floor fails closed on an error; parity includes the error
        return type(exc)


class TestParity:
    @pytest.mark.parametrize("track", [True, False])
    def test_rm_segments_match_the_replaced_walk(self, track):
        for command in [*_HAND_CORPUS, *_random_corpus(4000)]:
            if "&>" in command or ">|" in command or "<<" in command:
                # one redirect operator to bash; the old walk stopped at ``<<`` and ``<<<``,
                # where the floor now reads on past a heredoc body (pinned in
                # test_shell_heredoc_reader.py); the verdict parity tests still cover these
                continue
            old = _outcome(_oracle_segments, command, track)
            new = _outcome(rm_floor._segments, command, track)
            # ``&&`` / ``||`` end ONE command now, where the old walk left an empty
            # segment between the two cuts; an empty segment holds no words.
            if isinstance(old, list) and isinstance(new, list):
                old, new = [s for s in old if s], [s for s in new if s]
            assert old == new, repr(command)

    def test_rm_targets_match_the_replaced_walk(self, monkeypatch):
        corpus = [*_HAND_CORPUS, *_random_corpus(4000)]
        new = [_outcome(rm_floor._rm_wipe_targets, c) for c in corpus]
        monkeypatch.setattr(rm_floor, "_segments", _oracle_segments)
        old = [_outcome(rm_floor._rm_wipe_targets, c) for c in corpus]
        assert old == new

    def test_deny_verdicts_match_the_replaced_walk(self, monkeypatch):
        corpus = [*_HAND_CORPUS, *_random_corpus(300)]
        new = [is_denied(c) for c in corpus]
        monkeypatch.setattr(rm_floor, "_segments", _oracle_segments)
        old = [is_denied(c) for c in corpus]
        assert old == new

    def test_carveout_matches_the_blank_split_first_word(self):
        for command in [*_HAND_CORPUS, *_random_corpus(4000)]:
            assert exfil_bash._data_at_carveout_allows(command) == _oracle_carveout(command), repr(
                command
            )

    def test_the_wipes_in_the_corpus_stay_refused(self):
        for command in _HAND_CORPUS[:12]:
            assert is_denied(command) is not None, repr(command)


@pytest.mark.parametrize("escaped", [r"\ ", "\\\t", r"\;", r"\&", r"\|", r"\(", r"\>"])
def test_a_hash_after_an_escaped_break_stays_in_its_word(escaped):
    commands = read_commands(f"echo a{escaped}#b; echo next")
    assert [word.raw for word in commands[-1].argv] == ["echo", "next"]


@pytest.mark.parametrize("head", ["echo a #b", r"echo a\\ #b", "#b", "echo a \\\n#b"])
def test_a_hash_at_a_word_start_still_opens_a_comment(head):
    words = [word.raw for cmd in read_commands(f"{head}; echo next") for word in cmd.argv]
    assert "next" not in words


def test_nesting_is_counted_past_a_hash_after_an_escaped_space():
    nested = "echo x"
    for _ in range(deny_gate_nesting._MAX_SUBSTITUTION_DEPTH + 1):
        nested = f"echo $({nested})"
    assert deny_gate_nesting._nested_past_cap(rf"echo a\ #b; {nested}")
    assert not deny_gate_nesting._nested_past_cap(f"echo a #b; {nested}")
    # a continuation in front of the ``#`` leaves a real comment, its quote included
    assert deny_gate_nesting._nested_past_cap(f": \\\n# '\n{nested}\n# '")

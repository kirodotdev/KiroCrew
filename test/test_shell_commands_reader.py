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

from kiro_crew.security import exfil_bash, rm_floor
from kiro_crew.security import shell_normalizer as _shell
from kiro_crew.security.deny_gate import is_denied
from kiro_crew.security.shell_commands import SUBST, read_commands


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

    def test_the_default_read_reads_past_an_arithmetic_span(self):
        # An arithmetic span is read as one opaque token, so the command after it is reached
        # in the default (no-heredoc) read; the span's own ``<<`` is a shift, not a stop.
        for text, token in (("x=$((1<<2))\nnext", "x=$((1<<2))"), ("((1<<2))\nnext", "((1<<2))")):
            commands = read_commands(text)
            assert [word.raw for word in commands[-2].argv] == [token]
            assert [word.raw for word in commands[-1].argv] == ["next"]

    def test_a_comment_is_skipped_to_its_newline(self):
        assert _shape("a # b; c\nd") == [("\n", ["a"], []), ("", ["d"], [])]

    def test_a_double_quoted_substitution_is_read_first_and_left_as_one_step(self):
        commands = read_commands('echo "x$(inner a;b)y" z')
        assert [[w.raw for w in c.argv] for c in commands] == [
            ["inner", "a"],
            ["b"],
            ["echo", f'"x{SUBST}y"', "z"],
        ]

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


# Each context where a here-document body can start inside a substitution, with what
# bash closes it on: the number of closers just past the tag line that end the outermost
# quoted substitution (None: no quoted substitution, so no SUBST step). ``echo AFTER``
# is what bash runs after it, measured with bash for every row. A negative count marks
# a body two quoted substitutions deep: the inner substitution is read with its
# paren-only close, so that body is not checked.
_HEREDOC_CONTEXTS = {
    "dq": ('echo "$(echo INNER {op}\n{body}\n{end}\n)" && echo AFTER', 1),
    "uq": ("echo $(echo INNER {op}\n{body}\n{end}\n) && echo AFTER", None),
    "bt": ("echo `echo INNER {op}\n{body}\n{end}\n` && echo AFTER", None),
    "dqbt": ('echo "`echo INNER {op}\n{body}\n{end}\n`" && echo AFTER', 1),
    "nest-dq": ('echo "$(echo $(echo INNER {op}\n{body}\n{end}\n))" && echo AFTER', 2),
    "nest-uq": ("echo $(echo $(echo INNER {op}\n{body}\n{end}\n)) && echo AFTER", None),
    "nest-uq-dq": ('echo $(echo "$(echo INNER {op}\n{body}\n{end}\n)") && echo AFTER', 1),
    "nest-dq-dq": ('echo "$(echo "$(echo INNER {op}\n{body}\n{end}\n)")" && echo AFTER', -3),
    "hbody": ("cat <<OUT\n$(echo INNER {op}\n{body}\n{end}\necho AFTER)\nOUT", None),
}
_HEREDOC_BODIES = {
    "squote": "it's done",
    "dquote": 'say "hi',
    "backslash": "back\\slash",
    "open": "open ( paren",
    "close": "close ) paren",
}
_HEREDOC_TAGS = {
    "quoted": ("<<'EOF'", "", "EOF"),
    "unquoted": ("<<EOF", "", "EOF"),
    "dash": ("<<-'EOF'", "\t", "\tEOF"),
}


def _heredoc_rows():
    for ctx, (template, closers) in _HEREDOC_CONTEXTS.items():
        for body_id, body in _HEREDOC_BODIES.items():
            for tag_id, (op, indent, end) in _HEREDOC_TAGS.items():
                text = template.format(op=op, body=indent + body, end=end)
                spans = []
                if closers is not None:
                    tag_line = text.index(f"\n{end}\n") + len(end) + 2
                    spans = [(text.index('"') + 1, tag_line + abs(closers))]
                read = None if closers is not None and closers < 0 else indent + body + "\n"
                yield pytest.param(text, read, spans, id=f"{ctx}-{body_id}-{tag_id}")
    text = "git commit -m \"$(cat <<'EOF'\nFix it; it's done (really)\nEOF\n)\" && echo AFTER"
    spans = [(text.index("$"), text.index(')" &&') + 1)]
    yield pytest.param(text, "Fix it; it's done (really)\n", spans, id="commit-idiom")


class TestHeredocInSubstitution:
    @pytest.mark.parametrize(("text", "body", "spans"), _heredoc_rows())
    def test_the_command_after_the_substitution_is_read(self, text, body, spans):
        commands = read_commands(text, nested=False, heredocs=True)
        assert ["echo", "AFTER"] in [[w.raw for w in cmd.argv] for cmd in commands]
        got = [(s.start, s.end) for cmd in commands for s in cmd.steps if s.text == SUBST]
        assert got == spans
        bodies = [doc.body for cmd in read_commands(text, heredocs=True) for doc in cmd.heredocs]
        assert body is None or body in bodies

    def test_an_unclosed_substitution_still_runs_to_the_end(self):
        text = "echo \"$(cat <<'EOF'\nit's\nEOF\n && echo AFTER"
        commands = read_commands(text, nested=False, heredocs=True)
        steps = [s for cmd in commands for s in cmd.steps if s.text == SUBST]
        assert [(s.start, s.end) for s in steps] == [(6, len(text))]


_IMDS_URL = "http://" + ".".join(["169", "254"] * 2) + "/latest/meta-data/"
_DENIED_AFTER = [_WIPE + "/", "git push origin main", "curl " + _IMDS_URL]
_NON_HEREDOC_DOUBLE_ANGLE_CONSTRUCTS = [
    pytest.param('echo "$((1 <<\n2))"', id="dollar-shift-multiline"),
    pytest.param('echo "$((a <<=\n2))"', id="dollar-assign-multiline"),
    pytest.param('echo "$((1 << 2))"', id="dollar-shift-one-line"),
    pytest.param('echo "$((a <<= 2))"', id="dollar-assign-one-line"),
    pytest.param('echo "$( ((1 <<\n2)); printf INNER )"', id="arith-command-multiline"),
    pytest.param('echo "$( ((1 << 2)); printf INNER )"', id="arith-command-one-line"),
    pytest.param('echo "$[1 <<\n2]"', id="legacy-dollar-bracket-multiline"),
    pytest.param('echo "$[1 << 2]"', id="legacy-dollar-bracket-one-line"),
    pytest.param('cat <<< "ready"', id="here-string"),
    pytest.param("echo '<<'", id="single-quoted"),
    pytest.param('echo "<<"', id="double-quoted"),
    pytest.param('echo "${v:-<<x}"', id="parameter-expansion"),
    pytest.param(": # <<\necho ready", id="comment"),
    pytest.param('echo "$(echo `printf "<<"`)"', id="backtick-in-substitution"),
]
_NON_HEREDOC_DENIED_AFTER = [_WIPE + "$HOME", "chmod -R 777 /", "git push origin main"]


@pytest.mark.parametrize("construct", _NON_HEREDOC_DOUBLE_ANGLE_CONSTRUCTS)
@pytest.mark.parametrize(
    "action", _NON_HEREDOC_DENIED_AFTER, ids=["wipe-home", "chmod", "push-main"]
)
def test_non_heredoc_double_angle_brackets_do_not_hide_a_denied_command(construct, action):
    assert is_denied(action) is not None
    assert is_denied(f"{construct} && {action}") is not None


_LIVE_ARITHMETIC_PARITY_CONSTRUCTS = [
    pytest.param(
        "echo \"$( echo '((' ; cat <<'EOF'\nit's done ))\nEOF\n)\" && {action}",
        id="single-quoted-open",
    ),
    pytest.param(
        'echo "$( echo "((" ; cat <<\'EOF\'\nit\'s done ))\nEOF\n)" && {action}',
        id="double-quoted-open",
    ),
    pytest.param(
        'echo "$(: # ((\ncat <<EOF\n))"\nEOF\n)" && {action}',
        id="comment-open",
    ),
    pytest.param(
        "echo \"$(echo $((1 << 2)); cat <<'EOF'\nit's done ))\nEOF\n)\" && {action}",
        id="closed-arithmetic",
    ),
    pytest.param('echo "$((1 <<\n2))" && {action}', id="live-arithmetic"),
    pytest.param('echo "$((echo A) ; ({action}))"', id="reparsed-command-substitution"),
    # bash does not honour ``#`` as a comment inside ``$((``; a ``)`` after it reparses the
    # construct as a command substitution, so the command on the next line still runs. The
    # round-2 walk read the ``#)`` as a comment, held the ``((`` open to the final ``))``,
    # and hid the command (a deny fail-open). These are read as live arithmetic on no bash.
    pytest.param('echo "$(( a #)\n {action} ))"', id="comment-reparse-dollar-arith"),
    pytest.param('echo "$( (( a #)\n {action} )) )"', id="comment-reparse-bare-arith"),
    pytest.param('echo "$( (( a #\n {action} )) )"', id="comment-newline-bare-arith"),
    # a bare ``((`` subshell whose ``#`` has no newline after it: the ``#`` ran as a comment
    # to the end of the text, so the paren walk missed bash's ``)`` and the command after the
    # substitution was swallowed. The arithmetic span is now opaque to that close.
    pytest.param('echo "$( ((: # )) )" ; {action}', id="bare-arith-comment-no-newline"),
    pytest.param('echo "$( ((a #))) )" ; {action}', id="bare-arith-comment-then-close"),
]


@pytest.mark.parametrize("construct", _LIVE_ARITHMETIC_PARITY_CONSTRUCTS)
@pytest.mark.parametrize(
    "action", _NON_HEREDOC_DENIED_AFTER, ids=["wipe-home", "chmod", "push-main"]
)
def test_live_arithmetic_detection_keeps_denied_command_parity(construct, action):
    assert bool(is_denied(construct.format(action=action))) is bool(is_denied(action))


_DENY_CONSTRUCTS = [
    pytest.param(template.format(op="<<'EOF'", body=body, end="EOF"), id=f"{ctx}-{body_id}")
    for ctx, (template, _closers) in _HEREDOC_CONTEXTS.items()
    for body_id, body in (("squote", "it's done"), ("close", "close ) paren"))
]


@pytest.mark.parametrize("construct", _DENY_CONSTRUCTS)
@pytest.mark.parametrize("action", _DENIED_AFTER, ids=["wipe", "push-main", "imds"])
def test_every_shell_deny_tier_still_denies_an_action_after_the_construct(construct, action):
    from kiro_crew import hooks, security

    denying = 0
    for _name, attr in hooks.SHELL_DENY_TIERS:
        tier = getattr(security, attr)
        if tier(action):
            denying += 1
            assert tier(construct.replace("echo AFTER", action)), attr
    assert denying


_GENUINE_ARITHMETIC = [
    'echo "$((16#ff))"',
    'echo "$((1 << 2))"',
    'echo "$((1 << 2\n))"',
    'echo "$(( (1 + 2) * 3 ))"',
]


@pytest.mark.parametrize("text", _GENUINE_ARITHMETIC)
def test_a_comment_rule_keeps_genuine_arithmetic_a_single_word(text):
    # ``#`` is honoured as a comment only outside arithmetic, so the fix does not over-correct:
    # a genuine ``$((…))`` stays one quoted word (no substitution read inside it), and a denied
    # command after it is still reached.
    commands = read_commands(text, nested=False, heredocs=True)
    assert not [s for cmd in commands for s in cmd.steps if s.text == SUBST]
    assert is_denied(text + " && git push origin main") is not None


_ARITH_FUZZ_TOKENS = [
    "$((",
    "((",
    "))",
    ")",
    "(",
    "#",
    "`",
    '"',
    "'",
    "<<",
    "a",
    " ",
    "\n",
    "1",
    "<",
    ">",
    "$",
    ";",
    "&&",
]


def _arith_fuzz(seed: int, count: int):
    rng = random.Random(seed)
    for _ in range(count):
        yield "".join(rng.choice(_ARITH_FUZZ_TOKENS) for _ in range(rng.randint(2, 14)))


def test_bounded_and_full_arithmetic_walks_agree_on_every_fuzz_string():
    # ``_live_arithmetic_span`` stops the walk as soon as the leading span is decided. That
    # early stop must give the same verdict as the full walk for every input, so the speed-up
    # can never change which ``$((`` / ``((`` is read as arithmetic and which as a command.
    from kiro_crew.security import shell_commands as _sc

    for body in _arith_fuzz(20261129, 4000):
        for prefix, lead in (("$((", 1), ("((", 0)):
            text = prefix + body
            bounded = any(s == lead for s, _e in _sc._live_arithmetic_frames(text, lead=lead)[0])
            full = any(s == lead for s, _e in _sc._live_arithmetic_frames(text, lead=None)[0])
            assert bounded is full, (prefix, repr(text))


def test_a_double_quoted_arithmetic_expansion_is_read_as_one_opaque_token():
    # The reader reads a double-quoted ``$((…))`` as ONE inactive token, never a ``$(``
    # substitution, so a quote or ``#`` inside it cannot change the reading around it.
    for text in (
        'echo "$((1 << 2))" && git push origin main',
        'echo "$((16#ff))" && git push origin main',
        'echo "$(( (1 + 2) * 3 ))" && git push origin main',
    ):
        steps = [s for cmd in read_commands(text, nested=True, heredocs=True) for s in cmd.steps]
        at = text.index("$((")
        assert not any(s.start == at and s.text == SUBST for s in steps), text
        assert any(s.start == at and not s.active and len(s.text) > 1 for s in steps), text

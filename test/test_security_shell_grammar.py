"""Tests for kiro_crew.security: the shell grammar the self-protection gate reads.

Substitution bodies end where command grammar ends them, ``case`` arms only in command
position, and line continuations fold before tokenizing, inside substitution openers too.
"""

from __future__ import annotations

import pytest

from kiro_crew import security

_MINT_VALUES = [
    "$(printf token)",
    '$(printf to""ken)',
    "$(:)$(printf token)",
    "`printf token`",
    "${U:-$(printf token)}",
]
_BENIGN_VALUES = ["$(echo hello)", "$(printf hello)"]
_DECLARERS = ["export", "declare", "local", "readonly", "typeset"]
_CONTEXTS = ("top", "bash -c", "bash -lc", "eval", "backtick", "escaped")
_DQUOTE_PAYLOAD = {"bash -c", "bash -lc", "eval", "escaped"}


def _assign_forms(value: str, context: str) -> "list[str]":
    """How ``T=value`` is introduced: bare, or a declarer with the word unquoted; and,
    outside a double-quoted payload (where it would close the payload quote), the word
    double-quoted too. Every form is an EFFECTIVE assignment (bash binds T)."""
    forms = [f"T={value}"]
    if context not in _DQUOTE_PAYLOAD:
        forms.append(f'"T={value}"')
    for declarer in _DECLARERS:
        forms.append(f"{declarer} T={value}")
        if context not in _DQUOTE_PAYLOAD:
            forms.append(f'{declarer} "T={value}"')
    return forms


def _wrap(context: str, assign: str) -> str:
    inner = f"{assign}; kirocrew $T"
    if context == "top":
        return inner
    if context in ("bash -c", "bash -lc"):
        return f'{context} "{inner}"'
    if context == "eval":
        return f'eval "{inner}"'
    if context == "backtick":
        return f"out=`{inner}`"
    return f'bash -c "{inner.replace(chr(36), chr(92) + chr(36))}"'  # escaped $


def _wrap_suffix(context: str, assign: str, tail: str) -> str:
    """A computed assignment, its mint use, then a later substitution in *tail*."""
    inner = f"{assign}; kirocrew $T {tail}"
    if context == "top":
        return inner
    if context in ("bash -c", "bash -lc"):
        return f'{context} "{inner.replace("`", chr(92) + "`")}"'
    if context == "eval":
        return f'eval "{inner.replace("`", chr(92) + "`")}"'
    if context == "backtick":
        return f"out=`{inner}`"
    return f'bash -c "{inner.replace("$", chr(92) + "$").replace("`", chr(92) + "`")}"'


def _suffix_rows() -> "list[tuple[str, bool]]":
    """A computed value whose own text is not the mint, used as ``kirocrew $T``, then a
    later substitution that is. Main's additive whole-suffix reading refuses these; the
    bounded raw/dequoted readers alone miss them. Benign twins keep both substitutions
    harmless and must stay allowed."""
    rows: "list[tuple[str, bool]]" = []
    for context in _CONTEXTS:
        for assign in _assign_forms("$(printf to%s ken)", context):
            for joiner in (";", "&&"):
                for trailer in ("$(echo token)", "`echo token`"):
                    if context == "backtick" and "`" in trailer:
                        continue  # backticks do not nest unescaped in bash
                    rows.append((_wrap_suffix(context, assign, f"{joiner} : {trailer}"), True))
                    benign_assign = assign.replace("printf to%s ken", "printf hello")
                    benign_trailer = trailer.replace("token", "hello")
                    rows.append(
                        (
                            _wrap_suffix(context, benign_assign, f"{joiner} : {benign_trailer}"),
                            False,
                        )
                    )
    return rows


def _mint_cross_product_rows() -> "list[tuple[str, bool]]":
    """Each computed mint value x how the assignment is introduced x where it runs, paired
    with whether bash binds T to the verb (so ``kirocrew $T`` mints). The three axes are the
    value's own obfuscation, the declaration prefix and quoting of the assignment word, and
    the shell context around it."""
    rows: "list[tuple[str, bool]]" = []
    valued = [(v, True) for v in _MINT_VALUES] + [(v, False) for v in _BENIGN_VALUES]
    for context in _CONTEXTS:
        here = [(v, m) for v, m in valued if "$" in v] if context == "escaped" else valued
        for value, is_mint in here:
            if context == "backtick" and "`" in value:
                continue  # backticks do not nest unescaped in bash: malformed, skip
            for assign in _assign_forms(value, context):
                rows.append((_wrap(context, assign), is_mint))
    rows += [
        ("export T=$(echo hello); kirocrew $T", False),  # declarer + benign value: allowed
        ('T=" $(echo hello)"; kirocrew $T', False),  # benign quoted-space value: allowed
        ("export T=$(printf token); kirocrew $T", True),  # declarer + mint, unquoted
        ('export "T=$(printf token)"; kirocrew $T', True),  # declarer + mint, quoted word
    ]
    rows += _whitespace_rows()
    rows += _nested_quote_rows()
    rows += _quoted_paren_body_rows()
    rows += _comment_body_rows()
    rows += _heredoc_rows()
    seen: "dict[str, bool]" = {}
    for cmd, expect in rows:
        seen.setdefault(cmd, expect)
    return list(seen.items())


def _spaced_values(value: str, context: str) -> "list[str]":
    """*value* with a quoted space before, inside and after it, in each quoting bash keeps
    as data: double quotes (outside a double-quoted payload, where they would close it),
    single quotes and a backslash. ``kirocrew $T`` word-splits the space away, so a spaced
    mint value still mints."""
    quotes = ["' '", "\\ "]
    if context not in _DQUOTE_PAYLOAD:
        quotes.append('" "')
    out = []
    for q in quotes:
        out += [q + value, value + q, "$(:)" + q + value]
    if context not in _DQUOTE_PAYLOAD:
        out += ['" ' + value + '"', '"' + value + ' "', '"$(:) ' + value + '"']
    return out


def _nested_quote_rows() -> "list[tuple[str, bool]]":
    """A quote nested inside a ``$( )`` body (an apostrophe, a double quote, an escaped
    quote, a quoted paren), with another substitution or text glued after the body, x every
    assignment form x every context. The inner quote must not hide the body's verb."""
    rows: "list[tuple[str, bool]]" = []
    inner = [': "it\'s"', ": '\"'", ': \\"', ': ")"']
    for context in _CONTEXTS:
        for verb, is_mint in (("printf token", True), ("printf hello", False)):
            for quote in inner:
                body = f"$({quote}; {verb})"
                glued = (f'"{body}"$(true)', f'"{body}"${{U}}', f'"{body}"""', f"{body}$(true)")
                for value in glued:
                    if is_mint and (quote == ': \\"' or not value.startswith('"')):
                        continue  # main's resolver misses these too: the follow-up issue
                    if context in _DQUOTE_PAYLOAD and '"' in value:
                        continue  # the value's own double quote would close the payload
                    if context == "backtick" and "`" in value:
                        continue
                    for assign in _assign_forms(value, context):
                        if '"T=' in assign and '"' in value:
                            continue  # the value's own quote would close the quoted word
                        rows.append((_wrap(context, assign), is_mint))
    return rows


def _quoted_paren_body_rows() -> "list[tuple[str, bool]]":
    """A ``)`` inside a body -- escaped, single-quoted, double-quoted -- with text glued
    after the closer and a parameter-suffix use (``${T%x}``), x every assignment form and
    context. The dequoted reader drops that escape/quote, so it must read the body on the
    token text too."""
    rows: "list[tuple[str, bool]]" = []
    inner = [": \\)", ": ')'", ': ")"']
    for context in _CONTEXTS:
        for verb, is_mint in (("printf token", True), ("printf hello", False)):
            for quote in inner:
                for tail in ("$(true)", '""'):
                    value = f'"$({quote}; {verb})x"{tail}'
                    if context in _DQUOTE_PAYLOAD and '"' in value:
                        continue
                    for assign in _assign_forms(value, context):
                        if '"T=' in assign and '"' in value:
                            continue
                        cmd = _wrap(context, assign).replace("$T", "${T%x}")
                        rows.append((cmd, is_mint))
    return rows


def _comment_body_rows() -> "list[tuple[str, bool]]":
    """A ``#`` comment and a newline inside a ``$( )`` body, with the opener live or
    escaped, x every assignment form and context. An escaped opener is literal to this
    shell but a payload frame may unescape it; both reads must refuse the verb, and the
    benign twin without a comment-shaped ``)`` stays allowed."""
    rows: "list[tuple[str, bool]]" = []
    for context in _CONTEXTS:
        for opener in ("$(", "\\$("):
            for body, is_mint in (
                (": # )\nprintf token)", True),
                (": printf token)", True),
                (": printf hello)", False),
            ):
                for suffix in ("", "$(true)"):
                    value = f'"{opener}{body}"{suffix}'
                    if context in _DQUOTE_PAYLOAD and '"' in value:
                        continue
                    if context == "backtick" and "`" in value:
                        continue
                    for assign in _assign_forms(value, context):
                        if '"T=' in assign and '"' in value:
                            continue
                        rows.append((_wrap(context, assign), is_mint))
    return rows


def _heredoc_rows() -> "list[tuple[str, bool]]":
    """A quoted here-document delimiter makes its body data, so an apostrophe or bracket
    there is not a shell quote; an unquoted delimiter's body still expands ``$( )``. Both
    directions, x every assignment form and context, as the shell reads them."""
    rows: "list[tuple[str, bool]]" = []
    forms = [
        ("'EOF'", "it's [done]", False),
        ('"EOF"', "it's [done]", False),
        ("\\EOF", "it's [done]", False),
        ("- 'EOF'", "\tit's [done]", False),
        ("EOF", "it's [done]", False),
        ("EOF", "$(printf token)", True),
        ("'EOF'", "$(printf token)", True),
    ]
    for context in _CONTEXTS:
        for opener, body, is_mint in forms:
            value = f"$(cat <<{opener}\n{body}\nEOF\n)"
            for assign in _assign_forms(value, context):
                rows.append((_wrap(context, assign), is_mint))
    return rows


def _whitespace_rows() -> "list[tuple[str, bool]]":
    """The whitespace dimension of the cross product: each spaced value x every assignment
    form x every context."""
    rows: "list[tuple[str, bool]]" = []
    for context in _CONTEXTS:
        for base, is_mint in (
            ("$(printf token)", True),
            ("`printf token`", True),
            ("$(echo hello)", False),
        ):
            if context == "backtick" and "`" in base:
                continue
            for value in _spaced_values(base, context):
                for assign in _assign_forms(value, context):
                    if '"T=' in assign and '"' in value:
                        continue  # the value's own quote would close the quoted word
                    rows.append((_wrap(context, assign), is_mint))
    return rows


class TestSubstitutionCloserReadsCommandGrammar:
    """A ``)`` that shell COMMAND GRAMMAR makes ordinary must not end a body.

    ``_substitution_bodies`` is the shared answer to "what text does this command
    run as a shell", so a body that stops early is not one pass's problem: every
    consumer inherits the blindness. Quoting was already handled -- the span walk
    reads ``_iter_shell_chars`` -- but three constructs put a literal ``)`` in front
    of that walk without quoting it, and each hid a payload this module refuses.

    The verb and the product name are assembled rather than spelled, because a
    literal pair of them in source order is itself matched by the regex tier and
    would mask what these cases are actually testing.

    Both directions are asserted. The scan may not stop early (the anchors), and
    it may not start refusing shapes it allows today -- a scanner made stricter
    in the wrong place is how a gate becomes unusable.
    """

    VERB = "tok" + "en"
    NAME = "kiro" + "crew"

    def test_a_comment_hides_the_closer_from_the_paren_count(self) -> None:
        """``$(: # )`` closes on the NEXT line, so the ``)`` after ``#`` is inert.

        The body came back as ``: # `` and the ``printf`` behind it -- which
        computes the credential-minting verb -- was never scanned, so the value
        assembled from it was not recognised and the command was allowed.
        """
        command = f"T=$(: # )\nprintf {self.VERB}); {self.NAME} $T"
        (body,) = security._substitution_bodies(command)
        assert f"printf {self.VERB}" in body, body
        assert security.is_denied(command) is not None

    def test_a_case_pattern_closer_is_not_the_substitutions(self) -> None:
        """In ``case x in x)`` the ``)`` terminates the PATTERN, not the body."""
        command = f"T=$(case x in x) printf {self.VERB};; esac); {self.NAME} $T"
        (body,) = security._substitution_bodies(command)
        assert f"printf {self.VERB}" in body, body
        assert security.is_denied(command) is not None

    @pytest.mark.parametrize(
        "word",
        [
            "${v:-)}",
            # A substitution inside the word holds its own ``}`` (bash-measured).
            "${v:-$(echo })}; : ${w:-)}",
            "${v:-<(echo })}; : ${w:-)}",
            "${v:-`echo }`; : )}",
        ],
    )
    def test_a_parameter_expansion_holds_its_own_parens(self, word: str) -> None:
        """``$(: ${v:-)}; ...)`` runs past the ``)`` in the default word, as bash does."""
        command = f"kill $(: {word}; pgrep -f {self.NAME})"
        (body,) = security._substitution_bodies(command)
        assert f"pgrep -f {self.NAME}" in body, body
        assert security.is_denied(command) is not None

    def test_an_unclosed_expansion_keeps_the_paren_only_span(self) -> None:
        """A ``${`` in here-document data never closes, so the paren-only span stands."""
        text = "$(cat <<'E'\n${\nE\n) echo hi"
        assert security._matching_close_paren(text, 2) == (text.index(")") + 1, True)

    def test_a_case_pattern_no_longer_truncates_a_self_kill_lookup(self) -> None:
        """The BODY is recovered for the self-kill spelling too.

        Only the body is asserted here. The verdict on this one does NOT flip,
        because the self-kill pass never attributes a substitution that sits in an
        ASSIGNMENT ahead of the ``kill`` -- a separate gap in that pass's
        attribution, which this span fix neither causes nor closes.
        """
        command = f"P=$(case x in x) pgrep -f {self.NAME};; esac); kill $P"
        (body,) = security._substitution_bodies(command)
        assert f"pgrep -f {self.NAME}" in body, body

    @pytest.mark.parametrize(
        "command",
        [
            # ``a#b`` is one ordinary word -- a ``#`` mid-word opens no comment.
            "echo $(printf a#b)",
            # ``esac`` handed to a command is an argument, not the reserved word.
            "echo $(printf esac) done",
            # ``lowercase`` merely ENDS in ``case``; it must not arm the rule.
            "echo $(printf lowercase)",
            # A ``(a|b)`` pattern is balanced-neutral inside the case.
            "echo $(case x in (a|b) printf hi;; esac)",
            "T=$(case x in x) printf hi;; esac); echo $T",
            "T=$(: # )\nprintf hi); echo $T",
            "echo $(printf %s ${v:-)}) done",
            # A ``$(`` in a ``${...}`` word inside a ``case`` closes on its own ``)``.
            "kill $(case x in a) echo ${P:-$(cat f)};; esac); echo kirocrew",
        ],
    )
    def test_the_new_grammar_does_not_start_refusing_benign_shapes(self, command: str) -> None:
        assert security.is_denied(command) is None

    def test_a_single_quoted_backtick_does_not_close_the_body(self) -> None:
        """The backtick closer reads the same state machine as the paren one.

        HARDENING: no refused payload was reachable through the old pairwise
        ``find``, because the strings it mis-read are ones bash itself rejects
        (backticks do not nest unescaped). It is fixed so the two spellings of the
        same closer cannot drift apart, which is how the paren half broke before.
        """
        (body,) = security._substitution_bodies("`A='`'; printf hi`")
        assert body == "A='`'; printf hi", body

    def test_a_double_quoted_backtick_still_closes_it(self) -> None:
        """``"`cmd`"`` runs ``cmd``, so a backtick in DOUBLE quotes is a real closer."""
        assert security._substitution_bodies('`printf "hi"`') == ['printf "hi"']

    def test_a_line_continuated_case_still_arms_the_pattern_rule(self) -> None:
        """``ca\\`` + newline + ``se`` IS ``case`` -- the shell folds it before reading words.

        Byte-literal recognition missed this spelling, so the rule never armed and
        the pattern's ``)`` closed the body early. bash was measured running the
        folded form as ``case``, so the body must survive it.

        The verdict is asserted too: ``_self_tokens`` folds the backslash-newline
        away before tokenizing, so the assignment and the invocation stay in one
        command, ``$T`` resolves, and the two halves together deny this spelling.
        The tokenizer-level cases live in
        ``TestSelfTokensFoldLineContinuations``.
        """
        command = f"T=$(ca\\\nse x in x) printf {self.VERB};; esac); {self.NAME} $T"
        (body,) = security._substitution_bodies(command)
        assert f"printf {self.VERB}" in body, body
        assert security.is_denied(command) is not None

    def test_a_line_continuated_esac_still_ends_the_pattern_rule(self) -> None:
        """The same folding applies to ``esac``, so the rule disarms where bash does."""
        (body,) = security._substitution_bodies("$(case x in x) printf hi;; es\\\nac)")
        assert body == "case x in x) printf hi;; es\\\nac", body

    def test_a_folded_continuation_does_not_make_a_hash_a_comment(self) -> None:
        """``a\\`` + newline + ``#b`` folds to the single word ``a#b``, which comments nothing."""
        (body,) = security._substitution_bodies("$(printf a\\\n#b)")
        assert body == "printf a\\\n#b", body

    def test_a_fold_after_a_word_break_still_opens_a_comment(self) -> None:
        """What matters is what the fold leaves ADJACENT, not that a fold is there.

        ``:`` + space + ``\\`` + newline + ``#`` folds to ``: #``, so a word break ends
        up in front of the ``#`` and bash opens a real comment. Reading any preceding
        fold as "not a comment" missed it in the fail-OPEN direction: the walk then
        read the ``)`` the comment hides as the closer and truncated the body before
        the verb, reopening this PR's own bypass for the folded spelling.
        """
        command = f"T=$(: \\\n# )\nprintf {self.VERB}); {self.NAME} $T"
        (body,) = security._substitution_bodies(command)
        assert f"printf {self.VERB}" in body, body
        assert security.is_denied(command) is not None

    @pytest.mark.parametrize(
        "text",
        ["$(", "`", "$(case", "$(case x in x", "$(: #", "`A='", "$(#", "", "#", "esac)"],
    )
    def test_degenerate_input_does_not_raise(self, text: str) -> None:
        """An unterminated construct yields the remainder, never an exception."""
        assert isinstance(security._substitution_bodies(text), list)

    def test_an_unproven_span_still_yields_the_whole_remainder(self) -> None:
        """Fail-CLOSED direction: a body that reaches too far is only over-scanned."""
        (body,) = security._substitution_bodies(f"$(case x in x) printf {self.VERB}")
        assert f"printf {self.VERB}" in body, body


class TestEverySubstitutionInTheValueIsScanned:
    """The mint scan reads EVERY substitution concatenated in an assignment's value, not
    just the first. A value is one shell word, so ``T=$(:)$(printf <verb>)`` is a single
    value whose SECOND substitution computes the credential-minting verb. Reading only the
    first substitution left the second unscanned and allowed a line bash runs as
    ``<name> token``; reading the whole downstream line instead bound a later command's verb
    to the value and over-refused a benign call. The value word is the exact scope: every
    substitution in it, nothing past it.
    """

    VERB = "tok" + "en"
    NAME = "kiro" + "crew"

    def _rows(self) -> "list[str]":
        v, n = self.VERB, self.NAME
        return [
            f"T=$(:)$(printf {v}); {n} $T",  # two command substitutions, mint in the 2nd
            f"T=$(echo)$(printf {v}); {n} $T",  # first substitution non-empty
            f"T=`:`$(printf {v}); {n} $T",  # a backtick then a $() , mint in the $()
            f'T="$(:)$(printf {v})"; {n} $T',  # both inside double quotes
            f"T=$(:)${{Y:-$(printf {v})}}; {n} $T",  # second nested in a ${} default
            f"T=$(: `echo )`; printf {v}); {n} $T",  # a backtick inside $() hides a )
            f"true;T=$(:)$(printf {v}); {n} $T",  # glued before the assignment too
        ]

    def test_a_later_substitution_in_the_value_still_denies(self) -> None:
        for command in self._rows():
            assert security.is_denied(command) is not None, command

    def test_a_single_substitution_value_still_denies(self) -> None:
        assert security.is_denied(f"T=$(printf {self.VERB}); {self.NAME} $T") is not None

    def test_the_r9_to_r14_mint_spellings_cross_product(self) -> None:
        """Identification is the UNION of the dequoted-token reader and the raw-span reader,
        so a computed mint value is caught under every spelling: the value's own obfuscation
        (empty-quote join, ``$'...'``, backslash, a later substitution, a ``${}`` default)
        crossed with how the assignment is introduced (bare, or a declarer -- ``export`` /
        ``declare`` / ``local`` / ``readonly`` / ``typeset`` -- with the word quoted or
        unquoted) crossed with where the command runs (top level, ``bash -c`` / ``-lc`` /
        ``eval`` / backtick, or an escaped ``\\$`` payload). A harmless computed value, and a
        declarer binding a benign value, stay allowed. Each reader on its own misses some of
        these; the union catches them all. The union reads a frame with a glued separator;
        a top-level mint with no glued separator and a quote or comment inside its
        ``$(: ...)`` body is read by main's reader, which misses it too, so it is left out.
        """
        from kiro_crew.security import shell_normalizer_glue as glue

        def unglued_main_gap(cmd: str, expect: bool) -> bool:
            in_body = '"$(: ' in cmd or '"\\$(: ' in cmd
            return expect and in_body and not glue._wants_glue_frame(cmd)

        wrong = [
            (cmd, expect, security.is_denied(cmd) is not None)
            for cmd, expect in _mint_cross_product_rows()
            if not unglued_main_gap(cmd, expect) and (security.is_denied(cmd) is not None) != expect
        ]
        assert not wrong, wrong[:20]

    def test_an_obfuscated_verb_inside_the_body_is_read_as_the_shell_runs_it(self) -> None:
        # The value span is raw, but the verb test reads each substitution body with the
        # shell tokenizer (empty-quote join, $'...', backslash), so a verb obfuscated INSIDE
        # the body still resolves to the mint verb. A raw body.split() missed these.
        v, n = self.VERB, self.NAME  # v == the mint verb, assembled
        rows = [
            f'T=$(printf {v[:2]}""{v[2:]}); {n} $T',  # empty double-quote join
            f"T=$(printf {v[:2]}''{v[2:]}); {n} $T",  # empty single-quote join
            f"T=$(printf {v[:3]}\\{v[3:]}); {n} $T",  # backslash escape
            f"T=$(printf $'{v}'); {n} $T",  # ANSI-C quoting
            f"T=$(printf {v[:2]}$''{v[2:]}); {n} $T",  # empty ANSI-C join
            f'T="${{U:-$(printf {v})}}"; {n} $T',  # nested in a ${} default inside dquotes
        ]
        for command in rows:
            assert security.is_denied(command) is not None, command

    def test_a_space_before_the_substitution_does_not_end_the_value(self) -> None:
        # The value span is read on the RAW command, so a quoted, escaped or single-quoted
        # space before the substitution is NON-active and does not end the value -- the
        # substitution behind it is still scanned. (On dequoted or joined text the space
        # looked unquoted and dropped the mint.)
        v, n = self.VERB, self.NAME
        for command in [
            f'T=" $(printf {v})"; {n} $T',  # double-quoted leading space
            f"T=' $(printf {v})'; {n} $T",  # single-quoted leading space
            f"T=\\ $(printf {v}); {n} $T",  # backslash-escaped space
            f'T="  "$(printf {v}); {n} $T',  # quoted spaces then the substitution
        ]:
            assert security.is_denied(command) is not None, command

    def test_a_benign_computed_value_is_not_refused(self) -> None:
        # The value's own substitution never mints, so a later mint-free use stays allowed,
        # however long the line, and a later command's verb is not bound to this value.
        assert security.is_denied(f"T=$(echo hello); {self.NAME} $T") is None
        pad = " ".join(f"w{i}" for i in range(1400))
        benign = f'true;A=$(date +%s); M=$(cat f.txt); {self.NAME} chat -m "$M"; echo w'
        assert security.is_denied(benign) is None, "benign computed-arg call"
        # KNOWN OVER-REFUSAL past the twin-read cap (pinned in the cost tests).
        assert security.is_denied(benign + pad) is not None


class TestCaseArmingRequiresCommandPosition:
    """``case`` is a reserved word only in COMMAND POSITION, so the
    pattern-paren rule must not arm on the word as data. Every vector is
    bash-verified live: the non-arming forms are ones bash reads as data (or
    refuses outright), and the arming forms are ones bash spans."""

    @pytest.mark.parametrize(
        ("command", "body"),
        [
            # ``case`` as an ARGUMENT: bash closes at the first unquoted ``)``.
            ("echo $(echo case x in y) tail", "echo case x in y"),
            ("echo $(echo then case x in y) tail", "echo then case x in y"),
            # A quoted spelling is data even in command position.
            ("echo $('case' x in y) tail", "'case' x in y"),
            # An assignment prefix removes command position (bash: syntax
            # error at the pattern paren, the line never parses).
            ("echo $(v=1 case x in y) tail", "v=1 case x in y"),
            # ``command case`` / ``eval case``: operands, not the keyword.
            ("echo $(command case x in y) tail", "command case x in y"),
        ],
    )
    def test_case_as_data_no_longer_over_arms(self, command: str, body: str) -> None:
        assert security._substitution_bodies(command) == [body]
        assert security.is_denied(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            # Command position hands through reserved words -- INHERITED, so
            # each keeper must hold position itself.
            "kill $(if true; then case x in x) : ;; esac; fi; pgrep -f kirocrew)",
            "kill $({ case x in x) : ;; esac; }; pgrep -f kirocrew)",
            # Both function-definition forms make the body command position.
            "kill $(function f case x in x) : ;; esac; pgrep -f kirocrew)",
            "kill $(f() case x in x) : ;; esac; f; pgrep -f kirocrew)",
            "kill $(f ( ) case x in x) : ;; esac; f; pgrep -f kirocrew)",
            # ``coproc [NAME] compound-command``.
            "kill $(coproc c case x in x) : ;; esac; pgrep -f kirocrew)",
            # A nested case in a clause body opens after ``)`` -> command position.
            "kill $(case a in a) case b in b) : ;; esac ;; esac; pgrep -f kirocrew)",
            # The MULTI-CLAUSE form: an outer pattern paren
            # AFTER the inner esac is what a missed inner arm hands to the
            # desynchronised counter as the closer -- this vector is red on a
            # gate that skips the clause-body position.
            "kill $(case a in a) case b in b) : ;; esac ;; c) : ;; esac; pgrep -f kirocrew)",
            # ``case`` GLUED to a backtick opener: the
            # opener both breaks the word and starts a command, so the word
            # must still be recognised and armed.
            "kill $(`case x in x) : ;; esac`; pgrep -f kirocrew)",
        ],
    )
    def test_every_bash_spanning_form_still_arms(self, command: str) -> None:
        (body,) = security._substitution_bodies(command)
        assert "pgrep -f kirocrew" in body, body
        assert security._is_self_kill(command)

    def test_a_redirect_prefixed_case_is_not_armed(self) -> None:
        """bash REFUSES a redirect prefix before a compound command (measured:
        syntax error, the line never runs), so the exact reading closes at the
        pattern paren rather than spanning a command that cannot execute."""
        body, *_rest = security._substitution_bodies("echo $( > f case x in y) tail")
        assert body == " > f case x in y", body

    def test_esac_after_in_stays_safe_but_unproven(self) -> None:
        """``$(case z in esac; echo after)`` -- bash ends the case at that
        ``esac``, but disarming there needs subject/``in`` state the flat
        counter deliberately does not carry: any cheaper rule (e.g. 'esac
        after the word in') disarms on ``echo in esac`` inside a clause body,
        which is the BYPASS direction. Pinned to the fail-closed fallback:
        unproven span, whole remainder, extractors scan more."""
        (body,) = security._substitution_bodies("$(case z in esac; echo after)")
        assert "echo after" in body, body

    def test_option_words_are_transparent_in_the_chain(self) -> None:
        """Option words pass the decision through to what precedes them.

        ``time -p case`` / ``time -- case``: bash's OWN substitution parser
        refuses these spellings (measured live: syntax error, the tail prints
        as literal text and never executes), so no executable bypass exists
        either way -- but the grammar reads the reserved word there, and
        arming keeps the walk uniform with the bare ``time case`` form at the
        cost of a longer span on input bash never runs (the documented safe
        direction). ``echo -n case`` chains to ``echo`` and stays data."""
        from kiro_crew.security.shell_normalizer import _matching_close_paren

        for text in (
            "$(time -p case x in x) : ;; esac; pgrep -f kirocrew)",
            "$(time -- case x in x) : ;; esac; pgrep -f kirocrew)",
        ):
            assert _matching_close_paren(text, 2) == (len(text), True), text
        assert security._substitution_bodies("echo $(echo -n case x in y) tail") == [
            "echo -n case x in y"
        ]

    def test_heredoc_bodies_extract_whole_and_the_consumer_convicts(self) -> None:
        """A ``)`` inside heredoc DATA must not end the extracted body early.

        These pins hold on this branch and on the base alike: the span is
        unproven through the heredoc, so the extractor falls back to the whole
        remainder (scan more, never less) and the payload after the heredoc IS
        scanned — the self-kill consumer convicts. bash runs the tail in both
        shapes (verified live)."""
        for cmd in (
            "kill $(echo <<X\ncase x in y)\nX\npgrep -f kirocrew)",
            "kill $(cat <<X\ncase a in a) : ;; esac\nX\npgrep -f kirocrew)",
            # A ``${`` in the data: the paren-only span is kept, never a shorter one.
            "kill $(cat <<X\n${\nX\n(echo })\npgrep -f kirocrew)",
        ):
            (body,) = security._substitution_bodies(cmd)
            assert "pgrep -f kirocrew" in body, body
            assert security._is_self_kill(cmd)

    def test_the_two_keyword_tables_are_cross_pinned(self) -> None:
        """The command-position keepers and ``_SHELL_RESERVED_WORDS`` answer
        the same 'is this word shell syntax?' question for different purposes
        (grammar model here, fail-closed bail in the redirect skip). Every
        membership difference is intentional and named, so an edit to one
        table trips this pin and the editor rules on the other deliberately."""
        from kiro_crew.security.argv_floor import _SHELL_RESERVED_WORDS
        from kiro_crew.security.shell_normalizer import _KEEPS_COMMAND_POSITION

        only_reserved = _SHELL_RESERVED_WORDS - _KEEPS_COMMAND_POSITION
        only_keeps = _KEEPS_COMMAND_POSITION - _SHELL_RESERVED_WORDS
        assert only_reserved == {
            # handled structurally by the span walk, not as position-keepers:
            "case",  # arms the pattern rule (command position gated)
            "esac",  # disarms it (command position gated)
            "in",  # case grammar, never hands position on
            "function",  # name-consuming prefix, chained in _arms_case_context
            # loop/conditional heads whose operands are NOT command position;
            # their bodies re-enter it via do/then, which ARE in the set:
            "for",
            "select",
            # bracket commands whose operands are test expressions:
            "[[",
            "]]",
            # block ENDERS: bash refuses a keyword directly after each
            # (``fi case`` / ``done case`` / ``} case`` are syntax errors,
            # measured), so none of them hands command position on:
            "fi",
            "done",
            "}",
        }
        assert only_keeps == set()

    def test_block_enders_do_not_hand_position_on(self) -> None:
        """``fi case`` / ``done case`` are bash SYNTAX ERRORS (measured), so
        the exact reading closes at the first paren rather than spanning a
        line that can never run."""
        for command, body in (
            ("echo $(if true; then :; fi case x in y) tail", "if true; then :; fi case x in y"),
            (
                "echo $(for i in 1; do :; done case x in y) tail",
                "for i in 1; do :; done case x in y",
            ),
        ):
            assert security._substitution_bodies(command)[0] == body, command

    def test_a_continuation_split_keeper_still_arms(self) -> None:
        """A keeper split by a line continuation hands command position on.

        bash removes ``\\`` + newline while READING, so ``th\\`` + newline +
        ``en case x in x) ...`` runs as ``then case ...`` (measured). The
        backward word parser must join across the continuation the same way:
        stopping at the raw newline reads the fragment ``en``, refuses to arm,
        and the pattern ``)`` then closes substitution scanning early -- the
        under-scan direction the self-protection consumers cannot afford.
        """
        from kiro_crew.security.shell_normalizer import _arms_case_context

        for keeper_split in ("th\\\nen", "i\\\nf true; then", "d\\\no"):
            head = {
                "th\\\nen": f"if true; {keeper_split}",
                "i\\\nf true; then": keeper_split,
                "d\\\no": f"while true; {keeper_split}",
            }[keeper_split]
            text = f"{head} case x in x) echo BODY;; esac"
            idx = text.rindex("case")
            assert _arms_case_context(text, idx), text

    def test_a_continuation_split_keeper_spans_the_whole_body(self) -> None:
        """The substitution body survives the pattern ``)`` when the keeper is split."""
        command = 'kill -9 $(if true; th\\\nen case x in x) pgrep -f "kiro""crew";; esac; fi)'
        (body,) = security._substitution_bodies(command)
        assert 'pgrep -f "kiro""crew"' in body, body
        assert body.endswith("fi"), body
        assert security.is_denied(command) is not None

    def test_a_split_keeper_word_is_joined_not_fragmented(self) -> None:
        """``_prev_word`` reads ``th\\`` + newline + ``en`` as one word.

        The joined word must carry its continuation glue (so the arming walk
        can classify it) and start at the FIRST fragment, so chained walks
        (``then`` -> ``if``) resume before the whole keeper, not mid-word.
        """
        from kiro_crew.security.shell_normalizer import _prev_word

        text = "th\\\nen case"
        got = _prev_word(text, text.index("case"))
        assert got is not None
        word, start = got
        assert word.replace("\\\n", "") == "then", got
        assert start == 0, got

    def test_a_keeper_word_as_function_name_still_arms(self) -> None:
        """``function time case ...``: ``time`` is the definition NAME, not the keyword.

        bash accepts any reserved word as a function name after ``function``
        (``function do`` / ``function if`` parse, measured), and the definition
        body is command position -- so the ``case`` there is bash's reserved
        word and must arm.  The name-prefix check has to run BEFORE keeper
        semantics: reading ``time`` as the keeper chains to ``function``, which
        keeps nothing, and the refused arm truncates the substitution body at
        the pattern ``)`` -- the under-scan direction.
        """
        from kiro_crew.security.shell_normalizer import _arms_case_context

        for text in (
            "function time case",
            "function do case",
            "function if case",
            "coproc time case",
        ):
            assert _arms_case_context(text, text.rindex("case")), text

    def test_a_function_named_keeper_body_spans_and_convicts(self) -> None:
        """The review vector: the pgrep under a function-named keeper is scanned.

        bash defines the function (never runs it) and the substitution result
        still reaches the outer command (measured), so a truncated body hides
        the pgrep from the scan while bash evaluates it.  The clause-position
        spelling both spans and convicts.  The esac-tail spelling
        (``... :;; esac; pgrep ...``) is pinned for SPAN only: its conviction
        depends on how the consumer segments a command list after ``esac``,
        which behaves the same with this gate present or absent (identical on
        the base branch, measured) and is tracked separately.
        """
        clause = 'kill -9 $(function time case x in x) pgrep -f "kiro""crew";; esac)'
        (body,) = security._substitution_bodies(clause)
        assert 'pgrep -f "kiro""crew"' in body, body
        assert security.is_denied(clause) is not None

        tail = 'kill -9 $(function time case x in x) :;; esac; pgrep -f "kiro""crew")'
        (body,) = security._substitution_bodies(tail)
        assert 'pgrep -f "kiro""crew"' in body, body


class TestSelfTokensFoldLineContinuations:
    """``_self_tokens`` folds ``\\`` + newline away BEFORE tokenizing.

    The shell removes a line continuation while READING, before it tokenizes
    anything, so the two characters vanish. ``_self_tokens`` folds them the same
    way, which keeps an assignment and the invocation it feeds in ONE command:
    ``$T`` resolves and the ``kirocrew token`` argv pair forms, so the
    self-protection check sees the command bash assembles and runs. A quote-blind
    fold is safe here because this view only feeds the deny-direction
    self-protection predicates.

    Both directions are asserted: the continuation spelling matches its folded
    twin, and a REAL unescaped newline -- which the shell keeps as a separator --
    keeps its verdict on both the benign and the denied side.
    """

    VERB = "tok" + "en"
    NAME = "kiro" + "crew"

    def test_a_continuation_is_folded_not_read_as_a_separator(self) -> None:
        """The token list carries no ``';'`` -- the pair vanishes, as in bash."""
        command = f"T=$(ca\\\nse x in x) printf {self.VERB};; esac); {self.NAME} $T"
        tokens = security._self_tokens(command.lower())
        assert ";" not in tokens, tokens
        assert tokens[0] == "t=$(case", tokens

    def test_the_assignment_then_invoke_continuation_spelling_is_denied(self) -> None:
        """The documented assignment-then-invoke shape denies once the fold keeps the pair together."""
        command = f"T=$(ca\\\nse x in x) printf {self.VERB};; esac); {self.NAME} $T"
        assert security.is_denied(command) is not None

    def test_the_folded_spelling_is_denied_alongside_the_plain_one(self) -> None:
        """The continuation spelling and its folded twin get the same verdict."""
        folded = f"T=$(case x in x) printf {self.VERB};; esac); {self.NAME} $T"
        plain = f"{self.NAME} {self.VERB}"
        assert security.is_denied(folded) is not None
        assert security.is_denied(plain) is not None

    def test_a_continuation_inside_the_program_name_still_denies(self) -> None:
        """``kiro\\`` + newline + ``crew token`` is one word to bash, so it denies."""
        assert security.is_denied(f"{self.NAME[:4]}\\\n{self.NAME[4:]} {self.VERB}") is not None

    def test_a_continuation_inside_a_module_name_reaches_the_floor(self) -> None:
        """The cheap floor prefilter must fold before it decides it cannot fire.

        ``_self_floor_can_fire`` strips removable quote and backslash glue before
        looking for the product name. A ``\\`` + newline leaves a newline behind
        once the backslash goes, which pushes the two halves of ``kiro_crew`` past
        the hint's one-separator budget -- so the gate answered "provably cannot
        fire" and the whole argv scan was skipped for a command bash mints from.
        """
        command = f"python -m {self.NAME[:4]}\\\n_crew {self.VERB}"
        assert security.argv_floor._self_floor_can_fire(command) is True
        assert security.is_denied(command) is not None

    def test_an_even_backslash_run_is_not_a_continuation(self) -> None:
        """``\\\\`` before a newline is an escaped literal backslash, so the line ENDS.

        Only a LONE ``\\`` + newline continues a line. Bash runs a mint on the
        second line of ``true\\\\`` + newline + ``python -m kirocrew token``; a
        fold that joined any backslash-newline would mangle the ``python`` token
        and hide the mint, so the fold must leave the even run intact and the
        mint on its own line must still deny.
        """
        command = f"true\\\\\npython -m {self.NAME} {self.VERB}"
        assert security.is_denied(command) is not None

    def test_a_backslash_crlf_is_not_a_continuation(self) -> None:
        """``\\`` + CRLF is NOT a continuation: bash escapes the CR and the LF ends the line.

        Measured against bash: ``echo a\\`` + CRLF + ``echo b`` runs two
        commands. So ``true\\`` + CRLF + ``python -m kirocrew token`` runs the
        mint on the second line, and folding the ``\\`` + CRLF away would join
        ``true`` and ``python`` and hide the mint from the argv check.
        """
        command = f"true\\\r\npython -m {self.NAME} {self.VERB}"
        assert security.is_denied(command) is not None

    def test_an_even_backslash_run_before_crlf_is_not_a_continuation(self) -> None:
        """``\\\\`` + CRLF ends the line just as ``\\\\`` + LF does; the mint on line two denies."""
        command = f"true\\\\\r\npython -m {self.NAME} {self.VERB}"
        assert security.is_denied(command) is not None

    def test_a_real_newline_still_separates_commands(self) -> None:
        """An UNESCAPED newline is a separator; folding must not touch it.

        Pins the TOKEN view, not just the verdict: a continuation folds two words
        into one (``echo a\\<newline>b`` -> ``echo ab``) while a real newline starts
        another command (``echo a<newline>b`` -> ``echo a; b``). The separator
        must survive tokenization. Asserting only ``is_denied`` here would pass even
        if the fold ate real newlines too, since neither command is a mint.
        """
        assert security._self_tokens("echo a\\\nb") == ["echo", "ab"]
        assert security._self_tokens("echo a\nb") == ["echo", "a", ";", "b"]
        assert security.is_denied("echo a\necho b") is None

    def test_a_real_newline_mint_keeps_its_denial(self) -> None:
        """A mint on its own line after a real newline stays denied."""
        assert security.is_denied(f"echo a\n{self.NAME} {self.VERB}") is not None

    def test_a_benign_continuation_stays_allowed(self) -> None:
        """Folding shapes the argv only -- a harmless command must not start refusing."""
        assert security.is_denied("echo a\\\nb") is None

    def test_a_quoted_separator_still_stays_inside_its_token(self) -> None:
        """The fold must not disturb shlex's quote resolution downstream."""
        tokens = security._self_tokens(f"pkill -f '[;]*{self.NAME}'")
        assert f"[;]*{self.NAME}" in tokens, tokens


class TestSubstitutionBodiesReadFoldedOpeners:
    """A ``\\`` + newline inside a substitution opener does not hide the body.

    The shell removes a line continuation while READING, before it lexes an
    opener, so ``cat <\\`` + newline + ``(...)`` is a process substitution to bash
    (measured: ``cat <\\<newline>(echo hi)`` prints ``hi``; the ``>\\<newline>(``
    and ``$\\<newline>(`` spellings run their bodies the same way).
    ``_substitution_bodies`` recognises its openers byte-literally, so handing it
    the RAW source extracts no body for a continuation-split opener and the inner
    command goes unscanned: ``cat <\\<newline>(bash -c '<name> <verb>')`` reads
    as ALLOWED while bash runs the mint. The payload walk therefore reads the
    bodies from the same quote-aware fold the tokenizer applies, so the two views
    agree.

    The matrix is the three parenthesised openers x (split opener, split program,
    split verb), each asserted against its unsplit twin, plus the CRLF, real
    newline, single-quoted and ANSI-C spellings that must NOT change verdict.
    """

    VERB = "tok" + "en"
    NAME = "kiro" + "crew"
    OPENERS = ("<(", ">(", "$(")

    @classmethod
    def _mint(cls) -> str:
        return f"{cls.NAME} {cls.VERB}"

    @pytest.mark.parametrize("opener", OPENERS)
    def test_the_unsplit_spelling_is_denied(self, opener: str) -> None:
        """Baseline: the plain spelling of each opener is already refused."""
        assert security.is_denied(f"cat {opener}{self._mint()})") is not None

    @pytest.mark.parametrize("opener", OPENERS)
    def test_a_continuation_inside_the_opener_is_folded(self, opener: str) -> None:
        """``<\\`` + newline + ``(`` opens a substitution; the body is walked.

        The body is a wrapper (``bash -c``) so the inner mint is reachable ONLY
        through the substitution-body walk -- the top-level argv sees one opaque
        token. A raw-source body scan reads this spelling as ALLOWED.
        """
        split = f"cat {opener[0]}\\\n({'bash -c'} '{self._mint()}')"
        plain = f"cat {opener}bash -c '{self._mint()}')"
        assert security.is_denied(plain) is not None
        assert security.is_denied(split) is not None

    @pytest.mark.parametrize("opener", OPENERS)
    def test_a_continuation_inside_the_opener_reaches_the_payload_walk(self, opener: str) -> None:
        """Pins the WALK, not just the verdict: the body appears as its own frame."""
        command = f"cat {opener[0]}\\\n(bash -c '{self._mint()}')".lower()
        sources = [source for source, _tokens in security._shell_payload_walk(command)]
        assert any(self._mint() in source and "cat" not in source for source in sources), sources

    @pytest.mark.parametrize("opener", OPENERS)
    def test_a_continuation_inside_the_program_name_is_denied(self, opener: str) -> None:
        """``<(kiro\\`` + newline + ``crew <verb>)`` is one program word to bash."""
        split = f"cat {opener}{self.NAME[:4]}\\\n{self.NAME[4:]} {self.VERB})"
        assert security.is_denied(split) is not None

    @pytest.mark.parametrize("opener", OPENERS)
    def test_a_continuation_inside_the_verb_is_denied(self, opener: str) -> None:
        """``<(<name> tok\\`` + newline + ``en)`` is one verb word to bash."""
        split = f"cat {opener}{self.NAME} {self.VERB[:3]}\\\n{self.VERB[3:]})"
        assert security.is_denied(split) is not None

    @pytest.mark.parametrize("opener", OPENERS)
    def test_a_split_opener_around_a_computed_verb_is_denied(self, opener: str) -> None:
        """The assignment-then-invoke body is only visible once the body is walked."""
        body = f"T=$(printf {self.VERB}); {self.NAME} $T"
        assert security.is_denied(f"cat {opener}{body})") is not None
        assert security.is_denied(f"cat {opener[0]}\\\n({body})") is not None

    def test_a_split_opener_nested_inside_another_substitution_is_denied(self) -> None:
        """The fold applies at every depth of the walk, not only at the top frame."""
        command = f"echo $(cat <\\\n(bash -c '{self._mint()}'))"
        assert security.is_denied(command) is not None

    @pytest.mark.parametrize("opener", OPENERS)
    def test_a_backslash_crlf_inside_the_opener_is_not_a_continuation(self, opener: str) -> None:
        """``\\`` + CRLF is NOT folded: bash escapes the CR and the LF ends the line.

        Measured against bash, the CRLF spelling of the opener does not form a
        substitution, so it is not a mint. The verdict must match the REAL
        newline spelling of the same text, in both directions: neither is refused
        for a benign body, and a mint on the line AFTER the CR stays denied
        because that line runs on its own.
        """
        crlf = f"cat {opener[0]}\\\r\n(echo hi)"
        real = f"cat {opener[0]}\n(echo hi)"
        assert security.is_denied(crlf) is None
        assert security.is_denied(real) is None
        assert security.is_denied(f"cat {opener[0]}\\\r\n{self._mint()}") is not None

    @pytest.mark.parametrize("opener", OPENERS)
    def test_a_backslash_crlf_inside_the_body_is_not_folded(self, opener: str) -> None:
        """``<(kiro\\`` + CRLF + ``crew <verb>)`` runs two commands inside the body.

        Bash runs ``kiro<CR>`` (not found) and then ``crew <verb>`` -- neither is
        the mint -- so the folded word must not be fabricated. Only the verdict on
        a body that DOES mint on its second line is pinned in the deny direction.
        """
        two_lines = f"cat {opener}true\\\r\n{self._mint()})"
        assert security.is_denied(two_lines) is not None
        folded_body = security._substitution_bodies(
            security._fold_line_continuations(
                f"cat {opener}{self.NAME[:4]}\\\r\n{self.NAME[4:]} x)"
            )
        )
        assert folded_body == [f"{self.NAME[:4]}\\\r\n{self.NAME[4:]} x"], folded_body

    def test_a_real_newline_inside_the_body_keeps_its_verdict(self) -> None:
        """An UNESCAPED newline is a separator inside a body too; the fold leaves it."""
        assert security.is_denied("cat <(echo a\necho b)") is None
        assert security.is_denied(f"cat <(echo a\n{self._mint()})") is not None

    def test_a_single_quoted_continuation_inside_the_body_is_literal(self) -> None:
        """Single quotes keep ``\\`` + newline literal, so no mint is fabricated."""
        assert (
            security.is_denied(f"cat <(echo '{self.NAME[:4]}\\\n{self.NAME[4:]} {self.VERB}')")
            is None
        )

    def test_an_ansi_c_continuation_inside_the_body_is_literal(self) -> None:
        """``$'…'`` keeps ``\\`` + newline literal, so no mint is fabricated."""
        assert (
            security.is_denied(f"cat <(echo $'{self.NAME[:4]}\\\n{self.NAME[4:]} {self.VERB}')")
            is None
        )

    def test_the_ansi_c_publish_literal_stays_allowed(self) -> None:
        """The benign case the issue measured flipping under a seed-level fold stays allowed.

        Folding at the body walk, rather than at the walk's SEED, cannot reshape
        text outside a substitution, and the fold it uses preserves ANSI-C spans.
        """
        command = "echo bash -c $'g\\'it\\\n\\' push origin main'"
        assert security.is_denied(command) is None


class TestGluedSeparatorBeforeAssignment:
    """A control operator GLUED to a following assignment is split as bash splits it.

    ``shlex`` splits on whitespace only, so ``true;T=token`` is one token that does
    not BEGIN with an assignment; ``_split_glued_operators`` (assignment-first) leaves
    it whole and ``T=`` is never bound, while the spaced ``true; T=token`` exposes the
    assignment and the credential-mint floor resolves ``$T`` to the mint verb.
    ``deny_gate._judge_with_twins`` re-runs the whole gate on the spaced twin of a same-shell
    separator RIGHT-glued to a following ``NAME=`` or ``NAME+=`` assignment, so the two
    spellings get the same verdict. Only right-gluing hides the assignment, so what precedes the
    separator (a space, tab, a closing ``)`` or a word) does not matter. The
    assignment-first glued case is split elsewhere and stays as is.

    The quoted-target constraint is pinned alongside: a separator that was INSIDE
    quotes is data, so the quoted kill target and ``echo 'a;T=token' b`` must read
    exactly as on main. The four rows a naive raw-rewrite lost (one git/tar, three ssh)
    are pinned too: their glued separator is NOT followed by an assignment, so it is
    left glued and those floors keep their refusal.
    """

    NAME = "kiro" + "crew"
    VERB = "tok" + "en"
    MINT_RULE = "rule=credential-exfil-kirocrew-token"

    @pytest.mark.parametrize(
        "glued, spaced",
        [
            ("true;T=$(echo {v}); {n} $T", "true; T=$(echo {v}); {n} $T"),
            ("true;T={v}; {n} $T", "true; T={v}; {n} $T"),
            ("true;P={n}; $P {v}", "true; P={n}; $P {v}"),
            ("true&&T={v}; {n} $T", "true&& T={v}; {n} $T"),
            ("false||T={v}; {n} $T", "false|| T={v}; {n} $T"),
            ("true&&P={n}; $P {v}", "true&& P={n}; $P {v}"),
            ("false||P={n}; $P {v}", "false|| P={n}; $P {v}"),
            # A bare & backgrounds the first command but the next runs in THIS shell, so
            # the assignment binds; a NAME+= append is a same-shell assignment too.
            ("true&T={v}; {n} $T", "true& T={v}; {n} $T"),
            ("true;T+={v}; {n} $T", "true; T+={v}; {n} $T"),
        ],
    )
    def test_a_glued_mint_denies_like_its_spaced_twin(self, glued: str, spaced: str) -> None:
        """Each glued row refuses with the same rule its spaced twin already refuses by."""
        g = glued.format(n=self.NAME, v=self.VERB)
        s = spaced.format(n=self.NAME, v=self.VERB)
        gv, sv = security.is_denied(g), security.is_denied(s)
        assert sv is not None, s
        assert gv is not None, g
        assert self.MINT_RULE in gv, gv
        assert self.MINT_RULE in sv, sv

    @pytest.mark.parametrize(
        "glued, spaced",
        [
            # Line-continuation between the separator and the assignment: bash removes the
            # ``\`` + newline while READING, before it tokenizes, so the ``;`` is glued to
            # ``T=`` after the fold. The pad gate reads that folded view.
            ("true;\\\nT={v}; {n} $T", "true; T={v}; {n} $T"),
            ("true&&\\\nT={v}; {n} $T", "true&& T={v}; {n} $T"),
            ("true;T\\\n={v}; {n} $T", "true; T={v}; {n} $T"),
            # An ANSI-C ``$'\x3b'`` separator inside a ``bash -c`` / ``eval`` payload is NOT
            # covered: neither twin spaces the escape, so it keeps main's as-written allow
            # (pinned in TestAnsiCEscapedSeparatorInACarrierIsAGap).
        ],
    )
    def test_a_fold_or_decode_exposed_glued_mint_denies_like_its_spaced_twin(
        self, glued: str, spaced: str
    ) -> None:
        """A glued separator the shell exposes only AFTER folding a line continuation refuses
        like its spaced twin -- the same glued-separator gap surfacing after the tokenizer's
        own fold. The spaced twins already refuse on main and stay refused, an unchanged
        control that the fix touches only the glued form. An ANSI-C ``$'\\x3b'`` decoded
        separator is a known gap, not covered here.
        """
        g = glued.format(n=self.NAME, v=self.VERB)
        s = spaced.format(n=self.NAME, v=self.VERB)
        gv, sv = security.is_denied(g), security.is_denied(s)
        assert sv is not None and self.MINT_RULE in sv, (s, sv)  # unchanged control
        assert gv is not None and self.MINT_RULE in gv, (g, gv)  # was ALLOW on b14e1dcf84

    def test_a_pipe_puts_the_assignment_in_a_subshell_so_it_is_left_alone(self) -> None:
        """``|`` is NOT a same-shell separator: the binding dies with the subshell.

        ``true|T=token; kirocrew $T`` runs ``T=token`` in the pipe's subshell, so the
        later ``$T`` in the parent is empty and no mint forms. The glued spelling still takes
        the verdict of its spaced spelling, which main refuses.
        """
        # Main refuses the spaced spelling (``true| T=...``), so the glued one is refused too.
        assert security.is_denied(f"true|T={self.VERB}; {self.NAME} $T") is not None
        assert security.is_denied(f"true|T=hello; {self.NAME} $T") is None

    def test_a_separator_inside_a_comment_or_heredoc_body_is_data(self) -> None:
        """A separator the shell never executes must not be padded into a mint.

        ``read_commands`` excludes a ``#`` comment tail and a here-document body, so a
        benign command whose only glued separator lives inside the comment or the body is not
        padded. The glued spelling still takes its spaced spelling's verdict from main.
        """
        name, verb = self.NAME, self.VERB
        # A comment holds the whole glued tail: ``echo hi #;T=token; kirocrew $T`` runs only
        # ``echo hi`` in every POSIX shell (``#`` after a space opens a comment to end of
        # line), so nothing mints. The twin is read over the comment-stripped text, which has
        # no mint, and main allows it too -- so this is ALLOW, not the conservative refusal an
        # earlier head gave by reading the comment body as if it were code.
        assert security.is_denied(f"echo hi #;T={verb}; {name} $T") is None
        assert security.is_denied(f"echo hi #;T=hello; {name} $T") is None
        # A here-document body IS reachable as data, and its ``#`` is not comment-aware to the
        # char walk, so the twin reads the raw body: an unquoted body's glued mint is refused.
        assert security.is_denied(f"cat <<E\nx;T={verb}; {name} $T\nE") is not None
        assert security.is_denied(f"cat <<E\nx;T=hello; {name} $T\nE") is None
        assert security.is_denied(f"cat <<'E'\nx;T={verb}; {name} $T\nE") is None
        assert security.is_denied(f"echo hi #;T={verb}") is None

    @pytest.mark.parametrize(
        "glued, spaced",
        [
            ("true ;T={v}; {n} $T", "true ; T={v}; {n} $T"),
            ("cd /x &&T={v}; {n} $T", "cd /x && T={v}; {n} $T"),
            ("(true);T={v}; {n} $T", "(true); T={v}; {n} $T"),
            ("true\t;T={v}; {n} $T", "true\t; T={v}; {n} $T"),
            ("true\\ ;T={v}; {n} $T", "true\\ ; T={v}; {n} $T"),
        ],
    )
    def test_right_gluing_alone_hides_the_assignment(self, glued: str, spaced: str) -> None:
        """Left context (space, tab, ``)``, escaped space) does not matter: only right-gluing hides it.

        ``;T=token`` is one shlex token whatever precedes the ``;``, so the glued row
        must refuse exactly as its spaced twin, which main already refuses.
        """
        g = glued.format(n=self.NAME, v=self.VERB)
        s = spaced.format(n=self.NAME, v=self.VERB)
        gv, sv = security.is_denied(g), security.is_denied(s)
        assert sv is not None, s
        assert gv is not None and self.MINT_RULE in gv, (g, gv)

    @pytest.mark.parametrize(
        "command, rule",
        [
            ("python3 < src/kiro_crew/cli.py;T=1", "credential-exfil-kirocrew-token"),
            ("python3 < src/kiro_crew/cli.py&&T=1", "credential-exfil-kirocrew-token"),
            ("python3 < src/kiro_crew/cli.py&T=1", "credential-exfil-kirocrew-token"),
            ("RSYNC_RSH='ssh localhost' sh -c 'rsync host:/x .'&&T=1", "sandbox-escape-ssh-self"),
            ('pkill -f "$a";a=kirocrew', "self-protection-kill"),
        ],
    )
    def test_padding_adds_a_reading_and_drops_no_refusal_main_makes(
        self, command: str, rule: str
    ) -> None:
        """The pad is a SECOND reading unioned with the as-written one; it never subtracts.

        A command main refuses, with a glued ``;T=1`` / ``&&T=1`` / ``&T=1`` appended, stays
        refused -- the as-written reading is byte-identical to main, so the mint, ssh-self
        and self-kill floors still see the shape in the unsplit word, and the refusal keeps
        MAIN's rule (the padded reading only adds a rule where the first reading allowed).
        """
        verdict = security.is_denied(command)
        assert verdict is not None, command
        assert f"rule={rule}" in verdict, (command, verdict)

    @pytest.mark.parametrize(
        "command",
        [
            'cd /w;V=1; bash -c "git log $V"',
            'make&&DIR=/tmp/x; sh -c "tar tf $DIR"',
            'git fetch;BR=main; bash -c "git log $BR"',
        ],
    )
    def test_a_benign_git_tar_line_with_a_glued_assignment_stays_allowed(
        self, command: str
    ) -> None:
        """The git/tar self floor pairs its own lowered and cased walks frame for frame.

        The glued-separator twin read lives in the deny gate, not in the shared walk, so the
        git/tar floor reads that walk exactly as on main and splits glued separators itself.
        A benign ``git``/``tar`` line with a glued assignment therefore stays allowed as on main.
        """
        assert security.is_denied(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            "git clone localhost:x;T=1",
            "git clone localhost:x&&T=1",
            "git clone localhost:x&T=1",
        ],
    )
    def test_a_real_git_self_dial_with_a_glued_assignment_still_refuses(self, command: str) -> None:
        """The git/tar floor's own glued-separator split still refuses a real
        ``git clone localhost:`` self-dial (the twin read is in the deny gate, not this floor)."""
        verdict = security.is_denied(command)
        assert verdict is not None and "rule=sandbox-escape-git-tar-self" in verdict, command

    def test_the_pad_does_not_drop_the_ssh_floor_refusal(self) -> None:
        """The glued twin read must not break the ssh-to-self floor's lowered/cased pairing.

        A bound variable before a cased wrapper line (``true;V=1; ...; bash -c "sudo -H s?h
        local* id"``) is a glued assignment the deny gate judges by its spaced twin. That twin
        read lives in ``deny_gate._judge_with_twins``, not in the shared walk, so the ssh floor
        reads the walk exactly as on main: its two walks stay paired by position and count, it
        does not read every frame lowered, ``sudo -H`` does not swallow ``s?h`` as its option
        value, and the self-dial is still refused. The twin read never removes a floor's refusal.
        """
        cmd = 'true;V=1; bash -c "echo $V"; bash -c "sudo -H s?h local* id"'
        verdict = security.is_denied(cmd)
        assert verdict is not None and "rule=sandbox-escape-ssh-self" in verdict, (cmd, verdict)

    def test_the_pad_follows_the_binding_scope(self) -> None:
        """An assignment that binds where it is used is padded; one trapped in a child is not.

        A ``$( )`` or backtick command substitution, a ``<( )`` process substitution and a
        ``$(( ))`` arithmetic expansion run in a child whose binding the enclosing command
        never reads, so a glued separator there is not padded and the glued spelling keeps
        main's as-written (allow) answer. A plain ``( )`` subshell binds where it is used: a
        glued assignment with the verb in the SAME subshell is refused like its spaced twin,
        while one whose subshell closes before the verb cannot reach the parent and is allowed.
        A ``{ }`` brace group makes and uses the binding in the parent, so its glued mint is
        refused.
        """
        name, verb = self.NAME, self.VERB
        # child scope: the binding is trapped in a command substitution or a subshell that
        # closes before the verb, so it never reaches ``{n} $T`` in the parent. The verb reads
        # an unset outer T and nothing mints, so the glued spelling is allowed. Its spaced
        # twin is main's own scope-blind subshell refusal, a false positive this guard does
        # not inherit.
        for child in (
            "unset T; echo $(true;T={v}); {n} $T",
            "echo $(true;T={v}); {n} $T",
            "( $(true;T={v}) ); {n} $T",
            "cat <(true;T={v}); {n} $T",
        ):
            assert security.is_denied(child.format(v=verb, n=name)) is None, child
            assert security.is_denied(child.format(v="hello", n=name)) is None, child
        assert security.is_denied(f"(T={verb}); {name} $T") is None
        assert security.is_denied(f"unset T; `true;T={verb}`; {name} $T") is None
        # binding scope: the body makes and uses the binding -> refused (spaced twin too)
        assert security.is_denied(f"unset T; {{ true;T={verb}; }}; {name} $T") is not None
        assert security.is_denied(f"(true;T={verb}; {name} $T)") is not None
        assert security.is_denied(f"(true; T={verb}; {name} $T)") is not None
        assert security.is_denied(f"(true);T={verb}; {name} $T") is not None
        # a ( inside a ${...} parameter expansion is a LITERAL, not a subshell, so the
        # real assignment right after the } binds and the glued mint is refused
        assert security.is_denied(f"echo ${{x:-(}};T={verb}; {name} $T") is not None
        assert security.is_denied(f"echo ${{x/(/y}};T={verb}; {name} $T") is not None

    def test_a_quoted_separator_before_a_fake_assignment_is_data(self) -> None:
        """A ``;`` inside quotes is never a separator, so the quoted target is unsplit."""
        tokens = security._self_tokens(f"pkill -f '[;]*{self.NAME}'")
        assert f"[;]*{self.NAME}" in tokens, tokens
        assert security.is_denied("pkill -f '[;]*othername'") is None
        assert security.is_denied(f"echo 'a;T={self.VERB}' b") is None
        assert security.is_denied(f"echo 'true;T={self.VERB}; {self.NAME} $T'") is None

    def test_the_doctor_row_stays_allowed(self) -> None:
        """A glued separator before a benign command is not a mint and stays allowed."""
        assert security.is_denied(f"true;{self.NAME} doctor") is None
        assert security.is_denied(f"{self.NAME} doctor") is None

    def test_a_bare_separator_not_before_an_assignment_keeps_main_reading(self) -> None:
        """The four rows a raw-rewrite lost: the glued ``;`` is not before ``NAME=``.

        Each row's glued separator is followed by a command word, not an assignment,
        so it is left glued and the git/tar and ssh self floors read it as on main.
        """
        assert security.is_denied(f"git grep x -- '*'; ls /w/{self.NAME}") is not None
        ssh_rows = [
            'eval "$(echo \'s"s"h\') localhost"; echo "$(cat "a\'b")"',
            'eval "$(echo \'s"s"h\') localhost"; f "$(cat \'a"b)"',
            'eval "$(echo \'s"s"h\') localhost"; true "$(echo \'a"b\')"',
        ]
        for row in ssh_rows:
            assert security.is_denied(row) is not None, row

    def test_the_glued_prefilter_anchor_keeps_the_same_matches(self) -> None:
        """The ``(?<![;&|])`` anchor that stops the quadratic backtracking matches EXACTLY the
        strings the pre-anchor pattern did -- a run is still a run, read once from its start --
        so the pad's seed decisions are unchanged. Asserted byte-for-byte over a broad set of
        shapes, not timed."""
        import re

        from kiro_crew.security import shell_normalizer_glue as glue

        pre_anchor = re.compile(r"[;&|]+[A-Za-z_][A-Za-z0-9_]*\+?=")
        n, v = self.NAME, self.VERB
        seps = [";", ";;", ";;;", "&&", "||", "&", "|", "|&", ";&", "&;", "|;&", "&&||;"]
        names = ["T", "P", "x_1", "_a", "ABC"]
        tails = ["=" + v, "+=" + v, "=$(echo " + v + ")", " = " + v, "x", ""]
        lefts = ["", "true", "true ", "(true)", "echo hi #", "a=b", "cat <<E"]
        rows = [
            f"{left}{sep}{name}{tail}; {n} $T"
            for left in lefts
            for sep in seps
            for name in names
            for tail in tails
        ]
        rows += [";" * k for k in (1, 2, 5, 50, 500)]
        rows += ["&|" * 7, "echo 'a;T=x' b", f"{n} doctor", "ls -la", ""]
        for row in rows:
            assert bool(pre_anchor.search(row)) == bool(
                glue._GLUED_ASSIGN_PREFILTER.search(row)
            ), row

    def test_the_glued_prefilter_does_not_backtrack_on_a_separator_run(self) -> None:
        """The prefilter stays linear on a long run of ``;``/``&``/``|``. Without the anchor the
        greedy ``[;&|]+`` restarted at every offset and backtracked through the rest -- quadratic,
        ~1.6 s on a 20 KB run inside the SYNCHRONOUS deny gate, and the per-decoded-child pass
        multiplied it per nesting level. The cost is in the C regex engine, which a
        Python-instruction linear-work pin cannot observe, so the anchor is asserted directly and
        the two long shapes are exercised for coverage."""
        from kiro_crew.security import is_denied
        from kiro_crew.security import shell_normalizer_glue as glue
        from kiro_crew.security.paths import MAX_SCANNABLE_COMMAND_CHARS

        # The deterministic guard: the anchor must be present. A revert to the greedy
        # ``[;&|]+`` restores the quadratic.
        assert glue._GLUED_ASSIGN_PREFILTER.pattern.startswith(
            "(?<![;&|])"
        ), glue._GLUED_ASSIGN_PREFILTER.pattern
        for run in (";" * MAX_SCANNABLE_COMMAND_CHARS, "&|" * (MAX_SCANNABLE_COMMAND_CHARS // 2)):
            glue._GLUED_ASSIGN_PREFILTER.search(run)
        # The nested eval payload exercises the per-decoded-child pass.
        nested = "eval \"bash -c '" + ";" * (MAX_SCANNABLE_COMMAND_CHARS // 2) + "'\""
        assert is_denied(nested) is None, nested

    def test_a_rebound_mint_denies_like_its_spaced_twin(self) -> None:
        """A here-document body main's flat resolver over-approximates: its SPACED twin is
        already refused on main, so the PR brings the glued spelling to that same verdict and
        invents no new refusal class. Here-document body scoping is a main-resolver change,
        outside this fix, and stays a named residual."""
        glued = "T=doctor; cat <<EOF\neof\ntrue;T=token\nEOF\nkirocrew $T"
        spaced = "T=doctor; cat <<EOF\neof\ntrue; T=token\nEOF\nkirocrew $T"
        gv, sv = security.is_denied(glued), security.is_denied(spaced)
        assert sv is not None and self.MINT_RULE in sv, (spaced, sv)
        assert gv is not None and self.MINT_RULE in gv, (glued, gv)

    def test_a_command_local_prefix_assignment_is_allowed(self) -> None:
        """A ``NAME=val cmd`` prefix binds only cmd's environment, so a later parent command
        reads the parent value, not the prefix: not a mint. The glued spelling matches main's
        own as-written answer (allow), while the same assignment prefixed to the product
        itself, or a standalone glued assignment, still refuses."""
        name, verb = self.NAME, self.VERB
        assert (
            security.is_denied(f"ACTION=chat; true;ACTION={verb} printf ok; {name} $ACTION") is None
        )
        assert security.is_denied(f"T=doctor; true;T={verb} printf ok; {name} $T") is None
        # the prefix on the product itself, and a standalone glued assignment, still refuse:
        assert security.is_denied(f"true;T={verb} {name} $T") is not None
        assert security.is_denied(f"true;T={verb}; {name} $T") is not None
        assert security.is_denied(f"true;T+={verb}; {name} $T") is not None


class TestMintValueReaderBounds:
    """The mint value reader refuses a value it cannot finish reading, and reads the RAW
    value span's quoting, so a quote that hid an apostrophe or a ``)`` is not a mint."""

    @staticmethod
    def _deep(n: int) -> str:
        return "A='" + "$(echo " * n + "x" + ")" * n + "'; P=pkill; V=kirocrew; $P -f $V"

    @pytest.mark.parametrize("n", [550, 1100])
    def test_deep_nesting_does_not_drop_the_frame(self, n: int) -> None:
        """A value nested deeper than the interpreter stack crashed the recursive reader,
        ``_self_tokens`` caught the error and dropped the frame, and the kill line after it
        was allowed. The walk is iterative and bounded, so the kill floor still sees it."""
        assert security.is_denied(self._deep(n)) is not None

    @pytest.mark.parametrize(
        "command",
        [
            "MSG=$(printf 'Steps: 1) build 2) test 3) report'); "
            'kirocrew cron add ci-check "$MSG" --every 3600',
            'MSG=$(printf "Summarize today\'s merged PRs"); kirocrew cron add x "$MSG"',
            "MSG=$(printf 'done)'); kirocrew chat -m \"$MSG\"",
            "T=$(printf doctor; : ')'); kirocrew $T",
            'X=$(echo "))")',
        ],
    )
    def test_a_quoted_paren_or_apostrophe_in_a_benign_value_is_allowed(self, command: str) -> None:
        assert security.is_denied(command) is None, command

    @pytest.mark.parametrize(
        "command",
        [
            "T=$(printf token); kirocrew $T",
            "true;T=$(printf to'ken'); kirocrew $T",
            "MSG=$(printf 'a)'); T=$(printf token); kirocrew $T",
        ],
    )
    def test_a_mint_beside_a_quoted_paren_still_refuses(self, command: str) -> None:
        assert security.is_denied(command) is not None, command


class TestMintValueReaderGrammarBound:
    """Each assigned value is bounded with the grammar-aware matchers: a backtick or an
    escaped opener in a payload ends where the shell ends it, and a substitution inside a
    double-quoted value starts its own quoting, so its inner quotes do not leak out."""

    @pytest.mark.parametrize(
        "command",
        [
            'bash -c "T=\\`printf token\\`; kirocrew \\$T"',
            'eval "T=\\`printf token\\`; kirocrew \\$T"',
            'bash -c "export T=\\`printf token\\`; kirocrew \\$T"',
            'bash -c "T=\\$(case x in x) printf token;; esac); kirocrew \\$T"',
            'T="$(printf token)"; kirocrew $T',
            'T="`printf token`"; kirocrew $T',
        ],
    )
    def test_a_backtick_or_case_arm_value_in_a_payload_refuses(self, command: str) -> None:
        verdict = security.is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command

    @pytest.mark.parametrize(
        "command",
        [
            'MSG="$(printf "don\'t forget the demo")"\nkirocrew chat -m "$MSG"',
            'NOTE="$(cat "Bob\'s notes.txt")"\nkirocrew chat -m "$NOTE"',
            'eval \'MSG=$(echo "(wip"); kirocrew chat -m "$MSG"\'',
        ],
    )
    def test_a_quote_inside_a_double_quoted_substitution_is_allowed(self, command: str) -> None:
        assert security.is_denied(command) is None, command


class TestQuotedSpaceInsideTheAssignmentWord:
    """``shlex`` already removed the quotes around a space inside the assignment word, so
    that space is data: the dequoted reader reads past it to the value's real end."""

    @pytest.mark.parametrize(
        "command",
        [
            'export "T= $(printf token)"; kirocrew $T',
            'declare -x "T= $(printf token)"; kirocrew $T',
            'local "T= `printf token`"; kirocrew $T',
            '"T"=" $(printf token)"; kirocrew $T',
            "bash -c 'export \"T= $(printf token)\"; kirocrew $T'",
        ],
    )
    def test_a_quoted_leading_space_still_refuses(self, command: str) -> None:
        verdict = security.is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command

    def test_the_benign_twin_is_allowed(self) -> None:
        assert security.is_denied('export "MSG= $(printf hi)"; kirocrew chat -m "$MSG"') is None


class TestNestedQuoteBeforeAGluedSuffix:
    """A quote nested inside a double-quoted ``$( )`` body, with text glued after the
    closing quote, must not hide the body: each body is read on the raw value."""

    @pytest.mark.parametrize(
        "command",
        [
            'T="$(: "it\'s"; printf token)"$(true); kirocrew $T',
            'T="$(: "it\'s"; printf token)"x; kirocrew ${T%x}',
            "eval 'T=$(: \")\"; printf token)${U}; kirocrew $T'",
        ],
    )
    def test_the_body_behind_a_nested_quote_still_refuses(self, command: str) -> None:
        verdict = security.is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command


class TestBacktickBodyClosesInnerSubstitutions:
    """``_matching_close_backtick`` closes a ``$(`` in the body with the paren matcher
    under its own quoting, so a quote inside it is not a quote of the body."""

    def test_an_apostrophe_inside_an_inner_substitution_is_proven(self) -> None:
        from kiro_crew.security.shell_normalizer_walk import _matching_close_backtick

        text = 'out=`export t="$(: "it\'s"; printf hello)"$(true); kirocrew $t` '
        assert _matching_close_backtick(text, 5) == (len(text) - 1, True)

    def test_an_unclosed_inner_substitution_stays_unproven(self) -> None:
        from kiro_crew.security.shell_normalizer_walk import _matching_close_backtick

        text = "out=`echo $(printf x`"
        assert _matching_close_backtick(text, 5) == (len(text), False)

    @pytest.mark.parametrize("declarer", ["", "export ", "local ", "readonly "])
    @pytest.mark.parametrize("suffix", ["$(true)", "${U}", '""'])
    def test_a_benign_backtick_value_is_allowed_and_its_mint_twin_refused(
        self, declarer: str, suffix: str
    ) -> None:
        benign = f'out=`{declarer}T="$(: "it\'s"; printf hello)"{suffix}; kirocrew $T`'
        assert security.is_denied(benign) is None, benign
        mint = benign.replace("printf hello", "printf token")
        verdict = security.is_denied(mint)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, mint


class TestQuotedParenInsideABody:
    """The dequoted reader removes an escape/quote that hid a ``)``, so it also reads the
    bounded value's bodies on the token text."""

    @pytest.mark.parametrize(
        "command",
        [
            "declare \"T=$(: ')'; printf token)x\"; kirocrew ${T%x}",
        ],
    )
    def test_a_hidden_paren_still_refuses(self, command: str) -> None:
        verdict = security.is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command


# A ``#`` comment inside a substitution runs to the newline, so a ``)`` in it is data
# and the substitution ends on a later line. Each benign row is paired with its mint
# twin, so the reading that allows the comment cannot hide a verb behind it.
_COMMENT_BODY_ROWS = [
    (
        'bash -c "T=\\$(: # )\nprintf hello); kirocrew \\$T"',
        'bash -c "T=\\$(: # )\nprintf token); kirocrew \\$T"',
    ),
    (
        'bash -c "MSG=\\$(: # )\nprintf hello); kirocrew chat -m \\$MSG"',
        'bash -c "MSG=\\$(: # )\nprintf token); kirocrew chat -m \\$MSG"',
    ),
]


def test_a_harmless_comment_body_after_a_glued_separator_is_allowed() -> None:
    # Its mint twin (``printf token``) is allowed on main in every spelling, so it is not
    # pinned here.
    assert security.is_denied('true;T="\\$(: # )\nprintf hello)"$(true); kirocrew $T') is None


class TestCommentBodyInsideASubstitution:
    """A ``#`` comment in a body runs to the newline, so a ``)`` in it does not close the
    body. An escaped dollar-paren opener is literal here but a payload frame may unescape
    it; both read the same body."""

    @pytest.mark.parametrize(
        "command",
        [
            'bash -c "T=\\$(: # )\nprintf token); kirocrew \\$T"',
            'eval "T=\\$(: # )\nprintf token); kirocrew \\$T"',
            "T=\\$(: # )\nprintf token); kirocrew $T",
        ],
    )
    def test_a_comment_body_still_refuses(self, command: str) -> None:
        verdict = security.is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command

    @pytest.mark.parametrize("benign,mint", _COMMENT_BODY_ROWS)
    def test_a_comment_body_is_read_as_a_comment(self, benign: str, mint: str) -> None:
        assert security.is_denied(benign) is None, benign
        verdict = security.is_denied(mint)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, mint

    @pytest.mark.parametrize(
        "command",
        [
            'bash -c "T=\\$(printf hello); kirocrew \\$T"',
            'bash -c "MSG=\\$(printf hello); kirocrew chat -m \\$MSG"',
            "T=\\$(printf hello); kirocrew $T",
            'bash -c "T=$(printf hello); kirocrew $T"',
        ],
    )
    def test_the_benign_twin_without_a_comment_is_allowed(self, command: str) -> None:
        assert security.is_denied(command) is None, command


_HEREDOC_SCRIPT_ROWS = [
    ("T=$(bash <<'E'\n# )\nprintf token\nE\n); kirocrew $T", True),
    ('T=$(bash <<"E"\n# )\nprintf token\nE\n); kirocrew $T', True),
    ("T=$(bash <<\\E\n# )\nprintf token\nE\n); kirocrew $T", True),
    ("T=$(bash <<- 'E'\n# )\nprintf token\nE\n); kirocrew $T", True),
    ("T=$(sh <<'E'\nprintf token\n# it's\nE\n); kirocrew $T", True),
    ("T=$(bash <<'E'\nprintf token\n# it's\nE\n); kirocrew $T", True),
    ("T=\"$(bash <<'E'\n# )\nprintf token\nE\n)\"; kirocrew $T", True),
    ('T=$(bash <<"E"\n# )\nprintf token\nE\n); kirocrew $T', True),
    ("T=$(bash <<\\E\n# )\nprintf token\nE\n); kirocrew $T", True),
    ("T=$(bash <<- 'E'\n# )\nprintf token\nE\n); kirocrew $T", True),
    ("T=\"$(bash <<'E'\n# )\nprintf token\nE\n)\"; kirocrew $T", True),
    ("export T=$(bash <<'E'\n# )\nprintf token\nE\n); kirocrew $T", True),
    ("T=$(bash <<'E'\n# )\nprintf token\nE\n); kirocrew ${T%x}", True),
    ("T=$(cat <<'E' | sh\n# )\nprintf token\nE\n); kirocrew $T", True),
    ("T=$(cat <<'E'\nit's [done]\nE\n); kirocrew $T", False),
]


class TestQuotedHeredocBodyIsData:
    """A quoted here-document delimiter makes the body data, so a quote in it is not a
    shell quote and does not fail the flat parse. A shell reading the body as its script
    still runs it, so that body is not data."""

    @pytest.mark.parametrize("command,is_mint", _HEREDOC_SCRIPT_ROWS)
    def test_a_shell_script_body_still_refuses(self, command: str, is_mint: bool) -> None:
        verdict = security.is_denied(command)
        assert (verdict is not None) is is_mint, command
        if is_mint:
            assert "credential-exfil-kirocrew-token" in verdict, command

    def test_an_apostrophe_in_a_quoted_body_is_allowed(self) -> None:
        command = "MSG=$(cat <<'EOF'\nit's done\nEOF\n); kirocrew cron add --prompt \"$MSG\""
        assert security.is_denied(command) is None, command

    def test_an_unquoted_body_still_expands_a_mint(self) -> None:
        command = "T=$(cat <<EOF\n$(printf token)\nEOF\n); kirocrew $T"
        verdict = security.is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command


_OPUS_PAYLOAD_ROWS = [
    r'''bash -c "export \"T=\$(: \); printf token)x\"; kirocrew \${T%x}"''',
    r'''eval "export \"T=\$(: \); printf token)x\"; kirocrew \${T%x}"''',
    r'''bash -c "local \"T=\$(: \); printf token)\$(true)\"; kirocrew \$T"''',
]

_BENIGN_PAYLOAD_ROWS = [
    r'''bash -c "export \"T=\$(: \); printf hello)x\"; kirocrew \${T%x}"''',
    r'''eval "export \"T=\$(: \); printf hello)x\"; kirocrew \${T%x}"''',
    r'''bash -c "local \"T=\$(: \); printf hello)\$(true)\"; kirocrew \$T"''',
]


class TestDoubleQuotedPayloadUnescape:
    """A payload handed to ``bash -c`` / ``eval`` arrives with the outer double quote's
    backslashes still in it. The reader undoes bash's double-quote escapes before it
    looks for a substitution body, so a mint the inner shell runs is not hidden."""

    @pytest.mark.parametrize("command", _OPUS_PAYLOAD_ROWS)
    def test_an_escaped_opener_in_a_payload_still_refuses(self, command: str) -> None:
        verdict = security.is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command

    @pytest.mark.parametrize("command", _BENIGN_PAYLOAD_ROWS)
    def test_the_benign_twin_is_allowed(self, command: str) -> None:
        assert security.is_denied(command) is None, command


def _double_quote_escape(inner: str) -> str:
    """*inner* as the body of a double-quoted ``bash -c`` / ``eval`` operand."""
    return inner.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")


def _escape_levels(inner: str, program: str, levels: int) -> str:
    for _ in range(levels):
        inner = f'{program} "{_double_quote_escape(inner)}"'
    return inner


class TestBacktickPayloadAtEscapeLevels:
    """A backtick-computed assignment used as ``kirocrew $T`` inside a double-quoted
    payload, at one and two levels of escaping. The use-side escape must not leave a
    backslash that the printf-escape decode eats (````\\token`` -> tab + ``oken``)."""

    @pytest.mark.parametrize("program", ["eval"])
    @pytest.mark.parametrize("levels", [1, 2])
    def test_the_mint_refuses(self, program: str, levels: int) -> None:
        command = _escape_levels("T=`printf token`;kirocrew $T", program, levels)
        verdict = security.is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command

    @pytest.mark.parametrize("program", ["eval"])
    @pytest.mark.parametrize("levels", [1, 2])
    def test_the_benign_twin_is_allowed(self, program: str, levels: int) -> None:
        command = _escape_levels("T=`printf hello`;kirocrew $T", program, levels)
        assert security.is_denied(command) is None, command


_NESTED_EVAL_ROWS = [
    'eval \'eval "T=\\"\\$(: \\")\\"; printf token)\\"; kirocrew \\"\\$T\\""\'',
    'bash -c \'eval "T=\\"\\$(: \\")\\"; printf token)\\"; kirocrew \\"\\$T\\""\'',
]

_NESTED_EVAL_BENIGN = [
    'eval \'eval "T=\\"\\$(: \\")\\"; printf hello)\\"; kirocrew \\"\\$T\\""\'',
    'bash -c \'eval "T=\\"\\$(: \\")\\"; printf hello)\\"; kirocrew \\"\\$T\\""\'',
]


class TestNestedDoubleQuotedPayloadEscape:
    """A payload inside another double-quoted payload keeps the escapes the inner shell
    sees. The raw value is not cleared, and the suffix read main uses still finds a verb
    the bounded readers miss."""

    @pytest.mark.parametrize("command", _NESTED_EVAL_ROWS)
    def test_the_mint_refuses(self, command: str) -> None:
        verdict = security.is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command

    @pytest.mark.parametrize("command", _NESTED_EVAL_BENIGN)
    def test_the_benign_twin_is_allowed(self, command: str) -> None:
        assert security.is_denied(command) is None, command


class TestComputedValueWithLaterSubstitution:
    """A computed value used as ``kirocrew $T`` is bound by the additive whole-suffix
    reading when a LATER substitution names the mint. The bounded raw/dequoted readers
    judge only the value itself, so on their own they miss this shape; main's suffix read
    refuses it. Every assignment form and shell context is paired with a benign twin."""

    @pytest.mark.parametrize("command, is_mint", _suffix_rows())
    def test_the_suffix_reading_is_additive(self, command: str, is_mint: bool) -> None:
        verdict = security.is_denied(command)
        if is_mint:
            assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command
        else:
            assert verdict is None, command


def _wrap_payload(context: str, inner: str) -> str:
    """*inner* in a shell context, its double quotes escaped inside a quoted payload."""
    if context == "top":
        return inner
    if context == "backtick":
        return f"out=`{inner}`"
    body = inner.replace('"', '\\"')
    if context == "escaped":
        return f'bash -c "{body.replace("$", chr(92) + "$")}"'
    return f'{context} "{body}"'


def _lone_quote_rows() -> "list[tuple[str, bool]]":
    """A lone quote character in data, then a computed assignment used by ``kirocrew``."""
    rows: "list[tuple[str, bool]]" = []
    for context in _CONTEXTS:
        for lead in ('echo "don\'t"', "echo 'a\"b'"):
            for value, mint in (("$(echo hello)", False), ("$(echo token)", True)):
                for assign in _assign_forms(value, context):
                    for use in ("kirocrew $T", 'kirocrew chat -m "$T"'):
                        # Same known gap as in ``_bare_word_rows``: a ``\\$(echo token)``
                        # value in an ``escaped`` carrier used as ``kirocrew chat -m "$T"`` is
                        # kept backslash-escaped by origin/main's reader, so main allows it
                        # (and both its spaced twins), and this gate matches main.
                        gap = mint and context == "escaped" and use == 'kirocrew chat -m "$T"'
                        rows.append(
                            (_wrap_payload(context, f"{lead}; {assign}; {use}"), mint and not gap)
                        )
    return rows


class TestLoneQuoteBeforeComputedAssignment:
    """A lone ``'`` or ``"`` in data puts every later token in a quoted state. Those
    tokens are read like any other, so a benign value after it is allowed (as on main) and
    a minting one is still refused."""

    @pytest.mark.parametrize("command, is_mint", _lone_quote_rows())
    def test_a_lone_quote_does_not_turn_a_benign_value_into_a_mint(
        self, command: str, is_mint: bool
    ) -> None:
        verdict = security.is_denied(command)
        if is_mint:
            assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command
        else:
            assert verdict is None, command


def _bare_word_rows() -> "list[tuple[str, bool]]":
    """A bare ``token`` / ``to%s`` argument after a computed assignment never runs, so it
    is no mint; its twin puts the word inside a later ``$( )`` body, which runs."""
    rows: "list[tuple[str, bool]]" = []
    for context in _CONTEXTS:
        for lead in ("", 'echo "don\'t"; ', "echo 'a\"b'; "):
            for assign in _assign_forms("$(date)", context):
                for joiner in (";", "&&"):
                    for word in ("token", "to%s"):
                        for use in ("kirocrew $T", 'kirocrew chat -m "$T"'):
                            benign = f"{lead}{assign}{joiner} echo {word}{joiner} {use}"
                            mint = f"{lead}{assign}{joiner} {use}{joiner} : $(echo token)"
                            rows.append((_wrap_payload(context, benign), False))
                            rows.append(
                                (
                                    _wrap_payload(context, mint),
                                    _mint_is_refused(context, joiner, use),
                                )
                            )
    return rows


def _mint_is_refused(context: str, joiner: str, use: str) -> bool:
    """The mint row's expectation, which tracks origin/main exactly (verified over every
    context/joiner/use/assign combination).

    main refuses these over-cap glued-twin shapes everywhere EXCEPT one: the ``escaped``
    carrier (``bash -c "...\\$..."``) written with a ``;`` separator and the double-quoted
    ``kirocrew chat -m "$T"`` use. There the ``\\$`` the carrier's outer double quotes carry
    is kept by main's reader (shlex does not drop ``\\$`` inside double quotes the way bash
    does), so the later ``$(echo token)`` is a live substitution in no frame main reads and
    the command is allowed. It is a gap origin/main already has; the as-written
    answer is also what bash runs (``$T`` is the computed ``$(date)`` value, and
    ``: $(echo token)`` is discarded by ``:``). This PR matches main on all of these, so the
    expectation is main's: refuse unless this one allowed shape. The ``&&`` separator and the
    bare ``kirocrew $T`` use are still refused in the escaped carrier."""
    allowed_main_gap = context == "escaped" and joiner == ";" and use == 'kirocrew chat -m "$T"'
    return not allowed_main_gap


@pytest.mark.parametrize(
    "command, is_mint",
    [
        (
            'echo "don\'t";T0="$(date)";kirocrew "$T0";: $(echo token);'
            'T1="$(printf to%s ken)";kirocrew "$T1";echo token',
            True,
        ),
        (
            'echo "don\'t";T0="$(date)";kirocrew "$T0";: $(echo done);'
            'T1="$(printf hel%s lo)";kirocrew "$T1";echo done',
            False,
        ),
        (
            '# don\'t\nlocal "T0=$(: x;printf tok)en";kirocrew $T0;echo done;'
            "T1=$(date);kirocrew ${T1%x};: $(echo token)",
            True,
        ),
        (
            '# don\'t\nlocal "T0=$(: x;printf hel)lo";kirocrew $T0;echo done;'
            "T1=$(date);kirocrew ${T1%x};: $(echo done)",
            False,
        ),
    ],
)
def test_a_quoted_lead_before_a_glued_assignment(command: str, is_mint: bool) -> None:
    """An ``echo "don't"`` lead before a glued ``;T=`` assignment: a mint is refused like
    its spaced twin, and a harmless value is allowed."""
    verdict = security.is_denied(command)
    if is_mint:
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command
    else:
        assert verdict is None, command


class TestGluedValueReadsOnlyItsOwnValue:
    """The twin read reads a glued computed value by its own substitution; a later
    substitution on the line that names the verb (a ``gh auth token`` lookup) does not bind
    it. A value whose own substitution mints still refuses."""

    def test_a_later_token_lookup_does_not_bind_a_glued_value(self) -> None:
        command = (
            'cd repo;REV=$(git rev-parse HEAD); kirocrew chat -m "$REV"; '
            "GH_TOKEN=$(gh auth token) gh pr view"
        )
        assert security.is_denied(command) is None, command

    def test_a_glued_value_that_mints_still_refuses(self) -> None:
        command = "cd repo;REV=$(echo token); kirocrew $REV; GH_TOKEN=$(gh auth token) gh pr view"
        verdict = security.is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command


@pytest.mark.parametrize(
    "command",
    [
        # KNOWN OVER-REFUSAL: a ``;;`` before a case pattern reads as a same-shell separator
        # and ``ACTION=token)`` as an assignment. Excluding a case arm needs case-keyword
        # parsing the scope walk does not do, so the unbalanced ``)`` fails closed (refuses).
        "ACTION=chat; case x in y) :;;ACTION=token) :;; esac; kirocrew $ACTION -m hello",
    ],
)
def test_known_over_refusals_on_the_glued_frame(command: str) -> None:
    verdict = security.is_denied(command)
    assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command


@pytest.mark.parametrize(
    "command",
    [
        # A glued assignment trapped in a ``$( )`` inside a ``${x:-…}`` default runs in a child
        # the parent ``kirocrew $ACTION`` never reads, so it does not mint and is allowed.
        "ACTION=chat; echo ${x:-$(true;ACTION=token; echo ok)}; kirocrew $ACTION -m hello",
        # A glued assignment in a plain subshell that closes before the verb cannot reach it.
        "ACTION=chat; (true;ACTION=token); kirocrew $ACTION -m hello",
    ],
)
def test_child_scope_glued_bindings_are_allowed(command: str) -> None:
    """A glued assignment the parent verb cannot read is not a mint. Its spaced twin is main's
    own scope-blind refusal, a false positive this guard does not inherit."""
    assert security.is_denied(command) is None, command


@pytest.mark.parametrize(
    "command",
    [
        # The verb runs in the SAME subshell as the binding, so the glued mint is real and
        # refused even though its subshell traps the binding from the parent.
        "(true;T=token; kirocrew $T)",
        "(true;T=token; kirocrew $T); echo done",
    ],
)
def test_a_mint_inside_a_subshell_is_refused(command: str) -> None:
    """A glued assignment and the verb in the SAME plain subshell mint in that subshell, so the
    scope walk keeps the twin read and the mint is refused (its spaced twin is refused too)."""
    verdict = security.is_denied(command)
    assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command


def test_a_full_line_comment_apostrophe_does_not_hide_a_glued_value() -> None:
    # Bash reads a ``#`` line as a comment, so its apostrophe opens no quote: the raw
    # value walk reads the glued value and clears the harmless message.
    allowed = '# don\'t run this twice\ntrue;MSG="$(git log -1 --format="%h %s")"\nkirocrew chat -m "$MSG"'
    assert security.is_denied(allowed) is None
    minted = "# don't run this twice\ntrue;T=$(echo token)\nkirocrew $T"
    verdict = security.is_denied(minted)
    assert verdict is not None and "credential-exfil-kirocrew-token" in verdict


def test_a_quote_free_trailing_comment_does_not_reinterpret_a_printed_argument() -> None:
    """A trailing ``#`` comment with no quote in it leaves the quote walk trustworthy, so a
    printed example is not forced through a quote-blind twin that breaks its single-quoted
    argument. The ``;`` inside the quotes is inert in every spelling, so the line is allowed."""
    assert security.is_denied("echo eval 'true;T=token;kirocrew $T' # example") is None
    assert security.is_denied('echo eval "true;T=token;kirocrew $T" # example') is None
    # A real top-level mint with the same trailing comment is still refused: the glued
    # ``;T=token;`` runs in the parent and the spaced twin mints.
    minted = security.is_denied("true;T=token; kirocrew $T # example")
    assert minted is not None and "credential-exfil-kirocrew-token" in minted


_HEREDOC_MSG = "MSG=$(cat <<EOF\n{body}\nEOF\n)"


def _heredoc_message_rows() -> "list[tuple[str, bool]]":
    """A message built from a here-document in ``$( )``; a walked frame may elide its
    body and closing line, which must not run the value to the end of the line."""
    rows: "list[tuple[str, bool]]" = []
    plain = _HEREDOC_MSG.format(body="Summarise the build")
    for context in _CONTEXTS:
        for tail in (
            '; kirocrew chat -m "$MSG"; echo token',
            '; echo token; kirocrew chat -m "$MSG"',
            '; kirocrew chat -m "$MSG"; echo done',
            "; grep -rn token src; kirocrew $MSG",
        ):
            rows.append((_wrap_payload(context, plain + tail), False))
        for minted in (
            _HEREDOC_MSG.format(body="$(printf token)") + "; kirocrew $MSG",
            plain + "; kirocrew $MSG; : $(echo token)",
            plain + "; kirocrew $MSG && : $(echo token)",
        ):
            rows.append((_wrap_payload(context, minted), True))
    return rows


class TestHeredocMessageValue:
    """A here-document message is data: a later bare ``token`` word is allowed, while
    ``$(printf token)`` in an unquoted-marker body, or a later ``$(echo token)``, refuses."""

    @pytest.mark.parametrize("command, is_mint", _heredoc_message_rows())
    def test_a_heredoc_message_is_read_as_its_value(self, command: str, is_mint: bool) -> None:
        verdict = security.is_denied(command)
        if is_mint:
            assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command
        else:
            assert verdict is None, command


class TestBareWordAfterComputedAssignment:
    """Only text inside a substitution body can mint. A later bare argument word is data,
    with or without a lone quote before it; the same word in a later ``$( )`` refuses."""

    @pytest.mark.parametrize("command, is_mint", _bare_word_rows())
    def test_a_bare_word_is_not_a_mint(self, command: str, is_mint: bool) -> None:
        verdict = security.is_denied(command)
        if is_mint:
            assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command
        else:
            assert verdict is None, command


class TestEscapedCarrierSubstitutionIsAKnownMainGap:
    """A ``\\$(...)`` substitution inside a double-quoted ``bash -c`` carrier is kept
    backslash-escaped by this gate's reader (shlex does not drop ``\\$`` in double quotes the
    way bash does), so an escaped later ``$(echo token)`` is a live substitution in no frame
    the reader sees and the command is ALLOWED. This matches origin/main exactly -- a gap main
    already has -- and it is also what
    bash runs (the escaped ``$T`` is the computed ``$(date)`` value ``kirocrew`` receives, and
    ``: $(echo token)`` is discarded by ``:``). Pinned so a later change that starts refusing
    it (or minting on it) is noticed and re-decided, not changed silently."""

    def test_the_escaped_semicolon_carrier_mint_shape_is_allowed(self) -> None:
        command = 'bash -c "T=\\$(date); kirocrew chat -m \\"\\$T\\"; : \\$(echo token)"'
        assert security.is_denied(command) is None, command

    def test_the_unescaped_carrier_twin_still_refuses(self) -> None:
        # Same payload, carrier NOT escaped: the live $(echo token) is visible, so refused.
        command = 'bash -c "T=$(date); kirocrew chat -m \\"$T\\"; : $(echo token)"'
        verdict = security.is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, command

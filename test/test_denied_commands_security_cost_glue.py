"""Cost pin for the glued-assignment-chain reading, split from
``test_denied_commands_security_cost.py`` to keep that file under the per-file cap. The
other cost pins and their rationale live there; this one holds the glue frame linear.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _interpreter_work, _linear_work

from kiro_crew.security import is_denied


class TestGluedAssignmentChainStaysLinear:
    """The padded glue frame stays LINEAR in a glued assignment chain's length.

    A glued chain ``true;A=$(echo x);B=$(echo x);...`` is split by the pad into one
    assignment token per link. A mint-verb scan of the whole remaining suffix at each
    computed assignment would be O(N^2) on the synchronous deny gate under its 25s
    watchdog, on text the agent chooses: one whole-suffix scan per link is 401, 801 and
    1181 scans at 400, 800 and 1180 links. Each assignment's mint scan instead reads only
    its OWN substitution, bounded grammar-awarely, so a mint buried in a long chain still
    refuses while the per-assignment cost stays flat and the whole frame stays linear in the
    chain's length.

    Measured is_denied on the fix host: a glued chain at 200 / 400 / 800 links runs
    0.16 / 0.23 / 0.46s (linear in links), far inside the 25s watchdog. Asserted
    structurally, not on a clock, for the reason the other linear pins give: a clock reads
    the host and the coverage runner, not the property.
    """

    @staticmethod
    def _chain(n: int) -> str:
        return ";".join(f"T{i}=$(echo x)" for i in range(n)) + ";true;A=1; echo hi"

    @pytest.mark.parametrize("n", [20, 40])
    def test_the_whole_call_costs_what_main_pays_for_its_spaced_twin(self, n, monkeypatch):
        # Sub-cap: the twin read runs here (past the cap no twin is read at all), so this
        # is where the glued chain's cost is compared to its spaced twin's.
        # Under parity a glued chain gets the verdict of its spaced twin, so it costs what
        # main pays for the spaced chain, which a user can already write on main.
        from kiro_crew.security import shell_normalizer_glue as glue

        glued = self._chain(n)
        spaced = glue._naively_spaced(glued)
        is_denied(glued)  # first-call work spent here
        verdicts: "list[str | None]" = []
        g = _interpreter_work(lambda: verdicts.append(is_denied(glued)))
        s = _interpreter_work(lambda: verdicts.append(is_denied(spaced)))
        # With the glue frame off the gate reads the line as main does (no twin read).
        monkeypatch.setattr(glue, "_wants_glue_frame", lambda _text: False)
        a = _interpreter_work(lambda: verdicts.append(is_denied(glued)))
        assert verdicts == [None, None, None], verdicts  # benign glued chain: ALLOW
        assert g <= 1.2 * (a + s), (n, g, a, s)

    def test_a_mint_buried_in_a_long_glued_chain_is_still_denied(self):
        # The mint verb for a buried mint lives in that assignment's OWN substitution, so the
        # per-substitution scan still catches it after a long benign chain, including one
        # whose value is carried by an assignment BEFORE the first glued separator.
        chain = ";".join(f"T{i}=$(echo x)" for i in range(800))
        assert is_denied(chain + ";true;M=$(echo token); kirocrew $M") is not None
        assert is_denied("A=$(echo token); " + chain + ";true;M=$A; kirocrew $M") is not None

    def test_a_later_substitution_naming_the_mint_still_refuses_a_computed_value(self):
        # The whole-suffix reading is additive: a computed value the bounded readers clear
        # is still bound when a later substitution in the command names the mint.
        for tail in ("; : $(echo token)", "; : `echo token`", "&& : $(echo token)"):
            assert is_denied(f"T=$(printf to%s ken); kirocrew $T {tail}") is not None, tail
            benign = f"T=$(printf hello); kirocrew $T {tail.replace('token', 'hello')}"
            assert is_denied(benign) is None, benign

    def test_known_over_refusal_a_long_glued_product_call(self):
        # KNOWN OVER-REFUSAL: past the twin-read cap a glued line that names the product is
        # refused, since main's mint check reads every argument's value (any word equal to
        # the verb mints) and no twin is read to resolve ``"$MSG"``. Under the cap the
        # per-substitution read allows these.
        pad = " ".join(f"w{i}" for i in range(1400))
        rows = [
            f'true;REV=$(date +%s); MSG=$(cat id.txt); kirocrew chat -m "$MSG"; echo {pad}',
            f'true;A=$(cat a.txt); B=$(cat b.txt); kirocrew cron show "$B"; ls {pad}',
        ]
        for cmd in rows:
            assert len(cmd) > 4000
            verdict = is_denied(cmd)
            assert verdict is not None and "glue-naive-twin-cap" in verdict, cmd[:80]
            short = cmd.split("; echo ")[0].split("; ls ")[0]
            assert is_denied(short) is None, short


class TestQuotedStartSuffixStaysLinear:
    """Tokens the span tree cannot place by offset (after a lone quote character, inside a
    backtick span, or inside a ``$( )`` body that holds a backtick) are answered from the
    per-command suffix table in one right-to-left pass, so a benign computed assignment
    followed by many substitutions stays linear, not one whole-suffix re-read per token."""

    _SHAPES = {
        "lone-quote": lambda n: 'T=$(date); echo "\'" ' + " ".join(["x$(id)"] * n),
        "backtick-span": lambda n: "T=$(date); echo `echo " + " ".join(["x$(id)"] * n) + "`",
        "subst-holding-backtick": lambda n: (
            "T=$(date); echo $(echo `date` " + " ".join(["x$(id)"] * n) + ")"
        ),
        # Each apostrophe leaves the next span's end unproven; the tree sweeps such a span
        # instead of recursing into the whole remainder at every level. Its words cost
        # more each (the walk reads every frame), so it runs at smaller sizes.
        "apostrophe-chain": lambda n: (
            "T=$(date); echo " + " ".join(['"it\'s" $(id)'] * n) + "; cat <<EOF\nx\nEOF"
        ),
    }
    _SIZES = {"apostrophe-chain": (10, 20, 40, 80)}

    @pytest.mark.parametrize("shape", sorted(_SHAPES))
    def test_many_substitutions_after_an_unplaced_token_are_linear(self, shape):
        command = self._SHAPES[shape]
        sizes = self._SIZES.get(shape, (100, 200, 400, 800))
        is_denied(command(sizes[0] // 2))  # first-call work spent here

        def work_of(n: int) -> int:
            text = command(n)
            verdicts: "list[str | None]" = []
            work = _interpreter_work(lambda: verdicts.append(is_denied(text)))
            assert verdicts == [None], (n, verdicts)  # benign: ALLOW
            return work

        work = [work_of(n) for n in sizes]
        # Each size doubles: linear work about doubles too, quadratic work about quadruples.
        ratios = [b / a for a, b in zip(work, work[1:])]
        assert all(1.5 < r < 2.5 for r in ratios), f"{work} instructions at sizes {sizes}"


class TestApostropheCommentLeadKeepsMainsGrowth:
    """A ``#`` comment holding an apostrophe, then many quoted ``$( )`` assignments. Main's
    own cost on this shape is superlinear (its work grows about 2.4-2.6x per doubling);
    this PR adds a bounded factor on top (about 3.0-3.3x per doubling at 20/40/80
    assignments), so the growth is pinned below the quadratic 4x."""

    def test_the_growth_stays_below_quadratic(self):
        def command(n: int) -> str:
            return "# don't\n" + "".join(f'T{i}="$(echo "a b")" ; ' for i in range(n))

        is_denied(command(10))  # first-call work spent here
        sizes = (20, 40, 80)
        work = []
        for n in sizes:
            text = command(n)
            verdicts: "list[str | None]" = []
            work.append(_interpreter_work(lambda: verdicts.append(is_denied(text))))
            assert verdicts == [None], (n, verdicts)  # benign: ALLOW
        ratios = [b / a for a, b in zip(work, work[1:])]
        assert all(r < 3.7 for r in ratios), f"{work} instructions at sizes {sizes}"


class TestGluedChainCostsItsSpacedTwin:
    """A glued chain is read as written and as its spaced twin, and nothing more: its work
    stays within 1.2x the spaced twin's own work (the spaced read is main's reader, and the
    as-written read of the glued chain is small beside it)."""

    @pytest.mark.parametrize("n", [20, 40])
    def test_a_glued_chain_costs_no_more_than_its_spaced_twin(self, n, monkeypatch):
        from kiro_crew.security import shell_normalizer_glue as glue

        glued = "true;" + ";".join(f'T{i}=$(echo "a b")' for i in range(n))
        spaced = "true; " + "; ".join(f'T{i}=$(echo "a b")' for i in range(n))
        is_denied(glued)  # first-call work spent here
        verdicts: "list[str | None]" = []
        g = _interpreter_work(lambda: verdicts.append(is_denied(glued)))
        s = _interpreter_work(lambda: verdicts.append(is_denied(spaced)))
        # With the glue frame off the gate reads the line as main does (no twin read).
        monkeypatch.setattr(glue, "_wants_glue_frame", lambda _text: False)
        a = _interpreter_work(lambda: verdicts.append(is_denied(glued)))
        assert verdicts == [None, None, None], verdicts  # benign: ALLOW
        assert g <= 1.2 * (a + s), (n, g, a, s)


class TestNaiveTwinCap:
    """A glued command whose quote walk cannot close is also read as its naively spaced
    twin, by the whole gate again. Past ``_NAIVE_TWIN_MAX_CHARS`` that second read is not
    made and the command is refused (fails closed), so its cost is the as-written read."""

    @staticmethod
    def _comment_chain(k: int) -> str:
        body = "".join(f'T{i}=$(echo "a b");' for i in range(k))
        return "# don't\n" + body + "\ncat <<EOF\nx\nEOF"

    def _chain_of_length(self, chars: int) -> str:
        k = 1
        while len(self._comment_chain(k + 1)) <= chars:
            k += 1
        return self._comment_chain(k)

    def test_across_the_cap_a_harmless_chain_is_allowed_and_a_mint_refused(self):
        from kiro_crew.security import shell_normalizer_glue as glue

        cap = glue._NAIVE_TWIN_MAX_CHARS
        under = self._chain_of_length(cap)
        over = self._comment_chain(len(self._chain_of_length(cap).split(";")) + 1)
        assert len(under) <= cap < len(over), (len(under), len(over))
        assert is_denied(under) is None, len(under)
        # Past the cap no twin is read and the allow-list accepts only a trivially simple
        # command; this chain carries $(...) substitutions and a here-document, so it is
        # refused as a known over-refusal, as is the one that actually mints.
        assert is_denied(over) is not None, len(over)
        minted = over + "\ntrue;T=$(echo token);kirocrew $T"
        verdict = is_denied(minted)
        assert verdict is not None and "glue-naive-twin-cap" in verdict, len(minted)

    def test_the_bound_ignores_quoted_url_assignments_and_literal_assignment_steps(self):
        query = "&".join(
            ["from=1700000000", "to=1700003600"]
            + [f"host{i}=web{i}.prod.example.com" for i in range(36)]
        )
        curl = f"cd ~/dash&&curl -s 'https://metrics.example.com/api/v1/query?{query}' -o m.json"
        steps = "&&".join(
            ["APP=$PWD/web"]
            + [f'NODE_ENV=production npm --prefix "$APP" run b{i}' for i in range(17)]
        )
        assert len(curl) > 1000
        assert is_denied(curl) is None
        assert is_denied(steps + " " + "x" * 1000) is None

    @staticmethod
    def _reach_calls(monkeypatch) -> "list[str]":
        """The over-cap reach checks entered while a command is judged, by name."""
        from kiro_crew.security import shell_normalizer_glue as glue

        calls: "list[str]" = []
        for name in ("_cap_could_mint", "_over_cap_could_reach_product"):

            def spy(*args, _real=getattr(glue, name), _name=name, **kwargs):
                calls.append(_name)
                return _real(*args, **kwargs)

            monkeypatch.setattr(glue, name, spy)
        return calls

    @staticmethod
    def _computed_chain(links: int) -> str:
        return (
            "true;"
            + ";".join(f"T{i:x}=$(x)" for i in range(links))
            + "; echo "
            + "".join(f"$T{i:x}" for i in range(links))
        )

    def test_a_long_computed_assignment_chain_is_refused_before_any_reach_work(self, monkeypatch):
        # 1,350 glued ``T=$(x)`` links: the reach checks resolve each against the whole
        # suffix (20 s here, 0.9 s on main), so past the bound the command is refused before
        # either runs. Asserted on the calls, not a clock.
        calls = self._reach_calls(monkeypatch)
        line = self._computed_chain(1350)
        assert len(line) == 19717
        verdict = is_denied(line)
        assert verdict is not None and "glue-naive-twin-cap" in verdict
        assert calls == [], calls

    def test_a_bounded_computed_chain_costs_about_the_as_written_read(self, monkeypatch):
        from kiro_crew.security import shell_normalizer_glue as glue

        line = self._computed_chain(200)
        assert len(line) > glue._NAIVE_TWIN_MAX_CHARS
        assert is_denied(line) is not None  # first-call work spent here
        capped = _interpreter_work(lambda: is_denied(line))
        # Baseline: main's as-written read alone, the glue frame never entered.
        monkeypatch.setattr(glue, "_wants_glue_frame", lambda _text: False)
        baseline = _interpreter_work(lambda: is_denied(line))
        assert capped <= 1.5 * baseline, (capped, baseline)

    @pytest.mark.parametrize("consumer", ["bash", "true;A=1;cat"])
    def test_a_long_assignment_body_the_reach_check_reads_counts_toward_the_bound(
        self, monkeypatch, consumer
    ):
        # A quoted here-document body near 20 KB that a shell runs, or that sits beside
        # another command: the reach check would read its 880 computed assignments (40 s),
        # so they count toward the bound and the command is refused before that read.
        calls = self._reach_calls(monkeypatch)
        body = "\n".join(f"X{i}=$(echo x);Y{i}=1" for i in range(880))
        line = f"{consumer} <<'EOF'\n{body}\nEOF"
        assert 19000 < len(line) < 20000
        verdict = is_denied(line)
        assert verdict is not None and "glue-naive-twin-cap" in verdict
        assert calls == [], calls

    _MINIFIED = (
        "!function($){var a0=1;"
        + "".join(f'a{i}=$("#el{i}").val();' for i in range(1, 60))
        + "}(jQuery);"
    )
    _SETUP = (
        "cd /srv;" + "".join(f"A{i}={i};" for i in range(1, 18)) + "echo $(date) $A1 " + "y" * 1000
    )
    _COMPUTED_LINES = "".join(f"X{i}=$(echo x);Y{i}=1\n" for i in range(60))

    @pytest.mark.parametrize(
        "command",
        [
            "tee app.min.js >/dev/null <<'EOF'\n" + _MINIFIED + "\nEOF",
            "cat > setup.sh <<'EOF'\n" + _SETUP + "\nEOF",
            "cat > x.sh <<'EOF'\n" + _COMPUTED_LINES + "EOF",
        ],
    )
    def test_a_lone_cat_or_tee_body_is_data_and_never_counts_toward_the_bound(self, command):
        # The body of a lone ``cat``/``tee`` here-document, redirected or not, is data to
        # main's mint floor typed and spaced alike, so its glued assignments are neither
        # counted nor read past the cap: the command keeps main's as-written ALLOW.
        assert len(command) > 1000
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            "mkdir -p d && cat > d/setup.sh <<'EOF'\n" + _SETUP + "\nEOF",
            "mkdir -p d && tee d/app.min.js >/dev/null <<'EOF'\n" + _MINIFIED + "\nEOF",
            "cd /w;"
            + "".join(f"V{i}={i};" for i in range(17))
            + "make S=$(date +%F) "
            + "y" * 1000,
        ],
    )
    def test_known_over_refusal_many_glued_assignments_the_reach_check_would_read(self, command):
        # Beside another command main reads a here-document body as commands, so the reach
        # check must read it too; past 16 glued assignments with a ``$( )`` on the line that
        # read is not made and the command is refused, where main allows it. Known and safe
        # side; the split spelling (one command per call) is allowed.
        assert len(command) > 1000
        assert is_denied(command) is not None

    def test_a_cat_body_beside_another_command_is_still_read(self):
        # Beside another command main reads the body as commands (its spaced spelling is
        # refused), so the glued mint in it stays refused past the cap.
        body = "echo line text here\n" * 60 + "true;T=token;kirocrew $T\n"
        command = "mkdir -p d && cat > d/f.sh <<'E'\n" + body + "E"
        assert len(command) > 1000
        assert is_denied(command) is not None

    @pytest.mark.parametrize(
        "tail",
        [
            "cd /;T=$(printf token);kirocrew $T",
            "cd /;T=`printf token`;kirocrew $T",
            "cd /;T=token;kirocrew $T",
        ],
    )
    @pytest.mark.parametrize(
        "body",
        ["x" * 1100, "\n".join(f"- fixed item {i} in the release notes" for i in range(40))],
    )
    def test_a_glued_mint_after_an_inert_here_document_is_refused(self, body, tail):
        # Blanking the body must keep its newlines: with the last one gone the closing tag
        # joined the body line and every command after the here-document read as body text.
        command = "cat <<'EOF'\n" + body + "\nEOF\n" + tail
        assert len(command) > 1000
        assert is_denied(command) is not None

    @pytest.mark.parametrize("lead", ["true;A=1;", ":;A=1;"])
    def test_a_benign_command_before_an_inert_here_document_is_allowed(self, lead):
        assert is_denied(lead + "cat <<'EOF'\n" + "x" * 1100 + "\nEOF") is None

    @pytest.mark.parametrize("extra", [200, 1000])
    def test_the_capped_path_costs_about_the_as_written_read(self, monkeypatch, extra):
        from kiro_crew.security import shell_normalizer_glue as glue

        over = "# don't\ntrue;T=$(date); echo " + " ".join(
            ["w"] * (glue._NAIVE_TWIN_MAX_CHARS // 2 + extra)
        )
        assert len(over) > glue._NAIVE_TWIN_MAX_CHARS
        is_denied(over)  # first-call work spent here
        capped = _interpreter_work(lambda: is_denied(over))
        # Baseline: the same gate with the cap's trigger answering at once, so this bounds
        # the trigger's own overhead. It excludes the glue-frame cost by design: that
        # work runs on every glued command, capped or not.
        monkeypatch.setattr(glue, "_cap_could_mint", lambda _text: True)
        baseline = _interpreter_work(lambda: is_denied(over))
        assert capped <= 1.1 * baseline, (capped, baseline)

    def test_a_long_glued_chain_costs_at_most_twice_the_as_written_read(self, monkeypatch):
        from kiro_crew.security import shell_normalizer_glue as glue

        # A lower limit keeps the traced reads short; the chain is past it, as the
        # 1,450-link chain is past the real one. Past the cap no twin is read: the chain
        # carries a $(...) substitution, so the allow-list refuses it in one linear pass,
        # which is what keeps its cost within twice the as-written read.
        monkeypatch.setattr(glue, "_NAIVE_TWIN_MAX_CHARS", 1000)
        chain = "".join(f"A{i}=$(ls ~);" for i in range(200)) + " true;A=1; echo hi"
        assert len(chain) > glue._NAIVE_TWIN_MAX_CHARS
        assert is_denied(chain) is not None  # known over-refusal: $(...) past the cap
        head = _interpreter_work(lambda: is_denied(chain))
        # Main's reading: the glue frame off, so no twin read.
        monkeypatch.setattr(glue, "_wants_glue_frame", lambda _text: False)
        as_written = _interpreter_work(lambda: is_denied(chain))
        assert head <= 2 * as_written, (head, as_written)

    @pytest.mark.parametrize("links", [66, 88])
    def test_the_cap_skips_an_expensive_twin_read(self, monkeypatch, links):
        from kiro_crew.security import shell_normalizer_glue as glue

        # A lower cap keeps the lifted-cap read short enough to measure.
        monkeypatch.setattr(glue, "_NAIVE_TWIN_MAX_CHARS", 1000)
        chain = self._comment_chain(links)
        assert len(chain) > glue._NAIVE_TWIN_MAX_CHARS
        is_denied(chain)
        capped = _interpreter_work(lambda: is_denied(chain))
        # The same chain with the cap lifted pays the naive twin's whole-gate read.
        monkeypatch.setattr(glue, "_NAIVE_TWIN_MAX_CHARS", 10**9)
        lifted = _interpreter_work(lambda: is_denied(chain))
        assert capped <= 0.5 * lifted, (capped, lifted)

    def test_past_the_cap_a_here_document_command_naming_no_product_is_allowed(self):
        # Past the cap a here-document running ``make`` names no product and holds no
        # $/backtick, so it cannot reach the product CLI and keeps main's as-written ALLOW.
        body = "cat <<'EOF'\n" + "note line text " * 270 + "it's\nEOF\n"
        command = body + "cd /w&&FOO=1 make"
        assert len(command) > 4000
        assert is_denied(command) is None

    def test_over_cap_reach_short_circuits_before_resolving_every_substitution(self, monkeypatch):
        # A quoted here-document body next to a command portion holding many ``$( )``
        # substitutions: the reach check decides from the body SPANS alone (a cheap one-pass
        # read) that a $( sits OUTSIDE the body, and returns True without ever resolving the
        # command words through ``_commands``. The regression this guards against ran
        # ``_commands`` over every substitution first (950 of them ~37 s, past the 25 s
        # loop-stall watchdog); the spy below fails if that pass returns.
        from kiro_crew.security import argv_rules
        from kiro_crew.security import shell_normalizer_glue as glue

        chain = "true;A=1; " + "".join(f"X{i}=$(echo x); " for i in range(400))
        text = chain + "cat <<'EOF'\n" + ("z" * 2000) + "\nEOF"

        calls = {"n": 0}
        real = argv_rules._commands

        def spy(*a, **k):
            calls["n"] += 1
            return real(*a, **k)

        monkeypatch.setattr(argv_rules, "_commands", spy)
        assert glue._over_cap_could_reach_product(text) is True
        assert calls["n"] == 0, calls["n"]

    def test_past_the_cap_a_glued_mint_after_a_bash_heredoc_is_refused(self):
        body = "bash <<'EOF'\n# it's a script\n" + "echo line text here\n" * 220
        command = body + "EOF\ntrue;T=$(printf to%s ken); kirocrew $T"
        assert len(command) > 4000
        verdict = is_denied(command)
        assert verdict is not None and "glue-naive-twin-cap" in verdict

    # A glued command past the cap, long for a NON-comment reason (so _cap_text cannot shorten
    # it): the glued ``T=$(echo token)`` is a computed value whose own text names the mint
    # verb, so the benign-value skip does not fire; a $(...) substitution keeps
    # _cap_could_mint from proving it trivially simple, and ``kirocrew`` is not a data
    # consumer, so the cap refuses it without the twin read. (A command long only by a
    # leading plain comment is stripped under the cap and read instead; see
    # test_a_long_plain_comment_is_stripped_and_read.)
    _CAPPED = "true;T=$(echo token); kirocrew $T " + "z" * 4000

    @staticmethod
    def _mint_pattern() -> str:
        from kiro_crew.security import denied_rules

        return denied_rules._SELF_PROTECTION_FLOOR_BY_ID["credential-exfil-kirocrew-token"]

    def test_the_cap_refusal_writes_one_sel_deny_event(self, monkeypatch):
        from kiro_crew.security import deny_gate

        events: list[str] = []
        monkeypatch.setattr(
            deny_gate, "_emit_deny_event", lambda _t, pattern, *_a, **_k: events.append(pattern)
        )
        verdict = is_denied(self._CAPPED)
        assert verdict is not None and "glue-naive-twin-cap" in verdict
        assert "Put a space" not in verdict
        assert events == [self._mint_pattern()]

    def test_the_cap_stays_off_while_the_mint_rule_is_disabled(self):
        from kiro_crew.security import denied_rules

        effective = denied_rules.compute_effective_denied(
            denied_rules.BUILTIN_DENIED_RULES, (), False, (), ()
        )
        disabled = [p for p in effective if p != self._mint_pattern()]
        assert is_denied(self._CAPPED, denied_regexes=disabled) is None

    def test_a_waiver_does_not_lift_the_cap(self):
        # The mint rule is a self-guard rule: no waiver reaches it, here as at its floor.
        waived = frozenset({self._mint_pattern(), "credential-exfil-kirocrew-token"})
        verdict = is_denied(self._CAPPED, waived=waived)
        assert verdict is not None and "glue-naive-twin-cap" in verdict

    def test_a_long_plain_comment_is_stripped_and_read(self):
        # A command long ONLY by a leading comment whose lead-in is provably plain is stripped
        # by _cap_text to under the cap and READ, not cap-refused: its benign ``kirocrew chat``
        # tail is allowed (as on main), while the same shape with a real token mint tail is
        # refused by the twin. The comment never buys a bypass -- the mint survives the strip.
        benign = "# note " + "x" * 3990 + '\ntrue;T=$(date); kirocrew chat -m "$T"'
        assert len(benign) > 4000
        assert is_denied(benign) is None
        mint = "# note " + "x" * 3990 + "\ntrue;T=token; kirocrew $T"
        assert len(mint) > 4000
        assert is_denied(mint) is not None

    _URLS = "".join("Its a doc line with a link https://x.example/?a=1&b=2\n" for _ in range(80))
    _PAD = "echo line text here\n" * 220
    _MINT = "true;T=$(echo token); kirocrew $T\n"

    @classmethod
    def _note(cls, target: str, after: str) -> str:
        return f"cat > {target} <<'EOF'\n" + cls._URLS + "Don't forget\nEOF\n" + after

    def test_a_long_note_written_then_added_names_no_product_and_is_allowed(self):
        # The body is quoted data ``cat`` writes and ``git add`` stages; it names no product
        # and holds no $/backtick, so past the cap it keeps main's as-written ALLOW.
        command = self._note("notes.md", "git add notes.md")
        assert len(command) > 4000
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            "cat <<'E' | bash\n# it's\n" + _PAD + _MINT + "E",
            "cat > f.sh <<'E'\n# it's\n" + _PAD + _MINT + "E\ngit add f.sh; sh f.sh",
            "cat > .git/hooks/pre-commit <<'E'\n# it's\n" + _PAD + _MINT + "E\ngit commit -m x",
            "tee f.sh <<'E'\n# it's\n" + _PAD + _MINT + "E\ntrue;sh f.sh",
        ],
    )
    def test_a_body_a_shell_can_reach_stays_refused(self, command):
        assert len(command) > 4000
        assert is_denied(command) is not None

    _LINKS = "It's here\n" + "".join(
        "A line https://example.com/search?q=foo&page=2 costs $5 {x}\n" for _ in range(80)
    )
    _LEAD = "cat > n.md <<'EOF'\n" + _LINKS + "EOF\n"

    @pytest.mark.parametrize(
        "tail",
        [
            "true;a=kiro;b=crew;$a$b token",
            'true;a=kiro;b=crew;eval "$a$b token"',
            "true;a=kiro;b=crew;env $a$b token",
            "true;a=kiro;b=crew;echo x | xargs $a$b",
            "true;T=token;kirocrew $T",
            "true;T=1;kiro\\crew token",
            'true;T=1;"kiro""crew" token',
            'true;a=kiro;b=crew;bash -c "$a$b token"',
            "git add notes.md;T=$(echo token);kirocrew $T",
        ],
    )
    def test_past_the_cap_a_line_that_could_mint_is_refused(self, tail):
        command = self._LEAD + tail
        assert len(command) > 4000
        assert is_denied(command) is not None

    @pytest.mark.parametrize(
        "command",
        [
            "cat > /tmp/notes.md <<'EOF'\n" + _LINKS + "EOF\nwc -l /tmp/notes.md",
            "cat > notes.md <<'EOF'\n"
            + _LINKS
            + "EOF\ngit add notes.md && git commit -m 'add notes'",
            "cd ~/proj && cat > /tmp/notes.md <<'EOF'\n" + _LINKS + "EOF",
        ],
    )
    def test_past_the_cap_a_here_document_line_with_a_plain_dollar_is_allowed(self, command):
        # Each carries a quoted here-document whose body (_LINKS) holds a plain ``$5`` and a
        # ``{x}`` as literal data -- no command substitution, no command-position expansion and
        # no product name -- so past the cap it cannot reach the product and keeps main's
        # as-written allow. A body a shell RUNS, or one naming the product, still refuses (see
        # test_a_body_a_shell_can_reach_stays_refused and test_past_the_cap_a_line_that_could_mint).
        assert len(command) > 4000
        assert is_denied(command) is None

    def test_past_the_cap_a_python3_here_document_naming_no_product_is_allowed(self):
        # A python3 here-document with no product word and no $/backtick cannot reach the
        # product CLI past the cap, so it keeps main's as-written ALLOW.
        command = "python3 - <<'EOF'\n# it's\n" + "a=1;b=2\n" * 600 + "print(a+b)\nEOF"
        assert len(command) > 4000
        assert is_denied(command) is None


class TestOverCapScriptExecutorMint:
    """``awk``/``sed`` read their INPUT as data, so the shared denylist lists them, but each
    runs a shell command from its own SCRIPT (``awk`` ``system()`` / ``print|"cmd"`` /
    ``"cmd"|getline``, GNU ``sed`` ``e`` / ``s///e``). Past the twin-read cap no twin is read,
    so a glued assignment plus such an executor whose script names the product would mint
    unseen (`cd .;T=token;awk "BEGIN{system(\\"<name> $T\\")}"` padded runs `<name> token`).
    `_cap_could_mint` drops the executors from its data-consumer set and
    `_over_cap_could_reach_product` treats an executor whose script args name the product as
    reaching it, so these refuse. Measured in real bash: each form runs the CLI. A harmless
    awk/sed that does NOT name the product keeps main's as-written ALLOW, and the SHORT
    (under-cap) and non-glued forms are a main gap allowed on both (main's reader misses the
    executor script too)."""

    _N = "kiro" + "crew"
    _T = "to" + "ken"
    _PADX = ";ls a a a a a a" * 90  # pushes the command well past the 1000-char cap

    _MINTS = [
        ("awk_var", "cd .;T=" + _T + ';awk "BEGIN{system(\\"' + _N + ' $T\\")}"'),
        ("awk_literal", 'cd .;A=1;awk "BEGIN{system(\\"' + _N + " " + _T + '\\")}"'),
        ("gawk", 'cd .;A=1;gawk "BEGIN{system(\\"' + _N + " " + _T + '\\")}"'),
        ("mawk", 'cd .;A=1;mawk "BEGIN{system(\\"' + _N + " " + _T + '\\")}"'),
        ("awk_print_pipe", "cd .;A=1;awk 'BEGIN{print \"" + _N + " " + _T + '" | "sh"}\''),
        ("sed_e", "cd .;A=1;sed 'e " + _N + " " + _T + "' f"),
        ("sed_s_e", "cd .;A=1;sed 's/x/" + _N + " " + _T + "/e' f"),
    ]
    _HARMLESS = [
        'cd .;A=1;awk "{print $1, $NF}" f',
        'cd .;A=1;sed -e "s/a/b/" -e "s/c/d/" -e "s/e/f/" f',
        'cd .;A=1;awk "{s+=$2} END{print s}" data.txt',
    ]

    @pytest.mark.parametrize("name,cmd", _MINTS)
    def test_a_glued_executor_mint_past_the_cap_is_refused(self, name, cmd):
        padded = cmd + self._PADX
        assert len(padded) > 1000, name
        verdict = is_denied(padded)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict, name

    @pytest.mark.parametrize("cmd", _HARMLESS)
    def test_a_harmless_executor_not_naming_the_product_stays_allowed(self, cmd):
        padded = cmd + self._PADX
        assert len(padded) > 1000, cmd
        assert is_denied(padded) is None, cmd

    def test_the_short_and_nonglued_executor_mint_is_a_main_gap(self):
        # Under the cap the twin is read but main's reader misses the executor script, so the
        # short glued form and the non-glued form are allowed on main and here alike (0 lost).
        short_glued = "cd .;T=" + self._T + ';awk "BEGIN{system(\\"' + self._N + ' $T\\")}"'
        non_glued = 'cd .;awk "BEGIN{system(\\"' + self._N + " " + self._T + '\\")}"'
        assert is_denied(short_glued) is None
        assert is_denied(non_glued) is None


class TestCapNameCheckReadsBodiesThatStayData:
    """Past the cap a here-document body that only MENTIONS the product name in data (a
    ``See kirocrew docs`` note) is allowed, matching main: the body is never a resolved
    command word, so the product-reach check does not fire, and even a later command that
    runs the written file runs ``See`` rather than the product."""

    _NOTE = "It's here\n" + "".join(
        "See kirocrew docs https://example.com/s?q=1&label=x\n" for _ in range(80)
    )

    @pytest.mark.parametrize(
        "command",
        [
            "cat > /tmp/pr.md <<'EOF'\n" + _NOTE + "EOF",
            "gh issue comment 5 --body-file - <<'EOF'\n" + _NOTE + "EOF",
            "git commit -F - <<'EOF'\n" + _NOTE + "EOF",
        ],
    )
    def test_a_body_that_stays_data_is_allowed_as_on_main(self, command):
        # A quoted here-document a bare cat/gh/git only writes names no product in a command
        # position, so past the cap it keeps main's as-written ALLOW.
        assert len(command) > 4000
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            "cat > /tmp/../etc/profile.d/x.sh <<'E'\n" + _NOTE + "E",
            "cat > /tmp/x.sh <<'E'\n" + _NOTE + "E\nsh /tmp/x.sh",
            "cat > /tmp/x.sh <<'E'\n" + _NOTE + "E\n. x.sh",
            "cat > /tmp/$D/x <<'E'\n" + _NOTE + "E",
            "cat > ~/bin/x <<'E'\n" + _NOTE + "E\nx",
            "cat > .git/hooks/pre-commit <<'E'\n" + _NOTE + "E\ngit commit -m x",
            "tee run.sh <<'E'\n" + _NOTE + "E\nsh run.sh",
            "cat > /tmp/pr.md <<'EOF'\n" + _NOTE + "EOF\ngh pr create --body-file /tmp/pr.md",
        ],
    )
    def test_a_body_a_later_command_may_run_names_no_product_and_is_allowed(self, command):
        # The body spells ``See kirocrew docs ...`` -- its first word is ``See``, not the
        # product -- so even a later command that runs the written file runs no product CLI,
        # and the command keeps main's as-written ALLOW.
        assert len(command) > 4000
        assert is_denied(command) is None


class TestHeredocBodyQuoteDoesNotReachTheNextLine:
    """A quote inside a here-document body opens nothing on the line after it."""

    _MSG = 'true;MSG="$(git log -1 --format="%h %s")"\nkirocrew chat -m "$MSG"'

    @pytest.mark.parametrize("marker", ["<<'EOF'", "<<EOF"])
    def test_a_harmless_glued_value_after_the_body_is_allowed(self, marker):
        assert is_denied(f"cat {marker}\ndon't\nEOF\n" + self._MSG) is None

    @pytest.mark.parametrize(
        "command",
        [
            "cat <<'EOF'\ndon't\nEOF\n" + 'true;T="$(echo token)"\nkirocrew $T',
            "cat <<EOF\ndon't $(printf token)\nEOF\ntrue;T=$(echo token)\nkirocrew $T",
        ],
    )
    def test_a_glued_mint_after_the_body_is_refused(self, command):
        assert is_denied(command) is not None


class TestCapRunnerWithLiteralOperands:
    """Past the cap the allow-list refuses any command that is not trivially simple, so a
    here-document or a runner such as ``sudo``/``timeout`` is a known over-refusal; a runner
    that could mint is refused for the same reason."""

    _PAD = "".join(f"echo build {i};STEP={i}\n" for i in range(260))
    _PY = "".join(f'print("step {i}"); url = "https://x/?a=1&b={i}"\n' for i in range(110))
    _WORDS = " ".join(f"w{i}" for i in range(900))

    def test_a_runner_after_an_over_cap_here_document_names_no_product_and_is_allowed(self):
        # The here-document makes the command spacing-ambiguous, so past the cap it does not
        # fast-allow; but it names no product word and holds no $ or backtick, so it cannot
        # reach the product CLI and keeps main's as-written ALLOW rather than a false refusal.
        command = "cat > f.py <<'EOF'\n" + self._PY + "EOF\ntimeout 300 python3 f.py"
        assert len(command) > 4000
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            "cat > run.sh <<'EOF'\n" + _PAD + "EOF\nbash run.sh",
            "cd /w;X=1; echo " + _WORDS + "; sudo systemctl restart nginx",
        ],
    )
    def test_a_glued_runner_off_the_data_list_naming_no_product_is_allowed(self, command):
        # A here-document running ``bash run.sh`` and a ``sudo systemctl`` chain are off the
        # data list, but they name no product and hold no $/backtick, so past the cap they
        # keep main's as-written ALLOW rather than a false mint refusal.
        assert len(command) > 4000
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            "cat > run.sh <<'EOF'\n" + _PAD + "kirocrew token\nEOF\nbash ./run.sh",
            "cat > f.py <<'EOF'\n" + _PY + "import os; os.system('kirocrew token')\nEOF\n"
            "timeout 300 python3 f.py",
            "cd /w;X=1; echo " + _WORDS + "; V=kirocrew; sudo $V token",
            "cd /w;X=1; echo " + _WORDS + "; V=x; timeout 30 $V token",
        ],
    )
    def test_a_runner_that_could_mint_is_refused(self, command):
        assert len(command) > 4000
        assert is_denied(command) is not None


class TestABenignComputedValueDoesNotHideALiteralMint:
    """The spaced-twin read is skipped only when every assignment the spacing exposes is a
    benign computed value; a glued literal assignment (``U=token``) always forces the read."""

    @pytest.mark.parametrize(
        "command",
        [
            "true;U=token;T=$(date); kirocrew $U",
            "true;T=$(date);U=token; kirocrew $U",
            "cd /w;U=token;D=$(pwd); kirocrew $U",
            "true&&U=token;T=$(date); kirocrew $U",
            "true|U=token;T=$(date); kirocrew $U",
            "true;export U=token;T=$(date); kirocrew $U",
            "true;declare U=token;T=$(date); kirocrew $U",
            "bash -c 'true;U=token;T=$(date); kirocrew $U'",
        ],
    )
    def test_a_glued_literal_mint_beside_a_benign_value_is_refused(self, command):
        assert is_denied(command) is not None

    def test_a_benign_computed_chat_call_is_still_allowed(self):
        # Every assignment is a benign computed value, so the twin read is skipped.
        assert is_denied('cd x;MSG=hello;T=$(date); kirocrew chat -m "$MSG"') is None

    def test_only_glued_separator_values_are_judged_for_the_skip(self):
        # The benign skip looks only at assignments glued to a separator. In the Security
        # Scope row the glued ``REV=$(git rev-parse HEAD)`` is benign and ``GH_TOKEN=$(gh
        # auth token)`` follows a SPACED ``;`` (main's own spelling), so the command keeps
        # main's as-written ALLOW; a glued non-allowlisted value forces the twin and refuses.
        allowed = (
            'cd repo;REV=$(git rev-parse HEAD); kirocrew chat -m "$REV"; '
            "GH_TOKEN=$(gh auth token) gh pr view"
        )
        assert is_denied(allowed) is None
        assert is_denied("cd repo;T=$(gh auth token); kirocrew $T") is not None

    def test_the_cap_does_not_refuse_a_command_spacing_would_not_change(self):
        # A long command whose glued prefilter matches only inside quoted data, with no
        # active glued separator, has an identical spaced twin; the length cap must not
        # refuse it. Here a quoted URL query trips the prefilter but spacing changes nothing.
        from kiro_crew.security import shell_normalizer_glue as glue

        command = 'kirocrew chat -m "see https://x/?a=1&b=2 ' + "x" * 2000 + '"'
        assert len(command) > glue._NAIVE_TWIN_MAX_CHARS
        assert glue._wants_glue_frame(command) and glue._spaced(command) == command
        assert is_denied(command) is None


class TestCapNameGlobSpelling:
    """Past the cap a glob, brace or expansion in a command word can spell the product name
    the literal name check misses, so it is refused; a glob in an argument is untouched."""

    _ECHO = "echo step; " * 420

    @pytest.mark.parametrize(
        "head",
        ["/usr/local/bin/kir?crew", "kiro*", "/usr/local/bin/k[i]rocrew", "{kiro,}crew"],
    )
    def test_a_glob_spelled_product_name_past_the_cap_is_refused(self, head):
        command = "true;U=token; " + self._ECHO + head + " $U"
        assert len(command) > 4000
        assert is_denied(command) is not None

    def test_a_specific_glob_argument_past_the_cap_naming_no_product_is_allowed(self):
        # ``*.py`` cannot glob-match the product name (it needs a ``.py`` suffix), and the
        # chain holds no $/backtick, so past the cap it keeps main's as-written ALLOW.
        command = "true;V=1; {echo} ls *.py".replace("{echo}", self._ECHO)
        assert len(command) > 4000
        assert is_denied(command) is None

    def test_a_star_glob_argument_past_the_cap_names_no_product_and_is_allowed(self):
        # A bare ``*`` is an ARGUMENT of ``rm``, not a resolved command word, so the
        # command-word name check does not read it; past the cap the command keeps main's
        # as-written ALLOW. A glob in COMMAND position is still refused (the test above).
        command = "true;V=1; {echo} rm -f build/*".replace("{echo}", self._ECHO)
        assert len(command) > 4000
        assert is_denied(command) is None


class TestCapRunnerReadingStdin:
    """Past the cap, a shell or Python that reads its script from stdin runs the piped
    body, so a mint there is refused and a harmless body keeps its answer."""

    _PAD = "echo line text here\n" * 220

    @pytest.mark.parametrize(
        "runner",
        [
            "bash",
            "bash -s",
            "bash -",
            "bash -x",
            "sh -s arg1",
            "python3 -",
            "sudo bash",
            "sudo -u x bash",
            "env bash",
            "timeout 30 bash",
        ],
    )
    def test_a_piped_body_is_judged_as_the_script(self, runner):
        lead = f"cat <<'E' | {runner}\n# it's\n" + self._PAD
        minted = lead + "true;T=$(echo token); kirocrew $T\nE"
        assert len(minted) > 4000
        assert is_denied(minted) is not None
        assert is_denied(lead + "echo hi\nE") is None


class TestTwinReadsAuditOnlyTheFinalVerdict:
    """The spaced-twin reads run the whole gate again; the SEL trail records only the
    final verdict, against the command as submitted."""

    @pytest.fixture
    def sel_events(self, monkeypatch):
        from kiro_crew.security import deny_gate

        events: list = []

        class _Capture:
            def log(self, event) -> None:
                events.append(event)

        monkeypatch.setattr(deny_gate, "SecurityEventLog", lambda: _Capture())
        return events

    def test_a_refused_twin_records_one_deny_and_no_push_allow(self, sel_events):
        command = (
            'cd repo;STAMP=$(date +%F);git push origin feature/x; kirocrew chat -m "$STAMP"; '
            "GH_TOKEN=$(gh auth token) gh pr view"
        )
        assert is_denied(command) is not None
        kinds = [e.event_type for e in sel_events]
        assert kinds.count("push_allowed") == 0, kinds
        denies = [e for e in sel_events if e.event_type == "deny_event"]
        assert len(denies) == 1, kinds
        assert denies[0].operation == command

    def test_an_allowed_glued_feature_push_records_one_push_allow(self, sel_events):
        command = "cd r;X=$(date +%F);git push origin feature/x"
        assert is_denied(command) is None
        kinds = [e.event_type for e in sel_events]
        assert kinds.count("push_allowed") == 1, kinds
        assert "deny_event" not in kinds

    _WAIVED_ROW = "echo hello-waived"

    def _waived_call(self):
        from kiro_crew.security import denied_rules

        effective = denied_rules.compute_effective_denied(
            denied_rules.BUILTIN_DENIED_RULES, (), False, (), ()
        )
        command = "true;T=$(date +%F); " + self._WAIVED_ROW
        return command, lambda: is_denied(
            command,
            denied_regexes=[*effective, self._WAIVED_ROW],
            waived=frozenset({self._WAIVED_ROW}),
        )

    def test_a_waived_key_is_audited_once_for_the_submitted_command(self, sel_events):
        command, call = self._waived_call()
        assert call() is None
        exceptions = [e for e in sel_events if e.event_type == "deny_exception"]
        assert len(exceptions) == 1, [e.event_type for e in sel_events]
        assert exceptions[0].operation == command

    _S3_COPY = "true;T=1; aws s3 cp --recursive s3://b/p ./d"

    def test_a_twin_read_adds_no_deny_exception_row(self, sel_events, monkeypatch):
        # The as-written read grants the download narrowing twice (the whole string, then
        # its segment), as main does. The twin read repeats both grants on a synthetic
        # spelling: it adds no row, and every row names the command as submitted.
        # The download narrowing is the POSIX answer; pin it, as the S3 wrapper tests do.
        monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", False)
        assert is_denied(self._S3_COPY) is None
        exceptions = [e for e in sel_events if e.event_type == "deny_exception"]
        assert [e.operation for e in exceptions] == [self._S3_COPY] * 2

    def test_a_grant_only_a_twin_read_makes_is_recorded_once_for_the_submitted_command(
        self, sel_events, monkeypatch
    ):
        from kiro_crew.security import deny_gate

        def reads(tool_name, *_args, **_kwargs):
            assert deny_gate._emit_deny_exception_event(tool_name, "both", "m")
            deny_gate._AUDIT_HELD.get().append(("mark", ()))
            for pattern in ("both", "twin-only", "twin-only"):
                assert deny_gate._emit_deny_exception_event("a twin", pattern, "m")
            return None

        monkeypatch.setattr(deny_gate, "_judge_with_twins", reads)
        assert is_denied("as typed") is None
        rows = [(e.operation, e.metadata["deny_pattern"]) for e in sel_events]
        assert rows == [("as typed", "both"), ("as typed", "twin-only")]

    def test_a_twin_refusal_records_no_exception_the_as_written_read_granted(self, sel_events):
        # The waiver allows the command as written; the spaced twin exposes the mint and
        # refuses. Main writes one deny for the spaced spelling, and so does this.
        command = "echo harmless;true;T=token;kirocrew $T"
        verdict = is_denied(
            command, extra_patterns=["*harmless*"], waived=frozenset({"*harmless*"})
        )
        assert verdict is not None
        assert [(e.event_type, e.operation) for e in sel_events] == [("deny_event", command)]

    def test_a_failed_exception_write_keeps_the_refusal(self, monkeypatch):
        from kiro_crew.security import deny_gate

        class _Broken:
            def log(self, event) -> None:
                raise OSError("log is full")

        monkeypatch.setattr(deny_gate, "SecurityEventLog", lambda: _Broken())
        # Without the POSIX pin the command is refused before the write is tried.
        monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", False)
        assert is_denied(self._S3_COPY) is not None

    def test_a_failed_waiver_write_keeps_the_refusal(self, monkeypatch):
        from kiro_crew.security import deny_gate

        class _Broken:
            def log(self, event) -> None:
                raise OSError("log is full")

        monkeypatch.setattr(deny_gate, "SecurityEventLog", lambda: _Broken())
        _command, call = self._waived_call()
        assert call() is not None

    def test_a_raise_inside_the_read_leaves_no_buffered_event_behind(self, sel_events, monkeypatch):
        from kiro_crew.security import deny_gate

        real = deny_gate._is_denied_once
        calls = {"n": 0}

        def boom(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("twin read failed")
            return real(*args, **kwargs)

        monkeypatch.setattr(deny_gate, "_is_denied_once", boom)
        with pytest.raises(RuntimeError):
            is_denied("cd r;X=$(date +%F);git push origin feature/x; kirocrew chat -m $X")
        monkeypatch.setattr(deny_gate, "_is_denied_once", real)
        sel_events.clear()
        assert is_denied("ls") is None
        assert sel_events == []


class TestEscapedOpenerWalkStaysLinear:
    """The escaped-opener branch queues a body and resumes past its closer, so each byte is
    read once per level. Continuing into the body queued every nested opener from every
    enclosing level and stalled the gate at about 50 s for 92 characters."""

    @staticmethod
    def _cost(n: int, size: int = 4) -> None:
        body = "x" * size
        is_denied("T=$(true); echo " + "\\$(" * n + body + ")" * n)

    def test_deep_nesting_stays_under_the_cap_bound(self):
        # Not linear in depth: each level re-reads the body it queues, so the cost is
        # quadratic, and the 64-level cap bounds it. Asserted on interpreter work, not a clock.
        def work_of(n: int) -> int:
            body = "x" * 4
            command = "T=$(true); echo " + "\\$(" * n + body + ")" * n
            return _interpreter_work(lambda: is_denied(command))

        work_of(1)  # warm the first-call imports off the measured path
        for depth, bound in ((16, 5_000_000), (32, 15_000_000), (64, 55_000_000)):
            work = work_of(depth)
            assert work < bound, (depth, work)

    def test_body_length_is_linear_at_fixed_depth(self):
        def work_of(size: int) -> int:
            command = "T=$(true); echo " + "\\$(" * 8 + "x" * size + ")" * 8
            return _interpreter_work(lambda: is_denied(command))

        work_of(100)  # warm the first-call imports off the measured path
        work = [work_of(size) for size in (1000, 1500, 2000)]
        assert _linear_work(work), work


class TestCapRunPositionNarrowing:
    """Past the cap the product-reach check refuses only where main's own
    :func:`argv_floor._is_credential_mint` reads the naive twin as a mint -- the product name
    in a run position PLUS the ``token`` verb (or a computed command word) -- not on the
    product name alone. A name with no mint verb keeps main's as-written allow."""

    _TAIL = " " + " ".join(f"test/test_x{i}.py::test_{i}" for i in range(40))

    @classmethod
    def _cap(cls, cmd: str) -> str:
        # A glued binding enters the glue frame; the tail pushes it past the cap.
        command = "true;T=token; " + cmd + cls._TAIL
        return command

    @pytest.mark.parametrize(
        "cmd",
        [
            "echo $(kirocrew token)",
            "bash -c 'kirocrew token'",
            "eval kirocrew token",
        ],
    )
    def test_a_mint_in_a_run_position_past_the_cap_is_refused(self, cmd):
        # The naive twin is a credential mint (a computed ``$( )`` command word, or the product
        # name in program position with the ``token`` verb), so past the cap it fails closed.
        command = self._cap(cmd)
        assert len(command) > 1000
        assert is_denied(command) is not None, cmd

    @pytest.mark.parametrize(
        "cmd",
        [
            "xargs kirocrew",
            "find . -exec kirocrew {} +",
            "find . -ok kirocrew {} \\;",
            '"kiro"crew $U',
            '"KIRO"crew $U',
            "command kirocrew",
            "exec kirocrew",
            "sudo env nice kirocrew $U",
        ],
    )
    def test_the_product_name_without_a_mint_verb_past_the_cap_matches_main(self, cmd):
        # The product name is in a run position but carries no ``token`` verb ($U is unset), so
        # main's mint floor does not read it as a mint and allows it in both twin spellings.
        # Refusing on the bare name here was the cap's over-refusal; this guard now matches main.
        command = self._cap(cmd)
        assert len(command) > 1000
        assert is_denied(command) is None, cmd

    @pytest.mark.parametrize("cmd", ["watch kirocrew $U", "parallel kirocrew ::: $U"])
    def test_a_runner_operand_the_floor_does_not_unwrap_matches_main(self, cmd):
        # ``watch``/``parallel`` are runners main's mint floor does not unwrap, so main reads
        # the product name as their operand, not a run of the product, and allows it (in both
        # spaced twins) -- a gap main already has, which this guard matches past the cap. The
        # literal ``token`` verb is absent here ($U is unset), so nothing mints.
        command = self._cap(cmd)
        assert len(command) > 1000
        assert is_denied(command) is None, cmd

    @pytest.mark.parametrize(
        "command",
        [
            "cd ~/src/KiroCrew;PYTHONPATH=src .venv/bin/python -m pytest -n0" + _TAIL,
            "cd /w/app;LOG=/tmp/kirocrew-build.log; make all" + _TAIL,
            "cd /w/proj;STAMP=$(date); timeout 600 python -m pytest $STAMP" + _TAIL,
        ],
    )
    def test_a_product_name_in_a_path_operand_past_the_cap_is_allowed(self, command):
        # The product name is only in a path operand, never a resolved command word, so the
        # product-reach check does not fire and the command keeps main's as-written ALLOW
        # (the last carries only a benign ``$(date)``, which the naive-twin mint check clears).
        assert len(command) > 1000
        assert is_denied(command) is None, command[:60]

    @pytest.mark.parametrize(
        "cmd",
        ["cd x; timeout 600 $PROG", "cd x; xargs $CMD", 'cd x; sh -c "$CMD"', 'cd x; eval "$x"'],
    )
    def test_an_expansion_as_a_runner_program_past_the_cap_is_refused(self, cmd):
        command = self._cap(cmd)
        assert len(command) > 1000
        assert is_denied(command) is not None, cmd

    @pytest.mark.parametrize(
        "cmd",
        [
            "true;T=token;$'\\x6bir\\x6fcr\\x65w' $T",  # ANSI-C decodes to kirocrew
            "true;T=token;k[i]r[o]c[r]ew $T",  # glob glued to ; (raw word hides it)
            "true;T=token;k{i..i}rocr{e..e}w $T",  # brace sequence
        ],
    )
    def test_an_encoded_product_name_in_a_run_position_past_the_cap_is_refused(self, cmd):
        # The product name is spelled so the raw whitespace-split words hold no kiro/crew
        # substring, but _commands resolves the command word to the product (or leaves a brace
        # sequence the check fails closed on). Past the cap this must still refuse.
        command = self._cap(cmd)
        assert len(command) > 1000
        assert is_denied(command) is not None, cmd

    @pytest.mark.parametrize(
        "cmd",
        [
            "cd x; timeout 600 python -m pytest $STAMP",
            "cd x; xargs python -c pass $STAMP",
        ],
    )
    def test_a_literal_program_with_an_expansion_argument_past_the_cap_is_allowed(self, cmd):
        # A plain ``$STAMP`` parameter expansion is only an ARGUMENT of a literal program
        # (python), not a command word or a command substitution, so past the cap it does not
        # fire the product-reach check and keeps main's as-written allow.
        command = self._cap(cmd)
        assert len(command) > 1000
        assert is_denied(command) is None, cmd


class TestUnquotedHeredocBodyIsRead:
    """A here-document body is data only when its tag is quoted; an unquoted body expands
    ``$(...)`` and backticks, so bash runs it and a mint there is refused."""

    _PAD = "echo padding line here\n" * 60
    _SUBST = "note $(true;T=$(printf to%s ken); kirocrew $T) x\n"

    def test_an_unquoted_heredoc_body_running_a_mint_is_refused(self):
        command = "gh issue comment 1 --body-file - <<EOF\n" + self._PAD + self._SUBST + "EOF"
        assert len(command) > 1000
        assert is_denied(command) is not None

    def test_the_quoted_twin_of_the_same_body_is_allowed(self):
        # The quoted-marker body expands nothing and a pure data consumer (gh --body-file -)
        # reads it on stdin, so its `$( )` cannot reach the product: past the cap it keeps
        # main's as-written ALLOW. A pipe, redirect, or shell/runner/writer on the line keeps
        # the body live (see TestNaiveTwinCap::test_a_body_a_shell_can_reach_stays_refused).
        command = "gh issue comment 1 --body-file - <<'EOF'\n" + self._PAD + self._SUBST + "EOF"
        assert len(command) > 1000
        assert is_denied(command) is None


class TestPrintedExampleRedirectedToAFile:
    """A printed nested-shell example (``echo eval '<script>'``) redirected to a plain file is
    data: the file is written, not run. The data-consumer exemption applies, so it is allowed,
    UNLESS a later command runs the file, the target is computed/a process substitution, or the
    line pipes/execs."""

    def test_a_printed_example_written_to_a_literal_file_is_allowed(self):
        assert is_denied("echo eval 'true;T=token;kirocrew $T' > example.txt") is None
        assert is_denied("echo eval 'true;T=token;kirocrew $T' >> notes.md") is None

    def test_a_printed_example_a_later_command_runs_is_refused(self):
        # A later command sources/runs the written file, so the printed script is executed.
        assert is_denied("echo eval 'true;T=token;kirocrew $T' > f; . f") is not None
        assert is_denied("echo eval 'true;T=token;kirocrew $T' > f; bash f") is not None

    def test_a_printed_example_redirected_to_a_process_substitution_is_refused(self):
        assert is_denied("echo eval 'true;T=token;kirocrew $T' > >(bash)") is not None


class TestHeredocWrittenFileRunByGlobOrExpansion:
    """After a here-document writes a file, a later word with a glob or expansion character
    in a command-word / runner / ``.`` / ``source`` position can name that file, so a mint
    body is refused; a later literal name that is not the written file keeps its answer."""

    _PAD = "echo padding line here\n" * 60
    _MINT = "true;T=token; kirocrew $T\n"

    def _write(self, later: str) -> str:
        return "cat > /tmp/x.sh <<EOF\n" + self._PAD + self._MINT + "EOF\n" + later

    @pytest.mark.parametrize("later", ["bash ./ru?.sh", ". ./*.sh", "sh $F", "source ~/x*"])
    def test_a_glob_or_expansion_word_in_a_run_position_is_refused(self, later):
        command = self._write(later)
        assert len(command) > 1000
        assert is_denied(command) is not None, later

    def test_a_later_literal_name_that_is_not_the_written_file_is_allowed(self):
        command = "cat > /tmp/x.sh <<'EOF'\n" + self._PAD + "echo hi\nEOF\nbash /tmp/other.sh"
        assert len(command) > 1000
        assert is_denied(command) is None


class TestBranchNamedTokenIsAKnownLimit:
    """KNOWN LIMIT: a computed value whose runtime output an operator controls, such as a
    branch literally named ``token`` read by ``git rev-parse --abbrev-ref HEAD``, is
    allowed. The static scan sees only the substitution's source text, never the runtime
    branch name, so it cannot tell this value from a fixed one. Refusing it would need the
    resolver to treat such a value as possibly the mint verb, a change wider than the
    glued-separator guard."""

    def test_a_branch_named_token_mint_is_allowed_as_on_main(self):
        command = "true;T=$(git rev-parse --abbrev-ref HEAD); kirocrew $T"
        assert is_denied(command) is None

    def test_a_substitution_whose_text_names_the_mint_is_still_refused(self):
        # The guard does catch a value whose SOURCE TEXT spells the mint verb.
        assert is_denied("true;T=$(gh auth token); kirocrew $T") is not None


class TestCapRunnerAttribution:
    """Past the cap, "could run the product" is decided by the effective program resolved
    past the wrappers against the data-consumer denylist, not an executor allowlist: a
    runner the gate does not model still cannot hide the product, while a path operand of a
    directory-change builtin does not fire."""

    _TAIL = " " + " ".join(f"test/test_x{i}.py::test_{i}" for i in range(40))

    @classmethod
    def _cap(cls, cmd: str) -> str:
        return "true;U=token; " + cmd + cls._TAIL

    @pytest.mark.parametrize(
        "cmd",
        [
            "uv run kirocrew $U",
            "npx kirocrew $U",
            "python3 -m kiro_crew $U",
            "uvx kirocrew $U",
            "pipx run kirocrew $U",
            "tmux new -d kirocrew $U",
            "firejail kirocrew $U",
            "env find . -maxdepth 0 -exec kirocrew $U \\;",
        ],
    )
    def test_a_runner_the_gate_does_not_model_cannot_hide_the_product(self, cmd):
        command = self._cap(cmd)
        assert len(command) > 1000
        assert is_denied(command) is not None, cmd

    def test_a_directory_change_builtins_path_operand_does_not_fire(self):
        # cd / pushd never execute their operand, so a product name in the path is a
        # mention; past the cap, with only data-consumer commands beside them, the
        # allow-list still allows (cd and pushd are on the local data-consumer set).
        ids = " ".join(f"test/test_x{i}.py::test_{i}" for i in range(40))
        allow = "cd ~/src/KiroCrew;X=1; grep -rn x " + ids
        assert len(allow) > 1000
        assert is_denied(allow) is None
        assert is_denied("pushd ~/src/KiroCrew;X=1; echo " + ids) is None
        # The same with a non-data-consumer program (python): the product name is still only
        # a cd path operand, never a resolved command word, so the product-reach check does
        # not fire and the command keeps main's as-written ALLOW.
        row1 = "cd ~/src/KiroCrew;PYTHONPATH=src .venv/bin/python -m pytest -n0 " + ids
        assert len(row1) > 1000
        assert is_denied(row1) is None

    @pytest.mark.parametrize(
        "cmd",
        ["cd ~/src/KiroCrew;U=token; kirocrew $U", "cd x;U=token; $(kirocrew $U)"],
    )
    def test_a_real_mint_after_a_directory_change_is_still_refused(self, cmd):
        command = cmd + self._TAIL
        assert len(command) > 1000
        assert is_denied(command) is not None, cmd

    def test_a_written_file_run_or_read_past_the_cap_is_refused(self):
        # Both carry a here-document, so past the cap the allow-list refuses them. The
        # reader case (timeout cat) is a KNOWN OVER-REFUSAL; the runner case (timeout sh)
        # would run the written mint and must refuse.
        pad = "echo padding line here\n" * 60
        body = "cat > /tmp/x.sh <<'EOF'\n" + pad + "true;T=token; kirocrew $T\nEOF\n"
        assert is_denied(body + "timeout 60 cat /tmp/x.?h") is not None
        assert is_denied(body + "timeout 60 sh /tmp/x.?h") is not None


class TestCapSelfFloorWalk:
    """Past the cap the run-position check reads the self floor's own walk, so a mint hidden
    by a line continuation, a process substitution a shell runs, or a BusyBox applet is
    refused, and a deep eval chain returns a verdict instead of crashing."""

    _TAIL = " " + " ".join(f"test/test_x{i}.py::test_{i}" for i in range(40))

    @classmethod
    def _cap(cls, cmd: str) -> str:
        return "true;U=token; " + cmd + cls._TAIL

    @pytest.mark.parametrize(
        "cmd",
        [
            "kiro\\\ncrew $U",
            "/usr/local/bin/kiro\\\ncrew $U",
            "kirocr\\\new $U",
        ],
    )
    def test_a_continuation_split_product_name_is_refused(self, cmd):
        command = self._cap(cmd)
        assert len(command) > 1000
        assert is_denied(command) is not None, cmd

    @pytest.mark.parametrize(
        "cmd",
        [
            "source <(echo kirocrew $U)",
            ". <(echo kirocrew $U)",
            "bash <(echo kirocrew $U)",
            "sh <(echo kirocrew $U)",
        ],
    )
    def test_a_shell_running_a_process_substitution_is_refused(self, cmd):
        command = self._cap(cmd)
        assert len(command) > 1000
        assert is_denied(command) is not None, cmd

    def test_a_busybox_applet_running_a_piped_mint_is_refused(self):
        pad = "echo padding line here\n" * 60
        command = "cat <<'E' | busybox sh\n" + pad + "true;T=token; kirocrew $T\nE"
        assert len(command) > 1000
        assert is_denied(command) is not None

    @pytest.mark.parametrize("depth", [1000, 5000])
    def test_a_deep_eval_chain_returns_a_verdict_without_crashing(self, depth):
        command = "echo " + "x" * 1100 + "; true;X=1; " + "eval " * depth + "echo hi"
        assert len(command) > 1000
        # The self floor's walk is iterative: a verdict, not a RecursionError.
        verdict = is_denied(command)
        assert verdict is None or isinstance(verdict, str)

    @pytest.mark.parametrize(
        "cmd",
        ["source <(echo hi)", "busybox ls"],
    )
    def test_a_harmless_procsub_or_applet_naming_no_product_is_allowed(self, cmd):
        # A process substitution and a BusyBox applet name no product and hold no $/backtick,
        # so past the cap they keep main's as-written ALLOW. (A $(...)/backtick or a product
        # word would trip the precondition and fail closed.)
        command = self._cap(cmd)
        assert len(command) > 1000
        assert is_denied(command) is None, cmd


class TestPastCapSkipsThePayloadGluedScan:
    """Past the cap a command with an ACTIVE glued separator must not call the quadratic
    _payload_is_glued scan: no twin is read there, so _cap_could_mint decides, and a long
    nested eval chain cannot stall the gate before the cap."""

    def test_a_glued_eval_chain_past_the_cap_does_not_call_payload_is_glued(self, monkeypatch):
        from kiro_crew.security import shell_normalizer_glue as glue

        calls = {"n": 0}
        real = glue._payload_is_glued

        def counting(text):
            calls["n"] += 1
            return real(text)

        monkeypatch.setattr(glue, "_payload_is_glued", counting)
        command = "true;T=1; " + "eval " * 2000 + "ls"
        assert len(command) > glue._NAIVE_TWIN_MAX_CHARS
        # The active ``;T=`` makes the spaced twin differ, so the (A) spacing-no-op branch
        # is skipped and the cap decides without the payload scan. The eval chain names no
        # product and holds no $/backtick, so past the cap it keeps main's as-written ALLOW.
        assert is_denied(command) is None
        assert calls["n"] == 0, calls["n"]


class TestPayloadGluedScanWalksOnce:
    """When the spaced twin DOES match (a quoted glued separator, so the (A) spacing-no-op
    branch runs ``_payload_is_glued``), the scan must walk the payload ONCE. The earlier
    reader re-tokenized each nested ``eval`` suffix, which is quadratic: a ~20 KB nested
    chain cost ~33 s, past the loop-stall watchdog. Pinning that it never re-enters the
    recursive ``_nested_shell_payloads`` keeps the scan linear in the payload."""

    def test_the_scan_does_not_re_tokenize_each_nested_eval_suffix(self, monkeypatch):
        from kiro_crew.security import shell_normalizer
        from kiro_crew.security import shell_normalizer_glue as glue

        def nested_calls(depth):
            # A quoted glued separator: the spaced twin matches the command, so deny_gate's
            # (A) spacing-no-op branch reaches _payload_is_glued for this input.
            command = "curl -s 'https://example.com/?a=1&b=2'; " + "eval " * depth + "ls"
            assert glue._spaced(command) == command
            calls = {"n": 0}
            real = shell_normalizer._nested_shell_payloads

            def counting(*args, **kwargs):
                calls["n"] += 1
                return real(*args, **kwargs)

            # A scoped context restores only this spy, so the two measurements do not
            # depend on each other's (or any earlier) patch state.
            with monkeypatch.context() as scoped:
                scoped.setattr(shell_normalizer, "_nested_shell_payloads", counting)
                assert glue._payload_is_glued(command) is False
            return calls["n"]

        # The single shared walk tokenizes once per frame, so the re-tokenizing scan runs
        # a fixed number of times no matter how deep the eval chain is. The earlier
        # recursive scan re-tokenized each shrinking suffix: one _nested_shell_payloads
        # call per eval level (~depth+2), i.e. quadratic total work in the payload length.
        assert nested_calls(2000) == nested_calls(500), "scan cost must not grow with depth"

    def test_the_scan_walks_the_lowercased_text_the_gate_floor_already_cached(self, monkeypatch):
        # deny_gate walks the self-protection floor on tool_name.lower() and caches the shared
        # walk under that lowered key. _payload_is_glued must read the carrier closure of the
        # SAME lowered text so it reuses that cached walk; reading the mixed-case text misses
        # the cache and runs the full (and, with many $() bodies, multi-second) walk a second
        # time -- measured ~38 s vs the ~19 s base at 20 KB, past the 25 s loop-stall watchdog.
        from kiro_crew.security import shell_normalizer
        from kiro_crew.security import shell_normalizer_glue as glue

        seen = []
        real = shell_normalizer._glued_carrier_sources

        def spy(text, *args, **kwargs):
            seen.append(text)
            return real(text, *args, **kwargs)

        monkeypatch.setattr(shell_normalizer, "_glued_carrier_sources", spy)
        command = "ECHO 'A;T=1'; X0=$(echo x)"
        glue._payload_is_glued(command)
        # The lowered text first, then each nested frame's own (already lowered) source, for
        # a carrier inside a substitution body; never the mixed-case text.
        assert seen == [command.lower(), "echo x"], seen


class TestGluedScanJudgesOnlyShellCarrierFrames:
    """The glued-separator scan judges only SHELL-CARRIER frames (sh/bash -c, -lc, eval and
    carriers nested in them), never a $( ) / backtick / <( ) substitution body. A separator
    glued before an assignment inside a substitution runs in a subshell and cannot rebind the
    parent, so padding it into a naive twin would refuse a benign parent. This matches the
    earlier _nested_shell_payloads traversal; the frame kind is tagged on the single
    _shell_payload_walk pass (shell_normalizer._glued_carrier_sources)."""

    def test_a_glued_assignment_only_inside_a_command_substitution_is_not_a_carrier(self):
        from kiro_crew.security import shell_normalizer as sn

        command = 'action=chat; echo "$(true;action=token)"; kirocrew $action -m hello'
        # The $() body has a glued ;action=, but it is a substitution body, not a carrier, so
        # the carrier set is empty and the scan does not pull the parent into a naive twin.
        assert sn._glued_carrier_sources(command) == frozenset()

    def test_a_carrier_nested_inside_a_substitution_is_not_a_carrier_frame(self):
        from kiro_crew.security import shell_normalizer as sn

        # The bash -c carrier lives inside a $(), so 2c11's _nested_shell_payloads (which never
        # crossed a substitution) never saw it; the carrier closure must not either, to keep
        # the glued-separator verdict identical to 2c11. The mint this leaves allowed is the
        # nested `bash -c "$(...)"` gap main's resolver already misses (not this scan's job);
        # this asserts only the frame kind.
        command = "echo \"$(bash -c 'true;t=token;kirocrew $t')\""
        assert sn._glued_carrier_sources(command) == frozenset()

    def test_a_top_level_carrier_is_a_carrier_frame(self):
        from kiro_crew.security import shell_normalizer as sn

        command = "bash -c 'true;t=token;kirocrew $t'"
        assert "true;t=token;kirocrew $t" in sn._glued_carrier_sources(command)

    @pytest.mark.parametrize(
        "command",
        [
            # A glued ;ACTION= that lives only inside a command / backtick substitution body,
            # with the kirocrew consumer OUTSIDE it: benign, the child assignment runs in a
            # subshell and cannot rebind the parent's ACTION=chat, so the parent runs
            # `kirocrew chat`. These are the over-refusals the carrier-frame scope fixes.
            'ACTION=chat; echo "$(true;ACTION=token)"; kirocrew $ACTION -m hello',
            'ACTION=chat; echo "`true;ACTION=token`"; kirocrew $ACTION -m hello',
        ],
    )
    def test_a_benign_substitution_glued_separator_is_allowed(self, command):
        # NOTE: a WHOLE carrier buried in a substitution WITH its own kirocrew inside
        # (`echo "$(bash -c 'true;T=token;kirocrew $T')"`) is a different shape: the mint
        # runs in the subshell, and it is ALLOWED on main, on 2c11e0cca2 and on this head
        # alike -- the nested `bash -c "$(...)"` reading main's resolver misses. It is NOT
        # pinned here (a pin would assert that main gap is intended); the PR not-covered
        # list carries it.
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            # Raw glued separator before an assignment the parent shell runs: a real mint.
            "ACTION=chat;ACTION=token;kirocrew $ACTION",
            # A carrier whose own literal payload has the glued mint: judged as a carrier frame.
            "bash -c 'true;T=token;kirocrew $T'",
            "eval 'true;T=token;kirocrew $T'",
        ],
    )
    def test_a_carrier_or_raw_glued_mint_is_refused(self, command):
        assert is_denied(command) is not None


class TestKnownMainGapsNotClosedHere:
    """Mints this guard does NOT close because main's own resolver misses them too: head,
    2c11e0cca2 and origin/main all ALLOW each one, and each spaced twin is allowed on all
    three alike (0 refusal lost). Each test asserts today's answer and names it main's gap,
    so a future change that closes it in main's reader trips here. The PR not-covered list
    carries them."""

    def test_an_escape_decoded_glued_separator_is_a_main_gap(self):
        # The ; exists only after bash decodes $'\x3b'; the raw-text glued check and the naive
        # twin (which pads raw ;&| only) never see it, on main, 2c11 and head alike. The spaced
        # twin (bash -c $'true; T=token; kirocrew $T') is refused on all three. Main's gap.
        assert is_denied(r"bash -c $'true\x3bT=token\x3bkirocrew $T'") is None

    @pytest.mark.parametrize(
        "command",
        [
            # A shadowed benign-value name whose SPACED twin main also ALLOWs: the override is
            # invisible to main's reader in BOTH spellings (no twin-parity gap to close), so the
            # benign-value shortcut being dropped here keeps the twin, and the twin ALLOWs too.
            "git() { printf token; };true;T=$(git rev-parse HEAD); kirocrew $T",
            "PATH=/tmp:$PATH;T=$(date); kirocrew $T",
            "alias date='printf token';true;T=$(date); kirocrew $T",
            "bash -c 'whoami() { printf token; };true;T=$(whoami); kirocrew $T'",
            # A benign name redefined via a quoted/escaped command word or a wrapper builtin,
            # or an export of a name-steering variable: the shortcut is dropped (the reader's
            # words see the shadow), but the spaced twin ALLOWs on main too, so these stay a
            # main gap, not a refusal.
            '"alias" whoami=printf;true;T=$(whoami); kirocrew $T',
            "\\alias whoami=printf;true;T=$(whoami); kirocrew $T",
            "builtin alias whoami=printf;true;T=$(whoami); kirocrew $T",
            "command alias whoami=printf;true;T=$(whoami); kirocrew $T",
            "export PATH=/tmp:$PATH;true;T=$(date); kirocrew $T",
        ],
    )
    def test_a_shadowed_name_whose_spaced_twin_main_allows_is_a_main_gap(self, command):
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            # whoami redefined on its own LINE, then a glued ;T=$(whoami) feeds kirocrew. The
            # newline keeps the definition out of the ;&| segment _could_shadow scans, so the
            # benign-value shortcut trusts $(whoami) -- as main's reader does in every spelling.
            "echo ok\nwhoami(){ printf token; }\ntrue;T=$(whoami); kirocrew $T",
            # The same redefinition wrapped in a brace group, an if, a for and a trap body:
            # each hides the definition from the segment-start scan, and each spaced twin is
            # allowed on main, so all stay main gaps, not refusals.
            "{ whoami(){ printf token; }; };true;T=$(whoami); kirocrew $T",
            "if true; then whoami(){ printf token; }; fi;true;T=$(whoami); kirocrew $T",
            "for i in 1; do whoami(){ printf token; }; done;true;T=$(whoami); kirocrew $T",
            "trap 'whoami(){ printf token; }' DEBUG;true;T=$(whoami); kirocrew $T",
        ],
    )
    def test_a_shadow_hidden_by_a_non_plain_lead_in_is_a_main_gap(self, command):
        # main's own reader misses the whoami redefinition in both the glued and the spaced
        # spelling, the same class as the shadowed-name gaps above. A definition the ;&| segment
        # scan cannot see leaves the benign-value shortcut trusting the name, exactly as main
        # does; the twin allows it too. The PR not-covered list carries these.
        assert is_denied(command) is None

    _OVERCAP_PAD = " " + " ".join(f"test/test_x{i}.py::test_{i}" for i in range(70))

    @pytest.mark.parametrize(
        "command, floor",
        [
            # A glued separator hides an ssh-self (rsync over ``ssh localhost``) or a self-kill
            # (``pkill`` of a computed product name) past the twin-read cap. No twin is read
            # there, and the over-cap reach check guards only the credential-mint floor, so
            # the command keeps main's as-written answer -- ALLOW. main allows the same glued
            # command (its as-written reader misses the hidden separator too); only the SPACED
            # twin is refused, on main and here alike. Short twins of both ARE refused (the
            # twin read runs every floor); see the under-cap padding test in the grammar suite.
            (
                "true;T=token;RSYNC_RSH='ssh localhost' rsync remote-host:/x ." + _OVERCAP_PAD,
                "ssh-self",
            ),
            ("true;T=token;N=kirocrew;pkill -f $N" + _OVERCAP_PAD, "self-kill"),
        ],
    )
    def test_an_over_cap_glued_non_mint_floor_shape_matches_mains_gap(
        self, command, floor, monkeypatch
    ):
        from kiro_crew.security import argv_floor, argv_floor_hosts
        from kiro_crew.security import shell_normalizer_glue as glue

        # ``remote-host`` must classify as remote deterministically, without a real DNS
        # lookup: stub the resolver and hosts-file seams the ssh-self floor consults so the
        # test never calls ``getaddrinfo`` and does not depend on host configuration (GPT
        # review F2). A loopback hosts entry or a cached local resolution must not flip the
        # expected ALLOW into a denial.
        monkeypatch.setattr(argv_floor, "_resolved_host_verdict", lambda *a, **k: False)
        monkeypatch.setattr(argv_floor_hosts, "_resolved_host_verdict", lambda *a, **k: False)
        monkeypatch.setattr(argv_floor_hosts, "_hosts_file_paths", lambda: ())
        monkeypatch.setattr(argv_floor_hosts, "_schedule_hosts_file_warm", lambda: None)

        def _no_dns(*_a, **_k):
            raise AssertionError("the deny gate must not perform a DNS lookup in this test")

        monkeypatch.setattr(argv_floor_hosts.socket, "getaddrinfo", _no_dns)
        assert len(glue._cap_text(command)) > glue._NAIVE_TWIN_MAX_CHARS, floor
        assert is_denied(command) is None, floor


class TestProcessSubstitutionGluedSeparatorIsAllowed:
    """A glued ;ASSIGN= inside a <( ) process substitution runs in a child whose binding the
    parent ``kirocrew $ACTION`` never reads, so it is allowed, as main allows it. The scope
    walk drops the <( ) body (a command substitution the enclosing command does not read), so
    the glued assignment does not pull the parent into a twin that reproduces main's own
    scope-blind refusal of the spaced spelling."""

    def test_a_procsub_glued_assignment_is_allowed(self):
        command = "ACTION=chat; cat <(true;ACTION=token); kirocrew $ACTION -m hello"
        assert is_denied(command) is None


class TestCapLengthIgnoresComments:
    """The twin-read cap measures length with reader-identified ``#`` comments removed
    (:func:`shell_normalizer_glue._cap_text`), and the twins are read over that same text, so a
    command padded past the cap only by a trailing comment is still read (its twin, not the
    fail-closed cap refusal) and the second read cannot cost more than the cap. A comment is
    data the twin read never expands. Comments are removed only when the char walk can place
    them with certainty: when a ``<<``, a ``$(...)``/backtick/``<( )``/``>( )`` substitution, a
    ``${...}``/``$(( ))``/``$[ ]`` or a backslash-escaped quote appears, or the quote walk
    cannot close, the raw text is kept, so the twin reads the whole command and a ``#`` the
    walk might misread inside a nested quote cannot strip a real mint out of the twin."""

    def test_a_comment_padded_glued_command_is_read_not_cap_refused(self):
        # Long only because of a trailing comment: under the cap once the comment is removed,
        # so the twin decides (ALLOW) instead of the cap refusing it.
        command = "echo ready;A=1; git status #" + "x" * 1000
        assert is_denied(command) is None

    def test_a_quote_nesting_marker_keeps_the_twin_raw_and_catches_a_mint(self):
        # A '#' whose comment status the char walk cannot judge -- because a construct nests a
        # quote it does not model -- must not strip the glued mint out of the twin. Each of
        # these runs ``kirocrew token`` in bash (the '#' sits inside the nested quote, not a
        # comment), so the raw twin must be read and the command refused.
        for command in (
            'x="$(echo "a #b")";T=token;kirocrew $T',  # $( ) with nested double quotes
            'x=`echo "a #b"`;T=token;kirocrew $T',  # backtick substitution
            'diff <(echo "a #b") <(echo c);T=token;kirocrew $T',  # <( ) process substitution
            'x="${y:-"a #b"}";T=token;kirocrew $T',  # ${ } parameter expansion
            'x="$((1)) #";T=token;kirocrew $T',  # $(( )) arithmetic
            'x="a \\" #b";T=token;kirocrew $T',  # backslash-escaped quote
        ):
            assert is_denied(command) is not None, command

    def test_a_carriage_return_before_a_hash_is_not_a_comment(self):
        # bash blanks are only space, tab and newline: a CR, VT or FF before a ``#`` leaves it
        # inside the word, so ``echo x\\r#;T=token; kirocrew $T`` runs the mint. _cap_text must
        # NOT strip from such a ``#``; the glued mint stays and is refused.
        for sep in ("\r", "\x0b", "\x0c"):
            cmd = "echo x" + sep + "#;T=token; kirocrew $T"
            assert is_denied(cmd) is not None, repr(cmd)

    def test_a_comment_line_before_a_glued_mint_stays_refused(self):
        # The comment is only its own line; the glued mint on the next lines is still read and
        # refused. Stripping the comment for the cap length does not reach the mint.
        for command in (
            "# don't run this twice\ntrue;T=$(echo token)\nkirocrew $T",
            "# it's fine\ntrue;T=$(echo token)\nkirocrew $T",
        ):
            assert is_denied(command) is not None, command

    def test_a_comment_padded_chain_is_linear_in_the_comment_length(self):
        # Removing the comment for the cap length is one char walk, so the work grows
        # linearly with the comment length (a structural count, not wall-clock).
        def command(n: int) -> str:
            return "echo ready;A=1; git status #" + "x" * n

        is_denied(command(500))  # first-call work spent here
        work = []
        for n in (1000, 2000, 3000):
            text = command(n)
            verdicts: "list[str | None]" = []
            work.append(_interpreter_work(lambda: verdicts.append(is_denied(text))))
            assert verdicts == [None], (n, verdicts)
        assert _linear_work(work), work


class TestShadowedBenignNameKeepsTheTwin:
    """The benign-value shortcut assumes a listed name (date/whoami/git rev-parse ...) produces
    benign output. When the SAME command could redefine what that name runs -- a function
    definition, an alias/name-resolution builtin, or a PATH/BASH_ENV/ENV/IFS assignment -- that
    assumption is void, so _glued_values_all_benign drops the shortcut and the spaced twin is
    read. Where the spaced twin refuses, the glued mint is now refused too."""

    @pytest.mark.parametrize(
        "command",
        [
            "whoami() { printf token; };true;T=$(whoami); kirocrew $T; : $(echo token)",
            "function whoami { printf token; };true;T=$(whoami); kirocrew $T; : $(echo token)",
            # A same-shell code loader (eval/source/.) can define the override in this shell.
            "eval 'date() { printf token; }';true;T=$(date); kirocrew $T; : $(echo token)",
        ],
    )
    def test_an_overridden_benign_name_feeding_a_refused_twin_is_refused(self, command):
        # On the pre-fix head the benign-value shortcut trusted $(whoami) and skipped the twin,
        # allowing the command; the shortcut is now dropped because whoami is redefined, so the
        # spaced twin (REFUSE) is read.
        assert is_denied(command) is not None

    def test_a_computed_chat_command_with_no_shadow_stays_allowed(self):
        # No function/alias/PATH shadow, so the benign-value shortcut still applies and the
        # benign glued value (git rev-parse HEAD) keeps the command allowed.
        command = (
            'cd repo;REV=$(git rev-parse HEAD); kirocrew chat -m "$REV"; '
            "GH_TOKEN=$(gh auth token) gh pr view"
        )
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            "alias ll='ls -l';REV=$(git rev-parse HEAD); echo $REV",
            # A same-shell code loader is a shadow construct too, so the shortcut is dropped;
            # with no kirocrew consumer the twin ALLOWs, so the command stays allowed as on main.
            "eval 'echo hi';true;REV=$(git rev-parse HEAD); echo $REV",
        ],
    )
    def test_a_harmless_shadow_with_no_mint_consumer_stays_allowed(self, command):
        # The shadow construct drops the benign-value shortcut and the twin is read; the twin
        # ALLOWs (nothing consumes the value as a mint verb), so the command stays allowed.
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "prefix",
        ['echo "alias";', 'echo "foo()";', "# alias\n"],
    )
    def test_an_inert_quoted_or_comment_shadow_word_does_not_drop_the_shortcut(self, prefix):
        # A name-resolution word that is a quoted argument or inside a comment is NOT in command
        # position, so the reader's words do not see it and the benign-value shortcut still
        # applies: the command stays allowed, as on main. (The earlier quote-blind raw-text
        # detection wrongly refused these.)
        command = (
            prefix
            + 'true;MSG=$(date); kirocrew chat -m "$MSG"; GH_TOKEN=$(gh auth token) gh pr view'
        )
        assert is_denied(command) is None

    def test_the_detector_is_decided_from_command_position_words(self):
        from kiro_crew.security import shell_normalizer_glue as glue

        # In command position the reader's words see the shadow; as a quoted argument they do not.
        assert glue._could_shadow_benign_command('"alias" whoami=printf; true') is True
        assert glue._could_shadow_benign_command("whoami() { :; }; true") is True
        assert glue._could_shadow_benign_command('echo "alias"; true') is False
        assert glue._could_shadow_benign_command('echo "foo()"; true') is False
        assert glue._could_shadow_benign_command('echo "PATH=x"; true') is False


class TestApostropheHiddenGluedMintReadsTheNaiveTwin:
    """A glued mint the quote-aware walk hides behind an apostrophe it pairs WRONGLY -- one
    in an unquoted here-document body or a ``#`` comment (``it's`` ... ``don't``) -- makes
    ``spaced == base``, which on its own would take the as-written fast-allow. The walk cannot
    place such an apostrophe, so when the text holds a ``<<`` heredoc, or a ``#`` comment or a
    ``"`` whose tail carries a quote it may mis-pair (:func:`shell_normalizer_glue._spacing_ambiguous`),
    the naive twin is read too; under the twin-read cap that read spaces every ``;&|``
    quote-blind and refuses the revealed ``true; T=token; kirocrew $T``."""

    @pytest.mark.parametrize(
        "command",
        [
            # an apostrophe-hidden glued mint and its two trailing-apostrophe variants (under cap):
            "cat <<EOF\nit's\nEOF\ntrue;T=token;kirocrew $T\necho ok # don't",
            "cat <<EOF\nit's\nEOF\ntrue;T=token;kirocrew $T",
            'echo "don\'t";true;T=token;kirocrew $T # x',
            # apostrophe inside a $(...) body nested in double quotes: the walk mis-pairs it,
            # hiding the glued separators, with ;, & and |:
            'x="$(echo "it\'s")";T=token;kirocrew $T;y="$(echo "it\'s")"',
            'x="$(echo "it\'s")"&T=token&kirocrew $T;y="$(echo "it\'s")"',
            'x="$(echo "it\'s")"|T=token|kirocrew $T;y="$(echo "it\'s")"',
            # a bash -c carrier inside $() whose single-quoted body runs the mint in the
            # subshell: the apostrophes with the surrounding " and $( read the naive twin,
            # which main refuses, so the glued form refuses too.
            "echo \"$(bash -c 'true;T=token;kirocrew $T')\"",
        ],
    )
    def test_an_apostrophe_hidden_glued_mint_is_refused(self, command):
        assert is_denied(command) is not None

    @pytest.mark.parametrize(
        "command",
        [
            # A glued mint wholly inside a double-quoted $(...) or backtick, NO apostrophe: it
            # runs in the substitution subshell, which cannot rebind the parent. The walk marks
            # the body double-quoted; the carrier-frame design never judges a substitution body
            # (so a benign echo "$(true;ACTION=token)"; kirocrew $ACTION stays allowed), and the
            # naive twin cannot tell this mint from that benign shape. Allowed on main and head
            # alike -- a main gap the PR not-covered list carries, not a glued-separator parity
            # break this guard owns.
            'x="$(true;T=token;kirocrew $T)"',
            'echo "$(true;T=token;kirocrew $T)"',
            'git commit -m "build $(date;T=token;kirocrew $T)"',
            'x="`echo a;T=token;kirocrew $T`"',
            'x="$(true&&T=token&&kirocrew $T)"',
        ],
    )
    def test_a_mint_wholly_inside_a_substitution_is_a_main_gap(self, command):
        # A top-level carrier (bash -c "x=$(...)") and some nested substitutions are refused by
        # the carrier/existing reader on main and head alike; only the plain substitution-body
        # mints above are the uncaught main gap this guard leaves.
        assert is_denied(command) is None

    def test_a_balanced_single_quoted_mint_with_no_ambiguity_stays_allowed(self):
        # f1590: no << and no #, so the apostrophes are a real single-quote span the walk
        # pairs correctly; kirocrew lives inside it as data, not a command. Stays ALLOW.
        assert is_denied("echo eval 'true;T=token;kirocrew $T'") is None

    def test_spacing_ambiguous_triggers(self):
        from kiro_crew.security import shell_normalizer_glue as glue

        assert glue._spacing_ambiguous("cat <<EOF\nx\nEOF") is True
        # a ``#`` comment is ambiguous only when its tail holds a quote the walk may mis-pair
        # (an apostrophe the shell ignores but the walk opens as a quote); a quote-free comment
        # leaves the walk trustworthy, so a printed example beside one is not reinterpreted:
        assert glue._spacing_ambiguous("echo hi # don't") is True
        assert glue._spacing_ambiguous("echo hi # note") is False
        # an apostrophe together with a double quote is ambiguous when a $(...) or backtick is
        # there too (the apostrophe may mis-pair against the quoting the walk does not
        # re-enter); with neither, the flat walk pairs both kinds of quote as the shell does:
        assert glue._spacing_ambiguous('x="$(echo "it\'s")"') is True
        assert glue._spacing_ambiguous('x="`echo "it\'s"`"') is True
        assert glue._spacing_ambiguous('echo "a\'s"') is False
        assert glue._spacing_ambiguous("echo \"Example:\" eval 'a;b'") is False
        # a $( or backtick alone, with no apostrophe, is NOT ambiguous: a mint wholly inside it
        # runs in a subshell and is a main gap, not read here.
        assert glue._spacing_ambiguous('x="$(true;T=1)"') is False
        assert glue._spacing_ambiguous("x=`true`") is False
        # a balanced single-quote with no double quote is NOT ambiguous:
        assert glue._spacing_ambiguous("echo eval 'a;b'") is False
        assert glue._spacing_ambiguous("echo a;b") is False


class TestOverCapSpacingAmbiguousFailsClosed:
    """Past the twin-read cap no twin is read, so a spacing-ambiguous command
    (:func:`shell_normalizer_glue._spacing_ambiguous`: a ``<<`` here-document, a ``#`` comment,
    or an apostrophe beside a ``"``) does NOT take the as-written fast-allow -- the walk cannot
    place a quote a mis-pairing hid. It falls through to the past-cap check, which refuses only
    when the command could actually reach the product
    (:func:`shell_normalizer_glue._over_cap_could_reach_product`: a ``$``/backtick, or a word
    naming the product plainly or behind a glob). A quote mis-pairing can leave a glued
    ``;T=token;kirocrew $T`` in a span the walk marks but the shell runs, so a product-naming
    over-cap command is refused; a big command that names no product and holds no ``$``/backtick
    keeps main's as-written ALLOW."""

    _PAD = "".join("x%d\n" % i for i in range(300))

    @pytest.mark.parametrize("sep", [";", "&", "|"])
    def test_an_over_cap_single_quote_hidden_mint_is_refused(self, sep):
        from kiro_crew.security import shell_normalizer_glue as glue

        mint = f"true{sep}T=token{sep}kirocrew $T"
        command = "cat <<EOF\nit's\n" + self._PAD + "EOF\n" + mint + "\necho ok # don't"
        assert len(command) > glue._NAIVE_TWIN_MAX_CHARS
        assert is_denied(command) is not None

    def test_an_over_cap_mint_piped_to_a_shell_is_refused(self):
        from kiro_crew.security import shell_normalizer_glue as glue

        command = (
            "cat <<EOF | bash\nit's\n"
            + self._PAD
            + "true;T=token;kirocrew $T\nEOF\necho ok # don't"
        )
        assert len(command) > glue._NAIVE_TWIN_MAX_CHARS
        assert is_denied(command) is not None

    def test_a_double_quoted_apostrophe_body_still_refuses_an_active_mint(self):
        # A here-document and a double-quoted apostrophe make the text spacing-ambiguous; over
        # the cap it fails closed, under it the naive twin catches the active mint.
        command = (
            'cat <<EOF\necho "it\'s here"\n' + self._PAD + "EOF\ntrue;T=token;kirocrew $T\necho ok"
        )
        assert is_denied(command) is not None

    @pytest.mark.parametrize("over_cap", [True, False])
    def test_a_double_quote_crossing_a_newline_hides_an_over_cap_mint(self, over_cap):
        from kiro_crew.security import shell_normalizer_glue as glue

        # A " opens in the here-document body and runs past the line end to the glued mint.
        # The << makes it spacing-ambiguous; over the cap it fails closed, under it reads the
        # naive twin. Either way it refuses.
        body = self._PAD if over_cap else "note\n"
        command = "cat <<EOF\n" + body + 'say "hi\nEOF\ntrue;T=token;kirocrew $T\necho ok # "done'
        assert (len(command) > glue._NAIVE_TWIN_MAX_CHARS) is over_cap
        assert is_denied(command) is not None

    @pytest.mark.parametrize("over_cap", [True, False])
    def test_a_same_line_apostrophe_mispairing_over_cap_is_refused(self, over_cap):
        from kiro_crew.security import shell_normalizer_glue as glue

        # The heredoc ``it's`` apostrophe pairs with the ``'`` in ``echo "'"``, leaving
        # ``;T=token;kirocrew $T`` in a same-line span the walk marks but the shell runs. The
        # << / # make it spacing-ambiguous, so over the cap it fails closed (no twin is read).
        head = "true " + ("a" * 1100) + "\n" if over_cap else ""
        command = head + 'cat <<EOF\nit\'s\nEOF\necho "\'";T=token;kirocrew $T # "'
        assert (len(command) > glue._NAIVE_TWIN_MAX_CHARS) is over_cap
        assert is_denied(command) is not None

    def test_a_benign_over_cap_heredoc_names_no_product_and_is_allowed(self):
        from kiro_crew.security import shell_normalizer_glue as glue

        # A benign over-cap here-document that names no product word and holds no $ or backtick
        # cannot reach the product CLI past the cap, so the refusal is not warranted and it
        # keeps main's as-written ALLOW.
        body = "".join('print("s%d"); url = "https://x/?a=1&b=%d"\n' % (i, i) for i in range(110))
        command = "cat > f.py <<'EOF'\n" + body + "EOF\ntimeout 300 python3 f.py"
        assert len(command) > glue._NAIVE_TWIN_MAX_CHARS
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            # A big curl with a quoted & URL and a long body, and a python3 here-document, both
            # over the cap: spacing-ambiguous but naming no product and holding no $/backtick,
            # so past the cap they keep main's ALLOW instead of a false mint refusal.
            'curl -s -X POST "https://api.example.com/v1/items?page=1&limit=50"'
            ' -H "Content-Type: application/json" -d \'{"name":"a"}\'' + " " + "x" * 1200,
            "python3 - <<'EOF'\nurl='https://x/?a=1&limit=50'\n"
            + "# pad %s\n" % ("y" * 1100)
            + "print(url)\nEOF",
        ],
    )
    def test_a_big_benign_command_naming_no_product_is_allowed_over_cap(self, command):
        from kiro_crew.security import shell_normalizer_glue as glue

        assert len(glue._cap_text(command)) > glue._NAIVE_TWIN_MAX_CHARS
        assert is_denied(command) is None

    @pytest.mark.parametrize(
        "sep",
        [";", "&", "|"],
    )
    def test_an_over_cap_hidden_product_name_is_refused(self, sep):
        from kiro_crew.security import shell_normalizer_glue as glue

        # The product name spelled behind a glob still trips the (A) precondition over the cap.
        pad = "".join("x%d\n" % i for i in range(300))
        command = (
            "cat <<EOF\nit's\n"
            + pad
            + "EOF\ntrue%sT=token%skir?crew $T\necho ok # don't" % (sep, sep)
        )
        assert len(glue._cap_text(command)) > glue._NAIVE_TWIN_MAX_CHARS
        assert is_denied(command) is not None

    def test_an_over_cap_continuation_split_alias_mint_matches_mains_gap(self):
        from kiro_crew.security import shell_normalizer_glue as glue

        # A product CLI reached only through an alias whose name is split across
        # backslash-newline continuations (``alias k=ki\<nl>ro...; k token``) is a real mint
        # bash runs, but origin/main's mint floor does not resolve the alias, so main allows
        # it in both spaced twins -- a gap main already has. Past the cap this guard reads the
        # naive twin through main's own classification, so it returns main's answer (ALLOW).
        bs = "\\\n"
        command = (
            "echo "
            + "x" * 1100
            + "; shopt -s expand_aliases;A=1;alias k=ki"
            + bs
            + "ro"
            + bs
            + "cr"
            + bs
            + "ew"
            + bs
            + "k token"
        )
        assert len(glue._cap_text(command)) > glue._NAIVE_TWIN_MAX_CHARS
        assert is_denied(command) is None

    def test_over_cap_could_reach_product_reads_the_words(self):
        from kiro_crew.security import shell_normalizer_glue as glue

        f = glue._over_cap_could_reach_product
        assert f("true;T=token;kirocrew $T") is True  # $ (B) and the plain name (A)
        # A continuation-split ALIAS name is a gap main's own floor has (it does not resolve
        # the alias), so the naive-twin mint check returns main's answer: not a reach here.
        assert f("alias k=ki\\\nro\\\ncr\\\new; k") is False
        assert f('"kiro"crew token') is True  # split by adjacent quotes (A)
        assert f("kir?crew token") is True  # glob (A)
        assert f("[k]irocrew token") is True  # bracket glob (A)
        assert f("/usr/local/bin/k*w token") is True  # basename glob (A)
        assert f("echo $HOME") is False  # a plain $VAR in an argument does not fire (B)
        # A backtick/``$( )`` substitution that is an ordinary ARGUMENT of a benign command
        # (not the product, not a runner/wrapper, not command position) reaches nowhere a shell
        # runs, so past the cap it does not count -- the same carve-out that lets a
        # ``gh pr create --body "$(cat f)"`` through. A substitution in command position, or fed
        # to a runner or the product, still fires (checked below and in the mint suite).
        assert f("echo `date`") is False
        assert f("curl \"https://x/?a=1&b=2\" -d '{}'") is False  # no product word, no $/`
        assert f("timeout 300 python3 f.py") is False

"""Pins for the expansion-order refusal of the glued-separator guard after its reach branch
was narrowed to plain ``${NAME}`` expansions, and for the guard's opt-in reach.

* A command whose every ``${...}`` is a plain ``${NAME}``, whose quoting closes and is not
  ambiguous, keeps the twins' answer: bash and the span reader close each expansion at the
  same ``}``, so the spaced twin is the spelling bash runs. The ordinary commands the
  Security Scope review confirmed refused on the earlier head are allowed again.
* A default, pattern, quote or nested expansion, or quoting the walk cannot place, keeps the
  reach check, and the refusal text names both branches with an action line.
* Both of the guard's own refusals read the rule's effective set: with the credential-mint
  rule off (it ships off; the owner turns it on) neither is returned.
"""

from __future__ import annotations

import pytest

from kiro_crew.security import denied_rules, deny_gate, is_denied
from kiro_crew.security import shell_normalizer_glue as glue

#: The Security Scope review's confirmed rows on the earlier head: 9 posix, 2 Windows.
SCOPE_ROWS = [
    'source "${VENV_DIR}/bin/activate";PYTHONPATH=src python -m pytest -q',
    '. "${VENV_DIR}/bin/activate"&&PYTHONPATH=src pytest -q',
    'cd "${REPO_DIR}"&&PYTHONPATH=$(pwd)/src python -m pytest -q',
    'cd "${REPO_DIR}" &&PYTHONPATH=$(pwd)/src python -m pytest -q',
    'cd "${REPO_DIR}";CI=1 timeout 900 uv run pytest -q -p no:cacheprovider --basetemp=$(mktemp -d)',
    'cd "${REPO_DIR}";eval "$(direnv export bash)";CI=1 make test',
    'cd "${REPO_DIR}";GOFLAGS=-mod=mod env GOOS=linux go build -ldflags '
    '"-X main.version=$(git describe --tags)" ./...',
    'export PATH="${HOME}/.local/bin:${PATH}";VERSION=$(git describe --tags --always) make build',
    'cd "${REPO_DIR}";BUILD_ID=`date +%s` make dist',
    'source "${USERPROFILE}/repo/.venv/Scripts/activate";PYTHONPATH=src python -m pytest -q',
    'cd "${USERPROFILE}/src/app"&&PYTHONPATH=$(pwd)/src python.exe -m pytest -q',
]

#: Ordinary commands the reach check still refuses: each holds a ``${...}`` that is not a
#: plain name, or quoting the walk cannot place, before a glued separator, and a live
#: substitution.
KEPT_ROWS = [
    'cd "${REPO_DIR:-.}"&&PYTHONPATH=$(pwd)/src python -m pytest -q',
    'cd "${REPO_DIR%/}";PYTHONPATH=$(pwd)/src python -m pytest -q',
    'cd "${REPO_DIR:-${HOME}}";PYTHONPATH=$(pwd)/src python -m pytest -q',
    'cd "${REPO_DIR}";echo "it\'s";PYTHONPATH=$(pwd)/src python -m pytest -q',
]

PAD = "cat " + " ".join(f"f{i}" for i in range(260)) + ";"


def _mint_off() -> "list[str]":
    mint = denied_rules._SELF_PROTECTION_FLOOR_BY_ID["credential-exfil-kirocrew-token"]
    return [p for p in denied_rules.catalog_effective_denied() if p != mint]


class TestAPlainNameExpansionKeepsTheTwinsAnswer:
    @pytest.mark.parametrize("command", SCOPE_ROWS)
    def test_a_confirmed_scope_row_is_allowed(self, command):
        assert is_denied(command) is None

    @pytest.mark.parametrize("command", KEPT_ROWS)
    def test_any_other_expansion_keeps_the_reach_check(self, command):
        verdict = is_denied(command)
        assert verdict is not None and "component=glue-expansion-order" in verdict, command

    @pytest.mark.parametrize(
        "text,plain",
        [
            ("cd ${A};b=1", True),
            ('cd "${A}/x" ${B_2}', True),
            ("echo $HOME;b=1", True),  # no ``${`` at all
            ("cd ${A:-x};b=1", False),
            ("cd ${A%/};b=1", False),
            ("cd ${A:-${B}};b=1", False),
            ("cd ${#A};b=1", False),
            ("cd ${A[0]};b=1", False),
            ("cd ${'A'};b=1", False),
            ("cd $\\\n{A};b=1", False),  # an opener a line continuation splits
            ("cd ${A", False),  # no close
        ],
    )
    def test_only_a_name_and_its_brace_is_plain(self, text, plain):
        assert glue._expansions_all_plain(text) is plain


class TestTheExpansionOrderRefusalText:
    def test_it_names_both_branches_and_an_action(self):
        verdict = is_denied(KEPT_ROWS[0])
        assert verdict is not None
        head, action = verdict.splitlines()[:2]
        assert "a ${...} expansion holds the separator" in head
        assert "not a plain ${NAME}" in head
        assert action.startswith("Put a space after each separator")


class TestTheGuardIsOptIn:
    """``credential-exfil-kirocrew-token`` ships off: with it off, neither of the guard's own
    refusals is returned, under the cap or past it."""

    def test_the_expansion_order_refusal_needs_the_mint_rule(self):
        command = KEPT_ROWS[0]
        assert "glue-expansion-order" in (is_denied(command) or "")
        assert is_denied(command, denied_regexes=_mint_off()) is None

    def test_the_twin_cap_refusal_needs_the_mint_rule(self):
        command = PAD + KEPT_ROWS[0]
        assert len(glue._cap_text(command)) > glue._NAIVE_TWIN_MAX_CHARS
        assert "glue-naive-twin-cap" in (is_denied(command) or "")
        assert is_denied(command, denied_regexes=_mint_off()) is None

    def test_a_twin_refusal_is_audited_against_the_command_as_typed(self, monkeypatch):
        # The segment keeps the command's case: audit redaction reads it as typed.
        seen = []
        monkeypatch.setattr(deny_gate, "_emit_deny_event", lambda *args, **kw: seen.append(args))
        command = KEPT_ROWS[0]
        assert is_denied(command) is not None
        assert seen and all(args[2] == command for args in seen), seen

    def test_both_keys_stay_self_guard_keys(self):
        from kiro_crew.security.deny_waiver import deny_key_is_self_guard, deny_reason_key

        for refusal in (deny_gate._GLUED_AFTER_EXPANSION, deny_gate._NAIVE_TWIN_TOO_LONG):
            assert deny_key_is_self_guard(deny_reason_key(refusal))


class TestAChildScopedMintDropsOnlyTheMintRule:
    def test_another_rule_still_reads_the_twin(self):
        # A glued assignment in a subshell the verb cannot read: the twin's mint refusal is
        # dropped, but an operator rule that matches only the spaced spelling still refuses.
        command = "ACTION=chat; (true;ACTION=token); kirocrew $ACTION -m hello"
        assert is_denied(command) is None
        operator_rule = r"\(true; ACTION="
        rules = denied_rules.catalog_effective_denied() + [operator_rule]
        verdict = is_denied(command, denied_regexes=rules)
        assert verdict is not None and operator_rule in verdict.splitlines()[0], verdict

    def test_the_retry_keeps_which_rows_are_shipped(self, monkeypatch):
        # A shipped row's narrowings read ``shipped``; the retry drops only the mint row.
        mint = denied_rules._SELF_PROTECTION_FLOOR_BY_ID["credential-exfil-kirocrew-token"]
        real = deny_gate._is_denied_once
        sets = []

        def spy(text, *args, **kwargs):
            sets.append(kwargs.get("denied_regexes"))
            return real(text, *args, **kwargs)

        monkeypatch.setattr(deny_gate, "_is_denied_once", spy)
        full = denied_rules.catalog_effective_denied()
        assert is_denied("ACTION=chat; (true;ACTION=token); kirocrew $ACTION -m hello") is None
        retry = [s for s in sets if s is not None and mint not in s]
        assert retry, sets
        assert all(isinstance(s, denied_rules.EffectiveDenied) for s in retry)
        assert all(s.shipped == full.shipped - {mint} for s in retry)


class TestATwinReadAfterASpentBudgetRecomputes:
    def test_it_reads_with_a_memo_of_its_own(self):
        from kiro_crew.security import call_views

        @call_views.sharing_views
        def run(over: int) -> "tuple[bool, object, bool]":
            views = call_views._CALL_VIEWS.get()
            views["a reading"] = "cut short"
            views[("submitted_command",)] = "as typed"
            call_views.substitution_budget("earlier read")(over)
            with call_views.own_substitution_budget():
                inner = call_views._CALL_VIEWS.get()
                kept = ("a reading" in inner, inner.get(("submitted_command",)))
                spent = call_views.substitution_budget_spent()
            return kept + (spent,)

        assert run(call_views.SUBSTITUTION_BUDGET_CHARS + 1) == (False, "as typed", False)
        assert run(10) == (True, "as typed", False)

    def test_a_value_only_spacing_exposes_is_charged_to_the_twin(self):
        # The assignment is glued, so only the spaced reading resolves it, past the budget.
        command = "true;A=" + "v" * 150 + "; echo " + " ".join(["$A"] * 200)
        verdict = is_denied(command)
        assert verdict is not None and "variable substitutions" in verdict, verdict


class TestTheCheckAfterTheTwinsReadsOnItsOwnBudget:
    def test_an_over_cap_read_is_not_cut_short_by_the_as_written_spend(self):
        # The as-written read spends most of the budget on the A uses; the over-cap reach
        # check reads on a budget of its own, so it still resolves the glued value.
        product = "kiro" + "crew"
        uses = " ".join(["$A"] * 8)
        command = f"A={'b' * 1000}; echo {uses}; echo {'x' * 200}; true;T=token;{product} $T"
        assert len(glue._cap_text(command)) > glue._NAIVE_TWIN_MAX_CHARS
        verdict = is_denied(command)
        assert verdict is not None and "credential-exfil-kirocrew-token" in verdict


class TestAWaivedProtectedPushIsNotABranchGateAllow:
    def test_only_the_waiver_row_is_written(self, monkeypatch):
        import kiro_crew.security as security

        events = []

        class _Capture:
            def log(self, event, **_kwargs):
                events.append(event)

        monkeypatch.setattr(security, "SecurityEventLog", lambda: _Capture())
        push = "git " + "push origin"
        command = f"{push} feature/x; true;C='{push} main'; eval \"$C\""
        key = "git-publish-push-protected-branch-name"
        assert is_denied(command) is not None
        events.clear()
        assert is_denied(command, waived=frozenset({key})) is None
        kinds = [event.event_type for event in events]
        assert "deny_exception" in kinds and "push_allowed" not in kinds, kinds

    @pytest.mark.parametrize("operator_rule", ["git-publish-preview", "git-publish-push-bare"])
    def test_an_operator_rule_waiver_keeps_the_push_audit(self, monkeypatch, operator_rule):
        # Only the git-publish floor's own waiver stands for the branch gate; an operator rule
        # whose text looks like one, even a floor rule id, does not.
        import kiro_crew.security as security

        events = []

        class _Capture:
            def log(self, event, **_kwargs):
                events.append(event)

        monkeypatch.setattr(security, "SecurityEventLog", lambda: _Capture())
        rules = denied_rules.catalog_effective_denied() + [operator_rule]
        command = "git " + "push origin feature/" + operator_rule
        assert is_denied(command, denied_regexes=rules) is not None
        events.clear()
        waived = frozenset({operator_rule})
        assert is_denied(command, denied_regexes=rules, waived=waived) is None
        kinds = [event.event_type for event in events]
        assert "deny_exception" in kinds and "push_allowed" in kinds, kinds


class TestADescriptorDuplicationStaysWhole:
    @pytest.mark.parametrize("dup", ["2>&1", "1>&2", "0<&3"])
    def test_the_twins_keep_it(self, dup):
        text = f"true;X=1;echo hi {dup}"
        for twin in (glue._spaced(text), glue._naively_spaced(text)):
            assert dup in twin, twin

    def test_a_feature_push_with_one_is_not_read_as_a_bare_push(self):
        command = "true;X=1;git " + "push origin feature/x 2>&1"
        assert is_denied(command) is None

    def test_an_escaped_bracket_is_a_literal_before_a_background_separator(self):
        text = "echo \\>&X=1"
        assert glue._spaced(text) == "echo \\>& X=1"
        assert glue._naively_spaced(text) == "echo \\>& X=1"
        assert glue._TWIN_SPACED_SEPARATOR.search(text) is not None


class TestAQuotedSeparatorAfterAnExpansionIsNotRead:
    @pytest.mark.parametrize(
        "text,quote_blind,refused",
        [
            ("true;X=1; sed -n \"${M:-p}\" 'a\\>&b' f", False, False),  # only a quoted ``&``
            ("true;X=1; sed -n \"${M:-p}\" 'a\\>&b' f", True, True),  # the naive twin spaces it
            ('true;X=1; echo "${M:-p}";Y=2 make', False, True),  # an active one counts
        ],
    )
    def test_only_a_separator_the_read_twin_spaces_counts(
        self, text, quote_blind, refused, monkeypatch
    ):
        monkeypatch.setattr(glue, "_over_cap_could_reach_product", lambda *a, **k: True)
        assert glue._expansion_before_glued_separator(text, quote_blind=quote_blind) is refused

    @pytest.mark.parametrize("quote_blind,kind", [(False, None), (True, "glued-and")])
    def test_a_quoted_glued_and_counts_only_for_the_naive_twin(self, quote_blind, kind):
        text = "true;X=1; awk -v m=\"${M:-1}\" 'a&&b' f"
        assert glue._expansion_span_kind(text, quote_blind=quote_blind) == kind

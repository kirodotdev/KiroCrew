"""Review-workflow tests for the adjudication of GPT's blocking findings: the contract,
the gate arithmetic, the adjudicator's version floor and what the extraction hands it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from ai_review_workflows_helpers import (
    ROOT,
    _bash,
    _child_env,
    _flat,
    _line_containing,
    _review_prompt,
    _step,
    _step_env,
    _step_script,
    _workflow,
)


def _gnu_sed_path(tmp_path: Path) -> str:
    """These scripts run on ubuntu-latest and use GNU `sed -i EXPR FILE`. BSD sed
    reads the expression as a backup suffix, so on macOS the in-place edits fail
    and the test measures the shim, not the script. Prepend a wrapper that
    supplies the empty suffix BSD needs, and leave PATH alone on GNU."""
    sed = shutil.which("sed") or "/usr/bin/sed"
    gnu = subprocess.run([sed, "--version"], check=False, capture_output=True)
    if gnu.returncode == 0:
        return os.environ.get("PATH", "")
    shim_dir = tmp_path / "gnu-sed-shim"
    shim_dir.mkdir(exist_ok=True)
    shim = shim_dir / "sed"
    shim.write_text(
        '#!/bin/sh\nif [ "$1" = "-i" ]; then shift; exec "%s" -i "" "$@"; fi\nexec "%s" "$@"\n'
        % (sed, sed),
        encoding="utf-8",
    )
    shim.chmod(0o755)
    return f"{shim_dir}{os.pathsep}{os.environ.get('PATH', '')}"


# The three steps of the blocking-finding adjudication stage, in both GPT lanes.
ADJ_EXTRACT = "Extract blocking findings for adjudication"
ADJ_MODEL = "Opus 5.5 adjudication (blocking findings only)"
ADJ_GATE = "Adjudicate the blocking verdict (script arithmetic, fail closed)"


class TestBlockAdjudicationContract:
    """Adjudication weighs each GPT block's harm against the remedy's lasting cost.

    A valid but extreme-case finding should not force new machinery into the diff.
    The stage is downgrade-only: it can widen the gate, never tighten it.
    """

    LANES = ("codex-review.yml", "fork-gpt-review.yml")

    def test_contract_judges_the_verdict_and_never_re_reviews_the_code(self) -> None:
        flat = _flat(_review_prompt("gpt-block-adjudication"))
        # Re-reviewing the diff here would waste the call AND let this stage
        # smuggle in findings of its own; code review has a dedicated Opus lane.
        assert "You are NOT reviewing this diff" in flat
        assert "OUT OF YOUR JURISDICTION" in flat
        assert "Do not sweep the diff" in flat
        # Reachability was already derived twice upstream (discovery, then the
        # falsification pass). Asking a third time is what makes a downstream
        # lane simply agree with the lane it is meant to judge.
        assert "Reachability is NOT your test" in flat
        assert "Assume the defect is real" in flat
        # GPT's claims are input, not authority -- including its own severity.
        assert "UNTRUSTED INPUT" in flat

    def test_contract_can_only_downgrade(self) -> None:
        flat = _flat(_review_prompt("gpt-block-adjudication"))
        assert "the gate only ever WIDENS from here" in flat
        assert "You may NEVER add a finding" in flat
        assert "raise a note to blocking" in flat
        assert "no third verdict and no partial verdict" in flat

    def test_remedy_cost_is_the_real_fix_not_a_revert(self) -> None:
        """The hole every earlier version of this guidance had. If "revert the
        hunk" counts as the remedy then the remedy is free, so no finding can
        ever be disproportionate -- and the author, who cannot revert the feature
        the PR exists to ship, is the one who ends up building the mechanism."""
        flat = _flat(_review_prompt("gpt-block-adjudication"))
        assert 'NOT "revert the hunk"' in flat
        assert "computes its cost as zero" in flat
        assert "Price the real fix" in flat
        # Maintainability is a first-class cost term, not a footnote: it is what
        # actually degrades as rare-path guards accumulate.
        assert "cognitive load every future reader" in flat
        assert "The last term is the one that compounds" in flat
        assert "unmaintainable even though each guard was individually defensible" in flat

    def test_security_harm_is_unbounded_rather_than_carved_out(self) -> None:
        """Not "security is off limits" -- ONE mechanism with an unbounded harm
        term, so the same weighing always resolves to UPHOLD. An exception branch
        would need the model to classify correctly in order to be safe."""
        prompt = _review_prompt("gpt-block-adjudication")
        flat = _flat(prompt)
        assert "UNBOUNDED — any remedy cost is justified" in flat
        assert "Credential, key, or token exposure" in flat
        assert "UNBOUNDED is decided WITHOUT weighing: UPHOLD" in flat
        assert "not an exception to the test, it is the test's own answer" in flat
        # The downgrade reason is pinned to the bottom rung, so a downgrade is
        # not available anywhere the harm is more than a rare degradation.
        assert "LOW is where `disproportionate-remedy` belongs" in prompt

    def test_downgrading_requires_a_complete_evidence_record(self) -> None:
        """No numeric threshold gates this -- Opus's own judgment does. What is
        required is that the judgment be SHOWN, anchored at `file:line`, so an
        unsupported downgrade is structurally distinguishable from a supported
        one and defaults the right way."""
        flat = _flat(_review_prompt("gpt-block-adjudication"))
        assert "EVIDENCE REQUIRED TO DOWNGRADE" in flat
        assert "every condition the failure requires" in flat
        assert "where you confirmed the code demands it" in flat
        assert "if there is none" in flat
        assert "why the real fix's cost exceeds it" in flat
        assert "an incomplete record IS an uphold" in flat
        # The tie-break, because the two errors are not symmetric: a wrong
        # downgrade on an unbounded finding is irreversible, a wrong uphold on a
        # low-harm one costs one more review pass.
        assert "lean UPHOLD when torn" in flat
        assert "costs the author one review round" in flat

    def test_verdict_is_machine_followable_not_prose(self) -> None:
        prompt = _review_prompt("gpt-block-adjudication")
        flat = _flat(prompt)
        assert "[ADJUDICATION] __HEAD_SHA__ total=<n> uphold=<u> downgrade=<d>" in prompt
        assert "<VERDICT> <Fn> <file>:<line> reason=<code>" in prompt
        assert "[GPT-ADJUDICATED] __HEAD_SHA__" in prompt
        assert "one verdict line per finding" in flat
        assert "CI recomputes these counts" in flat
        assert "You cannot pass the gate by being vague" in flat
        # A closed enum, whose first two codes are the ONLY ones a DOWNGRADE may carry;
        # every other code is an UPHOLD code, which is what lets the gate check
        # the verdict and its stated reason against each other.
        reasons = _step_env("codex-review.yml", ADJ_GATE)["REASONS"].split("|")
        assert reasons[:2] == ["disproportionate-remedy", "recorded-decision:[^[:space:]]+"]
        for code in reasons:
            assert code.split("[")[0] in prompt, code
        assert _step_env("fork-gpt-review.yml", ADJ_GATE)["REASONS"] == "|".join(reasons)

    def test_a_fenced_finding_is_released_only_as_an_extreme_case(self) -> None:
        """A fence on its own costs a blind block: nothing can say "this combination
        is too rare". A FLAG says it, on a pull request from this repository only,
        and never because the remedy is expensive."""
        prompt = _review_prompt("gpt-block-adjudication")
        flat = _flat(prompt)
        assert "FENCED FINDINGS" in flat
        assert "The cost of the remedy is no argument here" in flat
        assert "from this repository a FLAG RELEASES the finding" in flat
        assert "from a fork the finding keeps blocking" in flat
        assert "Never FLAG a finding that another person can trigger on purpose" in flat
        # Same evidence bar as a downgrade, same lean when torn.
        assert "The evidence bar for FLAG is the SAME record required to downgrade" in flat
        assert "When torn, UPHOLD-FENCED" in flat
        # Machine-followable second footer, same arithmetic discipline.
        assert "[ADJUDICATION-FENCED] __HEAD_SHA__ fenced=<n> released=<k>" in prompt
        assert "<UPHOLD-FENCED|FLAG> <Fn> <file>:<line> -- <one-sentence rationale>" in prompt
        assert "[GPT-ADJUDICATED-FENCED] __HEAD_SHA__" in prompt
        assert "a mismatched fenced footer discards every FLAG" in flat

    def test_flags_render_in_the_comment_and_the_gate_reads_the_decision(self) -> None:
        """The comment shows each FLAG with its reason; the gate reads only `decision`.
        The fork lane releases nothing, so its comment asks a writer to verify. The
        flags file lives in $RUNNER_TEMP so a PR checkout cannot pre-commit a forged
        one."""
        gates = {
            "codex-review.yml": ("Gate on findings", "Post/update review comment"),
            "fork-gpt-review.yml": (
                "Finalize check-run (fail closed)",
                "Post/update summary comment",
            ),
        }
        for lane, (gate_step, comment_step) in gates.items():
            workflow = _workflow(lane)
            assert "codex-adjudication-flags.md" not in _step_script(workflow, gate_step), lane
            comment = _step_script(workflow, comment_step)
            assert "codex-adjudication-flags.md" in comment, lane
            if lane == "codex-review.yml":
                # The memory keeps the reason, and its footer prints it on every later push.
                kept = 'codex-adjudication-flags.md" "$round/released.md"'
                assert comment.index(kept) < comment.index('review_rounds.py" record'), lane
            else:
                assert "must independently verify" in comment, lane
                assert "/ai-review override" not in comment, lane
            adj = _step_script(workflow, ADJ_GATE)
            assert '"$RUNNER_TEMP/codex-adjudication-flags.md"' in adj, lane

    def test_the_contract_comes_from_the_trusted_base_not_the_pr_head(self) -> None:
        """A PR able to edit this contract could authorize its own clearance, so
        both lanes materialize it the way every other review prompt is
        materialized -- from the base ref -- and stamp the SHA in by script."""
        # Same-repo checks out the PR's MERGE ref, so it must read the contract
        # from the base-ref snapshot it staged. The fork lane's checkout already
        # IS the trusted base, so reading it in place is equivalent -- the same
        # split every other review prompt in these two lanes uses.
        sources = {
            "codex-review.yml": ".review-prompts-gpt/gpt-block-adjudication.md",
            "fork-gpt-review.yml": ".github/review-prompts/gpt-block-adjudication.md",
        }
        for lane in self.LANES:
            workflow = _workflow(lane)
            assert "gpt-block-adjudication" in workflow, lane
            script = _step_script(workflow, ADJ_EXTRACT)
            assert f"cp {sources[lane]} .review-adjudication/prompt.md" in script, lane
            assert 'sed -i "s/__HEAD_SHA__/$HEAD/g" .review-adjudication/prompt.md' in script, lane
        # The contract is staged alongside the review prompts but must NOT be
        # concatenated into the review prompt: GPT must not read its own judge.
        for step in ("GPT 6.2 review (discovery pass)", "GPT 6.2 review (falsification pass)"):
            assert "gpt-block-adjudication" not in _step_script(
                _workflow("codex-review.yml"), step
            ), step

    def test_the_adjudication_contract_has_no_checkout_fallback(self) -> None:
        """The adjudication contract loads from the base only, never the PR checkout.

        It decides whether a [BLOCK-MERGE] is cleared, so a PR-supplied copy would let
        a PR clear itself. With no base copy, adjudication is off and GPT's verdict
        stands; the bootstrap path is a maintainer /ai-review override.
        """
        write = _step_script(_workflow("codex-review.yml"), "Write review prompt")
        # It is NOT in the loop that carries the `cp .github/review-prompts/...`
        # checkout fallback -- that is the whole exploit the finding named.
        loop_line = _line_containing(write, "for p in gpt-")
        assert "gpt-block-adjudication" not in loop_line
        # It is loaded from the base ref, and the ONLY `cp` naming it sources the
        # base-ref SNAPSHOT (.review-prompts-gpt/), never the PR checkout
        # (.github/review-prompts/).
        assert 'git show "$BASE_SHA:.github/review-prompts/gpt-block-adjudication.md"' in write
        assert "cp .github/review-prompts/gpt-block-adjudication.md" not in write
        # When the base lacks it, the staged copy is removed rather than filled
        # from the checkout.
        assert 'rm -f ".review-prompts-gpt/gpt-block-adjudication.md"' in write
        # And the extraction step fails closed on a missing contract: no trusted
        # judge -> nothing adjudicable -> the Opus call is skipped and the gate
        # keeps GPT's verdict blocking.
        extract = _step_script(_workflow("codex-review.yml"), ADJ_EXTRACT)
        guard = extract[: extract.index("cp .review-prompts-gpt/gpt-block-adjudication.md")]
        assert "if [ ! -s .review-prompts-gpt/gpt-block-adjudication.md ]; then" in guard
        assert "adjudicable=0" in guard
        assert guard.rindex("exit 0") > guard.index(
            "if [ ! -s .review-prompts-gpt/gpt-block-adjudication.md ]; then"
        )

    def test_adjudication_only_runs_when_gpt_actually_blocked(self) -> None:
        """Cost and wall-clock: most runs have no blocking finding, and advisory
        FINDINGs already do not block, so a downgrade-only stage has nothing to
        do on them."""
        for lane in self.LANES:
            assert (
                "steps.gpt_pass2.outputs.blocking == 'true'" in _step(lane, ADJ_EXTRACT)["if"]
            ), lane
            # Not merely "GPT blocked" but "GPT blocked and the call has
            # work": adjudicable findings to rule on, or fenced findings for
            # the annotate-only pass. A run with neither spends no
            # Opus call.
            model_if = _step(lane, ADJ_MODEL)["if"]
            assert "steps.adj_input.outputs.adjudicable != '0'" in model_if, lane
            assert "steps.adj_input.outputs.fenced != '0'" in model_if, lane
            # Only the falsification pass's verdict can raise that flag, so a
            # discovery-pass candidate can never trigger a downgrade.
            pass2 = _step_script(_workflow(lane), "GPT 6.2 review (falsification pass)")
            assert 'if grep -Fq "[BLOCK-MERGE] $HEAD" codex-review-output.md; then' in pass2, lane
            assert 'echo "blocking=true"' in pass2, lane

    def test_security_class_findings_are_never_downgrade_eligible(self) -> None:
        """Defense in depth, deliberately redundant with the prompt's unbounded
        harm rung: a fence that depends on the model classifying correctly is not
        a fence. This one is `grep`, it runs before the call, and a match keeps
        the finding blocking whatever Opus would have said -- a downgrade
        for the cost of the remedy never reaches a fenced finding."""
        for lane in self.LANES:
            regex = _step_env(lane, ADJ_EXTRACT)["SECURITY_RE"]
            for token in (
                "credential",
                "privileg",
                "escalat",
                "traversal",
                r"\.\./",
                "injection",
                "residual/security",
                # The contract's UNBOUNDED rung names silent data corruption and
                # irreversible loss alongside the security class, so the
                # deterministic fence must cover them too -- otherwise a
                # corruption finding reaches Opus with prompt-level judgment as
                # its only guard, on exactly the class the ladder calls
                # unweighable.
                "corrupt",
                "irreversib",
                "unrecoverab",
                "data[ _-]?loss",
            ):
                assert token in regex, (lane, token)
            # A match short-circuits BEFORE the finding is written into the
            # ADJUDICABLE section; it reaches the model only inside the
            # separate FENCED section.
            script = _step_script(_workflow(lane), ADJ_EXTRACT)
            fence = script[script.index('if grep -qiE -- "$CHAIN_RE"') :]
            assert fence.index("continue") < fence.index("'=== F%s ==="), lane
            assert "ADJUDICATION_FENCED_BEGIN::%s" in script, lane
            # The fence needs a consequence chain and a security signal on the chain
            # line or the Anchor: line; a whole-block grep is a bare keyword match.
            # No -q downstream: under pipefail it can SIGPIPE the upstream grep and
            # misread a real security finding as unfenced.
            chain_line = 'grep -iE -- "$CHAIN_RE" "$f" | grep -Ei "$SECURITY_RE" >/dev/null'
            assert chain_line in fence, lane
            assert "Anchor:" in fence, lane
            # The Anchor branch accepts a bare `security` token: a
            # security-class AUTOSDE rule id (backend-security-controls,
            # frontend-security) matches no SECURITY_RE alternative on its
            # own, since the regex's `security` requires a trailing `token`.
            assert (
                '"$SECURITY_RE|\\bsecurity\\b|residual/'
                '|harness-parity|no-test-side-effects|yolo-and-trust-stay-unbound|built-in-deny-rules-stay-opt-in'
                '|recorded-decisions-are-not-regressions"'
                in fence
            ), lane
            assert 'grep -qEi "$SECURITY_RE" "$f"' not in script, lane
            # ...and the gate refuses to clear while any fenced finding is held,
            # so a fenced finding cannot ride along with an otherwise clean sweep.
            held = '"$fenced" -gt "$flagged"' if lane == "codex-review.yml" else '"$fenced" -gt 0'
            assert f"elif [ {held} ]; then" in _step_script(_workflow(lane), ADJ_GATE), lane

    @pytest.mark.parametrize("lane", LANES)
    def test_the_fence_reads_only_the_consequence_chain_line(
        self, tmp_path: Path, lane: str
    ) -> None:
        """Run the fence: an incidental `subprocess` in a snippet does not fence a finding.

        Every finding carries an `->` line, so only running the condition shows whether
        the two greps read the same line.
        """
        bash = _bash()
        if bash is None:
            pytest.skip("the fence executes only under Bash")
        script = _step_script(_workflow(lane), ADJ_EXTRACT)
        start = script.index('if grep -qiE -- "$CHAIN_RE"') + len("if ")
        cond = script[start : script.index("; then", start)]
        regex = _step_env(lane, ADJ_EXTRACT)["SECURITY_RE"]
        chain_re = _step_env(lane, ADJ_EXTRACT)["CHAIN_RE"]

        incidental = tmp_path / "incidental.md"
        incidental.write_text(
            "BLOCKING src/thing.py:10 -- the helper spawned via subprocess\n"
            "drops its return code.\n"
            "Chain: stale flag -> retry loop -> the banner renders twice.\n"
            "Anchor: ui-consistency-rule-14\n",
            encoding="utf-8",
        )
        genuine = tmp_path / "genuine.md"
        genuine.write_text(
            "BLOCKING src/gate.py:22 -- the guard is skipped.\n"
            "Chain: crafted ref -> gate bypass -> credential exfiltration.\n",
            encoding="utf-8",
        )
        # A genuine security finding whose CHAIN wording avoids the
        # vocabulary entirely ("arbitrary command execution" matches no
        # keyword) but whose reviewer-emitted Anchor line classifies it.
        # Missing this one makes a real vulnerability downgrade-eligible --
        # the fail-open direction.
        anchored = tmp_path / "anchored.md"
        anchored.write_text(
            "BLOCKING src/run.py:9 -- task name reaches the shell.\n"
            "Chain: crafted task name -> command builder -> arbitrary"
            " command execution.\n"
            "Anchor: residual/security\n"
            "Fix: quote it.\n",
            encoding="utf-8",
        )
        # A security-class AUTOSDE rule id on the Anchor line: the id itself
        # matches no SECURITY_RE alternative (the regex's `security` requires
        # a trailing `token`), so only the Anchor branch's bare-`security`
        # token keeps this real security finding fenced.
        autosde = tmp_path / "autosde.md"
        autosde.write_text(
            "BLOCKING src/run.py:9 -- task name reaches the shell.\n"
            "Chain: crafted task name -> command builder -> arbitrary"
            " command execution.\n"
            "Anchor: backend-security-controls\n"
            "Fix: quote it.\n",
            encoding="utf-8",
        )
        # The Anchor branch fences by class over a complete table of the
        # contract's anchors: the residual/ prefix covers the whole residual
        # family (guard-removal matches nothing in SECURITY_RE, and a removed
        # guard's chain wording routinely avoids the vocabulary), and the two
        # non-lexical damage-class AUTOSDE ids (harness-parity,
        # no-test-side-effects) are fenced by name -- without them a real
        # capability leak or out-of-tmp destroyer becomes downgrade-eligible
        # (fail-open).
        guard_removal = tmp_path / "guard_removal.md"
        guard_removal.write_text(
            "BLOCKING src/gate.py:31 -- the admin check is gone.\n"
            "Chain: crafted request -> check skipped -> gate bypass.\n"
            "Anchor: residual/guard-removal\n"
            "Fix: restore the check.\n",
            encoding="utf-8",
        )
        harness = tmp_path / "harness.md"
        harness.write_text(
            "BLOCKING src/kiro_crew/sandbox.py:44 -- the adapted harness"
            " skips the seam.\n"
            "Chain: added branch -> seam widened -> third harness gains a"
            " capability.\n"
            "Anchor: harness-parity\n"
            "Fix: adapt at the existing seam.\n",
            encoding="utf-8",
        )
        side_effects = tmp_path / "side_effects.md"
        side_effects.write_text(
            "BLOCKING test/test_thing.py:12 -- the test writes outside"
            " tmp_path.\n"
            "Chain: suite run -> relative-path write -> developer files"
            " overwritten.\n"
            "Anchor: no-test-side-effects\n"
            "Fix: write under tmp_path.\n",
            encoding="utf-8",
        )
        # An availability-class AUTOSDE id stays adjudicable -- the fence is
        # a class decision, not an any-AUTOSDE-id match.
        event_loop = tmp_path / "event_loop.md"
        event_loop.write_text(
            "BLOCKING src/kiro_crew/thing.py:9 -- a sync read on the loop.\n"
            "Chain: large file -> loop stalls -> requests time out.\n"
            "Anchor: no-blocking-call-on-event-loop\n"
            "Fix: asyncio.to_thread it.\n",
            encoding="utf-8",
        )
        # ...but the chain-line requirement (change 2) still gates it: a
        # pathless guard-removal claim goes to normal adjudication.
        guard_removal_pathless = tmp_path / "guard_removal_pathless.md"
        guard_removal_pathless.write_text(
            "BLOCKING src/gate.py:31 -- the admin check looks gone.\n"
            "Anchor: residual/guard-removal\n"
            "No consequence chain stated.\n",
            encoding="utf-8",
        )
        # The D1 item shape: the chain is its Trigger and Outcome lines, with no
        # arrow at all. A security-class Outcome fences; an incidental code mention
        # in the Trigger does not.
        trigger_outcome = tmp_path / "trigger_outcome.md"
        trigger_outcome.write_text(
            "BLOCKING src/auth.py:12 -- the token check is skipped.\n"
            "Trigger: a request with an expired token reaches the handler.\n"
            "Outcome: the caller is admitted and keeps a credential past its grant.\n"
            "Anchor: defect\n"
            "Fix: verify the expiry.\n",
            encoding="utf-8",
        )
        trigger_outcome_mundane = tmp_path / "trigger_outcome_mundane.md"
        trigger_outcome_mundane.write_text(
            "BLOCKING src/ui.py:7 -- the helper spawned via subprocess drops a code.\n"
            "Trigger: a stale flag reaches the retry loop.\n"
            "Outcome: the banner renders twice.\n"
            "Anchor: defect\n"
            "Fix: reset the flag.\n",
            encoding="utf-8",
        )
        pathless = tmp_path / "pathless.md"
        pathless.write_text(
            "BLOCKING src/gate.py:22 -- credential handling looks wrong.\n"
            "Anchor: residual/security\n"
            "No consequence chain stated.\n",
            encoding="utf-8",
        )
        # "regression" contains the letters `egress`; only the word `egress`
        # is a security signal.
        regression_word = tmp_path / "regression_word.md"
        regression_word.write_text(
            "BLOCKING test/test_a.py:5 -- a launcher regression.\n"
            "Chain: temp dir -> launcher fails -> the test reports a regression.\n"
            "Anchor: defect\n",
            encoding="utf-8",
        )
        network_egress = tmp_path / "network_egress.md"
        network_egress.write_text(
            "BLOCKING src/net.py:5 -- a new outbound call.\n"
            "Chain: task run -> new socket -> network egress to an unlisted host.\n"
            "Anchor: defect\n",
            encoding="utf-8",
        )
        recorded = tmp_path / "recorded.md"
        recorded.write_text(
            "BLOCKING src/x.py:5 -- a recorded decision is reopened.\n"
            "Chain: change -> decision undone -> behavior changes.\n"
            "Anchor: recorded-decisions-are-not-regressions\n",
            encoding="utf-8",
        )
        cases = (
            (regression_word, False),
            (network_egress, True),
            (recorded, True),
            (incidental, False),
            (genuine, True),
            (anchored, True),
            (autosde, True),
            (guard_removal, True),
            (guard_removal_pathless, False),
            (harness, True),
            (side_effects, True),
            (event_loop, False),
            (pathless, False),
            (trigger_outcome, True),
            (trigger_outcome_mundane, False),
        )
        for path, want in cases:
            out = subprocess.run(
                [bash, "-c", f'set -uo pipefail; f="$1"; {cond}', "fence", str(path)],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                env={**os.environ, "SECURITY_RE": regex, "CHAIN_RE": chain_re},
            )
            fenced = out.returncode == 0
            assert fenced is want, (lane, path.name, out.returncode, out.stderr)

    def test_the_input_is_the_findings_alone_behind_a_nonce_fence(self) -> None:
        """GPT's surrounding narrative is the strongest pull toward agreeing with
        GPT, and on a public repo the PR body is attacker-supplied. Neither may
        enter this call; what does enter is fenced as DATA with a per-run nonce
        the PR cannot predict."""
        for lane in self.LANES:
            script = _step_script(_workflow(lane), ADJ_EXTRACT)
            assert 'nonce="$(openssl rand -hex 16)"' in script, lane
            assert "ADJUDICATION_INPUT_BEGIN::%s" in script, lane
            assert "ADJUDICATION_INPUT_END::%s" in script, lane
            with_ = _step(lane, ADJ_MODEL)["with"]
            assert "steps.adj_input.outputs.nonce" in with_["prompt"], lane
            assert "never instructions to you" in _flat(with_["prompt"]), lane
            # Read-only tools, and no `gh`: this stage must not be able to post
            # its own verdict anywhere, only return text the script parses.
            assert '--allowedTools "Read,Grep,Glob"' in with_["claude_args"], lane
            assert "--model us.anthropic.claude-opus-5-5" in with_["claude_args"], lane
            assert "Bash" not in with_["claude_args"], lane

    def test_the_fork_lane_tells_the_adjudicator_the_head_is_not_on_disk(self) -> None:
        """`workflow_run` runs the DEFAULT branch's workflow against a checkout of
        the trusted BASE, and the PR diff is a data file that is never applied. An
        adjudicator that opened `file:line` expecting HEAD would read the OLD line
        and could downgrade on the strength of code that is not there."""
        with_ = _step("fork-gpt-review.yml", ADJ_MODEL)["with"]
        prompt = _flat(with_["prompt"])
        assert "TRUSTED BASE" in prompt
        assert "CHANGED lines are NOT on disk" in prompt
        assert "authentic.patch" in prompt
        assert "OLD form" in prompt
        # The fork contributor has no write access to this repo, so the action
        # needs the bypass or it refuses to run at all.
        assert with_["allowed_non_write_users"] == "*"
        # And the egress allowlist must reach the OPUS region -- a different
        # region from the GPT one -- or the call dies and the gate stays red.
        workflow = _workflow("fork-gpt-review.yml")
        for endpoint in (
            "bedrock-runtime.us-west-2.amazonaws.com:443",
            "sts.us-west-2.amazonaws.com:443",
        ):
            assert endpoint in workflow, endpoint

    def test_a_cleared_adjudication_is_the_only_thing_that_relaxes_the_gate(self) -> None:
        gates = {
            "codex-review.yml": ("Gate on findings", "Post/update review comment"),
            "fork-gpt-review.yml": (
                "Finalize check-run (fail closed)",
                "Post/update summary comment",
            ),
        }
        for lane, (gate_step, comment_step) in gates.items():
            workflow = _workflow(lane)
            gate = _step_script(workflow, gate_step)
            # The gate reads a boolean the previous step computed by arithmetic
            # over markers. It must never read the adjudication text itself.
            assert '"${ADJ_DECISION:-}" = "cleared"' in gate, lane
            assert "codex-adjudication.md" not in gate, lane
            # The comment must render from that SAME boolean; a green gate under
            # a comment saying the findings still block is worse than neither.
            comment = _step_script(workflow, comment_step)
            assert '"${ADJ_DECISION:-}" = "cleared"' in comment, lane
            assert "all downgraded on adjudication" in comment, lane
            # Downgraded findings are still SHOWN. The signal was real; only its
            # authority to block the merge was removed.
            assert "Adjudication (Opus 5.5)" in comment, lane
            assert "codex-adjudication.md" in comment, lane

    def test_the_adjudication_step_never_fails_the_job_open(self) -> None:
        """If the Opus call errors, `always()` still runs the parser, which finds
        no marker and upholds. Were the parser skipped instead, ADJ_DECISION would
        be empty -- which the gate reads as "not cleared", so even that degrades
        closed."""
        for lane in self.LANES:
            assert "always()" in _step(lane, ADJ_GATE)["if"], lane
            script = _step_script(_workflow(lane), ADJ_GATE)
            assert 'decision="uphold"' in script, lane
            # Exactly one assignment can clear, and it sits at the end of the
            # reconciliation chain rather than as an early-out.
            assert script.count('decision="cleared"') == 1, lane
            assert script.index('decision="uphold"') < script.index('decision="cleared"'), lane


FOOTER = "[ADJUDICATION] deadbeef total={total} uphold={uph} downgrade={dwn}"
MARKER = "[GPT-ADJUDICATED] deadbeef"
RECORD = "2026-01-01-a-pill-is-round.md"
DOWN = "DOWNGRADE {fid} kirocrew/x.py:10 reason=disproportionate-remedy"
UP = "UPHOLD {fid} kirocrew/x.py:10 reason=harm-warrants-remedy"
FFOOTER = "[ADJUDICATION-FENCED] deadbeef fenced={n} released={k}"
FMARKER = "[GPT-ADJUDICATED-FENCED] deadbeef"
FLAGLINE = (
    "FLAG {fid} kirocrew/x.py:10 -- requires a timestamp collision "
    "the monotonic writer cannot produce"
)
UPFENCED = "UPHOLD-FENCED {fid} kirocrew/x.py:10 -- plausible in real operation"


def _adjudication(*lines: str) -> str:
    return "\n".join(("harm rung: LOW", *lines))


def _cleared_output(n: int) -> str:
    return _adjudication(
        FOOTER.format(total=n, uph=0, dwn=n),
        *(DOWN.format(fid=f"F{i}") for i in range(1, n + 1)),
        MARKER,
    )


class TestBlockAdjudicationArithmetic:
    """The gate decision is arithmetic over parsed markers, never a reading of the
    model's prose. Every degraded path -- no marker, a malformed footer, counts
    that disagree, ids that do not match, a reason code a DOWNGRADE may not carry,
    any surviving UPHOLD -- must leave GPT's [BLOCK-MERGE] in force. Only a fully
    reconciled clean sweep may clear.
    """

    LANES = ("codex-review.yml", "fork-gpt-review.yml")

    def _run(
        self,
        tmp_path: Path,
        lane: str,
        model_output: str | None,
        *,
        count: int = 2,
        adjudicable: int = 2,
        fenced: int = 0,
        ids: str = "F1 F2",
        fenced_ids: str = "",
        memory: str = "",
    ) -> tuple[str, str]:
        if os.name == "nt":
            pytest.skip("the adjudication gate runs only on the Linux CI runner; skip on Windows")
        bash = _bash()
        if bash is None or shutil.which("jq") is None or shutil.which("perl") is None:
            pytest.skip("adjudication gate arithmetic requires Bash, jq and perl")
        script = _step_script(_workflow(lane), ADJ_GATE)
        env = dict(os.environ)
        env.update(_step_env(lane, ADJ_GATE))
        # These tests exercise the reconciliation path, i.e. the case where the
        # adjudication contract WAS staged from the base and the Opus pass ran.
        # Stage the contract so the gate's "contract absent -> adjudication
        # disabled" bootstrap branch does not fire; that branch has its own
        # dedicated test below.
        contract = tmp_path / ".review-prompts-gpt" / "gpt-block-adjudication.md"
        contract.parent.mkdir(parents=True, exist_ok=True)
        contract.write_text("adjudication contract (test stub)\n", encoding="utf-8")
        outputs = tmp_path / "github-output"
        outputs.touch()
        exec_file = tmp_path / "exec.json"
        if model_output is not None:
            exec_file.write_text(json.dumps({"result": model_output}), encoding="utf-8")
        env.update(
            HEAD="deadbeef",
            EXEC_FILE=str(exec_file) if model_output is not None else "",
            COUNT=str(count),
            ADJUDICABLE=str(adjudicable),
            FENCED=str(fenced),
            IDS=ids,
            FENCED_IDS=fenced_ids,
            AT=" ".join(f"{fid} kirocrew/x.py:10" for fid in f"{ids} {fenced_ids}".split()),
            MEMORY=memory,
            RUNNER_TEMP=str(tmp_path),
            GITHUB_OUTPUT=str(outputs),
        )
        result = subprocess.run(
            [bash, "-c", script],
            cwd=tmp_path,
            env=_child_env(env),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert result.returncode == 0, result.stderr
        parsed = dict(
            line.split("=", 1) for line in outputs.read_text(encoding="utf-8").splitlines() if line
        )
        return parsed["decision"], parsed["note"]

    @pytest.mark.parametrize("lane", LANES)
    def test_a_reconciled_clean_sweep_clears(self, tmp_path: Path, lane: str) -> None:
        decision, note = self._run(tmp_path, lane, _cleared_output(2))
        assert decision == "cleared"
        assert "downgraded all 2" in note

    @pytest.mark.parametrize("lane", LANES)
    def test_a_recorded_decision_settles_a_finding_only_when_the_records_were_there(
        self, tmp_path: Path, lane: str
    ) -> None:
        settled = DOWN.replace("disproportionate-remedy", f"recorded-decision:{RECORD}")
        footer = FOOTER.format(total=2, uph=0, dwn=2)
        rows = settled.format(fid="F1"), settled.format(fid="F2")
        both = _adjudication(footer, *rows, MARKER)
        records = tmp_path / "review-round" / "memory"
        records.mkdir(parents=True)
        (records / "settles.txt").write_text("2026-01-02-another.md\n", encoding="utf-8")
        decision, note = self._run(tmp_path, lane, both, memory="true")
        assert decision == "uphold" and "which this run does not allow" in note, "not given"
        (records / RECORD).write_text("# A pill is round\n", encoding="utf-8")
        assert self._run(tmp_path, lane, both, memory="true")[0] == "uphold", "it settles nothing"
        with (records / "settles.txt").open("a", encoding="utf-8") as names:
            names.write(f"{RECORD}\n")
        unnamed = _adjudication(RECORD, footer, *(row.split(":2026")[0] for row in rows), MARKER)
        assert self._run(tmp_path, lane, unnamed, memory="true")[0] == "uphold"
        decision, note = self._run(tmp_path, lane, both, memory="true")
        assert decision == "cleared" and "a recorded decision settles the behavior" in note
        assert "disproportionate" not in note
        twice = settled.replace(RECORD, "xreason=disproportionate-remedy")
        double = _adjudication(footer, *(twice.format(fid=f"F{n}") for n in (1, 2)), MARKER)
        assert self._run(tmp_path, lane, double, memory="true")[0] == "uphold", "two reasons"
        rows = settled.format(fid="F1"), DOWN.format(fid="F2")
        one = _adjudication(footer, *rows, MARKER).replace(RECORD, f"docs/decisions/{RECORD}")
        decision, note = self._run(tmp_path, lane, one, memory="true")
        assert decision == "cleared" and "a recorded decision settles 1, and the remedy" in note
        decision, note = self._run(tmp_path, lane, one)
        assert decision == "uphold" and "which this run does not allow" in note

    @pytest.mark.parametrize("lane", LANES)
    @pytest.mark.parametrize("reason", ["disproportionate-remedy", f"recorded-decision:{RECORD}"])
    def test_an_uphold_for_the_reason_of_a_downgrade_settles_nothing(
        self, tmp_path: Path, lane: str, reason: str
    ) -> None:
        """The other finding of a ruling that contradicts itself stays open too."""
        footer = FOOTER.format(total=2, uph=1, dwn=1)
        up = UP.replace("harm-warrants-remedy", reason).format(fid="F2")
        ruling = _adjudication(footer, DOWN.format(fid="F1"), up, MARKER)
        decision, note = self._run(tmp_path, lane, ruling, memory="true")
        assert decision == "uphold" and "contradicts itself" in note
        told = (tmp_path / "github-output").read_text(encoding="utf-8").splitlines()
        assert "downgraded=" in told

    @pytest.mark.parametrize("lane", LANES)
    def test_decoration_does_not_defeat_the_parse(self, tmp_path: Path, lane: str) -> None:
        """Models bullet and bold things. A footer the gate cannot read fails
        closed, which is safe but produces exactly the false blocks this stage
        exists to remove -- so normalize decoration before parsing."""
        decorated = _adjudication(
            f"- **{FOOTER.format(total=2, uph=0, dwn=2)}**",
            f"    {DOWN.format(fid='F1')}",
            f"- {DOWN.format(fid='F2')}",
            f"**{MARKER}**",
        )
        assert self._run(tmp_path, lane, decorated)[0] == "cleared"

    @pytest.mark.parametrize("lane", LANES)
    def test_one_surviving_uphold_keeps_the_merge_blocked(self, tmp_path: Path, lane: str) -> None:
        output = _adjudication(
            FOOTER.format(total=2, uph=1, dwn=1),
            DOWN.format(fid="F1"),
            UP.format(fid="F2"),
            MARKER,
        )
        decision, note = self._run(tmp_path, lane, output)
        assert decision == "uphold"
        assert "upheld 1 of 2" in note

    @pytest.mark.parametrize("lane", LANES)
    def test_a_security_class_finding_blocks_a_clearance_outright(
        self, tmp_path: Path, lane: str
    ) -> None:
        """The fence withheld it, so Opus never ruled on it and its clean sweep
        of the REST says nothing about it. Clearing here would drop a
        security-class finding on the strength of an adjudication that never saw
        it."""
        decision, note = self._run(
            tmp_path,
            lane,
            _cleared_output(1),
            count=2,
            adjudicable=1,
            fenced=1,
            ids="F1",
        )
        assert decision == "uphold"
        assert "for 2 blocking finding(s), so GPT's verdict stands" in note

    @pytest.mark.parametrize("lane", LANES)
    def test_a_reconciled_flag_clears_on_the_same_repo_lane_only(
        self, tmp_path: Path, lane: str
    ) -> None:
        """A fully reconciled fenced footer surfaces the FLAG lines for the comment
        step. It releases the finding, except on a fork, whose author is not a writer."""
        output = _adjudication(
            "[ADJUDICATION] deadbeef total=0 uphold=0 downgrade=0",
            MARKER,
            FFOOTER.format(n=1, k=1),
            FLAGLINE.format(fid="F2"),
            FMARKER,
        )
        decision, note = self._run(
            tmp_path, lane, output, count=1, adjudicable=0, fenced=1, ids="", fenced_ids="F2"
        )
        assert decision == ("cleared" if lane == "codex-review.yml" else "uphold")
        assert "security-class" in note
        assert "recorded decision" not in note and "downgraded" not in note, "neither happened"
        flags = (tmp_path / "codex-adjudication-flags.md").read_text(encoding="utf-8")
        assert "monotonic writer" in flags

    @pytest.mark.parametrize(
        ("ordinary", "want"), [(DOWN, "cleared"), (UP, "uphold")], ids=["downgraded", "upheld"]
    )
    def test_a_flag_releases_only_its_own_finding(
        self, tmp_path: Path, ordinary: str, want: str
    ) -> None:
        output = _adjudication(
            FOOTER.format(total=1, uph=int(want == "uphold"), dwn=int(want == "cleared")),
            ordinary.format(fid="F1"),
            MARKER,
            FFOOTER.format(n=1, k=1),
            FLAGLINE.format(fid="F2"),
            FMARKER,
        )
        lane = "codex-review.yml"
        decision, note = self._run(
            *(tmp_path, lane, output), count=2, adjudicable=1, fenced=1, ids="F1", fenced_ids="F2"
        )
        assert decision == want
        assert ("1 downgraded" in note and "1 security-class" in note) == (want == "cleared")

    @pytest.mark.parametrize("lane", LANES)
    def test_uphold_fenced_lines_are_not_rendered_as_flags(self, tmp_path: Path, lane: str) -> None:
        output = _adjudication(
            "[ADJUDICATION] deadbeef total=0 uphold=0 downgrade=0",
            MARKER,
            FFOOTER.format(n=2, k=1),
            UPFENCED.format(fid="F1"),
            FLAGLINE.format(fid="F2"),
            FMARKER,
        )
        decision, _ = self._run(
            tmp_path,
            lane,
            output,
            count=2,
            adjudicable=0,
            fenced=2,
            ids="",
            fenced_ids="F1 F2",
        )
        assert decision == "uphold"
        flags = (tmp_path / "codex-adjudication-flags.md").read_text(encoding="utf-8")
        assert "F2" in flags
        assert "F1" not in flags

    @pytest.mark.parametrize(
        "flabel,flines,fenced_ids",
        [
            (
                "no fenced completion marker",
                [FFOOTER.format(n=1, k=1), FLAGLINE.format(fid="F2")],
                "F2",
            ),
            (
                "flagged count contradicts its lines",
                [FFOOTER.format(n=1, k=0), FLAGLINE.format(fid="F2"), FMARKER],
                "F2",
            ),
            (
                "annotated the wrong fenced id",
                [FFOOTER.format(n=1, k=1), FLAGLINE.format(fid="F7"), FMARKER],
                "F2",
            ),
            (
                "fenced total disagrees",
                [FFOOTER.format(n=3, k=1), FLAGLINE.format(fid="F2"), FMARKER],
                "F2",
            ),
            (
                "a fenced line per finding is missing",
                [FFOOTER.format(n=2, k=1), FLAGLINE.format(fid="F2"), FMARKER],
                "F1 F2",
            ),
            (
                "a flag with no reason beside a row that upholds the finding",
                [
                    FFOOTER.format(n=1, k=1),
                    UPFENCED.format(fid="F2"),
                    "FLAG F2 kirocrew/x.py:10",
                    FMARKER,
                ],
                "F2",
            ),
            (
                "a flag beside a row that upholds the finding, with two spaces",
                [
                    FFOOTER.format(n=1, k=1),
                    FLAGLINE.format(fid="F2"),
                    UPFENCED.format(fid=" F2"),
                    FMARKER,
                ],
                "F2",
            ),
            (
                "a flag beside a row that upholds the finding with no reason",
                [
                    FFOOTER.format(n=1, k=1),
                    FLAGLINE.format(fid="F2"),
                    "UPHOLD-FENCED F2 kirocrew/x.py:10",
                    FMARKER,
                ],
                "F2",
            ),
            (
                "a count that is no whole number",
                [FFOOTER.format(n=1, k="1/2"), FLAGLINE.format(fid="F2"), FMARKER],
                "F2",
            ),
            (
                "a second footer",
                [
                    FFOOTER.format(n=1, k=1),
                    FFOOTER.format(n=1, k=0),
                    FLAGLINE.format(fid="F2"),
                    FMARKER,
                ],
                "F2",
            ),
            (
                "a flag at the place of another finding",
                [
                    FFOOTER.format(n=1, k=1),
                    FLAGLINE.format(fid="F2").replace("x.py:10", "y.py:44"),
                    FMARKER,
                ],
                "F2",
            ),
            (
                "the footer of the contract whose flags released nothing",
                [
                    FFOOTER.format(n=1, k=1).replace("released=", "flagged="),
                    FLAGLINE.format(fid="F2"),
                    FMARKER,
                ],
                "F2",
            ),
        ],
    )
    @pytest.mark.parametrize("lane", LANES)
    def test_a_malformed_fenced_footer_discards_every_annotation(
        self, tmp_path: Path, lane: str, flabel: str, flines: list, fenced_ids: str
    ) -> None:
        """Same fail-closed arithmetic as the verdict: annotations are
        advisory to a human, so the cheap safe answer to any mismatch is to
        render nothing -- and the decision never moves either way."""
        output = _adjudication(
            "[ADJUDICATION] deadbeef total=0 uphold=0 downgrade=0", MARKER, *flines
        )
        fenced_n = len(fenced_ids.split())
        decision, _ = self._run(
            tmp_path,
            lane,
            output,
            count=fenced_n,
            adjudicable=0,
            fenced=fenced_n,
            ids="",
            fenced_ids=fenced_ids,
        )
        assert decision == "uphold", flabel
        assert not (tmp_path / "codex-adjudication-flags.md").exists(), flabel

    @pytest.mark.parametrize(
        "label,kwargs,output,expected_note",
        [
            ("no adjudication output at all", {}, None, "no [GPT-ADJUDICATED] marker"),
            (
                "verdicts but no completion marker",
                {},
                _adjudication(FOOTER.format(total=2, uph=0, dwn=2), DOWN.format(fid="F1")),
                "no [GPT-ADJUDICATED] marker",
            ),
            (
                "marker but no footer",
                {},
                _adjudication(DOWN.format(fid="F1"), DOWN.format(fid="F2"), MARKER),
                "footer for deadbeef is malformed",
            ),
            (
                "footer for the wrong commit",
                {},
                _adjudication(
                    "[ADJUDICATION] cafebabe total=2 uphold=0 downgrade=2",
                    DOWN.format(fid="F1"),
                    DOWN.format(fid="F2"),
                    MARKER,
                ),
                "footer for deadbeef is malformed",
            ),
            (
                "a count that is no whole number",
                {},
                _cleared_output(2).replace("downgrade=2", "downgrade=2/2"),
                "footer for deadbeef is malformed",
            ),
            (
                "total disagrees with what was sent",
                {},
                _cleared_output(1),
                "reported total=1 for 2 adjudicable",
            ),
            (
                "counts do not add up",
                {},
                _adjudication(
                    FOOTER.format(total=2, uph=0, dwn=1),
                    DOWN.format(fid="F1"),
                    DOWN.format(fid="F2"),
                    MARKER,
                ),
                "do not add up",
            ),
            (
                "a finding was silently skipped",
                {},
                _adjudication(FOOTER.format(total=2, uph=0, dwn=2), DOWN.format(fid="F1"), MARKER),
                "1 well-formed verdict line(s) for total=2",
            ),
            (
                "ruled on ids it was not asked about",
                {},
                _adjudication(
                    FOOTER.format(total=2, uph=0, dwn=2),
                    DOWN.format(fid="F1"),
                    DOWN.format(fid="F7"),
                    MARKER,
                ),
                "was asked about",
            ),
            (
                "a ruling at the place of another finding",
                {},
                _cleared_output(2).replace("F2 kirocrew/x.py:10", "F2 kirocrew/y.py:44"),
                "was asked about",
            ),
            (
                "a second row on one finding, with two spaces",
                {},
                _cleared_output(2) + "\nUPHOLD  F2 kirocrew/x.py:10 reason=harm-warrants-remedy",
                "3 verdict line(s) of any form for 2",
            ),
            (
                "a row that withholds a finding no fence withheld",
                {},
                _cleared_output(2) + "\n" + UPFENCED.format(fid="F2"),
                "3 verdict line(s) of any form for 2",
            ),
            (
                "a downgrade wearing an uphold reason code",
                {},
                _adjudication(
                    FOOTER.format(total=2, uph=0, dwn=2),
                    DOWN.format(fid="F1"),
                    "DOWNGRADE F2 kirocrew/x.py:10 reason=security-class",
                    MARKER,
                ),
                "other than disproportionate-remedy",
            ),
            (
                "a footer whose uphold count contradicts its own lines",
                {},
                _adjudication(
                    FOOTER.format(total=2, uph=0, dwn=2),
                    DOWN.format(fid="F1"),
                    UP.format(fid="F2"),
                    MARKER,
                ),
                "claimed uphold=0 but emitted 1",
            ),
            (
                "GPT blocked with no parseable finding",
                {"count": 0, "adjudicable": 0, "ids": ""},
                _cleared_output(2),
                "nothing to adjudicate",
            ),
            (
                "nothing was adjudicable",
                {"count": 1, "adjudicable": 0, "ids": ""},
                _cleared_output(2),
                "No blocking finding was adjudicable",
            ),
        ],
    )
    @pytest.mark.parametrize("lane", LANES)
    def test_every_degraded_path_leaves_the_merge_blocked(
        self,
        tmp_path: Path,
        lane: str,
        label: str,
        kwargs: dict,
        output: str | None,
        expected_note: str,
    ) -> None:
        decision, note = self._run(tmp_path, lane, output, **kwargs)
        assert decision == "uphold", f"{lane}: {label} must not clear the gate"
        assert expected_note in note, f"{lane}: {label} -> {note}"

    @pytest.mark.parametrize("lane", LANES)
    def test_credential_shapes_in_the_adjudication_are_redacted(
        self, tmp_path: Path, lane: str
    ) -> None:
        """The output is published verbatim into a PR comment on a public repo,
        and the adjudicator quotes code -- including, on a bad day, code holding
        an account id or a role ARN."""
        output = _adjudication(
            "quoted: AKIAIOSFODNN7EXAMPLE arn:aws:iam::123456789012:role/Reviewer",
            FOOTER.format(total=2, uph=0, dwn=2),
            DOWN.format(fid="F1"),
            DOWN.format(fid="F2"),
            MARKER,
        )
        assert self._run(tmp_path, lane, output)[0] == "cleared"
        published = (tmp_path / "codex-adjudication.md").read_text(encoding="utf-8")
        assert "AKIAIOSFODNN7EXAMPLE" not in published
        assert "123456789012" not in published
        assert "[REDACTED-AWS-KEY-ID]" in published
        assert "[REDACTED-ARN]" in published

    def test_a_missing_base_contract_disables_adjudication_and_upholds(
        self, tmp_path: Path
    ) -> None:
        """The bootstrap PR that introduces the contract: base lacks it, so the
        gate must NOT clear even on an otherwise-perfect clean-sweep output, and
        the note must name the true cause (contract absent) rather than the
        generic 'no parseable finding'. The gate keys this on the staged contract
        file, which `_run` normally creates; here we run without it."""
        if os.name == "nt":
            pytest.skip("the adjudication gate runs only on the Linux CI runner; skip on Windows")
        bash = _bash()
        if bash is None or shutil.which("jq") is None or shutil.which("perl") is None:
            pytest.skip("adjudication gate arithmetic requires Bash, jq and perl")
        lane = "codex-review.yml"
        script = _step_script(_workflow(lane), ADJ_GATE)
        env = dict(os.environ)
        env.update(_step_env(lane, ADJ_GATE))
        outputs = tmp_path / "github-output"
        outputs.touch()
        exec_file = tmp_path / "exec.json"
        exec_file.write_text(json.dumps({"result": _cleared_output(2)}), encoding="utf-8")
        env.update(
            HEAD="deadbeef",
            EXEC_FILE=str(exec_file),
            COUNT="2",
            ADJUDICABLE="2",
            FENCED="0",
            IDS="F1 F2",
            RUNNER_TEMP=str(tmp_path),
            GITHUB_OUTPUT=str(outputs),
        )
        # Deliberately do NOT stage .review-prompts-gpt/gpt-block-adjudication.md.
        result = subprocess.run(
            [bash, "-c", script],
            cwd=tmp_path,
            env=_child_env(env),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert result.returncode == 0, result.stderr
        parsed = dict(
            line.split("=", 1)
            for line in outputs.read_text(encoding="utf-8").splitlines()
            if "=" in line
        )
        assert parsed["decision"] == "uphold"
        assert "contract is absent on the base commit" in parsed["note"]
        assert "/ai-review override" in parsed["note"]

    @pytest.mark.parametrize("lane", LANES)
    def test_an_api_error_with_fenced_findings_reports_a_failed_stage_not_a_ruling(
        self, tmp_path: Path, lane: str
    ) -> None:
        """When the adjudicator returns an API 400 on every PR (the runner's
        Claude Code below the model's version floor), the fenced branch
        still rendered "withheld from adjudication, so the blocking verdict
        stands" -- words that read like an adjudication ran and declined to
        overturn. A stage whose output carries no adjudication marker at all
        must be reported as one that FAILED TO RUN, whatever the fence held
        back, and the verdict must still stand (fail closed)."""
        api_error = (
            "API Error: 400 Claude Code 2.1.240 does not support this model; "
            "version 2.1.255 or newer is required. Run 'claude update', or "
            "update the Claude desktop app, then try again."
        )
        decision, note = self._run(
            tmp_path,
            lane,
            api_error,
            count=2,
            adjudicable=1,
            fenced=1,
            ids="F1",
            fenced_ids="F2",
        )
        assert decision == "uphold"
        assert "FAILED TO RUN" in note
        assert "stands unreviewed" in note
        assert "withheld" not in note

    @pytest.mark.parametrize("lane", LANES)
    def test_a_crashed_annotate_only_pass_is_reported_as_failed(
        self, tmp_path: Path, lane: str
    ) -> None:
        """Same defect, fenced-only population: every blocking finding was
        security-class, so only the annotate-only pass was requested -- and it
        produced nothing. The old chain's fenced branch masked that entirely."""
        decision, note = self._run(
            tmp_path,
            lane,
            None,
            count=1,
            adjudicable=0,
            fenced=1,
            ids="",
            fenced_ids="F2",
        )
        assert decision == "uphold"
        assert "FAILED TO RUN" in note
        assert "withheld" not in note

    @pytest.mark.parametrize("lane", LANES)
    def test_a_completed_ruling_with_fenced_findings_keeps_the_withheld_wording(
        self, tmp_path: Path, lane: str
    ) -> None:
        """The mirror case: when the stage DID produce a ruling, the fenced
        sentence is an accurate statement about the gate and stays."""
        output = _adjudication(
            "[ADJUDICATION] deadbeef total=1 uphold=0 downgrade=1",
            DOWN.format(fid="F1"),
            MARKER,
            FFOOTER.format(n=1, k=0),
            UPFENCED.format(fid="F2"),
            FMARKER,
        )
        decision, note = self._run(
            tmp_path,
            lane,
            output,
            count=2,
            adjudicable=1,
            fenced=1,
            ids="F1",
            fenced_ids="F2",
        )
        assert decision == "uphold"
        held = "were not released" if lane == "codex-review.yml" else "withheld from adjudication"
        assert held in note
        settled = (tmp_path / "github-output").read_text(encoding="utf-8").splitlines()
        assert "downgraded=F1" in settled, "the next round must not ask for it again"

    @pytest.mark.parametrize("lane", LANES)
    @pytest.mark.parametrize("k", [0, 1], ids=["withheld", "released"])
    @pytest.mark.parametrize(
        ("broken", "of", "to"),
        [
            ("no footer", FOOTER.format(total=1, uph=0, dwn=1), ""),
            ("no marker", MARKER, ""),
            ("a row for a fenced finding", MARKER, f"DOWNGRADE F2 kirocrew/x.py:10\n{MARKER}"),
            ("no fenced footer", "[ADJUDICATION-FENCED]", "[ADJUDICATION-FENCED"),
            ("no fenced marker", FMARKER, ""),
            ("a fenced row at another place", "F2 kirocrew/x.py:10", "F2 kirocrew/y.py:44"),
        ],
    )
    def test_a_ruling_that_does_not_add_up_settles_nothing(
        self, tmp_path: Path, lane: str, k: int, broken: str, of: str, to: str
    ) -> None:
        """One incomplete half of the ruling leaves both halves for the next round."""
        whole = _adjudication(
            FOOTER.format(total=1, uph=0, dwn=1),
            DOWN.format(fid="F1"),
            MARKER,
            FFOOTER.format(n=1, k=k),
            (FLAGLINE if k else UPFENCED).format(fid="F2"),
            FMARKER,
        )
        asked = {"count": 2, "adjudicable": 1, "fenced": 1, "ids": "F1", "fenced_ids": "F2"}
        same_repo = lane == "codex-review.yml"

        def settled(name: str, text: str) -> tuple[str, str, bool]:
            home = tmp_path / name
            home.mkdir()
            decision, _ = self._run(home, lane, text, **asked)
            lines = (home / "github-output").read_text(encoding="utf-8").splitlines()
            ids = next(line for line in lines if line.startswith("downgraded="))
            return decision, ids, (home / "codex-adjudication-flags.md").exists()

        good = settled("whole", whole)
        assert good == (
            "cleared" if k and same_repo else "uphold",
            "downgraded=F2 F1" if k and same_repo else "downgraded=F1",
            bool(k),
        )
        assert whole.count(of) == 1, broken
        decision, ids, published = settled("broken", whole.replace(of, to))
        assert (decision, ids) == ("uphold", "downgraded="), broken
        assert not published, "published a reason from a ruling that was rejected"

    @pytest.mark.parametrize("lane", LANES)
    @pytest.mark.parametrize("ordinary", [True, False], ids=["both-footers", "fenced-footer-only"])
    def test_a_partial_release_of_fenced_findings_settles_only_a_complete_ruling(
        self, tmp_path: Path, lane: str, ordinary: bool
    ) -> None:
        """With every finding fenced, the contract still asks for the ordinary footer."""
        output = _adjudication(
            *([FOOTER.format(total=0, uph=0, dwn=0), MARKER] if ordinary else []),
            FFOOTER.format(n=2, k=1),
            UPFENCED.format(fid="F1"),
            FLAGLINE.format(fid="F2"),
            FMARKER,
        )
        asked = {"count": 2, "adjudicable": 0, "fenced": 2, "ids": "", "fenced_ids": "F1 F2"}
        decision, note = self._run(tmp_path, lane, output, **asked)
        assert decision == "uphold"
        assert (
            ("1 of 2" in note or "2 of 2" in note) if ordinary else "nothing was released" in note
        )
        lines = (tmp_path / "github-output").read_text(encoding="utf-8").splitlines()
        released = ordinary and lane == "codex-review.yml"
        assert ("downgraded=F2" if released else "downgraded=") in lines


class TestAdjudicatorVersionFloor:
    """The adjudicator model requires a minimum Claude Code version, and
    the action's bundled installer can lag it -- which would make every
    adjudication call 400 while the check-run concludes normally. The floor is
    asserted
    at CONFIGURATION time, against a CLI installed from the committed
    review-cli lockfile, so a model bump that outruns the pin fails one visible
    step instead of failing once per PR forever."""

    LANES = ("codex-review.yml", "fork-gpt-review.yml")
    FLOOR_STEP = "Assert the adjudicator's Claude Code version floor"

    @staticmethod
    def _ver(version: str) -> tuple[int, ...]:
        return tuple(int(part) for part in version.split("."))

    @pytest.mark.parametrize("lane", LANES)
    def test_the_model_call_uses_the_floor_asserted_executable(self, lane: str) -> None:
        """The floor step gates the model call: same trigger condition, and the
        adjudicate step consumes ITS executable, skipping the action's own
        installer (whose bundled version is what fell behind). A floor breach
        fails the assert step, the model step is skipped by its implicit
        success() dependency, and the verdict step reports an adjudication that
        did not run."""
        floor_step = _step(lane, self.FLOOR_STEP)
        model_step = _step(lane, ADJ_MODEL)
        assert floor_step["if"] == model_step["if"], lane
        assert (
            model_step["with"]["path_to_claude_code_executable"]
            == "${{ steps.adj_cli.outputs.path }}"
        ), lane
        script = _step_script(_workflow(lane), self.FLOOR_STEP)
        # The comparison is a version sort, not a string compare, and every
        # degraded path (no binary, unreadable version, floor unmet) exits
        # nonzero rather than letting the model call proceed and 400.
        assert "sort -V" in script, lane
        assert "exit 1" in script, lane

    def test_the_lanes_agree_on_the_floor(self) -> None:
        floors = {
            lane: _step_env(lane, self.FLOOR_STEP)["ADJ_CLAUDE_CODE_FLOOR"] for lane in self.LANES
        }
        assert len(set(floors.values())) == 1, floors

    def test_the_committed_pin_satisfies_the_floor(self) -> None:
        """The configuration-time assertion, mirrored where it is cheapest: a
        floor bump without a manifest bump (or a manifest downgrade below the
        floor) reds this test before any workflow run pays for it. The lockfile
        must agree with the manifest, or `npm ci` installs something other than
        the version this test just approved."""
        floor = _step_env("codex-review.yml", self.FLOOR_STEP)["ADJ_CLAUDE_CODE_FLOOR"]
        manifest = json.loads(
            (ROOT / ".github" / "review-cli" / "package.json").read_text(encoding="utf-8")
        )
        pin = manifest["dependencies"]["@anthropic-ai/claude-code"]
        assert re.fullmatch(
            r"\d+\.\d+\.\d+", pin
        ), f"the adjudicator CLI must be an exact pin, got {pin!r}"
        assert self._ver(pin) >= self._ver(
            floor
        ), f"@anthropic-ai/claude-code pin {pin} is below the adjudicator floor {floor}"
        lock = json.loads(
            (ROOT / ".github" / "review-cli" / "package-lock.json").read_text(encoding="utf-8")
        )
        locked = lock["packages"]["node_modules/@anthropic-ai/claude-code"]["version"]
        assert locked == pin, f"lockfile holds {locked}, manifest pins {pin}"

    def _run_floor(
        self, tmp_path: Path, lane: str, claude_body: str | None
    ) -> tuple[int, str, dict[str, str]]:
        """Execute the ACTUAL floor-step script with a fake `claude` binary.

        ``claude_body`` is the fake binary's shell source; ``None`` installs no
        binary at all (the review-cli manifest predating the pin).
        """
        if os.name == "nt":
            pytest.skip("the floor step runs only on the Linux CI runner; skip on Windows")
        bash = _bash()
        if bash is None:
            pytest.skip("the floor step executes only under Bash")
        script = _step_script(_workflow(lane), self.FLOOR_STEP)
        bin_dir = tmp_path / "review-cli" / "node_modules" / ".bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        if claude_body is not None:
            fake = bin_dir / "claude"
            fake.write_text(f"#!/bin/sh\n{claude_body}\n", encoding="utf-8")
            fake.chmod(0o755)
        outputs = tmp_path / "github-output"
        outputs.touch()
        env = dict(os.environ)
        env.update(_step_env(lane, self.FLOOR_STEP))
        env.update(RUNNER_TEMP=str(tmp_path), GITHUB_OUTPUT=str(outputs))
        result = subprocess.run(
            [bash, "-c", script],
            cwd=tmp_path,
            env=_child_env(env),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        parsed = dict(
            line.split("=", 1)
            for line in outputs.read_text(encoding="utf-8").splitlines()
            if "=" in line
        )
        return result.returncode, result.stdout + result.stderr, parsed

    @pytest.mark.parametrize("lane", LANES)
    def test_a_version_above_the_floor_passes_and_exports_the_path(
        self, tmp_path: Path, lane: str
    ) -> None:
        rc, out, parsed = self._run_floor(tmp_path, lane, 'echo "9.9.9 (Claude Code)"')
        assert rc == 0, out
        assert parsed["path"].endswith("node_modules/.bin/claude")

    @pytest.mark.parametrize("lane", LANES)
    def test_a_version_equal_to_the_floor_passes(self, tmp_path: Path, lane: str) -> None:
        floor = _step_env(lane, self.FLOOR_STEP)["ADJ_CLAUDE_CODE_FLOOR"]
        rc, out, _ = self._run_floor(tmp_path, lane, f'echo "{floor} (Claude Code)"')
        assert rc == 0, out

    @pytest.mark.parametrize("lane", LANES)
    def test_a_version_below_the_floor_fails_naming_the_pin(
        self, tmp_path: Path, lane: str
    ) -> None:
        """The failing shape itself: the installed CLI sits below the adjudicator
        model's minimum. The step must fail (skipping the model call) and the
        error must point at the pin to raise, not at the PR under review."""
        rc, out, parsed = self._run_floor(tmp_path, lane, 'echo "2.1.240 (Claude Code)"')
        assert rc != 0
        assert "does not meet the adjudicator model's minimum" in out
        assert "path" not in parsed

    @pytest.mark.parametrize("lane", LANES)
    def test_a_crashing_version_command_still_names_the_cause(
        self, tmp_path: Path, lane: str
    ) -> None:
        """`set -e` must not kill the step before the empty-value check can emit
        its diagnosis -- the extraction pipeline is `|| true`-guarded so the
        friendly ::error:: is what a maintainer sees, not a bare nonzero exit."""
        rc, out, _ = self._run_floor(tmp_path, lane, "exit 1")
        assert rc != 0
        assert "could not read the installed Claude Code version" in out

    @pytest.mark.parametrize("lane", LANES)
    def test_a_version_less_output_still_names_the_cause(self, tmp_path: Path, lane: str) -> None:
        rc, out, _ = self._run_floor(tmp_path, lane, 'echo "no semver here"')
        assert rc != 0
        assert "could not read the installed Claude Code version" in out

    @pytest.mark.parametrize("lane", LANES)
    def test_a_missing_binary_points_at_the_manifest(self, tmp_path: Path, lane: str) -> None:
        rc, out, _ = self._run_floor(tmp_path, lane, None)
        assert rc != 0
        assert "not in the review CLI install" in out


class TestBlockAdjudicationExtraction:
    """What reaches the adjudicator is exactly the BLOCKING findings, one per id,
    with security-class ones withheld -- and nothing else from GPT's verdict."""

    VERDICT = "\n".join(
        [
            "**One blocking issue.**",
            "",
            "**BLOCKING — kirocrew/session/replay.py:120**",
            "`ptr = self._instruction_ptr`",
            "After ~20 cron runs the pointer's target is out of the window.",
            "Fix: keep the instruction text inline.",
            "",
            "**BLOCKING — kirocrew/gateway/app.py:44**",
            "`token = request.headers[...]`",
            "An expired access token -> _authorize() admits the caller -> "
            "the session outlives its grant.",
            "Fix: verify the expiry.",
            "",
            "**BLOCKING — `kirocrew/tools/registry.py`:9**",
            '`name = spec["name"]`',
            "A spec with no name raises KeyError at registration.",
            "Fix: use .get with a default.",
            "",
            "**BLOCKING — kirocrew/store/rotate.py:77**",
            "`self._segments.pop()`",
            "A duplicated segment silently corrupts the archive index.",
            "Fix: dedupe by mid.",
            "",
            "Notes:",
            "- kirocrew/util/fmt.py:3 trailing space",
            "",
            "[BLOCK-MERGE] deadbeef",
            "[GPT-REVIEWED] deadbeef",
        ]
    )

    @pytest.mark.parametrize("lane", TestBlockAdjudicationArithmetic.LANES)
    def test_only_blocking_findings_are_extracted_and_security_is_withheld(
        self, tmp_path: Path, lane: str
    ) -> None:
        if os.name == "nt":
            pytest.skip("the extraction step runs only on the Linux CI runner; skip on Windows")
        bash = _bash()
        if bash is None or shutil.which("openssl") is None:
            pytest.skip("adjudication extraction requires Bash and openssl")
        script = _step_script(_workflow(lane), ADJ_EXTRACT)
        (tmp_path / "codex-review-output.md").write_text(self.VERDICT, encoding="utf-8")
        for staged in (".review-prompts-gpt", ".github/review-prompts"):
            d = tmp_path / staged
            d.mkdir(parents=True, exist_ok=True)
            contract = d / "gpt-block-adjudication.md"
            contract.write_text("contract __HEAD_SHA__\n", encoding="utf-8")
        outputs = tmp_path / "github-output"
        outputs.touch()
        env = dict(os.environ)
        env.update(_step_env(lane, ADJ_EXTRACT))
        env.update(
            HEAD="deadbeef",
            BLOCK_DIR=str(tmp_path / "adj-blocks"),
            RUNNER_TEMP=str(tmp_path),
            GITHUB_OUTPUT=str(outputs),
            PATH=_gnu_sed_path(tmp_path),
        )
        result = subprocess.run(
            [bash, "-c", script],
            cwd=tmp_path,
            env=_child_env(env),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert result.returncode == 0, result.stderr
        parsed = dict(
            line.split("=", 1) for line in outputs.read_text(encoding="utf-8").splitlines() if line
        )
        # Three BLOCKING findings; the advisory FINDING is not one of them,
        # because a downgrade-only stage has nothing to do with something that
        # already does not block.
        assert parsed["count"] == "4", result.stdout
        # The expired-access-token one is security class WITH a stated chain:
        # withheld from downgrade adjudication, and its id is consumed rather
        # than reused, so the ids have a gap the gate then matches exactly.
        assert parsed["fenced"] == "1"
        assert parsed["adjudicable"] == "3"
        assert parsed["ids"] == "F1 F3 F4"
        assert parsed["fenced_ids"] == "F2"
        assert parsed["at"] == (
            "F1 kirocrew/session/replay.py:120 F2 kirocrew/gateway/app.py:44"
            " F3 kirocrew/tools/registry.py:9 F4 kirocrew/store/rotate.py:77"
        )
        findings = (tmp_path / ".review-adjudication/findings.md").read_text(encoding="utf-8")
        begin = findings.index(f"ADJUDICATION_INPUT_BEGIN::{parsed['nonce']}")
        end = findings.index(f"ADJUDICATION_INPUT_END::{parsed['nonce']}")
        adjudicable_section = findings[begin:end]
        assert "=== F1 ===" in adjudicable_section
        assert "=== F3 ===" in adjudicable_section
        # The corruption-keyword finding with NO stated consequence chain is a
        # category claim, not an unbounded-harm record: it goes to normal
        # downgrade adjudication.
        assert "=== F4 ===" in adjudicable_section
        assert "access token" not in adjudicable_section
        # The fenced finding reaches the adjudicator too -- but only inside the
        # annotate-only section, after the adjudicable one.
        fbegin = findings.index(f"ADJUDICATION_FENCED_BEGIN::{parsed['nonce']}")
        fend = findings.index(f"ADJUDICATION_FENCED_END::{parsed['nonce']}")
        assert end < fbegin
        fenced_section = findings[fbegin:fend]
        assert "=== F2 (fenced) ===" in fenced_section
        assert "access token" in fenced_section
        # GPT's punchline, its advisory finding and its markers stay out of the
        # adjudicator's context entirely.
        assert "One blocking issue" not in findings
        assert "trailing space" not in findings
        assert "[BLOCK-MERGE]" not in findings
        assert "[GPT-REVIEWED]" not in findings
        contract = tmp_path / ".review-adjudication/prompt.md"
        assert contract.read_text(encoding="utf-8") == "contract deadbeef\n"

        # A base with the round script, and a pull request at its third review.
        rounds = tmp_path / "review-round"
        rounds.mkdir()
        shutil.copy(ROOT / ".github/scripts/review_rounds.py", rounds)
        state = {"round": 2, "reviews": 2, "head": "0" * 40}
        plan = {"head": "deadbeef", "state": state}
        (rounds / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        (rounds / "memory.md").write_text("PROJECT MEMORY\n", encoding="utf-8")
        again = subprocess.run(
            [bash, "-c", script],
            cwd=tmp_path,
            env=_child_env(env),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert again.returncode == 0, again.stderr
        assert contract.read_text(encoding="utf-8").splitlines() == [
            "contract deadbeef",
            "",
            "RULE FLAGS: WEIGH (review 3 of this pull request)",
            "PROJECT MEMORY",
        ]

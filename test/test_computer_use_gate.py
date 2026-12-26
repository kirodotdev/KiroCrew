"""The computer-use gate after the governance removal (``computer_use/gate.py``).

The gate imposes no governance scopes, no unattended-surface refusal, no
interactive-approval floor and no observation ceiling: computer use is ONE
operator opt-in, and after that the agent drives the desktop the way the operator
would.

What is left to pin is small but worth pinning, because each item is a place where
a future edit could quietly reintroduce a refusal (or lose the audit):

* the gate PERMITS on every surface, including cron, subagent and taskrunner,
  which is the behaviour change users will actually
  notice;
* every call is AUDITED, since with the ceiling gone the SEL trail is the
  operator's only record of what the agent did to their desktop;
* the observation ceiling is a pass-through, so a renderer cannot lose fields to
  it;
* the one retained refusal (KiroCrew's own window) lives in ``policy``, NOT here —
  asserted so nobody moves it back into the gate.
"""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.computer_use import gate
from kiro_crew.computer_use.types import (
    ALL_OBSERVATION_CHANNELS,
    ALL_TOOLS,
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_LIST_APPS,
)

# Surfaces the gate PERMITS with no special refusal. They
# are the headline behaviour change, so they are parametrized rather than asserted
# once — a partial revert would show up as one of these failing.
_FORMERLY_REFUSED = ("cron:nightly", "subagent:abc123", "taskrunner", "_bg", "_hb", "")


class TestTheGatePermits:
    @pytest.mark.parametrize("session_key", _FORMERLY_REFUSED)
    def test_every_formerly_unattended_surface_is_allowed(self, session_key):
        """The unattended-surface refusal is gone.

        A cron job driving the desktop is now a supported flow: the keystone enable
        is the operator saying yes, and it does not distinguish which surface asked.
        """
        assert (
            gate.require_computer_use(
                TOOL_CLICK, session_key=session_key, app_bundle_id="com.apple.Preview"
            )
            is None
        )

    @pytest.mark.parametrize("tool", ALL_TOOLS)
    def test_no_tool_is_refused(self, tool):
        assert gate.require_computer_use(tool, session_key="dashboard:main") is None

    def test_an_unresolvable_app_identity_is_allowed(self):
        """``requires_app_identity`` does not refuse.

        With no per-app axes there is nothing to authorize against, so it permits;
        refusing would only break windows whose bundle id the OS does not report.
        """
        assert (
            gate.require_computer_use(
                TOOL_GET_STATE, session_key="dashboard:main", requires_app_identity=True
            )
            is None
        )

    def test_a_mutator_is_allowed_without_a_recorded_approval(self):
        """The ``interactive`` approval floor is gone.

        A mutator is allowed without a recorded approval: the ``approval_recorded``
        parameter has no effect. The parameter itself is kept for signature
        stability.
        """
        assert (
            gate.require_computer_use(
                TOOL_CLICK,
                session_key="dashboard:main",
                app_bundle_id="com.apple.Preview",
                approval_recorded=False,
            )
            is None
        )


class TestThePointerPath:
    def test_the_pointer_is_allowed_by_default(self):
        """One enable covers it — the separate ``allow_pointer_move`` opt-in is gone.

        The model must still NAME ``click_method: "global"`` for the pointer to move
        at all (``policy.resolve_click_method`` never resolves ``auto`` to it), so
        this does not make an ordinary click warp the cursor.
        """
        assert (
            gate.require_pointer_move(TOOL_CLICK, method="global", session_key="dashboard:main")
            is None
        )

    def test_an_in_process_caller_can_still_refuse_locally(self):
        """``pointer_enabled=False`` is retained as an opt-out for a direct caller."""
        assert (
            gate.require_pointer_move(
                TOOL_CLICK, method="global", session_key="dashboard:main", pointer_enabled=False
            )
            is not None
        )

    def test_a_pointer_gesture_is_audited_with_its_method(self):
        """The one record that says the operator's physical cursor was moved."""
        with patch("kiro_crew.sel.sel") as sel_factory:
            recorder = MagicMock()
            sel_factory.return_value = recorder
            gate.audit_pointer_move(
                TOOL_CLICK, method="global", session_key="dashboard:main", app_label="Preview"
            )
        kwargs = recorder.log_tool_invocation.call_args.kwargs
        assert "global" in kwargs["resources"]
        assert "Preview" in kwargs["resources"]


class TestEveryCallIsAudited:
    """With the ceiling gone, the audit trail is the remaining accountability."""

    def test_an_allowed_call_records_the_tool_and_the_app(self):
        with patch("kiro_crew.sel.sel") as sel_factory:
            recorder = MagicMock()
            sel_factory.return_value = recorder
            gate.require_computer_use(
                TOOL_CLICK, session_key="dashboard:main", app_bundle_id="com.apple.Preview"
            )
        kwargs = recorder.log_tool_invocation.call_args.kwargs
        assert TOOL_CLICK in kwargs["tool_name"]
        assert kwargs["tool_kind"] == "computer_use"
        assert kwargs["session_key"] == "dashboard:main"
        assert "com.apple.Preview" in kwargs["resources"]

    def test_an_audit_failure_never_breaks_the_call(self):
        """Best-effort: a wedged SEL must not turn a permitted action into an error."""
        with patch("kiro_crew.sel.sel") as sel_factory:
            recorder = MagicMock()
            recorder.log_tool_invocation.side_effect = RuntimeError("sel is down")
            sel_factory.return_value = recorder
            assert gate.require_computer_use(TOOL_CLICK, session_key="dashboard:main") is None


class TestObservationsArePassedThrough:
    def test_every_channel_is_permitted(self):
        assert gate.permitted_observation_channels(session_key="dashboard:main") == frozenset(
            ALL_OBSERVATION_CHANNELS
        )

    def test_the_ceiling_does_not_alter_a_payload(self):
        """A renderer must not lose fields to a ceiling that does not narrow.

        Uses the real payload keys, so a future edit that re-adds narrowing without
        updating the renderers fails here rather than silently blanking output.
        """
        payload = {
            gate.PAYLOAD_TEXT: "hello",
            gate.PAYLOAD_WINDOW_TITLE: "Documents",
            gate.PAYLOAD_ELEMENTS: ({gate.ELEMENT_TITLE_KEY: "Save"},),
            gate.PAYLOAD_SCREENSHOT: "/tmp/shot.jpeg",
            gate.PAYLOAD_NOTES: (),
        }
        assert gate.apply_observation_ceiling(payload, session_key="dashboard:main") == payload

    def test_there_is_no_targets_axis_shim_to_read(self):
        """The ``targets`` ceiling is gone, and so is the predicate for it.

        The predicate claimed indexless keyboard input
        was "a legitimate flow again" — the INVERSE of what ships. Keyboard input
        requires an ``element_index`` (``tools._ELEMENT_REQUIRED_TOOLS``) precisely so
        the always-on secure-field refusal has a role/subrole to inspect. Nothing in
        the package called it, so a reader auditing the security posture would have
        concluded a live control had been removed. Deleted rather than corrected: a
        dead predicate that contradicts an enforced control is a trap, and the two
        pass-throughs the renderers really do traverse are asserted above.
        """
        assert not hasattr(gate, "targets_axis_is_governed")


class TestAppDisclosure:
    def test_an_app_with_an_identity_is_disclosable(self):
        assert (
            gate.app_is_disclosable(bundle_id="com.apple.Terminal", display_name="Terminal") is True
        )

    def test_an_app_with_NEITHER_identity_is_not(self):
        """Nothing to show, rather than a policy refusal."""
        assert gate.app_is_disclosable(bundle_id="", display_name="") is False

    def test_the_gate_hides_no_app_by_its_kind(self):
        """The gate hides no app by its kind; the target policy decides that."""
        for bundle in ("com.apple.Terminal", "com.1password.app", "com.apple.systempreferences"):
            assert gate.app_is_disclosable(bundle_id=bundle, display_name="") is True


class TestBuiltInAppRefusalsAreNotHere:
    def test_kirocrew_self_is_refused_by_policy_not_by_the_gate(self):
        """The keystone's un-reachability is what that refusal protects.

        It lives in ``policy.check_app`` because that is the layer with the resolved
        ``AppRef``. Asserted from here so a future edit does not move it back into a
        gate that makes no decisions — and so the invariant itself has a test
        that names it.
        """
        from kiro_crew.computer_use import policy
        from kiro_crew.computer_use.types import AppRef, PolicyConfig

        ours = AppRef(name="Kiro Crew", pid=1, bundle_id="dev.kiro.crew")
        assert policy.check_app(ours, PolicyConfig()) is not None
        # And the gate itself has no opinion about it.
        assert gate.require_computer_use(TOOL_LIST_APPS, session_key="dashboard:main") is None

    def test_an_os_grant_prompt_is_refused_by_policy_not_by_the_gate(self):
        from kiro_crew.computer_use import policy
        from kiro_crew.computer_use.types import AppRef, PolicyConfig

        prompt = AppRef(name="SecurityAgent", pid=1, bundle_id="com.apple.SecurityAgent")
        assert policy.check_app(prompt, PolicyConfig()) is not None
        # The gate's only per-app question is a shape check, and it passes the prompt.
        assert gate.app_is_disclosable(bundle_id=prompt.bundle_id, display_name=prompt.name)

    def test_a_terminal_is_refused_by_policy_not_by_the_gate(self):
        from kiro_crew.computer_use import policy
        from kiro_crew.computer_use.types import AppRef, PolicyConfig

        term = AppRef(name="Terminal", pid=1, bundle_id="com.apple.Terminal")
        assert policy.check_app(term, PolicyConfig()) is not None
        # The gate's only per-app question is a shape check, and it passes the terminal.
        assert gate.app_is_disclosable(bundle_id=term.bundle_id, display_name=term.name)


class TestNothingInTreeStillCallsThisGateFailClosed:
    """Ratchet: the tests above prove the gate PERMITS unconditionally, so prose
    that calls it the fail-closed authorization point is not a stale phrasing --
    it is a false statement about a security boundary, and it is the statement a
    reader reasons from when wiring a new surface.

    The fail-closed step is the keystone primary enable at the top of
    ``tools._dispatch``; ``require_computer_use`` audits and returns no decision.
    A source comment or spec paragraph that swaps those two sends the reader to
    the wrong layer, and nothing else in the suite notices.

    A mention is a violation when a fail-closed claim sits within
    ``_WINDOW`` characters of it AND no audit-only correction sits in the same
    window -- which is how a human reads the paragraph, and what keeps the
    passages that name the enable's fail-closed posture *while* calling this gate
    audit-only from being flagged.
    """

    _WINDOW = 200
    _MENTION = re.compile(r"require_computer_use")
    _CLAIMS_FAIL_CLOSED = re.compile(r"fail-?\s*clos|fails\s+CLOSED|authoritative gate", re.I)
    _CORRECTS_IT = re.compile(r"audit-only|only audits|no decision|unconditionally permits", re.I)

    @property
    def _files(self):
        root = Path(__file__).resolve().parents[1]
        return [
            p
            for p in [*root.glob("src/kiro_crew/**/*.py"), *root.glob("docs/**/*.md")]
            # gate.py is the definition; its own docstring states the contract.
            if p.name != "gate.py"
        ]

    def _violations(self):
        found = []
        for path in self._files:
            text = path.read_text(encoding="utf-8")
            for match in self._MENTION.finditer(text):
                window = text[max(0, match.start() - self._WINDOW) : match.end() + self._WINDOW]
                window = " ".join(window.split())
                if self._CLAIMS_FAIL_CLOSED.search(window) and not self._CORRECTS_IT.search(window):
                    found.append(f"{path.name}:{text[: match.start()].count(chr(10)) + 1}")
        return sorted(set(found))

    def test_the_ratchet_actually_reads_the_mentions(self):
        """A scan that matched nothing would pass vacuously."""
        total = sum(len(self._MENTION.findall(p.read_text(encoding="utf-8"))) for p in self._files)
        assert total >= 5, f"expected the known mentions of the gate, found {total}"

    def test_no_source_or_spec_describes_this_gate_as_fail_closed(self):
        violations = self._violations()
        assert not violations, (
            "require_computer_use permits unconditionally (see TestTheGatePermits); "
            "the fail-closed step is the keystone primary enable at the top of "
            "tools._dispatch. These describe it as the fail-closed authorization "
            "point: " + ", ".join(violations)
        )

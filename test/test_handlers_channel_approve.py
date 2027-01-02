"""Tests for /api/channels/{id}/agents/{aid}/approve handler.

Covers the trust-tier allowlist: channel approval cards offer
``trust_command`` / ``trust_base`` via the shared TrustDropdown. Grants are
derived SERVER-SIDE from the pending approval's canonical shell command, the
client-supplied pattern serves as the consent proof (mismatch fails closed),
and the grants themselves are OPAQUE LITERALS — the exact tier stores the
whole command text (string equality), the base tier stores one shlex-derived
binary name (refused for compound / quoted / env-prefixed commands). No
pattern language exists: every derivation scheme reviewed on this surface
widened scope beyond what the card displayed.
"""

from __future__ import annotations

import asyncio
import json
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web

from kiro_crew.channel import _match_trusted_channel_command
from kiro_crew.dashboard.handlers_channel import api_channel_approve_agent


def _make_agent(pending: bool = True, pending_command: str = "ls /tmp"):
    agent = MagicMock()
    agent.id = "a1"
    agent.session_key = "channel:ch1:a1"
    agent.agent_name = "dev"
    agent._trusted_commands = set()
    agent._trusted_bases = set()
    agent._pending_approval_command = pending_command if pending else ""
    agent._pending_approval_id = "open"
    if pending:
        agent._approval_future = asyncio.get_running_loop().create_future()
    else:
        agent._approval_future = None
    return agent


def _make_channel(agent):
    ch = MagicMock()
    ch.id = "ch1"
    ch.members = {"a1": agent}
    ch.trusted = False
    ch._save = MagicMock()
    return ch


def _make_request(body: dict, claims: dict | None = None):
    request = MagicMock()
    # The claims token auth published for the caller; none by default.
    request.get = (claims or {}).get
    request.match_info = {"id": "ch1", "aid": "a1"}
    request.json = AsyncMock(return_value={"approval_id": "open", **body})
    request.app = {"state": MagicMock()}
    return request


async def _call(body: dict, agent):
    ch = _make_channel(agent)
    request = _make_request(body)
    with (
        patch(
            "kiro_crew.dashboard.handlers_channel._mgr",
            return_value=MagicMock(get=MagicMock(return_value=ch)),
        ),
        patch("kiro_crew.dashboard.handlers_channel.sel", return_value=MagicMock()),
    ):
        resp = await api_channel_approve_agent(request)
    return resp, ch


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"approval_id": "open", "action": "approved"},
        {"approval_id": "open", "action": "rejected", "reason": "Not this command"},
        {"approval_id": "open", "action": "trust"},
    ],
    ids=("approved", "rejected", "trust"),
)
async def test_a_teammate_whose_invite_is_revoked_while_the_body_is_read_answers_nothing(body):
    agent = _make_agent()
    agent._rejection_reason = ""
    ch = _make_channel(agent)
    request = _make_request({})
    invite_live = True

    async def read_body_after_invite_is_revoked(_request):
        nonlocal invite_live
        invite_live = False
        return body

    with (
        patch(
            "kiro_crew.dashboard.handlers_channel._mgr",
            return_value=MagicMock(get=MagicMock(return_value=ch)),
        ),
        patch(
            "kiro_crew.dashboard.handlers_channel._json_object",
            side_effect=read_body_after_invite_is_revoked,
        ),
        patch(
            "kiro_crew.shared_crew.teammate_access.is_shared_crew_teammate",
            return_value=True,
        ),
        patch(
            "kiro_crew.shared_crew.turn_sender.sender_of",
            return_value=("ssm:inv1",),
        ),
        patch(
            "kiro_crew.shared_crew.ssm_invites.is_live",
            side_effect=lambda _invite_id: invite_live,
        ),
        patch("kiro_crew.dashboard.handlers_channel.sel", return_value=MagicMock()),
    ):
        resp = await api_channel_approve_agent(request)

    assert resp.status == 403
    assert json.loads(resp.body)["code"] == "teammate_access_ended"
    assert not agent._approval_future.done()
    assert agent._rejection_reason == ""
    assert agent._trusted_commands == set()
    assert agent._trusted_bases == set()
    assert ch.trusted is False


class TestChannelApproveTrustTiers:
    @pytest.mark.asyncio
    async def test_blanket_trust_survives_an_unstashed_command(self):
        """A card whose bytes were redacted keeps the blanket channel grant.

        ``_stream_task`` stashes no command for such a card, which withholds
        every command-scoped tier. The blanket tier names no command, so the
        card still carries it and the endpoint still records it. The card's own
        label says the bytes are hidden rather than promising allow-once-only.
        """
        agent = _make_agent(pending_command="")
        resp, ch = await _call({"action": "trust"}, agent)
        assert resp.status == 200
        assert ch.trusted is True
        assert agent._approval_future.result() == "trust"
        # Blanket trust is not a command grant; it stores no pattern.
        assert agent._trusted_commands == set()
        assert agent._trusted_bases == set()

    @pytest.mark.asyncio
    async def test_command_tiers_refused_for_the_same_unstashed_card(self):
        """The tiers that DO name bytes stay refused on that same card."""
        for action in ("trust_command", "trust_base"):
            agent = _make_agent(pending_command="")
            resp, ch = await _call({"action": action, "pattern": "ls"}, agent)
            assert resp.status == 400, action
            assert json.loads(resp.body)["code"] == "pattern_underivable", action
            assert ch.trusted is False, action

    @pytest.mark.asyncio
    async def test_trust_command_binds_pending_command_and_approves(self):
        agent = _make_agent(pending_command="grep -r foo .")
        resp, ch = await _call({"action": "trust_command", "pattern": "grep -r foo ."}, agent)
        assert resp.status == 200
        assert json.loads(resp.body)["ok"] is True
        assert agent._trusted_commands == {"grep -r foo ."}
        assert agent._trusted_bases == set()
        # The pending tool is approved — the waiter must proceed, not time out.
        assert agent._approval_future.result() == "approved"
        # Per-command trust NEVER widens to channel-level trust.
        assert ch.trusted is False
        ch._save.assert_not_called()

    @pytest.mark.asyncio
    async def test_stale_card_pattern_is_refused(self):
        """A click on an OLD approval card (its pattern describes a command
        that is not the pending one) must not trust the newer pending
        command."""
        agent = _make_agent(pending_command="rm -rf /data")
        resp, _ = await _call({"action": "trust_command", "pattern": "ls /tmp"}, agent)
        assert resp.status == 400
        assert json.loads(resp.body)["code"] == "approval_superseded"
        assert agent._trusted_commands == set()
        assert not agent._approval_future.done()

    @pytest.mark.asyncio
    async def test_wildcard_client_pattern_never_scopes_the_grant(self):
        """An LLM-authored title like 'Running: *' would make the card send
        pattern='*'; it mismatches the real pending command and fails closed."""
        agent = _make_agent(pending_command="ls /tmp")
        resp, _ = await _call({"action": "trust_command", "pattern": "*"}, agent)
        assert resp.status == 400
        assert json.loads(resp.body)["code"] == "approval_superseded"
        assert agent._trusted_commands == set()

    @pytest.mark.asyncio
    async def test_exact_grant_is_a_literal_not_a_glob(self):
        """Trusting 'rm *.tmp' must trust that literal command text, not
        every 'rm <anything>.tmp' — grants carry no pattern semantics."""
        agent = _make_agent(pending_command="rm *.tmp")
        resp, _ = await _call({"action": "trust_command", "pattern": "rm *.tmp"}, agent)
        assert resp.status == 200
        assert _match_trusted_channel_command("rm *.tmp", agent)
        assert not _match_trusted_channel_command("rm secret.tmp", agent)

    @pytest.mark.asyncio
    async def test_exact_grant_preserves_leading_and_trailing_whitespace(self):
        """The exact tier binds the command bytes the user saw. Trimming in
        the handler would silently change both the consent proof and grant."""
        cmd = "  printf safe  "
        agent = _make_agent(pending_command=cmd)
        resp, _ = await _call({"action": "trust_command", "pattern": cmd}, agent)
        assert resp.status == 200
        assert _match_trusted_channel_command(cmd, agent)
        assert not _match_trusted_channel_command(cmd.strip(), agent)

    @pytest.mark.asyncio
    async def test_matching_is_case_sensitive(self):
        """On POSIX, ./Deploy.sh and ./deploy.sh are different executables."""
        agent = _make_agent(pending_command="./Deploy.sh")
        resp, _ = await _call({"action": "trust_command", "pattern": "./Deploy.sh"}, agent)
        assert resp.status == 200
        assert _match_trusted_channel_command("./Deploy.sh", agent)
        assert not _match_trusted_channel_command("./deploy.sh", agent)

    @pytest.mark.asyncio
    async def test_compound_exact_grant_matches_only_the_identical_pipeline(self):
        """A compound command is granted as ONE opaque literal: the identical
        pipeline auto-approves, but a segment lifted out of its shell context
        does NOT ('cd /tmp/safe && rm target' never licenses a bare
        'rm target' elsewhere)."""
        cmd = "cd /tmp/safe && rm target"
        agent = _make_agent(pending_command=cmd)
        resp, _ = await _call({"action": "trust_command", "pattern": cmd}, agent)
        assert resp.status == 200
        assert _match_trusted_channel_command(cmd, agent)
        assert not _match_trusted_channel_command("rm target", agent)
        assert not _match_trusted_channel_command(f"{cmd} && rm -rf /", agent)

    @pytest.mark.asyncio
    async def test_trust_base_grants_exactly_the_consented_binary(self):
        agent = _make_agent(pending_command="ls /tmp")
        resp, _ = await _call({"action": "trust_base", "pattern": "ls *"}, agent)
        assert resp.status == 200
        assert agent._trusted_bases == {"ls"}
        assert agent._approval_future.result() == "approved"
        # The grant covers other simple ls invocations...
        assert _match_trusted_channel_command("ls -la /var", agent)
        assert _match_trusted_channel_command("ls", agent)
        # ...but never a compound command or a different binary.
        assert not _match_trusted_channel_command("ls /tmp | rm -rf /", agent)
        assert not _match_trusted_channel_command("lsof", agent)
        assert not _match_trusted_channel_command("LS /tmp", agent)

    @pytest.mark.asyncio
    async def test_trust_base_refused_for_compound_commands(self):
        """A compound command has no single base to consent to — a later
        standalone segment would run outside the shell context the user
        read."""
        agent = _make_agent(pending_command="cat /etc/hosts | wc -l")
        resp, _ = await _call({"action": "trust_base", "pattern": "cat *"}, agent)
        assert resp.status == 400
        assert json.loads(resp.body)["code"] == "pattern_underivable"
        assert agent._trusted_bases == set()

    @pytest.mark.asyncio
    async def test_trust_base_refused_for_backslash_paths(self):
        """``.\\deploy.bat`` derives ``.deploy.bat`` under POSIX tokenizing; the
        endpoint must not record a base the user never typed, even from a
        stale card. The exact-command tier still works for the same command."""
        cmd = ".\\deploy.bat --go"
        agent = _make_agent(pending_command=cmd)
        resp, _ = await _call({"action": "trust_base", "pattern": ".deploy.bat *"}, agent)
        assert resp.status == 400
        assert json.loads(resp.body)["code"] == "pattern_underivable"
        assert agent._trusted_bases == set()

        agent = _make_agent(pending_command=cmd)
        resp, _ = await _call({"action": "trust_command", "pattern": cmd}, agent)
        assert resp.status == 200
        assert _match_trusted_channel_command(cmd, agent)

    @pytest.mark.asyncio
    async def test_base_grant_never_matches_a_backslash_spelling(self):
        """``shlex`` drops a backslash, so ``n\\pm`` tokenizes to ``npm``; on
        Windows it runs a different file. A base grant must not cover it."""
        agent = _make_agent(pending_command="npm test")
        agent._trusted_bases.update({"npm", ".deploy.bat"})
        assert _match_trusted_channel_command("npm install", agent) == "base:npm"
        assert _match_trusted_channel_command("n\\pm install", agent) is None
        assert _match_trusted_channel_command(".\\deploy.bat --go", agent) is None
        assert _match_trusted_channel_command(".deploy.bat --go", agent) == "base:.deploy.bat"

    @pytest.mark.asyncio
    async def test_trust_base_refused_for_quoted_executables(self):
        """Naive first-token slicing turned '"./my tool" --safe' into a
        './my'-prefixed grant covering different executables; shlex-aware
        derivation refuses quoted/space-bearing bases outright."""
        agent = _make_agent(pending_command='"./my tool" --safe')
        resp, _ = await _call({"action": "trust_base", "pattern": '"./my *'}, agent)
        assert resp.status == 400
        assert agent._trusted_bases == set()

    @pytest.mark.asyncio
    async def test_trust_base_refused_for_env_assignment_prefix(self):
        """'FOO=bar echo safe' has no unambiguous binary first token — a
        grant keyed on the prefix would cover ANY command run under it."""
        agent = _make_agent(pending_command="FOO=bar echo safe")
        resp, _ = await _call({"action": "trust_base", "pattern": "FOO=bar *"}, agent)
        assert resp.status == 400
        assert agent._trusted_bases == set()

    @pytest.mark.asyncio
    async def test_trust_base_refused_for_subshell_grouping(self):
        """'(rm /tmp/a)' must not yield '(rm' as a trusted binary — a grant
        keyed on it would auto-approve '(rm <anything>)'."""
        agent = _make_agent(pending_command="(rm /tmp/a)")
        resp, _ = await _call({"action": "trust_base", "pattern": "(rm *"}, agent)
        assert resp.status == 400
        assert json.loads(resp.body)["code"] == "pattern_underivable"
        assert agent._trusted_bases == set()

    @pytest.mark.asyncio
    async def test_trust_base_refused_for_carriage_return(self):
        """'\\r' is a shlex word separator but NOT a shell one — the shell
        executes 'ls\\r/bin/true' as one planted relative path while shlex
        reads a trusted 'ls'. A parser differential must have no derivable
        base."""
        agent = _make_agent(pending_command="ls\r/bin/true")
        resp, _ = await _call({"action": "trust_base", "pattern": "ls *"}, agent)
        assert resp.status == 400
        assert json.loads(resp.body)["code"] == "pattern_underivable"
        assert agent._trusted_bases == set()

    @pytest.mark.asyncio
    async def test_trust_base_refused_for_shell_words_and_odd_bases(self):
        """First tokens the shell interprets (or that don't look like a
        binary at all) must have no derivable base: '! false' would grant
        '!', 'time rm x' would grant 'time', '[ -f x ]' would grant '['."""
        for cmd in ("! false", "time rm /tmp/a", "if true", "[ -f /tmp/x ]"):
            agent = _make_agent(pending_command=cmd)
            resp, _ = await _call({"action": "trust_base", "pattern": "*"}, agent)
            assert resp.status == 400, cmd
            assert json.loads(resp.body)["code"] == "pattern_underivable", cmd
            assert agent._trusted_bases == set(), cmd

    @pytest.mark.asyncio
    async def test_trust_base_foreign_base_is_refused(self):
        """A base that is not the pending command's binary is a stale card."""
        agent = _make_agent(pending_command="ls /tmp")
        resp, _ = await _call({"action": "trust_base", "pattern": "rm *"}, agent)
        assert resp.status == 400
        assert json.loads(resp.body)["code"] == "approval_superseded"
        assert agent._trusted_bases == set()

    @pytest.mark.asyncio
    async def test_substitution_command_is_exact_only(self):
        """A substitution-bearing command can be trusted as its exact literal
        text (identical bytes re-approve), but never as a base grant."""
        cmd = "echo $(whoami)"
        agent = _make_agent(pending_command=cmd)
        resp, _ = await _call({"action": "trust_base", "pattern": "echo *"}, agent)
        assert resp.status == 400
        assert json.loads(resp.body)["code"] == "pattern_underivable"
        resp, _ = await _call({"action": "trust_command", "pattern": cmd}, agent)
        assert resp.status == 200
        assert _match_trusted_channel_command(cmd, agent)
        assert not _match_trusted_channel_command("echo $(id)", agent)

    @pytest.mark.asyncio
    async def test_trust_denials_are_sel_audited(self):
        """Every trust refusal must land in the audit trail — an unlogged
        denial hides a stale-card click from the security record."""
        agent = _make_agent(pending_command="rm -rf /data")
        ch = _make_channel(agent)
        request = _make_request({"action": "trust_command", "pattern": "ls /tmp"})
        sel_mock = MagicMock()
        with (
            patch(
                "kiro_crew.dashboard.handlers_channel._mgr",
                return_value=MagicMock(get=MagicMock(return_value=ch)),
            ),
            patch("kiro_crew.dashboard.handlers_channel.sel", return_value=sel_mock),
        ):
            resp = await api_channel_approve_agent(request)
        assert resp.status == 400
        outcomes = [kw.get("outcome") for _, kw in sel_mock.log_tool_invocation.call_args_list]
        assert "trust_pattern_denied" in outcomes

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["trust_command", "trust_base"])
    async def test_missing_pattern_is_a_distinct_400(self, action):
        agent = _make_agent(pending_command="ls /tmp")
        resp, _ = await _call({"action": action}, agent)
        assert resp.status == 400
        assert json.loads(resp.body)["code"] == "pattern_required"
        assert agent._trusted_commands == set()
        assert agent._trusted_bases == set()
        assert not agent._approval_future.done()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["trust_command", "trust_base"])
    async def test_non_shell_pending_tool_is_a_distinct_400(self, action):
        """A pending MCP/non-shell tool has no canonical command to bind to."""
        agent = _make_agent(pending_command="")
        resp, _ = await _call({"action": action, "pattern": "ls *"}, agent)
        assert resp.status == 400
        assert json.loads(resp.body)["code"] == "pattern_underivable"
        assert agent._trusted_commands == set()
        assert agent._trusted_bases == set()
        assert not agent._approval_future.done()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["trust_command", "trust_base"])
    async def test_trust_tier_without_pending_approval_is_400(self, action):
        agent = _make_agent(pending=False)
        resp, _ = await _call({"action": action, "pattern": "ls *"}, agent)
        assert resp.status == 400
        assert json.loads(resp.body)["error"] == "no pending approval"
        assert agent._trusted_commands == set()
        assert agent._trusted_bases == set()


class TestChannelApproveRegression:
    @pytest.mark.asyncio
    async def test_invalid_action_still_400(self):
        agent = _make_agent()
        resp, _ = await _call({"action": "yolo"}, agent)
        assert resp.status == 400
        assert json.loads(resp.body)["error"] == "invalid action"

    @pytest.mark.asyncio
    async def test_approved_resolves_future(self):
        agent = _make_agent()
        resp, ch = await _call({"action": "approved"}, agent)
        assert resp.status == 200
        assert agent._approval_future.result() == "approved"
        assert ch.trusted is False

    @pytest.mark.asyncio
    async def test_rejected_resolves_future(self):
        agent = _make_agent()
        resp, _ = await _call({"action": "rejected"}, agent)
        assert resp.status == 200
        assert agent._approval_future.result() == "rejected"

    @pytest.mark.asyncio
    async def test_trust_sets_channel_trusted_and_saves(self):
        agent = _make_agent()
        resp, ch = await _call({"action": "trust"}, agent)
        assert resp.status == 200
        assert agent._approval_future.result() == "trust"
        assert ch.trusted is True
        ch._save.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("earlier", ["first", None])
@pytest.mark.parametrize("action", ["approved", "rejected", "trust", "trust_command"])
async def test_a_click_on_an_earlier_card_never_answers_the_open_one(action, earlier):
    agent = _make_agent(pending_command="ls /tmp")
    agent._pending_approval_id = "second"
    body = {"action": action, "pattern": "ls /tmp"}
    resp, ch = await _call({**body, "approval_id": earlier}, agent)
    refused = json.loads(resp.body)
    assert resp.status == 400 and refused["code"] == "approval_superseded"
    assert refused["error"] == "no pending approval", "the page shows such a card as over"
    assert not agent._approval_future.done() and ch.trusted is False
    assert agent._trusted_commands == set()
    resp, _ = await _call({**body, "approval_id": "second"}, agent)
    assert resp.status == 200 and agent._approval_future.done()


ACTIONS = ("approved", "rejected", "trust", "trust_command", "trust_base")
GRANT = "kiro_crew.apps.permissions.app_can_manage_session_approvals"


async def _call_as(claims: dict, body: dict, agent, channel_found: bool = True, booting=False):
    """Post *body* as the caller token auth published *claims* for; also the audit log."""
    ch = _make_channel(agent)
    audit = MagicMock()
    with (
        patch(
            "kiro_crew.dashboard.handlers_channel._mgr",
            return_value=MagicMock(get=MagicMock(return_value=ch if channel_found else None)),
            side_effect=web.HTTPServiceUnavailable() if booting else None,
        ),
        patch("kiro_crew.dashboard.handlers_channel.sel", return_value=audit),
        # The owner gate has its own suite (test_owner_or_teammate_route_gates).
        patch(
            "kiro_crew.dashboard.handlers_channel._refuse_non_teammate",
            AsyncMock(return_value=None),
        ),
    ):
        resp = await api_channel_approve_agent(_make_request(body, claims))
    return resp, ch, audit


class TestChannelApproveAppGrant:
    """An app caller answers a channel agent's tool request only with the session
    approval grant, as on the chat-slot approve route; a path grant is not enough."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ACTIONS)
    async def test_app_without_the_grant_is_refused_and_nothing_changes(self, action):
        agent = _make_agent()
        # The pattern each trust tier accepts for the pending "ls /tmp".
        pattern = "ls *" if action == "trust_base" else "ls /tmp"
        # "acme" is not installed, so the real grant read finds no grant.
        resp, ch, audit = await _call_as(
            {"app": "acme"}, {"action": action, "pattern": pattern}, agent
        )
        assert resp.status == 403
        answer = json.loads(resp.body)
        assert answer["code"] == "session_approval_not_granted"
        assert answer["cause"] == "unavailable"
        assert not agent._approval_future.done()
        assert ch.trusted is False
        ch._save.assert_not_called()
        assert agent._trusted_commands == set()
        assert agent._trusted_bases == set()
        audit.log_api_access.assert_called_once_with(
            caller="acme",
            operation="channels.approve_agent",
            outcome="denied",
            source="app_isolation",
            resources="",
            error="session approval permission not granted",
        )

    @pytest.mark.asyncio
    async def test_app_without_the_grant_is_refused_whether_or_not_the_channel_exists(self):
        resp, _, _ = await _call_as(
            {"app": "acme"}, {"action": "approved"}, _make_agent(), channel_found=False
        )
        assert resp.status == 403
        assert json.loads(resp.body)["code"] == "session_approval_not_granted"

    @pytest.mark.asyncio
    async def test_the_grant_refusal_comes_before_the_boot_time_503(self):
        """While the dashboard boots the route answers 503; an app with no grant is
        still refused first, with its audit row. Other callers get the 503."""
        resp, _, audit = await _call_as({"app": "acme"}, {}, _make_agent(), booting=True)
        assert resp.status == 403
        audit.log_api_access.assert_called_once()
        with pytest.raises(web.HTTPServiceUnavailable):
            await _call_as({"app": ""}, {}, _make_agent(), booting=True)

    @pytest.mark.asyncio
    async def test_grant_removed_while_the_body_arrives_is_refused(self):
        agent = _make_agent()
        with patch(GRANT, side_effect=[True, False]):
            resp, ch, audit = await _call_as({"app": "acme"}, {"action": "trust"}, agent)
        assert resp.status == 403
        assert not agent._approval_future.done()
        assert ch.trusted is False
        # The first read let it in; the second, after the body, refused it.
        outcomes = [c.kwargs["outcome"] for c in audit.log_api_access.call_args_list]
        assert outcomes == ["allowed", "denied"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["approved", "trust"])
    async def test_app_with_the_grant_answers_as_before(self, action):
        agent = _make_agent()
        with patch(GRANT, return_value=True):
            resp, ch, audit = await _call_as({"app": "acme"}, {"action": action}, agent)
        assert resp.status == 200
        assert agent._approval_future.result() == action
        assert ch.trusted is (action == "trust")
        # One row names the app and the grant that let it in.
        audit.log_api_access.assert_called_once_with(
            caller="acme",
            operation="channels.approve_agent",
            outcome="allowed",
            source="app_isolation",
            resources="permissions.sessionApproval",
            error="",
        )

    @pytest.mark.asyncio
    async def test_app_with_the_grant_is_audited_even_when_the_channel_is_unknown(self):
        with patch(GRANT, return_value=True):
            resp, _, audit = await _call_as(
                {"app": "acme"}, {"action": "approved"}, _make_agent(), channel_found=False
            )
        assert resp.status == 404
        audit.log_api_access.assert_called_once()
        assert audit.log_api_access.call_args.kwargs["outcome"] == "allowed"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("claims", [{"app": ""}, {}, {"app": None}])
    async def test_a_caller_with_no_app_claim_is_never_asked_for_the_grant(self, claims):
        """A caller that carries no app claim is not an app caller."""
        agent = _make_agent()
        with patch(GRANT) as grant:
            resp, ch, _ = await _call_as(claims, {"action": "trust"}, agent)
        assert resp.status == 200
        assert agent._approval_future.result() == "trust"
        assert ch.trusted is True
        grant.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("granted", [True, False])
    async def test_an_audit_fault_does_not_change_the_answer(self, granted):
        agent = _make_agent()
        audit = MagicMock()
        audit.log_api_access.side_effect = RuntimeError("audit sink down")
        with (
            patch(GRANT, return_value=granted),
            patch("kiro_crew.dashboard.handlers_channel.sel", return_value=audit),
            patch(
                "kiro_crew.dashboard.handlers_channel._mgr",
                return_value=MagicMock(get=MagicMock(return_value=_make_channel(agent))),
            ),
            patch(
                "kiro_crew.dashboard.handlers_channel._refuse_non_teammate",
                AsyncMock(return_value=None),
            ),
        ):
            resp = await api_channel_approve_agent(
                _make_request({"action": "approved"}, {"app": "acme"})
            )
        assert resp.status == (200 if granted else 403)
        assert agent._approval_future.done() is granted

    @pytest.mark.asyncio
    @pytest.mark.parametrize("granted", [True, False])
    @pytest.mark.parametrize("warm", [True, False])
    async def test_a_log_that_did_not_warm_is_written_off_the_event_loop(self, warm, granted):
        """A log whose start failed reads files on its first write; a warm one only enqueues."""
        agent = _make_agent()
        loop_thread = threading.get_ident()
        audit = MagicMock()
        reached_on = []

        def log():
            reached_on.append(threading.get_ident())
            return audit

        with (
            patch(GRANT, return_value=granted),
            patch("kiro_crew.sel.sel_is_warm", return_value=warm),
            patch("kiro_crew.dashboard.handlers_channel.sel", log),
            patch(
                "kiro_crew.dashboard.handlers_channel._mgr",
                return_value=MagicMock(get=MagicMock(return_value=_make_channel(agent))),
            ),
            patch(
                "kiro_crew.dashboard.handlers_channel._refuse_non_teammate",
                AsyncMock(return_value=None),
            ),
        ):
            resp = await api_channel_approve_agent(
                _make_request({"action": "approved"}, {"app": "acme"})
            )
        assert resp.status == (200 if granted else 403)
        # The one row is written before the answer returns, on the loop only when warm.
        audit.log_api_access.assert_called_once()
        assert [thread == loop_thread for thread in reached_on] == [warm]

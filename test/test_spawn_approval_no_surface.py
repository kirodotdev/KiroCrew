"""A spawn approval nobody can answer is refused up front, not held until the reaper.

When none of the auto-approve rungs in ``subagent_manager/admission.py`` match,
the gate raises an interactive prompt, and the host's own surfaces for it are a
Slack owner DM and an attached dashboard user. With neither, the approval
callback raises ``SpawnApprovalUnreachable`` where it would have parked, and the
spawn gate turns that into an immediate refusal; otherwise the run would sit at
``turn 0`` until the reaper killed it. Channel-side delivery is covered in
``test_spawn_approval_delivery.py``.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT
from kiro_crew.subagent import (
    HostSpawnDecision,
    SpawnApprovalUnreachable,
    SubagentManager,
    _injection_notice_outcome,
)

PERSON_SAID_NO = (
    "The person rejected the start of this sub-agent. It did not run. Do not start it, "
    "or another sub-agent for the same work, again unless the person asks for it."
)

pytestmark = pytest.mark.usefixtures("healthy_host_memory")


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers):
    """Every manager built here is closed at teardown; the body is in ``conftest``."""


# Manager-level doubles (same posture as test_subagent_spawn_approval_parked)


def _mock_sessions() -> MagicMock:
    """SessionManager double with a DEFAULT install's posture: no session trust."""
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    provider = AsyncMock()
    provider.start = AsyncMock()
    provider.shutdown = AsyncMock()
    provider.context_usage_pct = lambda: 0.0

    async def _empty_stream(*_args: object, **_kwargs: object):  # type: ignore[no-untyped-def]
        return
        yield  # noqa: unreachable — makes this an async generator

    provider.stream = MagicMock(side_effect=lambda *a, **kw: _empty_stream())
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.record_success = MagicMock()
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    sessions.get_approval_policy = MagicMock(return_value="ask")
    return sessions


def _mock_ctx_builder() -> MagicMock:
    """ContextBuilder double with the default hooks posture (every rung off)."""
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("built_message", None))
    ctx.hooks.on_tool_call = MagicMock()
    ctx.hooks.auto_approve_subagent_spawn = False
    return ctx


def _manager(approval, on_done=None) -> SubagentManager:  # type: ignore[no-untyped-def]
    return SubagentManager(
        sessions=_mock_sessions(),
        ctx_builder=_mock_ctx_builder(),
        on_spawn_approval=approval,
        on_done=on_done,
        is_yolo=lambda: False,
    )


async def _settle(mgr: SubagentManager, info) -> None:  # type: ignore[no-untyped-def]
    """Let the approval task run to its terminal state."""
    for _ in range(50):
        if info.done:
            return
        await asyncio.sleep(0)


async def _unreachable(_rid: str, _desc: str, _parent: str = "") -> bool:
    """Approval callback with nowhere to raise the prompt."""
    raise SpawnApprovalUnreachable("spawn:test")


async def _declined(_rid: str, _desc: str, _parent: str = "") -> bool:
    """Approval callback a human answered with "no"."""
    return False


class _ParkedApproval:
    """Approval callback that parks until released — a prompt that WAS delivered."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.calls = 0

    async def __call__(self, _rid: str, _desc: str, _parent: str = "") -> bool:
        self.calls += 1
        await self.gate.wait()
        return True


class TestUnansweredablePromptIsRefusedNow:
    """A prompt nobody received ends the spawn now instead of waiting for the reaper."""

    @pytest.mark.asyncio
    async def test_refusal_is_immediate_and_actionable(self) -> None:
        """The refusal is terminal and distinct from a human decline."""
        mgr = _manager(_unreachable)
        info = mgr.spawn("Return only the result of 1+1", parent_session_key="telegram:1")
        assert info is not None
        await _settle(mgr, info)

        assert info.done is True, "the spawn must not be left registered and waiting"
        assert "no surface could show the approval prompt" in info.error
        # Actionable for the agent means "who to ask", not "which key to flip" --
        # see the security ratchet below for why.
        assert "ask the operator" in info.error.lower()

    @pytest.mark.asyncio
    async def test_the_refusal_quotes_the_raiser_on_which_surface_was_missing(self) -> None:
        """The gate owns the rungs; the raiser owns the surfaces.

        Keeping the split is what stops the sentence going stale when a channel
        learns to deliver the prompt itself — the gate never names a surface it
        does not know about.
        """

        async def _named(_r: str, _d: str, _p: str = "") -> bool:
            raise SpawnApprovalUnreachable("no carrier pigeon is attached")

        mgr = _manager(_named)
        info = mgr.spawn("Return only the result of 1+1")
        assert info is not None
        await _settle(mgr, info)
        assert "no carrier pigeon is attached" in info.error

    @pytest.mark.asyncio
    async def test_a_bare_signal_still_reads_as_a_sentence(self) -> None:
        """A raiser that supplies no detail must not produce "()" in the prose."""

        async def _bare(_r: str, _d: str, _p: str = "") -> bool:
            raise SpawnApprovalUnreachable()

        mgr = _manager(_bare)
        info = mgr.spawn("Return only the result of 1+1")
        assert info is not None
        await _settle(mgr, info)
        assert "()" not in info.error
        assert "no interactive surface is attached" in info.error

    @pytest.mark.asyncio
    async def test_refusal_releases_the_slot(self) -> None:
        """A refused spawn must not hold a concurrency slot, or the next one queues."""
        mgr = _manager(_unreachable)
        info = mgr.spawn("Return only the result of 1+1")
        assert info is not None
        await _settle(mgr, info)
        assert mgr.count == 0

    @pytest.mark.asyncio
    async def test_refusal_reaches_the_caller(self) -> None:
        """The calling agent learns by completion event, so it must be announced."""
        seen: list[object] = []

        async def _on_done(info) -> None:  # type: ignore[no-untyped-def]
            seen.append(info)

        mgr = _manager(_unreachable, on_done=_on_done)
        info = mgr.spawn("Return only the result of 1+1")
        assert info is not None
        await _settle(mgr, info)
        for _ in range(20):
            if seen:
                break
            await asyncio.sleep(0)
        assert seen and seen[0] is info

    @pytest.mark.asyncio
    async def test_refusal_is_audited_with_its_own_reason(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        """An auditor must be able to separate a decline from an undeliverable prompt.

        ``outcome`` keeps its existing value on purpose — this IS a rejection —
        so the distinguishing fact has to be in the metadata.
        """
        import kiro_crew.subagent as subagent_mod

        calls: list[dict] = []
        recorder = MagicMock()
        recorder.log_tool_invocation = MagicMock(side_effect=lambda **kw: calls.append(kw))
        monkeypatch.setattr(subagent_mod, "sel", lambda: recorder)

        mgr = _manager(_unreachable)
        info = mgr.spawn("Return only the result of 1+1")
        assert info is not None
        await _settle(mgr, info)

        rejects = [c for c in calls if c.get("outcome") == "rejected"]
        assert rejects, f"no rejection was audited: {calls!r}"
        assert (rejects[-1].get("metadata") or {}).get("reason") == "no_approval_surface"

    @pytest.mark.asyncio
    async def test_it_says_so_in_the_log(self, caplog) -> None:  # type: ignore[no-untyped-def]
        """An operator grepping for the run id finds the cause, not just the effect.

        Captured at the root logger: the coordinators are rebound onto
        ``kiro_crew.subagent``'s namespace (``bind_component_globals``), so the
        record is emitted under that name rather than under ``admission``.
        """
        mgr = _manager(_unreachable)
        with caplog.at_level(logging.WARNING):
            info = mgr.spawn("Return only the result of 1+1")
            assert info is not None
            await _settle(mgr, info)
        keyed = [r.getMessage() for r in caplog.records if info.id in r.getMessage()]
        assert keyed, f"no log record names run {info.id}"
        assert any("surface" in m for m in keyed), keyed

    @pytest.mark.asyncio
    async def test_the_operator_log_names_every_rung(self, caplog) -> None:  # type: ignore[no-untyped-def]
        """The how-to has an audience, and it is the human reading the logs.

        Every rung that would have admitted this spawn must be somewhere, or the
        refusal tells an operator on a channel nothing they can act on. It goes
        in the log rather than in ``info.error`` for the reason the ratchet below
        records.
        """
        mgr = _manager(_unreachable)
        with caplog.at_level(logging.WARNING):
            info = mgr.spawn("Return only the result of 1+1")
            assert info is not None
            await _settle(mgr, info)
        logged = " ".join(r.getMessage() for r in caplog.records if info.id in r.getMessage())
        for rung in (
            'approval_mode="auto"',
            "Trust",
            "hooks.auto_approve_subagent_spawn",
            "hooks.auto_approve_sources",
        ):
            assert rung in logged, f"operator log does not name {rung!r}: {logged!r}"

    @pytest.mark.asyncio
    async def test_the_agent_facing_refusal_carries_no_bypass_recipe(self) -> None:
        """The refusal must not teach the agent how to remove its own gate.

        ``info.error`` reaches the calling agent as
        a completion event -- automation input -- and two of the four rungs are
        ``config.json`` edits. ``security.py`` records that ``config.json`` is
        "writable by any auto-approved agent shell", so naming those keys here
        hands the party this gate CONSTRAINS the recipe for removing it: an
        unattended or prompt-injected agent hits the refusal, follows the
        instruction, and the human spawn-approval gate is gone with nobody ever
        having seen a prompt.

        The operator still gets the full how-to (test above); this pins that the
        agent does not.
        """
        mgr = _manager(_unreachable)
        info = mgr.spawn("Return only the result of 1+1")
        assert info is not None
        await _settle(mgr, info)
        for followable in (
            "config.json",
            "hooks.auto_approve_subagent_spawn",
            "hooks.auto_approve_sources",
            'approval_mode="auto"',
        ):
            assert (
                followable not in info.error
            ), f"agent-facing refusal leaks a self-grant recipe: {followable!r}"


class TestTheOtherTwoOutcomesAreUnchanged:
    """The refusal must not swallow a human decline, nor a prompt that landed."""

    @pytest.mark.asyncio
    async def test_a_human_decline_is_a_neutral_stop(self) -> None:
        mgr = _manager(_declined)
        info = mgr.spawn("Return only the result of 1+1")
        assert info is not None
        await _settle(mgr, info)
        assert info.done is True
        assert (info.outcome, info.start_rejected, info.error) == ("stopped", True, "")
        assert info.error_code == "", "a decline is a decision, not a misconfiguration"

    @pytest.mark.asyncio
    async def test_the_parent_is_told_the_person_said_no_and_not_to_start_another(self) -> None:
        """Red before: the event read ``failed`` / ``Error: spawn rejected``, and the parent
        started another sub-agent for the same work."""
        from kiro_crew.slack import gateway

        mgr = _manager(_declined)
        info = mgr.spawn("Return only the result of 1+1")
        assert info is not None
        await _settle(mgr, info)

        report = gateway._compose_subagent_completion(info, _flush_only=False)
        assert f"Agent `{info.id}` stopped: the person rejected its start" in report.announce
        assert "Do not start it, or another sub-agent for the same work" in report.announce
        assert "failed" not in report.announce and "Error:" not in report.announce
        assert report.sub_meta["outcome"] == "stopped"
        assert report.sub_meta["startRejected"] is True
        assert _injection_notice_outcome(info) == PERSON_SAID_NO

    @pytest.mark.asyncio
    async def test_a_no_nobody_gave_still_reads_as_a_failure(self) -> None:
        """A closed window or a callback that raised is not the person's answer."""
        from kiro_crew.slack import gateway

        async def _expired(_r: str, _d: str, _p: str = "") -> HostSpawnDecision:
            return HostSpawnDecision(False, DENY_CAUSE_APPROVAL_TIMEOUT)

        async def _raises(_r: str, _d: str, _p: str = "") -> bool:
            raise RuntimeError("approval service down")

        for callback in (_expired, _raises, _unreachable):
            mgr = _manager(callback)
            info = mgr.spawn("Return only the result of 1+1")
            assert info is not None
            await _settle(mgr, info)
            assert (info.outcome, info.start_rejected) == ("failed", False)
            report = gateway._compose_subagent_completion(info, _flush_only=False)
            assert "failed" in report.announce and "The person rejected" not in report.announce

    @pytest.mark.asyncio
    async def test_a_delivered_prompt_still_waits_for_its_answer(self) -> None:
        """The 1800s deadline is still correct when a surface DID receive the prompt."""
        approval = _ParkedApproval()
        mgr = _manager(approval)
        try:
            info = mgr.spawn("Return only the result of 1+1")
            assert info is not None
            for _ in range(20):
                await asyncio.sleep(0)
            assert approval.calls == 1
            assert info.done is False
            assert info._awaiting_approval is True
            assert mgr.count == 1
        finally:
            approval.gate.set()
            for t in list(mgr._tasks.values()):
                t.cancel()
            await asyncio.sleep(0)


# The probe, and the callback that consults it


def _probe(state: object, *, slack: object = MagicMock()) -> bool:
    """Run ``_dashboard_client_attached`` against a hand-built gateway."""
    from kiro_crew.slack.gateway import GatewayOrchestrator

    fake = SimpleNamespace(slack=slack, _owner_id="U123", dashboard_state=state)
    return GatewayOrchestrator._dashboard_client_attached(fake)  # type: ignore[arg-type]


def _hub_count(sockets: list[dict]) -> int:
    """Run the real ``dashboard_user_ws_count`` over hand-built sockets."""
    from kiro_crew.dashboard.websocket_hub import WebSocketHub

    class _Sock:
        def __init__(self, *, closed: bool, dashboard_user: bool) -> None:
            self.closed = closed
            self._d = {"_is_dashboard_user": dashboard_user}

        def get(self, key: str, default: object = None) -> object:
            return self._d.get(key, default)

    owner = SimpleNamespace(
        _ws_clients=[
            _Sock(closed=s.get("closed", False), dashboard_user=s["dashboard_user"])
            for s in sockets
        ]
    )
    hub = WebSocketHub.__new__(WebSocketHub)
    object.__setattr__(hub, "_owner", owner)
    return WebSocketHub.dashboard_user_ws_count(hub)


class TestDashboardUserSocketCount:
    """Only a dashboard USER's socket is somebody who could answer.

    An app token registers on ``/api/ws`` as well, with
    ``_is_dashboard_user`` False, and the broadcast chokepoint
    (``_ws_client_allowed``) sends it an owner-surface frame only if its manifest
    declared that event — so counting it reports a surface that received nothing,
    which is the same Slack defect in a second location.
    """

    def test_an_app_token_socket_does_not_count(self) -> None:
        assert _hub_count([{"dashboard_user": False}]) == 0

    def test_a_dashboard_user_socket_counts(self) -> None:
        assert _hub_count([{"dashboard_user": True}]) == 1

    def test_an_app_socket_beside_a_dashboard_user_does_not_inflate_the_count(self) -> None:
        assert _hub_count([{"dashboard_user": False}, {"dashboard_user": True}]) == 1

    def test_a_closed_socket_does_not_count(self) -> None:
        """The registry prunes lazily, on the next broadcast."""
        assert _hub_count([{"dashboard_user": True, "closed": True}]) == 0


class TestDashboardClientProbe:
    """What counts as a client that could answer the prompt."""

    @pytest.mark.parametrize(
        "clients, expected",
        [
            pytest.param(0, False, id="test_no_attached_client_is_no_surface"),
            pytest.param(1, True, id="test_an_attached_client_is_a_surface"),
        ],
    )
    def test_the_client_count_decides(self, clients: int, expected: bool) -> None:
        state = MagicMock()
        state.dashboard_user_ws_count = MagicMock(return_value=clients)
        assert _probe(state) is expected

    def test_the_probe_asks_for_dashboard_users_not_every_socket(self) -> None:
        """A raw ``ws_client_count`` would count an app token as a human."""
        state = MagicMock()
        state.dashboard_user_ws_count = MagicMock(return_value=0)
        state.ws_client_count = MagicMock(return_value=7)
        assert _probe(state) is False
        state.ws_client_count.assert_not_called()

    def test_a_configured_slack_owner_dm_does_not_make_it_reachable(self) -> None:
        """The probe's one call site is reached only AFTER Slack has had its turn.

        A Slack term here reports a surface that demonstrably did not receive the
        prompt (never configured, or posting to it raised), which would park the
        spawn on a prompt nobody sees. Both a configured and an absent Slack must
        therefore read the same.
        """
        state = MagicMock()
        state.dashboard_user_ws_count = MagicMock(return_value=0)
        assert _probe(state, slack=MagicMock()) is False
        assert _probe(state, slack=None) is False

    def test_no_dashboard_state_is_no_surface(self) -> None:
        assert _probe(None) is False

    def test_an_unreadable_client_count_is_treated_as_attached(self) -> None:
        """Fail toward today's behaviour: a broken probe must not refuse a spawn."""
        state = MagicMock()
        state.dashboard_user_ws_count = MagicMock(side_effect=RuntimeError("boom"))
        assert _probe(state) is True


def _callback(  # type: ignore[no-untyped-def]
    monkeypatch,
    *,
    clients: int,
    raise_when_unreachable: bool,
    slack: object = None,
    hooks: dict | None = None,
    approval_mode: str = "interactive",
    yolo: bool = False,
    on_host_decision=None,
    state=None,
):
    """Build one real ``_interactive_approval`` closure over a fake gateway.

    *state* replaces the mocked dashboard state, so a test can wait on the real
    ``request_approval``.
    """
    from kiro_crew.slack import gateway as gateway_mod

    monkeypatch.setattr(
        gateway_mod, "safety_override", lambda: SimpleNamespace(is_active=lambda: yolo)
    )
    if state is None:
        state = MagicMock()
        state._slots = {}
        state.request_approval = AsyncMock(return_value=True)
    state.dashboard_user_ws_count = MagicMock(return_value=clients)
    fake = SimpleNamespace(
        slack=slack,
        _owner_id="U123" if slack is not None else "",
        dashboard_state=state,
        _cfg=SimpleNamespace(hooks=hooks or {}),
        _approval_mode=approval_mode,
        autonudge_svc=None,
        sessions=None,
    )
    # The closure calls ``self._dashboard_client_attached()``; bind the REAL one so
    # the probe under test is production code, not a stand-in.
    fake._dashboard_client_attached = (  # type: ignore[attr-defined]
        lambda: gateway_mod.GatewayOrchestrator._dashboard_client_attached(fake)  # type: ignore[arg-type]
    )
    cb = gateway_mod.GatewayOrchestrator._interactive_approval(
        fake,  # type: ignore[arg-type]
        "subagent",
        raise_when_unreachable=raise_when_unreachable,
        on_host_decision=on_host_decision,
    )
    return cb, state


def _event():  # type: ignore[no-untyped-def]
    from kiro_crew.providers.base import LLMEvent

    return LLMEvent(kind="permission_request", request_id="spawn:abc123", title="spawn_run(x)")


class TestOnlyTheSpawnGateRaises:
    """The signal is opt-in, and it fires exactly where the park would have been."""

    @pytest.mark.asyncio
    async def test_spawn_gate_raises_instead_of_parking(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        cb, state = _callback(monkeypatch, clients=0, raise_when_unreachable=True)
        with pytest.raises(SpawnApprovalUnreachable):
            await cb(_event())
        state.request_approval.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "clients, raise_when_unreachable",
        [
            pytest.param(1, True, id="test_spawn_gate_still_prompts_an_attached_dashboard"),
            # A mid-run tool prompt has no terminal path, so it must keep parking
            # under the same zero-client posture that makes the spawn gate raise.
            pytest.param(0, False, id="test_a_tool_approval_never_raises"),
        ],
    )
    async def test_the_prompt_is_parked_on_the_dashboard(  # type: ignore[no-untyped-def]
        self, monkeypatch, clients: int, raise_when_unreachable: bool
    ) -> None:
        cb, state = _callback(
            monkeypatch, clients=clients, raise_when_unreachable=raise_when_unreachable
        )
        assert await cb(_event()) is True
        state.request_approval.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_failed_slack_post_still_fails_fast(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        """A configured owner DM that cannot be posted to is not a surface.

        The Slack branch is wrapped in its own
        ``except`` and falls through to the dashboard-only fallback, so a Slack
        outage on a channel install must still refuse rather than park.
        """
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="D123")
        slack.post_blocks = AsyncMock(side_effect=RuntimeError("slack is down"))
        cb, state = _callback(monkeypatch, clients=0, raise_when_unreachable=True, slack=slack)
        with pytest.raises(SpawnApprovalUnreachable):
            await cb(_event())
        state.request_approval.assert_not_awaited()

    def test_tool_approvals_stay_wired_to_the_non_raising_instance(self) -> None:
        """Source ratchet: the two callbacks must not collapse back into one.

        Wiring ``on_tool_approval`` to the raising instance would silently convert
        every unanswered mid-run tool prompt into a hard failure — a behavioural
        test on the manager cannot see which closure the gateway passed.
        """
        from pathlib import Path

        import kiro_crew.slack.gateway as gateway_mod

        # The facade and the owners it composes (``_init_subagents`` and its
        # closures live in gateway_runtime/subagent_wiring.py), read as one.
        facade = Path(gateway_mod.__file__)
        src = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (facade, *sorted((facade.parent / "gateway_runtime").glob("*.py")))
        )
        assert "on_tool_approval=_approve_subagent," in src
        assert "approved = await _approve_spawn_gate(event, parent_session_key)" in src
        assert src.count("raise_when_unreachable=True") == 1


class TestHostDecisionsAreReported:
    """The gate is told which answers it gave with nobody asked, so its log says host."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "rung",
        [
            {"hooks": {"auto_approve_sources": ["subagent"]}},
            {"approval_mode": "yolo"},
            {"yolo": True},
        ],
        ids=["auto_approve_source", "approval_yolo", "yolo_override"],
    )
    async def test_a_rung_that_answers_alone_is_a_host_approval(self, monkeypatch, rung) -> None:  # type: ignore[no-untyped-def]
        decided: list[tuple[str, str]] = []
        cb, state = _callback(
            monkeypatch,
            clients=1,
            raise_when_unreachable=True,
            on_host_decision=lambda rid, cause: decided.append((rid, cause)),
            **rung,
        )
        assert await cb(_event()) is True
        assert decided == [("spawn:abc123", "")]
        state.request_approval.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_unanswered_slack_prompt_is_a_host_decline(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT
        from kiro_crew.slack import gateway as gateway_mod

        monkeypatch.setattr(gateway_mod.DashboardState, "_APPROVAL_TIMEOUT", 0)
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="D123")
        slack.post_blocks = AsyncMock(return_value="1.2")
        slack.update_message = AsyncMock()
        decided: list[tuple[str, str]] = []
        cb, state = _callback(
            monkeypatch,
            clients=1,
            raise_when_unreachable=True,
            slack=slack,
            on_host_decision=lambda rid, cause: decided.append((rid, cause)),
        )
        unanswered = asyncio.Event()

        async def _parked(*_args: object, **_kwargs: object) -> bool:
            await unanswered.wait()
            return True

        state.request_approval = _parked
        assert await cb(_event()) is False
        assert decided == [("spawn:abc123", DENY_CAUSE_APPROVAL_TIMEOUT)]


class TestADashboardOnlyPromptEndsAsTheHosts:
    """With no owner DM the dashboard's own wait is the prompt, and the host ends it.

    Red before: the dashboard wait answered ``False`` for an expiry and for a
    cancel alike, the same value as a person's Deny, so the spawn gate logged both
    as a person declining.
    """

    @staticmethod
    def _gate(monkeypatch, tmp_path, decided: list[tuple[str, str]]):  # type: ignore[no-untyped-def]
        from dashboard_approval_helpers import _make_state

        state, _client = _make_state(tmp_path)
        cb, _ = _callback(
            monkeypatch,
            clients=1,
            raise_when_unreachable=True,
            on_host_decision=lambda rid, cause: decided.append((rid, cause)),
            state=state,
        )
        return cb, state

    @pytest.mark.asyncio
    async def test_an_expired_prompt_is_a_host_decline(self, monkeypatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
        from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT

        decided: list[tuple[str, str]] = []
        cb, state = self._gate(monkeypatch, tmp_path, decided)
        monkeypatch.setattr(state, "_APPROVAL_TIMEOUT", 0)

        assert await cb(_event()) is False
        assert decided == [("spawn:abc123", DENY_CAUSE_APPROVAL_TIMEOUT)]
        assert not state._pending_approvals

    @pytest.mark.asyncio
    async def test_a_stop_while_it_is_open_reaches_the_gate_as_a_cancel(  # type: ignore[no-untyped-def]
        self, monkeypatch, tmp_path
    ) -> None:
        from kiro_crew.testing.wait import async_wait_until

        decided: list[tuple[str, str]] = []
        cb, state = self._gate(monkeypatch, tmp_path, decided)
        task = asyncio.get_running_loop().create_task(cb(_event()))
        await async_wait_until(
            lambda: bool(state._pending_approvals),
            describe=lambda: "the spawn prompt was never raised on the dashboard",
        )

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert decided == [], "a cancel is not an answer, so the host reported none"
        assert not state._pending_approvals

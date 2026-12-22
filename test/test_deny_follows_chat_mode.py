"""A deny-rule refusal follows the mode of the chat it came from.

The rule is a decision entry under ``docs/decisions/``.
A sub-agent's call (an ACP sub-session, a native engine child, or any call on a
backend that cannot tell a child's call apart) and a call on the chat's
background turns get the same override card and session waiver as the agent's
own; a spawned sub-agent's hit is passed under its root chat's live YOLO. Every
case is in-process, as in ``test_deny_session_override.py``, whose helpers it
reuses.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from dashboard_approval_helpers import _make_state, _patch_stats, _set_stream
from test_deny_session_override import (
    _CHMOD_777,
    _RM_ROOT,
    _make_slot,
    _no_pins,
    _permission_rows,
    _scripted_gate,
    _shell_event,
    _stream,
)

from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.deny_override import (
    DENY_OVERRIDE_META_KEY,
    note_turn_opener,
    slot_deny_waivers,
    slot_may_override,
    spawned_child_follows_chat_mode,
    turn_opens_in_chat_mode,
)
from kiro_crew.security.denied_rules import DENY_REASON_PREFIX
from kiro_crew.testing.wait import finished

#: What a child call's transport supplies when its tool-call frames were routed.
_CHILD_CONTEXT = {
    "raw_params_trusted": True,
    "raw_tool_params": {"command": "rm -rf /opt/build"},
    "shell_classified": True,
}


class TestAChildFollowsItsParentChatsMode:
    """A sub-agent's call, on a backend that marks it or one that cannot (codex),
    gets the same override card in its parent chat as the agent's own call."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "overrides",
        [
            # A full-fidelity ACP sub-session call: params from the tool-call cache.
            {"sub_session_id": "child-1", **_CHILD_CONTEXT},
            {"native_child_call": True},
            # codex, or any backend whose transport cannot tell a child's call apart.
            {"child_calls_marked": False},
        ],
        ids=["acp_sub_session", "native_child", "unmarked_backend"],
    )
    async def test_a_childs_hit_shows_the_card_in_the_parent_chat(
        self, tmp_path, monkeypatch, overrides
    ):
        _no_pins(monkeypatch)
        monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())
        state, client = _make_state(tmp_path, context_builder=_scripted_gate([_RM_ROOT]))
        state.approval_timeout_for = MagicMock(return_value=0.05)
        slot = _make_slot()
        _set_stream(client, _stream(_shell_event(**overrides)))

        with _patch_stats():
            await finished(
                _run_chat(
                    state,
                    slot,
                    "hello",
                    _directive_user_origin=True,
                    _directive_owner_origin=True,
                ),
                "the chat turn completing",
            )

        [card] = _permission_rows(slot)
        assert json.loads(card["cls"])[DENY_OVERRIDE_META_KEY] == _RM_ROOT
        client.approve_tool.assert_not_called()

    def test_a_low_fidelity_child_gets_no_card(self):
        # A sub-session call whose params never reached the tool-call cache.
        assert slot_may_override(_make_slot(), _shell_event(sub_session_id="child-1")) is False


class TestBackgroundTurns:
    """The chat's own background turns follow its mode; every other turn does not."""

    @pytest.mark.parametrize(
        ("actor", "owner_origin", "opens"),
        [
            ("autonudge", False, True),
            ("subagent", False, True),
            ("user", True, True),
            # A teammate's turn: a person sent it, the owner did not.
            ("user", False, False),
            ("cron", False, False),
            ("app", False, False),
            ("crew", False, False),
            ("resource", False, False),
            ("cron", True, False),
        ],
    )
    def test_which_openers_follow_the_chats_mode(self, actor, owner_origin, opens):
        assert turn_opens_in_chat_mode(actor, owner_origin, others_wrote=False) is opens

    @pytest.mark.parametrize(("actor", "owner_origin"), [("autonudge", False), ("subagent", False)])
    def test_a_background_turn_after_someone_else_wrote_keeps_the_refusal(
        self, actor, owner_origin
    ):
        assert turn_opens_in_chat_mode(actor, owner_origin, others_wrote=True) is False
        # The owner's own turn still follows.
        assert turn_opens_in_chat_mode("user", True, others_wrote=True) is True

    @pytest.mark.parametrize(
        ("actor", "owner_origin", "marks"),
        [
            ("user", True, False),
            ("autonudge", False, False),
            ("subagent", False, False),
            ("user", False, True),
            ("crew", False, True),
            ("cron", False, True),
            ("app", False, True),
            ("gateway", False, True),
        ],
    )
    def test_a_turn_that_does_not_follow_marks_the_chat(
        self, monkeypatch, actor, owner_origin, marks
    ):
        monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
        slot = SimpleNamespace(_others_wrote=False, _turn_mode_opener=False)
        note_turn_opener(slot, actor, owner_origin)
        assert slot._others_wrote is marks
        assert slot._turn_mode_opener is (not marks)

    @pytest.mark.parametrize("preview", [True, "raises"])
    def test_a_shared_crew_keeps_background_turns_refused(self, monkeypatch, preview):
        """The Shared Crew preview is on (or its switch cannot be read): a
        background turn does not follow; the owner's own turn still does."""

        def _preview():
            if preview == "raises":
                raise OSError("unreadable")
            return preview

        monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", _preview)
        slot = SimpleNamespace(_others_wrote=False, _turn_mode_opener=True)
        note_turn_opener(slot, "autonudge", False)
        assert slot._turn_mode_opener is False
        note_turn_opener(slot, "user", True)
        assert slot._turn_mode_opener is True

    @pytest.mark.asyncio
    async def test_a_teammates_turn_marks_the_chat(self, tmp_path, monkeypatch):
        """A turn a person who is not the owner sent: the chat's later wake turns
        keep the refusal under YOLO."""
        _no_pins(monkeypatch)
        monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())
        monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
        state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
        state.enable_yolo()
        slot = _make_slot()
        cmd = json.dumps({"command": "chmod 777 ./b"})
        _set_stream(client, _stream(_shell_event(tool_input=cmd)))
        with _patch_stats():
            await finished(
                _run_chat(state, slot, "hi", _directive_user_origin=True),
                "the teammate's turn completing",
            )
        assert slot._others_wrote is True
        _set_stream(client, _stream(_shell_event(tool_input=cmd, request_id="req-2")))
        with _patch_stats():
            await finished(
                _run_chat(state, slot, "wake", _directive_self_wake=True),
                "the wake turn completing",
            )
        client.approve_tool.assert_not_called()

    def test_a_background_turn_of_the_chat_gets_the_card_and_the_waiver(self):
        slot = _make_slot()
        slot._deny_waivers.add(_RM_ROOT)
        slot._turn_user_sent = False
        slot._turn_owner_sent = False
        slot._turn_mode_opener = True
        assert slot_may_override(slot, _shell_event()) is True
        assert slot_deny_waivers(slot, _shell_event()) == {_RM_ROOT}

    @pytest.mark.parametrize(
        "slot_attrs",
        [
            {"_turn_mode_opener": False},
            # A background turn a teammate's, an app's or a channel's text was steered into.
            {"_turn_mode_opener": True, "_turn_foreign_steered": True},
            {"_turn_mode_opener": True, "_turn_channel_narrowed": True},
        ],
    )
    def test_other_turns_get_no_card_and_no_waiver(self, slot_attrs):
        slot = _make_slot()
        slot._deny_waivers.add(_RM_ROOT)
        slot._turn_owner_sent = False
        for name, value in slot_attrs.items():
            setattr(slot, name, value)
        assert slot_may_override(slot, _shell_event()) is False
        assert slot_deny_waivers(slot, _shell_event()) == frozenset()

    @pytest.mark.asyncio
    async def test_an_auto_nudge_wake_in_yolo_passes_the_rule(self, tmp_path, monkeypatch):
        """A loop's own wake turn of a YOLO chat: the call runs once, its key waived."""
        _no_pins(monkeypatch)
        monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())
        monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
        state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
        state.enable_yolo()
        slot = _make_slot()
        _set_stream(
            client, _stream(_shell_event(tool_input=json.dumps({"command": "chmod 777 ./b"})))
        )

        with _patch_stats():
            await finished(
                _run_chat(state, slot, "wake", _directive_self_wake=True),
                "the wake turn completing",
            )

        assert _permission_rows(slot) == []
        client.approve_tool.assert_called_once_with("req-1", deny_waivers=frozenset({_CHMOD_777}))


class TestASpawnedChildFollowsItsRootChatsYolo:
    """``spawn_run`` / ``spawn_sub_agents``: the chat its spawn tree started from decides."""

    @staticmethod
    def _state(monkeypatch, slot, *, yolo: bool, reaches: bool = True):
        state = SimpleNamespace(
            get_slot=lambda _name: slot,
            is_yolo_active=lambda: yolo,
            yolo_reaches=lambda _slot, **_kw: reaches,
        )
        monkeypatch.setattr("kiro_crew.slack.handler.get_dashboard_state", lambda: state)
        _no_pins(monkeypatch)
        monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())

    @staticmethod
    def _waivers(reason=f"{DENY_REASON_PREFIX}{_CHMOD_777}", tier="deny-rules", root=""):
        from kiro_crew.dashboard.deny_override import spawned_child_yolo_waivers

        return spawned_child_yolo_waivers(root or "dashboard:chat-1", tier, reason)

    def test_a_live_yolo_passes_an_unlocked_rule(self, monkeypatch):
        self._state(monkeypatch, _make_slot(), yolo=True)
        assert self._waivers() == {_CHMOD_777}

    def test_a_live_yolo_leaves_a_rule_at_the_yolo_stop_to_its_card(self, monkeypatch):
        """A rule whose scope stop is YOLO applies under YOLO too (``deny_scope``)."""
        self._state(monkeypatch, _make_slot(), yolo=True)
        monkeypatch.setattr("kiro_crew.security.deny_scope.rule_stop", lambda _key: "yolo")
        assert self._waivers() == frozenset()

    @pytest.mark.parametrize(
        "case",
        [
            "no_yolo",
            "unreached",
            "app_slot",
            "others_wrote",
            "cron_root",
            "other_tier",
            "self_guard",
        ],
    )
    def test_everything_else_is_refused_as_before(self, monkeypatch, case):
        slot = _make_slot()
        if case == "app_slot":
            slot._app = "some-app"
        elif case == "others_wrote":
            # A teammate's, a cron's or a peer's work reached the chat since the spawn.
            slot._others_wrote = True
        self._state(monkeypatch, slot, yolo=case != "no_yolo", reaches=case != "unreached")
        kwargs: dict = {}
        if case == "cron_root":
            kwargs["root"] = "cron:job-1"
        elif case == "other_tier":
            kwargs["tier"] = "sensitive-paths"
        elif case == "self_guard":
            kwargs["reason"] = f"{DENY_REASON_PREFIX}self-protection-kill"
        assert self._waivers(**kwargs) == frozenset()

    @pytest.mark.asyncio
    async def test_a_client_that_cannot_carry_the_waiver_passes_nothing(self, monkeypatch):
        from kiro_crew.dashboard.deny_override import spawned_child_deny_pass
        from kiro_crew.tool_permission import Refusal

        self._state(monkeypatch, _make_slot(), yolo=True)

        class _OldClient:
            async def approve_tool(self, request_id):
                return True

        class _NewClient:
            async def approve_tool(self, request_id, deny_waivers=frozenset()):
                return True

        refusal = Refusal.host(
            "hook_deny", f"{DENY_REASON_PREFIX}{_CHMOD_777}", "policy", {"rule_id": "deny-rules"}
        )

        def _ask(client, **event):
            return SimpleNamespace(wire=SimpleNamespace(client=client), event=_shell_event(**event))

        root = "dashboard:chat-1"
        run = SimpleNamespace(_deny_follows_chat_mode=True)
        assert await spawned_child_deny_pass(root, run, _ask(_OldClient()), refusal) == set()
        assert await spawned_child_deny_pass(root, run, _ask(_NewClient()), refusal) == {_CHMOD_777}
        # Only a call the override card would be offered for: a shell command whose
        # bytes arrived unredacted.
        for event in ({"is_shell": False}, {"tool_input_redacted": True}):
            ask = _ask(_NewClient(), **event)
            assert await spawned_child_deny_pass(root, run, ask, refusal) == set()
        # A run a turn that did not follow the chat's mode started (a teammate's, a
        # cron's), or a queued or restored one: nothing passes.
        stranger = SimpleNamespace(_deny_follows_chat_mode=False)
        assert await spawned_child_deny_pass(root, stranger, _ask(_NewClient()), refusal) == set()

    def test_the_spawning_turn_decides_whether_the_run_follows(self, monkeypatch):
        slot = SimpleNamespace(
            _app="",
            unattended=False,
            _origin="user",
            linked_session_key="",
            _slack_linked=False,
            channel_origin=False,
            _channel_runtime_origin=False,
            _turn_owner_sent=True,
            _turn_channel_origin=False,
            _turn_channel_narrowed=False,
            _turn_foreign_steered=False,
            _turn_mode_opener=False,
            running=True,
        )
        state = SimpleNamespace(
            get_slot=lambda _name: slot,
            subagents=SimpleNamespace(
                _agents={
                    "a1": SimpleNamespace(
                        id="a1",
                        conversation_key="",
                        done=False,
                        started=1.0,
                        _deny_follows_chat_mode=True,
                    ),
                    "a2": SimpleNamespace(
                        id="a2",
                        conversation_key="",
                        done=False,
                        started=1.0,
                        _deny_follows_chat_mode=False,
                    ),
                    # A finished first run, and the continuation live on its key that
                    # a teammate's turn started.
                    "a3": SimpleNamespace(
                        id="a3",
                        conversation_key="",
                        done=True,
                        started=1.0,
                        _deny_follows_chat_mode=True,
                    ),
                    "a4": SimpleNamespace(
                        id="a4",
                        conversation_key="subagent:a3",
                        done=False,
                        started=2.0,
                        _deny_follows_chat_mode=False,
                    ),
                }
            ),
        )
        assert spawned_child_follows_chat_mode(state, "dashboard:chat-1") is True
        slot._turn_owner_sent = False  # a teammate's turn
        assert spawned_child_follows_chat_mode(state, "dashboard:chat-1") is False
        slot._turn_mode_opener = True  # a loop wake
        assert spawned_child_follows_chat_mode(state, "dashboard:chat-1") is True
        slot.running = False
        assert spawned_child_follows_chat_mode(state, "dashboard:chat-1") is False
        # A nested run follows its parent run; a cron's run never does.
        assert spawned_child_follows_chat_mode(state, "subagent:a1") is True
        assert spawned_child_follows_chat_mode(state, "subagent:a2") is False
        assert spawned_child_follows_chat_mode(state, "subagent:gone") is False
        assert spawned_child_follows_chat_mode(state, "subagent:a3") is False
        assert spawned_child_follows_chat_mode(state, "cron:job-1") is False


class TestAChannelRunsEndReachingTheChat:
    """The end of a run channel content started reaches the owner's chat: the chat
    counts as one that other work reached (``_others_wrote``), so a sub-agent of it gets
    no YOLO pass of a deny rule, whichever order the end and the spawn come in."""

    @staticmethod
    def _owner_chat(monkeypatch, *, turn_running: bool):
        """The owner's chat under a live YOLO, and a router that reads every
        run's end as one channel content started; ``(state, slot)``."""
        from kiro_crew.kas_workflows import router as router_mod

        slot = _make_slot()
        if turn_running:
            slot.task = SimpleNamespace(done=lambda: False)
        state = SimpleNamespace(
            get_slot=lambda _name: slot,
            is_yolo_active=lambda: True,
            yolo_reaches=lambda _slot, **_kw: True,
            subagents=SimpleNamespace(_agents={}),
        )
        monkeypatch.setattr("kiro_crew.slack.handler.get_dashboard_state", lambda: state)
        monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
        _no_pins(monkeypatch)
        monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())
        router = SimpleNamespace(
            observe_from_channel=lambda _message: True,
            holds_observe=lambda _slot_key, _message: True,
            note_chat_session=lambda *_args, **_kw: None,
            schedule_reattach=lambda *_args: None,
        )
        monkeypatch.setattr(router_mod, "_ROUTER", router)
        monkeypatch.setattr(router_mod, "get_router", lambda: router)
        monkeypatch.setattr(router_mod, "observe_from_turn", lambda *_args, **_kw: None)
        return state, slot

    @staticmethod
    def _run(state, key: str, follows: bool) -> SimpleNamespace:
        """A sub-agent run of chat-1 registered in *state* under *key*."""
        run = SimpleNamespace(
            id=key,
            root_session_key="",
            parent_session_key="dashboard:chat-1",
            _deny_follows_chat_mode=follows,
        )
        state.subagents._agents[key] = run
        return run

    @staticmethod
    async def _pass(run) -> frozenset[str]:
        """What the YOLO pass waives for *run*'s ``chmod 777`` deny-rule refusal."""
        from kiro_crew.dashboard.deny_override import spawned_child_deny_pass
        from kiro_crew.tool_permission import Refusal

        class _Client:
            async def approve_tool(self, request_id, deny_waivers=frozenset()):
                return True

        refusal = Refusal.host(
            "hook_deny", f"{DENY_REASON_PREFIX}{_CHMOD_777}", "policy", {"rule_id": "deny-rules"}
        )
        # ``deny_commit`` as ``tool_permission.Ask`` starts it: the pass reads it.
        ask = SimpleNamespace(
            wire=SimpleNamespace(client=_Client()), event=_shell_event(), deny_commit=None
        )
        return await spawned_child_deny_pass("dashboard:chat-1", run, ask, refusal)

    @pytest.mark.asyncio
    async def test_an_end_folding_in_after_a_spawn_ends_the_childs_pass(self, monkeypatch):
        from kiro_crew.dashboard.deny_override import spawned_child_yolo_waivers
        from kiro_crew.dashboard.handlers.kas_workflows import observe_turn_starter

        # Given: the owner's running turn spawned a sub-agent that gets the YOLO pass
        state, slot = self._owner_chat(monkeypatch, turn_running=True)
        run = self._run(state, "a1", spawned_child_follows_chat_mode(state, "dashboard:chat-1"))
        assert await self._pass(run) == {_CHMOD_777}
        # When: the end of a run channel content started folds into that turn
        assert observe_turn_starter(state)("chat-1", "run ended") is False
        # Then: the chat's own record refuses the pass, whatever the run's flag says
        reason = f"{DENY_REASON_PREFIX}{_CHMOD_777}"
        assert spawned_child_yolo_waivers("dashboard:chat-1", "deny-rules", reason) == set()
        assert await self._pass(run) == set()
        assert slot._others_wrote is True

    @pytest.mark.asyncio
    async def test_a_spawn_in_flight_when_the_end_folds_in_gets_no_pass(self, monkeypatch):
        from kiro_crew.dashboard.handlers.kas_workflows import observe_turn_starter

        # Given: a spawn request arrived on the owner's turn and read that it follows
        state, _slot = self._owner_chat(monkeypatch, turn_running=True)
        arrived_follows = spawned_child_follows_chat_mode(state, "dashboard:chat-1")
        assert arrived_follows is True
        # When: the end folds in before the run is registered, then the run is
        assert observe_turn_starter(state)("chat-1", "run ended") is False
        run = self._run(state, "a1", arrived_follows)
        # Then: the run gets no YOLO pass
        assert await self._pass(run) == set()

    @pytest.mark.parametrize("hold", ["reserved", "paused"])
    def test_an_end_reaching_a_held_idle_chat_ends_the_childs_pass(self, monkeypatch, hold):
        from kiro_crew.dashboard.deny_override import spawned_child_yolo_waivers
        from kiro_crew.dashboard.handlers.kas_workflows import observe_turn_starter

        # Given: an idle chat with no turn task, held by a send's reservation or Pause all
        state, slot = self._owner_chat(monkeypatch, turn_running=False)
        if hold == "reserved":
            slot._turn_admission_reserved = True
        else:
            monkeypatch.setattr("kiro_crew.crew_pause.holds_slot", lambda s: s is slot)
        reason = f"{DENY_REASON_PREFIX}{_CHMOD_777}"
        assert spawned_child_yolo_waivers("dashboard:chat-1", "deny-rules", reason) == {_CHMOD_777}
        # When: the end of a run channel content started reaches the chat
        assert observe_turn_starter(state)("chat-1", "run ended") is False
        # Then: a sub-agent of the chat gets no YOLO pass
        assert spawned_child_yolo_waivers("dashboard:chat-1", "deny-rules", reason) == set()
        assert slot._turn_run_from_channel is False

    @pytest.mark.asyncio
    async def test_an_observe_turn_ends_the_pass_of_a_child_from_an_earlier_turn(self, monkeypatch):
        from kas_workflow_helpers import ChatProvider, FakeRuntime

        from kiro_crew.dashboard.chat_runner import _turn_kas_workflows

        # Given: a sub-agent an earlier owner turn spawned still runs, with the pass
        state, slot = self._owner_chat(monkeypatch, turn_running=False)
        run = self._run(state, "a1", True)
        assert await self._pass(run) == {_CHMOD_777}
        turn = SimpleNamespace(
            # The observe turn holds the chat's Kiro Agent session.
            client=ChatProvider(FakeRuntime()),
            is_new=False,
            message="run ended",
            slot=slot,
            state=state,
            _kas_observe=True,
        )
        cfg = SimpleNamespace(agent=SimpleNamespace(acp_backend="kas", kas_workflows=False))
        # When: the observe turn reads the end of a run channel content started
        flow = await _turn_kas_workflows(turn, cfg, reconnect=False, observes_run_parent=False)
        # Then: the turn goes on, and the sub-agent gets no YOLO pass
        assert flow is None
        assert slot._turn_run_from_channel is True
        assert await self._pass(run) == set()


class TestProvenanceTheTurnCannotProve:
    @pytest.mark.asyncio
    async def test_a_regenerate_of_someone_elses_row_marks_the_chat(self, tmp_path, monkeypatch):
        """The owner re-runs another actor's words (owner origin, not user-sent):
        the turn does not follow the chat's mode, and it marks the chat."""
        _no_pins(monkeypatch)
        monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())
        monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
        state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
        state.enable_yolo()
        slot = _make_slot()
        _set_stream(
            client, _stream(_shell_event(tool_input=json.dumps({"command": "chmod 777 ./b"})))
        )
        with _patch_stats():
            await finished(
                _run_chat(state, slot, "hi", _directive_owner_origin=True),
                "the regenerated turn completing",
            )
        client.approve_tool.assert_not_called()
        assert slot._others_wrote is True

    def test_a_restored_slot_starts_marked(self):
        from kiro_crew.dashboard.slot_persistence.metadata_codec import _read_participants

        slot = SimpleNamespace(
            _others_wrote=False,
            _wake_foreign_wrote=False,
            _participants=[],
            _participants_dropped={},
        )
        # The session file is agent-editable: a "clean" line written into it is ignored.
        forged = {"_others_wrote": False, "_wake_foreign_wrote": False, "wake_foreign_wrote": False}
        _read_participants(SimpleNamespace(slot=slot, meta=forged))
        assert slot._others_wrote is True
        assert slot._wake_foreign_wrote is True

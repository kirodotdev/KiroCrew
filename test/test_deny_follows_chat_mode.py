"""A deny-rule refusal follows the mode of the chat it came from.

The rule is a decision entry under ``docs/decisions/``.
A sub-agent's call (an ACP sub-session, a native engine child, or any call on a
backend that cannot tell a child's call apart) and a call on any other turn of the
owner's crew get the same override card and session waiver as the agent's own; a
spawned sub-agent's hit is passed under its root chat's live YOLO. A teammate exists
only under the Shared Crew preview, and only there does a turn someone else sent keep
the refusal. Every case is in-process, as in ``test_deny_session_override.py``, whose
helpers it reuses.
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
    note_steer,
    note_turn_opener,
    others_may_steer,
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


def _set_preview(monkeypatch, preview) -> None:
    """The Shared Crew preview on (``True``), off (``False``) or unreadable (``"raises"``)."""

    def _read():
        if preview == "raises":
            raise OSError("unreadable")
        return preview

    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", _read)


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
    """Every turn of the owner's crew follows the chat's mode while no teammate exists.

    Under the Shared Crew preview a teammate may stand behind any of them, so only the
    owner's own turn and one the chat's verified creator sent do. Text an outside page or
    sender chose never does."""

    @pytest.mark.parametrize(
        ("preview", "owner_origin", "creator_sent", "opens"),
        [
            # A conductor's send, a cron delivery, a loop, a job's wake: the owner's crew.
            (False, False, False, True),
            (False, True, False, True),
            (True, True, False, True),
            (True, False, True, True),
            (True, False, False, False),
            ("raises", True, False, True),
            ("raises", False, True, True),
            ("raises", False, False, False),
        ],
    )
    def test_which_openers_follow_the_chats_mode(
        self, monkeypatch, preview, owner_origin, creator_sent, opens
    ):
        _set_preview(monkeypatch, preview)
        assert turn_opens_in_chat_mode(owner_origin, creator_sent=creator_sent) is opens

    @pytest.mark.parametrize(
        ("actor", "owner_origin"),
        [
            ("user", True),
            ("user", False),
            ("autonudge", False),
            ("subagent", False),
            ("cron", False),
            ("crew", False),
            ("resource", False),
            ("gateway", False),
        ],
    )
    @pytest.mark.parametrize("others_wrote", [False, True])
    def test_with_no_teammate_every_turn_follows_and_none_marks_the_chat(
        self, monkeypatch, actor, owner_origin, others_wrote
    ):
        """A mark an earlier turn left (a restored chat starts with one) changes nothing."""
        _set_preview(monkeypatch, False)
        slot = SimpleNamespace(_others_wrote=others_wrote, _turn_mode_opener=False)
        note_turn_opener(slot, actor, owner_origin)
        assert slot._turn_mode_opener is True
        assert slot._others_wrote is others_wrote
        assert others_may_steer(slot) is False

    @pytest.mark.parametrize("preview", [True, "raises"])
    @pytest.mark.parametrize(
        ("actor", "owner_origin", "follows", "marks"),
        [
            ("user", True, True, False),
            # A teammate can arm a loop, so a background turn does not follow; it is
            # nobody's text, so it leaves no mark.
            ("autonudge", False, False, False),
            ("subagent", False, False, False),
            # A teammate's turn: a person sent it, the owner did not.
            ("user", False, False, True),
            ("crew", False, False, True),
            ("cron", False, False, True),
            ("cron", True, False, True),
            ("app", False, False, True),
            ("resource", False, False, True),
            ("gateway", False, False, True),
        ],
    )
    def test_under_a_shared_crew_only_the_owners_turn_follows(
        self, monkeypatch, preview, actor, owner_origin, follows, marks
    ):
        """The Shared Crew preview is on (or its switch cannot be read)."""
        _set_preview(monkeypatch, preview)
        slot = SimpleNamespace(_others_wrote=False, _turn_mode_opener=not follows)
        note_turn_opener(slot, actor, owner_origin)
        assert slot._turn_mode_opener is follows
        assert slot._others_wrote is marks
        assert others_may_steer(slot) is marks
        # The owner's own turn still follows after someone else wrote.
        note_turn_opener(slot, "user", True)
        assert slot._turn_mode_opener is True
        assert slot._others_wrote is marks

    def test_under_a_shared_crew_the_verified_creators_send_follows(self, monkeypatch):
        _set_preview(monkeypatch, True)
        slot = SimpleNamespace(
            _others_wrote=False, _turn_mode_opener=False, _wake_foreign_wrote=False
        )
        note_turn_opener(slot, "crew", False, creator_sent=True)
        assert slot._turn_mode_opener is True
        assert slot._others_wrote is False
        assert slot._wake_foreign_wrote is False

    @pytest.mark.parametrize("preview", [False, True])
    @pytest.mark.parametrize(
        ("actor", "owner_origin", "creator_sent"),
        [("app", False, False), ("user", True, False), ("crew", False, True)],
        ids=["app", "card_reply", "listed_sender"],
    )
    def test_text_an_outside_page_or_sender_chose_never_follows(
        self, monkeypatch, preview, actor, owner_origin, creator_sent
    ):
        """A Dashboard card's reply, an app's turn, a channel server's sender."""
        _set_preview(monkeypatch, preview)
        slot = SimpleNamespace(_others_wrote=False, _turn_mode_opener=True)
        note_turn_opener(slot, actor, owner_origin, creator_sent=creator_sent, outside_text=True)
        assert slot._turn_mode_opener is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("preview", [True, False], ids=["preview_on", "preview_off"])
    async def test_another_persons_turn_keeps_the_refusal_and_marks_the_chat(
        self, tmp_path, monkeypatch, preview
    ):
        """A turn a person who is not the owner sent, then the chat's own wake turn, both
        under YOLO. Their turn never passes the rule. Under the Shared Crew preview they may
        be behind the wake too, so it does not either; with no preview the wake does."""
        _no_pins(monkeypatch)
        monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())
        _set_preview(monkeypatch, preview)
        state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
        state.enable_yolo()
        slot = _make_slot()
        cmd = json.dumps({"command": "chmod 777 ./b"})
        _set_stream(client, _stream(_shell_event(tool_input=cmd)))
        with _patch_stats():
            await finished(
                _run_chat(state, slot, "hi", _directive_user_origin=True),
                "the other person's turn completing",
            )
        assert slot._others_wrote is True
        client.approve_tool.assert_not_called()
        _set_stream(client, _stream(_shell_event(tool_input=cmd, request_id="req-2")))
        with _patch_stats():
            await finished(
                _run_chat(state, slot, "wake", _directive_self_wake=True),
                "the wake turn completing",
            )
        assert _permission_rows(slot) == []
        passed = [(call.args[0], call.kwargs) for call in client.approve_tool.call_args_list]
        waived = {"deny_waivers": frozenset({_CHMOD_777})}
        assert passed == ([] if preview else [("req-2", waived)])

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
            # A card's, an app's or, under the Shared Crew preview, a teammate's turn.
            {"_turn_mode_opener": False},
            # A background turn an app's, a teammate's or a channel's text was steered into.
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

    @pytest.mark.parametrize(
        ("preview", "sent", "ends"),
        [
            # A conductor's, a peer chat's or a loop's text is the owner's crew at work.
            (False, {"loop_wake": False}, False),
            (False, {"loop_wake": True}, False),
            (False, {"loop_wake": False, "outside_text": True}, True),
            (True, {"loop_wake": False}, True),
            (True, {"loop_wake": True}, True),
            (True, {"loop_wake": False, "creator_sent": True}, False),
            (True, {"loop_wake": False, "outside_text": True}, True),
            ("raises", {"loop_wake": True}, True),
        ],
    )
    def test_which_steered_text_ends_the_turns_chat_mode(self, monkeypatch, preview, sent, ends):
        _set_preview(monkeypatch, preview)
        slot = _make_slot()
        slot._turn_owner_sent = False
        slot._turn_mode_opener = True
        note_steer(slot, **sent)
        assert slot._turn_foreign_steered is ends
        assert slot._others_wrote is ends
        assert slot_may_override(slot, _shell_event()) is not ends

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
        from kiro_crew.dashboard.answering_mode import of_session
        from kiro_crew.dashboard.deny_override import unlocked_deny_key

        key = unlocked_deny_key(tier, reason)
        passed = of_session(None, root or "dashboard:chat-1").passes(key)
        return frozenset({key}) if passed else frozenset()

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
            "teammate_wrote",
            "cron_root",
            "other_tier",
            "self_guard",
        ],
    )
    def test_everything_else_is_refused_as_before(self, monkeypatch, case):
        slot = _make_slot()
        if case == "app_slot":
            slot._app = "some-app"
        elif case == "teammate_wrote":
            # Under the Shared Crew preview: a teammate may stand behind the turn or text
            # that reached the chat since the spawn.
            slot._others_wrote = True
            _set_preview(monkeypatch, True)
        self._state(monkeypatch, slot, yolo=case != "no_yolo", reaches=case != "unreached")
        kwargs: dict = {}
        if case == "cron_root":
            kwargs["root"] = "cron:job-1"
        elif case == "other_tier":
            kwargs["tier"] = "sensitive-paths"
        elif case == "self_guard":
            kwargs["reason"] = f"{DENY_REASON_PREFIX}self-protection-kill"
        assert self._waivers(**kwargs) == frozenset()

    def test_with_no_teammate_other_work_in_the_chat_leaves_the_pass(self, monkeypatch):
        """A peer's or a cron's turn reached the chat since the spawn, or the chat was
        restored marked: with no Shared Crew preview that is the owner's own crew."""
        slot = _make_slot()
        slot._others_wrote = True
        _set_preview(monkeypatch, False)
        self._state(monkeypatch, slot, yolo=True)
        assert self._waivers() == {_CHMOD_777}

    def test_an_earlier_yes_to_the_kind_passes_it_under_trust(self, monkeypatch):
        """The owner said yes to this rule's family in the chat (``session_approvals``). On
        Normal it asks again."""
        from kiro_crew.dashboard import session_approvals

        slot = _make_slot()
        self._state(monkeypatch, slot, yolo=False)
        session_approvals.remember(slot, [session_approvals.deny_kind(_CHMOD_777)])
        assert self._waivers() == frozenset()
        slot._trust = True
        assert self._waivers() == {_CHMOD_777}
        # Another family, and a rule held for a person, still ask.
        assert self._waivers(reason=f"{DENY_REASON_PREFIX}sql-drop-table") == frozenset()
        assert self._waivers(reason=f"{DENY_REASON_PREFIX}{_RM_ROOT}") == frozenset()

    @pytest.mark.asyncio
    async def test_a_client_that_cannot_carry_the_waiver_passes_nothing(self, monkeypatch):
        from kiro_crew.dashboard.deny_override import spawned_child_deny_pass
        from kiro_crew.tool_permission import Ask, Refusal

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
            return Ask(_shell_event(**event), SimpleNamespace(client=client), "subagent:a1")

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
            _turn_run_from_channel=False,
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
        slot._turn_owner_sent = False  # a teammate's turn, or a card's or an app's
        assert spawned_child_follows_chat_mode(state, "dashboard:chat-1") is False
        slot._turn_mode_opener = True  # a loop wake
        assert spawned_child_follows_chat_mode(state, "dashboard:chat-1") is True
        slot._turn_run_from_channel = True  # it reads the end of a channel's run
        assert spawned_child_follows_chat_mode(state, "dashboard:chat-1") is False
        slot._turn_run_from_channel = False
        slot.running = False
        assert spawned_child_follows_chat_mode(state, "dashboard:chat-1") is False
        # A nested run follows its parent run; a cron's run never does.
        assert spawned_child_follows_chat_mode(state, "subagent:a1") is True
        assert spawned_child_follows_chat_mode(state, "subagent:a2") is False
        assert spawned_child_follows_chat_mode(state, "subagent:gone") is False
        assert spawned_child_follows_chat_mode(state, "subagent:a3") is False
        assert spawned_child_follows_chat_mode(state, "cron:job-1") is False


class TestAChannelRunsEndReachingTheChat:
    """The end of a run channel content started reaches the owner's chat.

    The turn that reads it holds the channel's text, so a sub-agent it spawns or steers
    follows no mode, and the wake of a job it starts takes no grant
    (``_wake_card_wrote``). A sub-agent an earlier turn of the owner's started never read
    that text and keeps its YOLO pass."""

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
            observe_senders=lambda _message: (),
            observe_from_loop=lambda _message: False,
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
            done=False,
        )
        state.subagents._agents[key] = run
        # The real manager's lookup, which a steer reads before noting a teammate.
        state.subagents.get = state.subagents._agents.get
        return run

    async def _spawn(self, state, key: str) -> frozenset[str]:
        """What the pass waives for a sub-agent the chat's running turn spawns now."""
        follows = spawned_child_follows_chat_mode(state, "dashboard:chat-1")
        return await self._pass(self._run(state, key, follows))

    @staticmethod
    async def _steer(state, key: str) -> None:
        """``POST /api/spawn/{key}/steer`` as the chat's own running turn sends it."""
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

        @web.middleware
        async def _internal(request, handler):
            request["internal_auth"] = True
            return await handler(request)

        async def _steer_run(_agent_id, _message):
            return True, "steered"

        state.subagents.steer_run = _steer_run
        app = web.Application(middlewares=[_internal])
        app["state"] = state
        app.router.add_post("/api/spawn/{agent_id}/steer", api_spawn_steer)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                f"/api/spawn/{key}/steer",
                json={"message": "go on"},
                headers={"X-Session-Key": "dashboard:chat-1"},
            )
            assert resp.status == 200

    @staticmethod
    async def _pass(run) -> frozenset[str]:
        """What the YOLO pass waives for *run*'s ``chmod 777`` deny-rule refusal."""
        from kiro_crew.dashboard.deny_override import spawned_child_deny_pass
        from kiro_crew.tool_permission import Ask, Refusal

        class _Client:
            async def approve_tool(self, request_id, deny_waivers=frozenset()):
                return True

        refusal = Refusal.host(
            "hook_deny", f"{DENY_REASON_PREFIX}{_CHMOD_777}", "policy", {"rule_id": "deny-rules"}
        )
        ask = Ask(_shell_event(), SimpleNamespace(client=_Client()), "subagent:a1")
        return await spawned_child_deny_pass("dashboard:chat-1", run, ask, refusal)

    @pytest.mark.asyncio
    async def test_an_end_folding_in_ends_the_mode_of_what_the_turn_starts_next(self, monkeypatch):
        from kiro_crew.dashboard.handlers.kas_workflows import observe_turn_starter

        # Given: the owner's running turn spawned a sub-agent that gets the YOLO pass
        state, slot = self._owner_chat(monkeypatch, turn_running=True)
        run = self._run(state, "a1", spawned_child_follows_chat_mode(state, "dashboard:chat-1"))
        assert await self._pass(run) == {_CHMOD_777}
        # When: the end of a run channel content started folds into that turn
        assert observe_turn_starter(state)("chat-1", "run ended") is False
        # Then: the sub-agent, spawned before the turn read that text, keeps its pass
        assert slot._turn_run_from_channel is True
        assert await self._pass(run) == {_CHMOD_777}
        # And: one the turn spawns from here on follows no mode and gets none
        assert spawned_child_follows_chat_mode(state, "dashboard:chat-1") is False
        assert await self._spawn(state, "a2") == set()
        # And: a job the turn starts wakes the chat with neither mode
        assert slot._wake_card_wrote is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("end_read", [False, True])
    async def test_a_steer_from_the_turn_that_read_the_end_ends_a_running_childs_pass(
        self, monkeypatch, end_read
    ):
        from kiro_crew.dashboard.handlers.kas_workflows import observe_turn_starter

        # Given: a sub-agent the owner's running turn spawned
        state, slot = self._owner_chat(monkeypatch, turn_running=True)
        run = self._run(state, "a1", True)
        if end_read:
            assert observe_turn_starter(state)("chat-1", "run ended") is False
        # When: that turn steers the sub-agent
        await self._steer(state, "a1")
        # Then: the pass ends only when the turn had read the channel run's end
        assert await self._pass(run) == (set() if end_read else {_CHMOD_777})
        assert slot._wake_card_wrote is end_read

    @pytest.mark.asyncio
    async def test_a_spawn_in_flight_when_the_end_folds_in_keeps_its_pass(self, monkeypatch):
        from kiro_crew.dashboard.handlers.kas_workflows import observe_turn_starter

        # Given: a spawn request arrived on the owner's turn and read that it follows
        state, slot = self._owner_chat(monkeypatch, turn_running=True)
        arrived_follows = spawned_child_follows_chat_mode(state, "dashboard:chat-1")
        assert arrived_follows is True
        # When: the end folds in before the run is registered, then the run is
        assert observe_turn_starter(state)("chat-1", "run ended") is False
        run = self._run(state, "a1", arrived_follows)
        # Then: its task was written before the turn read the end, so it keeps the pass
        assert await self._pass(run) == {_CHMOD_777}
        assert slot._wake_card_wrote is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("hold", ["reserved", "paused"])
    async def test_an_end_reaching_a_held_idle_chat_marks_its_job_wakes_alone(
        self, monkeypatch, hold
    ):
        from kiro_crew.dashboard.background_tasks import wake_withholds_grants
        from kiro_crew.dashboard.handlers.kas_workflows import observe_turn_starter

        # Given: an idle chat with no turn task, held by a send's reservation or Pause
        # all, and a sub-agent an earlier turn of the owner's started
        state, slot = self._owner_chat(monkeypatch, turn_running=False)
        run = self._run(state, "a1", True)
        if hold == "reserved":
            slot._turn_admission_reserved = True
        else:
            monkeypatch.setattr("kiro_crew.crew_pause.holds_slot", lambda s: s is slot)
        assert wake_withholds_grants(slot) is False
        # When: the end of a run channel content started reaches the chat
        assert observe_turn_starter(state)("chat-1", "run ended") is False
        # Then: a job's wake there takes no grant, and the sub-agent keeps its pass
        assert slot._turn_run_from_channel is False
        assert slot._wake_card_wrote is True
        assert wake_withholds_grants(slot) is True
        assert await self._pass(run) == {_CHMOD_777}

    @pytest.mark.asyncio
    async def test_an_observe_turn_leaves_the_pass_of_a_child_from_an_earlier_turn(
        self, monkeypatch
    ):
        from kas_workflow_helpers import ChatProvider, FakeRuntime

        from kiro_crew.dashboard.chat_runner import _turn_kas_workflows

        # Given: a sub-agent an earlier owner turn spawned still runs, with the pass
        state, slot = self._owner_chat(monkeypatch, turn_running=True)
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
        # Then: the turn goes on, and that sub-agent keeps its pass
        assert flow is None
        assert slot._turn_run_from_channel is True
        assert await self._pass(run) == {_CHMOD_777}
        # And: a sub-agent the observe turn itself spawns or steers gets none, and
        # neither does the wake of a job it starts
        assert await self._spawn(state, "a2") == set()
        await self._steer(state, "a1")
        assert await self._pass(run) == set()
        assert slot._wake_card_wrote is True


class TestProvenanceTheTurnCannotProve:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("preview", [True, False], ids=["teammate", "owners_crew"])
    async def test_a_regenerate_of_someone_elses_row_marks_the_chat(
        self, tmp_path, monkeypatch, preview
    ):
        """The owner re-runs another actor's words (owner origin, not user-sent). Under
        the Shared Crew preview those may be a teammate's: the turn does not follow the
        chat's mode, and it marks the chat. With no preview they are the owner's crew's."""
        _no_pins(monkeypatch)
        monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())
        _set_preview(monkeypatch, preview)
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
        assert client.approve_tool.called is not preview
        assert slot._others_wrote is preview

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

"""A Bot's own chat may ``session_send`` another Bot's chat when that Bot's ``dm_from`` names it.

Pins the narrow admission in ``authorize_target``: the verb is ``send`` only, the
caller is the sending Bot's own pinned chat, the target is the receiving Bot's own
pinned chat, and the receiver's owner-written ``dm_from`` names the sender. Every
other shape keeps today's refusal. One end-to-end send checks the audit record.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG
from kiro_crew.config.sections import KiroCrewAgentConfig, clean_dm_from
from kiro_crew.dashboard import session_control as sc
from kiro_crew.members import DM_SLOT_KEY_PREFIX, DM_SLOT_MODE

ALPHA = DM_SLOT_KEY_PREFIX + "alpha.memory-member-alpha-1"
BETA = DM_SLOT_KEY_PREFIX + "beta.memory-member-beta-1"


def _thread(key: str, workspace: str) -> SimpleNamespace:
    return SimpleNamespace(
        key=key,
        workspace=workspace,
        memory_mode="persistent",
        _app="",
        linked_session_key="",
        _created_by="",
        memory_store="",
        mode=DM_SLOT_MODE,
        agent="kirocrew-mate-conductor",
        running=False,
        messages=[],
        display_title="",
    )


class _State:
    def __init__(self, slots):
        self._slots = {s.key: s for s in slots}

    def get_slot(self, key):
        return self._slots.get(key)


def _cfg(*, alpha_from=(), beta_from=(), session_control=True):
    return SimpleNamespace(
        agent=SimpleNamespace(session_control=session_control),
        agents={
            "Alpha": KiroCrewAgentConfig(member_id="alpha", dm_from=list(alpha_from)),
            "Beta": KiroCrewAgentConfig(member_id="beta", dm_from=list(beta_from)),
        },
        degraded_sections=frozenset(),
    )


def _authorize(state, caller, target, *, cfg, operation="send", bot_dm=True, resolve=True):
    with (
        patch.object(sc, "caller_slot_key", return_value=caller),
        patch.object(sc, "session_control_enabled", return_value=False),
        patch.object(sc, "member_dispatch_enabled", return_value=True),
    ):
        kwargs = {
            "caller_session_key": "dashboard:" + caller,
            "target": target,
            "operation": operation,
            "bot_dm_config": cfg if bot_dm else None,
        }
        if resolve:
            with patch.object(sc, "_resolve_slot", return_value=state.get_slot(target)):
                return sc.authorize_target(state, **kwargs)
        return sc.authorize_target(state, **kwargs)


def _two_bots():
    alpha, beta = _thread(ALPHA, "member-alpha"), _thread(BETA, "member-beta")
    return _State([alpha, beta]), alpha, beta


@pytest.mark.parametrize("entry", ["alpha", "Alpha", "ALPHA"])
def test_a_listed_bot_reaches_the_other_bots_chat(entry):
    state, _, beta = _two_bots()
    assert _authorize(state, ALPHA, BETA, cfg=_cfg(beta_from=[entry])) is beta


def test_session_control_off_admits_nothing_even_with_member_dispatch_on():
    state, _, beta = _two_bots()
    with pytest.raises(sc.SessionControlError) as exc:
        _authorize(state, ALPHA, BETA, cfg=_cfg(beta_from=["alpha"], session_control=False))
    assert exc.value.code == "workspace_mismatch"
    no_agent = _cfg(beta_from=["alpha"])
    del no_agent.agent
    with pytest.raises(sc.SessionControlError) as exc:
        _authorize(state, ALPHA, BETA, cfg=no_agent)
    assert exc.value.code == "workspace_mismatch"
    assert _authorize(state, ALPHA, BETA, cfg=_cfg(beta_from=["alpha"])) is beta


def test_an_empty_list_keeps_todays_refusal():
    state, _, _ = _two_bots()
    with pytest.raises(sc.SessionControlError) as exc:
        _authorize(state, ALPHA, BETA, cfg=_cfg())
    assert exc.value.code == "workspace_mismatch"


def test_the_list_is_one_way():
    state, _, _ = _two_bots()
    with pytest.raises(sc.SessionControlError) as exc:
        _authorize(state, BETA, ALPHA, cfg=_cfg(beta_from=["alpha"]))
    assert exc.value.code == "workspace_mismatch"


def test_the_senders_own_list_admits_nothing():
    state, _, _ = _two_bots()
    with pytest.raises(sc.SessionControlError):
        _authorize(state, ALPHA, BETA, cfg=_cfg(alpha_from=["beta"]))


@pytest.mark.parametrize("operation", ["read", "stop", "close", "summary"])
def test_only_send_is_admitted(operation):
    state, _, _ = _two_bots()
    with pytest.raises(sc.SessionControlError) as exc:
        _authorize(state, ALPHA, BETA, cfg=_cfg(beta_from=["alpha"]), operation=operation)
    assert exc.value.code in {"workspace_mismatch", "not_creator"}


def test_a_worker_of_the_listed_bot_is_still_refused():
    state, alpha, _ = _two_bots()
    worker = SimpleNamespace(**{**vars(_thread("chat-9-w", "member-alpha")), "mode": ""})
    worker._created_by = alpha.key
    state._slots[worker.key] = worker
    with patch.object(sc, "_caller_is_ownership_fenced", return_value=True):
        with pytest.raises(sc.SessionControlError) as exc:
            _authorize(state, worker.key, BETA, cfg=_cfg(beta_from=["alpha"]))
    assert exc.value.code in {"workspace_mismatch", "session_control_disabled"}


def test_a_bot_not_on_the_roster_admits_nothing():
    state, _, _ = _two_bots()
    cfg = _cfg(beta_from=["alpha"])
    del cfg.agents["Alpha"]
    with pytest.raises(sc.SessionControlError):
        _authorize(state, ALPHA, BETA, cfg=cfg)


def test_an_unreadable_config_admits_nothing():
    state, _, _ = _two_bots()
    with patch.object(sc.KiroCrewConfig, "load", side_effect=RuntimeError("boom")):
        cfg = asyncio.run(sc.read_bot_dm_config())
    assert cfg is None
    with (
        patch.object(sc, "caller_slot_key", return_value=ALPHA),
        patch.object(sc, "session_control_enabled", return_value=False),
        patch.object(sc, "member_dispatch_enabled", return_value=True),
        patch.object(sc, "_resolve_slot", return_value=state.get_slot(BETA)),
    ):
        with pytest.raises(sc.SessionControlError):
            sc.authorize_target(
                state,
                caller_session_key="dashboard:" + ALPHA,
                target=BETA,
                operation="send",
                bot_dm_config=cfg,
            )


def test_the_sync_gate_reads_no_config_for_a_bot_dm():
    state, _, beta = _two_bots()
    with (
        patch.object(sc.KiroCrewConfig, "load", side_effect=AssertionError("load")) as load,
        patch.object(sc, "caller_slot_key", return_value=ALPHA),
        patch.object(sc, "session_control_enabled", return_value=False),
        patch.object(sc, "member_dispatch_enabled", return_value=True),
        patch.object(sc, "_resolve_slot", return_value=beta),
    ):
        admitted = sc.authorize_target(
            state,
            caller_session_key="dashboard:" + ALPHA,
            target=BETA,
            operation="send",
            precomputed_ownership_fenced=True,
            bot_dm_config=_cfg(beta_from=["alpha"]),
        )
    assert admitted is beta
    assert load.call_count == 0


def test_admission_asks_the_shared_bot_row_predicate():
    state, _, _ = _two_bots()
    with patch("kiro_crew.dashboard.slot_ownership.bot_rows_unreadable", return_value=True):
        with pytest.raises(sc.SessionControlError) as exc:
            _authorize(state, ALPHA, BETA, cfg=_cfg(beta_from=["alpha"]))
    assert exc.value.code == "workspace_mismatch"


def test_the_bare_address_asks_the_shared_bot_thread_key_predicate():
    from kiro_crew.dashboard.session_control_parts import bot_dm

    assert not hasattr(bot_dm, "_config_is_partial")
    assert not hasattr(bot_dm, "_member_thread_key")
    state, _, _ = _two_bots()
    with patch("kiro_crew.bot_pause.is_bot_thread_key", return_value=False):
        with pytest.raises(sc.SessionControlError) as exc:
            _authorize(
                state,
                ALPHA,
                DM_SLOT_KEY_PREFIX + "beta",
                cfg=_cfg(beta_from=["alpha"]),
                resolve=False,
            )
    assert exc.value.code == "target_not_found"


def test_dm_from_is_cleaned_on_load():
    assert clean_dm_from(None) == ([], [])
    assert clean_dm_from("alpha") == ([], ["'alpha'"])
    kept, dropped = clean_dm_from([" alpha ", "alpha", "", 3, "Beta"])
    assert kept == ["alpha", "Beta"]
    assert dropped == ["", "3"]


def test_dm_from_bounds_each_entry_and_the_dropped_sample():
    from kiro_crew.config.sections_agent_fields import (
        DM_FROM_DROPPED_SAMPLE,
        DM_FROM_MAX_ENTRIES,
        DM_FROM_MAX_ENTRY_CHARS,
    )
    from kiro_crew.constants import MAX_SHORT_STRING
    from kiro_crew.members_parts.member_space import MEMBER_NAME_MAX_CHARS

    assert DM_FROM_MAX_ENTRY_CHARS == MAX_SHORT_STRING == MEMBER_NAME_MAX_CHARS
    longest = "a" * DM_FROM_MAX_ENTRY_CHARS
    kept, dropped = clean_dm_from([longest, longest + "b"])
    assert kept == [longest]
    assert dropped == ["a" * 64]

    extra = DM_FROM_DROPPED_SAMPLE + 5
    names = [f"bot-{i}" for i in range(DM_FROM_MAX_ENTRIES + extra)]
    kept, dropped = clean_dm_from(names)
    assert kept == names[:DM_FROM_MAX_ENTRIES]
    assert dropped == names[DM_FROM_MAX_ENTRIES:][:DM_FROM_DROPPED_SAMPLE] + ["+5 more"]


def test_a_bare_bot_id_names_its_open_chat(tmp_path, monkeypatch):
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    beta = state.get_or_create_slot(BETA, mode=DM_SLOT_MODE)
    assert sc.resolve_bot_thread(state, DM_SLOT_KEY_PREFIX + "beta") is beta
    assert sc.resolve_bot_thread(state, DM_SLOT_KEY_PREFIX + "gamma") is None
    assert sc.resolve_bot_thread(state, "chat-1") is None


def test_a_send_is_delivered_and_audited_with_both_bots(tmp_path, monkeypatch):
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    state.get_or_create_slot(ALPHA, workspace="member-alpha", mode=DM_SLOT_MODE)
    state.get_or_create_slot(BETA, workspace="member-beta", mode=DM_SLOT_MODE)
    monkeypatch.setattr(sc, "member_dispatch_enabled", lambda: True)
    monkeypatch.setattr(sc, "allowed_pair", lambda _cfg, s, r: (s, r) == ("alpha", "beta"))

    async def _fake_run_chat(_state, slot, prompt, **_kw):
        return None

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _fake_run_chat)
    audits: list[dict] = []
    monkeypatch.setattr(sc, "_audit", lambda **kw: audits.append(kw))

    reply = asyncio.run(
        sc.send_to_target(
            state,
            caller_session_key="dashboard:" + ALPHA,
            target=DM_SLOT_KEY_PREFIX + "beta",
            message="please review",
            steer=True,
            caller_fenced=True,
        )
    )
    assert reply["ok"] is True and reply["target"] == BETA
    assert reply["bot_dm"] is True
    allowed = [a for a in audits if a["outcome"] == "allowed"]
    assert allowed and allowed[-1]["slot_key"] == BETA
    assert allowed[-1]["caller_session_key"] == "dashboard:" + ALPHA
    detail = allowed[-1]["detail"]
    assert "bot_dm" not in detail
    assert detail["steer_id"]


def test_a_re_sent_held_steer_keeps_the_bot_dm_receipt_and_audit(tmp_path, monkeypatch):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import deferred_steer

    state = _make_state(tmp_path)
    state.get_or_create_slot(ALPHA, workspace="member-alpha", mode=DM_SLOT_MODE)
    beta = state.get_or_create_slot(BETA, workspace="member-beta", mode=DM_SLOT_MODE)
    steer_id = deferred_steer.steer_id_for(ALPHA, BETA, "please review")
    beta._deferred_steers.append(SimpleNamespace(steer_id=steer_id))
    monkeypatch.setattr(sc, "member_dispatch_enabled", lambda: True)
    monkeypatch.setattr(sc, "allowed_pair", lambda _cfg, s, r: (s, r) == ("alpha", "beta"))
    audits: list[dict] = []
    monkeypatch.setattr(sc, "_audit", lambda **kw: audits.append(kw))

    async def _resend():
        beta.task = asyncio.get_running_loop().create_future()
        try:
            return await sc.send_to_target(
                state,
                caller_session_key="dashboard:" + ALPHA,
                target=DM_SLOT_KEY_PREFIX + "beta",
                message="please review",
                steer=True,
                caller_fenced=True,
            )
        finally:
            beta.task.cancel()

    reply = asyncio.run(_resend())
    assert reply["steer_id"] == steer_id and reply["pending_steer"] is True
    assert reply["bot_dm"] is True
    allowed = [a for a in audits if a["outcome"] == "allowed"]
    assert allowed and allowed[-1]["detail"]["same_steer"] is True
    assert allowed[-1]["detail"]["steer_id"] == steer_id


@pytest.mark.parametrize(
    "resp",
    [
        {"steered": True},
        {"pending_steer": True, "steer_id": "s-1", "steer_state": "pending"},
        {"started": True},
        {"started": False},
    ],
)
def test_a_bot_dm_send_reply_points_only_at_its_own_receipt(resp):
    from unittest.mock import MagicMock

    from kiro_crew import mcp_dashboard_session_runs as runs

    ctx = MagicMock()
    ctx.client.post.return_value = {"ok": True, "target": BETA, "bot_dm": True, **resp}
    reply = runs._run_session_send({"target": BETA, "message": "go"}, ctx)
    assert "This reply is your receipt" in reply
    assert "do not call session_read_message or session_status" in reply
    for pointer in ("Watch", "Poll with", "session_status then shows", "Check the target"):
        assert pointer not in reply

    del ctx.client.post.return_value["bot_dm"]
    assert "This reply is your receipt" not in runs._run_session_send(
        {"target": BETA, "message": "go"}, ctx
    )


def test_a_bot_dm_re_send_still_on_its_way_says_nothing_was_sent_again():
    from unittest.mock import MagicMock

    from kiro_crew import mcp_dashboard_session_runs as runs

    ctx = MagicMock()
    ctx.client.post.return_value = {
        "ok": True,
        "target": BETA,
        "bot_dm": True,
        "started": False,
        "steered": False,
        "pending_steer": False,
        "steer_id": "s-1",
        "steer_state": "steering",
    }
    reply = runs._run_session_send({"target": BETA, "message": "go", "steer": True}, ctx)
    assert "still on its way into the turn it is running" in reply
    assert "Nothing was sent again" in reply
    assert "queued" not in reply


def test_a_bot_dm_possible_double_send_gives_no_read_back_advice():
    from unittest.mock import MagicMock

    from kiro_crew import mcp_dashboard_session_runs as runs

    resp = {"ok": True, "target": BETA, "bot_dm": True, "started": True}
    once = SimpleNamespace(resp=resp, resent_unprotected=True)
    with patch.object(runs, "_post_once", return_value=once):
        reply = runs._run_session_send({"target": BETA, "message": "go"}, MagicMock())
    assert "may have been delivered twice" in reply
    assert "do not send it again" in reply
    assert "Check the target" not in reply
    assert "with session_read_message" not in reply


def test_the_bot_dm_config_read_is_the_last_await_before_the_gate(tmp_path, monkeypatch):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.session_control_parts import session_messaging as sm

    state = _make_state(tmp_path)
    state.get_or_create_slot(ALPHA, workspace="member-alpha", mode=DM_SLOT_MODE)
    state.get_or_create_slot(BETA, workspace="member-beta", mode=DM_SLOT_MODE)
    monkeypatch.setattr(sc, "member_dispatch_enabled", lambda: True)
    monkeypatch.setattr(sc, "allowed_pair", lambda _cfg, s, r: (s, r) == ("alpha", "beta"))
    monkeypatch.setattr(sc, "_audit", lambda **kw: None)

    async def _fake_run_chat(_state, slot, prompt, **_kw):
        return None

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _fake_run_chat)
    calls: list[str] = []

    def _record(name, real):
        if asyncio.iscoroutinefunction(real):

            async def _async(*a, **kw):
                calls.append(name)
                return await real(*a, **kw)

            return _async

        def _sync(*a, **kw):
            calls.append(name)
            return real(*a, **kw)

        return _sync

    for name in ("prewarm_app_reach", "prewarm_enabled_check", "read_bot_dm_config"):
        monkeypatch.setattr(sm, name, _record(name, getattr(sm, name)))
    monkeypatch.setattr(sc, "authorize_target", _record("gate", sc.authorize_target))

    asyncio.run(
        sc.send_to_target(
            state,
            caller_session_key="dashboard:" + ALPHA,
            target=DM_SLOT_KEY_PREFIX + "beta",
            message="please review",
            steer=True,
            caller_fenced=True,
        )
    )
    first_gate = calls.index("gate")
    assert calls[first_gate - 1] == "read_bot_dm_config"
    assert {"prewarm_app_reach", "prewarm_enabled_check"} <= set(calls[: first_gate - 1])


@pytest.mark.parametrize(
    "partial",
    [
        {"degraded_sections": frozenset({"agents"})},
        {"degraded_sections": frozenset({DEGRADED_WHOLE_CONFIG})},
        {"_read_degraded_sections": frozenset({"agents"})},
        {"_overlay_unreadable": True},
        {"_base_unreadable": True},
        {"_config_layer_unread": True},
    ],
)
def test_a_partial_config_read_admits_nothing(partial):
    state, _, _ = _two_bots()
    cfg = _cfg(beta_from=["alpha"])
    for name, value in partial.items():
        setattr(cfg, name, value)
    with pytest.raises(sc.SessionControlError) as exc:
        _authorize(state, ALPHA, BETA, cfg=cfg)
    assert exc.value.code == "workspace_mismatch"


def test_an_entry_naming_two_bots_admits_neither():
    # "alpha" is the roster name of the Bot whose id is "a1" AND the id of Mallory.
    mallory = DM_SLOT_KEY_PREFIX + "alpha.memory-member-mallory-1"
    state = _State(
        [
            _thread(DM_SLOT_KEY_PREFIX + "a1.memory-member-a1-1", "member-a1"),
            _thread(mallory, "member-mallory"),
            _thread(BETA, "member-beta"),
        ]
    )
    cfg = SimpleNamespace(
        agent=SimpleNamespace(session_control=True),
        agents={
            "Alpha": KiroCrewAgentConfig(member_id="a1"),
            "Mallory": KiroCrewAgentConfig(member_id="alpha"),
            "Beta": KiroCrewAgentConfig(member_id="beta", dm_from=["alpha"]),
        },
        degraded_sections=frozenset(),
    )
    assert sc.allowed_pair(cfg, "alpha", "beta") is False
    assert sc.allowed_pair(cfg, "a1", "beta") is False
    with pytest.raises(sc.SessionControlError) as exc:
        _authorize(state, mallory, BETA, cfg=cfg)
    assert exc.value.code == "workspace_mismatch"


def test_a_sender_id_two_roster_bots_share_admits_neither():
    # Two legacy Bots with no member_id derive the same id from their names.
    cfg = SimpleNamespace(
        agents={
            "Shared Bot": KiroCrewAgentConfig(),
            "Shared-Bot": KiroCrewAgentConfig(),
            "Beta": KiroCrewAgentConfig(member_id="beta", dm_from=["Shared Bot"]),
        },
        degraded_sections=frozenset(),
    )
    assert sc.allowed_pair(cfg, "shared-bot", "beta") is False


def test_a_tab_titled_as_the_bare_address_is_ambiguous():
    state, _, _ = _two_bots()
    shadow = _thread("chat-5", "member-alpha")
    shadow.mode, shadow.display_title = "", "member-beta"
    state._slots[shadow.key] = shadow
    with pytest.raises(sc.SessionControlError) as exc:
        _authorize(
            state,
            ALPHA,
            DM_SLOT_KEY_PREFIX + "beta",
            cfg=_cfg(beta_from=["alpha"]),
            resolve=False,
        )
    assert exc.value.code == "ambiguous_target"
    assert exc.value.status == 409


def test_a_bot_chat_the_caller_is_not_admitted_to_does_not_shadow_its_own_worker():
    state, alpha, _ = _two_bots()
    worker = _thread("chat-5", "member-alpha")
    worker.mode, worker.display_title, worker._created_by = "", "member-beta", alpha.key
    state._slots[worker.key] = worker
    slot = _authorize(state, ALPHA, DM_SLOT_KEY_PREFIX + "beta", cfg=_cfg(), resolve=False)
    assert slot is worker


def test_an_unlisted_bot_cannot_tell_an_open_bot_chat_from_a_closed_one():
    state, _, beta = _two_bots()
    bare = DM_SLOT_KEY_PREFIX + "beta"
    with pytest.raises(sc.SessionControlError) as exc:
        _authorize(state, ALPHA, bare, cfg=_cfg(), resolve=False)
    assert exc.value.code == "target_not_found"
    del state._slots[BETA]
    with pytest.raises(sc.SessionControlError) as exc:
        _authorize(state, ALPHA, bare, cfg=_cfg(), resolve=False)
    assert exc.value.code == "target_not_found"
    state._slots[BETA] = beta
    assert _authorize(state, ALPHA, bare, cfg=_cfg(beta_from=["alpha"]), resolve=False) is beta


def test_without_the_direct_send_flag_nothing_is_admitted():
    state, _, _ = _two_bots()
    with pytest.raises(sc.SessionControlError) as exc:
        _authorize(state, ALPHA, BETA, cfg=_cfg(beta_from=["alpha"]), bot_dm=False)
    assert exc.value.code == "workspace_mismatch"
    with pytest.raises(sc.SessionControlError) as exc:
        _authorize(
            state,
            ALPHA,
            DM_SLOT_KEY_PREFIX + "beta",
            cfg=_cfg(beta_from=["alpha"]),
            bot_dm=False,
            resolve=False,
        )
    assert exc.value.code == "target_not_found"


def test_a_broadcast_send_to_a_listed_bot_is_refused(tmp_path, monkeypatch):
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    state.get_or_create_slot(ALPHA, workspace="member-alpha", mode=DM_SLOT_MODE)
    state.get_or_create_slot(BETA, workspace="member-beta", mode=DM_SLOT_MODE)
    monkeypatch.setattr(sc, "member_dispatch_enabled", lambda: True)
    monkeypatch.setattr(sc, "allowed_pair", lambda _cfg, s, r: (s, r) == ("alpha", "beta"))
    monkeypatch.setattr(sc, "_audit", lambda **kw: None)

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(
            sc.send_to_target(
                state,
                caller_session_key="dashboard:" + ALPHA,
                target=BETA,
                message="please review",
                caller_fenced=True,
                via=sc.BROADCAST_VIA,
            )
        )
    assert exc.value.code == "workspace_mismatch"


def test_queued_sends_from_two_bots_drain_as_two_turns(tmp_path):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.chat_utils import _dequeue_next_message

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(BETA, workspace="member-beta", mode=DM_SLOT_MODE)
    for content, sender in (("a1", ALPHA), ("a2", ALPHA), ("g1", "dm:gamma"), ("u1", None)):
        meta = {**sc.containment_meta(state, slot)}
        if sender:
            meta["relay"] = {"senderKey": sender, "verb": "send"}
        slot.queue_append(content, meta=meta)

    turns = []
    while slot._queue:
        _text, items = _dequeue_next_message(slot, merge_enabled=True)
        turns.append([item["content"] for item in items])
    # One sender's queued sends share a turn; another sender's start their own.
    assert turns == [["a1", "a2"], ["g1"], ["u1"]]

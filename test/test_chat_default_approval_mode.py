"""The owner's start mode for a plain New chat (``dashboard.default_approval_mode``).

``POST /api/chat/slots`` seeds the machine owner's plain create that asks for it
(``start_mode_default: true``, sent by the browser's New chat entry points) through
``seed_slot_approval`` with the stored value, so the chat opens on Reads with the
``mode_change:trust_reads`` record under ``chat_default_mode``. Every other creation
path keeps the Normal it starts on today, a ceiling that denies Reads leaves the chat
on Normal and says so in the reply, and a declared YOLO grant is never touched. A
stored Trust opens the owner's chat on Trust with the owner marker
(``_trust_owner_set``), and no other creation path gets either.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from dashboard_owner_helpers import as_owner

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.loader_builders import _build_dashboard_config
from kiro_crew.dashboard import chat_default_mode, chat_handlers
from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
from kiro_crew.testing.wait import async_wait_until

#: What the browser's New chat entry points send.
NEW_CHAT = {"start_mode_default": True}


class _SelRecorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def log_api_access(self, **kw: Any) -> None:
        self.calls.append(kw)

    def log_tool_invocation(self, **kw: Any) -> None:
        self.calls.append(kw)

    def mode_changes(self) -> list[tuple[str, str]]:
        return [
            (c["caller"], c["operation"])
            for c in self.calls
            if str(c.get("operation", "")).startswith("mode_change:")
        ]


@pytest.fixture
def sel(_floor_monkeypatch: pytest.MonkeyPatch) -> _SelRecorder:
    import kiro_crew.sel as sel_mod

    recorder = _SelRecorder()
    _floor_monkeypatch.setattr(sel_mod, "sel", lambda: recorder)
    return recorder


@pytest.fixture
def cfg() -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.dashboard.default_approval_mode = "trust_reads"
    return cfg


@pytest.fixture
def state(tmp_path, cfg, _floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    from kiro_crew import approval_mode_policy

    state = _make_state(tmp_path)
    _floor_monkeypatch.setattr(chat_handlers, "KiroCrewConfig", SimpleNamespace(load=lambda: cfg))
    _floor_monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", lambda *a, **k: None)
    _floor_monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda mode: True)
    return state


async def _create(state: Any, body: dict, headers: dict | None = None) -> tuple[int, dict]:
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots", chat_handlers.api_chat_slot_create)
    async with TestClient(TestServer(as_owner(app))) as client:
        response = await client.post("/api/chat/slots", json=body, headers=headers or {})
        status, payload = response.status, await response.json()
        await async_wait_until(
            lambda: state._slots_broadcast_timer is None,
            describe=lambda: "a trailing slots push is still armed",
        )
    return status, payload


def _born(state: Any, before: set[str]) -> Any:
    (key,) = set(state._slots) - before
    return state._slots[key]


@pytest.mark.asyncio
async def test_the_owners_plain_new_chat_starts_on_reads(state, sel) -> None:
    before = set(state._slots)

    status, payload = await _create(state, NEW_CHAT)

    assert status == 200
    slot = _born(state, before)
    assert slot._trust_reads is True
    assert slot._trust is False
    assert "default_mode_refused" not in payload
    # The reply's row is what the composer's picker reads its mode from.
    assert payload["trust_reads"] is True
    assert sel.mode_changes() == [("chat_default_mode", "mode_change:trust_reads")]


@pytest.mark.asyncio
async def test_normal_seeds_nothing(state, cfg, sel) -> None:
    cfg.dashboard.default_approval_mode = "normal"
    before = set(state._slots)

    assert (await _create(state, NEW_CHAT))[0] == 200

    assert _born(state, before)._trust_reads is False
    assert sel.mode_changes() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        pytest.param({}, id="unmarked-create-such-as-an-app-page"),
        pytest.param({**NEW_CHAT, "name": "reopened"}, id="named-create"),
        pytest.param({**NEW_CHAT, "ephemeral": True}, id="ephemeral-helper"),
        pytest.param({**NEW_CHAT, "embed_app": "notes"}, id="app-page-chat"),
    ],
)
async def test_a_create_that_is_not_a_plain_new_chat_keeps_normal(state, sel, body) -> None:
    before = set(state._slots)

    assert (await _create(state, body))[0] == 200

    assert _born(state, before)._trust_reads is False
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_a_caller_past_the_owner_gate_with_no_named_teammate_keeps_normal(
    state, sel, _floor_monkeypatch
) -> None:
    """Passing the owner gate is not enough: a teammate's start needs who they are."""
    from kiro_crew.shared_crew import teammate_access

    _floor_monkeypatch.setattr(teammate_access, "teammate_passes_owner_gate", lambda r: True)
    before = set(state._slots)

    status, _ = await _create(state, NEW_CHAT, headers={"X-Test-User": "kiro-user.teammate-ana"})

    assert status == 200
    assert _born(state, before)._trust_reads is False
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_a_crewmates_chat_keeps_its_profile_seed(state, sel, _floor_monkeypatch) -> None:
    from kiro_crew.dashboard import crewmate_approval

    _floor_monkeypatch.setattr(crewmate_approval, "crewmate_name_for", lambda c, e: "mate")
    before = set(state._slots)

    assert (await _create(state, NEW_CHAT))[0] == 200

    slot = _born(state, before)
    assert slot._trust_reads is False
    # The Profile's seed at the first turn still finds an untouched slot.
    assert slot._member_approval_seeded is False


@pytest.mark.asyncio
async def test_a_ceiling_that_denies_reads_leaves_normal_and_says_why(
    state, sel, _floor_monkeypatch
) -> None:
    from kiro_crew import approval_mode_policy

    _floor_monkeypatch.setattr(
        approval_mode_policy, "session_mode_permitted", lambda mode: mode == "normal"
    )
    before = set(state._slots)

    status, payload = await _create(state, NEW_CHAT)

    assert status == 200
    assert _born(state, before)._trust_reads is False
    assert payload["default_mode_refused"] == "policy"
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_opening_a_chat_never_touches_a_yolo_grant(state, sel, _floor_monkeypatch) -> None:
    touched: list[str] = []
    _floor_monkeypatch.setattr(
        chat_handlers,
        "safety_override",
        lambda: SimpleNamespace(
            is_declared=True,
            is_active=lambda: True,
            deactivate=lambda *_a: touched.append("deactivate"),
            activate=lambda *_a: touched.append("activate"),
        ),
    )
    before = set(state._slots)

    assert (await _create(state, NEW_CHAT))[0] == 200

    assert _born(state, before)._trust_reads is True
    assert touched == []


@pytest.mark.parametrize(
    "raw, stored, start",
    [
        ("trust_reads", "trust_reads", "trust_reads"),
        # The old default a full save wrote into every config: All chats was never pressed.
        ("normal", "off", "normal"),
        ("normal_all_chats", "normal_all_chats", "normal"),
        ("trust", "trust", "trust"),
        ("approve_for_me", "approve_for_me", "approve_for_me"),
        ("off", "off", "normal"),
        ("yolo", "off", "normal"),
        (1, "off", "normal"),
        (None, "off", "normal"),
    ],
)
def test_a_stored_mode_reads_as_on_and_anything_else_as_off(
    raw: object, stored: str, start: str
) -> None:
    # An existing value reads as that mode's All chats being on; All chats off,
    # or a value that is no mode, starts new chats on Normal.
    built = _build_dashboard_config(set(), {"default_approval_mode": raw})
    assert built.default_approval_mode == stored
    assert chat_default_mode.configured_mode(SimpleNamespace(dashboard=built)) == start


def test_the_picker_names_normal_on_all_chats_normal() -> None:
    from kiro_crew.config.sections_dashboard import all_chats_choice, all_chats_stored

    # A Normal press is stored apart from a bare "normal", and the picker reads it back.
    assert all_chats_stored("normal") == "normal_all_chats"
    assert all_chats_choice(all_chats_stored("normal")) == "normal"
    for choice in ("off", "trust_reads", "approve_for_me", "trust"):
        assert all_chats_choice(all_chats_stored(choice)) == choice


def test_an_absent_key_reads_as_all_chats_off() -> None:
    built = _build_dashboard_config(set(), {})
    assert built.default_approval_mode == "off"
    assert chat_default_mode.configured_mode(SimpleNamespace(dashboard=built)) == "normal"
    assert chat_default_mode.configured_mode(SimpleNamespace()) == "normal"


@pytest.mark.asyncio
async def test_the_owners_plain_new_chat_starts_on_owner_set_trust(state, cfg, sel) -> None:
    cfg.dashboard.default_approval_mode = "trust"
    before = set(state._slots)

    status, payload = await _create(state, NEW_CHAT)

    assert status == 200
    slot = _born(state, before)
    assert slot._trust is True
    # The owner chose it, so it answers override cards as their own press does.
    assert slot._trust_owner_set is True
    assert slot._trust_reads is False
    assert "default_mode_refused" not in payload
    assert sel.mode_changes() == [("chat_default_mode", "mode_change:trust")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        pytest.param({}, id="unmarked-create-such-as-an-app-page"),
        pytest.param({**NEW_CHAT, "embed_app": "notes"}, id="app-page-chat"),
    ],
)
async def test_a_stored_trust_reaches_no_create_but_the_owners_plain_one(
    state, cfg, sel, body
) -> None:
    cfg.dashboard.default_approval_mode = "trust"
    before = set(state._slots)

    assert (await _create(state, body))[0] == 200

    slot = _born(state, before)
    assert slot._trust is False
    assert slot._trust_owner_set is False
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_a_caller_with_no_named_teammate_never_takes_a_stored_trust(
    state, cfg, sel, _floor_monkeypatch
) -> None:
    from kiro_crew.shared_crew import teammate_access

    cfg.dashboard.default_approval_mode = "trust"
    _floor_monkeypatch.setattr(teammate_access, "teammate_passes_owner_gate", lambda r: True)
    before = set(state._slots)

    status, _ = await _create(state, NEW_CHAT, headers={"X-Test-User": "kiro-user.teammate-ana"})

    assert status == 200
    slot = _born(state, before)
    assert slot._trust is False
    assert slot._trust_owner_set is False
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_a_pane_relayed_create_never_starts_on_trust(state, cfg, sel) -> None:
    """A relayed pane may give no standing grant, so a stored Trust does not reach it."""
    from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER

    cfg.dashboard.default_approval_mode = "trust"
    before = set(state._slots)

    status, _ = await _create(state, NEW_CHAT, headers={PANE_RELAY_MARKER: "1"})

    assert status == 200
    slot = _born(state, before)
    assert slot._trust is False
    assert slot._trust_owner_set is False
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_a_ceiling_that_denies_trust_leaves_normal_and_says_why(
    state, cfg, sel, _floor_monkeypatch
) -> None:
    from kiro_crew import approval_mode_policy

    cfg.dashboard.default_approval_mode = "trust"
    _floor_monkeypatch.setattr(
        approval_mode_policy, "session_mode_permitted", lambda mode: mode != "trust"
    )
    before = set(state._slots)

    status, payload = await _create(state, NEW_CHAT)

    assert status == 200
    slot = _born(state, before)
    assert slot._trust is False
    assert slot._trust_reads is False
    assert payload["default_mode_refused"] == "policy"
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_a_seed_by_default_never_writes_the_owner_marker(state, cfg, sel) -> None:
    """A crewmate Profile or a code channel seeds Trust without the owner marker."""
    from kiro_crew.dashboard.slot_approval_seed import seed_slot_approval

    cfg.dashboard.default_approval_mode = "normal"
    before = set(state._slots)
    assert (await _create(state, NEW_CHAT))[0] == 200
    slot = _born(state, before)

    assert seed_slot_approval(state, slot, "trust", caller="test") is True

    assert slot._trust is True
    assert slot._trust_owner_set is False


@pytest.mark.asyncio
async def test_a_teammate_cannot_set_the_owners_start_mode(
    tmp_path, sel, _floor_monkeypatch
) -> None:
    """A Shared Crew teammate who names no session passes the owner gate but may not
    choose the start mode, so config.json never takes it from them (from a session
    they may: ``test_teammate_session_turn_rights``)."""
    from unittest.mock import patch

    from kiro_crew.dashboard.handlers import files as files_mod
    from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
    from kiro_crew.shared_crew import teammate_access

    _floor_monkeypatch.setattr(teammate_access, "teammate_passes_owner_gate", lambda r: True)
    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    app = web.Application()
    app.router.add_put("/api/dashboard/config", files_mod.api_dashboard_config)
    with patch("kiro_crew.config.loader.config_path", return_value=path):
        async with TestClient(TestServer(as_owner(app))) as client:
            teammate = {"X-Test-User": "kiro-user.teammate-ana"}
            resp = await client.put(
                "/api/dashboard/config", json={"default_approval_mode": "trust"}, headers=teammate
            )
            assert resp.status == 403
            assert (await resp.json())["code"] == "default_approval_mode_owner_only"
            relayed = await client.put(
                "/api/dashboard/config",
                json={"default_approval_mode": "trust"},
                headers={PANE_RELAY_MARKER: "1"},
            )
            assert relayed.status == 403
            assert "default_approval_mode" not in path.read_text(encoding="utf-8")
            owner = await client.put(
                "/api/dashboard/config", json={"default_approval_mode": "trust"}
            )
            assert owner.status == 200
            assert "default_approval_mode" in path.read_text(encoding="utf-8")


#: What ``kirocrew chat --headless --approval-mode trust`` sends.
NAMED_TRUST = {"start_mode": "trust"}


@pytest.mark.asyncio
async def test_a_create_naming_trust_opens_on_trust_and_keeps_a_declared_grant(state, sel) -> None:
    from kiro_crew.safety_override import safety_override

    assert safety_override().activate_declared().active is True
    before = set(state._slots)

    status, payload = await _create(state, NAMED_TRUST)

    assert status == 200
    slot = _born(state, before)
    # The named mode wins over the stored Reads.
    assert (slot._trust, slot._trust_reads, slot._trust_owner_set) == (True, False, True)
    assert payload["trust"] is True and "default_mode_refused" not in payload
    # Opening a chat is not the selection that ends a declared grant.
    assert safety_override().is_active() is True
    assert safety_override().is_declared is True
    assert sel.mode_changes() == [("chat_default_mode", "mode_change:trust")]


@pytest.mark.asyncio
async def test_a_named_start_mode_reaches_a_crewmates_chat(state, sel, _floor_monkeypatch) -> None:
    """The caller chose it for this chat, so the crewmate skip of the stored mode does not apply."""
    from kiro_crew.dashboard import crewmate_approval

    _floor_monkeypatch.setattr(crewmate_approval, "crewmate_name_for", lambda c, e: "mate")
    before = set(state._slots)

    assert (await _create(state, NAMED_TRUST))[0] == 200

    assert _born(state, before)._trust is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "headers"),
    [
        pytest.param(
            NAMED_TRUST, {"X-Test-User": "kiro-user.teammate-ana"}, id="shared-crew-teammate"
        ),
        pytest.param(NAMED_TRUST, {PANE_RELAY_MARKER: "1"}, id="pane-relay"),
        pytest.param(
            {"start_mode": "trust_reads"}, {PANE_RELAY_MARKER: "1"}, id="pane-relay-trust-reads"
        ),
    ],
)
async def test_a_named_start_mode_reaches_no_create_but_the_owners(
    state, sel, _floor_monkeypatch, body, headers
) -> None:
    from kiro_crew.shared_crew import teammate_access

    _floor_monkeypatch.setattr(teammate_access, "teammate_passes_owner_gate", lambda r: True)
    before = set(state._slots)

    assert (await _create(state, body, headers=headers))[0] == 200

    slot = _born(state, before)
    assert slot._trust is False
    assert slot._trust_reads is False
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_a_ceiling_that_denies_a_named_trust_leaves_normal_and_says_why(
    state, sel, _floor_monkeypatch
) -> None:
    from kiro_crew import approval_mode_policy

    _floor_monkeypatch.setattr(
        approval_mode_policy, "session_mode_permitted", lambda mode: mode != "trust"
    )
    before = set(state._slots)

    status, payload = await _create(state, NAMED_TRUST)

    assert status == 200
    slot = _born(state, before)
    # Refused, never lowered to the Reads the ceiling would allow.
    assert (slot._trust, slot._trust_reads) == (False, False)
    assert payload["default_mode_refused"] == "policy"
    assert sel.mode_changes() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("named", ["normal", "yolo", 1])
async def test_a_named_start_mode_that_is_not_seedable_seeds_nothing(state, sel, named) -> None:
    """Neither the named value nor the stored Reads: the create asked for its own mode."""
    before = set(state._slots)

    assert (await _create(state, {"start_mode": named}))[0] == 200

    slot = _born(state, before)
    assert (slot._trust, slot._trust_reads) == (False, False)
    assert sel.mode_changes() == []


# -- a teammate's new chat starts on the default, as the owner's does ----------
# The decision record on teammates in a session, and the maintainer's standard
# that a teammate is treated as the owner.


def _teammate_create(state, *, app: str = ""):
    from aiohttp.test_utils import make_mocked_request
    from teammate_caller import publish_teammate

    app_ = web.Application()
    app_["state"] = state
    request = make_mocked_request("POST", "/api/chat/slots", app=app_)
    publish_teammate(request)
    if app:
        request["app"] = app
    return request


@pytest.fixture
def teammate_admitted(_floor_monkeypatch):
    from teammate_caller import TEAMMATE_INVITE, enable_teammates

    from kiro_crew.shared_crew import ssm_invites

    enable_teammates(_floor_monkeypatch)
    _floor_monkeypatch.setattr(ssm_invites, "_cache", {TEAMMATE_INVITE: {"secret_sha256": "x"}})
    return ssm_invites


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["trust", "trust_reads"])
async def test_a_teammates_new_chat_starts_on_the_default_audited_by_name(
    state, cfg, sel, teammate_admitted, mode
) -> None:
    from teammate_caller import TEAMMATE_SUBJECT

    cfg.dashboard.default_approval_mode = mode
    slot = state.get_or_create_slot("teammate-new")
    assert (
        await chat_default_mode.seed_new_chat(state, _teammate_create(state), slot, cfg, None) == ""
    )
    assert getattr(slot, "_" + mode) is True
    assert slot._trust_owner_set is (mode == "trust")
    assert (f"chat_default_mode:{TEAMMATE_SUBJECT}", f"mode_change:{mode}") in sel.mode_changes()


@pytest.mark.asyncio
async def test_a_revoked_teammates_new_chat_starts_on_normal(
    state, cfg, sel, teammate_admitted
) -> None:
    from teammate_caller import TEAMMATE_INVITE

    cfg.dashboard.default_approval_mode = "trust"
    teammate_admitted._cache.pop(TEAMMATE_INVITE)
    slot = state.get_or_create_slot("teammate-new")
    await chat_default_mode.seed_new_chat(state, _teammate_create(state), slot, cfg, None)
    assert slot._trust is False
    assert sel.mode_changes() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["bot", "app", "scheduled", "slack"])
async def test_a_teammates_create_of_a_chat_that_is_no_session_keeps_how_it_starts(
    state, cfg, sel, teammate_admitted, _floor_monkeypatch, kind
) -> None:
    from kiro_crew.dashboard import crewmate_approval

    cfg.dashboard.default_approval_mode = "trust"
    slot = state.get_or_create_slot("not-a-session")
    request = _teammate_create(state, app="some-app" if kind == "app" else "")
    if kind == "bot":
        _floor_monkeypatch.setattr(crewmate_approval, "crewmate_name_for", lambda c, e: "mate")
    elif kind == "scheduled":
        slot._origin = "cron"
    elif kind == "slack":
        slot._slack_linked = True
    await chat_default_mode.seed_new_chat(state, request, slot, cfg, None)
    assert slot._trust is False
    assert sel.mode_changes() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("turned_on", [True, False])
async def test_a_teammates_approve_for_me_start_is_audited_only_when_it_took_effect(
    state, cfg, sel, teammate_admitted, _floor_monkeypatch, turned_on
) -> None:
    from unittest.mock import AsyncMock

    from teammate_caller import TEAMMATE_SUBJECT

    from kiro_crew.dashboard import mode_scope

    cfg.dashboard.default_approval_mode = "approve_for_me"
    _floor_monkeypatch.setattr(
        "kiro_crew.approval_mode_policy.session_mode_permitted", lambda _m: True
    )
    _floor_monkeypatch.setattr(mode_scope, "approve_for_me_eligible", AsyncMock(return_value=True))
    _floor_monkeypatch.setattr(mode_scope, "save_widening", AsyncMock(return_value=True))
    _floor_monkeypatch.setattr(mode_scope, "approve_for_me_on", AsyncMock(return_value=turned_on))
    slot = state.get_or_create_slot("teammate-new")
    await chat_default_mode.seed_new_chat(state, _teammate_create(state), slot, cfg, None)
    named = [c for c in sel.calls if c.get("caller") == f"chat_default_mode:{TEAMMATE_SUBJECT}"]
    assert bool(named) is turned_on, "a refused activation is never recorded as enabled"


@pytest.mark.asyncio
async def test_a_teammates_approve_for_me_seed_revoked_while_it_saves_turns_nothing_on(
    state, cfg, sel, teammate_admitted, _floor_monkeypatch
) -> None:
    """One fence for both writes: a revoke while the proposal saves leaves no proposal
    taken and no live key."""
    from unittest.mock import AsyncMock

    from teammate_caller import TEAMMATE_INVITE

    from kiro_crew.dashboard import mode_scope

    cfg.dashboard.default_approval_mode = "approve_for_me"
    _floor_monkeypatch.setattr(
        "kiro_crew.approval_mode_policy.session_mode_permitted", lambda _m: True
    )
    _floor_monkeypatch.setattr(mode_scope, "approve_for_me_eligible", AsyncMock(return_value=True))

    fenced: list[bool] = []

    async def save_then_revoke(_state, _slots, _mode, *, pick, **_k):
        teammate_admitted._cache.pop(TEAMMATE_INVITE)
        fenced.append(pick.is_newest())  # the proposal's own write asks it
        return True

    async def turn_on(_state, _slot, still=None):
        return bool(still is None or still())

    _floor_monkeypatch.setattr(mode_scope, "save_widening", save_then_revoke)
    _floor_monkeypatch.setattr(mode_scope, "approve_for_me_on", turn_on)
    slot = state.get_or_create_slot("teammate-new")
    await chat_default_mode.seed_new_chat(state, _teammate_create(state), slot, cfg, None)
    assert fenced == [False]

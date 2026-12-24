"""``ctx.chat_slots.open(agent=, workspace=)``: a new slot's agent, judged as the route judges it.

An app that opens its own chat slot may name the agent and workspace the slot runs on
(App Kit seam level 24), as ``POST /api/chat/slots`` lets an app name the agent of a
slot it creates. What these tests pin is the refusal the route applies to an app, an
agent that would run the session as a Bot's own, and that it is decided by the same
resolution the route runs before anything is created; plus that an agent resolution
that cannot run refuses rather than stamping an unchecked agent.

The gateway's resolution is replaced by a recorder at ``chat_handlers``, the module the
SDK reads it from; no real config or agent file is read.
"""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused, ChatSlotSDK
from kiro_crew.dashboard import chat_handlers, slot_ownership
from kiro_crew.dashboard.slot_ownership import AGENT_CHECK_UNAVAILABLE

APP = "slot-probe"
KEY = f"{APP}-job-1"
#: Names a hang only; every awaited call here finishes on its own signal.
_BOUND = 30.0


class _Slot:
    def __init__(self, key: str, app: str, fields: dict[str, Any]) -> None:
        self.key = key
        self._app = app
        self.project = ""
        self.agent = fields.get("agent", "")
        self.workspace = fields.get("workspace", "default")
        self.model = fields.get("model", "")
        self.agent_kind = ""


class _State:
    def __init__(self) -> None:
        self._slots: dict[str, _Slot] = {}
        self.conversation_log = None
        self.created: list[dict[str, Any]] = []

    def get_slot(self, key: str) -> _Slot | None:
        return self._slots.get(key)

    def get_or_create_slot(self, *, name: str, app: str = "", **fields: Any) -> _Slot:
        self.created.append({"name": name, "app": app, **fields})
        return self._slots.setdefault(name, _Slot(name, app, fields))

    def suspend_slots_push(self) -> Any:
        return contextlib.nullcontext()


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, _BOUND))


@pytest.fixture
def resolution(monkeypatch):
    """The route's resolution, recorded; answers a non-Bot agent bound to ``team``."""
    seen: dict[str, Any] = {"calls": [], "denials": []}
    cfg = SimpleNamespace(workspaces={})
    bindings = SimpleNamespace(requested_resolved=True, workspace_dir="/ws/team", bot=False)

    async def _resolve(config, agent, *, project_dir=None, agent_kind=""):
        seen["calls"].append((config, agent, project_dir, agent_kind))
        return bindings

    monkeypatch.setattr(chat_handlers, "_resolved_birth_bindings", _resolve)
    monkeypatch.setattr(chat_handlers, "KiroCrewConfig", SimpleNamespace(load=lambda: cfg))
    monkeypatch.setattr(slot_ownership, "selects_bot_identity", lambda b: bool(b.bot))
    monkeypatch.setattr(
        chat_handlers, "_workspace_name_for_dir", lambda c, d: "team" if d == "/ws/team" else ""
    )
    monkeypatch.setattr(
        chat_handlers,
        "audit_app_slot_denial",
        lambda app, op, name, reason: seen["denials"].append((app, op, name, reason)),
    )
    seen["cfg"] = cfg
    seen["bindings"] = bindings
    return seen


def test_open_stamps_the_agent_and_the_workspace_it_is_bound_to(resolution):
    state = _State()
    slot, created = _run(ChatSlotSDK(APP).open(state, KEY, agent="reviewer"))
    assert created
    assert (slot.agent, slot.workspace) == ("reviewer", "team")
    assert resolution["calls"] == [(resolution["cfg"], "reviewer", None, "")]
    assert resolution["denials"] == []


def test_a_named_workspace_is_stamped_as_named(resolution):
    state = _State()
    slot, _ = _run(ChatSlotSDK(APP).open(state, KEY, agent="reviewer", workspace="other"))
    assert (slot.agent, slot.workspace) == ("reviewer", "other")


def test_a_workspace_alone_is_stamped_without_resolving_an_agent(resolution):
    state = _State()
    slot, _ = _run(ChatSlotSDK(APP).open(state, KEY, workspace="other"))
    assert (slot.agent, slot.workspace) == ("", "other")
    assert resolution["calls"] == []


def test_no_agent_leaves_the_slots_defaults_and_resolves_nothing(resolution):
    state = _State()
    _run(ChatSlotSDK(APP).open(state, KEY, agent=""))
    assert state.created == [{"name": KEY, "app": APP}]
    assert resolution["calls"] == []


def test_an_agent_that_runs_as_a_bot_is_refused_audited_and_creates_nothing(resolution):
    resolution["bindings"].bot = True
    state = _State()
    with pytest.raises(ChatSlotRefused, match="Bot"):
        _run(ChatSlotSDK(APP).open(state, KEY, agent="bots-own"))
    assert state.created == []
    assert resolution["denials"] == [
        (APP, "chat_slot_create", KEY, chat_handlers.BOT_IDENTITY_DENIED)
    ]


def test_an_agent_that_cannot_be_resolved_is_refused_and_creates_nothing(monkeypatch, resolution):
    async def _broken(*_args, **_kwargs):
        raise OSError("config unreadable")

    monkeypatch.setattr(chat_handlers, "_resolved_birth_bindings", _broken)
    state = _State()
    with pytest.raises(ChatSlotRefused, match="could not be checked"):
        _run(ChatSlotSDK(APP).open(state, KEY, agent="reviewer"))
    assert state.created == []
    assert resolution["denials"] == [(APP, "chat_slot_create", KEY, AGENT_CHECK_UNAVAILABLE)]


def test_an_unresolved_agent_is_stamped_as_named_like_the_route_stores_it(resolution):
    resolution["bindings"].requested_resolved = False
    state = _State()
    slot, _ = _run(ChatSlotSDK(APP).open(state, KEY, agent="not-yet"))
    assert slot.agent == "not-yet"


def test_the_agent_resolves_in_the_judged_projects_scope(monkeypatch, resolution):
    async def _judge(raw, *, caller):
        return "/work/repo", None

    monkeypatch.setattr(chat_handlers, "_resolved_birth_project", _judge)
    state = _State()
    slot, _ = _run(ChatSlotSDK(APP).open(state, KEY, project="repo", agent="reviewer"))
    assert resolution["calls"] == [(resolution["cfg"], "reviewer", "/work/repo", "")]
    assert slot.project == "/work/repo"


def test_an_existing_slot_keeps_its_agent_and_is_not_resolved(resolution):
    state = _State()
    state._slots[KEY] = _Slot(KEY, APP, {"agent": "first", "workspace": "w1"})
    slot, created = _run(ChatSlotSDK(APP).open(state, KEY, agent="second", workspace="w2"))
    assert not created
    assert (slot.agent, slot.workspace) == ("first", "w1")
    assert resolution["calls"] == []


def test_a_template_kind_resolves_and_judges_the_template_over_a_bot_of_its_name(
    monkeypatch, resolution
):
    """A Bot row named like the app's template does not refuse the template's slot."""
    template = SimpleNamespace(requested_resolved=True, workspace_dir="/ws/team", bot=False)
    bot_row = SimpleNamespace(requested_resolved=True, workspace_dir="", bot=True)

    async def _resolve(config, agent, *, project_dir=None, agent_kind=""):
        resolution["calls"].append((config, agent, project_dir, agent_kind))
        return template if agent_kind == "template" else bot_row

    monkeypatch.setattr(chat_handlers, "_resolved_birth_bindings", _resolve)
    state = _State()
    with pytest.raises(ChatSlotRefused, match="Bot"):
        _run(ChatSlotSDK(APP).open(state, KEY, agent="kirocrew-research"))
    resolution["denials"].clear()
    slot, created = _run(
        ChatSlotSDK(APP).open(state, KEY, agent="kirocrew-research", agent_kind="template")
    )
    assert created
    assert (slot.agent, slot.agent_kind, slot.workspace) == (
        "kirocrew-research",
        "template",
        "team",
    )
    assert resolution["calls"][-1] == (resolution["cfg"], "kirocrew-research", None, "template")
    assert resolution["denials"] == []


def test_the_first_slot_list_pushed_carries_the_kind_and_the_project(
    tmp_path, monkeypatch, resolution
):
    """Against the real slot store: no sidebar frame shows the slot before its stamps."""
    from chat_test_helpers import _make_state

    async def _judge(raw, *, caller):
        return "/work/repo", None

    monkeypatch.setattr(chat_handlers, "_resolved_birth_project", _judge)
    state = _make_state(tmp_path)
    state._slots_broadcast_last = float("-inf")  # idle, so the first push goes out at once
    frames: list[list[tuple[str, str]]] = []
    monkeypatch.setattr(
        state,
        "_do_slots_broadcast",
        lambda: frames.append([(s.agent_kind, s.project) for s in state._slots.values()]),
    )
    _run(
        ChatSlotSDK(APP).open(
            state, KEY, project="repo", agent="kirocrew-research", agent_kind="template"
        )
    )
    assert frames == [[("template", "/work/repo")]]


def test_a_template_kind_that_resolves_to_none_is_refused_and_creates_nothing(resolution):
    resolution["bindings"].requested_resolved = False
    state = _State()
    with pytest.raises(ChatSlotRefused, match="no template"):
        _run(ChatSlotSDK(APP).open(state, KEY, agent="missing", agent_kind="template"))
    assert state.created == []
    assert resolution["denials"] == [(APP, "chat_slot_create", KEY, "agent_choice_unavailable")]


def test_no_kind_stamps_none_on_the_slot(resolution):
    state = _State()
    slot, _ = _run(ChatSlotSDK(APP).open(state, KEY, agent="reviewer", agent_kind=""))
    assert slot.agent_kind == ""


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"agent": "reviewer", "agent_kind": "member"}, "template"),
        ({"agent": "reviewer", "agent_kind": 1}, "agent_kind"),
        ({"agent_kind": "template"}, "needs an agent"),
    ],
)
def test_a_kind_other_than_template_or_without_an_agent_is_refused(fields, message, resolution):
    state = _State()
    with pytest.raises(ValueError, match=message):
        _run(ChatSlotSDK(APP).open(state, KEY, **fields))
    assert state.created == []
    assert resolution["calls"] == []


@pytest.mark.parametrize("field", ["agent", "workspace"])
def test_a_field_that_is_not_text_is_refused_before_anything(field, resolution):
    state = _State()
    with pytest.raises(ValueError, match=field):
        _run(ChatSlotSDK(APP).open(state, KEY, **{field: 7}))
    assert state.created == []


def test_the_route_and_the_seam_share_one_resolution_that_rescans_once(monkeypatch):
    calls: list[tuple[str, Any]] = []
    answers = iter([False, True])

    def _resolve(cfg, agent, *, project_dir, validate_memory_files, selection_kind):
        calls.append((agent, project_dir))
        return SimpleNamespace(requested_resolved=next(answers))

    async def _rescan() -> bool:
        return True

    monkeypatch.setattr(chat_handlers, "resolve_agent_bindings", _resolve)
    monkeypatch.setattr("kiro_crew.config.loader_snapshots.rescan_before_refusal", _rescan)
    bindings = _run(chat_handlers._resolved_birth_bindings(object(), "tpl", project_dir="/p"))
    assert bindings.requested_resolved is True
    assert calls == [("tpl", "/p"), ("tpl", "/p")]


def test_a_member_pick_is_never_rescanned(monkeypatch):
    calls: list[str] = []

    def _resolve(cfg, agent, *, project_dir, validate_memory_files, selection_kind):
        calls.append(selection_kind)
        return SimpleNamespace(requested_resolved=False)

    async def _rescan() -> bool:  # pragma: no cover - asserted not to run
        raise AssertionError("a member pick is not rescanned")

    monkeypatch.setattr(chat_handlers, "resolve_agent_bindings", _resolve)
    monkeypatch.setattr("kiro_crew.config.loader_snapshots.rescan_before_refusal", _rescan)
    _run(
        chat_handlers._resolved_birth_bindings(object(), "m", project_dir=None, agent_kind="member")
    )
    assert calls == ["member"]


# ── a config that could not name the Bots ──────────────────────────────────


@pytest.fixture
def config_home(tmp_path, monkeypatch):
    """The loader's paths in ``tmp_path``, with no endorsed copy served for a bad read.

    As on a host where the sandbox does not seal the config files (Windows), an
    unparseable file loads as defaults and the load says so.
    """
    from kiro_crew.config import loader, loosening_provenance

    monkeypatch.setattr(loader, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(loader, "config_local_path", lambda: tmp_path / "config.local.json")
    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: False)
    return tmp_path


def _loaded(monkeypatch, home, *, base: str, overlay: str | None = None):
    """The real loader's build of *base* (and *overlay*), handed to the seam's config read."""
    from kiro_crew.config import loader

    (home / "config.json").write_text(base, encoding="utf-8")
    if overlay is not None:
        (home / "config.local.json").write_text(overlay, encoding="utf-8")
    cfg = loader.build_config(loader.read_config_document())
    monkeypatch.setattr(chat_handlers, "KiroCrewConfig", SimpleNamespace(load=lambda: cfg))
    return cfg


BOT_ROWS = '{"agents": {"bots-own": {"kiro_agent": "kirocrew"}}}'


@pytest.mark.parametrize(
    ("base", "overlay", "flag"),
    [
        ("{not json", None, "_base_unreadable"),
        (BOT_ROWS, "{not json", "_overlay_unreadable"),
    ],
)
def test_an_agent_on_a_config_that_could_not_be_read_is_refused_with_one_row(
    monkeypatch, resolution, config_home, base, overlay, flag
):
    """A defaults-only answer is no evidence the named agent is not a Bot."""
    cfg = _loaded(monkeypatch, config_home, base=base, overlay=overlay)
    assert getattr(cfg, flag) is True
    state = _State()
    with pytest.raises(ChatSlotRefused, match="could not be checked"):
        _run(ChatSlotSDK(APP).open(state, KEY, agent="bots-own"))
    assert state.created == []
    assert resolution["denials"] == [(APP, "chat_slot_create", KEY, AGENT_CHECK_UNAVAILABLE)]


def test_an_open_naming_no_agent_on_a_config_that_could_not_be_read_still_opens(
    monkeypatch, resolution, config_home
):
    """Only an agent the app names asks whether the config names the Bots."""
    cfg = _loaded(monkeypatch, config_home, base="{not json")
    assert cfg._base_unreadable is True
    state = _State()
    slot, created = _run(ChatSlotSDK(APP).open(state, KEY))
    assert created and not slot.agent
    again, created_again = _run(ChatSlotSDK(APP).open(state, KEY, agent="bots-own"))
    assert again is slot and not created_again
    assert resolution["denials"] == []


def test_an_agent_on_a_config_read_whole_is_judged_as_before(monkeypatch, resolution, config_home):
    cfg = _loaded(monkeypatch, config_home, base="{}")
    assert slot_ownership.bot_rows_unreadable(cfg) is False
    state = _State()
    slot, created = _run(ChatSlotSDK(APP).open(state, KEY, agent="reviewer"))
    assert created and slot.agent == "reviewer"
    assert resolution["denials"] == []


@pytest.mark.parametrize(
    ("loaded", "unreadable"),
    [
        (SimpleNamespace(), False),
        (SimpleNamespace(_base_unreadable=True), True),
        (SimpleNamespace(_overlay_unreadable=True), True),
        (SimpleNamespace(_read_degraded_sections=frozenset({"agents"})), True),
        (SimpleNamespace(_read_degraded_sections=frozenset({"*"})), True),
        (SimpleNamespace(_read_degraded_sections=frozenset({"knowledge"})), False),
        # The per-read marker wins over the process-wide one a repaired file left.
        (
            SimpleNamespace(
                _read_degraded_sections=frozenset(), degraded_sections=frozenset({"*"})
            ),
            False,
        ),
        (SimpleNamespace(degraded_sections=frozenset({"agents"})), True),
        (SimpleNamespace(_base_unreadable="yes"), False),
    ],
)
def test_the_bot_rows_are_unreadable_exactly_when_the_load_says_so(loaded, unreadable):
    assert slot_ownership.bot_rows_unreadable(loaded) is unreadable


def test_the_one_rule_refuses_a_bot_before_an_unreadable_config_and_no_config_at_all(
    monkeypatch,
):
    monkeypatch.setattr(slot_ownership, "selects_bot_identity", lambda b: bool(b.bot))
    bot, plain = SimpleNamespace(bot=True), SimpleNamespace(bot=False)
    broken = SimpleNamespace(_base_unreadable=True)
    rule = slot_ownership.app_agent_refusal
    assert rule(broken, bot) == slot_ownership.BOT_IDENTITY_DENIED
    assert rule(broken, plain) == AGENT_CHECK_UNAVAILABLE
    assert rule(None, plain) == AGENT_CHECK_UNAVAILABLE
    assert rule(SimpleNamespace(), plain) == ""
    # An agent the app did not name (a stamped default, its own slot's agent) is
    # judged on the Bot half alone.
    assert rule(broken, bot, named=False) == slot_ownership.BOT_IDENTITY_DENIED
    assert rule(broken, plain, named=False) == ""
    assert rule(None, plain, named=False) == ""

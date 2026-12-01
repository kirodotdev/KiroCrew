"""``ctx.members`` (seam level 33): an app creates, runs and retires Bots of its own only.

What is pinned, per ruling D6 A ("write only its own share"): the capability exists only
for a manifest that declares ``permissions.members`` as the literal ``true`` and a gateway
that wired its Application in, and every call re-reads that declaration and the owner's
sealed enable. A Bot is the app's own while its roster record names the app as its
source: a person's Bot and another app's are refused and never changed, and every Bot is
refused while the roster cannot be read whole. A create is the dashboard's create (the
Bot's own file, its binding named after it, a private store and workspace), so the
startup crewmate move treats it as any Bot; a retire is the dashboard's own delete, armed
with the Bot's id, whose teardown ends the Bot's thread; a turn is ``ctx.turns``'s, on
that thread, opened as that Bot. Every refusal writes a Security Event Log denial row
under ``app:<name>``, and the grant is shown at install, disclosed before a store install
and held to the wheel copy at adoption.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import llm_helpers, members
from kiro_crew.apps import app_members_sdk as members_sdk
from kiro_crew.apps import host_exec_grants, manager
from kiro_crew.apps.agent_turn_sdk import AgentTurnSDK
from kiro_crew.apps.app_members_sdk import AppMemberRefused, AppMembersSDK
from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
from kiro_crew.apps.permissions import format_permissions_summary
from kiro_crew.config.loader import KiroCrewConfig, update_config_locked
from kiro_crew.config.resolution import reset_degraded_observations
from kiro_crew.constants import WINDOWS_DEVICE_STEMS
from kiro_crew.eventlog import service as service_mod
from kiro_crew.execution_context import read_session_execution, resolve_member_execution
from kiro_crew.mate_config import has_mate_config
from kiro_crew.shared_crew import turn_gate

APP = "crew-app"
OTHER_APP = "other-app"
#: The test apps; each declares the grant in the ``granted`` fixture.
APPS = (APP, OTHER_APP)
#: Names a hang only; every awaited call here finishes on its own.
_BOUND = 60.0


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    """Every test writes into its own data home, never the live one."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "config.json").write_text("{}", encoding="utf-8")
    reset_degraded_observations()
    service_mod.set_service(None)
    yield
    service_mod.set_service(None)
    reset_degraded_observations()


@pytest.fixture()
def rows(monkeypatch) -> list[dict[str, Any]]:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink.rows


@pytest.fixture()
def granted(monkeypatch) -> dict[str, Any]:
    """Both apps declare the grant and stand enabled; each switchable."""
    state: dict[str, Any] = {"declares": True, "enabled": True}

    def _manifest(name: str) -> AppManifest | None:
        if name not in APPS:
            return None
        permissions = {"members": True, "agentTurns": True} if state["declares"] else {}
        return AppManifest.from_dict({"name": name, "version": "1.0.0", "permissions": permissions})

    monkeypatch.setattr(manager, "get_app_manifest", _manifest)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda n: state["enabled"])
    return state


class _Provider:
    async def cancel(self, *, wait_ack_timeout: float = 0.0) -> str:
        return "acked"


class _SessionMap:
    """The session map's two reads the delete's thread teardown makes."""

    def __init__(self, manager_: _Manager) -> None:
        self._manager = manager_

    def mapped_sids_by_key(self) -> dict[str, str]:
        return {key: f"sid-{n}" for n, key in enumerate(sorted(self._manager.live))}

    def has_hint(self, key: str) -> bool:
        return key in self._manager.live


class _Manager:
    """Records every session manager call; each ``get_or_create`` starts a session."""

    def __init__(self, *, plain: bool = False) -> None:
        self.events: list[tuple[Any, ...]] = []
        self.agents: dict[str, str] = {}
        self.members: dict[str, str] = {}
        self.live: set[str] = set()
        self.destroyed: list[str] = []
        self.on_destroy: Any = None
        #: Hand back a session started with no Bot, whatever was asked.
        self.plain = plain
        #: Run after a session starts and before it is handed back.
        self.on_open: Any = None
        self._session_map = _SessionMap(self)

    async def get_or_create(self, key: str, agent: str | None = None, **kwargs: Any):
        self.events.append(("get_or_create", key, str(agent), dict(sorted(kwargs.items()))))
        self.agents[key] = agent or ""
        self.members[key] = "" if self.plain else kwargs.get("crew_agent", "")
        self.live.add(key)
        if self.on_open is not None:
            await asyncio.to_thread(self.on_open)
        return _Provider(), True, False

    def get_agent(self, key: str) -> str:
        return self.agents.get(key, "")

    def get_agent_selection(self, key: str) -> tuple[str, str]:
        member = self.members.get(key, "")
        return ("member", member) if member else ("template", self.agents.get(key, ""))

    def release(self, key: str) -> None:
        self.events.append(("release", key))

    async def reset(self, key: str) -> None:
        self.events.append(("reset", key))

    async def destroy(self, key: str) -> None:
        self.destroyed.append(key)
        self.live.discard(key)
        if self.on_destroy is not None:
            self.on_destroy()

    async def refresh_defaults(self) -> None:
        self.events.append(("refresh_defaults",))

    def has_session(self, key: str) -> bool:
        return key in self.live


def _state(sessions: Any) -> SimpleNamespace:
    """The dashboard state the delete reads, around *sessions*."""
    return SimpleNamespace(
        sessions=sessions,
        crons=None,
        push_slots_update=lambda: None,
        push_refresh=lambda _kind: None,
    )


@pytest.fixture
def streamed(monkeypatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def _stream(provider: Any, message: str, **kwargs: Any) -> str:
        calls.append({"message": message, **kwargs})
        return "reply"

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    return calls


@pytest.fixture
def admitted(monkeypatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def _admit(work: Any, **kwargs: Any) -> Any:
        calls.append(kwargs)
        return await work

    monkeypatch.setattr(turn_gate, "run_admitted_or_raise", _admit)
    return calls


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, _BOUND))


def _sdk(app: str = APP, manager_: Any = None, *, turns: bool = True) -> AppMembersSDK:
    sessions = manager_ if manager_ is not None else _Manager()
    turn_sdk = AgentTurnSDK(app, lambda: sessions, lambda: None) if turns else None
    return AppMembersSDK(app, {"state": _state(sessions)}, turns=turn_sdk)


def _refused(coro: Any) -> str:
    with pytest.raises(AppMemberRefused) as caught:
        _run(coro)
    return caught.value.code


def _denials(rows: list[dict[str, Any]], operation: str) -> list[str]:
    return [
        r["error"]
        for r in rows
        if r["operation"] == operation and r["outcome"] == "denied" and r["caller"] == f"app:{APP}"
    ]


def _roster() -> dict[str, Any]:
    return dict(KiroCrewConfig.load().agents)


def _made() -> set[str]:
    """The roster's Bots that name one of the test apps as their source."""
    return {name for name, agent in _roster().items() if agent.source in APPS}


def _person_bot(name: str = "alice", *, source: str = "kirocrew") -> None:
    """A Bot a person made, written straight into the roster."""

    def mutate(doc: dict) -> dict:
        agents = doc.setdefault("agents", {})
        # The shipped default member first, as a fresh home's first load writes it, so
        # a hand-written Bot is never the roster's only Bot and so its default agent.
        agents.setdefault(
            "default", {"kiro_agent": "kirocrew", "workspace": "default", "memory_store": "default"}
        )
        agents[name] = {
            "kiro_agent": "kirocrew",
            "member_id": name,
            "memory_store": "default",
            "source": source,
            "description": "a person's Bot",
        }
        return doc

    update_config_locked(mutate=mutate)


def _create(app: str = APP, name: str = "Scout") -> Any:
    return _run(_sdk(app).create(name, description="finds work"))


def _thread(member: Any) -> str:
    """The Bot's own thread key, as the dashboard's thread for it derives it."""
    store = _roster()[member.name].memory_store
    return members.member_thread_session_alias(member.member_id, store)


# ── the declaration ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "value, declared", [(True, True), ("true", False), (1, False), (None, False)]
)
def test_only_a_literal_true_declares_it(value, declared) -> None:
    perms = Permissions.from_dict({"members": value})
    assert perms.members is declared
    assert ("members" in perms.to_dict()) is declared


def test_the_context_carries_it_only_for_a_declaring_manifest_on_a_wired_gateway(
    tmp_path,
) -> None:
    host = {"state": None}
    ctx = build_app_context(
        APP, tmp_path, permissions={"members": True, "agentTurns": True}, turn_host=host
    )
    assert isinstance(ctx.members, AppMembersSDK)
    assert ctx.members._turns is ctx.turns
    for perms in ({}, {"members": "true"}, {"members": False}):
        assert build_app_context(APP, tmp_path, permissions=perms, turn_host=host).members is None
    assert build_app_context(APP, tmp_path, permissions={"members": True}).members is None


def test_no_method_takes_an_app_name() -> None:
    import inspect

    for method in (AppMembersSDK.list, AppMembersSDK.create, AppMembersSDK.retire):
        assert "app" not in inspect.signature(method).parameters
    # Nor a template, an agent, a session key or an approval policy: the Bot runs as
    # every Bot does, on its own thread, under the turn gate.
    assert "template" not in inspect.signature(AppMembersSDK.create).parameters
    assert not {"app", "agent", "key", "thread", "approval_policy"} & set(
        inspect.signature(AppMembersSDK.run).parameters
    )


def test_the_install_summary_names_it() -> None:
    def _manifest(**perms: Any) -> AppManifest:
        return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})

    summary = format_permissions_summary(_manifest(members=True))
    assert "Bots:" in summary and "never changes or removes a Bot you made" in summary
    assert "Bots:" not in format_permissions_summary(_manifest())


def test_the_trust_prompt_discloses_it_before_install() -> None:
    disclosed = _disclosed_permissions_manifest({"permissions": {"members": True}})
    assert disclosed is not None and disclosed["permissions"]["members"] is True
    for value in ("true", False):
        disclosed = _disclosed_permissions_manifest({"permissions": {"members": value}})
        assert "members" not in ((disclosed or {}).get("permissions") or {})


def test_an_adopted_copy_may_declare_it_only_where_the_wheel_copy_does() -> None:
    def _baseline(**perms: Any) -> GrantBaseline:
        return GrantBaseline(permissions=Permissions.from_dict(perms), grants=None, approved=None)

    def _manifest(**perms: Any) -> AppManifest:
        return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})

    adopted = _manifest(members=True)
    assert widening_refusal(adopted, _baseline()) == "permission_widening"
    assert widening_refusal(adopted, _baseline(members=True)) is None
    assert widening_refusal(_manifest(), _baseline(members=True)) is None


def test_the_pin_tool_holds_the_grant_and_the_seam_at_level_thirty_three(
    monkeypatch, tmp_path
) -> None:
    from builtin_adoption_helpers import repository_manifest, write_tree
    from test_builtin_adoption_pins import _pin_tool

    tool = _pin_tool(monkeypatch)
    declared = repository_manifest(
        permissions={**repository_manifest()["permissions"], "members": True}
    )
    tree = write_tree(tmp_path / "declared", declared)
    assert tool._seam_level_uses(tree)["app.json permissions.members"] == 33
    source = "async def f(ctx):\n    return await ctx.members.create('x')\n"
    tree = write_tree(tmp_path / "seam", repository_manifest(), {"backend/crew.py": source})
    assert tool._seam_level_uses(tree)["ctx.members"] == 33


# ── the grant, read on every call ───────────────────────────────────────────


def test_every_call_is_refused_and_recorded_without_the_declaration(granted, rows) -> None:
    granted["declares"] = False
    sdk = _sdk()
    assert _refused(sdk.list()) == members_sdk.NOT_DECLARED
    assert _refused(sdk.create("Scout")) == members_sdk.NOT_DECLARED
    assert _refused(sdk.retire("scout")) == members_sdk.NOT_DECLARED
    assert _refused(sdk.run("scout", "hi")) == members_sdk.NOT_DECLARED
    assert _denials(rows, "app_member_list") == [members_sdk.NOT_DECLARED]
    assert _denials(rows, "app_member_create") == [members_sdk.NOT_DECLARED]
    assert _denials(rows, "app_member_retire") == [members_sdk.NOT_DECLARED]
    assert _denials(rows, "app_member_turn") == [members_sdk.NOT_DECLARED]
    assert _made() == set()


def test_a_disabled_app_creates_nothing(granted, rows) -> None:
    granted["enabled"] = False
    assert _refused(_sdk().create("Scout")) == members_sdk.NOT_ENABLED
    assert _denials(rows, "app_member_create") == [members_sdk.NOT_ENABLED]
    assert _made() == set()


def test_a_grant_that_cannot_be_read_refuses(monkeypatch, rows) -> None:
    def _broken(name: str) -> Any:
        raise OSError("unreadable")

    monkeypatch.setattr(manager, "get_app_manifest", _broken)
    assert members_sdk.grant_refusal(APP) == members_sdk.NOT_ENABLED
    assert _refused(_sdk().list()) == members_sdk.NOT_ENABLED
    assert _denials(rows, "app_member_list") == [members_sdk.NOT_ENABLED]


@pytest.mark.parametrize("name", ["kirocrew", "builtin", "package", "aim"])
def test_an_app_named_like_a_core_source_reaches_no_bot(monkeypatch, name) -> None:
    # Every Bot a person makes names a core source, so an app under that name would
    # read every one of them as its own; it holds no grant at all.
    monkeypatch.setattr(
        manager,
        "get_app_manifest",
        lambda n: AppManifest.from_dict(
            {"name": n, "version": "1.0.0", "permissions": {"members": True}}
        ),
    )
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda n: True)
    _person_bot("alice")
    assert members_sdk.grant_refusal(name) == members_sdk.RESERVED_NAME
    assert _refused(_sdk(name).list()) == members_sdk.RESERVED_NAME
    assert _refused(_sdk(name).retire("alice")) == members_sdk.RESERVED_NAME
    assert "alice" in _roster()


def _app_source(tmp_path: Path, sub: str, *, version: str, members: bool) -> Path:
    """An installable copy of the test app, declaring ``permissions.members`` or not."""
    src = tmp_path / sub / APP
    src.mkdir(parents=True)
    permissions: dict[str, Any] = {"storage": True}
    if members:
        permissions["members"] = True
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Crew App",
        "description": "Bots of its own",
        "author": "tester",
        "permissions": permissions,
    }
    (src / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    return src


@pytest.fixture()
def installs(monkeypatch) -> None:
    """Third-party installs allowed and the owner's enable standing, as after a trust."""
    from kiro_crew.apps import execution as execution_mod

    monkeypatch.setattr(execution_mod, "third_party_execution_allowed", lambda: True)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda n: True)


def test_an_update_that_adds_the_grant_waits_for_the_owner(tmp_path, installs) -> None:
    # The grant is an approved-grants family: an update that adds it is held back, and
    # the seam refuses until the owner approves it on the app's page.
    from kiro_crew.apps import members_grant
    from kiro_crew.apps.manager import enable_app, get_app, install_app, update_app

    installed = install_app(_app_source(tmp_path, "v1", version="1.0.0", members=False))
    assert installed.ok, installed.error
    assert enable_app(APP).ok
    assert members_sdk.grant_refusal(APP) == members_sdk.NOT_DECLARED
    updated = update_app(_app_source(tmp_path, "v2", version="2.0.0", members=True))
    assert updated.ok, updated.error
    row = get_app(APP)
    assert row is not None and row["membersGrant"] == {"approved": False, "staged": True}
    assert members_sdk.grant_refusal(APP) == members_sdk.NOT_APPROVED
    # The app's hook context still carries the declared flag; each call is refused.
    from kiro_crew.apps.manager import approved_manifest_permissions

    assert approved_manifest_permissions(row)["members"] is True
    assert _refused(_sdk().create("Scout")) == members_sdk.NOT_APPROVED
    assert _refused(_sdk().list()) == members_sdk.NOT_APPROVED
    assert _made() == set()

    consent = {members_grant.GRANT_FAMILY: [members_grant.GRANT_ENTRY]}
    approved = enable_app(APP, grants_consent=consent)
    assert approved.ok, approved.error
    assert get_app(APP)["membersGrant"] == {"approved": True, "staged": False}
    assert members_sdk.grant_refusal(APP) == ""


def test_an_install_approves_the_grant_its_trust_prompt_showed(tmp_path, installs) -> None:
    from kiro_crew.apps.manager import (
        approved_manifest_permissions,
        enable_app,
        get_app,
        install_app,
    )

    installed = install_app(_app_source(tmp_path, "v1", version="1.0.0", members=True))
    assert installed.ok, installed.error
    assert enable_app(APP).ok
    row = get_app(APP)
    assert row is not None and row["membersGrant"] == {"approved": True, "staged": False}
    assert members_sdk.grant_refusal(APP) == ""
    # The hook contexts are built from the approved permissions: the flag stays the
    # literal ``true`` there, so the app's own context still carries ``ctx.members``.
    permissions = approved_manifest_permissions(row)
    assert permissions["members"] is True
    host = {"state": None}
    assert build_app_context(APP, tmp_path, permissions=permissions, turn_host=host).members


def test_the_grant_is_an_explicit_only_staged_family() -> None:
    from kiro_crew.apps import members_grant, point_grants

    assert members_grant.GRANT_FAMILY in point_grants.point_grant_families()
    assert members_grant.GRANT_FAMILY in point_grants.explicit_only_grant_families()
    assert members_grant.members_grant_entries({"members": True}) == {"members": ["ownBots"]}
    for loose in ({"members": "true"}, {"members": 1}, {}):
        assert members_grant.members_grant_entries(loose) == {"members": []}


# ── create ──────────────────────────────────────────────────────────────────


def test_a_create_makes_a_private_bot_of_the_apps_own_on_its_own_file(granted, rows) -> None:
    member = _create()
    record = _roster()[member.name]
    assert record.source == APP
    # The dashboard create's shape: the Bot's own file, and the binding named after it.
    assert record.kiro_agent == member.name and has_mate_config(member.name)
    assert record.member_id == member.member_id
    assert record.description == "finds work"
    stores = KiroCrewConfig.load().memory_stores
    assert stores[record.memory_store].memory_version == 2
    assert stores[record.memory_store].owner_member_id == member.member_id
    allowed = [r for r in rows if r["operation"] == "app_member_create"]
    assert [r["outcome"] for r in allowed] == ["allowed"]
    assert allowed[0]["caller"] == f"app:{APP}"


def test_a_free_form_name_is_keyed_as_the_create_route_keys_it(granted) -> None:
    member = _create(name="Auto Scout")
    assert member.name == "auto-scout"
    assert member.display_name == "Auto Scout"


def test_a_device_name_keeps_its_id_off_the_windows_device_names(granted) -> None:
    member = _create(name="Nul")
    assert member.name == "Nul"
    assert member.member_id.casefold() not in WINDOWS_DEVICE_STEMS
    assert member.member_id.split("-", 1)[0] == "nul"
    assert has_mate_config("Nul")


@pytest.mark.parametrize(
    "name",
    ["", " Scout", "Scout\tTwo", "Line\nBreak", "..", "x" * 1000, 7, None],
)
def test_a_name_the_create_route_refuses_is_refused(granted, rows, name) -> None:
    assert _refused(_sdk().create(name)) == members_sdk.INVALID_NAME
    assert _denials(rows, "app_member_create") == [members_sdk.INVALID_NAME]
    assert _made() == set()


def test_a_credential_shaped_name_is_refused(granted, rows) -> None:
    from kiro_crew.testing.synthetic_credentials import github_classic

    name = github_classic(seed=31)
    assert _refused(_sdk().create(name)) == members_sdk.INVALID_NAME
    assert all(name not in json.dumps(r) for r in rows)


def test_a_description_is_cleaned_by_the_bot_description_rule(granted) -> None:
    # Control and format characters are dropped and blank runs collapsed, as for every
    # Bot description, before the roster and the Bot's own prompt render it.
    member = _run(_sdk().create("Scout", description="finds\x07 \u202ework\n\n\n\nmore  "))
    assert member.description == "finds work\n\nmore"
    assert _roster()[member.name].description == "finds work\n\nmore"


def test_a_description_the_bot_description_rule_refuses_is_refused(granted) -> None:
    from kiro_crew.members import MEMBER_DESCRIPTION_MAX_CHARS
    from kiro_crew.testing.synthetic_credentials import github_classic

    too_long = "x" * (MEMBER_DESCRIPTION_MAX_CHARS + 1)
    for description in (None, 5, too_long, f"token {github_classic(seed=32)}"):
        assert _refused(_sdk().create("Scout", description=description)) == (
            members_sdk.INVALID_DESCRIPTION
        )
    assert _made() == set()


def test_a_name_that_names_an_agent_is_refused(granted, rows) -> None:
    # The create route's refusal: the Bot's own file resolves under its key, and an agent
    # of that name (a user-level agent, or the Bot template) would read as that file.
    from kiro_crew.config.paths import kiro_agents_dir

    agents = kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "helper.json").write_text(
        json.dumps({"name": "helper", "description": "an operator agent"}), encoding="utf-8"
    )
    for name in ("helper", "kirocrew"):
        assert _refused(_sdk().create(name)) == members_sdk.NAME_IS_AN_AGENT
    assert _made() == set()
    assert not has_mate_config("helper")
    assert _denials(rows, "app_member_create") == [members_sdk.NAME_IS_AN_AGENT] * 2


def test_the_apps_bots_are_counted_from_the_roster(granted, monkeypatch) -> None:
    monkeypatch.setattr(members_sdk, "MAX_OWNED_MEMBERS", 1)
    first = _create()
    assert _refused(_sdk().create("Second")) == members_sdk.TOO_MANY_MEMBERS
    # Another app's Bot and a person's Bot hold none of this app's places.
    _create(OTHER_APP, "Other Scout")
    _person_bot("alice")

    def delete(doc: dict) -> dict:
        del doc["agents"][first.name]
        return doc

    update_config_locked(mutate=delete)
    assert _create(name="Second").name == "Second"


def test_a_persons_bot_is_never_taken_over_by_name(granted, rows) -> None:
    _person_bot("alice")
    before = _roster()["alice"]
    assert _refused(_sdk().create("alice")) == members_sdk.NAME_TAKEN
    assert _roster()["alice"] == before
    assert _denials(rows, "app_member_create") == [members_sdk.NAME_TAKEN]


def test_an_unreadable_roster_refuses(granted, rows) -> None:
    _create()
    from kiro_crew.config import config_path

    Path(config_path()).write_text("{not json", encoding="utf-8")
    assert _refused(_sdk().list()) == members_sdk.ROSTER_UNREADABLE
    assert _refused(_sdk().create("Second")) == members_sdk.ROSTER_UNREADABLE
    assert _denials(rows, "app_member_list") == [members_sdk.ROSTER_UNREADABLE]
    assert Path(config_path()).read_text(encoding="utf-8") == "{not json"


def test_a_create_that_fails_part_way_leaves_no_bot_store_or_file(
    granted, rows, monkeypatch
) -> None:
    from kiro_crew import memory_stores

    def _fail(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(memory_stores, "persist_member_config", _fail)
    before = set(KiroCrewConfig.load().memory_stores)
    assert _refused(_sdk().create("Scout")) == members_sdk.WRITE_FAILED
    assert _made() == set()
    assert not has_mate_config("Scout")
    assert set(KiroCrewConfig.load().memory_stores) == before
    failed = [r for r in rows if r["operation"] == "app_member_create"]
    assert [(r["outcome"], r["error"]) for r in failed] == [("failed", members_sdk.WRITE_FAILED)]


def test_a_create_whose_enable_went_while_it_waited_makes_nothing(
    granted, rows, monkeypatch
) -> None:
    # The grant is read again under the create's lock, so a revoke that landed while the
    # create waited for it makes no Bot.
    asked: list[str] = []
    real = members_sdk.grant_refusal

    def _grant(app: str) -> str:
        asked.append(app)
        return real(app) if len(asked) == 1 else members_sdk.NOT_ENABLED

    monkeypatch.setattr(members_sdk, "grant_refusal", _grant)
    assert _refused(_sdk().create("Scout")) == members_sdk.NOT_ENABLED
    assert asked == [APP, APP]
    assert _made() == set()


def test_a_create_refreshes_the_session_defaults(granted) -> None:
    sessions = _Manager()
    _run(_sdk(manager_=sessions).create("Scout"))
    assert ("refresh_defaults",) in sessions.events


# ── the startup crewmate move ───────────────────────────────────────────────


def test_the_crewmate_move_treats_an_apps_bot_as_any_bot_on_its_own_file(granted) -> None:
    # The boot move gives every Bot still bound to an agent its own file and moves it
    # there. An app's Bot is made on its own file, as the dashboard makes one, so the
    # move finds nothing to do for it, whatever its source.
    from kiro_crew import mate_config_migration

    member = _create()
    twin = _create(name="Twin")

    def as_a_persons(doc: dict) -> dict:
        doc["agents"][twin.name]["source"] = "kirocrew"
        return doc

    update_config_locked(mutate=as_a_persons)
    before = _roster()
    candidates = mate_config_migration._candidates(KiroCrewConfig.load())
    assert member.name not in candidates and twin.name not in candidates
    mate_config_migration.migrate_existing_crewmates(KiroCrewConfig.load())
    after = _roster()
    assert (after[member.name], after[twin.name]) == (before[member.name], before[twin.name])


def test_a_bot_keeps_its_agent_and_its_thread_through_a_restart(
    granted, streamed, admitted
) -> None:
    from kiro_crew import mate_config_migration

    member = _create()
    _run(_sdk(manager_=_Manager()).run(member.member_id, "before"))
    mate_config_migration.migrate_existing_crewmates(KiroCrewConfig.load())
    execution = resolve_member_execution(KiroCrewConfig.load(), member.name)
    assert execution.template_id == read_session_execution(_thread(member)).template_id
    sessions = _Manager()
    assert _run(_sdk(manager_=sessions).run(member.member_id, "after")) == "reply"
    assert sessions.events[0][1:3] == (_thread(member), execution.template_id)


# ── list ────────────────────────────────────────────────────────────────────


def test_the_list_holds_the_apps_own_bots_only(granted) -> None:
    mine = _create()
    theirs = _create(OTHER_APP, "Other Scout")
    _person_bot("alice")
    assert [m.member_id for m in _run(_sdk().list())] == [mine.member_id]
    assert [m.member_id for m in _run(_sdk(OTHER_APP).list())] == [theirs.member_id]


def test_the_roster_record_alone_names_a_bots_app(granted) -> None:
    # Pins the hand-back an uninstall does not make: a Bot whose record names the app is
    # the app's, whoever wrote it, so the Bots an earlier install of the same app left on
    # the crew are this one's too, and an owner hands a Bot to an app by naming the app
    # as its source.
    # A Bot of the app's own first: a row written into an otherwise empty roster would be
    # the only Bot, and so the default agent, which no retire removes.
    mine = _create()
    _person_bot("left-behind", source=APP)
    assert [m.member_id for m in _run(_sdk().list())] == [mine.member_id, "left-behind"]
    assert _run(_sdk().retire("left-behind")) is True
    assert "left-behind" not in _roster()


def test_a_bot_that_no_longer_names_the_app_is_left_out(granted) -> None:
    member = _create()

    def mutate(doc: dict) -> dict:
        doc["agents"][member.name]["source"] = "kirocrew"
        return doc

    update_config_locked(mutate=mutate)
    assert _run(_sdk().list()) == ()


# ── retire ──────────────────────────────────────────────────────────────────


def test_a_retire_deletes_the_apps_own_bot(granted, rows) -> None:
    member = _create()
    store = _roster()[member.name].memory_store
    assert _run(_sdk().retire(member.member_id)) is True
    assert member.name not in _roster()
    # The memory store is kept, as every delete keeps one.
    assert store in KiroCrewConfig.load().memory_stores
    outcomes = [r["outcome"] for r in rows if r["operation"] == "app_member_retire"]
    assert outcomes == ["allowed"]


def test_a_retire_ends_a_turn_the_bot_is_running(granted, rows, admitted, monkeypatch) -> None:
    # The turn runs on the Bot's own thread, which the delete's teardown destroys, so a
    # retire never leaves the Bot working.
    member = _create()
    sessions = _Manager()

    async def scenario() -> list[str]:
        started = asyncio.Event()
        ended = asyncio.Event()
        sessions.on_destroy = ended.set

        async def _stream(provider: Any, message: str, **kwargs: Any) -> str:
            started.set()
            await asyncio.wait_for(ended.wait(), _BOUND)
            raise RuntimeError("the session was destroyed")

        monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
        sdk = _sdk(manager_=sessions)
        turn = asyncio.create_task(sdk.run(member.member_id, "work"))
        await asyncio.wait_for(started.wait(), _BOUND)
        assert await sdk.retire(member.member_id) is True
        with pytest.raises(RuntimeError):
            await asyncio.wait_for(turn, _BOUND)
        return [e[1] for e in sessions.events if e[0] == "get_or_create"]

    opened = _run(scenario())
    assert opened and set(opened) <= set(sessions.destroyed)
    assert member.name not in _roster()


def test_a_persons_bot_is_never_retired(granted, rows) -> None:
    _person_bot("alice")
    before = _roster()["alice"]
    assert _refused(_sdk().retire("alice")) == members_sdk.NOT_OWNED
    assert _roster()["alice"] == before
    assert _denials(rows, "app_member_retire") == [members_sdk.NOT_OWNED]


def test_another_apps_bot_is_never_retired(granted, rows) -> None:
    theirs = _create(OTHER_APP, "Other Scout")
    assert _refused(_sdk().retire(theirs.member_id)) == members_sdk.NOT_OWNED
    assert theirs.name in _roster()


def test_a_bot_a_person_now_holds_is_never_retired(granted, rows) -> None:
    member = _create()

    def mutate(doc: dict) -> dict:
        doc["agents"][member.name]["source"] = "kirocrew"
        return doc

    update_config_locked(mutate=mutate)
    assert _refused(_sdk().retire(member.member_id)) == members_sdk.NOT_OWNED
    assert member.name in _roster()


def test_a_retire_follows_a_rename_by_member_id(granted) -> None:
    member = _create()

    def rename(doc: dict) -> dict:
        record = doc["agents"].pop(member.name)
        doc["agents"]["renamed"] = record
        doc["memory_stores"][record["memory_store"]]["owner_member"] = "renamed"
        return doc

    update_config_locked(mutate=rename)
    assert _run(_sdk().retire(member.member_id)) is True
    assert "renamed" not in _roster()


def test_a_bot_the_owner_already_deleted_answers_false(granted) -> None:
    member = _create()

    def delete(doc: dict) -> dict:
        del doc["agents"][member.name]
        return doc

    update_config_locked(mutate=delete)
    assert _run(_sdk().retire(member.member_id)) is False


def test_the_default_agent_is_not_retired(granted, rows) -> None:
    member = _create()

    def make_default(doc: dict) -> dict:
        doc["default_agent"] = member.name
        return doc

    update_config_locked(mutate=make_default)
    assert _refused(_sdk().retire(member.member_id)) == members_sdk.MEMBER_IS_DEFAULT
    assert member.name in _roster()
    assert _denials(rows, "app_member_retire") == [members_sdk.MEMBER_IS_DEFAULT]


def test_a_retire_the_delete_finds_changed_is_refused(granted, rows, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import agents as agents_mod

    member = _create()
    store = _roster()[member.name].memory_store
    asked: list[dict[str, Any]] = []

    async def _changed(state: Any, name: str, **kwargs: Any) -> str:
        asked.append({"name": name, **kwargs})
        return "identity_changed"

    monkeypatch.setattr(agents_mod, "_delete_crew_member", _changed)
    assert _refused(_sdk().retire(member.member_id)) == members_sdk.MEMBER_CHANGED
    # The delete is armed with the Bot's id, source and store, so a Bot re-made under
    # the name, or a person's Bot on the kept store, is kept.
    assert asked == [
        {
            "name": member.name,
            "expected_member_id": member.member_id,
            "armed": True,
            "expected_source": APP,
            "expected_store": store,
            "caller": f"app:{APP}",
            "source": "app_context",
        }
    ]
    assert member.name in _roster()
    assert _denials(rows, "app_member_retire") == [members_sdk.MEMBER_CHANGED]


def test_the_shared_delete_holds_the_raw_record_to_the_expected_fields(granted) -> None:
    from kiro_crew.dashboard.handlers import agents as agents_mod

    member = _create()
    store = _roster()[member.name].memory_store

    def _delete(source: str, memory_store: str) -> str:
        return _run(
            agents_mod._delete_crew_member(
                None,
                member.name,
                expected_member_id=member.member_id,
                armed=True,
                expected_source=source,
                expected_store=memory_store,
            )
        )

    # A Bot with the same id but another source or store is not the one asked for.
    assert _delete("kirocrew", store) == "identity_changed"
    assert _delete(APP, "member-other") == "identity_changed"
    assert member.name in _roster()
    assert _delete(APP, store) == "deleted"
    assert member.name not in _roster()


def test_a_retire_refreshes_the_session_defaults(granted) -> None:
    member = _create()
    sessions = _Manager()
    assert _run(_sdk(manager_=sessions).retire(member.member_id)) is True
    assert ("refresh_defaults",) in sessions.events


@pytest.mark.parametrize("member_id", ["", " scout", None, 4, "x" * 300])
def test_a_member_id_that_is_not_one_is_refused(granted, rows, member_id) -> None:
    assert _refused(_sdk().retire(member_id)) == members_sdk.INVALID_MEMBER
    assert _denials(rows, "app_member_retire") == [members_sdk.INVALID_MEMBER]


# ── run ─────────────────────────────────────────────────────────────────────


def test_a_turn_runs_on_the_bots_own_thread_through_the_turn_gate(
    granted, rows, streamed, admitted
) -> None:
    member = _create()
    sessions = _Manager()
    reply = _run(_sdk(manager_=sessions).run(member.member_id, "find one"))
    assert reply == "reply"
    key = _thread(member)
    assert key.startswith("dashboard:member-")
    running = resolve_member_execution(KiroCrewConfig.load(), member.name).template_id
    opened = [e for e in sessions.events if e[0] == "get_or_create"]
    assert opened == [
        ("get_or_create", key, running, {"crew_agent": member.name, "owning_app": APP})
    ]
    # The turn is ctx.turns': the hook gate under the app's identity, admitted as Crew
    # automation, the session kept.
    call = streamed[0]
    assert (call["app"], call["agent"], call["session_key"]) == (APP, member.name, key)
    assert call["approval_policy"] is llm_helpers.ToolApprovalPolicy.HOOK_BASED
    assert admitted and admitted[0]["automation"] is True
    assert sessions.events[-1] == ("release", key)
    bound = read_session_execution(key)
    assert bound is not None and bound.member_id == member.member_id
    turns = [r for r in rows if r["operation"] == "app_member_turn"]
    assert [r["outcome"] for r in turns] == ["allowed"]
    # Pinned: the turn writes no row to the thread's transcript.
    from kiro_crew.history import ConversationLog

    assert not ConversationLog().has_messages(key)


def test_a_thread_the_person_opened_first_still_runs_the_apps_turn(
    granted, rows, streamed, admitted
) -> None:
    # Opening the Bot's thread on the dashboard pins the Bot's own execution there; the
    # app's turn binds that same execution, so the thread stays the Bot's for both.
    from kiro_crew.execution_context import bind_session_execution

    member = _create()
    key = _thread(member)
    own = resolve_member_execution(KiroCrewConfig.load(), member.name)
    bind_session_execution(key, own, vouch=True)
    sessions = _Manager()
    sessions.live.add(key)
    assert _run(_sdk(manager_=sessions).run(member.member_id, "hi")) == "reply"
    assert _denials(rows, "app_member_turn") == []
    assert read_session_execution(key) == own


class _Verdicts:
    """A hook manager whose gate answers per agent name and records what it was asked."""

    def __init__(self, answers: dict[str, str]) -> None:
        self.answers = answers
        self.asked: list[str] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def on_tool_call(self, tool_name: str, *, agent: str = "", **kwargs: Any) -> Any:
        self.asked.append(agent)
        self.calls.append((tool_name, {"agent": agent, **kwargs}))
        return SimpleNamespace(action=self.answers.get(agent, "auto_approve"), reason=agent)

    def effective_denied_regexes(self, **kwargs: Any) -> list[str]:
        return []


@pytest.mark.parametrize(
    "bot, running, verdict",
    [
        # A profile bound to the agent holds even where the Bot's own name is looser.
        ("auto_approve", "deny", "deny"),
        ("deny", "auto_approve", "deny"),
        ("auto_approve", "allow", "allow"),
        ("allow", "auto_approve", "allow"),
        ("auto_approve", "auto_approve", "auto_approve"),
    ],
)
def test_a_bots_calls_are_judged_under_its_name_and_its_agent_the_stricter_winning(
    granted, streamed, admitted, bot, running, verdict
) -> None:
    member = _create()
    agent = resolve_member_execution(KiroCrewConfig.load(), member.name).template_id
    hooks = _Verdicts({member.name: bot, agent: running})
    sessions = _Manager()
    turns = AgentTurnSDK(APP, lambda: sessions, lambda: hooks)
    sdk = AppMembersSDK(APP, {"state": _state(sessions)}, turns=turns)
    _run(sdk.run(member.member_id, "go"))
    gate = streamed[0]["hooks"]
    assert gate is not hooks
    result = gate.on_tool_call("fs_write", agent=member.name, session_key=_thread(member))
    assert result.action == verdict
    assert set(hooks.asked) <= {member.name, agent} and member.name in hooks.asked
    # Every other attribute is the gateway's own hook manager.
    assert gate.effective_denied_regexes() == []


def test_the_two_name_gate_forwards_every_field_of_the_call(granted, streamed, admitted) -> None:
    # The stream builds the call's kwargs with ``hook_gate_kwargs(event)``; the Bot's
    # gate hands the gateway's gate all of them, session, app and identity included,
    # and changes only the agent it asks under.
    member = _create()
    agent = resolve_member_execution(KiroCrewConfig.load(), member.name).template_id
    hooks = _Verdicts({})
    sessions = _Manager()
    turns = AgentTurnSDK(APP, lambda: sessions, lambda: hooks)
    _run(AppMembersSDK(APP, {"state": _state(sessions)}, turns=turns).run(member.member_id, "go"))
    gate = streamed[0]["hooks"]
    fields = {
        "session_key": _thread(member),
        "app": APP,
        "app_run": ("", ""),
        "tool_kind": "edit",
        "raw_params": {"path": "a.txt"},
        "mcp_server_name": "notes",
        "mcp_tool_name": "write_note",
        "mcp_identity_trusted": True,
        "classifier_only": False,
    }
    gate.on_tool_call("fs_write", agent=member.name, **fields)
    assert hooks.calls == [
        ("fs_write", {**fields, "agent": member.name}),
        ("fs_write", {**fields, "agent": agent}),
    ]


@pytest.mark.parametrize(
    "title, call",
    [
        ("session_create", {"mcp_server_name": "kirocrew-dashboard", "mcp_tool_name": "x"}),
        ("@kirocrew-dashboard/session_send", {}),
        ("spawn_run", {"mcp_server_name": "kirocrew-core", "mcp_tool_name": "spawn_run"}),
        ("@kirocrew-core/workflow_run", {}),
        ("kirocrew-core___cron_add", {}),
        ("invoke_sub_agent", {"spawn_target": "helper"}),
        ("Task", {"harness_builtin_tool": "use_subagent"}),
    ],
)
def test_an_app_member_turn_that_tries_to_dispatch_is_refused_with_its_row(
    granted, rows, streamed, admitted, title, call
) -> None:
    # A session the turn started or drove would run outside the app's governance, so
    # the app's turn starts and drives none: refused before the gate is asked, however
    # permissive the gate, with a denial row under the app.
    from kiro_crew.apps.agent_turn_sdk import DELEGATION_REFUSED
    from kiro_crew.hooks import TOOL_DENY

    member = _create()
    hooks = _Verdicts({})
    sessions = _Manager()
    turns = AgentTurnSDK(APP, lambda: sessions, lambda: hooks)
    _run(AppMembersSDK(APP, {"state": _state(sessions)}, turns=turns).run(member.member_id, "go"))
    gate = streamed[0]["hooks"]
    verdict = gate.on_tool_call(title, agent=member.name, session_key=_thread(member), **call)
    assert verdict.action == TOOL_DENY and "another session" in verdict.reason
    assert verdict.security_deny is False
    assert hooks.calls == []
    assert _denials(rows, "app_member_turn") == [DELEGATION_REFUSED]
    # Any other call is still the gateway's to judge, under both names.
    assert gate.on_tool_call("fs_read", agent=member.name).action == "auto_approve"
    assert len(hooks.calls) == 2


def test_a_dashboard_turn_of_the_same_bot_still_dispatches(granted, streamed, admitted) -> None:
    # The refusal is the app's turn's own gate; nothing is left on the Bot's thread, so the
    # person's own turns there keep the gateway's gate, session control included.
    from kiro_crew.members import MEMBER_DISPATCH_SERVER

    member = _create()
    hooks = _Verdicts({})
    sessions = _Manager()
    turns = AgentTurnSDK(APP, lambda: sessions, lambda: hooks)
    _run(AppMembersSDK(APP, {"state": _state(sessions)}, turns=turns).run(member.member_id, "go"))
    key = _thread(member)
    verdict = hooks.on_tool_call(
        "session_create", agent=member.name, session_key=key, mcp_server_name=MEMBER_DISPATCH_SERVER
    )
    assert verdict.action == "auto_approve"
    bound = read_session_execution(key)
    assert bound is not None and bound.app == ""


def test_a_plain_turn_keeps_the_gateways_own_gate(streamed, admitted) -> None:
    hooks = _Verdicts({})
    sessions = _Manager()
    turns = AgentTurnSDK(APP, lambda: sessions, lambda: hooks)
    _run(turns.run(f"{APP}-plain-1", "go", agent="a1"))
    assert streamed[0]["hooks"] is hooks
    assert streamed[0]["agent"] == "a1"


def test_a_plain_turn_cannot_reach_a_bots_thread(granted, streamed) -> None:
    member = _create()
    sessions = _Manager()
    turns = AgentTurnSDK(APP, lambda: sessions, lambda: None)
    with pytest.raises(ValueError):
        _run(turns.run(_thread(member), "hi"))
    assert sessions.events == [] and streamed == []


def test_a_turn_needs_agent_turns_declared(granted, rows) -> None:
    member = _create()
    assert _refused(_sdk(turns=False).run(member.member_id, "hi")) == (
        members_sdk.TURNS_NOT_DECLARED
    )
    assert _denials(rows, "app_member_turn") == [members_sdk.TURNS_NOT_DECLARED]


def test_a_turn_on_a_persons_bot_opens_nothing(granted, rows, streamed) -> None:
    _person_bot("alice")
    sessions = _Manager()
    assert _refused(_sdk(manager_=sessions).run("alice", "hi")) == members_sdk.NOT_OWNED
    assert sessions.events == [] and streamed == []
    assert _denials(rows, "app_member_turn") == [members_sdk.NOT_OWNED]


def test_a_live_session_with_no_bot_record_is_refused(granted, rows, streamed) -> None:
    member = _create()
    sessions = _Manager()
    sessions.live.add(_thread(member))
    assert _refused(_sdk(manager_=sessions).run(member.member_id, "hi")) == (
        members_sdk.SESSION_NOT_MEMBER
    )
    assert [e for e in sessions.events if e[0] == "get_or_create"] == []
    assert streamed == []
    assert _denials(rows, "app_member_turn") == [members_sdk.SESSION_NOT_MEMBER]


def test_a_session_the_manager_did_not_start_as_the_bot_is_released_unused(
    granted, rows, streamed, admitted
) -> None:
    member = _create()
    sessions = _Manager(plain=True)
    assert _refused(_sdk(manager_=sessions).run(member.member_id, "hi")) == (
        members_sdk.SESSION_NOT_MEMBER
    )
    assert sessions.events[-1] == ("release", _thread(member))
    assert streamed == [] and admitted == []
    assert _denials(rows, "app_member_turn") == [members_sdk.SESSION_NOT_MEMBER]


def test_a_bot_that_stopped_being_the_apps_while_its_thread_opened_runs_nothing(
    granted, rows, streamed, admitted
) -> None:
    member = _create()
    key = _thread(member)
    sessions = _Manager()

    def hand_over() -> None:
        def mutate(doc: dict) -> dict:
            doc["agents"][member.name]["source"] = "kirocrew"
            return doc

        update_config_locked(mutate=mutate)

    sessions.on_open = hand_over
    assert _refused(_sdk(manager_=sessions).run(member.member_id, "hi")) == (members_sdk.NOT_OWNED)
    assert sessions.events[-1] == ("release", key)
    assert streamed == [] and admitted == []

"""``ctx.members`` (seam level 36): an app creates, runs and retires Bots of its own only.

What is pinned, per ruling D6 A ("write only its own share"): the capability exists only
for a manifest that declares ``permissions.members`` as the literal ``true`` and a gateway
that wired its Application in, and every call re-reads that declaration, the owner's
approval of it and the owner's sealed enable. A Bot is the app's own while its roster
record names the app as its source: a person's Bot and another app's are refused and
never changed, and every Bot is refused while the roster cannot be read whole. A create
is the dashboard's create (the Bot's own file, its binding named after it, a private
store and workspace), so the startup crewmate move treats it as any Bot; a retire is the
dashboard's own delete, armed with the Bot's id, whose teardown ends the Bot's thread.
A turn runs on the Bot's worker, on a session of the app's own keyed under the Bot's
thread (never the thread itself, which the teardown still reaches), through the
``ctx.turns`` gate under both the Bot's name and the agent it runs, and its worker spec
holds no tool that starts or schedules other work. Every refusal writes a Security Event
Log denial row under
``app:<name>``, and the grant is shown at install, held back on an update that adds it,
disclosed before a store install and held to the wheel copy at adoption.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import members
from kiro_crew.apps import app_members_sdk as members_sdk
from kiro_crew.apps import host_exec_grants, manager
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
from kiro_crew.mate_config import has_mate_config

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


@pytest.fixture(autouse=True, name="_isolated_home")
def isolated_home_fixture(tmp_path, _floor_monkeypatch):
    """Every test writes into its own data home, never the live one."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "config.json").write_text("{}", encoding="utf-8")
    reset_degraded_observations()
    service_mod.set_service(None)
    yield
    service_mod.set_service(None)
    reset_degraded_observations()


@pytest.fixture(name="rows")
def rows_fixture(monkeypatch) -> list[dict[str, Any]]:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink.rows


@pytest.fixture(name="granted")
def granted_fixture(monkeypatch) -> dict[str, Any]:
    """Both apps declare the grant and stand enabled; each switchable."""
    state: dict[str, Any] = {"declares": True, "enabled": True}

    def _manifest(name: str) -> AppManifest | None:
        if name not in APPS:
            return None
        permissions = {"members": True} if state["declares"] else {}
        return AppManifest.from_dict({"name": name, "version": "1.0.0", "permissions": permissions})

    monkeypatch.setattr(manager, "get_app_manifest", _manifest)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda n: state["enabled"])
    return state


class _SessionMap:
    """The session map's two reads the delete's thread teardown makes."""

    def __init__(self, manager_: _Manager) -> None:
        self._manager = manager_

    def mapped_sids_by_key(self) -> dict[str, str]:
        return {key: f"sid-{n}" for n, key in enumerate(sorted(self._manager.live))}

    def has_hint(self, key: str) -> bool:
        return key in self._manager.live


class _Provider:
    async def cancel(self, *, wait_ack_timeout: float = 0.0) -> str:
        return "acked"


class _Manager:
    """The session manager calls a create, a turn and a retire make, recorded.

    Each ``get_or_create`` starts a new session, live and mapped until it is destroyed,
    and ``get_agent`` answers the agent it was started with. *on_open* runs inside it,
    as anything that lands while a session opens does.
    """

    def __init__(self, on_open: Any = None) -> None:
        self.events: list[tuple[Any, ...]] = []
        self.live: set[str] = set()
        self.destroyed: list[str] = []
        self.opened: list[tuple[str, str, dict[str, Any]]] = []
        self.agents: dict[str, str] = {}
        self.on_open = on_open
        self._session_map = _SessionMap(self)

    async def get_or_create(self, key: str, agent: str | None = None, **kwargs: Any):
        self.events.append(("open", key))
        self.opened.append((key, str(agent), kwargs))
        self.agents[key] = agent or ""
        self.live.add(key)
        if self.on_open is not None:
            await asyncio.to_thread(self.on_open, key)
        return _Provider(), True, False

    def get_agent(self, key: str) -> str:
        return self.agents.get(key, "")

    def release(self, key: str) -> None:
        self.events.append(("release", key))

    async def reset(self, key: str) -> None:
        self.events.append(("reset", key))

    def has_session(self, key: str) -> bool:
        return key in self.live

    async def destroy(self, key: str) -> None:
        self.events.append(("destroy", key))
        self.destroyed.append(key)
        self.live.discard(key)

    async def refresh_defaults(self) -> None:
        self.events.append(("refresh_defaults",))


def _state(sessions: Any) -> SimpleNamespace:
    """The dashboard state the delete reads, around *sessions*."""
    return SimpleNamespace(
        sessions=sessions,
        crons=None,
        push_slots_update=lambda: None,
        push_refresh=lambda _kind: None,
    )


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, _BOUND))


def _sdk(app: str = APP, manager_: Any = None) -> AppMembersSDK:
    sessions = manager_ if manager_ is not None else _Manager()
    return AppMembersSDK(app, {"state": _state(sessions)})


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
    ctx = build_app_context(APP, tmp_path, permissions={"members": True}, turn_host=host)
    assert isinstance(ctx.members, AppMembersSDK)
    for perms in ({}, {"members": "true"}, {"members": False}):
        assert build_app_context(APP, tmp_path, permissions=perms, turn_host=host).members is None
    assert build_app_context(APP, tmp_path, permissions={"members": True}).members is None


def test_no_method_takes_an_app_name() -> None:
    import inspect

    for method in (
        AppMembersSDK.list,
        AppMembersSDK.create,
        AppMembersSDK.run,
        AppMembersSDK.retire,
    ):
        assert "app" not in inspect.signature(method).parameters
    # Only a create names an agent, one of the app's own (level 63,
    # ``test_app_members_agent``): a turn runs the Bot's worker and a list or a retire
    # reads no agent. No method takes a template: the Bot runs the conductor and its
    # worker as every Bot does, on its own file.
    for method in (AppMembersSDK.list, AppMembersSDK.run, AppMembersSDK.retire):
        assert "agent" not in inspect.signature(method).parameters
    assert "template" not in inspect.signature(AppMembersSDK.create).parameters


def test_the_install_summary_names_it() -> None:
    def _manifest(**perms: Any) -> AppManifest:
        return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})

    summary = format_permissions_summary(_manifest(members=True))
    assert "Bots:" in summary and "never changes or removes a bot you made" in summary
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


def test_the_pin_tool_holds_the_grant_and_the_seam_at_level_thirty_six(
    monkeypatch, tmp_path
) -> None:
    from builtin_adoption_helpers import repository_manifest, write_tree
    from test_builtin_adoption_pins import _pin_tool

    tool = _pin_tool(monkeypatch)
    declared = repository_manifest(
        permissions={**repository_manifest()["permissions"], "members": True}
    )
    tree = write_tree(tmp_path / "declared", declared)
    assert tool._seam_level_uses(tree)["app.json permissions.members"] == 36
    source = "async def f(ctx):\n    return await ctx.members.create('x')\n"
    tree = write_tree(tmp_path / "seam", repository_manifest(), {"backend/crew.py": source})
    assert tool._seam_level_uses(tree)["ctx.members"] == 36


# ── the grant, read on every call ───────────────────────────────────────────


def test_every_call_is_refused_and_recorded_without_the_declaration(granted, rows) -> None:
    granted["declares"] = False
    sdk = _sdk()
    assert _refused(sdk.list()) == members_sdk.NOT_DECLARED
    assert _refused(sdk.create("Scout")) == members_sdk.NOT_DECLARED
    assert _refused(sdk.retire("scout")) == members_sdk.NOT_DECLARED
    assert _refused(sdk.run("scout", "go")) == members_sdk.NOT_DECLARED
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


def test_a_retry_at_the_limit_is_told_the_name_is_taken(granted, monkeypatch) -> None:
    from kiro_crew.config.paths import kiro_agents_dir

    monkeypatch.setattr(members_sdk, "MAX_OWNED_MEMBERS", 2)
    _create(name="First")
    last = _create(name="Last")
    made = _made()
    # The create that took the last place went through and its answer was lost.
    assert _refused(_sdk().create("Last")) == members_sdk.NAME_TAKEN
    kiro_agents_dir().mkdir(parents=True, exist_ok=True)
    (kiro_agents_dir() / "helper.json").write_text(
        json.dumps({"name": "helper", "description": "an operator agent"}), encoding="utf-8"
    )
    assert _refused(_sdk().create("helper")) == members_sdk.NAME_IS_AN_AGENT
    assert _refused(_sdk().create("New")) == members_sdk.TOO_MANY_MEMBERS
    assert _made() == made and last.name in _roster()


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


def test_the_list_masks_free_text_as_the_roster_does(granted) -> None:
    # ``config.json`` is writable outside the create rule (an owner edit, an agents sync),
    # so a credential-shaped value read back is masked whole, as ``/v1/crew/bots`` masks it.
    from kiro_crew.dashboard.handlers.agents import _roster_mask
    from kiro_crew.testing.synthetic_credentials import github_classic

    mine = _create()
    # Benign text passes through unchanged.
    assert _run(_sdk().list()) == (mine,)
    assert mine.description == "finds work"
    token = f"token {github_classic(seed=33)}"

    def mutate(doc: dict) -> dict:
        doc["agents"][mine.name]["display_name"] = token
        doc["agents"][mine.name]["description"] = token
        return doc

    update_config_locked(mutate=mutate)
    (listed,) = _run(_sdk().list())
    assert token not in (listed.display_name, listed.description)
    assert listed.display_name == listed.description == _roster_mask(token)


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


def test_a_retire_ends_the_bots_thread_session(granted, rows) -> None:
    # The delete's own teardown: the Bot's thread session, live and mapped, is destroyed.
    member = _create()
    sessions = _Manager()
    key = _thread(member)
    sessions.live.add(key)
    assert _run(_sdk(manager_=sessions).retire(member.member_id)) is True
    assert key in sessions.destroyed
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


@pytest.mark.parametrize("member_id", ["", " scout", "Scout", "a/b", None, 4, "x" * 300])
def test_a_member_id_that_is_not_one_is_refused(granted, rows, member_id) -> None:
    # The member id rule (``members.validate_slug``), the one every member id follows.
    assert _refused(_sdk().retire(member_id)) == members_sdk.INVALID_MEMBER
    assert _refused(_sdk().run(member_id, "go")) == members_sdk.INVALID_MEMBER
    assert _denials(rows, "app_member_retire") == [members_sdk.INVALID_MEMBER]
    assert _denials(rows, "app_member_turn") == [members_sdk.INVALID_MEMBER]


# ── run ─────────────────────────────────────────────────────────────────────


@pytest.fixture()
def turning(monkeypatch) -> dict[str, list[dict[str, Any]]]:
    """Each streamed turn's and each admission's keywords; the Bot's worker runs on KAS."""
    from kiro_crew import llm_helpers, mate_worker
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.shared_crew import turn_gate

    seen: dict[str, list[dict[str, Any]]] = {"streams": [], "admits": []}

    async def _stream(provider: Any, message: str, **kwargs: Any) -> str:
        seen["streams"].append({"message": message, **kwargs})
        return "done"

    async def _admit(work: Any, **kwargs: Any) -> Any:
        seen["admits"].append(kwargs)
        return await work

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    monkeypatch.setattr(turn_gate, "run_admitted_or_raise", _admit)
    monkeypatch.setattr(
        mate_worker, "crewmate_worker_backend", lambda _cfg, _crew=None: ACP_BACKEND_KAS
    )
    return seen


def _turn_key(member: Any, app: str = APP) -> str:
    store = _roster()[member.name].memory_store
    return members.member_app_turn_session_key(member.member_id, store, app)


def test_a_turn_runs_on_the_bots_worker_on_a_session_of_the_apps_own(
    granted, rows, turning
) -> None:
    from kiro_crew.execution_context import read_session_execution
    from kiro_crew.llm_helpers import ToolApprovalPolicy
    from kiro_crew.mate_worker import MATE_WORKER_AGENT
    from kiro_crew.shared_crew.admission import OperationKind

    member = _create()
    sessions = _Manager()
    thread = _thread(member)
    sessions.live.add(thread)
    assert _run(_sdk(manager_=sessions).run(member.member_id, "find work")) == "done"
    key = _turn_key(member)
    # Its own session, keyed under the Bot's thread past the ``.memory-`` boundary the
    # delete's teardown reads, never the thread the person shares with the Bot.
    assert key != thread and key.startswith(thread + ".")
    # In the Bot's own workspace folder, resolved as its scheduled turn's is.
    from kiro_crew.config.loader_locations import (
        usable_workspace_dir_from_entry,
        workspace_dir_from_entry,
    )

    cfg = KiroCrewConfig.load()
    workspace = cfg.agents[member.name].workspace
    cwd = str(
        usable_workspace_dir_from_entry(cfg.workspaces.get(workspace), workspace, must_exist=False)
    )
    assert cwd != str(workspace_dir_from_entry(None))
    # A Bot with no pins starts on the default model and effort.
    assert sessions.opened == [
        (
            key,
            MATE_WORKER_AGENT,
            {
                "crew_agent": "",
                "owning_app": APP,
                "cwd": cwd,
                "model": None,
                "reasoning_effort_override": None,
            },
        )
    ]
    record = read_session_execution(key)
    assert (record.selection_kind, record.template_id, record.member_id, record.app) == (
        "template",
        MATE_WORKER_AGENT,
        member.member_id,
        APP,
    )
    assert record.store.store_id == _roster()[member.name].memory_store
    (stream,) = turning["streams"]
    assert stream["message"] == "find work"
    assert stream["approval_policy"] == ToolApprovalPolicy.HOOK_BASED
    # Judged under the Bot's name and the agent the session runs, as the app.
    assert (stream["agent"], stream["also_agent"], stream["app"]) == (
        member.name,
        MATE_WORKER_AGENT,
        APP,
    )
    (admit,) = turning["admits"]
    assert admit["automation"] is True and admit["operation"] == OperationKind.BACKGROUND
    # Whatever the key held ends before the session opens, and the session ends with
    # the turn; the thread is untouched.
    assert sessions.events == [("destroy", key), ("open", key), ("release", key), ("destroy", key)]
    assert thread in sessions.live
    assert [r["outcome"] for r in rows if r["operation"] == "app_member_turn"] == ["allowed"]


def _pin_bot(name: str, **fields: str) -> None:
    def mutate(doc: dict) -> dict:
        doc["agents"][name].update(fields)
        return doc

    update_config_locked(mutate=mutate)


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"model": "model-a", "reasoning_effort": "high"}, ("model-a", "high")),
        (
            {
                "model": "model-a",
                "reasoning_effort": "high",
                "worker_model": "model-b",
                "worker_reasoning_effort": "low",
            },
            ("model-b", "low"),
        ),
        ({"reasoning_effort": "high"}, (None, "high")),
    ],
)
def test_a_turn_starts_on_the_pair_a_hand_off_to_the_bots_worker_takes(
    granted, turning, fields, expected
) -> None:
    member = _create()
    _pin_bot(member.name, **fields)
    sessions = _Manager()
    assert _run(_sdk(manager_=sessions).run(member.member_id, "find work")) == "done"
    ((_key, _agent, opened),) = sessions.opened
    assert (opened["model"], opened["reasoning_effort_override"]) == expected


def test_a_turn_whose_model_the_harness_refuses_still_answers(granted, rows, turning) -> None:
    """A pin the harness does not serve is left out at session start, never a failed turn."""

    class _Refusing(_Manager):
        async def get_or_create(self, key: str, agent: str | None = None, **kwargs: Any):
            provider, is_new, resumed = await super().get_or_create(key, agent, **kwargs)
            # The session-start refusal: the pin is recorded as refused, the default runs.
            provider.client = SimpleNamespace(model_pin_refused=kwargs["model"], _model="")
            return provider, is_new, resumed

    member = _create()
    _pin_bot(member.name, model="model-unserved")
    sessions = _Refusing()
    assert _run(_sdk(manager_=sessions).run(member.member_id, "find work")) == "done"
    ((_key, _agent, opened),) = sessions.opened
    assert opened["model"] == "model-unserved"
    assert [r["outcome"] for r in rows if r["operation"] == "app_member_turn"] == ["allowed"]


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"model": "model-stale", "reasoning_effort": "max"}, (None, None)),
        (
            {"worker_model": "model-stale", "worker_reasoning_effort": "low"},
            (None, "low"),
        ),
    ],
)
def test_a_pin_the_workers_harness_refuses_is_dropped_before_the_turn_opens(
    granted, turning, monkeypatch, fields, expected
) -> None:
    """As a hand-off drops it: the Bot's own effort goes with its model, a worker effort stays."""
    from kiro_crew.dashboard import session_control

    def refuse_stale(model: str, backend: str) -> tuple[str, str | None]:
        return model, ("not served" if model == "model-stale" else None)

    monkeypatch.setattr(session_control, "_child_model_pin", refuse_stale)
    member = _create()
    _pin_bot(member.name, **fields)
    sessions = _Manager()
    assert _run(_sdk(manager_=sessions).run(member.member_id, "find work")) == "done"
    ((_key, _agent, opened),) = sessions.opened
    assert (opened["model"], opened["reasoning_effort_override"]) == expected


class _KasProvider(_Provider):
    def __init__(self, judged_ids: list[str]) -> None:
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
        from kiro_crew.agent_sdk.capabilities import capabilities_for

        self.capabilities = capabilities_for(ACP_BACKEND_KAS)
        self.client = SimpleNamespace(_model="model-a", kas_auto_judged_ids=judged_ids)
        self.switched: list[str] = []

    async def set_model(self, model: str) -> None:
        self.switched.append(model)


@pytest.mark.parametrize(
    ("judged_ids", "switched"),
    [(["auto", "model-a"], ["auto"]), (["model-a"], [])],
)
def test_a_turn_pinned_to_auto_moves_a_kas_start_onto_auto(
    granted, turning, judged_ids, switched
) -> None:
    """A KAS start inherits the workspace default; an Auto pin the session serves wins."""
    provider = _KasProvider(judged_ids)

    class _Kas(_Manager):
        async def get_or_create(self, key: str, agent: str | None = None, **kwargs: Any):
            _p, is_new, resumed = await super().get_or_create(key, agent, **kwargs)
            return provider, is_new, resumed

    member = _create()
    _pin_bot(member.name, worker_model="auto")
    sessions = _Kas()
    assert _run(_sdk(manager_=sessions).run(member.member_id, "find work")) == "done"
    assert provider.switched == switched


def test_each_turn_starts_a_fresh_session_on_the_same_key(granted, turning) -> None:
    member = _create()
    sessions = _Manager()
    sdk = _sdk(manager_=sessions)
    assert _run(sdk.run(member.member_id, "one")) == "done"
    # A restart between turns: the same Bot, read back by id, runs on the same key.
    (listed,) = _run(_sdk(manager_=sessions).list())
    assert listed.member_id == member.member_id
    assert _run(_sdk(manager_=sessions).run(listed.member_id, "two")) == "done"
    assert sessions.destroyed == [_turn_key(member)] * 4
    assert [m["message"] for m in turning["streams"]] == ["one", "two"]


def test_a_turns_reply_is_text_that_names_the_turn_in_its_audit_row(granted, rows, turning) -> None:
    member = _create()
    got = _run(_sdk(manager_=_Manager()).run(member.member_id, "go"))
    # Still the reply text for a caller that treats it as one.
    assert isinstance(got, str) and got == "done" and got.upper() == "DONE"
    assert isinstance(got, members_sdk.MemberTurnReply)
    prefix, _, digits = got.response_id.partition("_")
    assert prefix == "resp" and len(digits) == 32 and int(digits, 16) >= 0
    # The engine reported nothing for this turn, so there is no usage.
    assert got.usage is None
    (allowed,) = [r for r in rows if r["operation"] == "app_member_turn"]
    assert f"response={got.response_id}" in allowed["resources"]
    again = _run(_sdk(manager_=_Manager()).run(member.member_id, "go"))
    assert again.response_id != got.response_id


def test_a_turns_reply_copies_with_its_id_and_usage() -> None:
    import copy

    reply = members_sdk.MemberTurnReply(
        "done", response_id="resp_" + "a" * 32, usage={"credits": 2.0}
    )
    for again in (copy.copy(reply), copy.deepcopy(reply)):
        assert isinstance(again, members_sdk.MemberTurnReply) and again == "done"
        assert (again.response_id, again.usage) == (reply.response_id, reply.usage)


@pytest.mark.parametrize(
    ("billed", "usage"),
    [
        ({"credits": 1.5}, {"credits": 1.5}),
        (
            {"input_tokens": 10, "output_tokens": 5},
            {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        ),
        (
            {
                "input_tokens": 3,
                "cache_read_tokens": 40,
                "cache_creation_tokens": 7,
                "output_tokens": 5,
            },
            {"input_tokens": 50, "output_tokens": 5, "total_tokens": 55},
        ),
        ({"cost_usd": 0.25}, {"cost_usd": 0.25}),
        # A bad dollar cost is left out on its own.
        ({"cost_usd": float("nan"), "credits": 1.5}, {"credits": 1.5}),
        (
            {"cost_usd": True, "output_tokens": 5},
            {"input_tokens": 0, "output_tokens": 5, "total_tokens": 5},
        ),
        ({"cost_usd": -0.25}, None),
        ({}, None),
    ],
)
def test_a_turns_reply_carries_what_the_engine_billed_for_it(
    granted, turning, monkeypatch, billed: dict[str, Any], usage: Any
) -> None:
    from kiro_crew import llm_helpers
    from kiro_crew.acp.types import TurnUsage

    read: list[Any] = []

    def _billed(provider: Any, **_kw: Any) -> TurnUsage:
        read.append(provider)
        return TurnUsage(**billed)

    monkeypatch.setattr(llm_helpers, "provider_last_turn_usage", _billed)
    member = _create()
    got = _run(_sdk(manager_=_Manager()).run(member.member_id, "go"))
    assert got == "done" and got.usage == usage
    assert len(read) == 1, "the turn's billing is read once, from its own session"


def test_a_turn_a_crash_cut_off_is_never_resumed(granted, turning) -> None:
    # A turn the gateway lost left its session mapped on the key: the next turn ends it
    # before it opens, so it never loads that conversation.
    member = _create()
    sessions = _Manager()
    key = _turn_key(member)
    sessions.live.add(key)
    assert _run(_sdk(manager_=sessions).run(member.member_id, "again")) == "done"
    assert sessions.events[:2] == [("destroy", key), ("open", key)]


def test_the_writes_under_a_lock_run_through_the_cancellation_draining_hop(
    granted, turning, monkeypatch
) -> None:
    # A cancellation waits for the write to end, so the config lock (a create) and the
    # turn lock (a bind) are never released while a write still runs under them.
    from kiro_crew.dashboard import chat_utils_awaits

    drained: list[str] = []

    async def _drained(fn: Any, /, *args: Any) -> Any:
        drained.append(fn.__name__)
        return await asyncio.to_thread(fn, *args)

    monkeypatch.setattr(chat_utils_awaits, "drained_to_thread", _drained)
    member = _create()
    _run(_sdk().run(member.member_id, "go"))
    assert drained == ["_create_blocking", "_bind_turn_session"]


def test_a_turn_for_a_persons_bot_or_another_apps_bot_is_refused(granted, rows, turning) -> None:
    _person_bot("alice")
    theirs = _create(OTHER_APP, "Other Scout")
    sessions = _Manager()
    assert _refused(_sdk(manager_=sessions).run("alice", "go")) == members_sdk.NOT_OWNED
    assert _refused(_sdk(manager_=sessions).run(theirs.member_id, "go")) == members_sdk.NOT_OWNED
    assert sessions.opened == [] and turning["streams"] == []
    assert _denials(rows, "app_member_turn") == [members_sdk.NOT_OWNED] * 2


@pytest.mark.parametrize("backend", ["codex", "pi", ""])
def test_a_turn_is_refused_on_a_harness_that_cannot_hold_its_switch_offs(
    granted, rows, turning, monkeypatch, backend
) -> None:
    from kiro_crew import mate_worker

    member = _create()
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda _cfg, _crew=None: backend)
    sessions = _Manager()
    assert (
        _refused(_sdk(manager_=sessions).run(member.member_id, "go"))
        == members_sdk.HARNESS_UNSUPPORTED
    )
    assert sessions.opened == [] and turning["streams"] == []
    assert _denials(rows, "app_member_turn") == [members_sdk.HARNESS_UNSUPPORTED]


def test_a_bot_that_stopped_being_the_apps_while_its_session_opened_runs_nothing(
    granted, rows, turning
) -> None:
    member = _create()

    def hand_to_a_person(_key: str) -> None:
        def mutate(doc: dict) -> dict:
            doc["agents"][member.name]["source"] = "kirocrew"
            return doc

        update_config_locked(mutate=mutate)

    sessions = _Manager(on_open=hand_to_a_person)
    assert _refused(_sdk(manager_=sessions).run(member.member_id, "go")) == members_sdk.NOT_OWNED
    assert turning["streams"] == []
    assert sessions.destroyed == [_turn_key(member)] * 2
    assert _denials(rows, "app_member_turn") == [members_sdk.NOT_OWNED]


def test_a_held_session_that_is_not_the_bots_worker_is_released_unused(
    granted, rows, turning
) -> None:
    from kiro_crew.execution_context import bind_session_execution, read_session_execution

    member = _create()

    def rebind(key: str) -> None:
        current = read_session_execution(key)
        bind_session_execution(
            key, current.with_template("other", "other"), replace_existing=True, expected=current
        )

    sessions = _Manager(on_open=rebind)
    assert (
        _refused(_sdk(manager_=sessions).run(member.member_id, "go"))
        == members_sdk.SESSION_NOT_MEMBER
    )
    assert turning["streams"] == []
    assert sessions.destroyed == [_turn_key(member)] * 2


def test_a_retire_ends_a_turn_the_bot_is_running(granted, rows) -> None:
    # A turn in flight holds a live, mapped session on the app's key: the delete's own
    # thread teardown ends it, with no selector of its own.
    member = _create()
    sessions = _Manager()
    key = _turn_key(member)
    sessions.live.add(key)
    assert _run(_sdk(manager_=sessions).retire(member.member_id)) is True
    assert key in sessions.destroyed


def test_a_turns_text_must_be_text(granted, rows, turning) -> None:
    member = _create()
    assert _refused(_sdk().run(member.member_id, None)) == members_sdk.INVALID_TEXT
    assert _denials(rows, "app_member_turn") == [members_sdk.INVALID_TEXT]


# ── what a turn's session can start ─────────────────────────────────────────


def test_an_app_turn_key_is_not_the_bots_thread(granted) -> None:
    from kiro_crew.apps.agent_turn_sdk import AgentTurnSDK

    member = _create()
    key, thread = _turn_key(member), _thread(member)
    assert members.is_member_app_turn_key(key) and not members.is_member_app_turn_key(thread)
    # So nothing the thread mounts (session control, the crew panel) reaches it.
    assert members.is_member_session_key(thread) and not members.is_member_session_key(key)
    assert not members.mounts_session_control(key)
    # And no app reaches it through ``ctx.turns``.
    with pytest.raises(ValueError):
        AgentTurnSDK(APP, lambda: None, lambda: None).check_key(key)


def test_a_long_app_name_keeps_the_turn_key_one_file_name() -> None:
    # The longest slug and app name the grammars allow, on a private store's name: the
    # key's transcript file stays one file name, still the app's own and still under the
    # thread key's ``.memory-`` boundary the teardown reads.
    from kiro_crew.history import _safe_key

    slug, store = "s" + "a" * 78 + "z", "member-" + "b" * 32 + "-" + "c" * 32
    long_app, sibling = "x" + "-y" * 63, "x" + "-y" * 62 + "-z"
    key = members.member_app_turn_session_key(slug, store, long_app)
    assert len((_safe_key(key) + ".jsonl").encode("utf-8")) <= 255
    assert members.is_member_app_turn_key(key)
    assert key.startswith(members.member_thread_session_alias(slug, store) + ".app-")
    assert key != members.member_app_turn_session_key(slug, store, sibling)
    # A short name is kept as it is.
    assert members.member_app_turn_session_key(slug, store, APP).endswith(f".app-{APP}")


def _worker_base() -> dict[str, Any]:
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    return {
        "name": MATE_WORKER_AGENT,
        "prompt": "",
        "tools": ["*"],
        "allowedTools": [
            "@kirocrew-core/spawn_run",
            "@kirocrew-core/memory_recall",
            "@kirocrew-cron/cron_add",
        ],
        "mcpServers": {"kirocrew-core": {"command": "core"}, "kirocrew-cron": {"command": "cron"}},
    }


def test_an_app_turns_worker_spec_holds_no_tool_that_starts_other_work(granted, turning) -> None:
    from kiro_crew import mate_worker
    from kiro_crew.execution_context import bind_session_execution, read_session_execution
    from kiro_crew.mate_worker_app_turns import APP_TURN_SWITCHED_OFF_CORE_TOOLS

    member = _create()
    _run(_sdk().run(member.member_id, "go"))
    key = _turn_key(member)
    spec = mate_worker.worker_session_spec(_worker_base(), key)
    assert spec["mcpServers"]["kirocrew-cron"]["disabled"] is True
    excluded = set(spec["excludedTools"])
    assert "@kirocrew-cron" in excluded
    assert set(APP_TURN_SWITCHED_OFF_CORE_TOOLS) <= excluded
    # Every tool the conductor holds off is held off here too, read from its one list.
    assert set(mate_worker.MATE_CONDUCTOR_EXCLUDED_TOOLS) <= set(APP_TURN_SWITCHED_OFF_CORE_TOOLS)
    assert not any(
        ref.startswith(("@kirocrew-cron", "@kirocrew-core/spawn")) for ref in spec["allowedTools"]
    )
    # The same Bot's worker on any other key keeps them, so a person's hand-off is unchanged.
    other = "dashboard:chat-41"
    bind_session_execution(other, read_session_execution(key))
    plain = mate_worker.worker_session_spec(_worker_base(), other)
    assert "disabled" not in plain["mcpServers"]["kirocrew-cron"]
    assert not set(APP_TURN_SWITCHED_OFF_CORE_TOOLS) & set(plain.get("excludedTools") or [])


def test_a_host_that_cannot_hold_them_off_refuses_an_app_turns_worker(granted, turning) -> None:
    from kiro_crew import mate_worker
    from kiro_crew.session_capabilities import CapabilityStartupError

    member = _create()
    _run(_sdk().run(member.member_id, "go"))
    key = _turn_key(member)
    with pytest.raises(CapabilityStartupError):
        mate_worker.worker_session_spec(_worker_base(), key, refuse_tool_limits=True)
    held = mate_worker.worker_session_spec(
        _worker_base(), key, refuse_tool_limits=True, mcp_tool_limits_carried=True
    )
    assert "@kirocrew-cron" in held["excludedTools"]


def test_kas_mounts_no_engine_sub_agent_on_an_app_turn(granted, monkeypatch) -> None:
    from kiro_crew.acp import chat_runtime_sharing, kas_engine_subagents
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    monkeypatch.setattr(kas_engine_subagents, "kas_subagents_preview_on", lambda _cfg: True)
    monkeypatch.setattr(chat_runtime_sharing, "chat_runtime_sharing_enabled", lambda _cfg: False)
    member = _create()

    def mounts(key: str) -> bool:
        return kas_engine_subagents.engine_subagents_on(
            None, MATE_WORKER_AGENT, key, member_dispatch=False, crew_panel=False
        )

    assert mounts("dashboard:chat-41")
    assert not mounts(_turn_key(member))


@pytest.mark.parametrize(
    "bot, agent, expected",
    [
        ("auto", "auto", True),
        ("deny", "auto", False),
        ("auto", "deny", False),
        ("ask", "auto", "asked"),
        ("auto", "ask", "asked"),
    ],
)
def test_a_bots_calls_are_judged_under_its_name_and_its_agent_the_stricter_winning(
    monkeypatch, bot, agent, expected
) -> None:
    from unittest.mock import MagicMock

    from kiro_crew import llm_helpers
    from kiro_crew.hooks import ToolHookResult
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission
    from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent

    verdicts = {
        "auto": ToolHookResult.auto_approve(),
        "deny": ToolHookResult.deny_policy("Blocked: a profile bound to this name"),
        "ask": ToolHookResult.allow(),
    }
    by_name = {"Scout": verdicts[bot], "kirocrew-mate-worker": verdicts[agent]}
    asked_under: list[str] = []

    def _gate(_title: str, **kwargs: Any) -> Any:
        asked_under.append(kwargs["agent"])
        return by_name[kwargs["agent"]]

    hooks = MagicMock()
    hooks.effective_denied_regexes = MagicMock(return_value=[])
    hooks.on_tool_call = _gate

    async def _no_refusal(_event: Any) -> None:
        return None

    monkeypatch.setattr(llm_helpers.name_grant, "refusal_for_event", _no_refusal)
    answered: list[str] = []

    class _Answer:
        async def approve_tool(self, _request_id: Any) -> None:
            answered.append("approved")

        async def reject_tool(self, _request_id: Any) -> None:
            answered.append("rejected")

        async def steer(self, _message: str) -> bool:
            return True

    async def _owner(_event: Any) -> bool:
        answered.append("asked")
        return False

    event = LLMEvent(kind=EVENT_PERMISSION_REQUEST, title="Read README.md", request_id="r1")
    ok = _run(
        _resolve_permission(
            _Answer(),
            event,
            ToolApprovalPolicy.HOOK_BASED,
            hooks,
            _owner,
            session_key="dashboard:member-scout.memory-s.app-crew-app",
            agent="Scout",
            app=APP,
            also_agent="kirocrew-mate-worker",
        )
    )
    if expected == "asked":
        assert "asked" in answered and ok is False
    else:
        assert ok is expected and "asked" not in answered
    # A deny under the first name settles it; otherwise both names are asked.
    assert asked_under == (["Scout"] if bot == "deny" else ["Scout", "kirocrew-mate-worker"])


def test_a_turn_of_an_app_with_an_unattended_list_streams_unattended(
    granted, turning, monkeypatch
) -> None:
    from kiro_crew.apps import app_member_unattended

    seen: list[dict[str, Any]] = []

    class _Rung:
        def withdrawal(self) -> None:
            return None

        async def floor(self, _event: Any) -> None:
            return None

        def answered(self, _sent: bool) -> None:
            return None

        async def settle(self, *, ended_early: bool = False) -> None:
            settled.append(ended_early)

        def approver(self, owner: Any) -> Any:
            async def _approve(event: Any) -> bool:
                return await owner(event)

            return _approve

    settled: list[bool] = []
    rung = _Rung()

    async def _for_turn(app: str, **kwargs: Any) -> Any:
        seen.append({"app": app, **kwargs})
        return rung

    monkeypatch.setattr(app_member_unattended, "for_turn", _for_turn)
    monkeypatch.setattr(_Provider, "approval_withdrawable", True, raising=False)
    member = _create()
    assert _run(_sdk(manager_=_Manager()).run(member.member_id, "go")) == "done"
    (asked,) = seen
    assert asked["app"] == APP and asked["agent"] == member.name
    assert asked["session_key"] == _turn_key(member)
    (stream,) = turning["streams"]
    # The gate fails closed and the transport reads the rung's withdrawal check.
    assert stream["unattended"] is True
    assert stream["turn_withdrawal"] == rung.withdrawal
    assert stream["turn_floor"] == rung.floor
    assert stream["turn_approval_answered"] == rung.answered
    # A turn that ended normally settles its last approval as sent.
    assert settled == [False]


def test_the_turns_rung_counts_credential_stops_from_when_the_run_was_asked(
    granted, turning, monkeypatch
) -> None:
    from kiro_crew.apps import app_member_unattended, app_members_sdk
    from kiro_crew.dashboard import remote_credential_stops

    seen: list[int] = []
    plan = app_members_sdk._turn_plan

    def _plan_as_a_credential_stops(*args: Any) -> Any:
        remote_credential_stops.note()
        return plan(*args)

    async def _for_turn(app: str, **kwargs: Any) -> Any:
        seen.append(kwargs["remote_mark"])
        return None

    monkeypatch.setattr(app_members_sdk, "_turn_plan", _plan_as_a_credential_stops)
    monkeypatch.setattr(app_member_unattended, "for_turn", _for_turn)
    member = _create()
    before = remote_credential_stops.count()
    assert _run(_sdk(manager_=_Manager()).run(member.member_id, "go")) == "done"
    assert seen == [before]


def test_no_call_runs_unasked_on_a_transport_that_cannot_withdraw_under_its_lock(
    granted, turning, monkeypatch
) -> None:
    from kiro_crew.apps import app_member_unattended

    class _Rung:
        def approver(self, owner: Any) -> Any:
            raise AssertionError("the rung must not be put in front of the owner")

        async def settle(self, *, ended_early: bool = False) -> None:
            return None

    async def _rung_for_turn(app: str, **kwargs: Any) -> Any:
        return _Rung()

    monkeypatch.setattr(app_member_unattended, "for_turn", _rung_for_turn)
    monkeypatch.setattr(_Provider, "approval_withdrawable", False, raising=False)
    member = _create()
    assert _run(_sdk(manager_=_Manager()).run(member.member_id, "go")) == "done"
    (stream,) = turning["streams"]
    assert "unattended" not in stream and "turn_withdrawal" not in stream


def test_a_turn_of_an_app_with_no_unattended_list_streams_as_before(granted, turning) -> None:
    member = _create()
    assert _run(_sdk(manager_=_Manager()).run(member.member_id, "go")) == "done"
    (stream,) = turning["streams"]
    assert "unattended" not in stream and "turn_withdrawal" not in stream


def test_a_turn_that_fails_settles_its_unattended_approval_as_withdrawn(
    granted, turning, monkeypatch
) -> None:
    from kiro_crew import llm_helpers
    from kiro_crew.apps import app_member_unattended

    settled: list[bool] = []

    class _Rung:
        withdrawal = answered = None

        async def floor(self, _event: Any) -> None:
            return None

        async def settle(self, *, ended_early: bool = False) -> None:
            settled.append(ended_early)

        def approver(self, owner: Any) -> Any:
            return owner

    async def _for_turn(app: str, **kwargs: Any) -> Any:
        return _Rung()

    async def _broken(provider: Any, message: str, **kwargs: Any) -> str:
        raise RuntimeError("engine went away")

    monkeypatch.setattr(app_member_unattended, "for_turn", _for_turn)
    monkeypatch.setattr(_Provider, "approval_withdrawable", True, raising=False)
    monkeypatch.setattr(llm_helpers, "stream_and_collect", _broken)
    member = _create()
    with pytest.raises(Exception):
        _run(_sdk(manager_=_Manager()).run(member.member_id, "go"))
    assert settled == [True]

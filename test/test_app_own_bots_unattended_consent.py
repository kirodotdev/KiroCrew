"""The owner approves an App's unattended tools for its own Bots' work apart.

An approval stored before that range existed names the App's own chats alone. It keeps
covering them, and a turn the App runs on its own Bot (``ctx.members.run``) asks as
before until the owner approves the new entries through the App page's one approval
(``enable_app(grants_consent=)``). The real approved set, grant record and enable are used.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from _install_card_helpers import card_crew_api_of, card_install

from kiro_crew import member_records
from kiro_crew.apps import app_member_unattended as mu
from kiro_crew.apps import crew_api_grant, host_exec_grants, manager, protected_app_state
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.update_consent import refusing_permission_widening
from kiro_crew.config.resolution import reset_degraded_observations
from kiro_crew.dashboard import crew_api_unattended as cu
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_installed as installed

APP = "own-bots-app"
CHATS = "turns.unattended:fs_read"
BOTS = "turns.unattended.bots:fs_read"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch, sel_private_root):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "config.json").write_text("{}", encoding="utf-8")
    # The approved set is the gateway's; an agent's shell marks itself as sandboxed.
    _floor_monkeypatch.delenv(member_records._IN_SANDBOX_MARKER, raising=False)
    reset_degraded_observations()
    from kiro_crew.apps import execution

    _floor_monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: True)
    _floor_monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda _name: True)
    _floor_monkeypatch.setattr(cu, "_preview_on", lambda: True)
    yield
    reset_degraded_observations()


def _source(
    tmp_path: Path,
    version: str = "1.0.0",
    *,
    members: bool = True,
    scopes: tuple[str, ...] = ("responses:write",),
    chats: tuple[str, ...] = (CHATS,),
) -> Path:
    src = tmp_path / version / APP
    src.mkdir(parents=True)
    permissions = {"crewApi": [*scopes, *chats], "members": members}
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Own Bots",
        "description": "Runs its own Bots",
        "author": "tester",
        "permissions": permissions,
    }
    (src / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    return src


def _install(tmp_path: Path, **source: Any) -> None:
    _install_from(_source(tmp_path, **source))


def _install_from(source: Path) -> None:
    done = card_install(manager.install_app, source)
    assert done.ok, done.error
    assert manager.enable_app(APP).ok


def _approved_before_the_range_existed() -> None:
    """Store the approval as a host that knew only the chats' entries stored it."""
    text = protected_app_state.read_grants_text(APP)
    assert text is not None
    grants = json.loads(text)
    assert BOTS in grants["crewApi"]
    grants["crewApi"].remove(BOTS)
    protected_app_state.write_grants_text(APP, json.dumps(grants))


def _row() -> dict[str, Any]:
    row = manager.get_app(APP)
    assert row is not None
    return row["crewApiGrant"]


def _unasked() -> tuple[bool, bool, bool]:
    """Whether fs_read runs unasked in the App's own chats, in its Bot's turn, and
    whether that Bot's turn has a rung (and so a gate that refuses what it cannot check)."""
    event = SimpleNamespace(mcp_identity_trusted=True, tool_name="fs_read", mcp_server_name="")
    grant_id = crew_api_grant.installed_grant_id(APP)
    assert grant_id is not None
    rung: Any = asyncio.run(mu.for_turn(APP, session_key="k", agent="scout", hooks=object()))
    return (
        cu.listed_call(grant_id, event) is not None,
        cu.listed_call(grant_id, event, own_bots=True) is not None,
        rung is not None,
    )


def test_an_install_approves_both_ranges_its_prompt_showed(tmp_path) -> None:
    _install(tmp_path)
    assert _row() == {"approved": ["responses:write", CHATS, BOTS], "staged": []}
    assert _unasked() == (True, True, True)


_ENTRIES = ("cli", "trusted", "registry", "external_registration", "directory")
_LISTS = {
    "none": None,
    "good": {"crewApi": ["responses:write", CHATS, BOTS]},
    "bad": {"crewApi": ["responses:write", None, CHATS, BOTS]},
}


def _install_through(tmp_path: Path, entry: str, sent: Any, **source: Any) -> Any:
    """Install the app the way *entry* does, with *sent* as the request's grantsConsent."""
    src = _source(tmp_path, **source)
    if entry in ("cli", "trusted"):
        # Neither shows a card: ``kirocrew app install`` and a trusted app's install.
        return manager.install_app(src)
    consent = crew_api_grant.card_consent(sent)
    if entry == "external_registration":
        return manager.register_external_app(
            name=APP,
            version="1.0.0",
            display_name=APP,
            source="s",
            manifest_data=json.loads((src / "app.json").read_text()),
            crew_api_consent=consent,
        )
    return manager.install_app(src, crew_api_consent=consent)


@pytest.mark.parametrize("listed", list(_LISTS))
@pytest.mark.parametrize("entry", _ENTRIES)
def test_an_install_approves_the_chats_as_main_and_the_bots_only_from_a_good_list(
    tmp_path, entry, listed
) -> None:
    """The app's own chats' entries are approved as main approves them, whatever was sent;
    an entry for its Bots only where a well-formed card list named it."""
    sent = None if entry in ("cli", "trusted") else _LISTS[listed]
    done = _install_through(tmp_path, entry, sent)
    assert done.ok, done.error
    good = sent is not None and listed == "good"
    assert _row() == {
        "approved": ["responses:write", CHATS, *([BOTS] if good else [])],
        "staged": [] if good else [BOTS],
    }


def test_a_bots_entry_the_card_did_not_list_waits(tmp_path) -> None:
    """The manifest declares one more tool than the card showed: its Bots' entry waits."""
    added = "turns.unattended:execute_bash"
    done = manager.install_app(
        _source(tmp_path, chats=(CHATS, added)),
        crew_api_consent=["responses:write", CHATS, added, BOTS],
    )
    assert done.ok, done.error
    row = _row()
    assert row["approved"] == ["responses:write", CHATS, added, BOTS]
    assert row["staged"] == ["turns.unattended.bots:execute_bash"]


def test_a_card_list_never_approves_what_the_manifest_does_not_declare(tmp_path) -> None:
    extra = "turns.unattended.bots:fs_write"
    done = manager.install_app(
        _source(tmp_path), crew_api_consent=["responses:write", CHATS, BOTS, extra]
    )
    assert done.ok, done.error
    stored = json.loads(protected_app_state.read_grants_text(APP) or "{}")
    assert extra not in stored["crewApi"]
    assert _row() == {"approved": ["responses:write", CHATS, BOTS], "staged": []}


def test_an_update_keeps_what_was_approved_and_holds_what_it_adds(tmp_path) -> None:
    _install(tmp_path)
    added = "turns.unattended:execute_bash"
    done = manager.update_app(_source(tmp_path, "1.1.0", chats=(CHATS, added)))
    assert done.ok, done.error
    row = _row()
    assert row["approved"] == ["responses:write", CHATS, BOTS]
    assert set(row["staged"]) == {added, "turns.unattended.bots:execute_bash"}


def test_an_old_approval_keeps_the_chats_and_asks_for_the_bots(tmp_path) -> None:
    _install(tmp_path)
    _approved_before_the_range_existed()
    # A gateway start after the upgrade writes the record again; nothing is lost.
    crew_api_grant.after_record_write(APP, True)
    assert _row() == {"approved": ["responses:write", CHATS], "staged": [BOTS]}
    assert _unasked() == (True, False, False)
    # Turning the App on again is not an approval of what waits.
    assert manager.enable_app(APP).ok
    assert _unasked() == (True, False, False)

    done = manager.enable_app(APP, grants_consent={"crewApi": [BOTS]})
    assert done.ok, done.error
    assert _row()["staged"] == []
    assert _unasked() == (True, True, True)

    grant_id = crew_api_grant.installed_grant_id(APP)
    assert grant_id is not None
    la.gateway_local_authorization().revoke_grant(grant_id, caller="owner")
    event = SimpleNamespace(mcp_identity_trusted=True, tool_name="fs_read", mcp_server_name="")
    assert cu.listed_call(grant_id, event) is None
    assert cu.listed_call(grant_id, event, own_bots=True) is None


def test_what_waits_for_the_bots_does_not_stop_an_automatic_update(tmp_path) -> None:
    _install(tmp_path)
    _approved_before_the_range_existed()
    with refusing_permission_widening():
        done = manager.update_app(_source(tmp_path, "2.0.0"))
    assert done.ok, done.error
    assert "it needs your OK for a new permission" in done.message
    assert "this version requests" not in done.message
    # The update keeps the old approval and approves nothing new.
    assert _row() == {"approved": ["responses:write", CHATS], "staged": [BOTS]}
    assert _unasked() == (True, False, False)


def test_an_update_waiting_only_on_its_own_bots_still_names_unknown_keys(tmp_path) -> None:
    _install(tmp_path)
    _approved_before_the_range_existed()
    source = _source(tmp_path, "2.0.0")
    manifest = json.loads((source / "app.json").read_text(encoding="utf-8"))
    manifest["permissions"]["chat"] = True
    (source / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    done = manager.update_app(source)
    assert "it needs your OK for a new permission" in done.message
    [line] = done.warnings
    assert line.endswith("'permissions.chat'")


def test_an_app_that_lists_only_tools_runs_them_in_its_bots_turns(tmp_path) -> None:
    _install(tmp_path, scopes=())
    assert _row() == {"approved": [CHATS, BOTS], "staged": []}
    assert _unasked()[1:] == (True, True)
    (grant,) = la.gateway_local_authorization().grants()
    assert (grant["scopes"], grant["entitlements"]) == ([], ["turns.unattended"])

    # Its token opens nothing a scope guards.
    issued = installed.access_token(la.gateway_local_authorization(), APP, "http://127.0.0.1")
    credential = la.gateway_local_authorization().verify(issued["access_token"])
    assert credential is not None and credential.scopes == frozenset()

    # A later write of the App's record keeps the grant; losing the Bots' part ends it.
    crew_api_grant.after_record_write(APP, True)
    assert _unasked()[1:] == (True, True)
    _approved_before_the_range_existed()
    crew_api_grant.after_record_write(APP, True)
    assert crew_api_grant.installed_grant_id(APP) is None


@pytest.mark.parametrize("app_on", [True, False])
def test_a_waiting_bots_part_gets_its_grant_when_the_app_is_turned_on(tmp_path, app_on) -> None:
    done = card_install(manager.install_app, _source(tmp_path, scopes=()))
    assert done.ok, done.error
    _approved_before_the_range_existed()
    assert manager.enable_app(APP).ok
    # The chats' part alone needs no grant: with no scope the App starts no chat.
    assert crew_api_grant.installed_grant_id(APP) is None
    if not app_on:
        assert manager.disable_app(APP).ok

    done = manager.enable_app(APP, grants_consent={"crewApi": [BOTS]})

    if app_on:
        # Approving on an App already on makes no grant, and says it may not be in effect.
        assert done.ok, done.error
        assert done.notice == "approval_not_in_effect"
        assert "Turn the app off and on again in Library." in done.warnings[-1]
        assert crew_api_grant.installed_grant_id(APP) is None
        assert _row()["staged"] == []
        assert manager.disable_app(APP).ok
        done = manager.enable_app(APP)
    assert done.ok, done.error
    assert _unasked()[1:] == (True, True)


def test_a_scope_taken_away_leaves_the_bots_part_its_grant(tmp_path) -> None:
    _install(tmp_path)
    grant_id = crew_api_grant.installed_grant_id(APP)
    installed.narrow(la.gateway_local_authorization(), APP, [CHATS, BOTS], caller="app_lifecycle")
    (grant,) = la.gateway_local_authorization().grants()
    assert (grant["grant_id"], grant["scopes"]) == (grant_id, [])
    installed.narrow(la.gateway_local_authorization(), APP, [CHATS], caller="app_lifecycle")
    assert la.gateway_local_authorization().grants() == []


def test_only_an_app_with_bots_of_its_own_is_asked_about_them() -> None:
    def declared(**permissions: Any) -> list[str]:
        manifest = AppManifest.from_dict(
            {"name": APP, "version": "1.0.0", "permissions": permissions}
        )
        return crew_api_grant.crew_api_grant_entries(manifest.permissions)["crewApi"]

    assert declared(crewApi=[CHATS]) == [CHATS]
    assert declared(crewApi=[CHATS], members=True) == [CHATS, BOTS]
    # A manifest cannot write the host's own entry.
    assert declared(crewApi=[BOTS], members=True) == []
    # The Bots' entry alone approves nothing: it only adds to the chats' approval.
    assert crew_api_grant.own_bot_tools([BOTS]) == ()


# -- What the owner's approval of the Bots' part leaves alone ----------------------


@pytest.mark.parametrize("way", ["register", "first manifest later"])
def test_no_approval_of_the_bots_part_approves_hosts(tmp_path, way) -> None:
    """``permissions.hosts`` spends the owner's money: a registration no card preceded
    holds it, and it still waits after every press on the Bots' part."""
    manifest = json.loads((_source(tmp_path) / "app.json").read_text())
    manifest["permissions"]["hosts"] = True

    def register(data: dict[str, Any] | None) -> None:
        done = manager.register_external_app(
            name=APP,
            version="1.0.0",
            display_name=APP,
            source="s",
            manifest_data=data,
            crew_api_consent=card_crew_api_of(data) if data else [],
        )
        assert done.ok, done.error

    def hosts_wait() -> bool:
        row = manager.get_app(APP)
        assert row is not None
        return row["hostsGrant"]["staged"] is True and row["hostsGrant"]["approved"] is False

    if way == "first manifest later":
        register(None)
    register(manifest)
    assert _row()["staged"] == []
    assert hosts_wait()
    # The registered App is on with no grant, so the answer says to turn it off and on.
    done = manager.enable_app(APP, grants_consent={"crewApi": [BOTS]})
    assert done.ok and done.notice == "approval_not_in_effect", done.error
    assert _row()["staged"] == []
    assert hosts_wait()


_CALLERS = {
    "owner": ({"user": "U_OWNER", "app": ""}, 200),
    "app_token": ({"user": "U_OWNER", "app": APP}, 403),
    "internal_secret": ({"internal_auth": True}, 403),
    "no_session": ({"app": ""}, 403),
}


async def _post(monkeypatch: Any, body: Any, caller: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.apps import routes

    monkeypatch.setattr(type(make_mocked_request("POST", "/")), "can_read_body", True)
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id="U_OWNER")
    request = make_mocked_request(
        "POST", f"/api/apps/{APP}/enable", app=app, match_info={"name": APP}
    )
    for key, value in caller.items():
        request[key] = value

    async def _json() -> Any:
        return body

    request.json = _json  # type: ignore[method-assign]
    answer = await routes.handle_enable_app(request)
    return answer.status, json.loads(answer.body)  # type: ignore[arg-type]


def test_the_enable_answer_names_the_held_approval_apart_from_other_warnings(
    tmp_path, monkeypatch
) -> None:
    done = card_install(manager.install_app, _source(tmp_path, scopes=()))
    assert done.ok, done.error
    _approved_before_the_range_existed()
    assert manager.enable_app(APP).ok

    consent = {"grantsConsent": {"crewApi": [BOTS]}}
    status, body = asyncio.run(_post(monkeypatch, consent, _CALLERS["owner"][0]))

    assert (status, body["notice"]) == (200, "approval_not_in_effect")
    assert body["approval_held"].startswith("The permissions you approved are saved.")
    assert body["approval_held"] in body["warnings"]


def test_a_trust_check_reads_no_grant_row(tmp_path, monkeypatch) -> None:
    """It can run on the event loop, where the rows' reads would hold up every request."""
    _install(tmp_path)

    def _row_built(*_a: Any) -> None:
        pytest.fail("a trust check built a grant row")

    monkeypatch.setattr(crew_api_grant, "crew_api_grant_row", _row_built)
    from kiro_crew.apps import execution

    assert execution._is_installed_source(APP, "https://example.test/o/r") is False
    record = manager.get_app(APP, grant_rows=False)
    assert record is not None
    assert record["name"] == APP and "crewApiGrant" not in record
    assert record["manifest"]["permissions"]["members"] is True


def _roster(**bots: tuple[str, str]) -> None:
    """The roster on disk: name -> (source, label)."""
    agents = {
        name: {
            "kiro_agent": name,
            "source": source,
            "display_name": label,
            "member_id": f"m-{name}",
        }
        for name, (source, label) in bots.items()
    }
    path = Path(os.environ["KIROCREW_HOME"]) / "config.json"
    path.write_text(json.dumps({"agents": agents}), encoding="utf-8")


def _detail(monkeypatch: Any, caller: dict[str, Any]) -> dict[str, Any]:
    """The App detail response *caller* gets; the names are never read on the loop."""
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.apps import app_members_sdk, routes

    app = web.Application()
    app["state"] = SimpleNamespace(owner_id="U_OWNER")
    load = app_members_sdk._load_roster

    async def _get() -> Any:
        loop_thread = threading.get_ident()

        def _off_loop() -> Any:
            assert threading.get_ident() != loop_thread, "the roster was read on the event loop"
            return load()

        with monkeypatch.context() as watched:
            watched.setattr(app_members_sdk, "_load_roster", _off_loop)
            request = make_mocked_request(
                "GET", f"/api/apps/{APP}", app=app, match_info={"name": APP}
            )
            for key, value in caller.items():
                request[key] = value
            return await routes.handle_get_app(request)

    answer = asyncio.run(_get())
    assert answer.status == 200
    return json.loads(answer.body)["crewApiGrant"]


_OWNER = _CALLERS["owner"][0]


def test_the_owner_reads_which_bots_the_app_made(tmp_path, monkeypatch) -> None:
    _install(tmp_path)
    assert _detail(monkeypatch, _OWNER)["ownBots"] == []
    _roster(
        scout=(APP, ""),
        mine=("kirocrew", "Mine"),
        other=("other-app", "Theirs"),
        writer=(APP, "Night Writer"),
    )
    assert _detail(monkeypatch, _OWNER)["ownBots"] == ["scout", "Night Writer"]
    # A Bot it makes later is covered with no new approval, and named.
    _roster(scout=(APP, ""), later=(APP, "Later"))
    assert _detail(monkeypatch, _OWNER)["ownBots"] == ["scout", "Later"]
    # Waiting for the owner: named there too.
    _approved_before_the_range_existed()
    row = _detail(monkeypatch, _OWNER)
    assert (row["staged"], row["ownBots"]) == ([BOTS], ["scout", "Later"])


def test_a_roster_that_cannot_be_read_is_not_shown_as_no_bots(tmp_path, monkeypatch) -> None:
    _install(tmp_path)
    (Path(os.environ["KIROCREW_HOME"]) / "config.json").write_text("{", encoding="utf-8")
    assert _detail(monkeypatch, _OWNER)["ownBots"] is None
    # The page says to fix the file and restart: the fix alone is not enough.
    _roster(scout=(APP, ""))
    assert _detail(monkeypatch, _OWNER)["ownBots"] is None
    reset_degraded_observations()  # what a restart does
    assert _detail(monkeypatch, _OWNER)["ownBots"] == ["scout"]


#: What each approval button on the App's page sends to the enable route.
_APPROVALS = {
    "notice": {"api": ["/api/version"], "events": [], "crewApi": [BOTS]},
    "own_bots_card": {"api": [], "events": [], "crewApi": [BOTS]},
    "agent_tool_switch": {"api": [], "events": [], "agentTools": ["note@1"]},
    "recipe_watch_switch": {"api": [], "events": [], "browserRecipeWatch": ["watch@1"]},
}


@pytest.mark.parametrize("how", ["unreadable", "unparsable"])
@pytest.mark.parametrize("button", sorted(_APPROVALS))
def test_no_approval_replaces_a_set_that_cannot_be_read(tmp_path, monkeypatch, button, how) -> None:
    """The approval is added to the stored set, so one read as empty would drop the rest."""
    _install(tmp_path)
    _approved_before_the_range_existed()
    stored = protected_app_state.read_grants_text(APP)

    def _broken(*_a: Any, **_kw: Any) -> str:
        if how == "unreadable":
            raise OSError("busy")
        return "{ corrupt"

    with monkeypatch.context() as broken:
        broken.setattr(protected_app_state, "read_grants_text", _broken)
        status, body = asyncio.run(
            _post(monkeypatch, {"grantsConsent": _APPROVALS[button]}, _OWNER)
        )
    assert (status, body["code"]) == (400, "agent_tools_not_saved")
    assert protected_app_state.read_grants_text(APP) == stored


@pytest.mark.parametrize("damage", ["note@1", ["note@1", 7], None, {}])
def test_a_damaged_sibling_is_not_dropped_by_another_change(tmp_path, monkeypatch, damage) -> None:
    """Parsing drops the damaged value, so storing the parsed set would erase it."""
    _install(tmp_path)
    text = protected_app_state.read_grants_text(APP)
    assert text is not None
    damaged = json.dumps({**json.loads(text), "events": damage})
    protected_app_state.write_grants_text(APP, damaged)
    body = {"grantsConsent": _APPROVALS["own_bots_card"]}
    status, _ = asyncio.run(_post(monkeypatch, body, _OWNER))
    assert status in (400, 500)
    assert protected_app_state.read_grants_text(APP) == damaged


def test_a_row_says_when_the_approval_could_not_be_read(tmp_path, monkeypatch) -> None:
    """The page must not read "unknown" as "not approved"."""
    _install(tmp_path)
    assert "unknown" not in _row()

    def _busy(*_a: Any, **_kw: Any) -> None:
        raise OSError("busy")

    with monkeypatch.context() as broken:
        broken.setattr(protected_app_state, "read_grants_text", _busy)
        row = _row()
        assert (row["approved"], row["unknown"]) == ([], True)
        assert _detail(monkeypatch, _OWNER)["unknown"] is True
    assert "unknown" not in _row()


@pytest.mark.parametrize("who", sorted(_CALLERS))
def test_only_the_owner_reads_the_names(tmp_path, monkeypatch, who) -> None:
    _install(tmp_path)
    _roster(scout=(APP, ""))
    assert ("ownBots" in _detail(monkeypatch, _CALLERS[who][0])) is (who == "owner")


def test_an_app_with_no_bots_part_names_none(tmp_path) -> None:
    _install(tmp_path, members=False)
    row = manager.get_app(APP)
    assert row is not None
    assert not crew_api_grant.holds_own_bots(row)


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", ["good", "none"])
@pytest.mark.parametrize("managed", [True, False], ids=["directory_install", "registration"])
async def test_a_registry_request_carries_its_card_list_to_the_install(
    tmp_path, monkeypatch, managed, sent
) -> None:
    """Through ``install_from_registry``, as the store route calls it: the request's list
    reaches the install, so a Bot entry the card showed is not asked for a second time."""
    from apps_registry_helpers import _identity_harness

    from kiro_crew.apps import registry

    manifest = json.loads((_source(tmp_path) / "app.json").read_text())
    _identity_harness(monkeypatch, tmp_path / "checkout", cloned_manifest=manifest)
    row = {"name": APP, "repo": "https://example.com/demo.git", "branch": "main"}
    if not managed:
        row["resources"] = "app"
    monkeypatch.setattr(registry, "get_registry_app", lambda name: row)
    monkeypatch.setattr("kiro_crew.apps.official_catalog.inventory_for_install", lambda n: None)
    result = await registry.install_from_registry(
        APP, grants_consent=_LISTS["good"] if sent == "good" else None
    )
    assert result["ok"], result
    good = sent == "good"
    assert _row() == {
        "approved": ["responses:write", CHATS, *([BOTS] if good else [])],
        "staged": [] if good else [BOTS],
    }


def test_a_legacy_app_tree_set_carries_no_bots_entry_over(tmp_path) -> None:
    """No build wrote a Bots' entry to an app tree, so the import never approves one."""
    from kiro_crew import member_records
    from kiro_crew.apps import manager_records

    _install(tmp_path)
    stored = manager_records._read_approved_grants(APP)
    assert stored is not None and BOTS in stored["crewApi"]
    protected_app_state.grants_path(APP).unlink()
    records = member_records.records_dir(protected_app_state.APP_GRANTS_KIND)
    (records / protected_app_state.GRANTS_IMPORT_MARKER).unlink(missing_ok=True)
    legacy = manager_records.app_dir(APP) / manager_records.APPROVED_GRANTS_FILENAME
    legacy.write_text(json.dumps(stored), encoding="utf-8")
    manager_records._import_app_tree_grants()
    assert _row() == {"approved": ["responses:write", CHATS], "staged": [BOTS]}


@pytest.mark.parametrize("form", ["approve_declared", "before_crew_api"])
def test_a_set_that_defers_to_the_manifest_approves_no_bots_entry(tmp_path, form) -> None:
    from kiro_crew.apps import manager_records

    _install(tmp_path)
    text = (
        manager_records._APPROVE_DECLARED_TEXT
        if form == "approve_declared"
        else json.dumps({"api": [], "events": []})
    )
    protected_app_state.write_grants_text(APP, text)
    # ``crewApi`` is explicit-only: such a set approves none of it, as on main.
    assert _row() == {"approved": [], "staged": ["responses:write", CHATS, BOTS]}


@pytest.mark.parametrize("owner_approved", [False, True])
def test_a_built_in_ships_no_bots_entry_the_owner_did_not_approve(tmp_path, owner_approved):
    from kiro_crew.apps.manager_builtins import builtin_approved_grants
    from kiro_crew.apps.point_grants import grant_source

    declared = grant_source(json.loads((_source(tmp_path) / "app.json").read_text()))
    stored = {"crewApi": [CHATS, BOTS]} if owner_approved else None
    approved = builtin_approved_grants(declared, stored)["crewApi"]
    assert (BOTS in approved) is owner_approved and CHATS in approved


def test_a_bots_entry_the_owner_approved_survives_an_update_and_a_restart(tmp_path) -> None:
    _install(tmp_path)
    assert manager.update_app(_source(tmp_path, "1.1.0")).ok
    crew_api_grant.after_record_write(APP, True)
    assert _row() == {"approved": ["responses:write", CHATS, BOTS], "staged": []}
    assert _unasked() == (True, True, True)


@pytest.mark.parametrize("form", ["no_crew_api_family", "approve_declared"])
def test_a_frozen_set_stores_no_bots_entry(tmp_path, form) -> None:
    """A set that defers to the manifest is frozen once; its Bots' entry still waits."""
    from kiro_crew.apps import manager_records

    _install(tmp_path)
    if form == "approve_declared":
        text = manager_records._APPROVE_DECLARED_TEXT
    else:
        text = json.dumps({"api": [], "events": []})
    protected_app_state.write_grants_text(APP, text)
    manager_records._read_approved_grants(APP)
    stored = json.loads(protected_app_state.read_grants_text(APP) or "{}")
    # The freeze stored a whole set, and it names no Crew API entry.
    assert "approveDeclared" not in stored
    assert all(family in stored for family in manager_records.STAGED_GRANT_FAMILIES)
    assert stored["crewApi"] == []
    assert BOTS in _row()["staged"]


@pytest.mark.parametrize("approved", [True, False])
def test_a_record_rebuilt_from_the_sealed_set_keeps_only_what_the_owner_approved(
    tmp_path, approved
) -> None:
    """A record lost from the folder takes the sealed set, never the app's app.json."""
    from kiro_crew.apps import manager_records

    src = _source(tmp_path)
    assert manager.register_external_app(
        name=APP,
        version="1.0.0",
        display_name=APP,
        source="s",
        manifest_data=json.loads((src / "app.json").read_text()),
        crew_api_consent=["responses:write", CHATS, *([BOTS] if approved else [])],
    ).ok
    (manager_records.app_dir(APP) / "installed.json").unlink()
    assert manager.register_external_app(name=APP, version="1.0.0", display_name=APP, source="s").ok
    row = _row()
    assert (BOTS in row["approved"]) is approved
    assert (BOTS in row["staged"]) is not approved

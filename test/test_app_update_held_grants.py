"""An update approves the new entries that give an app nothing new; Crew's sensitive ones wait.

``update_held_grants.held_on_update`` is the one reading. An update or a re-registration
approves an entry its new manifest adds when that reading does not hold it; an entry the
replaced manifest already declared, an entry the reading holds, and an agent tool the
owner turned off keep waiting for the owner on the app's page.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.apps import manager as manager_mod
from kiro_crew.apps import protected_app_state
from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    enable_app,
    get_app,
    install_app,
    register_external_app,
    uninstall_app,
    update_app,
)
from kiro_crew.apps.manager_records import (
    _OWNER_APPROVED_FAMILIES,
    STAGED_GRANT_FAMILIES,
    _approved_grants_after_update,
)
from kiro_crew.apps.update_held_grants import (
    ROUTINE_FAMILIES,
    approved_by_update,
    held_on_update,
)
from kiro_crew.dashboard import token_auth

APP = "test-app"
OLD_API = "/api/sessions"
# Under the approved OLD_API: still a new entry, so still held.
COVERED_API = "/api/sessions/search"


def _source(tmp_path, sub, version="1.0.0", api=(), events=()):
    src = tmp_path / sub / APP
    src.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Test App",
        "description": "held grants on update",
        "author": "tester",
        "permissions": {"api": list(api), "events": list(events)},
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return src


# Autouse: an update reads and writes the app's declared-before record in the data home.
@pytest.fixture(autouse=True)
def app_home(tmp_path, _floor_monkeypatch):
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    _floor_monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    return home


def _installed_v1(tmp_path):
    assert install_app(_source(tmp_path, "v1", api=[OLD_API], events=["slots:own"])).ok
    assert enable_app(APP).ok


def _after_update(existing_approved, old_permissions, new_permissions, declared_before=None):
    """The update rule, with the record naming what *old_permissions* declared."""
    if declared_before is None:
        declared_before = {f: frozenset(e) for f, e in (old_permissions or {}).items()}
    return _approved_grants_after_update(
        APP,
        existing_approved=existing_approved,
        old_permissions=old_permissions,
        new_permissions=new_permissions,
        declared_before=declared_before,
    )


def _as_pre_change_install():
    """Drop the record, as for an app put in place before the record existed."""
    protected_app_state.restore_declared_before(APP, None)


def test_an_update_approves_an_event_and_holds_every_added_api_entry(tmp_path, app_home):
    _installed_v1(tmp_path)

    result = update_app(
        _source(
            tmp_path,
            "v2",
            "2.0.0",
            api=[OLD_API, COVERED_API],
            events=["slots:own", "notification"],
        )
    )

    assert result.ok, result.error
    assert "requests new permissions" in result.message
    info = get_app(APP)
    assert info["enabled"] is True
    assert info["approvedGrants"] == {"api": [OLD_API], "events": ["slots:own", "notification"]}
    token_auth._app_perms_cache.clear()
    assert token_auth._app_api_allowlist(APP) == (OLD_API,)


def test_an_update_that_adds_only_events_asks_nothing(tmp_path, app_home):
    _installed_v1(tmp_path)

    result = update_app(
        _source(tmp_path, "v2", "2.0.0", api=[OLD_API], events=["slots:own", "notification"])
    )

    assert result.ok, result.error
    assert "new permissions" not in result.message


def test_a_self_registration_approves_an_event_and_holds_an_added_api_entry(app_home):
    def _register(api, events, version):
        perms = {"api": api, "events": events}
        manifest = {"name": APP, "version": version, "permissions": perms}
        return register_external_app(APP, version, "Test App", manifest_data=manifest)

    assert _register([OLD_API], [], "1.0.0").ok
    assert _register([OLD_API, COVERED_API], ["notification"], "2.0.0").ok

    assert get_app(APP)["approvedGrants"] == {"api": [OLD_API], "events": ["notification"]}


def test_an_entry_the_replaced_version_declared_but_was_never_approved_keeps_waiting(
    tmp_path, app_home
):
    _installed_v1(tmp_path)
    # v2 adds an event; the owner turns it back off by storing a set without it.
    assert update_app(
        _source(tmp_path, "v2", "2.0.0", api=[OLD_API], events=["slots:own", "notification"])
    ).ok
    manager_mod._write_approved_grants(APP, {"api": [OLD_API], "events": ["slots:own"]})

    assert update_app(
        _source(tmp_path, "v3", "3.0.0", api=[OLD_API], events=["slots:own", "notification"])
    ).ok

    assert get_app(APP)["approvedGrants"]["events"] == ["slots:own"]


@pytest.mark.parametrize(
    "added",
    [
        # A core route's own namespace: ``core_route_grants.entry_grants_route`` reads
        # only an entry at or under it, not the broad approved one.
        "/api/pods/host-sign-in",
        # An exact entry: ``core_route_grants.app_holds_exact_entry`` reads only ``=<path>``.
        "=/api/gateway/live-target",
    ],
)
def test_an_added_api_entry_under_a_broader_approved_one_is_held(added):
    approved = _after_update(
        existing_approved={"api": ["/api/*"], "events": []},
        old_permissions={"api": ["/api/*"]},
        new_permissions={"api": ["/api/*", added]},
    )
    assert approved["api"] == ["/api/*"]


def test_an_unreadable_replaced_manifest_approves_nothing_new():
    declared = {"api": [OLD_API, COVERED_API], "events": ["notification"]}
    approved = _after_update(
        existing_approved={"api": [OLD_API], "events": []},
        old_permissions=None,
        new_permissions=declared,
    )
    assert approved["api"] == [OLD_API]
    assert approved["events"] == []


@pytest.mark.parametrize("revoked", [frozenset({"pod_ls"}), None], ids=["turned-off", "unreadable"])
def test_an_agent_tool_the_owner_turned_off_stays_off(monkeypatch, revoked):
    monkeypatch.setattr(protected_app_state, "revoked_agent_tools_or_none", lambda _name: revoked)
    approved = _after_update(
        existing_approved={"agentTools": ["pod_ls@aaaa"]},
        old_permissions={"agentTools": ["pod_ls@aaaa"]},
        new_permissions={"agentTools": ["pod_ls@bbbb", "pod_ps@cccc"]},
    )
    expected = ["pod_ps@cccc"] if revoked is not None else []
    assert approved["agentTools"] == expected


def test_a_changed_agent_tool_is_approved_with_the_update(monkeypatch):
    monkeypatch.setattr(
        protected_app_state, "revoked_agent_tools_or_none", lambda _name: frozenset()
    )
    approved = _after_update(
        existing_approved={"agentTools": ["pod_ls@aaaa"]},
        old_permissions={"agentTools": ["pod_ls@aaaa"]},
        new_permissions={"agentTools": ["pod_ls@bbbb"]},
    )
    assert approved["agentTools"] == ["pod_ls@bbbb"]


def test_a_changed_watch_recipe_and_its_watch_yes_wait_for_the_owner():
    # The owner turned the watch of recipe R off; the update changes one step of R.
    approved = _after_update(
        existing_approved={"browserRecipes": ["R"], "browserRecipeWatch": []},
        old_permissions={"browserRecipes": ["R"], "browserRecipeWatch": ["R"]},
        new_permissions={"browserRecipes": ["R2"], "browserRecipeWatch": ["R2"]},
    )
    assert approved["browserRecipes"] == []
    assert approved["browserRecipeWatch"] == []


@pytest.mark.parametrize(
    ("family", "old", "new"),
    [
        ("browser", ["read"], ["read", "act"]),
        ("browserRecipes", ["R"], ["R", "S"]),
    ],
)
def test_an_added_entry_an_install_withholds_is_held_on_update(family, old, new):
    approved = _after_update(
        existing_approved={family: old},
        old_permissions={family: old},
        new_permissions={family: new},
    )
    assert approved[family] == old


def test_an_entry_left_waiting_stays_waiting_after_a_version_that_dropped_it():
    # v1 declares ``notification``; the owner leaves it waiting.
    v1 = {"events": ["slots:own", "notification"]}
    v2 = {"events": ["slots:own"]}
    after_v2 = _after_update({"events": ["slots:own"]}, v1, v2)
    # The record names what v1 and v2 declared.
    after_v3 = _after_update(after_v2, v2, v1, declared_before={"events": frozenset(v1["events"])})
    assert after_v3["events"] == ["slots:own"]


def test_an_entry_left_waiting_stays_waiting_after_an_automatic_update_dropped_it(tmp_path):
    from kiro_crew.apps import update_consent

    assert install_app(
        _source(tmp_path, "v1", api=[OLD_API], events=["slots:own", "notification"])
    ).ok
    manager_mod._write_approved_grants(APP, {"api": [OLD_API], "events": ["slots:own"]})
    with update_consent.refusing_permission_widening():
        assert update_app(_source(tmp_path, "v2", "2.0.0", api=[OLD_API], events=["slots:own"])).ok

    assert update_app(
        _source(tmp_path, "v3", "3.0.0", api=[OLD_API], events=["slots:own", "notification"])
    ).ok

    assert get_app(APP)["approvedGrants"]["events"] == ["slots:own"]


def test_an_update_refuses_when_the_declared_before_record_cannot_be_read(tmp_path, monkeypatch):
    _installed_v1(tmp_path)

    def unreadable(_name, _seed):
        raise OSError("unreadable")

    monkeypatch.setattr(protected_app_state, "declared_before", unreadable)
    result = update_app(_source(tmp_path, "v2", "2.0.0", api=[OLD_API], events=["slots:own"]))

    assert not result.ok
    assert result.error_code == "app_update_grants_record"


def test_an_update_whose_record_write_fails_rolls_back(tmp_path, monkeypatch):
    _installed_v1(tmp_path)
    before = protected_app_state.read_declared_before(APP)

    def unwritable(_name, _before, _entries):
        raise OSError("read-only")

    monkeypatch.setattr(protected_app_state, "record_declared", unwritable)
    result = update_app(_source(tmp_path, "v2", "2.0.0", api=[OLD_API], events=["slots:own"]))

    assert not result.ok
    assert get_app(APP)["version"] == "1.0.0"
    assert protected_app_state.read_declared_before(APP) == before


def test_a_re_registration_refuses_when_the_declared_before_record_cannot_be_read(
    monkeypatch,
):
    def _register(version):
        manifest = {"name": APP, "version": version, "permissions": {"api": [OLD_API]}}
        return register_external_app(APP, version, "Test App", manifest_data=manifest)

    assert _register("1.0.0").ok

    def unreadable(_name, _seed):
        raise OSError("unreadable")

    monkeypatch.setattr(protected_app_state, "declared_before", unreadable)
    result = _register("2.0.0")

    assert not result.ok
    assert result.error_code == "app_update_grants_record"
    assert get_app(APP)["version"] == "1.0.0"


def test_the_first_update_with_no_record_seeds_it_and_approves_a_routine_entry(tmp_path):
    # Installed before the record existed: v1 declares ``notification``, left waiting.
    assert install_app(
        _source(tmp_path, "v1", api=[OLD_API], events=["slots:own", "notification"])
    ).ok
    manager_mod._write_approved_grants(APP, {"api": [OLD_API], "events": ["slots:own"]})
    _as_pre_change_install()
    assert protected_app_state.read_declared_before(APP) == {}

    # The first update approves an added routine entry: no prompt comes back.
    assert update_app(
        _source(tmp_path, "v2", "2.0.0", api=[OLD_API], events=["slots:own", "subagent"])
    ).ok
    assert get_app(APP)["approvedGrants"]["events"] == ["slots:own", "subagent"]
    # The record now names the entry the owner left waiting, so a later return holds it.
    assert "notification" in protected_app_state.read_declared_before(APP)["events"]


def test_a_pre_change_app_with_a_damaged_app_json_holds_every_added_entry(tmp_path):
    from kiro_crew.apps.manager_records import app_dir

    # v1 declares ``notification``; the owner leaves it waiting; then its app.json breaks.
    assert install_app(
        _source(tmp_path, "v1", api=[OLD_API], events=["slots:own", "notification"])
    ).ok
    manager_mod._write_approved_grants(APP, {"api": [OLD_API], "events": ["slots:own"]})
    _as_pre_change_install()
    (app_dir(APP) / APP_MANIFEST_FILENAME).write_text("{not json", encoding="utf-8")

    # v2 drops ``notification``; what v1 declared is lost, so the record says so.
    assert update_app(_source(tmp_path, "v2", "2.0.0", api=[OLD_API], events=["slots:own"])).ok
    marks = protected_app_state.read_declared_before(APP)[protected_app_state.HISTORY_INCOMPLETE]
    assert protected_app_state.HISTORY_LOST in marks

    # v3 brings ``notification`` back and adds ``subagent``: both wait for the owner.
    assert update_app(
        _source(
            tmp_path, "v3", "3.0.0", api=[OLD_API], events=["slots:own", "notification", "subagent"]
        )
    ).ok
    assert get_app(APP)["approvedGrants"]["events"] == ["slots:own"]


def test_a_pre_change_registration_with_a_damaged_app_json_marks_the_history_incomplete():
    from kiro_crew.apps.manager_records import app_dir

    def _register(version, events):
        manifest = {"name": APP, "version": version, "permissions": {"events": events}}
        return register_external_app(APP, version, "Test App", manifest_data=manifest)

    # v1 declares ``subagent``; the owner leaves it waiting; then its app.json breaks.
    assert _register("1.0.0", ["slots:own", "subagent"]).ok
    manager_mod._write_approved_grants(APP, {"api": [], "events": ["slots:own"]})
    _as_pre_change_install()
    (app_dir(APP) / APP_MANIFEST_FILENAME).write_text("{not json", encoding="utf-8")

    assert _register("2.0.0", ["slots:own"]).ok
    marks = protected_app_state.read_declared_before(APP)[protected_app_state.HISTORY_INCOMPLETE]
    assert protected_app_state.HISTORY_LOST in marks
    assert _register("3.0.0", ["slots:own", "subagent"]).ok
    assert get_app(APP)["approvedGrants"]["events"] == ["slots:own"]


def test_an_update_that_approves_entries_itself_writes_a_sel_row(tmp_path, monkeypatch):
    from kiro_crew.apps import manager_install

    _installed_v1(tmp_path)
    rows = []

    class _Sel:
        def log_api_access(self, **row):
            rows.append(row)

    monkeypatch.setattr(manager_install, "sel", lambda: _Sel())
    assert update_app(
        _source(tmp_path, "v2", "2.0.0", api=[OLD_API], events=["slots:own", "subagent"])
    ).ok

    approved = [r for r in rows if r.get("operation") == "grants_approved"]
    assert [(r["caller"], r["outcome"]) for r in approved] == [("app_update", "auto_on_update")]
    assert "events=['subagent']" in approved[0]["resources"]


def test_a_re_registration_that_approves_entries_itself_writes_a_sel_row(monkeypatch):
    from kiro_crew.apps import manager_external

    def _register(version, events):
        manifest = {"name": APP, "version": version, "permissions": {"api": [], "events": events}}
        return register_external_app(APP, version, "Test App", manifest_data=manifest)

    assert _register("1.0.0", []).ok
    rows = []

    class _Sel:
        def log_api_access(self, **row):
            rows.append(row)

    monkeypatch.setattr(manager_external, "sel", lambda: _Sel())
    assert _register("2.0.0", ["notification"]).ok

    approved = [r for r in rows if r.get("operation") == "grants_approved"]
    assert [(r["caller"], r["outcome"]) for r in approved] == [("app_register", "auto_on_update")]


def test_a_failed_uninstall_puts_the_declared_before_record_back():
    protected_app_state.record_declared(APP, {}, {"events": ["notification"]})
    snapshot = protected_app_state.snapshot_app(APP)
    protected_app_state.forget_grants(APP)

    protected_app_state.restore_app(APP, snapshot)

    assert protected_app_state.read_declared_before(APP) == {"events": frozenset({"notification"})}


@pytest.mark.parametrize("damage", [b"{not json", b"\xff"], ids=["not-json", "not-utf8"])
def test_a_damaged_declared_before_record_holds_every_added_entry(tmp_path, damage):
    _installed_v1(tmp_path)
    protected_app_state._declared_before_path(APP).write_bytes(damage)

    assert update_app(
        _source(tmp_path, "v2", "2.0.0", api=[OLD_API], events=["slots:own", "subagent"])
    ).ok

    assert get_app(APP)["approvedGrants"]["events"] == ["slots:own"]
    marks = protected_app_state.read_declared_before(APP)[protected_app_state.HISTORY_INCOMPLETE]
    assert protected_app_state.HISTORY_LOST in marks


def test_a_long_entry_keeps_its_history_as_a_digest_and_is_held_when_declared_again():
    """A browser recipe's entry is its whole definition and can pass the length limit."""
    waiting = "x" * (protected_app_state.MAX_DECLARED_ENTRY_CHARS + 1)
    protected_app_state.record_declared(APP, {}, {"messageActions": [waiting]})
    record = protected_app_state.read_declared_before(APP)
    assert record == {"messageActions": frozenset({protected_app_state.declared_key(waiting)})}
    assert all(
        len(e) <= protected_app_state.MAX_DECLARED_ENTRY_CHARS for e in record["messageActions"]
    )

    approved = _after_update(
        existing_approved={"api": [], "events": [], "messageActions": []},
        old_permissions={"messageActions": []},
        new_permissions={"messageActions": [waiting]},
        declared_before=record,
    )

    assert approved["messageActions"] == []


def test_a_seeded_long_entry_is_held_when_declared_again():
    """A pre-change app's seed is keyed like the record, so a long waiting entry stays."""
    _as_pre_change_install()
    waiting = "y" * (protected_app_state.MAX_DECLARED_ENTRY_CHARS + 1)
    seed = {"messageActions": [waiting]}

    approved = _after_update(
        existing_approved={"api": [], "events": [], "messageActions": []},
        old_permissions=seed,
        new_permissions=seed,
        declared_before=protected_app_state.declared_before(APP, seed),
    )

    assert approved["messageActions"] == []


def test_a_family_past_the_count_limit_holds_only_that_family(monkeypatch):
    monkeypatch.setattr(protected_app_state, "MAX_DECLARED_ENTRIES", 2)
    protected_app_state.record_declared(APP, {}, {"linkPreviewHosts": ["a", "b", "c"]})
    record = protected_app_state.read_declared_before(APP)
    assert record == {
        "linkPreviewHosts": frozenset({"a", "b"}),
        protected_app_state.HISTORY_INCOMPLETE: frozenset({"linkPreviewHosts"}),
    }

    approved = _after_update(
        existing_approved={"api": [], "events": [], "linkPreviewHosts": []},
        old_permissions={"linkPreviewHosts": ["a", "b", "c"]},
        new_permissions={"linkPreviewHosts": ["a", "b", "c", "d"], "events": ["slots:own"]},
        declared_before=record,
    )

    assert approved["events"] == ["slots:own"]
    assert "d" not in approved["linkPreviewHosts"]


def test_an_app_json_that_dropped_a_waiting_entry_does_not_approve_it(tmp_path):
    from kiro_crew.apps.manager_records import app_dir

    # v1 declares ``notification``; the owner leaves it waiting.
    assert install_app(
        _source(tmp_path, "v1", api=[OLD_API], events=["slots:own", "notification"])
    ).ok
    manager_mod._write_approved_grants(APP, {"api": [OLD_API], "events": ["slots:own"]})
    # Something that can write the app tree rewrites a valid app.json without it.
    manifest_path = app_dir(APP) / APP_MANIFEST_FILENAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["permissions"]["events"] = ["slots:own"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    # The update reads the protected record, so ``notification`` still waits.
    assert update_app(
        _source(tmp_path, "v2", "2.0.0", api=[OLD_API], events=["slots:own", "notification"])
    ).ok
    assert get_app(APP)["approvedGrants"]["events"] == ["slots:own"]


def test_a_pre_change_app_is_seeded_once_from_its_app_json(tmp_path):
    assert install_app(
        _source(tmp_path, "v1", api=[OLD_API], events=["slots:own", "notification"])
    ).ok
    manager_mod._write_approved_grants(APP, {"api": [OLD_API], "events": ["slots:own"]})
    _as_pre_change_install()

    assert update_app(_source(tmp_path, "v2", "2.0.0", api=[OLD_API], events=["slots:own"])).ok
    # Seeded from v1's app.json, then v2's own entries: no further seed reads app.json.
    assert protected_app_state.read_declared_before(APP)["events"] == frozenset(
        {"slots:own", "notification"}
    )


@pytest.mark.parametrize("damage", [b"{not json", b"\xff"], ids=["not-json", "not-utf8"])
def test_an_uninstall_with_a_damaged_declared_before_record_removes_it(tmp_path, damage):
    _installed_v1(tmp_path)
    path = protected_app_state._declared_before_path(APP)
    path.write_bytes(damage)

    result = uninstall_app(APP)

    assert result.ok, result.error
    assert not path.exists()


def test_an_uninstall_forgets_the_declared_before_record():
    protected_app_state.record_declared(APP, {}, {"events": ["notification"]})
    protected_app_state.forget_grants(APP)
    assert protected_app_state.read_declared_before(APP) == {}


# -- the reading itself ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "family",
    [
        "pods",
        "awsCli",
        "githubCli",
        "pullRequests",
        "kiroOperations",
        "slack",
        "hostData",
        "browserSites",
        "desktopCapabilities",
        "workerAutoApprove",
        "unattended",
        "browserRecipeWatch",
        "browser",
        "browserRecipes",
        "bots",
        "harnessRequirements",
    ],
)
def test_crews_sensitive_families_are_held(family):
    assert held_on_update(family, "anything")


def test_an_update_holds_every_family_an_install_withholds_but_agent_tools():
    # ``agentTools`` are the app's own tools; the owner can turn each one off.
    withheld = set(_OWNER_APPROVED_FAMILIES) - {"agentTools"}
    assert not withheld & ROUTINE_FAMILIES


@pytest.mark.parametrize(
    "scope",
    [
        "slots:all",
        "slots:user",
        "slots:app:other",
        "subagent:all",
        "subagent:user",
        "notification:all",
        "notification:system",
        "log",
        "log:all",
        "*",
        # Install-wide event names reach past the app too.
        "sessions",
        "panels",
        "yolo",
        "artifacts",
        "lessons",
    ],
)
def test_an_added_broad_event_scope_is_held(scope):
    approved = _after_update(
        existing_approved={"api": [], "events": ["slots:own"]},
        old_permissions={"events": ["slots:own"]},
        new_permissions={"events": ["slots:own", scope]},
    )
    assert approved["events"] == ["slots:own"]


@pytest.mark.parametrize("scope", ["slots:own", "subagent", "notification"])
def test_an_added_own_scope_event_is_approved(scope):
    approved = _after_update(
        existing_approved={"api": [], "events": []},
        old_permissions={"events": []},
        new_permissions={"events": [scope]},
    )
    assert approved["events"] == [scope]


def test_a_family_nobody_classified_is_held():
    assert held_on_update("aFamilyAddedLater", "x")


def test_every_routine_family_is_a_staged_one():
    assert ROUTINE_FAMILIES <= set(STAGED_GRANT_FAMILIES)


@pytest.mark.parametrize(
    "entry, held",
    [
        ("github:run", True),  # entitlement github.run
        ("turns.unattended:fs_read", True),  # entitlement turns.unattended
        ("bots:chat", True),
        ("bots:read", True),
        ("responses:write", True),
        ("artifacts:read", True),
    ],
)
def test_crew_api_entitlements_and_bot_scopes_are_held(entry, held):
    assert held_on_update("crewApi", entry) is held


@pytest.mark.parametrize("entry", ["/api/chat", "=/api/chat/slots", "/api/*", "/v1/x", "*"])
def test_every_added_api_entry_is_held(entry):
    assert held_on_update("api", entry)


def test_the_audit_text_names_only_new_entries_and_is_cut_at_its_cap():
    hosts = [f"h{i}.example" for i in range(20_000)]
    assert approved_by_update({"linkPreviewHosts": hosts}, {"linkPreviewHosts": hosts}) == ""
    text = approved_by_update({"events": ["slots:own"]}, {"events": ["slots:own", "subagent"]})
    assert text == "families=events events=['subagent']"
    long = approved_by_update({}, {"linkPreviewHosts": hosts})
    assert long.endswith("...")
    assert len(long) < 500


@pytest.mark.parametrize(
    "record",
    ['{"events": "notification"}', '{"events": ["slots:own", 7]}'],
    ids=["family-not-a-list", "entry-not-a-string"],
)
def test_a_malformed_family_in_the_record_reads_as_incomplete(record):
    path = protected_app_state._declared_before_path(APP)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(record, encoding="utf-8")

    marks = protected_app_state.read_declared_before(APP)[protected_app_state.HISTORY_INCOMPLETE]
    assert protected_app_state.HISTORY_LOST in marks


def test_a_first_registration_whose_record_write_fails_is_refused(monkeypatch):
    def unwritable(_name, _before, _entries):
        raise OSError("no space")

    monkeypatch.setattr(protected_app_state, "record_declared", unwritable)
    manifest = {"name": APP, "version": "1.0.0", "permissions": {"events": ["slots:own"]}}
    result = register_external_app(APP, "1.0.0", "Test App", manifest_data=manifest)

    assert not result.ok
    assert result.error_code == "app_update_grants_record"
    assert get_app(APP) is None


def test_a_registration_leaves_the_frame_origin_scan_to_its_caller(monkeypatch):
    """The registry installer calls ``register_external_app`` on the loop, so the
    directory scan that publishes frame origins must not run inside it."""
    from kiro_crew.apps import frame_sources

    calls = []
    monkeypatch.setattr(frame_sources, "refresh_frame_sources", lambda: calls.append(1) or "")
    manifest = {"name": APP, "version": "1.0.0", "permissions": {"events": []}}
    assert register_external_app(APP, "1.0.0", "Test App", manifest_data=manifest).ok

    assert calls == []

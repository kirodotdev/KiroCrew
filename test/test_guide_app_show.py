"""Guides for apps: ``contributes.guideTargets``, the ``app.show`` action, and who may start one.

The routes run in-process through the real admission
(``dashboard.handlers.guide._resolve_agent_caller``) and the real catalog, with
only the manifest read (``guide_app_show.declared_targets``) stood in for.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from guide_route_helpers import FakeState, agent, run_guide_app

from kiro_crew import guide_app_show, guide_catalog, mcp_guide
from kiro_crew.apps.manifest_contributes import Contributes
from kiro_crew.apps.manifest_guide_targets import (
    MAX_GUIDE_TARGET_LABEL,
    MAX_GUIDE_TARGETS_PER_APP,
    GuideTargetsConfig,
    normalize_page,
)
from kiro_crew.dashboard.handlers import guide as guide_routes

#: The app the helper's ``internal-app`` caller claims (``guide_route_helpers``).
APP = "some-app"
TARGETS = {
    "export": {"label": "Export", "page": "/reports"},
    "budget.new": {"label": "New budget", "page": ""},
    "trust-device": {"label": "Trust this device", "page": ""},
    "wipe": {"label": "Delete all budgets", "page": ""},
}


def _app_show(target: str, app: str = APP) -> list[dict[str, Any]]:
    return [{"id": "app.show", "params": {"app": app, "target": target}}]


# ── the manifest block ──


def test_a_well_formed_block_round_trips() -> None:
    raw = [
        {"id": "export", "label": " Export ", "page": "/reports"},
        {"id": "a.b_c-1", "label": "X"},
    ]
    c = Contributes.from_dict({"guideTargets": raw})
    assert c.validate() == []
    assert c.to_dict()["guideTargets"] == [
        {"id": "export", "label": "Export", "page": "/reports"},
        {"id": "a.b_c-1", "label": "X"},
    ]


@pytest.mark.parametrize(
    ("raw", "needle"),
    [
        ({"id": "Export", "label": "x"}, ".id must"),
        ({"id": "ex port", "label": "x"}, ".id must"),
        ({"id": "x/../y", "label": "x"}, ".id must"),
        ({"id": "x" * 65, "label": "x"}, ".id must"),
        ({"id": "x", "label": "x" * (MAX_GUIDE_TARGET_LABEL + 1)}, ".label must"),
        ({"id": "x", "label": "<b>Export</b>"}, ".label must"),
        ({"id": "x", "label": "Ex\nport"}, ".label must"),
        ({"id": "x", "label": "   "}, ".label must"),
        ({"id": "x", "label": "x", "page": "reports"}, ".page must"),
        ({"id": "x", "label": "x", "page": "//evil.example"}, ".page must"),
        ({"id": "x", "label": "x", "page": "/a/../b"}, ".page must"),
        ({"id": "x", "label": "x", "page": "/%2e%2e/x"}, ".page must"),
        ({"id": "x", "label": "x", "selector": "#btn"}, "unknown keys: selector"),
        ("export", "must be an object"),
    ],
)
def test_a_malformed_entry_refuses_the_install(raw: object, needle: str) -> None:
    errors = Contributes.from_dict({"guideTargets": [raw]}).validate()
    assert any(needle in e for e in errors), errors


@pytest.mark.parametrize(
    "page",
    [
        "/%2e%2e/x",
        "/%2E%2E/x",
        "/a/%2e%2e",
        "/%252e%252e/x",
        "/a/..%2fb",
        "/a%5cb",
        "/a/./b",
        "/a/%00",
        "/a?x=1",
        "/a#b",
        "/%2f%2fevil.example",
        "/%ff",
    ],
)
def test_an_encoded_or_relative_page_is_refused(page: str) -> None:
    """Decoded once, a page that could leave the app's own page refuses the install."""
    assert normalize_page(page) is None
    errors = Contributes.from_dict(
        {"guideTargets": [{"id": "x", "label": "x", "page": page}]}
    ).validate()
    assert any(".page must" in e for e in errors), errors


@pytest.mark.parametrize(
    ("page", "stored"),
    [
        ("/reports", "/reports"),
        ("/a/b-c_d", "/a/b-c_d"),
        ("/%E6%8A%A5%E8%A1%A8", "/\u62a5\u8868"),
    ],
)
def test_a_plain_page_is_stored_decoded(page: str, stored: str) -> None:
    cfg = GuideTargetsConfig.from_value([{"id": "x", "label": "x", "page": page}])
    assert cfg.errors == []
    assert cfg.items[0].page == stored


def test_a_duplicate_id_refuses_the_install() -> None:
    cfg = GuideTargetsConfig.from_value([{"id": "x", "label": "a"}, {"id": "x", "label": "b"}])
    assert cfg.errors == ["contributes.guideTargets[1].id 'x' is declared twice"]
    assert [t.label for t in cfg.items] == ["a"]


def test_a_non_list_or_an_over_cap_list_keeps_nothing() -> None:
    assert GuideTargetsConfig.from_value({"id": "x"}).errors
    many = [{"id": f"t{i}", "label": "x"} for i in range(MAX_GUIDE_TARGETS_PER_APP + 1)]
    over = GuideTargetsConfig.from_value(many)
    assert over.items == [] and over.errors


# ── the catalog's app.show ──


def _validate(actions: object, targets: dict[str, Any] | None = TARGETS) -> list[dict[str, Any]]:
    return guide_catalog.validate_actions(
        actions, app_targets=lambda name: targets if name == APP else None
    )


def test_a_declared_target_becomes_a_one_step_pointing_record() -> None:
    (record,) = _validate(_app_show("export"))
    assert record["params"] == {"app": APP, "target": "export"}
    assert record["label"] == "Export" and record["page"] == "/reports"
    assert record["step_count"] == 1
    assert guide_catalog.record_step_kind(record, 0) == guide_catalog.STEP_UI
    assert guide_catalog.commit_step_index("app.show") is None


@pytest.mark.parametrize(
    ("actions", "targets", "code"),
    [
        (_app_show("import"), TARGETS, "unknown_target"),
        (_app_show("export", app="other-app"), TARGETS, "unknown_app"),
        (_app_show("export"), None, "unknown_app"),
        (_app_show("trust-device"), TARGETS, "sensitive_label"),
        (
            [{"id": "app.show", "params": {"app": APP, "target": "export", "page": "/x"}}],
            TARGETS,
            "invalid_params",
        ),
        (
            [{"id": "app.show", "params": {"app": "../x", "target": "export"}}],
            TARGETS,
            "invalid_params",
        ),
    ],
)
def test_app_show_refuses(actions: object, targets: dict[str, Any] | None, code: str) -> None:
    with pytest.raises(guide_catalog.GuideCatalogError) as exc:
        _validate(actions, targets)
    assert exc.value.code == code


def test_a_removal_label_carries_caution() -> None:
    (record,) = _validate(_app_show("wipe"))
    assert record["caution"] is True


def test_a_label_holding_markup_is_refused_even_past_the_manifest() -> None:
    """A manifest read before the label rule existed is checked again at start."""
    with pytest.raises(guide_catalog.GuideCatalogError):
        _validate(_app_show("x"), {"x": {"label": "see https://example.com", "page": ""}})


@pytest.mark.parametrize("length", [65, 128])
def test_app_show_uses_the_installer_name_contract(
    monkeypatch: pytest.MonkeyPatch, length: int
) -> None:
    from types import SimpleNamespace

    from kiro_crew.apps import manager
    from kiro_crew.apps.manifest_names import APP_NAME_MAX_LENGTH, app_name_error

    app = "a" * length
    manifest = SimpleNamespace(
        name=app,
        contributes=Contributes.from_dict(
            {"guideTargets": [{"id": "export", "label": "Export", "page": "/reports"}]}
        ),
    )

    def enabled(name: str) -> bool:
        assert name == app
        return True

    def get_manifest(name: str) -> SimpleNamespace:
        assert name == app
        return manifest

    monkeypatch.setattr(manager, "is_app_enabled", enabled)
    monkeypatch.setattr(manager, "get_app_manifest", get_manifest)
    assert app_name_error(app) is None
    targets = guide_app_show.declared_targets(app)
    assert targets == {"export": {"label": "Export", "page": "/reports"}}
    params = {"app": app, "target": "export"}
    clean, derived = guide_app_show.validate_app_show(
        params,
        guide_app_show.declared_targets,
        clean_label=str,
        refuses_label=lambda label: False,
        removes=lambda label: False,
    )
    assert clean == params
    assert derived == {"label": "Export", "page": "/reports"}
    schema = guide_catalog.ACTIONS[guide_catalog.ACTION_APP_SHOW].params_schema
    assert schema["properties"]["app"]["maxLength"] == APP_NAME_MAX_LENGTH

    for invalid in ("a" * (APP_NAME_MAX_LENGTH + 1), "some_app", "system", "demo\n"):
        assert app_name_error(invalid) is not None
        assert guide_app_show.declared_targets(invalid) is None
        with pytest.raises(guide_catalog.GuideCatalogError) as exc:
            guide_app_show.validate_app_show(
                {"app": invalid, "target": "export"},
                guide_app_show.declared_targets,
                clean_label=str,
                refuses_label=lambda label: False,
                removes=lambda label: False,
            )
        assert exc.value.code == "invalid_params"


def test_a_disabled_or_missing_app_declares_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.apps import manager

    monkeypatch.setattr(manager, "is_app_enabled", lambda name: False)
    assert guide_app_show.declared_targets(APP) is None
    assert guide_app_show.declared_targets("../etc") is None


def test_a_damaged_app_record_declares_nothing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from kiro_crew.apps import manager

    def enabled(name: str) -> bool:
        assert name == APP
        raise manager.InstalledRecordShapeError("not an object")

    def get_manifest(name: str) -> None:
        pytest.fail("a damaged record must not reach the manifest read")

    monkeypatch.setattr(manager, "is_app_enabled", enabled)
    monkeypatch.setattr(manager, "get_app_manifest", get_manifest)
    assert guide_app_show.declared_targets(APP) is None
    assert caplog.record_tuples == [
        (
            "kiro_crew.guide_app_show",
            30,
            f"Skipping app {APP} guide targets: InstalledRecordShapeError",
        )
    ]


# ── who may start one ──


@pytest.fixture
def declared(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        guide_routes, "declared_targets", lambda name: TARGETS if name == APP else None
    )


def _app_state(slot_app: str = APP) -> FakeState:
    state = FakeState()
    state.open_slot("chat-app")._app = slot_app
    return state


def _start(state: FakeState, actions: object, auth: str, key: str) -> tuple[int, dict]:
    async def go(client):
        resp = await client.post(
            "/api/guide/agent/start", json={"actions": actions}, headers=agent(key, auth=auth)
        )
        return resp.status, await resp.json()

    return run_guide_app(go, state)


def _from_app(state: FakeState, actions: object) -> tuple[int, dict]:
    return _start(state, actions, "internal-app", "dashboard:chat-app")


def _guide_start_ids() -> list[str]:
    from kiro_crew.mcp_guide_tool_list import _list_tools

    (tool,) = [t for t in _list_tools() if t["name"] == "guide_start"]
    return tool["inputSchema"]["properties"]["actions"]["items"]["properties"]["id"]["enum"]


def test_app_show_is_offered_to_agents() -> None:
    assert "app.show" in {a["id"] for a in guide_catalog.list_actions()}
    assert "app.show" in _guide_start_ids()


def test_an_app_session_starts_its_own_app_show(declared) -> None:
    state = _app_state()
    status, body = _from_app(state, _app_show("export"))
    assert status == 200, body
    (record,) = body["actions"]
    assert record["params"] == {"app": APP, "target": "export"}
    assert record["page"] == "/reports"


def test_a_malformed_action_id_is_a_400_not_a_crash(declared) -> None:
    status, body = _from_app(_app_state(), [{"id": [], "params": {}}])
    assert (status, body["code"]) == (400, "unknown_action")


def test_an_undeclared_name_is_refused(declared) -> None:
    status, body = _from_app(_app_state(), _app_show("import"))
    assert (status, body["code"]) == (400, "unknown_target")


def test_another_apps_name_is_refused(declared) -> None:
    status, body = _from_app(_app_state(), _app_show("export", app="other-app"))
    assert (status, body["code"]) == (403, "foreign_app")


def test_a_permission_word_target_is_refused(declared) -> None:
    status, body = _from_app(_app_state(), _app_show("trust-device"))
    assert (status, body["code"]) == (400, "sensitive_label")


@pytest.mark.parametrize(
    "actions",
    [
        [{"id": "settings.show", "params": {"setting_id": "chat.response-verbosity"}}],
        [{"id": "crewmate.create", "params": {"name": "Scout"}}],
        [{"id": "mcp.open_add", "params": {}}],
    ],
    ids=["settings.show", "crewmate.create", "mcp.open_add"],
)
def test_other_dashboard_actions_stay_refused_for_an_app_session(declared, actions) -> None:
    status, body = _from_app(_app_state(), actions)
    assert (status, body["code"]) == (403, "app_scoped_caller")


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"route": "/settings/security", "label": "Sandbox"}, "sensitive_page"),
        ({"label": "Approve all"}, "sensitive_label"),
        ({"label": "Grant access"}, "sensitive_label"),
        ({"label": "Allow tools"}, "sensitive_label"),
    ],
)
def test_an_app_session_cannot_point_ui_find_at_a_trust_root(declared, params, code) -> None:
    status, body = _from_app(_app_state(), [{"id": "ui.find", "params": params}])
    assert (status, body["code"]) == (400, code)


def test_an_app_session_may_point_ui_find_at_a_dashboard_page(declared) -> None:
    routes, _paths = guide_catalog.ui_find_routes()
    route = sorted(r for r in routes if "?" not in r)[0]
    status, body = _from_app(
        _app_state(), [{"id": "ui.find", "params": {"route": route, "label": "New"}}]
    )
    assert status == 200, body


def _from_person(actions: object) -> tuple[int, dict]:
    state = FakeState()
    state.open_slot("chat-1")
    return _start(state, actions, "internal", "dashboard:chat-1")


#: Two enabled apps, each with its own targets, for the person's session.
OTHER_TARGETS = {"sync": {"label": "Sync now", "page": "/"}}


@pytest.fixture
def two_apps(monkeypatch: pytest.MonkeyPatch) -> None:
    by_app = {APP: TARGETS, "other-app": OTHER_TARGETS}
    monkeypatch.setattr(guide_routes, "declared_targets", by_app.get)


@pytest.mark.parametrize("actions", [[None], ["settings.show"], [1]])
def test_a_non_object_action_is_a_400_not_a_crash(declared, actions) -> None:
    status, body = _from_person(actions)
    assert (status, body["code"]) == (400, "invalid_actions")


@pytest.mark.parametrize(("app", "target"), [(APP, "export"), ("other-app", "sync")])
def test_the_persons_session_starts_app_show_for_any_enabled_app(
    two_apps, app: str, target: str
) -> None:
    status, body = _from_person(_app_show(target, app=app))
    assert status == 200, body
    assert body["actions"][0]["params"] == {"app": app, "target": target}


@pytest.mark.parametrize(
    ("app", "target", "code"),
    [
        # One app's target cannot be reached through another app's name.
        ("other-app", "export", "unknown_target"),
        (APP, "sync", "unknown_target"),
        (APP, "import", "unknown_target"),
        ("missing-app", "export", "unknown_app"),
        (APP, "trust-device", "sensitive_label"),
    ],
)
def test_the_persons_app_show_is_checked_against_that_apps_own_targets(
    two_apps, app: str, target: str, code: str
) -> None:
    status, body = _from_person(_app_show(target, app=app))
    assert (status, body["code"]) == (400, code)


def test_an_app_claim_on_a_session_the_app_does_not_own_is_refused(declared) -> None:
    """The transport derived an app for a caller whose slot is a person's chat."""
    state = FakeState()
    state.open_slot("chat-1")
    status, body = _start(state, _app_show("export"), "internal-app", "dashboard:chat-1")
    assert (status, body["code"]) == (403, "app_caller")


def test_an_app_slot_with_no_matching_claim_is_refused(declared) -> None:
    """The slot is the app's, but the transport did not derive that app."""
    status, body = _start(_app_state(), _app_show("export"), "internal", "dashboard:chat-app")
    assert (status, body["code"]) == (403, "app_scoped_caller")


def test_a_token_caller_never_reaches_the_agent_half(declared) -> None:
    status, body = _start(_app_state(), _app_show("export"), "app", "dashboard:chat-app")
    assert (status, body["code"]) == (403, "internal_secret_required")


def test_an_app_session_still_cannot_observe_the_tab() -> None:
    async def go(client):
        resp = await client.post(
            "/api/guide/agent/observe",
            json={"targets": []},
            headers=agent("dashboard:chat-app", auth="internal-app"),
        )
        return resp.status, await resp.json()

    status, body = run_guide_app(go, _app_state())
    assert (status, body["code"]) == (403, "app_caller")


# ── any turn may offer a guide; one card per conversation ──


@pytest.mark.parametrize("user_sent", [False, True], ids=["wake_or_relay", "user_turn"])
def test_a_turn_the_user_did_not_send_may_offer_a_guide(user_sent: bool) -> None:
    """A loop wake, a cron injection or a relayed ``session_send`` running in a live
    dashboard slot offers a card the person still has to press."""
    state = FakeState()
    state.open_slot("chat-1")._turn_user_sent = user_sent
    status, body = _start(
        state, [{"id": "mcp.open_add", "params": {}}], "internal", "dashboard:chat-1"
    )
    assert status == 200, body
    assert body["status"] == "offered"


def _two_starts(first_user_sent: bool, second_user_sent: bool, *, press: bool):
    state = FakeState()
    slot = state.open_slot("chat-1")
    actions = [{"id": "mcp.open_add", "params": {}}]

    async def go(client):
        slot._turn_user_sent = first_user_sent
        first = await client.post(
            "/api/guide/agent/start", json={"actions": actions}, headers=agent("dashboard:chat-1")
        )
        first_body = await first.json()
        if press:
            # The person pressed Start in their tab.
            guide_routes.guide_store_for(state).claim(
                guide_id=first_body["guide_id"], tab_id="tab-1", revision=first_body["revision"]
            )
        slot._turn_user_sent = second_user_sent
        second = await client.post(
            "/api/guide/agent/start", json={"actions": actions}, headers=agent("dashboard:chat-1")
        )
        return first_body, second.status, await second.json()

    return run_guide_app(go, state)


def test_a_turn_the_user_did_not_send_cannot_replace_a_guide_they_started() -> None:
    first, status, body = _two_starts(True, False, press=True)
    assert (status, body["code"]) == (409, "guide_in_progress")


def test_a_started_guide_stays_protected_after_its_tabs_lease_lapses() -> None:
    """The lapse moves the guide back to ``offered``; it is still the person's."""
    from kiro_crew.dashboard.guide_runs import TAB_LEASE_SECONDS, GuideError, GuideStore

    now = [1000.0]
    store = GuideStore(clock=lambda: now[0])
    actions = [{"id": "mcp.open_add", "params": {}}]
    g = store.start(slot_key="chat-1", session_key="dashboard:chat-1", actions=actions)
    store.claim(guide_id=g["guide_id"], tab_id="tab-1", revision=g["revision"])
    now[0] += TAB_LEASE_SECONDS + 1
    with pytest.raises(GuideError) as exc:
        store.start_superseding(
            slot_key="chat-1",
            session_key="dashboard:chat-1",
            actions=actions,
            replace_started=False,
        )
    assert exc.value.code == "guide_in_progress"
    (kept,) = [x for x in store.pending("chat-1") if x["guide_id"] == g["guide_id"]]
    assert kept["status"] == "offered"


@pytest.mark.parametrize(
    ("press", "user_sent", "expected"),
    [(True, False, 409), (True, True, 200), (False, False, 200)],
    ids=["started_background", "started_user_turn", "offer_background"],
)
def test_a_turn_the_user_did_not_send_cannot_cancel_a_guide_they_started(
    press: bool, user_sent: bool, expected: int
) -> None:
    """Cancelling first is no way around ``guide_in_progress``."""
    state = FakeState()
    slot = state.open_slot("chat-1")

    async def go(client):
        first = await client.post(
            "/api/guide/agent/start",
            json={"actions": [{"id": "mcp.open_add", "params": {}}]},
            headers=agent("dashboard:chat-1"),
        )
        g = await first.json()
        if press:
            guide_routes.guide_store_for(state).claim(
                guide_id=g["guide_id"], tab_id="tab-1", revision=g["revision"]
            )
        slot._turn_user_sent = user_sent
        resp = await client.post(
            "/api/guide/agent/cancel",
            json={"guide_id": g["guide_id"]},
            headers=agent("dashboard:chat-1"),
        )
        return resp.status, await resp.json()

    status, body = run_guide_app(go, state)
    assert status == expected, body
    if expected == 409:
        assert body["code"] == "guide_in_progress"


def test_a_replayed_guide_is_an_offer_again_until_started() -> None:
    from kiro_crew.dashboard.guide_runs import GuideStore

    store = GuideStore(clock=lambda: 1000.0)
    actions = [{"id": "mcp.open_add", "params": {}}]
    g = store.start(slot_key="chat-1", session_key="dashboard:chat-1", actions=actions)
    g = store.claim(guide_id=g["guide_id"], tab_id="tab-1", revision=g["revision"])
    for step in range(g["actions"][0]["step_count"]):
        g = store.progress(
            guide_id=g["guide_id"],
            tab_id="tab-1",
            revision=g["revision"],
            action_index=0,
            step_index=step,
            outcome="observed",
        )
    assert g["status"] == "completed", g
    store.replay(guide_id=g["guide_id"], revision=g["revision"])
    _new, superseded = store.start_superseding(
        slot_key="chat-1", session_key="dashboard:chat-1", actions=actions, replace_started=False
    )
    assert [x["guide_id"] for x in superseded] == [g["guide_id"]]


def test_the_users_own_turn_may_replace_a_guide_they_started() -> None:
    first, status, body = _two_starts(True, True, press=True)
    assert status == 200, body
    assert body["superseded"] == [first["guide_id"]]


def test_a_second_offer_replaces_the_first_card() -> None:
    state = FakeState()
    state.open_slot("chat-1")._turn_user_sent = False
    actions = [{"id": "mcp.open_add", "params": {}}]

    async def go(client):
        out = []
        for _ in range(2):
            resp = await client.post(
                "/api/guide/agent/start",
                json={"actions": actions},
                headers=agent("dashboard:chat-1"),
            )
            out.append(await resp.json())
        pending = guide_routes.guide_store_for(state).pending("chat-1")
        return out, pending

    (first, second), pending = run_guide_app(go, state)
    assert second["superseded"] == [first["guide_id"]]
    live = [g for g in pending if g["status"] == "offered"]
    assert [g["guide_id"] for g in live] == [second["guide_id"]]


def test_a_scheduled_run_still_cannot_offer_a_guide() -> None:
    state = FakeState()
    state.open_slot("cron-job-1")
    status, body = _start(
        state, [{"id": "mcp.open_add", "params": {}}], "internal", "dashboard:cron-job-1"
    )
    assert status == 403 and body["code"] in {"unattended_caller", "unattested_caller"}, body


# ── find_ui offers the app's own targets ──


def _language_from(state: FakeState, key: str, auth: str) -> tuple[int, dict]:
    async def go(client):
        resp = await client.get("/api/guide/agent/language", headers=agent(key, auth=auth))
        return resp.status, await resp.json()

    return run_guide_app(go, state)


def test_the_language_answer_carries_the_apps_targets_only_for_its_own_session(declared) -> None:
    status, body = _language_from(_app_state(), "dashboard:chat-app", "internal-app")
    assert status == 200
    assert body["app"] == APP and {t["id"] for t in body["app_targets"]} == set(TARGETS)


def test_the_persons_language_answer_carries_every_enabled_apps_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [{"app": APP, "id": "export", "label": "Export", "page": "/reports"}]
    monkeypatch.setattr(guide_routes, "enabled_app_targets", lambda: (rows, False))
    state = FakeState()
    state.open_slot("chat-1")
    status, body = _language_from(state, "dashboard:chat-1", "internal")
    assert status == 200
    assert (body["app"], body["app_targets"]) == ("", rows)
    assert "app_targets_truncated" not in body
    monkeypatch.setattr(guide_routes, "enabled_app_targets", lambda: (rows, True))
    status, body = _language_from(state, "dashboard:chat-1", "internal")
    assert body["app_targets_truncated"] is True


def test_enabled_app_targets_skips_a_damaged_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from kiro_crew.apps import manager

    manifest = SimpleNamespace(
        name=APP,
        contributes=Contributes.from_dict(
            {"guideTargets": [{"id": "export", "label": "Export", "page": "/reports"}]}
        ),
    )

    def enabled(name: str) -> bool:
        if name == "damaged-app":
            raise manager.InstalledRecordShapeError("not an object")
        assert name == APP
        return True

    def get_manifest(name: str) -> SimpleNamespace:
        assert name == APP
        return manifest

    monkeypatch.setattr(manager, "_recorded_app_names", lambda root: ("damaged-app", APP))
    monkeypatch.setattr(manager, "is_app_enabled", enabled)
    monkeypatch.setattr(manager, "get_app_manifest", get_manifest)
    assert guide_app_show.enabled_app_targets() == (
        [{"app": APP, "id": "export", "label": "Export", "page": "/reports"}],
        False,
    )


def test_enabled_app_targets_reads_each_enabled_app_and_stops_at_the_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.apps import manager

    many = {f"t{i:03d}": {"label": "x", "page": ""} for i in range(150)}
    by_app = {"a-app": many, "b-app": many, "off-app": None}
    monkeypatch.setattr(manager, "_recorded_app_names", lambda root: tuple(sorted(by_app)))
    monkeypatch.setattr(guide_app_show, "declared_targets", by_app.get)
    rows, truncated = guide_app_show.enabled_app_targets()
    assert truncated is True
    assert len(rows) == guide_app_show.MAX_OWNER_APP_TARGETS
    assert rows[0] == {"app": "a-app", "id": "t000", "label": "x", "page": ""}
    assert {r["app"] for r in rows} == {"a-app", "b-app"}
    by_app.pop("b-app")
    assert guide_app_show.enabled_app_targets() == (
        [{"app": "a-app", "id": k, **v} for k, v in sorted(many.items())],
        False,
    )


@pytest.mark.parametrize("ambiguous", [False, True])
def test_find_ui_in_the_persons_session_offers_app_show_after_the_dashboards_results(
    ambiguous: bool,
) -> None:
    answer = {
        "ui_lang": "en",
        "app": "",
        "app_targets": [
            {"app": APP, "id": "export", "label": "Export", "page": "/reports"},
            {"app": "other-app", "id": "export-all", "label": "Export all", "page": ""},
        ],
    }
    own = {"id": "setting:x", "guide_ref": {"action_id": "settings.show", "params": {}}}
    base = {"status": "ok", "results": [own], "ambiguous": ambiguous, "tied": 2}
    out = mcp_guide._with_app_targets(base, answer, "export")
    assert out["ambiguous"] is ambiguous
    assert out["tied"] == 2
    first, *apps = out["results"]
    assert first == own
    assert [(r["app"], r["guide_ref"]["params"]["target"]) for r in apps] == [
        (APP, "export"),
        ("other-app", "export-all"),
    ]
    assert all(r["guide_ref"]["action_id"] == "app.show" for r in apps)
    missed = mcp_guide._with_app_targets({"status": "no_match", "results": []}, answer, "export")
    assert missed["status"] == "ok" and missed["results"][0]["app"] == APP


@pytest.mark.parametrize("apps", [(APP,), (APP, APP), (APP, "other-app"), (APP, APP, "other-app")])
def test_find_ui_clarifies_matching_controls_in_distinct_apps(apps) -> None:
    answer = {
        "app": "",
        "app_targets": [
            {"app": app, "id": f"reconcile-{i}", "label": "Reconcile", "page": "/reports"}
            for i, app in enumerate(apps)
        ],
    }
    out = mcp_guide._with_app_targets({"status": "no_match", "results": []}, answer, "reconcile")
    assert len(out["results"]) == len(apps)
    assert all("guide_ref" in row for row in out["results"])
    if len(set(apps)) > 1:
        assert out["ambiguous"] is True
        assert out["tied"] == len(apps)
        assert mcp_guide._find_ui_next(out) == mcp_guide._AMBIGUOUS_NO_GUIDE_NOTE
    else:
        assert out["ambiguous"] is False
        assert "tied" not in out
        assert "pass it to guide_start now" in mcp_guide._find_ui_next(out)


def test_find_ui_offers_no_guide_the_catalog_would_refuse() -> None:
    """A permission-word or markup label stays a text-only row."""
    answer = {
        "app": APP,
        "app_targets": [{"app": APP, "id": k, **v} for k, v in TARGETS.items()]
        + [{"app": APP, "id": "help", "label": "see https://example.com", "page": ""}],
    }
    base = {"status": "no_match", "results": []}
    trust = mcp_guide._with_app_targets(base, answer, "trust device")["results"]
    assert [r["id"] for r in trust] == ["app:some-app:trust-device"]
    assert "guide_ref" not in trust[0]
    assert (
        mcp_guide._find_ui_next({"status": "ok", "results": trust}) == mcp_guide._APP_CONTROL_NOTE
    )
    link = mcp_guide._with_app_targets(base, answer, "example")["results"]
    assert link and "guide_ref" not in link[0]
    export = mcp_guide._with_app_targets(base, answer, "export")["results"]
    assert export[0]["guide_ref"]["action_id"] == "app.show"


def test_find_ui_says_when_the_gateway_cut_the_app_targets() -> None:
    """A miss on a cut list is not proof the control is absent."""
    answer = {"app": "", "app_targets": [], "app_targets_truncated": True}
    base = {"status": "no_match", "results": []}
    assert mcp_guide._with_app_targets(base, answer, "export")["app_targets_truncated"] is True
    assert "app_targets_truncated" not in mcp_guide._with_app_targets(
        base, answer, "export", "settings"
    )


def test_find_ui_in_an_app_session_offers_its_own_target_while_on() -> None:
    answer = {
        "app": APP,
        "app_targets": [
            {"app": APP, "id": "export", "label": "Export", "page": "/reports"},
            # Never another app's row in an app's own session.
            {"app": "other-app", "id": "export-all", "label": "Export all", "page": ""},
        ],
    }
    out = mcp_guide._with_app_targets({"status": "no_match", "results": []}, answer, "export")
    (row,) = out["results"]
    assert row["guide_ref"] == {"action_id": "app.show", "params": {"app": APP, "target": "export"}}
    assert mcp_guide._find_ui_next(out) != mcp_guide._APP_CONTROL_NOTE


def test_find_ui_reads_the_app_targets_from_an_observation(monkeypatch) -> None:
    """The person's search is observed, so the observation brings the targets."""
    obs = {
        "status": "not_observed",
        "reason": "no_tab",
        "ui_lang": "en",
        "app": "",
        "app_targets": [{"app": APP, "id": "export", "label": "Export", "page": "/reports"}],
    }
    monkeypatch.setattr(mcp_guide, "_observe", lambda ids: dict(obs))
    monkeypatch.setattr(mcp_guide, "_observable_ids", lambda d: ["page.x"])
    monkeypatch.setattr(mcp_guide, "_get", lambda *a, **k: pytest.fail("no second call"))
    out = mcp_guide._find_with_live("export", None, None)
    assert any(r.get("id") == "app:some-app:export" for r in out["results"])


def test_find_ui_in_an_app_session_puts_its_matching_target_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The app's session is never observed, so the one language call brings its targets."""
    rows = [{"id": k, **v} for k, v in TARGETS.items()]
    calls: list[str] = []
    monkeypatch.setattr(mcp_guide, "_strict_session_key", lambda: ("dashboard:chat-app", ""))
    monkeypatch.setattr(mcp_guide, "_observe", lambda ids: {})

    def fake_get(path, **_k):
        calls.append(path)
        return {"ui_lang": "", "source": "unknown", "app": APP, "app_targets": rows}

    monkeypatch.setattr(mcp_guide, "_get", fake_get)
    out = mcp_guide._find_with_live("where is export", None, None)
    assert calls == ["/api/guide/agent/language"]
    row = out["results"][0]
    assert (row["id"], row["label"], row["page"]) == ("app:some-app:export", "Export", "/reports")
    assert row["guide_ref"] == {"action_id": "app.show", "params": {"app": APP, "target": "export"}}
    assert mcp_guide._find_ui_next(out) != mcp_guide._APP_CONTROL_NOTE


def test_find_ui_needs_every_query_word_to_match_a_target() -> None:
    answer = {"app": APP, "app_targets": [{"id": k, **v} for k, v in TARGETS.items()]}
    base = {"status": "no_match", "results": []}
    assert mcp_guide._with_app_targets(base, answer, "export settings") == base
    assert mcp_guide._with_app_targets(base, {"ui_lang": "en"}, "export") is base


def test_find_ui_kept_to_one_surface_offers_no_app_target() -> None:
    """``surface="settings"`` asks for Settings only; the app's page is not one."""
    answer = {"app": APP, "app_targets": [{"id": k, **v} for k, v in TARGETS.items()]}
    base = {"status": "no_match", "results": []}
    assert mcp_guide._with_app_targets(base, answer, "export", "settings") == {
        **base,
        "results": [],
    }
    assert mcp_guide._with_app_targets(base, answer, "export")["status"] == "ok"


def test_find_ui_offers_an_app_session_only_guides_it_may_start() -> None:
    answer = {"app": APP, "app_targets": []}
    base = {
        "status": "ok",
        "results": [
            {"id": "setting:x", "guide_ref": {"action_id": "settings.show", "params": {}}},
            {"id": "page.y", "guide_ref": {"action_id": "ui.show", "params": {}}},
        ],
    }
    out = mcp_guide._with_app_targets(base, answer, "anything")
    assert "guide_ref" not in out["results"][0]
    assert out["results"][1]["guide_ref"]["action_id"] == "ui.show"
    # Outside an app's session nothing is dropped.
    assert mcp_guide._with_app_targets(base, {"ui_lang": "en"}, "anything") is base


@pytest.mark.parametrize(
    "answer", [{"ui_lang": "en", "app": APP, "app_targets": []}, {"ui_lang": "en"}]
)
def test_an_area_listing_offers_an_app_session_only_guides_it_may_start(
    monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any]
) -> None:
    """``find_ui`` with ``area`` filters guide_refs the same way a search does."""
    from kiro_crew import ui_index

    seen: dict[str, Any] = {}

    def browse(area, lang, offset, label_lang=None):
        seen["label_lang"] = label_lang
        return {
            "status": "ok",
            "area": area,
            "entries": [
                {"id": "setting:x", "guide_ref": {"action_id": "settings.show", "params": {}}},
                {"id": "page.y", "guide_ref": {"action_id": "ui.show", "params": {}}},
            ],
        }

    monkeypatch.setattr(mcp_guide, "_strict_session_key", lambda: ("dashboard:chat-app", ""))
    monkeypatch.setattr(mcp_guide, "_get", lambda path, **_k: dict(answer))
    monkeypatch.setattr(ui_index, "browse_ui", browse)
    out = json.loads(mcp_guide._call_tool_inner("find_ui", {"area": "settings"}))
    assert seen["label_lang"] == "en"
    first, second = out["entries"]
    assert second["guide_ref"]["action_id"] == "ui.show"
    if "app" in answer:
        assert "guide_ref" not in first
    else:
        assert first["guide_ref"]["action_id"] == "settings.show"

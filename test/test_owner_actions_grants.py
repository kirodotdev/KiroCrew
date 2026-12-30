"""Standing grants for an app's owner actions: the store, the match, the cards, the routes.

What is pinned: only attach, detach and a pod sign-in mode switch may be granted, with a
scope a grant for every machine is not; a grant expires (30 days by default, 90 at most)
and may be limited in uses; an attach grant must match both the destination as typed and
the host name ssh resolved; a detach grant covers deleting the host-pods folder only when
it says so; a record the gateway did not write is dropped; a grant covers its own app's
request from a chat no owner can be asked in (``via=grant:<id>``) and no other app's; a
grant is made only by its card's step, listed and revoked by the owner; the cards are ones
an agent may propose, worded by core; and ``ctx.owner_actions.grants()`` reads the app's own.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import change_card_catalog as catalog
from kiro_crew import change_card_owner_action_grant as grant_cards
from kiro_crew.apps.owner_actions_sdk import AppOwnerActionsSDK
from kiro_crew.dashboard.handlers import owner_actions as route
from kiro_crew.owner_actions import callers, executor, grants, request_kinds
from kiro_crew.owner_actions import requests as flow

APP = "fleet-app"
KEY = b"k" * 32


@pytest.fixture()
def state(tmp_path) -> Any:
    st = SimpleNamespace()
    st.owner_action_grants = grants.GrantStore(tmp_path / grants.STORE_NAME, key_source=lambda: KEY)
    return st


# ── scope and terms ──


def _scope(kind: str) -> dict:
    return {"modes": ["host"]} if kind == "pod_sign_in.set_mode" else {"destination": "*.lab"}


def test_only_three_kinds_may_be_granted() -> None:
    for kind in ("host.attach", "host.detach", "pod_sign_in.set_mode"):
        assert grants.clean_scope(kind, _scope(kind))
    for kind in ("host.forget", "pod_sign_in.remove_key", "pod_sign_in.set_key", "host.check"):
        with pytest.raises(grants.GrantError) as refused:
            grants.clean_scope(kind, {})
        assert refused.value.code == "not_grantable"


@pytest.mark.parametrize(
    "scope",
    [
        {"destination": "*"},
        {"destination": "*@*"},
        {"destination": "**"},
        {"destination": "?*"},
        {"destination": "*@**"},
        {"destination": "deploy@*"},
        {"destination": "*.*"},
        {"destination": "a b"},
        {},
        {"x": 1},
    ],
)
def test_an_attach_scope_names_its_machines(scope) -> None:
    with pytest.raises(grants.GrantError):
        grants.clean_scope("host.attach", scope)


@pytest.mark.parametrize("glob", ["*.lab.example", "b?.lab.example", "deploy@build*"])
def test_an_attach_scope_that_names_a_host_is_kept(glob) -> None:
    assert grants.clean_scope("host.attach", {"destination": glob})["destination"] == glob


def test_a_grant_ends_within_ninety_days() -> None:
    assert grants.clean_terms(None, None) == (30, None)
    assert grants.clean_terms(90, 5) == (90, 5)
    for days, uses in ((0, None), (91, None), (30, 0), (True, None)):
        with pytest.raises(grants.GrantError):
            grants.clean_terms(days, uses)


# ── what a grant covers ──


def _grant(kind: str, **scope: Any) -> dict:
    return {"kind": kind, "scope": scope}


def test_an_attach_grant_matches_the_destination_and_the_resolved_host() -> None:
    g = _grant("host.attach", destination="*.lab.example")
    facts = {"destination": "me@b1.lab.example", "hostname": "b1.lab.example"}
    assert grants.covers(g, "host.attach", {}, facts)
    assert not grants.covers(g, "host.attach", {}, {**facts, "hostname": "evil.example"})
    assert not grants.covers(g, "host.detach", {}, facts)


def test_an_account_qualified_attach_grant_matches_its_exact_destination() -> None:
    g = {"kind": "host.attach", "scope": {"destination": "deploy@build.example"}}
    facts = {"destination": "deploy@build.example", "hostname": "build.example", "user": "deploy"}
    assert grants.covers(g, "host.attach", {}, facts)
    assert not grants.covers(g, "host.attach", {}, {**facts, "user": "root"})
    assert not grants.covers(g, "host.attach", {}, {**facts, "hostname": "evil.example"})


def test_an_account_part_matches_with_case_and_the_host_part_without() -> None:
    """``Build`` and ``build`` are two accounts; ``BOX`` and ``box`` one host."""
    g = {"kind": "host.attach", "scope": {"destination": "Build@box.example"}}
    facts = {"destination": "Build@BOX.example", "hostname": "box.EXAMPLE", "user": "Build"}
    assert grants.covers(g, "host.attach", {}, facts)
    other = {"destination": "build@box.example", "hostname": "box.example", "user": "build"}
    assert not grants.covers(g, "host.attach", {}, other)
    assert not grants.covers(g, "host.attach", {}, {**facts, "user": "build"})
    d = {"kind": "host.detach", "scope": {"destination": "Build@box.example"}}
    assert grants.covers(d, "host.detach", {}, {"destination": "Build@Box.example"})
    assert not grants.covers(d, "host.detach", {}, {"destination": "build@box.example"})


def test_a_detach_grant_covers_a_clean_only_when_it_says_so() -> None:
    facts = {"destination": "me@b1.lab.example"}
    plain = _grant("host.detach", destination="*.lab.example", clean=False)
    assert grants.covers(plain, "host.detach", {"clean": False}, facts)
    assert not grants.covers(plain, "host.detach", {"clean": True}, facts)
    assert grants.covers(
        {**plain, "scope": {**plain["scope"], "clean": True}}, "host.detach", {"clean": True}, facts
    )


def test_a_mode_grant_covers_its_modes_and_never_a_withdrawal() -> None:
    g = _grant("pod_sign_in.set_mode", modes=["api_key", "host"])
    assert grants.covers(g, "pod_sign_in.set_mode", {"mode": "host"}, {})
    assert not grants.covers(g, "pod_sign_in.set_mode", {"mode": "host_login"}, {})
    assert not grants.covers(
        g, "pod_sign_in.set_mode", {"mode": "host", "host_login_allowed": False}, {}
    )


# ── the store ──


def test_the_store_keeps_grants_and_drops_one_it_did_not_write(state, tmp_path) -> None:
    store = state.owner_action_grants
    made = store.add(APP, "host.attach", {"destination": "*.lab.example"}, 30, None)
    assert [g["id"] for g in store.live()] == [made["id"]]
    path = tmp_path / grants.STORE_NAME
    rows = json.loads(path.read_text())
    rows[0]["scope"]["destination"] = "*.example"
    rows.append({**rows[0], "id": "g_planted", "mac": "0" * 64})
    path.write_text(json.dumps(rows))
    fresh = grants.GrantStore(path, key_source=lambda: KEY)
    assert fresh.live() == []


@pytest.mark.parametrize("operation", ["add", "revoke", "use"])
def test_failed_write_keeps_committed_grants(state, tmp_path, monkeypatch, operation) -> None:
    store = state.owner_action_grants
    made = store.add(APP, "host.attach", {"destination": "*.lab"}, 30, 1)
    before = store.live()

    def fail_write(*args, **kwargs):
        raise OSError("write failed")

    monkeypatch.setattr("kiro_crew.atomic_write.atomic_write", fail_write)
    with pytest.raises(OSError, match="write failed"):
        if operation == "add":
            store.add(APP, "host.detach", {"destination": "*.lab"}, 30, None)
        elif operation == "revoke":
            store.revoke(grant_id=made["id"])
        else:
            store.use(made["id"])
    fresh = grants.GrantStore(tmp_path / grants.STORE_NAME, key_source=lambda: KEY)
    assert store.live() == fresh.live() == before


def test_unreadable_store_refuses_changes_and_retries_the_read(state, tmp_path, monkeypatch):
    made = state.owner_action_grants.add(APP, "host.attach", {"destination": "*.lab"}, 30, 1)
    path = tmp_path / grants.STORE_NAME
    before = path.read_bytes()
    store = grants.GrantStore(path, key_source=lambda: KEY)

    def fail_read(*args, **kwargs):
        raise OSError("read failed")

    with monkeypatch.context() as patch:
        patch.setattr(type(path), "read_text", fail_read)
        with pytest.raises(OSError, match="read failed"):
            store.live()
        with pytest.raises(OSError, match="read failed"):
            store.add(APP, "host.detach", {"destination": "*.lab"}, 30, None)
    assert path.read_bytes() == before
    assert [g["id"] for g in store.live()] == [made["id"]]


@pytest.mark.parametrize("contents", ["[", "{}"])
def test_invalid_store_is_not_replaced(state, tmp_path, contents) -> None:
    path = tmp_path / grants.STORE_NAME
    path.parent.mkdir()
    path.write_text(contents, encoding="utf-8")
    with pytest.raises(ValueError):
        state.owner_action_grants.add(APP, "host.attach", {"destination": "*.lab"}, 30, 1)
    assert path.read_text(encoding="utf-8") == contents


def test_a_grant_runs_out_of_uses_and_time(state) -> None:
    store = state.owner_action_grants
    once = store.add(APP, "host.attach", {"destination": "*.lab"}, 30, 1)
    assert store.use(once["id"]) is True and store.use(once["id"]) is False
    assert store.live() == []
    store.add(APP, "host.attach", {"destination": "*.lab"}, 1, None)
    assert store.live(now=time.time() + 2 * 86400) == []


def test_a_new_grant_at_the_cap_drops_used_up_grants_before_a_live_one(state, monkeypatch) -> None:
    monkeypatch.setattr(grants, "MAX_GRANTS", 3)
    store = state.owner_action_grants
    oldest = store.add(APP, "host.attach", {"destination": "*.lab"}, 30, None)
    for _ in range(2):
        spent = store.add(APP, "host.attach", {"destination": "*.lab"}, 30, 1)
        assert store.use(spent["id"]) is True
    newest = store.add(APP, "host.attach", {"destination": "*.lab"}, 30, None)
    assert {g["id"] for g in store.live()} == {oldest["id"], newest["id"]}


def test_a_grant_is_revoked_by_id_or_by_app_and_kind(state) -> None:
    store = state.owner_action_grants
    a = store.add(APP, "host.attach", {"destination": "*.lab"}, 30, None)
    store.add(APP, "host.detach", {"destination": "*.lab", "clean": False}, 30, None)
    assert store.revoke(grant_id=a["id"]) == 1
    assert store.revoke(app=APP, kind="host.detach") == 1 and store.live() == []


# ── the decider in the request flow ──


@pytest.fixture()
def flow_ready(monkeypatch) -> list[Any]:
    calls: list[Any] = []

    async def perform(st: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        calls.append((kind, args, actor))
        return 201, {"ok": True}

    async def resolve(st: Any, args: dict, app: str) -> dict:
        return {"destination": args["destination"], "hostname": args["destination"].split("@")[-1]}

    monkeypatch.setattr(executor, "perform", perform)
    spec = request_kinds.REQUEST_KINDS["host.attach"]
    monkeypatch.setitem(
        request_kinds.REQUEST_KINDS,
        "host.attach",
        spec.__class__(**{**spec.__dict__, "resolve": resolve}),
    )
    monkeypatch.setattr(flow, "_declared_kinds", lambda app: frozenset({"host.attach"}))
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda app: True)
    monkeypatch.setattr(flow, "_app_label", lambda app: "Fleet")
    monkeypatch.setattr(flow, "CARRIERS", [])
    monkeypatch.setattr(flow, "DECIDERS", [grants.grant_decider])
    return calls


def _ask(state: Any, dest: str, app: str = APP) -> dict:
    return asyncio.run(
        flow.handle(
            state,
            app=app,
            tool="fleet_attach",
            kind="host.attach",
            args={"destination": dest},
            chat=callers.AskingChat(callers.ABSENT, "subagent:x"),
            wait_secs=0,
        )
    )


def test_a_grant_covers_its_apps_request_where_no_owner_can_be_asked(state, flow_ready) -> None:
    made = state.owner_action_grants.add(
        APP, "host.attach", {"destination": "*.lab.example"}, 30, 2
    )
    out = _ask(state, "me@b1.lab.example")
    assert out["state"] == flow.DONE and out["via"] == f"grant:{made['id']}"
    _kind, _args, actor = flow_ready[0]
    assert actor.via == f"grant:{made['id']}" and actor.app == APP
    assert state.owner_action_grants.live()[0]["uses_left"] == 1


def test_a_grant_does_not_cover_another_machine_or_another_app(state, flow_ready) -> None:
    state.owner_action_grants.add(APP, "host.attach", {"destination": "*.lab.example"}, 30, None)
    assert _ask(state, "me@other.example")["state"] == flow.OWNER_ABSENT
    assert _ask(state, "me@b1.lab.example", app="other-app")["state"] == flow.OWNER_ABSENT
    assert flow_ready == []


# ── the cards ──


def test_the_grant_cards_are_ones_an_agent_may_propose() -> None:
    listed = {k["id"] for k in catalog.list_kinds()}
    assert {grant_cards.KIND_GRANT, grant_cards.KIND_REVOKE} <= listed
    p = catalog.validate_params(
        grant_cards.KIND_GRANT,
        {"app": APP, "kind": "host.attach", "scope": {"destination": "*.lab"}},
    )
    assert p == {"app": APP, "kind": "host.attach", "scope": {"destination": "*.lab"}, "days": 30}
    with pytest.raises(catalog.CardCatalogError):
        catalog.validate_params(
            grant_cards.KIND_GRANT, {"app": APP, "kind": "host.forget", "scope": {}}
        )


def test_the_grant_card_is_worded_by_core_and_steps_to_the_grant_route() -> None:
    out: dict[str, Any] = {}
    p = {"app": APP, "kind": "host.attach", "scope": {"destination": "*.lab"}, "days": 7, "uses": 3}
    grant_cards.build_grant_preview(p, {"installed": True, "label": "Fleet", "grants": []}, out)
    assert (
        out["title"]
        == "Let Fleet attach machines matching *.lab without asking you, for 7 days, at most 3 times"
    )
    assert out["risk"] == "widen" and out["apply"][0]["path"] == grant_cards.GRANT_ROUTE
    assert ("POST", grant_cards.GRANT_ROUTE) in catalog.HOOKED_ROUTES


def test_a_revoke_card_lists_the_grants_it_ends() -> None:
    out: dict[str, Any] = {}
    p = {"app": APP, "kind": "host.attach"}
    live = [{"scope": {"destination": "*.lab"}}]
    grant_cards.build_revoke_preview(p, {"label": "Fleet", "grants": live}, out)
    assert out["changes"] == [{"label": "Stops", "after": "attach machines matching *.lab"}]
    assert out["title"] == "Stop letting Fleet attach machines without asking you"
    out = {}
    detach = {"app": APP, "kind": "host.detach"}
    gone = [{"scope": {"destination": "b@*", "clean": True}}]
    grant_cards.build_revoke_preview(detach, {"label": "Fleet", "grants": gone}, out)
    assert out["title"] == "Stop letting Fleet detach machines without asking you"
    assert (
        out["changes"][0]["after"]
        == "detach machines matching b@*, deleting their host-pods folder"
    )
    with pytest.raises(catalog.CardCatalogError) as none:
        grant_cards.build_revoke_preview(p, {"label": "Fleet", "grants": []}, {})
    assert none.value.code == "no_change"


# ── the routes ──


def _request(web_app: web.Application, method: str, path: str, **attrs: Any) -> web.Request:
    request = make_mocked_request(method, path, app=web_app)
    for name, value in attrs.items():
        request[name] = value
    return request


@pytest.mark.asyncio
async def test_a_grant_is_made_only_by_its_card(state) -> None:
    app = web.Application()
    app["state"] = state
    resp = await route.api_owner_action_grant(
        _request(app, "POST", route.GRANTS_PATH, user="owner")
    )
    assert (
        resp.status == 403
        and b"card_required" in resp.body
        and state.owner_action_grants.live() == []
    )


@pytest.mark.asyncio
async def test_an_app_cannot_list_or_revoke_grants(state) -> None:
    app = web.Application()
    app["state"] = state
    for handler, method, path in (
        (route.api_owner_action_grants, "GET", route.GRANTS_PATH),
        (route.api_owner_action_revoke, "POST", route.REVOKE_PATH),
    ):
        resp = await handler(_request(app, method, path, app=APP))
        assert resp.status == 403 and b"owner_only" in resp.body


def test_an_app_reads_only_its_own_grants(state) -> None:
    store = state.owner_action_grants
    store.add(APP, "host.attach", {"destination": "*.lab"}, 30, None)
    store.add("other-app", "host.attach", {"destination": "*.lab"}, 30, None)
    rows = asyncio.run(AppOwnerActionsSDK(APP, http_app={"state": state}).grants())
    assert [r["kind"] for r in rows] == ["host.attach"] and "app" not in rows[0]
    assert asyncio.run(AppOwnerActionsSDK(APP).grants()) == []


# ── a host-only glob, a bracket class, a malformed record ──


def test_a_host_only_glob_matches_the_host_part_of_a_destination() -> None:
    """The account of ``user@host`` is never read as part of the machine's name."""
    detach = {"kind": "host.detach", "scope": {"destination": "lab*", "clean": True}}
    assert not grants.covers(
        detach, "host.detach", {"clean": True}, {"destination": "lab-ops@prod-db"}
    )
    assert grants.covers(detach, "host.detach", {"clean": True}, {"destination": "ops@lab-1"})
    attach = {"kind": "host.attach", "scope": {"destination": "box1"}}
    facts = {"destination": "me@box1", "hostname": "box1", "user": "me"}
    assert grants.covers(attach, "host.attach", {}, facts)


# ── where the grants are kept ──


def test_the_grants_live_in_a_directory_every_sandbox_hides() -> None:
    from kiro_crew import sandbox, security

    assert grants.STORE_NAME.startswith(grants.STORE_DIR + "/")
    assert grants.STORE_DIR in sandbox._CREW_HIDDEN_LEAVES
    assert grants.STORE_DIR in sandbox._CREW_PRECREATE_HIDDEN_DIR_LEAVES
    assert any(entry.endswith("/" + grants.STORE_DIR) for entry in security.sensitive_home_dirs())


def test_a_change_another_store_saved_is_read_on_the_next_use(tmp_path) -> None:
    path = tmp_path / grants.STORE_NAME
    gateway = grants.GrantStore(path, key_source=lambda: KEY)
    made = gateway.add(APP, "host.attach", {"destination": "*.lab"}, 30, None)
    assert [g["id"] for g in gateway.live()] == [made["id"]]
    assert grants.GrantStore(path, key_source=lambda: KEY).revoke_app(APP) == 1
    assert gateway.live() == []


# ── an uninstall ends the app's grants ──


@pytest.fixture
def real_home(tmp_path, monkeypatch):
    """A data home that admits a third-party install, its grants under a test key."""
    from kiro_crew.apps import execution

    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda _name: None)
    monkeypatch.setattr(
        grants, "shared_store", lambda: grants.GrantStore(home / grants.STORE_NAME, lambda: KEY)
    )
    return home


def _install(tmp_path: Any, name: str) -> None:
    from kiro_crew.apps.manager import install_app

    source = tmp_path / "source" / name
    source.mkdir(parents=True, exist_ok=True)
    manifest = {"name": name, "version": "1.0.0", "displayName": name, "description": "x"}
    (source / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert install_app(source).ok


def test_an_uninstall_drops_the_apps_grants_and_a_reinstall_starts_with_none(
    real_home, tmp_path
) -> None:
    from kiro_crew.apps.manager import uninstall_app

    _install(tmp_path, APP)
    gateway = grants.GrantStore(real_home / grants.STORE_NAME, key_source=lambda: KEY)
    gateway.add(APP, "host.attach", {"destination": "*.lab"}, 30, None)
    gateway.add("other-app", "host.attach", {"destination": "*.lab", "for_app": APP}, 30, None)
    kept = gateway.add("other-app", "host.attach", {"destination": "*.lab"}, 30, None)
    st = SimpleNamespace(owner_action_grants=gateway)
    req = SimpleNamespace(
        kind="host.attach", app=APP, args={}, facts={"destination": "b@x.lab", "hostname": "x.lab"}
    )
    assert asyncio.run(grants.grant_decider(st, req, None)).startswith("grant:")
    assert uninstall_app(APP).ok
    _install(tmp_path, APP)
    assert [g["id"] for g in gateway.live()] == [kept["id"]]
    assert asyncio.run(grants.grant_decider(st, req, None)) == ""


# ── the grant card ──


def test_the_grant_card_shows_the_whole_destination() -> None:
    destination = "a" * 140 + ".lab.example"
    p = {"app": APP, "kind": "host.attach", "scope": {"destination": destination}, "days": 7}
    out: dict[str, Any] = {}
    grant_cards.build_grant_preview(p, {"installed": True, "label": "Fleet", "grants": []}, out)
    row = next(c for c in out["changes"] if c["label"] == "Without asking")
    assert row["after"] == f"attach machines matching {destination}"


def test_an_app_without_a_routes_hook_still_sees_its_grants(tmp_path, monkeypatch) -> None:
    from kiro_crew.apps import owner_actions_sdk as sdk_mod

    store = grants.GrantStore(tmp_path / "grants.json")
    monkeypatch.setattr(grants, "shared_store", lambda: store)
    monkeypatch.setattr(store, "live", lambda: [{"id": "g1", "app": "a", "kind": "k"}])
    seen = asyncio.run(sdk_mod.AppOwnerActionsSDK("a", http_app=None).grants())
    assert [g["id"] for g in seen] == ["g1"]

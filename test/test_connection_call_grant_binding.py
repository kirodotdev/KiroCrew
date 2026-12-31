"""An app's approval of a Connection tool is bound to the grant the owner saw.

Pinned here: the owner approves only while Crew holds the Connection's grant, and the
page sends back the grant id it showed; a stale page, a missing id, a Connection that
is not connected or a sign-in that cannot be read stores nothing; a Connection that
is not connected never blocks approving another one's tools; the binding is written
after the approved set, so a failed write asks again; the ids stored are the ones
checked, even when the grant changes in between; the app row shows a tool as
approved only for the grant held now; and an uninstall keeps or removes the bindings
with the rest of the app's records.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.apps import connection_call_grants as grants
from kiro_crew.apps import execution, protected_app_state
from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    _read_installed,
    _write_installed,
    enable_app,
    get_app,
    install_app,
)

APP = "jira-board"
SLUG = "atlassian"
READ = f"{SLUG}/getJiraIssue"
NOTION = "notion/search"
GRANT_A = "a" * 32
GRANT_B = "b" * 32


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda _name: None)
    yield home


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The grant id Crew holds per Connection; ``None`` is not connected, an exception unreadable."""
    ids: dict[str, Any] = {SLUG: GRANT_A, "notion": None}

    def held_grant_id(slug: str) -> str | None:
        value = ids.get(slug)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(grants, "held_grant_id", held_grant_id)
    monkeypatch.setattr(grants, "_crew_sign_in_on", lambda: True)
    monkeypatch.setattr(grants, "_owner_block", lambda _slug: None)
    return ids


def _installed(tmp_path: Path) -> None:
    source = tmp_path / "source" / APP
    source.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Jira board",
        "description": "reads Jira",
        "permissions": {"connectionCalls": {SLUG: ["getJiraIssue"], "notion": ["search"]}},
    }
    (source / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    assert install_app(source).ok
    meta = _read_installed(APP)
    assert meta is not None
    meta.enabled = True
    _write_installed(APP, meta)


def _approve(entries: list[str], shown: dict[str, str] | None) -> Any:
    return enable_app(
        APP, grants_consent={"connectionCalls": entries}, connection_call_grants=shown
    )


def _stored() -> tuple[frozenset[str], dict[str, str]]:
    return grants.app_connection_calls(APP), grants.connection_call_bindings(APP)


def _row() -> dict[str, Any]:
    return dict(get_app(APP)["connectionCallsGrant"])


@pytest.mark.usefixtures("home", "held")
def test_an_approval_binds_each_tool_to_the_grant_the_page_showed(tmp_path: Path) -> None:
    _installed(tmp_path)
    assert _row() == {
        "approved": [],
        "staged": [READ, NOTION],
        "grants": {SLUG: GRANT_A, "notion": None},
        "refused": [],
        "unreadable": [],
    }
    assert _approve([READ], {SLUG: GRANT_A}).ok
    assert _stored() == ({READ}, {READ: GRANT_A})
    assert _row()["approved"] == [READ]


@pytest.mark.parametrize(
    ("entries", "shown", "code"),
    [
        ([NOTION], {"notion": GRANT_A}, "connection_not_connected"),
        ([READ], {SLUG: GRANT_B}, "connection_grant_changed"),
        ([READ], None, "connection_grant_changed"),
        ([READ], {}, "connection_grant_changed"),
    ],
    ids=["not-connected", "stale-page", "no-ids", "empty-ids"],
)
@pytest.mark.usefixtures("home", "held")
def test_a_refused_approval_stores_nothing(
    tmp_path: Path, entries: list[str], shown: dict[str, str] | None, code: str
) -> None:
    _installed(tmp_path)
    result = _approve(entries, shown)
    assert not result.ok and result.error_code == code
    assert _stored() == (frozenset(), {})


@pytest.mark.usefixtures("home")
def test_with_crew_sign_in_off_the_page_and_the_approval_say_to_turn_it_on(
    tmp_path: Path, held: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Connect cannot give Crew a sign-in while the preview is off: the step is turning it on.
    _installed(tmp_path)
    held[SLUG] = None
    monkeypatch.setattr(grants, "_crew_sign_in_on", lambda: False)
    row = _row()
    assert row["crewSignInOff"] is True and row["staged"] == [READ, NOTION]
    result = _approve([READ], {SLUG: GRANT_A})
    assert not result.ok and result.error_code == "connection_sign_in_off"
    assert result.error == (
        "MCP sign-in by Kiro Crew is off. "
        "Turn it on in Settings → Developer → Feature previews, then connect and approve these tools."
    )
    assert _stored() == (frozenset(), {})
    # A sign-in the vendor refused before the preview went off is not a Reconnect step now.
    monkeypatch.setattr(grants, "_grant_refused", lambda slug: slug == SLUG)
    row = _row()
    assert row["refused"] == [] and row["crewSignInOff"] is True
    monkeypatch.setattr(grants, "_crew_sign_in_on", lambda: True)
    assert _row()["refused"] == [SLUG]
    monkeypatch.setattr(grants, "_grant_refused", lambda slug: False)
    assert "crewSignInOff" not in _row()
    assert _approve([READ], {SLUG: GRANT_A}).error_code == "connection_not_connected"


@pytest.mark.usefixtures("home")
def test_a_sign_in_that_cannot_be_read_is_try_again(tmp_path: Path, held: dict[str, Any]) -> None:
    _installed(tmp_path)
    held[SLUG] = grants.HeldGrantUnreadable(SLUG)
    result = _approve([READ], {SLUG: GRANT_A})
    assert not result.ok and result.error_code == "connection_grant_unreadable"
    assert _stored() == (frozenset(), {})
    row = _row()
    assert row["unreadable"] == [SLUG] and SLUG not in row["grants"]


@pytest.mark.usefixtures("home", "held")
def test_a_connection_that_is_not_connected_does_not_block_another(tmp_path: Path) -> None:
    # The page sends only tools it can approve; Notion is not connected.
    _installed(tmp_path)
    assert _approve([READ], {SLUG: GRANT_A}).ok
    assert _stored() == ({READ}, {READ: GRANT_A})
    assert _row()["staged"] == [NOTION]


@pytest.mark.usefixtures("home", "held")
def test_a_binding_that_fails_to_land_saves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(tmp_path)
    before = protected_app_state.read_grants_text(APP)

    def fail(_name: str, _bindings: dict[str, str], **_kw: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(protected_app_state, "update_connection_grants", fail)
    result = _approve([READ], {SLUG: GRANT_A})
    assert not result.ok and result.error_code == "connection_calls_not_saved"
    # The whole approved set is put back, every family in it, not only this tool.
    assert protected_app_state.read_grants_text(APP) == before
    assert _stored() == (frozenset(), {})
    assert _row()["approved"] == [] and _row()["staged"] == [READ, NOTION]


@pytest.mark.usefixtures("home", "held")
def test_an_approval_drops_bindings_for_tools_no_longer_approved(tmp_path: Path) -> None:
    # A tool an update replaced left its row behind; the next approval writes only
    # rows for the approved set, so the record stays within the manifest's cap.
    _installed(tmp_path)
    protected_app_state.write_connection_grants_text(APP, json.dumps({"atlassian/gone": GRANT_A}))
    assert _approve([READ], {SLUG: GRANT_A}).ok
    assert _stored() == ({READ}, {READ: GRANT_A})


@pytest.mark.usefixtures("home")
def test_the_ids_stored_are_the_ids_checked(
    tmp_path: Path, held: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # B replaces A after the check and before the write: the approval stores A,
    # which is inert under B, never B.
    _installed(tmp_path)
    real = protected_app_state.update_connection_grants

    def replaced_meanwhile(name: str, bindings: dict[str, str], **kw: Any) -> None:
        held[SLUG] = GRANT_B
        real(name, bindings, **kw)

    monkeypatch.setattr(protected_app_state, "update_connection_grants", replaced_meanwhile)
    assert _approve([READ], {SLUG: GRANT_A}).ok
    assert _stored() == ({READ}, {READ: GRANT_A})
    assert _row()["approved"] == [] and READ in _row()["staged"]


@pytest.mark.usefixtures("home")
def test_a_tool_approved_under_an_old_grant_waits_and_can_be_approved_again(
    tmp_path: Path, held: dict[str, Any]
) -> None:
    _installed(tmp_path)
    assert _approve([READ], {SLUG: GRANT_A}).ok
    held[SLUG] = GRANT_B
    assert _row()["approved"] == [] and _row()["grants"][SLUG] == GRANT_B
    # Already in the set: approving again rebinds it to the grant shown now.
    assert _approve([READ], {SLUG: GRANT_B}).ok
    assert _stored() == ({READ}, {READ: GRANT_B})
    assert _row()["approved"] == [READ]
    held[SLUG] = None
    assert _row()["approved"] == [] and _row()["grants"][SLUG] is None


@pytest.mark.usefixtures("home")
def test_an_unreadable_binding_record_approves_nothing(tmp_path: Path) -> None:
    protected_app_state.write_connection_grants_text(APP, "[not an object]")
    assert grants.connection_call_bindings(APP) == {}
    with pytest.raises(ValueError):
        protected_app_state.update_connection_grants(APP, {READ: GRANT_A}, keep=[READ])


@pytest.mark.usefixtures("home")
def test_an_uninstall_snapshot_carries_the_bindings() -> None:
    protected_app_state.update_connection_grants(APP, {READ: GRANT_A}, keep=[READ])
    snapshot = protected_app_state.snapshot_app(APP)
    protected_app_state.forget_grants(APP)
    assert grants.connection_call_bindings(APP) == {}
    protected_app_state.restore_app(APP, snapshot)
    assert grants.connection_call_bindings(APP) == {READ: GRANT_A}


def test_the_held_id_is_none_only_when_crew_holds_no_grant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.connections import crew_oauth
    from kiro_crew.dashboard import connect_card_raise

    monkeypatch.setattr(crew_oauth, "custody_on", lambda _slug: True)
    monkeypatch.setattr(connect_card_raise, "grant_needs_auth", lambda _slug: False)
    monkeypatch.setattr(crew_oauth, "ensure_grant_id", lambda _slug: None)
    assert grants.held_grant_id(SLUG) is None
    monkeypatch.setattr(
        crew_oauth,
        "ensure_grant_id",
        lambda _slug: (crew_oauth.Tokens("a", None, None, "", grant=GRANT_A), "r1"),
    )
    assert grants.held_grant_id(SLUG) == GRANT_A

    def unreadable(_slug: str) -> Any:
        raise crew_oauth.CrewOAuthError("grant_unreadable")

    monkeypatch.setattr(crew_oauth, "ensure_grant_id", unreadable)
    with pytest.raises(grants.HeldGrantUnreadable):
        grants.held_grant_id(SLUG)
    monkeypatch.setattr(crew_oauth, "custody_on", lambda _slug: False)
    assert grants.held_grant_id(SLUG) is None
    assert grants.held_grant_id("not-a-connection") is None


def test_a_grant_a_call_found_dead_reads_as_not_connected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Held but refused by the vendor: the page offers Connect, and no approval binds it.
    from kiro_crew.connections import crew_oauth
    from kiro_crew.dashboard import connect_card_raise

    monkeypatch.setattr(crew_oauth, "custody_on", lambda _slug: True)
    monkeypatch.setattr(
        crew_oauth,
        "ensure_grant_id",
        lambda _slug: (crew_oauth.Tokens("a", None, None, "", grant=GRANT_A), "r1"),
    )
    monkeypatch.setattr(connect_card_raise, "grant_needs_auth", lambda _slug: True)
    assert grants.held_grant_id(SLUG) is None


@pytest.mark.usefixtures("home", "held")
def test_the_row_tells_a_refused_sign_in_from_one_that_was_never_made(
    tmp_path: Path, held: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import connect_card_raise

    _installed(tmp_path)
    held[SLUG] = None
    monkeypatch.setattr(connect_card_raise, "grant_needs_auth", lambda slug: slug == SLUG)
    row = _row()
    assert row["grants"] == {SLUG: None, "notion": None}
    assert row["refused"] == [SLUG] and row["staged"] == [READ, NOTION]


@pytest.mark.usefixtures("home")
def test_the_owner_approves_some_tools_now_and_another_later(
    tmp_path: Path, held: dict[str, Any]
) -> None:
    held["notion"] = GRANT_B
    _installed(tmp_path)
    assert _approve([NOTION], {"notion": GRANT_B}).ok
    assert _stored() == ({NOTION}, {NOTION: GRANT_B})
    assert (_row()["approved"], _row()["staged"]) == ([NOTION], [READ])
    # The later approval keeps the first one and its sign-in.
    assert _approve([READ], {SLUG: GRANT_A}).ok
    assert _stored() == ({READ, NOTION}, {READ: GRANT_A, NOTION: GRANT_B})
    assert _row()["staged"] == []


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("connection_not_connected", 409),
        ("connection_sign_in_off", 409),
        ("connection_grant_changed", 409),
        ("connection_grant_unreadable", 503),
        ("grants_manifest_unreadable", 400),
    ],
)
@pytest.mark.asyncio
async def test_the_enable_route_answers_each_refusal_with_its_status(
    monkeypatch: pytest.MonkeyPatch, code: str, status: int
) -> None:
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.apps import routes as routes_facade
    from kiro_crew.apps.manager_records import AppResult

    async def passes(_request: Any, _operation: str) -> None:
        return None

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared.require_owner_dashboard_request", passes
    )
    monkeypatch.setattr(
        "kiro_crew.apps.connection_call_routes.connection_call_consent_refusal",
        lambda _req, _consent: None,
    )
    monkeypatch.setattr(routes_facade, "get_app", lambda _n: {"name": APP, "manifest": {}})
    seen: list[dict[str, Any]] = []

    def enable(_name: str, **kwargs: Any) -> AppResult:
        seen.append(kwargs)
        return AppResult(ok=False, name=APP, error="refused", error_code=code)

    monkeypatch.setattr(routes_facade, "enable_app", enable)
    app = web.Application()
    req = make_mocked_request("POST", f"/api/apps/{APP}/enable", app=app, match_info={"name": APP})
    body = {"grantsConsent": {"connectionCalls": [READ]}, "connectionCallGrants": {SLUG: GRANT_A}}

    async def read_json() -> Any:
        return body

    req.json = read_json  # type: ignore[method-assign]
    monkeypatch.setattr(type(req), "can_read_body", property(lambda _self: True))
    resp = await routes_facade.handle_enable_app(req)
    assert resp.status == status
    assert seen[0]["connection_call_grants"] == {SLUG: GRANT_A}

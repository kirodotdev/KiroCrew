"""A change card's app install approves no permission its card did not list.

The card sends the ``permissions`` it listed as ``shownGrants``. The writer that
registers the app refuses a manifest that asks for more before anything is
registered, and the route answers the card's ``409 changed_since_preview``. Of the
grants it approves, it keeps those the card showed; an uninstall's Undo also sends
the grants the app held, so one that waited for the owner waits again. The App Store
sends none, and its install of the same manifest goes through as before.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from apps_registry_helpers import (  # noqa: F401 -- the registry suites' autouse pins
    _catalog_absent,
    _explicit_registry_execution_admission,
    _identity_harness,
    _install_script_runs_on_this_host,
    unsandboxed_spawn,
)
from apps_routes_coverage_helpers import APP, _install, _make_app, _setup_env

import kiro_crew.apps.routes as routes_mod
from kiro_crew.apps import card_install_grants, manager, registry
from kiro_crew.apps.manifest_sections import Permissions

#: What the registry row discloses, and so what the card lists.
LISTED = {"api": ["/api/notes"]}
#: The fetched manifest asks for an event the row did not disclose.
FETCHED = {"api": ["/api/notes"], "events": ["probe:thing"]}
#: An origin a manifest's ``ui`` asks to frame, which no card lists.
FRAMED = "https://frames.example.com"


def _card(permissions: dict[str, Any]) -> dict[str, Any]:
    """The ``shownGrants`` of a card that listed *permissions*."""
    return {"permissions": json.loads(json.dumps(permissions))}


def _manifest(permissions: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Card App",
        "description": "Installed from a card",
        "author": "tester",
        "permissions": permissions,
        **extra,
    }


async def _install_through_the_pipeline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    managed: bool,
    fetched: dict[str, Any] | None = None,
    **kwargs: Any,
) -> tuple[dict[str, Any], Path]:
    _setup_env(tmp_path, monkeypatch)
    checkout = tmp_path / "checkout"
    _identity_harness(monkeypatch, checkout, cloned_manifest=fetched or _manifest(FETCHED))
    row: dict[str, Any] = {"name": APP, "repo": "https://example.com/demo.git", "branch": "main"}
    if not managed:
        row["resources"] = "app"
    monkeypatch.setattr(registry, "get_registry_app", lambda name: row)
    return await registry.install_from_registry(APP, **kwargs), checkout


@pytest.mark.asyncio
@pytest.mark.parametrize("managed", [True, False], ids=["directory_install", "registration"])
async def test_a_card_install_of_a_manifest_asking_for_more_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, managed: bool
) -> None:
    result, checkout = await _install_through_the_pipeline(
        tmp_path, monkeypatch, managed, shown_grants=_card(LISTED)
    )

    assert result["ok"] is False
    assert result["code"] == card_install_grants.CODE
    assert "events" in result["error"]
    assert manager.get_app(APP) is None
    assert not checkout.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("managed", [True, False], ids=["directory_install", "registration"])
async def test_the_store_install_of_the_same_manifest_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, managed: bool
) -> None:
    result, _ = await _install_through_the_pipeline(tmp_path, monkeypatch, managed)

    assert result["ok"], result
    installed = manager.get_app(APP)
    assert installed is not None
    # As before: the App Store's trust prompt listed the fetched manifest's events.
    assert installed["approvedGrants"]["events"] == ["probe:thing"]


@pytest.mark.asyncio
@pytest.mark.parametrize("managed", [True, False], ids=["directory_install", "registration"])
async def test_a_card_install_of_what_it_listed_goes_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, managed: bool
) -> None:
    result, _ = await _install_through_the_pipeline(
        tmp_path, monkeypatch, managed, shown_grants=_card(FETCHED)
    )

    assert result["ok"], result
    installed = manager.get_app(APP)
    assert installed is not None
    assert installed["approvedGrants"]["events"] == ["probe:thing"]


@pytest.mark.asyncio
@pytest.mark.parametrize("managed", [True, False], ids=["directory_install", "registration"])
@pytest.mark.parametrize("shown", [None, _card(FETCHED)], ids=["store", "card"])
async def test_a_grant_no_card_lists_waits_for_the_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, managed: bool, shown: Any
) -> None:
    """``ui.frameSources`` is outside the card's ``permissions``: only the store approves it."""
    fetched = _manifest(FETCHED, ui={"frameSources": [FRAMED]})
    result, _ = await _install_through_the_pipeline(
        tmp_path, monkeypatch, managed, fetched, shown_grants=shown
    )

    assert result["ok"], result
    approved = manager.get_app(APP)["approvedGrants"]
    assert approved.get("frameSources", []) == ([] if shown else [FRAMED])
    assert approved["events"] == ["probe:thing"]


def test_the_manifest_the_install_reads_is_the_one_compared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``install_app`` compares what it reads itself, not a copy read before it ran."""
    _setup_env(tmp_path, monkeypatch)
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.json").write_text(json.dumps(_manifest(FETCHED)), encoding="utf-8")

    refused = manager.install_app(str(source), shown_grants=_card(LISTED))

    assert (refused.ok, refused.error_code) == (False, card_install_grants.CODE)
    assert manager.get_app(APP) is None
    assert manager.install_app(str(source), shown_grants=_card(FETCHED)).ok


@pytest.mark.parametrize(
    ("shown", "fetched", "refused"),
    [
        pytest.param({}, {}, False, id="nothing-asked"),
        pytest.param(FETCHED, LISTED, False, id="less-than-listed"),
        pytest.param(LISTED, FETCHED, True, id="an-added-event"),
        pytest.param({"events": "probe:thing"}, {"events": ["probe:thing"]}, True, id="bad-list"),
        pytest.param({}, {"sessionApproval": True}, True, id="session-control"),
        pytest.param({"memory": "app-scoped"}, {"memory": "shared"}, True, id="wider-memory"),
    ],
)
def test_the_refusal_names_what_the_card_did_not_list(
    shown: dict[str, Any], fetched: dict[str, Any], refused: bool
) -> None:
    asked = Permissions.from_dict(fetched, APP)
    answer = card_install_grants.refusal(APP, {"permissions": shown}, asked)
    assert (answer is not None) is refused
    assert card_install_grants.refusal(APP, None, asked) is None


@pytest.mark.parametrize(
    ("body", "shown"),
    [
        pytest.param({"name": APP}, None, id="store"),
        pytest.param({"name": APP, "shownGrants": _card(LISTED)}, _card(LISTED), id="card"),
        pytest.param({"name": APP, "shownGrants": ["api"]}, {}, id="not-an-object"),
    ],
)
def test_the_route_reads_what_the_card_listed(body: dict[str, Any], shown: Any) -> None:
    assert card_install_grants.shown_grants(body) == shown


async def _post(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
        response = await client.post("/api/apps/registry/install", json=body)
        return response.status, await response.json()


@pytest.mark.asyncio
async def test_the_route_answers_the_cards_stale_preview_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    passed: list[Any] = []

    async def _install_from_registry(name: str, **kwargs: Any) -> dict[str, Any]:
        passed.append(kwargs.get("shown_grants"))
        return {
            "ok": False,
            "name": name,
            "error": "it asks for events",
            "code": "changed_since_preview",
        }

    monkeypatch.setattr(routes_mod, "install_from_registry", _install_from_registry)

    status, answer = await _post({"name": APP, "shownGrants": _card(LISTED)})

    assert (status, answer["code"]) == (409, "changed_since_preview")
    assert answer["error"] == "the app changed since the card listed it"
    assert passed == [_card(LISTED)]


@pytest.mark.asyncio
async def test_a_card_install_over_an_app_installed_since_updates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    calls: list[str] = []

    async def _install_from_registry(name: str, **kwargs: Any) -> dict[str, Any]:
        calls.append(name)
        return {"ok": True, "name": name}

    monkeypatch.setattr(routes_mod, "install_from_registry", _install_from_registry)

    status, answer = await _post({"name": APP, "shownGrants": _card(LISTED)})

    assert (status, answer["code"]) == (409, "changed_since_preview")
    assert calls == []


def test_an_uninstall_undo_reinstalls_what_the_app_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An entry that waited for the owner when the app was uninstalled waits again."""
    from kiro_crew.apps.manager_records import _write_approved_grants
    from kiro_crew.dashboard import app_card_readers

    _setup_env(tmp_path, monkeypatch)
    declared = {**FETCHED, "unattended": True, "memory": "app-scoped"}
    _install(tmp_path, permissions=declared)
    # An update added the event, and the owner has not approved it yet.
    _write_approved_grants(APP, {"api": ["/api/notes"], "events": []})
    shown = app_card_readers.installed_grants(APP, manager.get_app(APP)["approvedGrants"])
    source = tmp_path / "source" / APP
    assert manager.uninstall_app(APP).ok

    more = {**declared, "events": ["probe:thing", "probe:other"]}
    asked = Permissions.from_dict(more, APP)
    assert card_install_grants.refusal(APP, shown, asked) is not None
    assert manager.install_app(str(source), shown_grants=shown).ok
    approved = manager.get_app(APP)["approvedGrants"]
    assert (approved["api"], approved["events"]) == (["/api/notes"], [])
    assert app_card_readers.installed_grants("not-installed", {}) == {}


def test_an_entry_the_manifest_parse_drops_counts_on_neither_side() -> None:
    """The installed manifest's permissions come back parsed; the fetched one is raw."""
    from kiro_crew.apps.update_consent import _BOOL_FIELDS, _LIST_FIELDS

    raw: dict[str, Any] = {key: [f"{key}-entry"] for key in _LIST_FIELDS}
    raw.update({key: True for key in _BOOL_FIELDS}, memory="shared", events=["probe:thing"])
    installed = json.loads(json.dumps(Permissions.from_dict(raw, APP).to_dict()))
    asked = Permissions.from_dict(raw, APP)

    assert card_install_grants.refusal(APP, {"permissions": installed}, asked) is None
    staged = {"events": ["probe:thing"], "api": ["api-entry"]}
    kept = card_install_grants.within_shown(APP, {"permissions": installed}, staged)
    assert kept == {"events": ["probe:thing"], "api": [e for e in staged["api"] if e in asked.api]}


def test_a_malformed_approved_list_approves_only_its_strings() -> None:
    shown = {"permissions": FETCHED, "approved": {"events": [{"not": "a string"}, "probe:thing"]}}
    staged = {"api": ["/api/notes"], "events": ["probe:thing"]}

    assert card_install_grants.within_shown(APP, shown, staged) == {
        "api": [],
        "events": ["probe:thing"],
    }

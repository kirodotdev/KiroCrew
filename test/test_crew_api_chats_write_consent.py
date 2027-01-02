"""``chats:write`` stays the owner's choice: given only where they ticked it, kept across
updates, and never asked again after they left it unticked (``crew_api_grant``)."""

from __future__ import annotations

import pytest
from app_manager_helpers import app_home_fixture  # noqa: F401 - fixture
from app_manager_helpers import _make_app_source

from kiro_crew.apps import crew_api_grant, protected_app_declines, protected_app_state
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.permissions import format_permissions_summary

WRITE = "chats:write"
BASE = ["responses:write", "bots:chat"]


@pytest.fixture(autouse=True)
def _a_gateway_on_app_home(_floor_monkeypatch, app_home):
    from kiro_crew import member_records

    _floor_monkeypatch.delenv(member_records._IN_SANDBOX_MARKER, raising=False)
    _floor_monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: app_home)


def _source(tmp_path, version: str, *scopes: str):
    return _make_app_source(
        tmp_path / version,
        name="crew-app",
        version=version,
        permissions={"crewApi": list(scopes)},
    )


def _row() -> dict:
    from kiro_crew.apps.manager import get_app_manifest

    return crew_api_grant.crew_api_grant_row("crew-app", get_app_manifest("crew-app"))[
        "crewApiGrant"
    ]


def _install(tmp_path, scopes, consent, declined=()) -> None:
    from kiro_crew.apps.manager import install_app

    source = _source(tmp_path, "1.0.0", *scopes)
    assert install_app(source, crew_api_consent=consent, crew_api_declined=declined).ok


def _update(tmp_path, version, scopes) -> None:
    from kiro_crew.apps.manager import update_app

    assert update_app(_source(tmp_path, version, *scopes)).ok


# ── what an install card sends ──────────────────────────────────────────────


def test_a_card_with_no_boxes_gives_no_ticked_only_scope() -> None:
    # A dashboard from before the box lists every declared scope in ``crewApi``.
    old = {"crewApi": [*BASE, WRITE]}
    assert crew_api_grant.install_card_decisions(old) == {
        "crew_api_consent": BASE,
        "crew_api_declined": [],
    }


def test_a_card_gives_a_ticked_box_and_declines_an_unticked_one() -> None:
    ticked = {"crewApi": [*BASE, WRITE], "crewApiBoxes": [WRITE]}
    assert crew_api_grant.install_card_consent(ticked) == [*BASE, WRITE]
    assert crew_api_grant.install_card_declined(ticked) == []
    unticked = {"crewApi": BASE, "crewApiBoxes": [WRITE]}
    assert crew_api_grant.install_card_consent(unticked) == BASE
    assert crew_api_grant.install_card_declined(unticked) == [WRITE]


def test_a_card_whose_only_box_is_unticked_declines_it() -> None:
    sent = {"crewApi": [], "crewApiBoxes": [WRITE]}
    assert crew_api_grant.install_card_consent(sent) == []
    assert crew_api_grant.install_card_declined(sent) == [WRITE]


def test_a_box_names_only_a_ticked_only_scope() -> None:
    sent = {"crewApi": [], "crewApiBoxes": ["bots:chat", 3]}
    assert crew_api_grant.install_card_declined(sent) == []


# ── what an install gives ───────────────────────────────────────────────────


def test_declined_on_card_names_only_a_declared_declined_scope() -> None:
    perms = {"crewApi": [*BASE, WRITE]}
    assert crew_api_grant.declined_on_card(perms, [WRITE]) == [WRITE]
    # No box was shown (a CLI install, a card that listed scopes with no box): it waits.
    assert crew_api_grant.declined_on_card(perms, []) == []
    assert crew_api_grant.declined_on_card({"crewApi": BASE}, [WRITE]) == []


def test_left_unticked_on_the_card_is_not_given_and_not_asked_again(tmp_path) -> None:
    _install(tmp_path, [*BASE, WRITE], BASE, [WRITE])
    assert _row() == {"approved": BASE, "staged": [], "declined": [WRITE]}


def test_a_card_that_showed_no_box_leaves_it_waiting(tmp_path) -> None:
    _install(tmp_path, [*BASE, WRITE], BASE)
    assert _row() == {"approved": BASE, "staged": [WRITE]}


def test_without_bots_chat_it_is_neither_asked_nor_given(tmp_path) -> None:
    _install(tmp_path, ["responses:write", WRITE], ["responses:write", WRITE])
    assert _row() == {"approved": ["responses:write"], "staged": []}
    manifest = AppManifest.from_dict(
        {
            "name": "crew-app",
            "version": "1.0.0",
            "permissions": {"crewApi": ["responses:write", WRITE]},
        }
    )
    assert "Optional:" not in format_permissions_summary(manifest)


def test_ticked_on_the_card_is_given(tmp_path) -> None:
    _install(tmp_path, [*BASE, WRITE], [*BASE, WRITE])
    assert _row() == {"approved": [*BASE, WRITE], "staged": []}


def test_an_install_with_no_card_leaves_it_waiting(tmp_path) -> None:
    _install(tmp_path, [*BASE, WRITE], [])
    assert _row() == {"approved": BASE, "staged": [WRITE]}


def test_an_uninstall_forgets_the_choice(tmp_path) -> None:
    from kiro_crew.apps.manager import uninstall_app

    _install(tmp_path, [*BASE, WRITE], BASE, [WRITE])
    assert protected_app_declines.read_declined("crew-app") == {WRITE}
    assert uninstall_app("crew-app").ok
    assert protected_app_declines.read_declined("crew-app") == frozenset()


def test_a_failed_uninstall_puts_the_choice_back(tmp_path) -> None:
    _install(tmp_path, [*BASE, WRITE], BASE, [WRITE])
    snapshot = protected_app_state.snapshot_app("crew-app")
    protected_app_state.forget_grants("crew-app")
    assert protected_app_declines.read_declined("crew-app") == frozenset()
    protected_app_state.restore_app("crew-app", snapshot)
    assert protected_app_declines.read_declined("crew-app") == {WRITE}


def test_the_install_syncs_the_choice_before_its_record(tmp_path, monkeypatch) -> None:
    from kiro_crew.apps import tree_sync

    synced: list = []
    real = tree_sync.sync_record
    monkeypatch.setattr(tree_sync, "sync_record", lambda path: (synced.append(path), real(path)))
    _install(tmp_path, [*BASE, WRITE], BASE, [WRITE])
    assert protected_app_declines.declined_path("crew-app") in synced


def test_a_fresh_registration_records_the_choice(tmp_path) -> None:
    import json

    from kiro_crew.apps.manager import register_external_app

    manifest = json.loads(
        (_source(tmp_path, "1.0.0", *BASE, WRITE) / "app.json").read_text(encoding="utf-8")
    )

    def register(version: str, **consent) -> None:
        manifest["version"] = version
        assert register_external_app(
            "crew-app", version, "Crew App", manifest_data=manifest, **consent
        ).ok

    register("1.0.0", crew_api_consent=BASE, crew_api_declined=[WRITE])
    assert _row() == {"approved": BASE, "staged": [], "declined": [WRITE]}
    # A re-registration is no new decision: the choice stays.
    register("1.1.0")
    assert _row() == {"approved": BASE, "staged": [], "declined": [WRITE]}


# ── what an approval changes ────────────────────────────────────────────────


def test_giving_it_later_ends_the_refusal(tmp_path) -> None:
    from kiro_crew.apps.manager import enable_app

    _install(tmp_path, [*BASE, WRITE], BASE, [WRITE])
    assert enable_app("crew-app", grants_consent={"crewApi": [WRITE]}).ok
    assert protected_app_declines.read_declined("crew-app") == frozenset()
    # A version that drops it, then one that asks again: a new ask, not a refusal.
    _update(tmp_path, "1.1.0", BASE)
    _update(tmp_path, "1.2.0", [*BASE, WRITE])
    assert _row() == {"approved": BASE, "staged": [WRITE]}


# ── what an update keeps ────────────────────────────────────────────────────


def test_an_update_keeps_a_scope_never_ticked_not_given(tmp_path) -> None:
    _install(tmp_path, [*BASE, WRITE], BASE, [WRITE])
    _update(tmp_path, "1.1.0", [*BASE, WRITE])
    assert _row() == {"approved": BASE, "staged": [], "declined": [WRITE]}


def test_a_declined_scope_does_not_hold_back_an_automatic_update(tmp_path) -> None:
    from kiro_crew.apps.manager import update_app
    from kiro_crew.apps.update_consent import refusing_permission_widening

    _install(tmp_path, [*BASE, WRITE], BASE, [WRITE])
    with refusing_permission_widening():
        result = update_app(_source(tmp_path, "1.1.0", *BASE, WRITE))
    assert result.ok, result.error
    assert _row() == {"approved": BASE, "staged": [], "declined": [WRITE]}


def test_an_update_keeps_a_ticked_scope(tmp_path) -> None:
    _install(tmp_path, [*BASE, WRITE], [*BASE, WRITE])
    _update(tmp_path, "1.1.0", [*BASE, WRITE])
    assert _row() == {"approved": [*BASE, WRITE], "staged": []}


def test_a_scope_a_new_version_asks_for_is_not_given_and_waits(tmp_path) -> None:
    _install(tmp_path, BASE, BASE)
    _update(tmp_path, "1.1.0", [*BASE, WRITE])
    assert _row() == {"approved": BASE, "staged": [WRITE]}


# ── what the terminal says ──────────────────────────────────────────────────


def test_the_terminal_summary_lists_it_as_optional() -> None:
    # The summary is also shown for an installed app whose owner may have given it
    # since, so it never says "Not given".
    manifest = AppManifest.from_dict(
        {"name": "crew-app", "version": "1.0.0", "permissions": {"crewApi": [*BASE, WRITE]}}
    )
    text = format_permissions_summary(manifest)
    assert "Not given:" not in text
    granted, _, rest = text.partition("Optional:")
    assert WRITE not in granted
    assert "responses:write" in granted
    assert WRITE in rest


def test_a_terminal_install_that_succeeds_names_it_as_not_given(tmp_path, capsys) -> None:
    from kiro_crew import cli_commands_app

    source = _source(tmp_path, "1.0.0", *BASE, WRITE)
    cli_commands_app._print_not_given(cli_commands_app._source_manifest(str(source)))
    out = capsys.readouterr().out
    assert "Not given:" in out and WRITE in out
    cli_commands_app._print_not_given(cli_commands_app._source_manifest(str(tmp_path / "gone")))
    assert capsys.readouterr().out == ""

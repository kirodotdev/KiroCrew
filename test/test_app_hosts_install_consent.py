"""``permissions.hosts`` on a fresh install: approved only where the install's card showed it.

What is pinned: a grant that spends the owner's money comes from what the owner saw. A
fresh install, on every path (the store card, a folder, a registry entry, the CLI, a
self-managed registration), approves ``hosts`` only when the request carries the
consent the card showed (``hosts_grant.card_hosts_consent``) and it is exactly what the
installed manifest declares (``hosts_grant.approved_on_install``); otherwise the app
installs with ``hosts`` held and the owner approves it on the app's page (the enable
route's ``grantsConsent``). The install paths are read from the source, so a new one
cannot approve ``hosts`` without the card.
"""

from __future__ import annotations

import ast
import functools
import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.apps import hosts_grant, manager_records

_APP = "host-app"
_SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"


@pytest.fixture
def real_home(tmp_path, monkeypatch):
    """A data home that admits a third-party install."""
    from kiro_crew.apps import execution

    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda _name: None)
    return home


def _source(tmp_path: Path, permissions: dict[str, Any]) -> Path:
    source = tmp_path / "source" / _APP
    source.mkdir(parents=True)
    manifest = {
        "name": _APP,
        "version": "1.0.0",
        "displayName": _APP,
        "description": "synthetic",
        "permissions": permissions,
    }
    (source / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    return source


def _approved() -> bool:
    return hosts_grant.HOSTS.approved(_APP)


def _staged() -> bool:
    from kiro_crew.apps.manager import get_app

    return bool(get_app(_APP)["hostsGrant"]["staged"])


def test_an_install_no_card_preceded_holds_hosts(real_home, tmp_path) -> None:
    """A folder, the CLI, a marketplace listing: no card, so nothing to approve from."""
    from kiro_crew.apps.manager import install_app

    assert install_app(_source(tmp_path, {"hosts": True})).ok
    assert not _approved() and _staged()


def test_a_card_that_showed_hosts_approves_them(real_home, tmp_path) -> None:
    from kiro_crew.apps.manager import install_app

    shown = hosts_grant.card_hosts_consent({"hosts": True}, {"hosts": ["ownLaunches"]})
    assert install_app(_source(tmp_path, {"hosts": True}), hosts_consent=shown).ok
    assert _approved() and not _staged()


def test_a_manifest_that_gains_hosts_after_the_card_installs_with_hosts_held(
    real_home, tmp_path
) -> None:
    from kiro_crew.apps.manager import install_app

    # The card was rendered from a row without hosts; the click sends hosts anyway.
    shown = hosts_grant.card_hosts_consent({}, {"hosts": ["ownLaunches"]})
    assert shown == []
    assert install_app(_source(tmp_path, {"hosts": True}), hosts_consent=shown).ok
    assert not _approved() and _staged()


@pytest.mark.parametrize(
    "shown",
    [["ownLaunches", "everyLaunch"], ["everyLaunch"], [], "ownLaunches", None],
    ids=["more-than-declared", "another-entry", "none", "not-a-list", "absent"],
)
def test_a_card_that_showed_other_hosts_than_the_manifest_holds_them(
    real_home, tmp_path, shown: Any
) -> None:
    from kiro_crew.apps.manager import install_app

    assert install_app(_source(tmp_path, {"hosts": True}), hosts_consent=shown or ()).ok
    assert not _approved() and _staged()


def test_held_hosts_are_approved_on_the_apps_page(real_home, tmp_path) -> None:
    from kiro_crew.apps.manager import enable_app, install_app

    assert install_app(_source(tmp_path, {"hosts": True})).ok
    assert not _approved()
    assert enable_app(_APP, grants_consent={"api": [], "events": [], "hosts": ["ownLaunches"]}).ok
    assert _approved() and not _staged()


def test_the_registry_row_decides_what_the_card_showed() -> None:
    _card_hosts = hosts_grant.row_hosts_consent

    sent = {"hosts": ["ownLaunches"]}
    assert _card_hosts({"manifest": {"permissions": {"hosts": True}}}, sent) == ["ownLaunches"]
    assert _card_hosts({"manifest": {"permissions": {}}}, sent) == []
    assert _card_hosts({}, sent) == []
    assert _card_hosts({"manifest": {"permissions": {"hosts": True}}}, {}) == []


def test_an_index_row_reads_the_manifest_its_listing_showed(monkeypatch) -> None:
    from kiro_crew.apps.registry_pipeline import catalog

    cached = {"permissions": {"hosts": True}}
    monkeypatch.setattr(catalog, "_read_manifest_cache", lambda entry, ignore_ttl=False: cached)
    repo = "https://example.invalid/x.git"
    row = {"name": _APP, "repo": repo, "gitUrl": repo, "_registry": "mine"}
    sent = {"hosts": ["ownLaunches"]}
    assert hosts_grant.row_hosts_consent(row, sent) == ["ownLaunches"]
    assert hosts_grant.row_hosts_consent(row, {}) == []
    assert hosts_grant.row_hosts_consent({**row, "_catalog": True}, sent) == []


def test_a_first_set_from_the_manifest_alone_holds_hosts() -> None:
    """Every path that builds a first approved set from a manifest starts ``hosts`` empty."""
    from kiro_crew.apps.point_grants import grant_source

    permissions = grant_source({"name": _APP, "version": "1.0.0", "permissions": {"hosts": True}})
    declared = manager_records._declared_grant_entries(permissions)
    assert declared[hosts_grant.GRANT_FAMILY] == [hosts_grant.GRANT_ENTRY]
    assert manager_records._consented_grant_entries(permissions)["hosts"] == []
    assert hosts_grant.approved_on_install(declared, ["ownLaunches"]) == ["ownLaunches"]
    assert hosts_grant.approved_on_install({"hosts": []}, ["ownLaunches"]) == []


# ── the install paths, read from the source ──


#: The names the scans look for; a file that names none of them holds no call to read.
_WATCHED = (
    "hosts_consent",
    "approved_on_install",
    "install_app",
    "register_external_app",
    "_consented_grant_entries",
)


@functools.lru_cache(maxsize=1)
def _all_calls() -> tuple[tuple[str, ast.Call], ...]:
    found = []
    for path in sorted(_SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if not any(name in text for name in _WATCHED):
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call):
                found.append((path.relative_to(_SRC).as_posix(), node))
    return tuple(found)


def _calls() -> tuple[tuple[str, ast.Call], ...]:
    return _all_calls()


def _name(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def test_every_hosts_consent_comes_from_what_a_card_showed() -> None:
    """A call that hands ``hosts_consent`` on passes its own parameter or the card helper."""
    sites = []
    for where, call in _calls():
        for kw in call.keywords:
            if kw.arg != "hosts_consent":
                continue
            value = kw.value
            ok = (isinstance(value, ast.Name) and value.id == "hosts_consent") or (
                isinstance(value, ast.Call)
                and _name(value.func) in {"row_hosts_consent", "card_hosts_consent"}
            )
            sites.append((where, ok))
    assert sites, "no install path passes a card's hosts consent"
    assert [s for s in sites if not s[1]] == []


def test_every_approval_of_hosts_on_install_reads_the_cards_consent() -> None:
    sites = [
        (where, call)
        for where, call in _calls()
        if _name(call.func) == "approved_on_install" and where != "apps/hosts_grant.py"
    ]
    assert {where for where, _ in sites} >= {"apps/manager_install.py", "apps/manager_external.py"}
    for where, call in sites:
        assert len(call.args) == 2, where
        assert isinstance(call.args[1], ast.Name) and call.args[1].id == "hosts_consent", where


def test_every_install_entry_point_holds_hosts_unless_a_card_showed_them() -> None:
    """Each caller of an install entry point either names no hosts consent (so ``hosts`` is
    held) or one a card showed; an entry point that builds its first set itself does it
    through ``_consented_grant_entries``, which holds ``hosts``."""
    entry_points = {"install_app", "register_external_app"}
    callers = [
        (where, call)
        for where, call in _calls()
        if _name(call.func) in entry_points
        and not (
            isinstance(call.func, ast.Attribute)
            and _name(call.func.value) == "app_lifecycle_client"
        )
    ]
    assert callers
    for where, call in callers:
        for kw in call.keywords:
            if kw.arg == "hosts_consent":
                assert isinstance(kw.value, ast.Call), where
                assert _name(kw.value.func) in {"row_hosts_consent", "card_hosts_consent"}, where
    first_sets = {
        where for where, call in _calls() if _name(call.func) == "_consented_grant_entries"
    }
    assert {"apps/manager_install.py", "apps/manager_external.py"} <= first_sets

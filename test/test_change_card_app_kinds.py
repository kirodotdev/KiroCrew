"""The app cards: an agent proposes an install, update, uninstall, on or off; the press does it.

The catalog half (params, preview, plan, Undo) is pure. The end-to-end half runs the
REAL card routes and the REAL card hook over stand-in App Store routes that record
what each step sent, with the registry row and the installed record read through the
same seams the reader uses (``registry.get_registry_app``, ``manager.get_app``).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from guide_route_helpers import in_dashboard_turn

from kiro_crew import change_card_catalog as catalog
from kiro_crew.apps import execution, manager, registry
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.dashboard.handlers import undo_identity_guard as undo_guard
from kiro_crew.dashboard.state import _ChatSlot

APP = "notes-pad"
SLOT = "chat-1"
SK = f"dashboard:{SLOT}"
NOTE = f"notes_pad_note@{'a' * 64}"
LIST = f"notes_pad_list@{'b' * 64}"
NOTE_CHANGED = f"notes_pad_note@{'c' * 64}"
#: The row's clone target, which the trust route resolves as the grant's repository.
REPO = "https://example.invalid/notes-pad.git"


def _row(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "name": APP,
        "_registry": "official",
        "version": "1.2.0",
        "gitUrl": REPO,
        "manifest": {
            "permissions": {"api": ["/api/notes"], "unattended": True},
            "agentTools": {
                "tools": [
                    {"name": "notes_pad_note", "description": "Post one note.", "entry": NOTE},
                    {"name": "notes_pad_list", "description": "List the notes.", "entry": LIST},
                ]
            },
        },
    }
    row.update(over)
    return row


def _snap(**over: Any) -> dict[str, Any]:
    from kiro_crew.dashboard.app_card_readers import _row_view

    base: dict[str, Any] = {
        "installed": False,
        "row": _row_view(_row()),
        "trust_needed": False,
        "trust_mismatch": False,
    }
    base.update(over)
    return base


def _preview(kind: str, params: dict[str, Any], snap: dict[str, Any]) -> dict[str, Any]:
    p = catalog.validate_params(kind, params)
    return catalog.build_preview(kind, p, snap, {})


# ── catalog ──


def test_the_install_card_lists_every_agent_tool_and_grant():
    preview = _preview("app.install", {"name": APP}, _snap())
    tools = [
        (c["label"], c["after"]) for c in preview["changes"] if c.get("field") == "app_agent_tool"
    ]
    assert tools == [("notes_pad_note", "Post one note."), ("notes_pad_list", "List the notes.")]
    # An install approves both, as the App Store's install does.
    grants = {
        c["label"]: c["after"] for c in preview["changes"] if c.get("field") == "app_grant_install"
    }
    assert grants == {"api": "/api/notes", "unattended": "yes"}
    assert [c for c in preview["changes"] if c.get("field") == "app_grant"] == []
    assert preview["risk"] == "code_exec"
    install, enable = preview["apply"]
    # The install sends back what the card listed, so a manifest asking for more is refused.
    assert (install["method"], install["path"], install["body"]) == (
        "POST",
        "/api/apps/registry/install",
        {"name": APP, "shownGrants": {"permissions": {"api": ["/api/notes"], "unattended": True}}},
    )
    # The press approves the agent tools the card listed, and nothing else.
    assert enable["path"] == f"/api/apps/{APP}/enable"
    assert enable["body"] == {"grantsConsent": {"agentTools": [NOTE, LIST]}}


def test_the_install_card_parts_the_grants_an_install_approves_from_the_app_pages():
    """A press installs, and an install approves what the manifest declares except the
    families only the owner approves on the app's page; the card says which is which."""
    from kiro_crew.dashboard.app_card_readers import _row_view

    manifest = {
        **_row()["manifest"],
        "permissions": {
            "api": ["/api/notes"],
            "events": ["notification"],
            "browser": ["view"],
            "connectionCalls": ["github.list_issues"],
        },
    }
    preview = _preview("app.install", {"name": APP}, _snap(row=_row_view(_row(manifest=manifest))))
    labels: dict[str, list[str]] = {}
    for c in preview["changes"]:
        labels.setdefault(c.get("field") or "", []).append(c["label"])
    assert labels["app_grant_install"] == ["api", "events"]
    assert labels["app_grant"] == ["browser", "connectionCalls"]


def test_an_install_card_lists_no_permission_the_manifest_asks_nothing_of():
    from kiro_crew.dashboard.app_card_readers import _row_view

    permissions = {
        "api": ["/api/notes"],
        "network": False,
        "memory": "",
        "cron": [],
        "chatLaunch": None,
        "mcpTools": [],
    }
    manifest = {**_row()["manifest"], "permissions": permissions}
    preview = _preview("app.install", {"name": APP}, _snap(row=_row_view(_row(manifest=manifest))))

    grants = [c["label"] for c in preview["changes"] if c.get("field") == "app_grant_install"]
    # An empty mcpTools is every tool, so it is listed.
    assert grants == ["api", "mcpTools"]
    # The install still sends what the registry row disclosed, as the writer compares it.
    install = next(s for s in preview["apply"] if s["path"] == "/api/apps/registry/install")
    assert install["body"]["shownGrants"] == {"permissions": permissions}


def test_an_install_card_gives_an_object_grant_as_json_the_card_can_read():
    import json

    from kiro_crew.dashboard.app_card_readers import _row_view

    launch = {"keyPrefix": "notes-", "agents": ["notes-writer"], "folder": "Notes"}
    manifest = {**_row()["manifest"], "permissions": {"chatLaunch": launch}}
    preview = _preview("app.install", {"name": APP}, _snap(row=_row_view(_row(manifest=manifest))))

    row = next(c for c in preview["changes"] if c.get("label") == "chatLaunch")
    # The card names the agents and the folder from it, so it must be able to read it.
    assert json.loads(row["after"]) == launch


def test_an_app_outside_every_registry_is_refused():
    from kiro_crew.dashboard.app_card_readers import _row_view

    with pytest.raises(catalog.CardCatalogError) as exc:
        _preview("app.install", {"name": APP}, _snap(row=_row_view(None)))
    assert exc.value.code == "not_in_a_registry"
    # A registry the agent named is the one the install acts on, or the card is refused.
    with pytest.raises(catalog.CardCatalogError) as exc:
        _preview("app.install", {"name": APP, "registry": "team"}, _snap())
    assert exc.value.code == "not_in_a_registry"


@pytest.mark.parametrize(
    ("snap", "code"),
    [
        ({"installed": True}, "already_installed"),
        ({"trust_mismatch": True}, "trust_repository_mismatch"),
    ],
)
def test_an_install_card_the_store_would_refuse_is_refused(snap, code):
    with pytest.raises(catalog.CardCatalogError) as exc:
        _preview("app.install", {"name": APP}, _snap(**snap))
    assert exc.value.code == code


@pytest.mark.parametrize("trust_needed", [True, False])
def test_an_app_whose_clone_target_the_store_refuses_raises_no_card(trust_needed):
    # The trust route answers a target with a query 404, and the install refuses it.
    from kiro_crew.dashboard.app_card_readers import _row_view

    row = _row_view(_row(gitUrl=f"{REPO}?ref=x"))
    with pytest.raises(catalog.CardCatalogError) as exc:
        _preview("app.install", {"name": APP}, _snap(row=row, trust_needed=trust_needed))
    assert exc.value.code == "unsupported_repository"
    # With no clone target at all the route resolves none either, and grants the app.
    no_target = _preview("app.install", {"name": APP}, _snap(row=_row_view(_row(gitUrl=None))))
    assert no_target["apply"][0]["path"] == "/api/apps/registry/install"


def test_an_app_that_asks_for_session_approval_is_left_to_its_store_page():
    from kiro_crew.dashboard.app_card_readers import _row_view

    row = _row(manifest={"permissions": {"sessionApproval": True}})
    with pytest.raises(catalog.CardCatalogError) as exc:
        _preview("app.install", {"name": APP}, _snap(row=_row_view(row)))
    assert exc.value.code == "asks_on_app_page"


def test_a_trust_repository_update_is_widen():
    # An install the app's trust does not cover yet trusts the repository first.
    preview = _preview("app.install", {"name": APP}, _snap(trust_needed=True))
    assert preview["risk"] == "widen"
    trust = preview["apply"][0]
    assert (trust["path"], trust["body"]) == (
        f"/api/security/trusted-apps/{APP}",
        {"repository": REPO},
    )
    # An update of an app trusted for its local folder only moves the grant to the repository.
    from kiro_crew.dashboard.app_card_readers import _row_view

    snap = {
        "installed": True,
        "version": "1.0.0",
        "enabled": True,
        "source": f"registry:{APP}",
        "from_registry": True,
        "row": _row_view(_row()),
        "local_trust_only": True,
    }
    preview = _preview("app.update", {"name": APP}, snap)
    assert preview["risk"] == "widen"
    assert preview["apply"][0] == {
        "method": "POST",
        "path": f"/api/apps/{APP}/update",
        "body": {"trustRepository": REPO},
    }
    plain = _preview("app.update", {"name": APP}, {**snap, "local_trust_only": False})
    assert plain["risk"] == "code_exec" and plain["apply"][0]["body"] == {}
    assert plain["undo_unavailable_reason"] == "registry_keeps_no_earlier_version"


def test_an_update_card_lists_the_tools_of_the_version_it_installs_and_approves_them():
    from kiro_crew.dashboard.app_card_readers import _row_view

    snap = {
        "installed": True,
        "version": "1.0.0",
        "enabled": True,
        "source": f"registry:{APP}",
        "from_registry": True,
        "row": _row_view(_row()),
    }
    preview = _preview("app.update", {"name": APP}, snap)
    labels = [c["label"] for c in preview["changes"] if c["field"] == "app_agent_tool"]
    assert labels == ["notes_pad_note", "notes_pad_list"]
    assert preview["apply"][1] == {
        "method": "POST",
        "path": f"/api/apps/{APP}/enable",
        "body": {"grantsConsent": {"agentTools": [NOTE, LIST]}},
    }
    # An app that is off stays off: the update alone, its tools left for its page.
    off = _preview("app.update", {"name": APP}, {**snap, "enabled": False})
    assert [s["path"] for s in off["apply"]] == [f"/api/apps/{APP}/update"]


def test_an_update_of_an_app_that_is_off_lists_no_tool_its_press_leaves_unapproved():
    from kiro_crew.dashboard.app_card_readers import _row_view

    snap = {
        "installed": True,
        "version": "1.0.0",
        "enabled": False,
        "source": f"registry:{APP}",
        "from_registry": True,
        "row": _row_view(_row()),
    }
    preview = _preview("app.update", {"name": APP}, snap)
    assert not [c for c in preview["changes"] if c["field"] == "app_agent_tool"]
    assert [s["path"] for s in preview["apply"]] == [f"/api/apps/{APP}/update"]


def test_an_enable_card_lists_the_installed_tools_and_its_press_approves_exactly_them():
    tools = [{"name": "notes_pad_note", "description": "Post one note.", "entry": NOTE}]
    preview = _preview(
        "app.enable", {"name": APP}, {"installed": True, "enabled": False, "tools": tools}
    )
    assert [c["label"] for c in preview["changes"] if c["field"] == "app_agent_tool"] == [
        "notes_pad_note"
    ]
    assert preview["apply"][0]["body"] == {"grantsConsent": {"agentTools": [NOTE]}}
    off = _preview(
        "app.disable", {"name": APP}, {"installed": True, "enabled": True, "tools": tools}
    )
    assert off["apply"][0]["body"] == {}


def test_an_enable_undo_takes_back_the_tool_approvals_its_press_gave():
    tools = [
        {"name": "notes_pad_note", "description": "Post one note.", "entry": NOTE},
        {"name": "notes_pad_list", "description": "List the notes.", "entry": LIST},
    ]
    p = catalog.validate_params("app.enable", {"name": APP})
    before = {"installed": True, "enabled": False, "tools": tools, "approved_tools": [LIST]}
    plan, reason = catalog.build_undo("app.enable", p, before, [{}], 1)
    assert reason is None
    assert plan == [
        {"method": "POST", "path": f"/api/apps/{APP}/disable", "body": {}},
        # LIST was approved before the card: its Undo keeps that approval.
        {"method": "POST", "path": f"/api/apps/{APP}/enable", "body": {"agentToolsRevoke": [NOTE]}},
    ]
    # Every tool was approved already: turning it off is all the Undo does.
    plan, _ = catalog.build_undo(
        "app.enable", p, {**before, "approved_tools": [NOTE, LIST]}, [{}], 1
    )
    assert [s["path"] for s in plan] == [f"/api/apps/{APP}/disable"]


def test_an_enable_undo_takes_back_many_tools_in_requests_the_route_reads():
    from kiro_crew.apps.routes import MAX_AGENT_TOOLS_REVOKE

    count = MAX_AGENT_TOOLS_REVOKE + 3
    tools = [
        {"name": f"t{i}", "description": "d", "entry": f"t{i}@{'d' * 64}"} for i in range(count)
    ]
    p = catalog.validate_params("app.enable", {"name": APP})
    before = {"installed": True, "enabled": False, "tools": tools, "approved_tools": []}
    plan, _ = catalog.build_undo("app.enable", p, before, [{}], 1)
    revokes = [s["body"]["agentToolsRevoke"] for s in plan[1:]]
    assert [len(r) for r in revokes] == [MAX_AGENT_TOOLS_REVOKE, 3]
    assert sum(revokes, []) == [t["entry"] for t in tools]


def test_an_install_card_for_a_row_without_its_manifest_is_refused():
    from kiro_crew.dashboard.app_card_readers import _row_view

    row = _row()
    del row["manifest"]
    with pytest.raises(catalog.CardCatalogError) as exc:
        _preview("app.install", {"name": APP}, _snap(row=_row_view(row)))
    assert exc.value.code == "manifest_not_listed"


@pytest.mark.parametrize(
    "official",
    [
        # A catalog row: pinned, with the catalog's disclosure as its manifest.
        {"_catalog": True, "commit": "a" * 40},
        # A bundled seed row: no manifest at all.
        {"branch": "main"},
    ],
)
def test_an_install_card_for_an_official_registry_app_is_refused_in_words(official):
    # The App Store reads no manifest of an official app before install, so a card
    # cannot show what the install approves: the agent is told so, and where to go.
    from kiro_crew.dashboard.app_card_readers import _row_view

    row = {k: v for k, v in _row(**official).items() if k != "_registry"}
    with pytest.raises(catalog.CardCatalogError) as exc:
        _preview("app.install", {"name": APP}, _snap(row=_row_view(row)))
    assert exc.value.code == "official_app_not_covered"
    assert "official registry app" in str(exc.value) and "App Store page" in str(exc.value)


def test_an_undo_is_refused_once_the_app_was_installed_again_since():
    from kiro_crew.dashboard.app_card_readers import undo_changed

    then = {"installed": True, "version": "1.2.0", "source": "registry:x", "enabled": True}
    then["installed_at"] = "2026-12-30T10:00:00Z"
    again = {**then, "installed_at": "2026-12-30T11:00:00Z"}
    assert not undo_changed("app.install", then, then)
    assert undo_changed("app.install", again, then)
    assert undo_changed("app.enable", again, then)


def test_an_uninstall_offers_no_undo_when_the_registry_lists_another_repositorys_app():
    from kiro_crew.change_card_app_plans import UNDO_OTHER_VERSION, _uninstall_undo_refusal

    before = {
        "installed": True,
        "version": "1.2.0",
        "source": f"registry:{APP}",
        "installed_repository": "https://example.invalid/theirs.git",
        "row": {"in_registry": True, "version": "1.2.0", "repository": REPO},
    }
    assert _uninstall_undo_refusal(before) == UNDO_OTHER_VERSION
    assert _uninstall_undo_refusal({**before, "installed_repository": REPO}) is None


def test_an_uninstall_offers_no_undo_when_another_registry_lists_the_app():
    from kiro_crew.change_card_app_plans import UNDO_OTHER_VERSION, _uninstall_undo_refusal

    before = {
        "installed": True,
        "version": "1.2.0",
        "source": f"registry:{APP}",
        "installed_repository": REPO,
        "installed_registry": "https://example.invalid/team-registry.git",
        # Same name, repository and version, listed by another registry (another branch).
        "row": {
            "in_registry": True,
            "version": "1.2.0",
            "repository": REPO,
            "registry": "official",
        },
    }
    assert _uninstall_undo_refusal(before) == UNDO_OTHER_VERSION
    same = {**before["row"], "registry": "https://example.invalid/team-registry.git"}
    assert _uninstall_undo_refusal({**before, "row": same}) is None
    # The registry the app came from, spelled with its clone credentials, is the same one.
    with_login = "https://me:pw@example.invalid/team-registry.git"
    assert _uninstall_undo_refusal({**before, "row": {**same, "registry": with_login}}) is None
    # The bundled catalog records no registry, and its row names none: the same one. A
    # named registry offering that name, repository and version is still another one.
    bundled = {**before, "installed_registry": "", "row": {**same, "registry": ""}}
    assert _uninstall_undo_refusal(bundled) is None
    assert _uninstall_undo_refusal({**bundled, "row": same}) == UNDO_OTHER_VERSION


def test_the_reader_keeps_an_old_records_clone_credentials_out_of_the_card(monkeypatch):
    from kiro_crew.dashboard import app_card_readers as readers
    from kiro_crew.testing.synthetic_credentials import github_classic

    token = github_classic()
    info = {
        "name": APP,
        "version": "1.2.0",
        "enabled": False,
        "source": f"https://me:{token}@example.invalid/notes-pad.git",
        "installedAt": "2026-12-30T10:00:00Z",
        "approvedGrants": {},
    }
    monkeypatch.setattr(manager, "get_app", lambda name, grant_rows=True: dict(info))
    monkeypatch.setattr(readers, "installed_tools", lambda name: [])
    snap = readers.snapshot("app.enable", {"name": APP})
    assert token not in json.dumps(snap)
    assert snap["source"] == "https://example.invalid/notes-pad.git"
    # The route's compare under the lock reads the record itself: the same install.
    from kiro_crew.dashboard.handlers import undo_identity_guard as undo_guard

    assert snap["fingerprint"] == undo_guard.app_fingerprint(info)


def test_undo_uninstalls_and_keeps_the_apps_data():
    p = catalog.validate_params("app.install", {"name": APP})
    plan, reason = catalog.build_undo("app.install", p, _snap(), [{}, {}], 2)
    assert reason is None
    # No ``purge_data``: the uninstall route keeps the app's data folder.
    assert plan == [{"method": "POST", "path": f"/api/apps/{APP}/uninstall", "body": {}}]
    # A trust grant alone installed nothing, so there is nothing to uninstall.
    plan, reason = catalog.build_undo("app.install", p, _snap(trust_needed=True), [{}], 1)
    assert (plan, reason) == (None, "nothing_applied")


def test_an_uninstall_undo_reinstalls_and_turns_on_the_tools_it_had():
    p = catalog.validate_params("app.uninstall", {"name": APP})
    before = {
        "installed": True,
        "version": "1.2.0",
        "enabled": True,
        "source": f"registry:{APP}",
        "approved_tools": [NOTE],
        "installed_grants": {"permissions": {"api": ["/api/notes"]}, "approved": {"api": []}},
        "row": {"in_registry": True, "version": "1.2.0"},
    }
    preview = catalog.build_preview("app.uninstall", p, before, {})
    assert preview["apply"][0]["body"] == {} and "undo_unavailable_reason" not in preview
    plan, reason = catalog.build_undo("app.uninstall", p, before, [{}], 1)
    assert reason is None
    assert [s["path"] for s in plan] == ["/api/apps/registry/install", f"/api/apps/{APP}/enable"]
    # The reinstall approves no permission the uninstalled app did not hold.
    assert plan[0]["body"] == {"name": APP, "shownGrants": before["installed_grants"]}
    unread = {k: v for k, v in before.items() if k != "installed_grants"}
    assert (
        catalog.build_undo("app.uninstall", p, unread, [{}], 1)[0][0]["body"]["shownGrants"] == {}
    )
    assert plan[1]["body"] == {"grantsConsent": {"agentTools": [NOTE]}}
    # The registry offers another version now: reinstalling would not put it back.
    moved = {**before, "row": {"in_registry": True, "version": "2.0.0"}}
    assert catalog.build_undo("app.uninstall", p, moved, [{}], 1) == (
        None,
        "registry_offers_another_version",
    )
    local = {**before, "source": "/home/me/notes-pad"}
    assert catalog.build_undo("app.uninstall", p, local, [{}], 1)[1] == "not_from_a_registry"


@pytest.mark.parametrize(
    "kind, label",
    [
        ("app.install", "uninstall_app"),
        ("plugin.import", "uninstall_app"),
        ("app.uninstall", "reinstall_app"),
        ("app.enable", "turn_off_app"),
        ("app.disable", "turn_on_app"),
        ("skill.install", "remove_skill"),
    ],
)
def test_each_app_skill_and_plugin_undo_is_named_for_what_it_does(kind, label):
    assert catalog.undo_label(kind) == label


@pytest.mark.parametrize("kind", ["app.update", "skill.remove"])
def test_a_card_that_offers_no_undo_keeps_the_plain_label(kind):
    assert catalog.undo_label(kind) == "undo"


@pytest.mark.parametrize(
    ("kind", "enabled", "route", "undo_route"),
    [("app.enable", False, "enable", "disable"), ("app.disable", True, "disable", "enable")],
)
def test_on_and_off_undo_each_other(kind, enabled, route, undo_route):
    p = catalog.validate_params(kind, {"name": APP})
    before = {"installed": True, "enabled": enabled, "version": "1", "source": ""}
    preview = catalog.build_preview(kind, p, before, {})
    assert preview["apply"][0]["path"] == f"/api/apps/{APP}/{route}"
    plan, reason = catalog.build_undo(kind, p, before, [{}], 1)
    assert reason is None and plan[0]["path"] == f"/api/apps/{APP}/{undo_route}"
    with pytest.raises(catalog.CardCatalogError) as exc:
        catalog.build_preview(kind, p, {**before, "enabled": not enabled}, {})
    assert exc.value.code == "no_change"


def test_the_app_routes_are_hooked_and_write_no_memory_line():
    for route in (
        ("POST", "/api/apps/registry/install"),
        ("POST", "/api/apps/{name}/update"),
        ("POST", "/api/apps/{name}/uninstall"),
        ("POST", "/api/apps/{name}/enable"),
        ("POST", "/api/apps/{name}/disable"),
    ):
        assert route in catalog.HOOKED_ROUTES
        assert route not in catalog.MEMORY_ROUTES


# ── the reader ──


def test_the_reader_reads_the_row_the_install_acts_on(monkeypatch):
    from kiro_crew.dashboard import app_card_readers as readers

    monkeypatch.setattr(registry, "get_registry_app", lambda name: _row() if name == APP else None)
    monkeypatch.setattr(manager, "get_app", lambda name, grant_rows=True: None)
    monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: False)
    monkeypatch.setattr(execution, "trusted_app_names", lambda: frozenset())
    snap = readers.snapshot("app.install", {"name": APP})
    assert snap["installed"] is False and snap["trust_needed"] is True
    assert [t["entry"] for t in snap["row"]["tools"]] == [NOTE, LIST]
    assert snap["row"]["registry"] == "official"
    monkeypatch.setattr(execution, "trusted_app_names", lambda: frozenset({APP}))
    monkeypatch.setattr(execution, "repository_bound_grant_denied", lambda name, repository: None)
    assert readers.snapshot("app.install", {"name": APP})["trust_needed"] is False


def test_an_unreachable_registry_refuses_the_card(monkeypatch):
    from kiro_crew.apps import official_catalog
    from kiro_crew.dashboard import app_card_readers as readers

    def unreachable(name: str) -> None:
        raise official_catalog.CatalogUnavailable("offline")

    monkeypatch.setattr(registry, "get_registry_app", unreachable)
    monkeypatch.setattr(manager, "get_app", lambda name, grant_rows=True: None)
    with pytest.raises(catalog.CardCatalogError) as exc:
        readers.snapshot("app.install", {"name": APP})
    assert exc.value.code == "registry_unavailable"


# ── end to end ──


class _State:
    owner_id = ""

    def __init__(self) -> None:
        self._slots: dict[str, _ChatSlot] = {SLOT: in_dashboard_turn(_ChatSlot(SLOT))}
        self._change_card_store = CardStore(None)
        self._tags: list[Any] = []
        self.conversation_log = None
        self.push_slots_update = MagicMock()

    def get_slot(self, name: str):
        return self._slots.get(name)

    async def deliver_ws_owners(self, kind: str, payload: dict[str, Any]) -> int:
        return 1

    def broadcast_ws(self, kind: str, payload: dict[str, Any]) -> None:
        return None


class _Store:
    """The stand-in App Store: what each route was sent, and the one app it holds."""

    def __init__(self) -> None:
        self.row: dict[str, Any] | None = _row()
        self.app: dict[str, Any] | None = None
        self.calls: list[tuple[str, Any]] = []
        #: Whether the enable route refuses, the way ``app_execution_denied`` does.
        self.enable_refused = False
        #: Whether install and uninstall run the real execution check and grant drop.
        self.real_trust = False

    def get_app(self, name: str, grant_rows: bool = True) -> dict[str, Any] | None:
        return dict(self.app) if self.app and name == APP else None

    async def install(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.calls.append(("install", body))
        if self.real_trust:
            # ``install_from_registry`` asks the execution gate before it clones.
            denied = execution.app_execution_denied(APP, action="install", repository=REPO)
            if denied:
                return web.json_response({"ok": False, "code": "app_execution_denied"}, status=400)
        self.app = {
            "name": APP,
            "version": (self.row or {}).get("version", ""),
            "enabled": False,
            "source": f"registry:{APP}",
            # The registry install records the row's registry, as `install.py` does.
            "sourceRegistry": (self.row or {}).get("_registry", ""),
            "approvedGrants": {"agentTools": []},
        }
        return web.json_response({"ok": True, "name": APP}, status=201)

    async def enable(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.calls.append(("enable", body))
        assert self.app is not None
        if "agentToolsRevoke" in body:
            taken = {e.partition("@")[0] for e in body["agentToolsRevoke"]}
            held = self.app["approvedGrants"]["agentTools"]
            kept = [e for e in held if e.partition("@")[0] not in taken]
            self.app = {**self.app, "approvedGrants": {"agentTools": kept}}
            return web.json_response({"ok": True, "name": APP})
        # As the real route does, under the app's lifecycle lock.
        if (refused := await undo_guard.app_card_refusal(request, APP)) is not None:
            return refused
        if self.enable_refused:
            return web.json_response({"ok": False, "name": APP}, status=400)
        approved = (body.get("grantsConsent") or {}).get("agentTools") or []
        self.app = {**self.app, "enabled": True, "approvedGrants": {"agentTools": approved}}
        return web.json_response({"ok": True, "name": APP})

    async def disable(self, request: web.Request) -> web.Response:
        self.calls.append(("disable", await request.json()))
        assert self.app is not None
        if (refused := await undo_guard.app_card_refusal(request, APP)) is not None:
            return refused
        self.app = {**self.app, "enabled": False}
        return web.json_response({"ok": True, "name": APP})

    async def uninstall(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.calls.append(("uninstall", body))
        if (refused := await undo_guard.app_card_refusal(request, APP)) is not None:
            return refused
        if self.real_trust:
            # The real uninstall drops the app's trust grant with the app.
            from kiro_crew.apps.manager_uninstall import _drop_trust_grant

            _drop_trust_grant(APP)
        self.app = None
        return web.json_response({"ok": True, "name": APP})


@web.middleware
async def _fake_auth(request: web.Request, handler):
    request["app"] = ""
    request["user"] = "local-app"
    if request.headers.get("X-Test-Auth") == "internal":
        request["internal_auth"] = True
        request["peer_verified"] = True
    return await handler(request)


def _run(store: _Store, fn, monkeypatch, *, trust_route: bool = False):
    """Run *fn* against the card routes and the stand-in store.

    ``trust_route`` mounts the REAL ``POST /api/security/trusted-apps/{name}`` with
    third-party execution off, so an install the app's trust does not cover yet goes
    through the route that checks the card's repository proof.
    """
    monkeypatch.setattr(
        registry, "get_registry_app", lambda name: store.row if name == APP else None
    )
    monkeypatch.setattr(manager, "get_app", store.get_app)
    monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: not trust_route)
    if trust_route:
        from kiro_crew.dashboard.handlers import security

        monkeypatch.setattr(
            security, "get_registry_app", lambda name: store.row if name == APP else None
        )
        monkeypatch.setattr(security, "get_app", lambda name: store.get_app(name))
        monkeypatch.setattr(security, "_sel", lambda: MagicMock())
    state = _State()

    async def main():
        app = web.Application(middlewares=[_fake_auth, routes.change_card_middleware])
        app["state"] = state
        routes.register_change_card_routes(app)
        if trust_route:
            from kiro_crew.dashboard.handlers import security

            app.router.add_post("/api/security/trusted-apps/{name}", security.api_trusted_app_grant)
        app.router.add_post("/api/apps/registry/install", store.install)
        app.router.add_post("/api/apps/{name}/enable", store.enable)
        app.router.add_post("/api/apps/{name}/disable", store.disable)
        app.router.add_post("/api/apps/{name}/uninstall", store.uninstall)
        async with TestClient(TestServer(app)) as client:
            out = await fn(client)
            if routes._BACKGROUND:
                await asyncio.gather(*list(routes._BACKGROUND))
            return out

    return asyncio.run(main())


AGENT = {"X-Test-Auth": "internal", "X-Session-Key": SK}


def _headers(card: dict[str, Any], op: str, index: int) -> dict[str, str]:
    return {
        "X-Test-Auth": "owner",
        "X-Card-Id": card["id"],
        "X-Card-Revision": str(card["revision"]),
        "X-Card-Op": op,
        "X-Card-Step": str(index),
    }


async def _propose(c: TestClient, kind: str, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    r = await c.post(
        "/api/cards/agent/propose", json={"kind": kind, "params": params}, headers=AGENT
    )
    return r.status, await r.json()


async def _status(c: TestClient, card: dict[str, Any]) -> dict[str, Any]:
    r = await c.get(f"/api/cards/agent/status?card_id={card['id']}", headers=AGENT)
    return await r.json()


async def _press(c: TestClient, card: dict[str, Any], op: str = "apply") -> list[int]:
    statuses = []
    for index, s in enumerate(card["plan"][op]):
        live = await _status(c, card)
        r = await c.post(s["path"], json=s["body"], headers=_headers(live, op, index))
        statuses.append(r.status)
        if r.status >= 300:
            break
    return statuses


def test_apply_installs_and_enables_with_exactly_the_tools_shown(monkeypatch):
    store = _Store()

    async def go(c):
        status, card = await _propose(c, "app.install", {"name": APP})
        assert status == 200, card
        assert store.calls == [] and store.app is None
        assert await _press(c, card) == [201, 200]
        assert store.calls == [
            (
                "install",
                {
                    "name": APP,
                    "shownGrants": {"permissions": {"api": ["/api/notes"], "unattended": True}},
                },
            ),
            ("enable", {"grantsConsent": {"agentTools": [NOTE, LIST]}}),
        ]
        applied = await _status(c, card)
        assert applied["status"] == "applied", applied
        return applied

    applied = _run(store, go, monkeypatch)
    assert store.app is not None and store.app["approvedGrants"]["agentTools"] == [NOTE, LIST]
    assert applied["plan"]["undo"] == [
        {"method": "POST", "path": f"/api/apps/{APP}/uninstall", "body": {}}
    ]


def test_an_install_the_apps_trust_does_not_cover_passes_the_real_trust_route(
    tmp_path, monkeypatch
):
    # The registry hands the card the row unstamped (only its clone target), and the
    # trust route refuses a grant whose repository proof differs from that target.
    from kiro_crew.config.loader import config_path

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    store = _Store()

    async def go(c):
        status, card = await _propose(c, "app.install", {"name": APP})
        assert status == 200, card
        assert card["plan"]["apply"][0]["body"] == {"repository": REPO}
        assert {"field": "app_trust", "label": "Code from", "after": REPO} in card["changes"]
        assert await _press(c, card) == [200, 201, 200]
        return await _status(c, card)

    applied = _run(store, go, monkeypatch, trust_route=True)
    assert applied["status"] == "applied", applied
    agent = json.loads(config_path().read_text())["agent"]
    assert agent["apps_trusted"] == [APP]
    assert agent["apps_trusted_repositories"] == {APP: REPO}


def test_the_repository_proof_comes_from_the_clone_target_not_a_stamped_field():
    from kiro_crew.dashboard.app_card_readers import _row_view

    assert (
        _row_view(_row(trustRepository="https://example.invalid/other.git"))["trust_repository"]
        == REPO
    )
    assert _row_view(_row(gitUrl=None))["trust_repository"] == ""
    # A clone target the install path refuses mints no proof.
    assert (
        _row_view(_row(gitUrl="https://example.invalid/notes-pad.git?ref=x"))["trust_repository"]
        == ""
    )


def test_a_tool_whose_hash_changed_after_the_preview_stays_held(monkeypatch):
    store = _Store()

    async def go(c):
        _status_code, card = await _propose(c, "app.install", {"name": APP})
        # The registry now discloses another version of the note tool.
        changed = _row()
        changed["manifest"]["agentTools"]["tools"][0]["entry"] = NOTE_CHANGED
        store.row = changed
        first = card["plan"]["apply"][0]
        r = await c.post(first["path"], json=first["body"], headers=_headers(card, "apply", 0))
        assert r.status == 409, await r.text()
        assert (await r.json())["code"] == "changed_since_preview"
        # Nothing was installed, and nothing was approved.
        assert store.calls == [] and store.app is None

    _run(store, go, monkeypatch)


def test_an_install_card_for_an_app_in_no_registry_is_never_raised(monkeypatch):
    store = _Store()
    store.row = None

    async def go(c):
        status, body = await _propose(c, "app.install", {"name": APP})
        assert status == 400, body
        assert body["code"] == "not_in_a_registry"
        assert store.calls == []

    _run(store, go, monkeypatch)


def test_the_install_undo_is_refused_once_the_app_changed_since(monkeypatch):
    store = _Store()

    async def go(c):
        _status_code, card = await _propose(c, "app.install", {"name": APP})
        await _press(c, card)
        applied = await _status(c, card)
        # Updated since the card installed it: the Undo would remove another version.
        store.app = {**store.app, "version": "1.3.0"}
        assert await _press(c, applied, "undo") == [409]
        assert store.calls[-1][0] == "enable"
        # Back to the version the card left: the Undo uninstalls and keeps the data.
        store.app = {**store.app, "version": "1.2.0"}
        live = await _status(c, card)
        assert await _press(c, live, "undo") == [200]
        assert store.calls[-1] == ("uninstall", {})

    _run(store, go, monkeypatch)


def test_an_install_undo_is_refused_by_the_route_after_a_reinstall_its_check_missed(monkeypatch):
    from kiro_crew.dashboard import change_cards as cards

    store = _Store()

    async def go(c):
        _status_code, card = await _propose(c, "app.install", {"name": APP})
        await _press(c, card)
        applied = await _status(c, card)
        # The App Store installs the app again after the Undo's own check read it.
        monkeypatch.setattr(cards, "undo_snapshot_changed", lambda *a: False)
        store.app = {**store.app, "installedAt": "2026-12-30T11:00:00Z"}
        assert await _press(c, applied, "undo") == [409]
        assert store.app is not None and store.calls[-1][0] == "uninstall"

    _run(store, go, monkeypatch)


def test_an_enable_card_and_its_undo_leave_the_tools_as_they_were(monkeypatch):
    from kiro_crew.dashboard import app_card_readers as readers

    store = _Store()
    store.app = {
        "name": APP,
        "version": "1.2.0",
        "enabled": False,
        "source": f"registry:{APP}",
        "installedAt": "2026-12-30T10:00:00Z",
        "approvedGrants": {"agentTools": [LIST]},
    }
    tools = [
        {"name": "notes_pad_note", "description": "Post one note.", "entry": NOTE},
        {"name": "notes_pad_list", "description": "List the notes.", "entry": LIST},
    ]
    monkeypatch.setattr(readers, "installed_tools", lambda name: tools)

    async def go(c):
        status, card = await _propose(c, "app.enable", {"name": APP})
        assert status == 200, card
        assert await _press(c, card) == [200]
        assert store.app["enabled"] and store.app["approvedGrants"]["agentTools"] == [NOTE, LIST]
        applied = await _status(c, card)
        assert await _press(c, applied, "undo") == [200, 200]
        assert not store.app["enabled"]
        # The approval the press gave is gone; the one made before the card stays.
        assert store.app["approvedGrants"]["agentTools"] == [LIST]

    _run(store, go, monkeypatch)


def test_an_install_whose_enable_failed_still_offers_the_uninstall(monkeypatch):
    # Installed, then the enable refused: the card is partial, and its Undo removes
    # the app it installed, which is what the Undo compares (installed, version, source).
    store = _Store()
    store.enable_refused = True

    async def go(c):
        _status_code, card = await _propose(c, "app.install", {"name": APP})
        assert await _press(c, card) == [201, 400]
        partial = await _status(c, card)
        assert partial["status"] == "partial", partial
        assert partial["plan"]["undo"] == [
            {"method": "POST", "path": f"/api/apps/{APP}/uninstall", "body": {}}
        ], partial.get("undo_unavailable_reason")
        assert await _press(c, partial, "undo") == [200]
        assert store.calls[-1] == ("uninstall", {}) and store.app is None

    _run(store, go, monkeypatch)


def test_the_install_undo_needs_no_registry(monkeypatch):
    # The Undo compares only what is installed; an unreachable catalog does not refuse it.
    from kiro_crew.apps import official_catalog

    store = _Store()

    async def go(c):
        _status_code, card = await _propose(c, "app.install", {"name": APP})
        await _press(c, card)
        applied = await _status(c, card)
        assert applied["status"] == "applied", applied

        def unreachable(name: str) -> None:
            raise official_catalog.CatalogUnavailable("offline")

        monkeypatch.setattr(registry, "get_registry_app", unreachable)
        assert await _press(c, applied, "undo") == [200]
        assert store.calls[-1] == ("uninstall", {}) and store.app is None

    _run(store, go, monkeypatch)


def test_an_uninstall_undo_trusts_the_app_again_before_it_reinstalls(tmp_path, monkeypatch):
    # The uninstall dropped the app's trust grant; the reinstall is refused without it.
    from kiro_crew.config.loader import config_path

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    store = _Store()
    store.real_trust = True

    async def go(c):
        _code, install = await _propose(c, "app.install", {"name": APP})
        assert await _press(c, install) == [200, 201, 200]
        _code, card = await _propose(c, "app.uninstall", {"name": APP})
        assert await _press(c, card) == [200]
        assert APP not in json.loads(config_path().read_text())["agent"]["apps_trusted"]
        applied = await _status(c, card)
        trust, reinstall, enable = applied["plan"]["undo"]
        assert (trust["path"], trust["body"]) == (
            f"/api/security/trusted-apps/{APP}",
            {"repository": REPO},
        )
        assert (reinstall["path"], enable["path"]) == (
            "/api/apps/registry/install",
            f"/api/apps/{APP}/enable",
        )
        # Re-trusting is the owner's: a teammate may not run this Undo.
        from kiro_crew.shared_crew.teammate_access import teammate_may_run_plan

        assert not teammate_may_run_plan(applied["plan"]["undo"], "undo", own_card=True)
        assert await _press(c, applied, "undo") == [200, 201, 200]
        assert store.app is not None and store.app["enabled"] is True

    _run(store, go, monkeypatch, trust_route=True)
    agent = json.loads(config_path().read_text())["agent"]
    assert agent["apps_trusted"] == [APP]
    assert agent["apps_trusted_repositories"] == {APP: REPO}


def test_an_uninstall_undo_adds_no_trust_step_where_every_app_may_run():
    p = catalog.validate_params("app.uninstall", {"name": APP})
    before = {
        "installed": True,
        "version": "1.2.0",
        "enabled": False,
        "source": f"registry:{APP}",
        "row": {"in_registry": True, "version": "1.2.0"},
        "trusted": True,
        "trust_repository": REPO,
    }
    plan, _reason = catalog.build_undo("app.uninstall", p, before, [{}], 1)
    assert plan[0]["path"] == f"/api/security/trusted-apps/{APP}"
    for other in ({"third_party_allowed": True}, {"trusted": False}, {"trust_repository": ""}):
        plan, _reason = catalog.build_undo("app.uninstall", p, {**before, **other}, [{}], 1)
        assert [s["path"] for s in plan] == ["/api/apps/registry/install"], other


def test_a_trust_card_sends_the_repository_the_trust_route_binds(tmp_path, monkeypatch):
    """The agent names the app only. The card shows and sends the repository the trust
    route resolves for it, so its press is the grant the route makes, not a 409."""
    from kiro_crew.config.loader import config_path

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))

    async def go(c):
        status, card = await _propose(c, "trust.app", {"name": APP})
        assert status == 200, card
        assert card["plan"]["apply"][0]["body"] == {"repository": REPO}
        # Named as the install card names the code it trusts.
        assert {"field": "app_trust", "label": "Code from", "after": REPO} in card["changes"]
        assert await _press(c, card) == [200]
        return await _status(c, card)

    applied = _run(_Store(), go, monkeypatch, trust_route=True)
    assert applied["status"] == "applied", applied
    agent = json.loads(config_path().read_text())["agent"]
    assert agent["apps_trusted_repositories"] == {APP: REPO}


@pytest.mark.parametrize(
    "row, params, code",
    [
        (None, {"name": APP}, "not_found"),
        (
            _row(),
            {"name": APP, "repository": "https://example.invalid/other.git"},
            "repository_mismatch",
        ),
    ],
    ids=["unknown-app", "other-repository"],
)
def test_a_trust_card_the_trust_route_would_refuse_is_never_raised(
    tmp_path, monkeypatch, row, params, code
):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    store = _Store()
    store.row = row

    async def go(c):
        status, body = await _propose(c, "trust.app", params)
        assert (status, body.get("code")) == (400, code), body

    _run(store, go, monkeypatch, trust_route=True)


@pytest.mark.parametrize(
    "kind,title",
    [
        ("app.install", "Install app radar"),
        ("app.uninstall", "Uninstall app radar"),
        ("trust.app", "Trust app radar"),
    ],
)
def test_an_undone_card_says_the_change_was_undone_not_made_again(kind, title):
    # "Restored: Uninstall app radar" read as the app removed again.
    assert catalog.result_summary(kind, {"name": APP}, "undone", title) == f"Undone: {title}"

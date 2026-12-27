"""The app listing says which apps have permissions waiting for approval.

Contract under test (``apps/permissions_waiting_note.has_permissions_waiting``):
- a ``GET /api/apps`` row carries ``permissionsWaiting``, true for an enabled app an
  update left with an entry waiting, false once the owner approves it, for a
  disabled app, and for an app with nothing waiting; absent when the read raises,
  or when nothing is found while a record cannot be read;
- ``kirocrew app list`` prints the same answer as its PERMISSIONS column
  (``waiting`` or ``-``) on stdout, and on stderr one line saying where to approve
  only while some app waits;
- where it cannot tell (an agent's sandboxed shell, known by the launch mark or the
  confinement probe, whose mask hides the approved set; or a read that raises) the
  column reads ``?`` and stderr says the dashboard shows it;
- Connection tools wait per sign-in: after a new sign-in the approved tools wait
  again, an Approve that leaves one waiting is audited ``partial``, a tool does not
  wait while its Connection is not connected or unreadable, and neither the new
  sign-in, an update that adds nothing nor one that adds a tool the owner cannot
  approve yet rings the bell.
"""

from __future__ import annotations

import argparse
import json

import pytest

from kiro_crew import cli_commands, sandbox_launch_mark, sandbox_unavailable
from kiro_crew.apps import permissions_waiting_note, protected_app_state, routes
from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    disable_app,
    enable_app,
    install_app,
    update_app,
)
from kiro_crew.dashboard import token_auth

OLD_API = "/api/status"
NEW_API = "/api/sessions"
HINT = "stay off until you review and approve them on the app's page in the dashboard"
UNKNOWN = "Apps marked ? could not be checked from this shell"


def _source(tmp_path, name, sub, version="1.0.0", api=(OLD_API,)):
    src = tmp_path / sub / name
    src.mkdir(parents=True)
    manifest = {
        "name": name,
        "version": version,
        "displayName": f"{name} app",
        "description": "permissions waiting list",
        "author": "tester",
        "permissions": {"api": list(api)},
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return src


@pytest.fixture()
def app_home(tmp_path, monkeypatch):
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    # An unconfined shell, whatever runs this suite.
    monkeypatch.setattr(sandbox_launch_mark, "_launched_in_sandbox", False)
    monkeypatch.delenv(sandbox_launch_mark.SANDBOX_MARKER, raising=False)
    monkeypatch.setattr(sandbox_unavailable, "agent_confinement_evidence", lambda: None)
    return home


def _waiting_after_update(tmp_path, name):
    assert install_app(_source(tmp_path, name, "v1")).ok
    assert enable_app(name).ok
    assert update_app(_source(tmp_path, name, "v2", "1.1.0", api=[OLD_API, NEW_API])).ok


def _rows():
    rows = routes._listed_apps_with_trust()
    return {row["name"]: row.get("permissionsWaiting", "absent") for row in rows}


def _listed(capsys):
    cli_commands._handle_app(argparse.Namespace(app_action="list"))
    out, err = capsys.readouterr()
    lines = out.splitlines()
    cells = (line.split() for line in lines[1:])
    return lines, err, {c[0]: c[3] for c in cells if c and c[0].startswith("perm-")}


def test_the_listing_marks_only_an_enabled_app_with_permissions_waiting(tmp_path, app_home, capsys):
    _waiting_after_update(tmp_path, "perm-wait")
    _waiting_after_update(tmp_path, "perm-off")
    assert disable_app("perm-off").ok
    assert install_app(_source(tmp_path, "perm-none", "v1")).ok
    assert enable_app("perm-none").ok

    assert _rows() == {"perm-wait": True, "perm-off": False, "perm-none": False}
    lines, err, column = _listed(capsys)
    assert lines[0].split()[:5] == ["NAME", "VERSION", "STATUS", "PERMISSIONS", "DISPLAY"]
    assert column == {"perm-wait": "waiting", "perm-off": "-", "perm-none": "-"}
    assert len(lines) == 4  # the header and one row per app: the notes go to stderr
    assert HINT in err and UNKNOWN not in err

    assert enable_app("perm-wait", grants_consent={"api": [NEW_API]}).ok

    assert _rows() == {"perm-wait": False, "perm-off": False, "perm-none": False}
    lines, err, column = _listed(capsys)
    assert column == {"perm-wait": "-", "perm-off": "-", "perm-none": "-"}
    assert err == ""


def test_the_listing_says_it_cannot_tell_in_a_sandbox_or_on_a_failed_read(
    tmp_path, app_home, capsys, monkeypatch
):
    _waiting_after_update(tmp_path, "perm-wait")
    assert enable_app("perm-wait", grants_consent={"api": [NEW_API]}).ok
    assert install_app(_source(tmp_path, "perm-none", "v1")).ok

    # The agent sandbox hides the approved set; the column does not guess from it.
    monkeypatch.setattr(sandbox_launch_mark, "_launched_in_sandbox", True)
    _lines, err, column = _listed(capsys)
    assert column == {"perm-wait": "?", "perm-none": "?"}
    assert UNKNOWN in err and HINT not in err
    monkeypatch.setattr(sandbox_launch_mark, "_launched_in_sandbox", False)
    monkeypatch.setattr(sandbox_unavailable, "agent_confinement_evidence", lambda: "confined")
    _lines, err, column = _listed(capsys)
    assert column == {"perm-wait": "?", "perm-none": "?"}
    assert UNKNOWN in err and HINT not in err
    monkeypatch.setattr(sandbox_unavailable, "agent_confinement_evidence", lambda: None)

    def _unreadable(name):
        raise OSError("unreadable")

    monkeypatch.setattr(permissions_waiting_note, "waiting_permissions", _unreadable)
    assert _rows() == {"perm-wait": "absent", "perm-none": "absent"}
    _lines, err, column = _listed(capsys)
    assert column == {"perm-wait": "?", "perm-none": "?"}
    assert UNKNOWN in err


# --- Connection tools wait for the sign-in they were approved under -------------------

JIRA = "perm-jira"
SLUG = "atlassian"
READ, WRITE = f"{SLUG}/getJiraIssue", f"{SLUG}/createJiraIssue"
#: The id of the sign-in Crew holds for :data:`SLUG`, and of one that replaced it.
GRANT_A, GRANT_B = "a" * 32, "b" * 32


def _jira_source(tmp_path, sub, tools, version="1.0.0"):
    src = tmp_path / sub / JIRA
    src.mkdir(parents=True)
    calls: dict[str, list[str]] = {}
    for slug, _, tool in (t.partition("/") for t in tools):
        calls.setdefault(slug, []).append(tool)
    manifest = {
        "name": JIRA,
        "version": version,
        "displayName": "Jira board",
        "description": "reads Jira",
        "author": "tester",
        "permissions": {"connectionCalls": calls},
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return src


@pytest.fixture()
def held(monkeypatch):
    """The grant id Crew holds per Connection: ``None`` is not connected, an
    exception class is a sign-in that cannot be read."""
    from kiro_crew.apps import connection_call_grants as grants

    ids: dict = {SLUG: GRANT_A}

    def _held(slug):
        value = ids.get(slug)
        if isinstance(value, type):
            raise value(slug)
        return value

    monkeypatch.setattr(grants, "held_grant_id", _held)
    monkeypatch.setattr(grants, "_grant_refused", lambda _slug: False)
    monkeypatch.setattr(grants, "_crew_sign_in_on", lambda: True)
    monkeypatch.setattr(grants, "_owner_block", lambda _slug: None)
    return ids


@pytest.fixture()
def audits(monkeypatch):
    """The outcome of each audited approval."""
    from kiro_crew.apps import manager as apps_manager

    outcomes: list[str] = []

    class _Sel:
        def log_api_access(self, **kw):
            if kw.get("operation") == "grants_approved":
                outcomes.append(kw.get("outcome", ""))

        def __getattr__(self, _name):
            return lambda **_kw: None

    monkeypatch.setattr(apps_manager, "sel", lambda: _Sel())
    return outcomes


def _approve(entries, grant):
    return enable_app(
        JIRA, grants_consent={"connectionCalls": entries}, connection_call_grants={SLUG: grant}
    )


def _approved_both(tmp_path):
    assert install_app(_jira_source(tmp_path, "v1", [READ, WRITE])).ok
    assert enable_app(JIRA).ok
    assert _approve([READ, WRITE], GRANT_A).ok


def test_a_new_sign_in_leaves_approved_connection_tools_waiting(
    tmp_path, app_home, held, audits, capsys
):
    _approved_both(tmp_path)
    assert audits == ["success"]
    assert _rows() == {JIRA: False}

    held[SLUG] = GRANT_B
    assert permissions_waiting_note.waiting_permissions(JIRA) == {"connectionCalls": [WRITE, READ]}
    assert _rows() == {JIRA: True}
    assert _listed(capsys)[2] == {JIRA: "waiting"}

    # One of two approved again: the other still waits, so the approval is partial.
    assert _approve([READ], GRANT_B).ok
    assert audits == ["success", "partial"]
    assert _rows() == {JIRA: True}
    assert permissions_waiting_note.waiting_permissions(JIRA) == {"connectionCalls": [WRITE]}

    assert _approve([WRITE], GRANT_B).ok
    assert audits == ["success", "partial", "success"]
    assert _rows() == {JIRA: False}
    assert _listed(capsys)[2] == {JIRA: "-"}


@pytest.mark.parametrize("approved", [True, False])
def test_a_tool_does_not_wait_without_a_readable_sign_in(tmp_path, app_home, held, approved):
    from kiro_crew.apps.connection_call_grants import HeldGrantUnreadable

    if approved:
        _approved_both(tmp_path)
    else:
        assert install_app(_jira_source(tmp_path, "v1", [READ, WRITE])).ok
        assert enable_app(JIRA).ok
        assert _rows() == {JIRA: True}
    held[SLUG] = None
    assert permissions_waiting_note.waiting_permissions(JIRA) == {}
    assert _rows() == {JIRA: False}

    held[SLUG] = HeldGrantUnreadable
    assert permissions_waiting_note.waiting_permissions(JIRA) == {}
    assert _rows() == {JIRA: False}


def test_an_unreadable_sign_in_after_an_approval_does_not_fail_it(
    tmp_path, app_home, held, audits, monkeypatch
):
    from kiro_crew.apps import connection_call_grants as grants

    assert install_app(_jira_source(tmp_path, "v1", [READ, WRITE])).ok
    assert enable_app(JIRA).ok

    def _boom(_name, _manifest):
        raise OSError("unreadable")

    monkeypatch.setattr(grants, "connection_calls_waiting", _boom)
    # Saved, and audited as "partial": what still waits is not known.
    assert _approve([READ, WRITE], GRANT_A).ok
    assert audits == ["partial"]
    assert protected_app_state.read_connection_grants(JIRA) == {READ: GRANT_A, WRITE: GRANT_A}


@pytest.mark.asyncio
async def test_a_new_sign_in_and_an_update_that_adds_nothing_ring_nothing(tmp_path, app_home, held):
    from test_app_permissions_waiting_note import _State

    _approved_both(tmp_path)
    held[SLUG] = GRANT_B
    state = _State()
    # A new sign-in alone: no update, so no snapshot and no ring.
    assert await permissions_waiting_note.publish(state, JIRA) is False

    before = await permissions_waiting_note.snapshot(JIRA)
    assert before == {"connectionCalls": [WRITE, READ]}
    assert update_app(_jira_source(tmp_path, "v2", [READ, WRITE], "1.1.0")).ok
    assert await permissions_waiting_note.publish(state, JIRA, before=before) is False
    assert state._notification_log == []


OTHER = "linear"


def test_an_approval_of_all_the_page_offers_is_not_partial(
    tmp_path, app_home, held, audits, monkeypatch
):
    from kiro_crew.apps import connection_call_grants as grants

    monkeypatch.setattr(grants, "_supported_slugs", lambda: frozenset({SLUG, OTHER}))
    held[OTHER] = None
    assert install_app(_jira_source(tmp_path, "v1", [READ, f"{OTHER}/list_issues"])).ok
    assert enable_app(JIRA).ok
    assert _approve([READ], GRANT_A).ok
    assert audits == ["success"]
    assert _rows() == {JIRA: False}


@pytest.mark.asyncio
async def test_an_update_that_adds_a_tool_rings_only_when_the_owner_can_approve_it(
    tmp_path, app_home, held
):
    from test_app_permissions_waiting_note import _State

    assert install_app(_jira_source(tmp_path, "v1", [READ])).ok
    assert enable_app(JIRA).ok
    assert _approve([READ], GRANT_A).ok
    state = _State()

    held[SLUG] = None
    before = await permissions_waiting_note.snapshot(JIRA)
    result = update_app(_jira_source(tmp_path, "v2", [READ, WRITE], "1.1.0"))
    assert result.ok
    assert "connect it in Settings" in result.message
    assert await permissions_waiting_note.publish(state, JIRA, before=before) is False
    assert _rows() == {JIRA: False}

    held[SLUG] = GRANT_A
    assert _rows() == {JIRA: True}
    more = f"{SLUG}/editJiraIssue"
    before = await permissions_waiting_note.snapshot(JIRA)
    result = update_app(_jira_source(tmp_path, "v3", [READ, WRITE, more], "1.2.0"))
    assert result.ok
    assert "stay off until you approve them on the app page" in result.message
    assert await permissions_waiting_note.publish(state, JIRA, before=before) is True

    # A note stays while the owner can approve, and goes with the sign-in.
    await permissions_waiting_note.settle(state)
    assert len(state._notification_log) == 1
    held[SLUG] = None
    await permissions_waiting_note.settle(state)
    assert state._notification_log == []


def test_an_installed_update_is_reported_when_the_sign_in_read_fails(
    tmp_path, app_home, held, monkeypatch
):
    from kiro_crew.apps import connection_call_grants as grants

    assert install_app(_jira_source(tmp_path, "v1", [READ])).ok
    assert enable_app(JIRA).ok

    def _boom(*_args):
        raise OSError("unreadable")

    monkeypatch.setattr(grants, "update_step", _boom)
    result = update_app(_jira_source(tmp_path, "v2", [READ, WRITE], "1.1.0"))
    assert result.ok
    assert "stay off until you approve them on the app page" in result.message


def test_an_update_says_to_turn_crew_sign_in_on_while_it_is_off(
    tmp_path, app_home, held, monkeypatch
):
    from kiro_crew.apps import connection_call_grants as grants

    assert install_app(_jira_source(tmp_path, "v1", [READ])).ok
    assert enable_app(JIRA).ok
    held[SLUG] = None
    monkeypatch.setattr(grants, "_crew_sign_in_on", lambda: False)
    result = update_app(_jira_source(tmp_path, "v2", [READ, WRITE], "1.1.0"))
    assert result.ok
    assert result.message.endswith(
        "MCP sign-in by Kiro Crew is off. Turn it on in Settings → Developer → Feature "
        "previews, then connect and approve these tools."
    )
    assert "connect it in Settings" not in result.message
    assert _rows() == {JIRA: False}


@pytest.mark.parametrize(
    ("block", "text"),
    [
        (
            "not_owned",
            "Kiro Crew does not sign in for this server. Manage it in Customize → MCP Servers.",
        ),
        (
            "harness_sign_in",
            "Your agent harness keeps its own sign-ins. Pick another in Settings → Agent Harness.",
        ),
    ],
)
def test_an_update_names_the_step_where_connect_cannot_serve(
    tmp_path, app_home, held, monkeypatch, block, text
):
    from kiro_crew.apps import connection_call_grants as grants

    assert install_app(_jira_source(tmp_path, "v1", [READ])).ok
    assert enable_app(JIRA).ok
    held[SLUG] = None
    monkeypatch.setattr(grants, "_owner_block", lambda _slug: block)
    result = update_app(_jira_source(tmp_path, "v2", [READ, WRITE], "1.1.0"))
    assert result.ok and result.message.endswith(text)
    assert "connect it in Settings" not in result.message
    assert _rows() == {JIRA: False}


@pytest.mark.parametrize(
    ("api", "damaged", "row", "cell"),
    [
        ([OLD_API], True, True, "waiting"),
        ([], True, "absent", "?"),
        ([], False, False, "-"),
    ],
    ids=["known-waiting-and-unread", "unread-only", "nothing-waiting"],
)
def test_an_unread_crew_api_record_is_never_read_as_nothing_waiting(
    tmp_path, app_home, capsys, api, damaged, row, cell
):
    src = _source(tmp_path, "perm-crew", "v1", api=api)
    manifest = json.loads((src / APP_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    manifest["permissions"]["crewApi"] = ["instance:read"]
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    assert install_app(src).ok
    assert enable_app("perm-crew").ok
    if damaged:
        protected_app_state.write_grants_text("perm-crew", "{not json")

    assert _rows() == {"perm-crew": row}
    _lines, _err, column = _listed(capsys)
    assert column == {"perm-crew": cell}


def test_unread_owner_browser_sites_are_never_read_as_nothing_waiting(tmp_path, app_home, capsys):
    src = _source(tmp_path, "perm-sites", "v1", api=[])
    manifest = json.loads((src / APP_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    manifest["permissions"]["browserSites"] = ["https://example.com/*"]
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    assert install_app(src).ok
    assert enable_app("perm-sites").ok
    assert _rows() == {"perm-sites": True}
    record = protected_app_state._owner_sites_path("perm-sites")
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("{not json", encoding="utf-8")

    assert _rows() == {"perm-sites": "absent"}
    _lines, _err, column = _listed(capsys)
    assert column == {"perm-sites": "?"}

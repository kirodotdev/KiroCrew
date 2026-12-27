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
  column reads ``?`` and stderr says the dashboard shows it.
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

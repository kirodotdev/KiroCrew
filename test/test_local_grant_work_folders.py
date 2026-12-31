"""Work folders a local grant's conversations may run in: the app asks, the owner gives
some or none, and a folder gives a working directory only while it is the directory
the owner gave."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from test_local_authorization import ASK, ISSUER, REDIRECT, SUBJECT, VERIFIER, Clock

from kiro_crew import session_mounts
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard import crew_api_conversations as conversations
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_roots as roots
from kiro_crew.testing.links import make_dir_link


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, clock: Clock, monkeypatch) -> la.LocalAuthorization:
    monkeypatch.setattr(la, "sel", lambda: Mock(spec=["log_api_access"]))
    made = la.LocalAuthorization(tmp_path / "local-grants" / "state.json", b"k" * 32, clock)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: made)
    return made


@pytest.fixture
def folders(tmp_path_factory) -> tuple[str, str]:
    """Two real folders outside the data home."""
    base = os.path.realpath(tmp_path_factory.mktemp("work"))
    assert not base.startswith(os.path.realpath(config_dir()) + os.sep)
    a, b = os.path.join(base, "proj-a"), os.path.join(base, "proj-b")
    os.mkdir(a)
    os.mkdir(b)
    return a, b


def _ask(store: la.LocalAuthorization, asked: list[str]) -> str:
    kind, view = store.authorize(dict(ASK), [], asked)
    assert kind == "created"
    assert view["requested_workspace_roots"] == asked
    return str(view["request_id"])


def _grant(store, clock, asked: list[str], given: list[str] | None) -> str:
    request_id = _ask(store, asked)
    store.decide(request_id, True, workspace_roots=given, caller=SUBJECT)
    clock.now += la.POLL_INTERVAL_SECS
    kind, location = store.authorize({**ASK, "request_id": request_id}, [], asked)
    assert kind == "redirect"
    code = parse_qs(urlsplit(location).query)["code"][0]
    return store.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)["grant_id"]


def _credential(grant_id: str) -> la.LocalCredential:
    return la.LocalCredential("notely-desktop", grant_id, frozenset(), "default")


def test_a_folder_is_given_only_when_the_owner_names_it(store, clock, folders):
    a, b = folders
    none_given = _grant(store, clock, [a, b], None)
    assert store.workspace_roots(none_given) == ()
    one_given = _grant(store, clock, [a, b], [a])
    assert store.workspace_roots(one_given) == (a,)
    assert conversations.workspace_roots(_credential(one_given)) == (a,)
    [row] = [g for g in store.grants() if g["grant_id"] == one_given]
    assert row["workspace_roots"] == [a]


def test_a_working_directory_in_a_given_folder_is_admitted(store, clock, folders):
    a, b = folders
    os.mkdir(os.path.join(a, "sub"))
    grant_id = _grant(store, clock, [a, b], [a])
    given = conversations.workspace_roots(_credential(grant_id))
    assert session_mounts.check_workspace(os.path.join(a, "sub"), given).workdir.endswith("sub")
    with pytest.raises(session_mounts.WorkspaceRefused) as refused:
        session_mounts.check_workspace(os.path.join(b), given)
    assert refused.value.code == "mount_outside_grant"


def test_the_owner_cannot_give_a_folder_the_app_did_not_ask_for(store, folders):
    a, b = folders
    request_id = _ask(store, [a])
    with pytest.raises(la.RootsNotRequested):
        store.decide(request_id, True, workspace_roots=[b], caller=SUBJECT)
    with pytest.raises(la.RootsNotRequested):
        store.decide(request_id, True, workspace_roots=[a, a], caller=SUBJECT)


@pytest.mark.parametrize(
    ("make", "code"),
    [
        (lambda base, home: os.path.join(base, "missing"), "mount_not_found"),
        (lambda base, home: _link(base), "mount_is_link"),
        (lambda base, home: home, "mount_forbidden"),
    ],
)
def test_a_folder_that_cannot_hold_a_conversation_is_refused_when_given(store, folders, make, code):
    base = os.path.dirname(folders[0])
    path = make(base, os.path.realpath(config_dir()))
    request_id = _ask(store, [path])
    with pytest.raises(roots.RootRefused) as refused:
        store.decide(request_id, True, workspace_roots=[path], caller=SUBJECT)
    assert refused.value.code == code
    # Nothing was answered: the owner may answer again.
    assert store.request(request_id)["status"] == "pending"


def _link(base: str) -> str:
    link = os.path.join(base, "link")
    make_dir_link(Path(link), Path(base, "proj-a"))
    return link


@pytest.mark.parametrize("bad", ["relative/path", "/a/../b", "/x" * 600])
def test_a_request_naming_a_bad_folder_is_sent_back(store, bad):
    kind, location = store.authorize(dict(ASK), [], [bad])
    assert kind == "redirect"
    assert parse_qs(urlsplit(location).query)["error"] == ["invalid_request"]


def test_a_folder_replaced_after_it_was_given_gives_nothing(store, clock, folders):
    a, b = folders
    grant_id = _grant(store, clock, [a, b], [a, b])
    os.rename(a, a + "-moved")  # rename-ok: moves a test folder no handle holds
    os.mkdir(a)
    assert store.workspace_roots(grant_id) == (b,)


def test_the_owner_may_drop_a_folder_and_never_add_one(store, clock, folders):
    a, b = folders
    grant_id = _grant(store, clock, [a, b], [a])
    with pytest.raises(la.RootsNotHeld):
        store.update(grant_id, pause=False, bots=None, workspace_roots=[a, b], caller=SUBJECT)
    view, _ = store.update(grant_id, pause=False, bots=None, workspace_roots=[], caller=SUBJECT)
    assert view["workspace_roots"] == []
    assert store.workspace_roots(grant_id) == ()


def test_a_revoked_grant_gives_no_folder(store, clock, folders):
    a, _b = folders
    grant_id = _grant(store, clock, [a], [a])
    store.revoke_grant(grant_id, caller=SUBJECT)
    assert store.workspace_roots(grant_id) == ()


def test_the_machine_owner_works_in_the_workspace_root(monkeypatch, folders):
    a, _b = folders
    monkeypatch.setenv("KIROCREW_WORKSPACE", a)
    assert conversations.workspace_roots(None) == (a,)


def test_another_kind_of_credential_gives_no_folder():
    assert conversations.workspace_roots(SimpleNamespace(kind="other", grant_id="g")) == ()


def test_a_folder_that_holds_the_apps_work_folders_is_refused(store, folders, monkeypatch):
    base = os.path.dirname(folders[0])
    monkeypatch.setenv("KIROCREW_WORKSPACE", base)
    for path in (base, os.path.join(base, "apps")):
        os.makedirs(path, exist_ok=True)
        request_id = _ask(store, [path])
        with pytest.raises(roots.RootRefused) as refused:
            store.decide(request_id, True, workspace_roots=[path], caller=SUBJECT)
        assert refused.value.code == "mount_forbidden"


def test_a_folder_that_is_a_kept_apart_folder_by_identity_is_refused(folders, tmp_path):
    """Two spellings of one folder (a case-insensitive volume) are judged as one."""
    kept = folders[0]
    alias = str(tmp_path / "alias")
    make_dir_link(Path(alias), Path(os.path.dirname(kept)))  # another spelling of the parent
    assert roots._holds_or_inside(os.path.join(alias, "proj-a"), kept)
    assert roots._holds_or_inside(alias, kept)
    assert roots._holds_or_inside(os.path.join(alias, "proj-a"), os.path.dirname(kept))
    assert not roots._holds_or_inside(folders[1], kept)


def test_dropping_another_folder_keeps_a_conversation_working(store, clock, folders):
    a, b = folders
    grant_id = _grant(store, clock, [a, b], [a, b])
    os.mkdir(os.path.join(a, "repo"))
    held = conversations.workspace_roots(_credential(grant_id))
    kept = session_mounts.check_workspace(os.path.join(a, "repo"), held)
    assert set(kept.roots) == {a, b}
    store.update(grant_id, pause=False, bots=None, workspace_roots=[a], caller=SUBJECT)
    now = conversations.workspace_roots(_credential(grant_id))
    assert session_mounts.recheck(kept, now).workdir == os.path.join(a, "repo")
    store.update(grant_id, pause=False, bots=None, workspace_roots=[], caller=SUBJECT)
    with pytest.raises(session_mounts.WorkspaceRefused) as gone:
        session_mounts.recheck(kept, conversations.workspace_roots(_credential(grant_id)))
    assert gone.value.code == "workspace_not_granted"


def test_a_turn_checks_against_the_roots_its_conversation_was_admitted_with(folders):
    a, _b = folders
    nested = os.path.join(a, "inner")
    os.mkdir(nested)
    os.mkdir(os.path.join(nested, "repo"))
    kept = session_mounts.check_workspace(os.path.join(nested, "repo"), [nested, a])
    again = session_mounts.recheck(kept, [nested, a])
    assert again.roots == kept.roots


def test_a_folder_the_moved_workspace_root_now_holds_gives_nothing(
    store, clock, folders, monkeypatch
):
    a, b = folders
    grant_id = _grant(store, clock, [a, b], [a, b])
    assert set(conversations.workspace_roots(_credential(grant_id))) == {a, b}
    monkeypatch.setenv("KIROCREW_WORKSPACE", a)
    os.makedirs(os.path.join(a, "apps"), exist_ok=True)
    assert conversations.workspace_roots(_credential(grant_id)) == (b,)


def test_engine_settings_in_the_outer_root_refuse_whatever_the_root_order(folders):
    a, _b = folders
    inner = os.path.join(a, "inner")
    os.makedirs(os.path.join(inner, "repo"))
    Path(a, ".mcp.json").write_text("{}", encoding="utf-8")
    for order in ([inner, a], [a, inner]):
        with pytest.raises(session_mounts.WorkspaceRefused) as refused:
            session_mounts.check_workspace(os.path.join(inner, "repo"), order)
        assert refused.value.code == "mount_forbidden"


def test_a_folder_replaced_while_a_turn_is_admitted_gives_nothing(
    store, clock, folders, monkeypatch
):
    a, _b = folders
    grant_id = _grant(store, clock, [a], [a])
    os.mkdir(os.path.join(a, "repo"))
    credential = _credential(grant_id)
    first = conversations.workspace_roots(credential)
    kept = session_mounts.check_workspace(os.path.join(a, "repo"), first)
    monkeypatch.setattr(conversations, "workspace_roots", lambda _credential: ())
    with pytest.raises(session_mounts.WorkspaceRefused) as refused:
        conversations.still_granted(kept, credential)
    assert refused.value.code == "workspace_not_granted"


def test_a_decision_giving_no_folder_does_not_read_the_workspace(store, monkeypatch):
    request_id = _ask(store, [])

    def unavailable() -> tuple[str, str]:
        raise OSError("the workspace volume is gone")

    monkeypatch.setattr(la, "_kept_apart", unavailable)
    store.decide(request_id, False, caller=SUBJECT)


def test_a_request_whose_folders_could_not_all_be_given_is_sent_back():
    base = os.path.join(os.path.abspath(os.sep), "w")
    many = [os.path.join(base, f"{i:02d}", "x" * 120) for i in range(20)]
    assert roots.requested(many[:10]) is not None
    assert roots.requested(many) is None

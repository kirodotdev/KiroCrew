"""The pre-resolved sensitive-path gates resolve a spelling that expansion changed.

``is_sensitive_resolved_path`` trusts the caller's ``realpath`` of the path as written. A
``$VAR`` or ``~`` in that path names another path, which can be a link into a protected
directory, so the gate has to resolve the expanded spelling itself.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.security import is_sensitive_resolved_path
from kiro_crew.testing.links import make_dir_link


@pytest.fixture
def home_with_link(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".aws").mkdir(parents=True)
    (home / ".aws" / "credentials").write_text("[default]\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    ws = tmp_path / "workspace"
    ws.mkdir()
    make_dir_link(ws / "dir-link", home / ".aws")
    monkeypatch.setenv("LINKDIR", str(ws / "dir-link"))
    return home, ws


def test_a_variable_that_names_a_link_into_a_protected_dir_is_refused(home_with_link) -> None:
    # The written path is not a real file, so a caller's realpath of it is itself.
    assert is_sensitive_resolved_path("$LINKDIR/credentials")
    assert is_sensitive_resolved_path("${LINKDIR}/credentials")


def test_a_variable_that_names_an_unprotected_dir_is_allowed(home_with_link, monkeypatch) -> None:
    _, ws = home_with_link
    (ws / "plain").mkdir()
    monkeypatch.setenv("PLAINDIR", str(ws / "plain"))
    assert not is_sensitive_resolved_path("$PLAINDIR/notes.txt")


def test_a_path_with_no_expansion_is_still_matched_as_given(home_with_link) -> None:
    home, ws = home_with_link
    assert is_sensitive_resolved_path(str(home / ".aws" / "credentials"))
    assert not is_sensitive_resolved_path(str(ws / "notes.txt"))


def test_a_caller_that_follows_no_link_keeps_the_lexical_match(home_with_link, monkeypatch) -> None:
    from kiro_crew.security import paths

    def _refuse(expanded: str, **_kwargs: bool):
        raise AssertionError("resolved " + expanded)

    monkeypatch.setattr(paths, "_resolved_spellings_inline", _refuse)
    assert not is_sensitive_resolved_path("$LINKDIR/credentials", follow_expansions=False)


def test_the_two_no_follow_callers_do_not_resolve_an_expansion(home_with_link, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import taskrunner
    from kiro_crew.security import paths

    def _refuse(expanded: str, **_kwargs: bool):
        raise AssertionError("resolved " + expanded)

    monkeypatch.setattr(paths, "_resolved_spellings_inline", _refuse)
    monkeypatch.setattr(taskrunner, "validate_file_path", lambda raw: None)
    assert taskrunner._validate_spec_path("$LINKDIR/credentials") == (None, "invalid_spec_path")

    # Path completion: a project, its walked directory and an entry each spelled with
    # ``$LINKDIR`` reach all three of its fences, and none of them resolves it.
    from kiro_crew.dashboard.handlers import files

    _, ws = home_with_link
    project = ws / "p$LINKDIR"
    (project / "$LINKDIR").mkdir(parents=True)
    (project / "$LINKDIR" / "$LINKDIR").write_text("x")
    status, _, rows = files._complete_path_listing(str(project), "./$LINKDIR/", "")
    assert status == "ok"
    assert [row["name"] for row in rows] == ["$LINKDIR"]

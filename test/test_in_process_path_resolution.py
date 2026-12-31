"""The ``in_process_path_resolution`` fixture keeps the sensitive-path gate and drops the pool.

A test that applies the fixture must still see a credential path refused, and must
not see an ordinary path refused because every ``mc-pathres`` child is busy. A test
marked ``real_path_resolver`` keeps the pool, saturation included.
"""

from __future__ import annotations

import pytest

from kiro_crew.security import paths, paths_resolver, paths_targets
from kiro_crew.testing.links import make_dir_link


def _saturated_child(*_args, **_kwargs):
    raise TimeoutError("no resolver child took the request")


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home folder holding ``.ssh`` and a project with one ordinary file."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_ed25519").write_text("key", encoding="utf-8")
    (home / "proj").mkdir()
    (home / "proj" / "notes.md").write_text("hello", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(paths_targets, "_home_targets_cache", {})
    monkeypatch.setattr(paths_resolver, "_child_request", _saturated_child)
    return home


@pytest.mark.usefixtures("in_process_path_resolution")
class TestInProcessResolution:
    def test_a_link_into_a_credential_folder_is_still_refused(self, home):
        make_dir_link(home / "proj" / "keys", home / ".ssh")
        assert paths.is_sensitive_path(str(home / "proj" / "keys" / "id_ed25519"))

    def test_a_saturated_pool_does_not_refuse_an_ordinary_file(self, home):
        assert not paths.is_sensitive_path(str(home / "proj" / "notes.md"))


@pytest.mark.real_path_resolver
@pytest.mark.usefixtures("in_process_path_resolution")
def test_the_marker_keeps_the_pool_and_its_refusal(home):
    assert paths.is_sensitive_path(str(home / "proj" / "notes.md"))

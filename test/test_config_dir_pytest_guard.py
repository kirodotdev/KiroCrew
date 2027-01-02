"""A pytest run that lost its isolation floor must not reach the account's data home.

``pytest --noconftest`` drops ``test/conftest.py`` and with it every redirect of
``HOME`` and ``KIROCREW_HOME``, so tests then write the operator's own config and
memory stores. The guard lives in ``config.paths`` because nothing under ``test/``
is guaranteed to be imported in such a run.
"""

from __future__ import annotations

import os

import pytest

from kiro_crew.config import paths

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the guard reads the POSIX passwd entry")


@pytest.fixture()
def account(tmp_path, monkeypatch):
    """Stand *tmp_path* in for the login account's home, with no override set."""
    monkeypatch.setattr(paths, "_account_home", lambda: tmp_path, raising=False)
    monkeypatch.setattr(paths, "_resolved_home", None)
    monkeypatch.setattr(paths, "_config_dir_memo", None)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    monkeypatch.setenv("PYTEST_VERSION", pytest.__version__)
    return tmp_path


def test_default_home_of_the_account_is_refused_before_anything_is_created(account):
    with pytest.raises(RuntimeError, match="--noconftest"):
        paths.config_dir()
    assert not (account / ".kiro").exists()


def test_override_naming_the_account_data_home_is_refused(account, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(account / ".kiro" / "crew"))
    with pytest.raises(RuntimeError, match="--noconftest"):
        paths.config_dir()
    assert not (account / ".kiro").exists()


def test_override_elsewhere_is_used(account, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(account / "scratch-home"))
    assert paths.config_dir() == (account / "scratch-home").resolve()


def test_redirected_home_is_used(account, monkeypatch):
    monkeypatch.setenv("HOME", str(account / "isolated"))
    assert paths.config_dir() == account / "isolated" / ".kiro" / "crew"


def test_outside_pytest_the_account_home_is_used(account, monkeypatch):
    monkeypatch.delenv("PYTEST_VERSION")
    assert paths.config_dir() == account / ".kiro" / "crew"

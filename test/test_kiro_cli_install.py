"""Whether this install used Kiro CLI, remembered once per data home.

A gateway start on an install with a saved ``kiro`` harness choice or Bot pin
creates ``kas/used-kiro-cli``, so the answer outlives a later save of another
harness. A fresh install records nothing. Every file is read through the per-test
data home and HOME.
"""

from __future__ import annotations

import json
import os

import pytest

from kiro_crew import kiro_cli_install


def _save(document: dict) -> None:
    from kiro_crew.config.loader import KiroCrewConfig, config_path

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    KiroCrewConfig.load()


@pytest.fixture
def home(monkeypatch, tmp_path):
    """HOME and kiro-cli's identity store inside the test's own directory."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(
        "kiro_crew.kiro_prerequisite.kiro_identity_store_path",
        lambda *_a, **_k: tmp_path / "kiro-cli" / "data.sqlite3",
    )
    return tmp_path


def _marker():
    return kiro_cli_install.kas_dir() / kiro_cli_install.MARKER_FILENAME


@pytest.mark.parametrize(
    "document",
    [
        {"agent": {"acp_backend": "kiro"}},
        {"agent": {"acp_backend": "kas"}, "agents": {"helper": {"acp_backend": "kiro"}}},
    ],
    ids=["saved-main-kiro", "bot-pinned-kiro"],
)
def test_a_kiro_cli_install_is_remembered_past_a_later_harness_save(home, document) -> None:
    _save(document)
    assert kiro_cli_install.remember() is True
    assert _marker().is_file()
    _save({"agent": {"acp_backend": "kas"}})
    assert kiro_cli_install.install_used_kiro_cli() is True
    assert kiro_cli_install.remember() is True


def test_a_fresh_install_records_nothing(home) -> None:
    _save({"agent": {"acp_backend": "kas"}})
    assert kiro_cli_install.remember() is False
    assert not os.path.lexists(_marker())
    assert kiro_cli_install.install_used_kiro_cli() is False


def test_without_a_marker_the_live_read_answers(home) -> None:
    _save({"agent": {"acp_backend": "kiro"}})
    assert kiro_cli_install.remembered() is False
    assert kiro_cli_install.install_used_kiro_cli() is True


def test_a_linked_kas_directory_is_refused(home) -> None:
    """A link at ``kas`` would let whoever planted it choose where the marker lands
    and plant one that turns the key on."""
    _save({"agent": {"acp_backend": "kiro"}})
    elsewhere = home / "elsewhere"
    elsewhere.mkdir()
    kas = kiro_cli_install.kas_dir()
    kas.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(elsewhere, kas, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create a directory symlink")
    assert kiro_cli_install.remember() is False
    assert list(elsewhere.iterdir()) == []
    (elsewhere / kiro_cli_install.MARKER_FILENAME).write_text("", encoding="utf-8")
    assert kiro_cli_install.remembered() is False

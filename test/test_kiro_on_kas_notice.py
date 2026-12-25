"""The two reads about a stored Kiro CLI pick, and that no bell note announces it.

The removal is told once, by the dashboard dialog (``kiro_cli_removed_notice``):
nothing at boot schedules a bell note for the same installs.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from kiro_crew import kiro_on_kas_notice as notice
from kiro_crew.agent_sdk import backend_install
from kiro_crew.agent_sdk import backends as registry
from kiro_crew.config import loader, loader_document

KAS = registry.ACP_BACKEND_KAS
KIRO = registry.ACP_BACKEND_KIRO


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(registry, "_baseline", {KIRO, KAS})
    monkeypatch.setattr(registry, "_selectable", {KIRO, KAS})
    monkeypatch.setattr(registry, "_host_unservable", {})
    return tmp_path


def _stored(monkeypatch, value: bool, *, bundle: bool = False) -> None:
    """Store a real ``config.json`` that holds the Kiro CLI pick, or a KAS one."""
    import json
    import tempfile
    from pathlib import Path

    from kiro_crew.config.loader import _invalidate_config_cache

    agent = {"acp_backend": "kiro" if value else "kas", "kas_bundle": bundle}
    path = Path(tempfile.mkdtemp(dir=loader.config_dir())) / "config.json"
    path.write_text(json.dumps({"agent": agent}), encoding="utf-8")
    monkeypatch.setattr(loader, "config_path", lambda: path)
    monkeypatch.setattr(loader_document, "acp_backend_stored_as_kiro", lambda: value)
    _invalidate_config_cache()


def test_the_panel_flag_reads_the_same_answer(home, monkeypatch):
    from kiro_crew.dashboard.handlers import acp_backend_status

    _stored(monkeypatch, True)
    assert acp_backend_status._kiro_selection_runs_on_kas() is True
    # KAS is the floor, so a host mark cannot take it away from the pick.
    registry.mark_backend_unservable(KAS, "too old")
    assert acp_backend_status._kiro_selection_runs_on_kas() is True


@pytest.mark.parametrize(
    ("installed", "restart_required", "offered"),
    [
        (backend_install.INSTALLED, False, True),
        # A probe that could not decide does not block a spawn either.
        (backend_install.UNKNOWN, False, True),
        (backend_install.MISSING, False, False),
        (backend_install.INSTALLED, True, False),
    ],
)
def test_kas_is_offered_when_installed_with_no_restart_pending(
    home, monkeypatch, installed, restart_required, offered
):
    state = backend_install.BackendInstallState(
        KAS, "kas", installed, restart_required=restart_required
    )
    monkeypatch.setattr(backend_install, "probe_backend", lambda backend: {KAS: state}[backend])
    assert notice.kas_backend_offered() is offered


def test_kas_is_not_offered_when_policy_denies_it(home, monkeypatch):
    state = backend_install.BackendInstallState(KAS, "kas", backend_install.INSTALLED)
    monkeypatch.setattr(backend_install, "probe_backend", lambda backend: {KAS: state}[backend])
    registry.apply_selectable_denials({KAS})
    assert notice.kas_backend_offered() is False


def test_the_panel_reply_carries_the_pick_flag_only(home, monkeypatch):
    """``GET /api/acp-backends`` carries the stored-pick flag and no kiro-cli probe."""
    import json

    from kiro_crew.dashboard.handlers import acp_backend_status as handler

    monkeypatch.setattr(handler, "_is_dashboard_owner", lambda _request: True)
    monkeypatch.setattr(handler, "_snapshot", lambda: [])
    monkeypatch.setattr(handler, "_crewmate_harness", lambda: None)

    def _body() -> dict:
        response = asyncio.run(handler.api_acp_backend_status(MagicMock()))
        return json.loads(response.text or "{}")

    _stored(monkeypatch, True)
    body = _body()
    assert body.get("kiro_selection_runs_on_kas") is True
    # No Kiro CLI row is left to drive, so no kiro-cli probe answer is sent.
    assert "kiro_cli_runs_on_kas" not in body


def test_no_offer_when_the_overlay_owns_the_pick(home, monkeypatch):
    """The panel writes config.json; an overlay-owned pick would not change."""
    _stored(monkeypatch, True)
    monkeypatch.setattr(loader_document, "acp_backend_overlay_owned", lambda: True)
    assert notice.kiro_selection_runs_on_kas() is False


def test_the_overlay_check_reads_config_local(tmp_path, monkeypatch):
    import json

    local = tmp_path / "config.local.json"
    monkeypatch.setattr(loader, "config_local_path", lambda: local)
    assert loader_document.acp_backend_overlay_owned() is False
    local.write_text(json.dumps({"agent": {"streaming": False}}), encoding="utf-8")
    assert loader_document.acp_backend_overlay_owned() is False
    local.write_text(json.dumps({"agent": {"acp_backend": "kiro"}}), encoding="utf-8")
    assert loader_document.acp_backend_overlay_owned() is True


def test_the_removal_has_no_bell_note() -> None:
    """The dialog is the one announcement: no bell-note path is left to schedule."""
    import inspect

    from kiro_crew.slack.gateway_runtime import service_boot

    for name in ("schedule", "prepare_note", "deliver_when_floor_lands", "MARKER_FILENAME"):
        assert not hasattr(notice, name), name
    assert "kiro_on_kas_notice" not in inspect.getsource(service_boot)

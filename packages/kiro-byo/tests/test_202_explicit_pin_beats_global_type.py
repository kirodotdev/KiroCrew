"""Regression guard (block 2): an EXPLICIT concrete model pin always beats the
global Type; the global Type is applied only for "auto"/inherit.

Context: the user report was "Bot pinned MiMo-V2.6-Pro but ran Flash". An
end-to-end audit of the 0.14-adapted source found the routing already correct at
every entry point -- the symptom was block-1's chip showing the internal Type wire
id, not a routing override. These assertions pin that correct behaviour so a
future change to Type parsing in acp_server / mode_router cannot silently let a
global Type override an explicit pin.

Covered paths:
  * session/set_config_option and the legacy session/set_model picker
    (both call _set_model) from a session that currently sits on a Type.
  * the background / subagent pin via BACKGROUND_MODEL_META.
  * "auto" still maps to the global Type (the one case the Type MUST win).

Fully offline: no provider is contacted; the base_url is deliberately invalid.
"""
from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest

from kiro_byo import mode_plugin_install
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.agent_projection import AgentProjection
from kiro_byo.config import load_catalog_config
from kiro_byo.host.crew_linkage import BACKGROUND_MODEL_META, explicit_background_model
from kiro_byo.paths import use_app_home
from kiro_byo.protocol import type_selection_id
from kiro_byo.models.provider_admin import set_mode_selection

PRO = "MiMo-V2.6-Pro"
FLASH = "MiMo-V2.6-Flash"
PRO_ID = "mimo-v2.6-pro"
FLASH_ID = "mimo-v2.6-flash"


def _archive(name: str) -> bytes:
    # Rebuild the real data-only Mode ZIP from the independent plugin source,
    # exactly as test_183 does, so the seven-form contract is genuine.
    source = Path(__file__).resolve().parents[2]
    stream = BytesIO()
    with ZipFile(stream, "w") as z:
        for leaf in ("manifest.json", "policy.json"):
            z.writestr(leaf, (source / name / leaf).read_bytes())
    return stream.getvalue()


def _install_tiga_multi(tmp_path: Path):
    """Two concrete models (Pro, Flash) under a Tiga/multi global Type."""
    path = tmp_path / "config" / "providers.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = {
        "mode": {"id": "core", "type": "auto"},
        "providers": [{
            "id": "p", "name": "P", "type": "openai-compatible",
            "base_url": "https://example.invalid/v1",
            "models": [{"id": PRO_ID, "name": PRO}, {"id": FLASH_ID, "name": FLASH}],
        }],
    }
    path.write_text(json.dumps(raw), encoding="utf-8")
    mode_plugin_install.install("tiga", _archive("Tiga"))
    set_mode_selection("multi", "tiga")
    config = load_catalog_config()
    assert (config.mode_pack, config.mode_type) == ("tiga", "multi")
    return config


def _server():
    server = object.__new__(AcpServer)
    server._runtime_event = lambda *a, **kw: None
    server._normalize_session_reasoning = lambda *a, **kw: None
    return server


def _resolved_id(server, config, session):
    rm = server._resolved_model(config, session)
    return rm[1].model_id if rm else None


def test_interactive_pin_from_type_state_is_not_overridden_by_global_type(tmp_path):
    with use_app_home(tmp_path):
        config = _install_tiga_multi(tmp_path)
        server = _server()
        # Session is currently sitting on the global Type.
        session = Session(session_id="s", cwd="", model=type_selection_id("tiga", "multi"),
                          agent=AgentProjection(agent_id="ordinary"), effort="")

        # The concrete pin is advertised to the host (so Crew's resolver finds it
        # and never silently inherits the session default).
        catalogue = AcpServer.models_payload(session.model, config, include_types=True)
        advertised = [row["modelId"] for row in catalogue["availableModels"]]
        assert PRO in advertised and FLASH in advertised

        # Switching to the concrete pin (the _set_model path that both
        # session/set_config_option and session/set_model drive) wins.
        assert server._set_model(session, config, PRO, source="user_set_config") is True
        assert session.model == PRO
        assert session.selection_kind == "concrete"
        resolved = _resolved_id(server, config, session)
        assert resolved == PRO_ID
        assert resolved != FLASH_ID  # explicitly NOT the Flash a Type would route to


def test_auto_still_maps_to_global_type(tmp_path):
    # The one case the Type MUST win: an explicit "auto"/inherit request.
    with use_app_home(tmp_path):
        config = _install_tiga_multi(tmp_path)
        server = _server()
        session = Session(session_id="s", cwd="", model=PRO,
                          agent=AgentProjection(agent_id="ordinary"), effort="")
        assert server._set_model(session, config, "auto", source="user_set_config") is True
        assert session.model == type_selection_id("tiga", "multi")
        assert session.selection_kind == "type"


def test_background_subagent_explicit_pin_beats_global_type(tmp_path):
    with use_app_home(tmp_path):
        config = _install_tiga_multi(tmp_path)
        server = _server()

        # The hint is read from top-level _meta (the Crew session_meta shape).
        params = {"_meta": {"kiro": {}, BACKGROUND_MODEL_META: PRO}}
        assert AcpServer._background_model_hint(params) == PRO
        assert explicit_background_model(PRO) == PRO

        # A background role materializes the explicit pin as one concrete model,
        # never a Type that would route to Flash.
        resolved, decision = AcpServer._background_model_selection(
            config, PRO, use_runtime_evidence=False)
        assert resolved is not None
        _provider, model = resolved
        assert model.model_id == PRO_ID
        assert model.model_id != FLASH_ID
        assert decision is None  # a concrete pin is not a Type routing decision

        # And the same pin applied through _set_model on a background session.
        session = Session(session_id="bg", cwd="", model="",
                          agent=AgentProjection(agent_id="kirocrew-lite"), effort="")
        assert server._is_kirocrew_background_session(session) is True
        assert server._set_model(session, config, PRO, source="host_session_new") is True
        assert session.selection_kind == "concrete"
        assert _resolved_id(server, config, session) == PRO_ID

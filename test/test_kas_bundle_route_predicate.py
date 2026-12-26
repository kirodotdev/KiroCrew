"""Every reader of "does a KAS spawn take Crew's own engine" answers from the backend.

Every KAS spawn runs Crew's own engine (``acp/kas_route.py``), so
``kas_bundle_route`` (and the readiness gate through it) and the sign-in owner
answer from the backend alone; the install probe and a ``?backend=kas`` model list
answer True, because they describe KAS whatever the default backend is. A saved
``agent.kas_bundle`` moves none of them, and none asks ``kas_route``, which fails
here.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew import crewmate_harness
from kiro_crew.agent_sdk import backend_install, kas_bundle
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.auth import bridge, whoami
from kiro_crew.kiro_prerequisite_service import KiroPrerequisiteService


@pytest.mark.parametrize("saved", [True, False], ids=["saved-on", "saved-off"])
@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_KIRO])
def test_every_reader_answers_from_the_backend_alone(monkeypatch, backend, saved):
    agent = SimpleNamespace(acp_backend=backend, kas_bundle=saved)
    config = SimpleNamespace(agent=agent)
    monkeypatch.setattr("kiro_crew.config.KiroCrewConfig.load", lambda: config)
    monkeypatch.setattr(kas_bundle, "kas_route", lambda: pytest.fail("route rule re-spelled"))
    monkeypatch.setattr(bridge, "vault_holds_identity", lambda: False)

    on_kas = backend == ACP_BACKEND_KAS
    assert kas_bundle.kas_spawn_takes_bundle(agent) is True
    assert kas_bundle.kas_bundle_route() is on_kas
    assert KiroPrerequisiteService._kas_bundle_route() is on_kas
    assert whoami.agent_owns_sign_in(agent) is True
    assert backend_install._kas_bundle_route() is True
    asked = crewmate_harness.models_route(config, {"backend": ACP_BACKEND_KAS})
    assert asked == (ACP_BACKEND_KAS, True)

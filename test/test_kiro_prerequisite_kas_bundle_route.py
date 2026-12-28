"""The readiness gate's bundle-route check is the shared predicate, with the same answers.

``KiroPrerequisiteService._kas_bundle_route`` delegates to
``agent_sdk.kas_bundle.kas_bundle_route``: the backend is KAS. Every KAS spawn runs
Kiro Crew's own engine (``acp/kas_route.py``), so a saved ``agent.kas_bundle`` is
ignored and changes no answer.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.kiro_prerequisite_service import KiroPrerequisiteService

_BAD_CONFIG = object()


def _pin_config(monkeypatch: pytest.MonkeyPatch, config: object) -> None:
    def _load() -> object:
        if config is _BAD_CONFIG:
            raise ValueError("unreadable config")
        return config

    monkeypatch.setattr("kiro_crew.config.KiroCrewConfig.load", _load)


def _config(backend: str, kas_bundle: bool) -> SimpleNamespace:
    return SimpleNamespace(agent=SimpleNamespace(acp_backend=backend, kas_bundle=kas_bundle))


@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_KIRO])
def test_an_unreadable_config_reads_as_no_engine_route(monkeypatch, backend):
    _pin_config(monkeypatch, _BAD_CONFIG)

    assert KiroPrerequisiteService._kas_bundle_route() is False
    assert (backend == ACP_BACKEND_KAS and KiroPrerequisiteService._kas_bundle_route()) is False


@pytest.mark.parametrize(
    ("backend", "kas_bundle", "expected"),
    [
        (ACP_BACKEND_KAS, True, True),
        # A saved agent.kas_bundle off selects no kiro-cli relay.
        (ACP_BACKEND_KAS, False, True),
        (ACP_BACKEND_KIRO, True, False),
        (ACP_BACKEND_KIRO, False, False),
    ],
)
def test_the_helper_is_the_shared_backend_predicate(monkeypatch, backend, kas_bundle, expected):
    from kiro_crew.agent_sdk import kas_bundle as kas_bundle_mod

    _pin_config(monkeypatch, _config(backend, kas_bundle))

    assert KiroPrerequisiteService._kas_bundle_route() is expected
    assert kas_bundle_mod.kas_bundle_route() is expected

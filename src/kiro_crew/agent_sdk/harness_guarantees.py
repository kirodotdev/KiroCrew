"""Harness guarantees and their claims, through the agent-backend boundary.

The guarantee enum, the claim registry and the ``spec_not_bounded`` rules live in
``providers.mirrors`` (:mod:`~kiro_crew.providers.mirrors.registry`,
:mod:`~kiro_crew.providers.mirrors.guarantee_spec`). Application code -- a required
app run (:mod:`kiro_crew.required_harness`) and the manifest grant
(:mod:`kiro_crew.apps.harness_requirements`) -- reads them here, so the boundary gate
sees one surface. Only plain data crosses: guarantee names, routes, version floors,
rule ids and the engine tag names a spec's ``tools`` rows may carry.
"""

from __future__ import annotations

from kiro_crew.providers.mirrors.guarantee_spec import (
    ENGINE_TAG_NAMES,
    claim_row_limits,
    spec_not_bounded_rules,
)
from kiro_crew.providers.mirrors.registry import (
    ROUTE_BUNDLE,
    ROUTE_DEFAULT,
    ROUTE_RELAY,
    GuaranteeClaim,
    HarnessGuarantee,
    guarantee_claim,
    pick_required_backend,
)

__all__ = [
    "ENGINE_TAG_NAMES",
    "ROUTE_BUNDLE",
    "ROUTE_DEFAULT",
    "ROUTE_RELAY",
    "GuaranteeClaim",
    "HarnessGuarantee",
    "claim_row_limits",
    "guarantee_claim",
    "pick_required_backend",
    "spec_not_bounded_rules",
]

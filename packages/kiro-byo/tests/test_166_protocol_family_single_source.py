"""Installed transport inventory and ability-drawer tool-wire coherence.

Purely local checks: no provider discovery, credential loading or paid calls.
"""

from kiro_byo.config import _ALLOWED_TRANSPORTS
from kiro_byo.providers.registry import _ADAPTERS
from kiro_byo.providers.protocol_families import protocol_family
from kiro_byo.providers.feature_contracts import feature_contracts


def test_every_configured_transport_has_an_installed_adapter_and_family():
    assert set(_ADAPTERS) == set(_ALLOWED_TRANSPORTS)
    for transport in sorted(_ALLOWED_TRANSPORTS):
        assert protocol_family(transport) is not None, transport


def test_tool_wire_shape_is_owned_by_protocol_family_not_a_second_table():
    for transport in sorted(_ALLOWED_TRANSPORTS):
        family = protocol_family(transport)
        assert family is not None
        assert family.tool_request_shape  # one installed family fact
        ui = feature_contracts(transport, None)
        assert ui["tool_calling"]["parameter"] == family.tool_request_shape
        assert ui["tool_calling"]["state"] == "encodable"
        assert ui["tool_calling"]["deployment_verified"] is False
    assert protocol_family("not-installed") is None
    unknown = feature_contracts("not-installed", None)
    assert unknown["tool_calling"]["state"] == "unknown"

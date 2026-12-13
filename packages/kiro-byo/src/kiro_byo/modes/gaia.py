"""Gaia: four integration-oriented policies, shared governed execution."""
from .contracts import BuiltinMode

MODE = BuiltinMode(id="gaia", policy_filename="gaia.json", type_ids=("v1", "v2", "sv", "ssv"), default_type="v1", enabled=True)

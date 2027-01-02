"""With the Runtime Fabric on, a clamp the served help declares is the loader's clamp.

Main's ``test_config_overload_keys.test_a_declared_clamp_is_the_loader_clamp`` reads
each ceiling from the dataclass field's help, which is main's text. With the fabric on,
the help a person reads for some keys is the fabric's (``schema._served_help``, from
each section's ``config/<module>_fabric.py`` ``HELP`` table), and the loader clamps to
the fabric's bounds. This is that test's on twin: for every key whose served help names
a clamp, the loader holds a value at each end and in the middle and pulls one far
outside back inside. Off, main's test is the statement, so nothing is added off.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from test_config_overload_keys import _CLAMP_RE, _FLOOR_COMPANIONS, _loaded

from kiro_crew.config import (
    integration_sections_fabric,
    sections_agent_fabric,
    sections_dashboard_fabric,
    sections_limits_fabric,
    sections_session_fabric,
    service_sections_fabric,
)
from kiro_crew.config.loader import KiroCrewConfig

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_HELP_TABLES = (
    integration_sections_fabric,
    sections_agent_fabric,
    sections_dashboard_fabric,
    sections_limits_fabric,
    sections_session_fabric,
    service_sections_fabric,
)


def _field(section: str, name: str) -> dataclasses.Field | None:
    holder = getattr(KiroCrewConfig(), section, None)
    if holder is None or not dataclasses.is_dataclass(holder):
        return None
    return next((f for f in dataclasses.fields(holder) if f.name == name), None)


def _served_clamps() -> list[tuple[str, str, float, float]]:
    out = []
    for module in _HELP_TABLES:
        for path, text in module.HELP.items():
            parts = path.split(".")
            m = _CLAMP_RE.search(str(text))
            if len(parts) != 2 or not m:
                continue
            field = _field(*parts)
            numeric = field is not None and isinstance(field.default, (int, float))
            if numeric and not isinstance(field.default, bool):
                out.append((parts[0], parts[1], float(m.group(1)), float(m.group(2))))
    return out


_CLAMPS = _served_clamps()


def test_the_served_clamp_inventory_is_not_empty() -> None:
    assert ("agent", "chat_runtime_sharing_max_sessions", 0.0, 512.0) in _CLAMPS


def test_the_help_tables_are_the_help_the_schema_serves_on() -> None:
    from kiro_crew.config.schema import SCHEMA_REGISTRY, _served_help

    tables = {path: text for module in _HELP_TABLES for path, text in module.HELP.items()}
    served = {e.path: _served_help(e) for e in SCHEMA_REGISTRY if e.path in tables}
    assert served == tables


@pytest.mark.parametrize(
    "section,name,lo,hi", _CLAMPS, ids=[f"{s}-{n}" for s, n, _lo, _hi in _CLAMPS]
)
def test_on_a_served_clamp_is_the_loader_clamp(
    section: str, name: str, lo: float, hi: float, tmp_path: Path
) -> None:
    field = _field(section, name)
    assert field is not None
    kind = type(field.default)
    companions = _FLOOR_COMPANIONS.get(name, {})
    for value in (kind(lo), kind(hi), kind((lo + hi) / 2)):
        cfg = _loaded(tmp_path, {section: {**companions, name: value}})
        got = getattr(getattr(cfg, section), name)
        assert got == pytest.approx(value), f"{name}={value!r} loaded as {got!r}"
    absurd = kind(hi * 1000 + 12345)
    got = getattr(getattr(_loaded(tmp_path, {section: {name: absurd}}), section), name)
    assert got <= hi, f"{name} loaded {got!r} above its served ceiling {hi!r}"
    below = kind(lo - 1000)
    cfg = _loaded(tmp_path, {section: {**companions, name: below}})
    got = getattr(getattr(cfg, section), name)
    assert got >= lo, f"{name} loaded {got!r} below its served floor {lo!r}"

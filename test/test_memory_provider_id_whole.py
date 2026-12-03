"""Memory provider ids, routes, pages and bench parts are judged whole.

Each pattern ends in ``$``, which also matches just before a final newline, so
every check of one uses ``fullmatch``: a declared value followed by a newline is
refused like any other malformed value.
"""

from __future__ import annotations

import pytest

from kiro_crew.apps.manifest import AppManifest
from kiro_crew.memory_provider import contract

NEWLINE = chr(10)


def _errors(provider: dict[str, str]) -> list[str]:
    manifest = AppManifest.from_dict(
        {
            "name": "memory-fixture",
            "version": "1.0.0",
            "displayName": "Fixture",
            "description": "d",
            "backend": {"entryPoint": "backend/server.py", "healthCheck": "/health"},
            "contributes": {"memoryProviders": [provider]},
        }
    )
    return [e for e in manifest.validate() if "memoryProviders" in e]


def test_a_well_formed_declaration_is_accepted() -> None:
    good = {"id": "fixture", "displayName": "F", "route": "/memory-provider"}
    assert _errors({**good, "settingsPage": "/settings"}) == []


@pytest.mark.parametrize(
    "field, value, needle",
    [
        ("id", "fixture" + NEWLINE, ".id must match"),
        ("route", "/memory-provider" + NEWLINE, "plain path"),
        ("settingsPage", "/settings" + NEWLINE, "page path"),
    ],
)
def test_a_declared_value_with_a_trailing_newline_refuses_the_install(
    field: str, value: str, needle: str
) -> None:
    good = {"id": "fixture", "displayName": "F", "route": "/memory-provider"}
    errors = _errors({**good, field: value})
    assert any(needle in e for e in errors), errors


@pytest.mark.parametrize("run, unit", [("r_1" + NEWLINE, "u"), ("r_1", "lme-0042" + NEWLINE)])
def test_a_bench_part_with_a_trailing_newline_names_no_store(run: str, unit: str) -> None:
    with pytest.raises(ValueError):
        contract.bench_scope(run, unit)

"""What the chat's run-location picker says about a server pool's machines."""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.connected_servers import pool_choices

SERVER = {"id": "ps-0123456789ab", "name": "Corp"}
MAC = {"arch": "arm64", "os": "macos", "os_version": "15.6", "cpu": 10, "memory_gb": 32}
LINUX = {"arch": "x86_64", "os": "linux", "os_version": "6.8", "cpu": 16, "memory_gb": 64}


@pytest.mark.parametrize(
    ("facts", "shown"),
    [
        ([MAC], "arm64 · macOS 15.6 · 10 CPU · 32 GB"),
        ([MAC, LINUX], "arm64 · macOS, x86_64 · Linux"),
        ([MAC, LINUX, {**LINUX, "os_version": "6.1"}], "arm64 · macOS, x86_64 · Linux"),
        ([LINUX, {**LINUX, "gpu": 1}], "x86_64 · Linux"),
        ([MAC, {}, None], "arm64 · macOS 15.6 · 10 CPU · 32 GB"),
        ([], ""),
    ],
)
def test_a_choice_names_every_kind_of_machine_it_covers(facts: list[Any], shown: str) -> None:
    pool = {"id": "p-1", "name": "Default", "targets": [{"facts": f} for f in facts]}
    row = pool_choices.pool_row(SERVER, pool)
    assert row is not None and row["machines"] == shown

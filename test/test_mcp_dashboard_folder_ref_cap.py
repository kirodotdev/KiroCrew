"""An oversized folder path is refused before the resolver does any per-run work.

The prefix resolver tries every run of a path's segments as one folder name
(a name may hold ``/``), so its work grows with the square of the path. A real
sidebar path is a few short segments; an agent-sent huge one must not stall the
dashboard MCP server.
"""

from __future__ import annotations

import pytest

from kiro_crew import mcp_dashboard
from kiro_crew import mcp_dashboard_references as refs

# The caps the refusal names: far past any real sidebar path.
_SEGMENTS = 64
_CHARS = 2048


def _chain(depth: int) -> list[dict]:
    """Folders ``s0 > s1 > ... > s<depth-1>``, each the parent of the next."""
    return [
        {"id": f"{i + 1:012x}", "name": f"s{i}", "parent_id": f"{i:012x}" if i else ""}
        for i in range(depth)
    ]


@pytest.mark.parametrize("depth", [1, 6, _SEGMENTS])
def test_a_folder_path_up_to_the_cap_resolves(depth: int) -> None:
    ref = "/".join(f"s{i}" for i in range(depth))
    assert refs._resolve_chat_folder_ref(ref, _chain(depth), create_missing=False) == (
        f"{depth:012x}",
        [],
        None,
    )


@pytest.mark.parametrize(
    "ref",
    [
        "/".join(["s0"] * (_SEGMENTS + 1)),
        "s0/" + "x" * _CHARS,
    ],
    ids=["too-many-segments", "too-many-chars"],
)
def test_an_oversized_folder_path_is_refused(ref: str) -> None:
    fid, created, err = refs._resolve_chat_folder_ref(ref, _chain(1), create_missing=True)
    assert (fid, created) == ("", [])
    assert err is not None and err.startswith("folder path too long")


def test_a_huge_path_is_refused_without_the_per_run_work(monkeypatch) -> None:
    handed: list[int] = []
    real = refs.redact

    def counting(text: str) -> str:
        handed.append(len(text))
        return real(text)

    monkeypatch.setattr(mcp_dashboard, "redact", counting)
    ref = "/".join(["s0"] * 2000)
    _fid, _created, err = refs._resolve_chat_folder_ref(ref, _chain(1), create_missing=False)
    assert err is not None and err.startswith("folder path too long")
    assert sum(handed) <= len(ref)

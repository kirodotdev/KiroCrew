"""``build_spec`` keeps an ``allowedTools`` grant that a ``tools`` entry surely carries.

A crew whose ``tools`` is ``*``, ``@builtin`` or a whole ``@server`` keeps the grants it
names under it. A grant for a tool the bundle does not carry is still dropped, and a
grant that is itself a pattern stays only as an exact ``tools`` entry.
"""

from __future__ import annotations

import os
import pathlib

import pytest

from .test_producer import load_build, make_crew

pytestmark = pytest.mark.skipif(os.name != "posix", reason="the builder's fixtures are POSIX")

_SRV = {"srv": {"command": "srv-bin"}}


def _granted(tmp_path: pathlib.Path, tools: list, allowed: list, keep: set[str]) -> list:
    mod = load_build()
    home = make_crew(tmp_path / "home", tools=tools, allowed_tools=allowed, mcp_servers=dict(_SRV))
    crew = mod.resolve_crew("frontdesk", home)
    spec = mod.read_agent_spec(crew)
    return mod.build_spec(crew, spec, keep, crew.agent_spec_path.parent).spec["allowedTools"]


@pytest.mark.parametrize(
    ("tools", "allowed", "kept"),
    [
        (["*"], ["fs_read", "@srv/x"], ["@srv/x", "fs_read"]),
        (["@builtin"], ["fs_read", "@srv/x"], ["fs_read"]),
        (["@srv"], ["@srv/x", "fs_read"], ["@srv/x"]),
        (["@srv/get_*"], ["@srv/get_one", "@srv/put_one"], []),
        (["fs_read"], ["fs_read", "fs_write"], ["fs_read"]),
        (["*"], ["@srv/*", "fs_*"], []),
        (["@srv/*"], ["@srv/*"], ["@srv/*"]),
        (["@builtin"], ["{fs_read,@srv/x}", "!x", "a\\b", ""], []),
        (["*"], ["@undeclared/x", "@SRV/x", "@builtin/fs_read"], ["@builtin/fs_read"]),
    ],
)
def test_a_grant_a_tools_entry_carries_is_kept(
    tmp_path: pathlib.Path, tools: list, allowed: list, kept: list
) -> None:
    assert _granted(tmp_path, tools, allowed, {"srv"}) == kept


def test_a_grant_for_a_server_curation_removed_is_dropped_under_a_wildcard(
    tmp_path: pathlib.Path,
) -> None:
    assert _granted(tmp_path, ["*"], ["@srv/x", "\\@srv/x", "fs_read"], set()) == ["fs_read"]

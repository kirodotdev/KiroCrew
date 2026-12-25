"""A crew bundle keeps an ``allowedTools`` grant for every tool its ``tools`` mounts.

``build_spec`` kept a grant only when the identical string was also in ``tools``, so a
grant on a server the bundle mounts whole (``@gitsrv/status`` under ``@gitsrv``) or any
grant under ``*`` was dropped, and the documented ``"tools": "*"`` was refused.
"""

from __future__ import annotations

import os
import pathlib

import pytest

from .test_producer import load_build, make_crew

_posix_only = pytest.mark.skipif(
    os.name != "posix",
    reason="the crew bundle builder is POSIX-only; guarded off on platforms without an "
    "atomic no-follow primitive (Windows). See the POSIX-only entry guard.",
)

_SERVER = {
    "gitsrv": {"command": "/usr/local/bin/gitsrv", "args": []},
    "other": {"command": "/usr/local/bin/other", "args": []},
}


def _built(tmp_path: pathlib.Path, tools, allowed, selected=frozenset({"gitsrv"})) -> dict:
    mod = load_build()
    home = make_crew(tmp_path / "home", tools=tools, allowed_tools=allowed, mcp_servers=_SERVER)
    crew = mod.resolve_crew("frontdesk", home)
    spec = mod.read_agent_spec(crew)
    return mod.build_spec(crew, spec, set(selected), crew.agent_spec_path.parent).spec


@_posix_only
@pytest.mark.parametrize("mount", ["@gitsrv", "@gitsrv/", "@gitsrv/*"])
def test_a_grant_on_a_server_mounted_whole_is_kept(tmp_path, mount) -> None:
    spec = _built(tmp_path, [mount], ["@gitsrv/status", "@gitsrv/*"])
    assert spec["allowedTools"] == ["@gitsrv/*", "@gitsrv/status"]


@_posix_only
def test_every_grant_is_kept_under_a_star_entry(tmp_path) -> None:
    spec = _built(tmp_path, ["*"], ["@gitsrv/status", "web_fetch"])
    assert spec["allowedTools"] == ["@gitsrv/status", "web_fetch"]


@_posix_only
def test_the_whole_value_star_is_accepted_and_keeps_every_grant(tmp_path) -> None:
    spec = _built(tmp_path, "*", ["@gitsrv/status", "web_fetch"])
    assert spec["tools"] == ["*"]
    assert spec["allowedTools"] == ["@gitsrv/status", "web_fetch"]


@_posix_only
def test_a_grant_the_bundle_does_not_carry_is_still_dropped(tmp_path) -> None:
    # Controls, as on main: one action mounted does not carry its server's others,
    # and a server left out of the bundle carries nothing.
    assert (
        _built(tmp_path / "a", ["@gitsrv/status"], ["@gitsrv/push", "@gitsrv"])["allowedTools"]
        == []
    )
    assert (
        _built(tmp_path / "b", ["@gitsrv"], ["@gitsrv/status"], selected=frozenset())[
            "allowedTools"
        ]
        == []
    )


@_posix_only
@pytest.mark.parametrize("tools", [["*"], "*"], ids=["star-entry", "star-value"])
def test_under_star_a_grant_on_a_server_left_out_or_not_shipped_is_dropped(tmp_path, tools) -> None:
    # `*` mounts what the bundle ships: a grant on `other` (declared, not selected)
    # or on a server the spec never declared is dropped, a built-in one is kept.
    spec = _built(tmp_path, tools, ["@other/push", "@elsewhere/x", "@builtin/fs_read"])
    assert spec["allowedTools"] == ["@builtin/fs_read"]


@_posix_only
def test_a_bare_built_in_grant_under_the_builtin_group_is_kept(tmp_path) -> None:
    spec = _built(tmp_path, ["@builtin"], ["web_fetch", "@builtin/fs_read"])
    assert spec["allowedTools"] == ["@builtin/fs_read", "web_fetch"]


@_posix_only
def test_a_per_tool_grant_on_a_mounted_server_the_bundle_does_not_ship_is_dropped(
    tmp_path,
) -> None:
    # `@kirocrew-core` is mounted but not shipped: the deploy host would supply it.
    spec = _built(tmp_path, ["@kirocrew-core"], ["@kirocrew-core/skill_search"])
    assert spec["allowedTools"] == []


@_posix_only
@pytest.mark.parametrize("tools", [["@builtin", "@kirocrew-core"], ["*", "@builtin"]])
def test_a_bare_pattern_grant_is_kept_only_where_main_keeps_it(tmp_path, tools) -> None:
    # A bare `*` or `web_*` reaches tools of servers the bundle does not ship: kept only
    # as a literal `tools` entry, as on main.
    spec = _built(tmp_path, tools, ["*", "web_*", "web_fetch"])
    expected = ["*", "web_fetch"] if "*" in tools else ["web_fetch"]
    assert spec["allowedTools"] == expected

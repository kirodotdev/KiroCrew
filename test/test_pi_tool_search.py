"""``agent.tool_search`` on pi: which servers the MCP handoff defers, and how.

pi reads a server's ``exposure`` from the handoff Crew writes (``acp.harness.pi``);
``deferred`` keeps its tools undeclared until pi's own ``tool_search`` loads them.
These cases pin the host half: the threshold, the never-defer set, the
``toolExposure`` hot tools, and the fall-back to all-direct. The handoff's
envelope and seal are ``test_acp_pi_crew_tools.py``'s.
"""

from __future__ import annotations

import base64
import json

import pytest

from kiro_crew.acp.harness import pi as pi_mod
from kiro_crew.agent_sdk.tool_search import ToolSearchSettings, tool_search_threshold_crossed
from kiro_crew.config.sections import AgentConfig, coerce_tool_search_direct_tools

NONCE = "0123456789abcdef" * 2
KEY = bytes(range(32))
ON = ToolSearchSettings(enabled=True)  # kiro-cli's 5% / 50,000-token floor

#: 101 tools x 500 tokens = 50,500: one tool over the 50,000-token floor.
BIG = [f"t{i}" for i in range(101)]
#: 100 tools x 500 = 50,000: on the floor, which is not over it.
AT_FLOOR = [f"t{i}" for i in range(100)]


def _element(name: str) -> dict:
    return {"name": name, "type": "stdio", "command": "/bin/srv", "args": [], "env": []}


def _servers(elements, **kwargs) -> dict:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    payload, _ = pi_mod.pi_mcp_handoff_payload(elements, NONCE, KEY, **kwargs)
    body = json.loads(payload)
    plain = AESGCM(KEY).decrypt(
        base64.b64decode(body["iv"]), base64.b64decode(body["sealed"]), NONCE.encode()
    )
    return json.loads(plain)["servers"]


def _deferred(
    tools_by_server: dict, settings: ToolSearchSettings | None = ON, **kwargs
) -> frozenset[str]:
    return pi_mod.pi_mcp_deferred_servers(
        list(tools_by_server), settings, tool_names=tools_by_server.get, **kwargs
    )


class TestTheThreshold:
    @pytest.mark.parametrize(
        ("tokens", "window", "crossed"),
        [
            (50_000, None, False),  # equal to min_tokens is not over it
            (50_001, None, True),
            (10_000, 200_000, False),  # 5% of 200k is 10,000: equal, not over
            (10_001, 200_000, True),
            (10_001, None, False),  # no window known: the percentage is not judged
        ],
    )
    def test_either_floor_exceeded_defers(self, tokens, window, crossed) -> None:
        assert tool_search_threshold_crossed(tokens, ON, context_tokens=window) is crossed

    def test_zero_and_zero_defers_always(self) -> None:
        always = ToolSearchSettings(enabled=True, min_pct=0, min_tokens=0)
        assert tool_search_threshold_crossed(0, always) is True


class TestWhichServersDefer:
    def test_a_large_set_defers_every_server_but_the_control_plane(self) -> None:
        tools = {"builder-mcp": BIG, "gitlab": ["a"], "kirocrew-core": ["nothing_to_do"]}
        assert _deferred(tools) == frozenset({"builder-mcp", "gitlab"})

    def test_a_set_on_the_floor_stays_direct(self) -> None:
        assert _deferred({"builder-mcp": AT_FLOOR}) == frozenset()

    def test_tool_search_off_keeps_every_server_direct(self) -> None:
        off = ToolSearchSettings(enabled=False)
        assert _deferred({"builder-mcp": BIG}, settings=off) == frozenset()

    def test_no_setting_keeps_every_server_direct(self) -> None:
        assert _deferred({"builder-mcp": BIG}, settings=None) == frozenset()

    @pytest.mark.parametrize("server", sorted(pi_mod.PI_NEVER_DEFER_SERVERS))
    def test_a_control_plane_server_never_defers(self, server) -> None:
        assert _deferred({server: BIG, "other": ["x"]}) == frozenset({"other"})

    def test_an_operator_mandatory_server_never_defers(self) -> None:
        tools = {"builder-mcp": BIG, "gitlab": ["a"]}
        assert _deferred(tools, never_defer={"gitlab"}) == frozenset({"builder-mcp"})

    def test_a_server_with_no_cached_list_counts_as_no_tools(self) -> None:
        """A cold probe cache keeps today's all-direct handoff rather than guessing."""
        assert _deferred({"builder-mcp": None}) == frozenset()

    def test_the_window_threshold_defers_a_set_under_the_token_floor(self) -> None:
        # 21 tools x 500 = 10,500 tokens: under 50,000, over 5% of 200,000.
        tools = {"gitlab": [f"t{i}" for i in range(21)]}
        assert _deferred(tools, context_tokens=200_000) == frozenset({"gitlab"})


class TestTheHandoffEntry:
    def test_a_deferred_server_is_handed_over_deferred(self) -> None:
        servers = _servers([_element("gitlab")], deferred={"gitlab"})
        assert servers["gitlab"]["exposure"] == "deferred"
        assert "toolExposure" not in servers["gitlab"]

    def test_a_server_not_named_deferred_stays_direct(self) -> None:
        servers = _servers([_element("kirocrew-core"), _element("gitlab")], deferred={"gitlab"})
        assert servers["kirocrew-core"]["exposure"] == "direct"

    def test_direct_tools_become_tool_exposure_on_a_deferred_server(self) -> None:
        hot = {"builder-mcp": ["InternalSearch", "Read*"]}
        servers = _servers([_element("builder-mcp")], deferred={"builder-mcp"}, direct_tools=hot)
        assert servers["builder-mcp"]["toolExposure"] == {
            "InternalSearch": "direct",
            "Read*": "direct",
        }

    def test_direct_tools_are_ignored_on_a_direct_server(self) -> None:
        hot = {"builder-mcp": ["InternalSearch"]}
        servers = _servers([_element("builder-mcp")], direct_tools=hot)
        assert servers["builder-mcp"] == {
            "command": "/bin/srv",
            "args": [],
            "env": {},
            "exposure": "direct",
        }

    def test_an_http_server_defers_the_same_way(self) -> None:
        element = {"name": "docs", "type": "http", "url": "https://x/mcp", "headers": []}
        assert _servers([element], deferred={"docs"})["docs"]["exposure"] == "deferred"


class TestThePlanFallsBackToDirect:
    def test_a_config_read_failure_keeps_every_server_direct(self, monkeypatch) -> None:
        from kiro_crew.config import loader

        def boom():
            raise OSError("config unreadable")

        monkeypatch.setattr(loader.KiroCrewConfig, "load", staticmethod(boom))
        assert pi_mod._pi_tool_search_plan(["builder-mcp"], None) == (frozenset(), {})


class TestTheDirectToolsSetting:
    def test_it_defaults_to_empty(self) -> None:
        assert AgentConfig().tool_search_direct_tools == {}

    def test_junk_is_dropped_and_names_deduplicated(self) -> None:
        raw = {"b": ["x", "x", "", 3], "": ["y"], "n": [], 7: ["z"], "s": "not-a-list"}
        assert coerce_tool_search_direct_tools(raw) == {"b": ["x"]}

    def test_a_non_mapping_reads_as_empty(self) -> None:
        assert coerce_tool_search_direct_tools(["builder-mcp"]) == {}

"""A shared server whose name is not one plain URL segment still reaches its session.

The loopback front routes ``/mcp/{server}``, one path segment. A server key a person
wrote into their own agent spec reaches the session's stubs as written (only the
specs Kiro Crew writes carry the slash-free alias), so ``@org/server`` is a name the
session's ``http`` element must carry. The element's URL holds the name as one
encoded segment, and the front hands its handlers the name as written.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from test_mcp_http_user_servers import (  # noqa: F401 -- fixtures register by import
    ME,
    _held_listeners,
    _init,
    _post,
    _stub,
    front,
)

from kiro_crew.mcp_gateway import http_session

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_NAMES = ["@org/server", "a%b", "a?b", "a#b", "a b", "plain"]


def test_a_slash_name_in_a_persons_own_spec_reaches_the_sessions_stubs(tmp_path: Path) -> None:
    from kiro_crew.mcp_gateway.rewriter import rewrite_agents
    from kiro_crew.mcp_gateway.session_servers import pooled_session_servers

    source = tmp_path / "agents"
    source.mkdir()
    spec = {
        "name": "solo",
        "tools": ["*"],
        "mcpServers": {"@org/server": {"command": sys.executable, "args": ["-c", "pass"]}},
    }
    (source / "solo.json").write_text(json.dumps(spec), encoding="utf-8")
    overlay = tmp_path / "overlay"
    rewrite_agents(
        source_dir=source,
        overlay_dir=overlay,
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "wd",
        stub_servers=frozenset(["@org/server"]),
    )

    assert [e["name"] for e in pooled_session_servers(overlay, "solo")] == ["@org/server"]


@pytest.mark.parametrize("name", _NAMES)
def test_the_element_url_carries_the_name_as_one_path_segment(name: str) -> None:
    url = urlsplit(http_session.http_element(_stub(name), 41234, "t" * 64)["url"])

    assert url.query == "" and url.fragment == ""
    assert url.path.count("/") == 2 and url.path.startswith("/mcp/")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _NAMES)
async def test_a_server_with_any_name_is_served_to_its_session_through_the_front(
    front, name: str  # noqa: F811 -- the fixture imported above
) -> None:
    [element] = await http_session.serve_over_http(
        "/sock", ME, "dashboard:chat-a", "stub-a", [_stub(name)]
    )

    assert element.get("type") == "http"
    status, body, _ = await _post(element, _init())
    assert status == 200 and body["result"] == {"server": name, "caller": "dashboard:chat-a"}


@pytest.mark.asyncio
async def test_a_server_named_dot_or_dot_dot_keeps_its_stub(
    front,  # noqa: F811 -- the fixture imported above
) -> None:
    out = await http_session.serve_over_http(
        "/sock", ME, "dashboard:chat-a", "stub-a", [_stub("."), _stub(".."), _stub("plain")]
    )

    assert [e.get("type") for e in out] == [None, None, "http"]
    assert out[:2] == [_stub("."), _stub("..")]

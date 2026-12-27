"""The desktop agent's session tools on ``kirocrew-core``: who lists them, what they say.

The descriptors (``mcp_tools.catalog.desktop_sessions``) are listed only for a session
whose policy says ``desktop_tools: true`` (``ToolPolicy.desktop_tools``); every other
session, any policy shape, lists none. The handlers (``mcp_tools.desktop_sessions``) send the
verified key to their route and answer a clear error for every fault, never a raise.
"""

from __future__ import annotations

import json
import types
from typing import Any

import pytest

from kiro_crew import mcp_core
from kiro_crew.mcp_listing_gateway import _policy_of
from kiro_crew.mcp_shared_listing import within_policy
from kiro_crew.mcp_shared_policy import ToolPolicy
from kiro_crew.mcp_tools import desktop_sessions as tools
from kiro_crew.mcp_tools.catalog import desktop_sessions as catalog
from kiro_crew.session_directive import CORE_MCP_SERVER

SESSION = "dashboard:desk"
NAMES = list(catalog.TOOL_NAMES)
BASE = [{"name": "list_sessions", "description": "d", "inputSchema": {"type": "object"}}]


def _names(listed: list[dict[str, Any]]) -> list[str]:
    return [t["name"] for t in listed]


def _given(**kw: Any) -> ToolPolicy:
    return ToolPolicy(frozenset(kw.pop("excluded", ())), "", desktop_tools=True, **kw)


@pytest.fixture(params=[True, False], ids=["macos", "not-macos"])
def given_here(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every tool a given policy lists, on a Mac and on any other computer: the drawing is a Mac's only."""
    from kiro_crew import platform_compat
    from kiro_crew.mcp_tools import GIVEN_DOMAINS, given_domains

    monkeypatch.setattr(platform_compat, "IS_MACOS", request.param)
    return [name for domain in given_domains() for name in GIVEN_DOMAINS[domain]]


# ── who lists them ──


def test_no_session_lists_them_by_default() -> None:
    from kiro_crew.mcp_tools import GIVEN_DOMAINS, build_tool_list, build_tool_names

    assert [t["name"] for t in catalog.schemas()] == list(GIVEN_DOMAINS["desktop_sessions"])
    assert not set(NAMES) & set(_names(build_tool_list()))
    # The names-only build is the universe a policy can exclude from, so it has them.
    assert set(NAMES) <= set(build_tool_names())
    listed = within_policy(CORE_MCP_SERVER, list(BASE), ToolPolicy(frozenset(), ""))
    assert _names(listed) == ["list_sessions"]


def test_an_app_cannot_take_one_of_their_names() -> None:
    from kiro_crew.mcp_tools.catalog import app_tools

    assert set(NAMES) <= app_tools._core_tool_names()


def test_a_given_policy_lists_them_on_the_core_server_only(given_here: list[str]) -> None:
    listed = within_policy(CORE_MCP_SERVER, list(BASE), _given())
    assert _names(listed) == ["list_sessions", *given_here]
    assert _names(within_policy("kirocrew-guide", list(BASE), _given())) == ["list_sessions"]


def test_an_agents_own_include_list_and_exclude_narrow_them(given_here: list[str]) -> None:
    named = {"list_sessions", catalog.FIND_TOOL}
    narrowed = _given(included=types.MappingProxyType({CORE_MCP_SERVER: frozenset(named)}))
    assert set(_names(within_policy(CORE_MCP_SERVER, list(BASE), narrowed))) == named
    assert not narrowed.gives_desktop_tool(CORE_MCP_SERVER, catalog.OPEN_TOOL)

    excluded = _given(excluded={catalog.OPEN_TOOL})
    assert catalog.OPEN_TOOL not in _names(within_policy(CORE_MCP_SERVER, list(BASE), excluded))
    assert not excluded.gives_desktop_tool(CORE_MCP_SERVER, catalog.OPEN_TOOL)

    pattern = _given(excluded={"@kirocrew-core/sessions_*"})
    assert _names(within_policy(CORE_MCP_SERVER, list(BASE), pattern)) == [
        "list_sessions",
        *(name for name in given_here if not name.startswith("sessions_")),
    ]


def test_a_server_withheld_whole_withholds_them_too() -> None:
    whole = _given(included=types.MappingProxyType({CORE_MCP_SERVER: frozenset()}))
    assert within_policy(CORE_MCP_SERVER, list(BASE), whole) == []
    assert not any(whole.gives_desktop_tool(CORE_MCP_SERVER, n) for n in NAMES)


def test_only_their_own_names_are_given() -> None:
    assert not any(_given().gives_desktop_tool(CORE_MCP_SERVER, n) for n in ("shell", None, 3))


def test_the_listing_gateway_reads_the_give_from_the_policy_answer() -> None:
    policy = _policy_of({"desktop_tools": True})
    assert policy is not None and policy.desktop_tools is True
    for raw in (None, 1, "true", [], NAMES):
        plain = _policy_of({"exclude": ["x"], "desktop_tools": raw})
        assert plain is not None and plain.desktop_tools is False


# ── the tools every chat has ──

OLD_NAMES = ["list_sessions", "search_chat_history", "get_chat_session"]
OLD_READS = [{"name": n, "description": "d", "inputSchema": {}} for n in OLD_NAMES]


def _answer_for(origin: str) -> ToolPolicy:
    from kiro_crew.dashboard.desktop_agent_sessions import with_desktop_tools
    from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot

    slot = _ChatSlot("desk")
    slot._origin = origin
    read = _policy_of(with_desktop_tools({}, slot))
    assert read is not None
    return read


@pytest.mark.parametrize("origin, given", [("desktop_agent", True), ("user", False)])
def test_a_desktop_chat_keeps_the_session_tools_every_chat_has(origin, given, given_here) -> None:
    more = given_here if given else []
    policy = _answer_for(origin)
    assert _names(within_policy(CORE_MCP_SERVER, list(OLD_READS), policy)) == [*OLD_NAMES, *more]
    assert not any(policy.excludes(CORE_MCP_SERVER, n) for n in OLD_NAMES)


def test_the_descriptors_are_well_formed_and_leave_the_routing_rule_to_the_request_entry() -> None:
    # The entry of every ask says it (``test_every_ask_carries_the_routing_rule_once``).
    for descriptor in catalog.schemas():
        assert set(descriptor) == {"name", "description", "inputSchema"}
        assert descriptor["inputSchema"]["type"] == "object"
        assert descriptor["inputSchema"]["additionalProperties"] is False
        assert "computer_*" not in descriptor["description"]
        assert "search_chat_history" not in descriptor["description"]
    assert _names(catalog.schemas()) == NAMES


def test_the_report_is_told_in_the_persons_language_with_titles_unchanged() -> None:
    overview, *_rest = catalog.schemas()
    assert (
        "`say` line says, in the person's language with titles unchanged" in overview["description"]
    )


def test_the_overview_asks_for_a_blank_line_between_sessions() -> None:
    # The panel's caption joins paragraphs with a separator and lines with a space.
    overview, *_rest = catalog.schemas()
    assert "on its own line with a blank line between them" in overview["description"]


# ── what the handlers send and say ──


def _wire(monkeypatch, *, session=(SESSION, ""), answer: Any = None) -> list[tuple]:
    sent: list[tuple] = []

    def _get(path: str, session_key: str | None = None, *, timeout: float = 10) -> Any:
        sent.append(("GET", path, None, session_key, timeout))
        return answer

    def _post(path: str, body: Any = None, *, timeout: float = 30, session_key: Any = None) -> Any:
        sent.append(("POST", path, body, session_key, timeout))
        return answer

    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda refusal: session)
    monkeypatch.setattr(mcp_core, "_get", _get)
    monkeypatch.setattr(mcp_core, "_post", _post)
    return sent


def test_the_overview_answers_the_gateway_payload(monkeypatch) -> None:
    sent = _wire(monkeypatch, answer={"ok": True, "say": "1 session: 1 idle.", "sessions": []})

    out = tools.sessions_overview(catalog.OVERVIEW_TOOL, {})

    assert json.loads(out) == {"say": "1 session: 1 idle.", "sessions": []}
    assert sent == [("GET", tools.OVERVIEW_ROUTE, None, SESSION, 30)]


def test_the_find_sends_the_query_and_answers_the_matches(monkeypatch) -> None:
    sent = _wire(
        monkeypatch, answer={"ok": True, "say": "Found A.", "matches": [{"target": "session:9f"}]}
    )

    out = tools.sessions_find(catalog.FIND_TOOL, {"query": "  login page  "})

    assert json.loads(out)["matches"] == [{"target": "session:9f"}]
    assert sent[0][1] == f"{tools.FIND_ROUTE}?q=login+page"


@pytest.mark.parametrize("query", [None, "", "   ", 5])
def test_a_find_without_a_query_sends_nothing(monkeypatch, query) -> None:
    sent = _wire(monkeypatch, answer={"ok": True})
    out = tools.sessions_find(catalog.FIND_TOOL, {"query": query})
    assert out.startswith("Error: query must name") and sent == []


def test_the_open_posts_the_target_and_says_what_opened(monkeypatch) -> None:
    sent = _wire(monkeypatch, answer={"ok": True, "opened": True, "title": "Fix login page"})

    out = tools.open_in_app(catalog.OPEN_TOOL, {"target": "session:login"})

    assert out == 'Asked Kiro Crew to show "Fix login page".'
    assert sent == [("POST", tools.OPEN_ROUTE, {"target": "session:login"}, SESSION, 15)]


def test_an_open_of_an_untitled_session_says_so(monkeypatch) -> None:
    _wire(monkeypatch, answer={"ok": True, "opened": True, "kind": "session", "title": ""})
    out = tools.open_in_app(catalog.OPEN_TOOL, {"target": "session:blank"})
    assert out == "Asked Kiro Crew to show an untitled session."


@pytest.mark.parametrize("target", [None, "", "   ", "x" * 291, 4])
def test_an_open_without_a_target_sends_nothing(monkeypatch, target) -> None:
    sent = _wire(monkeypatch, answer={"ok": True})
    out = tools.open_in_app(catalog.OPEN_TOOL, {"target": target})
    assert out.startswith("Error: target must be") and sent == []


@pytest.mark.parametrize(
    "call, args",
    [
        (tools.sessions_overview, {}),
        (tools.sessions_find, {"query": "login"}),
        (tools.open_in_app, {"target": "session:a"}),
    ],
)
@pytest.mark.parametrize(
    "answer, says",
    [
        (
            {"error": "these tools answer the desktop agent's own chat only", "code": "x"},
            "own chat",
        ),
        ({"ok": False}, "the gateway refused it"),
        (None, "did not"),
        ("oops", "did not"),
    ],
)
def test_every_fault_is_an_error_text_never_a_raise(monkeypatch, call, args, answer, says) -> None:
    _wire(monkeypatch, answer=answer)
    out = call("t", args)
    assert out.startswith("Error:") and says in out


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {"error": "timed out", "transport_error": True},
        {"error": "the desktop agent panel did not answer", "code": "panel_unanswered"},
    ],
)
def test_an_open_whose_answer_was_lost_claims_neither(monkeypatch, answer) -> None:
    _wire(monkeypatch, answer=answer)
    out = tools.open_in_app("t", {"target": "session:a"})
    assert out.startswith("Error: Kiro Crew did not say whether it showed it.")
    assert "not opened" not in out


def test_an_unverified_session_sends_nothing(monkeypatch) -> None:
    sent = _wire(monkeypatch, session=("", "Error: not verified"), answer={"ok": True})
    assert tools.sessions_overview("t", {}) == "Error: not verified"
    assert tools.sessions_find("t", {"query": "login"}) == "Error: not verified"
    assert tools.open_in_app("t", {"target": "session:a"}) == "Error: not verified"
    assert sent == []


@pytest.mark.parametrize("name", NAMES)
def test_each_tool_has_a_registered_schema_that_refuses_an_unknown_argument(name) -> None:
    from kiro_crew.validation import MCP_CORE_SCHEMAS, ValidationError, validate_tool_args

    (declared,) = [t for t in catalog.schemas() if t["name"] == name]
    fields = {f.name: f for f in MCP_CORE_SCHEMAS[name].fields}
    assert set(fields) == set(declared["inputSchema"]["properties"])
    for key, prop in declared["inputSchema"]["properties"].items():
        assert fields[key].required and fields[key].max_len == prop["maxLength"]
        with pytest.raises(ValidationError):
            validate_tool_args({key: "x" * (prop["maxLength"] + 1)}, MCP_CORE_SCHEMAS[name])
    with pytest.raises(ValidationError):
        validate_tool_args({"session_key": "dashboard:other"}, MCP_CORE_SCHEMAS[name])


def test_each_tool_is_served_by_its_handler() -> None:
    assert tools.HANDLERS == {
        catalog.OVERVIEW_TOOL: tools.sessions_overview,
        catalog.FIND_TOOL: tools.sessions_find,
        catalog.OPEN_TOOL: tools.open_in_app,
    }


# ── the give survives the policy cache ──


def test_a_resolved_give_is_cached_and_dropped_with_the_policy(monkeypatch) -> None:
    import json as _json

    from kiro_crew import agent_ipc_client, mcp_shared_policy

    answers = [{"desktop_tools": True}, {"desktop_tools": "yes"}]
    reads: list[int] = []

    class _Resp:
        def __init__(self, body: dict[str, Any]) -> None:
            self.body = body

        def __enter__(self) -> "_Resp":
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

        def read(self) -> bytes:
            return _json.dumps(self.body).encode()

    def fake_open(req: Any, timeout: Any, *, capability: str, socket_path: str) -> _Resp:
        reads.append(1)
        return _Resp(answers[len(reads) - 1])

    monkeypatch.setattr(
        agent_ipc_client, "current_capability", lambda port_fn: ("c" * 64, "/x/agent.sock")
    )
    monkeypatch.setattr(agent_ipc_client, "open_with_capability", fake_open)
    monkeypatch.setattr(mcp_shared_policy, "_excluded_tools_by_session", {})

    first = mcp_shared_policy._resolve_tool_policy(SESSION, ignore_negative_cache=True)
    cached = mcp_shared_policy._resolve_tool_policy(SESSION, ignore_negative_cache=True)

    assert first.desktop_tools is cached.desktop_tools is True
    assert reads == [1]
    # A fresh read that gives nothing drops the cached give with it.
    mcp_shared_policy._excluded_tools_by_session.clear()
    again = mcp_shared_policy._resolve_tool_policy(SESSION, ignore_negative_cache=True)
    assert again.desktop_tools is False
    assert SESSION not in mcp_shared_policy._desktop_tools_sessions

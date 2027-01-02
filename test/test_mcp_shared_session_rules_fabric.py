"""A shared MCP server judges each call by the rules of the session it came from.

With the runtime fabric on one process of each Crew server serves every chat. A chat that
switches agents keeps its name and opens a new session, so rules remembered by the chat's
name would go on judging it by the agent it left; and a failed read booked to the process
would refuse every other chat for the one the gateway is slow to answer. So the rules are
kept by the session's own connection number (``mcp_shared_policy_fabric``), a failed read
by that session alone, and the read runs off the loop that serves everybody.
"""

from __future__ import annotations

import collections
import io
import json
import threading
import time
import types
import urllib.error
from typing import Any
from unittest.mock import MagicMock

import pytest
from mcp_shared_helpers import (  # noqa: F401
    _framing_undetected,
    _initialize,
    _LoopHarness,
    _tools_call,
)

from kiro_crew import mcp_shared, mcp_shared_dispatch_fabric, mcp_shared_listing
from kiro_crew import mcp_shared_policy as policy_mod
from kiro_crew import mcp_shared_policy_fabric as rules
from kiro_crew.mcp_caller import (
    ORIGIN_PERSON,
    SESSION_ENDED_NOTIFICATION,
    TENANT_META_KEY,
    CallerContext,
    build_caller_meta,
    build_tenant_meta,
)
from kiro_crew.mcp_frame_bytes import SizedArgs
from kiro_crew.mcp_tools.catalog.result import RESULT_TOOL
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

CHAT = "dashboard:chat-1-1"
GATEWAY_PORT = 47311


def _meta(key: str, number: str, origin: str = "", token: str = "") -> dict[str, Any]:
    ctx = CallerContext(session_key=key, session_token=token, from_gateway=True, origin=origin)
    return {**build_caller_meta(ctx), **build_tenant_meta(number)}


def _caller(key: str, number: str, token: str = "") -> CallerContext:
    ctx = CallerContext.from_meta(_meta(key, number, token=token))
    assert ctx is not None
    return ctx


def _rules_of(key: str, number: str, token: str = "") -> mcp_shared.ToolPolicy:
    return mcp_shared_listing.caller_tool_policy(_caller(key, number, token), applies_policy=True)


class _Gateway:
    """The gateway's policy endpoint: what it answers each chat, and who asked."""

    def __init__(self) -> None:
        self.answers: dict[str, Any] = {}
        self.reads: list[str] = []
        self.tokens: dict[str, str] = {}  # chat -> the token without which it is told nothing

    def __call__(self, req: Any, timeout: float | None = None) -> io.BytesIO:
        key = req.get_header("X-session-key")
        self.reads.append(key)
        answer = self.answers.get(key, {"exclude": []})
        if key in self.tokens and req.get_header("X-session-token") != self.tokens[key]:
            answer = _status(409, b'{"code":"member_identity_unavailable"}')
        if callable(answer):
            answer = answer()
        if isinstance(answer, BaseException):
            raise answer
        return io.BytesIO(json.dumps(answer).encode("utf-8"))


def _status(code: int, body: bytes = b"") -> Any:
    """An HTTP error answer; built per read, since reading one spends its body."""
    return lambda: urllib.error.HTTPError("http://x/", code, "answered", None, io.BytesIO(body))


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    recorder = MagicMock()
    monkeypatch.setattr(mcp_shared, "sel", lambda: recorder)
    return recorder


@pytest.fixture
def gateway(tmp_path, monkeypatch: pytest.MonkeyPatch, audit: MagicMock) -> _Gateway:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_BOUND_PORT", str(GATEWAY_PORT))
    for name in ("KIROCREW_PORT", "KIROCREW_SESSION_KEY"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "run").mkdir(mode=0o700)
    (tmp_path / "run" / f"gateway-{GATEWAY_PORT}.secret").write_text("synthetic", encoding="ascii")
    for name, value in (
        ("_last_failure_time", 0.0),
        ("_last_probe_time", 0.0),
        ("_last_startup_race_time", 0.0),
        ("_last_startup_race_key", ""),
        ("_failure_count", 0),
        ("_last_failure_class", ""),
        ("_excluded_tools_by_session", {}),
        ("_included_tools_by_session", {}),
        ("_retired_policy_by_session", {}),
        ("_policy_last_used", {}),
    ):
        monkeypatch.setattr(mcp_shared, name, value)
    served = _Gateway()
    monkeypatch.setattr(mcp_shared, "loopback_urlopen", served)
    return served


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> types.SimpleNamespace:
    """The family's ``time`` binding, set by the test; never the process-wide clock."""
    real = {name: getattr(time, name) for name in dir(time) if not name.startswith("__")}
    hand = types.SimpleNamespace(now=1000.0)
    monkeypatch.setattr(
        mcp_shared, "time", types.SimpleNamespace(**{**real, "monotonic": lambda: hand.now})
    )
    return hand


def _rows(audit: MagicMock, operation: str) -> list[dict[str, Any]]:
    calls = audit.log_api_access.call_args_list
    return [c.kwargs for c in calls if c.kwargs.get("operation") == operation]


# -- whose rules judge a call ------------------------------------------------------------


@pytest.mark.parametrize(("left", "now"), [(["spawn_run"], []), ([], ["spawn_run"])])
def test_a_chat_that_switched_agents_is_judged_by_the_agent_it_runs(gateway, left, now):
    gateway.answers[CHAT] = {"exclude": left}
    assert _rules_of(CHAT, "before").excluded == set(left)

    gateway.answers[CHAT] = {"exclude": now}
    assert _rules_of(CHAT, "after").excluded == set(now)
    # The session it left may still be finishing a call: its own rules stay its own.
    assert _rules_of(CHAT, "before").excluded == set(left)
    assert gateway.reads == [CHAT, CHAT]
    # Nothing is left under the chat's name, where a caller without a number would find it.
    assert not policy_mod._excluded_tools_by_session and not policy_mod._policy_last_used


def test_a_session_reads_its_rules_once_and_keeps_every_part_of_them(gateway):
    gateway.answers[CHAT] = {
        "exclude": ["a"],
        "include": {"kirocrew-core": ["b"]},
        "result_tool": {"name": RESULT_TOOL, "description": "d", "inputSchema": {}},
        "desktop_tools": True,
    }
    first = _rules_of(CHAT, "n1")
    assert first.excluded == {"a"}
    assert first.include_for("kirocrew-core") == {"b"}
    assert first.result_tool is not None and first.result_tool["name"] == RESULT_TOOL
    assert first.desktop_tools is True
    for _ in range(5):
        assert _rules_of(CHAT, "n1") == first
    assert gateway.reads == [CHAT]


def test_the_read_carries_the_sessions_own_token(gateway):
    gateway.tokens[CHAT] = "token-of-the-chat"
    gateway.answers[CHAT] = {"exclude": ["spawn_run"]}
    assert _rules_of(CHAT, "n1", "token-of-the-chat").excluded == {"spawn_run"}
    assert _rules_of(CHAT, "n2", "token-of-another").unresolved == "identity_unattested"


def test_a_claimed_connection_reads_the_rules_of_the_chat_it_now_speaks_for(gateway):
    # A warm session's connection keeps its number when a chat claims it.
    gateway.answers["pool:warm"] = {"exclude": ["spawn_run"]}
    assert _rules_of("pool:warm", "n1").excluded == {"spawn_run"}
    assert _rules_of(CHAT, "n1").excluded == set()
    assert gateway.reads == ["pool:warm", CHAT]


def test_a_claimed_connection_whose_read_fails_is_not_let_through_on_the_warm_rules(gateway):
    gateway.answers["pool:warm"] = {"exclude": []}
    assert _rules_of("pool:warm", "n1").unresolved == ""
    gateway.answers[CHAT] = TimeoutError("timed out")
    assert _rules_of(CHAT, "n1").unresolved == "resolution_failed"


def test_a_fleet_of_300_sessions_reads_each_policy_once(gateway):
    # One shared server serves the whole fleet, so it keeps the rules of every session of it.
    fleet = [(f"dashboard:fleet-{n}", f"n{n}") for n in range(300)]
    for key, number in fleet:
        assert _rules_of(key, number).unresolved == ""
    for key, number in fleet:
        assert _rules_of(key, number).unresolved == ""
    assert gateway.reads == [key for key, _ in fleet]


# -- how long they are kept --------------------------------------------------------------


def test_an_ended_sessions_rules_are_dropped(gateway):
    _rules_of(CHAT, "n1")
    _rules_of(CHAT, "n2")
    rules.session_ended("n1")
    assert list(rules._rules) == ["n2"]
    rules.session_ended("n1")  # heard twice, or for a session that read nothing
    _rules_of(CHAT, "n2")
    assert gateway.reads == [CHAT, CHAT]


def test_the_table_is_bounded_and_drops_the_session_longest_unused(gateway, monkeypatch):
    monkeypatch.setattr(rules, "SESSION_RULES_MAX", 2)
    _rules_of("dashboard:a", "a")
    _rules_of("dashboard:b", "b")
    _rules_of("dashboard:a", "a")
    _rules_of("dashboard:c", "c")
    assert list(rules._rules) == ["a", "c"]
    _rules_of("dashboard:b", "b")
    assert gateway.reads == ["dashboard:a", "dashboard:b", "dashboard:c", "dashboard:b"]
    _rules_of(CHAT, "c")  # a chat claims the connection: its rules are the newest
    _rules_of("dashboard:d", "d")
    assert list(rules._rules) == ["c", "d"]


# -- a read that got no answer -----------------------------------------------------------


@pytest.mark.parametrize(
    ("broken", "cause"),
    [(TimeoutError("timed out"), "TimeoutError"), (_status(503), "HTTPError")],
    ids=["timeout", "server-error"],
)
def test_a_read_that_fails_refuses_its_own_session_and_no_other(
    gateway, clock, audit, broken, cause
):
    gateway.answers["dashboard:slow"] = broken
    refused = _rules_of("dashboard:slow", "slow")
    assert refused == mcp_shared.ToolPolicy(frozenset(), "resolution_failed", cause)
    assert refused.unresolved in mcp_shared._UNRESOLVED_REFUSES_CALL

    gateway.answers["dashboard:b"] = {"exclude": ["spawn_run"]}
    assert _rules_of("dashboard:b", "b").excluded == {"spawn_run"}
    assert _rules_of("dashboard:c", "c").unresolved == ""

    # Until it may be tried again the session is refused without a second wait, audited.
    clock.now += policy_mod._NEGATIVE_CACHE_PROBE_INTERVAL - 1
    assert _rules_of("dashboard:slow", "slow") == refused
    assert gateway.reads.count("dashboard:slow") == 1
    (row,) = _rows(audit, "tool_policy.negative_cache_hit")
    assert row == {
        "caller": "dashboard:slow",
        "operation": "tool_policy.negative_cache_hit",
        "outcome": "unresolved",
        "source": "mcp_shared",
        "resources": "reason=resolution_failed",
        "error": cause,
    }

    # Tried again and failed again: as long a pause again, not one wait for each call.
    clock.now += 1
    assert _rules_of("dashboard:slow", "slow") == refused
    clock.now += policy_mod._NEGATIVE_CACHE_PROBE_INTERVAL - 1
    assert _rules_of("dashboard:slow", "slow") == refused
    assert gateway.reads.count("dashboard:slow") == 2

    clock.now += 1
    gateway.answers["dashboard:slow"] = {"exclude": ["spawn_run"]}
    assert _rules_of("dashboard:slow", "slow").excluded == {"spawn_run"}
    assert gateway.reads.count("dashboard:slow") == 3


def test_a_failed_read_is_answered_by_no_older_rules_of_the_chat(gateway):
    gateway.answers[CHAT] = TimeoutError("timed out")
    policy_mod._excluded_tools_by_session[CHAT] = set()
    policy_mod._retired_policy_by_session[CHAT] = (set(), {})
    assert _rules_of(CHAT, "n1").unresolved == "resolution_failed"


def test_a_failed_read_leaves_the_rules_another_request_read_meanwhile(gateway):
    # A list on a pool thread and a call may read for one session at once.
    def times_out_after_the_other_read() -> BaseException:
        gateway.answers[CHAT] = {"exclude": ["spawn_run"]}
        assert _rules_of(CHAT, "n1").excluded == {"spawn_run"}
        return TimeoutError("timed out")

    gateway.answers[CHAT] = times_out_after_the_other_read
    assert _rules_of(CHAT, "n1").excluded == {"spawn_run"}
    assert _rules_of(CHAT, "n1").excluded == {"spawn_run"}
    assert gateway.reads == [CHAT, CHAT]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (_status(404), "agent_not_resolved"),
        (_status(403, b'{"code":"member_session_unverified"}'), "policy_forbidden"),
        (_status(409, b'{"code":"policy_unreadable","reason":"spec"}'), "policy_unreadable"),
        (_status(409, b'{"code":"member_identity_unavailable"}'), "identity_unattested"),
        (_status(429), "policy_forbidden"),
        ({"exclude": "spawn_run"}, "policy_unreadable"),
    ],
)
def test_an_answer_about_one_caller_is_asked_again_on_its_next_call(gateway, answer, reason):
    gateway.answers[CHAT] = answer
    assert _rules_of(CHAT, "n1").unresolved == reason
    gateway.answers[CHAT] = {"exclude": ["spawn_run"]}
    assert _rules_of(CHAT, "n1").excluded == {"spawn_run"}
    assert gateway.reads == [CHAT, CHAT]


def test_one_chats_failed_read_leaves_an_unnamed_caller_its_own_answer(gateway, monkeypatch):
    monkeypatch.setattr(mcp_shared, "_policy_session_key", lambda: "")
    gateway.answers[CHAT] = TimeoutError("timed out")
    assert _rules_of(CHAT, "n1").unresolved == "resolution_failed"
    unnamed = mcp_shared_listing.caller_tool_policy(None, applies_policy=True)
    assert unnamed.unresolved == "no_session_key"


def test_an_answered_read_ends_the_window_an_unnamed_caller_opened(gateway, monkeypatch):
    # Main's rule for the one process: a gateway that answers is reachable for everybody.
    session: list[str | None] = [None]  # None: the session could not be looked up at all
    monkeypatch.setattr(mcp_shared, "_policy_session_key", lambda: session[0])

    def unnamed() -> str:
        return mcp_shared_listing.caller_tool_policy(None, applies_policy=True).unresolved

    assert unnamed() == "resolution_failed"
    session[0] = ""
    assert unnamed() == "resolution_failed"  # its own window, as on main
    assert _rules_of(CHAT, "n1").unresolved == ""
    assert unnamed() == "no_session_key"


# -- the one list that reads the rules again ---------------------------------------------


def _mate_lists(key: str, number: str) -> list[str]:
    """What a chat is listed by the server whose ``command_picture`` only the rules give."""
    tools = [{"name": name} for name in ("decision_card", "other", "command_picture")]
    listed = mcp_shared_listing.listable_tools(
        "kirocrew-mate", lambda: tools, _caller(key, number), applies_policy=True
    )
    return [tool["name"] for tool in listed]


def test_a_list_of_the_mate_server_reads_the_rules_again_and_the_calls_follow_it(gateway):
    gateway.answers[CHAT] = {"exclude": [], "command_picture": True}
    assert _mate_lists(CHAT, "n1") == ["decision_card", "other", "command_picture"]
    assert _rules_of(CHAT, "n1").excluded == set()  # the calls take what the list read
    assert gateway.reads == [CHAT]

    gateway.answers[CHAT] = {"exclude": ["other"]}
    assert _mate_lists(CHAT, "n1") == ["decision_card"]
    assert _rules_of(CHAT, "n1").excluded == {"other"}
    assert gateway.reads == [CHAT, CHAT]


def test_another_chats_failed_read_takes_nothing_from_a_list(gateway, monkeypatch):
    # The process's own failure clock runs: an unnamed caller's read has just failed.
    monkeypatch.setattr(mcp_shared, "_last_failure_time", time.monotonic())
    gateway.answers["dashboard:slow"] = TimeoutError("timed out")
    assert _mate_lists("dashboard:slow", "slow") == ["decision_card", "other"]

    gateway.answers[CHAT] = {"exclude": [], "command_picture": True}
    assert _mate_lists(CHAT, "n1") == ["decision_card", "other", "command_picture"]


@pytest.mark.parametrize("answer", [TimeoutError("timed out"), _status(404)], ids=["none", "404"])
def test_a_list_whose_read_fails_keeps_the_sessions_rules_without_the_picture(gateway, answer):
    gateway.answers[CHAT] = {"exclude": ["other"], "command_picture": True}
    assert _mate_lists(CHAT, "n1") == ["decision_card", "command_picture"]

    gateway.answers[CHAT] = answer
    assert _mate_lists(CHAT, "n1") == ["decision_card"]
    assert _rules_of(CHAT, "n1").excluded == {"other"}  # and its calls go on
    assert gateway.reads == [CHAT, CHAT]


# -- who is not kept here ----------------------------------------------------------------


def test_a_caller_without_a_number_keeps_mains_table(gateway):
    caller = CallerContext(session_key=CHAT, from_gateway=True)
    for _ in range(2):
        mcp_shared_listing.caller_tool_policy(caller, applies_policy=True)
    assert gateway.reads == [CHAT]
    assert list(policy_mod._excluded_tools_by_session) == [CHAT]
    assert not rules._rules


def test_a_server_that_is_not_crews_own_reads_nothing(gateway):
    mcp_shared_listing.caller_tool_policy(_caller(CHAT, "n1"), applies_policy=False)
    assert gateway.reads == [] and not rules._rules


@pytest.mark.usefixtures("runtime_fabric_off")
def test_with_the_fabric_off_the_chats_name_keys_the_rules_as_on_main(gateway):
    caller = CallerContext.from_meta(_meta(CHAT, "n1"))
    assert caller is not None and caller.tenant_nonce == ""
    gateway.answers[CHAT] = {"exclude": ["spawn_run"]}
    assert _rules_of(CHAT, "n1").excluded == {"spawn_run"}
    gateway.answers[CHAT] = {"exclude": []}
    assert _rules_of(CHAT, "n2").excluded == {"spawn_run"}
    gateway.answers["dashboard:slow"] = TimeoutError("timed out")
    assert _rules_of("dashboard:slow", "n3").unresolved == "resolution_failed"
    assert _rules_of("dashboard:other", "n4").unresolved == "resolution_failed"
    assert not rules._rules


# -- the loop: a read holds its own session's calls and nothing else -----------------------


class _HeldRead:
    """The policy read: the slow chat's waits for ``release``; each chat's own answer."""

    def __init__(self) -> None:
        self.reads: list[str] = []
        self.readers: list[threading.Thread] = []
        self.answers: dict[str, mcp_shared.ToolPolicy] = {}
        self.held = threading.Event()
        self.release = threading.Event()

    def __call__(self, key: str = "", **_kw: Any) -> mcp_shared.ToolPolicy:
        self.reads.append(key)
        self.readers.append(threading.current_thread())
        if key == "dashboard:slow":
            self.held.set()
            assert self.release.wait(FALLBACK_TIMEOUT_SECS), "the read was never let go"
        return self.answers.get(key, mcp_shared.ToolPolicy(frozenset(), ""))


class _Loop:
    """The dispatch loop of a shared Crew server, its policy reads scripted unless *read*."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, *, offload: bool = True, read: Any = None
    ) -> None:
        self.ran: list[str] = []
        self.running = threading.Event()
        self.finish = threading.Event()  # a test clears it to hold the tool that runs
        self.finish.set()
        self.harness = _LoopHarness(
            monkeypatch,
            self._tool,
            loop_kwargs={"offload_calls": offload},
            list_tools_fn=lambda: [{"name": "a"}, {"name": "b"}],
            server_name="kirocrew-core",
        )
        self.read = _HeldRead()
        monkeypatch.setattr(mcp_shared, "_resolve_tool_policy", read or self.read)
        self.stops_at: int | None = None  # the loop waits in its answer to this id
        self.stopped = threading.Event()
        self.goes_on = threading.Event()
        monkeypatch.setattr(mcp_shared, "respond", self._respond)
        self.harness.send(_initialize(0))
        self.until_answered(0)

    def _respond(self, req_id: Any, result: Any, error: Any = None) -> None:
        if req_id == self.stops_at:
            self.stopped.set()
            assert self.goes_on.wait(FALLBACK_TIMEOUT_SECS), "the loop was never let go"
        self.harness._record(req_id, result, error)

    def _tool(self, name: str, args: dict[str, Any]) -> str:
        self.running.set()
        assert self.finish.wait(FALLBACK_TIMEOUT_SECS), "the tool was never let go"
        self.ran.append(name)
        return f"ran {name}"

    def call(
        self, req_id: int, key: str, number: str, tool: str = "a", origin: str = "", token: str = ""
    ) -> None:
        frame = _tools_call(req_id, tool)
        frame["params"]["_meta"] = _meta(key, number, origin, token)
        self.harness.send(frame)

    def notice(self, method: str, **params: Any) -> None:
        self.harness.send({"jsonrpc": "2.0", "method": method, "params": params})

    def ping(self, req_id: int) -> None:
        """Answered once every frame sent before it has been read."""
        self.harness.send({"jsonrpc": "2.0", "id": req_id, "method": "ping"})
        self.until_answered(req_id)

    def answered(self) -> list[Any]:
        return [r[0] for r in self.harness.responses]

    def text(self, req_id: int) -> str:
        (answer,) = [r for r in self.harness.responses if r[0] == req_id]
        return str(answer[1] if answer[1] is not None else answer[2])

    def until_answered(self, *req_ids: int) -> None:
        self.harness.wait_for(
            lambda: set(req_ids) <= set(self.answered()), timeout=FALLBACK_TIMEOUT_SECS
        )

    def close(self) -> None:
        """End the loop and the reads it left running: one that ended after its test would
        write its answer into the next test's table."""
        self.read.release.set()
        self.harness.close()
        for reader in self.read.readers:
            reader.join(FALLBACK_TIMEOUT_SECS)
            assert not reader.is_alive(), "a read outlived its loop"


@pytest.mark.parametrize("offload", [True, False], ids=["offloads", "on-its-loop"])
def test_a_list_and_a_call_each_read_with_their_sessions_own_token(gateway, monkeypatch, offload):
    gateway.tokens[CHAT] = "token-of-the-chat"
    gateway.answers[CHAT] = {"exclude": ["a"]}
    loop = _Loop(monkeypatch, offload=offload, read=policy_mod._resolve_tool_policy)
    asked = {"_meta": _meta(CHAT, "n1", token="token-of-the-chat")}
    loop.harness.send({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": asked})
    loop.call(2, CHAT, "n2", tool="a", token="token-of-the-chat")
    loop.until_answered(1, 2)
    assert loop.text(1) == "{'tools': [{'name': 'b'}]}"
    assert "not available for this agent" in loop.text(2)
    loop.close()


@pytest.fixture
def loop(monkeypatch: pytest.MonkeyPatch):
    served = _Loop(monkeypatch)
    yield served
    served.close()


def test_a_slow_read_holds_neither_another_chats_call_nor_a_ping(loop):
    loop.call(1, "dashboard:slow", "slow")
    assert loop.read.held.wait(FALLBACK_TIMEOUT_SECS)
    loop.ping(2)
    loop.call(3, "dashboard:b", "b", tool="b")
    loop.until_answered(3)
    assert 1 not in loop.answered()
    assert loop.ran == ["b"]
    loop.read.release.set()
    loop.until_answered(1)
    assert loop.text(1).count("ran a") == 1
    # No gateway read ran on the loop itself.
    assert all("-list-" in reader.name for reader in loop.read.readers)


def test_a_chat_whose_rules_cannot_be_read_is_refused_and_the_others_run(loop):
    loop.read.answers["dashboard:slow"] = mcp_shared.ToolPolicy(
        frozenset(), "resolution_failed", "TimeoutError"
    )
    loop.call(1, "dashboard:slow", "slow")
    assert loop.read.held.wait(FALLBACK_TIMEOUT_SECS)
    loop.call(2, "dashboard:slow", "slow")
    loop.read.release.set()
    loop.until_answered(1, 2)
    for req_id in range(3, 9):
        loop.call(req_id, f"dashboard:other-{req_id}", f"n{req_id}", tool="b")
    loop.until_answered(*range(3, 9))
    assert all(
        "resolution_failed" in loop.text(i) and "TimeoutError" in loop.text(i) for i in (1, 2)
    )
    assert loop.ran == ["b"] * 6
    assert loop.read.reads.count("dashboard:slow") == 1


def test_a_sessions_calls_share_one_read_and_run_in_the_order_they_came(loop):
    for req_id, tool in ((1, "t1"), (2, "t2"), (3, "t3")):
        loop.call(req_id, "dashboard:slow", "slow", tool=tool)
    loop.ping(4)
    loop.read.release.set()
    loop.until_answered(1, 2, 3)
    assert loop.ran == ["t1", "t2", "t3"]
    assert loop.read.reads == ["dashboard:slow"]


def test_a_call_whose_rules_were_just_read_runs_before_a_later_one_on_stdin(loop):
    loop.call(1, "dashboard:slow", "slow", tool="t1")
    assert loop.read.held.wait(FALLBACK_TIMEOUT_SECS)
    loop.stops_at = 2
    loop.harness.send({"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert loop.stopped.wait(FALLBACK_TIMEOUT_SECS)
    # The loop's next pass finds both: the rules read, and the session's next call.
    loop.call(3, "dashboard:slow", "slow", tool="t2")
    loop.read.release.set()
    wait_until(lambda: "slow" in rules._rules)
    loop.goes_on.set()
    loop.until_answered(1, 3)
    assert loop.ran == ["t1", "t2"]


def test_an_audit_that_fails_costs_the_waiting_call_and_not_the_server(loop):
    loop.read.answers["dashboard:slow"] = mcp_shared.ToolPolicy(frozenset(), "resolution_failed")
    loop.call(1, "dashboard:slow", "slow")
    assert loop.read.held.wait(FALLBACK_TIMEOUT_SECS)
    loop.call(2, "dashboard:slow", "slow")  # answered from the first one's failed read, audited
    loop.ping(3)
    loop.harness.sel_mock.log_api_access.side_effect = OSError("no space left")
    loop.read.release.set()
    loop.until_answered(1, 2)
    assert "Internal error" in loop.text(2)
    loop.harness.sel_mock.log_api_access.side_effect = None
    loop.call(4, "dashboard:b", "b", tool="b")
    loop.until_answered(4)
    assert loop.ran == ["b"]


def test_an_excluded_tool_is_refused_after_the_wait(loop):
    loop.read.answers["dashboard:slow"] = mcp_shared.ToolPolicy(frozenset({"a"}), "")
    loop.call(1, "dashboard:slow", "slow", tool="a")
    loop.call(2, "dashboard:slow", "slow", tool="b")
    loop.read.release.set()
    loop.until_answered(1, 2)
    assert "not available for this agent" in loop.text(1)
    assert loop.ran == ["b"]


def test_a_call_cancelled_while_it_waits_for_its_rules_never_runs(loop):
    loop.call(1, "dashboard:slow", "slow", tool="a")
    assert loop.read.held.wait(FALLBACK_TIMEOUT_SECS)
    loop.call(2, "dashboard:slow", "slow", tool="b")
    loop.notice("notifications/cancelled", requestId=1)
    loop.ping(3)
    loop.read.release.set()
    loop.until_answered(2)
    assert loop.ran == ["b"] and 1 not in loop.answered()
    rows = [
        (c.kwargs["outcome"], c.kwargs["session_key"], c.kwargs["tool_name"])
        for c in loop.harness.sel_mock.log_tool_invocation.call_args_list
        if c.kwargs.get("request_id") == "1"
    ]
    assert rows == [("cancelled", "dashboard:slow", "a")]


def test_an_answer_about_one_call_judges_that_call_alone(loop):
    # Not kept for the session: each call asks, and the gateway may know it by then.
    loop.read.answers["dashboard:new"] = mcp_shared.ToolPolicy(frozenset(), "agent_not_resolved")
    loop.call(1, "dashboard:new", "n1", tool="a")
    loop.until_answered(1)
    loop.read.answers["dashboard:new"] = mcp_shared.ToolPolicy(frozenset({"a"}), "")
    loop.call(2, "dashboard:new", "n1", tool="a")
    loop.until_answered(2)
    assert loop.ran == ["a"]
    assert "not available for this agent" in loop.text(2)
    assert loop.read.reads == ["dashboard:new", "dashboard:new"]


def test_a_persons_rules_are_read_before_the_workers_that_wait(monkeypatch):
    monkeypatch.setattr(mcp_shared_dispatch_fabric, "LIST_STEP_WORKERS", 1)
    loop = _Loop(monkeypatch)
    loop.call(1, "dashboard:slow", "slow")
    assert loop.read.held.wait(FALLBACK_TIMEOUT_SECS)
    loop.call(2, "dashboard:worker", "w")
    loop.call(3, "dashboard:person", "p", origin=ORIGIN_PERSON)
    loop.ping(4)
    loop.read.release.set()
    loop.until_answered(1, 2, 3)
    assert loop.read.reads == ["dashboard:slow", "dashboard:person", "dashboard:worker"]
    loop.close()


def test_the_loop_ends_with_its_client_while_a_read_is_held(loop):
    loop.call(1, "dashboard:slow", "slow")
    assert loop.read.held.wait(FALLBACK_TIMEOUT_SECS)
    loop.harness.close()
    assert not loop.harness._thread.is_alive()
    loop.read.release.set()
    assert loop.ran == []


def test_a_pruned_install_answers_a_call_that_waits_for_its_rules(loop, monkeypatch):
    loop.call(1, "dashboard:slow", "slow")
    assert loop.read.held.wait(FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(mcp_shared, "install_pruned", lambda: True)
    monkeypatch.setattr(mcp_shared, "respawned_by_pool", lambda: True)
    loop.call(2, "dashboard:b", "b")
    loop.until_answered(2)
    loop.read.release.set()
    loop.until_answered(1)
    assert "retry" in loop.text(1) and "retry" in loop.text(2)
    assert loop.ran == []


def test_the_end_notice_drops_an_ended_sessions_rules(loop):
    loop.call(1, CHAT, "n1")
    loop.call(2, CHAT, "n2")
    loop.until_answered(1, 2)
    loop.notice(SESSION_ENDED_NOTIFICATION, _meta=build_tenant_meta("n1"))
    loop.ping(3)
    assert list(rules._rules) == ["n2"]
    loop.notice(SESSION_ENDED_NOTIFICATION)  # names no session: nothing to drop
    loop.ping(4)
    assert list(rules._rules) == ["n2"]


def test_a_request_with_the_end_notices_name_is_answered(loop):
    """Left unanswered it would stay in flight in the gateway, which restarts a server that
    holds a request too long, under every chat that shares it."""
    loop.call(1, CHAT, "n1")
    loop.until_answered(1)
    asked = {"_meta": build_tenant_meta("n1")}
    loop.harness.send(
        {"jsonrpc": "2.0", "id": 2, "method": SESSION_ENDED_NOTIFICATION, "params": asked}
    )
    loop.ping(3)
    assert "Unknown method" in loop.text(2)
    assert list(rules._rules) == ["n1"]


def test_a_server_that_does_not_offload_reads_on_its_loop_and_hears_the_end_while_busy(
    monkeypatch,
):
    loop = _Loop(monkeypatch, offload=False)
    loop.finish.clear()
    loop.call(1, CHAT, "n1")
    assert loop.running.wait(FALLBACK_TIMEOUT_SECS)
    assert list(rules._rules) == ["n1"]
    loop.notice(SESSION_ENDED_NOTIFICATION, _meta=build_tenant_meta("n1"))
    loop.ping(2)
    assert not rules._rules
    loop.finish.set()
    loop.until_answered(1)
    assert not any("-list-" in reader.name for reader in loop.read.readers)
    loop.close()


# -- the table of the calls that wait ----------------------------------------------------


class _Table:
    """One shared server's fabric state, its passes run by the test."""

    def __init__(self) -> None:
        self.fabric = mcp_shared_dispatch_fabric.LoopFabric(
            "kirocrew-core",
            step_workers=None,
            pending_wait_max_secs=None,
            offload_calls=True,
            deferred={},
        )
        self.pending: collections.deque[tuple[dict[str, Any], float]] = collections.deque()
        self.woken = threading.Event()

    def ask(
        self, req_id: int, key: str, number: str, *, at: float = 0.0, size: int = 0
    ) -> mcp_shared.ToolPolicy | None:
        """What judges this call, or ``None`` when it waits; its frame took *size* bytes."""
        args = SizedArgs()
        args.wire_bytes = size
        params = {"name": "a", "arguments": args, "_meta": _meta(key, number)}
        return self.judge(req_id, params, _caller(key, number), at)

    def judge(
        self, req_id: int, params: dict[str, Any], caller: CallerContext, at: float
    ) -> mcp_shared.ToolPolicy | None:
        return self.fabric.call_policy(req_id, params, caller, at, applies_policy=True)

    def serve(self) -> None:
        """One pass of the loop over the calls that wait."""
        self.fabric.service_deferred(
            deferred=self.fabric.deferred,
            pending=self.pending,
            cancelled_ids=set(),
            harvest=self._harvest,
            run_step=lambda entry: entry.deferred.step(),
            wake=lambda *_: self.woken.set(),
            abandon_or_refuse=lambda *_: None,
            refuse_pool_start=lambda *_: None,
        )

    def _harvest(self, key: str, entry: Any) -> bool:
        if entry.stepping.done():
            entry.stepping.result()
            entry.stepping = None
        return False


@pytest.fixture
def table(gateway):
    waiting = _Table()
    yield waiting
    waiting.fabric.shutdown()


def test_a_released_call_goes_before_a_later_one_its_session_has_queued(table, gateway):
    # The worker was busy when the second call came, so that one waits in the tool queue.
    assert table.ask(1, CHAT, "n1", at=10.0) is None
    later = {"id": 2, "method": "tools/call", "params": {"name": "second"}}
    earlier = {"id": 0, "method": "tools/call", "params": {"name": "other"}}
    table.pending.extend([(earlier, 9.0), (later, 11.0)])
    table.serve()
    assert table.woken.wait(FALLBACK_TIMEOUT_SECS)
    table.serve()
    assert [req["id"] for req, _ in table.pending] == [0, 1, 2]
    released = table.judge(1, table.pending[1][0]["params"], _caller(CHAT, "n1"), 10.0)
    assert released is not None and released.unresolved == ""
    assert gateway.reads == [CHAT]


def test_a_later_call_waits_behind_one_the_loop_has_not_moved_on_yet(table):
    assert table.ask(1, CHAT, "n1") is None
    _rules_of(CHAT, "n1")  # the session's list, on its own thread, reads them meanwhile
    assert table.ask(2, CHAT, "n1") is None
    table.serve()
    assert [req["id"] for req, _ in table.pending] == [1, 2]
    assert table.ask(3, CHAT, "n1") is not None


@pytest.mark.parametrize(
    ("number", "has_block", "req_id", "crews_own", "reads"),
    [
        ("n1", True, 1, False, []),
        ("", False, 1, True, []),
        ("", True, 1, True, [CHAT]),
        ("n1", True, None, True, [CHAT]),
    ],
    ids=["not-crews-own-server", "no-caller-block", "no-number", "no-request-id"],
)
def test_a_call_that_has_no_session_to_wait_for_is_judged_at_once(
    table, gateway, monkeypatch, number, has_block, req_id, crews_own, reads
):
    monkeypatch.setattr(mcp_shared, "_policy_session_key", lambda: "")
    caller = CallerContext(session_key=CHAT, from_gateway=True, tenant_nonce=number)
    judged = table.fabric.call_policy(
        req_id, {"name": "a"}, caller if has_block else None, 0.0, applies_policy=crews_own
    )
    assert judged is not None and not table.fabric.deferred
    assert gateway.reads == reads


def test_a_call_past_the_tables_bound_reads_at_once(table, gateway, monkeypatch):
    monkeypatch.setattr(mcp_shared_dispatch_fabric, "FABRIC_DEFERRED_PARKED_MAX", 1)
    assert table.ask(1, "dashboard:a", "a") is None
    assert table.ask(2, "dashboard:b", "b") is not None
    assert gateway.reads == ["dashboard:b"]


def test_a_waiting_call_counts_in_the_held_bytes_until_it_is_taken(table, monkeypatch):
    monkeypatch.setattr(mcp_shared_dispatch_fabric, "FABRIC_HELD_ARGS_BYTES_MAX", 100)
    assert table.ask(1, "dashboard:a", "a", size=60) is None
    assert table.ask(2, "dashboard:b", "b", size=60) is not None  # no room: it reads at once
    table.serve()
    assert table.woken.wait(FALLBACK_TIMEOUT_SECS)
    table.serve()
    assert not table.fabric.deferred
    assert table.ask(3, "dashboard:c", "c", size=60) is not None  # the first is in the queue
    table.fabric.forget_pending(table.pending.popleft()[0])
    assert table.ask(4, "dashboard:d", "d", size=60) is None


# -- what a client can send --------------------------------------------------------------


def test_no_client_can_send_the_outcome_of_its_own_read(loop):
    loop.read.answers[CHAT] = mcp_shared.ToolPolicy(frozenset({"a"}), "")
    frame = _tools_call(1, "a")
    frame["params"].update(_meta=_meta(CHAT, "n1"), policy={"excluded": [], "unresolved": ""})
    loop.harness.send(frame)
    loop.until_answered(1)
    assert "not available for this agent" in loop.text(1)
    assert loop.ran == []


def test_the_number_is_read_from_the_tenant_block_alone():
    meta = _meta(CHAT, "n1")
    assert _caller(CHAT, "n1").tenant_nonce == "n1"
    del meta[TENANT_META_KEY]
    caller = CallerContext.from_meta(meta)
    assert caller is not None and caller.tenant_nonce == ""
    # A separator, never an identity: nothing sends it on.
    assert build_caller_meta(_caller(CHAT, "n1")) == build_caller_meta(caller)

"""Kiro bot messaging is a built-in feature, not a chat app the policy governs.

No ``channels`` rule and no ``capabilities.messaging`` rule holds its start, events or
tools: only the Feature Preview turns it on or off. A policy that would have held it,
or a ``channels`` one with an entry that matches it, is logged at start as not limiting
it. An outside server that only takes its name is held by both.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install
from test_channel_host_bot_messaging import client  # noqa: F401 - ``client`` is a fixture

from kiro_crew.channel_host import boot, bot_messaging, bot_messaging_boot
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.slack.gateway import _channel_transport_permitted
from kiro_crew.testing.wait import await_until


def _policy(members: dict[str, Any], posture: dict[str, Any] | None = None) -> dict[str, Any]:
    channels: dict[str, Any] = {"members": members}
    if posture is not None:
        channels["posture"] = posture
    return {"version": 1, "boot": {"fail_closed": True}, "channels": channels}


#: A pinned conversation list (``allowed_channel_ids``) for one member.
def _pinned(member: str) -> dict[str, Any]:
    return {member: {"allowed_channel_ids": {"mode": "allow", "allow": ["C1"]}}}


ALLOW_SLACK = _policy({"mode": "allow", "allow": ["slack"]})
DENY_BOT_MESSAGING = _policy({"mode": "deny", "deny": ["bot-messaging"]})
DENY_ALL = _policy({"mode": "deny", "deny": ["*"]})
DENY_MESSAGING = {
    "version": 1,
    "boot": {"fail_closed": True},
    "capabilities": {"messaging": {"enabled": False}},
}


async def _start(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    started = asyncio.Event()

    async def run(*a: Any) -> None:
        started.set()
        await asyncio.Event().wait()  # runs until the stop cancels it

    monkeypatch.setattr(bot_messaging_boot, "_run_bot_messaging", run)
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"bot_messaging": True}
    orch = SimpleNamespace(_cfg=cfg, _channel_host_task=None, _bot_messaging_task=None)
    await bot_messaging_boot.start_bot_messaging(orch)
    await await_until(started, what="bot messaging's start")
    return orch


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("policy", "warned"),
    [
        (None, False),
        (ALLOW_SLACK, True),
        (_policy({"mode": "allow", "allow": []}), True),
        (DENY_ALL, True),
        (_policy({"mode": "deny", "deny": ["bot-*"]}), True),
        (_policy({"mode": "deny", "deny": ["telegram", "slack-*"]}), False),
        (DENY_BOT_MESSAGING, True),
        (_policy({"mode": "allow", "allow": ["slack", "Bot-Messaging"]}), True),
        (_policy({"mode": "allow", "allow": ["slack"], "deny": ["bot-messaging"]}), True),
        (_policy({"mode": "deny", "deny": []}, _pinned("bot-messaging")), True),
        (_policy({"mode": "deny", "deny": []}, _pinned("slack")), False),
    ],
    ids=[
        "no-policy",
        "allow-slack",
        "empty-allow",
        "deny-all",
        "deny-bot-star",
        "deny-others",
        "deny-it",
        "allow-it",
        "deny-it-beside-an-allow",
        "pin-its-conversations",
        "pin-another-apps-conversations",
    ],
)
async def test_no_channels_rule_holds_the_start(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    policy: dict[str, Any] | None,
    warned: bool,
) -> None:
    _install(policy)
    with caplog.at_level(logging.WARNING, logger=bot_messaging_boot.__name__):
        orch = await _start(monkeypatch)
    try:
        assert orch._bot_messaging_task is not None
        said = [r.getMessage() for r in caplog.records if "no longer limits" in r.getMessage()]
        assert bool(said) is warned
        assert all("bot_messaging setting" in line for line in said)
    finally:
        await boot.stop_channel_host(orch)


def test_the_warning_reads_both_halves_of_a_composed_ruleset() -> None:
    inner = SimpleNamespace(allow=(), deny=("bot-messaging",))
    composed = SimpleNamespace(outer=SimpleNamespace(allow=("slack",), deny=()), inner=inner)
    assert bot_messaging_boot._names(composed, bot_messaging.SERVER) is True
    # Matched as the channels policy matches a member: a pattern counts, in either list.
    for allow, deny in ((("*",), ()), ((), ("*",)), (("bot-*",), ()), ((), ("bot-*",))):
        ruleset = SimpleNamespace(allow=allow, deny=deny)
        assert bot_messaging_boot._names(ruleset, bot_messaging.SERVER) is True
    others = SimpleNamespace(allow=("slack",), deny=("slack-*", "teams"))
    assert bot_messaging_boot._names(others, bot_messaging.SERVER) is False


@pytest.mark.parametrize(("policy", "warned"), [(None, False), (DENY_MESSAGING, True)])
def test_a_denied_messaging_capability_is_logged_as_not_limiting_it(
    caplog: pytest.LogCaptureFixture, policy: dict[str, Any] | None, warned: bool
) -> None:
    _install(policy)
    with caplog.at_level(logging.WARNING, logger=bot_messaging_boot.__name__):
        assert bot_messaging_boot.warn_if_messaging_would_hold_it() is warned
    assert any("capabilities.messaging" in r.getMessage() for r in caplog.records) is warned


@pytest.mark.asyncio
async def test_every_bot_with_a_chat_may_post_whatever_the_policy() -> None:
    # The host's own answer to the server; an outside server's host asks both gates.
    name = bot_messaging.SERVER
    _install({**DENY_ALL, **DENY_MESSAGING})
    assert await bot_messaging_boot.bot_posts_permitted("dashboard:member-momo", name) is True
    assert await bot_messaging_boot.bot_posts_permitted("", name) is False
    _install(DENY_MESSAGING)
    assert await boot.bot_permitted("dashboard:member-momo", name) is False


def _facade_refusal(monkeypatch: pytest.MonkeyPatch, session: str, builtin: bool) -> str | None:
    """What a Bot's facade for a server named ``bot-messaging`` says to a tool call."""
    import kiro_crew.channel_host.facade_bridge as bridge_mod
    import kiro_crew.platform as platform_mod
    from kiro_crew.channel_host import connect

    seen: dict[str, Any] = {}

    class Bridge:
        def __init__(self, *a: Any, **kw: Any) -> None:
            seen.update(kw)

        def serve(self, stdin: Any) -> int:
            return 0

    monkeypatch.setattr(platform_mod, "boot_platform", lambda cfg: None)
    monkeypatch.setattr(bridge_mod, "ChannelBridge", Bridge)
    name = bot_messaging.SERVER
    assert connect._serve("http://127.0.0.1:1", "k", name, name, session, "", builtin) == 0
    return seen["refusal"]()


def test_the_facade_asks_no_rule_only_for_the_built_in_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A server that is merely named bot-messaging is still held by each of the two.
    bot = "dashboard:member-momo"
    _install(DENY_MESSAGING)
    assert _facade_refusal(monkeypatch, bot, True) is None
    assert "outbound messaging blocked" in (_facade_refusal(monkeypatch, bot, False) or "")
    _install(DENY_BOT_MESSAGING)
    assert _facade_refusal(monkeypatch, bot, True) is None
    assert "transport 'bot-messaging'" in (_facade_refusal(monkeypatch, bot, False) or "")


def test_the_facade_refuses_a_bot_with_no_chat_session(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(None)
    assert _facade_refusal(monkeypatch, "", True) == "this Bot has no chat session"


@pytest.mark.asyncio
@pytest.mark.parametrize("gate", ["host", "facade"])
@pytest.mark.parametrize("session", ["dashboard:member-momo", ""])
@pytest.mark.parametrize("write_fails", [False, True])
async def test_builtin_session_decision_is_audited_without_changing_the_answer(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    gate: str,
    session: str,
    write_fails: bool,
) -> None:
    _install(DENY_MESSAGING)
    caller_thread = threading.get_ident()
    audit_threads = []

    def write(**kwargs: Any) -> None:
        audit_threads.append(threading.get_ident())
        if write_fails:
            raise OSError("SEL unavailable")

    audit = Mock(side_effect=write)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: SimpleNamespace(log_governance_decision=audit))
    if gate == "host":
        assert await bot_messaging_boot.bot_posts_permitted(session, bot_messaging.SERVER) is bool(
            session
        )
    else:
        expected = None if session else "this Bot has no chat session"
        assert _facade_refusal(monkeypatch, session, True) == expected

    audit.assert_called_once_with(
        session_key=session,
        tool_name="channel_server",
        scope="bot_messaging.session",
        item=bot_messaging.SERVER,
        outcome="allowed" if session else "denied",
        reason="this Bot has a chat session" if session else "this Bot has no chat session",
    )
    assert (audit_threads[0] != caller_thread) is (gate == "host")
    assert capsys.readouterr() == ("", "")


def test_a_denied_messaging_capability_still_holds_the_core_messaging_tools() -> None:
    from kiro_crew import mcp_core

    _install(DENY_MESSAGING)
    for tool in ("send_message", "update_message", "send_notification", "dismiss_notification"):
        assert mcp_core._vet_messaging_governance("dashboard:member-momo", tool) is not None


@pytest.mark.asyncio
async def test_the_bots_page_loads_under_a_policy_that_does_not_name_it(
    client: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    # The /members page reads these routes. Under a channels allowlist that leaves
    # bot-messaging out, the start runs and each one loads, with no 503.
    _install(ALLOW_SLACK)
    bot_messaging.set_running(None)
    monkeypatch.setattr(bot_messaging, "BotMessaging", lambda *a: client.chat)
    orch = await _start(monkeypatch)
    try:
        assert bot_messaging.running() is client.chat
        for path in ("/v1/crew/bot-messaging/conversations", "/v1/crew/bot-messaging/users"):
            r = await client.get(path)
            body = await r.json()
            assert r.status == 200, (path, body)
            assert not (isinstance(body, dict) and "error" in body), path
    finally:
        await boot.stop_channel_host(orch)


@pytest.mark.asyncio
async def test_a_channel_server_entry_that_takes_its_name_keeps_its_conversation_list() -> None:
    # An outside chat app under the name: its events still go through the
    # channels gate and its pinned conversation list, as every chat app's do.
    from kiro_crew.channel_host.host import DROPPED

    _install(_policy({"mode": "deny", "deny": []}, _pinned(bot_messaging.SERVER)))

    def event(conversation: str) -> dict[str, Any]:
        return {"data": {"conversation_id": conversation}}

    gate = _channel_transport_permitted
    assert await boot.admit(gate, bot_messaging.SERVER, event("C1")) is True
    assert await boot.admit(gate, bot_messaging.SERVER, event("C9")) == DROPPED


def test_a_channel_server_entry_that_takes_its_name_is_still_held() -> None:
    # A channel_servers entry is an outside chat app whatever it is named, so the
    # channels allowlist that leaves the name out still holds it.
    _install(ALLOW_SLACK)
    assert _channel_transport_permitted(bot_messaging.SERVER) is False
    assert _channel_transport_permitted("slack") is True


def test_only_the_built_in_servers_gate_lets_every_conversation_through() -> None:
    # The same server package can run as an outside channel_servers entry: its
    # gate keeps the pinned conversation list. The built-in instance's gate, told
    # so on its command by the host that starts it, never by its name, does not.
    import io
    import json

    from kiro_crew.channel_host import posture_gate

    _install(_policy({"mode": "deny", "deny": []}, _pinned(bot_messaging.SERVER)))

    def answer(conversation: str, builtin: bool) -> bool:
        out = io.BytesIO()
        line = json.dumps({"ids": {"allowed_channel_ids": conversation}}).encode()
        posture_gate.run(bot_messaging.SERVER, io.BytesIO(line), out, builtin)
        return bool(json.loads(out.getvalue())["ok"])

    assert (answer("C1", False), answer("C9", False)) == (True, False)
    assert (answer("C1", True), answer("C9", True)) == (True, True)


@pytest.mark.parametrize("builtin", [True, False])
def test_the_host_marks_the_gate_built_in_only_on_its_own_server(
    builtin: bool, tmp_path: Any
) -> None:
    import json

    from kiro_crew.channel_host.host import ServerProcess
    from kiro_crew.channel_host.settings import ServerSpec

    spec = ServerSpec(bot_messaging.SERVER, ("python",), {}, "default", ())
    proc = ServerProcess(spec, tmp_path, dict, builtin=builtin)
    argv = json.loads(proc._child_env()["CHANNEL_POSTURE_GATE"])["argv"]
    assert ("--builtin" in argv) is builtin


@pytest.mark.parametrize("builtin", [False, True])
def test_a_pinned_list_holds_every_instance_of_the_package_but_the_built_in_one(
    builtin: bool, tmp_path: Any
) -> None:
    # The real chain: the gate command the host hands the server, run by the
    # server package's own gate client, asked about a conversation the pinned
    # list leaves out. A channel_servers entry running this package that sets
    # the built-in flag in its own env is overridden by the host's value.
    import json
    import sys

    from kiro_crew.channel_host.host import ServerProcess
    from kiro_crew.channel_host.settings import ServerSpec
    from kiro_crew.config.paths import config_dir
    from kirocrew_channel_bot_messaging.posture import PostureGate, parse_gate

    pinned = _policy({"mode": "deny", "deny": []}, _pinned(bot_messaging.SERVER))
    # The gate is its own process: it reads the ceiling from the data home.
    policy_file = config_dir() / "security_policy.json"
    policy_file.write_text(json.dumps(pinned), encoding="utf-8")
    forged = json.dumps(
        {
            "argv": [sys.executable, "-P", "-m", "kiro_crew.channel_host", "posture"]
            + ["--member", bot_messaging.SERVER, "--builtin"],
            "env": {},
        }
    )
    command = (sys.executable, "-m", "kirocrew_channel_bot_messaging")
    spec = ServerSpec(
        bot_messaging.SERVER, command, {"CHANNEL_POSTURE_GATE": forged}, "default", ()
    )
    env = ServerProcess(spec, tmp_path, dict, builtin=builtin)._child_env()
    spec_of = parse_gate(env["CHANNEL_POSTURE_GATE"])
    assert spec_of is not None
    gate = PostureGate(spec_of)
    try:
        assert gate.conversation("C1") is True
        assert gate.conversation("C9") is builtin
    finally:
        if gate._proc is not None:
            gate._proc.kill()
            gate._proc.wait()
        policy_file.unlink()

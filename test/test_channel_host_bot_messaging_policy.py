"""Kiro bot messaging is a built-in feature, not a chat app the ``channels`` policy governs.

No ``channels`` rule holds its start, events or posting: only the Feature Preview
turns it on or off, and each Bot's posting still asks its ``capabilities.messaging``
grant. A ``channels`` policy that refuses it as a chat app, or has an entry that
matches it, is logged at start as not limiting it.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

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


async def _start(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    started = asyncio.Event()

    async def run(*a: Any) -> None:
        started.set()
        await asyncio.Event().wait()  # runs until the stop cancels it

    monkeypatch.setattr(bot_messaging_boot, "_run_bot_messaging", run)
    orch = SimpleNamespace(_cfg=KiroCrewConfig(), _channel_host_task=None, _bot_messaging_task=None)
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


@pytest.mark.asyncio
async def test_posting_asks_only_the_bots_messaging_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.mcp_core_parts import governance as gov

    _install(DENY_BOT_MESSAGING)
    monkeypatch.setattr(gov, "_vet_messaging_governance", lambda s, k, **kw: None)
    assert await bot_messaging_boot.bot_posts_permitted("cli_chat", bot_messaging.SERVER) is True
    assert await bot_messaging_boot.bot_posts_permitted("", bot_messaging.SERVER) is False
    monkeypatch.setattr(gov, "_vet_messaging_governance", lambda s, k, **kw: "messaging is off")
    assert await bot_messaging_boot.bot_posts_permitted("cli_chat", bot_messaging.SERVER) is False


@pytest.mark.asyncio
async def test_a_crashed_messaging_check_refuses_a_bots_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # With no channels gate left, the messaging grant is the built-in server's only
    # check, so an error evaluating it refuses (host recheck and facade alike); an
    # outside server keeps the default.
    import kiro_crew.channel_host.facade_bridge as bridge_mod
    import kiro_crew.platform as platform_mod
    from kiro_crew.channel_host import connect
    from kiro_crew.mcp_core_parts import governance as gov

    asked: list[bool] = []

    def vet(session: str, tool: str, fail_closed: bool = False) -> str | None:
        asked.append(fail_closed)
        return None

    monkeypatch.setattr(gov, "_vet_messaging_governance", vet)
    monkeypatch.setattr(gov, "_vet_channel_governance", lambda *a, **kw: None)
    monkeypatch.setattr(platform_mod, "boot_platform", lambda cfg: None)
    assert await bot_messaging_boot.bot_posts_permitted("cli_chat", bot_messaging.SERVER) is True
    seen: dict[str, Any] = {}

    class Bridge:
        def __init__(self, *a: Any, **kw: Any) -> None:
            seen.update(kw)

        def serve(self, stdin: Any) -> int:
            return 0

    monkeypatch.setattr(bridge_mod, "ChannelBridge", Bridge)
    for builtin in (True, False):
        connect._serve("http://127.0.0.1:1", "k", "s", "s", "cli_chat", "", builtin)
        seen["refusal"]()
    assert asked == [True, True, False]


@pytest.mark.parametrize(
    ("builtin", "messaging", "refusal"),
    [
        (True, None, None),
        (False, None, "channels"),
        (True, "messaging is off", "messaging is off"),
        (False, "messaging is off", "messaging is off"),
    ],
)
def test_the_bots_tool_server_skips_the_channels_gate_only_when_built_in(
    monkeypatch: pytest.MonkeyPatch, builtin: bool, messaging: str | None, refusal: str | None
) -> None:
    # A refusal names its real reason: a capabilities.messaging denial is never
    # reported as a channels one, and the built-in server is asked no channels rule.
    import kiro_crew.channel_host.facade_bridge as bridge_mod
    import kiro_crew.platform as platform_mod
    from kiro_crew.channel_host import connect
    from kiro_crew.mcp_core_parts import governance as gov

    _install(DENY_BOT_MESSAGING)
    monkeypatch.setattr(platform_mod, "boot_platform", lambda cfg: None)
    monkeypatch.setattr(gov, "_vet_messaging_governance", lambda s, k, **kw: messaging)
    seen: dict[str, Any] = {}

    class Bridge:
        def __init__(self, *a: Any, **kw: Any) -> None:
            seen.update(kw)

        def serve(self, stdin: Any) -> int:
            return 0

    monkeypatch.setattr(bridge_mod, "ChannelBridge", Bridge)
    url = "http://127.0.0.1:1"
    assert (
        connect._serve(
            url, "k", bot_messaging.SERVER, bot_messaging.SERVER, "cli_chat", "", builtin
        )
        == 0
    )
    why = seen["refusal"]()
    if refusal == "channels":
        assert why and "transport 'bot-messaging'" in why
    else:
        assert why == refusal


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

    from kirocrew_channel_bot_messaging.posture import PostureGate, parse_gate

    from kiro_crew.channel_host.host import ServerProcess
    from kiro_crew.channel_host.settings import ServerSpec

    from kiro_crew.config.paths import config_dir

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

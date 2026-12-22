"""Kiro bot messaging under a ``channels`` policy, through the gateway's real gates.

Bot messaging is built in and on by default: a ``channels`` allowlist that does not
name ``bot-messaging`` does not hold it, while an explicit deny still does. Only its
own start, events and posting ask the gates in that built-in form.
"""

from __future__ import annotations

import asyncio
import functools
from types import SimpleNamespace
from typing import Any

import pytest
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install

from kiro_crew.channel_host import boot, bot_messaging, bot_messaging_boot
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.mcp_core_parts.governance import _vet_channel_governance, channels_refuses
from kiro_crew.platform.governance import Decision
from kiro_crew.slack.gateway import _channel_transport_permitted
from kiro_crew.testing.wait import await_until

ALLOW_SLACK = {
    "version": 1,
    "boot": {"fail_closed": True},
    "channels": {"members": {"mode": "allow", "allow": ["slack"]}},
}
DENY_BOT_MESSAGING = {
    "version": 1,
    "boot": {"fail_closed": True},
    "channels": {"members": {"mode": "deny", "deny": ["bot-messaging"]}},
}


#: The gateway's start gate as bot messaging's own start and events ask it.
BUILTIN_GATE = functools.partial(_channel_transport_permitted, builtin=True)


def _posting(member: str, *, builtin: bool) -> str | None:
    return _vet_channel_governance("cli_chat", member, "channel_server", builtin=builtin)


def test_an_allowlist_that_does_not_name_it_does_not_hold_it() -> None:
    _install(ALLOW_SLACK)
    assert BUILTIN_GATE(bot_messaging.SERVER) is True
    assert _posting(bot_messaging.SERVER, builtin=True) is None


def test_a_channel_server_entry_that_takes_its_name_is_still_held() -> None:
    # A channel_servers entry's member is the name the owner writes, so only the
    # built-in callers get the built-in reading; the same name asked plainly is an
    # outside chat app the allowlist leaves out.
    _install(ALLOW_SLACK)
    assert _channel_transport_permitted(bot_messaging.SERVER) is False
    assert _posting(bot_messaging.SERVER, builtin=False) is not None
    assert _channel_transport_permitted("telegram") is False


def test_an_explicit_deny_holds_it() -> None:
    _install(DENY_BOT_MESSAGING)
    assert BUILTIN_GATE(bot_messaging.SERVER) is False
    assert _posting(bot_messaging.SERVER, builtin=True) is not None
    assert _channel_transport_permitted("slack") is True


def test_only_a_binding_refusal_holds_the_built_in_reading() -> None:
    error = Decision(False, "governance error; denied (fail-closed)", rule="default")
    assert channels_refuses(error, builtin=True) is True
    miss = Decision(False, "not in allow-set", rule="rule1-allow", layer="policy")
    assert channels_refuses(miss, builtin=True) is False
    assert channels_refuses(miss) is True
    assert channels_refuses(Decision(True, "ok")) is False


@pytest.mark.asyncio
async def test_the_channel_host_hands_bot_messaging_its_built_in_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[Any] = []

    async def start(orch: Any, permitted: Any) -> None:
        asked.append(permitted)

    monkeypatch.setattr(bot_messaging_boot, "start_bot_messaging", start)
    orch = SimpleNamespace(_cfg=KiroCrewConfig(), _channel_host_task=None)
    await boot.start_channel_host(
        orch, _channel_transport_permitted, builtin_permitted=BUILTIN_GATE
    )
    assert asked == [BUILTIN_GATE]


@pytest.mark.asyncio
async def test_a_fresh_install_starts_it_under_an_allowlist_without_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(ALLOW_SLACK)
    started = asyncio.Event()

    async def run(*a: Any) -> None:
        started.set()
        await asyncio.Event().wait()  # runs until the stop cancels it

    monkeypatch.setattr(bot_messaging_boot, "_run_bot_messaging", run)
    orch = SimpleNamespace(_cfg=KiroCrewConfig(), _channel_host_task=None, _bot_messaging_task=None)
    await bot_messaging_boot.start_bot_messaging(orch, BUILTIN_GATE)
    try:
        await await_until(started, what="bot messaging's start")
        assert bot_messaging.not_started() is None
    finally:
        await boot.stop_channel_host(orch)


@pytest.mark.asyncio
async def test_an_explicit_deny_holds_the_start_and_says_why() -> None:
    from kiro_crew.dashboard import crew_api_bot_messaging as api

    _install(DENY_BOT_MESSAGING)
    orch = SimpleNamespace(_cfg=KiroCrewConfig(), _bot_messaging_task=None)
    await bot_messaging_boot.start_bot_messaging(orch, BUILTIN_GATE)
    assert orch._bot_messaging_task is None and bot_messaging.running() is None
    with pytest.raises(api._Refused) as refused:
        api._chat()
    assert str(refused.value) == bot_messaging.POLICY_REFUSED


def test_the_deny_all_profile_fallback_holds_it() -> None:
    # An unreadable profile falls back to deny-all; that must hold bot messaging
    # too, not read as an allowlist that merely leaves it out.
    from kiro_crew.platform.governance import resolve
    from kiro_crew.platform.governance_parts.carriers import deny_all_profile

    for member in (bot_messaging.SERVER, "slack"):
        decision = resolve(None, deny_all_profile(), "channels", member)
        assert channels_refuses(decision, builtin=True) is True
        assert channels_refuses(decision) is True


class _Sel:
    def __init__(self, fail: bool = False) -> None:
        self.rows: list[dict[str, Any]] = []
        self.fail = fail

    def log_governance_decision(self, **row: Any) -> None:
        if self.fail and row.get("critical"):
            raise OSError("SEL file unwritable")
        self.rows.append(row)


def test_a_built_in_post_past_an_allowlist_is_audited_or_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import kiro_crew.sel as sel_mod

    _install(ALLOW_SLACK)
    written = _Sel()
    monkeypatch.setattr(sel_mod, "sel", lambda: written)
    assert _posting(bot_messaging.SERVER, builtin=True) is None
    (row,) = written.rows
    assert row["outcome"] == "allowed" and row["critical"] is True
    assert row["session_key"] == "cli_chat" and row["item"] == bot_messaging.SERVER
    # The grant is never made unaudited: a record that cannot be written refuses.
    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel(fail=True))
    assert _posting(bot_messaging.SERVER, builtin=True) is not None


@pytest.mark.parametrize(
    "rules",
    [
        [{"capability": "messaging_channel", "effect": "deny"}],
        [{"capability": "messaging_channel", "effect": "deny", "match": ["bot-messaging"]}],
    ],
    ids=["deny-all", "lone-deny-match"],
)
def test_an_enterprise_policy_that_allows_no_channel_holds_it(rules: list[dict[str, Any]]) -> None:
    # The enterprise translator writes "no channel" as a deny of every member, an
    # explicit deny, so it holds bot messaging as it holds every other chat app.
    from kiro_crew.platform import enterprise_policy_translate as t
    from kiro_crew.platform.governance import ScopedRuleset

    row = t.MANAGED["messaging_channel"]
    members = t._control(rules, "messaging_channel", row)
    assert members == {"mode": "deny", "deny": ["*"]}
    for member in (bot_messaging.SERVER, "slack"):
        decision = ScopedRuleset.from_dict(members).permits(member)
        assert channels_refuses(decision, builtin=True) is True
        assert channels_refuses(decision) is True


def test_every_built_in_post_is_audited(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.sel as sel_mod

    allow_it = {
        "version": 1,
        "boot": {"fail_closed": True},
        "channels": {"members": {"mode": "allow", "allow": ["slack", "bot-messaging"]}},
    }
    # An allowlist that names it: the evaluator's permit, still recorded and critical.
    _install(allow_it)
    written = _Sel()
    monkeypatch.setattr(sel_mod, "sel", lambda: written)
    assert _posting(bot_messaging.SERVER, builtin=True) is None
    (row,) = written.rows
    assert row["outcome"] == "allowed" and row["critical"] is True
    assert "built in" not in row["reason"]
    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel(fail=True))
    assert _posting(bot_messaging.SERVER, builtin=True) is not None
    # Nothing governs channels: recorded best-effort, and a failed write never refuses.
    _install(None)
    written = _Sel()
    monkeypatch.setattr(sel_mod, "sel", lambda: written)
    assert _posting(bot_messaging.SERVER, builtin=True) is None
    (row,) = written.rows
    assert row["outcome"] == "allowed" and row["critical"] is False
    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel(fail=True))
    assert _posting(bot_messaging.SERVER, builtin=True) is None


@pytest.mark.asyncio
async def test_the_hosts_posting_recheck_writes_no_audit_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The host asks every 30 s whether each Bot may post; that is not a post, so
    # only the facade's real tool calls are recorded.
    import kiro_crew.sel as sel_mod

    _install(ALLOW_SLACK)
    written = _Sel()
    monkeypatch.setattr(sel_mod, "sel", lambda: written)
    monkeypatch.setattr(
        "kiro_crew.mcp_core_parts.governance._vet_messaging_governance", lambda s, k: None
    )
    assert await boot.bot_permitted("cli_chat", bot_messaging.SERVER, builtin=True) is True
    assert written.rows == []
    assert _posting(bot_messaging.SERVER, builtin=True) is None
    assert len(written.rows) == 1


def test_a_governance_error_refuses_a_built_in_post(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.platform import governance_profiles as gp

    _install(ALLOW_SLACK)

    def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("profile store unreadable")

    monkeypatch.setattr(gp, "resolve_active_scope", broken)
    # Built in: an error must refuse, since an allowlist miss would not.
    assert _posting(bot_messaging.SERVER, builtin=True) is not None
    # A chat app's post keeps its fail-open degrade.
    assert _posting("slack", builtin=False) is None


@pytest.mark.parametrize(
    ("rules", "held"),
    [
        (
            [
                {"capability": "messaging_channel", "effect": "allow", "match": ["slack"]},
                {"capability": "messaging_channel", "effect": "deny", "match": ["bot-messaging"]},
            ],
            True,
        ),
        ([{"capability": "messaging_channel", "effect": "deny", "exclude": ["slack"]}], True),
        ([{"capability": "messaging_channel", "effect": "allow", "match": ["slack"]}], False),
    ],
    ids=["allow-slack-deny-bot-messaging", "deny-all-but-slack", "allow-slack-alone"],
)
def test_an_enterprise_deny_beside_an_allow_holds_it(
    rules: list[dict[str, Any]], held: bool
) -> None:
    # A deny beside an allow stays in the allow-mode list: it permits nothing more
    # or less, but a member it names is an explicit deny, which holds bot messaging.
    from kiro_crew.platform import enterprise_policy_translate as t
    from kiro_crew.platform.governance import ScopedRuleset

    members = t._control(rules, "messaging_channel", t.MANAGED["messaging_channel"])
    ruleset = ScopedRuleset.from_dict(members)
    assert ruleset.permits("slack").permitted is True
    assert ruleset.permits("telegram").permitted is False
    decision = ruleset.permits(bot_messaging.SERVER)
    assert channels_refuses(decision, builtin=True) is held
    assert channels_refuses(decision) is True


def test_a_local_allowlist_that_names_it_in_deny_holds_it() -> None:
    _install(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "channels": {
                "members": {"mode": "allow", "allow": ["slack"], "deny": ["bot-messaging"]}
            },
        }
    )
    assert BUILTIN_GATE(bot_messaging.SERVER) is False
    assert _channel_transport_permitted("slack") is True

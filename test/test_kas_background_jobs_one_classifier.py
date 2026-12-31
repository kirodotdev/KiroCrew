"""KAS background jobs: one classifier names every kind of chat, a native Slack thread too.

A native Slack thread (``slack:<thread ts>``) is a kind ``chat_kind`` returns
(``CHAT_SLACK_THREAD``) and ``JOB_CHAT_KINDS`` lists, so ``chat_gets_jobs`` is the only
rule every caller reads: the session start, the warm-pool choice, the dashboard's job
list and the Slack wake watch. Pinned here, row by row: each kind gets jobs exactly
where it did when a second check added Slack threads beside ``chat_gets_jobs``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.constants import CHANNEL_SESSION_NAMESPACES

_CAPS = {"_meta": {"kiro": {"extensionMethods": list(bt.JOB_CLIENT_METHODS)}}}
_CONDUCTOR = "kirocrew-conductor"
_THREAD = "1700000000.000100"
_UNBOUND = f"slack:{_THREAD}"
_BOUND = "slack:1700000000.000200"
_NEVER = "slack:1700000000.000300"


@pytest.fixture(autouse=True)
def _gate(_floor_monkeypatch):
    import kiro_crew.crew_mode as crew_mode

    patch = _floor_monkeypatch.setattr
    patch(crew_mode, "conductor_agents", lambda cfg=None: frozenset({_CONDUCTOR}))
    patch(jobs, "started_turns_on", lambda cfg=None: True)
    # Its Bot is in Trust (``test_kas_background_jobs_bots.py`` has the other modes).
    patch(bt, "_bot_worker_without_trust", lambda key, agent: False)
    patch(bt, "_SLACK_BINDINGS", {})
    bt.note_slack_binding(_UNBOUND, bound=False)  # its typed turn ran with no Bot binding
    bt.note_slack_binding(_BOUND, bound=True)  # `!bot` or a channel's Crew agent record


_HEX = "0123456789abcdef0123456789abcdef"

# (key, agent) -> (kind, gets jobs).
_EVERY_KIND = [
    ("dashboard:chat-1", "kirocrew", bt.CHAT_PLAIN, True),
    ("dashboard_chat-1", "default", bt.CHAT_PLAIN, True),
    ("dashboard:chat-1", "kirocrew-worker", bt.CHAT_WORKER, True),
    ("dashboard:chat-1", _CONDUCTOR, bt.CHAT_CONDUCTOR, True),
    ("dashboard:member-ada", "kirocrew", bt.CHAT_BOT, False),
    ("dashboard:member-ada", "kirocrew-mate-conductor", bt.CHAT_BOT, True),  # a Bot's thread
    ("dashboard:chat-1", "kirocrew-mate-worker", bt.CHAT_WORKER, True),  # its Bot in Trust
    ("dashboard:chat-1", "kirocrew-mate-conductor", bt.CHAT_BOT, False),
    ("dashboard:member-ada", "kirocrew-mate-worker", bt.CHAT_BOT, False),
    ("cron:nightly", "kirocrew-mate-worker", bt.CHAT_BOT, False),
    ("subagent:abc", "kirocrew-mate-worker", bt.CHAT_BOT, False),
    (_UNBOUND, "default", bt.CHAT_SLACK_THREAD, True),
    (_UNBOUND, "kirocrew", bt.CHAT_SLACK_THREAD, True),
    (_UNBOUND, "kirocrew-worker", bt.CHAT_CHANNEL, False),
    (_UNBOUND, _CONDUCTOR, bt.CHAT_CHANNEL, False),
    (_UNBOUND, "kirocrew-mate-worker", bt.CHAT_BOT, False),
    (_UNBOUND, "kirocrew-mate-conductor", bt.CHAT_BOT, False),
    (_BOUND, "default", bt.CHAT_CHANNEL, False),
    (_NEVER, "default", bt.CHAT_CHANNEL, False),
    (f"slack:dm:{_THREAD}", "default", bt.CHAT_CHANNEL, False),
    ("slack:C1:1.2", "kirocrew", bt.CHAT_CHANNEL, False),
    ("slack:not-a-ts", "default", bt.CHAT_CHANNEL, False),
    ("discord:9", "kirocrew-worker", bt.CHAT_CHANNEL, False),
    ("cron:nightly", "kirocrew", bt.CHAT_CRON, False),
    (f"cron:{_THREAD}", "default", bt.CHAT_CRON, False),
    ("subagent:abc", "kirocrew", bt.CHAT_SUBAGENT, False),
    # A chat that runs one API turn: nobody reads there again once it ends.
    (f"dashboard:resp-{_HEX}", "kirocrew", "one_turn", False),
    (f"dashboard:resp-{_HEX}", "kirocrew-worker", "one_turn", False),
    (f"dashboard:resp-{_HEX}", "kirocrew-mate-worker", "one_turn", False),
    (f"dashboard:resp-g-{_HEX}", "kirocrew", "one_turn", False),
    (f"dashboard:resp-r-{_HEX}", "kirocrew", "one_turn", False),
    (f"dashboard:oai-chatcmpl-{_HEX}", "kirocrew", "one_turn", False),
    ("dashboard:resp-notes", "kirocrew", bt.CHAT_PLAIN, True),  # a person's own chat
    ("side:chat-1:1", "kirocrew", bt.CHAT_OTHER, False),
    (_THREAD, "default", bt.CHAT_OTHER, False),  # a bare legacy thread key
    ("", "kirocrew", bt.CHAT_OTHER, False),
] + [
    (f"{namespace}:{_THREAD}", "default", bt.CHAT_CHANNEL, False)
    for namespace in sorted(CHANNEL_SESSION_NAMESPACES)
    if namespace != "slack"
]


@pytest.mark.parametrize(("key", "agent", "kind", "gets"), _EVERY_KIND)
def test_every_kind_of_chat_gets_jobs_exactly_where_this_table_says(key, agent, kind, gets):
    assert bt.chat_kind(key, agent) == kind
    assert (kind in bt.JOB_CHAT_KINDS or bt.is_bot_thread(key, agent)) is gets
    # Every caller reads the one rule.
    assert bt.chat_gets_jobs(key, agent) is gets
    assert jobs.chat_gets_jobs(key, agent) is gets
    assert jobs.session_gets_jobs(key, agent, _CAPS) is gets
    assert bt.jobs_need_cold_start(key, agent) is gets


@pytest.mark.parametrize(("key", "agent", "kind", "gets"), _EVERY_KIND)
def test_the_slack_wake_watch_reads_the_same_kind(monkeypatch, key, agent, kind, gets):
    from kiro_crew.slack import wake_turns

    bound: list[str] = []
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sess-1", bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: True)
    monkeypatch.setattr(bt.STORE, "bind", lambda sid, k, _cb: bound.append(k))
    wake_turns.watch(
        SimpleNamespace(),
        slack=None,
        sessions=None,
        channel="C1",
        thread_ts=_THREAD,
        reply_ts=_THREAD,
        team_id="T1",
        session_key=key,
        agent=agent,
        spec_agent=agent,
        approval_mode="ask",
        skip=True,  # stop once the gate passed: no runner
    )
    assert (bound == [key]) is (kind == bt.CHAT_SLACK_THREAD)


def test_the_second_classifier_is_gone():
    for name in ("is_native_slack_chat", "chat_type_gets_jobs", "_SLACK_THREAD_TS"):
        assert not hasattr(jobs, name)
    assert not hasattr(bt, "native_slack_gets_jobs")
    assert bt.CHAT_SLACK_THREAD in bt.JOB_CHAT_KINDS


def test_a_native_thread_takes_the_another_crew_check_on_the_same_path(monkeypatch):
    """A binding read that fails keeps a thread off, as it keeps a worker off."""
    from kiro_crew import remote_dispatch_mailbox as mailbox

    assert bt.chat_gets_jobs(_UNBOUND, "default") is True
    monkeypatch.setattr(mailbox, "read_binding", lambda *_a, **_k: (_ for _ in ()).throw(OSError()))
    assert bt.chat_gets_jobs(_UNBOUND, "default") is False
    assert jobs.session_gets_jobs(_UNBOUND, "default", _CAPS) is False

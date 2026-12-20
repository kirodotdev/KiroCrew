"""The session head: a new chat's session-stable blocks ride in the KAS agent prompt.

Decision: ``docs/request-for-change/rfc-kas-session-head-in-agent-prompt.md``. The
head is built only for the default agent with the managed prompt stub on a dashboard
key, and only for a session its claim starts or loads for a dashboard turn; each
block leaves the first message only when the session records exactly that text; and
a resumed chat whose session cannot hold the head any more gets its agent prompt
back.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew import agent_sdk, session_head
from kiro_crew.acp.types import PROVIDER_LABEL_KAS
from kiro_crew.agent_parts.spec_build import _NATIVE_PROMPT_STUB
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly import agent_spec
from kiro_crew.essential_delivery import EssentialDelivery
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

KEY = "dashboard:head-chat"
#: The interface a head is built for, as a dashboard turn's claim names it.
DASHBOARD = "dashboard"
STUB_SPEC = {"name": "kirocrew", "prompt": _NATIVE_PROMPT_STUB}
AGENT_BLOCK = "[AGENT SYSTEM PROMPT]"
RULES_BLOCK = "[CRITICAL RULES"
TOOLS_BLOCK = "[TOOL NAMES]"


@pytest.fixture
def fixed_readings(monkeypatch):
    """Pin the host-derived prompt tokens, so the head and the turn read the same values."""
    for owner in (agent_spec, ContextBuilder):
        monkeypatch.setattr(owner, "_live_cap_figure", staticmethod(lambda: "4"))
        monkeypatch.setattr(owner, "_live_computer_use_gate", staticmethod(lambda: False))
    monkeypatch.setattr(agent_spec, "_live_browser_gate", lambda: True)
    # Admit the provider double below, as the real provider classes are admitted.
    monkeypatch.setattr(agent_sdk, "context_provider_of", lambda value: value)


def _kas_provider(recorded: dict[str, str], *, started: bool = False):
    """A KAS session whose runtime recorded *recorded*; no process."""
    return SimpleNamespace(
        session_head_started=started,
        session_head_held=session_head.applied(recorded),
        essential_delivery=EssentialDelivery(),
        context_provider_type=PROVIDER_LABEL_KAS,
        cwd="",
        native_context_documents=dict(recorded),
        native_steering=True,
        member_dispatch_mounted=None,
        loads_project_memory=False,
        served_model="",
    )


def _recorded(blocks) -> dict[str, str]:
    """What the runtime records off the wire definition the head was sent in."""
    held: dict[str, str] = {}
    prompt = session_head.with_head([{"id": "kirocrew"}], blocks)[0]["prompt"]
    session_head.record(held, "kirocrew", prompt)
    return held


def _turn(
    tmp_path,
    provider,
    *,
    resumed: bool = False,
    agent: str | None = None,
    runtime_source: str = DASHBOARD,
) -> str:
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    msg, _ = builder.build_message(
        "hello",
        True,
        KEY,
        agent=agent,
        resumed=resumed,
        provider_type=PROVIDER_LABEL_KAS,
        runtime_source=runtime_source,
        context_provider=provider,
    )
    return msg


def test_the_head_holds_the_three_blocks_and_parses_back(fixed_readings):
    blocks = session_head.head_blocks("kirocrew", STUB_SPEC, KEY, PROVIDER_LABEL_KAS, DASHBOARD)
    assert [key for key, _ in blocks] == [
        session_head.AGENT_PROMPT_KEY,
        session_head.RULES_KEY,
        session_head.TOOL_NAMES_KEY,
    ]
    prompt = session_head.with_head([{"id": "kirocrew"}], blocks)[0]["prompt"]
    assert prompt == session_head.fold(session_head.head_prompt(blocks))
    assert prompt.endswith(session_head.HEAD_NOTE)
    assert session_head.parse(prompt) == tuple((k, session_head.fold(t)) for k, t in blocks)
    assert session_head.parse(prompt[: -len(session_head.HEAD_NOTE)]) == ()
    # The runtime appends a remote-workspace notice after the head; it is still a head.
    noticed = prompt + "\n\nThis session runs in a remote workspace.\n"
    assert session_head.parse(noticed) == session_head.parse(prompt)


@pytest.mark.parametrize(
    ("agent", "spec", "key"),
    [
        ("gpu-dev", {"name": "gpu-dev", "prompt": "You are the gpu-dev agent."}, KEY),
        ("gpu-dev", {"name": "gpu-dev", "prompt": _NATIVE_PROMPT_STUB}, KEY),
        ("kirocrew", {"name": "kirocrew", "prompt": "You are my own assistant."}, KEY),
        ("kirocrew", {"name": "kirocrew"}, KEY),
        ("kirocrew", STUB_SPEC, "cron:nightly"),
        ("kirocrew", STUB_SPEC, "subagent:abc"),
        ("kirocrew", STUB_SPEC, "1712345678.000100"),
        ("kirocrew", STUB_SPEC, ""),
    ],
    ids=[
        "custom-agent-own-prompt",
        "custom-agent-stub",
        "default-agent-person-prompt",
        "default-agent-no-prompt",
        "cron",
        "subagent",
        "slack-thread",
        "no-key",
    ],
)
def test_no_head_off_the_default_agent_stub_and_dashboard(fixed_readings, agent, spec, key):
    assert session_head.head_blocks(agent, spec, key, PROVIDER_LABEL_KAS, DASHBOARD) == ()


@pytest.mark.parametrize("source", ["", "discord", "slack", "telegram", "teams", "cron", "web"])
def test_no_head_for_a_session_claimed_for_another_interfaces_turn(fixed_readings, source):
    """A dashboard chat's key alone earns no head: the turn the session starts or
    loads for is the dashboard's, or the head's dashboard rules would sit ahead of
    the rules that turn's message carries. A source nobody named is not the dashboard."""
    assert session_head.head_blocks("kirocrew", STUB_SPEC, KEY, PROVIDER_LABEL_KAS, source) == ()
    assert session_head.head_blocks("kirocrew", STUB_SPEC, KEY, PROVIDER_LABEL_KAS, DASHBOARD)


@pytest.mark.parametrize(
    ("mode", "named"),
    [
        ("persistent", DASHBOARD),
        ("", DASHBOARD),
        (None, DASHBOARD),
        ("temporary", ""),
        ("incognito", ""),
    ],
)
def test_a_chat_that_does_not_resume_natively_names_no_source(mode, named):
    """A Temporary or Incognito chat is never claimed for the dashboard, so it never
    holds a head a later channel turn would have to drop."""
    assert session_head.claim_source_for(DASHBOARD, mode) == named


def test_a_claim_names_its_source_only_while_it_runs():
    """No claim names no source; a start the claim awaits or schedules reads its name."""
    import asyncio

    async def started_by_the_claim() -> str:
        return session_head.claim_source()

    async def claim() -> tuple[str, str]:
        with session_head.claimed_for(DASHBOARD):
            task = asyncio.ensure_future(started_by_the_claim())
            inline = await started_by_the_claim()
        return inline, await task

    assert session_head.claim_source() == ""
    assert asyncio.run(claim()) == (DASHBOARD, DASHBOARD)
    with session_head.claimed_for(DASHBOARD):
        with session_head.claimed_for("slack"):
            assert session_head.claim_source() == "slack"
        assert session_head.claim_source() == DASHBOARD
    assert session_head.claim_source() == ""


def test_the_head_replaces_only_the_default_agents_own_prompt(fixed_readings):
    blocks = session_head.head_blocks("kirocrew", STUB_SPEC, KEY, PROVIDER_LABEL_KAS, DASHBOARD)
    target = {"id": "reviewer", "prompt": "You review."}
    batch = [{"id": "kirocrew", "prompt": _NATIVE_PROMPT_STUB}, target]
    out = session_head.with_head(batch, blocks)
    assert out[0]["prompt"] == session_head.fold(session_head.head_prompt(blocks))
    assert out[1] is target
    assert batch[0]["prompt"] == _NATIVE_PROMPT_STUB
    switched = [{"id": "gpu-dev", "prompt": "You are the gpu-dev agent."}]
    assert session_head.with_head(switched, blocks) is switched


def test_a_head_is_recorded_only_for_the_default_agent(fixed_readings):
    blocks = session_head.head_blocks("kirocrew", STUB_SPEC, KEY, PROVIDER_LABEL_KAS, DASHBOARD)
    prompt = session_head.with_head([{"id": "kirocrew"}], blocks)[0]["prompt"]
    held: dict[str, str] = {}
    session_head.record(held, "gpu-dev", prompt)
    assert held == {}
    session_head.record(held, "kirocrew", "You are the gpu-dev agent.")
    assert held == {}
    session_head.record(held, "kirocrew", prompt)
    assert session_head.applied(held)


def test_a_fresh_turn_leaves_out_exactly_the_blocks_the_head_holds(tmp_path, fixed_readings):
    blocks = session_head.head_blocks("kirocrew", STUB_SPEC, KEY, PROVIDER_LABEL_KAS, DASHBOARD)
    # Control: with nothing recorded, the first message carries all three blocks.
    control = _turn(tmp_path, _kas_provider({}))
    assert AGENT_BLOCK in control and RULES_BLOCK in control and TOOLS_BLOCK in control
    msg = _turn(tmp_path, _kas_provider(_recorded(blocks)))
    assert AGENT_BLOCK not in msg and RULES_BLOCK not in msg and TOOLS_BLOCK not in msg
    assert "[CURRENT DATE]" in msg and "hello" in msg


def test_the_held_blocks_keep_their_charge_on_memory_admission(
    tmp_path, fixed_readings, monkeypatch
):
    from kiro_crew.context_assembly import budget

    charged: list[int] = []
    admit = budget.admit_background

    def spy(blocks, *, protected_chars, **kwargs):
        charged.append(protected_chars)
        return admit(blocks, protected_chars=protected_chars, **kwargs)

    monkeypatch.setattr(budget, "admit_background", spy)
    blocks = session_head.head_blocks("kirocrew", STUB_SPEC, KEY, PROVIDER_LABEL_KAS, DASHBOARD)
    _turn(tmp_path, _kas_provider({}))
    _turn(tmp_path, _kas_provider(_recorded(blocks)))
    assert len(charged) == 2 and charged[0] == charged[1]


def test_a_block_whose_record_differs_is_sent_as_before(tmp_path, fixed_readings):
    recorded = _recorded(
        session_head.head_blocks("kirocrew", STUB_SPEC, KEY, PROVIDER_LABEL_KAS, DASHBOARD)
    )
    recorded[session_head.RULES_KEY] += " "
    msg = _turn(tmp_path, _kas_provider(recorded))
    assert msg.count(RULES_BLOCK) == 1
    assert AGENT_BLOCK not in msg and TOOLS_BLOCK not in msg


def test_a_resume_that_lost_the_head_gets_the_agent_prompt_back(tmp_path, fixed_readings):
    plain = _turn(tmp_path, _kas_provider({}), resumed=True)
    assert AGENT_BLOCK not in plain
    resent = _turn(tmp_path, _kas_provider({}, started=True), resumed=True)
    contract = dict(
        session_head.head_blocks("kirocrew", STUB_SPEC, KEY, PROVIDER_LABEL_KAS, DASHBOARD)
    )
    block = session_head.agent_prompt_block(contract[session_head.AGENT_PROMPT_KEY])
    assert str(resent).count(session_head.fold(block)) == 1
    # The re-sent block precedes the resume marker, which names no place for it.
    start = resent.index("[SESSION RESUMED")
    marker = resent[start : resent.index("]\n", start)]
    assert resent.index(AGENT_BLOCK) < start
    assert "above" not in marker and "below" not in marker
    # The resume message re-anchors the critical rules on every slim resume, so a
    # head-started chat keeps them too.
    assert RULES_BLOCK in resent
    blocks = session_head.head_blocks("kirocrew", STUB_SPEC, KEY, PROVIDER_LABEL_KAS, DASHBOARD)
    held = _turn(tmp_path, _kas_provider(_recorded(blocks), started=True), resumed=True)
    assert AGENT_BLOCK not in held


def test_a_channel_resume_of_a_head_started_chat_gets_its_prompt_and_the_channels_rules(
    tmp_path, fixed_readings
):
    """A chat that started with a head and is resumed from a channel is sent no head,
    so its resume message carries the agent prompt and that channel's own rules, and
    nothing of the dashboard's rules reaches the turn."""
    from kiro_crew.context_assembly import output_contract

    resumed = _turn(
        tmp_path, _kas_provider({}, started=True), resumed=True, runtime_source="discord"
    )
    contract = dict(
        session_head.head_blocks("kirocrew", STUB_SPEC, KEY, PROVIDER_LABEL_KAS, DASHBOARD)
    )
    block = session_head.agent_prompt_block(contract[session_head.AGENT_PROMPT_KEY])
    assert str(resumed).count(session_head.fold(block)) == 1
    assert session_head.fold(output_contract._CRITICAL_RULES_CHANNEL) in resumed
    assert session_head.fold(output_contract._DIFF_RULE_DASHBOARD) not in resumed


@pytest.mark.parametrize(
    ("run_kwargs", "mode", "source"),
    [
        ({}, "persistent", DASHBOARD),
        (
            {"_directive_channel_origin": True, "_directive_source_channels": ("C1",)},
            "persistent",
            "slack",
        ),
        ({}, "temporary", ""),
        ({}, "incognito", ""),
    ],
    ids=["typed-in-the-dashboard", "linked-slack-thread", "temporary", "incognito"],
)
def test_a_dashboard_turn_claims_its_session_for_the_interface_that_carries_it(
    monkeypatch, run_kwargs, mode, source
):
    """A real dashboard turn claims inside ``claimed_for``, naming the source its
    message is built for: a linked Slack thread's turn runs in the dashboard slot
    and is not a dashboard turn. A Temporary or Incognito chat names none."""
    import asyncio
    import contextlib

    from turn_harness import SlotSpec, TurnScript, run_turn

    named: list[str] = []
    real = session_head.claimed_for

    @contextlib.contextmanager
    def recording(claimed):
        named.append(claimed)
        with real(claimed):
            yield

    monkeypatch.setattr(session_head, "claimed_for", recording)
    record = asyncio.run(
        run_turn(TurnScript(run_kwargs=run_kwargs), slot=SlotSpec(memory_mode=mode))
    )
    assert record.allocations and named and set(named) == {source}


@pytest.mark.parametrize(
    ("source", "held", "pending", "mode", "reopened"),
    [
        ("slack", True, False, "persistent", True),
        (DASHBOARD, True, False, "persistent", False),
        ("slack", False, False, "persistent", False),
        ("slack", True, True, "persistent", False),
        ("slack", True, False, "temporary", False),
        ("slack", True, False, "incognito", False),
    ],
    ids=[
        "channel-turn-on-a-head",
        "dashboard-turn",
        "no-head",
        "sub-agents-pending",
        "temporary",
        "incognito",
    ],
)
def test_only_a_channel_turn_on_a_head_session_is_re_opened(source, held, pending, mode, reopened):
    """A turn that is not the dashboard's re-opens the session it was handed when
    that session holds a head, under its own claim, and adopts the new permit; a
    dashboard turn, a session with no head and one with sub-agent work keep theirs,
    and so does a Temporary or Incognito chat, which would come back without its
    tool history."""
    import asyncio

    calls: list[str] = []
    first = (SimpleNamespace(session_head_held=held, memory_mode=mode), True, False)
    again = (SimpleNamespace(session_head_held=False), True, True)

    class _Sessions:
        async def reset(self, key):
            calls.append(f"reset {key}")

        def adopt_turn(self, key):
            calls.append(f"adopt {key}")

    async def claim():
        calls.append("claim")
        return again

    async def is_pending():
        return pending

    got = asyncio.run(
        session_head.reclaim_without_head(_Sessions(), KEY, source, first, claim, is_pending)
    )
    assert got is (again if reopened else first)
    assert calls == ([f"reset {KEY}", "claim", f"adopt {KEY}"] if reopened else [])


@pytest.mark.parametrize(
    ("run_kwargs", "claims"),
    [
        ({"_directive_channel_origin": True, "_directive_source_channels": ("C1",)}, 2),
        ({}, 1),
    ],
    ids=["linked-slack-thread", "typed-in-the-dashboard"],
)
def test_a_linked_slack_turn_does_not_run_on_the_session_the_tab_prefetched(run_kwargs, claims):
    """The prefetch starts its session for a dashboard turn, so it holds a head. A
    real turn from the chat's linked Slack thread, handed that session, resets it and
    claims again before it runs; a turn typed in the dashboard runs on it."""
    import asyncio

    from turn_harness import ScriptedProvider, SlotSpec, TurnScript, run_turn

    class _Headed(ScriptedProvider):
        session_head_held = True

    record = asyncio.run(
        run_turn(TurnScript(run_kwargs=run_kwargs, provider=_Headed), slot=SlotSpec())
    )
    resets = [call for call in record.session_calls if call.name == "reset"]
    assert (len(record.allocations), len(resets)) == (claims, claims - 1)


@pytest.mark.parametrize("held", [True, False], ids=["head", "no-head"])
def test_an_mcp_reload_keeps_the_head_its_session_holds(fixed_readings, held):
    """The reload re-sends the session's projection mid-conversation: a session that
    holds a head is loaded for the dashboard again, and one that holds none is not."""
    import asyncio
    import contextlib

    from kiro_crew.acp.session_provider_mcp_reinject import apply_pending_mcp_reinjection

    blocks = session_head.head_blocks("kirocrew", STUB_SPEC, KEY, PROVIDER_LABEL_KAS, DASHBOARD)
    old = SimpleNamespace(
        session_id="sid-1",
        active_agent="kirocrew",
        _bound_cwd="",
        _crew_agent="",
        native_context_documents=_recorded(blocks) if held else {},
    )
    seen: list[str] = []

    class _Runtime:
        acp_backend = "kas"
        _agent = "kirocrew"

        def is_alive(self):
            return True

        def keep_record_on_teardown(self, _sid):
            return contextlib.nullcontext()

        async def evict_session(self, _sid):
            return None

        async def load_session(self, *_a, **_kw):
            seen.append(session_head.claim_source())
            raise RuntimeError("stop after the reload's projection")

    provider = SimpleNamespace(
        _mcp_reinject_pending=True,
        _handle=old,
        _runtime=_Runtime(),
        _session_key=KEY,
        _channel_id="",
        _harness_options=None,
        kas_memory_mode="",
    )
    with pytest.raises(Exception, match="could not be loaded"):
        asyncio.run(apply_pending_mcp_reinjection(provider))
    assert seen and set(seen) == {DASHBOARD if held else ""}
    assert session_head.claim_source() == ""


@pytest.mark.parametrize(
    ("agent", "started", "held", "expected"),
    [
        (None, True, False, True),
        ("kirocrew", True, False, True),
        ("gpu-dev", True, False, False),
        (None, True, True, False),
        (None, False, False, False),
    ],
    ids=["default", "named-default", "switched-agent", "head-held", "no-head-start"],
)
def test_only_a_default_agent_resume_without_its_head_resends(agent, started, held, expected):
    provider = SimpleNamespace(session_head_started=started, session_head_held=held)
    assert session_head.resend_on_resume(agent, provider) is expected


@pytest.mark.parametrize("held", [True, False], ids=["head", "no-head"])
def test_the_claim_path_records_and_hands_back_the_head(tmp_path, monkeypatch, held):
    from kiro_crew.session_map import SessionMap
    from kiro_crew.session_parts.turn_context import note_session_head

    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.session_map._KIRO_SESSIONS_DIR", tmp_path / "kiro")
    manager = SimpleNamespace(_fold_key=lambda key: key, _session_map=SessionMap())
    manager._session_map.set(KEY, "sess_one", provider=PROVIDER_LABEL_KAS)
    fresh = SimpleNamespace(session_head_held=held, client=SimpleNamespace(_session_id="sess_one"))
    note_session_head(manager, KEY, fresh, is_new=True, resumed=False)
    resumed = SimpleNamespace(session_head_started=False)
    note_session_head(manager, KEY, resumed, is_new=False, resumed=True)
    assert resumed.session_head_started is held


def test_a_head_record_failure_never_fails_the_claim(caplog):
    from kiro_crew.session_parts.turn_context import note_session_head

    def broken(_key):
        raise OSError("map unreadable")

    manager = SimpleNamespace(
        _fold_key=lambda key: key, _session_map=SimpleNamespace(sid_head_pending=broken)
    )
    resumed = SimpleNamespace(session_head_started=False)
    note_session_head(manager, KEY, resumed, is_new=False, resumed=True)
    assert resumed.session_head_started is False
    assert "session head record not kept" in caplog.text


def test_the_head_record_is_scoped_to_the_mapped_sid(tmp_path, monkeypatch):
    from kiro_crew.session_map import SessionMap

    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.session_map._KIRO_SESSIONS_DIR", tmp_path / "kiro")
    sm = SessionMap()
    sm.set(KEY, "sess_one", provider=PROVIDER_LABEL_KAS)
    assert sm.mark_sid_head(KEY, "sess_other") is False
    assert sm.sid_head_pending(KEY) is False
    assert sm.mark_sid_head(KEY, "sess_one") is True
    assert sm.sid_head_pending(KEY) is True
    sm.set(KEY, "sess_two", provider=PROVIDER_LABEL_KAS)
    assert sm.sid_head_pending(KEY) is False

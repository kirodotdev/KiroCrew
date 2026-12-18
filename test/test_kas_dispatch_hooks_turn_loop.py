"""A KAS sub-agent dispatch in a dashboard chat, through the real turn loop and its hooks.

The frames are the recorded ones, replayed through a real session handle. Only the hook
process is stubbed. Each test reads what the hooks were handed: the stdin the agent spec's
hooks got, and the arguments the hook store was fired with (what a Hooks-page hook sees).
"""

from __future__ import annotations

import json

import pytest
from kas_dispatch_hook_helpers import (
    ALL_HOOKS,
    DROP,
    NESTED,
    POST_ONLY,
    feed,
    handle,
    live_dispatch,
    live_frames,
    not_found_frames,
    request_frame,
    run_turn,
    update_frame,
    with_input,
    with_update,
)

import kiro_crew.hooks as hooks_mod
from kiro_crew import redaction_seams
from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, EVENT_SUBAGENT_LIST
from kiro_crew.hooks import HOOK_EVENT_POST_TOOL_USE, HOOK_EVENT_PRE_TOOL_USE
from kiro_crew.testing.synthetic_credentials import github_classic

DISPATCH = live_dispatch()
RAW_INPUT = DISPATCH["call"]["params"]["update"]["rawInput"]
REPLY = DISPATCH["done"]["params"]["update"]["rawOutput"]
TITLE = "Sub-agent: kirocrew-helper"
PRE = "preToolUse"
POST = "postToolUse"


def _events(frames):
    h = handle(session=frames[0]["params"]["sessionId"])
    return [e for frame in frames for e in feed(h, frame)]


def _dispatch_frames(*, call=None, progress=None, done=None, request=True):
    chosen = [call or DISPATCH["call"]]
    if request:
        chosen.append(DISPATCH["request"])
    chosen += [progress or DISPATCH["progress"], done or DISPATCH["done"]]
    return chosen


@pytest.mark.asyncio
async def test_a_completed_dispatch_fires_one_pre_with_its_input_and_one_post_with_its_reply(
    tmp_path, monkeypatch
):
    cap = await run_turn(tmp_path, monkeypatch, _events(_dispatch_frames()), ALL_HOOKS)
    (pre,) = cap.stdin_of(PRE)
    (post,) = cap.stdin_of(POST)
    assert pre["tool_input"] == RAW_INPUT
    assert post["tool_response"]["output"] == REPLY
    assert post["tool_response"]["truncated"] is False
    assert post["tool_response"]["output_length"] == len(REPLY)
    (fired_pre,) = cap.fires_of(HOOK_EVENT_PRE_TOOL_USE)
    (fired_post,) = cap.fires_of(HOOK_EVENT_POST_TOOL_USE)
    assert fired_pre["tool_name"] == fired_post["tool_name"] == TITLE
    assert fired_pre["tool_input"] == RAW_INPUT
    assert fired_post["tool_response"]["output"] == REPLY
    assert fired_post["extra"]["output"] == REPLY


@pytest.mark.asyncio
async def test_a_repeated_terminal_frame_and_a_later_roster_fire_post_once(tmp_path, monkeypatch):
    other = with_update(DISPATCH["call"], toolCallId="invoke_subagent_other")
    other["params"]["update"]["_meta"]["kiro"]["agentSubtaskId"] = "synthetic-id-9"
    frames = _dispatch_frames() + [DISPATCH["done"], other, DISPATCH["progress"], DISPATCH["done"]]
    cap = await run_turn(tmp_path, monkeypatch, _events(frames), ALL_HOOKS)
    assert len(cap.stdin_of(POST)) == 1
    assert len(cap.stdin_of(PRE)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("hooks", [POST_ONLY, ALL_HOOKS])
async def test_a_failed_dispatch_with_no_permission_request_fires_post_with_the_reason(
    tmp_path, monkeypatch, hooks
):
    cap = await run_turn(tmp_path, monkeypatch, _events(not_found_frames()), hooks)
    posts = cap.stdin_of(POST)
    assert len(posts) == 2
    reason = "Agent 'kirocrew-helper' not found in registry"
    assert [p["tool_response"]["output"] for p in posts] == [reason, reason]
    assert {f["tool_name"] for f in cap.fires_of(HOOK_EVENT_POST_TOOL_USE)} == {"Sub-agent"}
    assert not cap.stdin_of(PRE)


@pytest.mark.asyncio
async def test_the_name_in_the_agents_frame_never_reaches_a_post_hook_unscanned(
    tmp_path, monkeypatch
):
    secret = github_classic()
    name = "x" * 5000 + secret
    frames = [with_input(f, name=name) for f in not_found_frames()]
    cap = await run_turn(tmp_path, monkeypatch, _events(frames), POST_ONLY)
    assert {f["tool_name"] for f in cap.fires_of(HOOK_EVENT_POST_TOOL_USE)} == {"Sub-agent"}
    dumped = json.dumps([cap.stdin, cap.fires], default=str)
    assert secret not in dumped


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({"rawOutput": ""}, "completed"),
        ({"rawOutput": DROP}, "completed"),
        ({"rawOutput": {"a": 1}}, "completed"),
        ({"rawOutput": "boom"}, "error"),
        ({"rawOutput": DROP}, "cancelled"),
    ],
)
async def test_every_closing_status_fires_one_post_and_a_missing_reply_is_empty(
    tmp_path, monkeypatch, changes, status
):
    done = with_update(DISPATCH["done"], status=status, **changes)
    cap = await run_turn(tmp_path, monkeypatch, _events(_dispatch_frames(done=done)), ALL_HOOKS)
    (post,) = cap.stdin_of(POST)
    expected = changes["rawOutput"] if isinstance(changes["rawOutput"], str) else ""
    assert post["tool_response"]["output"] == expected
    assert post["tool_response"]["truncated"] is False


@pytest.mark.asyncio
async def test_a_credential_in_the_prompt_is_masked_in_the_pre_input(tmp_path, monkeypatch):
    secret = github_classic()
    frames = _dispatch_frames(
        call=with_input(DISPATCH["call"], prompt=f"use this token {secret} now"),
        progress=with_input(DISPATCH["progress"], prompt=f"use this token {secret} now"),
        done=with_input(DISPATCH["done"], prompt=f"use this token {secret} now"),
    )
    cap = await run_turn(tmp_path, monkeypatch, _events(frames), ALL_HOOKS)
    (pre,) = cap.stdin_of(PRE)
    assert secret not in json.dumps(pre)
    assert pre["tool_input"]["name"] == RAW_INPUT["name"]
    assert pre["tool_input"]["prompt"].startswith("use this token ")


@pytest.mark.asyncio
async def test_a_pattern_only_the_loaded_credential_policy_knows_is_masked(tmp_path, monkeypatch):
    base = hooks_mod.redact_via_context
    monkeypatch.setattr(
        hooks_mod, "redact_via_context", lambda text: base(text).replace("POLICYWORD", "[X]")
    )
    prompt = "reach POLICYWORD for details"
    frames = _dispatch_frames(
        call=with_input(DISPATCH["call"], prompt=prompt),
        progress=with_input(DISPATCH["progress"], prompt=prompt),
        done=with_input(DISPATCH["done"], prompt=prompt),
    )
    cap = await run_turn(tmp_path, monkeypatch, _events(frames), ALL_HOOKS)
    (pre,) = cap.stdin_of(PRE)
    assert pre["tool_input"]["prompt"] == "reach [X] for details"


@pytest.mark.asyncio
async def test_an_unterminated_private_key_in_the_prompt_gives_no_tool_input(tmp_path, monkeypatch):
    prompt = "keep this " + "-----BEGIN " + "PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC"
    frames = _dispatch_frames(
        call=with_input(DISPATCH["call"], prompt=prompt),
        progress=with_input(DISPATCH["progress"], prompt=prompt),
        done=with_input(DISPATCH["done"], prompt=prompt),
    )
    cap = await run_turn(tmp_path, monkeypatch, _events(frames), ALL_HOOKS)
    (pre,) = cap.stdin_of(PRE)
    assert "tool_input" not in pre
    assert len(cap.stdin_of(POST)) == 1


@pytest.mark.asyncio
async def test_a_credential_in_the_reply_is_masked_and_one_that_straddles_the_cut_is_whole(
    tmp_path, monkeypatch
):
    secret = github_classic()
    reply = "a" * 1990 + " " + secret + " tail"
    done = with_update(DISPATCH["done"], rawOutput=reply)
    cap = await run_turn(tmp_path, monkeypatch, _events(_dispatch_frames(done=done)), ALL_HOOKS)
    (post,) = cap.stdin_of(POST)
    assert secret not in json.dumps(post)
    assert secret[:12] not in json.dumps(post)
    (fired,) = cap.fires_of(HOOK_EVENT_POST_TOOL_USE)
    assert secret not in json.dumps(fired, default=str)
    assert fired["tool_response"]["truncated"] is True


@pytest.mark.asyncio
async def test_a_reply_past_the_spec_cut_marks_it(tmp_path, monkeypatch):
    done = with_update(DISPATCH["done"], rawOutput="word " * 8000)
    cap = await run_turn(tmp_path, monkeypatch, _events(_dispatch_frames(done=done)), ALL_HOOKS)
    (fired,) = cap.fires_of(HOOK_EVENT_POST_TOOL_USE)
    assert fired["extra"]["truncated"] is True
    assert len(fired["extra"]["output"]) == 30000
    assert fired["extra"]["output_length"] == 30000
    assert fired["tool_response"]["truncated"] is True


@pytest.mark.asyncio
async def test_a_co_tenants_roster_fires_nothing(tmp_path, monkeypatch):
    events = _events(_dispatch_frames())
    for event in events:
        if event.kind == EVENT_SUBAGENT_LIST:
            event.runtime_global = True
    cap = await run_turn(tmp_path, monkeypatch, events, ALL_HOOKS)
    assert not cap.stdin_of(POST)


@pytest.mark.asyncio
async def test_the_ordinary_call_beside_it_is_unchanged(tmp_path, monkeypatch):
    h = handle()
    events = [e for f in live_frames() for e in feed(h, f)]
    cap = await run_turn(tmp_path, monkeypatch, events, ALL_HOOKS)
    (pre,) = cap.stdin_of(PRE, "@probe/probe_note")
    (post,) = cap.stdin_of(POST, "@probe/probe_note")
    assert pre["tool_input"] == {"text": "own"}
    assert post["tool_response"]["output"] == "own"
    assert post["tool_input"] == pre["tool_input"]


def _nested_events():
    steps = [json.loads(line) for line in NESTED.read_text(encoding="utf-8").splitlines()[1:]]
    by_label = {s["label"]: s for s in steps}
    start_star = by_label["the session's agent starting star"]
    start_b = by_label["star starting b"]
    b_runs = by_label["b, started by star, running a command"]
    sid = start_b["request"]["sessionId"]
    h = handle(session=sid)
    frames = []
    for step in (start_star, start_b, b_runs):
        frames.append(update_frame(step["tool_call"], sid))
        frames.append(request_frame(step["request"]))
    ran = {
        **b_runs["tool_call"],
        "sessionUpdate": "tool_call_update",
        "status": "completed",
        "rawOutput": "touched",
    }
    frames.append(update_frame(ran, sid))
    for step, reply in ((start_b, "b is done"), (start_star, "star is done")):
        done = dict(step["tool_call"], status="completed", rawOutput=reply)
        frames.append(update_frame(done, sid))
    return [e for frame in frames for e in feed(h, frame)]


@pytest.mark.asyncio
async def test_a_nested_dispatch_fires_its_own_pre_and_post_once(tmp_path, monkeypatch):
    cap = await run_turn(tmp_path, monkeypatch, _nested_events(), ALL_HOOKS)
    pres = cap.stdin_of(PRE)
    posts = cap.stdin_of(POST)
    assert sorted(p["tool_input"]["name"] for p in pres) == ["b", "star"]
    assert sorted(p["tool_response"]["output"] for p in posts) == ["b is done", "star is done"]
    child_posts = [
        p
        for p in cap.stdin
        if p.get("hook_event_name") == POST and p.get("tool_name") != "subagent"
    ]
    assert len(child_posts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("matcher", "posts"),
    [("subagent", 2), ("invoke_sub_agent", 2), ("execute_bash", 0)],
)
async def test_a_spec_matcher_meets_a_dispatch_that_raised_no_request(
    tmp_path, monkeypatch, matcher, posts
):
    hooks = {"postToolUse": [{"matcher": matcher, "command": "post"}]}
    cap = await run_turn(tmp_path, monkeypatch, _events(not_found_frames()), hooks)
    assert len(cap.stdin_of(POST)) == posts


@pytest.mark.asyncio
async def test_only_256_unclosed_inputs_are_kept_and_a_close_frees_a_slot(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import dispatch_hooks

    fired = []

    async def fire_post(turn, call, reply):
        fired.append(call)

    monkeypatch.setattr(chat_runner, "_fire_post", fire_post)
    turn = SimpleNamespace(
        _dispatch_calls={}, _dispatch_refused={}, _pending_tool_ids={}, client=None
    )
    params = {"name": "a", "prompt": "p"}

    def pre(i):
        event = SimpleNamespace(
            mcp_server_name="",
            tool_call_id=f"call-{i}",
            tool_name="use_subagent",
            raw_tool_params=None,
            tool_input="",
        )
        return dispatch_hooks.pre_tool_input(turn, event, "Sub-agent: a")

    rows = [{"dispatch_call": f"call-{i}", "input": params} for i in range(257)]
    await dispatch_hooks.note_dispatch_rows(
        turn, SimpleNamespace(runtime_global=False, subagents=rows)
    )
    assert pre(255) == params
    assert pre(256) is None
    closing = [{"dispatch_call": "call-0", "finished": True}]
    await dispatch_hooks.note_dispatch_rows(
        turn, SimpleNamespace(runtime_global=False, subagents=closing)
    )
    assert len(fired) == 1
    retry = [{"dispatch_call": "call-256", "input": params}]
    await dispatch_hooks.note_dispatch_rows(
        turn, SimpleNamespace(runtime_global=False, subagents=retry)
    )
    assert pre(256) == params


def _hook_chars(params):
    return len(json.dumps(params, indent=2))


def _padded(extra):
    from kiro_crew.acp._dispatch_parts.tool_call_provenance import (
        TOOL_CALL_CACHE_MAX_PAYLOAD_CHARS as BOUND,
    )

    params = {"p": ""}
    params["p"] = "x" * (BOUND - _hook_chars(params) + extra)
    assert _hook_chars(params) == BOUND + extra
    return params


async def _roster(turn, *rows):
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_turn import dispatch_hooks

    event = SimpleNamespace(runtime_global=False, subagents=list(rows))
    await dispatch_hooks.note_dispatch_rows(turn, event)


def _turn_stub():
    from types import SimpleNamespace

    return SimpleNamespace(
        _dispatch_calls={}, _dispatch_refused={}, _pending_tool_ids={}, client=None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("make", "kept"),
    [
        (lambda: _padded(0), True),
        (lambda: _padded(1), False),
        (lambda: {"contextFiles": [""] * 400_000}, False),
    ],
    ids=["at_bound", "over_bound", "many_empty_strings"],
)
async def test_an_input_past_the_rendered_bound_is_not_kept_but_its_close_still_posts(
    monkeypatch, make, kept
):
    from kiro_crew.dashboard import chat_runner

    fired = []

    async def fire_post(turn, call, reply):
        fired.append(reply)

    monkeypatch.setattr(chat_runner, "_fire_post", fire_post)
    turn = _turn_stub()
    params = make()
    await _roster(turn, {"dispatch_call": "call-1", "input": params})
    held = turn._dispatch_calls.get("call-1")
    assert (held is not None and held.input == params) is kept
    await _roster(turn, {"dispatch_call": "call-1", "finished": True, "output": "done"})
    assert fired == ["done"]


@pytest.mark.asyncio
async def test_an_oversized_input_is_measured_once_and_off_the_event_loop():
    import threading

    seen = []

    class Spy(dict):
        def items(self):
            seen.append(threading.get_ident())
            return super().items()

    turn = _turn_stub()
    row = {"dispatch_call": "call-1", "input": Spy(_padded(1))}
    for _ in range(3):
        await _roster(turn, row)
    assert len(seen) == 1
    assert seen[0] != threading.get_ident()
    assert turn._dispatch_calls["call-1"].input is None


@pytest.mark.asyncio
async def test_a_long_name_is_cut_and_a_long_call_id_is_not_kept():
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_turn import dispatch_hooks

    turn = _turn_stub()
    long_id = "invoke_subagent_" + "i" * 5000
    event = SimpleNamespace(
        mcp_server_name="",
        tool_call_id=long_id,
        tool_name="use_subagent",
        raw_tool_params=None,
        tool_input="",
    )
    name, _ = await dispatch_hooks.pre_tool_fields(turn, event, "Sub-agent: " + "n" * 5000)
    (call,) = turn._dispatch_calls.values()
    assert call.raw_id is None
    assert call.name == name == ("Sub-agent: " + "n" * 5000)[:512]


@pytest.mark.asyncio
async def test_an_ordinary_call_sharing_a_dispatch_id_keeps_its_own_tool_input():
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_turn import dispatch_hooks

    turn = _turn_stub()
    shared = "invoke_subagent_1"
    dispatch = SimpleNamespace(
        mcp_server_name="",
        tool_call_id=shared,
        tool_name="use_subagent",
        raw_tool_params=None,
        tool_input="",
    )
    await _roster(turn, {"dispatch_call": shared, "input": {"name": "a", "prompt": "task"}})
    ordinary = SimpleNamespace(
        mcp_server_name="",
        tool_call_id=shared,
        tool_name="execute_bash",
        raw_tool_params=None,
        tool_input='{"command": "echo ordinary"}',
    )
    assert dispatch_hooks.pre_tool_input(turn, ordinary, "execute_bash") == {
        "command": "echo ordinary"
    }
    assert dispatch_hooks.pre_tool_input(turn, dispatch, "Sub-agent: a") == {
        "name": "a",
        "prompt": "task",
    }


@pytest.mark.asyncio
async def test_a_long_name_reaches_the_post_cut_and_a_long_id_gives_the_fallback_identity(
    monkeypatch,
):
    from types import SimpleNamespace

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import dispatch_hooks

    turn = _turn_stub()
    fired = []

    async def fire(turn_, event, **kwargs):
        fired.append(kwargs)

    monkeypatch.setattr(chat_runner, "_fire", fire)
    long_name = "Sub-agent: " + "n" * 5000
    event = SimpleNamespace(
        mcp_server_name="",
        tool_call_id="invoke_subagent_" + "i" * 5000,
        tool_name="use_subagent",
        raw_tool_params=None,
        tool_input="",
    )
    await dispatch_hooks.pre_tool_fields(turn, event, long_name)
    key = next(iter(turn._dispatch_calls))
    await _roster(turn, {"dispatch_call": key, "finished": True, "output": "done"})
    (post,) = fired
    assert post["tool_name"] == long_name[:512]
    assert post["tool_identity"] == "use_subagent"
    # Crew inferred that id, so a hook file's regex matcher is not given it.
    assert post["tool_id_stated"] is False


@pytest.mark.asyncio
async def test_only_a_dispatch_whose_id_was_stated_gives_it_to_regex_matchers(monkeypatch):
    from kiro_crew.agent_sdk.spec_hooks_post_tool import PostToolIdentity
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import dispatch_hooks

    turn = _turn_stub()
    fired = []

    async def fire(turn_, event, **kwargs):
        fired.append(kwargs)

    monkeypatch.setattr(chat_runner, "_fire", fire)
    turn._pending_tool_ids["call-1"] = PostToolIdentity(
        tool_id=dispatch_hooks.DISPATCH_TOOL_ID,
        tool_identity=dispatch_hooks.DISPATCH_CREW_NAME,
        requested=True,
    )
    stated = dispatch_hooks.DispatchCall()
    stated.raw_id = "call-1"
    await dispatch_hooks._fire_post(turn, stated, "done")
    await dispatch_hooks._fire_post(turn, None, "done")
    assert [f["tool_id_stated"] for f in fired] == [True, False]


@pytest.mark.asyncio
async def test_the_reply_scan_runs_off_the_event_loop(tmp_path, monkeypatch):
    import threading

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import dispatch_hooks

    assert dispatch_hooks._fire_post.__globals__ is vars(chat_runner)
    on_main: list[bool] = []
    real = chat_runner._scanned

    def spy(reply):
        on_main.append(threading.current_thread() is threading.main_thread())
        return real(reply)

    monkeypatch.setattr(chat_runner, "_scanned", spy)
    cap = await run_turn(tmp_path, monkeypatch, _events(_dispatch_frames()), ALL_HOOKS)
    assert on_main == [False, False]
    assert len(cap.stdin_of(POST)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["redactor", "executor"])
async def test_a_scan_that_fails_fires_no_post_and_the_turn_goes_on(tmp_path, monkeypatch, failure):
    from kiro_crew.dashboard import chat_runner

    if failure == "redactor":

        def broken(reply):
            raise ValueError("redactor failed")

        monkeypatch.setattr(chat_runner, "_scanned", broken)
    else:

        real_to_thread = chat_runner.asyncio.to_thread

        async def refused(func, *args, **kwargs):
            if func is chat_runner._scanned:
                raise RuntimeError("cannot schedule new futures after shutdown")
            return await real_to_thread(func, *args, **kwargs)

        monkeypatch.setattr(chat_runner.asyncio, "to_thread", refused)
    other = with_update(DISPATCH["call"], toolCallId="invoke_subagent_other")
    other["params"]["update"]["_meta"]["kiro"]["agentSubtaskId"] = "synthetic-id-9"
    frames = _dispatch_frames() + [other]
    cap = await run_turn(tmp_path, monkeypatch, _events(frames), ALL_HOOKS)
    assert not cap.stdin_of(POST)
    assert len(cap.stdin_of(PRE)) == 1
    assert [f["event"] for f in cap.fires][-1] == "Stop"


def test_the_identity_a_post_without_a_request_uses_is_the_one_the_request_states():
    from kiro_crew.acp._dispatch_parts.permission_requests import kas_consent_tool
    from kiro_crew.dashboard.chat_turn import dispatch_hooks

    tool, _target = kas_consent_tool(DISPATCH["request"]["params"])
    assert tool == dispatch_hooks.DISPATCH_CREW_NAME
    meta = DISPATCH["request"]["params"]["_meta"]["kiro"]
    assert meta["toolId"] == dispatch_hooks.DISPATCH_TOOL_ID


@pytest.mark.asyncio
async def test_the_channel_gate_still_fires_the_dispatch_with_no_tool_input():
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.hooks import permission_pre_tool_block

    h = handle()
    feed(h, DISPATCH["call"])
    (event,) = feed(h, DISPATCH["request"])
    store = MagicMock()
    store.fire = AsyncMock(return_value=[])
    await permission_pre_tool_block(
        store,
        [],
        None,
        event.title,
        event.tool_input,
        tool_identity=event.tool_name,
        harness_tool_id=event.harness_tool_id,
        raw_tool_params=event.raw_tool_params,
    )
    assert store.fire.await_args.kwargs["tool_input"] is None


@pytest.mark.asyncio
async def test_with_owner_redaction_off_a_credential_in_the_reply_is_still_masked(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    secret = github_classic()
    done = with_update(DISPATCH["done"], rawOutput=f"the token is {secret} for the job")
    cap = await run_turn(tmp_path, monkeypatch, _events(_dispatch_frames(done=done)), ALL_HOOKS)
    (post,) = cap.stdin_of(POST)
    assert secret not in json.dumps(post)
    (fired,) = cap.fires_of(HOOK_EVENT_POST_TOOL_USE)
    assert secret not in json.dumps(fired, default=str)


def _install_policy(known: str, mark: str) -> None:
    from dataclasses import replace

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import build_default_context, set_context
    from kiro_crew.platform.defaults import DefaultCredentialPolicy

    class Policy(DefaultCredentialPolicy):
        def redact(self, text):
            return super().redact(text).replace(known, mark)

    set_context(replace(build_default_context(KiroCrewConfig()), credentials=Policy()))


@pytest.mark.asyncio
async def test_with_owner_redaction_off_a_value_only_the_loaded_policy_knows_is_masked_in_the_reply(
    tmp_path, monkeypatch
):
    from kiro_crew.security import redact_exfiltration_urls_then_credentials

    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    known = "POLICY-ONLY-COOKIE-7e1c9a3f5b"
    assert redact_exfiltration_urls_then_credentials(known) == known
    _install_policy(known, "[REDACTED: policy]")
    done = with_update(DISPATCH["done"], rawOutput=f"the cookie is {known} for the job")
    cap = await run_turn(tmp_path, monkeypatch, _events(_dispatch_frames(done=done)), ALL_HOOKS)
    masked = "the cookie is [REDACTED: policy] for the job"
    (post,) = cap.stdin_of(POST)
    assert known not in json.dumps(post)
    assert post["tool_response"]["output"] == masked
    (fired,) = cap.fires_of(HOOK_EVENT_POST_TOOL_USE)
    assert known not in json.dumps(fired, default=str)
    assert fired["tool_response"]["output"] == masked


@pytest.mark.asyncio
async def test_with_owner_redaction_off_a_credential_in_the_dispatch_title_is_masked_in_the_post(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    secret = github_classic()
    events = _events(_dispatch_frames())
    (request,) = [e for e in events if e.kind == EVENT_PERMISSION_REQUEST]
    request.title = f"Sub-agent: helper-{secret}"
    cap = await run_turn(tmp_path, monkeypatch, events, ALL_HOOKS)
    (fired,) = cap.fires_of(HOOK_EVENT_POST_TOOL_USE)
    (post,) = cap.stdin_of(POST)
    assert fired["tool_name"].startswith("Sub-agent: helper-")
    assert secret not in json.dumps(fired, default=str)
    assert secret not in json.dumps(post)


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", ["count", "size", "none"])
async def test_a_refused_input_is_logged_once_per_turn_for_its_bound(monkeypatch, caplog, bound):
    import logging

    from kiro_crew.acp._dispatch_parts.tool_call_provenance import TOOL_CALL_CACHE_MAX_ENTRIES

    turn = _turn_stub()
    small = {"name": "a", "prompt": "p"}
    if bound == "count":
        rows = [{"dispatch_call": f"call-{i}", "input": small} for i in range(258)]
    elif bound == "size":
        rows = [{"dispatch_call": f"call-{i}", "input": _padded(1)} for i in range(2)]
    else:
        rows = [{"dispatch_call": "call-0", "input": small}]
    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.chat_runner"):
        await _roster(turn, *rows)
    lines = [
        r.getMessage() for r in caplog.records if "dispatch input was not kept" in r.getMessage()
    ]
    if bound == "none":
        assert lines == []
    else:
        (line,) = lines
        assert f"{bound} bound" in line
        expected = 2 if bound == "count" or bound == "size" else 0
        assert turn._dispatch_refused == {bound: expected}
    assert TOOL_CALL_CACHE_MAX_ENTRIES == 256


@pytest.mark.asyncio
async def test_with_owner_redaction_off_a_dispatch_title_is_masked_alike_in_pre_and_post(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    secret = github_classic()
    events = _events(_dispatch_frames())
    (request,) = [e for e in events if e.kind == EVENT_PERMISSION_REQUEST]
    request.title = f"Sub-agent: helper-{secret}"
    cap = await run_turn(tmp_path, monkeypatch, events, ALL_HOOKS)
    (fired_pre,) = cap.fires_of(HOOK_EVENT_PRE_TOOL_USE)
    (fired_post,) = cap.fires_of(HOOK_EVENT_POST_TOOL_USE)
    assert fired_pre["tool_name"] == fired_post["tool_name"]
    assert fired_pre["tool_name"].startswith("Sub-agent: helper-")
    assert secret not in json.dumps([cap.stdin, cap.fires], default=str)


@pytest.mark.asyncio
async def test_an_ordinary_calls_pre_name_is_its_validated_title():
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_turn import dispatch_hooks

    turn = _turn_stub()
    ordinary = SimpleNamespace(
        mcp_server_name="",
        tool_call_id="call-9",
        tool_name="execute_bash",
        raw_tool_params={"command": "ls"},
        tool_input="",
    )
    name, params = await dispatch_hooks.pre_tool_fields(turn, ordinary, "Run: ls ghp_x")
    assert name == "Run: ls ghp_x"
    assert params == {"command": "ls"}
    assert turn._dispatch_calls == {}


@pytest.mark.asyncio
async def test_a_failure_preparing_the_pre_hook_input_is_refused_as_a_hook_error(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import pre_tool_gate

    assert pre_tool_gate._pre_tool_hooks_refused.__globals__ is vars(chat_runner)
    refusals = []

    async def broken(*_a, **_kw):
        raise ValueError("input preparation failed")

    async def reject(*_a, **kw):
        refusals.append(kw.get("error"))

    monkeypatch.setattr(chat_runner, "pre_tool_fields", broken)
    monkeypatch.setattr(chat_runner, "_reject_hook_error", reject)
    turn = SimpleNamespace(
        _pre_tool_hooks_fired=False,
        client=None,
        slot=None,
        session_key="k",
        _refusal_notices=[],
        state=None,
        _refusal_reasons=[],
    )
    event = SimpleNamespace(tool_name="execute_bash", tool_call_id="call-1")
    try:
        refused = await pre_tool_gate._pre_tool_hooks_refused(turn, event, "Run: ls")
    except ValueError:
        refused = None
    assert refused is True
    assert refusals == ["input preparation failed"]

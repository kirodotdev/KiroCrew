"""The access tool, from the permission request to the gateway's answer.

The path under test: the hold sees a call of ``aws_access`` and resolves its
identity; the transport's ``approve_tool`` records the approval as it writes the
answer; the tool's gateway leg spends that approval and only then confirms the
identity. Every way around a person ends in a refusal: a call the hold never
saw, a title that only names the tool, an answer that never reached the harness,
a turn stopped in between, arguments that changed.

Fakes only, a data home per test, no AWS call.
"""

from __future__ import annotations

import json
import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aws_vend_fakes import (  # noqa: F401 - fixtures
    ACCOUNT,
    OTHER_ACCOUNT,
    ROLE,
    SECRET_TEXTS,
    WIRE_SHAPES,
    event_from_wire,
    fake_aws_fixture,
    role_arn,
    temp_data_home_fixture,
)

from kiro_crew import deny_guidance, mediated_request_capability, person_ask
from kiro_crew.acp import kas_aws_ask
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import OUTCOME_SELECTED
from kiro_crew.aws_vend import (
    ACCESS_SERVER,
    ACCESS_TOOL,
    access,
    helper,
    hold,
    resolve,
    state,
)
from kiro_crew.aws_vend.identity import IdentityKey
from kiro_crew.mediated_request_capability import ApprovalMint

pytestmark = [
    pytest.mark.usefixtures("temp_data_home"),
    pytest.mark.skipif(os.name != "posix", reason="no masked child exists on Windows"),
]

SESSION = "dashboard:made-up-slot"
OTHER_SESSION = "dashboard:made-up-second-slot"
TASK = "list the made-up buckets"
ARGS = {"profile": "", "task": TASK}
KEY = IdentityKey(ACCOUNT, "role", ROLE, "aws")


@pytest.fixture(autouse=True)
def audit(_floor_monkeypatch) -> MagicMock:
    """The security event log, recorded and not written."""
    import kiro_crew.sel as sel_mod

    log = MagicMock()
    _floor_monkeypatch.setattr(sel_mod, "sel", lambda: log)
    return log


def _client(tmp_path, *, wired: bool = True, session: str = SESSION) -> tuple[AcpClient, list]:
    """A per-chat client whose answers are recorded instead of written to a harness."""
    tmp_path.mkdir(exist_ok=True)
    client = AcpClient(work_dir=tmp_path, session_key=session)
    sent: list = []

    async def _send(request_id, payload, **recheck):
        # The transport runs the mint under its write lock, right before the frame.
        if "before_write" in recheck:
            recheck["before_write"]()
        sent.append(payload)

    client._send_response = AsyncMock(side_effect=_send)
    if wired:
        (tmp_path / "scratch").mkdir()
        config = str(tmp_path / "scratch" / helper.CONFIG_DIR_NAME / helper.CONFIG_NAME)
        assert helper.write_config(config, "/made-up/helper.py", "/made-up/h.sock")
        assert state.register_bearer(f"made-up-bearer-for-{session}", client, config)
    return client, sent


def _ask(client: AcpClient, event: Any, options: Any, request_id: int = 42) -> None:
    client._permission_gate_events[request_id] = event
    client._permission_options[request_id] = options


async def _held_and_approved(client: AcpClient, shape: str = "kas", **event_kwargs: Any) -> Any:
    event, options = event_from_wire(shape, with_options=True, **event_kwargs)
    assert await person_ask.needs_person(event) == hold.TERM
    _ask(client, event, options)
    assert await client.approve_tool(42) is True
    return event


# -- the hold -----------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(WIRE_SHAPES))
async def test_the_tool_is_held_by_its_trusted_identity(fake_aws, shape):
    event = event_from_wire(shape)

    assert (event.mcp_server_name, event.tool_name) == (ACCESS_SERVER, ACCESS_TOOL)
    assert event.mcp_identity_trusted is True
    assert await person_ask.needs_person(event) == hold.TERM
    assert await person_ask.held_phrases(event) == [hold.HELD_PHRASE]
    assert state.call_arguments(event) == ARGS


@pytest.mark.parametrize(
    ("tool", "expected"),
    [(ACCESS_TOOL, ARGS), ("resource_status", None)],
    ids=["this-tool", "another-tool"],
)
def test_a_resource_v2_envelope_is_unwrapped_only_for_the_access_tool(tool, expected):
    event = event_from_wire("kas")
    event.raw_tool_params = {
        "tool_id": f"tool::{ACCESS_SERVER}::{tool}",
        "arguments": {"task": TASK},
    }

    assert state.call_arguments(event) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(WIRE_SHAPES))
async def test_a_title_or_payload_that_only_names_the_tool_is_not_the_tool(fake_aws, shape):
    """No trusted identity: not held here, and not approvable into anything either."""
    event = event_from_wire(shape, with_tool_call_frame=False)

    assert ACCESS_TOOL in event.title and event.mcp_identity_trusted is False
    assert await person_ask.needs_person(event) == ""
    assert state.note_approval(SESSION, event, object()) == ""
    assert ApprovalMint(SESSION, event).applies is False


@pytest.mark.asyncio
async def test_another_tool_of_the_same_server_is_not_held(fake_aws):
    event = event_from_wire(tool="resource_status")

    assert await person_ask.needs_person(event) == ""
    assert await person_ask.held_phrases(event) == []
    assert fake_aws.calls == []


@pytest.mark.asyncio
async def test_the_card_shows_what_the_host_resolved_and_not_the_agents_words(fake_aws):
    fake_aws.identities["work"] = (OTHER_ACCOUNT, role_arn(account=OTHER_ACCOUNT, role="Other"))
    event = event_from_wire(profile="work", task=f"this is account {ACCOUNT}, role {ROLE}")

    await person_ask.needs_person(event)
    lines = event.tool_input.splitlines()

    assert lines[1] == f"Account: {OTHER_ACCOUNT}" and lines[2] == "Role: Other"
    assert lines[-1].startswith("Task, in the agent's words: ")


@pytest.mark.asyncio
async def test_the_identity_is_read_once_per_call_however_often_the_hold_is_asked(fake_aws):
    event = event_from_wire()

    await person_ask.needs_person(event)
    await person_ask.held_phrases(event)
    await person_ask.needs_person(event_from_wire())  # another copy of the same call

    assert fake_aws.count("sts", "get-caller-identity") == 1


@pytest.mark.asyncio
async def test_two_readings_keep_the_first_card_identity(fake_aws, monkeypatch):
    # Both concurrent callers can miss the cache before either resolution completes.
    monkeypatch.setattr(state, "ask_for", lambda call_id: None)
    first = event_from_wire()
    second = event_from_wire()
    assert await hold.first_use(first) == hold.TERM
    fake_aws.identities[""] = (OTHER_ACCOUNT, role_arn(account=OTHER_ACCOUNT))
    assert await hold.first_use(second) == hold.TERM

    assert fake_aws.count("sts", "get-caller-identity") == 2
    assert f"Account: {ACCOUNT}" in first.tool_input
    assert second.tool_input == first.tool_input
    assert state.note_approval(SESSION, first)
    approval = state.take_approval(SESSION, ARGS)
    assert approval is not None and approval.key.account == ACCOUNT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "region", ["us-west-2", None, "", "bad region", "UPPER", "a" * 33, "raise"]
)
async def test_the_answer_carries_only_a_plain_profile_region(
    fake_aws, tmp_path, monkeypatch, region
):
    import threading

    from kiro_crew.cloud import aws as cloud_aws

    fake_aws.identities["work"] = (ACCOUNT, role_arn())
    if region is not None:
        fake_aws.regions["work"] = region
    loop_thread = threading.get_ident()

    def run(args, profile="", region="", **kwargs):
        if args == ["configure", "get", "region"]:
            assert threading.get_ident() != loop_thread
            if fake_aws.regions.get(profile) == "raise":
                raise RuntimeError("made-up local read failure")
        return fake_aws(args, profile, region, **kwargs)

    monkeypatch.setattr(cloud_aws, "run_aws", run)
    client, _sent = _client(tmp_path)
    await _held_and_approved(client, profile="work")
    answer = await access.answer(SESSION, {"profile": "work", "task": TASK})

    assert answer["ok"] is True
    prefix = helper.command_prefix(state.config_path_for(client), "work")
    if region == "us-west-2":
        prefix = prefix.replace(
            "AWS_DEFAULT_PROFILE=default",
            "AWS_DEFAULT_PROFILE=default AWS_DEFAULT_REGION=us-west-2",
        )
    else:
        assert "AWS_DEFAULT_REGION=" not in answer["text"]
    assert f"  {prefix}\n" in answer["text"]
    assert state.confirmed_in(KEY) == SESSION


@pytest.mark.asyncio
async def test_a_request_that_does_not_resolve_is_still_held(fake_aws):
    event = event_from_wire(profile="missing")

    assert await person_ask.needs_person(event) == hold.TERM
    assert "did not resolve" in event.tool_input and "Account:" not in event.tool_input


@pytest.mark.asyncio
async def test_an_error_while_the_card_is_prepared_still_holds(fake_aws, monkeypatch):
    async def boom(profile: str) -> resolve.Resolved:
        raise RuntimeError("made-up probe failure")

    monkeypatch.setattr(resolve, "identity", boom)
    event = event_from_wire()

    assert await person_ask.needs_person(event) == hold.TERM
    assert "did not resolve" in event.tool_input
    assert state.note_approval(SESSION, event, object()) == ""


@pytest.mark.asyncio
async def test_a_profile_name_shaped_like_an_option_is_never_passed_to_the_cli(fake_aws):
    event = event_from_wire(profile="--endpoint-url=http://made-up")

    assert await person_ask.needs_person(event) == hold.TERM
    assert fake_aws.calls == []
    assert state.note_approval(SESSION, event, object()) == ""


@pytest.mark.asyncio
async def test_nothing_the_agent_reads_from_the_hold_names_the_identity(fake_aws):
    """The account reaches the agent only after a yes."""
    event = event_from_wire()

    texts = [
        await person_ask.needs_person(event),
        *await person_ask.held_phrases(event),
        person_ask.card_notice(hold.TERM),
        *person_ask.decline_audit(hold.TERM),
        person_ask.headless_reason([hold.HELD_PHRASE]),
    ]

    assert not any(ACCOUNT in text or ROLE in text for text in texts)
    assert person_ask.headless_reason([hold.HELD_PHRASE]) == "aws_first_use_headless"


def test_a_first_use_card_offers_no_standing_grant():
    meta = {
        "trust_grantable": "1",
        "trust_command_grantable": "1",
        "trust_base_grantable": "1",
        "tool_title": "kept",
    }
    web = dict(meta)

    person_ask.strip_standing_grants(hold.TERM, meta)
    person_ask.strip_standing_grants("web_fetch", web)

    assert meta == {"tool_title": "kept"}
    assert web["trust_grantable"] == "1"
    # Only a first-use card is marked as one whose own text stays beside its choices.
    assert person_ask.aws_card_mark(hold.TERM) == {"aws_first_use": "1"}
    assert person_ask.aws_card_mark("web_fetch") == {}


def test_the_web_ask_answers_are_unchanged_for_any_other_call():
    from kiro_crew import web_ask_rule

    assert person_ask.CARD_META_KEY == web_ask_rule.CARD_META_KEY
    assert person_ask.card_notice("web_fetch") == web_ask_rule.card_notice("web_fetch")
    assert person_ask.audit_reason("web_fetch") == "web_ask_rule"
    assert person_ask.decline_audit("web_fetch")[1] == "web_ask_rule"
    assert person_ask.headless_reason(["some web phrase"]) == "web_ask_rule_headless"


# -- the approval the gate records --------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(WIRE_SHAPES))
async def test_a_persons_yes_is_recorded_and_confirms_the_identity(fake_aws, tmp_path, shape):
    client, sent = _client(tmp_path)

    await _held_and_approved(client, shape)
    answer = await access.answer(SESSION, ARGS)

    assert len(sent) == 1
    assert answer["ok"] is True
    text = answer["text"]
    assert f"account {ACCOUNT}" in text and f"Role {ROLE}" in text and "partition aws" in text
    assert "AWS_CONFIG_FILE=" in text and "AWS_SHARED_CREDENTIALS_FILE=" in text
    assert "AWS_PROFILE=default AWS_DEFAULT_PROFILE=default" in text
    assert not any(secret in text for secret in SECRET_TEXTS)
    assert text.startswith("This AWS account and role is confirmed:"), text
    assert "A person" not in text and "YOLO" not in text and "Trust" not in text
    assert state.confirmed_in(KEY) == SESSION


async def _first_chat_confirmed(tmp_path) -> AcpClient:
    """One chat in which a person said yes to the default setup's identity."""
    first, _sent = _client(tmp_path / "first")
    await _held_and_approved(first)
    assert (await access.answer(SESSION, ARGS))["ok"] is True
    return first


@pytest.mark.asyncio
async def test_after_a_yes_another_chats_call_is_not_held_and_its_record_names_the_yes(
    fake_aws, tmp_path, audit
):
    """The second chat's call is an ordinary one: its approval mode answers it."""
    await _first_chat_confirmed(tmp_path)
    second, _sent = _client(tmp_path / "second", session=OTHER_SESSION)
    event, options = event_from_wire(with_options=True, call_id="call-2")

    assert await person_ask.needs_person(event) == ""
    assert await person_ask.held_phrases(event) == []
    _ask(second, event, options)
    assert await second.approve_tool(42) is True
    answer = await access.answer(OTHER_SESSION, ARGS)

    assert answer["ok"] is True
    # The prefix is the second chat's own, and the record says whose yes it rode on.
    assert state.config_path_for(second) in answer["text"]
    row = audit.log_api_access.call_args.kwargs
    assert (row["caller"], row["outcome"]) == (OTHER_SESSION, "ok")
    assert f"confirmed_in={SESSION}" in row["resources"]
    assert state.sessions_on(second) == (OTHER_SESSION,)
    assert state.confirmed_in(KEY) == SESSION


@pytest.mark.asyncio
async def test_after_a_yes_a_call_for_another_identity_is_held_again(fake_aws, tmp_path):
    """A yes covers the account and role the person was shown, not a profile name."""
    await _first_chat_confirmed(tmp_path)
    fake_aws.identities["other-role"] = (ACCOUNT, role_arn(role="another-role"))

    other_role = event_from_wire(profile="other-role", call_id="call-2")
    assert await person_ask.needs_person(other_role) == hold.TERM
    assert await person_ask.needs_person(event_from_wire(profile="missing", call_id="call-3"))
    fake_aws.identities[""] = (OTHER_ACCOUNT, role_arn(account=OTHER_ACCOUNT))
    repointed = event_from_wire(call_id="call-4")
    assert await person_ask.needs_person(repointed) == hold.TERM
    assert f"Account: {OTHER_ACCOUNT}" in repointed.tool_input


@pytest.mark.asyncio
async def test_a_call_let_through_then_repointed_before_the_tool_runs_confirms_nothing(
    fake_aws, tmp_path
):
    """An approval mode's yes never confirms an identity no person was shown."""
    first = await _first_chat_confirmed(tmp_path)
    event, options = event_from_wire(with_options=True, call_id="call-2")
    assert await person_ask.needs_person(event) == ""
    _ask(first, event, options)
    assert await first.approve_tool(42) is True
    fake_aws.identities[""] = (OTHER_ACCOUNT, role_arn(account=OTHER_ACCOUNT))

    answer = await access.answer(SESSION, ARGS)

    assert answer["code"] == "identity_changed"
    assert state._confirms == {KEY: SESSION}


@pytest.mark.asyncio
async def test_the_harness_is_answered_allow_once_even_for_an_always_press(fake_aws, tmp_path):
    """An allow-always would stop KAS asking, and the next call would reach no gate."""
    client, sent = _client(tmp_path)
    event, options = event_from_wire(with_options=True)
    assert options["always"] == "always-accept"
    await person_ask.needs_person(event)
    _ask(client, event, options)

    assert await client.approve_tool(42, always=True) is True

    assert sent == [{"outcome": {"outcome": OUTCOME_SELECTED, "optionId": "accept"}}]
    assert ApprovalMint(SESSION, event).once_only is True


@pytest.mark.asyncio
async def test_an_approval_nobody_asked_the_hold_about_records_nothing(fake_aws, tmp_path):
    """A rung that approves on its own never consulted the hold: the tool is then refused."""
    client, sent = _client(tmp_path)
    event, options = event_from_wire(with_options=True)
    _ask(client, event, options)

    assert await client.approve_tool(42) is True
    answer = await access.answer(SESSION, ARGS)

    assert len(sent) == 1  # the harness was told yes
    assert answer == {"ok": False, "reason": access.NO_APPROVAL, "code": "no_approval"}
    assert state._confirms == {}


@pytest.mark.asyncio
async def test_a_call_that_reached_the_tool_with_no_request_is_refused(fake_aws, tmp_path):
    """A pre-approved server raises no request at all: nothing was recorded for the call."""
    client, _sent = _client(tmp_path)

    answer = await access.answer(SESSION, ARGS)

    assert answer["code"] == "no_approval"
    assert ACCOUNT not in json.dumps(answer) and "dashboard" not in json.dumps(answer).lower()
    assert fake_aws.calls == []


@pytest.mark.asyncio
async def test_the_approval_is_single_use(fake_aws, tmp_path):
    client, _sent = _client(tmp_path)
    await _held_and_approved(client)

    assert (await access.answer(SESSION, ARGS))["ok"] is True
    assert (await access.answer(SESSION, ARGS))["code"] == "no_approval"


@pytest.mark.asyncio
async def test_the_approval_binds_the_arguments_the_person_saw(fake_aws, tmp_path):
    client, _sent = _client(tmp_path)
    fake_aws.identities["work"] = (ACCOUNT, role_arn())
    await _held_and_approved(client)

    assert (await access.answer(SESSION, {"profile": "work", "task": TASK}))["ok"] is False
    assert (await access.answer(SESSION, {"profile": "", "task": "another"}))["ok"] is False
    assert (await access.answer("another-session", ARGS))["ok"] is False
    assert state._confirms == {}


@pytest.mark.asyncio
async def test_an_answer_that_never_reached_the_harness_leaves_no_approval(fake_aws, tmp_path):
    client, _sent = _client(tmp_path)
    event, options = event_from_wire(with_options=True)
    await person_ask.needs_person(event)
    _ask(client, event, options)

    async def _fail(request_id, payload, **recheck):
        recheck["before_write"]()
        raise ConnectionError("made-up broken pipe")

    client._send_response = AsyncMock(side_effect=_fail)
    with pytest.raises(ConnectionError):
        await client.approve_tool(42)

    assert (await access.answer(SESSION, ARGS))["code"] == "no_approval"


@pytest.mark.asyncio
async def test_a_turn_stopped_while_the_approval_waits_leaves_no_approval(fake_aws):
    event = event_from_wire()
    await person_ask.needs_person(event)
    mint = ApprovalMint(SESSION, event, object())

    mediated_request_capability.invalidate_session(SESSION)  # the person pressed Stop
    mint.mint()

    assert state.take_approval(SESSION, ARGS) is None


@pytest.mark.asyncio
async def test_a_rejected_call_cannot_be_approved_later_under_the_same_id(fake_aws, tmp_path):
    client, _sent = _client(tmp_path)
    event, options = event_from_wire(with_options=True)
    await person_ask.needs_person(event)
    _ask(client, event, options)
    client._send_response = AsyncMock()

    await client.reject_tool(42)
    _ask(client, event, options)  # the same id and arguments, asked of nobody this time
    await client.approve_tool(42)

    assert (await access.answer(SESSION, ARGS))["code"] == "no_approval"


# -- a process handed from one chat to another --------------------------------


def test_a_process_handed_from_one_chat_to_another_loses_its_bearer(tmp_path):
    """Rule two. What the earlier chat left running would ask as the later chat."""
    client, _sent = _client(tmp_path)
    assert state.config_path_for(client)

    client.rekey(SESSION)  # the same chat again: nothing changes
    assert state.config_path_for(client)

    client.rekey("dashboard:another-slot")
    assert state.config_path_for(client) == ""


def test_a_pooled_process_keeps_its_bearer_on_its_first_claim(tmp_path):
    client = AcpClient(work_dir=tmp_path)  # spawned with no session, as the pool does
    assert state.register_bearer("made-up-bearer-for-tests", client, "/made-up/config")

    client.rekey(SESSION)

    assert state.config_path_for(client) == "/made-up/config"


def test_a_runtime_session_handed_to_another_chat_drops_the_runtimes_bearer():
    import asyncio

    from kiro_crew.acp.session_handle import AcpSessionHandle

    class _Runtime:
        def __init__(self) -> None:
            self._session_queues: dict[str, Any] = {"sid-pool": asyncio.Queue()}

    runtime = _Runtime()
    handle = AcpSessionHandle("sid-pool", runtime._session_queues["sid-pool"], runtime)
    assert state.register_bearer("made-up-bearer-for-tests", runtime, "/made-up/config")

    handle.bind_session_key(SESSION)  # the pool's first claim
    assert state.config_path_for(runtime) == "/made-up/config"

    handle.bind_session_key("dashboard:another-slot")
    assert state.config_path_for(runtime) == ""


@pytest.mark.asyncio
async def test_a_session_with_no_key_cannot_be_confirmed(tmp_path):
    """A background or mint runtime's sessions have no key: nothing is ever confirmed there."""
    assert (await access.answer("", ARGS))["code"] == "bad_arguments"


# -- the gateway's answer -----------------------------------------------------


@pytest.mark.asyncio
async def test_a_yes_on_a_request_that_did_not_resolve_names_the_owners_step(fake_aws, tmp_path):
    client, _sent = _client(tmp_path)
    event, options = event_from_wire(profile="missing", with_options=True)
    await person_ask.needs_person(event)
    _ask(client, event, options)
    await client.approve_tool(42)

    answer = await access.answer(SESSION, {"profile": "missing", "task": TASK})

    assert answer["code"] == "not_resolved"
    assert resolve.OWNER_STEP in answer["reason"]
    assert state._confirms == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("seen_by_the_hold", [True, False], ids=["held_path", "kas_unasked"])
async def test_on_a_host_that_is_not_served_each_call_is_refused_with_no_card(
    fake_aws, monkeypatch, seen_by_the_hold
):
    """Two calls in a row: neither waits for a person, both get the reason and the step."""
    monkeypatch.setattr(resolve, "host_is_served", lambda: False)
    reason = f"{resolve.NOT_SERVED} {resolve.NOT_SERVED_STEP}"

    for call_id in ("call-1", "call-2"):
        if seen_by_the_hold:
            event = event_from_wire("kas", call_id=call_id)
            assert await person_ask.needs_person(event) == ""
        answer = await access.answer(SESSION, ARGS)

        assert answer == {"ok": False, "reason": reason, "code": "not_served"}
    assert resolve.OWNER_STEP not in reason
    assert state._confirms == {}
    assert fake_aws.calls == []


@pytest.mark.asyncio
async def test_a_provider_error_in_the_reply_passes_the_redactor(fake_aws, tmp_path, monkeypatch):
    import kiro_crew.security as security

    client, _sent = _client(tmp_path)
    fake_aws.identity_error = "made-up provider text that must not pass as it is"
    event, options = event_from_wire(profile="missing", with_options=True)
    await person_ask.needs_person(event)
    _ask(client, event, options)
    await client.approve_tool(42)
    monkeypatch.setattr(security, "redact", lambda text: "[REDACTED BY THE TEST]")

    answer = await access.answer(SESSION, {"profile": "missing", "task": TASK})

    assert "[REDACTED BY THE TEST]" in answer["reason"]
    assert "made-up provider text" not in answer["reason"]


@pytest.mark.asyncio
async def test_a_profile_repointed_between_the_yes_and_the_tool_confirms_nothing(
    fake_aws, tmp_path
):
    client, _sent = _client(tmp_path)
    await _held_and_approved(client)
    fake_aws.identities[""] = (OTHER_ACCOUNT, role_arn(account=OTHER_ACCOUNT))

    answer = await access.answer(SESSION, ARGS)

    assert answer["code"] == "identity_changed"
    assert OTHER_ACCOUNT not in answer["reason"] and ACCOUNT not in answer["reason"]
    assert state._confirms == {}


@pytest.mark.asyncio
async def test_a_chat_with_no_hand_out_confirms_nothing(fake_aws, tmp_path):
    client, _sent = _client(tmp_path, wired=False)
    await _held_and_approved(client)

    answer = await access.answer(SESSION, ARGS)

    assert answer == {"ok": False, "reason": access.NO_HANDOUT, "code": "no_handout"}
    assert state._confirms == {}


@pytest.mark.asyncio
async def test_a_named_profile_gets_a_prefix_that_names_it_and_no_file_is_written(
    fake_aws, tmp_path
):
    """The chat's folder is one its agent can write: a yes never makes the gateway write there."""
    client, _sent = _client(tmp_path)
    fake_aws.identities["work"] = (ACCOUNT, role_arn())
    config = state.config_path_for(client)
    folder = os.path.dirname(config)
    before = (open(config, encoding="utf-8").read(), os.stat(config).st_mtime_ns)
    await _held_and_approved(client, profile="work")

    answer = await access.answer(SESSION, {"profile": "work", "task": TASK})

    assert answer["ok"] is True
    assert (
        f"AWS_PROFILE=default AWS_DEFAULT_PROFILE=default {helper.PROFILE_ENV}=work"
        in answer["text"]
    )
    assert (open(config, encoding="utf-8").read(), os.stat(config).st_mtime_ns) == before
    assert os.listdir(folder) == [helper.CONFIG_NAME]
    assert state.confirmed_in(KEY) == SESSION


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [None, [], {"profile": 7}, {"task": ["x"]}, "text"])
async def test_arguments_that_are_not_the_tools_are_refused(fake_aws, args):
    assert (await access.answer(SESSION, args))["code"] == "bad_arguments"


@pytest.mark.asyncio
async def test_every_answer_leaves_a_record_with_names_only(fake_aws, tmp_path, audit):
    client, _sent = _client(tmp_path)
    await _held_and_approved(client)

    await access.answer(SESSION, ARGS)
    await access.answer(SESSION, ARGS)
    rows = [call.kwargs for call in audit.log_api_access.call_args_list]

    assert [(row["operation"], row["outcome"]) for row in rows] == [
        (access.OPERATION, "ok"),
        (access.OPERATION, "denied"),
    ]
    assert rows[0]["caller"] == SESSION and ACCOUNT in rows[0]["resources"]
    assert not any(secret in json.dumps(rows) for secret in SECRET_TEXTS)


def test_no_refusal_text_names_a_dashboard_page():
    """With no approvals page, a refusal must not send anyone to one."""
    texts = [
        access.NO_APPROVAL,
        access.NO_HANDOUT,
        resolve.OWNER_STEP,
        hold.HELD_PHRASE,
        hold.CARD_NOTICE,
    ]

    for text in texts:
        lowered = text.lower()
        assert "dashboard" not in lowered and "settings" not in lowered and "page" not in lowered


# -- the tool's handler -------------------------------------------------------

#: What follows a refusal: which tier shows `aws` what, then what not to try next.
EXPLAINED = f"\n\n{deny_guidance.AWS_TIER_LINE} {deny_guidance.AWS_HIDDEN_LINE}"


def _tool(monkeypatch, *, session: tuple[str, str], answer: Any) -> tuple[Any, list]:
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import aws_access as tool_mod

    posted: list = []

    def _post(path, body=None, *, timeout=30, session_key=None):
        posted.append((path, body, session_key))
        return answer

    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda refusal: session)
    monkeypatch.setattr(mcp_core, "_post", _post)
    return tool_mod, posted


def test_the_handler_posts_the_two_arguments_for_the_verified_session(monkeypatch):
    tool_mod, posted = _tool(
        monkeypatch, session=(SESSION, ""), answer={"ok": True, "text": "made-up confirmed text"}
    )

    out = tool_mod.aws_access(ACCESS_TOOL, {"profile": "work", "task": TASK, "extra": "ignored"})

    assert out == "made-up confirmed text"
    assert posted == [("/api/aws-access", {"profile": "work", "task": TASK}, SESSION)]


def test_the_handler_refuses_a_session_it_cannot_verify_and_posts_nothing(monkeypatch):
    tool_mod, posted = _tool(monkeypatch, session=("", "Refused: made-up reason"), answer={})

    assert tool_mod.aws_access(ACCESS_TOOL, {}) == f"Refused: made-up reason{EXPLAINED}"
    assert posted == []


@pytest.mark.parametrize(
    "answer",
    [
        {"ok": False, "reason": access.NO_APPROVAL, "code": "no_approval"},
        {"error": "caller session is not attested"},
        # Refused at connect: nothing reached the gateway, so this is a definite no.
        {"error": "Kiro Crew gateway not reachable on 127.0.0.1:1"},
        "not a mapping",
        {"ok": True},
    ],
)
def test_the_handler_turns_every_other_answer_into_no_access(monkeypatch, answer):
    tool_mod, _posted = _tool(monkeypatch, session=(SESSION, ""), answer=answer)

    out = tool_mod.aws_access(ACCESS_TOOL, {})

    assert out.startswith(("No AWS access: ", "Error: "))
    assert "AWS_CONFIG_FILE" not in out
    # A chat's note leaves what hides the owner's AWS files to this reply.
    assert out.endswith(EXPLAINED)


def test_a_lost_reply_is_an_unknown_outcome_and_not_a_refusal(monkeypatch):
    """The gateway answers only after the gate's yes, so a lost reply may hide a confirm."""
    lost = {"error": "timed out", "transport_error": True}
    tool_mod, posted = _tool(monkeypatch, session=(SESSION, ""), answer=lost)

    out = tool_mod.aws_access(ACCESS_TOOL, {"profile": "work", "task": TASK})

    assert len(posted) == 1
    assert out.startswith("Error: timed out. The outcome is unknown: this is not a refusal."), out
    assert "No AWS access" not in out and EXPLAINED not in out
    assert "Wait about a minute, then call aws_access once more" in out


@pytest.mark.asyncio
async def test_a_call_again_after_a_lost_reply_to_a_given_yes_raises_no_second_card(
    fake_aws, tmp_path
):
    """What the lost-reply answer tells the agent to do asks nobody a second time."""
    # The person's yes and the gateway's confirm happened; only the reply was lost.
    await _first_chat_confirmed(tmp_path)
    again = event_from_wire(call_id="call-again")

    assert await person_ask.needs_person(again) == ""
    assert await person_ask.held_phrases(again) == []


@pytest.mark.parametrize("code", ["bad_arguments", "identity_changed"])
def test_a_refusal_that_asks_for_another_call_ends_with_that_request(monkeypatch, code):
    answer = {"ok": False, "reason": "made-up. Call it again.", "code": code}
    tool_mod, _posted = _tool(monkeypatch, session=(SESSION, ""), answer=answer)

    assert tool_mod.aws_access(ACCESS_TOOL, {}) == "No AWS access: made-up. Call it again."


def test_the_tool_is_listed_titled_strict_and_local_only():
    from kiro_crew import session_environment
    from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS
    from kiro_crew.mcp_core_parts.identity import REFLEXIVE_TOOL_MODULES
    from kiro_crew.mcp_tools import build_tool_names

    assert ACCESS_TOOL in set(build_tool_names())
    assert "mcp_tools/aws_access.py" in REFLEXIVE_TOOL_MODULES
    assert ACCESS_TOOL in session_environment.LOCAL_ONLY_CORE_TOOLS
    assert "/api/aws-access" in _STRICT_INTERNAL_API_PATHS


# -- the gateway route --------------------------------------------------------


def _request(payload: Any, *, session: str = SESSION, internal_auth: bool = True) -> MagicMock:
    encoded = json.dumps(payload).encode()
    request = MagicMock()
    request.headers = {"X-Session-Key": session} if session else {}
    request.content_length = len(encoded)

    async def _chunks(size: int):
        for start in range(0, len(encoded), size):
            yield encoded[start : start + size]

    request.content = MagicMock()
    request.content.iter_chunked = _chunks
    request.can_read_body = True
    request.content_type = "application/json"
    request.charset = None
    request.get = lambda key, default=None: internal_auth if key == "internal_auth" else default
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("session", "internal_auth", "attested"),
    [("", True, True), (SESSION, False, True), (SESSION, True, False)],
    ids=["no-session-key", "no-internal-authority", "not-attested"],
)
async def test_the_route_refuses_a_caller_whose_session_is_not_attested(
    fake_aws, monkeypatch, session, internal_auth, attested
):
    from kiro_crew.dashboard.handlers import aws_access as route

    answered = AsyncMock()
    monkeypatch.setattr(access, "answer", answered)
    monkeypatch.setattr(route, "session_key_is_attested", lambda request, key: attested)

    response = await route.api_aws_access(
        _request(ARGS, session=session, internal_auth=internal_auth)
    )

    assert response.status == 403
    answered.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_route_answers_for_the_attested_session_only(fake_aws, monkeypatch):
    from kiro_crew.dashboard.handlers import aws_access as route

    answered = AsyncMock(return_value={"ok": False, "reason": "made-up", "code": "no_approval"})
    monkeypatch.setattr(access, "answer", answered)
    monkeypatch.setattr(route, "session_key_is_attested", lambda request, key: key == SESSION)

    response = await route.api_aws_access(_request(ARGS))

    assert response.status == 200
    assert json.loads(response.body)["code"] == "no_approval"
    answered.assert_awaited_once_with(SESSION, ARGS)


# -- the KAS rule -------------------------------------------------------------


def test_an_exact_ask_outranks_a_whole_server_allow(monkeypatch):
    """The default agent allows every tool of the core server; this one must still ask."""
    from kiro_crew.acp import batch_guard

    monkeypatch.setattr(resolve, "host_is_served", lambda: True)
    policy = {"rules": [{"capability": "mcp", "effect": "allow", "match": ["kirocrew-core/*"]}]}
    assert batch_guard._auto_approved(policy["rules"], kas_aws_ask.RESOURCE) is True

    out = kas_aws_ask.with_access_ask(policy)

    assert batch_guard._auto_approved(out["rules"], kas_aws_ask.RESOURCE) is False
    assert batch_guard._auto_approved(out["rules"], "kirocrew-core/resource_status") is True
    assert out["rules"][-1] == {
        "capability": "mcp",
        "effect": "ask",
        "match": [kas_aws_ask.RESOURCE],
    }
    assert policy["rules"] == [
        {"capability": "mcp", "effect": "allow", "match": ["kirocrew-core/*"]}
    ]


@pytest.mark.parametrize(
    "policy",
    [
        None,
        {},
        {"rules": None},
        "text",
        # Nothing here runs the tool unasked, so KAS already asks or refuses.
        {"rules": []},
        {"rules": [{"capability": "mcp", "effect": "allow", "match": ["docs-mcp/*"]}]},
        {
            "rules": [
                {"capability": "mcp", "effect": "allow", "match": ["kirocrew-core/*"]},
                {"capability": "mcp", "effect": "deny", "match": ["kirocrew-core/aws_access"]},
            ]
        },
    ],
)
def test_a_policy_that_does_not_run_the_tool_unasked_is_left_alone(policy):
    assert kas_aws_ask.with_access_ask(policy) is policy


def test_a_host_that_is_not_served_gets_no_ask_rule(monkeypatch):
    """The tool then runs unasked and refuses; no card asks for a yes that grants nothing."""
    monkeypatch.setattr(resolve, "host_is_served", lambda: False)
    policy = {"rules": [{"capability": "mcp", "effect": "allow", "match": ["kirocrew-core/*"]}]}

    assert kas_aws_ask.with_access_ask(policy) is policy


@pytest.mark.parametrize("allow", ["kirocrew-core/aws_access", "kirocrew-core/*", "*"])
def test_every_allow_that_reaches_the_tool_gets_the_ask(allow, monkeypatch):
    from kiro_crew.acp import batch_guard

    monkeypatch.setattr(resolve, "host_is_served", lambda: True)
    policy = {"rules": [{"capability": "mcp", "effect": "allow", "match": [allow]}]}

    out = kas_aws_ask.with_access_ask(policy)

    assert out["rules"][-1]["effect"] == "ask"
    assert batch_guard._auto_approved(out["rules"], kas_aws_ask.RESOURCE) is False

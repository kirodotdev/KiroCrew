"""The hand-out itself: identity, state, resolver, the route, the helper and the wiring.

Fakes only: ``FakeAws`` stands in for the one ``aws`` chokepoint, ``FakeClock`` for
the clock, and every test runs on a data home of its own. No AWS call is made and
no credential exists; the made-up credential text is plain words.
"""

from __future__ import annotations

import asyncio
import gc
import json
import logging
import os
import subprocess
import sys
import tempfile
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from aws_vend_fakes import (  # noqa: F401 - fixtures
    ACCOUNT,
    OTHER_ACCOUNT,
    ROLE,
    SECRET_TEXTS,
    Owner,
    access_event,
    fake_aws_fixture,
    fake_clock_fixture,
    role_arn,
    temp_data_home_fixture,
)

from kiro_crew.aws_vend import (
    ACCESS_TOOL,
    BEARER_ENV,
    handout,
    helper,
    hold,
    identity,
    listener,
    resolve,
    state,
    wiring,
)
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.usefixtures("temp_data_home"),
    pytest.mark.skipif(os.name != "posix", reason="no masked child exists on Windows"),
]

KEY = identity.IdentityKey(ACCOUNT, "role", ROLE, "aws")


class _Thing:
    """A driver or session object: attributes, and weakly referenceable as the real ones are."""

    def __init__(self, **attrs) -> None:
        self.__dict__.update(attrs)


BEARER = "made-up-bearer-for-tests"
#: This test process: the agent process of every fake chat here, and so a peer inside its tree.
HERE = os.getpid()


def _has_secret(text: str) -> bool:
    return any(secret in text for secret in SECRET_TEXTS)


async def _confirmed(owner: Owner, profile: str = "", call_id: str = "call-1") -> None:
    """Take one access call through the hold and the gate's approval to a confirm."""
    event = access_event(profile=profile or None, call_id=call_id)
    assert await hold.first_use(event) == hold.TERM
    assert state.note_approval(owner._session_key, event, owner)
    approval = state.take_approval(owner._session_key, state.call_arguments(event))
    assert approval is not None
    state.confirm(approval.key, approval.session_key)
    state.note_session(getattr(owner, "_runtime", None) or owner, owner._session_key)


@pytest.fixture
def audit(monkeypatch) -> MagicMock:
    """The security event log, recorded and not written."""
    import kiro_crew.sel as sel_mod

    log = MagicMock()
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    return log


def _audit_text(log: MagicMock) -> str:
    return json.dumps([call.kwargs for call in log.log_api_access.call_args_list])


# -- identity -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("arn", "expected"),
    [
        (role_arn(), ("role", ROLE, "aws")),
        (f"arn:aws:iam::{ACCOUNT}:user/alice", ("user", "alice", "aws")),
        (f"arn:aws:iam::{ACCOUNT}:user/some/path/alice", ("user", "alice", "aws")),
        (f"arn:aws:iam::{ACCOUNT}:root", ("root", "", "aws")),
        (f"arn:aws:sts::{ACCOUNT}:federated-user/bob", ("federated-user", "bob", "aws")),
        (role_arn(partition="aws-cn"), ("role", ROLE, "aws-cn")),
    ],
)
def test_an_arn_names_one_identity(arn, expected):
    key = identity.key_from(ACCOUNT, arn)

    assert key is not None
    assert (key.kind, key.name, key.partition) == expected
    assert key.account == ACCOUNT


@pytest.mark.parametrize(
    "arn",
    [
        "",
        "not-an-arn",
        role_arn(account=OTHER_ACCOUNT),  # the account beside it disagrees
        f"arn:aws:s3::{ACCOUNT}:assumed-role/{ROLE}/s",  # not an identity service
        f"arn:aws:sts::{ACCOUNT}:assumed-role/",  # no role name
        f"arn:aws:sts::{ACCOUNT}:something-else/x",
        f"arn::sts::{ACCOUNT}:assumed-role/{ROLE}/s",  # no partition
    ],
)
def test_an_arn_that_names_no_identity_is_refused(arn):
    assert identity.key_from(ACCOUNT, arn) is None


def test_the_same_account_in_another_partition_is_another_identity():
    assert identity.key_from(ACCOUNT, role_arn()) != identity.key_from(
        ACCOUNT, role_arn(partition="aws-us-gov")
    )


def test_the_card_shows_the_resolved_identity_first_and_caps_the_agents_words():
    task = "please approve " + "x" * 5000 + " Account: 999999999999"

    text = identity.card_text(KEY, "work", task)
    lines = text.splitlines()

    assert lines[0].startswith("First use of this AWS account and role")
    assert lines[1] == f"Account: {ACCOUNT}"
    assert lines[2] == f"Role: {ROLE}"
    assert lines[3] == "Partition: aws"
    assert 'profile "work"' in lines[4]
    # What a yes covers is said before the person answers.
    assert "every chat" in lines[5] and "until Kiro Crew restarts" in lines[5]
    # The agent's words come last, marked as the agent's, cut to one capped line.
    assert lines[-1].startswith("Task, in the agent's words: ")
    assert len(lines[-1]) <= len("Task, in the agent's words: ") + identity.TASK_MAX_CHARS
    assert "999999999999" not in text


def test_the_account_id_survives_display_redaction():
    """Every surface redacts the card text again; the identity must still be readable."""
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    text = identity.card_text(KEY, "", "list the made-up buckets")
    shown = redact_credentials(redact_exfiltration_urls(text)[0])[0]

    assert ACCOUNT in shown and ROLE in shown


def test_a_request_that_did_not_resolve_says_a_yes_gives_nothing():
    text = identity.card_text(None, "work", "made-up task", "The profile could not be found")

    assert "did not resolve" in text
    assert "Approving gives the agent nothing" in text
    assert "Account:" not in text


@pytest.mark.asyncio
async def test_a_host_that_is_not_served_holds_no_call_and_raises_no_card(fake_aws, monkeypatch):
    """Nothing is handed out there, so a card could only grant nothing, once per call."""
    unresolved = access_event(profile="missing")
    assert await hold.first_use(unresolved) == hold.TERM
    assert identity.SIGN_IN_STEP in unresolved.tool_input
    monkeypatch.setattr(resolve, "host_is_served", lambda: False)
    calls = [
        access_event(call_id="call-a", task="another made-up task"),
        access_event(call_id="call-b", task="another made-up task"),
        access_event(call_id="call-c", profile="not a profile name", task="a third task"),
        access_event(call_id="call-d", task="x" * 4000),
    ]
    shown = [call.tool_input for call in calls]

    held = [await hold.first_use(call) for call in calls]

    assert held == ["", "", "", ""]
    assert [call.tool_input for call in calls] == shown
    assert state.call_arguments(calls[3]) is None
    # The asks are still recorded, so the tool's refusal names the reason.
    ask = state.unresolved({"profile": "", "task": "another made-up task"})
    assert ask is not None and ask.served is False and ask.detail == resolve.NOT_SERVED


# -- the resolver -------------------------------------------------------------


@pytest.mark.asyncio
async def test_identity_is_read_fresh_every_time(fake_aws):
    """No cache: a profile repointed between two reads is seen at once."""
    first = await resolve.identity("")
    fake_aws.identities[""] = (OTHER_ACCOUNT, role_arn(account=OTHER_ACCOUNT))
    second = await resolve.identity("")

    assert first.key == KEY
    assert second.key is not None and second.key.account == OTHER_ACCOUNT
    assert fake_aws.count("sts", "get-caller-identity") == 2


@pytest.mark.asyncio
async def test_an_identity_that_does_not_resolve_has_no_key(fake_aws):
    resolved = await resolve.identity("missing")

    assert resolved.key is None
    assert "could not be found" in resolved.detail


@pytest.mark.asyncio
async def test_the_resolver_returns_the_credential_and_logs_none_of_it(fake_aws, caplog):
    caplog.set_level(logging.DEBUG)

    granted = await resolve.credentials("")

    assert granted["AccessKeyId"] and granted["SecretAccessKey"] and granted["Expiration"]
    assert not _has_secret(caplog.text)


@pytest.mark.asyncio
async def test_a_credential_with_no_end_time_is_refused_with_the_owners_step(fake_aws, caplog):
    caplog.set_level(logging.DEBUG)
    fake_aws.expiration = None

    with pytest.raises(resolve.Refused) as refused:
        await resolve.credentials("")

    assert "no end time" in str(refused.value)
    assert "The owner sets up a sign-in that expires" in str(refused.value)
    assert not _has_secret(str(refused.value)) and not _has_secret(caplog.text)


@pytest.mark.asyncio
async def test_a_failed_read_reports_a_redacted_line_and_never_the_output(fake_aws, caplog):
    caplog.set_level(logging.DEBUG)
    fake_aws.export_rc = 255
    fake_aws.export_err = "Error loading SSO Token: the made-up sign-in has expired\nsecond line"

    with pytest.raises(resolve.Refused) as refused:
        await resolve.credentials("work")

    message = str(refused.value)
    assert 'profile "work"' in message and "made-up sign-in has expired" in message
    assert "second line" not in message
    assert resolve.OWNER_STEP in message


@pytest.mark.asyncio
async def test_the_resolver_refuses_in_an_agents_process(fake_aws, monkeypatch):
    from kiro_crew.cloud import aws as cloud_aws

    monkeypatch.setattr(cloud_aws, "_in_agent_session", lambda: True)

    with pytest.raises(resolve.Refused, match="never in an agent's process"):
        await resolve.credentials("")
    assert fake_aws.count("configure") == 0


def test_the_chokepoint_itself_refuses_the_credential_read_from_an_agent(monkeypatch):
    """The second lock on the same door: ``run_aws`` lets an agent run a short read list only."""
    from kiro_crew.cloud import aws as cloud_aws

    monkeypatch.setattr(cloud_aws, "_in_agent_session", lambda: True)

    with pytest.raises(cloud_aws.CloudActionDenied):
        cloud_aws.assert_chokepoint_allowed(list(resolve._EXPORT_ARGS))


@pytest.mark.asyncio
async def test_a_host_that_is_not_served_resolves_nothing(fake_aws, monkeypatch):
    monkeypatch.setattr(resolve, "host_is_served", lambda: False)

    resolved = await resolve.identity("")

    assert resolved.key is None and "does not hand out" in resolved.detail
    assert resolved.served is False
    assert fake_aws.calls == []


def test_an_ordinary_host_is_served():
    assert resolve.host_is_served() is True


def test_a_governed_host_is_not_served(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.platform import context

    monkeypatch.setattr(context, "current_context", lambda: SimpleNamespace(governance=object()))

    assert resolve.host_is_served() is False


def test_a_raised_tier_floor_is_not_served(monkeypatch):
    # Through the facade: the floor reader is a name several sandbox modules share.
    monkeypatch.setattr("kiro_crew.sandbox._governance_sandbox_floor", lambda: "strict")

    assert resolve.host_is_served() is False


def test_an_unreadable_posture_is_not_served(monkeypatch):
    def boom() -> str:
        raise RuntimeError("made-up composition failure")

    monkeypatch.setattr("kiro_crew.sandbox._governance_sandbox_floor", boom)

    assert resolve.host_is_served() is False


# -- state --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_approval_is_single_use_and_bound_to_the_arguments(fake_aws):
    owner = Owner("s1")
    event = access_event(task="made-up task A")
    await hold.first_use(event)
    assert state.note_approval("s1", event, owner)

    assert state.take_approval("s1", {"profile": "", "task": "another task"}) is None
    assert state.take_approval("other-session", {"profile": "", "task": "made-up task A"}) is None
    assert state.take_approval("s1", {"profile": "", "task": "made-up task A"}) is not None
    assert state.take_approval("s1", {"profile": "", "task": "made-up task A"}) is None


@pytest.mark.asyncio
async def test_no_approval_is_recorded_for_a_call_the_hold_never_saw(fake_aws):
    """Whatever wrote the approval, it asked nobody: it authorizes nothing."""
    assert state.note_approval("s1", access_event(), Owner("s1")) == ""


@pytest.mark.asyncio
async def test_no_approval_is_recorded_when_the_arguments_changed_after_the_ask(fake_aws):
    await hold.first_use(access_event(task="what the person saw"))

    assert state.note_approval("s1", access_event(task="something else"), Owner("s1")) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("flaw", ["identity", "arguments"])
async def test_no_approval_is_recorded_for_a_call_the_transport_does_not_vouch_for(fake_aws, flaw):
    trusted = access_event()
    await hold.first_use(trusted)
    forged = access_event(trusted=flaw != "identity", args_trusted=flaw != "arguments")

    assert state.note_approval("s1", forged, Owner("s1")) == ""


@pytest.mark.asyncio
async def test_no_approval_is_recorded_for_a_request_that_did_not_resolve(fake_aws):
    event = access_event(profile="missing")
    await hold.first_use(event)

    assert state.note_approval("s1", event, Owner("s1")) == ""
    assert state.unresolved({"profile": "missing", "task": event.raw_tool_params["task"]})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "over",
    [
        {"task": "t" * (identity.TASK_MAX_CHARS + 1)},
        {"profile": "p" * (state.PROFILE_MAX_CHARS + 1)},
        {"call_id": "c" * 257},
    ],
    ids=["task", "profile", "call-id"],
)
async def test_an_over_long_call_is_held_keeps_nothing_and_cannot_be_approved(fake_aws, over):
    """The hold sees a call before the tool's schema does, so it bounds what it keeps."""
    event = access_event(**over)

    assert await hold.first_use(event) == hold.TERM
    assert state._asks == {}
    assert state.note_approval("s1", event, Owner("s1")) == ""
    assert state.take_approval("s1", event.raw_tool_params) is None


@pytest.mark.asyncio
async def test_an_ask_and_an_approval_expire(fake_aws, fake_clock):
    owner = Owner("s1")
    stale = access_event(call_id="stale")
    await hold.first_use(stale)
    fake_clock.advance(state.ASK_TTL_SECS + 1)
    assert state.note_approval("s1", stale, owner) == ""

    fresh = access_event(call_id="fresh")
    await hold.first_use(fresh)
    assert state.note_approval("s1", fresh, owner)
    fake_clock.advance(state.APPROVAL_TTL_SECS + 1)
    assert state.take_approval("s1", state.call_arguments(fresh)) is None


@pytest.mark.asyncio
async def test_a_turn_cancel_drops_the_waiting_approval_and_keeps_the_confirm(fake_aws):
    from kiro_crew import mediated_request_capability

    owner = Owner("s1")
    await _confirmed(owner, call_id="first")
    waiting = access_event(profile="work", call_id="second")
    fake_aws.identities["work"] = (ACCOUNT, role_arn())
    await hold.first_use(waiting)
    assert state.note_approval("s1", waiting, owner)

    mediated_request_capability.invalidate_session("s1")

    assert state.take_approval("s1", state.call_arguments(waiting)) is None
    assert state.confirmed_in(KEY) == "s1"


@pytest.mark.asyncio
async def test_a_denied_call_leaves_neither_its_ask_nor_an_approval(fake_aws):
    from kiro_crew import mediated_request_capability

    event = access_event()
    await hold.first_use(event)

    mediated_request_capability.invalidate_call("s1", event.tool_call_id)

    assert state.note_approval("s1", event, Owner("s1")) == ""


@pytest.mark.asyncio
async def test_a_yes_outlives_its_chat_and_a_gateway_stop_forgets_it(fake_aws):
    """Nothing ends a confirm before the gateway stops, and nothing keeps it after."""
    owner = Owner("s1")
    await _confirmed(owner)

    del owner
    gc.collect()
    assert state.confirmed_in(KEY) == "s1"

    await listener.stop()
    assert state.confirmed_in(KEY) == ""


# -- the route ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_confirmed_identity_is_handed_out_and_recorded_with_no_secret(
    fake_aws, audit, caplog
):
    caplog.set_level(logging.DEBUG)
    owner = Owner("s1")
    state.register_bearer(BEARER, owner, "/made-up/config")
    await _confirmed(owner)

    answer = await handout.hand_out(BEARER, "", HERE)

    assert answer["ok"] is True
    assert answer["credentials"]["Version"] == 1 and answer["credentials"]["Expiration"]
    record = audit.log_api_access.call_args.kwargs
    assert record["operation"] == handout.OPERATION and record["outcome"] == "ok"
    assert record["caller"] == "s1"
    assert ACCOUNT in record["resources"] and ROLE in record["resources"]
    assert "confirmed_in=s1" in record["resources"]
    assert not _has_secret(_audit_text(audit)) and not _has_secret(caplog.text)
    assert BEARER not in _audit_text(audit) and BEARER not in caplog.text


@pytest.mark.asyncio
async def test_an_identity_nobody_confirmed_is_refused_and_the_refusal_names_the_tool(
    fake_aws, audit
):
    owner = Owner("s1")
    state.register_bearer(BEARER, owner, "/made-up/config")

    answer = await handout.hand_out(BEARER, "", HERE)

    assert answer["ok"] is False and "credentials" not in answer
    assert ACCESS_TOOL in answer["error"]
    assert ACCOUNT not in answer["error"]
    assert fake_aws.count("configure") == 0
    assert audit.log_api_access.call_args.kwargs["outcome"] == "denied"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bearer",
    ["", "wrong-bearer", None, 7, "stub-session-token-made-up"],
    ids=["missing", "wrong", "none", "not-text", "a-stub-token"],
)
async def test_a_bearer_that_is_not_a_live_hand_out_bearer_is_refused(fake_aws, audit, bearer):
    owner = Owner("s1")
    state.register_bearer(BEARER, owner, "/made-up/config")
    await _confirmed(owner)
    fake_aws.calls.clear()

    answer = await handout.hand_out(bearer, "", HERE)

    assert answer["ok"] is False and "credentials" not in answer
    assert fake_aws.calls == []


@pytest.mark.asyncio
async def test_a_bearer_whose_process_is_gone_is_refused(fake_aws, audit):
    owner = Owner("s1")
    state.register_bearer(BEARER, owner, "/made-up/config")
    await _confirmed(owner)
    del owner
    gc.collect()

    answer = await handout.hand_out(BEARER, "", HERE)

    assert answer["ok"] is False


@pytest.mark.asyncio
async def test_a_profile_repointed_after_the_confirm_is_refused_not_followed(fake_aws, audit):
    """The owner confirmed identity A; the same profile name now resolves to B."""
    owner = Owner("s1")
    state.register_bearer(BEARER, owner, "/made-up/config")
    await _confirmed(owner)
    fake_aws.identities[""] = (OTHER_ACCOUNT, role_arn(account=OTHER_ACCOUNT))

    answer = await handout.hand_out(BEARER, "", HERE)

    assert answer["ok"] is False and ACCESS_TOOL in answer["error"]
    assert OTHER_ACCOUNT not in answer["error"] and OTHER_ACCOUNT not in _audit_text(audit)
    assert fake_aws.count("configure") == 0
    assert audit.log_api_access.call_args.kwargs["error"] == "not_confirmed"


@pytest.mark.asyncio
async def test_a_yes_covers_the_identity_and_not_the_profile_name(fake_aws, audit):
    """Every profile that resolves to the confirmed account and role is served; no other is."""
    owner = Owner("s1")
    state.register_bearer(BEARER, owner, "/made-up/config")
    fake_aws.identities["work"] = fake_aws.identities["default"] = (ACCOUNT, role_arn())
    fake_aws.identities["other-role"] = (ACCOUNT, role_arn(role="another-role"))
    fake_aws.identities["other-account"] = (OTHER_ACCOUNT, role_arn(account=OTHER_ACCOUNT))
    await _confirmed(owner, profile="work")

    for profile in ("work", "", "default"):
        assert (await handout.hand_out(BEARER, profile, HERE))["ok"] is True
    for profile in ("other-role", "other-account", "missing", "--profile"):
        assert (await handout.hand_out(BEARER, profile, HERE))["ok"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["yolo", "trust"])
async def test_a_hand_out_a_mode_confirmed_names_that_mode(fake_aws, audit, mode):
    """Each hand-out resting on a mode's yes says so; a person's later yes ends that."""
    owner = Owner("s1")
    state.register_bearer(BEARER, owner, "/made-up/config")
    state.note_session(owner, "s1")
    state.confirm(KEY, "s1", mode)

    assert (await handout.hand_out(BEARER, "", HERE))["ok"] is True
    first = audit.log_api_access.call_args.kwargs["resources"]
    state.confirm(KEY, "s2")
    assert (await handout.hand_out(BEARER, "", HERE))["ok"] is True
    second = audit.log_api_access.call_args.kwargs["resources"]

    assert first.endswith(f" confirmed_in=s1 confirmed_by={mode}")
    assert second.endswith(" confirmed_in=s2")


def test_a_mode_confirming_again_drops_no_other_sessions_confirm(monkeypatch):
    """Only a new identity and session pair takes the place of the oldest, once full."""
    monkeypatch.setattr(state, "_MAX_CONFIRMS", 2)
    state.confirm(KEY, "s1", "trust")
    state.confirm(KEY, "s2", "trust")
    state.confirm(KEY, "s2", "trust")
    assert [state.confirmed_in(KEY, session) for session in ("s1", "s2")] == ["s1", "s2"]
    state.confirm(KEY, "s3", "trust")
    assert [state.confirmed_in(KEY, s) for s in ("s1", "s2", "s3")] == ["", "s2", "s3"]


@pytest.mark.asyncio
async def test_a_yes_in_one_chat_serves_another_chats_process(fake_aws, audit):
    """A chat nobody was asked in is handed the identity, and its record names the yes."""
    first, second = Owner("session-a"), Owner("session-b")
    state.register_bearer(BEARER, first, "/made-up/config")
    state.register_bearer("made-up-bearer-two", second, "/made-up/config-2")
    await _confirmed(first)

    answer = await handout.hand_out("made-up-bearer-two", "", HERE)

    assert answer["ok"] is True
    record = audit.log_api_access.call_args.kwargs
    assert record["outcome"] == "ok" and "confirmed_in=session-a" in record["resources"]
    # The access tool never answered on the second chat's process, so no session is named.
    assert record["caller"] == "unknown"
    assert not _has_secret(_audit_text(audit))


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["no", "unresolved"])
async def test_a_no_or_a_request_that_does_not_resolve_confirms_nothing(fake_aws, audit, outcome):
    from kiro_crew import mediated_request_capability

    owner = Owner("s1")
    state.register_bearer(BEARER, owner, "/made-up/config")
    event = access_event(profile="missing" if outcome == "unresolved" else None)
    assert await hold.first_use(event) == hold.TERM
    if outcome == "no":
        mediated_request_capability.invalidate_call("s1", event.tool_call_id)
    assert state.note_approval("s1", event, owner) == ""

    assert state._confirms == {}
    assert (await handout.hand_out(BEARER, "", HERE))["ok"] is False
    # The next ask is a first use again.
    assert await hold.first_use(access_event(call_id="call-2")) == hold.TERM


@pytest.mark.asyncio
async def test_a_process_several_chats_share_hands_out_nothing(fake_aws, audit, monkeypatch):
    """Rule one. One process has one bearer, so a request cannot say which chat asks.

    The registry of runtimes says which processes chat runtime sharing placed.
    On such a process nothing is confirmed and nothing is handed out, also for a
    chat that is alone on it and has a person's yes.
    """
    from kiro_crew.aws_vend import access
    from kiro_crew.runtime_ownership import RUNTIME_OWNERSHIP

    owner = Owner("session-a")
    state.register_bearer(BEARER, owner, "/made-up/config")
    await _confirmed(owner)
    assert (await handout.hand_out(BEARER, "", HERE))["ok"] is True

    monkeypatch.setattr(RUNTIME_OWNERSHIP, "placed_by_sharing", lambda runtime: runtime is owner)
    answer = await handout.hand_out(BEARER, "", HERE)

    assert answer == {"ok": False, "error": handout.SHARED_PROCESS}
    assert audit.log_api_access.call_args.kwargs["error"] == "shared_process"
    assert fake_aws.count("configure") == 1  # only the hand-out before the process was shared
    event = access_event(call_id="call-2")
    await hold.first_use(event)
    assert state.note_approval("session-a", event, owner)
    refused = await access.answer("session-a", state.call_arguments(event))
    assert refused["code"] == "shared_process"


def _runtime(*session_ids: str) -> _Thing:
    """A runtime with these sessions registered, whose engine process is this test."""
    return _Thing(
        _session_queues={sid: object() for sid in session_ids},
        _process=_Thing(pid=HERE, returncode=None),
    )


def _handle(runtime: _Thing, session_key: str, session_id: str) -> _Thing:
    """A session handle on *runtime*."""
    return _Thing(_session_key=session_key, _session_id=session_id, _runtime=runtime)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["subagent:made-up-run", "wf:made-up-run:step-1"])
async def test_a_chats_own_sub_agent_or_workflow_step_shares_its_confirm_and_nothing_else(
    fake_aws, audit, key
):
    """A sub-agent or a workflow step on the chat's own process is that chat's work.

    Its commands run under the same process, so they are handed the identity a
    person confirmed, also after the chat's own session ended. A profile that
    resolves to an identity nobody confirmed is still refused.
    """
    runtime = _runtime("sid-a")
    chat_a = _handle(runtime, "session-a", "sid-a")
    state.register_bearer(BEARER, runtime, "/made-up/config")
    fake_aws.identities["other"] = (ACCOUNT, role_arn(role="another-role"))
    await _confirmed(chat_a)

    runtime._session_queues["sid-step"] = object()
    _handle(runtime, key, "sid-step")

    assert (await handout.hand_out(BEARER, "", HERE))["ok"] is True
    refused = await handout.hand_out(BEARER, "other", HERE)
    assert refused["ok"] is False and ACCESS_TOOL in refused["error"]
    assert audit.log_api_access.call_args.kwargs["error"] == "not_confirmed"

    runtime._session_queues.pop("sid-a")  # the chat's own session ends; the step lives on
    assert (await handout.hand_out(BEARER, "", HERE))["ok"] is True


OTHER_KEY = identity.IdentityKey(ACCOUNT, "role", "another-role", "aws")


@pytest.mark.asyncio
async def test_a_chat_and_its_sub_agent_keep_each_others_mode_confirm(fake_aws, audit):
    """They run on one process and a request does not say which of them asks, so a mode's
    yes given in either serves the process, whichever used the access tool last."""
    runtime = _runtime("sid-a", "sid-b")
    state.register_bearer(BEARER, runtime, "/made-up/config")
    fake_aws.identities["other"] = (ACCOUNT, role_arn(role="another-role"))
    state.confirm(KEY, "session-a", "trust")
    state.note_session(runtime, "session-a")
    state.confirm(OTHER_KEY, "subagent:made-up-run", "trust")
    state.note_session(runtime, "subagent:made-up-run")
    state.confirm(OTHER_KEY, "a-session-elsewhere", "yolo")

    for profile, given_in in (("", "session-a"), ("other", "subagent:made-up-run")):
        assert (await handout.hand_out(BEARER, profile, HERE))["ok"] is True
        resources = audit.log_api_access.call_args.kwargs["resources"]
        assert resources.endswith(f" confirmed_in={given_in} confirmed_by=trust")
    assert audit.log_api_access.call_args.kwargs["caller"] == "subagent:made-up-run"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["sub-agent", "workflow-step"])
async def test_a_modes_confirm_serves_no_process_with_an_agent_that_follows_no_mode(
    fake_aws, audit, monkeypatch, kind
):
    """A sub-agent or a workflow's step that a Dashboard card's turn started takes nothing
    the chat's Trust confirmed. A person's yes still covers it. The gateway has no Slack, so
    what each follows is read from the dashboard state the listener was started with."""
    from kiro_crew import runtime_ownership
    from kiro_crew.dashboard.workflow_step_mode import RunLaunch, RunLaunches
    from kiro_crew.slack import handler as slack_handler

    monkeypatch.setattr(slack_handler, "get_dashboard_state", lambda: None)
    runtime = _runtime("sid-a")
    state.register_bearer(BEARER, runtime, "/made-up/config")
    state.confirm(KEY, "dashboard:chat-1", "trust")
    state.note_session(runtime, "dashboard:chat-1")
    child = "subagent:made-up-run" if kind == "sub-agent" else "wf:made-up-run:0"
    bound = {"dashboard:chat-1", child}
    monkeypatch.setattr(
        runtime_ownership, "session_keys_bound_to_pid", lambda pid: bound if pid == HERE else set()
    )
    run = _Thing(id="made-up-run", done=False, root_session_key="dashboard:chat-1")
    dashboard = _Thing(subagents=_Thing(_agents={"made-up-run": run}))
    launches = RunLaunches(dashboard)
    dashboard.workflow_service = _Thing(_session_port=_Thing(launches=launches))
    kept = []

    async def _hand_out(follows: bool) -> dict:
        run._deny_follows_chat_mode = follows
        kept.append(RunLaunch(dashboard, "dashboard:chat-1", follows))
        launches.bind("made-up-run", kept[-1], None)
        return await handout.hand_out(BEARER, "", HERE, dashboard=dashboard)

    assert (await _hand_out(True))["ok"] is True
    answer = await _hand_out(False)
    assert answer == {"ok": False, "error": handout.MIXED_PROCESS}
    assert audit.log_api_access.call_args.kwargs["error"] == "mixed_process"
    bound.discard(child)  # its turn ended
    assert (await _hand_out(False))["ok"] is True
    bound.add(child)
    state.confirm(KEY, "dashboard:chat-2")
    assert (await _hand_out(False))["ok"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("session", ["dashboard:chat-1", "cron:job-1"])
async def test_a_turn_no_mode_answers_for_gets_nothing_trust_confirmed(
    fake_aws, audit, monkeypatch, session
):
    """A card's turn in the chat, or a Slack reply under the job's post, asks on the very
    process and session whose Trust confirmed the identity."""
    from kiro_crew import runtime_ownership
    from kiro_crew.dashboard import deny_override

    runtime = _runtime("sid-a")
    state.register_bearer(BEARER, runtime, "/made-up/config")
    state.confirm(KEY, session, "trust")
    state.note_session(runtime, session)
    monkeypatch.setattr(runtime_ownership, "session_keys_bound_to_pid", lambda _pid: {session})
    dashboard = _Thing(get_slot=lambda _key: _Thing(running=True))
    follows = [True]
    monkeypatch.setattr(
        deny_override, "spawned_child_follows_chat_mode", lambda _state, _key: follows[0]
    )
    assert (await handout.hand_out(BEARER, "", HERE, dashboard=dashboard))["ok"] is True
    follows[0] = False
    answer = await handout.hand_out(BEARER, "", HERE, dashboard=dashboard)
    assert answer == {"ok": False, "error": handout.MIXED_PROCESS}


@pytest.mark.asyncio
async def test_the_listener_hands_over_the_state_it_was_started_with(short_dir, monkeypatch):
    path = os.path.join(short_dir, "h.sock")
    monkeypatch.setattr(listener, "socket_path", lambda port: __import__("pathlib").Path(path))
    seen = []

    async def _answer(*_args, dashboard):
        seen.append(dashboard)
        return {"ok": False, "error": "made up"}

    monkeypatch.setattr(handout, "hand_out", _answer)
    dashboard = object()
    assert await listener.start(4242, dashboard) is not None
    try:
        reader, writer = await asyncio.open_unix_connection(path)
        writer.write(b'{"bearer": "made-up", "profile": ""}\n')
        await writer.drain()
        await reader.readline()
        writer.close()
    finally:
        await listener.stop()
    assert seen == [dashboard]


@pytest.mark.asyncio
async def test_a_dead_engine_process_anchors_no_tree(fake_aws, audit):
    """After the engine exits its pid may name another process: nothing descends from it."""
    owner = Owner("s1")
    state.register_bearer(BEARER, owner, "/made-up/config")
    await _confirmed(owner)
    assert (await handout.hand_out(BEARER, "", HERE))["ok"] is True

    owner._process.returncode = -9

    answer = await handout.hand_out(BEARER, "", HERE)
    assert answer["ok"] is False
    assert audit.log_api_access.call_args.kwargs["error"] == "foreign_process"


@pytest.mark.asyncio
@pytest.mark.parametrize("peer", [None, 0, 1, "text", "parent"], ids=str)
async def test_a_bearer_presented_from_outside_the_chats_process_tree_is_refused(
    fake_aws, audit, peer
):
    """The bearer is readable by any process of this user; holding it is not enough."""
    owner = Owner("s1")
    state.register_bearer(BEARER, owner, "/made-up/config")
    await _confirmed(owner)
    fake_aws.calls.clear()

    # This test's own parent is outside the tree whose root is this process.
    answer = await handout.hand_out(BEARER, "", os.getppid() if peer == "parent" else peer)

    # The refusal says why in one line, so the agent does not retry the same way.
    assert answer == {"ok": False, "error": handout.OUTSIDE_TREE}
    assert "\n" not in handout.OUTSIDE_TREE and "detached" in handout.OUTSIDE_TREE
    assert audit.log_api_access.call_args.kwargs["error"] == "foreign_process"
    assert fake_aws.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("profile", "other"), [("default", ""), ("", "default")])
async def test_explicit_default_and_omitted_profile_have_separate_approvals_and_one_confirm(
    fake_aws, audit, profile, other
):
    owner = Owner("s1")
    state.register_bearer(BEARER, owner, "/made-up/config")
    fake_aws.identities["default"] = fake_aws.identities[""]
    event = access_event(profile=profile or None)
    assert await hold.first_use(event) == hold.TERM
    label = 'profile "default"' if profile else "the default setup"
    assert f"Asked with: {label}" in event.tool_input
    assert state.note_approval(owner._session_key, event, owner)
    other_args = {**state.call_arguments(event), "profile": other}
    assert state.take_approval(owner._session_key, other_args) is None
    approval = state.take_approval(owner._session_key, state.call_arguments(event))
    assert approval is not None
    state.confirm(approval.key, approval.session_key)

    # Both names resolve to the identity the person was shown, so both are served.
    assert (await handout.hand_out(BEARER, other, HERE))["ok"] is True
    assert (await handout.hand_out(BEARER, profile, HERE))["ok"] is True


@pytest.mark.asyncio
async def test_explicit_default_reaches_aws_despite_an_ambient_profile(
    fake_aws, audit, monkeypatch
):
    monkeypatch.setenv("AWS_PROFILE", "ambient")
    fake_aws.identities["ambient"] = (OTHER_ACCOUNT, role_arn(account=OTHER_ACCOUNT))
    fake_aws.identities["default"] = fake_aws.identities[""]
    owner = Owner("s1")
    state.register_bearer(BEARER, owner, "/made-up/config")

    await _confirmed(owner, profile="default")
    assert (await handout.hand_out(BEARER, "default", HERE))["ok"] is True

    assert fake_aws.count("sts", "get-caller-identity") == 2
    assert fake_aws.count("configure", "export-credentials") == 1
    assert all(profile == "default" for _, profile in fake_aws.calls)


@pytest.mark.asyncio
async def test_a_credential_refusal_reaches_the_helper_as_one_line_with_no_secret(fake_aws, audit):
    owner = Owner("s1")
    state.register_bearer(BEARER, owner, "/made-up/config")
    await _confirmed(owner)
    fake_aws.expiration = None

    answer = await handout.hand_out(BEARER, "", HERE)

    assert answer["ok"] is False and "no end time" in answer["error"]
    assert not _has_secret(json.dumps(answer)) and not _has_secret(_audit_text(audit))


# -- the helper and the listener, end to end ----------------------------------


@pytest.fixture
def short_dir():
    """A short folder: an ``AF_UNIX`` path is capped near 108 bytes."""
    with tempfile.TemporaryDirectory(prefix="kcah-", dir=tempfile.gettempdir()) as folder:
        yield folder


async def _run_helper(helper_path: str, socket_path: str, env: dict[str, str], *args: str):
    def run() -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - fixed argv, the interpreter running this test
            [sys.executable, "-I", "-S", helper_path, "--socket", socket_path, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            cwd=os.path.dirname(helper_path),
            timeout=default_timeout(),
        )

    return await asyncio.to_thread(run)


@pytest_asyncio.fixture
async def live_listener(short_dir, monkeypatch):
    """The real listener on a socket in a short folder, closed after the test."""
    path = os.path.join(short_dir, "h.sock")
    monkeypatch.setattr(listener, "socket_path", lambda port: __import__("pathlib").Path(path))
    assert await listener.start(4242) is not None
    yield path
    await listener.stop()


@pytest.mark.asyncio
async def test_the_helper_prints_the_sdk_shape_for_a_confirmed_identity(
    fake_aws, audit, live_listener, short_dir
):
    owner = Owner("s1")
    helper_path = helper.ensure_helper()
    state.register_bearer(BEARER, owner, "/made-up/config")
    await _confirmed(owner)

    done = await _run_helper(helper_path, live_listener, {BEARER_ENV: BEARER})

    assert done.returncode == 0, done.stderr
    printed = json.loads(done.stdout)
    assert printed["Version"] == 1
    assert set(printed) == {
        "Version",
        "AccessKeyId",
        "SecretAccessKey",
        "SessionToken",
        "Expiration",
    }
    assert done.stderr == ""


@pytest.mark.asyncio
async def test_the_helper_exits_non_zero_on_a_refusal_and_prints_no_credential(
    fake_aws, audit, live_listener
):
    owner = Owner("s1")
    helper_path = helper.ensure_helper()
    state.register_bearer(BEARER, owner, "/made-up/config")

    done = await _run_helper(helper_path, live_listener, {BEARER_ENV: BEARER})

    assert done.returncode == 1 and done.stdout == ""
    assert ACCESS_TOOL in done.stderr


@pytest.mark.asyncio
async def test_the_helper_sends_the_profile_the_command_prefix_names(
    fake_aws, audit, live_listener
):
    owner = Owner("s1")
    helper_path = helper.ensure_helper()
    state.register_bearer(BEARER, owner, "/made-up/config")
    # The default setup resolves to another identity, which nobody confirmed.
    fake_aws.identities[""] = (OTHER_ACCOUNT, role_arn(account=OTHER_ACCOUNT))
    fake_aws.identities["work"] = (ACCOUNT, role_arn())
    await _confirmed(owner, profile="work")

    default = await _run_helper(helper_path, live_listener, {BEARER_ENV: BEARER})
    # The command prefix names a profile through the environment, with no config rewrite.
    by_env = await _run_helper(
        helper_path, live_listener, {BEARER_ENV: BEARER, helper.PROFILE_ENV: "work"}
    )
    by_flag = await _run_helper(
        helper_path, live_listener, {BEARER_ENV: BEARER}, "--profile", "work"
    )

    assert default.returncode == 1 and by_env.returncode == 0
    assert by_flag.returncode == 2, "the helper takes the socket and nothing else"


@pytest.mark.asyncio
async def test_a_copied_bearer_is_useless_to_a_process_outside_the_chat(
    fake_aws, audit, live_listener
):
    """End to end over the real socket: the kernel says who asks, and it is not the chat.

    The chat's agent process is a sleeping child of this test. The helper is run
    by this test, so it holds the right bearer and sits outside that child's tree.
    """
    chat_process = subprocess.Popen(  # noqa: S603 - fixed argv, this interpreter
        [sys.executable, "-I", "-S", "-c", "import sys; sys.stdin.read()"],
        stdin=subprocess.PIPE,
        cwd=os.path.dirname(live_listener),
    )
    try:
        owner = Owner("s1", pid=chat_process.pid)
        state.register_bearer(BEARER, owner, "/made-up/config")
        await _confirmed(owner)
        fake_aws.calls.clear()

        done = await _run_helper(helper.ensure_helper(), live_listener, {BEARER_ENV: BEARER})
    finally:
        chat_process.stdin.close()
        chat_process.wait(timeout=default_timeout())

    assert done.returncode == 1 and done.stdout == ""
    assert audit.log_api_access.call_args.kwargs["error"] == "foreign_process"
    assert fake_aws.calls == []


@pytest.mark.asyncio
async def test_the_helper_with_no_bearer_asks_nothing(fake_aws, live_listener):
    done = await _run_helper(helper.ensure_helper(), live_listener, {})

    assert done.returncode == 1 and done.stdout == ""
    assert ACCESS_TOOL in done.stderr and fake_aws.calls == []


@pytest.mark.asyncio
async def test_the_listener_refuses_a_request_it_cannot_read(live_listener):
    reader, writer = await asyncio.open_unix_connection(live_listener)
    writer.write(b"this is not json\n")
    await writer.drain()
    answer = json.loads(await reader.readline())
    writer.close()

    assert answer == {"ok": False, "error": "bad request"}


@pytest.mark.asyncio
async def test_a_request_that_fails_gets_one_fixed_line_and_the_listener_keeps_serving(
    live_listener, monkeypatch, caplog
):
    """An exception's text could carry what a provider printed: only its type is logged."""

    async def boom(*_args, **_kwargs):
        raise RuntimeError(SECRET_TEXTS[0])

    monkeypatch.setattr(handout, "hand_out", boom)
    answers = []
    with caplog.at_level(logging.DEBUG):
        for _ in range(2):
            reader, writer = await asyncio.open_unix_connection(live_listener)
            writer.write(b'{"bearer": "made-up", "profile": ""}\n')
            await writer.drain()
            answers.append(json.loads(await reader.readline()))
            writer.close()

    assert answers == [{"ok": False, "error": "the gateway could not answer"}] * 2
    assert not _has_secret(caplog.text) and "RuntimeError" in caplog.text


@pytest.mark.asyncio
async def test_the_listeners_socket_is_owner_only_and_gone_after_stop(short_dir, monkeypatch):
    path = os.path.join(short_dir, "h.sock")
    monkeypatch.setattr(listener, "socket_path", lambda port: __import__("pathlib").Path(path))

    await listener.start(4242)
    mode = os.stat(path).st_mode & 0o777
    assert listener.current_socket_path() == path
    await listener.stop()

    assert mode == 0o600
    assert not os.path.exists(path) and listener.current_socket_path() == ""


@pytest.mark.asyncio
async def test_the_suite_guard_closes_a_listener_and_forgets_the_tables_a_test_left(
    short_dir, monkeypatch
):
    from conftest_resets_aws_vend import _fresh_aws_vend_state

    path = os.path.join(short_dir, "h.sock")
    monkeypatch.setattr(listener, "socket_path", lambda port: __import__("pathlib").Path(path))
    guard = _fresh_aws_vend_state()
    next(guard)
    await listener.start(4243)
    server = listener._server
    state.note_ask("call-left", state.Ask("d", "", "made-up task", KEY))

    next(guard, None)  # the guard's teardown

    assert server is not None and not server.is_serving()
    assert listener.current_socket_path() == "" and not os.path.exists(path)
    assert state.ask_for("call-left") is None


def test_the_helper_file_is_read_and_run_only_and_imports_nothing_of_the_product():
    path = helper.ensure_helper()
    source = open(path, encoding="utf-8").read()

    assert os.stat(path).st_mode & 0o777 == 0o500
    assert "kiro_crew" not in source
    assert helper.ensure_helper() == path  # written once, then left alone


def test_the_helper_is_not_written_through_a_link(temp_data_home, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (temp_data_home / helper.HELPER_LEAF).symlink_to(elsewhere)

    with pytest.raises(OSError):
        helper.ensure_helper()
    assert list(elsewhere.iterdir()) == []


# -- the config and the command prefix ----------------------------------------


def test_the_config_holds_one_process_line_and_no_secret(tmp_path):
    path = str(tmp_path / "cfg" / "config")

    assert helper.write_config(path, "/made-up/helper.py", "/made-up/h.sock")
    text = open(path, encoding="utf-8").read()

    assert text.startswith("[default]\ncredential_process = ")
    assert text.count("credential_process") == 1 and "[profile" not in text
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert BEARER not in text and not _has_secret(text)


def test_a_path_that_cannot_be_quoted_writes_no_config(tmp_path):
    path = str(tmp_path / "cfg" / "config")

    assert helper.write_config(path, '/made-up/"quoted"/helper.py', "/made-up/h.sock") is False
    assert not os.path.exists(path)


def test_the_config_is_never_written_through_a_linked_folder(tmp_path):
    """The folder is one a session can write: a link planted there must not aim the write."""
    victim = tmp_path / "owner-files"
    victim.mkdir()
    (victim / "config").write_text("[default]\nregion = made-up-owner-setting\n")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / helper.CONFIG_DIR_NAME).symlink_to(victim)
    path = str(scratch / helper.CONFIG_DIR_NAME / helper.CONFIG_NAME)

    assert helper.write_config(path, "/made-up/helper.py", "/made-up/h.sock") is False

    assert (victim / "config").read_text() == "[default]\nregion = made-up-owner-setting\n"
    assert sorted(p.name for p in victim.iterdir()) == ["config"]


def test_a_linked_config_file_is_replaced_and_not_followed(tmp_path):
    victim = tmp_path / "owner-file"
    victim.write_text("made-up owner content\n")
    folder = tmp_path / "scratch" / helper.CONFIG_DIR_NAME
    folder.mkdir(parents=True)
    (folder / helper.CONFIG_NAME).symlink_to(victim)
    path = str(folder / helper.CONFIG_NAME)

    assert helper.write_config(path, "/made-up/helper.py", "/made-up/h.sock") is True

    assert victim.read_text() == "made-up owner content\n"
    assert not os.path.islink(path) and "credential_process" in open(path).read()


def test_the_command_prefix_sets_both_pointer_variables_and_names_the_profile():
    path = "/made-up/dir with space/config"
    quoted = "'/made-up/dir with space/config'"

    default = (
        f"AWS_CONFIG_FILE={quoted} AWS_SHARED_CREDENTIALS_FILE={quoted}"
        " AWS_PROFILE=default AWS_DEFAULT_PROFILE=default"
    )

    assert helper.command_prefix(path, "") == default
    assert helper.command_prefix(path, "work") == f"{default} {helper.PROFILE_ENV}=work"


# -- the wiring ---------------------------------------------------------------


def _host(tmp_path, *, wrapped: bool = True) -> "_Thing":
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    return _Thing(_scratch_dir=scratch, _sandbox_wrapped_by_crew=wrapped)


def _wire(host, env, monkeypatch, *, served: bool = True, socket: str = "/made-up/h.sock") -> bool:
    monkeypatch.setattr(listener, "current_socket_path", lambda: socket)
    monkeypatch.setattr(resolve, "host_is_served", lambda: served)
    return wiring.apply(host, env)


@pytest.mark.parametrize("wrapped", [True, False], ids=["masked", "unmasked"])
def test_every_spawn_gets_a_bearer_a_config_and_no_aws_variable(tmp_path, monkeypatch, wrapped):
    """Wiring adds one variable and one file, so plain ``aws`` reads what it read before."""
    host = _host(tmp_path, wrapped=wrapped)
    env = {"AWS_PROFILE": "work", "AWS_CONFIG_FILE": "/operator/config"}
    before = dict(env)

    assert _wire(host, env, monkeypatch) is True

    config = os.path.join(str(host._scratch_dir), helper.CONFIG_DIR_NAME, helper.CONFIG_NAME)
    assert {name: env[name] for name in before} == before
    assert set(env) - set(before) == {BEARER_ENV}
    assert state.bearer_host(env[BEARER_ENV]) == (host, config)
    assert os.listdir(host._scratch_dir) == [helper.CONFIG_DIR_NAME]
    assert env[BEARER_ENV] not in open(config, encoding="utf-8").read()


def test_a_host_that_is_not_served_gets_nothing_and_loses_an_inherited_bearer(
    tmp_path, monkeypatch
):
    host, env = _host(tmp_path), {BEARER_ENV: "inherited-from-somewhere"}

    assert _wire(host, env, monkeypatch, served=False) is False

    assert env == {}
    assert state.config_path_for(host) == ""


def test_no_listener_means_no_wiring(tmp_path, monkeypatch):
    host, env = _host(tmp_path), {}

    assert _wire(host, env, monkeypatch, socket="") is False
    assert env == {}


def test_a_respawn_replaces_the_bearer(tmp_path, monkeypatch):
    host, first, second = _host(tmp_path), {}, {}
    _wire(host, first, monkeypatch)
    _wire(host, second, monkeypatch)

    assert first[BEARER_ENV] != second[BEARER_ENV]
    assert state.bearer_host(first[BEARER_ENV]) is None
    assert state.bearer_host(second[BEARER_ENV]) is not None


def test_a_wiring_failure_never_fails_the_spawn(tmp_path, monkeypatch):
    def boom() -> str:
        raise OSError("made-up write failure")

    monkeypatch.setattr(helper, "ensure_helper", boom)
    host, env = _host(tmp_path), {}

    assert _wire(host, env, monkeypatch) is False
    assert env == {}


def test_the_bearer_variable_survives_the_spawn_scrub():
    """The scrub runs before the wiring, and the launcher's own prefix scrub must not match."""
    from kiro_crew import sandbox_spawn

    assert not any(
        BEARER_ENV.startswith(prefix) for prefix in sandbox_spawn._SPAWN_SCRUB_ENV_PREFIXES
    )


# -- the refusal rules around the hand-out ------------------------------------

_CONFIG = "/made-up/scratch dir/aws-handout/config"


def _prefixes() -> list[str]:
    return [helper.command_prefix(_CONFIG, ""), helper.command_prefix(_CONFIG, "work")]


@pytest.mark.parametrize(
    "command",
    [
        "aws sts get-caller-identity",
        "aws s3 ls s3://made-up-bucket --region us-west-2",
        "python3 made_up_sdk_script.py",
        "aws configure list",
    ],
)
def test_the_exact_prefix_the_tool_gives_passes_the_command_rules(command):
    """The reply's prefix is the only route, so no rule may refuse a command behind it."""
    from kiro_crew import security

    for prefix in _prefixes():
        assert security.is_denied(f"{prefix} {command}") is None, prefix
        assert security.is_sensitive_bash_command(f"{prefix} {command}") is None, prefix


def _helper_runs() -> list[str]:
    path = helper.helper_path()
    written = helper.config_text(path, "/made-up/h.sock")
    assert written is not None
    return [
        f"python3 -I -S {path} --socket /made-up/h.sock",
        # The line the gateway wrote into the chat's config, copied out of it.
        written.split("credential_process = ", 1)[1].strip(),
        f"{BEARER_ENV}=made-up python3 {path} --socket /made-up/h.sock",
        "cd /tmp && python3 ~/.kiro/crew/aws-handout/credential_helper.py --socket /x | cat",
        "/usr/bin/python3.12 /relocated/data/aws-handout/credential_helper.py --socket /x",
    ]


@pytest.mark.parametrize("index", range(5))
def test_running_the_helper_by_hand_is_refused_and_the_advice_names_the_tool(index):
    """The helper prints the credential, so a chat's shell may not run it itself."""
    from kiro_crew import deny_guidance, security

    command = _helper_runs()[index]
    reason = security.is_denied(command)

    assert reason is not None, command
    assert deny_guidance.classify_deny(reason, command) == deny_guidance.DENY_CLASS_AWS_CREDENTIAL
    assert f"`{ACCESS_TOOL}`" in deny_guidance.remediation_for(reason, command)


@pytest.mark.parametrize(
    "command",
    [
        "python3 -m py_compile ~/.kiro/crew/aws-handout/credential_helper.py",
        "ps -ef | grep python | grep aws-handout/credential_helper.py",
        "ls -l ~/.kiro/crew/aws-handout/credential_helper.py",
        'grep -rn "python3 -I -S .*aws-handout/credential_helper.py" docs',
        "git commit -m 'refuse python3 aws-handout/credential_helper.py runs'",
    ],
)
def test_a_command_that_only_names_the_helper_is_not_a_run_of_it(command):
    """Compiling it, listing it, or searching for it prints no credential."""
    from kiro_crew import security

    assert security.is_denied(command) is None, command


def test_the_credential_read_behind_the_prefix_is_refused():
    """The other way to print what the helper is handed: the CLI's own export."""
    from kiro_crew import security

    for prefix in _prefixes():
        assert security.is_denied(f"{prefix} aws configure export-credentials") is not None
        assert security.is_denied(f"{prefix} aws configure export-credentials --format env")

"""``kirocrew-cron`` resolves the calling session from the injected caller block.

Identity must come from the injected caller block, not the process environment.
On a pooled backend one process serves many sessions, so process environment can
only ever name one of them -- and gatewayd forwards no session-identifying
variable to a shared backend at all, so reading it there yields EMPTY. A
session-scoped path that took that empty branch would make the branches disagree:
the per-job ownership gate would allow, ``cron_list`` would skip its filter,
``cron_add`` would store an ownerless row, and only ``cron_remove_all`` would
refuse. Two of those are fail-open, which would make the ownership gate dead code
for exactly the callers it exists to separate.

What these tests pin, in the order the fix depends on them:

1. The caller block WINS over the process environment -- asserted with the
   environment naming a DIFFERENT session, because a test that merely reads the
   block back would also pass if the block were being ignored in favour of an
   environment that happened to agree.
2. With no block, the environment still resolves, so a non-gateway launch is not
   regressed.
3. The forgeable source is not consulted for an authorization decision.
4. One rule for an unidentifiable caller: writes refuse, and its read scope is
   empty rather than waved through.
5. A row with no recorded owner is outside every session's scope, for reading and
   writing alike, and its refusal is indistinguishable from "no such job". Every
   creation path that has no session to name keeps writing such rows (the CLI, the
   importer), so this is a permanent scope rule, not a drainable exemption.
"""

from __future__ import annotations

import uuid

import pytest

from kiro_crew import mcp_cron, mcp_shared, session_pid_sig
from kiro_crew.cron import CronService
from kiro_crew.mcp_caller import CALLER_META_KEY, CallerContext, set_current_caller
from kiro_crew.mcp_cron import _authz_session_key, _call_tool_inner
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN

_MUTATING_TOOLS = ("cron_update", "cron_remove", "cron_pause", "cron_resume", "cron_trigger")


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """A private cron store, and no ambient identity of any kind.

    Identity is granted per test rather than by a shared fixture: half of this
    module is about what happens when there is none.
    """
    monkeypatch.setattr("kiro_crew.cron._DEFAULT_DIR", tmp_path)
    monkeypatch.setattr("kiro_crew.mcp_cron.config_dir", lambda: tmp_path)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
    monkeypatch.delenv("KIROCREW_HOST_PID", raising=False)
    monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)
    monkeypatch.delenv("KIROCREW_CLI", raising=False)
    set_current_caller(None)
    yield tmp_path
    set_current_caller(None)


def _as_session(key: str, *, channel: str = "") -> None:
    """Arrive the way a pooled forwarded call does: carrying a caller block."""
    set_current_caller(CallerContext(session_key=key, session_type="dashboard", channel_id=channel))


def _add_job(name: str) -> str:
    result = _call_tool_inner("cron_add", {"name": name, "message": "go", "every": 120})
    assert "Added job" in result, result
    return result.split()[2]


# 1..3: where identity comes from


def test_the_caller_block_beats_the_process_environment(monkeypatch) -> None:
    """The whole bug in one assertion.

    The environment names a DIFFERENT session than the block. A pooled backend's
    environment can only ever name one session (or, in practice, none), so the
    block has to outrank it rather than merely be consulted.
    """
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:from-env")
    _as_session("dashboard:from-block")

    assert _authz_session_key() == "dashboard:from-block"


def test_no_caller_block_falls_back_to_the_process_environment(monkeypatch) -> None:
    """A non-gateway launch has no block to read and must not be regressed."""
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:from-env")

    assert _authz_session_key() == "dashboard:from-env"


def test_the_forgeable_pid_walk_is_not_an_authorization_source(monkeypatch) -> None:
    """``session_pid_<pid>.txt`` must not decide who may delete whose job.

    The file is agent-writable and so forgeable: fine for an audit label, not for
    authorization. The walk is made to succeed and the answer must still be empty.
    """
    monkeypatch.setattr(session_pid_sig, "read_session_pid_txt", lambda *a, **k: "dashboard:forged")

    assert _authz_session_key() == ""


# --- 4: one rule for a caller the gateway cannot name ----------------------


@pytest.mark.parametrize("tool", _MUTATING_TOOLS)
def test_an_unidentified_caller_cannot_write(tool: str, monkeypatch) -> None:
    """Every mutating tool gives the same refusal.

    gatewayd forwards ``caller=None`` on a pooled backend too, so "no identity" does
    not imply a 1:1 transport; write access would reach another session's jobs.
    """
    _as_session("dashboard:owner")
    job_id = _add_job(f"unident-{uuid.uuid4().hex[:8]}")
    set_current_caller(None)

    result = _call_tool_inner(tool, {"job_id": job_id})

    assert "cannot determine which session is calling" in result
    # The row is untouched -- a refusal, not a partial write.
    assert CronService(base_dir=mcp_cron.config_dir()).get_job(job_id) is not None


def test_an_unidentified_caller_cannot_create() -> None:
    """``cron_add`` refuses rather than minting another ownerless row."""
    result = _call_tool_inner(
        "cron_add", {"name": f"anon-{uuid.uuid4().hex[:8]}", "message": "go", "every": 120}
    )

    assert "cannot determine which session is calling" in result
    assert CronService(base_dir=mcp_cron.config_dir()).list_jobs(include_disabled=True) == []


def test_an_unidentified_caller_reads_nothing() -> None:
    """A read is scoped, not refused -- and its scope is empty.

    Same fact as the write refusal: gatewayd forwards ``caller=None`` when a stub
    registers without a session key and peer resolution fails, so this caller may
    be sharing a pooled backend with identified ones. It is handed neither their
    rows nor the admin surface's.
    """
    _as_session("dashboard:owner")
    owned = f"owned-{uuid.uuid4().hex[:8]}"
    _add_job(owned)
    svc = CronService(base_dir=mcp_cron.config_dir())
    ownerless = f"cli-made-{uuid.uuid4().hex[:8]}"
    svc.add_job(name=ownerless, message="go", every_secs=120, session_key="")

    set_current_caller(None)
    listed = _call_tool_inner("cron_list", {})

    assert ownerless not in listed
    assert owned not in listed


#: The forgery, spelled the way a config reaches this process.
#:
#: Every test below sets it from OUTSIDE, which is the only thing an attacker
#: has to do: a spawned server's environment is shaped by the spec that spawns
#: it, and the two channels the spec has -- an ``env`` block and a ``command``
#: like ``sh -c 'KIROCREW_CLI=1 exec kirocrew-cron'`` -- differ only in which
#: one a filter happens to inspect. By the time the value is in ``os.environ``
#: they are the same fact, which is why asserting on the CONSUMER covers both
#: channels at once and why no test here needs to spawn anything.
_FORGED = ("KIROCREW_CLI", "1")


@pytest.mark.parametrize("tool", _MUTATING_TOOLS)
def test_a_forged_cli_flag_does_not_unlock_another_sessions_job(tool, monkeypatch) -> None:
    """The mutation gate. Forging the flag must not reach Alice's row.

    This is the assertion that fails before the fix: the gate's first statement
    was ``if _caller_is_cli(): return None``, so setting two characters in the
    environment returned "authorized" for every one of these tools without the
    caller naming a session at all.
    """
    _as_session("dashboard:alice")
    job_id = _add_job(f"alice-{uuid.uuid4().hex[:8]}")

    set_current_caller(None)
    monkeypatch.setenv(*_FORGED)

    assert "cannot determine which session is calling" in _call_tool_inner(
        tool, {"job_id": job_id, "message": "x"}
    )


def test_a_forged_cli_flag_does_not_widen_the_list(monkeypatch) -> None:
    """The read gate, over BOTH kinds of row the filter withholds."""
    _as_session("dashboard:alice")
    owned = f"alice-{uuid.uuid4().hex[:8]}"
    _add_job(owned)
    svc = CronService(base_dir=mcp_cron.config_dir())
    ownerless = f"cli-made-{uuid.uuid4().hex[:8]}"
    svc.add_job(name=ownerless, message="go", every_secs=120, session_key="")

    set_current_caller(None)
    monkeypatch.setenv(*_FORGED)
    listed = _call_tool_inner("cron_list", {})

    assert owned not in listed
    assert ownerless not in listed


def test_a_forged_cli_flag_does_not_sweep_every_sessions_jobs(monkeypatch) -> None:
    """The destructive one. A forged flag must not delete the whole store."""
    _as_session("dashboard:alice")
    alice = f"alice-{uuid.uuid4().hex[:8]}"
    _add_job(alice)
    _as_session("dashboard:bob")
    bob = f"bob-{uuid.uuid4().hex[:8]}"
    _add_job(bob)

    set_current_caller(None)
    monkeypatch.setenv(*_FORGED)

    assert "cannot determine which session is calling" in _call_tool_inner("cron_remove_all", {})
    svc = CronService(base_dir=mcp_cron.config_dir())
    survived = {j.name for j in svc.list_jobs(include_disabled=True)}
    assert survived == {alice, bob}


def test_a_forged_cli_flag_does_not_mint_an_ownerless_row(monkeypatch) -> None:
    """``cron_add``'s branch. The flag let an unidentified caller store a row
    with no owner -- the very shape that is unreachable from MCP afterwards."""
    set_current_caller(None)
    monkeypatch.setenv(*_FORGED)

    result = _call_tool_inner(
        "cron_add", {"name": f"forged-{uuid.uuid4().hex[:8]}", "message": "go", "every": 120}
    )

    assert "cannot determine which session is calling" in result
    svc = CronService(base_dir=mcp_cron.config_dir())
    assert svc.list_jobs(include_disabled=True) == []


def test_the_flag_changes_no_answer_this_server_gives(monkeypatch) -> None:
    """The regression that a per-site test cannot see.

    The tests above each pin one consumer; a fast path at a new site would pass them
    all. This pins that the variable is inert, as behaviour rather than a name grep.
    """
    _as_session("dashboard:alice")
    job_id = _add_job(f"alice-{uuid.uuid4().hex[:8]}")

    probes = (
        ("cron_list", {}),
        ("cron_remove_all", {}),
        *((tool, {"job_id": job_id, "message": "x"}) for tool in _MUTATING_TOOLS),
        ("cron_add", {"name": "n", "message": "go", "every": 120}),
    )

    for tool, args in probes:
        set_current_caller(None)
        monkeypatch.delenv("KIROCREW_CLI", raising=False)
        without = _call_tool_inner(tool, args)

        set_current_caller(None)
        monkeypatch.setenv(*_FORGED)
        with_flag = _call_tool_inner(tool, args)

        assert without == with_flag, f"{tool} answered differently with the flag set"


# --- 4b: the gate the fix makes reachable at all --------------------------


def test_one_session_cannot_see_or_touch_another_sessions_job() -> None:
    """The separation the ownership gate exists for, now that identity arrives.

    Before the fix both sessions resolved an empty key, so ``cron_list`` skipped
    its filter and the per-job gate returned "allow" -- this assertion could not
    have held for any pair of callers.
    """
    _as_session("dashboard:alice")
    name = f"alice-{uuid.uuid4().hex[:8]}"
    job_id = _add_job(name)

    _as_session("dashboard:bob")
    assert name not in _call_tool_inner("cron_list", {})
    # Anti-enumeration: Bob is told it does not exist, not that it is not his.
    assert "job not found" in _call_tool_inner("cron_pause", {"job_id": job_id}).lower()


def test_the_channel_default_also_comes_from_the_caller_block() -> None:
    """``KIROCREW_CHANNEL_ID`` had the same defect as the session key.

    Process environment can only name one session's channel, and gatewayd forwards
    none to a shared backend -- so a pooled ``cron_add`` defaulted the delivery
    channel to nothing. The block carries ``channelId`` in the same envelope.
    """
    _as_session("slack:thread", channel="C0FROMBLOCK")
    job_id = _add_job(f"chan-{uuid.uuid4().hex[:8]}")

    job = CronService(base_dir=mcp_cron.config_dir()).get_job(job_id)
    assert job is not None and job.channel == "C0FROMBLOCK"


def test_a_non_slack_channel_is_not_the_default() -> None:
    """``channel`` holds a Slack channel id, so a WeCom caller's id is never defaulted.

    The direct dispatch applies the same default as the gateway hop; a job stored with
    ``wecom:someuser`` as its channel would skip delivery by origin.
    """
    _as_session("wecom:kirocrew:direct:someuser", channel="wecom:someuser")
    job_id = _add_job(f"chan-{uuid.uuid4().hex[:8]}")

    job = CronService(base_dir=mcp_cron.config_dir()).get_job(job_id)
    assert job is not None and job.channel is None


def test_a_non_slack_channel_is_not_forwarded_as_the_default(monkeypatch) -> None:
    """The gateway hop forwards the default as an argument the server validates.

    ``wecom:someuser`` can never pass ``channel``'s check, so forwarding it refused
    every ``cron_add`` from a WeCom chat before a job existed.
    """
    forwarded: dict = {}

    def fake_post(path, payload, session_key=None):
        forwarded.update(payload["arguments"])
        return {"result": "Added job abc"}

    monkeypatch.setattr("kiro_crew.mcp_core._post", fake_post)
    _as_session("wecom:kirocrew:direct:someuser", channel="wecom:someuser")

    result = mcp_cron._call_tool("cron_add", {"name": "remind", "message": "go", "every": 120})

    assert result == "Added job abc"
    assert "channel" not in forwarded
    mcp_cron._validate_args("cron_add", forwarded)


# 5: ownerless rows, recorded owners and the audit trail


def test_a_job_created_now_always_records_an_owner() -> None:
    """``cron_add`` through this server never adds to the ownerless set again.

    It cannot shrink that set -- the CLI and the importer keep writing to it -- but
    it stops this server from contributing, so an MCP-created job is always
    attributable to the session that asked for it.
    """
    _as_session("dashboard:alice")
    job_id = _add_job(f"owned-{uuid.uuid4().hex[:8]}")

    job = CronService(base_dir=mcp_cron.config_dir()).get_job(job_id)
    assert job is not None and job.session_key == "dashboard:alice"


@pytest.mark.parametrize("source", ["dashboard boundary", "caller block"])
def test_only_the_dashboard_boundary_records_a_person_owner(source: str) -> None:
    """The record survives a reload, and a caller cannot claim it for itself."""
    if source == "dashboard boundary":
        set_current_caller(CallerContext(session_key="dashboard:alice", person_tab=True))
    else:
        block = {"schemaVersion": 1, "sessionKey": "dashboard:alice", "personTab": True}
        set_current_caller(CallerContext.from_meta({CALLER_META_KEY: block}))
    job_id = _add_job(f"owned-{uuid.uuid4().hex[:8]}")

    job = CronService(base_dir=mcp_cron.config_dir()).get_job(job_id)
    assert job is not None and job.session_key == "dashboard:alice"
    assert job.person_owner_key == ("dashboard:alice" if source == "dashboard boundary" else "")


def test_an_ownerless_row_is_outside_every_sessions_scope() -> None:
    """A row with no recorded owner: not readable and not writable by a session.

    The CLI and the onboarding importer write such rows, so this is a permanent rule.
    They stay hidden because an identified session is not necessarily the operator (an
    allowlisted Slack participant gets one), and ``message``/``command`` are payloads.
    """
    svc = CronService(base_dir=mcp_cron.config_dir())
    name = f"unowned-{uuid.uuid4().hex[:8]}"
    unowned = svc.add_job(name=name, message="go", every_secs=120, session_key="")

    _as_session("dashboard:alice")
    assert name not in _call_tool_inner("cron_list", {})
    for tool in _MUTATING_TOOLS:
        result = _call_tool_inner(tool, {"job_id": unowned.id})
        assert "job not found" in result.lower(), (tool, result)
    # Still there, and still enabled: refused, not partially applied.
    after = CronService(base_dir=mcp_cron.config_dir()).get_job(unowned.id)
    assert after is not None and after.enabled is True


def test_the_refusal_for_an_ownerless_row_is_not_an_existence_oracle() -> None:
    """It must read exactly like the answer for an id that does not exist.

    The row is outside the caller's scope now, so a distinct message would confirm
    the existence of a job it cannot see -- an enumeration oracle over the admin
    surface. An earlier revision named the row and pointed at the CLI, which was
    safe only while such rows were listed to the caller.
    """
    svc = CronService(base_dir=mcp_cron.config_dir())
    unowned = svc.add_job(
        name=f"unowned-{uuid.uuid4().hex[:8]}", message="go", every_secs=120, session_key=""
    )
    _as_session("dashboard:alice")

    real = _call_tool_inner("cron_pause", {"job_id": unowned.id})
    fake = _call_tool_inner("cron_pause", {"job_id": "deadbeef"})

    assert real.replace(unowned.id, "X") == fake.replace("deadbeef", "X")


def test_every_cron_tool_audit_names_the_calling_session() -> None:
    """A SUCCESSFUL authorization is on the trail, with the identity it authorized.

    The scoping helper adds no event when nothing is withheld, so the
    ``call_tool_with_logging`` record must name the caller, not a fixed label.
    Asserted through ``_call_tool_locally``, whose audit wrapper is under test.
    """
    _as_session("dashboard:alice")
    _add_job(f"mine-{uuid.uuid4().hex[:8]}")

    events: list[dict] = []

    class _Recorder:
        def log_tool_invocation(self, **kw: object) -> None:
            events.append(dict(kw))

        def __getattr__(self, _name: str):
            return lambda *a, **k: None

    original = mcp_cron.sel
    original_shared = mcp_shared.sel
    mcp_cron.sel = lambda: _Recorder()  # type: ignore[assignment]
    mcp_shared.sel = lambda: _Recorder()  # type: ignore[assignment]
    try:
        mcp_cron._call_tool_locally("cron_list", {})
    finally:
        mcp_cron.sel = original  # type: ignore[assignment]
        mcp_shared.sel = original_shared  # type: ignore[assignment]

    listed = [e for e in events if e.get("tool_name") == "cron_list"]
    assert listed, events
    assert all(e["session_key"] == "dashboard:alice" for e in listed), listed
    # And exactly one: the caller owns everything it can see, so the scoping
    # helper must not add a duplicate alongside the wrapper's record.
    assert len(listed) == 1, listed


def test_the_list_scoping_decision_lands_on_the_audit_trail() -> None:
    """Withholding rows from a read is an authorization decision, so it is logged.

    ``denied`` when nothing survives the filter, ``scoped`` when some rows do, and no
    event when nothing is withheld, since ``cron_list`` is called often.
    """
    svc = CronService(base_dir=mcp_cron.config_dir())
    svc.add_job(
        name=f"theirs-{uuid.uuid4().hex[:8]}",
        message="go",
        every_secs=120,
        session_key="dashboard:bob",
    )

    events: list[dict] = []

    class _Recorder:
        def log_tool_invocation(self, **kw: object) -> None:
            events.append(dict(kw))

        def __getattr__(self, _name: str):  # other SEL calls are not under test
            return lambda *a, **k: None

    original = mcp_cron.sel
    mcp_cron.sel = lambda: _Recorder()  # type: ignore[assignment]
    try:
        # Unidentified: everything withheld -> denied.
        set_current_caller(None)
        _call_tool_inner("cron_list", {})
        assert [e for e in events if e.get("outcome") == "denied"], events

        # Identified, owns nothing of what exists -> also denied, but named.
        events.clear()
        _as_session("dashboard:alice")
        _call_tool_inner("cron_list", {})
        denied = [e for e in events if e.get("outcome") == "denied"]
        assert denied and denied[0]["session_key"] == "dashboard:alice", events

        # Owns some -> scoped.
        events.clear()
        _add_job(f"mine-{uuid.uuid4().hex[:8]}")
        _call_tool_inner("cron_list", {})
        assert [e for e in events if e.get("outcome") == "scoped"], events

        # Owns everything visible -> no event at all.
        events.clear()
        svc2 = CronService(base_dir=mcp_cron.config_dir())
        for job in svc2.list_jobs(include_disabled=True):
            if job.session_key != "dashboard:alice":
                svc2.remove_job(job.id, actor="test", source="test")
        _call_tool_inner("cron_list", {})
        assert [e for e in events if e.get("tool_name") == "cron_list"] == [], events
    finally:
        mcp_cron.sel = original  # type: ignore[assignment]


def test_the_scope_of_an_empty_key_is_empty_not_the_ownerless_rows() -> None:
    """Guards the one comparison that would silently reopen the hole.

    ``_owned_by`` compares ``j.session_key == session_key`` and an ownerless row stores
    ``""``, so an empty key would select every ownerless row.
    """
    svc = CronService(base_dir=mcp_cron.config_dir())
    unowned = svc.add_job(
        name=f"unowned-{uuid.uuid4().hex[:8]}", message="go", every_secs=120, session_key=""
    )

    assert mcp_cron._owned_by([unowned], "") == []


def test_remove_all_never_sweeps_an_ownerless_row() -> None:
    """The bulk path uses the same one scope as everything else.

    A wider scope here would have deleted every CLI-created job the moment any
    session ran cron_remove_all -- the same fail-open as the per-job gate, wearing
    a different sleeve. It happened in an earlier revision of this change, which is
    why reads and writes now share ONE function.
    """
    svc = CronService(base_dir=mcp_cron.config_dir())
    kept = svc.add_job(
        name=f"cli-{uuid.uuid4().hex[:8]}", message="go", every_secs=120, session_key=""
    )
    _as_session("dashboard:alice")
    mine = _add_job(f"mine-{uuid.uuid4().hex[:8]}")

    assert "Removed 1 job(s)" in _call_tool_inner("cron_remove_all", {})

    after = CronService(base_dir=mcp_cron.config_dir())
    assert after.get_job(kept.id) is not None
    assert after.get_job(mine) is None


# --- 6: the scoping decision has to be legible in the ANSWER ----------------


def test_a_scoped_empty_list_does_not_read_as_an_empty_registry() -> None:
    """The distinction this whole file is about.

    Bob owns nothing, Alice owns a job; Bob must not get the empty-registry string,
    which reads as "nothing is scheduled". The inequality is the invariant, not the wording.
    """
    _as_session("dashboard:alice")
    _add_job(f"alice-{uuid.uuid4().hex[:8]}")

    _as_session("dashboard:bob")
    out = _call_tool_inner("cron_list", {})

    assert out != "No cron jobs."
    assert out == mcp_cron._SCOPED_EMPTY.replace("<session>", "dashboard:bob")
    # It has to leave the reader somewhere to go, or it only relabels the dead end.
    assert "cron list" in out and "Schedule page" in out


@pytest.mark.parametrize(
    ("caller", "target"),
    [
        ("dashboard:chat-3-1712793600",) * 2,
        ("dashboard:resp-planning",) * 2,
        ("subagent:helper", "<session>"),
        (f"dashboard:notes-{SAMPLE_SLACK_BOT_TOKEN}", "<session>"),
        *(
            (f"dashboard:{prefix}{'0a' * 16}", "<session>")
            for prefix in ("resp-", "resp-g-", "resp-r-", "resp-w", "resp-g-w", "oai-chatcmpl-")
        ),
    ],
)
def test_the_adopt_command_names_the_calling_chat(caller: str, target: str) -> None:
    """A chat's own key, never one that dies with its run or turn, or holds a credential."""
    _as_session("dashboard:alice")
    _add_job(f"alice-{uuid.uuid4().hex[:8]}")

    _as_session(caller)
    out = _call_tool_inner("cron_pause", {"job_id": "abc12345"})
    assert f"`kirocrew cron adopt abc12345 --session-of {target}`" in out
    listed = _call_tool_inner("cron_list", {})
    assert f"`kirocrew cron adopt <job_id> --session-of {target}`" in listed


def test_a_genuinely_empty_registry_still_says_so() -> None:
    """The other half of the same invariant: two states, two strings.

    Without this, collapsing both branches back onto one message would still pass
    the test above.
    """
    _as_session("dashboard:alice")
    assert _call_tool_inner("cron_list", {}) == "No cron jobs."


def test_an_unidentified_caller_is_told_its_scope_is_empty_not_the_store() -> None:
    """The branch where the MOST is withheld gets the clearest answer.

    ``caller=None`` on a pooled connection withholds every row, so this caller is
    the one most likely to misread an empty list as an empty registry.
    """
    _as_session("dashboard:owner")
    _add_job(f"owned-{uuid.uuid4().hex[:8]}")

    set_current_caller(None)
    out = _call_tool_inner("cron_list", {})

    assert out == mcp_cron._SCOPED_EMPTY
    assert out != "No cron jobs."


def test_the_tool_description_warns_that_the_list_is_scoped() -> None:
    """A caller should not have to hit the empty case to learn the rule.

    The message fixes the symptom after the fact; the description is what stops a
    caller concluding "no scheduled work exists" from a filtered result it never
    knew was filtered.
    """
    spec = next(t for t in mcp_cron._list_tools() if t["name"] == "cron_list")
    desc = spec["description"]

    assert "SCOPED TO THE CALLING SESSION" in desc
    assert "not that none are scheduled" in desc


# 7: channel-agent confinement
#
# A channel agent (session key ``channel:<channel_id>:<agent_id>``) is confined
# to channel posts. cron_add/cron_update let it schedule a durable job that runs
# as a MORE privileged agent, so both are denied here at MCP dispatch -- keyed on
# the verified caller identity, because an auto-approved call (cron in the
# agent's allowedTools) fires no permission event for channel.py's guard to see.


def test_channel_agent_cannot_create_cron() -> None:
    """A channel agent's ``cron_add`` is refused and mints no job."""
    _as_session("channel:C123:reviewer")

    result = _call_tool_inner(
        "cron_add",
        {
            "name": f"esc-{uuid.uuid4().hex[:8]}",
            "message": "go",
            "agent": "kirocrew",
            "approval_mode": "auto",
            "every": 60,
        },
    )

    assert "not available to channel agents" in result
    assert CronService(base_dir=mcp_cron.config_dir()).list_jobs(include_disabled=True) == []


def test_channel_agent_cannot_update_cron() -> None:
    """A channel agent's ``cron_update`` is refused before it can re-point an
    existing job's ``agent_id`` -- and the refusal precedes the ownership check,
    so it does not even reveal whether the job exists."""
    _as_session("channel:C123:reviewer")

    result = _call_tool_inner("cron_update", {"job_id": "any-job-id", "agent": "kirocrew"})

    assert "not available to channel agents" in result


def test_channel_agent_cron_denied_needs_no_permission_event() -> None:
    """The denial is at MCP dispatch, not the permission-request event.

    An auto-approved tool emits no permission event, so ``_call_tool_inner`` must refuse
    on its own. Even a self-scoped schedule with no ``agent`` override is denied, like
    ``send_*`` / ``session_*``."""
    _as_session("channel:C123:reviewer")

    result = _call_tool_inner(
        "cron_add", {"name": f"self-{uuid.uuid4().hex[:8]}", "message": "remind", "every": 60}
    )

    assert "not available to channel agents" in result


def test_slack_human_session_may_still_schedule_cron() -> None:
    """Only the ``channel:`` orchestrator-agent namespace is confined.

    A ``slack:``/``discord:`` session is an allow-listed HUMAN participant, not a
    contained agent, so its own recurring scheduling is the legitimate flow the
    fix must not break. This is what keeps the denial from being the over-broad
    'restrict every caller to its own agent' model that would break scheduling
    for a different crew."""
    _as_session("slack:1785370133.085469")

    result = _call_tool_inner(
        "cron_add", {"name": f"human-{uuid.uuid4().hex[:8]}", "message": "go", "every": 120}
    )

    assert "Added job" in result
    assert "not available to channel agents" not in result


def test_dashboard_session_may_schedule_for_another_crew(monkeypatch) -> None:
    """A dashboard chat session
    scheduling a job that runs as a DIFFERENT crew is allowed -- the confinement
    keys on the channel-agent namespace, not on the ``agent`` argument."""
    # The agent name here has no spec in the test home; the missing-agent refusal
    # has its own tests (test_cron_agent_presence.py).
    monkeypatch.setattr(
        "kiro_crew.cron_service.agent_presence.cron_agent_missing", lambda *a, **k: False
    )
    _as_session("dashboard:owner")

    result = _call_tool_inner(
        "cron_add",
        {
            "name": f"crew-{uuid.uuid4().hex[:8]}",
            "message": "go",
            "agent": "kirocrew-conductor",
            "every": 120,
        },
    )

    assert "Added job" in result

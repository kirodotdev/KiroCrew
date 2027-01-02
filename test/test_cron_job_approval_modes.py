"""A scheduled job offers the chat's approval modes: Normal, Reads and Trust.

Stored values keep their meaning: ``""`` is Normal and ``"auto"`` is Trust, so a
job saved before runs as it did. ``trust_reads`` (Reads) is new, and it is a grant
like ``auto``: owner-only, policy-checked and vouched. ``approve_for_me`` is
refused by every writer with one code, since a job's run has nobody at the
dashboard for KAS to approve on behalf of.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.cron_service import approval_modes as job_modes

SESSION = "dashboard:slot9"


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_SESSION_KEY", SESSION)
    monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)
    return tmp_path


def _svc(home):
    from kiro_crew.cron import CronService

    return CronService(base_dir=home)


def _add(home, mode):
    return _svc(home).add_job(
        name="a", message="m", every_secs=120, session_key=SESSION, approval_mode=mode
    )


@pytest.mark.parametrize(
    ("spelling", "stored"),
    [
        ("", ""),
        ("default", ""),
        ("normal", ""),
        ("reads", "trust_reads"),
        ("trust_reads", "trust_reads"),
        ("trust", "auto"),
        ("auto", "auto"),
    ],
)
def test_every_spelling_is_stored_as_the_value_older_builds_wrote(home, spelling, stored):
    assert _add(home, spelling).approval_mode == stored


def test_an_update_normalizes_too(home):
    job = _add(home, "")
    assert _svc(home).update_job(job.id, approval_mode="reads").approval_mode == "trust_reads"
    assert _svc(home).update_job(job.id, approval_mode="normal").approval_mode == ""


def test_the_store_refuses_approve_for_me_with_its_code(home):
    with pytest.raises(job_modes.ApproveForMeRefused) as exc:
        _add(home, "approve_for_me")
    assert job_modes.APPROVE_FOR_ME_REFUSED in str(exc.value)
    job = _add(home, "")
    with pytest.raises(job_modes.ApproveForMeRefused):
        _svc(home).update_job(job.id, approval_mode="approve_for_me")
    assert _svc(home).get_job(job.id).approval_mode == ""


def test_an_explicit_null_is_no_reset(home):
    job = _add(home, "auto")
    with pytest.raises(ValueError, match="Invalid approval_mode"):
        _svc(home).update_job(job.id, approval_mode=None)
    assert _svc(home).get_job(job.id).approval_mode == "auto"
    assert job_modes.write_refusal(None) == {
        "error": "invalid approval_mode",
        "code": "invalid_approval_mode",
    }


def test_turning_a_grant_back_on_clears_the_note_an_earlier_build_saved(home):
    import json

    from kiro_crew.cron_service.auto_vouch import LEGACY_STRIPPED_NOTE
    from kiro_crew.cron_service.store import _CRONS_FILE

    job = _add(home, "")
    path = home / _CRONS_FILE
    data = json.loads(path.read_text())
    data["jobs"][0]["last_error"] = LEGACY_STRIPPED_NOTE
    path.write_text(json.dumps(data))
    assert _svc(home).get_job(job.id).last_error == LEGACY_STRIPPED_NOTE
    _svc(home).update_job(job.id, approval_mode="trust")
    assert _svc(home).get_job(job.id).last_error is None


def test_an_unknown_mode_is_still_refused(home):
    with pytest.raises(ValueError, match="Invalid approval_mode"):
        _add(home, "yolo")


def _tool(name: str, args: dict) -> str:
    from kiro_crew import mcp_cron

    return mcp_cron._call_tool_locally(name, args)


@pytest.mark.parametrize("mode", ["trust", "auto", "trust_reads", "reads"])
def test_a_tool_cannot_turn_on_trust_or_reads_in_any_spelling(home, mode):
    result = _tool("cron_add", {"name": "a", "message": "m", "every": 120, "approval_mode": mode})
    assert "can only be turned on by the owner" in result, result
    assert _svc(home).list_jobs(include_disabled=True) == []


def test_the_tool_refuses_approve_for_me_with_its_code(home):
    result = _tool(
        "cron_add", {"name": "a", "message": "m", "every": 120, "approval_mode": "approve_for_me"}
    )
    assert result.startswith("Error:"), result
    assert job_modes.APPROVE_FOR_ME_REFUSED in result, result
    assert _svc(home).list_jobs(include_disabled=True) == []


def test_a_tool_may_still_set_normal(home):
    result = _tool(
        "cron_add", {"name": "a", "message": "m", "every": 120, "approval_mode": "normal"}
    )
    assert not result.startswith("Error"), result


def test_a_behaviour_edit_by_a_tool_turns_reads_off(home):
    job = _add(home, "trust_reads")
    result = _tool("cron_update", {"job_id": job.id, "message": "new"})
    assert "approval" not in result.lower(), result
    assert _svc(home).get_job(job.id).approval_mode == ""


def test_the_cli_parser_accepts_the_chat_modes_and_approve_for_me_reaches_the_refusal():
    import argparse

    from kiro_crew import cli_parser_agent

    parser = argparse.ArgumentParser(prog="kirocrew")
    cli_parser_agent.register_cron_parser(parser.add_subparsers(dest="command"))
    for mode in ("normal", "reads", "trust_reads", "trust", "auto", "approve_for_me"):
        args = parser.parse_args(
            ["cron", "add", "n", "m", "--every", "600", "--approval-mode", mode]
        )
        assert args.approval_mode == mode
    args = parser.parse_args(["cron", "update", "j1", "--approval-mode", "default"])
    assert args.approval_mode == "default"
    # The stored spelling of Normal resets a job too.
    args = parser.parse_args(["cron", "update", "j1", "--approval-mode", ""])
    assert args.approval_mode == ""


def test_a_policy_that_denies_reads_refuses_a_new_reads_and_withholds_a_stored_one(
    home, monkeypatch
):
    from kiro_crew import approval_mode_policy
    from kiro_crew.cron_service import fields

    job = _add(home, "trust_reads")
    monkeypatch.setattr(
        approval_mode_policy, "session_mode_permitted", lambda m: m != "trust_reads"
    )
    with pytest.raises(ValueError, match="disabled by your organization's policy"):
        _add(home, "reads")
    assert fields.effective_job_approval_mode(job.approval_mode) == ""
    assert fields.reads_job_holds(job) is False
    # Trust is its own verdict: denying Reads leaves it alone.
    assert fields.effective_job_approval_mode("auto") == "auto"


def test_a_malformed_stored_mode_is_no_grant_and_never_raises():
    assert job_modes.is_grant(["auto"]) is False
    assert job_modes.is_grant({"a": 1}) is False


def test_a_tool_update_refuses_approve_for_me_before_the_edit_reset(home):
    job = _add(home, "")
    result = _tool(
        "cron_update", {"job_id": job.id, "message": "new", "approval_mode": "approve_for_me"}
    )
    assert result.startswith("Error:"), result
    assert job_modes.APPROVE_FOR_ME_REFUSED in result, result
    assert _svc(home).get_job(job.id).message == "m"


def test_a_tool_update_refuses_an_explicit_null(home):
    job = _add(home, "")
    result = _tool("cron_update", {"job_id": job.id, "message": "new", "approval_mode": None})
    assert result.startswith("Error:"), result
    assert _svc(home).get_job(job.id).message == "m"


def test_a_refused_mode_writes_no_folder(home, monkeypatch):
    from kiro_crew import mcp_cron

    resolved: list[object] = []

    def _spy(*a, **k):
        resolved.append(a)
        return "", "stop here"

    monkeypatch.setattr(mcp_cron, "_resolve_cron_folder", _spy)
    args = {"name": "a", "message": "m", "every": 120, "folder": "new-folder"}
    result = _tool("cron_add", {**args, "approval_mode": "approve_for_me"})
    assert job_modes.APPROVE_FOR_ME_REFUSED in result, result
    assert resolved == []
    # The same call with an allowed mode does reach the folder step, so the
    # check above watches the step the refusal must come before.
    _tool("cron_add", {**args, "approval_mode": "normal"})
    assert len(resolved) == 1


def test_reads_never_reaches_the_session_policy_or_spawn_env():
    from kiro_crew.cron_service.fields import job_session_approval_policy

    assert job_session_approval_policy("trust_reads") == ""
    assert job_session_approval_policy("") == ""


class _Sessions:
    def __init__(self, stored: str) -> None:
        self.stored = stored
        self.writes: list[str] = []

    def get_approval_policy(self, _key):
        return self.stored

    def set_approval_policy(self, _key, policy):
        self.writes.append(policy)
        self.stored = policy


@pytest.mark.parametrize("mode", ["trust_reads", ""])
@pytest.mark.parametrize("seen", ["auto", ""])
def test_a_retained_session_loses_an_earlier_fires_trust(mode, seen):
    # ``seen`` "" is a stored "auto" the policy masks now: it is cleared all the same.
    from kiro_crew.cron_service.fields import settle_job_session_policy

    sessions = _Sessions(seen)
    settle_job_session_policy(sessions, "cron:j1", mode)
    assert sessions.writes == [""]


def test_a_trust_job_keeps_its_session_policy():
    from kiro_crew.cron_service.fields import settle_job_session_policy

    sessions = _Sessions("auto")
    settle_job_session_policy(sessions, "cron:j1", "auto")
    assert sessions.writes == []


def _turn_kwargs(mode: str) -> dict:
    from test_cron_approval_mode import TestCronApprovalModeGateway

    return TestCronApprovalModeGateway()._run_cron_callback(mode)


def test_a_reads_jobs_turn_hands_the_gate_its_reads():
    from kiro_crew.llm_helpers import ToolApprovalPolicy

    captured = _turn_kwargs("trust_reads")
    assert captured["approval_policy"] == ToolApprovalPolicy.HOOK_BASED
    assert captured["trust_reads"]() is True


def test_a_normal_jobs_turn_has_no_reads():
    # None: a mode saved after the turn started cannot add Reads to it.
    assert _turn_kwargs("")["trust_reads"] is None


def test_a_reads_job_keeps_its_reads_when_a_bot_grant_returns_mid_turn():
    from unittest.mock import patch

    holds = {"now": False}
    with patch(
        "kiro_crew.cron_service.owner_grant.owner_grant_holds",
        lambda job, execution, config: holds["now"],
    ):
        captured = _turn_kwargs("trust_reads")
        holds["now"] = True  # the Bot's Profile is raised to Trust mid-turn
        assert captured["trust_reads"]() is True


def test_a_reads_job_fires_as_reads():
    from kiro_crew.cron_service.owner_grant import fire_approval_mode

    job = SimpleNamespace(approval_mode="trust_reads", owner_member_id="", owner_approval_mode="")
    assert fire_approval_mode(job, None, None) == "trust_reads"


def test_an_unvouched_reads_record_loses_its_grant():
    from kiro_crew.cron_service import auto_vouch

    assert auto_vouch._granted({"approval_mode": "trust_reads"}) is True
    assert auto_vouch._granted({"approval_mode": ""}) is False


# ── the run: Reads reaches the hook gate as a chat's Reads does ──────


def _spied_hooks():
    """The real gate, recording the keywords each call hands it."""
    from kiro_crew.hooks import HookManager

    hooks = HookManager()
    calls: list[dict] = []
    real = hooks.on_tool_call

    def _spy(title, **kwargs):
        calls.append(kwargs)
        return real(title, **kwargs)

    hooks.on_tool_call = _spy  # type: ignore[method-assign]
    return hooks, calls


def _core_read():
    from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, AcpEvent

    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="rq1",
        title="Running: @kirocrew-core/memory_recall",
        mcp_server_name="kirocrew-core",
        tool_name="memory_recall",
        mcp_identity_trusted=True,
        options=[{"id": "approve"}],
    )


def _resolve(trust_reads):
    from unittest.mock import AsyncMock, patch

    from kiro_crew import llm_helpers
    from kiro_crew.llm_helpers import ToolApprovalPolicy

    hooks, calls = _spied_hooks()
    provider = MagicMock()
    provider.approve_tool = AsyncMock(return_value=True)
    provider.reject_tool = AsyncMock(return_value=True)
    approver = AsyncMock(return_value=False)
    with patch("kiro_crew.sel.sel", lambda: MagicMock()):
        asyncio.run(
            llm_helpers._resolve_permission(
                provider,
                _core_read(),
                ToolApprovalPolicy.HOOK_BASED,
                hooks,
                on_tool_approval=approver,
                session_key="cron:j1",
                agent="kirocrew",
                trust_reads=trust_reads,
            )
        )
    return calls, approver


def test_a_reads_job_hands_the_gate_trust_reads_and_asks_nobody():
    calls, approver = _resolve(lambda: True)
    assert calls[0].get("trust_reads") is True
    approver.assert_not_awaited()


def test_a_normal_job_hands_the_gate_nothing_and_the_call_asks():
    calls, approver = _resolve(lambda: False)
    assert "trust_reads" not in calls[0]
    approver.assert_awaited_once()


def test_the_gate_worker_reads_reads_as_it_judges():
    from kiro_crew.llm_helpers_parts.tool_approval import _ReadsAwareGate

    seen: list[dict] = []
    holds = {"now": True}

    class _Hooks:
        def on_tool_call(self, _title, **kw):
            seen.append(kw)

    gate = _ReadsAwareGate(_Hooks(), lambda: holds["now"])
    gate.on_tool_call("t", agent="a")
    holds["now"] = False  # the policy ends Reads while the next request waits
    gate.on_tool_call("t", agent="a")
    assert seen == [{"agent": "a", "trust_reads": True}, {"agent": "a"}]


def test_a_capture_holds_no_reads_by_default():
    from kiro_crew.slack.gateway_runtime.cron_fire import _CronCapture

    assert _CronCapture._field_defaults["reads_at_capture"] is False


def test_a_turn_with_no_reads_predicate_is_judged_as_before():
    calls, _approver = _resolve(None)
    assert "trust_reads" not in calls[0]


# ── the dashboard routes ────────────────────────────────────────────


async def _post(app_claim: str, body: dict, svc):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import cron as h

    @web.middleware
    async def identity(request, handler):
        request["user"] = "local-app"
        request["app"] = app_claim
        return await handler(request)

    app = web.Application(middlewares=[identity])
    app["state"] = SimpleNamespace(
        crons=svc, owner_id="", push_refresh=MagicMock(), has_slot=MagicMock(return_value=False)
    )
    app.router.add_post("/api/crons", h.api_crons_create)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/crons", json=body)
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_the_route_refuses_approve_for_me_with_its_code(tmp_path):
    from kiro_crew.cron import CronService

    svc = CronService(base_dir=tmp_path)
    status, payload = await _post(
        "", {"name": "j", "message": "m", "every": 3600, "approval_mode": "approve_for_me"}, svc
    )
    assert status == 400, payload
    assert payload["code"] == job_modes.APPROVE_FOR_ME_REFUSED
    assert svc.list_jobs(include_disabled=True) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [123, "x" * 40])
async def test_the_route_codes_a_malformed_mode_on_create(tmp_path, value):
    from kiro_crew.cron import CronService

    svc = CronService(base_dir=tmp_path)
    status, payload = await _post(
        "", {"name": "j", "message": "m", "every": 3600, "approval_mode": value}, svc
    )
    assert status == 400, payload
    assert payload["code"] == "invalid_approval_mode"
    assert svc.list_jobs(include_disabled=True) == []


@pytest.mark.asyncio
async def test_the_owner_creates_a_reads_job_from_the_schedule_page(tmp_path):
    from kiro_crew.cron import CronService

    svc = CronService(base_dir=tmp_path)
    status, payload = await _post(
        "", {"name": "j", "message": "m", "every": 3600, "approval_mode": "trust_reads"}, svc
    )
    assert status in (200, 201), payload
    (job,) = svc.list_jobs(include_disabled=True)
    assert job.approval_mode == "trust_reads"


# ── a running job reads its current mode per request ────────────────


def _answers_across_an_edit(agent_sequence: list, mode: str, edited) -> list:
    """Fire a *mode* job and answer one call before and one after an edit mid-run.

    *edited* is the mode the scheduler's record holds once the owner saves the
    change, or None when the job is removed. Returns the two answers: the
    approver's for Trust, the ``trust_reads`` predicate's for Reads.
    """
    import copy
    from unittest.mock import AsyncMock

    from test_cron_sequence_delivery import _Gateway, _job

    job = _job(agent_sequence, approval_mode=mode)
    store = {job.id: job}
    answers: list = []

    async def _answer(kwargs: dict) -> bool:
        if mode == job_modes.READS:
            return bool(kwargs["trust_reads"]())
        return bool(await kwargs["on_tool_approval"](MagicMock()))

    async def _turn(_client, _message, **kwargs):
        if not answers:
            gateway.gw.cron_svc.get_job = store.get
            answers.append(await _answer(kwargs))
            if edited is None:
                del store[job.id]
            else:
                saved = copy.copy(job)
                saved.approval_mode = edited
                store[job.id] = saved
            answers.append(await _answer(kwargs))
        return "reply"

    gateway = _Gateway(_turn)  # type: ignore[arg-type]
    # The prompt nobody answers: a call that reaches it is declined.
    gateway.gw._interactive_approval = MagicMock(return_value=AsyncMock(return_value=False))
    gateway.fire(job)
    return answers


@pytest.mark.parametrize("agent_sequence", [[], ["alpha", "beta"]], ids=["single", "multi"])
@pytest.mark.parametrize("mode", [job_modes.TRUST, job_modes.READS])
@pytest.mark.parametrize("edited", [job_modes.NORMAL, None], ids=["normal", "removed"])
def test_a_running_job_switched_off_its_mode_asks_at_its_next_call(agent_sequence, mode, edited):
    assert _answers_across_an_edit(agent_sequence, mode, edited) == [True, False]


@pytest.mark.parametrize("agent_sequence", [[], ["alpha", "beta"]], ids=["single", "multi"])
def test_a_running_reads_job_switched_to_trust_gains_nothing(agent_sequence):
    # The turn was taken under Reads: a save to Trust reaches the next fire only.
    answers = _answers_across_an_edit(agent_sequence, job_modes.READS, job_modes.TRUST)
    assert answers == [True, False]


@pytest.mark.parametrize(
    "started, edited, after",
    [
        (job_modes.TRUST, job_modes.NORMAL, False),
        (job_modes.NORMAL, job_modes.TRUST, False),
        (job_modes.TRUST, job_modes.TRUST, True),
        (job_modes.NORMAL, job_modes.NORMAL, True),
    ],
    ids=["own-to-normal", "bot-to-own", "own-unchanged", "bot-unchanged"],
)
def test_a_running_fire_keeps_to_the_trust_it_started_on(started, edited, after):
    """The Bot's grant never takes over from the job's own Trust, nor the reverse."""
    from unittest.mock import patch

    # The Bot's grant holds while the job is on Normal, and is gone once it is on Trust.
    with patch(
        "kiro_crew.cron_service.owner_grant.owner_grant_holds",
        lambda job, execution, config: job.approval_mode == job_modes.NORMAL,
    ):
        assert _answers_across_an_edit([], started, edited) == [True, after]


def test_a_retry_keeps_to_the_trust_its_fire_started_on():
    """Set to Normal during the backoff, the fire does not go on under the Bot's grant."""
    from unittest.mock import patch

    from test_cron_sequence_delivery import _Gateway, _job

    from kiro_crew.acp.client import AcpError
    from kiro_crew.llm_helpers import ToolApprovalPolicy

    job = _job([], approval_mode=job_modes.TRUST)
    policies: list = []

    async def _turn(_client, _message, **kwargs):
        policies.append(kwargs["approval_policy"])
        return "reply"

    gateway = _Gateway(_turn)  # type: ignore[arg-type]
    acquire = gateway.gw.sessions.get_or_create.side_effect
    refused = AcpError("backend throttled the request")
    refused.transient = True
    outcomes = [refused]

    async def _acquire(key, **kwargs):
        if outcomes:
            raise outcomes.pop()
        return await acquire(key, **kwargs)

    def _edited_in_the_backoff(_attempt):
        job.approval_mode = job_modes.NORMAL
        return 0.0

    gateway.gw.sessions.get_or_create.side_effect = _acquire
    with (
        patch("kiro_crew.cron_service.owner_grant.owner_grant_holds", lambda *_a: True),
        patch("kiro_crew.slack.gateway.transient_retry_delay", _edited_in_the_backoff),
    ):
        gateway.fire(job)
    assert policies == [ToolApprovalPolicy.HOOK_BASED]
    assert job._cron_retry_started_own is None


# ── a grant that ends mid-turn leaves the job's own mode ─────────────


def _permission(request_id: str, *, title: str, **identity):
    from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, AcpEvent

    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=request_id,
        title=title,
        options=[{"id": "approve"}],
        **identity,
    )


def _memory_call(request_id: str, tool: str):
    return _permission(
        request_id,
        title=f"Running: @kirocrew-core/{tool}",
        mcp_server_name="kirocrew-core",
        tool_name=tool,
        mcp_identity_trusted=True,
    )


@pytest.mark.parametrize(
    "grant, agent_sequence",
    # A Bot's Trust never covers a sequence step.
    [("bot", []), ("own", []), ("own", ["alpha", "beta"])],
    ids=["bot", "trust-single", "trust-multi"],
)
def test_a_grant_ending_mid_turn_leaves_reads_unasked(grant, agent_sequence):
    """The calls after the grant ends are judged as the job's own: the hook gate."""
    from unittest.mock import AsyncMock, patch

    from test_cron_sequence_delivery import _Gateway, _job

    from kiro_crew import llm_helpers
    from kiro_crew.hooks import HookManager

    job = _job(agent_sequence, approval_mode=job_modes.TRUST if grant == "own" else "")
    holds = {"now": True}
    asked: list[str] = []
    answers: list[tuple[bool, list[str]]] = []

    async def _prompt(event):
        asked.append(event.request_id)
        return False

    async def _turn(_client, _message, **kwargs):
        if answers:
            return "reply"
        gateway.gw.cron_svc.get_job = {job.id: job}.get
        gateway.gw.cron_svc.get_job_async = AsyncMock(return_value=job)
        provider = MagicMock()
        provider.approve_tool = AsyncMock(return_value=True)
        provider.reject_tool = AsyncMock(return_value=True)
        calls = [
            _memory_call("granted-write", "memory_store"),
            _permission("read", title="Reading file: notes.md", tool_kind="read"),
            _memory_call("write", "memory_store"),
        ]
        for index, call in enumerate(calls):
            holds["now"] = index == 0
            if grant == "own" and index == 1:
                job.approval_mode = job_modes.NORMAL
            asked.clear()
            approved = await llm_helpers._resolve_permission(
                provider,
                call,
                kwargs["approval_policy"],
                HookManager(),
                on_tool_approval=kwargs["on_tool_approval"],
                session_key=kwargs["session_key"],
                agent="kirocrew",
                **({"auto_holds": kwargs["auto_holds"]} if "auto_holds" in kwargs else {}),
            )
            answers.append((approved, list(asked)))
        return "reply"

    gateway = _Gateway(_turn)  # type: ignore[arg-type]
    gateway.gw._interactive_approval = MagicMock(return_value=_prompt)
    with (
        patch(
            "kiro_crew.cron_service.owner_grant.owner_grant_holds",
            lambda job, execution, config: holds["now"],
        ),
        patch("kiro_crew.sel.sel", lambda: MagicMock()),
    ):
        gateway.fire(job)

    assert answers == [(True, []), (True, []), (False, ["write"])]


# ── an edit another process made ─────────────────────────────────────


@pytest.mark.parametrize("agent_sequence", [[], ["alpha", "beta"]], ids=["single", "multi"])
@pytest.mark.parametrize("mode", [job_modes.TRUST, job_modes.READS])
@pytest.mark.parametrize("store", ["edited", "unreadable"])
def test_a_running_job_reads_an_edit_another_process_made_at_its_next_call(
    tmp_path, agent_sequence, mode, store
):
    """The CLI writes the store itself; the scheduler's own record still has the grant."""
    from unittest.mock import AsyncMock, patch

    from test_cron_sequence_delivery import _Gateway, _job

    from kiro_crew import llm_helpers
    from kiro_crew.cron import CronService
    from kiro_crew.hooks import HookManager

    scheduler = CronService(base_dir=tmp_path)
    stored = scheduler.add_job(name="j", message="m", every_secs=3600, approval_mode=mode)
    job = _job(agent_sequence, approval_mode=mode)
    job.id = stored.id
    asked: list[str] = []
    answers: list[bool] = []

    async def _prompt(event):
        asked.append(event.request_id)
        return False

    async def _call(kwargs, request_id):
        provider = MagicMock()
        provider.approve_tool = AsyncMock(return_value=True)
        provider.reject_tool = AsyncMock(return_value=True)
        # A read only the job's grant answers.
        event = _memory_call(request_id, "memory_recall")
        answers.append(
            await llm_helpers._resolve_permission(
                provider,
                event,
                kwargs["approval_policy"],
                HookManager(),
                on_tool_approval=kwargs["on_tool_approval"],
                session_key=kwargs["session_key"],
                agent="kirocrew",
                trust_reads=kwargs["trust_reads"],
                auto_holds=kwargs["auto_holds"],
            )
        )

    async def _turn(_client, _message, **kwargs):
        if answers:
            return "reply"
        gateway.gw.cron_svc.get_job = scheduler.get_job
        gateway.gw.cron_svc.get_job_async = scheduler.get_job_async
        await _call(kwargs, "before")
        if store == "edited":
            other = CronService(base_dir=tmp_path)
            await asyncio.to_thread(other.update_job, stored.id, approval_mode="")
        else:
            gateway.gw.cron_svc.get_job_async = AsyncMock(side_effect=OSError("unreadable"))
        assert scheduler.get_job(stored.id).approval_mode == mode
        await _call(kwargs, "after")
        return "reply"

    gateway = _Gateway(_turn)  # type: ignore[arg-type]
    gateway.gw._interactive_approval = MagicMock(return_value=_prompt)
    with patch("kiro_crew.sel.sel", lambda: MagicMock()):
        gateway.fire(job)

    assert (answers, asked) == ([True, False], ["after"])

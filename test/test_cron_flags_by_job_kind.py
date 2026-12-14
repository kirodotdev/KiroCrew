"""What each per-job cron flag does for each kind of job, as the cron docs promise.

One test per cell the docs cover (``src/kiro_crew/docs/cron-and-scheduling.md`` and
the ``cron_add`` tool schema) for six flags against five kinds of job:

| flag | single agent | multi-agent | script | command | goal check-in |
|---|---|---|---|---|---|
| ``persistent_session`` | key and last result | key per agent | no session | no session | RFC |
| ``minimal_context`` | every turn | every step | no turn | no turn | RFC |
| ``hide_in_chat`` | tab or none | see below | never a tab | never a tab | RFC |
| ``new_chat_per_run`` | own tab per run | refused | refused | refused | RFC |
| ``model`` | every session | every step | no session | no session | RFC |
| ``timeout_secs`` | one run | one run | one run | one run | RFC |

A goal check-in (Daily Goal Reminder, Weekly report, Monthly review, Heartbeat) is
not an ordinary cron turn: it runs as one hidden turn in the Bot's own thread (RFC
"Crewmate heartbeat" 3.2), so none of the six flags is read for it. A multi-agent
job's ``hide_in_chat`` cell is pinned in ``test_cron_sequence_delivery.py``, which
runs each delivery case for one agent and for two.

The callback is the real one ``_init_cron`` builds. Only the turn itself (the
session claim, the context build, the stream) and the script and command
subprocesses are stood in, and the dashboard's slot table is a real dict, so a tab
a run opens is the tab the real delivery code opens.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any, AsyncIterator, Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cron_gate_pool_stub import inline_cron_gate_pool
from cron_gateway_integration_helpers import (
    _make_command_job,
    _make_gw_for_llm,
    _make_llm_job,
    _make_script_job,
)
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _owner,
    _owner_ok,
    _quiet_sel,
    _reminder_state,
    _schedules,
    _seed,
    _slug,
    _thread,
)

from kiro_crew import cron as cron_seams
from kiro_crew import execution_context
from kiro_crew import members as members_mod
from kiro_crew.cron import CronJob, CronSchedule, CronService
from kiro_crew.cron_service.identity import is_stateless_cron_run_key
from kiro_crew.dashboard import goal_reminder, mate_welcome
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import finished

_RESULT = "the run's result"


def _dashboard() -> MagicMock:
    """A dashboard state whose slot table is a real dict (see test_cron_new_chat_per_run)."""
    state = MagicMock()
    slots: dict[str, MagicMock] = {}
    state._slots = slots
    state._background_tasks = set()

    def get_or_create_slot(name=None, agent="", origin=""):
        if name not in slots:
            slot = MagicMock()
            slot.key = name
            slot.linked_session_key = ""
            slot.messages = []
            slot.folder_id = ""

            def append(role, content, cls, broadcast=True, meta=None, mint_mid=True):
                message = {"role": role, "content": content, "cls": cls, "meta": {"mid": "m"}}
                slot.messages.append(message)
                return message

            slot.append = append
            slots[name] = slot
        return slots[name]

    state.get_or_create_slot = get_or_create_slot
    state.get_slot = lambda name: slots.get(name)
    state.has_slot = lambda name: name in slots
    state.conversation_log = MagicMock()
    state.conversation_log.read_messages.return_value = []
    state.notify = MagicMock()
    return state


class _Gateway:
    """One gateway whose cron callback is real; the turn and subprocesses are stand-ins."""

    def __init__(self) -> None:
        self.acquired: list[tuple[str, dict[str, Any]]] = []
        self.builds: list[dict[str, Any]] = []
        self.crew_logs: list[str] = []
        self.state = _dashboard()
        gw = _make_gw_for_llm()
        gw._no_crons = True
        gw.dashboard_state = self.state
        gw.subagent_mgr = MagicMock()
        gw.sessions.get_or_create = AsyncMock(side_effect=self._acquire)
        gw.sessions.release = MagicMock()
        gw.sessions.reset = AsyncMock(return_value=True)
        gw.sessions.is_busy = MagicMock(return_value=False)
        gw._deliver_cron_to_channel = AsyncMock(return_value=False)
        self.gw = gw

    async def _acquire(self, key: str, **kwargs: Any) -> tuple[Any, bool, bool]:
        self.acquired.append((key, kwargs))
        client = MagicMock()
        client.cwd = ""
        return client, True, False

    async def _build(self, _build_message: Any, *args: Any, **kwargs: Any) -> tuple[str, None]:
        self.builds.append({"session_key": args[2], **kwargs})
        return "full prompt", None

    def keys(self) -> list[str]:
        return [key for key, _kwargs in self.acquired]

    @contextlib.asynccontextmanager
    async def callback(self) -> AsyncIterator[Any]:
        captured: dict[str, Any] = {}

        def _create(on_job: Any = None, **_kwargs: Any) -> MagicMock:
            captured["on_job"] = on_job
            svc = MagicMock()
            svc.start = AsyncMock()
            svc.remove_job_async = AsyncMock(return_value=True)
            svc.run_trigger = MagicMock(return_value="scheduled")
            return svc

        gateway = "kiro_crew.slack.gateway"
        with (
            patch(f"{gateway}.CronService") as cron_cls,
            patch(f"{gateway}.sel"),
            patch(f"{gateway}.vet_job_at_fire_time", return_value=None),
            inline_cron_gate_pool(),
            patch(f"{gateway}.run_in_embed_pool", AsyncMock(side_effect=self._build)),
            patch(f"{gateway}.stream_and_collect", AsyncMock(return_value=_RESULT)),
            patch(f"{gateway}.publish_turn_identity", AsyncMock()),
            patch(f"{gateway}.persist_token_record_async", AsyncMock()),
            patch(f"{gateway}.consume_reinjection", MagicMock(return_value=False)),
            patch(f"{gateway}.rearm_reinjection", MagicMock()),
            patch(f"{gateway}.rollback_skill_bodies", MagicMock()),
            patch(f"{gateway}._subagent_work_pending", AsyncMock(return_value=False)),
            patch(
                f"{gateway}.open_turn_crew_log",
                MagicMock(side_effect=lambda _c, **kw: self.crew_logs.append(kw["session_key"])),
            ),
            patch(
                f"{gateway}.run_script_sandboxed",
                return_value={"status": "report", "message": _RESULT},
            ),
            patch(
                f"{gateway}.run_command_sandboxed",
                return_value={"exit_code": 0, "stdout": _RESULT, "stderr": ""},
            ),
            patch(f"{gateway}.live.snapshot", return_value=None),
            patch.object(execution_context, "bind_session_execution", MagicMock()),
            patch("kiro_crew.cron_service.agent_presence.cron_agent_missing", return_value=False),
        ):
            cron_cls.create = AsyncMock(side_effect=_create)
            await self.gw._init_cron()
            yield captured["on_job"]

    async def fire(self, job: CronJob, times: int = 1) -> Any:
        async with self.callback() as on_job:
            for _ in range(times):
                result = await on_job(job)
        return result


#: A job id of the shape ``uuid4().hex[:8]``, as every stored job has.
_JOB_ID = "0939f281"


def _agent_job(**overrides: Any) -> CronJob:
    return _make_llm_job(id=_JOB_ID, **overrides)


def _sequence_job(**overrides: Any) -> CronJob:
    return _agent_job(agent_sequence=["alpha", "beta"], **overrides)


def _ran(job: CronJob, times: int = 1) -> _Gateway:
    gateway = _Gateway()
    asyncio.run(gateway.fire(job, times))
    return gateway


def _carried(gateway: _Gateway) -> list[str]:
    """Which earlier result each context build carried: the job's first, the last run's, or none."""
    carried = []
    for build in gateway.builds:
        prefix = build["request_prefix_context"] or ""
        if "the first result" in prefix:
            carried.append("first")
        elif _RESULT in prefix:
            carried.append("run")
        else:
            carried.append("")
    return carried


# ── persistent_session ───────────────────────────────────────────────────────


def test_a_persistent_single_agent_job_keeps_one_session_and_carries_its_last_result() -> None:
    gateway = _ran(_agent_job(last_result="the first result"), times=2)

    assert gateway.keys() == [f"cron:{_JOB_ID}"] * 2
    assert _carried(gateway) == ["first", "run"]


def test_a_stateless_single_agent_job_starts_every_run_on_a_fresh_session() -> None:
    gateway = _ran(_agent_job(persistent_session=False, last_result="the first result"), times=2)

    first, second = gateway.keys()
    assert first != second
    assert is_stateless_cron_run_key(first) and is_stateless_cron_run_key(second)
    assert _carried(gateway) == ["", ""]


def test_a_persistent_multi_agent_job_keeps_one_session_per_agent() -> None:
    gateway = _ran(_sequence_job(last_result="the first result"), times=2)

    assert gateway.keys() == [f"cron:{_JOB_ID}:alpha", f"cron:{_JOB_ID}:beta"] * 2
    assert _carried(gateway) == ["first", "first", "run", "run"]
    assert gateway.crew_logs == gateway.keys()


def test_a_stateless_multi_agent_job_starts_every_agent_fresh_on_every_run() -> None:
    gateway = _ran(_sequence_job(persistent_session=False, last_result="the first result"), times=2)

    keys = gateway.keys()
    assert len(set(keys)) == 4
    assert all(is_stateless_cron_run_key(key) for key in keys)
    assert _carried(gateway) == [""] * 4
    # Each step's transcript goes to the residue prune, as a stateless run's does,
    # and opens no crew log.
    assert {ConversationLog().get_metadata(key).get("cron_run") for key in keys} == {"ephemeral"}
    assert gateway.crew_logs == []


def test_an_agent_named_twice_shares_its_session_within_one_stateless_run() -> None:
    job = _agent_job(agent_sequence=["alpha", "beta", "alpha"], persistent_session=False)

    first, second, third = _ran(job).keys()

    assert first == third != second


# ── minimal_context ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("make_job", [_agent_job, _sequence_job], ids=["single", "multi"])
def test_minimal_context_reaches_every_turn_and_caps_the_last_result(make_job: Any) -> None:
    gateway = _ran(make_job(minimal_context=True, last_result="x" * 2100))

    assert gateway.builds and all(b["minimal_context"] is True for b in gateway.builds)
    for build in gateway.builds:
        assert "[truncated]…" + "x" * 2000 in build["request_prefix_context"]
        assert "x" * 2001 not in build["request_prefix_context"]


# ── hide_in_chat ─────────────────────────────────────────────────────────────


def test_a_shown_single_agent_job_writes_its_result_into_its_tab() -> None:
    gateway = _ran(_agent_job())

    (tab,) = gateway.state._slots.values()
    assert (tab.key, tab.linked_session_key) == (f"cron-{_JOB_ID}", f"cron:{_JOB_ID}")
    assert _RESULT in tab.messages[-1]["content"]
    assert gateway.state.notify.call_args.kwargs["meta"]["slot"] == f"cron-{_JOB_ID}"


def test_a_hidden_single_agent_job_opens_no_tab_and_still_rings_the_bell() -> None:
    gateway = _ran(_agent_job(hide_in_chat=True))

    assert gateway.state._slots == {}
    assert _RESULT in gateway.state.notify.call_args.args[2]
    assert "slot" not in gateway.state.notify.call_args.kwargs["meta"]


@pytest.mark.parametrize(
    "make_job", [_make_script_job, _make_command_job], ids=["script", "command"]
)
def test_a_script_or_command_job_never_opens_a_tab(make_job: Any) -> None:
    gateway = _ran(make_job(hide_in_chat=False))

    assert gateway.state._slots == {}
    assert gateway.acquired == []


# ── new_chat_per_run ─────────────────────────────────────────────────────────


def test_new_chat_per_run_gives_each_single_agent_run_its_own_tab() -> None:
    job = _agent_job(
        persistent_session=False,
        new_chat_per_run=True,
        schedule=CronSchedule(kind="every", every_secs=86400),
    )

    gateway = _ran(job)

    (run_key,) = gateway.keys()
    (tab,) = gateway.state._slots.values()
    assert tab.linked_session_key == run_key
    assert _RESULT in tab.messages[-1]["content"]


@pytest.mark.parametrize(
    "kind",
    [{"agent_sequence": ["alpha", "beta"]}, {"script": "/x/run.py:run"}, {"command": "true"}],
    ids=["multi", "script", "command"],
)
def test_new_chat_per_run_is_refused_for_a_job_with_no_chat_tab(
    tmp_path: Path, kind: dict[str, Any]
) -> None:
    svc = CronService(base_dir=tmp_path)
    with pytest.raises(ValueError, match="single-agent"):
        svc.add_job(
            name="n",
            message="m",
            every_secs=86400,
            persistent_session=False,
            new_chat_per_run=True,
            **kind,
        )
    job = svc.add_job(name="n", message="m", every_secs=86400, **kind)
    with pytest.raises(ValueError, match="single-agent"):
        svc.update_job(job.id, persistent_session=False, new_chat_per_run=True)
    assert svc.get_job(job.id).new_chat_per_run is False


# ── model ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("make_job", [_agent_job, _sequence_job], ids=["single", "multi"])
def test_the_model_reaches_every_session_of_an_agent_job(make_job: Any) -> None:
    gateway = _ran(make_job(model="opus"))

    assert gateway.acquired
    assert {kwargs["model"] for _key, kwargs in gateway.acquired} == {"opus"}


# ── timeout_secs ─────────────────────────────────────────────────────────────


@contextlib.contextmanager
def _one_second_allowances() -> Iterator[None]:
    """Each allowance a deadline adds, capped at one second so a run ends quickly.

    The real allowance still decides whether a kind of job gets one at all.
    """
    with contextlib.ExitStack() as stack:
        for name in ("_pool_queue_allowance", "_gate_budget_allowance", "_vet_allowance"):
            real = getattr(cron_seams, name)
            stack.enter_context(patch.object(cron_seams, name, lambda job, f=real: min(f(job), 1)))
        yield


@pytest.mark.parametrize(
    ("make_job", "deadline"),
    [(_agent_job, 1), (_sequence_job, 1), (_make_script_job, 4), (_make_command_job, 4)],
    ids=["single", "multi", "script", "command"],
)
def test_timeout_secs_bounds_one_run_of_every_kind(
    tmp_path: Path, make_job: Any, deadline: int
) -> None:
    """A script or command run also gets its queue, gate and vet time on top."""
    svc = CronService(base_dir=tmp_path)
    job = make_job(timeout_secs=1)  # flake-ok: the deadline is the value under test

    async def never_finishes(_job: CronJob) -> None:
        await asyncio.Event().wait()

    svc._on_job = never_finishes
    with _one_second_allowances():
        asyncio.run(finished(svc._execute_with_timeout(job), "the job's own deadline"))

    assert (job.last_status, job.last_error) == ("error", f"Timed out after {deadline}s")


# ── a goal check-in follows the RFC ──────────────────────────────────────────


def test_a_goal_check_in_runs_in_the_bots_thread_whatever_its_flags_say(
    tmp_path: Path, _floor_monkeypatch
) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    base = f"/api/members/{slug}/goals"
    _owner(state, "PUT", base + "/long-term", {"member": ORDINARY, "long_term": "Ship"})
    status, body = _owner(
        state, "PUT", base + "/schedules", {"member": ORDINARY, "heartbeat": True}
    )
    assert status == 200, body
    (job,) = _schedules(state, slug, "heartbeat")
    # The job the Goals tab stores asks for a fresh, minimal, hidden session.
    assert (job.persistent_session, job.minimal_context, job.hide_in_chat) == (False, True, True)
    slot = _thread(state, ORDINARY, user_sent=False)
    slot.task = None
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: False)
    gateway = _Gateway()
    state.push_refresh = lambda *_a, **_k: None  # type: ignore[attr-defined]
    gateway.gw.dashboard_state = state

    assert asyncio.run(gateway.fire(job)) == "started"

    # One hidden turn in the Bot's own DM thread, the kept session every user turn
    # there runs in, and no cron session or cron context at all.
    ((args, kwargs),) = sent
    assert args[1] is slot and slot.key == members_mod.DM_SLOT_KEY_PREFIX + slug
    assert args[2].startswith("[Heartbeat]")
    # A goal check-in is runtime-authored, so its routine finish plays no chime. Its
    # minimal_context is the one flag the wake reads: a resume of a thread nothing
    # compacted since is built like a warm turn (no session-start block).
    assert kwargs == {
        "human_seen": False,
        "mirror_reply_only": True,
        "sound_automation": True,
        "resume_anchors": False,
    }
    assert gateway.acquired == [] and gateway.builds == []

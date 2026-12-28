"""Every global consolidation job starts on an empty conversation of the same runtime.

All global jobs share the ``_consolidate`` session, whose semaphore queues them.
``background_turn(fresh_conversation=True)`` ends each job's conversation before
the permit is released: ``new_conversation()`` opens a fresh one on the running
process and the old session's teardown deletes its backend record. Without that,
one ~80 KB job after another stacks in a single conversation until a small-window
model refuses it or a large-window one draws HTTP 429.

The first tests run the REAL path: a real ``SessionManager`` and provider factory
spawning the packaged fake ACP backend as a real child process, with its native
store emulation on (``fake_acp_backend.NATIVE_STORE_ENV``). That records the
request each turn would send -- the whole conversation, as a model sees it -- with
the id of the process that served it, and deletes a record only on KAS's
``_kiro/session/delete``. The rest pin the seams one at a time.
"""

from __future__ import annotations

import contextlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from kiro_crew import history_consolidation
from kiro_crew import history_consolidation_pass as consolidation_pass
from kiro_crew import history_consolidation_skills as skills
from kiro_crew.llm_helpers import background_turn, stream_and_collect
from kiro_crew.session import CONSOLIDATE_KEY
from kiro_crew.testing import fake_acp_backend
from kiro_crew.testing.fake_kas_engine import fake_kas_engine_env
from kiro_crew.testing.wait import finished

#: These tests start background helper turns, which are skipped while the host's
#: memory posture is critical (see ``ample_host_free_memory``).
pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

_USAGE_TARGET = "kiro_crew.dashboard.handlers.usage.persist_token_record_async"


# ── real child process ──


def _real_manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[object, Path]:
    from kiro_crew import agent as agent_mod
    from kiro_crew.acp import session_handle
    from kiro_crew.agent_materialization.service_agents import _install_lite_agent_fallback
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.config.loader import build_provider_factory
    from kiro_crew.session import SessionManager

    # The fake backend reports no MCP server, so each start would wait out the full
    # no-report drain; the conversation handling under test runs after it either way.
    # Through the facade: the ceiling is bound in more than one owner.
    monkeypatch.setattr(
        session_handle, "_MCP_DRAIN_NO_REPORT_CEILING", 0.05  # flake-ok: unreported by design
    )
    store = tmp_path / "native-store"
    store.mkdir()
    # Every KAS spawn runs Kiro Crew's own engine: here the packaged fake ACP
    # backend behind the engine's install record (``testing.fake_kas_engine``).
    for name, value in fake_kas_engine_env(tmp_path / "kas-engine").items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(fake_acp_backend.NATIVE_STORE_ENV, str(store))
    agent_mod.kiro_agents_dir_path().mkdir(parents=True, exist_ok=True)
    _install_lite_agent_fallback()
    cfg = KiroCrewConfig.load()
    # The fake backend is the only child these tests spawn, and CI hosts have no
    # OS sandbox backend (no user namespaces on Linux, none on Windows), so this
    # test's own config runs it unsandboxed. The product default is untouched.
    cfg.agent.sandbox = "off"
    return SessionManager(cfg, provider_factory=build_provider_factory(cfg)), store


def _requests(store: Path) -> list[dict]:
    log = store / fake_acp_backend.NATIVE_REQUEST_LOG
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _records(store: Path) -> list[str]:
    return sorted(p.name for p in store.iterdir() if p.name.startswith("sess_"))


def _consolidator(sessions: object) -> SimpleNamespace:
    return SimpleNamespace(_sessions=sessions, _logger=logging.getLogger("test.consolidation"))


async def _run_jobs(sessions: object, store: Path, jobs: list[str]) -> list[list[str]]:
    """Run *jobs* through ``_call_llm``; the live records after each job."""
    seen = []
    for prompt in jobs:
        # The fake answers in prose, so the reply is unusable; the request it
        # sent is what these tests are about.
        with contextlib.suppress(history_consolidation._ConsolidationReplyUnusable):
            await consolidation_pass._call_llm(_consolidator(sessions), prompt)
        seen.append(_records(store))
    return seen


@pytest.mark.asyncio
async def test_back_to_back_jobs_each_send_only_their_own_prompt_on_one_runtime(
    tmp_path, monkeypatch, caplog
):
    sessions, store = _real_manager(tmp_path, monkeypatch)
    jobs = ["JOB-ONE transcript about apples", "JOB-TWO transcript about pears"]
    try:
        with caplog.at_level(logging.INFO, logger="kiro_crew.llm_helpers"):
            records_after = await _run_jobs(sessions, store, jobs)
    finally:
        await sessions.close_all()

    first, second = _requests(store)
    assert [first["turn"], second["turn"]] == [1, 1]
    assert first["sid"] != second["sid"]
    assert jobs[0] in first["request"]
    assert jobs[0] not in second["request"]
    # One process served both jobs: the context was cleared, the runtime kept.
    assert first["process"] == second["process"]
    # Each job's record is gone once the job ends; only the empty conversation
    # the next job will use is left.
    assert first["sid"] not in records_after[0]
    assert len(records_after[0]) == 1
    assert second["sid"] not in records_after[1]
    assert first["sid"] not in records_after[1]
    paths = [r.getMessage() for r in caplog.records if "fresh conversation" in r.getMessage()]
    assert len(paths) == 2 and all("same runtime" in m for m in paths)


@pytest.mark.asyncio
async def test_a_failed_new_conversation_falls_back_to_a_fresh_runtime(
    tmp_path, monkeypatch, caplog
):
    from kiro_crew.providers.acp import AcpProvider

    monkeypatch.setattr(
        AcpProvider, "new_conversation", AsyncMock(side_effect=RuntimeError("no warm reset"))
    )
    sessions, store = _real_manager(tmp_path, monkeypatch)
    jobs = ["FALLBACK-ONE apples", "FALLBACK-TWO pears"]
    try:
        with caplog.at_level(logging.INFO, logger="kiro_crew.llm_helpers"):
            await _run_jobs(sessions, store, jobs)
    finally:
        await sessions.close_all()

    first, second = _requests(store)
    assert second["turn"] == 1
    assert jobs[0] not in second["request"]
    assert first["process"] != second["process"]
    assert any("reset to a new runtime" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_the_shared_key_without_a_fresh_conversation_stacks_jobs(tmp_path, monkeypatch):
    """The harness can see stacking: the same key with no fresh conversation keeps
    one conversation, so the second request carries the first job's text and its
    record survives. If this stops growing, the tests above prove nothing."""
    sessions, store = _real_manager(tmp_path, monkeypatch)
    jobs = ["STACK-ONE apples", "STACK-TWO pears"]
    try:
        for prompt in jobs:
            async with background_turn(
                sessions, task="consolidation", agent="kirocrew-lite", session_key=CONSOLIDATE_KEY
            ) as client:
                await stream_and_collect(client, prompt)
    finally:
        await sessions.close_all()

    first, second = _requests(store)
    assert [first["turn"], second["turn"]] == [1, 2]
    assert first["sid"] == second["sid"]
    assert jobs[0] in second["request"]
    assert _records(store) == [first["sid"]]


# ── skill judges on _bg ──


async def _judges_then_a_title(sessions: object) -> None:
    c = _consolidator(sessions)
    await skills._dedupe_judge(c, "DEDUPE apples")
    await skills._merge_skill_update(c, "MERGE-BODY pears", "d", "t", "steps")
    async with background_turn(sessions, task="chat_title") as client:
        await stream_and_collect(client, "TITLE prompt")


@pytest.mark.asyncio
async def test_skill_judges_each_send_only_their_own_prompt_on_bg(tmp_path, monkeypatch):
    sessions, store = _real_manager(tmp_path, monkeypatch)
    try:
        await _judges_then_a_title(sessions)
    finally:
        await sessions.close_all()

    dedupe, merge, title = _requests(store)
    assert [r["turn"] for r in (dedupe, merge, title)] == [1, 1, 1]
    assert "DEDUPE" not in merge["request"]
    assert "DEDUPE" not in title["request"] and "MERGE-BODY" not in title["request"]
    assert dedupe["process"] == merge["process"] == title["process"]


@pytest.mark.asyncio
async def test_the_reset_fallback_on_bg_does_not_resume_the_judges_history(tmp_path, monkeypatch):
    """``_bg`` is a persistent key, unlike ``_consolidate``: its reset must not reload the old one."""
    from kiro_crew.providers.acp import AcpProvider

    monkeypatch.setattr(
        AcpProvider, "new_conversation", AsyncMock(side_effect=RuntimeError("no warm reset"))
    )
    sessions, store = _real_manager(tmp_path, monkeypatch)
    try:
        await _judges_then_a_title(sessions)
    finally:
        await sessions.close_all()

    dedupe, merge, title = _requests(store)
    assert [merge["turn"], title["turn"]] == [1, 1]
    assert "DEDUPE" not in title["request"] and "MERGE-BODY" not in title["request"]
    assert dedupe["process"] != merge["process"]


@pytest.mark.asyncio
async def test_turns_that_share_the_bg_conversation_resend_only_a_few_earlier_ones(
    tmp_path, monkeypatch
):
    """A turn that asks for no fresh conversation joins ``_bg``'s, which starts anew at times."""
    sessions, store = _real_manager(tmp_path, monkeypatch)
    try:
        for number in range(6):
            async with background_turn(sessions, task="lesson") as client:
                await stream_and_collect(client, f"LESSON-{number} apples")
            starting = sessions._background_runtime.state.new_conversation
            if starting is not None:
                await finished(starting, "the start of the new conversation")
    finally:
        await sessions.close_all()

    requests = _requests(store)
    assert [r["turn"] for r in requests] == [1, 2, 3, 4, 1, 2]
    assert "LESSON-0" in requests[3]["request"]
    assert "LESSON-3" not in requests[4]["request"]
    assert len({r["process"] for r in requests}) == 1


# ── background_turn seams ──


class _Client:
    def __init__(self, calls: list, *, fail: bool = False) -> None:
        self.last_prompt_stats = None
        self.session_id = "sess-old"
        self._calls = calls
        self._fail = fail

    async def new_conversation(self) -> None:
        self._calls.append("new_conversation")
        if self._fail:
            raise RuntimeError("refused")

    async def cleanup_session(self, session_id: str) -> None:
        self._calls.append(("cleanup", session_id))


class _Sessions:
    def __init__(self, client: object | None = None, *, fail_reset: bool = False) -> None:
        self.calls: list = []
        self.client = client if client is not None else _Client(self.calls)
        self._fail_reset = fail_reset

    async def get_or_create(self, key: str, **_kw: object):
        self.calls.append(("acquire", key))
        return self.client, False, False

    async def end_children_for(self, key: str) -> None:
        self.calls.append(("end_children", key))

    async def reset(self, key: str, **kw: object) -> bool:
        self.calls.append(("reset", key, kw.get("ends_conversation")))
        if self._fail_reset:
            raise RuntimeError("reset failed")
        # The replacement runtime reports its own conversation from here on.
        self.client.session_id = "sess-new"
        return True

    def release(self, key: str) -> None:
        self.calls.append(("release", key))

    async def recycle_background(self, session_key=None, **_kw: object) -> None:
        self.calls.append(("recycle", session_key or "_bg"))


async def _one_turn(sessions: _Sessions, *, fresh: bool = True, failing: bool = False) -> None:
    with patch(_USAGE_TARGET):
        with contextlib.suppress(RuntimeError):
            async with background_turn(
                sessions,
                task="consolidation",
                session_key=CONSOLIDATE_KEY,
                fresh_conversation=fresh,
            ):
                if failing:
                    raise RuntimeError("turn failed")


@pytest.mark.asyncio
async def test_the_fresh_conversation_runs_before_the_permit_is_released():
    sessions = _Sessions()
    await _one_turn(sessions)
    assert sessions.calls == [
        ("acquire", CONSOLIDATE_KEY),
        ("end_children", CONSOLIDATE_KEY),
        "new_conversation",
        ("release", CONSOLIDATE_KEY),
    ]


@pytest.mark.asyncio
async def test_a_failed_turn_still_gets_a_fresh_conversation():
    sessions = _Sessions()
    await _one_turn(sessions, failing=True)
    assert "new_conversation" in sessions.calls
    assert sessions.calls[-1] == ("release", CONSOLIDATE_KEY)


@pytest.mark.asyncio
async def test_a_raising_new_conversation_falls_back_to_reset():
    calls: list = []
    sessions = _Sessions(_Client(calls, fail=True))
    sessions.calls = calls
    await _one_turn(sessions)
    # The reset only ends the old conversation's process; its record goes after.
    assert calls[-4:] == [
        "new_conversation",
        ("reset", CONSOLIDATE_KEY, True),
        ("cleanup", "sess-old"),
        ("release", CONSOLIDATE_KEY),
    ]


@pytest.mark.asyncio
async def test_a_raising_reset_keeps_the_old_conversations_record():
    calls: list = []
    sessions = _Sessions(_Client(calls, fail=True), fail_reset=True)
    sessions.calls = calls
    await _one_turn(sessions)
    assert ("reset", CONSOLIDATE_KEY, True) in calls
    assert not [c for c in calls if c[0] == "cleanup"]


class _ClearingClient(_Client):
    async def new_conversation(self) -> None:
        # A client whose failed swap resets its state reports an empty id afterwards.
        self.session_id = ""
        await super().new_conversation()


@pytest.mark.asyncio
async def test_the_record_deleted_is_the_id_held_before_a_failed_new_conversation():
    calls: list = []
    sessions = _Sessions(_ClearingClient(calls, fail=True))
    sessions.calls = calls
    await _one_turn(sessions)
    assert ("cleanup", "sess-old") in calls


@pytest.mark.asyncio
async def test_a_provider_without_new_conversation_falls_back_to_reset():
    sessions = _Sessions(SimpleNamespace(last_prompt_stats=None))
    await _one_turn(sessions)
    assert sessions.calls[-2:] == [("reset", CONSOLIDATE_KEY, True), ("release", CONSOLIDATE_KEY)]


@pytest.mark.asyncio
async def test_without_the_flag_the_key_is_recycled_as_before():
    sessions = _Sessions()
    await _one_turn(sessions, fresh=False)
    assert "new_conversation" not in sessions.calls
    assert sessions.calls[-1] == ("recycle", CONSOLIDATE_KEY)


@pytest.mark.asyncio
async def test_a_bg_provider_that_cannot_swap_in_place_is_recycled_not_reset():
    """There ``_bg``'s one-liners wait on the entry itself; a reset would pop it under them."""
    sessions = _Sessions()
    with patch(_USAGE_TARGET):
        async with background_turn(sessions, task="skill_dedupe", fresh_conversation=True):
            pass
    assert "new_conversation" not in sessions.calls
    assert not [c for c in sessions.calls if c[0] in ("reset", "cleanup")]
    assert sessions.calls[-1] == ("recycle", "_bg")


# ── _call_llm ──


@pytest.mark.asyncio
async def test_a_global_job_asks_for_a_fresh_conversation_on_the_shared_key():
    seen: list[dict] = []

    @contextlib.asynccontextmanager
    async def fake_turn(_sessions, **kwargs):
        seen.append(kwargs)
        yield object()

    with (
        patch.object(history_consolidation, "background_turn", fake_turn),
        patch.object(
            consolidation_pass,
            "_facade_stream_and_collect_json",
            new=AsyncMock(return_value={"ok": True}),
        ),
    ):
        await consolidation_pass._call_llm(_consolidator(object()), "p")

    assert seen[0]["session_key"] == CONSOLIDATE_KEY
    assert seen[0]["fresh_conversation"] is True


@pytest.mark.asyncio
async def test_a_failed_turn_logs_the_model_and_the_prompt_size(caplog):
    @contextlib.asynccontextmanager
    async def fake_turn(_sessions, **_kwargs):
        yield SimpleNamespace(served_model="tiny-window-model")

    consolidator = SimpleNamespace(_sessions=object(), _logger=logging.getLogger("t.fail"))
    with (
        patch.object(history_consolidation, "background_turn", fake_turn),
        patch.object(
            consolidation_pass,
            "_facade_stream_and_collect_json",
            new=AsyncMock(side_effect=RuntimeError("prompt is too long")),
        ),
        caplog.at_level(logging.WARNING, logger="t.fail"),
    ):
        assert await consolidation_pass._call_llm(consolidator, "x" * 1234) is None

    message = "\n".join(r.getMessage() for r in caplog.records)
    assert "model=tiny-window-model" in message
    assert "prompt_chars=1234" in message

"""A ``kas`` extraction pick runs on the knowledge pool's own KAS process.

Where chats run another harness the gateway's background runtime is not on KAS, so a
``knowledge.extraction_backend`` of ``"kas"`` runs on a tool-less KAS process the pool
starts and owns (``llm_pool_runtime``). One test per check that process keeps.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, EVENT_TEXT_CHUNK
from kiro_crew.agent_sdk import backends as acp_backends
from kiro_crew.agent_sdk.engine_sign_in import api_key_identity
from kiro_crew.knowledge import llm_pool as llm_pool_mod
from kiro_crew.knowledge import llm_pool_runtime as runtime_mod
from kiro_crew.knowledge.extractor import EntityExtractor
from kiro_crew.knowledge.llm_pool import (
    KnowledgeHarnessUnavailable,
    KnowledgeSpecUnconfirmed,
    LLMPool,
    LLMPoolClosed,
    _get_acp_backend,
)
from kiro_crew.knowledge.llm_pool_runtime import PoolKasRuntime, RuntimeWorker
from kiro_crew.knowledge.llm_pool_session import (
    KnowledgeHostMemoryCritical,
    KnowledgeKasSignedOut,
    SessionWorker,
)
from kiro_crew.testing.wait import async_wait_until, default_timeout

KIRO = acp_backends.ACP_BACKEND_KIRO
KAS = acp_backends.ACP_BACKEND_KAS
CLAUDE = acp_backends.ACP_BACKEND_CLAUDE
AGENT = llm_pool_mod.AGENT_NAME
KEY = "extraction_backend"

REPLY = json.dumps(
    {
        "title": "DynamoDB notes",
        "entities": [{"name": "DynamoDB", "type": "technology"}],
        "relations": [],
        "category": "document",
        "summary": "About DynamoDB.",
    }
)


def _config(pick: object = KAS, sandbox: str = "auto") -> dict:
    return {"agent": {"acp_backend": CLAUDE, "sandbox": sandbox}, "knowledge": {KEY: pick}}


class FakeSessions:
    """The gateway's session manager: its background runtime runs Claude."""

    def __init__(self, backend: str = CLAUDE) -> None:
        self.backend = backend
        self.admission_closed = False
        self.identity = "store-a"

    def _bg_backend_supports_runtime(self) -> bool:
        return True

    def _configured_bg_backend(self) -> str:
        return self.backend

    async def spawn_identity_reader(self) -> str:
        return self.identity


def _session(entry: dict | None = None, events: list | None = None) -> SimpleNamespace:
    """A KAS session that registered *entry* (the knowledge agent, mounting nothing)."""
    session = SimpleNamespace(
        kas_registered_agents=[entry or {"id": AGENT, "tools": []}],
        kas_projected_agent=AGENT,
        kas_active_mode_id="",
        rejected=[],
        destroyed=False,
        sent=[],
        last_prompt_stats=SimpleNamespace(credits=0.0),
    )
    replies = events or [
        SimpleNamespace(kind=EVENT_TEXT_CHUNK, text=REPLY),
        SimpleNamespace(kind=EVENT_COMPLETE, text=""),
    ]

    async def prompt(text, *, allow_image=True):
        session.sent.append(text)
        for event in replies:
            yield event

    async def reject_tool(request_id):
        session.rejected.append(request_id)

    async def destroy():
        session.destroyed = True

    session.prompt = prompt
    session.reject_tool = reject_tool
    session.destroy = destroy
    return session


class FakeRuntime:
    """Stands in for the ``AcpRuntime`` the pool builds (``drivers.acp.new_runtime``)."""

    def __init__(self, factory: "Runtimes", **kwargs: object) -> None:
        self.factory = factory
        self.kwargs = kwargs
        self.sandbox_mode = kwargs["sandbox_mode"]
        self.spawn_identity = ""
        self.alive = False
        self.busy = False
        self.stale: str | None = None
        self.kills: list[str] = []
        self.sessions: list[dict] = []

    async def spawn(self, *, start_priority) -> None:
        if self.factory.spawn_gate is not None:
            await self.factory.spawn_gate.wait()
        if self.factory.spawn_error is not None:
            raise self.factory.spawn_error
        self.alive = True

    def is_alive(self) -> bool:
        return self.alive

    def has_active_or_initializing_sessions(self) -> bool:
        return self.busy

    async def _is_stale(self) -> str | None:
        return self.stale

    async def kill(self, *, expected: bool = False, reason: str = "") -> None:
        self.kills.append(reason)
        self.alive = False

    async def create_session(self, **kwargs: object) -> SimpleNamespace:
        self.sessions.append(kwargs)
        return self.factory.session_for(self)


class Runtimes:
    """Every runtime the pool built, and what the next session registers."""

    def __init__(self) -> None:
        self.built: list[FakeRuntime] = []
        self.entry: dict | None = None
        self.events: list | None = None
        self.opened: list[SimpleNamespace] = []
        self.spawn_gate: asyncio.Event | None = None
        self.spawn_error: BaseException | None = None

    def __call__(self, **kwargs: object) -> FakeRuntime:
        runtime = FakeRuntime(self, **kwargs)
        self.built.append(runtime)
        return runtime

    def session_for(self, runtime: FakeRuntime) -> SimpleNamespace:
        session = _session(self.entry, self.events)
        session.runtime = runtime
        self.opened.append(session)
        return session

    def alive(self) -> list[FakeRuntime]:
        return [r for r in self.built if r.alive]


@pytest.fixture(autouse=True)
def _env(_floor_monkeypatch):
    names = {KIRO, KAS, CLAUDE}
    _floor_monkeypatch.setattr(acp_backends, "_baseline", names)
    _floor_monkeypatch.setattr(acp_backends, "_selectable", names)
    config = _config()
    _floor_monkeypatch.setattr(llm_pool_mod, "_read_config", lambda: config)
    _floor_monkeypatch.setattr(llm_pool_mod, "_knowledge_spec_model", lambda: None)
    llm_pool_mod._WARNED_UNSAFE_BACKENDS.clear()
    yield config
    llm_pool_mod._WARNED_UNSAFE_BACKENDS.clear()


@pytest.fixture
def runtimes(monkeypatch):
    factory = Runtimes()
    monkeypatch.setattr("kiro_crew.agent_sdk.drivers.acp.new_runtime", factory)
    return factory


@pytest.fixture
def toolless(monkeypatch):
    async def _yes() -> bool:
        return True

    monkeypatch.setattr(runtime_mod, "_own_spec_toolless", _yes)


@pytest.fixture
def sel(monkeypatch):
    """The SEL rows the real ``run_bg_oneliner`` writes."""
    import kiro_crew.llm_helpers as helpers

    rows: list[dict] = []
    monkeypatch.setattr(
        helpers, "_sel", lambda: SimpleNamespace(log_tool_invocation=lambda **kw: rows.append(kw))
    )
    return rows


def _pool(sessions: FakeSessions, size: int = 1) -> LLMPool:
    return LLMPool(pool_size=size, sessions=lambda: sessions, backend_key=KEY)


pytestmark = pytest.mark.usefixtures("ample_host_free_memory")


class TestTheRoute:
    def test_a_kas_pick_runs_on_kas_while_chats_run_another_harness(self):
        assert _get_acp_backend(_config(), sessions=FakeSessions(), pick_key=KEY) == KAS

    def test_without_the_gateway_a_kas_pick_is_refused(self):
        # No session manager to run KAS on, and no Kiro CLI harness to fall back to.
        with pytest.raises(KnowledgeHarnessUnavailable):
            _get_acp_backend(_config(), pick_key=KEY)

    @pytest.mark.parametrize("pick", [None, CLAUDE], ids=["no-pick", "claude"])
    def test_only_a_kas_pick_starts_it(self, pick):
        assert _get_acp_backend(_config(pick), sessions=FakeSessions(), pick_key=KEY) != KAS

    def test_a_stored_kiro_pick_runs_on_kas_as_a_kas_pick_does(self):
        # The removed Kiro CLI harness's id reads as KAS (``backend_from_stored``).
        assert _get_acp_backend(_config("kiro"), sessions=FakeSessions(), pick_key=KEY) == KAS

    def test_a_pool_without_the_key_never_starts_it(self):
        assert _get_acp_backend(_config(), sessions=FakeSessions()) == CLAUDE

    @pytest.mark.asyncio
    async def test_where_chats_run_kas_the_background_runtime_serves_it(
        self, monkeypatch, runtimes
    ):
        from kiro_crew.knowledge import llm_pool_session as session_mod

        async def _yes(sessions, backend):
            return True

        monkeypatch.setattr(session_mod, "_lite_spec_toolless", _yes)
        pool = _pool(FakeSessions(KAS))
        try:
            await pool.start()
            assert type(pool._workers[0]) is SessionWorker
        finally:
            await pool.shutdown()
        assert runtimes.built == []

    @pytest.mark.asyncio
    async def test_the_process_runs_the_knowledge_agent_on_kas_under_the_kas_pin(
        self, toolless, runtimes, sel
    ):
        pool = _pool(FakeSessions())
        try:
            assert await pool.send("chunk") == REPLY
            assert isinstance(pool._workers[0], RuntimeWorker)
        finally:
            await pool.shutdown()
        (runtime,) = runtimes.built
        assert runtime.kwargs["agent"] == AGENT
        assert runtime.kwargs["acp_backend"] == KAS
        # The pick decides KAS's route rules in place of agent.acp_backend, as a Bot pin.
        assert runtime.kwargs["harness_pin"] == KAS
        assert runtime.kwargs["expect_mcp_reports"] is False
        assert runtime.sessions[0]["agent"] == AGENT
        # KAS sends the knowledge agent's own prompt: the chunk goes alone.
        assert runtimes.opened[0].sent == ["chunk"]


class TestTheSpecVerdict:
    @pytest.mark.asyncio
    async def test_a_spec_that_mounts_something_is_repaired_once_then_judged(self, monkeypatch):
        verdicts = iter([False, True])
        repairs = []
        monkeypatch.setattr(runtime_mod, "_own_spec_verdict", lambda: next(verdicts))
        monkeypatch.setattr(llm_pool_mod, "_repair_agent_spec", lambda: repairs.append(1))
        lite_repair = MagicMock(side_effect=AssertionError("the background repair ran"))
        monkeypatch.setattr(
            "kiro_crew.llm_helpers_parts.background_turns.repair_lite_spec", lite_repair
        )
        assert await runtime_mod._own_spec_toolless() is True
        assert repairs == [1]

    @pytest.mark.asyncio
    async def test_a_spec_still_unconfirmed_after_the_repair_sends_nothing(
        self, monkeypatch, runtimes
    ):
        monkeypatch.setattr(runtime_mod, "_own_spec_verdict", lambda: False)
        monkeypatch.setattr(llm_pool_mod, "_repair_agent_spec", lambda: None)
        worker = RuntimeWorker(PoolKasRuntime())
        with pytest.raises(KnowledgeSpecUnconfirmed, match="knowledge agent 'kirocrew-knowledge'"):
            await worker.start()
        assert runtimes.built == []

    def test_the_knowledge_agent_is_judged_as_kas_is_sent_it(self, monkeypatch):
        asked = []

        def _verdict(agent, *, backend):
            asked.append((agent, backend))
            return True

        monkeypatch.setattr(
            "kiro_crew.agent_sdk.agent_specs.authored_spec_toolless_verdict", _verdict
        )
        assert runtime_mod._own_spec_verdict() is True
        assert asked == [(AGENT, KAS)]


class TestTheRegisteredEntry:
    @pytest.mark.asyncio
    async def test_a_session_that_registered_a_tool_is_sent_no_document_text(
        self, toolless, runtimes, sel
    ):
        runtimes.entry = {"id": AGENT, "tools": ["shell"]}
        sessions = FakeSessions()
        pool = _pool(sessions)
        try:
            with pytest.raises(KnowledgeSpecUnconfirmed, match="registered an agent"):
                await pool.send("secret document text")
            assert not pool._workers[0].is_alive()
            # The refusal holds the pool for the cooldown.
            with pytest.raises(KnowledgeSpecUnconfirmed, match="tries again after 600"):
                await pool._create_worker()
        finally:
            await pool.shutdown()
        assert runtimes.opened[0].sent == []
        assert runtimes.opened[0].destroyed


class TestAToolRequest:
    @pytest.mark.asyncio
    async def test_it_is_refused_and_audited_as_knowledge_extraction(self, toolless, runtimes, sel):
        runtimes.events = [
            SimpleNamespace(kind=EVENT_PERMISSION_REQUEST, request_id="r1", text="", title="shell"),
            SimpleNamespace(kind=EVENT_TEXT_CHUNK, text=REPLY),
            SimpleNamespace(kind=EVENT_COMPLETE, text=""),
        ]
        pool = _pool(FakeSessions())
        try:
            assert await pool.send("chunk") == REPLY
        finally:
            await pool.shutdown()
        assert runtimes.opened[0].rejected == ["r1"]
        assert [(r["outcome"], r["source"]) for r in sel] == [("denied", "knowledge_extraction")]
        assert runtimes.opened[0].destroyed


class TestTheBatchStops:
    @pytest.mark.asyncio
    async def test_a_closing_gateway_closes_the_batch(self, toolless, runtimes):
        sessions = FakeSessions()
        worker = RuntimeWorker(PoolKasRuntime())
        worker._runtime.manager = sessions
        await worker.start()
        sessions.admission_closed = True
        with pytest.raises(LLMPoolClosed):
            await worker.send_message("chunk")
        assert runtimes.built == []
        await worker.shutdown()

    @pytest.mark.asyncio
    async def test_a_memory_critical_host_refuses_it(self, monkeypatch, toolless, runtimes):
        from kiro_crew.llm_helpers import BackgroundAdmissionRefused

        async def _refuse(sel_source):
            raise BackgroundAdmissionRefused("background helper not started: critical")

        monkeypatch.setattr(
            "kiro_crew.llm_helpers_parts.background_turns._refuse_while_memory_critical", _refuse
        )
        pool = _pool(FakeSessions())
        try:
            with pytest.raises(KnowledgeHostMemoryCritical):
                await EntityExtractor(pool=pool).extract_batch(["a", "b"])
        finally:
            await pool.shutdown()
        assert runtimes.built == []

    @pytest.mark.asyncio
    async def test_a_signed_out_kas_names_the_sign_in(self, toolless, runtimes, sel):
        from kiro_crew.acp.client import AcpAuthRequired

        runtimes.spawn_error = AcpAuthRequired("")
        pool = _pool(FakeSessions())
        try:
            with pytest.raises(KnowledgeKasSignedOut, match="nothing was added"):
                await EntityExtractor(pool=pool).extract_batch(["a", "b"])
        finally:
            await pool.shutdown()
        assert runtimes.alive() == []

    @pytest.mark.asyncio
    async def test_an_lts_kas_boot_refused_starts_nothing(self, monkeypatch, toolless, runtimes):
        from kiro_crew.crewmate_harness import KasUnavailable

        refusal = KasUnavailable("its engine check failed", "Reinstall Kiro Crew.")

        def _refuse():
            raise refusal

        monkeypatch.setattr("kiro_crew.lts_boot.refuse_unstartable_kas", _refuse)
        pool = _pool(FakeSessions())
        try:
            with pytest.raises(KnowledgeHarnessUnavailable) as caught:
                await EntityExtractor(pool=pool).extract_batch(["a", "b"])
        finally:
            await pool.shutdown()
        # KAS's own words, not the Kiro CLI advice; nothing was spawned or stored.
        assert str(caught.value) == str(refusal)
        assert runtimes.built == []


class TestTheProcessIsRetired:
    @pytest.mark.asyncio
    async def test_a_stricter_sandbox_tier_spawns_a_new_process(
        self, _env, toolless, runtimes, sel
    ):
        pool = _pool(FakeSessions())
        try:
            await pool.send("chunk 1")
            first = runtimes.built[0]
            assert first.sandbox_mode == "auto"
            _env["agent"]["sandbox"] = "strict"
            await pool.send("chunk 2")
        finally:
            await pool.shutdown()
        second = runtimes.built[1]
        assert second.sandbox_mode == "strict"
        assert first.kills == ["retired knowledge pool runtime drained"]
        assert runtimes.opened[1].runtime is second

    @pytest.mark.asyncio
    async def test_a_withdrawn_coder_grant_spawns_a_new_process(
        self, monkeypatch, toolless, runtimes
    ):
        pool = _pool(FakeSessions())
        monkeypatch.setenv("CODER_AGENT_TOKEN", "made-up-token")
        monkeypatch.setattr(
            "kiro_crew.ssh_auth_sock_consent.coder_agent_env_granted", lambda: False
        )
        try:
            await pool.send("chunk 1")
            first = runtimes.built[0]
            first._child_env_names = frozenset({"CODER_AGENT_TOKEN"})
            await pool.send("chunk 2")
            assert runtimes.opened[1].runtime is not first
            assert first.kills == ["retired knowledge pool runtime drained"]
        finally:
            await pool.shutdown()

    @pytest.mark.asyncio
    async def test_another_kiro_account_spawns_a_new_process(self, toolless, runtimes, sel):
        sessions = FakeSessions()
        pool = _pool(sessions)
        try:
            await pool.send("chunk 1")
            first = runtimes.built[0]
            assert first.spawn_identity == "store-a"
            sessions.identity = "store-b"
            await pool.send("chunk 2")
        finally:
            await pool.shutdown()
        assert runtimes.built[1].spawn_identity == "store-b"
        assert first.kills

    @pytest.mark.asyncio
    async def test_a_replaced_key_spawns_a_new_process_for_one_handed_the_old_key(
        self, monkeypatch, toolless, runtimes
    ):
        # The account readings carry no key (FakeSessions.identity stays "store-a", as
        # beside a relocated, unreadable or social-login store): only the key the
        # launch handed, as its harness recorded it, shows the replacement.
        key_signs_in = {"now": True}
        monkeypatch.setattr(
            "kiro_crew.auth.bridge.api_key_sign_in_applies",
            lambda environ, *, warn=True: key_signs_in["now"],
        )
        monkeypatch.setenv("KIRO_API_KEY", "key-old")
        handed = PoolKasRuntime()
        handed.manager = FakeSessions()
        await handed.get_bg_session()
        first = runtimes.built[0]
        # As the launch records it: Crew's engine, signed in with the key it was handed.
        first.acp_backend = KAS
        first._kas_engine_bundle, first._kas_machine_auth, first._kas_host_auth = True, None, False
        first._harness_resolved = SimpleNamespace(
            spawn_api_key_identity=api_key_identity("key-old")
        )
        await handed.get_bg_session()
        assert len(runtimes.built) == 1, "the same key: the process is kept"
        first.busy = True
        monkeypatch.setenv("KIRO_API_KEY", "key-new")
        await handed.get_bg_session()
        assert len(runtimes.built) == 2, "the key it was handed is replaced: a new process"
        assert runtimes.opened[-1].runtime is runtimes.built[1]
        assert first.alive, "its running session finishes first"
        first.busy = False
        await handed.reap_retired()
        assert first.kills == ["retired knowledge pool runtime drained"]
        # Crew-owned: the stored sign-in signs it in, so no key was handed.
        key_signs_in["now"] = False
        crew_owned = PoolKasRuntime()
        crew_owned.manager = FakeSessions()
        await crew_owned.get_bg_session()
        kept = runtimes.built[-1]
        kept.acp_backend = KAS
        kept._kas_engine_bundle, kept._kas_machine_auth, kept._kas_host_auth = True, None, True
        kept._harness_resolved = SimpleNamespace(spawn_api_key_identity="")
        monkeypatch.setenv("KIRO_API_KEY", "key-newer")
        await crew_owned.get_bg_session()
        assert len(runtimes.built) == 3, "a process never handed the key is kept"
        assert runtimes.opened[-1].runtime is kept

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "host_auth", [True, False], ids=["the-key-now-signs-in", "the-stored-sign-in-now-signs-in"]
    )
    async def test_a_launch_that_would_sign_in_otherwise_spawns_a_new_process(
        self, monkeypatch, toolless, runtimes, host_auth
    ):
        # A priority switch changes no credential, so the spawn stamp still matches the
        # live one; the spawn's own sign-in rule, asked again, sees it. The owner its
        # launch recorded: the stored sign-in unless the key signs in.
        now = {"key": not host_auth}
        monkeypatch.setattr(
            "kiro_crew.auth.bridge.api_key_sign_in_applies",
            lambda environ, *, warn=True: now["key"],
        )
        runtime = PoolKasRuntime()
        runtime.manager = FakeSessions()
        await runtime.get_bg_session()
        first = runtimes.built[0]
        first._kas_engine_bundle, first._kas_machine_auth = True, None
        first._kas_host_auth = host_auth
        await runtime.get_bg_session()
        assert len(runtimes.built) == 1, "nothing changed: the process is kept"
        first.busy = True
        now["key"] = not now["key"]
        await runtime.get_bg_session()
        assert len(runtimes.built) == 2, "a launch now signs in otherwise: a new process"
        assert runtimes.opened[-1].runtime is runtimes.built[1]
        assert first.alive, "its running session finishes first"
        first.busy = False
        await runtime.reap_retired()
        assert first.kills == ["retired knowledge pool runtime drained"]

    @pytest.mark.asyncio
    async def test_a_retired_process_a_session_runs_on_is_killed_once_drained(
        self, toolless, runtimes
    ):
        sessions = FakeSessions()
        runtime = PoolKasRuntime()
        runtime.manager = sessions
        await runtime.get_bg_session()
        first = runtimes.built[0]
        first.busy = True
        sessions.identity = "store-b"
        await runtime.get_bg_session()
        assert first.alive, "a session still runs on it"
        first.busy = False
        await runtime.get_bg_session()
        assert not first.alive
        assert len(runtimes.built) == 2

    @pytest.mark.asyncio
    async def test_a_process_retired_under_a_call_is_killed_when_that_call_ends(
        self, toolless, runtimes, sel
    ):
        # No chunk follows, and with pool_idle_ttl_secs 0 no idle reaper runs either.
        gate = asyncio.Event()
        prompted = []
        open_session = runtimes.session_for

        def _held(runtime: FakeRuntime) -> SimpleNamespace:
            """A session that keeps its process busy until destroyed, its reply held."""
            session = open_session(runtime)
            runtime.busy = True
            reply = session.prompt

            async def prompt(text, *, allow_image=True):
                prompted.append(text)
                await gate.wait()
                async for event in reply(text, allow_image=allow_image):
                    yield event

            async def destroy():
                session.destroyed = True
                runtime.busy = False

            session.prompt = prompt
            session.destroy = destroy
            return session

        runtimes.session_for = _held
        sessions = FakeSessions()
        worker = RuntimeWorker(PoolKasRuntime())
        worker._runtime.manager = sessions
        await worker.start()
        send = asyncio.ensure_future(worker.send_message("chunk"))
        try:
            await async_wait_until(
                lambda: prompted,
                timeout=default_timeout(),
                describe=lambda: f"the call is running: {prompted=}",
            )
            runtimes.session_for = open_session
            first = runtimes.built[0]
            sessions.identity = "store-b"
            await worker._runtime.get_bg_session()
            assert first.alive, "the call still runs on it"
            gate.set()
            assert await asyncio.wait_for(send, timeout=default_timeout()) == REPLY
            assert first.kills == ["retired knowledge pool runtime drained"]
            assert len(runtimes.built) == 2 and runtimes.built[1].alive
        finally:
            gate.set()
            await worker.shutdown()
        assert runtimes.alive() == []

    @pytest.mark.asyncio
    async def test_a_process_due_for_a_recycle_is_replaced(self, toolless, runtimes):
        from kiro_crew.session_background import BACKGROUND_RSS_FALLBACK_MB

        runtime = PoolKasRuntime()
        runtime.manager = FakeSessions()
        await runtime.get_bg_session()
        first = runtimes.built[0]
        assert first.kwargs["max_rss_mb"] == BACKGROUND_RSS_FALLBACK_MB
        first.stale = "rss"
        await runtime.get_bg_session()
        assert first.kills == ["retired knowledge pool runtime drained"]
        assert len(runtimes.alive()) == 1 and runtimes.built[1].alive

    @pytest.mark.asyncio
    async def test_a_process_that_exited_is_replaced(self, toolless, runtimes):
        runtime = PoolKasRuntime()
        runtime.manager = FakeSessions()
        await runtime.get_bg_session()
        runtimes.built[0].alive = False
        await runtime.get_bg_session()
        assert len(runtimes.alive()) == 1 and runtimes.built[1].alive


class TestThePoolOwnsTheProcess:
    @pytest.mark.asyncio
    async def test_scale_to_zero_leaves_no_process(self, _env, toolless, runtimes, sel):
        _env["knowledge"]["pool_idle_ttl_secs"] = 300
        pool = _pool(FakeSessions(), size=2)
        try:
            await pool.send_batch(["a", "b"])
            assert len(runtimes.alive()) == 1, "the workers share one process"
            pool._idle_since = 0.0
            assert await pool._maybe_scale_to_zero(force=True)
            assert runtimes.alive() == []
            # The next chunk starts it again.
            assert await pool.send("c") == REPLY
            assert len(runtimes.alive()) == 1
        finally:
            await pool.shutdown()
        assert runtimes.alive() == []

    @pytest.mark.asyncio
    async def test_a_harness_change_leaves_no_process(self, _env, toolless, runtimes, sel):
        _env["knowledge"]["pool_idle_ttl_secs"] = 0
        pool = _pool(FakeSessions())
        try:
            await pool.send("a")
            _env["knowledge"][KEY] = "kiro"
            await pool.reconfigure(_env)
            await async_wait_until(
                lambda: not runtimes.alive(),
                timeout=default_timeout(),
                describe=lambda: f"the KAS process after the change: {runtimes.alive()=}",
            )
        finally:
            await pool.shutdown()

    @pytest.mark.asyncio
    async def test_shutdown_during_the_spawn_leaves_no_process(self, toolless, runtimes):
        runtimes.spawn_gate = asyncio.Event()
        pool = _pool(FakeSessions())
        send = asyncio.ensure_future(pool.send("chunk"))
        try:
            await async_wait_until(
                lambda: runtimes.built,
                timeout=default_timeout(),
                describe=lambda: f"spawn started: {runtimes.built=}",
            )
            await asyncio.wait_for(pool.shutdown(), timeout=default_timeout())
            with pytest.raises(LLMPoolClosed):
                await asyncio.wait_for(send, timeout=default_timeout())
        finally:
            runtimes.spawn_gate.set()
        assert runtimes.built[0].kills == ["the knowledge pool's KAS spawn did not finish"]

    @pytest.mark.asyncio
    async def test_a_cancelled_caller_leaves_the_call_to_finish(self, toolless, runtimes, sel):
        runtimes.spawn_gate = asyncio.Event()
        worker = RuntimeWorker(PoolKasRuntime())
        worker._runtime.manager = FakeSessions()
        await worker.start()
        send = asyncio.ensure_future(worker.send_message("chunk"))
        try:
            await async_wait_until(
                lambda: runtimes.built,
                timeout=default_timeout(),
                describe=lambda: f"spawn started: {runtimes.built=}",
            )
            send.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(send, timeout=default_timeout())
            # Shielded: the spawn is not cut mid-way; the call ends on its own.
            runtimes.spawn_gate.set()
            await async_wait_until(
                lambda: not worker._calls,
                timeout=default_timeout(),
                describe=lambda: f"shielded call finished: {len(worker._calls)=}",
            )
            assert runtimes.built[0].kills == []
            assert runtimes.opened[0].destroyed
        finally:
            runtimes.spawn_gate.set()
            await worker.shutdown()
        assert runtimes.alive() == []

"""Unit tests for the unified LLM pool.

This file pins the pool's own mechanics -- sends and batches, acquire and release under the
semaphore, dead-worker replacement, the provider, sandbox and shared config reads, start and
the context manager -- and the ``AcpWorker``'s send, start and shutdown, its backend
selection and its zero-tool confirmation. Reasoning effort is pinned in
``test_llm_pool_effort.py``, the ``CCWorker`` subprocess worker in
``test_llm_pool_ccworker.py``, and the idle-TTL reader and reaper and conversation
recycling in ``test_llm_pool_lifecycle.py``. The shared fakes and the
config-dir fixture live in ``llm_pool_helpers.py``.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from llm_pool_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    FakeWorker,
    _config_dir_tracks_patched_home,
    _make_pool_with_fake_workers,
    _real_client_without_io,
    _zero_tool_client,
)

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
)
from kiro_crew.knowledge.llm_pool import (
    AcpWorker,
    KnowledgeHarnessUnavailable,
    LLMPool,
    Worker,
    _get_acp_backend,
    _get_provider_type,
    _get_sandbox_mode,
    _read_config,
)
from kiro_crew.testing.wait import async_wait_until, finished, until_parked

# Fixtures — mock workers that don't spawn real processes


class DeadOnSecondCallWorker(Worker):
    """Dies after first send_message call."""

    def __init__(self) -> None:
        self._alive = True
        self._called = False

    async def start(self) -> None:
        self._alive = True

    async def send_message(self, prompt: str, timeout: float = 60.0) -> str:
        if self._called:
            self._alive = False
            raise RuntimeError("process died")
        self._called = True
        return "first_response"

    async def shutdown(self) -> None:
        self._alive = False

    def is_alive(self) -> bool:
        return self._alive

    async def reset_conversation(self) -> None:
        self.calls_since_reset = 0


# Tests: Pool basics


class TestLLMPoolBasics:
    def test_init_defaults(self):
        pool = LLMPool()
        assert pool._pool_size == 3
        assert pool._started is False

    def test_init_custom_size(self):
        pool = LLMPool(pool_size=5)
        assert pool._pool_size == 5

    @pytest.mark.asyncio
    async def test_send_returns_response(self):
        pool = _make_pool_with_fake_workers(pool_size=2, responses=["hello"])
        result = await pool.send("prompt")
        assert result == "hello"

    @pytest.mark.asyncio
    async def test_send_batch_returns_ordered(self):
        pool = _make_pool_with_fake_workers(pool_size=2, responses=["r"])
        results = await pool.send_batch(["a", "b", "c"])
        assert results == ["r", "r", "r"]

    @pytest.mark.asyncio
    async def test_send_batch_empty(self):
        pool = _make_pool_with_fake_workers(pool_size=2)
        results = await pool.send_batch([])
        assert results == []

    @pytest.mark.asyncio
    async def test_shutdown_clears_workers(self):
        pool = _make_pool_with_fake_workers(pool_size=2)
        await pool.shutdown()
        assert pool._workers == []
        assert pool._started is False


# Tests: Semaphore and concurrency


class TestLLMPoolConcurrency:
    @pytest.mark.asyncio
    async def test_acquire_release_cycle(self):
        pool = _make_pool_with_fake_workers(pool_size=2)
        idx, worker = await pool.acquire()
        assert isinstance(worker, FakeWorker)
        pool.release(idx)

    @pytest.mark.asyncio
    async def test_semaphore_blocks_when_all_busy(self):
        pool = _make_pool_with_fake_workers(pool_size=1, responses=["slow"])
        # Acquire the only worker
        idx, worker = await pool.acquire()

        # Second acquire should block
        acquired = asyncio.Event()

        async def _try_acquire():
            await pool.acquire()
            acquired.set()

        task = asyncio.create_task(_try_acquire())
        # The second caller is parked on the pool's permit before the absence check.
        await until_parked(pool._semaphore)
        assert not acquired.is_set()

        # Release unblocks
        pool.release(idx)
        await async_wait_until(acquired.is_set, describe=lambda: "the second acquire")
        assert acquired.is_set()
        task.cancel()

    @pytest.mark.asyncio
    async def test_concurrent_sends_bounded_by_pool_size(self):
        """Pool size=2, 4 concurrent sends: two run, the other two wait on the pool."""
        pool, release, counts = _held_pool_of_two()
        batch = asyncio.ensure_future(pool.send_batch(["a", "b", "c", "d"]))
        try:
            await _assert_two_run_and_two_park(pool, counts)
        finally:
            release.set()
        assert await finished(batch, "the batch of four sends") == ["done"] * 4
        assert counts["max"] == 2
        assert counts["calls"] == 4

    @pytest.mark.asyncio
    async def test_the_bound_check_catches_sends_that_skip_the_pool(self):
        """The check above fails when a send reaches a worker without a permit."""
        pool, release, counts = _held_pool_of_two()

        async def _unbounded(prompt: str, **_kw) -> str:
            return await pool._workers[counts["calls"] % 2].send_message(prompt)

        pool.send = _unbounded  # type: ignore[method-assign]
        batch = asyncio.ensure_future(pool.send_batch(["a", "b", "c", "d"]))
        try:
            with pytest.raises(AssertionError, match="ran past the pool"):
                await _assert_two_run_and_two_park(pool, counts)
        finally:
            release.set()
            await finished(batch, "the unbounded batch")
        assert counts["max"] == 4


def _held_pool_of_two() -> tuple[LLMPool, asyncio.Event, dict[str, int]]:
    """A started pool of two workers that hold each send until *release* is set."""
    release = asyncio.Event()
    counts = {"now": 0, "max": 0, "calls": 0}

    class HeldWorker(Worker):
        async def start(self) -> None:
            pass

        async def send_message(self, prompt: str, timeout: float = 60.0) -> str:
            counts["calls"] += 1
            counts["now"] += 1
            counts["max"] = max(counts["max"], counts["now"])
            try:
                await release.wait()
            finally:
                counts["now"] -= 1
            return "done"

        async def shutdown(self) -> None:
            pass

        def is_alive(self) -> bool:
            return True

        async def reset_conversation(self) -> None:
            self.calls_since_reset = 0

    pool = LLMPool(pool_size=2)
    pool._started = True
    pool._provider_type = "test"
    for i in range(2):
        pool._workers.append(HeldWorker())
        pool._available.put_nowait(i)
    return pool, release, counts


async def _assert_two_run_and_two_park(pool: LLMPool, counts: dict[str, int]) -> None:
    """Two sends are inside a worker, held, and the other two wait on the pool's permit."""
    await async_wait_until(lambda: counts["now"] >= 2, describe=lambda: counts)
    assert counts["max"] <= 2, f"sends ran past the pool: {counts}"
    await until_parked(pool._semaphore, count=2, describe=lambda: counts)
    assert counts["now"] == 2 and counts["max"] == 2, f"sends ran past the pool: {counts}"


# Tests: Dead worker replacement


class TestLLMPoolWorkerReplacement:
    @pytest.mark.asyncio
    async def test_dead_worker_gets_replaced(self):
        pool = _make_pool_with_fake_workers(pool_size=1, responses=["alive"])
        # Kill the worker
        fake = pool._workers[0]
        assert isinstance(fake, FakeWorker)
        fake._alive = False

        replacement_created = False

        async def _mock_create_worker():
            nonlocal replacement_created
            replacement_created = True
            w = FakeWorker(responses=["replaced"])
            w._started = True
            return w

        pool._create_worker = _mock_create_worker  # type: ignore[assignment]
        idx, worker = await pool.acquire()
        assert replacement_created
        result = await worker.send_message("test")
        assert result == "replaced"
        pool.release(idx)

    @pytest.mark.asyncio
    async def test_send_with_dead_worker_still_succeeds(self):
        pool = _make_pool_with_fake_workers(pool_size=1, responses=["alive"])
        fake = pool._workers[0]
        assert isinstance(fake, FakeWorker)
        fake._alive = False

        async def _mock_create_worker():
            w = FakeWorker(responses=["recovered"])
            w._started = True
            return w

        pool._create_worker = _mock_create_worker  # type: ignore[assignment]
        result = await pool.send("test")
        assert result == "recovered"


class TestAcpWorkerFailureRetiresClient:
    """A failed turn must not leave its kiro-cli child in the pool."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("error", ["timeout", "acp"])
    async def test_failure_shuts_down_so_next_send_gets_fresh_worker(self, error):
        from kiro_crew.acp.client import AcpError, AcpTimeoutError

        exc = AcpTimeoutError() if error == "timeout" else AcpError("boom")
        stuck = MagicMock()
        stuck.is_ready = True
        stuck.is_process_alive = lambda: True
        stuck.send_message = AsyncMock(side_effect=exc)
        stuck.shutdown = AsyncMock()
        worker = AcpWorker()
        worker._client = stuck
        pool = LLMPool(pool_size=1)
        pool._started = True
        pool._provider_type = "test"
        pool._workers.append(worker)
        pool._available.put_nowait(0)

        async def _mock_create_worker():
            w = FakeWorker(responses=["fresh"])
            w._started = True
            return w

        pool._create_worker = _mock_create_worker  # type: ignore[assignment]

        with pytest.raises(type(exc)):
            await pool.send("first", timeout=1.0)
        stuck.shutdown.assert_awaited_once()
        assert worker.is_alive() is False

        assert await pool.send("second") == "fresh"
        assert stuck.send_message.await_count == 1


# Tests: send_batch error handling


class TestLLMPoolBatchErrors:
    @pytest.mark.asyncio
    async def test_batch_item_failure_returns_empty_string(self):
        class FailOnSecondWorker(Worker):
            def __init__(self) -> None:
                self._count = 0

            async def start(self) -> None:
                pass

            async def send_message(self, prompt: str, timeout: float = 60.0) -> str:
                self._count += 1
                if self._count == 2:
                    raise RuntimeError("boom")
                return f"ok-{self._count}"

            async def shutdown(self) -> None:
                pass

            def is_alive(self) -> bool:
                return True

            async def reset_conversation(self) -> None:
                self.calls_since_reset = 0

        pool = LLMPool(pool_size=1)
        pool._started = True
        pool._provider_type = "test"
        pool._workers.append(FailOnSecondWorker())
        pool._available.put_nowait(0)

        results = await pool.send_batch(["a", "b", "c"])
        # Second item failed, gets ""
        assert results[1] == ""
        # Others succeed (order may vary due to serial with pool_size=1)
        assert "ok" in results[0] or results[0] == ""


# Tests: Provider detection


class TestProviderDetection:
    def test_default_is_acp(self, tmp_path):
        with patch("pathlib.Path.home", return_value=tmp_path):
            assert _get_provider_type() == "acp"

    def test_a_hand_edited_claude_code_reads_as_acp(self, tmp_path):
        """The schema admits only ``acp``, so the loader turns any other value into
        ``acp``; the pool reads the raw file and must agree with it."""
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"agent": {"provider": "claude_code"}}')
        with patch("pathlib.Path.home", return_value=tmp_path):
            assert _get_provider_type() == "acp"

    @pytest.mark.asyncio
    async def test_a_hand_edited_claude_code_still_builds_the_acp_worker(self, tmp_path):
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"agent": {"provider": "claude_code"}}')
        built: list[str] = []

        def _fake(kind: str):
            def _make(**_kwargs):
                built.append(kind)
                return FakeWorker()

            return _make

        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            patch("kiro_crew.knowledge.llm_pool.AcpWorker", side_effect=_fake("acp")),
            patch("kiro_crew.knowledge.llm_pool.CCWorker", side_effect=_fake("claude_code")),
            patch("kiro_crew.knowledge.llm_pool._get_acp_backend", return_value=ACP_BACKEND_KIRO),
        ):
            pool = LLMPool(pool_size=1)
            await pool.start()
            await pool.shutdown()

        assert pool.provider_type == "acp"
        assert built == ["acp"]

    def test_reads_acp_from_config(self, tmp_path):
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"agent": {"provider": "acp"}}')
        with patch("pathlib.Path.home", return_value=tmp_path):
            assert _get_provider_type() == "acp"

    def test_handles_malformed_config(self, tmp_path):
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text("not json")
        with patch("pathlib.Path.home", return_value=tmp_path):
            assert _get_provider_type() == "acp"


# Tests: sandbox mode (knowledge workers honour agent.sandbox; default auto)


class TestSandboxMode:
    """Knowledge workers (kiro + claude) run under the same OS-level sandbox as
    chat, honouring ``agent.sandbox`` (default ``"auto"`` — engages OS-level
    isolation and defers to kiro-cli's internal sandbox on macOS when enabled).
    These lock in the shipped behaviour."""

    def test_default_is_auto(self, tmp_path):
        with patch("pathlib.Path.home", return_value=tmp_path):
            assert _get_sandbox_mode() == "auto"

    def test_reads_sandbox_from_config(self, tmp_path):
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"agent": {"sandbox": "off"}}')
        with patch("pathlib.Path.home", return_value=tmp_path):
            assert _get_sandbox_mode() == "off"

    def test_unparseable_config_defaults_auto(self, tmp_path):
        # A file that isn't valid JSON parses to {} → sandbox UNSET → the
        # intended default "auto" (OS-level isolation engaged).
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text("not json")
        with patch("pathlib.Path.home", return_value=tmp_path):
            assert _get_sandbox_mode() == "auto"

    def test_unknown_mode_falls_back_to_auto_fail_secure(self, tmp_path):
        """A PRESENT but unrecognised value is a config error → fail SECURE to
        'auto' (never silently unsandboxed). Distinct from an absent value, which
        takes the intended 'off' default."""
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"agent": {"sandbox": "bogus"}}')
        with patch("pathlib.Path.home", return_value=tmp_path):
            assert _get_sandbox_mode() == "auto"

    @pytest.mark.parametrize("mode", ["auto", "standard", "strict", "cc", "off"])
    def test_all_valid_modes_pass_through(self, mode, tmp_path):
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"agent": {"sandbox": mode}}))
        with patch("pathlib.Path.home", return_value=tmp_path):
            assert _get_sandbox_mode() == mode

    def test_accepts_prereadm_config_dict(self):
        """Pure-parser path: a passed dict is used without touching disk.
        Present-but-invalid fails secure to 'auto'; absent takes 'auto'."""
        assert _get_sandbox_mode({"agent": {"sandbox": "strict"}}) == "strict"
        assert (
            _get_sandbox_mode({"agent": {"sandbox": "nope"}}) == "auto"
        )  # malformed → fail secure
        assert _get_sandbox_mode({}) == "auto"  # unset → intended default


# Tests: shared config read (single disk read threaded into pure parsers)


class TestReadConfig:
    def test_missing_file_returns_empty(self, tmp_path):
        with patch("pathlib.Path.home", return_value=tmp_path):
            assert _read_config() == {}

    def test_reads_dict(self, tmp_path):
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"agent": {"provider": "claude_code"}}')
        with patch("pathlib.Path.home", return_value=tmp_path):
            assert _read_config() == {"agent": {"provider": "claude_code"}}

    def test_malformed_returns_empty(self, tmp_path):
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text("not json")
        with patch("pathlib.Path.home", return_value=tmp_path):
            assert _read_config() == {}

    def test_non_dict_json_returns_empty(self, tmp_path):
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text("[1, 2, 3]")
        with patch("pathlib.Path.home", return_value=tmp_path):
            assert _read_config() == {}

    def test_parsers_accept_config_dict(self):
        """provider parser reads the passed dict, no disk access."""
        assert _get_provider_type({"agent": {"provider": "acp"}, "knowledge": {}}) == "acp"
        assert _get_provider_type({"agent": {"provider": "claude_code"}}) == "acp"

    @pytest.mark.parametrize(
        "bad",
        [
            {"agent": "acp"},
            {"agent": None},
            {"agent": 42},
            {"knowledge": "claude_code"},
            {"knowledge": None},
            {"agent": ["acp"]},
        ],
    )
    def test_parsers_survive_non_dict_sections(self, bad):
        """A hand-edited config with a non-dict ``agent``/``knowledge`` section
        must not crash the pure parsers — they fall back to defaults, matching
        the no-op-on-malformed-config contract of ``_read_config``."""
        assert _get_provider_type(bad) == "acp"
        assert _get_sandbox_mode(bad) == "auto"
        # The default harness is KAS, which this pool reaches only through the
        # gateway: a named refusal, never a crash.
        with pytest.raises(KnowledgeHarnessUnavailable):
            _get_acp_backend(bad)

    def test_read_config_coerces_non_dict_sections(self, tmp_path):
        """``_read_config`` normalises non-dict ``agent``/``knowledge`` to ``{}``
        so downstream ``.get(...).get(...)`` chains are always dict-safe."""
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"agent": "acp", "knowledge": 7}')
        with patch("pathlib.Path.home", return_value=tmp_path):
            data = _read_config()
        assert data["agent"] == {}
        assert data["knowledge"] == {}

    @pytest.mark.asyncio
    async def test_start_passes_configured_sandbox_to_client(self, tmp_path):
        """AcpWorker.start wires the configured sandbox mode into AcpClient."""
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"agent": {"sandbox": "off", "acp_backend": "claude"}}')
        with patch("pathlib.Path.home", return_value=tmp_path), _real_client_without_io():
            worker = AcpWorker()
            await worker.start()
        assert worker._client._sandbox_mode == "off"

    @pytest.mark.asyncio
    async def test_start_defaults_sandbox_to_auto(self, tmp_path):
        # With no sandbox setting, the mode defaults to "auto", engaging
        # OS-level isolation (namespace on Linux, seatbelt on macOS).
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"agent": {"acp_backend": ACP_BACKEND_CLAUDE}}))
        with patch("pathlib.Path.home", return_value=tmp_path), _real_client_without_io():
            worker = AcpWorker()
            await worker.start()
        assert worker._client._sandbox_mode == "auto"

    @pytest.mark.parametrize(
        ("persisted", "expected"),
        [
            # The removed Kiro CLI id runs on KAS, and the default, an unknown or a
            # malformed value land on KAS too, which this pool reaches only through
            # the gateway: refused (None) here.
            (ACP_BACKEND_KIRO, None),
            (None, None),
            ("no-such-harness", None),
            (42, None),
            # claude's zero-tool session mounts no tool at all (empty
            # options.tools, strictMcpConfig, an empty wire array), so an
            # inherited ~/.claude pre-approval has nothing to run -- passes through.
            (ACP_BACKEND_CLAUDE, ACP_BACKEND_CLAUDE),
            # Selectable through the gate but outside this pool's zero-tool
            # allowlist -- codex is served by AcpRuntime, which carries no
            # zero-tool refusal -- so it is refused, as an unselectable value is.
            (ACP_BACKEND_CODEX, None),
            # Answers both capabilities _get_acp_backend checks:
            # honors_zero_tool_ban (AcpClient._deny_zero_tools refuses every
            # permission request on this backend's mirror) and
            # acp_client_spawnable -- passes through.
            (ACP_BACKEND_OPENCODE, ACP_BACKEND_OPENCODE),
            # pi has no mirror; its zero_tools is read beside its member mounts
            # from the same spec parse, and every pi tool call reaches
            # session/request_permission through the gate extension, so
            # _deny_zero_tools refuses it -- passes through.
            (ACP_BACKEND_PI, ACP_BACKEND_PI),
        ],
    )
    def test_acp_backend_goes_through_the_selection_gate(self, persisted, expected):
        agent = {} if persisted is None else {"acp_backend": persisted}
        if expected is None:
            with pytest.raises(KnowledgeHarnessUnavailable):
                _get_acp_backend({"agent": agent})
        else:
            assert _get_acp_backend({"agent": agent}) == expected

    @pytest.mark.asyncio
    async def test_start_passes_the_resolved_backend_to_client(self, tmp_path):
        """The resolved backend must reach ``AcpClient`` explicitly, not ride
        the client's own default -- the pool's zero-tool restriction has to be
        decided HERE, once, rather than re-derived at the spawn site."""
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"agent": {"acp_backend": ACP_BACKEND_CLAUDE}}))
        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            _real_client_without_io(),
            patch("kiro_crew.knowledge.llm_pool.AcpClient", wraps=AcpClient) as mk,
        ):
            worker = AcpWorker()
            await worker.start()
        assert mk.call_args.kwargs["acp_backend"] == ACP_BACKEND_CLAUDE
        assert worker._client.backend == ACP_BACKEND_CLAUDE

    @pytest.mark.asyncio
    async def test_start_passes_a_zero_tool_enforced_opencode_backend(self, tmp_path):
        """A configured ``opencode`` backend reaches ``AcpClient`` for this pool:
        ``AcpClient._deny_zero_tools`` refuses every permission request (MCP or
        native) on a mirrored session whose spec declares ``tools: []``, so the
        pool's zero-tool guarantee holds on opencode too -- both capabilities
        ``_get_acp_backend`` checks (``honors_zero_tool_ban``,
        ``acp_client_spawnable``) answer True for it."""
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"agent": {"acp_backend": ACP_BACKEND_OPENCODE}}))
        with patch("pathlib.Path.home", return_value=tmp_path), _real_client_without_io():
            worker = AcpWorker()
            await worker.start()
        assert worker._client.backend == ACP_BACKEND_OPENCODE

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "backend", [ACP_BACKEND_PI, ACP_BACKEND_OPENCODE, ACP_BACKEND_GOOSE, ACP_BACKEND_DEEPSEEK]
    )
    async def test_an_adapter_worker_carries_the_extraction_model_pin(self, tmp_path, backend):
        """None of these harnesses reads a spec of Crew's, so the knowledge model pin
        reaches the client explicitly, the model kiro-cli reads from the spec;
        without it extraction silently ran on the harness default."""
        with (
            patch("kiro_crew.knowledge.llm_pool._get_acp_backend", return_value=backend),
            patch(
                "kiro_crew.knowledge.llm_pool._knowledge_spec_model",
                return_value="local/extract-small",
            ),
            _real_client_without_io(),
        ):
            worker = AcpWorker()
            await worker.start()
        assert worker._client.backend == backend
        assert worker._client._model == "local/extract-small"

    @pytest.mark.parametrize(
        ("pin", "expected"),
        [
            ("local/extract-small", "local/extract-small"),
            (" local/x ", "local/x"),
            ("auto", None),
            ("", None),
        ],
    )
    def test_the_pin_is_the_installers_rule(self, pin, expected):
        from kiro_crew.knowledge.llm_pool import _knowledge_spec_model

        with patch("kiro_crew.agent.knowledge_agent_model", return_value=pin):
            assert _knowledge_spec_model() == expected

    def test_an_unreadable_pin_is_no_pin(self):
        from kiro_crew.knowledge.llm_pool import _knowledge_spec_model

        with patch("kiro_crew.agent.knowledge_agent_model", side_effect=OSError("boom")):
            assert _knowledge_spec_model() is None

    @pytest.mark.asyncio
    async def test_start_refuses_a_non_enforced_backend(self, tmp_path):
        """A configured ``codex`` backend must not reach ``AcpClient`` for this
        pool: codex carries no zero-tool refusal, so the worker refuses before any
        client is built."""
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"agent": {"acp_backend": ACP_BACKEND_CODEX}}))
        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            _real_client_without_io(),
            patch("kiro_crew.knowledge.llm_pool.AcpClient", wraps=AcpClient) as mk,
        ):
            worker = AcpWorker()
            with pytest.raises(KnowledgeHarnessUnavailable, match="codex"):
                await worker.start()
        mk.assert_not_called()
        assert worker._client is None

    def test_an_unsafe_backend_refusal_warns_once_naming_the_capability(self, caplog):
        """A configured backend that fails a capability check logs a warning
        naming the configured backend and which capability failed, and does so
        ONCE per backend per process -- this pool's workers are recreated
        often, so a warning on every ``start()`` would spam the log."""
        from kiro_crew.knowledge import llm_pool as llm_pool_mod

        llm_pool_mod._WARNED_UNSAFE_BACKENDS.clear()
        with caplog.at_level("WARNING", logger="kiro_crew.knowledge.llm_pool"):
            # codex fails honors_zero_tool_ban (AcpRuntime carries no zero-tool
            # refusal).
            with pytest.raises(KnowledgeHarnessUnavailable):
                _get_acp_backend({"agent": {"acp_backend": ACP_BACKEND_CODEX}})
            with pytest.raises(KnowledgeHarnessUnavailable):
                _get_acp_backend({"agent": {"acp_backend": ACP_BACKEND_CODEX}})
            # kas passes honors_zero_tool_ban (native) but fails
            # acp_client_spawnable (needs AcpRuntime, no arm in AcpClient._spawn).
            with pytest.raises(KnowledgeHarnessUnavailable):
                _get_acp_backend({"agent": {"acp_backend": ACP_BACKEND_KAS}})
        codex_records = [r for r in caplog.records if ACP_BACKEND_CODEX in r.getMessage()]
        kas_records = [r for r in caplog.records if ACP_BACKEND_KAS in r.getMessage()]
        assert len(codex_records) == 1, "codex fallback warned more than once"
        assert "honors_zero_tool_ban" in codex_records[0].getMessage()
        assert len(kas_records) == 1, "kas fallback warned more than once"
        assert "acp_client_spawnable" in kas_records[0].getMessage()

    @pytest.mark.parametrize("agent", [{}, {"acp_backend": ""}])
    def test_an_undeclared_backend_is_refused_without_warning(self, caplog, agent):
        """No declared ``agent.acp_backend`` resolves to the KAS default, which
        is not ``acp_client_spawnable``, so the pool refuses outside the gateway.
        The user chose nothing, so no WARNING names a backend they never configured; a
        later declared ``kas`` still warns once."""
        from kiro_crew.knowledge import llm_pool as llm_pool_mod

        llm_pool_mod._WARNED_UNSAFE_BACKENDS.clear()
        with caplog.at_level("WARNING", logger="kiro_crew.knowledge.llm_pool"):
            with pytest.raises(KnowledgeHarnessUnavailable):
                _get_acp_backend({"agent": agent})
            with pytest.raises(KnowledgeHarnessUnavailable):
                _get_acp_backend({})
        assert [
            r
            for r in caplog.records
            if r.name == "kiro_crew.knowledge.llm_pool" and r.levelname == "WARNING"
        ] == []

        with caplog.at_level("WARNING", logger="kiro_crew.knowledge.llm_pool"):
            with pytest.raises(KnowledgeHarnessUnavailable):
                _get_acp_backend({"agent": {"acp_backend": ACP_BACKEND_KAS}})
            with pytest.raises(KnowledgeHarnessUnavailable):
                _get_acp_backend({"agent": {"acp_backend": ACP_BACKEND_KAS}})
        kas_warnings = [
            r
            for r in caplog.records
            if r.levelname == "WARNING" and ACP_BACKEND_KAS in r.getMessage()
        ]
        assert len(kas_warnings) == 1

    @pytest.mark.asyncio
    async def test_the_default_backend_refuses_outside_the_gateway(self, tmp_path):
        """The default is KAS, which this pool reaches only through the gateway's
        session manager, and there is no Kiro CLI harness to fall back to."""
        with patch("pathlib.Path.home", return_value=tmp_path), _real_client_without_io():
            worker = AcpWorker()
            with pytest.raises(KnowledgeHarnessUnavailable):
                await worker.start()
        assert worker._client is None

    @pytest.mark.asyncio
    async def test_pool_worker_resolves_backend_through_get_acp_backend(self, tmp_path):
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"agent": {"acp_backend": ACP_BACKEND_CLAUDE}}))
        with patch("pathlib.Path.home", return_value=tmp_path), _real_client_without_io():
            pool = LLMPool(pool_size=1)
            await pool.start()
            backends = [w._client.backend for w in pool._workers]
            await pool.shutdown()
        assert backends == [ACP_BACKEND_CLAUDE]


# Tests: Pool start (mocked workers)


class TestLLMPoolStart:
    @pytest.mark.asyncio
    async def test_start_creates_workers(self, tmp_path):
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"agent": {"provider": "acp"}}')

        with patch("pathlib.Path.home", return_value=tmp_path):
            pool = LLMPool(pool_size=2)

            # Mock _create_worker to avoid spawning real processes
            workers_created = []

            async def _mock_create():
                w = FakeWorker(responses=["ok"])
                w._started = True
                workers_created.append(w)
                return w

            pool._create_worker = _mock_create  # type: ignore[assignment]
            await pool.start()

        assert pool._started is True
        assert len(pool._workers) == 2
        assert len(workers_created) == 2

    @pytest.mark.asyncio
    async def test_start_idempotent(self, tmp_path):
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"agent": {"provider": "acp"}}')

        with patch("pathlib.Path.home", return_value=tmp_path):
            pool = LLMPool(pool_size=1)
            call_count = 0

            async def _mock_create():
                nonlocal call_count
                call_count += 1
                w = FakeWorker()
                w._started = True
                return w

            pool._create_worker = _mock_create  # type: ignore[assignment]
            await pool.start()
            await pool.start()  # second call should no-op

        assert call_count == 1


# Tests: Context manager


class TestLLMPoolContextManager:
    @pytest.mark.asyncio
    async def test_async_context_manager(self, tmp_path):
        config = tmp_path / ".kirocrew" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"agent": {"provider": "acp"}}')

        with patch("pathlib.Path.home", return_value=tmp_path):
            pool = LLMPool(pool_size=1)

            async def _mock_create():
                w = FakeWorker(responses=["ctx"])
                w._started = True
                return w

            pool._create_worker = _mock_create  # type: ignore[assignment]

            async with pool as p:
                assert p._started is True
                result = await p.send("test")
                assert result == "ctx"

            assert p._started is False


# Tests: AcpWorker (mocked AcpClient)


class TestAcpWorker:
    @pytest.mark.asyncio
    async def test_send_message(self):
        mock_client = AsyncMock()
        mock_client.is_ready = True
        mock_client.send_message = AsyncMock(return_value="response")
        mock_client.is_process_alive = lambda: True

        worker = AcpWorker()
        worker._client = mock_client

        result = await worker.send_message("hello", timeout=30.0)
        assert result == "response"
        mock_client.send_message.assert_called_once_with("hello", timeout=30.0)

    @pytest.mark.asyncio
    async def test_is_alive_true(self):
        mock_client = AsyncMock()
        mock_client.is_process_alive = lambda: True

        worker = AcpWorker()
        worker._client = mock_client
        assert worker.is_alive() is True

    @pytest.mark.asyncio
    async def test_is_alive_false_no_client(self):
        worker = AcpWorker()
        assert worker.is_alive() is False

    @pytest.mark.asyncio
    async def test_shutdown(self):
        mock_client = AsyncMock()
        worker = AcpWorker()
        worker._client = mock_client

        await worker.shutdown()
        mock_client.shutdown.assert_called_once()
        assert worker._client is None

    @pytest.mark.asyncio
    async def test_start_shuts_down_stale_client_before_respawn(self, tmp_path):
        """A re-``start`` (e.g. ``send_message`` after a stalled handshake) must
        shut the previous client down before creating a new one, so the prior
        subprocess is not orphaned."""
        stale = AsyncMock()
        fresh = _zero_tool_client()
        fresh.is_ready = True
        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            patch("kiro_crew.knowledge.llm_pool.AcpClient", return_value=fresh),
        ):
            worker = AcpWorker(acp_backend=ACP_BACKEND_CLAUDE)
            worker._client = stale
            await worker.start()
        stale.shutdown.assert_called_once()
        assert worker._client is fresh

    @pytest.mark.asyncio
    async def test_start_swallows_stale_shutdown_error(self, tmp_path):
        """A failure shutting the stale client down must not abort the respawn."""
        stale = AsyncMock()
        stale.shutdown.side_effect = RuntimeError("boom")
        fresh = _zero_tool_client()
        fresh.is_ready = True
        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            patch("kiro_crew.knowledge.llm_pool.AcpClient", return_value=fresh),
        ):
            worker = AcpWorker(acp_backend=ACP_BACKEND_CLAUDE)
            worker._client = stale
            await worker.start()
        assert worker._client is fresh

    @pytest.mark.asyncio
    async def test_start_registers_pid_shutdown_unregisters(self, tmp_path):
        """AcpWorker must shield its live harness PID from the gateway orphan
        sweep (register on start, unregister on shutdown) — otherwise a busy
        knowledge worker is SIGKILLed mid-task as a false orphan ("ACP process
        exited (code=1)")."""
        fresh = _zero_tool_client()
        fresh.is_ready = True
        fresh._pid = 7777
        registered: list[int] = []
        unregistered: list[int] = []
        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            patch("kiro_crew.knowledge.llm_pool.AcpClient", return_value=fresh),
            patch(
                "kiro_crew.knowledge.llm_pool.register_protected_pid",
                side_effect=registered.append,
            ),
            patch(
                "kiro_crew.knowledge.llm_pool.unregister_protected_pid",
                side_effect=unregistered.append,
            ),
        ):
            worker = AcpWorker(acp_backend=ACP_BACKEND_CLAUDE)
            await worker.start()
            assert registered == [7777], "worker did not shield its PID on start"
            await worker.shutdown()
            assert unregistered == [7777], "worker did not release its PID on shutdown"

    @pytest.mark.asyncio
    async def test_respawn_reshields_new_pid(self, tmp_path):
        """A re-``start`` (respawn under a new PID) must release the old PID's
        shield and register the new one, so a dead PID is never left shielded."""
        first = _zero_tool_client()
        first.is_ready = True
        first._pid = 100
        second = _zero_tool_client()
        second.is_ready = True
        second._pid = 200
        registered: list[int] = []
        unregistered: list[int] = []
        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            patch("kiro_crew.knowledge.llm_pool.AcpClient", side_effect=[first, second]),
            patch(
                "kiro_crew.knowledge.llm_pool.register_protected_pid",
                side_effect=registered.append,
            ),
            patch(
                "kiro_crew.knowledge.llm_pool.unregister_protected_pid",
                side_effect=unregistered.append,
            ),
        ):
            worker = AcpWorker(acp_backend=ACP_BACKEND_CLAUDE)
            await worker.start()  # register 100
            await worker.start()  # stale-drop: unregister 100, then register 200
        assert registered == [100, 200]
        assert unregistered == [100]


class TestAcpWorkerZeroToolConfirmation:
    """``start()`` requires the CONSUMED projection to confirm the zero-tool
    spec on the harness it spawns, and refuses before any prompt is sent when
    it doesn't."""

    @pytest.mark.asyncio
    async def test_unconfirmed_opencode_refuses_and_warns(self, tmp_path, caplog):
        """An unconfirmed zero-tool spec shuts the client down before any prompt,
        and nothing starts in its place: there is no Kiro CLI harness to restart on."""
        from kiro_crew.knowledge import llm_pool as llm_pool_mod

        llm_pool_mod._WARNED_UNSAFE_BACKENDS.clear()
        first = _zero_tool_client()
        first.is_ready = True
        first.backend = ACP_BACKEND_OPENCODE
        first.spec_zero_tools = False
        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            patch("kiro_crew.knowledge.llm_pool.AcpClient", side_effect=[first]) as mk,
            caplog.at_level("WARNING", logger="kiro_crew.knowledge.llm_pool"),
        ):
            worker = AcpWorker(acp_backend=ACP_BACKEND_OPENCODE)
            with pytest.raises(KnowledgeHarnessUnavailable, match="zero-tool spec"):
                await worker.send_message("untrusted document text")
        assert mk.call_count == 1
        first.shutdown.assert_awaited_once()
        first.send_message.assert_not_awaited()
        assert worker._client is None
        assert any("did not confirm the zero-tool spec" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_unconfirmed_opencode_refusal_survives_a_failing_shutdown(self, tmp_path):
        first = _zero_tool_client()
        first.is_ready = True
        first.backend = ACP_BACKEND_OPENCODE
        first.spec_zero_tools = False
        first.shutdown.side_effect = RuntimeError("shutdown failed")
        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            patch("kiro_crew.knowledge.llm_pool.AcpClient", side_effect=[first]),
        ):
            worker = AcpWorker(acp_backend=ACP_BACKEND_OPENCODE)
            with pytest.raises(KnowledgeHarnessUnavailable):
                await worker.start()
        first.shutdown.assert_awaited_once()
        assert worker._client is None

    @pytest.mark.asyncio
    async def test_confirmed_opencode_stays_on_opencode_no_warning(self, tmp_path, caplog):
        from kiro_crew.knowledge import llm_pool as llm_pool_mod

        llm_pool_mod._WARNED_UNSAFE_BACKENDS.clear()
        client = _zero_tool_client()
        client.is_ready = True
        client.backend = ACP_BACKEND_OPENCODE
        client.spec_zero_tools = True
        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            patch("kiro_crew.knowledge.llm_pool.AcpClient", return_value=client) as mk,
            caplog.at_level("WARNING", logger="kiro_crew.knowledge.llm_pool"),
        ):
            worker = AcpWorker(acp_backend=ACP_BACKEND_OPENCODE)
            await worker.start()
        assert mk.call_count == 1
        assert worker._client is client
        assert worker._acp_backend == ACP_BACKEND_OPENCODE
        assert not any(
            "did not confirm the zero-tool spec" in r.getMessage() for r in caplog.records
        )

    @pytest.mark.asyncio
    async def test_a_kiro_cli_worker_handed_in_refuses_before_any_client(self, tmp_path):
        """A worker that holds the removed Kiro CLI id (a restart, or a caller that
        hands one in) starts nothing."""
        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            patch("kiro_crew.knowledge.llm_pool.AcpClient") as mk,
        ):
            worker = AcpWorker(acp_backend=ACP_BACKEND_KIRO)
            with pytest.raises(KnowledgeHarnessUnavailable, match="Kiro CLI harness was removed"):
                await worker.start()
        mk.assert_not_called()
        assert worker._client is None

    @pytest.mark.asyncio
    async def test_confirmed_opencode_does_not_reread_the_spec(self, tmp_path):
        client = _zero_tool_client(spec_declares_zero_tools=False)
        client.is_ready = True
        client.backend = ACP_BACKEND_OPENCODE
        client.spec_zero_tools = True
        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            patch("kiro_crew.knowledge.llm_pool.AcpClient", return_value=client),
        ):
            worker = AcpWorker(acp_backend=ACP_BACKEND_OPENCODE)
            await worker.start()
        client.effective_spec_declares_zero_tools.assert_not_called()
        client.authored_spec_declares_zero_tools.assert_not_called()
        assert worker._client is client

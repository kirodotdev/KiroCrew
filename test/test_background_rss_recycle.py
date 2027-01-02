"""The background session is bounded by resident memory, not only by context.

Context percent and the prompt-count backstop are both reached by a busy
session, not by a fat one: background turns are tiny text prompts, so a
transcript of oversized records drives the runtime past
``session.watchdog_rss_max_mb`` long before either criterion fires. The RSS
sweep in ``session_cleanup`` skips persistent keys and the background key is
one, so ``recycle_background`` is the only place that reading is taken. These
cases pin it: a runtime that grows over the ceiling is recycled, one that
starts over it is held at its own footprint, the ``0`` disable, and an
unreadable tree falling through to the other two criteria.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import _BG_BLIND_RECYCLE_PROMPTS, BACKGROUND_KEY, SessionManager
from kiro_crew.session_background import BACKGROUND_RSS_FALLBACK_MB
from kiro_crew.session_cleanup import SessionCleanup
from kiro_crew.session_rss_rebound import RSS_FOOTPRINT_SETTLE_TICKS, RSS_SETTLE_SECS

_CEILING_MB = 1536
_BG_PID = 4242
#: A claude background runtime with about twenty MCP servers, right after spawn.
_MCP_TREE_MB = 3700


@pytest.fixture
def cfg():
    c = KiroCrewConfig()
    c.session.timeout_secs = 2
    c.session.watchdog_rss_max_mb = _CEILING_MB
    return c


async def _empty_provider_stream(_command: str):
    """An empty async iterator for provider methods consumed by ``async for``."""
    if False:  # pragma: no cover - establishes the async-generator protocol
        yield None


def _mock_provider_factory():
    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        m = AsyncMock()
        m.start = AsyncMock()
        m.shutdown = AsyncMock()
        m.is_process_alive = lambda: True
        # Well under the 70% threshold: these cases are about the RSS criterion,
        # so the two existing ones stay silent unless a case arms them.
        m.context_usage_pct = lambda: 3.0
        m.context_usage_unknown = lambda: False
        m.context_window_tokens = lambda: 0
        m.has_active_turn = lambda: False
        m.runtime_info = lambda: (None, None)
        m.stream_command = MagicMock(side_effect=_empty_provider_stream)
        # get_pid reads provider.client._pid; an AsyncMock hands back a Mock
        # there, which is neither a pid nor None.
        m.client._pid = _BG_PID
        return m

    return factory


async def _started_manager(cfg):
    mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
    await mgr.start_pool()
    # The background session starts on first use; these tests act on a live one.
    await mgr._ensure_background()
    return mgr


async def _reading(mgr, rss):
    """One background turn ends with the tree at *rss* MiB."""
    with patch("kiro_crew.session.get_session_rss_mb", return_value=rss):
        await mgr.recycle_background()


def _age_first_reading(mgr, secs, pid=_BG_PID):
    """Move the runtime's first reading *secs* into the past."""
    footprints = mgr._background_runtime.state.rss_footprints
    footprints[pid] = footprints[pid]._replace(seen_at=footprints[pid].seen_at - secs)


async def _settled_at(mgr, rss):
    """Two readings at *rss* MiB, far enough apart that the second is the footprint."""
    await _reading(mgr, rss)
    _age_first_reading(mgr, RSS_SETTLE_SECS)
    await _reading(mgr, rss)


class TestARuntimeThatGrowsOverTheCeilingIsRecycled:
    """A runtime read under ``session.watchdog_rss_max_mb`` is recycled once over it."""

    @pytest.mark.asyncio
    async def test_a_tree_that_grew_over_the_ceiling_recycles_and_names_the_rss_reason(
        self, cfg, caplog
    ):
        """The 1.9 GB reading from the report, against a 1536 MB ceiling."""
        mgr = await _started_manager(cfg)
        provider = mgr._sessions[BACKGROUND_KEY].provider
        await _settled_at(mgr, 700)
        provider.shutdown.assert_not_awaited()

        with caplog.at_level("INFO", logger="kiro_crew.session"):
            await _reading(mgr, 1890)

        provider.shutdown.assert_awaited_once()
        assert mgr._sessions[BACKGROUND_KEY].provider is not provider
        assert mgr._sessions[BACKGROUND_KEY].prompt_count == 0
        assert f"tree rss=1890MB exceeds {_CEILING_MB}MB" in caplog.text
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_a_tree_at_the_ceiling_keeps_the_session(self, cfg):
        """Over the ceiling recycles, as for a chat session; at it does not."""
        mgr = await _started_manager(cfg)
        provider = mgr._sessions[BACKGROUND_KEY].provider
        await _settled_at(mgr, 700)

        await _reading(mgr, _CEILING_MB)

        provider.shutdown.assert_not_awaited()
        assert mgr._sessions[BACKGROUND_KEY].provider is provider
        assert mgr._sessions[BACKGROUND_KEY].prompt_count == 3
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_a_crossing_long_after_a_first_reading_under_the_ceiling_recycles(self, cfg):
        """Read under the ceiling, then over it past the start-up window: growth."""
        mgr = await _started_manager(cfg)
        provider = mgr._sessions[BACKGROUND_KEY].provider
        await _reading(mgr, 700)
        _age_first_reading(
            mgr, RSS_FOOTPRINT_SETTLE_TICKS * SessionCleanup.MAX_TICK_INTERVAL_SECS + 1
        )

        await _reading(mgr, 1890)

        provider.shutdown.assert_awaited_once()
        await mgr.close_all()


class TestARuntimeThatStartsOverTheCeilingIsHeld:
    """A harness that launches the user's MCP servers starts over the ceiling.

    Recycling it buys the same tree with a cold conversation, which is how the
    background runtime came to be recycled after every turn.
    """

    @pytest.mark.asyncio
    async def test_it_survives_turn_after_turn_at_its_own_size(self, cfg, caplog):
        mgr = await _started_manager(cfg)
        provider = mgr._sessions[BACKGROUND_KEY].provider

        with caplog.at_level("WARNING", logger="kiro_crew.session"):
            await _settled_at(mgr, _MCP_TREE_MB)
            for _ in range(5):
                await _reading(mgr, _MCP_TREE_MB + 150)

        provider.shutdown.assert_not_awaited()
        assert mgr._sessions[BACKGROUND_KEY].provider is provider
        assert mgr._sessions[BACKGROUND_KEY].prompt_count == 7
        assert f"settled above {_CEILING_MB}MB" in caplog.text
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_readings_while_its_servers_start_take_no_footprint(self, cfg):
        """Turns seconds apart: a footprint taken at 1.6 GB would recycle the
        runtime at 3.2 GB, on its way to its real size."""
        mgr = await _started_manager(cfg)
        provider = mgr._sessions[BACKGROUND_KEY].provider
        footprints = mgr._background_runtime.state.rss_footprints

        await _reading(mgr, 1600)
        await _reading(mgr, 2400)
        assert not footprints[_BG_PID].settled
        _age_first_reading(mgr, RSS_SETTLE_SECS)
        await _reading(mgr, _MCP_TREE_MB)

        assert footprints[_BG_PID].held_mb == _MCP_TREE_MB
        provider.shutdown.assert_not_awaited()
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_it_is_recycled_once_it_passes_twice_its_footprint(self, cfg, caplog):
        mgr = await _started_manager(cfg)
        provider = mgr._sessions[BACKGROUND_KEY].provider
        await _settled_at(mgr, _MCP_TREE_MB)

        await _reading(mgr, 2 * _MCP_TREE_MB)
        provider.shutdown.assert_not_awaited()
        with caplog.at_level("INFO", logger="kiro_crew.session"):
            await _reading(mgr, 2 * _MCP_TREE_MB + 1)

        provider.shutdown.assert_awaited_once()
        assert f"tree rss={2 * _MCP_TREE_MB + 1}MB exceeds {_CEILING_MB}MB" in caplog.text
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_its_replacement_takes_its_own_footprint(self, cfg):
        """The replacement is a new process: it is not judged as a rebound."""
        mgr = await _started_manager(cfg)
        await _settled_at(mgr, _MCP_TREE_MB)
        await _reading(mgr, 2 * _MCP_TREE_MB + 1)
        replacement = mgr._sessions[BACKGROUND_KEY].provider
        replacement.client._pid = _BG_PID + 1
        state = mgr._background_runtime.state

        await _reading(mgr, _MCP_TREE_MB)
        _age_first_reading(mgr, RSS_SETTLE_SECS, pid=_BG_PID + 1)
        for _ in range(3):
            await _reading(mgr, _MCP_TREE_MB)

        assert list(state.rss_footprints) == [_BG_PID + 1]
        assert state.rss_footprints[_BG_PID + 1].held_mb == _MCP_TREE_MB
        assert state.rss_recycled == {}
        replacement.shutdown.assert_not_awaited()
        await mgr.close_all()


class TestAReusedNumberHasNoHistory:
    @pytest.mark.parametrize(
        ("recorded", "recycled"),
        [
            pytest.param("first", True, id="same-process"),
            pytest.param("second", False, id="another-process"),
            pytest.param(None, True, id="unknown"),
        ],
    )
    @pytest.mark.asyncio
    async def test_the_history_of_an_earlier_process_judges_no_other(self, cfg, recorded, recycled):
        mgr = await _started_manager(cfg)
        provider = mgr._sessions[BACKGROUND_KEY].provider
        provider.client._start_time = "first"
        await _settled_at(mgr, 700)
        provider.client._start_time = recorded

        await _reading(mgr, 1890)

        assert provider.shutdown.await_count == recycled
        await mgr.close_all()


class TestZeroFallsBackToTheBackgroundCeiling:
    """``session.watchdog_rss_max_mb = 0`` turns the chat-session sweep off, but
    the background runtime keeps ``BACKGROUND_RSS_FALLBACK_MB``."""

    @pytest.mark.asyncio
    async def test_zero_still_recycles_a_tree_that_grew_over_the_fallback(self, cfg, caplog):
        cfg.session.watchdog_rss_max_mb = 0
        mgr = await _started_manager(cfg)
        provider = mgr._sessions[BACKGROUND_KEY].provider
        await _settled_at(mgr, 700)

        with caplog.at_level("INFO", logger="kiro_crew.session"):
            await _reading(mgr, 1890)

        provider.shutdown.assert_awaited_once()
        assert f"tree rss=1890MB exceeds {BACKGROUND_RSS_FALLBACK_MB}MB" in caplog.text
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_zero_leaves_a_tree_under_the_fallback_alone(self, cfg):
        cfg.session.watchdog_rss_max_mb = 0
        mgr = await _started_manager(cfg)
        provider = mgr._sessions[BACKGROUND_KEY].provider
        await _settled_at(mgr, 700)

        await _reading(mgr, BACKGROUND_RSS_FALLBACK_MB - 1)

        provider.shutdown.assert_not_awaited()
        assert mgr._sessions[BACKGROUND_KEY].provider is provider
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_the_shipped_default_keeps_the_lower_background_ceiling(self, caplog):
        """The chat-session default sits above the background fallback; the
        background runtime still recycles at the fallback."""
        cfg = KiroCrewConfig()
        cfg.session.timeout_secs = 2
        assert cfg.session.watchdog_rss_max_mb > BACKGROUND_RSS_FALLBACK_MB
        mgr = await _started_manager(cfg)
        provider = mgr._sessions[BACKGROUND_KEY].provider
        await _settled_at(mgr, 700)

        with caplog.at_level("INFO", logger="kiro_crew.session"):
            await _reading(mgr, 1890)

        provider.shutdown.assert_awaited_once()
        assert f"tree rss=1890MB exceeds {BACKGROUND_RSS_FALLBACK_MB}MB" in caplog.text
        await mgr.close_all()


class TestAnUnreadableTreeFallsThrough:
    """No reading is not a reading of zero, and it is not an error either."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("unreadable", [None, 0])
    async def test_no_reading_leaves_the_session_alone_and_notes_nothing(self, cfg, unreadable):
        """``0`` is what a host that cannot measure the tree reports."""
        mgr = await _started_manager(cfg)
        provider = mgr._sessions[BACKGROUND_KEY].provider

        await _reading(mgr, unreadable)

        provider.shutdown.assert_not_awaited()
        assert mgr._sessions[BACKGROUND_KEY].provider is provider
        assert mgr._background_runtime.state.rss_footprints == {}
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_none_still_lets_the_prompt_backstop_recycle(self, cfg, caplog):
        """The existing criteria decide the turn on their own."""
        mgr = await _started_manager(cfg)
        provider = mgr._sessions[BACKGROUND_KEY].provider
        mgr._sessions[BACKGROUND_KEY].prompt_count = _BG_BLIND_RECYCLE_PROMPTS - 1

        with caplog.at_level("INFO", logger="kiro_crew.session"):
            await _reading(mgr, None)

        provider.shutdown.assert_awaited_once()
        assert f"blind ({_BG_BLIND_RECYCLE_PROMPTS} prompts" in caplog.text
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_a_raising_reader_leaves_the_session_alone(self, cfg):
        """A /proc read that throws must not take the background turn down."""
        mgr = await _started_manager(cfg)
        provider = mgr._sessions[BACKGROUND_KEY].provider

        with patch("kiro_crew.session.get_session_rss_mb", side_effect=OSError("boom")):
            await mgr.recycle_background()

        provider.shutdown.assert_not_awaited()
        assert mgr._sessions[BACKGROUND_KEY].provider is provider
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_no_pid_reads_no_tree(self, cfg):
        """A provider with no host pid has no tree to measure."""
        mgr = await _started_manager(cfg)
        provider = mgr._sessions[BACKGROUND_KEY].provider

        with patch.object(SessionManager, "get_pid", return_value=None):
            with patch("kiro_crew.session.get_session_rss_mb", return_value=99_999) as measure:
                await mgr.recycle_background()

        assert mgr._sessions[BACKGROUND_KEY].provider is provider
        measure.assert_not_called()
        provider.shutdown.assert_not_awaited()
        await mgr.close_all()


@pytest.mark.parametrize("verb", ["reset", "remove"])
@pytest.mark.asyncio
async def test_a_teardown_while_the_recycle_holds_the_permit_does_not_over_release_it(cfg, verb):
    """A teardown that pops the background session while ``recycle_background``
    holds its permit records the recycle as the holder and hands the permit on.
    The recycle's own release must then be absorbed, not raise
    ``ValueError: BoundedSemaphore released too many times``."""
    mgr = await _started_manager(cfg)
    popped = mgr._sessions[BACKGROUND_KEY]
    await _settled_at(mgr, 700)
    base_factory = mgr._provider_factory

    def factory(*args, **kwargs):
        replacement = base_factory(*args, **kwargs)

        async def _start() -> None:
            # The recycle holds the permit here; tear the entry down under it.
            await getattr(mgr, verb)(BACKGROUND_KEY)

        replacement.start = AsyncMock(side_effect=_start)
        return replacement

    mgr._provider_factory = factory
    try:
        await _reading(mgr, 1890)
        assert BACKGROUND_KEY not in mgr._sessions
        assert not popped.semaphore.locked()
    finally:
        await mgr.close_all()

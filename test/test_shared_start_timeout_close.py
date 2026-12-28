"""A session start that timed out on a shared engine closes that engine to joins.

A SIGSTOPped shared engine with 8 tenants mid-turn: the timed-out session's resume
took it back. A 10th session's
``session/new`` timed out after 90 s; its cleanup released one lease of ten, sent
no signal, and left the engine open, so the session's resume took the same engine
back by its sticky placement and timed out again. Each test names the change that
turns it red:

* the resumed session and any other start found another engine, the tenant keeps
  its lease and nothing is killed -- drop the ``timed_out`` arm of
  ``chat_share_fabric._close_poisoned``;
* a founder's timeout with co-tenants closes the engine too, they keep their leases
  and nothing is killed -- put back ``if not joined:`` in ``_close_poisoned``;
* a sole holder's timeout still kills its engine (the last-lease path);
* a failure that is not a timed-out start leaves the engine open, as before;
* chats that met an engine with the organization's settings unread each start once more,
  on another engine -- drop the ``unread`` arm, or the mark in ``abandon``;
* the close line names its cause: ``a start timed out`` or ``<server> failed MCP init``;
* the start path's log line says what it did: ``leaving the shared runtime`` for a
  shared start, ``killing the runtime`` (main's words) for an unshared one.
"""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runtime_sharing_helpers import confirming, make_placement
from test_chat_runtime_sharing import spawner
from test_chat_runtime_sharing_cleanup import _PlacedRuntime, fresh_table_fixture  # noqa: F401
from test_failed_start_keeps_runtime import _kiro_provider, _runtime

from kiro_crew.acp.runtime import AcpRequestTimeout, AcpRuntimeError
from kiro_crew.acp.runtime_session_create import AcpSessionStartTimeout
from kiro_crew.acp.session_handle_mcp import KasGovernanceOffError
from kiro_crew.acp.session_handle_runtime_contract import AcpFrameTooLarge
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV, runtime_fabric_on

#: The head's sharing rules are the runtime fabric's; main's preview answer is
#: pinned by main's own copy of these tests (Guard 3).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_OK = ("gen-1", "acct-A", "auto", False, True)
_FOUNDER = "dashboard:chat-1-1790000000"
_JOINER = "dashboard:chat-2-1790000000"
_OTHER = "dashboard:chat-3-1790000000"


def _new_timeout() -> AcpSessionStartTimeout:
    return AcpSessionStartTimeout("Request session/new timed out after 90s", collector=None)


def _load_timeout() -> AcpRequestTimeout:
    # The replacement ``_session_start_stalled`` raises for a session/load.
    exc = AcpRequestTimeout("Request session/load timed out after 90s (no MCP reports)")
    exc.session_start_failed = True
    return exc


def _settings_unread() -> KasGovernanceOffError:
    return KasGovernanceOffError("Kiro could not read your organization's MCP settings")


def _placement(session_key: str):
    p = make_placement(session_key=session_key)
    p._read_confirmation = confirming(_OK)
    return p


#: The close is the fabric's (``chat_share_fabric._close_poisoned``); with the fabric off a
#: stored preview runs main's placement, which has none (main's own tests pin it).
@pytest.fixture(params=["1"], ids=["fabric-on"])
def fabric(request, monkeypatch):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, request.param)
    assert runtime_fabric_on() is (request.param == "1")
    return request.param == "1"


@pytest.mark.parametrize("failure", [_new_timeout, _load_timeout], ids=["new", "load"])
def test_a_timed_out_join_closes_the_engine_and_the_resume_founds_another(
    fresh_table, fabric, failure
):
    stopped = _PlacedRuntime(pid=7011, backend=ACP_BACKEND_KAS)
    fresh = _PlacedRuntime(pid=7586, backend=ACP_BACKEND_KAS)
    spawn = spawner(stopped, fresh)

    async def scenario():
        founder, joiner = _placement(_FOUNDER), _placement(_JOINER)
        await founder.place(spawn)
        assert await joiner.place(spawn) is stopped and joiner.joined
        await joiner.abandon(stopped, "sess-joiner", failure())
        resumed = _placement(_JOINER)
        other = _placement(_OTHER)
        return await resumed.place(spawn), await other.place(spawn)

    resumed_on, other_on = asyncio.run(scenario())
    assert resumed_on is fresh, "the timed-out session was seated on the engine again"
    assert other_on is fresh, "another start was seated on the closed engine"
    assert stopped.kills == [] and stopped.evicted == ["sess-joiner"]
    assert fresh_table.leases_on_runtime(stopped) == 1, "the tenant lost its lease"


def test_a_second_joiner_timing_out_on_the_closed_engine_kills_nothing(fresh_table, fabric):
    rt = _PlacedRuntime(pid=7011, backend=ACP_BACKEND_KAS)
    spawn = spawner(rt)

    async def scenario():
        founder, first, second = _placement(_FOUNDER), _placement(_JOINER), _placement(_OTHER)
        for p in (founder, first, second):
            await p.place(spawn)
        await first.abandon(rt, "sess-1", _new_timeout())
        await second.abandon(rt, "sess-2", _new_timeout())

    asyncio.run(scenario())
    assert rt.kills == []
    assert fresh_table.leases_on_runtime(rt) == 1


def test_a_timed_out_sole_holder_still_kills_its_engine(fresh_table, fabric):
    rt = _PlacedRuntime(pid=7011, backend=ACP_BACKEND_KAS)

    async def scenario():
        only = _placement(_FOUNDER)
        await only.place(spawner(rt))
        await only.abandon(rt, None, _new_timeout())

    asyncio.run(scenario())
    assert rt.kills == ["failed session setup cleanup (last holder)"]


def test_a_founders_timeout_with_cotenants_closes_the_engine_and_kills_nothing(fresh_table, fabric):
    rt = _PlacedRuntime(pid=7011, backend=ACP_BACKEND_KAS)
    fresh = _PlacedRuntime(pid=7586, backend=ACP_BACKEND_KAS)
    spawn = spawner(rt, fresh)

    async def scenario():
        founder, first, second = _placement(_FOUNDER), _placement(_JOINER), _placement(_OTHER)
        for p in (founder, first, second):
            assert await p.place(spawn) is rt
        await founder.abandon(rt, "sess-founder", _new_timeout())
        return await _placement("dashboard:chat-4-1790000000").place(spawn)

    assert asyncio.run(scenario()) is fresh, "the next start was seated on the closed engine"
    assert rt.kills == []
    assert fresh_table.leases_on_runtime(rt) == 2, "a co-tenant lost its lease"


def test_chats_on_an_engine_with_the_settings_unread_each_start_again_elsewhere(
    fresh_table, fabric
):
    """The engine reads them once, at its start. While others are on it, main's mark on the
    failure says that a new start meets the same engine; closed, it does not."""
    unread = _PlacedRuntime(pid=7011, backend=ACP_BACKEND_KAS)
    fresh = _PlacedRuntime(pid=7586, backend=ACP_BACKEND_KAS)
    spawn = spawner(unread, fresh)
    keys = (_FOUNDER, _JOINER, _OTHER)
    failures = [_settings_unread() for _ in keys]

    async def scenario():
        placed = [_placement(key) for key in keys]
        for p in placed:
            assert await p.place(spawn) is unread
        again = []
        for key, p, failure in zip(keys, placed, failures):
            await p.abandon(unread, f"sess-{key}", failure)
            again.append(await _placement(key).place(spawn))
        return again

    assert asyncio.run(scenario()) == [fresh] * 3
    assert [f.new_start_reads_again for f in failures] == [True] * 3
    assert unread.kills == ["failed session setup cleanup (last holder)"]


_MCP_FAILURE = "KAS managed MCP initialization failed: kirocrew-core: failed (401 Unauthorized)"


@pytest.mark.parametrize(
    "failure,words",
    [
        (_new_timeout, "after a start timed out"),
        (lambda: AcpRuntimeError(_MCP_FAILURE), "after kirocrew-core failed MCP init"),
        (_settings_unread, "after it could not read the organization's settings"),
    ],
    ids=["timeout", "mcp-init", "settings-unread"],
)
def test_the_close_line_names_its_cause(fresh_table, fabric, failure, words, monkeypatch, caplog):
    import kiro_crew.providers.chat_share as share_mod
    from kiro_crew.providers import chat_share_fabric as share_fabric

    monkeypatch.setattr(share_fabric, "_FRESH_MCP_FAILURES", {})
    rt = _PlacedRuntime(pid=7011, backend=ACP_BACKEND_KAS)
    spawn = spawner(rt)

    async def scenario():
        founder, joiner = _placement(_FOUNDER), _placement(_JOINER)
        await founder.place(spawn)
        await joiner.place(spawn)
        await joiner.abandon(rt, "sess-joiner", failure())

    with caplog.at_level(logging.WARNING, logger=share_mod.__name__):
        asyncio.run(scenario())
    lines = [r.getMessage() for r in caplog.records if "to joins after" in r.getMessage()]
    assert lines == [f"chat runtime sharing: closed PID 7011 to joins {words}"]


@pytest.mark.parametrize(
    "failure,reason",
    [
        (_new_timeout, "start_timeout"),
        (lambda: AcpRuntimeError(_MCP_FAILURE), "mcp_init"),
        (_settings_unread, "settings_unread"),
    ],
    ids=["timeout", "mcp-init", "settings-unread"],
)
def test_the_close_counts_once_as_a_reclaim_with_its_cause(
    fresh_table, fabric, failure, reason, monkeypatch
):
    """Each drain close counts in ``chat_runtime_share.reclaimed`` under its own reason,
    as the RSS, age and unconfirmed-close drains do; a second joiner failing on the
    engine already closed counts nothing."""
    from kiro_crew.metrics import chat_runtime_share as crs
    from kiro_crew.providers import chat_share_fabric as share_fabric

    monkeypatch.setattr(share_fabric, "_FRESH_MCP_FAILURES", {})
    counted: list[dict] = []
    monkeypatch.setattr(
        crs,
        "emit_counter",
        lambda name, attrs: counted.append(attrs) if name == crs.RECLAIMED else None,
    )
    rt = _PlacedRuntime(pid=7011, backend=ACP_BACKEND_KAS)
    spawn = spawner(rt)

    async def scenario():
        founder, first, second = _placement(_FOUNDER), _placement(_JOINER), _placement(_OTHER)
        for p in (founder, first, second):
            await p.place(spawn)
        await first.abandon(rt, "sess-1", failure())
        await second.abandon(rt, "sess-2", failure())

    asyncio.run(scenario())
    assert counted == [{"reason": reason}]


def _frame_too_large() -> Exception:
    exc = AcpFrameTooLarge("session/new reply dropped as oversize")
    exc.session_start_failed = True
    return exc


@pytest.mark.parametrize(
    "failure",
    [
        lambda: AcpRuntimeError("session/new timed out"),
        lambda: AcpRequestTimeout("session/set_mode timed out"),
        _frame_too_large,
        lambda: None,
    ],
    ids=["text-only", "unmarked-timeout", "frame-too-large", "no-error"],
)
def test_a_failure_that_is_not_a_timed_out_start_leaves_the_engine_open(
    fresh_table, fabric, failure
):
    rt = _PlacedRuntime(pid=7011, backend=ACP_BACKEND_KAS)
    spawn = spawner(rt)

    async def scenario():
        founder, joiner = _placement(_FOUNDER), _placement(_JOINER)
        await founder.place(spawn)
        await joiner.place(spawn)
        await joiner.abandon(rt, "sess-joiner", failure())
        return await _placement(_JOINER).place(spawn)

    assert asyncio.run(scenario()) is rt
    assert rt.kills == []


@pytest.mark.asyncio
async def test_an_unshared_failed_start_keeps_mains_words(monkeypatch, caplog):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    assert runtime_fabric_on() is False
    provider = _kiro_provider()
    rt = _runtime(AsyncMock())
    with (
        patch("kiro_crew.providers.acp.AcpRuntime", return_value=rt),
        patch("kiro_crew.providers.acp.AcpSessionProvider"),
        caplog.at_level(logging.WARNING, logger="kiro_crew.providers.acp"),
    ):
        with pytest.raises(TimeoutError):
            await provider._start_kiro_runtime()
    lines = [r.getMessage() for r in caplog.records if "session setup failed" in r.getMessage()]
    assert len(lines) == 1 and lines[0].endswith("; killing the runtime")
    rt.kill.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_shared_failed_start_says_it_leaves_the_runtime(monkeypatch, caplog):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    assert runtime_fabric_on() is True
    provider = _kiro_provider()
    rt = _runtime(AsyncMock())
    share = MagicMock(lease="lease-1", joined=True, leases_on_runtime=10)
    share.place = AsyncMock(return_value=rt)
    share.abandon = AsyncMock()
    with (
        patch(
            "kiro_crew.providers.chat_share_fabric.resolve_chat_share",
            AsyncMock(return_value=share),
        ),
        patch("kiro_crew.providers.acp.AcpSessionProvider"),
        caplog.at_level(logging.WARNING, logger="kiro_crew.providers.acp"),
    ):
        with pytest.raises(TimeoutError):
            await provider._start_kiro_runtime()
    lines = [r.getMessage() for r in caplog.records if "session setup failed" in r.getMessage()]
    assert len(lines) == 1 and lines[0].endswith("; leaving the shared runtime")
    share.abandon.assert_awaited_once()
    rt.kill.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("fabric", ["0", "1"], ids=["off", "on"])
async def test_a_start_takes_the_placement_its_arm_choice_resolved(monkeypatch, fabric):
    """Each switch side's own placement class is taken, so the start resolves no second one."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, fabric)
    provider = _kiro_provider()
    share = make_placement(cap=10)
    share.place = AsyncMock(side_effect=_SessionUp)
    provider._prejoined_chat_share = share
    again = AsyncMock(side_effect=AssertionError("resolved a second placement"))
    with patch("kiro_crew.providers.chat_share.resolve_chat_share", again):
        with pytest.raises(_SessionUp):
            await provider._start_kiro_runtime()
    share.place.assert_awaited_once()
    assert provider._prejoined_chat_share is None


class _SessionUp(Exception):
    """Raised where the start builds its provider: the session is up by then."""


@pytest.mark.asyncio
async def test_a_shared_start_that_comes_up_marks_its_lease_on_the_gates_table(monkeypatch):
    from test_chat_runtime_sharing import a_key

    import kiro_crew.runtime_ownership as ro

    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    ro._reset_for_tests()
    table = ro.table()
    assert table is not ro.RUNTIME_OWNERSHIP
    placed = await table.acquire(
        a_key(), _JOINER, spawner(_PlacedRuntime(pid=7031, backend=ACP_BACKEND_KAS)), cap=10
    )
    entry = table._by_lease[placed.lease]
    assert placed.lease in entry.minted_at, "a fresh lease is a start in flight"
    provider = _kiro_provider()
    rt = _runtime(AsyncMock())
    rt.create_session = AsyncMock(return_value=MagicMock(session_id="sess-up"))
    share = MagicMock(lease=placed.lease, joined=True, leases_on_runtime=1)
    share.place = AsyncMock(return_value=rt)
    share.abandon = AsyncMock()
    try:
        with (
            patch(
                "kiro_crew.providers.chat_share_fabric.resolve_chat_share",
                AsyncMock(return_value=share),
            ),
            patch(
                "kiro_crew.providers.acp.AcpSessionProvider",
                side_effect=_SessionUp,
            ),
        ):
            with pytest.raises(_SessionUp):
                await provider._start_kiro_runtime()
        assert placed.lease not in entry.minted_at, "the start was not marked up"
    finally:
        ro._reset_for_tests()


def test_the_servers_that_failed_on_fresh_engines_are_kept_for_their_window_only(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.providers import chat_share_fabric as share

    now = [1000.0]
    kept: dict[str, float] = {}
    monkeypatch.setattr(share, "_FRESH_MCP_FAILURES", kept)
    monkeypatch.setattr(share, "time", SimpleNamespace(monotonic=lambda: now[0]))
    for n in range(50):
        failure = AcpRuntimeError(f"{share._MCP_INIT_FAILED}server-{n}: exited")
        share._close_poisoned(object(), False, failure)
        now[0] += share._FRESH_FAILURE_WINDOW_SECS / 10
    assert len(kept) <= 11 and "server-49" in kept

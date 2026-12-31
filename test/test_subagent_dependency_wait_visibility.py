"""A sub-agent parked on a dependency scope is visible: its log line says why, and it counts.

The park's WARNING line ends with a fixed cause in Kiro Crew's own wording, never the
adapter's text, and ``kirocrew.subagent.dependency_waits`` counts each wait the
coordinator accepted, by folded kind and scope family. Helpers are the run-loop
integration suite's, and so is its fixture that clears the process-wide coordinator.
Its run-loop tests run the park's database phase inline (the suite's
``pump_off_loop=False``).
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from unittest.mock import patch

import pytest
from test_runloop_integration import (  # noqa: F401 - the autouse fixture is used
    _POISONED_THROTTLE,
    _THROTTLE_SECRET,
    AcpFakeThrottle,
    _complete,
    _FakeController,
    _fast_coordinator,
    _fresh_ladder_and_coordinator,
    _mock_sessions,
    _ready_manager,
    _row,
    _spawn_and_wait,
    _text,
)

from kiro_crew.acp.types import STOP_REASON_END_TURN
from kiro_crew.acp.user_rate_limit_errors import USER_RATE_LIMIT_TEXT
from kiro_crew.dashboard.session_health import scan_log_for_stalls
from kiro_crew.metrics import events as ev
from kiro_crew.recovery.ladder import InfraError
from kiro_crew.taskq import dependency as dep_mod
from kiro_crew.taskq.dependency import DependencySignal, Verdict
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

COUNTER = "kirocrew.subagent.dependency_waits"
THROTTLE_CAUSE = "; the dependency is throttling requests"
#: Task text a provider error could echo, and a stall signature it could quote.
TASK_SENTINEL = "task-sentinel-7f3a"
STALL_QUOTE = "ACP error in slot dashboard:v: [AcpPromptBusy]"


class _Recorder:
    def __init__(self) -> None:
        self.counters: list[tuple[str, int, dict]] = []

    def counter(self, name, value=1, *, attrs=None, **kwargs) -> None:
        self.counters.append((name, value, dict(attrs or {})))

    def histogram(self, *args, **kwargs) -> None:
        pass

    def points(self) -> list[dict]:
        return [attrs for name, value, attrs in self.counters if name == COUNTER and value == 1]


def _throttled(times: int, message: str):
    calls: list[str] = []

    def factory(msg: str, *a, **kw):
        calls.append(msg)

        async def _gen():
            if len(calls) <= times:
                raise AcpFakeThrottle(message)
            yield _text("ok")
            yield _complete(STOP_REASON_END_TURN)

        return _gen()

    return factory


def _park_lines(caplog) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if "parked on the scope schedule" in r.getMessage()
    ]


def _stalls(tmp_path, lines: list[str]) -> dict:
    """What the session-health log scan reads in *lines*, written as fresh log lines."""
    log = tmp_path / "gateway.log"
    at = 1_800_000_000.0
    stamp = datetime.fromtimestamp(at).strftime("%H:%M:%S")
    text = "".join(f"{stamp} WARNING kiro_crew.subagent: {m}\n" for m in lines)
    log.write_text(text, encoding="utf-8")
    os.utime(log, (at, at))
    return scan_log_for_stalls(log, now=at)


async def _run(monkeypatch, caplog, factory, *, memory_mode: str = "persistent", recorder=None):
    mgr = await _ready_manager(_mock_sessions(factory))
    _fast_coordinator(mgr)
    monkeypatch.setattr("kiro_crew.adaptive.controller.current", lambda: _FakeController())
    rec = recorder or _Recorder()
    rec.manager = mgr
    with (
        patch("kiro_crew.metrics.provider.get_recorder", return_value=rec),
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        caplog.at_level(logging.WARNING),
    ):
        if memory_mode == "persistent":
            info = await _spawn_and_wait(mgr)
        else:
            info = mgr.spawn("do work", _memory_mode=memory_mode)
            assert info is not None
            await await_until(mgr._tasks[info.id], what="the temporary run finishes")
            assert _row(mgr, info.id) is None, "premise: a temporary run keeps no row"
    return info, _park_lines(caplog), rec


@pytest.mark.asyncio
async def test_a_throttle_park_ends_with_the_throttle_wording_and_counts_once(monkeypatch, caplog):
    message = "ThrottlingException: Rate exceeded\n\tfor this account"
    info, lines, rec = await _run(monkeypatch, caplog, _throttled(1, message))

    assert info.outcome == "completed"
    assert len(lines) == 1
    prefix = f"Subagent {info.id}: rate_limited on provider:acp — parked on the scope schedule ("
    assert lines[0].startswith(prefix), "the old line must stay a prefix"
    assert lines[0].endswith(", attempt 1, waiting); lane slot yielded" + THROTTLE_CAUSE)
    assert "Rate exceeded" not in lines[0], "the adapter's text is not copied"
    assert rec.points() == [{"kind": "rate_limited", "scope": "provider"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("memory_mode", ["persistent", "temporary"])
async def test_the_park_suffix_never_copies_the_adapters_text(
    monkeypatch, caplog, tmp_path, memory_mode
):
    """A secret, echoed task text and a quoted stall signature in the adapter's detail
    stay out of the line, also for a run that keeps no row, and the session-health log
    scan finds no stall in it. A guard: main's line holds no adapter text either."""
    message = f"ThrottlingException: {TASK_SENTINEL}\n{STALL_QUOTE} key={_THROTTLE_SECRET}"
    detail = dep_mod.classify_exception(AcpFakeThrottle(message)).detail
    for text in (TASK_SENTINEL, STALL_QUOTE, _THROTTLE_SECRET):
        assert text in detail, "premise: the adapter's detail carries it"
    info, lines, rec = await _run(
        monkeypatch, caplog, _throttled(1, message), memory_mode=memory_mode
    )

    assert info.outcome == "completed" and len(lines) == 1
    for text in (_THROTTLE_SECRET[:8], TASK_SENTINEL, "AcpPromptBusy", "\n"):
        assert text not in lines[0]
    folded = " ".join(detail.split())
    assert _stalls(tmp_path, [folded]) != {}, "premise: the detail, copied, reads as a stall"
    assert _stalls(tmp_path, lines) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("memory_mode", ["persistent", "temporary"])
async def test_a_named_quota_park_is_a_capacity_refusal_on_the_provider(
    monkeypatch, caplog, memory_mode
):
    """A named quota exception is the provider's concurrency ceiling: it parks (held on
    the scope without a row), counts under ``provider``, and gets the capacity phrase."""
    info, lines, rec = await _run(
        monkeypatch,
        caplog,
        _throttled(1, "ServiceQuotaExceededException: Too many concurrent requests"),
        memory_mode=memory_mode,
    )

    assert info.outcome == "completed"
    assert len(lines) == 1 and "concurrency_exceeded on provider:acp" in lines[0]
    assert lines[0].endswith("; the dependency refused the request for capacity")
    assert rec.points() == [{"kind": "concurrency_exceeded", "scope": "provider"}]


@pytest.mark.asyncio
async def test_a_run_parked_again_after_its_wake_counts_again(monkeypatch, caplog):
    info, lines, rec = await _run(
        monkeypatch, caplog, _throttled(2, "ThrottlingException: Rate exceeded")
    )

    assert info.outcome == "completed"
    assert len(lines) == 2
    assert rec.points() == [{"kind": "rate_limited", "scope": "provider"}] * 2


@pytest.mark.asyncio
async def test_a_run_with_no_row_held_on_the_scope_is_counted(monkeypatch, caplog):
    info, lines, rec = await _run(
        monkeypatch,
        caplog,
        _throttled(1, "ThrottlingException: Rate exceeded"),
        memory_mode="temporary",
    )

    assert info.outcome == "completed"
    assert len(lines) == 1 and lines[0].endswith(THROTTLE_CAUSE)
    assert rec.points() == [{"kind": "rate_limited", "scope": "provider"}]


@pytest.mark.asyncio
async def test_a_wait_the_coordinator_refused_is_not_counted(monkeypatch, caplog):
    """The real coordinator, with its persistence stubbed out, answers ``unpersisted``."""
    monkeypatch.setattr(dep_mod.DependencyCoordinator, "_persist_wait", lambda self, *a, **k: None)
    info, lines, rec = await _run(
        monkeypatch, caplog, _throttled(1, "ThrottlingException: Rate exceeded")
    )

    assert info.outcome == "failed"
    assert lines == [] and rec.points() == []
    assert any(
        "dependency provider:acp unpersisted" in r.getMessage() for r in caplog.records
    ), "the verdict was the coordinator's unpersisted"


@pytest.mark.asyncio
async def test_a_5xx_on_a_run_with_no_row_does_not_park_or_count(monkeypatch, caplog):
    """A run with no row is held on the scope only for a throttle: a 5xx gets ``no_row``
    and the in-turn retry."""
    monkeypatch.setattr("kiro_crew.subagent.transient_retry_delay", lambda *a, **k: 0.0)
    info, lines, rec = await _run(
        monkeypatch,
        caplog,
        _throttled(1, "upstream returned HTTP 503 Service Unavailable"),
        memory_mode="temporary",
    )

    assert info.outcome == "completed"
    assert lines == [] and rec.points() == []
    assert any(
        " no_row (no task row records a wait on " in r.getMessage() for r in caplog.records
    ), "the verdict was the coordinator's no_row"
    assert any(
        "transient backend error (attempt 1/" in r.getMessage() for r in caplog.records
    ), "the in-turn retry took it"


@pytest.mark.asyncio
async def test_the_wait_is_counted_on_the_writer_thread_off_loop(monkeypatch, caplog):
    """In production the database phase runs on the store's writer thread."""
    import threading

    from kiro_crew.subagent_manager.admission import SpawnAdmissionCoordinator

    threads: list[str] = []

    class _Threads(_Recorder):
        def counter(self, name, value=1, *, attrs=None, **kwargs) -> None:
            if name == COUNTER:
                threads.append(threading.get_ident())
            super().counter(name, value, attrs=attrs, **kwargs)

    monkeypatch.setattr(SpawnAdmissionCoordinator, "pump_off_loop", True)
    info, lines, rec = await _run(
        monkeypatch,
        caplog,
        _throttled(1, "ThrottlingException: Rate exceeded"),
        recorder=_Threads(),
    )

    assert info.outcome == "completed" and len(lines) == 1
    assert rec.points() == [{"kind": "rate_limited", "scope": "provider"}]
    writer = await rec.manager._admission.taskq_store().run(threading.get_ident)
    assert threads == [writer], "emitted on the store's writer thread"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_class,kind,cause",
    [
        ("capacity", "concurrency_exceeded", "the dependency refused the request for capacity"),
        (
            "recoverable_infra",
            "dependency_unavailable",
            "the dependency request could not complete",
        ),
    ],
)
async def test_a_gateway_park_counts_under_its_own_scope(
    monkeypatch, caplog, error_class, kind, cause
):
    calls: list[str] = []
    provider_ref: dict = {}

    def factory(msg: str, *a, **kw):
        calls.append(msg)
        provider = provider_ref["provider"]

        async def _gen():
            provider.last_infra_error = (
                InfraError(error_class, retry_after_secs=0.0) if len(calls) == 1 else None
            )
            yield _text("half ")
            yield _complete(STOP_REASON_END_TURN)

        return _gen()

    sessions = _mock_sessions(factory)
    provider_ref["provider"] = sessions._provider
    mgr = await _ready_manager(sessions)
    _fast_coordinator(mgr)
    monkeypatch.setattr("kiro_crew.adaptive.controller.current", lambda: _FakeController())
    rec = _Recorder()
    with (
        patch("kiro_crew.metrics.provider.get_recorder", return_value=rec),
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        caplog.at_level(logging.WARNING),
    ):
        info = await _spawn_and_wait(mgr)

    assert info.outcome == "completed"
    lines = _park_lines(caplog)
    assert len(lines) == 1 and lines[0].endswith("; " + cause)
    assert rec.points() == [{"kind": kind, "scope": "mcp_gateway"}]


@pytest.mark.asyncio
async def test_a_gateway_refusal_on_a_run_with_no_row_does_not_park_or_count(monkeypatch, caplog):
    """The rung's scope is our own infrastructure, which is never held without a row."""
    calls: list[str] = []
    provider_ref: dict = {}

    def factory(msg: str, *a, **kw):
        calls.append(msg)
        provider = provider_ref["provider"]

        async def _gen():
            provider.last_infra_error = (
                InfraError("capacity", retry_after_secs=0.0) if len(calls) == 1 else None
            )
            yield _text("half ")
            yield _complete(STOP_REASON_END_TURN)

        return _gen()

    sessions = _mock_sessions(factory)
    provider_ref["provider"] = sessions._provider
    mgr = await _ready_manager(sessions)
    _fast_coordinator(mgr)
    monkeypatch.setattr("kiro_crew.adaptive.controller.current", lambda: _FakeController())
    rec = _Recorder()
    with (
        patch("kiro_crew.metrics.provider.get_recorder", return_value=rec),
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        caplog.at_level(logging.WARNING),
    ):
        info = mgr.spawn("do work", _memory_mode="temporary")
        assert info is not None
        await await_until(mgr._tasks[info.id], what="the temporary run finishes")
        assert _row(mgr, info.id) is None, "premise: a temporary run keeps no row"

    assert _park_lines(caplog) == [] and rec.points() == []
    assert any(" no_row (" in r.getMessage() for r in caplog.records), "the verdict was no_row"


@pytest.mark.asyncio
async def test_a_5xx_the_http_adapter_classifies_parks_under_the_http_family(monkeypatch, caplog):
    """An error whose text keeps a raw status is the HTTP adapter's: it runs before ACP's."""
    info, lines, rec = await _run(
        monkeypatch, caplog, _throttled(1, "upstream returned HTTP 503 Service Unavailable")
    )

    assert info.outcome == "completed"
    assert len(lines) == 1 and "dependency_unavailable on http" in lines[0]
    assert lines[0].endswith("; the dependency request could not complete")
    assert rec.points() == [{"kind": "dependency_unavailable", "scope": "http"}]


@pytest.mark.asyncio
async def test_a_recorder_that_raises_does_not_break_the_park(monkeypatch, caplog):
    attempted: list[str] = []

    class _Broken(_Recorder):
        def counter(self, name, *args, **kwargs) -> None:
            attempted.append(name)
            raise RuntimeError("telemetry down")

    info, lines, _ = await _run(
        monkeypatch,
        caplog,
        _throttled(1, "ThrottlingException: Rate exceeded"),
        recorder=_Broken(),
    )

    assert info.outcome == "completed" and len(lines) == 1
    assert COUNTER in attempted


class _Coordinator:
    def __init__(self, outcome: str) -> None:
        self.outcome = outcome

    def report(self, task_id, signal, **kwargs):
        return Verdict(outcome=self.outcome, state="", scope=signal.dependency_scope)


@pytest.mark.parametrize(
    "outcome,points",
    [("wait", 1), ("unpersisted", 0), ("no_row", 0), ("deadline", 0), ("terminal", 0)],
)
def test_the_wait_is_counted_where_the_coordinator_accepts_it(outcome, points):
    """In the database phase, right after the verdict, and for ``wait`` only."""
    from kiro_crew.subagent_manager.run_yields import _dependency_report_db

    signal = DependencySignal(
        kind="rate_limited", dependency_scope="provider:acp", source="acp_provider"
    )
    rec = _Recorder()
    with patch("kiro_crew.metrics.provider.get_recorder", return_value=rec):
        verdict = _dependency_report_db(_Coordinator(outcome), None, "t1", signal, None)

    assert verdict.outcome == outcome
    assert rec.points() == [{"kind": "rate_limited", "scope": "provider"}] * points


PARK_CAUSES = {
    "rate_limited": "the dependency is throttling requests",
    "concurrency_exceeded": "the dependency refused the request for capacity",
    "dependency_unavailable": "the dependency request could not complete",
    "quota_exhausted": "the dependency's quota is spent until its reset",
}


def test_every_kind_a_run_can_wait_on_has_its_own_phrase():
    assert set(PARK_CAUSES) == dep_mod.SIGNAL_KINDS - dep_mod.TERMINAL_KINDS


@pytest.mark.parametrize("kind,cause", sorted(PARK_CAUSES.items()))
def test_the_park_cause_is_fixed_wording_by_kind(kind, cause, tmp_path):
    """A pre-classified signal with any source and detail gets its kind's phrase only,
    and no phrase reads as a stall to the session-health log scan."""
    from kiro_crew.subagent_manager.run import RunEventCoordinator

    signal = DependencySignal(
        kind=kind,
        dependency_scope="mcp_gateway:capacity",
        source=f"free-form source {TASK_SENTINEL}",
        retry_at=1.0,
        detail=f"{_POISONED_THROTTLE} {TASK_SENTINEL} {STALL_QUOTE}",
    )
    assert RunEventCoordinator._park_cause(signal) == cause
    line = (
        f"Subagent 0123456789abcdef: {kind} on provider:acp — parked on the scope schedule "
        f"(retry_at in 0.0s, attempt 1, waiting); lane slot yielded; {cause}"
    )
    assert _stalls(tmp_path, [STALL_QUOTE]) != {}, "premise: the scan reads a stall"
    assert _stalls(tmp_path, [line]) == {}


def test_the_detail_never_selects_the_phrase():
    """Only the kind picks the phrase, so quoted text cannot pick a diagnosis."""
    from kiro_crew.subagent_manager.run import RunEventCoordinator

    def cause(kind: str, detail: str) -> str:
        signal = DependencySignal(kind=kind, dependency_scope="http", source="http", detail=detail)
        return RunEventCoordinator._park_cause(signal)

    assert cause("rate_limited", f"HTTP 429: {USER_RATE_LIMIT_TEXT}") == (
        "the dependency is throttling requests"
    )
    assert cause("concurrency_exceeded", USER_RATE_LIMIT_TEXT) == (
        "the dependency refused the request for capacity"
    )
    assert RunEventCoordinator._park_cause(object()) == "the dependency asked the run to wait"
    unhashable = type("S", (), {"kind": ["rate_limited"]})()
    assert RunEventCoordinator._park_cause(unhashable) == "the dependency asked the run to wait"


@pytest.mark.asyncio
async def test_a_kas_throttle_frame_parks_with_the_shared_throttle_wording(monkeypatch, caplog):
    """The real KAS ClientThrottleError frame, through the transport's raise: the line
    keeps "is throttling requests", which Kiro Crew's own wording of that limit also
    carries, so one log filter finds both, and it does not copy that wording."""
    from kiro_crew.acp.transport_errors import _raise_acp_error

    frame = {
        "code": -32000,
        "message": "You're sending requests faster than your rate limit allows. Wait a moment "
        "before trying again, or run fewer sessions at the same time.",
        "data": {"errorType": "ClientThrottleError", "retryErrorType": "THROTTLING"},
    }
    calls: list[str] = []

    def factory(msg: str, *a, **kw):
        calls.append(msg)

        async def _gen():
            if len(calls) == 1:
                _raise_acp_error(frame, backend="kas")
            yield _text("ok")
            yield _complete(STOP_REASON_END_TURN)

        return _gen()

    info, lines, rec = await _run(monkeypatch, caplog, factory)

    assert info.outcome == "completed"
    assert "is throttling requests" in USER_RATE_LIMIT_TEXT, "premise: the shared wording"
    assert len(lines) == 1 and lines[0].endswith(THROTTLE_CAUSE)
    assert "Kiro is limiting" not in lines[0]
    assert rec.points() == [{"kind": "rate_limited", "scope": "provider"}]


def test_the_scope_families_the_adapters_return_are_named():
    from kiro_crew.taskq.adapters import acp_provider

    def family(exc: BaseException) -> str:
        signal = dep_mod.classify_exception(exc)
        assert signal is not None, exc
        return ev.subagent_dependency_wait_scope(signal.dependency_scope)

    assert ev.subagent_dependency_wait_scope(acp_provider.SCOPE_DEFAULT) == "provider"
    assert family(AcpFakeThrottle("ThrottlingException: Rate exceeded")) == "provider"
    assert family(RuntimeError("upstream returned HTTP 503")) == "http"
    assert family(RuntimeError("github API rate limit exceeded")) == "github"
    assert ev.subagent_dependency_wait_scope("mcp_gateway:capacity") == "mcp_gateway"
    assert ev.subagent_dependency_wait_scope("some_new_family:x") == "other"


def test_every_built_in_scope_folds_to_a_named_family():
    """The adapters' scope constants and the infrastructure prefixes each have a named
    value, and the value set is closed."""
    from kiro_crew.taskq.adapters import acp_provider, github

    scopes = [
        acp_provider.SCOPE_DEFAULT,
        github.SCOPE_API,
        github.SCOPE_GRAPHQL,
        github.SCOPE_SECONDARY,
        *(f"{prefix}capacity" for prefix in dep_mod.INFRA_SCOPE_PREFIXES),
    ]
    assert "other" not in {ev.subagent_dependency_wait_scope(s) for s in scopes}
    # The folded scope values are the telemetry schema of the scope attribute of
    # kirocrew.subagent.dependency_waits: adding or dropping one is a schema change.
    assert ev.SUBAGENT_DEPENDENCY_WAIT_SCOPES == {  # flake-ok: telemetry schema
        "provider",
        "mcp_gateway",
        "http",
        "github",
        "other",
    }, "the dependency_waits scope values are a telemetry schema; change them on purpose"


def test_the_kind_values_are_the_kinds_a_run_can_wait_on_and_other():
    waitable = dep_mod.SIGNAL_KINDS - dep_mod.TERMINAL_KINDS
    assert ev.SUBAGENT_DEPENDENCY_WAIT_KINDS == waitable | {"other"}


@pytest.mark.parametrize(
    "kind,scope,expected",
    [
        ("rate_limited", "provider:acp", {"kind": "rate_limited", "scope": "provider"}),
        (
            "concurrency_exceeded",
            "mcp_gateway:capacity",
            {"kind": "concurrency_exceeded", "scope": "mcp_gateway"},
        ),
        (
            "dependency_unavailable",
            "github:api",
            {"kind": "dependency_unavailable", "scope": "github"},
        ),
        ("auth_failed", "provider:acp", {"kind": "other", "scope": "provider"}),
        (
            "dependency_unavailable",
            "http:api.example.com",
            {"kind": "dependency_unavailable", "scope": "http"},
        ),
        (None, None, {"kind": "other", "scope": "other"}),
    ],
)
def test_attribute_values_fold_onto_closed_sets(kind, scope, expected):
    folded = {
        "kind": ev.subagent_dependency_wait_kind(kind),
        "scope": ev.subagent_dependency_wait_scope(scope),
    }
    assert folded == expected
    assert folded["kind"] in ev.SUBAGENT_DEPENDENCY_WAIT_KINDS
    assert folded["scope"] in ev.SUBAGENT_DEPENDENCY_WAIT_SCOPES

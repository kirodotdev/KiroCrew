"""The Strands Decider launcher's ASGI wrappers: null rubrics, one decision at a time,
and a decision stopped once its client has gone.

Kiro Crew's wire format types each option's rubric as nullable and sends ``null``
for an option with none; Strands Decider's server types every rubric as a string
and answers 422 to a null one, so without the rewrite every decision would be
skipped. Its endpoint also runs every request concurrently on a thread pool, so
the launcher admits one decision at a time, refuses one that cannot start in
time and stops one whose client has closed the connection. The launcher runs
in the model's own environment and imports torch and strands_decider at module
level, so these tests load only its wrapper definitions from source and drive
them as plain ASGI with no server.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.decisions.impl_systemone import _to_wire
from kiro_crew.decisions.types import Choice
from kiro_crew.testing.wait import await_until

_LAUNCHER = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kiro_crew"
    / "decisions"
    / "local_servers"
    / "strands_decider_cpu.py"
)
_NAMES = {
    "_blank_null_criteria",
    "_NullCriteriaToEmpty",
    "_OneAtATime",
    "_SlotClock",
    "_disk_waits",
    "_log_disk_waits",
}


def _load() -> dict:
    tree = ast.parse(_LAUNCHER.read_text(encoding="utf-8"))
    defs: list[ast.stmt] = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in _NAMES
    ]
    assert {d.name for d in defs if isinstance(d, (ast.FunctionDef, ast.ClassDef))} == _NAMES
    # The launcher's own imports are not lifted, so the names its definitions
    # use are seeded here; compiling with dont_inherit keeps this module's
    # __future__ flags from deciding whether its annotations evaluate.
    namespace: dict = {
        "json": json,
        "Any": Any,
        "asyncio": asyncio,
        "threading": threading,
        "contextlib": contextlib,
        "sys": sys,
        "time": time,
        "_HOLDS_KEPT": 32,
    }
    code = compile(
        ast.Module(body=defs, type_ignores=[]), str(_LAUNCHER), "exec", dont_inherit=True
    )
    # Executes definitions parsed from a tracked repository file, no external input.
    # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    exec(code, namespace)  # noqa: S102
    return namespace


_NS = _load()
_blank = _NS["_blank_null_criteria"]
_Wrapper = _NS["_NullCriteriaToEmpty"]
_Gate = _NS["_OneAtATime"]


def _request(criteria: dict) -> dict:
    return {"questions": {"q": {"type": "choice", "criteria": criteria}}, "state": {}}


def test_the_client_sends_null_rubrics_and_they_arrive_as_empty_strings() -> None:
    wire = _to_wire({}, "strands-decider-2b", [Choice(id="q", prompt="Which?", options=["a", "b"])])
    assert wire["questions"]["q"]["criteria"] == {"a": None, "b": None}

    out = json.loads(_blank(json.dumps(wire).encode()))

    assert out["questions"]["q"]["criteria"] == {"a": "", "b": ""}
    assert out["questions"]["q"]["instructions"] == "Which?"
    assert out["model"] == "strands-decider-2b"


def test_rubric_text_and_list_criteria_are_kept() -> None:
    body = json.dumps(_request({"a": None, "b": "pick b when it rains"})).encode()
    body_score = json.dumps(
        {"questions": {"s": {"type": "score", "criteria": ["low", "high"]}}}
    ).encode()

    out = json.loads(_blank(body))

    assert out["questions"]["q"]["criteria"] == {"a": "", "b": "pick b when it rains"}
    assert json.loads(_blank(body_score))["questions"]["s"]["criteria"] == ["low", "high"]


def test_bodies_without_criteria_pass_through_byte_identical() -> None:
    for body in (b"not json", b"[1, 2]", json.dumps({"questions": []}).encode()):
        assert _blank(body) == body


def _drive(path: str, chunks: list[bytes]) -> tuple[bytes, dict]:
    seen: dict = {}

    async def inner(scope, receive, send):  # type: ignore[no-untyped-def]
        message = await receive()
        seen["body"] = message["body"]
        seen["headers"] = dict(scope["headers"])

    pending = [
        {"type": "http.request", "body": c, "more_body": i < len(chunks) - 1}
        for i, c in enumerate(chunks)
    ]

    async def receive():  # type: ignore[no-untyped-def]
        return pending.pop(0)

    raw = b"".join(chunks)
    scope = {
        "type": "http",
        "path": path,
        "headers": [(b"content-length", str(len(raw)).encode()), (b"x-other", b"1")],
    }
    asyncio.run(_Wrapper(inner)(scope, receive, None))
    return seen["body"], seen["headers"]


def test_decision_requests_reach_the_app_rewritten_with_a_matching_length() -> None:
    raw = json.dumps(_request({"a": None, "b": None})).encode()

    body, headers = _drive("/v1/systemone", [raw[:10], raw[10:]])

    assert json.loads(body)["questions"]["q"]["criteria"] == {"a": "", "b": ""}
    assert headers[b"content-length"] == str(len(body)).encode()
    assert headers[b"x-other"] == b"1"


def test_other_routes_are_not_touched() -> None:
    raw = json.dumps(_request({"a": None})).encode()

    body, _ = _drive("/kirocrew-attest", [raw])

    assert body == raw


#: Admission wait for a request that must be admitted. It only bounds a run that
#: has lost its release; every ordering below is driven by events, not by time.
_LOST_RUN_SECS = 30.0
#: How long a held decision waits for its release before failing the test, so a
#: gate that admits a second decision fails instead of blocking the run.
_HOLD_BOUND_SECS = 5.0
_DECIDE = "/v1/systemone"


class _Inference:
    """Stand-in app: a decision holds until ``release`` is set; other routes do not."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.now = 0
        self.peak = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, scope, receive, send):  # type: ignore[no-untyped-def]
        self.now += 1
        self.peak = max(self.peak, self.now)
        self.entered.set()
        try:
            if scope["path"] == _DECIDE:
                await await_until(self.release, what="release signal")
            if self.fail:
                raise RuntimeError("inference failed")
            await send({"type": "http.response.start", "status": 200, "headers": []})
        finally:
            self.now -= 1


async def _call(gate: Any, path: str) -> Any:
    sent: list = []

    async def send(message):  # type: ignore[no-untyped-def]
        sent.append(message)

    try:
        await gate({"type": "http", "path": path, "headers": []}, None, send)
    except RuntimeError:
        return "raised"
    return sent[0]["status"]


async def _yield_to_others() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


def test_a_decision_that_cannot_start_in_time_is_refused_with_503() -> None:
    async def main() -> tuple:
        app = _Inference()
        gate = _Gate(app, 0.01)
        first = asyncio.create_task(_call(gate, _DECIDE))
        await await_until(app.entered, what="first inference entered")
        # The first decision holds the gate until both others have been refused.
        refused = await await_until(
            asyncio.gather(_call(gate, _DECIDE), _call(gate, _DECIDE)), what="both refused"
        )
        app.release.set()
        return await await_until(first, what="first decision finished"), list(refused), app.peak

    first, refused, peak = asyncio.run(main())

    assert first == 200
    assert refused == [503, 503]
    assert peak == 1


def test_decisions_that_fit_in_the_wait_run_one_after_another() -> None:
    async def main() -> tuple:
        app = _Inference()
        gate = _Gate(app, _LOST_RUN_SECS)
        first = asyncio.create_task(_call(gate, _DECIDE))
        await await_until(app.entered, what="first inference entered")
        second = asyncio.create_task(_call(gate, _DECIDE))
        await _yield_to_others()
        running_while_held = app.now
        app.release.set()
        both = await await_until(asyncio.gather(first, second), what="both decisions finished")
        return list(both), running_while_held, app.peak

    outcomes, running_while_held, peak = asyncio.run(main())

    assert outcomes == [200, 200]
    assert running_while_held == 1
    assert peak == 1


def test_a_failed_inference_releases_the_gate() -> None:
    async def main() -> list:
        app = _Inference(fail=True)
        app.release.set()
        gate = _Gate(app, _LOST_RUN_SECS)
        return [await _call(gate, _DECIDE), await _call(gate, _DECIDE)]

    assert asyncio.run(main()) == ["raised", "raised"]


def test_other_routes_bypass_the_gate() -> None:
    async def main() -> tuple:
        app = _Inference()
        gate = _Gate(app, 0.01)
        held = asyncio.create_task(_call(gate, _DECIDE))
        await await_until(app.entered, what="first inference entered")
        # The decision still holds the gate, so a gated health check could only 503.
        health = await _call(gate, "/health")
        app.release.set()
        return await await_until(held, what="held decision finished"), health, app.peak

    held, health, peak = asyncio.run(main())

    assert (held, health) == (200, 200)
    assert peak == 2


class _Connection:
    """The server's side of one request: its body in three chunks, each after
    a suspension as a socket read has, then a disconnect once the client closes."""

    def __init__(self) -> None:
        self.pending = [
            {"type": "http.request", "body": b"{", "more_body": True},
            {"type": "http.request", "body": b" ", "more_body": True},
            {"type": "http.request", "body": b"}", "more_body": False},
        ]
        self.closed = asyncio.Event()
        self.told = asyncio.Event()
        self.sent: list = []

    async def receive(self):  # type: ignore[no-untyped-def]
        await asyncio.sleep(0)
        if self.pending:
            return self.pending.pop(0)
        await await_until(self.closed, what="client close")
        self.told.set()
        return {"type": "http.disconnect"}

    async def send(self, message):  # type: ignore[no-untyped-def]
        self.sent.append(message)


class _Layers:
    """Stand-in Strands app: reads the body, then runs two model layers on a
    worker thread as its framework does, each after the launcher's layer hook."""

    def __init__(self) -> None:
        self.hook: Any = None
        self.entered = asyncio.Event()
        self.left = threading.Event()
        self.finished = 0

    async def __call__(self, scope, receive, send):  # type: ignore[no-untyped-def]
        while (await receive()).get("more_body"):
            pass
        self.entered.set()
        await asyncio.to_thread(self._layers)
        await send({"type": "http.response.start", "status": 200, "headers": []})

    def _layers(self) -> None:
        self.hook(None, ())
        # The first layer computes until the client has gone.
        assert self.left.wait(_HOLD_BOUND_SECS), "the client never left"
        self.hook(None, ())
        self.finished += 1


def test_a_decision_whose_client_left_stops_at_its_next_layer_and_frees_the_gate() -> None:
    async def main() -> tuple:
        app = _Layers()
        gate = _Gate(_Wrapper(app), 0.01)
        assert hasattr(gate, "stop_if_client_gone"), "the gate has no check to run before a layer"
        app.hook = gate.stop_if_client_gone
        scope = {"type": "http", "path": _DECIDE, "headers": []}
        abandoned = _Connection()
        task = asyncio.create_task(gate(scope, abandoned.receive, abandoned.send))
        await await_until(app.entered, what="first layer")
        # The caller gives up while its decision is computing.
        abandoned.closed.set()
        await await_until(abandoned.told, what="disconnect delivered")
        app.left.set()
        await await_until(task, what="abandoned decision")
        # The next decision is admitted at once and, its client still there,
        # runs every layer.
        kept = _Connection()
        await gate(scope, kept.receive, kept.send)
        return abandoned.sent, kept.sent[0]["status"], app.finished, gate.lock.locked()

    abandoned, status, finished, locked = asyncio.run(main())

    assert abandoned == []
    assert status == 200 and finished == 1
    assert not locked


def test_a_decision_that_waited_for_disk_is_logged_and_other_routes_are_not(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The counters before and after the one decision; a second reading pair would
    # raise, so the ungated route takes none.
    readings = iter([(10, 0), (35_710, 5 << 30)])
    monkeypatch.setitem(_NS, "_disk_waits", lambda: next(readings))

    async def main() -> list:
        app = _Inference()
        app.release.set()
        gate = _Gate(app, _LOST_RUN_SECS)
        return [await _call(gate, "/health"), await _call(gate, _DECIDE)]

    assert asyncio.run(main()) == [200, 200]
    log = capsys.readouterr().err
    assert log.startswith("strands-decider-2b: decision took ")
    assert log.endswith(" s, 35700 major page faults, 5120 MiB read from disk\n")


def test_the_launcher_hooks_every_base_layer_before_it_serves() -> None:
    source = _LAUNCHER.read_text(encoding="utf-8")
    gate = source.find("gate = _OneAtATime(_NullCriteriaToEmpty(app), QUEUE_WAIT_SECS)")
    layers = source.find("for layer in get_engine().model.torso.get_base_model().layers:")
    hook = source.find("layer.register_forward_pre_hook(gate.stop_if_client_gone)")
    serve = source.find("uvicorn.run(gate,")
    assert -1 < gate < layers < hook < serve


def test_the_slot_clock_times_the_admitted_decision_and_attest_is_not_gated() -> None:
    async def main() -> tuple:
        app = _Inference()
        gate = _Gate(app, 0.01)
        first = asyncio.create_task(_call(gate, _DECIDE))
        await await_until(app.entered, what="first inference entered")
        busy_while_held = gate.clock.since is not None
        refused = await await_until(
            asyncio.ensure_future(_call(gate, _DECIDE)), what="second decision refused"
        )
        attest = await _call(gate, "/kirocrew-attest")
        holds_while_held = list(gate.clock.holds)
        app.release.set()
        await await_until(first, what="first decision finished")
        return busy_while_held, refused, attest, holds_while_held, gate.clock

    busy_while_held, refused, attest, holds_while_held, clock = asyncio.run(main())

    assert busy_while_held
    assert (refused, attest) == (503, 200)
    assert holds_while_held == []
    assert clock.since is None and len(clock.holds) == 1
    assert clock.headers()["X-KiroCrew-Busy-Ms"] == "0"


def test_the_slot_clock_stops_when_inference_fails() -> None:
    async def main() -> Any:
        app = _Inference(fail=True)
        app.release.set()
        gate = _Gate(app, _LOST_RUN_SECS)
        await _call(gate, _DECIDE)
        return gate.clock

    clock = asyncio.run(main())

    assert clock.since is None and len(clock.holds) == 1

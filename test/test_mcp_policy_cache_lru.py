"""A session that resolved its tool policy once is not refused when the gateway is slow.

The cache holds ``_EXCLUDED_TOOLS_CACHE_MAX`` sessions. Evicting the oldest
inserted entry dropped a session that is still calling tools, and its next read of
a busy gateway timed out and refused every tool. The cache now evicts the least
recently used session, an evicted session keeps a bounded last-good record that a
timed-out read answers from, and a session that never resolved still refuses.

The gateway here is a real loopback HTTP server whose answer delay is set per test.
"""

from __future__ import annotations

import http.server
import json
import socketserver
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

import kiro_crew.mcp_shared as mcp_shared
import kiro_crew.mcp_shared_policy as policy_mod
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

_delay = {"seconds": 0.0}
_status = {"code": 200}
#: Policy reads the gateway answered.
_reads = {"n": 0}
#: Set at teardown so a handler still holding back a slow answer returns at once.
_released = threading.Event()
#: Per session key: an answer held until its Event is set, the status, the exclude and the
#: include the gateway answers, and an Event set when that key's read arrived.
_held: dict[str, threading.Event] = {}
_status_by_key: dict[str, int] = {}
_exclude_by_key: dict[str, list[str]] = {}
_include_by_key: dict[str, dict[str, list[str]]] = {}
_arrived: dict[str, threading.Event] = {}

#: The read timeout a slow case gives the policy client, in place of the product's
#: own 5 s: what these cases need is a read that times out, not the length of the
#: wait. A fast read keeps the product's timeout.
_SLOW_READ_TIMEOUT = 0.5
#: How long a slow gateway holds its answer: far past the read timeout, and cut
#: short by ``_released`` at teardown.
_SLOW_ANSWER = 30.0


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - http.server API
        _reads["n"] += 1
        key = self.headers.get("X-Session-Key", "")
        if key in _arrived:
            _arrived[key].set()
        if key in _held:
            assert _held[key].wait(FALLBACK_TIMEOUT_SECS), "the answer was never let go"
        if _delay["seconds"]:
            _released.wait(_delay["seconds"])
        status = _status_by_key.get(key, _status["code"])
        if status == 409:
            body = json.dumps({"code": "policy_unreadable", "reason": "spec"}).encode("ascii")
        else:
            policy: dict[str, object] = {"exclude": _exclude_by_key.get(key, ["denied_tool"])}
            if key in _include_by_key:
                policy["include"] = _include_by_key[key]
            body = json.dumps(policy).encode("ascii")
        try:
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass  # the client gave up on a slow answer

    def log_message(self, *args: object) -> None:
        pass


class _Server(http.server.ThreadingHTTPServer):
    def server_bind(self) -> None:
        # Skips HTTPServer's socket.getfqdn lookup, which can stall on macOS.
        socketserver.TCPServer.server_bind(self)
        self.server_port = self.server_address[1]


@pytest.fixture
def gateway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    server = _Server(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "run").mkdir(mode=0o700)
    (tmp_path / "run" / f"gateway-{port}.secret").write_text("synthetic", encoding="ascii")
    monkeypatch.setenv("KIROCREW_BOUND_PORT", str(port))
    monkeypatch.delenv("KIROCREW_PORT", raising=False)
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:in-use")
    for name, value in (
        ("_last_failure_time", 0.0),
        ("_last_probe_time", 0.0),
        ("_last_startup_race_time", 0.0),
        ("_last_startup_race_key", ""),
        ("_failure_count", 0),
        ("_last_failure_class", ""),
    ):
        monkeypatch.setattr(mcp_shared, name, value)
    monkeypatch.setattr(mcp_shared, "_excluded_tools_by_session", {})
    monkeypatch.setattr(mcp_shared, "_included_tools_by_session", {})
    monkeypatch.setattr(mcp_shared, "_retired_policy_by_session", {})
    monkeypatch.setattr(mcp_shared, "_policy_last_used", {})
    real_urlopen = mcp_shared.loopback_urlopen

    def short_when_slow(req, timeout, **kwargs):
        if _delay["seconds"]:
            timeout = min(timeout, _SLOW_READ_TIMEOUT)
        elif req.get_header("X-session-key") in _held:
            timeout = FALLBACK_TIMEOUT_SECS  # the test ends this read, by its answer
        return real_urlopen(req, timeout, **kwargs)

    # Through the facade: it forwards the patch to every member that binds the name.
    monkeypatch.setattr(mcp_shared, "loopback_urlopen", short_when_slow)
    _delay["seconds"] = 0.0
    _status["code"] = 200
    _released.clear()
    for table in (_held, _status_by_key, _exclude_by_key, _include_by_key, _arrived):
        table.clear()
    yield
    _released.set()
    for event in _held.values():
        event.set()
    _delay["seconds"] = 0.0
    _status["code"] = 200
    server.shutdown()
    server.server_close()


@pytest.fixture
def small_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cap these cases can fill in a few reads; the product's sizes a whole fleet."""
    monkeypatch.setattr(policy_mod, "_EXCLUDED_TOOLS_CACHE_MAX", 16)
    monkeypatch.setattr(policy_mod, "_FABRIC_EXCLUDED_TOOLS_CACHE_MAX", 16)


def test_session_in_use_survives_a_full_cache_and_a_busy_gateway(
    gateway: None, small_cache: None
) -> None:
    assert policy_mod._resolve_tool_policy("dashboard:in-use").excluded == {"denied_tool"}
    for n in range(policy_mod._EXCLUDED_TOOLS_CACHE_MAX - 1):
        policy_mod._resolve_tool_policy(f"dashboard:other-{n}")
        # The session keeps calling tools between the newer sessions' first reads.
        assert policy_mod._resolve_tool_policy("dashboard:in-use").unresolved == ""
    policy_mod._resolve_tool_policy("dashboard:one-more")

    _delay["seconds"] = _SLOW_ANSWER  # past the read timeout
    answered = policy_mod._resolve_tool_policy("dashboard:in-use", ignore_negative_cache=True)

    assert answered.unresolved == ""
    assert answered.excluded == {"denied_tool"}


def test_evicted_session_is_served_its_last_good_policy_on_a_busy_gateway(
    gateway: None, small_cache: None
) -> None:
    assert policy_mod._resolve_tool_policy("dashboard:idle").excluded == {"denied_tool"}
    for n in range(policy_mod._EXCLUDED_TOOLS_CACHE_MAX):
        policy_mod._resolve_tool_policy(f"dashboard:other-{n}")
    assert "dashboard:idle" not in policy_mod._excluded_tools_by_session

    _delay["seconds"] = _SLOW_ANSWER
    answered = policy_mod._resolve_tool_policy("dashboard:idle", ignore_negative_cache=True)

    assert answered.unresolved == ""
    assert answered.excluded == {"denied_tool"}


def test_explicit_refusal_drops_the_last_good_policy(gateway: None, small_cache: None) -> None:
    policy_mod._resolve_tool_policy("dashboard:idle")
    for n in range(policy_mod._EXCLUDED_TOOLS_CACHE_MAX):
        policy_mod._resolve_tool_policy(f"dashboard:other-{n}")
    assert "dashboard:idle" in policy_mod._retired_policy_by_session

    _status["code"] = 409  # the agent spec became unreadable
    refused = policy_mod._resolve_tool_policy("dashboard:idle", ignore_negative_cache=True)
    assert refused.unresolved == "policy_unreadable"

    _status["code"] = 200
    _delay["seconds"] = _SLOW_ANSWER
    answered = policy_mod._resolve_tool_policy("dashboard:idle", ignore_negative_cache=True)

    assert answered.unresolved == "resolution_failed"
    assert answered.excluded == frozenset()


def test_last_good_record_is_bounded(gateway: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(policy_mod, "_EXCLUDED_TOOLS_CACHE_MAX", 2)
    monkeypatch.setattr(policy_mod, "_FABRIC_EXCLUDED_TOOLS_CACHE_MAX", 2)
    monkeypatch.setattr(policy_mod, "_RETIRED_POLICY_CACHE_MAX", 3)
    for n in range(10):
        policy_mod._resolve_tool_policy(f"dashboard:s-{n}")

    assert len(policy_mod._excluded_tools_by_session) == 2
    assert len(policy_mod._retired_policy_by_session) == 3


def test_session_that_never_resolved_is_still_refused_on_a_busy_gateway(gateway: None) -> None:
    _delay["seconds"] = _SLOW_ANSWER
    answered = policy_mod._resolve_tool_policy("dashboard:new", ignore_negative_cache=True)

    assert answered.unresolved == "resolution_failed"
    assert answered.excluded == frozenset()


def test_with_the_fabric_off_the_cache_holds_mains_256_sessions(gateway: None, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    # MAIN_BASE value: mcp_shared_policy._EXCLUDED_TOOLS_CACHE_MAX == 256
    assert policy_mod._EXCLUDED_TOOLS_CACHE_MAX == 256
    keys = [f"dashboard:fleet-{n}" for n in range(300)]
    for key in keys:
        assert policy_mod._resolve_tool_policy(key).unresolved == ""
    assert len(policy_mod._excluded_tools_by_session) == 256
    _reads["n"] = 0
    for key in keys:
        assert policy_mod._resolve_tool_policy(key).excluded == {"denied_tool"}
    assert _reads["n"] > 0


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_fleet_of_300_sessions_reads_each_policy_once(gateway: None) -> None:
    # One shared backend serves the whole fleet, so the cache holds every session of it:
    # an evicted session reads the gateway again for each list and call it makes.
    keys = [f"dashboard:fleet-{n}" for n in range(300)]
    for key in keys:
        assert policy_mod._resolve_tool_policy(key).unresolved == ""
    _reads["n"] = 0
    for key in keys:
        assert policy_mod._resolve_tool_policy(key).excluded == {"denied_tool"}
    assert _reads["n"] == 0


class _BlockSignallingLock:
    """The cache lock, setting *blocked* when a thread has to wait for it."""

    def __init__(self, blocked: threading.Event) -> None:
        self._inner = threading.Lock()
        self._blocked = blocked

    def __enter__(self) -> "_BlockSignallingLock":
        if not self._inner.acquire(blocking=False):
            self._blocked.set()
            self._inner.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self._inner.release()


class _PauseOnce:
    """Runs *on_pause* the first time the evicting thread reaches the seam, then waits for
    *resume*: the other thread has either finished or is waiting on the cache lock."""

    def __init__(self, evictor: list[threading.Thread], resume: threading.Event, on_pause=None):
        self._evictor = evictor
        self._resume = resume
        self._on_pause = on_pause
        self.paused = threading.Event()

    def __call__(self) -> None:
        if threading.current_thread() in self._evictor and not self.paused.is_set():
            self.paused.set()
            if self._on_pause is not None:
                self._on_pause()
            assert self._resume.wait(FALLBACK_TIMEOUT_SECS), "the other resolve never ran"


class _HeldEviction(dict):
    """``_policy_last_used``: the evictor pauses in its least-recently-used scan."""

    pause: _PauseOnce

    def get(self, key, default=None):  # type: ignore[override]
        self.pause()
        return super().get(key, default)


class _HeldRetiredTrim(dict):
    """``_retired_policy_by_session``: the evictor pauses between ``iter()`` and ``next()``
    of its trim, the seam a refusal's pop of the same map can break."""

    pause: _PauseOnce

    def __iter__(self):
        it = super().__iter__()
        self.pause()
        return it


class _HeldHit(dict):
    """``_excluded_tools_by_session``: a hit pauses between its two reads."""

    pause: _PauseOnce

    def get(self, key, default=None):  # type: ignore[override]
        value = super().get(key, default)
        self.pause()
        return value


def _start(key: str, results: dict[str, mcp_shared.ToolPolicy], done: threading.Event):
    def resolve() -> None:
        results[key] = policy_mod._resolve_tool_policy(key)
        done.set()

    thread = threading.Thread(target=resolve)
    thread.start()
    return thread


def _held_at_gateway(key: str) -> threading.Event:
    """Hold *key*'s policy read in the stub; returns the Event that releases it."""
    _held[key] = threading.Event()
    _arrived[key] = threading.Event()
    return _held[key]


def test_a_store_waits_for_an_eviction_in_progress(
    gateway: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(policy_mod, "_EXCLUDED_TOOLS_CACHE_MAX", 2)
    monkeypatch.setattr(policy_mod, "_FABRIC_EXCLUDED_TOOLS_CACHE_MAX", 2)
    policy_mod._resolve_tool_policy("dashboard:old-1")
    policy_mod._resolve_tool_policy("dashboard:old-2")
    resume = threading.Event()  # b finished, or b's store waits on the lock
    results: dict[str, mcp_shared.ToolPolicy] = {}
    release_b = _held_at_gateway("dashboard:b")
    second = _start("dashboard:b", results, resume)
    assert _arrived["dashboard:b"].wait(FALLBACK_TIMEOUT_SECS)  # b is past its hit check
    evictor: list[threading.Thread] = []
    held = _HeldEviction(policy_mod._policy_last_used)
    held.pause = _PauseOnce(evictor, resume, on_pause=release_b.set)
    monkeypatch.setattr(mcp_shared, "_policy_last_used", held)
    monkeypatch.setattr(mcp_shared, "_policy_cache_lock", _BlockSignallingLock(resume))
    first = threading.Thread(
        target=lambda: results.__setitem__(
            "dashboard:a", policy_mod._resolve_tool_policy("dashboard:a")
        )
    )
    evictor.append(first)
    first.start()
    wait_until(lambda: not (first.is_alive() or second.is_alive()))

    assert held.pause.paused.is_set()
    assert results["dashboard:a"].unresolved == ""
    assert results["dashboard:b"].unresolved == ""
    assert len(policy_mod._excluded_tools_by_session) == 2


def test_a_refusal_during_an_eviction_neither_arms_the_window_nor_serves_a_stale_policy(
    gateway: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(policy_mod, "_EXCLUDED_TOOLS_CACHE_MAX", 2)
    monkeypatch.setattr(policy_mod, "_FABRIC_EXCLUDED_TOOLS_CACHE_MAX", 2)
    monkeypatch.setattr(policy_mod, "_RETIRED_POLICY_CACHE_MAX", 2)
    _exclude_by_key["dashboard:x"] = []
    for key in ("dashboard:refused", "dashboard:x", "dashboard:s3", "dashboard:s4"):
        policy_mod._resolve_tool_policy(key)
    assert list(policy_mod._retired_policy_by_session) == ["dashboard:refused", "dashboard:x"]
    _exclude_by_key["dashboard:x"] = ["danger"]  # the operator narrows x meanwhile
    _status_by_key["dashboard:refused"] = 409  # and the oldest retired session's spec breaks
    resume = threading.Event()
    results: dict[str, mcp_shared.ToolPolicy] = {}
    release_refusal = _held_at_gateway("dashboard:refused")
    refusal = _start("dashboard:refused", results, resume)
    assert _arrived["dashboard:refused"].wait(FALLBACK_TIMEOUT_SECS)
    evictor: list[threading.Thread] = []
    retired = _HeldRetiredTrim(policy_mod._retired_policy_by_session)
    retired.pause = _PauseOnce(evictor, resume, on_pause=release_refusal.set)
    monkeypatch.setattr(mcp_shared, "_retired_policy_by_session", retired)
    monkeypatch.setattr(mcp_shared, "_policy_cache_lock", _BlockSignallingLock(resume))
    storing = threading.Thread(
        target=lambda: results.__setitem__(
            "dashboard:x", policy_mod._resolve_tool_policy("dashboard:x")
        )
    )
    evictor.append(storing)
    storing.start()
    wait_until(lambda: not (storing.is_alive() or refusal.is_alive()))

    assert retired.pause.paused.is_set()
    assert results["dashboard:x"].unresolved == ""
    assert results["dashboard:x"].excluded == {"danger"}
    assert policy_mod._last_failure_time == 0.0
    assert results["dashboard:refused"].unresolved == "policy_unreadable"
    assert "dashboard:refused" not in policy_mod._retired_policy_by_session


def test_a_hit_never_reads_exclusions_without_their_include(
    gateway: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(policy_mod, "_EXCLUDED_TOOLS_CACHE_MAX", 2)
    monkeypatch.setattr(policy_mod, "_FABRIC_EXCLUDED_TOOLS_CACHE_MAX", 2)
    _include_by_key["dashboard:y"] = {"kirocrew-core": ["a"]}
    policy_mod._resolve_tool_policy("dashboard:y")
    policy_mod._resolve_tool_policy("dashboard:old")
    resume = threading.Event()  # the evicting resolve finished, or waits on the lock
    results: dict[str, mcp_shared.ToolPolicy] = {}
    hitter: list[threading.Thread] = []
    cache = _HeldHit(policy_mod._excluded_tools_by_session)
    evicting: list[threading.Thread] = []
    cache.pause = _PauseOnce(
        hitter,
        resume,
        on_pause=lambda: evicting.append(_start("dashboard:new", results, resume)),
    )
    monkeypatch.setattr(mcp_shared, "_excluded_tools_by_session", cache)
    monkeypatch.setattr(mcp_shared, "_policy_cache_lock", _BlockSignallingLock(resume))
    hit = threading.Thread(
        target=lambda: results.__setitem__(
            "dashboard:y", policy_mod._resolve_tool_policy("dashboard:y")
        )
    )
    hitter.append(hit)
    hit.start()
    wait_until(lambda: not (hit.is_alive() or evicting[0].is_alive()))

    assert cache.pause.paused.is_set()
    assert results["dashboard:y"].include_for("kirocrew-core") == frozenset({"a"})

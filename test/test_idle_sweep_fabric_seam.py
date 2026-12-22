"""``SessionCleanup._expire_idle``: main's sweep off, ``idle_sweep_fabric``'s sweep on.

- The drift pin: the function in ``session_cleanup`` is main's (MAIN_BASE) byte
  for byte once its one seam is taken out. A change to main's sweep must be carried
  into ``idle_sweep_fabric.expire_idle`` by hand, and this pin says so.
- One scene of sessions (idle, busy, an orphan, two tenants of one shared process,
  one a turn is admitted onto) swept once: off it ends what main ends, on what the
  hibernating sweep ends with the switch on.
- Off, a sweep loads neither ``idle_sweep_fabric`` nor ``session_hibernate``.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

import kiro_crew
from kiro_crew.testing.wait import default_timeout

_SRC = str(Path(kiro_crew.__file__).resolve().parents[1])

#: The seam main's function carries at its top, after the ``def`` line.
_SEAM = (
    "        if runtime_fabric_on():\n"
    "            from kiro_crew.idle_sweep_fabric import expire_idle  # noqa: PLC0415 -- on only\n"
    "\n"
    "            return await expire_idle(self, timeout_secs, tally)\n"
)
# MAIN_BASE value: sha256 of inspect.getsource(SessionCleanup._expire_idle) on main
_MAIN_SHA256 = "c6f722524af7f960246f21ca65aca7d3624d7d0071e7347c9a042063d1fc3a2a"


def _mains_sha256(ours: str) -> str:
    """The pin (``static_pin``); in CI's merge into main, main's method at that first
    parent, cut from its file the way ``inspect.getsource`` cuts it."""
    import ast

    from runtime_fabric_main_parent import main_file, main_parent, static_pin

    rev = main_parent()
    if rev is None:
        return static_pin(ours, _MAIN_SHA256, "SessionCleanup._expire_idle sha256")
    text = main_file(rev, "src/kiro_crew/session_cleanup.py").decode("utf-8")
    cls = next(
        c
        for c in ast.walk(ast.parse(text))
        if isinstance(c, ast.ClassDef) and c.name == "SessionCleanup"
    )
    node = next(
        n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_expire_idle"
    )
    first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    lines = text.splitlines(keepends=True)[first - 1 : node.end_lineno]
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def test_the_sweep_off_is_main_s_function() -> None:
    from kiro_crew.session_cleanup import SessionCleanup

    source = inspect.getsource(SessionCleanup._expire_idle)
    assert source.count(_SEAM) == 1, "the seam at the top of _expire_idle changed"
    main = source.replace(_SEAM, "", 1)
    ours = hashlib.sha256(main.encode("utf-8")).hexdigest()
    assert ours == _mains_sha256(ours), (
        "SessionCleanup._expire_idle is no longer main's sweep (a0c32180523). Carry "
        "main's change into idle_sweep_fabric.expire_idle (the sweep with the runtime "
        "fabric on), then pin the new hash here."
    )


# ── one scene, swept once ─────────────────────────────────────────────


_IDLE, _BUSY, _ORPHAN = "dashboard:idle", "dashboard:busy", "dashboard:orphan"
_SHARED = ("dashboard:sh1", "dashboard:sh2")
_WAITING = "dashboard:waiting"
_KEYS = (_IDLE, _BUSY, _ORPHAN, *_SHARED, _WAITING)


def _provider(shared: bool) -> AsyncMock:
    m = AsyncMock()
    m.context_usage_pct = lambda: 0.0
    m.has_active_turn = lambda: False
    m.session_activity_at = None
    m._shared_runtime = shared
    m._client._runtime = "engine-1" if shared else None
    return m


async def _scene() -> dict[str, list[str]]:
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager

    providers: dict[str, AsyncMock] = {}
    cfg = KiroCrewConfig()
    creating: list[str] = []

    def factory(session_key=None, **kwargs):
        providers[creating[-1]] = _provider(creating[-1] in _SHARED)
        return providers[creating[-1]]

    mgr = SessionManager(cfg, provider_factory=factory)
    expired: list[str] = []
    mgr.on_session_expire = expired.append
    mgr.turn_waiting = lambda key: key == _WAITING
    for key in _KEYS:
        creating.append(key)
        await mgr.get_or_create(key)
        mgr.release(key)
    now = time.monotonic()
    async with mgr._lock:
        for key in _KEYS:
            mgr._sessions[key].last_used = now - (5 if key == _ORPHAN else 50_000)
    mgr.set_active_dashboard_slots(set(_KEYS) - {_ORPHAN})
    busy = mgr._sessions[_BUSY].semaphore
    await busy.acquire()

    def stamps_the_other(ended: str):
        async def shutdown(*args, **kwargs):
            if ended in _SHARED:
                for other in _SHARED:
                    if other != ended:
                        providers[other].session_activity_at = time.monotonic()

        return shutdown

    for key, p in providers.items():
        p.shutdown.side_effect = stamps_the_other(key)
    try:
        await mgr._expire_idle(timeout_secs=3600)  # flake-ok: the idle timeout judged, not a wait
    finally:
        busy.release()
    kept = sorted(k for k in _KEYS if k in mgr._sessions)
    ended = sorted(k for k, p in providers.items() if p.shutdown.await_count)
    await mgr.close_all()
    return {"kept": kept, "ended": ended, "expired": sorted(expired)}


# MAIN_BASE value: _scene() on main
_MAIN = {
    "kept": ["dashboard:busy"],
    "ended": [
        "dashboard:idle",
        "dashboard:orphan",
        "dashboard:sh1",
        "dashboard:sh2",
        "dashboard:waiting",
    ],
    "expired": [
        "dashboard:idle",
        "dashboard:orphan",
        "dashboard:sh1",
        "dashboard:sh2",
        "dashboard:waiting",
    ],
}
# The on value: _scene() with KIROCREW_RUNTIME_FABRIC=1
_BASE_ON = {
    "kept": ["dashboard:busy", "dashboard:waiting"],
    "ended": ["dashboard:idle", "dashboard:orphan", "dashboard:sh1", "dashboard:sh2"],
    "expired": ["dashboard:idle", "dashboard:orphan", "dashboard:sh1", "dashboard:sh2"],
}


@pytest.mark.asyncio
async def test_off_the_sweep_ends_what_main_ends(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert await _scene() == _MAIN


@pytest.mark.asyncio
async def test_on_the_sweep_ends_what_the_base_ends(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert await _scene() == _BASE_ON


def test_off_a_sweep_loads_no_fabric_module(tmp_path) -> None:
    code = textwrap.dedent(f"""
        import asyncio, json, sys
        sys.path.insert(0, {str(Path(__file__).parent)!r})
        from test_idle_sweep_fabric_seam import _scene
        asyncio.run(_scene())
        print(json.dumps([m in sys.modules for m in
            ("kiro_crew.idle_sweep_fabric", "kiro_crew.session_hibernate")]))
        """)
    env = {**os.environ, "KIROCREW_HOME": str(tmp_path), "KIROCREW_RUNTIME_FABRIC": "0"}
    env["PYTHONPATH"] = os.pathsep.join([_SRC, env.get("PYTHONPATH", "")])
    done = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=default_timeout(),
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert json.loads(done.stdout.strip().splitlines()[-1]) == [False, False]


if __name__ == "__main__":  # the value runner: prints _scene() for the tree on PYTHONPATH
    print(json.dumps(asyncio.run(_scene())))

"""Bench-only probe for local_knowledge_search (scratch, never merged).

Loaded when this folder is on PYTHONPATH and BENCH_PROBE_OUT is set. Writes JSON
lines to BENCH_PROBE_OUT/<pid>.jsonl.

Gateway, one "ks_route" row per POST /api/knowledge/agent-search: whole handler,
body read, knowledge_reader, the answer, and inside it each asyncio.to_thread hop
(queue wait before the thread starts, run time) and the embed-pool call (wait to
enter, run time).
MCP server (when the env reaches it): one "ks_tool" row per tool call: whole call
and the loopback POST.
"""

import os

OUT = os.environ.get("BENCH_PROBE_OUT")

if OUT:
    import asyncio
    import contextvars
    import functools
    import importlib.abc
    import importlib.util
    import json
    import sys
    import threading
    import time

    _lock = threading.Lock()
    _steps = contextvars.ContextVar("ks_steps", default=None)

    def _log(**row):
        row["pid"] = os.getpid()
        row["t"] = time.time()
        line = json.dumps(row)
        with _lock:
            with open(os.path.join(OUT, f"{os.getpid()}.jsonl"), "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def _add(name, ms):
        steps = _steps.get()
        if steps is not None:
            steps[name] = steps.get(name, 0.0) + ms

    def _ms(t0):
        return (time.monotonic() - t0) * 1e3

    class _AsyncioShim:
        """asyncio for the agent_search module: to_thread records wait and run."""

        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def sleep(self, delay, *a, **k):
            t0 = time.monotonic()
            try:
                return await asyncio.sleep(delay, *a, **k)
            finally:
                _add("queue.sleep", _ms(t0))

        async def to_thread(self, fn, *a, **k):
            name = getattr(fn, "__name__", "fn")
            t0 = time.monotonic()
            started = {}

            def run():
                started["t"] = time.monotonic()
                try:
                    return fn(*a, **k)
                finally:
                    started["run"] = _ms(started["t"])

            try:
                return await asyncio.to_thread(run)
            finally:
                if "t" in started:
                    _add(f"{name}.wait", (started["t"] - t0) * 1e3)
                    _add(f"{name}.run", started.get("run", 0.0))

    def _patch_agent_search(m):
        m.asyncio = _AsyncioShim()
        orig_pool = m.run_in_embed_pool

        async def run_in_embed_pool(fn, *a, **k):
            t0 = time.monotonic()
            started = {}

            def run(*aa, **kk):
                started["t"] = time.monotonic()
                try:
                    return fn(*aa, **kk)
                finally:
                    started["run"] = _ms(started["t"])

            functools.update_wrapper(run, fn)
            _add("embed.tries", 1.0)
            try:
                return await orig_pool(run, *a, **k)
            except Exception as exc:
                _add(f"embed.{type(exc).__name__}", 1.0)
                raise
            finally:
                if "t" in started:
                    _add("embed.wait", (started["t"] - t0) * 1e3)
                    _add("embed.run", started.get("run", 0.0))
                else:
                    _add("embed.refused", _ms(t0))

        m.run_in_embed_pool = run_in_embed_pool
        orig_answer = m.answer

        @functools.wraps(orig_answer)
        async def answer(*a, **k):
            t0 = time.monotonic()
            try:
                return await orig_answer(*a, **k)
            finally:
                _add("answer", _ms(t0))

        m.answer = answer

    def _patch_handler(m):
        # Only the route itself: the facade mirror refuses a patched shared name
        # (knowledge_reader, read_bounded_json, _store). Route minus answer = those.
        orig_route = m.agent_search

        @functools.wraps(orig_route)
        async def agent_search(request):
            steps = {}
            token = _steps.set(steps)
            t0 = time.monotonic()
            ok = False
            peak = _inflight_change(1)
            try:
                out = await orig_route(request)
                ok = True
                return out
            finally:
                _steps.reset(token)
                _log(step="ks_route", ok=ok, wall_ms=_ms(t0), steps=steps,
                     inflight_at_start=peak, inflight_left=_inflight_change(-1))

        m.agent_search = agent_search

    _inflight = [0]

    def _inflight_change(d):
        with _lock:
            _inflight[0] += d
            return _inflight[0]

    def _patch_tool(m):
        orig = m.local_knowledge_search

        @functools.wraps(orig)
        def tool(*a, **k):
            steps = {}
            token = _steps.set(steps)
            t0 = time.monotonic()
            try:
                return orig(*a, **k)
            finally:
                _steps.reset(token)
                _log(step="ks_tool", wall_ms=_ms(t0), steps=steps)

        m.local_knowledge_search = tool
        core = m.mcp_core
        orig_post = core._post

        @functools.wraps(orig_post)
        def post(*a, **k):
            t0 = time.monotonic()
            try:
                return orig_post(*a, **k)
            finally:
                _add("post", _ms(t0))

        core._post = post

    _PATCH = {
        "kiro_crew.knowledge.agent_search": _patch_agent_search,
        "kiro_crew.dashboard.handlers.knowledge_agent_context": _patch_handler,
        "kiro_crew.mcp_tools.knowledge": _patch_tool,
    }

    class _Finder(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path, target=None):
            if name not in _PATCH:
                return None
            sys.meta_path.remove(self)
            try:
                spec = importlib.util.find_spec(name)
            finally:
                sys.meta_path.insert(0, self)
            if spec is None or spec.loader is None:
                return None
            loader = spec.loader
            orig_exec = loader.exec_module

            def exec_module(module):
                orig_exec(module)
                _PATCH[name](module)

            loader.exec_module = exec_module
            return spec

    sys.meta_path.insert(0, _Finder())

"""rf-bench only: while a person's turn is counted (cpu_lane.THREAD_GATE.people > 0),
sum the CPU each pool call and each loop callback spends, by who it ran for and
whether the yield gate covers it. Writes $RF_GATE_AUDIT every 2 s. Inert unless that
variable is set and this process is the gateway."""

import os
import sys

_OUT = os.environ.get("RF_GATE_AUDIT")
if _OUT and "gateway" in sys.argv[1:3]:
    import collections
    import json
    import threading
    import time

    _lock = threading.Lock()
    _agg = collections.defaultdict(lambda: [0, 0.0, 0.0, 0.0])  # key -> n, cpu, wall, qwait
    _state = {"patched": set()}

    def _add(key, cpu, wall, qwait=0.0):
        with _lock:
            row = _agg[key]
            row[0] += 1
            row[1] += cpu
            row[2] += wall
            row[3] += qwait

    def _name(fn):
        f = getattr(fn, "func", fn)  # functools.partial
        mod = getattr(f, "__module__", "") or ""
        qn = getattr(f, "__qualname__", None) or type(f).__name__
        return f"{mod}.{qn}"[:160]

    def _ctx_class(ctx):
        from kiro_crew import cpu_lane

        try:
            marked = ctx.get(cpu_lane._MARKED, False) if ctx is not None else cpu_lane._MARKED.get()
            prio = ctx.get(cpu_lane.PRIORITY) if ctx is not None else cpu_lane.PRIORITY.get()
        except Exception:
            return "?"
        p = getattr(prio, "value", str(prio))
        return f"{'marked' if marked else 'unmarked'}:{p}"

    def _people():
        m = sys.modules.get("kiro_crew.cpu_lane")
        return m is not None and m.THREAD_GATE.people > 0

    def _patch_pool():
        mod = sys.modules.get("kiro_crew.enqueue_only_pool")
        if mod is None or "pool" in _state["patched"]:
            return
        cls = mod.EnqueueOnlyThreadPoolExecutor
        orig = cls.submit

        def submit(self, fn, /, *args, **kwargs):
            if not _people():
                return orig(self, fn, *args, **kwargs)
            prefix = getattr(self, "_thread_name_prefix", "?")
            cls_ = _ctx_class(None)
            gated = bool(self._gate is not None and self._gate.background_now())
            name = _name(fn)
            if name.endswith("Context.run") and args:
                name = _name(args[0])

            t_sub = time.monotonic()

            def run(*a, **k):
                c0, w0 = time.thread_time(), time.monotonic()
                try:
                    return fn(*a, **k)
                finally:
                    b = int(time.time())
                    _add(
                        (b, "pool", prefix, "gated" if gated else "UNGATED", cls_, name),
                        time.thread_time() - c0,
                        time.monotonic() - w0,
                        w0 - t_sub,
                    )

            return orig(self, run, *args, **kwargs)

        cls.submit = submit
        _state["patched"].add("pool")

    def _patch_loop():
        import asyncio.events as ev

        if "loop" in _state["patched"]:
            return
        orig = ev.Handle._run

        def _run(self):
            _state.setdefault("loop", self._loop)
            if not _people():
                return orig(self)
            c0, w0 = time.thread_time(), time.monotonic()
            try:
                return orig(self)
            finally:
                cb = self._callback
                owner = getattr(cb, "__self__", None)
                if owner is not None and hasattr(owner, "get_coro"):
                    coro = owner.get_coro()
                    name = getattr(coro, "__qualname__", "?")
                    mod = getattr(getattr(coro, "cr_code", None), "co_filename", "")
                    name = f"{mod.split('/src/')[-1]}:{name}"[:160]
                else:
                    name = _name(cb)
                _add(
                    (int(time.time()), "loop", "loop", "-", _ctx_class(self._context), name),
                    time.thread_time() - c0,
                    time.monotonic() - w0,
                )

        ev.Handle._run = _run
        _state["patched"].add("loop")

    def _dump_forever():
        while True:
            time.sleep(2)
            try:
                _patch_pool()
                if "kiro_crew.cpu_lane" in sys.modules:
                    _patch_loop()
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write(f"rf audit patch failed: {exc}\n")
            with _lock:
                rows = list(_agg.items())
                _agg.clear()
            if rows:
                with open(_OUT, "a", encoding="utf-8") as f:
                    for k, (n, cpu, wall, qw) in rows:
                        f.write(
                            json.dumps(
                                {
                                    "t": k[0],
                                    "kind": k[1],
                                    "pool": k[2],
                                    "gate": k[3],
                                    "cls": k[4],
                                    "name": k[5],
                                    "n": n,
                                    "cpu": round(cpu, 4),
                                    "wall": round(wall, 4),
                                    "qwait": round(qw, 4),
                                }
                            )
                            + "\n"
                        )

    def _ready_sampler():
        # The loop's ready queue while a person waits: how many callbacks run before
        # one the person's turn just scheduled.
        while True:
            time.sleep(0.05)
            loop = _state.get("loop")
            if loop is None or not _people():
                continue
            _add(
                (int(time.time()), "ready", "loop", "-", "-", "ready_len"),
                float(len(loop._ready)),
                0.0,
            )

    def _stall_dumper():
        # While a person waits and a held background call is older than 1.5 s, or the
        # person's window has been open 3 s, write the await chain of the tasks: what
        # the person's turn waits on.
        import asyncio
        import io

        last = 0.0
        open_since = None
        while True:
            time.sleep(0.25)
            loop = _state.get("loop")
            m = sys.modules.get("kiro_crew.cpu_lane")
            if loop is None or m is None or not _people():
                open_since = None
                continue
            now = time.monotonic()
            open_since = open_since or now
            held = list(m.THREAD_GATE._held)
            stuck_hold = bool(held) and now - held[0][0] >= 1.5
            # A person's claim-and-build window open past 3 s: some step of it waits.
            long_window = now - open_since >= 3.0
            if not (stuck_hold or long_window) or now - last < 2:
                continue
            last = now

            def dump(m=m):
                buf = io.StringIO()
                buf.write(
                    f"=== {time.strftime('%H:%M:%S')} held={len(m.THREAD_GATE._held)} running={m.THREAD_GATE.running}\n"
                )
                for task in asyncio.all_tasks(loop):
                    chain = []
                    coro = task.get_coro()
                    for _ in range(80):
                        frame = getattr(coro, "cr_frame", None) or getattr(coro, "gi_frame", None)
                        if frame is None:
                            chain.append(f"  awaits {type(coro).__name__} {str(coro)[:200]}")
                            break
                        chain.append(
                            f"  {frame.f_code.co_filename.split('/kiro_crew/')[-1]}:{frame.f_lineno} {frame.f_code.co_qualname}"
                        )
                        nxt = getattr(coro, "cr_await", None)
                        if nxt is None:
                            nxt = getattr(coro, "gi_yieldfrom", None)
                        if nxt is None:
                            break
                        coro = nxt
                    text = "\n".join(chain) + "\n"
                    try:
                        prio = getattr(task.get_context().get(m.PRIORITY), "value", "?")
                    except Exception:
                        prio = "?"
                    if (
                        os.environ.get("RF_GATE_AUDIT_ALL") != "1"
                        and prio != "fg"
                        and "turn_admission" not in text
                        and "get_or_create" not in text
                    ):
                        continue
                    buf.write(f"--- task {task.get_name()} prio={prio}\n{text}")
                with open(_OUT + ".stalls.txt", "a", encoding="utf-8") as f:
                    f.write(buf.getvalue())

            loop.call_soon_threadsafe(dump)

    threading.Thread(target=_dump_forever, name="rf-gate-audit", daemon=True).start()
    threading.Thread(target=_stall_dumper, name="rf-gate-stalls", daemon=True).start()
    threading.Thread(target=_ready_sampler, name="rf-gate-ready", daemon=True).start()

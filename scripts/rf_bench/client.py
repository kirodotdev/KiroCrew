"""Owner HTTP client, process CPU reader and event-loop probe for the start-cost bench.

Loopback only. The dashboard token from the harness READY line is traded once for
the session cookie, the way a browser does; nothing here prints a token.
"""

from __future__ import annotations

import http.cookies
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

_CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


class Client:
    """Dashboard owner requests against one harness gateway."""

    def __init__(self, port: int, token: str) -> None:
        self.base = f"http://127.0.0.1:{port}"
        self.port = port
        self._token = token
        self._cookie = ""
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.sign_in()

    def sign_in(self) -> None:
        req = urllib.request.Request(
            f"{self.base}/api/status?token={urllib.parse.quote(self._token, safe='')}"
        )
        with self._opener.open(req, timeout=60) as resp:
            jar = http.cookies.SimpleCookie()
            for raw in resp.headers.get_all("Set-Cookie") or []:
                jar.load(raw)
        name = f"mc_token_{self.port}"
        if name not in jar:
            raise RuntimeError("gateway set no session cookie")
        self._cookie = f"{name}={jar[name].value}"

    def call(self, method: str, path: str, body: Any = None, timeout: float = 120) -> Any:
        req = urllib.request.Request(
            self.base + path,
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json", "Cookie": self._cookie},
        )
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read(400).decode(errors="replace")
            raise RuntimeError(f"{method} {path}: HTTP {exc.code} {detail}") from None
        return json.loads(raw) if raw else {}

    def open_slot(self, title: str, project: str) -> str:
        made = self.call("POST", "/api/chat/slots", {"title": title, "no_session_folder": True})
        key = str(made.get("key") or "")
        if not key:
            raise RuntimeError(f"slot create returned no key: {str(made)[:200]}")
        self.call("POST", f"/api/chat/slots/{key}/project", {"project": project})
        self.call("POST", "/api/chat/mode", {"slot": key, "mode": "trust"})
        return key

    def close_slot(self, key: str) -> None:
        self.call("DELETE", f"/api/chat/slots/{key}")

    def send(self, slot: str, message: str, rec: dict[str, Any], timeout: float = 600) -> None:
        """One chat turn over SSE; records send, first event, first text and done times."""
        req = urllib.request.Request(
            self.base + "/api/chat",
            method="POST",
            data=json.dumps({"message": message, "slot": slot}).encode(),
            headers={
                "Content-Type": "application/json",
                "Cookie": self._cookie,
                "Accept": "text/event-stream",
            },
        )
        rec["t_send"] = time.monotonic()
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                for raw in resp:
                    line = raw.decode(errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    now = time.monotonic()
                    rec.setdefault("t_first_event", now)
                    try:
                        ev = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    kind = str(ev.get("type", "")) if isinstance(ev, dict) else ""
                    if kind in (
                        "chunk",
                        "text",
                        "delta",
                        "token",
                        "content",
                        "agent_message_chunk",
                    ):
                        rec.setdefault("t_first_text", now)
                    elif kind == "error":
                        rec.setdefault("errors", []).append(str(ev)[:300])
                    elif kind in ("done", "turn_done", "complete", "end"):
                        break
        except urllib.error.HTTPError as exc:
            rec.setdefault("errors", []).append(
                f"HTTP {exc.code}: {exc.read(300).decode(errors='replace')}"
            )
        except (OSError, urllib.error.URLError) as exc:
            rec.setdefault("errors", []).append(f"{type(exc).__name__}: {str(exc)[:300]}")
        rec["t_done"] = time.monotonic()


def proc_cpu(pid: int) -> float:
    """User + system CPU seconds of ``pid`` itself, all its threads, no children."""
    with open(f"/proc/{pid}/stat", encoding="ascii") as f:
        fields = f.read().rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / _CLK_TCK


def tree_cpu(root: int) -> float:
    """CPU seconds of every live descendant of ``root`` (not ``root`` itself)."""
    kids: dict[int, list[int]] = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", encoding="ascii") as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(int(name))
    total, todo = 0.0, list(kids.get(root, []))
    while todo:
        pid = todo.pop()
        try:
            total += proc_cpu(pid)
        except (OSError, ValueError, IndexError):
            pass
        todo.extend(kids.get(pid, []))
    return total


class LoopProbe:
    """Times ``GET /api/health`` every ``interval`` s; the slowest answer is the
    longest the gateway's event loop held a request off while this ran."""

    def __init__(self, port: int, interval: float = 0.05) -> None:
        self._url = f"http://127.0.0.1:{port}/api/health"
        self._interval = interval
        self._stop = threading.Event()
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.samples: list[float] = []
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                with self._opener.open(self._url, timeout=60) as resp:
                    resp.read()
            except (OSError, urllib.error.URLError):
                pass
            self.samples.append(time.monotonic() - t0)
            self._stop.wait(self._interval)

    def __enter__(self) -> "LoopProbe":
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=70)

    @property
    def max_stall(self) -> float:
        return max(self.samples, default=0.0)

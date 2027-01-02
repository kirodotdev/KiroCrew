"""Run the lazy MCP launcher as a child process on a clock the test moves.

The launcher stops an idle server and asks its lists again on its own clock, which in a
child process nobody can hold: a test that pauses past ``--idle`` between two requests
meets a stopped server it did not ask for. :func:`clocked_argv` starts the same file,
still under ``-I -S``, with a clock that stands still. The line :func:`advance_line`
gives, written to its stdin, moves it; the frame :func:`is_moved` knows comes back on
stdout once the launcher has done everything due at the new time.
"""

from __future__ import annotations

import sys
from typing import Any

from kiro_crew import kas_mcp_lazy

_DRIVER = r"""
import importlib.util, json, sys, types
path = sys.argv.pop(1)
spec = importlib.util.spec_from_file_location("kas_mcp_lazy", path)
lazy = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lazy)
lazy._ASK_ANSWER_SECS = 60.0  # a slow answer to a session start's ask is still an answer

class Clocked(lazy.LazyServer):
    now, moved, made = 0.0, (), None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, clock=lambda: Clocked.now, **kwargs)
        Clocked.made = self

    def advance(self, secs):
        with self.lock:
            Clocked.now += secs
            self.moved += (secs,)
            self.wake.set()

    def watch_step(self):
        with self.lock:
            moved, self.moved = self.moved, ()
        left = super().watch_step()
        for secs in moved:
            self.send({"moved": secs})
        return left

class Stdin:
    def __init__(self, raw):
        self.raw = raw

    def readline(self):
        while (line := self.raw.readline()).startswith(b'{"advance":'):
            Clocked.made.advance(json.loads(line)["advance"])
        return line

lazy.LazyServer = Clocked
sys.stdin = types.SimpleNamespace(buffer=Stdin(sys.stdin.buffer))
lazy.os._exit(lazy.main())  # as the file run as a script does
"""


def clocked_argv(*options: str) -> list[str]:
    """The launcher's command line up to and with *options*, on a clock that stands still."""
    return [sys.executable, "-I", "-S", "-c", _DRIVER, kas_mcp_lazy.__file__, *options]


def advance_line(secs: float) -> bytes:
    return b'{"advance": %f}\n' % secs


def is_moved(frame: Any) -> bool:
    return isinstance(frame, dict) and "moved" in frame

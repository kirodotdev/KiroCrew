"""Give a command's whole output to the agent, inside Crew's own engine.

The engine runs an agent's command with pipes. It builds the result when the pipes
close, or 100 ms after the command ended, whichever comes first. The second rule is for
a command that leaves a background process holding the pipe. But Node can tell that a
command ended before it read what the command wrote: it collects every ended child at
the end of a round of reads, also one that wrote and ended during that round. When the
engine's one thread is then busy for 100 ms, the timer fires before the next round, and
the agent gets ``Exit Code: 0`` with no output. The more sessions a process runs, the
more often that happens: with eight sub-agents at work in one process, about one command
in 150.

So the engine starts with a ``--require`` preload (:data:`_PRELOAD`) that holds the
``exit`` event of a child for one more round of reads, while an output pipe that is being
read is open. What the child wrote is in the pipe by then, so that round takes all of it.
``close`` never overtakes the ``exit`` it holds.

shortcut: the preload can go once the engine reads the pipes after a command ended and
only then starts its 100 ms.
"""

from __future__ import annotations

import logging
from pathlib import Path

from kiro_crew.acp.kas_key_preload import preload_dir, with_preload, write_preload

logger = logging.getLogger(__name__)

__all__ = ["PRELOAD_NAME", "apply", "preload_path"]

PRELOAD_NAME = "whole-output.cjs"

_PRELOAD = """'use strict';
// Written by Kiro Crew: a command's end is told only after its output was read.
const { ChildProcess } = require('child_process');
const emit = ChildProcess.prototype.emit;
const held = new WeakMap();
// `readableFlowing` is null until something reads the pipe.
const open = (s) => Boolean(s) && s.readableFlowing !== null && !s.readableEnded && !s.destroyed;
ChildProcess.prototype.emit = function (name, ...args) {
  if (name === 'exit' && !held.has(this) && (open(this.stdout) || open(this.stderr))) {
    const tell = () => { if (held.delete(this)) emit.call(this, 'exit', ...args); };
    held.set(this, tell);
    // The first one runs after the round this end came in, the second one after the next.
    setImmediate(() => setImmediate(tell));
    return this.listenerCount('exit') > 0;
  }
  if (name === 'close' && held.has(this)) held.get(this)();
  return emit.call(this, name, ...args);
};
"""


def preload_path() -> Path:
    """Where :func:`apply` writes the preload. Reads nothing."""
    return preload_dir() / PRELOAD_NAME


def apply(argv: list[str]) -> list[str]:
    """*argv* with the preload, or as it is when the preload cannot be written.

    Blocking (file IO).
    """
    try:
        preload = write_preload(preload_path(), _PRELOAD)
    except OSError as exc:
        logger.warning("the engine starts without the output preload: %s", exc)
        return argv
    return with_preload(argv, preload)

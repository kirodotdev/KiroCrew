"""Keep ``KIRO_API_KEY`` inside Crew's own engine: none of its children inherit it.

Under ``agent.kas_api_key_sign_in`` the bundled engine signs in with the
``KIRO_API_KEY`` in its environment. The engine reads the key once at start and
holds it itself, but every process it starts (the agent's shell commands, its
tools, the stdio MCP servers it launches) gets a copy of the engine's
environment, key included. Those commands are the agent's own, so the key would
be one ``env`` away from a chat.

Crew therefore starts that engine with a ``--require`` preload
(:data:`_PRELOAD`) that takes ``KIRO_API_KEY`` out of the environment of every
child the engine starts through ``child_process``, the asynchronous calls
(``spawn``, ``exec``, ``execFile``, ``fork``, all of which go through
``ChildProcess.prototype.spawn``) and the synchronous ones (``spawnSync``,
``execSync``, ``execFileSync``). The engine itself keeps the key.

The preload is a file the engine runs before its own code, so it lives where a
sandboxed agent cannot write: ``<data home>/engines/node-preload``, under the
``engines`` leaf the OS sandbox mounts read-only. The gateway rewrites it when
its content differs.

shortcut: the engine's own start environment still holds the key, so a process
of the same user that can read ``/proc/<engine pid>/environ`` sees it; the fix
for that is the engine taking the key from somewhere other than its environment
(an engine change), at which point this preload can go.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

__all__ = [
    "PRELOAD_NAME",
    "ensure_preload",
    "preload_dir",
    "preload_path",
    "with_preload",
    "write_preload",
]

PRELOAD_NAME = "strip-kiro-api-key.cjs"
_PRELOAD_LEAF = "node-preload"

_PRELOAD = """'use strict';
// Written by Kiro Crew: KIRO_API_KEY stays in this engine, never in a child it starts.
const cp = require('child_process');
const NAME = 'KIRO_API_KEY';
const WIN = process.platform === 'win32';
function isKey(name) { return WIN ? String(name).toUpperCase() === NAME : name === NAME; }
function scrubbed(env) {
  const out = {};
  for (const name of Object.keys(env)) { if (!isKey(name)) out[name] = env[name]; }
  return out;
}
const spawn = cp.ChildProcess.prototype.spawn;
cp.ChildProcess.prototype.spawn = function (options) {
  if (options && Array.isArray(options.envPairs)) {
    options.envPairs = options.envPairs.filter((pair) => !isKey(String(pair).split('=', 1)[0]));
  }
  return spawn.call(this, options);
};
function wrapSync(fn) {
  return function (...args) {
    let at = args.length - 1;
    while (at > 0 && args[at] === undefined) at -= 1;
    const last = args[at];
    if (at > 0 && (last === null || (typeof last === 'object' && !Array.isArray(last)))) {
      args[at] = Object.assign({}, last, { env: scrubbed((last && last.env) || process.env) });
    } else {
      args.splice(at + 1, args.length, { env: scrubbed(process.env) });
    }
    return fn.apply(this, args);
  };
}
for (const name of ['spawnSync', 'execSync', 'execFileSync']) cp[name] = wrapSync(cp[name]);
require('module').syncBuiltinESMExports();
"""


def preload_dir() -> Path:
    """Where the engine's preloads live; a sandboxed agent cannot write there. Reads nothing."""
    from kiro_crew.acp.kas_bundle import KAS_BUNDLE_ENGINES_LEAF
    from kiro_crew.config.paths import data_home

    return data_home() / KAS_BUNDLE_ENGINES_LEAF / _PRELOAD_LEAF


def preload_path() -> Path:
    """Where :func:`ensure_preload` writes the preload. Reads nothing."""
    return preload_dir() / PRELOAD_NAME


def ensure_preload() -> str:
    """Write the preload if it is missing or differs; return its absolute path.

    Blocking (file IO). Raises ``OSError`` when it cannot be written: the caller
    must not start a key-signed engine without it.
    """
    return write_preload(preload_path(), _PRELOAD)


def write_preload(path: Path, source: str) -> str:
    """Put *source* at *path* unless it is there already; return the absolute path.

    Blocking (file IO). Raises ``OSError`` when it cannot be written.
    """
    content = source.encode("utf-8")
    try:
        if not path.is_symlink() and path.read_bytes() == content:
            return str(path)
    except OSError:
        pass
    from kiro_crew.atomic_write import replace_with_retry
    from kiro_crew.owner_only_files import mkdirs_owner_only

    mkdirs_owner_only(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=".preload-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        replace_with_retry(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return str(path)


def with_preload(argv: list[str], preload: str) -> list[str]:
    """*argv* with ``--require <preload>`` right after the node binary."""
    return [argv[0], "--require", preload, *argv[1:]]

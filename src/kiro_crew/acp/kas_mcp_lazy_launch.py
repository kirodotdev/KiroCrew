"""Hand KAS a user stdio MCP server wrapped in the lazy launcher.

KAS keeps every declared stdio server running from session start to session
close. :mod:`kiro_crew.kas_mcp_lazy` keeps the server's process only while it is
needed: after the handshake, and again from the first call on. This module
rewrites one declaration (a ``customAgents`` entry or a ``session/new`` element)
so KAS starts that launcher with the server's own command after ``--``.

The rewrite keeps everything else of the declaration (name, env, any other key),
so a stateless server's declaration is still the same in every session of one
engine process and KAS still runs one copy of it there. A declaration whose env
says ``KIROCREW_MCP_LAZY=off`` is left as it is: a server that must keep running
while nobody calls it (one that pushes notifications from start) opts out there.

The launcher is also given ``--cache`` (:func:`cache_dir`) and ``--key``, a digest of
the declaration, where it writes its server's answers for :func:`list_generation`
and the list ask; nothing is answered from that file. The key leaves out the env
entries the caller names (a per-session scope), so an isolated server's sessions
share one file.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

from kiro_crew import kas_mcp_lazy, platform_compat
from kiro_crew.agent_spec_format import _VOLATILE_VALUE_SENTINEL, volatile_env_keys
from kiro_crew.config.paths import config_dir

#: The env entry a declaration opts out of the lazy launcher with (``off``).
LAZY_ENV = "KIROCREW_MCP_LAZY"
MODE_SESSION = "session"


def launcher_path() -> str:
    """The launcher file KAS runs with ``-I -S`` (it imports nothing of the package)."""
    return kas_mcp_lazy.__file__


def launcher_python() -> str:
    """The interpreter the launcher runs on: one process per launcher.

    A Windows venv's ``python.exe`` starts the base interpreter as its child and stays
    as its parent, so each launcher was two processes, and the engine was not its parent
    (start turns are counted per engine). With ``-I -S`` the launcher uses nothing of the
    venv, so it runs on that base interpreter directly.
    """
    base = getattr(sys, "_base_executable", None)
    if platform_compat.python_launcher_hops() and base and os.path.isfile(base):
        return str(base)
    return sys.executable


def is_wrapped(entry: Mapping[str, Any]) -> bool:
    args = entry.get("args")
    return isinstance(args, list) and launcher_path() in args


def opted_out(env: Mapping[str, Any]) -> bool:
    return str(env.get(LAZY_ENV, "") or "").strip().lower() in {"off", "0", "false", "no"}


def cache_dir() -> Path:
    """Where the launcher keeps each server's handshake and list answers."""
    return config_dir() / "cache" / "mcp-lazy"


def cache_key(entry: Mapping[str, Any], ignored_env: Collection[str] = ()) -> str:
    """A digest of *entry*, its env entries named in *ignored_env* left out.

    A per-launch nonce (``volatile_env_keys``) keeps its name and loses its value,
    as in ``without_volatile_mcp_env``. The env is hashed, never kept: a value may
    be a token.
    """
    raw, nonce = entry.get("env"), volatile_env_keys()
    if isinstance(raw, dict):
        env: Any = {
            k: _VOLATILE_VALUE_SENTINEL if k in nonce else v
            for k, v in raw.items()
            if k not in ignored_env
        }
    elif isinstance(raw, list):
        env = [
            (
                {**e, "value": _VOLATILE_VALUE_SENTINEL}
                if isinstance(e, dict) and e.get("name") in nonce
                else e
            )
            for e in raw
            if not (isinstance(e, dict) and e.get("name") in ignored_env)
        ]
    else:
        env = raw
    shape = {**dict(entry), "env": env}
    blob = json.dumps(shape, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


#: The most of one record :func:`list_generation` reads: all the lists a launcher keeps
#: in one, and room for the server's handshake answer beside them.
RECORD_READ_MAX_BYTES = kas_mcp_lazy.MAX_RECORD_BYTES + (1 << 20)


def list_generation(key: str) -> str:
    """A digest of the lists the launchers last recorded for *key*, or ``"0"``.

    Carried on the declaration so it changes when the server's lists do. KAS keeps
    one connection, and one tool list, per identical declaration for every session
    of an engine, and does not take a server's ``list_changed`` into a session it
    already listed for: a new chat kept calling a tool the server had dropped. A running
    launcher asks its server's lists again and records them
    (``kas_mcp_lazy.LIST_RECHECK_SECS``); the next session's
    declaration then differs and KAS opens a process that lists the current tools.

    Runs on a worker thread, never the gateway's loop (``kas_mcp_list_ask``), over a
    folder the agent sandbox can write, so the read refuses a link, never blocks on a
    FIFO, takes only a regular file and reads at most :data:`RECORD_READ_MAX_BYTES`;
    anything else is ``"0"``.
    """
    if not key.isalnum():
        return "0"
    try:
        with platform_compat.pinned_directory(cache_dir()) as folder:
            text = folder.read_text(f"{key}.json", max_bytes=RECORD_READ_MAX_BYTES)
        data = json.loads(text)
    except (OSError, ValueError, MemoryError, RecursionError):
        return "0"
    lists = data.get("lists") if isinstance(data, dict) else None
    if not isinstance(lists, dict) or not lists:
        return "0"
    blob = json.dumps(lists, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _option(entry: Mapping[str, Any], name: str) -> int | None:
    """The index of option *name*'s value in a wrapped *entry*'s launcher args."""
    args = entry.get("args")
    if not is_wrapped(entry) or not isinstance(args, list) or "--" not in args:
        return None
    try:
        at = args.index(name, 0, args.index("--"))
    except ValueError:
        return None
    return at + 1 if at + 1 < len(args) else None


def declared_key(entry: Mapping[str, Any]) -> str | None:
    """The cache key a wrapped *entry* was declared with, or ``None``."""
    at = _option(entry, "--key")
    return str(entry["args"][at]) if at is not None else None


def declared_generation(entry: Mapping[str, Any]) -> str | None:
    """The ``--gen`` a wrapped *entry* was declared with, or ``None``."""
    at = _option(entry, "--gen")
    return str(entry["args"][at]) if at is not None else None


def with_current_generation(
    entry: dict[str, Any], generations: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """*entry*, or a copy declared with its key's generation now when that changed.

    *generations* (cache key -> ``--gen``) wins over the recorded lists for a key it names.
    """
    at, key = _option(entry, "--gen"), declared_key(entry)
    if at is None or key is None:
        return entry
    gen = (generations or {}).get(key) or list_generation(key)
    if entry["args"][at] == gen:
        return entry
    args = list(entry["args"])
    args[at] = gen
    return {**entry, "args": args}


def _taskkill_option() -> tuple[str, ...]:
    """``--taskkill <full path>`` on Windows, from the system directory; else nothing.

    The launcher imports nothing of the package, so it cannot resolve the path
    itself, and a bare ``taskkill`` is looked up in the current directory first.
    """
    if not platform_compat.IS_WINDOWS:
        return ()
    found = platform_compat.trusted_system_bin("taskkill")
    return ("--taskkill", found) if found else ()


def wrapped(
    entry: dict[str, Any],
    mode: str,
    ignored_env: Collection[str] = (),
) -> dict[str, Any]:
    """A copy of stdio *entry* that KAS starts through the lazy launcher in *mode*.

    *ignored_env* names the env entries the cache key leaves out (:func:`cache_key`).
    """
    if is_wrapped(entry):
        return entry
    command = entry.get("command")
    raw_args = entry.get("args")
    args = [a for a in raw_args if isinstance(a, str)] if isinstance(raw_args, list) else []
    out = dict(entry)
    key = cache_key(entry, ignored_env)
    out["command"], *head = _launcher_argv(mode, key, list_generation(key))
    out["args"] = [*head, str(command), *args]
    return out


def _launcher_argv(mode: str, key: str, generation: str) -> list[str]:
    """The launcher's own command line, up to and with the ``--`` its server follows."""
    return [
        *platform_compat.isolated_python_argv(
            "-I", "-S", launcher_path(), executable=launcher_python()
        ),
        "--mode",
        mode,
        "--cache",
        str(cache_dir()),
        "--key",
        key,
        "--gen",
        generation,
        *_taskkill_option(),
        "--",
    ]


def unwrapped(entry: Any) -> dict[str, Any] | None:
    """A wrapped *entry* with its server's own command, or ``None`` for any other entry.

    Only an entry whose launcher part is exactly what :func:`wrapped` writes: any other
    command could name the server after ``--`` and start something else.
    """
    if not isinstance(entry, dict):
        return None
    key, generation = declared_key(entry), declared_generation(entry)
    if key is None or generation is None:
        return None
    args = entry["args"]
    server = args.index("--") + 1
    if [entry.get("command"), *args[:server]] != _launcher_argv(MODE_SESSION, key, generation):
        return None
    if server == len(args):
        return None
    return {**entry, "command": args[server], "args": args[server + 1 :]}

"""Tool declarations of the ``runner_pools`` domain of ``kirocrew-core``.

The handlers are in :mod:`kiro_crew.mcp_tools.runner_pools`. Both tools belong to
runner pools, part of Session Environments, so :func:`advertised` lists them
only while those are on; :func:`schemas` declares them always (the registry's half).
"""

from __future__ import annotations

import os
from typing import Any

from kiro_crew.connected_servers.computer_tools import ON_RUNNER_ENV

_REQUIRES = {
    "type": "object",
    "description": (
        'What the machine must be, e.g. {"os": "macos", "arch": "arm64"}. Keys: os, arch '
        "(a name or a list), cpu, memory_gb, gpu (minimums), labels (a list)."
    ),
    "properties": {
        "os": {"type": ["string", "array"], "items": {"type": "string"}},
        "arch": {"type": ["string", "array"], "items": {"type": "string"}},
        "cpu": {"type": "number", "minimum": 0},
        "memory_gb": {"type": "number", "minimum": 0},
        "gpu": {"type": "number", "minimum": 0},
        "labels": {"type": "array", "items": {"type": "string"}, "maxItems": 32},
    },
    "additionalProperties": False,
}
_SERVER = {
    "type": "string",
    "maxLength": 300,
    "description": "The connected server's name. Leave out when only one is connected.",
}


def schemas() -> list[dict[str, Any]]:
    return [
        {
            "name": "runner_targets",
            "description": (
                "List the machines you can borrow from the runner pools of the connected "
                "Kiro Crew Server: per pool, each kind of machine (arch, OS, "
                "CPUs), how many are free, how many requests wait and the typical wait. "
                "Call it before runner_run to pick a requirement that something can meet. "
                "A pool with desktop: true is the person's own connected desktops: a step "
                "sent there runs on their computer, as them."
            ),
            "inputSchema": {"type": "object", "properties": {"server": _SERVER}},
        },
        {
            "name": "runner_run",
            "description": (
                "Run one shell command on a borrowed pool runner, for a step this machine "
                "cannot do (a macOS build, an arm64 test, a GPU job). Sends this chat's "
                "files (by default the folder's git-tracked files), runs the command in "
                "that copy, and brings back the paths you name in bring_back. The runner "
                "is held for the pool's hold time, so the next call with the same "
                "requires reuses its folder and caches. It gets no credential: only the "
                "files sent and the command. A long wait or command answers "
                "status=waiting or running with a continue value: call again with it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 16384,
                        "description": "The shell command, run in the copy of the folder.",
                    },
                    "requires": _REQUIRES,
                    "pool": {
                        "type": "string",
                        "maxLength": 80,
                        "description": "A pool's name from runner_targets. Default: any "
                        "pool but the person's desktops; name that pool to run there.",
                    },
                    "workdir": {
                        "type": "string",
                        "maxLength": 4096,
                        "description": "Absolute folder to send from and bring back into. "
                        "Default: this session's working folder.",
                    },
                    "send": {
                        "type": "array",
                        "maxItems": 256,
                        "items": {"type": "string", "maxLength": 512},
                        "description": "Paths under workdir to send. Default: the git-tracked "
                        "files; [] sends nothing (the runner keeps what an earlier call sent).",
                    },
                    "bring_back": {
                        "type": "array",
                        "maxItems": 64,
                        "items": {"type": "string", "maxLength": 512},
                        "description": "Paths the command makes, under workdir, to copy back.",
                    },
                    "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 1800},
                    "keep": {
                        "type": "boolean",
                        "description": "false gives the runner back now instead of holding it.",
                    },
                    "continue": {
                        "type": "string",
                        "maxLength": 80,
                        "description": "The continue value a waiting or running answer gave.",
                    },
                    "server": _SERVER,
                },
                "required": ["command"],
            },
        },
    ]


def advertised() -> list[dict[str, Any]]:
    """Both tools while runner pools are on (Session Environments); none while readably off.

    A chat's own Kiro Crew on a runner has none of its own, but its calls go to the
    person's computer (``connected_servers.computer_tools``), whose switch decides.
    """
    if os.environ.get(ON_RUNNER_ENV):
        return schemas()
    try:
        from kiro_crew.connected_servers.flag import runner_pools_enabled

        if not runner_pools_enabled():
            return []
    except Exception:  # noqa: BLE001 - an unreadable switch lists them; the gateway refuses
        pass
    return schemas()

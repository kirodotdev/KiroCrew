"""Kiro Crew's posture gate kept running, so each bot call can ask which channels it may use.

The host names the gate in ``CHANNEL_POSTURE_GATE`` (JSON ``{argv, env}``), as it
does for every channel server. This server starts it once with ``--serve`` and asks
one JSON line per conversation a bot names: whether the policy's
``channels.posture.<member>.allowed_channel_ids`` lets this chat use it. No answer,
a dead gate or anything but ``ok: true`` refuses: the gate fails closed.

The Slack server's gate (``kirocrew_channel_slack.posture``) less the account half:
bot messaging signs in to no account. A copy, not an import, since each channel
server package stands alone.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

#: The posture leaf that lists the conversations a channel may use.
CONVERSATION_LEAF = "allowed_channel_ids"
#: How long one gate process answers before a fresh one reads the ceiling again.
# shortcut: a policy change reaches a running server within this time, not at once;
# ask the gateway's own composed ceiling if that lag ever matters.
REFRESH_S = 30.0
#: Process environment the gate gets; never a key this server holds.
_BASE_ENV = ("PATH", "HOME", "USERPROFILE", "LANG", "LC_ALL", "SYSTEMROOT", "TEMP", "TMP")


def parse_gate(raw: str) -> dict[str, Any] | None:
    """``CHANNEL_POSTURE_GATE`` as ``{argv, env}``; ``None`` when unset."""
    if not raw:
        return None
    value = json.loads(raw)
    argv = value.get("argv") if isinstance(value, dict) else None
    env = value.get("env", {}) if isinstance(value, dict) else None
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(a, str) for a in argv)
        or not Path(argv[0]).is_absolute()
        or not isinstance(env, dict)
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())
    ):
        raise SystemExit("CHANNEL_POSTURE_GATE must be {argv: [absolute command, ...], env: {}}")
    return {"argv": argv, "env": env}


class PostureGate:
    def __init__(self, gate: dict[str, Any]):
        self.gate = gate
        self._proc: subprocess.Popen[bytes] | None = None
        self._started = 0.0
        self._lock = threading.Lock()

    def _start(self) -> subprocess.Popen[bytes]:
        return subprocess.Popen(  # noqa: S603 - argv is the host's, never the bot's
            [*self.gate["argv"], "--serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={**{k: os.environ[k] for k in _BASE_ENV if k in os.environ}, **self.gate["env"]},
        )

    def _ask(self, request: dict[str, Any]) -> Any:
        """Blocking: one request line to the gate and its answer; None when it failed."""
        with self._lock:
            try:
                stale = time.monotonic() - self._started > REFRESH_S
                if self._proc is not None and stale:
                    self._proc.kill()
                    self._proc.wait()
                    self._proc = None
                if self._proc is None or self._proc.poll() is not None:
                    self._proc = self._start()
                    self._started = time.monotonic()
                assert self._proc.stdin is not None and self._proc.stdout is not None
                self._proc.stdin.write(json.dumps(request).encode("utf-8") + b"\n")
                self._proc.stdin.flush()
                return json.loads(self._proc.stdout.readline() or b"null")
            except (OSError, ValueError):
                self._proc = None
                return None

    def conversation(self, conversation: str) -> bool:
        """Blocking: whether this chat may use *conversation*. Run it off the event loop."""
        verdict = self._ask({"ids": {CONVERSATION_LEAF: conversation}})
        return isinstance(verdict, dict) and verdict.get("ok") is True

    def scrub(self, args: dict[str, Any]) -> dict[str, Any] | None:
        """Blocking: *args* with every string given Kiro Crew's text scrub, or None.

        The gate answers an ``{"args": ...}`` line with the scrub the facade gives
        a bot's posts (``channel_host/scrub_gate.py``). None (no answer, a refusal)
        means nothing may be sent: the caller fails closed.
        """
        answer = self._ask({"args": args})
        if isinstance(answer, dict) and answer.get("ok") is True:
            scrubbed = answer.get("args")
            if isinstance(scrubbed, dict):
                return scrubbed
        return None

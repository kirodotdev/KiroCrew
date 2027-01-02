"""Kiro Crew's posture gate kept running, so each bot call can be asked of it.

The host names the gate in ``CHANNEL_POSTURE_GATE``. This server starts it once
with ``--serve`` and asks one JSON line per question: whether the signed-in
workspace may be used, and, per tool call, whether a conversation may. No answer,
a dead gate or anything but ``ok: true`` refuses: the gate fails closed
(:meth:`PostureGate.permits`). A caller that must tell a refusal from no answer
asks :meth:`PostureGate.answer`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from typing import Any

#: The posture leaf that lists the conversations a channel may use.
CONVERSATION_LEAF = "allowed_channel_ids"
#: How long one gate process answers before a fresh one reads the ceiling again.
# shortcut: a policy change reaches a running server within this time, not at once;
# ask the gateway's own composed ceiling if that lag ever matters.
REFRESH_S = 30.0
#: Process environment the gate gets; never a token this server holds.
_BASE_ENV = ("PATH", "HOME", "USERPROFILE", "LANG", "LC_ALL", "SYSTEMROOT", "TEMP", "TMP")


class PostureGate:
    def __init__(self, gate: dict[str, Any] | None):
        self.gate = gate
        self._proc: subprocess.Popen[bytes] | None = None
        self._started = 0.0
        self._lock = threading.Lock()
        #: The workspace and organization ids the token signed in to, once admitted.
        #: Every later question carries them, so a revoked workspace refuses each call.
        self.account: dict[str, str] = {}

    def _start(self) -> subprocess.Popen[bytes]:
        assert self.gate is not None
        return subprocess.Popen(  # noqa: S603 - argv is the host's, never the bot's
            [*self.gate["argv"], "--serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={**{k: os.environ[k] for k in _BASE_ENV if k in os.environ}, **self.gate["env"]},
        )

    def permits(self, ids: dict[str, str]) -> bool:
        """Blocking: one question to the gate, yes only on its yes. Run it off the event loop."""
        return self.answer(ids) is True

    def answer(self, ids: dict[str, str]) -> bool | None:
        """Blocking: the gate's yes (True) or no (False), or None when it gave no
        answer: no gate, a gate that died, or a line that is not ``{"ok": <bool>}``."""
        if self.gate is None:
            return None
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
                self._proc.stdin.write(json.dumps({"ids": ids}).encode() + b"\n")
                self._proc.stdin.flush()
                verdict = json.loads(self._proc.stdout.readline() or b"null")
            except (OSError, ValueError):
                self._proc = None
                return None
        if not isinstance(verdict, dict) or not isinstance(verdict.get("ok"), bool):
            return None
        return verdict["ok"]

    def admit_account(self, ids: dict[str, str]) -> bool:
        """Blocking: whether the signed-in workspace may be used; kept when it may."""
        if not self.permits(ids):
            return False
        self.account = dict(ids)
        return True

    def conversation(self, conversation: str) -> bool:
        return self.permits({**self.account, CONVERSATION_LEAF: conversation})

    def conversation_answer(self, conversation: str) -> bool | None:
        """:meth:`conversation` as :meth:`answer` gives it: None for no answer."""
        return self.answer({**self.account, CONVERSATION_LEAF: conversation})

    def exit_when_account_revoked(self, every: float = REFRESH_S) -> None:
        """Stop this server once the policy refuses its workspace twice in a row.

        A tool call already asks the workspace each time; this covers what no tool
        call asks, the inbound messages. The host's respawn then meets the same
        refusal at start, so the server stays down until the policy admits it again.
        """
        # shortcut: polled, so inbound messages may still arrive for up to two
        # periods after a revocation; ask the gate on each inbound event if that matters.

        def watch() -> None:
            refused = 0
            while True:
                time.sleep(every)
                refused = 0 if self.permits(self.account) else refused + 1
                if refused >= 2:
                    sys.stderr.write("channel server: the workspace is no longer permitted\n")
                    os._exit(3)

        threading.Thread(target=watch, name="posture-account-watch", daemon=True).start()

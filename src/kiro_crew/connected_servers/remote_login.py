"""A harness's account sign-in for another machine, run on this computer.

Some harnesses can sign a machine without a browser in with the person's own
account: Claude Code's ``claude setup-token`` opens the browser here, takes the
person through their account's sign-in, and prints a long-lived token that
Claude Code reads from ``CLAUDE_CODE_OAUTH_TOKEN``. Which harnesses have one, the
command, the variable and the token's shape are the harness's own declaration
(:attr:`~kiro_crew.agent_sdk.host_auth.AgentAuthDeclaration.remote_login_argv`).

:class:`RemoteLogin` runs that command in a pseudo-terminal (the command draws a
terminal UI and reads a pasted code from it), reads the sign-in address it
prints, passes on a code the person pastes, and keeps the token it prints in
this computer's vault under the variable's name. A Kiro Crew Server finds it there
(:func:`kiro_crew.connected_servers.harness_sign_ins.local_value`) and *Enable* sends
it to that server. The token is never logged, never answered back, and the
output it was read from is dropped once it is found.

:class:`RemoteLogins` is the table of sign-ins in progress, one per harness, held
on the dashboard app (``dashboard/handlers/harness_remote_login.py``).
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

#: How long a sign-in may wait for the person before it is stopped.
LOGIN_TTL_SECONDS = 15 * 60
#: How long :meth:`RemoteLogin.wait_for_address` waits for the command to print one.
ADDRESS_WAIT_SECONDS = 30.0
#: Wide enough that the token and the address never wrap onto a second line.
_COLUMNS = 500
_ROWS = 50
#: The tail of output kept to search; the token and the address are far shorter.
_KEEP_CHARS = 64 * 1024

#: An OSC 8 hyperlink's target, the form the command prints its address in.
_OSC8_URL = re.compile(r"\x1b\]8;[^;\x07\x1b]*;(https://[^\x07\x1b\s]+)")
_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
#: A cursor move stands in for a space in the command's output, so it reads as one.
_CSI = re.compile(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]")
_PLAIN_URL = re.compile(r"https://[^\s\x1b\x07]+")
#: A refused sign-in, as the command says it (``OAuth error: That code wasn't ...``).
_REFUSED = re.compile(r"OAuth error:\s*([^\r\n]{1,300})")

STARTING = "starting"
WAITING = "waiting"
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"


class RemoteLoginError(Exception):
    """The sign-in cannot start; ``code`` is the answer's error code."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def plain_text(raw: str) -> str:
    """Terminal output as text: escape sequences dropped, cursor moves read as spaces."""
    return _CSI.sub(" ", _OSC.sub("", raw))


def sign_in_address(raw: str) -> str:
    """The first https address in the output, as the command links it, else as printed."""
    linked = _OSC8_URL.search(raw)
    if linked:
        return linked.group(1)
    plain = _PLAIN_URL.search(plain_text(raw))
    return plain.group(0) if plain else ""


def resolve_command(argv: tuple[str, ...]) -> list[str]:
    """``argv`` with its program found on PATH, or :class:`RemoteLoginError`."""
    found = shutil.which(argv[0])
    if not found:
        raise RemoteLoginError(f"{argv[0]} is not installed on this computer.", "NOT_INSTALLED")
    if sys.platform == "win32" and found.lower().endswith((".cmd", ".bat")):
        # A batch shim (an npm install) runs through its interpreter.
        return [os.environ.get("COMSPEC") or "cmd.exe", "/d", "/c", found, *argv[1:]]
    return [found, *argv[1:]]


class _Terminal:
    """The command in a pseudo-terminal: blocking ``read``, ``write``, ``stop``."""

    def __init__(self, argv: list[str], env: dict[str, str]) -> None:
        self._pty: Any = None
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._master = -1
        if sys.platform == "win32":
            from kiro_crew.conpty import WindowsPty

            self._pty = WindowsPty(argv, env=env, cols=_COLUMNS, rows=_ROWS)
            return
        import fcntl
        import pty
        import struct
        import termios

        master, slave = pty.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", _ROWS, _COLUMNS, 0, 0))
            self._proc = subprocess.Popen(
                argv,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                env=env,
                start_new_session=True,
                close_fds=True,
            )
        except BaseException:
            os.close(master)
            raise
        finally:
            os.close(slave)
        self._master = master

    def read(self) -> bytes:
        if self._pty is not None:
            return bytes(self._pty.read(4096))
        try:
            return os.read(self._master, 4096)
        except OSError:
            return b""

    def write(self, data: bytes) -> None:
        if self._pty is not None:
            self._pty.write(data)
        else:
            os.write(self._master, data)

    def stop(self) -> None:
        if self._pty is not None:
            try:
                self._pty.terminate()
            except Exception:  # noqa: BLE001 -- already gone
                logger.debug("remote login: terminal already gone", exc_info=True)
            return
        if self._proc is not None:
            from kiro_crew.platform_compat import kill_popen_tree

            kill_popen_tree(self._proc)
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                logger.debug("remote login: command did not exit after kill")
        if self._master >= 0:
            try:
                os.close(self._master)
            except OSError:
                pass
            self._master = -1


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env.update({"TERM": "xterm-256color", "COLUMNS": str(_COLUMNS), "LINES": str(_ROWS)})
    return env


def _save_to_vault(name: str, value: str) -> None:
    from kiro_crew.config.paths import config_dir
    from kiro_crew.secrets.vault import SecretVault

    SecretVault(config_dir()).set_sync(name, value)


@dataclass
class RemoteLogin:
    """One sign-in in progress. :meth:`start` runs it; the reader thread ends it."""

    harness: str
    env_name: str
    pattern: str
    argv: list[str]
    save: Callable[[str, str], None] = _save_to_vault
    clock: Callable[[], float] = time.monotonic
    id: str = field(default_factory=lambda: secrets.token_urlsafe(12))
    state: str = STARTING
    address: str = ""
    error: str = ""
    started: float = 0.0
    _output: str = ""
    _terminal: Optional[_Terminal] = None
    _changed: threading.Condition = field(default_factory=threading.Condition)

    def start(self, terminal: Optional[_Terminal] = None) -> None:
        self.started = self.clock()
        self._terminal = terminal or _Terminal(self.argv, _child_env())
        threading.Thread(target=self._pump, name="remote-login", daemon=True).start()

    def view(self) -> dict[str, Any]:
        """What the dashboard shows: never the token or the output."""
        out: dict[str, Any] = {"id": self.id, "harness": self.harness, "state": self.state}
        if self.address:
            out["url"] = self.address
        if self.error:
            out["error"] = self.error
        return out

    def expired(self) -> bool:
        return self.clock() - self.started > LOGIN_TTL_SECONDS

    def wait_for_address(self, timeout: float = ADDRESS_WAIT_SECONDS) -> None:
        with self._changed:
            self._changed.wait_for(lambda: self.state != STARTING, timeout=timeout)

    def send_code(self, code: str) -> None:
        """Type ``code`` where the command asks for it, and press Enter."""
        terminal = self._terminal
        if terminal is None or self.state != WAITING:
            return
        terminal.write(code.strip().encode("utf-8"))
        terminal.write(b"\r")

    def stop(self, state: str = CANCELLED, error: str = "") -> None:
        with self._changed:
            if self.state in (STARTING, WAITING):
                self.state, self.error = state, error
            self._output = ""
            self._changed.notify_all()
        terminal, self._terminal = self._terminal, None
        if terminal is not None:
            terminal.stop()

    def _pump(self) -> None:
        token_re = re.compile(self.pattern)
        while True:
            terminal = self._terminal
            if terminal is None:
                return
            chunk = terminal.read()
            if not chunk:
                break
            with self._changed:
                if self.state not in (STARTING, WAITING):
                    return
                self._output = (self._output + chunk.decode("utf-8", "replace"))[-_KEEP_CHARS:]
                text = plain_text(self._output)
                token = token_re.search(text)
                if self.state == STARTING:
                    self.address = sign_in_address(self._output)
                    if self.address:
                        self.state = WAITING
                        self._changed.notify_all()
            if token:
                self._finish(token.group(0))
                return
            refused = _REFUSED.search(text)
            if refused:
                self.stop(FAILED, refused.group(1).strip())
                return
        self.stop(FAILED, "The sign-in ended without a token. Try again.")

    def _finish(self, token: str) -> None:
        try:
            self.save(self.env_name, token)
        except Exception:  # noqa: BLE001 -- said to the person; the token is not logged
            logger.warning("remote login: the token could not be saved to the vault")
            self.stop(FAILED, "The token could not be saved to Secrets.")
            return
        self.stop(DONE)


class RemoteLogins:
    """The sign-ins in progress, at most one per harness; a new one stops the old."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_harness: dict[str, RemoteLogin] = {}

    def begin(self, login: RemoteLogin, terminal: Optional[_Terminal] = None) -> RemoteLogin:
        with self._lock:
            old = self._by_harness.get(login.harness)
            self._by_harness[login.harness] = login
        if old is not None:
            old.stop()
        login.start(terminal)
        return login

    def get(self, harness: str, login_id: str) -> Optional[RemoteLogin]:
        with self._lock:
            login = self._by_harness.get(harness)
        if login is None or not secrets.compare_digest(login.id, login_id):
            return None
        if login.expired():
            login.stop(FAILED, "The sign-in took too long. Start it again.")
        return login

    def stop_all(self) -> None:
        with self._lock:
            logins = list(self._by_harness.values())
            self._by_harness.clear()
        for login in logins:
            login.stop()


__all__ = [
    "ADDRESS_WAIT_SECONDS",
    "CANCELLED",
    "DONE",
    "FAILED",
    "LOGIN_TTL_SECONDS",
    "RemoteLogin",
    "RemoteLoginError",
    "RemoteLogins",
    "STARTING",
    "WAITING",
    "plain_text",
    "resolve_command",
    "sign_in_address",
]

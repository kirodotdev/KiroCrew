"""Windows ConPTY pseudo-terminal backend for the dashboard web terminal.

POSIX drives the terminal with ``pty``/``fork`` (see
``dashboard/handlers/terminal.py``). Windows has no such primitives; Windows 10
1809+ ships a real pseudo-console (ConPTY). Rather than hand-roll the fiddly
Win32 ``CreatePseudoConsole`` + ``STARTUPINFOEX`` dance via ctypes (which is
notoriously easy to get subtly wrong — the child silently fails to attach to
the pseudo-console), this wraps **pywinpty**, the maintained ConPTY binding.

pywinpty is a Windows-only dependency (declared under a ``platform_system ==
"Windows"`` marker in ``setup.cfg``, alongside ``tzdata``); it is never imported
or installed on macOS/Linux, so POSIX behavior is untouched.

``WindowsPty`` exposes exactly what the terminal handler needs from a PTY:
``read``/``write`` (blocking; the handler runs them in an executor), ``resize``,
``isalive``, ``exitstatus``, ``terminate``, and ``pid`` — with byte-oriented
read/write so the handler's redaction/streaming code is backend-agnostic.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


class WindowsPty:
    """A ConPTY-backed child process (PowerShell/cmd) via pywinpty."""

    def __init__(
        self,
        argv: list[str],
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        cols: int = 80,
        rows: int = 24,
    ) -> None:
        # Imported lazily so a POSIX import of this module (e.g. test collection)
        # never requires the Windows-only package.
        from winpty import PtyProcess  # type: ignore[import-not-found]

        self._p = PtyProcess.spawn(argv, cwd=cwd, env=env, dimensions=(rows, cols))

    @property
    def pid(self) -> int:
        return int(getattr(self._p, "pid", 0) or 0)

    def read(self, size: int = 4096) -> bytes:
        """Blocking read of up to *size* bytes; ``b""`` on EOF.

        pywinpty returns ``str`` and raises ``EOFError`` at end-of-stream; the
        handler works in bytes and treats ``b""`` as EOF, so translate here.
        """
        try:
            data = self._p.read(size)
        except EOFError:
            return b""
        except Exception:
            return b""
        if not data:
            return b""
        if isinstance(data, bytes):
            return data
        return data.encode("utf-8", errors="replace")

    def write(self, data: bytes) -> int:
        """Write *data* to the shell and return ``len(data)``.

        Once the shell has exited, pywinpty raises ``EOFError``, or the binding's
        ``WinptyError`` when the shell exits between pywinpty's liveness check and
        its native write. Input typed then has nowhere to go, so it is dropped and
        reported written, the way ``read`` turns ``EOFError`` into ``b""``: the
        caller keeps its socket and the reader's end of stream closes the tab. A
        write that fails while ``isalive`` answers True still raises. ``isalive``
        answers False when pywinpty's own check fails, as the session's liveness
        check in ``terminal_lifecycle`` reads it, so that write is dropped too, and
        each dropped write is logged at debug.
        """
        if isinstance(data, bytes):
            text = data.decode("utf-8", errors="replace")
        else:
            text = data
        try:
            self._p.write(text)
        except Exception:
            if self.isalive():
                raise
            logger.debug("ConPTY input dropped: shell exited or its check failed", exc_info=True)
        return len(data)

    def resize(self, cols: int, rows: int) -> None:
        try:
            self._p.setwinsize(rows, cols)
        except Exception:
            logger.debug("ConPTY resize failed", exc_info=True)

    def isalive(self) -> bool:
        try:
            return bool(self._p.isalive())
        except Exception:
            return False

    def exitstatus(self) -> int | None:
        """Exit code of the child once it is gone, or ``None`` when unresolved.

        pywinpty populates the code only after ``isalive()`` has answered
        ``False`` and reaped the child, so a caller polls liveness first and
        reads the status after. The read is guarded because an older binding
        exposes no such property, and a value that is not an integer is
        reported as unresolved rather than guessed at: an unknown status is
        answerable, a made-up code is not.
        """
        try:
            status = getattr(self._p, "exitstatus", None)
        except Exception:
            logger.debug("ConPTY exit status unavailable", exc_info=True)
            return None
        if status is None:
            return None
        try:
            return int(status)
        except (TypeError, ValueError):
            logger.debug("ConPTY exit status was not an integer: %r", status)
            return None

    def terminate(self, force: bool = True) -> None:
        try:
            self._p.terminate(force=force)
        except Exception:
            logger.debug("ConPTY terminate failed", exc_info=True)

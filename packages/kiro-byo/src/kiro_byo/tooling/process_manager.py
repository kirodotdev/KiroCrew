"""Long-running shell-process management for Kiro BYO native tools.

A ProcessManager is intentionally session-local.  The owning NativeToolRuntime
creates one manager and closes it with the ACP session, which makes process
ownership a structural property instead of a second authorization database.
Crew remains authoritative for user approval; this module owns only actual OS
resources, bounded output buffering and cleanup.
"""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .terminal_encoding import decode_terminal_output
from ..process_isolation import WindowsJobObject, child_environment, launch_owned_process


class ProcessError(RuntimeError):
    pass


class ByteRingBuffer:
    """Thread-safe bounded tail buffer for a process output stream."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max(4096, int(max_bytes))
        self._buf = bytearray()
        self._prefix = bytearray()
        self._lock = threading.Lock()
        self.total_bytes = 0
        self.truncated_bytes = 0

    def append(self, data: bytes) -> None:
        if not data:
            return
        with self._lock:
            self.total_bytes += len(data)
            if len(self._prefix) < 4:
                self._prefix.extend(data[:4-len(self._prefix)])
            # Discard before extending, so a large chunk cannot temporarily
            # allocate beyond the configured retained-output capacity.
            excess = max(0, len(self._buf) + len(data) - self.max_bytes)
            if len(data) >= self.max_bytes:
                self._buf = bytearray(data[-self.max_bytes:])
            else:
                if excess:
                    del self._buf[:excess]
                self._buf.extend(data)
            self.truncated_bytes += excess

    def snapshot_bytes(self) -> tuple[bytes, int]:
        """Return a bounded, atomic snapshot and the number of discarded bytes."""
        with self._lock:
            return bytes(self._buf), self.truncated_bytes

    def snapshot_context(self) -> tuple[bytes, int, bytes]:
        with self._lock:
            return bytes(self._buf), self.truncated_bytes, bytes(self._prefix)

    def compact(self, max_bytes: int) -> None:
        """Shrink retained history, including capacity, even during drain."""
        with self._lock:
            self.max_bytes = min(self.max_bytes, max(4096, int(max_bytes)))
            excess = max(0, len(self._buf) - self.max_bytes)
            if excess:
                self._buf = self._buf[excess:]
                self.truncated_bytes += excess

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {"total_bytes": self.total_bytes, "retained_bytes": len(self._buf),
                    "discarded_bytes": self.truncated_bytes}

    def tail_text(self, max_chars: int) -> str:
        limit = max(256, int(max_chars))
        # UTF-8 requires at most four bytes per character. Do not copy or
        # decode megabytes merely to return a short polling result.
        with self._lock:
            start = max(0, len(self._buf) - 4 * limit)
            data = bytes(memoryview(self._buf)[start:])
            offset = self.truncated_bytes + start
            prefix = bytes(self._prefix)
        dropped = offset > 0
        text = decode_terminal_output(data, prefix=prefix, offset=offset)
        if len(text) > limit:
            text = text[-limit:]
            dropped = True
        return f"[older output truncated]\n{text}" if dropped else text


@dataclass
class ProcessHandle:
    process_id: str
    proc: subprocess.Popen[bytes]
    command: str
    cwd: Path
    created_at: float
    stdout: ByteRingBuffer
    stderr: ByteRingBuffer
    state: str = "running"
    exit_code: int | None = None
    ended_at: float | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _readers: list[threading.Thread] = field(default_factory=list, repr=False)
    _stdin_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _stdin_failed: bool = field(default=False, repr=False)
    _job: WindowsJobObject | None = field(default=None, repr=False)

    @property
    def pid(self) -> int:
        return int(self.proc.pid)

    def refresh(self) -> None:
        code = self.proc.poll()
        if code is None:
            return
        with self._lock:
            self.exit_code = int(code)
            if self.state == "running":
                self.state = "exited"
            if self.ended_at is None:
                self.ended_at = time.time()
            if self._job is not None:
                self._job.close()
                self._job = None


class ProcessManager:
    """Own long-running process groups for one native-tool runtime/session."""

    def __init__(
        self,
        *,
        max_processes: int = 8,
        max_history: int = 16,
        buffer_bytes: int = 256 * 1024,
    ) -> None:
        self.max_processes = max(1, int(max_processes))
        self.max_history = max(4, int(max_history))
        self.buffer_bytes = max(4096, int(buffer_bytes))
        self._handles: dict[str, ProcessHandle] = {}
        self._lock = threading.RLock()
        self._closed = False

    @staticmethod
    def _reader(stream: Any, buffer: ByteRingBuffer) -> None:
        try:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    return
                buffer.append(chunk)
        except (OSError, ValueError):
            return
        finally:
            try:
                stream.close()
            except Exception:
                pass

    @staticmethod
    def _popen_kwargs(cwd: Path) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "cwd": cwd,
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "env": child_environment(),
            "bufsize": 0,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        return kwargs


    @staticmethod
    def _dispose_handle(handle: ProcessHandle) -> None:
        """Release owned pipes without closing a stream under an active reader.

        Python's file-object close can wait for a concurrent blocking read.
        A command may have exited while its child still inherits stdout or
        stderr, so closing the pipe *before* the reader exits could hang the
        ACP loop while pruning history. Reader threads own their stream close
        in ``_reader``; only close here once the corresponding reader is done.
        """
        stdin = handle.proc.stdin
        if stdin is not None and not handle._stdin_lock.locked():
            try:
                stdin.close()
            except (OSError, ValueError):
                pass
        for index, stream in enumerate((handle.proc.stdout, handle.proc.stderr)):
            # A failed Thread.start() can leave fewer readers than pipes.
            # Close unowned streams; never close a pipe under a live reader.
            reader = handle._readers[index] if index < len(handle._readers) else None
            if stream is not None and (reader is None or not reader.is_alive()):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass

    def _prune_completed(self) -> None:
        completed: list[ProcessHandle] = []
        for handle in self._handles.values():
            handle.refresh()
            if handle.state != "running":
                handle.stdout.compact(64 * 1024)
                handle.stderr.compact(64 * 1024)
                completed.append(handle)
        completed.sort(key=lambda item: item.created_at, reverse=True)
        stale = completed[self.max_history :]
        for handle in stale:
            self._handles.pop(handle.process_id, None)
            self._dispose_handle(handle)

    def _live_count(self) -> int:
        count = 0
        for handle in self._handles.values():
            handle.refresh()
            if handle.state == "running":
                count += 1
        return count

    def start(self, argv: list[str], *, command: str, cwd: Path, initial_wait_ms: int = 120) -> ProcessHandle:
        with self._lock:
            if self._closed:
                raise ProcessError("process manager is closed")
            self._prune_completed()
            if self._live_count() >= self.max_processes:
                raise ProcessError(f"maximum concurrent long-running processes reached ({self.max_processes})")
            try:
                proc, job = launch_owned_process(argv, self._popen_kwargs(cwd))
            except OSError as exc:
                raise ProcessError(f"failed to start process: {exc}") from exc
            process_id = "proc_" + uuid.uuid4().hex[:16]
            handle = ProcessHandle(
                process_id=process_id,
                proc=proc,
                command=command,
                cwd=cwd,
                created_at=time.time(),
                stdout=ByteRingBuffer(self.buffer_bytes),
                stderr=ByteRingBuffer(self.buffer_bytes),
                _job=job,
            )
            try:
                assert proc.stdout is not None and proc.stderr is not None
                for stream, target, label in (
                    (proc.stdout, handle.stdout, "stdout"),
                    (proc.stderr, handle.stderr, "stderr"),
                ):
                    thread = threading.Thread(
                        target=self._reader,
                        args=(stream, target),
                        name=f"kiro-byo-{process_id}-{label}",
                        daemon=True,
                    )
                    thread.start()
                    handle._readers.append(thread)
            except BaseException:
                # The process has not entered our registry yet. Without this
                # rollback a failed reader launch leaves an unowned shell
                # process behind (and can leak pipes / a Windows Job handle).
                self._kill_tree(handle, force=True)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._kill_tree(handle, force=True)
                if handle._job is not None:
                    handle._job.close()
                    handle._job = None
                self._dispose_handle(handle)
                raise
            self._handles[process_id] = handle
        if initial_wait_ms > 0:
            time.sleep(min(initial_wait_ms, 2000) / 1000.0)
        handle.refresh()
        with self._lock:
            self._prune_completed()
        return handle

    def get(self, process_id: str) -> ProcessHandle:
        with self._lock:
            handle = self._handles.get(process_id)
        if handle is None:
            raise ProcessError(f"unknown process_id: {process_id}")
        handle.refresh()
        return handle

    @staticmethod
    def _kill_tree(handle: ProcessHandle, *, force: bool) -> None:
        proc = handle.proc
        if proc.poll() is not None:
            return
        if os.name == "nt":
            if force and handle._job is not None:
                handle._job.terminate()
                return
            command = ["taskkill", "/PID", str(proc.pid), "/T"]
            if force:
                command.append("/F")
            try:
                subprocess.run(
                    command,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
                if proc.poll() is not None:
                    return
            except Exception:
                pass
            try:
                if force:
                    proc.kill()
                else:
                    proc.terminate()
            except OSError:
                pass
            return
        try:
            # POSIX-only process-group kill. The non-POSIX branch is handled
            # above; mypy's Windows stubs lack killpg/SIGKILL, so ignore here.
            os.killpg(proc.pid, signal.SIGKILL if force else signal.SIGTERM)  # type: ignore[attr-defined]
        except (OSError, ProcessLookupError):
            try:
                if force:
                    proc.kill()
                else:
                    proc.terminate()
            except OSError:
                pass

    def send_stdin(self, process_id: str, data: str, *, append_newline: bool = False) -> ProcessHandle:
        handle = self.get(process_id)
        if handle.state != "running" or handle.proc.stdin is None:
            raise ProcessError(f"process is not accepting stdin: {process_id}")
        try:
            payload = (data + ("\n" if append_newline else "")).encode("utf-8")
        except UnicodeError as exc:
            raise ProcessError("stdin is not valid UTF-8 text") from exc
        if len(payload) > 64 * 1024:
            raise ProcessError("stdin exceeds 64 KiB per call; split input")
        if handle._stdin_failed or not handle._stdin_lock.acquire(blocking=False):
            raise ProcessError("process stdin is unavailable or another write is in progress")
        failure: list[Exception] = []
        done = threading.Event()
        stream = handle.proc.stdin

        def write_all() -> None:
            try:
                pending = memoryview(payload)
                while pending:
                    count = stream.write(pending)
                    if not count:
                        raise OSError("stdin made no write progress")
                    pending = pending[count:]
                stream.flush()
            except (OSError, ValueError) as exc:
                failure.append(exc)
            finally:
                handle._stdin_lock.release()
                done.set()

        worker = threading.Thread(target=write_all, daemon=True)
        try:
            worker.start()
        except BaseException:
            handle._stdin_lock.release()
            raise
        if not done.wait(timeout=2.0):
            # Raw pipe writes can block indefinitely if the child ignores stdin.
            # Cancel this owned process tree, not a host or unrelated process.
            # The caller is told partial input may have been delivered.
            handle._stdin_failed = True
            self._kill_tree(handle, force=True)
            done.wait(timeout=0.5)
            handle.refresh()
            raise ProcessError("stdin timed out; partial input may have been delivered; termination of the owned process was requested")
        if failure:
            handle.refresh()
            raise ProcessError(f"failed to write process stdin: {failure[0]}") from failure[0]
        return handle

    def terminate(self, process_id: str, *, force: bool = False, grace_seconds: float = 2.0) -> ProcessHandle:
        handle = self.get(process_id)
        if handle.state != "running":
            return handle
        self._kill_tree(handle, force=force)
        if not force:
            try:
                handle.proc.wait(timeout=max(0.05, min(float(grace_seconds), 10.0)))
            except subprocess.TimeoutExpired:
                self._kill_tree(handle, force=True)
        try:
            handle.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            # Still alive after the grace/force sequence: issue one last-resort
            # force kill so the slot is not held forever.
            self._kill_tree(handle, force=True)
        handle.refresh()
        with handle._lock:
            if handle.state != "running":
                handle.state = "killed" if force else "terminated"
                if handle.ended_at is None:
                    handle.ended_at = time.time()
            elif handle.proc.poll() is None:
                # The OS has not confirmed process exit. Do not release a live
                # process slot or report success: a failed kill must remain
                # observable so the caller can intervene or retry cleanup.
                raise ProcessError(f"process is still running after termination attempts: {process_id}")
        return handle

    def snapshot(self, process_id: str, *, max_chars: int = 12000) -> dict[str, Any]:
        handle = self.get(process_id)
        return self._snapshot_handle(handle, max_chars=max_chars)

    @staticmethod
    def _snapshot_handle(handle: ProcessHandle, *, max_chars: int = 12000) -> dict[str, Any]:
        handle.refresh()
        if handle.state != "running":
            handle.stdout.compact(64 * 1024)
            handle.stderr.compact(64 * 1024)
        return {
            "process_id": handle.process_id,
            "pid": handle.pid,
            "state": handle.state,
            "exit_code": handle.exit_code,
            "command": handle.command,
            "cwd": str(handle.cwd),
            "created_at": handle.created_at,
            "ended_at": handle.ended_at,
            "stdout": handle.stdout.tail_text(max_chars),
            "stderr": handle.stderr.tail_text(max_chars),
            "stdout_stats": handle.stdout.stats(),
            "stderr_stats": handle.stderr.stats(),
            "output_draining": any(reader.is_alive() for reader in handle._readers),
        }

    def list(self, *, max_chars: int = 1000) -> list[dict[str, Any]]:
        with self._lock:
            self._prune_completed()
            handles = list(self._handles.values())
        return [self._snapshot_handle(handle, max_chars=max_chars) for handle in handles]

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            ids = list(self._handles)
        for process_id in ids:
            try:
                self.terminate(process_id, force=False, grace_seconds=0.5)
            except ProcessError:
                pass
        with self._lock:
            handles = list(self._handles.values())
        for handle in handles:
            if handle._job is not None:
                handle._job.close()
                handle._job = None
            self._dispose_handle(handle)
        with self._lock:
            for handle in handles:
                handle.refresh()
                if handle.state != "running":
                    self._handles.pop(handle.process_id, None)

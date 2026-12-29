"""Whether the process a record names is still running, keyed on its identity (seam level 27).

An app that writes a record while it works (a run marker naming the process that holds
a job) must later tell a live writer from a dead one, and a PID alone cannot: once the
writer exits, the kernel may hand its PID to an unrelated process. The gateway keys its
own records on the PID, the PID domain it is meaningful in (host name, plus the PID
namespace on Linux) and the process's start identity, and these are its two readers of
that key, by reference to ``dashboard.crash_dump_store``.

They read and answer, and signal nothing: no process is stopped, waited for or
listed, and the answer is about one PID the caller already holds, which any process of
the same user can probe itself.
"""

from __future__ import annotations


def current_process_identity() -> tuple[str, str | None]:
    """``(pid_domain, start_id)`` of the calling process, to record beside its PID.

    ``kiro_crew.dashboard.crash_dump_store.current_process_identity``, the key the
    gateway writes into its own records: the PID domain, and the process's start
    identity or ``None`` where this platform cannot read one. Store both with
    ``os.getpid()`` and hand all three back to :func:`pid_identity_alive`.
    """
    from kiro_crew.dashboard import crash_dump_store

    return crash_dump_store.current_process_identity()


def pid_identity_alive(pid: int, pid_domain: str | None, start_id: str | None) -> bool | None:
    """Whether the process a recorded ``(pid, pid_domain, start_id)`` names is alive.

    ``kiro_crew.dashboard.crash_dump_store.pid_identity_alive``, three answers:
    ``None`` when the PID belongs to a domain this process cannot probe (another host
    or PID namespace), ``False`` when the PID is gone or now names a process with a
    different start identity (the PID was reused), and ``True`` when it is this
    process or a live process whose start identity matches, or cannot be compared on
    either side, which is the conservative direction. A ``None`` *pid_domain* is
    probed locally.

    *pid* must be a positive ``int`` and each identity part a ``str`` or ``None``;
    anything else raises ``TypeError`` or ``ValueError`` before anything is probed.
    """
    if isinstance(pid, bool) or not isinstance(pid, int):
        raise TypeError("pid must be an int")
    if pid <= 0:
        raise ValueError("pid must be positive")
    for part in (pid_domain, start_id):
        if part is not None and not isinstance(part, str):
            raise TypeError("pid_domain and start_id must each be a str or None")
    from kiro_crew.dashboard import crash_dump_store

    return crash_dump_store.pid_identity_alive(pid, pid_domain, start_id)


__all__ = ["current_process_identity", "pid_identity_alive"]

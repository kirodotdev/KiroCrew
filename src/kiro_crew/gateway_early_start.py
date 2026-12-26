"""Children whose answers ``kirocrew gateway`` needs, run while its big imports load.

``mise env --json`` and ``git rev-parse`` each take tens to hundreds of milliseconds in
a child process. ``gateway_entry.start`` starts both here, right before it imports
``cli_server`` and ``dashboard.state``, and takes each answer where the start needs it: the
build info before the lock, and the mise environment as the first step of
``cli_server._gateway``, before that process starts any other child. A staged start does the
same behind its page (:mod:`kiro_crew.staged_start`).

Called only once the process may have a second thread and a child: after the malloc
arena cap and the one-thread numpy load, and after the inherited Crashpad port, stall
alarm and children are dealt with.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from concurrent.futures import Future
from typing import NamedTuple, TypeVar

from kiro_crew.env import mise_env_changes

_T = TypeVar("_T")


class EarlyStart(NamedTuple):
    """The answers under way, one future each."""

    #: What :func:`kiro_crew.env.mise_env_changes` answers for this process's environment
    #: as it was when the child started. The taker sets it, on the main thread.
    mise: Future[dict[str, str]]
    #: ``(branch, short_commit)``, for ``dashboard.state.set_build_info``.
    build_info: Future[tuple[str, str]]


def start_early(build_info: Callable[[], tuple[str, str]]) -> EarlyStart:
    """Start both children, each waited for on its own daemon thread."""
    environ = dict(os.environ)
    return EarlyStart(
        mise=_on_a_thread("kc-early-mise", lambda: mise_env_changes(environ)),
        build_info=_on_a_thread("kc-early-build-info", build_info),
    )


def _on_a_thread(name: str, ask: Callable[[], _T]) -> Future[_T]:
    """*ask*'s answer, or what it raised, as a future.

    A daemon thread, so a start the gateway lock refuses exits without waiting for
    it. A host that refuses the thread gets the answer inline. A taker that is cancelled
    (a Ctrl-C) leaves the future running, so the thread can still answer it.
    """
    answer: Future[_T] = Future()
    answer.set_running_or_notify_cancel()

    def run() -> None:
        try:
            answer.set_result(ask())
        except BaseException as exc:  # noqa: BLE001 -- handed to whoever takes the answer
            answer.set_exception(exc)

    try:
        threading.Thread(target=run, name=name, daemon=True).start()
    except RuntimeError:
        run()
    return answer

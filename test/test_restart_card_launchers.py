"""The restart card's press restarts through every way Kiro Crew runs.

The press holds each asking chat's note (``pending_restart.pressed``), and the restart
keeps it with the chats' session yeses in one record (``kept_session_yeses``); then
``_restart_gateway`` ends the way its launcher needs. A terminal, a systemd user service and a launchd agent replace the
process in place, so the pid the service manager tracks stays. So does the desktop
app's own gateway on macOS and Linux, whose window waits for it and reloads. On
Windows ``execv`` starts a new process, and the desktop app's own child exits with
``DESKTOP_RESTART_EXIT_CODE`` for the app to start it again. Each test runs the real
restart to its real ending, with only the exec and the exit stood in for, and then
reads the record back the way the next image's boot does. An exec the kernel refuses
ends the record again, since no next image follows.

The card does not use the desktop app's own Restart (``gateway:restart``): that stop
records the chats it cuts as a stop's, which a start on the same build does not
resume, and writes no session yeses.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from own_thread_patch_helpers import patch_on_this_thread
from test_chat_trust_restart_notice import home  # noqa: F401
from test_chat_trust_restart_notice import KEY, _new_process

from kiro_crew import kept_grants, platform_compat, platform_compat_runtime, shutdown_event
from kiro_crew.dashboard import chat as dashboard_chat
from kiro_crew.dashboard import kept_session_yeses, pending_restart
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.handlers import updates
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.update_boot_apply import DESKTOP_HOSTED_ENV

pytestmark = pytest.mark.usefixtures("home")

CARD = "card-restart-1"
NOTE = "Check that answers are short, then summarise the thread."
KINDS = frozenset({"permissions"})
EXE = sys.executable
#: The desktop app's pid, as the gateway it starts sees its parent.
_APP = 4321


class _Ended(BaseException):
    """The process ends here: nothing after this step runs."""


def _on_disk() -> list[str]:
    """Whether the restart's record is written, at the moment the process ends."""
    folder = kept_grants.kept_dir()
    return [name for name in (kept_grants.SESSION_YESES_RECORD,) if (folder / name).is_file()]


@pytest.fixture
def ending(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """How the restart ends (``("exec", path, argv)`` or ``("exit", code)``), recorded.

    The steps before the ending run for real; the stall alarm and the history save are
    not what these tests watch, and the alarm is the test worker's own timer here.
    """
    out: list[Any] = []

    def _exit(code: int) -> None:
        out.append(("exit", code, _on_disk()))
        raise _Ended

    def _execv(path: str, argv: list[str]) -> None:
        out.append(("exec", path, list(argv), _on_disk()))

    monkeypatch.setattr(updates, "resolve_restart_launcher", lambda: None)
    monkeypatch.setattr(platform_compat, "execv_target_available", lambda _exe: True)
    monkeypatch.setattr(updates, "flush_breadcrumb_writes", lambda _timeout: None)
    monkeypatch.setattr(dashboard_chat, "save_all_slots_to_history", lambda _state: None)
    monkeypatch.setattr(platform_compat_runtime, "_disarm_process_alarm_before_exec", lambda: None)
    monkeypatch.setattr(platform_compat_runtime, "hard_exit", _exit)
    # The restart as it runs on macOS and Linux, whatever this host is. Set through the
    # facade, so every module of the family that holds the flag reads the same answer.
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "IS_POSIX", True)
    # The records it writes set their mode, which a Windows host has no call for.
    if not hasattr(os, "fchmod"):
        monkeypatch.setattr(os, "fchmod", lambda _fd, _mode: None, raising=False)
    # Nor a folder to open and sync, which the record's end does under the POSIX flag.
    if not hasattr(os, "O_DIRECTORY"):
        monkeypatch.setattr(kept_grants, "fsync_dir", lambda _path, *, best_effort=False: None)
    monkeypatch.setattr(sys, "argv", ["kirocrew", "gateway"])
    # Set, then removed, so each one's undo removes what the restart writes there.
    for name in (
        platform_compat.DESKTOP_RESTARTS_ENV,
        platform_compat.REEXEC_CHILDREN_ENV,
        DESKTOP_HOSTED_ENV,
    ):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    shutdown_event.clear()
    with (
        patch_on_this_thread("os.execv", side_effect=_execv),
        patch_on_this_thread("os.getppid", return_value=_APP),
    ):
        yield out
    shutdown_event.clear()


def _windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The restart as it runs on Windows, set for the whole family through the facade."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)


async def _press_and_restart() -> str:
    """The press's restart step, running the restart. Returns the chat's session."""
    slot = _ChatSlot(KEY)
    slot._session_approvals = set(KINDS)
    state = SimpleNamespace(
        _slots={KEY: slot},
        _gateway_restart_in_progress=False,
        push_update_progress=Mock(),
        sessions=SimpleNamespace(close_all=_closed),
    )
    card = {"id": CARD, "params": {"asking": {KEY: NOTE}}}
    try:
        assert await pending_restart.run_restart_step(
            state, card, lambda: updates._restart_gateway(state, resolver=lambda: EXE)
        )
    finally:
        assert state._gateway_restart_in_progress is False
    return effective_session_key(slot)


async def _closed(*_args: Any, **_kwargs: Any) -> None:
    return None


def _next_image_reads_both(session: str) -> None:
    """The next image's boot: the yeses for the chat's session, the note for the chat."""
    _new_process()
    assert kept_session_yeses.take() == ({KEY: (session, KINDS)}, (CARD, {KEY: NOTE}))


BOTH = [kept_grants.SESSION_YESES_RECORD]


def _python(argv0: str = EXE) -> list[str]:
    """The argument vector of ``<EXE> -m kiro_crew gateway``, as the restart builds it."""
    argv = platform_compat.isolated_python_argv("-P", "-m", "kiro_crew", "gateway", executable=EXE)
    return [argv0, *argv[1:]]


@pytest.mark.asyncio
async def test_the_restart_card_on_a_terminal(ending: list[Any]) -> None:
    session = await _press_and_restart()

    assert ending == [("exec", EXE, _python(), BOTH)]
    _next_image_reads_both(session)


@pytest.mark.parametrize(
    "manager, variable",
    [("systemd", "INVOCATION_ID"), ("launchd", "XPC_SERVICE_NAME")],
)
@pytest.mark.parametrize("launcher", [False, True], ids=["python", "edition launcher"])
@pytest.mark.asyncio
async def test_the_restart_card_on_a_service_manager(
    ending: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    manager: str,
    variable: str,
    launcher: bool,
) -> None:
    """In place: the service manager still tracks the one pid, with the unit's environment."""
    monkeypatch.setenv("KIROCREW_SERVICE_MANAGED", "1")
    monkeypatch.setenv(variable, f"{manager}-unit")
    stable = str(tmp_path / "kirocrew")
    if launcher:
        monkeypatch.setattr(updates, "resolve_restart_launcher", lambda: stable)

    session = await _press_and_restart()

    if launcher:
        assert ending == [("exec", stable, [stable, "gateway"], BOTH)]
    else:
        assert ending == [("exec", EXE, _python(), BOTH)]
    assert os.environ["KIROCREW_SERVICE_MANAGED"] == "1"
    _next_image_reads_both(session)


@pytest.mark.asyncio
async def test_the_restart_card_on_the_desktop_app(
    ending: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """macOS and Linux: the app sets no restart variable there, so the gateway execs in place."""
    monkeypatch.setenv(DESKTOP_HOSTED_ENV, "1")

    assert await pending_restart._restart_refusal() is None, "the card has its Apply"
    session = await _press_and_restart()

    assert ending == [("exec", EXE, _python(), BOTH)]
    _next_image_reads_both(session)


@pytest.mark.asyncio
async def test_the_restart_card_on_the_windows_desktop_app(
    ending: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app's own child exits for the app to start it again; the new process reads both."""
    _windows(monkeypatch)
    monkeypatch.setenv(DESKTOP_HOSTED_ENV, "1")
    monkeypatch.setenv(platform_compat.DESKTOP_RESTARTS_ENV, str(_APP))

    with pytest.raises(_Ended):
        await _press_and_restart()

    assert ending == [("exit", platform_compat.DESKTOP_RESTART_EXIT_CODE, BOTH)]
    slot = _ChatSlot(KEY)
    _next_image_reads_both(effective_session_key(slot))


@pytest.mark.asyncio
async def test_the_restart_card_on_windows_in_a_terminal(
    ending: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``execv`` starts a new process there and ends this one: the records carry over."""
    _windows(monkeypatch)

    session = await _press_and_restart()

    assert ending == [("exec", EXE, _python(os.path.basename(EXE)), BOTH)]
    _next_image_reads_both(session)


@pytest.mark.asyncio
async def test_a_user_stop_before_the_next_start_drops_both(ending: list[Any]) -> None:
    """The one exit that ends them, whichever launcher started the next image."""
    await _press_and_restart()
    assert kept_grants.mark_user_stop("ctrl_c")

    _new_process()
    assert kept_session_yeses.take() == ({}, None)


@pytest.mark.asyncio
async def test_an_exec_the_kernel_refuses_ends_the_record_before_the_exit(
    ending: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """This process goes on until it exits, and no next image is the restart's to hand
    the yeses and the notes to: the record is gone by the exit, as the wake marks are."""

    def _refuse(*_a: Any, **_k: Any) -> None:
        raise OSError(8, "Exec format error")

    async def _exit(_target: Any) -> None:
        ending.append(("exit after a refused exec", _on_disk()))

    monkeypatch.setattr(updates, "reexec_python_module", _refuse)
    monkeypatch.setattr(updates, "exit_after_failed_restart_exec", _exit)

    await _press_and_restart()

    assert ending == [("exit after a refused exec", [])]
    _new_process()
    assert kept_session_yeses.take() == ({}, None)

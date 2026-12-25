"""``_spawn_exec_shim.py``: the group anchor paths its subprocess-driven suites leave unmeasured.

Those suites run the shim as ``python -I -S -c <source>``, so ``_start_group_anchor`` (its
parent side included), the ``--group-anchor-fd=`` parse and the anchor's start in ``main()``
execute where this process's coverage cannot see them. Here the anchor's OS seams (``fork``,
``waitpid``, ``dup2``, ``open``, ``close``, ``execv``, ``_exit``, ``signal.signal``, the
descriptor sweep) and ``main()``'s ``setsid`` and ``chdir`` are replaced on the module under
test: nothing forks, closes or execs in the pytest worker. POSIX only, as
``test_spawn_exec_shim.py``: the shim never runs on Windows.
"""

from __future__ import annotations

import errno
import os
import sys
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest

from kiro_crew import _spawn_exec_shim as shim
from kiro_crew.testing.ids import UNALLOCATABLE_PID

pytestmark = pytest.mark.skipif(os.name != "posix", reason="the spawn shim runs on POSIX only")

_FD = 7  # the pipe's read end, as the caller passes it
_NULL = 9  # what opening the null device returns
_IGN = object()
_SIGNALS = ("SIGHUP", "SIGINT", "SIGQUIT", "SIGTERM")


class _Exited(Exception):
    """Raised by the fake ``os._exit``, so a test sees where a forked copy ends."""


def _fake_os(monkeypatch: pytest.MonkeyPatch, **fakes: Any) -> None:
    """Give the shim its own copy of ``os``, with these attributes replaced."""
    monkeypatch.setattr(shim, "os", SimpleNamespace(**{**vars(os), **fakes}))


def _host(monkeypatch: pytest.MonkeyPatch, *forks: Any, leads_group: bool = True) -> mock.Mock:
    """One mock recording, in order, every step the anchor takes.

    ``forks`` are what successive ``fork()`` calls return, or raise. The anchor
    imports ``signal`` when called, so it gets a fake from ``sys.modules`` and
    the worker's own handlers are never touched. ``leads_group`` is whether the
    shim leads its own process group, as it does after the spawn's new session.
    """
    host = mock.Mock()
    host.fork.side_effect = list(forks)
    host.open.return_value = _NULL
    host.execv.side_effect = OSError(errno.ENOENT, "no sh")
    host._exit.side_effect = _Exited
    names = "fork waitpid close dup2 open execv _exit"
    _fake_os(
        monkeypatch,
        getpid=lambda: 4242,
        getpgrp=lambda: 4242 if leads_group else 4241,
        **{name: getattr(host, name) for name in names.split()},
    )
    monkeypatch.setattr(shim, "_close_inherited_fds", host.close_inherited_fds)
    fake_signal = SimpleNamespace(SIG_IGN=_IGN, signal=host.signal, **{n: n for n in _SIGNALS})
    monkeypatch.setitem(sys.modules, "signal", fake_signal)
    return host


def _stop_at_exec(order: list[Any]) -> Any:
    def execv(path: bytes, _argv: list[bytes]) -> None:
        order.append(("exec", path))
        raise OSError(errno.EACCES, "stop here")

    return execv


@pytest.mark.parametrize("raw", ["x", "-1"])
def test_a_malformed_group_anchor_fd_is_refused_before_anything_runs(monkeypatch, capsys, raw):
    ran: list[Any] = []
    _fake_os(monkeypatch, execv=lambda *args: ran.append(args))
    monkeypatch.setattr(shim, "_start_group_anchor", ran.append)
    assert shim.main([f"--group-anchor-fd={raw}", "--", "/bin/true"]) == shim._EXEC_FAILED
    assert ran == []
    assert f"spawn shim: bad --group-anchor-fd={raw!r}" in capsys.readouterr().err


def test_main_starts_the_anchor_after_the_session_step_and_before_chdir_limits_and_exec(
    monkeypatch, capsys
):
    order: list[Any] = []
    _fake_os(
        monkeypatch,
        setsid=lambda: order.append("setsid"),
        chdir=lambda path: order.append(("chdir", path)),
        execv=_stop_at_exec(order),
    )
    monkeypatch.setattr(shim, "_start_group_anchor", lambda fd: order.append(("anchor", fd)))
    monkeypatch.setattr(shim, "_close_inherited_fds", lambda: order.append("close"))
    monkeypatch.setattr(shim, "_apply_rlimits", lambda _pairs: order.append("limits"))
    argv = [f"--group-anchor-fd={_FD}", "--setsid", "--chdir=/srv/hook", "--close-fds"]
    assert shim.main([*argv, "--", "/bin/true"]) == shim._EXEC_FAILED
    assert order == [
        "setsid",
        ("anchor", _FD),
        ("chdir", "/srv/hook"),
        "close",
        "limits",
        ("exec", b"/bin/true"),
    ]
    assert "cannot execute" in capsys.readouterr().err


_REAPED = [mock.call.fork(), mock.call.waitpid(UNALLOCATABLE_PID, 0), mock.call.close(_FD)]


@pytest.mark.parametrize(
    ("fork", "wait_error", "close_error", "expected"),
    [
        pytest.param(UNALLOCATABLE_PID, None, None, _REAPED, id="forked"),
        pytest.param(
            OSError(errno.EAGAIN, "no fork"),
            None,
            None,
            [mock.call.fork(), mock.call.close(_FD)],
            id="fork-failed",
        ),
        pytest.param(
            UNALLOCATABLE_PID,
            OSError(errno.ECHILD, "no child"),
            OSError(errno.EBADF, "bad fd"),
            _REAPED,
            id="wait-and-close-failed",
        ),
    ],
)
def test_the_shim_reaps_the_forked_child_closes_its_copy_of_the_fd_and_returns(
    monkeypatch, fork, wait_error, close_error, expected
):
    host = _host(monkeypatch, fork)
    host.waitpid.side_effect, host.close.side_effect = wait_error, close_error
    assert shim._start_group_anchor(_FD) is None
    assert host.mock_calls == expected


#: The forked child's steps up to its second fork: the signals are ignored before
#: any descriptor moves, the pipe goes onto stdin and the null device onto stdout
#: and stderr, and only then is every inherited descriptor above stderr closed.
_ANCHOR_SETUP = [
    mock.call.fork(),
    *(mock.call.signal(name, _IGN) for name in _SIGNALS),
    mock.call.dup2(_FD, 0),
    mock.call.open(os.devnull, os.O_WRONLY),
    mock.call.dup2(_NULL, 1),
    mock.call.dup2(_NULL, 2),
    mock.call.close_inherited_fds(),
    mock.call.fork(),
]


#: The anchor's reader: it leaves on the release line and reads past a probe's empty one.
_READER = 'while IFS= read -r line; do [ "$line" = release ] && exit 0; done'


@pytest.mark.parametrize(
    ("leads_group", "script"),
    [
        pytest.param(True, _READER + "; kill -9 0", id="own-group"),
        pytest.param(False, _READER, id="callers-group"),
    ],
)
def test_the_anchor_becomes_sh_on_the_pipe_and_exits_when_sh_cannot_run(
    monkeypatch, leads_group, script
):
    """The group kill at end of file is added only when the command has a group of
    its own: a group shared with the caller is the caller's, not the anchor's."""
    host = _host(monkeypatch, 0, 0, leads_group=leads_group)
    with pytest.raises(_Exited):
        shim._start_group_anchor(_FD)
    assert host.mock_calls == [
        *_ANCHOR_SETUP,
        mock.call.execv("/bin/sh", ["sh", "-c", script]),
        mock.call._exit(0),
    ]


@pytest.mark.parametrize(
    "second_fork", [UNALLOCATABLE_PID, OSError(errno.EAGAIN, "no fork")], ids=["forked", "failed"]
)
def test_the_middle_process_exits_and_never_returns_into_main(monkeypatch, second_fork):
    """A copy returning into main() would exec the hook's command a second time."""
    host = _host(monkeypatch, 0, second_fork)
    with pytest.raises(_Exited):
        shim._start_group_anchor(_FD)
    assert host.mock_calls == [*_ANCHOR_SETUP, mock.call._exit(0)]

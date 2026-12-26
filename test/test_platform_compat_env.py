"""``processes_with_env`` where no real process is needed; ``test_cloud_aws.py`` reads real ones."""

from __future__ import annotations

import os
import signal
import sys
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat_env
from kiro_crew.testing.ids import unallocatable_pids

CLI, ZOMBIE, OTHER, HIDDEN = unallocatable_pids(4)


@pytest.mark.skipif(sys.platform == "win32", reason="os.getpgrp")
def test_macos_reads_the_callers_group(monkeypatch):
    environs = {CLI: [b"A=1", b"MARK=x"], ZOMBIE: [b"MARK=x"], OTHER: [b"MARK=xy"]}
    environs[os.getpid()] = [b"MARK=x"]
    groups: list[int] = []

    def members(pgid):
        groups.append(pgid)
        pids = (CLI, ZOMBIE, OTHER, HIDDEN, os.getpid())
        return [SimpleNamespace(pid=pid, zombie=pid == ZOMBIE) for pid in pids]

    monkeypatch.setattr(platform_compat_env, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(platform_compat_env, "darwin_pgroup_members", members)
    monkeypatch.setattr(platform_compat_env, "darwin_process_environ", environs.get)
    monkeypatch.setattr(platform_compat_env, "get_process_start_id", lambda pid: f"s{pid}")
    assert platform_compat_env.processes_with_env("MARK", "x") == [(CLI, f"s{CLI}")]
    assert groups == [os.getpgrp()]


@pytest.mark.skipif(sys.platform == "win32", reason="SIGSTOP")
def test_a_host_without_pidfds_pauses_and_signals_nothing(monkeypatch):
    sent: list[int] = []
    monkeypatch.setattr(platform_compat_env, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(
        platform_compat_env, "signal_pid_pinned", lambda pid, start, sig: bool(sent.append(sig))
    )
    assert platform_compat_env.terminate_paused(CLI, "s") == []
    assert sent == [signal.SIGSTOP], "refused, so nothing follows it"


def test_a_host_with_no_reader_finds_nothing(monkeypatch):
    monkeypatch.setattr(platform_compat_env, "sys", SimpleNamespace(platform="win32"))
    assert platform_compat_env.processes_with_env("MARK", "x") == []

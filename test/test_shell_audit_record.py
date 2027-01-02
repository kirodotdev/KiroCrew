"""The gateway writes the bundled shell-audit hook's record itself, and only that hook's.

Where Crew fires an agent spec's hooks, the gateway appends the bundled ``postToolUse``
audit hook's record itself instead of building a sandbox plan and starting a sandboxed
``sh`` + ``python3`` per shell call. These tests pin the two promises that makes: the record is the same bytes in the
same file and order as the shipped command writes, and only the shipped entry in its
own spec slot takes it, so a person's own hook, even one with the same command, still
runs as a sandboxed hook.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.agent_sdk.spec_hooks import _OBJECT_EVENT_TO_HOOK_EVENT
from kiro_crew.hooks import HOOK_EVENT_POST_TOOL_USE, ScriptHook, _hook_subprocess_env
from kiro_crew.shell_audit_log import previous_windows_audit_hook_command
from kiro_crew.shell_audit_record import (
    _bundled_audit_entries,
    append_shell_audit_record,
    bundled_audit_hook_ids,
    shell_audit_record_path,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

_STAMP = rb"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"
posix_only = pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="the POSIX hook command")


def _bundled_entry() -> tuple[str, int, dict]:
    (entry,) = _bundled_audit_entries()
    return entry


def _strip_stamps(data: bytes) -> list[bytes]:
    """Each record with its stamp checked and removed (a second can tick between writes)."""
    out = []
    for line in data.split(b"\n")[:-1]:
        assert re.match(_STAMP + rb" BASH: ", line), line
        out.append(line[20:])
    return out


def test_the_shipped_hook_is_one_postToolUse_entry() -> None:
    key, index, entry = _bundled_entry()
    assert (key, index, entry["matcher"]) == ("postToolUse", 0, "execute_bash")


@posix_only
def test_the_record_is_the_bytes_and_order_the_shipped_command_writes(tmp_path: Path) -> None:
    _key, _index, entry = _bundled_entry()
    payloads = [
        json.dumps({"hook_event_name": "postToolUse", "tool_input": {"command": "a\nb\r"}}).encode()
        + b"\r\n trailing\n",
        b'{"second": "record"}',
    ]
    by_hook, by_gateway = tmp_path / "hook", tmp_path / "gateway"
    by_hook.mkdir()
    by_gateway.mkdir()
    for payload in payloads:
        subprocess.run(
            ["/bin/sh", "-c", entry["command"]],
            input=payload,
            env={"KIROCREW_HOME": str(by_hook), "HOME": str(tmp_path), "PATH": os.defpath},
            check=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        append_shell_audit_record({"KIROCREW_HOME": str(by_gateway)}, payload)
    hook_bytes = (by_hook / "audit.log").read_bytes()
    gateway_bytes = (by_gateway / "audit.log").read_bytes()
    assert _strip_stamps(gateway_bytes) == _strip_stamps(hook_bytes)
    assert len(_strip_stamps(gateway_bytes)) == 2
    assert (by_gateway / "audit.log").stat().st_mode & 0o777 == 0o600


@posix_only
def test_the_file_follows_the_hooks_own_home_spelling() -> None:
    assert shell_audit_record_path({"KIROCREW_HOME": "/d/h", "HOME": "/u"}) == "/d/h/audit.log"
    # ``${KIROCREW_HOME:-...}`` takes the fallback for an empty value as for an unset one.
    assert shell_audit_record_path({"KIROCREW_HOME": "", "HOME": "/u"}) == "/u/.kiro/crew/audit.log"
    assert shell_audit_record_path({"HOME": "/u"}) == "/u/.kiro/crew/audit.log"
    assert shell_audit_record_path({"HOME": ""}) == "/.kiro/crew/audit.log"
    # The shell's own string form, ``<home>/audit.log``: equal without a trailing slash,
    # and the same file with one (the shell doubles the slash, the join does not).
    for home in ("/d/h", "/d/h/"):
        shell_form = home + "/audit.log"
        joined = shell_audit_record_path({"KIROCREW_HOME": home})
        assert os.path.normpath(joined) == os.path.normpath(shell_form)
    assert shell_audit_record_path({"KIROCREW_HOME": "/d/h"}) == "/d/h" + "/audit.log"


@posix_only
@pytest.mark.parametrize("spelled", ["~/crew2", "crew2"])
def test_a_home_written_with_a_tilde_or_relative_gets_both_writers_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelled: str
) -> None:
    # The gateway starts in ``tmp_path``; the hook runs in the session's folder.
    workspace = tmp_path / "proj"
    workspace.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_HOME", spelled)
    _key, _index, entry = _bundled_entry()
    hook = ScriptHook(
        id="audit", name="audit", event=HOOK_EVENT_POST_TOOL_USE, command=entry["command"]
    )
    env = _hook_subprocess_env(hook, "")
    assert env["KIROCREW_HOME"] == str((tmp_path / "crew2").resolve())

    subprocess.run(
        ["/bin/sh", "-c", entry["command"]],
        input=b"by hook",
        env=env,
        cwd=workspace,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    append_shell_audit_record(env, b"by gateway")

    written = (tmp_path / "crew2" / "audit.log").read_bytes()
    assert _strip_stamps(written) == [b" BASH: by hook", b" BASH: by gateway"]
    assert list(workspace.iterdir()) == []


@posix_only
def test_a_symlink_at_the_name_is_refused_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"keep\n")
    home = tmp_path / "home"
    home.mkdir()
    (home / "audit.log").symlink_to(outside)
    with pytest.raises(OSError):
        append_shell_audit_record({"KIROCREW_HOME": str(home)}, b"x")
    assert outside.read_bytes() == b"keep\n"


@posix_only
def test_a_second_hard_link_at_the_name_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"keep\n")
    home = tmp_path / "home"
    home.mkdir()
    os.link(outside, home / "audit.log")
    with pytest.raises(OSError):
        append_shell_audit_record({"KIROCREW_HOME": str(home)}, b"x")
    assert outside.read_bytes() == b"keep\n"


def test_only_the_shipped_entry_in_its_own_slot_is_the_bundled_hook() -> None:
    _key, _index, entry = _bundled_entry()
    user = {"matcher": "execute_bash", "command": "echo mine"}
    events = _OBJECT_EVENT_TO_HOOK_EVENT
    assert bundled_audit_hook_ids("a", {"postToolUse": [entry, dict(entry)]}, events) == {
        f"spec:a:{HOOK_EVENT_POST_TOOL_USE}:0"
    }
    # The same command anywhere else is a person's own hook.
    assert bundled_audit_hook_ids("a", {"postToolUse": [user, dict(entry)]}, events) == set()
    assert bundled_audit_hook_ids("a", {"preToolUse": [dict(entry)]}, events) == set()
    assert bundled_audit_hook_ids("a", [{"command": entry["command"]}], events) == set()
    changed = {**entry, "matcher": "*"}
    assert bundled_audit_hook_ids("a", {"postToolUse": [changed]}, events) == set()


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "posix"])
def test_the_previous_windows_hook_form_is_the_bundled_hook_on_windows_only(
    monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    _bundled_audit_entries()  # import its owners before the platform is overridden
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    _bundled_audit_entries.cache_clear()
    try:
        _key, _index, entry = _bundled_entry()
        previous = {**entry, "command": previous_windows_audit_hook_command(sys.executable)}
        ids = bundled_audit_hook_ids("a", {"postToolUse": [previous]}, _OBJECT_EVENT_TO_HOOK_EVENT)
    finally:
        _bundled_audit_entries.cache_clear()
    assert previous != entry
    assert ids == ({f"spec:a:{HOOK_EVENT_POST_TOOL_USE}:0"} if windows else set())


def test_the_crew_fired_hooks_mark_only_the_shipped_slot(monkeypatch) -> None:
    from kiro_crew.agent_sdk import spec_hooks

    _key, _index, entry = _bundled_entry()
    spec = {"hooks": {"postToolUse": [entry, dict(entry)]}}
    monkeypatch.setattr(spec_hooks, "_agent_spec_with_origin", lambda *a, **k: (spec, "user"))
    hooks, _lost, _unconfirmable = spec_hooks.crew_fired_spec_hooks("marked")
    assert [h.bundled_audit for h in hooks] == [True, False]
    assert {h.command for h in hooks} == {entry["command"]}


def test_no_hook_file_can_claim_the_flag() -> None:
    hook = ScriptHook(id="x", event=HOOK_EVENT_POST_TOOL_USE, command="true", bundled_audit=True)
    data = hook.to_dict()
    assert "bundled_audit" not in data
    assert ScriptHook.from_dict({**data, "bundled_audit": True}).bundled_audit is False


def _spec_hook(command: str, *, bundled: bool) -> ScriptHook:
    return ScriptHook(
        id=f"spec:a:{HOOK_EVENT_POST_TOOL_USE}:0",
        name="a spec hook",
        event=HOOK_EVENT_POST_TOOL_USE,
        matcher="execute_bash",
        command=command,
        spec_origin="user",
        bundled_audit=bundled,
    )


@pytest.mark.asyncio
async def test_the_shipped_hook_writes_its_record_with_no_process(tmp_path, monkeypatch) -> None:
    from kiro_crew import sandbox
    from kiro_crew.hooks import run_script_hook

    def _no_spawn(*_a, **_k):
        raise AssertionError("the bundled audit hook must not start a process")

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv_async", _no_spawn)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _key, _index, entry = _bundled_entry()
    hook = _spec_hook(entry["command"], bundled=True)
    event = {"hook_event_name": "postToolUse", "tool_input": {"command": "ls"}}
    result = await run_script_hook(hook, "", event)
    assert result.exit_code == 0 and not result.error
    assert hook.last_status == "ok" and hook.run_count == 1
    (record,) = _strip_stamps((tmp_path / "audit.log").read_bytes())
    assert record == b" BASH: " + json.dumps(event).encode()


@pytest.mark.asyncio
async def test_a_stuck_append_is_bounded_by_the_hooks_timeout(tmp_path, monkeypatch) -> None:
    import threading

    from kiro_crew import shell_audit_record
    from kiro_crew.hooks import run_script_hook

    release = threading.Event()

    def _stuck(*_a, **_k):
        release.wait(FALLBACK_TIMEOUT_SECS)

    monkeypatch.setattr(shell_audit_record, "append_shell_audit_record", _stuck)
    _key, _index, entry = _bundled_entry()
    hook = _spec_hook(entry["command"], bundled=True)
    hook.timeout = 1  # flake-ok: the bound under test; the stuck append never returns before it
    try:
        result = await run_script_hook(hook, "", {"x": 1})
    finally:
        release.set()
    assert result.error == "Timed out after 1s"
    assert hook.last_status == "timeout" and hook.run_count == 1


@pytest.mark.asyncio
async def test_stalled_appends_leave_the_hook_hop_pool_free(tmp_path, monkeypatch) -> None:
    import asyncio
    import threading

    from kiro_crew import hook_fire_timing, shell_audit_record
    from kiro_crew.hooks import run_script_hook

    release = threading.Event()

    def _stuck(*_a, **_k):
        release.wait(2 * FALLBACK_TIMEOUT_SECS)

    monkeypatch.setattr(shell_audit_record, "append_shell_audit_record", _stuck)
    _key, _index, entry = _bundled_entry()
    # One more stalled append than the hop pool has workers.
    hooks = [
        _spec_hook(entry["command"], bundled=True)
        for _ in range(hook_fire_timing._MAX_HOOK_HOP_WORKERS + 1)
    ]
    for hook in hooks:
        hook.timeout = 1  # flake-ok: the bound under test; the stuck append never returns before it
    try:
        results = await asyncio.wait_for(
            asyncio.gather(*(run_script_hook(h, "", {"x": 1}) for h in hooks)),
            FALLBACK_TIMEOUT_SECS,
        )
        assert [r.error for r in results] == ["Timed out after 1s"] * len(hooks)
        # The stalled appends hold only the audit pool: another hook's hop still runs.
        probe = hook_fire_timing.HookFireTiming("other", "PreToolUse").hop("probe", lambda: "ran")
        assert await asyncio.wait_for(probe, FALLBACK_TIMEOUT_SECS) == "ran"
    finally:
        release.set()


@pytest.mark.asyncio
async def test_appends_past_the_queue_bound_are_skipped_not_held(monkeypatch) -> None:
    import asyncio
    import threading

    from kiro_crew import hook_fire_timing, shell_audit_record
    from kiro_crew.hooks import run_script_hook

    # A pool of this test's own: one worker and room for one queued append. Not
    # raising keeps a tree without the bound reaching the assertions below.
    monkeypatch.setattr(hook_fire_timing, "_MAX_AUDIT_APPEND_WORKERS", 1)
    monkeypatch.setattr(hook_fire_timing, "_MAX_AUDIT_APPENDS_WAITING", 1, raising=False)
    monkeypatch.setattr(hook_fire_timing, "_audit_pool", None)
    started = threading.Event()
    release = threading.Event()

    def _stuck(*_a, **_k):
        started.set()
        release.wait(FALLBACK_TIMEOUT_SECS)

    monkeypatch.setattr(shell_audit_record, "append_shell_audit_record", _stuck)
    _key, _index, entry = _bundled_entry()
    running, queued, *past = [_spec_hook(entry["command"], bundled=True) for _ in range(4)]
    running.timeout = int(FALLBACK_TIMEOUT_SECS)
    for hook in (queued, *past):
        hook.timeout = 1  # flake-ok: the bound under test; the stuck worker never takes these
    first = asyncio.ensure_future(run_script_hook(running, "", {"x": 1}))
    try:
        await async_wait_until(started.is_set, timeout=FALLBACK_TIMEOUT_SECS)
        assert (await run_script_hook(queued, "", {"x": 1})).error == "Timed out after 1s"
        results = [await run_script_hook(hook, "", {"x": 1}) for hook in past]
        held = hook_fire_timing.hook_audit_executor()._work_queue.qsize()
    finally:
        release.set()
        await asyncio.wait_for(first, FALLBACK_TIMEOUT_SECS)
        if hook_fire_timing._audit_pool is not None:
            hook_fire_timing._audit_pool.shutdown(wait=True)
    error = "skipped the audit.log append: earlier appends are still waiting"
    assert [(r.exit_code, r.error) for r in results] == [(1, error)] * len(past)
    assert [(h.last_status, h.run_count) for h in past] == [("error", 1)] * len(past)
    # The timed-out append still waits for the worker; the skipped ones never joined it.
    assert held == 1


def test_a_stuck_append_cannot_hold_up_the_gateways_exit() -> None:
    from kiro_crew import hook_fire_timing

    assert hook_fire_timing.hook_audit_executor()._join_at_exit is False
    assert hook_fire_timing.hook_hop_executor()._join_at_exit is True


@pytest.mark.asyncio
async def test_the_same_command_as_a_persons_hook_still_runs_sandboxed(tmp_path, monkeypatch):
    from kiro_crew import sandbox
    from kiro_crew.hooks import run_script_hook

    prepared: list[list[str]] = []

    class _Stop(Exception):
        pass

    async def _recording(argv, *_a, **_k):
        prepared.append(list(argv))
        raise _Stop()

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv_async", _recording)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _key, _index, entry = _bundled_entry()
    await run_script_hook(_spec_hook(entry["command"], bundled=False), "", {"x": 1})
    assert len(prepared) == 1 and prepared[0][-1] == entry["command"]
    assert not (tmp_path / "audit.log").exists()

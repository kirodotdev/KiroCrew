"""The command and file sources of event watches."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from kiro_crew import hooks, platform_compat
from kiro_crew.event_watch import local_sources
from kiro_crew.event_watch.local_sources import CommandSource, FileSource
from kiro_crew.event_watch.sources import PollResult, WatchError
from kiro_crew.hooks import ScriptHookResult


def _version(result: PollResult) -> str:
    return result.items[0].version


@pytest.mark.asyncio
async def test_a_file_that_changes_back_is_two_changes(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    source = FileSource()
    params = source.validate({"path": str(path)})
    versions, cursor = [], ""
    for content in (None, "a", "a", "b", "a", None):
        path.unlink(missing_ok=True) if content is None else path.write_text(content)
        result = await source.poll(params, cursor)
        cursor = result.cursor
        versions.append(_version(result))
    assert versions == ["1", "2", "2", "3", "4", "5"]
    assert result.items[0].status == "missing"


@pytest.mark.asyncio
async def test_a_file_rewritten_with_the_same_content_is_no_change(tmp_path: Path) -> None:
    path = tmp_path / "f"
    path.write_text("same")
    first = await FileSource().poll({"path": str(path)}, "")
    os.utime(path, ns=(1, 1))
    second = await FileSource().poll({"path": str(path)}, first.cursor)
    assert _version(first) == _version(second)


@pytest.mark.asyncio
async def test_the_message_names_the_file_and_never_quotes_it(tmp_path: Path) -> None:
    path = tmp_path / "f"
    path.write_text("PRIVATE CONTENT")
    item = (await FileSource().poll({"path": str(path)}, "")).items[0]
    assert str(path) in item.title
    assert "PRIVATE" not in repr(item)


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [False, True])
async def test_a_protected_file_is_refused(tmp_path: Path, monkeypatch, linked: bool) -> None:
    secret = tmp_path / ".ssh" / "id_ed25519"
    secret.parent.mkdir()
    secret.write_text("key")
    path = secret
    if linked:
        path = tmp_path / "notes.txt"
        try:
            path.symlink_to(secret)
        except OSError:
            pytest.skip("this account may not make links")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    with pytest.raises(WatchError) as failed:
        FileSource().validate({"path": str(path)})
    assert failed.value.code == "invalid"
    with pytest.raises(WatchError) as failed:
        await FileSource().poll({"path": str(path)}, "")
    assert failed.value.code == "auth"


@pytest.mark.asyncio
async def test_a_large_file_is_compared_by_size_and_time(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(local_sources, "HASH_MAX_BYTES", 4)
    path = tmp_path / "f"
    path.write_text("12345")
    os.utime(path, ns=(1_600_000_000 * 10**9, 1_600_000_000 * 10**9))
    first = await FileSource().poll({"path": str(path)}, "")
    os.utime(path, ns=(1_600_000_002 * 10**9, 1_600_000_002 * 10**9))
    second = await FileSource().poll({"path": str(path)}, first.cursor)
    assert _version(first) != _version(second)


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="named pipes")
@pytest.mark.asyncio
async def test_a_pipe_is_refused_and_not_waited_for(tmp_path: Path) -> None:
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    with pytest.raises(WatchError) as failed:
        await FileSource().poll({"path": str(pipe)}, "")
    assert failed.value.code == "invalid"


@pytest.mark.parametrize("path", ["", "relative.txt", "."])
def test_a_file_needs_a_full_path(path: str) -> None:
    with pytest.raises(WatchError):
        FileSource().validate({"path": path})


def test_a_home_that_cannot_be_found_is_refused(monkeypatch) -> None:
    def unknown(self):
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "expanduser", unknown)
    with pytest.raises(WatchError, match="no such user"):
        FileSource().validate({"path": "~someone/x"})


def test_a_folder_is_not_a_file(tmp_path: Path) -> None:
    with pytest.raises(WatchError, match="folder"):
        FileSource().validate({"path": str(tmp_path)})


def test_an_unknown_setting_is_refused(tmp_path: Path) -> None:
    with pytest.raises(WatchError, match="unknown setting"):
        FileSource().validate({"path": str(tmp_path / "f"), "follow": "yes"})


def _hook_run(monkeypatch, **result) -> list:
    ran = []

    async def run(hook, **kwargs):
        ran.append((hook, kwargs))
        return ScriptHookResult(hook_id="h", hook_name="h", event="e", **result)

    monkeypatch.setattr(hooks, "run_script_hook", run)
    return ran


@pytest.mark.asyncio
async def test_output_that_was_cut_is_a_failure_and_not_a_quiet_check(monkeypatch) -> None:
    cut = ("same start\n" * 20 + hooks._HOOK_TRUNCATION_MARKER).strip()
    _hook_run(monkeypatch, stdout=cut, exit_code=0)
    with pytest.raises(WatchError, match="64 KB") as failed:
        await CommandSource().poll({"command": "cat log"}, "")
    assert failed.value.code == "invalid"


@pytest.mark.asyncio
async def test_a_command_goes_through_the_script_hook_runner(monkeypatch, tmp_path: Path) -> None:
    ran = _hook_run(monkeypatch, stdout="two\nlines\n", exit_code=0)
    params = CommandSource().validate({"command": " git log -1 ", "folder": str(tmp_path)})
    item = (await CommandSource().poll(params, "")).items[0]
    hook, kwargs = ran[0]
    assert (hook.command, kwargs["cwd"]) == ("git log -1", str(tmp_path))
    assert kwargs["hook_event"]["hook_event_name"] == local_sources.COMMAND_EVENT
    assert kwargs["hook_event"]["session_key"] == "cron:event-watch"
    assert item.title == "The command now prints: two"


@pytest.mark.parametrize(
    ("result", "code", "says"),
    [
        ({"refused": True, "exit_code": 2, "error": "a rule said no"}, "auth", "a rule said no"),
        ({"exit_code": 3, "stderr": "no host"}, "unavailable", "code 3: no host"),
        ({"exit_code": -1, "error": "Timed out after 60s"}, "unavailable", "Timed out"),
    ],
)
@pytest.mark.asyncio
async def test_a_command_that_fails_is_an_error_not_a_change(
    monkeypatch, result: dict, code: str, says: str
) -> None:
    _hook_run(monkeypatch, **result)
    with pytest.raises(WatchError, match=says) as failed:
        await CommandSource().poll({"command": "x"}, "")
    assert failed.value.code == code


@pytest.mark.asyncio
async def test_a_damaged_position_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(WatchError):
        await FileSource().poll({"path": str(tmp_path / "f")}, "not json")


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="a POSIX shell command")
@pytest.mark.asyncio
async def test_a_real_command_changes_only_when_its_output_does(
    tmp_path: Path, monkeypatch
) -> None:
    # What is tested is the comparison; some hosts have no sandbox to run it in.
    monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
    data = tmp_path / "data"
    data.write_text("1")
    params = {"command": f"cat {data}", "folder": str(tmp_path)}
    first = await asyncio.wait_for(CommandSource().poll(params, ""), 60)
    again = await asyncio.wait_for(CommandSource().poll(params, first.cursor), 60)
    data.write_text("2")
    changed = await asyncio.wait_for(CommandSource().poll(params, again.cursor), 60)
    assert [_version(r) for r in (first, again, changed)] == ["1", "1", "2"]

"""The host-hook record or a lock of it that this account may not open.

No agent file can be written then, so the page and ``kirocrew setup`` name the files
and the one command that repairs them.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew import host_import_ledger as ledger
from kiro_crew import platform_lock_compat as locks
from kiro_crew.dashboard.handlers import mcp as mcp_handlers


@pytest.fixture
def record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".kirocrew-host-hooks"
    monkeypatch.setattr(ledger, "_ledger_path", lambda: path)
    for file in (path, _lock(path, ".lock"), _lock(path, ".writer.lock")):
        file.write_text("{}", encoding="utf-8")
    return path


def _lock(record: Path, suffix: str) -> Path:
    return record.with_name(record.name + suffix)


def _refuse(monkeypatch: pytest.MonkeyPatch, *refused: Path) -> None:
    """The system's answer for *refused*, also where the tests run as root."""
    access, open_lock = os.access, locks.open_create_or_existing

    def opened(path: Path, *args: int) -> int:
        if path in refused:
            raise PermissionError(13, "Permission denied", str(path))
        return open_lock(path, *args)

    monkeypatch.setattr(ledger.os, "access", lambda p, mode: p not in refused and access(p, mode))
    monkeypatch.setattr(locks, "open_create_or_existing", opened)


def test_files_this_account_may_open_are_no_problem(record: Path) -> None:
    assert ledger.blocked_record_files() is None
    record.unlink()  # a host with no record yet
    assert ledger.blocked_record_files() is None


@pytest.mark.parametrize("mine", [True, False], ids=["own", "another-account"])
def test_each_blocked_file_is_named_once_in_one_command(
    record: Path, monkeypatch: pytest.MonkeyPatch, mine: bool
) -> None:
    lock = _lock(record, ".lock")
    _refuse(monkeypatch, record, lock)
    uid = record.stat().st_uid if mine else record.stat().st_uid + 1
    monkeypatch.setattr(ledger.os, "getuid", lambda: uid, raising=False)
    why = ledger.blocked_record_files() or ""
    named = ledger.shlex.join([str(record), str(lock)])
    assert (f"`chmod u+rw {named}`" if mine else f"`sudo chown {uid} {named}`") in why
    assert ".writer.lock" not in why


def test_a_spec_write_is_refused_with_the_repair(
    record: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse(monkeypatch, _lock(record, ".writer.lock"))
    with pytest.raises(ledger.RecordFilesBlocked, match="writer.lock"):
        with ledger._writer_lock():
            pytest.fail("wrote")


def test_a_blocked_lock_stops_only_the_writes_that_take_it(
    record: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse(monkeypatch, _lock(record, ".writer.lock"))
    record.unlink()
    ledger.record_host_imports("a.json", frozenset())
    assert "a.json" in record.read_text(encoding="utf-8")


def test_a_file_of_each_kind_gets_the_command_it_needs(
    record: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock, real = _lock(record, ".lock"), os.lstat
    _refuse(monkeypatch, record, lock)
    monkeypatch.setattr(ledger.os, "getuid", lambda: 7, raising=False)
    uid = {record: 0, lock: 7}

    def owned(path: Path, **kwargs: object) -> os.stat_result:
        found = real(path, **kwargs)
        # A whole answer: from Python 3.14 pathlib asks ``os.lstat`` for the mode too.
        return os.stat_result((*found[:4], uid[path], *found[5:])) if path in uid else found

    monkeypatch.setattr(ledger.os, "lstat", owned)
    quoted = ledger.shlex.quote
    command = f"sudo chown 7 {quoted(str(record))} && chmod u+rw {quoted(str(lock))}"
    assert f"`{command}`" in (ledger.blocked_record_files() or "")


@pytest.mark.asyncio
async def test_the_page_gets_the_repair_only_while_a_file_is_blocked(
    record: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def read() -> dict:
        request = make_mocked_request("GET", "/api/mcp/unreadable")
        return json.loads((await mcp_handlers.api_mcp_unreadable_files(request)).body)

    assert "agent_config_blocked" not in await read()
    _refuse(monkeypatch, record)
    assert str(record) in (await read()).get("agent_config_blocked", "")

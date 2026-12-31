"""The script-reading limits of ``approval_reading.gateway``, and what it keeps."""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from kiro_crew.approval_reading import analyzer, gateway, steps
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.history import ConversationLog


def test_a_plain_script_is_read(tmp_path):
    (tmp_path / "go.sh").write_bytes(b"echo hi\n")
    assert gateway.read_script("go.sh", str(tmp_path)) == gateway.Script("echo hi\n", "")


def test_a_relative_path_without_a_folder_is_not_guessed():
    assert gateway.read_script("go.sh", "").reason == "unresolved"


def test_a_missing_script_says_so(tmp_path):
    assert gateway.read_script("go.sh", str(tmp_path)).reason == "missing"


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs symlinks")
def test_a_link_is_not_followed(tmp_path):
    (tmp_path / "real.sh").write_text("echo hi\n", encoding="utf-8")
    os.symlink(tmp_path / "real.sh", tmp_path / "link.sh")
    assert gateway.read_script("link.sh", str(tmp_path)) == gateway.Script(None, "not_regular")


def test_a_protected_path_is_refused_before_opening(tmp_path, monkeypatch):
    (tmp_path / "secret.sh").write_text("echo hi\n", encoding="utf-8")
    opened: list[str] = []
    monkeypatch.setattr(gateway, "is_sensitive_path", lambda path: True)
    monkeypatch.setattr(
        gateway, "safe_read_file_bytes_nolink", lambda path, **kw: opened.append(path)
    )
    assert gateway.read_script("secret.sh", str(tmp_path)).reason == "protected"
    assert opened == []


def test_a_large_script_is_not_shown(tmp_path):
    (tmp_path / "big.sh").write_text("#" * (gateway.MAX_SCRIPT_BYTES + 1), encoding="utf-8")
    assert gateway.read_script("big.sh", str(tmp_path)).reason == "too_large"


def test_a_binary_file_is_not_shown(tmp_path):
    (tmp_path / "bin.sh").write_bytes(b"\xff\xfe\x00")
    assert gateway.read_script("bin.sh", str(tmp_path)).reason == "not_regular"


def test_crlf_is_read_for_python_only(tmp_path, monkeypatch):
    # A CI host keeps python3 outside the system folders, and such a copy is not read.
    monkeypatch.setattr(gateway.shutil, "which", lambda name: f"/usr/bin/{name}")
    (tmp_path / "go.py").write_bytes(b"import os\r\nos.remove('old.txt')\r\n")
    (tmp_path / "go.sh").write_bytes(b"echo hi\r\n")
    python = gateway.build(f"python3 {(tmp_path / 'go.py').as_posix()}", str(tmp_path))
    assert python["losses"] and not python["unchecked"]
    shell = gateway.build(f"bash {(tmp_path / 'go.sh').as_posix()}", str(tmp_path))
    assert shell["unchecked"] and "echo hi" not in str(shell)
    (tmp_path / "cr.py").write_bytes(b"print(1)\rprint(2)\n")
    assert gateway.read_script("cr.py", str(tmp_path)).reason == "unresolved"


@pytest.mark.parametrize("shape", [str, Path.as_posix], ids=["native", "forward"])
def test_the_limits_hold_for_a_full_path(tmp_path, shape):
    # On Windows these are drive-letter paths, with either slash.
    (tmp_path / "big.sh").write_bytes(b"#" * (gateway.MAX_SCRIPT_BYTES + 1))
    (tmp_path / "bin.sh").write_bytes(b"\xff\xfe\x00")
    assert gateway.read_script(shape(tmp_path / "big.sh"), "").reason == "too_large"
    assert gateway.read_script(shape(tmp_path / "bin.sh"), "").reason == "not_regular"
    assert gateway.read_script("//host/share/go.sh", "").reason == "not_regular"


def test_a_drive_path_is_a_full_path_on_windows(monkeypatch):
    monkeypatch.setattr(steps, "_DRIVES", True)
    assert steps.full_path("C:/work/go.sh") and steps.full_path("C:\\work\\go.sh")
    assert not steps.full_path("C:go.sh")
    assert analyzer.files_run("bash C:/work/go.sh") == ["C:/work/go.sh"]


async def _read(command: str, why: str = "") -> dict | None:
    return await gateway.kept_reading(gateway.keep_reading(command, why=why))


def test_a_reading_is_kept_with_why_it_asked(monkeypatch):
    monkeypatch.setattr(gateway, "_kept", type(gateway._kept)())
    kept = asyncio.run(_read("echo hi", "yolo_off"))
    assert kept is not None and kept["why"] == "yolo_off" and kept["ok"]


def test_only_the_newest_readings_are_kept(monkeypatch):
    monkeypatch.setattr(gateway, "_kept", type(gateway._kept)())
    monkeypatch.setattr(gateway, "MAX_KEPT", 1)

    async def two():
        first = gateway.keep_reading("echo one")
        second = gateway.keep_reading("echo two")
        return await gateway.kept_reading(first), await gateway.kept_reading(second)

    first, second = asyncio.run(two())
    assert first is None
    assert second is not None


def test_a_failure_leaves_the_card_without_a_reading(monkeypatch):
    def boom(command, cwd):
        raise RuntimeError("no")

    monkeypatch.setattr(gateway, "build", boom)
    assert asyncio.run(_read("echo hi")) is None


@pytest.mark.asyncio
async def test_a_card_is_answerable_while_its_command_is_still_being_read(tmp_path, monkeypatch):
    # A yes, a Trust or a YOLO switch arriving as the card is raised must find it.
    release = threading.Event()
    build = gateway.build

    def held(*args):
        assert release.wait(30)
        return build(*args)

    monkeypatch.setattr(gateway, "build", held)
    monkeypatch.setattr(gateway, "TIMEOUT_SECS", 30.0)  # flake-ok: a ceiling the test never reaches
    sessions = MagicMock(count=0)
    sessions.get_pid = MagicMock(return_value=None)
    state = DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()

    task = asyncio.create_task(
        state.request_approval("spawn:r1", "subagent", "shell", shell_command="echo hi")
    )
    await asyncio.sleep(0)  # flake-ok: one loop turn, what a queued answer gets, not a wait
    try:
        future = state._approval_futures["spawn:r1"]
        ident = state._pending_approvals["spawn:r1"]["reading_id"]
        future.set_result(True)
    finally:
        release.set()

    assert await asyncio.wait_for(task, 30) is True
    kept = await asyncio.wait_for(gateway.kept_reading(ident), 30)
    assert kept is not None and kept["ok"]


def test_a_teammate_gets_the_loss_lines_of_a_script_without_its_text(tmp_path):
    script = tmp_path / "clean.sh"
    script.write_text("echo cleaning-marker\nrm -rf build\n", newline="\n")
    reading = gateway.build(f"bash {script.as_posix()}", str(tmp_path))
    shared = reading["shared"]
    assert [w["k"] for w in shared["steps"][0]["warnings"]]
    assert shared["steps"][0]["bad"] and shared["losses"] == reading["losses"]
    assert "cleaning-marker" not in str(shared)


@pytest.mark.parametrize(
    "command, key",
    [
        ("tar -czf out.tgz build", "d.pack"),
        ("tar xzf out.tgz", "d.unpack"),
        ("tar -tzf out.tgz", "d.pack_list"),
    ],
)
@pytest.mark.skipif(
    os.name == "nt", reason="on Windows tar is found as a local program, and the card says so"
)
def test_tar_says_which_way_it_goes(command, key):
    assert gateway.build(command, "")["steps"][0]["title"]["k"] == key

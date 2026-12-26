"""``kirocrew setup --whatsapp`` run from a Bot's shell in an agent sandbox.

On Linux the agent sandbox binds one of its empty stand-ins (``kirocrew_sb_<pid>_...``)
over ``<data home>/whatsapp/``, so the session store reads as absent; on macOS it
refuses the ``stat``. Either way the step must not tell a paired operator "Not paired
yet". It asks what doctor's WhatsApp row asks (``render._probe_file`` and
``cron_script._vault_is_masked``), so a folder nothing of Kiro Crew's is mounted over
keeps the pairing hint.
"""

from __future__ import annotations

import errno
import os
import sqlite3
from pathlib import Path

import pytest

from kiro_crew import cli_doctor, cli_setup, cron_script, cron_script_grants


def _mount_line(mount_id: int, root: str, mount_point: Path) -> str:
    """One ``/proc/self/mountinfo`` line, paths escaped the way the kernel writes them."""

    def esc(path: str) -> str:
        return "".join(f"\\{ord(c):03o}" if c in " \t\n\\" else c for c in path)

    return (
        f"{mount_id} 1 0:{mount_id} {esc(root)} {esc(os.path.realpath(mount_point))} "
        "rw,nosuid,nodev - tmpfs tmpfs rw\n"
    )


_STAND_IN = f"/{cli_doctor._MOUNT_SOURCE_PREFIX}28371_535_gr4c"


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """A real data home holding a PAIRED store, and an agent view whose folder is empty."""
    from kiro_crew.whatsapp.client import default_db_path

    real_home = tmp_path / "real-home"
    store = default_db_path(real_home)
    store.parent.mkdir(parents=True)
    with sqlite3.connect(store) as conn:
        conn.execute("CREATE TABLE whatsmeow_device (jid TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO whatsmeow_device VALUES ('1.0:1@s.whatsapp.net')")
    conn.close()

    agent_view = tmp_path / "agent view"
    (agent_view / "whatsapp").mkdir(parents=True)

    monkeypatch.setattr("kiro_crew.whatsapp.client.neonize_available", lambda: True)
    # Bare Enter at the enable prompt: the step ends before any config write.
    monkeypatch.setattr(cli_setup, "_input_or_skip", lambda prompt: None)
    monkeypatch.setattr(cli_setup, "config_path", lambda: tmp_path / "config.json")
    return {"real": real_home, "agent": agent_view, "table": tmp_path / "mountinfo"}


def _setup(monkeypatch, capsys, home: Path, table: Path) -> str:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: home)
    monkeypatch.setattr(cron_script, "_MOUNTINFO_PATH", str(table))
    cli_setup._setup_whatsapp()
    return capsys.readouterr().out


def _run(monkeypatch, capsys, host, home: Path, mountinfo: str) -> str:
    host["table"].write_text(mountinfo, encoding="utf-8")
    return _setup(monkeypatch, capsys, home, host["table"])


def _assert_pairing_hint(out: str) -> None:
    assert "Not paired yet" in out, out
    assert "Could not check" not in out, out


def test_a_masked_store_in_an_agent_sandbox_is_not_called_unpaired(
    host, monkeypatch, capsys
) -> None:
    table = _mount_line(30, "/", host["agent"].parent) + _mount_line(
        65, _STAND_IN, host["agent"] / "whatsapp"
    )
    out = _run(monkeypatch, capsys, host, host["agent"], table)
    flat = " ".join(out.split())

    assert "Not paired yet" not in out, out
    assert "Could not check the session store (hidden from this shell)" in out, out
    assert "run 'kirocrew setup --whatsapp' from your own terminal" in flat, out
    assert "permissions" not in out, "a stand-in is not a permission fault"
    assert "Left disabled" in out, "the step must reach its prompt"


def test_the_same_paired_store_reads_paired_from_the_own_terminal(
    host, monkeypatch, capsys
) -> None:
    """Control: the store the agent's view hides IS paired."""
    out = _run(monkeypatch, capsys, host, host["real"], _mount_line(30, "/", host["real"]))
    assert "A paired session store already exists" in out, out


def test_an_absent_store_with_nothing_mounted_over_it_says_not_paired_yet(
    host, monkeypatch, capsys
) -> None:
    out = _run(monkeypatch, capsys, host, host["agent"], _mount_line(30, "/", host["agent"]))
    _assert_pairing_hint(out)


def test_an_operators_own_mount_over_the_folder_keeps_the_pairing_hint(
    host, monkeypatch, capsys
) -> None:
    out = _run(
        monkeypatch, capsys, host, host["agent"], _mount_line(66, "/", host["agent"] / "whatsapp")
    )
    _assert_pairing_hint(out)


@pytest.mark.parametrize(
    ("platform", "confined", "hidden"),
    [("linux", True, True), ("linux", False, False), ("darwin", True, False)],
    ids=["linux-confined", "linux-unconfined", "macos"],
)
def test_with_no_mount_list_the_vault_check_decides(
    platform, confined, hidden, host, monkeypatch, capsys
) -> None:
    """No mount list to read: a confined Linux process cannot prove the folder is real."""
    monkeypatch.setattr(cron_script_grants.sys, "platform", platform)
    monkeypatch.setattr(
        "kiro_crew.sandbox_unavailable.agent_confinement_evidence",
        lambda *a, **k: "confined" if confined else None,
    )
    out = _setup(monkeypatch, capsys, host["agent"], host["table"])
    if hidden:
        assert "Could not check the session store (hidden from this shell)" in out, out
        assert "Not paired yet" not in out, out
    else:
        _assert_pairing_hint(out)


def test_a_refused_stat_is_reported_instead_of_ending_the_step(host, monkeypatch, capsys) -> None:
    """The macOS agent sandbox refuses the ``stat``; ``Path.exists()`` raised that on 3.12."""
    from kiro_crew.doctor_checks import render

    refusal = PermissionError(errno.EPERM, "Operation not permitted", "session.db")
    monkeypatch.setattr(render, "_probe_file", lambda path: (False, refusal))
    out = _run(monkeypatch, capsys, host, host["agent"], _mount_line(30, "/", host["agent"]))

    assert "Not paired yet" not in out, out
    assert "Could not check the session store (Operation not permitted)" in out, out
    assert "ownership and permissions" in out, out
    assert "Left disabled" in out, "the step must reach its prompt"

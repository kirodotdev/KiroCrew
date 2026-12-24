"""``kirocrew doctor`` run from a Bot's shell in a Linux agent sandbox.

On Linux the agent sandbox masks ``<data home>/whatsapp/`` by binding one of its
empty stand-ins (``kirocrew_sb_<pid>_...``) over the folder
(``sandbox_leaves._CREW_HIDDEN_LEAVES``), so the session store's ``stat`` answers
"no such file" instead of refusing. The doctor row must not then tell the Bot that a
paired device is "not paired yet" and send it to the dashboard to pair again: under
that stand-in an absent store proves nothing, exactly like a refused ``stat``. A
folder nothing of Kiro Crew's is mounted over keeps the pairing hint, whatever else
says the shell is confined. The row asks the vault's own stand-in check, so with no
mount list to read it follows that check: a confined Linux process reads as masked.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from kiro_crew import cli_doctor, cron_script, cron_script_grants, sandbox_tiers
from kiro_crew.doctor_checks import confinement

# Bound at import, before a test patches the name ``cli_doctor.sandbox`` re-exports.
from kiro_crew.sandbox_unavailable import agent_confinement_evidence as _real_evidence


def _cfg():
    from kiro_crew.config import KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.whatsapp.enabled = True
    cfg.whatsapp.groups = [{"jid": "120363000000000001@g.us"}]
    return cfg


def _mount_line(mount_id: int, root: str, mount_point: Path) -> str:
    """One ``/proc/self/mountinfo`` line, paths escaped the way the kernel writes them."""

    def esc(path: str) -> str:
        return "".join(f"\\{ord(c):03o}" if c in " \t\n\\" else c for c in path)

    return (
        f"{mount_id} 1 0:{mount_id} {esc(root)} {esc(os.path.realpath(mount_point))} "
        "rw,nosuid,nodev - tmpfs tmpfs rw\n"
    )


def _stand_in(name: str = "535_gr4c") -> str:
    return f"/{cli_doctor._MOUNT_SOURCE_PREFIX}28371_{name}"


@pytest.fixture()
def host(tmp_path: Path, monkeypatch) -> dict[str, Path]:
    """A real data home holding a PAIRED store, and a view whose folder is empty."""
    from kiro_crew.whatsapp.client import default_db_path

    real_home = tmp_path / "real-home"
    store = default_db_path(real_home)
    store.parent.mkdir(parents=True)
    with sqlite3.connect(store) as conn:
        conn.execute("CREATE TABLE whatsmeow_device (jid TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO whatsmeow_device VALUES ('1.0:1@s.whatsapp.net')")
    conn.close()

    # The agent's mount namespace: the same data home, with ``whatsapp/`` an
    # empty folder. Each test writes the mount table that decides what covers it.
    agent_view = tmp_path / "agent view"
    (agent_view / "whatsapp").mkdir(parents=True)

    monkeypatch.setattr("kiro_crew.whatsapp.client.neonize_available", lambda: True)
    return {"real": real_home, "agent": agent_view, "table": tmp_path / "mountinfo"}


def _doctor(monkeypatch, capsys, home: Path, table: Path) -> tuple[str, list[str]]:
    monkeypatch.setattr(cli_doctor, "data_home", lambda: home)
    monkeypatch.setattr(cron_script, "_MOUNTINFO_PATH", str(table))
    issues: list[str] = []
    cli_doctor._doctor_whatsapp(_cfg(), issues)
    return capsys.readouterr().out, issues


def _run(monkeypatch, capsys, host, home: Path, mountinfo: str) -> tuple[str, list[str]]:
    host["table"].write_text(mountinfo, encoding="utf-8")
    return _doctor(monkeypatch, capsys, home, host["table"])


def _assert_pairing_hint(out: str, issues: list[str]) -> None:
    assert "not paired yet" in out, out
    assert "Pair from the dashboard" in out, out
    assert "could not check" not in out, out
    assert issues == []


@pytest.mark.parametrize(
    "root",
    [_stand_in(), f"{_stand_in('stage-a1b2')}/whatsapp", f"/tmp{_stand_in()}"],
    ids=["stand-in", "stand-in-in-a-stage", "stand-in-on-a-shared-filesystem"],
)
def test_a_masked_store_in_an_agent_sandbox_is_not_called_unpaired(
    root, host, monkeypatch, capsys
) -> None:
    table = _mount_line(30, "/", host["agent"].parent) + _mount_line(
        65, root, host["agent"] / "whatsapp"
    )
    out, issues = _run(monkeypatch, capsys, host, host["agent"], table)
    flat = " ".join(out.split())

    assert "not paired yet" not in out, out
    assert "Pair from the dashboard" not in out, out
    assert "could not check the session store (hidden from this shell)" in out, out
    assert "run `kirocrew doctor` from your own terminal" in flat, out
    assert "groups:      ✅ 1 configured" in out, "the section must finish"
    assert issues == []


def test_the_same_paired_store_reads_paired_from_the_own_terminal(
    host, monkeypatch, capsys
) -> None:
    """Control: the store the agent's view hides IS paired."""
    out, issues = _run(monkeypatch, capsys, host, host["real"], _mount_line(30, "/", host["real"]))
    assert "session:     ✅ paired session store" in out, out
    assert issues == []


def test_an_absent_store_with_nothing_mounted_over_it_says_not_paired_yet(
    host, monkeypatch, capsys
) -> None:
    out, issues = _run(
        monkeypatch, capsys, host, host["agent"], _mount_line(30, "/", host["agent"])
    )
    _assert_pairing_hint(out, issues)


@pytest.mark.parametrize(
    "root",
    ["/", f"/srv/{cli_doctor._MOUNT_SOURCE_PREFIX}notes"],
    ids=["own-folder", "own-folder-sharing-the-prefix"],
)
def test_an_operators_own_mount_over_the_folder_keeps_the_pairing_hint(
    root, host, monkeypatch, capsys
) -> None:
    out, issues = _run(
        monkeypatch, capsys, host, host["agent"], _mount_line(66, root, host["agent"] / "whatsapp")
    )
    _assert_pairing_hint(out, issues)


def test_the_visible_mount_decides_when_two_are_stacked(host, monkeypatch, capsys) -> None:
    """An operator mount on top of a stand-in is what this shell sees."""
    folder = host["agent"] / "whatsapp"
    table = _mount_line(65, _stand_in(), folder) + _mount_line(66, "/", folder)
    out, issues = _run(monkeypatch, capsys, host, host["agent"], table)
    _assert_pairing_hint(out, issues)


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
    out, issues = _doctor(monkeypatch, capsys, host["agent"], host["table"])
    if hidden:
        assert "could not check the session store (hidden from this shell)" in out, out
        assert "not paired yet" not in out, out
        assert issues == []
    else:
        _assert_pairing_hint(out, issues)


def test_a_cgroup_slice_alone_keeps_the_pairing_hint(host, tmp_path, monkeypatch, capsys) -> None:
    """Sandbox off, cgroup limits on: confinement evidence, but no stand-in masks the folder."""
    cgroup = tmp_path / "cgroup"
    cgroup.write_text(f"0::/{sandbox_tiers._CGROUP_AGENTS_SLICE}/agent.scope\n", encoding="utf-8")
    monkeypatch.delenv(sandbox_tiers._IN_SANDBOX_MARKER, raising=False)
    monkeypatch.setattr(
        cli_doctor.sandbox, "agent_confinement_evidence", lambda: _real_evidence(str(cgroup))
    )
    assert confinement._doctor_vantage_confined() is True, "the slice must count as confined"

    out, issues = _run(
        monkeypatch, capsys, host, host["agent"], _mount_line(30, "/", host["agent"])
    )
    _assert_pairing_hint(out, issues)

"""``kirocrew doctor`` run from a Bot's shell in a Linux agent sandbox.

On Linux the agent sandbox masks ``<data home>/whatsapp/`` with an EMPTY tmpfs
bind (``sandbox_leaves._CREW_HIDDEN_LEAVES`` / ``sandbox_precreate``), so the
session store's ``stat`` answers "no such file" instead of refusing. The doctor
row must not then tell the Bot that a paired device is "not paired yet" and send
it to the dashboard to pair again: from a confined shell an absent store proves
nothing, exactly like a refused ``stat``.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from kiro_crew import cli_doctor, platform_compat
from kiro_crew.doctor_checks import confinement

# What /proc/self holds in Kiro Crew's own Linux agent shell: one identity uid
# mapping of length one, and seccomp filtering (the shape
# ``confinement._process_userns_vantage_confined`` recognises).
_AGENT_SHELL_PROC = {"uid_map": "1000 1000 1\n", "status": "Name:\tpython\nSeccomp:\t2\n"}
# An ordinary terminal on the same host: the full uid range, no seccomp filter.
_OWN_TERMINAL_PROC = {
    "uid_map": "0 0 4294967295\n",
    "status": "Name:\tpython\nSeccomp:\t0\n",
}


def _cfg():
    from kiro_crew.config import KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.whatsapp.enabled = True
    cfg.whatsapp.groups = [{"jid": "120363000000000001@g.us"}]
    return cfg


@pytest.fixture()
def host(tmp_path: Path, monkeypatch) -> dict[str, Path]:
    """The real data home holds a PAIRED store; the agent's view masks its folder."""
    from kiro_crew.whatsapp.client import default_db_path

    real_home = tmp_path / "real-home"
    store = default_db_path(real_home)
    store.parent.mkdir(parents=True)
    with sqlite3.connect(store) as conn:
        conn.execute("CREATE TABLE whatsmeow_device (jid TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO whatsmeow_device VALUES ('1.0:1@s.whatsapp.net')")
    conn.close()

    # The agent's mount namespace: the same data home, with ``whatsapp/``
    # replaced by the sandbox's empty writable mask.
    agent_view = tmp_path / "agent-view"
    (agent_view / "whatsapp").mkdir(parents=True)

    monkeypatch.setattr("kiro_crew.whatsapp.client.neonize_available", lambda: True)
    # No Seatbelt on Linux: the verdict comes from /proc/self only.
    monkeypatch.setattr(cli_doctor.sandbox, "agent_confinement_evidence", lambda: None)
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    return {"real": real_home, "agent": agent_view}


def _run(monkeypatch, capsys, home: Path, proc: dict[str, str]) -> tuple[str, list[str]]:
    monkeypatch.setattr(cli_doctor, "data_home", lambda: home)
    monkeypatch.setattr(cli_doctor, "_read_linux_proc_self", lambda name: proc[name])
    issues: list[str] = []
    cli_doctor._doctor_whatsapp(_cfg(), issues)
    return capsys.readouterr().out, issues


def test_a_masked_store_in_an_agent_sandbox_is_not_called_unpaired(
    host, monkeypatch, capsys
) -> None:
    out, issues = _run(monkeypatch, capsys, host["agent"], _AGENT_SHELL_PROC)
    flat = " ".join(out.split())

    assert "not paired yet" not in out, out
    assert "Pair from the dashboard" not in out, out
    assert "could not check the session store" in out, out
    assert "run `kirocrew doctor` from your own terminal" in flat, out
    assert "groups:      ✅ 1 configured" in out, "the section must finish"
    assert issues == []


def test_the_same_paired_store_reads_paired_from_the_own_terminal(
    host, monkeypatch, capsys
) -> None:
    """Control: the store the agent's view hides IS paired."""
    out, issues = _run(monkeypatch, capsys, host["real"], _OWN_TERMINAL_PROC)
    assert "session:     ✅ paired session store" in out, out
    assert issues == []


def test_an_absent_store_from_the_own_terminal_still_says_not_paired_yet(
    host, monkeypatch, capsys
) -> None:
    """Left alone: outside a sandbox an absent store IS a channel to pair."""
    out, issues = _run(monkeypatch, capsys, host["agent"], _OWN_TERMINAL_PROC)
    assert "not paired yet" in out, out
    assert "Pair from the dashboard" in out, out
    assert "could not check" not in out, out
    assert issues == []


def test_a_broken_confinement_probe_keeps_the_not_paired_row(host, monkeypatch, capsys) -> None:
    """Left alone: a probe that raises reads as "not known to be confined"."""
    monkeypatch.setattr(cli_doctor, "data_home", lambda: host["agent"])

    def _broken() -> bool:
        raise RuntimeError("probe failed")

    monkeypatch.setattr(confinement, "_doctor_vantage_confined", _broken)
    issues: list[str] = []
    cli_doctor._doctor_whatsapp(_cfg(), issues)
    out = capsys.readouterr().out
    assert "not paired yet" in out, out
    assert issues == []

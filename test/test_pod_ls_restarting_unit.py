"""``pod ls`` and a pod whose unit is in its ``Restart=on-failure`` backoff.

Between a crash and the restart systemd shows the unit ``activating (auto-restart)``:
it comes back by itself, so the text listing must not print its HOME as one "left by a
pod that went away" with a reclaim line. The ``--json`` documents are read by other
tools and stay as they are. ``systemctl --user`` is faked at ``rt.systemctl`` the way
systemd answers: ``list-units --state=active`` lists only the active units.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cp,
    _isolate_pod_host_state,
    _systemd_backend,
)

from kiro_crew import cli_parser_admin
from kiro_crew.pod import cli as pod_cli
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig

#: Pod name -> the unit's ActiveState; a name with no entry has no unit.
STATES = {"busy": "active", "crashy": "activating", "failed-once": "failed"}


def _ls(argv: list[str]) -> None:
    parser = argparse.ArgumentParser()
    cli_parser_admin.register_pod_parser(parser.add_subparsers(dest="command"))
    pod_cli.dispatch(parser.parse_args(["pod", "ls", *argv]))


@pytest.fixture
def calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Homes for a running pod, a restarting pod and two that really went away."""
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setattr(rt, "IS_LINUX", True)
    cfg = PodConfig.load()
    for n in (*STATES, "gone"):
        (cfg.pod_root / n).mkdir(parents=True)
    calls: list[list[str]] = []

    def name_of(unit: str) -> str:
        return unit[len(cfg.unit_prefix) + 1 : -len(".service")]

    def fake_systemctl(*args: str, timeout: int = 15) -> subprocess.CompletedProcess:
        calls.append(list(args))
        if args[0] == "list-units":
            rows = [
                f"{cfg.unit_prefix}@{n}.service loaded {s} running Kiro Crew pod {n}\n"
                for n, s in sorted(STATES.items())
                if s == "active"
            ]
            return _cp(stdout="".join(rows))
        if args[0] == "show":
            state = STATES.get(name_of(args[1]), "inactive")
            return _cp(stdout=f"ActiveState={state}\nNRestarts=0\n")
        return _cp(stdout="")

    monkeypatch.setattr(rt, "systemctl", fake_systemctl)
    monkeypatch.setattr(rt, "health", lambda c, n, p, timeout=3: 200)
    return calls


def _reclaim_names(text: str) -> list[str]:
    return [ln.split()[0] for ln in text.splitlines() if "reclaim: kirocrew pod down" in ln]


def test_a_restarting_pod_is_not_offered_for_reclaim(
    calls: list[list[str]], capsys: pytest.CaptureFixture
) -> None:
    _ls([])
    out = capsys.readouterr().out
    assert _reclaim_names(out) == ["failed-once", "gone"], out
    assert "2 orphaned pod HOME(s)" in out
    assert (
        "1 pod HOME(s) whose unit systemd still holds, so not orphaned "
        "(`activating`: starting, or restarting after a crash):"
    ) in out
    assert any(
        ln.split() == ["crashy", "activating", "logs:", "kirocrew", "pod", "logs", "crashy"]
        for ln in out.splitlines()
    ), out
    # `failed-once` (failed) and `gone` (no unit: systemd answers inactive) are gone.
    assert "could not be read" not in out


UNREAD_HEADER = (
    "pod HOME(s) whose unit state could not be read, so not offered for reclaim "
    "(it may be restarting):"
)


def _unread_rows(text: str) -> list[list[str]]:
    lines = text.splitlines()
    heads = [i for i, ln in enumerate(lines) if ln.endswith(UNREAD_HEADER)]
    rows: list[list[str]] = []
    for ln in lines[heads[0] + 1 :] if heads else []:
        if not ln.startswith("  "):
            break
        rows.append(ln.split())
    return rows


@pytest.mark.parametrize(
    "error",
    [
        rt.PodError("`systemctl --user show` did not answer within 15s"),
        BlockingIOError(11, "Resource temporarily unavailable"),
        FileNotFoundError(2, "No such file or directory"),
        PermissionError(13, "Permission denied"),
    ],
    ids=type,
)
def test_an_unanswered_unit_query_offers_no_reclaim(
    calls: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    error: Exception,
) -> None:
    """``crashy``'s ``show`` times out or cannot start: it may be restarting, so it is
    not offered."""
    real_unit_state = rt.unit_state

    def unanswered(c: PodConfig, n: str) -> tuple[str, int]:
        if n == "crashy":
            raise error
        return real_unit_state(c, n)

    monkeypatch.setattr(rt, "unit_state", unanswered)
    _ls([])
    out = capsys.readouterr().out
    assert _reclaim_names(out) == ["failed-once", "gone"], out
    assert f"\n1 {UNREAD_HEADER}" in out
    assert _unread_rows(out) == [["crashy", "logs:", "kirocrew", "pod", "logs", "crashy"]]
    assert "systemd still holds" not in out


def test_an_unknown_unit_state_offers_no_reclaim(
    calls: list[list[str]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """``show`` printed no ActiveState line for any unit: no proof any HOME is gone."""
    monkeypatch.setattr(rt, "unit_state", lambda c, n: ("unknown", 0))
    _ls([])
    out = capsys.readouterr().out
    assert _reclaim_names(out) == []
    assert "orphaned pod HOME(s)" not in out
    assert [r[0] for r in _unread_rows(out)] == ["crashy", "failed-once", "gone"]


def test_a_directory_that_is_no_pod_name_is_not_called_restarting(
    calls: list[list[str]], tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """It can have no unit, so no ``show`` is asked and it stays an orphan."""
    (tmp_path / "pods" / "my notes").mkdir()
    _ls([])
    out = capsys.readouterr().out
    assert "my notes" in out
    assert "could not be read" not in out
    assert not [c for c in calls if c[0] == "show" and "my notes" in c[1]]


@pytest.mark.parametrize("argv", [["--json"], ["--json", "--orphans"]])
def test_the_json_documents_are_unchanged_and_ask_no_unit_state(
    argv: list[str], calls: list[list[str]], capsys: pytest.CaptureFixture
) -> None:
    _ls(argv)
    doc = json.loads(capsys.readouterr().out)
    pods = doc["pods"] if isinstance(doc, dict) else doc
    assert [row["name"] for row in pods] == ["busy"]
    if isinstance(doc, dict):
        assert [(o["name"], o["unused"]) for o in doc["orphans"]] == [
            ("crashy", True),
            ("failed-once", True),
            ("gone", True),
        ]
    assert not [c for c in calls if c[0] == "show"]

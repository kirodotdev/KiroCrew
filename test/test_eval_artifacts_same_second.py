"""Two ``kirocrew eval`` runs that finish in the same second keep one artifact pair each.

``write_eval_artifacts`` names the report and the JSON summary after the run's
timestamp, which has a resolution of one second. Two runs that end in the same
second (two evals a script or a Bot starts side by side in one project, or the
``eval run --suite tasks`` batch writing into the same ``--out``) must not write
over each other: each run's "Results saved to" lines must name files that hold
that run's own results.

The real ``_run_eval`` and ``EvalRunner`` run here; only the model is scripted and
the clock the file name is read from is fixed, so both runs end "in one second"
without waiting on a real clock.
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from windows_sim import colliding_clock

from kiro_crew import cli_commands as cc
from kiro_crew import cli_commands_eval
from kiro_crew.acp.types import AcpEvent as LLMEvent
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK

_FIXED = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)


class _Scripted:
    """A provider that answers every turn with ``reply``."""

    cwd = ""
    model_pin_refused = ""

    def __init__(self, reply: str) -> None:
        self._reply = reply

    async def start(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    def set_workspace(self, path: Any) -> None:
        pass

    async def stream(self, message: str, **_kwargs: Any):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=self._reply)
        yield LLMEvent(kind=EVENT_COMPLETE)

    async def approve_tool(self, request_id: Any) -> None:
        pass

    async def reject_tool(self, request_id: Any) -> None:
        pass

    def context_usage_pct(self) -> float:
        return 0.0


def _scenario(folder: Path, name: str) -> Path:
    doc = {
        "name": name,
        "dimensions": ["d"],
        "sessions": [
            {
                "name": "only",
                "turns": [{"user": "say ok", "assertions": [{"type": "contains", "value": "ok"}]}],
            }
        ],
    }
    path = folder / f"{name}.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _args(eval_file: Path) -> argparse.Namespace:
    return argparse.Namespace(
        scenarios=[],
        all_scenarios=False,
        judge=False,
        eval_dir=None,
        eval_file=str(eval_file),
        agent=None,
        model=None,
        repeat=1,
    )


def _saved_paths(out: str) -> list[Path]:
    """The two paths a run's "Results saved to" block names (report, JSON)."""
    block = out.split("Results saved to:")[-1]
    return [Path(p) for p in re.findall(r"^\s+(\S.*\.(?:md|json))$", block, re.M)]


@pytest.fixture
def frozen_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    reply = {"text": "ok"}

    def factory(session_key: str, **_kwargs: Any) -> _Scripted:
        return _Scripted(reply["text"] if session_key.startswith("eval_only_") else "")

    with (
        patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()),
        patch("kiro_crew.cli_commands.build_provider_factory", return_value=factory),
        patch("kiro_crew.agent_sdk.backends.ensure_kiro_cli_kas_verdict"),
        colliding_clock("kiro_crew.cli_commands_eval", at=_FIXED),
    ):
        yield reply


@pytest.mark.asyncio
async def test_two_runs_in_one_second_each_keep_their_own_results(
    tmp_path: Path, frozen_run: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    alpha = _scenario(tmp_path, "alpha")
    beta = _scenario(tmp_path, "beta")

    await cc._run_eval(_args(alpha))  # passes
    first = _saved_paths(capsys.readouterr().out)

    frozen_run["text"] = "nope"
    with pytest.raises(SystemExit) as exc:  # fails, in the same second
        await cc._run_eval(_args(beta))
    assert exc.value.code == 1
    second = _saved_paths(capsys.readouterr().out)

    assert len(first) == 2 and len(second) == 2
    # Each run named its own pair of files ...
    assert set(first).isdisjoint(second)
    # ... and four files are on disk, not two.
    saved = sorted(p.name for p in (tmp_path / "eval_results").iterdir())
    assert len(saved) == 4, saved
    # What the first run printed still holds the first run's result.
    first_json = json.loads(first[1].read_text(encoding="utf-8"))
    assert [s["name"] for s in first_json["scenarios"]] == ["alpha"]
    assert first_json["overall_passed"] == 1
    assert "alpha" in first[0].read_text(encoding="utf-8")
    second_json = json.loads(second[1].read_text(encoding="utf-8"))
    assert [s["name"] for s in second_json["scenarios"]] == ["beta"]
    assert second_json["overall_passed"] == 0


def test_a_lone_run_keeps_the_plain_timestamp_name(tmp_path: Path) -> None:
    """The first pair of a second keeps ``eval_<ts>.md`` / ``.json``, as on the pin."""
    report, summary = cli_commands_eval.write_eval_artifacts(
        tmp_path / "eval_results", "20261216_120000", "# r", {"timestamp": "20261216_120000"}
    )
    assert (report.name, summary.name) == ("eval_20261216_120000.md", "eval_20261216_120000.json")
    assert report.read_text(encoding="utf-8") == "# r\n"
    assert json.loads(summary.read_text(encoding="utf-8")) == {"timestamp": "20261216_120000"}


def test_the_tasks_summary_writer_never_replaces_an_earlier_pair(tmp_path: Path) -> None:
    """``eval run --suite tasks`` writes through the same function into ``--out``."""
    out = tmp_path / "out"
    out.mkdir()
    ts = "20261216_120000"
    first = cli_commands_eval.write_eval_artifacts(out, ts, "# one", {"summary": [1]})
    second = cli_commands_eval.write_eval_artifacts(out, ts, "# two", {"summary": [2]})

    assert set(first).isdisjoint(second)
    assert json.loads(first[1].read_text(encoding="utf-8")) == {"summary": [1]}
    assert first[0].read_text(encoding="utf-8") == "# one\n"
    assert json.loads(second[1].read_text(encoding="utf-8")) == {"summary": [2]}
    assert second[0].read_text(encoding="utf-8") == "# two\n"


def test_a_report_that_cannot_be_written_keeps_the_summary(tmp_path: Path) -> None:
    """A failed report write raises, and the run's summary is already on disk."""
    out = tmp_path / "out"
    (out / "eval_20261216_120000.md").mkdir(parents=True)  # the report name is a folder
    with pytest.raises(OSError):
        cli_commands_eval.write_eval_artifacts(out, "20261216_120000", "# r", {"summary": [1]})
    saved = json.loads((out / "eval_20261216_120000.json").read_text(encoding="utf-8"))
    assert saved == {"summary": [1]}

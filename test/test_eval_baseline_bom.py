"""``kirocrew eval --baseline`` reads a saved run that carries a UTF-8 byte-order mark.

PowerShell 5.1's ``Set-Content -Encoding UTF8`` / ``Out-File -Encoding utf8`` and
Notepad's "UTF-8 with BOM" put ``EF BB BF`` in front of the JSON. The file is still
the run the command wrote, so the gate must read it, not drop it as "not an eval
result file". The real ``_run_eval`` runs with a scripted model.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from kiro_crew import cli_commands as cc
from kiro_crew.acp.types import AcpEvent as LLMEvent
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.eval import baseline
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK

_BOM = b"\xef\xbb\xbf"


class _Scripted:
    cwd = ""

    def __init__(self, replies: list[str]) -> None:
        self._replies = replies

    async def start(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    def set_workspace(self, path: Any) -> None:
        pass

    async def stream(self, message: str, **_kwargs: Any):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=self._replies.pop(0) if self._replies else "")
        yield LLMEvent(kind=EVENT_COMPLETE)

    async def approve_tool(self, request_id: Any) -> None:
        pass

    async def reject_tool(self, request_id: Any) -> None:
        pass

    def context_usage_pct(self) -> float:
        return 0.0


def _args(**over: Any) -> argparse.Namespace:
    base: dict[str, Any] = {
        "scenarios": [],
        "all_scenarios": False,
        "judge": False,
        "eval_dir": None,
        "eval_file": None,
        "agent": None,
        "model": None,
        "repeat": 1,
        "baseline": None,
        "max_drop": None,
        "junit": None,
    }
    base.update(over)
    return argparse.Namespace(**base)


@pytest.fixture
def replies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    script: list[str] = []

    def factory(session_key: str, **_kwargs: Any) -> _Scripted:
        return _Scripted(script if session_key.startswith("eval_only_") else [])

    with (
        patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()),
        patch("kiro_crew.cli_commands.build_provider_factory", return_value=factory),
        patch("kiro_crew.agent_sdk.backends.ensure_kiro_cli_kas_verdict"),
    ):
        yield script


def _folder(tmp_path: Path) -> Path:
    folder = tmp_path / "evals"
    folder.mkdir()
    asserts = [{"type": "contains", "value": w} for w in ("ok", "yes")]
    doc = {
        "name": "alpha",
        "sessions": [{"name": "only", "turns": [{"user": "say", "assertions": asserts}]}],
    }
    (folder / "alpha.json").write_text(json.dumps(doc), encoding="utf-8")
    return folder


async def _saved_run(tmp_path: Path, replies: list[str], folder: Path) -> Path:
    """Run once (alpha scores 2/2) and return the eval_<ts>.json the command wrote."""
    replies.append("ok yes")
    await cc._run_eval(_args(eval_dir=str(folder)))
    return next((tmp_path / "eval_results").glob("eval_*.json"))


@pytest.mark.asyncio
async def test_a_saved_run_with_a_byte_order_mark_still_gates(
    tmp_path: Path, replies: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _folder(tmp_path)
    saved = await _saved_run(tmp_path, replies, folder)
    copy = tmp_path / "main.json"
    copy.write_bytes(_BOM + saved.read_bytes())  # what Set-Content -Encoding UTF8 writes
    capsys.readouterr()

    replies.append("ok")  # alpha now scores 1/2
    target = tmp_path / "eval.xml"
    with pytest.raises(SystemExit) as exc:
        await cc._run_eval(_args(eval_dir=str(folder), baseline=str(copy), junit=str(target)))
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "ignored" not in captured.err
    assert "Regression: alpha: 1.00 -> 0.50 (allowed drop 0.00)" in captured.out
    assert 'message="score fell from 1.00 to 0.50"' in target.read_text(encoding="utf-8")


def test_load_baseline_reads_the_marked_file_as_the_unmarked_one(tmp_path: Path) -> None:
    body = json.dumps({"scenarios": [{"name": "alpha", "passed": True, "assertions": "2/2"}]})
    plain, marked = tmp_path / "plain.json", tmp_path / "marked.json"
    plain.write_bytes(body.encode("utf-8"))
    marked.write_bytes(_BOM + body.encode("utf-8"))
    assert baseline.load_baseline(str(plain)) == ({"alpha": 1.0}, "")
    assert baseline.load_baseline(str(marked)) == ({"alpha": 1.0}, "")


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(_BOM + b"not json", id="marked-text-that-is-not-json"),
        pytest.param(_BOM + _BOM + b'{"scenarios": []}', id="two-marks"),
        pytest.param(_BOM + b'{"scenarios": []}', id="marked-run-with-no-scenarios"),
    ],
)
def test_a_marked_file_that_is_not_a_run_is_still_refused(tmp_path: Path, raw: bytes) -> None:
    path = tmp_path / "x.json"
    path.write_bytes(raw)
    assert baseline.load_baseline(str(path)) == (None, "it is not an eval result file")

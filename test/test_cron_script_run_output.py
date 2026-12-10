"""A script cron run keeps what the script printed, on its history row's trace.

One test starts a real launcher child; the rest drive the pure helpers.
``run_script_sandboxed`` returns the end of the child's stdout (without the
launcher's status line) and stderr as ``output``, redacted and bounded. The
gateway's script callback puts it on the runtime-only ``CronJob.run_output``,
and the run's history row carries it as its ``trace``, which the Logs tab shows,
for a successful run and a failed one alike.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cron_gateway_integration_helpers import _make_gw, _make_script_job, _run_script_callback
from cron_script_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cron_caller_is_named,
    _crons_dir_tracks_patched_home,
)

from kiro_crew.cron import CronService
from kiro_crew.cron_history import CronRunRecord
from kiro_crew.cron_script import _script_output, run_script_sandboxed
from kiro_crew.cron_script_redaction import _MAX_SCRIPT_OUTPUT_TAIL, _output_tail


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    """Run the launcher directly, with ``src/`` importable in the child."""
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    _floor_monkeypatch.setenv("PYTHONPATH", src_dir)
    _floor_monkeypatch.setattr(
        "kiro_crew.cron_script.wrap_argv", lambda argv, **k: (list(argv), None)
    )


def _run_body(tmp_path: Path, body: str) -> dict:
    crons = tmp_path / ".kirocrew" / "crons"
    crons.mkdir(parents=True)
    script = crons / "scan.py"
    script.write_text("import sys\n" + body, newline="\n", encoding="utf-8")
    with patch("pathlib.Path.home", return_value=tmp_path):
        return run_script_sandboxed(f"{script}:check", "sj1", timeout=60)  # flake-ok: ceiling only


def test_a_failed_run_keeps_the_end_of_a_long_output_and_its_stderr(tmp_path):
    # The module's one real launcher child: every other case is a pure function.
    result = _run_body(
        tmp_path,
        "def check(ctx):\n"
        "    for i in range(4000):\n"
        "        print(f'trace line {i:05d} ' + 'x' * 20)\n"
        "    print('to stderr', file=sys.stderr)\n"
        "    raise RuntimeError('always-fails: deliberate failure')\n",
    )

    assert result["status"] == "error"
    assert result["error"] == "RuntimeError: always-fails: deliberate failure"
    out = result["output"]
    assert out.endswith("trace line 03999 " + "x" * 20 + "\n\nstderr:\nto stderr")
    # The end is kept, cut at a line start, and the cut is marked.
    assert out.startswith("...\ntrace line ")
    assert "trace line 00000" not in out
    assert len(out) <= _MAX_SCRIPT_OUTPUT_TAIL + len("\n\nstderr:\nto stderr")


def test_nothing_printed_is_no_output():
    assert _script_output("\n__tag__:{}\n", "  \n", "__tag__:", {}) == ""


@pytest.mark.parametrize(
    ("text", "start"),
    # One line past the limit but inside the redaction window, which masks a
    # line it severs whole.
    [(("line " * 20 + "\n") * 2000, "...\nline "), ("y" * 17_000, "...y")],
    ids=["many_lines", "one_long_line"],
)
def test_a_long_output_keeps_its_end_within_the_limit(text, start):
    kept = _output_tail(text + "the end")
    assert len(kept) <= _MAX_SCRIPT_OUTPUT_TAIL
    assert kept.startswith(start)
    assert kept.endswith("the end")


def test_the_status_line_is_left_out_and_granted_values_are_scrubbed():
    tag = "__tag__:"
    out = _script_output(
        "token=vault-value-123\n\n" + tag + '{"status": "ok"}\n', "", tag, {"K": "vault-value-123"}
    )
    assert "vault-value-123" not in out
    assert tag not in out
    assert out.startswith("token=")


@pytest.mark.parametrize("sep", [chr(0x2028), chr(0x2029), "\r", "\x0b", "\x85"])
def test_a_granted_value_holding_a_line_separator_is_scrubbed(sep):
    # Splitting the capture first would turn the separator into a newline,
    # and the exact-value scrub would then miss the value.
    value = f"vault{sep}value-123"
    out = _script_output(f"got {value}\n", f"err {value}\n", "__tag__:", {"K": value})
    assert "vault" not in out
    assert "value-123" not in out


@pytest.fixture
def _quiet_sel(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.sel as sel_mod

    _floor_monkeypatch.setattr(sel_mod, "sel", lambda: MagicMock())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result",
    [
        {"status": "ok", "output": "printed"},
        {"status": "error", "error": "RuntimeError: boom", "output": "printed"},
        {"status": "report", "message": "msg", "output": "printed"},
    ],
    ids=["ok", "error", "report"],
)
async def test_the_callback_puts_the_output_on_the_run(result, _quiet_sel):
    job = _make_script_job()
    try:
        await _run_script_callback(_make_gw(), job, result)
    except RuntimeError:
        pass  # an error status raises, for the scheduler to record
    assert job.run_output == "printed"


@pytest.mark.asyncio
async def test_the_history_row_traces_this_runs_output(tmp_path, _quiet_sel) -> None:
    svc = CronService(base_dir=tmp_path)
    svc._history.append = AsyncMock()
    outcome: dict = {"output": "printed", "result": "", "fail": True}

    async def run(job):
        if outcome["output"] is not None:
            job.run_output = outcome["output"]
        if outcome["result"]:
            job.set_run_result(outcome["result"])
        if outcome["fail"]:
            job.last_status = "error"
            job.last_error = "RuntimeError: boom"

    svc._on_job = run
    job = svc.add_job("poller", "go", every_secs=120)

    async def row() -> CronRunRecord:
        await svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled"))
        return svc._history.append.await_args.args[0]

    failed = await row()
    assert (failed.status, failed.trace, failed.summary) == (
        "failure",
        "printed",
        "RuntimeError: boom",
    )
    outcome.update(output="printed", result="msg", fail=False)
    assert (await row()).trace == "printed\n\nmsg"
    # The output is this run's alone: a run that sets none traces nothing.
    outcome.update(output=None, result="", fail=False)
    job.run_output = "stale"
    assert (await row()).trace == ""

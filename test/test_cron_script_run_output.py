"""A script cron run keeps what the script printed, on its history row's trace.

One test starts a real launcher child; the rest drive the pure helpers.
``run_script_sandboxed`` returns the end of the child's stdout (without the
launcher's status line) and stderr as ``output``, redacted and bounded. The
gateway's script callback puts it on the runtime-only ``CronJob.run_output``,
and the run's history row carries it as its ``trace``, which the Logs tab shows,
for a successful run and a failed one alike.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cron_gateway_integration_helpers import _make_gw, _make_script_job, _run_script_callback
from cron_script_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cron_caller_is_named,
    _crons_dir_tracks_patched_home,
)
from redaction_structured_cases import COMMAND_PAST_A_QUOTE, PEM_BEGIN, PEM_END

from kiro_crew import security
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_history import CronRunRecord
from kiro_crew.cron_script import (
    _MAX_COMMAND_OUTPUT,
    _MAX_COMMAND_STDERR,
    _MAX_FAILED_COMMAND_STDOUT,
    ScriptContext,
    _script_output,
    run_command_sandboxed,
    run_script_sandboxed,
)
from kiro_crew.cron_script_redaction import (
    _MAX_BAD_OUTPUT_HEAD,
    _MAX_SCRIPT_OUTPUT_TAIL,
    _MAX_SCRIPT_STDERR_TAIL,
    _REDACT_STRADDLE_MARGIN,
    _output_tail,
)
from kiro_crew.testing.synthetic_credentials import ALNUM, B64, synth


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


@pytest.mark.parametrize("text,_shown,logged", COMMAND_PAST_A_QUOTE)
def test_a_value_past_its_escaped_quote_is_masked_whole_in_what_a_script_cron_reports(
    text: str, _shown: str | None, logged: str
) -> None:
    # The kept output (the run's trace), the failure reason read from stderr and a notify()
    # text read a value on past a quote its quoting escapes, so what follows that quote is
    # masked with the value.
    assert _output_tail(text) == logged
    ctx = ScriptContext(job=CronJob(id="sj1", name="x", message="", schedule=None))
    ctx._post = MagicMock(return_value={})
    ctx.notify(text)
    assert ctx._post.call_args.args[1]["text"] == logged
    proc = MagicMock(returncode=1)
    proc.communicate.return_value = (text, text)
    with (
        patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
        patch("subprocess.Popen", return_value=proc),
    ):
        result = run_script_sandboxed("/f.py:run", "j1", "")
    assert "evil.test" not in result["error"] and "evil.test" not in result["output"]


_SEVERED = synth(30, ALNUM, 81)
_SEVERED_LEAD = 'export DB_PASSWORD="ab\\"'
# How far into the 30 characters past the escaped quote each site's cut lands.
_SEVERED_AT = 10
_FILLER_LINE = "y" * 79 + "\n"


def _lines(n: int, line: str = _FILLER_LINE) -> str:
    """*n* characters of whole filler lines, padded with blank ones."""
    body = line * (n // len(line))
    return body + "\n" * (n - len(body))


def _cut_head(cut: int, line: str = _FILLER_LINE) -> str:
    """A text whose first *cut* characters end inside the password's value."""
    before = _lines(cut - len(_SEVERED_LEAD) - _SEVERED_AT, line)
    return before + _SEVERED_LEAD + _SEVERED + '"\n' + _lines(1000) + "end"


def _cut_tail(keep: int) -> str:
    """A text whose last *keep* characters start inside the password's value."""
    after = '"\n' + _lines(keep - (len(_SEVERED) - _SEVERED_AT) - 5) + "end"
    return _lines(1000) + _SEVERED_LEAD + _SEVERED + after


def _command_run(stdout: str, stderr: str, code: int) -> dict:
    proc = MagicMock(returncode=code)
    proc.communicate.return_value = (stdout, stderr)
    with (
        patch("kiro_crew.cron_script._resolve_command_shell", return_value="/bin/sh"),
        patch("subprocess.Popen", return_value=proc),
    ):
        return run_command_sandboxed("boom")


def _script_run(stdout: str, stderr: str, code: int) -> dict:
    proc = MagicMock(returncode=code)
    proc.communicate.return_value = (stdout, stderr)
    with (
        patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
        patch("subprocess.Popen", return_value=proc),
    ):
        return run_script_sandboxed("/f.py:run", "j1", "")


def _blank_led_past_64kb() -> str:
    # Leading blank lines are trimmed from a failure report, so its 16KB head reaches the cut.
    return _cut_head(_MAX_COMMAND_OUTPUT, "\n")


def _key_led_past_64kb() -> str:
    # The key redacts to a tag twice the margin shorter, so the window's own cut lands in the value.
    key = "\n".join([PEM_BEGIN, *(synth(64, B64, s) for s in range(_REDACT_STRADDLE_MARGIN // 32))])
    key += f"\n{PEM_END}\n"
    return key + _cut_head(_MAX_COMMAND_OUTPUT + _REDACT_STRADDLE_MARGIN - len(key))


def _shrunk_after_the_cut_past_64kb() -> str:
    # A value the 64KB cut splits and a key after it shorten the window past its margin together.
    straddler = _SEVERED_LEAD + synth(490, ALNUM, 82) + '"\n'
    key = "\n".join([PEM_BEGIN, *(synth(64, B64, s) for s in range(58))]) + f"\n{PEM_END}\n"
    head = _lines(_MAX_COMMAND_OUTPUT - len(_SEVERED_LEAD) - 480) + straddler + key
    return head + _cut_head(_MAX_COMMAND_OUTPUT + _REDACT_STRADDLE_MARGIN - len(head))


@pytest.mark.parametrize(
    "reported",
    [
        # What a command's run stores: its output, redacted again by the gateway.
        lambda: security.redact(
            _command_run(_blank_led_past_64kb(), "", 0)["output"], escaped_quotes=True
        ),
        lambda: security.redact(
            _command_run(_key_led_past_64kb(), "", 0)["output"], escaped_quotes=True
        ),
        lambda: security.redact(
            _command_run(_shrunk_after_the_cut_past_64kb(), "", 0)["output"], escaped_quotes=True
        ),
        lambda: "\n".join(
            _command_run(_blank_led_past_64kb(), "", 1)[k] for k in ("output", "stdout")
        ),
        lambda: _command_run(_cut_head(_MAX_FAILED_COMMAND_STDOUT), "", 1)["output"],
        lambda: _command_run("", _cut_tail(_MAX_COMMAND_STDERR), 1)["output"],
        lambda: _script_run("", _cut_tail(_MAX_SCRIPT_STDERR_TAIL + _REDACT_STRADDLE_MARGIN), 1)[
            "error"
        ],
        lambda: _script_run(_cut_head(_MAX_BAD_OUTPUT_HEAD), "", 0)["error"],
        lambda: _output_tail(_cut_tail(_MAX_SCRIPT_OUTPUT_TAIL)),
    ],
    ids=[
        "command_output_past_64kb",
        "command_output_shrunk_window",
        "command_output_shrunk_after_the_cut",
        "failed_command_past_64kb",
        "failed_command_stdout_head",
        "failed_command_stderr_tail",
        "script_stderr_tail",
        "script_bad_output_head",
        "script_output_tail",
    ],
)
def test_a_value_a_cut_severs_past_its_escaped_quote_is_masked_whole(reported) -> None:
    # Each place a cron run's text is cut and then redacted for what the run reports: the
    # cut lands past the value's escaped quote, before its closing one.
    text = reported()
    assert text
    assert not any(_SEVERED[i : i + 8] in text for i in range(len(_SEVERED) - 7))


_BEFORE_THE_CUT = synth(30, ALNUM, 83)
_PAST_THE_CUT = synth(360, ALNUM, 84)
_KEY_BODY = "\n".join(synth(64, B64, s) for s in range(_REDACT_STRADDLE_MARGIN // 64 + 2))


@pytest.mark.parametrize(
    "keep,report",
    [
        (_MAX_BAD_OUTPUT_HEAD, lambda text: _script_run(text, "", 0)["error"]),
        (_MAX_COMMAND_OUTPUT, lambda text: _command_run(text, "", 0)["output"]),
    ],
    ids=["script_bad_output_head", "command_output_past_64kb"],
)
@pytest.mark.parametrize(
    "at_cut,past_cut,shown",
    [
        (_SEVERED_LEAD + _SEVERED[:10], _SEVERED[10:] + '"\n', ""),
        # Its mask shortens the window by more than the 200 characters a script's head keeps.
        ("", _SEVERED_LEAD + _PAST_THE_CUT + '"\n', ""),
        (_SEVERED_LEAD + _SEVERED + '"', "\n", ""),
        (
            _SEVERED_LEAD + _BEFORE_THE_CUT + '"\nError: boom\n' + _SEVERED_LEAD + _SEVERED[:10],
            _SEVERED[10:] + '"\n',
            "\nError: boom\n",
        ),
        # The cut lands between the backslash and the quote it escapes.
        ('export DB_PASSWORD="ab' + _SEVERED[:10] + "\\", '"' + _SEVERED[10:] + '"\n', ""),
        (f"{PEM_BEGIN}\n{_KEY_BODY[:140]}", f"{_KEY_BODY[140:]}\n{PEM_END}\n", ""),
    ],
    ids=[
        "crossing",
        "wholly_past",
        "ending_at_it",
        "one_before_one_crossing",
        "in_an_escape",
        "key",
    ],
)
def test_a_cut_head_keeps_the_text_before_a_value_whole(
    keep: int, report, at_cut: str, past_cut: str, shown: str
) -> None:
    # The cut lands between at_cut and past_cut, after clean lines that fill the head.
    before = _lines(keep - len(at_cut))
    head = report(before + at_cut + past_cut + _lines(_REDACT_STRADDLE_MARGIN) + "end")
    assert before in head and shown in head
    values = [_SEVERED, _BEFORE_THE_CUT, _PAST_THE_CUT, *_KEY_BODY.split("\n")]
    assert not any(v[i : i + 8] in head for v in values for i in range(len(v) - 7))


def test_a_shlex_quoted_password_is_masked_whole_in_a_notification() -> None:
    ctx = ScriptContext(job=CronJob(id="sj1", name="x", message="", schedule=None))
    ctx._post = MagicMock(return_value={})
    ctx.notify("export DB_PASSWORD=" + shlex.quote("ab'cdefghXYZ123"))
    assert ctx._post.call_args.args[1]["text"] == "export DB_PASSWORD='[REDACTED: credential]'"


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

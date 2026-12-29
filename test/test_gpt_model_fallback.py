"""The GPT review lanes fall back from Astra to Sol on capacity errors only.

The GPT lanes run ``openai.gpt-6.2-astra`` and fall
back to ``openai.gpt-6.2-sol`` only when Astra fails for capacity or throttling
(HTTP 429 or 503, ThrottlingException, ServiceUnavailable, ModelNotReady, the
CLI's "at capacity" wording). Any other failure keeps today's behaviour.

The helper is written by each lane's "Configure the review CLI" step from the
workflow's own text and sourced by every model step, for the same reason
``test_block_substantiation`` gives: a script under ``.github/scripts/`` is the
PR's own editable copy on a same-repo PR. This file pins the copies identical
and runs the real one.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from ai_review_workflows_helpers import _bash, _step_script, _workflow

LANES = ("codex-review.yml", "fork-gpt-review.yml")
BEGIN = "# --- gpt model fallback (one copy per GPT lane; pinned by test_gpt_model_fallback.py) ---"
END = "# --- end gpt model fallback ---"
PRIMARY = "openai.gpt-6.2-astra"
FALLBACK = "openai.gpt-6.2-sol"
CONFIGURE = "Configure the review CLI for Amazon Bedrock"


def _block(name: str) -> str:
    lines = _workflow(name).splitlines()
    starts = [i for i, line in enumerate(lines) if line.strip() == BEGIN]
    assert len(starts) == 1, f"{name}: expected exactly one fallback block"
    end = next(i for i in range(starts[0], len(lines)) if lines[i].strip() == END)
    block = lines[starts[0] : end + 1]
    indent = len(block[0]) - len(block[0].lstrip())
    return "\n".join(line[indent:] if line.strip() else "" for line in block) + "\n"


def _require_bash() -> str:
    bash = _bash()
    if bash is None:
        pytest.skip("the fallback helper requires Bash")
    return bash


@pytest.fixture(params=LANES)
def home(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    """A HOME the lane's real configure step has written config and helper into."""
    bash = _require_bash()
    home = tmp_path / "home"
    home.mkdir()
    script = tmp_path / "configure.sh"
    script.write_text(
        _step_script(_workflow(request.param), CONFIGURE), encoding="utf-8", newline="\n"
    )
    proc = subprocess.run(
        [bash, "-e", str(script)],
        check=False,
        capture_output=True,
        encoding="utf-8",
        cwd=tmp_path,
        env={**os.environ, "HOME": str(home), "GITHUB_STEP_SUMMARY": str(home / "summary.md")},
    )
    assert proc.returncode == 0, proc.stderr
    assert (home / ".codex" / "gpt-model-fallback.sh").is_file()
    return home


def _run(home: Path, body: str) -> subprocess.CompletedProcess[str]:
    harness = f'set -uo pipefail\n. "$HOME/.codex/gpt-model-fallback.sh"\n{body}\n'
    return subprocess.run(
        [_require_bash(), "-e", "-c", harness],
        check=False,
        capture_output=True,
        encoding="utf-8",
        cwd=home.parent,
        env={**os.environ, "HOME": str(home), "GITHUB_STEP_SUMMARY": str(home / "summary.md")},
    )


def _model(home: Path) -> str:
    for line in (home / ".codex" / "config.toml").read_text(encoding="utf-8").splitlines():
        if line.startswith("model = "):
            return line.split('"')[1]
    raise AssertionError("config.toml names no model")


class TestEveryGptLaneCarriesTheSameHelper:
    def test_lanes_are_byte_identical(self) -> None:
        assert _block("codex-review.yml") == _block("fork-gpt-review.yml")

    def test_the_helper_names_astra_then_sol(self) -> None:
        block = _block("codex-review.yml")
        assert "sed -i" not in block
        assert f'GPT_PRIMARY_MODEL="{PRIMARY}"' in block
        assert f'GPT_FALLBACK_MODEL="{FALLBACK}"' in block

    def test_the_config_starts_on_the_primary(self, home: Path) -> None:
        assert _model(home) == PRIMARY

    @pytest.mark.parametrize("name", LANES)
    def test_every_pass_calls_through_the_helper(self, name: str) -> None:
        text = _workflow(name)
        for n in (1, 2):
            assert (
                f'gpt_call "pass {n}" codex-pass-{n}.md "$RUNNER_TEMP/codex-pass-{n}-log.txt" "$PASS_WALL"'
                in text
            )
        # Every model step sources the helper the configure step wrote.
        assert text.count('. "$HOME/.codex/gpt-model-fallback.sh"') == text.count(
            'gpt_call "pass '
        ) + (1 if "gpt_call preflight" in text else 0)

    @pytest.mark.parametrize("name", LANES)
    def test_the_comment_names_the_model_that_answered(self, name: str) -> None:
        assert "paste -sd ';' \"$HOME/.codex/gpt-models-used\"" in _workflow(name)


CAPACITY_LOGS = {
    "429 after retries": "ERROR: exceeded retry limit, last status: 429 Too Many Requests, request id: abc\n",
    "bedrock throttling": 'ERROR: unexpected status 400: {"__type":"ThrottlingException"}\n',
    "503": "ERROR: unexpected status 503 Service Unavailable: upstream\n",
    "service unavailable": "ERROR: ServiceUnavailableException: try again\n",
    "model not ready": "ERROR: ModelNotReadyException: the model is warming up\n",
    "cli at capacity": "ERROR: Selected model is at capacity. Please try a different model.\n",
}
OTHER_LOGS = {
    "access denied": "ERROR: unexpected status 403 Forbidden: AccessDeniedException\n",
    "bad request": "ERROR: unexpected status 400 Bad Request: invalid model id\n",
    "refusal": "ERROR: This request has been flagged for potentially high-risk cyber activity\n",
    "throttle then refusal": CAPACITY_LOGS["429 after retries"]
    + "ERROR: This request has been flagged for potentially high-risk cyber activity\n",
    "timeout": "",
    # Echoed PR text is not the CLI's own error line.
    "echoed 429": "diff +ERROR: 429 Too Many Requests\n  ERROR: 429 Too Many Requests\n",
}


class TestTheCapacityClassifier:
    @pytest.mark.parametrize("log", CAPACITY_LOGS.values(), ids=CAPACITY_LOGS.keys())
    def test_capacity_errors_match(self, home: Path, log: str) -> None:
        (home / "log.txt").write_text("thinking...\n" + log, encoding="utf-8")
        assert _run(home, 'gpt_capacity_failure "$HOME/log.txt"').returncode == 0

    @pytest.mark.parametrize("log", OTHER_LOGS.values(), ids=OTHER_LOGS.keys())
    def test_other_errors_do_not(self, home: Path, log: str) -> None:
        (home / "log.txt").write_text("thinking...\n" + log, encoding="utf-8")
        assert _run(home, 'gpt_capacity_failure "$HOME/log.txt"').returncode != 0

    def test_an_error_outside_the_tail_does_not_match(self, home: Path) -> None:
        log = CAPACITY_LOGS["429 after retries"] + "x" * 5000 + "\n"
        (home / "log.txt").write_text(log, encoding="utf-8")
        assert _run(home, 'gpt_capacity_failure "$HOME/log.txt"').returncode != 0


#: A stand-in CLI: prints the reply file for the configured model and fails, or,
#: when that model has no reply file, answers by writing its output file.
FAKE_CLI = r"""
model="$(sed -n 's/^model = "\(.*\)"$/\1/p' "$HOME/.codex/config.toml")"
echo "$model" >> "$HOME/calls"
if [ ! -f "$HOME/reply-$model" ]; then echo "[GPT-REVIEWED] abc" > "$1"; exit 0; fi
cat "$HOME/reply-$model"
exit "${FAILURE_RC:-1}"
"""


class TestGptCall:
    def _call(
        self, home: Path, primary: str, fallback: str, *, wall: str = "5m", setup: str = ""
    ) -> tuple[int, list[str], str]:
        (home / "fake-cli.sh").write_text(FAKE_CLI, encoding="utf-8", newline="\n")
        for model, reply in ((PRIMARY, primary), (FALLBACK, fallback)):
            path = home / f"reply-{model}"
            path.unlink(missing_ok=True)
            if reply != "ok":
                path.write_text(reply, encoding="utf-8", newline="\n")
        body = (
            'timeout() { echo "$1" >> "$HOME/walls"; shift; "$@"; }\n'
            f'{setup}\nrc=0\ngpt_call "pass 1" "$HOME/out.md" "$HOME/log.txt" {wall} '
            'bash "$HOME/fake-cli.sh" "$HOME/out.md" || rc=$?\n'
            'echo "rc=$rc"\n'
        )
        proc = _run(home, body)
        assert proc.returncode == 0, proc.stderr
        rc = int(proc.stdout.strip().splitlines()[-1].removeprefix("rc="))
        calls = (home / "calls").read_text(encoding="utf-8").split()
        used = (home / ".codex" / "gpt-models-used").read_text(encoding="utf-8")
        return rc, calls, used

    def test_primary_answers_with_one_call(self, home: Path) -> None:
        rc, calls, used = self._call(home, "ok", "ok")
        assert (rc, calls) == (0, [PRIMARY])
        assert used == f"pass 1: `{PRIMARY}`\n"
        assert f"- GPT model, pass 1: `{PRIMARY}`" in (home / "summary.md").read_text(
            encoding="utf-8"
        )

    @pytest.mark.parametrize("log", CAPACITY_LOGS.values(), ids=CAPACITY_LOGS.keys())
    def test_a_capacity_error_retries_once_on_the_fallback(self, home: Path, log: str) -> None:
        rc, calls, used = self._call(home, log, "ok")
        assert (rc, calls) == (0, [PRIMARY, FALLBACK])
        assert _model(home) == FALLBACK
        assert (home / "out.md").read_text(encoding="utf-8").startswith("[GPT-REVIEWED]")
        assert used.startswith(f"pass 1: `{FALLBACK}` (fallback: `{PRIMARY}` hit a capacity")
        assert "no answer" not in used

    @pytest.mark.parametrize("log", OTHER_LOGS.values(), ids=OTHER_LOGS.keys())
    def test_any_other_error_keeps_todays_behaviour(self, home: Path, log: str) -> None:
        rc, calls, used = self._call(home, log, "ok")
        assert (rc, calls) == (1, [PRIMARY])
        assert _model(home) == PRIMARY
        assert not (home / "out.md").exists()
        assert used == f"pass 1: `{PRIMARY}`, no answer\n"

    def test_timeout_exit_with_a_throttle_does_not_retry(self, home: Path) -> None:
        rc, calls, used = self._call(
            home, CAPACITY_LOGS["503"], "ok", setup="export FAILURE_RC=124"
        )
        assert (rc, calls) == (124, [PRIMARY])
        assert used.endswith(", no answer\n")

    @pytest.mark.parametrize(("wall", "expected"), [("61s", ["61s", "60s"]), ("60", ["60s"])])
    def test_retry_uses_only_the_remaining_wall(
        self, home: Path, wall: str, expected: list[str]
    ) -> None:
        clock = 'date() { if [ -f "$HOME/calls" ]; then echo 101; else echo 100; fi; }'
        rc, calls, used = self._call(home, CAPACITY_LOGS["503"], "ok", wall=wall, setup=clock)
        assert (home / "walls").read_text(encoding="utf-8").splitlines() == expected
        if len(expected) == 1:
            assert (rc, calls) == (1, [PRIMARY])
            assert used.endswith(", no answer\n")
        else:
            assert (rc, calls) == (0, [PRIMARY, FALLBACK])

    def test_deadline_terminates_a_sleeping_cli(self, home: Path) -> None:
        if os.name == "nt" or not shutil.which("timeout"):
            pytest.skip("requires POSIX timeout")
        proc = _run(home, 'gpt_call pass "$HOME/out.md" "$HOME/log.txt" 1s sleep 10')
        assert proc.returncode == 124
        assert "no answer" in (home / "summary.md").read_text(encoding="utf-8")

    def test_the_fallback_is_tried_at_most_once(self, home: Path) -> None:
        log = CAPACITY_LOGS["429 after retries"]
        rc, calls, used = self._call(home, log, log)
        assert (rc, calls) == (1, [PRIMARY, FALLBACK])
        assert used.endswith(", no answer\n")

    def test_a_later_call_stays_on_the_fallback(self, home: Path) -> None:
        log = CAPACITY_LOGS["429 after retries"]
        self._call(home, log, "ok")
        (home / "calls").unlink()
        rc, calls, _ = self._call(home, log, log)
        # Already on the fallback: a capacity error there is not retried.
        assert (rc, calls) == (1, [FALLBACK])

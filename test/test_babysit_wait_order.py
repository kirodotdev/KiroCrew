"""The skills send a wait for CI to something that leaves the turn free.

An agent copies the ``babysit`` skill's loop word for word, so the loop is run here
against a stand-in ``gh``: it has to end on a failure as it does on a pass, and to give
up by itself when a check never settles.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_DEV = Path(kiro_crew.__file__).resolve().parent / "builtin_skills" / "kirocrew-dev"
_BABYSIT = _DEV / "babysit" / "SKILL.md"
_POLL_RUNNING = _DEV / "kirocrew-prepare-pr" / "references" / "poll-running.md"
_PR_URL = "https://github.com/kirodotdev/KiroCrew/pull/123"


def _waiting() -> str:
    text = _BABYSIT.read_text(encoding="utf-8")
    return text.split("### Wait without holding the turn", 1)[1].split("\n### ", 1)[0]


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_an_in_turn_wait_comes_after_a_monitor_and_a_background_job() -> None:
    section = _flat(_waiting())
    order = ["a monitor from the table", "`start_in_background: true`", "`wait(seconds=300"]
    places = [section.index(words) for words in order]
    assert places == sorted(places)
    # Every backend reads this skill, and only a session with background jobs has them.
    assert "**Background jobs are on**" in section
    assert "background jobs are off, and nothing else is left to do" in section


def test_no_row_sends_a_waiting_user_to_an_in_turn_wait() -> None:
    table = _BABYSIT.read_text(encoding="utf-8").split("| Work | Driver |", 1)[1]
    rows = [row for row in table.split("\n\n", 1)[0].splitlines() if "in-turn `wait`" in row]
    assert len(rows) == 1 and "Nothing can notify you and nothing else is left" in rows[0]


def test_a_pr_poll_that_cannot_arm_a_monitor_prefers_a_background_job() -> None:
    text = _flat(_POLL_RUNNING.read_text(encoding="utf-8"))
    assert text.index("`babysit` skill's background loop") < text.index("in-turn `wait`")
    # One status read is 8 ``gh`` calls, on a rate limit every session shares.
    # Under 5 minutes, or the engine checks in on a job that printed nothing for so long.
    assert "`sleep 240`" in text and "at most 15 rounds" in text


@pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None, reason="the loop is written for bash"
)
@pytest.mark.parametrize(
    ("codes", "sleeps"),
    [
        pytest.param([8, 8, 0], 2, id="ends-on-green"),
        pytest.param([8, 1], 1, id="ends-on-red"),
        pytest.param([0], 0, id="ends-at-once-when-final"),
        pytest.param([8] * 500, 59, id="gives-up-after-half-an-hour"),
    ],
)
def test_the_loop_ends_on_every_final_state_and_by_itself(codes: list[int], sleeps: int) -> None:
    block = re.search(r"```bash\n(.*?)```", _waiting(), re.DOTALL)
    assert block is not None
    loop = block[1].replace("<PR URL>", _PR_URL)
    assert loop.count(_PR_URL) == 2
    stand_ins = (
        f"codes=({' '.join(map(str, codes))}); polls=0; slept=0\n"
        "gh() { rc=${codes[$polls]:-0}; polls=$((polls+1)); return $rc; }\n"
        'sleep() { case "$1" in 30) slept=$((slept+1));; 60) early=$polls;; *) exit 90;; esac; }\n'
    )
    done = subprocess.run(
        ["bash", "-c", f"{stand_ins}{loop}\necho slept=$slept early=$early"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    # A line each round keeps KAS from checking in on a silent job, and the pause before
    # the first poll lets a push's checks appear. KAS never moves a command whose first
    # word is ``sleep``.
    assert done.stdout.split() == ["pending"] * sleeps + [f"slept={sleeps}", "early=0"]
    assert not loop.lstrip().startswith("sleep")

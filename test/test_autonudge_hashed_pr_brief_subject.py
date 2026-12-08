"""An instruction naming its pull request by a hashed number, with that pull request's
URL as the judge brief's one entry, is watched by a monitor on that pull request.

The hashed number names a pull request with no repository, so the instruction alone
resolves nothing when the session log names no repository. The brief's one entry then
supplies the subject, host included, whenever its number is the instruction's number.
Without a monitor the loop would re-inject its message every interval, stop at the
cycle cap an ungated loop gets, and its judge would never read the pull request. A
brief naming a different pull request is a blocker and never becomes the subject.

The test drives the real ``AutoNudgeService.add`` arm and real fire cycles (``_timer``)
with ``irq.poll`` replaced by a fake that publishes an unchanged OPEN reading. It counts
the polls and the delivered turns; no clock is involved.
"""

from __future__ import annotations

import json

import pytest
from autonudge_helpers import _enable  # noqa: F401

from kiro_crew import autonudge as _an
from kiro_crew import history
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service.subject import infer_monitor, infer_subject, loop_subject

URL = "https://github.com/kirodotdev/KiroCrew/pull/13936"
SUBJECT = "kirodotdev/KiroCrew#13936"
BRIEF = {
    "wake_when": "a reviewer asked for a change or a check failed",
    "quiet_when": "checks are still running",
    "targets": [URL],
}
SPELLINGS = (
    "Babysit PR #13936 until every check is green and it merges.",
    "Babysit pull request #13936 until every check is green and it merges.",
)


@pytest.fixture
def quiet_log(monkeypatch):
    """The session log names no repository for the number (the brief carries the URL)."""
    monkeypatch.setattr(
        history.ConversationLog,
        "derive_messages",
        lambda self, key: [{"role": "user", "content": "babysit my PR until it lands"}],
    )


def _open_poll(polled: list[int], hosts: list[str | None]):
    from kiro_crew.probes import gh_pr

    def _poll(identity, message, probe):
        config = json.loads(message)
        polled.append(int(config["pr"]))
        hosts.append(config.get("host"))
        probe.observation = gh_pr.PrObservation(
            repo=config["repo"],
            pr=int(config["pr"]),
            host=config.get("host", "github.com"),
            status="ok",
            observed_at=1_000.0,
            state="OPEN",
            merged_at="",
            head="a" * 40,
        )
        return _an.irq.Verdict(_an.irq.Outcome.QUIET, "checks still running")

    return _poll


@pytest.mark.parametrize("message", SPELLINGS)
def test_the_hashless_spelling_is_gated(message):
    """Control: the spelling the spec names as its example gets the brief's subject."""
    hashless = message.replace("#", "")
    monitor = infer_monitor(hashless, 1_000.0, judge=BRIEF)
    assert monitor is not None and monitor.target == SUBJECT


def test_a_brief_naming_another_pr_never_becomes_the_subject():
    """A brief whose one entry is a blocker names a blocker, not the subject."""
    blocker = {**BRIEF, "targets": ["https://github.com/kirodotdev/KiroCrew/pull/7"]}
    message = "Babysit PR #13936 until it merges; it waits on #7 landing first."
    monitor = infer_monitor(message, 1_000.0, judge=blocker)
    assert monitor is None


@pytest.mark.parametrize(
    "log",
    [
        pytest.param([URL], id="log-names-the-url"),
        pytest.param([SUBJECT], id="log-names-the-slug"),
        pytest.param([SUBJECT, "other/repo#13936"], id="log-names-two-repositories"),
    ],
)
def test_the_brief_pins_the_host_whatever_the_log_names(log):
    """The brief's entry, host included, is the subject whenever the numbers match."""
    subject = infer_subject(SPELLINGS[0], BRIEF, session_texts=log)
    assert subject is not None
    assert (subject.subject, subject.host_key) == (SUBJECT, "github.com")


@pytest.mark.asyncio
@pytest.mark.parametrize("message", SPELLINGS)
async def test_a_hashed_pr_with_its_url_in_the_brief_is_armed_with_a_monitor(
    tmp_path, quiet_log, message
):
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        loop = await svc.add(
            slot_key="chat-1-123", message=message, idle_secs=300, judge=BRIEF, gate=True
        )
        svc._cancel_timer(loop.id)
        target = loop.monitor.target if loop.monitor is not None else None
        assert target == SUBJECT, (
            f"{message!r} with {URL} in its brief was armed with monitor {target!r}: "
            "an ungated loop that re-injects every interval"
        )
        # The stored loop resolves the same subject on every tick, so the arm and the
        # tick cannot disagree about what is watched.
        stored = loop_subject(loop)
        assert stored is not None and stored.subject == SUBJECT
        # The brief named github.com, so the probe keeps that host rather than
        # whatever host the operator's gh configuration defaults to.
        assert stored.host_key == "github.com"
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_quiet_cycles_poll_the_pr_and_spend_no_turn(tmp_path, monkeypatch, quiet_log):
    polled: list[int] = []
    hosts: list[str | None] = []
    turns: list[str] = []
    monkeypatch.setattr(_an.irq, "poll", _open_poll(polled, hosts))

    async def on_fire(loop):
        turns.append(loop.id)
        return True

    svc = AutoNudgeService(base_dir=tmp_path, on_fire=on_fire)
    try:
        loop = await svc.add(
            slot_key="chat-1-123", message=SPELLINGS[0], idle_secs=300, judge=BRIEF, gate=True
        )
        svc._cancel_timer(loop.id)
        cycles = 3
        after_first = 0
        for cycle in range(cycles):
            await svc._timer(loop, delay=0)
            svc._cancel_timer(loop.id)
            if cycle == 0:
                # The first reading has nothing to compare against; the cycles after
                # it read the same OPEN pull request and must stay quiet.
                after_first = len(turns)
        assert polled == [13936] * cycles, f"not every cycle read #13936 (polls: {polled})"
        assert set(hosts) == {"github.com"}, f"the probe lost the brief's host: {hosts}"
        assert len(turns) == after_first, (
            f"{len(turns) - after_first} turns delivered in {cycles - 1} quiet cycles "
            "while the pull request read OPEN with checks still running"
        )
    finally:
        svc.stop()

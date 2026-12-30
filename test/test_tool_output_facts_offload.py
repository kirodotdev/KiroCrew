"""A large tool result's whole-output facts are computed off the event loop, unchanged.

``tool_output_facts`` moves the whole-output redaction of a tool result (and the
facts read from it: the shown and hook text, the crew-log digest and byte count,
``output_bytes`` and the credential fingerprints) into a worker thread. These
tests pin that every one of those facts is byte-identical to the inline
computation main ran on the loop, for generated outputs with secrets placed
before, at and across the 8,000- and 30,000-character cuts and the 256 KiB
reading bound; that frames keep their order; and that a precomputed result is
only ever used for the very text it was made from.
"""

from __future__ import annotations

import asyncio
import random
import string
import threading

import pytest

from kiro_crew import redaction_seams, session_directive
from kiro_crew.acp import tool_output_facts
from kiro_crew.acp._dispatch_parts.surfaced_text import _redact
from kiro_crew.acp._dispatch_parts.tool_result_events import (
    _build_tool_result_event,
    _measure_tool_output,
    _output_parts,
)
from kiro_crew.acp.client_tool_events import _result_output_parts
from kiro_crew.acp.tool_call_facts import _full_bytes
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.hook_output import SPEC_HOOK_OUTPUT_CHAR_CAP
from kiro_crew.security.credential_sources import tool_output_fingerprints

_CUTS = (session_directive.MAX_TOOL_RESULT_CHARS, SPEC_HOOK_OUTPUT_CHAR_CAP, 256 * 1024)


def _secret(rnd: random.Random) -> str:
    """One credential the redactor masks, in a random family and spelling."""
    alnum = string.ascii_letters + string.digits
    pick = rnd.randrange(6)
    if pick == 0:
        return "Authorization: Bearer " + "".join(rnd.choice(alnum) for _ in range(40))
    if pick == 1:
        key = "".join(rnd.choice(alnum + "/+") for _ in range(40))
        return f"aws_secret_access_key = {key}"
    if pick == 2:
        pw = "".join(rnd.choice(alnum) for _ in range(rnd.randint(12, 30)))
        return f"postgres://admin:{pw}@db.internal:5432/app"
    if pick == 3:
        body = "".join(rnd.choice(alnum + "+/") for _ in range(64 * rnd.randint(3, 12)))
        lines = "\n".join(body[i : i + 64] for i in range(0, len(body), 64))
        kind = "RSA " "PRIVATE KEY-----"
        return f"-----BEGIN {kind}\n{lines}\n-----END {kind}"
    if pick == 4:
        tok = "".join(rnd.choice(alnum) for _ in range(32))
        return f"https://api.example.net/v1/items?access_token={tok}&page=2"
    return "sk-ant-api03-" + "".join(rnd.choice(alnum + "-_") for _ in range(93))


def _text(rnd: random.Random, n: int, at: list[int]) -> str:
    """About *n* characters of log-like filler with a secret crossing each offset in *at*."""
    filler = []
    size = 0
    while size < n:
        line = (
            f"2026-12-28T16:{rnd.randrange(60):02d}:00Z INFO job={rnd.getrandbits(40):x} "
            f"took={rnd.random():.3f}s path=/srv/data/{rnd.getrandbits(32):08x}.json"
        )
        filler.append(line)
        size += len(line) + 1
    text = "\n".join(filler)[:n]
    for cut in sorted(at, reverse=True):
        secret = f"\n{_secret(rnd)}\n"
        start = max(0, min(len(text), cut - rnd.randrange(len(secret) + 1)))
        text = text[:start] + secret + text[start:]
    return text


def _update(text: str) -> dict:
    return {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "t1",
        "status": "completed",
        "content": [{"type": "content", "content": {"type": "text", "text": text}}],
    }


def _main_facts(joined: str) -> dict:
    """The facts as main computed them inline (``_build_tool_result_event`` before)."""
    redacted = _redact(joined)
    digest, digest_bytes = _measure_tool_output(redacted)
    return {
        "tool_output_head": redacted[: session_directive.MAX_TOOL_RESULT_CHARS],
        "hook_tool_output": (
            redacted[:SPEC_HOOK_OUTPUT_CHAR_CAP]
            if len(redacted) > session_directive.MAX_TOOL_RESULT_CHARS
            else ""
        ),
        "hook_tool_output_cut": len(redacted) > SPEC_HOOK_OUTPUT_CHAR_CAP,
        "digest": digest,
        "digest_bytes": digest_bytes,
        "output_bytes": _full_bytes(joined, redacted),
        "output_truncated": len(redacted) > session_directive.MAX_TOOL_RESULT_CHARS,
        "credentials": tool_output_fingerprints(joined) if redacted != joined else (),
    }


def _event_facts(ev) -> dict:
    return {
        "tool_output_head": ev.tool_output,
        "hook_tool_output": ev.hook_tool_output,
        "hook_tool_output_cut": ev.hook_tool_output_cut,
        "digest": ev.tool_output_digest,
        "digest_bytes": ev.tool_output_bytes,
        "output_bytes": ev.tool_facts.output_bytes,
        "output_truncated": ev.tool_facts.output_truncated,
        "credentials": ev.tool_output_credentials,
    }


async def _offloaded_event(update: dict):
    msg = JsonRpcMessage(method="session/update", params={"update": update})
    facts = await tool_output_facts.precompute_frame(msg, _output_parts)
    with tool_output_facts.offered(facts):
        return facts, _build_tool_result_event(update)


_CASES = [
    # (seed, length, offsets a secret crosses)
    *((seed, 40_000, [_CUTS[0], _CUTS[1]]) for seed in range(6)),
    *((seed, 120_000, [_CUTS[0] - 3, _CUTS[1] + 2, 90_000]) for seed in range(6, 9)),
    *((seed, 300_000, [_CUTS[0], _CUTS[1], _CUTS[2]]) for seed in range(9, 12)),
    (12, 270_000, []),
]


@pytest.mark.timeout(300)
@pytest.mark.parametrize(("seed", "n", "at"), _CASES)
def test_offloaded_facts_equal_main_inline_facts(monkeypatch, seed, n, at):
    """Every fact is byte-identical to main's inline pass, crew log on, on a loop."""
    monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    text = _text(random.Random(seed), n, at)

    async def run():
        expected = _main_facts("\n".join(_output_parts(_update(text))))
        facts, ev = await _offloaded_event(_update(text))
        return expected, facts, ev

    expected, facts, ev = asyncio.run(run())
    assert facts is not None, "a result this large is precomputed off the loop"
    assert _event_facts(ev) == expected
    assert not at or facts.redacted != facts.joined, "the generated secrets are masked"


@pytest.mark.timeout(120)
def test_client_builder_reads_the_same_precomputed_facts(monkeypatch):
    """The client parser's join matches its builder, so its large result is offloaded too."""
    monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    text = _text(random.Random(99), 50_000, [_CUTS[0]])
    update = _update(text)
    msg = JsonRpcMessage(method="session/update", params={"update": update})

    async def run():
        facts = await tool_output_facts.precompute_frame(msg, _result_output_parts)
        return facts, tool_output_facts.compute("\n".join(_result_output_parts(update)))

    facts, inline = asyncio.run(run())
    assert facts == inline


def test_small_result_and_other_frames_stay_inline():
    """Below the threshold, and for a frame that is not a result, nothing is offloaded."""

    async def run(update):
        msg = JsonRpcMessage(method="session/update", params={"update": update})
        return await tool_output_facts.precompute_frame(msg, _output_parts)

    assert asyncio.run(run(_update("x" * 100))) is None
    started = {**_update("x" * 40_000), "sessionUpdate": "tool_call", "status": "in_progress"}
    assert asyncio.run(run(started)) is None
    odd = {**_update("x" * 40_000), "sessionUpdate": "tool_call", "status": ["completed"]}
    assert asyncio.run(run(odd)) is None
    assert asyncio.run(run({"sessionUpdate": "agent_message_chunk"})) is None


def test_facts_made_for_another_text_are_never_used(monkeypatch):
    """A precomputed result is used only for the joined text it was made from."""
    other = tool_output_facts.compute("x" * 20_000)
    calls = []
    real = tool_output_facts.compute
    monkeypatch.setattr(
        tool_output_facts, "compute", lambda joined, update: calls.append(joined) or real(joined)
    )
    with tool_output_facts.offered(other):
        assert tool_output_facts.facts_for("x" * 20_000, {}) is other
        got = tool_output_facts.facts_for("y" * 20_000, {})
        # A flip of the owner's redaction setting since they were made voids them.
        monkeypatch.setattr(redaction_seams, "_generation", other.generation + 1)
        assert tool_output_facts.facts_for("x" * 20_000, {}) is not other
    assert got.joined == "y" * 20_000 and calls == ["y" * 20_000, "x" * 20_000]
    assert tool_output_facts.facts_for("x" * 20_000, {}) is not other  # offer ended


def test_an_engine_cut_output_reports_no_byte_count():
    """As ``with_output`` does, the facts of an output the engine cut carry no byte count."""
    cut = {**_update("x" * 20_000), "rawOutput": {"truncated": True}}
    assert tool_output_facts.compute("x" * 20_000, cut).output_bytes is None
    assert tool_output_facts.compute("x" * 20_000, _update("x")).output_bytes == 20_000


@pytest.mark.timeout(120)
def test_frames_keep_their_order_and_their_own_facts():
    """Two sessions reading large and small frames at once: each session's events come
    out in its frame order, each with the facts of its own frame, and the loop keeps
    running while the large ones are redacted."""
    rnd = random.Random(7)
    sessions = {
        name: [_text(rnd, size, []) + f"\n{name}-{i}" for i, size in enumerate(sizes)]
        for name, sizes in (("a", (60_000, 50, 90_000, 30)), ("b", (20, 80_000, 40, 70_000)))
    }
    ticks = 0

    async def reader(name):
        out = []
        for text in sessions[name]:
            facts, ev = await _offloaded_event(_update(text))
            assert facts is None or facts.joined == text
            out.append(ev.tool_output)
        return out

    async def run():
        loop = asyncio.get_running_loop()
        done = False

        def tick():
            # A callback that re-arms itself: it runs only while the loop is free.
            nonlocal ticks
            ticks += 1
            if not done:
                loop.call_soon(tick)

        loop.call_soon(tick)
        try:
            return await asyncio.gather(reader("a"), reader("b"))
        finally:
            done = True

    got_a, got_b = asyncio.run(run())
    for name, got in (("a", got_a), ("b", got_b)):
        want = [_redact(t)[: session_directive.MAX_TOOL_RESULT_CHARS] for t in sessions[name]]
        assert got == want
    assert ticks > 1, "the loop ran other work while the large results were redacted"


def test_worker_reads_as_if_on_the_loop(monkeypatch):
    """The worker runs the redactor on a loop of its own, so loop-only readings match."""
    from kiro_crew.atomic_write import on_event_loop

    seen = []
    real = tool_output_facts.compute

    def spy(joined, update=None):
        seen.append((on_event_loop(), threading.current_thread() is threading.main_thread()))
        return real(joined, update)

    monkeypatch.setattr(tool_output_facts, "compute", spy)
    asyncio.run(tool_output_facts.precompute("z" * 20_000, _update("z" * 20_000)))
    assert seen == [(True, False)]

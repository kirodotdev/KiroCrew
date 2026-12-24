"""How ``WorkflowService.author`` reads a reply that fails to parse at first sight.

A fenced script with a sentence before or after its fence is the fenced script,
so it validates on the first attempt. A complete script with one closing
bracket missing on an earlier line is a mistake to fix (INVALID), while a reply
cut off inside a bracket is still retried as cut off (CUT OFF ... SHORTER).
"""

from __future__ import annotations

import pytest

import kiro_crew.workflows.service as svc_mod
from kiro_crew.workflows import authoring_text
from kiro_crew.workflows.authoring_text import _ends_mid_construct, _strip_fence
from kiro_crew.workflows.service import WorkflowService
from kiro_crew.workflows.validate import MAX_SCRIPT_BYTES, validate

F = "`" * 3
SCRIPT = (
    'META = {"name": "demo", "description": "d"}\n'
    "async def workflow(ctx):\n"
    '    r = await ctx.agent("Summarise the open issues", label="summary")\n'
    "    return {'summary': r}\n"
)
# A prompt string that itself holds a fenced block, whose bare fence line stays in.
INNER = (
    'META = {"name": "demo", "description": "d"}\n'
    'PROMPT = """Answer in a block:\n' + F + "json\n{}\n" + F + '\n"""\n'
    "async def workflow(ctx):\n"
    "    return await ctx.agent(PROMPT)\n"
)
CRLF = SCRIPT.replace("\n", "\r\n")
USAGE = "\n\nRun it with:\n" + F + "\nworkflow_run(name='demo')\n" + F
PROSE_WRAPPED = {
    "lead-in": ("Here is the workflow:\n\n" + F + "python\n" + SCRIPT + F, SCRIPT),
    "closing-note": (F + "python\n" + SCRIPT + F + "\n\nThis asks one agent.", SCRIPT),
    "both": ("Here it is:\n" + F + "py\n" + SCRIPT + F + "\nSay if you want changes.", SCRIPT),
    "two-blocks": (F + "python\n" + SCRIPT + F + USAGE, SCRIPT),
    "inner-fence-note": (F + "python\n" + INNER + F + "\nThe prompt asks for JSON.", INNER),
}
GOOD = (
    'META = {"name": "digest", "description": "d", "phases": ["collect", "write"]}\n'
    "async def workflow(ctx):\n"
    '    ctx.phase("collect")\n'
    "    notes = await ctx.parallel([\n"
    '        ctx.agent(f"Summarise item {i}", label=f"item-{i}")\n'
    "        for i in range(3)\n"
    "    ])\n"
    '    ctx.phase("write")\n'
    '    report = await ctx.agent(f"Write a digest of {notes}", label="digest")\n'
    '    ctx.log("digest written")\n'
    '    return {"report": report, "notes": notes}\n'
)
# One closer missing on an earlier line; every other line is complete.
TYPOS = {
    "paren": GOOD.replace('label="digest")\n', 'label="digest"\n'),
    "phase-call": GOOD.replace('ctx.phase("collect")\n', 'ctx.phase("collect"\n'),
    "meta-brace": GOOD.replace('"write"]}\n', '"write"]\n'),
}
CUTS = {
    "inside-parallel": GOOD[: GOOD.index("        for i")],
    "inside-call-args": GOOD[: GOOD.index('label="digest")') + len("lab")],
    "inside-meta": GOOD[: GOOD.index('"write"')],
    "inside-return-dict": GOOD[: GOOD.index('"notes": notes}') + len('"notes":')],
    "part-written-last-line": GOOD[
        : GOOD.index('        ctx.agent(f"Summ') + len("        ctx.ag")
    ],
    "after-a-lead-in": "Here is the workflow:\n"
    + F
    + "python\n"
    + SCRIPT[: SCRIPT.index("label=")],
}
ERR = ["syntax error: x"]


class _Sessions:
    async def get_or_create(self, key, **kw):
        return object(), True, False

    def release(self, key, *, cleanup=False):
        pass

    async def destroy(self, key):
        pass


async def _author(monkeypatch, replies: list[str]) -> tuple[dict, list[str]]:
    prompts: list[str] = []

    async def generate(provider, message, **kwargs):
        prompts.append(message)
        return replies[min(len(prompts), len(replies)) - 1]

    monkeypatch.setattr(svc_mod, "stream_and_collect", generate)
    out = await WorkflowService(sessions=_Sessions(), persist=False).author("x")
    return out, prompts


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(PROSE_WRAPPED))
async def test_a_fenced_script_with_prose_is_authored_on_the_first_attempt(
    monkeypatch, shape
) -> None:
    reply, expected = PROSE_WRAPPED[shape]
    out, prompts = await _author(monkeypatch, [reply])
    assert out.get("errors") is None, out.get("errors")
    assert (out["ok"], len(prompts), out["source"]) == (True, 1, expected)


def test_with_two_blocks_the_first_one_that_parses_is_taken() -> None:
    # The usage call comes first and parses, so it is what validate reads: it
    # reports the missing workflow, a real error, not a syntax error on prose.
    reply = "Call it with:\n" + F + "\nworkflow_run(name='demo')\n" + F
    reply += "\nThe script:\n" + F + "python\n" + SCRIPT + F
    source = _strip_fence(reply)
    assert source == "workflow_run(name='demo')\n"
    assert not any(e.startswith("syntax error:") for e in validate(source).errors)


@pytest.mark.parametrize(
    "reply, expected",
    [
        (SCRIPT, SCRIPT),
        (F + "python\n" + SCRIPT + F, SCRIPT),
        (F + "\r\n" + CRLF + F + "\n   ", CRLF[:-2] + "\n"),
        (F + "python\n" + INNER + F, INNER),
        (INNER, INNER),
        (F + "python\n" + SCRIPT.replace("):", ")") + F, SCRIPT.replace("):", ")")),
    ],
    ids=["bare", "fenced", "crlf-fence", "fenced-inner", "bare-inner", "fenced-mistake"],
)
def test_an_unfenced_or_wholly_fenced_reply_is_peeled_as_before(reply, expected) -> None:
    assert _strip_fence(reply) == expected


@pytest.mark.parametrize("info", ["python title=demo.py", "python {.x}", "python:"])
@pytest.mark.parametrize("note", ["", "\nThis asks one agent."])
def test_an_opening_fence_it_does_not_read_keeps_the_plain_peel(info, note) -> None:
    # Its closing fence is no opening, so the reply reads as on main rather than
    # as the empty block or the note after that closing fence.
    reply = "Here is the workflow:\n" + F + info + "\n" + SCRIPT + F + note
    assert _strip_fence(reply) == authoring_text._peel_fence(reply) == reply + "\n"


def test_a_real_mistake_behind_prose_is_still_a_plain_syntax_error() -> None:
    broken = SCRIPT.replace("async def workflow(ctx):", "async def workflow(ctx)")
    source = _strip_fence("Here it is:\n" + F + "python\n" + broken + F + "\nDone.")
    assert source == broken
    errors = validate(source).errors
    assert "line 2" in errors[0] and not _ends_mid_construct(source, errors)


def test_the_fence_search_skips_what_validate_refuses_by_size() -> None:
    assert authoring_text._MAX_PARSED_BYTES == MAX_SCRIPT_BYTES
    # Fewer characters than the limit, more UTF-8 bytes: read as on main.
    note = "\u5b57" * (MAX_SCRIPT_BYTES // 3 + 1)
    reply = "Here:\n" + F + "python\n" + SCRIPT + F + "\n" + note
    assert len(reply) < MAX_SCRIPT_BYTES < len(reply.encode("utf-8"))
    assert _strip_fence(reply) == authoring_text._peel_fence(reply)
    surrogate = "Here:\n" + F + "python\n" + SCRIPT + F + "\n\ud800"
    assert _strip_fence(surrogate) == authoring_text._peel_fence(surrogate)


def test_a_lead_in_script_with_an_inner_fence_and_no_closing_fence_is_whole() -> None:
    assert _strip_fence("Here is the workflow:\n" + F + "python\n" + INNER) == INNER


def test_a_reply_of_many_bare_fence_lines_costs_a_bounded_number_of_parses(monkeypatch) -> None:
    calls: list[int] = []
    real = authoring_text._parses

    def counting(source: str) -> bool:
        calls.append(len(source))
        return real(source)

    monkeypatch.setattr(authoring_text, "_parses", counting)
    reply = "Here:\n" + F + "python\nX = '''\n" + (F + "\n") * 5000
    assert _strip_fence(reply).startswith("X = '''")
    # The plain peel, each tried closing fence, and the reply's end.
    assert len(calls) == 1 + authoring_text._MAX_FENCE_TRIES + 1


@pytest.mark.parametrize("name", sorted(TYPOS))
def test_a_bracket_left_open_mid_script_is_not_cut_off(name: str) -> None:
    assert not _ends_mid_construct(TYPOS[name], ERR), name


@pytest.mark.parametrize("name", sorted(CUTS))
def test_a_reply_cut_inside_a_bracket_is_still_cut_off(name: str) -> None:
    source = _strip_fence(CUTS[name])
    assert _ends_mid_construct(source, validate(source).errors), name


def test_kinds_the_bracket_check_leaves_alone_read_as_before() -> None:
    last_line = GOOD.replace('"notes": notes}\n', '"notes": notes})\n')
    open_string = GOOD.replace('f"Write a digest', '"""Write a digest')
    unmatched_mid = GOOD.replace('label="digest")\n', 'label="digest"))\n')
    assert _ends_mid_construct(last_line, ERR)
    assert _ends_mid_construct(open_string, ERR)
    assert not _ends_mid_construct(unmatched_mid, ERR)
    # A closer missing on the line before the last still reads as cut off: dropping
    # a part-written last line is how a cut inside a call is told apart.
    next_to_last = GOOD.replace('ctx.log("digest written")\n', 'ctx.log("digest written"\n')
    assert _ends_mid_construct(next_to_last, ERR)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(TYPOS))
async def test_a_missing_bracket_is_retried_as_invalid_not_cut_off(monkeypatch, name) -> None:
    out, prompts = await _author(monkeypatch, [TYPOS[name], GOOD])
    assert (out["ok"], len(prompts)) == (True, 2)
    retry = prompts[1]
    assert "Your previous script was INVALID:" in retry and "was never closed" in retry
    assert "CUT OFF" not in retry


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["inside-parallel", "after-a-lead-in"])
async def test_a_cut_off_reply_is_still_retried_as_cut_off(monkeypatch, name) -> None:
    out, prompts = await _author(monkeypatch, [CUTS[name], GOOD])
    assert (out["ok"], len(prompts)) == (True, 2)
    assert "CUT OFF" in prompts[1] and "INVALID" not in prompts[1]

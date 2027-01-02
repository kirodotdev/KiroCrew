"""The steps of a turn's start that read no file are taken on the event loop.

Off, as on main, each is handed to a worker thread. Each case here gives both sides the
same input and holds that the answer is the same one, and that on, the step neither
leaves the loop nor asks the loop for a file.
"""

from __future__ import annotations

import asyncio
import builtins
import dataclasses
import io
import os
import random
import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from test_acp_sent_image_ledger import _answered, _handle, _png, _turn
from test_auto_reply_language import _turn as _spoken
from test_kas_mcp_sign_in import _status
from test_kas_mcp_sign_in import _turn_handle as _sign_in_handle

from kiro_crew import chat_names, reply_language
from kiro_crew.acp import client_timeouts
from kiro_crew.acp.prompt_blocks import build_prompt_blocks
from kiro_crew.config import KiroCrewConfig, live
from kiro_crew.config.loader import config_path
from kiro_crew.config.paths import data_home
from kiro_crew.constants import SUBAGENT_TIMEOUT_SECS
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_turn import recipient
from kiro_crew.metrics.provider import get_recorder
from kiro_crew.prompt_segments import SOURCE_INJECTED, SOURCE_USER, SegmentedPrompt
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN
from kiro_crew.turn_facts_fabric import names_no_file
from kiro_crew.turn_limit import TURN_LIMIT_SECS

#: The calls of ``os`` a file is found with.
_FILE_CALLS = ("stat", "lstat", "open", "scandir", "listdir", "readlink")


class _Seen:
    """What a step did besides its answer."""

    def __init__(self) -> None:
        self.handed_over: list[str] = []
        self.files_on_the_loop: list[tuple] = []


@pytest.fixture
def seen(monkeypatch):
    """Notes each hand-over to a worker thread, and each file call made by this one."""

    @contextmanager
    def watch():
        noted, loop_thread, hand_over = _Seen(), threading.get_ident(), asyncio.to_thread

        def file_call(name, real):
            def call(*args, **kwargs):
                if threading.get_ident() == loop_thread:
                    noted.files_on_the_loop.append((name, *map(str, args[:1])))
                return real(*args, **kwargs)

            return call

        async def to_thread(fn, /, *args, **kwargs):
            noted.handed_over.append(getattr(fn, "__name__", str(fn)))
            return await hand_over(fn, *args, **kwargs)

        with monkeypatch.context() as patch:
            for name in _FILE_CALLS:
                patch.setattr(os, name, file_call(name, getattr(os, name)))
            patch.setattr(io, "open", file_call("open", io.open))
            patch.setattr(builtins, "open", file_call("open", builtins.open))
            patch.setattr(asyncio, "to_thread", to_thread)
            yield noted

    return watch


def _took_no_trip(noted: _Seen, on: bool) -> None:
    """On, the step stayed on the loop and asked it for no file; off, a worker had it."""
    assert bool(noted.handed_over) is not on
    if on:
        assert noted.files_on_the_loop == []


def _adopt(**agent) -> KiroCrewConfig:
    """The gateway runs on a config with *agent* in it, as its watcher read it."""
    cfg = KiroCrewConfig.load()
    cfg = dataclasses.replace(cfg, agent=dataclasses.replace(cfg.agent, **agent))
    live.watch().prime(cfg)
    return cfg


# ── the name of the chat a message goes to ─────────────────────────────────────

_NAMES = [
    "chat-1",
    "chat-1735741200-a1b2c3",
    "chat-3f2504e0-4f89-11d3-9a0c-0305e82c3301",
    "A plan for Monday",
    "%63hat-7",
    SAMPLE_SLACK_BOT_TOKEN,
    f"chat-{SAMPLE_SLACK_BOT_TOKEN}",
    "password: hunter2hunter2",
]


@pytest.mark.parametrize("name", _NAMES)
@pytest.mark.asyncio
async def test_a_chats_name_is_judged_as_before(name, seen, fabric_off_and_on):
    held = chat_names.holds_credential(name)
    slot = object()
    state = SimpleNamespace(_slots={"open": slot})

    async def loading(_key):
        return False

    state.session_still_loading = loading
    with seen() as noted:
        got = await chat_names.usable(state, name, key="open")
    assert type(got) is (chat_names.OpenChatName if held else chat_names.ClearedName)
    assert got == name
    _took_no_trip(noted, fabric_off_and_on)


@pytest.mark.asyncio
async def test_a_very_long_name_is_judged_on_a_worker_thread(seen, runtime_fabric_on):
    name = "a-" * 100
    with seen() as noted:
        assert await chat_names.usable(None, name) == name
    assert noted.handed_over == ["holds_credential"]


# ── the language the reply is in ───────────────────────────────────────────────

_SPOKEN = [
    ("please read the plan", ""),
    ("帮我看看这个构建", ""),
    ("ok", ""),
    ("please read the plan", "zh"),
    ("please read the plan", reply_language.FOLLOW_USER),
    ("x" * 9_000, ""),
]


@pytest.mark.parametrize("preferred", ["", "de"])
@pytest.mark.parametrize("text,stored", _SPOKEN, ids=lambda value: value[:12] or "none")
@pytest.mark.asyncio
async def test_the_reply_language_is_found_as_before(
    text, stored, preferred, seen, fabric_off_and_on
):
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(
        '{"dashboard": {"preferred_language": "%s"}}' % preferred, encoding="utf-8"
    )
    cfg = KiroCrewConfig.load()
    live.watch().prime(cfg)
    kept, injected = reply_language.turn_language(stored, text, cfg)
    if injected == reply_language.FOLLOW_USER:
        if reply_language.detect(text) == reply_language.FOLLOW_USER:
            injected = reply_language.OWN_REQUEST
    turn = _spoken(text, stored=stored)
    with seen() as noted:
        assert await chat_runner._turn_reply_language(turn, False) == injected
    assert turn.slot.reply_language == kept
    _took_no_trip(noted, fabric_off_and_on)


@pytest.mark.asyncio
async def test_a_gateway_with_no_config_yet_reads_it_for_the_reply_language(
    seen, runtime_fabric_on
):
    assert live.snapshot() is None
    with seen() as noted:
        assert await chat_runner._turn_reply_language(_spoken("帮我看看这个构建"), False) == "zh"
    assert noted.handed_over == ["memoized"]


# ── what a linked channel is shown ─────────────────────────────────────────────

_SHOWN = [
    ("please read the plan", ()),
    ("![shot](/home/me/a.png) what is this", ()),
    ("read [attached_file 1] /home/me/a.txt and say", ("/home/me/a.txt",)),
    ("`![x](/a.png)` stays", ()),
    ("", ()),
]


@pytest.mark.parametrize("text,files", _SHOWN)
@pytest.mark.asyncio
async def test_a_mirrored_message_names_its_files_as_before(text, files, seen, fabric_off_and_on):
    turn = SimpleNamespace(_attachment_meta={"files": list(files)})
    want = recipient._name_local_attachments(text, files)
    with seen() as noted:
        assert await chat_runner._mirror_echo_text(turn, text) == want
    _took_no_trip(noted, fabric_off_and_on)


@pytest.mark.asyncio
async def test_a_very_long_mirrored_message_is_read_on_a_worker_thread(seen, runtime_fabric_on):
    with seen() as noted:
        await chat_runner._mirror_echo_text(SimpleNamespace(), "![a](/x) " * 2_000)
    assert noted.handed_over == ["_name_local_attachments"]


# ── how long the prompt may take ───────────────────────────────────────────────


@pytest.mark.parametrize("limit", [None, 600.0, 43_200.0])
@pytest.mark.parametrize("subagent", [0, 60, 90_000])
@pytest.mark.parametrize("ceiling", [1_800, 14_400, 86_400])
@pytest.mark.asyncio
async def test_the_prompts_time_limit_is_the_one_of_the_config_in_force(
    ceiling, subagent, limit, seen, monkeypatch, fabric_off_and_on
):
    cfg = _adopt(chat_turn_timeout_secs=ceiling, subagent_timeout_secs=subagent)
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda _cls: cfg))
    previous = TURN_LIMIT_SECS.get()
    TURN_LIMIT_SECS.set(limit)
    try:
        with seen() as noted:
            got = await client_timeouts._effective_prompt_timeout_async(None)
    finally:
        TURN_LIMIT_SECS.set(previous)
    longest = max(ceiling, subagent or SUBAGENT_TIMEOUT_SECS, limit or 0)
    assert got == client_timeouts.prompt_timeout_for_ceiling(float(longest))
    _took_no_trip(noted, fabric_off_and_on)


@pytest.mark.parametrize("ceiling,raised", [(20_000, 30_000)])
@pytest.mark.asyncio
async def test_a_changed_time_limit_holds_for_the_next_prompt(ceiling, raised, runtime_fabric_on):
    _adopt(chat_turn_timeout_secs=ceiling)
    first = await client_timeouts._effective_prompt_timeout_async(None)
    _adopt(chat_turn_timeout_secs=raised)
    later = await client_timeouts._effective_prompt_timeout_async(None)
    assert later == first + raised - ceiling


@pytest.mark.asyncio
async def test_a_gateway_with_no_config_yet_reads_it_for_the_time_limit(seen, runtime_fabric_on):
    assert live.snapshot() is None
    with seen() as noted:
        got = await client_timeouts._effective_prompt_timeout_async(None)
    assert got == client_timeouts.resolve_prompt_timeout()
    assert noted.handed_over == ["resolve_prompt_timeout"]


# ── the blocks the prompt is sent as ───────────────────────────────────────────


@pytest.fixture
def files(tmp_path):
    """A picture and a stored sheet, with the digest of a sheet turned on."""
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text('{"dashboard": {"attachment_sheet_digest": true}}', encoding="utf-8")
    uploads = data_home() / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    sheet = uploads / "numbers.csv"
    sheet.write_text("name,count\napples,3\n", encoding="utf-8")
    picture = _png(tmp_path, "shot.png")
    return SimpleNamespace(
        sheet=sheet,
        picture=picture,
        loud=_png(tmp_path, "LOUD.PNG"),
        encoded=str(picture).replace(".png", "%2Epng"),
    )


def _named(files) -> dict[str, str]:
    """Each way a prompt names a file the builder reads, and what it makes of it."""
    return {
        f"look at {files.picture}": "[image: shot.png]",
        f"look at {files.loud} now": "[image: LOUD.PNG]",
        f"![shot]({files.picture})": "[image: shot.png]",
        f"![shot](<{files.picture}>)": "[image: shot.png]",
        f"![shot](<{files.encoded}>)": "[image: shot.png]",
        f"sum up {files.sheet}": "apples",
    }


def test_a_prompt_that_names_a_file_is_never_taken_for_text(files):
    for text, made in _named(files).items():
        assert made in build_prompt_blocks(text)[0]["text"]  # the file is read for it
        assert not names_no_file(text), text


def test_a_prompt_taken_for_text_is_built_as_before(files):
    """Any prompt of these pieces: one that is taken for text has the same blocks."""
    pieces = [
        *_named(files),
        "please read the plan",
        "[image: me.png]",
        "[image not attached: later]",
        "```\n/tmp/a.txt\n```",
        "`code`",
        "see https://example.com/a and /etc/hosts",
        "![x](/tmp/notes.txt)",
        "a \x00 b",
        "![",
        "](",
        "\n\n    indented",
        "中文。",
    ]
    draw = random.Random(11)
    taken = 0
    for _ in range(400):
        parts = [
            (draw.choice((SOURCE_USER, SOURCE_INJECTED)), draw.choice(pieces) + " ")
            for _ in range(draw.randint(1, 4))
        ]
        prompt = SegmentedPrompt(parts)
        if names_no_file(prompt):
            taken += 1
            assert build_prompt_blocks(prompt, allow_image=False) == build_prompt_blocks(prompt)
    assert 50 < taken < 350


@pytest.mark.parametrize(
    "text", ["please read the plan", "a [image: me] of mine", "x" * 20_000], ids=["a", "b", "c"]
)
@pytest.mark.asyncio
async def test_a_prompt_of_text_is_sent_as_before(text, seen, fabric_off_and_on):
    get_recorder()  # a gateway builds it once, at its start, and it reads the config then
    handle, runtime = _handle([_answered()])
    with seen() as noted:
        await _turn(handle, text)
    assert runtime.prompts == [build_prompt_blocks(text)]
    assert ("build_prompt_blocks" in noted.handed_over) is not fabric_off_and_on
    if fabric_off_and_on:
        assert noted.files_on_the_loop == []


@pytest.mark.asyncio
async def test_a_prompt_that_names_a_picture_sends_it(tmp_path, seen, fabric_off_and_on):
    handle, runtime = _handle([_answered(), _answered()])
    text = f"look at {_png(tmp_path)}"
    with seen() as noted:
        await _turn(handle, text)
    assert [block["type"] for block in runtime.prompts[0]] == ["text", "image"]
    assert noted.handed_over.count("build_prompt_blocks") == 1


@pytest.mark.asyncio
async def test_a_server_that_connects_while_a_prompt_is_built_is_not_reset(
    tmp_path, monkeypatch, fabric_off_and_on
):
    """A prompt that names a file is built beside the loop, where more can happen meanwhile."""
    order: list[tuple[str, str]] = []
    handle, queue = _sign_in_handle([])
    handle._runtime.begin_mcp_sign_in = lambda _sid, name: not order.append(("begin", name))
    handle._mcp_sign_in_needed, handle._mcp_sign_in_wanted = {"remote"}, {"remote"}
    hand_over = asyncio.to_thread

    async def to_thread(fn, *args, **kwargs):
        made = await hand_over(fn, *args, **kwargs)
        if fn is build_prompt_blocks:
            order.append(("connected", "remote"))
            queue.put_nowait(_status({"name": "remote", "status": "connected"}))
        return made

    monkeypatch.setattr(asyncio, "to_thread", to_thread)
    await _turn(handle, f"look at {_png(tmp_path)}")
    assert order == [("begin", "remote"), ("connected", "remote")]
    assert handle._mcp_sign_in_needed == set()


@pytest.mark.asyncio
async def test_a_very_long_prompt_is_built_on_a_worker_thread(seen, runtime_fabric_on):
    handle, runtime = _handle([_answered()])
    with seen() as noted:
        await _turn(handle, "a word. " * 40_000)
    assert noted.handed_over.count("build_prompt_blocks") == 1

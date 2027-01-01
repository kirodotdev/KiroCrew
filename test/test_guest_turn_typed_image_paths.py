"""A tool-less guest turn reads a file only from a line the channel staged (GH 59698).

``deny_all_tools`` is the posture for a sender a channel does not trust as its
operator. The prompt builder turns a readable image path in the user's text into
an image block, and a channel writes a real attachment into that same text as a
path line. So the driver hands the provider the sender's own words as text only,
and keeps as the user's the lines that are a path the channel's own ingest staged
for this message.

Every provider here is a stand-in; the driver, ``prompt_segments``,
``append_attachment_context`` and ``build_prompt_blocks`` are the shipped ones.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest
from channel_turn_fakes import (
    FakeSessions,
    RecordingCtxBuilder,
    RecordingRenderer,
    ScriptedProvider,
    answer,
)
from channel_turns_helpers import governance_fixture  # noqa: F401
from channel_turns_helpers import published_fixture  # noqa: F401
from channel_turns_helpers import spooled_fixture  # noqa: F401
from channel_turns_helpers import CONV
from PIL import Image

from kiro_crew import prompt_segments
from kiro_crew.acp.prompt_blocks import build_prompt_blocks
from kiro_crew.acp.types import EVENT_COMPLETE, AcpEvent
from kiro_crew.messaging import TurnDriver
from kiro_crew.messaging.attachments import IngestResult, append_attachment_context
from kiro_crew.messaging.dispatch import TOOLLESS_TURN_AGENT, ChannelTurn, drive_turn
from kiro_crew.prompt_segments import (
    SOURCE_INJECTED,
    SOURCE_USER,
    SegmentedPrompt,
    replace_in_injected,
    segments_of,
)

GUEST_KEY = f"weixin:{TOOLLESS_TURN_AGENT}:direct:peerB"


def _picture(path: Path, colour: tuple[int, int, int]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), colour).save(path)
    return str(path)


def _images(blocks: list[dict]) -> list[dict]:
    return [b for b in blocks if b["type"] == "image"]


class _BuilderProvider:
    """``stream`` with the keywords of ``AcpSessionProvider.stream``, feeding the shipped builder."""

    def __init__(self) -> None:
        self.sent: list[Any] = []
        self.kwargs: list[dict] = []
        self.blocks: list[list[dict]] = []

    async def stream(
        self, message, timeout=None, *, allow_image=True, sign_in_ask="", prompt_gate=None
    ):
        self.sent.append(message)
        self.kwargs.append({"allow_image": allow_image})
        self.blocks.append(build_prompt_blocks(message, allow_image=allow_image))
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id, *, always=False):
        pass

    async def reject_tool(self, request_id):
        pass


def _drive(message: str, **kw: Any) -> _BuilderProvider:
    provider = _BuilderProvider()
    asyncio.run(TurnDriver(provider, RecordingRenderer(), **kw).run(message))
    return provider


def _guest(message: str, staged: tuple[str, ...] = ()) -> _BuilderProvider:
    # Nothing staged is the driver's default. The two names this fix adds are read off
    # ``prompt_segments`` where they are used, so the file still collects without the fix.
    return _drive(message, deny_all_tools=True, **({"staged_paths": staged} if staged else {}))


@pytest.fixture
def host(tmp_path) -> str:
    """A picture of the host the sender was never sent: another chat's upload."""
    return _picture(tmp_path / "uploads" / f"{'0' * 32}_other-chat.png", (200, 10, 10))


@pytest.fixture
def staged(tmp_path) -> str:
    """A picture the channel's ingest saved for this message."""
    return _picture(tmp_path / "ingest" / "tmpab12cd34.png", (10, 10, 200))


class TestTheIssuesRepro:
    """GH 59698: red on main, where the typed path becomes an image block."""

    def test_a_typed_path_is_not_read_on_a_toolless_turn(self, host):
        text = f"what is in this picture? {host}"
        provider = _guest(text)
        [blocks] = provider.blocks
        assert _images(blocks) == []
        assert blocks[0]["text"] == text, "the sender's words go out as written"


class TestOnlyTheChannelsStagedLinesAreRead:
    def test_a_typed_line_naming_a_host_file_attaches_nothing(self, host):
        [blocks] = _guest(f"look\n{host}\n").blocks
        assert _images(blocks) == []

    @pytest.mark.parametrize(
        "shape",
        ["{p}", "![x]({p})", "![x](<{p}>)", "see {p}, then {p} again", "?src={p}", "{p}\r\n"],
    )
    def test_a_typed_path_in_any_shape_attaches_nothing_and_stays_as_typed(self, host, shape):
        text = shape.format(p=host)
        assert _images(build_prompt_blocks(text)), "the control: a turn with tools reads it"
        [blocks] = _guest(text).blocks
        assert blocks == [{"type": "text", "text": text}]

    def test_a_typed_sheet_in_the_uploads_folder_gets_no_digest(self, tmp_path, monkeypatch):
        from kiro_crew.acp import sheet_digest

        home = tmp_path / "home"
        sheet = home / "uploads" / "ab_data.csv"
        sheet.parent.mkdir(parents=True)
        sheet.write_text("id,name\n1,apple\n2,pear\n")
        monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: home)
        monkeypatch.setattr(sheet_digest, "digest_enabled", lambda: True)
        text = f"sum this {sheet}"
        assert "apple" in build_prompt_blocks(text)[0]["text"], "the control: tools turn"
        [blocks] = _guest(text).blocks
        assert blocks == [{"type": "text", "text": text}]

    def test_a_staged_list_holding_something_that_is_no_path_is_not_an_error(self, staged):
        text = append_attachment_context("hi", IngestResult(image_paths=[staged]))
        [blocks] = _guest(text, ({"type": 2}, staged)).blocks  # type: ignore[arg-type]
        assert len(_images(blocks)) == 1

    def test_a_typed_line_that_looks_staged_but_names_another_file_attaches_nothing(
        self, tmp_path, staged
    ):
        # Same folder, same name shape, on a line of its own, after a real staged line.
        lookalike = _picture(tmp_path / "ingest" / "tmpzz99yy88.png", (10, 200, 10))
        text = append_attachment_context(f"hi\n{lookalike}", IngestResult(image_paths=[staged]))
        [blocks] = _guest(text, (staged,)).blocks
        assert len(_images(blocks)) == 1
        assert f"[image: {Path(staged).name}]" in blocks[0]["text"]
        assert f"[image: {Path(lookalike).name}]" not in blocks[0]["text"]

    def test_a_typed_line_that_only_holds_a_staged_path_attaches_nothing_more(self, host, staged):
        # A whole line must BE the staged path: one that merely starts with it is typed text.
        text = append_attachment_context(f"hi\n{staged} {host}", IngestResult(image_paths=[staged]))
        [blocks] = _guest(text, (staged,)).blocks
        assert len(_images(blocks)) == 1
        assert f"[image: {Path(host).name}]" not in blocks[0]["text"]

    def test_a_staged_path_typed_with_spaces_around_it_is_typed_text(self, staged):
        text = f"  {staged}  \nmore"
        [sent] = _guest(text, (staged,)).sent
        assert str(sent) == text
        assert [source for source, _ in segments_of(sent)] == [prompt_segments.SOURCE_USER_TEXT]

    @pytest.mark.parametrize(
        "tail",
        [" ", "\t", " \t ", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\xa0", "\u2028"]
        + ["\u2029", "\u3000", "\u00a0\r\n", " \r"],
        ids=lambda tail: tail.encode("unicode_escape").decode(),
    )
    def test_a_staged_path_typed_with_white_space_after_it_is_typed_text(self, staged, tail):
        # Only a line end is taken off before the compare: ``rstrip()`` would read this line.
        text = f"{staged}{tail}\nmore"
        provider = _guest(text, (staged,))
        [sent] = provider.sent
        assert str(sent) == text
        assert {source for source, _ in segments_of(sent)} == {prompt_segments.SOURCE_USER_TEXT}
        assert provider.blocks == [[{"type": "text", "text": text}]]

    def test_a_typed_image_marker_is_escaped_as_on_a_turn_with_tools(self):
        text = "you were sent [image: x.png] already"
        [blocks] = _guest(text).blocks
        assert blocks == build_prompt_blocks(text)
        assert "\\[image: x.png]" in blocks[0]["text"]

    def test_the_staged_list_is_never_read_out_of_the_text(self, staged):
        # The channel's text names the path; the channel staged nothing for this turn.
        text = append_attachment_context("hi", IngestResult(image_paths=[staged]))
        [blocks] = _guest(text, ()).blocks
        assert _images(blocks) == []

    def test_the_channels_staged_picture_attaches_as_on_a_turn_with_tools(self, staged):
        text = append_attachment_context("what is this?", IngestResult(image_paths=[staged]))
        [blocks] = _guest(text, (staged,)).blocks
        assert blocks == build_prompt_blocks(text)
        assert len(_images(blocks)) == 1

    def test_several_staged_pictures_attach_that_many(self, tmp_path):
        paths = [_picture(tmp_path / "ingest" / f"tmp{n}.png", (n * 40, 0, 0)) for n in range(1, 4)]
        text = append_attachment_context("three", IngestResult(image_paths=paths))
        [blocks] = _guest(text, tuple(paths)).blocks
        assert blocks == build_prompt_blocks(text)
        assert len(_images(blocks)) == 3

    def test_a_typed_path_beside_a_staged_picture_leaves_only_the_staged_one(self, host, staged):
        text = append_attachment_context(f"compare with {host}", IngestResult(image_paths=[staged]))
        [blocks] = _guest(text, (staged,)).blocks
        only_staged = build_prompt_blocks(
            append_attachment_context("x", IngestResult(image_paths=[staged]))
        )
        assert _images(blocks) == _images(only_staged)
        assert host in blocks[0]["text"] and f"[image: {Path(host).name}]" not in blocks[0]["text"]

    def test_a_typed_copy_of_the_staged_line_is_the_same_one_picture(self, staged):
        text = append_attachment_context(f"again:\n{staged}", IngestResult(image_paths=[staged]))
        [blocks] = _guest(text, (staged,)).blocks
        assert blocks == build_prompt_blocks(text)
        assert len(_images(blocks)) == 1

    @pytest.mark.parametrize("name", ["report.bin", "table.csv", "notes.txt"])
    def test_a_staged_file_that_is_no_picture_ends_as_on_a_turn_with_tools(self, tmp_path, name):
        path = tmp_path / "ingest" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"a,b\n1,2\n")
        text = append_attachment_context("read this", IngestResult(file_paths=[str(path)]))
        [blocks] = _guest(text, (str(path),)).blocks
        assert blocks == build_prompt_blocks(text)
        assert _images(blocks) == []

    def test_a_staged_path_with_a_space_ends_as_on_a_turn_with_tools(self, tmp_path):
        spaced = _picture(tmp_path / "in gest" / "tmp one.png", (1, 2, 3))
        text = append_attachment_context("see", IngestResult(image_paths=[spaced]))
        [blocks] = _guest(text, (spaced,)).blocks
        assert blocks == build_prompt_blocks(text)

    def test_the_text_and_the_injected_context_reach_the_provider_unchanged(self, host, staged):
        typed = append_attachment_context(f"see {host}", IngestResult(image_paths=[staged]))
        built = SegmentedPrompt([(SOURCE_INJECTED, f"memory: {host}\n"), (SOURCE_USER, typed)])
        [sent] = _guest(built, (staged,)).sent
        assert str(sent) == str(built)
        assert [(s, t) for s, t in segments_of(sent) if s != prompt_segments.SOURCE_USER_TEXT] == [
            (SOURCE_INJECTED, f"memory: {host}\n"),
            (SOURCE_USER, staged),
        ]

    def test_a_prompt_built_by_the_context_builder_keeps_its_staged_line(
        self, tmp_path, host, staged
    ):
        from test_injected_context_image_refs import _builder

        text = append_attachment_context(f"compare with {host}", IngestResult(image_paths=[staged]))
        built, _ = _builder(tmp_path).build_message(
            text, is_new_session=True, session_key=GUEST_KEY, minimal_context=True
        )
        [blocks] = _guest(built, (staged,)).blocks
        assert len(_images(blocks)) == 1
        assert f"[image: {Path(staged).name}]" in blocks[0]["text"]
        assert f"[image: {Path(host).name}]" not in blocks[0]["text"]


class TestTheSendersWordsAreNotInjectedContext:
    """``prompt_segments.SOURCE_USER_TEXT`` is its own source: a rewrite of injected text never reaches it."""

    def test_an_injected_rewrite_leaves_the_senders_words_alone(self):
        envelope = "[ENVELOPE v1]"
        marked = prompt_segments.text_only_except(
            SegmentedPrompt([(SOURCE_USER, f"typed {envelope}\n"), (SOURCE_INJECTED, envelope)]),
            (),
        )
        rewritten = replace_in_injected(marked, envelope, "[short]")
        assert str(rewritten) == f"typed {envelope}\n[short]"

    def test_a_message_with_no_user_text_comes_back_as_the_same_object(self):
        injected = SegmentedPrompt([(SOURCE_INJECTED, "a wake the gateway wrote /tmp/x.png")])
        assert prompt_segments.text_only_except(injected, ("/tmp/x.png",)) is injected
        assert prompt_segments.text_only_except("", ()) == ""

    def test_a_turn_whose_sender_may_name_files_comes_back_as_the_same_object(self, host):
        for message in (f"see {host}", SegmentedPrompt([(SOURCE_USER, f"see {host}")])):
            assert prompt_segments.text_only_except(message, None) is message

    def test_a_plain_string_is_one_user_segment(self, staged):
        marked = prompt_segments.text_only_except(f"hi\n{staged}\r\nbye", (staged,))
        assert str(marked) == f"hi\n{staged}\r\nbye"
        assert list(segments_of(marked)) == [
            (prompt_segments.SOURCE_USER_TEXT, "hi\n"),
            (SOURCE_USER, staged),
            (prompt_segments.SOURCE_USER_TEXT, "\r\nbye"),
        ]


class TestTheSlicesDoNotGrowWithTheTypedLines:
    """``SegmentedPrompt`` joins two neighbours of one source by copying the text so far."""

    @pytest.mark.parametrize("staged_lines", [0, 1, 3])
    def test_the_slices_handed_over_are_two_a_staged_line_and_one_more(
        self, monkeypatch, staged, staged_lines
    ):
        handed: list[int] = []

        class Counting(SegmentedPrompt):
            def __new__(cls, segments):
                segments = list(segments)
                handed.append(len(segments))
                return SegmentedPrompt.__new__(cls, segments)

        monkeypatch.setattr(prompt_segments, "SegmentedPrompt", Counting)
        rows = "".join(f"row {i}\n" for i in range(2000))
        text = rows + f"{staged}\n{rows}" * staged_lines
        message = Counting(
            [(SOURCE_INJECTED, "[ctx]\n"), (SOURCE_USER, text), (SOURCE_INJECTED, "\n")]
        )
        del handed[:]
        out = prompt_segments.text_only_except(message, (staged,))
        assert str(out) == str(message)
        assert handed == [
            2 + 2 * staged_lines + 1
        ], "the two injected ones, two a staged line, one more"

    @pytest.mark.parametrize(
        ("text", "want"),
        [
            (
                "a\r\n{s}\r\nb\r\n",
                [("user_text", "a\r\n"), ("user", "{s}"), ("user_text", "\r\nb\r\n")],
            ),
            ("a\n{s}", [("user_text", "a\n"), ("user", "{s}")]),
            ("{s}\n", [("user", "{s}"), ("user_text", "\n")]),
            (
                "{s}\n{s}\n",
                [("user", "{s}"), ("user_text", "\n"), ("user", "{s}"), ("user_text", "\n")],
            ),
            ("{s}\r{s}", [("user", "{s}"), ("user_text", "\r"), ("user", "{s}")]),
            ("a\n\n{s}\n\nb", [("user_text", "a\n\n"), ("user", "{s}"), ("user_text", "\n\nb")]),
            ("a\nb\n", [("user_text", "a\nb\n")]),
            (
                "x" * 200_000 + "\n{s}\n",
                [("user_text", "x" * 200_000 + "\n"), ("user", "{s}"), ("user_text", "\n")],
            ),
        ],
        ids=[
            "crlf",
            "no-line-end-last",
            "only-staged",
            "two-staged-in-a-row",
            "cr-between",
            "blank-lines",
            "none-staged-in-text",
            "one-long-row",
        ],
    )
    def test_each_run_of_typed_lines_is_one_slice_between_the_staged_ones(self, staged, text, want):
        out = prompt_segments.text_only_except(text.replace("{s}", staged), (staged,))
        assert [tuple(s) for s in segments_of(out)] == [
            (src, t.replace("{s}", staged)) for src, t in want
        ]

    def test_each_user_segment_is_cut_on_its_own(self, staged):
        message = SegmentedPrompt(
            [
                (SOURCE_USER, f"a\n{staged}\nb\n"),
                (SOURCE_INJECTED, "[ctx]\n"),
                (SOURCE_USER, "c\nd\n"),
            ]
        )
        out = prompt_segments.text_only_except(message, (staged,))
        assert [tuple(s) for s in segments_of(out)] == [
            ("user_text", "a\n"),
            ("user", staged),
            ("user_text", "\nb\n"),
            ("injected", "[ctx]\n"),
            ("user_text", "c\nd\n"),
        ]

    def test_nothing_staged_is_one_slice_of_typed_text(self):
        out = prompt_segments.text_only_except("a\r\nb\nc", ())
        assert [tuple(s) for s in segments_of(out)] == [("user_text", "a\r\nb\nc")]

    def test_an_empty_text_comes_back_as_the_same_object(self, staged):
        empty = ""
        assert prompt_segments.text_only_except(empty, (staged,)) is empty


class TestATurnWithToolsIsAsBefore:
    @pytest.mark.parametrize("segmented", [False, True], ids=["plain", "segmented"])
    def test_the_provider_gets_the_very_object_and_the_typed_picture(self, host, segmented):
        text = f"what is in this picture? {host}"
        message = SegmentedPrompt([(SOURCE_USER, text)]) if segmented else text
        provider = _drive(message, staged_paths=("/nowhere/x.png",))
        assert provider.sent[0] is message
        assert provider.kwargs == [{"allow_image": True}]
        assert len(_images(provider.blocks[0])) == 1


class TestAProviderWithoutKeywords:
    def test_a_stream_that_takes_only_the_message_is_called_as_before(self, staged):
        provider = ScriptedProvider(answer())
        text = append_attachment_context("hi", IngestResult(image_paths=[staged]))
        driver = TurnDriver(
            provider, RecordingRenderer(), deny_all_tools=True, staged_paths=[staged]
        )
        asyncio.run(driver.run(text))
        [sent] = provider.prompts
        assert sent == text and len(_images(build_prompt_blocks(sent))) == 1


class TestASecondSendInTheSameTurn:
    def test_a_message_sent_again_after_a_refused_model_is_marked_again(self, host, staged):
        from test_channel_model_refusal_retry import _Model

        model = _Model()
        text = append_attachment_context(f"compare with {host}", IngestResult(image_paths=[staged]))
        driver = TurnDriver(model, RecordingRenderer(), deny_all_tools=True, staged_paths=(staged,))
        asyncio.run(driver.run(text))
        assert len(model.prompts) == 2 and model.swaps == ["auto"]
        for sent in model.prompts:
            assert str(sent) == text
            assert len(_images(build_prompt_blocks(sent))) == 1


@pytest.mark.asyncio
class TestThroughTheSessionProvider:
    """``TurnDriver.run`` to the blocks on the wire: provider, handle and builder are real."""

    @pytest.fixture(params=["AcpSessionProvider", "AcpProvider"])
    def outer(self, request) -> bool:
        """Drive the session provider itself, or the ``AcpProvider`` a channel holds around it."""
        return request.param == "AcpProvider"

    async def _sent(self, message: str, outer: bool, **kw: Any) -> list[dict]:
        from unittest.mock import patch

        from test_kas_between_turn_state_keeps_sent_pictures import _SID, _KasRuntime

        from kiro_crew.acp.session_handle import AcpSessionHandle
        from kiro_crew.acp.session_provider import AcpSessionProvider
        from kiro_crew.acp_backends import ACP_BACKEND_KAS
        from kiro_crew.providers.acp import AcpProvider

        class _Runtime(_KasRuntime):
            """The backend process stand-in: answers a prompt, keeps the blocks it was sent."""

            process_instance = "p1"

        queue: asyncio.Queue = asyncio.Queue()
        runtime = _Runtime(queue, [])
        provider: Any = AcpSessionProvider(AcpSessionHandle(_SID, queue, runtime), runtime)
        if outer:
            with patch("kiro_crew.providers.acp.AcpClient"):
                held = AcpProvider(acp_backend=ACP_BACKEND_KAS)
            held._client = provider  # type: ignore[assignment]
            provider = held
        await TurnDriver(provider, RecordingRenderer(), **kw).run(message)
        [blocks] = runtime.prompts
        return blocks

    async def test_a_guests_typed_path_puts_no_picture_on_the_wire(self, host, staged, outer):
        text = append_attachment_context(f"compare with {host}", IngestResult(image_paths=[staged]))
        blocks = await self._sent(text, outer, deny_all_tools=True, staged_paths=(staged,))
        assert len(_images(blocks)) == 1
        assert f"[image: {Path(staged).name}]" in blocks[0]["text"]
        assert f"[image: {Path(host).name}]" not in blocks[0]["text"]

    async def test_a_guest_with_nothing_staged_puts_no_picture_on_the_wire(self, host, outer):
        blocks = await self._sent(f"what is this? {host}", outer, deny_all_tools=True)
        assert _images(blocks) == []

    async def test_a_turn_with_tools_puts_the_typed_picture_on_the_wire(self, host, outer):
        blocks = await self._sent(f"what is this? {host}", outer)
        assert len(_images(blocks)) == 1


class TestDriveTurnHandsTheStagedListToTheDriver:
    @pytest.fixture(autouse=True)
    def _guest_spec_reads_tool_less(self, _floor_monkeypatch, tmp_path) -> None:
        import kiro_crew.messaging.dispatch as dispatch

        _floor_monkeypatch.setattr(dispatch, "_toolless_spec_before_spawn", lambda _key: True)
        _floor_monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "ws"))

    def _run(self, text: str, **kw: Any) -> tuple[ScriptedProvider, list[tuple]]:
        provider = ScriptedProvider(answer())
        persisted: list[tuple] = []
        turn = ChannelTurn(
            channel_type="weixin",
            conversation_id=CONV,
            agent="agentA",
            user_text=text,
            renderer=RecordingRenderer(),
            approval_mode="interactive",
            owner="",
            persist=lambda u, r, n: persisted.append((u, r, n)),
            **kw,
        )
        asyncio.run(
            drive_turn(turn, sessions=FakeSessions(provider), ctx_builder=RecordingCtxBuilder())
        )
        return provider, persisted

    def test_the_turns_of_this_class_run_in_the_tests_own_workspace(self, tmp_path):
        assert os.environ["KIROCREW_WORKSPACE"] == str(tmp_path / "ws")

    def test_a_guest_turn_keeps_its_staged_picture_and_drops_the_typed_one(self, host, staged):
        text = append_attachment_context(f"compare with {host}", IngestResult(image_paths=[staged]))
        provider, persisted = self._run(
            text, session_key=GUEST_KEY, deny_all_tools=True, staged_paths=(staged,)
        )
        [sent] = provider.prompts
        blocks = build_prompt_blocks(sent)
        assert len(_images(blocks)) == 1 and f"[image: {Path(staged).name}]" in blocks[0]["text"]
        assert str(sent) == text
        assert [u for u, _r, _n in persisted] == [text], "the transcript keeps the sender's text"

    def test_an_operator_turn_is_handed_the_text_as_before(self, host, staged):
        text = append_attachment_context(f"compare with {host}", IngestResult(image_paths=[staged]))
        provider, _ = self._run(text, session_key="weixin:agentA:direct:op", staged_paths=(staged,))
        [sent] = provider.prompts
        assert type(sent) is str and sent == text
        assert len(_images(build_prompt_blocks(sent))) == 2


class TestEachGuestChannelPassesItsOwnStagedList:
    """The list is the ingest result's ``temp_paths``, handed over beside the text."""

    def test_weixin(self, tmp_path, monkeypatch):
        from test_channel_open_guest_posture import _weixin
        from test_weixin_dispatch import _msg

        d, seen = _weixin(tmp_path, monkeypatch, dm_policy="open", allowed=["owner-1"])
        paths = ["/ingest/a.png", "/ingest/b.bin"]

        async def ingest(inbound, _user_id, text):
            inbound.attachments = []
            return f"{text}\n" + "\n".join(paths), list(paths), paths[:1]

        monkeypatch.setattr(d, "_ingest_or_refuse", ingest)

        async def no_cleanup(*_a, **_k):
            return None

        monkeypatch.setattr(asyncio, "to_thread", no_cleanup)
        msg = _msg("see this", user="stranger-1")
        msg.attachments = [{"type": 2, "image_item": {"media": {"encrypt_query_param": "p1"}}}]
        asyncio.run(d.handle_message(msg))
        [turn] = seen
        assert turn.deny_all_tools is True and turn.staged_paths == tuple(paths)

    @pytest.mark.asyncio
    async def test_wecom(self, monkeypatch):
        from test_channel_open_guest_posture import _wecom
        from test_wecom_dispatch import _inbound

        d, seen = _wecom(monkeypatch, allow_all=True, allowed=["alice"])
        paths = ["/ingest/a.png", "/ingest/b.bin"]

        async def ingest(_inbound_msg, text, _userid):
            return f"{text}\n" + "\n".join(paths), list(paths), paths[:1]

        monkeypatch.setattr(d, "_ingest_media", ingest)

        async def no_cleanup(*_a, **_k):
            return None

        monkeypatch.setattr(asyncio, "to_thread", no_cleanup)
        await d.handle_message(_inbound(userid="mallory"))
        [turn] = seen
        assert turn.deny_all_tools is True and turn.staged_paths == tuple(paths)

    def test_whatsapp(self, monkeypatch):
        from test_whatsapp_dispatch import _captured_turn, _make, _msg

        d, _client, _sessions, transport = _make()
        transport._is_operator = False
        paths = ["/ingest/a.jpg", "/ingest/b.bin"]
        inbound = _msg("look at this\n" + "\n".join(paths))
        # What whatsapp/transport.py leaves on the message after its ingest.
        inbound.attachments = list(paths)
        turn = _captured_turn(monkeypatch, d, inbound)
        assert turn.deny_all_tools is True and turn.staged_paths == tuple(paths)

"""A package's ``@prompt`` body never attaches a picture it names.

An ``@<name>`` mention expands before the turn into the named prompt's body. A
package's prompt body is context, not the person's words, so it goes out as
injected context and a readable picture path in it reaches the model as a path:
when the turn starts at once or from the queue, on the retry of a turn the backend
refused, when Resume sends that retry again, and through ``/prompts get``. The
words typed beside the mention are the person's on each of those paths, so a
picture they name attaches. A project's own ``.kiro/prompts`` and the owner's own
saved prompts are unchanged, so a picture their body names still attaches.

The tests drive the real ``_run_chat`` over real prompt files, with a client faked
at ``stream`` and a real ``ContextBuilder``, and run the real prompt builder over
the text the turn sent.
"""

from __future__ import annotations

import asyncio
import base64
import json
import pathlib
import struct
import zlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_runner_coverage_helpers import _async_iter
from chat_runner_coverage_helpers import _complete as _chat_complete
from chat_runner_coverage_helpers import _quiet_sel, _runner_state, _set_stream, _slot
from chat_test_helpers import _make_app
from prompts_helpers import _isolate_home  # noqa: F401
from prompts_helpers import aim_dir_fixture  # noqa: F401
from prompts_helpers import _aim_pkg, _user_prompt
from shared_crew_speaker_helpers import BOB, use_crew

from kiro_crew.acp.prompt_blocks import build_prompt_blocks

# The runner loads before any test patches one of its seams: its owners bind those
# seams by name when they load, and a load inside a patch would keep the stand-in.
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_turn import queue_drain
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# Smallest valid 1x1 PNG.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
#: The queue entry's meta key for text that goes out as context, spelled out.
_MARK = "textInjected"


def _png(rgb: bytes) -> bytes:
    """A valid 1x1 PNG of the colour *rgb*."""

    def _chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(b"\x00" + rgb))
        + _chunk(b"IEND", b"")
    )


def _picture(tmp_path: pathlib.Path, name: str = "shot.png", data: bytes = _PNG) -> pathlib.Path:
    path = tmp_path / "shots" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _typed_picture(tmp_path: pathlib.Path) -> pathlib.Path:
    """A second readable picture, with other bytes than the body's."""
    return _picture(tmp_path, "typed.png", _png(b"\xff\x00\x00"))


def _typed_words(typed: pathlib.Path) -> str:
    return f"then compare it with {typed.as_posix()}"


def _typed_attaches(prompt: str, shot: pathlib.Path) -> None:
    """The typed words' picture attaches; the body's stays a path."""
    blocks = build_prompt_blocks(prompt)
    assert [b["type"] for b in blocks] == ["text", "image"]
    assert shot.as_posix() in blocks[0]["text"]
    assert "[image: typed.png]" in blocks[0]["text"]


def _body(shot: pathlib.Path) -> str:
    return f"# Shots\n\nDescribe the picture at {shot.as_posix()} in one line.\n"


def _save_prompt(
    source: str, tmp_path: pathlib.Path, aim_dir: pathlib.Path, slot: Any, body: str
) -> str:
    """Save a prompt named ``shots`` where *source* keeps it; return its mention."""
    if source == "package":
        _aim_pkg(aim_dir, "Shots-1.0", "1", {"shots": body})
        return "@agent-sop:shots"
    if source == "project":
        project = tmp_path / "project"
        prompts = project / ".kiro" / "prompts"
        prompts.mkdir(parents=True)
        (prompts / "shots.md").write_text(body, encoding="utf-8")
        slot.project = str(project)
        return "@shots"
    _user_prompt(tmp_path, "shots", body)
    return "@shots"


def _context_builder(tmp_path: pathlib.Path) -> Any:
    from kiro_crew.context import ContextBuilder
    from kiro_crew.learn import LessonStore
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path / "lessons"),
    )


def _chat(tmp_path: pathlib.Path) -> tuple[Any, Any, Any]:
    """A dashboard state, its faked client and an idle chat, ready for a real turn."""
    state, client = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    state.broadcast_ws = MagicMock()
    state.notify = MagicMock()
    state.push_slots_update = MagicMock()
    slot = _slot("chat-0")
    # An empty reply would otherwise be retried as a turn of its own.
    slot._empty_response_retries = 2
    _set_stream(client, [])
    return state, client, slot


def _sent(client: Any) -> list[str]:
    return [call.args[0] for call in client.stream.call_args_list]


def _sent_as_text(prompt: str, shot: pathlib.Path) -> None:
    """*prompt* goes out as one text block that still names *shot* as written."""
    blocks = build_prompt_blocks(prompt)
    assert [b["type"] for b in blocks] == ["text"]
    assert shot.as_posix() in blocks[0]["text"]


async def _drain(state: Any, slot: Any) -> None:
    assert await queue_drain._start_next_queued_turn(state, slot) is True
    await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)


async def _send(state: Any, slot: Any, message: str, *, busy: bool) -> None:
    """Run *message* as a turn, at once or from the queue it waited in."""
    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        if busy:
            slot.queue_append(message, directive_user_origin=True)
            await _drain(state, slot)
        else:
            await chat_runner._run_chat(state, slot, message)


def _restart_queued_turn(slot: Any) -> None:
    """Write and restore the queue as a gateway restart does."""
    from kiro_crew.dashboard.slot_queue_repository import (
        RESTORED_SEND_CHOSEN_KEY,
        sanitize_restored_queue,
    )

    on_disk = json.loads(json.dumps(slot.durable_queue_entries()))
    slot._queue[:] = sanitize_restored_queue(on_disk)
    [restored] = slot._queue
    restored[RESTORED_SEND_CHOSEN_KEY] = True


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("busy", [False, True], ids=["started", "queued"])
@pytest.mark.parametrize("source", ["package"])
@pytest.mark.asyncio
async def test_a_package_prompt_names_its_picture_as_a_path(tmp_path, aim_dir, source, busy):
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt(source, tmp_path, aim_dir, slot, _body(shot))

    await _send(state, slot, mention, busy=busy)

    [prompt] = _sent(client)
    assert "Execute the following instructions:" in prompt
    _sent_as_text(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_the_owners_own_prompt_still_attaches_the_picture_it_names(tmp_path, aim_dir):
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt("owner", tmp_path, aim_dir, slot, _body(shot))

    await _send(state, slot, mention, busy=False)

    [prompt] = _sent(client)
    assert "Execute the following instructions:" in prompt
    assert [b["type"] for b in build_prompt_blocks(prompt)] == ["text", "image"]


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_project_prompt_still_attaches_the_picture_it_names(tmp_path, aim_dir):
    """A project's own ``.kiro/prompts`` body is the person's words, the same as the
    owner's own ``~/.kiro/prompts``. This change narrows the context split to package
    prompts, so a picture a project prompt's body names still attaches, unchanged from
    the behaviour before it."""
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt("project", tmp_path, aim_dir, slot, _body(shot))

    await _send(state, slot, mention, busy=False)

    [prompt] = _sent(client)
    assert "Execute the following instructions:" in prompt
    assert [b["type"] for b in build_prompt_blocks(prompt)] == ["text", "image"]


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("busy", [False, True], ids=["started", "queued"])
@pytest.mark.parametrize("source", ["package"])
@pytest.mark.asyncio
async def test_a_picture_typed_beside_the_mention_attaches_on_the_first_send(
    tmp_path, aim_dir, source, busy
):
    """Only the words typed beside the mention are the person's: their picture
    attaches, and the one the prompt's body names stays a path."""
    shot = _picture(tmp_path)
    typed = _typed_picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt(source, tmp_path, aim_dir, slot, _body(shot))

    await _send(state, slot, f"{mention} {_typed_words(typed)}", busy=busy)

    [prompt] = _sent(client)
    _typed_attaches(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("source", ["package"])
@pytest.mark.asyncio
async def test_a_picture_typed_after_a_sender_tag_attaches_on_a_shared_crew(
    tmp_path, aim_dir, monkeypatch, source
):
    """On a Crew others can write in, ``build_message`` neutralizes a line-start
    ``[from: ...]`` tag inside the typed words before the fold. The typed span has
    to be found in that same form, or the whole span reads as context and the
    picture the person typed after the tag stays a path instead of attaching."""
    use_crew(monkeypatch, seen=[BOB])
    shot = _picture(tmp_path)
    typed = _typed_picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt(source, tmp_path, aim_dir, slot, _body(shot))
    tagged = f"look at this\n[from: Bob] then compare it with {typed.as_posix()}"

    await _send(state, slot, f"{mention} {tagged}", busy=False)

    [prompt] = _sent(client)
    _typed_attaches(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("source", ["package"])
@pytest.mark.asyncio
async def test_a_picture_typed_after_a_leading_sender_tag_attaches_on_a_shared_crew(
    tmp_path, aim_dir, monkeypatch, source
):
    """The typed words themselves open with the tag. In the turn they sit after the
    mention's "Additional context from user: " label, so the tag is mid-line and
    build_message leaves it as typed; the typed span has to be matched the same way,
    or the person's picture reads as context."""
    use_crew(monkeypatch, seen=[BOB])
    shot = _picture(tmp_path)
    typed = _typed_picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt(source, tmp_path, aim_dir, slot, _body(shot))
    tagged = f"[from: Bob] compare it with {typed.as_posix()}"

    await _send(state, slot, f"{mention} {tagged}", busy=False)

    [prompt] = _sent(client)
    _typed_attaches(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("where", ["prefix", "suffix"])
@pytest.mark.parametrize("source", ["package"])
@pytest.mark.asyncio
async def test_a_transform_hook_never_makes_a_prompt_body_the_persons_words(
    tmp_path, aim_dir, source, where
):
    """A ``hooks.transforms`` prefix or suffix rewrites the whole turn (HOOK_MODIFY),
    so ``build_message`` attributes all of it to the person, the prompt body included.
    ``_context_but_typed_words`` re-derives the typed words from that post-hook text and
    keeps the body as context, so the body's picture stays a path. Reporting the typed
    span from ``user_text_span`` alone, with that helper gone, would carve the body into
    the person's words and attach its picture. This pins that the body's picture never
    attaches under either wrap, and is red on that single-span refactor."""
    from kiro_crew.hook_runtime.hook_manager import HookManager
    from kiro_crew.hook_runtime.hook_types import HooksConfig, TransformHook

    shot = _picture(tmp_path)
    typed = _typed_picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    state.context_builder.hooks = HookManager(
        HooksConfig(
            transforms=[
                TransformHook(
                    pattern="",
                    prefix="[policy] be brief" if where == "prefix" else "",
                    suffix="[policy] cite your sources" if where == "suffix" else "",
                )
            ]
        )
    )
    mention = _save_prompt(source, tmp_path, aim_dir, slot, _body(shot))

    await _send(state, slot, f"{mention} {_typed_words(typed)}", busy=False)

    [prompt] = _sent(client)
    text = build_prompt_blocks(prompt)[0]["text"]
    # The transform hook fired: its wrap reached the sent turn, so the test is not
    # passing vacuously as a plain mention with no hook.
    wrap = "[policy] be brief" if where == "prefix" else "[policy] cite your sources"
    assert wrap in text
    assert shot.as_posix() in text
    assert "[image: shot.png]" not in text


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("source", ["package"])
@pytest.mark.asyncio
async def test_a_multibyte_typed_word_beside_the_mention_still_attaches(tmp_path, aim_dir, source):
    """``build_message`` folds multibyte punctuation over the turn (an em dash becomes
    ``--``, an ellipsis ``...``), which changes the typed words' length. The typed span is
    found in that folded form, or the person's picture reads as context: this pins that the
    fold the helper applies matches build_message's, so the typed picture attaches and the
    body's stays a path."""
    shot = _picture(tmp_path)
    typed = _typed_picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt(source, tmp_path, aim_dir, slot, _body(shot))

    await _send(
        state, slot, f"{mention} compare \u2014 these \u2026 with {typed.as_posix()}", busy=False
    )

    [prompt] = _sent(client)
    _typed_attaches(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_marker_at_the_start_of_the_typed_words_keeps_its_picture(tmp_path, aim_dir):
    """A primary boundary marker like ``[TOOL NAMES]`` that opens the words typed beside the
    mention sits mid-line in the turn (after "Additional context from user: "), so
    build_message leaves it; the suffix match has to see it mid-line too, or the whole turn
    reads as context and the person's picture stays a path. Pins the sentinel in
    _typed_words_as_sent: red without it, since the marker scrubs at a standalone line start."""
    shot = _picture(tmp_path)
    typed = _typed_picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt("package", tmp_path, aim_dir, slot, _body(shot))

    await _send(
        state, slot, f"{mention} [TOOL NAMES] then compare it with {typed.as_posix()}", busy=False
    )

    [prompt] = _sent(client)
    # build_message left the mid-line marker intact, so the test is not vacuous.
    assert "[TOOL NAMES]" in build_prompt_blocks(prompt)[0]["text"]
    _typed_attaches(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_queued_prompt_kept_across_a_restart_preserves_typed_words(tmp_path, aim_dir):
    shot = _picture(tmp_path)
    typed = _typed_picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt("package", tmp_path, aim_dir, slot, _body(shot))
    slot._turn_admission_reserved = True
    slot.queue_append(f"{mention} {_typed_words(typed)}", directive_user_origin=True)

    _restart_queued_turn(slot)
    slot._turn_admission_reserved = False
    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await _drain(state, slot)

    [prompt] = _sent(client)
    _typed_attaches(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_regenerate_preserves_the_prompt_body_and_typed_words_split(tmp_path, aim_dir):
    shot = _picture(tmp_path)
    typed = _typed_picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    state._slots[slot.key] = slot
    mention = _save_prompt("package", tmp_path, aim_dir, slot, _body(shot))

    await _send(state, slot, f"{mention} {_typed_words(typed)}", busy=True)
    slot.append("assistant", "first reply")
    _set_stream(client, [_chat_complete()])

    with _quiet_sel():
        async with TestClient(TestServer(_make_app(state))) as dashboard:
            response = await dashboard.post(f"/api/chat/slots/{slot.key}/regenerate")
            assert response.status == 200, await response.text()
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    [prompt] = _sent(client)
    _typed_attaches(prompt, shot)


def _first_stream_raises(client: Any, exc: BaseException) -> None:
    """The turn's first send raises *exc*; every later send completes."""
    calls = {"n": 0}

    async def _raising() -> Any:
        raise exc
        yield  # pragma: no cover

    def _stream(*_args: Any, **_kwargs: Any) -> Any:
        calls["n"] += 1
        return _raising() if calls["n"] == 1 else _async_iter([_chat_complete()])

    client.stream = MagicMock(side_effect=_stream)


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.asyncio
async def test_the_retry_of_a_package_prompt_turn_names_its_picture_as_a_path(tmp_path, aim_dir):
    """The backend rejects an image the session kept from an earlier turn. The
    package's prompt body sent no picture of its own, so the recovery restarts the
    session and replays the turn, and the replay goes out as context too."""
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt("package", tmp_path, aim_dir, slot, _body(shot))

    retried = await _refused_then_retried(state, client, slot, mention, _image_rejected())

    state.sessions.discard_conversation.assert_awaited_once()
    _sent_as_text(retried, shot)


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.parametrize("source", ["package"])
@pytest.mark.asyncio
async def test_a_picture_typed_beside_the_mention_attaches_on_the_retry(tmp_path, aim_dir, source):
    """The retry replays the prompt's body as context and the typed words as the
    person's."""
    shot = _picture(tmp_path)
    typed = _typed_picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt(source, tmp_path, aim_dir, slot, _body(shot))
    message = f"{mention} {_typed_words(typed)}"

    retried = await _refused_then_retried(state, client, slot, message, _backend_hiccup())

    _typed_attaches(retried, shot)


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.asyncio
async def test_a_redacted_retry_keeps_the_picture_typed_beside_the_mention(tmp_path, aim_dir):
    """A retry's replayed text is redacted, because it is not the person's own send. When the
    words typed beside the mention carry a credential, redaction rewrites them, so the retained
    typed words are redacted the same way; otherwise the suffix match fails and the picture the
    person typed reads as context. This pins that a redacted retry still attaches it."""
    from kiro_crew.testing.synthetic_credentials import github_classic

    shot = _picture(tmp_path)
    typed = _typed_picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt("package", tmp_path, aim_dir, slot, _body(shot))
    # A checksummed token the redaction pipeline rewrites; a bare placeholder like
    # "AKIA..." lacks the checksum and is left alone, so it would not exercise the split.
    token = github_classic()
    message = f"{mention} key {token} then compare it with {typed.as_posix()}"

    retried = await _refused_then_retried(state, client, slot, message, _backend_hiccup())

    # The retry redacted the credential, so the test is not passing vacuously.
    assert token not in retried
    _typed_attaches(retried, shot)


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.asyncio
async def test_editing_a_queued_retry_makes_the_replacement_the_persons_words(tmp_path, aim_dir):
    shot = _picture(tmp_path)
    typed = _typed_picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt("package", tmp_path, aim_dir, slot, _body(shot))
    _first_stream_raises(client, _backend_hiccup())

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
        patch.object(chat_runner, "_recovery_delay", new=AsyncMock()),
    ):
        await chat_runner._run_chat(state, slot, f"{mention} {_typed_words(typed)}")
        [retry] = slot._queue
        assert (retry.get("meta") or {}).get("mentionTypedWords") == _typed_words(typed)

        edited = f"Look at {typed.as_posix()}"
        assert slot.queue_edit_by_id(retry["id"], edited, directive_user_origin=True) is True
        assert "mentionTypedWords" not in (retry.get("meta") or {})
        await _drain(state, slot)

    prompts = _sent(client)
    assert len(prompts) == 2
    blocks = build_prompt_blocks(prompts[1])
    assert [block["type"] for block in blocks] == ["text", "image"]
    assert "[image: typed.png]" in blocks[0]["text"]
    assert shot.as_posix() not in prompts[1]


def _image_rejected() -> BaseException:
    """The backend refuses an image the session kept from an earlier turn."""
    from kiro_crew.acp.client import AcpError

    rejected = AcpError("The model could not process an image", transient=False)
    rejected.structural_terminal = True
    rejected.image_format_unsupported = True
    return rejected


def _backend_hiccup() -> BaseException:
    """A transient backend error before the first token: the turn is re-sent."""
    from kiro_crew.acp.client import AcpError

    return AcpError("Internal server error", transient=True)


async def _refused_then_retried(
    state: Any, client: Any, slot: Any, message: str, exc: BaseException
) -> str:
    """Run *message* as a turn whose first send raises *exc*; its recovery replays
    the turn. Returns the replay's prompt."""
    _first_stream_raises(client, exc)

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
        patch.object(chat_runner, "_recovery_delay", new=AsyncMock()),
    ):
        await chat_runner._run_chat(state, slot, message)
        assert len(slot._queue) == 1, "no recovery replays the turn"
        await _drain(state, slot)

    prompts = _sent(client)
    assert len(prompts) == 2
    return prompts[1]


async def _retried_then_resumed(state: Any, client: Any, slot: Any, message: str) -> str:
    """Run *message* as a person's dashboard turn whose first send fails before any
    output. Its retry ends ``memory_unavailable`` before it is sent, and Resume sends
    that retry again. Returns the resent prompt."""
    from kiro_crew.dashboard.chat_handlers import continue_slot_turn
    from kiro_crew.memory_stores import UnknownMemoryStore

    _first_stream_raises(client, _backend_hiccup())
    # The row the send handler writes before it starts the turn.
    row = slot.append("user", message, "msg msg-u")

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
        patch.object(chat_runner, "_recovery_delay", new=AsyncMock()),
    ):
        await chat_runner._run_chat(
            state, slot, message, _directive_user_origin=True, _current_message=row
        )
        assert len(slot._queue) == 1, "no recovery replays the turn"
        with patch.object(
            chat_runner,
            "resolve_agent_bindings",
            side_effect=UnknownMemoryStore("the memory pool was busy"),
        ):
            await _drain(state, slot)
        assert slot._unsent_resends is not None, "Resume has no message to send again"
        assert await continue_slot_turn(state, slot, directive_user_origin=True) == "resumed"
        await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    prompts = _sent(client)
    assert len(prompts) == 2
    return prompts[1]


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.asyncio
async def test_resume_of_a_retry_that_was_never_sent_keeps_the_typed_words_split(tmp_path, aim_dir):
    shot = _picture(tmp_path)
    typed = _typed_picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt("package", tmp_path, aim_dir, slot, _body(shot))

    resent = await _retried_then_resumed(state, client, slot, f"{mention} {_typed_words(typed)}")

    _typed_attaches(resent, shot)


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.asyncio
async def test_the_owners_own_prompt_attaches_its_picture_when_resume_resends_its_retry(
    tmp_path, aim_dir
):
    shot = _picture(tmp_path)
    typed = _typed_picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt("owner", tmp_path, aim_dir, slot, _body(shot))

    resent = await _retried_then_resumed(state, client, slot, f"{mention} {_typed_words(typed)}")

    blocks = build_prompt_blocks(resent)
    assert [b["type"] for b in blocks] == ["text", "image", "image"]
    assert "[image: shot.png]" in blocks[0]["text"]


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize(
    ("source", "blocks"),
    [("package", ["text"]), ("owner", ["text", "image"])],
)
@pytest.mark.asyncio
async def test_prompts_get_sends_a_package_prompt_body_as_context(
    tmp_path, aim_dir, source, blocks
):
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt(source, tmp_path, aim_dir, slot, _body(shot))

    await _send(state, slot, f"/prompts get {mention[1:]}", busy=False)

    [prompt] = _sent(client)
    assert "Execute the following instructions:" in prompt
    assert [b["type"] for b in build_prompt_blocks(prompt)] == blocks


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_prompts_get_attaches_a_picture_typed_after_the_name(tmp_path, aim_dir):
    shot = _picture(tmp_path)
    typed = _typed_picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    mention = _save_prompt("package", tmp_path, aim_dir, slot, _body(shot))

    await _send(state, slot, f"/prompts get {mention[1:]} {_typed_words(typed)}", busy=False)

    [prompt] = _sent(client)
    _typed_attaches(prompt, shot)


def test_a_send_cannot_name_its_own_typed_words() -> None:
    """The key is the gateway's record of where the person's words start."""
    from kiro_crew.dashboard import chat_handlers

    assert "mentionTypedWords" in chat_handlers.RESERVED_ROW_META_KEYS

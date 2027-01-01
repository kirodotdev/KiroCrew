"""``files`` of ``POST /v1/crew/chats/{chat_id}/messages``: the owner's uploads on a chat
message, on the real dashboard state and chat path of ``test_crew_api_chat_send``.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import random
import re
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_crew_api_chat_send import KEY, crew  # noqa: F401 -- a fixture

from kiro_crew import imaging, platform_compat
from kiro_crew.acp.prompt_blocks import MAX_IMAGE_BYTES, build_prompt_blocks
from kiro_crew.dashboard import crew_api_chat_files as chat_files
from kiro_crew.dashboard import crew_api_chat_items as items
from kiro_crew.dashboard import crew_api_chat_send as send
from kiro_crew.dashboard import crew_api_file_records as records
from kiro_crew.dashboard import crew_api_files, upload_limits
from kiro_crew.dashboard.handlers import files as uploads
from kiro_crew.testing.wait import await_until

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
_COPY = r"[0-9a-f]{32}_"


class _Files:
    """The gateway's file store and the dashboard's uploads folder, on this test's disk."""

    def __init__(self, crew: Any, tmp_path: Path) -> None:  # noqa: F811
        self.now = 1_800_000_000.0
        self.store = records.FileStore(directory=tmp_path / "kept", clock=lambda: self.now)
        self.uploads = tmp_path / "uploads"
        crew.http.app[records.STORE_KEY] = self.store

    def add(self, name: str, data: bytes = b"hello", grant: str | None = None) -> str:
        return self.store.save(
            data,
            filename=name,
            mime_type="text/plain",
            purpose="user_data",
            sha256=hashlib.sha256(data).hexdigest(),
            grant=grant,
        )["id"]

    def copies(self) -> list[Path]:
        return sorted(self.uploads.iterdir()) if self.uploads.exists() else []


@pytest.fixture
def kept(crew, tmp_path, monkeypatch) -> _Files:  # noqa: F811
    files = _Files(crew, tmp_path)
    monkeypatch.setattr(uploads, "_upload_dir", lambda: files.uploads)
    return files


def _here(name: str) -> str:
    """An absolute path on this machine: Windows takes none without a drive."""
    return os.path.abspath(os.path.join("srv", name))


def _user_rows(slot: Any) -> list[dict[str, Any]]:
    return [m for m in slot.messages if m["role"] == "user"]


# ── what the agent gets ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_files_reach_the_agent_as_the_dashboard_sends_them(crew, kept) -> None:  # noqa: F811
    slot, chat = crew.chat()
    ids = [kept.add("notes.txt", b"one"), kept.add("shot.png", PNG), kept.add("b c.pdf", b"%PDF-")]
    sent = await crew.post(chat, {"text": "look", "files": ids})
    assert sent["status"] == "started"
    await crew.settle(slot)
    row = _user_rows(slot)[0]
    copies = {p.name[33:]: p for p in kept.copies()}
    assert sorted(copies) == ["b_c.pdf", "notes.txt", "shot.png"]
    assert all(re.fullmatch(_COPY, p.name[:33]) for p in copies.values())
    # Built from the real copies, so the folder's separators are this platform's own.
    assert row["content"] == (
        f"{chat_files._picture_line(str(copies['shot.png']))}\n\n"
        f"look\n[attached_file 1] {copies['notes.txt']}\n"
        f"[attached_file 2] {copies['b_c.pdf']}"
    ), row["content"]
    assert row["meta"]["files"] == [str(copies["notes.txt"]), str(copies["b_c.pdf"])]
    assert all(p in crew.engine.prompts[0] for p in row["meta"]["files"])
    assert sorted(p.read_bytes() for p in kept.copies()) == sorted([b"one", PNG, b"%PDF-"])
    if os.name != "nt":  # Windows reports no POSIX file mode.
        assert {p.stat().st_mode & 0o777 for p in kept.copies()} == {0o600}
    # No answer names a place on this computer.
    assert str(kept.uploads.parent) not in json.dumps(sent)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["", " \n"])
async def test_a_message_can_be_files_alone(crew, kept, text) -> None:  # noqa: F811
    slot, chat = crew.chat()
    await crew.post(chat, {"text": text, "files": [kept.add("a.txt")]})
    await crew.settle(slot)
    (copy,) = kept.copies()
    assert _user_rows(slot)[0]["content"] == f"[attached_file 1] {copy}"


def test_text_that_starts_like_a_bitmap_stays_text() -> None:
    assert chat_files._stored_name({"filename": "health.csv"}, b"BMI,age\n21,40\n") == "health.csv"
    assert chat_files._stored_name({"filename": "a.png"}, b"BM" + b"\x00" * 30) == "a.bmp"


@pytest.mark.parametrize(
    ("name", "stored"),
    [
        ("shot.jpg", "shot.png"),
        ("shot", "shot.png"),
        ("v1.2", "v1.2.png"),
        ("SHOT.PNG", "SHOT.PNG"),
        (".png", ".png"),
    ],
)
def test_a_pictures_copy_ends_in_its_real_type(name, stored) -> None:
    assert chat_files._stored_name({"filename": name}, PNG) == stored


# ── where the message goes ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_files_join_a_running_turn_with_their_message(crew, kept) -> None:  # noqa: F811
    slot, chat = crew.chat()
    await crew.running(slot)
    crew.takes_steers(slot)
    sent = await crew.post(chat, {"text": "this", "files": [kept.add("a.txt")]})
    assert sent["status"] == "steered"
    [copy] = kept.copies()
    assert crew.engine.steers == [f"this\n[attached_file 1] {copy}"]
    assert _user_rows(slot)[-1]["meta"]["files"] == [str(copy)]


@pytest.mark.asyncio
async def test_files_wait_with_their_message_and_no_other(crew, kept) -> None:  # noqa: F811
    slot, chat = crew.chat()
    await crew.running(slot)
    assert (await crew.post(chat, {"text": "first"}))["status"] == "queued"
    sent = await crew.post(chat, {"text": "second", "files": [kept.add("a.txt")]})
    assert sent["status"] == "queued"
    [copy] = kept.copies()
    await crew.settle(slot)
    rows = {row["content"]: row["meta"].get("files") for row in _user_rows(slot)}
    assert rows[f"second\n[attached_file 1] {copy}"] == [str(copy)]
    assert rows["first"] is None


@pytest.mark.asyncio
async def test_files_wait_in_a_bots_own_chat(crew, kept, monkeypatch) -> None:  # noqa: F811
    slot = crew.bots_chat(monkeypatch)
    sent = await crew.post(crew.id_of(slot), {"text": "this", "files": [kept.add("a.txt")]})
    assert sent["status"] == "started"
    await crew.settle(slot)
    [copy] = kept.copies()
    assert _user_rows(slot)[-1]["meta"]["files"] == [str(copy)]


# ── files that cannot go ─────────────────────────────────────────────────────


def _nothing_sent(slot: Any, kept: _Files) -> None:
    assert _user_rows(slot) == [] and not slot._queue
    assert kept.copies() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["malformed", "unknown", "an app's", "expired", "deleted", "no bytes", "half its bytes"]
)
async def test_a_file_the_owner_does_not_have_is_404(crew, kept, case) -> None:  # noqa: F811
    slot, chat = crew.chat()
    good = kept.add("good.txt")
    bad = kept.add("bad.txt", grant="g1" if case == "an app's" else None)
    data = kept.store.directory / f"{bad}.bin"
    if case == "malformed":
        bad = "../../etc/passwd"
    elif case == "unknown":
        bad = "file_" + "0" * 24
    elif case == "expired":
        kept.now += records.RETENTION_SECS
        good = kept.add("good.txt")
    elif case == "deleted":
        assert kept.store.delete(bad, None)
    elif case == "no bytes":
        data.unlink()
    elif case == "half its bytes":
        data.write_bytes(b"he")
    refused = await crew.post(chat, {"text": "hi", "files": [good, bad]}, status=404)
    assert (refused["error"]["code"], refused["error"]["message"]) == ("not_found", "no such file")
    _nothing_sent(slot, kept)


@pytest.mark.asyncio
async def test_a_file_past_the_size_setting_is_413(crew, kept, monkeypatch) -> None:  # noqa: F811
    slot, chat = crew.chat()
    ids = [kept.add("a.txt", b"12"), kept.add("b.txt", b"12345")]
    monkeypatch.setattr(upload_limits, "upload_max_bytes", lambda: 4)
    refused = await crew.post(chat, {"text": "hi", "files": ids}, status=413)
    assert refused["error"]["code"] == "payload_too_large"
    _nothing_sent(slot, kept)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["unreadable", "disk full", "cut short"])
async def test_a_copy_that_cannot_be_made_is_503(
    crew, kept, monkeypatch, fault  # noqa: F811
) -> None:
    slot, chat = crew.chat()
    ids = [kept.add("a.txt"), kept.add("b.txt")]
    write = uploads._write_file_restricted

    def _fails(*_args: Any) -> Any:
        raise OSError("no")

    def _short(path: Path, data: bytes) -> None:
        write(path, data[:2] if path.name.endswith("b.txt") else data)

    if fault == "unreadable":
        monkeypatch.setattr(records.FileStore, "content", _fails)
    else:
        monkeypatch.setattr(
            uploads, "_write_file_restricted", _fails if fault == "disk full" else _short
        )
    refused = await crew.post(chat, {"text": "hi", "files": ids}, status=503)
    assert refused["error"]["code"] == "instance_unavailable"
    _nothing_sent(slot, kept)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "files",
    ["file_x", {}, [], [3], ["file_a", "file_a"], [f"file_{n}" for n in range(21)]],
    ids=lambda files: repr(files)[:20],
)
async def test_a_list_that_is_not_1_to_20_different_ids_is_400(
    crew, kept, files  # noqa: F811
) -> None:
    slot, chat = crew.chat()
    refused = await crew.post(chat, {"text": "hi", "files": files}, status=400)
    assert refused["error"]["code"] == "invalid_request"
    _nothing_sent(slot, kept)


@pytest.mark.asyncio
async def test_a_null_list_is_no_list(crew, kept) -> None:  # noqa: F811
    slot, chat = crew.chat()
    await crew.post(chat, {"text": "hi", "files": None})
    await crew.settle(slot)
    assert _user_rows(slot)[0]["content"] == "hi"


@pytest.mark.asyncio
async def test_text_stays_required(crew, kept) -> None:  # noqa: F811
    _slot, chat = crew.chat()
    await crew.post(chat, {"files": [kept.add("a.txt")]}, status=400)


@pytest.mark.asyncio
async def test_twenty_files_can_go(crew, kept) -> None:  # noqa: F811
    slot, chat = crew.chat()
    await crew.post(chat, {"text": "", "files": [kept.add(f"{n}.txt") for n in range(20)]})
    await crew.settle(slot)
    assert len(_user_rows(slot)[0]["meta"]["files"]) == 20


# ── a refused message uses nothing up ────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["read only", "dashboard", "dashboard fails", "key not kept"])
async def test_a_refused_message_uses_no_file_up(
    crew, kept, monkeypatch, why  # noqa: F811
) -> None:  # noqa: F811
    from aiohttp import web

    slot, chat = crew.chat()
    body = {"text": "hi", "files": [kept.add("a.txt")]}
    made: list[int] = []

    async def _refuses(*_args: Any, **_kwargs: Any) -> web.Response:
        made.append(len(kept.copies()))
        if why == "dashboard":
            return web.json_response({"error": "no", "code": "busy"}, status=409)
        raise OSError("no")

    with monkeypatch.context() as patched:
        if why == "read only":
            slot.cron_run_read_only = True
        elif why == "key not kept":
            patched.setattr(send.crew_api_idempotency, "keep_first", _refuses)
        else:
            patched.setattr(send, "_through_the_dashboard", _refuses)
        if why == "dashboard fails":
            path = send.MESSAGES_PATH.replace("{chat_id}", chat)
            assert (await crew.http.post(path, json=body, headers=KEY)).status == 500
        else:
            status = 503 if why == "key not kept" else 409
            await crew.post(chat, body, status=status, headers=KEY)
    assert made == ([] if why == "read only" else [1])
    _nothing_sent(slot, kept)
    slot.cron_run_read_only = False
    # The same files go through once nothing refuses the message.
    await crew.post(chat, body)
    await crew.settle(slot)
    assert len(_user_rows(slot)) == len(kept.copies()) == 1


@pytest.mark.asyncio
async def test_a_message_whose_save_is_not_confirmed_keeps_its_files(
    crew, kept, monkeypatch  # noqa: F811
) -> None:
    slot, chat = crew.chat()

    async def _no(*_args: Any) -> bool:
        return False

    monkeypatch.setattr(send, "_stored", _no)
    await crew.post(chat, {"text": "hi", "files": [kept.add("a.txt")]}, status=503)
    await crew.settle(slot)
    assert _user_rows(slot)[0]["meta"]["files"] == [str(p) for p in kept.copies()]


@pytest.mark.asyncio
async def test_a_retry_attaches_nothing_again(crew, kept) -> None:  # noqa: F811
    slot, chat = crew.chat()
    body = {"text": "hi", "files": [kept.add("a.txt")]}
    first = await crew.post(chat, body, headers=KEY)
    await crew.settle(slot)
    kept.store.delete(body["files"][0], None)
    assert await crew.post(chat, body, headers=KEY) == first
    other = {"text": "hi", "files": [kept.add("a.txt")]}
    refused = await crew.post(chat, other, status=422, headers=KEY)
    assert refused["error"]["code"] == "idempotency_key_reused"
    assert len(_user_rows(slot)) == len(kept.copies()) == 1


@pytest.mark.asyncio
async def test_one_file_goes_with_two_messages(crew, kept) -> None:  # noqa: F811
    slot, chat = crew.chat()
    body = {"text": "hi", "files": [kept.add("a.txt")]}
    for _ in range(2):
        await crew.post(chat, body)
        await crew.settle(slot)
    assert len(kept.copies()) == 2


# ── reading the chat back ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_chats_items_name_the_files_and_no_path(crew, kept) -> None:  # noqa: F811
    slot, chat = crew.chat()
    ids = [kept.add("shot.png", PNG), kept.add("notes.txt"), kept.add("b.txt")]
    await crew.post(chat, {"text": "look", "files": ids})
    await crew.settle(slot)
    crew.state.flush_slot_now(slot)
    for rows in (list(slot.messages), await items._transcript(crew.state, slot)):
        for owner in (True, False):
            said = [items._message(row, owner) for row in rows if row["role"] == "user"]
            assert [one["content"][0]["text"] for one in said] == [
                "Image: shot.png\n\nlook\nFile: notes.txt\nFile: b.txt"
            ]


@pytest.mark.parametrize(
    ("path", "address"),
    [
        ("/u/shot-1.png", "/u/shot-1.png"),
        ("/u/截图.png", "</u/截图.png>"),
        ("/u/café.png", "</u/café.png>"),
        ("/my home/a%.png", "</my home/a%25.png>"),
        ("/u/<a>\\b.png", "</u/\\<a\\>\\\\b.png>"),
        ("C:\\Users\\me\\a.png", "C:/Users/me/a.png"),
    ],
)
def test_a_pictures_address_is_written_as_the_composer_writes_it(path, address) -> None:
    # The cases of ``mdImageDest``: the dashboard decodes a wrapped address only.
    assert chat_files._picture_line(path) == f"![image]({address})"


def test_a_wrapped_picture_is_named_in_the_items() -> None:
    # An absolute path of this machine: Windows takes none without a drive.
    picture = os.path.abspath(os.path.join("my home", "b" * 32 + "_截图.png"))
    sent = f"{chat_files._picture_line(picture)}\n\nlook"
    assert chat_files.without_paths(sent, {}) == "Image: 截图.png\n\nlook"


def test_a_message_with_no_file_is_unchanged() -> None:
    for text in ("  hi [attached_file] /etc  ", "a ![x](https://e.com/a.png)", "/tmp/a.txt"):
        assert chat_files.without_paths(text, {}) == text
        assert chat_files.without_paths(text, None) == text


def test_a_path_the_user_typed_stays_as_typed() -> None:
    for text in (
        "Put ![System diagram](docs/arch.png) under Setup",
        "Put ![image](docs/arch.png) under Setup",
        "See ![System diagram](/srv/docs/arch.png) there",
        "see\n![image](/srv/docs/arch.png)",
        "The line reads [attached_file 1] docs/a.md",
        "[attached_file 1] /srv/docs/a.md",
    ):
        assert chat_files.without_paths(text, {}) == text


def test_an_attached_path_is_named_wherever_the_composer_puts_it() -> None:
    a, b, notes = _here("a.png"), _here("b.png"), _here("my notes.md")
    sent = (
        f"{chat_files._picture_line(a)}\n{chat_files._picture_line(b)}\n\n"
        f"read [attached_file 1] {notes} now"
    )
    assert chat_files.without_paths(sent, {"files": [notes]}) == (
        "Image: a.png\nImage: b.png\n\nread File: my notes.md now"
    )


@pytest.mark.parametrize("rest", [" shows the old layout", "\nshows the old layout"])
def test_a_typed_picture_that_words_follow_stays_as_typed(rest) -> None:
    for first in ("", f"{chat_files._picture_line(_here('a.png'))}\n"):
        text = f"{first}{chat_files._picture_line(_here('b.png'))}{rest}"
        assert chat_files.without_paths(text, {}) == text


def test_an_attachment_past_the_99th_is_named() -> None:
    files = [_here(f"{n}.txt") for n in range(1, 101)]
    sent = f"[attached_file 100] {files[99]}"
    assert chat_files.without_paths(sent, {"files": files}) == "File: 100.txt"


@pytest.mark.parametrize("name", ["a." + "b" * 225, "a.tar." + "b" * 300])
def test_a_suffix_too_long_for_a_file_name_is_not_kept_as_one(name) -> None:
    stored = chat_files._stored_name({"filename": name}, b"hello")
    fitted = uploads._fit_stored_name(stored, 255)
    assert len(("0" * 32 + "_" + fitted).encode()) <= 255


@pytest.mark.asyncio
async def test_a_file_with_a_very_long_suffix_goes(crew, kept) -> None:  # noqa: F811
    slot, chat = crew.chat()
    await crew.post(chat, {"text": "hi", "files": [kept.add("a." + "b" * 225)]})
    await crew.settle(slot)
    assert len(kept.copies()) == 1


@pytest.mark.asyncio
async def test_a_file_past_the_setting_is_refused_unread(
    crew, kept, monkeypatch  # noqa: F811
) -> None:
    slot, chat = crew.chat()
    ids = [kept.add("b.txt", b"12345")]
    monkeypatch.setattr(upload_limits, "upload_max_bytes", lambda: 4)

    def _reads(*_args: Any) -> Any:
        raise AssertionError("the bytes were read")

    monkeypatch.setattr(records.FileStore, "content", _reads)
    await crew.post(chat, {"text": "hi", "files": ids}, status=413)
    _nothing_sent(slot, kept)


@pytest.mark.asyncio
async def test_a_send_cancelled_while_copying_leaves_no_copy(
    crew, kept, monkeypatch  # noqa: F811
) -> None:
    ids = [kept.add("a.txt")]
    loop = asyncio.get_running_loop()
    copying, go = asyncio.Event(), threading.Event()
    write = uploads._write_file_restricted

    def _slow(path: Path, data: bytes) -> None:
        loop.call_soon_threadsafe(copying.set)
        assert go.wait(10)
        write(path, data)

    monkeypatch.setattr(uploads, "_write_file_restricted", _slow)
    request = SimpleNamespace(app=crew.http.app)
    attach = asyncio.ensure_future(chat_files.attach(request, ids))
    await await_until(copying)
    attach.cancel()
    await asyncio.sleep(0)  # the cancellation reaches the await while the thread writes
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await await_until(attach)
    assert kept.copies() == []


@pytest.mark.parametrize(("windows", "suffix"), [(True, ".pdf"), (False, "")])
def test_the_checked_suffix_is_the_stored_one(monkeypatch, windows, suffix) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    assert crew_api_files._owner_suffix("report.pdf.").rstrip(".") == suffix
    if windows:
        assert chat_files._stored_name({"filename": "report.pdf."}, b"%PDF-") == "report.pdf"


def test_a_compressed_file_is_not_typed_as_what_it_unpacks_to() -> None:
    assert crew_api_files._owner_mime(b"\x1f\x8b\x08", "backup.tar.gz") != "application/x-tar"


@pytest.fixture(scope="module")
def big_png() -> bytes:
    """A real picture over what the engine takes as an image: noise does not compress."""
    image = pytest.importorskip("PIL.Image")
    out = io.BytesIO()
    image.frombytes("RGB", (2000, 1800), random.Random(1).randbytes(2000 * 1800 * 3)).save(
        out, "PNG"
    )
    assert len(out.getvalue()) > MAX_IMAGE_BYTES
    return out.getvalue()


@pytest.mark.asyncio
async def test_a_picture_too_big_for_the_engine_reaches_it_smaller(
    crew, kept, big_png  # noqa: F811
) -> None:
    """``crew-public.yaml``, the send route (8): a picture goes to the engine as an image."""
    slot, chat = crew.chat()
    file_id = kept.add("big.png", big_png)
    await crew.post(chat, {"text": "look", "files": [file_id]})
    await crew.settle(slot)
    (copy,) = kept.copies()
    assert copy.stat().st_size < MAX_IMAGE_BYTES
    blocks = build_prompt_blocks(_user_rows(slot)[0]["content"])
    assert [block["type"] for block in blocks].count("image") == 1
    # The upload itself is only read.
    assert kept.store.content(file_id, None)[1] == big_png


@pytest.mark.parametrize("why", ["damaged", "too many pixels", "a gif", "no image library"])
def test_a_picture_that_cannot_be_shrunk_goes_as_it_is(monkeypatch, big_png, why) -> None:
    data, name = big_png, "big.png"
    if why == "damaged":
        data = big_png[:64] + b"\x00" * MAX_IMAGE_BYTES
    elif why == "too many pixels":
        monkeypatch.setattr(imaging, "MAX_IMAGE_SOURCE_PIXELS", 1000)
    elif why == "a gif":
        data, name = b"GIF89a" + b"\x00" * MAX_IMAGE_BYTES, "big.gif"
    else:
        monkeypatch.setattr(imaging, "_pil", lambda: None)
    assert chat_files._fitted(data, name) is data


def test_a_picture_the_engine_takes_is_not_touched(monkeypatch) -> None:
    def _decodes(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a picture within the limit was decoded")

    monkeypatch.setattr(imaging, "downscale_image_block", _decodes)
    data = b"\x89PNG\r\n\x1a\n" + b"\x00" * (MAX_IMAGE_BYTES - 8)
    assert chat_files._fitted(data, "a.png") is data

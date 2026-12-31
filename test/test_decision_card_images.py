"""The real pictures on a decision card: read by path, rewritten, kept, shown and cleared."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import subprocess
import sys
import threading

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - fixtures
    KEY,
    _add_routes,
    _answer,
    _bot,
    _store,
    bot_session,
    env,
)
from PIL import Image

from conftest import requires_symlinks
from kiro_crew import hooks, mcp_caller
from kiro_crew import mcp_mate_decision_cards as tool
from kiro_crew import mcp_sent_file, platform_compat
from kiro_crew.chat_attachments import attachments_dir
from kiro_crew.dashboard import decision_card_images as images
from kiro_crew.dashboard import decision_cards
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.decision_card_face import api_chat_slot_card_picture
from kiro_crew.dashboard.decision_card_page import PageFault
from kiro_crew.install_liveness import POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE
from kiro_crew.mcp_gateway import spill
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    default_timeout,
    until_parked,
)

SECRET = b"made at 47.6062 N"


def _png(size=(60, 40), colour="navy", mode="RGB", fmt="PNG", **save):
    out = io.BytesIO()
    Image.new(mode, size, colour).save(out, format=fmt, **save)
    return out.getvalue()


def _sent(*pictures, **over):
    """An open as the tool posts it, with *pictures* as bytes or ``(bytes, caption)``."""
    shown = [p if isinstance(p, tuple) else (p, None) for p in pictures]
    return {
        "kind": "choose",
        "title": "Is this the one?",
        "answers": [{"id": "a", "label": "Use it"}, {"id": "b", "label": "Draw another"}],
        "images": [{"data": base64.b64encode(p).decode(), "caption": c} for p, c in shown],
        **over,
    }


def _on_disk(store):
    folder = store.pictures.folder
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


# ── what is kept of a picture ──


def test_a_picture_is_written_again_without_what_its_file_said():
    exif = Image.Exif()
    exif[0x010E] = SECRET.decode()
    exif[0x0112] = 6  # turned a quarter
    raw = _png(fmt="JPEG", exif=exif, comment=SECRET)
    assert SECRET in raw
    kept, width, height = images.fit(raw)
    assert (width, height) == (40, 60)
    assert SECRET not in kept and kept[8:12] == b"WEBP"
    with Image.open(io.BytesIO(kept)) as again:
        assert not again.getexif() and again.size == (40, 60)


def test_a_large_picture_is_shrunk_and_a_clear_ground_turns_white():
    kept, width, height = images.fit(_png((5000, 2500), mode="RGBA", colour=(0, 0, 0, 0)))
    assert width * height <= images.KEPT_PIXELS_MAX and round(width / height, 1) == 2.0
    with Image.open(io.BytesIO(kept)) as again:
        assert min(again.convert("RGB").getpixel((5, 5))) > 250


@pytest.mark.parametrize("kind", ["PNG", "JPEG", "MPO", "WEBP", "GIF", "BMP"])
def test_the_first_picture_of_a_process_may_be_of_any_kind(kind):
    # In a process of its own: here an earlier test has had Pillow load every format.
    code = (
        "import io, sys\n"
        "from kiro_crew.dashboard import decision_card_images as images\n"
        "print(images.fit(sys.stdin.buffer.read())[1:])"
    )
    out = io.BytesIO()
    more = (
        {"save_all": True, "append_images": [Image.new("RGB", (30, 20))]} if kind == "MPO" else {}
    )
    Image.new("RGB", (30, 20), "navy").save(out, kind, **more)
    ran = subprocess.run(
        [sys.executable, "-c", code],
        input=out.getvalue(),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert ran.stdout.strip() == b"(30, 20)", ran.stderr[-500:]


def test_a_very_thin_photo_is_kept():
    out = io.BytesIO()
    Image.new("RGB", (4, 60000), "navy").save(out, "JPEG")
    _kept, width, height = images.fit(out.getvalue())
    assert width == 1 and height <= images.KEPT_EDGE_MAX


def test_a_damaged_record_names_no_file():
    assert images.files_of({"images": 5, "media": {"pictures": 5}}) == set()


@pytest.mark.asyncio
async def test_a_picture_is_held_until_its_last_open_is_saved_and_leaves_no_count(tmp_path):
    store = images.Pictures(tmp_path / "cards.json")
    name = "1" * 32 + ".webp"
    async with store.holding({name: b"x"}, lambda: []):
        async with store.holding({name: b"x"}, lambda: []):
            pass
        assert (store.folder / name).exists()
        assert store._held == {name: 1}
    assert not (store.folder / name).exists()
    assert len(store._held) == 0


@pytest.mark.asyncio
async def test_a_removal_cut_short_does_not_hide_the_next_cards_picture(tmp_path, monkeypatch):
    store = images.Pictures(tmp_path / "cards.json")
    name = "0" * 32 + ".webp"
    async with store.holding({name: b"x"}, lambda: [{"images": [{"file": name}]}]):
        pass
    real = images.drained_to_thread

    async def dropped(*args):
        await real(*args)
        raise asyncio.CancelledError

    with monkeypatch.context() as cut:
        cut.setattr(images, "drained_to_thread", dropped)
        with pytest.raises(asyncio.CancelledError):
            await store.clear(lambda: [])
    assert not (store.folder / name).exists()
    async with store.holding({name: b"x"}, lambda: [{"images": [{"file": name}]}]):
        assert (store.folder / name).exists()


def test_sixteen_bits_of_grey_stay_grey():
    kept, *_ = images.fit(_png(mode="I;16", colour=20000))
    with Image.open(io.BytesIO(kept)) as again:
        assert abs(again.convert("L").getpixel((5, 5)) - 78) < 4


@pytest.mark.parametrize("turn", range(1, 9))
def test_every_way_a_camera_was_held_is_undone(turn):
    from PIL import ImageOps

    exif = Image.Exif()
    exif[0x0112] = turn
    out = io.BytesIO()
    shot = Image.new("RGB", (80, 48), "white")
    shot.paste("black", (0, 0, 40, 16))
    shot.save(out, "PNG", exif=exif)
    kept, *size = images.fit(out.getvalue())
    with Image.open(io.BytesIO(kept)) as again, Image.open(io.BytesIO(out.getvalue())) as raw:
        right = ImageOps.exif_transpose(raw)
        assert tuple(size) == right.size
        for at in ((5, 5), (size[0] - 5, 5), (5, size[1] - 5), (size[0] - 5, size[1] - 5)):
            assert abs(again.convert("L").getpixel(at) - right.convert("L").getpixel(at)) < 40


@pytest.mark.parametrize(
    ("raw", "says"),
    [
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "is no picture"),
        (b"#!/bin/sh\necho hi\n", "is no picture"),
        (_png()[:60], "is broken"),
        (
            _png((8000, 5000), mode="1", colour=0),
            "8000 x 5000, over 16 million.*first, to 5059 x 3162",
        ),
        (_png((20000, 10000), mode="1", colour=0), "far over 16 million pixels. Shrink it first"),
    ],
    ids=["svg", "script", "cut-short", "over", "far-over"],
)
def test_what_is_no_fit_picture_is_refused_by_its_content(raw, says):
    with pytest.raises(PageFault, match=says):
        images.fit(raw)


@pytest.mark.parametrize(
    ("over", "says"),
    [
        ({"images": []}, "1 to 4"),
        ({"images": [{"path": "/etc/hostname"}]}, "without its bytes"),
        ({"images": [{"data": "%%%"}]}, "cannot be read"),
        ({"chart": {"type": "changes", "rows": [{"name": "n", "now": "1", "to": "2"}]}}, "one"),
        ({"body_html": "<style>p{color:red}</style><p>Drawn</p>"}, "Show one"),
    ],
)
def test_an_open_says_what_is_wrong_with_its_pictures(over, says):
    with pytest.raises(decision_cards.CardError, match=says) as refused:
        decision_cards.validate_open(_sent(_png(), **over))
    assert refused.value.code == "invalid_card"


def test_two_pictures_need_a_name_each_and_one_does_not():
    assert "caption" not in decision_cards.validate_open(_sent(_png()))["images"][0]
    with pytest.raises(decision_cards.CardError, match=r"images\[1\].caption is required"):
        decision_cards.validate_open(_sent((_png(), "Old"), _png()))


# ── the tool reads the path ──


def _call(args):
    calls = []

    def post(path, body, *, session_key, **more):
        calls.append((body, more))
        return {"card_id": "a" * 32}

    said = tool.call("decision_card", args, "dashboard:member-ada", post, lambda n, r: r)
    return said, calls


def _args(path, **over):
    answers = [{"id": "a", "label": "Use it"}]
    return {"title": "Good?", "kind": "go", "answers": answers, "images": [{"path": path}], **over}


def test_the_tool_sends_the_bytes_and_never_the_path(tmp_path):
    file = tmp_path / "mock.png"
    file.write_bytes(_png())
    answers = [{"id": "a", "label": "Use it", "picture": str(file)}]
    said, ((body, more),) = _call(_args(str(file), answers=answers))
    assert said.startswith("Opened") and more == {"timeout": tool.PICTURES_TIMEOUT}
    assert base64.b64decode(body["images"][0]["data"]) == file.read_bytes()
    assert base64.b64decode(body["answers"][0]["picture_data"]) == file.read_bytes()
    assert str(tmp_path) not in str(body)


def test_the_tool_reads_a_path_with_spaces_around_it(tmp_path):
    file = tmp_path / "mock.png"
    file.write_bytes(_png())
    answers = [{"id": "a", "label": "Use it", "picture": f" {file}\n"}]
    said, ((body, _),) = _call(_args(f" {file}\n", answers=answers))
    assert said.startswith("Opened")
    assert base64.b64decode(body["images"][0]["data"]) == file.read_bytes()
    assert base64.b64decode(body["answers"][0]["picture_data"]) == file.read_bytes()


def test_the_tool_refuses_links_secrets_and_what_is_too_large(tmp_path, monkeypatch):
    file = tmp_path / "mock.png"
    file.write_bytes(_png())
    os.link(file, tmp_path / "second.png")
    alone = tmp_path / "alone.png"
    alone.write_bytes(_png())
    (tmp_path / "link.png").symlink_to(alone)
    home = tmp_path / "home"
    (home / ".aws").mkdir(parents=True)
    (home / ".aws" / "credentials").write_bytes(_png())
    (home / "alone.png").symlink_to(alone)
    (home / "secret.png").symlink_to(home / ".aws" / "credentials")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # what Windows calls it
    (tmp_path / "folder").symlink_to(tmp_path, target_is_directory=True)
    assert _call(_args(str(tmp_path / "folder" / "alone.png")))[0].startswith("Opened")
    for path, says in (
        ("mock.png", "absolute path"),
        (str(tmp_path / "link.png"), "is a link"),
        (str(home / "alone.png"), "is a link"),
        (str(home / "secret.png"), "cannot be read"),
        (str(tmp_path), "cannot be read"),
        (str(tmp_path / "second.png"), "cannot be read"),
        (str(tmp_path / "none.png"), "cannot be read"),
        (str(home / ".aws" / "credentials"), "cannot be read"),
    ):
        said, calls = _call(_args(path))
        assert says in said and "The card is not open" in said and not calls, path
    with monkeypatch.context() as small:
        small.setattr(tool, "SOURCE_MAX_BYTES", 20)
        assert "too large" in _call(_args(str(alone)))[0]
    monkeypatch.setattr(tool, "SOURCES_MAX_BYTES", 20)
    assert "one card's together" in _call(_args(str(alone)))[0]


_NONCE, _TOKEN = "0" * 32, "a" * 32


@pytest.fixture(name="shared")
def _shared(tmp_path, monkeypatch):
    """This process as a server many chats share, in a call from ``_NONCE``."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(spill, "config_dir", lambda: home)
    monkeypatch.setenv(POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE)
    mcp_caller.set_current_tenant_nonce(_NONCE)
    mcp_caller.CURRENT_CALL_META.set({mcp_sent_file.SENT_FILE_META_KEY: _TOKEN})
    yield home / "mcp_spill"
    mcp_caller.CURRENT_CALL_META.set(None)
    mcp_caller.set_current_tenant_nonce("")


def _stub_copies(args):
    mcp_sent_file._copy(mcp_sent_file.key_for(_NONCE), _TOKEN, tool.OPEN, args)


def test_a_shared_server_sends_what_the_chat_read(tmp_path, shared):
    file = tmp_path / "mock.png"
    file.write_bytes(_png())
    read = file.read_bytes()
    # One file in three places, each with a copy of its own.
    answers = [{"id": i, "label": i, "picture": f" {file}"} for i in ("a", "b")]
    args = _args(f" {file}\n", answers=answers)
    _stub_copies(args)
    file.write_bytes(_png(colour="red"))
    said, ((body, _),) = _call(args)
    assert said.startswith("Opened")
    sent = [body["images"][0]["data"], *(a["picture_data"] for a in body["answers"])]
    assert [base64.b64decode(one) for one in sent] == [read] * 3
    assert list(shared.iterdir()) == []


def test_a_shared_server_opens_a_card_whose_images_are_null(tmp_path, shared):
    file = tmp_path / "mock.png"
    file.write_bytes(_png())
    args = _args("", images=None, answers=[{"id": "a", "label": "Use it", "picture": str(file)}])
    _stub_copies(args)
    said, ((body, _),) = _call(args)
    assert said.startswith("Opened")
    assert base64.b64decode(body["answers"][0]["picture_data"]) == file.read_bytes()


def test_nothing_is_copied_past_an_image_with_no_absolute_path(tmp_path, shared):
    file = tmp_path / "mock.png"
    file.write_bytes(_png())
    images = [{"path": "mock.png", "caption": "One"}, {"path": str(file), "caption": "Two"}]
    _stub_copies(_args("", images=images))
    assert list(shared.iterdir()) == []


def test_a_shared_server_opens_no_picture_the_chat_did_not_read(tmp_path, shared):
    file = tmp_path / "mock.png"
    file.write_bytes(_png())
    said, calls = _call(_args(str(file)))
    assert "images[0].path: the file could not be copied" in said and not calls


@pytest.mark.parametrize(
    ("name", "says"),
    [
        ("none.png", "cannot be read"),
        ("large.png", "is too large"),
        pytest.param("link.png", "is a link", marks=requires_symlinks),
    ],
)
def test_a_shared_server_says_why_the_chat_could_not_read_a_picture(
    tmp_path, shared, monkeypatch, name, says
):
    file = tmp_path / "mock.png"
    file.write_bytes(_png())
    monkeypatch.setattr(tool, "SOURCE_MAX_BYTES", len(_png()))
    (tmp_path / "large.png").write_bytes(_png() + b"x")
    if name == "link.png":
        (tmp_path / name).symlink_to(file)
    # The tool stops at the first it cannot have, so nothing after it is copied.
    images = [{"path": str(tmp_path / name)}, {"path": str(file), "caption": "Second"}]
    args = _args("", images=images)
    _stub_copies(args)
    said, calls = _call(args)
    assert f"images[0].path {says}" in said and not calls
    assert list(shared.iterdir()) == []


def test_a_refused_picture_path_is_not_resolved(tmp_path, monkeypatch):
    monkeypatch.setattr(hooks, "safe_read_file_bytes_nolink", lambda *_a, **_k: None)
    monkeypatch.setattr(
        mcp_sent_file.os.path, "realpath", lambda *_a, **_k: pytest.fail("resolved")
    )
    assert mcp_sent_file._read_picture(str(tmp_path / "mock.png")) is None


def test_a_shared_server_holds_a_card_to_its_limit(tmp_path, shared, monkeypatch):
    file = tmp_path / "mock.png"
    file.write_bytes(_png())
    monkeypatch.setattr(tool, "SOURCES_MAX_BYTES", 2 * len(_png()) - 1)
    args = _args("", images=[{"path": str(file), "caption": str(i)} for i in range(4)])
    _stub_copies(args)
    assert len(list(shared.iterdir())) == 2
    said, calls = _call(args)
    assert "one card's together" in said and not calls and list(shared.iterdir()) == []


@pytest.mark.asyncio
async def test_the_stub_copies_for_a_card_only_when_it_names_a_picture(tmp_path, shared):
    file = tmp_path / "mock.png"
    file.write_bytes(_png())
    key = mcp_sent_file.key_for(_NONCE)

    async def forwarded(args, server="kirocrew-mate"):
        params = {"name": tool.OPEN, "arguments": args}
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        return await mcp_sent_file.copy_for_call(server, key, call)

    plain = {k: v for k, v in _args("").items() if k != "images"}
    assert await forwarded(plain) is None
    drawn = [{"id": "a", "label": "Use it", "picture": "<svg viewBox='0 0 9 9'/>"}]
    assert await forwarded({**plain, "answers": drawn}) is None
    assert await forwarded(_args(str(file)), "kirocrew-core") is None
    line = await forwarded(_args(str(file)))
    mcp_caller.CURRENT_CALL_META.set(json.loads(line)["params"]["_meta"])
    said, ((body, _),) = await asyncio.to_thread(_call, _args(str(file)))
    assert said.startswith("Opened")
    assert base64.b64decode(body["images"][0]["data"]) == file.read_bytes()


def test_the_tools_limits_are_the_gateways():
    for name in (
        "IMAGES_MAX",
        "CAPTION_MAX_CHARS",
        "SOURCE_MAX_BYTES",
        "SOURCES_MAX_BYTES",
        "SOURCE_PIXELS_MAX",
    ):
        assert getattr(tool, name) == getattr(images, name)


# ── kept with the card, and cleared with it ──


@pytest.mark.asyncio
async def test_a_cards_pictures_are_for_the_owner_and_go_when_it_is_withdrawn(
    env, bot_session  # noqa: F811
):
    state, _slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    store = state._decision_card_store
    async with TestClient(TestServer(app)) as client:
        opened = await client.post("/api/agent-decision/open", json=_sent(_png()), headers=_bot())
        assert opened.status == 200, await opened.text()
        cid = (await opened.json())["card_id"]
        (card,) = (await (await client.get("/api/decision-cards")).json())["cards"]
        (image,) = card["images"]
        assert (image["width"], image["height"]) == (60, 40)
        assert _on_disk(store) == [image["file"]]
        if platform_compat.IS_POSIX:  # Windows has no such bits: the data home's own rule covers it
            assert (store.pictures.folder / image["file"]).stat().st_mode & 0o777 == 0o600
        at = f"/api/decision-cards/{cid}/picture/"
        got = await client.get(at + image["file"])
        assert got.status == 200 and got.content_type == "image/webp"
        assert got.headers["X-Content-Type-Options"] == "nosniff"
        for name in ("0" * 32 + ".webp", "..%2Fdecision_cards.json", "decision_cards.json"):
            assert (await client.get(at + name)).status == 404
        other = f"/api/decision-cards/{'0' * 32}/picture/{image['file']}"
        assert (await client.get(other)).status == 404
        gone = await client.post(f"/api/agent-decision/{cid}/withdraw", json={}, headers=_bot())
        assert gone.status == 200 and _on_disk(store) == []
        assert (await client.get(at + image["file"])).status == 404


@pytest.mark.asyncio
async def test_a_stranger_gets_no_picture(env):  # noqa: F811
    from aiohttp import web

    state = env[0]
    app = web.Application()  # no owner sign-in on it
    app["state"] = state
    _add_routes(app)
    async with TestClient(TestServer(app)) as client:
        got = await client.get(f"/api/decision-cards/{'a' * 32}/picture/{'0' * 32}.webp")
        assert got.status == 403


async def _open_with(store, *pictures, slot="member-ada", card_id=None, **over):
    files: dict[str, bytes] = {}
    fields = decision_cards.validate_open(_sent(*pictures), files)
    async with store.pictures.holding(files, store.every_card):
        rec, _ = await store.open_saved(
            slot_key=slot,
            owner_kind="bot",
            owner_name="ada",
            session_key=f"dashboard:{slot}",
            fields=fields,
            card_id=card_id,
            **over,
        )
    return rec


@pytest.mark.asyncio
async def test_expiry_a_failed_open_and_a_start_leave_no_picture_behind(tmp_path, monkeypatch):
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    store = _store(tmp_path, clock)
    await store.warm()
    first = await _open_with(store, _png())
    await _open_with(store, (_png(), "Old"), (_png(colour="red"), "New"))
    assert len(_on_disk(store)) == 2  # the same picture on two cards is one file
    await store.withdraw_saved(first["card_id"], "member-ada")
    assert len(_on_disk(store)) == 2

    def full(*_):
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(decision_cards, "_write_locked", full)
        with pytest.raises(decision_cards.CardError):
            await _open_with(store, _png(colour="green"))
    assert len(_on_disk(store)) == 2

    # A stop between the picture and its card leaves a file no card names.
    (store.pictures.folder / ("0" * 32 + ".webp")).write_bytes(b"x")
    again = _store(tmp_path, clock)
    await again.warm()
    assert len(_on_disk(again)) == 2
    clock.advance(decision_cards.CARD_TTL_SECS + 1)
    async with again.changing():
        again._sweep()
        await again.flush()
    assert _on_disk(again) == []


@pytest.mark.asyncio
async def test_a_disk_that_fills_up_half_way_keeps_neither_picture(tmp_path, monkeypatch):
    from kiro_crew import atomic_write

    store, real, done = _store(tmp_path), atomic_write.atomic_write, []
    await store.warm()

    def second_fails(path, *args, **kwargs):
        if done:
            raise OSError("disk full")
        done.append(path)
        real(path, *args, **kwargs)

    with monkeypatch.context() as broken:
        broken.setattr(atomic_write, "atomic_write", second_fails)
        with pytest.raises(OSError):
            await _open_with(store, (_png(), "Old"), (_png(colour="red"), "New"))
    assert done and _on_disk(store) == []
    await _open_with(store, (_png(), "Old"), (_png(colour="red"), "New"))
    assert len(_on_disk(store)) == 2


@pytest.mark.asyncio
async def test_one_chats_pictures_have_a_limit_together(tmp_path, monkeypatch):
    store = _store(tmp_path)
    await store.warm()
    await _open_with(store, _png())
    monkeypatch.setattr(images, "CHAT_MAX_BYTES", 100)
    with pytest.raises(decision_cards.CardError) as refused:
        await _open_with(store, _png(colour="red"))
    assert refused.value.code == "decision_card_bot_limit" and len(_on_disk(store)) == 1
    await _open_with(store, _png(colour="red"), slot="member-bob")


# ── after the answer ──


@pytest.mark.asyncio
async def test_an_answered_cards_picture_stays_exactly_as_long_as_its_chat(
    env, bot_session  # noqa: F811
):
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    app.router.add_get("/api/chat/slots/{slot}/card-picture/{name}", api_chat_slot_card_picture)
    store, log = state._decision_card_store, state.conversation_log
    async with TestClient(TestServer(app)) as client:
        opened = await client.post("/api/agent-decision/open", json=_sent(_png()), headers=_bot())
        rec = store.get((await opened.json())["card_id"])
        name = rec["images"][0]["file"]
        sent = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "a"))
        assert sent.status == 200, await sent.text()
        async with store.changing():
            store.finish(rec["card_id"])
            await store.flush()
        assert _on_disk(store) == []
        face = slot.messages[-1]["meta"]["decisionCardFace"]
        assert face["images"] == rec["images"]
        at = f"/api/chat/slots/{slot.key}/card-picture/"
        assert (await client.get(at + name)).content_type == "image/webp"
        assert (await client.get(at + "0" * 32 + ".webp")).status == 404
        assert (await client.get(f"/api/chat/slots/member-bob/card-picture/{name}")).status == 404
        transcript = log._path(slot_history_key(slot))
        folder = attachments_dir(transcript.parent, transcript.stem)
        assert (folder / name).exists()
        log.delete_session(slot_history_key(slot))
        assert not folder.exists()


def _boom(*_args, **_kwargs):
    raise OSError("disk full")


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("chat_attachments.MAX_ATTACHMENT_BYTES_PER_SESSION", 1),
        ("dashboard.decision_card_images.store_card_picture", _boom),
    ],
)
@pytest.mark.asyncio
async def test_an_answer_goes_through_when_its_picture_cannot_be_kept(
    env, bot_session, monkeypatch, name, value  # noqa: F811
):
    state, slot, _, turns, _, app = env
    app.middlewares.append(bot_session)
    monkeypatch.setattr(f"kiro_crew.{name}", value)
    store = state._decision_card_store
    async with TestClient(TestServer(app)) as client:
        opened = await client.post("/api/agent-decision/open", json=_sent(_png()), headers=_bot())
        rec = store.get((await opened.json())["card_id"])
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec, "a"))).status == 200


@pytest.mark.asyncio
async def test_an_answers_picture_by_path_is_a_file_too(tmp_path):
    body = _sent(_png(), images=None)
    for answer, colour in zip(body["answers"], ("red", "blue")):
        answer["picture_data"] = base64.b64encode(_png(colour=colour)).decode()
    files: dict[str, bytes] = {}
    card = decision_cards.validate_open(body, files)
    refs = card["media"]["pictures"]
    assert {images.REF + name for name in files} == set(refs.values()) and len(files) == 2
    assert images.files_of(card) == set(files)
    # A Bot cannot name a kept file itself.
    body["answers"] = [{**a, "picture": refs["a"]} for a in _sent()["answers"]]
    with pytest.raises(decision_cards.CardError, match="picture"):
        decision_cards.validate_open(body)


@pytest.mark.asyncio
async def test_nothing_is_kept_for_a_chat_that_is_being_deleted(env):  # noqa: F811
    state, slot, *_ = env
    log, key = state.conversation_log, slot_history_key(slot)
    folder = state._decision_card_store.pictures.folder
    folder.mkdir()
    kept, *_size = images.fit(_png())
    name = "0" * 32 + ".webp"
    (folder / name).write_bytes(kept)
    path = log._path(key)
    assert path.exists()
    with log.delete_in_flight_window(key):
        await images.keep_in_chat(state, slot, folder, {"images": [{"file": name}]})
    assert not attachments_dir(path.parent, path.stem).exists()
    await images.keep_in_chat(state, slot, folder, {"images": [{"file": name}]})
    assert (attachments_dir(path.parent, path.stem) / name).exists()
    assert log.delete_session(key)
    await images.keep_in_chat(state, slot, folder, {"images": [{"file": name}]})
    assert not attachments_dir(path.parent, path.stem).exists()


@pytest.mark.asyncio
async def test_a_fork_has_its_own_copy_of_an_answered_cards_pictures(tmp_path):
    from chat_test_helpers import _make_app, _make_state

    state = _make_state(tmp_path)
    log, parent = state.conversation_log, state.get_or_create_slot("src")
    kept, *_size = images.fit(_png())
    shown, on_answer = "0" * 32 + ".webp", "1" * 32 + ".webp"
    face = {"images": [{"file": shown}], "media": {"pictures": {"a": images.REF + on_answer}}}
    parent.append("user", "Use it", "msg msg-u", meta={"decisionCardFace": face})
    parent.append("assistant", "Done", "msg msg-a")
    parent.drain()
    path = log._path(slot_history_key(parent))
    folder = attachments_dir(path.parent, path.stem)
    folder.mkdir(parents=True)
    for name in (shown, on_answer):
        (folder / name).write_bytes(kept)
    async with TestClient(TestServer(_make_app(state))) as client:
        forked = await client.post("/api/chat/slots/src/fork", json={})
        assert forked.status == 200, await forked.text()
        child = state._slots[(await forked.json())["key"]]
    path = log._path(slot_history_key(child))
    own = attachments_dir(path.parent, path.stem)
    assert {p.name for p in own.iterdir()} == {shown, on_answer}


@pytest.mark.asyncio
async def test_cards_wait_their_turn_to_have_pictures_unpacked(
    env, bot_session, monkeypatch  # noqa: F811
):
    state, *_, app = env
    app.middlewares.append(bot_session)
    real, inside, most, go = images.fit, [], [], threading.Event()

    def slow(*args):
        inside.append(1)
        most.append(len(inside))
        assert go.wait(default_timeout()), "the held picture was never let go"
        try:
            return real(*args)
        finally:
            inside.pop()

    monkeypatch.setattr(images, "fit", slow)
    async with TestClient(TestServer(app)) as client:

        async def opened(**over):
            sent = _sent(_png(), **over)
            reply = await client.post("/api/agent-decision/open", json=sent, headers=_bot())
            return reply.status, await reply.json()

        first = asyncio.create_task(opened())
        await async_wait_until(lambda: inside)
        with monkeypatch.context() as short:
            short.setattr(images, "TURN_SECS", 0)
            status, said = await opened(title="Late?")
        assert (status, said["code"]) == (503, "checkpoint_failed")
        assert "again" in said["error"] and "again" in tool._NEXT[said["code"]]
        second = asyncio.create_task(opened(title="Next?"))
        await until_parked(state._decision_card_store.pictures._reading)
        go.set()
        assert [(await t)[0] for t in (first, second)] == [200, 200]
        assert (await opened(title="Late?"))[0] == 200  # sent again, it opens
    assert most == [1, 1, 1]


@pytest.mark.asyncio
async def test_a_dropped_request_keeps_its_turn_until_its_picture_is_done(tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers.decision_cards import _checked_open

    store, inside, most, go = _store(tmp_path), [], [], threading.Event()
    real = images.fit

    def slow(*args):
        inside.append(1)
        most.append(len(inside))
        assert go.wait(default_timeout()), "the held picture was never let go"
        inside.pop()
        return real(*args)

    monkeypatch.setattr(images, "fit", slow)
    dropped = asyncio.create_task(_checked_open(store, _sent(_png()), {}))
    await async_wait_until(lambda: inside)
    dropped.cancel()
    following = asyncio.create_task(_checked_open(store, _sent(_png()), {}))
    await until_parked(store.pictures._reading)
    assert most == [1]
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await dropped
    assert (await following)["images"] and most == [1, 1]

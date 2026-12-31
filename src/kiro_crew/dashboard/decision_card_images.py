"""The real pictures a decision card shows: checked, kept as files, and cleared.

A Bot names a picture by its path. Its own tool process reads the file
(``mcp_mate_decision_cards``), so nothing here opens a path a Bot wrote: the open request
brings the bytes, and :func:`take` treats them as untrusted. Each is told by its first bytes,
bounded in bytes and in pixels before it is unpacked, turned as its camera says, flattened on
white and written again as a WebP. So no place, name or other data in the file travels on.

**Where they are.** ``decision-cards/pictures`` under the data home, one file per picture, named
by its content. The card's record holds the names only. :class:`Pictures` removes a file once no
card names it: after an answer, a withdrawal, a replaced draft, an expiry or an open that failed,
and at the first read after a start.

**After an answer.** The files the answered card shows are copied into its chat's attachments
directory (:func:`keep_in_chat`), which is deleted with the chat. So an answered card shows its
pictures exactly as long as the chat is kept.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import io
import logging
import math
import re
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread
from kiro_crew.dashboard.decision_card_page import PageFault

logger = logging.getLogger(__name__)

#: Proposals, all of them. Pictures in one card's ``images``.
IMAGES_MAX = 4
#: Display units of a caption: one line under a picture half a phone wide.
CAPTION_MAX_CHARS = 24
#: One file as the Bot's tool reads it, and all of one card's together.
SOURCE_MAX_BYTES = 15 * 1024 * 1024
SOURCES_MAX_BYTES = 20 * 1024 * 1024
#: The most pixels unpacked: twice a 4K screen. Measured, one of this many takes up to about
#: 370 MB for a moment as a WebP and 200 as any other kind, and one is unpacked at a time.
SOURCE_PIXELS_MAX = 16_000_000
#: Seconds an open waits for the pictures of other cards before it is refused, to be sent again.
#: Well inside the Bot's own wait (``mcp_mate_decision_cards.PICTURES_TIMEOUT``).
TURN_SECS = 30.0
#: What is kept: enough to read a long screenshot, and an answer's small picture.
KEPT_PIXELS_MAX = 6_000_000
ANSWER_PIXELS_MAX = 1_000_000
KEPT_EDGE_MAX = 8_000
KEPT_MAX_BYTES = 4 * 1024 * 1024
#: One chat's open cards' files together, so one Bot cannot fill the disk.
CHAT_MAX_BYTES = 100 * 1024 * 1024

FOLDER = "pictures"
#: How an answer's ``picture`` names a file, where one drawn in the card is a ``data:`` URL.
REF = "file:"
_NAME = re.compile(r"[0-9a-f]{32}\.webp")
#: How a camera held (EXIF orientation) is undone: Pillow's ``Transpose`` numbers.
_TURNS = {2: 0, 3: 3, 4: 1, 5: 5, 6: 4, 7: 6, 8: 2}
#: A phone's many-in-one JPEG ("MPO") opens as a JPEG. Naming a format that Pillow has no opener
#: for fails every picture whose own format comes after it.
_FORMATS = ("PNG", "JPEG", "WEBP", "GIF", "BMP")


def valid_name(name: object) -> bool:
    return isinstance(name, str) and _NAME.fullmatch(name) is not None


@dataclass
class Taken:
    """An open's pictures: what its record says of them, and the files to keep."""

    images: list[dict[str, Any]] = field(default_factory=list)
    #: By the answer's place in the request: its id is not checked yet.
    pictures: dict[int, str] = field(default_factory=dict)
    files: dict[str, bytes] = field(default_factory=dict)


def fit(raw: bytes, pixels_max: int = KEPT_PIXELS_MAX) -> tuple[bytes, int, int]:
    """*raw* as the WebP that is kept, with its width and height. Blocking, and seconds of CPU
    for a large one. :class:`PageFault` says what is wrong, to go after the picture's name."""
    from kiro_crew.imaging import _pil
    from kiro_crew.messaging.raster import SNIFF_BYTES, sniff_raster_mime

    if len(raw) > SOURCE_MAX_BYTES:
        raise PageFault(f"is over {SOURCE_MAX_BYTES // 1024**2} MB. Make it smaller")
    if sniff_raster_mime(raw[:SNIFF_BYTES]) is None:
        raise PageFault("is no picture: send a PNG, JPEG, WebP or GIF file (save an SVG as PNG)")
    pil = _pil()
    if pil is None:
        raise PageFault("cannot be read here: this gateway has no image library")
    image_mod, _ops = pil
    try:
        with image_mod.open(io.BytesIO(raw), formats=_FORMATS) as opened:
            width, height = opened.size
            if width * height > SOURCE_PIXELS_MAX:
                less = math.sqrt(SOURCE_PIXELS_MAX / (width * height))
                fits = f"{max(1, int(width * less))} x {max(1, int(height * less))}"
                raise PageFault(
                    f"is {width} x {height}, over {SOURCE_PIXELS_MAX // 10**6} million pixels. "
                    f"Shrink it first, to {fits} or less, and send the smaller file"
                )
            turn = opened.getexif().get(0x0112)
            scale = min(
                1.0, math.sqrt(pixels_max / (width * height)), KEPT_EDGE_MAX / max(width, height)
            )
            size = (max(1, int(width * scale)), max(1, int(height * scale)))
            opened.draft("RGB", size)  # a JPEG only
            opened.load()
            image: Any = opened
            if image.mode.startswith("I"):
                # 16 bits of grey: a plain conversion cuts everything over 255 to white.
                image = image.convert("I").point(lambda v: v * (1 / 257)).convert("L")
            clear = image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info
            if image.mode not in ("RGB", "RGBA", "L", "LA"):
                image = image.convert("RGBA" if clear else "RGB")
            # Shrunk before anything else is made of it: at full size each copy is 160 MB.
            image = image.resize(size, image_mod.LANCZOS) if size != image.size else image.copy()
        if clear:
            # Ink on nothing would vanish on a dark card, and in the dark viewer.
            over = image.convert("RGBA")
            image = image_mod.new("RGB", over.size, "white")
            image.paste(over, mask=over.getchannel("A"))
        image = image.convert("RGB")
        if turn in _TURNS:
            image = image.transpose(_TURNS[turn])
        image.info = {}
        for quality, less in ((90, 1.0), (75, 1.0), (75, 0.7)):
            size = (max(1, int(image.width * less)), max(1, int(image.height * less)))
            kept = image if less == 1.0 else image.resize(size, image_mod.LANCZOS)
            out = io.BytesIO()
            kept.save(out, format="WEBP", quality=quality, method=2)
            if out.tell() <= KEPT_MAX_BYTES:
                return out.getvalue(), kept.width, kept.height
    except PageFault:
        raise
    except image_mod.DecompressionBombError:  # far over: refused before its size is given
        raise PageFault(
            f"is far over {SOURCE_PIXELS_MAX // 10**6} million pixels. Shrink it first, to "
            "4000 x 4000 or less, and send the smaller file"
        ) from None
    except Exception as exc:  # a decoder raises many kinds on a broken file
        logger.info("decision card: a picture could not be read: %s", type(exc).__name__)
        raise PageFault("is broken or cut short, so it cannot be drawn") from None
    raise PageFault("is too detailed to keep. Make it smaller")


def _decoded(data: object) -> bytes:
    if not isinstance(data, str):
        raise PageFault("came without its bytes: name the file by its path in the tool call")
    if len(data) > (SOURCE_MAX_BYTES + 2) * 4 // 3 + 4:
        raise PageFault(f"is over {SOURCE_MAX_BYTES // 1024**2} MB. Make it smaller")
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise PageFault("came as bytes that cannot be read") from None


def brings_files(body: dict[str, Any]) -> bool:
    """Whether :func:`take` has a picture to unpack: seconds of CPU, for the image threads."""
    answers = body.get("answers")
    return body.get("images") is not None or (
        isinstance(answers, list)
        and any(isinstance(a, dict) and "picture_data" in a for a in answers)
    )


def take(body: dict[str, Any], clean: Callable[[Any, str, int, bool], str]) -> Taken:
    """The pictures of an open request. *clean* is the caller's check of a Bot's short text.

    Raises :class:`PageFault` with the whole message. Blocking, as :func:`fit`.
    """
    taken, total = Taken(), 0

    def keep(where: str, data: object, pixels_max: int) -> tuple[str, int, int]:
        nonlocal total
        try:
            raw = _decoded(data)
            total += len(raw)
            if total > SOURCES_MAX_BYTES:
                raise PageFault(
                    f"takes the card's pictures over {SOURCES_MAX_BYTES // 1024**2} MB together. "
                    "Make them smaller"
                )
            kept, width, height = fit(raw, pixels_max)
        except PageFault as exc:
            raise PageFault(f"{where} {exc}") from None
        name = hashlib.sha256(kept).hexdigest()[:32] + ".webp"
        taken.files[name] = kept
        return name, width, height

    images = body.get("images")
    if images is not None:
        if not isinstance(images, list) or not 1 <= len(images) <= IMAGES_MAX:
            raise PageFault(f"images must be a list of 1 to {IMAGES_MAX} pictures")
        for i, image in enumerate(images):
            if not isinstance(image, dict):
                raise PageFault(f"images[{i}] must be an object with a path")
            caption = clean(
                image.get("caption") or "",
                f"images[{i}].caption",
                CAPTION_MAX_CHARS,
                len(images) > 1,
            )
            name, width, height = keep(f"images[{i}]", image.get("data"), KEPT_PIXELS_MAX)
            taken.images.append({"file": name, "width": width, "height": height})
            if caption:
                taken.images[-1]["caption"] = caption
    answers = body.get("answers")
    for i, answer in enumerate(answers if isinstance(answers, list) else ()):
        # No more than a card can have: the rest is refused by the card's own check.
        if i < IMAGES_MAX and isinstance(answer, dict) and "picture_data" in answer:
            where = f"answers[{i}].picture"
            taken.pictures[i] = REF + keep(where, answer["picture_data"], ANSWER_PIXELS_MAX)[0]
    return taken


def files_of(card: dict[str, Any]) -> set[str]:
    """The files *card* (a record, or an answered card's face) names."""
    images, media = card.get("images"), card.get("media")
    images = images if isinstance(images, list) else []
    pictures = media.get("pictures") if isinstance(media, dict) else None
    named = [i.get("file") for i in images if isinstance(i, dict)]
    if isinstance(pictures, dict):
        named += [
            p[len(REF) :] for p in pictures.values() if isinstance(p, str) and p.startswith(REF)
        ]
    return {name for name in named if isinstance(name, str) and valid_name(name)}


class Pictures:
    """The files of the open cards of the store beside *store*."""

    def __init__(self, store: Path | None) -> None:
        self.folder = store.parent / FOLDER if store is not None else None
        self._sizes: dict[str, int] = {}
        #: Files of opens still being saved, which no card names yet.
        self._held: Counter[str] = Counter()
        self._lock = asyncio.Lock()
        self._reading = asyncio.Lock()

    @contextlib.asynccontextmanager
    async def turn(self) -> AsyncIterator[None]:
        """One card's pictures are unpacked at a time, for the gateway's memory. The others wait
        here, on no thread; ``TimeoutError`` after :data:`TURN_SECS`."""
        await asyncio.wait_for(self._reading.acquire(), TURN_SECS)
        try:
            yield
        finally:
            self._reading.release()

    def found(self) -> dict[str, int]:
        """The files on disk, by size. Blocking."""
        if self.folder is None:
            return {}
        try:
            return {p.name: p.lstat().st_size for p in self.folder.iterdir() if valid_name(p.name)}
        except FileNotFoundError:
            return {}

    def loaded(self, sizes: dict[str, int]) -> None:
        self._sizes = sizes

    def size(self, names: Iterable[str]) -> int:
        return sum(self._sizes.get(name, 0) for name in names)

    @contextlib.asynccontextmanager
    async def holding(
        self, files: dict[str, bytes], cards: Callable[[], Iterable[dict[str, Any]]]
    ) -> AsyncIterator[None]:
        """*files* on disk while a card that names them is saved. One that no card of *cards*
        names afterwards goes again. ``OSError`` when they cannot be written."""
        self._held.update(files.keys())
        try:
            if files:
                async with self._lock:
                    new = {n: data for n, data in files.items() if n not in self._sizes}
                    try:
                        await drained_to_thread(self._write, new)
                    except BaseException:
                        # Some may be there: a full disk, or a request that was dropped.
                        await drained_to_thread(self._remove, list(new))
                        raise
                    self._sizes.update({n: len(data) for n, data in new.items()})
            yield
        finally:
            # Not ``subtract``, which keeps a name at zero for good.
            self._held -= Counter(files.keys())
            if files:
                await self.clear(cards)

    def _write(self, files: dict[str, bytes]) -> None:
        from kiro_crew.atomic_write import atomic_write
        from kiro_crew.owner_only_files import mkdirs_owner_only

        if self.folder is None:
            return
        mkdirs_owner_only(self.folder)
        for name, data in files.items():
            atomic_write(self.folder / name, data, mode=0o600)

    async def clear(self, cards: Callable[[], Iterable[dict[str, Any]]]) -> None:
        """Remove the files that no card of *cards* names. Never raises: one that cannot be
        removed is tried again at the next change."""
        if not self._sizes:
            return
        async with self._lock:
            used = {name for card in cards() for name in files_of(card)}
            unused = [n for n in self._sizes if n not in used and self._held[n] <= 0]
            if not unused:
                return
            # Forgotten first: a name still here without its file would never be written again.
            sizes = {name: self._sizes.pop(name) for name in unused}
            gone = await drained_to_thread(self._remove, unused)
            self._sizes.update({n: size for n, size in sizes.items() if n not in gone})

    def _remove(self, names: list[str]) -> list[str]:
        gone = []
        for name in names if self.folder is not None else ():
            try:
                (self.folder / name).unlink(missing_ok=True)  # type: ignore[operator]
                gone.append(name)
            except OSError:
                logger.warning("decision card picture %s could not be removed", name)
        return gone


def inline(card: dict[str, Any], files: dict[str, bytes]) -> dict[str, Any]:
    """*card* with its answers' pictures that name one of *files* as ``data:`` URLs, for a page
    that can load nothing."""
    media = card.get("media") or {}
    held = {REF + name: raw for name, raw in files.items()}
    pictures = {
        answer: "data:image/webp;base64," + base64.b64encode(held[p]).decode() if p in held else p
        for answer, p in (media.get("pictures") or {}).items()
    }
    return {**card, "media": {**media, "pictures": pictures}} if pictures else card


async def keep_in_chat(state: Any, slot: Any, folder: Path | None, face: dict[str, Any]) -> None:
    """Copy the files *face* shows from *folder* into the attachments of the chat *slot*.

    An answer is worth more than its picture: a copy that fails is logged, and the card then
    says that its picture is gone.
    """
    names, log = files_of(face), getattr(state, "conversation_log", None)
    if not names or folder is None or log is None:
        return
    from kiro_crew.dashboard.chat_utils import slot_history_key

    try:
        await drained_to_thread(_copy, log, slot_history_key(slot), [folder], names, True)
    except OSError:
        logger.warning("decision card pictures were not kept with their chat", exc_info=True)


def _copy(
    log: Any, key: str, folders: list[Path], names: Iterable[str], saved: bool = False
) -> None:
    """Copy *names* from *folders* into the attachments of the chat *key*. Blocking.

    Under *key*'s lock, which its delete takes the attachments away under; nothing is stored
    while a delete of it is in flight, or the pictures would outlive the chat.
    *saved* says the chat has a transcript, so one without was deleted a moment ago. A new fork's
    may not be written yet.
    """
    transcript = log._path(key)
    with log._locked(key):
        if log.delete_in_flight(key) or (saved and not transcript.exists()):
            return
        for name in names:
            data = next((d for folder in folders if (d := _read(folder, name)) is not None), None)
            if data is None or not store_card_picture(
                name, data, sessions_dir=transcript.parent, stem=transcript.stem
            ):
                logger.warning("decision card picture %s was not kept with its chat", name)


def store_card_picture(name: str, data: bytes, *, sessions_dir: Path, stem: str) -> bool:
    """Keep *data*, a picture of a decision card answered in this chat, as *name*.

    *name* is the gateway's own, made from the content (:func:`fit`), so one already stored
    holds these bytes. False when the session is at its ceiling. ``OSError`` when it cannot be
    written. It is here and not in ``chat_attachments``, which every helper server loads.
    """
    from kiro_crew import chat_attachments
    from kiro_crew.atomic_write import atomic_write
    from kiro_crew.owner_only_files import mkdirs_owner_only

    target_dir = chat_attachments.attachments_dir(sessions_dir, stem)
    dest = target_dir / name
    if dest.exists():
        return True
    room = chat_attachments.MAX_ATTACHMENT_BYTES_PER_SESSION
    if len(data) > room - chat_attachments._stored_bytes(target_dir):
        chat_attachments._report_full(target_dir)
        return False
    mkdirs_owner_only(target_dir)
    atomic_write(dest, data, mode=0o600)
    return True


def carry_to_fork(log: Any, key: str, source_key: str, faces: list[dict[str, Any]]) -> None:
    """Give the chat *key* its own copy of the pictures *faces* show: the answered cards it
    copied from *source_key*, which it outlives. Blocking; a failure is logged."""
    from kiro_crew.chat_attachments import attachments_dir

    names = {name for face in faces for name in files_of(face)}
    if not names:
        return
    paths = [log._path(k) for k in dict.fromkeys((source_key, *log.chained_keys(source_key)))]
    try:
        _copy(log, key, [attachments_dir(p.parent, p.stem) for p in paths], names)
    except OSError:
        logger.warning("decision card pictures were not carried to a fork", exc_info=True)


def _read(folder: Path, name: str) -> bytes | None:
    from kiro_crew.jsonl_util import open_regular_nofollow

    if not valid_name(name):
        return None
    try:
        with open_regular_nofollow(folder / name, max_bytes=KEPT_MAX_BYTES) as fh:
            return fh.read()
    except OSError:
        return None


async def reply(folder: Path | None, name: str) -> web.Response:
    """The picture *name* of *folder* as a response. The caller has checked who asks."""
    data = await asyncio.to_thread(_read, folder, name) if folder is not None else None
    if data is None:
        return web.json_response(
            {"error": "no such picture", "code": "decision_card_not_found"}, status=404
        )
    return web.Response(
        body=data,
        content_type="image/webp",
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )

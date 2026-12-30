"""On an event loop, a whole text over ``redaction._DECODED_TEXT_MAX`` is read as written
only, as main reads it.

The decoded reading (``readings.json_reading``) costs several times the reading as written,
and many callers redact a whole text while the gateway's event loop waits. Off a loop (a
worker thread, a process with none) a text is read both ways at any size. A stream's
window, and each read of its buffer that places a cut, is read decoded at any length, so
the windows of one value are read alike. A file diff decides once for both sides, by the
larger one's length, on any thread, before either is read. Where one call masks and another
compares or cuts by that mask, the two read alike on and off a loop, or the second refuses.
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

import pytest

from kiro_crew.dashboard.file_diff import redact_stream
from kiro_crew.security import redaction, text_redaction
from kiro_crew.security.redaction import redact_credentials
from kiro_crew.security.redaction_structured import engine
from kiro_crew.security.text_redaction import StreamRedactor, redact
from kiro_crew.testing.synthetic_credentials import ALNUM, synth

#: Plain ASCII JSON three strings deep: every quote but the outer ones escaped.
_NESTED = (
    '{"m": "{\\"log\\": \\"{\\\\\\"api_key\\\\\\": \\\\\\"k9Fz2Lq8Rt0\\\\\\", '
    '\\\\\\"u\\\\\\": \\\\\\"x\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\"y\\\\\\"}\\"}"}\n'
)


def _filled(n: int) -> str:
    return (_NESTED * (n // len(_NESTED) + 1))[:n]


_T = TypeVar("_T")


def _on_loop(call: Callable[[], _T]) -> _T:
    """``call()`` from a coroutine: on a thread that runs an event loop. A test function
    itself runs on a thread that runs none."""

    async def on_loop() -> _T:
        return call()

    return asyncio.run(on_loop())


@pytest.fixture
def bound() -> int:
    """The bound, read when a test runs (``redaction._DECODED_TEXT_MAX``)."""
    return redaction._DECODED_TEXT_MAX


@pytest.fixture
def scanned(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The characters handed to ``engine._scan`` so far, in its one element."""
    seen = [0]
    real = engine._scan

    def counting(text: str, *args: object, **kwargs: object) -> object:
        seen[0] += len(text)
        return real(text, *args, **kwargs)

    monkeypatch.setattr(engine, "_scan", counting)
    return seen


def test_a_whole_text_over_the_bound_is_scanned_once_on_a_loop(
    scanned: list[int], bound: int
) -> None:
    for n in (bound, bound + 1, 4 * bound):
        text = _filled(n)
        scanned[0] = 0
        _on_loop(lambda: redact_credentials(text))
        if n > bound:
            assert scanned[0] == len(text), n
        else:
            assert scanned[0] > len(text), "the decoded reading did not run below the bound"


def test_a_whole_text_off_a_loop_is_read_decoded_at_any_size(
    scanned: list[int], bound: int
) -> None:
    token = "hf_" + synth(34, ALNUM, 7)
    text = _filled(bound) + "\n" + json.dumps({"out": "ok\n" + token}) + "\n"

    assert token not in asyncio.run(asyncio.to_thread(redact, text))
    scanned[0] = 0
    assert token not in redact(text)
    assert scanned[0] > len(text)
    assert token in _on_loop(lambda: redact(text)), "read as main reads it on a loop"


_SECRETS = [synth(24, ALNUM, 1), synth(20, ALNUM, 2), synth(40, ALNUM, 3)]


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        (json.dumps({"api_key": _SECRETS[0]}), _SECRETS[0]),
        ("password=" + _SECRETS[1], _SECRETS[1]),
        ("Authorization: Bearer " + _SECRETS[2], _SECRETS[2]),
    ],
    ids=["json-member", "labelled", "bearer"],
)
@pytest.mark.parametrize("at", ["start", "middle", "end"])
def test_a_credential_main_masks_is_masked_above_the_bound(
    line: str, secret: str, at: str, bound: int
) -> None:
    pad = _filled(bound)
    text = {
        "start": line + "\n" + pad,
        "middle": pad[: len(pad) // 2] + "\n" + line + "\n" + pad[len(pad) // 2 :],
        "end": pad + "\n" + line,
    }[at]
    stream = StreamRedactor()
    for name, out in (
        ("whole", _on_loop(lambda: redact(text))),
        ("one chunk", _on_loop(lambda: stream.feed(text) + stream.flush())),
    ):
        assert secret not in out, name


def test_a_stream_places_its_cut_by_its_window_s_reading_above_the_bound(bound: int) -> None:
    # A value only the decoded reading masks: the window masks it, so the cut keeps it whole.
    token = "hf_" + synth(34, ALNUM, 4)
    buf = _filled(bound) + "\n" + json.dumps({"out": "ok\n" + token}) + "\n"
    at = buf.index(token)
    assert any(start <= at < end for start, end in text_redaction._batch_spans(buf))


def test_a_joined_read_checks_its_window_as_a_stream_window_above_the_bound(bound: int) -> None:
    # Two reads with different cuts: the window up to the lower one is read again by the
    # plan, as the stream reads its window, so a value only the decoded reading masks is
    # masked there and the cut does not move back to it (``compat._join``).
    from kiro_crew.security.redaction_structured import compat

    token = "hf_" + synth(34, ALNUM, 6)
    buf = _filled(bound) + "\n" + json.dumps({"out": "ok\n" + token}) + "\n"
    at = buf.index(token)
    raw = compat.StreamRead(len(buf))
    view = compat.StreamRead(len(buf) - 1, secrets=((at, at + len(token)),))

    joined = compat._join("", buf, 0, "", raw, view, lambda offset: offset)

    assert joined.cut == len(buf) - 1


def test_a_file_diff_side_over_the_bound_does_main_s_work(
    tmp_path: Path, scanned: list[int], bound: int
) -> None:
    from kiro_crew.security.redaction_structured.readings import escapes_as_written

    src, dst = tmp_path / "side.txt", tmp_path / "side.out"

    def work(n: int, as_written: bool) -> int:
        src.write_bytes(_filled(n).encode("utf-8"))  # no newline translation
        scanned[0] = 0
        with escapes_as_written() if as_written else redact_stream.reading([src]):
            redact_stream.redact_file(
                src, dst, redact, deadline=math.inf  # flake-ok: an infinite deadline, never a wait
            )
        return scanned[0]

    assert work(bound + 1, False) == work(bound + 1, True)
    assert _on_loop(lambda: work(bound + 1, False)) == work(bound + 1, False), "threads apart"
    assert work(bound, False) > work(bound, True), "the decoded reading did not run below the bound"


def test_a_file_diff_side_is_read_as_a_whole_text_of_as_many_characters(
    tmp_path: Path, bound: int
) -> None:
    # Over the bound in bytes, not in characters: read decoded, as a whole text that long is.
    token = "hf_" + synth(34, ALNUM, 5)
    line = json.dumps({"msg": "\u4e2d\u6587" * 40}, ensure_ascii=False) + "\n"
    text = line * (bound // 2 // len(line)) + json.dumps({"out": "ok\n" + token}) + "\n"
    assert len(text) <= bound < len(text.encode())
    src, dst = tmp_path / "side.txt", tmp_path / "side.out"
    src.write_bytes(text.encode("utf-8"))  # no newline translation

    with redact_stream.reading([src]):
        redact_stream.redact_file(
            src, dst, redact, deadline=math.inf  # flake-ok: an infinite deadline, never a wait
        )

    out = dst.read_text(encoding="utf-8")
    assert token not in out
    assert out == redact(text)


# The pairs where one call masks and another cuts, compares or restores by that mask.


@pytest.mark.parametrize(
    "value", ["hf_" + synth(34, ALNUM, 8), synth(24, ALNUM, 9)], ids=["token", "keyed"]
)
def test_a_cut_and_the_gate_s_scan_of_it_read_alike_on_and_off_a_loop(
    value: str, bound: int
) -> None:
    # Both read as written only, so a cut made on a loop is the one made in a thread, and
    # the gate's verdict on it is the same in either.
    from kiro_crew.credential_cut import cut_head
    from kiro_crew.decisions.gate import _text_scrub_reason

    text = _filled(bound) + "\n" + json.dumps({"out": "ok\n" + value, "api_key": value}) + "\n"
    for at in (text.index(value) + 10, text.rindex(value) + 10):
        cut = _on_loop(lambda: cut_head(text, at))
        assert cut == cut_head(text, at)
        assert _on_loop(lambda: _text_scrub_reason(cut)) == _text_scrub_reason(cut)


def test_a_canvas_save_restores_what_its_masked_read_hid_or_refuses_over_the_bound(
    bound: int,
) -> None:
    # The read (``_serialize``) and the save's merge (``restore_masked_values``) both run
    # in a worker thread, so they read a canvas over the bound alike and the save puts the
    # hidden value back. A merge on a loop reads it as written: it refuses, and stores no
    # placeholder; a read on a loop hides nothing, and the save keeps the value as shown.
    from kiro_crew.dashboard.artifact_masked_merge import MaskedMergeError, restore_masked_values
    from kiro_crew.dashboard.handlers.artifacts_parts.record_serialization import _redact_text

    token = "hf_" + synth(34, ALNUM, 10)
    stored = json.dumps(
        {"nodes": [{"id": "n1", "text": "ok\n" + token}, {"id": "n2", "text": "x" * bound}]}
    )

    def edited(read: str) -> str:
        doc = json.loads(read)
        doc["nodes"][1]["text"] = "y" + doc["nodes"][1]["text"]
        return json.dumps(doc)

    def saved(read_on_loop: bool, merge_on_loop: bool) -> str:
        read = _on_loop(lambda: _redact_text(stored)) if read_on_loop else _redact_text(stored)
        incoming = edited(read)
        merge = lambda: restore_masked_values(stored, incoming, _redact_text)  # noqa: E731
        return _on_loop(merge) if merge_on_loop else merge()

    assert json.loads(saved(False, False)) == json.loads(edited(stored))
    with pytest.raises(MaskedMergeError):
        saved(False, True)
    assert json.loads(saved(True, False)) == json.loads(edited(stored))


@pytest.mark.parametrize("first_on_loop", [True, False], ids=["loop-first", "thread-first"])
def test_a_display_verdict_made_on_one_side_of_a_loop_is_not_served_on_the_other(
    first_on_loop: bool, bound: int
) -> None:
    # The display caches its verdicts by text: a queued prompt is rendered on the loop,
    # a slot's rows in a worker thread. Each side gets its own reading's verdict.
    from kiro_crew.dashboard import chat_utils

    token = "hf_" + synth(34, ALNUM, 11)
    text = _filled(bound) + "\n" + json.dumps({"out": "ok\n" + token}) + "\n"

    def shown(on_loop: bool) -> bool:
        render = lambda: chat_utils._redact_for_display(text)  # noqa: E731
        return token in (_on_loop(render) if on_loop else render())

    chat_utils._clear_display_redaction_cache()
    try:
        for on_loop in (first_on_loop, not first_on_loop, first_on_loop):
            assert shown(on_loop) is on_loop, on_loop
    finally:
        chat_utils._clear_display_redaction_cache()


@pytest.mark.parametrize("first_on_loop", [True, False], ids=["loop-first", "thread-first"])
def test_a_preview_made_on_one_side_of_a_loop_is_not_served_on_the_other(
    first_on_loop: bool, bound: int
) -> None:
    # A slots broadcast previews each tab's last message by the string object itself; a
    # preview made on the loop is not served to a worker thread, nor the other way round.
    from kiro_crew.dashboard import chat_utils

    token = "hf_" + synth(34, ALNUM, 12)
    text = json.dumps({"out": "ok\n" + token}) + "\n" + _filled(bound) + "\n"

    def shown(on_loop: bool) -> bool:
        preview = lambda: chat_utils._redacted_preview(text, 200)  # noqa: E731
        return token in (_on_loop(preview) if on_loop else preview())

    chat_utils._clear_display_redaction_cache()
    try:
        for on_loop in (first_on_loop, not first_on_loop, first_on_loop):
            assert shown(on_loop) is on_loop, on_loop
    finally:
        chat_utils._clear_display_redaction_cache()


@pytest.mark.parametrize(
    "over, plain_first, in_url",
    [(False, False, False), (True, False, False), (True, True, False), (True, False, True)],
    ids=["under", "over-escaped-first", "over-plain-first", "over-url-first"],
)
def test_a_row_its_save_masks_again_keeps_the_records_before_its_first_new_tag(
    bound: int, over: bool, plain_first: bool, in_url: bool
) -> None:
    # The turn masks a segment on the loop and keeps one record per tag, by its
    # ordinal; the save masks the row again in its worker (this test's thread),
    # where a text past the bound also reads decoded and can gain a tag. A record
    # of a tag before the first one the save adds keeps its ordinal; the rest go. The
    # save's URL pass masks a value inside a URL by the same reading, before the rest.
    from kiro_crew.dashboard.chat_persistence import _build_message_entry_uncached
    from kiro_crew.security.credential_sources import credential_records
    from kiro_crew.security.redaction import redact_credentials_with_records

    escaped = "hf_" + synth(34, ALNUM, 14)
    plain = "hf_" + synth(34, ALNUM, 15)
    lead = "https://example.com/p?x=1\n" if in_url else "ok\n"
    lines = [json.dumps({"out": lead + escaped}), f"key: {plain}"]
    text = "\n".join(lines[::-1] if plain_first else lines) + "\n"
    if over:
        text += "ok\n" * (bound // 3 + 1)
    masked, _, matches = _on_loop(lambda: redact_credentials_with_records(text))
    records = credential_records(matches, None)
    assert plain not in masked and (escaped in masked) is over
    kept = records if not over or plain_first else None
    assert not plain_first or [r["ordinal"] for r in records] == [0]

    entry = _build_message_entry_uncached(
        {
            "role": "assistant",
            "content": masked,
            "meta": {"redactions": records},
            "variants": [{"content": masked, "redactions": records}],
        }
    )

    assert entry is not None and escaped not in entry["content"]
    assert entry.get("meta", {}).get("redactions") == kept
    assert entry["variants"][0].get("redactions") == kept

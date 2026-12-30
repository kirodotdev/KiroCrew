"""Each slot's memo of the texts its saves masked (``slot_persistence.save_mask_memo``).

What must hold, and what each test here catches when it breaks:

  same bytes    -- a save through the memo writes the transcript a save without it
                   writes, on a wide made-up corpus, and so does the next save, which
                   reads the memo.
  no repeat     -- a save of an unchanged window masks nothing, even when the shared
                   entry cache holds none of its rows; a row changed in place masks
                   that row's text only.
  the key       -- a hit never serves a text masked under other inputs: the setting
                   turned on again, ``always_scan`` inside a seam that stands down,
                   the event loop, the token-parameter, JSON and escaped-quote
                   readings, the token prefix set.
  what is kept  -- a pass that failed closed or spanned a setting change is not kept;
                   the memo keeps two saves' texts and no raw text; an append keeps
                   nothing.

Masked work is counted in calls and bytes handed to the credential pass, never in time.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from chat_test_helpers import _make_state
from redaction_structured_cases import jwt

from kiro_crew import redaction_seams
from kiro_crew.dashboard import chat_persistence, save_mask_memo
from kiro_crew.dashboard.slot_persistence import message_entries
from kiro_crew.security import redaction, redaction_switch
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN, github_classic

SECRET = github_classic(seed=171)
OTHER = github_classic(seed=172)


def _corpus() -> list[tuple[str, str, dict]]:
    """``(role, content, extra row fields)``: prose, code, CJK, JSON with escapes, a
    URL with a credential, base64, a row over the entry cache's per-entry bound, and
    secrets in content, variants and meta."""
    big = "\n".join(f"line {i}: build step {i} ok, path /src/mod_{i}.py" for i in range(9000))
    return [
        ("assistant", "Plain prose with no secret in it at all.", {}),
        ("user", f"typed by hand {SECRET}", {}),
        ("assistant", f"the key is {SECRET} keep it safe", {}),
        ("tool", "def f(x):\n    return {'id': 'abc', 'n': x}\n", {}),
        ("tool", json.dumps({"out": f'say "hi"\n\tthen {OTHER}', "n": 3}), {}),
        ("assistant", "中文的段落，没有任何秘密。日本語も少し。", {}),
        ("tool", f"curl https://api.example.com/v1?token={SECRET}&page=2", {}),
        ("tool", "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo=\n" * 40, {}),
        ("system", f"auth Bearer {jwt()}", {"cls": "msg"}),
        ("tool", f"slack {SAMPLE_SLACK_BOT_TOKEN}", {"meta": {"mid": "m-9", "note": f"t {OTHER}"}}),
        (
            "assistant",
            "with variants",
            {
                "variants": [{"content": f"v1 {SECRET}"}, {"content": "v2 clean"}],
                "variant_idx": 0,
            },
        ),
        ("tool", big + f"\nend {OTHER}", {}),
    ]


def _slot_with(state, rows):
    slot = state.get_or_create_slot("s1")
    for role, content, extra in rows:
        slot.append(role, content)
        slot.messages[-1].update(extra)
    slot.drain()
    return slot


def _transcript(tmp_path: Path) -> bytes:
    """The saved message lines; the first line is the session's metadata, which carries
    the save's own times and counters."""
    files = [p for p in tmp_path.rglob("*.jsonl") if "archive" not in p.parts]
    assert len(files) == 1, files
    lines = files[0].read_bytes().splitlines(keepends=True)
    assert b'"_type"' in lines[0]
    return b"".join(lines[1:])


@pytest.fixture()
def counted(monkeypatch: pytest.MonkeyPatch):
    """Every text the save hands the credential pass, in order."""
    seen: list[str] = []
    real = chat_persistence.redact_credentials

    def counting(text, *args, **kwargs):
        seen.append(text)
        return real(text, *args, **kwargs)

    monkeypatch.setattr(chat_persistence, "redact_credentials", counting)
    return seen


@pytest.fixture()
def no_shared_cache(monkeypatch: pytest.MonkeyPatch):
    """The shared entry cache holds nothing, as when other chats' windows fill it."""
    monkeypatch.setattr(chat_persistence, "_entry_cache_bounds_cached", (0, 0))


def _save(state, slot) -> None:
    from kiro_crew.dashboard.chat import _save_slot_to_history

    assert _save_slot_to_history(state, slot, rewrite=True) is True


# ── same bytes ───────────────────────────────────────────────────────────────


def test_a_save_writes_the_same_bytes_with_and_without_the_memo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_shared_cache
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = _slot_with(state, _corpus())
    _save(state, slot)
    first = _transcript(tmp_path)
    _save(state, slot)  # served from the memo
    second = _transcript(tmp_path)
    with monkeypatch.context() as m:
        m.setattr(save_mask_memo, "mask", lambda text, passes: passes(text))
        _save(state, slot)  # every text through both passes again
    without = _transcript(tmp_path)

    assert first == without
    assert second == without
    # Only the user's own row may keep a secret as typed; every other copy is masked.
    assert first.count(SECRET.encode()) <= 1
    for secret in (OTHER, SAMPLE_SLACK_BOT_TOKEN):
        assert secret.encode() not in first


# ── no repeat ────────────────────────────────────────────────────────────────


def test_an_unchanged_window_masks_nothing_and_a_changed_row_masks_only_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, counted, no_shared_cache
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = _slot_with(state, _corpus())
    _save(state, slot)
    assert counted

    counted.clear()
    _save(state, slot)
    assert counted == []

    row = next(m for m in slot.messages if m.get("content", "").startswith("the key is"))
    row["content"] = f"the key moved {OTHER}"
    counted.clear()
    _save(state, slot)
    assert counted == [row["content"]]
    assert OTHER.encode() not in _transcript(tmp_path).split(b"the key moved")[1][:200]


def test_an_append_keeps_nothing_in_the_memo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_shared_cache
) -> None:
    from kiro_crew.dashboard.chat import _save_slot_to_history

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = _slot_with(state, _corpus()[:4])
    _save(state, slot)
    kept = len(slot._save_mask_memo)
    for i in range(3):
        slot.append("assistant", f"appended row {i} {OTHER}")
        slot.drain()
        assert _save_slot_to_history(state, slot) is True
    assert len(slot._save_mask_memo) == kept
    assert OTHER.encode() not in _transcript(tmp_path)


def test_the_memo_keeps_two_saves_of_texts_and_never_a_raw_one() -> None:
    memo = save_mask_memo.SaveMaskMemo()

    def passes(text: str) -> str:
        return redaction.redact_credentials(text)[0]

    assert memo.mask("clean words", passes) == "clean words"
    assert memo.mask(f"x {SECRET}", passes) != f"x {SECRET}"
    kept = list(memo._current.values())
    assert None in kept  # a clean text keeps no copy
    assert all(v is None or SECRET not in v for v in kept)
    memo.sweep()
    assert len(memo) == 2  # the save before this one
    memo.sweep()
    assert len(memo) == 0  # read by neither of the last two saves


# ── the key ──────────────────────────────────────────────────────────────────


class _Passes:
    """Stand-in passes that count calls and mask by a switch the test flips."""

    def __init__(self) -> None:
        self.calls = 0
        self.masks = False

    def __call__(self, text: str) -> str:
        self.calls += 1
        return "[REDACTED: credential]" if self.masks else text


def test_turning_redaction_on_again_masks_a_text_kept_clean_while_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(redaction_seams, "_redaction_off", False)
    monkeypatch.setattr(redaction_seams, "_generation", 0)
    memo, passes = save_mask_memo.SaveMaskMemo(), _Passes()
    redaction_seams.publish(True)
    assert memo.mask("t", passes) == "t"
    redaction_seams.publish(False)
    passes.masks = True
    assert memo.mask("t", passes) == "[REDACTED: credential]"
    assert passes.calls == 2


def test_always_scan_is_not_served_what_a_seam_that_stood_down_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(redaction_seams, "_redaction_off", False)
    monkeypatch.setattr(redaction_seams, "_generation", 0)
    redaction_seams.publish(True)
    memo = save_mask_memo.SaveMaskMemo()
    text = f"key {SECRET}"
    passes = message_entries._url_and_credential_passes
    with redaction_seams.output_seam(redaction_seams.TRANSCRIPT):
        assert memo.mask(text, passes) == text  # the owner's setting is off
        with redaction_switch.always_scan():
            assert SECRET not in memo.mask(text, passes)


def test_a_long_text_read_on_an_event_loop_is_not_served_off_it() -> None:
    memo, passes = save_mask_memo.SaveMaskMemo(), _Passes()
    text = json.dumps({"v": "a\\n" * (redaction._DECODED_TEXT_MAX // 2)})
    assert len(text) > redaction._DECODED_TEXT_MAX
    memo.mask(text, passes)

    async def on_loop() -> None:
        memo.mask(text, passes)

    asyncio.run(on_loop())
    assert passes.calls == 2


def test_a_short_text_read_on_an_event_loop_is_not_served_off_it() -> None:
    # The URL pass can make a text longer, so the credential pass may read a short
    # text's output as long; the loop itself is in the key, whatever the length.
    memo, passes = save_mask_memo.SaveMaskMemo(), _Passes()
    memo.mask("t", passes)

    async def on_loop() -> None:
        memo.mask("t", passes)

    asyncio.run(on_loop())
    assert passes.calls == 2


@pytest.mark.parametrize(
    "reading",
    [
        "kiro_crew.security.redaction._TOKEN_PARAM_EXEMPT_SUSPENDED",
        "kiro_crew.security.redaction_structured.readings.JSON_READING",
        "kiro_crew.security.redaction_structured.known_key.ESCAPED_QUOTES",
    ],
)
def test_a_text_read_under_another_reading_is_not_served_the_old_answer(reading: str) -> None:
    import importlib

    module_name, _, name = reading.rpartition(".")
    var = getattr(importlib.import_module(module_name), name)
    memo, passes = save_mask_memo.SaveMaskMemo(), _Passes()
    memo.mask("t", passes)
    before = var.get()
    var.set(not before)
    try:
        memo.mask("t", passes)
    finally:
        var.set(before)
    assert passes.calls == 2


def test_a_setting_change_while_the_key_is_read_is_not_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(redaction_seams, "_redaction_off", False)
    monkeypatch.setattr(redaction_seams, "_generation", 0)
    real_key, flipped = save_mask_memo._key, []

    def key_then_flip(text: str):
        key = real_key(text)
        if not flipped:
            flipped.append(True)
            redaction_seams._generation += 1  # the setting moved after the key was read
        return key

    monkeypatch.setattr(save_mask_memo, "_key", key_then_flip)
    memo, passes = save_mask_memo.SaveMaskMemo(), _Passes()
    memo.mask("t", passes)
    memo.mask("t", passes)
    assert passes.calls == 2


def test_the_save_before_serves_its_masked_copy() -> None:
    memo, calls = save_mask_memo.SaveMaskMemo(), []

    def passes(text: str) -> str:
        calls.append(text)
        return redaction.redact_credentials(text)[0]

    first = memo.mask(f"x {SECRET}", passes)
    memo.sweep()
    assert memo.mask(f"x {SECRET}", passes) == first
    assert SECRET not in first
    assert len(calls) == 1


def test_a_changed_token_prefix_set_is_not_served_the_old_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memo, passes = save_mask_memo.SaveMaskMemo(), _Passes()
    memo.mask("t", passes)
    monkeypatch.setattr(redaction, "_token_param_exempt_prefixes", lambda: ("https://h/p",))
    memo.mask("t", passes)
    assert passes.calls == 2


def test_another_transcript_is_not_served_this_ones_texts() -> None:
    memo, passes = save_mask_memo.SaveMaskMemo(), _Passes()
    slot = SimpleNamespace(_save_mask_memo=memo)
    with save_mask_memo.using(slot, ("a", "1")):
        save_mask_memo.mask("t", passes)
    with save_mask_memo.using(slot, ("b", "2")):
        save_mask_memo.mask("t", passes)
    assert passes.calls == 2


# ── what is kept ─────────────────────────────────────────────────────────────


def test_a_pass_that_failed_closed_is_run_again() -> None:
    memo = save_mask_memo.SaveMaskMemo()
    calls: list[str] = []

    def failing(text: str) -> str:
        calls.append(text)
        return redaction.REDACTION_UNAVAILABLE_TAG

    memo.mask("t", failing)
    memo.mask("t", failing)
    assert len(calls) == 2


def test_a_pass_that_spans_a_setting_change_is_not_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(redaction_seams, "_redaction_off", False)
    monkeypatch.setattr(redaction_seams, "_generation", 0)
    memo, calls = save_mask_memo.SaveMaskMemo(), []

    def flipping(text: str) -> str:
        calls.append(text)
        if len(calls) == 1:
            redaction_seams._generation += 1  # the setting moved while this pass ran
        return text

    memo.mask("t", flipping)
    # Back to the generation the first pass started under: a kept answer would hit.
    monkeypatch.setattr(redaction_seams, "_generation", 0)
    memo.mask("t", flipping)
    assert len(calls) == 2

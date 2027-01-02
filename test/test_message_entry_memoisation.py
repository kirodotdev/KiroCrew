"""Memoisation of the persisted-message entry builder.

The save path re-serialises the whole in-memory window on every flush, so
redaction re-runs for messages that have not changed. The builder is therefore
split into a content-keyed cache in front of an unchanged implementation.

Four properties matter, and they fail for different reasons:

  equivalence  -- the cached result must equal what the UNCACHED function
                  computes, not merely equal itself on a second call. Asserting
                  self-consistency would pass with a key derived from ``id(m)``;
                  asserting against the uncached function is what catches a
                  broken key derivation.
  invalidation -- the slot mutates messages in place (a stop event resolving, a
                  banner completing), and there is no explicit invalidation
                  hook, so a changed message MUST produce a changed key.
  redaction    -- the cached value must be the post-redaction entry. This is the
                  one property whose failure is a security regression rather
                  than a missed optimisation.
  transient    -- roles that build no entry cache a legitimate ``None``, so a
                  ``None`` hit must not be re-treated as a miss.
"""

from __future__ import annotations

import json
import threading

import pytest
from chat_test_helpers import _make_state
from redaction_structured_cases import jwt

from kiro_crew.dashboard import chat_persistence
from kiro_crew.dashboard.chat_persistence import (
    _build_message_entry,
    _build_message_entry_uncached,
    _entry_cache,
)
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.row_digests import row_digest
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN, github_classic

# Shapes verified against the live detector rather than assumed: each of these
# is redacted by ``redact_credentials``. Kept in one place so a detector change
# surfaces as one failure. (A bare 40-character run and an AWS key ID stay
# visible by design, so neither is here.)
SECOND_SECRET = github_classic(seed=154)
AWS_SECRET = SAMPLE_SLACK_BOT_TOKEN
BEARER = "Bearer " + jwt()
TOKEN = github_classic(seed=155)
SECRETS = (SECOND_SECRET, AWS_SECRET, BEARER, TOKEN)

TRANSIENT_ROLES = ("chunk", "done", "streaming", "queued", "permission")

# The cache and its byte counter are reset between tests by the autouse
# ``_isolate_message_entry_cache`` fixture in conftest, which covers every module
# rather than only this one -- the module that pollutes the cache is not
# necessarily the one that misreads it.


def _corpus() -> list[dict]:
    """Mixed roles, with and without variants/meta, plus every secret shape."""
    return [
        {"role": "assistant", "content": f"key {SECOND_SECRET} here", "ts": "t1"},
        {"role": "user", "content": "just typing", "ts": "t2"},
        {"role": "system", "content": f"auth {BEARER}", "ts": "t3", "cls": "msg"},
        {
            "role": "tool",
            "content": f"secret {AWS_SECRET}",
            "ts": "t4",
            "meta": {"mid": "m-4", "note": f"token {TOKEN}"},
        },
        {
            "role": "assistant",
            "content": "with variants",
            "ts": "t5",
            "variants": [
                {"content": f"v1 {SECOND_SECRET}", "model": "m1"},
                {"content": f"v2 {TOKEN}", "model": "m2"},
            ],
            "variant_idx": 0,
        },
        *({"role": r, "content": "transient", "ts": f"t-{r}"} for r in TRANSIENT_ROLES),
    ]


# ── 1. equivalence: cached == uncached, asserted against the uncached function ─


@pytest.mark.parametrize("message", _corpus(), ids=lambda m: m["role"] + "-" + m["ts"])
def test_cached_entry_equals_the_uncached_computation(message: dict) -> None:
    expected = _build_message_entry_uncached(dict(message))
    assert _build_message_entry(message) == expected


def test_cached_entry_equals_uncached_across_the_whole_corpus() -> None:
    """Whole-window form: this is the shape the save path actually drives."""
    corpus = _corpus()
    expected = [_build_message_entry_uncached(dict(m)) for m in corpus]
    assert [_build_message_entry(m) for m in corpus] == expected
    # Second pass is served from cache and must still agree.
    assert [_build_message_entry(m) for m in corpus] == expected


def test_a_repeat_call_is_served_from_the_cache() -> None:
    """Without this the suite could pass with the cache never being consulted,
    making every other assertion here vacuous."""
    m = {"role": "assistant", "content": "hello", "ts": "t"}
    first = _build_message_entry(m)
    assert len(_entry_cache) == 1
    assert _build_message_entry(m) is first  # same object -> genuine hit


# ── 2. invalidation: in-place mutation must re-run the build ──────────────────


def test_in_place_content_mutation_invalidates() -> None:
    m = {"role": "assistant", "content": "before", "ts": "t"}
    assert _build_message_entry(m)["content"] == "before"
    m["content"] = "after"
    assert _build_message_entry(m)["content"] == "after"


def test_in_place_meta_mutation_invalidates() -> None:
    """Meta is where the in-place edits actually happen (a stop event resolving,
    a file-change chip landing), so keying on content alone would serve stale."""
    m = {"role": "assistant", "content": "same", "ts": "t", "meta": {"mid": "m-1"}}
    _build_message_entry(m)
    m["meta"]["stopped"] = True
    assert _build_message_entry(m)["meta"].get("stopped") is True


def test_in_place_variant_mutation_invalidates() -> None:
    m = {
        "role": "assistant",
        "content": "c",
        "ts": "t",
        "variants": [{"content": "one", "model": "m1"}],
        "variant_idx": 0,
    }
    _build_message_entry(m)
    m["variants"].append({"content": "two", "model": "m2"})
    entry = _build_message_entry(m)
    assert [v["content"] for v in entry["variants"]] == ["one", "two"]


def test_mutation_matches_a_freshly_computed_entry() -> None:
    """Stronger than "changed": the post-mutation entry must equal what the
    uncached function computes for the mutated message."""
    m = {"role": "assistant", "content": f"first {SECOND_SECRET}", "ts": "t"}
    _build_message_entry(m)
    m["content"] = f"second {TOKEN}"
    assert _build_message_entry(m) == _build_message_entry_uncached(dict(m))


# ── 3. redaction: the cached value is the redacted entry (security gate) ──────


def _flatten(entry: dict | None) -> str:
    """Every string anywhere in the entry, so a secret cannot hide in a variant
    or in meta."""
    if entry is None:
        return ""
    import json

    return json.dumps(entry, default=str)


@pytest.mark.parametrize("role", ["assistant", "system", "tool"])
@pytest.mark.parametrize("secret", SECRETS)
def test_cached_value_is_redacted_not_raw(role: str, secret: str) -> None:
    m = {"role": role, "content": f"here it is {secret}", "ts": "t", "cls": "msg"}
    first = _build_message_entry(m)
    assert secret not in _flatten(first)
    # And the cached read is redacted too -- the property that would fail if the
    # raw input were stored instead of the built entry.
    assert secret not in _flatten(_build_message_entry(m))


@pytest.mark.parametrize("secret", SECRETS)
def test_secrets_in_variants_and_meta_are_redacted_through_the_cache(
    secret: str,
) -> None:
    m = {
        "role": "assistant",
        "content": "clean",
        "ts": "t",
        "variants": [{"content": f"leak {secret}", "model": "m1"}],
        "variant_idx": 0,
        "meta": {"mid": "m-1", "tool_input": f"leak {secret}"},
    }
    _build_message_entry(m)
    assert secret not in _flatten(_build_message_entry(m))


def test_no_secret_survives_anywhere_in_the_cached_corpus() -> None:
    """Sweep: after building the whole corpus, no secret shape may appear in any
    cached value."""
    for m in _corpus():
        _build_message_entry(m)
    blob = "".join(_flatten(v) for v, _size, _line in _entry_cache.values())
    for secret in SECRETS:
        assert secret not in blob


# ── 4. transient roles: a cached None is a value, not a miss ──────────────────


@pytest.mark.parametrize("role", TRANSIENT_ROLES)
def test_transient_roles_return_none_through_the_cache(role: str) -> None:
    m = {"role": role, "content": "x", "ts": "t"}
    assert _build_message_entry(m) is None
    assert _build_message_entry(m) is None


@pytest.mark.parametrize("role", TRANSIENT_ROLES)
def test_a_cached_none_is_a_hit_not_a_miss(role: str) -> None:
    """A ``None`` hit must be distinguished by MEMBERSHIP, not truthiness. Keyed
    on truthiness the entry would be rebuilt on every call and the cache would
    silently do nothing for these roles."""
    m = {"role": role, "content": "x", "ts": "t"}
    _build_message_entry(m)
    assert len(_entry_cache) == 1
    key = next(iter(_entry_cache))
    assert _entry_cache[key][0] is None
    _build_message_entry(m)
    assert len(_entry_cache) == 1  # no duplicate insert -> it was a hit


def test_transient_none_agrees_with_the_uncached_function() -> None:
    for role in TRANSIENT_ROLES:
        m = {"role": role, "content": "x", "ts": "t"}
        assert _build_message_entry(m) == _build_message_entry_uncached(dict(m))


# ── bounds: entry count, total bytes, and per-entry rejection ─────────────────


def test_cache_is_bounded_by_entry_count(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_persistence, "_entry_cache_bounds_cached", (200, 10**9))
    for i in range(250):
        _build_message_entry({"role": "assistant", "content": f"m{i}", "ts": f"t{i}"})
    assert len(_entry_cache) == 200


def test_byte_counter_tracks_the_stored_entries() -> None:
    """The counter is what enforces the memory ceiling, so it must equal the sum
    of the stored sizes -- a counter that drifts upward would evict a healthy
    cache down to nothing, and one that drifts downward stops bounding at all."""
    for i in range(50):
        _build_message_entry({"role": "assistant", "content": f"m{i}" * 10, "ts": f"t{i}"})
    assert chat_persistence._entry_cache_bytes == sum(v[1] for v in _entry_cache.values())


def test_a_concurrent_double_insert_does_not_inflate_the_byte_counter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two threads can both MISS on the same key -- the hit-check releases the
    lock before the build -- and both then insert. The insert must replace rather
    than add, or the counter would double-count and evict a healthy cache.

    A plain repeated call cannot test this: the second call returns early on the
    hit and never reaches the insert. The barrier is what holds both threads past
    the hit-check so the race is deterministic rather than incidental.
    """
    m = {"role": "assistant", "content": "raced", "ts": "t"}
    barrier = threading.Barrier(2)
    real = chat_persistence._build_message_entry_uncached

    def blocking_build(msg: dict, **kwargs):
        barrier.wait(timeout=10)
        return real(msg, **kwargs)

    monkeypatch.setattr(chat_persistence, "_build_message_entry_uncached", blocking_build)
    threads = [threading.Thread(target=_build_message_entry, args=(m,)) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
        assert not t.is_alive()

    assert len(_entry_cache) == 1
    assert chat_persistence._entry_cache_bytes == sum(v[1] for v in _entry_cache.values())


def test_total_byte_ceiling_evicts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bounding entries alone does not bound memory: an entry is as large as its
    message. With a low byte ceiling the cache must evict on bytes even though
    the entry count is nowhere near its own bound."""
    monkeypatch.setattr(chat_persistence, "_entry_cache_bounds_cached", (4096, 4000))
    for i in range(40):
        _build_message_entry({"role": "assistant", "content": "x" * 500, "ts": f"t{i}"})
    assert len(_entry_cache) < 40
    assert chat_persistence._entry_cache_bytes <= 4000


def test_a_saved_row_is_charged_for_its_text_in_both_forms(tmp_path) -> None:
    """A save keeps the built entry and its written line."""
    rows = [{"role": "assistant", "content": f"{i}" * 10_000, "ts": f"t{i}"} for i in range(3)]
    chat_persistence._build_message_lines(
        rows, attachments=(tmp_path, "s1"), digests=[row_digest(row) for row in rows]
    )
    kept = list(_entry_cache.values())
    assert [line is not None for _entry, _size, line in kept] == [True] * 3
    assert all(20_000 < size < 23_000 for _entry, size, _line in kept)
    assert chat_persistence._entry_cache_bytes == sum(size for _entry, size, _line in kept)


def test_an_oversized_entry_is_returned_but_not_cached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One huge message must not be allowed to evict the whole cache, so it is
    computed and returned without being stored."""
    monkeypatch.setattr(chat_persistence, "_ENTRY_MAX_CACHEABLE_BYTES", 1000)
    small = {"role": "assistant", "content": "small", "ts": "t1"}
    _build_message_entry(small)
    assert len(_entry_cache) == 1
    huge = {"role": "assistant", "content": "y" * 5000, "ts": "t2"}
    entry = _build_message_entry(huge)
    assert entry == _build_message_entry_uncached(dict(huge))
    assert len(_entry_cache) == 1  # the small one survives; the huge one is absent


def test_an_entry_heavier_than_the_whole_cache_drives_no_other_row_out(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The per-entry cap reads the written line, and many small values in a row's meta
    weigh several times their line."""
    monkeypatch.setattr(chat_persistence, "_entry_cache_bounds_cached", (100, 50_000))
    _build_message_entry({"role": "assistant", "content": "small", "ts": "t1"})
    values = {f"n{i}": [i, i] for i in range(500)}
    row = {"role": "assistant", "content": "many", "ts": "t2", "meta": {"values": values}}

    [(entry, line)] = chat_persistence._build_message_lines(
        [row], attachments=(tmp_path, "s1"), digests=[row_digest(row)]
    )

    assert entry is not None and entry["meta"]["values"] == values
    assert len(line) < 50_000
    assert [kept[0]["content"] for kept in _entry_cache.values()] == ["small"]
    assert chat_persistence._entry_cache_bytes == sum(v[1] for v in _entry_cache.values())


def test_an_oversized_entry_is_still_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    """The uncacheable path must not become a redaction bypass."""
    monkeypatch.setattr(chat_persistence, "_ENTRY_MAX_CACHEABLE_BYTES", 100)
    entry = _build_message_entry(
        {"role": "assistant", "content": f"{'p' * 500} {SECOND_SECRET}", "ts": "t"}
    )
    assert SECOND_SECRET not in _flatten(entry)


# ── flush site: only the newest rows that fit the bounds go through the cache ──


def test_a_window_longer_than_the_bound_caches_only_its_newest_rows(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Walking the whole window through a smaller LRU would evict each row before
    the next save reached it; caching the newest rows that fit keeps them hot."""
    from kiro_crew.dashboard.chat import _save_slot_to_history

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(chat_persistence, "_entry_cache_bounds_cached", (3, 10**9))
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(5):
        slot.append("assistant", f"message {i}")
    slot.drain()
    _entry_cache.clear()

    _save_slot_to_history(state, slot, closed=True)

    cached = [v[0]["content"] for v in _entry_cache.values()]
    assert cached == ["message 2", "message 3", "message 4"]


def test_a_window_within_the_bound_still_uses_the_cache(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control for the bypass: without this, the test above would pass even if
    the cache were never populated by a save at all."""
    from kiro_crew.dashboard.chat import _save_slot_to_history

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(chat_persistence, "_entry_cache_bounds_cached", (100, 10**9))
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(5):
        slot.append("assistant", f"message {i}")
    slot.drain()
    _entry_cache.clear()

    _save_slot_to_history(state, slot, closed=True)

    assert len(_entry_cache) > 0


def test_a_save_takes_the_lock_once_for_all_its_rows(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hold per row makes the saves of several chats pass the lock on row by row."""
    from kiro_crew.dashboard.chat import _save_slot_to_history

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(chat_persistence, "_entry_cache_bounds_cached", (100, 10**9))
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(20):
        slot.append("assistant", f"message {i}")
    slot.drain()
    real, holds = chat_persistence._entry_cache_lock, []

    class CountedLock:
        def __enter__(self) -> None:
            holds.append(1)
            real.acquire()

        def __exit__(self, *_exc: object) -> None:
            real.release()

    monkeypatch.setattr(chat_persistence, "_entry_cache_lock", CountedLock())
    _entry_cache.clear()
    _save_slot_to_history(state, slot, force=True)
    path = state.conversation_log._path(slot_history_key(slot))
    written = path.read_text(encoding="utf-8").splitlines()[1:]
    assert [json.loads(line)["content"] for line in written] == [f"message {i}" for i in range(20)]
    assert len(holds) == 2  # once to look the rows up, once to file them

    holds.clear()
    slot.pinned = True  # the first line changes, so the whole file is written again
    _save_slot_to_history(state, slot, force=True)
    assert len(holds) == 1
    assert path.read_text(encoding="utf-8").splitlines()[1:] == written


# ── a mutation racing the build must not be cached ────────────────────────────


def test_a_mutation_during_the_build_is_not_cached() -> None:
    """The key is read before the build, so a mutation between them would file the
    new entry under the old state's key.

    The flush thread shares message dicts with the event loop, so a variant switch
    can land in that gap. Storing the pair is what makes it durable: a switch
    restores content AND ts from the stored variant, so switching back reproduces
    the old key exactly and would be served the other variant's entry.
    """
    real = _build_message_entry_uncached
    m = {"role": "assistant", "content": "variant A", "ts": "t1", "variant_idx": 0}

    def mutating(msg: dict, **kwargs: object) -> dict | None:
        msg["content"] = "variant B"
        msg["variant_idx"] = 1
        return real(msg, **kwargs)  # type: ignore[arg-type]

    chat_persistence._build_message_entry_uncached = mutating  # type: ignore[assignment]
    try:
        entry = _build_message_entry(m)
    finally:
        chat_persistence._build_message_entry_uncached = real  # type: ignore[assignment]

    assert entry is not None
    assert entry["content"] == "variant B"
    assert len(_entry_cache) == 0
    assert chat_persistence._entry_cache_bytes == 0


def test_switching_back_after_a_racing_mutation_recomputes() -> None:
    """The observable harm the refusal prevents: the wrong variant persisted.

    Without the refusal the first call leaves ``{key(A): entry(B)}`` behind, so
    reverting to A hits that pair and writes B to the transcript while the UI
    shows A -- and unlike the pre-existing torn write, it does not self-correct.
    """
    real = _build_message_entry_uncached
    m = {"role": "assistant", "content": "variant A", "ts": "t1", "variant_idx": 0}

    def mutating(msg: dict, **kwargs: object) -> dict | None:
        msg["content"] = "variant B"
        msg["variant_idx"] = 1
        return real(msg, **kwargs)  # type: ignore[arg-type]

    chat_persistence._build_message_entry_uncached = mutating  # type: ignore[assignment]
    try:
        _build_message_entry(m)
    finally:
        chat_persistence._build_message_entry_uncached = real  # type: ignore[assignment]

    m["content"] = "variant A"
    m["variant_idx"] = 0
    assert _build_message_entry(m)["content"] == "variant A"  # type: ignore[index]


# ── flush site: a window past the BYTE ceiling also cannot hit ────────────────


def test_the_window_payload_estimate_is_a_lower_bound() -> None:
    """Gating on it is only sound because it under-counts: an estimate above the
    ceiling proves the real payload is above it too."""
    window = [
        {
            "role": "assistant",
            "content": "x" * 100,
            "ts": "t1",
            "variants": [{"content": "y" * 50}],
        }
    ]
    estimate = chat_persistence._approx_window_payload_bytes(window)
    actual = sum(len(json.dumps(m, sort_keys=True, default=str)) for m in window)

    assert estimate == 150
    assert estimate <= actual


def test_a_window_past_the_byte_ceiling_caches_only_the_rows_that_fit(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The byte ceiling bounds the cached suffix the way the entry bound does.

    The message count stays under the entry bound and each message stays
    under the per-entry cap, so only the byte ceiling can limit the cache here:
    half of 12,000 bytes is room for the text of one row of 4,001, not of two.
    """
    from kiro_crew.dashboard.chat import _save_slot_to_history

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(chat_persistence, "_entry_cache_bounds_cached", (100, 12_000))
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(5):
        slot.append("assistant", f"{i}" + "z" * 4_000)
    slot.drain()
    _entry_cache.clear()

    for pinned in (False, True):  # the first line changes, so each save builds every row
        slot.pinned = pinned
        _save_slot_to_history(state, slot, closed=True)

    assert len(slot.messages) <= 100
    assert all(
        len(m.get("content") or "") < chat_persistence._ENTRY_MAX_CACHEABLE_BYTES
        for m in slot.messages
    )
    assert [v[0]["content"][0] for v in _entry_cache.values()] == ["4"]


def test_a_row_too_large_to_keep_takes_no_room_from_the_older_rows(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is built at each save, so the bytes the older rows may fill are all theirs."""
    from kiro_crew.dashboard.chat import _save_slot_to_history

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(chat_persistence, "_entry_cache_bounds_cached", (100, 40_000))
    monkeypatch.setattr(chat_persistence, "_ENTRY_MAX_CACHEABLE_BYTES", 10_000)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for text in ("one", "two", "h" * 30_000, "three"):
        slot.append("assistant", text)
    slot.drain()
    _entry_cache.clear()

    _save_slot_to_history(state, slot, closed=True)

    assert [v[0]["content"] for v in _entry_cache.values()] == ["one", "two", "three"]
    path = state.conversation_log._path(slot_history_key(slot))
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()[1:]]
    assert [len(row["content"]) for row in rows] == [3, 3, 30_000, 5]


# ── configurable bounds: the config values are what actually govern ───────────


def _write_config(dashboard: dict) -> None:
    """Write a minimal ``config.json`` under the test-pinned KIROCREW_HOME."""
    from kiro_crew.config.loader import config_path

    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"dashboard": dashboard}), encoding="utf-8")


def test_bounds_default_when_config_is_absent() -> None:
    """With no config file the bounds are the built-in defaults, byte-identical
    to the previous hardcoded constants -- making the cache configurable must
    not change behaviour for anyone who has not configured it."""
    from kiro_crew.config.loader import (
        CHAT_ENTRY_CACHE_BYTES_DEFAULT,
        CHAT_ENTRY_CACHE_ENTRIES_DEFAULT,
    )

    assert chat_persistence._entry_cache_bounds() == (
        CHAT_ENTRY_CACHE_ENTRIES_DEFAULT,
        CHAT_ENTRY_CACHE_BYTES_DEFAULT,
    )
    assert chat_persistence._entry_cache_bounds() == (4096, 32 * 1024 * 1024)


def test_bounds_default_when_the_config_cannot_be_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A broken config file must not break the save path: the bounds fall back
    to the defaults, exactly like the restore paths tolerate a broken file."""

    def boom() -> None:
        raise RuntimeError("unreadable config")

    monkeypatch.setattr(chat_persistence.KiroCrewConfig, "load", boom)
    assert chat_persistence._entry_cache_bounds() == (4096, 32 * 1024 * 1024)


def test_a_failing_config_read_does_not_latch_the_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transient read failure must not discard an operator's setting for the
    process lifetime: the memo is written only after a successful read, so the
    next call retries and resolves the configured value."""
    _write_config({"chat_entry_cache_max_entries": 512})

    def boom() -> None:
        raise OSError("transient read failure")

    real_load = chat_persistence.KiroCrewConfig.load
    monkeypatch.setattr(chat_persistence.KiroCrewConfig, "load", boom)
    assert chat_persistence._entry_cache_bounds() == (4096, 32 * 1024 * 1024)
    assert chat_persistence._entry_cache_bounds_cached is None  # not latched

    monkeypatch.setattr(chat_persistence.KiroCrewConfig, "load", real_load)
    assert chat_persistence._entry_cache_bounds()[0] == 512  # retried and won


def test_bounds_are_read_from_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """The configured values -- not the old constants -- are what the accessor
    serves, and the read is memoised: a config change after the first resolve
    is not observed until the next process (restart semantics)."""
    _write_config(
        {"chat_entry_cache_max_entries": 512, "chat_entry_cache_max_bytes": 8 * 1024 * 1024}
    )
    assert chat_persistence._entry_cache_bounds() == (512, 8 * 1024 * 1024)

    calls = {"n": 0}
    real_load = chat_persistence.KiroCrewConfig.load

    def counting_load():
        calls["n"] += 1
        return real_load()

    monkeypatch.setattr(chat_persistence.KiroCrewConfig, "load", counting_load)
    assert chat_persistence._entry_cache_bounds() == (512, 8 * 1024 * 1024)
    assert calls["n"] == 0  # memoised: no re-read per call


def test_configured_entry_bound_governs_eviction() -> None:
    """The CONFIGURED bound -- not the old 4096 constant -- is what evicts: a
    workload above a configured 256 evicts down to exactly 256 (it would be
    fully retained at the default), and re-resolving with a raised configured
    bound retains the same workload. This is the property the config exists
    for: a many-slot host raising the bound must actually stop the churn."""
    workload = [
        {"role": "assistant", "content": f"slot-window message {i}", "ts": f"t{i}"}
        for i in range(300)
    ]

    _write_config({"chat_entry_cache_max_entries": 256})
    for m in workload:
        _build_message_entry(dict(m))
    # Evicted at the configured 256; under the default 4096 all 300 would fit.
    assert len(_entry_cache) == 256

    _entry_cache.clear()
    chat_persistence._entry_cache_bytes = 0
    chat_persistence._entry_cache_bounds_cached = None  # re-resolve from config
    _write_config({"chat_entry_cache_max_entries": 1024})
    for m in workload:
        _build_message_entry(dict(m))
    assert len(_entry_cache) == 300  # retained under the raised configured bound

    # And the retained entries are genuine hits on the next pass, not re-inserts.
    for m in workload:
        _build_message_entry(dict(m))
    assert len(_entry_cache) == 300


def test_flush_bypass_honors_the_configured_bounds(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flush site sizes its cached suffix by the same configured bounds the
    cache evicts by, read from config, not from a constant."""
    from kiro_crew.dashboard.chat import _save_slot_to_history

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    _write_config({"chat_entry_cache_max_entries": 256})
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(5):
        slot.append("assistant", f"message {i}")
    slot.drain()

    # Below the configured bound: cached path populates the cache.
    _entry_cache.clear()
    _save_slot_to_history(state, slot, closed=True)
    assert len(_entry_cache) > 0

    # A memoised bound smaller than the window shrinks the SAME save's cached
    # suffix -- proving the flush site reads the plumbed value, not a constant.
    chat_persistence._entry_cache_bounds_cached = (3, 10**9)
    _entry_cache.clear()
    _save_slot_to_history(state, slot, closed=True)
    assert len(_entry_cache) == 3

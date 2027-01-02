"""A large artifact body is masked once for every caller, on one thread, byte for byte as before."""

from __future__ import annotations

import base64
import random
import threading

import pytest

from kiro_crew import artifact_body_masking as body_masking
from kiro_crew.dashboard.handlers.artifacts_parts.record_serialization import _mask_content

_SIZE = body_masking.LARGE_BODY_CHARS + 200_000
_CHUNK = 65_536
#: Every wait in these tests ends by this bound.
_WAIT_SECS = 60.0


@pytest.fixture(autouse=True)
def _fresh_cache():
    body_masking._clear_for_tests()
    yield
    body_masking._clear_for_tests()


def _secret(rnd: random.Random) -> str:
    """A made-up value in a shape the credential pass masks."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    return "aws_secret_access_key = " + "".join(rnd.choice(alphabet) for _ in range(40))


def _doc(kind: str, size: int = _SIZE) -> str:
    rnd = random.Random(kind)
    words = "open the chat press save panel bot memory step guide".split()
    parts = ["<!doctype html><html><body>"]
    i = 0
    while sum(map(len, parts)) < size:
        i += 1
        para = " ".join(rnd.choice(words) for _ in range(40))
        if kind == "html":
            parts.append(f"<section><h2>Step {i}</h2><p>{para}</p></section>\n")
        elif kind == "b64":
            raw = base64.b64encode(rnd.randbytes(30_000)).decode()
            parts.append(f"<img alt='s{i}' src='data:image/png;base64,{raw}'>\n")
        elif kind == "js":
            parts.append(
                ";".join(
                    f"var a{i}_{k}=function(e){{return e.{rnd.choice(words)}}}" for k in range(50)
                )
            )
        else:
            data = ",".join(
                f'{{"t":"Step {k} \\"{rnd.choice(words)}\\"","b":"a\\nb \\u4e2d"}}'
                for k in range(20)
            )
            parts.append(
                f"<p>{para} 设置 → 聊天</p><script type='application/json'>[{data}]</script>\n"
            )
    return "".join(parts)[:size]


def _with_secrets(text: str) -> str:
    """*text* with made-up credentials at the start, the end, across chunk edges,
    across the large-body threshold, and in a URL."""
    rnd = random.Random(7)
    cuts = [k * _CHUNK - 10 for k in (1, 2, 7, 15)] + [body_masking.LARGE_BODY_CHARS - 10]
    out, at = [_secret(rnd) + "\n"], 0
    for cut in cuts:
        out.append(text[at:cut])
        out.append(" " + _secret(rnd) + " ")
        at = cut
    out.append(text[at:])
    out.append(" https://x.example/cb?token=" + "Zq8" * 20 + "\n" + _secret(rnd))
    return "".join(out)


@pytest.mark.parametrize("kind", ["html", "b64", "js", "mix"])
def test_a_large_body_masks_byte_for_byte_as_in_the_callers_thread(kind) -> None:
    text = _with_secrets(_doc(kind))
    before = _mask_content(text)
    assert before != text
    assert body_masking.masked_body(text, _mask_content) == before


class _CountedInFlight(dict):
    """The in-flight table, counting the callers that looked in it."""

    def __init__(self) -> None:
        super().__init__()
        self.asked = 0
        self.changed = threading.Condition()

    def get(self, key, default=None):
        with self.changed:
            self.asked += 1
            self.changed.notify_all()
        return super().get(key, default)


def test_five_callers_at_once_share_one_pass_on_the_masking_thread(monkeypatch) -> None:
    text = _with_secrets(_doc("mix"))
    runs: list[str] = []
    release = threading.Event()
    in_flight = _CountedInFlight()
    monkeypatch.setattr(body_masking, "_IN_FLIGHT", in_flight)

    def held_pass(body, **prefixes):
        # Answers once every caller has asked.
        runs.append(threading.current_thread().name)
        assert release.wait(_WAIT_SECS), "the callers never all asked"
        return _mask_content(body, **prefixes)

    results: list[str] = []
    threads = [
        threading.Thread(target=lambda: results.append(body_masking.masked_body(text, held_pass)))
        for _ in range(5)
    ]
    for t in threads:
        t.start()
    with in_flight.changed:
        assert in_flight.changed.wait_for(lambda: in_flight.asked >= 5, _WAIT_SECS)
    release.set()
    for t in threads:
        t.join(timeout=_WAIT_SECS)
        assert not t.is_alive(), "a caller never got its masked body"
    assert len(runs) == 1
    assert runs[0].startswith("artifact-mask")
    assert results == [_mask_content(text)] * 5
    # The next caller reads the kept masked text, with no second pass.
    assert body_masking.masked_body(text, held_pass) == results[0]
    assert len(runs) == 1


def test_a_failed_pass_raises_and_never_returns_the_raw_body() -> None:
    text = _with_secrets(_doc("html"))
    calls: list[int] = []

    def failing(_body, **_prefixes):
        calls.append(1)
        raise ValueError("boom")

    with pytest.raises(ValueError):
        body_masking.masked_body(text, failing)
    # The pass settled before it raised: nothing kept, nothing left in flight.
    assert not body_masking._CACHE and not body_masking._IN_FLIGHT
    # So the very next read starts a new pass.
    with pytest.raises(ValueError):
        body_masking.masked_body(text, failing)
    assert len(calls) == 2


def test_the_cache_keeps_masked_text_only_within_its_bound(monkeypatch) -> None:
    monkeypatch.setattr(body_masking, "CACHE_MAX_CHARS", 2 * _SIZE + 10_000)
    bodies = [_with_secrets(_doc(kind)) for kind in ("html", "js", "b64")]
    for body in bodies:
        body_masking.masked_body(body, _mask_content)
    kept = list(body_masking._CACHE.values())
    assert len(kept) == 2
    assert body_masking._CACHED_CHARS == sum(map(len, kept)) <= body_masking.CACHE_MAX_CHARS
    assert all(value not in bodies for value in kept)


def test_a_small_body_masks_in_the_callers_thread() -> None:
    seen: list[str] = []

    def here(body):
        seen.append(threading.current_thread().name)
        return _mask_content(body)

    text = _with_secrets(_doc("html", 2_000))[:3_000]
    assert body_masking.masked_body(text, here) == _mask_content(text)
    assert seen == [threading.current_thread().name]


def test_a_companion_prefix_set_is_part_of_the_key(monkeypatch) -> None:
    from kiro_crew.security import redaction

    prefix = "https://approve.example/ok"
    monkeypatch.setattr(redaction, "_token_param_exempt_prefixes", lambda: (prefix,))
    link = f" {prefix}?token=" + "Zq8" * 20 + " "
    text = _with_secrets(_doc("html")) + link
    before = _mask_content(text)
    assert body_masking.masked_body(text, _mask_content) == before
    # Another set masks again.
    monkeypatch.setattr(redaction, "_token_param_exempt_prefixes", lambda: ())
    assert body_masking.masked_body(text, _mask_content) == _mask_content(text)


def test_a_pass_masks_with_the_prefix_set_its_caller_read(monkeypatch) -> None:
    # The live set changes and changes back while the pass runs: the pass, and the
    # text kept under the caller's key, still follow the set the caller read.
    from kiro_crew.security import redaction

    prefix = "https://approve.example/ok"
    text = _with_secrets(_doc("html")) + f" {prefix}?token=" + "Zq8" * 20 + " "
    monkeypatch.setattr(redaction, "_token_param_exempt_prefixes", lambda: ())

    def flips(body, **prefixes):
        monkeypatch.setattr(redaction, "_token_param_exempt_prefixes", lambda: (prefix,))
        try:
            return _mask_content(body, **prefixes)
        finally:
            monkeypatch.setattr(redaction, "_token_param_exempt_prefixes", lambda: ())

    expected = _mask_content(text)
    assert body_masking.masked_body(text, flips) == expected
    assert list(body_masking._CACHE.values()) == [expected]

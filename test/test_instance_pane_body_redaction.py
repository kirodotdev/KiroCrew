"""The relay's text-body credential pass: what it scans, its bound, its bytes."""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.dashboard.instance_pane_body_redaction import (
    BodyTooLarge,
    read_bounded,
    redact_body,
    scans_body,
)
from kiro_crew.testing.synthetic_credentials import github_classic


class _Body:
    def __init__(self, *chunks: bytes) -> None:
        self.chunks = chunks
        self.read = 0

    async def iter_chunked(self, _size: int):
        for chunk in self.chunks:
            self.read += 1
            yield chunk


@pytest.mark.parametrize(
    "content_type",
    [
        "text/plain",
        "text/html; charset=utf-8",
        "application/json",
        "application/vnd.x+json",
        "image/svg+xml",
        "application/xml",
    ],
)
def test_text_and_json_bodies_are_scanned(content_type: str) -> None:
    assert scans_body(content_type) is True


@pytest.mark.parametrize(
    "content_type",
    [
        None,
        "",
        "application/octet-stream",
        "image/png",
        "text/event-stream",
        "application/x-ndjson",
    ],
)
def test_binary_and_stream_bodies_are_not_scanned(content_type: str | None) -> None:
    assert scans_body(content_type) is False


def test_a_body_is_read_whole_under_the_limit() -> None:
    assert asyncio.run(read_bounded(_Body(b"ab", b"cd"), limit=4)) == b"abcd"
    assert asyncio.run(read_bounded(None)) == b""


def test_reading_stops_at_the_first_chunk_past_the_limit() -> None:
    body = _Body(b"abc", b"def", b"ghi")
    with pytest.raises(BodyTooLarge):
        asyncio.run(read_bounded(body, limit=4))
    assert body.read == 2, "nothing after the chunk that crossed the limit is read"


def test_a_stored_credential_is_masked() -> None:
    secret = github_classic()
    out = redact_body(f'{{"content": "deploy with {secret}"}}'.encode())
    assert secret.encode() not in out
    assert out.startswith(b'{"content": "deploy with ')


def test_a_clean_body_is_returned_as_is_and_non_utf8_bytes_survive() -> None:
    clean = b"plain \xff text"
    assert redact_body(clean) is clean
    secret = github_classic()
    out = redact_body(b"\xff " + secret.encode())
    assert out.startswith(b"\xff ") and secret.encode() not in out


def test_a_json_body_stays_json_when_a_string_holds_an_unterminated_key() -> None:
    # An unmatched private-key header runs its detector to the end of its input;
    # scanned as text it would swallow the closing quote and braces.
    import json

    label = "RSA PRIVATE" + " KEY"  # split so the scan does not read a key header
    doc = {"name": "notes.md", "content": f"-----BEGIN {label}-----\nMIIEow", "size": 3}
    raw = json.dumps(doc).encode()
    out = redact_body(raw, "application/json; charset=utf-8")
    parsed = json.loads(out)
    assert parsed["name"] == "notes.md" and parsed["size"] == 3
    assert "MIIEow" not in parsed["content"]


def test_a_json_credential_is_masked_string_by_string() -> None:
    import json

    secret = github_classic()
    raw = json.dumps({"items": [{"value": f"deploy with {secret}"}], secret: 1}).encode()
    out = redact_body(raw, "application/json")
    assert secret.encode() not in out
    assert json.loads(out)["items"][0]["value"].startswith("deploy with ")


def test_a_clean_json_body_and_unparsable_json_are_handled() -> None:
    clean = b'{"a": "b"}'
    assert redact_body(clean, "application/json") is clean
    secret = github_classic()
    out = redact_body(b'{"broken": "' + secret.encode(), "application/json")
    assert secret.encode() not in out


def test_a_json_body_too_deep_to_walk_is_refused_not_relayed() -> None:
    # The peer-reply chain refuses what it cannot walk; the relay refuses it too.
    from kiro_crew.dashboard.instance_pane_body_redaction import BodyUnredactable

    deep = b"[" * 100_000 + b"]" * 100_000
    with pytest.raises(BodyUnredactable):
        redact_body(deep, "application/json")


def test_the_relay_runs_the_peer_reply_chain_it_shares_with_the_chat_proxy(monkeypatch) -> None:
    # One chain for peer text: the relay calls the same functions, so a change to
    # how a peer reply is redacted reaches the pane relay with it.
    from kiro_crew.dashboard import handlers_instances_peer, peer_redaction

    seen: list[str] = []
    real_payload = handlers_instances_peer._redact_peer_payload
    real_text = peer_redaction.redact_peer_text
    monkeypatch.setattr(
        handlers_instances_peer,
        "_redact_peer_payload",
        lambda text: seen.append("payload") or real_payload(text),
    )
    monkeypatch.setattr(
        peer_redaction, "redact_peer_text", lambda text: seen.append("text") or real_text(text)
    )
    redact_body(b'{"a": "b"}', "application/json")
    redact_body(b"plain", "text/plain")
    assert seen == ["payload", "text"]


@pytest.mark.parametrize("content_type", ["application/json", "application/x-ndjson"])
def test_a_member_named_twice_never_brings_back_the_unscanned_copy(content_type: str) -> None:
    # The parser keeps the last of two same-named members, so the first is never
    # scanned; the original bytes must not go out in place of the walked value.
    secret = github_classic()
    escaped = "".join(f"\\u{ord(c):04x}" for c in secret)
    raw = ('{"note": "' + escaped + '", "note": "fine"}').encode()
    out = redact_body(raw, content_type)
    assert secret.encode() not in out
    assert escaped.encode() not in out


def test_a_clean_json_body_is_relayed_byte_for_byte() -> None:
    raw = b'{"a":  "b",\n "n": [1, 2]}'
    assert redact_body(raw, "application/json") is raw


@pytest.mark.parametrize("content_type", ["application/x-ndjson", "application/jsonl"])
def test_a_whole_jsonl_body_is_scanned_and_a_live_feed_is_not(content_type: str) -> None:
    # A `.jsonl` file read carries its length; a live feed of records does not.
    assert scans_body(content_type, "120") is True
    assert scans_body(content_type, None) is False
    assert scans_body("text/event-stream", "120") is False


def test_a_jsonl_body_is_redacted_one_record_at_a_time() -> None:
    import json

    secret = github_classic()
    label = "RSA PRIVATE" + " KEY"  # split so the scan does not read a key header
    lines = [
        json.dumps({"role": "tool", "text": f"token {secret}"}),
        json.dumps({"role": "tool", "text": f"-----BEGIN {label}-----\nMIIEow"}),
        json.dumps({"role": "user", "text": "next record"}),
        "",
    ]
    out = redact_body("\n".join(lines).encode(), "application/x-ndjson")
    records = [json.loads(line) for line in out.decode().split("\n") if line]
    assert secret not in out.decode()
    assert "MIIEow" not in records[1]["text"]
    # The unterminated key never reaches into the record after it.
    assert records[2] == {"role": "user", "text": "next record"}
    clean = b'{"a": 1}\n{"b": 2}\n'
    assert redact_body(clean, "application/jsonl") is clean

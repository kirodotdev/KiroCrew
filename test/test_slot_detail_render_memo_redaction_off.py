"""The slot-detail render and its row memo with the owner's credential redaction off.

With the setting off the owner's rows are sent as written. These tests pin that
nothing is digested or scanned for such a row, that the text sent is the same as
the redactors' own answer, that an unchanged row is reused, and that a fragment
kept as written never reaches a reader the redaction applies to: not a teammate,
and not the owner from the moment the setting is turned on.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import random
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, nullcontext
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import redaction_seams
from kiro_crew.dashboard import chat_utils as cu
from kiro_crew.dashboard import chat_utils_display as cud
from kiro_crew.dashboard import display_verdicts, mcp_oauth_provenance, wire_render
from kiro_crew.dashboard.display_battery import display_battery
from kiro_crew.security.redaction_switch import always_scan, owner_view
from kiro_crew.testing.synthetic_credentials import (
    SAMPLE_AWS_SECRET,
    SAMPLE_SLACK_BOT_TOKEN,
    github_classic,
)

_CREDENTIALS = (github_classic(seed=71), github_classic(seed=72), SAMPLE_SLACK_BOT_TOKEN)
_FLAGGED_URL = (
    "https://tenant.example.com/collect?data=c2VjcmV0LXRva2VuLXZhbHVlLTEyMzQ1Njc4OTAxMjM0NTY3ODkw"
)
_OAUTH_URL = "https://auth.example.com/authorize?x=1"
_TEXTS = (
    "plain text",
    "",
    "Grüße aus Köln, 你好世界, \U0001f600 and \u2028 a line separator",
    'quotes " and \\ backslashes \\n and a tab\t',
    "a" * 3_000,
    "| a | b |\n|---|---|\n| 1 | 2 |",
    f"see {_FLAGGED_URL} done",
    f"aws_secret_access_key = {SAMPLE_AWS_SECRET}",
    *(f"the token is {credential}, keep it" for credential in _CREDENTIALS),
)


@pytest.fixture(autouse=True)
def _published(_floor_monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The setting as a gateway publishes it: off, and back to what it was afterwards."""
    _floor_monkeypatch.setattr(redaction_seams, "_redaction_off", False)
    _floor_monkeypatch.setattr(redaction_seams, "_generation", redaction_seams.generation())
    redaction_seams.publish(True)
    cu._clear_display_redaction_cache()
    yield
    cu._clear_display_redaction_cache()


@pytest.fixture(name="work")
def _work(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """Counts digests, scans and rendered rows."""
    counts: Counter[str] = Counter()

    def counting(module: Any, name: str, label: str) -> None:
        real = getattr(module, name)

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            counts[label] += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(module, name, wrapper)

    counting(cud, "_display_redaction_cache_key", "digest")
    counting(cud, "display_battery", "scan")
    counting(wire_render, "_render_row", "render")
    return counts


def _generated_rows(seed: int, count: int) -> list[dict[str, Any]]:
    """*count* rows of every kind a transcript or a live window holds, in a seeded order."""
    rng = random.Random(seed)
    rows: list[dict[str, Any]] = []

    def text() -> str:
        return rng.choice(_TEXTS)

    def row(role: str, content: Any, **more: Any) -> dict[str, Any]:
        return {"role": role, "content": content, **more}

    def tool(mid: str) -> dict[str, Any]:
        values = [text(), None, True, {"deep": text()}]
        return {"mid": mid, "tool": {"name": "grep", "title": text(), "n": 0.5}, "list": values}

    makers: list[Callable[[str], dict[str, Any]]] = [
        lambda i: row("user", text(), meta={"mid": i}),
        lambda i: row("user", f"> {text()}\n\nand?", meta={"mid": i, "quote": {"text": "q"}}),
        lambda i: row("user", "nudge", meta={"mid": i, "banner": f"watching {_CREDENTIALS[0]}"}),
        lambda i: row("assistant", text(), cls="msg msg-a", meta=tool(i)),
        lambda i: row(
            "assistant",
            "version two",
            variants=[{"content": text(), "ts": i}, {"content": text(), "meta": {"k": text()}}],
        ),
        lambda i: row("assistant", ["list", {"k": text()}, 7]),
        lambda i: row("user", {"typed": text()}),
        lambda i: row(rng.choice(["assistant", "user", "system"]), None),
        lambda i: row("assistant", "", ts=""),
        lambda i: {"content": text()},
        lambda i: row("system", text(), unknown_field=1),
        lambda i: row("tool", "✅ fs_read", cls=json.dumps({"tool_call_id": i, "title": text()})),
        lambda i: row(
            "permission",
            "allow?",
            cls=json.dumps({"tool": text(), "resolved": rng.choice(["", "ok"])}),
            meta={"mid": i, "other": "x"},
        ),
        lambda i: row("inject", text(), cls="{}", meta={"mid": i, "note": text()}),
        lambda i: row(
            "assistant",
            "see [REDACTED: suspicious URL to tenant.example.com] now",
            meta={"blocked_links": [{"url": _FLAGGED_URL}], "blocked_links_ordered": True},
        ),
        lambda i: row("mcp_oauth", "", meta={"oauth_url": _OAUTH_URL, "child": "c-1"}),
        lambda i: row("chunk", f"part {text()}", seq=1),
        lambda i: row("done", ""),
    ]
    while len(rows) < count:
        made = rng.choice(makers)(f"m{len(rows)}")
        if rng.random() < 0.8:
            made.setdefault("ts", f"2027-01-01T00:00:{len(rows):06d}")
        rows.append(made)
    return rows


def _joined(fragments: list[str | None]) -> str:
    return "[" + ", ".join(f for f in fragments if f is not None) + "]"


def _read(rows: list[dict[str, Any]], **kwargs: Any) -> tuple[str, list[bytes | None]]:
    fragments, identities = wire_render.prepare_message_rows(
        rows, False, live_child="c-1", **kwargs
    )
    return _joined(fragments), identities


def _unmemoized(rows: list[dict[str, Any]]) -> str:
    return json.dumps(cu._prepare_messages(rows, False, live_child="c-1"))


def _by_the_redactors(rows: list[dict[str, Any]]) -> str:
    """The page with every string sent through the redactors themselves, no shortcut."""

    @redaction_seams.in_seam(redaction_seams.CHAT)
    def battery(text: str) -> str:
        return display_battery(text, token_param_prefixes=cu._token_param_exempt_prefixes())

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(cud, "_redact_for_display", battery)
        return _unmemoized(rows)


def _shown(text: str) -> set[str]:
    return {credential for credential in _CREDENTIALS if credential in text}


#: The readers of a page: the owner, everybody else, and the owner's Files view.
_READERS: dict[str, Callable[[], AbstractContextManager[None]]] = {
    "owner": nullcontext,
    "everyone else": always_scan,
    "owner view": owner_view,
}


@pytest.mark.parametrize("reader", _READERS)
@pytest.mark.parametrize("seed", range(4))
def test_every_kind_of_row_is_sent_as_the_redactors_answer_it(reader: str, seed: int) -> None:
    mcp_oauth_provenance.record_emitted("c-1", _OAUTH_URL)
    rows = _generated_rows(seed, 120)
    with _READERS[reader]():
        expected = _by_the_redactors(rows)
        assert _unmemoized(rows) == expected
        assert _read(rows)[0] == expected
        # And again from what the first read kept.
        assert _read(rows)[0] == expected


def test_a_page_sent_as_written_digests_and_scans_no_string(work: Counter[str]) -> None:
    rows = [row for row in _generated_rows(5, 200) if "banner" not in (row.get("meta") or {})]
    _read(rows)
    assert work["scan"] == 0
    # What the page was rendered under, read before and after its rows.
    assert work["digest"] <= 2
    work.clear()
    _unmemoized(rows)
    assert work == Counter()


def test_each_reader_gets_their_own_answer_from_the_memo(work: Counter[str]) -> None:
    rows = [
        {"role": "assistant", "content": f"token {credential}", "ts": str(i)}
        for i, credential in enumerate(_CREDENTIALS)
    ]
    as_written, owner_ids = _read(rows)
    with always_scan():
        masked, other_ids = _read(rows)
    assert _shown(as_written) == set(_CREDENTIALS)
    assert _shown(masked) == set()
    assert set(owner_ids).isdisjoint(other_ids)
    work.clear()
    assert _read(rows) == (as_written, owner_ids)
    with always_scan():
        assert _read(rows) == (masked, other_ids)
    assert work["render"] == 0


def test_a_page_as_written_vouches_for_itself_once_the_store_of_verdicts_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A staged start serves the first page before it opens the store, which that page
    never reads. So the page's second read answers the cursor of its first."""
    rows = _generated_rows(23, 30)
    _, before = _read(rows)
    with always_scan():
        _, masked_before = _read(rows)
    keyed = hmac.new(b"k" * 32, b"rules", hashlib.sha256)
    monkeypatch.setattr(display_verdicts, "mac_base", lambda: keyed)

    _, after = _read(rows)
    with always_scan():
        _, masked_after = _read(rows)

    assert after == before and any(before)
    assert all(a != b for a, b in zip(masked_after, masked_before) if b is not None)


def test_a_label_scanned_in_the_callers_own_scope_is_not_shared_across_scopes() -> None:
    """A nudge's label takes the full pass outside the chat seam and none inside it."""
    rows = [
        {
            "role": "user",
            "content": "nudge",
            "ts": "a",
            "meta": {"mid": "m", "banner": f"watching {_CREDENTIALS[0]}"},
        }
    ]
    for _ in range(2):
        outside, _ids = _read(rows)
        assert outside == _unmemoized(rows)
        assert _shown(outside) == set()
        with redaction_seams.output_seam(redaction_seams.CHAT):
            inside, _ids = _read(rows)
            assert inside == _unmemoized(rows)
        assert _shown(inside) == {_CREDENTIALS[0]}


@pytest.mark.parametrize("flip_at", [0, 1, 5, 11])
def test_a_page_the_setting_changed_under_is_masked_whole_and_not_kept(
    monkeypatch: pytest.MonkeyPatch, flip_at: int
) -> None:
    rows: list[dict[str, Any]] = [
        {"role": "assistant", "content": f"{i} token {_CREDENTIALS[i % 3]}", "ts": str(i)}
        for i in range(10)
    ]
    rows += [
        {"role": "chunk", "content": f"streamed {_CREDENTIALS[0]}", "seq": 1},
        {"role": "done", "content": ""},
        {"role": "assistant", "content": f"last {_CREDENTIALS[1]}", "ts": "z"},
    ]
    _read(rows[:5])
    real = wire_render._render_row
    rendered = {"n": 0}

    def turned_on_after(*args: Any, **kwargs: Any) -> str | None:
        fragment = real(*args, **kwargs)
        # Five rows come from the memo, so a position counts from the sixth row.
        if rendered["n"] == max(0, flip_at - 5):
            redaction_seams.publish(False)
        rendered["n"] += 1
        return fragment

    monkeypatch.setattr(wire_render, "_render_row", turned_on_after)
    page, identities = _read(rows)
    assert _shown(page) == set()
    assert identities == [None] * len(identities)
    assert not any(_shown(kept[0]) for kept in wire_render._memo.values())


def test_a_page_the_setting_went_there_and_back_under_keeps_no_masked_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The position reads the same before and after, and one row was masked between."""
    rows = [
        {"role": "assistant", "content": f"{i} token {_CREDENTIALS[i % 3]}", "ts": str(i)}
        for i in range(6)
    ]
    real = wire_render._render_row
    rendered = {"n": 0}

    def masked_once(*args: Any, **kwargs: Any) -> str | None:
        rendered["n"] += 1
        if rendered["n"] != 3:
            return real(*args, **kwargs)
        redaction_seams.publish(False)
        fragment = real(*args, **kwargs)
        redaction_seams.publish(True)
        return fragment

    monkeypatch.setattr(wire_render, "_render_row", masked_once)
    page, identities = _read(rows)
    assert page == _unmemoized(rows)
    assert _shown(page) == set(_CREDENTIALS)
    assert identities == [None] * len(rows)
    assert wire_render.render_memo_info() == (0, 0)


def _with_history(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, count: int) -> tuple[Any, Any]:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("c")
    for i in range(count):
        slot.append("user" if i % 3 == 0 else "assistant", f"message {i} {_CREDENTIALS[i % 3]}")
    slot.drain()
    return state, slot


@pytest.mark.asyncio
async def test_opening_a_chat_again_renders_nothing_again(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, work: Counter[str]
) -> None:
    state, slot = _with_history(tmp_path, monkeypatch, 120)
    async with TestClient(TestServer(_make_app(state))) as client:
        first = await (await client.get("/api/chat/slots/c?limit=50")).text()
        assert len(json.loads(first)["messages"]) == 50
        assert work["render"] == 50
        work.clear()
        assert await (await client.get("/api/chat/slots/c?limit=50")).text() == first
        assert work["render"] == 0
        slot.append("assistant", "one new row")
        slot.drain()
        newer = await (await client.get("/api/chat/slots/c?limit=50")).json()
        assert newer["messages"][-1]["content"] == "one new row"
        assert work["render"] == 1
        assert work["scan"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(("query", "rows"), [("?limit=50&before=90", 50), ("", 120)])
async def test_a_page_a_reader_asks_for_once_is_rendered_with_no_key(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, work: Counter[str], query: str, rows: int
) -> None:
    """An older page and a whole history: a digest per row would be spent for nothing."""
    state, slot = _with_history(tmp_path, monkeypatch, 120)
    async with TestClient(TestServer(_make_app(state))) as client:
        body = await (await client.get(f"/api/chat/slots/c{query}")).json()
    assert [row["content"] for row in body["messages"]] == [
        row["content"] for row in slot.messages[90 - rows if query else 0 : 90 if query else None]
    ]
    assert (work["digest"], work["scan"]) == (0, 0)
    assert wire_render.render_memo_info() == (0, 0)


@pytest.mark.asyncio
async def test_the_owners_page_is_read_by_cursor_until_redaction_is_turned_on(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, slot = _with_history(tmp_path, monkeypatch, 30)

    def echo(cursor: dict[str, Any]) -> str:
        return f"from={cursor['from']}&since={cursor['since']}&digest={cursor['digest']}"

    async with TestClient(TestServer(_make_app(state))) as client:
        plain = await (await client.get("/api/chat/slots/c?limit=10")).json()
        first = await (await client.get("/api/chat/slots/c?limit=10&cursor=1")).json()
        assert first["messages"] == plain["messages"]
        slot.append("assistant", f"new {_CREDENTIALS[0]}")
        slot.drain()
        answer = await client.get(f"/api/chat/slots/c?limit=10&{echo(first['cursor'])}")
        newer = await answer.json()
        assert newer["delta"] == {"from": 20, "since": 29}
        assert newer["messages"][0] == first["messages"][-1]
        assert len(newer["messages"]) == 2

        redaction_seams.publish(False)
        answer = await client.get(f"/api/chat/slots/c?limit=10&{echo(newer['cursor'])}")
        masked = await answer.json()
    kept = [text for text, _ in wire_render._memo.values() if json.loads(text)["role"] != "user"]
    assert kept and not any(map(_shown, kept))
    assert "delta" not in masked
    assert len(masked["messages"]) == 10
    replies = [row["content"] for row in masked["messages"] if row["role"] != "user"]
    assert replies and _shown(json.dumps(replies)) == set()

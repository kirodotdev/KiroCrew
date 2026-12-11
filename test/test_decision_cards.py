"""Decision cards: a Bot's question kept by the gateway, answered as one turn in its own thread.

The answer is asserted on the real ``POST /api/chat`` route, so the text, the tag and the
row mark are what the handler did. Every refusal also leaves the thread as it was: no
row, no turn, and the card still open.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from dashboard_owner_helpers import as_owner

from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.dashboard import card_send, chat_handlers, chat_runner, decision_cards
from kiro_crew.dashboard.handlers import decision_cards as routes
from kiro_crew.history import HUMAN_TURN_META_KEY
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import await_until

KEY = b"k" * 32


def _fields(**over):
    body = {
        "kind": "choose",
        "title": "Which page?",
        "answers": [
            {"id": "a", "label": "Use A", "send": "Go with A"},
            {"id": "b", "label": "Use B", "send": "Go with B", "recommended": True},
        ],
        "later_send": "Later, please",
    }
    body.update(over)
    return decision_cards.validate_open(body)


def _store(tmp_path, clock=None):
    return decision_cards.DecisionCardStore(
        tmp_path / "decision_cards.json",
        clock=(clock or ManualClock()).time,
        key=lambda: KEY,
    )


# ── the card's own rules ──


def _one_answer(label: str) -> dict:
    return {"answers": [{"id": "a", "label": label, "send": "Go"}]}


@pytest.mark.parametrize(
    ("field", "limit", "over"),
    [
        ("title", decision_cards.TITLE_MAX_CHARS, lambda text: {"title": text}),
        ("subtitle", decision_cards.SUBTITLE_MAX_CHARS, lambda text: {"subtitle": text}),
    ],
)
@pytest.mark.parametrize("char", ["x", "选"], ids=["latin", "chinese"])
def test_a_short_field_is_taken_at_its_limit_and_refused_one_past_it(field, limit, over, char):
    """Counted in characters (code points), so a Chinese line has the same room."""
    at = _fields(**over(char * limit))
    assert char * limit in json.dumps(at, ensure_ascii=False)
    with pytest.raises(decision_cards.CardError) as refused:
        _fields(**over(char * (limit + 1)))
    assert refused.value.status == 400 and refused.value.code == "invalid_card"
    assert str(refused.value) == (
        f"{field} is {limit + 1} characters; the limit is {limit}. "
        "Shorten it and put the detail in this chat."
    )


@pytest.mark.parametrize(
    ("char", "fits"),
    [("x", 24), ("选", 12), ("Ｆ", 12), ("🚀", 12), ("❤", 12), ("❤\ufe0f", 12)],
    ids=["latin", "chinese", "full-width", "emoji", "text-emoji", "emoji-selector"],
)
def test_a_label_is_measured_by_how_wide_it_draws(char, fits):
    """A wide character counts 2: the open card's button holds 24 Latin letters or 12 Chinese."""
    assert char * fits in json.dumps(_fields(**_one_answer(char * fits)), ensure_ascii=False)
    with pytest.raises(decision_cards.CardError) as refused:
        _fields(**_one_answer(char * (fits + 1)))
    assert refused.value.status == 400 and refused.value.code == "invalid_card"
    assert str(refused.value).startswith(
        f"answers[0].label is {(fits + 1) * (24 // fits)} units wide; the limit is 24"
    )


def test_a_label_of_24_chinese_characters_is_refused_not_cut():
    with pytest.raises(decision_cards.CardError) as refused:
        _fields(**_one_answer("选" * 24))
    assert "answers[0].label is 48 units wide; the limit is 24" in str(refused.value)


@pytest.mark.parametrize("label", ["Ship B (Recommended)", "recommended", "B 推荐"])
def test_a_label_that_calls_itself_recommended_is_refused_with_the_flag_to_use(label):
    with pytest.raises(decision_cards.CardError) as refused:
        _fields(**_one_answer(label))
    assert str(refused.value) == (
        "answers[0].label names itself recommended. "
        "Take the word out of the label and set recommended: true."
    )


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        ({"kind": "approve"}, "kind"),
        ({"kind": []}, "kind"),
        ({"kind": {}}, "kind"),
        ({"look": "neon"}, "look"),
        ({"look": []}, "look"),
        ({"look": {}}, "look"),
        ({"answers": []}, "answers"),
        ({"answers": [{"id": f"x{i}", "label": "L", "send": "S"} for i in range(5)]}, "answers"),
        ({"answers": [{"id": "Bad Id", "label": "L", "send": "S"}]}, "id"),
        ({"answers": [{"id": "later", "label": "L", "send": "S"}]}, "taken"),
        ({"answers": [{"id": "a", "label": "L", "send": "S"}] * 2}, "taken"),
        ({"answers": [{"id": "a", "label": "x" * 25, "send": "S"}]}, "label"),
        ({"answers": [{"id": "a", "label": "L", "send": "s" * 601}]}, "send"),
        (
            {
                "answers": [
                    {"id": "a", "label": "A", "send": "A", "recommended": True},
                    {"id": "b", "label": "B", "send": "B", "recommended": True},
                ]
            },
            "recommended",
        ),
        ({"title": ""}, "title"),
        ({"title": "two\nlines"}, "title"),
        ({"body_html": "<html><body>x</body></html>"}, "body_html"),
        ({"body_html": "<p>\ud800</p>"}, "body_html"),
        ({"body_html": "<p>" + "x" * decision_cards.BODY_MAX_BYTES + "</p>"}, "body_html"),
        # The chat renderer would run a widget block in a scripted frame.
        ({"body_html": '<mcwidget title="E">\n<script>x()</script>\n</mcwidget>'}, "mcwidget"),
        ({"body_html": "<p>a</p>\n< MCWidget >\n<p>b</p>"}, "mcwidget"),
        ({"body_html": "<p>a</p></mcwidget>"}, "mcwidget"),
    ],
)
def test_a_card_that_breaks_a_rule_is_refused_with_a_reason(over, needle):
    with pytest.raises(decision_cards.CardError) as err:
        _fields(**over)
    assert err.value.status == 400
    assert err.value.code == "invalid_card"
    assert needle in err.value.message


def test_hidden_characters_are_stripped_from_the_words_the_host_draws():
    fields = _fields(
        title="Which\u200b page?",
        answers=[{"id": "a", "label": "Use\x07 A", "send": "Go\u202e with A"}],
    )
    assert fields["title"] == "Which page?"
    assert fields["answers"][0]["label"] == "Use A"
    assert fields["answers"][0]["send"] == "Go with A"
    assert fields["look"] == decision_cards.DEFAULT_LOOK


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 7, 121, 200])
async def test_no_count_of_open_cards_is_refused_and_a_restart_reads_them_all(tmp_path, count):
    """No cap per chat or per gateway: the file's size is the only bound on the total."""
    store = _store(tmp_path)
    for i in range(count):
        # Half in one Bot's chat, the rest one per Bot.
        name = "ada" if i % 2 == 0 else f"b{i}"
        await _locked(
            store,
            store.open_card,
            slot_key=f"member-{name}",
            owner_kind="bot",
            owner_name=name,
            session_key="s",
            fields=_fields(),
        )
    assert len(store.list_open()) == count
    assert await store.flush() is True
    after = _store(tmp_path)
    await after.warm()
    assert len(after.list_open()) == count


@pytest.mark.asyncio
async def test_a_retried_open_with_the_same_id_is_one_card(tmp_path):
    store = _store(tmp_path)
    cid = "c" * 32
    first, created = await _locked(
        store,
        store.open_card,
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(),
        card_id=cid,
    )
    again, again_created = await _locked(
        store,
        store.open_card,
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(),
        card_id=cid,
    )
    assert first is again and len(store.list_open()) == 1
    assert created is True and again_created is False
    with pytest.raises(decision_cards.CardError):
        await _locked(
            store,
            store.open_card,
            slot_key="member-bob",
            owner_kind="bot",
            owner_name="bob",
            session_key="t",
            fields=_fields(),
            card_id=cid,
        )


@pytest.mark.asyncio
async def test_unanswered_cards_survive_a_restart_and_a_sending_one_stays_sending(tmp_path):
    store = _store(tmp_path)
    rec = (
        await _locked(
            store,
            store.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
    )[0]
    sent = (
        await _locked(
            store,
            store.open_card,
            slot_key="member-bob",
            owner_kind="bot",
            owner_name="bob",
            session_key="t",
            fields=_fields(),
        )
    )[0]
    await _locked(store, store.reserve, sent["card_id"])
    await store.flush()
    after = _store(tmp_path)
    await after.warm()
    # The card being answered stays ``sending``: not listed, not answerable.
    assert [r["card_id"] for r in after.sending()] == [sent["card_id"]]
    assert after.get_open(sent["card_id"]) is None
    (card,) = after.list_open()
    assert card["card_id"] == rec["card_id"]
    assert card["title"] == "Which page?"
    # The list never carries the Bot's page or the session key.
    assert "body_html" not in card and "session_key" not in card


@pytest.mark.asyncio
async def test_a_record_the_gateway_did_not_write_is_dropped_on_load(tmp_path):
    store = _store(tmp_path)
    (
        await _locked(
            store,
            store.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
    )[0]
    (
        await _locked(
            store,
            store.open_card,
            slot_key="member-bob",
            owner_kind="bot",
            owner_name="bob",
            session_key="t",
            fields=_fields(),
        )
    )[0]
    await store.flush()
    path = tmp_path / "decision_cards.json"
    raw = json.loads(path.read_text())
    raw["cards"][0]["owner_name"] = "mallory"
    path.write_text(json.dumps(raw))
    after = _store(tmp_path)
    await after.warm()
    assert [c["owner_name"] for c in after.list_open()] == ["bob"]


def _tamper_with_malformed_records(tmp_path):
    """Add a record whose MAC is not hex and one holding a lone surrogate to the file."""
    path = tmp_path / "decision_cards.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    good = raw["cards"][0]
    raw["cards"].append({**good, "card_id": "e" * 32, "mac": "\u00e9"})
    raw["cards"].append({**good, "card_id": "f" * 32, "title": "\ud800", "mac": "0" * 64})
    # ensure_ascii writes the surrogate as an escape, which json.loads reads back as one.
    path.write_text(json.dumps(raw), encoding="utf-8")


@pytest.mark.asyncio
async def test_a_malformed_mac_or_unencodable_record_is_dropped_and_the_rest_load(tmp_path):
    store = _store(tmp_path)
    rec = (
        await _locked(
            store,
            store.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
    )[0]
    await store.flush()
    _tamper_with_malformed_records(tmp_path)
    after = _store(tmp_path)
    await after.warm()
    assert [c["card_id"] for c in after.list_open()] == [rec["card_id"]]


@pytest.mark.asyncio
async def test_an_open_that_would_outgrow_the_file_a_restart_reads_is_refused(
    tmp_path, monkeypatch
):
    """Escaped backslashes double a page's size on disk; the open that would pass the
    read limit is refused, so the gateway always reads back the file it wrote."""
    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", 64 * 1024)
    store = _store(tmp_path)
    fields = _fields(body_html="<p>" + "\\" * 8000 + "</p>")
    opened = 0
    # Each card is about 16 KB on disk, so the 64 KiB limit is met within a few opens;
    # the bound only stops the loop if the refusal never comes.
    attempts = 64
    with pytest.raises(decision_cards.CardError) as err:
        for i in range(attempts):
            await _locked(
                store,
                store.open_card,
                slot_key=f"member-b{i}",
                owner_kind="bot",
                owner_name=f"b{i}",
                session_key="s",
                fields=fields,
            )
            opened += 1
    assert err.value.code == "decision_card_limit"
    assert 0 < opened < attempts
    assert "withdraw one or shrink body_html" in err.value.message
    assert len(store.list_open()) == opened
    assert await store.flush() is True
    path = tmp_path / "decision_cards.json"
    assert path.stat().st_size <= decision_cards.STORE_FILE_MAX
    after = _store(tmp_path)
    await after.warm()
    assert len(after.list_open()) == opened


@pytest.mark.asyncio
async def test_one_chat_cannot_take_the_whole_store(tmp_path, monkeypatch):
    """One Bot's cards stop at its share; another Bot can still open, and a chat's first
    card always fits."""
    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", 256 * 1024)
    monkeypatch.setattr(decision_cards, "BOT_SHARE_MAX", 48 * 1024)
    store = _store(tmp_path)
    fields = _fields(body_html="<p>" + "x" * 15000 + "</p>")

    async def open_in(slot: str) -> None:
        await _locked(
            store,
            store.open_card,
            slot_key=slot,
            owner_kind="bot",
            owner_name=slot,
            session_key="s",
            fields=fields,
        )

    opened = 0
    with pytest.raises(decision_cards.CardError) as err:
        for _ in range(16):
            await open_in("member-ada")
            opened += 1
    assert err.value.code == "decision_card_bot_limit"
    assert 1 < opened < 16
    await open_in("member-bob")
    assert {c["slot"] for c in store.list_open()} == {"member-ada", "member-bob"}


@pytest.mark.asyncio
async def test_a_chat_that_writes_chinese_gets_the_same_share(tmp_path, monkeypatch):
    """The share is measured in the bytes the file stores, not in escaped JSON."""
    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", 512 * 1024)
    monkeypatch.setattr(decision_cards, "BOT_SHARE_MAX", 96 * 1024)

    async def fill(text: str) -> int:
        store = _store(tmp_path / str(len(text)))
        fields = _fields(body_html=f"<p>{text}</p>")
        opened = 0
        with pytest.raises(decision_cards.CardError):
            for _ in range(32):
                await _locked(
                    store,
                    store.open_card,
                    slot_key="member-ada",
                    owner_kind="bot",
                    owner_name="ada",
                    session_key="s",
                    fields=fields,
                )
                opened += 1
        return opened

    # 15,000 UTF-8 bytes each: 15,000 Latin letters or 5,000 Chinese characters.
    assert await fill("选" * 5000) == await fill("x" * 15000)


@pytest.mark.asyncio
async def test_an_open_leaves_room_for_every_card_to_be_answered(tmp_path, monkeypatch):
    """An answer writes ``sending`` (three bytes longer than ``open``) with no size check
    of its own, so the open measures the file as if every open card were being answered."""
    probe = _store(tmp_path / "probe")
    await _locked(
        probe,
        probe.open_card,
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(),
    )
    open_size = len(probe._serialize(decision_cards._SIZE_KEY).encode("utf-8"))
    growth = len(decision_cards.STATUS_SENDING) - len(decision_cards.STATUS_OPEN)

    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", open_size + growth - 1)
    tight = _store(tmp_path / "tight")
    with pytest.raises(decision_cards.CardError) as err:
        await _locked(
            tight,
            tight.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
    assert err.value.code == "decision_card_limit"

    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", open_size + growth)
    store = _store(tmp_path)
    rec, _ = await _locked(
        store,
        store.open_card,
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(),
    )
    await _locked(store, store.reserve, rec["card_id"])
    assert await store.flush() is True
    assert (tmp_path / "decision_cards.json").stat().st_size <= decision_cards.STORE_FILE_MAX
    after = _store(tmp_path)
    await after.warm()
    assert after.get(rec["card_id"])["status"] == decision_cards.STATUS_SENDING


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["open", "reserve", "finish", "withdraw", "restore", "expire"])
async def test_no_change_writes_a_file_a_restart_cannot_read(tmp_path, monkeypatch, change):
    """The writer refuses a payload over the read limit, whatever change made it: the file
    on disk stays as it was and still loads, and a strict flush reports checkpoint_failed."""
    clock = ManualClock()
    store = _store(tmp_path, clock)
    kept, _ = await _locked(
        store,
        store.open_card,
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(),
    )
    other, _ = await _locked(
        store,
        store.open_card,
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(),
    )
    assert await store.flush() is True
    path = tmp_path / "decision_cards.json"
    before = path.read_bytes()
    if change == "open":
        await _locked(
            store,
            store.open_card,
            slot_key="member-bob",
            owner_kind="bot",
            owner_name="bob",
            session_key="t",
            fields=_fields(),
        )
    elif change == "reserve":
        await _locked(store, store.reserve, kept["card_id"])
    elif change == "finish":
        await _locked(store, store.reserve, kept["card_id"])
        await _locked(store, store.finish, kept["card_id"])
    elif change == "withdraw":
        await _locked(store, store.withdraw, kept["card_id"], "member-ada")
    elif change == "restore":
        await _locked(
            store,
            store._put_back,
            kept["card_id"],
            await _locked(store, store.withdraw, kept["card_id"], "member-ada"),
            0,
        )
        await _locked(store, store.withdraw, other["card_id"], "member-ada")
    else:
        clock.advance(decision_cards.CARD_TTL_SECS + 1)
        assert await _locked(store, store._sweep) is True
    real_max = decision_cards.STORE_FILE_MAX
    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", 16)
    with pytest.raises(decision_cards.CardError) as err:
        await store.flush(strict=True)
    assert err.value.code == "checkpoint_failed"
    assert await store.flush() is False
    assert path.read_bytes() == before
    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", real_max)
    after = _store(tmp_path, clock)
    await after.warm()
    assert set(after._cards) == {kept["card_id"], other["card_id"]}
    # The change is still pending, and lands once a write may succeed again.
    assert await store.flush() is True
    assert path.read_bytes() != before


@pytest.mark.asyncio
async def test_a_card_expires_after_its_ttl(tmp_path):
    clock = ManualClock()
    store = _store(tmp_path, clock)
    (
        await _locked(
            store,
            store.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
    )[0]
    clock.advance(decision_cards.CARD_TTL_SECS - 1)
    assert len(store.list_open()) == 1
    clock.advance(1)
    assert store.list_open() == []


@pytest.mark.asyncio
async def test_a_bot_withdraws_only_its_own_card(tmp_path):
    store = _store(tmp_path)
    rec = (
        await _locked(
            store,
            store.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
    )[0]
    assert await _locked(store, store.withdraw, rec["card_id"], "member-bob") is None
    assert await _locked(store, store.withdraw, rec["card_id"], "member-ada") is rec
    assert store.list_open() == []


def test_a_bots_words_are_redacted_before_anyone_sees_them():
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic()
    fields = _fields(
        subtitle=f"the token is {secret}",
        answers=[{"id": "a", "label": "Use A", "send": f"token={secret}"}],
        body_html=f"<p>{secret}</p>",
    )
    for text in (fields["subtitle"], fields["answers"][0]["send"], fields["body_html"]):
        assert secret not in text


def _encoded(text: str) -> str:
    return "".join(f"&#{ord(ch)};" for ch in text)


@pytest.mark.parametrize(
    "page",
    [
        lambda s: f"<p>{_encoded(s)}</p>",
        lambda s: f"<p>{s[:6]}<b></b>{s[6:]}</p>",
        lambda s: f'<a href="https://x.example/?t={_encoded(s)}">docs</a>',
    ],
    ids=["character-references", "split-by-a-tag", "encoded-in-an-address"],
)
def test_a_page_whose_decoded_text_holds_a_credential_is_refused(page):
    """The dashboard decodes the page (``CardPageText``), so the check reads it decoded."""
    from kiro_crew.testing.synthetic_credentials import github_classic

    with pytest.raises(decision_cards.CardError) as refused:
        _fields(body_html=page(github_classic()))
    assert refused.value.code == "invalid_card"
    assert str(refused.value).startswith("body_html holds a credential or a private link")


@pytest.mark.parametrize(
    "page",
    [
        lambda s: f"<svg><style>{_encoded(s)}</style></svg>",
        lambda s: f"<math><script>{_encoded(s)}</script></math>",
        lambda s: f"<SVG ><desc>{s[:6]}<![CDATA[{s[6:]}]]></desc></SVG>",
        lambda s: f"<!-->{s[:12]}<b></b>{s[12:]}-->",
        lambda s: f"<!--->{s[:12]}<b></b>{s[12:]}-->",
        lambda s: f"<p>{s[:6]}<!x>{s[6:]}</p>",
        lambda s: f"{s[:12]}<table><tr><td>x</td></tr>{s[12:]}</table>",
        lambda s: f"<p>{s[:12]}\x00{s[12:]}</p>",
        lambda s: f"<p>{s[:6]}<?x>{s[6:]}</p>",
        lambda s: f"<table>{_encoded(s)}</table>",
    ],
    ids=[
        "references-in-svg-style",
        "references-in-mathml-script",
        "cdata-in-svg",
        "abrupt-empty-comment",
        "abrupt-dash-comment",
        "declaration",
        "table-moves-text",
        "nul-in-a-token",
        "processing-instruction",
        "unsupported-element",
    ],
)
def test_markup_the_browser_reads_by_other_rules_is_refused(page):
    """A browser reads these by rules the credential check's parser does not follow."""
    from kiro_crew.testing.synthetic_credentials import github_classic

    with pytest.raises(decision_cards.CardError) as refused:
        _fields(body_html=page(github_classic()))
    assert refused.value.code == "invalid_card"
    assert "a page may only use these elements" in str(refused.value)


def test_a_page_of_every_element_the_card_draws_still_opens():
    page = (
        "<h2>Plan</h2><p>One <b>bold</b>, <strong>strong</strong>, <i>i</i>, <em>em</em>"
        "<br>and <code>x</code>.</p><ul><li>a</li></ul><ol><li>b</li></ol>"
        '<pre>a &gt; b</pre><p><a href="https://example.com/docs">docs</a></p>'
    )
    assert _fields(body_html=page)["body_html"] == page


def test_a_page_with_ordinary_character_references_still_opens():
    fields = _fields(
        body_html="<p>Tom &amp; Jerry &lt;3 &#8212; caf&eacute;</p><pre>a &gt; b</pre>"
    )
    assert "Tom &amp; Jerry" in fields["body_html"]


@pytest.mark.asyncio
async def test_a_failed_write_is_kept_dirty_and_strict_raises(tmp_path, monkeypatch):
    store = _store(tmp_path)
    (
        await _locked(
            store,
            store.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
    )[0]

    def boom(*_a):
        raise OSError("disk full")

    with monkeypatch.context() as mp:
        mp.setattr(decision_cards, "_write_locked", boom)
        assert await store.flush() is False
        with pytest.raises(decision_cards.CardError) as err:
            await store.flush(strict=True)
        assert err.value.status == 503
    assert await store.flush() is True
    after = _store(tmp_path)
    await after.warm()
    assert len(after.list_open()) == 1


# ── the answer, on the real POST /api/chat ──


def _add_routes(app):
    app.router.add_get("/api/decision-cards", routes.api_decision_cards_list)
    app.router.add_get("/api/decision-cards/{card_id}/frame", routes.api_decision_card_frame)
    app.router.add_post("/api/agent-decision/open", routes.api_agent_decision_open)
    app.router.add_post(
        "/api/agent-decision/{card_id}/withdraw", routes.api_agent_decision_withdraw
    )
    app.router.add_post("/api/agent-decision/list", routes.api_agent_decision_list)


@pytest.fixture
def env(tmp_path, monkeypatch):
    card_send._reset_rate_limit_for_tests()
    state = _make_state(tmp_path)
    state.owner_id = ""
    slot = state.get_or_create_slot("member-ada", agent="ada", mode="member")
    other = state.get_or_create_slot("member-bob", agent="bob", mode="member")
    for s in (slot, other):
        s._titled = True
        s._auto_tagged = True
    cfg = KiroCrewConfig()
    # The feature's own switch is on: test_decision_cards_preview.py covers it off.
    cfg.dashboard.feature_previews = {decision_cards.PREVIEW: True}
    # One-click sends stay OFF: a decision card's buttons are the host's, not a page's.
    cfg.agents = {"ada": KiroCrewAgentConfig(), "bob": KiroCrewAgentConfig()}
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: cfg)
    bindings = {
        slot.key: {"member": "ada", "slot_key": slot.key, "memory_store": ""},
        other.key: {"member": "bob", "slot_key": other.key, "memory_store": ""},
    }
    monkeypatch.setattr(
        chat_handlers.members_mod, "read_dm_binding_for_slot", lambda key: bindings.get(key)
    )
    monkeypatch.setattr("kiro_crew.dashboard.chat_delivery.start_queue_persist", lambda *a: None)
    monkeypatch.setattr(chat_runner, "_gateway_shutdown_requested", lambda state: False)
    monkeypatch.setattr(chat_runner, "_memory_preparation_pending", lambda state: False)
    turns: list[tuple[str, dict]] = []

    async def fake_run_chat(state, slot, message, **kwargs):
        turns.append((message, kwargs))

    monkeypatch.setattr(chat_handlers, "_run_chat", fake_run_chat)
    frames: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        state, "broadcast_ws_owners", lambda kind, data: frames.append((kind, data)), raising=False
    )
    state._decision_card_store = _store(tmp_path)
    app = as_owner(web.Application())
    app["state"] = state
    app.router.add_post("/api/chat", chat_handlers.api_chat)
    _add_routes(app)
    return state, slot, other, turns, frames, app


async def _locked(store, change, *args, **kwargs):
    """A direct store change, made inside the store's lock as every production path is."""
    async with store.changing():
        return change(*args, **kwargs)


async def _open(state, slot, **over):
    store = decision_cards.store_for(state)
    rec, _ = await _locked(
        store,
        store.open_card,
        slot_key=slot.key,
        owner_kind="bot",
        owner_name=slot.agent,
        session_key=f"dashboard:{slot.key}",
        fields=_fields(**over),
    )
    return rec


def _answer(slot, rec, answer_id="b", **extra):
    return {
        "slot": slot.key,
        "origin": decision_cards.ANSWER_ORIGIN,
        "decision": {
            "card_id": rec["card_id"],
            "answer_id": answer_id,
            "open_id": rec.get("open_id"),
        },
        **extra,
    }


def _user_rows(slot):
    return [r for r in slot.messages if r["role"] == "user"]


@pytest.mark.asyncio
async def test_an_answer_is_one_tagged_turn_with_the_cards_own_text(env):
    state, slot, _, turns, frames, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        # The body's own message is ignored: the words are the card's.
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec, message="rm -rf"))
        assert resp.status == 200
        await asyncio.sleep(0)
    expected = "[Decision card: Which page?] Go with B"
    (row,) = _user_rows(slot)
    assert row["content"] == expected
    assert row["meta"][card_send.CARD_ORIGIN_META_KEY] is True
    assert HUMAN_TURN_META_KEY not in row["meta"]
    ((text, kwargs),) = turns
    assert text == expected
    assert kwargs["_card_origin"] is True
    assert kwargs["_directive_user_origin"] is False
    assert decision_cards.open_cards(state) == []
    kind, frame = frames[-1]
    assert kind == decision_cards.WS_EVENT and frame["cards"] == []


@pytest.mark.asyncio
async def test_a_signed_in_non_owner_is_refused_before_anything_is_read(env, monkeypatch):
    """Every owner-side route checks the caller first, with main's card-send check."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    reads: list[str] = []
    transcript, ready, store_for = (
        decision_cards._answer_on_disk,
        decision_cards.ready,
        decision_cards.store_for,
    )

    def counted(name, fn):
        def wrapper(*a, **k):
            reads.append(name)
            return fn(*a, **k)

        return wrapper

    monkeypatch.setattr(decision_cards, "_answer_on_disk", counted("transcript", transcript))
    monkeypatch.setattr(decision_cards, "ready", counted("ready", ready))
    monkeypatch.setattr(decision_cards, "store_for", counted("store_for", store_for))
    # The send's own reads of the named thread, which run before the card gate.
    monkeypatch.setattr(
        chat_handlers,
        "_loading_refusal",
        counted("_loading_refusal", chat_handlers._loading_refusal),
    )
    monkeypatch.setattr(
        chat_handlers,
        "load_window_off_loop",
        counted("load_window_off_loop", chat_handlers.load_window_off_loop),
    )
    stranger = {"X-Test-User": "someone-else"}
    unknown = "f" * 32
    async with TestClient(TestServer(app)) as client:

        async def both(send):
            real, missing = await send(rec["card_id"]), await send(unknown)
            return (real.status, await real.json()), (missing.status, await missing.json())

        for answer_id in ("b", decision_cards.LATER_ANSWER_ID):
            real, missing = await both(
                lambda cid, a=answer_id: client.post(
                    "/api/chat?ws=1",
                    json=_answer(slot, {"card_id": cid}, answer_id=a),
                    headers=stranger,
                )
            )
            assert real == missing
            assert real[0] == 403 and real[1]["code"] == "card_origin_not_allowed"
        real, missing = await both(
            lambda cid: client.get(f"/api/decision-cards/{cid}/frame", headers=stranger)
        )
        assert real == missing and real[0] == 403 and real[1]["code"] == "owner_only"
        listed = await client.get("/api/decision-cards", headers=stranger)
        assert listed.status == 403 and (await listed.json())["code"] == "owner_only"
    assert reads == []
    assert turns == [] and _user_rows(slot) == []
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]


@pytest.mark.asyncio
async def test_an_answer_with_a_send_id_echoes_its_row_to_the_tabs(env, monkeypatch):
    state, slot, _, _, _, app = env
    echoed: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        state, "broadcast_ws", lambda kind, data: echoed.append((kind, data)), raising=False
    )
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec, meta={"sendId": "s-1"}))
        assert resp.status == 200
        await asyncio.sleep(0)
    rows = [data for kind, data in echoed if kind == "chat_message"]
    assert [r["content"] for r in rows] == ["[Decision card: Which page?] Go with B"]


@pytest.mark.parametrize(
    ("committed", "status", "body", "open_after"),
    [
        (True, 202, {"queued": True}, 0),
        (True, 200, {"ok": True}, 0),
        # Written, then the session closed: the row is in the thread.
        (True, 409, {"code": "slot_closed"}, 0),
        # A Stop or Pause all held the turn after the row was written.
        (True, 200, {"stopped": True}, 0),
        (False, 409, {"code": "x"}, 1),
        (False, 503, {"code": "x"}, 1),
    ],
)
@pytest.mark.asyncio
async def test_an_answer_is_open_again_only_on_a_refusal_before_its_row(
    env, committed, status, body, open_after
):
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    store = decision_cards.store_for(state)
    await _locked(store, store.reserve, rec["card_id"])
    request = {
        decision_cards.ANSWER_REQUEST_KEY: rec["card_id"],
        decision_cards.ANSWER_OPEN_KEY: store.get(rec["card_id"])["open_id"],
    }
    if committed:
        request[decision_cards.ANSWER_COMMITTED_KEY] = True
    request_obj = type(
        "R", (), {"get": lambda self, k, d=None: request.get(k, d), "app": {"state": state}}
    )()
    await decision_cards.after_chat_send(request_obj, web.json_response(body, status=status))
    assert len(decision_cards.open_cards(state)) == open_after
    # Nothing finishes on the receipt: a card not open again waits for its row.
    assert [r["card_id"] for r in store.sending()] == ([] if open_after else [rec["card_id"]])


@pytest.mark.asyncio
async def test_a_card_is_listed_while_its_bots_tab_is_not_open(env):
    """After a restart a Bot's tab comes back only when someone opens it; its card shows first."""
    state, slot, _, _, _, _ = env
    rec = await _open(state, slot)
    del state._slots[slot.key]
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]


@pytest.mark.asyncio
async def test_the_later_answer_sends_the_cards_later_text(env):
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "later"))
        assert resp.status == 200
        await asyncio.sleep(0)
    ((text, _),) = turns
    assert text == "[Decision card: Which page?] Later, please"


@pytest.mark.asyncio
async def test_a_card_never_answers_an_open_tool_approval(env):
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    future = asyncio.get_running_loop().create_future()
    slot._approval_futures["req-1"] = future
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert resp.status == 409
        assert (await resp.json())["code"] == "card_send_pending_decision"
    assert not future.done()
    assert turns == [] and _user_rows(slot) == []
    # The card is still there to answer once the approval is settled.
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]
    future.cancel()


@pytest.mark.asyncio
async def test_a_card_never_reaches_another_bots_thread(env):
    state, slot, other, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json={**_answer(slot, rec), "slot": other.key})
        assert resp.status == 403
        assert (await resp.json())["code"] == "card_target_invalid"
        plain = state.get_or_create_slot("chat-1")
        resp = await client.post("/api/chat?ws=1", json={**_answer(slot, rec), "slot": plain.key})
        assert resp.status == 403
    assert turns == [] and _user_rows(other) == [] and _user_rows(slot) == []
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
async def test_a_second_tab_cannot_answer_the_same_card_again(env):
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
        second = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "a"))
        # ``sending`` until its row is on disk.
        assert second.status == 409
        assert (await second.json())["code"] == "decision_card_answering"
    assert len(turns) == 1


@pytest.mark.asyncio
async def test_a_card_being_answered_refuses_a_second_answer(env):
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    await _locked(
        decision_cards.store_for(state), decision_cards.store_for(state).reserve, rec["card_id"]
    )
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert resp.status == 409
        assert (await resp.json())["code"] == "decision_card_answering"
    assert turns == []


@pytest.mark.asyncio
async def test_an_unknown_answer_and_a_missing_card_are_refused(env):
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        bad = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "zzz"))
        assert bad.status == 400
        gone = await client.post("/api/chat?ws=1", json=_answer(slot, {"card_id": "0" * 32}, "a"))
        assert gone.status == 404
        empty = await client.post(
            "/api/chat?ws=1",
            json={"slot": slot.key, "origin": decision_cards.ANSWER_ORIGIN},
        )
        assert empty.status == 404
    assert turns == []
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
async def test_only_the_owners_dashboard_may_answer(env):
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        stranger = await client.post(
            "/api/chat?ws=1", json=_answer(slot, rec), headers={"X-Test-User": "someone-else"}
        )
        assert stranger.status == 403
        app_token = await client.post(
            "/api/chat?ws=1", json=_answer(slot, rec), headers={"X-Test-App": "some-app"}
        )
        assert app_token.status in (403, 404)
    assert turns == []
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
async def test_a_shared_crew_teammate_answers_like_the_owner(env, monkeypatch):
    """A teammate passes every owner gate on main, the card send's included."""
    from kiro_crew.dashboard.handlers import source_providers

    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    monkeypatch.setattr(
        source_providers,
        "is_owner_dashboard_request",
        lambda request: request.get("user") in ("local-app", "relay:teammate"),
    )
    monkeypatch.setattr(
        routes, "is_owner_dashboard_request", source_providers.is_owner_dashboard_request
    )
    async with TestClient(TestServer(app)) as client:
        listed = await client.get("/api/decision-cards", headers={"X-Test-User": "relay:teammate"})
        assert listed.status == 200
        resp = await client.post(
            "/api/chat?ws=1", json=_answer(slot, rec), headers={"X-Test-User": "relay:teammate"}
        )
        assert resp.status == 200
        await asyncio.sleep(0)
    assert len(turns) == 1


def _stored_status(tmp_path):
    raw = json.loads((tmp_path / "decision_cards.json").read_text(encoding="utf-8"))
    return {c["card_id"]: c["status"] for c in raw["cards"]}


def _decision_rows(slot):
    return [r for r in _user_rows(slot) if r["content"].startswith("[Decision card")]


@pytest.mark.asyncio
async def test_a_restart_after_the_answer_landed_never_offers_the_card_again(
    env, tmp_path, monkeypatch
):
    """The gateway stops before ``after_chat_send`` ran: the row in the thread settles it."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()

    async def stopped(request, resp):  # the process ended before the send settled
        return None

    async with TestClient(TestServer(app)) as client:
        with monkeypatch.context() as mp:
            mp.setattr(decision_cards, "after_chat_send", stopped)
            assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
            await asyncio.sleep(0)
        (row,) = _decision_rows(slot)
        assert row["meta"][decision_cards.CARD_ID_META_KEY] == rec["card_id"]
        assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
        # The restart: a new store read from the file; the thread saved the row it wrote.
        state.flush_slot_now(slot)
        state._decision_card_store = _store(tmp_path)
        listed = await client.get("/api/decision-cards")
        assert (await listed.json())["cards"] == []
        again = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "a"))
        assert again.status == 409
        assert await decision_cards.settle_sending(state) is False
        gone = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "a"))
        assert gone.status == 404
    assert len(_decision_rows(slot)) == 1 and len(turns) == 1
    assert _stored_status(tmp_path) == {}


@pytest.mark.asyncio
async def test_a_restart_arms_the_expiry_of_the_open_cards_it_read_back(env, tmp_path):
    """No card changes at startup, yet the tabs must still be told when one expires."""
    state, slot, _, _, frames, _ = env
    clock = ManualClock()
    state._decision_card_store = _store(tmp_path, clock)
    await _open(state, slot)
    await decision_cards.store_for(state).flush()
    state._decision_card_store = _store(tmp_path, clock)
    state._decision_card_expiry_timer = None
    try:
        assert await decision_cards.settle_sending(state) is False
        timer = state._decision_card_expiry_timer
        assert timer is not None
        assert timer.when() - asyncio.get_running_loop().time() > decision_cards.CARD_TTL_SECS - 5
    finally:
        if state._decision_card_expiry_timer is not None:
            state._decision_card_expiry_timer.cancel()
    assert frames == []


@pytest.mark.asyncio
async def test_a_restart_before_the_answer_was_written_keeps_it_sending_until_it_expires(
    env, tmp_path
):
    """The gateway stops between the durable ``sending`` and the chat admission: no
    row says the answer landed and nothing says it was refused, so the card is not
    offered again, and it leaves at its expiry like any card."""
    state, slot, _, turns, _, app = env
    clock = ManualClock()
    state._decision_card_store = _store(tmp_path, clock)
    rec = await _open(state, slot)
    store = decision_cards.store_for(state)
    await _locked(store, store.reserve, rec["card_id"])
    await store.flush(strict=True)
    state._decision_card_store = _store(tmp_path, clock)
    async with TestClient(TestServer(app)) as client:
        listed = await client.get("/api/decision-cards")
        assert (await listed.json())["cards"] == []
        assert await decision_cards.settle_sending(state) is True
        refused = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert refused.status == 409
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
    clock.advance(decision_cards.CARD_TTL_SECS)
    assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {} and turns == []


@pytest.mark.asyncio
async def test_after_a_restart_the_bot_sees_a_card_left_sending_and_can_withdraw_it(
    env, tmp_path, bot_session
):
    """Not reopened: a Shared Crew restart note can still write the answer row later
    (``host_hooks._deliver``). The Bot lists it as ``sending`` and takes it back."""
    state, slot, _, turns, _, app = env
    app.middlewares.append(bot_session)
    clock = ManualClock()
    state._decision_card_store = _store(tmp_path, clock)
    rec = await _open(state, slot)
    store = decision_cards.store_for(state)
    await _locked(store, store.reserve, rec["card_id"])
    await store.flush(strict=True)
    state._decision_card_store = _store(tmp_path, clock)
    async with TestClient(TestServer(app)) as client:
        assert await decision_cards.settle_sending(state) is True
        listed = await client.post("/api/agent-decision/list", headers=_bot())
        (card,) = (await listed.json())["cards"]
        assert card["card_id"] == rec["card_id"]
        assert card["status"] == decision_cards.STATUS_SENDING
        gone = await client.post(f"/api/agent-decision/{rec['card_id']}/withdraw", headers=_bot())
        assert (await gone.json())["withdrawn"] is True
        again = await client.post("/api/agent-decision/list", headers=_bot())
        assert (await again.json())["cards"] == []
    assert _stored_status(tmp_path) == {} and turns == []


@pytest.mark.asyncio
async def test_an_answer_that_cannot_be_saved_as_taken_is_refused(env, tmp_path, monkeypatch):
    state, slot, _, turns, frames, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()

    def boom(*_a):
        raise OSError("disk full")

    async with TestClient(TestServer(app)) as client:
        with monkeypatch.context() as mp:
            mp.setattr(decision_cards, "_write_locked", boom)
            resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
            assert resp.status == 503
            assert (await resp.json())["code"] == "checkpoint_failed"
    assert turns == [] and _user_rows(slot) == []
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]
    # A tab that listed the cards while it was reserved learns it is open again.
    assert [c["card_id"] for c in frames[-1][1]["cards"]] == [rec["card_id"]]


@pytest.mark.asyncio
async def test_a_caller_cannot_name_a_decision_card_through_meta(env):
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    assert decision_cards.CARD_ID_META_KEY in chat_handlers.RESERVED_ROW_META_KEYS
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/chat?ws=1",
            json={
                "slot": slot.key,
                "message": "B, thanks",
                "meta": {decision_cards.CARD_ID_META_KEY: rec["card_id"]},
            },
        )
        assert resp.status == 200
        await asyncio.sleep(0)
    (row,) = _user_rows(slot)
    assert decision_cards.CARD_ID_META_KEY not in (row.get("meta") or {})


@pytest.mark.asyncio
async def test_a_refused_answer_leaves_the_card_open_on_disk(env, tmp_path):
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()
    future = asyncio.get_running_loop().create_future()
    slot._approval_futures["req-1"] = future
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 409
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_OPEN}
    future.cancel()


@pytest.mark.asyncio
async def test_a_send_refused_after_the_reserve_writes_the_card_open_again(env, tmp_path):
    state, slot, _, _, _, _ = env
    rec = await _open(state, slot)
    store = decision_cards.store_for(state)
    await _locked(store, store.reserve, rec["card_id"])
    await store.flush(strict=True)
    request = {
        decision_cards.ANSWER_REQUEST_KEY: rec["card_id"],
        decision_cards.ANSWER_OPEN_KEY: store.get(rec["card_id"])["open_id"],
    }
    request_obj = type(
        "R", (), {"get": lambda self, k, d=None: request.get(k, d), "app": {"state": state}}
    )()
    await decision_cards.after_chat_send(request_obj, web.json_response({"code": "x"}, status=409))
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_OPEN}


@pytest.mark.asyncio
async def test_the_persons_own_message_in_the_thread_leaves_its_cards_open(env, tmp_path):
    """Only the Bot, which reads the message, withdraws a card the message settles."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json={"slot": slot.key, "message": "B, thanks"})
        assert resp.status == 200
        await asyncio.sleep(0)
    assert len(turns) == 1
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_OPEN}


@pytest.mark.asyncio
async def test_a_tampered_store_never_breaks_a_persons_own_message(env, tmp_path):
    """Malformed records are dropped one by one on load; the send still goes through."""
    state, slot, _, turns, _, app = env
    await _open(state, slot)
    await decision_cards.store_for(state).flush()
    _tamper_with_malformed_records(tmp_path)
    state._decision_card_store = _store(tmp_path)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json={"slot": slot.key, "message": "B, thanks"})
        assert resp.status == 200
        await asyncio.sleep(0)
    assert len(turns) == 1
    # The one card that loads is still open: the person's message answers no card.
    await decision_cards.ready(state)
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
async def test_a_dashboard_cards_own_send_is_unchanged_and_still_needs_its_switch(env):
    """The decision path skips the per-Bot switch; the Dashboard card path does not."""
    state, slot, _, turns, _, app = env
    await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/chat?ws=1",
            json={"slot": slot.key, "message": "hi", "origin": card_send.CARD_ORIGIN},
        )
        assert resp.status == 403
        assert (await resp.json())["code"] == "card_send_off"
    assert turns == []
    assert len(decision_cards.open_cards(state)) == 1


# ── the routes ──


@pytest.fixture
def bot_session(monkeypatch, env):
    """The transport attests ``dashboard:member-ada`` as Bot ``ada``'s own thread.

    The thread is on disk, as one whose Bot is in a turn is: a card names its transcript.
    """
    for thread in (env[1], env[2]):
        thread.append("assistant", "On it.")
        assert env[0].flush_slot_now(thread)

    @web.middleware
    async def internal(request, handler):
        request["internal_auth"] = request.headers.get("X-Test-Internal") == "1"
        return await handler(request)

    monkeypatch.setattr(
        routes, "session_key_is_attested", lambda request, key: key.startswith("dashboard:")
    )

    def identity(key):
        slot = key.split(":", 1)[-1]
        if not slot.startswith("member-"):
            return None
        return {"slug": slot[len("member-") :], "name": slot[len("member-") :]}

    monkeypatch.setattr("kiro_crew.members_parts.dm_bindings.member_identity_for_session", identity)
    return internal


def _bot(key="dashboard:member-ada"):
    return {"X-Session-Key": key, "X-Test-Internal": "1"}


OPEN = {
    "kind": "go",
    "title": "Ship it?",
    "answers": [{"id": "yes", "label": "Ship it", "send": "Ship it"}],
    "body_html": "<p>green</p>",
}


@pytest.mark.asyncio
async def test_a_bot_opens_reads_back_and_withdraws_its_own_card(env, bot_session):
    state, slot, _, _, frames, app = env
    app.middlewares.append(bot_session)
    async with TestClient(TestServer(app)) as client:
        opened = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        assert opened.status == 200
        card_id = (await opened.json())["card_id"]
        assert frames[-1][1]["cards"][0]["card_id"] == card_id
        listed = await (await client.get("/api/decision-cards")).json()
        (card,) = listed["cards"]
        assert (
            card["owner_kind"] == "bot"
            and card["owner_name"] == "ada"
            and card["slot"] == slot.key
            and card["has_body"] is True
        )
        frame = await client.get(f"/api/decision-cards/{card_id}/frame?open={card['open_id']}")
        page = await frame.json()
        assert page == {"html": "<p>green</p>"}
        # Another Bot cannot take it back.
        other = await client.post(
            f"/api/agent-decision/{card_id}/withdraw", headers=_bot("dashboard:member-bob")
        )
        assert (await other.json())["withdrawn"] is False
        mine = await client.post(f"/api/agent-decision/{card_id}/withdraw", headers=_bot())
        assert (await mine.json())["withdrawn"] is True
        assert (await (await client.get("/api/decision-cards")).json())["cards"] == []


@pytest.mark.asyncio
async def test_the_read_and_the_frame_name_their_list_with_one_rising_version(env, bot_session):
    _, _, _, _, frames, app = env
    app.middlewares.append(bot_session)
    async with TestClient(TestServer(app)) as client:
        before = await (await client.get("/api/decision-cards")).json()
        opened = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        card_id = (await opened.json())["card_id"]
        after_open = await (await client.get("/api/decision-cards")).json()
        assert {k: frames[-1][1][k] for k in ("epoch", "seq")} == {
            k: after_open[k] for k in ("epoch", "seq")
        }
        await client.post(f"/api/agent-decision/{card_id}/withdraw", headers=_bot())
        after_withdraw = await (await client.get("/api/decision-cards")).json()
    assert before["epoch"] == after_open["epoch"] == after_withdraw["epoch"]
    assert before["seq"] < after_open["seq"] < after_withdraw["seq"]
    assert frames[-1][1]["seq"] == after_withdraw["seq"]


@pytest.mark.asyncio
async def test_an_open_from_anything_but_a_bots_attested_thread_is_refused(env, bot_session):
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    async with TestClient(TestServer(app)) as client:
        no_internal = await client.post(
            "/api/agent-decision/open", json=OPEN, headers={"X-Session-Key": "dashboard:member-ada"}
        )
        assert no_internal.status == 403
        unattested = await client.post(
            "/api/agent-decision/open", json=OPEN, headers=_bot("slack:123")
        )
        assert unattested.status == 403
        plain = state.get_or_create_slot("chat-1")
        not_a_bot = await client.post(
            "/api/agent-decision/open", json=OPEN, headers=_bot(f"dashboard:{plain.key}")
        )
        assert not_a_bot.status == 403
        assert (await not_a_bot.json())["code"] == "not_a_bot_thread"
    assert decision_cards.open_cards(state) == []


@pytest.mark.asyncio
async def test_an_open_that_cannot_be_saved_is_refused_and_not_listed(
    env, bot_session, monkeypatch
):
    state, slot, _, _, frames, app = env
    app.middlewares.append(bot_session)

    def boom(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(decision_cards, "_write_locked", boom)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        assert resp.status == 503
        assert (await resp.json())["code"] == "checkpoint_failed"
    assert decision_cards.open_cards(state) == []
    assert frames == []


@pytest.mark.asyncio
async def test_an_open_is_not_readable_until_it_is_saved(env, bot_session, monkeypatch):
    state, slot, _, turns, frames, app = env
    app.middlewares.append(bot_session)
    cid = "e" * 32
    store = decision_cards.store_for(state)
    real_flush = store.flush
    started, finish = asyncio.Event(), asyncio.Event()

    async def held_flush(*, strict=False):
        # The open's write is held here; no read path flushes.
        started.set()
        await finish.wait()
        return await real_flush(strict=strict)

    def boom(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(decision_cards, "_write_locked", boom)
    monkeypatch.setattr(store, "flush", held_flush)
    async with TestClient(TestServer(app)) as client:
        opening = asyncio.ensure_future(
            client.post("/api/agent-decision/open", json={**OPEN, "card_id": cid}, headers=_bot())
        )
        try:
            await await_until(started)
            # Bounded: an answer that reserved the held card would wait on its write.
            listed = await await_until(asyncio.ensure_future(client.get("/api/decision-cards")))
            listed = await listed.json()
            frame = await await_until(
                asyncio.ensure_future(client.get(f"/api/decision-cards/{cid}/frame"))
            )
            answer = await await_until(
                asyncio.ensure_future(
                    client.post(
                        "/api/chat?ws=1", json=_answer(slot, {"card_id": cid}, answer_id="yes")
                    )
                )
            )
        finally:
            finish.set()
        resp = await await_until(opening)
        assert resp.status == 503
    assert listed["cards"] == [] and frame.status == 404 and answer.status == 404
    assert turns == [] and frames == [] and decision_cards.open_cards(state) == []


@pytest.mark.asyncio
async def test_no_open_takes_the_room_of_a_withdrawal_still_being_written(
    env, bot_session, monkeypatch
):
    """A failed withdrawal puts its card back, so its write holds the lock an open takes."""
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    store = decision_cards.store_for(state)
    held: list[bool] = []
    real_write = decision_cards._write_locked

    def write(path, payload):
        held.append(store.open_lock.locked())
        real_write(path, payload)

    async with TestClient(TestServer(app)) as client:
        opened = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        card_id = (await opened.json())["card_id"]
        monkeypatch.setattr(decision_cards, "_write_locked", write)
        resp = await client.post(f"/api/agent-decision/{card_id}/withdraw", headers=_bot())
        assert resp.status == 200
    assert held and held[0] is True


@pytest.mark.asyncio
async def test_a_withdrawal_that_cannot_be_saved_tells_the_tabs_the_card_is_back(
    env, bot_session, monkeypatch
):
    state, slot, _, _, frames, app = env
    app.middlewares.append(bot_session)

    def boom(*_a):
        raise OSError("disk full")

    async with TestClient(TestServer(app)) as client:
        opened = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        card_id = (await opened.json())["card_id"]
        monkeypatch.setattr(decision_cards, "_write_locked", boom)
        sent = len(frames)
        resp = await client.post(f"/api/agent-decision/{card_id}/withdraw", headers=_bot())
        assert resp.status == 503
    # A tab that listed the cards during the failed write saw it gone: it is told again.
    assert len(frames) == sent + 1
    assert [c["card_id"] for c in frames[-1][1]["cards"]] == [card_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [0, 1, 2])
async def test_a_withdrawal_that_cannot_be_saved_puts_the_card_back_in_its_place(
    env, bot_session, monkeypatch, which
):
    """The list stays oldest first: the card goes back where it stood, not to the end."""
    state, slot, _, _, frames, app = env
    app.middlewares.append(bot_session)
    ids = [c * 32 for c in "abc"]

    def boom(*_a):
        raise OSError("disk full")

    async with TestClient(TestServer(app)) as client:
        for cid in ids:
            opened = await client.post(
                "/api/agent-decision/open", json={**OPEN, "card_id": cid}, headers=_bot()
            )
            assert opened.status == 200
        monkeypatch.setattr(decision_cards, "_write_locked", boom)
        resp = await client.post(f"/api/agent-decision/{ids[which]}/withdraw", headers=_bot())
        assert resp.status == 503
    assert [c["card_id"] for c in frames[-1][1]["cards"]] == ids
    assert list(decision_cards.store_for(state)._cards) == ids


@pytest.mark.asyncio
async def test_a_retried_open_of_a_card_already_in_the_file_succeeds_when_its_write_fails(
    env, bot_session, monkeypatch
):
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    cid = "d" * 32
    async with TestClient(TestServer(app)) as client:
        first = await client.post(
            "/api/agent-decision/open", json={**OPEN, "card_id": cid}, headers=_bot()
        )
        assert first.status == 200

        def boom(*_a):
            raise OSError("disk full")

        monkeypatch.setattr(decision_cards, "_write_locked", boom)
        await _locked(
            decision_cards.store_for(state), decision_cards.store_for(state)._change, "e" * 32
        )
        retry = await client.post(
            "/api/agent-decision/open", json={**OPEN, "card_id": cid}, headers=_bot()
        )
        # The card is in the file: the retry is told it is open, though this write failed.
        assert retry.status == 200
        assert (await retry.json())["card_id"] == cid
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [cid]


@pytest.mark.asyncio
async def test_a_seventh_card_from_one_bot_opens_on_the_route(env, bot_session):
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    async with TestClient(TestServer(app)) as client:
        for _ in range(7):
            assert (
                await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
            ).status == 200
        bob = await client.post(
            "/api/agent-decision/open", json=OPEN, headers=_bot("dashboard:member-bob")
        )
        assert bob.status == 200
    assert len(decision_cards.open_cards(state)) == 8


@pytest.mark.asyncio
async def test_an_open_past_the_file_limit_tells_the_bot_how_to_act(env, bot_session, monkeypatch):
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", 4 * 1024)
    page = {**OPEN, "body_html": "<p>" + "x" * 1500 + "</p>"}
    async with TestClient(TestServer(app)) as client:
        codes = []
        for _ in range(8):
            resp = await client.post("/api/agent-decision/open", json=page, headers=_bot())
            codes.append(resp.status)
            if resp.status != 200:
                body = await resp.json()
                break
    assert codes[0] == 200 and codes[-1] == 409
    assert body["code"] == "decision_card_limit"
    assert "withdraw one or shrink body_html" in body["error"]
    assert len(decision_cards.open_cards(state)) == codes.count(200)


@pytest.mark.asyncio
async def test_the_reads_are_the_owners_dashboard_only(env):
    state, slot, _, _, _, app = env
    rec = await _open(state, slot, body_html="<p>x</p>")
    async with TestClient(TestServer(app)) as client:
        for path in ("/api/decision-cards", f"/api/decision-cards/{rec['card_id']}/frame"):
            stranger = await client.get(path, headers={"X-Test-User": "someone-else"})
            assert stranger.status == 403
            app_token = await client.get(path, headers={"X-Test-App": "some-app"})
            assert app_token.status == 403
            assert (await app_token.json())["code"] == "app_token_forbidden"


def test_gateway_boot_binds_the_routes_without_importing_their_handlers():
    """The gateway's own route table binds them through ``_deferred``: the handler module
    loads on the first request, never on the boot path."""
    from kiro_crew.dashboard import server

    app = web.Application()
    server._register_mcp_routes(app)
    ours = {
        r.resource.canonical: r.handler
        for r in app.router.routes()
        if r.resource is not None
        and r.resource.canonical.startswith(("/api/decision-cards", "/api/agent-decision"))
    }
    assert set(ours) == {
        "/api/decision-cards",
        "/api/decision-cards/{card_id}/frame",
        "/api/agent-decision/open",
        "/api/agent-decision/{card_id}/withdraw",
        "/api/agent-decision/list",
    }
    for handler in ours.values():
        # The deferred binder's closure, named after the handler it imports on first use.
        assert handler is not getattr(routes, handler.__name__)
        assert handler.__module__ != routes.__name__


class TestSandboxedCodeCannotReachTheStore:
    """The store's directory is hidden from sandboxed code at the operator's request."""

    def test_the_directory_is_masked_precreated_and_unaliasable(self) -> None:
        from kiro_crew import sandbox

        leaf = decision_cards.STORE_DIR_LEAF
        assert leaf in sandbox._CREW_HIDDEN_LEAVES
        assert leaf in sandbox._CREW_PRECREATE_HIDDEN_DIR_LEAVES
        assert leaf in sandbox._CREW_NO_ALIAS_LEAVES
        assert leaf not in sandbox._CREW_READONLY_LEAVES
        assert leaf not in sandbox._CREW_SANDBOX_VISIBLE_LEAVES

    def test_the_file_tools_refuse_it(self) -> None:
        from pathlib import Path

        from kiro_crew import security

        crew = Path.home() / ".kiro" / "crew" / decision_cards.STORE_DIR_LEAF
        assert security.is_sensitive_path(str(crew / decision_cards.STORE_FILENAME))
        assert security.is_sensitive_path(str(crew / (decision_cards.STORE_FILENAME + ".lock")))

    @pytest.mark.asyncio
    async def test_the_gateway_writes_and_reads_its_store_in_that_directory(
        self, tmp_path, monkeypatch
    ) -> None:
        import types

        monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
        state = types.SimpleNamespace()
        store = decision_cards.store_for(state)
        assert store._path == tmp_path / decision_cards.STORE_DIR_LEAF / "decision_cards.json"
        # The MAC key comes from the data home's own vault, not one beside the file.
        assert store._vault_dir == tmp_path
        store._key_source = lambda: KEY
        await store.warm()
        rec, _ = await _locked(
            store,
            store.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
        assert await store.flush(strict=True) is True
        await _locked(store, store.reserve, rec["card_id"])
        assert await store.flush(strict=True) is True
        again = decision_cards.DecisionCardStore(store._path, key=lambda: KEY)
        await again.warm()
        assert again.get(rec["card_id"])["status"] == decision_cards.STATUS_SENDING


def test_the_machine_routes_are_strict_and_the_reads_are_not():
    from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS

    assert "/api/agent-decision" in _STRICT_INTERNAL_API_PATHS
    assert not any(p.startswith("/api/decision-cards") for p in _STRICT_INTERNAL_API_PATHS)


@pytest.mark.parametrize(
    "path",
    [
        "/api/decision-cards",
        "/api/decision-cards/" + "0" * 32 + "/frame",
        "/api/agent-decision/open",
        "/api/agent-decision/" + "0" * 32 + "/withdraw",
    ],
)
def test_no_route_here_skips_authentication(path):
    """None of them is on the auth middleware's bypass lists, so an anonymous caller gets 401."""
    from kiro_crew.dashboard import token_auth_paths as paths

    assert not any(path.startswith(p) for p in paths._BYPASS_PREFIXES)
    assert path not in paths._BYPASS_EXACT
    assert path not in paths._BYPASS_EXACT_METHODS


def test_every_card_the_skill_shows_as_json_opens():
    """A Bot copies the skill's example: each JSON card in SKILL.md passes the open checks."""
    import re
    from pathlib import Path

    import kiro_crew

    skill = Path(kiro_crew.__file__).parent / "builtin_skills" / "decision-cards" / "SKILL.md"
    blocks = re.findall(r"```json\n(.*?)```", skill.read_text(encoding="utf-8"), re.S)
    assert blocks
    for block in blocks:
        card = decision_cards.validate_open(json.loads(block))
        assert card["kind"] in decision_cards.KINDS
